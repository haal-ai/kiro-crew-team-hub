# Team avatars report — red tile for every Sopra crew

This report explains how every crew in the Sopra team (all `sop-` crews,
members and helpers) gets a RED avatar tile in Kiro Crew, and what is proven
versus what can only be checked live after a gateway restart.

Short version: the team repo now DECLARES the colour, and the Backbone AI app
APPLIES it to each crew record every time it installs or re-enables the team.

## What changed

### 1. The team repo declares the colour

Repo: `backbone-ai` (local main `42e36c8`), and the generated team repo
`crew-team-sopra` (`40c1e37`). Nothing is pushed.

- `scripts/teams/team.yml` has a new team-level block:

  ```yaml
  appearance:
    tile: "#de2121"
  ```

  Red (`#de2121`) is `TILES[0]` in Kiro Crew's `kiroGhostAvatar.ts`, already
  contrast-checked for the white ghost. A member or helper may override the team
  tile with its own `appearance: {tile: "#rrggbb"}` line; absent that, the team
  tile applies to it.

- `scripts/teams/generate_team.py`:
  - The tiny YAML reader now parses a nested `appearance:` mapping and an inline
    `appearance: {tile: ...}` override (new `_region_is_mapping`,
    `_parse_mapping_region`, and `{...}` support in `_coerce`).
  - New `normalize_tile` (accepts only a 6-digit hex, lowercased) and
    `resolve_appearance` (a member's own tile overrides the team tile).
  - `write_team_yml` emits the team-level `appearance:` block, and a per-member
    `appearance: {tile: ...}` line only when a member overrides the team tile.

- `scripts/teams/validate_team_repo.py`: new check 11 — the team-level and each
  per-agent `appearance.tile` must be a 6-digit hex colour (`#rrggbb`) when
  present. The tile is interpolated into SVG markup, so a non-hex value is
  refused here rather than shipped.

- `crew-team-sopra` was REGENERATED with `generate_team.py` only (never
  hand-edited). Its `team.yml` now carries `appearance.tile: "#de2121"`.
  `validate_team_repo.py --expect-canonical 34` passes.

- Tests: `scripts/teams/tests/test_generate_team_appearance.py` (7 tests) plus 6
  appearance tests in `test_validate_team_repo.py`. All 28 team-script tests
  pass.

### 2. The app applies the tile on install and enable

Repo: `backbone-ai-app` (branch `master`). The agent sync creates package crews
with NO avatar, and PRUNES the record when the agent file disappears — so a
disable/uninstall loses the avatar. The app therefore re-applies the tile after
every install, team enable and sub-team enable.

- New `backend/ghost_avatar.py`: a faithful Python port of the crew's
  name-derived ghost (see "The trait-seeding port" below). `ghost_avatar_with_tile(name, tile)`
  returns `{"kind": "ghost", "traits": {...name-derived..., "tile": tile}}` —
  the FACE stays name-derived, only the tile is replaced.

- `backend/team_service.py`:
  - `TeamManifest` now carries `appearance`; `team_tile` and `tile_for(agent)`
    resolve the per-crew tile (own override, else team tile).
  - `install_team` stores each member's resolved `tile` and an `avatar_applied`
    field (the last avatar the app wrote) in the app-owned install record, plus
    the team-level `tile`.
  - New `apply_team_avatars(paths, code, lock=...)`: for every member of the
    team that is currently LIVE and has a tile, it does a delta read-modify-write
    of `config.json` — the SAME safe way the sync writes config: inside a lock,
    editing only those crew records. It sets `agents[name].avatar` ONLY when that
    record's current avatar is empty/absent OR equals what the app applied last
    time (`avatar_applied`). A user who changed the avatar by hand is never
    overwritten. Records not in the team's install record are never touched.

- `backend/routes.py`: after the in-process agent sync, the install / team
  enable / sub-team enable handlers call `_apply_avatars`, which runs
  `apply_team_avatars` under the gateway config lock when the gateway exposes it
  (so our write cannot interleave with the sync's). It never fails a lifecycle
  op — on any error it degrades to a note.

- `ui/index.mjs`: the installed-team header shows a small colour swatch of the
  team's tile (`team.tile`), with a tooltip naming the colour. Uninstall now
  **deletes the team files by default** so folders do not pile up: the checkbox
  is an OPT-OUT labelled **"keep team files (skills, rules, hook engine)"**,
  unchecked by default, and the UI sends `purge_payload = !keep`.

- Uninstall default (`backend/team_service.py` + `backend/routes.py`):
  `uninstall_team(..., purge_payload=True)` is now the default, and the
  `/teams/uninstall` route treats a MISSING `purge_payload` as `True`. So an
  uninstall removes `~/.kiro/teams/<code>` unless the caller explicitly keeps
  it. The leftover-folder reinstall fix below still matters, for when someone
  ticks "keep team files".

- Reinstall after a KEEP uninstall: `install_team` used to refuse whenever
  `~/.kiro/teams/<code>` already existed. An uninstall that KEEPS the files
  (`purge_payload=False`) leaves that folder behind, which then blocked the next
  install. Fixed: when the payload folder exists but the team is NOT in the
  install record, it is treated as a LEFTOVER — moved aside
  (`<code>.leftover.bak`), rebuilt fresh, and the backup is deleted on success.
  The move-aside/restore happens inside the SAME rollback, so a failed reinstall
  puts the old folder back untouched. When the team IS still installed, the
  existing-dir refusal still holds.

- Tests: `tests/test_ghost_avatar.py` (8 tests, including the parity test), 11
  avatar tests, plus uninstall/reinstall tests (purge-by-default, reinstall
  after a keep uninstall, refusal when still installed, leftover restored on a
  failed reinstall) in `tests/test_team_service.py`. The pre-existing tests
  still pass — 78 total.

## The trait-seeding port and its parity test

Kiro Crew draws each crew's avatar LOCALLY in the browser from the crew name,
with `@dicebear/core@9.4.3` and the `kiroGhost` style. The seed is the crew
NAME. A record that pins `traits` pins EVERY axis (`_safe_avatar` in
`config/sections.py`), so if we pinned only the tile the face would go blank.
We must therefore compute the crew's own name-derived face and replace only the
tile.

`backend/ghost_avatar.py` reproduces two things faithfully:

1. DiceBear's PRNG (`utils/prng.js`): a char-code seed hash and a 32-bit
   xorshift (`<<13`, arithmetic `>>17`, `<<5`), with
   `integer(min,max) = floor(((next()-MIN)/(MAX-MIN))*(max+1-min)+min)`. JS
   bitwise ops are signed 32-bit, so every step is coerced back to int32 and the
   `>>` is the sign-propagating shift.

2. The `kiroGhost.create` draw ORDER, which is frozen and positional:
   `eyes, mouth, accessory(bool→pick), blush(bool), flip(bool),
   tile(pick when hueTile), brows(pick), prop(bool→pick)`.

Parity test: `test_ghost_avatar.py` checks the Python output against the three
golden tuples the FRONTEND's own test pins
(`website/src/test/KiroGhostAvatar.test.ts` → "pins the draw order"), copied
verbatim:

| seed | eyes | brows | mouth | accessory | prop | blush | flip | tile |
|---|---|---|---|---|---|---|---|---|
| `oncall` | cross | none | oh | none | bolt | false | false | `#ee7e4f` |
| `kirocrew` | wide | angry | cat | cap | term | false | true | `#eeae4f` |
| `mochi` | sparkle | raised | smile | none | glass | false | false | `#21a5de` |

The Python port matches all three exactly, so a tile pinned onto a crew rides on
the SAME face the roster would otherwise draw.

## The hueTile finding

Question asked: does the dashboard `hueTile` setting (off → brand purple
everywhere) override a PINNED tile?

Finding: NO. `hueTile` appears only inside `kiroGhostAvatar.ts` and is consumed
only inside the style's `create` function —
`const tile = (options.hueTile ?? true) ? prng.pick(TILES, TILES[0]) : BRAND_PURPLE`.
It is referenced nowhere else in the frontend; no component or dashboard setting
passes it, so it is effectively always the schema default `true` on the seeded
path. A PINNED face does not go through `create` at all: `CrewAvatar` renders
pinned traits via `ghostDataUri(traits) → compose(traits)`, which paints
`<rect fill="${t.tile}"/>` directly from the stored tile. So a pinned tile
ALWAYS renders, regardless of any hueTile state.

Because of this, pinning the tile on the crew record is the robust approach: it
survives any hueTile value. (Side note, modelled for completeness: when hueTile
is off, the `prng.pick(TILES)` draw is SKIPPED, which shifts the two draws after
it — brows and prop. The app always seeds with `hue_tile=True`, matching the
frontend default, so the pinned face matches the roster face.)

## Verified vs only verifiable live

Verified now (offline, no gateway):

- Python trait seeder is byte-exact with the frontend for the three golden
  seeds (parity test).
- `ghost_avatar_with_tile` keeps every face axis and overrides only the tile.
- `apply_team_avatars`: pins the red tile on live crews, is idempotent, SKIPS a
  user-customized avatar, re-applies over its own last value, touches only LIVE
  team members, honours a per-member override, reports missing records, leaves
  the seeded face when a team declares no tile, and never touches a non-team
  crew. (11 tests in `test_team_service.py`.)
- `team.yml` round-trips the appearance block through the generator; the
  validator rejects non-hex tiles.
- `node --check` and `py_compile` pass in both the source and the installed app
  tree (`~/.kiro/crew/apps/backbone-ai`, backups `.bak-<ts>`).
- Uninstall deletes the team files by default (purge_payload defaults True, and
  the route treats a missing value as True). Reinstall after a KEEP uninstall
  replaces the leftover payload folder and succeeds; a still-installed team is
  still refused; a failed reinstall restores the leftover folder intact.
- All suites green: 28 team-script tests (backbone-ai), 78 app tests.

Only verifiable live, AFTER a gateway restart (not done here — restarting the
gateway is out of scope for this work item):

- The gateway loads the new app backend. A Python backend change needs a
  pid-changing restart; until then the running gateway holds the old module.
  The UI swatch hot-reloads on a hard page reload.
- An end-to-end install of `crew-team-sopra` from the Teams page: the agent sync
  creates the `sop-` crews, then `apply_team_avatars` pins `#de2121` on each live
  record, and the roster shows every Sopra crew with a red ghost tile.
- Disable → re-enable a team or sub-team re-applies the tile after the sync
  re-creates the pruned records.
- That the gateway exposes `_get_config_lock` so the apply runs under the real
  config lock. If a given build does not expose it, the apply still runs under
  the team service's own module lock (the write is atomic either way), and the
  routes layer degrades to a note rather than failing the lifecycle op.

Nothing here writes `~/.kiro/crew/config.json` by hand, writes `~/.kiro/agents`,
or restarts the gateway. The app backend is the installer and the only writer of
the avatar field, and it writes config only through the delta read-modify-write
under the config lock.
