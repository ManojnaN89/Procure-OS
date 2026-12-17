// Undoing an automatic order from the PO page asks for its reason and confirms in one dialog (not a browser prompt and an
// inline question drawn inside the closed "More" menu), and an order a person undid stays on the Autopilot activity page.
// Run: node --test tests/check_stuck_orders_ui.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const source = (name) => fs.readFileSync(path.join(__dirname, "..", "ui", "js", "views", name), "utf8");

test("the PO page's undo is one dialog with a reason box and an Undo order button", () => {
  const view = source("purchase-orders.js");
  const wire = view.slice(view.indexOf("wireUndo(button, order, refresh)"), view.indexOf("href(po) {"));
  assert.ok(wire.length > 0);
  assert.doesNotMatch(wire, /window\.prompt|confirmInline/);
  assert.match(wire, /showModal\(\)/);
  assert.match(wire, /Undo order/);
  assert.match(wire, /\/undo`/);
});

test("the Autopilot activity page lists an undone order with who undid it and why", () => {
  const page = source("automated-report.js");
  assert.match(page, /data\.undone/);
  assert.match(page, /kind: "undone"/);
  assert.match(page, /Undone by /);
  assert.match(page, /undone: \["Undone"/);
});
