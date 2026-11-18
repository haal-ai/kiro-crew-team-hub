const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { createRequire } = require("node:module");
const dependencyRequire = createRequire(process.env.TEAM_HUB_TEST_DEPENDENCIES ||
  path.join(__dirname, "../package.json"));
const { JSDOM } = dependencyRequire("jsdom");

async function fixture(createError = null, { installed = false, existing = [] } = {}) {
  const dom = new JSDOM("<main></main>", { url: "https://team-hub.test/" });
  const requests = [];
  const actions = [];
  let workspaces = existing;
  const context = vm.createContext({
    window: dom.window, document: dom.window.document,
    sessionStorage: dom.window.sessionStorage,
    fetch: async (url, options = {}) => {
      const route = url.replace("/api/apps/team-hub", "");
      const method = options.method || "GET";
      let result;
      if (route === "/teams/sources") result = { sources: [{ location: "/repos/crew-team-roc", kind: "path" }] };
      else if (route === "/teams") result = { teams: installed ? {
        roc: { name: "ROC", version: "0.2.0", enabled: true,
          source: "/repos/crew-team-roc", members: {}, subteams: {} },
      } : {} };
      else if (route === "/workspaces" && method === "POST") {
        const body = JSON.parse(options.body);
        requests.push(body);
        actions.push({ method, route, body });
        if (createError) result = { error: createError, ok: false };
        else {
          workspaces = [{ name: body.name, path: body.dir }];
          result = { name: body.name, ok: true };
        }
      } else if (route === "/workspaces/roc" && method === "PUT") {
        const body = JSON.parse(options.body);
        actions.push({ method, route, body });
        if (createError) result = { error: createError, ok: false };
        else {
          workspaces = [{ name: "roc", path: body.dir }];
          result = { ok: true };
        }
      } else if (route === "/teams/workspace") {
        const body = JSON.parse(options.body);
        actions.push({ method, route, body });
        result = { ok: true };
      } else if (route === "/workspaces") result = { workspaces };
      else throw new Error(`Unexpected request ${method} ${route}`);
      return { ok: true, status: 200, json: async () => result };
    },
  });
  const code = fs.readFileSync(path.join(__dirname, "../ui/index.mjs"), "utf8")
    .replace(/^import .*;$/gm, "").replace("export default function", "function");
  vm.runInContext(code + "\nglobalThis.render = renderTeams;", context);
  const root = dom.window.document.querySelector("main");
  await context.render(root);
  const selectNew = () => {
    const select = root.querySelector("select");
    select.value = "__new__";
    select.dispatchEvent(new dom.window.Event("change"));
  };
  const fill = (label, value) => {
    const input = root.querySelector(`[aria-label="${label}"]`);
    input.value = value;
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  };
  const create = () => [...root.querySelectorAll("button")]
    .find(b => /^(Create|Save) workspace/.test(b.textContent)).click();
  return { dom, context, root, requests, actions, selectNew, fill, create };
}

test("workspace name and directory survive a Teams view rebuild", async () => {
  const f = await fixture();
  f.selectNew();
  f.fill("New workspace name", "roc");
  f.fill("New workspace directory", "/work/roc");
  await f.context.render(f.root);
  assert.equal(f.root.querySelector('[aria-label="New workspace name"]').value, "roc");
  assert.equal(f.root.querySelector('[aria-label="New workspace directory"]').value, "/work/roc");
});

test("directory suggests a visible name and creation submits the values", async () => {
  const f = await fixture();
  f.selectNew();
  f.fill("New workspace directory", "/work/roc");
  assert.equal(f.root.querySelector('[aria-label="New workspace name"]').value, "roc");
  [...f.root.querySelectorAll("button")].find(b => b.textContent === "Create workspace").click();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(f.requests, [{ name: "roc", dir: "/work/roc" }]);
  assert.equal(f.root.querySelector("select").value, "roc");
});

test("explicit name takes precedence over directory suggestion", async () => {
  const f = await fixture();
  f.selectNew();
  f.fill("New workspace name", "roc-team");
  f.fill("New workspace directory", "/work/roc");
  assert.equal(f.root.querySelector('[aria-label="New workspace name"]').value, "roc-team");
});

test("autofill values are submitted even without input events", async () => {
  const f = await fixture();
  f.selectNew();
  f.root.querySelector('[aria-label="New workspace name"]').value = "roc-team";
  f.root.querySelector('[aria-label="New workspace directory"]').value = "/work/roc";
  [...f.root.querySelectorAll("button")].find(b => b.textContent === "Create workspace").click();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(f.requests, [{ name: "roc-team", dir: "/work/roc" }]);
});

test("creation error preserves entered fields and displays the cause", async () => {
  const f = await fixture("owner authorization required");
  f.selectNew();
  f.fill("New workspace name", "roc");
  f.fill("New workspace directory", "/work/roc");
  [...f.root.querySelectorAll("button")].find(b => b.textContent === "Create workspace").click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.root.querySelector('[aria-label="New workspace name"]').value, "roc");
  assert.equal(f.root.querySelector('[aria-label="New workspace directory"]').value, "/work/roc");
  assert.match(f.root.textContent, /owner authorization required/);
  assert.equal(f.root.querySelector("select").value, "__new__");
});

test("a path pasted into the name field fills the correct two fields", async () => {
  const f = await fixture();
  f.selectNew();
  f.fill("New workspace name", "/work/roc");
  assert.equal(f.root.querySelector('[aria-label="New workspace name"]').value, "roc");
  assert.equal(f.root.querySelector('[aria-label="New workspace directory"]').value, "/work/roc");
  f.create();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(f.requests, [{ name: "roc", dir: "/work/roc" }]);
});

test("missing directory is rejected instead of creating a different folder", async () => {
  const f = await fixture();
  f.selectNew();
  f.fill("New workspace name", "roc");
  f.create();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.requests.length, 0);
  assert.match(f.root.textContent, /Enter the workspace directory/);
});

test("existing workspace folder is corrected before assigning installed mates", async () => {
  const f = await fixture(null, { installed: true, existing: [{ name: "roc", path: "workspace-roc" }] });
  f.selectNew();
  f.fill("New workspace name", "roc");
  f.fill("New workspace directory", "/work/roc");
  assert.match(f.root.textContent, /Save workspace and assign mates/);
  f.create();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(f.actions, [
    { method: "PUT", route: "/workspaces/roc", body: { dir: "/work/roc" } },
    { method: "POST", route: "/teams/workspace", body: { code: "roc", workspace: "roc" } },
  ]);
  assert.match(f.root.textContent, /saved and assigned to all registered mates/);
});

test("workspace update refusal prevents assignment and preserves the path", async () => {
  const f = await fixture("Directory is already used", { installed: true, existing: [{ name: "roc", path: "workspace-roc" }] });
  f.selectNew();
  f.fill("New workspace name", "roc");
  f.fill("New workspace directory", "/work/roc");
  f.create();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.actions.length, 1);
  assert.equal(f.actions[0].method, "PUT");
  assert.equal(f.root.querySelector('[aria-label="New workspace directory"]').value, "/work/roc");
  assert.match(f.root.textContent, /Directory is already used/);
});
