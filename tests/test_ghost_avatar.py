"""Tests for backend.ghost_avatar — the Python port of the frontend's
name-derived Kiro ghost avatar.

The load-bearing test is PARITY: the frozen draw order and the DiceBear PRNG are
reproduced from ``website/src/lib/kiroGhostAvatar.ts``, and the three golden
tuples here are copied verbatim from that file's own test
(``KiroGhostAvatar.test.ts`` -> 'pins the draw order'). If the port drifts from
the frontend, a pinned tile would ride on the WRONG face and the roster would
change — these fixtures catch that.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import ghost_avatar as ga


# Golden tuples copied from KiroGhostAvatar.test.ts 'pins the draw order'.
GOLDEN = {
    "oncall": {
        "eyes": "cross", "brows": "none", "mouth": "oh", "accessory": "none",
        "prop": "bolt", "blush": False, "flip": False, "tile": "#ee7e4f",
    },
    "kirocrew": {
        "eyes": "wide", "brows": "angry", "mouth": "cat", "accessory": "cap",
        "prop": "term", "blush": False, "flip": True, "tile": "#eeae4f",
    },
    "mochi": {
        "eyes": "sparkle", "brows": "raised", "mouth": "smile",
        "accessory": "none", "prop": "glass", "blush": False, "flip": False,
        "tile": "#21a5de",
    },
}


@pytest.mark.parametrize("seed,expected", GOLDEN.items())
def test_seeded_traits_match_frontend(seed, expected):
    assert ga.seeded_traits(seed) == expected


def test_seeded_traits_deterministic():
    assert ga.seeded_traits("sop-dev-architect") == ga.seeded_traits("sop-dev-architect")


def test_hue_tile_off_gives_brand_purple():
    # hueTile off: the tile pick is SKIPPED (consumes no prng step), so the
    # draws BEFORE tile (eyes, mouth, accessory, blush, flip) are identical, but
    # the draws AFTER it (brows, prop) shift — faithful to the frontend's
    #   const tile = hueTile ? prng.pick(TILES) : BRAND_PURPLE
    # The app always pins with hue_tile=True (the frontend default), so the
    # pinned face matches the roster face; this branch is only for completeness.
    on = ga.seeded_traits("kirocrew", hue_tile=True)
    off = ga.seeded_traits("kirocrew", hue_tile=False)
    assert off["tile"] == ga.BRAND_PURPLE
    for axis in ("eyes", "mouth", "accessory", "blush", "flip"):
        assert on[axis] == off[axis]


def test_red_tile_constant():
    assert ga.RED_TILE == "#de2121" == ga.TILES[0]


# -- normalize_tile -----------------------------------------------------------
def test_normalize_tile():
    assert ga.normalize_tile("#DE2121") == "#de2121"
    assert ga.normalize_tile(" #21a5de ") == "#21a5de"
    assert ga.normalize_tile("red") is None
    assert ga.normalize_tile("#f00") is None
    assert ga.normalize_tile(None) is None


# -- ghost_avatar_with_tile keeps the face, overrides only the tile -----------
def test_ghost_avatar_with_tile_keeps_face():
    seed = "kirocrew"
    face = ga.seeded_traits(seed)
    av = ga.ghost_avatar_with_tile(seed, "#de2121")
    assert av["kind"] == "ghost"
    t = av["traits"]
    # tile overridden
    assert t["tile"] == "#de2121"
    # every other axis identical to the name-derived face
    for axis in ("eyes", "brows", "mouth", "accessory", "prop", "blush", "flip"):
        assert t[axis] == face[axis]


def test_ghost_avatar_with_tile_rejects_bad_hex():
    with pytest.raises(ValueError):
        ga.ghost_avatar_with_tile("kirocrew", "red")
