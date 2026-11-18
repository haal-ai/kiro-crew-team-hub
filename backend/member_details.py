"""Per-member "what it can do / when it is used" details for the Teams page.

Reads, for one team repo (an INSTALLED team folder under ``~/.kiro/teams/<code>``
OR a SOURCE repo staged from a path / git URL), a plain-English description of
every member and helper: what it does, when it is triggered, what it can do
(tools in plain words), its limits (allowed commands / write paths / network
hosts), the helpers it hands work to, and its skills.

Everything is built from the FILES ON DISK — no gateway, no engine, no live
agent load — so the same view works for an installed team and for a source repo
AFTER validation (before install), letting a user decide what to install.

Data sources, per member/helper (all tolerant of missing fields):
  * ``team.yml``            — name, role (member|helper), sub-teams, triggers,
                              delegates_to.
  * ``agents/<file>.json``  — description, tools, toolsSettings.shell.allowedCommands,
                              toolsSettings.write.allowedPaths.
  * ``prompts/<name>.md``   — the "## Network egress" section's allowed hosts.
  * ``skills/<s>/SKILL.md``  — each skill's front-matter name + description
                              (resolved from the agent JSON ``resources`` list).

This module imports no engine code and writes nothing.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from . import team_service


# ---------------------------------------------------------------------------
# Plain-word mapping for Kiro built-in tools
# ---------------------------------------------------------------------------

# kiro-cli 2.26.1 built-in tool ids -> short, non-native-English-friendly words.
_TOOL_WORDS: dict[str, str] = {
    "read": "read files",
    "write": "write files",
    "grep": "search text in files",
    "glob": "find files by name",
    "code": "read and edit code",
    "shell": "run commands",
    "web_fetch": "fetch web pages",
    "web_search": "search the web",
    "subagent": "hand work to helpers",
    "use_aws": "query AWS",
    "knowledge": "search the knowledge base",
    "introspect": "read app documentation",
    "goal": "track a goal",
    "todo_list": "keep a task list",
}


def tool_in_words(tool_id: str) -> str:
    """Return a plain-word gloss for a tool id (falls back to the raw id)."""
    return _TOOL_WORDS.get(tool_id, tool_id)


# ---------------------------------------------------------------------------
# Small readers (all fail soft)
# ---------------------------------------------------------------------------


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _parse_triggers(raw: Any) -> list[str]:
    """team.yml triggers may be a YAML list OR a comma-joined string. Normalise."""
    if isinstance(raw, list):
        items = [str(x).strip() for x in raw]
    elif isinstance(raw, str):
        # split on commas that are not inside quotes is overkill here; the file
        # uses plain comma separation with a few quoted phrases.
        items = [p.strip().strip('"').strip() for p in raw.split(",")]
    else:
        return []
    return [i for i in items if i]


_NET_HEADING_RE = re.compile(r"^#{1,6}\s*network egress", re.IGNORECASE)
_BULLET_RE = re.compile(r"^\s*[-*]\s+(.*\S)\s*$")


def network_hosts_from_prompt(prompt_path: Path) -> list[str]:
    """Extract allowed hosts from a prompt's ``## Network egress`` section.

    Returns the bullet items under the first Network-egress heading, up to the
    next heading. Each item is cleaned of surrounding backticks. Missing file or
    missing section -> empty list.
    """
    try:
        lines = prompt_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    hosts: list[str] = []
    in_section = False
    for line in lines:
        if _NET_HEADING_RE.match(line):
            in_section = True
            continue
        if in_section:
            if line.lstrip().startswith("#"):
                break  # next heading ends the section
            m = _BULLET_RE.match(line)
            if m:
                host = m.group(1).strip().strip("`").strip()
                if host:
                    hosts.append(host)
    return hosts


_FRONT_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def skill_front_matter(skill_md: Path) -> dict:
    """Read a SKILL.md front matter -> {name, description}. Fail soft to {}."""
    try:
        text = skill_md.read_text(encoding="utf-8")
    except OSError:
        return {}
    m = _FRONT_RE.match(text)
    block = m.group(1) if m else text[:600]
    out: dict[str, str] = {}
    for key in ("name", "description"):
        km = re.search(rf"^{key}\s*:\s*(.+)$", block, re.MULTILINE)
        if km:
            val = km.group(1).strip().strip("'\"").strip()
            out[key] = val
    return out


def _skill_slug_from_resource(resource: str) -> str | None:
    """``file://__TEAM_ROOT__/skills/<slug>/SKILL.md`` -> ``<slug>``."""
    m = re.search(r"/skills/([^/]+)/SKILL\.md\s*$", resource)
    return m.group(1) if m else None


# ---------------------------------------------------------------------------
# Resolve a team repo root (installed folder or a source repo)
# ---------------------------------------------------------------------------


def resolve_repo_dir(paths: "team_service.TeamPaths", *, code: str | None, source: str | None) -> Path:
    """Return the on-disk repo dir to read from.

    * ``code``   -> an INSTALLED team's payload at ``~/.kiro/teams/<code>`` (which
      holds team.yml + prompts/ + skills/; the live agent specs are in
      ``~/.kiro/agents`` but the payload copy of agents/ is NOT kept, so for an
      installed team we read agent specs from ``~/.kiro/agents/<code>-<name>.json``).
    * ``source`` -> a source repo: a local path (read in place) or a git URL
      (staged via team_service.fetch_to_staging). Its agents live in ``agents/``.
    """
    if code:
        root = paths.team_root(code)
        if not root.is_dir():
            raise team_service.TeamError(f"team {code!r} is not installed")
        return root
    if source:
        staged = team_service.fetch_to_staging(
            paths, {"location": source, "kind": None}
        )
        return staged
    raise team_service.TeamError("either 'code' or 'source' is required")


def _agent_spec_path(
    paths: "team_service.TeamPaths",
    repo_dir: Path,
    *,
    code: str | None,
    name: str,
    file_rel: str,
) -> Path | None:
    """Where to read an agent's JSON spec from.

    For a SOURCE repo the spec is ``<repo>/agents/<file>``. For an INSTALLED team
    the payload has no agents/ dir, so we read the materialised live spec at
    ``~/.kiro/agents/<code>-<name>.json`` and fall back to the parked copy.
    """
    if code is None:
        cand = repo_dir / file_rel if file_rel else None
        return cand if cand and cand.is_file() else None
    live = paths.agent_file(code, name)
    if live.is_file():
        return live
    parked = paths.parked_dir(code) / f"{name}.json"
    return parked if parked.is_file() else None


# ---------------------------------------------------------------------------
# Build the per-member detail
# ---------------------------------------------------------------------------


def _member_detail(
    paths: "team_service.TeamPaths",
    repo_dir: Path,
    manifest: "team_service.TeamManifest",
    agent: dict,
    *,
    role: str,
    code: str | None,
    subteam_names: dict[str, str],
) -> dict:
    name = str(agent.get("name", ""))
    file_rel = str(agent.get("file", ""))
    subteams = [str(s) for s in (agent.get("subteams") or [])]
    triggers = _parse_triggers(agent.get("triggers"))
    delegates_to = [str(d) for d in (agent.get("delegates_to") or [])]

    spec_path = _agent_spec_path(paths, repo_dir, code=code, name=name, file_rel=file_rel)
    spec = _read_json(spec_path) if spec_path else None
    spec = spec or {}

    tools = [str(t) for t in (spec.get("tools") or [])]
    tools_plain = [{"id": t, "label": tool_in_words(t)} for t in tools]

    ts = spec.get("toolsSettings") or {}
    shell = ts.get("shell") or {}
    write = ts.get("write") or {}
    allowed_commands = [str(c) for c in (shell.get("allowedCommands") or [])]
    allowed_write_paths = [str(p) for p in (write.get("allowedPaths") or [])]

    # Network hosts come from the prompt body. The prompt lives at
    # <repo>/prompts/<name>.md for a source repo and <team_root>/prompts/<name>.md
    # for an installed team (same relative layout under repo_dir).
    prompt_rel = f"prompts/{name}.md"
    network_hosts = network_hosts_from_prompt(repo_dir / prompt_rel)

    # Skills: resolve the slugs from the spec resources, read each front matter.
    skills: list[dict] = []
    for res in spec.get("resources") or []:
        slug = _skill_slug_from_resource(str(res))
        if not slug:
            continue
        fm = skill_front_matter(repo_dir / "skills" / slug / "SKILL.md")
        skills.append({
            "slug": slug,
            "name": fm.get("name", slug),
            "description": fm.get("description", ""),
        })

    # Helpers this member hands work to (name + description), resolved from the
    # manifest + their own spec description.
    hands_to: list[dict] = []
    by_name = {str(a.get("name")): a for a in manifest.all_agents}
    for target in delegates_to:
        tdict = by_name.get(target, {})
        tfile = str(tdict.get("file", ""))
        tspec_path = _agent_spec_path(paths, repo_dir, code=code, name=target, file_rel=tfile)
        tspec = _read_json(tspec_path) if tspec_path else None
        hands_to.append({
            "name": target,
            "description": (tspec or {}).get("description", "") if tspec else "",
        })

    # "When it is used" plain line.
    if role == "helper":
        # find which member(s) delegate to this helper
        callers = [
            str(a.get("name"))
            for a in manifest.members
            if name in [str(d) for d in (a.get("delegates_to") or [])]
        ]
        if callers:
            when_line = "Only used when " + " or ".join(callers) + " hands work to it."
        else:
            when_line = "A helper: only used when a member hands work to it."
    else:
        when_line = (
            "Kiro Crew sends a task to this member when the task matches one of "
            "its triggers, or you can call it by name."
        )

    return {
        "name": name,
        "role": role,
        # captain | lead from team.yml (members only); "" otherwise
        "team_role": str(agent.get("role") or "") if role == "member" else "",
        "description": spec.get("description", "") or str(agent.get("description", "")),
        "subteams": subteams,
        "subteam_names": [subteam_names.get(s, s) for s in subteams],
        "triggers": triggers,
        "when_line": when_line,
        "tools": tools_plain,
        "limits": {
            "allowed_commands": allowed_commands,
            "allowed_write_paths": allowed_write_paths,
            "allowed_network_hosts": network_hosts,
            "note": (
                "The Backbone hook blocks any command, file write or network host "
                "that is not in these lists."
            ),
        },
        "hands_to": hands_to,
        "skills": skills,
        "skills_count": len(skills),
        "spec_found": bool(spec),
    }


def member_details(
    paths: "team_service.TeamPaths",
    *,
    code: str | None = None,
    source: str | None = None,
) -> dict:
    """All members + helpers of one team, with full per-member detail.

    Pass ``code`` for an installed team, or ``source`` (path / git URL) for a
    not-yet-installed source repo. Returns ``{code, name, members:[...]}`` where
    each entry carries the fields documented in the module docstring.
    """
    repo_dir = resolve_repo_dir(paths, code=code, source=source)
    manifest = team_service.load_manifest(repo_dir)
    subteam_names = {str(s.get("code")): str(s.get("name", s.get("code"))) for s in manifest.subteams}

    entries: list[dict] = []
    for agent in manifest.members:
        entries.append(
            _member_detail(
                paths, repo_dir, manifest, agent,
                role="member", code=code, subteam_names=subteam_names,
            )
        )
    for agent in manifest.helpers:
        entries.append(
            _member_detail(
                paths, repo_dir, manifest, agent,
                role="helper", code=code, subteam_names=subteam_names,
            )
        )

    return {
        "code": manifest.code,
        "name": manifest.name,
        "description": manifest.description,
        "subteams": [
            {"code": str(s.get("code")), "name": str(s.get("name", s.get("code")))}
            for s in manifest.subteams
        ],
        "members": entries,
    }
