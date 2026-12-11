/**
 * Budgets (#/budgets): one row per cost centre, or per plant on the Plant budgets chip, with the budget from 1 April to the
 * end of the period the check counts (decision 12: "FY 2026-27 Q3" for a quarterly company; the Period picker also shows
 * the year). Columns that add up: Waiting approval + On order + Spent + Left = Budget (owner, 12 Dec). Full amounts with
 * paise; amber above the warning share, red above 100% (the server's tone). "Review" only when a budget change waits for
 * this person; otherwise "View" opens the row's panel: the period by month and the documents that used the budget. Every
 * figure is the server's (approvals/budget_overview.py); nothing is added up here.
 */
const ManagerBudgetsView = {
  CHIPS: [["centre", "Cost centres"], ["plant", "Plant budgets"]],

  pct(value) {
    return value == null ? "—" : `${value}%`;
  },

  /** The used share: a bar and the percent, amber or red as the server says. */
  usedCell(row, near) {
    if (row.used_pct == null) return '<span class="cell-muted">—</span>';
    const tone = { red: "danger", amber: "warning" }[row.tone] || "";
    return `<span class="mgr-used${tone ? ` is-${tone}` : ""}">${ManagerKit.cellBar({ value: row.used_pct, tone, mark: near, label: `${row.used_pct}% used` })}
      <span class="mgr-pct">${escapeHtml(this.pct(row.used_pct))}</span></span>`;
  },

  /**
   * Fixed widths that fit the 1,028 px card at 1366 with the menu open, as the other lists do (w4 leftover): each amount
   * column holds its total in bold ("₹1,63,00,000.00" in Budget, a crore in Spent and Left); the name takes the rest
   * (188 px at 1366, 262 at 1440) and ends with "…", in full on hover.
   */
  WIDTHS: { budget: 132, waiting: 120, on_order: 120, spent: 124, left: 124, used: 124, actions: 96 },

  columns(chip = "centre") {
    const money = (key, label) => ({ key, label, type: "money", width: this.WIDTHS[key] });
    return [{ key: "name", label: chip === "plant" ? "Plant" : "Cost centre" }, money("budget", "Budget"), money("waiting", "Waiting approval"),
      money("on_order", "On order"), money("spent", "Spent"), money("left", "Left"), money("used", "Used"),
      { ...UI.nextStepColumn(), width: this.WIDTHS.actions }];
  },

  /** Review when a budget change for this row waits for the viewer (its decision page); View opens the panel. */
  action(row) {
    return row.change_href
      ? UI.nextStep("Review", { href: row.change_href, title: `Review the budget change for ${row.name}` })
      : UI.nextStep("View", { data: { budgetView: this.key(row) }, title: `View ${row.name}` });
  },

  key(row) {
    return `${row.centre ? "c" : "p"}:${row.holder}`;
  },

  tableRows(rows, near) {
    return rows.map((row) => ({
      key: this.key(row),
      cells: {
        name: UI.tableText(row.name, "", row.centre ? `${row.name} · ${row.plant}` : row.name), budget: UI.listMoney(row.budget),
        waiting: UI.listMoney(row.waiting), on_order: UI.listMoney(row.on_order), spent: UI.listMoney(row.spent),
        left: `<span${Number(row.left) < 0 ? ' class="mgr-danger"' : ""}>${UI.listMoney(row.left)}</span>`, used: this.usedCell(row, near),
        actions: this.action(row),
      },
      values: { budget: row.budget, waiting: row.waiting, on_order: row.on_order, spent: row.spent, left: row.left, used: row.used_pct ?? "" },
    }));
  },

  /** One tfoot row: each sum under its own column (the server's totals for the rows shown). */
  totalRow(columns, total, label) {
    const cells = {
      name: escapeHtml(label), budget: UI.listMoney(total.budget), waiting: UI.listMoney(total.waiting), on_order: UI.listMoney(total.on_order),
      spent: UI.listMoney(total.spent), left: UI.listMoney(total.left), used: escapeHtml(this.pct(total.used_pct)), actions: "",
    };
    return `<tfoot><tr class="mgr-total">${columns.map(({ key, type }) =>
      `<td${type === "money" ? ' class="num"' : ""}>${cells[key] ?? ""}</td>`).join("")}</tr></tfoot>`;
  },

  async render(container, params = {}) {
    UI.loadStyles("css/manager-pages.css");
    this.container = container;
    this.chip = params.chip === "plant" ? "plant" : "centre";
    this.plant = params.plant || "";
    await this.load(params.period || "");
  },

  async load(period) {
    const container = this.container;
    const turn = Router.turn;
    container.innerHTML = UI.loadingState(4, "Loading the budgets…");
    let data;
    try {
      data = await API.getJSON(`/api/manager/budgets${period ? `?period=${encodeURIComponent(period)}` : ""}`);
    } catch (error) {
      if (Router.turn === turn) container.innerHTML = error.status === 403 ? UI.noAccess({ what: "budgets", error }) : UI.errorState({ title: "The budgets could not load" });
      return;
    }
    if (Router.turn !== turn) return;
    this.data = data;
    this.paint();
  },

  periodPicker(data) {
    return `<form class="mgr-period" data-budget-period>${UI.periodSelect(data.periods.map((p) => [p.key, p.label]), data.period)}</form>`;
  },

  plantFilter(data) {
    const plants = [...new Map(data.rows.filter((r) => r.centre).map((r) => [r.plant_code, r.plant])).entries()];
    if (plants.length < 2) return "";
    return `<form data-budget-plant>${UI.filterSelect({ label: "Plant", name: "plant", value: this.plant,
      options: [["", "All plants"], ...plants.sort((a, b) => String(a[1]).localeCompare(String(b[1])))] })}</form>`;
  },

  shown() {
    const rows = this.data.rows.filter((r) => r.centre === (this.chip === "centre"));
    return this.chip === "centre" && this.plant ? rows.filter((r) => r.plant_code === this.plant) : rows;
  },

  totalOf() {
    if (this.chip === "plant") return this.data.plant_total;
    return this.plant ? this.data.plant_totals?.[this.plant] : this.data.total;
  },

  paint() {
    const data = this.data;
    const counts = { centre: data.rows.filter((r) => r.centre).length, plant: data.rows.filter((r) => !r.centre).length };
    const chips = UI.filterChips({ label: "Budgets", allFirst: true, items: this.CHIPS.filter(([key]) => counts[key] || key === "centre")
      .map(([key, label]) => ({ key, label, count: counts[key], active: key === this.chip })) });
    this.container.innerHTML = `<div class="mgr-page mgr-budgets">
      <header class="page-header page-header-row mgr-budget-head"><div class="mgr-title"><h1>Budgets</h1>
        <span class="mgr-period-label" title="From 1 April to the end of ${escapeHtml(data.label)}">${escapeHtml(data.label)}</span></div>
        ${this.periodPicker(data)}</header>
      ${FinKit.listToolbar({ chips: `<div data-budget-chips>${chips}</div>`, extra: this.chip === "centre" ? this.plantFilter(data) : "" })}
      <div class="card mgr-table-card" data-budget-table></div></div>`;
    UI.bindFilterChips(this.container.querySelector("[data-budget-chips]"), (key) => { this.chip = key; this.paint(); });
    const period = this.container.querySelector("[data-budget-period]");
    UI.bindFilters(period, { onChange: ({ period: value }) => this.load(value) });
    const plant = this.container.querySelector("[data-budget-plant]");
    if (plant) UI.bindFilters(plant, { onChange: ({ plant: value }) => { this.plant = value; this.paintTable(); } });
    this.paintTable();
  },

  paintTable() {
    const box = this.container.querySelector("[data-budget-table]");
    const rows = this.shown();
    if (!rows.length) {
      box.innerHTML = UI.emptyState({ title: "No budgets are set up for this period", compact: true });
      return;
    }
    const columns = this.columns(this.chip);
    box.innerHTML = UI.dataTable({ label: "Budgets", columns, rows: this.tableRows(rows, Number(this.data.near_pct)), open: true, worklist: true,
      empty: "No budgets" });
    const total = this.totalOf();
    if (total) box.querySelector("[data-suite-table]").insertAdjacentHTML("beforeend", this.totalRow(columns, total, this.chip === "plant" ? "Total of plants" : "Total"));
    UI.bindTable(box, { onOpen: (key, opener) => this.open(key, opener) });
    for (const button of box.querySelectorAll("[data-budget-view]")) {
      button.addEventListener("click", (event) => {
        event.stopPropagation();
        this.open(button.dataset.budgetView, button);
      });
    }
    UI.enhanceTables?.(box);
  },

  async open(key, opener) {
    const container = this.container;
    const row = this.data.rows.find((r) => this.key(r) === key);
    if (!row) return;
    const id = "mgr-budget-panel";
    const head = { id, title: row.centre ? `${row.name} · ${row.plant}` : row.name, amount: UI.money(row.budget, true), status: this.statusPill(row) };
    const panel = UI.openPreview(container, { ...head, body: UI.skeletonRows(4, "Loading the budget") }, { opener });
    container.querySelector(`[data-row-key="${CSS.escape(key)}"]`)?.setAttribute("aria-current", "true");
    try {
      const detail = await API.getJSON(`/api/manager/budgets/${encodeURIComponent(row.holder)}?centre=${row.centre}&period=${encodeURIComponent(this.data.period)}`);
      if (!panel.isConnected) return;
      const review = row.change_href ? `<a class="btn btn-primary" href="${escapeHtml(row.change_href)}">Review the budget change</a>` : "";
      const change = Auth.can("budget.manage") ? `<button type="button" class="btn${review ? "" : " btn-primary"}" data-change>Request change</button>` : "";
      UI.refreshPanel(panel, { ...head, body: this.panelBody(row, detail), footer: change + review });
      panel.querySelector("[data-change]")?.addEventListener("click", () => this.requestChange(row, detail));
      UI.enhanceTables?.(panel);
    } catch {
      if (panel.isConnected) panel.querySelector(".suite-side-body").innerHTML = UI.errorState({ title: "This budget could not load" });
    }
  },

  /** A pill only when someone must act: near the limit or over it. */
  statusPill(row) {
    if (row.tone === "red") return FinKit.status("Over budget", { act: true, tone: "blocked" });
    if (row.tone === "amber") return FinKit.status("Near limit", { act: true, tone: "waiting" });
    return "";
  },

  section(title, count, body) {
    return `<section class="mgr-section"><h3>${escapeHtml(title)}${count == null ? "" : ` <span class="mgr-count">${count}</span>`}</h3>${body}</section>`;
  },

  /** A small table of a panel: columns [[label, numeric]], rows of cell html; the standard table. */
  small(columns, rows, label = "Details") {
    return `<div class="mgr-small">${UI.dataTable({
      label, empty: "Nothing here",
      columns: columns.map(([name, numeric], i) => ({ key: "c" + i, label: name, numeric: Boolean(numeric), sort: false })),
      rows: rows.map((cells, index) => ({ key: String(index), cells: Object.fromEntries(cells.map((cell, i) => ["c" + i, cell])) })),
    })}</div>`;
  },

  /** Where each document sits in the columns of the row. */
  PART: { waiting: "Waiting approval", on_order: "On order", spent: "Spent", budget: "Budget", pending: "Not counted yet" },

  docCell(doc) {
    return UI.documentNumber(doc.doc_no, { href: doc.href || "" });
  },

  /** Orders the budget policy holds, and old orders whose commitment may be released: only when there are any. */
  holds(detail) {
    const out = [];
    if (detail.blocked.length) {
      out.push(this.section("Orders held for budget", detail.blocked.length, this.small(
        [["Number"], ["Item"], ["Amount", true], ["Short by", true]],
        detail.blocked.map((b) => [ManagerKit.docLink(b.doc_no), UI.tableText(b.items || "—"), UI.listMoney(b.amount),
          `<span class="mgr-danger">${UI.listMoney(b.short_by)}</span>`]), "Orders held for budget")));
    }
    if (detail.old.length) {
      out.push(this.section("Old orders to close", detail.old.length, this.small(
        [["Number"], ["Supplier"], ["Ordered"], ["Balance", true]],
        detail.old.map((o) => [ManagerKit.docLink(o.doc_no), UI.tableText(o.supplier), escapeHtml(UI.date(o.sent_at.slice(0, 10))),
          UI.listMoney(o.balance)]), "Old orders to close")));
    }
    return out.join("");
  },

  panelBody(row, detail) {
    const figs = [["Budget", row.budget], ["Waiting approval", row.waiting], ["On order", row.on_order], ["Spent", row.spent], ["Left", row.left]];
    const months = this.section(`${detail.label} by month`, null, this.small([["Month"], ["Budget", true], ["Spent", true]],
      detail.months.map((m) => [escapeHtml(m.label) + (m.locked ? ' <i class="ti ti-lock mgr-muted" title="Month locked" aria-label="locked"></i>' : ""), UI.listMoney(m.budget), UI.listMoney(m.spent)]),
      "By month"));
    const table = this.small([["Document"], ["What"], ["In"], ["Amount", true]],
      detail.documents.map((d) => [this.docCell(d), UI.tableText(d.what || d.kind), escapeHtml(this.PART[d.part] || ""), UI.listMoney(d.amount)]),
      "Documents that used it");
    const docs = this.section("Documents that used it", detail.documents.length, detail.documents.length
      ? `<div class="mgr-budget-docs">${table}</div>` : UI.recordEmpty("No document has used this budget yet."));
    return `<p class="mgr-sub">${escapeHtml(detail.label)} · from 1 April · ${escapeHtml(this.pct(row.used_pct))} used</p>
      <div class="mgr-figs mgr-budget-figs">${figs.map(([label, value]) => `<div class="mgr-fig"><span>${escapeHtml(label)}</span><strong>${UI.listMoney(value)}</strong></div>`).join("")}</div>
      ${this.holds(detail)}${months}${docs}`;
  },

  async requestChange(row, detail) {
    const accounts = detail.accounts;
    const fields = [
      { name: "kind", label: "Change", type: "choice", required: true, first: true, options: [{ value: "add", label: "Add to the budget" }, { value: "take_off", label: "Take off the budget" }] },
      { name: "amount", label: "Amount (₹)", type: "number", required: true },
      ...(accounts.length > 1 ? [{ name: "gl_code", label: "Account", type: "select", options: accounts.map((a) => ({ value: a.code, label: `${a.name} (${a.code})` })) }] : []),
      { name: "reason", label: "Reason", type: "area", required: true },
    ];
    const done = await ManagerKit.ask({
      title: "Request a budget change", sub: row.centre ? `${row.name} · ${row.plant}` : row.name, fields, confirm: "Request",
      submit: (values) => ManagerKit.post("/api/manager/budgets/change-request", { holder: row.holder, centre: row.centre, ...values }),
    });
    if (done) {
      UI.toast("Budget change requested. It waits for a decision.", "success");
      this.container.querySelector(".suite-side [data-close-panel]")?.click();
    }
  },
};

Router.register("budgets", ManagerBudgetsView);
