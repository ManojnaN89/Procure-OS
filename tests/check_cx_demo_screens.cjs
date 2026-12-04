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

test("a store opens the scoped delivery page with receipt links and a buyer reminder", async () => {
  const po = {
    id: "PO-1", version: 1, status: "part_received", supplier: "Foundry",
    request_no: "REQ-1", requester: "Sunil", request_at: "2026-11-20",
    rfq_no: "RFQ-1", rfq_sent_at: "2026-11-21", awarded_at: "2026-11-26",
    ship_to_name: "Store", due: "2026-12-15", awaiting_delivery: true, can_receive: true,
    accepted_at: "2026-11-27", acceptor: "Ramesh",
    buyer: { name: "Neha", email: "buyer@test.example" },
    lines: [{ name: "Seal", qty: "60", received_qty: "30", still_due: "30", passed_qty: "30", uom: "pcs", open: true }],
    receipts: [{ id: "GRN-1", at: "2026-12-02", status: "posted", receiver: "Sunil", inspection: "passed",
      inspected_at: "2026-12-03", inspector: "Swati", quantities: [{ received: "30", passed: "30", uom: "pcs" }] }],
    dispatches: [],
  };
  const reads = [];
  const Auth = { can: (...actions) => actions.some((action) => ["grn.create", "request.view"].includes(action)) };
  const PoDeliveryView = load("views/po-delivery-view.js", "PoDeliveryView", {
    Auth, Router: { turn: 1 }, API: { getPurchaseOrder: async (id) => { reads.push(id); return po; } },
    UI: {
      loadStyles() {}, loadingState: () => "", pill: (label) => label, date: (iso) => iso || "",
      backLink: () => "", quantity: (qty, unit) => [qty, unit].filter(Boolean).join(" "),
      documentNumber: (id, { href } = {}) => href ? `<a href="${href}">${id}</a>` : id,
      tabs: (_, tabs) => tabs.map((tab) => tab.label + tab.html).join(""),
    },
    ReceivingView: {
      inboundListHref: () => "#/goods-receipt/inbound",
      receiveHref: (id) => "#/receiving/" + id,
      recordHref: (id) => "#/goods-receipt/receipts/" + id,
    },
    escapeHtml: (value) => String(value ?? "").replaceAll("&", "&amp;"),
    statusBadge: () => "Partly received",
    plural: (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`,
  });
  const orders = load("views/purchase-orders.js", "PurchaseOrdersView", { Auth, PoDeliveryView });
  const root = { isConnected: true };
  await orders.renderDetail(root, "PO-1");

  assert.deepEqual(reads, ["PO-1"]);
  assert.match(root.innerHTML, /You see the delivery view of this order/);
  assert.match(root.innerHTML, /Request.*Approved.*RFQ sent.*Award.*PO sent.*Accepted.*Delivery due.*Received.*Quality/s);
  assert.match(root.innerHTML, /<li class="is-part">/);
  assert.match(root.innerHTML, /Ramesh.*30 of 60 pcs.*Swati/s);
  assert.match(root.innerHTML, /href="#\/requisitions\/REQ-1"/);
  assert.match(root.innerHTML, /href="#\/goods-receipt\/receipts\/GRN-1"/);
  assert.match(root.innerHTML, /href="#\/receiving\/PO-1">Receive/);
  assert.match(root.innerHTML, /mailto:buyer@test\.example\?subject=[^"]+">Ask buyer to send a reminder/);
  assert.doesNotMatch(root.innerHTML, /Terms|Price|Budget|Quotes|href="#\/rfqs/);

  po.rfq_no = null;
  po.can_receive = false;
  await orders.renderDetail(root, "PO-1");
  assert.doesNotMatch(root.innerHTML, /RFQ sent|Award|>Receive<|is-part[^>]*>\s*<span[^>]*>\d/);
});
