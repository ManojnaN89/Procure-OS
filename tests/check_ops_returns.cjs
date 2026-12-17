// Operations: returns, holds, extra goods and claims (ui/js/views/returns.js). Run: node --test tests/check_ops_returns.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
const { world, load, listProblems } = require("./ops_support.cjs");

const view = (can = [], extra = {}) => {
  const globals = world({ can, extra: { ReceivingView: { QUALITY: { quarantine: "Quarantine", blocked: "Blocked" }, orderHref: () => "", returnHref: (no) => `#/goods-receipt/returns/${no}` }, ...extra } });
  const ReturnsView = load("views/returns.js", "ReturnsView", globals);
  ReturnsView.places = new Map([["WH", "Main store"]]);
  return { ReturnsView, UI: globals.UI };
};

test("stock on hold: one work list, one Next step per row, Review only where this person can act", () => {
  const { ReturnsView } = view(["stock.quality", "grn.inspect"]);
  ReturnsView.holdsRows = [
    { id: 1, item_name: "Seal", item_code: "S-1", quality: "quarantine", left_qty: "4", qty: "4", uom: "NOS", held_at: "2026-12-01", location_code: "WH", owner: "Rahul" },
    { id: 2, item_name: "Bearing", item_code: "B-1", quality: "blocked", left_qty: "2", qty: "2", uom: "NOS", held_at: "2026-12-02T18:40:00+00:00", source: "receipt", gr_no: "GR-1", location_code: "WH" },
  ];
  const html = ReturnsView.holdsPanel({});
  assert.deepEqual(listProblems(html, { rows: 2 }), []);
  assert.match(html, />Review</);
  assert.match(html, /href="#\/quality-inspection\/pending\/GR-1"[^>]*>Inspect</);
  assert.match(html, /<td[^>]*data-column="held_at"[^>]*>1 Dec</);
  assert.match(html, /data-column="held_at"[^>]*>3 Dec</, "a stored time shows the company's day, not the UTC day");
});

test("stock on hold: a person who cannot act sees plain text and View, never a chip", () => {
  const { ReturnsView } = view([]);
  ReturnsView.holdsRows = [{ id: 1, item_name: "Seal", quality: "quarantine", left_qty: "4", uom: "NOS", held_at: "2026-12-01" }];
  const html = ReturnsView.holdsPanel({});
  assert.match(html, />View</);
  assert.match(html, /class="status-plain"[^>]*>Quarantine</);
});

test("returns to supplier: tabs and lists use the plain names; money only with the price permission", () => {
  const credits = new Map([["RT-1", [{ taxable: "1234.5", status: "open" }]]]);
  const rows = [{ no: "RT-1", supplier: "Alpha", reason: "Damaged", qty: "3", status: "draft", dispatched_on: null }];
  const withPrice = view(["grn.create", "price.view"]).ReturnsView.returnsPanel(rows, "", credits);
  assert.deepEqual(listProblems(withPrice, { rows: 1 }), []);
  assert.match(withPrice, /Credit/);
  assert.match(withPrice, /₹1,234\.50/, "paise kept");
  assert.match(withPrice, />Review</);
  const without = view(["grn.create"]).ReturnsView.returnsPanel(rows, "", credits);
  assert.doesNotMatch(without, /Credit|1,234/);
});

test("claims on the supplier: no upper-cased tax columns in the list, value with paise", () => {
  const { ReturnsView } = view(["price.view", "invoice.view"]);
  const html = ReturnsView.claimsPanel({ rows: [{ no: "RC-1", supplier: "Alpha", po_no: "PO-1", return_no: "RT-1", qty: "3", taxable: "100.00", igst: "18.00", cgst: "0", sgst: "0", total: "118.00", status: "open" }] });
  assert.deepEqual(listProblems(html, { rows: 1 }), []);
  assert.doesNotMatch(html, /IGST|CGST|SGST|TAXABLE/);
  assert.match(html, /₹118\.00/);
});

test("extra goods: Review for the buyer, View for anyone else", () => {
  const rows = [{ id: 7, status: "waiting", item: "Gasket", item_code: "G-1", qty: "5", uom: "NOS", po_no: "PO-1", gr_no: "GR-1", supplier: "Alpha" }];
  assert.match(view(["po.create"]).ReturnsView.excessPanel({ rows }), />Review</);
  const html = view([]).ReturnsView.excessPanel({ rows });
  assert.deepEqual(listProblems(html, { rows: 1 }), []);
  assert.match(html, />View</);
});

test("a return's page: one header, tabs Items, Details, History (oldest first), no Activity", () => {
  const { ReturnsView } = view(["grn.create"]);
  const html = ReturnsView.detailDocument({ no: "RT-1", supplier: "Alpha", supplier_code: "S1", status: "draft", location: "WH", location_name: "Main store",
    reason: "Damaged", created_at: "2026-12-01T05:00:00Z", created_by: 1, created_by_name: "Asha", lines: [], challan: "", vehicle: "" });
  assert.equal((html.match(/rec-std-head/g) || []).length, 1);
  assert.deepEqual([...html.matchAll(/role="tab"[^>]*>([^<]+)</g)].map((m) => m[1].trim()), ["Items", "Details", "History"]);
  assert.doesNotMatch(html, /Activity/);
  assert.match(html, /data-return-action/);
  assert.equal((html.match(/btn-primary/g) || []).length <= 1, true);
});

test("the receiving list of returns to supplier is a work list with Number first and Next step last", () => {
  const { ReturnsView } = view(["grn.create"]);
  const host = { isConnected: true };
  const globals = { API: { getJSON: async () => [{ no: "RT-1", supplier: "Alpha", reason: "Damaged", status: "draft", created_at: "2026-12-01T05:00:00Z", qty: "3",
    items: [{ name: "Seal", qty: "3", uom: "NOS", gr_no: "GR-1" }] }] } };
  const world2 = world({ can: ["grn.create"], extra: { ...globals, ReceivingView: { returnHref: (no) => `#/goods-receipt/returns/${no}` } } });
  const R = load("views/returns.js", "ReturnsView", world2);
  return R.renderReceiptReturns({ querySelector: () => host }).then(() => {
    assert.deepEqual(listProblems(host.innerHTML, { rows: 1 }), []);
    const heads = [...host.innerHTML.matchAll(/data-column="(\w+)" aria-label/g)].map((m) => m[1]);
    assert.deepEqual(heads, ["number", "item", "qty", "supplier", "raised", "status", "actions"]);
  });
});
