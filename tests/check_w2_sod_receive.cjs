// The receive page asks for a reason when the person receives goods they asked for (owner, 12 Dec: `sod_rule`
// requester+receiver allowed with a logged reason). Run: node --test tests/check_w2_sod_receive.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
const { world, load } = require("./ops_support.cjs");

/** A stand-in for the posted form: the inputs `send` reads, by class, and one line of 5 received. */
function form({ reason } = {}) {
  const value = (v) => ({ value: v, focus() { this.focused = true; } });
  const fields = { ".recv-note": { textContent: "" }, "#recvPost": { disabled: false },
    ".recv-challan": value("DC-1"), ".recv-invoice": value(""), ".recv-eway": value(""), ".recv-vehicle": value(""),
    ".recv-lr": value(""), ".recv-remarks": value("") };
  if (reason !== undefined) fields[".recv-sod-reason"] = value(reason);
  const line = { dataset: { line: "1", name: "Pump casing", uom: "pcs" },
    querySelector: (s) => ({ ".recv-qty": value("5"), ".recv-rej": value(""), ".recv-why": value("") })[s] || null,
    querySelectorAll: () => [] };
  return { fields, querySelector: (s) => fields[s] ?? null, querySelectorAll: (s) => (s === "tr[data-line]" ? [line] : []) };
}

const view = (box, posted) => {
  const globals = world({ can: ["grn.create"], extra: { Router: { context: {}, mayReadAutopilotLog: () => true },
    Nav: {}, Labels: { term: () => "Location" }, statusBadge: String,
    document: { readyState: "loading", addEventListener() {}, getElementById: () => box, querySelector: () => ({}) },
    API: { postJSON: async (url, body) => { posted.push({ url, body }); return { ok: false, data: { detail: "stop" } }; } } } });
  return load("views/receiving.js", "ReceivingView", globals);
};

test("the person who asked for the goods must give a reason, and it is sent as sod_reason", async () => {
  const posted = [];
  const empty = form({ reason: "  " });
  await view(empty, posted).send("PO-1");
  assert.equal(posted.length, 0, "nothing is posted without a reason");
  assert.match(empty.fields[".recv-note"].textContent, /say why you are receiving them yourself/);
  assert.ok(empty.fields[".recv-sod-reason"].focused);

  const given = form({ reason: " Only person at the gate tonight " });
  await view(given, posted).send("PO-1");
  assert.equal(posted.length, 1);
  assert.equal(posted[0].body.sod_reason, "Only person at the gate tonight");
});

test("anyone else posts without a reason field and sends no sod_reason", async () => {
  const posted = [];
  await view(form(), posted).send("PO-1");
  assert.equal(posted.length, 1);
  assert.equal("sod_reason" in posted[0].body, false);
});
