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
};
