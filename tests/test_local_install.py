"""Pack install runs fully LOCAL: local dist build + --local-dist into a chosen folder."""

import shutil
import sys
import os
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import pack_service  # noqa: E402

REPO = os.environ.get("TEAM_HUB_TEST_CONTENT_REPO", str(Path(__file__).resolve().parents[2] / "team-content"))
if not (Path(REPO) / "scripts" / "pack_install_helper.py").is_file():
    pytest.skip("Set TEAM_HUB_TEST_CONTENT_REPO to an approved team-content fixture checkout", allow_module_level=True)
CFG = {"repo_root": REPO, "install_target": "claude", "install_provider": "kiro-cli"}
# App repo root — temp install targets live INSIDE the project worktree, never
# under ~/.kiro/crew/scratch (which pytest's tmp_path uses and the KiroCrew
# sandbox refuses for the installer's git operations).
_APP_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def project_dir():
    """A throwaway install target inside the app worktree (git-init-safe)."""
    d = Path(tempfile.mkdtemp(prefix="_itest-", dir=str(_APP_ROOT)))
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_command_uses_local_dist_never_registry():
    argv = pack_service.install_command(["core"], CFG)
    assert "--local-dist" in argv
    assert argv[argv.index("--local-dist") + 1] == f"{REPO}/dist"
    assert argv[argv.index("--provider") + 1] == "kiro-cli"
    assert not any(a in argv for a in ("--registry-url", "--project-id", "--gitlab-url"))


@pytest.mark.parametrize("bad", [None, "", "relative/dir", "/does/not/exist/xyz", REPO, str(Path.home())])
def test_target_dir_rejected(bad):
    path, err = pack_service.validate_target_dir(bad, CFG)
    assert path is None and err


def test_install_without_target_does_nothing():
    out = pack_service.install_packs(["core"], CFG, target_dir=None)
    assert out["ok"] is False and out["stage"] == "target"


def test_end_to_end_install_into_project(project_dir):
    out = pack_service.install_packs(["sdlc"], CFG, target_dir=str(project_dir))
    assert out["ok"], out
    assert set(out["resolved_packs"]) >= {"core", "sdlc", "spec", "security"}
    assert (project_dir / "AGENTS.md").is_file()
    agents = list((project_dir / ".kiro" / "agents").glob("*.json"))
    assert agents, "no Kiro agents projected"
    assert (project_dir / ".apm.lock.yaml").is_file()
    # The per-agent enforcement engine must ship with its package __init__.py.
    engine_init = project_dir / ".kiro" / "hooks" / "backbone" / ".apm" / "hooks" / "engine" / "__init__.py"
    assert engine_init.is_file(), "engine/__init__.py missing from install"
    wrapper = project_dir / ".kiro" / "hooks" / "backbone" / "pretooluse-enforce.sh"
    assert wrapper.is_file(), "pretooluse-enforce.sh missing from install"
