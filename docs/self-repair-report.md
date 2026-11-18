# Team Hub self-repair after a Kiro Crew upgrade

**Status:** built on branch `feat/self-repair-0.9.0`, fast-forwarded to `master`.
**Scope:** Team Hub notices, on every gateway start, that a Kiro Crew upgrade
pruned a team's crew rows, and heals itself — re-registering the members and the
Kiro Crew team exactly as the **Repair** button does — so Maintainer never has to
re-enable members by hand after an upgrade. When the version is unchanged a
missing member is treated as a deliberate removal: no auto-repair, just a banner.

This builds on round 5 (`docs/kiro-crew-teams-report.md`): the Repair path
(`backend/crewmates.py` `register_members` / `ensure_team`, `routes._register_crewmates`,
owner rows via `persist_member_config` with `source="kirocrew"`, one Kiro Crew
team per Team Hub team, adopt-by-name, saved stars, team.yml triggers).

---

## 1. Why this is needed (verified)

Kiro Crew 0.9.0 ships a one-time startup migration
(`src/kiro_crew/crewmate_prune_migration.py`, source
`/home/example/repos/third-party/KiroCrew`, read-only) that removes the
`source=package` crew rows an older agent sync wrote and the owner never chatted
with. It removed 32 of the user's 34 `sop-` members. Its marker is already at `v3`
(`crewmate_prune_v3_migrated.json`, after `crewmate_prune_migrated.json` and
`crewmate_prune_v2_migrated.json`): the module re-runs a widened pass under a new
marker name, so **a future upgrade can prune again**. Round 5 made the member
rows `source="kirocrew"` (owner origin), which this exact pass keeps — but
"keeps today's shape" is not "keeps forever", and the brief's requirement is that
Team Hub repair itself if a later pass removes rows anyway.

---

## 2. Design as built

New module **`backend/self_repair.py`**. One `on_startup` hook, a settle-ordered
background check, a pure decision function, a persistent version/results store,
and an in-process notification path. The read side feeds `GET /teams`; the UI
renders a banner and a "last checked" line.

### 2a. The check runs AFTER the prune pass settles — never races it

This is the load-bearing ordering decision, so it is spelled out against source.

**How the prune pass is scheduled (0.9.0 source):**

- `dashboard/server.py` `_register_crewmate_prune_gate(app, state)` **clears**
  `DashboardState.crewmate_prune_settled` **before** `_start_site` binds the
  listener, and installs a middleware that holds every mutating `/api/*` request
  (and all of `/api/members`) until the event is set.
- `dashboard/server.py` `_kick_crewmate_prune(state)` kicks
  `prune_synced_crewmates` as a **tracked background task right after the bind**,
  on a worker thread, and sets `crewmate_prune_settled` in its `finally` — "so
  the hold is the pass alone and readiness is not gated by it".
- `dashboard/server.py` `await_crewmate_prune_settled(state, *, before=…)` is the
  wait the gateway's own **non-HTTP** writers (channel resume, cron dispatch, the
  subagent pump) call before they start, and it "returns only once
  `crewmate_prune_settled` is set, which the pass does in `finally` after it has
  RETURNED — so no writer ever runs beside a pass that can still delete".
- `dashboard/state.py` constructs the event **already set**
  (`self.crewmate_prune_settled = asyncio.Event(); …set()`); only the gate clears
  it while a prune is pending.

**What Team Hub does.** Team Hub is an **in-gateway** app — its manifest declares
`backend.hooks.routes` (an in-gateway route module), not `backend.entryPoint` (a
spawned subprocess). Confirmed by the manifest and by
`apps/builtins/ops_mission_control/backend/notify_out.py`, which documents that a
`backend.routes` app has no `.app_secret` and runs in the gateway process. So its
route handlers and lifecycle hooks receive the gateway's own aiohttp Application
and reach `DashboardState` directly:

- route handler: `request.app["state"]` (the shape every `dashboard/handlers/*`
  uses);
- lifecycle hook: `ctx.http_app["state"]`. `AppContext.http_app` is populated
  **only** for an app that declares a `routes` hook (`apps/context.py`), which
  Team Hub does.

The new hook `backend.self_repair:on_startup` is declared in `app.json` under
`backend.hooks.on_startup`. It is invoked by `apps/lifecycle.py`
`LifecycleDispatcher.dispatch_startup` at boot (and `dispatch_enable` on enable).
**The hook returns fast**: it only spawns a detached task anchored on
`ctx.http_app` and returns. It does **not** await the prune inline, because
`apps/lifecycle.py` bounds an async startup hook at `_HOOK_TIMEOUT_SEC = 30.0`
and the prune has its own 60 s gate budget — an inline wait could blow the hook
deadline and be reported degraded. The detached task has no such deadline (it is
the documented "retained startup task" pattern).

The detached task **awaits `state.crewmate_prune_settled` directly** (via
`_settle_awaitable`), which is exactly the event the gateway's own non-HTTP
writers wait for, then runs the check. Three cases, all correct:

| Situation | Event state | Behaviour |
|---|---|---|
| Gate armed, pass still running | cleared | we wait; the pass sets it; we run after |
| Gate armed, pass already settled | set | we run at once |
| No gate armed (dashboard build with no prune, bare host, state w/o the attr) | set (constructor default) / absent | we run at once — there is no prune to order against |

I used the raw event rather than the gateway's `await_crewmate_prune_settled`
because that helper is a private server function **and** it arms
`crewmate_prune_abandon` on timeout — driving the pass's abandon flag is the
gateway's business, not an app's. Waiting on the event has the identical settle
semantics without that side effect. A belt-and-braces `asyncio.wait_for`
(`_SETTLE_WAIT_CAP_S = 180.0`) means a wedged event can never pin the task
forever; on timeout the check is skipped for that start (the banner path still
covers it when the page is next opened) and the stored version is **not**
advanced.

### 2b. Reading and storing the Kiro Crew version

`running_version` reads `kiro_crew.__version__`. Per `src/kiro_crew/__init__.py`,
that attribute is the single value **every reader imports** — the About page, the
status/health routes, `kirocrew --version`, the governance floor — and it already
folds in a packaged `BUILD_VERSION` stamp at import time. So reading the attribute
gives the same version string the rest of the gateway reports; Team Hub does not
re-implement the stamp logic. `""` if it cannot be read.

The last-seen version and the per-team check/repair results are stored in the
**app data dir**, `self_repair_state.json` (never under the Kiro Crew config
tree). The data dir is resolved exactly as `routes._paths` resolves it
(`TeamPaths.resolve`, honouring the gateway-provided data dir on `ctx`).

### 2c. The decision (`decide`, pure)

Per the brief, from three facts — `first_run` (no stored version), `version_changed`,
and the team's `TeamDrift`:

| Case | Action | Repair? | Notify? | Banner? |
|---|---|---|---|---|
| **First run** (no stored version) | store version | no | no | yes, if drift |
| **Upgrade + missing** (version differs & members missing) | repair | **yes** | **yes** | yes |
| **Same version + missing** | — | no | no | yes |
| **No missing members** | store version | no | no | banner only if team-drift |

`decide` is a pure function over plain dataclasses, so every branch is unit-tested
with no gateway and no event loop. Team-only drift (a member present in the
registry but off the crew team) is shown in the banner and fixed by Repair, but
never triggers an auto-repair on its own — it is not the prune symptom.

### 2d. Drift detection (`detect_drift`)

Compares a team's **live** members (from the install record; parked members are
intentionally ignored) against:
- the crewmate registry (`config.json` `agents` keys) → `missing_members` (the
  prune symptom), and
- the stored Kiro Crew team's membership (`crew_teams.read_teams`, matched by the
  id in the install record) → `team_drift`.

A member missing from the registry is reported only as `missing_members`, never
also as `team_drift` — it cannot be on a team before it is registered, so
double-counting it would overstate the repair.

### 2e. Auto-repair reuses the Repair button's exact path

When the decision says repair, the detached task calls
`routes._register_crewmates(ctx, code)` — the **same idempotent function the
Repair button and every lifecycle event already call** (round 5). It registers
only missing members (owner rows with triggers + star + avatar at create),
restores saved stars / team.yml triggers, and adopts-or-creates the Kiro Crew
team. Nothing new touches the roster; the self-repair layer only decides *when*
to run that path automatically.

### 2f. Notification path

Team Hub is in-gateway with **no `.app_secret`**, so the HTTP producer endpoint
`POST /api/notifications/push` is unreachable (documented in
`ops_mission_control/backend/notify_out.py`). The push therefore goes
**in-process** through `state.notification_bus`, replicating the two guards the
HTTP handler (`dashboard/handlers/notifications_push.py`) owns:

1. the channel must be **declared in the manifest** — `app.json` now declares
   `notifications.channels: [{id: "self-repair", …}]` and the `notification`
   event permission; and
2. the shared per-app rate limiter (`state.notification_rate_limiter`) is
   consumed, so Team Hub gains no unthrottled notification path.

One note per upgrade-repair:
`"Team Hub restored N Sopra members after the Kiro Crew upgrade to X."`, grouped
by the channel key, linking to `/teams`. If no bus is available in the running
process (a non-gateway process, or the bus is absent) the push is a quiet
`False` and the result is still recorded in `self_repair_state.json`, where the
Team Hub page shows it on next open — satisfying the brief's fallback.

### 2g. `GET /teams` additions

`routes.handle_teams_list` now merges the self-repair view: each team carries a
`self_repair` object (`missing_members`, `team_drift`, `show_banner`, `checked_at`,
`action`, and `auto_repair` when one ran) and the response carries the top-level
`kirocrew_version` Team Hub last saw. The merge is wrapped so a missing/unreadable
state file degrades to no banner and never fails the listing.

### 2h. UI

`ui/index.mjs` renders, on each team card: a **warn banner** "N members missing
from the crew list (names) — click Repair to restore." when `show_banner` and
there are missing members (or an off-team drift banner otherwise); an **ok
banner** "Auto-repaired after the Kiro Crew upgrade to X." when an auto-repair
ran; and a muted **"Last checked …"** line with the action. The existing
**Repair** button is unchanged — it remains how Maintainer fixes today's install and
how he fixes a same-version banner.

### 2i. Failures never block the backend (brief §6)

Every layer is guarded:
- `on_startup` catches everything (a failed enable/boot must not fail);
- the detached task catches everything;
- `run_check` has an outer `try/except` (returns `{"ran": False, "error": …}`)
  **and** a per-team `try/except` (one team's failure does not sink the others);
- the version is advanced only after a per-team result is recorded, so a crash
  mid-run never moves the stored version past an un-run check;
- `notify` and the repair call are each independently guarded.

---

## 3. Kiro Crew API / facts used (all 0.9.0 source)

| Purpose | 0.9.0 symbol / fact |
|---|---|
| Running version (+ BUILD_VERSION stamp) | `kiro_crew.__version__` |
| Prune settle signal | `DashboardState.crewmate_prune_settled` (cleared pre-bind, set in the pass `finally`; default-set) |
| Prune scheduling | `server._register_crewmate_prune_gate` / `_kick_crewmate_prune` / `await_crewmate_prune_settled` |
| In-gateway reach to state | route `request.app["state"]`; hook `ctx.http_app["state"]` (`apps/context.py`) |
| on_startup dispatch + 30 s bound | `apps/lifecycle.py` `LifecycleDispatcher`, `_HOOK_TIMEOUT_SEC` |
| Registry snapshot | `config.loader.KiroCrewConfig.load().agents` |
| Crew-team membership | `crew_teams.read_teams()` |
| Notification bus + guards | `state.notification_bus`, `state.notification_rate_limiter`, manifest `notifications.channels` |
| Idempotent repair (reused) | `routes._register_crewmates` → `crewmates.register_members` / `ensure_team` |

---

## 4. Files changed

- `backend/self_repair.py` — **new.** `SelfRepairGateway` (injected deps),
  `live_gateway(state)` (real bundle from `DashboardState`), version read/store,
  `detect_drift`, `TeamDrift`, pure `decide` + `RepairDecision`, `check_team`,
  `run_check` (awaits settle, per-team, stores version last), in-process
  `_live_notify`, the settle-ordered `on_startup` hook, and `self_repair_view`
  for `GET /teams`.
- `backend/routes.py` — `handle_teams_list` merges the self-repair view +
  `kirocrew_version`; `self_repair` added to the imports.
- `app.json` — `backend.hooks.on_startup = "backend.self_repair:on_startup"`;
  `permissions.events += ["notification"]`; `notifications.channels` with the
  `self-repair` channel.
- `ui/index.mjs` — per-card self-repair banner + auto-repaired banner +
  "Last checked" line.
- `tests/test_self_repair.py` — **new**, 22 tests.

---

## 5. Test results

`pytest -q tests/` in the worktree (gateway venv,
`/home/example/repos/third-party/KiroCrew/.venv/bin/python3.14`):
**129 passed** — the 107 pre-existing plus 22 new in `test_self_repair.py`. The
new tests cover exactly the cases the brief requires, each with injected fakes
(no live `config.json`, no crew-teams document, no real `~/.kiro`):

- **upgrade + missing → repaired + notified + version stored** — the repair runs,
  one notification naming the count and the new version is pushed, and the stored
  version advances;
- **same version + missing → banner only, NO re-add** — the repair is never
  called, no notification, banner shown;
- **first run → store version, banner only, NO auto-repair** — repair never
  called, version stored so the next start is not a first run;
- **check failure → backend still loads** — a registry read that raises is
  swallowed and `run_check` still returns; a top-level failure is also caught;
- **ordering vs the prune pass** — a fake settle signal, held clear, proves the
  registry is read **only after** the signal fires; a never-firing signal times
  out and skips the check without raising and without advancing the version;
- plus every `decide` branch, `detect_drift` (missing vs team-drift, no
  double-count, parked ignored), state round-trip/garbage tolerance, the
  `GET /teams` merge, and the `on_startup` wiring (returns fast, spawns exactly
  one anchored detached task, degrades without raising on a missing/unusable
  context).

---

## 6. What Maintainer sees

**Today (this install, first run after the fix lands):** on the first gateway
start with the new backend, there is no stored version yet, so the check stores
the running version and shows the **"N members missing from the crew list"**
banner on the Sopra card with the Repair button — it does **not** auto-repair.
Maintainer clicks **Repair** himself (as he does today), which restores the 11 `sop-`
members and the Sopra team.

**After a future Kiro Crew upgrade that prunes again:** the stored version now
differs from the running one and members are missing, so the check **auto-repairs**
— same effect as clicking Repair — and he gets one dashboard notification:
*"Team Hub restored N Sopra members after the Kiro Crew upgrade to X."* The card
shows an "Auto-repaired after the Kiro Crew upgrade to X" line and a "Last
checked …" line.

**If he removes a member on purpose (no upgrade):** the version is unchanged, so
the member is **not** re-added; the card shows the banner so he can Repair if the
removal was accidental, but nothing happens behind his back.

**To load the new backend:** the self-repair logic is Python in the app backend,
so it loads on a real pid-changing gateway restart (an in-gateway app's module is
loaded at enable/boot). The UI banner loads on a hard page reload.

---

## 7. What could not be verified live

Built and tested in a worktree with injected fakes; **not** run against the live
gateway (no restart was permitted, and the live `config.json` / crew-teams
document are masked from this sandboxed process). The following need the user's
post-restart run to confirm end to end:

- that `on_startup` fires at boot for the enabled Team Hub app and the detached
  task's wait on `crewmate_prune_settled` resolves after the real prune pass
  (the fake proves the ordering; the live event was not exercised here);
- that `ctx.http_app["state"]` on this build exposes `crewmate_prune_settled`,
  `notification_bus` and `notification_rate_limiter` under those exact names (read
  from 0.9.0 source; a running-build check is `grep` on
  `DashboardState.__init__` in the live tree);
- that the in-process notification actually renders in the dashboard bell on the
  `team-hub.self-repair` channel (the manifest now declares it; the bus path is
  the same one `ops-mission-control` uses, but was not fired live);
- that a genuine future prune (a new marker name) removes the owner rows at all —
  round 5's rows are `source="kirocrew"`, which the **current** pass keeps, so the
  auto-repair only triggers if a later, wider pass changes that. The logic is
  correct either way: no prune → no drift → nothing to do.

---

## 8. Constraints honoured

- Worktree `feat/self-repair-0.9.0` off `master`, committed on the branch, master
  fast-forwarded, worktree removed. No push, no gateway restart, no `config.json`
  hand-edits, no Kiro Crew source edits (the KiroCrew tree was read-only).
- Existing suite green (107) plus the new tests (22) → **129 passed**.
- Changed runtime files (`backend/self_repair.py`, `backend/routes.py`,
  `app.json`, `ui/index.mjs`) copied **byte-identical** into
  `~/.kiro/crew/apps/team-hub`, verified with `cmp` (see §9).

---

## 9. Install copy verification

The four changed runtime files were copied into `~/.kiro/crew/apps/team-hub` and
each confirmed byte-identical with `cmp`:

```
cmp backend/self_repair.py ~/.kiro/crew/apps/team-hub/backend/self_repair.py   # identical
cmp backend/routes.py      ~/.kiro/crew/apps/team-hub/backend/routes.py        # identical
cmp app.json               ~/.kiro/crew/apps/team-hub/app.json                 # identical
cmp ui/index.mjs           ~/.kiro/crew/apps/team-hub/ui/index.mjs             # identical
```

`tests/test_self_repair.py` is a repo artifact and is deliberately **not** copied
into the installed app tree (the installed app ships no tests).
