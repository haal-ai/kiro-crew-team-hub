---
inclusion: always
---

# Product — team-hub-app (Team Hub app)

> Orientation summary. Authoritative detail lives in `README.md`, `app.json` and `docs/`.
> Written 2026-10-05 from commit `1ecbfca` on branch `fix/uninstall-crew-entries-and-repair-no-source`.

## What it is

A Kiro Crew app (id `team-hub`, display name "Team Hub"). It installs crew-member
**teams** into Kiro Crew. A team is one git repo of crew members, grouped into
sub-teams. The members install globally, so they work on any repo. A second page
shows workflow runs, read-only.

## Who uses it

- **Kiro Crew owners** who install and manage teams of crew members, for example the
  Sopra (`sop`) team from the Backbone AI content repo.

## Major capability areas

- **Sources:** add team repos (local path or git URL) to an ordered source list; reorder or remove them.
- **Validate:** check staged sources against FORMAT v1, plus a collision pre-check (dry run).
- **Install:** ordered, atomic install, with optional sub-team picks and per-member private-memory opt-in.
- **Lifecycle:** enable or disable a team or a sub-team; uninstall with a confirm; Repair and re-apply an installed team.
- **Crewmates:** registers members as owner crew rows (`source="kirocrew"`) so the Kiro Crew 0.9.0 prune migration keeps them (`backend/crewmates.py`).
- **Self-repair:** on gateway start, notices pruned members and heals the team (`backend/self_repair.py`).
- **Member details:** plain-English "what / when / tools / limits" per member, built from files on disk.
- **Workflow Runs:** read-only list of `outputs/runs/**` with stations, status counts and the audit trace. Never dispatches or changes a run.

## Trust boundary (non-negotiable)

- App Python runs in-process with full gateway privilege. A team's own Python engine
  is **never imported**; any engine action is a subprocess. README CI guard:
  `grep -RnE '^[[:space:]]*(import|from)[[:space:]]+engine' backend/ ui/` must be 0.

## Status

- **v0.1.0 proof of concept** (from `app.json`): needs more work before it can be
  deployed and maintained.
- `defaultEnabled: false`; platforms `macos`, `linux`, `windows`; license Proprietary.
