// 15 Dec, ERP mode: the Admin's menu, where Items, Bills of material, Exceptions and the Monthly review went, what a company
// that makes nothing (Brightwave) does not show, and what the company flags of /api/auth/me say.
// Run: node --test tests/check_b2_erp_mode.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const shell = fs.readFileSync(path.join(__dirname, "../ui/index.html"), "utf8");
const catalog = new Map([...shell.matchAll(/data-route="([^"]+)" data-needs="([^"]+)"/g)].map(([, route, needs]) => [route, needs]));
const source = fs.readFileSync(path.join(__dirname, "../ui/js/nav.js"), "utf8");

function menu({ roles, granted, me = {} }) {
  const Auth = { me, can: (...actions) => granted === "all" || actions.some((action) => granted.has(action)) };
  const labels = Object.fromEntries(roles.map((role) => [role, role]));
  const nav = vm.runInNewContext(source + "\nNav", {
    Auth, WorkViews: { keys: () => roles, active: () => roles[0], labels },
    document: { getElementById: () => ({ content: { querySelector: (selector) => {
      const needs = catalog.get(selector.split('"')[1]);
      return needs ? { dataset: { needs } } : null;
    } } }) },
  });
  const menus = nav.visibleMenus();
  const list = (items, pick) => Array.from(items, pick); // arrays made inside the vm are not this realm's
  const sidebar = list(menus.filter((entry) => entry.inSidebar !== false), (entry) =>
    entry.key === "configuration" ? list(entry.tabs.filter((tab) => tab.inSidebar !== false), (tab) => tab.navLabel || tab.label) : [entry.label]).flat();
  const tabs = (key) => list(menus.find((entry) => entry.key === key)?.tabs || [], (tab) => tab.key);
  return { nav, menus, sidebar, tabs, keys: list(menus, (entry) => entry.key) };
}

test("the Admin's menu is Dashboard, Company setup, Users and roles, Rules and settings, Integrations, Audit and jobs", () => {
  const admin = menu({ roles: ["admin"], granted: "all" });
  assert.deepEqual(admin.sidebar, ["Dashboard", "Company setup", "Users and roles", "Rules and settings", "Integrations", "Audit and jobs"]);
  for (const gone of ["master-data", "exceptions", "monthly-review"]) assert.ok(!admin.keys.includes(gone), `${gone} left the Admin's menu`);
  // no page became unreachable: the pages that are not menu items stay in their area for the strip and the links
  assert.deepEqual(admin.tabs("configuration").sort(), ["ai-models", "approvals", "automation", "buying-rules", "company", "email", "go-live", "people-roles", "policies"]);
  assert.equal(admin.tabs("configuration")[0], "people-roles", "#/configuration opens the first menu item");
  assert.deepEqual(admin.tabs("audit-jobs").slice(0, 2), ["audit", "failed-jobs"]);
});

test("Rules and settings is the first of its pages the person may open", () => {
  const settings = menu({ roles: ["admin"], granted: new Set(["admin.settings", "admin.users"]) });
  assert.deepEqual(settings.sidebar.filter((label) => /Rules|Users/.test(label)), ["Users and roles", "Rules and settings"]);
  const first = settings.menus.find((entry) => entry.key === "configuration").tabs.find((tab) => tab.navLabel === "Rules and settings");
  assert.equal(first.key, "policies"); // no admin.rules: Approval rules and Buying rules are not theirs
});

test("Items and Bills of material are the Planner's, and the Manager keeps the Monthly review and the Exceptions", () => {
  const planner = menu({ roles: ["planner"], granted: "all" });
  assert.deepEqual(planner.tabs("master-data"), ["items", "boms", "locations"]);
  assert.ok(planner.tabs("material-planning").includes("runs"));
  const manager = menu({ roles: ["manager"], granted: "all" });
  assert.ok(manager.keys.includes("monthly-review"));
  assert.ok(manager.keys.includes("exceptions"), "a Manager who holds no other role has the Exceptions page in the menu");
  const reviewer = menu({ roles: ["manager", "buyer"], granted: "all" });
  assert.ok(reviewer.keys.includes("exceptions"));
});

test("a company that makes nothing shows no MRP and no bills of material", () => {
  const services = menu({ roles: ["planner"], granted: "all", me: { manufactures: false } });
  assert.deepEqual(services.tabs("master-data"), ["items", "locations"]);
  const planning = services.tabs("material-planning");
  for (const gone of ["runs", "requirements", "forecast"]) assert.ok(!planning.includes(gone), `${gone} is hidden`);
  assert.ok(planning.includes("shortages") && planning.includes("demand"), "its demand screens stay");
  const makes = menu({ roles: ["planner"], granted: "all", me: { manufactures: true, has_erp: true, mrp_from_erp: true } });
  assert.deepEqual(makes.tabs("master-data"), ["items", "boms", "locations"]);
  assert.ok(makes.tabs("material-planning").includes("runs"), "the ERP's MRP results are still read on the MRP page");
});

test("the company flags default to a company that makes things and has no ERP", () => {
  assert.deepEqual({ ...menu({ roles: ["planner"], granted: "all" }).nav.company() }, { hasErp: false, manufactures: true, mrpFromErp: false });
  const me = { has_erp: true, manufactures: false, mrp_from_erp: true };
  assert.deepEqual({ ...menu({ roles: ["planner"], granted: "all", me }).nav.company() }, { hasErp: true, manufactures: false, mrpFromErp: true });
});
