const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function load(file, name, globals = {}, prepare = (source) => source) {
  const source = fs.readFileSync(path.join(__dirname, "../ui/js", file), "utf8");
  globals.escapeText ??= escapeText; // badges.js is on every page
  return vm.runInNewContext(prepare(source) + "\n" + name, globals, { filename: file });
}
const escapeText = vm.runInNewContext(`${fs.readFileSync(path.join(__dirname, "../ui/js/badges.js"), "utf8")}\nescapeText`);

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

test("the Autopilot log has a summary on top and one row per action, with Undo only inside the undo window", async () => {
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
    DashKit: { paise: (value) => BigInt(Math.round(Number(value) * 100)), inr: (value) => `Rs ${value / 100n}` },
    document: { querySelector: () => true },
    window: { getSelection: () => "" },
    UI: {
      filterChips: ({ label, items }) => `${label} ${items.find((item) => item.active).label}`,
      bindFilterChips: (node, callback) => { bindings[node.selector] = callback; },
      emptyState: ({ title }) => title,
      loadingState: () => "",
      money: (value) => value,
      wholeMoney: (value) => `Rs ${value}`,
      statStrip: (items) => items.map((item) => `${item.label}=${item.value}`).join(";"),
      displayText: String,
      pill: (text) => `[${text}]`,
      autopilotNote: () => "",
    },
  });
  const at = "2026-12-04T09:12:00+05:30";
  await view.render(container, { api: { getJSON: async (url) => {
    assert.equal(url, "/api/autopilot/activity?period=week");
    return {
      summary: { done_value: "46200.00" },
      done: [{ record: { kind: "po", ref: "PO-1" }, what: "PO issued and sent", at, value: "46200.00",
        reason: "Contract price", passed: ["Contract has room", "Budget available", "Supplier is active"] }],
      handed: [{ record: { kind: "po", ref: "PO-2" }, what: "Issue the PO", at, why: "Above the limit",
        short_reason: "Over Rs 50,000", owner: "Asha Buyer", state: "open" }],
      outgoing: [{ record: { kind: "po", ref: "PO-3", version: 1 }, value: "100.00", expires_at: "2999-01-01T00:00:00Z", can_undo: true }],
    };
  } } });
  assert.match(output.innerHTML, /Done · this week=1;Value done=Rs 46200.00;Stopped for a person=1/);
  assert.match(output.innerHTML, /Why it stopped.*Over Rs 50,000 · 1/s);
  assert.equal((output.innerHTML.match(/<tr data-apa-row/g) || []).length, 3);
  assert.match(output.innerHTML, /3 checks passed.*Contract has room.*Budget available/s);
  assert.match(output.innerHTML, /\[Completed\]/);
  assert.match(output.innerHTML, /\[Stopped for a person\].*Waiting for Asha Buyer/s);
  assert.equal((output.innerHTML.match(/data-apa-undo=/g) || []).length, 1);
  assert.match(output.innerHTML, /#\/purchase-orders\/PO-3/);

  bindings.person({ target: { checked: true } });
  assert.doesNotMatch(output.innerHTML, /PO issued and sent/);
  assert.match(output.innerHTML, /Issue the PO/);
  bindings["[data-apa-types]"]("rfq");
  assert.match(output.innerHTML, /No activity in this view/);
});

test("shared pieces: All is the last tab, Mine shows for a role of two or more, supplier confirmation and the buying trail read in words", () => {
  const document = { readyState: "loading", addEventListener() {} };
  const escapeHtml = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll('"', "&quot;");
  const Auth = { me: { role_peers: { Buyer: 2, Store: 1 } } };
  const UI = load("ui-kit.js", "UI", { document, escapeHtml, Auth, rupeeDigits: new Intl.NumberFormat("en-IN") });
  const labels = (items) => Array.from(UI.allLast(items), (item) => item.label);
  assert.deepEqual(labels([{ key: "all", label: "All" }, { key: "open", label: "Open" }, { key: "late", label: "Late" }]), ["Open", "Late", "All"]);
  const chips = UI.filterChips({ label: "Views", items: ["a", "b", "c", "d", "e", "f"].map((key) => ({ key, label: key.toUpperCase() }))
    .concat([{ key: "all", label: "All" }]) });
  assert.match(chips, /data-filter-key="all"/, "All stays in sight when the rest is folded into More");
  assert.ok(chips.indexOf("suite-chip-overflow") < chips.indexOf('data-filter-key="all"'), "All comes after More");
  assert.match(UI.mineSwitch("Buyer"), /data-mine-switch/);
  assert.equal(UI.mineSwitch("Store"), "", "one person in the role: no switch");
  assert.equal(UI.mineSwitch("Approver"), "");

  const trail = UI.purchaseTrail({ label: "Progress", request: { done: true }, approved: { done: true, autopilot: true }, po: { done: false } });
  assert.deepEqual([...trail.matchAll(/rec-step-name"[^>]*>([^<]+)</g)].map((match) => match[1]), ["Request", "Approved", "PO"]);
  assert.match(trail, /Autopilot/);
  assert.match(trail, /aria-current="step"/);
  assert.doesNotMatch(UI.purchaseTrail({ request: { done: true, part: true } }), /is-part|partly done/, "a finished step is only done");
  assert.match(UI.purchaseTrail({ request: { done: false, part: true } }), /is-now is-part[\s\S]*partly done/);

  const badges = load("badges.js", "({ supplierConfirmation, partialStatus, receivedProgress, FOLLOW_UP })", { escapeHtml });
  const label = (po) => badges.supplierConfirmation(po)?.label ?? null;
  assert.equal(label({ status: "approved" }), null);
  assert.equal(label({ status: "sent" }), "Supplier to confirm");
  assert.equal(label({ status: "acknowledged", acknowledged_at: "2026-12-01" }), "Confirmed");
  assert.equal(label({ status: "sent", supplierStage: { kind: "price", change_status: "proposed" } }), "Change asked");
  assert.equal(label({ status: "sent", supplierStage: { kind: "decline", change_status: "proposed" } }), "Declined");
  assert.equal(badges.partialStatus(40), "Partially received · 40 to come");
  assert.equal(badges.receivedProgress(60, 100, "", 40), "Received 60 of 100 · 40 still to come");
  assert.equal(badges.FOLLOW_UP, "Follow up");
});

test("the production order opens safe purchase status and shows partial progress", () => {
  const auth = { can: (...actions) => actions.some((action) => ["mrp.run", "material.manage"].includes(action)) };
  const escapeHtml = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;");
  const kit = load("ui-kit.js", "UI", { escapeHtml, rupeeDigits: load("badges.js", "rupeeDigits"), document: { readyState: "loading", addEventListener() {} } });
  const UI = Object.assign(Object.create(kit), {
    date: (date) => date || "—", listDate: (date) => date || "—",
    documentNumber: (no, { href } = {}) => href ? `<a href="${href}">${no}</a>` : no,
  });
  const plural = (number, noun) => `${number} ${noun}${number === 1 ? "" : "s"}`;
  const view = load("views/plan-tracker.js", "PlanTrackerView", {
    Auth: auth, plural, UI, OpsKit: load("views/ops-kit.js", "OpsKit", { UI, escapeHtml, FinKit: load("views/fin-kit.js", "FinKit", { UI, escapeHtml }) }),
  });
  assert.equal(view.detailLink("#/purchase-orders/PO-1"), "");
  assert.equal(view.detailLink("#/mrp/MRP-1"), "");
  assert.equal(view.detailLink("#/store-check/SC-1"), "#/store-check/SC-1");
  assert.match(view.purchaseNumber({ plan_no: "MO-1" }, "PO-1", "po"), /plan=MO-1&purchase=PO-1/);
  const trail = view.detailTrail([
    { name: "Imported", done: true, who: "ERP file" },
    { name: "Parts received", progress: [8, 10] },
    { name: "Ready to build" },
  ]);
  assert.match(trail, /fin-trail-card/, "the trail card of the record page");
  assert.match(trail, /class="is-done"[^]*From the ERP/, "the ERP file reads From the ERP");
  assert.match(trail, /class="is-part"[^>]*aria-current="step"/, "8 of 10 parts received: the current step, half done");
  assert.match(trail, /8 of 10 parts/);
  assert.match(trail, /class="is-todo"/);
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

test("the overdue delivery link opens only overdue lines and the receive page shows the same buyer", async () => {
  const nodes = new Map();
  const node = (selector) => {
    if (!nodes.has(selector)) nodes.set(selector, { value: "", addEventListener() {} });
    return nodes.get(selector);
  };
  const orders = [
    { id: "PO-1", buyer: "Neha Kulkarni", lines: [
      { line_no: 1, due: "2026-12-03", still_due: "1", late: true },
      { line_no: 2, due: "2026-12-08", still_due: "1" },
    ] },
    { id: "PO-2", lines: [{ line_no: 1, due: "2026-12-04", still_due: "1" }] },
  ];
  let header;
  const view = load("views/receiving.js", "ReceivingView", {
    businessToday: () => "2026-12-04", businessDate: () => "2026-12-11", escapeHtml: String,
    Master: { recordBack: () => "", name: () => "" }, Router: {},
    OpsKit: { status: (text) => text, headerStatus: (text) => text, trail: () => "", loadStyles() {} },
    plural: (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`,
    Auth: { can: () => true, me: { display_name: "Rahul" } },
    API: { getJSON: async () => orders },
    UI: {
      filterChips: () => "", filterSelect: () => "", bindTable() {}, bindSearch() {}, statusChip() {}, listDate: String, quantity: String,
      recordHeader: (value) => { header = value; throw new Error("header captured"); },
    },
  });
  view.inboundTable = (rows) => Array.from(rows, ({ order, lines }) =>
    [order.id, view.inboundOwner(order), ...lines.map(({ line_no }) => line_no)].join(" ")).join("\n");
  view.paintInbound({ querySelector: node, querySelectorAll: () => [] }, orders, { bucket: "overdue" });
  const row = node("[data-inbound-table]").innerHTML;
  assert.equal(row, "PO-1 Neha Kulkarni 1");
  await assert.rejects(view.openOrder("PO-1", { isConnected: true }), /header captured/);
  assert.ok(row.includes(header.facts.find(([label]) => label === "Buyer")[1]));
});

test("a cancelled order's trail has no current step and the supplier words come from the shared helpers", () => {
  const escapeHtml = String;
  const rupeeDigits = load("badges.js", "rupeeDigits");
  const UI = load("ui-kit.js", "UI", { escapeHtml, rupeeDigits, document: { readyState: "loading", addEventListener() {} } });
  const words = load("badges.js", "({ supplierConfirmation, partialStatus, receivedProgress, SUPPLIER_CONFIRMATION })", { escapeHtml });
  const view = load("views/purchase-orders.js", "PurchaseOrdersView", { UI, escapeHtml, Terms: { plain: (status) => status[0].toUpperCase() + status.slice(1) }, ...words,
    Auth: { can: () => true }, plural: (number, noun) => `${number} ${noun}${number === 1 ? "" : "s"}`, formatQty: String });
  // the order was approved by Autopilot and sent, then cancelled: the trail ends at the red cross with the outcome
  const trail = view.trail({ status: "cancelled", request_no: "REQ-1", approved_version: 1, sent_at: "2026-11-24",
    record: { request: { name: "Sunil Pawar", at: "2026-11-22T11:00:00Z" }, approved: { name: "Autopilot", at: "2026-11-23T04:00:00Z" } } });
  assert.doesNotMatch(trail, /aria-current/);
  assert.deepEqual([...trail.matchAll(/rec-step-name"[^>]*>([^<]+)</g)].map((match) => match[1]), ["Request", "PO approval", "Sent", "Cancelled"],
    "the steps stop at the last one done, then the outcome");
  assert.match(trail, /<li class="is-stop">[^]*Cancelled/, "the red cross is on the outcome");
  assert.match(trail, /ap-star/, "Autopilot approved it: the star");
  assert.deepEqual(Array.from(view.statusWords({ status: "sent" })), ["Supplier to confirm", "waiting"]);
  assert.deepEqual(Array.from(view.statusWords({ status: "acknowledged" })), ["Confirmed", "done"]);
  assert.deepEqual(Array.from(view.statusWords({ status: "sent", supplierStage: { kind: "date", change_status: "proposed" } })), ["Change asked", "blocked"]);
  assert.equal(view.confirmationWords({ status: "approved" }), "Not sent yet");
});

test("admin job schedule uses the last completed run when the worker is idle and expands job names", async () => {
  // w3-admin (12 Dec): the tiles carry the last run in the short form, the table is its own host
  const child = {};
  const host = { isConnected: true, querySelector: () => child };
  const data = {
    running_job_heartbeat: null, last_job_run: "2026-12-04T06:00:00Z", ran_today: 1, failed: 0, waiting: 0, emails_sent_today: 0,
    schedule: [{ kind: "ai_daily_digest", name: "AI daily digest" }, { kind: "autopilot_rfq_close", name: "Close RFQs after their deadline" }],
  };
  const view = load("views/exceptions.js", "ExceptionsView", {
    API: { getJSON: async () => data }, businessToday: () => "2026-12-04", Terms: { plain: String },
    UI: {
      loadingState: () => "", kpiRow: (items) => items.map((item) => item.sub || "").join(" "), tableText: String, bindTable() {},
      listToolbar: () => "", filterChips: () => "", nextStepColumn: () => ({}), nextStep: () => "", statusChip: String,
      bindFilterChips() {}, bindSearch() {}, dataTable: ({ rows }) => rows.map(({ cells }) => cells.kind).join(" "),
    },
  });
  await view.jobSchedule({ querySelector: () => host });
  assert.match(host.innerHTML, /last at 4 Dec, 11:30 am/);
  assert.match(child.innerHTML, /AI daily digest.*Close RFQs after their deadline/);
  data.running_job_heartbeat = "2026-12-04T07:00:00Z";
  await view.jobSchedule({ querySelector: () => host });
  assert.match(host.innerHTML, /worker alive 4 Dec, 12:30 pm/);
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
      nextStepColumn: () => ({ label: "Action" }),
      bindTable: () => {},
    },
  });
  await view.render({ querySelector: () => host }, {});
  assert.equal(host.innerHTML, "Number, Item, Qty, Supplier, Raised, Status, Action");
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
    ItemCostRecipe: { tab: () => null, mount() {} },
    UI: {
      backLink: (href, label) => `<a class="back-link" href="${href}">${label}</a>`,
      bindTable: (_, { onOpen }) => onOpen("PART/1"),
      dataTable: (data) => { table = data; return JSON.stringify(data); },
      tabs: (_, all) => { const tabs = all.filter(Boolean); tabNames = tabs.map(({ label }) => label); return tabs.map(({ html }) => html).join(""); },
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
    WorkViews: { keys: () => roles, active: () => roles[0], labels: { buyer: "", requester: "", finance: "" } },
    document: { getElementById: () => ({ content: { querySelector: () => null } }) },
  });
  const menu = (key) => nav.visibleMenus().find((entry) => entry.key === key);
  assert.equal(menu("purchase-requisitions").inSidebar, false);
  assert.equal(menu("payments").tabs.find((tab) => tab.key === "bank-verification").inSidebar, false);
  roles = ["requester"];
  assert.equal(menu("purchase-requisitions").inSidebar, true);
});

test("Finance's menu is Dashboard, Invoices, Payments, Suppliers, Reconciliation, each one link; others keep their pages", () => {
  const grants = new Set(["invoice.view", "invoice.book", "payment.view", "payment.propose", "tds.confirm", "supplier.verify_bank", "gst.reconcile"]);
  let active = "finance";
  const nav = load("nav.js", "Nav", {
    Auth: { can: (...permissions) => permissions.some((key) => grants.has(key)) },
    WorkViews: { keys: () => ["finance"], active: () => active, labels: { finance: "" } },
    document: { getElementById: () => ({ content: { querySelector: () => null } }) },
  });
  const sidebar = () => nav.visibleMenus().filter((entry) => entry.inSidebar !== false).map((entry) => entry.label + ":" +
    entry.tabs.filter((tab) => tab.inSidebar !== false).length);
  // (the stub's catalog has no permissions, so the administration menus show too: only the work menus are compared)
  assert.equal(sidebar().slice(0, 5).join(" "), "Dashboard:1 Invoices:1 Payments:1 Suppliers:1 Reconciliation:1");
  const payments = nav.visibleMenus().find((entry) => entry.key === "payments");
  assert.equal(payments.tabs[0].key, "payments");
  assert.ok(payments.tabs.slice(1).every((tab) => tab.inSidebar === false) && payments.tabs.some((tab) => tab.key === "due"));
  // Finance may check supplier documents, and still sees one Suppliers item: its own page, not the buying side's
  grants.add("supplier.verify_docs");
  const labels = nav.visibleMenus().filter((entry) => entry.inSidebar !== false).map((entry) => entry.label);
  assert.equal(labels.filter((label) => label === "Suppliers").length, 1);
  assert.ok(!nav.visibleMenus().some((entry) => entry.key === "supplier-management"));
  assert.ok(!labels.includes("Identity and documents"));
  active = "buyer"; // another view of the same person keeps the older pages
  assert.ok(nav.visibleMenus().find((entry) => entry.key === "payments").tabs.filter((tab) => tab.inSidebar !== false).length > 1);
});

test("the approved sidebar groups keep their first page and the moved stock links resolve", () => {
  let roles = ["planner", "storekeeper", "quality"];
  const grants = new Set(["master.view", "grn.inspect", "grn.create", "stock.view", "material.manage", "mrp.run",
    "demand.import", "request.view", "rfq.create", "po.create", "supplier.view", "supplier.propose", "contract.manage"]);
  const Auth = { can: (...permissions) => permissions.some((key) => grants.has(key)) };
  const catalog = fs.readFileSync(path.join(__dirname, "../ui/index.html"), "utf8");
  const { Nav, MOVED_NAV_TABS } = load("nav.js", "({ Nav, MOVED_NAV_TABS })", {
    Auth, WorkViews: { keys: () => roles, active: () => roles[0], labels: Object.fromEntries(
      ["planner", "storekeeper", "quality", "buyer", "purchase_manager"].map((role) => [role, role])) },
    document: { getElementById: () => ({ content: { querySelector: (selector) => {
      const route = selector.split('"')[1];
      const needs = catalog.split('data-route="' + route + '" data-needs="')[1]?.split('"')[0];
      return needs ? { dataset: { needs } } : null;
    } } }) },
  });
  const Router = load("router.js", "Router", { Nav, MOVED_NAV_TABS, Auth, URLSearchParams },
    (source) => source.replace(/  routes: \{[\s\S]*?\n  \},/, '  routes: { "material-requests": {}, inventory: {} },'));
  const menu = (label) => Nav.visible.find((entry) => entry.label === label);
  const labels = (label) => Array.from(menu(label).tabs.filter((tab) => tab.inSidebar !== false), (tab) => tab.label);
  Nav.visible = Nav.visibleMenus();
  assert.deepEqual(labels("Planning"), ["Production orders", "MRP runs", "Shortages", "Demand imports"]);
  assert.deepEqual(labels("Store"), ["Material requests", "Stock checks", "Stock", "Below reorder level", "Batches"]);
  assert.deepEqual(labels("Receiving"), ["Expected deliveries", "Goods receipts", "Returns to supplier"]);
  assert.deepEqual(labels("Quality"), ["To inspect", "On hold", "Inspection history"]);
  assert.deepEqual(labels("Master Data"), ["Items", "Bills of material", "Locations"]);
  assert.ok(Nav.isDisclosure(menu("Planning")));
  assert.ok(!Nav.isDisclosure(menu("Dashboard")));
  assert.equal(Router.resolve("#/material-planning").route, "mrp");
  assert.equal(Router.resolve("#/material-planning/exceptions").route, "exceptions");
  assert.equal(Router.resolve("#/inventory/reorder?location=LOC+1").redirect, "#/material-requests/reorder?location=LOC+1");
  assert.equal(Router.resolve("#/inventory?tab=held").redirect, "#/quality-inspection/holds");
  assert.equal(Router.resolve("#/quality-holds/holds?hold=1").redirect, "#/quality-inspection/holds?hold=1&view=holds");
  roles = ["buyer"];
  Nav.visible = Nav.visibleMenus();
  assert.deepEqual(labels("Purchasing Workbench"), ["Purchase requests", "RFQs & Quotations", "Purchase Orders", "Autopilot activity"]);
  assert.deepEqual(labels("Suppliers"), ["Supplier list", "Contracts"]);
  assert.equal(menu("Master Data"), undefined, "a buyer looks items up through search and links, not the master");
  roles = ["purchase_manager"];
  grants.add("supplier.verify_docs").add("po.approve");
  Nav.visible = Nav.visibleMenus();
  assert.deepEqual(labels("Suppliers"), ["Supplier list", "Identity and documents", "Contracts"]);
  assert.deepEqual(labels("Approvals"), ["Approval inbox", "Autopilot activity"]);
});

test("sidebar group buttons disclose pages and counts stay on the page links", () => {
  const make = (tag) => ({
    tagName: tag.toUpperCase(), dataset: {}, children: [], attrs: {},
    setAttribute(name, value) { this.attrs[name] = value; },
    insertAdjacentHTML(_, html) { this.innerHTML += html; },
    append(...children) { this.children.push(...children); },
    replaceChildren(...children) { this.children = children; },
    querySelector() { return this.children[0]; },
  });
  const host = make("div");
  const nav = load("nav.js", "Nav", {
    Auth: { me: {} }, Router: {}, WorkViews: { active: () => "buyer", keys: () => ["buyer"] },
    window: { location: { hash: "#/dashboard" } }, CSS: { escape: String }, escapeHtml: String,
    document: {
      createElement: make,
      querySelectorAll: () => [],
      getElementById: (id) => id === "navGroups" ? host : host.children[2].children[1],
      querySelector: () => host.children[2].children[0].children[0],
    },
  });
  nav.visibleMenus = () => [
    { key: "dashboard", label: "Dashboard", tabs: [{ key: "dashboard", route: "dashboard" }] },
    { key: "approvals", label: "Approvals", tabs: [
      { key: "decisions", label: "Approval inbox", route: "decisions" },
      { key: "automated-report", label: "Autopilot activity", route: "automated-report" },
      ...Array.from({ length: 7 }, (_, index) => ({ key: `more${index}`, label: `More ${index}`, route: `more${index}` })),
    ] }, // more than 8 pages under one heading: the area keeps its disclosure
  ];
  for (const method of ["initRail", "mountRailToggle", "renderSetupNotice", "syncRail", "reveal", "markTab"]) nav[method] = () => {};
  nav.companyState = async () => {};
  nav.build();
  const [dashboard, label, group] = host.children; // a heading names the group of areas
  assert.equal(label.textContent, "Purchasing");
  const [row, pages] = group.children;
  const [heading] = row.children;
  pages.previousElementSibling = row;
  assert.equal(dashboard.href, "#/dashboard");
  assert.equal(heading.tagName, "BUTTON");
  assert.equal(heading.href, undefined);
  assert.match(pages.innerHTML, /^<a[^>]+href="#\/approvals\/decisions"/);
  heading.onclick();
  assert.equal(pages.hidden, false);
  assert.equal(heading.attrs["aria-expanded"], "true");
  heading.onclick();
  assert.equal(pages.hidden, true);
  nav.railCollapsed = true;
  nav.showFlyout = (sub) => { nav.flyout = sub; };
  group.onpointerenter();
  assert.equal(nav.flyout, pages);
  const badge = {};
  pages.querySelectorAll = () => [{ dataset: { navTab: "decisions" }, querySelector: () => badge }];
  nav.setCounts("approvals", { decisions: 3 });
  assert.equal(badge.textContent, 3);
  assert.doesNotMatch(heading.innerHTML, /nav-count/);
});

test("a heading with up to 8 pages lists them flat, one item per page with its own label", () => {
  const make = (tag) => ({ tagName: tag.toUpperCase(), dataset: {}, children: [], innerHTML: "", setAttribute() {} });
  const nav = load("nav.js", "Nav", { Auth: { me: {} }, Router: {}, CSS: { escape: String }, escapeHtml: String,
    document: { createElement: make } });
  nav.href = (area, tab) => `#/${area}/${tab.key}`;
  const menu = { key: "purchasing-workbench", icon: "briefcase", tabs: [
    { key: "requisitions", label: "Purchase requests", navLabel: "Requisitions", icon: "file-text" },
    { key: "rfqs", label: "RFQs & Quotations", navLabel: "Sourcing (RFQs)" },
  ] };
  const items = nav.areaItem(menu, true);
  assert.equal(items.length, 2);
  assert.equal(items[0].dataset.route, "purchasing-workbench");
  assert.equal(items[1].dataset.route, undefined);
  assert.equal(items[1].dataset.navArea, "purchasing-workbench");
  assert.match(items[1].innerHTML, /Sourcing \(RFQs\)/);
  assert.match(items[0].innerHTML, /ti-file-text/);
  assert.equal(items[1].href, "#/purchasing-workbench/rfqs");
});

test("RFQ scores, standard cost and supplier actions use the quoted data", () => {
  const document = { readyState: "loading", addEventListener() {} };
  const escapeHtml = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll('"', "&quot;");
  const formatQty = (value) => String(Number(value));
  const UI = load("ui-kit.js", "UI", { document, escapeHtml, formatQty, rupeeDigits: new Intl.NumberFormat("en-IN") });
  UI.loadStyles = () => {};
  UI.money = (value) => "₹" + Number(value).toLocaleString("en-IN");
  UI.documentText = escapeHtml;
  const globals = { UI, document, escapeHtml, formatQty, plural: (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`,
    Auth: { can: () => true },
    DashKit: { paise: (value) => BigInt(value.replace(".", "")) }, Why: { vendor: () => [] } };
  const view = load("views/rfqs.js", "RfqsView", globals, (source) => source.split("const rfqComparisonReady")[0]);
  const { install, standardCostFigure } = load("views/rfq-compare.js", "({ install, standardCostFigure })",
    { ...globals, RfqsView: view }, (source) => source.replace(/^import .*$/gm, "").replace(/^export (async )?function/gm, "$1function"));
  install(view);
  const line = { rfq_line_no: 1, name: "Seal", qty: "100", uom: "pcs", recommended: "S1",
    explanation: { method: "weighted", reasons: [], trial: { weights: { price: "50.0", delivery: "30", quality: "15", payment_terms: "5" } },
      offers: [{ quote: "Q-1", vendor_score: "78" }] },
    offers: [{ quote_no: "Q-1", supplier_code: "S1", net_price: "326", score: "81", compliant: true, counts: true }],
  };
  const rfq = { id: "RFQ-1", due_date: "2026-12-09", status: "sent", lines: [line],
    suppliers: [{ code: "S1", name: "Supplier 1", display_state: "Quoted" }],
    prospects_to_invite: [{ code: "S2", name: "Supplier 2" }],
    comparison: { lines: [line], suppliers: [{ code: "S1", quote_no: "Q-1" }], quotes_received: 1 } };
  view.offerTiming = () => ({ text: "On time", offset: 0 });
  const weighted = view.comparisonLines(rfq);
  assert.match(weighted, /Vendor<br>score.*tabindex="0"/s);
  assert.match(weighted, /delivery 40%, price 40%, quality 20%/);
  assert.match(weighted, /78\/100.*81\/100/s);
  assert.match(weighted, /Ranked on weighted score: price 50, delivery 30, quality 15, payment terms 5/);
  assert.match(weighted, /colspan="9".*Price vs standard cost.*tabindex="0"/s);
  assert.match(view.selectionSummary(rfq), /Vendor score and price vs standard/);
  const figure = standardCostFigure([[1, "Q-1", "100"]], {
    1: { "Q-1": { ppv: { actual: "326", standard: "318", amount: "800.00" } } },
  });
  assert.equal(figure, "₹32,600 vs ₹31,800 · ₹800 (2.5%) above");
  line.explanation.method = "total_cost";
  const cost = view.comparisonLines(rfq);
  assert.doesNotMatch(cost, /Weighted<br>|81\/100/);
  assert.match(cost, /colspan="8".*Ranked on lowest total cost among qualifying quotes/s);
  const strip = (source) => source.replace(/^import .*$/gm, "").replace(/^export (async function|function|const)/gm, "$1");
  const kit = load("views/rfq-kit.js", "({ esc, money })", globals, strip);
  load("views/rfq-suppliers.js", "({ install })", { ...globals, ...kit, write: () => {} }, strip).install(view);
  const suppliers = view.suppliersCard(rfq);
  assert.match(suppliers, /<h2>Suppliers asked/);
  assert.match(suppliers, /aria-label="Action".*>RFQ PDF<.*>Letter<.*>Quote</s);
  assert.match(suppliers, /data-column="reminded" data-label="Reminded"[^>]*><span class="cell-muted">—<\/span><\/td>/);
  assert.match(suppliers, /data-rfq-action="add-supplier">Add supplier</, "a new supplier of the category is added from the picker");
  assert.doesNotMatch(suppliers, /Change date/, "extending the deadline is under More, not in this table");
  assert.match(suppliers, /Quote form \(Excel\)/);
  assert.doesNotMatch(suppliers, /Invitation details|Sent letter/);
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

test("a store opens the delivery page: the standard header with Receive, the trail, receipt links and the reminder under More", async () => {
  const po = {
    delivery_view: true, id: "PO-1", version: 1, status: "part_received", supplier: "Foundry",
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
  const escape = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
  const kit = load("ui-kit.js", "UI", { escapeHtml: escape, rupeeDigits: load("badges.js", "rupeeDigits"), document: { readyState: "loading", addEventListener() {} } });
  const UI = Object.assign(Object.create(kit), {
    loadStyles() {}, loadingState: () => "", listDate: (iso) => iso || "", backLink: () => "",
    quantity: (qty, unit) => [qty, unit].filter(Boolean).join(" "),
    documentNumber: (id, { href } = {}) => href ? `<a href="${href}">${id}</a>` : id,
    tabs: (_, tabs) => tabs.map((tab) => tab.label + tab.html).join(""),
  });
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const OpsKit = load("views/ops-kit.js", "OpsKit", { UI, escapeHtml: escape });
  const globals = {
    Auth, Router: { turn: 1 }, API: { getPurchaseOrder: async (id) => { reads.push(id); return po; } }, UI, OpsKit,
    ReceivingView: {
      inboundListHref: () => "#/goods-receipt/inbound",
      receiveHref: (id) => "#/receiving/" + id,
      recordHref: (id) => "#/goods-receipt/receipts/" + id,
    },
    escapeHtml: escape, plural,
  };
  const PoDeliveryView = load("views/po-delivery-view.js", "PoDeliveryView", globals);
  const orders = load("views/purchase-orders.js", "PurchaseOrdersView", { ...globals, PoDeliveryView });
  const root = { isConnected: true };
  await orders.renderDetail(root, "PO-1");

  assert.deepEqual(reads, ["PO-1"]);
  assert.doesNotMatch(root.innerHTML, /You see the delivery view/); // no explanatory line
  assert.match(root.innerHTML, /<header class="rec-std-head">/);
  assert.match(root.innerHTML, /rec-std-status"><span[^>]*class="pill[^"]*"[^>]*>Partly received</);
  assert.match(root.innerHTML, /rec-train-compact/);
  assert.match(root.innerHTML, /Request.*Approved.*RFQ.*Award.*PO sent.*Supplier confirmed.*Delivery.*Quality check/s);
  assert.match(root.innerHTML, /<li class="is-now is-part"/);
  assert.match(root.innerHTML, /Ramesh.*30 of 60 pcs/s);
  assert.match(root.innerHTML, /<th>Status<\/th>/);
  assert.match(root.innerHTML, /href="#\/requisitions\/REQ-1"/);
  assert.match(root.innerHTML, /href="#\/goods-receipt\/receipts\/GRN-1"/);
  assert.match(root.innerHTML, /class="btn btn-sm btn-next" href="#\/receiving\/PO-1">Receive/);
  assert.match(root.innerHTML, /suite-overflow-body"><a class="btn btn-sm" href="mailto:buyer@test\.example\?subject=[^"]+"><i class="ti ti-mail"[^>]*><\/i>Ask buyer to send a reminder/);
  assert.doesNotMatch(root.innerHTML, /Terms|Price|Budget|Quotes|href="#\/rfqs/);

  po.rfq_no = null;
  po.can_receive = false;
  await orders.renderDetail(root, "PO-1");
  assert.doesNotMatch(root.innerHTML, /rec-step-name">RFQ|Award|>Receive<|is-part[^>]*>\s*<span[^>]*>\d/);
});

function requestPageView() {
  const escape = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;");
  const kit = load("ui-kit.js", "UI", { escapeHtml: escape, rupeeDigits: load("badges.js", "rupeeDigits"), document: { readyState: "loading", addEventListener() {} } });
  const view = load("views/requisitions.js", "RequisitionsView", {
    Auth: { can: () => true },
    Notifications: { subscribe() {} },
    Router: { context: { menu: {} }, resolve: () => ({}) },
    escapeHtml: escape,
    plural: (n, noun) => n + " " + noun + (n === 1 ? "" : "s"),
    formatQty: (qty) => qty,
    statusBadge: (status) => status,
    businessToday: () => "2026-12-04",
    // the tab bodies have their own module; this check is about the page frame around them
    RequisitionTabs: { items: () => "[items]", history: () => "[history]", wireItems() {}, nextStep: () => null },
    TrackerTab: { tab: () => ({ key: "tracker", label: "Tracker", html: "[tracker]" }), mount() {} },
    // the real kit (record header, Next step, money), with the simple stand-ins below
    UI: Object.assign(Object.create(kit), {
      loadStyles() {},
      documentNumber: (no, { href } = {}) => href ? '<a href="' + href + '">' + no + '</a>' : no,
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
    }),
  });
  view.routeActions = view.forwardBuyPanel = view.pathCards = () => "";
  view.wireApproval = view.wireBuyingActions = view.wireForwardBuy = view.wirePath = () => {};
  return view;
}

test("the purchase request page: the standard header with one next step and More, linked records, the tabs Items, Tracker, History and no Approval tab", () => {
  const view = requestPageView();
  const container = { querySelector: () => null, querySelectorAll: () => [] };
  view.drawDetail(container, {
    id: "REQ-1", status: "approved", approved_by: "U23", ship_to_name: "Plant", mine: true, amount: "13876.80", title: "Bearing",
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
  assert.doesNotMatch(html, /Open RFQs|U23|Enter quotes for/, "no button that only opens a page");
  assert.match(html, /<header class="rec-std-head">/);
  assert.equal((html.match(/REQ-1/g) || []).length, 1, "the number once");
  assert.match(html, /<span class="rec-std-value"><span class="list-money" data-money-paise>13876.80<\/span>/, "the value once, as money");
  assert.deepEqual([...html.matchAll(/<dt>([^<]+)<\/dt>/g)].map((m) => m[1]), ["Requester", "Department", "Deliver to", "Due", "Source"]);
  assert.match(html, /<dt>Source<\/dt><dd>MRP run MRP-1<\/dd>/);
  // one primary: the RFQs are out and not ready to award, so the buyer reminds the suppliers; it ends the trail card's status line
  assert.doesNotMatch(html, /btn-next/);
  const header = html.slice(html.indexOf("<header"), html.indexOf("</header>"));
  assert.doesNotMatch(header, /rec-train|btn-primary|data-record-step/, "the header holds neither the trail nor the button");
  const card = html.slice(html.indexOf('id="reqTrail"'), html.indexOf("</section>", html.indexOf('id="reqTrail"')));
  assert.equal((card.match(/btn-primary/g) || []).length, 1, "the one primary button is in the trail card");
  assert.match(card, /^id="reqTrail"[^>]*>\s*<section class="card fin-trail-card">\s*<ol class="rec-train rec-train-plain"/);
  assert.doesNotMatch(html, /rec-train-compact|rec-std-trail/, "the old one-line trail is gone");
  assert.match(card, /<div class="fin-status-line"><p>[^]*<\/p><button type="button" class="btn btn-primary" data-record-step="remind-suppliers" data-rfqs="RFQ-1 RFQ-2"[^>]*>Remind<\/button><\/div>/);
  assert.match(html, /<summary class="btn btn-sm">More[\s\S]*Copy request[\s\S]*Download PDF/);
  assert.match(html, /href="#\/purchase-orders\/PO-1"/);
  assert.match(html, /1 of 4 quotes/);
  assert.match(html, /class="is-done">\s*<span class="rec-step-mark" aria-hidden="true"><\/span><a class="rec-step-name"/);
  assert.match(html, /class="is-part" aria-current="step">\s*<span class="rec-step-mark" aria-hidden="true"><\/span><span class="rec-step-name">RFQ/);
  assert.match(html, /Items\[items\]Tracker\[tracker\]History\[history\]/);
  assert.doesNotMatch(html, /Sourcing|Approval &(?:amp;)? budget|\[approval\]/, "the approval is a Tracker step and History rows, no tab");
});

test("the request header says the status word the server gave, for every state", () => {
  const view = requestPageView();
  const header = (status, word, rfqs = []) => {
    const container = { querySelector: () => null, querySelectorAll: () => [] };
    view.drawDetail(container, { id: "REQ-1", status, status_word: word, approval: {}, lines: [], page: { lines: {}, buying: {}, trail: { pos: [], rfqs, item_progress: {} } } });
    return container.innerHTML.slice(0, container.innerHTML.indexOf("rec-std-facts"));
  };
  assert.match(header("approved", "Being bought", [{ no: "RFQ-1", status: "sent", quotes: 0, suppliers: 2 }]), /Being bought/);
  assert.match(header("approved", "Approved"), /Approved/);
  assert.match(header("pending", "Waiting for approval"), /Waiting for approval/);
  assert.match(header("closed", "Closed"), /Closed/);
  assert.match(header("part_received", "Part received"), /Part received/);
});

test("a step of the request trail whose count is complete is ticked, never half-filled; a part count only shows before that", () => {
  const view = requestPageView();
  const steps = (page, status = "approved") => {
    const container = { querySelector: () => null, querySelectorAll: () => [] };
    view.drawDetail(container, {
      id: "REQ-1", status, approved_by: "U23", ship_to_name: "Plant", approval: {}, invoicing: page.invoicing,
      lines: [1, 2].map((line_no) => ({ line_no, name: "Bearing", qty: "3", uom: "pcs" })),
      page: { lines: {}, buying: {}, approved_by: "Arjun Mehta", trail: page.trail },
    });
    const html = container.innerHTML.slice(container.innerHTML.indexOf('id="reqTrail"'));
    return Object.fromEntries([...html.matchAll(/<li class="is-(\w+)"[^>]*>[\s\S]*?rec-step-name"[^>]*>([^<]+)</g)].map((match) => [match[2], match[1]]));
  };
  const pos = (n) => Array.from({ length: n }, (_, i) => ({ no: `PO-${i}`, status: "closed", item_lines: [1, 2] }));
  const awarded = [{ no: "RFQ-1", status: "awarded", quotes: 3, suppliers: 3 }, { no: "RFQ-2", status: "awarded", quotes: 2, suppliers: 3 }];
  const done = (n, of) => ({ pos: of, entered: n, paid: n });

  // n of n: every step after the approval is done, none half-filled
  const full = steps({ trail: { pos: pos(4), rfqs: awarded, item_progress: { ordered: 2, received: 2, part_received: 0 } }, invoicing: done(4, 4) });
  assert.deepEqual(full, { Request: "done", Approval: "done", RFQ: "done", "POs (4)": "done", Delivery: "done", Invoice: "done", Payment: "done" });
  // n-1 of n: a step short of its count is half filled (the part state replaces the ring), the later ones with a count are too
  const near = steps({ trail: { pos: pos(4), rfqs: awarded, item_progress: { ordered: 2, received: 2, part_received: 0 } }, invoicing: done(3, 4) });
  assert.equal(near.Invoice, "part");
  assert.equal(near.Payment, "part");
  assert.equal(near.Delivery, "done");
  // 0 of n: nothing entered, so nothing is partial
  const none = steps({ trail: { pos: pos(4), rfqs: awarded, item_progress: { ordered: 2, received: 2, part_received: 0 } }, invoicing: done(0, 4) });
  assert.equal(none.Invoice, "now");
  assert.equal(none.Payment, "todo");
  // goods: 1 of 2 items received is partial, a part-received line keeps the step open
  assert.equal(steps({ trail: { pos: pos(1), rfqs: [], item_progress: { ordered: 2, received: 1, part_received: 0 } }, invoicing: done(0, 1) }).Delivery, "part");
  assert.equal(steps({ trail: { pos: pos(1), rfqs: [], item_progress: { ordered: 2, received: 2, part_received: 1 } }, invoicing: done(0, 1) }).Delivery, "part");
  // a contract order and no RFQ: no RFQ step at all, the order step is done
  const contract = steps({ trail: { pos: pos(1), rfqs: [], item_progress: { ordered: 2, received: 2, part_received: 0 } }, invoicing: done(1, 1) });
  assert.equal(contract.RFQ, undefined);
  assert.equal(contract.PO, "done");
  // still waiting for quotes: the RFQ step is current and partial once a quote is in, the steps after it are to come
  const waiting = steps({ trail: { pos: [], rfqs: [{ no: "RFQ-1", status: "sent", quotes: 1, suppliers: 3 }], item_progress: {} }, invoicing: { pos: 0, entered: 0, paid: 0 } });
  assert.deepEqual([waiting.RFQ, waiting.PO], ["part", "todo"]);
  const noQuotes = steps({ trail: { pos: [], rfqs: [{ no: "RFQ-1", status: "sent", quotes: 0, suppliers: 3 }], item_progress: {} }, invoicing: { pos: 0, entered: 0, paid: 0 } });
  assert.equal(noQuotes.RFQ, "now");
});

test("the PO trail shows a late delivery, and adds sourcing steps only for an RFQ", () => {
  const escapeHtml = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;");
  const rupeeDigits = load("badges.js", "rupeeDigits");
  const UI = load("ui-kit.js", "UI", { escapeHtml, rupeeDigits, document: { readyState: "loading", addEventListener() {} } });
  const words = load("badges.js", "({ supplierConfirmation, partialStatus, receivedProgress, SUPPLIER_CONFIRMATION })", { escapeHtml });
  const view = load("views/purchase-orders.js", "PurchaseOrdersView", {
    UI, escapeHtml, Auth: { can: () => true }, FOLLOW_UP: "Follow up", Terms: { plain: String }, ...words,
    plural: (number, noun) => `${number} ${noun}${number === 1 ? "" : "s"}`,
  });
  const po = {
    id: "PO-1", status: "acknowledged", request_no: "REQ-1", supplier: "Deccan Castings",
    approved_version: 1, sent_at: "2026-11-24", acknowledged_at: "2026-11-25",
    accepted_contact: { name: "Ramesh Patil" }, delivery_due: "2026-12-01", delivery_days_late: 3,
    delivery_progress: { lines: 1, covered: 0, inspection_required: true },
    record: {
      request: { name: "Sunil Pawar", at: "2026-11-24" },
      request_approval: { kind: "automatic", at: "2026-11-24" }, sender: "Autopilot",
    },
    can_remind_delivery: true, supplier_contact: { email: "sales@deccan.example" },
  };
  const trail = view.trail(po);
  const names = (html) => [...html.matchAll(/rec-step-name"[^>]*>([^<]+)</g)].map((match) => match[1]);
  assert.deepEqual(names(trail), ["Request", "PO approval", "Sent", "Confirmation", "Delivery", "Quality", "Invoice", "Payment"], "no RFQ step on a contract buy");
  assert.match(trail, /3 days late<\/span>/);  // the step is short; the hover and the status line say "working days" (the server counts them, w4)
  assert.match(trail, /title="3 working days late"/);
  assert.match(trail, /<li class="is-late" aria-current="step">[^]*Delivery/, "the late delivery is the red step");
  assert.match(trail, /class="is-done">/);
  assert.doesNotMatch(trail, /Not needed|class="rec-step-mark" aria-hidden="true">\d/);
  assert.match(view.decisionParts(po, {}).primary, /id="poRemind"[^>]*>.*Follow up/s);
  assert.equal(view.decisionParts({ ...po, can_remind_delivery: false }, {}).primary, "");

  const rfqTrail = view.trail({
    ...po, rfq_no: "RFQ-2", delivery_days_late: 0,
    receipts: [{ id: "GRN-1", status: "posted", at: "2026-12-01", inspection: "pending" }],
  });
  assert.match(rfqTrail, /href="#\/rfqs\/RFQ-2\?tab=quotes">RFQ/);
  assert.match(rfqTrail, /<li class="is-part" aria-current="step">[^]*Delivery/);
  assert.match(UI.recordTrail({ label: "RFQ", steps: [{ name: "Quotes" }], now: 0 }), />1<\/span>/);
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
  const body = { ...makeElement(), innerHTML: "" };
  const plant = makeElement();
  const order = makeElement();
  const search = makeElement();
  const exportButton = makeElement();
  const selectors = {
    '[data-sh-filter="plant"]': plant, '[data-sh-filter="order"]': order,
    "[data-sh-search]": search, "[data-sh-total]": {}, "[data-sh-table]": body,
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
  view.table = (rows, empty) => rows.map((row) => row.item_code).join("") || empty;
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


test("PO and RFQ PDF downloads keep the server's document filename", async () => {
  const saved = [];
  const api = load("api.js", "API", {
    document: { createElement: () => ({ click() { saved.push(this.download); } }) },
    URL: { createObjectURL: () => "blob:temporary", revokeObjectURL() {} },
    setTimeout: (callback) => callback(),
  });
  for (const filename of ["PO-CKN-2627-00042.pdf", "RFQ-2627-00006-S1.pdf"]) {
    await api.downloadResponse({
      headers: { get: () => `inline; filename="${filename}"` },
      blob: async () => ({}),
    }, "document.pdf");
  }
  assert.deepEqual(saved, ["PO-CKN-2627-00042.pdf", "RFQ-2627-00006-S1.pdf"]);
});

test("the approval inbox shows the budget change amount and reviews a stock check like any other decision", () => {
  const rows = [
    { type: "budget_change", type_label: "Budget change", doc_no: "Proposal 4", what: "Packing", value: "1000.00", waiting: 0, href: "#/decision/budget_change/4" },
    { type: "stock_check", type_label: "Stock check", doc_no: "SC-1", what: "2 lines, 1 short", requested_by: "Store team", value: null, waiting: 2,
      bulk: true, href: "#/decision/stock_check/SC-1" },
  ];
  const table = load("views/approvals-inbox.js", "ApprovalsInbox", {
    UI: { dataTable: ({ rows: list }) => JSON.stringify(list), listMoney: (value) => `₹${value}`, documentNumber: String, tableText: String,
      nextStepColumn: () => ({ key: "actions" }), nextStep: (verb, { href }) => `${verb} ${href}`, bulkBar: () => "" },
    escapeHtml: String, plural: (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}`, ApprovalsFeed: { rows },
  }).tableFor("all");
  const [budgetRow, checkRow] = JSON.parse(table);
  assert.equal(budgetRow.cells.value, "₹1000.00");
  assert.equal(checkRow.cells.value, '<span class="cell-muted">—</span>');
  assert.equal(checkRow.cells.actions, "Review #/decision/stock_check/SC-1");
  assert.equal(budgetRow.cells.actions, "Review #/decision/budget_change/4");
});

test("the budget watch list displays the cost-centre owner and what to review", async () => {
  const box = { isConnected: true };
  const view = load("views/control-tower.js", "ControlTowerView", {
    URLSearchParams, UI: { loadingState: () => "", money: String },
    API: { getJSON: async () => ({ rows: [{ name: "Trial pump tooling", centre: true, owner: "Rahul",
      used: "950", budget: "1000", percent: "95.00" }] }) },
    DashKit: { workList: ({ rows }) => rows },
  });
  await view.renderBoardList({ querySelector: () => box }, { watch: "true" });
  const [row] = box.innerHTML;
  assert.equal(row.owner, "Rahul");
  assert.equal(row.showOwner, true);
  assert.match(row.reason, /Review commitments and spending/);
});

test("held stock rows and invoice drafts show the responsible person or role", () => {
  const UI = { dataTable: ({ rows }) => rows.map(({ cells }) => cells.owner + " " + cells.actions).join(" "),
    recordButton: String, tableText: String, date: String, statusChip: String, money: String, nextStepColumn: () => ({}),
    nextStep: (verb, { title }) => `[${verb}: ${title}]` };
  const holds = load("views/returns.js", "ReturnsView", {
    UI, escapeHtml: String, Auth: { can: () => false }, Master: { name: String, qty: String },
    ReceivingView: { QUALITY: {} }, OpsKit: { status: String },
  });
  holds.holdsRows = [
    { id: 1, owner: "Rahul", quality: "quarantine", item_name: "Seal" },
    { id: 2, source: "excess", quality: "quarantine", item_name: "Bearing" },
  ];
  assert.match(holds.holdsPanel({}), /Rahul \[View: Rahul: Release the stock or block it\]/);
  assert.match(holds.holdsPanel({}), /Buyer \[View: Buyer: Decide whether to accept or return the excess goods\]/);

});

test("MSME deadline rows show who reviews overdue invoices and who schedules payments", () => {
  const view = load("views/reconciliation.js", "ReconciliationView", {
    Nav: { menus: [{ key: "reconciliation", tabs: [] }] }, document: { addEventListener() {} },
  });
  assert.equal(view.msmeHandoff({ days_late: 2 }).owner, "Finance");
  assert.equal(view.msmeHandoff({ days_late: 2 }).nextStep, "Review the overdue invoice");
  assert.equal(view.msmeHandoff({ days_late: 0 }).nextStep, "Schedule payment by the deadline");
});

test("the answer tab shows how long an unconfirmed order has waited, in place of a status chip", () => {
  const view = load("views/purchase-orders.js", "PurchaseOrdersView", {
    Terms: { plain: String }, Auth: { can: () => false }, plural: (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}`,
    ...load("badges.js", "({ supplierConfirmation, partialStatus, receivedProgress, SUPPLIER_CONFIRMATION })", { escapeHtml: String }),
    UI: { tableText: String, date: String, statusChip: (label) => `chip:${label}` },
  });
  const row = { id: "PO-1", status: "sent", sent_at: "2026-12-01", answer: { days_waiting: 3 } };
  assert.equal(view.statusCell(row, "answer"), "Sent 3 days ago");
  assert.equal(view.statusCell(row, "open"), "chip:Supplier to confirm");
  assert.equal(view.statusCell({ id: "PO-2", status: "sent", answer: { change: true } }, "open"), "chip:Change asked");
});

test("buyer and supplier show the same cutoff wording and receipts show IST posting time", () => {
  const escapeHtml = String;
  const rupeeDigits = load("badges.js", "rupeeDigits");
  const UI = load("ui-kit.js", "UI", { escapeHtml, rupeeDigits, document: { readyState: "loading", addEventListener() {} } });
  const cutoff = "2026-12-11T18:30:00Z";
  const due = /Quotes due by 11 Dec 2026, 11:59 pm IST/;
  const buyer = load("views/rfqs.js", "RfqsView", { UI, Auth: { can: () => false } },
    (source) => source.split("const rfqComparisonReady")[0]);
  assert.match(buyer.extendCard({ due_date: "2026-12-11", quote_cutoff_at: cutoff }), due);
  const supplier = load("portal/rfqs.js", "PortalRFQs", {
    UI, escapeHtml, plural: () => "1 item", PortalUI: { days: (n) => `${n} working days` },
  });
  assert.match(supplier.status({ state: "to_quote", days_left: 2 }), /Closes in 2 working days/);
  assert.match(UI.quoteDeadline(cutoff), due);
  assert.match(UI.dateTime("2026-12-11T07:17:00Z", { zone: true }), /11 Dec 2026.*12:47 pm IST/);
});

test("supplier entry selects an exact name or code, clears ambiguity, and still accepts a clicked result", () => {
  const node = () => ({
    value: "", hidden: false, labels: [], dataset: {}, listeners: {}, attributes: {},
    append() {}, addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); },
    setAttribute(name, value) { this.attributes[name] = value; },
    removeAttribute(name) { delete this.attributes[name]; },
    setCustomValidity(message) { this.validationMessage = message; },
    dispatchEvent(event) { this.listeners[event.type]?.forEach((fn) => fn(event)); },
  });
  const input = node(), list = node();
  const document = { readyState: "loading", activeElement: input, addEventListener() {},
    createElement: (tag) => tag === "ul" ? list : tag === "input" ? input : node() };
  const UI = load("ui-kit.js", "UI", { document, rupeeDigits: String, escapeHtml: String });
  const finance = load("views/invoices.js", "FinanceDisplay", { document, UI, Event });
  const select = { ...node(), id: "supplier", closest: () => null, after() {}, options: [
    { value: "A1", text: "Apex" }, { value: "S1", text: "Seal Supply" }, { value: "S2", text: "Seal Supply" },
  ] };
  const changes = [];
  select.addEventListener("change", () => changes.push(select.value));
  finance.picker(select);
  const type = (value) => { input.value = value; input.dispatchEvent(new Event("input")); };

  type(" apex ");
  assert.equal(select.value, "A1");
  assert.equal(list.hidden, true);
  type("Seal Supply");
  assert.equal(select.value, "");
  assert.equal(list.hidden, false);
  assert.match(input.validationMessage, /Choose a supplier/);
  assert.match(list.innerHTML, /S1.*S2/s);
  list.listeners.click[0]({ target: { closest: () => ({ dataset: { choice: "1" } }) } });
  assert.equal(select.value, "S2");
  assert.equal(list.hidden, true);
  type("s1");
  assert.equal(input.value, "Seal Supply · S1");
  assert.deepEqual(changes, ["A1", "", "S2", "S1"]);
});

test("one Approve order click opens Confirm and automatic dispatch excludes human-approved orders from Autopilot", async () => {
  const fields = new Map();
  let posts = 0;
  const root = { querySelector: (name) => {
    if (!fields.has(name)) fields.set(name, {
      value: "", focus() {}, addEventListener() {}, removeAttribute() {}, querySelectorAll: () => [],
      classList: { toggle() {} }, showModal() { this.open = true; }, close() { this.open = false; },
    });
    return fields.get(name);
  } };
  const UI = { money: String, moreItem: (label, { id }) => `<button type="button" class="btn btn-sm" id="${id}">${label}</button>` };
  const decisions = load("views/decisions.js", "DecisionsView", {
    UI, API: { postJSON: async () => { posts++; return { ok: true, data: { status: "approved" } }; } },
  });
  const view = load("views/purchase-orders.js", "PurchaseOrdersView", { UI, DecisionsView: decisions, escapeHtml: String, Auth: { can: () => false } });
  const po = { id: "PO-1", supplier: "Seal Supply", total: "1180", approval: { can_act: true } };
  assert.match(view.decisionParts(po, {}).primary, /id="poApprove".*Approve</s);
  assert.match(view.decisionParts(po, {}).fields, /id="poDecisionDialog".*Cancel/s);
  const find = (name) => root.querySelector("#po" + name);
  decisions.wireOrderDecision(root, po, "po", async () => {});
  find("Approve").onclick({ currentTarget: find("Approve") });
  assert.equal(find("DecisionDialog").open, true);
  assert.equal(find("DecisionSubmit").textContent, "Confirm");
  assert.equal(posts, 0);
  find("DecisionCancel").onclick();
  assert.equal(find("DecisionDialog").open, false);
  find("Approve").onclick({ currentTarget: find("Approve") });
  await find("Decision").onsubmit({ preventDefault() {} });
  assert.equal(posts, 1);

  const sending = { status: "approved", sending: true, can_send: true };
  assert.doesNotMatch(view.decisionParts(sending, {}).primary, /id="poSend"/);
});

test("Apex screen text shows readable quantities, units, dates and store check rules", () => {
  const formatQty = load("badges.js", "formatQty");
  const UI = load("ui-kit.js", "UI", {
    formatQty, tidyMoney: String, rupeeDigits: load("badges.js", "rupeeDigits"), document: { readyState: "loading", addEventListener() {} },
    businessToday: () => "2026-12-04", AppConfig: { currencyLocale: "en-IN" },
    ruleName: load("badges.js", "ruleName", { AppConfig: {}, Intl, UI: {}, document: {} }),
  });
  assert.equal(UI.displayText("8.0000 NOS held; line 1 by 6.0000; Rs 7 per KGS"),
    "8 pcs held; line 1 by 6; Rs 7 per kg");
  assert.equal(UI.displayText("50 NOS needed by 2026-12-05"), `50 pcs needed by ${UI.date("2026-12-05")}`);
  assert.equal(UI.ruleWords("stock check v2 (D-5)"), "Store check rule, version 2");
});

test("The Apex home board uses a short location count in the header", async () => {
  const host = { dataset: {}, isConnected: true, addEventListener() {}, querySelector: (selector) => selector === "[data-shown]" ? null : { remove() {} } };
  const view = load("views/home-board.js", "HomeBoard", {
    escapeHtml: String,
    plural: load("badges.js", "plural"),
    document: { createElement: () => host },
    Auth: { can: () => false },
    UI: { loadStyles() {}, loadingState: () => "", displayText: String, kpiRow: () => "" },
    API: { getJSON: async () => ({
      as_of: "2026-12-04",
      places: ["Chakan plant", "Plant 2, Sanand (Ahmedabad)"],
      headline: "Operations", kpis: [], recommendations: [], queue: [], charts: [],
    }) },
  });
  await view.render({ replaceChildren() {} }, "operations");
  assert.match(host.innerHTML, / · 2 locations/);
  assert.doesNotMatch(host.innerHTML, /Chakan|Sanand/);
});

function suggestionBoard() {
  return load("views/home-board.js", "HomeBoard", {
    escapeHtml: String, plural: load("badges.js", "plural"), Auth: { can: () => false },
    UI: { displayText: String, stepVerb: String, tableText: (text) => text, autopilotStar: () => "✦", pill: (text) => text,
      nextStepColumn: () => ({ label: "Action" }),
      nextStep: (verb, options) => `<btn ${verb} ${options.href || `combine=${options.data.combine}`}>`,
      dataTable: ({ columns, rows }) => JSON.stringify({ columns: columns.map((column) => column.label), rows }) },
  });
}

const combineCard = (how, action) => ({
  area: "Combine 2 requisitions", figure: "Bearing · ₹ 1,000.00", why: "", action, href: "#/requisitions/R-ONE",
  kind: "combine", how, links: [{ no: "R-ONE", href: "#/requisitions/R-ONE" }, { no: "R-TWO", href: "#/requisitions/R-TWO" }],
  lines: [{ request_no: "R-ONE", line_no: 1, name: "Bearing", qty: "5.0000", uom: "NOS" }],
});

test("an AI suggestion is a row of Needs you now: the sparkle in the Issue, the action Review, nothing in a violet box", () => {
  const view = suggestionBoard();
  const table = (data, queue, recs) => JSON.parse(view.queue(queue, data, recs).match(/\{"columns".*\}/s)[0]);
  const { columns, rows } = table({ board: "buyer" }, [], [combineCard("rfq", "Create one RFQ")]);
  assert.deepEqual(columns, ["Document", "Supplier", "Issue", "Action"]);
  assert.equal(rows.length, 1);
  assert.match(rows[0].cells.doc, /R-ONE, R-TWO/);
  assert.match(rows[0].cells.who, /Bearing · ₹ 1,000\.00/);
  assert.match(rows[0].cells.issue, /✦.*Combine 2 requisitions/);
  assert.match(rows[0].cells.actions, /<btn Review combine=0>/, "combining asks first, in a dialog, from the one Review button");
  // lines that cannot be combined in one step link to the first requisition
  const link = table({ board: "buyer" }, [], [combineCard("", "Open R-ONE")]);
  assert.match(link.rows[0].cells.actions, /<btn Review #\/requisitions\/R-ONE>/);
  // the operations board names its second column Item
  assert.deepEqual(table({ board: "operations" }, [], [combineCard("", "x")]).columns, ["Document", "Item", "Issue", "Action"]);
  assert.doesNotMatch(view.queue([], { board: "buyer" }, [combineCard("rfq", "x")]), /hb-rec|Recommendations/);
});

test("Opening the stock check shows a formatted need-by date in its plan strip", async () => {
  const formatQty = load("badges.js", "formatQty");
  const UI = load("ui-kit.js", "UI", {
    formatQty, tidyMoney: String, rupeeDigits: load("badges.js", "rupeeDigits"),
    document: { readyState: "loading", addEventListener() {} }, AppConfig: { currencyLocale: "en-IN" },
  });
  const mount = { innerHTML: "" };
  const flow = load("flow-strip.js", "FlowStrip", {
    UI, document: { body: { contains: () => true } },
    API: { getJSON: async (url) => {
      assert.equal(url, "/api/trace/chain/check/SC-000004?soft=true");
      return { title: "Bearing · 50 NOS needed by 2026-12-05", rows: [{ current: true, label: "Check the store" }] };
    } },
  });
  flow.plan = ({ title }) => title;
  await flow.planFor("check", "SC-000004", mount, { trace: false });
  assert.equal(mount.innerHTML, `Bearing · 50 pcs needed by ${UI.date("2026-12-05")}`);
});

test("a supplier check in a decision panel has no requester: the owner is only the person looking at the list", () => {
  const view = load("views/decisions.js", "DecisionsView", { UI: { displayText: String, person: (reference, name, fallback) => name || reference || fallback } });
  assert.equal(view.requester({ kind: "supplier.check", owner: "Vikram Joshi", detail: "" }, undefined), "");
});

test("the budget watch list links each budget to its record, and the budget page opens it", async () => {
  const box = { isConnected: true };
  const view = load("views/control-tower.js", "ControlTowerView", {
    URLSearchParams, UI: { loadingState: () => "", money: String }, Auth: { can: () => true },
    API: { getJSON: async () => ({ rows: [{ name: "Trial pump tooling", centre: true, used: "950", budget: "1000", percent: "95" }] }) },
    DashKit: { workList: ({ rows }) => rows },
  });
  await view.renderBoardList({ querySelector: () => box }, { watch: "true" });
  assert.equal(box.innerHTML[0].href, "#/control-tower?tab=budgets&open=Trial%20pump%20tooling");
});

test("a live company with a failing check is live with failing checks, never just not ready", () => {
  const view = load("views/setup.js", "SetupView", { plural: (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}` });
  const data = { ready: false, counts: { blockers: 1 } };
  assert.equal(view.readinessWords(data, "live"), "Live, 1 check failing");
  assert.equal(view.readinessWords(data, "setup"), "Not ready");
  assert.equal(view.readinessWords({ ready: true, counts: { blockers: 0 } }, "live"), "Ready");
});

test("the store check's stored rule version reads in words wherever a trail line carries it", () => {
  const ruleName = load("badges.js", "ruleName", { AppConfig: {}, Intl, UI: {}, document: {} });
  assert.equal(ruleName("stock check v2 (D-5)"), "Store check rule, version 2");
  assert.equal(ruleName("Company rule vstock check v2 (D-5)"), "Store check rule, version 2");
  assert.equal(ruleName("buying_route v1"), "Buying route rule, version 1");
});

test("an approval rule's code and every stored rule name read in words, never as the code", () => {
  const ruleName = load("badges.js", "ruleName", { AppConfig: {}, Intl, UI: {}, document: {} });
  assert.equal(ruleName("REQ-02 v2"), "Request approval rule, version 2");
  assert.equal(ruleName("PO-01 v1"), "Order approval rule, version 1");
  assert.equal(ruleName("PAY-01 v1"), "Payment approval rule, version 1");
  assert.equal(ruleName("REQ-02"), "Request approval rule");
  assert.equal(ruleName("buying_route v1 + C1 v2"), "Buying route rule, version 1 (category C1, version 2)");
  assert.equal(ruleName("Sent under REQ-03 v1 and buying_route v1."), "Sent under Request approval rule, version 1 and Buying route rule, version 1.");
  // a document number is not a rule
  assert.equal(ruleName("PO-CKN-2627-00001 v2"), "PO-CKN-2627-00001 v2");
});

test("a supplier order to ship that is past its delivery date says how many working days late", () => {
  const pills = [];
  const orders = load("portal/orders.js", "PortalOrders", {
    UI: { pill: (words, tone) => { pills.push([words, tone]); return words; } },
    PortalUI: { short: (value) => value, days: (n) => `${n} working days` },
  });
  assert.equal(orders.status({ state: "to_ship", late_days: 4 }), "4 working days late");
  assert.deepEqual(pills.at(-1), ["4 working days late", "blocked"]);
  assert.equal(orders.status({ state: "to_ship", late_days: 0 }), "To ship");
  assert.equal(orders.status({ state: "to_confirm" }), "To confirm");
  assert.equal(orders.status({ state: "closed", status: "received" }), "Received");
  assert.equal(orders.status({ state: "shipped", dispatched_on: "2026-12-04" }), "Shipped 2026-12-04");
});

test("a closed RFQ shows Closed, an awarded one its order", () => {
  const rfqs = load("portal/rfqs.js", "PortalRFQs", {
    UI: { pill: (words) => words }, escapeHtml: String, PortalUI: { days: String, short: String },
  });
  assert.equal(rfqs.status({ state: "closed" }), "Closed");
  assert.match(rfqs.status({ state: "awarded", po_no: "PO-1" }), /Awarded.*PO-1/);
  assert.equal(rfqs.status({ state: "not_awarded" }), "Not awarded");
});

test("a work-queue audit row shows an email's subject, with the message id kept as the hover", () => {
  const view = load("views/trail-page.js", "TrailPageView", { UI: { documentNumber: (value) => `doc:${value}` }, escapeHtml: String });
  view.esc = String;
  const row = { entity_id: "<179662377307.18792@cbcpl.example>", after: { subject: "Order PO-9", to: ["a@x.example"] } };
  assert.match(view.documentCell(row), /title="<179662377307.18792@cbcpl.example>">Order PO-9/);
  assert.equal(view.documentCell({ entity_id: "PO-9" }), "doc:PO-9");
});

test("an order whose invoice is blocked does not show the Invoice step as done", () => {
  const view = load("views/purchase-orders.js", "PurchaseOrdersView", {
    UI: {}, escapeHtml: String, Auth: { can: () => false }, plural: (n, noun) => `${n} ${noun}`,
  });
  const po = { status: "received", po_type: "goods", delivery_progress: { lines: 0 }, approved_version: 1,
    sent_at: "2026-12-01", acknowledged_at: "2026-12-02",
    invoice_progress: { entered: true, records: [{ status: "blocked" }] } };
  const steps = view.trailSteps(po);
  const invoice = steps.find((step) => step.name === "Invoice");
  assert.equal(invoice.done, false);
  assert.equal(invoice.failed, true);
  const ok = view.trailSteps({ ...po, invoice_progress: { entered: true, records: [{ status: "approved" }] } });
  assert.equal(ok.find((step) => step.name === "Invoice").done, true);
});

test("the RFQ list offers exactly one Next step: Review, Compare, Remind or View, never a PO number", () => {
  const UI = load("ui-kit.js", "UI", { escapeHtml: String, rupeeDigits: load("badges.js", "rupeeDigits"), document: { readyState: "loading", addEventListener() {} } });
  const view = load("views/rfqs.js", "RfqsView", { UI, Auth: { can: () => true }, escapeHtml: String },
    (source) => source.split("const rfqComparisonReady")[0]);
  const verb = (row) => view.rowStep(row).match(/>([A-Za-z ]+)</)[1];
  assert.equal(verb({ id: "RFQ-1", status: "awarded", order_nos: ["PO-1"] }), "View");
  assert.equal(verb({ id: "RFQ-1", status: "award_proposed" }), "View");
  assert.equal(verb({ id: "RFQ-1", status: "draft", waiting_to_send: true }), "Review");
  assert.equal(verb({ id: "RFQ-1", status: "sent", ready_to_award: true }), "Compare");
  assert.equal(verb({ id: "RFQ-1", status: "sent", can_remind: true, quote_count: 1, replies: [{ state: "Sent" }] }), "Remind");
  assert.doesNotMatch(view.rowStep({ id: "RFQ-1", status: "awarded", order_nos: ["PO-1"] }), /PO-1|btn-primary|btn-warn/);
});

test("the automated actor reads Autopilot on every page and links to the log only for who may read it", () => {
  const router = { allowed: true, mayReadAutopilotLog() { return this.allowed; } };
  const UI = load("ui-kit.js", "UI", { escapeHtml: String, Router: router, rupeeDigits: load("badges.js", "rupeeDigits"), document: { readyState: "loading", addEventListener() {} } });
  assert.equal(UI.actorName("Autopilot"), "Autopilot");
  assert.equal(UI.actorName("Automated action"), "Autopilot", "the server's older name reads the same");
  assert.equal(UI.actorName("Asha Shah"), "Asha Shah");
  assert.ok(UI.isAutomatedActor("Automated action") && UI.isAutomatedActor("Autopilot") && !UI.isAutomatedActor("Asha Shah"));
  const star = '<span class="ap-star" aria-hidden="true">✦</span>';
  assert.match(UI.automatedAction("PO-1"), new RegExp(`<a class="po-auto" href="#/automated-report\\?record=PO-1"[^>]*>${star}Autopilot</a>`));
  assert.equal(UI.automatedAction(), `<span class="po-auto">${star}Autopilot</span>`);
  router.allowed = false;
  assert.equal(UI.automatedAction("PO-1"), `<span class="po-auto">${star}Autopilot</span>`);
});

test("the side menu collapse button sits in the Dashboard row; collapsed it shows three bars in the same place", () => {
  const make = () => ({
    dataset: {}, attrs: {}, children: [],
    setAttribute(name, value) { this.attrs[name] = value; },
    append(...nodes) { this.children.push(...nodes); },
    replaceWith(node) { this.replacedBy = node; },
    get firstElementChild() { return this.icon ||= {}; },
  });
  const dashboard = make();
  const host = { querySelector: () => dashboard };
  const menu = make();
  const doc = { createElement: make, querySelectorAll: () => [], getElementById: (id) => (id === "menuBtn" ? menu : null) };
  const nav = load("nav.js", "Nav", { document: doc, Router: {}, Auth: {}, WorkViews: {}, escapeHtml: String, window: {}, CSS: {} });
  nav.mountRailToggle(host);
  const button = nav.railButton;
  assert.equal(button.attrs["aria-controls"], "navList");
  assert.ok(dashboard.replacedBy.children.includes(dashboard) && dashboard.replacedBy.children.includes(button));
  Object.assign(nav, { railCollapsed: false, railPreference: false, railViewer: null, expandForPanel: false,
    railApp: { classList: { toggle() {} } }, railDesktop: { matches: true }, railNarrow: { matches: false },
    railContent: { querySelector: () => null }, hideFlyout() {} });
  nav.syncRail(true);
  assert.equal(button.attrs["aria-label"], "Collapse side menu");
  assert.equal(button.icon.className, "ti ti-layout-sidebar-left-collapse");
  button.focus = () => {};
  button.onclick();
  assert.equal(button.attrs["aria-label"], "Expand side menu");
  assert.equal(button.attrs["aria-expanded"], "false");
  assert.equal(button.icon.className, "ti ti-menu-2");
});

test("the award against the recommendation reads as one line with the reason in words, and a followed one says nothing", () => {
  const escapeHtml = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
  const globals = { escapeHtml, UI: { date: (value) => value === "2026-12-04" ? "4 Dec" : value, wholeMoney: (v) => `₹${v}` },
    DashKit: { paise: (v) => BigInt(v) }, plural: (n, noun) => `${n} ${noun}s`, formatQty: String };
  const { awardedInstead } = load("views/rfq-matrix.js", "({ awardedInstead })", globals,
    (source) => source.replace(/^import .*$/gm, "").replace(/^export function/gm, "function"));
  const view = { supplierName: (r, code) => ({ S1: "Shree Wires", S2: "Gujarat Bearings" })[code] };
  const line = { awarded_parts: [{ supplier_code: "S2" }], award_overridden: true,
    award_reason_code: "earlier_delivery", award_reason: "Earlier delivery needed: Line 3 stops on 14 Dec" };
  const rfq = { awarded_by: "Neha Kulkarni", awarded_on: "2026-12-04",
    comparison: { recommended_supplier: "S1", lines: [line], award_reasons: [{ code: "earlier_delivery", label: "Earlier delivery needed" }] } };

  assert.match(awardedInstead(view, rfq), /Awarded to <strong>Gujarat Bearings<\/strong> instead of recommended <strong>Shree Wires<\/strong> · Earlier delivery needed: Line 3 stops on 14 Dec · by Neha Kulkarni, 4 Dec/);
  assert.doesNotMatch(awardedInstead(view, rfq), /earlier_delivery/);
  line.award_overridden = false;
  assert.equal(awardedInstead(view, rfq), "");
});

test("the purchase order list splits late into Overdue and Delayed delivery, each with Follow up, and All stays last", () => {
  const can = (...rights) => rights.some((right) => ["po.send", "po.create"].includes(right));
  const view = load("views/purchase-orders.js", "PurchaseOrdersView", { UI: {}, escapeHtml: String, Auth: { can }, Terms: { plain: String }, FOLLOW_UP: "Follow up" });
  const keys = Array.from(view.VIEWS, (item) => item.key);
  assert.deepEqual(keys, ["open", "week", "overdue", "delayed", "answer", "approve", "all"]);
  assert.deepEqual(Array.from(view.VIEWS.filter((item) => ["overdue", "delayed"].includes(item.key)), (item) => item.label),
    ["Overdue", "Delayed delivery"]);
  const [overdue, delayed] = ["overdue", "delayed"].map((key) => view.VIEWS.find((item) => item.key === key).test);
  const late = { status: "acknowledged", deliveryLate: true, deliveryDelayed: false };
  const slipping = { status: "acknowledged", deliveryLate: false, deliveryDelayed: true };
  assert.ok(overdue(late) && !delayed(late));
  assert.ok(delayed(slipping) && !overdue(slipping));
  // one Next step per row, from the server's state: Follow up for a late delivery or an unconfirmed order, Review for a
  // change, a draft or an order this person approves, else View (a buyer is never offered their own order to approve)
  const step = (row) => view.rowStep({ id: "PO-1", ...row });
  assert.equal(step({ ...late, status: "sent" }).verb, "Follow up");
  assert.equal(step({ ...late, status: "sent" }).data.poAction, "followup");
  assert.equal(step(slipping).verb, "Follow up");
  assert.equal(step({ status: "sent" }).verb, "Follow up");
  assert.equal(step({ status: "sent" }).data.poAction, "remind");
  assert.equal(step({ status: "sent", supplier_change_pending: true }).verb, "Review");
  assert.equal(step({ status: "draft" }).verb, "Review");
  assert.equal(step({ status: "submitted", can_approve: false }).verb, "View");
  assert.equal(step({ status: "submitted", can_approve: true }).verb, "Review");
  assert.equal(step({ status: "closed" }).verb, "View");
  assert.equal(step({ status: "closed" }).href, "#/purchase-orders/PO-1");
  assert.equal(view.SERVER_TABS.overdue, "late");
  assert.equal(view.SERVER_TABS.delayed, "late");
  assert.equal(view.SERVER_TABS.answer, "answer");
});

test("the Buyer's, Manager's and Finance side menus have no Emails link; the other roles keep it", () => {
  const emails = { hidden: false };
  let active = "buyer";
  const make = (tag) => ({
    tagName: tag.toUpperCase(), dataset: {}, children: [], attrs: {},
    setAttribute(name, value) { this.attrs[name] = value; },
    insertAdjacentHTML(_, html) { this.innerHTML += html; },
    append(...children) { this.children.push(...children); },
    replaceChildren(...children) { this.children = children; },
    querySelector() { return this.children[0]; },
  });
  const host = make("div");
  const nav = load("nav.js", "Nav", {
    Auth: { me: {} }, Router: {}, WorkViews: { active: () => active, keys: () => [active] },
    window: { location: { hash: "#/dashboard" } }, CSS: { escape: String }, escapeHtml: String,
    document: {
      createElement: make, querySelectorAll: () => [],
      getElementById: () => host,
      querySelector: (selector) => selector.includes("emails") ? emails : null,
    },
  });
  nav.visibleMenus = () => [{ key: "dashboard", label: "Dashboard", tabs: [{ key: "dashboard", route: "dashboard" }] }];
  for (const method of ["initRail", "mountRailToggle", "renderSetupNotice", "syncRail", "reveal", "markTab"]) nav[method] = () => {};
  nav.companyState = async () => {};
  nav.build();
  assert.equal(emails.hidden, true);
  active = "manager";
  nav.build();
  assert.equal(emails.hidden, true); // the Manager has no mailbox
  active = "finance";
  nav.build();
  assert.equal(emails.hidden, true);
  active = "operations";
  nav.build();
  assert.equal(emails.hidden, false);
});

function buyerListView() {
  const escapeHtml = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
  const rupeeDigits = load("badges.js", "rupeeDigits");
  const formatRupees = load("badges.js", "formatRupees", { rupeeDigits });
  const formatQty = load("badges.js", "formatQty");
  const UI = load("ui-kit.js", "UI", { escapeHtml, formatRupees, formatQty, rupeeDigits, tidyMoney: load("badges.js", "tidyMoney", { rupeeDigits }),
    businessToday: () => "2026-12-04", Router: { mayReadAutopilotLog: () => true }, document: { readyState: "loading", addEventListener() {} } });
  const view = load("views/requisitions.js", "RequisitionsView", {
    Auth: { can: () => true }, Notifications: { subscribe() {} }, UI, escapeHtml, plural: load("badges.js", "plural"), statusBadge: (status) => status,
    businessToday: () => "2026-12-04", RfqsView: { ROUTE_WORDS: {} }, BUYING_STATUS: load("badges.js", "BUYING_STATUS"), formatQty: String, Router: {},
  });
  return { view, UI };
}

test("the buyer's requisitions: tabs in flow order with To source first to open, one work-list table, the same columns on every tab", () => {
  const { view, UI } = buyerListView();
  assert.deepEqual([...view.BUYER_VIEWS.map((v) => v.label)], ["Waiting for approval", "To source", "Getting quotes", "Ordered", "All"]);
  assert.match(fs.readFileSync(path.join(__dirname, "../ui/js/views/requisitions.js"), "utf8"), /this\.tab = sourcing \? params\.tab \|\| "approved"/, "To source opens first");
  assert.doesNotMatch(view.BUYER_VIEWS.map((v) => v.label).join(" "), /In sourcing|Mine/);

  for (const tab of view.BUYER_VIEWS) {
    const columns = view.buyerColumns(tab);
    assert.deepEqual([...columns.map((c) => c.label)], ["PR no.", "Item", "Qty", "Due", "Requester", "Status", "Value", "Action"]);
    assert.deepEqual([...columns.map((c) => c.type || null)], ["doc", null, "qty", "date", "person", "status", "money", "next"], "typed columns; the item takes the rest");
  }
  const W = UI.COLUMN_WIDTHS;
  assert.ok(view.REQUESTER_WIDTH >= W.person, "wide enough for a full name");
  assert.ok(W.doc + W.qty + W.date + view.REQUESTER_WIDTH + W.status + W.money + W.next + 200 <= 1102, "the item keeps 200 px at 1440, menu open");

  // Ordered holds only orders still open; received and closed requests are in All
  const ordered = view.BUYER_VIEWS.find((v) => v.key === "ordered");
  assert.equal(ordered.test({ stage: "order", status: "acknowledged" }), true);
  assert.equal(ordered.test({ stage: "order", status: "received" }), false);
  assert.equal(ordered.test({ stage: "order", status: "closed" }), false);
});

test("the buyer's requisition row: +N more items, N items in mixed units, the person or the Autopilot star, paise kept, one Next step", () => {
  const { view, UI } = buyerListView();
  const base = { id: "PR-1", workflow_status: "approved", status: "approved", stage: "sourcing", requester_name: "Rahul Deshmukh", amount: "13876.80", need_by: "2026-12-30" };
  const four = { ...base, items: 4, item_names: ["Pump shaft", "Ball bearing", "V-belt", "Enamel paint"],
    unit_totals: [{ uom: "NOS", qty: "92" }, { uom: "LTR", qty: "12.5" }], line_quantities: [{ qty: "80", uom: "NOS" }, { qty: "2", uom: "NOS" }, { qty: "10", uom: "NOS" }, { qty: "12.5", uom: "LTR" }],
    earliest_need_by: "2026-12-16", action: "source", buy_step: "Create RFQ" };
  const cells = view.buyerCells(four, "approved");

  assert.match(cells.item, />Pump shaft <span class="cell-muted">\+3 more<\/span>/);
  assert.match(cells.item, /title="Pump shaft\nBall bearing\nV-belt\nEnamel paint"/, "every item on hover");
  assert.match(cells.qty, /^<span class="cell-muted" title="Pump shaft 80 pcs\nBall bearing 2 pcs\nV-belt 10 pcs\nEnamel paint 12\.5 litre">4 items<\/span>$/, "pieces and litres are never added");
  assert.equal(view.buyerCells({ ...four, unit_totals: [{ uom: "NOS", qty: "92" }] }).qty, UI.quantity("92", "NOS"), "one unit: its total");
  assert.equal(cells.due, "2026-12-16", "the earliest line; the work list writes it as 16 Dec");
  assert.match(cells.requester, />Rahul Deshmukh</);
  assert.doesNotMatch(cells.requester, /ap-star|Stock check/);
  assert.equal(cells.amount, '<span class="list-money" data-money-paise>₹13,876.80</span>');
  assert.equal(cells.items, undefined, "no Items count column");

  const system = view.buyerCells({ ...four, requester_name: null, owner_name: "Rahul Deshmukh", stock_check_no: "SC-000007" }, "approved");
  assert.match(system.requester, /title="Raised by stock check SC-000007; Rahul Deshmukh owns it\."><span class="ap-star" aria-hidden="true">✦<\/span>Rahul Deshmukh</);
  assert.match(view.buyerCells({ ...four, requester_name: null, owner_name: "Asha", asked_by: "MRP release" }).requester, /Raised by an MRP release; Asha owns it/);
});

test("every buyer row has exactly one Next step: Remind, the buying route's step, Compare or Remind, Follow up, View", () => {
  const { view } = buyerListView();
  const row = (extra) => ({ id: "PR-1", workflow_status: "approved", status: "approved", stage: "sourcing", requester_name: "A", amount: "1", item_names: ["X"], ...extra });
  const step = (r) => {
    const tab = view.BUYER_VIEWS.find((v) => v.key !== "all" && v.test(r))?.key || "all";
    const html = view.buyerCells(r, tab).actions;
    assert.equal((html.match(/btn-next/g) || []).length, 1, `one button: ${html}`);
    assert.doesNotMatch(html, /btn-primary|btn-warn/);
    return html;
  };
  assert.match(step(row({ workflow_status: "submitted", status: "submitted", stage: "approval", waiting_for: "Vikram Joshi" })), /data-req-step="remind-approver"[^>]*>Remind</);
  assert.match(step(row({ action: "source", buy_step: "Create PO" })), /data-req-step="source"[^>]*>Create PO</);
  assert.match(step(row({ action: "source", buy_step: "Ask Manager" })), />Ask Manager</);
  assert.match(step(row({ action: "source", buy_step: "Create RFQ" })), />Create RFQ</);
  assert.match(step(row({ action: "order" })), /data-req-step="order"[^>]*>Create PO</);
  const quoting = { stage: "quotation", quotes: { in: 2, asked: 3, closes: "2026-12-15" } };
  assert.match(step(row({ ...quoting, action: "compare", action_rfqs: ["RFQ-9"] })), /<a class="btn btn-sm btn-next" href="#\/rfqs\/RFQ-9\?tab=quotes">Compare</);
  assert.match(step(row({ ...quoting, action: "remind", action_rfqs: ["RFQ-9", "RFQ-10"] })), /data-req-step="remind-suppliers"[^>]*data-rfqs="RFQ-9 RFQ-10"[^>]*>Remind</);
  const order = (status, confirmed = true) => row({ stage: "order", status: "acknowledged", orders: [{ no: "PO-7", status, confirmed, due: "2026-12-16" }] });
  assert.match(step(order("acknowledged")), /data-req-step="follow-up"[^>]*data-po="PO-7" data-kind="delivery"[^>]*>Follow up</);
  assert.match(step(order("sent", false)), /data-po="PO-7" data-kind="order"/, "not yet confirmed: the order reminder");
  assert.match(step(order("submitted")), /href="#\/purchase-orders\/PO-7">Follow up</, "an order not with the supplier opens the order");
  assert.match(step(row({ stage: "order", status: "received" })), /href="#\/requisitions\/PR-1">View</, "a request that is done: View");
  assert.match(step(row({ workflow_status: "rejected", status: "rejected", stage: "ended" })), />View</);
});

test("the buyer's status column: one buying word per request, the same on its own tab and on All; a chip only when someone must act", () => {
  const { view } = buyerListView();
  const r = { id: "PR-1", workflow_status: "approved", status: "approved", amount: "1" };
  const cell = (extra) => view.stateCell({ ...r, ...extra });
  assert.match(cell({ workflow_status: "submitted", waiting_for: "Vikram Joshi", submitted_at: "2026-11-28T04:00:00Z", waiting_working_days: 4 }),
    /<span title="Waiting for Vikram Joshi for 4 working days, since 28 Nov\." class="pill pill-waiting[^"]*">Waiting for approval<\/span>/);
  assert.match(cell({ stage: "sourcing", action: "source", buy_step: "Create PO", route_words: "will be: 2 contract" }), /pill[^>]*>Ready for PO</);
  assert.match(cell({ stage: "sourcing", action: "order" }), /pill[^>]*>Ready for PO</);
  assert.match(cell({ stage: "sourcing", action: "source", buy_step: "Create RFQ" }), /pill[^>]*>RFQ to create</);
  assert.match(cell({ stage: "sourcing", action: "source", buy_step: "Ask Manager", route_words: "will be: 1 single source" }), /title="will be: 1 single source"[^>]*>To source</);
  assert.match(cell({ stage: "quotation", quotes: { in: 2, asked: 3, closes: "2026-12-15" } }), /title="RFQ sent: 2 of 3 suppliers quoted · closes 15 Dec\.?[^"]*">2 of 3 quotes in</);
  assert.match(cell({ stage: "quotation", quotes: { in: 3, asked: 3, ready: 1 } }), /pill[^>]*>Quotes in, to award</);
  assert.match(cell({ stage: "quotation", quotes: { in: 3, asked: 3, proposed: 1 } }), /status-plain[^>]*>Award to approve</);
  assert.match(cell({ stage: "quotation", action: "send" }), /pill[^>]*>RFQ to send</);
  assert.match(cell({ stage: "order", orders: [{ no: "PO-1", status: "acknowledged", confirmed: true, due: "2026-12-16" }] }), /status-plain[^>]*>Due 16 Dec</);
  assert.match(cell({ stage: "order", orders: [{ no: "PO-1", status: "acknowledged", confirmed: true, due: "2026-12-01" }] }), /pill-rejected[^>]*>Late · 1 Dec</);
  assert.match(cell({ stage: "order", orders: [{ no: "PO-1", status: "sent", confirmed: false }] }), /pill[^>]*>Supplier to confirm</);
  assert.match(cell({ stage: "order", orders: [{ no: "PO-1", status: "part_received", due: "2026-12-16" }] }), /status-plain[^>]*>Part received</);
  // the row reads the same whichever tab it is drawn on
  const row = { ...r, stage: "quotation", quotes: { in: 1, asked: 3 } };
  assert.equal(view.stateText(row, "sourcing"), view.stateText(row, "all"));
});

test("a request line's status names its real state: contract and safe reorder lines are ready for PO, never 'price to be found'", () => {
  const { view } = buyerListView();
  const route = (kind, step) => ({ route: { kind, step } });
  const r = { id: "PR-1", workflow_status: "approved", status: "approved",
    page: { lines: { 1: route("contract", "Create PO"), 2: route("reorder", "Create PO"), 3: route("rfq", "Create RFQ"), 4: route("single_source", "Ask Manager") },
      trail: { rfqs: [{ no: "RFQ-1", status: "sent", suppliers: 3, quotes: 2, due_date: "2026-12-15" }, { no: "RFQ-2", status: "sent", suppliers: 3, quotes: 3 },
        { no: "RFQ-3", status: "award_proposed" }, { no: "RFQ-4", status: "awarded" }, { no: "RFQ-5", status: "draft" }] } } };
  const word = (line, orders) => view.lineState({ line_no: 1, status: "open", source: null, ...line }, r, orders);
  assert.equal(word({ line_no: 1 }).key, "ready_for_po", "contract");
  assert.equal(word({ line_no: 2 }).key, "ready_for_po", "safe reorder");
  assert.equal(word({ line_no: 3 }).key, "rfq_to_create");
  assert.equal(word({ line_no: 4 }).key, "to_source", "single source waits for the buyer to ask the Manager");
  assert.deepEqual(JSON.parse(JSON.stringify(word({ source: { method: "rfq", rfq_no: "RFQ-1" } }))), { key: "rfq_sent", refs: [{ base: "rfqs", no: "RFQ-1" }], suffix: "2 of 3 quotes in" });
  assert.equal(word({ source: { method: "rfq", rfq_no: "RFQ-2" } }).key, "quotes_in");
  assert.equal(word({ source: { method: "rfq", rfq_no: "RFQ-3" } }).key, "award_to_approve");
  assert.equal(word({ source: { method: "rfq", rfq_no: "RFQ-4" } }).key, "awarded");
  assert.equal(word({ source: { method: "rfq", rfq_no: "RFQ-5" } }).key, "rfq_to_send");
  assert.equal(word({ source: { method: "direct", agreement: "pending" } }).key, "direct_to_approve");
  assert.equal(word({ source: { method: "direct", agreement: "approved" } }).key, "ready_for_po");
  const order = (status, invoice = "") => ({ po_no: "PO-1", status, qty: "10", invoice });
  assert.equal(word({}, [order("submitted")]).key, "po_to_approve");
  assert.equal(word({}, [order("acknowledged")]).key, "po_raised");
  assert.equal(word({}, [order("part_received")]).key, "part_received");
  assert.equal(word({}, [order("received")]).key, "received");
  assert.equal(word({}, [order("received", "Invoiced")]).key, "invoiced");
  assert.equal(word({}, [order("part_received", "Invoiced")]).key, "part_received", "invoiced before all the goods came: still part received");
  assert.equal(word({}, [order("closed", "Paid")]).key, "paid");
  assert.equal(word({}, [order("closed", "Paid"), order("sent")]).key, "po_raised", "a split line is as far as its slowest order");
  assert.equal(word({ status: "cancelled" }).key, "cancelled");
  assert.equal(view.lineState({ line_no: 1, status: "open" }, { ...r, workflow_status: "submitted", status: "submitted" }).key, "waiting_approval");
  assert.match(view.standCell({ line_no: 1, status: "open" }, r, [order("acknowledged")]), /PO raised<\/span>.*PO-1/s);
});

test("compact money reads in lakhs and crores, drops trailing zeros and keeps small amounts whole", () => {
  const rupeeDigits = load("badges.js", "rupeeDigits");
  const formatRupees = load("badges.js", "formatRupees", { rupeeDigits });
  const UI = load("ui-kit.js", "UI", { escapeHtml: String, rupeeDigits, formatRupees, document: { readyState: "loading", addEventListener() {} } });
  const cases = [
    ["864", "₹864"], ["999.5", "₹999.50"], ["1000", "₹1 K"], ["48600", "₹48.6 K"], ["14386", "₹14.39 K"],
    ["99999.6", "₹1 L"], ["100000", "₹1 L"], ["133000", "₹1.33 L"], ["9999999", "₹1 Cr"], ["24000000", "₹2.4 Cr"],
    ["-48600", "−₹48.6 K"], [null, "—"], ["", "—"],
  ];
  for (const [value, text] of cases) assert.equal(UI.compactMoney(value), text, String(value));
});

test("the Tracker tab is a tree: the request, its RFQs and their orders, contract orders under the request, receipts, invoices and payments under their order", () => {
  const escapeHtml = (value) => String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  const UI = load("ui-kit.js", "UI", { escapeHtml, rupeeDigits: load("badges.js", "rupeeDigits"), document: { readyState: "loading", addEventListener() {} } });
  const tab = load("views/tracker-tab.js", "TrackerTab", { UI, escapeHtml, plural: load("badges.js", "plural") });
  const po = (no, label, status, extra = {}) => ({ kind: "po", no, label, status, next: null, current: false, href: `#/purchase-orders/${no}`, children: [], ...extra });
  const shared = po("PO-1", "Deccan <Castings>", "Sent", { next: { label: "due", date: "2026-12-15" } });
  const html = tab.html({ document: "RFQ-1", summary: "2 PRs → 1 RFQ → 2 POs", roots: [{
    kind: "request", no: "PR-1", label: "Pump shaft and 3 more", status: "Approved", next: null, current: false, href: "#/requisitions/PR-1",
    children: [
      { kind: "rfq", no: "RFQ-1", label: "", status: "Awarded", next: null, current: true, href: null, children: [shared] },
      po("PO-2", "Gujarat Bearings (contract)", "Goods received · Paid"),
    ],
  }, { kind: "request", no: "PR-2", label: "V-belt", status: "Ordered", next: null, current: false, href: "#/requisitions/PR-2", children: [shared] }],
  steps: [
    { key: "request", documents: [{ no: "PR-1", date: "2026-12-01" }] },
    { key: "rfq", documents: [{ no: "RFQ-1", date: "2026-12-02", asked: 3, quotes: 2 }] },
    { key: "po", documents: [{ no: "PO-2", date: "2026-12-03" }] },
    { key: "goods_receipt", documents: [{ kind: "goods_receipt", no: "GRN-1", po_no: "PO-2", status: "Posted", qty: "10", date: "2026-12-05", href: "#/receiving/GRN-1" }] },
    { key: "invoice", documents: [{ kind: "invoice", no: "INV-1", orders: ["PO-2"], status: "Paid", date: "2026-12-06" }] },
    { key: "payment", documents: [{ kind: "payment", no: "PAY-1", po_no: "PO-2", status: "Paid", date: "2026-12-07" },
      { kind: "payment", no: "PAY-2", status: "Paid", date: "2026-12-08" }] },
  ] });

  assert.match(html, /<p class="trk-summary">2 PRs → 1 RFQ → 2 POs<\/p>/);
  // the order of the rows is the tree: PR-1, RFQ-1, PO-1, PO-2 and its receipt, invoice and payment, then PR-2 and PO-1 again
  assert.deepEqual([...html.matchAll(/<span class="doc-no">([^<]+)</g)].map((m) => m[1]),
    ["PR-1", "RFQ-1", "PO-1", "PO-2", "GRN-1", "INV-1", "PAY-1", "PAY-2", "PR-2", "PO-1"], "a payment with no order hangs under the first request, never dropped");
  assert.deepEqual([...html.matchAll(/trk-kind">([^<]+)</g)].map((m) => m[1]).slice(0, 7),
    ["Requisition", "RFQ", "Purchase order", "Purchase order", "Goods receipt", "Invoice", "Payment"]);
  assert.match(html, /<a class="document-number" href="#\/requisitions\/PR-1"[^>]*>.*PR-1.*<\/a><\/span>\s*<span class="trk-label">Pump shaft and 3 more<\/span>/);
  assert.match(html, /<div class="trk-doc is-current" aria-current="true">[\s\S]*?RFQ-1[\s\S]*?3 suppliers asked · 2 quotes in/, "the page's own document, no link: the server gave none");
  assert.match(html, /Deccan &lt;Castings&gt;<\/span>[\s\S]*?pill[^>]*>Sent<\/span>[\s\S]*?due <time datetime="2026-12-15">15 Dec<\/time>/);
  assert.match(html, /GRN-1[\s\S]*?10 accepted[\s\S]*?>Posted</);
  // a node with children opens and closes; each .trk-doc row holds only its own document
  const toggles = [...html.matchAll(/<button type="button" class="trk-toggle" data-tree-toggle aria-expanded="true" aria-controls="([^"]+)"/g)];
  assert.equal(toggles.length, 4, "PR-1, RFQ-1, PO-2 and PR-2 have documents under them");
  for (const [, id] of toggles) assert.match(html, new RegExp(`<ul class="trk-docs trk-children" id="${id}">`));
  for (const row of html.match(/<div class="trk-doc[\s\S]*?<\/div>/g)) assert.equal((row.match(/class="doc-no"/g) || []).length, 1);
});

test("a draft request held for a person shows the reason on its page, in words", () => {
  const escapeHtml = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
  const view = load("views/requisitions.js", "RequisitionsView", {
    Auth: { can: () => true }, Notifications: { subscribe() {} }, UI: { callout: (tone, title, text) => `<div class="callout ${tone}"><strong>${title}</strong> ${text}</div>` },
    escapeHtml, plural: load("badges.js", "plural"), statusBadge: (status) => status, businessToday: () => "2026-12-04",
  });
  const held = view.actionFields({ approval: { held_reason: "No budget set for cost centre CC-PRD / GL 5240" }, lines: [] });
  const none = view.actionFields({ approval: {}, lines: [] });

  assert.match(held, /Held for review, not submitted[\s\S]*No budget set for cost centre CC-PRD \/ GL 5240/);
  assert.doesNotMatch(none, /Held for review/);
});

test("an invoice only waiting for goods is not in On hold, but its own tab and All show it as plain On hold with the reason, its order and the buyer", () => {
  const escapeHtml = String;
  const UI = { date: (value) => `3 Dec 2026(${value})`, listDate: (value) => `3 Dec(${value})`,
    statusChip: (label, tone, { act, reason } = {}) => `<chip ${tone} act=${act} title="${reason}">${label}</chip>`, tableText: (text, cls, title) => `${text}|${title || ""}`,
    compactMoneySpan: String, label: (_, word) => word, documentNumber: String, displayText: String,
    listMoney: String, nextStep: (verb) => `[${verb}]`, nextStepColumn: () => ({ key: "actions" }) };
  const view = load("views/invoices.js", "InvoicesView", { UI, escapeHtml, Terms: { plain: String }, Auth: { can: () => true }, businessToday: () => "2026-12-09",
    FinKit: { note: (text) => `<div class="cell-muted">${text}</div>` } });
  const base = { supplier: "Deccan", supplier_code: "S1", number: "N1", orders: ["PO-1"], received_on: "2026-12-03", date: "2026-12-03", total: "100", status: "blocked" };
  const waiting = { ...base, id: "PI-1", queue: "waiting", buyer: "Neha Kulkarni", block_why: { words: "Waiting for goods", waiting: true, waiting_for: "Store" } };
  const priced = { ...base, id: "PI-2", queue: "hold", block_why: { words: "Price above the order", waiting: false, waiting_for: "Supplier" } };
  const facts = { toPay: null, returned: new Map() };

  assert.deepEqual([waiting, priced].filter((r) => view.VIEWS.hold.rows(r)).map((r) => r.id), ["PI-2"]);
  assert.deepEqual([waiting, priced].filter((r) => view.VIEWS.waiting.rows(r)).map((r) => r.id), ["PI-1"], "Waiting for goods is a tab of its own");
  assert.deepEqual([waiting, priced].filter((r) => view.VIEWS.all.rows(r)).map((r) => r.id), ["PI-1", "PI-2"]);
  const row = view.listRow(waiting, facts, "all");
  // not the invoice's fault: plain words, no chip; the reason and the way out are on hover
  assert.match(row.cells.status, /<chip draft act=false title="Waiting for goods\. Matched again by itself when the goods arrive\.">On hold<\/chip>/);
  assert.match(row.cells.supplier, /PO-1/, "the order is in the supplier cell, so a search for the order finds the invoice");
  assert.match(row.cells.orders, /PO-1/);
  assert.equal(row.values.buyer, "Neha Kulkarni");
  assert.equal(row.cells.actions, "[View]", "Finance has nothing to do on it");
  // an ordinary hold is a chip with its reason
  assert.match(view.listRow(priced, facts, "hold").cells.status, /<chip held act=true title="Price above the order">On hold<\/chip>/);
  assert.equal(view.listRow(priced, facts, "hold").cells.actions, "[Follow up]");
});

test("an order's header reads its status from the one function the list uses, so a late part delivery is the same words in both", () => {
  const escapeHtml = String;
  const rupeeDigits = load("badges.js", "rupeeDigits");
  const UI = load("ui-kit.js", "UI", { escapeHtml, rupeeDigits, document: { readyState: "loading", addEventListener() {} } });
  const words = load("badges.js", "({ supplierConfirmation, partialStatus, receivedProgress, SUPPLIER_CONFIRMATION })", { escapeHtml });
  const view = load("views/purchase-orders.js", "PurchaseOrdersView", { UI, escapeHtml, Terms: { plain: String }, ...words,
    plural: (number, noun) => `${number} ${noun}${number === 1 ? "" : "s"}`, formatQty: String });
  // 24 of 30 accepted and the last 6 past their date: the record carries the same `delivery` facts as the list row
  const order = { status: "part_received", acknowledged_at: "2026-11-20", delivery_days_late: 7,
    delivery: { part_received: true, received_lines: 0, active_lines: 1, short: "6", uom: "NOS", days_late: 7 } };
  const [label, tone] = view.statusWords(order);
  assert.equal(label, "Partially received · 6 pcs to come");
  assert.equal(tone, "waiting");
  assert.equal(view.orderStatusChip, undefined);  // the header has no status of its own
  assert.deepEqual(Array.from(view.statusWords({ status: "acknowledged", closure: { supply_done: true }, invoice_progress: { paid: true } })), ["Paid", "done"]);
});
