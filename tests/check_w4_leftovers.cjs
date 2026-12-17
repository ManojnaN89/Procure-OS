// Wave 4 leftovers (owner 12 Dec): the Buyer's purchase order list at 1366 (item name only with its code on hover, the
// supplier at the kit width, the other columns sized so nothing is clipped, one same-size Next step button per row).
// Run: node --test tests/check_w4_leftovers.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const ui = (file) => fs.readFileSync(path.join(__dirname, "../ui", file), "utf8");
const load = (file, name, globals = {}) => vm.runInNewContext(ui(`js/${file}`) + "\n" + name, globals, { filename: file });

function orders() {
  const badges = load("badges.js", "({ escapeHtml, escapeText, rupeeDigits, formatQty, formatRupees, businessToday })", { document: {} });
  const escapeHtml = badges.escapeHtml;
  const UI = load("ui-kit.js", "UI", { ...badges, document: { readyState: "loading", addEventListener() {} } });
  const words = load("badges.js", "({ supplierConfirmation, partialStatus, receivedProgress, SUPPLIER_CONFIRMATION })", { escapeHtml });
  const view = load("views/purchase-orders.js", "PurchaseOrdersView", { UI, escapeHtml, escapeText: badges.escapeText, Terms: { plain: String }, ...words,
    Auth: { can: () => true }, Router: { mayReadAutopilotLog: () => true }, FOLLOW_UP: "Follow up",
    plural: (number, noun) => `${number} ${noun}${number === 1 ? "" : "s"}`, formatQty: String });
  return { view, UI };
}

const row = { id: "PO-CKN-2627-00070", status: "sent", supplier: "Shree Wires and Electricals Pvt Ltd", supplier_code: "SUP-004",
  amount: "30585.60", line_count: 3, first_item: { name: "Copper winding wire", code: "RM-08", qty: "30", uom: "kg" } };

test("purchase orders: the item cell is the name only, with its code and the other lines on hover", () => {
  const { view } = orders();
  const cell = view.listRow(row, false, "open").cells.item;
  assert.match(cell, />Copper winding wire<\/span>$/);
  assert.match(cell, /title="Copper winding wire \(RM-08\) and 2 more lines"/);
  assert.doesNotMatch(cell, /\+2 more|RM-08</, "neither the code nor '+2 more' is written in the cell");
  const one = view.listRow({ ...row, line_count: 1 }, false, "open").cells.item;
  assert.match(one, /title="Copper winding wire \(RM-08\)"/);
});

test("purchase orders: the Autopilot star stays in front of the name and its note leads the hover", () => {
  const { view } = orders();
  const cell = view.listRow({ ...row, automatic_issue: "autopilot", touchless: true, autopilot_release: { state: "sent" } }, false, "open").cells.item;
  assert.match(cell, /title="Issued by Autopilot\. Copper winding wire \(RM-08\) and 2 more lines">[\s\S]*Copper winding wire<\/span>$/);
});

test("purchase orders: the supplier and status keep the kit widths; the rest add up to leave the item room at 1366", () => {
  const { view, UI } = orders();
  const columns = view.columns();
  const width = (key) => columns.find((c) => c.key === key).width ?? UI.COLUMN_WIDTHS[UI.columnType(columns.find((c) => c.key === key))];
  assert.equal(width("supplier"), UI.COLUMN_WIDTHS.supplier, "the supplier column is the kit's 232 px");
  assert.equal(width("status"), UI.COLUMN_WIDTHS.status);
  const fixed = columns.filter((c) => c.key !== "item").reduce((sum, c) => sum + width(c.key), 0);
  // the list card is 1,029 px at 1366 with the menu open; the bulk Send column adds 36 px when an order is ready to send
  assert.equal(1028 - fixed, 108, "the item keeps 108 px at 1366 (measured card 1,028 px)");
  assert.ok(1028 - 36 - fixed >= 64, "and still a readable start of the name with the bulk select column");
  assert.ok(width("actions") >= 80 + 16, "the 80 px button and its cell padding fit the Action column");
});

test("purchase orders: every row's one button is the same size whatever the verb", () => {
  const { view } = orders();
  const follow = view.stepCell({ ...row, deliveryLate: true, status: "acknowledged" });
  const viewOnly = view.stepCell({ ...row, status: "closed" });
  for (const html of [follow, viewOnly]) assert.match(html, /class="btn btn-sm btn-next po-step"/);
  assert.match(follow, />Follow up</);
  assert.match(viewOnly, />View</);
  const css = ui("css/buying.css");
  assert.match(css, /\.btn\.btn-next\.po-step \{ inline-size: 80px; min-inline-size: 80px;/);
});
