# Backbone AI app — Teams page: per-member details (round 3)

the user's goal: on the Teams page a user must be able to see, for each team member,
**what it can do** and **when it is triggered** — before and after install, so
they can decide what to install.

> "users may want to be able to see what each member is able to do, and when they
> are triggered."

This item adds one backend endpoint and an expandable per-member panel to the
Teams page. It reads everything from the files on disk — no gateway, no engine,
no live agent load — so the same view works for an **installed team** and for a
**source repo after Validate** (before install).

Target: `kirocrew 0.8.0`, `kiro-cli 2.26.1`. App repo `backbone-ai-app`, branch
`master`. Gateway venv for backend checks:
`/home/example/repos/third-party/KiroCrew/.venv/bin/python3.14`.

---

## 1. What changed

| File | Change |
|---|---|
| `backend/member_details.py` | **NEW** — reads one team repo (installed folder or source repo) and builds the full per-member/helper detail. No engine import, writes nothing. |
| `backend/routes.py` | **+1 endpoint** `GET /teams/members?code=\|source=` and its handler; imports `member_details`. No other route touched. |
| `ui/index.mjs` | **+ expandable member panels**: "Show members" on each installed team card, "Preview members" on each validated source row; a shared `renderMemberCards` renderer; CSS for the cards. |
| `tests/test_member_details.py` | **NEW** — 13 tests (fixture repo + one read-only run against the real `crew-team-sopra`). |

The two files the avatar worker also edits (`team_service.py`, `routes.py`,
`ui/index.mjs`) are shared. To keep the rebase clean this item put all its new
logic in a **separate module** (`member_details.py`) and touched `routes.py` and
`ui/index.mjs` only in **additive** spots (one import, one handler, one route row;
one renderer + two expander hooks + one CSS block). It does **not** change
`team_service.py` at all.

---

## 2. The endpoint

```
GET /api/apps/backbone-ai/teams/members?code=<code>      # an INSTALLED team
GET /api/apps/backbone-ai/teams/members?source=<path|git-url>   # a SOURCE repo
```

Exactly one of `code` / `source` is required (400 otherwise). Returns:

```jsonc
{
  "code": "sop",
  "name": "Sopra",
  "description": "…",
  "subteams": [{"code": "dev", "name": "Development"}, …],
  "members": [
    {
      "name": "sop-dev-architect",
      "role": "member",                 // or "helper"
      "description": "…",               // 1. WHAT IT DOES
      "subteams": ["dev"],
      "subteam_names": ["Development"],
      "triggers": ["design the system architecture", "make an ADR", …],  // 2. WHEN
      "when_line": "Kiro Crew sends a task to this member when the task matches one of its triggers, or you can call it by name.",
      "tools": [{"id": "read", "label": "read files"}, …],   // 3. WHAT IT CAN DO
      "limits": {                                            // 4. LIMITS
        "allowed_commands": ["git status", …],
        "allowed_write_paths": ["outputs/docs/tech/**", …],
        "allowed_network_hosts": ["${BACKBONE_GITLAB_HOST}"],
        "note": "The Backbone hook blocks any command, file write or network host that is not in these lists."
      },
      "hands_to": [{"name": "sop-dev-tech-reviewer", "description": "…"}],  // 5. HELPERS
      "skills": [{"slug": "adr-generation", "name": "adr-generation", "description": "…"}],  // 6. SKILLS
      "skills_count": 54,
      "spec_found": true
    }
  ]
}
```

A `helper` entry has `triggers: []` and `when_line` =
*"Only used when `<member>` hands work to it."* (naming the member(s) whose
`delegates_to` lists it).

---

## 3. Where each piece of data comes from

All reads are tolerant of missing fields — a missing agent JSON, prompt, or skill
yields empty values, never an error.

| Field (user-facing) | Source on disk |
|---|---|
| **What it does** — description | agent JSON `description` (falls back to `team.yml` member `description`) |
| **When** — triggers | `team.yml` member `triggers` (a YAML list OR a comma-joined string — both normalised) |
| **When** — sub-teams | `team.yml` member `subteams` → shown with the sub-team's human name from `team.yml:subteams` |
| **When** — plain line | derived: member → "matches one of its triggers, or call it by name"; helper → "only used when `<member>` hands work to it" |
| **What it can do** — tools | agent JSON `tools` → each id mapped to a plain word (table below), raw id kept and shown small |
| **Limits** — allowed commands | agent JSON `toolsSettings.shell.allowedCommands` |
| **Limits** — allowed write paths | agent JSON `toolsSettings.write.allowedPaths` |
| **Limits** — allowed network hosts | the member's **prompt** `prompts/<name>.md`, the bullet list under the `## Network egress` heading (hosts are **not** in the agent JSON) |
| **Hands work to** — helpers | `team.yml` member `delegates_to` → each helper's name + its own agent-JSON `description` |
| **Skills** — list | agent JSON `resources` entries `…/skills/<slug>/SKILL.md` → each skill's front-matter `name` + `description` |

**Installed vs source — where the agent spec is read from.** A source repo keeps
its specs in `agents/<file>.json`. An installed team's payload under
`~/.kiro/teams/<code>/` has **no** `agents/` dir (the install materialises the
specs into `~/.kiro/agents`), so for an installed team the spec is read from
`~/.kiro/agents/<code>-<name>.json`, falling back to the parked copy at
`~/.kiro/teams/<code>/parked/agents/<name>.json` for a parked (disabled) member.
`team.yml`, `prompts/` and `skills/` are read from the team root in both cases.

### Plain-word tool mapping (kiro-cli 2.26.1 built-ins)

| raw id | plain words | | raw id | plain words |
|---|---|---|---|---|
| `read` | read files | | `shell` | run commands |
| `write` | write files | | `web_fetch` | fetch web pages |
| `grep` | search text in files | | `web_search` | search the web |
| `glob` | find files by name | | `subagent` | hand work to helpers |
| `code` | read and edit code | | `use_aws` | query AWS |
| `knowledge` | search the knowledge base | | `introspect` | read app documentation |
| `goal` | track a goal | | `todo_list` | keep a task list |

An unknown tool id falls back to showing the raw id, so a future tool never
breaks the view.

---

## 4. The UI

Both panels use one shared renderer (`renderMemberCards`) and lazy-load their data
on first open (no cost until the user asks).

- **Installed team card** — a `Show members — what each can do and when it is used`
  expander. Opens the per-member cards for that installed team.
- **Validated source row** — a `Preview members — what each can do and when it is
  used` expander, shown only once a source validates clean. Lets the user see what
  a repo would install **before** installing it.

Each member is a collapsed card: name, a **member/helper** badge, and the one-line
description. Expanding shows the six sections in order — What it does · When it is
used (triggers list + sub-teams + the plain "how it gets picked" line) · What it
can do (plain words, raw id small) · Limits (commands / write paths / network
hosts + the hook note) · Hands work to (helpers + their descriptions) · Skills
(count, collapsed list of name — description, since some members carry 50+).

Wording follows the non-native-English rule: short sentences, common words
("run commands", "hand work to helpers", "The Backbone hook blocks anything
outside these lists").

---

## 5. Tests

`tests/test_member_details.py` — 13 tests, fixtures in the gitignored
`.team-test-scratch/`, `~/.kiro` redirected through `TeamPaths`.

```
$ .venv/bin/python3.14 -m pytest -q tests/test_member_details.py
13 passed

$ .venv/bin/python3.14 -m pytest -q            # whole app suite
55 passed            # 42 pre-existing + 13 new — no regressions
```

Coverage:

| Case | Test |
|---|---|
| tool id → plain words, unknown id falls back | `test_tool_in_words_known_and_unknown` |
| Network egress parsed from the prompt section | `test_network_hosts_parsed` |
| no Network section / missing prompt → empty | `test_network_hosts_absent_is_empty`, `test_network_hosts_missing_file_is_empty` |
| SKILL.md front matter name + description | `test_skill_front_matter`, `test_skill_front_matter_missing_is_empty` |
| full member detail from a **source** repo (all 6 sections) | `test_member_details_source_repo` |
| full member detail from an **installed** team (spec from `~/.kiro/agents`) | `test_member_details_installed_team` |
| installed **parked** helper spec still readable (from `parked/agents`) | `test_member_details_installed_helper_parked_still_readable` |
| `code`/`source` required; unknown installed code errors | `test_member_details_requires_code_or_source`, `test_member_details_uninstalled_code_errors` |
| missing agent JSON → soft (empty tools/limits, triggers still from team.yml) | `test_member_details_missing_spec_is_soft` |
| **real `crew-team-sopra`** read-only: 34 members (11+23), hands_to, skills, commands, network host, every helper trigger-less | `test_member_details_real_sopra` |

---

## 6. What is only checkable after a gateway restart

Nothing in this item needs a gateway restart to be *correct* — the endpoint is a
pure read of files on disk and the tests exercise it directly, including against
the real `crew-team-sopra`. What a unit test cannot show, and so is confirmed live
when Maintainer restarts the gateway and re-enables the app:

1. The new backend route `GET /teams/members` is actually registered and served
   (loading the backend needs a real gateway restart — pid on :5476 must change —
   per the hard rules; this agent did **not** restart it).
2. The two UI expanders render inside the running dashboard (UI `.mjs` hot-reloads
   on a hard page reload; no restart needed, but the backend route it calls does).
3. For an **installed** team, the specs this view reads from `~/.kiro/agents` are
   the ones the gateway actually loaded — only true after an install + sync has
   run live (covered by the Teams-page item's own live checklist).

---

## 7. Coordination note

Built on a worktree branch `feat/member-details` off `master` while a parallel
worker edited `team_service.py` / `routes.py` / `ui/index.mjs` for red avatars +
uninstall defaults. This branch was rebased onto `master` after that worker
committed `docs/team-avatars-report.md`; conflicts (if any) in the shared files
were resolved keeping both changes, the full suite re-run green, then ff-merged.
The merged files were copied byte-identical into `~/.kiro/crew/apps/backbone-ai`
and `node --check` / `py_compile`'d there.
