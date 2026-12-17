// Screens for backend features already merged: withdraw an approval, take back a bank file, the cooling-off of a
// changed bank account on the run page, the bank document on the supplier's bank change and on Finance's check.
// Run: node --test tests/check_b2_ui_pay.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
const { world, load } = require("./ops_support.cjs");

const terms = { plain: (value) => String(value ?? "").replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()) };
const plain = (value) => JSON.parse(JSON.stringify(value)); // the views run in their own context

/** A stand-in element: it remembers its click handler, and gives the same child for the same selector. */
function stub(box = {}) {
  const children = new Map();
  const element = {
    innerHTML: "", isConnected: true, dataset: {}, hidden: false, textContent: "", value: "", disabled: false, files: [], listeners: {},
    querySelector(selector) { if (!children.has(selector)) children.set(selector, stub(box)); return children.get(selector); },
    querySelectorAll: () => [], addEventListener(type, handler) { this.listeners[type] = handler; },
    click() { return this.listeners.click?.({ target: this }); }, closest: () => null, setAttribute() {}, removeAttribute() {}, focus() {}, before() {},
  };
  return element;
}

function screens({ can = ["invoice.view", "invoice.approve", "payment.view", "payment.propose", "supplier.verify_bank", "supplier.propose"], calls = [], replies = {} } = {}) {
  const globals = world({ can, extra: { URLSearchParams, Event, Terms: terms, statusBadge: (value) => value, TrackerTab: {}, AppConfig: {}, FormData, File } });
  globals.document.body = { contains: () => true };
  const { UI } = globals;
  globals.Router.rememberFilters = () => {};
  UI.label = (_, word) => word;
  UI.insight = () => "";
  UI.actionToast = (toast) => calls.push(["toast", toast.outcome, toast.next?.message]);
  globals.FinKit = load("views/fin-kit.js", "FinKit", globals);
  globals.API = {
    postJSON: async (path, body) => { calls.push(["post", path, body]); return replies[path] || { ok: true, data: {} }; },
    upload: async (path, form) => { calls.push(["upload", path, form.get("file")?.name]); return replies[path] || { ok: true, data: {} }; },
  };
  globals.InvoicesView = load("views/invoices.js", "InvoicesView", globals);
  globals.PaymentsView = load("views/payments.js", "PaymentsView", globals);
  globals.VendorsView = load("views/vendors.js", "VendorsView", globals);
  globals.FinancePayments = load("views/finance-payments.js", "FinancePayments", globals);
  return { globals, UI, Invoices: globals.InvoicesView, Payments: globals.PaymentsView, Vendors: globals.VendorsView, Pay: globals.FinancePayments, calls };
}

// ---- 1. withdraw an approval -----------------------------------------------------------------------------------------

const approved = (extra = {}) => ({ id: "PI-1", type: "invoice", kind: "po", status: "approved", number: "INV-9", total: "100", payment: { run: null }, lines: [], ...extra });

test("withdraw approval: shown for an approved invoice against an order, in no run, to a person who may approve invoices", () => {
  const { Invoices } = screens();
  assert.equal(Invoices.canWithdraw(approved()), true);
  assert.equal(Invoices.canWithdraw(approved({ status: "blocked" })), false, "only an approved invoice has an approval to take back");
  assert.equal(Invoices.canWithdraw(approved({ kind: "non_po" })), false, "an invoice without an order is not withdrawn here");
  assert.equal(Invoices.canWithdraw(approved({ type: "credit_note" })), false);
  assert.equal(Invoices.canWithdraw(approved({ payment: { run: "RUN-1" } })), false, "in a payment run: take it out of the run first");
  assert.equal(screens({ can: ["invoice.view", "invoice.match"] }).Invoices.canWithdraw(approved()), false, "the route asks for invoice.approve");
});

test("withdraw approval: a row under More with its id, and nowhere else for a held invoice", () => {
  const { Invoices } = screens();
  const { more } = Invoices.detailActions(approved(), { header: true });
  assert.match(more.join(""), /id="invWithdraw"[^>]*>[^<]*<\/i>Withdraw approval|id="invWithdraw"[^>]*><i[^>]*><\/i>Withdraw approval/);
  assert.doesNotMatch(Invoices.detailActions(approved({ status: "blocked" }), { header: true }).more.join(""), /invWithdraw/);
});

test("withdraw approval: asks for a reason, posts it, refreshes the record; the refusal text is shown as it is", async () => {
  const calls = [];
  const sent = "/api/invoices/PI-1/withdraw-approval";
  const refusal = "PI-1 is in payment PAY-4: take it out of the run first";
  const { Invoices } = screens({ calls, replies: { [sent]: { ok: false, data: { detail: refusal } } } });
  const container = stub();
  const reloaded = [];
  Invoices.decisionDialog = async (title, options) => { calls.push(["dialog", title, options.required]); return { text: "wrong GST rate", budget: "" }; };
  Invoices.wireDetail(container, approved(), () => reloaded.push(true));
  await container.querySelector("#invWithdraw").click();
  assert.deepEqual(plain(calls.slice(0, 2)), [["dialog", "Withdraw the approval of INV-9?", true], ["post", sent, { reason: "wrong GST rate" }]]);
  assert.equal(container.querySelector("#invNote").textContent, refusal, "the API's sentence, not ours");
  assert.equal(reloaded.length, 0, "nothing refreshes on a refusal");

  const ok = screens({ calls: [], replies: {} });
  const page = stub();
  ok.Invoices.decisionDialog = async () => ({ text: "wrong GST rate", budget: "" });
  const done = [];
  ok.Invoices.wireDetail(page, approved(), () => done.push(true));
  await page.querySelector("#invWithdraw").click();
  assert.equal(done.length, 1, "the record is refreshed");
  assert.deepEqual(plain(ok.calls.at(-1)), ["toast", "Approval withdrawn", "Blocked with your reason; match it again or release it"]);
});

test("withdraw approval: cancelling the dialog sends nothing", async () => {
  const calls = [];
  const { Invoices } = screens({ calls });
  Invoices.decisionDialog = async () => null;
  const container = stub();
  Invoices.wireDetail(container, approved(), () => {});
  await container.querySelector("#invWithdraw").click();
  assert.deepEqual(calls, []);
});

// ---- 2. take back the bank file --------------------------------------------------------------------------------------

test("take back the bank file: a row under More while the file is out, for a person who may propose runs", () => {
  const { Payments } = screens();
  const run = { status: "file_generated", has_file: true, pending_tds_invoices: [], payments: [] };
  const rows = (status, can) => Payments.runHeaderActions(screens({ can }).Payments.runControls({ ...run, status }, { preview: false }), { ...run, status }).more.join("");
  assert.match(rows("file_generated", ["payment.view", "payment.propose"]), /id="cancelFile"[^>]*>(<i[^>]*><\/i>)?Take back bank file/);
  assert.doesNotMatch(rows("approved", ["payment.view", "payment.propose"]), /cancelFile/, "no file yet");
  assert.doesNotMatch(rows("paid", ["payment.view", "payment.propose"]), /cancelFile/);
  assert.doesNotMatch(rows("file_generated", ["payment.view"]), /cancelFile/, "the route asks for payment.propose");
  assert.equal(Payments.runHeaderActions(Payments.runControls({ ...run, can_cancel: true }, { preview: false }), run).confirm.cancelFile, undefined, "it is not one of the red rows");
});

test("take back the bank file: the reason is posted, then the page says it waits for a second person; a refusal is shown as it is", async () => {
  const calls = [];
  const path = "/api/payment-runs/RUN-1/cancel-file";
  const { Payments, Invoices } = screens({ calls, replies: { [path]: { ok: true, data: { proposal_id: 7, status: "waiting for approval" } } } });
  Invoices.decisionDialog = async () => ({ text: "the IFSC was wrong", budget: "" });
  const container = stub();
  const note = container.querySelector("#runNote");
  const slot = container.querySelector("[data-run-notice]");
  Payments.wireRun(container, { id: "RUN-1", status: "file_generated", total: "100" }, note, () => {});
  await container.querySelector("#cancelFile").click();
  assert.deepEqual(plain(calls[0]), ["post", path, { reason: "the IFSC was wrong" }]);
  assert.match(slot.innerHTML, /Waiting for a second person's approval/);
  assert.match(slot.innerHTML, /the IFSC was wrong/);
  assert.deepEqual(plain(calls.at(-1)), ["toast", "Take-back asked for", "Waiting for a second person's approval"]);

  const refused = screens({ replies: { [path]: { ok: false, data: { detail: "taking back the file of RUN-1 is already waiting for approval" } } } });
  refused.Invoices.decisionDialog = async () => ({ text: "again", budget: "" });
  const page = stub();
  const warn = page.querySelector("#runNote");
  refused.Payments.wireRun(page, { id: "RUN-1", status: "file_generated" }, warn, () => {});
  await page.querySelector("#cancelFile").click();
  assert.equal(warn.textContent, "taking back the file of RUN-1 is already waiting for approval");
});

test("take back the bank file: a request still waiting is shown when the page opens again, without the button", () => {
  const { Payments } = screens();
  const run = { id: "RUN-1", status: "file_generated", has_file: true, pending_tds_invoices: [], payments: [], file_take_back: "the IFSC was wrong" };
  assert.doesNotMatch(Payments.runHeaderActions(Payments.runControls(run, { preview: false }), run).more.join(""), /cancelFile/);
  const container = stub();
  const slot = container.querySelector("[data-run-notice]");
  Payments.wireRun(container, run, container.querySelector("#runNote"), () => {});
  assert.match(slot.innerHTML, /Waiting for a second person's approval[\s\S]*the IFSC was wrong/);
});

// ---- 3. cooling-off of a changed bank account ------------------------------------------------------------------------

const flagged = (extra = {}) => ({ account: "****6789", checked: false, checked_by: null, checked_by_name: null, reason: null, wait_days: 3,
  changed_on: "2026-11-09", paid_from: "2026-11-12", ...extra });
const payment = (bank_changed) => ({ id: "PAY-1", supplier: "Deccan Castings", status: "planned", bank_changed, account_mask: "****6789", invoices: [], amount: "100" });

test("cooling-off: a flagged payment shows 'Bank changed <date>' with 'paid from' on hover; an unflagged one shows nothing", () => {
  const { Payments } = screens();
  const chip = Payments.bankChip(payment(flagged()));
  assert.match(chip, /title="Paid from 12 Nov 2026 · not yet checked with the supplier"[^>]*>Bank changed 9 Nov</);
  assert.match(chip, /pill/, "a chip while it still needs a person");
  assert.equal(Payments.bankChip(payment(null)), "");
  const done = Payments.bankChip(payment(flagged({ checked: true, checked_by: "5", checked_by_name: "Asha Rao", reason: "called the number on file" })));
  assert.match(done, /status-plain/, "plain words once checked");
  assert.match(done, /checked with the supplier by Asha Rao: called the number on file/);
});

test("cooling-off: the callout lists each payment, the action only when Finance may tick, then who checked it and why", () => {
  const { Payments } = screens();
  const run = { id: "RUN-1", can_verify_bank: true, payments: [payment(flagged())] };
  const open = Payments.bankChecks(run);
  assert.match(open, /callout-warning/);
  assert.match(open, /Bank changed 9 Nov 2026, paid from 12 Nov 2026/);
  assert.match(open, /data-bank-verify="PAY-1"[^>]*>Verified with supplier</);
  assert.doesNotMatch(Payments.bankChecks({ ...run, can_verify_bank: false }), /data-bank-verify/, "no action for a person who may not tick");
  const ticked = Payments.bankChecks({ ...run, payments: [payment(flagged({ checked: true, checked_by_name: "Asha Rao", reason: "Ms Rao confirmed by phone" }))] });
  assert.match(ticked, /Checked by Asha Rao: Ms Rao confirmed by phone/);
  assert.doesNotMatch(ticked, /data-bank-verify|callout-warning/);
  assert.equal(Payments.bankChecks({ ...run, payments: [payment(null)] }), "");
});

test("cooling-off: the tick asks for a reason, posts it, and the page reloads; the refusal (the person who entered the account) is shown as it is", async () => {
  const calls = [];
  const path = "/api/payment-runs/RUN-1/payments/PAY-1/bank-verified";
  const refusal = "segregation of duties: the person who entered the new bank account cannot check it";
  const { Payments, Invoices } = screens({ calls, replies: { [path]: { ok: false, data: { detail: refusal } } } });
  Invoices.decisionDialog = async (title, options) => { calls.push(["dialog", title, options.required]); return { text: "called the number on file", budget: "" }; };
  const button = Object.assign(stub(), { dataset: { bankVerify: "PAY-1" } });
  const container = { querySelectorAll: (selector) => (selector === "[data-bank-verify]" ? [button] : []) };
  const note = stub();
  const reloaded = [];
  Payments.wireBankChecks(container, { id: "RUN-1", payments: [payment(flagged())] }, note, () => reloaded.push(true));
  await button.click();
  assert.deepEqual(plain(calls), [["dialog", "Account of Deccan Castings checked with the supplier?", true], ["post", path, { reason: "called the number on file" }]]);
  assert.equal(note.textContent, refusal);
  assert.equal(reloaded.length, 0);
});

test("cooling-off: the same flagged run draws the callout and the chip on the Finance run page and in the side panel", () => {
  const { Pay, Payments } = screens();
  const run = { id: "RUN-1", status: "approved", run_date: "2026-11-11", can_verify_bank: true, can_record: false, payments: [payment(flagged())], steps: [] };
  const html = Pay.paymentRows(run);
  assert.match(html, /Bank changed 9 Nov/);
  assert.ok(Payments.runPayments(run, { includeActions: false }).includes("Bank changed 9 Nov"), "the payment card names it too");
});

// ---- 4. the bank document -------------------------------------------------------------------------------------------

const draft = (verdict, extra = {}) => ({ account_no: "000123456789", ifsc: "SYNB0000123", holder_name: "Deccan Castings Pvt Ltd", bank_name: "Synthetic Bank", branch: "Rampur",
  problems: {}, notes: [], name_check: { verdict, score: 0.9, against: "Deccan Castings Private Limited" }, from_document: true, ready: true, ...extra });

test("bank document: the name verdict reads match, partial or mismatch, and a mismatch is a warning", () => {
  const { Vendors } = screens();
  assert.match(Vendors.bankDraftHtml(draft("match")), /callout-success[^]*matches the legal name/);
  assert.match(Vendors.bankDraftHtml(draft("partial")), /callout-info[^]*only partly matches/);
  const mismatch = Vendors.bankDraftHtml(draft("mismatch"));
  assert.match(mismatch, /callout-warning[^]*does not match the legal name/);
  assert.match(mismatch, /Deccan Castings Private Limited/, "what it was compared with");
  assert.match(Vendors.bankDraftHtml(draft("not_found")), /callout-warning[^]*No account holder name/);
  assert.match(Vendors.bankDraftHtml(draft("match", { problems: { ifsc: "IFSC must be 11 characters" } })), /Check before sending[^]*IFSC must be 11 characters/);
});

test("bank document: the file fills the form for the person to edit and nothing is saved by reading it", async () => {
  const calls = [];
  const path = "/api/suppliers/S1/bank-document";
  const { Vendors } = screens({ calls, replies: { [path]: { ok: true, data: draft("match") } } });
  const inputs = { account_no: { value: "" }, ifsc: { value: "" }, bankDocument: { files: [new File(["x"], "cheque.png")] } };
  const out = stub();
  const form = { elements: inputs, isConnected: true, querySelector: (selector) => (selector === "[data-bank-draft]" ? out : stub()) };
  await Vendors.readBankDocument(form, "S1");
  assert.deepEqual(plain(calls), [["upload", path, "cheque.png"]], "only the reading route; the bank change is sent by the form's own submit");
  assert.equal(inputs.account_no.value, "000123456789");
  assert.equal(inputs.ifsc.value, "SYNB0000123");
  assert.match(out.innerHTML, /matches the legal name/);

  const refused = screens({ replies: { [path]: { ok: false, data: { detail: "the document could not be read" } } } });
  const warn = stub();
  inputs.account_no.value = "keep";
  await refused.Vendors.readBankDocument({ ...form, querySelector: () => warn }, "S1");
  assert.equal(inputs.account_no.value, "keep", "an unreadable file changes nothing");
  assert.match(warn.innerHTML, /the document could not be read/);
});

test("bank document: a change sent with a document goes as the buyer's bank change with the file as its evidence, else as plain JSON", async () => {
  const sent = [];
  const calls = [];
  const { Vendors, globals } = screens({ calls });
  globals.API.postForm = async (path, form) => { sent.push(["form", path, form.get("evidence").name, form.get("account_no"), form.get("ifsc"), form.get("reason")]); return { ok: true, data: {} }; };
  const data = { account_no: "123456789012", ifsc: "SYNB0000123", reason: "Moved" };
  await Vendors.sendBankChange("S1", data, new File(["x"], "cheque.png"));
  assert.deepEqual(plain(sent), [["form", "/api/suppliers/S1/bank-candidates", "cheque.png", "123456789012", "SYNB0000123", "Moved"]]);
  await Vendors.sendBankChange("S1", data, undefined);
  assert.deepEqual(plain(calls), [["post", "/api/vendors/S1/bank", data]]);
});

test("bank statement: the file pick takes the bank's Excel export too, under the label the screens know", () => {
  const { Payments } = screens();
  const form = Payments.statementImport({ has_file: true, can_import_statement: true });
  assert.match(form, /Bank statement CSV<input id="stmtFile" type="file" accept="\.csv,\.xlsx,text\/csv"/);
});

test("bank document: Finance sees 'Account on document', 'IFSC on document' and the name verdict, and only for a pending change with a document", () => {
  const { Payments } = screens();
  const clean = Payments.documentCheckHtml({ account_on_document: true, ifsc_on_document: true, name_check: { verdict: "match", against: "Deccan Castings Private Limited" } });
  assert.match(clean, /Account on document<\/dt><dd>Yes[^]*IFSC on document<\/dt><dd>Yes[^]*Name<\/dt><dd>Match/);
  assert.doesNotMatch(clean, /callout/);
  const bad = Payments.documentCheckHtml({ account_on_document: false, ifsc_on_document: true, name_check: { verdict: "mismatch", against: "Deccan" } });
  assert.match(bad, /callout-warning[^]*Account on document<\/dt><dd>No[^]*Name<\/dt><dd>Mismatch/);
  const row = (extra) => ({ supplier: { id: "S1", name: "Deccan" }, candidate_id: 4, evidence_id: 9, account_mask: "****1", methods: ["call_back"], review: { can_review: true, status: "pending" }, ...extra });
  assert.match(Payments.bankReview(row()).body, /data-doc-check/);
  assert.doesNotMatch(Payments.bankReview(row({ evidence_id: null })).body, /data-doc-check/, "no document, nothing to check");
  assert.doesNotMatch(screens({ can: ["supplier.propose"] }).Payments.bankReview(row()).body, /data-doc-check/, "the route is Finance's");
});
