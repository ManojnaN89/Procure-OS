// Shared set-up of the Operations screen checks (tests/check_ops_*.cjs): the real kit, OpsKit and DocTimeline with the
// small globals a view reads. Not a test itself.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const ui = (file) => fs.readFileSync(path.join(__dirname, "../ui", file), "utf8");
const escapeHtml = (value) => String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const load = (file, name, globals = {}) => vm.runInNewContext(ui(`js/${file}`) + "\n" + name, globals, { filename: file });
const rupeeDigits = load("badges.js", "rupeeDigits");
const badges = (name) => load("badges.js", name, { rupeeDigits });
const formatQty = badges("formatQty");

/**
 * A stand-in for the `div` FinKit.table makes with document.createElement: it keeps the table's html and answers only
 * what FinKit.table asks (the table, its header cells, its body, the empty slot, a foot added at the end).
 */
function tableBox() {
  let html = "";
  const attr = (tag, name) => new RegExp(`\\s${name}="([^"]*)"`).exec(tag)?.[1];
  const table = () => {
    const match = /<table[\s\S]*<\/table>/.exec(html);
    if (!match) return null;
    return {
      querySelectorAll(selector) {
        if (selector !== "thead th") throw new Error(`tableBox does not answer ${selector}`);
        const head = /<thead[\s\S]*?<\/thead>/.exec(match[0])?.[0] || "";
        return [...head.matchAll(/<th(?=[\s>])[^>]*>/g)].map(([tag]) => ({ dataset: { column: attr(tag, "data-column") },
          classList: { contains: (name) => (attr(tag, "class") || "").split(" ").includes(name) } }));
      },
      querySelector(selector) {
        if (selector !== "tbody") throw new Error(`tableBox does not answer ${selector}`);
        return { set innerHTML(value) { html = html.replace(/(<tbody(?=[\s>])[^>]*>)[\s\S]*?(<\/tbody>)/, (_, open, close) => open + value + close); } };
      },
      insertAdjacentHTML(where, value) {
        if (where !== "beforeend") throw new Error(`tableBox does not place ${where}`);
        html = html.replace(/<\/table>/, `${value}</table>`);
      },
    };
  };
  return {
    get innerHTML() { return html; },
    set innerHTML(value) { html = String(value); },
    querySelector(selector) {
      if (selector === "table") return table();
      if (selector !== "[data-table-empty]") throw new Error(`tableBox does not answer ${selector}`);
      if (!/data-table-empty/.test(html)) return null;
      return { set hidden(on) { if (on) html = html.replace(/<div data-table-empty(?! hidden)/, "<div data-table-empty hidden"); },
        replaceChildren() { html = html.replace(/(<div data-table-empty[^>]*>)[\s\S]*?(<\/div><\/div>\s*$)/, "$1$2"); } };
    },
  };
}

/** The kit, OpsKit, DocTimeline and the globals views use. `can` lists the permissions the person has. */
function world({ can = [], extra = {}, fin = false } = {}) {
  const base = {
    escapeHtml, escapeText: badges("escapeText"), percentText: badges("percentText"), rupeeDigits, formatRupees: badges("formatRupees"), tidyMoney: badges("tidyMoney"), formatQty,
    plural: (n, noun, many) => `${n} ${Number(n) === 1 ? noun : many || noun + "s"}`,
    Router: { mayReadAutopilotLog: () => true, context: {} }, businessToday: () => "2026-12-09",
    businessDate: (days = 0) => new Date(Date.parse("2026-12-09") + days * 86400000).toISOString().slice(0, 10),
    document: { readyState: "loading", addEventListener() {}, getElementById: () => null, querySelector: () => ({}), createElement: () => tableBox() },
    Auth: { can: (...actions) => actions.some((action) => can.includes(action)), me: {} },
    ...extra,
  };
  const UI = load("ui-kit.js", "UI", base);
  UI.bindTable = () => ({ search() {}, selected: () => [], refresh() {} });
  base.UI = UI;
  base.Master = { name: (name, code, fallback) => name || code || fallback, qty: (value, unit) => `${formatQty(value, unit)}${unit ? " " + unit : ""}`,
    money: (value) => value, recordBack: (href, label) => `<a class="back" href="${href}">${label}</a>`, placeNames: async () => new Map() };
  base.DocTimeline = load("doc-timeline.js", "DocTimeline", base);
  base.OpsKit = load("views/ops-kit.js", "OpsKit", base);
  // the trail card of OpsKit is FinKit's; a test that draws one asks for it (the Finance tests load FinKit themselves)
  if (fin) base.FinKit = load("views/fin-kit.js", "FinKit", { UI, escapeHtml });
  return base;
}

/** The standard every Operations list shares: one worklist table, Next step last, one soft button per row. */
function listProblems(html, { rows }) {
  const problems = [];
  if (!/class="data-table suite-table is-worklist"/.test(html)) problems.push("not a work list");
  if (!/data-column="actions"[^>]*>\s*Action\s*<\/th>/.test(html)) problems.push("no Action heading");
  if (/--suite-table-min/.test(html)) problems.push("a minimum width is set (sideways scroll)");
  if (/btn-primary|btn-warn|btn-danger/.test(html)) problems.push("a coloured button in the list");
  if (/ disabled/.test(html.replace(/data-check-row[^>]*disabled/g, ""))) problems.push("a disabled button");
  const buttons = (html.match(/class="btn btn-sm btn-next"/g) || []).length;
  if (buttons !== rows) problems.push(`${buttons} Next step buttons for ${rows} rows`);
  const perRow = html.split("<tr role=\"row\" data-row-key").slice(1).map((row) => (row.match(/class="btn /g) || []).length);
  if (perRow.some((count) => count !== 1)) problems.push(`buttons per row: ${perRow.join(",")}`);
  return problems;
}

module.exports = { ui, load, world, listProblems, tableBox, escapeHtml, formatQty };
