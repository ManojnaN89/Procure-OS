// Finance: reconciliation (ui/js/views/reconciliation.js) and period close (ui/js/views/close.js) on the screen standard.
// Run: node --test tests/check_fin_recon.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const { world, load, listProblems } = require("./ops_support.cjs");

// The verbs a Finance row may carry (the lane's list; STANDARDS.md has the shared ones).
const VERBS = ["Review", "View", "Match", "Confirm", "Verify", "Add to run", "Accept with reason", "Remind"];
const source = (file) => fs.readFileSync(path.join(__dirname, "../ui/js/views", file), "utf8");

/** A stand-in element: keeps what a view writes into it, hands back the same child for the same selector. */
function stub(extra = {}) {
  const children = new Map();
  return {
    innerHTML: "", isConnected: true, firstElementChild: {}, dataset: {}, hidden: false, textContent: "", value: "",
    querySelector(selector) { if (selector === "dialog[open]") return null; if (!children.has(selector)) children.set(selector, stub()); return children.get(selector); },
    querySelectorAll: () => [], addEventListener() {}, closest: () => null, hasAttribute: () => false, setAttribute() {}, removeAttribute() {},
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

test("the checks of the page: the plain names, Goods vs invoices as the third, Small supplier payments as the fifth, the legal term on hover", () => {
  const { Reconciliation, UI } = views();
  assert.deepEqual([...Reconciliation.CHECKS.map(([, label]) => label)],
    ["Supplier statements", "GST credit check", "Goods vs invoices", "Bank lines", "Small supplier payments"]);
  // the older route list (overview tiles, the Tracker page) uses the same names
  assert.deepEqual([...Reconciliation.TABS.map(([, label]) => label)],
    ["Goods vs invoices", "Supplier statements", "Bank lines", "Small supplier payments", "Tracker"]);
  assert.match(views().globals.FinKit.term("small_supplier"), /title="MSME dues: micro and small suppliers[^"]*MSMED Act/);
  assert.match(views().globals.FinKit.term("gst_credit"), /title="GSTR-2B reconciliation/);
  assert.equal(UI.statusChip("Matched", "done", { act: false }), '<span class="status-plain">Matched</span>');
});

test("bank lines: not matched and matched are work lists with one soft button each, Narration, Withdrawal and Deposit columns, Confirm only where one payment fits", () => {
  const { Reconciliation } = views();
  const box = stub();
  const open = [
    { id: 1, narration: "NEFT Deccan", utr: "UTR1", value_date: "2026-12-04", amount: "11800.50", direction: "debit", suggestions: ["PAY-1"] },
    { id: 2, narration: "NEFT Seal", utr: "UTR2", value_date: "2026-12-05", amount: "500", direction: "debit", suggestions: ["PAY-2", "PAY-3"] },
    { id: 3, narration: "Refund", utr: "UTR3", value_date: "2026-12-05", amount: "70", direction: "credit", suggestions: ["PAY-4"] },
  ];
  const matched = [{ id: 9, narration: "NEFT", utr: "U9", value_date: "2026-12-01", amount: "10", status: "matched", payment_no: "PAY-9" },
    { id: 10, narration: "NEFT", utr: "U10", value_date: "2026-12-01", amount: "10", status: "waiting" }];
  Reconciliation.drawBank(box, "unmatched", open, matched);
  assertList(box.innerHTML, 3);
  assert.deepEqual(verbsOf(box.innerHTML), ["Confirm", "Review", "Review"]);
  assert.match(box.innerHTML, /data-bank-confirm="1"/, "the hook the confirm handler binds is kept");
  assert.match(box.innerHTML, /<span class="list-money" data-money-paise>₹11,800.50<\/span>/);
  assert.match(box.innerHTML, /data-column="date"[^>]*data-value="2026-12-04">4 Dec</);
  const heads = [...box.innerHTML.matchAll(/<th[^>]*data-column="([^"]+)"/g)].map((m) => m[1]);
  assert.deepEqual(heads, ["date", "line", "ref", "withdrawal", "deposit", "status", "actions"], "the bank's own words, then Withdrawal and Deposit, then the status and the one button");
  assert.match(box.innerHTML, />Narration</);
  assert.match(box.innerHTML, />Withdrawal</);
  assert.match(box.innerHTML, />Deposit</);
  assert.doesNotMatch(box.innerHTML, />Bank note<|>In or out</);
  // money out lands in Withdrawal, money in (the refund) in Deposit, the other column holds a dash
  const refund = box.innerHTML.split('data-row-key="open:3"')[1].split("</tr>")[0];
  assert.match(refund.split('data-column="withdrawal"')[1].split("</td>")[0], />—$/);
  assert.match(refund.split('data-column="deposit"')[1].split("</td>")[0], /₹70/);
  assert.match(box.innerHTML, /pill[^>]*>Not matched</, "an open line is a chip: someone must match it");
  Reconciliation.drawBank(box, "matched", open, matched);
  assertList(box.innerHTML, 2);
  assert.deepEqual(verbsOf(box.innerHTML), ["View", "View"]);
  assert.doesNotMatch(box.innerHTML, /pill/, "matched is plain words, never a chip");
  assert.match(box.innerHTML, /status-plain[^>]*>Matched</);
  Reconciliation.drawBank(box, "all", open, matched);
  assertList(box.innerHTML, 5);
  assert.deepEqual(verbsOf(box.innerHTML), ["Confirm", "Review", "Review", "View", "View"]);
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
  assert.deepEqual([...box.innerHTML.matchAll(/<th[^>]*data-column="([^"]+)"/g)].map((m) => m[1]),
    ["code", "invoice", "supplier", "category", "deadline", "standing", "total", "actions"], "each row is a supplier's invoice: Supplier ID first");
  assert.match(box.innerHTML, /aria-label="Supplier ID"/);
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

test("goods vs invoices: one work list with No invoice yet and No goods yet filters, one View per line, exact totals", async () => {
  const body = stub();
  const lines = [
    { po_no: "PO-1", line_no: 2, description: "Seal", supplier: "Deccan", supplier_code: "S1", since: "2026-11-20", age_days: 19, received_qty: "5", invoiced_qty: "0",
      received_value: "500", invoiced_value: "0", not_invoiced: "500.00", not_received: "0" },
    { po_no: "PO-2", line_no: 1, description: "Bearing", supplier: "Deccan", supplier_code: "S1", since: "2026-12-01", age_days: 8, received_qty: "0", invoiced_qty: "2",
      received_value: "0", invoiced_value: "250.50", not_invoiced: "0", not_received: "250.50" },
  ];
  const { Reconciliation, UI } = views({ data: { "/api/reconciliation/received-not-invoiced": { as_of: "2026-12-09", not_invoiced: "500", not_received: "250.50", lines,
    suppliers: [{ supplier: "Deccan", supplier_code: "S1", lines: 2, not_invoiced: "500", not_received: "250.50" }] }, "/api/vendors": [] } });
  Reconciliation.error = (title, error) => { throw error; };
  let chosen = () => { throw new Error("the filter chips were not bound"); };
  UI.bindFilterChips = (host, onChoose) => { if (host.innerHTML.includes("No invoice yet")) chosen = onChoose; };
  await Reconciliation.grni(body);
  const bar = body.querySelector("[data-grni-bar]").innerHTML;
  const chips = [...bar.matchAll(/data-filter-key="(\w+)"[^>]*>\s*([^<]+?)\s*<span>(\d+)<\/span>/g)].map((m) => `${m[1]}:${m[2]}:${m[3]}`);
  assert.deepEqual(chips, ["not_invoiced:No invoice yet:1", "not_received:No goods yet:1", "all:All:2"], "the two filters with their counts, then All");
  assert.doesNotMatch(bar, /Received, not invoiced|GRNI/);
  const box = body.querySelector("#grniBox");
  assertList(box.innerHTML, 2);
  assert.deepEqual(verbsOf(box.innerHTML), ["View", "View"], "nothing is decided here: a line opens its balance");
  const heads = [...box.innerHTML.matchAll(/<th[^>]*data-column="([^"]+)"/g)].map((m) => m[1]);
  assert.deepEqual(heads, ["order", "item", "supplier", "since", "not_invoiced", "not_received", "actions"]);
  assert.match(box.innerHTML, />PO no\.</);
  assert.match(box.innerHTML, /<tfoot>[\s\S]*₹500.00[\s\S]*₹250.50[\s\S]*<\/tfoot>/, "the total row adds each column in paise");
  assert.doesNotMatch(box.innerHTML, /Received, not invoiced by supplier|GRNI/);
  chosen("not_received");
  assertList(box.innerHTML, 1);
  assert.match(box.innerHTML, /PO-2/);
  assert.doesNotMatch(box.innerHTML, /PO-1/);
  chosen("not_invoiced");
  assert.match(box.innerHTML, /PO-1/);
  assert.doesNotMatch(box.innerHTML, /PO-2/);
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

test("period close: order closure, the checklist from the server's checks and the warnings are work lists with their buttons", async () => {
  const body = stub();
  const { Close, UI, globals } = views({ can: ["invoice.view", "payment.view", "budget.manage"], data: { "/api/purchase-orders": [
    { id: "PO-1", supplier: "Deccan", status: "part_received", total: "1180" }, { id: "PO-2", supplier: "Seal", status: "closed", total: "500.5" }] } });
  await Close.orders(body);
  const host = body.querySelector("[data-order-closure-list]");
  assertList(host.innerHTML, 2);
  assert.deepEqual(verbsOf(host.innerHTML), ["Review", "View"]);
  assert.match(host.innerHTML, /pill[^>]*>Partly received</);
  // the checklist comes from the server's checks: done, accepted with a reason, or open, each with who it is with
  globals.Auth.me = { user_id: 7 };
  const finance = { user_id: 7, name: "Anita", role: "Finance" };
  const preview = { period: "2026-11", status: "open", can_close: false, grni_total: "500.25", warnings: [{ code: "short_close", words: "Old orders", amount: "100" }, { code: "msme", words: "2 small supplier invoices are late", amount: "7000" }],
    left: ["Bank statement matched (with you)"], checks: [
      { key: "receipts", label: "Receipts posted", status: "done", with: { user_id: 3, name: "Sunil", role: "Operations" }, words: "", amount: null, link: null, may_act: false, can_remind: false },
      { key: "bank", label: "Bank statement matched", status: "open", with: finance, words: "2 open", amount: "10.50", link: "#/reconciliation/bank", may_act: true, can_remind: false },
      { key: "statements", label: "Supplier statements matched", status: "open", with: { user_id: 8, name: "Ravi", role: "AP" }, words: "1 difference", amount: null, link: null, may_act: false, can_remind: true },
      { key: "tds", label: "Tax at source worked out", status: "accepted", with: finance, words: "", amount: "5", link: "#/payments/tds", may_act: true,
        accepted: { by_name: "Anita", at: "2026-12-02T05:00:00Z", reason: "Section waits for the CA" } },
      { key: "prices", label: "Price changes accepted or recovered", status: "open", with: null, words: "", amount: null, link: null, may_act: false, can_remind: false },
    ] };
  const { tasks: found } = await Close.closeTasks(preview);
  assert.deepEqual(found.map((task) => task.key), ["receipts", "bank", "statements", "tds", "prices", "accrue"], "the server's checks in its order, then the frozen goods vs invoices row");
  const tasks = Close.closeTaskTable(Close.orderedTasks(found, preview));
  const rowOf = (html, key) => html.split(`data-row-key="${key}"`)[1].split("</tr>")[0];
  const buttons = (html, key) => [...rowOf(html, key).matchAll(/btn-next"[^>]*>([^<]+)</g)].map((m) => m[1]);
  assert.deepEqual([...tasks.matchAll(/data-row-key="([^"]+)"/g)].map((m) => m[1]), ["bank", "statements", "prices", "msme", "tds", "accrue", "receipts"], "open checks first, then the warning, then accepted, frozen and done");
  assert.match(tasks, /class="data-table suite-table is-worklist"/);
  assert.doesNotMatch(tasks, /btn-primary|btn-warn|btn-danger| disabled/, "a soft button, never a coloured or disabled one");
  assert.deepEqual([...tasks.matchAll(/<th[^>]*data-column="([^"]+)"[^>]*aria-label="([^"]+)"/g)].map((m) => `${m[1]}:${m[2]}`),
    ["task:Check", "owner:With", "status:Status", "amount:Amount", "actions:Action"]);
  assert.deepEqual(buttons(tasks, "bank"), ["Accept"], "my own open check: one button, Accept (with a reason)");
  assert.match(rowOf(tasks, "bank"), /data-check-accept="bank"/);
  assert.match(rowOf(tasks, "bank"), /aria-label="Accept Bank statement matched with a reason"/);
  assert.match(rowOf(tasks, "bank"), /<a class="suite-cell-text" href="#\/reconciliation\/bank"[^>]*>Bank statement matched</, "the check's name opens its page");
  assert.deepEqual(buttons(tasks, "statements"), ["Remind"], "someone else's open check: Remind, nothing to work on");
  assert.match(rowOf(tasks, "statements"), /data-check-remind="statements"/);
  // with someone else, Remind stays the button even when this person could also do the check's work
  const mine = Close.closeTaskTable(Close.orderedTasks(found.map((task) => task.key === "statements"
    ? { ...task, mayAct: true, href: "#/reconciliation/supplier-statements" } : task), preview));
  assert.deepEqual(buttons(mine, "statements"), ["Remind"], "a check with another person offers Remind, not Accept");
  assert.deepEqual(buttons(tasks, "prices"), [], "a check nobody can act on has no button");
  assert.deepEqual(buttons(tasks, "tds"), ["View"], "an accepted check can only be looked at");
  assert.deepEqual(buttons(tasks, "receipts"), [], "a done check of another person has nothing to do");
  assert.match(rowOf(tasks, "bank"), /title="Anita · Finance">You</, "the person's name, You for the viewer");
  assert.match(rowOf(tasks, "statements"), />Ravi</);
  assert.match(rowOf(tasks, "prices"), />Nobody holds the role</);
  assert.match(rowOf(tasks, "bank"), /pill[^>]*>To do</, "an open check is a chip: someone must act");
  assert.match(rowOf(tasks, "tds"), /status-plain"[^>]*>Accepted</);
  assert.match(rowOf(tasks, "tds"), /title="Accepted by Anita: Section waits for the CA"/, "the reason is on hover");
  assert.match(rowOf(tasks, "receipts"), /status-plain">Done</);
  assert.match(rowOf(tasks, "accrue"), /status-plain">Frozen at close</);
  assert.equal((tasks.match(/class="pill /g) || []).length, 3, "only the three open checks are chips");
  assert.match(rowOf(tasks, "bank"), /data-value="10.50"><span class="list-money" data-money-paise>₹10.50</, "money with paise");
  // a reminder sent today is said, not sent twice
  const reminded = Close.closeTaskTable(Close.orderedTasks(found.map((task) => ({ ...task, remindedToday: true })), preview));
  assert.match(rowOf(reminded, "statements"), /data-reminded[^>]*title="Ravi was reminded today"|title="Ravi was reminded today"[^>]*data-reminded/);
  // a warning the checks do not cover is a row of its own: plain words and the page that shows it
  assert.match(rowOf(tasks, "msme"), /status-plain"[^>]*>Warning</);
  assert.deepEqual(buttons(tasks, "msme"), ["Review"]);
  assert.doesNotMatch(tasks, /Old orders/, "the order closure check already covers its own warning");
  // Accept with reason is Finance's: a reader with no budget permission has only the page
  const reader = views({ can: ["invoice.view", "payment.view"] });
  reader.globals.Auth.me = { user_id: 7 };
  assert.deepEqual(buttons(reader.Close.closeTaskTable(reader.Close.orderedTasks(found, preview)), "bank"), ["Review"]);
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
    for (const old of ["Activity", "MSME dues", "GSTR-2B Reconciliation", "Goods received, no invoice", "Bank reconciliation", "Bank note", "In or out", "GRNI by supplier", "Order trace", "Small suppliers (MSME)"]) {
      assert.ok(!text.includes(old), `${file} still says "${old}"`);
    }
    assert.doesNotMatch(text, /<table class="data-table/, `${file} draws a raw table`);
    assert.doesNotMatch(text, /class="btn btn-sm btn-primary" data-bank-confirm/, "no coloured button in a row");
  }
  assert.doesNotMatch(source("close.js"), /Price variance|PPV vs/);
});

test("the statements list and the month register are work lists; the month is a record with Checklist and History", async () => {
  const list = stub();
  const { Reconciliation, UI } = views({ data: {
    // the difference of each statement is read from its own record
    "/api/reconciliation/vendor-statements/1": { comparison: { matched: 9, imported: 12, difference: "50.75" } },
    "/api/reconciliation/vendor-statements/2": { comparison: { matched: 4, imported: 4, difference: "0" } },
    "/api/reconciliation/vendor-statements": [
    { id: 1, supplier: "Deccan", supplier_code: "S1", period_from: "2026-11-01", period_to: "2026-11-30", lines: 12, matched: 9, amount_differs: 2, only_theirs: 1, only_ours: 0, imported_at: "2026-12-01T05:00:00Z" },
    { id: 2, supplier: "Seal", supplier_code: "S2", period_from: "2026-11-01", period_to: "2026-11-30", lines: 4, matched: 4, amount_differs: 0, only_theirs: 0, only_ours: 0, imported_at: "2026-12-02T05:00:00Z" }] },
  elements: { stmtList: list } });
  let chosen = () => { throw new Error("the filter chips were not bound"); };
  UI.bindFilterChips = (host, onChoose) => { chosen = onChoose; };
  await Reconciliation.loadStatements();
  const table = list.querySelector("[data-statement-table]").innerHTML;
  assertList(table, 2);
  assert.deepEqual(verbsOf(table), ["Review", "View"]);
  assert.deepEqual([...table.matchAll(/<th[^>]*data-column="([^"]+)"[^>]*aria-label="([^"]+)"/g)].map((m) => `${m[1]}:${m[2]}`),
    ["code:Supplier ID", "supplier:Supplier", "period:Period", "date:Imported", "lines:Lines matched", "status:Status", "difference:Difference", "actions:Action"],
    "Supplier ID first, then the name; each row is a supplier");
  assert.match(table, /data-column="code"[^>]*>\s*<span class="suite-cell-text supplier-id"[^>]*>S1</, "the supplier's own code in the Supplier ID column");
  assert.match(table, /title="Amount differs 2 · missing in our books 1 · missing on their statement 0" class="pill[^>]*>Needs review</, "a chip only where someone must act");
  assert.match(table, /status-plain">Matched</);
  assert.match(table, /9 of 12/);
  assert.match(table, /<span class="is-late"><span class="list-money" data-money-paise>₹50.75<\/span><\/span>/, "a difference is red, with paise");
  assert.match(table, /<tfoot>[\s\S]*₹50.75[\s\S]*<\/tfoot>/, "the total row");
  chosen("review");
  assert.deepEqual(verbsOf(list.querySelector("[data-statement-table]").innerHTML), ["Review"], "Needs review narrows the list to the statements with a difference");

  const months = stub(), preview = stub(), budget = stub();
  const view = views({ data: {
    "/api/close/periods?fy": { fy: "2026-27", can_lock: "2026-11", can_close: false, year_closed: false, periods: [
      { period: "2026-11", label: "Nov 2026", status: "open", grni_total: "500.25" }, { period: "2026-12", label: "Dec 2026", status: "future", grni_total: null }] },
    "/api/close/periods/2026-11": { period: "2026-11", label: "Nov 2026", status: "open", blocking: [], warnings: [], grni_total: "500.25", can_close: false,
      left: ["Bank statement matched (with Anita)"], checks: [
        { key: "bank", label: "Bank statement matched", status: "open", with: { user_id: 7, name: "Anita", role: "Finance" }, words: "2 open", amount: "10.50", link: "#/reconciliation/bank", may_act: true, can_remind: false },
        { key: "receipts", label: "Receipts posted", status: "done", with: { user_id: 3, name: "Sunil", role: "Operations" }, words: "", amount: null, link: null, may_act: false, can_remind: false }] },
  }, elements: { closeMonths: months, closeFy: { value: "2026-27" }, closePreview: preview, closeBudget: budget } });
  await view.Close.loadMonths();
  const register = months.querySelector("[data-period-register]").innerHTML;
  assertList(register, 2);
  assert.deepEqual(verbsOf(register), ["Review", "View"]);
  assert.match(register, /<span class="list-money" data-money-paise>₹500.25<\/span>/);
  assert.match(preview.innerHTML, /class="rec-std-head"/);
  assert.match(preview.innerHTML, /data-tab="checklist"[^>]*>Checklist <span class="cx-tab-count">2<\/span><\/button>/, "the count is the server's checks, not the frozen goods row");
  assert.match(preview.innerHTML, /data-tab="history"[^>]*>History<\/button>/);
  assert.doesNotMatch(preview.innerHTML, /Activity|ti-robot/);
  // the trail says how many checks are done and who the close waits for
  assert.match(preview.innerHTML, /rec-step-name">Checks<[\s\S]*?<span class="is-amount">1 of 2 done<\/span>/);
  assert.match(preview.innerHTML, /<b>Cannot close yet<\/b> · 1 check neither done nor accepted: Bank statement matched \(with Anita\)/);
  // the checklist inside the record is the same work list: worst first, one soft button where the person may act
  const checklist = preview.innerHTML.split("<div data-month-checklist>")[1].split('<div id="monthNote"')[0];
  assert.match(checklist, /class="data-table suite-table is-worklist"/);
  assert.deepEqual([...checklist.matchAll(/data-row-key="([^"]+)"/g)].map((m) => m[1]), ["bank", "accrue", "receipts"], "open first, the frozen figure, then done");
  assert.deepEqual(verbsOf(checklist), ["Review", "View"]);
  assert.doesNotMatch(checklist, /btn-primary|btn-warn|btn-danger/);
  assert.doesNotMatch(preview.innerHTML, /id="monthCloseOpen"/, "a reader has no Close month");
  // Finance, with a check left: Close month is there but waits, and says why
  const finance = stub();
  const money = views({ can: ["budget.manage", "invoice.view", "payment.view"], data: { "/api/close/periods?fy": { fy: "2026-27", can_lock: "2026-11", can_close: false, year_closed: false,
    periods: [{ period: "2026-11", label: "Nov 2026", status: "open", grni_total: "500.25" }] },
  "/api/close/periods/2026-11": { period: "2026-11", label: "Nov 2026", status: "open", blocking: [], warnings: [], grni_total: "500.25", can_close: false, left: ["Bank statement matched (with you)"],
    checks: [{ key: "bank", label: "Bank statement matched", status: "open", with: { user_id: 7, name: "Anita", role: "Finance" }, words: "2 open", amount: "10.50", link: "#/reconciliation/bank", may_act: true, can_remind: false }] } },
  elements: { closeMonths: stub(), closeFy: { value: "2026-27" }, closePreview: finance, closeBudget: stub() } });
  money.globals.Auth.me = { user_id: 7 };
  await money.Close.loadMonths();
  assert.match(finance.innerHTML, /id="monthCloseOpen" disabled title="Each check must be done or accepted with a reason first">Close month</);
  assert.deepEqual(verbsOf(finance.innerHTML.split("<div data-month-checklist>")[1].split('<div id="monthNote"')[0]).slice(0, 1), ["Accept"]);
});

test("bank line of another amount: the payment is offered with its amount, the gap is said in words, and a reason is needed before it is sent", async () => {
  const bankPreview = stub();
  const { Reconciliation, globals, UI } = views({ elements: { bankPreview } });
  const posts = [];
  globals.API.postJSON = async (url, body) => { posts.push([url, JSON.parse(JSON.stringify(body))]); return { ok: true, data: {} }; };
  UI.actionToast = () => {};
  const form = stub();
  form.elements = { what: { value: "match" }, payment: { value: "PAY-6" }, reason: { value: " " } };
  const open = UI.openPreview;
  UI.openPreview = (host, options) => { open(host, options); const panel = stub(); const inner = panel.querySelector;
    panel.querySelector = (selector) => selector === "form" ? form : selector === "[data-close-panel]" ? { click() {} } : inner(selector); host.built = panel; return panel; };
  Reconciliation.loadBank = async () => {};
  const row = { id: 10, kind: "open", narration: "NEFT PAY-6", amount: "160955.00", direction: "debit", value_date: "2026-12-04", choices: ["match", "bank_charge", "not_ours"],
    suggestions: [], other_amounts: [{ payment: "PAY-6", amount: "161955.00", difference: "-1000.00" }], why: "the amount differs: payment PAY-6 is ₹1,61,955.00" };
  Reconciliation.bankLinePanel(row, null, {});
  const html = bankPreview.panel.groups.map((group) => group.html).join("");
  assert.match(html, /PAY-6 · ₹1,61,955/);
  assert.match(form.querySelector("[data-bank-gap]").textContent, /₹1,000.* less than the payment/);
  assert.equal(form.querySelector("[data-bank-reason]").hidden, false);
  assert.equal(bankPreview.built.querySelector("[data-panel-primary]").textContent, "Accept difference");

  await form.onsubmit({ preventDefault() {} });
  assert.deepEqual(posts, [], "no reason, nothing sent");
  assert.match(bankPreview.built.querySelector("[data-panel-notice]").textContent, /Enter a reason/);

  form.elements.reason.value = "bank fee";
  await form.onsubmit({ preventDefault() {} });
  assert.deepEqual(posts, [["/api/reconciliation/bank-lines/10/confirm", { payment: "PAY-6", reason: "bank fee" }]]);
});
