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

function finance({ can = ["invoice.view", "invoice.book", "invoice.match", "payment.view", "payment.propose", "supplier.verify_bank", "tds.confirm"] } = {}) {
  const globals = world({ can, extra: { URLSearchParams, Event, Terms: terms, statusBadge: (value) => value, TrackerTab: {}, AppConfig: {} } });
  const { UI } = globals;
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

test("invoices: one column order on every tab, Number first, Next step last, money with paise, one soft button per row", () => {
  const { UI, Invoices } = finance();
  const columns = Invoices.listColumns();
  assert.deepEqual([...columns.map((column) => column.label)], ["Number", "Supplier", "Supplier's number", "Due", "Status", "Amount", "Next step"]);
  const rows = [invoice({ queue: "new", to_check: true, status: "received" }),
    invoice({ id: "PI-2", queue: "hold", status: "blocked", block_why: { words: "Price above the order", waiting_for: "Supplier", detail: "6% over" } }),
    invoice({ id: "PI-3" })].map((r) => Invoices.listRow(r, "all"));
  const html = UI.dataTable({ label: "Invoices", worklist: true, open: true, columns, rows });
  assert.deepEqual(require("./ops_support.cjs").listProblems(html, { rows: 3 }), []);
  assert.deepEqual([...verbsOf(html)], ["Confirm", "Follow up", "View"]);
  assert.match(html, /<span class="list-money" data-money-paise>₹13,876.80<\/span>/);
  assert.match(html, /data-value="2026-12-30">30 Dec<\/td>/, "a short date");
  assert.ok(verbsOf(html).every((verb) => VERBS.includes(verb)));
});

test("invoices: a chip only for a hold; an approved invoice is plain words; the On hold tab names the reason, not the tab", () => {
  const { Invoices } = finance();
  const held = invoice({ queue: "hold", status: "blocked", block_why: { words: "Price above the order", waiting_for: "Supplier", detail: "6% over" } });
  assert.match(Invoices.listStatus(held, "hold"), /pill-rejected[^>]*>Price above the order<\/span>/);
  assert.match(Invoices.listStatus(held, "hold"), /Waiting for Supplier/);
  assert.doesNotMatch(Invoices.listStatus(held, "hold"), />On hold</);
  assert.match(Invoices.listStatus(held, "all"), />On hold</);
  assert.match(Invoices.listStatus(invoice(), "all"), /class="status-plain"[^>]*>Approved for payment</);
});

test("invoices: waiting for goods is plain words with the server's reason in small grey text, and is in no work list", () => {
  const { Invoices } = finance();
  const waiting = invoice({ queue: "waiting", status: "blocked", buyer: "Neha Kulkarni", block_why: { words: "Waiting for goods", waiting: true, waiting_for: "Store" } });
  const status = Invoices.listStatus(waiting, "all");
  assert.match(status, /class="status-plain">Waiting for goods</);
  assert.match(status, /cell-muted text-sm"[^>]*>since .*buyer Neha Kulkarni/);
  assert.equal(Invoices.nextVerb(waiting, "all"), "View");
  assert.equal(Invoices.VIEWS.new.rows(waiting), false);
  assert.equal(Invoices.VIEWS.hold.rows(waiting), false);
  assert.equal(Invoices.VIEWS.all.rows(waiting), true);
  assert.doesNotMatch(source("invoices.js"), /status === "blocked"\)\.length|filter\([^)]*status === "blocked"/, "the client never recounts held invoices");
});

test("invoices: the verb says what the person does: Confirm, Follow up, Review, View", () => {
  const { Invoices } = finance();
  assert.equal(Invoices.nextVerb(invoice({ to_check: true, queue: "new" }), "new"), "Confirm");
  assert.equal(Invoices.nextVerb(invoice({ to_check: true, queue: "new", goods_arrived: true }), "new"), "Review");
  assert.equal(Invoices.nextVerb(invoice({ queue: "hold", status: "blocked" }), "hold"), "Follow up");
  assert.equal(Invoices.nextVerb(invoice(), "all"), "View");
  const draft = Invoices.draftInboxRow({ id: 5, supplier: "Deccan", number: "N1", total: "100", source: "email" });
  assert.match(draft.cells.actions, />Confirm</);
  assert.match(draft.cells.doc, />Draft</, "a draft reads Draft, not Not booked");
});

test("invoice record: header, one primary, the rest under More; tabs end with Tracker and History", () => {
  const { UI, Invoices } = finance();
  const i = { ...invoice({ status: "blocked", queue: "hold", block_why: { words: "Price above the order", waiting_for: "Supplier" } }),
    can_act: true, release: { allowed: true }, lines: [{ po_no: "PO-1" }], flags: [{ text: "Price above the order by 6% (allowed 2%)", tone: "red" }] };
  const { primary, more } = Invoices.detailActions(i, { header: true });
  assert.match(primary, /btn-primary/);
  assert.equal((primary.match(/<button/g) || []).length, 1);
  assert.ok(more.length >= 2 && more.every((html) => !/btn-primary/.test(html)), "the rest sit under More without a second primary");
  assert.match(more.join(""), /id="invRematch"/, "ids stay for the handlers");
  const header = UI.recordHeader({ number: i.id, title: i.supplier, value: UI.listMoney(i.total), status: Invoices.recordStatus(i), facts: Invoices.recordFacts(i),
    trail: Invoices.recordFlags(i), primary, more });
  assert.match(header, /rec-std-head/);
  assert.ok((header.match(/<dt>/g) || []).length <= 5);
  const code = source("invoices.js");
  assert.match(code, /\{ key: "match", label: "Checks"/);
  assert.match(code, /TrackerTab\.tab\(orders\[0\]\)[\s\S]{0,120}key: "history", label: "History"/, "Tracker, then History last");
  assert.doesNotMatch(shown("invoices.js"), /title: "Activity"|>Activity</);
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

test("payment runs: a chip only while waiting for approval or failed; Review while anything is to do, View once done", () => {
  const { Pay } = finance();
  assert.match(Pay.runPill({ status: "proposed" }), /pill-waiting[^>]*>Waiting for approval</);
  assert.match(Pay.runPill({ status: "paid" }), /class="status-plain">Paid</);
  assert.match(Pay.runPill({ status: "approved" }), /class="status-plain">Approved</);
  assert.equal(Pay.runVerb({ status: "proposed" }), "Review");
  assert.equal(Pay.runVerb({ status: "file_generated" }), "Review");
  assert.equal(Pay.runVerb({ status: "paid" }), "View");
  assert.equal(Pay.runVerb({ status: "cancelled" }), "View");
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

test("payment run trail: the current step is named for what it waits for; Bank file can be current; a cancelled run stops", () => {
  const { Payments, Pay } = finance({ can: ["payment.view"] });
  const steps = (html) => [...html.matchAll(/<li class="is-(\w+)[^"]*"[\s\S]*?class="rec-step-name">([^<]+)</g)].map((m) => `${m[2]}:${m[1]}`);
  assert.deepEqual(steps(Payments.runStage({ status: "proposed", steps: [{ name: "Anil" }] })),
    ["Proposed:done", "Approval:now", "Bank file:todo", "Payment:todo", "Closed:todo"]);
  assert.deepEqual(steps(Payments.runStage({ status: "approved" })), ["Proposed:done", "Approved:done", "Bank file:now", "Payment:todo", "Closed:todo"]);
  assert.deepEqual(steps(Payments.runStage({ status: "file_generated" })).slice(2), ["Bank file made:done", "Payment:now", "Closed:todo"]);
  assert.deepEqual(steps(Payments.runStage({ status: "cancelled" })), ["Proposed:done", "Cancelled:todo"]);
  assert.match(Payments.runStage({ status: "cancelled" }), /is-bad/);
  assert.match(Pay.runPill({ status: "paid" }, { header: true }), /pill-approved[^>]*>Paid</, "the header's status is always the pill");
});

test("invoice record: the status is always the pill; the trail names the step it waits for; Cancel and Reject are the red rows last", () => {
  const { Invoices } = finance({ can: ["invoice.view", "invoice.book", "invoice.match", "invoice.approve"] });
  assert.match(Invoices.headerStatus(invoice()), /pill-approved[^>]*>Approved for payment</);
  assert.match(Invoices.headerStatus(invoice({ status: "paid" })), /class="pill /);
  const steps = (html) => [...html.matchAll(/<li class="is-(\w+)[^"]*"[\s\S]*?class="rec-step-name">([^<]+)</g)].map((m) => `${m[2]}:${m[1]}`);
  assert.deepEqual(steps(Invoices.recordTrail(invoice({ status: "matched" }))), ["Entered:done", "Matched:done", "Approval:now", "Paid:todo"]);
  assert.deepEqual(steps(Invoices.recordTrail(invoice())), ["Entered:done", "Matched:done", "Approved:done", "Paid:now"]);
  const held = invoice({ status: "blocked", block_why: { words: "Price above the order" } });
  assert.match(Invoices.recordTrail(held), /is-now is-bad[\s\S]*>Match<[\s\S]*Price above the order/);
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
  const host = { innerHTML: "", querySelector: () => ({ innerHTML: "" }) };
  Pay.bankChanges({ querySelector: () => ({}) }, host, [row], {});
  assert.match(host.innerHTML, /href="#\/payments\?view=bank&amp;change=S1%3A1"[^>]*>Verify</);
  assert.match(host.innerHTML, /pill-waiting[^>]*>Waiting for call-back</);
  const reader = finance({ can: ["payment.view"] });
  const readerHost = { innerHTML: "", querySelector: () => ({ innerHTML: "" }) };
  reader.Pay.bankChanges({ querySelector: () => ({}) }, readerHost, [row], {});
  assert.match(readerHost.innerHTML, />View</);
  assert.match(readerHost.innerHTML, /status-plain"[^>]*>Waiting for call-back</, "a reader sees plain words: they cannot act on it");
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
