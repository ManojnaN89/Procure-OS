// An MRP line that only tops the planned lot up to the item's minimum lot carries a small grey "Minimum lot" label, the
// minimum on hover, on the material request's items and on the stock check's lines. Run: node --test tests/check_minimum_lot.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
const { world, load } = require("./ops_support.cjs");

const label = /<div class="cell-muted" data-minimum-lot title="([^"]*)">Minimum lot<\/div>/;

// Veridian's maida: 156 kg the production order needs, 844 kg to reach the 1,000 kg minimum lot
const lines = [
  { line_no: 1, item_name: "Maida", item_code: "RM-MAIDA", uom: "KGS", need_qty: "156", reserved_qty: "0", issued_qty: "0", short: "156",
    at_risk_qty: "0", requests: [], supply: [], minimum_lot: null, mr_line_id: 1, free: "0", from_stock: "0", uncovered: "156" },
  { line_no: 2, item_name: "Maida", item_code: "RM-MAIDA", uom: "KGS", need_qty: "844", reserved_qty: "0", issued_qty: "0", short: "844",
    at_risk_qty: "0", requests: [], supply: [], minimum_lot: "1000", mr_line_id: 2, free: "0", from_stock: "0", uncovered: "844" },
];

const rows = (html) => html.split("<tr").slice(1);

test("the label: grey, plain words, the minimum lot in the item's unit on hover; nothing for any other line", () => {
  const { OpsKit } = world();
  const html = OpsKit.minimumLot(lines[1]);
  assert.match(html, label);
  assert.equal(label.exec(html)[1].replace(/&#39;|&apos;/g, "'"), "Planned to reach the item's minimum lot of 1,000 kg");
  assert.doesNotMatch(html, /\(s\)|\+/);
  for (const line of [lines[0], { ...lines[0], minimum_lot: undefined }, { ...lines[0], minimum_lot: "" }]) assert.equal(OpsKit.minimumLot(line), "");
});

test("material request record: Minimum lot under the item of the top-up line only", () => {
  const globals = world({ fin: true, can: ["material.manage"], extra: { StoreCheckView: { href: (no) => `#/store-check/${no}` }, Labels: { term: (t) => t } } });
  const view = load("views/material-requests.js", "MaterialRequestsView", globals);
  const request = { no: "MR-1", status: "open", store_check_status: "confirmed", source_kind: "mrp", lines };
  const [needed, topUp] = rows(view.recordItems(request, 0, true)).filter((row) => row.includes("data-mr-item="));
  assert.doesNotMatch(needed, /Minimum lot/);
  assert.match(topUp, /RM-MAIDA[\s\S]*<\/button><div class="cell-muted" data-minimum-lot title="Planned to reach the item[^"]*minimum lot of 1,000 kg">Minimum lot<\/div><\/td>/);
});

test("stock check lines: the same label in the Item cell of the top-up line only", () => {
  const globals = world({ fin: true, can: ["material.manage"], extra: { Labels: { term: () => "Location" } } });
  const view = load("views/store-check.js", "StoreCheckView", globals);
  assert.doesNotMatch(view.itemCell(lines[0]), /Minimum lot/);
  const cell = view.itemCell(lines[1]);
  assert.match(cell, /<button class="suite-record"[\s\S]*RM-MAIDA[\s\S]*<\/button><div class="cell-muted" data-minimum-lot/);
  assert.match(cell, /minimum lot of 1,000 kg">Minimum lot</);
});
