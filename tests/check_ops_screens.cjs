// Operations: expected deliveries, goods receipts, inspection lists, the receipt page and the requester's list
// (ui/js/views/receiving.js, requisitions.js, ops-kit.js). Run: node --test tests/check_ops_screens.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
const { world, load, listProblems } = require("./ops_support.cjs");

const receiving = (can = [], extra = {}) => {
  const globals = world({ can, extra: { Router: { context: {}, mayReadAutopilotLog: () => true }, Nav: {}, Labels: { term: () => "Location" }, statusBadge: String, ...extra } });
  const view = load("views/receiving.js", "ReceivingView", globals);
  view.places = new Map();
  return { view, UI: globals.UI, OpsKit: globals.OpsKit };
};

const order = (id, due, extra = {}) => ({ id, supplier: "Deccan Castings Pvt Ltd", buyer: "Neha", ship_to: "PLT",
  lines: [{ line_no: 1, name: "Pump casing", item_code: "RM-1", still_due: "12", uom: "pcs", due, due_source: "promised" }], dispatches: [], ...extra });

test("expected deliveries: one Receive button per row for the store, a chip only on a late one", () => {
  const { view } = receiving(["grn.create"]);
  const rows = view.inboundRows([order("PO-1", "2026-12-06"), order("PO-2", "2026-12-09"), order("PO-3", "2026-12-20")], "2026-12-09");
  const html = view.inboundTable(rows, "2026-12-09");
  assert.deepEqual(listProblems(html, { rows: 3 }), []);
  assert.equal((html.match(/>Receive</g) || []).length, 3);
  assert.match(html, /3 days late/);
  assert.equal((html.match(/class="pill/g) || []).length, 1, "only the late delivery is a chip");
  assert.match(html, /data-column="promised"[^>]*>6 Dec</, "a short date");
  assert.doesNotMatch(html, /Action<|Dispatch note|Items still to come/);
});

test("expected deliveries: a buyer who cannot receive gets Remind on a late order and View otherwise", () => {
  const { view } = receiving(["po.send", "price.view", "po.create"]);
  const rows = view.inboundRows([order("PO-1", "2026-12-06"), order("PO-2", "2026-12-20")], "2026-12-09");
  const html = view.inboundTable(rows, "2026-12-09");
  assert.deepEqual(listProblems(html, { rows: 2 }), []);
  assert.match(html, />Remind</);
  assert.match(html, />View</);
  assert.doesNotMatch(html, />Receive</);
});

test("expected deliveries: a shipment on the way says so, with its transport details on hover", () => {
  const { view } = receiving(["grn.create"]);
  const shipped = order("PO-9", "2026-12-12", { dispatches: [{ in_transit_lines: [1], lr_no: "LR77", vehicle: "MH12", shipped_on: "2026-12-08", expected_on: "2026-12-11" }] });
  const html = view.inboundTable(view.inboundRows([shipped], "2026-12-09"), "2026-12-09");
  assert.match(html, /On the way/);
  assert.match(html, /Transport receipt LR77/);
});

test("goods receipts: Inspect only while it waits for this person, View otherwise; a stored time shows the company's day", () => {
  const { view } = receiving(["grn.inspect"]);
  view.recordHref = (id, mode) => `#/${mode}/${id}`;
  let html = "";
  view.paintReceiptList({ classList: { add() {} }, set innerHTML(value) { html = value; } }, [
    { id: "GRN-1", po_no: "PO-1", supplier: "Deccan", items: [{ name: "Pump", qty: "5", uom: "pcs" }], received_at: "2026-12-07T19:00:00+00:00", inspection: "pending", status: "posted" },
    { id: "GRN-2", po_no: "PO-2", supplier: "Deccan", items: [{ name: "Seal", qty: "5", uom: "pcs" }, { name: "Ring", qty: "2", uom: "pcs" }], received_at: "2026-12-01T05:00:00+00:00", inspection: "passed", status: "posted" },
  ]);
  assert.deepEqual(listProblems(html, { rows: 2 }), []);
  assert.match(html, /pending\/GRN-1"[^>]*>Inspect</);
  assert.match(html, /receipts\/GRN-2"[^>]*>View</);
  assert.match(html, /data-column="received"[^>]*>8 Dec</, "19:00 UTC on the 7th is the 8th in India");
  assert.match(html, /2 items/);
});

test("History tab of a record without a timeline endpoint: oldest first from the feed; a record the feed does not mention gets its own dates; the star marks Autopilot", async () => {
  const feed = { events: [
    { id: "PR-1", at: "2026-12-03T10:00:00+00:00", who: "Autopilot", action: "Approved the request" },
    { id: "PR-1", at: "2026-12-01T10:00:00+00:00", who: "Neha", action: "Created the request" },
  ] };
  const host = { isConnected: true, innerHTML: "" };
  const root = { querySelector: (selector) => selector === "[data-ops-history]" ? host : null };
  const { OpsKit } = receiving([], { API: { getJSON: async () => feed }, WorkViews: { active: () => "" } });
  await OpsKit.mountHistory(root, "stock_hold", "7", [{ title: "Goods received", detail: "Rahul", date: "2026-12-05T10:00:00+00:00" }]);
  const rows = [...host.innerHTML.matchAll(/<td class="tl-when">[^<]*<\/td>\s*<td class="tl-who">(.*?)<\/td>\s*<td>(.*?)<\/td>/g)];
  assert.equal(rows.length, 3);
  assert.match(rows[0][2], /Created the request/);
  assert.match(rows[1][2], /Approved the request/);
  assert.match(rows[1][1], /ap-star/);
  assert.match(rows[2][2], /Goods received/);
  assert.doesNotMatch(host.innerHTML, />Activity</);
});

test("History tab of a goods receipt, material request, stock check and service entry read the record's own timeline endpoint", async () => {
  const wanted = { goods_receipt: "/api/receipts/GRN-1/timeline", material_request: "/api/material-requests/MR-1/timeline",
    stock_check: "/api/store-checks/GRN-1/timeline", service_entry: "/api/services/entries/GRN-1/timeline" };
  for (const [type, path] of Object.entries(wanted)) {
    const no = type === "material_request" ? "MR-1" : "GRN-1";
    const paths = [];
    const host = { isConnected: true, innerHTML: "" };
    const root = { querySelector: (selector) => selector === "[data-ops-history]" ? host : null };
    const events = [{ at: "2026-12-01T10:00:00+00:00", who: "Asha", automated: false, what: "Received the goods" }];
    const { OpsKit } = receiving([], { API: { getJSON: async (url) => { paths.push(url); return { events }; } }, WorkViews: { active: () => "" } });
    await OpsKit.mountHistory(root, type, no, [{ title: "Own date", date: "2026-12-05" }]);
    assert.deepEqual(paths, [path], type);
    assert.match(host.innerHTML, /Received the goods/);
    assert.doesNotMatch(host.innerHTML, /Own date/, "the endpoint, not the dates the row carries");
  }
});

test("the receipt page: header with at most five facts and one primary, tabs end in History, no Activity card", () => {
  const { view } = receiving(["grn.inspect", "grn.create"]);
  const html = view.document({ id: "GRN-1", po_no: "PO-1", supplier: "Deccan", status: "posted", inspection: "pending", can_inspect: true, can_reverse: true,
    received_by: "u1", received_by_name: "Rahul", received_at: "2026-12-07T05:00:00+00:00", location: "PLT", lines: [], returns: [] }, false);
  assert.match(html, /class="rec-std-head"/);
  assert.ok((html.slice(0, html.indexOf("</header>")).match(/<dt>/g) || []).length <= 5);
  assert.equal((html.match(/btn-next/g) || []).length, 1, "one primary");
  assert.match(html, /id="reverseBtn"/, "reversal stays, under More");
  assert.ok(html.indexOf('data-tab="history"') > html.indexOf('data-tab="delivery"'), "History is the last tab");
  assert.doesNotMatch(html, /Activity|data-record-activity|data-autopilot-activity/);
});

test("the requester's list: Number, Item, Qty, Needed by, Status, Value, Next step; Review only where the requester must act", () => {
  const globals = world({ can: ["request.view_own", "request.create"], extra: { Router: { context: {} }, statusBadge: String, Notifications: { subscribe() {} } } });
  const view = load("views/requisitions.js", "RequisitionsView", globals);
  view.ownOnly = true;
  view.rows = [{ id: "PR-1", amount: "1500" }];
  const columns = view.requesterColumns();
  assert.deepEqual(Array.from(columns, (column) => column.label), ["Number", "Item", "Qty", "Needed by", "Status", "Value", "Next step"]);
  const draft = view.requesterCells({ id: "PR-1", status: "draft", title: "Bearings", item_names: ["Ball bearing"], need_by: "2026-12-20", amount: "1500.5", items: 1, first_quantity: "40", first_uom: "pcs" });
  assert.match(draft.actions, />Review</);
  assert.match(draft.state, /pill/, "a draft is the requester's to submit: a chip");
  assert.match(draft.amount, /1,500\.50/, "paise kept");
  const waiting = view.requesterCells({ id: "PR-2", status: "pending", item_names: ["A", "B"], need_by: "2026-12-20", amount: "10" });
  assert.match(waiting.actions, />View</);
  assert.doesNotMatch(waiting.state, /pill/, "a normal state is plain text");
  assert.doesNotMatch(draft.item + waiting.item, /Request PR-/, "no second line repeating the number");
});

// ---- the record-page pattern shared with the buyer screens (header pill, one-line trail, More menu, plain words) ----

test("the one-line trail: a step before a done step is done, done steps take their done words, a waiting step stays current", () => {
  const { OpsKit } = receiving();
  const trail = OpsKit.trail([
    { name: "Approval", doneName: "Approved" }, { name: "PO", doneName: "PO sent", done: true }, { name: "Delivery" },
  ]);
  assert.match(trail, /rec-train-compact/);
  assert.deepEqual([...trail.matchAll(/rec-step-name">([^<]+)</g)].map((m) => m[1]), ["Approved", "PO sent", "Delivery"]);
  assert.match(trail, /class="is-now"[^>]*aria-current="step"[^]*Delivery/);
  const waiting = OpsKit.trail([{ name: "Requested", done: true }, { name: "Stock check", now: true }, { name: "Purchase request", done: true }]);
  assert.match(waiting, /class="is-now"[^>]*>\s*<span[^>]*><\/span>\s*<span class="rec-step-name">Stock check/, "a new check to confirm is the current step");
  assert.doesNotMatch(OpsKit.trail([{ name: "Issue" }], { stopped: true }), /aria-current/, "a cancelled record has no current step");
});

test("More rows: an icon and the words, the destructive one marked red; refusals shown only as sentences", () => {
  const { OpsKit } = receiving();
  assert.match(OpsKit.moreItem("Cancel request", { icon: "x", danger: true, data: { mr: "cancel" } }),
    /^<button type="button" class="btn btn-sm is-danger" data-mr="cancel"><i class="ti ti-x" aria-hidden="true"><\/i>Cancel request<\/button>$/);
  assert.match(OpsKit.moreItem("Ask buyer", { href: "mailto:a@b.example", icon: "mail" }), /^<a class="btn btn-sm" href="mailto:a@b.example">/);
  assert.equal(OpsKit.errorText({ detail: "The order is closed." }), "The order is closed.");
  assert.equal(OpsKit.errorText({ detail: [{ msg: "field required" }] }, "Not saved."), "Not saved.");
  assert.equal(OpsKit.errorText({ detail: "order_closed" }, "Not saved."), "Not saved.");
  assert.match(OpsKit.headerStatus("To inspect", "waiting"), /class="pill/, "a header status is always the pill");
});

test("receipt statuses: the same words on the lists and the receipt page, the header a pill with the trail of the inspection", () => {
  const { view } = receiving(["grn.inspect"]);
  assert.match(view.receiptState({ inspection: "pending", status: "posted" }), /class="pill[^>]*>To inspect</);
  assert.match(view.receiptState({ inspection: "passed", status: "posted" }), /status-plain"[^>]*>Accepted</);
  assert.match(view.receiptState({ inspection: "not_required", status: "posted" }), /status-plain"[^>]*>Received</);
  assert.match(view.receiptStatus({ inspection: "passed", status: "posted" }), /class="pill[^>]*>Accepted</);
  const trail = view.receiptTrail({ inspection: "failed", status: "posted", po_no: "PO-1", received_at: "2026-12-07T04:30:00Z" });
  assert.deepEqual([...trail.matchAll(/rec-step-name"[^>]*>([^<]+)</g)].map((m) => m[1]), ["PO", "Goods received", "Quality check", "In stock"]);
  assert.match(trail, /is-done is-bad[^]*Quality check/);
});

test("an expected delivery partly received says so, with what came on hover", () => {
  const { view } = receiving(["grn.create"]);
  const rows = view.inboundRows([order("PO-4", "2026-12-20", { lines: [{ line_no: 1, name: "Seal", item_code: "S", still_due: "4", ordered: "10", received: "6", uom: "pcs", due: "2026-12-20" }] })], "2026-12-09");
  const word = view.inboundWord(rows[0], "2026-12-09");
  assert.equal(word.text, "Partly received");
  assert.match(word.reason, /Seal: 6 pcs of 10 pcs/);
});

test("material requests: one status from the lines, Partly issued and Purchase requested from the server's figures", () => {
  const globals = world();
  const view = load("views/material-requests.js", "MaterialRequestsView", globals);
  view.canManage = true;
  const mr = (lines, extra = {}) => ({ no: "MR-1", status: "open", store_check_status: "confirmed", lines, ...extra });
  assert.equal(view.stateOf(mr([{ reserved_qty: "0", issued_qty: "2", short: "0" }])).text, "Partly issued");
  assert.equal(view.stateOf(mr([{ reserved_qty: "0", issued_qty: "0", short: "3", requests: ["PR-9"] }])).text, "Purchase requested");
  assert.equal(view.stateOf(mr([{ reserved_qty: "5", issued_qty: "0", short: "2" }])).text, "Partly set aside");
  assert.equal(view.stateOf(mr([{ reserved_qty: "5", issued_qty: "0", short: "0" }])).text, "Ready to issue");
  assert.equal(view.stateOf(mr([], { store_check_status: "proposed" })).text, "Stock check to confirm");
});

test("shortages: the standard work list, one Next step per row, a chip only where nothing is raised or supply is late", () => {
  const globals = world({ can: ["stock.view"] });
  const view = load("views/shortages.js", "ShortagesView", globals);
  const row = (extra) => ({ mr_no: "MR-1", item_code: "RM-1", item_name: "Bolt", short_qty: "4", uom: "pcs", need_by: "2026-12-20", owner: "Asha", ...extra });
  const html = view.table([row({ category: "none", stage: "no_request", can_create: true }), row({ category: "buying", stage: "submitted", can_remind: true, request_no: "PR-1" }),
    row({ category: "stock", stage: "set_aside", check_no: "SC-1" })], "None");
  assert.deepEqual(listProblems(html, { rows: 3 }), []);
  assert.deepEqual([...html.matchAll(/data-column="(\w+)" aria-label="([^"]*)"/g)].map((m) => m[2]), ["Order", "Part", "Short", "Owner", "Needed by", "Status", "Next step"]);
  assert.equal((html.match(/class="pill/g) || []).length, 1, "To buy is the one chip");
  assert.match(html, />To buy</);
  assert.match(html, />Waiting for approval</);
  assert.match(html, />Stock set aside</);
});
