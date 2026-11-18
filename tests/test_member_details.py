"""Tests for team-hub per-member details (backend.member_details).

Covers the GET /teams/members data builder against:
  * a small, fully-featured FIXTURE team repo (triggers, delegates_to, tools,
    toolsSettings commands + write paths, a prompt Network-egress section,
    skills with front matter), as a SOURCE repo and as an INSTALLED team;
  * the REAL crew-team-sopra repo, read-only, when present on this machine.

Fixtures live in a gitignored scratch dir (NOT pytest tmp_path, whose basetemp
is under the sandbox-refused ~/.kiro/crew/scratch); all ~/.kiro paths are
redirected through TeamPaths so nothing touches the real home.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import member_details as md
from backend import team_service as ts
from backend.team_service import TeamPaths

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SCRATCH = _REPO_ROOT / ".team-test-scratch"
_REAL_SOPRA = Path(os.environ.get("TEAM_HUB_TEST_REPO", str(_REPO_ROOT.parent / "kiro-crew-team-ops"))).expanduser()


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
# A fully-featured fixture team repo
# ---------------------------------------------------------------------------

TOKEN_ROOT = ts.PLACEHOLDER_TEAM_ROOT


def _write_skill(repo: Path, slug: str, name: str, desc: str) -> None:
    sk = repo / "skills" / slug
    sk.mkdir(parents=True, exist_ok=True)
    (sk / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: '{desc}'\ntriggers: ['x']\n---\n\n# {name}\n\nbody\n",
        encoding="utf-8",
    )


def _agent(name: str, *, tools, commands=None, write_paths=None, skills=()):
    spec = {
        "name": name,
        "description": f"{name} does useful work.",
        "tools": list(tools),
        "resources": [
            f"file://{TOKEN_ROOT}/rules/secure-by-default.md",
            *[f"file://{TOKEN_ROOT}/skills/{s}/SKILL.md" for s in skills],
        ],
        "prompt": f"file://{TOKEN_ROOT}/prompts/{name}.md",
    }
    settings = {}
    if commands is not None:
        settings["shell"] = {"allowedCommands": list(commands)}
    if write_paths is not None:
        settings["write"] = {"allowedPaths": list(write_paths)}
    if settings:
        spec["toolsSettings"] = settings
    return spec


def make_full_repo(root: Path, code: str = "sop") -> Path:
    """A FORMAT v1 team repo with one member + one helper, fully populated."""
    repo = root / f"crew-team-{code}"
    for sub in ("agents", "prompts", "skills", "rules"):
        (repo / sub).mkdir(parents=True, exist_ok=True)
    (repo / "rules" / "secure-by-default.md").write_text("# rule\n", encoding="utf-8")

    _write_skill(repo, "adr-generation", "adr-generation", "Create architecture decision records.")
    _write_skill(repo, "api-patterns", "api-patterns", "Apply API design patterns.")

    member = f"{code}-dev-architect"
    helper = f"{code}-dev-reviewer"

    mspec = _agent(
        member,
        tools=["read", "grep", "write", "shell", "subagent"],
        commands=["git status", "npm test"],
        write_paths=["outputs/docs/tech/**", "coding-agent-briefing.md"],
        skills=["adr-generation", "api-patterns"],
    )
    (repo / "agents" / f"{member}.json").write_text(json.dumps(mspec, indent=2), encoding="utf-8")
    # member prompt WITH a Network egress section
    (repo / "prompts" / f"{member}.md").write_text(
        "# Architect\n\n## Responsibilities\n\n- design\n\n"
        "## Network egress (allowed remote hosts)\n\n"
        "This agent may contact ONLY these hosts:\n\n"
        "- `${BACKBONE_GITLAB_HOST}`\n"
        "- `registry.example.com`\n\n"
        "## Team delegation\n\n- `x`\n",
        encoding="utf-8",
    )

    hspec = _agent(helper, tools=["read", "grep"], skills=["adr-generation"])
    (repo / "agents" / f"{helper}.json").write_text(json.dumps(hspec, indent=2), encoding="utf-8")
    (repo / "prompts" / f"{helper}.md").write_text("# Reviewer\n\nNo network section here.\n", encoding="utf-8")

    manifest = {
        "schema": 1,
        "code": code,
        "name": "Sopra",
        "version": "1.0.0",
        "description": "test team",
        "subteams": [{"code": "dev", "name": "Development"}, {"code": "po", "name": "Product Ownership"}],
        "members": [
            {
                "name": member,
                "file": f"agents/{member}.json",
                "subteams": ["dev", "po"],
                "triggers": 'design the architecture, make an ADR, "architecture", "ADR"',
                "delegates_to": [helper],
            }
        ],
        "helpers": [
            {"name": helper, "file": f"agents/{helper}.json", "subteams": ["dev"]}
        ],
        "skills": ["adr-generation", "api-patterns"],
        "rules": ["secure-by-default"],
        "hooks": [],
    }
    import yaml

    (repo / "team.yml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    return repo


# ---------------------------------------------------------------------------
# Plain-word tool mapping
# ---------------------------------------------------------------------------


def test_tool_in_words_known_and_unknown():
    assert md.tool_in_words("read") == "read files"
    assert md.tool_in_words("shell") == "run commands"
    assert md.tool_in_words("subagent") == "hand work to helpers"
    # unknown id falls back to the raw id, never raises
    assert md.tool_in_words("totally-unknown") == "totally-unknown"


# ---------------------------------------------------------------------------
# Network egress parsing
# ---------------------------------------------------------------------------


def test_network_hosts_parsed(scratch):
    repo = make_full_repo(scratch)
    hosts = md.network_hosts_from_prompt(repo / "prompts" / "sop-dev-architect.md")
    assert hosts == ["${BACKBONE_GITLAB_HOST}", "registry.example.com"]


def test_network_hosts_absent_is_empty(scratch):
    repo = make_full_repo(scratch)
    assert md.network_hosts_from_prompt(repo / "prompts" / "sop-dev-reviewer.md") == []


def test_network_hosts_missing_file_is_empty(scratch):
    assert md.network_hosts_from_prompt(scratch / "nope.md") == []


# ---------------------------------------------------------------------------
# Skill front matter
# ---------------------------------------------------------------------------


def test_skill_front_matter(scratch):
    repo = make_full_repo(scratch)
    fm = md.skill_front_matter(repo / "skills" / "adr-generation" / "SKILL.md")
    assert fm["name"] == "adr-generation"
    assert "architecture decision" in fm["description"].lower()


def test_skill_front_matter_missing_is_empty(scratch):
    assert md.skill_front_matter(scratch / "no" / "SKILL.md") == {}


# ---------------------------------------------------------------------------
# Full detail: source repo
# ---------------------------------------------------------------------------


def test_member_details_source_repo(paths, scratch):
    repo = make_full_repo(scratch)
    data = md.member_details(paths, source=str(repo))

    assert data["code"] == "sop"
    assert data["name"] == "Sopra"
    assert len(data["members"]) == 2  # 1 member + 1 helper

    member = next(m for m in data["members"] if m["name"] == "sop-dev-architect")
    helper = next(m for m in data["members"] if m["name"] == "sop-dev-reviewer")

    # 1. what it does
    assert member["description"]
    # 2. when it is used
    assert member["role"] == "member"
    assert "triggers" in member and len(member["triggers"]) == 4
    assert "design the architecture" in member["triggers"]
    assert member["subteam_names"] == ["Development", "Product Ownership"]
    assert "matches one of its triggers" in member["when_line"]
    # 3. what it can do — plain words + raw id
    ids = {t["id"] for t in member["tools"]}
    labels = {t["label"] for t in member["tools"]}
    assert ids == {"read", "grep", "write", "shell", "subagent"}
    assert "run commands" in labels and "hand work to helpers" in labels
    # 4. limits
    assert member["limits"]["allowed_commands"] == ["git status", "npm test"]
    assert "outputs/docs/tech/**" in member["limits"]["allowed_write_paths"]
    assert member["limits"]["allowed_network_hosts"] == [
        "${BACKBONE_GITLAB_HOST}", "registry.example.com"
    ]
    assert "hook blocks" in member["limits"]["note"]
    # 5. hands work to
    assert [h["name"] for h in member["hands_to"]] == ["sop-dev-reviewer"]
    assert member["hands_to"][0]["description"]
    # 6. skills
    assert member["skills_count"] == 2
    skill_names = {s["name"] for s in member["skills"]}
    assert skill_names == {"adr-generation", "api-patterns"}
    assert all(s["description"] for s in member["skills"])

    # helper: no triggers, "only used when" line, delegated-from the member
    assert helper["role"] == "helper"
    assert helper["triggers"] == []
    assert "Only used when sop-dev-architect hands work to it" in helper["when_line"]


# ---------------------------------------------------------------------------
# Full detail: installed team (specs read from ~/.kiro/agents, prompts from team root)
# ---------------------------------------------------------------------------


def test_member_details_installed_team(paths, scratch):
    repo = make_full_repo(scratch)
    m = ts.load_manifest(repo)
    # install into the scratch ~/.kiro
    ts.install_team(paths, m)

    data = md.member_details(paths, code="sop")
    assert data["code"] == "sop"
    names = {e["name"] for e in data["members"]}
    assert names == {"sop-dev-architect", "sop-dev-reviewer"}

    member = next(e for e in data["members"] if e["name"] == "sop-dev-architect")
    # spec was found at ~/.kiro/agents/sop-sop-dev-architect.json
    assert member["spec_found"] is True
    assert member["limits"]["allowed_commands"] == ["git status", "npm test"]
    # network hosts read from the installed team's prompts/ copy
    assert member["limits"]["allowed_network_hosts"] == [
        "${BACKBONE_GITLAB_HOST}", "registry.example.com"
    ]
    # skills resolved from the installed team's skills/ copy
    assert member["skills_count"] == 2


def test_member_details_installed_helper_parked_still_readable(paths, scratch):
    """A parked helper's spec lives under team/<code>/parked/agents and is still read."""
    repo = make_full_repo(scratch)
    m = ts.load_manifest(repo)
    # install only the 'po' sub-team so the dev-only helper is parked
    ts.install_team(paths, m, selected_subteams=["po"])

    data = md.member_details(paths, code="sop")
    helper = next(e for e in data["members"] if e["name"] == "sop-dev-reviewer")
    assert helper["spec_found"] is True
    assert helper["role"] == "helper"


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------


def test_member_details_requires_code_or_source(paths):
    with pytest.raises(ts.TeamError):
        md.member_details(paths)


def test_member_details_uninstalled_code_errors(paths):
    with pytest.raises(ts.TeamError):
        md.member_details(paths, code="zz")


def test_member_details_missing_spec_is_soft(paths, scratch):
    """A member whose agent JSON is missing yields empty tools/limits, not a crash."""
    repo = make_full_repo(scratch)
    (repo / "agents" / "sop-dev-architect.json").unlink()
    data = md.member_details(paths, source=str(repo))
    member = next(m for m in data["members"] if m["name"] == "sop-dev-architect")
    assert member["spec_found"] is False
    assert member["tools"] == []
    assert member["limits"]["allowed_commands"] == []
    # triggers still come from team.yml, so "when" is still meaningful
    assert len(member["triggers"]) == 4


# ---------------------------------------------------------------------------
# Against the REAL crew-team-sopra (read-only, skipped if absent)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not _REAL_SOPRA.is_dir(), reason="crew-team-sopra not present")
def test_member_details_real_sopra(paths):
    data = md.member_details(paths, source=str(_REAL_SOPRA))
    assert data["code"] == "sop"
    # 1 captain + 11 leads (all routable members) + 23 helpers = 35
    assert len(data["members"]) == 35
    roles = [m["role"] for m in data["members"]]
    assert roles.count("member") == 12
    assert roles.count("helper") == 23
    team_roles = [m["team_role"] for m in data["members"] if m["role"] == "member"]
    assert team_roles.count("captain") == 1
    assert team_roles.count("lead") == 11

    arch = next(m for m in data["members"] if m["name"] == "sop-dev-architect")
    assert arch["role"] == "member"
    assert arch["team_role"] == "lead"
    assert arch["triggers"]  # has triggers
    assert arch["subteam_names"] == ["Development"]
    assert {t["id"] for t in arch["tools"]} == {"read", "grep", "write", "subagent"}
    assert "outputs/docs/tech/**" in arch["limits"]["allowed_write_paths"]
    # its two helpers first, then its 10 peer leads (never the captain)
    hands = [h["name"] for h in arch["hands_to"]]
    assert hands[:2] == ["sop-dev-tech-reviewer", "sop-dev-architecture-governance"]
    assert len(hands) == 12 and "sop-qa-tester" in hands
    assert "sop-hub-lead-captain" not in hands
    assert arch["skills_count"] > 10  # architect carries many SDLC skills

    # delivery engineer has shell commands + a network host
    de = next(m for m in data["members"] if m["name"] == "sop-dev-delivery-engineer")
    assert len(de["limits"]["allowed_commands"]) > 10
    assert de["limits"]["allowed_network_hosts"] == ["${BACKBONE_GITLAB_HOST}"]

    # every helper has empty triggers and an "only used when" line
    for m in data["members"]:
        if m["role"] == "helper":
            assert m["triggers"] == []
            assert "Only used when" in m["when_line"] or "a member hands work" in m["when_line"]
