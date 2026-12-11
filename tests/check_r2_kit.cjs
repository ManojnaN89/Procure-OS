// Round 2 shared kit (11 Dec): one alignment rule by column type, the Action column, widths, the Supplier ID helpers,
// status words, the dashboard work list, the icon-strip menu CSS and the back-link breadcrumb.
// Run: node --test tests/check_r2_kit.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const ui = (file) => fs.readFileSync(path.join(__dirname, "../ui", file), "utf8");
const escapeHtml = (value) => String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const load = (file, name, globals = {}) => vm.runInNewContext(ui(`js/${file}`) + "\n" + name, globals, { filename: file });
const rupeeDigits = load("badges.js", "rupeeDigits");
const kit = (globals = {}) => load("ui-kit.js", "UI", {
  escapeHtml, rupeeDigits, formatRupees: load("badges.js", "formatRupees", { rupeeDigits }), tidyMoney: load("badges.js", "tidyMoney", { rupeeDigits }),
  Router: { mayReadAutopilotLog: () => true }, businessToday: () => "2026-12-09", document: { readyState: "loading", addEventListener() {} }, ...globals,
});

const alignOf = (html, key) => {
  const head = new RegExp(`<th[^>]*data-column="${key}"[^>]*class="([^"]*)"`).exec(html);
  const classes = head ? head[1].split(/\s+/) : [];
  return classes.includes("num") ? "end" : classes.includes("col-center") ? "center" : "start";
};

test("alignment by column type: text left, short values centred, money and quantities right", () => {
  const UI = kit();
  const pairs = { doc: "start", id: "start", person: "start", date: "center", month: "center", status: "center", count: "center",
    gstin: "center", next: "center", money: "end", qty: "end" };
  for (const [type, side] of Object.entries(pairs)) assert.equal(UI.columnAlign(type), side, type);
  assert.equal(UI.columnAlign(""), "start", "a plain text column is left");
  // untyped columns are worked out from their label
  const labels = { Status: "status", Due: "date", "Needed by": "date", Amount: "money", Quantity: "qty", GSTIN: "gstin", Month: "month",
    Items: "count", Lines: "count", Item: "", Supplier: "", Name: "" };
  for (const [label, type] of Object.entries(labels)) assert.equal(UI.columnType({ key: label.toLowerCase(), label }), type, label);
  assert.equal(UI.columnType({ key: "actions", label: "" }), "next");
});

test("a table puts the alignment on the whole column, header and cells, and the widths by type", () => {
  const UI = kit();
  const columns = [{ key: "no", label: "PO no.", type: "doc" }, { key: "item", label: "Item" }, { key: "qty", label: "Qty", type: "qty" },
    { key: "who", label: "Supplier", type: "person" }, { key: "by", label: "Requester", type: "person" }, { key: "due", label: "Delivery", type: "date" }, { key: "status", label: "Status", type: "status" },
    { key: "gstin", label: "GSTIN" }, { key: "amount", label: "Value", type: "money" }, UI.nextStepColumn()];
  const html = UI.dataTable({ label: "t", worklist: true, columns, rows: [{ key: "a", cells: { no: "PO-1", item: "Shaft", qty: "8 pcs", who: "Deccan",
    due: "2026-12-14", status: "x", gstin: "27AAAAA0000A1Z5", amount: "₹1.00", actions: UI.nextStep("Review") } }] });
  const side = { no: "start", item: "start", qty: "end", who: "start", due: "center", status: "center", gstin: "center", amount: "end", actions: "center", by: "start" };
  for (const [key, expected] of Object.entries(side)) {
    assert.equal(alignOf(html, key), expected, `${key} header`);
    const cell = new RegExp(`<td[^>]*data-column="${key}"[^>]*class="([^"]*)"`).exec(html);
    const classes = cell ? cell[1].split(/\s+/) : [];
    const got = classes.includes("num") ? "end" : classes.includes("col-center") ? "center" : "start";
    assert.equal(got, expected, `${key} cell`);
  }
  const W = UI.COLUMN_WIDTHS;
  const widths = [...html.matchAll(/<col(?: class="[^"]*")?(?: style="width:(\d+)px")?>/g)].map((m) => m[1] ? Number(m[1]) : null);
  assert.deepEqual(widths, [W.doc, null, W.qty, W.supplier, W.person, W.date, W.status, W.gstin, W.money, W.next], "only the item takes the rest");
  assert.deepEqual([W.doc, W.qty, W.date, W.status, W.money, W.person], [184, 88, 96, 152, 128, 120]);
  assert.equal(W.next, 96, "the Action column holds its longest button");
  assert.match(html, /<col class="col-person" style="width:120px">/, "a column of real people can hide on a narrow laptop");
  assert.doesNotMatch(html.match(/<col[^>]*width:232px[^>]*>/)[0], /col-person/, "a supplier is not a person: it never hides");
  assert.doesNotMatch(html, /data-column="who"[^>]*col-person/);
  const place = UI.dataTable({ label: "t", worklist: true, columns: [{ key: "p", label: "Place", type: "person" }], rows: [] });
  assert.doesNotMatch(place, /col-person/, "a place is not a person either");
});

test("the action column reads Action, the button is 64 px wide and 28 high, and the person hides below 1,400 px", () => {
  const UI = kit();
  assert.equal(UI.nextStepColumn().label, "Action");
  assert.equal(UI.nextStepColumn().width, UI.COLUMN_WIDTHS.next);
  const css = ui("css/standards.css");
  assert.match(css, /\.btn\.btn-next \{[^}]*min-inline-size: 64px[^}]*block-size: 28px/s);
  assert.match(css, /@media \(900px < width < 1400px\)[^}]*\.col-person \{ display: none; \}/s);
  const kitCss = ui("css/kit.css");
  assert.match(kitCss, /\.data-table :is\(th, td\)\.col-center[^}]*text-align: center/);
  assert.match(kitCss, /\.table-date \{ text-align: center/);
  assert.match(kitCss, /\[data-column="actions"\] \{ width: 1%; text-align: center/);
});

test("Supplier ID first on a list of suppliers, the name with the ID on hover on a list of documents", () => {
  const UI = kit();
  const column = UI.supplierIdColumn();
  assert.equal(column.label, "Supplier ID");
  assert.equal(column.type, "id");
  assert.equal(UI.supplierIdCell("SUP-001"), '<span class="suite-cell-text supplier-id" title="SUP-001">SUP-001</span>');
  assert.match(UI.supplierName("Deccan Castings", "SUP-001"), /title="SUP-001 · Deccan Castings">Deccan Castings</);
  assert.match(UI.supplierName("", ""), />—</);
  const vendors = ui("js/views/vendors.js");
  assert.ok(vendors.indexOf("UI.supplierIdColumn()") < vendors.indexOf('{ key: "supplier", label: "Supplier" }'), "the ID column comes first");
});

test("status words: the supplier's confirmation reads Confirmed, not 'Confirmed by supplier'", () => {
  const badges = load("badges.js", "({ SUPPLIER_CONFIRMATION })", { escapeHtml });
  assert.equal(badges.SUPPLIER_CONFIRMATION.confirmed.label, "Confirmed");
  assert.doesNotMatch(ui("js/badges.js"), /Confirmed by supplier/);
});

function board() {
  return load("views/home-board.js", "HomeBoard", { escapeHtml, plural: (n, w) => `${n} ${w}`, Auth: { can: () => false }, UI: {} });
}

test("the dashboard work list: the supplier of a document, the item for Operations, a dash where there is no supplier yet", () => {
  const view = board();
  assert.equal(view.second({ record: "PO-1", title: "Export carton", detail: "Western Packaging \u00b7 needed 8 Dec" }, "buyer"), "Western Packaging");
  assert.equal(view.second({ record: "PI-2", title: "Pune Copper Co.: Price above the order", detail: "INV-1 \u00b7 waiting" }, "finance"), "Pune Copper Co.");
  assert.equal(view.second({ record: "PAY-3", title: "Payment to Deccan Castings failed", detail: "Bank returned the transfer." }, "finance"), "Deccan Castings");
  assert.equal(view.second({ record: "PR-4", title: "Pump casing", detail: "1 line approved, not sourced" }, "buyer"), "", "a request has no supplier yet");
  assert.equal(view.second({ record: "PO-5", title: "Late: Copper winding wire", detail: "Shree Wires" }, "operations"), "Copper winding wire");
});

test("no chart on a dashboard: the charts live in board-charts.js and Reports", () => {
  const dashboard = ui("js/views/home-board.js");
  assert.doesNotMatch(dashboard, /weeksChart|hbarsChart|lineChart|<svg|charts\(data/);
  assert.match(ui("js/views/board-charts.js"), /const BoardCharts/);
  assert.match(ui("js/views/reports.js"), /BoardCharts\.render/);
  assert.match(ui("index.html"), /js\/views\/board-charts\.js/);
  assert.doesNotMatch(ui("js/views/home-board.js"), /hb-recs|Recommendations/, "the violet recommendations box is gone");
});

test("the collapsed side menu is an icon strip, the Finance menu has Period close, the breadcrumb is a back link", () => {
  const layout = ui("css/layout.css");
  const rail = layout.slice(layout.indexOf("collapsed: an icon strip"), layout.indexOf(".suite-nav-sub[popover] {"));
  assert.match(rail, /> span:not\(\.nav-count\)[^{]*\{ display: none; \}/, "the names hide");
  assert.doesNotMatch(rail, /:is\(\.nav-item, \.sidebar-label[^)]*\) \{ display: none; \}/, "the items stay");
  assert.match(rail, /\.nav-count \{[^}]*width: 8px; height: 8px/s, "a badge is a small dot");
  const nav = ui("js/nav.js");
  assert.match(nav, /menu\.key === "budgets-period-close"[^\n]*financeView/);
  assert.match(nav, /label: "Period close"/);
  assert.match(nav, /class="crumb-back"[\s\S]{0,200}ti-chevron-left/);
  assert.match(nav, /querySelector\("\.back-link"\)\) return hide\(\)/, "never two back links");
  assert.match(ui("js/ui-kit.js"), /class="back-link"[^`]*ti-chevron-left/);
});
