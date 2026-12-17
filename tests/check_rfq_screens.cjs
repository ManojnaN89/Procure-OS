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
const stripModule = (text) => text.replace(/^import .*$/gm, "").replace(/^export (async function|function|const)/gm, "$1");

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
    assert.equal(labels.at(-1), "Action", `${tab}: Next step is last`);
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

test("the RFQ header: number, status once, five facts at most, then the trail card with Award as selected, the only primary, ending its status line", () => {
  const { view } = rfqView();
  view.awardAvailable = () => true;
  const html = view.recordHead(rfqRecord({ can_cancel: true, best_quote: { supplier: "Shree Wires", total: "185400.00" } }));
  assert.equal((html.match(/btn-primary/g) || []).length, 1);
  assert.match(html, /id="awardSelected"[^>]*disabled>Award as selected</);
  assert.doesNotMatch(html, /data-award-sum/, "no amount squeezed beside the button");
  assert.match(html, /<span class="rec-std-value"><span title="Best quote, delivered · Shree Wires">₹1,85,400\.00<\/span>/, "the amount is in the title line");
  assert.match(view.recordHead(rfqRecord({ estimate: "38400.00" })), /title="Estimate">₹38,400\.00/, "the estimate until there is a quote");
  assert.match(view.recordHead(rfqRecord({ status: "awarded" })), /rec-std-status"><span class="pill pill-approved/, "the status is always a badge");
  assert.match(html, /<\/header><div data-rfq-trail><section class="card fin-trail-card">/, "the trail card is under the header, in the hook the order refresh redraws");
  assert.doesNotMatch(html, /rec-train-compact|rec-std-trail/, "the old one-line trail is gone");
  assert.doesNotMatch(html.slice(0, html.indexOf("</header>")), /rec-train|btn-primary/, "no trail and no button in the header");
  assert.deepEqual([...html.matchAll(/rec-step-name"[^>]*>([^<]+)</g)].map((m) => m[1]), ["Request", "RFQ sent", "Quotes", "Award", "PO"]);
  assert.match(html, /<div class="fin-status-line"><p><b>Quotes are in<\/b> · 2 of 2 quoted<\/p><button[^>]*id="awardSelected"[^>]*disabled>Award as selected<\/button><\/div>/,
    "the sentence, then the button at its end");
  const waiting = view.recordHead(rfqRecord({ comparison: comparison({ quotes_received: 2, invited: 3, waiting_for: ["S3"] }), suppliers: [{ code: "S3", name: "Pune Copper" }] }));
  assert.match(waiting, /<b>Waiting for quotes<\/b> · 2 of 3 quoted · <span class="is-with">With Pune Copper<\/span>/);
  assert.match(waiting, /<li class="is-part" aria-current="step">[^]*Quotes[^]*2 of 3 in/, "the half-filled step says the count");
  const cancelled = view.recordHead(rfqRecord({ status: "cancelled" }));
  assert.match(cancelled, /<li class="is-stop">[^]*Cancelled/, "a cancelled RFQ ends at the red cross");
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
  Object.assign(view, { trialComparison: () => "", comparisonLines: () => "<p>quotes</p>", suppliersCard: () => "<p>suppliers</p>",
    draftsPanel: () => "", quoteForm: () => "" });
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
  assert.match(html, /<section class="rfq-reco"[^]*data-award-sum[^]*<table class="rfq-matrix"/, "the recommendation and the selection come above the table");
  assert.doesNotMatch(html, /max-width/, "the table fills the width");
  assert.match(html, /<div class="rfq-col-name" title="Shree">Shree<\/div>\s*<div class="rfq-col-state">/, "the supplier's name first, then its chips");
  assert.match(html, /data-preview-quote="Q-A"[^>]*>View quote</, "the quote is a small link in the header");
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

// ---- the quote grid, the replies read from email and Suppliers asked (rfq-kit.js, rfq-quotes.js, rfq-suppliers.js)

function quoteScreens() {
  const { view, globals } = rfqView();
  globals.UI.unit = (u) => u;
  globals.UI.quantity = (qty, uom) => `${qty} ${uom}`;
  globals.UI.loadStyles = () => {};
  globals.URLSearchParams = URLSearchParams;
  const kit = run("rfq-kit.js", "({ esc, money, senderWarning, quoteGrid, totalsBlock, wireLiveTotals })", globals, stripModule);
  const quotes = run("rfq-quotes.js", "({ install })", { ...globals, ...kit }, stripModule);
  const suppliers = run("rfq-suppliers.js", "({ install, choices })", { ...globals, ...kit, write: () => {} }, stripModule);
  quotes.install(view);
  suppliers.install(view);
  return { view, kit, choices: suppliers.choices };
}

const draft = (extra = {}) => ({ id: 1, supplier_code: "SUP-001", supplier_name: "Deccan Castings", subject: "Re: RFQ-1", intent: "quote", status: "pending",
  confidence: "0.95", problems: [], assumptions: ["the sender could not be authenticated"], check_notes: [],
  sender_warning: "Couldn't confirm this email came from the supplier's address. Check before using these prices.",
  valid_until: "2026-12-31", freight: "1200", packing_forwarding: "0",
  lines: [{ rfq_line_no: 1, name: "Copper wire", unit_price: "912", gst_rate: "18", discount_pct: "0", delivery_days: 5, delivery_on: "2026-12-14", notes: [] }], ...extra });

test("an emailed reply: every value sits under its own heading, quantity is the quantity asked, the sender check in plain words", () => {
  const { view } = quoteScreens();
  const r = rfqRecord({ drafts: [draft()], lines: [{ name: "Copper wire", line_no: 1, qty: "200", uom: "kg" }] });
  const html = view.draftsPanel(r);
  const heads = [...html.matchAll(/<th scope="col"[^>]*>([^<]+)</g)].map((m) => m[1]);
  assert.deepEqual(heads, ["Item", "Quantity", "Unit price ₹", "Discount %", "GST %", "Delivery date", "Line total"]);
  const row = html.split('<tr data-line="1"')[1].split("</tr>")[0];
  assert.equal((row.match(/<t[hd][ >]/g) || []).length, heads.length, "one cell per heading");
  const cells = row.split(/<t[hd][ >]/).slice(1);
  assert.match(cells[1], /200 kg/, "quantity: the quantity asked, not an input");
  assert.match(cells[2], /class="dPrice"[^]*value="912"/);
  assert.match(cells[3], /class="dDisc"[^]*value="0"/, "discount holds the discount, not the GST rate");
  assert.match(cells[4], /class="dGst"[^]*value="18"/);
  assert.match(cells[5], /type="date" class="dDays rfq-delivery-date" value="2026-12-14"/);
  assert.match(html, /class="rfq-sender-warn"[^]*Couldn't confirm this email came from the supplier's address/);
  assert.doesNotMatch(html, /could not be authenticated/, "the stored note is not shown as it was written");
  assert.match(html, /read as quote/);
  assert.match(html, /Valid until<\/dt><dd>31 Dec 2026|Valid until<\/dt><dd>[^<]+/);
  assert.ok(html.indexOf("draftDismiss") < html.indexOf("draftConfirm"), "Confirm is the last, primary button");
  assert.match(html, /class="btn btn-primary btn-sm draftConfirm"[^>]*>Confirm this quote</);
  assert.doesNotMatch(html, /<i(?![^>]*class="ti )/, "no italic element in the panel");
  assert.doesNotMatch(view.draftsPanel(rfqRecord({ drafts: [draft({ sender_warning: null })] })), /rfq-sender-warn/, "no warning when the sender passed");
});

test("an emailed reply with a value not confirmed in the document: the value is empty and must be typed, and the reply can be read again", () => {
  const { view } = quoteScreens();
  const unsure = draft({ problems: ["Price of Copper wire could not be confirmed in the document: enter it"],
    lines: [{ rfq_line_no: 1, name: "Copper wire", unit_price: null, gst_rate: "18", discount_pct: "0", delivery_days: null, delivery_on: null, to_enter: ["unit_price"], notes: [] }] });
  const r = rfqRecord({ drafts: [unsure], lines: [{ name: "Copper wire", line_no: 1, qty: "200", uom: "kg" }] });
  const html = view.draftsPanel(r);
  const cells = html.split('<tr data-line="1"')[1].split("</tr>")[0].split(/<t[hd][ >]/).slice(1);
  assert.match(cells[2], /class="dPrice"[^>]*value=""[^>]*required/, "the price is empty and required");
  assert.doesNotMatch(cells[4], /required/, "a value that was confirmed is not");
  assert.match(html, /could not be confirmed in the document: enter it/);
  assert.match(html, /class="btn btn-sm draftReread"[^>]*>Read again</);
  assert.match(view.draftsPanel(rfqRecord({ drafts: [draft({ status: "needs_person", lines: [] })] })), /draftReread/, "also when the reading failed");
  assert.doesNotMatch(view.draftsPanel(rfqRecord({ drafts: [draft()], comparison: { can_quote: false } })), /draftReread/, "only for a buyer who can enter quotes");
});

test("emailed replies are 'to check' only while the request takes quotes; after the award the panel does not say so", () => {
  const { view } = quoteScreens();
  const open = view.draftsPanel(rfqRecord({ drafts: [draft()] }));
  assert.match(open, /1 reply to check/);
  const closed = view.draftsPanel(rfqRecord({ status: "awarded", drafts: [draft(), draft({ id: 2 })] }));
  assert.match(closed, /2 replies that came in too late to count/);
  assert.doesNotMatch(closed, /to check|Nothing counts until you confirm it/);
});

test("entering a quote: plain columns with units, quantity offered starts at the quantity asked, totals come from the server", () => {
  const { view } = quoteScreens();
  const line = { rfq_line_no: 1, name: "Copper wire", qty: "200", uom: "kg", offers: [] };
  const r = rfqRecord({ suppliers: [{ code: "S1", name: "Shree", display_state: "Quoted" }, { code: "S2", name: "Pune", display_state: "Sent" }],
    quotes: [{ supplier_code: "S1" }], gst_rates: ["5", "18"], comparison: comparison({ lines: [line] }) });
  const html = view.quoteForm(r);
  for (const hook of ['id="quoteForm"', 'id="qSupplier"', 'name="qValid"', 'id="qTerms"', 'id="qFreight"', 'id="qPacking"', 'id="qInsurance"',
    'id="qOneOff"', 'id="qOneOffLabel"', 'id="qFreightBy"', 'id="qWarranty"', 'id="qBasis"', 'id="saveQuote"', 'id="cancelQuote"', 'id="quoteNote"']) {
    assert.ok(html.includes(hook), hook);
  }
  assert.match(html, /<th scope="col">Quantity offered<\/th><th scope="col" class="num">Unit price ₹<\/th>/);
  assert.match(html, /class="qQty"[^>]*value="200"[^>]*data-unit="kg" data-asked="200"/, "quantity offered starts at the quantity asked");
  assert.match(html, /class="qGst"[^>]*list="qGstRates"/);
  assert.match(html, /Shree · replaces the quote on file/);
  assert.match(html, /<tbody><tr data-line="1"/, "the first body row is an item (the walk-throughs fill it)");
  assert.match(html, /data-total="total"/);
  assert.doesNotMatch(html, /Price to enter|Offered quantity/);
});

test("Suppliers asked: sent, reminders, the reply, the quote and the portal link per supplier; the picker's rules are the server's", () => {
  const { view, choices } = quoteScreens();
  view.supplierQuoteAction = () => "";
  const r = rfqRecord({ sent_at: "2026-12-09T04:00:00+00:00", min_quotes: 3, can_add_supplier: true, category_name: "Raw materials",
    suppliers: [
      { code: "S1", name: "Deccan", invited_at: "2026-12-09T04:00:00+00:00", display_state: "Sent", reminders: 0 },
      { code: "S2", name: "Shree", invited_at: "2026-12-09T04:00:00+00:00", viewed_at: "2026-12-10T05:00:00+00:00", display_state: "Quoted", reminders: 2, last_reminded_at: "2026-12-11T05:00:00+00:00" }],
    quotes: [{ supplier_code: "S2", channel: "portal", received_at: "2026-12-10T06:00:00+00:00" }],
    drafts: [draft({ supplier_code: "S1" })],
    comparison: comparison({ suppliers: [{ code: "S2", total_compared: "185400.00" }] }),
    addable_suppliers: [{ code: "S3", name: "Gujarat", history: 2 }, { code: "S2", name: "Shree", history: 0 }],
    supplier_scores: { S3: "82.8" }, prospects_to_invite: [{ code: "S9", name: "Chakan", checked: false }],
    left_out_suppliers: [{ code: "S7", name: "Blocked Co", reason: "supplier is blocked" }] });
  const html = view.suppliersCard(r);
  assert.match(html, /Suppliers asked/);
  assert.doesNotMatch(html, /Invitation details/);
  assert.match(html, /Email reply to check/, "a reply waiting for the buyer");
  assert.match(html, /Quoted 10 Dec<\/span><small>portal/);
  assert.match(html, /Opened 10 Dec/);
  assert.match(html, /Not opened/);
  assert.match(html, /2 times<small>last 11 Dec/);
  assert.match(html, /₹1,85,400\.00/, "the quote with paise");
  assert.match(html, /data-rfq-action="add-supplier">Add supplier</);
  const picked = choices(r);
  assert.deepEqual(plain(picked.open.map((s) => [s.code, s.score])), [["S3", "82.8"]], "already asked is not offered again");
  assert.deepEqual(plain(picked.prospects.map((s) => s.code)), ["S9"], "a new supplier can be invited by a buyer");
  assert.deepEqual(plain(picked.closed.map((s) => [s.code, s.reason])), [["S1", "Already asked"], ["S2", "Already asked"], ["S7", "Supplier is blocked"]]);
  assert.equal(choices({ ...r, can_add_supplier: false, addable_suppliers: [], prospects_to_invite: [] }).any, false, "no Add supplier when the server allows none");
});
