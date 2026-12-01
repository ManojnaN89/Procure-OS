// Run with node tests/check_work_area_render.cjs. All data and DOM elements are local fixtures.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const uiPath = path.join(__dirname, "..", "ui");
const read = (file) => fs.readFileSync(path.join(uiPath, file), "utf8");
const catalog = read("index.html");

class Element {
  constructor() {
    this.innerHTML = "";
    this.dataset = {};
    this.isConnected = true;
    this.classList = { add() {}, toggle() {} };
    this.events = {};
    this.textContent = "";
  }

  set innerHTML(html) {
    this.html = html;
    this.matches = new Map();
    this.children = [];
    this.inserted = [];
  }

  get innerHTML() { return this.html; }

  querySelector(selector) {
    let match;
    if (selector.startsWith("#")) match = this.html.includes(`id="${selector.slice(1)}"`);
    else if (selector === ".page-header") match = /class="page-header\b/.test(this.html);
    else if (["h1", "select"].includes(selector)) match = this.html.includes(`<${selector}`);
    if (!match) return null;
    if (!this.matches.has(selector)) this.matches.set(selector, new Element());
    return this.matches.get(selector);
  }

  querySelectorAll() { return []; }
  setAttribute() {}
  replaceChildren(...children) { this.children = children; }
  append(child) { this.children.push(child); }
  after(node) { this.inserted.push(node); }
  addEventListener(type, callback) { this.events[type] = callback; }

  findId(id) {
    const direct = this.querySelector("#" + id);
    if (direct) return direct;
    for (const node of this.matches.values()) {
      const found = node.findId(id);
      if (found) return found;
    }
    return null;
  }

  renderedHtml() {
    return this.html + [...this.matches.values(), ...this.inserted].map((child) => child.renderedHtml()).join("");
  }
}

const app = new Element();
const workTabs = new Element();
const document = {
  readyState: "loading",
  addEventListener() {},
  createElement() { return new Element(); },
  getElementById(id) {
    if (id === "appContent") return app;
    if (id === "workTabs") return workTabs;
    if (id === "navCatalog") return { content: { querySelector(selector) {
      const route = selector.match(/data-route="([^"]+)"/)[1];
      const match = catalog.match(new RegExp(`data-route="${route}" data-needs="([^"]+)"`));
      return match ? { dataset: { needs: match[1] } } : null;
    } } };
    return app.findId(id);
  },
  querySelector(selector) { return selector === "#appContent h1" ? app.querySelector("h1") : null; },
  querySelectorAll() { return []; },
};
const window = { location: { hash: "" }, addEventListener() {} };
let roles = [];
let permissions = [];
const awardNo = "RFQ-2627-00004";
const award = { kind: "award", kind_label: "Award", what: awardNo, record: awardNo, link: "#/rfqs/" + awardNo, age_days: 2 };
const backing = { kind: "rfq.award_approve", kind_label: "Award", record: "proposal 42", what: "Approve the award of " + awardNo, age_days: 7 };
const shortAward = { kind: "rfq.award_short", kind_label: "Award with too few quotes", record: "proposal 43", what: "Short close " + awardNo, age_days: 1 };
let decisionItems = [award, backing, shortAward];
const emptyView = { render(container) { container.innerHTML = '<div class="page-header"><h1>Fixture</h1></div>'; } };
const routerSource = read("js/router.js");
const fallbackViews = Object.fromEntries([...routerSource.matchAll(/: (\w+View|WorkspacePage|Dashboard),/g)]
  .map(([, name]) => [name, emptyView]));
const globals = vm.createContext({
  ...fallbackViews, document, window, URLSearchParams,
  Auth: { me: {}, can: (...actions) => actions.some((action) => permissions.includes(action)) },
  WorkViews: { labels: { finance: "Finance", ap: "AP", admin: "Admin", director: "Director" }, keys: () => roles },
  Labels: { load: async () => {} },
  API: {
    async getJSON(url) {
      if (url === "/api/decisions") return { items: decisionItems, total: decisionItems.length };
      if (url.startsWith("/api/erp/") || url === "/api/payment-runs") return [];
      throw new Error("Missing synthetic response for " + url);
    },
  },
  TopBar: { businessDate: async () => {} },
  Notifications: { closeDropdown() {} },
  FloatingAssistant: { updateContext() {} },
  ExportList: { attach() {} },
  escapeHtml: (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;"),
  tidyMoney: (value) => value,
  businessToday: () => "2026-11-30",
  plural: (count, word) => `${count} ${word}${count === 1 ? "" : "s"}`,
});
const load = (file) => vm.runInContext(read(file), globals, { filename: file });
load("js/ui-kit.js");
load("js/nav.js");
for (const file of ["close", "control-tower", "decisions", "erp", "payments", "reconciliation", "settings-page"]) {
  delete globals[{
    close: "CloseView", "control-tower": "ControlTowerView", decisions: "DecisionsView", erp: "ErpView",
    payments: "PaymentsView", reconciliation: "ReconciliationView", "settings-page": "SettingsView",
  }[file]];
  load(`js/views/${file}.js`);
}
load("js/router.js");
const { Nav, Router, UI, CloseView, ControlTowerView, DecisionsView, ErpView, PaymentsView, ReconciliationView, SettingsView } =
  vm.runInContext("({ Nav, Router, UI, CloseView, ControlTowerView, DecisionsView, ErpView, PaymentsView, ReconciliationView, SettingsView })", globals);

// The views still render their shells and choose their real entry points. Domain loaders have simple stand-ins.
UI.enhanceTables = () => {};
vm.runInContext("ListSearch.attach = () => {}", globals);
const mark = (id, name) => { document.getElementById(id).innerHTML = `<p>Panel: ${name}</p>`; };
for (const key of ["trace", "grni", "msme", "statements", "bank"]) ReconciliationView[key] = () => mark("recBody", key);
ReconciliationView.loadVendors = () => {};
for (const key of ["orders", "month", "gst", "prices"]) CloseView[key] = () => mark("closeBody", key);
CloseView.loadVendors = () => {};
for (const method of ["loadHeadlines", "loadTower", "loadKpis", "loadBudgets"]) ControlTowerView[method] = () => {};
for (const method of ["load", "loadCompanyControls", "loadAutomationControls", "loadDeputies", "adminLinks"]) SettingsView[method] = () => {};
for (const method of ["onboardingPanel", "integrationsPanel", "masterDataPanel"]) ErpView[method] = () => `<p>Panel: ${method}</p>`;
for (const method of ["listRuns", "tds", "advances"]) PaymentsView[method] = () => mark("paymentBody", method);

const grants = {
  finance: ["payment.view", "payment.propose", "supplier.verify_bank", "budget.view", "budget.manage", "tds.confirm"],
  ap: ["invoice.view", "gst.reconcile"],
  admin: ["admin.settings", "admin.users", "admin.rules", "admin.erp", "master.view"],
  director: ["po.approve"],
};

async function open(hash, workRoles) {
  roles = workRoles;
  permissions = workRoles.flatMap((role) => grants[role]);
  Nav.visible = Nav.visibleMenus();
  window.location.hash = hash;
  await Router.handle();
  assert.doesNotMatch(app.renderedHtml(), /This page could not load/, hash);
}

async function check(hash, workRoles, tabs, body, pickerOptions = []) {
  await open(hash, workRoles);
  assert.deepEqual(workTabs.children.map((tab) => tab.textContent), tabs, hash);
  assert.equal(workTabs.hidden, false, hash);
  assert.doesNotMatch(app.renderedHtml(), /role="tablist"|id="(?:recTabs|closeTabs|paymentTabs|settingsTabs|erpTabs|ctTabs)"/, hash);
  assert.match(app.renderedHtml(), body, hash);
  const picker = app.querySelector(".page-header").inserted[0];
  const options = picker ? [...picker.innerHTML.matchAll(/value="([^"]+)"/g)].map(([, key]) => key) : [];
  assert.deepEqual(options, pickerOptions, hash);
  return picker;
}

async function main() {
  const financeRec = ["Bank Lines", "Supplier Statements"];
  const apRec = ["GRNI Reconciliation", "Supplier Statements", "GSTR-2B Reconciliation"];
  await check("#/reconciliation/bank", ["finance"], financeRec, /Panel: bank/);
  await check("#/payments?tab=bank", ["finance"], financeRec, /Panel: bank/);
  await check("#/reconciliation/supplier-statements?tab=grni", ["finance"], financeRec, /Panel: grni/,
    ["statements", "trace", "msme", "grni"]);
  await check("#/reconciliation/grni", ["ap"], apRec, /Panel: grni/);
  await check("#/reconciliation/supplier-statements?tab=msme", ["ap"], apRec, /Panel: msme/, ["statements", "trace", "msme"]);
  await check("#/reconciliation?tab=trace", ["ap"], apRec, /Panel: trace/, ["statements", "trace", "msme"]);
  await check("#/reconciliation/gstr2b", ["ap"], apRec, /Panel: gst/);
  await check("#/reconciliation/supplier-statements", ["ap", "finance"],
    ["GRNI Reconciliation", "Bank Lines", "Supplier Statements", "GSTR-2B Reconciliation"],
    /Panel: statements/, ["statements", "trace", "msme"]);

  const payments = ["Due", "Runs", "Advances", "History", "Bank Verification"];
  const due = await check("#/payments/due", ["finance"], payments, /id="runPlanForm"/, ["due", "tds"]);
  due.querySelector("select").events.change({ target: { value: "tds" } });
  assert.equal(window.location.hash, "#/payments/due?tab=tds");
  await check(window.location.hash, ["finance"], payments, /Panel: tds/, ["due", "tds"]);
  await check("#/payments?tab=tds", ["finance"], payments, /Panel: tds/, ["due", "tds"]);
  await check("#/payments/runs", ["finance"], payments, /Panel: listRuns/);
  await check("#/payments/advances", ["finance"], payments, /Panel: advances/);
  await check("#/payments/history", ["finance"], payments, /No records yet/);
  await check("#/payments/bank-verification", ["finance"], payments, /class="page-header"/);

  const budgets = ["Budgets", "Period Close", "Order Closure"];
  await check("#/budgets-period-close/budgets", ["finance"], budgets, /id="ctBudgets"/, ["budgets", "stages", "quality"]);
  await check("#/budgets-period-close/budgets?tab=stages", ["finance"], budgets, /id="ctBody"/, ["budgets", "stages", "quality"]);
  await check("#/control-tower?tab=quality", ["finance"], budgets, /id="ctQuality"/, ["budgets", "stages", "quality"]);
  await check("#/budgets-period-close/period-close", ["finance"], budgets, /Panel: month/, ["month", "prices"]);
  await check("#/close?tab=prices", ["finance"], budgets, /Panel: prices/, ["month", "prices"]);
  await check("#/budgets-period-close/order-closure", ["finance"], budgets, /Panel: orders/);

  const configuration = ["Company Settings", "Setup & Readiness", "Roles & Permissions", "Automation", "Help Centre"];
  await check("#/configuration/settings", ["admin"], configuration, /id="companyControls"/, ["company", "mine", "deputy"]);
  await check("#/settings", ["admin"], configuration, /id="settingsForm"/, ["company", "mine", "deputy"]);
  await check("#/configuration/settings?tab=deputy", ["admin"], configuration, /id="deputyPanel"/, ["company", "mine", "deputy"]);
  await check("#/configuration/automation", ["admin"], configuration, /id="settingsAutomation"/);
  await open("#/settings", ["ap"]);
  assert.equal(workTabs.hidden, true);
  assert.match(app.innerHTML, /id="settingsTabs"/);

  const integrations = ["ERP", "Items", "Bills of Material", "Locations"];
  for (const [key, panel] of [["onboarding", "onboardingPanel"], ["integrations", "integrationsPanel"], ["master-data", "masterDataPanel"]]) {
    await check(`#/integrations/erp?tab=${key}`, ["admin"], integrations, new RegExp("Panel: " + panel),
      ["onboarding", "integrations", "master-data"]);
  }

  await open("#/approvals/decisions", ["director"]);
  assert.deepEqual(Array.from(DecisionsView.items, (item) => item.record), [awardNo, "proposal 43"]);
  assert.equal(DecisionsView.labels().find(([label]) => label === "Award")[1], 1);
  assert.match(app.renderedHtml(), /Award <span class="cx-tab-count">1<\/span>/);
  assert.match(app.renderedHtml(), /2 decisions/);
  assert.doesNotMatch(app.renderedHtml(), /Approve the award of|waiting 4 or more working days/);
  assert.match(app.renderedHtml(), new RegExp('href="#/rfqs/' + awardNo + '"'));
  const otherAward = { ...award, record: "RFQ-2627-00005", what: "RFQ-2627-00005", age_days: 0 };
  const otherBacking = { ...backing, record: "proposal 44", what: "Approve the award of " + otherAward.record };
  decisionItems = [award, backing, shortAward, otherAward, otherBacking, { ...otherAward }];
  await open("#/approvals/decisions", ["director"]);
  assert.deepEqual(Array.from(DecisionsView.items, (item) => item.record), [awardNo, "proposal 43", otherAward.record]);
  console.log("Synthetic render check passed for the six work areas and the Approvals inbox.");
}

main().catch((error) => { console.error(error); process.exitCode = 1; });
