// The Manager's screens: the decision page header (one trail word for a waiting approval, Reject red and last in More,
// no disabled Approve), supplier documents in words, the dashboard list in the inbox's columns, and the Escalated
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

test("decision header: the waiting step reads Approval, every later step is drawn to come, Reject is red and last in More", () => {
  const html = page().top(requisition({ approve: true, return: true, reject: true }), tree);
  assert.match(html, /class="rec-step-name">Approval<\/span>/);
  assert.doesNotMatch(html, />Approved</, "a step that waits never reads Approved");
  assert.match(html, /Waiting for you/);
  for (const step of ["PO", "Goods received", "Invoice", "Paid"]) assert.match(html, new RegExp(`class="is-todo"[^>]*>[\\s\\S]*?>${step}<`));
  const more = html.slice(html.indexOf("suite-overflow-body"));
  assert.ok(more.indexOf(">Return<") > 0 && more.indexOf(">Return<") < more.indexOf(">Reject<"), "Return first, Reject last");
  assert.match(more, /class="btn btn-sm is-danger"[^>]*data-decide="reject"><i class="ti ti-x"/);
  assert.match(html, /<button type="button" class="btn btn-primary" data-decide="approve">Approve<\/button>/);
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

test("the Manager's dashboard list has the inbox's columns: the type in plain words, a short due date, Next step", () => {
  const board = load("views/home-board.js", "HomeBoard", { ...base, UI, Auth: { can: () => false } });
  const rows = [{ record: "SC-000001", href: "#/decision/stock_check/SC-000001", detail: "10 lines, 4 short", reason: "Stock check", due: "2026-12-05",
    amount: null, action: "Approve" }];
  const html = board.queue(rows, { board: "manager", queue_limit: 5, queue_href: "#/approvals/decisions" });
  const head = html.slice(html.indexOf("hb-flat-head"), html.indexOf('<ol class="hb-queue">'));
  assert.deepEqual([...head.matchAll(/<span(?: class="[^"]*")?>([^<]+)<\/span>/g)].map((m) => m[1]), ["Number", "Type", "Due", "Value", "Next step"]);
  assert.match(html, /<div class="hb-reason hb-type">Stock check<\/div>/);
  assert.doesNotMatch(html, /class="pill/);
  assert.match(html, /<div class="hb-due">5 Dec<\/div>/);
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
