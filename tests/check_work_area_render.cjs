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
    else if (selector === ".trace-panel-body") match = this.html.includes('class="trace-panel-body"');
    else if (selector.startsWith("[data-") && selector.endsWith("]")) match = this.html.includes(selector.slice(1, -1));
    if (!match) return null;
    if (!this.matches.has(selector)) this.matches.set(selector, new Element());
    return this.matches.get(selector);
  }

  querySelectorAll() { return []; }
  setAttribute() {}
  remove() { this.isConnected = false; }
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
  documentElement: { dataset: {} },
  body: { nodes: [], append(...nodes) { this.nodes.push(...nodes); } },
  addEventListener() {},
  removeEventListener() {},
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
const apiCalls = [];
let resultFor = () => undefined;
const emptyView = { render(container) { container.innerHTML = '<div class="page-header"><h1>Fixture</h1></div>'; } };
const routerSource = read("js/router.js");
const fallbackViews = Object.fromEntries([...routerSource.matchAll(/: (\w+View|WorkspacePage|Dashboard),/g)]
  .map(([, name]) => [name, emptyView]));
const globals = vm.createContext({
  ...fallbackViews, document, window, URLSearchParams,
  Auth: { me: {}, can: (...actions) => actions.some((action) => permissions.includes(action)) },
  WorkViews: { labels: { finance: "Finance", ap: "AP", admin: "Admin", director: "Director", buyer: "Buyer" }, keys: () => roles },
  Labels: { load: async () => {} },
  API: {
    async getJSON(url) {
      apiCalls.push(url);
      const result = resultFor(url);
      if (result !== undefined) return result;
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
load("js/badges.js");
load("js/trail.js");
load("js/views/track.js");
for (const file of ["close", "control-tower", "decisions", "erp", "payments", "receiving", "reconciliation", "settings-page"]) {
  delete globals[{
    close: "CloseView", "control-tower": "ControlTowerView", decisions: "DecisionsView", erp: "ErpView",
    payments: "PaymentsView", receiving: "ReceivingView", reconciliation: "ReconciliationView", "settings-page": "SettingsView",
  }[file]];
  load(`js/views/${file}.js`);
}
load("js/router.js");
const { Nav, Router, UI, CloseView, ControlTowerView, DecisionsView, ErpView, PaymentsView, ReconciliationView, SettingsView } =
  vm.runInContext("({ Nav, Router, UI, CloseView, ControlTowerView, DecisionsView, ErpView, PaymentsView, ReconciliationView, SettingsView })", globals);
const { Trace, TracePanel, TrackView, ReceivingView } =
  vm.runInContext("({ Trace, TracePanel, TrackView, ReceivingView })", globals);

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
  finance: ["payment.view", "payment.propose", "supplier.verify_bank", "budget.view", "budget.manage", "tds.confirm", "track.view"],
  ap: ["invoice.view", "gst.reconcile", "track.view"],
  admin: ["admin.settings", "admin.users", "admin.rules", "admin.erp", "master.view"],
  director: ["po.approve"],
  buyer: ["request.view", "rfq.create", "po.create", "po.send", "track.view"],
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
  const financeRec = ["Bank Lines", "Supplier Statements", "Order Trace"];
  const apRec = ["GRNI Reconciliation", "Supplier Statements", "Order Trace", "GSTR-2B Reconciliation"];
  await check("#/reconciliation/bank", ["finance"], financeRec, /Panel: bank/);
  await check("#/payments?tab=bank", ["finance"], financeRec, /Panel: bank/);
  await check("#/reconciliation/supplier-statements?tab=grni", ["finance"], financeRec, /Panel: grni/,
    ["statements", "msme", "grni"]);
  await check("#/reconciliation/grni", ["ap"], apRec, /Panel: grni/);
  await check("#/reconciliation/supplier-statements?tab=msme", ["ap"], apRec, /Panel: msme/, ["statements", "msme"]);
  for (const hash of ["#/reconciliation/trace", "#/reconciliation?tab=trace", "#/reconciliation/supplier-statements?tab=trace"]) {
    await check(hash, ["ap"], apRec, /Panel: trace/);
  }
  await check("#/reconciliation/gstr2b", ["ap"], apRec, /Panel: gst/);
  await check("#/reconciliation/supplier-statements", ["ap", "finance"],
    ["GRNI Reconciliation", "Bank Lines", "Supplier Statements", "Order Trace", "GSTR-2B Reconciliation"],
    /Panel: statements/, ["statements", "msme"]);

  await check("#/purchasing-workbench", ["buyer"], [
    "Requisitions to Source", "RFQs & Quotations", "Purchase Orders", "Automated Purchasing Exceptions", "Automated Purchasing Report",
  ], /Fixture/);
  assert.equal(Router.context.tab.key, "requisitions");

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
  assert.equal(apiCalls.filter((url) => url.startsWith("/api/rfqs/")).length, 0, "Details are lazy");
  assert.match(app.renderedHtml(), /Review decision/);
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

  const trace = {
    document: "PO/42", stages: [
      { stage: "request", title: "Requisition", items: [{ no: "PR-42", who: "RAJA", status: "approved", qty: "24.1250",
        quantities: [{ item: "Valve", qty: "20.0000", uom: "NOS" }, { item: "Oil", qty: "4.1250", uom: "L" }] }] },
      { stage: "goods_receipt", title: "Receipt", items: [{ no: "GR-42", status: "posted", qty: "20.0000" }] },
    ],
  };
  resultFor = (url) => url === "/api/track?no=PO%2F42&document=false" ? trace
    : url === "/api/trace/chain/check/SC-42" ? { title: "Stock check SC-42", plan_no: "P-42", rows: [] } : undefined;
  await Trace.open("check", "SC-42");
  assert.match(Trace.panel.innerHTML, /Stock check SC-42/);
  Trace.close();
  const traceCard = new Element();
  await TracePanel.mount(traceCard, "PO/42");
  for (const render of [traceCard.innerHTML, TrackView.chain(trace)]) {
    assert.match(render, /20 NOS/);
    assert.match(render, /4\.125 L/);
    assert.match(render, /RAJA/);
    assert.match(render, /Posted/);
    assert.doesNotMatch(render, /20\.0000|24\.125|Not required/);
  }
  const staged = (status, run) => PaymentsView.paymentCard({ id: "PAY-1", status, supplier: "Supplier" }, { status: run });
  assert.match(staged("planned", "approved"), /Awaiting bank file/);
  assert.doesNotMatch(staged("planned", "approved"), /Awaiting run approval/);
  assert.match(staged("planned", "proposed"), /Awaiting run approval/);
  assert.match(staged("settled", "file_generated"), /Settled by the bank/);
  const receipt = { id: "GR-42", status: "posted", inspection: "not_required" };
  assert.doesNotMatch(ReceivingView.stageStrip({ ...receipt, lines: [{ excess: "0" }] }), /Excess receipt|Above the order/);
  assert.match(ReceivingView.stageStrip({ ...receipt, lines: [{ excess: "2", excess_status: "waiting" }] }), /Excess receipt/);

  const dashboards = {};
  globals.RoleDashboards = { register(key, spec) { dashboards[key] = spec; } };
  load("js/dash-kit.js");
  load("js/views/automated-report.js");
  load("js/views/procurement-overview.js");
  load("js/views/dash-buy.js");
  roles = ["director"];
  Router.context = { params: {} };
  let showCoverage;
  const pendingStage = new Promise((resolve) => { showCoverage = resolve; });
  apiCalls.length = 0;
  resultFor = (url) => ({
    "/api/decisions": { as_of: "2026-11-30", items: [] },
    "/api/exceptions?kind=approval&mine=true": { rows: [] },
    "/api/workspace": { sections: [] },
    "/api/payment-runs?mine=true": [{ id: "RUN-42", run_date: "2026-12-01", total: "500.00", owner: "Director" }],
    "/api/control-tower": { stages: [] },
    "/api/control-tower/request_approval?approval_summary=true": pendingStage,
    "/api/control-tower/po_approval?approval_summary=true": { rows: [] },
  }[url]);
  const dashboard = new Element();
  const work = dashboards.director.render(dashboard, {
    role: "director", api: globals.API, me: { user_id: 16, display_name: "Director" }, openRoute() {},
  });
  assert.match(dashboard.renderedHtml(), /Loading decision count/);
  await new Promise((resolve) => setImmediate(resolve));
  assert.match(dashboard.renderedHtml(), /Decisions Awaiting You/);
  assert.match(dashboard.renderedHtml(), /RUN-42/);
  assert.doesNotMatch(dashboard.renderedHtml(), /Approval Coverage/);
  showCoverage({ rows: [{ id: "PR-42", link: "#/requisitions/PR-42", age_days: 4, location: "Plant A",
    approval_summary: { reminded_at: "2026-11-30", owner: "Director" } }] });
  await work;
  assert.match(dashboard.renderedHtml(), /Recent Decisions/);
  assert.match(dashboard.renderedHtml(), /PR-42/);
  assert.ok(apiCalls.every((url) => !/^\/api\/(payment-runs\/|requisitions(?:\/|$)|purchase-orders(?:\/|$))/.test(url)),
    "Do not prefetch documents for coverage, payment runs or recent history");
  console.log("Synthetic render checks passed for the work areas, Approvals, director dashboard, Track, payments and receiving.");
}

main().catch((error) => { console.error(error); process.exitCode = 1; });
