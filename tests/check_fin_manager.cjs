// Part B of the Finance lane: the Finance dashboard's work queues and tiles, the Manager's Budgets and Reports.
// Analysis tables (budgets, reports): compact money with the exact amount on hover, no Next step column.
// Run: node --test tests/check_fin_manager.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const ui = (file) => fs.readFileSync(path.join(__dirname, "../ui", file), "utf8");
const escapeHtml = (value) => String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const load = (file, name, globals = {}) => vm.runInNewContext(ui(`js/${file}`) + "\n" + name, globals, { filename: file });
const rupeeDigits = load("badges.js", "rupeeDigits");
const base = {
  escapeHtml, rupeeDigits, formatRupees: load("badges.js", "formatRupees", { rupeeDigits }), tidyMoney: load("badges.js", "tidyMoney", { rupeeDigits }),
  Router: { mayReadAutopilotLog: () => true, register() {} }, businessToday: () => "2026-12-09",
  document: { readyState: "loading", addEventListener() {} },
};
const UI = load("ui-kit.js", "UI", base);
const FinKit = load("views/fin-kit.js", "FinKit", { ...base, UI });
const plural = (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}`;

const budgets = () => load("views/manager-budgets.js", "ManagerBudgetsView", { ...base, UI, FinKit, ManagerKit: { cellBar: () => "" }, Auth: { can: () => true } });
const reports = (extra = {}) => load("views/manager-reports.js", "ManagerReportsView",
  { ...base, UI, FinKit, plural, ManagerBudgetsView: budgets(), ManagerKit: {}, Auth: { can: () => true }, ...extra });

const headings = (html) => [...html.matchAll(/data-column="([^"]+)"[^>]*>\s*(?:<button[^>]*>)?([^<]+)/g)].map((m) => m[2].trim());

test("Budgets: an analysis table, with Spent / On order / Waiting for approval / Left and no Next step column", () => {
  const view = budgets();
  const data = { near_pct: "80", total: { budget: "1000000", actual: "100000", committed: "50000", pending: "0", available: "850000", used_pct: 15, projected: null, projected_pct: null },
    rows: [{ centre: true, holder: "CC-1", name: "Press shop", plant: "Chakan", budget: "1250000", actual: "412500.50", committed: "100000", pending: "25000",
      available: "737499.50", used_pct: 41, projected: "1500000", projected_pct: 120, status: "over" }] };
  const columns = view.columns();
  assert.deepEqual([...columns.map((c) => c.label)], ["Cost centre", "Plant", "Budget", "Spent", "On order", "Waiting for approval", "Left", "% used", "Projected year end", "Status"]);
  const html = UI.dataTable({ label: "Budgets", columns, rows: view.tableRows(data), open: true });
  assert.doesNotMatch(html, /Next step|btn-next/, "an analysis table has no Next step column");
  assert.doesNotMatch(html, /Actual|Committed|Available/);
  assert.match(html, /<span title="₹4,12,500.50">₹4\.13 L<\/span>/, "compact money, the exact amount on hover");
  assert.match(html, /<span title="₹12,50,000">₹12\.5 L<\/span>/);
});

test("Budgets: a chip only for Near limit and Over budget; the other states are plain words", () => {
  const view = budgets();
  assert.match(view.status({ status: "over" }), /pill pill-rejected[^>]*>Over budget</);
  assert.match(view.status({ status: "near" }), /pill pill-waiting[^>]*>Near limit</);
  assert.equal(view.status({ status: "ok" }), '<span class="status-plain">Within budget</span>');
  assert.equal(view.status({ status: "unchecked" }), '<span class="status-plain">No budget</span>');
});

test("Budgets panel: Orders held for budget, Old orders to close, On order; every table is the standard table", () => {
  const view = budgets();
  const mgrKit = { docLink: (no) => no };
  const panel = load("views/manager-budgets.js", "ManagerBudgetsView", { ...base, UI, FinKit, ManagerKit: mgrKit, Auth: { can: () => true } });
  const html = panel.panelBody({ budget: "100", actual: "10", committed: "20", pending: "5", available: "65", used_pct: 30, projected_pct: null },
    { fy: "2026-27", blocked: [{ doc_no: "PO-1", items: "Seal", since: "2026-12-01T00:00:00Z", amount: "150000", short_by: "20000" }],
      old: [{ doc_no: "PO-2", supplier: "Deccan", items: "Shaft", sent_at: "2026-01-01T00:00:00Z", balance: "99999" }],
      waiting: [{ kind: "Requisition", doc_no: "PR-3", amount: "5000" }], commitments: [{ doc_no: "PO-4", kind: "Order", supplier: "Deccan", amount: "20000" }] });
  for (const title of ["Orders held for budget", "Old orders to close", "Waiting for approval", "On order"]) assert.match(html, new RegExp(`<h3>${title} `));
  assert.doesNotMatch(html, /Orders blocked by budget|Old commitments|>Committed </);
  assert.doesNotMatch(html, /<table class="data-table">/, "no hand-made table");
  assert.equal((html.match(/class="data-table suite-table"/g) || []).length, 4);
  assert.match(html, /<span title="₹1,50,000">₹1\.5 L<\/span>/);
  assert.match(html, /<span>Spent<\/span>[\s\S]*<span>On order<\/span>[\s\S]*<span>Waiting for approval<\/span>[\s\S]*<span>Left<\/span>/);
  assert.ok(view);
});

test("Reports: the tabs use the menu words, tables carry compact money with the exact amount and have no Next step", () => {
  const view = reports();
  assert.deepEqual([...view.TABS.map(([, label]) => label)], ["Spend", "Savings", "Supplier delivery", "Time to order", "Spend under contract", "Team"]);
  const spend = view.table("Spend by supplier", [{ key: "name", label: "Supplier" }, { key: "spend", label: "Spend", numeric: true }],
    [{ key: "A", cells: { name: "Deccan", spend: UI.moneyCell("2512345") } }]);
  assert.doesNotMatch(spend, /Next step|btn-next|is-worklist/);
  assert.match(spend, /<span title="₹25,12,345">₹25\.12 L<\/span>/);
});

test("Reports: a button that was in a row now sits in the row's panel (Assign, Reassign, Remind), the rows have no Action column", async () => {
  const opened = [];
  const host = { querySelector: () => null };
  const panel = { querySelector: (selector) => ({ "[data-reassign]": { addEventListener() {} }, "[data-remind]": null, "[data-assign]": null }[selector] ?? null) };
  const kit = { ...UI, openPreview: (_, options) => { opened.push(options); return panel; } };
  const view = reports({ UI: Object.assign(Object.create(UI), kit) });
  const row = { kind: "po", ref: "PO-1", doc: "PO-1", what: "Order not accepted", with: "Neha", role: "Buyer", age: 4, late: true, next: "Chase", action: "reassign", link: "#/purchase-orders/PO-1" };
  view.stuckPanel(host, { buyers: [] }, row, null);
  assert.equal(opened.length, 1);
  assert.match(opened[0].footer, /data-reassign="po:PO-1"[^>]*>Reassign</);
  assert.match(opened[0].facets.find(([k]) => k === "Waiting")[1], /4 working days/);
  opened.length = 0;
  view.stuckPanel(host, { buyers: [] }, { ...row, action: "remind" }, null);
  assert.match(opened[0].footer, /data-remind="po:PO-1"[^>]*>Remind</);
  view.opportunityPanel(host, { buyers: [], opportunities: [{ key: "k1", kind_label: "Consolidate", subject: "Seals", spend: "900000", saving: "40000", how: "Single supplier", assigned_to: "" }] }, "k1", null);
  assert.match(opened[1].footer, /data-assign="k1"[^>]*>Assign</);
  const source = ui("js/views/manager-reports.js");
  assert.doesNotMatch(source, /label: "Action"/, "no Action column in an analysis table");
  assert.doesNotMatch(source, /Median working days|Quotes per RFQ|POs issued|Contract compliance|Off contract|Age \(working days\)/);
});

test("Finance dashboard: tile and queue words are the plain names; the legal term is only a hover", () => {
  const source = ui("js/views/dash-money.js");
  assert.doesNotMatch(source, /(?:label|title|source)\(?:?\s*"[^"]*(?:TDS|GSTR-2B|MSME)/i);
  assert.doesNotMatch(source, /"Blocked invoices"|"Blocked Invoices"|Small suppliers at risk|Small suppliers near deadline|Bank Details to Verify/);
  assert.equal(FinKit.label("gst_credit"), "GST credit check");
  assert.match(FinKit.hint("gst_credit"), /GSTR-2B/);
  assert.equal(FinKit.term("small_supplier"), `<span title="${escapeHtml(FinKit.hint("small_supplier"))}">Small supplier payments</span>`);
  assert.match(FinKit.hint("small_supplier"), /MSME/);
  assert.equal(FinKit.label("bank_checks"), "Bank account checks");
  assert.equal(FinKit.label("tax_at_source"), "Tax at source");
  assert.match(FinKit.hint("tax_at_source"), /TDS/);
});

const dashboard = () => {
  const registered = {};
  const DashKit = { workList: ({ rows, empty }) => `<p class="empty">${rows.length ? "" : empty}</p>`, inr: (value) => String(value), paise: () => 0n,
    date: String, dateTime: String, person: String };
  const globals = { ...base, UI, FinKit, window: {}, DashKit, plural, Dashboard: {}, Auth: { can: () => true }, SupplierChecks: { path: "/api/supplier-checks" },
    RoleDashboards: { register: (role, def) => { registered[role] = def; } } };
  vm.runInNewContext(ui("js/views/dash-money.js"), globals, { filename: "dash-money.js" });
  return { FinanceHome: globals.window.FinanceHome, registered };
};

test("Finance dashboard: a work queue is the work list with exactly one soft button per row, money with paise, a chip only for a hold", () => {
  const { FinanceHome } = dashboard();
  const href = (route) => `#/${route}`;
  const html = FinanceHome.queueList({ title: "Invoices on hold", route: "invoices", rows: [
    { record: "PI-1", counterparty: "Deccan Castings", reason: "Price above the order", amount: "₹13,876.80", badge: "Price above the order", tone: "danger", due: "2026-12-11", action: "Review block", time: "3 days" },
    { record: "PI-2", item: "Seal Supply", amount: "₹500", badge: "Uninvoiced", tone: "info", action: "Match invoice" },
    { record: "BA-3", item: "Mehta Forge", badge: "Call-back due", tone: "info", action: "Verify" },
    { record: "BL-4", item: "Bank line", tone: "info", action: "Confirm bank match" },
    { record: "G-5", item: "Invoice", tone: "info", action: "Review match", contextOnly: true },
  ] }, href, { limit: 5, viewAllHref: "#/dashboard" });
  assert.match(html, /is-worklist/);
  assert.equal((html.match(/<tr role="row" data-row-key/g) || []).length, 5);
  assert.equal((html.match(/btn btn-sm btn-next/g) || []).length, 5, "one button per row");
  const verbs = [...html.matchAll(/btn-next"[^>]*>([^<]+)</g)].map((m) => m[1]);
  assert.deepEqual(verbs, ["Review", "Match", "Verify", "Confirm", "View"]);
  assert.doesNotMatch(html, /btn-primary|btn-warn/);
  assert.match(html, /list-money" data-money-paise>₹13,876.80</);
  assert.match(html, /list-money" data-money-paise>₹500.00</);
  assert.equal((html.match(/pill pill-rejected/g) || []).length, 1, "a chip only on the hold");
  assert.match(html, /status-plain">Uninvoiced</);
  assert.match(html, /data-value="2026-12-11">11 Dec</, "short date");
  assert.match(html, /View all \(5\)/);
  assert.match(FinanceHome.queueList({ title: "x", rows: [], none: "No invoices on hold" }, href), /No invoices on hold/);
});

test("Finance dashboard: an invoice only waiting for goods is in no tile, count or work row (the server's queue decides)", async () => {
  const { FinanceHome } = dashboard();
  const invoices = [
    { id: "PI-1", type: "invoice", queue: "hold", status: "blocked", supplier: "Deccan", total: "100", block: "price_variance", reason: "Price above the order", date: "2026-12-01" },
    { id: "PI-2", type: "invoice", queue: "waiting", status: "blocked", supplier: "Seal", total: "200", block: "no_receipt", reason: "Waiting for goods", date: "2026-12-01" },
  ];
  const tiles = {};
  await FinanceHome({
    get: async (url) => url.startsWith("/api/invoices") ? invoices : url === "/api/payment-runs" ? [] : { invoices: [], due: [] }, read: async (_, fallback) => fallback,
    tile: async (key, label, note, action, loader) => { tiles[key] = { label, rows: await loader() }; return tiles[key]; },
    link: (route, id) => `#/${route}/${id || ""}`, today: "2026-12-09", weekStart: "2026-12-07", weekEnd: "2026-12-13",
  });
  assert.equal(tiles.blocked.label, "Invoices on hold");
  assert.deepEqual([...tiles.blocked.rows.map((row) => row.record)], ["PI-1"]);
  assert.equal(tiles["small-suppliers"].label, "Small supplier payments");
  const source = ui("js/views/dash-money.js");
  assert.equal((source.match(/queue === "hold"/g) || []).length >= 2, true, "both holds lists read the server's queue");
  assert.doesNotMatch(source, /status === "blocked"\)\.filter|\.filter\(\(row\) => row\.status === "blocked"/, "no client recount of blocked");
});
