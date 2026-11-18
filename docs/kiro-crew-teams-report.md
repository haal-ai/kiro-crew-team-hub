# Team Hub on Kiro Crew 0.9.0 — crewmate teams + Repair

**Status:** built on branch `feat/crewmate-teams-0.9.0`, fast-forwarded to `master`.
**Scope:** register each installed team's MEMBERS as Kiro Crew crewmates, group
them in one Kiro Crew *crew team*, keep both in step with the Team Hub
install/enable/disable/uninstall lifecycle, and add a Repair action for an
install a Kiro Crew upgrade pruned.

---

## 1. Root cause (verified)

the user's Sopra install shows **2** members on the Crew Members page, not 11.
Two independent breakages, both confirmed against the running 0.9.0 source
(`/home/example/repos/third-party/KiroCrew` @ `af162847d`; the 39 commits to
`origin/main` touch nothing in crew-teams / members / agent-sync except an
unrelated MCP-BOM fix, so the local tree is authoritative here).

### 1a. The prune migration removed the sync-shape member rows

Kiro Crew 0.9.0 ran a one-time startup migration
(`src/kiro_crew/crewmate_prune_migration.py`) on 2026-10-02 21:36. Its marker
`~/.kiro/crew/crewmate_prune_v3_migrated.json` lists the removed and kept
crewmates. The `sop-` entries:

- **Removed (32):** every `sop-*` row that was a *package-synced row the owner
  never chatted with* — `sop-dev-architect`, `sop-dev-bug-fixer`,
  `sop-qa-tester`, `sop-sec-security-reviewer`, … (full list in the marker).
- **Kept (1 `sop-`):** `sop-ba-business-analyst` (chatted).
- `sop-hub-orchestrator` survived because it was never a candidate (it carries
  an avatar).

So `config.json` `agents` holds only `sop-ba-business-analyst` and
`sop-hub-orchestrator` (verified: `python3 -c "json.load(...)"` → 2 `sop-` rows
of 16 total). **The 34 `~/.kiro/agents/sop-sop-*.json` specs are still on disk**
(verified: `ls | wc -l` → 34). The specs are intact; only the crew *records*
were pruned.

**Why the migration targeted them:** the gateway agent sync
(`dashboard/handlers/agents._do_agents_sync`) creates each discovered package
agent as `cfg.agents[name] = KiroCrewAgentConfig(kiro_agent=…, description=…,
source=disc.source)` — and `disc.source` for an AIM/package-installed agent is
`"package"`. The prune migration removes exactly the `source=package` rows the
owner never chatted with. **So every member Team Hub registered through the sync
was guaranteed to be pruned on the next gateway start.** That is the bug.

### 1b. The old sync call did nothing useful anyway

`backend/routes.py` `_sync_crews` looked up `_sync_agents_core` /
`sync_agents_core` in `kiro_crew.dashboard.handlers.agents`. **Neither exists in
0.9.0.** The sync there is `_do_agents_sync(request)` behind the owner-gated
`POST /api/agents/sync` (`api_kirocrew_agents_sync`), which holds
`_get_config_lock()`. The old fallback that invoked `_do_agents_sync` with a
request stub *would* run, but it only re-creates the same `source=package`
prune-bait rows — so even when it "worked" it did not give a durable roster.

**Conclusion:** stop depending on the agent sync for member rows. Register
members as **owner** crewmates (the shape the prune keeps), and group them with
the 0.9.0 crew-teams API.

---

## 2. Design as built

### 2a. Members become OWNER crewmates (not package-synced rows)

New module `backend/crewmates.py`. For each **live member** of an installed
team it builds a crew record and persists it through the **same create path the
Crew Members page uses**:

```
KiroCrewAgentConfig(
    kiro_agent=<name>, description=<from installed spec>,
    triggers=<from team.yml>, workspace="default",
    memory_store="default",        # shared Global store (decision h)
    source="kirocrew",             # OWNER origin — the prune KEEPS it
    avatar=<red-tile ghost>,       # decision d
)
→ memory_stores.persist_member_config(cfg, name, create=True)
```

`KiroCrewAgentConfig.source` defaults to `"kirocrew"` (verified in
`config/sections.py`), the owner origin. `persist_member_config(create=True)`
writes the row **and**, inside the registry's locked mutation, calls
`crew_teams.release_for_create(name)` to purge any stale crew-team membership a
deleted crew of that name left behind — so a re-registered member never inherits
an old team. **The app never writes `config.json` by hand** (decision e): the
avatar is pinned *at create time* in the record, not patched afterward, so there
is no second write path and no sync-shape row for a future prune to reclaim.

Verified against the real 0.9.0 modules (not just fakes): `live_gateway()`
assembles, and `make_agent_config(source="kirocrew", memory_store="default",
avatar={…})` builds a valid `KiroCrewAgentConfig`.

### 2b. Helpers stay agent files only (decision a — verified)

Only `role == member` rows are registered; the 23 helpers are skipped
(`member_specs_for_team` filters on role; `test_member_specs_exclude_helpers…`
pins it). **Verified in 0.9.0 source** that this is correct: `select_crew` /
`route_crew` only offer crews registered in `config.agents`, and a member
invoking a helper does so as a **kiro-cli subagent**, which resolves the agent
*template by name off disk* (`~/.kiro/agents/sop-sop-*.json`) — it does not need
a crew record. So a helper with no roster row is still fully callable, and
keeping helpers off the roster is exactly what the decision asks for.

### 2c. One Kiro Crew team per Team Hub team, adopt-or-create (decision b)

`crewmates.ensure_team` resolves the crew team in this order:

1. the **stored id** on the install record (if it still exists), else
2. a **case-insensitive name match** — so the user's hand-made **"sopra"** is
   *adopted*, not duplicated, else
3. **create** a new team named from `team.yml` `name` ("Sopra").

Members are only **added** (`crew_teams.update_team(add=…)`); a non-sop member
Maintainer put on an adopted team is never removed (decision d). The resolved team
id is stored on the Team Hub install record (`crew_team_id`) so later lifecycle
ops target the same team.

### 2d. Lifecycle kept in step (decision d)

Orchestrated by `routes._register_crewmates`, which holds the crew-registry
config lock **once** across the whole mutation:

| Team Hub action        | Crewmate effect                                                       |
|------------------------|-----------------------------------------------------------------------|
| install / enable team  | register live members; adopt/create team; add members                 |
| sub-team enable        | register newly-live members; add to team                              |
| sub-team disable       | members no longer live (existing ref-count) are **removed from team** |
| team disable           | all members removed from team (team kept, re-enable repopulates)      |
| uninstall              | all members removed; team **deleted if then empty** (adopted team with other members is kept) |

(`test_subteam_disable_parks_member_removes_from_team`,
`test_uninstall_removes_members_and_deletes_team`,
`test_remove_from_team_keeps_adopted_team_with_others`.)

### 2e. Sub-teams stay Team Hub's own concept (decision c)

Kiro Crew teams are **flat** (verified in `crew_teams.py`: a crewmate is on at
most one team, no nesting). Team Hub's sub-team enable/disable remains its own
ref-counting concept and drives *which members are live*; all live members of a
team land in the one flat crew team.

> **Future option (noted, not built):** map each member's **primary sub-team**
> to its own Kiro Crew team (one flat team per sub-team instead of one per
> team). The store supports it directly; it is a product choice about roster
> grouping, deliberately left out of this change.

### 2f. Repair action (decision f)

`POST /api/apps/team-hub/teams/repair {code}` + a **Repair** button on each
installed team card. It re-runs `_register_crewmates` for an already-installed
team: idempotent (registers only missing members, adopts the existing team,
adds only members not already on it) and reports what it added. This is how
Maintainer fixes today's pruned install. (`test_repair_*`.)

### 2g. Mechanism: in-process functions, not HTTP (decision g)

**Verified the app page cannot call the owner routes:** the Team Hub UI's
`fetch` carries **no credentials** (`ui/index.mjs`: `fetch(url, {headers:{accept}})`,
no `credentials:"include"`) and targets `/api/apps/team-hub/*`. The routes it
would need — `POST /api/teams`, the member-create route — live under
`/api/teams` / `/api/members` and are `require_owner_dashboard_request` +
`_deny_app_caller` (app tokens 404'd) gated. So the app page cannot reach them.

Therefore the **backend calls the same store/create functions in-process**
(`crew_teams.create_team/update_team/delete_team/read_teams`,
`memory_stores.persist_member_config`). The backend runs un-sandboxed with
gateway privilege (the owner gate is an HTTP-auth concern, not a privilege the
in-gateway backend lacks). It holds the crew-registry config lock
(`agents._get_config_lock()`) **first**, and `crew_teams` takes its own document
lock **inside** that — matching the gateway's own lock order documented in
`crew_teams.document_lock`.

### 2h. Private memory untouched (decision h)

Members are created with `memory_store="default"` (the shared Global store;
`require_member_memory_store` returns `DEFAULT_MEMORY_STORE` for it — no private
store is provisioned). Attaching private memory stays an owner-only step on the
Crew Members page.

---

## 3. Kiro Crew API / functions used

| Purpose                        | 0.9.0 symbol                                                       |
|--------------------------------|--------------------------------------------------------------------|
| config lock (held across all)  | `dashboard.handlers.agents._get_config_lock()`                     |
| fresh registry snapshot        | `config.loader.KiroCrewConfig.load()`                              |
| member crew record             | `config.sections.KiroCrewAgentConfig(... source="kirocrew" ...)`   |
| owner member create            | `memory_stores.persist_member_config(cfg, name, create=True)`      |
| known-crews filter (team write)| `dashboard.handlers.members._member_name_is_addressable`           |
| list teams                     | `crew_teams.read_teams()`                                          |
| create team                    | `crew_teams.create_team(name, members, known=…)`                   |
| add/remove members             | `crew_teams.update_team(id, add=…, remove=…, known=…)`             |
| delete team                    | `crew_teams.delete_team(id)`                                       |
| red-tile ghost avatar          | `backend.ghost_avatar.ghost_avatar_with_tile(name, "#de2121")`     |

All reached in-process; no HTTP; no owner-route call from the app page.

---

## 4. Files changed

This change is one commit **on top of** the Oct-1 WIP commit (§8). Relative to
that WIP:

- `backend/crewmates.py` — **new.** The 0.9.0 integration: `CrewmateGateway`
  (injected deps), `live_gateway()` (best-effort real bundle), `register_members`
  (owner rows with triggers + star + avatar at create), `ensure_team`
  (adopt/create), `remove_from_team`, `hold_config_lock`.
- `backend/team_service.py` — added `member_specs_for_team` (members only, with
  red-tile avatar + team.yml triggers + resolved star), `team_display_name`,
  `all_member_names`, `get_crew_team_id` / `set_crew_team_id`,
  `_installed_agent_description`, `_manifest_member_triggers`. The WIP's
  `apply_team_crew_fields` / `set_member_star` / `record_with_live_stars` are
  kept and reused (the restore step runs inside the orchestrator's lock).
- `backend/routes.py` — replaced the broken sync path (`_sync_crews`,
  `_apply_avatars`) with `_register_crewmates`; wired it into install / sub-team
  / enable / uninstall; added `handle_repair` + the `POST /teams/repair` route;
  `POST /teams/reapply` kept as an alias of Repair; the WIP's `handle_star` +
  `POST /teams/star` kept.
- `ui/index.mjs` — the per-member **star button** kept; the WIP's "Re-apply crew
  settings" button replaced by a single **Repair** button on each team card.
- `tests/test_crewmates.py` — **new**, 16 tests (fakes only).
- `tests/test_crew_fields.py` — the WIP's tests, unchanged and still green.

---

## 5. Test results

`pytest -q tests/` in the worktree (gateway venv, Python 3.14):
**107 passed** (91 pre-existing incl. the Oct-1 WIP's `test_crew_fields.py` + 16
new). The new tests cover: owner-source row
creation, idempotent re-register, parked-member skip, team create, adopt
(case-insensitive "sopra"), stored-id precedence, remove-and-delete-when-empty,
adopted-team-preserved, Repair register + idempotent + adopt, sub-team-disable
removal, uninstall team-delete, missing-gateway graceful degrade, and
helpers-excluded + avatar/triggers carried. All gateway touch points are
injected fakes — **no test writes a live `config.json` or crew-teams document.**
`live_gateway()` was additionally exercised against the real 0.9.0 modules to
confirm the record shape and callables resolve.

---

## 6. What Maintainer does after the gateway restart

1. **Restart the gateway so the new backend module loads.** The app backend is
   Python; a `.mjs`-only reload will not pick it up. On this editable checkout
   the dashboard Restart button and `kirocrew restart` no-op (signature guard),
   so restart with `kill -TERM <pid on 5476>` in Terminal and **verify the pid
   changed**: `lsof -nP -iTCP:5476 -sTCP:LISTEN`.
2. **Hard-reload the dashboard** (Cmd+Shift+R) so the UI picks up the Repair
   button.
3. **Open Team Hub → the Sopra card → click Repair.**
4. **Open the Crew Members page.** Expected after Repair:
   - **11 `sop-` members** present (the 11 team members), each with the **red
     tile** avatar, grouped under a **Sopra** team.
   - **No helpers** on the roster (the 23 helpers stay agent files; members call
     them as subagents).
   - If the user's hand-made **"sopra"** team was still there, it is **adopted**
     (not duplicated) and any non-sop member he put on it is preserved.
   - `sop-ba-business-analyst` and `sop-hub-orchestrator` (both kept by the
     prune) are each left as the row they already are AND added to the Sopra
     team. `sop-hub-orchestrator` IS a `team.yml` member (hub sub-team, 4
     helpers), and `routes.py` passes every live member to `ensure_team`, so it
     is treated exactly like `sop-ba-business-analyst` — the **11 expected
     members include it**.

The Repair status line reports how many members were registered and whether the
crew team was created / adopted / updated.

---

## 7. Could not be verified live

This was built and tested in a worktree with injected fakes + a bundle smoke
test; it was **not** run against the live gateway (no restart was permitted, and
the crew-teams document `~/.kiro/crew/crew-teams/teams.json` is masked from this
sandboxed process, so the adopt-"sopra" path could not be exercised end-to-end
here). The following need the user's post-restart run to confirm:

- That `persist_member_config` creates all 11 rows with `source="kirocrew"` on
  the real `config.json` and they **survive the next gateway start** (the whole
  point — the prune should now keep them).
- That the real `crew_teams` store **adopts** the user's existing "sopra" by
  case-insensitive name rather than creating a second team (the fake proves the
  logic; the live document was unreadable from here).
- That the red-tile avatar renders as expected on the Crew Members page.
- The ref-count behaviour on a real sub-team disable with members shared across
  sub-teams (unit-tested with the record's `live` flags; the live liveness
  recompute is `team_service`'s existing, unchanged path).

---

## 8. Merge with the Oct-1 stars / triggers feature

the user's own Oct-1 session ("Reading GitHub Project Issues") had added, in the
same three files, a separate feature: **team.yml triggers on members, member
stars kept across disable/enable, a per-member star button, a "Re-apply crew
settings" button, `POST /teams/star`, `POST /teams/reapply`, and
`tests/test_crew_fields.py`.** It is already live in
`~/.kiro/crew/apps/team-hub`, so it was kept, not dropped.

That WIP was committed **unedited** on `master` as its own commit
(`feat(team-hub): team.yml triggers + member stars + re-apply (from Oct 1
session "Reading GitHub Project Issues")`), then this change was **rebased onto
it** and the two features integrated:

- **Triggers + star set at CREATE time.** The WIP wrote triggers/stars *after*
  the agent sync via `apply_team_crew_fields`. This change instead sets
  `triggers` (team.yml, members only) and `starred` (the saved star, else the
  team.yml `starred` default) **on the `KiroCrewAgentConfig` at create time**,
  through `persist_member_config` — the same whole-row owner create that already
  carried the avatar. So a member row is written complete and prune-safe in one
  owner write, with no `config.json` hand-edit to add a member.
- **Saved stars restored on enable / Repair; hand-edited triggers kept.** For a
  row that already exists, `_register_crewmates` runs `apply_team_crew_fields`
  **inside the same config lock** it already holds. That function edits only the
  existing owner row's `starred` / `triggers` fields (never its `source`), so it
  restores a star saved while a member was parked and re-writes team.yml triggers
  the user has not changed — a user's hand-edited triggers stay theirs. No
  sync-shape row is produced.
- **One button: Repair.** The WIP's "Re-apply crew settings" button was removed;
  **Repair** now does everything Re-apply did (triggers/stars) *plus*
  re-registering missing members and the Kiro Crew team. `POST /teams/reapply`
  is kept as a thin **alias** of the repair route (`handle_reapply =
  handle_repair`) so any caller still posting to it keeps working. The
  per-member **star button** and `POST /teams/star` are kept as-is.
- **Dropped the sync-dependent path.** The WIP's `_sync_crews` (which looked up
  `agents._sync_agents_core` / ran a request-stub `_do_agents_sync`) and its
  `_apply_avatars` post-sync avatar write are **gone**: `_sync_agents_core` does
  not exist in 0.9.0, and the sync it would run only re-creates the
  `source=package` prune-bait rows this design replaces. `trigger_sync` and
  `apply_team_avatars` remain in `team_service` (unused by the live path, kept
  so `test_crew_fields.py` and any avatar-pin test still import cleanly), but the
  avatar is now pinned at create time, not by a post-sync write.

**Result:** both features coexist on one owner-created, prune-safe row set.
Full suite **107 passed** (91 pre-existing incl. the WIP's `test_crew_fields.py`
+ 16 new in `test_crewmates.py`, two of which pin star-and-triggers-at-create and
the crew-fields restore step).

---

## 9. WIP overlap note (resolved)

The overlap flagged in the first round is now **resolved by the merge in §8**:
the WIP is committed on `master` first, this change is rebased on top, and the
star/trigger application was moved onto the owner rows this change creates
(set at create time + restored on Repair), replacing the WIP's sync + hand-write
path. The byte-copy into `~/.kiro/crew/apps/team-hub` carries the merged files.
