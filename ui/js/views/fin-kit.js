/**
 * Small shared words and helpers of the Finance screens (invoices, payments, reconciliation, close, budgets): the plain
 * names of the statutory tasks with the legal term on hover, one status helper (plain words unless someone must act),
 * and the one Next step button of a row. The standard pieces (work-list table, record header, History, Tracker) come
 * from ui-kit.js; nothing here restyles them.
 */
const FinKit = {
  /** key: [the name people read, the hover note with the legal term]. The same name on every role's screen. */
  TERMS: {
    tax_at_source: ["Tax at source", "TDS: tax deducted at source (Income Tax Act). The rate and threshold come from the section table."],
    gst_credit: ["GST credit check", "GSTR-2B reconciliation: our purchase invoices against the statement on the GST portal."],
    small_supplier: ["Small supplier payments", "MSME dues: micro and small suppliers must be paid within the limit of the MSMED Act, 2006."],
    bank_checks: ["Bank account checks", "A supplier's new bank account is verified by a call-back before any payment goes to it."],
  },

  label(key) { return this.TERMS[key][0]; },
  hint(key) { return this.TERMS[key][1]; },

  /** The plain name as text with its legal term on hover. */
  term(key) { return `<span title="${escapeHtml(this.hint(key))}">${escapeHtml(this.label(key))}</span>`; },

  /** A status in a list: plain words, a coloured chip only when someone must act; `reason` shows on hover. */
  status(text, { act = false, tone = "waiting", reason = "" } = {}) {
    return UI.statusChip(text, act ? tone : "draft", { act, reason });
  },

  /** A few small grey words under a cell (the server's reason words); the full text on hover. */
  note(text, title = "") {
    return text ? `<div class="cell-muted text-sm" title="${escapeHtml(title || text)}">${escapeHtml(text)}</div>` : "";
  },

  /** The one button of a row (verbs of the Finance lists: Review, View, Match, Add to run, Verify, Confirm). */
  step(verb, options = {}) { return UI.nextStep(verb, options); },

  /** India's calendar day of a timestamp ("2026-12-09T22:00:00Z" is 10 Dec in India); a plain date stays as it is. */
  day(value) {
    if (!value) return "";
    if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
    const at = new Date(value);
    return Number.isNaN(at.getTime()) ? "" : new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(at);
  },

  /** A row of exact figures over a comparison: [label, html, tone]; money keeps its paise (the KPI tiles round it). */
  figures(items, label) {
    return `<dl class="fin-figures" aria-label="${escapeHtml(label)}">${items.map(([name, html, tone = ""]) =>
      `<div${tone ? ` class="is-${escapeHtml(tone)}"` : ""}><dt>${escapeHtml(name)}</dt><dd>${html}</dd></div>`).join("")}</dl>`;
  },

  /** More rows in the agreed order: the ordinary ones first, the red ones last. */
  moreOrder(items) {
    const list = items.filter(Boolean);
    const danger = (html) => /^<[^>]*class="[^"]*\bis-danger\b/.test(html);
    return [...list.filter((html) => !danger(html)), ...list.filter(danger)];
  },

  /**
   * What to tell a person when a call fails: the server's own sentence when it sent one, else the page's plain sentence.
   * Never a path, a status code or a list of field errors. Takes a `{ ok, data }` result or a thrown error.
   */
  errorText(result, fallback) {
    const raw = result?.data?.detail ?? result?.detail ?? (result instanceof Error ? result.message : "");
    const text = typeof raw === "string" ? raw : typeof raw?.message === "string" ? raw.message : "";
    return text && !/\/api\/|Traceback|^\s*[[{]/.test(text) ? text : fallback;
  },

  /** A short trail under a record header: one-line steps; `now` is the current step (-1 for none). */
  trail(steps, now, label = "Progress") {
    return UI.recordTrail({ label, steps, now, compact: true, plain: true });
  },

  /** A document's stored state in the words of the Finance screens; an unknown code reads with its underscores as spaces. */
  WORDS: {
    proposed: "Waiting for approval", submitted: "Waiting for approval", pending: "Waiting", approved: "Approved",
    issued: "Issued", sent: "Sent to supplier", acknowledged: "Confirmed", part_received: "Partly received",
    received: "Received", accepted: "Accepted", posted: "Received", matched: "Matched", blocked: "On hold",
    awaiting_approval: "Waiting for approval", awaiting_authorisation: "Waiting for authorisation", part_paid: "Partly paid",
    paid: "Paid", file_generated: "Bank file made", in_file: "In the bank file", recorded: "Waiting for the bank",
    settled: "Paid", failed: "Returned by the bank", reversed: "Reversed", cancelled: "Cancelled",
    closed: "Closed", rejected: "Rejected", draft: "Draft",
  },
  word(code) {
    if (code == null || code === "") return "—";
    return this.WORDS[String(code).toLowerCase()] || Terms.plain(code);
  },

  /** Money text summed in paise, so no float ever holds an amount. Text in, text out ("1234.50"). */
  sumMoney(values) {
    let total = 0n;
    for (const value of values) {
      const parts = /^(-?)(\d+)(?:\.(\d+))?$/.exec(String(value ?? "").trim());
      if (!parts) continue;
      const paise = BigInt(parts[2]) * 100n + BigInt((parts[3] || "").padEnd(2, "0").slice(0, 2));
      total += parts[1] ? -paise : paise;
    }
    return `${total / 100n}.${String(total % 100n).padStart(2, "0")}`;
  },

  /** The share of `whole` that `part` is, as a percentage of one decimal ("0.5"), worked in paise so no float holds an amount. */
  share(part, whole) {
    const paise = (value) => {
      const parts = /^(-?)(\d+)(?:\.(\d+))?$/.exec(String(value ?? "").trim());
      return parts ? BigInt(parts[2]) * 100n + BigInt((parts[3] || "").padEnd(2, "0").slice(0, 2)) : 0n;
    };
    const total = paise(whole);
    if (total === 0n) return null;
    const tenths = paise(part) * 1000n / total;
    return `${tenths / 10n}.${tenths % 10n}`;
  },

  /** A total as the foot of a list or a record's table: rupees and paise, never the compact "₹9.3 L". */
  totalMoney(values) { return UI.listMoney(this.sumMoney(values)); },

  /**
   * `UI.dataTable` plus the two pieces of the one table that the kit does not draw yet: a total row (`foot` is
   * { column key: html }, each sum sits under its own column) and the empty sentence inside the table (`emptyText`,
   * with an optional link). Everything else is the kit's own table, so its alignment and widths reach it.
   */
  table({ foot = null, emptyText = "", emptyLink = "", ...options }) {
    const box = document.createElement("div");
    box.innerHTML = UI.dataTable({ ...options, empty: options.empty ?? (emptyText || "No records") });
    const table = box.querySelector("table");
    const heads = [...table.querySelectorAll("thead th")];
    if (!options.rows.length && emptyText) {
      table.querySelector("tbody").innerHTML = `<tr role="row"><td role="cell" class="table-empty" colspan="${heads.length}">${escapeHtml(emptyText)}${emptyLink}</td></tr>`;
      const spare = box.querySelector("[data-table-empty]"); if (spare) { spare.hidden = true; spare.replaceChildren(); }  // the table binds to this slot, so it stays, empty
    } else if (foot && options.rows.length) {
      const cells = heads.map((th) => {
        const key = th.dataset.column;
        return `<td role="cell"${th.classList.contains("num") ? ' class="num"' : ""}>${key && key in foot ? foot[key] : ""}</td>`;
      }).join("");
      table.insertAdjacentHTML("beforeend", `<tfoot><tr role="row">${cells}</tr></tfoot>`);
    }
    return box.innerHTML;
  },

  /** The paging foot of a list over `size` rows: "Showing 1–50 of 81" and Previous and Next. Empty under one page. */
  pager({ total, page, size = 50 }) {
    if (total <= size) return "";
    const from = page * size + 1;
    const to = Math.min(total, (page + 1) * size);
    return `<div class="fin-table-foot"><span>Showing ${from}–${to} of ${total}</span><span class="fin-table-foot-end">
      <button type="button" class="btn btn-sm" data-page="prev"${page ? "" : " disabled"}><i class="ti ti-chevron-left" aria-hidden="true"></i>Previous</button>
      <button type="button" class="btn btn-sm" data-page="next"${to < total ? "" : " disabled"}>Next<i class="ti ti-chevron-right" aria-hidden="true"></i></button></span></div>`;
  },

  /** `UI.listToolbar` on one row: chips at the left, at most one filter select and the search at the right. */
  listToolbar(options) {
    return UI.listToolbar(options).replace('suite-list-toolbar', 'suite-list-toolbar fin-toolbar');
  },

  /** The tab row of a page whose tabs load different content (Payments, Reconciliation): on the canvas, one row. */
  pageTabs(items, active, label = "Sections") {
    return `<div class="cx-tabs fin-page-tabs" role="tablist" aria-label="${escapeHtml(label)}">${items.filter(Boolean).map(({ key, label: name, count, title }) =>
      `<button type="button" role="tab" data-fin-tab="${escapeHtml(key)}" aria-selected="${key === active}" class="${key === active ? "is-active" : ""}"${title ? ` title="${escapeHtml(title)}"` : ""}>${escapeHtml(name)}${
        count ? ` <span class="cx-tab-count">${escapeHtml(count)}</span>` : ""}</button>`).join("")}</div>`;
  },

  bindPageTabs(root, onSelect) {
    root.querySelectorAll("[data-fin-tab]").forEach((button) => button.addEventListener("click", () => {
      if (button.getAttribute("aria-selected") === "true") return;
      onSelect(button.dataset.finTab);
    }));
  },

  /**
   * The trail of a record, style A: a card under the header with one circle per step and, under a line, the one status
   * sentence with the record's one primary button at its end. A step is { name, state, lines, href, title } where `state`
   * is done, now, part, late (red "!"), stop (red "✕") or todo, and a line is html or { text, tone: "red"|"amount", title }.
   * `status` is html the page has escaped; `action` is the primary button (and the code field beside it) or "".
   */
  trailCard({ label, steps, status = "", action = "" }) {
    const esc = escapeHtml;
    const items = steps.filter(Boolean).map((step) => {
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
    return `<section class="card fin-trail-card"><ol class="rec-train rec-train-plain" style="--rec-steps: ${items.split("<li").length - 1}" aria-label="${esc(label)}">${items}</ol>
      <div class="fin-status-line"><p>${status}</p>${action}</div></section>`;
  },

  /** A record's tab row and its panels in one card (History last), the kit's tabs with the one-line count pills. */
  tabsCard(id, tabs, active) {
    return `<section class="card rec-doc-tabs fin-tabs-card">${UI.tabs(id, tabs, active)}</section>`;
  },

  /** The one AI line of a screen: violet, one line, a link at its end. `text` is html the page has escaped. */
  aiLine(text, { link = "", linkId = "" } = {}) {
    return `<div class="fin-ai-line"><i class="ti ti-sparkles" aria-hidden="true"></i><span class="fin-ai-text">${text}</span>${
      link ? `<button type="button" class="fin-ai-link"${linkId ? ` id="${escapeHtml(linkId)}"` : ""}>${escapeHtml(link)}</button>` : ""}</div>`;
  },

  /** The list page's head: title and, beside it, quiet words (the month's progress); the page's buttons at the right. */
  listHead(title, { sub = "", actions = "" } = {}) {
    return `<header class="page-header page-header-row suite-page-header"><div class="fin-list-title"><h1 data-fixed-title>${escapeHtml(title)}</h1>${
      sub ? `<span class="fin-list-sub" data-rec-strip role="status">${escapeHtml(sub)}</span>` : ""}</div>${actions ? `<div class="page-actions">${actions}</div>` : ""}</header>`;
  },

  /** The Finance pages' own stylesheet. */
  styles() { UI.loadStyles("/css/finance.css"); },
};
