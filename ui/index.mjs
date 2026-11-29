// team-hub Kiro Crew app — dashboard UI entry (ESM default export).
//
// Two pages:
//   /teams  — the round-2 Teams model (replaces Packs). Add team repos (local
//             path or git URL) to an ORDERED source list, validate them against
//             FORMAT v1 + collision pre-check, install the ordered selection
//             (with optional sub-team picks and per-member private-memory
//             opt-in), then manage installed teams: enable/disable per team and
//             per sub-team, uninstall with confirm.
//   /runs   — read-only view of outputs/runs/*/workflow-state.yml + audit-trace.
//
// All data comes from the app backend at /api/apps/team-hub/*.

import { useState, useEffect, useRef } from "react";
import { jsx as _jsx, jsxs as _jsxs } from "react/jsx-runtime";

const API = "/api/apps/team-hub";

async function apiGet(path) {
  const res = await fetch(`${API}${path}`, { headers: { accept: "application/json" } });
  if (!res.ok) throw new Error(`GET ${path} -> ${res.status}`);
  return res.json();
}

async function apiReq(method, path, body) {
  const res = await fetch(`${API}${path}`, {
    method,
    headers: { "content-type": "application/json" },
    body: body == null ? undefined : JSON.stringify(body),
  });
  return res.json();
}
const apiPost = (p, b) => apiReq("POST", p, b);
const apiDelete = (p, b) => apiReq("DELETE", p, b);

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k === "html") node.innerHTML = v;
    else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) node.setAttribute(k, v);
  }
  for (const c of children) {
    if (c == null || c === false) continue;
    node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
  }
  return node;
}

// --------------------------------------------------------------------------
// Member details — expandable "what it does / when it is used / limits" cards
// --------------------------------------------------------------------------

// Build one expandable card per member/helper from a `members` array (the shape
// returned by GET /teams/members). `title` is shown above the list. Everything
// is plain, short wording for non-native English readers.
function renderMemberCards(members) {
  const wrap = el("div", { class: "members-wrap" });
  if (!members || !members.length) {
    wrap.appendChild(el("p", { class: "muted" }, "No members found."));
    return wrap;
  }
  for (const m of members) {
    const isHelper = m.role === "helper";
    // captain | lead come from team.yml; plain members/helpers keep their role.
    const badge = isHelper ? "helper" : (m.team_role || "member");

    // Collapsed header: name, role badge, one-line description.
    const head = el("summary", { class: "member-summary" },
      el("span", { class: "member-name" }, m.name),
      el("span", { class: `role-badge ${badge}` }, badge),
      el("span", { class: "member-desc muted" }, m.description || ""));

    const body = el("div", { class: "member-body" });

    // 1. What it does
    body.appendChild(el("div", { class: "detail-row" },
      el("div", { class: "detail-label" }, "What it does"),
      el("div", { class: "detail-val" }, m.description || "No description.")));

    // 2. When it is used
    const whenVal = el("div", { class: "detail-val" });
    whenVal.appendChild(el("div", {}, m.when_line || ""));
    if (!isHelper && m.triggers && m.triggers.length) {
      whenVal.appendChild(el("div", { class: "sub-label" }, "Triggered by:"));
      whenVal.appendChild(el("ul", { class: "plain-list" },
        ...m.triggers.map((t) => el("li", {}, t))));
    }
    if (m.subteam_names && m.subteam_names.length) {
      whenVal.appendChild(el("div", { class: "muted small" },
        `Sub-teams: ${m.subteam_names.join(", ")}`));
    }
    body.appendChild(el("div", { class: "detail-row" },
      el("div", { class: "detail-label" }, "When it is used"), whenVal));

    // 3. What it can do (tools in plain words + raw id small)
    const toolsVal = el("div", { class: "detail-val" });
    if (m.tools && m.tools.length) {
      toolsVal.appendChild(el("ul", { class: "plain-list" },
        ...m.tools.map((t) => el("li", {},
          el("span", {}, t.label),
          el("span", { class: "raw-id muted" }, ` ${t.id}`)))));
    } else {
      toolsVal.appendChild(el("span", { class: "muted" }, "No tools declared."));
    }
    body.appendChild(el("div", { class: "detail-row" },
      el("div", { class: "detail-label" }, "What it can do"), toolsVal));

    // 4. Limits
    const lim = m.limits || {};
    const limVal = el("div", { class: "detail-val" });
    const addLimitList = (label, items) => {
      if (items && items.length) {
        limVal.appendChild(el("div", { class: "sub-label" }, label));
        limVal.appendChild(el("ul", { class: "plain-list mono" },
          ...items.map((x) => el("li", {}, x))));
      }
    };
    addLimitList("Allowed commands:", lim.allowed_commands);
    addLimitList("Allowed write paths:", lim.allowed_write_paths);
    addLimitList("Allowed network hosts:", lim.allowed_network_hosts);
    if (!(lim.allowed_commands || []).length &&
        !(lim.allowed_write_paths || []).length &&
        !(lim.allowed_network_hosts || []).length) {
      limVal.appendChild(el("span", { class: "muted" },
        "No command, write-path or network limits declared."));
    } else {
      limVal.appendChild(el("div", { class: "muted small" },
        lim.note || "The Backbone hook blocks anything outside these lists."));
    }
    body.appendChild(el("div", { class: "detail-row" },
      el("div", { class: "detail-label" }, "Limits"), limVal));

    // 5. Hands work to (members only, when present)
    if (m.hands_to && m.hands_to.length) {
      const handsVal = el("div", { class: "detail-val" },
        el("ul", { class: "plain-list" },
          ...m.hands_to.map((h) => el("li", {},
            el("span", { class: "member-name" }, h.name),
            el("span", { class: "muted" }, h.description ? ` — ${h.description}` : "")))));
      body.appendChild(el("div", { class: "detail-row" },
        el("div", { class: "detail-label" }, "Hands work to"), handsVal));
    }

    // 6. Skills (count + collapsed list of name — description)
    if (m.skills && m.skills.length) {
      const skillsDetails = el("details", { class: "skills-details" },
        el("summary", {}, `Skills (${m.skills_count})`),
        el("ul", { class: "plain-list" },
          ...m.skills.map((s) => el("li", {},
            el("span", { class: "skill-name" }, s.name),
            el("span", { class: "muted" }, s.description ? ` — ${s.description}` : "")))));
      body.appendChild(el("div", { class: "detail-row" },
        el("div", { class: "detail-label" }, "Skills"), skillsDetails));
    } else {
      body.appendChild(el("div", { class: "detail-row" },
        el("div", { class: "detail-label" }, "Skills"),
        el("div", { class: "detail-val muted" }, "None.")));
    }

    wrap.appendChild(el("details", { class: "member-card" }, head, body));
  }
  return wrap;
}

// Load member details for a team (installed by `code`, or a source repo) and
// render them into `target`, with a one-shot cache on the DOM node.
async function loadAndRenderMembers(target, query) {
  target.innerHTML = "";
  target.appendChild(el("p", { class: "muted" }, "Loading members…"));
  try {
    const data = await apiGet(`/teams/members?${query}`);
    target.innerHTML = "";
    target.appendChild(renderMemberCards(data.members));
  } catch (e) {
    target.innerHTML = "";
    target.appendChild(el("p", { class: "status" }, `Failed to load members: ${e.message}`));
  }
}

// --------------------------------------------------------------------------
// Teams page
// --------------------------------------------------------------------------

async function renderTeams(root) {
  root.innerHTML = "";
  root.appendChild(el("h1", {}, "Team Hub — Teams"));
  root.appendChild(
    el("p", { class: "muted" },
      "Install crew-member teams from git repos (one repo per team). Add sources in the order " +
      "you want them installed; each repo is validated and collision-checked before anything is written. " +
      "Teams install GLOBALLY (usable on any repo) — not into a project folder.")
  );

  const status = el("div", { class: "status" });
  root.appendChild(status);

  // ---- Sources section --------------------------------------------------
  const sourcesWrap = el("div", { class: "section" });
  root.appendChild(sourcesWrap);

  // ---- Installed teams section -----------------------------------------
  const installedWrap = el("div", { class: "section" });
  root.appendChild(installedWrap);

  let validationBySource = {}; // location -> validation entry
  // Keep drafts across tab remounts/reloads, not only refreshSources calls.
  const draftStorageKey = "team-hub:workspace-drafts";
  let savedDrafts = {};
  try { savedDrafts = JSON.parse(window.sessionStorage.getItem(draftStorageKey) || "{}"); } catch {}
  const workspaceDrafts = new Map(Object.entries(savedDrafts || {}));
  const saveWorkspaceDrafts = () => {
    try { window.sessionStorage.setItem(draftStorageKey, JSON.stringify(Object.fromEntries(workspaceDrafts))); } catch {}
  };
  let workspaceOptions = [];
  let installedCodes = new Set();
  let installedTeams = {};

  function workspacePicker(key, current = "", teamCode = null) {
    const draft = workspaceDrafts.get(key) || { selected: current, name: "", dir: "" };
    workspaceDrafts.set(key, draft);
    const box = el("div", { class: "workspace-picker" });
    const select = el("select", { class: "target-input", "aria-label": "Team workspace" });
    select.appendChild(el("option", { value: "" }, "Keep existing assignments (new mates: default)"));
    for (const w of workspaceOptions) select.appendChild(el("option", { value: w.name }, `${w.name} — ${w.path}`));
    select.appendChild(el("option", { value: "__new__" }, "Create a workspace…"));
    select.value = draft.selected;
    const name = el("input", { type: "text", class: "target-input", placeholder: "roc", "aria-label": "New workspace name", value: draft.name });
    const dir = el("input", { type: "text", class: "target-input", placeholder: "Existing or new directory", "aria-label": "New workspace directory", value: draft.dir });
    const note = el("div", { class: "muted small", role: "status" });
    const rememberName = () => {
      // Accept a pasted folder path in either field, showing the split before save.
      if (/^(\/|[A-Za-z]:[\\/])/.test(name.value.trim()) && !dir.value.trim()) {
        dir.value = name.value.trim();
        name.value = dir.value.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || "";
        draft.dir = dir.value;
      }
      draft.name = name.value;
      draft.manualName = Boolean(name.value.trim());
      note.textContent = "";
      saveWorkspaceDrafts();
      updateCreateLabel();
    };
    const rememberDirectory = () => {
      draft.dir = dir.value;
      const suggested = dir.value.trim().replace(/[\\/]+$/, "").split(/[\\/]/).pop() || "";
      if ((!draft.name || !draft.manualName) && /^[A-Za-z0-9_-]+$/.test(suggested)) {
        name.value = suggested;
        draft.name = suggested;
      }
      note.textContent = "";
      saveWorkspaceDrafts();
      updateCreateLabel();
    };
    for (const event of ["input", "change"]) {
      name.addEventListener(event, rememberName);
      dir.addEventListener(event, rememberDirectory);
    }
    const create = el("button", { class: "link-btn", type: "button" });
    const updateCreateLabel = () => {
      const exists = workspaceOptions.some(w => w.name === name.value.trim());
      create.textContent = `${exists ? "Save workspace" : "Create workspace"}${teamCode ? " and assign mates" : ""}`;
    };
    updateCreateLabel();
    const form = el("div", { class: "workspace-create" },
      el("label", {}, "Workspace name", name),
      el("label", {}, "Directory", dir), create);
    const visibility = () => { form.hidden = select.value !== "__new__"; };
    select.addEventListener("change", () => { draft.selected = select.value; saveWorkspaceDrafts(); visibility(); });
    create.addEventListener("click", async () => {
      // Read live values as well: autofill/dictation may omit an input event.
      rememberName();
      rememberDirectory();
      if (!name.value.trim()) { note.textContent = "Enter a workspace name."; return; }
      if (!dir.value.trim()) { note.textContent = "Enter the workspace directory."; dir.focus(); return; }
      create.disabled = true;
      try {
        const payload = { name: name.value.trim() };
        if (dir.value.trim()) payload.dir = dir.value.trim();
        const existing = workspaceOptions.find(w => w.name === payload.name);
        const out = existing
          ? await apiReq("PUT", `/workspaces/${encodeURIComponent(payload.name)}`, { dir: payload.dir })
          : await apiPost("/workspaces", payload);
        if (out.error || out.ok === false) throw new Error(out.error || "Workspace creation failed");
        const loaded = await apiGet("/workspaces");
        workspaceOptions = loaded.workspaces || [];
        const w = workspaceOptions.find(w => w.name === (out.name || payload.name));
        if (!w) throw new Error("Workspace was created but could not be confirmed. Reload the page.");
        select.insertBefore(el("option", { value: w.name }, `${w.name} — ${w.path}`), select.lastChild);
        select.value = w.name;
        draft.selected = w.name;
        saveWorkspaceDrafts();
        visibility();
        if (teamCode) {
          const assigned = await apiPost("/teams/workspace", { code: teamCode, workspace: w.name });
          if (!assigned.ok) throw new Error(`Workspace saved; mate assignment failed: ${assigned.error || "unknown error"}`);
          note.textContent = `${teamCode}: workspace ${w.name} (${w.path}) saved and assigned to all registered mates. Reopen their chats.`;
        } else note.textContent = "Workspace ready. Install or Apply workspace to assign the mates.";
      } catch (e) { note.textContent = e.message; }
      finally { create.disabled = false; }
    });
    visibility();
    box.append(el("label", {}, "Workspace for this team", select), form, note);
    return { box, value: () => {
      if (draft.selected === "__new__") throw new Error("Create the workspace before installing or applying it.");
      return draft.selected;
    } };
  }

  async function refreshSources() {
    sourcesWrap.innerHTML = "";
    sourcesWrap.appendChild(el("h2", {}, "Team repo sources (install order)"));

    const addRow = el("div", { class: "add-row" });
    const input = el("input", {
      type: "text", class: "target-input",
      placeholder: "local path  OR  https://…/crew-team-sopra.git",
      "aria-label": "Team repo source (path or git URL)",
    });
    const addBtn = el("button", { class: "install-btn" }, "Add source");
    addBtn.addEventListener("click", async () => {
      const loc = input.value.trim();
      if (!loc) return;
      addBtn.disabled = true;
      const out = await apiPost("/teams/sources", { location: loc });
      if (out.ok === false) status.textContent = `Add failed: ${out.error}`;
      input.value = "";
      addBtn.disabled = false;
      await refreshSources();
    });
    addRow.appendChild(input);
    addRow.appendChild(addBtn);
    sourcesWrap.appendChild(addRow);

    let sources = [];
    try {
      ({ sources } = await apiGet("/teams/sources"));
    } catch (e) {
      status.textContent = `Failed to load sources: ${e.message}`;
      return;
    }
    if (!sources.length) {
      sourcesWrap.appendChild(el("p", { class: "muted" }, "No sources yet. Add a team repo above."));
    }

    try {
      const out = await apiGet("/workspaces");
      workspaceOptions = out.workspaces || [];
      const installed = await apiGet("/teams");
      installedTeams = installed.teams || {};
      installedCodes = new Set(Object.keys(installedTeams));
    } catch (e) {
      status.textContent = `Cannot load workspaces: ${e.message}. Installation is paused.`;
      return;
    }
    const sourceWorkspacePickers = new Map();

    const list = el("ol", { class: "source-list" });
    sources.forEach((src, i) => {
      const v = validationBySource[src.location];
      const installedCode = Object.keys(installedTeams).find(code => installedTeams[code].source === src.location);
      const picker = workspacePicker(src.location, "", installedCode || null);
      sourceWorkspacePickers.set(src.location, picker);
      const statusChip = v
        ? el("span", { class: v.valid ? "chip ok" : "chip bad" },
            v.valid ? `valid: ${v.code} (${(v.members || []).length} members)` :
              `invalid: ${(v.errors || v.collisions || []).length} issue(s)`)
        : el("span", { class: "chip muted" }, "not validated");

      const up = el("button", { class: "icon-btn", title: "Move up" }, "↑");
      const down = el("button", { class: "icon-btn", title: "Move down" }, "↓");
      const rm = el("button", { class: "icon-btn", title: "Remove" }, "✕");
      up.disabled = i === 0;
      down.disabled = i === sources.length - 1;
      const reorder = async (from, to) => {
        const order = sources.map((s) => s.location);
        const [m] = order.splice(from, 1);
        order.splice(to, 0, m);
        await apiPost("/teams/sources/reorder", { order });
        await refreshSources();
      };
      up.addEventListener("click", () => reorder(i, i - 1));
      down.addEventListener("click", () => reorder(i, i + 1));
      rm.addEventListener("click", async () => {
        await apiDelete("/teams/sources", { location: src.location });
        delete validationBySource[src.location];
        await refreshSources();
      });

      const details = (v && (v.errors || v.collisions))
        ? el("ul", { class: "issue-list" },
            ...(v.errors || v.collisions || []).map((e) => el("li", {}, e)))
        : null;

      // After a successful validation, let the user preview what this repo
      // would install (its members and helpers) BEFORE installing.
      let preview = null;
      if (v && v.valid) {
        const previewBox = el("div", { class: "members-box" });
        preview = el("details", { class: "members-panel" },
          el("summary", {}, "Preview members — what each can do and when it is used"),
          previewBox);
        let pLoaded = false;
        preview.addEventListener("toggle", () => {
          if (preview.open && !pLoaded) {
            pLoaded = true;
            loadAndRenderMembers(previewBox, `source=${encodeURIComponent(src.location)}`);
          }
        });
      }

      list.appendChild(
        el("li", { class: "source-item" },
          el("div", { class: "source-head" },
            el("span", { class: "source-loc" }, `${src.location}`),
            el("span", { class: "source-kind muted" }, ` [${src.kind}]`),
            statusChip,
            el("span", { class: "spacer" }),
            up, down, rm),
          details, picker.box, preview)
      );
    });
    sourcesWrap.appendChild(list);

    const actions = el("div", { class: "card-actions" });
    const validateBtn = el("button", { class: "link-btn" }, "Validate all");
    const installBtn = el("button", { class: "install-btn" }, "Install in order");
    validateBtn.addEventListener("click", async () => {
      validateBtn.disabled = true;
      validateBtn.textContent = "Validating…";
      const out = await apiPost("/teams/validate", {});
      validationBySource = {};
      for (const e of out.sources || []) validationBySource[e.location] = e;
      validateBtn.textContent = "Validate all";
      validateBtn.disabled = false;
      await refreshSources();
    });
    installBtn.addEventListener("click", async () => {
      installBtn.disabled = true;
      installBtn.textContent = "Installing…";
      // selections: honor per-source sub-team / private-memory picks from the
      // validation entries' member lists where present (default: all).
      try {
        // Resolve codes by validation; workspace drafts survive the refresh.
        const validation = await apiPost("/teams/validate", {});
        const selections = {};
        for (const src of sources) {
          const workspace = sourceWorkspacePickers.get(src.location).value();
          const entry = (validation.sources || []).find(v => v.location === src.location);
          if (!workspace && entry?.valid && !installedCodes.has(entry.code)) {
            throw new Error(`Choose a workspace for ${entry.code} before installing.`);
          }
          if (workspace && entry && entry.valid) selections[entry.code] = { workspace };
        }
        const out = await apiPost("/teams/install", { selections });
        status.textContent = "";
        if (out.error) status.textContent = out.error;
        renderInstallResult(status, out);
        validationBySource = {};
        await refreshSources();
        await refreshInstalled();
      } catch (e) { status.textContent = `Install failed: ${e.message}`; }
      finally { installBtn.textContent = "Install in order"; installBtn.disabled = false; }
    });
    if (sources.length) {
      actions.appendChild(validateBtn);
      actions.appendChild(installBtn);
    }
    sourcesWrap.appendChild(actions);
  }

  function renderInstallResult(target, out) {
    const box = el("div", { class: "install-result" });
    for (const r of out.results || []) {
      if (r.ok) {
        box.appendChild(el("div", { class: "chip ok" },
          `installed ${r.code}: ${(r.installed || []).join(", ")}`));
      } else if (r.stage === "collision") {
        box.appendChild(el("div", { class: "chip bad" },
          `refused ${r.code || r.repo}: ${(r.collisions || []).join("; ")}`));
      } else if (r.stage === "validate") {
        box.appendChild(el("div", { class: "chip bad" },
          `invalid ${r.code || r.repo}: ${(r.errors || []).join("; ")}`));
      } else {
        box.appendChild(el("div", { class: "chip bad" },
          `${r.stage} error ${r.code || r.repo}: ${r.error || ""}`));
      }
    }
    for (const [code, registration] of Object.entries(out.registrations || {})) {
      if (!registration.registered) box.appendChild(el("div", { class: "chip bad" },
        `${code}: mate registration incomplete — ${registration.error || registration.hint || "unknown error"}`));
    }
    if (out.sync && out.sync.synced === false && out.sync.hint) {
      box.appendChild(el("div", { class: "muted sync-hint" }, out.sync.hint));
    }
    target.appendChild(box);
  }

  async function refreshInstalled() {
    installedWrap.innerHTML = "";
    installedWrap.appendChild(el("h2", {}, "Installed teams"));
    let record = { teams: {} };
    try {
      record = await apiGet("/teams");
    } catch (e) {
      installedWrap.appendChild(el("div", { class: "status" }, `Failed to load: ${e.message}`));
      return;
    }
    const codes = Object.keys(record.teams || {});
    installedTeams = record.teams || {};
    installedCodes = new Set(codes);
    if (!codes.length) {
      installedWrap.appendChild(el("p", { class: "muted" }, "No teams installed yet."));
      return;
    }
    for (const code of codes) {
      const team = record.teams[code];
      const tile = typeof team.tile === "string" && /^#[0-9a-fA-F]{6}$/.test(team.tile)
        ? team.tile : null;
      const swatch = tile
        ? el("span", {
            class: "tile-swatch",
            title: `Avatar tile ${tile} — applied to every crew in this team`,
            style: `display:inline-block;width:14px;height:14px;border-radius:3px;` +
                   `margin-right:6px;vertical-align:middle;border:1px solid var(--border,#4443);` +
                   `background:${tile}`,
          })
        : el("span", {});
      const header = el("div", { class: "team-head" },
        swatch,
        el("strong", {}, `${team.name} `),
        el("span", { class: "muted" }, `(${code} · v${team.version})`),
        el("span", { class: "spacer" }));

      const teamToggle = el("label", { class: "toggle" },
        el("input", { type: "checkbox", ...(team.enabled ? { checked: "checked" } : {}) }),
        el("span", {}, team.enabled ? "enabled" : "disabled"));
      teamToggle.querySelector("input").addEventListener("change", async (ev) => {
        await apiPost("/teams/enable", { code, enabled: ev.target.checked });
        await refreshInstalled();
      });
      header.appendChild(teamToggle);
      const teamWorkspace = workspacePicker(`installed:${code}`, team.workspace || "", code);
      const applyWorkspace = el("button", { class: "link-btn", type: "button" }, "Apply workspace to all mates");
      applyWorkspace.addEventListener("click", async () => {
        applyWorkspace.disabled = true;
        try {
          const workspace = teamWorkspace.value();
          if (!workspace) throw new Error("Select a workspace for this team first.");
          const out = await apiPost("/teams/workspace", { code, workspace });
          if (!out.ok) throw new Error(out.error || "Workspace assignment failed");
          status.textContent = `${team.name}: all registered mates assigned to ${workspace}. Reopen their chats to use the new workspace.`;
          await refreshInstalled();
        } catch (e) { status.textContent = e.message; }
        finally { applyWorkspace.disabled = false; }
      });
      teamWorkspace.box.appendChild(applyWorkspace);

      const subWrap = el("div", { class: "subteams" });
      for (const [sub, sv] of Object.entries(team.subteams || {})) {
        const t = el("label", { class: "toggle sub" },
          el("input", { type: "checkbox", ...(sv.enabled ? { checked: "checked" } : {}) }),
          el("span", {}, sub));
        t.querySelector("input").addEventListener("change", async (ev) => {
          await apiPost("/teams/subteam", { code, subteam: sub, enabled: ev.target.checked });
          await refreshInstalled();
        });
        subWrap.appendChild(t);
      }

      const memberList = el("ul", { class: "member-list" });
      for (const [name, mm] of Object.entries(team.members || {})) {
        const on = !!mm.starred;
        const label = `${on ? "Unstar" : "Star"} ${name}` +
          (mm.live ? "" : " (parked: applied when it is enabled again)");
        const star = el("button", {
          class: on ? "star-btn on" : "star-btn",
          type: "button",
          title: label,
          "aria-label": label,
          "aria-pressed": on ? "true" : "false",
        }, on ? "★" : "☆");
        star.addEventListener("click", async () => {
          star.disabled = true;
          try {
            await apiPost("/teams/star", { code, name, starred: !on });
          } catch (e) {
            status.textContent = `Star failed for ${name}: ${e.message}`;
          }
          await refreshInstalled();
        });
        memberList.appendChild(
          el("li", { class: mm.live ? "member live" : "member parked" },
            star,
            el("span", { class: "member-name" }, name),
            el("span", { class: "member-meta muted" },
              ` ${mm.team_role || mm.role} · ${(mm.subteams || []).join("/")}${mm.private_memory ? " · private-mem" : ""}` +
              `${mm.live ? "" : " · parked"}`)));
      }

      const uninstallBtn = el("button", { class: "danger-btn" }, "Uninstall");
      const keep = el("label", { class: "toggle sub" },
        el("input", { type: "checkbox" }), el("span", {}, "keep team files (skills, rules, hook engine)"));
      uninstallBtn.addEventListener("click", async () => {
        if (!window.confirm(`Uninstall team "${team.name}" (${code})? ` +
          `Members with private memory will have their store ARCHIVED (re-attach needs the Crew Members UI).`)) return;
        const out = await apiPost("/teams/uninstall", {
          // Delete the team files by default; the opt-out box keeps them.
          code, purge_payload: !keep.querySelector("input").checked,
        });
        if (out.private_memory_archived && out.private_memory_archived.length) {
          status.textContent =
            `Archived private memory for: ${out.private_memory_archived.join(", ")}`;
        }
        await refreshInstalled();
      });

      // Expandable per-member details, loaded lazily on first open.
      const membersBox = el("div", { class: "members-box" });
      const membersPanel = el("details", { class: "members-panel" },
        el("summary", {}, "Show members — what each can do and when it is used"),
        membersBox);
      let loaded = false;
      membersPanel.addEventListener("toggle", () => {
        if (membersPanel.open && !loaded) {
          loaded = true;
          loadAndRenderMembers(membersBox, `code=${encodeURIComponent(code)}`);
        }
      });

      const repairBtn = el("button", { class: "link-btn", title:
        "Re-register this team's members as crewmates and group them in a Kiro " +
        "Crew team. Use after a Kiro Crew upgrade pruned the crew rows." },
        "Repair");
      repairBtn.addEventListener("click", async () => {
        repairBtn.disabled = true;
        const prev = repairBtn.textContent;
        repairBtn.textContent = "Repairing…";
        try {
          const out = await apiPost("/teams/repair", { code });
          const upd = (out && out.update) || {};
          const r = (out && out.result) || {};
          // Reset any prior warning styling so a later success is not red.
          status.style.color = "";
          // No source could be re-staged: NOTHING on disk changed. Show the
          // backend's clear, actionable warning prominently instead of a green
          // "Repair done" line, so the user is not misled into thinking the
          // agents were updated.
          if (out && out.update_applied === false) {
            status.style.color = "var(--danger, #b00020)";
            status.textContent = out.warning ||
              "Repair could not update agents: no source recorded for this team. " +
              "Add its source in Sources, then Repair again.";
            return;
          }
          // The in-place update summary comes first: what Repair delivered to
          // disk (updated/added members, removed drops, rebuilt captains).
          const updBits = [];
          const nWritten = (upd.written || []).length;
          const nAdded = (upd.added || []).length;
          const nRemoved = (upd.removed || []).length;
          const nCaps = (upd.captains_built || []).length;
          if (nWritten) updBits.push(`updated ${nWritten} agent${nWritten === 1 ? "" : "s"}`);
          if (nAdded) updBits.push(`added ${nAdded}`);
          if (nRemoved) updBits.push(`removed ${nRemoved}`);
          if (nCaps) updBits.push(`rebuilt ${nCaps} captain${nCaps === 1 ? "" : "s"}`);
          const updLine = updBits.length ? `Updated "${team.name}": ${updBits.join(", ")}. ` : "";
          if (r.registered === false) {
            status.textContent =
              `${updLine}Crew registration: ${r.error || r.hint || "nothing applied"}`;
          } else {
            const created = ((r.members || {}).created || []);
            const t = r.team || {};
            const cf = r.crew_fields || {};
            const where = t.created ? "created crew team" :
              (t.adopted ? "adopted crew team" : "updated crew team");
            const kept = (cf.triggers_kept_user_edit || []).length;
            status.textContent =
              `${updLine}Registered ${created.length} member(s), ` +
              `${where}${(t.added && t.added.length) ? ` (+${t.added.length} to team)` : ""}` +
              `${kept ? `, kept ${kept} hand-edited trigger(s)` : ""}.`;
          }
        } catch (e) {
          status.textContent = `Repair failed: ${e.message || e}`;
        } finally {
          repairBtn.disabled = false;
          repairBtn.textContent = prev;
          await refreshInstalled();
        }
      });

      // --- Self-repair banner + last-checked line (from GET /teams) ---------
      // ``team.self_repair`` is written by the on_startup check: it carries the
      // missing members, team drift, whether to show the banner, when it last
      // checked, and any auto-repair that ran. The banner tells Maintainer to click
      // Repair; after an upgrade auto-repair the check records it here instead.
      const sr = team.self_repair || {};
      const srBox = el("div", { class: "self-repair" });
      const missing = sr.missing_members || [];
      const drift = sr.team_drift || [];
      if (sr.show_banner && (missing.length || drift.length)) {
        const n = missing.length || drift.length;
        const what = missing.length
          ? `${n} member${n === 1 ? "" : "s"} missing from the crew list`
          : `${n} member${n === 1 ? "" : "s"} not on the crew team`;
        srBox.appendChild(el("div", { class: "banner warn" },
          el("span", {}, what +
            (missing.length ? ` (${missing.join(", ")})` : ` (${drift.join(", ")})`)),
          el("span", { class: "muted" }, " — click Repair to restore.")));
      }
      const ar = sr.auto_repair;
      if (ar && !ar.error) {
        srBox.appendChild(el("div", { class: "banner ok" },
          `Auto-repaired after the Kiro Crew upgrade` +
          (ar.to_version ? ` to ${ar.to_version}` : "") + "."));
      }
      if (sr.checked_at) {
        srBox.appendChild(el("div", { class: "muted last-checked" },
          `Last checked ${sr.checked_at}` +
          (sr.action ? ` · ${sr.action.replace(/_/g, " ")}` : "")));
      }

      installedWrap.appendChild(
        el("div", { class: "team-card" },
          header, subWrap, memberList, membersPanel, srBox,
          teamWorkspace.box,
          el("div", { class: "card-actions" }, repairBtn, keep, uninstallBtn)));
    }
  }

  await refreshSources();
  await refreshInstalled();
}

// --------------------------------------------------------------------------
// Runs page (read-only) — unchanged
// --------------------------------------------------------------------------

const STATUS_CLASS = {
  done: "s-done", complete: "s-done", completed: "s-done",
  running: "s-running", pending: "s-pending", todo: "s-pending", "": "s-pending",
  blocked: "s-blocked", failed: "s-blocked",
};

async function renderRuns(root) {
  root.innerHTML = "";
  root.appendChild(el("h1", {}, "Team Hub — Workflow Runs"));
  root.appendChild(
    el("p", { class: "muted" },
      "Read-only view of outputs/runs/*/workflow-state.yml and audit-trace.jsonl. " +
      "This page never dispatches or mutates a run.")
  );

  const status = el("div", { class: "status" });
  root.appendChild(status);
  const list = el("div", { class: "run-list" });
  root.appendChild(list);

  let runs = [];
  try {
    ({ runs } = await apiGet("/runs"));
  } catch (e) {
    status.textContent = `Failed to load runs: ${e.message}`;
    return;
  }
  if (!runs.length) {
    status.textContent = "No workflow runs found under outputs/runs/.";
    return;
  }
  status.textContent = `${runs.length} run(s).`;

  for (const run of runs) {
    const c = run.counts || {};
    const header = el("div", { class: "run-head" },
      el("strong", {}, `${run.workflow}`),
      el("span", { class: "muted" }, run.feature ? ` — ${run.feature}` : ""),
      el("span", { class: "run-id muted" }, ` ${run.run_id}`),
      el("span", { class: "counts" },
        `${c.done || 0} done · ${c.running || 0} running · ${c.pending || 0} pending · ${c.blocked || 0} blocked`));

    const stations = el("div", { class: "stations" });
    for (const st of run.stations || []) {
      const cls = STATUS_CLASS[(st.status || "").toLowerCase()] || "s-pending";
      stations.appendChild(
        el("span", { class: `station ${cls}`, title: st.gate ? `gate: ${st.gate}` : "" },
          `${st.id}${st.status ? ` (${st.status})` : ""}`));
    }

    const trace = el("pre", { class: "trace", style: "display:none" });
    const traceBtn = el("button", { class: "link-btn" },
      run.has_audit_trace ? "Show audit trace" : "No audit trace");
    if (run.has_audit_trace) {
      traceBtn.addEventListener("click", async () => {
        if (trace.style.display === "none") {
          const detail = await apiGet(
            `/runs/detail?workflow=${encodeURIComponent(run.workflow)}&run=${encodeURIComponent(run.run_id)}`);
          trace.textContent = (detail.audit_trace || [])
            .map((e) => `${e.timestamp || ""}  ${e.station || ""}  ${e.event || e.span_type || ""}` +
              (e.approval ? `  [${e.approval.decision} by ${e.approval.reviewer}]` : ""))
            .join("\n") || "(empty)";
          trace.style.display = "block";
          traceBtn.textContent = "Hide audit trace";
        } else {
          trace.style.display = "none";
          traceBtn.textContent = "Show audit trace";
        }
      });
    } else {
      traceBtn.disabled = true;
    }

    const outputs = el("div", { class: "run-outputs", style: "display:flex;gap:6px;flex-wrap:wrap;margin:6px 0" });
    const preview = el("pre", { class: "trace", style: "display:none" });
    const outputsBtn = el("button", { class: "link-btn" }, "Show outputs");
    const runQuery = `workflow=${encodeURIComponent(run.workflow)}&run=${encodeURIComponent(run.run_id)}`;
    outputsBtn.addEventListener("click", async () => {
      const { artifacts = [] } = await apiGet(`/runs/detail?${runQuery}`);
      outputs.innerHTML = "";
      if (!artifacts.length) outputs.appendChild(el("span", { class: "muted" }, "No station outputs."));
      for (const a of artifacts) {
        const btn = el("button", { class: "link-btn" }, `${a.name} (${a.size} B)`);
        btn.addEventListener("click", async () => {
          const art = await apiGet(`/runs/artifact?${runQuery}&name=${encodeURIComponent(a.name)}`);
          preview.textContent = art.text + (art.truncated ? "\n… (truncated)" : "");
          preview.style.display = "block";
        });
        outputs.appendChild(btn);
      }
    });

    list.appendChild(el("div", { class: "run" }, header, stations, traceBtn, trace, outputsBtn, outputs, preview));
  }
}

// --------------------------------------------------------------------------
// Entry
// --------------------------------------------------------------------------

const STYLE = `
.section{margin:18px 0}
.section h2{font-size:14px;margin:0 0 8px;opacity:.9}
.add-row{display:flex;gap:8px;margin-bottom:10px}
.source-list{list-style:none;padding:0;margin:0;counter-reset:src}
.source-item{border:1px solid var(--border,#2a2a2a);border-radius:8px;padding:8px 10px;margin:6px 0;background:var(--bg-elevated,#161616)}
.source-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.source-loc{font-family:monospace;font-size:12px}
.spacer{flex:1}
.chip{font-size:11px;padding:2px 8px;border-radius:10px;border:1px solid var(--border,#333)}
.chip.ok{background:var(--ok-subtle,#12331c);color:var(--ok-text,#7ee29a)}.chip.bad{background:var(--danger-subtle,#3a1414);color:var(--danger-text,#e08585)}
.chip.muted{background:var(--bg-hover,#1a1a1a);color:var(--muted,#999)}
.issue-list{margin:6px 0 0;padding-left:18px;font-size:12px;color:var(--danger-text,#e0a0a0)}
.icon-btn{cursor:pointer;border:1px solid var(--border,#333);background:transparent;color:inherit;border-radius:6px;padding:2px 8px}
.icon-btn[disabled]{opacity:.3;cursor:default}
.install-btn,.link-btn,.danger-btn{cursor:pointer;border-radius:6px;border:1px solid var(--border,#333);padding:5px 12px}
.install-btn{background:var(--accent,#2d6cdf);color:var(--accent-fg,#fff)}
.install-btn[disabled]{opacity:.6;cursor:default}
.link-btn{background:transparent;color:var(--accent,#5b9dff)}
.danger-btn{background:var(--danger-subtle,#3a1414);color:var(--danger-text,#e08585)}
.target-input{flex:1;max-width:640px;padding:6px 8px;border-radius:6px;border:1px solid var(--border,#333);background:var(--bg-elevated,transparent);color:var(--text,inherit);font-family:monospace}
.card-actions{margin-top:10px;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.install-result{display:flex;flex-direction:column;gap:4px;margin:8px 0}
.sync-hint{font-size:12px}
.team-card{border:1px solid var(--border,#2a2a2a);border-radius:10px;padding:12px;margin:10px 0;background:var(--bg-elevated,#161616)}
.team-head{display:flex;align-items:center;gap:8px}
.subteams{display:flex;gap:12px;flex-wrap:wrap;margin:8px 0}
.toggle{display:flex;align-items:center;gap:5px;font-size:12px}
.toggle.sub{opacity:.9}
.member-list{list-style:none;padding:0;margin:6px 0}
.member{font-size:12px;padding:2px 0}
.member.parked{opacity:.5}
.member-name{font-family:monospace}
.star-btn{cursor:pointer;background:none;border:none;padding:0 6px 0 0;min-width:24px;min-height:24px;font-size:15px;line-height:1;color:var(--muted,#999)}
.star-btn.on{color:var(--warn,#e0a800)}
.star-btn:disabled{opacity:.5;cursor:default}
.members-panel{margin:8px 0 2px}
.members-panel>summary{cursor:pointer;font-size:12px;opacity:.85;padding:4px 0}
.members-box{margin-top:6px}
.members-wrap{display:flex;flex-direction:column;gap:6px}
.member-card{border:1px solid var(--border,#2a2a2a);border-radius:8px;background:var(--bg-elevated,#121212);padding:0}
.member-summary{cursor:pointer;display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:8px 10px;list-style:none}
.member-summary::-webkit-details-marker{display:none}
.role-badge{font-size:10px;padding:1px 7px;border-radius:9px;border:1px solid var(--border,#333)}
.role-badge.member{background:var(--ok-subtle,#12241c);color:var(--ok-text,#7ee29a)}
.role-badge.helper{background:var(--warn-subtle,#241f10);color:var(--warn-text,#e2c96b)}
.role-badge.lead{background:var(--ok-subtle,#12241c);color:var(--ok-text,#7ee29a)}
.role-badge.captain{background:var(--danger-subtle,#2a1212);color:var(--danger-text,#ff9b9b)}
.member-desc{font-size:12px;flex:1;min-width:160px}
.member-body{padding:4px 12px 12px;display:flex;flex-direction:column;gap:8px}
.detail-row{display:flex;gap:10px;align-items:flex-start}
.detail-label{flex:0 0 118px;font-size:11px;text-transform:uppercase;letter-spacing:.03em;opacity:.6;padding-top:2px}
.detail-val{flex:1;font-size:12px}
.sub-label{font-size:11px;opacity:.7;margin:4px 0 2px}
.small{font-size:11px}
.plain-list{margin:2px 0;padding-left:16px}
.plain-list li{margin:1px 0}
.plain-list.mono li{font-family:monospace;font-size:11px}
.raw-id{font-family:monospace;font-size:10px}
.skill-name{font-family:monospace;font-size:11px}
.skills-details>summary{cursor:pointer;font-size:12px;opacity:.8}
.muted{opacity:.6}
.status{font-size:12px;opacity:.8;margin:8px 0;min-height:16px}
.run{border:1px solid var(--border,#2a2a2a);border-radius:10px;padding:12px;margin:10px 0;background:var(--panel,#161616)}
.run-head{display:flex;flex-wrap:wrap;gap:6px;align-items:baseline}
.counts{margin-left:auto;font-size:12px;opacity:.75}
.stations{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0}
.station{font-size:11px;padding:3px 8px;border-radius:12px;border:1px solid var(--border,#333)}
.s-done{background:var(--ok-subtle,#12331c);color:var(--ok-text,#7ee29a)}.s-running{background:var(--warn-subtle,#2a2410);color:var(--warn-text,#e2c96b)}
.s-pending{background:var(--bg-hover,#1a1a1a);color:var(--muted,#aaa)}.s-blocked{background:var(--danger-subtle,#3a1414);color:var(--danger-text,#e08585)}
.trace{font-size:11px;white-space:pre-wrap;margin-top:8px;max-height:220px;overflow:auto;background:var(--bg,#0d0d0d);padding:8px;border-radius:6px}
.tabs{display:flex;gap:6px;margin-bottom:12px;border-bottom:1px solid var(--border,#2a2a2a)}
.tab{cursor:pointer;background:transparent;color:inherit;border:0;border-bottom:2px solid transparent;padding:6px 12px;font-size:13px;opacity:.75}
.tab-active{border-bottom-color:var(--accent,#5b9dff);opacity:1}
`;

// The dashboard AppHost lazy-imports this module and renders its DEFAULT
// EXPORT as a React component with no props. The two views are tabs inside one
// component, and the existing imperative DOM renderers run inside a ref'd div.
const TABS = [
  { id: "teams", label: "Teams", render: renderTeams },
  { id: "runs", label: "Workflow Runs", render: renderRuns },
];

export default function BackboneAiApp() {
  const [tab, setTab] = useState("teams");
  const hostRef = useRef(null);

  useEffect(() => {
    if (!document.getElementById("team-hub-style")) {
      document.head.appendChild(el("style", { id: "team-hub-style", html: STYLE }));
    }
  }, []);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    host.innerHTML = "";
    const root = el("div", { class: "team-hub-app" });
    host.appendChild(root);
    const view = TABS.find((t) => t.id === tab) || TABS[0];
    view.render(root).catch((err) => {
      root.appendChild(el("div", { class: "status" }, `Error: ${err && err.message ? err.message : err}`));
    });
  }, [tab]);

  return _jsxs("div", {
    style: { padding: "16px" },
    children: [
      _jsx("div", {
        className: "tabs",
        role: "tablist",
        children: TABS.map((t) =>
          _jsx(
            "button",
            {
              type: "button",
              role: "tab",
              "aria-selected": tab === t.id,
              className: tab === t.id ? "tab tab-active" : "tab",
              onClick: () => setTab(t.id),
              children: t.label,
            },
            t.id,
          ),
        ),
      }),
      _jsx("div", { ref: hostRef }),
    ],
  });
}
