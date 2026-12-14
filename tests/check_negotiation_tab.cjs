// The Negotiation tab of an RFQ (ui/js/views/rfq-negotiation.js) against the owner's mock: four boxes, the price map with
// its "All quotes" strip and reference lines, one Draft negotiation button per open item, no "+" before amounts, the panel.
// Run: node --test tests/check_negotiation_tab.cjs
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
const UI = load("ui-kit.js", "UI", {
  escapeHtml, rupeeDigits, formatRupees, tidyMoney: load("badges.js", "tidyMoney", { rupeeDigits }),
  Router: { mayReadAutopilotLog: () => true }, businessToday: () => "2026-12-11", document: { readyState: "loading", addEventListener() {}, createElement: () => ({ content: {} }) },
});
UI.panelHasActions = () => true;
const source = ui("js/views/rfq-negotiation.js").replace("export function install", "function install");
const view = vm.runInNewContext(`${source}\n({ render, panelHtml, negotiationHost, lowerForm, lateForm })`, { escapeHtml, UI, document: { createElement: () => ({ content: {} }) } });

const lane = (over) => ({ supplier: "S1", name: "Shree Wires", short: "Shree", eligible: true, reason: null, now: "927.00", first: null, moved: null,
  gap: { gap: "51.84", pct: "5.9", value: "10368.00" }, valid_until: "2027-01-08", days_left: 29, status: "First quote", inside: false, is_ask: false, outcome: null, ...over });
const item = (over) => ({ line: 1, name: "Copper winding wire", qty: "200", uom: "kg", suggested: true, open: true, can_draft: true, approval: null,
  plan: { ask: "858.00", target: "875.16", target_basis: "last_paid", basis_ref: { price: "858.00", on: "2026-11-12", po_no: "PO-2627-00007" },
    walk_away: "900.90", walk_default: "900.90", best: "927.00", walk_away_set: null, above_pct: "5.9", saving_at_target: "10368.00", saving_at_ask: "13800.00", against_last_paid_pct: "8.0" },
  lanes: [lane({ is_ask: true }), lane({ supplier: "S2", name: "Pune Copper", short: "Pune", now: "941.50", gap: { gap: "66.34", pct: "7.6", value: "13268.00" } }),
    lane({ supplier: "S3", name: "Vatrak Enamel", short: "Vatrak", eligible: false, reason: "Not set up as supplier", gap: null, now: "977.42" })], ...over });
const data = (items) => ({ items, suggested: true, tolerance_pct: "2.00",
  tiles: { best_offers: "185400.00", at_target: "175032.00", saving_at_target: "10368.00", above_target_pct: "5.9", open_lines: [1], moved: null, moved_items: 0, moved_round: null },
  rounds: { steps: [{ label: "First quotes", state: "part", detail: "9 Dec · 2 of 3 in" }, { label: "Round 1", state: "now", detail: "To draft · with you" }, { label: "Round 2", state: "todo", detail: "Last round" }], rows: [] } });
const host = () => ({ innerHTML: "" });

test("four boxes, then the price map with its reference lines, the All quotes strip and one lane per supplier", () => {
  const h = host();
  view.render(h, data([item()]));
  for (const label of ["Best offers now", "At target", "Saving at target", "Moved so far"]) assert.match(h.innerHTML, new RegExp(label));
  assert.match(h.innerHTML, /no round sent yet/);
  for (const word of ["Last paid", "Target", "Walk-away"]) assert.match(h.innerHTML, new RegExp(`${word}<b>`));
  assert.equal((h.innerHTML.match(/All quotes/g) || []).length, 1, "one All quotes row for the item");
  assert.equal((h.innerHTML.match(/class="cell c1(?! all)/g) || []).length, 3, "one lane per supplier");
  assert.match(h.innerHTML, /dot grey/, "a quote that cannot be awarded is a grey dot");
  assert.match(h.innerHTML, /Not set up as supplier/);
  assert.match(h.innerHTML, />Ask</, "the lowest landed quote carries Ask");
});

test("one Draft negotiation button per open item; an item a round moved inside its target has none and says Within target", () => {
  const h = host();
  const met = { ask: "650.00", target: "663.00", walk_away: "682.50", best: "651.74", above_pct: null, saving_at_target: "0.00", saving_at_ask: "1044.00", against_last_paid_pct: "0.3" };
  view.render(h, data([item(), item({ line: 2, name: "Motor body casting", open: false, can_draft: false, plan: met,
    lanes: [lane({ now: "651.74", first: "667.73", moved: { delta: "-15.99", pct: "-2.4", value: "-9594.00" }, status: "Revised in round 1", inside: true })] }),
  item({ line: 3, name: "Gasket never above target", open: false, can_draft: false, plan: met })]));
  assert.equal((h.innerHTML.match(/data-neg-draft=/g) || []).length, 1);
  assert.match(h.innerHTML, /Within target/);
  assert.match(h.innerHTML, /Against last paid/);
  assert.doesNotMatch(h.innerHTML, /Gasket never above target/, "as the mock: an item no round touched and inside its target is left out");
});

test("units read as the mock: 200 kg, a kg; pcs is a piece", () => {
  const h = host();
  view.render(h, data([item({ uom: "KGS" })]));
  assert.match(h.innerHTML, /200 kg</);
  const panel = (uom) => view.panelHtml({ line: 1, round: 1, supplier: { code: "S1", name: "Shree", email: "", others: [] }, item: { name: "Seal", qty: "600", uom },
    plan: { last_paid: "1.00", target: "1.02", walk_away: "2.00", their_quote: "2.00" }, ask: { price: "1.00", freight: "included", reply_by: "2026-12-14", final: false, saves: "1.00", sends: "Round 1 asks for the last price paid, ₹1.00." },
    subject: "s", message: "m", drafted_by: "template", approval: { needed: false, state: "none" } });
  assert.match(panel("KGS"), /Price a kg/);
  assert.match(panel("NOS"), /Price a piece/);
  assert.doesNotMatch(panel("KGS"), /a kgs|KGS/);
});

test("no plus sign before an amount, and the gap is shown in rupees with paise", () => {
  const h = host();
  view.render(h, data([item()]));
  assert.doesNotMatch(h.innerHTML, /\+\s*₹/);
  assert.match(h.innerHTML, /₹51\.84/);
});

test("a request with nothing worth negotiating says so", () => {
  const h = host();
  view.render(h, { ...data([item({ suggested: false })]), suggested: false });
  assert.match(h.innerHTML, /Nothing to negotiate/);
});

test("the tab is left out of a draft request and of one with no quote", () => {
  assert.equal(view.negotiationHost({ status: "draft", comparison: { quotes_received: 1 } }), "");
  assert.equal(view.negotiationHost({ status: "sent", comparison: { quotes_received: 0 } }), "");
  assert.match(view.negotiationHost({ status: "sent", comparison: { quotes_received: 2 } }), /data-negotiation/);
});

test("the panel: who and the ask, the plan marked not sent, the ask fields, the message, Draft again, Cancel, Send", () => {
  const html = view.panelHtml({ line: 1, round: 1, last_round: false, blocked: null, supplier: { code: "S1", name: "Shree Wires and Electricals Pvt Ltd", email: "sales@shreewires.example", others: [] },
    item: { name: "Copper winding wire", qty: "200", uom: "kg" }, plan: { last_paid: "858.00", target: "875.16", walk_away: "927.00", their_quote: "927.00" },
    ask: { price: "858.00", freight: "included", reply_by: "2026-12-14", final: false, saves: "13800.00", sends: "Round 1 asks for the last price paid, ₹858.00." }, subject: "[Counter-offer round 1] RFQ-1",
    message: "Dear Shree Wires team,", drafted_by: "template", approval: { needed: false, state: "none" } });
  for (const text of ["Your plan · not sent", "The ask", "Message", "Draft again", "Cancel", ">Send<", "Round 1", "Draft</span>"]) assert.ok(html.includes(text), text);
  for (const name of ["price", "freight", "reply_by", "final", "message"]) assert.ok(html.includes(`name="${name}"`), name);
});

test("above the buyer's band the primary button asks the Manager first, and waits while it is pending", () => {
  const base = { line: 1, round: 1, supplier: { code: "S1", name: "Shree", email: "", others: [] }, item: { name: "Wire", qty: "1", uom: "kg" },
    plan: { last_paid: "1.00", target: "1.02", walk_away: "2.00", their_quote: "2.00" }, ask: { price: "1.00", freight: "included", reply_by: "2026-12-14", final: false, saves: "1.00", sends: "Round 1 asks for the last price paid, ₹1.00." },
    subject: "s", message: "m", drafted_by: "template" };
  assert.match(view.panelHtml({ ...base, approval: { needed: true, state: "none" } }), /Ask the Manager to approve/);
  const waiting = view.panelHtml({ ...base, approval: { needed: true, state: "pending" } });
  assert.match(waiting, /Waiting for the Manager/);
  assert.match(waiting, /data-panel-primary[^>]*disabled/);
});

test("under the item: the target with its basis in words, the walk-away, and Lower for a buyer who may change it", () => {
  const h = host();
  view.render(h, { ...data([item()]), can_change: true });
  assert.match(h.innerHTML, /Basis: last paid, PO-2627-00007 12 Nov/);
  assert.match(h.innerHTML, /Walk-away <b>₹900\.90<\/b> · <span[^>]*>the most we will pay/);
  assert.match(h.innerHTML, /data-neg-lower="1"/);
  const plain = host();
  view.render(plain, data([item()]));
  assert.doesNotMatch(plain.innerHTML, /data-neg-lower=/, "no Lower without the right to change it");
  for (const code of ["last_paid", "target_basis"]) assert.doesNotMatch(h.innerHTML, new RegExp(`>[^<]*${code}`), "no codes on the screen");
});

test("a market or quote basis reads in words; a walk-away the buyer changed says from what, who, when and why", () => {
  const market = { ...item().plan, target: "844.56", target_basis: "market", basis_ref: { price: "828.00", on: "2026-11-16", source: "Copper wire rate, Pune bulletin", benchmark_id: 4 } };
  const h = host();
  view.render(h, data([item({ plan: market })]));
  assert.match(h.innerHTML, /Basis: market index \(Copper wire rate, Pune bulletin, Nov\)/);
  const quoted = { ...item().plan, target: "915.00", target_basis: "quote", basis_ref: { price: "915.00", on: null, supplier: "S9", name: "Chakan Enamel Wires" },
    walk_away: "920.00", walk_default: "900.90", walk_away_set: { price: "920.00", reason: "Budget", by: "Asha Buyer", on: "2026-12-14" } };
  const q = host();
  view.render(q, data([item({ plan: quoted })]));
  assert.match(q.innerHTML, /Basis: best other quote, Chakan Enamel Wires/);
  assert.match(q.innerHTML, /changed from ₹900\.90 · Asha Buyer, 14 Dec · Budget/);
});

test("an item never bought here shows its target without a Last paid line or saving at last paid", () => {
  const plan = { ...item().plan, ask: null, saving_at_ask: null, against_last_paid_pct: null, target: "844.56", target_basis: "market",
    basis_ref: { price: "828.00", on: "2026-11-16", source: "Copper index", benchmark_id: 4 } };
  const h = host();
  view.render(h, data([item({ plan, can_draft: false })]));
  assert.doesNotMatch(h.innerHTML, /Last paid<b>/);
  assert.doesNotMatch(h.innerHTML, /At last paid/);
  assert.match(h.innerHTML, /Target<b>/);
});

test("the walk-away form runs from the target up, with no upper limit", () => {
  const h = host();
  view.render(h, { ...data([item()]), can_change: true });
  assert.match(h.innerHTML, /data-neg-lower="1"[^>]*>Lower</, "the button keeps its name");
  const html = view.lowerForm(item());
  assert.match(html, /min="875\.16"/);
  assert.doesNotMatch(html, /max=/);
});

test("before the final round no supplier shows an outcome", () => {
  const h = host();
  view.render(h, data([item()]));
  assert.doesNotMatch(h.innerHTML, /data-neg-outcome|>Award<|>Can award<|>Drop</);
});

test("after the final round each supplier shows Award, Can award or Drop, and a dropped one names the next supplier", () => {
  const out = (kind, label, next = null) => ({ kind, label, next });
  const h = host();
  view.render(h, data([item({ lanes: [
    lane({ is_ask: true, now: "870.00", outcome: out("award", "Award") }),
    lane({ supplier: "S2", name: "Pune Copper", short: "Pune", now: "900.00", outcome: out("can_award", "Can award") }),
    lane({ supplier: "S4", name: "Nagar Wire", short: "Nagar", now: "920.00",
      outcome: out("drop", "Drop", { supplier: "S1", short: "Shree", now: "870.00" }) }),
  ] })]));
  assert.match(h.innerHTML, /pill green" data-neg-outcome="award">Award</);
  assert.match(h.innerHTML, /pill amber" data-neg-outcome="can_award">Can award</);
  assert.match(h.innerHTML, /pill red" data-neg-outcome="drop">Drop</);
  assert.match(h.innerHTML, /Next: Shree at ₹870\.00/);
  assert.equal((h.innerHTML.match(/Next:/g) || []).length, 2, "the next supplier is named once, in the text and its tooltip");
});

test("the panel says which price this round sends", () => {
  const base = { line: 1, round: 2, last_round: true, blocked: null, supplier: { code: "S1", name: "Shree", email: "", others: [] }, item: { name: "Copper winding wire", qty: "200", uom: "kg" },
    plan: { last_paid: "858.00", target: "875.16", walk_away: "900.90", their_quote: "927.00" },
    ask: { price: "875.16", freight: "included", reply_by: "2026-12-14", final: true, saves: "10368.00", sends: "Round 2 asks for the target, ₹875.16." },
    subject: "s", message: "We can close at ₹875.16 per kg.", drafted_by: "template", approval: { needed: false, state: "none" } };
  const html = view.panelHtml(base);
  assert.match(html, /Round 2 asks for the target, ₹875\.16\./);
  assert.match(html, /name="final"[^>]*checked/);
});

test("the panel of several items: a tick and a price box for each, a no-figure item says so, no single price box", () => {
  const it = (line, name, over = {}) => ({ line, name, qty: "100", uom: "nos", ticked: true, kind: "last_paid", price: "415.00", most: "415.00", saves: "1.00",
    plan: { last_paid: "415.00", target: "423.30", walk_away: "435.75", their_quote: "445.00" }, last_paid: null, approval: { needed: false }, ...over });
  const html = view.panelHtml({ line: 1, round: 1, last_round: false, blocked: null, supplier: { code: "S1", name: "Shree", email: "", others: [] },
    item: { name: "Copper", qty: "200", uom: "kg" }, plan: { last_paid: "858.00", target: "875.16", walk_away: "900.90", their_quote: "900.00" },
    items: [it(1, "Copper"), it(2, "Bearing", { ticked: false }), it(3, "Gasket", { kind: "best_final", price: null, most: null, plan: { last_paid: null, target: null, walk_away: null, their_quote: "20.00" } })],
    ask: { price: "858.00", freight: "included", reply_by: "2026-12-14", final: false, saves: "1.00", sends: "Round 1 asks for the last price paid." },
    subject: "s", message: "m", drafted_by: "template", approval: { needed: false, state: "none" } });
  assert.equal((html.match(/name="tick"/g) || []).length, 3);
  assert.match(html, /name="price-1"/);
  assert.doesNotMatch(html, /name="price-2"/, "an unticked item has no price box");
  assert.match(html, /Best and final, no figure/);
  assert.doesNotMatch(html, /name="price"/, "with several items each is priced in the table");
});

test("a last price paid older than the limit shows how old it is, and nothing else changes", () => {
  const h = host();
  view.render(h, data([item({ last_paid: { price: "858.00", po_no: "PO-1", on: "2026-08-01", age_days: 135, aged: true, max_days: 90 } })]));
  assert.match(h.innerHTML, /data-neg-aged[^>]*>Last paid is 135 days old</);
  const fresh = host();
  view.render(fresh, data([item({ last_paid: { price: "858.00", po_no: "PO-1", on: "2026-11-01", age_days: 90, aged: false, max_days: 90 } })]));
  assert.doesNotMatch(fresh.innerHTML, /data-neg-aged/);
});

test("a round with no answer by its deadline offers Record reply; terms a supplier asked for show Accept and Reject", () => {
  const h = host();
  const base = { ...data([item()]), items: [item()] };
  base.rounds.rows = [
    { id: 7, round: 2, supplier: "S1", name: "Shree", sent: "1 Dec", answered: "", answer: "No answer", status: "expired", asked: 1, moved: 0, moved_value: null, reply_by: "2026-12-05", lines: [1], can_record_late: true, terms: null, can_decide: false },
    { id: 8, round: 2, supplier: "S2", name: "Pune", sent: "1 Dec", answered: "2 Dec", answer: "Revised · terms for you to decide", status: "review", asked: 1, moved: 0, moved_value: null, reply_by: "2026-12-05", lines: [1], can_record_late: false, terms: { words: "delivery 21 days (was 14)", decision: null, prices: { 1: "170" } }, can_decide: true },
  ];
  view.render(h, base);
  assert.match(h.innerHTML, /data-neg-late="7"/);
  assert.doesNotMatch(h.innerHTML, /data-neg-late="8"/);
  assert.match(h.innerHTML, /Asks for delivery 21 days \(was 14\)/);
  assert.match(h.innerHTML, /data-neg-terms="accept" data-offer="8"/);
  assert.match(h.innerHTML, /data-neg-terms="reject" data-offer="8"/);
  assert.match(view.lateForm(base.rounds.rows[0], base), /name="p1"/);
});

test("a never-bought item inside its target stays open to its one ask and says Within target, not a percent above", () => {
  const h = host();
  view.render(h, data([item({ open: true, above_target: false, can_draft: true, plan: { ...item().plan, above_pct: null, best: "860.00" } })]));
  assert.match(h.innerHTML, /Within target/);
  assert.doesNotMatch(h.innerHTML, /% above target<\/span>/);
  assert.match(h.innerHTML, /data-neg-draft=/);
});
