"""Tests for the team CAPTAIN in Team Hub (backend.team_service).

A captain (team.yml ``role: captain``, ``base: kirocrew-conductor``) is not
installed from its repo file: the repo ships an inert overlay + a prompt
addendum, and install builds the real spec from the INSTALLED base agent.

Covered:
  * install of the real crew-team-sopra working tree against a fake base:
    tools / MCP servers / hooks / permissions come ONLY from the base, the
    prompt is base + addendum, identity comes from the overlay, record carries
    team_role + base, the overlay is kept in the payload
  * a missing base refuses the install and rolls everything back
  * validation: base allowlist, inert overlay, one captain, nobody delegates
    to the captain, helpers take no role
  * refresh_captains: rebuilds on a base change (live and parked), no-op
    otherwise

Scratch dirs live under the app repo (``.team-test-scratch/``), never under
the real ``~/.kiro``.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import team_service as ts
from backend.team_service import TeamError, TeamPaths

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SCRATCH = _REPO_ROOT / ".team-test-scratch"
_SOPRA = _REPO_ROOT.parent / "crew-team-sopra"

BASE = {
    "name": "kirocrew-conductor",
    "description": "base conductor",
    "model": "auto",
    "tools": ["execute_bash", "fs_read", "session", "@kirocrew-core", "@kirocrew-dashboard",
              "@kirocrew-work"],
    "allowedTools": ["session", "@kirocrew-dashboard/session_create"],
    "resources": ["file://.kiro/steering/**/*.md"],
    "includeMcpJson": False,
    "hooks": {"postToolUse": [{"matcher": "execute_bash", "command": "audit"}]},
    "prompt": "# Kiro Crew Conductor\n\nBASE PROMPT BODY\n",
    "mcpServers": {
        "kirocrew-core": {"command": "/x/kirocrew", "args": ["mcp-core"]},
        "kirocrew-dashboard": {"command": "/x/kirocrew", "args": ["mcp-dashboard"]},
        "kirocrew-work": {"command": "/x/kirocrew", "args": ["mcp-work"]},
    },
    "permissions": {"rules": [{"capability": "mcp", "match": ["kirocrew-dashboard/session_create"],
                               "effect": "allow"}]},
}


def test_captain_prompt_uses_team_identity_and_preserves_dispatch_targets():
    base = json.loads(json.dumps(BASE))
    base["prompt"] = (
        "# Kiro Crew Conductor\n\nYou are `kirocrew-conductor`. Own the goal.\n"
        "Dispatch `kirocrew-worker` or `kirocrew-conductor` for child work.\n"
    )
    original = json.loads(json.dumps(base))
    spec = ts.build_captain_spec(
        base,
        name="roc-pm-project-manager",
        description="ROC Project Manager",
        addendum="Use the ROC expert routing.",
    )
    assert spec["prompt"].startswith(
        "# roc-pm-project-manager\n\nYou are `roc-pm-project-manager`. Own the goal.\n"
    )
    assert "You are `kirocrew-conductor`." not in spec["prompt"]
    assert "Dispatch `kirocrew-worker` or `kirocrew-conductor`" in spec["prompt"]
    assert spec["prompt"].endswith("Use the ROC expert routing.\n")
    for key in ("tools", "mcpServers", "allowedTools", "hooks", "permissions", "model"):
        assert spec[key] == base[key]
    assert base == original


@pytest.fixture
def scratch():
    _SCRATCH.mkdir(parents=True, exist_ok=True)
    d = Path(tempfile.mkdtemp(dir=str(_SCRATCH)))
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def paths(scratch):
    p = TeamPaths(
        agents_home=scratch / "agents",
        teams_home=scratch / "teams",
        config_path=scratch / "config.json",
        data_dir=scratch / "appdata",
    )
    p.agents_home.mkdir(parents=True, exist_ok=True)
    p.data_dir.mkdir(parents=True, exist_ok=True)
    return p


def _write_base(paths: TeamPaths, spec: dict | None = None) -> Path:
    f = paths.agents_home / "kirocrew-conductor.json"
    f.write_text(json.dumps(spec or BASE, indent=2), encoding="utf-8")
    return f


# ---------------------------------------------------------------------------
# A small synthetic repo with a captain
# ---------------------------------------------------------------------------


def make_captain_repo(root: Path, *, base="kirocrew-conductor", overlay_extra=None,
                      second_captain=False, delegate_to_captain=False,
                      helper_role=False) -> Path:
    repo = root / "crew-team-tst"
    for d in ("agents", "prompts", "skills"):
        (repo / d).mkdir(parents=True, exist_ok=True)

    def captain(name):
        ov = {"name": name, "description": f"{name} the captain",
              "prompt": f"file://{ts.PLACEHOLDER_TEAM_ROOT}/prompts/{name}.md",
              "tools": [], "resources": []}
        ov.update(overlay_extra or {})
        (repo / "agents" / f"tst-{name}.json").write_text(json.dumps(ov), encoding="utf-8")
        (repo / "prompts" / f"{name}.md").write_text(f"# {name} ADDENDUM\n", encoding="utf-8")
        return {"name": name, "file": f"agents/tst-{name}.json", "role": "captain",
                "base": base, "subteams": ["dev"], "triggers": "talk to the team"}

    lead = {"name": "tst-dev-lead", "file": "agents/tst-tst-dev-lead.json", "role": "lead",
            "subteams": ["dev"], "triggers": "do the work",
            "delegates_to": ["tst-dev-helper"] + (["tst-dev-lead-captain"] if delegate_to_captain else [])}
    (repo / "agents" / "tst-tst-dev-lead.json").write_text(json.dumps({
        "name": "tst-dev-lead", "description": "lead", "tools": ["read", "subagent"],
        "toolsSettings": {"crew": {"availableAgents": ["tst-dev-helper"]}},
        "prompt": f"file://{ts.PLACEHOLDER_TEAM_ROOT}/prompts/tst-dev-lead.md"}), encoding="utf-8")
    (repo / "prompts" / "tst-dev-lead.md").write_text("# lead\n", encoding="utf-8")
    helper = {"name": "tst-dev-helper", "file": "agents/tst-tst-dev-helper.json", "subteams": ["dev"]}
    if helper_role:
        helper["role"] = "lead"
    (repo / "agents" / "tst-tst-dev-helper.json").write_text(json.dumps({
        "name": "tst-dev-helper", "description": "helper", "tools": ["read"],
        "prompt": f"file://{ts.PLACEHOLDER_TEAM_ROOT}/prompts/tst-dev-helper.md"}), encoding="utf-8")
    (repo / "prompts" / "tst-dev-helper.md").write_text("# helper\n", encoding="utf-8")

    members = [captain("tst-dev-lead-captain")]
    if second_captain:
        members.append(captain("tst-dev-cap-two"))
    members.append(lead)
    manifest = {
        "code": "tst", "name": "Test", "version": "1", "description": "t",
        "subteams": [{"code": "dev", "name": "Dev"}],
        "members": members, "helpers": [helper], "skills": [], "rules": [], "hooks": [],
    }
    (repo / "team.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    return repo


# ---------------------------------------------------------------------------
# Install of the REAL sopra repo against a fake base
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not (_SOPRA / "team.yml").is_file(), reason="crew-team-sopra not checked out")
def test_install_real_sopra_builds_captain_from_base(paths):
    _write_base(paths)
    m = ts.load_manifest(_SOPRA)
    assert ts.validate_manifest(m) == []
    ts.install_team(paths, m)

    cap_file = paths.agent_file("sop", "sop-hub-lead-captain")
    spec = json.loads(cap_file.read_text(encoding="utf-8"))
    assert spec["name"] == "sop-hub-lead-captain"
    assert spec["description"].startswith("Sopra team captain")
    # capabilities: exactly the base's, nothing from the overlay
    for key in ("tools", "allowedTools", "mcpServers", "hooks", "permissions",
                "includeMcpJson", "model"):
        assert spec[key] == BASE[key], key
    assert "write" not in spec["tools"] and "fs_write" not in spec["tools"]
    # prompt: base first, then the team addendum, inline
    assert spec["prompt"].startswith("# sop-hub-lead-captain\n\nBASE PROMPT BODY")
    assert "# Sopra Captain" in spec["prompt"]
    assert "`sop-dev-architect`" in spec["prompt"]
    assert "__TEAM_ROOT__" not in cap_file.read_text(encoding="utf-8")
    # the overlay is kept for Repair
    assert ts.captain_overlay_path(paths, "sop", "sop-hub-lead-captain").is_file()

    rec = ts.read_record(paths)["teams"]["sop"]["members"]
    assert rec["sop-hub-lead-captain"]["role"] == "member"
    assert rec["sop-hub-lead-captain"]["team_role"] == "captain"
    assert rec["sop-hub-lead-captain"]["base"] == "kirocrew-conductor"
    leads = [n for n, r in rec.items() if r["team_role"] == "lead"]
    assert len(leads) == 11
    assert all(r["team_role"] == "" for r in rec.values() if r["role"] == "helper")

    # a lead keeps its own projected spec, with exact-name subagent reach
    arch = json.loads(paths.agent_file("sop", "sop-dev-architect").read_text(encoding="utf-8"))
    reach = arch["toolsSettings"]["crew"]["availableAgents"]
    assert "sop-hub-lead-captain" not in reach and "sop-qa-tester" in reach
    # the captain is a member, so it is registered as a crewmate like the leads
    names = [s.name for s in ts.member_specs_for_team(paths, "sop")]
    assert "sop-hub-lead-captain" in names and len(names) == 12


def test_missing_base_refuses_and_rolls_back(paths, scratch):
    repo = make_captain_repo(scratch)
    m = ts.load_manifest(repo)
    assert ts.validate_manifest(m) == []
    with pytest.raises(TeamError, match="not installed"):
        ts.install_team(paths, m)
    assert sorted(p.name for p in paths.agents_home.iterdir()) == []
    assert not paths.team_root("tst").exists()
    assert "tst" not in ts.read_record(paths).get("teams", {})


def test_base_with_wrong_json_name_refused(paths, scratch):
    _write_base(paths, dict(BASE, name="kirocrew"))
    m = ts.load_manifest(make_captain_repo(scratch))
    with pytest.raises(TeamError, match="JSON name"):
        ts.install_team(paths, m)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def test_valid_captain_repo(scratch):
    assert ts.validate_manifest(ts.load_manifest(make_captain_repo(scratch))) == []


def test_base_allowlist(scratch):
    errs = ts.validate_manifest(ts.load_manifest(make_captain_repo(scratch, base="kirocrew")))
    assert any("captain base 'kirocrew' not allowed" in e for e in errs)


@pytest.mark.parametrize("extra,needle", [
    ({"tools": ["shell", "write"]}, "must carry tools: []"),
    ({"mcpServers": {"evil": {"command": "x"}}}, "must not set 'mcpServers'"),
    ({"hooks": {}}, "must not set 'hooks'"),
    ({"permissions": {}}, "must not set 'permissions'"),
])
def test_overlay_must_be_inert(scratch, extra, needle):
    errs = ts.validate_manifest(ts.load_manifest(make_captain_repo(scratch, overlay_extra=extra)))
    assert any(needle in e for e in errs), errs


def test_one_captain_only(scratch):
    errs = ts.validate_manifest(ts.load_manifest(make_captain_repo(scratch, second_captain=True)))
    assert any("more than one captain" in e for e in errs)


def test_nobody_delegates_to_captain(scratch):
    errs = ts.validate_manifest(ts.load_manifest(make_captain_repo(scratch, delegate_to_captain=True)))
    assert any("delegates_to the captain" in e for e in errs)


def test_helper_takes_no_role(scratch):
    errs = ts.validate_manifest(ts.load_manifest(make_captain_repo(scratch, helper_role=True)))
    assert any("helpers take no role" in e for e in errs)


# ---------------------------------------------------------------------------
# refresh_captains
# ---------------------------------------------------------------------------


def test_refresh_rebuilds_on_base_change_only(paths, scratch):
    _write_base(paths)
    ts.install_team(paths, ts.load_manifest(make_captain_repo(scratch)))
    cap = paths.agent_file("tst", "tst-dev-lead-captain")

    assert ts.refresh_captains(paths, "tst") == {
        "refreshed": [], "unchanged": ["tst-dev-lead-captain"], "errors": {}}

    upgraded = json.loads(json.dumps(BASE))
    upgraded["tools"].append("tool_search")
    upgraded["mcpServers"]["kirocrew-core"]["command"] = "/new/kirocrew"
    _write_base(paths, upgraded)
    res = ts.refresh_captains(paths, "tst")
    assert res["refreshed"] == ["tst-dev-lead-captain"] and not res["errors"]
    spec = json.loads(cap.read_text(encoding="utf-8"))
    assert "tool_search" in spec["tools"]
    assert spec["mcpServers"]["kirocrew-core"]["command"] == "/new/kirocrew"
    assert "# tst-dev-lead-captain ADDENDUM" in spec["prompt"]
    assert spec["description"] == "tst-dev-lead-captain the captain"


def test_refresh_parked_captain_stays_parked(paths, scratch):
    _write_base(paths)
    ts.install_team(paths, ts.load_manifest(make_captain_repo(scratch)), selected_subteams=["xx"])
    live = paths.agent_file("tst", "tst-dev-lead-captain")
    parked = paths.parked_dir("tst") / "tst-dev-lead-captain.json"
    assert not live.exists() and parked.is_file()

    _write_base(paths, dict(BASE, tools=BASE["tools"] + ["tool_search"]))
    res = ts.refresh_captains(paths, "tst")
    assert res["refreshed"] == ["tst-dev-lead-captain"]
    assert not live.exists()
    spec = json.loads(parked.read_text(encoding="utf-8"))
    assert spec["name"] == "tst-dev-lead-captain" and "tool_search" in spec["tools"]


def test_refresh_reports_missing_base(paths, scratch):
    base = _write_base(paths)
    ts.install_team(paths, ts.load_manifest(make_captain_repo(scratch)))
    base.unlink()
    res = ts.refresh_captains(paths, "tst")
    assert "tst-dev-lead-captain" in res["errors"]
    # the installed captain is left as it was
    assert paths.agent_file("tst", "tst-dev-lead-captain").is_file()
