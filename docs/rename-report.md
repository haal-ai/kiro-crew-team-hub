# Rename report: Backbone AI app → Team Hub

Date: 2026-10-01
Repo: `/home/example/repos/personal/backbone.ai/team-hub-app` (branch `master`)
Old app id: `backbone-ai` → new app id: `team-hub`

## What this change is

"Backbone AI" is Sopra's product name. The app itself only installs teams of crew
members and shows workflow runs. So the app is renamed to **Team Hub** (id
`team-hub`). The app's job did not change. Only its name, its id, and the paths
built from that id changed.

The one team it has installed — the Sopra team, code `sop` — keeps working. All 34
`sop-*` crew members, their sub-team states, their private-memory flags and their
avatars stay exactly as they were.

## What was renamed (app identity)

In the app repo:

- `app.json`: `name` `backbone-ai` → `team-hub`; `displayName` `Backbone AI` →
  `Team Hub`; the `description`; the `tags` (`backbone-ai` → `teams`, `crew`); the
  two API permission paths `/api/apps/backbone-ai` → `/api/apps/team-hub`; the first
  page `label` `Backbone AI` → `Team Hub`.
- `backend/routes.py`: the module docstring app name and the two route-prefix
  mentions `/api/apps/backbone-ai` → `/api/apps/team-hub`.
- `backend/__init__.py`: the first comment line (`backbone-ai Kiro Crew app` →
  `team-hub Kiro Crew app`).
- `backend/team_service.py`: the first docstring line, and the default app data dir
  `~/.kiro/crew/apps/backbone-ai/data` → `~/.kiro/crew/apps/team-hub/data`.
- `backend/paths.py`: the first docstring line only (the app name).
- `backend/ghost_avatar.py`: the one line that named "the Backbone AI app".
- `ui/index.mjs`: the header comment; the backend-URL comment; the API constant
  `/api/apps/backbone-ai` → `/api/apps/team-hub`; both page titles
  (`Backbone AI — Teams`, `Backbone AI — Workflow Runs` → `Team Hub — …`); the CSS
  style id `backbone-ai-style` → `team-hub-style`; the root container class
  `backbone-ai-app` → `team-hub-app`.
- `README.md`: rewritten with the Team Hub name and the current Teams model (the old
  README still described the removed "Packs" model). Content-repo and engine
  references kept (see below).
- `tests/test_team_service.py`, `tests/test_member_details.py`: the app name in each
  docstring.

The icon `ui/assets/teams.svg` is a plain "people" glyph with no text, so no new
icon was needed.

The route URL prefix is set by the app's directory name on disk, not by `app.json`.
The gateway serves an app's routes under `/api/apps/<app-dir-name>`. So the install
step below (new dir name `team-hub`) is what actually makes the prefix
`/api/apps/team-hub`; the UI constant and the docstrings were lined up to match.

## What was kept on purpose (Sopra content repo and engine)

These say "Backbone" because they point at Sopra's **content repo** or its **engine**,
not at the app. They were NOT changed:

- `app.json` `config.repo_root` and the `BACKBONE_REPO_ROOT` env var — the path to
  the Sopra content repo `/home/example/repos/personal/backbone.ai/backbone-ai`
  that the app installs from and shells the engine out to.
- `backend/paths.py` body — it resolves the Backbone AI **content repo** root.
- `backend/run_service.py` — reads the content repo's `outputs/runs`.
- `backend/pack_service.py` docstring — "the Backbone AI content repo".
- `backend/__init__.py` trust-boundary note about "the Backbone AI **engine**
  (`.apm/hooks/engine`)".
- `backend/member_details.py` / `ui/index.mjs` text "The Backbone hook blocks …" —
  about the team's hook engine.
- `${BACKBONE_GITLAB_HOST}` in tests — a Sopra network host placeholder.
- Test constants `REPO = ".../backbone-ai"` in `test_pack_resolution.py`,
  `test_local_install.py`, `test_config_resolution.py` — the content repo path.
- Any `hooks/backbone` path and the `sop-pla-backbone-curator` /
  `sop-pla-ai-backbone-engineer` member names — these are Sopra agent names, part of
  the installed team, not the app.

## The repo folder rename

The folder was renamed with `mv` (git history kept, same `.git`):

`/home/example/repos/personal/backbone.ai/backbone-ai-app`
→ `/home/example/repos/personal/backbone.ai/team-hub-app`

Note on location: the parent folder `backbone.ai/` is Sopra-named, which does not
fit a non-Sopra app. I kept the repo under `backbone.ai/` anyway, next to the Sopra
content repo it is configured to install from, because that is where this work lives
and the app's one team today is the Sopra team. The folder name itself is now
`team-hub-app`, which is correct. If you later want the app fully away from the Sopra
tree, move `team-hub-app` to `~/repos/personal/` and update `installed.json.source`
and `app.json.config.repo_root` to match.

Transient build junk (`.team-test-scratch`, `.pytest_cache`) was removed before the
move; both are gitignored.

## How the install / id / enabled state is tracked (from KiroCrew source)

Read from `/home/example/repos/third-party/KiroCrew/src/kiro_crew/apps/manager.py`:

- An app's **id is its directory name** under `~/.kiro/crew/apps/<id>/`.
- Its **data dir** is `~/.kiro/crew/apps/<id>/data/` (`app_data_dir(name)`).
- Its **enabled state and metadata** live in `~/.kiro/crew/apps/<id>/installed.json`
  (per-app, app-writable). There is **no central app registry** file.
- `~/.kiro/crew/config.json` holds **no** reference to this app id. `apps_trusted`
  does not list it, because `apps_allow_third_party` is `true`, so all third-party
  apps are already trusted. The config file was NOT edited.
- `~/.kiro/crew/app_backends.pids.json` does not list this app — its backend runs
  in-process via `register_routes`, so there is no separate backend process or pid to
  rename.

## The install (new app copy + data migration)

1. Created `~/.kiro/crew/apps/team-hub/`.
2. Copied the code **byte-identical** from the repo: `app.json`, `README.md`,
   `.gitignore`, `backend/`, `ui/`. Verified with `diff -rq` (code only) — no
   differences.
3. Migrated `data/` **unchanged** from the old installed copy: `teams.json`,
   `team_sources.json`, `staging/`, `kv/`. Verified with `diff -rq` — identical.
   Kept the app's `.app_secret`.
4. Wrote a new `installed.json` with `name` and `displayName` set to Team Hub,
   `source` pointing at the renamed repo, `enabled: true`, keeping the original
   `installedAt`.
5. Moved the old app dir to a restorable backup instead of deleting it:
   `~/.kiro/crew/apps/backbone-ai` → `~/.kiro/crew/apps/.backbone-ai.bak-20261001`.

### How the migration was checked

- `team_sources.json` → source repo
  `/home/example/repos/personal/backbone.ai/crew-team-sopra` still exists.
- `teams.json` → the `sop` install record holds **34 members**; the team payload
  `~/.kiro/teams/sop` exists; all **34** `sop-sop-*.json` agent specs exist in
  `~/.kiro/agents` (the filenames carry the `<code>-<name>` form, e.g.
  `sop-sop-hub-orchestrator.json`, while the member id is `sop-hub-orchestrator`).
  Sub-team states and `private_memory` flags are preserved unchanged inside
  `teams.json`.
- The `staging/` key is derived from the source repo path, not the app id, so it
  travelled unchanged.
- Loaded the installed backend with the gateway venv Python: `TeamPaths.resolve()`
  now returns `data_dir = ~/.kiro/crew/apps/team-hub/data`, finds the migrated
  `teams.json`, and still points at the real `~/.kiro/agents` and `~/.kiro/teams`.
- Full test suite: **78 passed** (gateway venv python3.14).

Nothing under `~/.kiro/agents`, `~/.kiro/teams/sop`, or `~/.kiro/crew/config.json`
was touched. The Backbone content repo was not touched.

## What Maintainer must do (at the restart)

The gateway loads an app's manifest and Python backend into memory at startup. A
new app dir and a Python backend change both need a **real** gateway restart to load.
On this editable-checkout gateway the dashboard Restart button and `kirocrew restart`
no-op, so use the kill form.

1. In a Terminal, find the pid on port 5476 and stop it so the supervisor relaunches
   with a new pid:
   - `lsof -nP -iTCP:5476 -sTCP:LISTEN` → note the pid.
   - `kill -TERM <that pid>`.
   - Run the `lsof` again and confirm the pid **changed** (a new process is now
     listening). Do not trust the dashboard button — it keeps no-op'ing.
2. Hard-reload the dashboard in the browser (Cmd+Shift+R).
3. Open **Settings → Apps**. "Team Hub" should be present and enabled (its
   `installed.json` has `enabled: true`). If it shows as disabled, enable it there.
   The old "Backbone AI" entry should be gone. No `config.json` edit is needed — I
   could not and did not edit `config.json`, and none is required because
   `apps_allow_third_party` is already `true`.

## What to check after the restart

- The sidebar shows a **Team Hub** entry (not "Backbone AI"). Its first tab is
  labelled **Team Hub**, the second **Workflow Runs**.
- Open the Team Hub tab. The **Sopra** team (`sop`) is listed as installed, with its
  sub-teams and members. Enabling/disabling and the per-member details still work.
- The page's network calls go to `/api/apps/team-hub/...` and return data (not 404).
- If anything is wrong, the old app is restorable: stop the gateway, move
  `~/.kiro/crew/apps/.backbone-ai.bak-20261001` back to
  `~/.kiro/crew/apps/backbone-ai`, remove `~/.kiro/crew/apps/team-hub`, and restart.

## Follow-up (not done here, out of scope)

- The historical report docs under `docs/` (pack-install, teams-page, team-lifecycle,
  member-details, team-avatars) still say "backbone-ai-app" / "Backbone AI app" in
  their prose. They are dated records of past rounds, so I left them as-is rather than
  rewrite history. Rename them only if you want the docs to read as Team Hub docs.
- `backend/pack_service.py` and its tests are the old Packs model, kept for the Sopra
  content repo. If Packs is fully retired, that code and `tests/test_pack_resolution.py`
  can be removed in a separate change.
