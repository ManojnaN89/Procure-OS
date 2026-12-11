// Round 2, wave 2 (11 Dec): the screen rules apply the same way to the Manager, Buyer, Operations and Admin views:
// "you" for the viewer's own name, the inbox columns and chips, the Manager's "Item", "Coming up" on every board, the
// Team page, "Pick" and "Award to recommended instead", the rule in words with its code on hover, a run ends at Paid.
// Run: node --test tests/check_w2_roles_ui.cjs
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
const Auth = { me: { display_name: "Anil Mehta", user_id: 5 }, can: () => true };
const base = {
  escapeHtml, plural, rupeeDigits, formatRupees: load("badges.js", "formatRupees", { rupeeDigits }), tidyMoney: load("badges.js", "tidyMoney", { rupeeDigits }),
  Router: { mayReadAutopilotLog: () => true, register() {}, resolve: () => ({}) }, businessToday: () => "2026-12-04", Auth,
  document: { readyState: "loading", addEventListener() {}, createElement: () => ({ set innerHTML(html) { this.html = html; }, get innerHTML() { return this.html; } }) },
};
const UI = load("ui-kit.js", "UI", base);
const ManagerKit = load("views/manager-kit.js", "ManagerKit", { ...base, UI });

test("the viewer's own name reads as you, in a status line, a trail and a With column", () => {
  assert.equal(UI.you("Anil Mehta"), "you");
  assert.equal(UI.you("Anil Mehta, Finance"), "you");
  assert.equal(UI.you("Neha Kulkarni"), "Neha Kulkarni");
  assert.equal(UI.withWho("Anil Mehta"), "With you");
  assert.equal(UI.withWho("Neha Kulkarni", { lower: true }), "with Neha Kulkarni");
  assert.equal(UI.youIn("1 check not done: Bank lines (with Anil Mehta)"), "1 check not done: Bank lines (with you)");
  assert.equal(UI.you(""), "");
});

test("the inbox chips can put All first", () => {
  const items = [{ key: "all", label: "All", count: 3 }, { key: "requisition", label: "Requisitions", count: 2 }];
  const first = UI.filterChips({ label: "Views", items, allFirst: true });
  assert.ok(first.indexOf(">All") < first.indexOf(">Requisitions"), "All first");
  const last = UI.filterChips({ label: "Views", items });
  assert.ok(last.indexOf(">Requisitions") < last.indexOf(">All"), "All last by default");
});

test("the approvals inbox: columns, tick boxes only on a bulk kind, rule in words with its code on hover, Waiting as a number", () => {
  const rows = [{ type: "requisition", type_label: "Requisition", doc_no: "PR-1", what: "Pump shaft and 2 more lines", value: "57600.00", due: "2026-12-18",
    waiting: 9, escalated: true, bulk: true, why: "Above ₹50,000", rule: "REQ-02 v1", href: "#/decision/requisition/PR-1" },
  { type: "budget_change", type_label: "Budget change", doc_no: "Proposal 91", what: "Trial pump tooling", value: "1000.00", waiting: 0, bulk: false,
    why: "Budget change", href: "#/decision/budget_change/91" }];
  const inbox = load("views/approvals-inbox.js", "ApprovalsInbox", { ...base, UI, FinKit: {}, DecisionsView: {}, ApprovalsFeed: { rows, tabs: [] } });
  const all = inbox.tableFor("all");
  assert.deepEqual([...all.matchAll(/data-column="\w+" aria-label="([^"]*)"/g)].map((m) => m[1]),
    ["Document", "What", "Why with you", "Needed by", "Waiting (days)", "Value", "Action"]);
  assert.doesNotMatch(all, /suite-select|data-approve-selected/, "no tick boxes on All");
  assert.match(inbox.tableFor("requisition"), /suite-select/);
  assert.match(all, /title="Above ₹50,000 · REQ-02 v1">Above ₹50,000</, "the code is on hover only");
  assert.doesNotMatch(all.replace(/title="[^"]*"/g, ""), /REQ-02/, "the code is not shown");
  assert.match(all, /<span class="is-red" title="9 working days">9<\/span>/, "red once escalated, a plain number");
  assert.doesNotMatch(all, /\+₹/);
});

test("the Manager's board names the Item and every board draws Coming up from the server's rows", () => {
  const board = load("views/home-board.js", "HomeBoard", { ...base, UI });
  assert.equal(board.secondLabel("manager"), "Item");
  assert.equal(board.secondLabel("operations"), "Item");
  assert.equal(board.secondLabel("admin"), "Item");
  assert.equal(board.secondLabel("buyer"), "Supplier");
  assert.equal(board.secondLabel("finance"), "Supplier");
  assert.equal(board.second({ record: "PR-1", title: "PR-1", detail: "Pump shaft · Rahul" }, "manager"), "Pump shaft");
  const html = board.coming([{ date: "2026-12-07", what: "Quotes close on RFQ-1; select the supplier", record: "RFQ-1", href: "#/rfqs/RFQ-1" }]);
  assert.match(html, /Coming up/);
  assert.match(html, /Quotes close on RFQ-1; select the supplier/);
  assert.match(html, /data-hrefs="\[&quot;#\/rfqs\/RFQ-1&quot;\]"/);
  assert.match(board.coming([]), /Nothing is coming up/);
});

test("the Team page: invoices carry our number, no Store role, the viewer's own items leave, bar and days under Stuck for (days)", () => {
  const view = load("views/manager-reports.js", "ManagerReportsView", { ...base, UI, ManagerKit, FinKit: {}, ApprovalsFeed: {}, API: {} });
  assert.equal(view.roleWords("Store"), "Operations");
  assert.equal(view.roleWords("AP"), "Finance");
  assert.equal(view.stuckDoc({ kind: "invoice", ref: "PI-2627-000066", doc: "INV-2612-066" }), "PI-2627-000066");
  assert.equal(view.stuckDoc({ kind: "supplier", ref: "PO-1", doc: "PO-1" }), "PO-1");
  const row = view.stuckRow({ kind: "held_stock", ref: "HOLD-2", doc: "HOLD-2", what: "8 pcs held", with: "Store", role: "Store", age: 34, late: false,
    since: "2026-10-22", next: "Return it", link: "#/inventory", action: "remind" }, 34);
  assert.match(row.cells.with, />Operations</);
  assert.doesNotMatch(row.cells.with, /Store/);
  assert.match(row.cells.age, /mgr-bar/);
  assert.match(row.cells.age, /<span>34<\/span>/);
  assert.match(row.cells.actions, /btn-next[^>]*>Remind</);
});

test("an award decision: Award to recommended instead sits under More with a reason; the Quotes table has a Pick column", () => {
  const page = load("views/decision-page.js", "DecisionPage", { ...base, UI, ManagerKit, FinKit: {} });
  const head = { type: "award", ref: "RFQ-1", doc_no: "RFQ-1", name: "Deccan", value: "3960.00", type_label: "Award", who: "Raised by Neha", why: "The chosen supplier fails a must-have",
    can: { approve: true, return: false, reject: true }, can_award_recommended: true, facts: [], flags: [] };
  const html = page.top(head, null);
  const more = html.slice(html.indexOf("suite-overflow-body"));
  assert.ok(more.indexOf("Award to recommended instead") > 0 && more.indexOf("Award to recommended instead") < more.indexOf(">Reject<"), "before Reject, which is last");
  assert.match(more, /data-decide="recommended"/);
  assert.doesNotMatch(page.top({ ...head, can_award_recommended: false }, null), /Award to recommended instead/);
  assert.match(page.pick(true, false), /<b>Buyer's choice<\/b>/);
  assert.match(page.pick(false, true), />Recommended</);
  assert.equal(page.pick(false, false), "");
});

test("the decision page says why in the rule's words and keeps the rule's code on hover", () => {
  const page = load("views/decision-page.js", "DecisionPage", { ...base, UI, ManagerKit, FinKit: {} });
  const notes = page.notes({ facts: [], flags: [], why: "Above ₹1 L needs the Manager", rule: "PO-02 v1" });
  assert.match(notes, /<p class="dec-why" title="PO-02 v1">/);
  assert.match(notes, /Above ₹1 L needs the Manager/);
});

test("the approval routing note shows the rule's words, its code on hover, and the value before GST", () => {
  const Why = load("why.js", "Why", { ...base, UI: { ...UI, insight: ({ points, rows }) => `<aside>${points.join("|")}#${JSON.stringify(rows)}</aside>`, money: (v) => `₹${v}` }, ruleName: (v) => v });
  const html = Why.approval({ rule_code: "PO-02", rule_version: 1, rule_words: "Above ₹1 L needs the Manager", rule_label: "PO-02 v1" }, { total: "107250.00" });
  assert.match(html, /^<div title="PO-02 v1">/);
  assert.match(html, /Above ₹1 L needs the Manager/);
  assert.match(html, /Value before GST/);
  assert.doesNotMatch(html, /Order total/);
});

test("a payment run's trail ends at Paid, never Payment or Closed", () => {
  const FinKit = { trail: (steps) => steps, esc: escapeHtml };
  const Payments = load("views/payments.js", "PaymentsView", { ...base, UI, FinKit, Terms: { plain: String }, PaymentsView: null });
  Payments.returnedCount = () => 0;
  Payments.pendingApprover = () => "";
  const names = (run) => [...Payments.runStage(run)].map((step) => `${step.name}:${step.done ? "done" : "todo"}`);
  assert.deepEqual(names({ status: "approved" }), ["Proposed:done", "Approved:done", "Bank file:todo", "Paid:todo"]);
  assert.deepEqual(names({ status: "paid", payments: [{ status: "settled", remittance_sent: true, amount: "1" }] }), ["Proposed:done", "Approved:done", "Bank file made:done", "Paid:done"]);
});
