// The list toolbar of a configuration page (Users and roles, Exceptions) wraps on a phone: one row of job filter and
// search is wider than 390 px and made the whole page scroll sideways (found by E34's sweep). Run: node --test tests/check_flat_toolbar_phone.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const css = fs.readFileSync(path.join(__dirname, "../ui/css/side-panel.css"), "utf8");

test("the flat list toolbar is one row on a laptop and wraps on a phone", () => {
  assert.match(css, /\.suite-list-toolbar\.is-flat \{ flex-wrap: nowrap;/);
  const phone = css.match(/@media \(max-width: 650px\) \{([^}]*\}[^}]*)\}/);
  assert.ok(phone, "a phone rule exists");
  assert.match(phone[1], /\.suite-list-toolbar\.is-flat[^{]*\{ flex-wrap: wrap;/);
  assert.match(phone[1], /\.suite-list-tools-end \{ flex: 1 1 100%;/);
});
