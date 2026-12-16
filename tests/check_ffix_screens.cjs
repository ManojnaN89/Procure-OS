// Final screen fixes: every role's "Needs you now" row has the one soft Next step button and amounts with paise, and an
// order with rejected goods reads the same on the order page and the request page.
// Run: node --test tests/check_ffix_screens.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = (file) => fs.readFileSync(path.join(__dirname, "../ui", file), "utf8");
const escapeHtml = (value) => String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const load = (file, name, globals = {}) => vm.runInNewContext(source(`js/${file}`) + "\n" + name, globals, { filename: file });
const rupeeDigits = load("badges.js", "rupeeDigits");
const badge = (name, extra = {}) => load("badges.js", name, { rupeeDigits, escapeHtml, ...extra });
const plural = (n, noun) => `${n} ${noun}${Number(n) === 1 ? "" : "s"}`;
const kit = (extra = {}) => load("ui-kit.js", "UI", {
  escapeHtml, rupeeDigits, formatRupees: badge("formatRupees"), tidyMoney: badge("tidyMoney"), formatQty: badge("formatQty"),
  Router: { mayReadAutopilotLog: () => true }, businessToday: () => "2026-12-09", document: { readyState: "loading", addEventListener() {} }, ...extra,
});

function dashKit() {
  const UI = kit();
  return load("dash-kit.js", "DashKit", { UI, escapeHtml, businessToday: () => "2026-12-09", DecisionTrail: { reasonLine: () => "" }, plural });
}

const row = (extra) => ({ record: "PAY-2627-000036", item: "Deccan Castings", badge: "Payment failed", tone: "danger", href: "#/payments/runs",
  today: "2026-12-09", ...extra });
const buttons = (html) => [...html.matchAll(/<(?:a|button)[^>]*class="btn btn-sm btn-next[^"]*"[^>]*>([^<]*)</g)].map((match) => match[1]);

test("Needs you now: every row's one button is the soft Next step, with a verb from the standard list", () => {
  const DashKit = dashKit();
  const actions = ["Review", "Open", "Open order", "Plan payment", "Confirm service", "Receive goods", "Follow up", "Check quote", "Approve",
    "Track purchase", "Create RFQ", "Remind", "Inspect goods", "Compare quotes", "Review decision", "Verify", "Match"];
  const html = DashKit.workList({ rows: actions.map((action, index) => row({ record: `PO-${index}`, action })) });
  assert.deepEqual(buttons(html), ["Review", "Review", "Review", "Add to run", "Confirm", "Receive", "Follow up", "Compare", "Review",
    "Review", "Create RFQ", "Remind", "Inspect", "Compare", "Review", "Verify", "Match"]);
  assert.equal((html.match(/<li class="dash-row"/g) || []).length, actions.length);
  assert.equal((html.match(/btn btn-sm btn-next/g) || []).length, actions.length, "one button per row, all of the one class");
  assert.doesNotMatch(html, /btn-secondary|btn-primary|btn-warn/);
  assert.match(DashKit.workRow(row({ action: "Plan payment" })),
    /class="btn btn-sm btn-next dash-row-action" href="#\/payments\/runs"[^>]*aria-label="Add to run PAY-2627-000036"/, "the preview still finds the button");
  assert.match(buttons(DashKit.workList({ rows: [row({})] })).join(), /^Review$/, "no verb from the page: Review");
});

function homeBoard() {
  const UI = kit();
  return load("views/home-board.js", "HomeBoard", { UI, escapeHtml, plural, Auth: { can: () => false } });
}

test("the role home boards: Finance, Buyer and Manager rows all carry the one Next step button, same size, and amounts with paise", () => {
  const board = homeBoard();
  const item = (record, action, amount) => ({ record, title: "Deccan Castings", href: `#/invoices/${record}`, detail: "held", reason: "On hold",
    tone: "amber", action, amount, icon: "file-invoice" });
  const items = [item("PAY-1", "Open", "5040.00"), item("PI-2", "Follow up", "43737.40"), item("PI-3", "Plan payment", "9346"),
    item("PYR-4", "Open", "103851.5"), item("INV-5", "Confirm", "9912.00"), item("PO-6", "Compare", null), item("MR-7", "Run MRP", null)];
  for (const [flat, data] of [["finance", { board: "finance" }], ["manager", { board: "manager" }]]) {
    const html = board.queue(items, data);
    assert.deepEqual(buttons(html), ["Review", "Follow up", "Add to run", "Review", "Confirm", "Compare", "Review"], `${flat}: verbs from the standard list`);
    assert.equal((html.match(/<tr role="row" data-row-key/g) || []).length, items.length);
    assert.equal((html.match(/btn btn-sm btn-next/g) || []).length, items.length, `${flat}: one button on each row, one class`);
    assert.doesNotMatch(html, /btn-secondary|btn-primary|>Open</);
    for (const paise of ["₹5,040.00", "₹43,737.40", "₹9,346.00", "₹1,03,851.50", "₹9,912.00"]) assert.ok(html.includes(paise), `${flat}: ${paise}`);
    assert.doesNotMatch(html, /₹5,040<|₹43,737<|₹1\.0 L|₹1 L/, `${flat}: no whole rupees or compact amounts in the list`);
  }
  assert.match(board.queue([item("PAY-1", "Open", "5040.00")], { board: "finance" }), /aria-label="Review PAY-1"/, "the spoken name says the verb shown");
});

test("Needs you now (Finance): a held invoice names its supplier, and the Document and Issue columns grow for the longest name and chip", () => {
  const board = homeBoard();
  const held = { record: "PI-2627-000066", title: "Invoices blocked", supplier: "Pune Copper Co.", detail: "Price above the order price on 1 line",
    reason: "Invoices blocked", href: "#/invoices/PI-2627-000066", action: "Review" };
  const line = { record: "Bank line · 12 Dec · ₹4,380", title: "Bank lines to confirm", detail: "", reason: "Supplier statement differences",
    href: "#/reconciliation/bank", action: "Review" };
  const html = board.queue([held, line], { board: "finance" });
  assert.match(html, />Pune Copper Co\.</, "the supplier is in the Supplier column, not the reason");
  assert.doesNotMatch(html, />Price above the order price on 1 line</);
  assert.match(html, /Bank line · 12 Dec · ₹4,380/);
  const [doc, , issue] = [...board.columns("finance", [held, line])];
  assert.ok(doc.width > 184 && issue.width >= 30 * 6, "wide enough for the name and for the 30 letters of the chip");
  assert.equal(board.columns("finance", [{ record: "PI-1", reason: "New" }])[2].width, 168, "short chips keep the usual width");
});

test("Needs you now: amounts keep their paise; counts and other text are left as written", () => {
  const DashKit = dashKit();
  const amount = (value) => DashKit.workRow(row({ amount: value, action: "Review" })).match(/<strong class="dash-row-amount"[^>]*>(.*?)<\/strong>/)[1];
  assert.match(amount("₹5,040"), /₹5,040\.00/);
  assert.match(amount("5040.5"), /₹5,040\.50/);
  assert.match(amount("₹1,23,456.75"), /₹1,23,456\.75/);
  assert.match(amount("₹43,737"), /₹43,737\.00/);
  assert.equal(amount("2 lines"), "2 lines");
  assert.equal(amount("₹7.4 L"), "₹7.4 L", "a compact amount is text, not money");
  assert.match(DashKit.workRow(row({ amount: "₹5,040", action: "Review" })), /data-money-paise/);
});

test("a record preview does not ask for a material request its reader may not open, and the batch list is asked only by the Stock screen's readers", () => {
  const kit = source("js/dash-kit.js");
  assert.match(kit, /\^MR-\/\.test\(no\) && !Auth\.can\("material\.manage", "mrp\.run", "mrp\.release", "request\.view_own"\)[^]*?You cannot open this document/);
  assert.ok(kit.indexOf("You cannot open this document") < kit.indexOf("TrackView.previewData(no)"), "refused before the request");
  assert.match(source("js/views/material-requests.js"), /\[data-mr-batches\]"\) && Auth\.can\("stock\.view", "replenishment\.run"\)/);
});

test("Finance dashboard rows carry paise from the server, not whole rupees", () => {
  const money = source("js/views/dash-money.js");
  assert.doesNotMatch(money, /amount: UI\.money\(/, "a row amount is never rounded to whole rupees");
});

test("an order with rejected goods: the header, the status and the request page say the same, from the server's figures", () => {
  const words = badge("({ partialStatus, receivedProgress, receivedTail })");
  assert.equal(words.partialStatus("6 pcs"), "Partially received · 6 pcs to come");
  assert.equal(words.receivedProgress("24", "30 pcs", "6 pcs", "6 pcs"), "Received 24 of 30 pcs · 6 pcs rejected · 6 pcs still to come");
  assert.equal(words.receivedProgress("24", "30 pcs", "", "6 pcs"), "Received 24 of 30 pcs · 6 pcs still to come");
  assert.equal(words.receivedProgress("24", "30 pcs", "6 pcs", ""), "Received 24 of 30 pcs · 6 pcs rejected");
  assert.equal(words.receivedTail("", ""), "");

  const UI = kit();
  const globals = { UI, escapeHtml, formatQty: badge("formatQty"), plural, Terms: { plain: String }, ...words,
    RequisitionsView: { quantity: (value, uom) => `${Number(value)} ${uom === "NOS" ? "pcs" : uom}`,
      linkedNumber: String, standCell: String, amount: String, esc: escapeHtml } };
  const tabs = load("views/requisition-tabs.js", "RequisitionTabs", globals);
  const order = { po_no: "PO-1", qty: "30.0000", received: "24", rejected: "6", to_come: "6", uom: "NOS", status: "part_received" };
  const cell = tabs.received([order]);
  assert.match(cell, /24 of 30 pcs/);
  assert.match(cell, /6 pcs rejected · 6 pcs still to come/);
  assert.doesNotMatch(cell, /short|0 to come/);
  assert.doesNotMatch(tabs.received([{ ...order, received: "30", rejected: "0", to_come: "0" }]), /rejected|to come/, "nothing nil is spelled out");
  assert.doesNotMatch(tabs.received([{ ...order, received: "0", rejected: "0", to_come: "30" }]), /still to come/, "an order with nothing received yet says only so");

  const view = load("views/purchase-orders.js", "PurchaseOrdersView", { ...globals, Auth: { can: () => true }, SUPPLIER_CONFIRMATION: {}, supplierConfirmation: () => null });
  const po = { lines: [{ status: "part_received", qty: "30", received_qty: "24", uom: "NOS" }],
    delivery_glance: { receipts: { received: "24", ordered: "30", rejected: "6", uom: "NOS", count: 1 },
      outstanding: { qty: "6", short: "6", to_come: "0" } } };
  assert.equal(view.receivedWords(po), "Received 24 of 30 pcs · 6 pcs rejected · 6 pcs still to come");
  const [status] = view.statusWords({ status: "part_received", acknowledged_at: "2026-11-20",
    delivery: { part_received: true, received_lines: 0, active_lines: 1, short: "6", uom: "NOS" } });
  assert.equal(status, "Partially received · 6 pcs to come");
  assert.doesNotMatch(source("js/views/purchase-orders.js"), /\bto_come\b/, "the page never shows the server's overdue split as a second 'to come'");
});

test("the buyer's Requisitions list keeps the item column at 200 px at 1440 with the menu open", () => {
  const requester = Number(/REQUESTER_WIDTH: (\d+),/.exec(source("js/views/requisitions.js"))[1]);
  const W = kit().COLUMN_WIDTHS;
  assert.ok(W.doc + W.qty + W.date + requester + W.status + W.money + W.next + 200 <= 1102, "the card at 1440 with the menu open is 1,102 px");
  assert.ok(requester >= W.person, "still wide enough for a full name");
});
