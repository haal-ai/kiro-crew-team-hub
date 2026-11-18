"""Tests for the team.yml ``workflow_enforcement`` flag written at install time.

Reuses the fixture helpers of ``test_team_service`` (scratch dir inside the repo,
all ``~/.kiro`` paths redirected through ``TeamPaths``).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend import team_service as ts
from test_team_service import make_team_repo, paths, scratch  # noqa: F401 (fixtures)


def _set_mode(repo: Path, mode):
    ty = repo / "team.yml"
    data = yaml.safe_load(ty.read_text(encoding="utf-8"))
    data["workflow_enforcement"] = mode
    ty.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _installed_mode(paths) -> str:
    return (paths.team_root("sop") / ts.WORKFLOW_ENFORCEMENT_FILE).read_text(encoding="utf-8").strip()


def test_strict_written_on_install(scratch, paths):
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])])
    _set_mode(repo, "strict")
    out = ts.install_batch(paths, [repo])
    assert all(r["ok"] for r in out["results"]), out
    assert _installed_mode(paths) == "strict"


def test_absent_defaults_to_loose(scratch, paths):
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])])
    out = ts.install_batch(paths, [repo])
    assert all(r["ok"] for r in out["results"]), out
    assert _installed_mode(paths) == "loose"


@pytest.mark.parametrize("bad", ["STRICTISH", "", 3])
def test_invalid_falls_back_to_loose(scratch, paths, bad, caplog):
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])])
    _set_mode(repo, bad)
    with caplog.at_level("WARNING"):
        out = ts.install_batch(paths, [repo])
    assert all(r["ok"] for r in out["results"]), out
    assert _installed_mode(paths) == "loose"
    assert "workflow_enforcement" in caplog.text
