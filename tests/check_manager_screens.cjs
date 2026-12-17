// The Manager's screens: the decision page header (the trail card with the waiting step marked, Reject red and last in More or a
// red button when it is the only extra action, no disabled Approve), supplier documents in words, the dashboard list in the inbox's columns, and the Escalated
// deliveries list the dashboard tile opens. Run: node --test tests/check_manager_screens.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const ui = (file) => fs.readFileSync(path.join(__dirname, "../ui", file), "utf8");
const escapeHtml = (value) => String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const load = (file, name, globals = {}) => vm.runInNewContext(ui(`js/${file}`) + "\n" + name, globals, { filename: file });
const rupeeDigits = load("badges.js", "rupeeDigits");
const plural = load("badges.js", "plural");
const base = {
  escapeHtml, plural, rupeeDigits, formatRupees: load("badges.js", "formatRupees", { rupeeDigits }), tidyMoney: load("badges.js", "tidyMoney", { rupeeDigits }),
  Router: { mayReadAutopilotLog: () => true, register() {}, resolve: () => ({}) }, businessToday: () => "2026-12-10",
  document: { readyState: "loading", addEventListener() {} },
};
const UI = load("ui-kit.js", "UI", base);
const ManagerKit = load("views/manager-kit.js", "ManagerKit", { ...base, UI });
const page = () => load("views/decision-page.js", "DecisionPage", { ...base, UI, ManagerKit });

const requisition = (can) => ({
  type: "requisition", ref: "PR-CKN-2627-00064", doc_no: "PR-CKN-2627-00064", name: "Motor body casting", value: "160200.00",
  type_label: "Requisition", who: "Raised by Rahul Deshmukh", why: "The estimate is above ₹1,00,000", can,
  facts: [{ label: "Requested by", text: "Rahul Deshmukh", sub: "Production" }],
  flags: can.approve ? [] : [{ tone: "red", text: "The budget is used up" }],
});
const tree = { steps: [{ key: "request", documents: [{ no: "PR-CKN-2627-00064", href: "#/requisitions/PR-CKN-2627-00064", date: "2026-11-28" }] }] };

test("decision page: the trail card marks the step waiting for you, later steps are to come; Reject is red and last in More beside Return", () => {
  const html = page().top(requisition({ approve: true, return: true, reject: true }), tree);
  assert.doesNotMatch(html, /rec-std-trail|rec-train-compact/, "no one-line trail in the header");
  const card = html.slice(html.indexOf('<section class="card fin-trail-card">'));
  assert.ok(card.length > 0 && html.indexOf("dec-notes") < html.indexOf("fin-trail-card"), "the card follows the header and the why");
  assert.match(card, /<li class="is-now" aria-current="step">\s*<span class="rec-step-mark"[^>]*><\/span><span class="rec-step-name">Approval<\/span>[\s\S]*?Waiting for you/);
  assert.match(card, /<li class="is-done"[^>]*>[\s\S]*?>Request</);
  for (const step of ["PO", "Delivery", "Invoice", "Payment"]) assert.match(card, new RegExp(`class="is-todo"[^>]*>[\\s\\S]*?>${step}<`));
  assert.doesNotMatch(card, /fin-status-line/, "the card is compact: no status line");
  const more = html.slice(html.indexOf("suite-overflow-body"));
  assert.ok(more.indexOf(">Return<") > 0 && more.indexOf(">Return<") < more.indexOf(">Reject<"), "Return first, Reject last");
  assert.match(more, /class="btn btn-sm is-danger"[^>]*data-decide="reject"><i class="ti ti-x"/);
  assert.match(html, /<button type="button" class="btn btn-primary" data-decide="approve">Approve<\/button>/);
});

test("decision page: the waiting step is the one of the document type (RFQ award, purchase order)", () => {
  const head = (type, can = { approve: true, reject: true }) => ({ ...requisition(can), type });
  const award = page().trail({ steps: [{ key: "request", documents: [] }, { key: "rfq", documents: [{ no: "RFQ-1", href: "#/rfqs/RFQ-1" }] }] }, head("award"));
  assert.match(award, /<li class="is-now"[^>]*>[\s\S]*?>RFQ<[\s\S]*?Award waiting for you/);
  assert.doesNotMatch(award, /rec-step-name">Approval</, "no approval step when the case has none");
  const order = page().trail({ steps: [{ key: "approval", documents: [{ status_code: "approved", who: "Asha", date: "2026-12-01" }] }] }, head("purchase_order"));
  assert.match(order, /<li class="is-done"[^>]*>[\s\S]*?>Approval<[\s\S]*?Asha/);
  assert.match(order, /<li class="is-now"[^>]*>[\s\S]*?>PO<[\s\S]*?Approval waiting for you/);
});

test("decision header: a More menu with one action is that action as a button; Reject is a red outline left of Approve", () => {
  const view = page();
  const only = view.top(requisition({ approve: true, return: false, reject: true }), null);
  assert.doesNotMatch(only, /suite-overflow|>More</, "no menu for one action");
  assert.match(only, /<button type="button" class="btn btn-danger" data-decide="reject">Reject<\/button><button type="button" class="btn btn-primary" data-decide="approve">Approve<\/button>/);
  assert.equal((only.match(/btn-primary/g) || []).length, 1, "Approve stays the one primary");
  const lone = view.top(requisition({ approve: true, return: true, reject: false }), null);
  assert.match(lone, /<button type="button" class="btn" data-decide="return">Return<\/button>/, "a lone Return is a plain button");
  assert.doesNotMatch(lone, /suite-overflow/);
  const alone = view.top(requisition({ approve: false, return: false, reject: true }), null);
  assert.match(alone, /btn-danger" data-decide="reject">Reject/);
  assert.doesNotMatch(alone, /data-decide="approve"/);
  const two = view.top(requisition({ approve: true, return: true, reject: true }), null);
  assert.match(two, /suite-overflow/, "two or more keep the menu");
  assert.doesNotMatch(two.slice(0, two.indexOf("suite-overflow")), /data-decide="reject"/);
  assert.doesNotMatch(view.top(requisition({ approve: false, return: false, reject: false }), null), /suite-overflow|data-decide/);
});

test("decision header: someone who may not approve now sees why, never a disabled Approve", () => {
  const html = page().top(requisition({ approve: false, return: false, reject: false }), tree);
  assert.doesNotMatch(html, /data-decide="approve"|disabled/);
  assert.match(html, /pill pill-rejected[^>]*>On hold</);
  assert.match(html, /<ul class="dec-flags" role="list"><li class="is-red">The budget is used up<\/li>/);
});

test("decision facts: what the title says is left out, a long reason goes under the header, Yes / No reads as its words", () => {
  const view = page();
  const head = { type: "supplier", doc_no: "SUP-008", name: "Sabarmati Corrugators", who: "A new supplier", why: "A new supplier needs approval",
    facts: [{ label: "Supplier", text: "Sabarmati Corrugators", sub: "Packaging" }, { label: "Bank verified", text: "No", sub: "Account not verified", tone: "bad" },
      { label: "Buyer's reason", text: "Cheapest by far", sub: "Neha · 9 Dec" }], flags: [], can: {} };
  assert.deepEqual([...view.facts(head).map(([label]) => label)], ["Category", "Bank account"]);
  assert.match(view.facts(head)[1][1], />Not verified</);
  assert.match(view.notes(head), /Buyer's reason<\/span>\s*“Cheapest by far”/);
  assert.equal(view.documentName("gst_cert"), "GST certificate");
  assert.equal(view.documentName("pan"), "PAN card");
  assert.equal(view.documentName("trade_licence"), "Trade licence");
  assert.match(ManagerKit.recordHeader({ number: "SUP-008", title: "Sabarmati" }), /<h1 class="rec-std-title"><span class="document-number"><span class="doc-no">SUP-008<\/span><\/span>/);
});

test("the Manager's dashboard list is the one work list: Document, Item, Issue, Action; the due date is on hover", () => {
  const board = load("views/home-board.js", "HomeBoard", { ...base, UI, Auth: { can: () => false } });
  const rows = [{ record: "PO-CKN-2627-00067", title: "PO-CKN-2627-00067", href: "#/decision/purchase_order/PO-CKN-2627-00067", detail: "Pune Copper Co. · Neha Kulkarni",
    reason: "Purchase order", due: "2026-12-05", amount: null, action: "Approve" }];
  const html = board.queue(rows, { board: "manager", queue_limit: 5, queue_href: "#/approvals/decisions" });
  assert.deepEqual([...html.matchAll(/data-column="\w+" aria-label="([^"]*)"/g)].map((m) => m[1]), ["Document", "Item", "Issue", "Action"]);
  assert.match(html, />Pune Copper Co\.</, "the item is the start of the detail");
  assert.match(html, />Purchase order</);
  assert.match(html, /due 5 Dec/, "the due date is on hover, not a column");
  assert.match(html, /btn-next[^>]*>Review</);
});

test("the Escalated deliveries tile opens its own list: one row per order line, late days in working days", async () => {
  const view = load("views/manager-reports.js", "ManagerReportsView", { ...base, UI, ManagerKit, FinKit: {},
    API: { getJSON: async () => { throw Object.assign(new Error("no"), { status: 403 }); } } });
  await view.render({ innerHTML: "" }, { report: "team", team: "stuck", stuck: "escalated" });
  assert.equal(view.state.stuck, "escalated");
  const html = view.escalatedTable([
    { po_no: "PO-CKN-2627-00070", line_no: 1, item: "Copper winding wire", supplier: "Shree Wires", buyer: "Neha", due: "2026-12-02", days_late: 7 },
    { po_no: "PO-CKN-2627-00072", line_no: 2, item: "Seal", supplier: "Deccan", buyer: "Neha", due: "2026-12-14", days_late: 0 },
  ]);
  assert.equal((html.match(/data-row-key=/g) || []).length, 2);
  assert.match(html, /Working days late/);
  assert.match(html, />7</);
  assert.match(html, /title="Holding up a production order that starts soon">Not yet due</);
});
