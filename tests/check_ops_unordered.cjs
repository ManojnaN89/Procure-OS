// Operations: receive without order (ui/js/views/unordered.js). Run: node --test tests/check_ops_unordered.cjs
const assert = require("node:assert/strict");
const test = require("node:test");
const { world, load, listProblems } = require("./ops_support.cjs");

const view = (can = []) => {
  const globals = world({ can, extra: { Labels: { term: (key) => key }, ReceivingView: { orderHref: () => "" } } });
  globals.UI.bindFilterChips = () => {};
  const UnorderedView = load("views/unordered.js", "UnorderedView", globals);
  return { UnorderedView, UI: globals.UI };
};

const row = (extra = {}) => ({ id: "UR-1", status: "pending", supplier: "Alpha", item: "Gasket", item_code: "G-1", qty: "5", uom: "NOS",
  received_on: "2026-12-03", created_at: "2026-12-03T05:00:00Z", received_by_name: "Asha", ...extra });

test("the list: one work list, Number first, one Next step per row, the verb from what this person can do", () => {
  const { UnorderedView } = view(["grn.create"]);
  UnorderedView.recordId = "";
  UnorderedView.filter = "all";
  const body = { innerHTML: "", querySelectorAll: () => [], querySelector: () => null };
  UnorderedView.draw(body, [row({ can_decide: true }), row({ id: "UR-2", status: "approved", can_order: true }),
    row({ id: "UR-3", status: "ordered", can_receive: true }), row({ id: "UR-4", status: "received" })]);
  assert.deepEqual(listProblems(body.innerHTML, { rows: 4 }), []);
  const verbs = [...body.innerHTML.matchAll(/btn-next"[^>]*>([^<]+)</g)].map((m) => m[1]);
  assert.deepEqual(verbs, ["Review", "Create PO", "Receive", "View"]);
  assert.deepEqual([...body.innerHTML.matchAll(/data-column="(\w+)" aria-label/g)].map((m) => m[1]),
    ["receipt", "item", "qty", "supplier", "received", "status", "actions"]);
  assert.match(body.innerHTML, /data-column="received"[^>]*>3 Dec</);
});

test("a chip only when this person has the next step; plain words otherwise", () => {
  const { UnorderedView } = view(["grn.create"]);
  assert.match(UnorderedView.statusText(row({ can_decide: true })), /pill|status-pill|chip/);
  assert.match(UnorderedView.statusText(row()), /class="status-plain"/);
});

test("a receipt's page: one header, tabs Details and History in the order the steps happened, no Activity card", () => {
  const { UnorderedView } = view(["grn.create"]);
  UnorderedView.recordId = "UR-1";
  const body = { innerHTML: "", querySelector: () => null };
  UnorderedView.action = () => {};
  UnorderedView.draw(body, [row({ can_decide: true, po_no: "PO-1", decided_at: "2026-12-04T05:00:00Z", decision_note: "Ok", decided_by_name: "Vikram" })]);
  assert.equal((body.innerHTML.match(/rec-std-head/g) || []).length, 1);
  assert.deepEqual([...body.innerHTML.matchAll(/role="tab"[^>]*>([^<]+)</g)].map((m) => m[1].trim()), ["Details", "History"]);
  assert.doesNotMatch(body.innerHTML, /Activity/);
  const history = body.innerHTML.slice(body.innerHTML.indexOf("tl-table"));
  assert.ok(history.indexOf("Goods arrived") < history.indexOf("Decision recorded") && history.indexOf("Decision recorded") < history.indexOf("Order raised"));
  assert.match(history, /tl-who">Asha</);
  assert.match(body.innerHTML, /data-unordered-review/);
});

test("the page is called Receive without order and recording goods is a page of its own, not a tab", async () => {
  const { UnorderedView } = view(["grn.create"]);
  const container = { isConnected: true, innerHTML: "" };
  UnorderedView.load = async () => {};
  await UnorderedView.render(container, {});
  assert.match(container.innerHTML, /<h1>Receive without order<\/h1>/);
  assert.match(container.innerHTML, /href="#\/receive-without-order\/new"[^>]*>Record goods</);
  assert.doesNotMatch(container.innerHTML, /role="tab"/);
});
