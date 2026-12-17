// The Cost recipe tab of an item record (ui/js/views/item-cost-recipe.js): the recipe in force, an AI proposal to confirm or
// edit, the edit form with its live total, and no write buttons without the permission. Run: node --test tests/check_item_cost_recipe.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const ui = (file) => fs.readFileSync(path.join(__dirname, "../ui", file), "utf8");
const escapeHtml = (value) => String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const load = (file, name, globals = {}) => vm.runInNewContext(ui(`js/${file}`) + "\n" + name, globals, { filename: file });
const rupeeDigits = load("badges.js", "rupeeDigits");
const UI = load("ui-kit.js", "UI", {
  escapeHtml, rupeeDigits, formatRupees: load("badges.js", "formatRupees", { rupeeDigits }), tidyMoney: load("badges.js", "tidyMoney", { rupeeDigits }),
  Router: { mayReadAutopilotLog: () => true }, businessToday: () => "2026-12-14", document: { readyState: "loading", addEventListener() {} },
});

const TODAY = "2026-12-14";
const WRITE = ["rfq.create"];
const toasts = [];
const world = (permissions, { get, post } = {}) => {
  const posts = [];
  const globals = {
    escapeHtml, UI: Object.assign(Object.create(UI), { toast: (message, kind) => toasts.push([message, kind]) }), businessToday: () => TODAY,
    Auth: { can: (...actions) => actions.some((action) => permissions.includes(action)) },
    API: {
      getJSON: async () => structuredClone(get),
      postJSON: async (url, body) => { posts.push([url, body]); return post ? post(url, body) : { ok: true, data: structuredClone(get) }; },
    },
  };
  const view = vm.runInNewContext(`${ui("js/views/item-cost-recipe.js")}\nItemCostRecipe`, globals, { filename: "item-cost-recipe.js" });
  return { view, posts };
};
// A host that records what the screen wires to it, and lets a test press its buttons.
const fakeHost = () => {
  const handlers = {};
  const host = { innerHTML: "", isConnected: true, addEventListener: (type, fn) => { handlers[type] = fn; }, querySelector: () => null, querySelectorAll: () => [] };
  const press = (act, extra = {}) => handlers.click({ target: { closest: () => ({ dataset: { icrAct: act, ...extra }, disabled: false }) } });
  const submit = () => handlers.submit({ preventDefault() {} });
  return { host, root: { querySelector: () => host }, press, submit };
};
// Values built inside the vm are of another realm: compare them as plain JSON.
const plain = (value) => JSON.parse(JSON.stringify(value));
const settle = () => new Promise((resolve) => setImmediate(resolve));

const driver = (name, share, reason = "") => ({ name, share, reason });
const recipe = (over = {}) => ({ id: 7, scope: "item", code: "PUMP-1", version: 3, status: "confirmed", source: "person",
  drivers: [driver("Bearing steel", "40.0"), driver("Labour", "25.5")], fixed_share: "34.5", effective_from: "2026-11-01", effective_to: null, reason: null, ...over });
const proposal = () => recipe({ id: 9, version: 4, status: "proposed", source: "ai", effective_from: null,
  drivers: [driver("Bearing steel", "45.0", "Steel is most of a bearing"), driver("Labour", "20.0", "Machining time")], fixed_share: "35.0" });
const inForce = { scope: "item", code: "PUMP-1", in_force: recipe(), proposed: null, history: [recipe(), recipe({ id: 5, version: 2, effective_from: "2026-05-01", effective_to: "2026-10-31", source: "ai" })] };
const withProposal = { ...inForce, proposed: proposal() };
const empty = { scope: "item", code: "PUMP-1", in_force: null, proposed: null, history: [] };

test("the recipe in force shows its drivers, shares, fixed share, version, start date and source; the history is folded", async () => {
  const { view } = world(WRITE, { get: inForce });
  const h = fakeHost();
  await view.mount(h.root, "PUMP-1");
  assert.match(h.host.innerHTML, /Bearing steel/);
  assert.match(h.host.innerHTML, /40%/, "a share reads without trailing zeros");
  assert.match(h.host.innerHTML, /25\.5%/);
  assert.match(h.host.innerHTML, /Fixed<\/td><td class="icr-num">34\.5%/);
  assert.match(h.host.innerHTML, /Version 3 · From 1 Nov 2026 · Person/);
  assert.match(h.host.innerHTML, /<details class="icr-history"(?![^>]*open)/, "history is collapsed");
  assert.match(h.host.innerHTML, /History \(2\)/);
  assert.match(h.host.innerHTML, /data-icr-act="propose"/, "no open proposal: Propose with AI is offered");
  assert.match(h.host.innerHTML, /data-icr-act="edit"/);
});

test("a category's recipe used by the item says so; no recipe reads No recipe", () => {
  const { view } = world(WRITE, { get: empty });
  assert.match(view.facts(recipe({ scope: "category", code: "BEARINGS" })), /Category BEARINGS/);
  assert.match(view.inForceHtml(empty, true, false), /No recipe/);
  assert.match(view.inForceHtml(empty, true, false), /btn-primary" data-icr-act="propose"/);
});

test("an open AI proposal is confirmed as it is: one call with no drivers, then it is the recipe in force", async () => {
  const confirmed = { ...inForce, in_force: recipe({ version: 4, source: "ai", drivers: proposal().drivers, fixed_share: "35.0" }) };
  const { view, posts } = world(WRITE, { get: withProposal, post: () => ({ ok: true, data: confirmed }) });
  const h = fakeHost();
  await view.mount(h.root, "PUMP-1");
  assert.match(h.host.innerHTML, /data-icr-block="proposal"/);
  assert.match(h.host.innerHTML, /Steel is most of a bearing/, "the model's reason for each driver is shown");
  assert.match(h.host.innerHTML, /data-icr-act="confirm"/);
  assert.match(h.host.innerHTML, /data-icr-act="edit" data-from="proposal"/);
  assert.doesNotMatch(h.host.innerHTML, /data-icr-act="propose"/, "Propose with AI only when there is no open proposal");
  h.press("confirm");
  await settle();
  assert.deepEqual(plain(posts), [["/api/cost-recipes/item/PUMP-1/confirm", {}]]);
  assert.doesNotMatch(h.host.innerHTML, /data-icr-block="proposal"/);
  assert.match(h.host.innerHTML, /Version 4 · From 1 Nov 2026 · AI/);
  assert.deepEqual(plain(toasts.at(-1)), ["Recipe confirmed", "success"]);
});

test("Propose with AI posts once and shows the proposal it returns", async () => {
  const { view, posts } = world(WRITE, { get: empty, post: () => ({ ok: true, data: { ...empty, proposed: proposal() } }) });
  const h = fakeHost();
  await view.mount(h.root, "PUMP-1");
  h.press("propose");
  await settle();
  assert.deepEqual(plain(posts), [["/api/cost-recipes/item/PUMP-1/propose", {}]]);
  assert.match(h.host.innerHTML, /data-icr-block="proposal"/);
});

test("the server's words are shown when it refuses", async () => {
  const { view } = world(WRITE, { get: withProposal, post: () => ({ ok: false, data: { detail: "A version already starts on or after that date." } }) });
  const h = fakeHost();
  await view.mount(h.root, "PUMP-1");
  h.press("confirm");
  await settle();
  assert.match(h.host.innerHTML, /role="alert">A version already starts on or after that date\./);
  assert.match(h.host.innerHTML, /data-icr-block="proposal"/, "nothing changed on screen");
});

test("the edit total must be 100: the live total, the check's words, and Confirm recipe is blocked until it is", () => {
  const { view } = world(WRITE, { get: inForce });
  const draft = view.draftFrom(recipe(), TODAY);
  assert.equal(view.totalWords(draft.rows, draft.fixed), "100");
  assert.deepEqual(plain(view.formProblems(draft, TODAY)), []);
  const form = (d) => view.formHtml({ draft: d, busy: false, error: "", today: TODAY });
  assert.doesNotMatch(form(draft), /data-icr-save disabled/);
  assert.match(form(draft), /Total <b>100<\/b> of 100/);

  draft.rows[0].share = "41";
  assert.equal(view.totalWords(draft.rows, draft.fixed), "101");
  assert.deepEqual(plain(view.formProblems(draft, TODAY)), ["the driver shares and the fixed share must add up to 100"]);
  assert.match(form(draft), /data-icr-save disabled/);
  assert.match(form(draft), /Total <b>101<\/b> of 100/);
  assert.match(form(draft), /must add up to 100/);
});

test("the client check says what the server's check says", () => {
  const { view } = world(WRITE, { get: inForce });
  const p = (rows, fixed) => view.problems(rows.map(([name, share]) => ({ name, share })), fixed);
  assert.deepEqual(plain(p([["Steel", "60"], ["Labour", "40"]], "0")), []);
  assert.match(p([["Steel", "60"], ["steel ", "40"]], "0").join(), /a driver is named twice/);
  assert.match(p([["Steel", "0.5"], ["Labour", "99.5"]], "0").join(), /Steel: the share must be between 1 and 95/);
  assert.match(p([["Steel", "96"]], "4").join(), /Steel: the share must be between 1 and 95/);
  assert.match(p([["Steel", "33.33"]], "66.67").join(), /Steel: the share has at most one decimal/);
  assert.deepEqual(plain(p([["Steel", "50.50"], ["Labour", "49.5"]], "0")), [], "a trailing zero is not a second decimal");
  assert.match(p([["", "50"]], "50").join(), /every driver needs a name/);
  assert.match(p([["Steel", "50"]], "100").join(), /the fixed share is from 0 to under 100/);
  assert.match(p([["Steel", "50"]], "").join(), /the fixed share is from 0 to under 100/);
  assert.match(p([], "100").join(), /a recipe has 1 to 4 cost drivers, not 0/);
  assert.match(p([["A", "10"], ["B", "10"], ["C", "10"], ["D", "10"], ["E", "10"]], "50").join(), /1 to 4 cost drivers, not 5/);
  assert.match(view.formProblems({ rows: [{ name: "A", share: "60" }], fixed: "40", from: "2026-12-13", reason: "" }, TODAY).join(), /today or later/);
});

test("five drivers cannot be added: the fifth is refused and Add driver is disabled at four", () => {
  const { view } = world(WRITE, { get: inForce });
  const draft = { rows: [{ name: "A", share: "10" }], fixed: "60", from: TODAY, reason: "" };
  assert.equal(view.addRow(draft), true);
  assert.equal(view.addRow(draft), true);
  assert.equal(view.addRow(draft), true);
  assert.equal(draft.rows.length, 4);
  assert.equal(view.addRow(draft), false);
  assert.equal(draft.rows.length, 4, "still four");
  assert.match(view.formHtml({ draft, busy: false, error: "", today: TODAY }), /data-icr-act="add" disabled/);
  view.removeRow(draft, 3);
  assert.doesNotMatch(view.formHtml({ draft, busy: false, error: "", today: TODAY }), /data-icr-act="add" disabled/);
  const one = { rows: [{ name: "A", share: "10" }], fixed: "90", from: TODAY, reason: "" };
  view.removeRow(one, 0);
  assert.equal(one.rows.length, 1, "the last driver stays");
});

test("an edited recipe is sent with its drivers, fixed share, start date and reason; a wrong total is not sent at all", async () => {
  const { view, posts } = world(WRITE, { get: withProposal });
  const h = fakeHost();
  const state = await view.mount(h.root, "PUMP-1");
  h.press("edit", { from: "proposal" });
  assert.match(h.host.innerHTML, /data-icr-form/);
  assert.match(h.host.innerHTML, /value="45"/, "the form starts from the proposal");
  state.draft.rows[0].share = "50";
  h.submit();
  await settle();
  assert.deepEqual(plain(posts), [], "50 + 20 + 35 is 105: nothing is sent");
  state.draft.rows[0].share = "45.0";
  state.draft.rows[0].name = "  Bearing   steel ";
  state.draft.reason = "Steel up";
  state.draft.from = "2026-12-20";
  h.submit();
  await settle();
  assert.deepEqual(plain(posts), [["/api/cost-recipes/item/PUMP-1/confirm", {
    drivers: [{ name: "Bearing steel", share: "45.0" }, { name: "Labour", share: "20" }], fixed_share: "35", effective_from: "2026-12-20", reason: "Steel up" }]]);
});

test("without a write permission there is no Propose, Confirm, Edit or Add button, but the recipe is readable", async () => {
  for (const data of [inForce, withProposal, empty]) {
    const { view } = world(["rfq.send"], { get: data });
    const h = fakeHost();
    await view.mount(h.root, "PUMP-1");
    assert.doesNotMatch(h.host.innerHTML, /data-icr-act=/);
    assert.doesNotMatch(h.host.innerHTML, /class="btn/);
    assert.match(h.host.innerHTML, data.in_force ? /Bearing steel/ : /No recipe/);
  }
  const admin = world(["admin.rules"], { get: withProposal }).view;
  assert.ok(admin.canEdit(), "administrators edit too");
});

test("the tab is offered only to those who may read quotations or edit recipes", () => {
  const item = { code: "PUMP-1" };
  assert.equal(world(["stock.view"], { get: inForce }).view.tab(item), null);
  const tab = world(["rfq.send"], { get: inForce }).view.tab(item);
  assert.equal(tab.label, "Cost recipe");
  assert.match(tab.html, /data-icr="PUMP-1"/);
});

test("the item page mounts the tab after the page is drawn", () => {
  const items = ui("js/views/items.js");
  assert.match(items, /ItemCostRecipe\.tab\(item\)/);
  assert.match(items, /ItemCostRecipe\.mount\(container, item\.code\)/);
  assert.match(ui("index.html"), /item-cost-recipe\.js[\s\S]*views\/items\.js/, "loaded before the item page");
  assert.match(ui("index.html"), /css\/item-cost-recipe\.css/);
});
