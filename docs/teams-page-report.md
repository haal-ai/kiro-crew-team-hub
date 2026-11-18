# Backbone AI app — Teams page (round 2)

Replaces the per-repo **Packs** install with the round-2 **Teams** model: Backbone
specialists are GLOBAL Kiro Crew crew members, delivered one-git-repo-per-team,
installed in a user-chosen order with collision refusal and per team / per
sub-team lifecycle. This is the implementation + test report for the app item.

Scope note: this item builds and tests the app against **small fixture team
repos** generated inside the app repo. The live install of the real
`crew-team-sopra` (produced by a parallel worker) happens in the **next round
with Maintainer** — the exact steps are in §7.

Design authority: where this report and
[`team-lifecycle.md`](./team-lifecycle.md) agree, that doc is the source for the
mechanism; where the conductor's **FORMAT v1** differs, FORMAT v1 wins (it is the
format the generator worker emits). The pilot
([`../../backbone-ai/docs/crew-members/pilot-report.md`](../../backbone-ai/docs/crew-members/pilot-report.md))
proved the member/token mechanics; this report builds the app around them.

Target: `kirocrew 0.8.0`, `kiro-cli 2.26.1`. App repo
`backbone-ai-app` branch `master`. Gateway venv for backend checks:
`/home/example/repos/third-party/KiroCrew/.venv/bin/python3.14`.

---

## 1. What changed

| File | Change |
|---|---|
| `backend/team_service.py` | **NEW** — all team logic (sources, validate, collision, atomic install + rollback, ref-counted lifecycle, uninstall, sync hint). Every real path injectable via `TeamPaths`. |
| `backend/routes.py` | **Rewritten** — Teams endpoints + in-process sync; **Packs install routes removed**; Runs endpoints kept. |
| `ui/index.mjs` | **Teams** tab replaces **Packs**; **Workflow Runs** kept. |
| `app.json` | `ui.pages[].id/route/iconUrl` `packs`→`teams`; description updated. |
| `ui/assets/teams.svg` | **NEW** icon (users glyph, same stroke style). |
| `tests/test_team_service.py` | **NEW** — 23 tests (fixtures generated in a gitignored dir, not `tmp_path`). |
| `.gitignore` | ignores `/.team-test-scratch`. |

`backend/pack_service.py` and its unit tests are **left in place** (dead to the
UI now that no route calls them; harmless). The item says remove the Packs tab +
its install routes, not delete the pack code — the backbone-ai pack scripts are
removed by a later item.

The engine-import ban still holds: `team_service.py` imports no engine module and
never writes `~/.kiro/crew/config.json`.

---

## 2. Backend API (`/api/apps/backbone-ai`)

| Method / path | Body | Returns |
|---|---|---|
| `GET /teams/sources` | — | `{sources:[{location,kind}]}` ordered |
| `POST /teams/sources` | `{location, kind?}` | `{ok, sources}` (idempotent; kind auto-detected: git URL vs path) |
| `DELETE /teams/sources` | `{location}` | `{ok, sources}` |
| `POST /teams/sources/reorder` | `{order:[location,…]}` | `{ok, sources}` |
| `POST /teams/validate` | — | `{sources:[{location,code,members,valid,errors?,collisions?}]}` dry run |
| `POST /teams/install` | `{selections?}` | `{ok, results:[…], sync}` ordered atomic install |
| `GET /teams` | — | the install record `{teams:{…}}` |
| `POST /teams/subteam` | `{code,subteam,enabled}` | `{ok,…,sync}` |
| `POST /teams/enable` | `{code,enabled}` | `{ok,…,sync}` |
| `POST /teams/uninstall` | `{code,purge_payload?}` | `{ok, private_memory_archived:[…], sync}` |
| `GET /runs`, `GET /runs/detail` | — | unchanged read-only run view |

`selections` is `{<code>:{subteams:[…]?, private_memory:{<name>:bool}?}}`.

### 2.1 Sources (item 1)
Ordered list persisted at `<data_dir>/team_sources.json`. `add_source` dedupes by
location; `reorder_sources` applies the given order and appends anything not
mentioned. Fetch into `<data_dir>/staging/<safe-stem>`:
- **git URL** → `git clone --depth 1 <url>` run with the user's normal git
  environment (ambient credentials), so **internal** repos clone iff the gateway
  user has git access; a credential-stripped clone would fail on internal repos.
  A non-zero clone exits with a clear message naming the credential requirement.
- **local path** → `copytree` ignoring `.git`.

The subprocess runner is injected (`runner=`) so tests never shell out to git.

### 2.2 Validation against FORMAT v1 (item 2)
`validate_manifest` returns a list of human-readable errors (empty == valid):
1. name grammar `^[a-z]{2,3}-[a-z]{2,3}-[a-z0-9]+(-[a-z0-9]+)*$`, ≤63 chars;
2. segment 1 == `team.yml:code`;
3. home sub-team (segment 2) declared in `subteams`, and present in the member's
   own `subteams` list; every listed sub-team declared;
4. no duplicate names within the repo;
5. every referenced agent `file` exists **and its JSON `name` == the manifest
   name** (a mismatch is the silent-fallback-to-all-tools trap from the pilot);
6. every `delegates_to` target resolves to a member/helper of the same repo.

### 2.3 Collision pre-check (item 3)
`collision_check` runs **before any write**, in the user's order, comparing the
repo's member/helper names against:
- (a) the **app install record** (every team, enabled or disabled);
- (b) **`config.json` crew keys** (`agents.*`) — **read only, never written**;
- (c) the **declared `name`** of every `~/.kiro/agents/*.json` (what kiro-cli and
  the sync key on — checked on the JSON `name`, not the filename stem);
- (d) **earlier repos in the same queued batch**;
- (e) the repo's **team `code`** against codes already installed or earlier in the
  batch.

Any hit → that repo is refused **entirely** with a message naming the colliding
names and where each collides; later clean repos still install.

### 2.4 Atomic install + rollback (item 4)
`install_team` writes, in order: payload (`skills/ rules/ hooks/ prompts/ team.yml`)
→ `~/.kiro/teams/<code>/`; each agent spec with the three placeholder tokens
substituted (`__TEAM_ROOT__`, `__AGENT_FILE__`, `__AGENT_NAME__`) to
`~/.kiro/agents/<code>-<name>.json` **when live** or `…/<code>/parked/agents/` when
not; helpers get `triggers:""` forced; then the install-record entry. **Any
exception rolls back every file and directory this team wrote** and re-raises as a
`TeamError`. `install_batch` runs the ordered list, reserving each installed
repo's names/code so later repos collision-check against them, then triggers one
sync. `selections[code].subteams` installs only chosen sub-teams (others parked).

### 2.5 Lifecycle with reference counting (item 5)
Liveness rule: a member is **live ⇔ `team.enabled AND any(enabled sub ∈ member.subteams)`**.
- `set_subteam_enabled` flips one sub-team then re-parks/restores each member to
  match — a member in two sub-teams stays live while either is enabled.
- `set_team_enabled` parks/restores the whole team.
- `uninstall_team` deletes live + parked specs and the record entry, triggers
  sync, and (only with `purge_payload=true`, the explicit confirm) removes
  `~/.kiro/teams/<code>/`. Archived private-memory stores are **left alone**; the
  response lists members whose private memory is archived so the UI can warn.

Park/restore is `~/.kiro/agents/<name>.json` ↔ `~/.kiro/teams/<code>/parked/agents/<name>.json`.

### 2.6 Injectable paths (item 8)
`TeamPaths(agents_home, teams_home, config_path, data_dir)` with
`TeamPaths.resolve(config)` honouring, in order, `config[...]` →
`AGENTS_HOME`/`TEAMS_HOME`/`CONFIG_PATH`/`APP_DATA_DIR` env → real `~/.kiro`
defaults. Tests pass a scratch root so **nothing touches the real `~/.kiro`**.

---

## 3. Sync — what is possible in-process (item 6)

**Finding (0.8.0 source):** the crew records in `config.json` are written **only**
by `POST /api/agents/sync` → `dashboard.handlers.agents._do_agents_sync`, and that
handler is called from **nowhere else** — no boot hook, no timer, no websocket.
Dropping agent specs on disk does **not** create crew records by itself; a sync
must fire. `_do_agents_sync` does `list_agents()` discovery + a locked
`config.json` read-modify-write; it does **not** read the request body.

**What the app does.** `routes._sync_crews(ctx)` runs the sync in-process after
every lifecycle change, trying in order:
1. a request-free `*_core` symbol (future KiroCrew builds may expose one);
2. **this build's path**: call `_do_agents_sync` under `_get_config_lock()` with a
   minimal request stub. The app backend runs **in-process, un-sandboxed, with
   gateway privilege**, so invoking the handler core directly is legitimate — the
   `_require_owner` gate on the HTTP route is an auth concern for external callers,
   not a privilege the in-gateway backend lacks;
3. on any failure, return `team_service.trigger_sync`'s **hint**:
   *"Open the Crew Members page to refresh the roster."*

So in the normal case the app refreshes crews with **no user action and no gateway
restart**; if the private symbols ever move, the hint keeps the UX correct. This
in-process invocation is **verified by source-shape only** on the Sep-18 clone
(the symbols exist and the gate is on the route, not the core) — it must be
confirmed live against the running 0.8.0 gateway (§7), because the clone may lag
the running build.

---

## 4. Private memory (item 7)

**Finding (0.8.0 source):** private memory is opt-in per member via
`PUT /api/agents/{name}` with `provision_memory:true` →
`require_member_memory_creation(name)`, which calls
`require_private_memory_execution(session_key=member_thread_session_alias(slug))`.
That is a **session-bound owner check** plus the
`memory.private_provisioning_enabled` config gate — it is tied to an owner
*session*, not merely to being in-process. So an app backend handler, which has no
owner member session, **cannot reliably provision private memory in-process** in
this build. (A new store is also immutable once set — a later rebind returns
`409 private_memory_immutable`.)

**What the app does.** The install record carries each member's `private_memory`
intent (`recommended` pre-checks the box in the UI). On install the record stores
the chosen flag, but the app does **not** attempt the owner-gated provisioning
itself. The UI tells the user the exact Crew Members step to switch it on. On
**disable/uninstall** of a member whose record has `private_memory:true`, the
response's `private_memory_archived` list drives a **warning** that the store is
archived (team-lifecycle.md §3) and that **re-attach is not automatic** — a
re-enable brings the crew back on shared `default` memory; re-binding the archived
v2 store needs the Crew Members UI. This is the one behaviour most worth
confirming live (§7).

---

## 5. UI (`ui/index.mjs`)

Default-export React component, same tab shell + imperative-DOM renderers as
before. **Teams** replaces **Packs**; **Workflow Runs** unchanged.

Teams tab:
- **Sources** — add (path or git URL), an ordered list with **↑/↓ reorder** and
  **✕ remove**, each row showing its validation chip (valid `code (N members)` /
  invalid with an expandable issue list). **Validate all** (dry run) and **Install
  in order** buttons.
- **Install result** — one chip per repo: installed / refused-collision (names
  listed) / invalid / error; plus the sync hint when auto-sync was unavailable.
- **Installed teams** — per team: name/code/version, an **enabled** toggle, a
  per-**sub-team** toggle row, a member list (role · sub-teams · `private-mem` ·
  `parked`), and **Uninstall** with a confirm dialog (warns about private-memory
  archival) + an "also purge payload" checkbox.

`node --check ui/index.mjs` → OK (app repo and installed copy).

---

## 6. Test evidence

`tests/test_team_service.py` — fixtures are generated inside the app repo under a
gitignored `.team-test-scratch/` via `tempfile.mkdtemp(dir=…)` (NOT `tmp_path`,
whose basetemp lands under the sandbox-refused `~/.kiro/crew/scratch`); all
`~/.kiro` paths are redirected into the scratch dir through `TeamPaths`.

```
$ .venv/bin/python3.14 -m pytest -q tests/test_team_service.py
23 passed

$ .venv/bin/python3.14 -m pytest -q           # whole app suite
42 passed            # 23 new + 19 pre-existing (pack/config/local-install) — no regressions
```

Coverage of the item's required matrix:

| Required case | Test |
|---|---|
| valid install of two teams | `test_valid_install_two_teams` |
| collision with an existing `~/.kiro/agents` name | `test_collision_with_existing_agents_dir` |
| collision between two queued repos (first installs, second refused, files untouched) | `test_collision_between_two_queued_repos`, `test_later_clean_repo_still_installs` |
| same team code twice | `test_same_team_code_twice` |
| bad grammar / undeclared sub-team / home mismatch | `test_bad_grammar`, `test_undeclared_subteam`, `test_home_mismatch`, `test_code_segment_mismatch` |
| rollback on a mid-install failure | `test_rollback_on_mid_install_failure` |
| sub-team disable: member in two sub-teams stays live, in one is parked | `test_subteam_disable_refcount` |
| team disable/enable | `test_team_disable_enable` |
| uninstall leaves other teams untouched | `test_uninstall_leaves_other_team_untouched` |
| token substitution correct | `test_token_substitution` |
| (extra) helper triggers forced empty | `test_helper_triggers_forced_empty` |
| (extra) missing file / JSON-name mismatch / bad delegate / dup name | `test_missing_agent_file`, `test_json_name_mismatch`, `test_bad_delegate`, `test_duplicate_name_in_repo` |
| (extra) install only selected sub-teams | `test_install_only_selected_subteams` |
| (extra) uninstall reports archived private memory | `test_uninstall_reports_archived_private_memory` |
| (extra) source add/reorder/remove + kind detection | `test_source_add_reorder_remove` |

---

## 7. What still needs the live check with Maintainer (next round)

Everything in §§2–5 is unit-tested against fixtures with `~/.kiro` redirected.
What a unit test **cannot** exercise, because it needs the real gateway writing
the real `~/.kiro/agents` and running the real sync, and so must be done live:

1. **In-process sync actually writes crew records (§3).** After an install,
   confirm the installed members appear in **Crew Members** / `kiro-cli agent
   list` **without** opening the Crews page or restarting — i.e. `_sync_crews`'
   `_do_agents_sync`-under-lock path works on the running 0.8.0 build (the symbol
   names are from a Sep-18 clone and may have moved; the fallback hint covers the
   miss, but the goal is the no-touch refresh).
2. **`source=package` classification & resolution.** Confirm each installed
   `<code>-<name>.json` is classified `source=package, package=<code>` and that
   `kiro-cli chat --agent <name>` loads with exactly its mapped tools (no
   all-tools fallback) — the pilot proved this on an install *simulation*; this is
   the real install.
3. **Ordered install + collision refusal on real repos.** Queue the real
   `crew-team-sopra` plus a second team sharing a name; confirm the first installs
   and the second is refused with files untouched.
4. **Reference-counted lifecycle live.** Disable a sub-team with a member in two
   sub-teams (stays live) and one in a single sub-team (parked → crew record
   pruned on sync); re-enable restores; a whole-team disable parks all; uninstall
   leaves other teams' records + payloads intact.
5. **Private memory (§4).** Confirm the app backend genuinely cannot provision it
   in-process (owner-session gate), that the UI's Crew Members step switches it on,
   and the disable/uninstall → **archive** warning matches reality
   (`archive_member_memory_store`), including whether a re-enable can re-attach.
6. **Internal-repo git clone** uses the user's ambient credentials (a public repo
   clones unaided; an internal repo needs the gateway user's git auth).

Loading the new **backend** requires a **real gateway restart** (pid on :5476 must
change) — the agent **did not restart it**, per the hard rules. UI-only `.mjs`
changes hot-reload on a hard page reload. `app.json` changed (page id/route
`packs`→`teams`, new icon), so the app also needs a **disable → enable** cycle for
the manifest to reload. The changed files were copied byte-identical into
`~/.kiro/crew/apps/backbone-ai` (verified with `cmp`), so once Maintainer restarts +
re-enables, the installed app serves this version.
