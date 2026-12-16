// The supplier portal's forms and trails: a quantity box is filled with a number the form accepts, and a step not done yet
// never reads as done. Run: node --test tests/check_portal_forms.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
const { load, world } = require("./ops_support.cjs");

const formatQty = load("badges.js", "formatQty");
const escapeHtml = String;
const { UI } = world();
const PortalUI = load("portal/shared.js", "PortalUI", { UI, escapeHtml, formatQty });

test("a shipped quantity of 2,000 is prefilled as 2000 and both forms are accepted", () => {
  const html = PortalUI.qtyInput("qty-1", "2000.0000", "NOS", "Quantity shipped for Bearing");
  assert.match(html, /value="2000"/);
  const pattern = new RegExp(`^(?:${/pattern="([^"]+)"/.exec(html)[1]})$`);
  for (const good of ["2000", "2,000", "1,20,000", "12.5"]) assert.match(good, pattern);
  for (const bad of ["2,00", "two", "-5", ""]) assert.doesNotMatch(bad, pattern);
  assert.equal(PortalUI.plainQty("120000.5", "KGS"), "120000.5");
});

test("the order and quote trails name a pending step as work to do and a finished one as done", () => {
  const names = (view, ...args) => {
    let steps;
    load(view[0], view[1], { UI: { ...UI, recordTrail: (trail) => { steps = trail.steps; return ""; } }, PortalUI: { short: String }, escapeHtml }).trail(...args);
    return Array.from(steps, (step) => step.name);
  };
  const order = { status: "sent", state: "to_ship", answer_status: "accepted", sent_at: "", dispatched: false };
  assert.deepEqual(names(["portal/orders.js", "PortalOrders"], order, []).slice(1, 3), ["Confirmed", "Ship"]);
  assert.deepEqual(names(["portal/orders.js", "PortalOrders"], { ...order, dispatched: true }, []).slice(1, 3), ["Confirmed", "Shipped"]);
  assert.deepEqual(names(["portal/rfqs.js", "PortalRFQs"], { state: "to_quote" }, null).slice(1, 3), ["Send quote", "Award"]);
  assert.deepEqual(names(["portal/rfqs.js", "PortalRFQs"], { state: "awarded" }, {}).slice(1, 3), ["Quote sent", "Awarded"]);
});

test("the stock insight calls free stock free, not on hand", () => {
  const rows = [];
  UI.insightSentence("Ball bearing 6204 has 0 pcs free at the selected location.", rows);
  assert.equal(rows[0][0], "Free stock · Ball bearing 6204");
});
