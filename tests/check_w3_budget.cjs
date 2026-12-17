// The Budgets page (owner, 12 Dec; decision 12): columns that add up with full amounts and paise, the period label and
// picker, Review only when a budget change waits for the viewer, the totals row, and the row panel (months, documents).
// Run: node --test tests/check_w3_budget.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const ui = (file) => fs.readFileSync(path.join(__dirname, "../ui", file), "utf8");
const escapeHtml = (value) => String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const load = (file, name, globals = {}) => vm.runInNewContext(`${ui(`js/${file}`)}\n${name}`, globals, { filename: file });
const rupeeDigits = load("badges.js", "rupeeDigits");
const base = {
  escapeHtml, rupeeDigits, formatRupees: load("badges.js", "formatRupees", { rupeeDigits }), tidyMoney: load("badges.js", "tidyMoney", { rupeeDigits }),
  Router: { mayReadAutopilotLog: () => true, register() {} }, businessToday: () => "2026-12-04",
  document: { readyState: "loading", addEventListener() {} },
};
const UI = load("ui-kit.js", "UI", base);
const FinKit = load("views/fin-kit.js", "FinKit", { ...base, UI });
const ManagerKit = { cellBar: ({ tone }) => `<span class="mgr-bar${tone ? ` is-${tone}` : ""}"></span>`, docLink: (no) => no };
const view = () => load("views/manager-budgets.js", "ManagerBudgetsView", { ...base, UI, FinKit, ManagerKit, Auth: { can: () => true } });

const ROW = { holder: "CC-PRD", centre: true, name: "Production (materials)", plant_code: "PLT-CKN", plant: "Plant, Chakan (Pune)",
  budget: "14403740.00", waiting: "344260.00", on_order: "704317.50", spent: "9126720.00", left: "4228442.50", used_pct: "70.6",
  tone: "", status: "ok", change_href: null };
const headings = (html) => [...html.split("</thead>")[0].matchAll(/data-column="([^"]+)"[^>]*>\s*(?:<button[^>]*>)?([^<]+)/g)].map((m) => m[2].trim());

test("Budgets: Cost centre · Budget · Waiting approval · On order · Spent · Left · Used · Action; no Year end, no Status", () => {
  const v = view();
  const html = UI.dataTable({ label: "Budgets", columns: v.columns(), rows: v.tableRows([ROW], 90), open: true });
  assert.deepEqual(headings(html), ["Cost centre", "Budget", "Waiting approval", "On order", "Spent", "Left", "Used", "Action"]);
  assert.doesNotMatch(html, /Year end|Projected|Status|Plant</);
  assert.equal(v.columns("plant")[0].label, "Plant", "the Plant budgets chip names its rows Plant");
});

test("Budgets: every amount in full with paise, never compact", () => {
  const v = view();
  const html = UI.dataTable({ label: "Budgets", columns: v.columns(), rows: v.tableRows([ROW], 90), open: true });
  for (const amount of ["₹1,44,03,740.00", "₹3,44,260.00", "₹7,04,317.50", "₹91,26,720.00", "₹42,28,442.50"]) assert.ok(html.includes(amount), amount);
  assert.doesNotMatch(html, /₹\d+(?:\.\d+)? (?:L|K|Cr)\b/, "no lakh shorthand in the table");
  assert.match(html, /70\.6%/);
});

test("Budgets: amber above the warning share, red above 100%, plain otherwise; a negative Left in red", () => {
  const v = view();
  assert.match(v.usedCell({ ...ROW, tone: "amber", used_pct: "92.0" }, 90), /mgr-used is-warning[\s\S]*92\.0%/);
  assert.match(v.usedCell({ ...ROW, tone: "red", used_pct: "100.1" }, 90), /mgr-used is-danger/);
  assert.doesNotMatch(v.usedCell(ROW, 90), /is-warning|is-danger/);
  const over = v.tableRows([{ ...ROW, left: "-0.01", tone: "red" }], 90)[0].cells.left;
  assert.match(over, /mgr-danger[\s\S]*−₹0\.01/);
});

test("Budgets: Review only when a budget change waits for the viewer, View otherwise", () => {
  const v = view();
  const [plain, waiting] = v.tableRows([ROW, { ...ROW, holder: "CC-TRY", change_href: "#/decision/budget_change/91" }], 90);
  assert.match(plain.cells.actions, /<button[^>]*btn-next[^>]*data-budget-view="c:CC-PRD"[^>]*>View</);
  assert.match(waiting.cells.actions, /<a class="btn btn-sm btn-next" href="#\/decision\/budget_change\/91"[^>]*>Review</);
});

test("Budgets: the totals row puts each sum under its own column", () => {
  const v = view();
  const total = { budget: "16443740.00", waiting: "344260.00", on_order: "710077.50", spent: "9126720.00", left: "6262682.50", used_pct: "61.9" };
  const foot = v.totalRow(v.columns(), total, "Total");
  const cells = [...foot.matchAll(/<td[^>]*>([\s\S]*?)<\/td>/g)].map((m) => m[1].replace(/<[^>]+>/g, ""));
  assert.deepEqual(cells, ["Total", "₹1,64,43,740.00", "₹3,44,260.00", "₹7,10,077.50", "₹91,26,720.00", "₹62,62,682.50", "61.9%", ""]);
});

test("Budgets: the period picker offers the company's period and the year, with the one shown selected", () => {
  const v = view();
  const html = v.periodPicker({ period: "quarter", periods: [{ key: "quarter", label: "FY 2026-27 Q3" }, { key: "year", label: "FY 2026-27" }] });
  assert.match(html, /Period<select name="period">/);
  assert.match(html, /<option value="quarter" selected>FY 2026-27 Q3<\/option>/);
  assert.match(html, /<option value="year">FY 2026-27<\/option>/);
});

test("Budgets: the plant filter lists the plants of the cost centres, All plants first", () => {
  const v = view();
  v.plant = "";
  const data = { rows: [ROW, { ...ROW, holder: "CC-SND", plant_code: "PLT-SND", plant: "Plant 2, Sanand" }, { ...ROW, centre: false, holder: "PLT-CKN" }] };
  const html = v.plantFilter(data);
  assert.match(html, /<option value="" selected>All plants<\/option><option value="PLT-SND">Plant 2, Sanand<\/option><option value="PLT-CKN">Plant, Chakan \(Pune\)<\/option>/);
  assert.equal(v.plantFilter({ rows: [ROW] }), "", "one plant needs no filter");
});

test("Budgets panel: the figures, the period by month and the documents (PR, PO, PI, budget changes) in their columns", () => {
  const v = view();
  const detail = {
    label: "FY 2026-27 Q3", blocked: [], old: [],
    months: [{ period: "2026-04", label: "Apr 2026", budget: "1600000.00", spent: "812000.00", locked: true },
      { period: "2026-12", label: "Dec 2026", budget: "1603740.00", spent: "0.00", locked: false }],
    documents: [
      { doc_no: "PR-2627-00064", kind: "request", what: "Requisition · waiting approval", part: "waiting", amount: "344260.00", href: "#/requisitions/PR-2627-00064" },
      { doc_no: "PO-2627-00067", kind: "order", what: "Purchase order", part: "on_order", amount: "704317.50", href: "#/purchase-orders/PO-2627-00067" },
      { doc_no: "PI-2627-00011", kind: "paid", what: "Invoice paid", part: "spent", amount: "75000.00", href: "#/invoices/PI-2627-00011" },
      { doc_no: "Proposal 91", kind: "budget_change", what: "Budget change · waiting for a decision", part: "pending", amount: "1000.00", href: "#/decision/budget_change/91" },
    ],
  };
  const html = v.panelBody(ROW, detail);
  assert.match(html, /FY 2026-27 Q3 by month/);
  assert.match(html, /Apr 2026 <i class="ti ti-lock mgr-muted" title="Month locked"/);
  for (const label of ["Budget", "Waiting approval", "On order", "Spent", "Left"]) assert.match(html, new RegExp(`<span>${label}</span>`));
  assert.match(html, /href="#\/requisitions\/PR-2627-00064"/);
  assert.match(html, /href="#\/invoices\/PI-2627-00011"/);
  assert.match(html, /href="#\/decision\/budget_change\/91"/);
  assert.match(html, /Not counted yet/);
  assert.ok(html.includes("₹16,03,740.00"), "months in full with paise");
  assert.doesNotMatch(html, /Orders held for budget|Old orders to close/, "only when there are any");
  const held = v.panelBody(ROW, { ...detail, blocked: [{ doc_no: "PO-1", items: "Seal", amount: "150000.00", short_by: "20000.00" }] });
  assert.match(held, /<h3>Orders held for budget <span class="mgr-count">1<\/span>/);
});

test("Budgets: no figure is added up in the page; the totals are the server's", () => {
  const source = ui("js/views/manager-budgets.js");
  assert.doesNotMatch(source, /parseFloat|Number\(row\.(?:budget|waiting|on_order|spent)\)\s*\+/);
  assert.doesNotMatch(source, /ui-kit\.js/);
});
