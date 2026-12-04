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

test("shortage cards toggle the single table and combine with plant, order and search filters", () => {
  const makeElement = (value = "") => ({
    value, events: {}, attributes: {},
    addEventListener(name, handler) { this.events[name] = handler; },
    setAttribute(name, value) { this.attributes[name] = value; },
  });
  const tiles = ["none", "buying", "late", "stock"].map((key) => {
    const tile = makeElement();
    tile.dataset = { shCategory: key };
    tile.count = {};
    tile.querySelector = () => tile.count;
    return tile;
  });
  const body = makeElement();
  const plant = makeElement();
  const order = makeElement();
  const search = makeElement();
  const exportButton = makeElement();
  const selectors = {
    '[data-sh-filter="plant"]': plant, '[data-sh-filter="order"]': order,
    "[data-sh-search]": search, "[data-sh-total]": {}, tbody: body,
  };
  const host = {
    querySelector: (key) => selectors[key],
    querySelectorAll: () => tiles,
    parentElement: { querySelector: () => exportButton },
  };
  const view = load("views/shortages.js", "ShortagesView", {
    escapeHtml: String,
    plural: (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}`,
    UI: { bindSearch: (input, draw) => input.addEventListener("input", draw) },
  });
  view.tableRow = (row) => row.item_code;
  view.show(host, [
    { item_code: "PART-A", location_code: "PLANT-A", order_no: "MO-1", category: "none" },
    { item_code: "PART-B", location_code: "PLANT-B", order_no: "MO-2", category: "late" },
    { item_code: "PART-C", location_code: "PLANT-B", order_no: "MO-3", category: "stock" },
  ], {});
  assert.equal(body.innerHTML, "PART-APART-BPART-C");
  tiles[2].events.click();
  assert.equal(body.innerHTML, "PART-B");
  assert.equal(tiles[2].attributes["aria-pressed"], "true");
  tiles[2].events.click();
  assert.equal(tiles[2].attributes["aria-pressed"], "false");
  plant.value = "PLANT-B";
  plant.events.change();
  assert.equal(body.innerHTML, "PART-BPART-C");
  order.value = "MO-3";
  order.events.change();
  assert.equal(body.innerHTML, "PART-C");
  search.value = "part-b";
  search.events.input();
  assert.match(body.innerHTML, /No matching shortages/);
  assert.equal(exportButton.disabled, true);
});
