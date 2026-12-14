// The buyer's purchase order screens (ui/STANDARDS.md): the register as a work list with one Next step per row, and the
// order's record page with the standard header, one primary button, More, and Tracker and History last.
// Run: node --test tests/check_po_screens.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = (file) => fs.readFileSync(path.join(__dirname, "../ui", file), "utf8");
const escapeHtml = (value) => String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const load = (file, name, globals = {}) => vm.runInNewContext(source(`js/${file}`) + "\n" + name, globals, { filename: file });
const rupeeDigits = load("badges.js", "rupeeDigits");
const badge = (name) => load("badges.js", name, { rupeeDigits, escapeHtml });
const words = load("badges.js", "({ supplierConfirmation, partialStatus, receivedProgress, SUPPLIER_CONFIRMATION, FOLLOW_UP })", { escapeHtml });
const plural = (n, noun) => `${n} ${noun}${Number(n) === 1 ? "" : "s"}`;

/** The real kit and the real order view; `can` lists the permissions this person has. */
function world(can = ["po.send", "po.create"]) {
  const globals = {
    escapeHtml, escapeText: badge("escapeText"), rupeeDigits, formatRupees: badge("formatRupees"), tidyMoney: badge("tidyMoney"), formatQty: badge("formatQty"), plural,
    Router: { mayReadAutopilotLog: () => true, context: {}, turn: 1 }, businessToday: () => "2026-12-09",
    document: { readyState: "loading", addEventListener() {}, getElementById: () => null },
    Auth: { can: (...rights) => rights.some((right) => can.includes(right)), me: {} },
    Terms: { plain: String, payment: String, delivery: String }, ...words,
    DecisionsView: { orderDecisionDialog: () => '<dialog id="poDecisionDialog"></dialog>' },
    ruleName: String, QuoteSources: { panel: "" }, PriceVariance: {},
  };
  globals.UI = load("ui-kit.js", "UI", globals);
  globals.TrackerTab = load("views/tracker-tab.js", "TrackerTab", globals);
  globals.view = load("views/purchase-orders.js", "PurchaseOrdersView", globals);
  return globals;
}

const sentOrder = {
  id: "PO-CKN-2627-00065", supplier: "Western Packaging Pvt Ltd", status: "sent", amount: "46200.00", sent_at: "2026-12-04T09:30:00Z",
  first_item: { name: "Export carton", qty: "1000", uom: "NOS" }, line_count: 1, answer: { days_waiting: 5, change: null },
  delivery: { due: "2026-12-09", days_late: 0, overdue: false, delayed: false }, supplier_answer_pending: true,
};

test("the register is a work list: item, qty, who, date, status, value, Next step last, widths by type", () => {
  const { view, UI } = world();
  const columns = Array.from(view.columns(), (c) => `${c.key}:${c.type || ""}`);
  assert.deepEqual(columns, ["order:doc", "item:", "qty:qty", "supplier:supplier", "due:date", "status:status", "amount:money", "actions:next"]);
  const html = UI.dataTable({ label: "Purchase orders", open: true, worklist: true, columns: view.columns(),
    rows: [view.listRow({ ...sentOrder, deliveryDue: "2026-12-09" }, false, "open")] });
  assert.match(html, /is-worklist/);
  assert.match(html, /data-column="actions"[^>]*>\s*Action\s*<\/th>/);
  assert.doesNotMatch(html, /--suite-table-min/, "no minimum width, so no sideways scroll");
  assert.match(html, /list-money" data-money-paise>₹46,200\.00</, "money keeps its paise");
});

test("every row has exactly one soft Next step button, never a primary or a warning one", () => {
  const { view } = world(["po.send", "po.create", "grn.create"]);
  const rows = [
    sentOrder, { ...sentOrder, status: "acknowledged", supplier_answer_pending: false },
    { ...sentOrder, status: "approved" }, { ...sentOrder, status: "pending", can_approve: true }, { ...sentOrder, status: "closed" },
    { ...sentOrder, supplier_change_pending: true }, { ...sentOrder, status: "draft" }, { ...sentOrder, held: true },
    { ...sentOrder, status: "acknowledged", deliveryLate: true },
  ];
  for (const row of rows) {
    const cell = view.listRow(row, false, "open").cells.actions;
    assert.equal((cell.match(/class="btn /g) || []).length, 1, `${row.status}: one button`);
    assert.match(cell, /class="btn btn-sm btn-next po-step"/, "the soft button, the same size on every row (w4)");
    assert.doesNotMatch(cell, /btn-primary|btn-warn|disabled/);
  }
});

test("Next step verbs come from the server's state: Follow up, Review, View", () => {
  const { view } = world();
  const verb = (row) => view.rowStep({ id: "PO-1", ...row }).verb;
  assert.equal(verb({ status: "sent" }), "Follow up", "the supplier has not confirmed");
  assert.equal(verb({ status: "acknowledged", deliveryLate: true }), "Follow up", "the delivery is late");
  assert.equal(verb({ status: "part_received", deliveryDelayed: true }), "Follow up");
  assert.equal(verb({ status: "sent", supplier_change_pending: true }), "Review", "a supplier's change waits for the buyer");
  assert.equal(verb({ status: "sent", supplierStage: { change_status: "proposed" } }), "Review");
  assert.equal(verb({ status: "draft" }), "Review");
  assert.equal(verb({ status: "acknowledged" }), "View");
  assert.equal(verb({ status: "received" }), "View");
  assert.equal(verb({ status: "closed" }), "View");
  assert.equal(verb({ status: "pending", can_approve: false }), "View", "not this person's turn to approve");
  assert.equal(verb({ status: "pending", can_approve: true }), "Review");
  // a person who cannot send orders only ever reads them
  const reader = world(["po.view"]).view;
  assert.equal(reader.rowStep({ id: "PO-1", status: "sent", supplier_change_pending: true }).verb, "View");
  // Follow up is the in-place reminder (order or delivery); Review and View open the order
  assert.equal(view.rowStep({ id: "PO-1", status: "sent" }).data.poAction, "remind");
  assert.equal(view.rowStep({ id: "PO-1", status: "acknowledged", deliveryLate: true }).data.poAction, "followup");
  assert.equal(view.rowStep({ id: "PO-1", status: "closed" }).href, "#/purchase-orders/PO-1");
});

test("a chip only where someone must act; late dates are red with the days on hover; paise stay", () => {
  const { view } = world();
  const plain = view.statusCell({ ...sentOrder, status: "acknowledged" }, "open");
  assert.match(plain, /status-plain/, "Confirmed reads as plain words");
  assert.doesNotMatch(plain, /class="pill/);
  assert.match(view.statusCell(sentOrder, "open"), /class="pill/, "an unconfirmed order is a chip");
  assert.match(view.statusCell({ ...sentOrder, answer: { change: true } }, "open"), /Change asked/);
  assert.match(view.statusCell({ ...sentOrder, status: "closed" }, "open"), /status-plain/);
  assert.equal(view.dueCell({ status: "closed", deliveryDue: "2026-12-01" }), "—", "a finished order has no due date");
  assert.equal(view.dueCell({ status: "sent", deliveryDue: "2026-12-09" }), "2026-12-09", "the date column draws a plain date itself");
  const late = view.dueCell({ status: "sent", deliveryDue: "2026-12-02", delivery: { days_late: 7 } });
  assert.match(late, /class="u-danger" title="7 working days late">2 Dec</, "the server counts working days late (w4)");
});

test("an order issued by Autopilot carries the star in the item, never a robot icon", () => {
  const { view } = world();
  const cell = view.listRow({ ...sentOrder, automatic_issue: "autopilot", autopilot_release: { state: "sent" } }, false, "open").cells.item;
  assert.match(cell, /class="ap-star"/);
  assert.match(cell, /title="Issued by Autopilot\./);
  assert.doesNotMatch(cell, /robot/);
  assert.doesNotMatch(view.listRow(sentOrder, false, "open").cells.item, /ap-star/);
});

const order = {
  id: "PO-CKN-2627-00065", version: 1, supplier: "Western Packaging Pvt Ltd", supplier_code: "SUP-004", status: "sent", total: "46200.00",
  sent_at: "2026-12-04T09:30:00Z", request_no: "PR-CKN-2627-00062", rfq_no: "RFQ-2627-00053", ship_to_name: "Plant, Chakan (Pune)",
  payment_terms: "NET30", delivery_due: "2026-12-09", can_send: false, can_remind_delivery: false,
  lines: [{ line_no: 1, name: "Export carton", qty: "1000", uom: "NOS", received_qty: "0", unit_price: "44.00", status: "open", due: "2026-12-09" }],
  delivery_progress: { lines: 1, covered: 0 }, approved_version: 1, record: {},
};

test("the record's header is the standard one: five facts at most, the trail card with the one primary at its end, the rest under More", () => {
  const { view } = world();
  const controls = { can_revise: true, can_cancel: true };
  const html = view.document({ ...order, supplierStage: { change_status: "proposed" } }, controls);
  assert.match(html, /class="rec-head po-head"/, "the wrapper keeps the .rec-head hook");
  assert.match(html, /class="rec-std-head"/);
  assert.match(html, /rec-std-title[^>]*>.*PO-CKN-2627-00065.*Western Packaging Pvt Ltd.*₹46,200\.00/s);
  const head = html.slice(html.indexOf("<header"), html.indexOf("</header>"));
  assert.ok((head.match(/<dt>/g) || []).length <= 5, "at most five facts");
  assert.doesNotMatch(html, /rec-train-compact|rec-std-trail/, "the old one-line trail is gone");
  assert.doesNotMatch(head, /rec-train|btn-primary|btn-next/, "the header holds neither the trail nor the button");
  // the trail card follows the header, 16 below; the supplier's change waits for the buyer: Review ends its status line
  const card = html.slice(html.indexOf('<section class="card fin-trail-card">'), html.indexOf("</section>", html.indexOf("fin-trail-card")));
  assert.ok(html.indexOf("</header>") < html.indexOf("fin-trail-card"), "the card is under the header");
  assert.match(card, /aria-label="Purchase order trail"/);
  assert.deepEqual([...card.matchAll(/rec-step-name"[^>]*>([^<]+)</g)].map((m) => m[1]),
    ["Request", "RFQ", "PO approval", "Sent", "Confirmation", "Delivery", "Invoice", "Payment"]);
  const status = card.slice(card.indexOf("fin-status-line"));
  const primary = status.match(/<button[^>]*btn-primary[^>]*>[^<]*<\/button>/g) || [];
  assert.equal(primary.length, 1, "one primary, in the status line");
  assert.match(primary[0], /id="poReviewChange"[^>]*>Review</);
  assert.match(status, /<b>Waiting for the supplier to confirm<\/b>/);
  assert.match(status, /The supplier's change needs a decision/);
  assert.match(head, /<details class="suite-overflow" id="poMoreActions"><summary class="btn btn-sm">More/);
  for (const id of ["poReviseOpen", "poCancelOpen", "poDownloadPdf"]) {
    assert.ok(head.indexOf(`id="${id}"`) > head.indexOf("suite-overflow-body"), `${id} is under More`);
  }
});

test("Approve is the one primary of an approver; Return and Reject are under More", () => {
  const { view } = world(["po.approve"]);
  const parts = view.decisionParts({ ...order, status: "pending", approval: { can_act: true } }, {});
  assert.match(parts.primary, /class="btn btn-primary" id="poApprove">Approve</);
  assert.equal((parts.primary.match(/<button/g) || []).length, 1);
  const more = parts.more.join("");
  assert.match(more, /id="poSendBack"><i class="ti ti-arrow-back-up" aria-hidden="true"><\/i>Return</);
  assert.match(more, /class="btn btn-sm is-danger" id="poReject"><i[^>]*><\/i>Reject</, "Reject is the red row");
  assert.match(more, /id="poApprovalOpen"><i[^>]*><\/i>Approval and budget</);
  assert.doesNotMatch(more, /id="poApprove"/);
});

test("the buyer's primary: Send for an approved order, Follow up when late, Confirm by phone; nothing when nothing is due", () => {
  const { view } = world();
  const primary = (po, controls = {}) => view.decisionParts({ ...order, ...po }, controls).primary;
  assert.match(primary({ status: "approved", can_send: true }), /id="poSend"[^>]*>Send</);
  assert.match(primary({ status: "approved", can_send: true, send_error: "no email" }), />Retry</);
  assert.match(primary({ can_remind_delivery: true, supplier_contact: { email: "a@b.example" } }), /id="poRemind"[^>]*>Follow up</);
  assert.equal(primary({ status: "closed", delivery_progress: { lines: 1, covered: 1 } }), "");
  // Confirm is a next step too, but behind Follow up: it moves under More
  const both = view.decisionParts({ ...order, can_acknowledge: true, can_remind_delivery: true, supplier_contact: { email: "a@b.example" },
    lines: order.lines.map((l) => ({ ...l, status: "open" })) }, {});
  assert.match(both.primary, /poRemind/);
});

test("the record's tabs end in Tracker and History; no Activity tab, no robot icon, Messages before Documents", () => {
  const { view } = world();
  const html = view.document(order, {});
  const tabs = [...html.matchAll(/data-tab="([a-z]+)"/g)].map((m) => m[1]);
  assert.deepEqual(tabs.slice(-2), ["tracker", "versions"]);
  const labels = [...html.matchAll(/role="tab"[^>]*>\s*([A-Za-z]+)/g)].map((m) => m[1]);
  assert.deepEqual(labels, ["Items", "Delivery", "Messages", "Documents", "Tracker", "History"]);
  assert.match(html, /data-tracker="PO-CKN-2627-00065"/);
  assert.match(html, /data-po-history/);
  assert.doesNotMatch(html, /Activity|ti-robot|>🤖/);
});

test("the supplier's change is the buyer's decision with the server's figures, above the tabs, never computed here", () => {
  const { view } = world();
  const change = { id: 7, kind: "price", line_no: 1, old_value: "44", new_value: "46", base_value: "44", rise_pct: "4.55",
    what: "line 1: price ₹ 44.00 to ₹ 46.00", reason: "Pig iron went up this month", source: "email", status: "proposed",
    at: "2026-12-09T15:58:00Z", can_decide: true };
  const block = view.changeBlock(change);
  assert.match(block, /Line 1: price ₹ 44\.00 to ₹ 46\.00/, "the server's own words");
  assert.match(block, /4\.55% above the first approved price ₹44\.00/, "its rise, as sent");
  assert.match(block, /Pig iron went up this month/);
  assert.match(block, /chg-yes">Accept new price</);
  assert.match(block, /chg-no">Reject</);
  assert.doesNotMatch(block, /within tolerance|automatically accepted/i, "a price change always waits, whatever its size");
  // a price is shown with its paise even when the server stored a whole number
  assert.equal(view.changeValue("price", "44"), "₹44.00");
  assert.equal(view.changeValue("price", "44.5000"), "₹44.50");
  // the card has its own place above the tabs and none inside the Delivery tab
  const html = view.document(order, {});
  assert.ok(html.indexOf('id="poAnswerBox"') < html.indexOf('id="poTabs"'));
  assert.equal((html.match(/id="poAnswerBox"/g) || []).length, 1);
  // a decided change is no longer a decision: the card is empty
  const decided = view.changeBlock({ ...change, status: "accepted", can_decide: false, version_made: 2 });
  assert.doesNotMatch(decided, /chg-yes/);
});

test("an order the system issued says so in the header, with the Autopilot star; one a person issued does not", () => {
  const { view } = world();
  const head = (record) => {
    const html = view.document({ ...order, record }, {});
    return html.slice(html.indexOf("<header"), html.indexOf("</header>"));
  };
  assert.match(head({ sender: "Autopilot" }), /<dt>Issued by<\/dt><dd><a class="po-auto"[^>]*><span class="ap-star"[^>]*>✦<\/span>Autopilot/);
  assert.doesNotMatch(head({ sender: "Neha Kulkarni" }), /Issued by/);
  assert.ok((head({ sender: "Autopilot" }).match(/<dt>/g) || []).length <= 5);
});
