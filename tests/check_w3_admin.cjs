// Round 2, wave 3 (12 Dec), Admin and the Finance panels: the grouped side panel of the kit, the Change jobs check in the
// words of the rules in force, only a real conflict warns, the jobs a company uses, the tax-share arithmetic in paise.
// Run: node --test tests/check_w3_admin.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const ui = (file) => fs.readFileSync(path.join(__dirname, "../ui", file), "utf8");
const escapeHtml = (value) => String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const load = (file, name, globals = {}) => vm.runInNewContext(ui(`js/${file}`) + "\n" + name, globals, { filename: file });
const rupeeDigits = load("badges.js", "rupeeDigits");
const base = {
  escapeHtml, rupeeDigits, formatRupees: load("badges.js", "formatRupees", { rupeeDigits }), tidyMoney: load("badges.js", "tidyMoney", { rupeeDigits }),
  Router: { mayReadAutopilotLog: () => true, register() {} }, businessToday: () => "2026-12-04", Auth: { me: { user_id: 1 }, can: () => true },
  document: { readyState: "loading", addEventListener() {}, createElement: () => ({ set innerHTML(html) { this.html = html; }, get innerHTML() { return this.html; },
    content: { querySelectorAll: () => [{ closest: () => null }] } }) },
};
const UI = load("ui-kit.js", "UI", base);

test("the grouped side panel: who and how much with a status pill, the AI line, labelled groups, the folded change, the buttons at the bottom", () => {
  const html = UI.sidePanel({
    id: "p", title: "Sahyadri Netlink Pvt Ltd", subtitle: "PI-1 · Network AMC", amount: "24000.00", amountNote: "taxable", status: UI.pill("To confirm", "waiting"),
    ai: "The line reads a service", groups: [{ label: "Section picked", html: UI.panelRows([["Rate", "0.1%", "a year"]]) }, { label: "Empty", html: "" }],
    change: { label: "Change section", html: "<select name=s></select>" }, form: "f",
    footer: UI.panelButtons({ form: "f", primary: "Confirm 194Q" }), modal: true,
  });
  assert.match(html, /<dialog class="suite-side suite-side-grouped suite-side-modal"/);
  assert.match(html, /<h2 id="p-title"[^>]*>Sahyadri Netlink Pvt Ltd<\/h2>/);
  assert.match(html, /class="sp-amount">₹24,000\.00<small>taxable<\/small>/);
  assert.match(html, /sp-sum.*To confirm/s);
  assert.match(html, /class="sp-ai".*The line reads a service/s);
  assert.match(html, /<section class="sp-group"><h3>Section picked<\/h3>/);
  assert.doesNotMatch(html, /Empty/, "a group with nothing in it is left out");
  assert.match(html, /<details class="sp-fold"><summary>Change section<\/summary>/);
  assert.ok(html.indexOf("sp-ai") < html.indexOf("sp-group") && html.indexOf("sp-group") < html.indexOf("sp-fold"), "AI line, groups, folded change in order");
  assert.match(html, /<form id="f" class="sp-form">/);
  assert.ok(html.indexOf("suite-side-foot") > html.indexOf("</form>"), "the buttons sit under the body, outside the scrolling form");
  assert.match(html, /data-panel-cancel>Cancel<\/button>\s*<button type="submit" class="btn btn-primary" data-panel-primary form="f">Confirm 194Q/);
});

test("a panel without groups is still the record panel the other screens use", () => {
  const html = UI.sidePanel({ id: "r", title: "PO-1 · Pump", number: "PO-1", status: "", amount: "100", body: "<p>x</p>" });
  assert.doesNotMatch(html, /suite-side-grouped|sp-group/);
  assert.match(html, /suite-side-head/);
});

test("rows, a value with its bar, a choice and a flush table group", () => {
  assert.match(UI.panelRows([["Picked from", "Supplier's default", "the item has no section"], null]), /<dt>Picked from<\/dt><dd>Supplier's default<span class="sp-muted">the item has no section<\/span><\/dd>/);
  const value = UI.panelValue("₹24,000.00 of ₹50,00,000.00", { share: 0.5, shareLabel: "0.5% of the yearly limit", note: "this invoice included" });
  assert.match(value, /<i style="inline-size:0.5%">/);
  assert.match(UI.panelValue("x", { share: 250 }), /inline-size:100%/, "a bar never passes its box");
  assert.match(UI.panelChoices("what", [{ value: "a", label: "A", hint: "h", checked: true }, { value: "b", label: "B" }]), /<input type="radio" name="what" value="a" checked><span>A<span class="sp-muted">h<\/span>/);
  assert.match(UI.sidePanel({ id: "h", title: "t", groups: [{ label: "", html: "<table></table>", flush: true }] }), /<section class="sp-group is-flush">/);
});

test("the share of a limit is worked out in paise, one decimal", () => {
  const FinKit = load("views/fin-kit.js", "FinKit", { ...base, UI, Terms: { plain: (x) => x } });
  assert.equal(FinKit.share("24000.00", "5000000.00"), "0.4");
  assert.equal(FinKit.share("2763400.00", "5000000.00"), "55.2");
  assert.equal(FinKit.share("5000000.00", "5000000.00"), "100.0");
  assert.equal(FinKit.share("1", "0"), null, "no limit, no share");
});

const rules = {
  duties: { Operations: ["requester", "receiver"], Finance: ["invoice_approver", "payer"], Buyer: ["po_maker"], Requester: ["requester"] },
  pairs: [
    { a: "requester", b: "receiver", mode: "allowed_logged", rule: "SOD-REQ v1", words: "Asking for the goods and receiving the goods: one person may, with a reason logged." },
    { a: "invoice_approver", b: "payer", mode: "needs_independent", rule: "SOD-INV v1", words: "Approving the invoice and signing the payment: one person may, but a second signer is needed." },
    { a: "po_maker", b: "payer", mode: "block", rule: "SOD-PO v1", words: "Making the order and signing the payment: never allowed for one person." },
  ],
};
const People = load("views/configuration-people.js", "ConfigurationPeople", {
  ...base, UI, ConfigUI: {}, API: {}, Terms: {}, Labels: {}, plural: (n, w) => `${n} ${w}`,
});

test("the two-person check says what the rules in force say of the jobs ticked together", () => {
  const rahul = People.dutyCheck(rules, ["Operations"]);
  assert.deepEqual(rahul.conflicts, []);
  assert.equal(rahul.notes.length, 1);
  assert.match(People.checkHtml(rules, ["Operations"], "Rahul"), /Two-person rule holds\.[\s\S]*with a reason logged/);
  const both = People.dutyCheck(rules, ["Buyer", "Finance"]);
  assert.equal(both.conflicts.length, 1, "making an order and signing its payment is a block in this company");
  assert.match(People.checkHtml(rules, ["Buyer", "Finance"], "Neha"), /Two-person rule broken\.[\s\S]*never allowed/);
  assert.match(People.checkHtml(null, ["Buyer"], "Neha"), /not available/, "no rules loaded: no guess");
});

test("the banner warns only for a real conflict: Finance approving and paying is allowed with an independent signer", () => {
  const people = [
    { name: "Anil Mehta", active: true, roles: [{ role: "Finance" }] }, { name: "Rahul", active: true, roles: [{ role: "Operations" }] },
  ];
  assert.deepEqual(People.realConflicts(people, rules), []);
  assert.deepEqual(People.realConflicts(people, null), [], "rules not loaded: no banner");
  const two = [{ name: "Neha", active: true, roles: [{ role: "Buyer" }, { role: "Finance" }] }, { name: "Gone", active: false, roles: [{ role: "Buyer" }, { role: "Finance" }] }];
  const found = People.realConflicts(two, rules);
  assert.equal(found.length, 1);
  assert.equal(found[0].name, "Neha");
  assert.match(found[0].words, /never allowed/);
});

test("jobs are plain text, the place says where, and only the jobs a company uses are offered first", () => {
  const data = { locations: [{ code: "CHK", name: "Plant, Chakan" }],
    people: [{ roles: [{ role: "Operations", location: "CHK" }, { role: "Requester" }] }, { roles: [{ role: "Admin" }] }, { roles: [] }] };
  assert.equal(People.jobsText(data.people[0]), "Operations, Requester");
  assert.equal(People.jobsText(data.people[1]), "Administrator");
  assert.equal(People.jobsText(data.people[2]), "—");
  assert.equal(People.placeText(data.people[0], data), "Plant, Chakan, All places");
  assert.deepEqual([...People.companyJobs(data)].sort(), ["Admin", "Operations", "Requester"]);
});

test("the Admin tables use the kit's Action column and centre dates and status", () => {
  const F = load("views/config-rule-form.js", "ConfigRuleForm", { ...base, UI, ConfigUI: {} });
  const html = F.table("Rules", [["band", "Value band", true], ["from", "In force from", false, "date"], ["actions", ""]],
    [{ band: "Up to ₹50,000", from: "1 Nov 2026", actions: F.step("rule", "Change", "7", "Change rule") }], "none");
  assert.match(html, /data-column="actions"[^>]*>\s*Action/, "the Action header");
  assert.match(html, /data-column="from"[^>]*class="[^"]*col-center/, "dates centred");
  assert.match(html, /data-column="band"[^>]*class="[^"]*num/, "a band is a number column, right");
  assert.match(html, /<button type="button" class="btn btn-sm btn-next" data-config-action="rule" data-key="7"/, "one soft Action button");
});
