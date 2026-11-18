"""Tests for Team Hub self-repair after a Kiro Crew upgrade.

Everything runs against injected fakes -- a fake :class:`SelfRepairGateway`
(version, settle signal, registry, crew-team membership, notification) and a
scratch :class:`TeamPaths` under the repo worktree. No test imports Kiro Crew,
writes a live ``config.json`` / crew-teams document, or reads the real
``~/.kiro``.

The required cases, each pinned below:

* upgrade + missing  -> repaired + notified, version stored
* same version + missing -> banner only, NO re-add
* first run (no stored version) -> store version, banner only, NO auto-repair
* check failure -> backend still loads (run_check never raises)
* ordering vs the prune pass -> the check awaits the fake settle signal before
  it reads the registry (a check that ran early would see the pre-prune roster)
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

import pytest

from backend import self_repair, team_service


# ---------------------------------------------------------------------------
# Scratch paths + a minimal installed record
# ---------------------------------------------------------------------------


@pytest.fixture
def scratch():
    repo = Path(__file__).resolve().parent.parent
    d = Path(tempfile.mkdtemp(dir=str(repo), prefix=".selfrepair-test-"))
    yield d
    import shutil

    shutil.rmtree(d, ignore_errors=True)


def _paths(scratch: Path) -> team_service.TeamPaths:
    return team_service.TeamPaths(
        agents_home=scratch / "agents",
        teams_home=scratch / "teams",
        config_path=scratch / "config.json",
        data_dir=scratch / "data",
    )


def _install_record(paths, *, members, code="sop", name="Sopra", crew_team_id=None):
    """Write a minimal install record with the given members (name -> info)."""
    rec_members = {
        n: {
            "role": m.get("role", "member"),
            "subteams": m.get("subteams", ["ba"]),
            "live": m.get("live", True),
            "tile": "#de2121" if m.get("role", "member") == "member" else None,
        }
        for n, m in members.items()
    }
    team = {
        "name": name,
        "version": "1",
        "enabled": True,
        "subteams": {"ba": {"enabled": True}},
        "members": rec_members,
    }
    if crew_team_id:
        team["crew_team_id"] = crew_team_id
    team_service._write_record(paths, {"teams": {code: team}})
    return code


# ---------------------------------------------------------------------------
# Fake gateway
# ---------------------------------------------------------------------------


class FakeSettle:
    """An awaitable settle signal with an observable 'has it fired yet' flag.

    ``wait()`` blocks until ``fire()`` is called, so a test can assert the check
    read the registry ONLY AFTER the signal fired (the prune-ordering property).
    """

    def __init__(self, start_set: bool = True):
        self._event = asyncio.Event()
        if start_set:
            self._event.set()
        self.waited = False

    async def wait(self):
        self.waited = True
        await self._event.wait()

    def fire(self):
        self._event.set()


def _fake_gateway(
    *,
    version="0.9.0",
    settle=None,
    registry=(),
    team_members=(),
    notify_sink=None,
):
    settle = settle if settle is not None else FakeSettle(start_set=True)
    sink = notify_sink if notify_sink is not None else []

    def _notify(title, body):
        sink.append((title, body))
        return True

    gw = self_repair.SelfRepairGateway(
        running_version=lambda: version,
        await_settled=settle.wait,
        registry_names=lambda: set(registry),
        team_member_names=lambda _tid: set(team_members),
        notify=_notify,
    )
    return gw, sink, settle


async def _noop_repair(code):  # a repair that records nothing but succeeds
    return {"registered": True, "members": {"created": []}, "team": {}}


# ===========================================================================
# Pure decision logic (every branch, no loop / gateway)
# ===========================================================================


def test_decide_first_run_never_repairs():
    drift = self_repair.TeamDrift(code="sop", missing_members=["sop-x"])
    d = self_repair.decide(first_run=True, version_changed=True, drift=drift)
    assert d.action == "first_run"
    assert d.repair is False and d.notify is False
    assert d.show_banner is True  # banner shows the missing member


def test_decide_upgrade_with_missing_repairs_and_notifies():
    drift = self_repair.TeamDrift(code="sop", missing_members=["sop-x", "sop-y"])
    d = self_repair.decide(first_run=False, version_changed=True, drift=drift)
    assert d.action == "upgrade_repair"
    assert d.repair is True and d.notify is True and d.show_banner is True


def test_decide_same_version_with_missing_is_banner_only():
    drift = self_repair.TeamDrift(code="sop", missing_members=["sop-x"])
    d = self_repair.decide(first_run=False, version_changed=False, drift=drift)
    assert d.action == "same_version_banner"
    assert d.repair is False and d.notify is False and d.show_banner is True


def test_decide_no_missing_no_repair():
    drift = self_repair.TeamDrift(code="sop")  # nothing missing
    d = self_repair.decide(first_run=False, version_changed=True, drift=drift)
    assert d.repair is False and d.notify is False
    assert d.action == "upgrade_no_drift"


def test_decide_team_only_drift_shows_banner_no_repair():
    drift = self_repair.TeamDrift(code="sop", team_drift=["sop-x"])
    d = self_repair.decide(first_run=False, version_changed=True, drift=drift)
    assert d.repair is False and d.show_banner is True


# ===========================================================================
# detect_drift
# ===========================================================================


def test_detect_drift_missing_and_team(scratch):
    paths = _paths(scratch)
    _install_record(paths, members={
        "sop-a": {"live": True}, "sop-b": {"live": True},
        "sop-parked": {"live": False},
    })
    # registry has a + b; team has only a. b is missing-from-registry? No: it IS
    # in the registry, but off the team -> team_drift. parked is ignored.
    drift = self_repair.detect_drift(paths, "sop", registry={"sop-a", "sop-b"},
                                     team_members={"sop-a"})
    assert drift.missing_members == []
    assert drift.team_drift == ["sop-b"]


def test_detect_drift_missing_not_double_counted(scratch):
    paths = _paths(scratch)
    _install_record(paths, members={"sop-a": {"live": True}, "sop-b": {"live": True}})
    # b is missing from the registry entirely -> only missing_members, not also
    # team_drift (it cannot be on a team before it is registered).
    drift = self_repair.detect_drift(paths, "sop", registry={"sop-a"}, team_members={"sop-a"})
    assert drift.missing_members == ["sop-b"]
    assert drift.team_drift == []


def test_detect_drift_ignores_parked_members(scratch):
    paths = _paths(scratch)
    _install_record(paths, members={"sop-a": {"live": True}, "sop-parked": {"live": False}})
    drift = self_repair.detect_drift(paths, "sop", registry={"sop-a"}, team_members={"sop-a"})
    assert not drift.has_drift


# ===========================================================================
# Required scenarios (whole run_check)
# ===========================================================================


def test_upgrade_with_missing_repairs_notifies_and_stores(scratch):
    paths = _paths(scratch)
    _install_record(paths, members={"sop-a": {"live": True}, "sop-b": {"live": True}},
                    crew_team_id="team-1")
    # Team Hub last saw 0.8.0; now running 0.9.0. Registry is missing sop-b.
    self_repair.set_stored_version(paths, "0.8.0")
    gw, sink, _ = _fake_gateway(version="0.9.0", registry={"sop-a"}, team_members={"sop-a"})

    repaired = []

    async def repair_fn(code):
        repaired.append(code)
        return {"registered": True, "members": {"created": ["sop-b"]}, "team": {"adopted": False}}

    res = asyncio.run(self_repair.run_check(gw, paths, repair_fn=repair_fn))

    assert res["ran"] is True
    team_res = res["teams"]["sop"]
    assert team_res["action"] == "upgrade_repair"
    assert team_res["missing_members"] == ["sop-b"]
    assert "auto_repair" in team_res and team_res["auto_repair"]["result"]["registered"] is True
    assert team_res["notified"] is True
    assert repaired == ["sop"]
    # One notification, naming the count and the new version.
    assert len(sink) == 1
    title, body = sink[0]
    assert "Sopra" in title and "0.9.0" in body and "1 Sopra member" in body
    # Version is advanced to the running one.
    assert self_repair.stored_version(paths) == "0.9.0"


def test_same_version_with_missing_is_banner_only_no_readd(scratch):
    paths = _paths(scratch)
    _install_record(paths, members={"sop-a": {"live": True}, "sop-b": {"live": True}},
                    crew_team_id="team-1")
    self_repair.set_stored_version(paths, "0.9.0")  # SAME as running
    gw, sink, _ = _fake_gateway(version="0.9.0", registry={"sop-a"}, team_members={"sop-a"})

    repaired = []

    async def repair_fn(code):
        repaired.append(code)
        return {}

    res = asyncio.run(self_repair.run_check(gw, paths, repair_fn=repair_fn))
    team_res = res["teams"]["sop"]
    assert team_res["action"] == "same_version_banner"
    assert team_res["show_banner"] is True
    assert team_res["missing_members"] == ["sop-b"]
    assert "auto_repair" not in team_res
    assert repaired == []          # NOT re-added
    assert sink == []              # no notification
    assert self_repair.stored_version(paths) == "0.9.0"


def test_first_run_stores_version_banner_only_no_repair(scratch):
    paths = _paths(scratch)
    _install_record(paths, members={"sop-a": {"live": True}, "sop-b": {"live": True}},
                    crew_team_id="team-1")
    # No stored version at all (this install).
    assert self_repair.stored_version(paths) is None
    gw, sink, _ = _fake_gateway(version="0.9.0", registry={"sop-a"}, team_members={"sop-a"})

    repaired = []

    async def repair_fn(code):
        repaired.append(code)
        return {}

    res = asyncio.run(self_repair.run_check(gw, paths, repair_fn=repair_fn))
    team_res = res["teams"]["sop"]
    assert team_res["action"] == "first_run"
    assert team_res["show_banner"] is True       # banner shows the missing member
    assert repaired == []                         # NOT auto-repaired on first run
    assert sink == []
    # The version IS stored now, so the NEXT start is no longer a first run.
    assert self_repair.stored_version(paths) == "0.9.0"


def test_no_drift_stores_version_quietly(scratch):
    paths = _paths(scratch)
    _install_record(paths, members={"sop-a": {"live": True}}, crew_team_id="team-1")
    self_repair.set_stored_version(paths, "0.8.0")
    gw, sink, _ = _fake_gateway(version="0.9.0", registry={"sop-a"}, team_members={"sop-a"})

    res = asyncio.run(self_repair.run_check(gw, paths, repair_fn=_noop_repair))
    team_res = res["teams"]["sop"]
    assert team_res["action"] == "upgrade_no_drift"
    assert team_res["show_banner"] is False
    assert sink == []
    assert self_repair.stored_version(paths) == "0.9.0"


# ===========================================================================
# Check failure never blocks the backend
# ===========================================================================


def test_check_failure_does_not_raise(scratch):
    paths = _paths(scratch)
    _install_record(paths, members={"sop-a": {"live": True}, "sop-b": {"live": True}})
    self_repair.set_stored_version(paths, "0.8.0")

    def boom():
        raise RuntimeError("registry read blew up")

    gw = self_repair.SelfRepairGateway(
        running_version=lambda: "0.9.0",
        await_settled=FakeSettle(start_set=True).wait,
        registry_names=boom,        # the per-team check raises
        team_member_names=lambda _t: set(),
        notify=lambda *_: True,
    )
    # run_check must swallow it and still return (and still advance the version).
    res = asyncio.run(self_repair.run_check(gw, paths, repair_fn=_noop_repair))
    assert res["ran"] is True
    assert "error" in res["teams"]["sop"]
    # Version still advanced -- the backend loaded, the check just couldn't judge.
    assert self_repair.stored_version(paths) == "0.9.0"


def test_run_check_catches_top_level_failure(scratch, monkeypatch):
    paths = _paths(scratch)
    _install_record(paths, members={"sop-a": {"live": True}})

    gw, _, _ = _fake_gateway(version="0.9.0", registry={"sop-a"})

    # Make read_record itself blow up to exercise the OUTER guard.
    monkeypatch.setattr(team_service, "read_record", lambda _p: (_ for _ in ()).throw(IOError("x")))
    res = asyncio.run(self_repair.run_check(gw, paths, repair_fn=_noop_repair))
    assert res["ran"] is False and "error" in res


# ===========================================================================
# Ordering vs the prune pass (the fake settle signal)
# ===========================================================================


def test_check_waits_for_prune_settle_before_reading_registry(scratch):
    """The check must read the registry only AFTER the settle signal fires.

    A registry reader that recorded WHEN it was called proves the ordering: with
    the settle signal still clear the reader must not have run; once fired, the
    whole check runs and sees the post-prune roster.
    """
    paths = _paths(scratch)
    _install_record(paths, members={"sop-a": {"live": True}, "sop-b": {"live": True}},
                    crew_team_id="team-1")
    self_repair.set_stored_version(paths, "0.8.0")

    settle = FakeSettle(start_set=False)   # NOT settled yet
    read_order = {"registry_read": False}

    def registry_names():
        # Must only be reached after settle.fire(); assert the signal was awaited.
        assert settle.waited, "registry read before awaiting the settle signal"
        read_order["registry_read"] = True
        return {"sop-a"}  # post-prune roster: sop-b was pruned

    gw = self_repair.SelfRepairGateway(
        running_version=lambda: "0.9.0",
        await_settled=settle.wait,
        registry_names=registry_names,
        team_member_names=lambda _t: {"sop-a"},
        notify=lambda *_: True,
    )

    async def drive():
        task = asyncio.ensure_future(
            self_repair.run_check(gw, paths, repair_fn=_noop_repair)
        )
        # Give the task a chance to run up to the settle wait.
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert read_order["registry_read"] is False, "registry read before prune settled"
        settle.fire()
        return await task

    res = asyncio.run(drive())
    assert read_order["registry_read"] is True
    assert res["ran"] is True
    # It saw sop-b missing (pruned) and, because the version changed, repaired.
    assert res["teams"]["sop"]["missing_members"] == ["sop-b"]
    assert res["teams"]["sop"]["action"] == "upgrade_repair"


def test_settle_timeout_skips_check_without_raising(scratch, monkeypatch):
    paths = _paths(scratch)
    _install_record(paths, members={"sop-a": {"live": True}})
    self_repair.set_stored_version(paths, "0.8.0")

    settle = FakeSettle(start_set=False)   # never fires
    gw = self_repair.SelfRepairGateway(
        running_version=lambda: "0.9.0",
        await_settled=settle.wait,
        registry_names=lambda: {"sop-a"},
        team_member_names=lambda _t: set(),
        notify=lambda *_: True,
    )
    # Shrink the cap so the test is fast.
    monkeypatch.setattr(self_repair, "_SETTLE_WAIT_CAP_S", 0.05)
    res = asyncio.run(self_repair.run_check(gw, paths, repair_fn=_noop_repair))
    assert res["ran"] is False and "timed out" in (res.get("reason") or "")
    # Version NOT advanced -- the check did not run, so nothing is recorded.
    assert self_repair.stored_version(paths) == "0.8.0"


# ===========================================================================
# State persistence + the GET /teams read side
# ===========================================================================


def test_state_roundtrip_and_view(scratch):
    paths = _paths(scratch)
    _install_record(paths, members={"sop-a": {"live": True}, "sop-b": {"live": True}},
                    crew_team_id="team-1")
    self_repair.set_stored_version(paths, "0.8.0")
    gw, _, _ = _fake_gateway(version="0.9.0", registry={"sop-a"}, team_members={"sop-a"})
    asyncio.run(self_repair.run_check(gw, paths, repair_fn=_noop_repair))

    view = self_repair.self_repair_view(paths)
    assert view["kirocrew_version"] == "0.9.0"
    assert "sop" in view["teams"]
    assert view["teams"]["sop"]["missing_members"] == ["sop-b"]
    # The state file is real JSON on disk.
    on_disk = json.loads((paths.data_dir / self_repair.STATE_FILENAME).read_text())
    assert on_disk["kirocrew_version"] == "0.9.0"


def test_read_state_tolerates_missing_and_garbage(scratch):
    paths = _paths(scratch)
    # No file yet.
    assert self_repair.read_state(paths) == {"kirocrew_version": None, "teams": {}}
    # Garbage file.
    (paths.data_dir).mkdir(parents=True, exist_ok=True)
    (paths.data_dir / self_repair.STATE_FILENAME).write_text("not json{", encoding="utf-8")
    s = self_repair.read_state(paths)
    assert s["kirocrew_version"] is None and s["teams"] == {}


# ===========================================================================
# GET /teams merges the self-repair view
# ===========================================================================


def test_get_teams_includes_self_repair(scratch, monkeypatch):
    from backend import routes

    paths = _paths(scratch)
    monkeypatch.setattr(routes, "_paths", lambda ctx: paths)
    _install_record(paths, members={"sop-a": {"live": True}, "sop-b": {"live": True}},
                    crew_team_id="team-1")
    self_repair.set_stored_version(paths, "0.8.0")
    gw, _, _ = _fake_gateway(version="0.9.0", registry={"sop-a"}, team_members={"sop-a"})
    asyncio.run(self_repair.run_check(gw, paths, repair_fn=_noop_repair))

    out = asyncio.run(routes.handle_teams_list(object(), object()))
    body = out["body"] if isinstance(out, dict) and "body" in out else _decode(out)
    assert body["kirocrew_version"] == "0.9.0"
    sr = body["teams"]["sop"]["self_repair"]
    assert sr["missing_members"] == ["sop-b"]


def _decode(out):
    body = getattr(out, "body", None)
    if isinstance(body, (bytes, bytearray)):
        return json.loads(body.decode("utf-8"))
    if hasattr(out, "text"):
        return json.loads(out.text)
    raise AssertionError("cannot decode response")


# ===========================================================================
# on_startup hook: returns fast, spawns ONE detached task anchored on http_app,
# never raises on a degraded ctx
# ===========================================================================


class _FakeApp(dict):
    """A minimal aiohttp-Application stand-in: a mutable mapping with setdefault."""


class _FakeEvent:
    async def wait(self):
        return  # already settled


class _FakeState:
    crewmate_prune_settled = _FakeEvent()
    notification_bus = None
    notification_rate_limiter = None


def test_on_startup_no_http_app_returns_without_raising():
    class Ctx:
        http_app = None
        config = {}
        data_dir = None
        logger = __import__("logging").getLogger("t")

    asyncio.run(self_repair.on_startup(Ctx()))  # must not raise


def test_on_startup_unusable_state_returns_without_raising():
    class Ctx:
        http_app = _FakeApp(state=None)
        config = {}
        data_dir = None
        logger = __import__("logging").getLogger("t")

    asyncio.run(self_repair.on_startup(Ctx()))  # must not raise


def test_on_startup_spawns_one_detached_task(scratch):
    app = _FakeApp(state=_FakeState())

    class Ctx:
        http_app = app
        config = {
            "data_dir": str(scratch / "data"),
            "agents_home": str(scratch / "agents"),
            "teams_home": str(scratch / "teams"),
            "config_path": str(scratch / "config.json"),
        }
        data_dir = scratch / "data"
        logger = __import__("logging").getLogger("t")

    async def drive():
        await self_repair.on_startup(Ctx())      # returns fast
        tasks = app.get("_team_hub_self_repair_tasks")
        assert tasks is not None and len(tasks) == 1
        await asyncio.gather(*list(tasks))        # let the detached task finish
        # done-callback discards it from the anchor set
        assert len(app.get("_team_hub_self_repair_tasks", set())) == 0

    asyncio.run(drive())
