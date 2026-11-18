"""Resolver + UI-count unit tests against the REAL packs/*.pack.yml.

These do not install anything (no git, no tmp_path) — they exercise the pure
resolution + counting logic the app relies on, cross-checked against the
on-disk pack declarations.
"""

import sys
import os
from pathlib import Path

import yaml
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import pack_service  # noqa: E402

REPO = os.environ.get("TEAM_HUB_TEST_CONTENT_REPO", str(Path(__file__).resolve().parents[2] / "team-content"))
if not (Path(REPO) / "scripts" / "pack_install_helper.py").is_file():
    pytest.skip("Set TEAM_HUB_TEST_CONTENT_REPO to an approved team-content fixture checkout", allow_module_level=True)
CFG = {"repo_root": REPO, "install_target": "claude", "install_provider": "kiro-cli"}

_RAW = {}
for _py in sorted((Path(REPO) / "packs").glob("*/pack.yml")):
    _d = yaml.safe_load(_py.read_text(encoding="utf-8")) or {}
    _RAW[str(_d.get("name") or _py.parent.name)] = _d


def _expected_closure(name: str) -> set[str]:
    if name == "full":
        return {"full"}
    seen: set[str] = set()
    stack = [name]
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        for dep in (_RAW.get(cur, {}).get("requires") or []):
            stack.append(dep)
    seen.add("core")
    return seen


def test_every_pack_closure_matches_requires():
    """For every UI-listed pack, the shelled-out resolver's closure equals the
    transitive `requires` closure declared in pack.yml (+ core)."""
    for name in _RAW:
        res = pack_service.resolve_dependencies([name], CFG)
        assert res["ok"], f"{name}: {res['error']}"
        got = set(res["resolved_packs"])
        assert got == _expected_closure(name), (
            f"{name}: closure {sorted(got)} != expected {sorted(_expected_closure(name))}"
        )


def test_full_short_circuits_to_full():
    res = pack_service.resolve_dependencies(["full"], CFG)
    assert res["ok"] and res["resolved_packs"] == ["full"]


def test_sdlc_pulls_core_spec_security():
    res = pack_service.resolve_dependencies(["sdlc"], CFG)
    assert set(res["resolved_packs"]) == {"core", "sdlc", "spec", "security"}


def test_tech_react_pulls_delivery_transitively():
    # tech-react requires core+delivery+security; delivery itself requires security.
    res = pack_service.resolve_dependencies(["tech-react"], CFG)
    assert set(res["resolved_packs"]) == {"core", "delivery", "security", "tech-react"}


def test_badge_counts_are_closure_not_declared():
    """The UI badge count must reflect the install CLOSURE, not the per-pack
    declaration — this is the fix for the misleading-count bug."""
    packs = {p["name"]: p for p in pack_service.list_packs(CFG)}
    sdlc = packs["sdlc"]
    # sdlc declares 9 agents but installs its 4-pack closure's union (21).
    assert sdlc["declared_agents_count"] == 9
    assert sdlc["agents_count"] == 21
    # core has no deps: closure count == declared count.
    core = packs["core"]
    assert core["agents_count"] == core["declared_agents_count"] == 4


def test_full_badge_shows_canonical_totals_not_all():
    packs = {p["name"]: p for p in pack_service.list_packs(CFG)}
    full = packs["full"]
    # Monolith installs everything; the badge must be a real number, not 'all'.
    assert isinstance(full["agents_count"], int) and full["agents_count"] == 34
    assert isinstance(full["skills_count"], int) and full["skills_count"] > 0


def test_closure_count_dedups_shared_packs():
    """Two tech packs share the core+delivery+security base; the closure count
    must de-duplicate the shared agents, not sum them."""
    packs = {p["name"]: p for p in pack_service.list_packs(CFG)}
    # tech-react closure = core,delivery,security,tech-react -> 11 agents (deduped).
    assert packs["tech-react"]["agents_count"] == 11
