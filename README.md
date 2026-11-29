# team-hub — Kiro Crew app

**Version 0.2.4 is a proof of concept.** This release brings the accumulated
workspace and captain improvements into the published package:

- Choose or create a workspace, require its intended directory, and assign it
  to all of a team's registered mates.
- Preserve workspace form drafts across view changes and repair teams from
  their original sources.
- Give captains their own opening identity while retaining the installed
  Conductor's coordination procedure, tool permissions and delegation targets.
- Record the team's workflow enforcement setting at installation, with loose
  enforcement as the default.

A Kiro Crew **application** (id `team-hub`, display name **Team Hub**) that installs
crew-member **teams** into Kiro Crew and shows a read-only view of workflow runs.

A team is one git repo of crew members, grouped into sub-teams. Team Hub lets you
add team repos as sources, install them in order, and then enable, disable or
uninstall a whole team or one sub-team. The members install globally, so you can
use them on any repo.

### Team workspace assignment

Before installing a new team, choose one workspace in its source row. Select an
existing workspace or **Create a workspace…**, enter its name and directory,
then create it in place. The selected workspace is assigned to every new mate;
existing mates retain their individual assignments during registration/repair.
Workspace name/directory drafts survive tab changes and reloads in the same
browser session. Entering a directory suggests its last folder name as the
workspace name; an explicitly entered name takes precedence. Failed creation
retains both fields and displays the returned error.
The directory is required, so an omitted field cannot silently create a different
default folder. A folder path pasted into an empty name form is split into the
name and directory visibly. If the name already exists, **Save workspace** updates
its directory through the native owner-authorised handler. A workspace directory
change affects every mate using that workspace. For an installed team, the button
also assigns its registered mates, including when used from the source row;
success is reported only after both operations succeed. A binding failure leaves
the saved workspace visible and reports the failed assignment separately.
Workspace creation uses the host's owner-authorised validation, including path
and directory collision checks. A failed creation is shown without installing.

For an already installed team, choose a workspace on its card and click
**Apply workspace to all mates**. This explicit action updates registered mates
in one batch and saves the choice for future/re-enabled mates. It changes only
workspace bindings: memory identities, templates, settings and other teams are
preserved. Reopen existing mate chats to pick up their new working directory.
Helpers inherit the working context of their dispatching mate; they are not
separate roster entries. Workspace selection does not change team-name or
agent-name collision rules; use Repair for updating an existing team.

A captain retains the installed Conductor's coordination procedure and tool
permissions, while its opening prompt names the team's captain. References to
other templates used for delegation remain unchanged. Repair rebuilds this
prompt from the current base and the team's role instructions.

Team Hub is its **own thing** — an app manifest plus a dashboard surface. It is a
separate repo from any team's **content repo** it installs from. For the Sopra
(`sop`) team, that content repo is the Backbone AI repo at
`/home/example/repos/personal/backbone.ai/backbone-ai`. Team Hub only ever talks
to a content repo through subprocess calls.

## The trust boundary (non-negotiable)

> A Kiro Crew app's Python runs **in-process** with full gateway privilege and is
> **unsandboxed**.

So when a team ships its own Python **engine** (for example the Backbone engine at
`.apm/hooks/engine`), Team Hub **never imports** it. Every engine action runs
**shelled out** as a subprocess:

| Action | Shelled-out invocation |
|---|---|
| Workflow dispatch | `providers/cli/run-workflow.sh <workflow> <feature>` (engine hooks fire per-station) |
| Run/state query | file reads only (`outputs/runs/**/workflow-state.yml`, `audit-trace.jsonl`) |

The app orchestrates and shows UX; a team's engine stays a per-repo install the app
shells out to.

**CI guard** — this must stay 0:

```bash
grep -RnE '^[[:space:]]*(import|from)[[:space:]]+engine' backend/ ui/ | wc -l   # => 0
```

## Files

```
app.json                 # Kiro Crew app manifest (name, pages, backend routes)
backend/
  __init__.py
  paths.py               # locate a team's content repo root (no engine import)
  team_service.py        # install / enable / disable / uninstall teams; write agent specs + payload
  member_details.py      # per-member details (what / when / tools / limits / helpers / skills)
  ghost_avatar.py        # team avatar tile applied to each crew on install
  pack_service.py        # legacy pack list from pack.yml (kept for the Sopra content repo)
  run_service.py         # read-only reader of outputs/runs/*/workflow-state.yml
  routes.py              # external-app register_routes(ctx) -> [AppRoute]
ui/
  index.mjs              # ESM default export; Teams page + Workflow Runs page
  assets/teams.svg
  assets/runs.svg
```

## Dashboard pages

- **Team Hub** (`/teams`) — add team repos (local path or git URL) to an ordered
  source list, validate them against FORMAT v1 and a collision pre-check, install
  the ordered selection (with optional sub-team picks and per-member private-memory
  opt-in), then manage installed teams: enable or disable per team and per sub-team,
  and uninstall with a confirm.
- **Workflow Runs** (`/runs`) — read-only list of runs under `outputs/runs/`, each
  showing its stations, per-status counts, and (on demand) the `audit-trace.jsonl`
  approval-binding events. This page never dispatches or mutates a run.

## Backend endpoints (relative to `/api/apps/team-hub`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/teams/sources` | Ordered team-repo source list |
| POST | `/teams/sources` | Add a source `{location, kind?}` |
| DELETE | `/teams/sources` | Remove a source `{location}` |
| POST | `/teams/sources/reorder` | `{order: [location, ...]}` |
| POST | `/teams/validate` | Validate + collision-check staged sources (dry run) |
| POST | `/teams/install` | Ordered atomic install `{selections?}` |
| GET | `/teams` | Installed teams (install record) |
| POST | `/teams/subteam` | Enable / disable a sub-team `{code, subteam, enabled}` |
| POST | `/teams/enable` | Enable / disable a team `{code, enabled}` |
| POST | `/teams/uninstall` | Uninstall a team `{code, purge_payload?}` |
| GET | `/teams/members` | Per-member details `?code=` (installed) or `?source=` (repo) |
| GET | `/runs` | List workflow runs (read-only) |
| GET | `/runs/detail?workflow=&run=` | One run's stations + audit trace (read-only) |
| GET | `/runs/artifact?workflow=&run=&name=` | Text preview of one station output under `artifacts/` (read-only) |

## Install record and data

Team Hub keeps its own install record (team / sub-team grouping, private-memory
flags, applied avatars) because Kiro Crew core cannot represent sub-teams. The
record and the staging area live in the app data dir:

```
~/.kiro/crew/apps/team-hub/data/
  teams.json          # the install record (installed teams, sub-teams, members)
  team_sources.json   # ordered team-repo source list
  staging/            # staged copies of source repos during install
```

Installing a team writes the live specs to `~/.kiro/agents` and the payload to
`~/.kiro/teams/<code>`. Team Hub never writes `~/.kiro/crew/config.json`; after each
change it asks the gateway to re-sync crew records.

## Install / config

`config.repo_root` (in `app.json`) points at a team's content repo the app shells
out to; for the Sopra team this is the Backbone AI content repo. The
`BACKBONE_REPO_ROOT` env var overrides it. `install_target` / `install_provider`
default to the configured CLI provider.

## Portable installation

Portability: new installs have no preselected content repository. Choose your own team content repo or set BACKBONE_REPO_ROOT. Existing user configuration is kept.

## Local configuration and release checks

Keep deployment-specific URLs, tenant identifiers, credentials, and personal paths outside this repository.
Use the app configuration or documented environment settings. Keep local configuration in an ignored file or in the host credential store.
Do not place access tokens or passwords in `app.json`, sample data, tests, screenshots, or generated reports.

Before installation, install the declared dependencies and run the repository tests and manifest validation.
Use Kiro Crew's normal app update command so the host preserves application data and reloads its backend safely.
Keep runtime `data/`, browser profiles, account databases, and generated evidence separate from source code.

The release process publishes reviewed file snapshots with independent distribution history.
Only `latest` and `next` are maintained release branches. Do not mirror development history or private configuration into a distribution repository.

Optional team integration test: set `TEAM_HUB_TEST_REPO` to an approved local team-content checkout. Unit tests otherwise use isolated fixtures.

The pack resolution and install integration suites use `TEAM_HUB_TEST_CONTENT_REPO`. Supply a local content checkout containing the pack declarations and `scripts/pack_install_helper.py`; these tests skip explicitly when the separate fixture is absent.
