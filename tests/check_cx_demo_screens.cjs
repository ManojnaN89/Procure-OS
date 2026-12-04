const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function load(file, name, globals = {}) {
  const source = fs.readFileSync(path.join(__dirname, "../ui/js", file), "utf8");
  return vm.runInNewContext(source + "\n" + name, globals, { filename: file });
}

test("Exceptions uses one area table, orders by working age and opens records directly", () => {
  const view = load("views/exceptions.js", "ExceptionsView", {
    UI: { displayText: (value) => value, pill: (value) => value },
    DashKit: { person: (value) => value },
    Router: { resolve: () => ({ id: "PO-10" }) },
    plural: (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}`,
  });
  view.recordLink = (row) => row.link;
  view.areas = [{ key: "suppliers", title: "Suppliers" }, { key: "buying", title: "Buying" }];
  const delivery = { area: "suppliers", ref: "PO-10", short_title: "Shaft <bearing>", party: "supplier",
    issue: "Goods arrived late", owner_name: "Asha Shah", owner_role: "Buyer", action_label: "Send reminder" };
  view.all = [
    { ...delivery, ref: "PO-11", link: "#/purchase-orders/PO-11", age_days: 3, mine: true },
    { ...delivery, link: "#/purchase-orders/PO-10", age_days: 8, mine: false },
    { ...delivery, ref: "RFQ-1", area: "buying", link: "#/rfqs/RFQ-1", age_days: 2 },
  ];
  const elements = new Map();
  const card = { querySelector: (key) => {
    if (!elements.has(key)) elements.set(key, {});
    return elements.get(key);
  }, querySelectorAll: () => [] };

  view.applyAreas(card);
  const table = elements.get("#excList").innerHTML;
  assert.equal((table.match(/<table\b/g) || []).length, 1);
  assert.equal((table.match(/scope="rowgroup"/g) || []).length, 2);
  assert.ok(table.indexOf("PO-10") < table.indexOf("PO-11"));
  assert.match(table, /href="#\/purchase-orders\/PO-10">Send reminder<\/a>/);
  assert.match(table, /Shaft &lt;bearing&gt;/);
  assert.match(table, /External · supplier/);
  assert.match(table, /data-tone="danger">8 days/);
  assert.match(table, /data-tone="warning">3 days/);

  Object.assign(view, { area: "suppliers", mine: true, waiting: "3" });
  view.applyAreas(card);
  assert.equal(elements.get('select[name="area"]').value, "suppliers");
  assert.equal(elements.get("#excSummary").textContent, "1 case");
  assert.deepEqual(Array.from(view.rows, (row) => row.ref), ["PO-11"]);
});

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
