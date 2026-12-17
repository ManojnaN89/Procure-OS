/**
 * Small shared pieces of the interface, used by every screen, built from the design system in DESIGN.md
 * (`ui/css/tokens.css` and `ui/css/kit.css`):
 *   UI.toast(text, kind, open)  a short message with an optional link or callback
 *   UI.confirmAction({title, message, confirmLabel, cancelLabel, danger})  resolves to true or false
 *   UI.actionToast({outcome, number, next, href, detail}) confirms an action and gives its destination
 *   UI.documentNumber(number, {href, location}) shows the number (no type word unless showType) with the series tooltip
 *   UI.documentText(text)      formats document numbers in a plain-text sentence as HTML
 *   UI.pageActions(primary, secondary) groups a page action and its overflow
 *   UI.pageHeader({title, context, actions, filters, fixed}) shows actions beside the heading and filters below it; fixed keeps the title when a menu tab opens the page
 *   UI.backLink(href, label)    "‹ Purchase orders" above a document's title
 *   UI.callout(kind, title, html)  a hold, an error or a tip explained in words (kind: info, warning, danger, success)
 *   UI.pill(text, tone)         a status pill (draft, waiting, done, blocked, info, ai)
 *   UI.kpi({label, value, sub, href})  one key figure, linking to the screen behind it
 *   UI.card({title, sub, body, actions, foot})  a bordered surface with a header
 *   UI.stageStrip({stages, note})  where a case is, one segment per stage
 *   UI.why({title, rule, rows, note})  the rule, its version and the numbers behind a calculated figure
 *   UI.aiCard({title, text, evidence, acceptId, dismissId})  one suggestion, never applied without a person
 *   UI.decisionBar({note, actions})  the one place a screen's decision lives
 *   UI.confirmInline(button, {question, onYes})  "Are you sure? Yes / Not yet" in place of a button, for approve, send, award
 *   UI.tracePanel({title, rows})  the side panel: where this record came from and what it made
 *   UI.tabs(id, tabs, active)   one page, several jobs: [{key, label, count, hot, html}]; an empty tab is left out
 *   UI.showTabOf(el)            opens the tab an element sits in (before scrolling to it)
 *   UI.label(key, fallback)     the company's own word for a thing (A3's labels), else the plain English one
 *   UI.ruleWords(raw)           a stored rule and version in words: "mrp v1" reads "MRP rule, version 1"
 *   UI.noAccess({what, error})  an access refusal in plain language and a way back
 *   UI.emptyState / UI.loadingState / UI.errorState  a screen with nothing, still loading, or broken
 *   UI.enhanceTables(root)      right-aligns columns of amounts and quantities, and labels cells for the phone layout
 *   Theme.init()                light by default, with a remembered dark choice
 *   ListSearch.attach(route)    a search box over a list page's table (called by the router)
 * Enterprise suite components
 *   UI.kpiStrip(items, label)   an array of UI.kpi options, rendered as one count strip
 *   UI.kpiRow(items, label)     linked dashboard tiles with spacing between them
 *   UI.statStrip(items, label)  a compact strip of related figures
 *   UI.wholeMoney(value)      whole rupees (paise only when non-zero) for a list or KPI; UI.money(value, true) for document amounts
 *   UI.compactMoney(value)    ₹1.33 L, ₹48.6 K, ₹2.4 Cr (up to two decimals); under ₹1,000 in full; compactMoneySpan adds the exact amount as a tooltip
 *   UI.displayText(value)     formats dates and INR already embedded in server text
 *   UI.dataTable({label, columns, rows, minWidth, select, open, empty, emptyActions})
 *     Columns: {key, label, numeric?, sort?, width?, type?}. Widths are pixels. One column can take the remaining space.
 *     type (doc, id, qty, date, month, count, gstin, person, route, status, money, next) gives the standard width; worklist: true is the
 *     work-list standard (fixed widths, no wrapping, "…" with the full text on hover). See ui/STANDARDS.md.
 *     Rows: {key, cells, values?, selectable?, selected?}.
 *     cells are escaped HTML by column key. values are raw sort keys, especially for money and dates.
 *     UI.tableText(text, className) keeps long text on one line with the original text in a tooltip.
 *     Alignment is by column type (UI.columnType, COLUMN_ALIGN): text left; date, month, status, count, GSTIN and Action
 *     centred; money and quantities right; header and cells alike. UI.supplierIdColumn() / supplierIdCell(id) put the
 *     Supplier ID first on a list of suppliers; UI.supplierName(name, id) shows the name with the ID on hover in a list of documents.
 *     select adds checkboxes. open supports row clicks. UI.recordButton(label, secondary) provides keyboard access.
 *   UI.bindTable(root, {onOpen, onSelection}) → {selected(), select(key), search(query), refresh()}
 *     root contains one dataTable. Callbacks get a row key and opener, or an array of checked keys.
 *   UI.bulkBar({actions})       selection count and caller-owned action buttons in one bar
 *   UI.statusChip(text, tone)   a text status from the shared status palette
 *   UI.filterSelect({label, name, options, value}), UI.periodSelect(options, value)
 *   UI.filterDateField({label, name, value, max}) displays a date as 1 Dec 2026.
 *   UI.bindFilters(form, {panel, read, onChange}) applies immediately and dims panel until async work settles.
 *     read defaults to FormData. Return null when invalid. onChange(values, {isCurrent}) ignores stale responses.
 *   UI.readFilterRange(form, {start, end, display}) validates dates and returns ISO values.
 *   UI.filterChips({label, items}) and UI.bindFilterChips(root, onChange) apply a new chip immediately.
 *   UI.listToolbar({chips, search, filters, extra}) puts additional filters in a disclosure.
 *   UI.bindSearch(input, onChange) waits 300 ms and returns {apply, sync, cancel}.
 *   UI.sidePanel({id, title, number, status, owner, amount, nextStep, facets, href, body, items, itemsLabel, insight, activity, footer, modal})
 *     With `groups` it is the grouped layout of every new panel: UI.sidePanel({id, title, subtitle, amount, amountNote, status, ai, groups: [{label, html}],
 *     change: {label, html, open}, form, novalidate, footer, modal}); build the groups with UI.panelRows, UI.panelValue and UI.panelChoices and the buttons with UI.panelButtons.
 *     UI.bindPanel(panel, {opener, onClose, focus}) mounts it and returns a close function. modal uses a native dialog.
 *     UI.closeOnLeave(close) closes a panel put on document.body when the page changes; returns what drops the listener.
 *     UI.openPreview(host, options, binding) opens a modal side panel and returns its element.
 *   UI.objectHeader({title, number, status, facets, actions})  document title and key facts.
 *     facets are [label, escaped HTML] pairs. status, actions, body and footer are escaped HTML.
 *   UI.timeline(items)         items: [{title, date?, detail?}], in the caller's order
 *   UI.historyTable(items)     the same items (plus who?) as the History table (When, Who, What), oldest first
 * Screen standards (ui/STANDARDS.md)
 *   UI.autopilotStar()          the ✦ for anything done by the system; UI.automatedAction(ref) carries it
 *   UI.nextStep(verb, {href, data, title}) and UI.nextStepColumn()  one soft button per row of a work list
 *   UI.statusChip(text, tone, {act, reason})  a chip only when someone must act, else plain text
 *   UI.listMoney(value), UI.listDate(value)  rupees with paise; "23 Dec" (the year only when not this year)
 *   UI.recordHeader({number, title, value, status, facts, trail, primary, more})  the record page header
 *   UI.trailCard({label, steps, status, action})  the trail of a record page, style A: circles, the one sentence, the one primary button
 *     UI.trailSteps(facts, {stopped, stop}) turns a page's steps into its states; UI.refreshTrailCard(card, html) redraws it in place
 *   UI.trackerTree({label, summary, steps})  the collapsible document chain; UI.toggleTree(button)
 *   UI.insight({title, summary, points, rows, details, recommendation})  short evidence with a figures table
 *   UI.stockInsight(record)    stock and demand figures recorded by the engine
 *   UI.formSection(title, body) and UI.formActions({primary, secondary})
 *   UI.bindTypeAhead(input, list, options)  searchable picker with option labels and supporting text
 *   UI.fieldError(input, message)  set or clear inline validation for an input, including aria-invalid
 *   UI.emptyState, UI.skeletonRows(rows, label), UI.toast, UI.tooltip(text)
 * Every table drawn into the page is enhanced, so new screens get it without doing anything.
 */
const UI = {
  dateFormatter: new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", year: "numeric" }),
  shortDateFormatter: new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short" }),
  dateTimeFormatter: new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata", day: "numeric", month: "short", year: "numeric", hour: "numeric", minute: "2-digit",
  }),
  monthFormatter: new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", month: "short", year: "numeric" }),
  wholeRupees: rupeeDigits,

  date(value, { short = false } = {}) {
    if (value === null || value === undefined || value === "") return "—";
    const date = new Date(value);
    const formatter = short ? this.shortDateFormatter : this.dateFormatter;
    return Number.isNaN(date.getTime()) ? "—" : formatter.format(date).replace(/\bSept\b/, "Sep");
  },

  dateTime(value, { zone = false } = {}) {
    if (value === null || value === undefined || value === "") return "—";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "—";
    return this.dateTimeFormatter.format(date).replace(/\bSept\b/, "Sep") + (zone ? " IST" : "");
  },

  quoteDeadline(cutoff, due) {
    const instant = new Date(cutoff || (due ? `${due}T23:59:00+05:30` : ""));
    if (Number.isNaN(instant.getTime())) return "—";
    const atMidnight = (instant.getTime() + 330 * 60_000) % 86_400_000 === 0;
    const lastMinute = atMidnight ? new Date(instant.getTime() - 1) : instant;
    const time = this.dateTimeFormatter.formatToParts(lastMinute);
    const part = (type) => time.find((entry) => entry.type === type)?.value;
    return `Quotes due by ${this.date(lastMinute)}, ${part("hour")}:${part("minute")} ${part("dayPeriod")} IST`;
  },

  month(value) {
    if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(value || "")) return "—";
    return this.monthFormatter.format(new Date(value + "-01")).replace(/\bSept\b/, "Sep");
  },

  person(reference, name = "", fallback = "—") {
    if (name) return name;
    const key = String(reference ?? "").trim();
    if (!key) return fallback;
    const me = typeof Auth === "undefined" ? null : Auth.me;
    if (me?.display_name && [me.id, me.user_id, me.org_code, me.user_code].some((id) => id != null && String(id) === key)) return me.display_name;
    if (/^(?:service|system)(?::|$)/i.test(key)) return "System";
    // Some older records carry a display name where imports carry an employee code.
    return (/\s/.test(key) && !/[:@]/.test(key)) || /^[A-Z][a-z]{2,}$/.test(key) ? key : fallback;
  },

  /** The automated actor reads "Autopilot" on every page: a record's history and trail, and the Autopilot log. The
   * server's older name for it, "Automated action", reads the same. */
  actorName(name) {
    return name === "Automated action" ? "Autopilot" : name;
  },

  /** True for the system's own names on a history or trail row. */
  isAutomatedActor(name) {
    return name === "Autopilot" || name === "Automated action";
  },

  /**
   * "Autopilot" for a record's history, with the Autopilot star: a link to the log entries for that record when
   * the person may read the log. `label` names a system sender another way (a message thread's "ProcureOS").
   */
  automatedAction(ref, label = this.actorName("Autopilot")) {
    const text = this.autopilotStar() + escapeHtml(label);
    return ref && Router.mayReadAutopilotLog()
      ? `<a class="po-auto" href="#/automated-report?record=${encodeURIComponent(ref)}" title="Open the Autopilot log for ${escapeHtml(ref)}">${text}</a>`
      : `<span class="po-auto">${text}</span>`;
  },

  /** Who did a step, as html: the Autopilot star for the system, else the person's name. */
  actorHtml(name) {
    return this.isAutomatedActor(name) ? this.automatedAction("") : escapeHtml(name || "");
  },

  actor(row) {
    if (row.actor_type === "user") return this.person(row.actor_id, row.actor_name, "User");
    return row.actor_name || ({ supplier: "Supplier", agent: "Assistant", model: "Assistant",
      service: "System", system: "System", rule: "System" })[row.actor_type] || "—";
  },

  money(value, paise = false) {
    return formatRupees(value, paise);
  },

  // Whole rupees, but paise are kept when the amount has them, so a list never disagrees with its record.
  wholeMoney(value) {
    return this.money(value, true).replace(/\.00$/, "");
  },

  /** Compact Indian units for cards, facts and table cells: ₹1 L, ₹1.33 L, ₹48.6 K, ₹2.4 Cr (up to two decimals, trailing
   * zeros dropped); under ₹1,000 the full amount. Money is a decimal string, never a float. `moneyCell` adds the exact
   * amount as a tooltip. */
  compactMoney(value) {
    const parts = /^([+-]?)(\d+)(?:\.(\d+))?$/.exec(String(value ?? "").trim());
    if (!parts) return "—";
    const [, sign, whole, fraction = ""] = parts;
    const paise = BigInt(whole) * 100n + BigInt(fraction.slice(0, 2).padEnd(2, "0")) + (fraction[2] >= "5" ? 1n : 0n);
    const minus = sign === "-" && paise ? "−" : "";
    if (paise < 100000n) return minus + this.wholeMoney(value).replace(/^−/, "");
    const units = [["Cr", 1000000000n], ["L", 10000000n], ["K", 100000n]];
    let pick = units.find(([, size]) => paise >= size);
    let scaled = (paise * 100n + pick[1] / 2n) / pick[1];  // hundredths of the unit, rounded half up
    const next = units[units.indexOf(pick) - 1];
    if (next && scaled * pick[1] >= next[1] * 100n) {  // 99.999 L is ₹1 Cr
      pick = next;
      scaled = (paise * 100n + pick[1] / 2n) / pick[1];
    }
    const text = `${scaled / 100n}.${String(scaled % 100n).padStart(2, "0")}`.replace(/\.?0+$/, "");
    return `${minus}₹${text} ${pick[0]}`;
  },

  /** The compact amount with the exact one in its tooltip. */
  compactMoneySpan(value) {
    return `<span title="${escapeHtml(this.money(value, true))}">${escapeHtml(this.compactMoney(value))}</span>`;
  },

  moneyCell(value) {
    const exact = this.wholeMoney(value);
    return exact === "—" ? "—" : `<span title="${escapeHtml(exact)}">${escapeHtml(this.compactMoney(value))}</span>`;
  },

  displayText(value) {
    return tidyMoney(value)
      .replace(/(?<![\w-])\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?(?![\w-])/g, (date) => this.date(date))
      .replace(/\b0([1-9]) (?=(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sept?|Oct|Nov|Dec) \d{4}\b)/g, "$1 ")
      .replace(/\bSept(?= \d{4}\b)/g, "Sep")
      .replace(/(?<![\w.-])([+-]?[\d,]+(?:\.\d+)?)\s+(NOS|PCS|OTH|KGS|KG|LTR|MTR)\b/gi,
        (_, quantity, unit) => this.quantity(quantity, unit))
      .replace(/(\bper\s+|\/)(NOS|PCS|OTH|KGS|KG|LTR|MTR)\b/gi, (_, prefix, unit) => prefix + this.unit(unit))
      .replace(/(\bline \d+ by )([\d,]+\.\d+)\b/gi, (_, prefix, quantity) => prefix + formatQty(quantity));
  },

  sentenceCase(value) {
    const text = String(value ?? "");
    const words = text.match(/[A-Za-z]+/g) || [];
    const titleCase = words.slice(1).filter((word) => /^[A-Z][a-z]/.test(word) && word !== "Autopilot").length;
    if (/^[a-z]/.test(text)) return text[0].toUpperCase() + text.slice(1);
    if (!titleCase || words.some((word) => /^[a-z]/.test(word) && !/^(?:a|an|and|as|at|by|for|from|in|of|on|or|the|to|with)$/.test(word))) return text;
    return text.replace(/[A-Za-z]+/g, (word, index) =>
      index && /^[A-Z][a-z]+$/.test(word) && word !== "Autopilot" ? word.toLowerCase() : word);
  },

  unit(value) {
    const code = String(value ?? "").trim().toUpperCase();
    return ({ NOS: "pcs", PCS: "pcs", OTH: "other", OTHER: "other", KGS: "kg", KG: "kg", LTR: "litre", LITRE: "litre", MTR: "m", M: "m" })[code] || code;
  },

  quantity(value, unit, decimals) {
    const qty = formatQty(value, unit, decimals ?? 4);
    return qty === "—" ? qty : [qty, this.unit(unit)].filter(Boolean).join(" ");
  },

  nameAndCode(name, code, fallback = "—") {
    const label = name && name !== code ? name : "";
    return escapeHtml(label || code || fallback) + (label && code ? this.tableText(code, "cell-muted") : "");
  },

  coverageBar(parts, label) {
    const available = parts.filter(({ value }) => Number(value) > 0);
    if (!available.length) return this.recordEmpty("No data yet");
    const colors = { done: "var(--color-success)", waiting: "var(--color-warning)", info: "var(--color-info)" };
    return `<div role="img" aria-label="${escapeHtml(label)}" style="display:flex;overflow:hidden;border-radius:999px;height:.5rem;background:var(--color-border)">
      ${available.map(({ value, tone }) => `<span style="flex:${Number(value)};background:${colors[tone]}"></span>`).join("")}
    </div>`;
  },

  downloadRows(filename, headings, rows) {
    const cell = (value) => {
      const raw = String(value ?? "");
      const safe = /^[\s]*[=+@-]/.test(raw) ? "'" + raw : raw;
      return '"' + safe.replaceAll('"', '""') + '"';
    };
    const contents = [headings, ...rows].map((row) => row.map(cell).join(",")).join("\r\n");
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([contents], { type: "text/csv;charset=utf-8" }));
    link.download = filename;
    link.click();
    URL.revokeObjectURL(link.href);
  },

  documents: {
    SC: ["Stock check", "clipboard-check"], REQ: ["Request", "file-text"],
    PO: ["Purchase order", "file-invoice"], RFQ: ["RFQ", "messages"],
    GRN: ["Goods receipt", "package"], SRN: ["Service receipt", "clipboard-check"],
    URN: ["Unordered receipt", "package"], PI: ["Invoice", "receipt"], INV: ["Invoice", "receipt"],
    PR: ["Request", "file-text"], PYR: ["Payment run", "credit-card"], PAY: ["Payment", "credit-card"],
    MR: ["Material request", "list-details"], MO: ["Production order", "building-factory-2"], PRO: ["Production order", "building-factory-2"],
    MRP: ["MRP run", "sitemap"],
    RTV: ["Return to supplier", "arrow-back-up"], RTN: ["Supplier return", "arrow-back-up"],
    RCL: ["Recovery claim", "receipt-refund"], CNT: ["Contract", "file-certificate"], FB: ["Forward buy", "calendar-dollar"],
    HOLD: ["Stock hold", "package"], JOB: ["Background job", "clock"],
  },

  /** A link to one record's own page ("#/requisitions/REQ-..."), not to a list: rows open these as full pages. */
  recordPage(href) {
    const path = String(href || "").split("?")[0];
    return /^#\/[\w-]+(?:\/[\w-]+)*\/[A-Z][A-Z0-9]*-[A-Z0-9-]*\d[A-Z0-9-]*$/.test(path) ? href : "";
  },

  /** A page's own stylesheets, added once (the record pages bring css/record-page.css and their own). */
  loadStyles(...hrefs) {
    for (const href of hrefs) {
      if (document.querySelector(`link[href="${href}"]`)) continue;
      const sheet = document.createElement("link");
      sheet.rel = "stylesheet";
      sheet.href = href;
      document.head.append(sheet);
    }
  },

  /**
   * The trail of a full record page (css/record-page.css): one circle per step, done ticked, the current one ringed.
   * Each step is { name, href, done, skipped, who: [[label, tone]], lines: [html] }; `now` is the current step's index (-1 for
   * none). Names and chips are escaped here; `lines` are HTML the page has already escaped.
   */
  recordTrail({ title, sub = "", label, steps, now, compact = false, plain = false }) {
    const esc = escapeHtml;
    const items = steps.map((step, index) => {
      const state = step.skipped ? "skipped" : step.done ? "done" : index === now ? "now" : "todo";
      const part = Boolean(step.part) && state !== "done"; // a finished step is ticked, never half-filled
      const name = step.href ? `<a class="rec-step-name" href="${esc(step.href)}">${esc(step.name)}</a>`
        : `<span class="rec-step-name">${esc(step.name)}</span>`;
      const who = (step.who || []).filter(([chip]) => chip).map(([chip, tone]) =>
        `<span class="rec-chip${tone ? ` is-${tone}` : ""}">${tone === "auto" ? this.autopilotStar() : ""}${esc(chip)}</span>`).join("");
      const lines = (step.lines || []).filter(Boolean).join(compact ? " · " : "<br>");
      return `<li class="is-${state}${step.bad ? " is-bad" : ""}${part ? " is-part" : ""}"${step.title ? ` title="${esc(step.title)}"` : ""}${state === "now" ? ' aria-current="step"' : ""}>
        <span class="rec-step-mark" aria-hidden="true">${state === "skipped" ? "–" : step.bad && !(plain && part) ? "!" : state === "done" ? "✓" : plain ? "" : compact ? "○" : index + 1}</span>
        ${name}${state === "skipped" ? '<span class="rec-step-lines">Not needed</span>'
          : `<span class="sr-only"> (${state === "done" ? "done" : part ? "partly done" : state === "now" ? "now" : "to come"})</span>`}${who}
        ${lines ? `<span class="rec-step-lines">${lines}</span>` : ""}
      </li>`;
    }).join("");
    return `${!title ? "" : `<div class="card-head"><h2 class="card-title">${esc(title)}</h2>${sub ? `<span class="card-sub">${esc(sub)}</span>` : ""}</div>`}
      <ol class="rec-train${compact ? " rec-train-compact" : ""}${plain ? " rec-train-plain" : ""}" style="--rec-steps: ${steps.length}" aria-label="${esc(label)}">${items}</ol>`;
  },

  /**
   * The trail of a buying record, one shape on every screen: Request, Approved, RFQ, PO, Goods received, Invoice, Paid.
   * `facts` has one entry per step; leave a step out (null or undefined) when it does not apply, e.g. no `rfq` for a
   * contract buy, and it is not drawn. An entry is { done, href, by, autopilot, lines, part, bad, title }: `autopilot` makes the
   * Approved step say "Autopilot", else `by` is the person. The approval step is "Approval" until it is done, then
   * "Approved". The first step not done is the current one (none when `stopped`).
   * `compact` draws it as the one-line trail under a record header (`UI.recordHeader`).
   */
  purchaseTrail({ label = "Progress", stopped = false, compact = false, ...facts }) {
    const NAMES = { request: "Request", approved: "Approved", rfq: "RFQ", po: "PO", goods: "Goods received", invoice: "Invoice", paid: "Paid" };
    const steps = Object.entries(NAMES).filter(([key]) => facts[key]).map(([key, name]) => {
      const { done = false, href, by, autopilot, lines = [], part = false, bad = false, title } = facts[key];
      const who = key === "approved" ? [[autopilot ? this.actorName("Autopilot") : by, autopilot ? "auto" : ""]] : [];
      return { name: key === "approved" && !done ? "Approval" : name, href, done, part, bad, who, lines, title };
    });
    const now = stopped ? -1 : steps.findIndex((step) => !step.done);
    return this.recordTrail({ label, steps, now, plain: true, compact });
  },

  /**
   * The trail of a record, style A (design system section 5): a card with one circle per step and, under a hairline,
   * the one status sentence with the record's one primary button at its end. A step is { name, state, lines, href, title }
   * where `state` is done, now, part, late (red "!"), stop (red "✕") or todo, and a line is html or { text, tone: "red"|"amount", title }.
   * `status` is html the page has escaped; `action` is the primary button (and the code field beside it) or "". With
   * neither, the card has no status line.
   */
  trailCard({ label, steps, status = "", action = "" }) {
    const esc = escapeHtml;
    const drawn = steps.filter(Boolean);
    const items = drawn.map((step) => {
      const state = step.state || "todo";
      const mark = { late: "!", stop: "✕" }[state] || "";
      const lines = (step.lines || []).filter(Boolean).map((line) => {
        const { text, tone = "", title = "" } = typeof line === "string" ? { text: line } : line;
        return `<span${tone ? ` class="is-${tone}"` : ""}${title ? ` title="${esc(title)}"` : ""}>${text}</span>`;
      }).join("");
      const name = step.href ? `<a class="rec-step-name" href="${esc(step.href)}">${esc(step.name)}</a>` : `<span class="rec-step-name">${esc(step.name)}</span>`;
      const spoken = { done: "done", now: "now", part: "partly done", late: "late", stop: "stopped", todo: "to come" }[state];
      return `<li class="is-${state}"${["now", "late", "part"].includes(state) ? ' aria-current="step"' : ""}${step.title ? ` title="${esc(step.title)}"` : ""}>
        <span class="rec-step-mark" aria-hidden="true">${mark}</span>${name}<span class="sr-only"> (${spoken})</span>${lines ? `<span class="rec-step-lines">${lines}</span>` : ""}</li>`;
    }).join("");
    return `<section class="card fin-trail-card"><ol class="rec-train rec-train-plain" style="--rec-steps: ${drawn.length}" aria-label="${esc(label)}">${items}</ol>${
      status || action ? `<div class="fin-status-line"><p>${status}</p>${action}</div>` : ""}</section>`;
  },

  /**
   * The sentence of a status line: parts are plain text, or { b } (the state, 600), { red } (lateness, a problem) or
   * { with } (who has it, muted). Joined with " · "; all escaped here.
   */
  statusLine(parts) {
    const esc = escapeHtml;
    return parts.filter(Boolean).map((part) => typeof part === "string" ? esc(part)
      : part.b ? `<b>${esc(part.b)}</b>` : part.red ? `<span class="is-red">${esc(part.red)}</span>`
      : `<span class="is-with">${esc(part.with)}</span>`).join(" · ");
  },

  /**
   * The card steps of a record's trail from its facts. A fact is { name, done, part, bad, now, href, title, lines }: a step
   * that is `bad` is red ("!"), else done, else `part` (half filled), else the current one (`now`, or the first not done),
   * else to come. A line is html or { text, tone }. `stopped` marks the bad step "✕" instead and none is current. `stop`
   * ({ name, lines, title }) ends a case that stopped (cancelled, rejected): the steps after the last done one are left
   * out and the outcome is the red "✕" step.
   */
  trailSteps(facts, { stopped = false, stop = null } = {}) {
    const list = facts.filter(Boolean);
    const marked = list.findIndex((step) => step.now);
    const now = stopped || stop ? -1 : marked >= 0 ? marked : list.findIndex((step) => !step.done);
    const drawn = list.map((step, at) => ({
      name: step.name, href: step.href, title: step.title, lines: step.lines,
      state: step.bad ? (stopped || stop ? "stop" : "late") : step.done ? "done" : step.part ? "part" : at === now ? "now" : "todo",
    }));
    if (!stop) return drawn;
    const last = list.map((step) => Boolean(step.done)).lastIndexOf(true);
    return [...drawn.slice(0, last + 1), { name: stop.name, lines: stop.lines, title: stop.title, state: "stop" }];
  },

  /**
   * Draws a changed trail card into one already on the page: its steps and its sentence, not its button, so a button the
   * page has wired keeps its handlers. `html` is a fresh `trailCard`; a card without the other's parts is left alone.
   */
  refreshTrailCard(card, html) {
    const fresh = document.createElement("div");
    fresh.innerHTML = html;
    for (const part of ["ol.rec-train", ".fin-status-line > p"]) {
      const from = fresh.querySelector(part);
      const into = card.querySelector(part);
      if (from && into) into.replaceWith(from);
    }
  },

  /** One small figure card of a record page: label, value (HTML) and a quiet line (HTML). */
  recordFigure(label, value, sub, tone = "") {
    return `<div class="card rec-fig${tone ? ` is-${tone}` : ""}"><div class="rec-fig-label">${escapeHtml(label)}</div>
      <div class="rec-fig-value">${value}</div><div class="rec-fig-sub">${sub}</div></div>`;
  },

  documentPattern() {
    return new RegExp(`\\b(?:${Object.keys(this.documents).join("|")})-(?:[A-Z0-9]+-)*[A-Z0-9]*\\d[A-Z0-9]*(?:-[A-Z0-9]+)*\\b`, "g");
  },

  documentInfo(value, location) {
    const no = String(value ?? "").trim();
    const match = no.match(this.documentPattern())?.[0];
    if (match !== no) return null;
    const [prefix, ...parts] = no.split("-");
    const [defaultType, defaultIcon] = this.documents[prefix];
    const fyAt = parts.findIndex((part, index) => {
      if (index >= parts.length - 1 || !/^\d{4}$/.test(part)) return false;
      return Number(part.slice(2)) === (Number(part.slice(0, 2)) + 1) % 100;
    });
    const loc = fyAt > 0 ? parts[fyAt - 1] : "";
    const known = loc && [...(this.placeNames || [])].find(([code]) => code.split("-").at(-1) === loc)?.[1];
    const place = location || known;
    const fy = fyAt >= 0 ? parts[fyAt] : "";
    const legacyRun = prefix === "PR" && /^PR-\d{4}-\d+$/.test(no);
    const type = legacyRun ? "Payment run" : prefix === "PR" && !fy ? "ERP purchase requisition" : defaultType;
    const icon = legacyRun ? this.documents.PYR[1] : defaultIcon;
    const title = [loc && `${loc} = ${place || "Location code"}`, fy && `${fy} = FY 20${fy.slice(0, 2)}-${fy.slice(2)}`].filter(Boolean).join(" · ");
    return { no, type, icon, title };
  },

  documentNumber(number, { href = "", location, showType = false, stacked = false } = {}) {
    const doc = this.documentInfo(number, location);
    const linked = typeof href === "string" && href.startsWith("#/");
    if (!doc) return linked ? `<a href="${escapeHtml(href)}">${escapeHtml(number)}</a>` : escapeHtml(number);
    const tag = linked ? "a" : "span";
    const icon = `<i class="ti ti-${doc.icon}" aria-hidden="true"></i>`;
    // "RFQ-2627-00002" already says RFQ: the kind is not written in front of a number that starts with it
    const said = doc.no.toUpperCase().startsWith(doc.type.toUpperCase() + "-");
    const type = showType && !said ? `<span class="document-type">${doc.type}</span> ` : "";
    const series = `<span class="doc-no">${escapeHtml(doc.no)}</span>`;
    return `<${tag} class="document-number${stacked ? " document-label" : ""}"${linked ? ` href="${escapeHtml(href)}"` : ""} title="${escapeHtml(doc.title || doc.type)}">` +
      icon + (stacked ? `<span>${type}${series}</span>` : type + series) + `</${tag}>`;
  },

  estimateSource(value) {
    return value === "average_paid" ? "Average paid, last 12 months" : value;
  },

  documentText(value) {
    const text = this.displayText(value);
    let html = "";
    let end = 0;
    for (const match of text.matchAll(this.documentPattern())) {
      const before = text.slice(end, match.index);
      html += escapeHtml(before) + this.documentNumber(match[0]);
      end = match.index + match[0].length;
    }
    return html + escapeHtml(text.slice(end));
  },

  enhanceDocuments(root) {
    if (!root) return;
    const pattern = this.documentPattern();
    root.querySelectorAll(".doc-no, .suite-cell-text, td, dd, h1, h2, a[href^='#/']").forEach((element) => {
      if (element.childElementCount || element.closest(".document-number, .suite-record-name, .suite-record-context") || element.dataset.rawDocument) return;
      const number = element.textContent.trim();
      if (!number.match(pattern)) return;
      element.dataset.rawDocument = number;
      element.innerHTML = this.documentText(number);
      const doc = this.documentInfo(number);
      if (doc) element.title = doc.title || doc.type;
    });
  },

  placeName(code, name) {
    return name || this.placeNames?.get(code) || code || "";
  },

  placeText(code, name) {
    return `<span${code && !name ? ` data-place-code="${escapeHtml(code)}"` : ""}>${escapeHtml(this.placeName(code, name))}</span>`;
  },

  setPlaces(rows) {
    this.placeNames = new Map(rows.map(({ code, name }) => [code, name]));
    document.querySelectorAll("[data-place-code]").forEach((label) => {
      label.textContent = this.placeName(label.dataset.placeCode);
    });
  },

  async readWithin(request, milliseconds = 8000) {
    let timer;
    const deadline = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error("The request timed out")), milliseconds);
    });
    try {
      return await Promise.race([request, deadline]);
    } finally {
      clearTimeout(timer);
    }
  },

  info(text) {
    const description = escapeHtml(text);
    return `<span class="card-info" role="img" tabindex="0" title="${description}" aria-label="${description}"><i class="ti ti-info-circle" aria-hidden="true"></i></span>`;
  },

  toast(message, kind = "info", open = null) {
    let host = document.getElementById("toastHost");
    if (!host) {
      host = document.createElement("div");
      host.id = "toastHost";
      host.className = "toast-host";
      host.setAttribute("aria-live", "polite");
      document.body.appendChild(host);
    }
    // A modal dialog owns the top layer, including the feedback for decisions made in it.
    const surface = [...document.querySelectorAll("dialog[open]")].at(-1) || document.body;
    if (host.parentElement !== surface) surface.appendChild(host);
    const href = typeof open === "string" && open.startsWith("#/") ? open : "";
    const callback = typeof open === "function" ? open : null;
    const el = document.createElement(href ? "a" : callback ? "button" : "div");
    el.className = `toast toast-${kind}`;
    const icon = { success: "circle-check", error: "alert-circle", danger: "alert-circle" }[kind] || "info-circle";
    el.innerHTML = `<i class="ti ti-${icon} toast-icon" aria-hidden="true"></i><span>${this.documentText(message)}</span>` +
      (href || callback ? '<span class="toast-open">Open <i class="ti ti-arrow-right" aria-hidden="true"></i></span>' : "");
    if (href) el.href = href;
    if (callback) el.type = "button";
    if (href || callback) el.addEventListener("click", () => { el.remove(); callback?.(); });
    host.appendChild(el);
    const dismiss = () => { if (document.activeElement !== el && !el.matches(":hover")) el.remove(); };
    setTimeout(dismiss, open ? 10000 : 4500);
    el.addEventListener("blur", () => setTimeout(dismiss, 4500));
    el.addEventListener("mouseleave", () => setTimeout(dismiss, 4500));
  },

  moveToasts(panel) {
    const host = panel.querySelector("#toastHost");
    if (host) document.body.appendChild(host);
  },

  confirmAction({ title, message = "", links = [], confirmLabel = "Confirm", cancelLabel = "Cancel", danger = false }) {
    if (document.querySelector(".suite-confirm[open]")) return Promise.resolve(false);
    const opener = document.activeElement;
    const dialog = document.createElement("dialog");
    dialog.className = "suite-confirm";
    dialog.setAttribute("aria-labelledby", "suite-confirm-title");
    if (message) dialog.setAttribute("aria-describedby", "suite-confirm-message");
    const records = links.filter(({ href }) => href.startsWith("#/")).map(({ href, label, detail }) =>
      `<li><a href="${escapeHtml(href)}">${escapeHtml(label)}</a>${detail ? ` · ${escapeHtml(detail)}` : ""}</li>`);
    dialog.innerHTML = `<div class="suite-confirm-body">
      <h2 id="suite-confirm-title">${escapeHtml(title)}</h2>
      ${message ? `<p id="suite-confirm-message">${this.documentText(message)}</p>` : ""}
      ${records.length ? `<ul class="u-list">${records.join("")}</ul>` : ""}
      <div class="btn-row suite-confirm-actions">
        <button type="button" class="btn" autofocus>${escapeHtml(cancelLabel)}</button>
        <button type="button" class="btn ${danger ? "btn-danger" : "btn-primary"}">${escapeHtml(confirmLabel)}</button>
      </div></div>`;
    const [cancel, confirm] = dialog.querySelectorAll("button");
    const recordLinks = [...dialog.querySelectorAll("a")];
    return new Promise((resolve) => {
      const finish = (accepted) => {
        if (!dialog.isConnected) return;
        this.moveToasts(dialog);
        if (dialog.open) dialog.close();
        dialog.remove();
        if (opener?.isConnected) opener.focus({ preventScroll: true });
        resolve(accepted);
      };
      cancel.onclick = () => finish(false);
      confirm.onclick = () => finish(true);
      recordLinks.forEach((link) => link.addEventListener("click", (event) => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        const href = link.hash;
        finish(false);
        window.location.hash = href;
      }));
      dialog.addEventListener("close", () => finish(false));
      dialog.addEventListener("cancel", (event) => { event.preventDefault(); finish(false); });
      dialog.addEventListener("keydown", (event) => {
        if (!["Escape", "Enter", "Tab"].includes(event.key)) return;
        if (event.key === "Enter" && event.target.matches("a")) return;
        event.preventDefault();
        event.stopPropagation();
        if (event.key === "Tab") {
          const focusable = [...recordLinks, cancel, confirm];
          const offset = event.shiftKey ? -1 : 1;
          const index = focusable.indexOf(event.target);
          focusable[(index + offset + focusable.length) % focusable.length].focus();
        } else if (!event.repeat) finish(event.key === "Enter");
      });
      let pressedOutside = false;
      dialog.addEventListener("pointerdown", (event) => { pressedOutside = event.target === dialog; });
      dialog.addEventListener("click", (event) => {
        event.stopPropagation();
        if (pressedOutside && event.target === dialog) finish(false);
        pressedOutside = false;
      });
      document.body.append(dialog);
      dialog.showModal();
    });
  },

  actionToast({ outcome, number, next, href, detail, kind = "success" }) {
    const destination = [next?.message, next?.next_owner && UI.withWho(next.next_owner, { lower: true })].filter(Boolean).join(" ");
    const documents = Array.isArray(next?.documents) ? next.documents.map((doc) => doc.no).filter(Boolean).join(", ") : "";
    const lead = [number, outcome].filter(Boolean).join(" ");
    this.toast([lead, detail, destination, documents].filter(Boolean).join(" · "),
      kind, href || next?.href);
  },

  pageActions(primary, secondary = "") {
    const actions = Array.isArray(secondary) ? secondary.filter(Boolean) : secondary ? [secondary] : [];
    if (!primary && !actions.length) return "";
    return `<div class="page-actions">${actions.length > 2 ? this.overflowActions(actions.join("")) : actions.join("")}${primary || ""}</div>`;
  },

  pageHeader({ title, context = "", actions = "", filters = "", fixed = false }) {
    return `<header class="page-header page-header-row suite-page-header">
      <div>${context ? `<div class="page-context">${escapeHtml(this.displayText(context))}</div>` : ""}
      <h1${fixed ? " data-fixed-title" : ""}>${escapeHtml(this.sentenceCase(title))}</h1></div>${actions}</header>
      ${filters ? `<div class="page-filter-slot">${filters}</div>` : ""}`;
  },

  enhancePageActions(root) {
    root?.querySelectorAll(".page-header .page-actions").forEach((bar) => {
      for (const link of bar.querySelectorAll("a[href]:not(.btn)")) {
        link.classList.remove("dash-text-link");
        link.classList.add("btn", "btn-sm");
      }
      const actions = [...bar.children];
      const order = (action) => action.matches(".btn-primary") ? 2 : Number(action.matches("[data-export]"));
      const sorted = [...actions].sort((a, b) => order(a) - order(b));
      if (sorted.some((action, index) => action !== actions[index])) bar.append(...sorted);
    });
  },

  enhanceListToolbars(root) {
    root?.querySelectorAll(".card > .card-head + .suite-list-tools").forEach((tools) => {
      const heading = tools.previousElementSibling;
      if (heading.querySelector(".card-title")) heading.append(tools);
    });
  },

  overflowActions(actions, label = "More") {
    return `<details class="suite-overflow"><summary class="btn btn-sm">${escapeHtml(label)}
      <i class="ti ti-chevron-down" aria-hidden="true"></i></summary>
      <div class="suite-overflow-body">${actions}</div></details>`;
  },

  uploadProgress(files, { inputs = [], buttons = [] } = {}) {
    const names = files.map((file) => file.name).join(", ");
    if (!names) return () => {};
    const controls = [...new Set([...inputs, ...buttons])].filter(Boolean);
    const saved = controls.map((control) => [control, control.disabled, control.getAttribute("aria-busy")]);
    controls.forEach((control) => {
      control.disabled = true;
      control.setAttribute("aria-busy", "true");
    });
    const labels = buttons.filter(Boolean).map((button) => [button, button.innerHTML, button.classList.contains("loading")]);
    labels.forEach(([button]) => { button.classList.add("loading"); button.textContent = "Uploading…"; });
    const zones = [...new Set(inputs.filter(Boolean).map((input) => input.closest("label") || input.parentElement))].filter(Boolean);
    const indicators = zones.map((zone) => {
      const status = document.createElement("span");
      status.className = "loading upload-status";
      status.setAttribute("role", "status");
      status.textContent = `Uploading and checking ${names}…`;
      zone.append(status);
      return status;
    });
    return () => {
      indicators.forEach((status) => status.remove());
      labels.forEach(([button, html, loading]) => { button.classList.toggle("loading", loading); button.innerHTML = html; });
      saved.forEach(([control, disabled, busy]) => {
        control.disabled = disabled;
        if (busy === null) control.removeAttribute("aria-busy");
        else control.setAttribute("aria-busy", busy);
      });
    };
  },

  backLink(href, label) {
    return `<a class="back-link" href="${escapeHtml(href)}"><i class="ti ti-chevron-left" aria-hidden="true"></i>${escapeHtml(label)}</a>`;
  },

  CALLOUT_ICONS: { info: "ti-info-circle", warning: "ti-alert-triangle", danger: "ti-alert-octagon", success: "ti-circle-check" },

  /** `html` is markup the caller has already escaped. */
  callout(kind, title, html) {
    return `<div class="callout callout-${kind}" role="${kind === "danger" ? "alert" : "note"}"><i class="ti ${this.CALLOUT_ICONS[kind] || this.CALLOUT_ICONS.info}" aria-hidden="true"></i>
      <div>${title ? `<div class="callout-title">${escapeHtml(title)}</div>` : ""}${html || ""}</div></div>`;
  },

  /** One plain line when Autopilot is off or in trial, so waiting items are explained; nothing when it is on. */
  autopilotNote(mode) {
    const words = {
      off: ["Autopilot is off", "New demand is recorded and waits. It is planned when Autopilot is switched on."],
      trial: ["Autopilot is in trial", "It decides nothing yet, so a person acts on each item."],
    }[mode];
    return words ? `<div class="u-mb-3" data-autopilot-note="${escapeHtml(mode)}">${this.callout("warning", words[0], escapeHtml(words[1]))}</div>` : "";
  },

  // ---------------------------------------------------------------- the design system's pieces

  /** A status pill. `tone` is one of draft, waiting, done, blocked, info, ai, muted; the word is always shown. */
  pill(text, tone = "draft", { dot = true } = {}) {
    const cls = tone ? `pill pill-${tone}` : "pill";
    return `<span class="${cls}${dot ? "" : " pill-no-dot"}">${escapeHtml(text)}</span>`;
  },

  /** One key figure: what it counts, the number, and a quiet line under it. */
  kpi({ label, value, sub = "", href = "", tone = "", delta = "", deltaHref = "", title = "" }) {
    const esc = escapeHtml;
    const separateLink = delta && deltaHref;
    const tag = href && !separateLink ? "a" : "div";
    const attrs = tag === "a" ? ` href="${esc(href)}"` : "";
    const classes = /^(?:teal|amber|blue|red|violet|primary|success|warning|info|danger|ai)$/.test(tone) ? ` is-${tone}` : "";
    const main = `<div class="kpi-label">${esc(this.sentenceCase(label))}</div>
      <div class="kpi-value">${esc(this.displayText(value))}</div>`;
    const formattedDelta = esc(this.displayText(delta));
    const link = separateLink ? `<a class="kpi-delta" href="${esc(deltaHref)}">${formattedDelta}</a>` : formattedDelta;
    const supporting = [esc(this.displayText(sub)), link].filter(Boolean).join(" · ");
    return `<${tag} class="kpi${classes}"${attrs}${title ? ` title="${esc(title)}"` : ""}>
      ${href && separateLink ? `<a class="kpi-main" href="${esc(href)}">${main}</a>` : main}
      <div class="kpi-sub">${supporting}</div>
    </${tag}>`;
  },

  kpiStrip(items, label = "Key figures") {
    return `<section class="suite-kpi-strip" aria-label="${escapeHtml(label)}">${items.map((item) => this.kpi(item)).join("")}</section>`;
  },

  kpiRow(items, label = "Work queues") {
    return `<section class="suite-kpi-row" aria-label="${escapeHtml(label)}">${items.map((item) =>
      typeof item === "string" ? item : this.kpi(item)).join("")}</section>`;
  },

  statStrip(items, label = "Key figures") {
    const amount = (value) => escapeHtml(label === "Invoice amounts" ? value : tidyMoney(value));
    return `<dl class="suite-stat-strip" aria-label="${escapeHtml(label)}">${items.map((item) =>
      `<div><dt>${escapeHtml(item.label)}</dt><dd>${amount(item.value ?? "—")}</dd></div>`).join("")}</dl>`;
  },

  /**
   * A status in a list or header. A coloured chip only when someone must act (`act`, the default for older callers);
   * a normal state ("Confirmed", "Received") is plain muted text. `reason` is the short note shown on hover.
   */
  statusChip(text, tone = "draft", { act = true, reason = "" } = {}) {
    const tones = ["draft", "waiting", "approved", "sent", "received", "held", "paid", "rejected"];
    const status = { done: "approved", blocked: "rejected", info: "sent" }[tone] || tone;
    const tip = reason ? ` title="${escapeHtml(reason)}"` : "";
    if (!act) return `<span class="status-plain"${tip}>${escapeHtml(text)}</span>`;
    const chip = this.pill(text, tones.includes(status) ? status : "draft", { dot: false });
    return tip ? chip.replace("<span ", `<span${tip} `) : chip;
  },

  // ---------------------------------------------------------------- the screen standards (ui/STANDARDS.md)

  /** The Autopilot star: the one mark for "done by the system", on every screen. Never a robot icon. */
  AUTOPILOT_STAR: "\u2726",

  autopilotStar() {
    return `<span class="ap-star" aria-hidden="true">${this.AUTOPILOT_STAR}</span>`;
  },

  /**
   * Column widths of a table by what the column holds (`type` on a `dataTable` column, or worked out from its key and
   * label); the name column takes the rest. Design system section 3: doc, qty, person, date, status, money and next add up
   * to 864 px, so the name column keeps 164 px in the 1,030 px card at 1366 with the menu open and 238 px at 1440. The row
   * action button (`btn-next`) is 28 px high and 64 px wide (a longer verb such as "Follow up" grows it a little; the Action
   * column is 96 so every button stays inside). Below 1,400 px a column of real people (requester, owner, raised by) hides
   * (owner, 11 Dec) and its name goes on the hover of the item. A supplier is not a person: type `supplier` is a text column
   * that never hides; a column typed `person` whose label says supplier is read as one.
   * `id` is a supplier ID (SUP-001), `gstin` a GSTIN, `count` a number of lines or items, `month` "Nov 2026".
   */
  COLUMN_WIDTHS: { select: 36, doc: 184, qty: 88, date: 96, month: 96, count: 80, id: 112, gstin: 160, person: 120, route: 96,
    status: 152, money: 128, supplier: 232, next: 96 },

  /**
   * How a column's values line up, by what the column holds (the owner's rule, 11 Dec): text left; short values centred
   * (dates, months, status, counts, GSTIN, the Action button); money and quantities right. The header follows its values, and a
   * "-" follows its column because the alignment sits on the whole column.
   */
  COLUMN_ALIGN: { doc: "start", id: "start", supplier: "start", person: "start", route: "start", select: "center", date: "center", month: "center",
    status: "center", count: "center", gstin: "center", next: "center", money: "end", qty: "end", num: "end" },

  COUNT_COLUMN: /^(?:count|lines|items|invoices|orders|suppliers|runs|payments|documents|rows|days|age|requisitions|receipts|quotes|lines matched|no\. of .+|number of .+)$/i,
  GSTIN_COLUMN: /^(?:gstin|gst no\.?|gst number|gst registration)$/i,
  MONTH_COLUMN: /^(?:month|period|fy|financial year)$/i,
  QTY_COLUMN: /^(?:qty|quantity|ordered|received|to come|on hand|on order|stock|short|shortfall|balance|open qty|needed|required|rejected|accepted|reserved|available)$/i,
  GSTIN_VALUE: /^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/,

  /** The type of a column: the one the screen named, else what its key and label say, else "" (plain text, left). */
  columnType({ key = "", label = "", type = "", numeric = false } = {}) {
    if (type) return type;
    if (key === "actions") return "next";
    if (this.isStatusColumn(key, label)) return "status";
    if (this.isDateColumn(key, label)) return "date";
    if (this.MONTH_COLUMN.test(label)) return "month";
    if (this.GSTIN_COLUMN.test(label) || /^gstin$/i.test(key)) return "gstin";
    if (this.MONEY_COLUMN.test(label)) return "money";
    if (this.QTY_COLUMN.test(label)) return "qty";
    if (this.COUNT_COLUMN.test(label)) return "count";
    return numeric ? "num" : "";
  },

  PEOPLE_COLUMN: /^(?:requester|requested by|raised by|run by|created by|decided by|assigned to|owner|who|with|by|buyer|approver|waiting for|waiting on|name|employee)$/i,

  /** A column typed `person` is a supplier when its label says so (it never hides), a real person when the label names one
   * (it may hide on a narrow laptop), else plain text of the person width (Place, Category, Account). */
  columnKind(column) {
    const type = this.columnType(column);
    if (type !== "person") return { type, hides: false };
    if (/supplier|vendor/i.test(column.label || "")) return { type: "supplier", hides: false };
    return { type, hides: this.PEOPLE_COLUMN.test(column.label || "") };
  },

  /** "start", "center" or "end" for a column type. */
  columnAlign(type) {
    return this.COLUMN_ALIGN[type] || "start";
  },

  /** A date in a list: "23 Dec", with the year only when it is not this year. */
  listDate(value) {
    if (!/^\d{4}-\d{2}-\d{2}/.test(value || "")) return this.date(value);
    const today = typeof businessToday === "function" ? businessToday() : new Date().toISOString();
    return this.date(value, { short: String(value).slice(0, 4) === today.slice(0, 4) });
  },

  /**
   * The one button in a work list's Next step column: same width and soft tint on every list, the verb from the page
   * (Remind, Create PO, Compare, Award, Follow up, Review, View). `href` makes it a link; `data` adds data-* attributes;
   * `id` names the button where a page wires it by id; `cls` adds a class a page binds to; `aria` is the spoken name
   * when it must say more than the verb ("Review PO-1").
   */
  nextStep(verb, { href = "", data = {}, title = "", id = "", cls = "", aria = "", primary = false } = {}) {
    const esc = escapeHtml;
    const attrs = (id ? ` id="${esc(id)}"` : "") + Object.entries(data).map(([key, value]) =>
      ` data-${esc(key.replace(/[A-Z]/g, (c) => "-" + c.toLowerCase()))}="${esc(value)}"`).join("") + (title ? ` title="${esc(title)}"` : "") +
      (aria ? ` aria-label="${esc(aria)}"` : "");
    const label = esc(verb || "View");
    // `primary` is the record page's one button at the end of its status line; in a list it is the soft step
    const classes = (primary ? "btn btn-primary" : "btn btn-sm btn-next") + (cls ? " " + esc(cls) : "");
    return href ? `<a class="${classes}" href="${esc(href)}"${attrs}>${label}</a>`
      : `<button type="button" class="${classes}"${attrs}>${label}</button>`;
  },

  /** The verbs a Next step button may carry (ui/STANDARDS.md); `stepVerb` turns any other action word into one of them. */
  STEP_VERBS: ["Review", "View", "Remind", "Create RFQ", "Create PO", "Compare", "Follow up", "Confirm", "Receive", "Issue",
    "Inspect", "Match", "Verify", "Add to run", "Award", "Chase"],
  STEP_ALIASES: { "Plan payment": "Add to run", "Check quote": "Compare" },

  /** "Open order" and "Plan payment" are not on the list: a standard verb that starts the words is kept ("Confirm service" is
   * Confirm), a known alias is used, anything else is Review. */
  stepVerb(action) {
    const label = String(action ?? "").trim();
    return this.STEP_ALIASES[label] || this.STEP_VERBS.find((verb) => label === verb || label.startsWith(verb + " ")) || "Review";
  },

  /** The Action column of a work list (was "Next step"): last, with its heading, never sorted. Every row puts one `nextStep` in `cells.actions`. */
  nextStepColumn() {
    return { key: "actions", label: "Action", sort: false, type: "next", width: this.COLUMN_WIDTHS.next };
  },

  /** Money in a list or header: rupees with paise, kept as written (the table never trims them). */
  listMoney(value) {
    return `<span class="list-money" data-money-paise>${escapeHtml(this.money(value, true))}</span>`;
  },

  /**
   * The header of a record page (requisition, RFQ, purchase order): number, title, value and status once; up to five
   * facts on one line; the one-line trail; at the right one primary action when the person has a next step, the rest
   * under More. `status`, fact values, `trail`, `primary` and `more` are HTML the page has escaped.
   */
  recordHeader({ number, title = "", value = "", status = "", facts = [], trail = "", primary = "", more = [] }) {
    const esc = escapeHtml;
    const shown = facts.filter(([, fact]) => fact != null && fact !== "").slice(0, 5);
    // a destructive action (class is-danger, from `moreItem`) always sits last in More, under a line
    const listed = (Array.isArray(more) ? more : [more]).filter(Boolean);
    const danger = (html) => /^<[^>]*class="[^"]*\bis-danger\b/.test(html);
    const extra = [...listed.filter((html) => !danger(html)), ...listed.filter(danger)];
    const actions = primary || extra.length ? `<div class="rec-head-actions">${extra.length ? this.overflowActions(extra.join("")) : ""}${primary}</div>` : "";
    return `<header class="rec-std-head">
      <div class="rec-std-top"><h1 class="rec-std-title">${this.documentNumber(number)}${title ? `<span class="rec-std-name">${esc(title)}</span>` : ""}${
        value ? `<span class="rec-std-value">${value}</span>` : ""}${status ? `<span class="rec-std-status">${status}</span>` : ""}</h1>${actions}</div>
      ${shown.length ? `<dl class="rec-std-facts">${shown.map(([label, fact]) => `<div><dt>${esc(label)}</dt><dd>${fact}</dd></div>`).join("")}</dl>` : ""}
      ${trail ? `<div class="rec-std-trail">${trail}</div>` : ""}</header>`;
  },

  /**
   * One row of a record header's More menu, the same on every record page: an icon (Tabler name) and the words.
   * `danger` marks a destructive action (cancel, reject): it is drawn in red, last, under a line. `href` makes a link.
   */
  moreItem(label, { id = "", icon = "", danger = false, href = "", title = "", data = {} } = {}) {
    const esc = escapeHtml;
    const attrs = (id ? ` id="${esc(id)}"` : "") + (title ? ` title="${esc(title)}"` : "") + Object.entries(data).map(([key, value]) =>
      ` data-${esc(key.replace(/[A-Z]/g, (c) => "-" + c.toLowerCase()))}="${esc(value)}"`).join("");
    const cls = `btn btn-sm${danger ? " is-danger" : ""}`;
    const body = `${icon ? `<i class="ti ti-${esc(icon)}" aria-hidden="true"></i>` : ""}${esc(label)}`;
    return href ? `<a class="${cls}" href="${esc(href)}"${attrs}>${body}</a>` : `<button type="button" class="${cls}"${attrs}>${body}</button>`;
  },

  /** The steps of a buying case's Tracker, in order: the document kind (as the trace names it) and its name. */
  TRACKER_STEPS: [["request", "Requisition"], ["approval", "Approval"], ["rfq", "RFQ"], ["po", "Purchase orders"],
    ["goods_receipt", "Receipts"], ["invoice", "Invoices"], ["payment", "Payment"]],

  /**
   * The Tracker of a buying case: one step per stage (`TRACKER_STEPS`), each opening to its documents with status and
   * date. Steps: [{key, name, open, docs: [{no, href, label, status, date, dateLabel, current}]}]; a step with no
   * documents is left out. Each step is a button with aria-expanded, so it opens and closes from the keyboard.
   */
  trackerTree({ label = "Documents of this case", summary = "", steps = [] } = {}) {
    const esc = escapeHtml;
    const live = steps.filter((step) => step.docs?.length);
    const items = live.map((step) => {
      const id = `trk-step-${this.treeSequence = (this.treeSequence || 0) + 1}`;
      const open = step.open !== false;
      const docs = step.docs.map((doc) => `<li class="trk-doc${doc.current ? " is-current" : ""}"${doc.current ? ' aria-current="true"' : ""}>
        ${this.documentNumber(doc.no, { href: doc.href || "" })}${doc.label ? `<span class="trk-label">${esc(doc.label)}</span>` : ""}
        ${doc.status ? `<span class="trk-status">${esc(doc.status)}</span>` : ""}${doc.date ? `<span class="trk-date">${doc.dateLabel ? `${esc(doc.dateLabel)} ` : ""}<time datetime="${esc(doc.date)}">${esc(this.date(doc.date, { short: true }))}</time></span>` : ""}</li>`).join("");
      return `<li class="trk-step"><button type="button" class="trk-toggle" data-tree-toggle aria-expanded="${open}" aria-controls="${id}">
          <i class="ti ti-chevron-right" aria-hidden="true"></i><span class="trk-step-name">${esc(step.name)}</span><span class="trk-step-count">${step.docs.length}</span></button>
        <ul class="trk-docs" id="${id}"${open ? "" : " hidden"}>${docs}</ul></li>`;
    }).join("");
    return `${summary ? `<p class="trk-summary">${esc(summary)}</p>` : ""}<ol class="trk-steps" aria-label="${esc(label)}">${items}</ol>`;
  },

  /** Opens or closes one Tracker step (the page-wide click handler calls it for every `[data-tree-toggle]`). */
  toggleTree(button) {
    const open = button.getAttribute("aria-expanded") !== "true";
    button.setAttribute("aria-expanded", String(open));
    const panel = button.closest(".trk-step")?.querySelector(".trk-docs");
    if (panel) panel.hidden = !open;
    return open;
  },

  /** Tabs in one order everywhere: the specific views first, "All" always last. Order is otherwise kept. */
  allLast(items) {
    const isAll = (item) => item.key === "all" || item.label === "All";
    return [...items.filter((item) => !isAll(item)), ...items.filter(isAll)];
  },

  filterChips({ label, items, allFirst = false }) {
    const esc = escapeHtml;
    // "All" is last, except on the approvals inbox where the owner put it first (11 Dec): `allFirst` keeps the order given
    items = allFirst ? items : this.allLast(items);
    const chip = ({ key, label, count, active, description }) =>
      `<button type="button" data-filter-key="${esc(key)}" aria-pressed="${Boolean(active)}"${description ? ` title="${esc(description)}"` : ""}>${esc(label)}
        ${count == null ? "" : `<span>${esc(count)}</span>`}</button>`;
    // six tabs fit; past six the rest fold into More, and "All" stays last, after it
    const all = !allFirst && items.length > 6 && items.at(-1).label === "All" ? items.at(-1) : null;
    const shown = items.length <= 6 ? items : items.slice(0, 5);
    const more = items.length <= 6 ? [] : items.slice(5, all ? -1 : undefined);
    return `<div class="suite-filters" role="group" aria-label="${esc(label)}">${shown.map(chip).join("")}
      ${more.length ? `<details class="suite-overflow suite-chip-overflow">
        <summary class="btn btn-sm">More <i class="ti ti-chevron-down" aria-hidden="true"></i></summary>
        <div class="suite-overflow-body">${more.map(chip).join("")}</div></details>` : ""}${all ? chip(all) : ""}</div>`;
  },

  /** The "Mine" switch of a list. Drawn only when more than one working person holds the role ("Buyer", "Store"...);
   * with one person every row is theirs. Wire it with bindMineSwitch. */
  mineSwitch(role, on = false) {
    if (!(Auth.me?.role_peers?.[role] > 1)) return "";
    return `<button type="button" class="suite-mine" role="switch" aria-checked="${Boolean(on)}" data-mine-switch>
      <span class="suite-mine-track" aria-hidden="true"></span>Mine</button>`;
  },

  bindMineSwitch(root, onChange) {
    root.querySelectorAll("[data-mine-switch]").forEach((button) => {
      button.onclick = () => {
        const on = button.getAttribute("aria-checked") !== "true";
        button.setAttribute("aria-checked", String(on));
        onChange(on);
      };
    });
  },

  listToolbar({ chips = "", search = "", filters = "", extra = "" } = {}) {
    return `<div class="suite-list-tools suite-list-toolbar">${chips}<div class="suite-list-tools-end">
      ${extra}${filters ? `<details class="suite-overflow suite-filter-popover">
        <summary class="btn btn-sm">Filters <i class="ti ti-adjustments" aria-hidden="true"></i></summary>
        <div class="suite-overflow-body">${filters}</div></details>` : ""}${search}</div></div>`;
  },

  filterSelect({ label, name, options, value, places = false }) {
    const esc = escapeHtml;
    return `<label>${esc(label)}<select name="${esc(name)}">${options.map(([key, text]) =>
      `<option value="${esc(key)}"${places && key ? ` data-place-code="${esc(key)}"` : ""}${String(key) === String(value) ? " selected" : ""}>${esc(places && key ? this.placeName(key) : text)}</option>`).join("")}</select></label>`;
  },

  periodSelect(options, value) {
    return this.filterSelect({ label: "Period", name: "period", options, value });
  },

  filterDateField({ label, name, value, max }) {
    const esc = escapeHtml;
    return `<label class="field">${esc(label)}<input type="text" name="${esc(name)}" data-filter-date
      ${max ? `data-filter-max="${esc(max)}"` : ""} value="${esc(this.filterDateText(value))}"
      placeholder="DD Mmm YYYY" autocomplete="off" required></label>`;
  },

  bindFilters(root, { panel, read = () => root.checkValidity() ? Object.fromEntries(new FormData(root)) : null, onChange }) {
    const signature = (values) => values == null ? null : JSON.stringify(Object.entries(values).sort(([a], [b]) => a.localeCompare(b)));
    let last = signature(read());
    let timer;
    const area = panel || root;
    const runs = this.filterRuns ||= new WeakMap();
    const cancel = () => clearTimeout(timer);
    const apply = async (event) => {
      cancel();
      if (!root.isConnected) return;
      const values = read();
      const key = signature(values);
      if (key == null || key === last) return;
      last = key;
      const token = {};
      runs.set(area, token);
      const isCurrent = () => area.isConnected && runs.get(area) === token;
      if (panel) {
        panel.setAttribute("aria-busy", "true");
        panel.setAttribute("data-filter-refresh", "");
      }
      try {
        return await onChange(values, { isCurrent, field: event?.target });
      } catch (error) {
        if (isCurrent()) this.toast(error?.detail || "Filters could not refresh.", "error");
      } finally {
        if (panel && runs.get(area) === token) {
          panel.removeAttribute("aria-busy");
          panel.removeAttribute("data-filter-refresh");
        }
      }
    };
    root.addEventListener("change", (event) => {
      if (!event.target.matches('input[type="search"]')) void apply(event);
    });
    root.addEventListener("focusout", (event) => {
      if (event.target.matches('input[type="date"], [data-filter-date]')) void apply(event);
    });
    root.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || !event.target.matches("[data-filter-date]")) return;
      event.preventDefault();
      void apply(event);
    });
    root.addEventListener("input", (event) => {
      if (!event.target.matches('input[type="search"]') || event.isComposing) return;
      cancel();
      timer = setTimeout(() => void apply(event), 300);
    });
    root.addEventListener("submit", (event) => { event.preventDefault(); void apply(event); });
    return { apply, cancel, sync: () => { cancel(); last = signature(read()); } };
  },

  bindSearch(input, onChange) {
    return this.bindFilters(input, {
      read: () => ({ query: input.value.trim() }),
      onChange: ({ query }, context) => onChange(query, context),
    });
  },

  bindFilterChips(root, onChange) {
    const bindings = this.filterChipBindings ||= new WeakMap();
    bindings.get(root)?.abort();
    const binding = new AbortController();
    bindings.set(root, binding);
    const selector = "[data-filter-key], [data-dash-filter]";
    root.addEventListener("click", (event) => {
      const button = event.target.closest(selector);
      if (!button || !root.contains(button)) return;
      const more = button.closest(".suite-chip-overflow");
      if (more) {
        more.open = false;
        more.querySelector("summary").focus();
      }
      if (button.getAttribute("aria-pressed") === "true") return;
      const group = button.closest('[role="group"]') || root;
      group.querySelectorAll(selector).forEach((item) => item.setAttribute("aria-pressed", String(item === button)));
      onChange(button.dataset.filterKey ?? button.dataset.dashFilter);
    }, { signal: binding.signal });
  },

  filterDate(value) {
    let iso = value.trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(iso)) {
      const match = /^(\d{1,2})\s+([a-z]{3}|sept)\s+(\d{4})$/i.exec(iso);
      if (!match) return "";
      const [, day, name, year] = match;
      const month = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"].indexOf(name.slice(0, 3).toLowerCase()) + 1;
      if (!month) return "";
      iso = `${year}-${String(month).padStart(2, "0")}-${day.padStart(2, "0")}`;
    }
    const date = new Date(iso + "T00:00:00Z");
    return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === iso ? iso : "";
  },

  filterDateText(iso) {
    return this.date(iso).replace(/\bSept\b/, "Sep");
  },

  readFilterRange(form, { start = "start", end = "end", display = false } = {}) {
    const values = Object.fromEntries(new FormData(form));
    const fields = [start, end].map((key) => form.elements.namedItem(key));
    const parsed = fields.map((field) => this.filterDate(field.value));
    fields.forEach((field, index) => {
      const message = !parsed[index] ? "Use a date like 1 Dec 2026."
        : field.validity.rangeOverflow || (field.dataset.filterMax && parsed[index] > field.dataset.filterMax)
          ? "Choose a date on or before the latest available date."
        : index === 1 && parsed[0] > parsed[1] ? "Choose an end date on or after the start date." : "";
      this.fieldError(field, message);
      if (display && parsed[index]) field.value = this.filterDateText(parsed[index]);
    });
    if (!parsed[0] || !parsed[1] || parsed[0] > parsed[1] || !form.checkValidity()) return null;
    return { ...values, [start]: parsed[0], [end]: parsed[1] };
  },

  recordLabel(label, secondary = "", context = "", { type = "", contextTitle = "" } = {}) {
    const reference = String(secondary || (!type && label) || "");
    const no = reference.match(this.documentPattern())?.[0];
    const kind = type || (no && reference.startsWith(no) ? this.documentInfo(no)?.type : "");
    // "RFQ-2627-00002" already says what it is: the kind is not written in front of a number that starts with it
    const named = kind && reference.toUpperCase().startsWith(kind.toUpperCase() + "-");
    const documentLabel = [named ? "" : kind, reference && reference !== kind ? reference : ""].filter(Boolean).join(" ");
    const name = label && reference !== label ? label : kind || label;
    const detail = kind || (secondary && secondary !== label) ? documentLabel : "";
    const supporting = [detail, context].filter(Boolean).join(" · ");
    const tooltip = contextTitle ? [detail, contextTitle].filter(Boolean).join(" · ") : supporting;
    const headline = this.tableText(name, "suite-record-name");
    if (no && detail && context) {
      return headline + `<span class="suite-cell-text suite-record-context" title="${escapeHtml(tooltip)}">` +
        `<span class="suite-record-reference">${escapeHtml(detail)}</span>` +
        `<span class="suite-cell-text suite-record-extra">&nbsp;· ${escapeHtml(context)}</span></span>`;
    }
    return headline + (supporting ? this.tableText(supporting, `suite-record-context${no && detail ? " suite-record-reference" : ""}`, tooltip) : "");
  },

  recordButton(label, secondary = "", context = "", options) {
    return `<button class="suite-record" type="button" data-row-open>${this.recordLabel(label, secondary, context, options)}</button>`;
  },

  tableText(text, className = "", tooltip = text) {
    const value = escapeHtml(text);
    return `<span class="suite-cell-text${className ? " " + escapeHtml(className) : ""}" title="${escapeHtml(tooltip)}">${value}</span>`;
  },

  /**
   * The supplier rule (owner, 11 Dec). A list where each row IS a supplier (Suppliers, Bank account checks, Supplier statements,
   * Small supplier payments) starts with the "Supplier ID" column (SUP-001), then the name: `supplierIdColumn()` and
   * `supplierIdCell(id)`. A list of documents (invoices, orders, runs) shows the name only, with the ID on hover:
   * `supplierName(name, id)`.
   */
  supplierIdColumn(key = "supplier_id") {
    return { key, label: "Supplier ID", type: "id", width: this.COLUMN_WIDTHS.id };
  },

  supplierIdCell(id) {
    return this.tableText(id || "—", "supplier-id");
  },

  supplierName(name, id = "", className = "") {
    const text = String(name ?? "").trim() || "—";
    return this.tableText(text, className, id ? `${id} · ${text}` : text);
  },

  /**
   * A person's name as the viewer reads it (owner, 11 Dec night): "you" when the name is the signed-in person's own, else
   * the name as it is. A trail, a status line or a "With" column never shows a person their own name. The server's names
   * may carry a role after the person ("Anil Mehta, Finance"), so a name that starts with the viewer's own counts.
   */
  you(name) {
    const text = String(name ?? "").trim();
    const mine = String(typeof Auth !== "undefined" ? Auth.me?.display_name ?? "" : "").trim().toLowerCase();
    const first = text.toLowerCase();
    return mine && (first === mine || first.startsWith(mine + ",") || first.startsWith(mine + " (")) ? "you" : text;
  },

  /** A sentence the server wrote, with the viewer's own name in it read as "you" ("Bank check (with Anil Mehta)" to Anil). */
  youIn(text) {
    const mine = String(typeof Auth !== "undefined" ? Auth.me?.display_name ?? "" : "").trim();
    return mine ? String(text ?? "").split(mine).join("you") : String(text ?? "");
  },

  /** "With you" or "With Neha Kulkarni": the words of a trail, a status line or a column naming who has the work. */
  withWho(name, { lower = false } = {}) {
    const who = this.you(name);
    return who ? `${lower ? "with" : "With"} ${who}` : "";
  },

  compactTableActions(table) {
    for (const cell of table.querySelectorAll('td[data-column="actions"]')) {
      const group = cell.querySelector(":scope > .btn-row:only-child") || cell;
      const rowOpens = table.hasAttribute("data-open-rows");
      if (rowOpens) {
        const menu = [...group.children].find((element) => element.matches("button[popovertarget]") && element.textContent.trim() === "Actions");
        if (menu) menu.textContent = "More";
      }
      const actions = [...group.children].filter((element) => element.matches("a.btn, button.btn:not([popovertarget])"));
      if (actions.length < 2 || cell.querySelector("[popover], details, form")) continue;
      const id = `suite-row-actions-${this.rowActionSequence = (this.rowActionSequence || 0) + 1}`;
      actions[0].insertAdjacentHTML("beforebegin", `<button class="btn btn-sm" type="button" popovertarget="${id}">${rowOpens ? "More" : "Actions"}
        <i class="ti ti-chevron-down" aria-hidden="true"></i></button><div id="${id}" class="suite-row-menu" popover></div>`);
      actions[0].previousElementSibling.append(...actions);
    }
  },

  bulkBar({ actions = "" } = {}) {
    return `<div class="suite-bulk" hidden><span data-selection-count role="status">0 selected</span><div class="btn-row">${actions}</div></div>`;
  },

  tableRecord(cell, key) {
    if (!cell.includes("suite-record-name") || cell.includes("suite-record-context") || cell.includes("document-number")) return cell;
    const doc = this.documentInfo(key);
    return doc && !cell.includes(doc.no) ? cell.replace("</button>", () =>
      this.tableText(`${doc.type} ${doc.no}`, "suite-record-context suite-record-reference") + "</button>") : cell;
  },

  dataTable({ label, columns, rows, minWidth, select = false, open = false, empty = "No records", emptyActions = "", worklist = false }) {
    const esc = escapeHtml;
    const check = (attrs) => `<label class="suite-check"><input type="checkbox" ${attrs}></label>`;
    const trackOnly = (markup = "") => /^<a class="btn btn-sm" href="#\/track\/[^"]+">\s*Track\s*<\/a>$/.test(markup.trim());
    const redundantTrack = (row) => open && trackOnly(row.cells.actions) &&
      Object.values(row.cells).some((cell) => typeof cell === "string" && cell.includes("data-row-open"));
    const includeActions = rows.some((row) => row.cells.actions && !redundantTrack(row));
    const actionOrder = ({ key, label, numeric }) => {
      if (key === "actions") return 2;
      return open && numeric && this.MONEY_COLUMN.test(label) ? 1 : 0;
    };
    const recordKey = columns.find(({ key }) => rows.some((row) => String(row.cells[key] ?? "").includes("suite-record-name")))?.key;
    columns = columns.filter(({ key }) => key !== "actions" || includeActions).map((column) => {
      const { key, label } = column;
      const { type, hides } = this.columnKind(column);
      const align = column.numeric ? "end" : this.columnAlign(type);
      const width = column.width ?? this.COLUMN_WIDTHS[type];
      const status = type === "status";
      const date = type === "date";
      const numeric = align === "end";
      const sized = Number.isFinite(width) && width > 0;
      const classes = [numeric && "num", align === "center" && "col-center", status && "table-status", date && "table-date", hides && "col-person",
        sized && !numeric && !date && "table-sized", key === recordKey && !sized && "table-record-fill"].filter(Boolean).join(" ");
      const layout = (classes ? ` class="${classes}"` : "") +
        (status && width > 0 ? ` style="--table-status-width:${Number(width)}px"` : "");
      return { ...column, width, numeric, layout, date, label };
    }).sort((a, b) => actionOrder(a) - actionOrder(b));
    const hasWidths = select || columns.some(({ width, key }) => Number.isFinite(width) || key === "actions");
    const colgroup = hasWidths ? `<colgroup>${select ? '<col class="suite-select-col">' : ""}${columns.map(({ key, width, layout }) => {
      const style = Number.isFinite(width) && width > 0 ? ` style="width:${width}px"` : "";
      return `<col${key === "actions" ? ' class="suite-actions-col"' : layout.includes("col-person") ? ' class="col-person"' : ""}${style}>`;
    }).join("")}</colgroup>` : "";
    const sortable = columns.filter((column) => column.key !== "actions" && column.sort !== false);
    const phone = sortable.length || select ? `<div class="suite-table-mobile">
      ${select ? `<label class="suite-mobile-select"><input type="checkbox" data-check-all> Select visible</label>` : ""}
      ${sortable.length ? `<label>Sort by <select data-mobile-sort><option value="">Default</option>
        ${sortable.map((column) => `<option value="${esc(column.key)}">${esc(column.label)}</option>
          <option value="-${esc(column.key)}">${esc(column.label)} (descending)</option>`).join("")}</select></label>` : ""}
    </div>` : "";
    return `<div class="suite-table-scroll">${phone}<table class="data-table suite-table${worklist ? " is-worklist" : ""}" data-suite-table${open ? " data-open-rows" : ""}
        role="table" aria-label="${esc(label)}"${Number.isFinite(minWidth) ? ` style="--suite-table-min:${minWidth}px"` : ""}>
      ${colgroup}
      <thead role="rowgroup"><tr role="row">${select ? `<th scope="col" role="columnheader" class="suite-select">${check('data-check-all aria-label="Select visible records"')}</th>` : ""}
        ${columns.map(({ key, label, numeric, sort, layout }) => `<th scope="col" role="columnheader" data-column="${esc(key)}" aria-label="${esc(label || "Actions")}"${layout}>
          ${key === "actions" || sort === false ? esc(label) : `<button type="button" class="suite-sort" data-sort="${esc(key)}"${numeric ? " data-number" : ""}>${esc(label)}<i class="ti ti-selector" aria-hidden="true"></i></button>`}
        </th>`).join("")}</tr></thead>
      <tbody role="rowgroup">${rows.map((row) => `<tr role="row" data-row-key="${esc(row.key)}"${row.group ? ` data-group="${esc(row.group)}"` : ""}${row.selected ? ' aria-current="true"' : ""}${row.highlight ? ' style="background:var(--color-primary-soft)"' : ""}>
        ${select ? `<td role="cell" class="suite-select">${check(`data-check-row aria-label="Select ${esc(row.key)}"${row.selectable === false ? " disabled" : ""}`)}</td>` : ""}
        ${columns.map(({ key, label, layout, date }) => {
          const cell = row.cells[key] ?? "";
          const iso = date && /^\d{4}-\d{2}-\d{2}$/.test(cell);
          const value = row.values?.[key] ?? (iso ? cell : null);
          return `<td role="cell" data-column="${esc(key)}" data-label="${esc(label)}"${layout}
            ${value != null ? `data-value="${esc(value)}"` : ""}>${key === "actions" && redundantTrack(row) ? "" :
            iso ? esc(worklist ? this.listDate(cell) : this.date(cell)) : key === recordKey ? this.tableRecord(String(cell), row.key) : cell}</td>`;
        }).join("")}
      </tr>`).join("")}</tbody>
    </table><div data-table-empty${rows.length ? " hidden" : ""}>${this.emptyState({ title: empty, compact: true, actions: emptyActions })}</div></div>`;
  },

  compareValues(a, b, numeric) {
    if (numeric) {
      const parts = (v) => /^([−+-]?\s*₹?)(\d[\d,]*)(?:\.(\d+))?$/.exec(v);
      const x = parts(a);
      const y = parts(b);
      if (x && y) {
        const places = Math.max(x[3]?.length || 0, y[3]?.length || 0);
        const exact = ([, sign, whole, fraction = ""]) =>
          BigInt(whole.replaceAll(",", "") + fraction.padEnd(places, "0")) * (/^[-−]/.test(sign) ? -1n : 1n);
        const first = exact(x);
        const second = exact(y);
        return first < second ? -1 : first > second ? 1 : 0;
      }
    }
    return a.localeCompare(b, "en-IN", { sensitivity: "base", numeric: true });
  },

  bindTable(root, { onOpen, onSelection } = {}) {
    const table = root.querySelector("[data-suite-table]");
    const secondary = 'td[data-column="answer"] > div, td > .suite-record + .cell-muted:has(.document-number)';
    for (const detail of table.querySelectorAll(secondary)) {
      if (!detail.title) detail.title = detail.textContent.trim();
    }
    // a work list never wraps: a cell cut short with "…" shows its full text on hover
    if (table.classList.contains("is-worklist")) {
      for (const cell of table.querySelectorAll('tbody td:not([data-column="actions"], .suite-select)')) {
        const text = cell.textContent.replace(/\s+/g, " ").trim();
        if (text && !cell.title && !cell.querySelector("[title]")) cell.title = text;
      }
    }
    const body = table.tBodies[0];
    const rows = [...body.rows];
    const hasGroups = rows.some((row) => row.dataset.group);
    const masters = [...root.querySelectorAll("[data-check-all]")];
    const mobileSort = root.querySelector("[data-mobile-sort]");
    const visible = () => rows.filter((row) => !row.hidden);
    const boxes = () => visible().map((row) => row.querySelector("[data-check-row]:enabled")).filter(Boolean);
    const selected = () => boxes().filter((box) => box.checked).map((box) => box.closest("tr").dataset.rowKey);
    const drawGroups = () => {
      if (!hasGroups) return;
      body.querySelectorAll("[data-group-heading]").forEach((row) => row.remove());
      const first = new Set();
      for (const row of [...body.rows]) {
        const label = row.dataset.group;
        if (!label || row.hidden || first.has(label)) continue;
        first.add(label);
        const heading = document.createElement("tr");
        const cell = document.createElement("th");
        heading.dataset.groupHeading = "";
        cell.colSpan = row.cells.length;
        cell.scope = "rowgroup";
        cell.style.cssText = "text-align:start;background:var(--color-surface-sunken)";
        cell.textContent = label;
        heading.append(cell);
        row.before(heading);
      }
    };
    const refresh = () => {
      const keys = selected();
      masters.forEach((master) => {
        const count = boxes().length;
        master.disabled = !count;
        master.checked = count > 0 && keys.length === count;
        master.indeterminate = keys.length > 0 && keys.length < count;
      });
      const counter = root.querySelector("[data-selection-count]");
      if (counter) {
        counter.textContent = `${keys.length} selected`;
        counter.closest(".suite-bulk").hidden = !keys.length;
      }
      root.querySelector("[data-table-empty]").hidden = Boolean(visible().length);
      drawGroups();
      if (onSelection) onSelection(keys);
    };
    const select = (key) => rows.forEach((row) => {
      if (row.dataset.rowKey === key) row.setAttribute("aria-current", "true");
      else row.removeAttribute("aria-current");
      row.querySelector("[data-row-open]")?.setAttribute("aria-expanded", String(row.dataset.rowKey === key));
    });
    const search = (query) => {
      const text = query.trim().toLowerCase();
      rows.forEach((row) => { row.hidden = !row.textContent.toLowerCase().includes(text); });
      refresh();
    };
    root.addEventListener("change", (event) => {
      if (masters.includes(event.target)) boxes().forEach((box) => { box.checked = event.target.checked; });
      if (event.target.matches("[data-check-all], [data-check-row]")) refresh();
    });
    const sortRows = (control, ascending) => {
      table.querySelector("[aria-sort]")?.removeAttribute("aria-sort");
      table.querySelectorAll(".suite-sort i").forEach((icon) => { icon.className = "ti ti-selector"; });
      if (!control) { body.append(...rows); drawGroups(); return; }
      const head = control.closest("th");
      head.setAttribute("aria-sort", ascending ? "ascending" : "descending");
      const icon = control.querySelector("i");
      if (icon) icon.className = `ti ti-arrow-${ascending ? "up" : "down"}`;
      const value = (row) => {
        const cell = row.cells[head.cellIndex];
        return cell.dataset.value ?? cell.textContent.trim();
      };
      const groups = [...new Set(rows.map((row) => row.dataset.group))];
      body.append(...[...rows].sort((a, b) => groups.indexOf(a.dataset.group) - groups.indexOf(b.dataset.group)
        || this.compareValues(value(a), value(b), control.hasAttribute("data-number")) * (ascending ? 1 : -1)));
      drawGroups();
    };
    if (mobileSort) mobileSort.onchange = () => {
      const ascending = !mobileSort.value.startsWith("-");
      const key = ascending ? mobileSort.value : mobileSort.value.slice(1);
      sortRows([...table.querySelectorAll("[data-sort]")].find((control) => control.dataset.sort === key), ascending);
    };
    table.addEventListener("click", (event) => {
      const sort = event.target.closest("[data-sort]");
      if (sort) {
        const head = sort.closest("th");
        const ascending = head.getAttribute("aria-sort") !== "ascending";
        sortRows(sort, ascending);
        if (mobileSort) mobileSort.value = `${ascending ? "" : "-"}${sort.dataset.sort}`;
        return;
      }
      const row = event.target.closest("[data-row-key]");
      const trigger = event.target.closest("[data-row-open]");
      if (row && onOpen && (trigger || table.hasAttribute("data-open-rows")
        && !event.target.closest("a, button, input, select, textarea, label, summary"))) {
        onOpen(row.dataset.rowKey, trigger || row.querySelector("[data-row-open]"));
      }
    });
    refresh();
    return { selected, select, search, refresh };
  },

  facets(pairs = []) {
    const visible = pairs.filter(([, value]) => value != null && value !== "");
    return visible.length ? `<dl class="suite-facets">${visible.map(([label, value]) =>
      `<div><dt>${escapeHtml(label)}</dt><dd>${this.moneyLabel(value)}</dd></div>`).join("")}</dl>` : "";
  },

  moneyLabel(value) {
    return /^[-−]?₹\s*[-−]?\d[\d,]*(?:\.\d+)?$/.test(value) ? tidyMoney(value) : value;
  },

  objectHeader({ title, number = "", status = "", owner = "", amount = "", nextStep = "", facets = [], actions = "", insight = "" }) {
    const esc = escapeHtml;
    return `<section class="suite-object card"><div class="page-header page-header-row">
      <div><div class="suite-heading"><h1>${esc(title)}</h1>${status}</div>
        ${number ? `<div class="cell-muted">${this.documentNumber(number)}</div>` : ""}</div>
      ${actions ? `<div class="page-actions">${actions}</div>` : ""}</div>
      ${this.facets([["Owner", esc(owner)], ["Amount", esc(amount)], ["Next step", esc(nextStep)], ...facets])}${insight}</section>`;
  },

  /** The one side panel. With `groups` it is the grouped layout (`groupedPanel`); without, the record panel the other screens use. */
  sidePanel(options) {
    return Array.isArray(options.groups) ? this.groupedPanel(options) : this.recordPanel(options);
  },

  /**
   * The grouped side panel (owner, 11 Dec, answer 7): a header (who, how much, a status pill), the AI line if there is
   * one, labelled groups that each answer one question, the change action folded until it is clicked, and the buttons
   * at the bottom. `title` is text; `subtitle`, `status`, `ai`, each group's `html` and the change's `html` are escaped
   * HTML. `groups` is [{ label, html, flush? }] (flush: a table with no padding); `change` is { label, html, open }. When `form` names a form id, the groups and the
   * change are inside that form and the footer's submit button (`UI.panelButtons`) belongs to it. `amount` is shown as
   * money; `amountNote` is the word after it ("taxable", "deposit").
   */
  groupedPanel({ id, title, subtitle = "", amount = "", amountNote = "", status = "", ai = "", groups = [], change = null,
    form = "", novalidate = false, href = "", openLabel = "Open full page", footer = "", modal = false }) {
    const esc = escapeHtml;
    const tag = modal ? "dialog" : "aside";
    const money = amount === "" || amount == null ? "" : /^[-+]?\d+(?:\.\d+)?$/.test(String(amount)) ? this.money(amount, true) : this.displayText(amount);
    const fullPage = href?.startsWith("#/") ? `<span class="suite-side-open" data-panel-full-page>
      <a class="icon-btn suite-side-open-icon" href="${esc(href)}" aria-label="${esc(openLabel)}" title="${esc(openLabel)}">
        <i class="ti ti-external-link" aria-hidden="true"></i></a></span>` : "";
    const sum = money || status ? `<div class="sp-sum">${money ? `<span class="sp-amount">${esc(money)}${amountNote ? `<small>${esc(amountNote)}</small>` : ""}</span>` : ""}${status}</div>` : "";
    const groupHtml = groups.filter((group) => group?.html).map(({ label, html, flush = false }) =>
      `<section class="sp-group${flush ? " is-flush" : ""}">${label ? `<h3>${esc(label)}</h3>` : ""}${html}</section>`).join("");
    const fold = change ? `<details class="sp-fold"${change.open ? " open" : ""}><summary>${esc(change.label)}</summary><div class="sp-fields">${change.html}</div></details>` : "";
    const inner = `${groupHtml}${fold}<p class="sp-notice" role="alert" data-panel-notice></p>`;
    const actions = document.createElement("template");
    actions.innerHTML = footer.trim();
    const hasActions = this.panelHasActions(actions.content);
    return `<${tag} class="suite-side suite-side-grouped${modal ? " suite-side-modal" : ""}" id="${esc(id)}" aria-labelledby="${esc(id)}-title">
      <header class="suite-side-head sp-head"><div class="sp-who">
        <h2 id="${esc(id)}-title" tabindex="-1">${esc(title)}</h2>${subtitle ? `<p class="sp-sub">${subtitle}</p>` : ""}${sum}</div>
        <div class="suite-side-header-actions">${fullPage}
          <button class="icon-btn suite-side-close" data-close-panel type="button" aria-label="Close panel"><i class="ti ti-x" aria-hidden="true"></i></button></div></header>
      ${ai ? `<div class="sp-ai"><i class="ti ti-sparkles" aria-hidden="true"></i><span>${ai}</span></div>` : ""}
      <div class="suite-side-body sp-body">${form ? `<form id="${esc(form)}" class="sp-form"${novalidate ? " novalidate" : ""}>${inner}</form>` : inner}</div>
      ${hasActions ? `<footer class="suite-side-foot"><div class="suite-side-actions">${footer}</div></footer>` : ""}
    </${tag}>`;
  },

  /** The footer buttons of a grouped panel: an optional extra action (html) and note at the left, Cancel (closes the panel) and the primary. */
  panelButtons({ form = "", primary = "Save", danger = false, cancel = "Cancel", note = "", extra = "", disabled = false } = {}) {
    const esc = escapeHtml;
    return `${extra ? `<span class="sp-foot-extra">${extra}</span>` : ""}${note ? `<span class="sp-foot-note">${esc(note)}</span>` : ""}${cancel ? `<button type="button" class="btn" data-panel-cancel>${esc(cancel)}</button>` : ""}
      <button type="${form ? "submit" : "button"}" class="btn ${danger ? "btn-danger" : "btn-primary"}" data-panel-primary${form ? ` form="${esc(form)}"` : ""}${disabled ? " disabled" : ""}>${esc(primary)}</button>`;
  },

  /** Label and value rows of a group: [[label, html, note?]]. A note is one grey line under the value. */
  panelRows(rows) {
    const esc = escapeHtml;
    return `<dl class="sp-rows">${rows.filter(Boolean).map(([label, html, note = ""]) =>
      `<dt>${esc(label)}</dt><dd>${html}${note ? `<span class="sp-muted">${esc(note)}</span>` : ""}</dd>`).join("")}</dl>`;
  },

  /** One value with an optional grey line, and an optional bar (a share, 0 to 100) in a group. */
  panelValue(html, { note = "", share = null, shareLabel = "" } = {}) {
    const esc = escapeHtml;
    const pct = share == null ? null : Math.max(0, Math.min(100, Number(share)));
    return `<p class="sp-value">${html}</p>${pct == null ? "" : `<span class="sp-bar" role="img" aria-label="${esc(shareLabel || `${pct}%`)}"><i style="inline-size:${pct}%"></i></span>`}${note ? `<p class="sp-note">${esc(note)}</p>` : ""}`;
  },

  /** A choice of one among a few, each with a grey line: [{ value, label, hint, checked }]. */
  panelChoices(name, options) {
    const esc = escapeHtml;
    return `<div class="sp-choices" role="radiogroup">${options.map(({ value, label, hint = "", checked = false }) =>
      `<label><input type="radio" name="${esc(name)}" value="${esc(value)}"${checked ? " checked" : ""}><span>${esc(label)}${hint ? `<span class="sp-muted">${esc(hint)}</span>` : ""}</span></label>`).join("")}</div>`;
  },

  recordPanel({ id, title, number = "", status = "", owner = "", amount = "", nextStep = "", facets = [],
    href = "", openLabel = "Open full page", tabs = [], active, body = "", items, itemsLabel = "Items", insight, activity, footer = "", modal = false }) {
    const esc = escapeHtml;
    const tag = modal ? "dialog" : "aside";
    const { controls, panels } = tabs.length ? this.tabParts(id + "-tabs", tabs, active) : { controls: "", panels: body };
    const fullPage = href?.startsWith("#/") ? `<span class="suite-side-open" data-panel-full-page>
      <a class="icon-btn suite-side-open-icon" href="${esc(href)}" aria-label="${esc(openLabel)}" title="${esc(openLabel)}">
        <i class="ti ti-external-link" aria-hidden="true"></i></a>
      </span>` : "";
    const doc = this.documentInfo(number);
    const titleText = String(title ?? "").trim();
    const prefix = doc ? `${doc.type} ${doc.no}` : number;
    const reference = doc ? this.documentNumber(doc.no) : esc(number);
    let headline = titleText;
    if (prefix && headline.startsWith(prefix)) headline = headline.slice(prefix.length);
    if (number && headline.startsWith(number)) headline = headline.slice(number.length);
    headline = headline.replace(/^\s*·\s*/, "").trim();
    if (headline.toLowerCase() === doc?.type.toLowerCase()) headline = "";
    const stepText = esc(this.displayText(nextStep));
    const step = stepText || facets.find(([key]) => key === "Next step")?.[1];
    const facts = owner ? [["Owner", esc(owner)], ...facets.filter(([key]) => key !== "Owner")] : facets;
    const shownFacts = facts.filter(([key, value]) =>
      key !== "Next step" && (!amount || key !== "Amount") && value != null && value !== "");
    const extraFacts = shownFacts.slice(4);
    const more = extraFacts.length ? `<details class="suite-side-more">
      <summary>More details</summary>${this.facets(extraFacts)}</details>` : "";
    const total = amount === "" || amount == null || amount === "—" ? "" :
      /^[-+]?\d+(?:\.\d+)?$/.test(String(amount)) ? this.money(amount) : this.displayText(amount);
    const itemSection = items ? itemsLabel ? this.formSection(itemsLabel, items) : items : "";
    const activityBody = Array.isArray(activity) ? activity.length ? this.historyTable(activity) : "" : activity;
    const activitySection = activityBody ? this.formSection("History", activityBody) : "";
    const actions = document.createElement("template");
    actions.innerHTML = footer.trim();
    const hasActions = this.panelHasActions(actions.content);
    const slot = hasActions || actions.content.querySelector("[id], [role]") || actions.content.textContent.trim()
      ? `<div class="suite-side-actions">${footer}</div>` : "";
    return `<${tag} class="suite-side${modal ? " suite-side-modal" : ""}" id="${esc(id)}" aria-labelledby="${esc(id)}-title">
      <header class="suite-side-head">
        <div class="suite-side-heading">
          <div class="suite-side-reference">
            ${headline && reference ? `<div class="suite-side-number">${reference}</div>` : ""}
            <h2 id="${esc(id)}-title" tabindex="-1">${headline ? esc(headline) : reference}</h2>
            <div class="suite-side-header-actions">${fullPage}
              <button class="icon-btn suite-side-close" data-close-panel type="button" aria-label="Close panel"><i class="ti ti-x" aria-hidden="true"></i></button>
            </div>
          </div>
          ${status || step || total ? `<div class="suite-side-state">${status}${step ? `<span class="suite-side-next"${stepText ? ` title="${stepText}"` : ""}>${step}</span>` : ""}
            ${total ? `<strong class="suite-side-amount">${esc(total)}</strong>` : ""}</div>` : ""}
        </div>
        ${this.facets(shownFacts.slice(0, 4))}${controls}</header>
      <div class="suite-side-body">${more}${itemSection || insight || activitySection ? `<div class="suite-record-layout">
        ${itemSection}${panels}${insight || ""}${activitySection}</div>` : panels || this.recordEmpty("Details are unavailable.")}</div>
      ${hasActions ? `<footer class="suite-side-foot">${slot}</footer>` : slot}
    </${tag}>`;
  },

  panelHasActions(root) {
    return [...root.querySelectorAll("button, a[href], input:not([type=hidden]), select, textarea, summary")].some((control) => {
      const hidden = control.closest("[hidden]");
      return !(hidden && root.contains(hidden)) && !control.closest("[data-panel-full-page]");
    });
  },

  syncPanelFooter(panel) {
    const footer = panel.querySelector(":scope > .suite-side-foot");
    const slot = footer?.querySelector(":scope > .suite-side-actions") || panel.querySelector(":scope > .suite-side-actions");
    if (!slot) return;
    const hasActions = this.panelHasActions(slot);
    if ((slot.parentElement === footer) === hasActions) return;
    if (footer) {
      footer.replaceWith(slot);
    } else {
      const bar = document.createElement("footer");
      bar.className = "suite-side-foot";
      slot.replaceWith(bar);
      bar.append(slot);
      this.compactPanelActions(slot);
    }
  },

  compactPanelActions(footer) {
    if (!footer) return;
    for (const group of [footer, ...footer.querySelectorAll(".btn-row, .decision-bar-actions, .suite-form-actions")]) {
      const buttons = [...group.children].filter((child) => child.matches("a.btn, button.btn"));
      const primary = buttons.filter((button) => button.classList.contains("btn-primary"));
      const main = primary.length === 1 ? primary[0] : null;
      const extra = buttons.filter((button) => button !== main).slice(2);
      if (!extra.length) continue;
      extra[0].insertAdjacentHTML("beforebegin", this.overflowActions(""));
      extra[0].previousElementSibling.querySelector(".suite-overflow-body").append(...extra);
    }
  },

  recordEmpty(text) {
    return `<p class="suite-record-empty">${escapeHtml(text)}</p>`;
  },

  refreshPanel(panel, options) {
    const hadFocus = panel.contains(document.activeElement);
    const template = document.createElement("template");
    template.innerHTML = this.sidePanel({ ...options, modal: panel.tagName === "DIALOG" });
    for (const child of [...panel.children]) {
      if (child.id !== "toastHost") child.remove();
    }
    panel.prepend(...template.content.firstElementChild.children);
    if (panel.panelBinding) this.bindPanel(panel, { ...panel.panelBinding, focus: hadFocus });
    if (typeof WorkRecommendations !== "undefined") WorkRecommendations.attachPreview(panel, options.href);
  },

  listRow(target) {
    return target?.closest("[data-dash-row], [data-row-key], .cx-queue-row");
  },

  rowOpener(target) {
    const row = this.listRow(target);
    if (!row) return null;
    const interactive = target.closest("button, a, input, select, textarea, label, summary");
    if (interactive && !interactive.matches("[data-row-open], .dash-row-action")) return null;
    if (row.matches("[data-dash-row]") && !row.querySelector("[data-row-open]")) return null;
    if (row.matches("[data-row-key]") && !interactive && !row.closest("[data-open-rows]")) return null;
    return row;
  },

  panelHasChanges(panel) {
    return [...panel.querySelectorAll("form input, form select, textarea, input[form], select[form]")].some((field) => {
      if (field.matches("[readonly], [type=hidden], [type=search], [type=button], [type=submit], [type=reset], [data-check-all], [data-check-row]")) return false;
      if (field.type === "file") return field.files.length > 0;
      if (field.matches("[type=checkbox], [type=radio]")) return field.checked !== field.defaultChecked;
      if (field.tagName !== "SELECT") return field.value !== field.defaultValue;
      const options = [...field.options];
      const defaults = options.filter((option) => option.defaultSelected);
      const selected = field.multiple || field.size > 1 ? defaults : [defaults.at(-1) || options.find((option) => !option.matches(":disabled"))];
      return options.some((option) => option.selected !== selected.includes(option));
    });
  },

  bindPanel(panel, { opener, onClose, focus = true } = {}) {
    panel.panelBinding = { opener, onClose };
    panel.panelFooterObserver?.disconnect();
    this.syncPanelFooter(panel);
    const slot = panel.querySelector(":scope > .suite-side-actions, :scope > .suite-side-foot");
    if (slot) {
      const observer = panel.panelFooterObserver = new MutationObserver((records) => {
        if (records.some(({ target }) => target.closest?.(".suite-side-foot, .suite-side-actions"))) this.syncPanelFooter(panel);
      });
      observer.observe(panel, { subtree: true, childList: true, attributes: true, attributeFilter: ["hidden"] });
    }
    const dialog = panel.tagName === "DIALOG";
    const rowPanel = dialog && (panel.hasAttribute("data-row-panel") || !panel.open &&
      !opener?.closest(".suite-side, dialog") && Boolean(this.listRow(opener)));
    const afterPermission = (permission, proceed) => permission instanceof Promise
      ? permission.then((allowed) => allowed !== false && panel.isConnected && proceed())
      : permission !== false && panel.isConnected && proceed();
    const close = (restoreFocus = true) => panel.isConnected && afterPermission(onClose?.(), () => {
      panel.panelFooterObserver?.disconnect();
      this.moveToasts(panel);
      if (rowPanel && panel.matches(":popover-open")) panel.hidePopover();
      if (dialog && panel.open) panel.close();
      panel.remove();
      if (restoreFocus && opener?.isConnected) opener.focus({ preventScroll: true });
      return true;
    });
    const canDismiss = () => {
      if (document.querySelector(".suite-confirm[open]") ||
          panel.querySelector(":is(.confirm-inline, dialog[open], [role=alertdialog]):not([hidden], [hidden] *)")) return false;
      // These editors check their own draft and save state in onClose.
      return !dialog || panel.matches("#config-rule-editor, #configuration-editor") ||
        Boolean(panel.querySelector("[data-automation-edit]")) || !this.panelHasChanges(panel) ||
        this.confirmAction({ title: "Discard changes?", confirmLabel: "Discard", danger: true });
    };
    const requestClose = (restoreFocus = true) => afterPermission(canDismiss(), () => close(restoreFocus));
    panel.requestPanelClose = requestClose;
    panel.querySelector("[data-close-panel]").onclick = (event) => event.isTrusted ? requestClose() : close();
    panel.querySelectorAll("[data-panel-cancel]").forEach((button) => { button.onclick = () => requestClose(); });
    this.compactPanelActions(panel.querySelector(".suite-side-actions"));
    const full = panel.querySelector("[data-panel-full-page] a");
    if (full) full.onclick = (event) => {
      if (full.hash === window.location.hash) {
        event.preventDefault();
        requestClose();
        return;
      }
      const permission = canDismiss();
      if (permission === true) this.moveToasts(panel);
      else {
        event.preventDefault();
        afterPermission(permission, () => {
          this.moveToasts(panel);
          window.location.hash = full.hash;
        });
      }
    };
    panel[dialog ? "oncancel" : "onkeydown"] = (event) => {
      if (dialog || event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        requestClose();
      }
    };
    if (dialog && !rowPanel) {
      const outside = (event) => {
        if (event.target !== panel) return false;
        const { left, right, top, bottom } = panel.getBoundingClientRect();
        return event.clientX < left || event.clientX >= right || event.clientY < top || event.clientY >= bottom;
      };
      let pressedOutside = false;
      panel.onpointerdown = (event) => { pressedOutside = outside(event); };
      panel.onclick = (event) => {
        if (pressedOutside && outside(event)) requestClose();
        pressedOutside = false;
      };
      if (!panel.open) panel.showModal();
    } else if (rowPanel && !panel.open) {
      panel.dataset.rowPanel = "";
      panel.setAttribute("popover", "manual");
      panel.show();
      panel.showPopover();
    }
    if (focus && (dialog || opener)) panel.querySelector("h2").focus({ preventScroll: true });
    return () => close();
  },

  /**
   * A panel put on document.body outlives the page under it: close it (with `close`, the one bindPanel returns, so no
   * "Discard changes?" is asked of a page already gone) when the person goes to another page. Returns what drops the
   * listener, for when the panel closes by itself.
   */
  closeOnLeave(close) {
    const leaving = new AbortController();
    window.addEventListener("hashchange", () => {
      leaving.abort();
      close();
    }, { signal: leaving.signal });
    return () => leaving.abort();
  },

  openPreview(host, options, binding) {
    const previous = host.querySelector(".suite-side-modal[data-record-preview]");
    if (previous && (!binding?.opener || !previous.contains(binding.opener))) {
      previous.panelFooterObserver?.disconnect();
      this.moveToasts(previous);
      previous.remove();
    }
    host.insertAdjacentHTML("beforeend", this.sidePanel({ ...options, modal: true }));
    const panel = host.lastElementChild;
    panel.dataset.recordPreview = "";
    this.bindPanel(panel, binding);
    if (typeof WorkRecommendations !== "undefined") WorkRecommendations.attachPreview(panel, options.href);
    return panel;
  },

  insight({ recommendation = false, ...content } = {}) {
    const brief = this.insightContent(content);
    if (!brief) return "";
    const heading = `<span class="suite-insight-label"><i class="ti ti-sparkles" aria-hidden="true"></i>
      AI insight${recommendation ? '<span class="suite-insight-kind">· Recommendation</span>' : ""}</span>`;
    return `<div class="suite-insight">${heading}${brief}</div>`;
  },

  insightContent({ title = "", summary = "", points = [], rows = [], details = "", supporting = [], card = false }) {
    const evidence = this.insightEvidence(details);
    const figures = rows.filter(([, value]) => value != null && value !== "");
    const otherFigures = [];
    const notes = [...new Set([summary, ...points].flatMap((text) => this.insightNotes(text, figures)))];
    for (const row of evidence.rows) figures.push(row);
    const otherNotes = [...new Set([...supporting, ...evidence.prose].flatMap((text) => this.insightNotes(text, otherFigures, true)))];
    if (!title && !notes.length && !figures.length && !otherNotes.length && !otherFigures.length && !evidence.html) return "";
    const headline = title || notes.shift() || otherNotes.shift() || "Recorded evidence";
    const bulletList = (items) => items.length ? `<ul class="suite-insight-points">${items.map((item) =>
      `<li>${this.documentText(item)}</li>`).join("")}</ul>` : "";
    const allNotes = [...new Set([...notes, ...otherNotes])].filter((line) => line !== headline);
    const preview = allNotes.slice(0, 3);
    const allRows = [...new Map([...figures, ...otherFigures].map((row) => [JSON.stringify(row), row])).values()];
    const more = bulletList(allNotes.slice(3)) + this.insightTable(allRows.slice(4)) + evidence.html;
    return `<div class="${card ? "ai-card-head" : "suite-insight-summary"} suite-insight-headline" title="${escapeHtml(headline)}"><strong>${this.documentText(headline)}</strong></div>
      ${card && preview.length ? `<div class="ai-card-text">${bulletList(preview)}</div>` : bulletList(preview)}
      ${this.insightTable(allRows.slice(0, 4))}${this.insightMore(more)}`;
  },

  insightNotes(text, rows, supporting = false) {
    const groups = tidyMoney(text).split(/\s+•\s+|\r?\n/);
    return groups.flatMap((group) => {
      const parts = group.split(/\s+·\s+|[,;]\s+(?=(?:needed|on hand|to buy|price|saving|days)\b)|(?<=[.!?])(?<!\b(?:Pvt|Ltd|Inc|No|Rs|Dr|Mr|Ms)\.)\s+(?=[A-Z₹\d])/i)
        .map((part) => part.trim()).filter(Boolean);
      const facts = [];
      const notes = parts.map((part) => this.insightSentence(part, facts)).filter(Boolean);
      const item = (supporting || groups.length > 1) && parts.length > 1 &&
        facts.some(([key]) => /^(?:Asked|On hand|To buy|Ordered|Received so far|Still short|Above market)/.test(key)) &&
        notes[0] === parts[0] ? notes.shift() : "";
      rows.push(...facts.map(([key, value]) => [item ? `${item} · ${key}` : key, value]));
      return notes;
    });
  },

  INSIGHT_NUMBER: String.raw`[-−]?\d[\d,]*(?:\.\d+)?`,
  INSIGHT_MONEY: String.raw`[-−]?₹\s*[-−]?\d[\d,]*(?:\.\d+)?(?:\s*(?:Cr|[KL])\b)?`,
  INSIGHT_DAYS: String.raw`\d[\d,]*(?:\.\d+)?(?:[–-]\d+)?\s+(?:(?:working|calendar|business)\s+)?days?\b`,

  insightSentence(line, rows) {
    const quantity = this.INSIGHT_NUMBER + String.raw`(?:\s+[a-z][a-z/³²\d]*)?`;
    const label = "asked for|asked|needed|on hand|on order|to buy|from stock|stock left|extra needed|net need|gross need|still short|set aside|available now|available|ordered|received so far|confirmed|left to confirm|remaining";
    const headed = new RegExp(`^(${label})(?:\\s*:\\s*|\\s+)(${quantity})[.!?]?$`, "i").exec(line);
    const trailing = new RegExp(`^(${quantity})\\s+(${label})[.!?]?$`, "i").exec(line);
    if (headed || trailing) {
      const key = (headed ? headed[1] : trailing[2]).toLowerCase();
      rows.push([this.sentenceCase(key), headed ? headed[2] : trailing[1]]);
      return "";
    }
    const mrp = new RegExp(`^The MRP run found a net need of (${quantity}) from a gross need of (${quantity})[.!?]?$`, "i").exec(line);
    if (mrp) {
      rows.push(["Net need", mrp[1]], ["Gross need", mrp[2]]);
      return line;
    }
    const ordered = new RegExp(`^(${quantity}) ordered at (${this.INSIGHT_MONEY}) per unit[.!?]?$`, "i").exec(line);
    if (ordered) {
      rows.push(["Ordered", ordered[1]], ["Price per unit", ordered[2]]);
      return line;
    }
    const onHand = new RegExp(`^(.+?) has (${quantity}) free at the selected location[.!?]?$`, "i").exec(line);
    if (onHand) {
      rows.push([`Free stock · ${onHand[1]}`, onHand[2]]);
      return line;
    }
    const named = new RegExp(`^(price(?: per unit)?|unit price|market price|estimated saving|saving|days|lead time)(?:\\s*:\\s*|\\s+)(${this.INSIGHT_MONEY}|${this.INSIGHT_DAYS}|${this.INSIGHT_NUMBER})[.!?]?$`, "i").exec(line);
    if (named) {
      rows.push([this.sentenceCase(named[1]), named[2]]);
      return "";
    }
    const waited = new RegExp(`^The oldest has waited (${this.INSIGHT_DAYS})[.!?]?$`, "i").exec(line);
    if (waited) {
      rows.push(["Time waiting", waited[1]]);
      return line;
    }
    const moneyAtStart = new RegExp(`^(${this.INSIGHT_MONEY}) (per unit above market|actual|committed|budget)[.!?]?$`, "i").exec(line);
    if (moneyAtStart) {
      const key = moneyAtStart[2].toLowerCase();
      rows.push([key === "per unit above market" ? "Above market per unit" : this.sentenceCase(key), moneyAtStart[1]]);
      return "";
    }
    const discount = new RegExp(`^(Pay by .+?) to receive a discount of (${this.INSIGHT_MONEY})[.!?]?$`, "i").exec(line);
    if (discount) {
      rows.push(["Discount", discount[2]]);
    }
    return line;
  },

  insightPlainText(node) {
    const copy = node.cloneNode(true);
    copy.querySelectorAll(".document-number:not(a)").forEach((doc) => doc.replaceWith(doc.querySelector(".doc-no")?.textContent || doc.textContent));
    copy.querySelectorAll("br").forEach((br) => br.replaceWith("\n"));
    return copy.textContent.trim();
  },

  insightEvidence(html) {
    const template = document.createElement("template");
    template.innerHTML = html;
    const prose = [], rows = [];
    for (const child of [...template.content.children]) {
      const facts = child.matches("dl.facts, dl.suite-facets") ? [child] : [...child.querySelectorAll(":scope > dl.facts")];
      for (const list of facts) {
        for (const key of list.querySelectorAll("dt")) {
          const value = key.nextElementSibling;
          if (!value?.matches("dd")) continue;
          const recorded = this.insightPlainText(value);
          if (!this.FIGURE.test(recorded) && !new RegExp(`^(?:${this.INSIGHT_MONEY}|${this.INSIGHT_DAYS})$`, "i").test(recorded)) continue;
          rows.push([key.textContent.trim(), recorded]);
          if (list !== child || key.matches("[id]") || value.matches("[id]") || value.querySelector("a, button, input, [id]")) continue;
          if (key.parentElement !== list && key.parentElement.children.length === 2) key.parentElement.remove();
          else { key.remove(); value.remove(); }
        }
        if (list === child && !list.children.length && !list.matches("[id], [aria-label]")) list.remove();
      }
      const paragraphs = child.matches("p") ? [child] : child.matches("ul.u-list") ? [...child.children] : [];
      if (!paragraphs.length || child.matches("[id], [aria-label]") ||
          paragraphs.some((part) => part.matches("[id]") || part.querySelector("a, button, input, select, textarea, [id]"))) continue;
      prose.push(...paragraphs.map((paragraph) => this.insightPlainText(paragraph).replace(/\s+/g, " ")));
      child.remove();
    }
    return { prose, rows, html: template.innerHTML.trim() };
  },

  insightTable(rows) {
    return rows.length ? `<table class="suite-insight-figures"><tbody>${rows.map(([label, value]) =>
      `<tr><th scope="row">${this.documentText(label)}</th><td>${this.documentText(value)}</td></tr>`).join("")}</tbody></table>` : "";
  },

  insightMore(body = "") {
    return body ? `<details class="suite-insight-evidence">
      <summary class="suite-insight-more"><span>More</span><span>Less</span> <i class="ti ti-chevron-down" aria-hidden="true"></i></summary>
      <div class="suite-insight-details">${body}</div></details>` : "";
  },

  stockInsight({ lines = [], trigger, triggerLabel, triggered_at, created_at, as_of, rule_version, rule, reason } = {}) {
    const words = { manual: "Store team", import: "ERP upload", mrp: "MRP", reorder: "Reorder point",
      auto: "Autopilot", job: "Scheduled run", schedule: "Scheduled run", event: "Stock changed", change: "Demand changed" };
    const source = triggerLabel || words[trigger] || trigger;
    const date = triggered_at || created_at || as_of;
    const timing = date && (/^\d{4}-\d{2}-\d{2}$/.test(date) ? this.date(date) : this.dateTime(date));
    const check = this.ruleWords(rule_version || rule || "");
    const row = (line) => [
      ["Asked", line.need_qty ?? line.requested_qty ?? line.qty],
      ["From stock", line.counted_qty ?? line.from_stock ?? line.stock_used],
      ["Stock left", line.stock_left ?? line.free_after],
      ["Extra needed", line.uncovered ?? line.short_qty ?? line.buy_qty],
    ].filter(([, value]) => value != null).map(([label, value]) => [
      label, [formatQty(value), line.uom && this.unit(line.uom)].filter(Boolean).join(" "),
    ]);
    const figures = lines.map((line) => ({ name: line.item_name || line.name || line.description, facts: row(line) }))
      .filter(({ facts }) => facts.length);
    const first = figures[0];
    const points = [reason, check, [source, timing].filter(Boolean).join(" · ")].filter(Boolean);
    const details = figures.slice(1).map(({ name, facts }) => `<section class="suite-insight-item">
      ${name ? `<strong>${this.documentText(name)}</strong>` : ""}${this.insightTable(facts)}</section>`).join("");
    return this.insight({ title: first?.name || (first || points.length ? "Stock check" : ""), points, rows: first?.facts, details });
  },

  timeline(items) {
    return `<ol class="suite-timeline">${items.map(({ title, date, detail }) =>
      `<li><div><strong>${this.documentText(title)}</strong>${detail ? `<div class="cell-muted">${this.documentText(detail)}</div>` : ""}</div>
        ${date ? `<time>${escapeHtml(this.date(date))}</time>` : ""}</li>`).join("")}</ol>`;
  },

  /** The History table (When, Who, What, oldest first) of `items` [{title, date?, who?, detail?}], for a side panel; `detail` goes under the What. */
  historyTable(items) {
    const events = items.map(({ title, date, detail, who }) => ({ at: date, who: who || "—", what: title, detail: detail && detail !== who ? detail : "" }))
      .sort((a, b) => String(a.at || "").localeCompare(String(b.at || "")));
    return typeof DocTimeline === "undefined" ? this.timeline(items) : DocTimeline.table(events, "Nothing has happened yet.");
  },

  formSection(title, body) {
    return `<section class="suite-form-section">${title ? `<h3>${escapeHtml(title)}</h3>` : ""}${body}</section>`;
  },

  formActions({ primary, secondary = "" }) {
    return `<div class="suite-form-actions">${secondary}${primary}</div>`;
  },

  bindTypeAhead(input, list, options, { onChoose } = {}) {
    list.id = `typeAhead-${this.nextPickerId = (this.nextPickerId || 0) + 1}`;
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-controls", list.id);
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", input.labels[0]?.textContent.trim() || "Choices");
    let matches = [];
    let active = -1;
    const close = () => {
      list.hidden = true;
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
    };
    const open = () => {
      const words = input.value.trim().toLowerCase().split(/\s+/);
      matches = options().filter(({ label, search = label }) => words.every((word) => search.toLowerCase().includes(word))).slice(0, 20);
      active = -1;
      input.removeAttribute("aria-activedescendant");
      list.innerHTML = matches.map(({ label, detail }, i) => `<li id="${list.id}-${i}" role="option" aria-selected="false" data-choice="${i}">
        <span>${escapeHtml(label)}</span>${detail ? `<small>${escapeHtml(detail)}</small>` : ""}</li>`).join("")
        || '<li role="presentation" class="cell-muted">No matching items</li>';
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
    };
    const choose = (index) => {
      if (!matches[index]) return;
      input.value = matches[index].label;
      if (onChoose) onChoose(matches[index]);
      else input.dispatchEvent(new Event("input", { bubbles: true }));
      close();
    };
    close();
    input.addEventListener("focus", open);
    input.addEventListener("input", () => { if (document.activeElement === input) open(); });
    input.addEventListener("blur", close);
    list.addEventListener("mousedown", (event) => event.preventDefault());
    list.addEventListener("click", (event) => {
      const option = event.target.closest("[data-choice]");
      if (option) choose(Number(option.dataset.choice));
    });
    input.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !list.hidden) {
        event.preventDefault();
        close();
      } else if (event.key === "Enter" && !list.hidden && (active >= 0 || matches.length === 1)
        && (active >= 0 || input.value !== matches[0].label)) {
        event.preventDefault();
        choose(Math.max(active, 0));
      } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        if (list.hidden) open();
        if (!matches.length) return;
        const delta = event.key === "ArrowDown" ? 1 : -1;
        active = active < 0 && delta < 0 ? matches.length - 1 : (active + delta + matches.length) % matches.length;
        list.querySelector('[aria-selected="true"]')?.setAttribute("aria-selected", "false");
        const option = list.children[active];
        option.setAttribute("aria-selected", "true");
        input.setAttribute("aria-activedescendant", option.id);
        option.scrollIntoView({ block: "nearest" });
      }
    });
    return Object.assign(() => { if (!list.hidden) open(); }, { close });
  },

  fieldError(input, message = "") {
    const id = input.dataset.fieldError;
    let error = id && document.getElementById(id);
    if (!error && message) {
      error = document.createElement("span");
      error.id = `fieldError-${this.nextErrorId = (this.nextErrorId || 0) + 1}`;
      error.className = "field-error suite-field-error";
      error.setAttribute("aria-live", "polite");
      input.after(error);
      input.dataset.fieldError = error.id;
      input.setAttribute("aria-describedby", [input.getAttribute("aria-describedby"), error.id].filter(Boolean).join(" "));
    }
    if (error) error.textContent = message;
    if (message) input.setAttribute("aria-invalid", "true");
    else input.removeAttribute("aria-invalid");
  },

  skeletonRows(rows, label) {
    return `<div class="suite-skeleton">${this.loadingState(rows, label)}</div>`;
  },

  tooltip(text) {
    const id = `suite-tooltip-${this.nextTooltipId = (this.nextTooltipId || 0) + 1}`;
    return `<span class="suite-tooltip" tabindex="0" aria-label="More information" aria-describedby="${id}">
      <i class="ti ti-info-circle" aria-hidden="true"></i><span id="${id}" role="tooltip">${escapeHtml(text)}</span></span>`;
  },

  /** A bordered surface with a header, a body and an optional footer. All parts are markup the caller escaped. */
  card({ title = "", sub = "", body = "", actions = "", foot = "", cls = "", id = "", info = "" } = {}) {
    if (cls === "dashboard-recommendations") {
      return this.recommendationBlock({ title, count: /^\d[\d,]*/.exec(sub)?.[0], body, foot });
    }
    return `<section class="card ${cls}"${id ? ` id="${escapeHtml(id)}"` : ""}>
      ${title ? `<div class="card-head"><div><h2 class="card-title">${title}${info ? " " + this.info(info) : ""}</h2>${sub ? `<p class="card-sub">${sub}</p>` : ""}</div>${actions ? `<div class="card-actions">${actions}</div>` : ""}</div>` : ""}
      <div class="card-body">${body}</div>
      ${foot ? `<div class="card-foot">${foot}</div>` : ""}
    </section>`;
  },

  recommendationBlock({ title = "Recommendations", count, body, foot = "" }) {
    return `<section class="card dashboard-recommendations">
      <div class="card-head"><h2 class="card-title"><i class="ti ti-sparkles" aria-hidden="true"></i> ${title}</h2>
        ${count == null ? "" : `<span class="card-sub">${escapeHtml(count)} new</span>`}</div>
      <div class="card-body">${body}</div>${foot ? `<div class="card-foot">${foot}</div>` : ""}
    </section>`;
  },

  STAGE_MARKS: { done: "✓", blocked: "✕", waiting: "", todo: "" },

  /**
   * Where a case is, one segment per stage: done, current, waiting, blocked or not started. Each stage may link to its
   * record. `note` is the sentence under the strip ("Now: …").
   */
  stageStrip({ stages = [], label = "Where this case is", note = "", bare = false, compact = false } = {}) {
    const items = stages.map((s, i) => {
      const state = ["done", "current", "waiting", "todo", "blocked"].includes(s.state) ? s.state : "todo";
      const mark = state === "done" ? "✓" : state === "blocked" ? "✕" : String(i + 1);
      const body = `<span class="stage-mark" aria-hidden="true">${mark}</span>
        <span class="stage-body"><span class="stage-name">${escapeHtml(s.name || "")}</span>${s.meta ? `<span class="stage-meta">${escapeHtml(s.meta)}</span>` : ""}</span>`;
      return s.href
        ? `<a class="stage stage-${state}${s.current ? " stage-current" : ""}" href="${escapeHtml(s.href)}"${state === "current" ? ' aria-current="step"' : ""}>${body}</a>`
        : `<span class="stage stage-${state}${s.current ? " stage-current" : ""}"${state === "current" ? ' aria-current="step"' : ""}>${body}</span>`;
    }).join("");
    return `<div class="stage-strip${bare ? " is-bare" : ""}${compact ? " is-compact" : ""}"><div role="group" aria-label="${escapeHtml(label)}" style="display:flex;flex:1;min-width:0;">${items}</div></div>
      ${note ? `<div class="stage-note"><strong>Now:</strong> ${note}</div>` : ""}`;
  },

  /**
   * The rule, its version and the numbers behind a calculated figure. A calculated number never carries a confidence
   * percentage: it carries the rule that made it and the inputs it used. `rows` is [[label, value], …] (escaped here).
   */
  why({ title = "How this is worked out", rule = "", rows = [], note = "" } = {}) {
    return Why.render({ title, rule, rows, note });
  },

  /**
   * One compact suggestion: what it noticed, the evidence, and Accept or Dismiss for a person. It is markup only; the
   * screen wires the two buttons. It never changes a price, a ranking or a quantity by itself.
   */
  aiCard({ title = "Suggested by AI", label = "AI insight", text = "", evidence = "", acceptId = "", dismissId = "", acceptLabel = "Accept", dismissLabel = "Dismiss" } = {}) {
    const template = document.createElement("template");
    template.innerHTML = text;
    const brief = template.content.querySelector(".work-recs-brief");
    const advice = template.content.querySelector(".work-recs-advice");
    const summary = this.insightPlainText(brief || template.content);
    const full = advice && this.insightPlainText(advice);
    const keepMarkup = template.content.querySelector("a, button, [id], [style*='pre-wrap']");
    const content = this.insightContent({ title, summary, supporting: full && full !== summary ? [full] : [],
      details: (keepMarkup ? text : "") + evidence, card: true });
    return `<div class="ai-card" role="note">
      <div class="ai-card-body">
        <div class="ai-card-label"><i class="ti ti-sparkles" aria-hidden="true"></i> ${escapeHtml(label || "AI insight")}</div>
        ${content}
        ${acceptId || dismissId ? `<div class="ai-card-actions">
          ${acceptId ? `<button type="button" class="btn btn-sm btn-primary" id="${escapeHtml(acceptId)}">${escapeHtml(acceptLabel)}</button>` : ""}
          ${dismissId ? `<button type="button" class="btn btn-sm btn-secondary" id="${escapeHtml(dismissId)}">${escapeHtml(dismissLabel)}</button>` : ""}
        </div>` : ""}
      </div>
    </div>`;
  },

  /** The one place a screen's decision lives. `actions` is markup (buttons with ids for the screen to wire). */
  decisionBar({ note = "", actions = "", fields = "", sticky = false, label = "Decision" } = {}) {
    return `<div class="decision-bar${sticky ? " is-sticky" : ""}" role="group" aria-label="${escapeHtml(label)}">
      ${note ? `<div class="decision-bar-note">${note}</div>` : ""}${fields}
      <div class="decision-bar-actions">${actions}</div>
    </div>`;
  },

  /**
   * "Are you sure? Yes / Not yet" in place of a button, for the few actions that cannot be taken back (approve, send, award).
   * The button steps aside, the pair takes its place, focus moves to "Not yet" (the safe answer), Escape is "Not yet" and
   * focus goes back to the button. Both answers are off while `onYes` runs; if it throws, the message is shown in words
   * beside the pair and the pair stays for another try. Call it from the button's click handler.
   */
  confirmInline(button, { question = "Are you sure?", yesLabel = "Confirm", noLabel = "Cancel", yesId = "", noId = "", onYes } = {}) {
    // the owner's wording everywhere: Confirm or Cancel, never Yes / Not yet
    if (/^yes/i.test(yesLabel)) yesLabel = "Confirm";
    if (/^(no|not yet)$/i.test(noLabel)) noLabel = "Cancel";
    if (!button || button.dataset.confirming) return null;
    button.dataset.confirming = "1";
    // ids for tests and scripts: the button's own id plus Yes / No
    if (!yesId && button.id) yesId = `${button.id}Yes`;
    if (!noId && button.id) noId = `${button.id}No`;
    const group = document.createElement("span");
    group.className = "btn-row confirm-inline";
    group.setAttribute("role", "group");
    group.setAttribute("aria-label", question);
    group.innerHTML = `<span class="confirm-inline-q">${escapeHtml(question)}</span>
      <button type="button" class="btn btn-sm btn-primary"${yesId ? ` id="${escapeHtml(yesId)}"` : ""}>${escapeHtml(yesLabel)}</button>
      <button type="button" class="btn btn-sm"${noId ? ` id="${escapeHtml(noId)}"` : ""}>${escapeHtml(noLabel)}</button>
      <span class="u-danger u-text-sm confirm-inline-err" role="alert"></span>
      <span class="sr-only" role="status" aria-live="polite"></span>`;
    const [yes, no] = group.querySelectorAll("button");
    const err = group.querySelector(".confirm-inline-err");
    const live = group.querySelector('[role="status"]');
    let running = false;
    const close = (refocus = true) => {
      group.remove();
      delete button.dataset.confirming;
      if (!button.isConnected) return;
      button.style.display = "";
      if (refocus && !button.hidden) button.focus();
    };
    group.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !running) { e.preventDefault(); e.stopPropagation(); close(); }
    });
    no.addEventListener("click", () => { if (!running) close(); });
    yes.addEventListener("click", async () => {
      if (running) return;
      running = true;
      yes.disabled = true;
      no.disabled = true;
      err.textContent = "";
      try {
        await onYes();
        if (group.isConnected) close(false);
      } catch (e) {
        err.textContent = (e && e.message) || "That did not work. Try again.";
        yes.disabled = false;
        no.disabled = false;
        yes.focus();
      } finally {
        running = false;
      }
    });
    button.style.display = "none"; // not `hidden`: a screen may show or hide the button itself meanwhile
    button.after(group);
    no.focus();
    // said after it is on the page, so a screen reader announces it
    setTimeout(() => { live.textContent = `${question} Choose ${yesLabel} or ${noLabel}.`; }, 50);
    return group;
  },

  /** The side panel: where this record came from, and what it made. One entry per step, oldest first. */
  tracePanel({ title = "Trace", rows = [], foot = "" } = {}) {
    return `<aside class="trace-aside" aria-label="${escapeHtml(title)}">
      <div class="trace-aside-head"><h2>${escapeHtml(title)}</h2></div>
      <ol class="trace-list">${rows.map((r) => `<li class="trace-entry ${r.state ? `is-${escapeHtml(r.state)}` : ""}">
        <span class="trace-dot" aria-hidden="true"></span>
        <div class="trace-body">
          <div class="trace-who">${r.href ? `<a href="${escapeHtml(r.href)}">${escapeHtml(r.who || r.what || "")}</a>` : escapeHtml(r.who || r.what || "")}</div>
          ${r.role || r.when ? `<div class="trace-role">${escapeHtml([r.role, r.when].filter(Boolean).join(" · "))}</div>` : ""}
          ${r.what && r.who ? `<div class="trace-what">${escapeHtml(r.what)}</div>` : ""}
          ${r.diff ? `<div class="trace-diff">${escapeHtml(r.diff)}</div>` : ""}
        </div></li>`).join("")}</ol>
      ${foot ? `<div class="card-foot">${foot}</div>` : ""}
    </aside>`;
  },

  /** A screen or list with nothing in it: what is missing, and the next step. */
  emptyState({ title = "Nothing here yet", text = "", next = "", actions = "", icon = "ti-inbox", compact = false } = {}) {
    return `<div class="state${compact ? " is-compact" : ""}">
      <div class="state-icon"><i class="ti ${escapeHtml(icon)}" aria-hidden="true"></i></div>
      <strong class="state-title">${escapeHtml(title)}</strong>
      ${text || next ? `<p class="state-text">${text}${next ? `${text ? " " : ""}Next: ${next}` : ""}</p>` : ""}
      ${actions ? `<div class="state-actions">${actions}</div>` : ""}
    </div>`;
  },

  /**
   * A page the person may not open: say so in words, name what is missing, and give a way back. `error` is a failed
   * `API.getJSON` (its `detail` and `permission` come from the server). Use it where a screen would otherwise say
   * "could not load".
   */
  noAccess({ what = "this page", error = null } = {}) {
    const detail = typeof error?.detail === "string" && (!error.permission || !error.detail.includes(error.permission)) ? error.detail : "";
    const text = [escapeHtml(detail), "Ask your administrator if you need access."].filter(Boolean).join(" ");
    return this.emptyState({
      title: `You do not have access to ${what}`,
      text,
      icon: "ti-lock",
      actions: '<a class="btn btn-sm" href="#/my-work">Back to My work</a>',
    });
  },

  /** While a page waits for the server: a quiet skeleton, so nothing jumps when the figures arrive. */
  loadingState(rows = 3, label = "Loading…") {
    return `<div class="state-loading" role="status"><span class="sr-only">${escapeHtml(label)}</span>
      ${Array.from({ length: rows }, (_, i) => `<div class="skeleton-line w-${i % 3 === 0 ? 80 : i % 3 === 1 ? 60 : 40}"></div>`).join("")}
    </div>`;
  },

  /** A page that could not load: what failed, and the one thing to try. */
  errorState({ title = "This page could not load", text = "Reload the page; if it still fails, tell your administrator.", action = "" } = {}) {
    return `<div class="state is-error" role="alert">
      <div class="state-icon"><i class="ti ti-alert-triangle" aria-hidden="true"></i></div>
      <strong class="state-title">${escapeHtml(title)}</strong>
      <p class="state-text">${escapeHtml(text)}</p>
      ${action ? `<div class="state-actions">${action}</div>` : ""}
    </div>`;
  },

  /**
   * The company's own word for a thing (plant / branch, store / warehouse) once A3 sends it with the person
   * (`GET /api/me` → `labels`). The screen keeps the plain English word as the fallback, so it reads today and
   * changes to the company's word the day the API sends one.
   */
  label(key, fallback) {
    const labels = ((typeof Auth !== "undefined" && Auth.me) || {}).labels || {};
    return escapeHtml(labels[key] || fallback);
  },

  /** A stored rule and its version in words ("mrp v1" → "MRP rule, version 1"); an unknown label is left as stored. */
  ruleWords(raw) {
    return ruleName(String(raw || "").trim());
  },

  /** A meter: how much of a budget or a quantity is used, with the two figures in words. */
  meter({ label = "", value = 0, max = 100, text = "", tone = "" }) {
    const pct = max ? Math.max(0, Math.min(100, (Number(value) / Number(max)) * 100)) : 0;
    return `<div><div class="meter-label"><span>${escapeHtml(label)}</span><span>${escapeHtml(text || `${Math.round(pct)}%`)}</span></div>
      <div class="meter${tone ? ` is-${tone}` : ""}" role="img" aria-label="${escapeHtml(`${label}: ${Math.round(pct)}%`)}"><span style="width:${pct.toFixed(1)}%"></span></div></div>`;
  },

  // ---------------------------------------------------------------- the document page helpers

  /** The approval steps of a request or an order as a timeline: who, in what role, their decision and when. */
  approvalSteps(steps, labels) {
    if (!steps || !steps.length) return "";
    return `<ol class="timeline">${steps.map((s) => {
      const tone = s.status === "waiting" ? "draft" : statusTone(s.status);
      return `<li class="tl-${tone}">
        <div class="tl-head"><span class="tl-who">${escapeHtml(s.name)}</span><span class="badge badge-${tone}">${escapeHtml(labels[s.status] || s.status)}</span></div>
        <div class="tl-meta">${escapeHtml(s.designation || s.role)}${s.stand_in ? ` · ${escapeHtml(s.stand_in)} standing in` : ""}${s.acted_at ? ` · ${this.date(s.acted_at)}` : ""}</div>
        ${s.comment ? `<div class="tl-note">“${escapeHtml(s.comment)}”</div>` : ""}
        ${s.why ? Why.approval(s, { note: s.why }) || Why.render({ reasons: [s.why] }) : ""}
      </li>`;
    }).join("")}</ol>`;
  },

  /** Label and value pairs for the side of a document page. Values are markup the caller has escaped; empty ones are left out. */
  facts(pairs) {
    const rows = pairs.filter(([, v]) => v !== "" && v !== null && v !== undefined);
    return `<dl class="facts facts-stack">${rows.map(([k, v]) => `<div><dt>${escapeHtml(k)}</dt><dd>${this.moneyLabel(v)}</dd></div>`).join("")}</dl>`;
  },

  /** The totals under a document's lines: [label, amount] pairs; the last one is the grand total. Zero tax lines are left out. */
  totals(pairs) {
    const rows = pairs.filter(([label, v], i) => i === pairs.length - 1 || !/GST|cess/i.test(label) || Number(v) !== 0);
    return `<dl class="totals">${rows.map(([label, v], i) => {
      const grand = i === rows.length - 1 ? " grand" : "";
      return `<dt class="${grand}">${escapeHtml(label)}</dt><dd class="${grand}">${this.money(v, true)}</dd>`;
    }).join("")}</dl>`;
  },

  // An amount, a quantity with its unit, or a percentage: "₹1,890", "10 NOS", "18%", "1,274.40"
  FIGURE: /^[-−]?(?:[₹$€£]\s?)?\d[\d,]*(?:\.\d+)?(?:\s?%|\s[A-Za-z]{1,6})?$/,
  FIGURE_COLUMN: /^(?:amount|quantity|qty|unit price|price|value|total|gross amount|net paid|taxable amount|tds|gst|rate|on hand|on order|short)$/i,
  MONEY_COLUMN: /^(?:amount|estimate|gross amount|net paid|to pay|total(?: incl\. GST)?|value|taxable amount|unit price|price)$/i,
  DATE_COLUMN: /^(?:date|due|when|time|deadline|cutoff|need(?:ed)? by|pay by|due on)$|\b(?:date|on|at)\s*$/i,

  isStatusColumn(key, label) {
    return /^(?:status|state)$/i.test(key) || /^status$/i.test(label);
  },

  isDateColumn(key, label) {
    return this.DATE_COLUMN.test(label) || /^(?:date|due|need_by|cutoff|deadline|when)$|_(?:date|on|at)$/.test(key || "");
  },

  /** Below 1,400 px the person column hides; so that its name is still one hover away, it joins the tooltip of the item cell. */
  personOnItem(table, heads, rows) {
    const person = [...heads].findIndex((th) => th.classList.contains("col-person"));
    if (person < 0) return;
    const plain = ["table-sized", "num", "col-center", "table-date", "table-status", "suite-select", "col-person"];
    const item = [...heads].findIndex((th) => !plain.some((name) => th.classList.contains(name)) && th.dataset.column !== "actions");
    if (item < 0) return;
    for (const row of rows) {
      const name = row.children[person].textContent.trim();
      const target = row.children[item].querySelector("[title]") || row.children[item];
      if (name && name !== "—" && !(target.title || "").includes(name)) target.title = [target.title || target.textContent.trim(), name].filter(Boolean).join(" · ");
    }
  },

  /**
   * Which side a column of a table already on the page lines up to: "end" for money and quantities, "center" for dates, status,
   * counts, GSTIN, months and the Action column, "" for text (left). Names the column's label first, then what its values look like.
   */
  valueAlign(th, label, cells, firstLines) {
    if (th.classList.contains("num")) return "end";
    if (th.classList.contains("col-center") || th.classList.contains("table-date") || th.classList.contains("table-status")) return "center";
    const type = this.columnType({ key: th.dataset.column || "", label });
    if (type === "num" || this.FIGURE_COLUMN.test(label)) return "end";
    if (type) return this.columnAlign(type) === "start" ? "" : this.columnAlign(type);
    if (/^actions?$|^next step$/i.test(label)) return "center";
    if (!firstLines.length) return "";
    if (firstLines.every((t) => this.GSTIN_VALUE.test(t))) return "center";
    const pill = (cell) => {
      const mark = cell.querySelector(":scope > .pill, :scope > .badge, :scope > .chip, :scope > .status-chip");
      return mark && mark.textContent.trim() === cell.textContent.trim();
    };
    if (cells.filter((cell) => cell.textContent.trim() && cell.textContent.trim() !== "—").every(pill)) return "center";
    if (firstLines.every((t) => /^\d{1,5}$/.test(t))) return "center"; // a count
    if (firstLines.every((t) => this.FIGURE.test(t))) return "end";
    return "";
  },

  /** Aligns the columns of a table by what they hold (money and quantities right, dates, status and counts centred, text left), and labels each cell with its column (a list stacks into cards on a phone). */
  enhanceTables(root) {
    (root || document).querySelectorAll("table.data-table:not([data-aligned])").forEach((table) => {
      const heads = table.querySelectorAll("thead th");
      const rows = [...table.querySelectorAll("tbody tr")].filter((tr) => tr.children.length === heads.length);
      if (!heads.length || !rows.length) return;
      table.dataset.aligned = "1";
      if (table.hasAttribute("data-suite-table")) this.compactTableActions(table);
      heads.forEach((th, i) => {
        const label = th.textContent.trim();
        rows.forEach((tr) => { if (label && !tr.children[i].dataset.label) tr.children[i].dataset.label = label; });
        if (this.isStatusColumn(th.dataset.column, label)) {
          th.classList.add("table-status");
          rows.forEach((tr) => tr.children[i].classList.add("table-status"));
        }
        const firstLines = rows.map((tr) => tr.children[i].innerText.trim().split("\n")[0].trim()).filter((t) => t && t !== "—");
        if (this.isDateColumn(th.dataset.column, label)) {
          th.classList.add("table-date");
          for (const row of rows) {
            const cell = row.children[i];
            cell.classList.add("table-date");
            const date = cell.textContent.trim();
            if (!cell.children.length && /^\d{4}-\d{2}-\d{2}$/.test(date)) {
              cell.dataset.value ??= date;
              cell.textContent = this.date(date);
            }
          }
        }
        const align = this.valueAlign(th, label, rows.map((tr) => tr.children[i]), firstLines);
        if (!align) return;
        const className = align === "end" ? "num" : "col-center";
        th.classList.add(className);
        rows.forEach((tr) => tr.children[i].classList.add(className));
      });
      for (const row of rows) {
        for (const cell of row.cells) this.enhanceAmount(cell);
      }
      this.personOnItem(table, heads, rows);
    });
    this.fitTables(root);
  },

  enhanceAmount(element) {
    const text = element.textContent.trim();
    if (element.closest(".totals, [data-money-paise]")) return;
    const sortable = element.matches(".num[data-column]");
    const bareMoney = sortable && this.MONEY_COLUMN.test(element.dataset.label) && /^[-+]?\d[\d,]*(?:\.\d+)?$/.test(text);
    if (!bareMoney && !/₹|\bRs\.?\s*\d/i.test(text)) return;
    if (sortable && element.dataset.value == null) element.dataset.value = text;
    const nodes = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    while (nodes.nextNode()) {
      const node = nodes.currentNode;
      if (node.parentElement.closest("select, textarea, [contenteditable], [data-money-paise]")) continue;
      const raw = node.data.trim();
      const formatted = bareMoney && raw === text ? node.data.replace(raw, this.money(raw.replaceAll(",", ""))) : tidyMoney(node.data);
      if (formatted !== node.data) node.data = formatted;
    }
    for (const tip of element.querySelectorAll("[title]")) tip.title = tidyMoney(tip.title);
  },

  /** Legacy tables scroll within their card. Suite tables have their own scroll container. */
  fitTables(root) {
    (root || document).querySelectorAll("table.data-table, table.table").forEach((table) => {
      if (table.closest(".suite-table-scroll")) return;
      if (table.closest(".suite-side-body")) {
        if (!table.closest(".table-wrap")) {
          const wrap = document.createElement("div");
          wrap.className = "table-wrap";
          table.before(wrap);
          wrap.append(table);
        }
        return;
      }
      const card = table.closest(".table-wrap, .panel, .card");
      if (!card) return;
      const measure = () => card.classList.toggle("is-scroll", table.scrollWidth > card.clientWidth + 2);
      measure();
      if (!card.dataset.fitWatched) {
        card.dataset.fitWatched = "1";
        if (typeof ResizeObserver === "function") new ResizeObserver(measure).observe(card);
      }
    });
  },
};

const ListSearch = {
  /** A search box above the table of a list page; it hides the rows that do not contain the words typed. */
  attach(route, id) {
    const wrap = document.getElementById("tableWrap");
    if (id || !wrap || !ExportList.NAMES[route] || document.getElementById("listSearch")) return;
    const bar = document.createElement("div");
    bar.className = "table-toolbar";
    bar.innerHTML = `<label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search this list</span>
      <input id="listSearch" type="search" placeholder="Search this list" autocomplete="off"></label>`;
    const tabs = wrap.previousElementSibling && wrap.previousElementSibling.classList.contains("tabs") ? wrap.previousElementSibling : null;
    (tabs || wrap).before(bar);
    const input = bar.querySelector("input");
    let query = Router.context?.params.search || "";
    input.value = query;
    const apply = () => {
      const words = query.toLowerCase();
      let shown = 0;
      const rows = wrap.querySelectorAll("tbody tr");
      rows.forEach((tr) => {
        const hit = !words || tr.textContent.toLowerCase().includes(words);
        tr.hidden = !hit;
        if (hit) shown += 1;
      });
      let none = wrap.querySelector(".table-search-empty");
      if (words && rows.length && !shown) {
        if (!none) {
          none = document.createElement("div");
          none.className = "table-search-empty";
          wrap.appendChild(none);
        }
        none.textContent = `Nothing in this list matches "${query}".`;
      } else if (none) none.remove();
    };
    UI.bindSearch(input, (value) => {
      query = value;
      Router.rememberFilters({ search: query || null });
      apply();
    });
    if (query) apply();
    new MutationObserver(() => { if (query) apply(); }).observe(wrap, { childList: true });
  },
};

/**
 * The shell sets the saved theme before painting. Light is the default on new browsers.
 */
const Theme = {
  KEY: "procureos_theme",
  choice() { try { return localStorage.getItem(this.KEY); } catch { return null; } },
  apply(choice = this.choice(), { remember = true } = {}) {
    const dark = choice === "dark";
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    if (remember) { try { localStorage.setItem(this.KEY, dark ? "dark" : "light"); } catch { /* storage blocked */ } }
    const btn = document.getElementById("themeBtn");
    if (btn) {
      btn.innerHTML = `<i class="ti ${dark ? "ti-sun" : "ti-moon"}" aria-hidden="true"></i>`;
      const label = dark ? "Switch to light theme" : "Switch to dark theme";
      btn.setAttribute("aria-label", label);
      btn.title = label;
    }
    document.dispatchEvent(new CustomEvent("themechange", { detail: { theme: dark ? "dark" : "light" } }));
  },
  toggle() { this.apply(document.documentElement.dataset.theme === "dark" ? "light" : "dark"); },
  init() {
    this.apply(this.choice(), { remember: false });
    const btn = document.getElementById("themeBtn");
    if (btn) btn.addEventListener("click", () => this.toggle());
  },
};

(function () {
  let queued = false;
  const run = () => {
    queued = false;
    const root = document.getElementById("appContent");
    if (!root) return;
    UI.enhancePageActions(root);
    UI.enhanceListToolbars(root);
    root.querySelectorAll(".page-header .num, .suite-form-section dd.num").forEach((element) => UI.enhanceAmount(element));
    UI.enhanceTables(root);
    UI.enhanceDocuments(root);
  };
  const start = () => {
    const root = document.getElementById("appContent");
    if (!root) return;
    run();
    new MutationObserver(() => {
      if (!queued) { queued = true; requestAnimationFrame(run); }
    }).observe(root, { childList: true, subtree: true });
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();

/**
 * Tabs for a page that holds several jobs: the first view is the job the person came for, the rest is one click away.
 * Every panel stays in the page (hidden), so a screen's ids and wiring do not change.
 */
UI.tabs = function (id, tabs, active) {
  const { controls, panels } = this.tabParts(id, tabs, active);
  return controls + panels;
};
UI.tabParts = function (id, tabs, active) {
  const live = tabs.filter((t) => t && t.html && String(t.html).trim());
  if (live.length < 2) return { controls: "", panels: live[0]?.html || "" };
  const on = live.some((t) => t.key === active) ? active : live[0].key;
  live.splice(0, live.length, ...this.allLast(live));
  const esc = (v) => String(v).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const buttons = live.map((t) => `<button type="button" role="tab" id="${id}-tab-${t.key}" data-tabs="${id}" data-tab="${t.key}"
      aria-controls="${id}-panel-${t.key}" aria-selected="${t.key === on}" tabindex="${t.key === on ? 0 : -1}" class="${t.key === on ? "is-active" : ""}">${esc(t.label)}${
      t.count ? ` <span class="cx-tab-count${t.hot ? " is-hot" : ""}">${esc(t.count)}</span>` : ""}</button>`).join("");
  const panels = live.map((t) => `<div role="tabpanel" id="${id}-panel-${t.key}" data-tabs-panel="${id}" data-tab="${t.key}"
      aria-labelledby="${id}-tab-${t.key}"${t.key === on ? "" : " hidden"}>${t.html}</div>`).join("");
  return { controls: `<div class="cx-tabs" role="tablist" id="${id}">${buttons}</div>`, panels };
};
UI.showTab = function (id, key) {
  document.querySelectorAll(`[data-tabs="${id}"]`).forEach((b) => {
    const on = b.dataset.tab === key;
    b.classList.toggle("is-active", on);
    b.setAttribute("aria-selected", String(on));
    b.tabIndex = on ? 0 : -1; // one stop in the tab order; the arrow keys move between tabs
  });
  document.querySelectorAll(`[data-tabs-panel="${id}"]`).forEach((p) => { p.hidden = p.dataset.tab !== key; });
};
/** Left and right move between tabs, Home and End jump to the first and last (the tab pattern of WAI-ARIA). */
document.addEventListener("keydown", (e) => {
  const b = e.target.closest ? e.target.closest('button[role="tab"][data-tabs]') : null;
  if (!b || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
  const all = [...document.querySelectorAll(`button[role="tab"][data-tabs="${b.dataset.tabs}"]`)];
  const at = all.indexOf(b);
  const next = e.key === "Home" ? 0 : e.key === "End" ? all.length - 1 : (at + (e.key === "ArrowRight" ? 1 : -1) + all.length) % all.length;
  e.preventDefault();
  all[next].focus();
  UI.showTab(b.dataset.tabs, all[next].dataset.tab);
});
UI.showTabOf = function (el) {
  const panel = el && el.closest ? el.closest("[data-tabs-panel]") : null;
  if (panel && panel.hidden) UI.showTab(panel.dataset.tabsPanel, panel.dataset.tab);
};
document.addEventListener("click", (e) => {
  const b = e.target.closest ? e.target.closest("button[data-tabs]") : null;
  if (b) UI.showTab(b.dataset.tabs, b.dataset.tab);
});
// A Tracker step opens and closes wherever the tree is drawn (a button, so Enter and Space work too).
document.addEventListener("click", (e) => {
  const b = e.target.closest ? e.target.closest("button[data-tree-toggle]") : null;
  if (b) UI.toggleTree(b);
});

// A row preview stays in the top layer while the list can still receive a click to switch records.
const activeRowPanel = () => document.querySelector("dialog:modal, :is([aria-modal=true], [role=alertdialog]):not([hidden], [inert], [aria-hidden=true])") ? null
  : document.querySelector("dialog[data-row-panel]:popover-open[open]");
document.addEventListener("click", (event) => {
  const panel = activeRowPanel();
  if (!panel || panel.contains(event.target)) return;
  const row = UI.rowOpener(event.target);
  const switchRow = row && row !== UI.listRow(panel.panelBinding.opener) &&
    !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey;
  const closed = panel.requestPanelClose(!switchRow);
  if (closed === true && switchRow) return;
  event.preventDefault();
  event.stopPropagation();
  if (switchRow && closed instanceof Promise) {
    const target = event.target;
    closed.then((allowed) => {
      if (allowed && target.isConnected) target.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });
  }
}, true);
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || event.defaultPrevented || document.querySelector(":popover-open:not([data-row-panel])")) return;
  const panel = activeRowPanel();
  if (!panel) return;
  event.preventDefault();
  panel.requestPanelClose();
});

/**
 * A list with a detail pane (the decision queue) on a phone: the list shows first; choosing a row opens the detail on
 * its own with a "Back to the list" button above it. Wide screens show both side by side and this does nothing.
 */
(function () {
  const phone = () => window.matchMedia("(max-width: 900px)").matches;
  const open = (row) => {
    const queue = row.closest(".cx-queue");
    if (!queue || !phone() || !queue.querySelector(".cx-detail")) return;
    let back = queue.querySelector(":scope > .cx-queue-back");
    if (!back) {
      back = document.createElement("button");
      back.type = "button";
      back.className = "btn btn-sm cx-queue-back";
      back.innerHTML = '<i class="ti ti-arrow-left" aria-hidden="true"></i>Back to the list';
      queue.prepend(back);
    }
    queue.classList.add("is-detail");
    back.scrollIntoView({ block: "start" });
    back.focus({ preventScroll: true });
  };
  document.addEventListener("click", (e) => {
    const row = e.target.closest ? e.target.closest(".cx-queue-row") : null;
    if (row && !e.target.closest("a")) { open(row); return; }
    const back = e.target.closest ? e.target.closest(".cx-queue-back") : null;
    if (!back) return;
    const queue = back.closest(".cx-queue");
    queue.classList.remove("is-detail");
    const picked = queue.querySelector(".cx-queue-row.is-selected");
    if (picked) { picked.scrollIntoView({ block: "center" }); picked.focus({ preventScroll: true }); }
  });
  document.addEventListener("keydown", (e) => {
    if ((e.key === "Enter" || e.key === " ") && e.target.classList && e.target.classList.contains("cx-queue-row")) open(e.target);
  });
})();
