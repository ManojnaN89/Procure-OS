// The lighter main app (w5): the award decision adds its money in paise through FinKit.sumMoney (Rule 1), and every screen
// escapes through the one escaper in badges.js (escapeHtml, or escapeText where a screen never escaped the apostrophe).
// Run: node --test tests/check_w5_lite.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const ui = (file) => fs.readFileSync(path.join(__dirname, "../ui", file), "utf8");
const load = (file, name, globals = {}) => vm.runInNewContext(ui(`js/${file}`) + "\n" + name, globals, { filename: file });
const FinKit = load("views/fin-kit.js", "FinKit");
const escapeHtml = load("badges.js", "escapeHtml");

test("the award decision's Total before GST is the paise sum of the chosen offers, never a float", async () => {
  const page = load("views/decision-page.js", "DecisionPage", { FinKit, escapeHtml, Router: { register() {} }, document: { readyState: "loading", addEventListener() {} },
    API: { getJSON: async () => ({ id: "RFQ-1", lines: [{ line_no: 1 }, { line_no: 2 }, { line_no: 3 }],
      comparison: { suppliers: [], lines: [
        { rfq_line_no: 1, offers: [{ supplier_code: "S1", value: "90071992547409.97" }] },
        { rfq_line_no: 2, offers: [{ supplier_code: "S1", value: "0.10" }, { supplier_code: "S2", value: "5.00" }] },
        { rfq_line_no: 3, offers: [{ supplier_code: "S2", value: "7.00" }] },
      ] } }) },
    DocTimeline: { tab: () => ({ key: "timeline" }) }, RequisitionTabs: { estimateBasis: () => "" },
    UI: { tableText: String, displayText: String, listMoney: String, listDate: String, quantity: String }, plural: (n, noun) => `${n} ${noun}` });
  const feet = {};
  page.table = (label, columns, rows, foot = []) => { feet[label] = foot; return ""; };
  page.requestFiles = async () => [];
  page.money = (value) => `₹${value}`;
  page.pick = () => "";
  page.files = () => "";
  await page.awardTabs({ ref: "RFQ-1", chosen_suppliers: ["S1"] });
  assert.deepEqual(JSON.parse(JSON.stringify(feet.Items)), [{ item: "Total before GST", amount: "₹90071992547410.07" }]);
  await page.awardTabs({ ref: "RFQ-1", chosen_suppliers: [] });
  assert.deepEqual(JSON.parse(JSON.stringify(feet.Items)), [], "no foot when nothing is chosen");
  assert.doesNotMatch(ui("js/views/decision-page.js"), /Number\(o\.value\)|awarded\.toFixed/);
});

test("one escaper: escapeHtml, and escapeText that leaves the apostrophe, both in badges.js", () => {
  const { escapeHtml: html, escapeText: text } = vm.runInNewContext(`${ui("js/badges.js")}\n({ escapeHtml, escapeText })`);
  const sample = `<a title="x">O'Neil & Co</a>`;
  assert.equal(html(sample), "&lt;a title=&quot;x&quot;&gt;O&#39;Neil &amp; Co&lt;/a&gt;");
  assert.equal(text(sample), "&lt;a title=&quot;x&quot;&gt;O'Neil &amp; Co&lt;/a&gt;");
  for (const empty of [null, undefined]) assert.equal(text(empty), "");
  assert.equal(text(0), "0");
});

test("no screen of the main app carries its own copy of the escaper", () => {
  // kept on purpose: the page without badges.js, the assistant's quote-keeping escaper and two that print a missing value
  const own = new Set(["badges.js", "supplier-registration.js", "assistant.js", "focus-mode.js", "charts.js", "ui-kit.js"]);
  const files = (dir) => fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) =>
    entry.isDirectory() ? files(path.join(dir, entry.name)) : entry.name.endsWith(".js") ? [path.join(dir, entry.name)] : []);
  const copies = files(path.join(__dirname, "../ui/js")).filter((file) => !own.has(path.basename(file)))
    .filter((file) => /"&amp;"/.test(fs.readFileSync(file, "utf8")));
  assert.deepEqual(copies.map((file) => path.basename(file)), []);
});

test("every page that calls escapeText, currentFy or percentText loads badges.js first", () => {
  for (const page of ["index.html", "portal.html"]) {
    const scripts = [...ui(page).matchAll(/<script[^>]*src="\/?([^"]+)"/g)].map((match) => match[1]);
    const badges = scripts.indexOf("js/badges.js");
    assert.ok(badges >= 0, `${page} loads badges.js`);
    for (const [index, src] of scripts.entries()) {
      if (src.startsWith("js/") && src !== "js/badges.js" && /\b(escapeText|currentFy|percentText)\(/.test(ui(src))) assert.ok(index > badges, `${src} after badges.js on ${page}`);
    }
  }
});

test("the shared helpers moved into badges.js and DashKit answer as the copies they replace", () => {
  const badges = vm.runInNewContext(`${ui("js/badges.js")}\n({ AppConfig, currentFy, percentText })`);
  badges.AppConfig.asOf = "2027-03-31";
  assert.equal(badges.currentFy(), "2026-27");
  badges.AppConfig.asOf = "2027-04-01";
  assert.equal(badges.currentFy(), "2027-28");
  assert.equal(badges.percentText("3.8"), "3.8%");
  assert.equal(badges.percentText(12), "12.0%");
  const DashKit = load("dash-kit.js", "DashKit", { UI: {}, escapeHtml });
  assert.equal(DashKit.shift("2027-03-29", 3), "2027-04-01");
  assert.equal(DashKit.shift("2026-12-12", -6), "2026-12-06");
  assert.deepEqual(["2026-12-09", null, "2026-11-30", ""].sort(DashKit.byDate), ["2026-11-30", "2026-12-09", null, ""]);
});
