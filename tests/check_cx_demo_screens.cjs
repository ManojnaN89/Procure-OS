const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function load(file, name, globals = {}) {
  const source = fs.readFileSync(path.join(__dirname, "../ui/js", file), "utf8");
  return vm.runInNewContext(source + "\n" + name, globals, { filename: file });
}

test("Autopilot activity defaults to this week and expands record trails in place", async () => {
  const bindings = {};
  const output = {
    innerHTML: "", setAttribute() {}, removeAttribute() {},
    addEventListener: (_, callback) => { bindings.click = callback; },
  };
  const body = {
    isConnected: true,
    querySelector: (selector) => selector === "[data-report-content]" ? output : {
      selector, addEventListener: (_, callback) => { bindings.person = callback; },
    },
  };
  const container = { innerHTML: "", querySelector: () => body };
  const view = load("views/automated-report.js", "AutomatedReportView", {
    URLSearchParams,
    escapeHtml: String,
    plural: (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`,
    Auth: { can: () => true },
    Router: { routes: {} },
    document: { querySelector: () => true },
    window: { getSelection: () => "" },
    UI: {
      filterChips: ({ label, items }) => `${label} ${items.find((item) => item.active).label}`,
      bindFilterChips: (node, callback) => { bindings[node.selector] = callback; },
      emptyState: ({ title }) => title,
      loadingState: () => "",
      money: (value) => value,
      displayText: String,
      pill: String,
      statusChip: String,
    },
  });
  const at = "2026-12-04T09:12:00+05:30";
  const po = {
    record: { kind: "po", ref: "PO-1" }, what: "Issued and sent PO", at,
    trail: [{ label: "PO issued", at, progress: "done" }], checks_passed: ["Contract has room"],
  };
  const invoice = {
    record: { kind: "invoice", ref: "INV/2" }, what: "Matched; stopped at price", at,
    person_action: "Accept or reject variance", trail: [], checks_passed: [],
  };
  await view.render(container, { api: { getJSON: async (url) => {
    assert.equal(url, "/api/autopilot/activity?period=week");
    return { records: [po, invoice], done: [{ action: "po.issue" }], handed: [], invoice_actions: 1, invoice_stops: 1 };
  } } });
  assert.match(output.innerHTML, /This week: 2 actions/);
  assert.equal((output.innerHTML.match(/<table/g) || []).length, 1);
  assert.match(output.innerHTML, /Checks passed.*Contract has room/s);
  assert.match(output.innerHTML, /#\/invoices\/INV%2F2/);
  assert.doesNotMatch(output.innerHTML, /Open invoice/);

  const detail = { hidden: true, innerHTML: "" };
  const row = {
    dataset: { apaRow: "1" }, nextElementSibling: detail, classList: { toggle() {} },
    querySelector: () => ({ setAttribute() {} }),
  };
  const click = (onLink) => bindings.click({ target: {
    closest: (selector) => selector === "a" ? onLink : row,
  } });
  click(true);
  assert.equal(detail.hidden, true);
  click(false);
  assert.match(detail.innerHTML, /Open invoice/);
  click(false);
  assert.equal(detail.innerHTML, "");

  bindings.person({ target: { checked: true } });
  assert.doesNotMatch(output.innerHTML, /PO-1/);
  assert.match(output.innerHTML, /Accept or reject variance/);
  bindings["[data-apa-types]"]("po");
  assert.match(output.innerHTML, /No activity in this view/);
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
