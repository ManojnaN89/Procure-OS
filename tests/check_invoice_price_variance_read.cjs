// The invoice page asks for the price variance only when the reader may have it: an invoice permission, or the buyer
// whose price hold it is (`can_decide_price`). A buyer who has accepted the price may still read the invoice, and the
// server refuses the variance then (tests/test_r2_close.py), so asking would put a 403 in their browser console.
// Run: node --test tests/check_invoice_price_variance_read.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
const { world, load } = require("./ops_support.cjs");

async function open(can, record) {
  const asked = [];
  const API = { getJSON: async (url) => { asked.push(url); return url.endsWith("/price-variance") ? { 1: {} } : record; } };
  const globals = world({ can, extra: { API, URLSearchParams, Event, Nav: {}, TrackerTab: {}, AppConfig: {}, Terms: { plain: (v) => String(v) } } });
  globals.Router.turn = 1;
  globals.UI.label = (_, word) => word;
  globals.FinKit = load("views/fin-kit.js", "FinKit", globals);
  globals.PriceVariance = load("views/workspace.js", "PriceVariance", globals);
  const view = load("views/invoices.js", "InvoicesView", globals);
  view.drawDetail = () => {};
  view.readReturned = async () => null;
  view.buyerOf = async () => "";
  await view.renderDetail({ isConnected: true, innerHTML: "" }, "PI-1");
  return asked.filter((url) => url.endsWith("/price-variance")).length;
}

const held = { id: "PI-1", status: "blocked", can_decide_price: true };
const decided = { id: "PI-1", status: "blocked", can_decide_price: false };

test("a buyer whose price hold it is reads the price variance", async () => {
  assert.equal(await open(["po.create"], held), 1);
});

test("a buyer who has accepted the price does not ask for the price variance (the server refuses it)", async () => {
  assert.equal(await open(["po.create"], decided), 0);
});

test("a person with an invoice permission reads the price variance whatever the hold", async () => {
  assert.equal(await open(["invoice.view"], decided), 1);
});
