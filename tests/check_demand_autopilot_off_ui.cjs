// Where demand waits, the screens say when Autopilot is off or in trial and give each waiting line its reason.
// Run: node --test tests/check_demand_autopilot_off_ui.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const source = (...parts) => fs.readFileSync(path.join(__dirname, "..", "ui", "js", ...parts), "utf8");

test("the shared note says Autopilot is off or in trial, and nothing when it is on", () => {
  const kit = source("ui-kit.js");
  const note = kit.slice(kit.indexOf("autopilotNote(mode)"), kit.indexOf("the design system's pieces"));
  assert.match(note, /Autopilot is off/);
  assert.match(note, /Autopilot is in trial/);
  assert.match(note, /: ""/);
});

test("the demand page shows the note above the need checks and the reason on a waiting line", () => {
  const page = source("views", "demand.js");
  assert.match(page, /UI\.autopilotNote\(this\.needMode\)/);
  assert.match(page, /this\.needMode = page\.autopilot_mode/);
  assert.match(page, /line\.waiting_reason/);
});

test("the Autopilot activity page shows the note from the policy mode", () => {
  assert.match(source("views", "automated-report.js"), /UI\.autopilotNote\(data\.policy\?\.mode\)/);
});
