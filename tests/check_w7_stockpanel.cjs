// The "Check stock levels" panel says what happened to the requests it made, and never shows empty brackets.
// Run: node --test tests/check_w7_stockpanel.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
const { load } = require("./ops_support.cjs");

const view = () => load("views/requisitions.js", "RequisitionsView", { Notifications: { subscribe() {} }, plural: (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}` });
const made = (no, outcome, submit_error = null) => ({ no, outcome, submit_error });

test("one request approved by Autopilot is one approved and none left as drafts", () => {
  const v = view();
  const counts = v.replenishCounts([made("PR-1", "approved")]);
  assert.deepEqual([counts.approved, counts.waiting, counts.drafts.length], [1, 0, 0]);
  const words = v.replenishWords([made("PR-1", "approved")], true);
  assert.equal(words, "1 approved automatically, 0 waiting for approval");
  assert.doesNotMatch(words, /\(\)|draft/);
});

test("drafts show their reasons in brackets only when there are reasons", () => {
  const v = view();
  assert.equal(v.replenishWords([made("PR-1", null)], true), "0 approved automatically, 0 waiting for approval, 1 request left as drafts");
  assert.equal(v.replenishWords([made("PR-1", null, "no approver"), made("PR-2", null, "no approver")], true),
    "0 approved automatically, 0 waiting for approval, 2 requests left as drafts (no approver)");
});

test("the toast lists only what happened", () => {
  const v = view();
  assert.equal(v.replenishWords([made("PR-1", "approved"), made("PR-2", "submitted"), made("PR-3", null, "why")], false),
    "1 approved automatically · 1 waiting for approval · 1 request left as drafts");
});

test("a typed request held as a possible repeat says who decides it, and a declined one says so", () => {
  const { world } = require("./ops_support.cjs");
  const v = load("views/requisitions.js", "RequisitionsView", { Notifications: { subscribe() {} }, UI: world().UI, formatQty: String });
  const row = (review) => v.materialRow({ no: "MR-1", status: "open", lines: [], review });
  const held = row({ state: "held", decider: "Vikram Joshi" });
  assert.deepEqual([held.stage, held.status_word], ["need_review", "Waiting for approval"]);
  assert.match(held.next, /Vikram Joshi.* to check it is not a repeat/);
  const declined = row({ state: "declined", decider: null });
  assert.deepEqual([declined.stage, declined.status_word, declined.next], ["declined", "Declined", "View activity"]);
  assert.equal(row(null).stage, "store_check");
});
