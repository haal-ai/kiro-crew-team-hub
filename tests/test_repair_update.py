"""Tests for Repair doing a real IN-PLACE update of an installed team.

Repair now re-stages the team's recorded source and runs
``team_service.apply_team(update=True)``, so it delivers updated and added
agents, removes dropped ones, keeps user state, and leaves everything untouched
when the source is broken.

Scratch repos live under the app repo (``.team-test-scratch/``), never under the
real ``~/.kiro`` — the same convention as test_team_service.py / test_captain.py.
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

# A fake conductor base so a captain can be built from an INSTALLED base.
BASE = {
    "name": "kirocrew-conductor",
    "description": "base conductor",
    "model": "auto",
    "tools": ["execute_bash", "fs_read", "session", "@kirocrew-core"],
    "allowedTools": ["session"],
    "resources": ["file://.kiro/steering/**/*.md"],
    "includeMcpJson": False,
    "hooks": {"postToolUse": [{"matcher": "execute_bash", "command": "audit"}]},
    "prompt": "# Conductor\n\nBASE BODY\n",
    "mcpServers": {"kirocrew-core": {"command": "/x/kirocrew", "args": ["mcp-core"]}},
    "permissions": {"rules": []},
}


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


# ---------------------------------------------------------------------------
# A small team-repo generator with knobs for member tools, captain, helper
# ---------------------------------------------------------------------------


def _member_spec(name: str, tools, triggers="do a thing"):
    return {
        "name": name,
        "description": f"{name} agent",
        "prompt": f"file://{ts.PLACEHOLDER_TEAM_ROOT}/prompts/{name}.md",
        "triggers": triggers,
        "tools": tools,
        "resources": [f"file://{ts.PLACEHOLDER_TEAM_ROOT}/skills"],
        "mcpServers": {
            "kirocrew-core": {"command": ts.PLACEHOLDER_KIROCREW_BIN, "args": ["mcp-core"]}
        },
    }


def write_team(
    root: Path,
    *,
    code="sop",
    name="Team SOP",
    version="1",
    members,            # list[(name, subteams, tools)]
    helpers=(),         # list[(name, subteams)]
    captain=None,       # (name, subteams) or None
    subteams=("dev", "po"),
    skill_body="# skill v1\n",
) -> Path:
    """Write a FORMAT v1 repo under ``root/crew-team-<code>`` and return it."""
    repo = root / f"crew-team-{code}"
    for d in ("agents", "prompts", "skills"):
        (repo / d).mkdir(parents=True, exist_ok=True)
    (repo / "skills" / "demo").mkdir(parents=True, exist_ok=True)
    (repo / "skills" / "demo" / "SKILL.md").write_text(skill_body, encoding="utf-8")

    member_entries = []
    for mname, msubs, mtools in members:
        (repo / "agents" / f"{mname}.json").write_text(
            json.dumps(_member_spec(mname, mtools)), encoding="utf-8"
        )
        (repo / "prompts" / f"{mname}.md").write_text(f"# {mname}\n", encoding="utf-8")
        member_entries.append({
            "name": mname, "file": f"agents/{mname}.json", "subteams": list(msubs),
            "triggers": "do a thing", "delegates_to": [h[0] for h in helpers],
        })

    if captain is not None:
        cname, csubs = captain
        ov = {"name": cname, "description": f"{cname} the captain",
              "prompt": f"file://{ts.PLACEHOLDER_TEAM_ROOT}/prompts/{cname}.md",
              "tools": [], "resources": []}
        (repo / "agents" / f"{cname}.json").write_text(json.dumps(ov), encoding="utf-8")
        (repo / "prompts" / f"{cname}.md").write_text(f"# {cname} ADDENDUM\n", encoding="utf-8")
        member_entries.append({
            "name": cname, "file": f"agents/{cname}.json", "role": "captain",
            "base": "kirocrew-conductor", "subteams": list(csubs), "triggers": "talk",
        })

    helper_entries = []
    for hname, hsubs in helpers:
        (repo / "agents" / f"{hname}.json").write_text(
            json.dumps(_member_spec(hname, ["read"])), encoding="utf-8"
        )
        (repo / "prompts" / f"{hname}.md").write_text(f"# {hname}\n", encoding="utf-8")
        helper_entries.append({"name": hname, "file": f"agents/{hname}.json", "subteams": list(hsubs)})

    manifest = {
        "schema": 1, "code": code, "name": name, "version": version,
        "description": f"team {code}",
        "subteams": [{"code": s, "name": s.upper()} for s in subteams],
        "members": member_entries, "helpers": helper_entries,
        "skills": ["demo"], "rules": [], "hooks": [],
    }
    (repo / "team.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    return repo


def _write_base(paths: TeamPaths):
    (paths.agents_home / "kirocrew-conductor.json").write_text(
        json.dumps(BASE, indent=2), encoding="utf-8"
    )


def _install_from(paths: TeamPaths, repo: Path, **sel):
    """Install via the batch path (records ``source=repo``), used as v1 baseline."""
    out = ts.install_batch(paths, [repo], selections=sel or None)
    assert out["results"][0]["ok"], out
    return out


# ---------------------------------------------------------------------------
# apply_team(update=True) directly
# ---------------------------------------------------------------------------


def test_repair_picks_up_changed_member(paths, scratch):
    repo = write_team(scratch, members=[("sop-dev-architect", ["dev"], ["read"])])
    _install_from(paths, repo)
    spec = json.loads(paths.agent_file("sop", "sop-dev-architect").read_text())
    assert spec["tools"] == ["read"]

    # change the member's tools in the SAME source dir, bump version
    repo2 = write_team(scratch, version="2",
                       members=[("sop-dev-architect", ["dev"], ["read", "write", "subagent"])])
    assert repo2 == repo  # same path -> same recorded source
    res = ts.apply_team(paths, ts.load_manifest(repo2), update=True)
    assert res["written"] == ["sop-dev-architect"]
    assert res["added"] == [] and res["removed"] == []
    spec2 = json.loads(paths.agent_file("sop", "sop-dev-architect").read_text())
    assert spec2["tools"] == ["read", "write", "subagent"]
    # version bumped in the record, installed_at preserved
    rec = ts.read_record(paths)["teams"]["sop"]
    assert rec["version"] == "2"
    assert "installed_at" in rec and "updated_at" in rec


def test_repair_adds_captain_and_helper(paths, scratch):
    _write_base(paths)
    repo = write_team(scratch, members=[("sop-dev-architect", ["dev"], ["read"])])
    _install_from(paths, repo)
    assert not paths.agent_file("sop", "sop-hub-lead-captain").exists()

    # new source: add a captain and a helper
    repo2 = write_team(
        scratch, version="2",
        members=[("sop-dev-architect", ["dev"], ["read"])],
        captain=("sop-hub-lead-captain", ["dev"]),
        helpers=[("sop-dev-reviewer", ["dev"])],
        subteams=("dev", "po", "hub"),
    )
    res = ts.apply_team(paths, ts.load_manifest(repo2), update=True)
    assert set(res["added"]) == {"sop-hub-lead-captain", "sop-dev-reviewer"}
    assert res["captains_built"] == ["sop-hub-lead-captain"]
    # captain spec built from base (tools come from base, not the empty overlay)
    cap = json.loads(paths.agent_file("sop", "sop-hub-lead-captain").read_text())
    assert cap["tools"] == BASE["tools"]
    assert "# sop-hub-lead-captain ADDENDUM" in cap["prompt"]
    # helper installed with empty triggers
    helper = json.loads(paths.agent_file("sop", "sop-dev-reviewer").read_text())
    assert helper["triggers"] == ""
    # record carries the new members with correct roles
    rec = ts.read_record(paths)["teams"]["sop"]["members"]
    assert rec["sop-hub-lead-captain"]["team_role"] == "captain"
    assert rec["sop-dev-reviewer"]["role"] == "helper"


def test_repair_removes_dropped_agent(paths, scratch):
    repo = write_team(scratch, members=[
        ("sop-dev-architect", ["dev"], ["read"]),
        ("sop-dev-second", ["dev"], ["read"]),
    ])
    _install_from(paths, repo)
    assert paths.agent_file("sop", "sop-dev-second").is_file()

    repo2 = write_team(scratch, version="2",
                       members=[("sop-dev-architect", ["dev"], ["read"])])
    res = ts.apply_team(paths, ts.load_manifest(repo2), update=True)
    assert res["removed"] == ["sop-dev-second"]
    assert not paths.agent_file("sop", "sop-dev-second").exists()
    assert "sop-dev-second" not in ts.read_record(paths)["teams"]["sop"]["members"]
    # the kept member is still there
    assert paths.agent_file("sop", "sop-dev-architect").is_file()


def test_repair_keeps_user_state(paths, scratch):
    repo = write_team(scratch, members=[("sop-dev-architect", ["dev"], ["read"])])
    _install_from(paths, repo)
    # simulate user state saved on the record: a star + applied markers
    rec = ts.read_record(paths)
    mem = rec["teams"]["sop"]["members"]["sop-dev-architect"]
    mem["starred"] = True
    mem["triggers_applied"] = "do a thing"
    mem["avatar_applied"] = {"kind": "ghost", "traits": {"tile": "#de2121"}}
    mem["private_memory"] = True
    rec["teams"]["sop"]["subteams"]["po"]["enabled"] = False
    rec["teams"]["sop"]["crew_team_id"] = "team-xyz"
    ts._write_record(paths, rec)

    repo2 = write_team(scratch, version="2",
                       members=[("sop-dev-architect", ["dev"], ["read", "write"])])
    ts.apply_team(paths, ts.load_manifest(repo2), update=True)
    mem2 = ts.read_record(paths)["teams"]["sop"]["members"]["sop-dev-architect"]
    assert mem2["starred"] is True
    assert mem2["triggers_applied"] == "do a thing"
    assert mem2["avatar_applied"] == {"kind": "ghost", "traits": {"tile": "#de2121"}}
    assert mem2["private_memory"] is True
    team2 = ts.read_record(paths)["teams"]["sop"]
    assert team2["subteams"]["po"]["enabled"] is False  # user disable preserved
    assert team2["crew_team_id"] == "team-xyz"           # crew-team id preserved


def test_repair_resolves_kirocrew_bin(paths, scratch):
    repo = write_team(scratch, members=[("sop-dev-architect", ["dev"], ["read"])])
    _install_from(paths, repo)
    repo2 = write_team(scratch, version="2",
                       members=[("sop-dev-architect", ["dev"], ["read", "write"])])
    ts.apply_team(paths, ts.load_manifest(repo2), update=True)
    spec = json.loads(paths.agent_file("sop", "sop-dev-architect").read_text())
    cmd = spec["mcpServers"]["kirocrew-core"]["command"]
    assert cmd == ts.resolve_kirocrew_bin()
    assert ts.PLACEHOLDER_KIROCREW_BIN not in json.dumps(spec)


def test_repair_broken_source_leaves_everything_untouched(paths, scratch):
    _write_base(paths)
    repo = write_team(scratch, members=[("sop-dev-architect", ["dev"], ["read"])],
                      captain=("sop-hub-lead-captain", ["hub"]), subteams=("dev", "po", "hub"))
    _install_from(paths, repo)
    before_spec = paths.agent_file("sop", "sop-dev-architect").read_text()
    before_rec = json.dumps(ts.read_record(paths), sort_keys=True)

    # Break the captain base so apply_team(update=True) raises mid-write.
    (paths.agents_home / "kirocrew-conductor.json").unlink()
    repo2 = write_team(scratch, version="2",
                       members=[("sop-dev-architect", ["dev"], ["read", "write"])],
                       captain=("sop-hub-lead-captain", ["hub"]), subteams=("dev", "po", "hub"))
    with pytest.raises(TeamError):
        ts.apply_team(paths, ts.load_manifest(repo2), update=True)

    # live spec, payload and record all unchanged (rolled back)
    assert paths.agent_file("sop", "sop-dev-architect").read_text() == before_spec
    assert json.dumps(ts.read_record(paths), sort_keys=True) == before_rec
    # no leftover backup dir
    assert not paths.team_root("sop").with_name("sop.update.bak").exists()


def test_repair_never_touches_another_team(paths, scratch):
    r1 = write_team(scratch, code="sop", members=[("sop-dev-architect", ["dev"], ["read"])])
    r2 = write_team(scratch / "aws", code="aws", members=[("aws-dev-builder", ["dev"], ["read"])])
    _install_from(paths, r1)
    _install_from(paths, r2)
    aws_spec_before = paths.agent_file("aws", "aws-dev-builder").read_text()
    aws_rec_before = json.dumps(ts.read_record(paths)["teams"]["aws"], sort_keys=True)

    r1b = write_team(scratch, code="sop", version="2",
                     members=[("sop-dev-architect", ["dev"], ["read", "write"])])
    ts.apply_team(paths, ts.load_manifest(r1b), update=True)

    # aws spec + record entry untouched
    assert paths.agent_file("aws", "aws-dev-builder").read_text() == aws_spec_before
    assert json.dumps(ts.read_record(paths)["teams"]["aws"], sort_keys=True) == aws_rec_before
    assert paths.team_root("aws").is_dir()


def test_repair_updates_payload_skill(paths, scratch):
    repo = write_team(scratch, members=[("sop-dev-architect", ["dev"], ["read"])],
                      skill_body="# skill v1\n")
    _install_from(paths, repo)
    assert (paths.team_root("sop") / "skills" / "demo" / "SKILL.md").read_text() == "# skill v1\n"
    repo2 = write_team(scratch, version="2",
                       members=[("sop-dev-architect", ["dev"], ["read"])],
                       skill_body="# skill v2 CHANGED\n")
    ts.apply_team(paths, ts.load_manifest(repo2), update=True)
    assert (paths.team_root("sop") / "skills" / "demo" / "SKILL.md").read_text() == "# skill v2 CHANGED\n"


def test_update_refused_when_not_installed(paths, scratch):
    repo = write_team(scratch, members=[("sop-dev-architect", ["dev"], ["read"])])
    with pytest.raises(TeamError, match="not installed"):
        ts.apply_team(paths, ts.load_manifest(repo), update=True)


# ---------------------------------------------------------------------------
# restage_source_for_code + repair_team (source resolution)
# ---------------------------------------------------------------------------


def test_restage_uses_recorded_source(paths, scratch):
    repo = write_team(scratch, members=[("sop-dev-architect", ["dev"], ["read"])])
    _install_from(paths, repo)
    # mutate the source in place, bump version
    write_team(scratch, version="2",
               members=[("sop-dev-architect", ["dev"], ["read", "write"])])
    m = ts.restage_source_for_code(paths, "sop")
    assert m.code == "sop" and m.version == "2"


def test_staged_install_and_repeated_repair_keep_original_source(paths, scratch):
    repo = write_team(scratch, members=[("sop-dev-architect", ["dev"], ["read"])])
    ts.add_source(paths, str(repo))
    staged = ts.fetch_to_staging(paths, {"location": str(repo), "kind": "path"})
    ts.install_batch(paths, [staged], runner=lambda *a: None)
    assert ts.read_record(paths)["teams"]["sop"]["source"] == str(repo)
    for version in ("2", "3"):
        write_team(scratch, version=version,
                   members=[("sop-dev-architect", ["dev"], ["read", "write"])])
        ts.repair_team(paths, "sop")
        record = ts.read_record(paths)["teams"]["sop"]
        assert record["version"] == version
        assert record["source"] == str(repo)


def test_repair_recovers_legacy_nested_cache_source(paths, scratch):
    repo = write_team(scratch, members=[("sop-dev-architect", ["dev"], ["read"])])
    _install_from(paths, repo)
    ts.add_source(paths, str(repo))
    first = ts.fetch_to_staging(paths, {"location": str(repo)})
    nested = ts.fetch_to_staging(paths, {"location": str(first)})
    record = ts.read_record(paths)
    record["teams"]["sop"]["source"] = str(nested)
    ts._write_record(paths, record)
    write_team(scratch, version="2",
               members=[("sop-dev-architect", ["dev"], ["read", "write"])])
    ts.repair_team(paths, "sop")
    record = ts.read_record(paths)["teams"]["sop"]
    assert record["version"] == "2"
    assert record["source"] == str(repo)
    spec = json.loads(paths.agent_file("sop", "sop-dev-architect").read_text())
    assert spec["tools"] == ["read", "write"]


def test_repair_refuses_cache_without_original_source(paths, scratch):
    repo = write_team(scratch, members=[("sop-dev-architect", ["dev"], ["read"])])
    _install_from(paths, repo)
    staged = ts.fetch_to_staging(paths, {"location": str(repo)})
    record = ts.read_record(paths)
    record["teams"]["sop"]["source"] = str(staged)
    ts._write_record(paths, record)
    before = paths.agent_file("sop", "sop-dev-architect").read_bytes()
    with pytest.raises(TeamError, match="could not re-stage"):
        ts.repair_team(paths, "sop")
    assert paths.agent_file("sop", "sop-dev-architect").read_bytes() == before


def test_repair_team_end_to_end_via_recorded_source(paths, scratch):
    repo = write_team(scratch, members=[("sop-dev-architect", ["dev"], ["read"])])
    _install_from(paths, repo)
    write_team(scratch, version="2",
               members=[("sop-dev-architect", ["dev"], ["read", "write", "subagent"]),
                        ("sop-dev-new", ["dev"], ["read"])])
    res = ts.repair_team(paths, "sop")
    assert "sop-dev-new" in res["added"]
    spec = json.loads(paths.agent_file("sop", "sop-dev-architect").read_text())
    assert spec["tools"] == ["read", "write", "subagent"]
    assert paths.agent_file("sop", "sop-dev-new").is_file()


def test_restage_falls_back_to_configured_source_without_recorded(paths, scratch):
    repo = write_team(scratch, members=[("sop-dev-architect", ["dev"], ["read"])])
    _install_from(paths, repo)
    # drop the recorded source to simulate a team installed before it was tracked
    rec = ts.read_record(paths)
    rec["teams"]["sop"].pop("source", None)
    ts._write_record(paths, rec)
    # register the repo as a configured source so the fallback scan finds it
    ts.add_source(paths, str(repo))
    m = ts.restage_source_for_code(paths, "sop")
    assert m.code == "sop"


def test_restage_refused_when_no_source_matches(paths, scratch):
    repo = write_team(scratch, members=[("sop-dev-architect", ["dev"], ["read"])])
    _install_from(paths, repo)
    rec = ts.read_record(paths)
    rec["teams"]["sop"].pop("source", None)
    ts._write_record(paths, rec)
    # no configured source -> cannot re-stage
    with pytest.raises(TeamError, match="could not re-stage"):
        ts.restage_source_for_code(paths, "sop")


# ---------------------------------------------------------------------------
# Bug 2: Repair must not silently succeed with no source; install records source;
# restage backfills a missing source from a matching configured source.
# ---------------------------------------------------------------------------


def test_install_always_records_source(paths, scratch):
    # Bug 2(c): a fresh install always writes ``source`` into the record so a
    # later Repair can re-stage it without scanning configured sources.
    repo = write_team(scratch, members=[("sop-dev-architect", ["dev"], ["read"])])
    _install_from(paths, repo)
    rec = ts.read_record(paths)["teams"]["sop"]
    assert rec.get("source"), "install must record a source"
    assert rec["source"] == str(repo)


def test_restage_backfills_missing_source_from_configured(paths, scratch):
    # Bug 2(b): a team installed before source tracking has no ``source``; when a
    # configured source matches its code, restage uses it AND backfills the record.
    repo = write_team(scratch, members=[("sop-dev-architect", ["dev"], ["read"])])
    _install_from(paths, repo)
    rec = ts.read_record(paths)
    rec["teams"]["sop"].pop("source", None)
    ts._write_record(paths, rec)
    assert "source" not in ts.read_record(paths)["teams"]["sop"]
    ts.add_source(paths, str(repo))  # the only configured source, matches code
    m = ts.restage_source_for_code(paths, "sop")
    assert m.code == "sop"
    # the record now carries the backfilled source
    assert ts.read_record(paths)["teams"]["sop"].get("source") == str(repo)


def test_restage_no_source_message_is_actionable(paths, scratch):
    # Bug 2(a) backend half: with neither a recorded nor a matching configured
    # source, restage raises the "could not re-stage" error the route turns into
    # the visible "no source recorded ... Add its source in Sources" warning.
    repo = write_team(scratch, members=[("sop-dev-architect", ["dev"], ["read"])])
    _install_from(paths, repo)
    rec = ts.read_record(paths)
    rec["teams"]["sop"].pop("source", None)
    ts._write_record(paths, rec)
    with pytest.raises(TeamError, match="could not re-stage"):
        ts.restage_source_for_code(paths, "sop")
