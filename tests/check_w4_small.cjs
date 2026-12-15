// The small-decision screens (owner, 12 Dec): the Monthly review page draws its sections with no Action column and no
// "+" before an amount, and the award and price-rise panels show the server's figures and ask for a reason.
// Run: node --test tests/check_w4_small.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const { world, load } = require("./ops_support.cjs");

const globals = () => world({ can: ["sod.review"], extra: { Router: { register() {}, context: {} }, Nav: {}, statusBadge: (status) => `<span class="badge">${status}</span>`, plural: (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}` } });
const view = () => load("views/monthly-review.js", "MonthlyReviewView", globals());

const data = {
  month: "2026-11", scope: "reviewers", from: "2026-11-01", to: "2026-11-30", reviewed: null, can_mark: true,
  counts: { exceptions: 1, small_decisions: 2, runs_signed_alone: 1, new_suppliers_paid: 0, unmatched_bank_lines: 1 },
  exceptions: [{ record: "GRN-1", what: "Received its own request", who: "Rahul Deshmukh", reason: "Store closed", rule: "SOD-10 v2" }],
  small_decisions: [
    { record: "RFQ-1", decision: "Other supplier", who: "Neha Kulkarni", amount: "36400.00", extra: "1320.00", reason: "Delivers sooner", automatic: false },
    { record: "BC-2627-0001", decision: "Budget top-up", who: "Autopilot", amount: "1000.00", extra: null, reason: "Trial tooling", automatic: true },
  ],
  runs_signed_alone: [{ run: "PYR-2627-0012", signer: "Anil Mehta", total: "384620.00", status: "paid" }],
  new_suppliers_paid: [],
  unmatched_bank_lines: [{ line: 1, utr: "HDFC1", narration: "BANK CHARGES", value_date: "2026-11-30", amount: "590.00", direction: "withdrawal" }],
};

test("the review tables have no Action column and no plus sign before an amount", () => {
  const v = view();
  v.scope = "reviewers";
  const tables = v.tables(data);
  for (const html of Object.values(tables)) {
    assert.doesNotMatch(html, /data-column="actions"/);
    assert.doesNotMatch(html, /\+\s*₹/);
  }
  assert.match(tables.small_decisions, /Extra cost/);
  assert.match(tables.small_decisions, /Autopilot/);
  assert.match(tables.small_decisions, /₹1,320\.00/);
});

test("the status line asks for one note and offers Mark reviewed only while the month is open to review", () => {
  const v = view();
  assert.match(v.statusLine(data), /Mark reviewed/);
  assert.match(v.statusLine({ ...data, can_mark: false }), /To review/);
  assert.doesNotMatch(v.statusLine({ ...data, can_mark: false }), /Mark reviewed/);
  const done = v.statusLine({ ...data, reviewed: { by_name: "Vikram Joshi", at: "2026-12-02T10:00:00+05:30", note: "Ask Finance" } });
  assert.match(done, /<b>Reviewed<\/b> by Vikram Joshi/);
  assert.match(done, /Note: Ask Finance/);
});

test("the Period picker starts at this month so far (the month to open on is the server's, w4 fix 1)", () => {
  assert.deepEqual(JSON.parse(JSON.stringify(view().months(2))), [["2026-12", "December 2026 so far"], ["2026-11", "November 2026"]]);
});

test("the menus add exactly the Monthly review item for the reviewer, and the Admin has none (owner, 15 Dec)", () => {
  const nav = fs.readFileSync(path.join(__dirname, "../ui/js/nav.js"), "utf8");
  assert.match(nav, /page\("monthly-review", "Monthly review"/);
  assert.match(nav, /\["monthly-review", "Monthly review", "monthly-review", \{ needs: "sod\.review sod\.review_manager" \}\]/);
  assert.doesNotMatch(nav, /"monthly-review", "configuration"/); // the configuration-only Admin does not
});

test("the award and price-rise panels carry no explanatory sentence and no plus before an amount", () => {
  for (const file of ["views/rfq-small-award.js", "views/po-small-price.js"]) {
    const source = fs.readFileSync(path.join(__dirname, "../ui/js", file), "utf8");
    assert.doesNotMatch(source, /\+\$\{|\+₹/, `${file} puts a plus before an amount`);
    assert.match(source, /Reason, required/);
    assert.match(source, /Goes on the Manager's monthly review|Goes on the Manager\\'s monthly review/);
  }
});
