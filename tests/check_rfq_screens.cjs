// The buyer's RFQ screens: the list (one Next step per row), the record header (one primary, the trail, More), the quote
// comparison (item rows with picks, Meets / Deviation, Award all) and the award selection.
// Run: node --test tests/check_rfq_screens.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { world, listProblems } = require("./ops_support.cjs");

const source = (file) => fs.readFileSync(path.join(__dirname, "../ui/js/views", file), "utf8");
const run = (file, name, globals, prepare) => vm.runInNewContext(prepare(source(file)) + "\n" + name, globals, { filename: file });
const stripModule = (text) => text.replace(/^import .*$/gm, "").replace(/^export (async )?function/gm, "$1function");

const plain = (value) => JSON.parse(JSON.stringify(value));
const money = (value) => `₹${Number(value).toLocaleString("en-IN", { minimumFractionDigits: 2 })}`;

/** The real RfqsView (without its lazy installs) on the real kit, with the few globals it reads. */
function rfqView(can = ["rfq.create", "rfq.send"], extra = {}) {
  const globals = world({ can, extra: { statusBadge: String, Nav: {}, Why: {}, DocTimeline: undefined, window: { location: { hash: "#/rfqs/RFQ-1" } }, ...extra } });
  globals.UI.money = (value) => money(value);
  globals.UI.quoteDeadline = (_at, due) => `${due}, 11:59 pm`;
  globals.DocTimeline = { tab: (path) => ({ key: "history", label: "History", html: `<div data-history="${path}"></div>` }) };
  const view = run("rfqs.js", "RfqsView", globals, (text) => text.split("const rfqComparisonReady")[0]);
  return { view, globals };
}

const row = (extra) => ({ id: "RFQ-1", status: "sent", lines: [{ name: "Copper wire", qty: "200", uom: "kg" }], quote_count: 1, vendor_count: 3,
  due_date: "2026-12-15", replies: [], order_nos: [], ...extra });

test("the RFQ list is a work list: Value and Supplier are two columns, Next step is last, one soft button per row", () => {
  const { view, globals } = rfqView();
  const rows = [row({ id: "RFQ-1", status: "draft", waiting_to_send: true }),
    row({ id: "RFQ-2", ready_to_award: true, best_quote: { supplier: "Shree Wires", total: "185400.00" } }),
    row({ id: "RFQ-3", can_remind: true, replies: [{ state: "Sent" }], estimate: "38400.00" }),
    row({ id: "RFQ-4", status: "awarded", order_nos: ["PO-1"], best_quote: { supplier: "Pune Copper", total: "99000" } })];
  for (const tab of ["to_send", "open", "compare", "award", "awarded", "all"]) {
    const columns = view.listColumns(tab);
    const labels = columns.map((column) => column.label);
    assert.ok(labels.includes("Value") && labels.includes("Supplier"), `${tab}: Value and Supplier are separate columns`);
    assert.equal(labels.at(-1), "Next step", `${tab}: Next step is last`);
    const html = globals.UI.dataTable({ label: "RFQs", worklist: true, open: true, columns,
      rows: rows.map((r) => ({ key: r.id, values: { amount: view.listValue(r) }, cells: view.listCells(r, tab) })) });
    assert.deepEqual(listProblems(html, { rows: 4 }), [], tab);
    assert.doesNotMatch(html, /<(?:a|button)[^>]*btn[^>]*>[^<]*PO-1/, `${tab}: no PO number in a button`);
  }
  assert.match(view.listCells(rows[1], "compare").amount, /₹1,85,400\.00/, "the best quote's total, with paise");
  assert.match(view.listCells(rows[2], "open").amount, /title="Estimate"/, "the estimate says so on hover until there is a quote");
  assert.equal(view.listCells(rows[3], "awarded").due, "", "no quote date on an awarded row");
});

test("the Next step verb: Review a draft, Compare when quotes are ready, Remind while waiting, else View", () => {
  const { view } = rfqView();
  const verb = (r) => view.rowStep(r).match(/>([A-Za-z]+)</)[1];
  assert.equal(verb(row({ status: "draft" })), "Review");
  assert.equal(verb(row({ ready_to_award: true })), "Compare");
  assert.equal(verb(row({ can_remind: true, replies: [{ state: "Viewed" }] })), "Remind");
  assert.equal(verb(row({ can_remind: false, replies: [{ state: "Sent" }] })), "View");
  assert.equal(verb(row({ status: "award_proposed" })), "View");
  assert.equal(verb(row({ status: "awarded" })), "View");
  assert.match(view.rowStep(row({ can_remind: true, replies: [{ state: "Sent" }] })), /data-rfq-list-reminder/, "Remind keeps its hook");
});

const comparison = (extra = {}) => ({ quotes_received: 2, invited: 2, waiting_for: [], can_award: true, can_quote: true, lines: [], suppliers: [],
  min_quotes: 2, basis: "", ...extra });
const rfqRecord = (extra = {}) => ({ id: "RFQ-1", status: "sent", kind: "request", category_name: "Raw materials", request_no: "PR-1",
  delivery_location_name: "Plant", due_date: "2026-12-15", lines: [{ name: "Copper wire", line_no: 1, need_by: "2026-12-20", qty: "200" }],
  suppliers: [], comparison: comparison(), negotiation: null, ...extra });

test("the RFQ header: number, status once, five facts at most, the one-line trail, Award as selected the only primary", () => {
  const { view } = rfqView();
  view.awardAvailable = () => true;
  const html = view.recordHead(rfqRecord({ can_cancel: true }));
  assert.equal((html.match(/btn-primary/g) || []).length, 1);
  assert.match(html, /id="awardSelected"[^>]*disabled>Award as selected</);
  assert.match(html, /data-award-sum/);
  assert.match(html, /<div data-rfq-trail>/, "the trail has the hook the order refresh redraws");
  assert.match(html, /rec-train-compact/);
  assert.ok((html.match(/<dt>/g) || []).length <= 5);
  assert.equal((html.match(/Open for quotes|Ready to award/g) || []).length, 1, "the status is said once");
});

test("under More: Extend deadline, Add supplier, Resend RFQ, Download comparison and Cancel RFQ, each only when the server allows it", () => {
  const { view } = rfqView();
  const names = (r) => plain(view.moreActions(r).map((item) => item.replace(/<[^>]+>/g, "")));
  assert.deepEqual(names(rfqRecord({ can_add_supplier: true, can_resend: true, can_cancel: true })),
    ["Extend deadline", "Add supplier", "Resend RFQ", "Download comparison (Excel)", "Cancel RFQ"]);
  assert.deepEqual(names(rfqRecord()), ["Extend deadline", "Download comparison (Excel)"]);
  const draft = names(rfqRecord({ status: "draft", proposal_id: 7, can_cancel: true }));
  assert.deepEqual(draft, ["Preview supplier letters", "Cancel RFQ"], "a draft has no extend or download");
  const html = view.recordHead(rfqRecord({ status: "draft", proposal_id: 7 }));
  assert.doesNotMatch(html, /btn-primary/, "a draft has no primary in the header: the letters come before the send");
});

test("the three tabs are Quotes, Documents and History; the old ones lead to them; a draft opens on Documents", () => {
  const { view, globals } = rfqView();
  view.awardAvailable = () => false;
  Object.assign(view, { trialComparison: () => "", comparisonLines: () => "<p>quotes</p>", suppliersCard: () => "<p>suppliers</p>" });
  globals.Router.context = { params: {} };
  const tabs = (r) => [...view.page(r).matchAll(/role="tab"[^>]*data-tab="(\w+)"/g)].map((m) => m[1]);
  assert.deepEqual(tabs(rfqRecord()), ["quotes", "documents", "history"]);
  assert.deepEqual(view.TAB_ALIASES.items, "quotes");
  assert.equal(view.TAB_ALIASES.activity, "history");
  assert.equal(view.TAB_ALIASES.tracker, "history");
  assert.match(view.page(rfqRecord({ status: "draft" })), /id="rfqTabs-tab-documents"[^>]*aria-selected="true"/);
  assert.match(view.page(rfqRecord()), /data-history="\/api\/rfqs\/RFQ-1\/timeline"/);
});

// ---- the award selection (rfq-award.js) and the comparison (rfq-matrix.js)

const award = (globals) => run("rfq-award.js", "({ splitPlan, defaultPick, entriesOf, planWords })", globals, stripModule);

test("the recommendation is picked to begin with: one supplier, the split the server recommends, or nothing", () => {
  const globals = world({ extra: { saveAward: () => {} } });
  globals.UI.quantity = (qty, uom) => `${qty} ${uom}`;
  const { splitPlan, defaultPick, entriesOf, planWords } = award(globals);
  const view = { offerChoice: (line, offer) => ({ eligible: offer.qty_offered == null }), supplierName: (r, code) => ({ A: "Shree", B: "Pune" })[code] };
  const single = { rfq_line_no: 1, name: "Cable", qty: "100", uom: "m", recommended: "A", offers: [{ supplier_code: "A" }, { supplier_code: "B" }] };
  const split = { rfq_line_no: 2, name: "Copper", qty: "600", uom: "kg", recommended: null, split: { worthwhile: true, saving: "2300.00",
    parts: [{ supplier_code: "B", qty: "400" }, { supplier_code: "A", qty: "200" }] }, offers: [{ supplier_code: "A" }, { supplier_code: "B", qty_offered: "400" }] };
  const none = { rfq_line_no: 3, name: "Seal", qty: "5", uom: "pcs", recommended: null, offers: [{ supplier_code: "A" }] };
  const stop = { ...single, supplier_allocation: { status: "stop", parts: [] } };
  assert.deepEqual(JSON.parse(JSON.stringify(defaultPick(view, single))), { code: "A" });
  assert.deepEqual(JSON.parse(JSON.stringify(defaultPick(view, split))), { split: [["B", "400"], ["A", "200"]] });
  assert.equal(defaultPick(view, none), null);
  assert.equal(defaultPick(view, stop), null, "when the supplier limit cannot be met the buyer chooses");
  assert.equal(splitPlan(single), null);
  const r = { comparison: { lines: [single, split] } };
  const picks = new Map([[1, defaultPick(view, single)], [2, defaultPick(view, split)]]);
  assert.deepEqual(plain(entriesOf(r, picks).map((e) => [e.line.name, e.offer.supplier_code, e.qty])), [["Cable", "A", "100"], ["Copper", "B", "400"], ["Copper", "A", "200"]]);
  assert.match(planWords(view, r, [split]), /Pune 400 kg \+ Shree 200 kg.*saves ₹/);
  assert.match(planWords(view, r, [single]), /Recommended:<\/strong> Shree$/);
});

function matrix(can = ["rfq.create", "rfq.send"]) {
  const { view, globals } = rfqView(can, { DashKit: { paise: (value) => BigInt(String(value).replace(".", "")) }, CSS: { escape: String } });
  globals.UI.wholeMoney = (value) => `₹${Number(value).toLocaleString("en-IN")}`;
  globals.UI.unit = (u) => u;
  globals.UI.quantity = (qty, uom) => `${qty} ${uom}`;
  globals.Why.deliverySummary = (_fact, days) => ({ offset: days - 3, text: days > 3 ? "late" : "on time" });
  const award = run("rfq-award.js", "({ splitPlan, wirePicks })", globals, stripModule);
  const mx = run("rfq-matrix.js", "({ comparison, install })", { ...globals, ...award }, stripModule);
  return { view, comparison: mx.comparison, install: mx.install };
}

const offer = (code, name, price, extra = {}) => ({ supplier_code: code, supplier_name: name, quote_no: `Q-${code}`, net_price: price, value: String(price * 100),
  counts: true, compliant: true, checks: [{ name: "Quote valid", pass: true, detail: "" }], flags: [], delivery_days: 2, qty_offered: null, ...extra });
const quote = (code, name, total, extra = {}) => ({ code, name, quote_no: `Q-${code}`, total_compared: total, goods_value: total, freight: "0", packing_forwarding: "0",
  total_gst: "0", lines_quoted: 1, channel: "entered", payment_days: 30, ...extra });

test("the comparison has item rows with a pick per supplier, Meets or Deviation per supplier, and no primary button", () => {
  const { view, comparison } = matrix();
  const line = { rfq_line_no: 1, name: "Copper wire", qty: "100", uom: "kg", need_by: "2026-12-20", recommended: "A", offers: [
    offer("A", "Shree", 86), offer("B", "Pune", 85, { qty_offered: "60", compliant: false, flags: [],
      checks: [{ name: "Delivers by the due date", pass: false, detail: "delivers 16 days after" }] })] };
  const r = rfqRecord({ suppliers: [{ code: "A", name: "Shree" }, { code: "B", name: "Pune" }],
    comparison: comparison_({ lines: [line], suppliers: [quote("A", "Shree", "8600"), quote("B", "Pune", "5100")] }) });
  view.awardAvailable = () => true;
  const html = comparison.call(view, r);
  assert.match(html, /<tr class="rfq-section"><th[^>]*>Items</, "the items come first");
  assert.match(html, /data-pick data-pick-kind="single" data-line="1"\s+data-supplier="A"/, "a supplier offering the whole quantity can be picked");
  assert.doesNotMatch(html, /data-supplier="B" data-label="Award"/, "a part-quantity offer has no whole-item pick");
  assert.match(html, /60 of 100 kg/);
  assert.match(html, /Meets what we asked/);
  assert.match(html, /✓ Meets/);
  assert.match(html, /⚠ Deviation/);
  assert.doesNotMatch(html, /Must-haves/);
  assert.equal((html.match(/data-award-supplier=/g) || []).length, 2);
  assert.match(html, /Award all to this supplier/);
  assert.doesNotMatch(html, /btn-primary/, "the one primary button is Award as selected, in the header");
  assert.match(html, /data-recommended/, "the recommended supplier's column is marked, not coloured");
  assert.match(html, /data-rfq-plan/);
});

function comparison_(extra) {
  return { quotes_received: 2, invited: 2, waiting_for: [], can_award: true, can_quote: true, min_quotes: 2, basis: "", method: "total_cost",
    weights: {}, counting: 2, ...extra };
}

test("an RFQ with no quote yet shows the items asked for; the supplier limit note is shown as the server wrote it", () => {
  const { view, comparison } = matrix();
  const empty = rfqRecord({ comparison: comparison_({ quotes_received: 0, lines: [], suppliers: [] }),
    lines: [{ line_no: 1, name: "Copper wire", qty: "200", uom: "kg", need_by: "2026-12-20", estimate: "5000.00" }] });
  const html = comparison.call(view, empty);
  assert.match(html, /No quotes received yet/);
  assert.match(html, /Copper wire/);
  assert.match(comparison.call(view, { ...empty, status: "draft" }), /Quotes can come in once the request is sent/);
  const line = { rfq_line_no: 1, name: "Copper wire", qty: "100", uom: "kg", recommended: null, offers: [offer("A", "Shree", 86)] };
  const limited = rfqRecord({ suppliers: [{ code: "A", name: "Shree" }],
    comparison: comparison_({ lines: [line], suppliers: [quote("A", "Shree", "8600")], supplier_limit_note: "Three suppliers would not cover every item" }) });
  view.awardAvailable = () => true;
  assert.match(comparison.call(view, limited), /data-supplier-limit>Three suppliers would not cover every item</);
});
