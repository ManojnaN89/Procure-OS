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

test("the purchase request shows one RFQ menu, named approval, linked records and five tabs", () => {
  const escape = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;");
  const view = load("views/requisitions.js", "RequisitionsView", {
    Auth: { can: () => true },
    Notifications: { subscribe() {} },
    Router: { context: { menu: {} }, resolve: () => ({}) },
    escapeHtml: escape,
    plural: (n, noun) => n + " " + noun + (n === 1 ? "" : "s"),
    formatQty: (qty) => qty,
    statusBadge: (status) => status,
    UI: {
      loadStyles() {},
      documentNumber: (no, { href }) => href ? '<a href="' + href + '">' + no + '</a>' : no,
      documentPattern: () => /\b(?:PO|RFQ)-[\w-]+/g,
      date: (date) => date || "—",
      dateTime: (date) => date,
      displayText: (value) => value,
      facts: (pairs) => pairs.flat().join(" "),
      money: (value) => value,
      pill: (label) => label,
      recordEmpty: (label) => label,
      recordFigure: (...parts) => parts.join(" "),
      ruleWords: (rule) => rule,
      sentenceCase: (text) => text,
      statusChip: (label) => label,
      tabs: (_, tabs) => tabs.map(({ label, html }) => label + html).join(""),
      unit: (unit) => unit,
      quantity: (qty, unit) => qty + " " + unit,
    },
  });
  view.routeActions = view.forwardBuyPanel = view.pathCards = () => "";
  view.wireApproval = view.wireBuyingActions = view.wireForwardBuy = view.wirePath = () => {};
  const container = { querySelector: () => null, querySelectorAll: () => [] };
  view.drawDetail(container, {
    id: "REQ-1", status: "approved", approved_by: "U23", ship_to_name: "Plant",
    approval: { can_copy: true }, lines: [{ line_no: 1, name: "Bearing", qty: "3", uom: "pcs" }],
    page: {
      origin: { kind: "mrp", label: "MRP run", ref: "MRP-1" },
      approved_by: "Arjun Mehta", approver_role: "Purchase Manager",
      lines: { 1: { route: { kind: "contract", decided: true } } },
      buying: { contract: { lines: 1 }, rfq: { lines: 2 } },
      trail: {
        pos: [{ no: "PO-1", status: "sent", item_lines: [1], supplier_name: "Supplier" }],
        rfqs: [
          { no: "RFQ-1", status: "sent", quotes: 0, suppliers: 2, due_date: "2026-12-09" },
          { no: "RFQ-2", status: "sent", quotes: 1, suppliers: 2, due_date: "2026-12-09" },
        ],
        item_progress: { ordered: 1, received: 1 },
      },
    },
  });
  const html = container.innerHTML;
  assert.equal((html.match(/Open RFQs \(2\)/g) || []).length, 1);
  assert.match(html, /Approved by Arjun Mehta, Manager/);
  assert.doesNotMatch(html, /U23|Enter quotes for/);
  assert.match(html, /href="#\/mrp\/MRP-1"/);
  assert.match(html, /href="#\/purchase-orders\/PO-1"/);
  assert.match(html, /1 RFQ has no quote yet · <a href="#\/rfqs\/RFQ-1"/);
  assert.match(html, /2 RFQs · 1 of 4 quotes in/);
  assert.match(html, /class="is-done"><span class="rec-step-mark" aria-hidden="true">✓/);
  assert.match(html, /class="is-part"><span class="rec-step-mark" aria-hidden="true"><\/span>/);
  assert.match(html, /aria-label="Items".*aria-label="Purchase orders".*aria-label="RFQs".*Approval & budget.*aria-label="History"/s);
});
