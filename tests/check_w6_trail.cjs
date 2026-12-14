// The Buyer's record pages (request, RFQ, purchase order) draw the shared trail card (UI.trailCard) and not the old one-line
// trail; the card's states come from UI.trailSteps. The pages' own markup is checked in check_cx_demo_screens (request),
// check_rfq_screens and check_po_screens.
// Run: node --test tests/check_w6_trail.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const { world } = require("./ops_support.cjs");

const source = (file) => fs.readFileSync(path.join(__dirname, "../ui/js", file), "utf8");

test("no Buyer record page or Manager decision page draws the old one-line trail or keeps its own copy of the trail card", () => {
  for (const file of ["views/rfqs.js", "views/purchase-orders.js", "views/requisitions.js", "views/decision-page.js"]) {
    const text = source(file);
    assert.match(text, /UI\.trailCard\(/, `${file} draws the trail card`);
    assert.doesNotMatch(text, /purchaseTrail|rec-std-trail|rec-train-compact|trail: this\./, `${file} has no one-line trail`);
  }
  for (const file of ["views/fin-kit.js", "views/ops-kit.js"]) {
    assert.doesNotMatch(source(file), /<section class="card fin-trail-card">/, `${file} does not carry the card: it is in the UI kit`);
  }
});

test("trail states: red beats done beats part beats the current step (the first step not done, even half filled); a stopped case ends at the red cross", () => {
  const { UI } = world();
  const states = (facts, options) => Array.from(UI.trailSteps(facts, options), (step) => `${step.name}:${step.state}`);
  assert.deepEqual(states([{ name: "A", done: true }, { name: "B", part: true }, { name: "C" }, { name: "D" }]), ["A:done", "B:part", "C:todo", "D:todo"]);
  assert.deepEqual(states([{ name: "A", done: true }, { name: "B", bad: true, part: true }, { name: "C" }]), ["A:done", "B:late", "C:todo"]);
  assert.deepEqual(states([{ name: "A", done: true }, false, { name: "B", now: true }, { name: "C" }]), ["A:done", "B:now", "C:todo"], "a step left out is not drawn");
  const stopped = UI.trailSteps([{ name: "Request", done: true }, { name: "Approval", bad: true }, { name: "PO" }], { stop: { name: "Rejected", lines: ["9 Dec"] } });
  assert.deepEqual(Array.from(stopped, (step) => `${step.name}:${step.state}`), ["Request:done", "Rejected:stop"]);
});

test("the trail card: a status line only with a sentence or a button, the one primary button at its end", () => {
  const { UI } = world();
  const steps = UI.trailSteps([{ name: "Request", done: true, lines: ["9 Dec", { text: "2 of 3", tone: "amount" }] }, { name: "RFQ" }]);
  assert.doesNotMatch(UI.trailCard({ label: "Trail", steps }), /fin-status-line/);
  const html = UI.trailCard({ label: "Trail", steps, status: UI.statusLine([{ b: "Waiting for quotes" }, { red: "1 day late" }, { with: "With Neha" }]),
    action: UI.nextStep("Compare", { primary: true }) });
  assert.match(html, /<p><b>Waiting for quotes<\/b> · <span class="is-red">1 day late<\/span> · <span class="is-with">With Neha<\/span><\/p><button[^>]*class="btn btn-primary"[^>]*>Compare<\/button><\/div>/);
  assert.match(html, /class="is-amount">2 of 3</);
  assert.equal((html.match(/btn-primary/g) || []).length, 1);
});
