# Backbone AI app — pack-install verification (Round 3)

**Scope:** verify the Backbone AI Kiro Crew app installs the right packs,
producing working Kiro agents, after the content repo's Round-2/3 transformation
(canonical intent files + Kiro projector + per-agent hook engine). Fix the app
where wrong.

- **App repo:** `/home/example/repos/personal/backbone.ai/backbone-ai-app`
  (base `5a86b42`). Installed copy kept byte-identical: `~/.kiro/crew/apps/backbone-ai/`.
- **Content repo:** `/home/example/repos/personal/backbone.ai/backbone-ai`
  `main` @ **`82afde1`** (Round 3 `round3-regressions-report.md` is committed on
  `main`, so the "wait for round 3" gate was satisfied — no wait needed).
- **Runtime:** kiro-cli **2.26.1**; test venv
  `/home/example/repos/third-party/KiroCrew/.venv/bin/python3.14`.
- All e2e installs ran through the app's OWN code path
  (`backend.pack_service.install_packs(...)`), into throwaway projects under
  `/home/example/repos/personal/backbone.ai/_pack-verify/` (cleaned up at the end).

---

## Result at a glance

| Check | Verdict |
| ----- | ------- |
| 1. Dependency closure matches `pack.yml` `requires` for all 17 packs | ✅ PASS (unit-tested) |
| 2. e2e install `core` / `sdlc` / `tech-react` (closure-only, validate, hooks, engine, steering, real run) | ✅ PASS |
| 2. e2e install `full` (all 34 agents) | ❌ **BLOCKED — content-repo bug** (raised as `question`) |
| 3. Re-install (update) is idempotent; "Install into" safety refusals hold | ✅ PASS |
| 4. UI pack-card counts match what is actually installed | ⚠️→✅ **was wrong, fixed in the app** |
| 5. Does the installer support a Copilot `.github/` target? | ✅ Yes (noted; not built) |

---

## 1. Dependency closure resolution (all 17 packs)

The app resolves a pack's install closure by shelling out to the content repo's
`scripts/pack_install_helper.py resolve` (BFS over `requires`; `full` →
`["full"]`; `core` always included). For **every** UI-listed pack the resolved
closure equals the transitive `requires` closure declared in `pack.yml`:

| Pack | `requires` (pack.yml) | Resolved closure (app) |
| ---- | --------------------- | ---------------------- |
| branding | core | branding, core |
| brownfield-archaeology | core | brownfield-archaeology, core |
| core | — | core |
| delivery | core, security | core, delivery, security |
| full | — | **full** (monolith sentinel) |
| integrations | core | core, integrations |
| modernization | core, spec, security | core, modernization, security, spec |
| sdlc | core, spec, security | core, sdlc, security, spec |
| security | core | core, security |
| spec | core | core, spec |
| tech-angular | core, delivery, security | core, delivery, security, tech-angular |
| tech-cloud | core, delivery, security | core, delivery, security, tech-cloud |
| tech-dotnet | core, delivery, security | core, delivery, security, tech-dotnet |
| tech-drupal | core, delivery, security | core, delivery, security, tech-drupal |
| tech-java | core, delivery, security | core, delivery, security, tech-java |
| tech-react | core, delivery, security | core, delivery, security, tech-react |
| tech-vue | core, delivery, security | core, delivery, security, tech-vue |

Note the transitive step is handled correctly: `tech-react` requires `delivery`,
which itself requires `security`, and `security` surfaces in the closure.

The app then sends **this closure** (not the bare pack name) to
`install-apm-bundle.sh --pack <closure>`.

**Unit test:** `tests/test_pack_resolution.py` asserts the above against the real
on-disk `packs/*/pack.yml` (`test_every_pack_closure_matches_requires`, plus
targeted tests for `full`, `sdlc`, and the `tech-react→delivery→security`
transitive case).

---

## 2. End-to-end installs

Per-pack table — each installed via the app's own `install_packs()`:

| Pack | Closure installed | Agents installed | `kiro-cli agent validate` | Structural checks | engine `__init__.py` + wrapper |
| ---- | ----------------- | ---------------- | ------------------------- | ----------------- | ------------------------------ |
| `core` | core | **4** (analysis-agent, hub-orchestrator, station-orchestrator, workflow-orchestrator) | 4/4 pass | 4/4 pass | present |
| `sdlc` | core, sdlc, spec, security | **21** | 21/21 pass | 21/21 pass | present |
| `tech-react` | core, delivery, security, tech-react | **11** | 11/11 pass | 11/11 pass | present |
| `full` | — | — | — | — | — (**install fails**, see §2.1) |

**Closure containment** (no leakage): each project installed *exactly* the
agents declared by its closure packs — 0 agents from unselected packs, 0 declared
agents missing. Verified by set comparison (installed `.kiro/agents/*.json` stems
== union of the closure packs' `agents:` lists):

```
[OK] proj-core        pack=core        declared=4  installed=4
[OK] proj-sdlc        pack=sdlc        declared=21 installed=21
[OK] proj-react       pack=tech-react  declared=11 installed=11
```

**Agent-JSON structural checks** (36 agents across the 3 projects) — all pass:

- `name` == filename slug;
- `prompt` == `file://./prompts/<slug>.md` (and the body file exists);
- `tools` are **Kiro tool names only** (`code glob goal grep introspect knowledge
  read shell subagent todo_list use_aws web_fetch web_search write`);
- `resources` present; `toolsSettings` present;
- exactly one `hooks.preToolUse` entry equal to the HOOK-CONTRACT §4 block
  carrying this agent's own `--agent <slug>`:
  `BACKBONE_REPO_ROOT="$(pwd)/.kiro/hooks/backbone" BACKBONE_PROJECT_ROOT="$(pwd)" PYTHON_BIN=python3 bash ./.kiro/hooks/backbone/pretooluse-enforce.sh --agent <slug>`

> `kiro-cli agent validate` returns exit 0 even for bad tool names / unknown keys
> (silent all-tools fallback at runtime), so the structural checks above — not
> `agent validate` alone — are the real gate. Both were run; both pass.

**Engine & steering:**
- `.kiro/hooks/backbone/.apm/hooks/engine/__init__.py` and
  `.kiro/hooks/backbone/pretooluse-enforce.sh` present in every install.
- `.kiro/steering/*.md`: 9/13 carry the Kiro steering frontmatter
  (`inclusion: always`, or `inclusion: fileMatch` + `fileMatchPattern:` e.g.
  `output-metadata.md → 'outputs/**'`, `subagent-isolation.md → '.apm/agents/**'`).
  4 reference/memory docs (`corrections.md`, `hub.md`, `license-governance.md`,
  `sdlc-hooks.md`) have **no** `inclusion:` key and so default to always-include.
  Minor content-repo projection nit — not blocking, not an app bug.

### 2.0 One real run (hook allow + deny), app-installed `sdlc` project

`kiro-cli chat --no-interactive --trust-all-tools --agent implementer` in
`proj-sdlc` (a git repo), asked to run `git status` then `date`:

| Command | In agent allowlist? | Result |
| ------- | ------------------- | ------ |
| `git status` | yes | **ran** — `[tool] status: Completed`, printed git status |
| `date` | no (globally attested, not in `implementer.allowedCommands`) | **blocked** by the preToolUse hook |

Verbatim hook deny message:

```
PreToolHook blocked the tool execution: OPT-C enforcement DENY: BLOCKED: command
not authorized — command is in the global inventory but not in the running
agent's declared commandAllowlist (least-privilege).
```

This proves the installed agent is genuinely least-privileged (NOT the silent
all-tools fallback): a globally-attested command is denied purely because this
agent did not declare it.

### 2.1 `full` install FAILS — content-repo bug (raised as `question`)

Installing `full` through the app fails:

```
❌ Archive not found in local dist:
   /home/example/repos/personal/backbone.ai/backbone-ai/dist/backbone-ai-claude.tar.gz
```

**Root cause (in the content repo, which this item must NOT modify):**

- For `full`, `scripts/install-apm-bundle.sh` takes the **monolith** path
  (`INSTALL_PLAN mode=monolith`) and fetches a single archive
  `${PACKAGE_NAME}-${TARGET}.tar.gz` = `backbone-ai-claude.tar.gz`.
- `scripts/build-local-dist.sh` → `scripts/build_pack_archives.py` only ever
  produces **modular** archives (`backbone-ai-pack-<pack>-<target>.tar.gz`) plus
  `backbone-ai-platform-base-<target>.tar.gz`. It **never** builds the monolith
  `backbone-ai-claude.tar.gz`. So `full` is unbuildable from the local dist.

**App-side workaround explored** (expand `full` → the explicit list of all 16
non-`full` packs, i.e. the modular path): this installs cleanly but yields only
**29 of 34** agents. The 5 missing agents —
`ai-backbone-engineer`, `backbone-curator`, `bmad-orchestrator`,
`gitlab-intake-agent`, `gitlab-reporter-agent` — are declared in **no**
`pack.yml` `agents:` list; they ship only via the `full` monolith's
`include: .apm/` catch-all. So the workaround is **not** equivalent to "all 34".

**This is a decision for the conductor** (reported as `status: question`):
either (a) accept `full` as unsupported-from-local-dist and keep the 16 modular
packs as the way to get everything (29/34), documenting it; or (b) a content-repo
worker makes `full` work — build the monolith `backbone-ai-claude.tar.gz` in
`build_pack_archives.py`, **or** add the 5 orphan agents to a modular pack's
`agents:` list so the modular union reaches 34. The app change for (b) would be a
one-liner (expand `full` to the all-packs closure) once the content side can
deliver all 34.

---

## 3. Re-install (update) + safety refusals

**Idempotent update:** re-installing `sdlc` into the same `proj-sdlc` project a
second time left the counts identical (21 agents / 94 skills before and after),
with **0** stray `*.tar.gz` archives left in the project — no duplication.

**"Install into" safety refusals** (via the app's `validate_target_dir`):

| Target | Verdict |
| ------ | ------- |
| the backbone-ai content repo | REFUSED (`refusing to install into …/backbone-ai`) |
| `$HOME` | REFUSED |
| filesystem root `/` | REFUSED |
| a relative path | REFUSED (must be absolute) |
| a non-existent dir | REFUSED (does not exist) |
| empty | REFUSED (choose a folder) |
| a real project dir | ALLOWED |

---

## 4. UI pack-card counts — bug found and FIXED in the app

**Bug:** the pack-card badge (`ui/index.mjs`:
`` `${pack.agents_count} agents · ${pack.skills_count} skills · ${pack.workflows_count} wf` ``)
was fed **per-pack declared** counts straight from each `pack.yml`'s own lists.
But installing a pack installs its whole **closure**, so the badge understated
reality for every pack with dependencies, and showed the literal word **"all"**
for `full`:

| Pack | Old badge (declared) | Actually installed |
| ---- | -------------------- | ------------------ |
| sdlc | 9 agents | **21** |
| tech-react | 3 agents | **11** |
| modernization | 12 agents | **20** |
| full | "all" | **34** |

(only `core`, which has no deps, was already correct.)

**Fix (app backend, `backend/pack_service.py` — `list_packs`):** the badge counts
now report the **install-closure union** (de-duplicated across the resolved
closure), computed with a pure-Python closure walk that mirrors the installer's
own resolution (`full` → canonical totals read from the content repo's `.apm/`).
Per-pack declared counts are kept under new `declared_*_count` keys for
reference. After the fix the badge equals what is actually installed:

```
core        badge agents=4  installed=4   OK | skills badge=20 installed=20 OK
sdlc        badge agents=21 installed=21  OK | skills badge=94 installed=94 OK
tech-react  badge agents=11 installed=11  OK | skills badge=79 installed=79 OK
full        badge = 34a / 194s / 46w  (canonical monolith totals, not "all")
```

**No UI change was required:** the badge already binds to
`pack.agents_count / skills_count / workflows_count`; the fix only changes what
the backend puts in those fields, so a hard page reload picks it up.

**Covered by tests:** `tests/test_pack_resolution.py`
(`test_badge_counts_are_closure_not_declared`,
`test_full_badge_shows_canonical_totals_not_all`,
`test_closure_count_dedups_shared_packs`).

---

## 5. Copilot (`.github/`) target — supported (noted, not built)

Per the brief I did not build a Copilot path, only checked whether the installer
supports one. It does: `install-apm-bundle.sh` accepts
`--target copilot|claude|all` and `--provider github-copilot|claude-code|kiro-cli|cli|all`
(it drives `project-copilot.sh` and filters `providers/github-copilot` +
`.github/agents`). The app currently hard-codes `install_target: claude` /
`install_provider: kiro-cli` in `app.json`. A future "install for Copilot into
`.github/`" feature would be a provider/target choice surfaced in the UI and
threaded into `install_command()`; the installer side already supports it.

---

## Fixes made (app repo)

| File | Change |
| ---- | ------ |
| `backend/pack_service.py` | `list_packs` now reports **install-closure** counts (dedup union across the resolved `requires` closure; `full` → canonical totals from `.apm/`), with `declared_*_count` kept for reference. New helpers `_closure`, `_closure_count`, `_canonical_total`. |
| `tests/test_pack_resolution.py` | **new** — resolver closure vs real `pack.yml` for all 17 packs; `full`/`sdlc`/`tech-react` cases; badge-count-is-closure + full-canonical + dedup tests. |
| `tests/test_local_install.py` | e2e install test moved off pytest `tmp_path` (which lands under `~/.kiro/crew/scratch`, where the KiroCrew sandbox refuses the installer's git ops) to a `tempfile.mkdtemp(dir=<app repo>)` fixture with cleanup; hardened to assert the engine `__init__.py` + wrapper ship. |
| `.gitignore` | ignore the e2e test's transient `/_itest-*` install dirs. |

**Tests:** `pytest -q` in the app repo → **19 passed** (12 pre-existing + 7 new).

**Installed-app sync:** the only backend file changed, `backend/pack_service.py`,
was copied **byte-identical** into `~/.kiro/crew/apps/backbone-ai/backend/`
(SHA-256 verified equal). No UI `.mjs` change was needed.

> **Gateway restart:** this is a **Python backend** change, so the running
> gateway must be restarted to load it. On the user's machine only
> `kill -TERM <pid listening on port 5476>` actually restarts the gateway (the
> dashboard "Restart Gateway" button and `kirocrew restart` no-op on the editable
> checkout). I cannot do this — Maintainer must. A UI-only `.mjs` change (none here)
> would need only a hard reload.

---

## Content-repo issues observed (NOT fixed here — reporting only)

1. **`full` cannot install from the local dist** (§2.1) — monolith archive
   `backbone-ai-claude.tar.gz` is never built; 5 agents are modular-orphans.
   *Raised as `question`.*
2. **4 steering docs lack an `inclusion:` key** (`corrections.md`, `hub.md`,
   `license-governance.md`, `sdlc-hooks.md`) — they default to always-include;
   cosmetic, non-blocking.
