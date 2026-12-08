// UI.compactMoney: compact Indian units on cards and lists, worked on the decimal text. Run: node --test tests/check_compact_money.cjs
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const source = fs.readFileSync(path.join(__dirname, "..", "ui", "js", "ui-kit.js"), "utf8").split("\r").join("");
const start = source.indexOf("  compactMoney(value) {");
const end = source.indexOf("  /** The compact amount with the exact one", start);
const rupeeDigits = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const formatRupees = (value, withPaise = false) => {
  const parts = /^([+-]?)(\d+)(?:\.(\d+))?$/.exec(String(value ?? "").trim());
  if (!parts) return "—";
  const [, sign, whole, fraction = ""] = parts;
  const digits = withPaise ? 2 : 0;
  const units = BigInt(whole + fraction.slice(0, digits).padEnd(digits, "0")) + (fraction[digits] >= "5" ? 1n : 0n);
  const rupees = rupeeDigits.format(withPaise ? units / 100n : units);
  const paise = withPaise ? "." + String(units % 100n).padStart(2, "0") : "";
  return `${sign === "-" && units ? "−" : ""}₹${rupees}${paise}`;
};
const UI = {
  money: formatRupees,
  wholeMoney(value) { return this.money(value, true).replace(/\.00$/, ""); },
};
UI.compactMoney = new Function(`return {${source.slice(start, end).trim().replace(/,$/, "")}}`)().compactMoney;

test("an amount under a thousand rupees shows in full", () => {
  assert.equal(UI.compactMoney("0"), "₹0");
  assert.equal(UI.compactMoney("999"), "₹999");
  assert.equal(UI.compactMoney("999.50"), "₹999.50");
});

test("thousands, lakhs and crores use K, L and Cr with up to two decimals and no trailing zeros", () => {
  assert.equal(UI.compactMoney("1000"), "₹1 K");
  assert.equal(UI.compactMoney("48600"), "₹48.6 K");
  assert.equal(UI.compactMoney("100000"), "₹1 L");
  assert.equal(UI.compactMoney("133000"), "₹1.33 L");
  assert.equal(UI.compactMoney("10000000"), "₹1 Cr");
  assert.equal(UI.compactMoney("24000000"), "₹2.4 Cr");
  assert.equal(UI.compactMoney("12345.678"), "₹12.35 K");
});

test("an amount that rounds up to the next unit is shown in that unit, and a negative keeps its sign", () => {
  assert.equal(UI.compactMoney("99999.99"), "₹1 L");
  assert.equal(UI.compactMoney("9999999"), "₹1 Cr");
  assert.equal(UI.compactMoney("-48600"), "−₹48.6 K");
});

test("text that is not an amount shows a dash", () => {
  assert.equal(UI.compactMoney("abc"), "—");
  assert.equal(UI.compactMoney(null), "—");
});
