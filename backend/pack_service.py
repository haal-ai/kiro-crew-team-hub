"""Pack listing, dependency resolution, and install — all shelled out.

The pack list is read from the REAL ``packs/*/pack.yml`` files. Dependency
closure and the actual install are delegated to the repo's own helpers via
subprocess, so nothing here reimplements pack install and nothing imports the
engine.

  * dependency closure  -> `python3 scripts/pack_install_helper.py resolve --packs <csv>`
  * install             -> `scripts/install-apm-bundle.sh --pack <csv> ...`
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

from .paths import packs_dir, resolve_repo_root, scripts_dir


def list_packs(config: dict | None = None) -> list[dict[str, Any]]:
    """Return every pack from packs/*/pack.yml with name, description, requires.

    The declared list is the single source of truth — no hardcoded pack list.
    """
    root = packs_dir(config)
    if not root.is_dir():
        return []

    # First pass: read every pack.yml into an in-memory map so we can compute
    # each pack's INSTALL CLOSURE (what the installer actually lays down) rather
    # than only its own declared lists. Installing a pack installs the transitive
    # `requires` closure too, so the UI badge must reflect the closure union, not
    # the per-pack declaration (e.g. `sdlc` declares 9 agents but installs 21:
    # core+spec+security come with it).
    raw: dict[str, dict[str, Any]] = {}
    for pack_yml in sorted(root.glob("*/pack.yml")):
        try:
            data = yaml.safe_load(pack_yml.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        name = str(data.get("name") or pack_yml.parent.name)
        raw[name] = data

    packs: list[dict[str, Any]] = []
    for name, data in raw.items():
        closure = _closure(name, raw)
        packs.append(
            {
                "name": name,
                "description": " ".join(str(data.get("description", "")).split()),
                "requires": list(data.get("requires") or []),
                # Badge counts = what actually gets installed (closure union).
                "agents_count": _closure_count(closure, raw, "agents", config),
                "skills_count": _closure_count(closure, raw, "skills", config),
                "workflows_count": _closure_count(closure, raw, "workflows", config),
                # Per-pack DECLARED counts kept for reference / tooltips.
                "declared_agents_count": _count(data.get("agents")),
                "declared_skills_count": _count(data.get("skills")),
                "declared_workflows_count": _count(data.get("workflows")),
                "closure": closure,
            }
        )
    packs.sort(key=lambda p: p["name"])
    return packs


def _closure(name: str, raw: dict[str, dict[str, Any]]) -> list[str]:
    """Transitive `requires` closure of a pack, pure-Python (mirrors the installer).

    `full` short-circuits to ['full'] (monolith). `core` is always included,
    exactly like scripts/pack_lib.resolve_pack_dependencies.
    """
    if name == "full":
        return ["full"]
    resolved: list[str] = []
    seen: set[str] = set()
    queue: list[str] = [name]
    while queue:
        cur = queue.pop(0)
        if cur in seen:
            continue
        seen.add(cur)
        if cur == "full":
            return ["full"]
        resolved.append(cur)
        for dep in (raw.get(cur, {}).get("requires") or []):
            if dep not in seen:
                queue.append(dep)
    if "core" not in seen and "core" in raw:
        resolved.insert(0, "core")
    return resolved


def _closure_count(
    closure: list[str], raw: dict[str, dict[str, Any]], key: str, config: dict | None
) -> int | str:
    """De-duplicated count of `key` (agents/skills/workflows) across the closure.

    `full` reports the real canonical totals from the content repo (the monolith
    installs everything), so the card shows a number, not the word 'all'.
    """
    if closure == ["full"]:
        return _canonical_total(key, config)
    union: set[str] = set()
    for pack in closure:
        value = raw.get(pack, {}).get(key)
        if value == "all":
            return _canonical_total(key, config)
        if isinstance(value, list):
            union |= {str(v) for v in value}
    return len(union)


def _canonical_total(key: str, config: dict | None) -> int | str:
    """Count the real canonical assets in the content repo for the `full` monolith."""
    root = resolve_repo_root(config)
    try:
        if key == "agents":
            return len(list((root / ".apm" / "agents").glob("*.md")))
        if key == "skills":
            return len([p for p in (root / ".apm" / "skills").iterdir() if p.is_dir()])
        if key == "workflows":
            return len(list((root / ".apm" / "workflows").glob("*.yml")))
    except OSError:
        return "all"
    return "all"


def _count(value: Any) -> int | str:
    if value == "all":
        return "all"
    if isinstance(value, list):
        return len(value)
    return 0


def resolve_dependencies(packs: list[str], config: dict | None = None) -> dict[str, Any]:
    """Resolve a pack's dependency closure by shelling out to the repo helper.

    Returns {"ok": bool, "resolved_packs": [...], "error": str|None}.
    """
    root = resolve_repo_root(config)
    helper = scripts_dir(config) / "pack_install_helper.py"
    if not helper.is_file():
        return {"ok": False, "resolved_packs": [], "error": f"helper not found: {helper}"}

    csv = ",".join(p.strip() for p in packs if p.strip())
    try:
        proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
            [sys.executable, str(helper), "resolve", "--packs", csv],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "resolved_packs": [], "error": str(exc)}

    if proc.returncode != 0:
        return {"ok": False, "resolved_packs": [], "error": proc.stderr.strip() or "resolve failed"}
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return {"ok": False, "resolved_packs": [], "error": f"bad JSON from helper: {exc}"}
    return {
        "ok": True,
        "resolved_packs": payload.get("resolved_packs", []),
        "archives": payload.get("archives", payload.get("install_archives", [])),
        "error": None,
    }


def install_command(packs: list[str], config: dict | None = None) -> list[str]:
    """Build the REAL shelled-out install argv (install-apm-bundle.sh --pack ...).

    Always installs from the LOCAL dist built out of the content repo
    (``--local-dist``) — never from a remote package registry.
    Returned as an argv list (never a shell string) so the caller runs it with
    no shell interpolation.
    """
    cfg = config or {}
    script = scripts_dir(config) / "install-apm-bundle.sh"
    csv = ",".join(p.strip() for p in packs if p.strip()) or "default"
    return [
        "bash",
        str(script),
        "--version", str(cfg.get("install_version", "latest")),
        "--target", str(cfg.get("install_target", "claude")),
        "--provider", str(cfg.get("install_provider", "kiro-cli")),
        "--local-dist", str(local_dist_dir(config)),
        "--pack", csv,
    ]


def local_dist_dir(config: dict | None = None) -> Path:
    cfg = config or {}
    if cfg.get("local_dist"):
        return Path(str(cfg["local_dist"])).expanduser()
    return resolve_repo_root(config) / "dist"


def build_local_dist(config: dict | None = None) -> dict[str, Any]:
    """(Re)build the local pack archives from the content repo (~3 s).

    Rebuilt on every install so the archives always match the repo on disk.
    """
    cfg = config or {}
    script = scripts_dir(config) / "build-local-dist.sh"
    if not script.is_file():
        return {"ok": False, "error": f"build script not found: {script}"}
    argv = [
        "bash", str(script),
        "--output-dir", str(local_dist_dir(config)),
        "--targets", str(cfg.get("install_target", "claude")),
    ]
    try:
        proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
            argv, cwd=str(resolve_repo_root(config)),
            capture_output=True, text=True, timeout=300,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": str(exc), "command": argv}
    return {
        "ok": proc.returncode == 0,
        "command": argv,
        "stderr_tail": proc.stderr[-2000:],
        "error": None if proc.returncode == 0 else "local dist build failed",
    }


def validate_target_dir(target_dir: str | None, config: dict | None = None) -> tuple[Path | None, str | None]:
    """The project folder packs are installed INTO. Must be an existing directory
    and must not be the Backbone AI content repo itself (or $HOME / filesystem root)."""
    if not target_dir or not str(target_dir).strip():
        return None, "choose a target project folder to install into"
    path = Path(str(target_dir).strip()).expanduser()
    if not path.is_absolute():
        return None, f"target folder must be an absolute path: {target_dir}"
    path = path.resolve()
    if not path.is_dir():
        return None, f"target folder does not exist: {path}"
    repo = resolve_repo_root(config).resolve()
    if path == repo or path in (Path.home().resolve(), Path("/")):
        return None, f"refusing to install into {path}"
    return path, None


def install_packs(packs: list[str], config: dict | None = None, target_dir: str | None = None) -> dict[str, Any]:
    """Invoke the real install script SHELLED OUT. No reimplementation, no import.

    Resolves the dependency closure first (so installing ``sdlc`` pulls
    ``spec``+``security``+``core``), rebuilds the local dist, then runs
    install-apm-bundle.sh --local-dist --pack on the closure inside the chosen
    target project folder.
    """
    target, err = validate_target_dir(target_dir, config)
    if err:
        return {"ok": False, "stage": "target", "error": err, "resolved_packs": []}

    resolved = resolve_dependencies(packs, config)
    if not resolved["ok"]:
        return {"ok": False, "stage": "resolve", "error": resolved["error"], "resolved_packs": []}

    closure = resolved["resolved_packs"] or packs
    built = build_local_dist(config)
    if not built["ok"]:
        return {"ok": False, "stage": "build", "resolved_packs": closure, **built}

    argv = install_command(closure, config)
    script = Path(argv[1])
    if not script.is_file():
        return {
            "ok": False,
            "stage": "install",
            "error": f"install script not found: {script}",
            "resolved_packs": closure,
            "command": argv,
        }
    try:
        proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
            argv,
            cwd=str(target),
            capture_output=True,
            text=True,
            timeout=int((config or {}).get("install_timeout", 900)),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "stage": "install", "error": str(exc), "resolved_packs": closure, "command": argv}

    return {
        "ok": proc.returncode == 0,
        "stage": "install",
        "target_dir": str(target),
        "resolved_packs": closure,
        "command": argv,
        "returncode": proc.returncode,
        "stdout_tail": proc.stdout[-4000:],
        "stderr_tail": proc.stderr[-4000:],
        "error": None if proc.returncode == 0 else "install script returned non-zero",
    }
