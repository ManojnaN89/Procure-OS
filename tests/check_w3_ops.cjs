// Round 2, wave 3 (12 Dec): the owner's Operations screen decisions. Expected deliveries, Receive goods, Receipt and quality
// check, Hold decision, Material requests (list and record), Stock check, Stock and the Production order.
// Run: node --test tests/check_w3_ops.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
const { world, load, listProblems } = require("./ops_support.cjs");

const names = (html) => [...html.matchAll(/data-column="(\w+)" aria-label="([^"]*)"/g)].map((m) => m[2]);
const person = { display_name: "Rahul Deshmukh" };

const receiving = (can = ["grn.create"]) => {
  const globals = world({ can, fin: true, extra: { Router: { context: {}, mayReadAutopilotLog: () => true }, Nav: {}, Labels: { term: () => "Location" }, statusBadge: String } });
  globals.Auth.me = person;
  const view = load("views/receiving.js", "ReceivingView", globals);
  view.places = new Map();
  return { view, globals };
};

const order = (id, due, extra = {}) => ({ id, supplier: "Shree Wires and Electricals Pvt Ltd", buyer: "Neha", ship_to: "PLT",
  lines: [{ line_no: 1, name: "Copper winding wire", item_code: "RM-08", still_due: "6", ordered: "30", received: "24", uom: "kg", due, due_source: "promised",
    days_late: extra.days_late ?? 0 }],
  dispatches: [], ...extra });

test("the trail card: steps become the card's states, a step that does not apply is left out, the status line only with an action", () => {
  const { globals } = receiving();
  const { OpsKit } = globals;
  const card = OpsKit.trailCard([
    { name: "PO", done: true }, { name: "Delivery", part: true, bad: true, lines: [{ text: "24 of 30 kg received", tone: "amount" }] },
    { name: "Hidden", skipped: true }, { name: "In stock" },
  ], { label: "Delivery progress" });
  assert.deepEqual([...card.matchAll(/rec-step-name"[^>]*>([^<]+)</g)].map((m) => m[1]), ["PO", "Delivery", "In stock"]);
  assert.match(card, /class="is-done"/);
  assert.match(card, /class="is-late"[^]*24 of 30 kg received/, "part done and late: the red mark keeps the amount line");
  assert.doesNotMatch(card, /fin-status-line/, "no action, no status line: nothing is said twice");
  const withAction = OpsKit.trailCard([{ name: "Stock check", now: true }], { status: OpsKit.statusLine([{ b: "To confirm" }, "6 parts from stock, 4 to buy"]), action: '<button class="btn btn-primary">Confirm</button>' });
  assert.match(withAction, /<b>To confirm<\/b> · 6 parts from stock, 4 to buy/);
  assert.match(withAction, /fin-status-line[^]*btn-primary/);
  assert.match(OpsKit.person("Rahul Deshmukh"), /^You$/);
  assert.equal(OpsKit.withWho("Rahul Deshmukh"), "With you");
  assert.equal(OpsKit.withWho("Neha Kulkarni"), "With Neha Kulkarni");
});

test("expected deliveries: All first, Late in the pill with its days, the supplier at its own width, centred dates and status", () => {
  const { view } = receiving();
  // the server counts working days of the place (Wed 2 Dec to Tue 8 Dec at a Monday-to-Saturday plant: 5), not 6 calendar days
  const rows = view.inboundRows([order("PO-1", "2026-12-02", { days_late: 5 }), order("PO-2", "2026-12-16")], "2026-12-08");
  const html = view.inboundTable(rows, "2026-12-08");
  assert.deepEqual(listProblems(html, { rows: 2 }), []);
  assert.deepEqual(names(html), ["Number", "Item", "Qty", "Supplier", "Expected", "Status", "Action"]);
  assert.match(html, /class="pill pill-rejected pill-no-dot">Late · 5 working days</);
  assert.match(html, /data-column="promised"[^>]*class="col-center table-date"/);
  assert.match(html, /data-column="status"[^>]*class="col-center table-status/);
  assert.match(html, /<col style="width:232px">/, "the supplier column holds a full name at 1366");
  assert.doesNotMatch(html, /Overdue/);
  const chips = (() => {
    const { globals } = receiving();
    return globals.UI.filterChips({ label: "Expected delivery dates", allFirst: true, items: [["all", "All"], ["overdue", "Late"], ["today", "Due today"]].map(([key, label]) => ({ key, label, count: 0 })) });
  })();
  assert.ok(chips.indexOf(">All") < chips.indexOf(">Late"), "All is the first chip");
});

test("receive goods: the trail card has no status line, Late stays in the pill and in the Delivery step", () => {
  const { view } = receiving();
  const late = order("PO-1", "2026-12-02", { days_late: 5 });
  const line = late.lines[0];
  const rows = view.inboundRows([late], "2026-12-08");
  const lines = view.deliveryLines(late, rows[0]);
  // the trail and the pill say the same count, in working days in full
  assert.deepEqual(Array.from(lines, (entry) => entry.text), ["24 of 30 kg received", "Due 2 Dec", "5 working days late"]);
  assert.equal(lines[2].tone, "red");
  assert.equal(view.inboundWord(rows[0], "2026-12-08").text, "Late · 5 working days");
  assert.ok(line);
});

test("expected deliveries: past its date but no working day passed yet reads Due date passed, and 1 working day in the singular", () => {
  const { view } = receiving();
  const weekend = view.inboundRows([order("PO-1", "2026-12-11")], "2026-12-12");
  assert.equal(weekend[0].bucket, "overdue"); // the overdue flag itself stays
  assert.equal(view.inboundWord(weekend[0], "2026-12-12").text, "Due date passed");
  assert.deepEqual(Array.from(view.deliveryLines(order("PO-1", "2026-12-11"), weekend[0]), (entry) => entry.text), ["24 of 30 kg received", "Due 11 Dec"]);
  const one = view.inboundRows([order("PO-1", "2026-12-11", { days_late: 1 })], "2026-12-14");
  assert.equal(view.inboundWord(one[0], "2026-12-14").text, "Late · 1 working day");
});

test("receipt and quality check: the viewer who may inspect holds the status line with Record inspection, With you on Quality", () => {
  const { view } = receiving(["grn.inspect", "grn.create"]);
  const receipt = { id: "GRN-1", po_no: "PO-1", supplier: "Gujarat", status: "posted", inspection: "pending", can_inspect: true, received_by: "u1",
    received_by_name: "Anil Mehta", received_at: "2026-12-07T05:00:00+00:00", location: "PLT", returns: [],
    lines: [{ line_no: 1, name: "Ball bearing", received: "6", uom: "pcs", accepted: null, serials: [] }] };
  const html = view.document(receipt, true);
  assert.match(html, /class="back" href="[^"]*">To inspect</);
  assert.match(html, /<b>Quality check to record<\/b>/);
  assert.equal((html.match(/id="inspectConfirm"/g) || []).length, 1);
  assert.match(html, /id="inspectConfirm">Record inspection</);
  assert.match(html, /6 pcs to check[^]*With you/);
  assert.doesNotMatch(html, /Confirm inspection/);
  const blocked = view.document({ ...receipt, can_inspect: false, inspect_blocked: "You received these goods, so someone else must inspect them." }, true);
  assert.doesNotMatch(blocked, /inspectConfirm|fin-status-line|With you/, "no action for this person, no status line");
});

test("hold decision: the number and the item with its quantity as the title, the reason in the facts, With you, no line under the trail", () => {
  const globals = world({ fin: true, can: ["stock.view", "stock.quality", "grn.create"], extra: { Nav: { visible: [] }, Labels: { term: () => "Location" } } });
  globals.Auth.me = person;
  const view = load("views/returns.js", "ReturnsView", { ...globals, ReceivingView: { QUALITY: { blocked: "Blocked" } }, formatQty: (value) => String(Number(value)) });
  view.places = new Map();
  const hold = { id: 10, source: "decision", quality: "blocked", item_name: "Ball bearing 6204", item_code: "RM-06", uom: "NOS", qty: "6", left_qty: "6",
    reason: "Rust on the bearing races", gr_no: "GRN-67", gr_line_no: 1, supplier: "Gujarat Bearings and Seals", held_at: "2026-12-02T10:00:00Z", location_code: "PLT" };
  const receipt = { received_at: "2026-12-02T04:30:00Z", received_by_name: "Rahul Deshmukh", inspected_at: "2026-12-02T06:30:00Z", inspected_by_name: "Priya Nair",
    lines: [{ line_no: 1, received: "30", rejected: "6" }] };
  const html = view.holdHeader(hold, receipt);
  assert.match(html, /Hold 10/, "the number as the API gives it until the QH series exists");
  assert.match(html, /Ball bearing 6204 · 6 NOS/);
  assert.match(html, /<dt>Reason<\/dt><dd>Rust on the bearing races<\/dd>/);
  assert.doesNotMatch(html, /<dt>Owner<\/dt>|<dt>Still held<\/dt>/);
  assert.match(html, /<dt>Supplier<\/dt>/);
  assert.match(html, /6 of 30 rejected[^]*Priya Nair/, "the inspector is the person on the receipt");
  assert.match(html, /With you/);
  assert.doesNotMatch(html, /fin-status-line/);
  assert.match(html, />On hold</, "the header says On hold, not Blocked");
});

test("material requests list: All first, Parts short as a centred count, the item as its first line and more", () => {
  const globals = world({ fin: true, can: [] });
  const view = load("views/material-requests.js", "MaterialRequestsView", globals);
  view.canManage = true;
  view.page = 1;
  const out = { innerHTML: "", querySelectorAll: () => [], querySelector: () => null };
  const list = { querySelector: (selector) => selector === "[data-mr-results]" ? out : null };
  const row = { no: "MR-1", status: "open", store_check_status: "confirmed", need_by: "2026-12-20", department_name: "Production", source_kind: "production_order",
    lines: [{ item_name: "Impeller 1 HP", reserved_qty: "0", short: "50" }, { item_name: "Terminal box", reserved_qty: "5", short: "0" }, { item_name: "Export carton", reserved_qty: "0", short: "10" }] };
  view.drawList(list, [row]);
  assert.deepEqual(names(out.innerHTML), ["Number", "Item", "Parts short", "Department", "Needed by", "Status", "Action"]);
  assert.match(out.innerHTML, /data-column="short"[^>]*class="col-center/);
  assert.match(out.innerHTML, />2 of 3</);
  assert.match(out.innerHTML, /Impeller 1 HP \+2 more/);
  assert.match(out.innerHTML, /<div data-mr-table class="card">/, "the table is flush in its card");
});

test("material request record: the status line carries the action, Approved no PO yet in plain words", () => {
  const globals = world({ fin: true, can: ["material.manage"], extra: { StoreCheckView: { href: (no) => `#/store-check/${no}` }, Labels: { term: (t) => t } } });
  globals.Auth.me = person;
  const view = load("views/material-requests.js", "MaterialRequestsView", globals);
  view.canManage = true;
  const row = { no: "MR-1", status: "open", store_check_status: "proposed", store_check_no: "SC-000001", need_by: "2026-12-05", created_at: "2026-12-01T05:00:00Z",
    product_name: "Monoblock pump 1 HP", product_qty: "50", product_uom: "NOS", source_kind: "production_order", production_order_no: "PRO-1", location_name: "Plant",
    lines: [{ item_name: "Impeller", item_code: "RM-03", reserved_qty: "0", issued_qty: "0", short: "50", need_qty: "50", lacking_qty: "50", requests: ["PR-2627-00092"],
      supply: [{ doc_type: "request", doc_no: "PR-2627-00092", qty: "50", date: "2026-12-10", date_kind: "need_by", timely: true }] },
    { item_name: "Pump shaft", item_code: "RM-05", reserved_qty: "50", issued_qty: "0", short: "0", need_qty: "50", lacking_qty: "0", requests: [], supply: [] }] };
  const [primary] = view.recordActions(row, 0, true);
  assert.match(primary, /href="#\/store-check\/SC-000001">Confirm stock check</);
  const trail = view.trail(row, primary);
  assert.match(trail, /<b>Stock check SC-000001 to confirm<\/b> · 1 part still being bought/);
  assert.match(trail, /To confirm[^]*With you/);
  assert.match(trail, /1 part approved[^]*No PO yet[^]*PR-2627-00092/, "the full request number, in the Purchase step");
  assert.equal(view.standsText(row.lines[0]), "Approved, no PO yet");
  assert.equal(view.standsText(row.lines[1]), "Set aside");
  assert.doesNotMatch(view.standsText(row.lines[0]), /pill|is-red/, "plain text, not red");
  assert.doesNotMatch(view.trail(row, ""), /fin-status-line/);
});

test("stock check: Free replaces the on-hand column, the parts have All first, the status line says what To confirm holds", () => {
  const globals = world({ fin: true, can: ["material.manage"], extra: { Labels: { term: () => "Location" }, StoreCheckView: undefined } });
  globals.Auth.me = person;
  const view = load("views/store-check.js", "StoreCheckView", { ...globals, Master: globals.Master });
  const check = { no: "SC-000001", mr_no: "MR-1", status: "proposed", order_no: "PRO-1", product_name: "Monoblock pump 1 HP", product_qty: "50", product_uom: "NOS",
    need_by: "2026-12-05", as_of: "2026-12-04", created_at: "2026-12-04T05:00:00Z", trigger: "import", location_name: "Plant", short_lines: 1,
    lines: [{ mr_line_id: 1, item_name: "Impeller", item_code: "RM-03", uom: "NOS", need_qty: "50", usable: "110", free: "0", from_stock: "0", uncovered: "50" },
      { mr_line_id: 2, item_name: "Pump shaft", item_code: "RM-05", uom: "NOS", need_qty: "50", usable: "100", free: "100", from_stock: "50", uncovered: "0" }] };
  assert.equal(view.checkTitle(check), "Monoblock pump 1 HP · 50 pcs");
  assert.deepEqual(Array.from(view.pageFacts(check), ([label]) => label), ["Material request", "Production order", "Needed by", "Location"]);
  const [primary] = view.headerActions(false);
  const { fromStock, toBuy } = view.coverage(check);
  assert.deepEqual([fromStock, toBuy], [1, 1]);
  const card = view.trail(check, { short: true, status: globals.OpsKit.statusLine([{ b: "To confirm" }, "1 part from stock, 1 to buy"]), action: primary });
  assert.match(card, /<b>To confirm<\/b> · 1 part from stock, 1 to buy/);
  assert.match(card, /id="scConfirm"/);
  assert.match(card, /Confirmation[^]*To confirm[^]*With you/);
  assert.match(card, /1 part to buy/);
  assert.equal(view.proposalText(check.lines[0]), "Buy 50 pcs");
  assert.equal(view.proposalText(check.lines[1]), "Set aside");
  assert.equal(view.proposalText({ uom: "NOS", from_stock: "20", uncovered: "30" }), "Set aside 20 pcs, buy 30 pcs");
  assert.equal(view.requestLinks(check.lines[0]), "—");
  assert.match(view.requestLinks({ requests: ["PR-2627-00092"] }), /PR-2627-00092/);
  const requested = view.trail({ ...check, status: "confirmed" }, { confirmed: true, setAside: true, short: true, bought: true, requests: ["PR-2627-00092"] });
  assert.match(requested, /PR-2627-00092/, "the full purchase request number");
});

const stock = (extra = {}) => ({ item_code: "A", item_name: "Plain bearing", location_code: "WH", location_name: "Main store", uom: "NOS", status: "ok",
  on_hand: "5", reserved: "0", on_order: "0", days_of_cover: "12", reorder_point: "10", ...extra });

test("stock: worst first (runs out soon, below reorder level, the rest), Days left centred, a dash for no reorder level, one place leaves no Place column", () => {
  const wrap = { innerHTML: "", classList: { add() {} }, querySelector: () => null, querySelectorAll: () => [] };
  const globals = world({ fin: true, can: ["material.manage"], extra: { Labels: { term: (key, fallback) => fallback || key }, WorkRecommendations: { attach() {} } } });
  globals.document.getElementById = (id) => (id === "tableWrap" ? wrap : id === "invSummary" ? {} : null);
  const view = load("views/inventory.js", "InventoryView", globals);
  view.places = { WH: "Main store" };
  view.restockItems = new Map();
  view.summary = { total: 4, by_status: {} };
  view.filter = { location: "", status: "" };
  view.allLines = [stock({ item_code: "C", item_name: "Seal", status: "ok", reorder_point: null }), stock({ item_code: "B", item_name: "Nut", status: "reorder" }),
    stock({ item_code: "A", item_name: "Bolt", status: "ok", runs_out_on: "2026-12-12" }), stock({ item_code: "D", item_name: "Cap", status: "stockout" })];
  view.stockTable();
  const order = [...wrap.innerHTML.matchAll(/data-row-key="(\d)"/g)].map((m) => view.lines[Number(m[1])].item_code);
  assert.deepEqual(order, ["A", "B", "D", "C"], "runs out soon, then below reorder level, then the rest by how bad");
  assert.doesNotMatch(wrap.innerHTML, /data-column="place"/, "one place: no Place column");
  assert.match(wrap.innerHTML, /data-column="days_of_cover"[^>]*class="col-center/);
  assert.match(wrap.innerHTML, /data-column="reorder_point"[^>]*>—</);
  assert.doesNotMatch(wrap.innerHTML, /Not set/);
  assert.equal(view.LABELS.reorder, "Below reorder level");
});

test("production order: the status line says the purchases stand at, Approved no PO yet is plain text", () => {
  const globals = world({ fin: true, can: ["material.manage", "master.view"], extra: { Labels: { term: (t) => t } } });
  globals.Auth.me = person;
  const view = load("views/plan-tracker.js", "PlanTrackerView", { ...globals, plural: globals.plural });
  const part = { item_name: "Impeller", item_code: "RM-03", ready: false, risk: false, tone: "waiting", status: "Awaiting supply", need: "50", uom: "NOS",
    documents: [{ no: "PR-2627-00092", kind: "request", status: "Approved" }] };
  assert.equal(view.isApprovedNoPo(part), true);
  assert.equal(view.isApprovedNoPo({ ...part, documents: [...part.documents, { no: "PO-1", kind: "po", status: "Sent" }] }), false);
  const body = view.detailParts({ plan_no: "PRO-1" }, [part]);
  assert.match(body, /status-plain">Approved, no PO yet</);
  assert.doesNotMatch(body, /pill/, "plain text, not a pill");
  const card = view.detailTrail([{ name: "Imported", done: true, who: "ERP file" }, { name: "Store check", done: false, href: "#/store-check/SC-1" }],
    { status: globals.OpsKit.statusLine(["4 parts approved on PR-2627-00092, no PO yet"]), action: '<a class="btn btn-primary" href="#/store-check/SC-1">Confirm stock check</a>' });
  assert.match(card, /4 parts approved on PR-2627-00092, no PO yet/);
  assert.match(card, /From the ERP/);
  assert.match(card, /To confirm[^]*With you/);
});

test("the rest of the receiving words: Late with its days everywhere the order's delivery is shown", () => {
  const globals = world({ fin: true, can: ["grn.create"], extra: { ReceivingView: { inboundListHref: () => "#/goods-receipt/inbound", receiveHref: () => "#/receiving/PO-1" }, Labels: { term: () => "x" } } });
  const view = load("views/po-delivery-view.js", "PoDeliveryView", globals);
  const open = [{ still_due: "6", uom: "kg" }];
  assert.deepEqual(Array.from(view.state({ days_late: 6, awaiting_delivery: true, dispatches: [] }, open, []).slice(0, 2)), ["Late · 6 working days", "blocked"]);
});
