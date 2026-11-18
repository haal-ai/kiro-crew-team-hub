"""Path resolution for the team-hub app.

Locates the Backbone AI *content repo* (the tree that ships packs/, scripts/,
.apm/hooks/engine, outputs/runs) that this app installs FROM and shells out to.

NO ENGINE IMPORT. This module resolves paths by walking the filesystem for the
canonical ``apm.yml`` repo marker — it never imports the engine package.
"""

from __future__ import annotations

import os
from pathlib import Path

# This file lives at <repo>/app/backend/paths.py, so the content repo root is
# two parents up. That is the default; a per-install config value or the
# BACKBONE_REPO_ROOT env var can override it (e.g. app installed separately
# from the content repo).
_APP_BACKEND_DIR = Path(__file__).resolve().parent
_DEFAULT_REPO_ROOT = _APP_BACKEND_DIR.parent.parent


def _looks_like_repo(path: Path) -> bool:
    return (path / "apm.yml").is_file() and (path / "packs").is_dir()


def resolve_repo_root(config: dict | None = None) -> Path:
    """Return the Backbone AI content repo root.

    Resolution order: explicit config ``repo_root`` -> ``BACKBONE_REPO_ROOT`` env
    -> the app's own repo root (default) -> upward walk for an ``apm.yml`` marker.
    """
    candidates: list[Path] = []
    if config and config.get("repo_root"):
        candidates.append(Path(str(config["repo_root"])).expanduser())
    env = os.environ.get("BACKBONE_REPO_ROOT")
    if env:
        candidates.append(Path(env).expanduser())
    candidates.append(_DEFAULT_REPO_ROOT)

    for cand in candidates:
        if cand.is_dir() and _looks_like_repo(cand):
            return cand.resolve()

    # Last resort: walk up from the default looking for the repo marker.
    current = _DEFAULT_REPO_ROOT
    for _ in range(8):
        if _looks_like_repo(current):
            return current.resolve()
        current = current.parent
    # Give the caller the best guess even if the marker was not found.
    return _DEFAULT_REPO_ROOT.resolve()


def packs_dir(config: dict | None = None) -> Path:
    return resolve_repo_root(config) / "packs"


def runs_dir(config: dict | None = None) -> Path:
    return resolve_repo_root(config) / "outputs" / "runs"


def scripts_dir(config: dict | None = None) -> Path:
    return resolve_repo_root(config) / "scripts"
