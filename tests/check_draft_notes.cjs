// The invoice draft page: the percentage is shown only when the reading has lines and totals; otherwise it says what to check.
// Run: node --test tests/check_draft_notes.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
const { world, load } = require("./ops_support.cjs");

function view() {
  const globals = world({ can: ["invoice.book"], extra: { Event, Terms: { plain: String } } });
  return load("views/invoices.js", "InvoicesView", globals);
}

const read = { confidence: "0.95", total: "100", taxable: "90", lines: [{ po_no: "PO-1", unmatched: false }] };

test("a reading with lines and totals shows its confidence", () => {
  assert.equal(view().readingNote(read), "Reading confidence 95%");
});

test("no matched line says what to check instead of the percentage", () => {
  const note = view().readingNote({ ...read, lines: [] });
  assert.match(note, /no line was matched/);
  assert.doesNotMatch(note, /%/);
  assert.match(view().readingNote({ ...read, lines: [{ unmatched: true }] }), /no line was matched/);
});

test("missing totals say what to check instead of the percentage", () => {
  const note = view().readingNote({ ...read, total: null });
  assert.match(note, /totals were not all read/);
  assert.doesNotMatch(note, /%/);
  assert.match(view().readingNote({ ...read, taxable: null }), /totals were not all read/, "no tax figure read at all");
  assert.match(view().readingNote({ ...read, taxable: null, cgst: "5", sgst: "5" }), /95%/);
  assert.match(view().readingNote({ ...read, taxable: null, path: "qr" }), /95%/, "a QR reading has the total only");
});
