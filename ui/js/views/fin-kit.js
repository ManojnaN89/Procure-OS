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

  /** The status of a record header: always the pill, on every record page (owner, 10 Dec). */
  headerStatus(text, tone = "draft", reason = "") {
    return UI.statusChip(text, tone, { act: true, reason });
  },

  /**
   * One row of a record header's More menu: an icon and the words; `danger` (cancel, reject) is drawn in red, last,
   * under a line. The same markup as the shared `UI.moreItem` (used when the kit has it). The caller puts danger rows last.
   */
  moreItem(label, { id = "", icon = "", danger = false, href = "", title = "", data = {} } = {}) {
    if (typeof UI.moreItem === "function") return UI.moreItem(label, { id, icon, danger, href, title, data });
    const esc = escapeHtml;
    const attrs = (id ? ` id="${esc(id)}"` : "") + (title ? ` title="${esc(title)}"` : "") + Object.entries(data).map(([key, value]) =>
      ` data-${esc(key.replace(/[A-Z]/g, (c) => "-" + c.toLowerCase()))}="${esc(value)}"`).join("");
    const cls = `btn btn-sm${danger ? " is-danger" : ""}`;
    const body = `${icon ? `<i class="ti ti-${esc(icon)}" aria-hidden="true"></i>` : ""}${esc(label)}`;
    return href ? `<a class="${cls}" href="${esc(href)}"${attrs}>${body}</a>` : `<button type="button" class="${cls}"${attrs}>${body}</button>`;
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
    return text && !/\/api\/|Traceback|HTTP|\(\d{3}\)|^\s*[[{]/.test(text) ? text : fallback;
  },

  /** A short trail under a record header: one-line steps; `now` is the current step (-1 for none). */
  trail(steps, now, label = "Progress") {
    return UI.recordTrail({ label, steps, now, compact: true, plain: true });
  },

  /** A document's stored state in the words of the Finance screens; an unknown code reads with its underscores as spaces. */
  WORDS: {
    proposed: "Waiting for approval", submitted: "Waiting for approval", pending: "Waiting", approved: "Approved",
    issued: "Issued", sent: "Sent to supplier", acknowledged: "Confirmed by supplier", part_received: "Partly received",
    received: "Received", accepted: "Accepted", posted: "Received", matched: "Matched", blocked: "On hold",
    awaiting_approval: "Waiting for approval", awaiting_authorisation: "Waiting for authorisation", part_paid: "Partly paid",
    paid: "Paid", file_generated: "Bank file made", in_file: "In the bank file", recorded: "Waiting for the bank",
    settled: "Settled by the bank", failed: "Returned by the bank", reversed: "Reversed", cancelled: "Cancelled",
    closed: "Closed", rejected: "Rejected", draft: "Draft",
  },
  word(code) {
    if (code == null || code === "") return "—";
    return this.WORDS[String(code).toLowerCase()] || Terms.plain(code);
  },

  /** The Finance pages' own stylesheet. */
  styles() { UI.loadStyles("/css/finance.css"); },
};
