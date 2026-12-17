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

async function opened(draft) {
  const API = { getJSON: async (url) => (url.includes("/vendors") ? [] : draft) };
  const globals = world({ can: ["invoice.book"], extra: { Event, API, Terms: { plain: String } } });
  const box = { innerHTML: "", querySelector: () => null, querySelectorAll: () => [] };
  const preview = { innerHTML: "", closest: () => null, querySelector: () => null };
  const view = load("views/invoices.js", "InvoicesView", globals);
  await view.reviewDraft("1", box, preview, { current: () => true, onDismiss() {} }).catch(() => {});
  return box.innerHTML;
}

test("what Enter invoice would refuse is on the draft before it is pressed", async () => {
  const html = await opened({ ...read, id: 1, status: "pending", supplier_code: "S1", number: "N1", date: "2026-11-06", type: "invoice",
    problems: [], checks: {}, assumptions: [], warnings: ["The same invoice number is already on file as PI-2627-000001"] });
  assert.match(html, /Check against the document/);
  assert.match(html, /already on file as PI-2627-000001/);
});

test("an order printed that was not used is noted on the draft", async () => {
  const html = await opened({ ...read, id: 1, status: "pending", supplier_code: "S1", number: "N1", date: "2026-11-06", type: "invoice",
    problems: [], checks: {}, warnings: [], assumptions: ["The invoice prints order PO-9, an order of S2, not of S1; its lines were matched to PO-1 by item"] });
  assert.match(html, /Noted while reading/);
  assert.match(html, /prints order PO-9/);
});
