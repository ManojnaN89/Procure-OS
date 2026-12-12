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
