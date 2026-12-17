// A long task must not stretch the Agent runs list: the shared table clips a cell's text only in a column with a set width
// (found by E34's sweep: the page scrolled 1,181 px sideways). Run: node --test tests/check_agent_runs_width.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const read = (file) => fs.readFileSync(path.join(__dirname, "../ui", file), "utf8");

test("the Task column of Agent runs has a width, which is what clips its text", () => {
  assert.match(read("js/views/audit-agent-runs.js"), /key: "task", label: "Task", width: \d+/);
  assert.match(read("css/kit.css"), /\.suite-table \.table-sized > \.suite-cell-text[^{]*\{\s*contain: inline-size;/);
  // a task that names a document ("... PI-2627-000004 ...") gets a link inside and must still be clipped
  assert.match(read("css/kit.css"), /\[data-column="task"\] > \.suite-cell-text:has\(\.document-number\) \{ contain: inline-size; \}/);
});
