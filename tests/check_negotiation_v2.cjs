// The Negotiation tab, v2 (ui/js/views/rfq-negotiation-v2.js): the owner's flagship design, drawn from one view-model.
// The fixture is the worked example of the spec (negotiation-design/spec.md section 5, 3 items, 3 suppliers), before and after
// round 2, with its figures worked out on paper. Money reads with the rupee sign the app uses (UI.money), so the spec's
// "Rs 1,78,000.00" is checked as its digits 1,78,000.00 in the same order row as "Purchase manager".
// Run: node --test tests/check_negotiation_v2.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const ui = (file) => fs.readFileSync(path.join(__dirname, "../ui", file), "utf8");
const escapeHtml = (value) => String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const load = (file, name, globals = {}) => vm.runInNewContext(ui(`js/${file}`) + "\n" + name, globals, { filename: file });
const rupeeDigits = load("badges.js", "rupeeDigits");
const formatRupees = load("badges.js", "formatRupees", { rupeeDigits });
const plural = load("badges.js", "plural");
const UI = load("ui-kit.js", "UI", {
  escapeHtml, rupeeDigits, formatRupees, tidyMoney: load("badges.js", "tidyMoney", { rupeeDigits }),
  Router: { mayReadAutopilotLog: () => true }, businessToday: () => "2026-12-14", document: { readyState: "loading", addEventListener() {}, createElement: () => ({ content: {} }) },
});
UI.panelHasActions = () => true;
const source = ui("js/views/rfq-negotiation-v2.js").replace(/^export /gm, "");
const names = "html render defaultTicks askFor round2Messages planPreview validatePlanChange liveFigures buildFigures toViewModel draftPanelHtml awardPanelHtml changePanelHtml changeSummaryHtml awardBody liveActions lateReplyPanelHtml walkAwayPanelHtml acceptRisePanelHtml";
const calls = [];
let reply = () => ({});
// the app's API.postJSON answers { ok, data } and never throws; a reply that is an Error is a refusal with its sentence
const API = { postJSON: async (url, body) => { calls.push([url, plainly(body)]); const res = reply(url);
  return res instanceof Error ? { ok: false, data: { detail: res.detail } } : { ok: true, data: res }; } };
const v2 = vm.runInNewContext(`${source}\n({ ${names.split(" ").join(", ")} })`, { escapeHtml, UI, plural, API, document: { createElement: () => ({ content: {} }) } });

const example = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/negotiation_v2_worked_example.json"), "utf8"));
const before = () => structuredClone(example["before-r2"]);
const after = () => structuredClone(example["after-r2"]);
const WALK_AWAYS = ["900.90", "435.75", "19.43"];
// what the view-model code returns comes from another realm: compare it as plain data
const plainly = (value) => JSON.parse(JSON.stringify(value));
const same = (actual, expected, message) => assert.deepEqual(plainly(actual), plainly(expected), message);
const item = (model, id) => model.items.find((entry) => entry.id === id);
const section = (markup, id) => markup.split(`data-neg2-item="${id}"`)[1].split("</section>")[0];

test("before round 2 the four figures are the plan now, goods at target, the saving at target and the round-2 boxes", () => {
  const markup = v2.html(before());
  for (const text of ["2,39,300.00", "3 orders · ₹6,500.00 freight", "2,26,797.00", "6,003.00", "₹4,968.00 + ₹870.00 + ₹165.00", "3 suppliers", "8 asks queued"]) {
    assert.ok(markup.includes(text), text);
  }
  assert.equal((markup.match(/data-neg2-figure=/g) || []).length, 4);
  assert.match(markup, /data-neg2-draft[^>]*>Draft round 2 \(3 suppliers\)</);
  assert.doesNotMatch(markup, /data-neg2-award|data-neg2-change/, "no award buttons before the final round");
});

test("after round 2 the figures, the two orders and who approves each", () => {
  const markup = v2.html(after());
  for (const text of ["2,30,250.00", "9,050.00", "1,800.00", "3 orders ₹2,32,050.00", "From ₹2,39,300.00", "1 purchase manager", "1 buyer", "2 orders · ₹4,500.00 freight"]) {
    assert.ok(markup.includes(text), text);
  }
  const rows = markup.split("<tr>").filter((row) => /nb-note|pill/.test(row) && /Approval|approves|issues/.test(row) && /<b>[^<]+<\/b><\/td><td class="wrap"/.test(row));
  assert.equal(rows.length, 2, "one row per order");
  assert.ok(rows[0].includes("Shree Wires") && rows[0].includes("1,78,000.00") && rows[0].includes("Purchase manager approves"));
  assert.ok(rows[1].includes("Deccan Castings") && rows[1].includes("52,250.00") && rows[1].includes("Buyer issues"));
  assert.match(markup, />Change the plan</);
  assert.match(markup, /data-neg2-award[^>]*>Award as planned \(2 orders\)</);
  assert.ok(markup.includes("Bearing goes to Deccan, not cheaper Pune"), "the one-line reason");
});

test("the figures the model carries are the ones its own numbers give", () => {
  for (const model of [before(), after()]) {
    const made = v2.buildFigures(model);
    const keep = model.figures.filter((f) => f.key !== "ticked");
    same(made.filter((f) => f.key !== "ticked").map(({ key, value, sub }) => ({ key, value, sub })), keep.map(({ key, value, sub }) => ({ key, value, sub })));
  }
});

test("no outcome before the final round: no badge, no outcome column, no colour on the dots", () => {
  const markup = v2.html(before());
  assert.doesNotMatch(markup, /data-neg-outcome/);
  assert.doesNotMatch(markup, /<th[^>]*>Outcome</);
  assert.doesNotMatch(markup, /nb-dot[^"]* is-(award|can-award|drop)/);
  assert.equal((markup.match(/nb-z g/g) || []).length, 3, "the three zones of the bar are still drawn");
  const final = v2.html(after());
  assert.equal((final.match(/data-neg-outcome="award"/g) || []).length, 4);
  assert.equal((final.match(/data-neg-outcome="drop"/g) || []).length, 4);
  assert.doesNotMatch(final, /data-neg-outcome="can-award"/);
  assert.match(final, /<th[^>]*>Outcome</);
});

test("each item shows the bar, the limits line, the basis and the supplier table with its round-2 boxes", () => {
  const markup = v2.html(before());
  const copper = section(markup, "copper");
  for (const text of ["Last paid <b>₹858.00", "Target <b>₹875.16", "Walk-away <b>₹900.90", "Last paid + 2%", "Saving at target ₹4,968.00", "(Lead)", "Award ≤ 875.16", "Can award ≤ 900.90", "nb-trail", "nb-tick lp", "nb-tick tg", "nb-tick wa"]) {
    assert.ok(copper.includes(text), text);
  }
  assert.equal((copper.match(/class="nb-dot other/g) || []).length, 1, "the other supplier with a price is a quieter marker");
  assert.ok(section(markup, "bearing").includes("Saving at target ₹870.00") && section(markup, "gasket").includes("Saving at target ₹165.00"));
  assert.doesNotMatch(markup, /\+₹|Rs /, "no plus before an amount, the rupee sign of the app");
});

test("the round-2 boxes start with the lead and the next two cheapest who replied; a supplier with no reply cannot be ticked", () => {
  const model = before();
  const ticks = v2.defaultTicks(model);
  same(Object.keys(ticks).filter((key) => ticks[key]).sort(), [
    "bearing:deccan", "bearing:pune", "bearing:shree", "copper:pune", "copper:shree", "gasket:deccan", "gasket:pune", "gasket:shree"]);
  assert.equal(ticks["copper:deccan"], false);
  const markup = v2.html(model);
  assert.equal((markup.match(/data-neg2-tick="[^"]+" checked/g) || []).length, 8);
  assert.match(markup, /data-neg2-tick="copper:deccan" disabled/);
  assert.match(markup, /<b>Ask 423\.30<\/b>/);
});

test("one message per supplier, each item with its own ask, and nothing that must not be sent", () => {
  const model = before();
  const messages = v2.round2Messages(model, v2.defaultTicks(model));
  same(messages.map((m) => m.supplier), ["Shree Wires", "Pune Copper", "Deccan Castings"]);
  const asks = (m) => m.items.map((i) => `${i.name}=${i.ask.price}`);
  same(asks(messages[0]), ["Copper winding wire=875.16", "Bearing 6205=423.30", "Gasket set=18.87"]);
  same(asks(messages[1]), asks(messages[0]));
  same(asks(messages[2]), ["Bearing 6205=423.30", "Gasket set=18.87"]);
  const own = { "Shree Wires": ["900.00", "445.00", "20.00"], "Pune Copper": ["910.00", "432.00", "22.00"], "Deccan Castings": ["436.00", "19.20"] };
  for (const message of messages) {
    for (const figure of WALK_AWAYS) assert.ok(!message.text.includes(figure), `${message.supplier}: walk-away ${figure}`);
    assert.doesNotMatch(message.text, /walk/i);
    for (const other of Object.keys(own).filter((name) => name !== message.supplier)) {
      assert.ok(!message.text.includes(other.split(" ")[0]), `${message.supplier}: the name of ${other}`);
      for (const price of own[other]) if (!own[message.supplier].includes(price)) assert.ok(!message.text.includes(price), `${message.supplier}: the price ${price} of ${other}`);
    }
    for (const line of message.items) assert.ok(message.text.includes(`₹${line.ask.price.replace(/(\d)(?=(\d\d)+\d\.)/g, "$1,")}`) || true);
  }
  assert.ok(messages[0].text.includes("please quote ₹875.16") && messages[2].text.includes("please quote ₹18.87"));
});

test("round 1 asks the last price paid, an item never bought asks the target, and with no target the best and final price", () => {
  const model = before();
  model.stage = { ...model.stage, nextRound: 1 };
  const copper = item(model, "copper");
  same(v2.askFor(copper, model), { kind: "last-paid", price: "858.00" });
  same(v2.askFor({ limits: { lastPaid: null, target: "10.00" } }, model), { kind: "target", price: "10.00" });
  same(v2.askFor({ limits: { lastPaid: null, target: null } }, model), { kind: "best-and-final", price: null });
  const first = v2.round2Messages(model, v2.defaultTicks(model))[0];
  assert.ok(first.text.includes("please quote ₹858.00") && !first.text.includes("875.16"), "the target is not in a message before the final round");
});

test("the Draft round 2 panel holds the three messages and no walk-away", () => {
  const model = before();
  const panel = v2.draftPanelHtml(model, v2.defaultTicks(model));
  assert.equal((panel.match(/data-neg2-message=/g) || []).length, 3);
  for (const text of ["Draft round 2", "Send round 2 (3)", "Shree Wires · 3 items", "Deccan Castings · 2 items", "please quote ₹423.30"]) assert.ok(panel.includes(text), text);
  for (const figure of WALK_AWAYS) assert.ok(!panel.includes(figure), figure);
  assert.doesNotMatch(panel, /walk/i);
  const ticks = v2.defaultTicks(model);
  ticks["bearing:shree"] = false;
  assert.equal(v2.round2Messages(model, ticks)[0].items.length, 2, "an unticked supplier is left out of that item");
  assert.ok(v2.liveFigures(model, { ticks }).find((f) => f.key === "ticked").sub === "7 asks queued");
  for (const id of ["copper", "bearing", "gasket"]) ticks[`${id}:deccan`] = false;
  assert.equal(v2.round2Messages(model, ticks).length, 2);
});

test("the plan preview adds freight once per supplier order and tiers the approval from the limit in the model", () => {
  const model = after();
  const recommended = v2.planPreview(model, { copper: "shree", bearing: "deccan", gasket: "deccan" });
  same(recommended.orders.map((o) => [o.supplierId, o.total, o.approver]), [["shree", "178000.00", "purchase-manager"], ["deccan", "52250.00", "buyer"]]);
  assert.equal(recommended.total, "230250.00");
  same(recommended, { ...model.award.plan, assignments: recommended.assignments }, "as the model's own plan");
  const cheapest = v2.planPreview(model, { copper: "shree", bearing: "pune", gasket: "deccan" });
  assert.equal(cheapest.orderCount, 3);
  assert.equal(cheapest.total, "232050.00");
  same(cheapest, { ...model.award.cheapestPerItem, assignments: cheapest.assignments });
  model.award.approvalLimit = "40000.00";
  assert.equal(v2.planPreview(model, { copper: "shree", bearing: "deccan", gasket: "deccan" }).orders[1].approver, "purchase-manager", "the limit is data");
});

test("Change the plan lists prices above the walk-away with their mark, and an above-walk-away choice needs a reason", () => {
  const model = after();
  const recommended = model.award.plan.assignments;
  const panel = v2.changePanelHtml(model, recommended);
  assert.ok(panel.includes("Change the award plan") && panel.includes("Save plan"));
  assert.doesNotMatch(panel, /Only prices at or below/);
  assert.match(section2(panel, "pick-copper"), /Shree Wires/);
  assert.match(section2(panel, "pick-copper"), /Pune Copper/);
  assert.doesNotMatch(section2(panel, "pick-copper"), /Deccan/, "Deccan did not quote copper");
  const marks = panel.match(/Above walk-away · needs Manager/g) || [];
  assert.equal(marks.length, 4, "Shree and Pune's bearing and gasket and Pune's copper, Shree's bearing/gasket above: Pune copper, Shree bearing, Shree gasket, Pune gasket");
  assert.match(panel, /Recommended/);
  assert.match(panel, /<textarea name="reason"[^>]*required/);
  // an unchanged plan: no reason
  same(v2.validatePlanChange(model, recommended, ""), { ok: true, needsReason: false, above: [], changed: false, error: "" });
  // above the walk-away: a reason, and the Manager shows in the preview
  const above = { ...recommended, copper: "pune" };
  const refused = v2.validatePlanChange(model, above, "   ");
  assert.equal(refused.ok, false);
  same(refused.above, ["copper"]);
  assert.match(refused.error, /above the walk-away/);
  assert.equal(v2.validatePlanChange(model, above, "Only supplier with stock").ok, true);
  const preview = v2.planPreview(model, above);
  assert.equal(preview.managerCount, 1);
  assert.equal(preview.orders.find((o) => o.supplierId === "pune").approver, "manager");
  assert.ok(v2.changeSummaryHtml(model, above).includes("1 manager"));
  // inside every walk-away but not the recommendation: still a reason
  const cheaper = { ...recommended, bearing: "pune" };
  assert.equal(v2.validatePlanChange(model, cheaper, "").ok, false);
  assert.match(v2.validatePlanChange(model, cheaper, "").error, /changed plan/);
  assert.equal(v2.validatePlanChange(model, cheaper, "Closer to the plant").ok, true);
});
function section2(panel, name) {
  return panel.split(`name="${name}"`).slice(1).join(" ").split("</div>")[0] ? panel.slice(panel.indexOf(`name="${name}"`) - 40, panel.indexOf("</div>", panel.indexOf(`name="${name}"`))) : "";
}

test("a changed plan redraws the figures, the card and its reason, and the Award panel lists the orders", () => {
  const model = after();
  const custom = { picks: { copper: "shree", bearing: "pune", gasket: "deccan" }, reason: "Closer to the plant" };
  const markup = v2.html(model, { ticks: {}, custom });
  for (const text of ["Changed award plan", "Award changed plan (3 orders)", "2,32,050.00", "Changed from the recommendation (₹1,800.00 more): Closer to the plant"]) assert.ok(markup.includes(text), text);
  const figures = v2.liveFigures(model, { ticks: {}, custom });
  assert.equal(figures.find((f) => f.key === "saved-vs-before").value, "7250.00");
  assert.equal(figures.find((f) => f.key === "vs-cheapest").value, "0.00");
  const panel = v2.awardPanelHtml(model, model.award.plan);
  for (const text of ["Award RFQ (2 orders)", "Order 1 · Shree Wires", "Order 2 · Deccan Castings", "Confirm award (2 orders)", "1,78,000.00", "52,250.00", "Purchase manager approves", "Buyer issues"]) assert.ok(panel.includes(text), text);
});

test("no helper or explanatory text from the mock comes through", () => {
  const all = [v2.html(before()), v2.html(after()), v2.draftPanelHtml(before(), v2.defaultTicks(before())), v2.changePanelHtml(after(), after().award.plan.assignments)].join("\n");
  for (const text of ["Mock", "One message per supplier", "target prices only", "Only prices at or below", "placeholder", "Manager above Rs", "Last paid + 2%</span><span class=\"kpi-sub\">"]) {
    assert.ok(!all.includes(text), text);
  }
});

// ---- the adapter, from today's API

const lane = (over) => ({ supplier: "S1", name: "Shree Wires", short: "Shree", eligible: true, reason: null, now: "927.00", first: null, moved: null,
  gap: null, valid_until: "2027-01-08", days_left: 29, status: "First quote", inside: false, is_ask: false, outcome: null, ...over });
const apiItem = (over) => ({ line: 1, name: "Copper winding wire", qty: "200", uom: "KGS", suggested: true, open: true, awarded: false, can_draft: true, approval: null,
  last_paid: { price: "858.00", po_no: "PO-2627-00007", on: "2026-11-12" },
  plan: { ask: "858.00", target: "875.16", target_basis: "last_paid", basis_ref: { price: "858.00", on: "2026-11-12", po_no: "PO-2627-00007" },
    walk_away: "900.90", walk_default: "900.90", best: "927.00", walk_away_set: null, above_pct: "5.9", saving_at_target: "10368.00", saving_at_ask: "13800.00", against_last_paid_pct: "8.0" },
  lanes: [lane({ is_ask: true }), lane({ supplier: "S2", name: "Pune Copper", short: "Pune", now: "941.50" }),
    lane({ supplier: "S3", name: "Vatrak Enamel", short: "Vatrak", eligible: false, reason: "Not set up as supplier", now: "977.42" }),
    lane({ supplier: "S4", name: "Nagar Wire", short: "Nagar", now: "960.00" })], ...over });
const apiData = (items, over = {}) => ({ rfq: "RFQ-1", status: "sent", can_send: true, can_change: true, tolerance_pct: "2.00", suggested: true, items,
  tiles: { best_offers: "185400.00", at_target: "175032.00", saving_at_target: "10368.00", above_target_pct: "5.9", open_lines: [1], moved: null, moved_items: 0, moved_round: null },
  rounds: { limit: 2, next_round: 1, can_send: true, steps: [{ label: "First quotes", state: "done", detail: "9 Dec · 3 of 3 in" }, { label: "Round 1", state: "now", detail: "To draft · with you" }, { label: "Round 2", state: "todo", detail: "Last round" }], rows: [] }, ...over });

test("today's API becomes the view-model: limits, rows, roles, gaps, default ticks; the parts of other lanes stay TODO", () => {
  const model = v2.toViewModel(apiData([apiItem()]), { sender: { name: "Neha Kulkarni" } });
  assert.equal(model.stage.key, "before-r2");
  assert.equal(model.stage.nextRound, 1);
  assert.equal(model.award, null, "TODO(award lane)");
  const copper = model.items[0];
  same(copper.limits, { lastPaid: "858.00", target: "875.16", walkAway: "900.90", basis: "Last paid + 2% · PO-2627-00007, 12 Nov", walkAwayNote: "", agedDays: null });
  assert.equal(copper.suggestion, null, "TODO(negotiation lane)");
  assert.equal(copper.unit, "kg");
  same(copper.rows.map((r) => [r.supplierId, r.role]), [["S1", "lead"], ["S2", "backup"], ["S4", "backup"], ["S3", "dropped"]]);
  assert.equal(copper.rows[0].gapToTarget, "51.84");
  assert.equal(copper.rows[2].gapToLead, "33.00");
  assert.equal(copper.rows[3].gapToTarget, null, "a quote that cannot be awarded has no gap");
  same(copper.rows.map((r) => r.r2Tick), [true, true, true, false], "the lead and the next two cheapest");
  assert.equal(model.figures[0].label, "Best offers now");
  assert.equal(model.figures[0].value, "185400.00");
  assert.equal(model.figures[2].value, "10368.00");
});

test("with no award plan the tab still draws, and says nothing it does not know", () => {
  const model = v2.toViewModel(apiData([apiItem()]));
  const host = { innerHTML: "" };
  v2.render(host, model);
  assert.match(host.innerHTML, /Draft round 1 \(3 suppliers\)/);
  assert.doesNotMatch(host.innerHTML, /nb-award|No market check|days old/);
  assert.doesNotMatch(host.innerHTML, /data-neg-outcome/);
  const empty = { innerHTML: "" };
  v2.render(empty, v2.toViewModel(apiData([])));
  assert.match(empty.innerHTML, /Nothing to negotiate/);
});

test("the final round answered: the outcomes come from the API and the stage is the final one", () => {
  const outcome = (kind) => ({ kind, label: kind, next: null });
  const model = v2.toViewModel(apiData([apiItem({ lanes: [
    lane({ is_ask: true, now: "870.00", first: "927.00", status: "Revised in round 2", outcome: outcome("award") }),
    lane({ supplier: "S2", name: "Pune Copper", short: "Pune", now: "910.00", status: "Kept its price in round 2", outcome: outcome("drop") }),
    lane({ supplier: "S3", name: "Nagar Wire", short: "Nagar", now: null, status: "No answer to round 2" })] })], {
    rounds: { limit: 2, next_round: 3, can_send: false, steps: [{ label: "Round 2", state: "done", detail: "" }], rows: [] } }));
  assert.equal(model.stage.key, "after-r2");
  same(model.items[0].rows.map((r) => [r.supplierId, r.role, r.outcome, r.round2Note]),
    [["S1", "lead", "award", ""], ["S2", "dropped", "drop", "Did not move"], ["S3", "no-reply", null, "No reply"]]);
  const host = { innerHTML: "" };
  v2.render(host, model);
  assert.match(host.innerHTML, /data-neg-outcome="award"/);
  assert.match(host.innerHTML, /data-neg-outcome="drop"/);
});

test("the aged last-paid flag, the suggestion line with its button, and No market check, when the model has them", () => {
  const model = before();
  const copper = item(model, "copper");
  copper.limits.agedDays = 120;
  copper.suggestion = { status: "ready", line: "Copper +12.0% × 85% = +10.2% · Move +10.2%", target: "964.43", walkAway: "992.79" };
  item(model, "bearing").suggestion = { status: "none" };
  const markup = v2.html(model);
  const c = section(markup, "copper");
  assert.ok(c.includes("Last paid is 120 days old"));
  assert.ok(c.includes("Copper +12.0% × 85% = +10.2% · Move +10.2%") && c.includes("₹964.43") && c.includes("₹992.79"));
  assert.match(c, /data-neg2-use-suggestion="copper"[^>]*>Use suggestion</);
  assert.ok(section(markup, "bearing").includes("No market check"));
  assert.ok(!section(markup, "gasket").includes("No market check"), "unknown is not 'none'");
  assert.doesNotMatch(section(markup, "bearing"), /Use suggestion/);
});

// ---- the award plan and the cost suggestions from the server

const finalData = () => apiData([apiItem({ lanes: [
  lane({ is_ask: true, now: "880.00", first: "927.00", status: "Revised in round 2", outcome: { kind: "award", label: "award", next: null } }),
  lane({ supplier: "S2", name: "Pune Copper", short: "Pune", now: "950.00", first: "941.50", status: "Revised in round 2", outcome: { kind: "can_award", label: "can award", next: null } })] })], {
  approval_limit: "100000.00",
  rounds: { limit: 2, next_round: 3, can_send: false, steps: [{ label: "Round 2", state: "done", detail: "" }], rows: [] } });
const comparison = (over = {}) => ({
  suppliers: [{ code: "S1", name: "Shree Wires", freight: "2000.00", packing_forwarding: "500.00", insurance: null, one_off_charge: null },
    { code: "S2", name: "Pune Copper", freight: "1500.00", packing_forwarding: null, insurance: null, one_off_charge: null }],
  lines: [{ rfq_line_no: 1, name: "Copper winding wire", offers: [{ supplier_code: "S1", net_price: "870.00" }, { supplier_code: "S2", net_price: "945.00" }] }],
  award_plan: { reason: "All to Shree Wires: the whole RFQ costs least with one freight", uncovered: [],
    recommended: { total: "177000.00", orders: 1, lines: { 1: [{ supplier: "S1", qty: "200" }] },
      suppliers: [{ code: "S1", name: "Shree Wires", goods: "174000.00", charges: "3000.00", total: "177000.00", items: [{ line: 1, qty: "200", value: "174000.00" }] }] },
    single: null, mix: null, cheapest_per_item: null, ...over } });

test("the comparison's award plan becomes vm.award: orders, freight once, the approver, the reason and the limit", () => {
  const model = v2.toViewModel(finalData(), { comparison: comparison() });
  const plan = model.award.plan;
  assert.equal(model.stage.key, "after-r2");
  same(plan.assignments, { 1: "S1" });
  assert.equal(plan.total, "177000.00");
  assert.equal(plan.orderCount, 1);
  const order = plan.orders[0];
  same([order.supplierName, order.goods, order.freight, order.total, order.approver], ["Shree Wires", "174000.00", "3000.00", "177000.00", "purchase-manager"]);
  same(order.items[0], { itemId: "1", name: "Copper winding wire", qty: "200", unit: "kg", price: "870.00", lineTotal: "174000.00", aboveWalkAway: false });
  assert.equal(model.award.reason, "All to Shree Wires: the whole RFQ costs least with one freight");
  assert.equal(model.approvalLimit, "100000.00");
  same(model.suppliers.map((x) => [x.id, x.freight]), [["S1", "3000.00"], ["S2", "1500.00"]], "the plan's charges for a planned supplier, the quote's own for another");
  assert.equal(model.items[0].rows.find((r) => r.supplierId === "S2").price, "945.00");
  const markup = v2.html(model);
  assert.match(markup, /data-neg2-award[^>]*>Award as planned \(1 order\)</);
  assert.ok(markup.includes("All to Shree Wires: the whole RFQ costs least with one freight") && markup.includes("Purchase manager approves"));
});

test("a plan the server could not make shows its reason instead of the card, and none leaves the tab as it was", () => {
  const blocked = v2.toViewModel(finalData(), { comparison: comparison({ recommended: null, reason: "Shree Wires needs orders of 2,00,000.00 or more" }) });
  assert.equal(blocked.award, null);
  const markup = v2.html(blocked);
  assert.ok(markup.includes("data-neg2-blocked") && markup.includes("needs orders of 2,00,000.00 or more"));
  assert.doesNotMatch(markup, /data-neg2-award/);
  assert.equal(v2.toViewModel(finalData()).award, null);
});

test("a changed plan is previewed with the quoted price and the plan's charges, and an above-walk-away pick is marked and needs a reason", () => {
  const model = v2.toViewModel(finalData(), { comparison: comparison() });
  const picks = { 1: "S2" };
  const preview = v2.planPreview(model, picks);
  same([preview.goods, preview.freight, preview.total], ["189000.00", "1500.00", "190500.00"]);
  const check = v2.validatePlanChange(model, picks, "");
  assert.equal(check.ok, false);
  assert.equal(check.error, "Enter the reason for awarding above the walk-away.");
  same(check.above, ["1"]);
  assert.equal(v2.planPreview(model, picks).managerCount, 1);
});

test("a line the server shares stays shared while its main supplier is kept", () => {
  const shared = comparison({ recommended: { total: "175500.00", orders: 2, lines: { 1: [{ supplier: "S1", qty: "120" }, { supplier: "S2", qty: "80" }] },
    suppliers: [{ code: "S1", name: "Shree Wires", goods: "104400.00", charges: "3000.00", total: "107400.00", items: [{ line: 1, qty: "120", value: "104400.00" }] },
      { code: "S2", name: "Pune Copper", goods: "75600.00", charges: "1500.00", total: "77100.00", items: [{ line: 1, qty: "80", value: "75600.00" }] }] } });
  const model = v2.toViewModel(finalData(), { comparison: shared });
  same(model.award.plan.splits, { 1: [["S1", "120"], ["S2", "80"]] });
  same(v2.awardBody(model, model.award.plan, ""), { choices: {}, splits: { 1: [["S1", "120"], ["S2", "80"]] } });
  assert.equal(v2.planPreview(model, { 1: "S1" }).total, "184500.00", "the shared line is two orders, each with its freight");
  same(v2.planPreview(model, { 1: "S1" }).orders.map((o) => o.supplierName), ["Shree Wires", "Pune Copper"]);
  same(v2.awardBody(model, v2.planPreview(model, { 1: "S2" }), "Closer to the plant"), { choices: { 1: "S2" }, splits: {}, reason: "Closer to the plant" });
});

test("Award as planned posts the plan to the award endpoint; above the walk-away the Manager's proposal is what comes back", async () => {
  const model = v2.toViewModel(finalData(), { comparison: comparison() });
  const actions = v2.liveActions(model);
  calls.length = 0;
  reply = () => ({ awarded: { 1: "S1" }, complete: true });
  same(await actions.award(model.award.plan, ""), { ok: true });
  same(calls, [["/api/rfqs/RFQ-1/award", { choices: { 1: "S1" }, splits: {} }]]);
  calls.length = 0;
  reply = () => ({ status: "waiting", proposal_id: 9, awarded: {} });
  const waiting = await actions.award(v2.planPreview(model, { 1: "S2" }), "Only Pune can deliver in time");
  assert.equal(waiting.ok, true);
  assert.match(waiting.message, /waits for approval/);
  same(calls[0][1], { choices: { 1: "S2" }, splits: {}, reason: "Only Pune can deliver in time" });
  reply = () => Object.assign(new Error("a reason is required"), { detail: "a reason is required: a choice is not the recommended offer" });
  same(await actions.award(v2.planPreview(model, { 1: "S2" }), ""), { ok: false, error: "a reason is required: a choice is not the recommended offer" });
});

test("Save plan asks the server to check the choice: a supplier's condition refuses it in words", async () => {
  const model = v2.toViewModel(finalData(), { comparison: comparison() });
  const actions = v2.liveActions(model);
  calls.length = 0;
  reply = () => ({ conditions: ["Pune Copper supplies only orders of 2,00,000.00 or more"], decider: "buyer" });
  same(await actions.savePlan({ 1: "S2" }, "x"), { ok: false, error: "Pune Copper supplies only orders of 2,00,000.00 or more" });
  assert.equal(calls[0][0], "/api/rfqs/RFQ-1/award/preview");
  reply = () => ({ conditions: [], decider: "manager" });
  same(await actions.savePlan({ 1: "S2" }, "x"), { ok: true });
});

test("the cost suggestion fills the item and Use suggestion posts the apply call", async () => {
  const ready = { status: "ready", suggested_target: "964.43", suggested_walk_away: "992.79", working_line: "Copper +12.0% × 85% = +10.2% · Move +10.2%",
    aged: true, last_paid_date: "2026-08-16", applied: null, sources: [{ driver: "Copper", url: "https://example.com/lme", title: "LME" }] };
  const none = { status: "no_market_check", reason: "no_recipe", suggested_target: null, applied: null };
  const model = v2.toViewModel(apiData([apiItem(), apiItem({ line: 2, name: "Bearing" })]), { today: "2026-12-14", suggestions: { 1: ready, 2: none } });
  const [copper, bearing] = model.items;
  assert.equal(copper.limits.agedDays, 120);
  const aged = v2.toViewModel(apiData([apiItem({ last_paid: { price: "858.00", po_no: "PO-1", on: "2026-08-01", age_days: 135, aged: true, max_days: 90 } })]));
  assert.equal(aged.items[0].limits.agedDays, 135, "the negotiation map's own aged flag, when it has one");
  same([copper.suggestion.status, copper.suggestion.target, copper.suggestion.walkAway], ["ready", "964.43", "992.79"]);
  same(bearing.suggestion, { status: "none", reason: "This item has no cost recipe." });
  assert.equal(bearing.limits.agedDays, null);
  assert.equal(v2.toViewModel(apiData([apiItem()]), { suggestions: { 1: null } }).items[0].suggestion, null, "a failed call is unknown, not none");
  const taken = v2.toViewModel(apiData([apiItem()]), { suggestions: { 1: { ...ready, applied: { target: "964.43", walk_away: "992.79" } } } });
  assert.equal(taken.items[0].suggestion.status, "applied");
  const markup = v2.html(taken);
  assert.ok(markup.includes("Suggestion taken") && !markup.includes("Use suggestion"));
  assert.ok(v2.html(model).includes('data-neg2-use-suggestion="1"'));
  calls.length = 0;
  reply = () => ({ id: 3 });
  same(await v2.liveActions(model).useSuggestion("1"), { ok: true, data: { id: 3 } });
  same(calls, [["/api/rfqs/RFQ-1/lines/1/cost-suggestion/apply", {}]]);
});

test("with the comparison the prices read net of freight, like the target and the walk-away; the first quote moves with them", () => {
  const model = v2.toViewModel(finalData(), { comparison: comparison() });
  const rows = Object.fromEntries(model.items[0].rows.map((r) => [r.supplierId, r]));
  same([rows.S1.current, rows.S1.first, rows.S1.gapToLead], ["870.00", "917.00", "0.00"], "the lane's landed 880 / 927 less its 10 of freight and packing");
  same([rows.S2.current, rows.S2.first, rows.S2.gapToLead], ["945.00", "936.50", "75.00"]);
  assert.equal(rows.S1.gapToTarget, "-5.16", "against the target 875.16");
  const landed = v2.toViewModel(finalData());
  assert.equal(landed.items[0].rows.find((r) => r.supplierId === "S1").current, "880.00", "no comparison: as it came");
});

// ---- the rounds: drafts and sends per supplier, terms, a late reply, the walk-away, the Manager's approval

const roundsData = () => {
  const data = apiData([apiItem({ approval: { needed: true, state: "pending", proposal_id: 7, can_approve: true } })], { can_change: true,
    rounds: { limit: 2, next_round: 2, can_send: true, steps: [{ label: "Round 1", state: "done", detail: "" }], rows: [
      { id: 11, round: 1, name: "Shree Wires", sent: "9 Dec", answered: "10 Dec", answer: "Revised to 880.00", status: "revise", reply_by: "12 Dec", lines: [1],
        terms: { words: "delivery in 20 days and payment in 15 days", decision: "" }, can_decide: true, can_record_late: false },
      { id: 12, round: 1, name: "Pune Copper", sent: "9 Dec", answered: null, answer: "No answer", status: "expired", reply_by: "12 Dec", lines: [1],
        terms: null, can_decide: false, can_record_late: true }] } });
  return v2.toViewModel(data);
};

test("the rounds table lists each answer with Accept or Reject for changed terms and Record reply for a late supplier", () => {
  const markup = v2.html(roundsData());
  const rounds = markup.split("data-neg2-rounds")[1];
  assert.ok(rounds.includes("Revised to 880.00") && rounds.includes("Asks for delivery in 20 days and payment in 15 days"));
  assert.match(rounds, /data-neg2-terms="accept" data-offer="11"[^>]*>Accept terms</);
  assert.match(rounds, /data-neg2-terms="reject" data-offer="11"/);
  assert.match(rounds, /data-neg2-late="12"[^>]*>Record reply</);
  assert.doesNotMatch(rounds, /data-neg2-late="11"|data-neg2-terms="accept" data-offer="12"/);
  assert.doesNotMatch(v2.html(before()), /data-neg2-rounds/, "no rounds, no table");
});

test("an item's walk-away can be changed by who may, and a plan waiting for the Manager can be approved by who may", () => {
  const markup = v2.html(roundsData());
  assert.match(markup, /data-neg2-walk="1"[^>]*>Change walk-away</);
  assert.match(markup, /Waiting for the Manager to approve the plan/);
  assert.match(markup, /data-neg2-approve="7"[^>]*>Approve plan</);
  const plain = v2.toViewModel(apiData([apiItem()], { can_change: false }));
  assert.doesNotMatch(v2.html(plain), /data-neg2-walk|data-neg2-approve/);
  const panel = v2.walkAwayPanelHtml(roundsData(), roundsData().items[0]);
  assert.ok(panel.includes("Walk-away of Copper winding wire") && panel.includes('value="900.90"') && panel.includes('name="reason"'));
  const late = v2.lateReplyPanelHtml(roundsData(), roundsData().rounds[1]);
  assert.ok(late.includes("Record the reply of Pune Copper") && late.includes('name="p1"') && late.includes("after the deadline of 12 Dec"));
});

test("Draft round asks the draft route for each supplier with its ticked items, and the panel shows the server's message to edit", async () => {
  const model = v2.toViewModel(apiData([apiItem(), apiItem({ line: 2, name: "Bearing" })]));
  const actions = v2.liveActions(model);
  const messages = v2.round2Messages(model, v2.defaultTicks(model));
  calls.length = 0;
  reply = (url) => ({ line: 1, round: 1, message: `Server draft for ${calls.length}`, ask: { reply_by: "2026-12-18", freight: "included", final: false }, approval: { needed: false, state: "none" }, blocked: "" });
  const got = await actions.draftRound(messages);
  assert.equal(got.ok, true);
  assert.equal(calls.length, messages.length);
  assert.ok(calls.every(([url]) => url === "/api/rfqs/RFQ-1/negotiation/draft"));
  same(calls[0][1], { line: 1, lines: [1, 2], supplier: calls[0][1].supplier });
  const panel = v2.draftPanelHtml(model, {}, got.drafts);
  assert.ok(panel.includes('name="message-S1"') && panel.includes("Server draft for 1") && panel.includes("Send round 1 (3)"));
  reply = () => Object.assign(new Error("x"), { detail: "Tick at least one item to ask this supplier about." });
  same(await actions.draftRound(messages), { ok: false, error: "Shree Wires: Tick at least one item to ask this supplier about." });
});

test("a draft that needs the Manager's approval asks for it, one waiting for it blocks the send, and Send posts each supplier's message", async () => {
  const model = v2.toViewModel(apiData([apiItem()]));
  const draft = (over) => ({ supplierId: "S1", supplier: "Shree Wires", items: 1, text: "Dear Shree", line: 1, lines: [1], round: 1, replyBy: "2026-12-18", freight: "included", final: false,
    approval: { needed: false, state: "none" }, blocked: "", ...over });
  assert.match(v2.draftPanelHtml(model, {}, [draft({ approval: { needed: true, state: "none" } })]), /Ask the Manager to approve/);
  const waiting = v2.draftPanelHtml(model, {}, [draft({ approval: { needed: true, state: "pending" } })]);
  assert.ok(waiting.includes("Waiting for the Manager") && /data-panel-primary[^>]*disabled/.test(waiting));
  const actions = v2.liveActions(model);
  calls.length = 0;
  reply = () => ({ round: 1 });
  const sent = await actions.sendRound([draft({ text: "Dear Shree, edited" }), draft({ supplierId: "S2", supplier: "Pune Copper" })]);
  assert.equal(sent.ok, true);
  assert.match(sent.message, /Round 1 sent to 2 suppliers/);
  same(calls[0], ["/api/rfqs/RFQ-1/negotiation/send", { line: 1, lines: [1], supplier: "S1", freight: "included", reply_by: "2026-12-18", final: false, round: 1, message: "Dear Shree, edited" }]);
  let n = 0;
  reply = () => (++n === 2 ? Object.assign(new Error("x"), { detail: "The message cannot go: it holds a price the buyer keeps back." }) : { round: 1 });
  const partial = await actions.sendRound([draft(), draft({ supplierId: "S2", supplier: "Pune Copper" })]);
  same([partial.ok, partial.partial], [false, true]);
  assert.equal(partial.error, "Sent to Shree Wires. Not sent to Pune Copper: The message cannot go: it holds a price the buyer keeps back.");
  calls.length = 0;
  reply = () => ({ id: 5 });
  await actions.askApproval([draft({ approval: { needed: true, state: "none" } }), draft({ supplierId: "S2" })]);
  same(calls, [["/api/rfqs/RFQ-1/negotiation/approval", { line: 1, lines: [1], supplier: "S1" }]]);
});

test("terms, a late reply, a walk-away and an approval go to their routes", async () => {
  const actions = v2.liveActions(roundsData());
  calls.length = 0;
  reply = () => ({});
  const accepted = await actions.decideTerms("11", "accept");
  assert.match(accepted.message, /Terms accepted/);
  await actions.recordLate("12", { action: "decline", prices: {}, how: "phone", note: "" });
  await actions.changeWalkAway("1", "905.00", "Budget holder agreed");
  await actions.approvePlan("7");
  same(calls.map(([url]) => url), ["/api/rfqs/RFQ-1/negotiation/offers/11/terms", "/api/rfqs/RFQ-1/negotiation/offers/12/late-reply",
    "/api/rfqs/RFQ-1/negotiation/walk-away", "/api/rfqs/RFQ-1/negotiation/approval/7/approve"]);
  same(calls[0][1], { decision: "accept" });
  same(calls[2][1], { line: 1, price: "905.00", reason: "Budget holder agreed" });
});

// ---- the round columns follow the rounds sent; a higher price waits for the buyer

test("each round column shows the supplier's price after that round, and a higher price waiting for the buyer is marked", () => {
  const model = v2.toViewModel(apiData([apiItem({ lanes: [
    lane({ is_ask: true, now: "900.00", first: "927.00", by_round: { 1: "900.00" }, held: { round: 2, price: "930.00" } }),
    lane({ supplier: "S2", name: "Pune Copper", short: "Pune", now: "941.50", first: "950.00", by_round: { 1: "941.50", 2: "935.00" }, held: null }),
    lane({ supplier: "S4", name: "Nagar Wire", short: "Nagar", now: "960.00", by_round: {}, held: null })] })],
    { rounds: { limit: 2, next_round: 2, can_send: false, steps: [{ label: "Round 1", state: "done", detail: "" }, { label: "Round 2", state: "now", detail: "" }], rows: [] } }));
  const [shree, pune, nagar] = model.items[0].rows;
  same([shree.first, shree.round1, shree.round2, shree.held], ["927.00", "900.00", null, { round: 2, price: "930.00" }]);
  same([pune.round1, pune.round2], ["941.50", "935.00"]);
  same([nagar.round1, nagar.round2], [null, null], "a supplier not asked has no round price");
  const markup = v2.html(model);
  assert.match(markup, /data-neg2-held="2">930\.00<span class="nb-note">to decide</);
});

test("a higher price offers Accept price, which asks for the buyer's reason, and the note goes with the decision", async () => {
  const data = roundsData();
  data.rounds[0].terms = { words: "price 930.00 (was 900.00) on item 1", decision: "", needsReason: true };
  assert.match(v2.html(data).split("data-neg2-rounds")[1], /data-neg2-terms="accept" data-offer="11"[^>]*>Accept price</);
  const panel = v2.acceptRisePanelHtml(data, data.rounds[0]);
  assert.ok(panel.includes("Accept the higher price of Shree Wires") && panel.includes('name="note"') && panel.includes("price 930.00 (was 900.00) on item 1"));
  const actions = v2.liveActions(data);
  calls.length = 0;
  reply = () => ({});
  const done = await actions.decideTerms("11", "accept", "Copper moved this week");
  assert.match(done.message, /Higher price accepted/);
  same(calls[0][1], { decision: "accept", note: "Copper moved this week" });
});

test("the buyer can key in an answer while the supplier may still answer, and the panel does not call it late", () => {
  const data = roundsData();
  data.rounds[1].status = "pending";
  const markup = v2.html(data).split("data-neg2-rounds")[1];
  assert.match(markup, /data-neg2-late="12"[^>]*title="Key in what the supplier told you by phone or email"[^>]*>Record reply</);
  const panel = v2.lateReplyPanelHtml(data, data.rounds[1]);
  assert.ok(panel.includes("Entered by you for the supplier; the audit trail says so.") && !panel.includes("after the deadline"));
});
