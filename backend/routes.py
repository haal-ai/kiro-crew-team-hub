"""External Kiro Crew app backend routes for team-hub.

External-app contract (NOT the builtin shape):
    register_routes(ctx: AppContext) -> list[AppRoute]
    handlers take (request, ctx); route paths are RELATIVE to /api/apps/team-hub.

Endpoints (round 5 — crewmate teams on Kiro Crew 0.9.0, merged with the Oct-1
member-stars / triggers feature)
    GET    /teams/sources               -> ordered team-repo source list
    POST   /teams/sources               -> add a source {location, kind?}
    DELETE /teams/sources               -> remove a source {location}
    POST   /teams/sources/reorder       -> {order: [location, ...]}
    POST   /teams/validate              -> validate+collision-check staged sources (dry run)
    POST   /teams/install               -> ordered atomic install {selections?}
    GET    /teams                       -> installed teams (install record, live stars)
    POST   /teams/repair                -> re-register members+team for an installed team {code}
    POST   /teams/reapply               -> ALIAS of /teams/repair (kept so nothing breaks)
    POST   /teams/star                  -> star / un-star one team crew {code, name, starred}
    POST   /teams/subteam               -> enable/disable a sub-team {code, subteam, enabled}
    POST   /teams/enable                -> enable/disable a team {code, enabled}
    POST   /teams/uninstall             -> uninstall a team {code, purge_payload?}
    GET    /teams/members               -> per-member details ?code= (installed) | ?source= (repo)
    GET    /runs                        -> list workflow runs (read-only)
    GET    /runs/detail?workflow=&run=  -> one run's stations + audit trace (read-only)
    GET    /runs/artifact?workflow=&run=&name= -> one station output's text (read-only)

Nothing here imports the Backbone engine. The team service writes agent specs /
payload directly (the app backend runs in-process with gateway privilege).

Kiro Crew 0.9.0 integration (``backend.crewmates``)
---------------------------------------------------
On 0.9.0 the gateway agent sync creates crew records with ``source="package"``,
which the one-time ``crewmate_prune_migration`` then REMOVES as never-chatted
sync rows -- the bug Maintainer hit (32 ``sop-`` members pruned, roster shows 2).
So the app no longer leans on the sync for member rows. Instead, after each
lifecycle change it registers the enabled MEMBERS as OWNER crewmates through the
same create path the Crew Members page uses
(``memory_stores.persist_member_config`` on a ``source="kirocrew"`` record,
which the prune KEEPS). The row is written WHOLE at create time: team.yml
triggers (members only), the resolved star (the user's saved star, else the
team.yml ``starred`` default) and the red tile avatar all go on the
``KiroCrewAgentConfig`` -- so ``config.json`` is never hand-edited to add a
member. The members are grouped in ONE Kiro Crew crew team per Team Hub team
(``crew_teams`` -- adopt an existing same-named team, else create). Helpers stay
agent files only (a member calls them as kiro-cli subagents). All of this runs
in-process under the crew-registry config lock (the owner routes are unreachable
from the app page, which carries no credentials), via ``_register_crewmates``.

An ALREADY-registered owner row keeps the user's hand edits: on re-register /
Repair / enable the app only RESTORES a saved star and (re)writes team.yml
triggers the user has not changed, via ``team_service.apply_team_crew_fields``
run inside the same lock -- it edits the EXISTING owner row's ``starred`` /
``triggers`` fields (never its ``source``), so no sync-shape row is produced.

The Oct-1 feature's sync-dependent path (``_sync_crews`` ->
``agents._sync_agents_core`` / a request-stub ``_do_agents_sync``) is DROPPED:
``_sync_agents_core`` does not exist in 0.9.0, and the sync it would run only
re-creates the ``source=package`` prune-bait rows this design replaces.
"""

from __future__ import annotations

import json
import asyncio
from pathlib import Path

from . import crewmates, member_details, run_service, self_repair, team_service

_APP_JSON = Path(__file__).resolve().parent.parent / "app.json"


def _config(ctx) -> dict:
    cfg = getattr(ctx, "config", None)
    cfg = cfg if isinstance(cfg, dict) else {}
    nested = cfg.get("config")
    if isinstance(nested, dict):
        cfg = {**cfg, **nested}
    if not cfg.get("repo_root"):
        try:
            manifest = json.loads(_APP_JSON.read_text(encoding="utf-8"))
            file_cfg = manifest.get("config")
            if isinstance(file_cfg, dict):
                cfg = {**file_cfg, **cfg}
        except (OSError, ValueError):
            pass
    return cfg


def _paths(ctx) -> "team_service.TeamPaths":
    cfg = dict(_config(ctx))
    # Honour a gateway-provided app data dir when ctx exposes one.
    data_dir = getattr(ctx, "data_dir", None) or getattr(ctx, "app_data_dir", None)
    if data_dir and not cfg.get("data_dir"):
        cfg["data_dir"] = str(data_dir)
    return team_service.TeamPaths.resolve(cfg)


def _json(data, status: int = 200):
    try:
        from aiohttp import web

        return web.json_response(data, status=status)
    except Exception:  # noqa: BLE001
        return {"status": status, "body": data}


async def _under_config_lock(fn, *, what: str) -> dict:
    """Run ``fn(lock)`` holding the gateway config lock when it is exposed.

    ``fn`` receives the lock argument to pass on to the team service: a no-op
    (``nullcontext``) when we already hold the gateway lock here, ``None`` (the
    service's own module lock) otherwise. Used by the single-crew star write,
    which does not need the full crewmate orchestrator. Never raises.
    """
    try:
        from contextlib import nullcontext

        get_lock = None
        try:
            from kiro_crew.dashboard.handlers import agents as _agents  # type: ignore

            get_lock = getattr(_agents, "_get_config_lock", None)
        except Exception:  # noqa: BLE001
            get_lock = None

        if get_lock is not None:
            async with get_lock():
                return fn(nullcontext())
        return fn(None)
    except team_service.TeamError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{what} skipped: {exc}"}


# --- in-process crewmate registration (the 0.9.0 integration) -------------


async def _register_crewmates(
    ctx,
    code: str,
    *,
    remove: bool = False,
    delete_if_empty: bool = False,
    workspace: str | None = None,
    reassign_workspace: bool = False,
) -> dict:
    """Register (or remove) a team's crewmates and its crew team, in-process.

    The ONE place the app touches Kiro Crew's roster and crew-teams store. It
    holds the crew-registry config lock ONCE across the whole mutation (member
    create, the triggers/star restore, and the crew-team write all take it,
    matching the gateway's own lock order), so a concurrent sync or crew delete
    cannot interleave.

    ``remove=False`` (install / enable / sub-team enable / repair): register
    every LIVE member as an owner crewmate (idempotent, with triggers + star +
    avatar set at create time), RESTORE a saved star / team.yml triggers on
    rows that already existed, and ensure the crew team contains them (adopt a
    same-named team, else create). ``remove=True`` (uninstall / disable): take
    the team's members off the crew team, deleting the team when
    ``delete_if_empty`` and it is then empty.

    Never fails a lifecycle op: a missing gateway (bare test host) or any error
    degrades to a hint-shaped result so the filesystem change still stands.
    """
    paths = _paths(ctx)
    # Rebuild any captain from its CURRENT base first (a Kiro Crew upgrade may
    # have changed the conductor's tools or MCP server paths). File-only and
    # never raises; a no-op when nothing changed.
    captains_res: dict = {}
    if not remove:
        try:
            captains_res = team_service.refresh_captains(paths, code)
        except Exception as exc:  # noqa: BLE001 — never fail a lifecycle op
            captains_res = {"errors": {"*": f"captain refresh skipped: {exc}"}}
    gw = crewmates.live_gateway()
    if gw is None:
        return {
            "registered": False,
            "captains": captains_res,
            "hint": "Kiro Crew gateway functions are not available in this "
            "process; open the Crew Members page to refresh the roster.",
        }
    try:
        team_name = team_service.team_display_name(paths, code)
        stored_id = team_service.get_crew_team_id(paths, code)
        async with crewmates.hold_config_lock(gw):
            if remove:
                names = team_service.all_member_names(paths, code)
                # Drop THIS team's crew records from config.json too. Registration
                # created them (owner source="kirocrew"); without removing them on
                # uninstall, Team Hub's own _config_agent_keys keeps reading the
                # leftover entries and a reinstall is refused with
                # "name ... collides with: config.json crew". Only this team's
                # member names are passed, so no other team/user agent is touched.
                deregistered = crewmates.deregister_members(gw, names)
                if not stored_id:
                    return {
                        "registered": True,
                        "removed": [],
                        "team": None,
                        "crew_records_removed": deregistered,
                    }
                team_res = crewmates.remove_from_team(
                    gw, stored_id, names, delete_if_empty=delete_if_empty
                )
                if team_res.get("deleted"):
                    team_service.set_crew_team_id(paths, code, None)
                return {
                    "registered": True,
                    "team": team_res,
                    "crew_records_removed": deregistered,
                }

            specs = team_service.member_specs_for_team(paths, code)
            saved_team = team_service.read_record(paths).get("teams", {}).get(code, {})
            chosen_workspace = workspace or saved_team.get("workspace") or "default"
            member_res = crewmates.register_members(gw, specs, workspace=chosen_workspace)
            workspace_res = None
            if reassign_workspace:
                if gw.bind_workspace is None:
                    raise crewmates.CrewmateError("This gateway cannot assign a team workspace")
                names = [s.name for s in specs if s.name in gw.agent_names(gw.load_config())]
                changed = await asyncio.to_thread(gw.bind_workspace, names, chosen_workspace)
                workspace_res = {"workspace": chosen_workspace, "changed": changed}
            if workspace is not None:
                record = team_service.read_record(paths)
                record["teams"][code]["workspace"] = chosen_workspace
                team_service._write_record(paths, record)
            # Restore a saved star / (re)write team.yml triggers on rows that
            # already existed (idempotent re-register, or a star saved while a
            # member was parked and is now live again). Edits the EXISTING
            # owner row's starred/triggers fields only -- never its source --
            # so no sync-shape row is produced. Hand-edited triggers are kept.
            # Runs under the lock we already hold (nullcontext) so it does not
            # re-lock.
            from contextlib import nullcontext

            crew_fields = team_service.apply_team_crew_fields(
                paths, code, lock=nullcontext()
            )
            live_names = [s.name for s in specs if s.live]
            parked_names = [s.name for s in specs if not s.live]
            team_res = crewmates.ensure_team(
                gw, team_name, live_names, stored_team_id=stored_id
            )
            new_id = team_res.get("team_id")
            if new_id and new_id != stored_id:
                team_service.set_crew_team_id(paths, code, new_id)
            # A member that just went PARKED (sub-team/team disable) is removed
            # from the crew team; its agent spec is already parked off disk, so
            # the roster row is pruned by Kiro Crew's own reconcile, but the
            # team entry would otherwise linger. Never delete the team here
            # (that is the uninstall path), and never touch a non-member.
            removed = {}
            if parked_names and new_id:
                removed = crewmates.remove_from_team(
                    gw, new_id, parked_names, delete_if_empty=False
                )
        return {
            "registered": True,
            "captains": captains_res,
            "members": member_res,
            "crew_fields": crew_fields,
            "team": team_res,
            "parked_removed": removed,
            "workspace_assignment": workspace_res,
        }
    except crewmates.CrewmateError as exc:
        return {"registered": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 — never fail a lifecycle op
        return {"registered": False, "error": f"crewmate registration skipped: {exc}"}


# --- sources ---------------------------------------------------------------


async def handle_sources_list(request, ctx):
    return _json({"sources": team_service.list_sources(_paths(ctx))})


async def handle_sources_add(request, ctx):
    body = await _read_json(request)
    loc = (body.get("location") or "").strip()
    if not loc:
        return _json({"ok": False, "error": "location is required"}, status=400)
    try:
        sources = team_service.add_source(_paths(ctx), loc, body.get("kind"))
    except team_service.TeamError as exc:
        return _json({"ok": False, "error": str(exc)}, status=400)
    return _json({"ok": True, "sources": sources})


async def handle_sources_remove(request, ctx):
    body = await _read_json(request)
    loc = (body.get("location") or "").strip()
    sources = team_service.remove_source(_paths(ctx), loc)
    return _json({"ok": True, "sources": sources})


async def handle_sources_reorder(request, ctx):
    body = await _read_json(request)
    order = body.get("order") or []
    sources = team_service.reorder_sources(_paths(ctx), [str(x) for x in order])
    return _json({"ok": True, "sources": sources})


# --- validate (dry run) ----------------------------------------------------


async def handle_validate(request, ctx):
    paths = _paths(ctx)
    sources = team_service.list_sources(paths)
    record = team_service.read_record(paths)
    batch_names: set[str] = set()
    batch_codes: set[str] = set()
    out = []
    for src in sources:
        entry = {"location": src.get("location"), "kind": src.get("kind")}
        try:
            staged = team_service.fetch_to_staging(paths, src)
            m = team_service.load_manifest(staged)
            verrs = team_service.validate_manifest(m)
            entry["code"] = m.code
            entry["members"] = m.member_names
            if verrs:
                entry.update(valid=False, errors=verrs)
            else:
                collisions = team_service.collision_check(
                    paths, m, record, batch_names=batch_names, batch_codes=batch_codes
                )
                entry.update(valid=not collisions, collisions=collisions)
                if not collisions:
                    batch_names.update(m.member_names)
                    batch_codes.add(m.code)
        except team_service.TeamError as exc:
            entry.update(valid=False, errors=[str(exc)])
        out.append(entry)
    return _json({"sources": out})


# --- install ---------------------------------------------------------------


async def handle_install(request, ctx):
    body = await _read_json(request)
    selections = body.get("selections") or {}
    if not isinstance(selections, dict):
        return _json({"ok": False, "error": "selections must be an object"}, status=400)
    gw = crewmates.live_gateway()
    requested = []
    for selection in selections.values():
        if not isinstance(selection, dict):
            return _json({"ok": False, "error": "each selection must be an object"}, status=400)
        if "workspace" in selection:
            workspace = selection["workspace"]
            if not isinstance(workspace, str) or not workspace.strip():
                return _json({"ok": False, "error": "Choose a workspace"}, status=400)
            requested.append(workspace)
    if requested:
        if gw is None or gw.list_workspaces is None:
            return _json({"ok": False, "error": "Workspace configuration is unavailable"}, status=503)
        known = {w["name"] for w in await asyncio.to_thread(gw.list_workspaces)}
        unknown = set(requested) - known
        if unknown:
            return _json({"ok": False, "error": "Unknown workspace: " + ", ".join(sorted(unknown))}, status=400)
    paths = _paths(ctx)
    sources = team_service.list_sources(paths)
    try:
        staged = [team_service.fetch_to_staging(paths, s) for s in sources]
    except team_service.TeamError as exc:
        return _json({"ok": False, "error": str(exc)}, status=400)
    result = team_service.install_batch(
        paths, staged, selections=selections
    )
    # Register each successfully-installed team's enabled members as owner
    # crewmates (triggers + star + avatar set at create) and group them in a
    # Kiro Crew crew team.
    registrations = {}
    for r in result["results"]:
        if r.get("ok") and r.get("code"):
            workspace = selections.get(r["code"], {}).get("workspace")
            registrations[r["code"]] = await _register_crewmates(ctx, r["code"], workspace=workspace)
    result["ok"] = any(r.get("ok") for r in result["results"])
    result["registrations"] = registrations
    return _json(result)


async def handle_workspaces(request, ctx):
    gw = crewmates.live_gateway()
    if gw is None or gw.list_workspaces is None:
        return _json({"ok": False, "error": "Workspace configuration is unavailable"}, status=503)
    return _json({"workspaces": await asyncio.to_thread(gw.list_workspaces)})


async def handle_workspace_create(request, ctx):
    # Reuse the owner's real request and the host's complete validation and
    # authorisation. Never fabricate an owner identity or bypass its refusal.
    from kiro_crew.dashboard.file_api.workspaces import api_workspaces_create

    return await api_workspaces_create(request)


async def handle_workspace_update(request, ctx):
    # Preserve the real owner request and native path/collision checks.
    from kiro_crew.dashboard.file_api.workspaces import api_workspaces_update

    return await api_workspaces_update(request)


async def handle_team_workspace(request, ctx):
    body = await _read_json(request)
    code, workspace = body.get("code"), body.get("workspace")
    if not isinstance(code, str) or not isinstance(workspace, str):
        return _json({"ok": False, "error": "code and workspace are required"}, status=400)
    if code not in team_service.read_record(_paths(ctx)).get("teams", {}):
        return _json({"ok": False, "error": "Team is not installed"}, status=404)
    gw = crewmates.live_gateway()
    if gw is None or gw.list_workspaces is None:
        return _json({"ok": False, "error": "Workspace configuration is unavailable"}, status=503)
    if workspace not in {w["name"] for w in await asyncio.to_thread(gw.list_workspaces)}:
        return _json({"ok": False, "error": "Unknown workspace"}, status=400)
    result = await _register_crewmates(ctx, code, workspace=workspace, reassign_workspace=True)
    return _json({"ok": bool(result.get("registered")), **result}, status=200 if result.get("registered") else 409)


# --- installed teams + lifecycle -------------------------------------------


async def handle_teams_list(request, ctx):
    """GET /teams — installed teams with live stars AND self-repair state.

    Each team carries ``self_repair`` = {missing_members, team_drift, show_banner,
    checked_at, action, auto_repair?} so the UI renders the "N members missing"
    banner and the "last checked" line. ``kirocrew_version`` (the version Team
    Hub last saw) is returned at the top level. The self-repair read never
    fails the listing: a missing/unreadable state file degrades to no banner.
    """
    paths = _paths(ctx)
    record = team_service.record_with_live_stars(paths)
    try:
        view = self_repair.self_repair_view(paths)
        record["kirocrew_version"] = view.get("kirocrew_version")
        per_team = view.get("teams", {}) if isinstance(view.get("teams"), dict) else {}
        for code, team in record.get("teams", {}).items():
            team["self_repair"] = per_team.get(code, {})
    except Exception as exc:  # noqa: BLE001 — the listing must never fail on this
        record["self_repair_error"] = str(exc)
    return _json(record)


async def handle_star(request, ctx):
    """Star / un-star one team crew ``{code, name, starred}``."""
    body = await _read_json(request)
    paths = _paths(ctx)
    try:
        code, name, starred = body["code"], body["name"], bool(body.get("starred"))
    except KeyError as exc:
        return _json({"ok": False, "error": f"missing {exc}"}, status=400)
    res = await _under_config_lock(
        lambda lock: team_service.set_member_star(paths, code, name, starred, lock=lock),
        what="star",
    )
    return _json(res, status=200 if res.get("ok") else 400)


async def handle_repair(request, ctx):
    """POST /teams/repair {code} — re-apply an already-installed team IN PLACE.

    Repair now does a real in-place UPDATE from the team's recorded source, then
    re-registers the crewmates. In order:
      1. re-stage the source the install recorded for this team (fallback: the
         configured source whose manifest ``code`` matches), validate it;
      2. ``apply_team(update=True)`` — re-copy the payload, re-write every
         member/helper spec (updated or newly added), rebuild captains, remove
         the specs of agents dropped from the manifest, and merge the record
         (keeping ``installed_at``, sub-team enabled flags and user state);
      3. ``_register_crewmates`` — register any enabled member missing from the
         roster, restore a saved star / (re)write team.yml triggers on existing
         rows (hand edits kept), and adopt/create the Kiro Crew team.

    The response carries ``update`` = {written, added, removed, captains_built}
    so the UI can show what Repair delivered. A broken source leaves everything
    untouched (apply_team rolls back) and returns an error.
    """
    body = await _read_json(request)
    code = (body.get("code") or "").strip()
    if not code:
        return _json({"ok": False, "error": "code required"}, status=400)
    paths = _paths(ctx)
    if code not in team_service.read_record(paths).get("teams", {}):
        return _json({"ok": False, "error": f"team {code!r} is not installed"}, status=400)

    # 1 + 2: re-stage from the recorded source and update the team in place.
    # Best-effort: when no source can be re-staged (a team installed before the
    # source was recorded and no matching configured source, or the source is
    # gone), skip the file update and still re-register the crewmates, so Repair
    # never gets worse than the pre-update behaviour. A source that re-stages but
    # is INVALID still aborts (apply_team rolls back) and is reported.
    update: dict = {}
    update_skipped: str | None = None
    try:
        update = team_service.repair_team(paths, code)
    except team_service.TeamError as exc:
        msg = str(exc)
        if msg.startswith("could not re-stage"):
            update_skipped = msg
        else:
            # A real failure (invalid source / rolled-back write): report it.
            return _json({"ok": False, "code": code, "error": msg}, status=400)

    # 3: register/refresh crewmates (idempotent; never fails the op).
    res = await _register_crewmates(ctx, code)
    out = {"ok": True, "code": code, "update": update, "result": res}
    if update_skipped:
        # No source could be re-staged, so NO agent file was updated. Do not
        # present this as a plain success: the crewmates were re-registered but
        # the agents on disk are unchanged. Surface a clear, actionable warning
        # the UI shows prominently (``update_applied=False`` lets it render a
        # warning banner rather than the green "Repair done" line).
        out["update_applied"] = False
        out["warning"] = (
            "Repair could not update agents: no source recorded for this team. "
            "Add its source in Sources, then Repair again."
        )
        out["update_skipped"] = update_skipped
    else:
        out["update_applied"] = True
    return _json(out)


# ``/teams/reapply`` is kept as an ALIAS of Repair so the Oct-1 UI / any caller
# that still posts to it keeps working; Repair is a strict superset.
handle_reapply = handle_repair


async def handle_subteam(request, ctx):
    body = await _read_json(request)
    try:
        res = team_service.set_subteam_enabled(
            _paths(ctx), body["code"], body["subteam"], bool(body.get("enabled"))
        )
    except (team_service.TeamError, KeyError) as exc:
        return _json({"ok": False, "error": str(exc)}, status=400)
    res["crewmates"] = await _register_crewmates(ctx, body["code"])
    return _json(res)


async def handle_team_enable(request, ctx):
    body = await _read_json(request)
    try:
        res = team_service.set_team_enabled(
            _paths(ctx), body["code"], bool(body.get("enabled"))
        )
    except (team_service.TeamError, KeyError) as exc:
        return _json({"ok": False, "error": str(exc)}, status=400)
    if body.get("enabled"):
        res["crewmates"] = await _register_crewmates(ctx, body["code"])
    else:
        # Whole team disabled: take all its members off the crew team (keep the
        # team itself so re-enable re-populates it).
        res["crewmates"] = await _register_crewmates(ctx, body["code"], remove=True)
    return _json(res)


async def handle_uninstall(request, ctx):
    body = await _read_json(request)
    code = body.get("code")
    # Remove the team's crewmates from the crew team (deleting the team when it
    # is then empty) BEFORE the specs are deleted off disk, so the names still
    # resolve for the removal.
    pre = {}
    try:
        if code and code in team_service.read_record(_paths(ctx)).get("teams", {}):
            pre = await _register_crewmates(ctx, code, remove=True, delete_if_empty=True)
    except Exception:  # noqa: BLE001 — never block the uninstall
        pre = {"registered": False}
    try:
        res = team_service.uninstall_team(
            # Default to deleting the team files: a missing purge_payload means
            # True, and only an explicit false (the "keep team files" opt-out)
            # preserves ~/.kiro/teams/<code>.
            _paths(ctx), body["code"], purge_payload=bool(body.get("purge_payload", True))
        )
    except (team_service.TeamError, KeyError) as exc:
        return _json({"ok": False, "error": str(exc)}, status=400)
    res["crewmates"] = pre
    return _json(res)


# --- per-member details ----------------------------------------------------


async def handle_members(request, ctx):
    """Per-member "what / when / tools / limits / helpers / skills" for one team.

    ``?code=<code>`` reads an INSTALLED team; ``?source=<path-or-git-url>`` reads
    a (not-yet-installed) source repo so a user can see what a repo would install
    before installing it. Exactly one of the two is required.
    """
    code = _query(request, "code") or None
    source = _query(request, "source") or None
    if not code and not source:
        return _json({"error": "code or source query param required"}, status=400)
    try:
        data = member_details.member_details(_paths(ctx), code=code, source=source)
    except team_service.TeamError as exc:
        return _json({"error": str(exc)}, status=400)
    return _json(data)


# --- runs (unchanged) ------------------------------------------------------


async def handle_list_runs(request, ctx):
    return _json({"runs": run_service.list_runs(_config(ctx))})


async def handle_run_detail(request, ctx):
    workflow = _query(request, "workflow")
    run = _query(request, "run")
    if not workflow or not run:
        return _json({"error": "workflow and run query params required"}, status=400)
    detail = run_service.get_run(workflow, run, _config(ctx))
    if detail is None:
        return _json({"error": "run not found"}, status=404)
    return _json(detail)


async def handle_run_artifact(request, ctx):
    workflow = _query(request, "workflow")
    run = _query(request, "run")
    name = _query(request, "name")
    if not workflow or not run or not name:
        return _json({"error": "workflow, run and name query params required"}, status=400)
    artifact = run_service.read_artifact(workflow, run, name, _config(ctx))
    if artifact is None:
        return _json({"error": "artifact not found"}, status=404)
    return _json(artifact)


# --- transport helpers (aiohttp-shaped, defensive) ---


def _query(request, key: str) -> str:
    try:
        return request.query.get(key, "")
    except AttributeError:
        return ""


async def _read_json(request) -> dict:
    try:
        return await request.json()
    except Exception:  # noqa: BLE001
        try:
            raw = await request.text()
            return json.loads(raw) if raw else {}
        except Exception:  # noqa: BLE001
            return {}


def register_routes(ctx):
    """Return the app's routes. Paths are relative to /api/apps/team-hub."""
    try:
        from kiro_crew.apps.route_registry import AppRoute  # type: ignore
    except Exception:  # noqa: BLE001
        def AppRoute(method, path, handler):  # type: ignore
            return {"method": method, "path": path, "handler": handler}

    return [
        AppRoute("GET", "/workspaces", handle_workspaces),
        AppRoute("POST", "/workspaces", handle_workspace_create),
        AppRoute("PUT", "/workspaces/{name}", handle_workspace_update),
        AppRoute("POST", "/teams/workspace", handle_team_workspace),
        AppRoute("GET", "/teams/sources", handle_sources_list),
        AppRoute("POST", "/teams/sources", handle_sources_add),
        AppRoute("DELETE", "/teams/sources", handle_sources_remove),
        AppRoute("POST", "/teams/sources/reorder", handle_sources_reorder),
        AppRoute("POST", "/teams/validate", handle_validate),
        AppRoute("POST", "/teams/install", handle_install),
        AppRoute("GET", "/teams", handle_teams_list),
        AppRoute("POST", "/teams/repair", handle_repair),
        # Alias kept so the Oct-1 "Re-apply" caller keeps working.
        AppRoute("POST", "/teams/reapply", handle_reapply),
        AppRoute("POST", "/teams/star", handle_star),
        AppRoute("POST", "/teams/subteam", handle_subteam),
        AppRoute("POST", "/teams/enable", handle_team_enable),
        AppRoute("POST", "/teams/uninstall", handle_uninstall),
        AppRoute("GET", "/teams/members", handle_members),
        AppRoute("GET", "/runs", handle_list_runs),
        AppRoute("GET", "/runs/detail", handle_run_detail),
        AppRoute("GET", "/runs/artifact", handle_run_artifact),
    ]
