"""Team Hub self-repair after a Kiro Crew upgrade.

Why this module exists
----------------------
Kiro Crew 0.9.0 ships a one-time startup migration
(``kiro_crew.crewmate_prune_migration``) that removes the ``source=package``
crew rows an older agent sync wrote and the owner never chatted with. That pass
removed 32 of the user's 34 ``sop-`` members. Round 5 (``backend.crewmates``)
stopped relying on the sync and now registers members as OWNER rows
(``source="kirocrew"``) the prune keeps -- but a FUTURE upgrade can widen the
pass under a new marker name and prune again. This module makes Team Hub notice
that and heal itself, so Maintainer never has to click Repair after an upgrade.

What it does (per installed team, once per gateway start)
---------------------------------------------------------
1. **Checks** the enabled members (the install record's ``live`` members) against
   the crewmate registry (``config.json`` ``agents``) and the stored Kiro Crew
   team's membership. Any live member missing from the registry, or any live
   member missing from the crew team, is drift.
2. **Reads** the running Kiro Crew version (``kiro_crew.__version__``, honouring
   the ``BUILD_VERSION`` stamp -- the same value every reader imports) and
   compares it to the version Team Hub last saw, stored in the app data dir
   (``self_repair_state.json``).
3. **Decides**:
   - **First run** (no stored version): store the version, show the banner, do
     NOT auto-repair. Maintainer clicks Repair himself today.
   - **Upgrade** (version differs AND members missing): run the SAME idempotent
     repair as the Repair button (``repair_fn``), publish one dashboard
     notification, then store the new version.
   - **Same version** (members missing but version unchanged): the owner
     probably removed the member on purpose -- do NOT re-add. Show the banner.
   - **No drift**: store the (possibly new) version; nothing to do.

Ordering vs the prune pass (the hard part)
------------------------------------------
The prune pass is kicked as a background task right AFTER the gateway binds its
listener and sets ``DashboardState.crewmate_prune_settled`` in its ``finally``
(``dashboard/server.py`` ``_kick_crewmate_prune``). The event is CLEARED before
the bind (``_register_crewmate_prune_gate``) and only set once the pass has
RETURNED. So the check MUST wait on that event before it reads the registry --
otherwise it would read a roster the prune is still deleting from and "repair"
rows the prune is about to remove, racing it forever.

The gateway's own ``await_crewmate_prune_settled`` is the writer-side wait, but
it is a private server helper and it also arms the abandon flag -- not something
an app should drive. So this module waits on the event DIRECTLY
(``state.crewmate_prune_settled.wait()``), which is exactly what the gateway's
own non-HTTP writers wait for. Three cases, all correct:

* **Gate armed, pass running** -> event clear, we wait, the pass sets it, we run.
* **Gate armed, pass already settled** -> event set, we run at once.
* **No gate (a dashboard build with no prune, or a bare test host)** -> the event
  is created ``set()`` in ``DashboardState.__init__`` and never cleared, so we
  run at once. There is no prune to order against.

The wait runs inside a DETACHED background task the ``on_startup`` hook spawns
(anchored on the gateway's aiohttp Application via ``ctx.http_app``), NOT inline
in the hook: ``on_startup`` is bounded by a 30 s readiness deadline and the prune
has its own 60 s budget, so an inline wait could blow the hook deadline and the
hook would be reported degraded. The detached task has no such deadline. It is a
belt-and-braces timeout anyway so a wedged event can never leak the task.

Testability
-----------
Every gateway touch point is injected. :class:`SelfRepairGateway` carries the
version reader, a ``settle`` awaitable factory, the registry-names reader, the
crew-team membership reader and the notification pusher. Unit tests pass
in-memory fakes; :func:`live_gateway` assembles the real ones (best-effort,
``None`` when Kiro Crew is not importable). The decision logic
(:func:`decide`) is a pure function over plain data, so every branch -- first
run, upgrade+repair, same-version banner, no drift -- is tested without a
gateway or a running loop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from . import team_service

logger = logging.getLogger(__name__)

#: The app data file that remembers the Kiro Crew version Team Hub last saw and
#: the last check / auto-repair results per team (for the UI banner + "last
#: checked" line). Lives in the app data dir, never under the Kiro Crew config.
STATE_FILENAME = "self_repair_state.json"

#: The notification channel id Team Hub pushes an upgrade-repair note on. Must
#: match ``app.json`` ``notifications.channels[].id`` or the push is refused.
NOTIFY_CHANNEL = "self-repair"

#: Belt-and-braces cap on how long the detached check waits for the prune to
#: settle. The gateway's own gate budget is 60 s; a wedged event must never pin
#: this task forever, so after this it logs and gives up (no check, no repair --
#: the banner path on next open still covers it). Generous: a real pass settles
#: in well under this.
_SETTLE_WAIT_CAP_S = 180.0


# ---------------------------------------------------------------------------
# Injected gateway surface
# ---------------------------------------------------------------------------


@dataclass
class SelfRepairGateway:
    """The gateway facts the self-repair check needs, injectable for tests.

    running_version() -> str
        The running Kiro Crew version (``kiro_crew.__version__``, honouring the
        ``BUILD_VERSION`` stamp). ``""`` when it cannot be read.
    await_settled() -> Awaitable[None]
        Awaits the crewmate-prune settle signal
        (``DashboardState.crewmate_prune_settled``). Returns immediately when the
        pass has settled or no gate was armed. The check runs only after this.
    registry_names() -> set[str]
        The crew names currently in ``config.json`` ``agents`` -- the roster the
        prune may have pruned.
    team_member_names(team_id) -> set[str]
        The members on the stored Kiro Crew crew team, or ``set()`` when the id
        is unknown / unreadable.
    notify(title, body) -> bool
        Publish one dashboard notification on the self-repair channel. Returns
        whether a note was delivered; never raises.
    """

    running_version: Callable[[], str]
    await_settled: Callable[[], Awaitable[None]]
    registry_names: Callable[[], set]
    team_member_names: Callable[[str], set]
    notify: Callable[[str, str], bool]


# ---------------------------------------------------------------------------
# Persistent state (version last seen + per-team check/repair results)
# ---------------------------------------------------------------------------


def _state_path(paths: team_service.TeamPaths) -> Path:
    return paths.data_dir / STATE_FILENAME


def read_state(paths: team_service.TeamPaths) -> dict:
    """The self-repair state file, or a fresh skeleton when absent/unreadable."""
    data = team_service._read_json(_state_path(paths), None)
    if not isinstance(data, dict):
        return {"kirocrew_version": None, "teams": {}}
    data.setdefault("kirocrew_version", None)
    teams = data.get("teams")
    if not isinstance(teams, dict):
        data["teams"] = {}
    return data


def write_state(paths: team_service.TeamPaths, state: dict) -> None:
    team_service._write_json(_state_path(paths), state)


def stored_version(paths: team_service.TeamPaths) -> Optional[str]:
    v = read_state(paths).get("kirocrew_version")
    return v if isinstance(v, str) and v else None


def set_stored_version(paths: team_service.TeamPaths, version: str) -> None:
    state = read_state(paths)
    state["kirocrew_version"] = version or state.get("kirocrew_version")
    write_state(paths, state)


# ---------------------------------------------------------------------------
# Drift detection (pure, over plain data)
# ---------------------------------------------------------------------------


@dataclass
class TeamDrift:
    """What one team's check found, as plain data the UI renders."""

    code: str
    #: Live members missing from the crewmate registry (``config.json`` agents).
    missing_members: list[str] = field(default_factory=list)
    #: Live members present in the registry but absent from the crew team.
    team_drift: list[str] = field(default_factory=list)

    @property
    def has_missing(self) -> bool:
        return bool(self.missing_members)

    @property
    def has_drift(self) -> bool:
        return bool(self.missing_members or self.team_drift)

    def to_dict(self) -> dict:
        return {
            "missing_members": sorted(self.missing_members),
            "team_drift": sorted(self.team_drift),
        }


def detect_drift(
    paths: team_service.TeamPaths,
    code: str,
    registry: set,
    team_members: set,
) -> TeamDrift:
    """Compare one team's LIVE members to the registry + its crew team.

    A member is *live* per the install record (a parked member is intentionally
    absent and is not drift). Missing-from-registry is the prune symptom;
    missing-from-team is crew-team membership drift. A member missing from the
    registry is reported only as ``missing_members`` (not also ``team_drift``):
    it has to be re-registered before it can be on a team, so listing it twice
    would double-count the same repair.
    """
    record = team_service.read_record(paths)
    team = record.get("teams", {}).get(code) or {}
    live = {
        n
        for n, m in team.get("members", {}).items()
        if m.get("role") == "member" and m.get("live")
    }
    missing = sorted(live - set(registry))
    present = live & set(registry)
    team_drift = sorted(present - set(team_members))
    return TeamDrift(code=code, missing_members=missing, team_drift=team_drift)


# ---------------------------------------------------------------------------
# The decision (pure)
# ---------------------------------------------------------------------------


@dataclass
class RepairDecision:
    """What the per-team check decided, and why. Pure output of :func:`decide`."""

    code: str
    #: One of: "first_run", "upgrade_repair", "same_version_banner",
    #: "no_drift", "upgrade_no_drift".
    action: str
    repair: bool  # whether to run the idempotent repair
    notify: bool  # whether to publish the upgrade notification
    show_banner: bool  # whether the UI shows the "N members missing" banner
    reason: str


def decide(
    *,
    first_run: bool,
    version_changed: bool,
    drift: TeamDrift,
) -> RepairDecision:
    """Decide the action for one team from the three facts the brief defines.

    - **First run** (no stored version yet): store + banner only, NEVER repair.
    - **Upgrade + missing**: repair + notify.
    - **Same version + missing**: banner only (owner likely removed on purpose).
    - **No missing members**: no repair; banner only if there is team drift.

    ``version_changed`` is ignored on first run (there is nothing to compare).
    Team-only drift (members present but off the team) never triggers an
    auto-repair on its own -- it is shown in the banner and fixed by Repair --
    because it is not the prune symptom and re-adding to a team is cheap for the
    owner to trigger deliberately.
    """
    code = drift.code
    if first_run:
        return RepairDecision(
            code=code,
            action="first_run",
            repair=False,
            notify=False,
            show_banner=drift.has_drift,
            reason="first run on this install: version stored, banner only, no auto-repair",
        )
    if drift.has_missing and version_changed:
        return RepairDecision(
            code=code,
            action="upgrade_repair",
            repair=True,
            notify=True,
            show_banner=True,
            reason="Kiro Crew version changed and members are missing: auto-repairing",
        )
    if drift.has_missing and not version_changed:
        return RepairDecision(
            code=code,
            action="same_version_banner",
            repair=False,
            notify=False,
            show_banner=True,
            reason="members missing but version unchanged: owner likely removed them; banner only",
        )
    # No missing members. Team-only drift still shows a banner (Repair fixes it)
    # but is never auto-repaired on its own.
    return RepairDecision(
        code=code,
        action="upgrade_no_drift" if version_changed else "no_drift",
        repair=False,
        notify=False,
        show_banner=drift.has_drift,
        reason="no missing members; nothing to auto-repair",
    )


# ---------------------------------------------------------------------------
# The check (one team) and the whole-gateway run
# ---------------------------------------------------------------------------


async def check_team(
    gw: SelfRepairGateway,
    paths: team_service.TeamPaths,
    code: str,
    *,
    running_version: str,
    stored: Optional[str],
    repair_fn: Callable[[str], Awaitable[dict]],
) -> dict:
    """Run the check for one team and act on the decision.

    ``repair_fn(code)`` is the idempotent repair (``routes._register_crewmates``
    bound to the ctx) -- awaited only when the decision says to. ``running_version``
    and ``stored`` are read once by the caller so every team sees the same values
    and the version is stored once at the end. Returns the per-team result the UI
    renders (and that is persisted into the state file).
    """
    first_run = stored is None
    version_changed = (not first_run) and (running_version != stored)

    registry = set(gw.registry_names())
    team_id = team_service.get_crew_team_id(paths, code)
    team_members = set(gw.team_member_names(team_id)) if team_id else set()
    drift = detect_drift(paths, code, registry, team_members)

    decision = decide(first_run=first_run, version_changed=version_changed, drift=drift)

    result: dict[str, Any] = {
        "code": code,
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "running_version": running_version,
        "stored_version": stored,
        "action": decision.action,
        "reason": decision.reason,
        "show_banner": decision.show_banner,
        **drift.to_dict(),
    }

    if decision.repair:
        try:
            repair_res = await repair_fn(code)
            result["auto_repair"] = {
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "result": repair_res,
                "from_version": stored,
                "to_version": running_version,
            }
        except Exception as exc:  # noqa: BLE001 — a repair failure must not crash the run
            logger.warning("team-hub self-repair: repair of %r failed: %s", code, exc)
            result["auto_repair"] = {
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "error": str(exc),
            }
        else:
            if decision.notify:
                n = len(drift.missing_members)
                team_name = team_service.team_display_name(paths, code)
                title = f"{team_name} restored after a Kiro Crew upgrade"
                body = (
                    f"Team Hub restored {n} {team_name} member"
                    f"{'s' if n != 1 else ''} after the Kiro Crew upgrade to "
                    f"{running_version}."
                )
                try:
                    result["notified"] = bool(gw.notify(title, body))
                except Exception as exc:  # noqa: BLE001 — never fatal
                    logger.warning("team-hub self-repair: notify failed: %s", exc)
                    result["notified"] = False

    return result


async def run_check(
    gw: SelfRepairGateway,
    paths: team_service.TeamPaths,
    *,
    repair_fn: Callable[[str], Awaitable[dict]],
    wait_for_settle: bool = True,
) -> dict:
    """Run the self-repair check for every installed team, AFTER the prune settles.

    Reads the running version and the stored version ONCE, checks each installed
    team, then stores the running version. The per-team results are persisted
    into the state file under ``teams[code]`` so ``GET /teams`` can render the
    banner and the "last checked" line. Never raises: any failure is caught and
    surfaced, so it can never block the backend from loading.

    ``wait_for_settle`` is True in production (await the prune settle first) and
    can be False in a test that has already settled its fake.
    """
    try:
        if wait_for_settle:
            try:
                await asyncio.wait_for(gw.await_settled(), timeout=_SETTLE_WAIT_CAP_S)
            except asyncio.TimeoutError:
                logger.warning(
                    "team-hub self-repair: crewmate prune did not settle within %.0fs; "
                    "skipping the check this start (the banner path still covers it on open)",
                    _SETTLE_WAIT_CAP_S,
                )
                return {"ran": False, "reason": "prune settle timed out"}

        running_version = gw.running_version() or ""
        stored = stored_version(paths)
        record = team_service.read_record(paths)
        codes = sorted(record.get("teams", {}).keys())

        results: dict[str, dict] = {}
        for code in codes:
            try:
                results[code] = await check_team(
                    gw, paths, code,
                    running_version=running_version, stored=stored, repair_fn=repair_fn,
                )
            except Exception as exc:  # noqa: BLE001 — one team must not sink the rest
                logger.warning("team-hub self-repair: check of %r failed: %s", code, exc)
                results[code] = {
                    "code": code,
                    "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "error": str(exc),
                }

        # Persist the per-team results and the (possibly new) version LAST, so a
        # crash mid-run never advances the stored version past an un-run check.
        state = read_state(paths)
        state_teams = state.get("teams")
        if not isinstance(state_teams, dict):
            state_teams = {}
            state["teams"] = state_teams
        for code, res in results.items():
            state_teams[code] = res
        if running_version:
            state["kirocrew_version"] = running_version
        write_state(paths, state)

        return {
            "ran": True,
            "running_version": running_version,
            "stored_version": stored,
            "teams": results,
        }
    except Exception as exc:  # noqa: BLE001 — the whole run must never crash the backend
        logger.warning("team-hub self-repair: run_check failed: %s", exc)
        return {"ran": False, "error": str(exc)}


# ---------------------------------------------------------------------------
# Live gateway bundle (best-effort import)
# ---------------------------------------------------------------------------


def _live_running_version() -> str:
    try:
        import kiro_crew  # type: ignore

        return str(getattr(kiro_crew, "__version__", "") or "")
    except Exception:  # noqa: BLE001
        return ""


def _live_registry_names() -> set:
    """The crew names in ``config.json`` right now (the roster the prune edits)."""
    try:
        from kiro_crew.config.loader import KiroCrewConfig  # type: ignore

        return set(KiroCrewConfig.load().agents.keys())
    except Exception:  # noqa: BLE001
        logger.debug("self-repair: registry read unavailable", exc_info=True)
        return set()


def _live_team_members(team_id: str) -> set:
    try:
        from kiro_crew import crew_teams  # type: ignore

        for t in crew_teams.read_teams():
            if getattr(t, "id", None) == team_id:
                return set(getattr(t, "members", []) or [])
    except Exception:  # noqa: BLE001
        logger.debug("self-repair: crew-team read unavailable", exc_info=True)
    return set()


def _settle_awaitable(state: Any) -> Callable[[], Awaitable[None]]:
    """A factory returning an awaitable that resolves when the prune has settled.

    Waits DIRECTLY on ``DashboardState.crewmate_prune_settled`` -- the event the
    gateway's own non-HTTP writers wait for. It is created ``set()`` and only
    cleared while a prune is pending, so a dashboard build with no prune (or a
    state object without the attribute) resolves at once.
    """

    async def _await() -> None:
        event = getattr(state, "crewmate_prune_settled", None)
        if event is None or not hasattr(event, "wait"):
            return
        waiter = event.wait()
        if asyncio.iscoroutine(waiter) or isinstance(waiter, asyncio.Future):
            await waiter

    return _await


def _live_notify(state: Any) -> Callable[[str, str], bool]:
    """In-process push on the self-repair channel, mirroring the HTTP handler's guards.

    Team Hub declares ``backend.hooks.routes`` (an in-gateway app) and therefore
    has NO ``.app_secret`` -- the HTTP producer endpoint is unreachable -- so the
    push goes through ``state.notification_bus`` in-process, replicating the two
    guards the HTTP handler owns: the channel must be DECLARED in the manifest,
    and the shared per-app rate limiter is consumed. Never raises.
    """

    def _push(title: str, body: str) -> bool:
        try:
            from kiro_crew.apps.manager import get_app_manifest, is_app_enabled
            from kiro_crew.notifications.bus import (
                NotificationPayload,
                NotificationValidationError,
            )

            app_name = "team-hub"
            bus = getattr(state, "notification_bus", None)
            if bus is None:
                return False
            if not is_app_enabled(app_name):
                return False
            manifest = get_app_manifest(app_name)
            if manifest is None:
                return False
            declared = {ch.id: ch.defaultPriority for ch in manifest.notifications.channels}
            if NOTIFY_CHANNEL not in declared:
                logger.warning(
                    "team-hub self-repair: channel %r not declared in manifest; not pushing",
                    NOTIFY_CHANNEL,
                )
                return False
            full = f"{app_name}.{NOTIFY_CHANNEL}"
            if not bus.is_registered(full):
                bus.register_channel(full, declared[NOTIFY_CHANNEL])
            payload = NotificationPayload(
                source=f"app:{app_name}",
                channel=full,
                title=title[:500],
                body=body[:20000],
                priority=declared[NOTIFY_CHANNEL],
                group_key=full,
                url="/teams",
            )
            try:
                payload.validate()
            except NotificationValidationError as exc:
                logger.warning("team-hub self-repair: dropped invalid notification: %s", exc)
                return False
            limiter = getattr(state, "notification_rate_limiter", None)
            if limiter is not None and not limiter.allow(app_name):
                logger.info("team-hub self-repair: notification rate limited; dropping")
                return False
            bus.push(payload)
            return True
        except Exception as exc:  # noqa: BLE001 — a notify must never crash the run
            logger.warning("team-hub self-repair: notify push failed: %s", exc)
            return False

    return _push


def live_gateway(state: Any) -> Optional[SelfRepairGateway]:
    """Assemble the real :class:`SelfRepairGateway` from a ``DashboardState``.

    ``state`` is ``ctx.http_app["state"]`` (the gateway's ``DashboardState``).
    Returns ``None`` when ``state`` is not usable -- the caller then skips the
    check (no crash). The version / registry / crew-team readers are best-effort
    and degrade to empty rather than raising, so a partial gateway still yields a
    usable (if conservative) check.
    """
    if state is None:
        return None
    return SelfRepairGateway(
        running_version=_live_running_version,
        await_settled=_settle_awaitable(state),
        registry_names=_live_registry_names,
        team_member_names=_live_team_members,
        notify=_live_notify(state),
    )


# ---------------------------------------------------------------------------
# on_startup hook (spawns the detached, settle-ordered check)
# ---------------------------------------------------------------------------


async def on_startup(ctx) -> None:
    """``backend.hooks.on_startup`` -- run once per gateway start (and on enable).

    This returns FAST: it only spawns the real check as a detached task anchored
    on the gateway's aiohttp Application, so it never blocks the 30 s lifecycle
    hook deadline and never races the prune. The detached task awaits the prune
    settle, then runs ``run_check``. Any failure is caught so startup is never
    blocked.
    """
    try:
        http_app = getattr(ctx, "http_app", None)
        if http_app is None:
            # An app with only lifecycle hooks (no routes) gets no Application.
            # Team Hub DOES declare routes, so this is the degraded path only.
            ctx.logger.warning(
                "team-hub self-repair: no http_app on context; skipping the check"
            )
            return
        state = http_app["state"]
        paths = _paths_from_ctx(ctx)
        gw = live_gateway(state)
        if gw is None:
            ctx.logger.warning(
                "team-hub self-repair: gateway state unusable; skipping the check"
            )
            return

        async def _repair_fn(code: str) -> dict:
            # Imported here to avoid a routes<->self_repair import cycle at module
            # load. ``_register_crewmates`` is the exact idempotent repair the
            # Repair button runs.
            from . import routes

            class _Ctx:
                def __init__(self, http_app):
                    self.config = getattr(ctx, "config", {}) or {}
                    self.data_dir = getattr(ctx, "data_dir", None)
                    self.http_app = http_app

            return await routes._register_crewmates(_Ctx(http_app), code)

        async def _run() -> None:
            try:
                res = await run_check(gw, paths, repair_fn=_repair_fn)
                logger.info("team-hub self-repair: check complete: %s", _summarize(res))
            except Exception:  # noqa: BLE001 — the detached task must never bubble
                logger.exception("team-hub self-repair: detached check failed")

        # Anchor the task on the Application so it is not garbage-collected and so
        # the gateway can see it on shutdown. aiohttp apps are mutable mappings.
        task = asyncio.ensure_future(_run())
        tasks = http_app.setdefault("_team_hub_self_repair_tasks", set()) \
            if hasattr(http_app, "setdefault") else None
        if tasks is not None:
            tasks.add(task)
            task.add_done_callback(tasks.discard)
    except Exception:  # noqa: BLE001 — on_startup must never fail the enable/boot
        logger.exception("team-hub self-repair: on_startup failed")


def _paths_from_ctx(ctx) -> team_service.TeamPaths:
    """Resolve TeamPaths from the app ctx the same way routes._paths does."""
    cfg = dict(getattr(ctx, "config", {}) or {})
    data_dir = getattr(ctx, "data_dir", None)
    if data_dir and not cfg.get("data_dir"):
        cfg["data_dir"] = str(data_dir)
    return team_service.TeamPaths.resolve(cfg)


def _summarize(res: dict) -> str:
    if not res.get("ran"):
        return f"did not run ({res.get('reason') or res.get('error') or 'unknown'})"
    parts = []
    for code, t in (res.get("teams") or {}).items():
        bits = [t.get("action", "?")]
        if t.get("missing_members"):
            bits.append(f"{len(t['missing_members'])} missing")
        if t.get("auto_repair"):
            bits.append("repaired")
        parts.append(f"{code}:{'/'.join(bits)}")
    return ", ".join(parts) or "no teams"


# ---------------------------------------------------------------------------
# Read side for GET /teams
# ---------------------------------------------------------------------------


def self_repair_view(paths: team_service.TeamPaths) -> dict:
    """The self-repair state for ``GET /teams`` to merge per team.

    Returns ``{"kirocrew_version": <str|None>, "teams": {code: {...}}}`` where
    each team's entry carries ``missing_members``, ``team_drift``, ``show_banner``,
    ``checked_at``, ``action`` and ``auto_repair`` (when one ran). The UI renders
    the "N members missing" banner from ``show_banner`` + ``missing_members`` and
    the "last checked" line from ``checked_at``.
    """
    return read_state(paths)
