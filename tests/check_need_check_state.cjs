// The Demand screen's need-check line: a person's decision ends the flag (ui/js/views/demand.js).
// Run: node --test tests/check_need_check_state.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
const { world, load } = require("./ops_support.cjs");

const demand = () => {
  const globals = world({ can: ["demand.view"], extra: { Router: { context: {} }, Nav: {}, Why: { render: () => "" } } });
  const view = load("views/demand.js", "DemandView", globals);
  view.needNames = new Map();
  view.kindTitle = (kind) => kind;
  return view;
};

const flagged = { outcome: "Flag", reasons: ["Similar open request"] };

test("a flagged line still held for a person says Held and asks for a review", () => {
  const view = demand();
  const state = view.needState({ status: "held", need_why: flagged });
  assert.deepEqual([state.label, state.act, state.next], ["Held", true, "Review need check"]);
});

test("a flagged line a person confirmed no longer shows as held or flagged", () => {
  const view = demand();
  const state = view.needState({ status: "submitted", need_why: flagged });
  assert.deepEqual([state.label, state.act, state.next], ["Confirmed", false, "Follow the demand"]);
  assert.doesNotMatch(String(view.needStatus({ status: "submitted", need_why: flagged })), /Flagged|Held/);
  assert.equal(view.needRecord({ id: 1, status: "submitted", need_why: flagged }).nextStep, "Follow the demand");
});

test("a declined line is closed and a clean line is Checked", () => {
  const view = demand();
  assert.equal(view.needState({ status: "declined", need_why: flagged }).label, "Declined");
  assert.equal(view.needState({ status: "submitted", need_why: { outcome: "Go" } }).label, "Checked");
  assert.equal(view.needState({ status: "pending", need_why: null }).label, "Not checked");
});
