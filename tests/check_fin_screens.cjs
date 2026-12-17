// Finance: invoices, To pay, payment runs and bank account checks on the screen standard.
// (Reconciliation and close: check_fin_recon.cjs. Dashboard, Budgets and Reports: check_fin_manager.cjs.)
// Run: node --test tests/check_fin_screens.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const { world, load, listProblems } = require("./ops_support.cjs");

// The verbs a Finance row may carry: the shared ones of STANDARDS.md plus the lane's own (Match, Add to run, Verify, Confirm).
const VERBS = ["Review", "View", "Match", "Add to run", "Verify", "Confirm", "Follow up"];
const source = (file) => fs.readFileSync(path.join(__dirname, "../ui/js/views", file), "utf8");
// the code that makes words people read: comment lines left out
const shown = (file) => source(file).split("\n").filter((line) => !/^\s*(\/\/|\*|\/\*)/.test(line)).join("\n");
const verbsOf = (html) => [...html.matchAll(/btn-next"[^>]*>([^<]+)</g)].map((m) => m[1]);
const rowsOf = (html) => html.split('<tr role="row" data-row-key').length - 1;
const terms = { plain: (value) => String(value ?? "").replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()) };

/** A stand-in element: keeps what a view writes into it, hands back the same child for the same selector. */
function stub() {
  const children = new Map();
  return {
    innerHTML: "", isConnected: true, firstElementChild: {}, dataset: {}, hidden: false, textContent: "", value: "",
    querySelector(selector) { if (!children.has(selector)) children.set(selector, stub()); return children.get(selector); },
    querySelectorAll: () => [], addEventListener() {}, closest: () => null, setAttribute() {}, removeAttribute() {}, focus() {},
  };
}
const chipsOf = (html) => [...html.matchAll(/data-filter-key="(\w+)"[^>]*>\s*([^<]+?)\s*<span>(\d+)<\/span>/g)].map((m) => `${m[1]}:${m[2]}:${m[3]}`);

function finance({ can = ["invoice.view", "invoice.book", "invoice.match", "payment.view", "payment.propose", "supplier.verify_bank", "tds.confirm"] } = {}) {
  const globals = world({ can, extra: { URLSearchParams, Event, Terms: terms, statusBadge: (value) => value, TrackerTab: {}, AppConfig: {} } });
  const { UI } = globals;
  globals.Router.rememberFilters = (values) => { globals.remembered = values; };
  UI.label = (_, word) => word;
  globals.FinKit = load("views/fin-kit.js", "FinKit", globals);
  const Invoices = load("views/invoices.js", "InvoicesView", globals);
  globals.InvoicesView = Invoices;
  const Payments = load("views/payments.js", "PaymentsView", globals);
  globals.PaymentsView = Payments;
  const Pay = load("views/finance-payments.js", "FinancePayments", globals);
  return { UI, Invoices, Payments, Pay, globals };
}

const invoice = (extra = {}) => ({ id: "PI-1", type: "invoice", kind: "po", supplier: "Deccan Castings", supplier_code: "S1", number: "INV-9",
  date: "2026-12-01", received_on: "2026-12-01", due_date: "2026-12-30", total: "13876.80", status: "approved", queue: "other", orders: ["PO-1"], ...extra });

// What the register reads besides itself: the invoices in To pay (null when the role may not read it) and the payments the bank returned.
const facts = (extra = {}) => ({ toPay: null, returned: new Map(), ...extra });
const priceHold = (extra = {}) => invoice({ queue: "hold", status: "blocked", block: "price", buyer: "Neha Kulkarni",
  block_why: { words: "Price above the order", cause: "price_variance", waiting_for: "Buyer", detail: "6% over" }, ...extra });

test("invoices: one column order on every tab, Invoice no. first, Action last, money with paise, one soft button per row", () => {
  const { UI, Invoices } = finance();
  const columns = Invoices.listColumns();
  assert.deepEqual([...columns.map((column) => column.label)], ["Invoice no.", "Supplier", "Supplier's no.", "Due", "Status", "Amount", "Action"]);
  const ready = facts({ toPay: new Set(["PI-4"]) });
  const rows = [invoice({ queue: "new", to_check: true, status: "received" }),
    invoice({ id: "PI-2", queue: "hold", status: "blocked", block_why: { words: "GSTIN does not match", waiting_for: "Supplier", detail: "wrong GSTIN" } }),
    invoice({ id: "PI-3", due_date: "2026-12-01" }), invoice({ id: "PI-4" }), priceHold({ id: "PI-5" })].map((r) => Invoices.listRow(r, ready, "open"));
  const html = UI.dataTable({ label: "Invoices", worklist: true, open: true, columns, rows });
  assert.deepEqual(listProblems(html, { rows: 5 }), []);
  assert.deepEqual([...verbsOf(html)], ["Confirm", "Follow up", "View", "Add to run", "View"]);
  assert.match(html, /<span class="list-money" data-money-paise>₹13,876.80<\/span>/);
  assert.match(html, /data-value="2026-12-30"><span>30 Dec<\/span><\/td>/, "a short date");
  assert.match(html, /data-value="2026-12-01"><span class="is-late">1 Dec<\/span><\/td>/, "a due date past today is red");
  assert.match(html, /href="#\/payments\?view=to-pay"[^>]*>Add to run</, "Add to run goes to To pay");
  assert.ok(verbsOf(html).every((verb) => [...VERBS, "Add to run"].includes(verb)));
  assert.doesNotMatch(html, /Supplier ID/, "a document list shows the supplier's name, with the ID on hover");
  assert.match(html, /title="Deccan Castings · S1 · PO-1"/);
});

test("invoices: a chip only where Finance must act; a price hold sits with the buyer in plain words; the hold's reason is on hover", () => {
  const { Invoices } = finance();
  const held = invoice({ queue: "hold", status: "blocked", block_why: { words: "GSTIN does not match", waiting_for: "Supplier", detail: "wrong GSTIN" } });
  assert.deepEqual({ ...Invoices.rowState(held, facts()) }, { word: "On hold", act: true, tone: "held", reason: "GSTIN does not match: wrong GSTIN" });
  const html = (state) => finance().UI.statusChip(state.word, state.tone, { act: state.act, reason: state.reason });
  assert.match(html(Invoices.rowState(held, facts())), /title="GSTIN does not match: wrong GSTIN" class="pill pill-held[^>]*>On hold</);
  // the price hold is the buyer's: Finance sees "On hold", no chip, no button but View
  const price = priceHold();
  assert.equal(Invoices.rowState(price, facts()).act, false);
  assert.match(Invoices.rowState(price, facts()).reason, /^With Neha Kulkarni\. Price above the order: 6% over$/);
  assert.match(html(Invoices.rowState(price, facts())), /class="status-plain" title="With Neha Kulkarni[^"]*">On hold</);
  assert.equal(Invoices.holdOwner(price).name, "Neha Kulkarni");
  assert.equal(Invoices.holdOwner(held).elsewhere, false);
  // an approved invoice is plain words; in To pay or not decides "In a payment run"
  assert.match(html(Invoices.rowState(invoice(), facts())), /class="status-plain"[^>]*>Approved for payment</);
  assert.match(html(Invoices.rowState(invoice(), facts({ toPay: new Set(["PI-1"]) }))), /class="status-plain"[^>]*>Approved for payment</);
  assert.match(html(Invoices.rowState(invoice(), facts({ toPay: new Set() }))), /class="status-plain">In a payment run</);
  // a payment the bank returned is the one thing on an approved invoice someone must act on
  const returned = facts({ returned: new Map([["PI-1", { payment: "PAY-7", reason: "IFSC does not match", date: "2026-12-05" }]]) });
  assert.equal(Invoices.rowState(invoice(), returned).word, "Returned by the bank");
  assert.equal(Invoices.rowState(invoice(), returned).act, true);
  assert.match(html(Invoices.rowState(invoice(), returned)), /pill-rejected[^>]*>Returned by the bank</);
  assert.match(Invoices.rowState(invoice(), returned).reason, /PAY-7 returned 5 Dec: IFSC does not match/);
  assert.equal(Invoices.nextVerb(invoice(), returned), "Review");
});

test("invoices: waiting for goods is plain On hold with the reason on hover, has its own tab, and is in no work list", () => {
  const { Invoices } = finance();
  const waiting = invoice({ queue: "waiting", status: "blocked", buyer: "Neha Kulkarni", block_why: { words: "Waiting for goods", waiting: true, waiting_for: "Store" } });
  assert.equal(Invoices.waitingForGoods(waiting), true);
  const state = Invoices.rowState(waiting, facts());
  assert.equal(state.word, "On hold");
  assert.equal(state.act, false, "not a fault of the invoice: no chip");
  assert.match(state.reason, /Waiting for goods\. Matched again by itself when the goods arrive\.$/);
  assert.equal(Invoices.nextVerb(waiting, facts()), "View");
  assert.deepEqual([...Invoices.INBOX_TABS], ["open", "new", "hold", "waiting", "topay", "all"]);
  assert.deepEqual([...Invoices.INBOX_TABS.map((key) => Invoices.VIEWS[key].label)], ["Open", "New", "On hold", "Waiting for goods", "To pay", "All"]);
  assert.equal(Invoices.VIEWS.new.rows(waiting), false);
  assert.equal(Invoices.VIEWS.hold.rows(waiting), false);
  assert.equal(Invoices.VIEWS.waiting.rows(waiting), true);
  assert.equal(Invoices.VIEWS.all.rows(waiting), true);
  assert.equal(Invoices.VIEWS.open.rows(invoice({ status: "paid" })), false, "the register opens on what is still open");
  assert.equal(Invoices.requestedView({}).tab, "open");
  assert.equal(Invoices.requestedView({ filter: "wait_receipt" }).tab, "waiting");
  assert.equal(Invoices.requestedView({ filter: "paid" }).status, "paid");
  assert.doesNotMatch(source("invoices.js"), /status === "blocked"\)\.length|filter\([^)]*status === "blocked"/, "the client never recounts held invoices");
});

test("invoices: the verb says what the person does: Confirm, Follow up, Review, Add to run, View", () => {
  const { Invoices } = finance();
  assert.equal(Invoices.nextVerb(invoice({ to_check: true, queue: "new" }), facts()), "Confirm");
  assert.equal(Invoices.nextVerb(invoice({ to_check: true, queue: "new", goods_arrived: true }), facts()), "Review");
  assert.equal(Invoices.nextVerb(invoice({ queue: "hold", status: "blocked" }), facts()), "Follow up");
  assert.equal(Invoices.nextVerb(priceHold(), facts()), "View", "a price hold is the buyer's: Finance only looks");
  assert.equal(Invoices.nextVerb(invoice(), facts()), "View");
  assert.equal(Invoices.nextVerb(invoice(), facts({ toPay: new Set(["PI-1"]) })), "Add to run");
  assert.equal(finance({ can: ["invoice.view"] }).Invoices.nextVerb(invoice(), facts({ toPay: new Set(["PI-1"]) })), "View", "a role that cannot propose a run only looks");
  const draft = Invoices.draftInboxRow({ id: 5, supplier: "Deccan", number: "N1", total: "100", source: "email" });
  assert.match(draft.cells.actions, />Confirm</);
  assert.match(draft.cells.doc, />Not numbered</, "a draft has no number of ours yet");
  assert.match(draft.cells.status, /status-plain" title="Not booked yet: read from email[^"]*">Received</, "a draft is plain words: nobody needs to act on the status");
});

test("invoice record: header with five facts at most, one primary beside the trail, the rest under More; tabs end with Tracker and History", () => {
  const { UI, Invoices } = finance();
  const i = { ...invoice({ status: "blocked", queue: "hold", block_why: { words: "Price above the order", waiting_for: "Supplier" } }),
    can_act: true, release: { allowed: true }, lines: [{ po_no: "PO-1" }], flags: [{ text: "Price above the order by 6% (allowed 2%)", tone: "red" }] };
  const { primary, more } = Invoices.detailActions(i, { header: true });
  assert.match(primary, /btn-primary/);
  assert.equal((primary.match(/<button/g) || []).length, 1);
  assert.ok(more.length >= 2 && more.every((html) => !/btn-primary/.test(html)), "the rest sit under More without a second primary");
  assert.match(more.join(""), /id="invRematch"/, "ids stay for the handlers");
  const state = Invoices.recordState(i);
  const header = UI.recordHeader({ number: i.id, title: i.supplier, value: UI.listMoney(i.total), status: UI.statusChip(state.word, state.tone, { act: true, reason: state.reason }),
    facts: Invoices.recordFacts(i), primary: "", more });
  assert.match(header, /rec-std-head/);
  assert.ok((header.match(/<dt>/g) || []).length <= 5);
  assert.match(header, /pill[^>]*>On hold</, "the header's status is the pill, the same word as the list");
  const trail = Invoices.recordTrailCard(i, primary);
  assert.match(trail, /<div class="fin-status-line"><p><b>On hold<\/b>[\s\S]*<\/p><button type="button" class="btn btn-primary"/, "the one primary sits at the end of the status line");
  const code = source("invoices.js");
  assert.match(code, /\{ key: "match", label: "Checks"/);
  assert.match(code, /TrackerTab\.tab\(orders\[0\]\)[\s\S]{0,120}key: "history", label: "History"/, "Tracker, then History last");
  assert.doesNotMatch(shown("invoices.js"), /title: "Activity"|>Activity</);
});

test("invoice record: the ways to clear a price hold are rows from the server with who decides; the buttons follow who may act", () => {
  const ways = [
    { way: "ask_supplier", words: "Ask the supplier for a credit note or a corrected invoice", decides: "Buyer", action: "ask_supplier" },
    { way: "accept_price", words: "Accept the higher price", decides: "Purchase manager", action: "accept_price" },
    { way: "debit_note", words: "Raise a debit note for the difference", decides: "Finance", action: "debit_note" },
  ];
  const hold = priceHold({ ways_to_clear: ways });
  const idsOf = (html) => [...html.matchAll(/ id="(inv\w+)"/g)].map((m) => m[1]);
  // Finance may book notes but does not decide the price: Enter note and Raise note, no Accept or Reject
  const rows = finance().Invoices.waysToClear(hold);
  assert.match(rows, /Ways to clear the hold/);
  assert.match(rows, /one is enough/);
  assert.match(rows, /aria-label="Who decides"/);
  assert.deepEqual([...rows.matchAll(/data-row-key="(\w+)"/g)].map((m) => m[1]), ["ask_supplier", "accept_price", "debit_note"]);
  assert.deepEqual(idsOf(rows), ["invCredit", "invDebit"]);
  assert.match(rows, />Enter note</);
  assert.match(rows, />Raise note</);
  assert.match(rows.split('data-row-key="accept_price"')[1].split("</tr>")[0], /Purchase manager/);
  // the buyer decides the price: Reject and Accept
  const buyer = finance({ can: ["invoice.view", "po.create"] }).Invoices.waysToClear({ ...hold, can_decide_price: true });
  assert.deepEqual(idsOf(buyer), ["invPriceReject", "invPriceAccept"]);
  // someone who may neither sees the rows and no button; a hold that is not about the price shows no rows
  assert.deepEqual(idsOf(finance({ can: ["invoice.view"] }).Invoices.waysToClear(hold)), []);
  assert.equal(finance().Invoices.waysToClear(invoice({ status: "blocked", ways_to_clear: ways })), "");
  assert.equal(finance().Invoices.waysToClear(priceHold()), "");
  // the record's menu has no second copy of the note buttons while the rows are there
  const { primary, more } = finance().Invoices.detailActions({ ...hold, can_act: true, release: { allowed: true }, lines: [{ po_no: "PO-1" }] }, { header: true });
  assert.doesNotMatch(primary + more.join(""), /id="invCredit"|id="invDebit"|id="invContact"|id="invRelease"/, "a price hold sits with the buyer: nothing to contact or release");
});

test("invoice entry: the totals preview waits until every line has an order, line, quantity and price that are numbers", () => {
  const { Invoices } = finance();
  const line = { po_no: "PO-1", po_line_no: 1, qty: "7", unit_price: "100.50" };
  assert.equal(Invoices.previewReady(line), true);
  assert.equal(Invoices.previewReady({ ...line, unit_price: "0" }), true);
  for (const missing of [{ unit_price: "" }, { unit_price: undefined }, { unit_price: null }, { qty: "" }, { po_line_no: undefined }, { po_no: "" }]) {
    assert.equal(Invoices.previewReady({ ...line, ...missing }), false, JSON.stringify(missing));
  }
  for (const bad of ["abc", "1.2.3", "-5", " "]) assert.equal(Invoices.previewReady({ ...line, unit_price: bad }), false, bad);
});

test("invoice record: Ask for new bank details shows on a returned payment for the person who may verify bank details", () => {
  const returned = invoice({ returned: { payment: "PAY-7", run: "RUN-2", date: "2026-12-05", reason: "Bank returned the transfer. Account closed" } });
  const asks = (can) => finance({ can }).Invoices.recordTrailCard(returned, "");
  assert.match(asks(["invoice.view", "supplier.verify_bank"]), /btn btn-primary" id="invAskBank">Ask for new bank details</);
  assert.doesNotMatch(asks(["invoice.view"]), /invAskBank/, "no button for a role that may not verify bank details");
  assert.doesNotMatch(finance().Invoices.recordTrailCard(invoice(), ""), /invAskBank/, "only a returned payment asks");
  const { Invoices } = finance();
  assert.match(Invoices.recordSentence(returned), /the bank returned it: Account closed[\s\S]*needs Deccan Castings's correct bank details first/);
  const steps = [...Invoices.recordTrailCard(returned, "").matchAll(/<li class="is-(\w+)[^"]*"[\s\S]*?class="rec-step-name">([^<]+)</g)].map((m) => `${m[2]}:${m[1]}`);
  assert.deepEqual(steps, ["Received:done", "Match:done", "Approval:done", "Payment run:late", "Paid:todo"]);
});

test("To pay: one status per row (a chip only to act), money with paise, Add to run for the person who may propose, Review for a held row", () => {
  const { Pay, UI } = finance();
  const small = { kind: "invoice", invoice: "PI-1", number: "N1", supplier: "Deccan", due_date: "2026-12-08", amount: "5040.00", tds: "0.00", small: true, small_days_left: -2, small_deadline: "2026-12-07", bucket: "overdue" };
  assert.match(Pay.payStatus(small), /pill-rejected[^>]*>Small supplier · 2 days late</);
  assert.match(Pay.payStatus(small), /title="Small supplier: the legal limit is[^"]*\(MSMED Act\)"/);
  assert.match(Pay.payStatus({ ...small, small: false }), /class="status-plain">Ready to pay</);
  assert.match(Pay.payStatus({ ...small, small_days_left: 3, small_deadline: "2026-12-12" }), /class="status-plain"[^>]*>Small supplier · 3 days left</);
  const held = { ...small, small: false, hold: "No verified bank account" };
  assert.match(Pay.payStatus(held), /pill-held[^>]*>On hold</);
  assert.match(Pay.payStatus({ ...small, small: false, tax_to_confirm: true }), />Tax at source to confirm</);
  assert.match(Pay.payStep(small, true), /data-add-to-run="PI-1"[^>]*>Add to run</);
  assert.match(Pay.payStep(held, true), /href="#\/invoices\/PI-1"[^>]*>Review</);
  assert.match(Pay.payStep(small, false), />View</);
  assert.equal(Pay.rowKey({ kind: "advance", po_no: "PO-9" }), "advance:PO-9");
  assert.equal(Pay.VIEWS.find(([key]) => key === "bank")[1], "Bank account checks");
  assert.ok(UI.nextStepColumn());
});

test("payment runs: a chip only while waiting for approval or returned by the bank; Review only for those, View otherwise; Paid, not Settled", () => {
  const { Pay } = finance();
  assert.match(Pay.runPill({ status: "proposed" }), /pill-waiting[^>]*>Waiting for approval</);
  assert.match(Pay.runPill({ status: "paid" }), /class="status-plain">Paid</);
  assert.match(Pay.runPill({ status: "approved" }), /class="status-plain">Approved</);
  assert.match(Pay.runPill({ status: "file_generated" }), /class="status-plain">In the bank file</);
  assert.match(Pay.runPill({ status: "cancelled" }), /class="status-plain">Cancelled</);
  // a payment the bank sent back is the run's state, whatever else it reached
  const returned = { status: "paid", returned: 1 };
  assert.match(Pay.runPill(returned), /pill-rejected[^>]*>Returned by the bank</);
  assert.match(Pay.runPill({ status: "file_generated", payments: [{ status: "failed" }] }), /pill-rejected[^>]*>Returned by the bank</);
  assert.equal(Pay.runVerb({ status: "proposed" }), "Review");
  assert.equal(Pay.runVerb(returned), "Review");
  assert.equal(Pay.runVerb({ status: "approved" }), "View");
  assert.equal(Pay.runVerb({ status: "file_generated" }), "View", "the bank file is out: nothing needs a person until the statement");
  assert.equal(Pay.runVerb({ status: "paid" }), "View");
  assert.equal(Pay.runVerb({ status: "cancelled" }), "View");
  assert.doesNotMatch(shown("finance-payments.js") + shown("payments.js"), /"Settled"|>Settled</, "a finished run reads Paid");
});

test("payment runs list: opens on the runs that need you, the columns of the one list, a total row, Review only on those", () => {
  const { Pay, UI, globals } = finance();
  const body = stub();
  const rows = [
    { id: "RUN-1", status: "proposed", run_date: "2026-12-10", total: "250000.00", next_approver: "Anil", automatic: false },
    { id: "RUN-2", status: "paid", run_date: "2026-12-02", total: "1000.50" },
    { id: "RUN-3", status: "paid", run_date: "2026-12-03", total: "500.25", returned: 1 },
    { id: "RUN-4", status: "approved", run_date: "2026-12-04", total: "10.00" },
  ];
  let chosen = () => { throw new Error("the filter chips were not bound"); };
  UI.bindFilterChips = (host, onChoose) => { chosen = onChoose; };
  UI.automatedAction = (id) => `<span>${id}</span>`;
  Pay.runs(body, {}, rows);
  const toolbar = body.querySelector("[data-run-toolbar]").innerHTML;
  const table = () => body.querySelector("[data-run-table]").innerHTML;
  assert.deepEqual(chipsOf(toolbar), ["needs:Needs you:2", "proposed:Waiting for approval:1", "failed:Returned by the bank:1", "approved:Approved:1", "paid:Paid:1", "all:All:4"]);
  assert.match(toolbar, /data-filter-key="needs"[^>]*aria-pressed="true"/, "the list opens on the runs that need you, not All");
  assert.deepEqual(listProblems(table(), { rows: 2 }), []);
  assert.deepEqual(verbsOf(table()), ["Review", "Review"]);
  assert.deepEqual([...table().matchAll(/<th[^>]*data-column="([^"]+)"[^>]*aria-label="([^"]+)"/g)].map((m) => `${m[1]}:${m[2]}`),
    ["run:Run no.", "paying:Paying", "by:Proposed by", "date:Pay date", "status:Status", "amount:Amount", "actions:Action"]);
  assert.match(table(), /title="Waiting for Anil" class="pill pill-waiting[^>]*>Waiting for approval</);
  assert.match(table(), /title="The bank returned a payment of this run" class="pill pill-rejected[^>]*>Returned by the bank</);
  assert.match(table(), /<tfoot>[\s\S]*₹2,50,500.25[\s\S]*<\/tfoot>/, "the total row adds the amounts in paise");
  chosen("all");
  assert.deepEqual({ ...globals.remembered }, { filter: "all" }, "the chosen view is kept in the address");
  assert.deepEqual(verbsOf(table()), ["Review", "View", "Review", "View"]);
  assert.equal(rowsOf(table()), 4);
  // with nothing that needs a person the list opens on All
  const calm = stub();
  Pay.runs(calm, {}, rows.filter((row) => row.id === "RUN-2" || row.id === "RUN-4"));
  assert.match(calm.querySelector("[data-run-toolbar]").innerHTML, /data-filter-key="all"[^>]*aria-pressed="true"/);
  assert.doesNotMatch(calm.querySelector("[data-run-toolbar]").innerHTML, /data-filter-key="needs"/, "no Needs you chip when nothing needs you");
});

test("payment run page: the controls split into one primary and More; History is the run's timeline; no Activity card", () => {
  const { Payments, Pay } = finance({ can: ["payment.view", "payment.propose", "payment.approve", "payment.record"] });
  const controls = Payments.runControls({ can_approve: true, needs_code: true, can_cancel: true, has_file: true, pending_tds_invoices: [] }, { preview: false });
  const head = Payments.runHeaderActions(controls);
  assert.match(head.primary, /id="approveRun"[^>]*>Approve run|btn-primary" id="approveRun"/);
  assert.match(head.code, /id="sendCode"/, "the code button sits beside the code field, not under More");
  assert.ok(head.more.some((html) => /id="rejectRunOpen"/.test(html)) && head.more.some((html) => /id="downloadFile"/.test(html)));
  // More: plain rows with an icon, Reject and Cancel the red rows at the end; they open the reason, the red button beside it acts
  assert.ok(head.more.every((html) => /<i class="ti ti-/.test(html) && !/btn-danger|btn-primary/.test(html)));
  assert.deepEqual([...head.more.map((html) => /is-danger/.test(html))], [false, true, true]);
  assert.match(head.confirm.rejectRun, /btn-danger" id="rejectRun"/);
  assert.match(head.confirm.cancelRun, /btn-danger" id="cancelRun"/);
  const filed = Payments.runHeaderActions(Payments.runControls({ has_file: true, pending_tds_invoices: [] }, { preview: false }));
  assert.match(filed.primary, /btn-primary" id="downloadFile"/, "with nothing else due, the bank file is the next step");
  const run = shown("finance-payments.js");
  assert.match(run, /key: "tracker", label: "Tracker"[\s\S]*key: "history", label: "History"/);
  assert.doesNotMatch(run, /title: "Activity"|>Activity<|AutopilotUI\.mountRecord|runAudit/);
  const payment = { id: "PAY-1", status: "in_file", supplier: "Deccan", amount: "5040.00", tds: "0.00", mode: "neft", invoices: [{ id: "PI-1", number: "N1" }] };
  const table = Pay.paymentRows({ payments: [payment, { ...payment, id: "PAY-2", status: "failed", fail_reason: "IFSC does not match" }, { ...payment, id: "PAY-3", status: "settled" }],
    can_record: true });
  assert.deepEqual([...verbsOf(table)], ["Confirm", "Review", "Review"]);
  assert.deepEqual(require("./ops_support.cjs").listProblems(table, { rows: 3 }), []);
  assert.match(table, /title="NEFT">/, "the bank's method code is on the account's hover");
});

test("payment run trail: the current step is named for what it waits for; Bank file can be current; a returned payment stops it; the last step reads Paid", () => {
  const { Payments, Pay, globals } = finance({ can: ["payment.view"] });
  const steps = (html) => [...html.matchAll(/<li class="is-(\w+)[^"]*"[\s\S]*?class="rec-step-name">([^<]+)</g)].map((m) => `${m[2]}:${m[1]}`);
  const trail = (run, returned = 0) => globals.UI.trailCard({ label: "Payment run progress", steps: Pay.runSteps(run, returned), status: Pay.runSentence(run, returned) });
  assert.deepEqual(steps(trail({ status: "proposed", can_approve: true })), ["Proposed:done", "Approval:now", "Bank file:todo", "Sent to bank:todo", "Paid:todo"]);
  assert.deepEqual(steps(trail({ status: "approved" })), ["Proposed:done", "Approval:done", "Bank file:now", "Sent to bank:todo", "Paid:todo"]);
  assert.deepEqual(steps(trail({ status: "file_generated" })), ["Proposed:done", "Approval:done", "Bank file:done", "Sent to bank:now", "Paid:todo"]);
  assert.deepEqual(steps(trail({ status: "paid", payments: [{ status: "settled", amount: "10" }] })), ["Proposed:done", "Approval:done", "Bank file:done", "Sent to bank:done", "Paid:done"]);
  assert.deepEqual(steps(trail({ status: "cancelled", cancel_reason: "Wrong date" })), ["Proposed:done", "Cancelled:stop"]);
  const failed = { status: "paid", payments: [{ status: "failed", amount: "10", fail_reason: "Bank returned the transfer. IFSC does not match", value_date: "2026-12-05", invoices: [{ id: "PI-1" }] }] };
  assert.deepEqual(steps(trail(failed, 1)), ["Proposed:done", "Approval:done", "Bank file:done", "Sent to bank:stop"], "a returned payment stops the trail at Sent to bank");
  assert.match(trail(failed, 1), /<b>Returned by the bank on 5 Dec<\/b> · <span class="is-red">IFSC does not match<\/span> · PI-1 is due again/);
  // the sentence says who it waits for
  assert.match(trail({ status: "proposed", can_approve: true }), /<b>Waiting for your approval<\/b>/);
  assert.match(trail({ status: "proposed", can_approve: false, next_approver: "Anil" }), /<b>Waiting for approval<\/b>[\s\S]*is-with">with /);
  assert.match(trail({ status: "file_generated" }), /<b>In the bank file<\/b>/);
  assert.match(trail({ status: "paid" }), /<b>Paid<\/b>/);
  // the header's status is always the pill, in the same words as the list
  assert.match(Pay.runPill({ status: "paid" }, { header: true }), /class="pill pill-paid[^>]*>Paid</);
  assert.match(Pay.runPill({ status: "approved" }, { header: true }), /class="pill pill-approved[^>]*>Approved</);
  // the older run panel (the preview from the payments list) keeps its own trail
  assert.deepEqual(steps(Payments.runStage({ status: "approved" })), ["Proposed:done", "Approved:done", "Bank file:now", "Paid:todo"]);
});

test("invoice record: the status is always the pill; the trail names the step it waits for; Cancel and Reject are the red rows last", () => {
  const { Invoices } = finance({ can: ["invoice.view", "invoice.book", "invoice.match", "invoice.approve"] });
  assert.match(Invoices.headerStatus(invoice()), /class="pill pill-draft[^>]*>Approved for payment</, "an approved invoice is a pill in the header, plain words in the list");
  assert.match(Invoices.headerStatus(invoice({ status: "paid" })), /class="pill [^>]*>Paid</);
  const steps = (html) => [...html.matchAll(/<li class="is-(\w+)[^"]*"[\s\S]*?class="rec-step-name">([^<]+)</g)].map((m) => `${m[2]}:${m[1]}`);
  assert.deepEqual(steps(Invoices.recordTrailCard(invoice({ status: "matched" }), "")), ["Received:done", "Match:done", "Approval:todo", "Payment run:todo", "Paid:todo"]);
  assert.deepEqual(steps(Invoices.recordTrailCard(invoice({ status: "awaiting_approval" }), "")), ["Received:done", "Match:done", "Approval:now", "Payment run:todo", "Paid:todo"]);
  assert.deepEqual(steps(Invoices.recordTrailCard(invoice(), "")), ["Received:done", "Match:done", "Approval:done", "Payment run:now", "Paid:todo"]);
  assert.deepEqual(steps(Invoices.recordTrailCard(invoice({ status: "paid" }), "")), ["Received:done", "Match:done", "Approval:done", "Payment run:done", "Paid:done"]);
  assert.deepEqual(steps(Invoices.recordTrailCard(invoice({ status: "cancelled" }), "")), ["Received:done", "Cancelled:stop"]);
  const held = invoice({ status: "blocked", block_why: { words: "Price above the order", waiting_for: "Supplier" } });
  assert.deepEqual(steps(Invoices.recordTrailCard(held, "")).slice(0, 3), ["Received:done", "Match:late", "Approval:todo"], "a hold is the current step, in red");
  assert.match(Invoices.recordTrailCard(held, ""), /Match[\s\S]*is-red"[^>]*>Price above the order[\s\S]*With Supplier/);
  assert.match(Invoices.recordTrailCard(held, ""), /<b>On hold<\/b> · <span class="is-red">Price above the order<\/span>[\s\S]*with Supplier/);
  // a price hold sits with the buyer: the trail says so and carries no Finance button
  const price = priceHold();
  assert.match(Invoices.recordSentence(price), /<b>On hold<\/b>[\s\S]*with Neha Kulkarni/);
  assert.match(Invoices.recordTrailCard(price, ""), /With Neha Kulkarni/);
  assert.doesNotMatch(Invoices.recordTrailCard(price, ""), /<button/);
  assert.equal(Invoices.detailActions({ ...price, can_act: true, release: { allowed: true }, lines: [{ po_no: "PO-1" }] }, { header: true }).primary, "", "no primary for the price hold");
  // a waiting-for-goods hold is not red: it is nobody's fault
  assert.match(Invoices.recordSentence(invoice({ status: "blocked", block_why: { words: "Waiting for goods", waiting: true, waiting_for: "Store" } })), /<span class="">Waiting for goods<\/span>/);
  const i = { ...held, can_act: true, can_approve: true, release: { allowed: true }, lines: [{ po_no: "PO-1" }] };
  const { more } = Invoices.detailActions(i, { header: true });
  const red = more.map((html) => /is-danger/.test(html));
  assert.ok(red.indexOf(true) > 0 && red.slice(red.indexOf(true)).every(Boolean), "the red rows come last");
  assert.ok(more.every((html) => !/btn-danger|btn-primary/.test(html)));
});

test("bank account checks: one name everywhere, Verify for the person who may, View for a reader, History from the change's own timeline", () => {
  const code = shown("finance-payments.js");
  assert.match(code, /\["bank", "Bank account checks"\]/);
  assert.match(code, /\/api\/supplier-bank-changes\/\$\{encodeURIComponent\(row\.candidate_id\)\}\/timeline/);
  assert.doesNotMatch(code + shown("fin-kit.js"), /Bank changes|Bank Verification/);
  const { Pay, UI } = finance();
  const row = { key: "S1:1", candidate_id: 1, supplier: "Deccan", supplier_code: "S1", old_account: "****0002", new_account: "****0099", requested_by: "Neha", submitted_at: "2026-12-09T10:00:00Z", callback_at: null };
  const toPay = { rows: [{ supplier_code: "S1", amount: "5000.50" }, { supplier_code: "S1", amount: "100" }, { supplier_code: "S2", amount: "9" }] };
  const draw = (pay) => { const body = stub(); pay.Pay.bankChanges(stub(), body, [row], {}, toPay); return body.querySelector("[data-bank-table]").innerHTML; };
  const html = draw({ Pay });
  assert.deepEqual([...html.matchAll(/<th[^>]*data-column="([^"]+)"[^>]*aria-label="([^"]+)"/g)].map((m) => `${m[1]}:${m[2]}`),
    ["code:Supplier ID", "supplier:Supplier", "old:Account now", "new:New account", "date:Asked on", "status:Status", "due:Due to them", "actions:Action"],
    "each row is a supplier: Supplier ID first, then the name");
  assert.match(html, /data-column="code"[^>]*>\s*<span class="suite-cell-text supplier-id"[^>]*>S1</);
  assert.deepEqual(listProblems(html, { rows: 1 }), []);
  assert.match(html, /href="#\/payments\?view=bank&amp;change=S1%3A1"[^>]*>Verify</);
  assert.match(html, /pill-waiting[^>]*>Waiting for call-back</);
  assert.match(html, /<span class="list-money" data-money-paise>₹5,100.50<\/span>/, "what is due to them while the change waits, in paise");
  assert.match(html, /<tfoot>[\s\S]*₹5,100.50[\s\S]*<\/tfoot>/);
  const reader = draw(finance({ can: ["payment.view"] }));
  assert.match(reader, />View</);
  assert.match(reader, /status-plain"[^>]*>Waiting for call-back</, "a reader sees plain words: they cannot act on it");
  assert.doesNotMatch(reader, />Verify</);
  assert.ok(UI);
});

test("the plain names: tax at source, GST credit check, small supplier payments, bank account checks, each with the legal term on hover", () => {
  const { globals } = finance();
  const { FinKit } = globals;
  assert.equal(FinKit.label("tax_at_source"), "Tax at source");
  assert.match(FinKit.term("tax_at_source"), /title="TDS: tax deducted at source/);
  assert.match(FinKit.term("gst_credit"), /GSTR-2B/);
  assert.equal(FinKit.label("small_supplier"), "Small supplier payments");
  assert.match(FinKit.hint("small_supplier"), /MSMED/);
  const shown = (file) => source(file).split("\n").filter((line) => !/^\s*(\/\/|\*|\/\*)/.test(line)).join("\n");
  for (const file of ["invoices.js", "finance-payments.js"]) {
    assert.doesNotMatch(shown(file), />TDS</, `${file} shows no TDS`);
  }
  assert.doesNotMatch(shown("payments.js").replace(/<!--.*?-->/g, ""), /label: "TDS"|<th>TDS<|>TDS to confirm</);
});

test("server errors: the server's own sentence, never a path, a status code or a list of field errors", () => {
  const { globals } = finance();
  const { FinKit } = globals;
  assert.equal(FinKit.errorText({ ok: false, data: { detail: "This invoice is already in a run." } }, "Not saved."), "This invoice is already in a run.");
  assert.equal(FinKit.errorText({ ok: false, data: { detail: [{ loc: ["body", "reason"], msg: "field required" }] } }, "Not saved."), "Not saved.");
  assert.equal(FinKit.errorText(new Error("Request failed: /api/payment-runs (500)"), "Not saved."), "Not saved.");
  assert.equal(FinKit.errorText(Object.assign(new Error("x"), { detail: "Give a reason." }), "Not saved."), "Give a reason.");
  assert.equal(FinKit.errorText(null, "Not saved."), "Not saved.");
  assert.equal(FinKit.errorText({ data: { detail: "Quantity (100) is more than was received." } }, "Not saved."), "Quantity (100) is more than was received.");
  assert.equal(FinKit.word("file_generated"), "Bank file made");
  assert.equal(FinKit.word("some_new_state"), "Some new state");
});

test("More rows: the shared kit's row, the red rows last; a paid run has no primary button", () => {
  const { globals, Payments } = finance();
  const { FinKit, UI } = globals;
  const ordered = FinKit.moreOrder([UI.moreItem("Cancel invoice", { id: "c", icon: "circle-x", danger: true }), UI.moreItem("Match again", { id: "m", icon: "refresh" })]);
  assert.match(ordered[0], /id="m"/);
  assert.match(ordered[1], /is-danger[^>]*id="c"|id="c"[^>]*is-danger/);
  const controls = Payments.runControls({ has_file: true, pending_tds_invoices: [] }, { preview: false });
  assert.equal(Payments.runHeaderActions(controls, { status: "paid", payments: [] }).primary, "", "nothing left to do on a paid run");
  assert.match(Payments.runHeaderActions(controls, { status: "file_generated", payments: [] }).primary, /id="downloadFile"/);
  assert.ok(Payments.runHeaderActions(controls, { status: "paid", payments: [] }).more.some((html) => /id="downloadFile"/.test(html)));
});

test("invoices: a credit note or a bill without an order opens: its totals card has no table to bind", () => {
  const { UI, Invoices } = finance();
  const bound = [];
  UI.bindTable = (root) => { bound.push(root); if (!root.querySelector("[data-suite-table]")) throw new TypeError("no table"); };
  const part = (hasTable) => ({ querySelector: (selector) => (hasTable && selector === "[data-suite-table]" ? {} : null) });
  const [totalsCard, withTable] = [part(false), part(true)];
  Invoices.bindMatch({ querySelectorAll: () => [totalsCard, withTable] });
  assert.deepEqual(bound, [withTable], "only a match block with a table is bound");
});

test("payment runs: a paid run whose payments were reversed reads Reversed or Part paid with the counts, never plain Paid", () => {
  const { Payments, Pay } = finance();
  const run = (shown, extra = {}) => ({ id: "PYR-1", status: "paid", returned: 2, payments: 2, shown, ...extra });
  const reversed = run({ status: "reversed", note: "2 reversed" });
  assert.match(Payments.runStatus(reversed), /Reversed/);
  assert.doesNotMatch(Payments.runStatus(reversed), /Paid/);
  assert.match(Payments.runStatusNote(reversed), /2 reversed/);
  const part = run({ status: "part_paid", note: "3 of 5 paid, 2 reversed" }, { payments: 5 });
  assert.match(Payments.runStatus(part), /Part paid/);
  assert.match(Payments.runStatusNote(part), /3 of 5 paid, 2 reversed/);
  assert.equal(Pay.runState(reversed), "reversed");
  assert.equal(Pay.runState(part), "part_paid");
  assert.ok(Pay.NEEDS.includes("part_paid"), "Finance must pay what came back again");
  assert.match(Payments.runStatus({ id: "PYR-2", status: "paid", shown: null }), /Paid/);
});

