"""Register a Team Hub team's MEMBERS as Kiro Crew crewmates and group them in
a Kiro Crew *crew team* -- the 0.9.0 integration layer.

Why this module exists
----------------------
Through round 2 the app relied on the gateway's AGENT SYNC
(``POST /api/agents/sync`` / ``dashboard.handlers.agents._do_agents_sync``) to
turn the ``~/.kiro/agents/<code>-<name>.json`` specs it writes into crew records
in ``config.json``. On Kiro Crew 0.9.0 that path is wrong in two ways:

1. The sync creates records with ``source="package"`` (``disc.source`` for an
   AIM/package-installed agent). 0.9.0 ships a one-time startup migration
   (``crewmate_prune_migration``) that REMOVES exactly the ``source=package``
   rows the owner never chatted with -- so every member the sync registers is
   pruned on the next gateway start. That is the bug Maintainer hit: 32 ``sop-``
   rows were pruned, the roster shows 2.
2. The old ``routes._sync_crews`` looked up ``_sync_agents_core`` /
   ``sync_agents_core`` in the agents handler. Neither exists in 0.9.0, so the
   fallback silently did nothing useful for member registration.

The fix is to stop depending on the sync for member rows. A MEMBER is
registered as an OWNER crewmate through the SAME create path the Crew Members
page uses -- ``memory_stores.persist_member_config(cfg, name, create=True)`` on
a record whose ``source`` defaults to ``"kirocrew"`` (the owner origin the
prune migration KEEPS). That create also, inside the registry's locked
mutation, purges any stale crew-team membership the name carried
(``crew_teams.release_for_create``), so a re-registered member never inherits a
deleted crew's team.

Members are then grouped into ONE Kiro Crew *crew team* per Team Hub team,
named from ``team.yml`` ``name`` (e.g. "Sopra"). An existing team of that name
(case-insensitive -- Maintainer already made "sopra" by hand) is ADOPTED, not
duplicated; its id is stored in the Team Hub install record.

Helpers vs members
------------------
Only MEMBERS become crewmates. Helpers stay agent files only: a member invokes
a helper as a kiro-cli subagent, which resolves the ``~/.kiro/agents/*.json``
file directly and needs no crew record. (Verified in 0.9.0: ``select_crew`` /
``route_crew`` offer only registered ``config.agents`` crews; a subagent spawn
resolves the agent template by name off disk. So a helper with no crew row is
still callable, and keeping it off the roster is what the decision asks for.)

Mechanism (why in-process, not HTTP)
------------------------------------
The Team Hub UI page's ``fetch`` carries no credentials and targets
``/api/apps/team-hub/*``; the owner routes it would need
(``POST /api/teams``, the member-create route) live under ``/api/teams`` /
``/api/members`` and are ``require_owner_dashboard_request`` + ``_deny_app_caller``
gated. The app page cannot reach them. So the backend, which runs un-sandboxed
with gateway privilege, calls the SAME store/create FUNCTIONS in-process, under
the SAME locks those routes take: the crew-registry config lock
(``agents._get_config_lock``) FIRST, and inside it the crew-teams document lock
(taken by ``crew_teams`` itself). That lock order matches the gateway's own
(see ``crew_teams.document_lock`` docstring).

Testability
-----------
Every gateway touch point is injected through a :class:`CrewmateGateway`
protocol-ish bundle of callables, so unit tests pass in-memory fakes and never
import Kiro Crew or write a live ``config.json`` / crew-teams document. The real
bundle is assembled by :func:`live_gateway` (best-effort; returns ``None`` when
the gateway modules are not importable, e.g. a bare test interpreter).
"""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


class CrewmateError(Exception):
    """A crewmate / crew-team registration failure with a user-facing message."""


def workspace_binding_delta(doc: dict, names: list[str], workspace: str) -> list[str]:
    """Validate the complete batch before changing only its workspace fields."""
    if workspace not in (doc.get("workspaces") or {}):
        raise CrewmateError(f"Workspace {workspace!r} does not exist")
    records = doc.get("agents") or {}
    for name in names:
        if name not in records:
            raise CrewmateError(f"Member {name!r} is not registered; repair the team first")
    changed = []
    for name in names:
        if records[name].get("workspace") != workspace:
            records[name]["workspace"] = workspace
            changed.append(name)
    return changed


# ---------------------------------------------------------------------------
# Injected gateway surface
# ---------------------------------------------------------------------------


@dataclass
class CrewmateGateway:
    """The Kiro Crew functions the integration needs, injectable for tests.

    Every field is a callable with the shape the live gateway exposes. A fake
    implements the same shapes over in-memory state.

    config_lock() -> async context manager
        The crew-registry config lock (``agents._get_config_lock()``). Held
        across the whole register/team mutation. Both the member create and the
        crew-team write take it; taking it ONCE here and holding it serialises
        our multi-step mutation against a concurrent sync/delete.
    load_config() -> cfg
        Fresh ``KiroCrewConfig`` (``KiroCrewConfig.load()``), read INSIDE the
        lock so the registry snapshot is current.
    agent_names(cfg) -> set[str]
        Registered crew names (``config.agents`` keys).
    make_agent_config(**fields) -> agent record object
        Build a ``KiroCrewAgentConfig`` (owner source by default).
    set_agent(cfg, name, agent) -> None
        Place the record on ``cfg.agents[name]`` before persisting.
    persist_member(cfg, name) -> None
        ``memory_stores.persist_member_config(cfg, name, create=True)``.
    teams_list() -> list[Team-like]   (each has .id, .name, .members)
        ``crew_teams.read_teams()``.
    team_create(name, members) -> Team-like
        ``crew_teams.create_team(name, members, known=...)``.
    team_update(team_id, *, add=None, remove=None) -> Team-like
        ``crew_teams.update_team(team_id, add=..., remove=..., known=...)``.
    team_delete(team_id) -> None
        ``crew_teams.delete_team(team_id)``.
    delete_crew_records(names) -> list[str]
        Drop each name in ``names`` from ``config.agents`` through the SAME
        locked read-modify-write the owner delete route uses
        (``config.loader.update_config_locked`` with a mutate that
        ``del agents[name]``), and reclaim each removed member's crew log.
        Returns the names actually removed (a name not in the registry, or the
        default agent, is skipped). This is the REVERSE of ``persist_member``:
        uninstall uses it to remove the owner rows registration created, so a
        later reinstall is not refused by a leftover ``config.json crew`` entry.
    """

    config_lock: Callable[[], Any]
    load_config: Callable[[], Any]
    agent_names: Callable[[Any], set]
    make_agent_config: Callable[..., Any]
    set_agent: Callable[[Any, str, Any], None]
    persist_member: Callable[[Any, str], None]
    teams_list: Callable[[], list]
    team_create: Callable[[str, list], Any]
    team_update: Callable[[str], Any]
    team_delete: Callable[[str], None]
    #: Drop crew records from config.json by name; returns the names removed.
    #: Optional so an older fake gateway without it still constructs; the
    #: deregister path treats a missing callable as "nothing to remove".
    delete_crew_records: Optional[Callable[[list], list]] = None
    list_workspaces: Optional[Callable[[], list]] = None
    bind_workspace: Optional[Callable[[list, str], list]] = None


# ---------------------------------------------------------------------------
# Live gateway bundle (best-effort import)
# ---------------------------------------------------------------------------


def live_gateway() -> Optional[CrewmateGateway]:
    """Assemble the real :class:`CrewmateGateway`, or ``None`` if unavailable.

    Imports are deferred and guarded: on a bare interpreter (a unit test with no
    Kiro Crew on the path) this returns ``None`` and the caller degrades to a
    hint instead of raising.
    """
    try:
        from kiro_crew import crew_teams  # type: ignore
        from kiro_crew.config.loader import KiroCrewConfig  # type: ignore
        from kiro_crew.config.sections import KiroCrewAgentConfig  # type: ignore
        from kiro_crew.dashboard.handlers.agents import _get_config_lock  # type: ignore
        from kiro_crew.memory_stores import persist_member_config  # type: ignore
    except Exception:  # noqa: BLE001 — not in a gateway; caller degrades
        logger.debug("crewmate gateway not importable", exc_info=True)
        return None

    try:
        from kiro_crew.dashboard.handlers.members import _member_name_is_addressable  # type: ignore
    except Exception:  # noqa: BLE001
        def _member_name_is_addressable(_name: object) -> bool:  # type: ignore
            return True

    def _known() -> set:
        # Mirrors teams handler ``_registered_crews``: the registry as it is
        # right now, filtered to addressable member names (the roster filter).
        cfg = KiroCrewConfig.load()
        return {n for n in cfg.agents if _member_name_is_addressable(n)}

    def _delete_crew_records(names: list) -> list:
        """Drop ``names`` from ``config.agents`` the supported, locked way.

        The owner delete route (``agents.api_kirocrew_agent_delete``) deletes a
        crew with ``update_config_locked(mutate=... del agents[name])`` and then
        reclaims the member's crew log; the app cannot reach that route (it is
        owner-gated and the app page carries no credential), so this does the
        SAME read-modify-write in-process, under the same config lock the app
        already holds for the whole crewmate mutation. Only names actually in
        the registry are removed, and never the default agent; the caller has
        already restricted ``names`` to the team's own members. The crew-log
        reclaim is best-effort and never blocks the delete.
        """
        from kiro_crew.config.loader import coerce_dict_section, update_config_locked

        wanted = [str(n) for n in names if n]
        if not wanted:
            return []
        removed: list[str] = []

        def mutate(doc: dict) -> dict | None:
            agents = coerce_dict_section(doc, "agents")
            default_agent = doc.get("default_agent")
            agent_section = doc.get("agent")
            if not isinstance(default_agent, str) and isinstance(agent_section, dict):
                default_agent = agent_section.get("default_agent")
            for name in wanted:
                if name == default_agent:
                    # Never delete the default agent — same refusal the owner
                    # route raises. A team member is never the default, but
                    # guard anyway so a mislabelled record cannot orphan it.
                    continue
                if name in agents:
                    del agents[name]
                    removed.append(name)
            return doc if removed else None

        # Capture the config BEFORE the write so each removed member's crew-log
        # slug resolves from the record that still held it (member_slug keys on
        # an explicit member_id when present).
        try:
            cfg_before = KiroCrewConfig.load()
        except Exception:  # noqa: BLE001
            cfg_before = None
        update_config_locked(mutate=mutate)
        for name in removed:
            _reclaim_crew_log(name, cfg_before)
        return removed

    def _reclaim_crew_log(name: str, cfg) -> None:
        """Best-effort removal of a deleted member's crew log (never raises)."""
        try:
            from kiro_crew.crew_log.store import REMOVE_REMOVED  # noqa: F401
            from kiro_crew.eventlog.service import get_service
            from kiro_crew.members import member_slug

            slug = member_slug(name, cfg) if cfg is not None else member_slug(name)
            get_service().remove_unit(slug)
        except Exception:  # noqa: BLE001 — a log we cannot collect never fails uninstall
            logger.debug("team-hub: could not reclaim crew log of %r", name, exc_info=True)

    def _list_workspaces():
        cfg = KiroCrewConfig.load()
        return [{"name": n, "path": ws.dir} for n, ws in cfg.workspaces.items()]

    def _bind_workspace(names, workspace):
        # A field-only mutation under the supported cross-process config writer:
        # no snapshot save and no memory/template/permission changes.
        from kiro_crew.config.loader import update_config_locked

        changed = []

        def mutate(doc):
            changed.extend(workspace_binding_delta(doc, names, workspace))
            return doc if changed else None

        update_config_locked(mutate=mutate)
        return changed

    return CrewmateGateway(
        config_lock=_get_config_lock,
        load_config=KiroCrewConfig.load,
        agent_names=lambda cfg: set(cfg.agents.keys()),
        make_agent_config=lambda **fields: KiroCrewAgentConfig(**fields),
        set_agent=lambda cfg, name, agent: cfg.agents.__setitem__(name, agent),
        persist_member=lambda cfg, name: persist_member_config(cfg, name, create=True),
        teams_list=crew_teams.read_teams,
        team_create=lambda name, members: crew_teams.create_team(name, members, known=_known),
        team_update=lambda team_id, *, add=None, remove=None: crew_teams.update_team(
            team_id, add=add, remove=remove, known=_known
        ),
        team_delete=crew_teams.delete_team,
        delete_crew_records=_delete_crew_records,
        list_workspaces=_list_workspaces,
        bind_workspace=_bind_workspace,
    )


# ---------------------------------------------------------------------------
# Registration plan
# ---------------------------------------------------------------------------


@dataclass
class MemberSpec:
    """What :func:`sync_team` needs to know about one member to register it."""

    name: str
    description: str = ""
    triggers: str = ""
    live: bool = True
    #: Whether to star this crew AT CREATE time (the user's saved star, else the
    #: team.yml ``starred`` default). Set on the created row so config.json is
    #: not hand-edited to star a member.
    starred: bool = False
    #: Per-crew avatar override to pin at CREATE time (e.g. the team's red tile
    #: with the name-derived face). ``None`` leaves the face name-derived. Set
    #: here so the row is written whole through the owner create path -- the
    #: app never edits ``config.json`` by hand afterwards.
    avatar: Optional[dict] = None


def _find_team_by_name(teams: list, name: str):
    """Case-insensitive name match (adopt the user's hand-made "sopra")."""
    target = (name or "").strip().casefold()
    for t in teams:
        if (getattr(t, "name", "") or "").strip().casefold() == target:
            return t
    return None


def _find_team_by_id(teams: list, team_id: str):
    for t in teams:
        if getattr(t, "id", None) == team_id:
            return t
    return None


def register_members(
    gw: CrewmateGateway,
    members: list[MemberSpec],
    *,
    workspace: str = "default",
) -> dict:
    """Register each live member as an OWNER crewmate (idempotent).

    Caller holds the config lock. A member already in the registry is left as
    is (we never clobber an owner's edits); a missing one is created through the
    owner member-create path, so its record carries ``source="kirocrew"`` and
    survives the prune migration. Returns which names were created vs already
    present.
    """
    created: list[str] = []
    present: list[str] = []
    cfg = gw.load_config()
    if workspace != "default":
        if gw.list_workspaces is None or workspace not in {w["name"] for w in gw.list_workspaces()}:
            raise CrewmateError(f"Workspace {workspace!r} is unavailable; no mates were created")
    existing = gw.agent_names(cfg)
    for m in members:
        if not m.live:
            continue
        if m.name in existing:
            present.append(m.name)
            continue
        agent = gw.make_agent_config(
            kiro_agent=m.name,
            description=m.description or "",
            triggers=" ".join((m.triggers or "").split()),
            workspace=workspace,
            memory_store="default",  # shared Global store; private memory is a
            # separate owner-only step on the Crew Members page (decision h).
            source="kirocrew",  # owner origin — the prune migration keeps it.
            **({"avatar": m.avatar} if m.avatar else {}),
            **({"starred": True} if m.starred else {}),
        )
        gw.set_agent(cfg, m.name, agent)
        gw.persist_member(cfg, m.name)
        created.append(m.name)
        existing.add(m.name)
    return {"created": created, "already_present": present}


def ensure_team(
    gw: CrewmateGateway,
    team_name: str,
    member_names: list[str],
    *,
    stored_team_id: str | None = None,
) -> dict:
    """Adopt-or-create the crew team and ensure it contains ``member_names``.

    Resolution order for the team: the stored id (if it still exists), else a
    case-insensitive name match (adopt), else create. Only ADDS the members
    (``update_team(add=...)``); never removes a non-member the user put on an
    adopted team (decision d). Returns the resolved team id and what changed.
    """
    teams = gw.teams_list()
    team = None
    adopted = False
    if stored_team_id:
        team = _find_team_by_id(teams, stored_team_id)
    if team is None:
        team = _find_team_by_name(teams, team_name)
        adopted = team is not None

    wanted = [n for n in member_names if n]
    if team is None:
        created = gw.team_create(team_name, wanted)
        return {
            "team_id": getattr(created, "id", None),
            "created": True,
            "adopted": False,
            "added": list(getattr(created, "members", wanted)),
        }

    current = set(getattr(team, "members", []))
    to_add = [n for n in wanted if n not in current]
    if to_add:
        updated = gw.team_update(team.id, add=to_add)
        members_after = list(getattr(updated, "members", current | set(to_add)))
    else:
        members_after = list(current)
    return {
        "team_id": team.id,
        "created": False,
        "adopted": adopted,
        "added": to_add,
        "members": members_after,
    }


def deregister_members(gw: CrewmateGateway, names: list[str]) -> dict:
    """Delete each crew record in ``names`` from ``config.json agents``.

    The REVERSE of :func:`register_members`: on uninstall the owner rows that
    registration created (``source="kirocrew"``) must be removed, or Team Hub's
    own ``_config_agent_keys`` keeps reading them and a reinstall is refused with
    "name ... collides with: config.json crew". Delegates to the gateway's
    ``delete_crew_records`` (the supported locked read-modify-write the owner
    delete route uses); only names present in the registry are removed. The
    caller holds the config lock and has already restricted ``names`` to THIS
    team's own members, so no other team's or user's agent is ever touched. A
    gateway without the callable (an older fake) removes nothing.
    """
    present = [n for n in names if n]
    if not present or gw.delete_crew_records is None:
        return {"removed": [], "requested": present}
    removed = list(gw.delete_crew_records(present) or [])
    return {"removed": removed, "requested": present}


def remove_from_team(
    gw: CrewmateGateway,
    team_id: str,
    member_names: list[str],
    *,
    delete_if_empty: bool = False,
) -> dict:
    """Remove ``member_names`` from the crew team; optionally delete it if empty.

    Only the named members are removed (``update_team(remove=...)``), never a
    non-member the user put on an adopted team. ``delete_if_empty`` deletes the
    team ONLY when removing our members leaves it with none left -- the uninstall
    case for a team Team Hub created. An adopted team with other members is kept.
    """
    teams = gw.teams_list()
    team = _find_team_by_id(teams, team_id)
    if team is None:
        return {"team_id": team_id, "found": False}
    to_remove = [n for n in member_names if n in set(getattr(team, "members", []))]
    deleted = False
    remaining = list(getattr(team, "members", []))
    if to_remove:
        updated = gw.team_update(team_id, remove=to_remove)
        remaining = list(getattr(updated, "members", []))
    if delete_if_empty and not remaining:
        gw.team_delete(team_id)
        deleted = True
    return {
        "team_id": team_id,
        "found": True,
        "removed": to_remove,
        "deleted": deleted,
        "remaining": remaining,
    }


# ---------------------------------------------------------------------------
# Lock helper
# ---------------------------------------------------------------------------


@contextlib.asynccontextmanager
async def hold_config_lock(gw: CrewmateGateway):
    """Hold the gateway config lock around a whole register+team mutation.

    The live lock is an async context manager; a fake may return a plain one.
    Normalises both so the caller writes one ``async with``.
    """
    lock = gw.config_lock()
    cm = lock() if callable(lock) else lock
    if hasattr(cm, "__aenter__"):
        async with cm:
            yield
    else:
        with cm:
            yield
