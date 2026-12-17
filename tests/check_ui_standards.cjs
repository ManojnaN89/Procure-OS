// The shared screen pieces of ui/STANDARDS.md: work-list table, Next step button, record header, History, Tracker and
// the Autopilot star. Run: node --test tests/check_ui_standards.cjs
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const ui = (file) => fs.readFileSync(path.join(__dirname, "../ui", file), "utf8");
const escapeHtml = (value) => String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const load = (file, name, globals = {}) => vm.runInNewContext(ui(`js/${file}`) + "\n" + name, globals, { filename: file });
const rupeeDigits = load("badges.js", "rupeeDigits");
const escapeText = load("badges.js", "escapeText");
const kit = (globals = {}) => load("ui-kit.js", "UI", {
  escapeHtml, rupeeDigits, formatRupees: load("badges.js", "formatRupees", { rupeeDigits }), tidyMoney: load("badges.js", "tidyMoney", { rupeeDigits }),
  Router: { mayReadAutopilotLog: () => true }, businessToday: () => "2026-12-09", document: { readyState: "loading", addEventListener() {} }, ...globals,
});
const STAR = '<span class="ap-star" aria-hidden="true">✦</span>';
const rule = (css, selector) => {
  const at = css.indexOf(selector + " {");
  assert.ok(at >= 0, `${selector} is styled`);
  return css.slice(at, css.indexOf("}", at));
};

test("Next step: every button has one class, one soft style and one width, whatever the verb", () => {
  const UI = kit();
  const remind = UI.nextStep("Remind", { data: { remindPo: "PO-1" } });
  const create = UI.nextStep("Create PO", { href: "#/purchase-orders/new?pr=PR-1" });
  assert.equal(remind, '<button type="button" class="btn btn-sm btn-next" data-remind-po="PO-1">Remind</button>');
  assert.equal(create, '<a class="btn btn-sm btn-next" href="#/purchase-orders/new?pr=PR-1">Create PO</a>');
  assert.match(UI.nextStep(""), />View</, "no verb from the page: View, never an empty cell");
  assert.match(UI.nextStep("<b>"), />&lt;b&gt;</);
  assert.doesNotMatch(remind + create, /btn-primary|btn-warn/);

  const column = UI.nextStepColumn();
  assert.deepEqual({ ...column }, { key: "actions", label: "Action", sort: false, type: "next", width: UI.COLUMN_WIDTHS.next });

  const css = rule(ui("css/standards.css"), ".btn.btn-next");
  assert.match(css, /min-inline-size: 64px/, "at least 64 px wide, so every button in the column lines up");
  const tint = Number(/color-mix\(in srgb, var\(--color-primary\) (\d+)%/.exec(css)[1]);
  assert.ok(tint >= 10 && tint <= 15, "a light 10-15% tint of the theme colour, never solid green");
  assert.match(css, /color: var\(--color-primary-text\)/);
  assert.doesNotMatch(css, /background: var\(--color-primary\)/);
});

test("work-list table: fixed widths by column type, Next step last with its heading, money with paise, a chip only to act", () => {
  const UI = kit();
  const html = UI.dataTable({ label: "Requisitions", worklist: true, open: true, columns: [
    { key: "no", label: "PR no.", type: "doc" }, { key: "item", label: "Item" }, { key: "qty", label: "Qty", type: "qty" },
    { key: "due", label: "Due", type: "date" }, { key: "status", label: "Status", type: "status" },
    { key: "value", label: "Value", type: "money" }, UI.nextStepColumn(),
  ], rows: [{ key: "PR-1", cells: { no: "PR-1", item: "Pump shaft", qty: "80 pcs", due: "2026-12-23",
    status: UI.statusChip("Waiting for approval", "waiting", { reason: "Above the ₹50,000 limit" }),
    value: UI.listMoney("13876.8"), actions: UI.nextStep("Remind") } }] });

  assert.match(html, /<table class="data-table suite-table is-worklist"/);
  const widths = [...html.matchAll(/<col(?: class="[^"]*")?(?: style="width:(\d+)px")?>/g)].map((m) => m[1] ? Number(m[1]) : null);
  const W = UI.COLUMN_WIDTHS;
  assert.deepEqual(widths, [W.doc, null, W.qty, W.date, W.status, W.money, W.next], "only the item column is flexible");
  assert.match(html, /<th scope="col" role="columnheader" data-column="actions" aria-label="Action"[^>]*>\s*Action\s*<\/th>/);
  assert.ok(html.indexOf('data-column="value"') < html.indexOf('data-column="actions"'), "money second to last, Next step last");
  assert.match(html, /data-column="qty"[^>]*class="num"/);
  assert.match(html, /data-value="2026-12-23">23 Dec<\/td>/, "a date this year without the year");
  assert.equal(UI.listDate("2027-01-04"), "4 Jan 2027");
  assert.match(html, /<span class="list-money" data-money-paise>₹13,876.80<\/span>/, "paise kept, never trimmed by the table");
  assert.match(UI.listMoney("500"), />₹500.00</);
  assert.match(html, /<span title="Above the ₹50,000 limit" class="pill pill-waiting pill-no-dot">Waiting for approval<\/span>/);
  assert.equal(UI.statusChip("Confirmed", "approved", { act: false }), '<span class="status-plain">Confirmed</span>', "a normal state is plain words");
  assert.match(UI.statusChip("Late", "rejected"), /pill-rejected/, "older callers keep their chip");

  const kitCss = ui("css/kit.css");
  assert.match(kitCss, /\.suite-table th:not\(\[aria-sort\]\) \.suite-sort i \{ display: none; \}/, "the sort arrow only on the sorted column");
  assert.doesNotMatch(kitCss, /flex-direction: row-reverse/, "the arrow is after the label on every column");
  const css = ui("css/standards.css");
  assert.match(css, /\.suite-table-scroll \.suite-table\.is-worklist \{ table-layout: fixed;/);
  assert.match(css, /\.suite-table\.is-worklist :is\(th, td\) \{ white-space: nowrap; overflow: hidden; text-overflow: ellipsis; overflow-wrap: normal; \}/);
  const { doc, qty, person, date, status, money, next } = W;
  assert.ok(doc + qty + person + date + status + money + next + 200 <= 1102, "the standard columns leave the item column 200 px at 1440, menu open");
  assert.match(css, /\.suite-table-scroll:has\(> \.suite-table\.is-worklist\) \{ overflow-x: auto; \}/, "over the budget: a bar, never a hidden Next step");
});

test("work-list rows show clipped text in full on hover, and sorting swaps the one arrow", () => {
  const UI = kit();
  const cell = (column, text, extra = {}) => ({ dataset: { column }, title: "", textContent: text, querySelector: () => null, ...extra });
  const item = cell("item", "  Pump   shaft and 3 more ");
  const tipped = cell("supplier", "Deccan", { querySelector: () => ({}) });
  const icons = [{ className: "ti ti-selector" }, { className: "ti ti-arrow-up" }];
  const head = { cellIndex: 0, getAttribute(name) { return this[name] ?? null; }, setAttribute(name, value) { this[name] = value; } };
  const sort = { closest: () => head, querySelector: () => icons[0], hasAttribute: () => false, dataset: { sort: "item" } };
  let click;
  const table = {
    classList: { contains: (name) => name === "is-worklist" },
    tBodies: [{ rows: [], append() {}, querySelectorAll: () => [] }],
    hasAttribute: () => false, addEventListener: (type, callback) => { if (type === "click") click = callback; },
    querySelector: () => null,
    querySelectorAll: (selector) => selector.startsWith("tbody td") ? [item, tipped] : selector === ".suite-sort i" ? icons : [],
  };
  const root = { querySelector: (selector) => selector === "[data-suite-table]" ? table : selector === "[data-table-empty]" ? {} : null,
    querySelectorAll: () => [], addEventListener() {} };
  UI.bindTable(root);
  assert.equal(item.title, "Pump shaft and 3 more");
  assert.equal(tipped.title, "", "a cell that has its own tooltip keeps it");

  click({ target: { closest: (selector) => selector === "[data-sort]" ? sort : null } });
  assert.equal(head["aria-sort"], "ascending");
  assert.deepEqual(icons.map((icon) => icon.className), ["ti ti-arrow-up", "ti ti-selector"]);
});

test("History: When, Who, What oldest first, and every system or Autopilot row carries the star", () => {
  const UI = kit();
  const DocTimeline = load("doc-timeline.js", "DocTimeline", { UI, escapeText });
  const html = DocTimeline.table([
    { at: "2026-12-01T04:30:00Z", who: "Neha Kulkarni", what: "Raised for production order PR-4711" },
    { at: "2026-12-01T04:31:00Z", automated: true, who: "Automated action", what: "Sent RFQ-2627-00066 to 3 suppliers", detail: "Quotes due 5 Dec" },
    { now: true, who: "Vikram Joshi", what: "Waiting for approval" },
  ], "Nothing yet", "PR-1");
  assert.match(html, /<thead><tr><th scope="col">When<\/th><th scope="col">Who<\/th><th scope="col">What<\/th><\/tr><\/thead>/);
  assert.match(html, /aria-label="History, oldest first"/);
  const rows = html.split("<tr").slice(2);
  assert.equal(rows.length, 3);
  assert.doesNotMatch(rows[0], /ap-star/, "a person's row has no star");
  assert.match(rows[1], /^ class="is-auto">/);
  assert.equal(rows[1].split(STAR).length, 2, "one star, never two");
  assert.match(rows[1], /href="#\/automated-report\?record=PR-1"/);
  assert.match(rows[1], /class="tl-detail">Quotes due 5 Dec/);
  assert.match(rows[2], /tl-when">Now</);
  assert.doesNotMatch(html, /ti-robot/);
  assert.equal(DocTimeline.table([], "Nothing yet"), UI.recordEmpty("Nothing yet"));
  assert.deepEqual({ ...DocTimeline.tab("/api/rfqs/RFQ-1/timeline") }, { key: "history", label: "History",
    html: '<div data-history="/api/rfqs/RFQ-1/timeline" data-history-empty="Nothing has happened yet." data-history-ref=""></div>' });
});

test("the Autopilot star is the one mark for the system: History, trail, message sender; drawn in the markup, not by CSS", () => {
  const UI = kit();
  assert.equal(UI.autopilotStar(), STAR);
  assert.match(UI.automatedAction("", "ProcureOS"), new RegExp(`^<span class="po-auto">${STAR}ProcureOS</span>$`));
  const trail = UI.purchaseTrail({ request: { done: true }, approved: { done: true, autopilot: true }, po: {} });
  assert.match(trail, new RegExp(`<span class="rec-chip is-auto">${STAR}Autopilot</span>`));
  assert.match(UI.purchaseTrail({ compact: true, request: { done: true }, po: {} }), /rec-train-compact/);
  for (const file of ["css/record-page.css", "css/requisition-detail.css", "css/standards.css"]) {
    assert.doesNotMatch(ui(file), /content: "(✦|\\2726)/, `${file} draws no second star`);
  }
  assert.doesNotMatch(ui("js/message-thread.js"), /<span class="po-auto">/, "the thread uses the shared mark");
  assert.doesNotMatch(ui("js/views/requisition-tabs.js"), /rq-auto/, "the requisition History uses the shared table");
});

test("record header: number, title, value and status once, at most five facts, the trail, one primary and More", () => {
  const UI = kit();
  const html = UI.recordHeader({ number: "PO-CKN-2627-00081", title: "Deccan Castings", value: UI.listMoney("15372"),
    status: UI.statusChip("Change asked", "waiting"),
    facts: [["Supplier", "Deccan"], ["Buyer", "Neha"], ["Due", "19 Dec"], ["Delivery to", "Chakan"], ["Terms", "30 days"], ["Extra", "x"], ["Empty", ""]],
    trail: UI.purchaseTrail({ compact: true, request: { done: true }, po: {} }),
    primary: UI.nextStep("Follow up"), more: ['<button type="button" class="btn">Resend</button>', '<button type="button" class="btn">Cancel</button>'] });
  assert.equal((html.match(/<h1/g) || []).length, 1);
  assert.equal((html.match(/PO-CKN-2627-00081/g) || []).length, 1, "the number once");
  assert.equal((html.match(/<dt>/g) || []).length, 5, "five facts, one line");
  assert.doesNotMatch(html, /Extra|Empty/);
  assert.equal((html.match(/btn-next/g) || []).length, 1, "one primary action");
  assert.match(html, /<details class="suite-overflow"><summary class="btn btn-sm">More[\s\S]*Resend[\s\S]*Cancel/);
  assert.ok(html.indexOf("rec-std-facts") < html.indexOf("rec-std-trail"), "the trail sits under the facts");
  const bare = UI.recordHeader({ number: "PR-1", title: "Pump shaft" });
  assert.doesNotMatch(bare, /rec-head-actions|<dl|rec-std-trail/, "no next step: no button, no empty rows");
});

test("Tracker tree: each step opens and closes as a button with aria-expanded; empty steps are left out", () => {
  const UI = kit();
  const html = UI.trackerTree({ summary: "1 PR → 1 PO", steps: [
    { key: "request", name: "Requisition", docs: [{ no: "PR-1", status: "Ordered", date: "2026-12-04", dateLabel: "needed by" }] },
    { key: "approval", name: "Approval", docs: [] },
    { key: "po", name: "Purchase orders", open: false, docs: [{ no: "PO-1", label: "Deccan", status: "Sent", current: true, href: "#/purchase-orders/PO-1" }] },
  ] });
  const buttons = [...html.matchAll(/<button type="button" class="trk-toggle" data-tree-toggle aria-expanded="(true|false)" aria-controls="([^"]+)">/g)];
  assert.deepEqual(buttons.map((m) => m[1]), ["true", "false"]);
  for (const [, open, id] of buttons) assert.match(html, new RegExp(`<ul class="trk-docs" id="${id}"${open === "true" ? ">" : " hidden>"}`));
  assert.doesNotMatch(html, /Approval/);
  assert.match(html, /needed by <time datetime="2026-12-04">4 Dec<\/time>/);
  assert.match(html, /<li class="trk-doc is-current" aria-current="true">/);

  const panel = { hidden: false };
  const button = { attrs: { "aria-expanded": "true" }, getAttribute(name) { return this.attrs[name]; },
    setAttribute(name, value) { this.attrs[name] = value; }, closest: () => ({ querySelector: () => panel }) };
  assert.equal(UI.toggleTree(button), false);
  assert.deepEqual([button.attrs["aria-expanded"], panel.hidden], ["false", true]);
  assert.equal(UI.toggleTree(button), true);
  assert.deepEqual([button.attrs["aria-expanded"], panel.hidden], ["true", false]);

  const clicks = [];
  kit({ document: { readyState: "loading", querySelector: () => null, addEventListener: (type, callback) => { if (type === "click") clicks.push(callback); } } });
  const toggled = { ...button, attrs: { "aria-expanded": "false" } };
  clicks.forEach((callback) => callback({ target: { closest: (selector) => selector === "button[data-tree-toggle]" ? toggled : null } }));
  assert.equal(toggled.attrs["aria-expanded"], "true", "the page-wide click handler opens a step anywhere it is drawn");
});

test("approvals: one inbox for every approver; each row has one Review or View, money in full with paise, no Approve on a row", () => {
  const plural = load("badges.js", "plural");
  const UI = kit({ plural });
  const DecisionsView = load("views/decisions.js", "DecisionsView", { UI, escapeText, plural, Auth: { can: () => true }, DashKit: {}, Router: { resolve: () => ({}) } });
  const rows = [
    { type: "requisition", type_label: "Requisition", ref: "PR-1", doc_no: "PR-1", what: "Pump shaft", requested_by: "Neha",
      value: "150000", due: "2026-12-23", waiting: 3, bulk: true, action: "Approve", why: "Above ₹1 L", rule: "REQ-02 v1", href: "#/decision/requisition/PR-1" },
    { type: "budget_change", type_label: "Budget change", ref: "12", doc_no: "Proposal 12", what: "Packing", requested_by: "Ravi",
      value: "1250000.5", due: "2026-12-20T10:00:00+05:30", waiting: 1, bulk: false, action: "Review", href: "#/decision/budget_change/12" },
  ];
  const ApprovalsInbox = load("views/approvals-inbox.js", "ApprovalsInbox", { UI, plural, escapeHtml, DecisionsView,
    ApprovalsFeed: { rows, tabs: [] } });
  const html = ApprovalsInbox.tableFor("all");
  const body = html.slice(html.indexOf("<tbody"));
  assert.match(html, /is-worklist/);
  for (const row of body.split("<tr").slice(1)) assert.equal((row.match(/btn-next/g) || []).length, 1, "one button per row");
  assert.deepEqual([...body.matchAll(/class="btn btn-sm btn-next"[^>]*>([^<]+)</g)].map((m) => m[1]), ["Review", "Review"]);
  assert.doesNotMatch(body, /btn-primary|btn-danger|>Approve<|>Reject</, "no decision on a row");
  assert.match(body, /₹1,50,000\.00/);
  assert.match(body, /₹12,50,000\.50/);
  assert.doesNotMatch([...html.matchAll(/data-money-paise>([^<]*)</g)].map((m) => m[1]).join(" "), /lakh|\d L\b/, "amounts are never shortened (the rule words are)");
  assert.match(body, /data-value="2026-12-20">20 Dec</, "a due date and time reads as the date");
  assert.match(body, /Budget change · Packing/, "the All tab names a type its number does not say");
  assert.doesNotMatch(html, /data-approve-selected|suite-select/, "no tick boxes on All");
  const requisitions = ApprovalsInbox.tableFor("requisition");
  assert.match(requisitions, /<button type="button" class="btn btn-sm" data-approve-selected disabled>Approve selected<\/button>/, "bulk only where every kind can be approved together, not primary");
  assert.match(html, /aria-label="Action"/);
  assert.deepEqual([...html.matchAll(/data-column="\w+" aria-label="([^"]*)"/g)].map((m) => m[1]),
    ["Document", "What", "Why with you", "Needed by", "Waiting (days)", "Value", "Action"]);
  assert.match(html, /title="Above ₹1 L · REQ-02 v1"/, "the rule in words, its code on hover only");
  assert.match(body, /<span title="3 working days">3<\/span>/, "waiting is a number of days");
  assert.doesNotMatch(body, /\+₹/, "no plus sign on an amount");

  const decided = DecisionsView.historyTable([{ kind: "request", id: 1, record: "PR-9", decision: "approved", decided_at: "2026-12-01T09:00:00Z",
    stage: "sourcing", next_owner: "Buyer" }]);
  assert.match(decided, /is-worklist/);
  assert.deepEqual([...decided.matchAll(/btn-next"[^>]*>([^<]+)</g)].map((m) => m[1]), ["View"]);
  assert.match(decided, /<span class="status-plain">Approved<\/span>/, "a decision taken is plain words, not a chip");
});

test("record header More menu: one row style with an icon; a destructive action sits last, in red; the approval step is Approval until done", () => {
  const UI = kit();
  const html = UI.recordHeader({ number: "PR-1", title: "Pump", status: UI.statusChip("Approved", "approved", { act: true }), more: [
    UI.moreItem("Cancel request", { id: "cancelReqBtn", icon: "circle-x", danger: true }),
    UI.moreItem("Download PDF", { id: "reqPdfBtn", icon: "file-download" }),
    UI.moreItem("Copy request", { id: "copyBtn", icon: "copy" }),
  ] });
  const ids = [...html.matchAll(/id="(\w+)"/g)].map((m) => m[1]);
  assert.deepEqual(ids, ["reqPdfBtn", "copyBtn", "cancelReqBtn"], "the red action is last, the others keep their order");
  assert.match(html, /<button type="button" class="btn btn-sm is-danger" id="cancelReqBtn"><i class="ti ti-circle-x" aria-hidden="true"><\/i>Cancel request<\/button>/);
  assert.match(html, /class="rec-std-status"><span class="pill pill-approved/, "the status is a pill in the header");
  const css = ui("css/standards.css");
  assert.match(css, /\.suite-overflow-body > \.is-danger \{ color: var\(--color-danger-text\); \}/);
  assert.doesNotMatch(rule(css, ".rec-std-title"), /font-code/, "one font in the header: the number is not monospace");
  const names = (approved) => [...UI.purchaseTrail({ compact: true, request: { done: true }, approved, po: {} })
    .matchAll(/rec-step-name"[^>]*>([^<]+)</g)].map((m) => m[1]);
  assert.deepEqual(names({ done: false, lines: ["Waiting for Vikram Joshi"] }), ["Request", "Approval", "PO"]);
  assert.deepEqual(names({ done: true }), ["Request", "Approved", "PO"]);
});
