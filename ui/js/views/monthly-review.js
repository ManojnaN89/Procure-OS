/**
 * Monthly review (#/monthly-review): once a month the Manager (or, in a company with no Manager, whoever the company
 * names) signs off what people did below the approval limits, so an auditor has the evidence: exceptions allowed with a
 * reason, small decisions taken below the limits, payment runs Finance signed alone, new suppliers paid within 30 days,
 * unmatched bank lines. The Admin sees the same page for the Manager's own exceptions (`scope=manager`). One primary:
 * Mark reviewed, with an optional note, in the status line. Rows are read, not worked, so there is no Action column.
 * Every figure and sentence is the server's (platform/sod_review.py).
 */
const MonthlyReviewView = {
  SECTIONS: [
    ["exceptions", "Exceptions", "Exceptions allowed with a reason"],
    ["small_decisions", "Small decisions", "Small decisions taken below the limits"],
    ["runs_signed_alone", "Signed alone", "Payment runs Finance signed alone"],
    ["new_suppliers_paid", "New suppliers", "New suppliers paid within 30 days of activation or a bank change"],
    ["unmatched_bank_lines", "Bank lines", "Unmatched bank lines"],
  ],
  HREFS: { RFQ: "#/rfqs/", PO: "#/purchase-orders/", PYR: "#/payments?run=", GRN: "#/receiving/" },

  /** This month, still open: the server opens the page on it when the last month that is over has nothing on it. */
  openMonth() {
    return businessToday().slice(0, 7);
  },

  /** The month in words; the open month is "December 2026 so far". */
  monthLabel(value) {
    return `${this.monthName(value)}${value === this.openMonth() ? " so far" : ""}`;
  },

  /** The last month that is over. */
  defaultMonth() {
    const today = businessToday();
    const year = Number(today.slice(0, 4));
    const month = Number(today.slice(5, 7));
    return month === 1 ? `${year - 1}-12` : `${year}-${String(month - 1).padStart(2, "0")}`;
  },

  months(count = 6) {
    const [year, month] = this.defaultMonth().split("-").map(Number);
    return Array.from({ length: count }, (_, i) => {
      const index = year * 12 + month - 1 - i;
      const value = `${Math.floor(index / 12)}-${String((index % 12) + 1).padStart(2, "0")}`;
      return [value, this.monthName(value)];
    });
  },

  monthName(value) {
    const [year, month] = value.split("-").map(Number);
    return new Date(Date.UTC(year, month - 1, 1)).toLocaleString("en-IN", { month: "long", year: "numeric", timeZone: "UTC" });
  },

  async render(container, params = {}) {
    UI.loadStyles("css/monthly-review.css");
    this.container = container;
    this.scope = params.scope === "manager" || (!Auth.can("sod.review") && Auth.can("sod.review_manager")) ? "manager" : "reviewers";
    this.chip = "all";
    await this.load(params.month || ""); // no month: the server picks the one to open on (sod_review.default_month)
  },

  async load(month) {
    const container = this.container;
    const turn = Router.turn;
    container.innerHTML = UI.loadingState(4, "Loading the monthly review…");
    let data;
    try {
      data = await API.getJSON(`/api/sod-review?${month ? `month=${encodeURIComponent(month)}&` : ""}scope=${this.scope}`);
    } catch (error) {
      if (Router.turn === turn) container.innerHTML = error.status === 403 ? UI.noAccess({ what: "the monthly review", error }) : UI.errorState({ title: "The monthly review could not load" });
      return;
    }
    if (Router.turn !== turn) return;
    this.data = data;
    this.month = data.month || month;
    this.paint();
  },

  link(no) {
    const prefix = String(no).split("-")[0];
    const base = this.HREFS[prefix];
    return base ? UI.documentNumber(no, { href: `${base}${encodeURIComponent(no)}` }) : UI.documentNumber(no);
  },

  who(row) {
    return row.automatic ? `<span class="suite-cell-text" title="Autopilot">${UI.autopilotStar()}Autopilot</span>` : UI.tableText(row.who || "", "", row.who || "");
  },

  money(value) {
    return value == null || value === "" ? "—" : UI.listMoney(value);
  },

  tables(d) {
    const text = (value, title) => UI.tableText(value || "—", "", title || value || "");
    const col = (key, label, width, extra = {}) => ({ key, label, width, ...extra });
    const table = (label, columns, rows) => UI.dataTable({ label, columns, rows, empty: "Nothing this month" });
    const row = (key, cells) => ({ key, cells });
    return {
      exceptions: table("Exceptions allowed with a reason",
        [col("rec", "Record", 184), col("what", "What", 224), col("who", "Who", 136), col("reason", "Reason", 300), col("rule", "Rule", 160)],
        d.exceptions.map((r, i) => row(`${r.record}-${i}`, { rec: this.link(r.record), what: text(r.what), who: text(r.who), reason: text(r.reason), rule: text(r.rule) }))),
      small_decisions: table("Small decisions taken below the limits",
        [col("rec", "Record", 184), col("kind", "Decision", 120), col("who", "Who", 136), col("amt", "Amount", 120, { numeric: true }),
          col("extra", "Extra cost", 112, { numeric: true }), col("reason", "Reason", 380)],
        d.small_decisions.map((r, i) => row(`${r.record}-${i}`, { rec: this.link(r.record), kind: text(r.decision), who: this.who(r), amt: this.money(r.amount),
          extra: this.money(r.extra), reason: text(r.reason) }))),
      runs_signed_alone: table("Payment runs Finance signed alone",
        [col("rec", "Payment run", 184), col("by", "Signed by", 160), col("amt", "Paid", 128, { numeric: true }), col("status", "Status", 120)],
        d.runs_signed_alone.map((r) => row(r.run, { rec: this.link(r.run), by: text(r.signer), amt: this.money(r.total), status: statusBadge(r.status) }))),
      new_suppliers_paid: table("New suppliers paid within 30 days",
        [col("rec", "Payment", 184), col("sup", "Supplier", 280), col("why", "Why listed", 260), col("amt", "Paid", 128, { numeric: true })],
        d.new_suppliers_paid.map((r) => row(r.payment, { rec: this.link(r.payment), sup: text(r.name, `${r.name} · ${r.supplier}`), why: text(r.why), amt: this.money(r.amount) }))),
      unmatched_bank_lines: table("Unmatched bank lines",
        [col("rec", "Bank reference", 184), col("narr", "Narration", 480), col("date", "Date", 96), col("amt", "Amount", 128, { numeric: true })],
        d.unmatched_bank_lines.map((r) => row(String(r.line), { rec: text(r.utr || `Line ${r.line}`), narr: text(r.narration), date: r.value_date ? UI.listDate(r.value_date) : "—",
          amt: `${r.direction === "withdrawal" ? "−" : ""}${UI.listMoney(r.amount)}` }))),
    };
  },

  statusLine(d) {
    const total = Object.values(d.counts).reduce((a, b) => a + b, 0);
    if (d.reviewed) {
      return `<p><b>Reviewed</b> by ${escapeHtml(d.reviewed.by_name || d.reviewed.by)} on ${escapeHtml(UI.date(d.reviewed.at))}${d.reviewed.note ? ` · Note: ${escapeHtml(d.reviewed.note)}` : ""}</p>`;
    }
    const mark = d.can_mark
      ? `<div class="fin-status-end"><input type="text" class="mr-note" placeholder="Note (optional)" aria-label="Note" data-review-note maxlength="1000">
         <button type="button" class="btn btn-primary" data-review-mark>Mark reviewed</button></div>` : "";
    const range = `${UI.date(d.from)} to ${UI.date(d.to)}`;
    return `<p><b>To review</b> · ${escapeHtml(plural(total, "item"))}, ${escapeHtml(range)} · <span class="is-with">With you</span></p>${mark}`;
  },

  paint() {
    const d = this.data;
    const manager = this.scope === "manager";
    const sections = this.SECTIONS.filter(([key]) => !manager || ["exceptions", "small_decisions"].includes(key));
    const total = sections.reduce((n, [key]) => n + d.counts[key], 0);
    const chips = manager ? "" : UI.filterChips({ label: "Sections", allFirst: true, items: [
      { key: "all", label: "All", count: total, active: this.chip === "all" },
      ...sections.map(([key, label]) => ({ key, label, count: d.counts[key], active: this.chip === key }))] });
    const title = manager ? "The Manager's own exceptions" : "Monthly review";
    const pill = d.reviewed ? UI.pill("Reviewed", "approved") : UI.pill("To review", "waiting");
    const tables = this.tables(d);
    const body = (manager ? [["exceptions", "Exceptions", "Exceptions the Manager allowed"]] : sections).map(([key, , heading]) => {
      const rows = manager ? [...d.exceptions, ...d.small_decisions] : null;
      const shown = manager ? d.counts.exceptions + d.counts.small_decisions : d.counts[key];
      return `<section class="card mr-section" data-section="${key}"><div class="card-head"><h2 class="card-title">${escapeHtml(heading)} <span class="mr-count">${shown}</span></h2></div>
        ${manager ? this.managerTable(d, rows) : tables[key]}</section>`;
    }).join("");
    this.container.innerHTML = `<div class="mgr-page mr-page">
      ${manager ? "" : UI.backLink("#/decisions", "Approvals")}
      <header class="page-header page-header-row"><div class="mr-title"><h1>${escapeHtml(title)} · ${escapeHtml(this.monthLabel(this.month))}</h1>${pill}</div>
        <form data-review-month>${UI.periodSelect(this.months(), this.month).replace('name="period"', 'name="month"')}</form></header>
      <section class="card"><div class="fin-status-line mr-status">${this.statusLine(d)}</div></section>
      ${chips ? `<div data-review-chips>${chips}</div>` : ""}${body}</div>`;
    const picker = this.container.querySelector("[data-review-month]");
    UI.bindFilters(picker, { onChange: ({ month }) => this.load(month) });
    const bar = this.container.querySelector("[data-review-chips]");
    if (bar) UI.bindFilterChips(bar, (key) => {
      this.chip = key;
      this.container.querySelectorAll("[data-section]").forEach((s) => { s.hidden = key !== "all" && s.dataset.section !== key; });
    });
    this.container.querySelector("[data-review-mark]")?.addEventListener("click", (event) => this.mark(event.currentTarget));
  },

  /** The Admin's list: the Manager's exceptions and small decisions on one table, each with what it was and the rule. */
  managerTable(d) {
    const text = (value) => UI.tableText(value || "—", "", value || "");
    const rows = [
      ...d.exceptions.map((r, i) => ({ key: `e${i}`, cells: { rec: this.link(r.record), what: text(r.what), who: text(r.who), reason: text(r.reason), rule: text(r.rule) } })),
      ...d.small_decisions.map((r, i) => ({ key: `s${i}`, cells: { rec: this.link(r.record), what: text(r.decision), who: text(r.who), reason: text(r.reason), rule: text(r.rule) } })),
    ];
    return UI.dataTable({ label: "The Manager's own exceptions", empty: "Nothing this month", rows,
      columns: [{ key: "rec", label: "Record", width: 184 }, { key: "what", label: "What", width: 268 }, { key: "who", label: "Who", width: 136 },
        { key: "reason", label: "Reason", width: 300 }, { key: "rule", label: "Rule", width: 160 }] });
  },

  async mark(button) {
    const note = this.container.querySelector("[data-review-note]")?.value.trim() || "";
    button.disabled = true;
    const res = await API.postJSON(`/api/sod-review/${encodeURIComponent(this.month)}/reviewed`, { note: note || null, scope: this.scope });
    if (!res.ok) {
      button.disabled = false;
      UI.toast(res.data?.detail || "The review could not be saved. Try again.", "error");
      return;
    }
    UI.toast(`${this.monthName(this.month)} marked reviewed`, "success");
    this.data = res.data;
    this.paint();
  },
};

Router.register("monthly-review", MonthlyReviewView);
