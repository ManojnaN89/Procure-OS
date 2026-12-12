// The store's screens (material requests, stock checks) follow ui/STANDARDS.md. Run: node --test tests/check_ops_store.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = (file) => fs.readFileSync(path.join(__dirname, "../ui/js", file), "utf8");
const escapeHtml = (value) => String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const run = (file, name, globals) => vm.runInNewContext(source(file) + "\n" + name, globals, { filename: file });
const rupeeDigits = run("badges.js", "rupeeDigits", {});
const plural = (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}`;

function world({ can = () => true } = {}) {
  const formatQty = (value) => String(Number(value));
  const base = { escapeHtml, escapeText: run("badges.js", "escapeText", {}), rupeeDigits, formatQty, formatRupees: run("badges.js", "formatRupees", { rupeeDigits }),
    tidyMoney: run("badges.js", "tidyMoney", { rupeeDigits }), Router: { mayReadAutopilotLog: () => true },
    businessToday: () => "2026-12-09", document: { readyState: "loading", addEventListener() {} } };
  const UI = run("ui-kit.js", "UI", base);
  UI.bindTable = () => ({ selected: () => [], search() {} });
  UI.bindFilterChips = () => {};
  UI.stockInsight = () => "";
  const DocTimeline = run("doc-timeline.js", "DocTimeline", { UI });
  const Auth = { can, me: {} };
  const globals = { ...base, UI, DocTimeline, Auth, plural, Labels: { term: (t) => t },
    RequisitionsView: { materialActivity: () => [{ title: "Material request raised", date: "2026-12-01" }] },
    StoreCheckView: { href: (no) => `#/store-check/${no}` },
    Master: { name: (name, code, fallback) => name || code || fallback, recordBack: () => "" }, API: {}, Router: {}, window: { location: {} } };
  const OpsKit = run("views/ops-kit.js", "OpsKit", globals);
  globals.OpsKit = OpsKit;
  return globals;
}

const mr = (no, extra = {}) => ({ no, status: "open", need_by: "2026-12-20", department_name: "Production", source_kind: "production_order",
  production_order_no: "MO-7", product_name: "Pump 40", product_qty: "4", product_uom: "nos", store_check_status: "confirmed",
  lines: [{ line_no: 1, reserved_qty: "4", short: "0", need_qty: "4", at_risk_qty: "0", uom: "nos" }], ...extra });

function rows(html) {
  return html.split("<tr").filter((part) => part.includes("data-row-key"));
}

test("material requests: a work list, one soft Next step per row, Issue only where stock is set aside", () => {
  const globals = world();
  const view = run("views/material-requests.js", "MaterialRequestsView", globals);
  view.canManage = true;
  view.page = 1;
  const out = { innerHTML: "", querySelectorAll: () => [], querySelector: () => null };
  const list = { querySelector: (selector) => selector === "[data-mr-results]" ? out : null };
  const waiting = mr("MR-2", { store_check_status: "confirmed", lines: [{ line_no: 1, reserved_qty: "0", short: "2", need_qty: "2", at_risk_qty: "0", uom: "nos" }] });
  const proposed = mr("MR-3", { store_check_status: "proposed", store_check_no: "SC-3", lines: [{ line_no: 1, reserved_qty: "0", short: "0", need_qty: "4", at_risk_qty: "0", uom: "nos" }] });
  view.drawList(list, [mr("MR-1"), waiting, proposed]);
  const html = out.innerHTML;
  assert.match(html, /class="data-table suite-table is-worklist"/);
  assert.doesNotMatch(html, /--suite-table-min/, "no minimum width: the table never scrolls sideways");
  assert.match(html, /aria-label="Action"[^>]*>\s*Action\s*<\/th>/);
  for (const row of rows(html)) {
    assert.equal(row.match(/class="btn btn-sm btn-next"/g).length, 1, "exactly one Next step button per row");
    assert.doesNotMatch(row, /disabled>|btn-primary|btn-warn/);
  }
  const [issue, view2, confirm] = rows(html).map((row) => /btn-next"[^>]*>([^<]+)</.exec(row)[1]);
  assert.deepEqual([issue, view2, confirm].sort(), ["Confirm", "Issue", "View"]);
  assert.match(html, /href="#\/material-requests\/MR-1\?act=issue"[^>]*>Issue</);
  assert.match(html, /href="#\/store-check\/SC-3"[^>]*>Confirm</);
  assert.match(html, /data-column="short"/, "the short count keeps its column");
  assert.doesNotMatch(html, /Store check/);
});

test("material requests: a chip only where the store must act", () => {
  const globals = world();
  const view = run("views/material-requests.js", "MaterialRequestsView", globals);
  view.canManage = true;
  assert.match(view.workStatus(mr("MR-1")), /class="pill|<span class="[^"]*pill/);
  assert.match(view.workStatus(mr("MR-2", { lines: [{ reserved_qty: "0", short: "2" }] })), /class="status-plain">Waiting for stock/);
  assert.match(view.workStatus(mr("MR-3", { status: "issued" })), /class="status-plain">Issued/);
  view.canManage = false;
  assert.match(view.workStatus(mr("MR-1")), /status-plain">Ready to issue/, "a person who cannot issue sees plain words");
});

test("material request page: one primary named Issue for production, the rest under More, History last", () => {
  const globals = world();
  const view = run("views/material-requests.js", "MaterialRequestsView", globals);
  const [primary, more] = view.recordActions(mr("MR-1"), 0, true);
  assert.match(primary, /btn btn-primary" data-mr="issue"/, "the primary sits on the trail card's status line");
  assert.match(primary, /aria-label="Issue for production"/);
  assert.equal(more.length, 2);
  assert.match(more.join(""), /data-mr="part"[^>]*><i [^>]*><\/i>Issue part/);
  assert.match(more[1], /class="btn btn-sm is-danger" data-mr="cancel"[^>]*><i [^>]*><\/i>Cancel request/, "the destructive action is red and last");
  assert.deepEqual(JSON.parse(JSON.stringify(view.recordActions(mr("MR-1", { status: "issued" }), 0, true))), ["", []]);
  assert.deepEqual(JSON.parse(JSON.stringify(view.recordActions(mr("MR-1"), 0, false))), ["", []]);
  const [type, id, own] = view.historySource({ ...mr("MR-1"), created_at: "2026-12-01T05:00:00Z", requester_name: "Asha", changes: [], purchases: [] });
  assert.deepEqual([type, id], ["material_request", "MR-1"]);
  assert.ok(Array.isArray(own));
});

const check = (no, extra = {}) => ({ no, mr_no: "MR-1", status: "proposed", order_no: "MO-7", product_name: "Pump 40", product_qty: "4",
  product_uom: "nos", need_by: "2026-12-20", short_lines: 1, source_kind: "production_order", trigger: "check",
  lines: [{ item_name: "Bolt", usable: "5", from_stock: "5", uncovered: "0", reserved_qty: "0" }], ...extra });

function checkView(can) {
  const globals = world({ can });
  const view = run("views/store-check.js", "StoreCheckView", globals);
  const box = { innerHTML: "", querySelector: () => null };
  globals.document.getElementById = () => box;
  globals.document.querySelector = () => null;
  return { view, box, globals };
}

test("stock checks: To confirm first, one Next step per row (Confirm for the store, View for others), no coverage chips", () => {
  const { view, box } = checkView(() => true);
  Object.assign(view, { checks: [check("SC-1"), check("SC-2", { status: "sent_back" })], confirmed: [], decided: [], canManage: true, coverageFilter: "" });
  view.list();
  assert.equal(view.coverageFilter, "pending");
  assert.match(box.innerHTML, /is-worklist/);
  assert.equal(rows(box.innerHTML).length, 1, "the To confirm tab holds the waiting check only");
  assert.match(box.innerHTML, /btn btn-sm btn-next" data-row-open="">Confirm</);
  assert.doesNotMatch(box.innerHTML, /btn-primary|From stock<\/span>|To buy<\/span>|>View check|Confirm check/);
  assert.match(box.innerHTML, /data-filter-key="all"/);
  assert.ok(box.innerHTML.indexOf('data-filter-key="all"') < box.innerHTML.indexOf('data-filter-key="pending"'), "All is first");
  view.canManage = false;
  view.coverageFilter = "all";
  view.list();
  for (const row of rows(box.innerHTML)) assert.match(row, />View</);
});

test("stock check page: Confirm is the one primary, named in full; Correct, Send back and Reject under More", () => {
  const { view } = checkView(() => true);
  const [primary, more] = view.headerActions(true);
  assert.match(primary, /btn btn-primary" id="scConfirm"/, "the status line's button");
  assert.match(primary, /aria-label="Confirm and set aside"/);
  assert.equal(more.length, 3);
  assert.match(more.join(""), /data-check-change/);
  assert.deepEqual(JSON.parse(JSON.stringify(checkView(() => false).view.headerActions(true))), ["", []]);
  const [type, id] = view.historySource(check("SC-1"));
  assert.deepEqual([type, id], ["stock_check", "SC-1"]);
});

test("neither store screen draws an Activity card or says Store check", () => {
  for (const file of ["views/material-requests.js", "views/store-check.js"]) {
    const text = source(file);
    assert.doesNotMatch(text, /title: "Activity"|UI\.activity\(|UI\.objectHeader\(|<h2>Activity/, file);
    assert.doesNotMatch(text.replace(/\/\*[\s\S]*?\*\//g, ""), /["'`>]Store check/, file);
  }
});
