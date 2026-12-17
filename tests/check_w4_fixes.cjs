// Wave-4 review fixes (12 Dec): the Monthly review opens on the month the server picks, the open month "so far", and its
// Period picker shows the month on screen; the award and price-rise panels close when the page changes; a
// delivery past its date with no working day since says "Due date passed" on the store's Expected deliveries, the PO's
// delivery page and the buyer's Delivery tab.
// Run: node --test tests/check_w4_fixes.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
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

// ---- 3. panels put on document.body close when the page changes ----------------------------------------------------

/** A window that keeps its listeners, so a test can fire hashchange and count what is still listening. */
function fakeWindow() {
  const listeners = [];
  return {
    addEventListener(type, fn, { signal } = {}) {
      const entry = { type, fn };
      listeners.push(entry);
      signal?.addEventListener("abort", () => listeners.splice(listeners.indexOf(entry), 1));
    },
    fire(type) { listeners.filter((entry) => entry.type === type).forEach((entry) => entry.fn()); },
    count: (type) => listeners.filter((entry) => entry.type === type).length,
  };
}

/** The globals a body panel needs: the real kit, a body that keeps the panel, and bindPanel counting its closes. */
function panelWorld() {
  const window = fakeWindow();
  const fields = { "[name=code]": { value: "" }, "[name=note]": { value: "" }, "[data-small-error]": { textContent: "" } };
  const form = { handlers: {}, addEventListener(type, fn) { this.handlers[type] = fn; } };
  const panel = { querySelector: (selector) => selector.startsWith("#") ? form : fields[selector] };
  const document = { readyState: "loading", addEventListener() {}, getElementById: () => null, querySelector: () => ({}),
    createElement: () => ({}), activeElement: null, body: { insertAdjacentHTML() {}, lastElementChild: panel } };
  const globals = world({ extra: { window, document, AbortController } });
  const closed = { count: 0 };
  globals.UI.sidePanel = () => "<aside></aside>"; // its HTML is tested elsewhere; a template needs a real DOM
  globals.UI.bindPanel = (_panel, { onClose }) => () => { closed.count += 1; onClose(); };
  return { globals, window, form, fields, closed };
}

const change = { unit: "kg", assessment: { old_price: "100.00", new_price: "101.00", line_before: "1000.00", line_after: "1010.00", rise_pct: "1.0",
  rise: "10.00", within: true, limit: "2% a line", words: "", order_pct: "1.0", order_limit_pct: "2.0", share: "50" } };

test("the price-rise panel closes as cancelled on another page and drops its listener; a decision drops it too", async () => {
  const { globals, window, closed } = panelWorld();
  const SmallPrice = load("views/po-small-price.js", "SmallPrice", globals);
  const asked = SmallPrice.ask({ id: "PO-1", supplier_name: "Shree" }, change);
  assert.equal(window.count("hashchange"), 1);
  window.fire("hashchange");
  assert.equal(await asked, null);
  assert.equal(closed.count, 1);
  assert.equal(window.count("hashchange"), 0);

  const again = panelWorld();
  const answer = load("views/po-small-price.js", "SmallPrice", again.globals).ask({ id: "PO-1" }, change);
  again.fields["[name=code]"].value = "Market rate checked";
  again.form.handlers.submit({ preventDefault() {} });
  assert.equal(await answer, "Market rate checked");
  assert.equal(again.window.count("hashchange"), 0);
});

test("the award panel closes as cancelled on another page and drops its listener", async () => {
  const { globals, window, closed } = panelWorld();
  const source = fs.readFileSync(path.join(__dirname, "../ui/js/views/rfq-small-award.js"), "utf8").replace(/^export /gm, "");
  const askSmallAward = vm.runInNewContext(`${source}\naskSmallAward`, globals, { filename: "rfq-small-award.js" });
  const preview = { kind: "other", decider: "buyer", within: true, award_value: "36400.00", recommended: "Deccan", recommended_total: "35080.00",
    pick: "Shree", pick_total: "36400.00", extra: "1320.00", pct: "3.8", limit: "5% or ₹25,000 an award", share: "40" };
  const asked = askSmallAward({ preview, title: "Award to Shree", sub: "RFQ-1", reasons: [{ code: "faster", label: "Delivers sooner" }] });
  assert.equal(window.count("hashchange"), 1);
  window.fire("hashchange");
  assert.equal(await asked, null);
  assert.equal(closed.count, 1);
  assert.equal(window.count("hashchange"), 0);
});

test("every panel the award and the price rise put on document.body asks to close when the page changes", () => {
  for (const file of ["views/rfq-small-award.js", "views/po-small-price.js", "views/rfq-award.js"]) {
    const source = fs.readFileSync(path.join(__dirname, "../ui/js", file), "utf8");
    const onBody = (source.match(/document\.body\.(insertAdjacentHTML|append)\(/g) || []).length;
    assert.equal((source.match(/UI\.closeOnLeave\(/g) || []).length, onBody, `${file}: each panel on the body closes on another page`);
  }
});

test("the buyer's Delivery tab: a promised day gone with no working day since reads Due date passed, else Late", () => {
  const globals = world({ extra: { Router: { register() {}, context: {} }, Nav: {}, statusBadge: String, PoDeliveryView: {}, Terms: { plain: String } } });
  const orders = load("views/purchase-orders.js", "PurchaseOrdersView", globals);
  Object.assign(orders, { orderFacets: () => [], monitoringCard: () => "", finishedCard: () => "", canReadSupplier: () => false });
  const po = { supplier: "Shree", receipts: [], lines: [{ status: "open", name: "Copper wire", uom: "kg", schedule: [{ on: "2026-12-11", qty: "6", state: "late" }] }] };
  assert.match(orders.deliveryTab({ ...po, delivery_days_late: 0 }, {}), />Due date passed</);
  assert.match(orders.deliveryTab({ ...po, delivery_days_late: 2 }, {}), />Late</);
});
