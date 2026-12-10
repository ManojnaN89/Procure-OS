// Finance: reconciliation (ui/js/views/reconciliation.js) and period close (ui/js/views/close.js) on the screen standard.
// Run: node --test tests/check_fin_recon.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const { world, load, listProblems } = require("./ops_support.cjs");

// The verbs a Finance row may carry (the lane's list; STANDARDS.md has the shared ones).
const VERBS = ["Review", "View", "Match", "Confirm", "Verify", "Add to run"];
const source = (file) => fs.readFileSync(path.join(__dirname, "../ui/js/views", file), "utf8");

/** A stand-in element: keeps what a view writes into it, hands back the same child for the same selector. */
function stub(extra = {}) {
  const children = new Map();
  return {
    innerHTML: "", isConnected: true, firstElementChild: {}, dataset: {}, hidden: false, textContent: "",
    querySelector(selector) { if (selector === "dialog[open]") return null; if (!children.has(selector)) children.set(selector, stub()); return children.get(selector); },
    querySelectorAll: () => [], addEventListener() {}, closest: () => null, hasAttribute: () => false,
    ...extra,
  };
}

const terms = { plain: (value) => String(value ?? "").replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()) };

function views({ can = ["invoice.view", "invoice.book", "payment.view", "payment.propose", "gst.reconcile", "track.view", "price.view"], data = {}, elements = {} } = {}) {
  const globals = world({ can, extra: {
    URLSearchParams, Event, setTimeout: () => 0, clearTimeout() {}, Terms: terms, Nav: { menus: [{ key: "reconciliation", tabs: [] }] },
    API: { getJSON: async (url) => { const hit = Object.keys(data).find((key) => url.startsWith(key)); if (!hit) throw new Error(`no data for ${url}`); return data[hit]; } },
    TrackView: { number: (item) => item.no, href: (no) => `#/track/${no}`, link: () => "", load: async () => data.trace },
    PaymentsView: { canRead: () => true }, InvoicesView: { canView: () => true, orderLink: (no) => no },
    PriceVariance: { figure: ({ amount }) => String(amount) }, TrailPageView: { recordLink: () => "" },
    statusBadge: (value) => `<span class="badge">${value}</span>`,
    FinanceDisplay: { dateField: () => "" },
  } });
  const { UI } = globals;
  UI.bindFilterChips = () => {};
  UI.openPreview = (host, options) => { host.panel = options; return host; };
  UI.refreshPanel = () => {};
  UI.insight = ({ summary = "" } = {}) => `<aside class="insight">${summary}</aside>`;
  UI.toast = () => {};
  globals.FinKit = load("views/fin-kit.js", "FinKit", globals);
  globals.document.getElementById = (id) => elements[id] || null;
  globals.document.body = { contains: () => true };
  const { ReconciliationView: Reconciliation, TracePanel } = load("views/reconciliation.js", "({ ReconciliationView, TracePanel })", globals);
  const Close = load("views/close.js", "CloseView", globals);
  globals.ReconciliationView = Reconciliation;
  Reconciliation.vendors = [{ code: "S1", name: "Deccan Castings" }];
  return { UI, Reconciliation, TracePanel, Close, globals };
}

const verbsOf = (html) => [...html.matchAll(/btn-next"[^>]*>([^<]+)</g)].map((m) => m[1]);
const rowsOf = (html) => html.split('<tr role="row" data-row-key').length - 1;
const assertList = (html, rows = rowsOf(html)) => {
  assert.deepEqual(listProblems(html, { rows }), []);
  assert.ok(verbsOf(html).every((verb) => VERBS.includes(verb)), `verbs ${verbsOf(html)}`);
};

test("the checks of the page: the plain names, Small supplier payments as the fifth, the legal term on hover", () => {
  const { Reconciliation, UI } = views();
  assert.deepEqual([...Reconciliation.CHECKS.map(([, label]) => label)],
    ["Supplier statements", "GST credit check", "Received, not invoiced", "Bank lines", "Small supplier payments"]);
  assert.deepEqual([...Reconciliation.TABS.map(([, label]) => label)],
    ["Received, not invoiced", "Supplier statements", "Bank lines", "Small supplier payments", "Tracker"]);
  assert.match(views().globals.FinKit.term("small_supplier"), /title="MSME dues: micro and small suppliers[^"]*MSMED Act/);
  assert.match(views().globals.FinKit.term("gst_credit"), /title="GSTR-2B reconciliation/);
  assert.equal(UI.statusChip("Matched", "done", { act: false }), '<span class="status-plain">Matched</span>');
});

test("bank lines: unmatched and matched are work lists with one soft button each, Confirm only where one payment fits", () => {
  const { Reconciliation } = views();
  const box = stub();
  const open = [
    { id: 1, narration: "NEFT Deccan", utr: "UTR1", value_date: "2026-12-04", amount: "11800.50", direction: "debit", suggestions: ["PAY-1"] },
    { id: 2, narration: "NEFT Seal", utr: "UTR2", value_date: "2026-12-05", amount: "500", direction: "debit", suggestions: ["PAY-2", "PAY-3"] },
    { id: 3, narration: "Refund", utr: "UTR3", value_date: "2026-12-05", amount: "70", direction: "credit", suggestions: ["PAY-4"] },
  ];
  Reconciliation.drawOpenBank(box, open);
  assertList(box.innerHTML, 3);
  assert.deepEqual(verbsOf(box.innerHTML), ["Confirm", "Review", "Review"]);
  assert.match(box.innerHTML, /data-bank-confirm="1"/, "the hook the confirm handler binds is kept");
  assert.match(box.innerHTML, /<span class="list-money" data-money-paise>₹11,800.50<\/span>/);
  assert.match(box.innerHTML, /data-column="date"[^>]*data-value="2026-12-04">4 Dec</);
  assert.match(box.innerHTML, />Bank note</);
  assert.doesNotMatch(box.innerHTML, /Narration|UTR/);
  Reconciliation.drawMatchedBank(box, [{ id: 9, narration: "NEFT", utr: "U9", value_date: "2026-12-01", amount: "10", status: "matched", payment_no: "PAY-9" },
    { id: 10, narration: "NEFT", utr: "U10", value_date: "2026-12-01", amount: "10", status: "waiting" }]);
  assertList(box.innerHTML, 2);
  assert.deepEqual(verbsOf(box.innerHTML), ["View", "View"]);
  assert.doesNotMatch(box.innerHTML, /pill/, "matched is plain words, never a chip");
});

test("small supplier payments: late is a chip and Review, a day left is plain with Add to run, year end has View", async () => {
  const filters = { elements: { mode: { value: "due" } } };
  const box = stub();
  const invoices = [
    { invoice: "PI-1", number: "A1", supplier: "Deccan", supplier_code: "S1", msme_category: "micro", total: "11800", accepted_on: "2026-10-01", limit_days: 45, agreement: true, deadline: "2026-12-01", days_late: 8, days_left: 0 },
    { invoice: "PI-2", number: "A2", supplier: "Deccan", supplier_code: "S1", msme_category: "small", total: "5900.25", accepted_on: "2026-11-01", limit_days: 45, agreement: false, deadline: "2026-12-12", days_late: 0, days_left: 3 },
  ];
  const { Reconciliation, globals } = views({ data: { "/api/reconciliation/msme/year-end": { as_of: "2026-12-09", total_principal: "1", total_past_deadline: "1", total_interest_due: "0", interest_paid: "0",
    suppliers: [{ supplier: "Deccan", supplier_code: "S1", msme_category: "micro", invoices: 2, principal: "100", past_deadline: "50", interest_due: "0", interest_paid: "0" }] },
  "/api/reconciliation/msme": { as_of: "2026-12-09", within: 7, invoices }, "/api/vendors": [] },
  elements: { msmeBox: box, msmeFilters: filters, msmeDate: { value: "9 Dec 2026" }, msmeWithin: { value: "7" }, msmeFy: { value: "2026-27" } } });
  await Reconciliation.loadMsme();
  assertList(box.innerHTML, 2);
  assert.deepEqual(verbsOf(box.innerHTML), ["Review", "Add to run"]);
  assert.match(box.innerHTML, /pill pill-rejected[^>]*>8 days late</, "late: someone must act");
  assert.match(box.innerHTML, /<span class="status-plain">3 days left<\/span>/);
  assert.match(box.innerHTML, /title="45 days from acceptance \(no agreement\)"/);
  assert.match(box.innerHTML, /Pay by/);
  assert.equal(Reconciliation.msmeHandoff({ days_late: 2 }).nextStep, "Review the overdue invoice");
  // a role that cannot propose a run sees View, never a button that does nothing
  const read = views({ can: ["invoice.view", "payment.view"], data: { "/api/reconciliation/msme": { as_of: "2026-12-09", within: 7, invoices }, "/api/vendors": [] },
    elements: { msmeBox: stub(), msmeFilters: filters, msmeDate: { value: "9 Dec 2026" }, msmeWithin: { value: "7" } } });
  await read.Reconciliation.loadMsme();
  assert.deepEqual(verbsOf(read.globals.document.getElementById("msmeBox").innerHTML), ["Review", "View"]);
  filters.elements.mode.value = "year";
  const year = stub();
  globals.document.getElementById = (id) => ({ msmeBox: year, msmeFilters: filters, msmeFy: { value: "2026-27" } })[id];
  await Reconciliation.loadMsme();
  assertList(year.innerHTML, 1);
  assert.deepEqual(verbsOf(year.innerHTML), ["View"]);
});

test("supplier statements: the list opens the record; the comparison lines are a work list that picks the line to explain", () => {
  const { Reconciliation } = views();
  const statement = { id: 4, supplier: "Deccan", supplier_code: "S1", period_from: "2026-11-01", period_to: "2026-11-30", results: [
    { row_no: 1, outcome: "matched", doc_type: "invoice", doc_no: "A1", doc_date: "2026-11-03", their_amount: "100", our_amount: "100", our_ref: "PI-1" },
    { row_no: 2, outcome: "amount_differs", doc_type: "invoice", doc_no: "A2", doc_date: "2026-11-04", their_amount: "250.75", our_amount: "200", difference: "50.75", our_ref: "PI-2" },
    { row_no: 3, outcome: "only_theirs", doc_type: "credit_note", doc_no: "C1", doc_date: "2026-11-05", their_amount: "30", reason: "No such credit note" },
    { row_no: 4, outcome: "only_ours", doc_type: "invoice", doc_no: "A9", doc_date: "2026-11-06", our_amount: "9", resolved_by: "rahul" },
  ] };
  const html = Reconciliation.statementTable(statement);
  assertList(html, 4);
  assert.deepEqual(verbsOf(html), ["View", "Review", "Review", "View"]);
  assert.match(html, /data-statement-line="2"/);
  assert.doesNotMatch(html, /type="radio"/);
  assert.match(html, /<span class="list-money" data-money-paise>₹250.75<\/span>/);
  assert.match(html, /Explained/);
  assert.match(Reconciliation.statementTable(statement, "unexplained").split("<tbody")[1], /A2[\s\S]*C1/);
});

test("received not invoiced: both tables are work lists, supplier lines narrow by the one button", async () => {
  const body = stub();
  const lines = [{ po_no: "PO-1", line_no: 2, description: "Seal", supplier: "Deccan", supplier_code: "S1", since: "2026-11-20", age_days: 19, received_qty: "5", invoiced_qty: "0",
    received_value: "500", invoiced_value: "0", not_invoiced: "500.00", not_received: "0" }];
  const { Reconciliation } = views({ data: { "/api/reconciliation/received-not-invoiced": { as_of: "2026-12-09", not_invoiced: "500", not_received: "0", lines,
    suppliers: [{ supplier: "Deccan", supplier_code: "S1", lines: 1, not_invoiced: "500", not_received: "0" }] }, "/api/vendors": [] },
  elements: { grniBox: body, grniDate: { value: "9 Dec 2026" }, grniFilters: { elements: { supplier: { value: "" } } } } });
  Reconciliation.error = (title, error) => { throw error; };
  await Reconciliation.loadGrni();
  const host = body.querySelector("[data-grni-tables]");
  assertList(host.innerHTML, 2);
  assert.deepEqual(verbsOf(host.innerHTML), ["View", "View"], "nothing is decided here: the supplier row narrows the list, a line opens its balance");
  assert.match(host.innerHTML, /Received, not invoiced by supplier/);
  assert.doesNotMatch(host.innerHTML, /GRNI/);
});

test("the Tracker: one View per document of the chain", async () => {
  const element = stub();
  const trace = { document: "PO-1", stages: [
    { stage: "po", title: "Purchase orders", items: [{ no: "PO-1", date: "2026-12-01", status: "approved", qty: "10", amount: "1180", who: "Neha", href: "#/purchase-orders/PO-1" }] },
    { stage: "invoice", title: "Invoices", items: [{ no: "PI-1", date: "2026-12-05", status: "received", amount: "1180", amount_restricted: true }], restricted: true },
  ] };
  const { TracePanel } = views({ data: { trace } });
  await TracePanel.mount(element, "PO-1");
  assertList(element.innerHTML, 3);
  assert.match(element.innerHTML, /Tracker/);
  assert.doesNotMatch(element.innerHTML, /Order trace/);
});

test("period close: order closure, the register, the tasks and the checklist are work lists with one Next step each", async () => {
  const body = stub();
  const { Close, UI } = views({ data: { "/api/purchase-orders": [
    { id: "PO-1", supplier: "Deccan", status: "part_received", total: "1180" }, { id: "PO-2", supplier: "Seal", status: "closed", total: "500.5" }] } });
  await Close.orders(body);
  const host = body.querySelector("[data-order-closure-list]");
  assertList(host.innerHTML, 2);
  assert.deepEqual(verbsOf(host.innerHTML), ["Review", "View"]);
  assert.match(host.innerHTML, /pill[^>]*>Partly received</);
  const tasks = Close.closeTaskTable([
    { key: "receipts", label: "Receipts posted", owner: "Stores", href: "#/goods-receipt/receipts" },
    { key: "bank", label: "Bank statement reconciled", owner: "Finance", state: "Review", amount: "10.50", href: "#/reconciliation/bank", detail: "2 open" },
    { key: "tds", label: "Tax at source computed", owner: "Finance", state: "Worked out", amount: "5" },
  ]);
  assertList(tasks, 3);
  assert.match(tasks, /Tax at source computed/);
  assert.match(tasks, /pill[^>]*>To review</, "a task to look at is a chip");
  assert.match(tasks, /status-plain"?[^>]*>Not checked</, "a task with no data is plain words, never Not started");
  const checks = Close.monthChecklist({ status: "open", blocking: ["Bank lines open"], warnings: [{ code: "short_close", words: "Old orders", amount: "100" }] });
  assertList(checks, 2);
  assert.match(checks, /pill[^>]*>Blocks close</);
  assert.doesNotMatch(checks, /pill[^>]*>Warning</, "a warning is plain words");
  assert.match(UI.nextStep("View"), /btn-next/);
});

test("period close: a row with no page to open still has its one button, with a note instead of a link", () => {
  const { Close } = views({ can: [] });
  assert.match(Close.closeWarningLink("#/invoices"), /data-no-access/);
  assert.match(Close.stepLink("View", "#/purchase-orders/PO-1"), /href="#\/purchase-orders\/PO-1"/);
});

test("GST credit check: the list, the record's documents and the plain name with GSTR-2B on hover", async () => {
  const box = stub();
  const results = [
    { outcome: "matched", doc_no: "A1", doc_type: "invoice", doc_date: "2026-11-03", supplier_gstin: "27AAAAA0000A1Z5", our_invoice_no: "PI-1", taxable: "1000" },
    { outcome: "missing_in_books", doc_no: "A2", doc_type: "invoice", doc_date: "2026-11-04", supplier_gstin: "27AAAAA0000A1Z5", taxable: "250.5", differences: ["Not in our books"] },
  ];
  const { Close, Reconciliation } = views({ data: { "/api/gst/gstr2b": [
    { id: 1, period: "2026-11", gstin: "27AAAAA0000A1Z5", documents: 2, outcomes: { matched: 1, missing_in_books: 1 } }] },
  elements: { gstList: box } });
  await Close.loadGst();
  const table = box.querySelector("[data-gst-table]").innerHTML;
  assertList(table, 1);
  assert.deepEqual(verbsOf(table), ["Review"]);
  assert.match(table, /GSTIN/);
  assert.deepEqual([...Close.TABS.map(([, label]) => label)], ["Order closure", "Month-end close", "GST credit check", "Price changes and savings"]);
  const host = stub({ hasAttribute: (name) => name === "data-full-gst" });
  const detail = host.querySelector("[data-gst-detail]");
  const page = views({ elements: { gstResult: host } });
  page.Close.showGst({ id: 1, period: "2026-11", gstin: "27AAAAA0000A1Z5", imported_at: "2026-12-01T05:00:00Z", results });
  assertList(detail.innerHTML, 2);
  assert.deepEqual(verbsOf(detail.innerHTML), ["View", "View"]);
  assert.match(host.innerHTML, /class="rec-std-head"/);
  assert.match(host.innerHTML, /data-tab="history"[^>]*>History</);
  assert.doesNotMatch(host.innerHTML, /Activity/);
  assert.ok(Reconciliation);
});

test("no screen of these two files shows the old names; legal terms live only in hover text", () => {
  for (const file of ["reconciliation.js", "close.js"]) {
    const text = source(file);
    for (const old of ["Activity", "MSME dues", "GSTR-2B Reconciliation", "Goods received, no invoice", "Bank reconciliation", "Narration", "GRNI by supplier", "Order trace", "Small suppliers (MSME)"]) {
      assert.ok(!text.includes(old), `${file} still says "${old}"`);
    }
    assert.doesNotMatch(text, /<table class="data-table/, `${file} draws a raw table`);
    assert.doesNotMatch(text, /class="btn btn-sm btn-primary" data-bank-confirm/, "no coloured button in a row");
  }
  assert.doesNotMatch(source("close.js"), /Price variance|PPV vs/);
});

test("the statements list and the month register are work lists; the month is a record with Checklist and History", async () => {
  const list = stub();
  const { Reconciliation } = views({ data: { "/api/reconciliation/vendor-statements": [
    { id: 1, supplier: "Deccan", supplier_code: "S1", period_from: "2026-11-01", period_to: "2026-11-30", lines: 12, matched: 9, amount_differs: 2, only_theirs: 1, only_ours: 0, imported_at: "2026-12-01T05:00:00Z" },
    { id: 2, supplier: "Seal", supplier_code: "S2", period_from: "2026-11-01", period_to: "2026-11-30", lines: 4, matched: 4, amount_differs: 0, only_theirs: 0, only_ours: 0, imported_at: "2026-12-02T05:00:00Z" }] },
  elements: { stmtList: list } });
  await Reconciliation.loadStatements();
  const table = list.querySelector("[data-statement-table]").innerHTML;
  assertList(table, 2);
  assert.deepEqual(verbsOf(table), ["Review", "View"]);
  assert.match(table, /title="Amount differs 2 · missing in our books 1 · missing on their statement 0">3</);

  const months = stub(), preview = stub(), budget = stub();
  const view = views({ data: {
    "/api/close/periods?fy": { fy: "2026-27", can_lock: "2026-11", can_close: false, year_closed: false, periods: [
      { period: "2026-11", label: "Nov 2026", status: "open", grni_total: "500.25" }, { period: "2026-12", label: "Dec 2026", status: "future", grni_total: null }] },
    "/api/close/periods/2026-11": { period: "2026-11", label: "Nov 2026", status: "open", blocking: ["Bank lines open"], warnings: [], grni_total: "500.25" },
  }, elements: { closeMonths: months, closeFy: { value: "2026-27" }, closePreview: preview, closeBudget: budget } });
  await view.Close.loadMonths();
  const register = months.querySelector("[data-period-register]").innerHTML;
  assertList(register, 2);
  assert.deepEqual(verbsOf(register), ["Review", "View"]);
  assert.match(register, /<span class="list-money" data-money-paise>₹500.25<\/span>/);
  assert.match(preview.innerHTML, /class="rec-std-head"/);
  assert.match(preview.innerHTML, /data-tab="checklist"[^>]*>Checklist</);
  assert.match(preview.innerHTML, /data-tab="history"[^>]*>History</);
  assert.doesNotMatch(preview.innerHTML, /Activity|ti-robot/);
  assertList(preview.innerHTML.slice(preview.innerHTML.indexOf("Month-end tasks") - 120));
});
