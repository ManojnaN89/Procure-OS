// A statement in the bank's or the supplier's own columns: the 409 "confirm the columns" answer, the dialog's table,
// the save and the second upload (ui/js/views/statement-columns.js). Run: node --test tests/check_statement_columns.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
const { world, load } = require("./ops_support.cjs");

const plain = (value) => JSON.parse(JSON.stringify(value)); // the view runs in its own context
const proposal = {
  header_row: 5,
  columns: [
    { field: "date", label: "Date", header: "Txn Date", samples: ["13/11/26"] },
    { field: "narration", label: "Narration", header: "Particulars", samples: ["NEFT DR-SYNB"] },
    { field: "debit", label: "Money out", header: "Withdrawal Amt.", samples: ["1,180.00"] },
    { field: "credit", label: "Money in", header: null, samples: [] },
  ],
  unmapped: ["Branch Code"], problems: ["an amount column (or debit and credit columns) is needed"], saved: false,
};
const refusal = (extra = {}) => ({ ok: false, data: { detail: { needs_mapping: true, message: "the columns of this bank account's file have not been confirmed yet: check them", proposal, ...extra } } });

function columns() {
  const toasts = [];
  const puts = [];
  const globals = world({ extra: { FormData, File, plural: (n, noun) => `${n} ${n === 1 ? noun : noun + "s"}` } });
  globals.UI.toast = (text, kind) => toasts.push([kind, text]);
  globals.FinKit = { errorText: (result, fallback) => result?.data?.detail || fallback };
  globals.API = { putForm: async (path, form) => { puts.push([path, form]); return globals.answer ? globals.answer(path, form) : { ok: true, data: {} }; } };
  const view = load("views/statement-columns.js", "StatementColumns", globals);
  return { view, toasts, puts, globals };
}

test("only a 409 that names needs_mapping and carries a proposal asks for the columns", () => {
  const { view } = columns();
  assert.ok(view.needed(refusal()));
  assert.equal(view.needed({ ok: false, data: { detail: "The statement is empty" } }), null);
  assert.equal(view.needed({ ok: false, data: { detail: { needs_mapping: true } } }), null, "no proposal, nothing to confirm");
  assert.equal(view.needed({ ok: true, data: {} }), null);
});

test("the dialog's table has one row per heading of the file, pre-filled from the proposal, unused headings last", () => {
  const { view } = columns();
  assert.deepEqual(plain(view.rows(proposal).map((row) => [row.header, row.field])),
    [["Txn Date", "date"], ["Particulars", "narration"], ["Withdrawal Amt.", "debit"], ["Branch Code", ""]]);
  const html = view.tableHtml(proposal);
  assert.match(html, /<td>Txn Date<\/td>\s*<td class="cell-muted">13\/11\/26<\/td>/);
  assert.match(html, /data-column-field="0"[^>]*>[^]*?<option value="date" selected>Date<\/option>/);
  assert.match(html, /data-column-field="3"[^>]*><option value="" selected>|data-column-field="3"[^>]*><option value="">Not used<\/option>/);
  assert.equal((html.match(/<option value="debit"/g) || []).length, 4, "every select offers every field");
});

test("the chosen columns become field to heading, and a field chosen twice is refused in words", () => {
  const { view } = columns();
  assert.deepEqual(plain(view.mappingFrom([{ header: "A", field: "date" }, { header: "B", field: "" }, { header: "C", field: "debit" }])),
    { mapping: { date: "A", debit: "C" }, problem: "" });
  assert.match(view.mappingFrom([{ header: "A", field: "date" }, { header: "B", field: "date" }]).problem, /same field/);
});

test("on a 409 the person confirms, the columns are saved with the file, and the same file is uploaded again", async () => {
  const { view, toasts, puts } = columns();
  const file = new File(["a,b"], "hdfc.csv");
  const answers = [refusal(), { ok: true, data: { settled: [] } }];
  let sent = 0;
  view.ask = async (asked, { noun, save }) => {
    assert.equal(asked, proposal);
    assert.equal(noun, "bank account");
    assert.equal(await save({ date: "Txn Date", narration: "Particulars", debit: "Withdrawal Amt." }), "");
    return true;
  };
  const result = await view.upload(view.BANK, file, "", async () => answers[sent++]);
  assert.equal(sent, 2, "uploaded twice");
  assert.equal(result.ok, true);
  const [[path, form]] = puts;
  assert.equal(path, "/api/reconciliation/bank-statement/columns");
  assert.equal(form.get("file").name, "hdfc.csv");
  assert.deepEqual(JSON.parse(form.get("columns")), { date: "Txn Date", narration: "Particulars", debit: "Withdrawal Amt." });
  assert.match(toasts[0][1], /Columns saved for this bank account/);
});

test("a supplier's file is saved against that supplier", async () => {
  const { view, puts } = columns();
  view.ask = async (_, { save }) => { await save({ date: "Date" }); return true; };
  let sent = 0;
  await view.upload(view.VENDOR, new File(["x"], "s.xlsx"), "?supplier=S%201", async () => (sent++ ? { ok: true, data: {} } : refusal()));
  assert.equal(puts[0][0], "/api/reconciliation/vendor-statements/columns?supplier=S%201");
});

test("cancelling the dialog leaves the first answer, so the screen shows the server's sentence; nothing is saved or re-sent", async () => {
  const { view, puts } = columns();
  view.ask = async () => false;
  let sent = 0;
  const result = await view.upload(view.BANK, new File(["x"], "a.csv"), "", async () => { sent++; return refusal(); });
  assert.equal(sent, 1);
  assert.equal(puts.length, 0);
  assert.equal(result.ok, false);
});

test("a refusal of the save is handed back to the dialog as its error sentence", async () => {
  const { view, globals } = columns();
  globals.answer = async () => ({ ok: false, data: { detail: "a date column is needed" } });
  let told = "";
  view.ask = async (_, { save }) => { told = await save({}); return false; };
  await view.upload(view.BANK, new File(["x"], "a.csv"), "", async () => refusal());
  assert.equal(told, "a date column is needed");
});

test("a file that needs nothing is uploaded once and no dialog opens", async () => {
  const { view } = columns();
  view.ask = async () => { throw new Error("no dialog expected"); };
  let sent = 0;
  const result = await view.upload(view.BANK, new File(["x"], "ours.csv"), "", async () => { sent++; return { ok: true, data: {} }; });
  assert.deepEqual([sent, result.ok], [1, true]);
});

test("rows left out are collapsed under their count, grouped by reason, for both import answers", () => {
  const { view } = columns();
  const bank = { skipped: 6, skipped_rows: [{ row: 1, why: "account information above the column headings" }, { row: 2, why: "account information above the column headings" },
    { row: 9, why: "a total or summary line" }] };
  const html = view.skippedHtml(bank);
  assert.match(html, /<details data-skipped-rows><summary>6 rows left out<\/summary>/, "the count is the import's own, the list is what it sent");
  assert.match(html, /account information above the column headings · 2 rows/);
  assert.match(html, /a total or summary line · 1 row/);
  assert.doesNotMatch(html, /\(s\)/);
  const vendor = view.skippedHtml({ skipped: [{ row: 1, why: "x" }] });
  assert.match(vendor, /<summary>1 row left out<\/summary>/, "a supplier statement sends the list itself");
  assert.equal(view.skippedHtml({ skipped: 0, skipped_rows: [] }), "");
  assert.equal(view.skippedHtml({ skipped: [] }), "");
});
