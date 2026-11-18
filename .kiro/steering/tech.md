---
inclusion: always
---

# Technology — team-hub-app

> Orientation summary; verify facts against `app.json`, `README.md` and the source.
> Facts below are **declared**, not tested here.

## Stack

- **App:** `team-hub` ("Team Hub"), version `0.1.0`, author `maintainer`, license Proprietary.
- **Backend:** Python, in-process external-app style. Hooks under `backend.hooks`:
  `routes = backend.routes:register_routes`, `on_startup = backend.self_repair:on_startup`.
  Routes are relative to `/api/apps/team-hub`; handlers take `(request, ctx)`.
- **UI:** one ES module `ui/index.mjs` with two pages: `/teams` (Team Hub) and `/runs` (Workflow Runs).
  Icons in `ui/assets/`.
- **Tests:** pytest (`tests/`, 11 files). `__pycache__` shows CPython 3.14 / pytest 9.0.3 in use (inferred: gateway venv).

## Key dependencies (declared)

- No `requirements.txt`, no `pyproject.toml`, no `scripts/install.sh`. The app relies on the
  Kiro Crew gateway Python environment.
- `config.repo_root`: absolute path of a team's content repo
  (`/home/example/repos/personal/backbone.ai/backbone-ai` for Sopra). `BACKBONE_REPO_ROOT`
  env var overrides it. `install_target: claude`, `install_provider: kiro-cli`.
- Content-repo engine actions run as subprocesses, e.g. `providers/cli/run-workflow.sh`
  and `scripts/pack_install_helper.py` (from README and `backend/pack_service.py`).

## External services

- None directly. `network: false`. Git URLs can be given as sources (clone mechanism not checked here).

## Permissions (from `app.json`)

- `storage: true`, `network: false`; no `spawn` key declared.
- `mcpTools`: `execute_bash`, `read`, `glob`, `grep`.
- `api`: `/api/apps/team-hub`, `/api/apps/team-hub/*`; `events`: `notification`.
- Notification channel `self-repair` ("Team self-repair").

## Persistence and side effects

- App data dir `~/.kiro/crew/apps/team-hub/data/`: `teams.json` (install record),
  `team_sources.json` (ordered sources), `staging/`. `data/` is git-ignored.
- Install writes live agent specs to `~/.kiro/agents` and payload to `~/.kiro/teams/<code>`.
  These are **global** side effects.
- Never writes `~/.kiro/crew/config.json`; asks the gateway to re-sync crew records instead.
- No Teams tokens are held by this app (no chmod 700 token dir here).
