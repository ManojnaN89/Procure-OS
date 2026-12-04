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

test("goods receipt buckets are exclusive, roll forward seven days and keep one row per order", () => {
  const view = load("views/receiving.js", "ReceivingView", {
    businessDate: (days, from) => new Date(Date.parse(from) + days * 86400000).toISOString().slice(0, 10),
  });
  const line = (due, still_due = "1") => ({ line_no: 1, due, still_due, due_source: "promised" });
  const note = { expected_on: "2026-12-08", in_transit_lines: [1] };
  const row = (id, lines, dispatches = []) => ({ id, lines, dispatches });
  const rows = view.inboundRows([
    row("overdue", [line("2026-12-03"), line("2026-12-09")], [note]),
    row("today", [line("2026-12-04")], [note]),
    row("transit", [line("2026-12-08")], [note]),
    row("week", [line("2026-12-11")]),
    row("later", [line("2026-12-12")]),
    row("undated", [line(null)]),
    row("complete", [line("2026-12-01", "0")]),
  ], "2026-12-04");
  assert.deepEqual(Array.from(rows, (entry) => [entry.order.id, entry.bucket]), [
    ["overdue", "overdue"], ["today", "today"], ["transit", "transit"], ["week", "week"],
    ["later", "later"], ["undated", "later"],
  ]);
});

test("store purchase order numbers open a price-filtered record", () => {
  const view = load("views/receiving.js", "ReceivingView", {
    Auth: { can: (...permissions) => permissions.some((key) => ["grn.create", "track.view"].includes(key)) },
  });
  assert.equal(view.orderHref("PO-1"), "#/track/PO-1?view=document");
});

test("goods receipt returns load only the returns worklist", async () => {
  const host = { isConnected: true };
  const view = load("views/returns.js", "ReturnsView", {
    Router: { context: { menu: { key: "goods-receipt" }, tab: { key: "returns" } } },
    API: { getJSON: async (url) => {
      assert.equal(url, "/api/returns");
      return [];
    } },
    UI: {
      loadingState: () => "",
      dataTable: ({ columns }) => columns.map(({ label }) => label).join(", "),
      bindTable: () => {},
    },
  });
  await view.render({ querySelector: () => host }, {});
  assert.equal(host.innerHTML, "Return, Supplier, Items, Reason, Raised, Status");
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
