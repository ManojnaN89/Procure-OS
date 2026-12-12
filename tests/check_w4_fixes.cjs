// Wave-4 review fixes (12 Dec): the Monthly review opens on the month the server picks, the open month "so far", and its
// Period picker shows the month on screen; a
// delivery past its date with no working day since says "Due date passed" on both the store's Expected deliveries and the
// PO's delivery page.
// Run: node --test tests/check_w4_fixes.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
const { world, load } = require("./ops_support.cjs");

// ---- 5. past its date, no working day since ------------------------------------------------------------------------

const deliveryView = () => load("views/po-delivery-view.js", "PoDeliveryView", world({ fin: true, can: ["grn.create"], extra: {
  ReceivingView: { inboundListHref: () => "#/goods-receipt/inbound", receiveHref: () => "#/receiving/PO-1" }, Labels: { term: () => "x" } } }));

const receivingView = () => {
  const globals = world({ can: ["grn.create"], fin: true, extra: { Router: { context: {}, mayReadAutopilotLog: () => true }, Nav: {}, Labels: { term: () => "Location" }, statusBadge: String } });
  globals.Auth.me = { display_name: "Rahul Deshmukh" };
  const view = load("views/receiving.js", "ReceivingView", globals);
  view.places = new Map();
  return view;
};

test("a Friday date seen on Saturday reads Due date passed on Expected deliveries and on the PO's delivery page", () => {
  const order = { id: "PO-1", supplier: "Shree Wires", buyer: "Neha", ship_to: "PLT", dispatches: [],
    lines: [{ line_no: 1, name: "Copper wire", item_code: "RM-08", still_due: "6", ordered: "30", received: "24", uom: "kg", due: "2026-12-11", due_source: "promised", days_late: 0 }] };
  const inbound = receivingView();
  const rows = inbound.inboundRows([order], "2026-12-12");
  assert.equal(rows[0].bucket, "overdue");
  assert.equal(inbound.inboundWord(rows[0], "2026-12-12").text, "Due date passed");

  const page = deliveryView();
  const open = [{ still_due: "6", uom: "kg" }];
  const po = { days_late: 0, past_due: true, awaiting_delivery: true, dispatches: [], due: "2026-12-11" };
  assert.equal(page.state(po, open, [])[0], "Due date passed");
  assert.match(page.lineStatus({ days_late: 0, past_due: true, open: true, status: "open" }), /Due date passed/);
  assert.equal(page.state({ ...po, past_due: false }, open, [])[0], "Expected", "not yet due stays Expected");
  assert.equal(page.state({ ...po, days_late: 2 }, open, [])[0], "Late · 2 working days");
});

// ---- 1. the Monthly review opens on the month the server picks -----------------------------------------------------

const review = (asked) => {
  const globals = world({ can: ["sod.review"], extra: { Router: { register() {}, context: {} }, Nav: {}, statusBadge: String,
    API: { getJSON: async (url) => { asked.push(url); return { month: new URLSearchParams(url.split("?")[1]).get("month") || "2026-12" }; } } } });
  const view = load("views/monthly-review.js", "MonthlyReviewView", globals);
  view.container = { innerHTML: "" };
  view.scope = "reviewers";
  view.paint = () => {};
  view.kit = globals.UI;
  return view;
};

test("with no month asked the server picks it; an explicit month always wins; the open month reads so far", async () => {
  const asked = [];
  const view = review(asked);
  await view.load("");
  assert.doesNotMatch(asked[0], /month=/);
  assert.equal(view.month, "2026-12");
  await view.load("2026-10");
  assert.match(asked[1], /month=2026-10/);
  assert.equal(view.month, "2026-10");
  assert.equal(view.monthLabel("2026-12"), "December 2026 so far"); // the kit's business day is 9 Dec 2026
  assert.equal(view.monthLabel("2026-11"), "November 2026");
});

// ---- 2. the Period picker shows the month on screen ----------------------------------------------------------------

const picked = (html) => /<option value="([^"]+)"[^>]*selected/.exec(html)?.[1];

test("the Period picker selects the month on screen: this month so far, a closed month, or one older than the list", () => {
  const view = review([]);
  for (const month of ["2026-12", "2026-11", "2025-01"]) {
    view.month = month;
    assert.equal(picked(view.kit.periodSelect(view.months(), view.month)), month);
  }
  view.month = "2026-12";
  const plain = (value) => JSON.parse(JSON.stringify(value)); // arrays from the view's own world
  assert.deepEqual(plain(view.months()[0]), ["2026-12", "December 2026 so far"]);
  assert.deepEqual(plain(view.months().map(([value]) => value)), ["2026-12", "2026-11", "2026-10", "2026-09", "2026-08", "2026-07"]);
});
