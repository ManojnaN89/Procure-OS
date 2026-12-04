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

test("the PO trail shows a late delivery, and adds sourcing steps only for an RFQ", () => {
  const escapeHtml = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;");
  const rupeeDigits = load("badges.js", "rupeeDigits");
  const UI = load("ui-kit.js", "UI", { escapeHtml, rupeeDigits, document: { readyState: "loading", addEventListener() {} } });
  const view = load("views/purchase-orders.js", "PurchaseOrdersView", {
    UI, escapeHtml, Auth: { can: () => true },
    plural: (number, noun) => `${number} ${noun}${number === 1 ? "" : "s"}`,
  });
  const po = {
    id: "PO-1", status: "acknowledged", request_no: "REQ-1", supplier: "Deccan Castings",
    approved_version: 1, sent_at: "2026-11-24", acknowledged_at: "2026-11-25",
    accepted_contact: { name: "Ramesh Patil" }, delivery_due: "2026-12-01", delivery_days_late: 3,
    delivery_progress: { lines: 1, covered: 0, inspection_required: true },
    record: {
      request: { name: "Sunil Pawar", at: "2026-11-24" },
      approved: { name: "Autopilot", at: "2026-11-24" }, sender: "Autopilot",
    },
    can_remind_delivery: true, supplier_contact: { email: "sales@deccan.example" },
  };
  const trail = view.trail(po);
  assert.match(trail, /Ramesh Patil · Deccan Castings/);
  assert.match(trail, /Due 1 Dec<br>3 days late/);
  assert.match(trail, /is-now is-bad/);
  assert.match(trail, /class="rec-step-mark" aria-hidden="true">✓</);
  assert.doesNotMatch(trail, />RFQ<|>Award<|Not needed|class="rec-step-mark" aria-hidden="true">\d/);
  assert.match(view.decisionParts(po, {}).primary, /mailto:[^"]+">Send reminder/);
  assert.equal(view.decisionParts({ ...po, can_remind_delivery: false }, {}).primary, "");

  const rfqTrail = view.trail({
    ...po, rfq_no: "RFQ-2", delivery_days_late: 0,
    receipts: [{ id: "GRN-1", status: "posted", at: "2026-12-01", inspection: "pending" }],
  });
  assert.match(rfqTrail, /href="#\/rfqs\/RFQ-2\?tab=quotes">RFQ/);
  assert.match(rfqTrail, />Award</);
  assert.match(rfqTrail, /is-now is-part/);
  assert.match(UI.recordTrail({ label: "RFQ", steps: [{ name: "Quotes" }], now: 0 }), />1<\/span>/);
});
