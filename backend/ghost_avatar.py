"""Name-derived Kiro ghost avatar traits, ported from the frontend.

Kiro Crew draws each crew's ghost avatar LOCALLY in the browser from the crew
name, using ``@dicebear/core`` and the ``kiroGhost`` style
(``website/src/lib/kiroGhostAvatar.ts``). A crew record may instead PIN explicit
ghost traits in its ``avatar`` field; the pinned face is composed through the
same style, so a pinned face must reproduce exactly what the name would have
drawn, or the roster face changes.

This module reproduces that draw in Python so the Team Hub app can pin a
team's TILE colour on each crew record WITHOUT changing the crew's face: it
computes the name-derived traits and then overrides only ``tile``.

Two things are ported faithfully and guarded by a parity test against the
frontend's own fixtures (``KiroGhostAvatar.test.ts`` 'pins the draw order'):

1. DiceBear's PRNG (``@dicebear/core@9.4.3`` ``utils/prng.js``): a 32-bit
   xorshift seeded by a char-code hash of the crew name, and
   ``integer(min,max) = floor(((next()-MIN)/(MAX-MIN))*(max+1-min)+min)``.
2. The kiroGhost ``create`` draw ORDER, which is frozen and positional:
   eyes, mouth, accessory(bool then maybe pick), blush(bool), flip(bool),
   tile(pick when hueTile), brows(pick), prop(bool then maybe pick).

A top-level DiceBear option default (``flip: false`` etc.) is consumed only
AFTER ``style.create`` returns, so it does not affect the trait draw and is not
modelled here.

Pure stdlib, no dependency on Kiro Crew or DiceBear.
"""

from __future__ import annotations

import re

# --- DiceBear PRNG (port of @dicebear/core utils/prng.js) --------------------

_MIN = -2147483648
_MAX = 2147483647
_MAX_SEED_LENGTH = 1024
_U32 = 0xFFFFFFFF


def _to_int32(value: int) -> int:
    """Coerce to a signed 32-bit int, matching JS ``| 0`` / bitwise semantics."""
    value &= _U32
    return value - 0x100000000 if value & 0x80000000 else value


def _xorshift(value: int) -> int:
    # JS: value ^= value << 13; value ^= value >> 17; value ^= value << 5
    # `<<` and `^` in JS operate on signed 32-bit; `>>` is the ARITHMETIC
    # (sign-propagating) shift. Reproduce each step with explicit int32 coercion.
    value = _to_int32(value ^ _to_int32(value << 13))
    value = _to_int32(value ^ (value >> 17))  # Python >> on a negative int is arithmetic
    value = _to_int32(value ^ _to_int32(value << 5))
    return value


def _hash_seed(seed: str) -> int:
    h = 0
    for ch in seed:
        # hash = ((hash << 5) - hash + charCodeAt(i)) | 0
        h = _to_int32((_to_int32(h << 5) - h + ord(ch)))
        h = _xorshift(h)
    return h


class _Prng:
    """Minimal port: only ``next``, ``integer``, ``bool`` and ``pick`` — the
    operations the kiroGhost ``create`` uses."""

    def __init__(self, seed: str = "") -> None:
        seed = str(seed)[:_MAX_SEED_LENGTH]
        self.value = _hash_seed(seed) or 1

    def next(self) -> int:
        self.value = _xorshift(self.value)
        return self.value

    def integer(self, lo: int, hi: int) -> int:
        import math

        return math.floor(((self.next() - _MIN) / (_MAX - _MIN)) * (hi + 1 - lo) + lo)

    def boolean(self, likelihood: int = 50) -> bool:
        return self.integer(1, 100) <= likelihood

    def pick(self, arr: list, fallback):
        if not arr:
            self.next()
            return fallback
        return arr[self.integer(0, len(arr) - 1)]


# --- kiroGhost vocabulary (mirrors kiroGhostAvatar.ts) -----------------------

BRAND_PURPLE = "#9046ff"

TILES = [
    "#de2121", "#21de21", "#21a5de", "#3d259d", "#eeae4f", "#ee4fee", "#259d85",
    "#9d2561", "#9d6725", "#25679d", "#979d25", "#ee4f7e", "#21d4de", "#ee7e4f",
]

RED_TILE = TILES[0]  # #de2121 — already contrast-checked for the white ghost

_EYE_PICKS = [
    "canon", "canon", "canon", "canon", "closed", "closed", "sleepy", "wink",
    "wide", "sparkle", "visor", "glasses", "cross", "squint", "swirl", "heart",
    "cyclops",
]
_BROW_PICKS = ["none", "none", "none", "none", "raised", "angry", "flat"]
_MOUTH_PICKS = [
    "none", "none", "none", "smile", "smile", "open", "cat", "oh", "grin",
    "tongue", "wobble", "smirk",
]
_ACCESSORY_PICKS = [
    "antenna", "halo", "cap", "phones", "bow", "crown", "beanie", "party",
    "flower", "bandana", "hardhat",
]
_PROP_PICKS = ["mug", "glass", "wrench", "bolt", "star", "term", "heart"]

# kiroGhost schema defaults (probability options).
_ACCESSORY_PROB = 55
_BLUSH_PROB = 35
_FLIP_PROB = 40
_PROP_PROB = 30

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def normalize_tile(value: object) -> str | None:
    """Return a lowercase ``#rrggbb`` hex, or ``None`` for a non-hex value."""
    if not isinstance(value, str):
        return None
    v = value.strip()
    return v.lower() if _HEX_RE.match(v) else None


def seeded_traits(seed: str, *, hue_tile: bool = True) -> dict:
    """Return the name-derived ghost traits for a crew name.

    Mirrors ``kiroGhost.create``: the draw order is FROZEN and positional, so
    every ``pick`` / ``bool`` below must stay in exactly this sequence or the
    face a crew already has would change.

    ``hue_tile`` mirrors the dashboard ``hueTile`` option: when off, every tile
    is the brand purple and the ``prng.pick(TILES)`` draw is skipped — which is
    why it matters here (see the module/report note on hueTile).
    """
    prng = _Prng(seed)
    eyes = prng.pick(_EYE_PICKS, "canon")
    mouth = prng.pick(_MOUTH_PICKS, "none")
    accessory = (
        prng.pick(_ACCESSORY_PICKS, "antenna") if prng.boolean(_ACCESSORY_PROB) else "none"
    )
    blush = prng.boolean(_BLUSH_PROB)
    flip = prng.boolean(_FLIP_PROB)
    tile = prng.pick(TILES, TILES[0]) if hue_tile else BRAND_PURPLE
    brows = prng.pick(_BROW_PICKS, "none")
    prop = prng.pick(_PROP_PICKS, "star") if prng.boolean(_PROP_PROB) else "none"
    return {
        "eyes": eyes,
        "brows": brows,
        "mouth": mouth,
        "accessory": accessory,
        "prop": prop,
        "blush": blush,
        "flip": flip,
        "tile": tile,
    }


def ghost_avatar_with_tile(seed: str, tile: str) -> dict:
    """Build a crew ``avatar`` ghost override that keeps the name-derived face
    and pins only the tile colour.

    Returns ``{"kind": "ghost", "traits": {...}}`` ready to store on a crew
    record. ``tile`` must be a 6-digit hex; a non-hex value raises ``ValueError``
    (the caller should validate against the team manifest first).

    The backend ``_safe_avatar`` pins EVERY axis once ``traits`` is present, so
    the full name-derived trait set is written with ``tile`` replaced — setting
    only ``tile`` would blank eyes/mouth/etc. and give a featureless ghost.
    """
    norm = normalize_tile(tile)
    if norm is None:
        raise ValueError(f"tile {tile!r} is not a 6-digit hex colour")
    traits = seeded_traits(seed, hue_tile=True)
    traits["tile"] = norm
    return {"kind": "ghost", "traits": traits}
