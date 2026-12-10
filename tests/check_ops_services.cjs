// Service confirmations follow ui/STANDARDS.md: two work lists, one Next step per row, the form in a side panel.
// Run: node --test tests/check_ops_services.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = (file) => fs.readFileSync(path.join(__dirname, "../ui/js", file), "utf8");
const escapeHtml = (value) => String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const run = (file, name, globals) => vm.runInNewContext(source(file) + "\n" + name, globals, { filename: file });
const rupeeDigits = run("badges.js", "rupeeDigits", {});

function view(can = () => true) {
  const formatQty = (value) => String(Number(value));
  const base = { escapeHtml, rupeeDigits, formatQty, formatRupees: run("badges.js", "formatRupees", { rupeeDigits }),
    tidyMoney: run("badges.js", "tidyMoney", { rupeeDigits }), Router: { mayReadAutopilotLog: () => true },
    businessToday: () => "2026-12-09", document: { readyState: "loading", addEventListener() {} } };
  const UI = run("ui-kit.js", "UI", base);
  const DocTimeline = run("doc-timeline.js", "DocTimeline", { UI });
  const globals = { ...base, UI, DocTimeline, Auth: { can }, ReceivingView: { orderHref: (no) => `#/purchase-orders/${no}` }, API: {} };
  globals.OpsKit = run("views/ops-kit.js", "OpsKit", globals);
  return run("views/services.js", "ServicesView", globals);
}

const line = (extra = {}) => ({ po_no: "PO-9", line_no: 1, name: "Pump servicing", supplier: "Kaveri Works", ordered: "10", confirmed: "2",
  left: "8", uom: "hr", amount: "13876.80", need_by: "2026-12-23", invoice_state: "not_invoiced", ...extra });
const entry = (extra = {}) => ({ id: "SRN-1", po_no: "PO-9", line_no: 1, name: "Pump servicing", supplier: "Kaveri Works", qty: "2", uom: "hr",
  amount: "3469.20", on: "2026-12-05", status: "posted", can_reverse: true, ...extra });

test("services to confirm: a work list with Order, Service, Qty, Supplier, Needed by, Status, Value, Next step", () => {
  const html = view().toConfirm({ lines: [line(), line({ po_no: "PO-10", invoice_state: "held" })], entries: [] });
  assert.match(html, /is-worklist/);
  assert.deepEqual([...html.matchAll(/data-column="(\w+)" aria-label="([^"]*)"/g)].map((m) => m[2]),
    ["Order", "Service", "Qty", "Supplier", "Needed by", "Status", "Value", "Next step"]);
  const rows = html.split("<tr").filter((row) => row.includes("data-row-key"));
  assert.equal(rows.length, 2);
  for (const row of rows) {
    assert.equal(row.match(/btn btn-sm btn-next/g).length, 1);
    assert.match(row, /data-svc-open="PO-\d+-1"[^>]*>Confirm</);
    assert.doesNotMatch(row, /btn-primary|disabled/);
  }
  assert.match(html, /list-money[^>]*>₹13,876\.80</, "money in full with paise");
  assert.equal(html.match(/Invoice held/g).length >= 1, true);
  assert.match(rows[1], /class="pill[^"]*"[^>]*>[^<]*Invoice held/, "Invoice held is the only chip");
  assert.match(rows[0], /status-plain"[^>]*>Partly confirmed/, "2 of 10 hr confirmed: the service's own state");
  assert.match(view().toConfirm({ lines: [line({ confirmed: "0" })], entries: [] }), /status-plain">Not invoiced/);
});

test("services to confirm: no Value column for someone who may not see prices", () => {
  const html = view((permission) => permission !== "price.view").toConfirm({ lines: [line()], entries: [] });
  assert.doesNotMatch(html, /data-column="amount"/);
  assert.doesNotMatch(html, /13,876/);
});

test("your confirmations: View on every row, plain status, #svcDone kept", () => {
  const html = view().confirmations({ lines: [], entries: [entry(), entry({ id: "SRN-2", status: "reversed", can_reverse: false, reversed_on: "2026-12-06" })] });
  assert.match(html, /^<div id="svcDone">/);
  const rows = html.split("<tr").filter((row) => row.includes("data-row-key"));
  assert.equal(rows.length, 2);
  for (const row of rows) assert.match(row, /data-service-activity="SRN-\d"[^>]*>View</);
  assert.match(rows[0], /status-plain">Confirmed/);
  assert.match(rows[1], /status-plain"[^>]*>Reversed/);
  assert.match(html, /PO-9/, "the order number stays on the row");
  assert.doesNotMatch(html, /<input type="radio"/);
});

test("the page is titled Service confirmations and the old Confirm services card is gone", () => {
  const text = source("views/services.js");
  assert.match(text, /<h1>Service confirmations<\/h1>/);
  assert.doesNotMatch(text, /<h1>Confirm services/);
  assert.doesNotMatch(text, /title: "Activity"|UI\.activity\(|c3-service-head/);
});
