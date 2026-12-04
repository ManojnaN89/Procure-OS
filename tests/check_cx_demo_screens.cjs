const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function load(file, name, globals = {}) {
  const source = fs.readFileSync(path.join(__dirname, "../ui/js", file), "utf8");
  return vm.runInNewContext(source + "\n" + name, globals, { filename: file });
}

test("supplier returns opens a populated tab and skips claims without permission", async () => {
  const body = { isConnected: true, querySelector: () => null };
  const view = load("views/returns.js", "ReturnsView", {
    Auth: { can: (...actions) => actions.includes("stock.view") },
    Master: { placeNames: async () => new Map() },
    Router: { context: { tab: { key: "returns" } } },
    UI: {
      loadingState: () => "",
      tabs: (_, tabs, first) => {
        assert.equal(first, "holds");
        assert.equal(tabs.some((tab) => tab.key === "claims"), false);
        return "";
      },
    },
  });
  view.load = async (url) => {
    assert.notEqual(url, "/api/recovery-claims");
    return { rows: url === "/api/inventory/holds" ? { holds: [{ source: "manual" }] } : [] };
  };
  view.holdsPanel = view.excessPanel = view.wireHolds = view.wireExcess = view.wireReturns = () => "";
  await view.render({ querySelector: () => body });
});

test("the MRP stock check label uses the place and leaves production orders readable", () => {
  const view = load("views/store-check.js", "StoreCheckView");
  assert.equal(view.orderLabel({
    order_no: "MRP-2627-0001/NSW-VAD", source_kind: "mrp",
    location_city: "Vadodara", location_name: "Vadodara store",
  }), "MRP-2627-0001 · Vadodara");
  assert.equal(view.orderLabel({ order_no: "MO-1/2", source_kind: "production_order" }), "MO-1/2");
});

test("search hides a stock column with no visible values and keeps zero as a value", () => {
  const view = load("views/inventory.js", "InventoryView", { document: { addEventListener() {} } });
  const cell = (value, row) => ({ dataset: { value }, closest: () => row });
  const row = { hidden: true };
  const cells = [cell(undefined, {}), cell("", {}), cell("0", row)];
  const root = { querySelector: () => null, querySelectorAll: (selector) => selector.startsWith("[data-column") ? cells : [] };
  view.hideEmptyColumns(root, ["reorder_point"]);
  assert.ok(cells.every((entry) => entry.hidden));
  row.hidden = false;
  view.hideEmptyColumns(root, ["reorder_point"]);
  assert.ok(cells.every((entry) => !entry.hidden));
});

test("item rows go directly to the record and operations sees stock without prices", () => {
  let table;
  let tabNames;
  let opened;
  let canPrice = false;
  const view = load("views/items.js", "ItemsView", {
    Auth: { can: (...actions) => canPrice && actions.includes("price.view") },
    Router: { go: (route, params) => { opened = [route, params.id]; } },
    UI: {
      bindTable: (_, { onOpen }) => onOpen("PART/1"),
      dataTable: (data) => { table = data; return JSON.stringify(data); },
      tabs: (_, tabs) => { tabNames = tabs.map(({ label }) => label); return tabs.map(({ html }) => html).join(""); },
      pill: (label) => label,
      wholeRupees: new Intl.NumberFormat("en-IN"),
      unit: (value) => value,
      recordEmpty: () => "—",
      card: ({ body }) => body,
      loadingState: () => "",
      money: () => "₹42.10",
      documentNumber: (no) => no,
    },
    formatQty: (value) => value ?? "—",
  });
  const item = {
    code: "PART/1", name: "Test part", base_uom: "pcs", stock_status: "no_stock",
    on_hand_total: "0", reserved_total: "0", free_total: "0", open_supply: "0",
    stock_by_place: [], movements: [], suppliers: [{ code: "S", name: "Test supplier" }], monthly_issues: [],
    last_price: { no: "PO-1", price: "42.10" }, supplier_prices: { S: { price: "42.10" } },
  };
  view.rows = [item];
  view.total = 1;
  view.table(null, { querySelector: () => null });
  assert.match(table.rows[0].cells.item, /href="#\/items\/PART%2F1"/);
  assert.deepEqual(opened, ["items", "PART/1"]);
  assert.match(table.rows[0].cells.reorder, /Not set/);
  assert.doesNotMatch(view.page(item), /Last price|42\.10/);
  assert.equal(tabNames.join(", "), "Stock by place, Movements, Suppliers, Usage");
  canPrice = true;
  assert.match(view.page(item), /₹42\.10/);
});

test("the duplicate menus stay routable and a requester still sees their requisitions", () => {
  let roles = ["buyer", "requester", "finance"];
  const nav = load("nav.js", "Nav", {
    Auth: { can: () => true },
    WorkViews: { keys: () => roles, labels: { buyer: "", requester: "", finance: "" } },
    document: { getElementById: () => ({ content: { querySelector: () => null } }) },
  });
  const menu = (key) => nav.visibleMenus().find((entry) => entry.key === key);
  assert.equal(menu("purchase-requisitions").inSidebar, false);
  assert.equal(menu("payments").tabs.find((tab) => tab.key === "bank-verification").inSidebar, false);
  roles = ["requester"];
  assert.equal(menu("purchase-requisitions").inSidebar, true);
});

test("a wide payments preview keeps the proposal button disabled", () => {
  const days = { value: "68" };
  const send = { dataset: {}, form: { elements: { window: days } } };
  const view = load("views/payments.js", "PaymentsView", {
    AppConfig: { inputPolicy: { payment_window_max: 60 } },
    document: { getElementById: () => send },
  });
  view.stepSend(true);
  assert.equal(send.disabled, true);
  days.value = "60";
  view.stepSend(true);
  assert.equal(send.disabled, false);
});
