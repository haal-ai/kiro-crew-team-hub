"""Tests for the post-sync crew fields: team.yml triggers and stars.

The gateway's agent sync creates ``source=package`` crew records with EMPTY
triggers and un-starred, and prunes a record when its spec is parked. These
tests simulate that sync on a scratch config.json and check that Team Hub
writes the triggers, keeps hand edits, applies the team.yml star default, and
keeps a user's star across a disable -> enable round trip.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import team_service as ts  # noqa: E402
from backend.team_service import TeamError  # noqa: E402
from tests.test_team_service import (  # noqa: E402,F401  (fixtures)
    _fake_sync_write_records,
    make_team_repo,
    paths,
    scratch,
)


def _fake_sync(paths, code):
    """Mimic the agent sync: create records for live specs, prune parked ones."""
    rec = ts.read_record(paths)["teams"][code]
    live = [n for n, m in rec["members"].items() if m["live"]]
    parked = [n for n, m in rec["members"].items() if not m["live"]]
    _fake_sync_write_records(paths, live)
    cfg = ts._read_json(paths.config_path, {})
    for n in parked:
        cfg.get("agents", {}).pop(n, None)
    ts._write_json(paths.config_path, cfg)


def _cfg(paths):
    return ts._read_json(paths.config_path, {})["agents"]


def _star_in_team_yml(repo: Path, name: str):
    ty = repo / "team.yml"
    m = yaml.safe_load(ty.read_text(encoding="utf-8"))
    for e in m["members"]:
        if e["name"] == name:
            e["starred"] = True
    ty.write_text(yaml.safe_dump(m, sort_keys=False), encoding="utf-8")


def _install(scratch, paths, *, star=None):
    repo = make_team_repo(
        scratch, "sop",
        members=[("sop-dev-architect", ["dev"]), ("sop-po-owner", ["po"])],
        helpers=[("sop-dev-reviewer", ["dev"])],
    )
    if star:
        _star_in_team_yml(repo, star)
    out = ts.install_batch(paths, [repo])
    assert all(r["ok"] for r in out["results"]), out
    _fake_sync(paths, "sop")
    return repo


# --- triggers ---------------------------------------------------------------


def test_triggers_written_for_members_not_helpers(scratch, paths):
    _install(scratch, paths)
    out = ts.apply_team_crew_fields(paths, "sop")
    agents = _cfg(paths)
    assert agents["sop-dev-architect"]["triggers"] == "do a thing"
    assert agents["sop-po-owner"]["triggers"] == "do a thing"
    assert agents["sop-dev-reviewer"].get("triggers", "") == ""
    assert out["triggers_set"] == ["sop-dev-architect", "sop-po-owner"]
    rec = ts.read_record(paths)["teams"]["sop"]["members"]
    assert rec["sop-dev-architect"]["triggers_applied"] == "do a thing"


def test_triggers_hand_edit_is_kept(scratch, paths):
    _install(scratch, paths)
    ts.apply_team_crew_fields(paths, "sop")
    cfg = ts._read_json(paths.config_path, {})
    cfg["agents"]["sop-dev-architect"]["triggers"] = "my own words"
    ts._write_json(paths.config_path, cfg)
    out = ts.apply_team_crew_fields(paths, "sop")
    assert _cfg(paths)["sop-dev-architect"]["triggers"] == "my own words"
    assert out["triggers_kept_user_edit"] == ["sop-dev-architect"]


def test_triggers_rewritten_after_disable_enable(scratch, paths):
    _install(scratch, paths)
    ts.apply_team_crew_fields(paths, "sop")
    ts.set_team_enabled(paths, "sop", False)
    _fake_sync(paths, "sop")
    assert "sop-dev-architect" not in _cfg(paths)
    ts.set_team_enabled(paths, "sop", True)
    _fake_sync(paths, "sop")  # record re-created with empty triggers
    ts.apply_team_crew_fields(paths, "sop")
    assert _cfg(paths)["sop-dev-architect"]["triggers"] == "do a thing"


def test_apply_is_idempotent(scratch, paths):
    _install(scratch, paths)
    ts.apply_team_crew_fields(paths, "sop")
    before = paths.config_path.read_text(encoding="utf-8")
    out = ts.apply_team_crew_fields(paths, "sop")
    assert paths.config_path.read_text(encoding="utf-8") == before
    assert out["triggers_kept_user_edit"] == []


def test_never_touches_other_crews(scratch, paths):
    _install(scratch, paths)
    cfg = ts._read_json(paths.config_path, {})
    cfg["agents"]["my-own-crew"] = {"kiro_agent": "my-own-crew", "source": "config", "starred": True}
    ts._write_json(paths.config_path, cfg)
    ts.apply_team_crew_fields(paths, "sop")
    assert _cfg(paths)["my-own-crew"] == {"kiro_agent": "my-own-crew", "source": "config", "starred": True}


def test_missing_record_stays_pending(scratch, paths):
    repo = make_team_repo(scratch, "sop", members=[("sop-dev-architect", ["dev"])])
    _star_in_team_yml(repo, "sop-dev-architect")
    ts.install_batch(paths, [repo])
    out = ts.apply_team_crew_fields(paths, "sop")  # no sync yet
    assert out["missing_record"] == ["sop-dev-architect"]
    assert ts.read_record(paths)["teams"]["sop"]["members"]["sop-dev-architect"]["star_pending"] is True
    _fake_sync(paths, "sop")
    ts.apply_team_crew_fields(paths, "sop")
    assert _cfg(paths)["sop-dev-architect"]["starred"] is True


# --- stars ------------------------------------------------------------------


def test_team_yml_star_default_applied_once(scratch, paths):
    _install(scratch, paths, star="sop-dev-architect")
    ts.apply_team_crew_fields(paths, "sop")
    assert _cfg(paths)["sop-dev-architect"]["starred"] is True
    assert not _cfg(paths)["sop-po-owner"].get("starred")
    # the user un-stars it on the Crew Members page: a later apply must not re-star
    cfg = ts._read_json(paths.config_path, {})
    cfg["agents"]["sop-dev-architect"]["starred"] = False
    ts._write_json(paths.config_path, cfg)
    ts.apply_team_crew_fields(paths, "sop")
    assert _cfg(paths)["sop-dev-architect"]["starred"] is False


def test_user_star_survives_disable_enable(scratch, paths):
    _install(scratch, paths)
    ts.apply_team_crew_fields(paths, "sop")
    cfg = ts._read_json(paths.config_path, {})
    cfg["agents"]["sop-po-owner"]["starred"] = True  # starred on Crew Members page
    ts._write_json(paths.config_path, cfg)

    ts.set_subteam_enabled(paths, "sop", "po", False)  # snapshot happens here
    _fake_sync(paths, "sop")
    assert "sop-po-owner" not in _cfg(paths)
    ts.set_subteam_enabled(paths, "sop", "po", True)
    _fake_sync(paths, "sop")
    assert not _cfg(paths)["sop-po-owner"].get("starred")  # what the sync alone gives
    ts.apply_team_crew_fields(paths, "sop")
    assert _cfg(paths)["sop-po-owner"]["starred"] is True


def test_unstarred_stays_unstarred_after_round_trip(scratch, paths):
    _install(scratch, paths, star="sop-dev-architect")
    ts.apply_team_crew_fields(paths, "sop")
    cfg = ts._read_json(paths.config_path, {})
    cfg["agents"]["sop-dev-architect"]["starred"] = False
    ts._write_json(paths.config_path, cfg)
    ts.set_team_enabled(paths, "sop", False)
    _fake_sync(paths, "sop")
    ts.set_team_enabled(paths, "sop", True)
    _fake_sync(paths, "sop")
    ts.apply_team_crew_fields(paths, "sop")
    assert not _cfg(paths)["sop-dev-architect"].get("starred")


def test_set_member_star_live_and_parked(scratch, paths):
    _install(scratch, paths)
    ts.apply_team_crew_fields(paths, "sop")
    out = ts.set_member_star(paths, "sop", "sop-dev-architect", True)
    assert out["written"] is True
    assert _cfg(paths)["sop-dev-architect"]["starred"] is True

    ts.set_subteam_enabled(paths, "sop", "po", False)
    _fake_sync(paths, "sop")
    out = ts.set_member_star(paths, "sop", "sop-po-owner", True)  # parked
    assert out["written"] is False
    ts.set_subteam_enabled(paths, "sop", "po", True)
    _fake_sync(paths, "sop")
    ts.apply_team_crew_fields(paths, "sop")
    assert _cfg(paths)["sop-po-owner"]["starred"] is True


def test_set_member_star_unknown_member(scratch, paths):
    _install(scratch, paths)
    with pytest.raises(TeamError):
        ts.set_member_star(paths, "sop", "not-a-member", True)


def test_record_with_live_stars_reads_config_truth(scratch, paths):
    _install(scratch, paths)
    cfg = ts._read_json(paths.config_path, {})
    cfg["agents"]["sop-dev-architect"]["starred"] = True
    ts._write_json(paths.config_path, cfg)
    rec = ts.record_with_live_stars(paths)
    mm = rec["teams"]["sop"]["members"]
    assert mm["sop-dev-architect"]["starred"] is True
    assert mm["sop-po-owner"]["starred"] is False


def test_legacy_record_without_star_fields(scratch, paths):
    """A team installed before stars/triggers were tracked still gets triggers
    and no surprise stars."""
    _install(scratch, paths)
    rec = ts.read_record(paths)
    for mm in rec["teams"]["sop"]["members"].values():
        for k in ("starred", "star_pending", "triggers_applied"):
            mm.pop(k, None)
    ts._write_record(paths, rec)
    ts.apply_team_crew_fields(paths, "sop")
    agents = _cfg(paths)
    assert agents["sop-dev-architect"]["triggers"] == "do a thing"
    assert not any(a.get("starred") for a in agents.values())
