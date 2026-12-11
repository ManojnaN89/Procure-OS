// Supplier onboarding screens (owner, 12 Dec): Finance's Suppliers menu entry, its list and review page, and the supplier's
// registration page. Run: node --test tests/check_supplier_onboarding.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const ui = (file) => fs.readFileSync(path.join(__dirname, "../ui", file), "utf8");
const escapeHtml = (value) => String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const run = (file, name, globals = {}) => vm.runInNewContext(ui(`js/${file}`) + "\n" + name, globals, { filename: file });
const rupeeDigits = run("badges.js", "rupeeDigits");
const UI = run("ui-kit.js", "UI", {
  escapeHtml, rupeeDigits, formatRupees: run("badges.js", "formatRupees", { rupeeDigits }), tidyMoney: run("badges.js", "tidyMoney", { rupeeDigits }),
  Router: { mayReadAutopilotLog: () => true }, businessToday: () => "2026-12-04", document: { readyState: "loading", addEventListener() {} },
});
const realKit = run("views/fin-kit.js", "FinKit", { UI, escapeHtml, Terms: { plain: (x) => x }, plural: (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}` });
// FinKit.table builds its markup in a detached element; with no browser here, the kit's own table is drawn instead
const FinKit = { ...realKit, table: ({ foot, emptyText, emptyLink, ...options }) => UI.dataTable({ ...options, empty: options.empty ?? (emptyText || "No records") }) };
const view = run("views/finance-suppliers.js", "FinanceSuppliers", { UI, FinKit, escapeHtml, plural: (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}` });

const CASE = {
  id: 12, code: "SUP-010", stage: "checks", stage_word: "Checks to do", name: "Bhima Fasteners", supplier_name: "Bhima Fasteners Private Limited",
  email: "accounts@bhimafasteners.example", invited_at: "2026-12-01T05:00:00Z", details_at: "2026-12-04T06:00:00Z", category: "Fasteners",
  invited_by_role: "Buyer", gstin: "27AABCB0000F1Z5", flags: 1, auto_ran_at: "2026-12-04T06:12:00Z", more_message: null,
  can: { check: true, pass: false, ask_more: true, reject: true, edit: true },
  auto: [
    { code: "pan_format", label: "PAN format", result: "passed", found: "AABCB0000F · a company (fourth letter C)", goes_to: null },
    { code: "bank_holder", label: "Bank holder against legal name", result: "flag", found: "Holder Patil Engineering Works, not Bhima Fasteners", goes_to: "Manager" },
  ],
  finance: [
    { code: "gst_portal", label: "GST portal lookup", done: true, found: "Active, name matches · gst.png", date: "2026-12-04T07:00:00Z", document_id: 5, file: "gst.png", needs_file: true },
    { code: "udyam", label: "Udyam verify", done: false, found: "", date: null, document_id: null, file: null, needs_file: true },
    { code: "bank_callback", label: "Bank call-back", done: false, found: "", date: null, document_id: null, file: null, needs_file: false },
  ],
  documents: [{ label: "PAN card", filename: "pan.pdf", size: 182000, at: "2026-12-04T06:00:00Z", verified: false, document_id: 7 }],
  history: [{ at: "2026-12-04T06:00:00Z", who: "Supplier", what: "Sent details", automated: false }],
  details: { legal_name: "Bhima Fasteners Private Limited", address: "Plot 14\nKhalumbre", account: "****2345", holder_flag: true },
};

test("Finance's menu has one Suppliers entry, between Payments and Reconciliation, for Finance only", () => {
  const nav = ui("js/nav.js");
  const keys = [...nav.matchAll(/^\s{4}\{ key: "([a-z-]+)"/gm)].map((m) => m[1]);
  assert.equal(keys.filter((key) => key === "finance-suppliers").length, 1);
  assert.ok(keys.indexOf("payments") < keys.indexOf("finance-suppliers") && keys.indexOf("finance-suppliers") < keys.indexOf("reconciliation"));
  assert.match(nav, /key: "finance-suppliers", label: "Suppliers", icon: "users", roles: \["finance"\]/);
  assert.match(ui("js/router.js"), /"finance-suppliers": FinanceSuppliers/);
});

test("the checks card: seven automatic checks with no button, Finance's own with exactly one button per row", () => {
  const html = view.checksCard(CASE);
  const [auto, finance] = html.split("By Finance");
  assert.doesNotMatch(auto, /btn-next/, "the automatic checks have no action");
  assert.equal((finance.match(/btn-next/g) || []).length, CASE.finance.length);
  assert.match(auto, /is-red/, "the flag and what it found are red");
  assert.match(auto, /Manager/, "a flag says it goes to the Manager");
  assert.match(finance, /data-check="udyam"[^>]*>Attach</);
  assert.match(finance, /data-check="bank_callback"[^>]*>Record call</);
  assert.match(finance, /data-file="5"[^>]*>View</, "a done check shows its evidence");
  assert.match(html, /1 of 3 done/);
  assert.doesNotMatch(html, /\+\s*₹/, "no plus before an amount");
});

test("the trail and its sentence follow the stage and who has it", () => {
  const steps = view.steps(CASE);
  assert.deepEqual(JSON.parse(JSON.stringify(steps.map((step) => [step.name, step.state]))),
    [["Invited", "done"], ["Details sent", "done"], ["Finance checks", "now"], ["Manager approves", "todo"], ["Active", "todo"]]);
  const sentence = view.sentence(CASE);
  assert.match(sentence, /Checks to do/);
  assert.match(sentence, /1 flag goes to the Manager/);
  assert.match(sentence, /1 of 3 checks by Finance done/);
  assert.match(sentence, /With you/);
  const manager = view.steps({ ...CASE, stage: "manager", can: { check: false } }).map((step) => step.state);
  assert.deepEqual(JSON.parse(JSON.stringify(manager)), ["done", "done", "done", "now", "todo"]);
  assert.match(view.sentence({ ...CASE, stage: "manager", can: { check: false } }), /Waiting for the Manager/);
  assert.equal(view.steps({ ...CASE, stage: "rejected" })[2].state, "stop");
});

test("the details tab shows the account masked and the bank holder in red when the check flagged it", () => {
  const html = view.detailsPane(CASE);
  assert.match(html, /\*\*\*\*2345/);
  assert.match(html, /<dd class="is-red">/);
  assert.doesNotMatch(html, /\d{9,}/, "no whole account number is ever drawn");
});

test("the registration page is its own page: no app shell, no sign-in, not indexed, nothing but its own API", () => {
  const html = ui("supplier-registration.html");
  const code = ui("js/supplier-registration.js");
  assert.match(html, /noindex/);
  assert.doesNotMatch(html, /nav\.js|auth\.js|router\.js|navGroups/);
  assert.match(html, /\/js\/supplier-registration\.js/);
  assert.match(code, /\/api\/supplier-registration\//);
  assert.doesNotMatch(code, /Authorization|localStorage|Auth\./, "no app session is read or sent");
  for (const label of ["Company", "Address", "Contact", "Bank", "Documents"]) assert.match(code, new RegExp(`section\\("${label}"|<h2 class="card-title">${label}<`));
  assert.match(code, /type="submit"[^>]*>Submit</, "one button: Submit");
});

test("review fixes: no instruction in a To do row, no disabled Checks passed, the role in the trail escaped, the address in words", () => {
  const finance = view.checksCard(CASE).split("By Finance")[1];
  assert.doesNotMatch(finance, /Call a number|not from the form/, "a To do row shows no explanatory sentence");
  assert.match(view.checksCard(CASE), /data-column="result"[^>]*class="[^"]*table-status|class="[^"]*table-status[^"]*"[^>]*data-column="result"/, "the result is centred like a status");
  const steps = view.steps({ ...CASE, invited_by_role: "<b>Buyer</b>" });
  assert.doesNotMatch(steps[0].lines.join(""), /<b>/);
  const details = view.detailsPane({ ...CASE, details: { ...CASE.details, city: "Chakan, Pune", state_name: "Maharashtra", state_code: "27", pincode: "410501",
    contact_name: "Suresh Patil", contact_designation: "Accounts manager" } });
  assert.match(details, /Maharashtra, 410501/);
  assert.match(details, /Chakan, Pune/);
  assert.match(details, /Suresh Patil, Accounts manager/);
  assert.doesNotMatch(ui("js/views/finance-suppliers.js"), /id="supPass"[^>]*disabled/);
});

test("Finance's menu hides the buying side's supplier pages, by the Finance view and not by company", () => {
  const nav = ui("js/nav.js");
  assert.match(nav, /menu\.key === "supplier-management" && financeView && !holdsRole\(menu\.roles\)/);
  assert.doesNotMatch(nav, /apex/i);
});
