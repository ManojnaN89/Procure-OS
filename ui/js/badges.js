/** Text from the data (names, messages, reasons) goes into the page as text, never as markup. */
function escapeHtml(value) {
  return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

/** The same, leaving the apostrophe as it is: the older screens' escaper, kept so their markup stays byte for byte. */
function escapeText(value) {
  return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

/**
 * Every document state has one of eight tones, so a status looks the same on every screen (colours in css/tokens.css).
 * A state not listed here shows as a draft (grey); the word is always shown, so colour is never the only signal.
 */
const STATUS_TONES = {
  draft: "draft", returned: "draft", withdrawn: "draft", cancelled: "draft", closed: "draft", expired: "draft", inactive: "draft",
  pending: "waiting", submitted: "waiting", waiting: "waiting", proposed: "waiting", sourcing: "waiting", processing: "waiting",
  part_received: "waiting", part_paid: "waiting", onboarding: "waiting", rfq_out: "waiting",
  approved: "approved", auto_approved: "approved", active: "approved", awarded: "approved", matched: "approved",
  acknowledged: "approved", ordered: "approved",
  sent: "sent", open: "sent", issued: "sent", file_generated: "sent",
  received: "received",
  blocked: "held", held: "held", on_hold: "held", suspended: "held",
  paid: "paid",
  rejected: "rejected", failed: "rejected", blacklisted: "rejected",
};

function statusTone(status) {
  return STATUS_TONES[String(status || "").toLowerCase().replace(/[\s-]+/g, "_")] || "draft";
}

/** A status as a badge: the tone's colour, a dot and the word (the code's own words, or `word` when the server gave one). */
function statusBadge(status, word) {
  const key = String(status || "").toLowerCase().replace(/\s+/g, "-");
  const label = word || (status || "unknown").replace(/_/g, " ");
  return `<span class="badge badge-${escapeHtml(key)} badge-${statusTone(status)}">${escapeHtml(label.charAt(0).toUpperCase() + label.slice(1))}</span>`;
}
/**
 * Where a purchase request, or one line of it, stands in buying: the same words on the buyer's list, the record page and
 * its Items tab. `act` marks a state the buyer (or the approver) acts on, shown as a chip; the rest read as plain words.
 * The rules that pick one are RequisitionsView.lineState (a line) and RequisitionsView.stateOf (a row of the list).
 */
const BUYING_STATUS = {
  not_submitted: { label: "Not submitted", tone: "draft", act: true },
  sent_back: { label: "Sent back", tone: "waiting", act: true },
  waiting_approval: { label: "Waiting for approval", tone: "waiting", act: true },
  rejected: { label: "Rejected", tone: "rejected" },
  to_source: { label: "To source", tone: "waiting", act: true },
  ready_for_po: { label: "Ready for PO", tone: "waiting", act: true },
  rfq_to_create: { label: "RFQ to create", tone: "waiting", act: true },
  direct_to_approve: { label: "Direct buy to approve", tone: "waiting" },
  rfq_to_send: { label: "RFQ to send", tone: "waiting", act: true },
  rfq_sent: { label: "RFQ sent", tone: "sent" },
  quotes_in: { label: "Quotes in, to award", tone: "waiting", act: true },
  award_to_approve: { label: "Award to approve", tone: "waiting" },
  awarded: { label: "Awarded", tone: "waiting", act: true },
  po_to_approve: { label: "PO to approve", tone: "waiting" },
  po_to_send: { label: "PO to send", tone: "waiting", act: true },
  supplier_to_confirm: { label: "Supplier to confirm", tone: "waiting", act: true },
  po_raised: { label: "PO raised", tone: "sent" },
  part_received: { label: "Part received", tone: "waiting" },
  late: { label: "Late", tone: "rejected", act: true },
  received: { label: "Received", tone: "received" },
  invoiced: { label: "Invoiced", tone: "sent" },
  paid: { label: "Paid", tone: "paid" },
  cancelled: { label: "Cancelled", tone: "draft" },
  closed: { label: "Closed", tone: "draft" },
};

/** The one word for chasing a supplier, on every button and message. */
const FOLLOW_UP = "Follow up";

/**
 * The supplier's confirmation of an order, as one status in four words. Null when the order has not gone to the supplier
 * yet (nothing to confirm). `stage` is the supplier's open answer ({ kind: "accept" | "decline" | date | qty | price,
 * change_status }); an order the buyer has recorded as confirmed (`acknowledged_at`) is confirmed whatever else follows.
 */
const SUPPLIER_CONFIRMATION = {
  pending: { label: "Supplier to confirm", tone: "waiting" },
  confirmed: { label: "Confirmed", tone: "approved" },
  change: { label: "Change asked", tone: "waiting" },
  declined: { label: "Declined", tone: "rejected" },
};

function supplierConfirmation(po) {
  const stage = po?.supplierStage ?? po?.supplier_stage;
  if (stage?.kind === "decline" && stage.change_status !== "rejected") return { key: "declined", ...SUPPLIER_CONFIRMATION.declined };
  if (stage?.kind && !["accept", "decline"].includes(stage.kind) && stage.change_status !== "rejected" && !po.acknowledged_at) {
    return { key: "change", ...SUPPLIER_CONFIRMATION.change };
  }
  const status = String(po?.status || "");
  if (po?.acknowledged_at || ["acknowledged", "part_received", "received"].includes(status)) {
    return { key: "confirmed", ...SUPPLIER_CONFIRMATION.confirmed };
  }
  if (status === "sent") return { key: "pending", ...SUPPLIER_CONFIRMATION.pending };
  return null;
}

/**
 * What an order has had so far, in the same words on every screen (the figures are the server's; quantities as text):
 * "Partially received · 40 to come" (the status) and "Received 60 of 100 · 10 rejected · 40 still to come" (the line).
 * A part that is nil is left out.
 */
function partialStatus(toCome) {
  return `Partially received · ${toCome} to come`;
}

function receivedTail(rejected, toCome) {
  return [rejected && `${rejected} rejected`, toCome && `${toCome} still to come`].filter(Boolean).join(" · ");
}

function receivedProgress(received, ordered, rejected, toCome) {
  return [`Received ${received} of ${ordered}`, receivedTail(rejected, toCome)].filter(Boolean).join(" · ");
}

/**
 * The plan-to-RFQ stages, in order, with the screen each one opens. This is the one vocabulary the tracker, the strip
 * on a record and the "what's next" sentence share (backend `platform/plan_tracker.py` STAGES names them the same way).
 * A stage is done (green), waiting on a person (amber), blocked (red) or not started (grey).
 */
const PLAN_STAGES = [
  { key: "erp", name: "ERP sync", screen: "#/erp" },
  { key: "mrp", name: "MRP run", screen: "#/mrp" },
  { key: "check", name: "Store check", screen: "#/store-check" },
  { key: "shortage", name: "Shortages", screen: "#/shortages" },
  { key: "request", name: "Purchase request", screen: "#/requisitions" },
  { key: "approval", name: "Approval", screen: "#/requisitions" },
  { key: "rfq", name: "RFQ", screen: "#/rfqs" },
];

const PLAN_STATE_WORDS = { done: "done", waiting: "waiting", todo: "not started", blocked: "blocked" };

/** A stage state in the same four tones as every other status badge: green, amber, red, grey. */
function planTone(state) {
  return { done: "approved", waiting: "waiting", blocked: "rejected", todo: "draft" }[state] || "draft";
}

function planStageName(key) {
  const found = PLAN_STAGES.find((s) => s.key === key);
  return found ? found.name : String(key || "");
}

/** Which stage a row of My work belongs to, so the same words are on every screen (section key from /api/workspace). */
const PLAN_STAGE_OF_SECTION = {
  store_checks: "check", drafts: "request", returned: "request", requests: "approval", orders: "approval",
  to_source: "rfq", rfq_sends: "rfq", rfq_wait: "rfq", rfq_award: "rfq", awards: "rfq",
  contracts_to_activate: "rfq",
};

/**
 * The steps after the plan's seven, for the work that comes after the RFQ goes out (an order, goods, an invoice, a
 * payment). The plan tracker stops at the RFQ, but a row of My work still says which step it is, in the same badge.
 */
const WORK_STAGE_NAMES = {
  restock: "Replenishment",
  to_send: "Order", to_acknowledge: "Order", supplier_messages: "Order",
  to_receive: "Goods receipt", inspections: "Goods receipt",
  to_invoice: "Invoice", blocked: "Invoice",
  due: "Payment", approve_wait: "Payment", to_file: "Payment", to_pay: "Payment",
};

/** The stage of a row of My work: the plan's word where it is on the plan path, else the step of the purchase. */
function workStage(sectionKey) {
  const plan = PLAN_STAGE_OF_SECTION[sectionKey];
  if (plan) return { key: plan, name: planStageName(plan) };
  const name = WORK_STAGE_NAMES[sectionKey];
  return name ? { key: "work", name } : null;
}

/** A stage as a badge: what step this is, in the four tones every status uses. */
function stageChip(stage, state) {
  if (!stage) return "";
  const tone = planTone(state);
  return `<span class="badge badge-${escapeHtml(stage.key)} badge-${tone}">${escapeHtml(stage.name)}</span>`;
}

function planStageBadge(key, state) {
  const tone = planTone(state);
  return `<span class="badge badge-${escapeHtml(key)} badge-${tone}">${escapeHtml(planStageName(key))}</span>`;
}

/**
 * Currency was previously a free-text symbol with no matching number-
 * grouping logic — someone could set "$" and still get Indian-style digit
 * grouping (1,23,456) underneath, which is silently wrong output, not just
 * a missing feature. Presets bundle a symbol with its real locale so an
 * invalid combination is impossible — narrower than free text on purpose.
 * AppConfig is populated once at startup (app.js) before the first page
 * renders, and falls back to the India preset only if that fetch hasn't
 * completed yet.
 */
const CURRENCY_PRESETS = {
  INR: { symbol: "\u20b9", locale: "en-IN", label: "India (\u20b9)" },
  USD: { symbol: "$", locale: "en-US", label: "United States ($)" },
  EUR: { symbol: "\u20ac", locale: "en-IE", label: "Eurozone (\u20ac)" },
  GBP: { symbol: "\u00a3", locale: "en-GB", label: "United Kingdom (\u00a3)" },
};

const AppConfig = {
  currencySymbol: CURRENCY_PRESETS.INR.symbol,
  currencyLocale: CURRENCY_PRESETS.INR.locale,
  currencyPreset: "INR",
  launchInFocusMode: false,
  asOf: null,
  asOfReadAt: 0,
  inputPolicy: {},
  async load() {
    try {
      const settings = await API.getSettings();
      this.asOf = settings.as_of || null;
      this.asOfReadAt = Date.now();
      this.inputPolicy = settings;
      const preset = settings.currency_preset === "INR" ? CURRENCY_PRESETS.INR : null;
      if (preset) {
        this.currencyPreset = settings.currency_preset;
        this.currencySymbol = preset.symbol;
        this.currencyLocale = preset.locale;
      }
      if (settings.launch_in_focus_mode !== undefined) {
        this.launchInFocusMode = String(settings.launch_in_focus_mode).toLowerCase() === "true";
      }
    } catch {
      /* keep the defaults if settings can't be reached yet */
    }
  },

  /**
   * Read the server's business date again (the same `as_of` as at start-up) when the one held is older than India's
   * calendar day or was read over 15 minutes ago. True when the date really changed.
   */
  async refreshAsOf(now = new Date()) {
    const held = String(this.asOf || "").slice(0, 10);
    if (held && held >= indiaDay(now) && now.getTime() - this.asOfReadAt <= AS_OF_MAX_AGE_MS) return false;
    this.reading = this.reading || API.getSettings().finally(() => { this.reading = null; });
    try {
      const settings = await this.reading;
      this.asOfReadAt = now.getTime();
      this.inputPolicy = settings;
      this.asOf = settings.as_of || this.asOf;
    } catch {
      return false; // keep the date held; the next return to the page tries again
    }
    return held !== String(this.asOf || "").slice(0, 10);
  },

  /** A form is being filled or a dialog is open: leave the screen alone. */
  editing(doc) {
    if (doc.querySelector("dialog[open], [aria-modal=true]")) return true;
    const field = doc.activeElement;
    return !!field && (/^(INPUT|TEXTAREA|SELECT)$/.test(field.tagName) || field.isContentEditable === true);
  },

  /** Keep the date current for a page left open: look again when the page is shown or focused, redraw only on a new day. */
  keepFresh(redraw, { doc = document, win = window } = {}) {
    let drawn = this.asOf; // the date the screen was last drawn for
    const check = async () => {
      if (doc.visibilityState === "hidden") return;
      await this.refreshAsOf();
      if (this.asOf !== drawn && !this.editing(doc)) {
        drawn = this.asOf;
        redraw();
      }
    };
    doc.addEventListener("visibilitychange", check);
    win.addEventListener("focus", check);
  },
};

const AS_OF_MAX_AGE_MS = 15 * 60 * 1000;

/** India's calendar day for an instant, as YYYY-MM-DD. */
function indiaDay(when) {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(when);
}

const rupeeDigits = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });

/** Format decimal money for display without converting the server's value to a float. */
function formatRupees(value, withPaise = false) {
  const parts = /^([+-]?)(\d+)(?:\.(\d+))?$/.exec(String(value ?? "").trim());
  if (!parts) return "—";
  const [, sign, whole, fraction = ""] = parts;
  const digits = withPaise ? 2 : 0;
  const units = BigInt(whole + fraction.slice(0, digits).padEnd(digits, "0")) + (fraction[digits] >= "5" ? 1n : 0n);
  const rupees = rupeeDigits.format(withPaise ? units / 100n : units);
  const paise = withPaise ? "." + String(units % 100n).padStart(2, "0") : "";
  return `${sign === "-" && units ? "−" : ""}₹${rupees}${paise}`;
}

function formatCurrency(n) { return formatRupees(n); }
function formatMoney(n) { return formatRupees(n); }

/** Group INR in prose without rounding away any of the supplied digits. */
function tidyMoney(text) {
  return String(text ?? "").replace(/([−-]?)(?:₹|\bRs\.?(?=[\s\d]))\s*([−-]?)(\d+(?:,\d+)*(?:\.\d+)?)/gi,
    (currency, before, after, raw, index, sentence) => {
      const sign = before || after ? "−" : "";
      if (/^\s*(?:K|L|Cr|lakhs?|crores?)\b/i.test(sentence.slice(index + currency.length))) return sign + "₹" + raw;
      const [whole, fraction = ""] = raw.replaceAll(",", "").split(".");
      const rupees = rupeeDigits.format(BigInt(whole));
      return `${sign}₹${rupees}${/[1-9]/.test(fraction) ? "." + fraction : ""}`;
    });
}

/**
 * Today's business date as YYYY-MM-DD: the date the server counted this screen to (`as_of`, set at start-up), else India's
 * calendar day. Never `new Date().toISOString()`, which is the UTC day and is wrong in India before 05:30.
 */
function businessToday() {
  if (AppConfig.asOf) return String(AppConfig.asOf).slice(0, 10);
  return indiaDay(new Date());
}

/** The business date `days` from today (negative for the past), as YYYY-MM-DD, counted on the calendar. */
function businessDate(days = 0, from = businessToday()) {
  const [y, m, d] = from.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d + Number(days)));
  return dt.toISOString().slice(0, 10);
}

/** The financial year (April to March) of today's business date, as "2026-27". */
function currentFy() {
  const [y, m] = businessToday().split("-").map(Number);
  const year = m >= 4 ? y : y - 1;
  return `${year}-${String((year + 1) % 100).padStart(2, "0")}`;
}

/** Show the field error and return its message so actions can stop before review. */
function quantityError(input, { unit = "", maxMessage = "", optional = false, field = "quantity" } = {}) {
  const v = input.validity;
  const min = input.min;
  const label = UI.unit(unit);
  const message = v.badInput ? "Enter a number."
    : !input.value ? (optional ? "" : `Enter the ${field}.`)
    : input.step === "1" && input.valueAsNumber > 0 && !Number.isInteger(input.valueAsNumber) ? `Enter a whole number${label ? " in " + label : ""}.`
    : v.rangeUnderflow ? (min === "0" ? "Enter zero or more." : `Enter a ${field} above zero.`)
    : v.rangeOverflow ? (UI.displayText(maxMessage) || `Enter at most ${formatQty(input.max)}${label ? " " + label : ""}.`)
    : v.stepMismatch ? `Use at most ${input.step.split(".")[1]?.length || 0} decimal places.` : "";
  UI.fieldError(input, message);
  return message;
}

function formatDate(iso) {
  if (!iso) return "\u2014";
  return new Date(iso).toLocaleDateString(AppConfig.currencyLocale, { day: "numeric", month: "short", year: "numeric" });
}

// Counted units are displayed whole. Other units retain stored precision unless a display scale is supplied.
/** A server's percentage to one decimal, as "2.5%". */
function percentText(value) {
  return `${Number(value).toFixed(1)}%`;
}

function formatQty(value, unit, decimals) {
  const parts = /^([+-]?)(\d+)(?:\.(\d+))?$/.exec(String(value ?? "").trim().replaceAll(",", ""));
  if (!parts) return "—";
  const [, sign, whole, fraction = ""] = parts;
  const counted = /^(?:NOS?|EA|EACH|PCS?|PIECES?|SETS?|PAIRS?|JOBS?|UNITS?)$/i.test(String(unit ?? "").trim());
  const digits = Number.isInteger(decimals) && decimals >= 0 ? decimals : counted ? 0 : fraction.length;
  const scale = 10n ** BigInt(digits);
  const rounded = BigInt(whole + fraction.slice(0, digits).padEnd(digits, "0")) + (fraction[digits] >= "5" ? 1n : 0n);
  const remainder = digits ? String(rounded % scale).padStart(digits, "0").replace(/0+$/, "") : "";
  const shown = unit ? rupeeDigits.format(rounded / scale) : String(rounded / scale);
  return `${sign === "-" && rounded ? "-" : ""}${shown}${remainder ? "." + remainder : ""}`;
}

// "3 lines", "1 line": a count with its noun in the right number (never "line(s)")
function plural(n, noun, many) {
  return `${n} ${Number(n) === 1 ? noun : many || noun + "s"}`;
}

// The name of an order's extra charge: "Packing and forwarding", never "packing_forwarding"
const CHARGE_NAMES = {
  freight: "Freight", packing_forwarding: "Packing and forwarding", insurance: "Insurance",
  one_off: "One-off charge", installation: "Installation",
};
function chargeName(type) {
  return CHARGE_NAMES[type] || String(type || "").replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
}

// A versioned rule as it is stored on a decision ("buying_route v1 + C1 v2", "REQ-02 v2") in words people read
const RULE_NAMES = {
  buying_route: "Buying route rule", supplier_selection: "Supplier selection rule", touchless_po: "Touchless order rule",
  mrp: "MRP rule", stock_check: "Store check rule", approval: "Approval rule",
};
// Approval rows are coded by what they approve: REQ-02 is a request rule, PO-01 an order rule, PAY-01 a payment run rule
const APPROVAL_RULE_NAMES = {
  REQ: "Request approval rule", PO: "Order approval rule", PAY: "Payment approval rule",
  ADV: "Advance approval rule", INV: "Invoice approval rule",
};
function ruleName(label) {
  if (!label) return "";
  // the store check's stored version reads "stock check v2 (D-5)", or "Company rule vstock check v2 (D-5)" in a trail line
  return String(label).replace(/(?:Company rule )?v?stock[ _]check v(\d+)(?: \(D-5\))?/gi, (all, v) => `Store check rule, version ${v}`)
    .replace(/\b(REQ|PO|PAY|ADV|INV)-\d{1,3}(?: v(\d+))?\b/g, (all, kind, v) =>
      `${APPROVAL_RULE_NAMES[kind]}${v ? `, version ${v}` : ""}`)
    .replace(/\b([a-z_]+) v(\d+)(?: \+ (\S+) v(\d+))?(?![\w-])/g, (all, key, v, cat, cv) =>
      RULE_NAMES[key] ? `${RULE_NAMES[key]}, version ${v}${cat ? ` (category ${cat}, version ${cv})` : ""}` : all);
}
