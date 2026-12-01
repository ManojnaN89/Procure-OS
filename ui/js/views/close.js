/**
 * Close: short-close and two-track order closure, GSTR-2B, price measures and month-end close.
 *
 * A13a kit: tabs, cards, pills, tables, stage strips, one decision bar and empty/loading/error states. Every balance,
 * risk, flag, amount, blocker and export comes from the API; the screen never computes a financial figure.
 */
const CloseView = {
  esc(value) {
    return escapeHtml(value);
  },

  TABS: [
    ["orders", "Order closure"],
    ["month", "Month-end close"],
    ["gst", "GSTR-2B check"],
    ["prices", "Price variance and savings"],
  ],


  tile({ label, value, sub = "", filter, tone = "", active = false }) {
    const selected = active ? "background:var(--color-primary-soft);box-shadow:inset 0 0 0 1px var(--color-primary);" : "";
    return `<button type="button" class="kpi${tone ? ` is-${tone}` : ""}" data-filter-tile="${this.esc(filter)}"
      aria-pressed="${active ? "true" : "false"}" style="font:inherit;text-align:left;cursor:pointer;${selected}">
      <span class="kpi-label">${this.esc(label)}</span>
      <span class="kpi-value" style="display:block;">${this.esc(value)}</span>
      ${sub ? `<span class="kpi-sub" style="display:block;">${this.esc(sub)}</span>` : ""}
    </button>`;
  },

  tileState(button, active) {
    button.setAttribute("aria-pressed", String(active));
    button.style.background = active ? "var(--color-primary-soft)" : "";
    button.style.boxShadow = active ? "inset 0 0 0 1px var(--color-primary)" : "";
  },

  tiles(items, label = "Filter this list") {
    return `<div class="card-grid" role="group" aria-label="${this.esc(label)}">${items.map((item) => this.tile(item)).join("")}</div>`;
  },

  filterStatus(shown, total) {
    if (!total) return "";
    const text = shown === total ? plural(total, "row") : `${plural(shown, "row")} shown ? ${total} total`;
    return `<p class="cell-muted" data-filter-status style="margin:var(--space-2) 0 0;">${this.esc(text)}.</p>`;
  },

  wireFilters(root, filter = "all") {
    if (!root) return;
    root.querySelectorAll("[data-filter-tile]").forEach((button) => {
      button.addEventListener("click", () => this.applyFilter(root, button.dataset.filterTile));
    });
    this.applyFilter(root, filter);
  },

  applyFilter(root, filter) {
    if (!root) return;
    const rows = [...root.querySelectorAll("[data-filter-row]")];
    const primary = [...root.querySelectorAll("[data-filter-row][data-filter-primary]")];
    const counted = primary.length ? primary : rows;
    let shown = 0;
    rows.forEach((row) => {
      const groups = String(row.dataset.filterValue || "").split("|");
      const hit = filter === "all" || groups.includes(filter);
      row.hidden = !hit;
      if (hit) shown += 1;
    });
    const countedShown = counted.filter((row) => !row.hidden).length;
    root.querySelectorAll("[data-filter-tile]").forEach((button) => {
      this.tileState(button, button.dataset.filterTile === filter);
    });
    root.querySelectorAll("[data-filter-table]").forEach((table) => { table.hidden = shown === 0; });
    root.querySelectorAll("[data-filter-empty]").forEach((empty) => { empty.hidden = shown > 0; });
    const status = root.querySelector("[data-filter-status]");
    if (status) status.textContent = counted.length ? `${countedShown === counted.length ? plural(counted.length, "row") : `${plural(countedShown, "row")} shown ? ${counted.length} total`}.` : "";
  },

  supplierOptions(selected = "") {
    const rows = this.vendors || [];
    return `<option value=""${selected ? "" : " selected"}>All suppliers</option>${rows.map((row) => {
      const code = row.code || row.id;
      return `<option value="${this.esc(code)}"${String(code) === String(selected) ? " selected" : ""}>${this.esc(row.name || row.legal_name || code)} · ${this.esc(code)}</option>`;
    }).join("")}`;
  },

  async loadVendors() {
    if (this.vendors) return this.vendors;
    try {
      this.vendors = await API.getJSON("/api/vendors?status=active");
    } catch {
      this.vendors = [];
    }
    return this.vendors;
  },

  async render(container, { workSection, id } = {}) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div><h1>Period Close</h1></div>
      </div>
      ${workSection ? "" : `<div class="tabs" id="closeTabs" role="tablist" aria-label="Close jobs">${this.TABS.map(([key, label], index) => `<button type="button" class="tab${index === 0 ? " active" : ""}" id="closeTab-${key}" data-tab="${key}" role="tab" aria-selected="${index === 0 ? "true" : "false"}" aria-controls="closeBody">${label}</button>`).join("")}</div>`}
      <div id="closeBody"${workSection ? "" : ' role="tabpanel" aria-labelledby="closeTab-orders"'}>${UI.loadingState(4, "Loading close…")}</div>`;
    const tabs = [...document.querySelectorAll("#closeTabs .tab")];
    const open = (button) => {
      tabs.forEach((tab) => {
        const active = tab === button;
        tab.classList.toggle("active", active);
        tab.setAttribute("aria-selected", String(active));
      });
      document.getElementById("closeBody").setAttribute("aria-labelledby", button.id);
      this.show(button.dataset.tab);
    };
    tabs.forEach((button, index) => {
      button.addEventListener("click", () => open(button));
      button.addEventListener("keydown", (event) => {
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1
          : (index + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
        tabs[next].focus();
        open(tabs[next]);
      });
    });
    this.loadVendors();
    await this.show(workSection || "orders", id);
  },

  show(tab, id) {
    const body = document.getElementById("closeBody");
    if (!body) return;
    return ({ orders: () => this.orders(body), month: () => this.month(body), gst: () => this.gst(body, id), prices: () => this.prices(body) }[tab])();
  },

  note(id, text) {
    const box = document.getElementById(id);
    if (box) box.textContent = text;
  },

  /** One quiet line in place of content a role may not read; the card around it stays. */
  withheld(text) {
    return `<p class="cell-muted">${this.esc(text)}</p>`;
  },

  money(value) {
    return value == null ? "—" : UI.money(value);
  },

  // ---------------------------------------------------------------- order closure

  async orders(body) {
    body.innerHTML = UI.loadingState(5, "Loading orders that can be reviewed for closure…");
    let rows;
    try {
      rows = await API.getJSON("/api/purchase-orders");
    } catch {
      body.innerHTML = UI.errorState({ title: "Orders could not load", text: "Reload the page to try again." });
      return;
    }
    const closable = rows.filter((row) => ["sent", "acknowledged", "part_received", "received", "closed"].includes(String(row.status)));
    if (!closable.length) {
      body.innerHTML = UI.emptyState({ title: "No order is ready for closure review", text: "An order appears here once it is with the supplier and has a receipt.", icon: "ti-lock-square" });
      return;
    }
    const count = (status) => closable.filter((row) => row.status === status).length;
    const tiles = this.tiles([
      { label: "All reviewable orders", value: closable.length, filter: "all", active: true },
      { label: "With supplier", value: count("sent") + count("acknowledged"), filter: "with_supplier" },
      { label: "Part received", value: count("part_received"), filter: "part_received", tone: count("part_received") ? "warning" : "" },
      { label: "Received", value: count("received"), filter: "received" },
      { label: "Closed", value: count("closed"), filter: "closed" },
    ], "Filter orders for closure");
    body.innerHTML = `${tiles}${this.filterStatus(closable.length, closable.length)}
      <div data-order-closure-list></div><div data-order-closure-preview></div>`;
    const host = body.querySelector("[data-order-closure-list]");
    const draw = (group) => {
      const shown = closable.filter((row) => group === "all" ||
        (["sent", "acknowledged"].includes(row.status) ? "with_supplier" : row.status) === group);
      host.innerHTML = UI.dataTable({
        label: "Order closure", minWidth: 585, open: true, empty: "No orders in this view",
        columns: [{ key: "supplier", label: "Supplier" }, { key: "order", label: "Order" },
          { key: "total", label: "Amount", numeric: true }, { key: "status", label: "Status" }],
        rows: shown.map((row) => ({
          key: row.id, values: { total: row.total ?? row.amount },
          cells: { supplier: UI.recordButton(row.supplier || "Supplier"), order: UI.tableText(row.id, "doc-no"),
            total: UI.money(row.total ?? row.amount), status: statusBadge(row.status) },
        })),
      });
      UI.bindTable(host, { onOpen: (no, opener) => {
        const row = shown.find((entry) => String(entry.id) === no);
        this.openClosure(row, body.querySelector("[data-order-closure-preview]"), opener);
      } });
      const count = body.querySelector("[data-filter-status]");
      if (count) count.textContent = `${shown.length} of ${closable.length} orders`;
    };
    draw("all");
    body.querySelectorAll("[data-filter-tile]").forEach((button) => button.addEventListener("click", () => {
      body.querySelectorAll("[data-filter-tile]").forEach((tile) => this.tileState(tile, tile === button));
      draw(button.dataset.filterTile);
    }));
  },

  async openClosure(row, host, opener) {
    const no = row.id;
    this.reopenClosure = () => this.openClosure(row, host, opener);
    const panel = UI.openPreview(host, {
      id: "order-closure-preview", number: no, title: row.supplier || "Order closure",
      status: statusBadge(row.status), href: `#/purchase-orders/${encodeURIComponent(no)}`,
      facets: [["Amount", UI.money(row.total ?? row.amount)]],
      body: `<div id="closureDetail">${UI.loadingState(4, "Loading order closure")}</div><div id="closureAction"></div>`,
    }, { opener });
    const detail = panel.querySelector("#closureDetail");
    let order;
    let controls;
    try {
      [order, controls] = await Promise.all([
        API.getJSON(`/api/purchase-orders/${encodeURIComponent(no)}`),
        API.getJSON(`/api/purchase-orders/${encodeURIComponent(no)}/controls`),
      ]);
    } catch {
      detail.innerHTML = UI.errorState({ title: "This order could not load" });
      return;
    }
    if (!panel.isConnected) return;
    this.closureOrder = order;
    this.closureControls = controls;
    detail.innerHTML = this.closureDocument(order);
    detail.querySelectorAll(".close-line").forEach((input) => {
      input.addEventListener("change", () => this.previewClosure(order));
    });
    if (controls.can_close_balance && Auth.can("po.create")) this.previewClosure(order, null);
    else this.closureAction(order, controls, null);
  },

  closureDocument(order) {
    const closure = order.closure || {};
    const stages = [
      { name: "Supply complete", meta: closure.supply_done ? UI.date(closure.supply_done_on) : "still open", state: closure.supply_done ? "done" : "waiting", current: !closure.supply_done },
      { name: "Money settled", meta: closure.settled ? "settled" : closure.blockers && closure.blockers.length ? `${plural(closure.blockers.length, "blocker")}` : "waiting", state: closure.settled ? "done" : "waiting", current: closure.supply_done && !closure.settled },
      { name: "Order closed", meta: order.status === "closed" ? UI.date(order.updated_at || order.sent_at) : "not closed", state: order.status === "closed" ? "done" : "todo" },
    ];
    const blockers = closure.blockers && closure.blockers.length
      ? `<section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">What Keeps the Money Open</h2></div></div><div class="card-body"><ul>${closure.blockers.map((row) => `<li>${this.esc(row.words || row.code)}</li>`).join("")}</ul></div></section>`
      : "";
    const history = closure.short_closes && closure.short_closes.length
      ? `<section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Short-Close History</h2></div></div><div class="table-wrap"><table class="data-table"><thead><tr><th>Asked</th><th>Lines</th><th>Value</th><th>Risk</th><th>Approver</th><th>Status</th><th>Reason</th></tr></thead><tbody>${closure.short_closes.map((row) => `<tr><td>${UI.date(row.asked_at)}</td><td>${this.esc(Array.isArray(row.lines) ? row.lines.map((line) => line.line).join(", ") : row.lines)}</td><td>${UI.money(row.value)}</td><td>${this.esc(row.risk)}</td><td>${this.esc(row.approver || "—")}</td><td>${statusBadge(row.status)}</td><td>${this.esc(row.reason)}</td></tr>`).join("")}</tbody></table></div></section>`
      : "";
    return `${UI.stageStrip({ stages, note: closure.settled ? "Supply is complete and the API reports the money settled." : "The order closes only when both supply and money are complete.", label: `Two-track closure for ${order.id}` })}
      <section class="card"><div class="card-head"><div><h2 class="card-title"><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(order.id)}">${this.esc(order.id)}</a> · ${this.esc(order.supplier)}</h2><p class="card-sub">${UI.money(order.total)} · ${this.esc(order.status.replace(/_/g, " "))}</p></div></div>
        <div class="table-wrap"><table class="data-table"><thead><tr><th>Line</th><th>Item</th><th>Ordered</th><th>Received</th><th>Line status</th><th></th></tr></thead><tbody>${order.lines.map((line) => `<tr><td>${this.esc(line.line_no)}</td><td>${this.esc(line.name)}<div class="cell-muted doc-no">${this.esc(line.item_code || "")}</div></td><td>${this.esc(formatQty(line.qty))} ${this.esc(line.uom)}</td><td>${this.esc(formatQty(line.received_qty))}</td><td>${statusBadge(line.status)}</td><td>${this.closureControls && this.closureControls.can_close_balance && ["open", "part_received", "short_closed"].includes(line.status) ? `<label class="field-label"><input type="checkbox" class="close-line" value="${this.esc(line.line_no)}"> Close balance</label>` : ""}</td></tr>`).join("")}</tbody></table></div></section>${blockers}${history}`;
  },

  async previewClosure(order, selected) {
    const action = document.getElementById("closureAction");
    if (!action) return;
    const request = this.closureRequest = {};
    const lines = selected || [...document.querySelectorAll(".close-line:checked")].map((input) => Number(input.value));
    if (!lines.length) {
      this.closureAction(order, this.closureControls, null);
      return;
    }
    action.innerHTML = UI.loadingState(2, "Reading the short-close preview…");
    let preview;
    try {
      preview = await API.getJSON(`/api/purchase-orders/${encodeURIComponent(order.id)}/close-balance/preview?lines=${lines.join(",")}`);
    } catch {
      action.innerHTML = UI.errorState({ title: "The short-close preview could not load", text: "Choose at least one line with a balance still to come." });
      return;
    }
    if (!action.isConnected || this.closureRequest !== request) return;
    this.closurePreview = preview;
    this.closureAction(order, this.closureControls, preview);
  },

  closureAction(order, controls, preview) {
    const box = document.getElementById("closureAction");
    if (!box) return;
    if (!order || !controls || !controls.can_close_balance || !Auth.can("po.create")) {
      box.innerHTML = UI.decisionBar({ note: order ? "This order is read-only for you, or no balance can be closed." : "Select an order to review its closure.", label: "Order closure action" });
      return;
    }
    if (!preview) {
      box.innerHTML = UI.decisionBar({ note: "Choose one or more lines with a balance still to come. The API returns the value, risk, flags and approver.", label: "Choose lines to close" });
      return;
    }
    const flags = preview.flags && preview.flags.length ? preview.flags.map((flag) => flag.words).join("; ") : "none";
    const lines = preview.lines.map((line) => line.line);
    box.innerHTML = `${UI.callout(preview.risk === "high" ? "warning" : "info", preview.risk === "high" ? "A person must approve this short-close" : "This short-close runs at once", `<p>${this.esc(flags)}</p>`)}
      ${UI.decisionBar({
        note: `Value ${UI.money(preview.value)} · rule ${this.esc(preview.rule.code)} version ${this.esc(preview.rule.version)}${preview.approver ? ` · ${this.esc(UI.person(preview.approver, preview.approver_name, "The approver"))} decides` : ""}`,
        fields: `<label class="field">Reason for closing the balance<input id="closeBalanceReason" autocomplete="off"></label>`,
        actions: `<button type="button" class="btn btn-primary" id="closeBalanceGo">${preview.risk === "high" ? "Ask to close the balance" : "Close the balance"}</button>`,
        label: `Close balances on ${order.id}`,
      })}<div id="closeBalanceNote" class="field-error" role="alert"></div>`;
    document.getElementById("closeBalanceGo").addEventListener("click", async () => {
      const reason = document.getElementById("closeBalanceReason").value.trim();
      if (!reason) {
        this.note("closeBalanceNote", "Say why the balance will not arrive.");
        return;
      }
      const button = document.getElementById("closeBalanceGo");
      button.disabled = true;
      const result = await API.postJSON(`/api/purchase-orders/${encodeURIComponent(order.id)}/close-balance`, { reason, lines });
      button.disabled = false;
      if (!result.ok) {
        this.note("closeBalanceNote", result.data.detail || "The balance was not closed.");
        return;
      }
      if (result.data.status === "waiting_approval") {
        UI.toast(`Short-close proposed for ${this.esc(UI.person(result.data.approver, result.data.approver_name, "the approver"))}.`, "success");
      } else {
        UI.toast("Balance closed. The API will close the order when supply and money are both complete.", "success");
      }
      if (button.isConnected) this.reopenClosure();
    });
  },

  // ---------------------------------------------------------------- month-end close

  currentFy() {
    const [y, m] = businessToday().split("-").map(Number);
    const year = m >= 4 ? y : y - 1;
    return `${year}-${String((year + 1) % 100).padStart(2, "0")}`;
  },

  async month(body) {
    // The tab and its cards stay for every role; the periods themselves need payment.view.
    const mayRead = Auth.can("payment.view");
    body.innerHTML = `${mayRead ? `<form id="closeFilters" class="form-grid">
      <label>Financial year<input id="closeFy" name="fy" value="${this.currentFy()}" autocomplete="off" pattern="[0-9]{4}-[0-9]{2}" required></label>
      </form>` : this.withheld("Only Finance can view close periods.")}
      <div id="closePreview"></div><div id="closeBudget"></div><div id="closeMonths"></div>`;
    if (!mayRead) {
      this.withheldBudgetCard();
      return;
    }
    UI.bindFilters(body.querySelector("#closeFilters"), { panel: body.querySelector("#closeMonths"), onChange: ({ fy }, { isCurrent }) => {
      Router.rememberFilters({ fy });
      return this.loadMonths(isCurrent);
    } });
    await this.loadMonths();
  },

  /** The budget card stays without payment.view; the reason sits where the lock history and its actions would be. */
  withheldBudgetCard() {
    const box = document.getElementById("closeBudget");
    if (!box) return;
    box.innerHTML = `<section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Budget Month Locks and Adjustments</h2></div></div>
      <div class="card-body">${this.withheld("Only finance and close roles read the lock history; a second finance person approves an adjustment.")}</div></section>`;
  },

  async loadMonths(isCurrent = () => true) {
    const box = document.getElementById("closeMonths");
    if (!box) return;
    const fy = document.getElementById("closeFy").value.trim();
    const preview = document.getElementById("closePreview");
    this.monthPreviewRequest = null;
    if (preview) preview.innerHTML = "";
    box.innerHTML = UI.loadingState(4, "Loading the close periods…");
    try {
      const payload = await API.getJSON(`/api/close/periods?fy=${encodeURIComponent(fy)}`);
      if (!box.isConnected || !isCurrent()) return;
      this.closePeriods = payload;
      const periods = payload.periods || [];
      const count = (status) => periods.filter((period) => period.status === status).length;
      const tiles = this.tiles([
        { label: "All months", value: periods.length, sub: `FY ${this.esc(payload.fy)}`, filter: "all", active: true },
        { label: "Open", value: count("open"), filter: "open", tone: count("open") ? "warning" : "" },
        { label: "Locked", value: count("locked"), filter: "locked" },
        { label: "Future", value: count("future"), filter: "future" },
        { label: "Closed", value: count("closed"), filter: "closed" },
      ], "Filter close periods");
      const detail = (period) => period.status === "locked" && period.locked_by
        ? `<div class="cell-muted">Budget locked by ${this.esc(period.locked_by_name || "a colleague")}${period.reason ? ` · ${this.esc(period.reason)}` : ""}</div>`
        : period.status === "closed" && period.grni_total ? `<div class="cell-muted">GRNI ${UI.money(period.grni_total)}</div>` : "";
      box.innerHTML = `${tiles}${this.filterStatus(periods.length, periods.length)}${periods.length ? `<section class="card" style="margin-top:var(--space-3);" data-filter-table><div class="table-wrap"><table class="data-table"><thead><tr><th>Month</th><th>State</th><th>Received not invoiced</th><th></th></tr></thead><tbody>${periods.map((period) => `<tr data-filter-row data-filter-primary data-filter-value="${this.esc(period.status)}"><td>${this.esc(period.label)}</td><td>${statusBadge(period.status)}${detail(period)}</td><td>${UI.money(period.grni_total)}</td><td><button type="button" class="btn btn-sm" data-preview="${this.esc(period.period)}">Preview</button></td></tr>`).join("")}</tbody></table></div></section><div data-filter-empty hidden>${UI.emptyState({ title: "No months in this view", text: "Choose All months to see the financial year.", compact: true })}</div>` : UI.emptyState({ title: "No close periods for this financial year", text: "Check the year and try again.", icon: "ti-calendar" })}`;
      box.querySelectorAll("[data-preview]").forEach((button) => button.addEventListener("click", () => this.previewMonth(button.dataset.preview)));
      this.wireFilters(box);
      this.renderBudgetPeriods(payload);
      const open = periods.findLast((period) => period.status === "open");
      if (open) await this.previewMonth(open.period);
    } catch (error) {
      if (!box.isConnected || !isCurrent()) return;
      box.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "the close periods", error })
        : UI.errorState({ title: "The close periods could not load", text: "Check the financial year and reload the page." });
      const budget = document.getElementById("closeBudget");
      if (budget) budget.innerHTML = "";
    }
  },

  renderBudgetPeriods(payload) {
    const box = document.getElementById("closeBudget");
    if (!box) return;
    const periods = payload.periods || [];
    const manage = Auth.can("budget.manage");
    const lock = periods.find((period) => period.period === payload.can_lock);
    const locked = periods.filter((period) => period.status === "locked").length;
    const closed = periods.filter((period) => period.status === "closed").length;
    const badges = periods.map((period) => {
      const tone = period.status === "closed" ? "done" : period.status === "locked" ? "done" : period.status === "open" ? "info" : "muted";
      const title = period.locked_by ? `Locked by ${period.locked_by_name || "a colleague"}${period.reason ? `: ${period.reason}` : ""}` : period.status;
      return `<span class="pill pill-${tone}" title="${this.esc(title)}">${this.esc(period.label)}</span>`;
    }).join(" ");
    const actions = [];
    if (manage && lock) actions.push(`<label class="field">Reason for locking ${this.esc(lock.label)}<input id="budgetLockReason" autocomplete="off"></label><button type="button" class="btn btn-primary" id="budgetLockGo">Lock ${this.esc(lock.label)}</button>`);
    if (manage && payload.can_close) actions.push(`<button type="button" class="btn btn-sm" id="budgetYearClose">Close FY ${this.esc(payload.fy)}</button>`);
    if (manage) actions.push(`<button type="button" class="btn btn-sm" id="budgetAdjustOpen">Adjust a budget</button>`);
    box.innerHTML = `<section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Budget Month Locks and Adjustments</h2></div></div>
      <div class="card-body">
        <p class="cell-muted">FY ${this.esc(payload.fy)} · ${this.esc(plural(closed, "closed month"))} · ${this.esc(plural(locked, "legacy lock"))} · ${payload.year_closed ? "year closed" : "year open"}</p>
        <div class="filter-bar" style="margin-top:var(--space-2);">${badges}</div>
        ${actions.length ? `<div class="btn-row" style="margin-top:var(--space-3);align-items:flex-end;">${actions.join("")}</div><div id="budgetLockNote" class="field-error" role="alert"></div>` : `<p class="cell-muted" style="margin-top:var(--space-3);">${manage ? "There is no budget lock or year-end action due now." : "Your role can read the locks but cannot change them."}</p>`}
        ${manage ? `<div id="budgetAdjust" hidden style="margin-top:var(--space-3);">
          ${UI.callout("info", "An adjustment is a proposal", "<p>Another finance person approves it before the budget changes.</p>")}
          <div class="form-grid" style="margin-top:var(--space-3);">
            <label>Kind<select id="budgetAdjKind"><option value="supplement">Supplement</option><option value="return">Return</option><option value="transfer">Transfer</option></select></label>
            <label>Account<input id="budgetAdjGl" placeholder="Account"></label>
            <label>Cost centre<input id="budgetAdjCc" placeholder="Cost centre"></label>
            <label>or place<input id="budgetAdjLoc" placeholder="Place"></label>
            <label>Month<input id="budgetAdjPeriod" placeholder="2026-12" value="${this.esc(payload.can_lock || "")}"></label>
            <label>Amount<input id="budgetAdjAmount" inputmode="decimal" placeholder="Amount"></label>
            <label>Transfer to cost centre<input id="budgetAdjToCc" placeholder="Cost centre"></label>
            <label>Reason<input id="budgetAdjReason" placeholder="Required"></label>
          </div>
          <div class="form-actions"><button type="button" class="btn btn-sm" id="budgetAdjustSend">Send for approval</button></div>
          <div id="budgetAdjustNote" class="field-error" role="alert"></div>
        </div>` : ""}
      </div></section>`;
    this.wireBudgetActions(payload);
  },

  wireBudgetActions(payload) {
    const fail = (id, result, fallback) => this.note(id, result.data.detail || fallback);
    document.getElementById("budgetLockGo")?.addEventListener("click", async () => {
      const reason = document.getElementById("budgetLockReason").value.trim();
      if (!reason) { UI.toast("Say why the month is locked.", "warning"); return; }
      const button = document.getElementById("budgetLockGo");
      button.disabled = true;
      try {
        const result = await API.postJSON(`/api/budgets/periods/${encodeURIComponent(payload.can_lock)}/lock`, { reason });
        if (!result.ok) { fail("budgetLockNote", result, "The month was not locked."); return; }
        UI.toast(result.data.closed_at ? `${result.data.period} is locked and its accounts are closed.` : `The budget for ${result.data.period} is locked; its accounts are not closed.`, "success");
        this.loadMonths();
      } catch {
        this.note("budgetLockNote", "The month was not locked. Reload the page to try again.");
      } finally {
        if (document.body.contains(button)) button.disabled = false;
      }
    });
    document.getElementById("budgetYearClose")?.addEventListener("click", async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        const result = await API.postJSON(`/api/budgets/years/${encodeURIComponent(payload.fy)}/close`, { note: "" });
        if (!result.ok) { fail("budgetLockNote", result, "The year was not closed."); return; }
        UI.toast(`FY ${result.data.fy} closed; ${UI.money(result.data.carried_total)} carried into the new year.`, "success");
        this.loadMonths();
      } catch {
        this.note("budgetLockNote", "The year was not closed. Reload the page to try again.");
      } finally {
        if (document.body.contains(button)) button.disabled = false;
      }
    });
    document.getElementById("budgetAdjustOpen")?.addEventListener("click", () => {
      const form = document.getElementById("budgetAdjust");
      if (form) form.hidden = !form.hidden;
    });
    document.getElementById("budgetAdjustSend")?.addEventListener("click", async () => {
      const value = (id) => document.getElementById(id).value.trim() || null;
      const kind = value("budgetAdjKind");
      const body = {
        kind,
        gl_code: value("budgetAdjGl"),
        cost_centre_code: value("budgetAdjCc"),
        location_code: value("budgetAdjLoc"),
        period: value("budgetAdjPeriod"),
        amount: value("budgetAdjAmount"),
        reason: value("budgetAdjReason"),
      };
      if (kind === "transfer") body.to = { cost_centre_code: value("budgetAdjToCc") };
      const button = document.getElementById("budgetAdjustSend");
      button.disabled = true;
      try {
        const result = await API.postJSON("/api/budgets/adjustments", body);
        this.note("budgetAdjustNote", result.ok
          ? `Sent: proposal ${result.data.proposal_id} waits for another finance person.`
          : (result.data.detail || "The adjustment was not sent."));
      } catch {
        this.note("budgetAdjustNote", "The adjustment was not sent. Reload the page to try again.");
      } finally {
        button.disabled = false;
      }
    });
  },

  async previewMonth(period) {
    const box = document.getElementById("closePreview");
    if (!box) return;
    const request = this.monthPreviewRequest = {};
    box.innerHTML = UI.loadingState(4, "Loading the month-end preview");
    let preview;
    try {
      preview = await API.getJSON(`/api/close/periods/${encodeURIComponent(period)}`);
    } catch {
      if (!box.isConnected || this.monthPreviewRequest !== request) return;
      box.innerHTML = UI.errorState({ title: "The month could not be read", text: "Reload the page to try again." });
      return;
    }
    if (!box.isConnected || this.monthPreviewRequest !== request) return;
    this.monthPreview = preview;
    const warnings = preview.warnings || [];
    const blocking = preview.blocking || [];
    box.innerHTML = UI.card({
      title: this.esc(preview.label),
      actions: statusBadge(preview.status),
      body: UI.facts([["Received not invoiced", UI.money(preview.grni_total)]]) +
        UI.dataTable({
          label: "Close checklist", empty: "No blockers or warnings",
          columns: [{ key: "item", label: "Check" }, { key: "amount", label: "Amount", numeric: true },
            { key: "state", label: "State" }, { key: "actions", label: "", sort: false }],
          rows: [...blocking.map((words) => ({ words, blocked: true })), ...warnings].map((row, index) => ({
            key: index, values: { amount: row.amount },
            cells: { item: this.esc(row.words), amount: UI.money(row.amount),
              state: UI.statusChip(row.blocked ? "Blocker" : "Warning", row.blocked ? "blocked" : "waiting"),
              actions: row.link ? `<a class="btn btn-sm" href="${this.esc(row.link)}">Review</a>` : "" },
          })),
        }) + this.monthDecisionBar(preview) +
        '<div id="monthGrni"></div><div id="monthNote" class="field-error" role="alert"></div>',
    });
    UI.bindTable(box.querySelector(".suite-table-scroll"));
    document.getElementById("monthCloseGo")?.addEventListener("click", () => this.closeMonth(period));
    document.getElementById("monthDraftExport")?.addEventListener("click", () => this.downloadExport(period, "draft"));
    document.getElementById("monthFinalExport")?.addEventListener("click", () => this.downloadExport(period, "final"));
    if (preview.status === "closed") this.loadGrni(period);
  },

  monthDecisionBar(preview) {
    const mayClose = Auth.can("budget.manage") && preview.status === "open" && !(preview.blocking || []).length;
    const mayExport = Auth.can("accounts.export");
    const actions = [];
    if (mayExport) actions.push(`<button type="button" class="btn" id="monthDraftExport">Download draft export</button>`);
    if (mayExport && preview.status === "closed") actions.push(`<button type="button" class="btn" id="monthFinalExport">Download final export</button>`);
    if (mayClose) actions.push(`<button type="button" class="btn" id="monthCloseGo">Close month</button>`);
    if (!actions.length) return "";
    return UI.decisionBar({
      note: preview.status === "closed" ? `Closed by ${this.esc(preview.closed_by || "a close role")} on ${UI.date(preview.closed_at)}.` : preview.status === "locked" ? "This month has a budget lock but no month-end close. It cannot be closed here." : "The close is final. Read the warnings before confirming.",
      fields: mayClose ? `<label class="field">Reason for closing<input id="monthReason" autocomplete="off"></label>` : "",
      actions: actions.join(""),
      label: `Month-end actions for ${preview.period}`,
    });
  },

  async closeMonth(period) {
    const reason = document.getElementById("monthReason").value.trim();
    if (!reason) {
      this.note("monthNote", "Say why the month is closed.");
      return;
    }
    const button = document.getElementById("monthCloseGo");
    button.disabled = true;
    try {
      const result = await API.postJSON(`/api/close/periods/${encodeURIComponent(period)}/close`, { reason });
      if (!result.ok) {
        this.note("monthNote", result.data.detail || "The month was not closed.");
        return;
      }
      UI.toast("Month closed and the final export stored.", "success");
      this.previewMonth(period);
      this.loadMonths();
    } catch {
      this.note("monthNote", "The month was not closed. Reload the page to try again.");
    } finally {
      button.disabled = false;
    }
  },

  async loadGrni(period) {
    const box = document.getElementById("monthGrni");
    if (!box) return;
    try {
      const payload = await API.getJSON(`/api/close/periods/${encodeURIComponent(period)}/grni`);
      box.innerHTML = `<div class="card-head"><div><h2 class="card-title">Frozen Received Not Invoiced</h2><p class="card-sub">${UI.money(payload.total)}</p></div></div><div class="table-wrap"><table class="data-table"><thead><tr><th>Order line</th><th>Item</th><th>Not invoiced</th><th>GL account</th></tr></thead><tbody>${payload.lines.map((line) => `<tr><td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(line.po_no)}">${this.esc(line.po_no)}</a> / ${this.esc(line.line_no)}</td><td>${this.esc(line.item_code)}</td><td>${UI.money(line.value)}</td><td>${this.esc(line.gl_code)}</td></tr>`).join("")}</tbody></table></div>`;
    } catch {
      box.innerHTML = UI.errorState({ title: "The frozen GRNI could not load", text: "Reload the page to try again." });
    }
  },

  async downloadExport(period, kind) {
    try {
      const response = await Auth.fetch(`${API.base}/api/close/exports/${encodeURIComponent(period)}?kind=${kind}`);
      if (!response.ok) {
        this.note("monthNote", "The accounting export could not be downloaded.");
        return;
      }
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = `accounts-${period}-${kind}.csv`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch {
      this.note("monthNote", "The accounting export could not be downloaded. Reload the page to try again.");
    }
  },

  // ---------------------------------------------------------------- GSTR-2B

  async gst(body, id) {
    // The tab and its two cards stay for every role; reading the comparisons needs invoice.view.
    const mayRead = Auth.can("invoice.view");
    if (mayRead && id) {
      body.innerHTML = UI.backLink("#/reconciliation/gstr2b", "GSTR-2B") + '<div id="gstResult" data-full-gst></div>';
      await this.openGst(id);
      return;
    }
    const upload = !mayRead
      ? this.withheld("GSTR-2B is not shown to your role: AP and finance roles can compare the portal file with the books.")
      : Auth.can("gst.reconcile")
        ? UI.decisionBar({

          fields: `<label class="field">GSTR-2B file<input id="gstFile" type="file" accept=".json,.csv"></label>`,
          actions: `<button type="button" class="btn" id="gstTemplate">CSV template</button><button type="button" class="btn" id="gstGo">Upload and compare</button>`,
          label: "GSTR-2B upload",
        })
        : `<p class="cell-muted">Read only.</p>`;
    body.innerHTML = `<details class="card"><summary class="btn${mayRead && Auth.can("gst.reconcile") ? " btn-primary" : ""}">Import GSTR-2B</summary>
      <div class="card-body">${upload}</div><div id="gstNote" class="card-body field-error" role="alert"></div></details>
      <div id="gstList"></div><div id="gstResult"></div>`;
    if (!mayRead) {
      document.getElementById("gstList").innerHTML = `<section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Comparisons Kept</h2></div></div><div class="card-body">${this.withheld("Only AP and finance roles read the comparisons kept.")}</div></section>`;
      return;
    }
    document.getElementById("gstTemplate")?.addEventListener("click", () => this.downloadGstTemplate());
    document.getElementById("gstGo")?.addEventListener("click", () => this.uploadGst());
    await this.loadGst();
  },

  async downloadGstTemplate() {
    try {
      const response = await Auth.fetch(`${API.base}/api/gst/gstr2b/template`);
      if (!response.ok) {
        this.note("gstNote", "The GSTR-2B template could not be downloaded.");
        return;
      }
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = "gstr2b.csv";
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch {
      this.note("gstNote", "The GSTR-2B template could not be downloaded. Reload the page to try again.");
    }
  },

  async uploadGst() {
    const file = document.getElementById("gstFile").files[0];
    if (!file) {
      this.note("gstNote", "Choose the GSTR-2B JSON or CSV file first.");
      return;
    }
    const button = document.getElementById("gstGo");
    button.disabled = true;
    const form = new FormData();
    form.append("file", file, file.name);
    try {
      const response = await Auth.fetch(`${API.base}/api/gst/gstr2b`, { method: "POST", body: form });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        this.note("gstNote", data.detail || "The file was not read.");
        return;
      }
      this.note("gstNote", data.already_imported ? "This file was imported before; showing the stored result." : "Comparison stored.");
      this.showGst(data, button);
      this.loadGst();
    } catch {
      this.note("gstNote", "The file was not read. Reload the page to try again.");
    } finally {
      button.disabled = false;
    }
  },

  async loadGst() {
    const box = document.getElementById("gstList");
    if (!box) return;
    try {
      const rows = await API.getJSON("/api/gst/gstr2b");
      const matchedCount = (row) => Number((row.outcomes || {}).matched || 0);
      const review = rows.filter((row) => matchedCount(row) < Number(row.documents)).length;
      const tiles = this.tiles([
        { label: "All comparisons", value: rows.length, filter: "all", active: true },
        { label: "Fully matched", value: rows.length - review, filter: "matched" },
        { label: "With differences", value: review, filter: "differences", tone: review ? "warning" : "" },
      ], "Filter GSTR-2B comparisons");
      const kind = (row) => matchedCount(row) < Number(row.documents) ? "differences" : "matched";
      if (!box.isConnected) return;
      box.innerHTML = tiles + '<div data-gst-table></div>';
      const host = box.querySelector("[data-gst-table]");
      const draw = (filter) => {
        const shown = rows.filter((row) => filter === "all" || kind(row) === filter);
        host.innerHTML = UI.dataTable({
          label: "GSTR-2B comparisons", open: true, minWidth: 695, empty: "No GSTR-2B comparisons",
          columns: [{ key: "period", label: "Period" }, { key: "gstin", label: "GSTIN" },
            { key: "documents", label: "Documents", numeric: true }, { key: "status", label: "Status" },
            { key: "outcomes", label: "Outcomes" }],
          rows: shown.map((row) => ({
            key: row.id, values: { period: row.period, documents: row.documents },
            cells: { period: UI.recordButton(UI.month(row.period)), gstin: UI.tableText(row.gstin, "doc-no"),
              documents: this.esc(row.documents),
              status: kind(row) === "matched" ? UI.statusChip("Matched", "done") : UI.statusChip("Differences", "waiting"),
              outcomes: UI.tableText(Object.entries(row.outcomes || {}).map(([key, count]) =>
                `${key.replace(/_/g, " ")} ${count}`).join(" · ")),
            },
          })),
        });
        UI.bindTable(host, { onOpen: (id, opener) => this.openGst(id, opener) });
      };
      draw("all");
      box.querySelectorAll("[data-filter-tile]").forEach((button) => button.addEventListener("click", () => {
        box.querySelectorAll("[data-filter-tile]").forEach((tile) => this.tileState(tile, tile === button));
        draw(button.dataset.filterTile);
      }));
    } catch {
      box.innerHTML = UI.errorState({ title: "GSTR-2B comparisons could not load", text: "Reload the page to try again." });
    }
  },

  async openGst(id, opener) {
    const host = document.getElementById("gstResult");
    const request = this.gstRequest = {};
    const current = () => host?.isConnected && this.gstRequest === request;
    try {
      const data = await API.getJSON(`/api/gst/gstr2b/${encodeURIComponent(id)}`);
      if (current()) this.showGst(data, opener);
    } catch (error) {
      if (current()) host.innerHTML = error.status === 403
        ? UI.noAccess({ what: "GSTR-2B comparison", error }) : UI.errorState({ title: "Comparison could not load" });
    }
  },

  showGst(data, opener) {
    const host = document.getElementById("gstResult");
    if (!host || !data.results) return;
    if (host.hasAttribute("data-full-gst")) {
      host.innerHTML = UI.objectHeader({
        title: "GSTR-2B comparison", number: data.gstin,
        facets: [["Period", UI.month(data.period)]],
      }) + '<div data-gst-detail></div>';
    } else {
      UI.openPreview(host, {
        id: "gstr-preview", title: "GSTR-2B comparison", number: data.gstin,
        href: data.id == null ? "" : `#/reconciliation/gstr2b/${encodeURIComponent(data.id)}`,
        facets: [["Period", UI.month(data.period)]], body: '<div data-gst-detail></div>',
      }, { opener });
    }
    const box = host.querySelector("[data-gst-detail]");
    const rows = data.results;
    const matched = rows.filter((row) => row.outcome === "matched").length;
    const differences = rows.length - matched;
    const tiles = this.tiles([
      { label: "All documents", value: rows.length, filter: "all", active: true },
      { label: "Matched", value: matched, filter: "matched" },
      { label: "Differences", value: differences, filter: "differences", tone: differences ? "warning" : "" },
    ], "Filter GSTR-2B documents");
    box.innerHTML = `<section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">${UI.month(data.period)} · ${this.esc(data.gstin)}</h2></div></div>
      ${tiles}${this.filterStatus(rows.length, rows.length)}
      ${rows.length ? `<div class="table-wrap" style="margin-top:var(--space-3);" data-filter-table><table class="data-table"><thead><tr><th>Outcome</th><th>Document</th><th>Supplier GSTIN</th><th>Ours</th><th>2B taxable</th><th>Differences</th></tr></thead><tbody>${rows.map((row) => `<tr data-filter-row data-filter-primary data-filter-value="${row.outcome === "matched" ? "matched" : "differences"}"><td>${statusBadge(row.outcome)}</td><td>${this.esc(row.doc_no)}<div class="cell-muted">${this.esc(row.doc_type)} · ${UI.date(row.doc_date)}</div></td><td class="doc-no">${this.esc(row.supplier_gstin)}</td><td>${this.esc(row.our_invoice_no || "—")}</td><td>${UI.money(row.taxable)}</td><td>${(row.differences || []).map((difference) => this.esc(difference)).join("; ")}${row.reason ? `<div class="cell-muted">${this.esc(row.reason)}</div>` : ""}</td></tr>`).join("")}</tbody></table></div><div data-filter-empty hidden>${UI.emptyState({ title: "No documents in this view", text: "Choose All documents to see the complete comparison.", compact: true })}</div>` : UI.emptyState({ title: "This comparison has no documents", icon: "ti-file-off" })}</section>`;
    this.wireFilters(box);
  },

  // ---------------------------------------------------------------- price measures

  async prices(body) {
    // The tab and its two cards stay for every role; the measures need price.view.
    if (!Auth.can("price.view")) {
      body.innerHTML = `<section class="card" style="margin-bottom:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Price Variance and Savings</h2></div></div>
        <div class="card-body">${this.withheld("Price measures are not shown to your role: buying and close roles can read each measure separately.")}</div></section>
        <section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Standard Price Versions</h2></div></div>
        <div class="card-body">${this.withheld("Only a buying person reads standard prices and proposes a new one for a second person to approve.")}</div></section>`;
      return;
    }
    await this.loadVendors();
    if (!document.body.contains(body)) return;
    body.innerHTML = `<form id="measureFilters" class="form-grid">
      <label>From<input id="measureFrom" name="from" type="date"></label><label>To<input id="measureTo" name="to" type="date"></label>
      <label>Item<input id="measureItem" name="item" type="search" autocomplete="off"></label>
      ${UI.filterSelect({ label: "Supplier", name: "supplier", options: [["", "All suppliers"], ...(this.vendors || []).map((row) => [row.code || row.id, row.name || row.legal_name || row.code])], value: "" })}
      </form>
      <div id="measureSummary"></div><div id="measureBody"></div>
      <details class="card"><summary class="btn">Standard prices</summary><div class="card-body">
        ${Auth.can("price.standard") ? UI.decisionBar({
          fields: `<label class="field">Item code<input id="stdItem" autocomplete="off"></label><label class="field">Price<input id="stdPrice" inputmode="decimal"></label><label class="field">Effective from<input id="stdFrom" type="date"></label><label class="field">Reason<input id="stdReason" autocomplete="off"></label>`,
          actions: `<button type="button" class="btn" id="stdGo">Propose a new price</button>`,
          label: "Propose a standard price",
        }) : `<p class="cell-muted">Read only.</p>`}
        <div id="stdNote" class="field-error" role="alert"></div><div id="stdVersions"></div></div></details>`;
    const form = body.querySelector("#measureFilters");
    UI.bindFilters(form, {
      panel: body.querySelector("#measureBody"),
      read: () => {
        const values = Object.fromEntries(new FormData(form));
        const valid = !values.from || !values.to || values.from <= values.to;
        UI.fieldError(form.elements.to, valid ? "" : "Choose a date on or after the start date.");
        return valid ? values : null;
      },
      onChange: (_, { isCurrent }) => this.loadMeasures(isCurrent),
    });
    document.getElementById("stdGo")?.addEventListener("click", () => this.proposeStandard());
    document.getElementById("stdItem")?.addEventListener("change", () => this.loadVersions(document.getElementById("stdItem").value.trim()));
    await this.loadMeasures();
  },

  async loadMeasures(isCurrent = () => true) {
    const summary = document.getElementById("measureSummary");
    const body = document.getElementById("measureBody");
    if (!summary || !body) return;
    if (!summary.firstElementChild) summary.innerHTML = UI.loadingState(3, "Loading price measures");
    const query = new URLSearchParams();
    const from = document.getElementById("measureFrom").value;
    const to = document.getElementById("measureTo").value;
    const item = document.getElementById("measureItem").value.trim();
    const supplier = document.getElementById("measureFilters").elements.supplier.value.trim();
    if (from) query.set("from", from);
    if (to) query.set("to", to);
    if (item) query.set("item", item);
    if (supplier) query.set("supplier", supplier);
    try {
      const payload = await API.getJSON(`/api/prices/measures${query.toString() ? `?${query}` : ""}`);
      if (!body.isConnected || !isCurrent()) return;
      this.measures = payload;
      const entries = Object.entries(payload);
      const choose = (key) => {
        this.measureKey = key;
        summary.querySelectorAll("[data-filter-tile]").forEach((button) => this.tileState(button, button.dataset.filterTile === key));
        this.showMeasure(key);
      };
      summary.innerHTML = entries.length ? this.tiles(entries.map(([key, value], index) => ({
        label: value.label,
        value: UI.money(value.total),
        sub: plural(value.rows.length, "line"),
        filter: key,
        active: index === 0,
      })), "Choose a price measure") : UI.emptyState({ title: "No price measures match these filters", text: "Try a wider date range or remove the item and supplier.", icon: "ti-coin" });
      summary.querySelectorAll("[data-filter-tile]").forEach((button) => button.addEventListener("click", () => choose(button.dataset.filterTile)));
      const active = entries.find(([key]) => key === this.measureKey)?.[0] || entries[0]?.[0];
      if (active) choose(active);
      else body.replaceChildren();
    } catch {
      if (body.isConnected && isCurrent()) summary.innerHTML = UI.errorState({ title: "Price measures could not load", text: "Reload the page to try again." });
    }
  },

  measureReference(row) {
    const routes = {
      invoice_line: "invoices",
      gr_line: "receiving",
      gr_reversal: "receiving",
      return_line: "returns",
      award: "rfqs",
      price_record: "contracts",
    };
    const route = routes[row.source_type];
    const no = row.source_type === "award" ? row.basis?.rfq
      : row.source_type === "price_record" ? row.basis?.contract
      : row.source_ref;
    const doc = route && no
      ? `<a class="doc-no" href="#/${route}/${encodeURIComponent(no)}">${this.esc(no)}</a>`
      : "";
    const label = typeof row.reference === "string" ? this.esc(row.reference) : "";
    return doc && label ? `${doc}<div class="cell-muted">${label}</div>` : doc || label || "—";
  },

  showMeasure(key) {
    const box = document.getElementById("measureBody");
    const measure = this.measures && this.measures[key];
    if (!box || !measure) return;
    const names = new Map((this.vendors || []).map((row) => [row.code || row.id, row.name || row.legal_name]));
    const amount = [{ key: "qty", label: "Quantity", numeric: true }, { key: "unit_price", label: "Unit price", numeric: true },
      { key: "reference_price", label: "Reference price", numeric: true }, { key: "amount", label: "Amount", numeric: true }];
    box.innerHTML = UI.card({
      title: this.esc(measure.label), actions: UI.money(measure.total),
      body: UI.dataTable({
        label: measure.label, minWidth: 965, empty: "No lines match these filters",
        columns: [{ key: "date", label: "Date" }, { key: "item", label: "Item" }, { key: "supplier", label: "Supplier" },
          { key: "order", label: "Order" }, ...amount, { key: "reference", label: "Reference" }],
        rows: measure.rows.map((row, index) => {
          const supplier = row.supplier_name || names.get(row.supplier_code);
          const item = row.item_name || row.description;
          return {
            key: index, values: { ...row, date: row.on_date },
            cells: { date: UI.date(row.on_date),
              item: UI.tableText(item || row.item_code, item ? "" : "doc-no"),
              supplier: UI.tableText(supplier || row.supplier_code, supplier ? "" : "doc-no"),
              order: row.po_no ? `<a class="doc-no" href="#/purchase-orders/${encodeURIComponent(row.po_no)}">${this.esc(row.po_no)}</a>` : "—",
              qty: this.esc(formatQty(row.qty)), unit_price: this.money(row.unit_price),
              reference_price: this.money(row.reference_price), reference: this.measureReference(row), amount: UI.money(row.amount) },
          };
        }),
      }),
    });
    UI.bindTable(box.querySelector(".suite-table-scroll"));
  },

  async proposeStandard() {
    const item = document.getElementById("stdItem").value.trim();
    const button = document.getElementById("stdGo");
    button.disabled = true;
    try {
      const result = await API.postJSON("/api/prices/standard", {
        item,
        price: document.getElementById("stdPrice").value.trim(),
        effective_from: document.getElementById("stdFrom").value,
        reason: document.getElementById("stdReason").value.trim(),
      });
      if (!result.ok) {
        this.note("stdNote", result.data.detail || "The standard price was not proposed.");
        return;
      }
      this.note("stdNote", `Proposed as ${result.data.proposal_id}; another authorised person decides it.`);
      this.loadVersions(item);
    } catch {
      this.note("stdNote", "The standard price was not proposed. Reload the page to try again.");
    } finally {
      button.disabled = false;
    }
  },

  async loadVersions(item) {
    const box = document.getElementById("stdVersions");
    if (!box || !item) return;
    try {
      const rows = await API.getJSON(`/api/prices/standard?item=${encodeURIComponent(item)}`);
      const count = (status) => rows.filter((row) => row.status === status).length;
      const tiles = this.tiles([
        { label: "All versions", value: rows.length, sub: item, filter: "all", active: true },
        { label: "Active", value: count("active"), filter: "active" },
        { label: "Proposed", value: count("proposed"), filter: "proposed", tone: count("proposed") ? "warning" : "" },
        { label: "Superseded", value: count("superseded"), filter: "superseded" },
        { label: "Rejected", value: count("rejected"), filter: "rejected" },
      ], "Filter standard price versions");
      box.innerHTML = `${tiles}${this.filterStatus(rows.length, rows.length)}${rows.length ? `<div class="table-wrap" style="margin-top:var(--space-3);" data-filter-table><table class="data-table"><thead><tr><th>Version</th><th>Price</th><th>From</th><th>To</th><th>Status</th></tr></thead><tbody>${rows.map((row) => `<tr data-filter-row data-filter-primary data-filter-value="${this.esc(row.status)}"><td>${this.esc(row.version)}</td><td>${UI.money(row.price)}</td><td>${UI.date(row.effective_from)}</td><td>${row.effective_to ? UI.date(row.effective_to) : "—"}</td><td>${statusBadge(row.status)}</td></tr>`).join("")}</tbody></table></div><div data-filter-empty hidden>${UI.emptyState({ title: "No versions in this view", text: "Choose All versions to see the price history.", compact: true })}</div>` : UI.emptyState({ title: "No standard price versions for this item", text: "A proposed version appears here after it is sent for approval.", icon: "ti-coin", compact: true })}`;
      this.wireFilters(box);
    } catch {
      box.innerHTML = UI.errorState({ title: "Standard price versions could not load", text: "Check the item code and try again." });
    }
  },
};
