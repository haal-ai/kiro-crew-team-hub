"""Tests for team-hub Teams install/lifecycle (backend.team_service).

Fixture team repos are generated INSIDE this app repo under a gitignored scratch
dir (``.team-test-scratch/``) via ``tempfile.mkdtemp(dir=...)`` — NOT the pytest
``tmp_path`` fixture, whose basetemp lands under ~/.kiro/crew/scratch which the
sandbox refuses. All ``~/.kiro`` paths are redirected into the scratch dir
through ``TeamPaths`` so nothing touches the real home.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import team_service as ts
from backend.team_service import TeamPaths, TeamError

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SCRATCH = _REPO_ROOT / ".team-test-scratch"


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
# Fixture team-repo generator
# ---------------------------------------------------------------------------


def _agent_spec(name: str, *, tools, triggers=""):
    return {
        "name": name,
        "description": f"{name} agent",
        "prompt": f"file://{ts.PLACEHOLDER_TEAM_ROOT}/prompts/{name}.md",
        "triggers": triggers,
        "tools": tools,
        "resources": [f"file://{ts.PLACEHOLDER_TEAM_ROOT}/skills"],
        "hooks": {
            "preToolUse": (
                f'APM_KIRO_AGENT_FILE="{ts.PLACEHOLDER_AGENT_FILE}" '
                f'bash "{ts.PLACEHOLDER_TEAM_ROOT}/hooks/backbone/x.sh" '
                f"--agent {ts.PLACEHOLDER_AGENT_NAME}"
            )
        },
        "mcpServers": {
            "kirocrew-core": {
                "command": ts.PLACEHOLDER_KIROCREW_BIN,
                "args": ["mcp-core"],
            }
        },
    }


def make_team_repo(
    root: Path,
    code: str,
    *,
    members,
    helpers=(),
    subteams=("dev", "po"),
    name=None,
    bad_name=None,
    bad_delegate=False,
    missing_file=False,
    name_mismatch=False,
    dup=False,
    appearance=None,
    member_appearance=None,
):
    """Write a FORMAT v1 team repo under ``root/crew-team-<code>`` and return it."""
    repo = root / f"crew-team-{code}"
    (repo / "agents").mkdir(parents=True, exist_ok=True)
    (repo / "prompts").mkdir(parents=True, exist_ok=True)
    (repo / "skills").mkdir(parents=True, exist_ok=True)

    member_entries = []
    for mname, msubs in members:
        spec = _agent_spec(mname, tools=["grep", "read", "write", "subagent"], triggers="do a thing")
        jf = repo / "agents" / f"{mname}.json"
        if name_mismatch:
            spec["name"] = mname + "-WRONG"
        if not missing_file:
            jf.write_text(json.dumps(spec, indent=2), encoding="utf-8")
        (repo / "prompts" / f"{mname}.md").write_text("# prompt\n", encoding="utf-8")
        member_entries.append(
            {
                "name": mname,
                "file": f"agents/{mname}.json",
                "subteams": list(msubs),
                "triggers": "do a thing",
                "delegates_to": [h[0] for h in helpers] if not bad_delegate else ["xx-xx-ghost"],
                "private_memory": "recommended",
            }
        )
        if member_appearance and mname in member_appearance:
            member_entries[-1]["appearance"] = {"tile": member_appearance[mname]}

    helper_entries = []
    for hname, hsubs in helpers:
        spec = _agent_spec(hname, tools=["grep", "read"], triggers="should be stripped")
        (repo / "agents" / f"{hname}.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")
        (repo / "prompts" / f"{hname}.md").write_text("# helper\n", encoding="utf-8")
        helper_entries.append({"name": hname, "file": f"agents/{hname}.json", "subteams": list(hsubs)})

    if dup and member_entries:
        member_entries.append(dict(member_entries[0]))

    (repo / "skills" / "demo").mkdir(parents=True, exist_ok=True)
    (repo / "skills" / "demo" / "SKILL.md").write_text("# skill\n", encoding="utf-8")

    manifest = {
        "schema": 1,
        "code": code,
        "name": name or f"Team {code}",
        "version": "1",
        "description": f"team {code}",
        "subteams": [{"code": s, "name": s.upper()} for s in subteams],
        "members": member_entries,
        "helpers": helper_entries,
        "skills": ["demo"],
        "rules": [],
        "hooks": [],
    }
    if appearance is not None:
        manifest["appearance"] = {"tile": appearance}
    import yaml

    (repo / "team.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    return repo


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def test_valid_manifest(scratch):
    repo = make_team_repo(
        scratch, "sop",
        members=[("sop-dev-architect", ["dev", "po"])],
        helpers=[("sop-dev-reviewer", ["dev"])],
    )
    m = ts.load_manifest(repo)
    assert ts.validate_manifest(m) == []
    assert m.member_names == ["sop-dev-architect", "sop-dev-reviewer"]


def test_bad_grammar(scratch):
    repo = make_team_repo(scratch, "sop", members=[("SOP_bad", ["dev"])])
    m = ts.load_manifest(repo)
    errs = ts.validate_manifest(m)
    assert any("grammar" in e for e in errs)


def test_undeclared_subteam(scratch):
    repo = make_team_repo(
        scratch, "sop", members=[("sop-xyz-architect", ["xyz"])], subteams=("dev", "po")
    )
    m = ts.load_manifest(repo)
    errs = ts.validate_manifest(m)
    assert any("home sub-team" in e and "not declared" in e for e in errs)


def test_home_mismatch(scratch):
    # name says home sub-team 'po' but subteams list omits it
    repo = make_team_repo(scratch, "sop", members=[("sop-po-lead", ["dev"])], subteams=("dev", "po"))
    m = ts.load_manifest(repo)
    errs = ts.validate_manifest(m)
    assert any("must appear in its subteams list" in e for e in errs)


def test_code_segment_mismatch(scratch):
    repo = make_team_repo(scratch, "sop", members=[("abc-dev-architect", ["dev"])])
    m = ts.load_manifest(repo)
    errs = ts.validate_manifest(m)
    assert any("!= team code" in e for e in errs)


def test_missing_agent_file(scratch):
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])], missing_file=True)
    m = ts.load_manifest(repo)
    errs = ts.validate_manifest(m)
    assert any("agent file not found" in e for e in errs)


def test_json_name_mismatch(scratch):
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])], name_mismatch=True)
    m = ts.load_manifest(repo)
    errs = ts.validate_manifest(m)
    assert any("JSON 'name'" in e for e in errs)


def test_bad_delegate(scratch):
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])], bad_delegate=True)
    m = ts.load_manifest(repo)
    errs = ts.validate_manifest(m)
    assert any("delegates_to" in e for e in errs)


def test_duplicate_name_in_repo(scratch):
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])], dup=True)
    m = ts.load_manifest(repo)
    errs = ts.validate_manifest(m)
    assert any("duplicate name" in e for e in errs)


# ---------------------------------------------------------------------------
# Install + token substitution
# ---------------------------------------------------------------------------


def test_valid_install_two_teams(scratch, paths):
    r1 = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev", "po"])],
                        helpers=[("sop-dev-reviewer", ["dev"])])
    r2 = make_team_repo(scratch, "aws", members=[("aws-dev-builder", ["dev"])])
    out = ts.install_batch(paths, [r1, r2])
    assert all(r["ok"] for r in out["results"]), out
    # live specs exist with the <code>-<name>.json filename
    assert paths.agent_file("sop", "sop-dev-architect").is_file()
    assert paths.agent_file("sop", "sop-dev-reviewer").is_file()
    assert paths.agent_file("aws", "aws-dev-builder").is_file()
    rec = ts.read_record(paths)
    assert set(rec["teams"]) == {"sop", "aws"}


def test_token_substitution(scratch, paths):
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])])
    ts.install_batch(paths, [repo])
    spec = json.loads(paths.agent_file("sop", "sop-dev-architect").read_text())
    assert ts.PLACEHOLDER_TEAM_ROOT not in json.dumps(spec)
    assert str(paths.team_root("sop")) in spec["prompt"]
    assert spec["hooks"]["preToolUse"].endswith("--agent sop-dev-architect")
    assert str(paths.agent_file("sop", "sop-dev-architect")) in spec["hooks"]["preToolUse"]
    # __KIROCREW_BIN__ resolved to the running gateway's launcher, placeholder gone
    cmd = spec["mcpServers"]["kirocrew-core"]["command"]
    assert cmd == ts.resolve_kirocrew_bin()
    assert ts.PLACEHOLDER_KIROCREW_BIN not in json.dumps(spec)


def test_resolve_kirocrew_bin_prefers_sibling_of_interpreter(monkeypatch, scratch):
    """Resolver returns ``<dir of sys.executable>/kirocrew`` when it is an
    executable file — the launcher that belongs to THIS gateway."""
    fake_bin = scratch / "venv" / "bin"
    fake_bin.mkdir(parents=True, exist_ok=True)
    (fake_bin / "python3").write_text("", encoding="utf-8")
    launcher = fake_bin / "kirocrew"
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    launcher.chmod(0o755)
    monkeypatch.setattr(ts.sys, "executable", str(fake_bin / "python3"))
    assert ts.resolve_kirocrew_bin() == str(launcher)


def test_resolve_kirocrew_bin_falls_back_to_path(monkeypatch, scratch):
    """When no launcher sits beside the interpreter, fall back to PATH; and to
    the bare name ``kirocrew`` when PATH has none."""
    empty = scratch / "nolauncher" / "bin"
    empty.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ts.sys, "executable", str(empty / "python3"))

    found = scratch / "elsewhere" / "kirocrew"
    found.parent.mkdir(parents=True, exist_ok=True)
    found.write_text("#!/bin/sh\n", encoding="utf-8")
    found.chmod(0o755)
    monkeypatch.setattr(ts.shutil, "which", lambda name: str(found) if name == "kirocrew" else None)
    assert ts.resolve_kirocrew_bin() == str(found)

    monkeypatch.setattr(ts.shutil, "which", lambda name: None)
    assert ts.resolve_kirocrew_bin() == "kirocrew"


def test_helper_triggers_forced_empty(scratch, paths):
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])],
                        helpers=[("sop-dev-reviewer", ["dev"])])
    ts.install_batch(paths, [repo])
    helper = json.loads(paths.agent_file("sop", "sop-dev-reviewer").read_text())
    assert helper["triggers"] == ""
    member = json.loads(paths.agent_file("sop", "sop-dev-architect").read_text())
    assert member["triggers"] == "do a thing"


# ---------------------------------------------------------------------------
# Collisions
# ---------------------------------------------------------------------------


def test_collision_with_existing_agents_dir(scratch, paths):
    # a pre-existing ~/.kiro/agents spec declaring the same name
    (paths.agents_home / "foo.json").write_text(
        json.dumps({"name": "sop-dev-architect"}), encoding="utf-8"
    )
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])])
    out = ts.install_batch(paths, [repo])
    assert out["results"][0]["ok"] is False
    assert out["results"][0]["stage"] == "collision"
    assert any("~/.kiro/agents" in c for c in out["results"][0]["collisions"])
    # nothing installed
    assert not paths.agent_file("sop", "sop-dev-architect").exists()


def test_collision_between_two_queued_repos(scratch, paths):
    # two repos both declaring aws-dev-builder; first installs, second refused
    r1 = make_team_repo(scratch, "aws", members=[("aws-dev-builder", ["dev"])])
    r2root = scratch / "second"
    r2root.mkdir()
    r2 = make_team_repo(r2root, "awx", members=[("awx-dev-x", ["dev"])])
    # force a name clash: give r2 a member equal to r1's
    r2b = make_team_repo(scratch / "third", "aws", members=[("aws-dev-builder", ["dev"])])
    out = ts.install_batch(paths, [r1, r2b])
    assert out["results"][0]["ok"] is True
    assert out["results"][1]["ok"] is False
    assert out["results"][1]["stage"] == "collision"
    # first team's files intact, second never written (same code also collides)
    assert paths.agent_file("aws", "aws-dev-builder").is_file()


def test_same_team_code_twice(scratch, paths):
    r1 = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])])
    r2 = make_team_repo(scratch / "again", "sop", members=[("sop-dev-other", ["dev"])])
    out = ts.install_batch(paths, [r1, r2])
    assert out["results"][0]["ok"] is True
    assert out["results"][1]["ok"] is False
    assert any("team code" in c for c in out["results"][1]["collisions"])


def test_later_clean_repo_still_installs(scratch, paths):
    (paths.agents_home / "x.json").write_text(json.dumps({"name": "sop-dev-architect"}), encoding="utf-8")
    bad = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])])
    good = make_team_repo(scratch / "g", "aws", members=[("aws-dev-builder", ["dev"])])
    out = ts.install_batch(paths, [bad, good])
    assert out["results"][0]["ok"] is False
    assert out["results"][1]["ok"] is True
    assert paths.agent_file("aws", "aws-dev-builder").is_file()


def _write_config_agents(paths, names):
    """Write a config.json with crew records for ``names`` (and a default)."""
    agents = {n: {"kiro_agent": n, "source": "kirocrew"} for n in names}
    paths.config_path.write_text(json.dumps({"agents": agents}), encoding="utf-8")


def test_leftover_config_entry_not_a_collision(scratch, paths):
    # Bug 1: an orphaned config.json crew row (no installed team owns it, no
    # agent spec on disk) for THIS team's member must NOT block install.
    _write_config_agents(paths, ["sop-dev-architect"])
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])])
    out = ts.install_batch(paths, [repo])
    assert out["results"][0]["ok"] is True, out
    assert paths.agent_file("sop", "sop-dev-architect").is_file()


def test_config_entry_with_spec_on_disk_is_still_a_collision(scratch, paths):
    # A config row BACKED by an agent spec on disk is a real collision — not a
    # Team Hub leftover — so it still refuses.
    _write_config_agents(paths, ["sop-dev-architect"])
    (paths.agents_home / "foo.json").write_text(
        json.dumps({"name": "sop-dev-architect"}), encoding="utf-8"
    )
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])])
    out = ts.install_batch(paths, [repo])
    assert out["results"][0]["ok"] is False
    assert out["results"][0]["stage"] == "collision"
    assert any("config.json crew" in c or "~/.kiro/agents" in c
               for c in out["results"][0]["collisions"])


def test_config_entry_owned_by_installed_team_is_still_a_collision(scratch, paths):
    # A config row whose name an installed team OWNS (present in the record) is a
    # real collision via the install-record branch — the leftover exception only
    # applies to a name NO team owns. Exercise collision_check directly so the
    # same-code refusal does not mask the record-name path.
    r1 = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])])
    ts.install_batch(paths, [r1])
    _write_config_agents(paths, ["sop-dev-architect"])  # mimic the live crew row
    m = ts.load_manifest(r1)
    record = ts.read_record(paths)
    cols = ts.collision_check(paths, m, record, batch_names=set(), batch_codes=set())
    # the name collides (install record owns it); it is NOT treated as a leftover
    assert any("sop-dev-architect" in c and "install record" in c for c in cols)


# ---------------------------------------------------------------------------
# Rollback
# ---------------------------------------------------------------------------


def test_rollback_on_mid_install_failure(scratch, paths, monkeypatch):
    repo = make_team_repo(scratch, "sop",
                        members=[("sop-dev-architect", ["dev"]), ("sop-dev-second", ["dev"])])
    m = ts.load_manifest(repo)
    # make the SECOND agent file read blow up mid-install
    real_read = Path.read_text
    calls = {"n": 0}

    def boom(self, *a, **k):
        if self.name == "sop-dev-second.json":
            raise RuntimeError("disk gremlin")
        return real_read(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", boom)
    with pytest.raises(TeamError):
        ts.install_team(paths, m)
    monkeypatch.undo()
    # rolled back: neither live spec, no payload dir, no record entry
    assert not paths.agent_file("sop", "sop-dev-architect").exists()
    assert not paths.team_root("sop").exists()
    assert "sop" not in ts.read_record(paths).get("teams", {})


# ---------------------------------------------------------------------------
# Lifecycle: ref-counted sub-team disable, team disable/enable, uninstall
# ---------------------------------------------------------------------------


def test_subteam_disable_refcount(scratch, paths):
    # architect in dev+po (stays live when dev disabled), reviewer in dev only (parked)
    repo = make_team_repo(scratch, "sop",
                        members=[("sop-dev-architect", ["dev", "po"]), ("sop-dev-reviewer", ["dev"])],
                        subteams=("dev", "po"))
    ts.install_batch(paths, [repo])
    ts.set_subteam_enabled(paths, "sop", "dev", False)
    # architect still live (po still enabled); reviewer parked
    assert paths.agent_file("sop", "sop-dev-architect").is_file()
    assert not paths.agent_file("sop", "sop-dev-reviewer").exists()
    assert (paths.parked_dir("sop") / "sop-dev-reviewer.json").is_file()
    # re-enable dev -> reviewer restored
    ts.set_subteam_enabled(paths, "sop", "dev", True)
    assert paths.agent_file("sop", "sop-dev-reviewer").is_file()


def test_team_disable_enable(scratch, paths):
    repo = make_team_repo(scratch, "sop",
                        members=[("sop-dev-architect", ["dev"])])
    ts.install_batch(paths, [repo])
    ts.set_team_enabled(paths, "sop", False)
    assert not paths.agent_file("sop", "sop-dev-architect").exists()
    assert (paths.parked_dir("sop") / "sop-dev-architect.json").is_file()
    ts.set_team_enabled(paths, "sop", True)
    assert paths.agent_file("sop", "sop-dev-architect").is_file()


def test_uninstall_leaves_other_team_untouched(scratch, paths):
    r1 = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])])
    r2 = make_team_repo(scratch / "aws", "aws", members=[("aws-dev-builder", ["dev"])])
    ts.install_batch(paths, [r1, r2])
    res = ts.uninstall_team(paths, "sop", purge_payload=True)
    assert res["ok"]
    # sop gone (specs + payload + record)
    assert not paths.agent_file("sop", "sop-dev-architect").exists()
    assert not paths.team_root("sop").exists()
    assert "sop" not in ts.read_record(paths)["teams"]
    # aws untouched
    assert paths.agent_file("aws", "aws-dev-builder").is_file()
    assert paths.team_root("aws").is_dir()
    assert "aws" in ts.read_record(paths)["teams"]


def test_uninstall_reports_archived_private_memory(scratch, paths):
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])])
    ts.install_batch(paths, [repo], selections={"sop": {"private_memory": {"sop-dev-architect": True}}})
    res = ts.uninstall_team(paths, "sop")
    assert res["private_memory_archived"] == ["sop-dev-architect"]


def test_uninstall_purges_payload_by_default(scratch, paths):
    # Default is to DELETE the team files, so folders do not pile up.
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])])
    ts.install_batch(paths, [repo])
    assert paths.team_root("sop").is_dir()
    res = ts.uninstall_team(paths, "sop")  # no arg -> purge
    assert res["purged_payload"] is True
    assert not paths.team_root("sop").exists()
    assert "sop" not in ts.read_record(paths).get("teams", {})


def test_reinstall_after_keep_uninstall(scratch, paths):
    # Uninstall with purge_payload=False (the "keep team files" opt-out) leaves
    # ~/.kiro/teams/<code> behind; a leftover payload folder must not block the
    # next install — it is replaced.
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])])
    ts.install_batch(paths, [repo])
    assert paths.team_root("sop").is_dir()
    ts.uninstall_team(paths, "sop", purge_payload=False)  # keep files
    assert paths.team_root("sop").is_dir()  # leftover present
    assert "sop" not in ts.read_record(paths).get("teams", {})
    # reinstall must now succeed, not refuse on the leftover folder
    out = ts.install_batch(paths, [repo])
    assert out["results"][0]["ok"] is True, out
    assert paths.agent_file("sop", "sop-dev-architect").is_file()
    assert "sop" in ts.read_record(paths)["teams"]
    # no leftover backup dir left lying around
    assert not paths.team_root("sop").with_name("sop.leftover.bak").exists()


def test_reinstall_refused_when_team_still_installed(scratch, paths):
    # If the team IS in the record, the existing-dir refusal still holds.
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])])
    ts.install_batch(paths, [repo])
    out = ts.install_batch(paths, [repo])  # same code, still installed
    assert out["results"][0]["ok"] is False
    # refused at collision (same code) before even reaching the dir check,
    # OR at install on the dir — either way it is refused and the record is intact
    assert out["results"][0]["stage"] in ("collision", "install")
    assert "sop" in ts.read_record(paths)["teams"]


def test_failed_reinstall_restores_leftover(scratch, paths, monkeypatch):
    # A leftover folder (kept via purge_payload=False), then an install that
    # blows up mid-way, must put the leftover folder back (rollback), not lose it.
    repo = make_team_repo(scratch, "sop",
                        members=[("sop-dev-architect", ["dev"]), ("sop-dev-second", ["dev"])])
    ts.install_batch(paths, [repo])
    ts.uninstall_team(paths, "sop", purge_payload=False)  # keep -> leftover stays
    # mark the leftover so we can prove it is the SAME folder after rollback
    marker = paths.team_root("sop") / "LEFTOVER_MARKER"
    marker.write_text("x", encoding="utf-8")

    m = ts.load_manifest(repo)
    real_read = Path.read_text

    def boom(self, *a, **k):
        if self.name == "sop-dev-second.json":
            raise RuntimeError("disk gremlin")
        return real_read(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", boom)
    with pytest.raises(TeamError):
        ts.install_team(paths, m)
    monkeypatch.undo()
    # leftover restored intact (marker survived), no record entry, no backup dir
    assert paths.team_root("sop").is_dir()
    assert (paths.team_root("sop") / "LEFTOVER_MARKER").is_file()
    assert "sop" not in ts.read_record(paths).get("teams", {})
    assert not paths.team_root("sop").with_name("sop.leftover.bak").exists()


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------


def test_source_add_reorder_remove(paths):
    ts.add_source(paths, "/a/b/crew-team-sop")
    ts.add_source(paths, "https://example.com/crew-team-aws.git")
    srcs = ts.list_sources(paths)
    assert [s["kind"] for s in srcs] == ["path", "git"]
    ts.reorder_sources(paths, ["https://example.com/crew-team-aws.git", "/a/b/crew-team-sop"])
    assert ts.list_sources(paths)[0]["kind"] == "git"
    ts.remove_source(paths, "/a/b/crew-team-sop")
    assert len(ts.list_sources(paths)) == 1


def test_install_only_selected_subteams(scratch, paths):
    repo = make_team_repo(scratch, "sop",
                        members=[("sop-dev-architect", ["dev"]), ("sop-po-owner", ["po"])],
                        subteams=("dev", "po"))
    ts.install_batch(paths, [repo], selections={"sop": {"subteams": ["dev"]}})
    # only dev member live; po member parked
    assert paths.agent_file("sop", "sop-dev-architect").is_file()
    assert not paths.agent_file("sop", "sop-po-owner").exists()
    assert (paths.parked_dir("sop") / "sop-po-owner.json").is_file()


# ---------------------------------------------------------------------------
# Avatar tile apply (red tile for every crew in the team)
# ---------------------------------------------------------------------------

from backend import ghost_avatar as ga  # noqa: E402


def _fake_sync_write_records(paths, names, *, source="package"):
    """Simulate what the agent sync does: create ``source=package`` crew records
    in config.json with NO avatar, so apply_team_avatars has records to pin."""
    cfg = ts._read_json(paths.config_path, {})
    agents = cfg.setdefault("agents", {})
    for n in names:
        agents.setdefault(n, {"kiro_agent": n, "source": source, "description": ""})
    ts._write_json(paths.config_path, cfg)


def test_install_records_tile(scratch, paths):
    repo = make_team_repo(scratch, "sop",
                        members=[("sop-dev-architect", ["dev"])],
                        helpers=[("sop-dev-reviewer", ["dev"])],
                        appearance="#de2121")
    ts.install_batch(paths, [repo])
    rec = ts.read_record(paths)["teams"]["sop"]
    assert rec["tile"] == "#de2121"
    assert rec["members"]["sop-dev-architect"]["tile"] == "#de2121"
    assert rec["members"]["sop-dev-reviewer"]["tile"] == "#de2121"
    # not applied yet (sync has not created records)
    assert rec["members"]["sop-dev-architect"]["avatar_applied"] is None


def test_apply_avatars_pins_red_tile_keeping_face(scratch, paths):
    repo = make_team_repo(scratch, "sop",
                        members=[("sop-dev-architect", ["dev"])],
                        helpers=[("sop-dev-reviewer", ["dev"])],
                        appearance="#de2121")
    ts.install_batch(paths, [repo])
    _fake_sync_write_records(paths, ["sop-dev-architect", "sop-dev-reviewer"])
    out = ts.apply_team_avatars(paths, "sop")
    assert set(out["applied"]) == {"sop-dev-architect", "sop-dev-reviewer"}

    cfg = ts._read_json(paths.config_path, {})
    for name in ("sop-dev-architect", "sop-dev-reviewer"):
        av = cfg["agents"][name]["avatar"]
        assert av["kind"] == "ghost"
        assert av["traits"]["tile"] == "#de2121"
        # face is the NAME-derived face, tile aside
        face = ga.seeded_traits(name)
        for axis in ("eyes", "brows", "mouth", "accessory", "prop", "blush", "flip"):
            assert av["traits"][axis] == face[axis]
    # avatar_applied recorded in the install record
    rec = ts.read_record(paths)["teams"]["sop"]
    assert rec["members"]["sop-dev-architect"]["avatar_applied"]["traits"]["tile"] == "#de2121"


def test_apply_avatars_idempotent(scratch, paths):
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])],
                        appearance="#de2121")
    ts.install_batch(paths, [repo])
    _fake_sync_write_records(paths, ["sop-dev-architect"])
    first = ts.apply_team_avatars(paths, "sop")
    assert first["applied"] == ["sop-dev-architect"]
    cfg1 = ts._read_json(paths.config_path, {})
    second = ts.apply_team_avatars(paths, "sop")
    # still 'applied' (correct value present) but config unchanged
    assert second["applied"] == ["sop-dev-architect"]
    cfg2 = ts._read_json(paths.config_path, {})
    assert cfg1["agents"]["sop-dev-architect"]["avatar"] == cfg2["agents"]["sop-dev-architect"]["avatar"]


def test_apply_avatars_skips_user_customized(scratch, paths):
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])],
                        appearance="#de2121")
    ts.install_batch(paths, [repo])
    _fake_sync_write_records(paths, ["sop-dev-architect"])
    # user picked an image avatar by hand BEFORE we apply
    cfg = ts._read_json(paths.config_path, {})
    cfg["agents"]["sop-dev-architect"]["avatar"] = {"kind": "image", "v": 7}
    ts._write_json(paths.config_path, cfg)

    out = ts.apply_team_avatars(paths, "sop")
    assert out["skipped_user_customized"] == ["sop-dev-architect"]
    assert out["applied"] == []
    cfg2 = ts._read_json(paths.config_path, {})
    # untouched
    assert cfg2["agents"]["sop-dev-architect"]["avatar"] == {"kind": "image", "v": 7}


def test_apply_avatars_reapplies_over_its_own_last_value(scratch, paths):
    # The sync prunes+recreates records with no avatar on uninstall/disable, but
    # even if a stale app-applied avatar survives, re-apply recognises it as its
    # own (avatar_applied) and may update it — not a user choice.
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])],
                        appearance="#de2121")
    ts.install_batch(paths, [repo])
    _fake_sync_write_records(paths, ["sop-dev-architect"])
    ts.apply_team_avatars(paths, "sop")
    # Simulate the record still holding the app's own avatar; change the team
    # tile via the record and re-apply — the app's own value is replaceable.
    rec = ts.read_record(paths)
    rec["teams"]["sop"]["members"]["sop-dev-architect"]["tile"] = "#21a5de"
    ts._write_record(paths, rec)
    out = ts.apply_team_avatars(paths, "sop")
    assert out["applied"] == ["sop-dev-architect"]
    cfg = ts._read_json(paths.config_path, {})
    assert cfg["agents"]["sop-dev-architect"]["avatar"]["traits"]["tile"] == "#21a5de"


def test_apply_avatars_only_live_members(scratch, paths):
    # po-owner is parked (only dev enabled); apply must not pin a parked crew.
    repo = make_team_repo(scratch, "sop",
                        members=[("sop-dev-architect", ["dev"]), ("sop-po-owner", ["po"])],
                        subteams=("dev", "po"), appearance="#de2121")
    ts.install_batch(paths, [repo], selections={"sop": {"subteams": ["dev"]}})
    # sync would only create a record for the live crew
    _fake_sync_write_records(paths, ["sop-dev-architect"])
    out = ts.apply_team_avatars(paths, "sop")
    assert out["applied"] == ["sop-dev-architect"]
    # po-owner is not live -> never considered
    assert "sop-po-owner" not in out["applied"]
    assert "sop-po-owner" not in out["missing_record"]


def test_apply_avatars_per_member_override(scratch, paths):
    repo = make_team_repo(scratch, "sop",
                        members=[("sop-dev-architect", ["dev"]), ("sop-dev-special", ["dev"])],
                        appearance="#de2121",
                        member_appearance={"sop-dev-special": "#21a5de"})
    ts.install_batch(paths, [repo])
    _fake_sync_write_records(paths, ["sop-dev-architect", "sop-dev-special"])
    ts.apply_team_avatars(paths, "sop")
    cfg = ts._read_json(paths.config_path, {})
    assert cfg["agents"]["sop-dev-architect"]["avatar"]["traits"]["tile"] == "#de2121"
    assert cfg["agents"]["sop-dev-special"]["avatar"]["traits"]["tile"] == "#21a5de"


def test_apply_avatars_missing_record_reported(scratch, paths):
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])],
                        appearance="#de2121")
    ts.install_batch(paths, [repo])
    # no sync at all -> no agents block -> all members missing
    out = ts.apply_team_avatars(paths, "sop")
    assert out["applied"] == []
    assert "sop-dev-architect" in out["missing_record"]


def test_apply_avatars_no_tile_leaves_seeded_face(scratch, paths):
    # team with NO appearance -> no tile -> nothing pinned (seeded face stays)
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])])
    ts.install_batch(paths, [repo])
    _fake_sync_write_records(paths, ["sop-dev-architect"])
    out = ts.apply_team_avatars(paths, "sop")
    assert out["applied"] == []
    cfg = ts._read_json(paths.config_path, {})
    assert "avatar" not in cfg["agents"]["sop-dev-architect"]


def test_apply_avatars_only_team_records(scratch, paths):
    # a crew from ANOTHER source must never be touched
    r1 = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])],
                        appearance="#de2121")
    ts.install_batch(paths, [r1])
    _fake_sync_write_records(paths, ["sop-dev-architect"])
    # an unrelated non-team crew in config
    cfg = ts._read_json(paths.config_path, {})
    cfg["agents"]["my-own-crew"] = {"kiro_agent": "my-own-crew", "source": "config"}
    ts._write_json(paths.config_path, cfg)
    ts.apply_team_avatars(paths, "sop")
    cfg2 = ts._read_json(paths.config_path, {})
    assert "avatar" not in cfg2["agents"]["my-own-crew"]
