---
inclusion: always
---

# Structure — team-hub-app

> Orientation to the real layout. Checked 2026-10-05.
> Branch: `fix/uninstall-crew-entries-and-repair-no-source` (not `master`).
> Working tree: **clean** (`git status --short` empty before these steering files were added).
> Last commit `1ecbfca` (2026-10-05). Local branches (4): `master`,
> `feat/captain-and-kirocrew-bin`, `feat/repair-updates-installed-teams`,
> `fix/uninstall-crew-entries-and-repair-no-source`. Remote: `organization`.

## Top-level layout

```
team-hub-app/
├─ app.json      # manifest: permissions, pages, backend hooks, notification channel, config.repo_root
├─ README.md     # trust boundary, file map, pages, endpoint table, data layout
├─ .gitignore    # data/, install artifacts, test scratch dirs
├─ backend/      # Python services + routes.py (in-process, never imports an engine)
├─ ui/           # index.mjs (Team Hub + Workflow Runs pages), assets/*.svg
├─ tests/        # pytest suites (team service, crewmates, self-repair, repair, captain, ...)
└─ docs/         # design and verification reports (lifecycle, self-repair, avatars, ...)
```

## Where to look

| Capability | Entry file |
|---|---|
| Route table (sources, validate, install, repair, reapply, star, subteam, enable, uninstall, members, runs) | `backend/routes.py` → `register_routes` |
| Install / enable / disable / uninstall teams; write specs + payload | `backend/team_service.py` |
| Register members as crewmates, group in a crew team | `backend/crewmates.py` |
| Self-repair after a Kiro Crew upgrade (startup hook) | `backend/self_repair.py` → `on_startup` |
| Per-member details from files on disk | `backend/member_details.py` |
| Team avatar tile (ported ghost avatar draw) | `backend/ghost_avatar.py` |
| Locate the content repo (no engine import) | `backend/paths.py` |
| Legacy pack list / install (shelled out) | `backend/pack_service.py` |
| Read-only workflow run reader | `backend/run_service.py` |
| Dashboard pages | `ui/index.mjs` |
| Lifecycle design notes | `docs/team-lifecycle.md`, `docs/self-repair-report.md` |

## Conventions

- Never `import engine` in `backend/` or `ui/`; shell out instead (README CI guard).
- `run_service.py` is strictly read-only.
- `data/` is runtime state and is git-ignored.
- `routes.py` also has `/teams/repair`, `/teams/reapply`, `/teams/star`, which the README endpoint table does not list.
