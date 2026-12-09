// Operations: stock, below reorder level and batches (ui/js/views/inventory.js). Run: node --test tests/check_ops_inventory.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
const { world, load, listProblems } = require("./ops_support.cjs");

const view = (can = []) => {
  const wrap = { innerHTML: "", classList: { add() {} }, querySelector: () => null, querySelectorAll: () => [] };
  const globals = world({ can, extra: { Labels: { term: (key, fallback) => fallback || key },
    WorkRecommendations: { attach() {} }, Master: undefined } });
  globals.document.getElementById = (id) => (["tableWrap", "invReorder", "invBatches"].includes(id) ? wrap : id === "invSummary" ? {} : null);
  const InventoryView = load("views/inventory.js", "InventoryView", { ...globals, Master: { ...globals.Master } });
  InventoryView.places = { WH: "Main store" };
  InventoryView.restockItems = new Map();
  return { InventoryView, wrap, UI: globals.UI };
};

const line = (extra = {}) => ({ item_code: "A", item_name: "Plain bearing", location_code: "WH", location_name: "Main store", uom: "NOS", status: "ok",
  on_hand: "5", reserved: "0", on_order: "0", days_of_cover: "12", reorder_point: "10", ...extra });

test("stock list: a work list, plain Reorder level and Days left, one Next step per row, a chip only to act", () => {
  const { InventoryView, wrap } = view(["material.manage"]);
  InventoryView.summary = { total: 2, by_status: {} };
  InventoryView.allLines = [line({ item_code: "B", item_name: "Seal", status: "stockout", on_hand: "0" }), line()];
  InventoryView.restockItems = new Map([[InventoryView.restockKey("B", "WH"), { qty: "20", uom: "NOS" }]]);
  InventoryView.filter = { location: "", status: "" };
  InventoryView.stockTable();
  assert.deepEqual(listProblems(wrap.innerHTML, { rows: 2 }), []);
  assert.match(wrap.innerHTML, /Reorder level/);
  assert.match(wrap.innerHTML, /Days left/);
  assert.doesNotMatch(wrap.innerHTML, /Reorder point|Days of cover|Actions for/);
  assert.match(wrap.innerHTML, /href="#\/inventory\?tab=reorder[^"]*"[^>]*>Reorder</, "a stockout with a suggested quantity: Reorder");
  assert.match(wrap.innerHTML, />View</);
  assert.equal((wrap.innerHTML.match(/status-plain/g) || []).length, 1, "OK is plain text; the stockout is a chip");
  assert.match(wrap.innerHTML, /<td[^>]*data-column="on_hand"[^>]*>5 NOS</);
});

test("below reorder level: Reorder where a quantity is suggested, View otherwise; the bulk bar is not a row button", () => {
  const { InventoryView, wrap } = view(["material.manage"]);
  InventoryView.allLines = [line({ status: "reorder" }), line({ item_code: "C", item_name: "Nut", status: "below_safety" })];
  InventoryView.restockItems = new Map([[InventoryView.restockKey("A", "WH"), { qty: "20", uom: "NOS" }]]);
  InventoryView.reorderPanel();
  assert.match(wrap.innerHTML, /data-reorder-bulk/);
  const table = wrap.innerHTML.slice(wrap.innerHTML.indexOf("<table"));
  assert.equal((table.match(/btn btn-sm btn-next/g) || []).length, 2);
  assert.match(table, />Reorder</);
  assert.match(table, />View</);
  assert.doesNotMatch(table, /Reorder point/);
});

test("batches: one button per row (Verify, Attach or View) and the certificate state as plain words", () => {
  const { InventoryView, wrap } = view(["grn.inspect", "stock.view"]);
  InventoryView.batchesFailed = false;
  InventoryView.batchId = "";
  InventoryView.filter = { location: "" };
  InventoryView.batches = [
    { lot_id: 1, batch_no: "B-1", item_name: "Resin", item_code: "R", location_code: "WH", uom: "KGS", on_hand: "10", status: "quarantine", expiry_date: "2027-05-01", certificate_document_id: 9 },
    { lot_id: 2, batch_no: "B-2", item_name: "Resin", item_code: "R", location_code: "WH", uom: "KGS", on_hand: "10", status: "released", expiry_date: "2027-05-01", certificate_verified_at: "2026-12-01T00:00:00Z", certificate_document_id: 9 },
    { lot_id: 3, batch_no: "B-3", item_name: "Resin", item_code: "R", location_code: "WH", uom: "KGS", on_hand: "10", status: "received", expiry_date: "2026-12-12" },
  ];
  InventoryView.batchesCard();
  assert.deepEqual(listProblems(wrap.innerHTML, { rows: 3 }), []);
  assert.match(wrap.innerHTML, /data-coa="verify"[^>]*>Verify</);
  assert.match(wrap.innerHTML, /data-coa="attach"[^>]*>Attach</);
  assert.match(wrap.innerHTML, />Not verified</);
  assert.match(wrap.innerHTML, />Verified</);
  assert.match(wrap.innerHTML, />None on file</);
  assert.match(wrap.innerHTML, />Near expiry</, "an expiry within 30 days is a chip: someone must act");
});

test("a stock page has one header, tabs Details and History, and Issue, Count and Hold under More", () => {
  const { InventoryView } = view(["material.manage"]);
  const host = { innerHTML: "", querySelector: () => null };
  InventoryView.canIssue = InventoryView.canAdjust = InventoryView.canHold = true;
  InventoryView.transferLocations = [];
  InventoryView.batches = [];
  InventoryView.loadStockEvidence = () => {};
  InventoryView.wireStockActions = () => {};
  InventoryView.stockPage(host, line());
  assert.equal((host.innerHTML.match(/rec-std-head/g) || []).length, 1);
  assert.deepEqual([...host.innerHTML.matchAll(/role="tab"[^>]*>([^<]+)</g)].map((m) => m[1].trim()), ["Details", "History"]);
  assert.match(host.innerHTML, /suite-overflow[^]*data-stock="issue"[^]*data-stock="count"[^]*data-stock="hold"/);
  assert.doesNotMatch(host.innerHTML, /Activity/);
});

test("stock history reads oldest first from the movements, or the last movement alone", () => {
  const { InventoryView } = view();
  const events = InventoryView.stockEvents([{ date: "2026-12-05", type: "issue", quantity: "-2", uom: "NOS", ref_doc: "MR-1" },
    { date: "2026-12-01", type: "receipt", quantity: "10", uom: "NOS", ref_doc: "GR-1" }], line());
  assert.deepEqual(events.map((event) => event.at), ["2026-12-01", "2026-12-05"]);
  assert.match(events[0].what, /Received · 10 .*GR-1/);
  assert.deepEqual(InventoryView.stockEvents([], line({ last_movement: "2026-11-30" })).map((event) => event.what), ["Last stock movement"]);
});
