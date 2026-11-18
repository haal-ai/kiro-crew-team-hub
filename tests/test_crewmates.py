"""Tests for the Kiro Crew 0.9.0 crewmate-teams integration.

Everything runs against an in-memory :class:`FakeGateway` that mimics the Kiro
Crew surface (``config.agents``, ``crew_teams`` store) WITHOUT importing Kiro
Crew or writing a live ``config.json`` / crew-teams document. The team service
side (install record, member specs, stored crew-team id) runs against a scratch
``TeamPaths`` under the repo worktree -- never the real ``~/.kiro``.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from backend import crewmates, routes, team_service


# ---------------------------------------------------------------------------
# In-memory fake of the Kiro Crew gateway surface
# ---------------------------------------------------------------------------


@dataclass
class FakeTeam:
    id: str
    name: str
    members: list = field(default_factory=list)


@dataclass
class FakeAgentConfig:
    kiro_agent: str = ""
    description: str = ""
    triggers: str = ""
    workspace: str = "default"
    memory_store: str = "default"
    source: str = "kirocrew"
    starred: bool = False
    avatar: dict | None = None


class FakeConfig:
    def __init__(self, agents: dict):
        self.agents = agents


class FakeGateway:
    """Mimics the live gateway store with a plain dict + team list.

    Records every create so a test can assert the OWNER source / avatar / shared
    memory store. Enforces the one-team invariant on create/update like the real
    ``crew_teams`` store.
    """

    def __init__(self, agents: dict | None = None, teams: list | None = None):
        self.agents: dict = dict(agents or {})
        self.teams: list[FakeTeam] = list(teams or [])
        self._next_id = 1
        self.persisted: list[str] = []
        self.lock_held = 0  # non-zero while the config lock is held

    def bundle(self) -> crewmates.CrewmateGateway:
        return crewmates.CrewmateGateway(
            config_lock=self._config_lock,
            load_config=lambda: FakeConfig(self.agents),
            agent_names=lambda cfg: set(cfg.agents.keys()),
            make_agent_config=lambda **f: FakeAgentConfig(**f),
            set_agent=lambda cfg, name, agent: cfg.agents.__setitem__(name, agent),
            persist_member=self._persist_member,
            teams_list=lambda: list(self.teams),
            team_create=self._team_create,
            team_update=self._team_update,
            team_delete=self._team_delete,
            delete_crew_records=self._delete_crew_records,
        )

    def _delete_crew_records(self, names):
        assert self.lock_held > 0, "crew-record delete must run under the config lock"
        removed = []
        for n in names:
            if n in self.agents:
                del self.agents[n]
                removed.append(n)
        self.deleted = getattr(self, "deleted", [])
        self.deleted.extend(removed)
        return removed

    def _config_lock(self):
        gw = self

        class _CM:
            async def __aenter__(self_cm):
                gw.lock_held += 1

            async def __aexit__(self_cm, *a):
                gw.lock_held -= 1
                return False

        return _CM()

    def _persist_member(self, cfg, name):
        assert self.lock_held > 0, "persist must run under the config lock"
        self.agents[name] = cfg.agents[name]
        self.persisted.append(name)

    def _new_id(self) -> str:
        tid = f"{self._next_id:012x}"
        self._next_id += 1
        return tid

    def _detach(self, members, keep):
        for t in self.teams:
            if t.id == keep:
                continue
            t.members = [m for m in t.members if m not in members]

    def _team_create(self, name, members):
        assert self.lock_held > 0, "team write must run under the config lock"
        for m in members:
            if m not in self.agents:
                raise crewmates.CrewmateError(f"unknown member {m!r}")
        t = FakeTeam(id=self._new_id(), name=name, members=[])
        self._detach(members, keep=None)
        t.members = list(dict.fromkeys(members))
        self.teams.append(t)
        return t

    def _team_update(self, team_id, *, add=None, remove=None):
        assert self.lock_held > 0
        t = next((x for x in self.teams if x.id == team_id), None)
        if t is None:
            raise crewmates.CrewmateError("team_not_found")
        if remove:
            t.members = [m for m in t.members if m not in remove]
        if add:
            joining = [m for m in add if m not in t.members]
            self._detach(joining, keep=t.id)
            t.members = t.members + joining
        return t

    def _team_delete(self, team_id):
        assert self.lock_held > 0
        self.teams = [x for x in self.teams if x.id != team_id]


# ---------------------------------------------------------------------------
# Scratch TeamPaths + a minimal installed team record
# ---------------------------------------------------------------------------


@pytest.fixture
def scratch():
    repo = Path(__file__).resolve().parent.parent
    d = Path(tempfile.mkdtemp(dir=str(repo), prefix=".crewmate-test-"))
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


def _install_record(paths, *, members: dict, name="Sopra", code="sop"):
    paths.agents_home.mkdir(parents=True, exist_ok=True)
    (paths.teams_home / code).mkdir(parents=True, exist_ok=True)
    subteams = sorted({s for m in members.values() for s in m["subteams"]})
    yml_members = [
        {"name": n, "file": f"agents/{n}.json", "subteams": m["subteams"],
         "triggers": m.get("triggers", ""),
         **({"starred": True} if m.get("starred") else {})}
        for n, m in members.items() if m["role"] == "member"
    ]
    yml_helpers = [
        {"name": n, "file": f"agents/{n}.json", "subteams": m["subteams"]}
        for n, m in members.items() if m["role"] == "helper"
    ]
    team_yml = {
        "code": code, "name": name, "version": "1",
        "subteams": [{"code": s, "name": s} for s in subteams],
        "members": yml_members, "helpers": yml_helpers,
        "appearance": {"tile": "#de2121"},
    }
    import yaml

    (paths.teams_home / code / "team.yml").write_text(yaml.safe_dump(team_yml), encoding="utf-8")
    for n, m in members.items():
        spec = {"name": n, "description": m.get("description", f"{n} desc")}
        p = paths.agent_file(code, n) if m.get("live", True) else (paths.parked_dir(code) / f"{n}.json")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(spec) + "\n", encoding="utf-8")
    rec_members = {
        n: {"role": m["role"], "subteams": m["subteams"], "live": m.get("live", True),
            "tile": "#de2121" if m["role"] == "member" else None}
        for n, m in members.items()
    }
    record = {"teams": {code: {
        "name": name, "version": "1", "enabled": True,
        "subteams": {s: {"enabled": True} for s in subteams},
        "members": rec_members,
    }}}
    team_service._write_record(paths, record)
    return code


MEMBERS = {
    "sop-ba-business-analyst": {"role": "member", "subteams": ["ba"], "triggers": "analyse requirements", "live": True},
    "sop-dev-architect": {"role": "member", "subteams": ["dev"], "triggers": "design architecture", "live": True},
    "sop-dev-helper-bot": {"role": "helper", "subteams": ["dev"], "live": True},
}


def test_workspace_delta_preserves_memory_settings_and_other_teams():
    import copy
    doc = {"workspaces": {"roc": {}}, "agents": {
        "roc-ba-expert": {"workspace": "default", "memory_store": "private-ba", "model": "custom", "triggers": "mine"},
        "sop-dev-expert": {"workspace": "sop", "memory_store": "private-sop"},
    }}
    original = copy.deepcopy(doc)
    assert crewmates.workspace_binding_delta(doc, ["roc-ba-expert"], "roc") == ["roc-ba-expert"]
    original["agents"]["roc-ba-expert"]["workspace"] = "roc"
    assert doc == original
    assert crewmates.workspace_binding_delta(doc, ["roc-ba-expert"], "roc") == []


def test_workspace_delta_validates_whole_batch_before_writing():
    doc = {"workspaces": {"roc": {}}, "agents": {"first": {"workspace": "default"}}}
    with pytest.raises(crewmates.CrewmateError):
        crewmates.workspace_binding_delta(doc, ["first", "missing"], "roc")
    assert doc["agents"]["first"]["workspace"] == "default"
    with pytest.raises(crewmates.CrewmateError):
        crewmates.workspace_binding_delta(doc, ["first"], "unknown")


def test_install_workspace_applies_only_to_new_mates():
    owner = FakeGateway(agents={"existing": FakeAgentConfig(workspace="custom", memory_store="private")})
    gw = owner.bundle()
    gw.list_workspaces = lambda: [{"name": "roc", "path": "/work/roc"}]

    async def run():
        async with crewmates.hold_config_lock(gw):
            crewmates.register_members(gw, [crewmates.MemberSpec("existing"), crewmates.MemberSpec("new")], workspace="roc")

    asyncio.run(run())
    assert owner.agents["new"].workspace == "roc"
    assert owner.agents["existing"].workspace == "custom"
    assert owner.agents["existing"].memory_store == "private"


def test_unknown_workspace_refused_before_creating_mates():
    owner = FakeGateway()
    gw = owner.bundle()
    gw.list_workspaces = lambda: []
    with pytest.raises(crewmates.CrewmateError):
        crewmates.register_members(gw, [crewmates.MemberSpec("new")], workspace="missing")
    assert owner.agents == {}


# ---------------------------------------------------------------------------
# register_members
# ---------------------------------------------------------------------------


def test_register_members_creates_owner_source_rows():
    gw_obj = FakeGateway()
    gw = gw_obj.bundle()
    specs = [
        crewmates.MemberSpec("sop-ba-business-analyst", "BA", "analyse", True,
                             avatar={"kind": "ghost", "traits": {"tile": "#de2121"}}),
        crewmates.MemberSpec("sop-dev-architect", "Arch", "design", True),
    ]

    async def run():
        async with crewmates.hold_config_lock(gw):
            return crewmates.register_members(gw, specs)

    res = asyncio.run(run())
    assert set(res["created"]) == {"sop-ba-business-analyst", "sop-dev-architect"}
    for name in res["created"]:
        rec = gw_obj.agents[name]
        assert rec.source == "kirocrew"
        assert rec.memory_store == "default"
    assert gw_obj.agents["sop-ba-business-analyst"].avatar == {
        "kind": "ghost", "traits": {"tile": "#de2121"}}


def test_register_members_is_idempotent_and_skips_parked():
    gw_obj = FakeGateway(agents={"sop-ba-business-analyst": FakeAgentConfig(source="kirocrew")})
    gw = gw_obj.bundle()
    specs = [
        crewmates.MemberSpec("sop-ba-business-analyst", live=True),
        crewmates.MemberSpec("sop-dev-architect", live=True),
        crewmates.MemberSpec("sop-qa-tester", live=False),
    ]

    async def run():
        async with crewmates.hold_config_lock(gw):
            return crewmates.register_members(gw, specs)

    res = asyncio.run(run())
    assert res["created"] == ["sop-dev-architect"]
    assert res["already_present"] == ["sop-ba-business-analyst"]
    assert "sop-qa-tester" not in gw_obj.agents


# ---------------------------------------------------------------------------
# ensure_team: adopt vs create
# ---------------------------------------------------------------------------


def test_ensure_team_creates_when_absent():
    gw_obj = FakeGateway(agents={"a": FakeAgentConfig(), "b": FakeAgentConfig()})
    gw = gw_obj.bundle()

    async def run():
        async with crewmates.hold_config_lock(gw):
            return crewmates.ensure_team(gw, "Sopra", ["a", "b"])

    res = asyncio.run(run())
    assert res["created"] is True and res["adopted"] is False
    assert len(gw_obj.teams) == 1 and gw_obj.teams[0].name == "Sopra"
    assert set(gw_obj.teams[0].members) == {"a", "b"}


def test_ensure_team_adopts_case_insensitive_name():
    existing = FakeTeam(id="0000000000aa", name="sopra", members=["someone-else"])
    gw_obj = FakeGateway(agents={"a": FakeAgentConfig(), "someone-else": FakeAgentConfig()},
                         teams=[existing])
    gw = gw_obj.bundle()

    async def run():
        async with crewmates.hold_config_lock(gw):
            return crewmates.ensure_team(gw, "Sopra", ["a"])

    res = asyncio.run(run())
    assert res["adopted"] is True and res["created"] is False
    assert res["team_id"] == "0000000000aa"
    assert set(gw_obj.teams[0].members) == {"someone-else", "a"}
    assert len(gw_obj.teams) == 1


def test_ensure_team_prefers_stored_id_over_name():
    stored = FakeTeam(id="0000000000bb", name="Renamed", members=[])
    gw_obj = FakeGateway(agents={"a": FakeAgentConfig()}, teams=[stored])
    gw = gw_obj.bundle()

    async def run():
        async with crewmates.hold_config_lock(gw):
            return crewmates.ensure_team(gw, "Sopra", ["a"], stored_team_id="0000000000bb")

    res = asyncio.run(run())
    assert res["team_id"] == "0000000000bb" and res["adopted"] is False
    assert set(gw_obj.teams[0].members) == {"a"}


# ---------------------------------------------------------------------------
# remove_from_team
# ---------------------------------------------------------------------------


def test_remove_from_team_deletes_when_empty():
    t = FakeTeam(id="0000000000cc", name="Sopra", members=["a", "b"])
    gw_obj = FakeGateway(agents={"a": FakeAgentConfig(), "b": FakeAgentConfig()}, teams=[t])
    gw = gw_obj.bundle()

    async def run():
        async with crewmates.hold_config_lock(gw):
            return crewmates.remove_from_team(gw, "0000000000cc", ["a", "b"], delete_if_empty=True)

    res = asyncio.run(run())
    assert res["deleted"] is True and gw_obj.teams == []


def test_remove_from_team_keeps_adopted_team_with_others():
    t = FakeTeam(id="0000000000dd", name="Sopra", members=["a", "someone-else"])
    gw_obj = FakeGateway(agents={"a": FakeAgentConfig(), "someone-else": FakeAgentConfig()}, teams=[t])
    gw = gw_obj.bundle()

    async def run():
        async with crewmates.hold_config_lock(gw):
            return crewmates.remove_from_team(gw, "0000000000dd", ["a"], delete_if_empty=True)

    res = asyncio.run(run())
    assert res["deleted"] is False
    assert gw_obj.teams[0].members == ["someone-else"]


# ---------------------------------------------------------------------------
# routes orchestration (lifecycle sync + Repair) with the fake gateway injected
# ---------------------------------------------------------------------------


@pytest.fixture
def patched(monkeypatch, scratch):
    paths = _paths(scratch)
    monkeypatch.setattr(routes, "_paths", lambda ctx: paths)
    gw_obj = FakeGateway()
    monkeypatch.setattr(crewmates, "live_gateway", lambda: gw_obj.bundle())
    return paths, gw_obj


def _payload(out):
    # routes._json returns an aiohttp web.Response when aiohttp is importable
    # (the gateway venv), else a {"status", "body"} dict (bare interpreter).
    if isinstance(out, dict) and "body" in out:
        return out["body"]
    body = getattr(out, "body", None) or getattr(out, "text", None)
    if body is None and hasattr(out, "_body"):
        body = out._body
    if isinstance(body, (bytes, bytearray)):
        body = body.decode("utf-8")
    return json.loads(body)


class _Req:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


def test_team_workspace_applies_to_all_members_and_survives_repair(monkeypatch, scratch):
    paths = _paths(scratch)
    monkeypatch.setattr(routes, "_paths", lambda ctx: paths)
    _install_record(paths, members=MEMBERS)
    owner = FakeGateway()
    gw = owner.bundle()
    gw.list_workspaces = lambda: [{"name": "roc", "path": "/work/roc"}]
    def bind(names, workspace):
        for name in names:
            owner.agents[name].workspace = workspace
        return names
    gw.bind_workspace = bind
    monkeypatch.setattr(crewmates, "live_gateway", lambda: gw)
    out = _payload(asyncio.run(routes.handle_team_workspace(_Req({"code": "sop", "workspace": "roc"}), object())))
    assert out["ok"]
    assert set(owner.agents) == {n for n, m in MEMBERS.items() if m["role"] == "member"}
    assert all(a.workspace == "roc" for a in owner.agents.values())
    assert team_service.read_record(paths)["teams"]["sop"]["workspace"] == "roc"
    # Future registration uses the saved workspace, not the old hardcoded default.
    owner.agents.clear()
    result = asyncio.run(routes._register_crewmates(object(), "sop"))
    assert result["registered"]
    assert all(a.workspace == "roc" for a in owner.agents.values())


def test_unknown_install_workspace_fails_before_staging(monkeypatch):
    gw = FakeGateway().bundle()
    gw.list_workspaces = lambda: [{"name": "default", "path": "workspace"}]
    monkeypatch.setattr(crewmates, "live_gateway", lambda: gw)
    def no_staging(*args, **kwargs):
        pytest.fail("Invalid workspace must be rejected before filesystem installation")
    monkeypatch.setattr(team_service, "fetch_to_staging", no_staging)
    out = _payload(asyncio.run(routes.handle_install(_Req({"selections": {"roc": {"workspace": "missing"}}}), object())))
    assert out["ok"] is False
    assert "Unknown workspace" in out["error"]


def test_team_workspace_rejects_unknown_team_before_registration(patched):
    out = _payload(asyncio.run(routes.handle_team_workspace(_Req({"code": "missing", "workspace": "roc"}), object())))
    assert out["ok"] is False
    assert out["error"] == "Team is not installed"


def test_workspace_creation_forwards_original_request_and_host_refusal(monkeypatch):
    import sys
    import types
    request = object()
    denied = object()
    async def host_create(received):
        assert received is request
        return denied
    host = types.ModuleType("kiro_crew.dashboard.file_api.workspaces")
    host.api_workspaces_create = host_create
    monkeypatch.setitem(sys.modules, host.__name__, host)
    assert asyncio.run(routes.handle_workspace_create(request, object())) is denied


def test_workspace_update_forwards_original_request_and_host_refusal(monkeypatch):
    import sys
    import types
    request = object()
    denied = object()
    async def host_update(received):
        assert received is request
        return denied
    host = types.ModuleType("kiro_crew.dashboard.file_api.workspaces")
    host.api_workspaces_update = host_update
    monkeypatch.setitem(sys.modules, host.__name__, host)
    assert asyncio.run(routes.handle_workspace_update(request, object())) is denied


def test_repair_registers_members_and_team(patched):
    paths, gw_obj = patched
    _install_record(paths, members=MEMBERS)
    out = asyncio.run(routes.handle_repair(_Req({"code": "sop"}), object()))
    p = _payload(out)
    assert p["ok"] is True
    r = p["result"]
    assert r["registered"] is True
    assert set(r["members"]["created"]) == {"sop-ba-business-analyst", "sop-dev-architect"}
    assert "sop-dev-helper-bot" not in gw_obj.agents
    assert len(gw_obj.teams) == 1 and gw_obj.teams[0].name == "Sopra"
    assert set(gw_obj.teams[0].members) == {"sop-ba-business-analyst", "sop-dev-architect"}
    assert team_service.get_crew_team_id(paths, "sop") == gw_obj.teams[0].id
    for n in r["members"]["created"]:
        assert gw_obj.agents[n].source == "kirocrew"


def test_repair_is_idempotent(patched):
    paths, gw_obj = patched
    _install_record(paths, members=MEMBERS)
    asyncio.run(routes.handle_repair(_Req({"code": "sop"}), object()))
    tid = team_service.get_crew_team_id(paths, "sop")
    second = asyncio.run(routes.handle_repair(_Req({"code": "sop"}), object()))
    p2 = _payload(second)
    assert p2["result"]["members"]["created"] == []
    assert len(gw_obj.teams) == 1
    assert team_service.get_crew_team_id(paths, "sop") == tid


def test_repair_adopts_existing_sopra_team(patched):
    paths, gw_obj = patched
    gw_obj.teams.append(FakeTeam(id="0000000000ee", name="sopra", members=["outsider"]))
    gw_obj.agents["outsider"] = FakeAgentConfig()
    _install_record(paths, members=MEMBERS)
    out = asyncio.run(routes.handle_repair(_Req({"code": "sop"}), object()))
    p = _payload(out)
    assert p["result"]["team"]["adopted"] is True
    assert len(gw_obj.teams) == 1
    assert "outsider" in gw_obj.teams[0].members


def test_subteam_disable_parks_member_removes_from_team(patched):
    paths, gw_obj = patched
    _install_record(paths, members=MEMBERS)
    asyncio.run(routes.handle_repair(_Req({"code": "sop"}), object()))
    assert set(gw_obj.teams[0].members) == {"sop-ba-business-analyst", "sop-dev-architect"}
    out = asyncio.run(
        routes.handle_subteam(_Req({"code": "sop", "subteam": "dev", "enabled": False}), object())
    )
    p = _payload(out)
    assert p["ok"] is True
    assert gw_obj.teams[0].members == ["sop-ba-business-analyst"]


def test_uninstall_removes_members_and_deletes_team(patched):
    paths, gw_obj = patched
    _install_record(paths, members=MEMBERS)
    asyncio.run(routes.handle_repair(_Req({"code": "sop"}), object()))
    assert len(gw_obj.teams) == 1
    # Registration created owner crew records for the two MEMBERS.
    assert "sop-ba-business-analyst" in gw_obj.agents
    assert "sop-dev-architect" in gw_obj.agents
    out = asyncio.run(
        routes.handle_uninstall(_Req({"code": "sop", "purge_payload": True}), object())
    )
    p = _payload(out)
    assert p["ok"] is True
    assert gw_obj.teams == []
    # Bug 1: uninstall ALSO removes the team's config.json crew records, so a
    # reinstall is not refused with "collides with: config.json crew".
    assert "sop-ba-business-analyst" not in gw_obj.agents
    assert "sop-dev-architect" not in gw_obj.agents
    removed = (p.get("crewmates") or {}).get("crew_records_removed") or {}
    assert set(removed.get("removed") or []) == {"sop-ba-business-analyst", "sop-dev-architect"}


def test_uninstall_removes_config_records_even_without_crew_team(patched):
    # A team installed before a crew-team id was stored still has its config.json
    # crew records dropped on uninstall (the no-stored-id branch).
    paths, gw_obj = patched
    _install_record(paths, members=MEMBERS)
    asyncio.run(routes.handle_repair(_Req({"code": "sop"}), object()))
    # Forget the stored crew-team id to hit the `not stored_id` return path.
    team_service.set_crew_team_id(paths, "sop", None)
    out = asyncio.run(
        routes.handle_uninstall(_Req({"code": "sop", "purge_payload": True}), object())
    )
    p = _payload(out)
    assert p["ok"] is True
    assert "sop-ba-business-analyst" not in gw_obj.agents
    assert "sop-dev-architect" not in gw_obj.agents


def test_deregister_members_only_touches_named(patched):
    # deregister_members removes ONLY the names passed; a foreign agent is kept.
    paths, gw_obj = patched
    _install_record(paths, members=MEMBERS)
    asyncio.run(routes.handle_repair(_Req({"code": "sop"}), object()))
    gw_obj.agents["user-own-agent"] = FakeAgentConfig()
    gw = gw_obj.bundle()

    async def run():
        async with crewmates.hold_config_lock(gw):
            return crewmates.deregister_members(gw, ["sop-dev-architect"])

    res = asyncio.run(run())
    assert res["removed"] == ["sop-dev-architect"]
    assert "sop-dev-architect" not in gw_obj.agents
    assert "user-own-agent" in gw_obj.agents  # never touched
    assert "sop-ba-business-analyst" in gw_obj.agents  # not named, so kept


def test_deregister_members_without_gateway_callable():
    # An older gateway bundle with no delete_crew_records removes nothing.
    gw = crewmates.CrewmateGateway(
        config_lock=lambda: None, load_config=lambda: None,
        agent_names=lambda cfg: set(), make_agent_config=lambda **f: None,
        set_agent=lambda *a: None, persist_member=lambda *a: None,
        teams_list=lambda: [], team_create=lambda *a: None,
        team_update=lambda *a, **k: None, team_delete=lambda *a: None,
    )
    assert gw.delete_crew_records is None
    res = crewmates.deregister_members(gw, ["sop-dev-architect"])
    assert res["removed"] == []


def test_missing_gateway_degrades_without_failing(monkeypatch, scratch):
    paths = _paths(scratch)
    monkeypatch.setattr(routes, "_paths", lambda ctx: paths)
    monkeypatch.setattr(crewmates, "live_gateway", lambda: None)
    _install_record(paths, members=MEMBERS)
    out = asyncio.run(routes.handle_repair(_Req({"code": "sop"}), object()))
    p = _payload(out)
    assert p["ok"] is True
    assert p["result"]["registered"] is False
    assert "hint" in p["result"]


def test_repair_no_source_surfaces_visible_warning(patched):
    # Bug 2(a): the _install_record helper writes NO ``source`` and adds no
    # configured source, so Repair cannot re-stage. The route must NOT report a
    # plain success: it sets update_applied=False and a clear warning.
    paths, gw_obj = patched
    _install_record(paths, members=MEMBERS)
    out = asyncio.run(routes.handle_repair(_Req({"code": "sop"}), object()))
    p = _payload(out)
    assert p["ok"] is True
    assert p["update_applied"] is False
    assert "no source recorded" in p["warning"].lower()
    assert "sources" in p["warning"].lower()
    # the crewmates were still re-registered (not a hard failure)
    assert (p.get("result") or {}).get("registered") is True


def test_repair_with_source_reports_update_applied(patched, scratch):
    # The positive side: when a source IS configured and matches, Repair applies
    # the update and reports update_applied=True (no warning).
    paths, gw_obj = patched
    _install_record(paths, members=MEMBERS)
    # Build a real matching source repo and register it as a configured source.
    import yaml as _yaml

    src = scratch / "sop-src"
    (src / "agents").mkdir(parents=True, exist_ok=True)
    (src / "prompts").mkdir(parents=True, exist_ok=True)
    for n, m in MEMBERS.items():
        (src / "agents" / f"{n}.json").write_text(
            json.dumps({"name": n, "description": f"{n} desc", "tools": ["read"]}),
            encoding="utf-8",
        )
    subs = sorted({s for m in MEMBERS.values() for s in m["subteams"]})
    yml = {
        "code": "sop", "name": "Sopra", "version": "2",
        "subteams": [{"code": s, "name": s} for s in subs],
        "members": [
            {"name": n, "file": f"agents/{n}.json", "subteams": m["subteams"],
             "triggers": m.get("triggers", "")}
            for n, m in MEMBERS.items() if m["role"] == "member"
        ],
        "helpers": [
            {"name": n, "file": f"agents/{n}.json", "subteams": m["subteams"]}
            for n, m in MEMBERS.items() if m["role"] == "helper"
        ],
    }
    (src / "team.yml").write_text(_yaml.safe_dump(yml), encoding="utf-8")
    team_service.add_source(paths, str(src))

    out = asyncio.run(routes.handle_repair(_Req({"code": "sop"}), object()))
    p = _payload(out)
    assert p["ok"] is True
    assert p["update_applied"] is True
    assert "warning" not in p
    # The record now carries a source (apply_team records the staged repo dir),
    # so a subsequent Repair resolves it directly instead of re-scanning.
    assert team_service.read_record(paths)["teams"]["sop"].get("source")


def test_member_specs_exclude_helpers_and_carry_avatar(patched):
    paths, gw_obj = patched
    _install_record(paths, members=MEMBERS)
    specs = team_service.member_specs_for_team(paths, "sop")
    names = {s.name for s in specs}
    assert names == {"sop-ba-business-analyst", "sop-dev-architect"}
    for s in specs:
        assert s.avatar and s.avatar["kind"] == "ghost"
        assert s.avatar["traits"]["tile"] == "#de2121"
        assert s.triggers


# ---------------------------------------------------------------------------
# Merge with the Oct-1 stars/triggers feature: star + triggers at create time
# ---------------------------------------------------------------------------


STARRED_MEMBERS = {
    "sop-ba-business-analyst": {"role": "member", "subteams": ["ba"],
                                "triggers": "analyse requirements", "live": True, "starred": True},
    "sop-dev-architect": {"role": "member", "subteams": ["dev"],
                          "triggers": "design architecture", "live": True, "starred": False},
}


def test_star_and_triggers_set_at_create(patched):
    paths, gw_obj = patched
    _install_record(paths, members=STARRED_MEMBERS)
    asyncio.run(routes.handle_repair(_Req({"code": "sop"}), object()))
    ba = gw_obj.agents["sop-ba-business-analyst"]
    arch = gw_obj.agents["sop-dev-architect"]
    # Star comes from the team.yml default (seeded into the install record).
    assert getattr(ba, "starred", False) is True
    assert getattr(arch, "starred", False) is False
    # Triggers written at create (members only).
    assert ba.triggers == "analyse requirements"
    assert arch.triggers == "design architecture"
    # Owner source on every row — the prune keeps them.
    assert ba.source == "kirocrew" and arch.source == "kirocrew"


def test_repair_reports_crew_fields(patched):
    paths, gw_obj = patched
    _install_record(paths, members=STARRED_MEMBERS)
    out = asyncio.run(routes.handle_repair(_Req({"code": "sop"}), object()))
    p = _payload(out)
    # The merged orchestrator runs apply_team_crew_fields and returns its result.
    assert "crew_fields" in p["result"]
    assert p["result"]["crew_fields"]["ok"] is True
