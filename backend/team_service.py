"""Team install / lifecycle service for the team-hub Kiro Crew app.

Replaces the per-repo "Packs" install model with the round-2 **team** model:
Backbone specialists are delivered as GLOBAL Kiro Crew crew members, grouped
into TEAMS distributed one-git-repo-per-team. A team repo is install-ready
(FORMAT v1); this service clones/copies it, validates it, collision-checks it
against everything already present, and materializes it atomically into
``~/.kiro/agents`` (the live specs) + ``~/.kiro/teams/<code>`` (the payload),
keeping an app-owned install record as the single source of truth for the
team/sub-team grouping that Kiro Crew core cannot represent.

TRUST BOUNDARY: this module runs IN-PROCESS in the gateway with full privilege,
so unlike a sandboxed worker it CAN write ``~/.kiro/agents``. It never imports
the Backbone engine, and it NEVER writes ``~/.kiro/crew/config.json`` (the agent
sync owns that file).

Every real path is injectable through :class:`TeamPaths` so unit tests run
entirely inside a scratch dir and never touch the real ``~/.kiro``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import ghost_avatar
from .ghost_avatar import normalize_tile

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# FORMAT v1 constants
# ---------------------------------------------------------------------------

# <team 2-3>-<subteam 2-3>-<expressive ...>, lowercase, total <= 63 chars.
NAME_RE = re.compile(r"^[a-z]{2,3}-[a-z]{2,3}-[a-z0-9]+(-[a-z0-9]+)*$")
NAME_MAX = 63
CODE_RE = re.compile(r"^[a-z]{2,3}$")

PLACEHOLDER_TEAM_ROOT = "__TEAM_ROOT__"
PLACEHOLDER_AGENT_FILE = "__AGENT_FILE__"
PLACEHOLDER_AGENT_NAME = "__AGENT_NAME__"
# The absolute path of the running gateway's own ``kirocrew`` launcher. A team
# repo writes this placeholder in an agent's ``mcpServers[*].command`` instead
# of a machine-specific path, and install resolves it to the launcher that
# belongs to THIS gateway (see :func:`resolve_kirocrew_bin`), so the installed
# agent mounts the same Kiro Crew MCP servers the gateway itself serves.
PLACEHOLDER_KIROCREW_BIN = "__KIROCREW_BIN__"

# Member roles (team.yml ``role:``, members only). A team has at most ONE
# captain: the entry point the person talks to. A lead does the work in its
# area. The install record keeps ``role`` = member|helper (routability) and
# stores this value separately as ``team_role``.
ROLE_CAPTAIN = "captain"
ROLE_LEAD = "lead"
MEMBER_ROLES = {ROLE_CAPTAIN, ROLE_LEAD}

# The ONLY installed agents a captain may be built from. A team repo can never
# name an arbitrary base: that would let a third-party repo clone, for example,
# the all-tools default agent under its own prompt.
CAPTAIN_BASES = {"kirocrew-conductor"}
# Keys a captain overlay may NOT set: its tools, MCP servers, hooks and
# permissions come only from the base.
CAPTAIN_OVERLAY_FORBIDDEN = ("mcpServers", "hooks", "allowedTools", "toolsSettings",
                             "permissions", "includeMcpJson", "model")


# ---------------------------------------------------------------------------
# Injectable paths
# ---------------------------------------------------------------------------


@dataclass
class TeamPaths:
    """All real filesystem roots the service touches, injectable for tests.

    Defaults resolve the real ``~/.kiro`` tree and the app's own data dir. Tests
    pass a scratch root so nothing under the real home is ever read or written.
    """

    agents_home: Path
    teams_home: Path
    config_path: Path
    data_dir: Path

    @classmethod
    def resolve(cls, config: dict | None = None) -> "TeamPaths":
        config = config or {}
        home = Path(os.environ.get("HOME", str(Path.home())))

        def pick(env: str, cfg_key: str, default: Path) -> Path:
            if config.get(cfg_key):
                return Path(str(config[cfg_key])).expanduser()
            if os.environ.get(env):
                return Path(os.environ[env]).expanduser()
            return default

        agents_home = pick("AGENTS_HOME", "agents_home", home / ".kiro" / "agents")
        teams_home = pick("TEAMS_HOME", "teams_home", home / ".kiro" / "teams")
        config_path = pick("CONFIG_PATH", "config_path", home / ".kiro" / "crew" / "config.json")
        # App data dir: the gateway sets a per-app data dir; default under the
        # installed app tree. The install record + staging live here.
        default_data = home / ".kiro" / "crew" / "apps" / "team-hub" / "data"
        data_dir = pick("APP_DATA_DIR", "data_dir", default_data)
        return cls(
            agents_home=agents_home,
            teams_home=teams_home,
            config_path=config_path,
            data_dir=data_dir,
        )

    # Derived locations ----------------------------------------------------

    @property
    def sources_file(self) -> Path:
        return self.data_dir / "team_sources.json"

    @property
    def record_file(self) -> Path:
        return self.data_dir / "teams.json"

    @property
    def staging_dir(self) -> Path:
        return self.data_dir / "staging"

    def team_root(self, code: str) -> Path:
        return self.teams_home / code

    def parked_dir(self, code: str) -> Path:
        return self.teams_home / code / "parked" / "agents"

    def agent_file(self, code: str, name: str) -> Path:
        return self.agents_home / f"{code}-{name}.json"


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


class TeamError(Exception):
    """A validation / collision / install failure with a user-facing message."""


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _write_text_atomic(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically (temp file in the same dir + rename).

    Used for every installed agent spec so a crash mid-write never leaves a
    truncated JSON on disk where kiro-cli would read it. The temp file is a
    sibling (same filesystem) so ``replace`` is an atomic rename.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if not text.endswith("\n"):
        text += "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _load_yaml(path: Path) -> dict:
    """Load a team.yml. Uses PyYAML when importable, else a tiny subset parser.

    The gateway venv ships PyYAML; the fallback keeps unit tests runnable on a
    bare interpreter and only needs to parse the FORMAT v1 shape.
    """
    text = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(text)
        return data if isinstance(data, dict) else {}
    except ImportError:
        return _mini_yaml(text)


def _mini_yaml(text: str) -> dict:  # pragma: no cover - PyYAML present in gateway venv + tests
    """Fallback when PyYAML is unavailable. team.yml needs a real YAML parser."""
    raise TeamError("PyYAML is required to parse team.yml")


# ---------------------------------------------------------------------------
# Sources: ordered list of team repos (local path or git URL)
# ---------------------------------------------------------------------------


def list_sources(paths: TeamPaths) -> list[dict]:
    data = _read_json(paths.sources_file, {"sources": []})
    return list(data.get("sources", []))


def _save_sources(paths: TeamPaths, sources: list[dict]) -> None:
    _write_json(paths.sources_file, {"sources": sources})


def add_source(paths: TeamPaths, location: str, kind: str | None = None) -> list[dict]:
    location = (location or "").strip()
    if not location:
        raise TeamError("source location is required")
    if kind is None:
        kind = "git" if _looks_like_git_url(location) else "path"
    sources = list_sources(paths)
    if any(s.get("location") == location for s in sources):
        return sources  # idempotent: already present
    sources.append({"location": location, "kind": kind})
    _save_sources(paths, sources)
    return sources


def remove_source(paths: TeamPaths, location: str) -> list[dict]:
    sources = [s for s in list_sources(paths) if s.get("location") != location]
    _save_sources(paths, sources)
    return sources


def reorder_sources(paths: TeamPaths, ordered_locations: list[str]) -> list[dict]:
    current = {s.get("location"): s for s in list_sources(paths)}
    new: list[dict] = []
    for loc in ordered_locations:
        if loc in current:
            new.append(current.pop(loc))
    # keep any not mentioned, in their old order, appended at the end
    new.extend(current.values())
    _save_sources(paths, new)
    return new


def _looks_like_git_url(location: str) -> bool:
    return (
        location.startswith(("http://", "https://", "git@", "ssh://"))
        or location.endswith(".git")
    )


# ---------------------------------------------------------------------------
# Fetch into staging
# ---------------------------------------------------------------------------


def fetch_to_staging(
    paths: TeamPaths,
    source: dict,
    *,
    runner: Callable[[list[str], Path], subprocess.CompletedProcess] | None = None,
) -> Path:
    """Clone (git) or copy (local path) a team repo into a per-source staging dir.

    Git URLs are cloned ``--depth 1`` with the user's normal git environment, so
    the user's ambient credentials apply (an anonymous/credential-stripped clone
    fails on INTERNAL repos). Local paths are copied WITHOUT ``.git``. Returns the
    staged repo dir.
    """
    location = source["location"]
    kind = source.get("kind") or ("git" if _looks_like_git_url(location) else "path")
    paths.staging_dir.mkdir(parents=True, exist_ok=True)
    # Stable, filesystem-safe staging name derived from the location.
    readable = re.sub(r"[^A-Za-z0-9_.-]+", "_", location).strip("_")[:90] or "src"
    digest = hashlib.sha256(location.encode("utf-8")).hexdigest()[:20]
    stem = f"{readable}-{digest}"
    dest = paths.staging_dir / stem
    if dest.exists():
        shutil.rmtree(dest)

    if kind == "git":
        run = runner or _default_runner
        proc = run(["git", "clone", "--depth", "1", location, str(dest)], paths.staging_dir)
        if proc.returncode != 0:
            raise TeamError(
                f"git clone failed for {location!r}: {proc.stderr.strip() or proc.stdout.strip()}. "
                "Internal repos require your own git credentials to be configured."
            )
    else:
        src = Path(location).expanduser()
        if not src.is_dir():
            raise TeamError(f"local path not found or not a directory: {location}")
        shutil.copytree(src, dest, ignore=shutil.ignore_patterns(".git"))
    return dest


def _default_runner(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - fixed argv, user's git env on purpose
        cmd, cwd=str(cwd), capture_output=True, text=True, timeout=180, check=False
    )


# ---------------------------------------------------------------------------
# Validation against FORMAT v1
# ---------------------------------------------------------------------------


@dataclass
class TeamManifest:
    code: str
    name: str
    version: str
    description: str
    subteams: list[dict]  # [{code, name}]
    members: list[dict]
    helpers: list[dict]
    skills: list[str]
    rules: list[str]
    hooks: list[str]
    repo_dir: Path
    appearance: dict = field(default_factory=dict)
    # Optional team.yml ``workflow_enforcement``: "loose" (default) | "strict".
    workflow_enforcement: str = "loose"
    # Original source location, distinct from the disposable staging directory.
    source_location: str | None = None

    @property
    def subteam_codes(self) -> set[str]:
        return {str(s.get("code")) for s in self.subteams}

    @property
    def all_agents(self) -> list[dict]:
        return list(self.members) + list(self.helpers)

    @property
    def member_names(self) -> list[str]:
        return [str(a["name"]) for a in self.all_agents]

    @property
    def team_tile(self) -> str | None:
        app = self.appearance if isinstance(self.appearance, dict) else {}
        return normalize_tile(app.get("tile"))

    def tile_for(self, agent: dict) -> str | None:
        """The avatar tile for one member/helper: its own appearance.tile
        overrides the team tile. Returns a normalized hex or ``None``."""
        own = agent.get("appearance") or {}
        own_tile = normalize_tile(own.get("tile")) if isinstance(own, dict) else None
        return own_tile or self.team_tile


WORKFLOW_ENFORCEMENT_MODES = ("loose", "strict")
WORKFLOW_ENFORCEMENT_DEFAULT = "loose"
WORKFLOW_ENFORCEMENT_FILE = "workflow_enforcement"


def _parse_workflow_enforcement(value: object, code: object = None) -> str:
    """Normalize team.yml ``workflow_enforcement``; absent/invalid -> "loose"."""
    if value is None:
        return WORKFLOW_ENFORCEMENT_DEFAULT
    mode = str(value).strip().lower()
    if mode not in WORKFLOW_ENFORCEMENT_MODES:
        logger.warning(
            "team %s: invalid workflow_enforcement %r (expected loose|strict); using %r",
            code, value, WORKFLOW_ENFORCEMENT_DEFAULT,
        )
        return WORKFLOW_ENFORCEMENT_DEFAULT
    return mode


def load_manifest(repo_dir: Path) -> TeamManifest:
    ty = repo_dir / "team.yml"
    if not ty.is_file():
        raise TeamError(f"team repo has no team.yml: {repo_dir}")
    raw = _load_yaml(ty)
    try:
        return TeamManifest(
            code=str(raw["code"]),
            name=str(raw.get("name", raw["code"])),
            version=str(raw.get("version", "0")),
            description=str(raw.get("description", "")),
            subteams=list(raw.get("subteams", []) or []),
            members=list(raw.get("members", []) or []),
            helpers=list(raw.get("helpers", []) or []),
            skills=list(raw.get("skills", []) or []),
            rules=list(raw.get("rules", []) or []),
            hooks=list(raw.get("hooks", []) or []),
            repo_dir=repo_dir,
            appearance=dict(raw.get("appearance") or {}) if isinstance(raw.get("appearance"), dict) else {},
            workflow_enforcement=_parse_workflow_enforcement(raw.get("workflow_enforcement"), raw.get("code")),
        )
    except KeyError as exc:
        raise TeamError(f"team.yml missing required key: {exc}") from exc


def validate_manifest(m: TeamManifest) -> list[str]:
    """Return a list of validation errors (empty == valid)."""
    errors: list[str] = []

    if not CODE_RE.match(m.code):
        errors.append(f"team code {m.code!r} must be 2-3 lowercase letters")
    if not m.subteams:
        errors.append("team.yml declares no subteams")
    sub_codes = m.subteam_codes

    seen: set[str] = set()
    for agent in m.all_agents:
        name = str(agent.get("name", ""))
        file_rel = str(agent.get("file", ""))

        # 1. grammar
        if not NAME_RE.match(name) or len(name) > NAME_MAX:
            errors.append(f"name {name!r} violates grammar <team>-<sub>-<expressive> (<=63)")
            continue
        seg = name.split("-")
        team_seg, home_sub = seg[0], seg[1]

        # 2. segment 1 == team code
        if team_seg != m.code:
            errors.append(f"name {name!r}: first segment {team_seg!r} != team code {m.code!r}")
        # 3. home sub-team declared, and listed in the member's subteams
        if home_sub not in sub_codes:
            errors.append(f"name {name!r}: home sub-team {home_sub!r} not declared in subteams")
        declared = [str(s) for s in (agent.get("subteams") or [])]
        if not declared:
            errors.append(f"{name!r}: no subteams declared for the member")
        for s in declared:
            if s not in sub_codes:
                errors.append(f"{name!r}: sub-team {s!r} not declared in team subteams")
        if home_sub not in declared:
            errors.append(f"{name!r}: home sub-team {home_sub!r} must appear in its subteams list")

        # 4. no duplicate names within the repo
        if name in seen:
            errors.append(f"duplicate name within repo: {name!r}")
        seen.add(name)

        # 5. referenced files exist, and the JSON name matches
        if not file_rel:
            errors.append(f"{name!r}: no 'file' given")
        else:
            jf = m.repo_dir / file_rel
            if not jf.is_file():
                errors.append(f"{name!r}: agent file not found: {file_rel}")
            else:
                spec = _read_json(jf, None)
                if not isinstance(spec, dict):
                    errors.append(f"{name!r}: agent file is not valid JSON: {file_rel}")
                elif str(spec.get("name", "")) != name:
                    errors.append(
                        f"{name!r}: JSON 'name' {spec.get('name')!r} != manifest name {name!r}"
                    )

    # 6. delegates_to must resolve to a name in this repo
    all_names = set(m.member_names)
    for agent in m.all_agents:
        for target in agent.get("delegates_to") or []:
            if str(target) not in all_names:
                errors.append(
                    f"{agent.get('name')!r}: delegates_to {target!r} is not a member/helper of this repo"
                )

    # 7. roles: members only (captain | lead); at most one captain, built from
    #    an allowed base, with an inert overlay; nobody delegates to it.
    for agent in m.helpers:
        if agent.get("role"):
            errors.append(f"{agent.get('name')!r}: helpers take no role")
    captains = []
    for agent in m.members:
        role = agent.get("role")
        if role in (None, ""):
            continue
        if role not in MEMBER_ROLES:
            errors.append(
                f"{agent.get('name')!r}: unknown role {role!r} (allowed: {sorted(MEMBER_ROLES)})"
            )
        elif role == ROLE_CAPTAIN:
            captains.append(agent)
    if len(captains) > 1:
        errors.append(f"more than one captain: {[str(c.get('name')) for c in captains]}")
    captain_names = {str(c.get("name")) for c in captains}
    for cap in captains:
        name = str(cap.get("name"))
        if str(cap.get("base") or "") not in CAPTAIN_BASES:
            errors.append(
                f"{name!r}: captain base {cap.get('base')!r} not allowed "
                f"(allowed: {sorted(CAPTAIN_BASES)})"
            )
        spec = _read_json(m.repo_dir / str(cap.get("file", "")), None)
        if isinstance(spec, dict):
            if spec.get("tools") != []:
                errors.append(
                    f"{name!r}: captain overlay must carry tools: [] "
                    "(its tools come only from the base at install time)"
                )
            for key in CAPTAIN_OVERLAY_FORBIDDEN:
                if key in spec:
                    errors.append(f"{name!r}: captain overlay must not set {key!r}")
    for agent in m.all_agents:
        for target in agent.get("delegates_to") or []:
            if str(target) in captain_names:
                errors.append(
                    f"{agent.get('name')!r}: delegates_to the captain {target!r} (never allowed)"
                )

    return errors


# ---------------------------------------------------------------------------
# Install record (app-owned source of truth)
# ---------------------------------------------------------------------------


def read_record(paths: TeamPaths) -> dict:
    return _read_json(paths.record_file, {"teams": {}})


def _write_record(paths: TeamPaths, record: dict) -> None:
    _write_json(paths.record_file, record)


def _installed_names(record: dict) -> set[str]:
    names: set[str] = set()
    for team in record.get("teams", {}).values():
        names.update(team.get("members", {}).keys())
    return names


def _installed_codes(record: dict) -> set[str]:
    return set(record.get("teams", {}).keys())


# ---------------------------------------------------------------------------
# Collision pre-check
# ---------------------------------------------------------------------------


def _config_agent_keys(paths: TeamPaths) -> set[str]:
    cfg = _read_json(paths.config_path, {})
    agents = cfg.get("agents") if isinstance(cfg, dict) else None
    return set(agents.keys()) if isinstance(agents, dict) else set()


def _is_config_leftover(name: str, *, record_names: set[str], disk_names: set[str]) -> bool:
    """Is a config.json crew entry an orphaned Team Hub leftover for ``name``?

    True when NO installed team owns the name (``record_names``) AND no agent
    spec on disk declares it (``disk_names``). Such a row is what an uninstall
    left behind before this fix: the member's spec file and record entry were
    removed but its ``config.json`` crew row was not, so it has no team and no
    backing spec. Install adopts it (the fresh owner record overwrites the row),
    so it must not count as a collision. A row that an installed team owns, or
    that a spec on disk backs, is a REAL collision and stays one.
    """
    return name not in record_names and name not in disk_names


def _declared_agent_names(paths: TeamPaths) -> set[str]:
    """The JSON ``name`` of every ``~/.kiro/agents/*.json`` (what kiro-cli keys on)."""
    names: set[str] = set()
    if not paths.agents_home.is_dir():
        return names
    for jf in paths.agents_home.glob("*.json"):
        spec = _read_json(jf, None)
        if isinstance(spec, dict) and spec.get("name"):
            names.add(str(spec["name"]))
    return names


def collision_check(
    paths: TeamPaths,
    m: TeamManifest,
    record: dict,
    *,
    batch_names: set[str],
    batch_codes: set[str],
) -> list[str]:
    """Return a list of colliding names/codes (empty == clean).

    Checks the repo's names against (a) the install record, (b) config.json crew
    keys, (c) declared names in ~/.kiro/agents, (d) earlier repos in the batch,
    and the repo's CODE against (e) codes already installed or earlier in batch.
    """
    collisions: list[str] = []
    repo_names = set(m.member_names)

    record_names = _installed_names(record)
    config_names = _config_agent_keys(paths)
    disk_names = _declared_agent_names(paths)

    for name in sorted(repo_names):
        where = []
        if name in record_names:
            where.append("install record")
        if name in config_names and not _is_config_leftover(
            name, record_names=record_names, disk_names=disk_names
        ):
            # A config.json crew entry is a real collision UNLESS it is an
            # orphaned Team Hub leftover for THIS team's own member: an uninstall
            # that removed the agent file + record entry but left the crew row
            # behind (the bug this fix also closes going forward). Such a row has
            # no installed team owning it (record_names) and no agent spec on disk
            # (disk_names); install adopts it by overwriting it with a fresh owner
            # record, so it must not block the install. The name is already known
            # to belong to this team (NAME_RE forces segment 1 == team code).
            where.append("config.json crew")
        if name in disk_names:
            where.append("~/.kiro/agents")
        if name in batch_names:
            where.append("an earlier repo in this batch")
        if where:
            collisions.append(f"name {name!r} collides with: {', '.join(where)}")

    code_where = []
    if m.code in _installed_codes(record):
        code_where.append("an already-installed team")
    if m.code in batch_codes:
        code_where.append("an earlier repo in this batch")
    if code_where:
        collisions.append(f"team code {m.code!r} collides with: {', '.join(code_where)}")

    return collisions


# ---------------------------------------------------------------------------
# Atomic install of one team
# ---------------------------------------------------------------------------


def resolve_kirocrew_bin() -> str:
    """Absolute path of the ``kirocrew`` launcher of the gateway we run inside.

    The Team Hub backend runs in-process in the gateway, so the launcher is the
    one that sits beside the gateway's own interpreter — ``Path(sys.executable)
    .parent / "kirocrew"`` (in a venv, ``.venv/bin/kirocrew``). That is the same
    directory the gateway appends to ``PATH`` for its children. When that file
    is absent (an unusual layout, a frozen build) we fall back to the first
    ``kirocrew`` on ``PATH``; if nothing resolves we return the plain name
    ``kirocrew`` so the installed command is still runnable wherever that name
    is on PATH, rather than writing an empty or obviously-broken command.
    """
    candidate = Path(sys.executable).parent / "kirocrew"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    found = shutil.which("kirocrew")
    if found:
        return str(Path(found).absolute())
    return "kirocrew"


def _substitute(spec_text: str, *, team_root: Path, agent_file: Path,
                agent_name: str, kirocrew_bin: str) -> str:
    return (
        spec_text.replace(PLACEHOLDER_TEAM_ROOT, str(team_root))
        .replace(PLACEHOLDER_AGENT_FILE, str(agent_file))
        .replace(PLACEHOLDER_AGENT_NAME, agent_name)
        .replace(PLACEHOLDER_KIROCREW_BIN, kirocrew_bin)
    )


# ---------------------------------------------------------------------------
# Captain: built at install time from an installed base agent
# ---------------------------------------------------------------------------


def _read_base_spec(paths: TeamPaths, base: str) -> dict:
    """Load the installed ``~/.kiro/agents/<base>.json`` a captain is built from.

    Refuses a base outside :data:`CAPTAIN_BASES`, a missing file, and a file
    whose JSON ``name`` is not the base name (kiro-cli keys on that field)."""
    if base not in CAPTAIN_BASES:
        raise TeamError(f"captain base {base!r} not allowed (allowed: {sorted(CAPTAIN_BASES)})")
    path = paths.agents_home / f"{base}.json"
    spec = _read_json(path, None)
    if not isinstance(spec, dict):
        raise TeamError(
            f"captain base {base!r} is not installed (expected {path}); "
            "update Kiro Crew so its built-in agents are installed, then retry"
        )
    if str(spec.get("name", "")) != base:
        raise TeamError(f"captain base file {path} has JSON name {spec.get('name')!r}, not {base!r}")
    return spec


def _prompt_text(prompt: object, *, relative_to: Path) -> str:
    """A spec ``prompt`` is inline text or a ``file://`` URI; return the text."""
    text = str(prompt or "")
    if text.startswith("file://"):
        p = Path(text[len("file://"):]).expanduser()
        if not p.is_absolute():
            p = relative_to / p
        try:
            return p.read_text(encoding="utf-8")
        except OSError as exc:
            raise TeamError(f"cannot read prompt file {p}: {exc}") from exc
    return text


def build_captain_spec(
    base_spec: dict,
    *,
    name: str,
    description: str,
    addendum: str,
    extra_resources: list[str] | None = None,
    base_dir: Path | None = None,
) -> dict:
    """The installed captain spec: the base agent with the team's identity.

    Kept from the base, UNCHANGED: tools, allowedTools, toolsSettings,
    mcpServers, hooks, permissions, includeMcpJson, model. So the captain has
    exactly the conductor's capabilities (no file-write tool) and its MCP
    mounts, and it follows Kiro Crew upgrades whenever it is rebuilt.

    Replaced: ``name`` and ``description``. The base prompt's opening identity
    names the captain; delegation targets elsewhere keep their template names.
    The team addendum is appended INLINE (a ``file://`` prompt would drop the
    base prompt). ``resources``: base first, then the overlay's.
    """
    spec = json.loads(json.dumps(base_spec))  # deep copy, JSON-safe
    spec["name"] = name
    if description:
        spec["description"] = description
    base_prompt = _prompt_text(base_spec.get("prompt"), relative_to=base_dir or Path.cwd())
    base_name = str(base_spec.get("name") or "")
    if base_name:
        base_prompt = base_prompt.replace(f"You are `{base_name}`.", f"You are `{name}`.", 1)
    if base_prompt.startswith("# Kiro Crew Conductor\n"):
        base_prompt = base_prompt.replace("# Kiro Crew Conductor\n", f"# {name}\n", 1)
    spec["prompt"] = base_prompt.rstrip() + "\n\n---\n\n" + addendum.strip() + "\n"
    resources = [str(r) for r in (base_spec.get("resources") or [])]
    for r in extra_resources or []:
        if str(r) not in resources:
            resources.append(str(r))
    spec["resources"] = resources
    return spec


def _captain_text(paths: TeamPaths, agent: dict, overlay_text: str, *, team_root: Path) -> str:
    """Build the installed captain JSON text from its (substituted) overlay."""
    name = str(agent["name"])
    try:
        overlay = json.loads(overlay_text)
    except ValueError as exc:
        raise TeamError(f"{name!r}: captain overlay is not valid JSON: {exc}") from exc
    base = str(agent.get("base") or "")
    base_spec = _read_base_spec(paths, base)
    addendum = _prompt_text(overlay.get("prompt"), relative_to=team_root)
    spec = build_captain_spec(
        base_spec,
        name=name,
        description=str(overlay.get("description") or ""),
        addendum=addendum,
        extra_resources=[str(r) for r in (overlay.get("resources") or [])],
        base_dir=paths.agents_home,
    )
    return json.dumps(spec, indent=2) + "\n"


def captain_overlay_path(paths: TeamPaths, code: str, name: str) -> Path:
    """Where install keeps a captain's substituted overlay, inside the team
    payload, so Repair can rebuild the captain without the source repo."""
    return paths.team_root(code) / "captains" / f"{name}.overlay.json"


def refresh_captains(paths: TeamPaths, code: str) -> dict:
    """Rebuild every installed captain of team ``code`` from its CURRENT base.

    Called on Repair and on the self-repair pass after a Kiro Crew upgrade, so
    the captain picks up the upgraded conductor (tools, MCP server paths,
    prompt). Writes only when the text changed; a parked captain is rebuilt in
    place in the parked dir. Never raises: errors are returned per name.
    """
    out: dict = {"refreshed": [], "unchanged": [], "errors": {}}
    team = read_record(paths).get("teams", {}).get(code)
    if not team:
        return out
    team_root = paths.team_root(code)
    for name, member in team.get("members", {}).items():
        if member.get("team_role") != ROLE_CAPTAIN:
            continue
        live_path = paths.agent_file(code, name)
        target = live_path if member.get("live") else paths.parked_dir(code) / f"{name}.json"
        try:
            overlay_path = captain_overlay_path(paths, code, name)
            overlay_text = overlay_path.read_text(encoding="utf-8")
            agent = {"name": name, "base": member.get("base", "")}
            text = _captain_text(paths, agent, overlay_text, team_root=team_root)
            old = target.read_text(encoding="utf-8") if target.is_file() else None
            if old == text:
                out["unchanged"].append(name)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            out["refreshed"].append(name)
        except (TeamError, OSError) as exc:
            out["errors"][name] = str(exc)
    return out


def _agent_text_for_install(
    paths: TeamPaths,
    m: TeamManifest,
    agent: dict,
    *,
    code: str,
    team_root: Path,
    kirocrew_bin: str,
) -> tuple[str, str, str | None]:
    """Build one agent's installed JSON text, PURE (writes nothing to disk).

    Returns ``(text, role, overlay_text)`` where ``overlay_text`` is the
    captain's substituted overlay (to be persisted during the guarded write
    phase) or ``None`` for a non-captain. A captain's spec is built from the
    INSTALLED base; a missing/forbidden base raises :class:`TeamError` here, so
    the caller aborts BEFORE any live spec is touched. Helper triggers are
    forced empty. The built text is validated as JSON.
    """
    name = str(agent["name"])
    role = "helper" if agent in m.helpers else "member"
    dest = paths.agent_file(code, name)
    jf = m.repo_dir / str(agent["file"])
    text = _substitute(
        jf.read_text(encoding="utf-8"),
        team_root=team_root,
        agent_file=dest,
        agent_name=name,
        kirocrew_bin=kirocrew_bin,
    )
    team_role = str(agent.get("role") or "") if role == "member" else ""
    overlay_text: str | None = None
    if team_role == ROLE_CAPTAIN:
        overlay_text = text
        text = _captain_text(paths, agent, overlay_text, team_root=team_root)
    if role == "helper":
        text = _force_empty_triggers(text)
    try:
        json.loads(text)
    except ValueError as exc:
        raise TeamError(f"{name!r}: built agent spec is not valid JSON: {exc}") from exc
    return text, role, overlay_text


def _member_record(
    m: TeamManifest,
    agent: dict,
    *,
    role: str,
    team_role: str,
    live: bool,
    private_memory: dict[str, bool],
) -> dict:
    """A fresh member record (used on install and for an ADDED agent on update)."""
    name = str(agent["name"])
    subteams = [str(s) for s in (agent.get("subteams") or [])]
    return {
        "role": role,
        "team_role": team_role,
        "base": str(agent.get("base") or "") if team_role == ROLE_CAPTAIN else "",
        "subteams": subteams,
        "private_memory": bool(private_memory.get(name, False)),
        "live": live,
        "starred": bool(agent.get("starred", False)),
        "star_pending": True,
        "triggers_applied": None,
        "tile": m.tile_for(agent),
        "avatar_applied": None,
    }


def apply_team(
    paths: TeamPaths,
    m: TeamManifest,
    *,
    update: bool,
    selected_subteams: list[str] | None = None,
    private_memory: dict[str, bool] | None = None,
) -> dict:
    """Materialize one team's payload + agent specs + install record.

    This is the SHARED write phase for both install (``update=False``) and
    Repair (``update=True``). The manifest MUST already be validated by the
    caller (``validate_manifest`` returned no errors). A captain whose base is
    missing still raises here and the whole operation rolls back, so a broken
    source never half-writes.

    ``update=False`` (install): refuses when the team is already installed, and
    an existing payload dir NOT in the record is treated as a leftover (moved
    aside, restored on failure).

    ``update=True`` (Repair): the team MUST already be installed. Re-copies the
    payload (replacing it), re-writes every member/helper spec, rebuilds
    captains, MERGES the record (keeping ``installed_at``, each sub-team's
    enabled flag, per-member star / ``*_applied`` fields, ``private_memory``,
    ``crew_team_id``), and REMOVES the specs of agents dropped from the
    manifest. Agents of other teams/packages are never touched: every path is
    derived from THIS team's code.

    Returns ``{ok, code, written, added, removed, captains_built}`` (plus
    ``installed`` for a fresh install, for back-compat).
    """
    private_memory = private_memory or {}
    if not update:
        enabled_subs = set(selected_subteams) if selected_subteams else m.subteam_codes
        return _install_fresh(
            paths, m, enabled_subs=enabled_subs, private_memory=private_memory
        )
    record = read_record(paths)
    existing = record.get("teams", {}).get(m.code)
    if not existing:
        raise TeamError(f"team {m.code!r} is not installed")
    enabled_subs = {
        s for s, v in (existing.get("subteams") or {}).items() if v.get("enabled", True)
    } or m.subteam_codes
    return _apply_update(
        paths, m, existing, enabled_subs=enabled_subs, private_memory=private_memory
    )


def _copy_payload(m: TeamManifest, team_root: Path) -> None:
    """(Re)copy skills/rules/hooks/prompts + team.yml into ``team_root``.

    Each of the four payload subdirs is removed first so a dropped file does not
    linger on an update. ``captains/`` (the overlay store) and ``parked/`` are
    never touched here.
    """
    for sub in ("skills", "rules", "hooks", "prompts"):
        dst = team_root / sub
        if dst.exists():
            shutil.rmtree(dst, ignore_errors=True)
        src = m.repo_dir / sub
        if src.is_dir():
            shutil.copytree(src, dst)
    shutil.copy2(m.repo_dir / "team.yml", team_root / "team.yml")
    # One-line mode marker read by later workflow components (loose|strict).
    _write_text_atomic(team_root / WORKFLOW_ENFORCEMENT_FILE, m.workflow_enforcement + "\n")


def _build_and_write_agents(
    paths: TeamPaths,
    m: TeamManifest,
    *,
    enabled_subs: set[str],
    kirocrew_bin: str,
    written: list[Path],
) -> tuple[list[tuple[dict, str, str, bool]], list[str]]:
    """Build+write every agent spec of ``m`` (payload must already be copied).

    Appends every file it writes to the caller-owned ``written`` list AS IT GOES
    (so a mid-loop failure still rolls back the specs already written), and
    returns ``(staged, captains_built)`` where ``staged`` is a list of
    ``(agent, role, team_role, live)``. The captain overlay is persisted into
    the payload so Repair / refresh_captains can rebuild it. Raises on the first
    bad spec.
    """
    code = m.code
    team_root = paths.team_root(code)
    parked = paths.parked_dir(code)
    parked.mkdir(parents=True, exist_ok=True)
    paths.agents_home.mkdir(parents=True, exist_ok=True)

    staged: list[tuple[dict, str, str, bool]] = []
    captains_built: list[str] = []
    for agent in m.all_agents:
        name = str(agent["name"])
        text, role, overlay_text = _agent_text_for_install(
            paths, m, agent, code=code, team_root=team_root, kirocrew_bin=kirocrew_bin
        )
        team_role = str(agent.get("role") or "") if role == "member" else ""
        subteams = [str(s) for s in (agent.get("subteams") or [])]
        live = bool(enabled_subs.intersection(subteams))

        if overlay_text is not None:
            ov_path = captain_overlay_path(paths, code, name)
            _write_text_atomic(ov_path, overlay_text)
            written.append(ov_path)
            captains_built.append(name)

        live_path = paths.agent_file(code, name)
        parked_path = parked / f"{name}.json"
        target = live_path if live else parked_path
        other = parked_path if live else live_path
        _write_text_atomic(target, text)
        written.append(target)
        # A member must never exist in both the live and parked location.
        other.unlink(missing_ok=True)
        staged.append((agent, role, team_role, live))
    return staged, captains_built


def _install_fresh(
    paths: TeamPaths,
    m: TeamManifest,
    *,
    enabled_subs: set[str],
    private_memory: dict[str, bool],
) -> dict:
    """Fresh install (``update=False``). Rolls back every file on any failure."""
    code = m.code
    team_root = paths.team_root(code)
    written: list[Path] = []
    created_dirs: list[Path] = []
    leftover_backup: Path | None = None

    def track_dir(d: Path) -> None:
        if not d.exists():
            created_dirs.append(d)

    try:
        if team_root.exists():
            if code in read_record(paths).get("teams", {}):
                raise TeamError(f"team payload dir already exists: {team_root}")
            leftover_backup = team_root.with_name(team_root.name + ".leftover.bak")
            if leftover_backup.exists():
                shutil.rmtree(leftover_backup, ignore_errors=True)
            team_root.rename(leftover_backup)
        track_dir(team_root)
        team_root.mkdir(parents=True, exist_ok=False)

        _copy_payload(m, team_root)
        kirocrew_bin = resolve_kirocrew_bin()
        staged, captains_built = _build_and_write_agents(
            paths, m, enabled_subs=enabled_subs, kirocrew_bin=kirocrew_bin, written=written
        )

        members_rec: dict[str, dict] = {}
        for agent, role, team_role, live in staged:
            members_rec[str(agent["name"])] = _member_record(
                m, agent, role=role, team_role=team_role, live=live,
                private_memory=private_memory,
            )

        record = read_record(paths)
        record.setdefault("teams", {})[code] = {
            "name": m.name,
            "version": m.version,
            "description": m.description,
            "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "enabled": True,
            "tile": m.team_tile,
            "source": m.source_location or str(m.repo_dir),
            "subteams": {s: {"enabled": s in enabled_subs} for s in sorted(m.subteam_codes)},
            "members": members_rec,
        }
        _write_record(paths, record)

    except Exception as exc:
        for p in written:
            p.unlink(missing_ok=True)
        for d in sorted(created_dirs, key=lambda x: len(str(x)), reverse=True):
            shutil.rmtree(d, ignore_errors=True)
        if leftover_backup is not None and leftover_backup.exists():
            shutil.rmtree(team_root, ignore_errors=True)
            leftover_backup.rename(team_root)
        if isinstance(exc, TeamError):
            raise
        raise TeamError(f"install of team {code!r} failed and was rolled back: {exc}") from exc

    if leftover_backup is not None:
        shutil.rmtree(leftover_backup, ignore_errors=True)

    return {
        "ok": True,
        "code": code,
        "installed": sorted(members_rec.keys()),
        "written": sorted(members_rec.keys()),
        "added": [],
        "removed": [],
        "captains_built": sorted(captains_built),
    }


def _apply_update(
    paths: TeamPaths,
    m: TeamManifest,
    existing: dict,
    *,
    enabled_subs: set[str],
    private_memory: dict[str, bool],
) -> dict:
    """In-place update (Repair, ``update=True``) of an already-installed team.

    Backs up the whole ``team_root`` and the record entry, writes everything,
    and on ANY failure restores both — so a broken source leaves the installed
    team exactly as it was. Removes the specs of agents dropped from the
    manifest; touches only this team's own paths.
    """
    code = m.code
    team_root = paths.team_root(code)
    old_members: dict = dict(existing.get("members") or {})
    old_names = set(old_members.keys())
    new_names = {str(a["name"]) for a in m.all_agents}
    removed_names = sorted(old_names - new_names)
    added_names = sorted(new_names - old_names)

    backup = team_root.with_name(team_root.name + ".update.bak")
    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)
    had_team_root = team_root.exists()
    if had_team_root:
        shutil.copytree(team_root, backup, symlinks=True)
    record_before = read_record(paths)

    # Snapshot the existing member spec FILES (live + parked), which live under
    # agents_home / parked_dir — OUTSIDE team_root, so the team_root backup does
    # not cover them. On rollback we restore each to its exact prior content (or
    # remove it if it did not exist), so a failed update never destroys a live
    # spec. Keyed by absolute path -> original text or None (absent).
    parked = paths.parked_dir(code)
    spec_snapshot: dict[Path, str | None] = {}
    for name in old_names:
        for p in (paths.agent_file(code, name), parked / f"{name}.json"):
            try:
                spec_snapshot[p] = p.read_text(encoding="utf-8") if p.is_file() else None
            except OSError:
                spec_snapshot[p] = None

    written: list[Path] = []
    try:
        team_root.mkdir(parents=True, exist_ok=True)
        _copy_payload(m, team_root)
        kirocrew_bin = resolve_kirocrew_bin()
        staged, captains_built = _build_and_write_agents(
            paths, m, enabled_subs=enabled_subs, kirocrew_bin=kirocrew_bin, written=written
        )

        members_rec: dict[str, dict] = {}
        for agent, role, team_role, live in staged:
            name = str(agent["name"])
            if name in old_members:
                rec = dict(old_members[name])
                rec["role"] = role
                rec["team_role"] = team_role
                rec["base"] = str(agent.get("base") or "") if team_role == ROLE_CAPTAIN else ""
                rec["subteams"] = [str(s) for s in (agent.get("subteams") or [])]
                rec["tile"] = m.tile_for(agent)
                rec["live"] = live
                rec.setdefault("private_memory", bool(private_memory.get(name, False)))
                rec.setdefault("starred", bool(agent.get("starred", False)))
                rec.setdefault("star_pending", True)
                rec.setdefault("triggers_applied", None)
                rec.setdefault("avatar_applied", None)
                members_rec[name] = rec
            else:
                members_rec[name] = _member_record(
                    m, agent, role=role, team_role=team_role, live=live,
                    private_memory=private_memory,
                )

        # Remove dropped agents' specs (live + parked + captain overlay).
        for name in removed_names:
            paths.agent_file(code, name).unlink(missing_ok=True)
            (parked / f"{name}.json").unlink(missing_ok=True)
            captain_overlay_path(paths, code, name).unlink(missing_ok=True)
            logger.info("team-hub: Repair removed dropped agent %r of team %r", name, code)

        record = read_record(paths)
        team_entry = dict(record.get("teams", {}).get(code) or existing)
        team_entry["name"] = m.name
        team_entry["version"] = m.version
        team_entry["description"] = m.description
        team_entry["tile"] = m.team_tile
        team_entry["source"] = m.source_location or str(m.repo_dir)
        team_entry["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        team_entry.setdefault(
            "installed_at",
            existing.get("installed_at")
            or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        )
        team_entry.setdefault("enabled", existing.get("enabled", True))
        old_subs = existing.get("subteams") or {}
        team_entry["subteams"] = {
            s: {"enabled": old_subs.get(s, {}).get("enabled", True)}
            for s in sorted(m.subteam_codes)
        }
        if existing.get("crew_team_id"):
            team_entry["crew_team_id"] = existing["crew_team_id"]
        team_entry["members"] = members_rec
        record.setdefault("teams", {})[code] = team_entry
        _write_record(paths, record)

    except Exception as exc:
        # Remove everything this attempt wrote, then restore the payload dir,
        # the member spec files (live + parked, which sit outside team_root),
        # and the record exactly as they were.
        for p in written:
            p.unlink(missing_ok=True)
        if had_team_root:
            shutil.rmtree(team_root, ignore_errors=True)
            if backup.exists():
                backup.rename(team_root)
        for p, original in spec_snapshot.items():
            if original is None:
                p.unlink(missing_ok=True)
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(original, encoding="utf-8")
        _write_record(paths, record_before)
        if isinstance(exc, TeamError):
            raise
        raise TeamError(f"repair of team {code!r} failed and was rolled back: {exc}") from exc

    shutil.rmtree(backup, ignore_errors=True)
    logger.info(
        "team-hub: Repair updated team %r (written=%d added=%d removed=%d captains=%d)",
        code, len(members_rec), len(added_names), len(removed_names), len(captains_built),
    )
    return {
        "ok": True,
        "code": code,
        "written": sorted(members_rec.keys()),
        "added": added_names,
        "removed": removed_names,
        "captains_built": sorted(captains_built),
    }


def install_team(
    paths: TeamPaths,
    m: TeamManifest,
    *,
    selected_subteams: list[str] | None = None,
    private_memory: dict[str, bool] | None = None,
) -> dict:
    """Materialize one team atomically (fresh install). Rolls back on failure.

    Thin wrapper over :func:`apply_team` with ``update=False`` — keeps the
    existing refusal for an already-installed team. ``selected_subteams``
    restricts which sub-teams start enabled (default: all); a member is LIVE iff
    at least one of its sub-teams is enabled, else parked.
    """
    return apply_team(
        paths, m, update=False,
        selected_subteams=selected_subteams, private_memory=private_memory,
    )


# ---------------------------------------------------------------------------
# Repair: re-stage from the recorded source, then update in place
# ---------------------------------------------------------------------------


def restage_source_for_code(
    paths: TeamPaths,
    code: str,
    *,
    runner: Callable | None = None,
) -> TeamManifest:
    """Fetch the installed team ``code`` into staging and return its manifest.

    Resolves the source the SAME way install first staged it:
      1. the original ``source`` the install record stored for this team;
      2. failing that, each configured source in ``team_sources.json`` is staged
         and the one whose manifest ``code`` matches is used (so a team installed
         before ``source`` was recorded still re-stages). Legacy sources inside
         the staging cache are skipped: copying them only repeats stale content.

    The returned manifest is VALIDATED here; an invalid or missing source raises
    :class:`TeamError` so Repair writes nothing. Nothing is written to the live
    tree by this call — only the per-source staging dir is refreshed.

    BACKFILL: when the record carried no ``source`` (a team installed before the
    source was recorded) and a configured source resolves to this team's code,
    the record is updated with that source's location, so the next Repair goes
    straight to it instead of re-scanning every configured source. The backfill
    writes ONLY the ``source`` key on this team's record and nothing else.
    """
    record = read_record(paths)
    team = record.get("teams", {}).get(code)
    if not team:
        raise TeamError(f"team {code!r} is not installed")

    tried: list[str] = []
    candidates: list[dict] = []
    recorded = team.get("source")
    if recorded and not _is_staging_source(paths, str(recorded)):
        # Staging is disposable; only original locations are repair sources.
        kind = "git" if _looks_like_git_url(str(recorded)) else "path"
        candidates.append({"location": str(recorded), "kind": kind})
    # Always keep the configured sources as a fallback / for a stale record.
    candidates.extend(list_sources(paths))

    last_err: str | None = None
    for src in candidates:
        loc = str(src.get("location") or "")
        if not loc or loc in tried or _is_staging_source(paths, loc):
            continue
        tried.append(loc)
        try:
            staged = fetch_to_staging(paths, src, runner=runner)
            m = load_manifest(staged)
        except TeamError as exc:
            last_err = str(exc)
            continue
        if m.code != code:
            continue
        verrs = validate_manifest(m)
        if verrs:
            raise TeamError(
                f"re-staged source for team {code!r} is invalid; refusing to repair: "
                + "; ".join(verrs)
            )
        m.source_location = loc
        if not recorded:
            # The record lacked a source and this configured source matched the
            # team code: backfill it so the next Repair resolves it directly.
            _backfill_record_source(paths, code, loc)
        return m

    hint = f" (last error: {last_err})" if last_err else ""
    raise TeamError(
        f"could not re-stage a source whose team code is {code!r}; add the team's "
        f"source under Sources and retry{hint}"
    )


def _is_staging_source(paths: TeamPaths, location: str) -> bool:
    if _looks_like_git_url(location):
        return False
    return Path(location).expanduser().resolve().is_relative_to(paths.staging_dir.resolve())


def _original_source_for_staging(paths: TeamPaths, repo_dir: Path) -> str | None:
    """Recover provenance for the normal validate -> staged install path."""
    for source in list_sources(paths):
        location = str(source.get("location") or "")
        if not location or _is_staging_source(paths, location):
            continue
        readable = re.sub(r"[^A-Za-z0-9_.-]+", "_", location).strip("_")[:90] or "src"
        digest = hashlib.sha256(location.encode("utf-8")).hexdigest()[:20]
        stem = f"{readable}-{digest}"
        legacy_stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", location).strip("_")[:120] or "src"
        if any((paths.staging_dir / name).resolve() == repo_dir.resolve() for name in (stem, legacy_stem)):
            return location
    return None


def _backfill_record_source(paths: TeamPaths, code: str, location: str) -> None:
    """Write ``source=location`` onto team ``code``'s record (and nothing else).

    Used when Repair resolved a team installed before the source was recorded via
    a configured source whose manifest code matched. Re-reads the record so the
    write is a minimal merge and never clobbers concurrent edits to other fields.
    """
    rec = read_record(paths)
    team = rec.get("teams", {}).get(code)
    if not team or team.get("source"):
        return
    team["source"] = str(location)
    _write_record(paths, rec)


def repair_team(paths: TeamPaths, code: str, *, runner: Callable | None = None) -> dict:
    """Re-stage team ``code`` from its recorded source and update it in place.

    This is the backend half of the Repair button's filesystem work: it fetches
    the source, validates the manifest, and runs ``apply_team(update=True)`` so
    updated/added agents are delivered and dropped agents removed. Returns the
    ``apply_team`` summary (``written`` / ``added`` / ``removed`` /
    ``captains_built``). Crewmate registration is done by the caller afterwards.
    """
    m = restage_source_for_code(paths, code, runner=runner)
    return apply_team(paths, m, update=True)


def _force_empty_triggers(spec_text: str) -> str:
    try:
        spec = json.loads(spec_text)
    except ValueError:
        return spec_text
    if isinstance(spec, dict) and spec.get("triggers"):
        spec["triggers"] = ""
        return json.dumps(spec, indent=2) + "\n"
    return spec_text


# ---------------------------------------------------------------------------
# Ordered batch install with per-repo collision refusal
# ---------------------------------------------------------------------------


def install_batch(
    paths: TeamPaths,
    staged_repos: list[Path],
    *,
    selections: dict[str, dict] | None = None,
    runner: Callable | None = None,
) -> dict:
    """Install an ORDERED list of staged team repos.

    For each repo in order: validate, collision-check against everything already
    present AND earlier repos in this batch; a collision refuses THAT repo
    entirely (nothing written) while later clean repos still proceed.

    ``selections`` maps team code -> {"subteams": [...], "private_memory": {name: bool}}.
    """
    selections = selections or {}
    results: list[dict] = []
    batch_names: set[str] = set()
    batch_codes: set[str] = set()

    for repo_dir in staged_repos:
        entry: dict = {"repo": str(repo_dir)}
        try:
            m = load_manifest(repo_dir)
            m.source_location = _original_source_for_staging(paths, repo_dir)
        except TeamError as exc:
            entry.update(ok=False, stage="manifest", error=str(exc))
            results.append(entry)
            continue

        entry["code"] = m.code
        verrs = validate_manifest(m)
        if verrs:
            entry.update(ok=False, stage="validate", errors=verrs)
            results.append(entry)
            continue

        record = read_record(paths)
        collisions = collision_check(
            paths, m, record, batch_names=batch_names, batch_codes=batch_codes
        )
        if collisions:
            entry.update(ok=False, stage="collision", collisions=collisions)
            results.append(entry)
            continue

        sel = selections.get(m.code, {})
        try:
            out = install_team(
                paths,
                m,
                selected_subteams=sel.get("subteams"),
                private_memory=sel.get("private_memory"),
            )
        except TeamError as exc:
            entry.update(ok=False, stage="install", error=str(exc))
            results.append(entry)
            continue

        # reserve this repo's names/code for later repos in the batch
        batch_names.update(m.member_names)
        batch_codes.add(m.code)
        entry.update(ok=True, stage="installed", installed=out["installed"])
        results.append(entry)

    trigger_sync(paths, runner=runner)
    return {"results": results}


# ---------------------------------------------------------------------------
# Lifecycle: enable / disable per team and per sub-team; uninstall
# ---------------------------------------------------------------------------


def _member_should_be_live(team: dict, member: dict) -> bool:
    if not team.get("enabled", True):
        return False
    enabled_subs = {s for s, v in team.get("subteams", {}).items() if v.get("enabled", True)}
    return bool(enabled_subs.intersection(member.get("subteams", [])))


def _apply_liveness(paths: TeamPaths, code: str, record: dict) -> None:
    """Park / restore each member of a team to match its computed liveness."""
    team = record["teams"][code]
    parked = paths.parked_dir(code)
    parked.mkdir(parents=True, exist_ok=True)
    paths.agents_home.mkdir(parents=True, exist_ok=True)
    # Current crew records, read BEFORE the sync prunes the parked ones, so a
    # user's star survives a disable -> enable round trip.
    cfg_agents = _read_config(paths).get("agents") or {}

    for name, member in team.get("members", {}).items():
        want_live = _member_should_be_live(team, member)
        live_path = paths.agent_file(code, name)
        parked_path = parked / f"{name}.json"
        if want_live and not live_path.exists() and parked_path.exists():
            shutil.move(str(parked_path), str(live_path))
            # The sync will re-create this record un-starred: restore later.
            member["star_pending"] = True
        elif not want_live and live_path.exists():
            rec = cfg_agents.get(name)
            if isinstance(rec, dict):
                member["starred"] = bool(rec.get("starred", False))
            shutil.move(str(live_path), str(parked_path))
        member["live"] = want_live and live_path.exists()


def set_subteam_enabled(paths: TeamPaths, code: str, subteam: str, enabled: bool) -> dict:
    record = read_record(paths)
    team = record.get("teams", {}).get(code)
    if not team:
        raise TeamError(f"team {code!r} is not installed")
    if subteam not in team.get("subteams", {}):
        raise TeamError(f"team {code!r} has no sub-team {subteam!r}")
    team["subteams"][subteam]["enabled"] = enabled
    _apply_liveness(paths, code, record)
    _write_record(paths, record)
    trigger_sync(paths)
    return {"ok": True, "code": code, "subteam": subteam, "enabled": enabled}


def set_team_enabled(paths: TeamPaths, code: str, enabled: bool) -> dict:
    record = read_record(paths)
    team = record.get("teams", {}).get(code)
    if not team:
        raise TeamError(f"team {code!r} is not installed")
    team["enabled"] = enabled
    _apply_liveness(paths, code, record)
    _write_record(paths, record)
    trigger_sync(paths)
    return {"ok": True, "code": code, "enabled": enabled}


def uninstall_team(paths: TeamPaths, code: str, *, purge_payload: bool = True) -> dict:
    """Delete a team's live + parked specs and its record entry; sync.

    ``purge_payload`` defaults to True, so the payload dir ``~/.kiro/teams/<code>``
    (skills, rules, hook engine) is removed too — the common case, and it stops
    folders piling up. Pass ``purge_payload=False`` to KEEP the team files (a
    leftover folder is then replaced on the next install — see ``install_team``).
    Archived private-memory stores are left alone (team-lifecycle.md §3).
    """
    record = read_record(paths)
    team = record.get("teams", {}).get(code)
    if not team:
        raise TeamError(f"team {code!r} is not installed")

    had_private = [n for n, mm in team.get("members", {}).items() if mm.get("private_memory")]
    parked = paths.parked_dir(code)
    for name in team.get("members", {}):
        paths.agent_file(code, name).unlink(missing_ok=True)
        (parked / f"{name}.json").unlink(missing_ok=True)

    del record["teams"][code]
    _write_record(paths, record)
    trigger_sync(paths)

    if purge_payload:
        shutil.rmtree(paths.team_root(code), ignore_errors=True)

    return {
        "ok": True,
        "code": code,
        "purged_payload": purge_payload,
        "private_memory_archived": had_private,
    }


# ---------------------------------------------------------------------------
# Avatar apply (red tile for every crew in the team)
# ---------------------------------------------------------------------------

import threading

# Serialises our own config read-modify-write when the caller passes no lock
# (unit tests). In the gateway the caller passes the real config lock so our
# write and the agent sync's write never interleave.
_CONFIG_IO_LOCK = threading.Lock()


def _read_config(paths: TeamPaths) -> dict:
    cfg = _read_json(paths.config_path, {})
    return cfg if isinstance(cfg, dict) else {}


def _write_config_delta(paths: TeamPaths, mutate: Callable[[dict], bool]) -> bool:
    """Read config.json, hand it to ``mutate`` (which edits in place and returns
    True iff it changed anything), and write it back ONLY on a real change.

    The write is atomic (temp file + replace), mirroring how the config section
    writer persists. Returns whether a write happened. The caller holds the
    config lock so this does not race the agent sync.
    """
    cfg = _read_config(paths)
    changed = mutate(cfg)
    if changed:
        _write_json(paths.config_path, cfg)
    return changed


def _avatars_equal(a: object, b: object) -> bool:
    """Compare two stored avatar values structurally (dict/None)."""
    return a == b


def apply_team_avatars(
    paths: TeamPaths,
    code: str,
    *,
    lock=None,
) -> dict:
    """Pin each LIVE team crew's avatar tile on its config.json crew record.

    Runs AFTER the agent sync, which creates the ``source=package`` crew records
    with NO avatar. For every member of team ``code`` that is currently LIVE and
    has a resolved tile:

      - compute the ghost avatar = the crew's NAME-DERIVED traits with only the
        tile replaced (so the face is unchanged),
      - write it to ``config.agents[name].avatar`` ONLY when that record's
        current avatar is empty/absent OR equals what the app applied last time
        (``members[name].avatar_applied`` in the install record). A user who
        changed the avatar by hand is never overwritten.

    Records not in this team's install record are never touched. ``lock`` is a
    context manager (the gateway config lock); omitted, a module lock serialises
    our own writes for tests.

    Returns a small summary: which crews were applied, skipped (user-owned), or
    missing (no record yet — sync has not run / did not create it).
    """
    record = read_record(paths)
    team = record.get("teams", {}).get(code)
    if not team:
        raise TeamError(f"team {code!r} is not installed")

    applied: list[str] = []
    skipped_user: list[str] = []
    missing: list[str] = []
    # New avatar_applied values to persist into the install record after write.
    new_applied: dict[str, dict] = {}

    members = team.get("members", {})

    def mutate(cfg: dict) -> bool:
        agents = cfg.get("agents")
        if not isinstance(agents, dict):
            # Nothing to pin onto yet (sync has not created any record).
            for name in members:
                missing.append(name)
            return False
        changed = False
        for name, member in members.items():
            if not member.get("live"):
                continue
            tile = member.get("tile")
            if not tile:
                continue  # team declared no tile -> leave the seeded face
            rec = agents.get(name)
            if not isinstance(rec, dict):
                missing.append(name)
                continue
            current = rec.get("avatar")
            last_applied = member.get("avatar_applied")
            # Apply only when the record is unpinned or still carries exactly
            # what we applied last time. Anything else is a user choice.
            if current and not _avatars_equal(current, last_applied):
                skipped_user.append(name)
                continue
            try:
                desired = ghost_avatar.ghost_avatar_with_tile(name, tile)
            except ValueError:
                continue  # non-hex tile already filtered, but be safe
            if _avatars_equal(current, desired):
                # already correct; still refresh avatar_applied so the guard
                # recognises it on the next run.
                new_applied[name] = desired
                applied.append(name)
                continue
            rec["avatar"] = desired
            new_applied[name] = desired
            applied.append(name)
            changed = True
        return changed

    cm = lock if lock is not None else _CONFIG_IO_LOCK
    with cm:
        _write_config_delta(paths, mutate)

    # Persist the last-applied avatars into the install record.
    if new_applied:
        rec2 = read_record(paths)
        team2 = rec2.get("teams", {}).get(code)
        if team2:
            for name, av in new_applied.items():
                if name in team2.get("members", {}):
                    team2["members"][name]["avatar_applied"] = av
            _write_record(paths, rec2)

    return {
        "ok": True,
        "code": code,
        "applied": sorted(applied),
        "skipped_user_customized": sorted(skipped_user),
        "missing_record": sorted(missing),
    }


# ---------------------------------------------------------------------------
# Crew record fields the agent sync does not carry: triggers and star
# ---------------------------------------------------------------------------


def _manifest_crew_fields(paths: TeamPaths, code: str) -> dict[str, dict]:
    """Per-agent ``triggers`` / ``starred`` defaults from the INSTALLED team.yml.

    Read from the payload copy (``~/.kiro/teams/<code>/team.yml``) so a team
    installed before this field was tracked is still fixed on the next apply.
    Helpers always get empty triggers: they must never be routable.
    """
    try:
        m = load_manifest(paths.team_root(code))
    except TeamError:
        return {}
    out: dict[str, dict] = {}
    for a in m.members:
        out[str(a["name"])] = {
            "triggers": " ".join(str(a.get("triggers") or "").split()),
            "starred": bool(a.get("starred", False)),
        }
    for a in m.helpers:
        out[str(a["name"])] = {"triggers": "", "starred": bool(a.get("starred", False))}
    return out


def apply_team_crew_fields(paths: TeamPaths, code: str, *, lock=None) -> dict:
    """Write team.yml ``triggers`` and restore stars on the LIVE crew records.

    Runs AFTER the agent sync. The sync creates ``source=package`` records with
    only ``kiro_agent``/``description``/``source``, so without this step:

      - every member has EMPTY triggers and ``route_crew``/``select_crew`` never
        pick it (team.yml's triggers were simply lost), and
      - a star is lost on every disable -> enable round trip (the sync prunes
        the record when the spec is parked and re-creates it un-starred).

    Triggers: written when the record's triggers are empty or still equal what
    the app wrote last time (``triggers_applied``); a hand edit is kept.

    Star: only for members flagged ``star_pending`` (fresh install, or just
    restored from parked). The remembered value (team.yml default on install,
    the user's own star on restore) is set; a star is never REMOVED here.
    """
    record = read_record(paths)
    team = record.get("teams", {}).get(code)
    if not team:
        raise TeamError(f"team {code!r} is not installed")
    fields = _manifest_crew_fields(paths, code)
    members = team.get("members", {})

    triggers_set: list[str] = []
    triggers_kept_user: list[str] = []
    starred: list[str] = []
    missing: list[str] = []
    rec_updates: dict[str, dict] = {}

    def mutate(cfg: dict) -> bool:
        agents = cfg.get("agents")
        if not isinstance(agents, dict):
            missing.extend(n for n, mm in members.items() if mm.get("live"))
            return False
        changed = False
        for name, member in members.items():
            if not member.get("live"):
                continue
            rec = agents.get(name)
            if not isinstance(rec, dict):
                missing.append(name)  # sync has not created it yet: stay pending
                continue
            upd: dict = {}

            # -- triggers --
            desired = "" if member.get("role") == "helper" else fields.get(name, {}).get("triggers", "")
            current = str(rec.get("triggers") or "")
            last = member.get("triggers_applied")
            if current and current != desired and current != (last or ""):
                triggers_kept_user.append(name)
            else:
                if current != desired:
                    rec["triggers"] = desired
                    changed = True
                    if desired:
                        triggers_set.append(name)
                upd["triggers_applied"] = desired

            # -- star --
            if member.get("star_pending"):
                if member.get("starred") and not rec.get("starred"):
                    rec["starred"] = True
                    changed = True
                if rec.get("starred"):
                    starred.append(name)
                upd["star_pending"] = False

            if upd:
                rec_updates[name] = upd
        return changed

    cm = lock if lock is not None else _CONFIG_IO_LOCK
    with cm:
        _write_config_delta(paths, mutate)

    if rec_updates:
        rec2 = read_record(paths)
        team2 = rec2.get("teams", {}).get(code)
        if team2:
            for name, upd in rec_updates.items():
                if name in team2.get("members", {}):
                    team2["members"][name].update(upd)
            _write_record(paths, rec2)

    return {
        "ok": True,
        "code": code,
        "triggers_set": sorted(triggers_set),
        "triggers_kept_user_edit": sorted(triggers_kept_user),
        "starred": sorted(starred),
        "missing_record": sorted(missing),
    }


def set_member_star(paths: TeamPaths, code: str, name: str, starred: bool, *, lock=None) -> dict:
    """Star / un-star one team crew from the Team Hub page.

    A live member is written to its crew record (the same ``starred`` field the
    Crew Members page toggles). A parked member has no record, so only the
    remembered value changes; it is applied when the member is enabled again.
    """
    record = read_record(paths)
    team = record.get("teams", {}).get(code)
    if not team or name not in team.get("members", {}):
        raise TeamError(f"{name!r} is not a member of installed team {code!r}")
    member = team["members"][name]
    wrote = False
    if member.get("live"):
        def mutate(cfg: dict) -> bool:
            rec = (cfg.get("agents") or {}).get(name)
            if not isinstance(rec, dict):
                raise TeamError(f"no crew record for {name!r} yet; open the Crew Members page to sync")
            if bool(rec.get("starred")) == starred:
                return False
            rec["starred"] = starred
            return True

        cm = lock if lock is not None else _CONFIG_IO_LOCK
        with cm:
            wrote = _write_config_delta(paths, mutate)
    member["starred"] = starred
    member["star_pending"] = False if member.get("live") else member.get("star_pending", False)
    _write_record(paths, record)
    return {"ok": True, "code": code, "name": name, "starred": starred, "written": wrote}


def record_with_live_stars(paths: TeamPaths) -> dict:
    """The install record with each member's CURRENT star for the UI.

    Live members read ``starred`` from their crew record (the truth, which the
    Crew Members page may have changed); parked members show the remembered
    value that will be restored on enable.
    """
    record = read_record(paths)
    agents = _read_config(paths).get("agents") or {}
    for team in record.get("teams", {}).values():
        for name, mm in team.get("members", {}).items():
            rec = agents.get(name)
            if mm.get("live") and isinstance(rec, dict):
                mm["starred"] = bool(rec.get("starred", False))
            else:
                mm["starred"] = bool(mm.get("starred", False))
    return record


# ---------------------------------------------------------------------------
# Agent sync (in-process best-effort)
# ---------------------------------------------------------------------------


def trigger_sync(paths: TeamPaths, *, runner: Callable | None = None) -> dict:
    """Ask Kiro Crew to re-sync crew records after a filesystem change.

    The gateway's agent sync (``POST /api/agents/sync`` /
    ``dashboard.handlers.agents._do_agents_sync``) is the ONLY writer of crew
    records in ``config.json`` and has no server-side trigger, so after we add or
    remove agent specs on disk the records only change once a sync fires.

    From an in-process app backend the robust path is to POST the owner sync
    route with the gateway's own credential (the backend runs un-sandboxed with
    gateway privilege). That call is wired in :mod:`routes` where the app
    ``ctx`` is available. Here we only surface a clear hint so the UI can tell
    the user to open the Crews page if an automatic sync is not available in a
    given deployment.
    """
    return {
        "synced": False,
        "hint": "Open the Crew Members page to refresh the roster "
        "(the agent sync runs when that page mounts).",
    }


# ---------------------------------------------------------------------------
# Crewmate registration inputs: member specs + stored crew-team id
#
# These feed backend.crewmates, which registers each MEMBER as an owner
# crewmate (so the row survives the 0.9.0 prune migration) and groups the
# members in a Kiro Crew crew team. Helpers are deliberately excluded: a
# member calls a helper as a kiro-cli subagent, resolved from its on-disk
# agent file, so a helper needs no crew record and must not appear on the
# roster.
# ---------------------------------------------------------------------------


def _installed_agent_description(paths: TeamPaths, code: str, name: str) -> str:
    """``description`` from the member's INSTALLED agent spec (live or parked).

    The spec is the single source the Crew Members page would show; team.yml has
    no per-member description. Returns ``""`` when neither file is readable.
    """
    for p in (paths.agent_file(code, name), paths.parked_dir(code) / f"{name}.json"):
        spec = _read_json(p, None)
        if isinstance(spec, dict):
            desc = spec.get("description")
            if isinstance(desc, str):
                return desc
    return ""


def member_specs_for_team(paths: TeamPaths, code: str):
    """Return ``crewmates.MemberSpec`` for each MEMBER (role==member) of ``code``.

    ``live`` reflects the install record (a parked member is not registered).
    Triggers come from the installed team.yml (members only; helpers excluded);
    description from the installed agent spec. Returns ``[]`` for an unknown
    team. Imported lazily so team_service has no hard dependency on crewmates.
    """
    from . import crewmates

    record = read_record(paths)
    team = record.get("teams", {}).get(code)
    if not team:
        return []
    trig = _manifest_member_triggers(paths, code)
    yml_fields = _manifest_crew_fields(paths, code)
    specs = []
    for name, member in team.get("members", {}).items():
        if member.get("role") != "member":
            continue
        # The red-tile ghost avatar (team tile with the name-derived face),
        # pinned at CREATE time so the owner record is written whole and
        # config.json is never hand-edited afterwards.
        tile = member.get("tile")
        avatar = None
        if tile:
            try:
                avatar = ghost_avatar.ghost_avatar_with_tile(name, tile)
            except ValueError:
                avatar = None
        # Resolve the star to set at create time. The install record's
        # ``starred`` already holds the SAVED value (install_team seeds it from
        # the team.yml ``starred`` default, and set_member_star / _apply_liveness
        # update it to the user's own choice); fall back to the team.yml default
        # only when the record carries no value. On an already-registered row,
        # apply_team_crew_fields restores the saved star instead of this.
        if "starred" in member:
            starred = bool(member.get("starred"))
        else:
            starred = bool(yml_fields.get(name, {}).get("starred", False))
        specs.append(
            crewmates.MemberSpec(
                name=name,
                description=_installed_agent_description(paths, code, name),
                triggers=trig.get(name, ""),
                live=bool(member.get("live")),
                starred=starred,
                avatar=avatar,
            )
        )
    return specs


def _manifest_member_triggers(paths: TeamPaths, code: str) -> dict[str, str]:
    """Per-MEMBER ``triggers`` from the installed team.yml (helpers excluded)."""
    try:
        m = load_manifest(paths.team_root(code))
    except TeamError:
        return {}
    return {
        str(a["name"]): " ".join(str(a.get("triggers") or "").split())
        for a in m.members
    }


def team_display_name(paths: TeamPaths, code: str) -> str:
    """The team's display name from the install record (``team.yml`` ``name``)."""
    record = read_record(paths)
    team = record.get("teams", {}).get(code)
    return str(team.get("name", code)) if team else code


def all_member_names(paths: TeamPaths, code: str) -> list[str]:
    """Every MEMBER name of ``code`` regardless of live state (for team removal)."""
    record = read_record(paths)
    team = record.get("teams", {}).get(code)
    if not team:
        return []
    return [n for n, m in team.get("members", {}).items() if m.get("role") == "member"]


def get_crew_team_id(paths: TeamPaths, code: str) -> str | None:
    """The Kiro Crew crew-team id Team Hub stored for ``code``, or ``None``."""
    record = read_record(paths)
    team = record.get("teams", {}).get(code)
    tid = team.get("crew_team_id") if team else None
    return str(tid) if isinstance(tid, str) and tid else None


def set_crew_team_id(paths: TeamPaths, code: str, team_id: str | None) -> None:
    """Persist (or clear) the Kiro Crew crew-team id on the install record."""
    record = read_record(paths)
    team = record.get("teams", {}).get(code)
    if not team:
        return
    if team_id:
        team["crew_team_id"] = str(team_id)
    else:
        team.pop("crew_team_id", None)
    _write_record(paths, record)
