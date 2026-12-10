/**
 * Budgets (#/budgets): one row per cost centre and plant with what is used and where the year ends, and a side panel per
 * row with what holds the budget. Read only; "Request change" proposes a budget change that Finance decides. Every figure
 * is the server's (approvals/budget_overview.py); money is shown compact with the exact amount as a tooltip. This is an
 * analysis table (ui/STANDARDS.md): no Next step column; the row opens the panel. Words: Spent, On order, Waiting for approval, Left.
 */
const ManagerBudgetsView = {
  // [words, chip tone, must someone act]: a chip only for a budget near its limit or over it
  STATUS: { ok: ["Within budget", "draft", false], near: ["Near limit", "waiting", true], over: ["Over budget", "blocked", true],
    unchecked: ["No budget", "draft", false] },

  pct(value) {
    return value == null ? "—" : `${value}%`;
  },

  monthWords(iso) {
    return new Date(`${iso.slice(0, 7)}-01T00:00:00Z`).toLocaleString("en-IN", { month: "long", year: "numeric", timeZone: "UTC" });
  },

  status(row) {
    const [label, tone, act] = this.STATUS[row.status] || this.STATUS.ok;
    return FinKit.status(label, { act, tone });
  },

  usedCell(row, near) {
    if (row.used_pct == null) return "—";
    const tone = row.status === "over" ? "danger" : row.status === "near" ? "warning" : "";
    return `<span class="mgr-used">${ManagerKit.cellBar({ value: row.used_pct, tone, mark: near, label: `${row.used_pct}% used` })}
      <span class="mgr-pct">${this.pct(row.used_pct)}</span></span>`;
  },

  projectedCell(row) {
    if (row.projected == null) return "—";
    const high = Number(row.projected_pct) > 100;
    return `${UI.moneyCell(row.projected)} <span class="mgr-muted${high ? " is-danger" : ""}">${this.pct(row.projected_pct)}</span>`;
  },

  columns() {
    const num = (key, label) => ({ key, label, numeric: true });
    return [{ key: "name", label: "Cost centre" }, { key: "plant", label: "Plant" }, num("budget", "Budget"), num("actual", "Spent"),
      num("committed", "On order"), num("pending", "Waiting for approval"), num("available", "Left"),
      { key: "used", label: "% used", sort: false }, num("projected", "Projected year end"), { key: "status", label: "Status" }];
  },

  tableRows(data) {
    const near = Number(data.near_pct);
    return data.rows.map((row) => ({
      key: `${row.centre ? "c" : "p"}:${row.holder}`,
      cells: {
        name: UI.tableText(row.name), plant: UI.tableText(row.plant), budget: UI.moneyCell(row.budget), actual: UI.moneyCell(row.actual),
        committed: UI.moneyCell(row.committed), pending: Number(row.pending) ? UI.moneyCell(row.pending) : "—",
        available: UI.moneyCell(row.available), used: this.usedCell(row, near), projected: this.projectedCell(row), status: this.status(row),
      },
      values: { budget: row.budget, actual: row.actual, committed: row.committed, pending: row.pending, available: row.available,
        used: row.used_pct ?? "", projected: row.projected ?? "" },
    }));
  },

  totalRow(columns, data) {
    const t = data.total;
    const cells = {
      name: '<span title="Plant budgets are left out: they hold the same money as their cost centres">Total of cost centres</span>', plant: "", budget: UI.moneyCell(t.budget), actual: UI.moneyCell(t.actual), committed: UI.moneyCell(t.committed),
      pending: Number(t.pending) ? UI.moneyCell(t.pending) : "—", available: UI.moneyCell(t.available), used: this.pct(t.used_pct),
      projected: t.projected == null ? "—" : `${UI.moneyCell(t.projected)} <span class="mgr-muted${Number(t.projected_pct) > 100 ? " is-danger" : ""}">${this.pct(t.projected_pct)}</span>`,
      status: "",
    };
    return `<tfoot><tr class="mgr-total">${columns.map(({ key, numeric }) => `<td${numeric || key === "used" ? ' class="num"' : ""}>${cells[key] ?? ""}</td>`).join("")}</tr></tfoot>`;
  },

  async render(container) {
    const turn = Router.turn;
    container.innerHTML = UI.loadingState(4, "Loading the budgets…");
    let data;
    try {
      data = await API.getJSON("/api/manager/budgets");
    } catch (error) {
      if (Router.turn === turn) container.innerHTML = error.status === 403 ? UI.noAccess({ what: "budgets", error }) : UI.errorState({ title: "The budgets could not load" });
      return;
    }
    if (Router.turn !== turn) return;
    const fy = data.fy;
    const alerts = data.alerts.map((a) => `<div class="mgr-alert is-${a.tone}" role="status"><i aria-hidden="true"></i>${escapeHtml(a.text)}</div>`).join("");
    const columns = this.columns();
    container.innerHTML = `<div class="mgr-page mgr-budgets">
      <header class="page-header mgr-head"><h1>Budgets</h1><p class="mgr-sub">FY ${escapeHtml(fy)} · ${this.monthWords(data.from)} to ${this.monthWords(data.to)}</p></header>
      ${alerts ? `<div class="mgr-alerts">${alerts}</div>` : ""}
      <div class="card mgr-table-card">${data.rows.length
        ? UI.dataTable({ label: "Budgets", columns, rows: this.tableRows(data), open: true, empty: "No budgets are set up" })
        : UI.emptyState({ title: "No budgets are set up", compact: true })}</div></div>`;
    if (!data.rows.length) return;
    const table = container.querySelector("[data-suite-table]");
    table.insertAdjacentHTML("beforeend", this.totalRow(columns, data));
    UI.bindTable(container, { onOpen: (key, opener) => this.open(container, data, key, opener) });
    container.querySelector(".suite-table-scroll").dataset.bound = "1";
    UI.enhanceTables?.(container);
  },

  async open(container, data, key, opener) {
    const [kind, holder] = [key.slice(0, 1), key.slice(2)];
    const row = data.rows.find((r) => r.holder === holder && r.centre === (kind === "c"));
    if (!row) return;
    const id = "mgr-budget-panel";
    const title = `${row.name} · ${row.plant}`;
    const panel = UI.openPreview(container, { id, title, status: this.status(row), body: UI.skeletonRows(4, "Loading the budget") }, { opener });
    const rowEl = container.querySelector(`[data-row-key="${CSS.escape(key)}"]`);
    rowEl?.setAttribute("aria-current", "true");
    try {
      const detail = await API.getJSON(`/api/manager/budgets/${encodeURIComponent(holder)}?centre=${row.centre}`);
      if (!panel.isConnected) return;
      UI.refreshPanel(panel, { id, title, status: this.status(row), body: this.panelBody(row, detail, data),
        footer: Auth.can("budget.manage") ? '<button type="button" class="btn btn-primary" data-change>Request change</button>' : "" });
      panel.querySelector("[data-change]")?.addEventListener("click", () => this.requestChange(row, detail, container));
      UI.enhanceTables?.(panel);
    } catch (error) {
      if (panel.isConnected) panel.querySelector(".suite-side-body").innerHTML = UI.errorState({ title: "This budget could not load" });
    }
  },

  section(title, count, body) {
    return `<section class="mgr-section"><h3>${escapeHtml(title)} <span class="mgr-count">${count}</span></h3>${body}</section>`;
  },

  /** A small table of a panel: columns [[label, numeric]], rows of cell html; the standard table, compact money in the cells. */
  small(columns, rows, label = "Details") {
    return `<div class="mgr-small">${UI.dataTable({
      label, empty: "Nothing here",
      columns: columns.map(([name, numeric], i) => ({ key: "c" + i, label: name, numeric: Boolean(numeric), sort: false })),
      rows: rows.map((cells, index) => ({ key: String(index), cells: Object.fromEntries(cells.map((cell, i) => ["c" + i, cell])) })),
    })}</div>`;
  },

  panelBody(row, detail) {
    const figs = [["Budget", row.budget], ["Spent", row.actual], ["On order", row.committed], ["Waiting for approval", row.pending], ["Left", row.available]];
    const projected = row.projected_pct == null ? "" : ` · projected ${row.projected_pct}% by year end`;
    const sections = [];
    if (detail.blocked.length) {
      sections.push(this.section("Orders held for budget", detail.blocked.length, this.small(
        [["Number"], ["Item"], ["Waiting since"], ["Amount", true], ["Short by", true]],
        detail.blocked.map((b) => [ManagerKit.docLink(b.doc_no), escapeHtml(b.items || "—"), b.since ? UI.date(b.since.slice(0, 10)) : "—",
          UI.moneyCell(b.amount), `<span class="mgr-danger">${UI.moneyCell(b.short_by)}</span>`]), "Orders held for budget")));
    }
    if (detail.old.length) {
      sections.push(this.section("Old orders to close", detail.old.length, this.small(
        [["Number"], ["Supplier"], ["Item"], ["Ordered"], ["Balance", true]],
        detail.old.map((o) => [ManagerKit.docLink(o.doc_no), escapeHtml(o.supplier), escapeHtml(o.items || "—"), UI.date(o.sent_at.slice(0, 10)),
          UI.moneyCell(o.balance)]), "Old orders to close")));
    }
    if (detail.waiting.length) {
      sections.push(this.section("Waiting for approval", detail.waiting.length, this.small(
        [["Number"], ["What"], ["Amount", true]],
        detail.waiting.map((w) => [w.kind === "Requisition" ? ManagerKit.docLink(w.doc_no) : escapeHtml(w.doc_no), escapeHtml(w.kind),
          UI.moneyCell(w.amount)]), "Waiting for approval")));
    }
    if (detail.commitments.length) {
      sections.push(this.section("On order", detail.commitments.length, this.small(
        [["Number"], ["What"], ["Amount", true]],
        detail.commitments.map((c) => [ManagerKit.docLink(c.doc_no), escapeHtml(this.commitmentWords(c)), UI.moneyCell(c.amount)]), "On order")));
    }
    return `<p class="mgr-sub">FY ${escapeHtml(detail.fy)} · ${this.pct(row.used_pct)} used${escapeHtml(projected)}</p>
      <div class="mgr-figs">${figs.map(([label, value]) => `<div class="mgr-fig"><span>${escapeHtml(label)}</span><strong>${UI.moneyCell(value)}</strong></div>`).join("")}</div>
      ${sections.join("") || UI.recordEmpty("Nothing is held against this budget.")}`;
  },

  /** An open order names its supplier; a request counts here once it is approved, so it says so. */
  commitmentWords(c) {
    if (/^request$/i.test(c.kind)) return "Approved request";
    return c.supplier ? `${c.kind} · ${c.supplier}` : c.kind;
  },

  async requestChange(row, detail, container) {
    const accounts = detail.accounts;
    const fields = [
      { name: "kind", label: "Change", type: "choice", required: true, first: true, options: [{ value: "add", label: "Add to the budget" }, { value: "take_off", label: "Take off the budget" }] },
      { name: "amount", label: "Amount (₹)", type: "number", required: true },
      ...(accounts.length > 1 ? [{ name: "gl_code", label: "Account", type: "select", options: accounts.map((a) => ({ value: a.code, label: `${a.name} (${a.code})` })) }] : []),
      { name: "reason", label: "Reason", type: "area", required: true },
    ];
    const done = await ManagerKit.ask({
      title: "Request a budget change", sub: `${row.name} · ${row.plant}`, fields, confirm: "Request",
      submit: (values) => ManagerKit.post("/api/manager/budgets/change-request", { holder: row.holder, centre: row.centre, ...values }),
    });
    if (done) {
      UI.toast("Budget change requested. It waits for a decision.", "success");
      container.querySelector(".suite-side [data-close-panel]")?.click();
    }
  },
};

Router.register("budgets", ManagerBudgetsView);
