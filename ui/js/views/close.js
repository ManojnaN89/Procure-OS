/**
 * Period close: order closure (short-close, two-track), month-end close, the GST credit check and price changes.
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
    ["gst", "GST credit check"],
    ["prices", "Price changes and savings"],
  ],
  // the legal term of a tab shows on hover (FinKit.TERMS)
  TAB_HINTS: { gst: "gst_credit" },


  tiles(items, label = "Filter this list") {
    return UI.filterChips({ label, items: items.map(({ filter, label, value, sub, active }) => ({
      key: filter, label, count: value, active, description: sub,
    })) });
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
    FinKit.styles();
    // the month's own page has one header, the month's: no title above it
    const monthPage = workSection === "month" && Auth.can("payment.view");
    container.innerHTML = `
      ${monthPage ? '<div hidden data-close-actions></div>' : `<div class="page-header page-header-row">
        <div><h1>Period close</h1></div><div class="page-actions" data-close-actions></div>
      </div>`}
      ${workSection ? "" : `<div class="tabs" id="closeTabs" role="tablist" aria-label="Close jobs">${this.TABS.map(([key, label], index) => `<button type="button" class="tab${index === 0 ? " active" : ""}" id="closeTab-${key}" data-tab="${key}" role="tab" aria-selected="${index === 0 ? "true" : "false"}" aria-controls="closeBody"${this.TAB_HINTS[key] ? ` title="${this.esc(FinKit.hint(this.TAB_HINTS[key]))}"` : ""}>${label}</button>`).join("")}</div>`}
      <div id="closeBody"${workSection ? "" : ' role="tabpanel" aria-labelledby="closeTab-orders"'}>${UI.loadingState(4, "Loading close…")}</div>`;
    const tabs = [...document.querySelectorAll("#closeTabs .tab")];
    const open = (button) => {
      container.querySelector("[data-close-actions]").replaceChildren();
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
    return ({ orders: () => this.orders(body), month: () => this.month(body, id), gst: () => this.gst(body, id), prices: () => this.prices(body) }[tab])();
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

  /** The one button of a row that opens a page; a role that cannot open it gets a short note, never a dead button. */
  stepLink(verb, href) {
    return href ? UI.nextStep(verb, { href })
      : UI.nextStep(verb, { data: { noAccess: "" }, title: "This item has no page to open for your role" });
  },

  /** Wire the notes of buttons that open nothing (`stepLink` without a page, a View that shows a line's note). */
  bindNotes(root) {
    root?.querySelectorAll("[data-no-access]").forEach((button) => button.addEventListener("click", () =>
      UI.toast("This item has no page to open for your role.", "info")));
    root?.querySelectorAll("[data-line-note]").forEach((button) => button.addEventListener("click", () =>
      UI.toast(button.dataset.lineNote, "info")));
  },

  /** A line's own page, when the role may open orders. */
  orderHref(no) {
    return Auth.can("po.create", "po.approve", "po.send", "grn.create", "invoice.view", "audit.view")
      ? `#/purchase-orders/${encodeURIComponent(no)}` : "";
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
      body.innerHTML = UI.recordEmpty("No orders are ready for closure review.");
      return;
    }
    const count = (status) => closable.filter((row) => row.status === status).length;
    const tiles = this.tiles([
      { label: "All reviewable orders", value: closable.length, filter: "all", active: true },
      { label: "With supplier", value: count("sent") + count("acknowledged"), filter: "with_supplier" },
      { label: "Partly received", value: count("part_received"), filter: "part_received", tone: count("part_received") ? "warning" : "" },
      { label: "Received", value: count("received"), filter: "received" },
      { label: "Closed", value: count("closed"), filter: "closed" },
    ], "Filter orders for closure");
    body.innerHTML = `${tiles}
      <div data-order-closure-list></div><div data-order-closure-preview></div>`;
    const host = body.querySelector("[data-order-closure-list]");
    const draw = (group) => {
      const shown = closable.filter((row) => group === "all" ||
        (["sent", "acknowledged"].includes(row.status) ? "with_supplier" : row.status) === group);
      host.innerHTML = UI.dataTable({
        label: "Order closure", worklist: true, open: true, empty: "No orders in this view",
        columns: [{ key: "order", label: "Number", type: "doc" }, { key: "supplier", label: "Supplier" },
          { key: "status", label: "Status", type: "status" }, { key: "total", label: "Amount", type: "money" }, UI.nextStepColumn()],
        rows: shown.map((row) => ({
          key: row.id, values: { total: row.total ?? row.amount },
          cells: { order: UI.documentNumber(row.id, { showType: false }), supplier: UI.tableText(row.supplier || "Supplier"),
            status: FinKit.status(this.orderWord(row.status), { act: row.status === "part_received", reason: row.status === "part_received" ? "A balance is still to come: review it for closure" : "" }),
            total: UI.listMoney(row.total ?? row.amount),
            actions: UI.nextStep(row.status === "closed" ? "View" : "Review", { data: { rowOpen: "" } }) },
        })),
      });
      UI.bindTable(host, { onOpen: (no, opener) => {
        const row = shown.find((entry) => String(entry.id) === no);
        this.openClosure(row, body.querySelector("[data-order-closure-preview]"), opener);
      } });
    };
    draw("all");
    UI.bindFilterChips(body, draw);
  },

  async openClosure(row, host, opener) {
    const no = row.id;
    const link = Auth.can("po.create", "po.approve", "po.send", "grn.create", "invoice.view")
      ? `#/purchase-orders/${encodeURIComponent(no)}` : "";
    const options = { id: "order-closure-preview", number: no, title: row.supplier || "Order closure",
      status: UI.statusChip(this.orderWord(row.status), "waiting", { act: true }), href: link, amount: UI.money(row.total ?? row.amount, true),
      body: UI.loadingState(4, "Loading order closure") };
    const panel = host.querySelector("dialog[open]") || UI.openPreview(host, options, { opener });
    this.reopenClosure = () => this.openClosure(row, host, opener);
    let order;
    const mayClose = Auth.can("po.create");
    const orderPath = `/api/purchase-orders/${encodeURIComponent(no)}`;
    const controlsRead = mayClose ? API.getJSON(orderPath + "/controls").catch(() => null) : null;
    try {
      order = await API.getJSON(orderPath);
    } catch {
      if (panel.open) panel.querySelector(".suite-side-body").innerHTML = UI.recordEmpty("This order could not load.");
      return;
    }
    const controls = await controlsRead;
    if (!panel.open) return;
    this.closureOrder = order;
    this.closureControls = controls;
    const closure = order.closure || {};
    const activity = (closure.short_closes || []).map((entry) => ({
      title: "Balance closure · " + Terms.plain(entry.status), date: entry.asked_on || entry.at || entry.asked_at,
      detail: UI.person(entry.approver, entry.approver_name),
    }));
    const canClose = controls?.can_close_balance;
    UI.refreshPanel(panel, { ...options, body: mayClose && !controls
      ? UI.recordEmpty("Closure actions could not load.") : "",
      status: UI.statusChip(this.orderWord(order.status), order.status === "closed" ? "draft" : "waiting", { act: true }), owner: canClose ? "Buyer" : "",
      nextStep: closure.supply_done ? closure.settled ? "Supply and settlement complete" : "Await settlement" : "Review open supply",
      items: `<div id="closureDetail">${this.closureDocument(order)}</div>`, activity,
      insight: closure.blockers?.length ? UI.insight({ summary: closure.blockers.map((entry) => entry.words).filter(Boolean).join(" · ") }) : "",
      footer: canClose ? '<div id="closureAction"></div>' : "",
    });
    const detail = panel.querySelector("#closureDetail");
    detail.querySelectorAll(".suite-table-scroll").forEach((table) => UI.bindTable(table));
    detail.querySelectorAll(".close-line").forEach((input) => {
      input.addEventListener("change", () => this.previewClosure(order));
    });
    if (canClose) this.previewClosure(order, null);
  },

  /** An order's state in the words of the closure list ("With supplier", "Partly received"). */
  orderWord(status) {
    return ["sent", "acknowledged"].includes(String(status)) ? "With supplier" : FinKit.word(status);
  },

  closureDocument(order) {
    const closure = order.closure || {};
    const closed = order.status === "closed";
    // a step is named for what it waits for until it is done: Supply, then Supply complete
    const steps = [
      { name: closure.supply_done ? "Supply complete" : "Supply", done: Boolean(closure.supply_done),
        lines: closure.supply_done && closure.supply_done_on ? [UI.date(closure.supply_done_on, { short: true })] : [] },
      { name: closure.settled ? "Settled" : "Settlement", done: Boolean(closure.settled),
        lines: !closure.settled && closure.blockers?.length ? [plural(closure.blockers.length, "thing", "things") + " open"] : [] },
      { name: closed ? "Closed" : "Closure", done: closed },
    ];
    const stages = `<div class="rec-std-head fin-inline-trail"><div class="rec-std-trail">${FinKit.trail(steps, steps.findIndex((step) => !step.done), "Order closure progress")}</div></div>`;
    const canClose = this.closureControls?.can_close_balance;
    const lines = UI.card({
      title: "Order lines",
      body: UI.dataTable({
        label: "Order lines", minWidth: 515,
        columns: [{ key: "line", label: "Line", width: 45 }, { key: "item", label: "Item" },
          { key: "qty", label: "Ordered", numeric: true, width: 83 },
          { key: "received", label: "Received", numeric: true, width: 75 },
          { key: "status", label: "Status", width: 108 },
          ...(canClose ? [{ key: "close", label: "Close", width: 58, sort: false }] : [])],
        rows: order.lines.map((line) => ({
          key: line.line_no, values: { qty: line.qty, received: line.received_qty },
          cells: {
            line: this.esc(line.line_no), item: UI.tableText(line.name || line.description || line.item_name || "Item"),
            qty: `${this.esc(formatQty(line.qty))} ${this.esc(String(line.uom || "").toUpperCase())}`,
            received: this.esc(formatQty(line.received_qty)), status: FinKit.status(this.orderWord(line.status)),
            close: canClose && ["open", "part_received", "short_closed"].includes(line.status)
              ? `<input type="checkbox" class="close-line" value="${this.esc(line.line_no)}" aria-label="Close balance on line ${this.esc(line.line_no)}">` : "",
          },
        })),
      }),
    });
    return stages + lines;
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
      if (action.isConnected && this.closureRequest === request) {
        action.innerHTML = UI.recordEmpty("The short-close preview could not load. Choose lines with a balance still to come.");
      }
      return;
    }
    if (!action.isConnected || this.closureRequest !== request) return;
    this.closurePreview = preview;
    this.closureAction(order, this.closureControls, preview);
  },

  closureAction(order, controls, preview) {
    const box = document.getElementById("closureAction");
    if (!box) return;
    if (!controls?.can_close_balance) return;
    if (!preview) {
      box.innerHTML = UI.recordEmpty("Select lines to close.");
      return;
    }
    const flags = (preview.flags || []).map((flag) => UI.displayText(flag.words)).join(" · ");
    const lines = preview.lines.map((line) => line.line);
    const needsApproval = preview.risk === "high";
    box.innerHTML = `${UI.callout(needsApproval ? "warning" : "info", needsApproval ? "Approval required" : "Immediate closure", UI.facts([
      ["Value", UI.money(preview.value, true)],
      ["Approver", preview.approver ? this.esc(UI.person(preview.approver, preview.approver_name, "Approver")) : ""],
      ["Flags", this.esc(flags)],
      ["Rule", this.esc(UI.ruleWords(preview.rule.code + " v" + preview.rule.version))],
    ]))}
      ${UI.decisionBar({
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
      try {
        const result = await API.postJSON(`/api/purchase-orders/${encodeURIComponent(order.id)}/close-balance`, { reason, lines });
        if (!result.ok) {
          this.note("closeBalanceNote", FinKit.errorText(result, "The balance could not be closed."));
          return;
        }
        const pending = result.data.status === "waiting_approval";
        const owner = UI.person(result.data.approver, result.data.approver_name, "the approver");
        UI.actionToast({ number: order.id, outcome: pending ? "balance closure requested" : "balance closed",
          next: { message: pending ? `Waiting for ${owner}` : "Order closes when supply and settlement are complete" },
          href: `#/purchase-orders/${encodeURIComponent(order.id)}` });
        if (button.isConnected) await this.reopenClosure();
      } catch {
        this.note("closeBalanceNote", "The server could not be reached. Reload to check the order status.");
      } finally { button.disabled = false; }
    });
  },

  // ---------------------------------------------------------------- month-end close

  currentFy() {
    const [y, m] = businessToday().split("-").map(Number);
    const year = m >= 4 ? y : y - 1;
    return `${year}-${String((year + 1) % 100).padStart(2, "0")}`;
  },

  /** A close period's state in words. */
  PERIOD_WORDS: { open: "Open", locked: "Locked", future: "Not started", closed: "Closed" },

  async month(body, id) {
    // The tab and its cards stay for every role; the periods themselves need payment.view.
    const mayRead = Auth.can("payment.view");
    if (mayRead) {
      body.innerHTML = `${id ? UI.backLink("#/budgets-period-close/period-close", "Period close") : ""}<div id="closePreview" data-full-month></div>`;
      try {
        const payload = await API.getJSON(`/api/close/periods?fy=${encodeURIComponent(Router.context?.params?.fy || this.currentFy())}`);
        this.closePeriods = payload;
        const period = id || payload.can_lock || [...(payload.periods || [])].reverse().find((entry) => entry.status !== "future")?.period;
        if (!period) { body.querySelector("#closePreview").innerHTML = UI.recordEmpty("No month has ended yet."); return; }
        await this.previewMonth(period);
      } catch (error) {
        if (body.isConnected) body.innerHTML = error?.status === 403 ? UI.noAccess({ what: "the close periods" })
          : UI.errorState({ title: "The close periods could not load", text: "Reload the page to try again." });
      }
      return;
    }
    body.innerHTML = `${mayRead ? `<form id="closeFilters" class="form-grid fin-narrow-filter">
      <label>Financial year<input id="closeFy" name="fy" value="${this.esc(Router.context?.params?.fy || this.currentFy())}" autocomplete="off" pattern="[0-9]{4}-[0-9]{2}" required></label>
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
    box.innerHTML = `<section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Budget month locks and adjustments</h2></div></div>
      <div class="card-body">${this.withheld("Only finance and close roles read the lock history; a second finance person approves an adjustment.")}</div></section>`;
  },

  async loadMonths(isCurrent = () => true, selectedPeriod) {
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
        { label: "Not started", value: count("future"), filter: "future" },
        { label: "Closed", value: count("closed"), filter: "closed" },
      ], "Filter close periods");
      box.innerHTML = tiles + '<div data-period-register></div>';
      const host = box.querySelector("[data-period-register]");
      const draw = (filter) => {
        const shown = periods.filter((period) => filter === "all" || period.status === filter);
        host.innerHTML = UI.dataTable({
          label: "Close periods", worklist: true, open: true, empty: "No close periods in this view",
          columns: [{ key: "month", label: "Month", width: 120 }, { key: "note", label: "Lock reason" },
            { key: "state", label: "Status", type: "status" },
            { key: "grni", label: "Goods vs invoices", type: "money", width: 170 }, UI.nextStepColumn()],
          rows: shown.map((period) => {
            const due = period.status === "open" && period.period === payload.can_lock;
            return {
              key: period.period, values: { month: period.period, grni: period.grni_total },
              cells: {
                month: UI.tableText(UI.month(period.period)),
                state: FinKit.status(this.PERIOD_WORDS[period.status] || FinKit.word(period.status), { act: due, reason: due ? "This is the month to close next" : "" }),
                grni: period.grni_total == null ? "—" : UI.listMoney(period.grni_total),
                note: UI.tableText(period.locked_by ? [period.locked_by_name, UI.displayText(period.reason)].filter(Boolean).join(" · ") : "—"),
                actions: UI.nextStep(due ? "Review" : "View", { data: { rowOpen: "" } }),
              },
            };
          }),
        });
        UI.bindTable(host, { onOpen: (period, opener) => this.previewMonth(period, opener) });
      };
      draw("all");
      UI.bindFilterChips(box, draw);
      this.renderBudgetPeriods(payload);
      const linkedAdjustment = Router.context?.params?.adjust === "true" && document.getElementById("budgetAdjust");
      if (linkedAdjustment) {
        linkedAdjustment.hidden = false;
        linkedAdjustment.querySelector("select")?.focus();
      } else {
        const next = selectedPeriod || payload.can_lock || [...periods].reverse().find((period) => period.status !== "future")?.period;
        if (next) await this.previewMonth(next);
      }
    } catch (error) {
      if (!box.isConnected || !isCurrent()) return;
      box.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "the close periods" })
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
    const actions = [];
    if (manage && lock) actions.push(`<label class="field">Reason for locking ${this.esc(lock.label)}<input id="budgetLockReason" autocomplete="off"></label><button type="button" class="btn btn-primary" id="budgetLockGo">Lock ${this.esc(lock.label)}</button>`);
    if (manage && payload.can_close) actions.push(`<button type="button" class="btn btn-sm" id="budgetYearClose">Close FY ${this.esc(payload.fy)}</button>`);
    if (manage) actions.push(`<button type="button" class="btn btn-sm" id="budgetAdjustOpen">Adjust a budget</button>`);
    box.innerHTML = `<section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Budget month locks and adjustments</h2></div></div>
      <div class="card-body">
        <p class="cell-muted">FY ${this.esc(payload.fy)} · ${this.esc(plural(closed, "closed month"))} · ${this.esc(plural(locked, "locked month"))} · ${payload.year_closed ? "Year closed" : "Year open"}</p>
        ${actions.length ? `<div class="btn-row fin-gap-top" style="align-items:flex-end;">${actions.join("")}</div><div id="budgetLockNote" class="field-error" role="alert"></div>` : ""}
        ${manage ? `<div id="budgetAdjust" hidden style="margin-top:var(--space-3);">
      <p class="cell-muted text-sm">Another finance person approves the adjustment before the budget changes.</p>
          <div class="form-grid" style="margin-top:var(--space-3);">
            <label>Kind<select id="budgetAdjKind"><option value="supplement">Supplement</option><option value="return">Return</option><option value="transfer">Transfer</option></select></label>
            <label>Account<input id="budgetAdjGl" placeholder="Account"></label>
            <label>Cost centre<input id="budgetAdjCc" placeholder="Cost centre"></label>
            <label>Place (in place of a cost centre)<input id="budgetAdjLoc" placeholder="Place"></label>
            <label>Month<input id="budgetAdjPeriod" placeholder="2026-12" value="${this.esc(payload.can_lock || "")}"></label>
            <label>Amount<input id="budgetAdjAmount" inputmode="decimal" placeholder="Amount"></label>
            <label>Transfer to cost centre<input id="budgetAdjToCc" placeholder="Cost centre"></label>
            <label>Reason<input id="budgetAdjReason" placeholder="Required"></label>
          </div>
          ${UI.formActions({ primary: '<button type="button" class="btn btn-primary" id="budgetAdjustSend">Send for approval</button>' })}
          <div id="budgetAdjustNote" class="field-error" role="alert"></div>
        </div>` : ""}
      </div></section>`;
    this.wireBudgetActions(payload);
  },

  wireBudgetActions(payload) {
    const fail = (id, result, fallback) => this.note(id, FinKit.errorText(result, fallback));
    document.getElementById("budgetLockGo")?.addEventListener("click", async () => {
      const reason = document.getElementById("budgetLockReason").value.trim();
      if (!reason) { UI.toast("Say why the month is locked.", "warning"); return; }
      const button = document.getElementById("budgetLockGo");
      button.disabled = true;
      try {
        const result = await API.postJSON(`/api/budgets/periods/${encodeURIComponent(payload.can_lock)}/lock`, { reason });
        if (!result.ok) { fail("budgetLockNote", result, "The month was not locked."); return; }
        UI.actionToast({ outcome: `${UI.month(result.data.period)} budget locked`,
          next: { message: result.data.closed_at ? "Accounts closed" : "Accounts still open" }, href: "#/budgets-period-close/period-close" });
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
        UI.actionToast({ outcome: `FY ${result.data.fy} closed`,
          next: { message: `${UI.money(result.data.carried_total, true)} carried into the new year` }, href: "#/budgets-period-close/period-close" });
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
        if (!result.ok) { fail("budgetAdjustNote", result, "The adjustment was not sent."); return; }
        this.note("budgetAdjustNote", "Waiting for another Finance approver.");
        UI.actionToast({ outcome: "Budget adjustment proposed", next: { message: "Waiting for another Finance approver" },
          href: "#/budgets-period-close/period-close" });
      } catch {
        this.note("budgetAdjustNote", "The adjustment was not sent. Reload the page to try again.");
      } finally {
        button.disabled = false;
      }
    });
  },

  async previewMonth(period, opener) {
    const host = document.getElementById("closePreview");
    if (!host) return;
    const request = this.monthPreviewRequest = {};
    const href = `#/budgets-period-close/period-close/${encodeURIComponent(period)}`;
    const base = { id: "close-period-preview", title: UI.month(period), href };
    const inline = host.querySelector("[data-month-inline]");
    if (opener && inline) inline.hidden = true;
    const panel = opener ? UI.openPreview(host, { ...base, body: UI.skeletonRows(4, "Loading close period") }, { opener, onClose: () => {
      if (inline) {
        inline.hidden = false;
        const restore = host.dataset.inlinePeriod;
        if (restore && !inline.firstElementChild) queueMicrotask(() => {
          if (host.isConnected && host.querySelector("[data-month-inline]") === inline) void this.previewMonth(restore);
        });
      }
    } }) : host.querySelector("dialog[open]");
    const box = panel || host;
    if (!panel) box.innerHTML = UI.loadingState(4, "Loading the month-end preview");
    let preview;
    try {
      preview = await API.getJSON(`/api/close/periods/${encodeURIComponent(period)}`);
    } catch {
      if (!box.isConnected || this.monthPreviewRequest !== request) return;
      (panel?.querySelector(".suite-side-body") || box).innerHTML = UI.errorState({ title: "The month could not be read",
        text: "Reload the page to try again." });
      return;
    }
    if (!box.isConnected || this.monthPreviewRequest !== request) return;
    this.monthPreview = preview;
    const blocking = preview.blocking || [];
    const options = { ...base, title: preview.label || base.title,
      status: UI.statusChip(this.PERIOD_WORDS[preview.status] || FinKit.word(preview.status), preview.status === "open" ? "waiting" : "draft", { act: true }), owner: "Finance",
      nextStep: preview.status === "closed" ? "Final export available" : blocking.length ? "Review period status" : "Review the close checklist",
      facets: [["Goods vs invoices", preview.grni_total == null ? "" : UI.money(preview.grni_total, true)]] };
    const warnings = this.monthChecklist(preview);
    const { tasks, activity } = await this.closeTasks(preview);
    if (!box.isConnected || this.monthPreviewRequest !== request) return;
    const checklist = this.closeTaskTable(this.orderedTasks(tasks, preview));
    const checks = tasks.filter((task) => task.check);
    const done = checks.filter((task) => task.state === "done" || task.state === "accepted").length;
    const left = preview.left || [];
    const history = DocTimeline.table([...activity].reverse().map((entry) => ({ at: entry.date, who: entry.who || "—", what: entry.title, detail: entry.detail })),
      "No close activity recorded.");
    const summary = tasks.find((task) => task.key === "accrue");
    const accrual = summary && UI.money(summary.amount, true);
    const insight = summary && opener ? UI.insight({ summary: `${accrual} goods vs invoices at ${UI.month(period)} month-end.` }) : "";
    const warningsCard = UI.card({ title: "Close checks and warnings", body: warnings });
    const footer = this.monthDecisionBar(preview) + '<div id="monthNote" class="field-error" role="alert"></div>';
    const grni = '<div id="monthGrni"></div>';
    if (panel) {
      if (inline) inline.replaceChildren();
      UI.refreshPanel(panel, { ...options, items: checklist, body: warningsCard + grni, insight, activity, footer });
    }
    else {
      // a record: one header for the month, the trail, then the checklist, the months and the history
      host.dataset.inlinePeriod = period;
      const closed = preview.status === "closed";
      // close rule A (owner 11 Dec): the server says when every check is done or accepted
      const mayClose = Auth.can("budget.manage") && preview.status === "open" && Boolean(preview.can_close);
      const [year, number] = period.split("-").map(Number);
      const ended = new Date(Date.UTC(year, number, 0)).toISOString().slice(0, 10);
      const ordered = this.orderedTasks(tasks, preview);
      const warnings = ordered.filter((task) => task.state === "warning").length;
      const frozen = summary?.amount == null ? "" : UI.listMoney(summary.amount);
      const finalButton = closed && Auth.can("accounts.export") ? '<button type="button" class="btn btn-primary" id="monthFinalExport">Download final export</button>' : "";
      const more = Auth.can("accounts.export") ? [UI.moreItem("Download draft export", { id: "monthDraftExport", icon: "file-download" })] : [];
      const steps = [
        { name: "Month ended", state: "done", lines: [UI.date(ended, { short: true })] },
        { name: "Checks", state: done === checks.length ? "done" : "part", lines: [{ text: `${done} of ${checks.length} done`, tone: "amount" }, warnings ? plural(warnings, "warning") : ""] },
        { name: "Close", state: closed ? "done" : blocking.length ? "late" : mayClose ? "now" : "todo", lines: closed && preview.closed_at ? [UI.date(preview.closed_at, { short: true })] : [] },
        { name: "Final export", state: closed ? "now" : "todo", lines: [] },
      ];
      const sentence = closed ? `<b>Closed</b>${preview.closed_at ? ` · ${UI.date(preview.closed_at)}` : ""} · the final export is ready`
        : blocking.length ? `<b>Cannot close yet</b> · <span class="is-red">${this.esc(UI.youIn(UI.displayText(blocking[0])))}</span>${blocking.length > 1 ? ` · ${blocking.length - 1} more` : ""}`
        : left.length ? `<b>Cannot close yet</b> · ${plural(left.length, "check")} neither done nor accepted: ${left.map((words) => this.esc(UI.youIn(words))).join("; ")}`
        : `<b>Ready to close</b> · every check is done or accepted`
          + (frozen ? ` · <span class="is-with">closing freezes ${frozen} to accrue and locks ${this.esc(preview.label || UI.month(period))}</span>` : "");
      const periods = this.closePeriods?.periods || [];
      const tabs = [
        { key: "checklist", label: "Checklist", count: checks.length, html: `<div data-month-checklist>${this.closeTaskTable(ordered)}</div>${closed ? '<div id="monthGrni"></div>' : ""}<div id="monthNote" class="field-error fin-pad" role="alert"></div>` },
        ...(periods.length ? [{ key: "months", label: "Months", count: periods.length, html: `<div data-month-months>${this.monthsTable(periods)}</div>` }] : []),
        ...(Auth.can("budget.manage") ? [{ key: "budget", label: "Budget", html: '<div id="closeBudget" class="fin-pad"></div>' }] : []),
        { key: "history", label: "History", html: history },
      ];
      box.innerHTML = '<div data-month-inline>' + UI.recordHeader({
        number: `FY ${this.closePeriods?.fy || ""}`.trim(), title: preview.label || UI.month(period), status: options.status,
        facts: [["Month ended", UI.date(ended)], ["Checks done", `${done} of ${checks.length}`], ["Warnings", warnings ? String(warnings) : "None"],
          ["To accrue", frozen ? `${frozen}${summary?.detail ? ` · ${this.esc(summary.detail.replace(/ uninvoiced/, ""))}` : ""}` : ""]],
        primary: "", more,
      }) + FinKit.trailCard({ label: "Month-end progress", steps, status: sentence,
        action: closed ? finalButton : Auth.can("budget.manage") && preview.status === "open"
          ? `<button type="button" class="btn btn-primary" id="monthCloseOpen"${mayClose ? "" : ` disabled title="${this.esc(left.length ? "Each check must be done or accepted with a reason first" : UI.displayText(blocking[0] || ""))}"`}>Close month</button>` : "" })
        + FinKit.tabsCard("monthTabs", tabs, "checklist") + "</div>";
      box.querySelector("h1")?.setAttribute("data-fixed-title", "");
      if (this.closePeriods && box.querySelector("#closeBudget")) this.renderBudgetPeriods(this.closePeriods);
      const months = box.querySelector("[data-month-months] .suite-table-scroll");
      if (months) UI.bindTable(box.querySelector("[data-month-months]"), { onOpen: (key) => { location.hash = `#/budgets-period-close/period-close/${encodeURIComponent(key)}`; } });
      box.querySelector("#monthCloseOpen")?.addEventListener("click", async (event) => {
        const values = await InvoicesView.decisionDialog(`Close ${preview.label || UI.month(period)}?`, { required: true, release: false });
        if (values) await this.closeMonth(period, box, values.text);
        else event.currentTarget.focus();
      });
    }
    this.bindNotes(box);
    this.bindCheckActions(box, period);
    box.querySelectorAll(".suite-table-scroll").forEach((table) => UI.bindTable(table));
    box.querySelector("#monthCloseGo")?.addEventListener("click", (event) => {
      const fields = event.currentTarget.closest(".decision-bar");
      if (!fields.querySelector("#monthReason").value.trim()) {
        this.note("monthNote", "Enter a reason for closing.");
        fields.querySelector("#monthReason").focus();
        return;
      }
      UI.confirmInline(event.currentTarget, { question: `Close ${options.title}?`, yesLabel: "Close month",
        onYes: () => this.closeMonth(period, box) });
    });
    box.querySelector("#monthDraftExport")?.addEventListener("click", () => this.downloadExport(period, "draft"));
    box.querySelector("#monthFinalExport")?.addEventListener("click", () => this.downloadExport(period, "final"));
    if (preview.status === "closed") this.loadGrni(period);
  },

  /**
   * The month's checks as the server reads them (`preview.checks`, owner 11 Dec close rule A): done, accepted with a
   * reason, or open, who each is with and what this person may do on it. The frozen goods vs invoices figure is one more
   * row that never blocks the close. The history adds the statements imported and the checks accepted.
   */
  async closeTasks(preview) {
    const month = preview.period;
    const start = `${month}-01`;
    const [year, number] = month.split("-").map(Number);
    const end = new Date(Date.UTC(year, number, 0)).toISOString().slice(0, 10);
    const read = (allowed, path) => allowed ? API.getJSON(path).catch(() => null) : Promise.resolve(null);
    const [grni, statements] = await Promise.all([
      preview.status === "closed" || preview.status === "future" ? null : read(Auth.can("payment.view", "invoice.view"),
        `/api/reconciliation/received-not-invoiced?as_of=${end}`),
      read(Auth.can("payment.view", "invoice.view"), "/api/reconciliation/vendor-statements"),
    ]);
    const inPeriod = statements?.filter((row) => row.period_from <= end && row.period_to >= start) || [];
    const tasks = (preview.checks || []).map((check) => ({
      key: check.key, label: check.label, state: check.status, check: true, amount: check.amount, detail: check.words,
      with: check.with, href: check.link || "", mayAct: Boolean(check.may_act), canRemind: Boolean(check.can_remind),
      remindedToday: Boolean(check.reminded_today), accepted: check.accepted,
    }));
    const accrual = preview.grni_total ?? grni?.not_invoiced;
    if (accrual != null) tasks.push({
      key: "accrue", label: `Goods vs invoices, as of ${UI.date(end, { short: true })}`, state: "frozen", amount: accrual,
      detail: grni ? plural(grni.lines.filter((row) => Number(row.not_invoiced)).length, "uninvoiced line") : "",
      href: "#/reconciliation?view=goods",
    });
    const activity = inPeriod.filter((row) => row.imported_at).map((row) => ({
      title: "Supplier statement imported", date: row.imported_at, detail: row.supplier || row.supplier_code,
    }));
    for (const check of preview.checks || []) {
      if (check.accepted) activity.push({ title: `Accepted: ${check.label}`, date: check.accepted.at, who: check.accepted.by_name || "", detail: check.accepted.reason });
    }
    if (preview.closed_at) activity.push({
      title: "Month closed", date: preview.closed_at, who: UI.person(preview.closed_by, preview.closed_by_name),
    });
    activity.sort((left, right) => right.date.localeCompare(left.date));
    return { tasks, activity: activity.slice(0, 8) };
  },

  /** The checks worst first: open, then the warnings the checks do not cover, then accepted, frozen and done. */
  orderedTasks(tasks, preview) {
    const covered = new Set(["bank_open", "short_close", "money_open", "gstr2b"]);
    const links = { msme: "#/reconciliation?view=msme" };
    const extra = (preview.warnings || []).filter((row) => !covered.has(row.code) && row.words).map((row) => ({
      key: row.code || row.words, label: UI.displayText(row.words), state: "warning", amount: row.amount, href: links[row.code] || row.link }));
    const rank = (task) => ({ open: 1, warning: 2, accepted: 3, frozen: 4 })[task.state] || 5;
    return [...tasks, ...extra].map((task, index) => ({ ...task, index })).sort((a, b) => rank(a) - rank(b) || a.index - b.index);
  },

  /**
   * The checks as one table: what (linked to its page), who it is with (the person's name from the server), its state,
   * the amount, and one action: Accept with a reason (Finance, on an open check), Remind when it is with someone else,
   * else Review or View. Reasons are on hover.
   */
  closeTaskTable(tasks) {
    const word = { done: "Done", accepted: "Accepted", open: "To do", warning: "Warning", frozen: "Frozen at close" };
    const mayAccept = Auth.can("budget.manage");
    const reasonOf = (task) => task.state === "accepted" && task.accepted
      ? `Accepted by ${task.accepted.by_name || "Finance"}: ${task.accepted.reason}`
      : task.state === "warning" ? "Needs a look before the month closes. It does not block the close." : task.detail || "";
    // one button a row (the kit folds two into a menu): Accept on an open check this person may accept, Remind on one
    // with someone else, else the check's page; the check's name links to its page whenever there is one
    const actions = (task) => {
      const open = task.state === "open";
      // a check with someone else offers Remind (owner 11 Dec), even when this person could also do its work
      if (task.canRemind) return UI.nextStep("Remind", task.remindedToday
        ? { data: { checkRemind: task.key, reminded: "" }, title: `${task.with?.name || "They"} was reminded today` }
        : { data: { checkRemind: task.key }, title: `Send ${task.with?.name || "them"} a task` });
      if (open && task.mayAct && mayAccept) return UI.nextStep("Accept", { data: { checkAccept: task.key }, title: "Accept what is still open, with a written reason", aria: `Accept ${task.label} with a reason` });
      if (task.href) return UI.nextStep(open || task.state === "warning" ? "Review" : "View", { href: task.href });
      return task.check ? "" : this.closeWarningLink(task.href, "Review");
    };
    const name = (task) => {
      const hover = [task.label, task.detail].filter(Boolean).join(" · ");
      return task.href && task.check ? `<a class="suite-cell-text" href="${this.esc(task.href)}" title="${this.esc(hover)}">${this.esc(task.label)}</a>` : UI.tableText(task.label, "", hover);
    };
    return FinKit.table({
      label: "Month-end checks", worklist: true, emptyText: "No checks for this month.",
      // "With" names the person a check is with (owner 11 Dec): a plain column that never hides on a narrow laptop
      columns: [{ key: "task", label: "Check" }, { key: "owner", label: "With", width: 150 },
        { key: "status", label: "Status", type: "status" }, { key: "amount", label: "Amount", type: "money" }, UI.nextStepColumn()],
      rows: tasks.map((task) => ({
        key: task.key, values: { amount: task.amount },
        cells: { task: name(task),
          owner: UI.tableText(task.with ? (task.with.user_id === Auth.me?.user_id ? "You" : task.with.name) : task.check ? "Nobody holds the role" : "—",
            "", task.with ? `${task.with.name} · ${task.with.role}` : ""),
          amount: task.amount == null ? "—" : UI.listMoney(task.amount),
          status: FinKit.status(word[task.state] || FinKit.word(task.state), { act: task.state === "open", tone: "waiting", reason: reasonOf(task) }),
          actions: actions(task) },
      })),
    });
  },

  /** Accept with reason and Remind on the checklist rows; the month is read again after either. */
  bindCheckActions(box, period) {
    const note = (text) => { const host = box.querySelector("#monthNote"); if (host) host.textContent = text; };
    const send = async (button, path, body, outcome) => {
      button.disabled = true;
      try {
        const res = await API.postJSON(`/api/close/periods/${encodeURIComponent(period)}/checks/${encodeURIComponent(button.dataset.checkAccept || button.dataset.checkRemind)}/${path}`, body);
        if (!res.ok) { note(FinKit.errorText(res, "That did not work.")); button.disabled = false; return; }
        UI.toast(outcome(res.data), "success");
        await this.previewMonth(period);
      } catch { note("That did not reach the server. Check your connection and try again."); button.disabled = false; }
    };
    box.querySelectorAll("[data-check-accept]").forEach((button) => button.addEventListener("click", async () => {
      const label = button.closest("tr")?.querySelector('[data-column="task"]')?.textContent.trim() || "this check";
      const values = await InvoicesView.decisionDialog(`Accept "${label}" with what is still open?`, { required: true, release: false });
      if (values) await send(button, "accept", { reason: values.text }, () => `${label} accepted`);
    }));
    box.querySelectorAll("[data-check-remind]").forEach((button) => button.addEventListener("click", () => {
      if (button.hasAttribute("data-reminded")) { UI.toast(button.title, "info"); return; }
      void send(button, "remind", {}, (data) => `${data.reminded?.name || "They"} got a task`);
    }));
  },

  /** The months of the year in one table (a tab of the month's page); a row opens that month. */
  monthsTable(periods) {
    return FinKit.table({
      label: "Close periods", worklist: true, open: true, emptyText: "No months in this year.",
      columns: [{ key: "month", label: "Month" }, { key: "note", label: "Lock reason" }, { key: "state", label: "Status", type: "status" },
        { key: "grni", label: "Goods vs invoices", type: "money", width: 160 }, UI.nextStepColumn()],
      rows: periods.map((period) => ({
        key: period.period, values: { month: period.period, grni: period.grni_total },
        cells: { month: UI.tableText(UI.month(period.period)),
          state: FinKit.status(this.PERIOD_WORDS[period.status] || FinKit.word(period.status)),
          grni: period.grni_total == null ? "—" : UI.listMoney(period.grni_total),
          note: UI.tableText(period.locked_by ? [period.locked_by_name, UI.displayText(period.reason)].filter(Boolean).join(" · ") : "—"),
          actions: UI.nextStep("View", { data: { rowOpen: "" } }) },
      })),
    });
  },

  monthChecklist(preview) {
    const blocking = preview.status === "closed" ? [] : (preview.blocking || []).map((words) => ({ words, blocked: true }));
    return UI.dataTable({
      label: "Close checklist", worklist: true, empty: preview.status === "closed" ? "This period is closed" : "No blockers or warnings reported",
      columns: [{ key: "item", label: "Check" }, { key: "state", label: "Status", type: "status", width: 100 },
        { key: "amount", label: "Amount", type: "money", width: 108 }, UI.nextStepColumn()],
      rows: [...blocking, ...(preview.warnings || [])].map((row, index) => ({
        key: index, values: { amount: row.amount },
        cells: { item: UI.tableText(UI.displayText(row.words)), amount: row.amount == null ? "—" : UI.listMoney(row.amount),
          state: FinKit.status(row.blocked ? "Blocks close" : "Warning", { act: Boolean(row.blocked), tone: "blocked" }),
          actions: this.closeWarningLink(({ bank_open: "#/reconciliation/bank", msme: "#/reconciliation/msme",
            gstr2b: "#/reconciliation/gstr2b", short_close: "#/budgets-period-close/order-closure" })[row.code] || row.link) },
      })),
    });
  },

  /** The page a close check opens, when the role may open it; empty otherwise. */
  allowedHref(href) {
    if (!href || !href.startsWith("#/")) return "";
    const route = href.split(/[/?]/)[1];
    const permissions = {
      invoices: ["invoice.view", "invoice.match", "invoice.approve"],
      reconciliation: ["payment.view", "invoice.view"],
      payments: ["payment.view", "payment.approve", "payment.propose"],
      "purchase-orders": ["po.create", "po.approve", "po.send", "grn.create", "invoice.view"],
      "goods-receipt": ["grn.create", "invoice.view", "po.create", "audit.view"],
      exceptions: ["po.create", "grn.create", "invoice.match", "invoice.approve", "payment.approve", "request.approve", "audit.view"],
    }[route];
    const needs = href.endsWith("/gstr2b") ? ["gst.reconcile"] : href.endsWith("/bank") ? ["payment.view", "payment.propose"]
      : route === "budgets-period-close" ? ["po.create", "po.approve", "payment.view"] : permissions;
    return needs && Auth.can(...needs) ? href : "";
  },

  /** The one Next step of a close check row. */
  closeWarningLink(href, verb = "Review") {
    return this.stepLink(verb, this.allowedHref(href));
  },

  monthExportActions(preview) {
    if (!Auth.can("accounts.export")) return "";
    const draft = '<button type="button" class="btn" id="monthDraftExport">Download draft export</button>';
    const final = '<button type="button" class="btn btn-primary" id="monthFinalExport">Download final export</button>';
    return preview.status === "closed" ? final + draft : draft;
  },

  /** The export buttons of the record header: final first once the month is closed. */
  monthExportButtons(preview) {
    if (!Auth.can("accounts.export")) return [];
    const draft = '<button type="button" class="btn" id="monthDraftExport">Download draft export</button>';
    const final = '<button type="button" class="btn btn-primary" id="monthFinalExport">Download final export</button>';
    return preview.status === "closed" ? [final, draft] : [draft];
  },

  monthDecisionBar(preview, { includeExports = true } = {}) {
    const mayClose = Auth.can("budget.manage") && preview.status === "open" && Boolean(preview.can_close);
    const exports = includeExports ? this.monthExportActions(preview) : "";
    if (!mayClose && !exports) return "";
    return UI.decisionBar({
      fields: mayClose ? `<label class="field">Reason for closing<input id="monthReason" autocomplete="off"></label>` : "",
      actions: `${mayClose ? '<button type="button" class="btn btn-primary" id="monthCloseGo">Close month</button>' : ""}${exports}`,
      label: `Month-end actions for ${preview.period}`,
    });
  },

  async closeMonth(period, box, given) {
    const reason = (given ?? box.querySelector("#monthReason")?.value ?? "").trim();
    if (!reason) {
      this.note("monthNote", "Say why the month is closed.");
      return;
    }
    const button = box.querySelector("#monthCloseGo") || box.querySelector("#monthCloseOpen") || { disabled: false };
    button.disabled = true;
    try {
      const result = await API.postJSON(`/api/close/periods/${encodeURIComponent(period)}/close`, { reason });
      if (!result.ok) {
        throw new Error(FinKit.errorText(result, "The month was not closed."));
      }
      UI.actionToast({ outcome: `${UI.month(period)} closed`, next: { message: "Final export saved in Period close" },
        href: `#/budgets-period-close/period-close/${encodeURIComponent(period)}` });
      if (document.getElementById("closeMonths")) {
        const panel = button.closest("dialog");
        if (panel) panel.querySelector("[data-close-panel]").click();
        await this.loadMonths();
      } else await this.previewMonth(period);
    } finally {
      button.disabled = false;
    }
  },

  async loadGrni(period) {
    const box = document.getElementById("monthGrni");
    if (!box) return;
    try {
      const payload = await API.getJSON(`/api/close/periods/${encodeURIComponent(period)}/grni`);
      box.innerHTML = `<div class="card-head"><div><h2 class="card-title">Goods vs invoices at month end (frozen)</h2><p class="card-sub">${UI.money(payload.total, true)}</p></div></div>` + UI.dataTable({
        label: "Goods vs invoices at month end", worklist: true, empty: "Nothing was received and not invoiced",
        columns: [{ key: "order", label: "Number", type: "doc" }, { key: "item", label: "Item" },
          { key: "gl", label: "Account", type: "person", width: 100 }, { key: "value", label: "Not invoiced", type: "money" }, UI.nextStepColumn()],
        rows: payload.lines.map((line, index) => ({
          key: index, values: { value: line.value },
          cells: { order: UI.documentNumber(line.po_no, { showType: false }),
            item: UI.tableText(`${line.item_name || line.description || "Item"} · line ${line.line_no}`),
            gl: UI.tableText(line.gl_code || "—"), value: UI.listMoney(line.value),
            actions: this.stepLink("View", this.orderHref(line.po_no)) },
        })),
      });
      this.bindNotes(box);
    } catch {
      box.innerHTML = UI.errorState({ title: "The received, not invoiced list could not load", text: "Reload the page to try again." });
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
      UI.actionToast({ outcome: `${UI.month(period)} ${kind} export downloaded`, next: { message: "Check your downloads" },
        href: `#/budgets-period-close/period-close/${encodeURIComponent(period)}` });
    } catch {
      this.note("monthNote", "The accounting export could not be downloaded. Reload the page to try again.");
    }
  },

  // ---------------------------------------------------------------- GST credit check

  /** A GST portal document's result in words (the codes of formulas/gstr2b.py). */
  GST_OUTCOMES: { matched: "Matched", differs: "Amounts differ", gstin_differs: "Supplier GSTIN differs",
    only_2b: "Not in our books", only_books: "Not on the portal", duplicate: "Duplicate" },
  gstWord(code) { return this.GST_OUTCOMES[code] || FinKit.word(code); },

  async gst(body, id) {
    // The tab and its two cards stay for every role; reading the comparisons needs invoice.view.
    const mayRead = Auth.can("invoice.view");
    if (mayRead && id) {
      body.innerHTML = UI.backLink(ReconciliationView.href("gst"), "GST credit check") + '<div id="gstResult" data-full-gst></div>';
      await this.openGst(id);
      return;
    }
    const upload = !mayRead
      ? this.withheld("The GST credit check is not shown to your role: AP and finance roles can compare the portal file with the books.")
      : Auth.can("gst.reconcile")
        ? UI.decisionBar({

          fields: `<label class="field" title="GSTR-2B: the statement of purchase invoices on the GST portal">GST portal file<input id="gstFile" type="file" accept=".json,.csv"></label>`,
          actions: UI.formActions({ primary: '<button type="button" class="btn btn-primary" id="gstGo">Upload and compare</button>',
            secondary: '<button type="button" class="btn" id="gstTemplate">CSV template</button>' }),
          label: "GST portal file upload",
        })
        : `<p class="cell-muted">Read only.</p>`;
    const actions = document.querySelector("[data-close-actions]");
    if (actions && mayRead && Auth.can("gst.reconcile")) actions.innerHTML = '<button type="button" class="btn btn-primary" id="gstOpen">Import portal file</button>';
    body.innerHTML = `<details class="card" data-gst-import><summary>Import the GST portal file</summary>
      <div class="card-body">${upload}</div><div id="gstNote" class="card-body field-error" role="alert"></div></details>
      <div id="gstImportResult" role="status"></div><div id="gstList"></div><div id="gstResult"></div>`;
    if (!mayRead) {
      document.getElementById("gstList").innerHTML = `<section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Comparisons kept</h2></div></div><div class="card-body">${this.withheld("Only AP and finance roles read the comparisons kept.")}</div></section>`;
      return;
    }
    document.getElementById("gstOpen")?.addEventListener("click", () => {
      body.querySelector("[data-gst-import]").open = true;
      body.querySelector("#gstFile")?.focus();
    });
    document.getElementById("gstTemplate")?.addEventListener("click", () => this.downloadGstTemplate());
    document.getElementById("gstGo")?.addEventListener("click", () => this.uploadGst());
    await this.loadGst();
  },

  async downloadGstTemplate() {
    try {
      const response = await Auth.fetch(`${API.base}/api/gst/gstr2b/template`);
      if (!response.ok) {
        this.note("gstNote", "The GST file template could not be downloaded.");
        return;
      }
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = "gst-portal-file-template.csv";
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      UI.actionToast({ outcome: "GST file template downloaded", next: { message: "Fill it in and import it here" }, href: ReconciliationView.href("gst") });
    } catch {
      this.note("gstNote", "The GST file template could not be downloaded. Reload the page to try again.");
    }
  },

  async uploadGst() {
    const input = document.getElementById("gstFile");
    const file = input.files[0];
    if (!file) {
      this.note("gstNote", "Choose the GST portal file (JSON or CSV) first.");
      return;
    }
    const button = document.getElementById("gstGo");
    const form = new FormData();
    form.append("file", file, file.name);
    const { ok, data } = await API.upload("/api/gst/gstr2b", form, {
      inputs: [input], buttons: [button], success: false,
    });
    if (!button.isConnected) return;
    if (!ok) {
      this.note("gstNote", FinKit.errorText({ data }, "The file was not read."));
      return;
    }
    input.value = "";
    const href = ReconciliationView.href("gst", data.id == null ? {} : { gst: data.id });
    const message = data.already_imported ? "Stored comparison opened" : `${plural(data.results?.length || 0, "document")} compared`;
    document.getElementById("gstImportResult").innerHTML = UI.callout("success", "GST credit check ready",
      `<p>${this.esc(message)}</p><a href="${href}">Open comparison</a>`);
    UI.actionToast({ outcome: "GST credit check ready", next: { message }, href });
    this.showGst(data, button);
    this.loadGst();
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
        { label: "Needs review", value: review, filter: "differences", tone: review ? "warning" : "" },
        { label: "Matched", value: rows.length - review, filter: "matched" },
      ], "Filter GST credit comparisons");
      const kind = (row) => matchedCount(row) < Number(row.documents) ? "differences" : "matched";
      if (!box.isConnected) return;
      const mayReconcile = Auth.can("gst.reconcile");
      box.innerHTML = tiles + '<div data-gst-table></div>';
      const host = box.querySelector("[data-gst-table]");
      const draw = (filter) => {
        const shown = rows.filter((row) => filter === "all" || kind(row) === filter);
        host.innerHTML = UI.dataTable({
          label: "GST credit comparisons", worklist: true, open: true, empty: "No GST credit comparisons",
          columns: [{ key: "period", label: "Period", width: 120 }, { key: "outcomes", label: "Outcomes" },
            { key: "documents", label: "Documents", type: "qty" }, { key: "gstin", label: "GSTIN", type: "person", width: 160 },
            { key: "status", label: "Status", type: "status" }, UI.nextStepColumn()],
          rows: shown.map((row) => ({
            key: row.id, values: { period: row.period, documents: row.documents },
            cells: { period: UI.tableText(UI.month(row.period)), gstin: UI.tableText(row.gstin, "doc-no"),
              documents: this.esc(row.documents),
              status: kind(row) === "matched" ? FinKit.status("Matched")
                : FinKit.status("Needs review", { act: mayReconcile, reason: "Some purchase invoices differ from the GST portal" }),
              outcomes: UI.tableText(Object.entries(row.outcomes || {}).filter(([, count]) => Number(count)).map(([key, count]) =>
                `${this.gstWord(key)} ${count}`).join(" · ") || "—"),
              actions: UI.nextStep(kind(row) === "differences" && mayReconcile ? "Review" : "View", { data: { rowOpen: "" } }) },
          })),
        });
        UI.bindTable(host, { onOpen: (id) => { location.hash = ReconciliationView.href("gst", { gst: id }); } });
      };
      draw("all");
      UI.bindFilterChips(box, draw);
    } catch {
      box.innerHTML = UI.errorState({ title: "GST credit comparisons could not load", text: "Reload the page to try again." });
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
        ? UI.noAccess({ what: "GST credit check" }) : UI.errorState({ title: "Comparison could not load" });
    }
  },

  showGst(data, opener) {
    const host = document.getElementById("gstResult");
    if (!host || !data.results) return;
    const complete = data.results.every((row) => row.outcome === "matched");
    const mayReconcile = Auth.can("gst.reconcile");
    const status = UI.statusChip(complete ? "Matched" : "Needs review", complete ? "approved" : "waiting", { act: true, reason: complete ? "" : "Some purchase invoices differ from the GST portal" });
    const activity = data.imported_at ? [{ title: "Comparison imported", date: data.imported_at }] : [];
    const options = {
      id: "gstr-preview", title: "GST credit check", number: data.gstin,
      href: data.id == null ? "" : ReconciliationView.href("gst", { gst: data.id }),
      status, nextStep: complete ? "" : "Review differences",
      facets: [["Period", UI.month(data.period)]], items: '<div data-gst-detail></div>', activity,
    };
    if (host.hasAttribute("data-full-gst")) {
      // a record: header, then Comparison and History
      host.innerHTML = UI.recordHeader({ number: UI.month(data.period), title: "GST credit check", status,
        facts: [["GSTIN", this.esc(data.gstin)], ["Documents", this.esc(data.results.length)],
          ["To review", this.esc(data.results.filter((row) => row.outcome !== "matched").length)],
          ["Imported", data.imported_at ? UI.date(data.imported_at) : ""]] })
        + `<section class="card rec-doc-tabs">${UI.tabs("gstTabs", [
          { key: "comparison", label: "Comparison", html: options.items },
          { key: "history", label: "History", html: DocTimeline.table(activity.map((entry) => ({ at: entry.date, who: "—", what: entry.title })), "Nothing has happened yet.") },
        ])}</section>`;
    } else UI.openPreview(host, options, { opener });
    const box = host.querySelector("[data-gst-detail]");
    const rows = data.results;
    const matched = rows.filter((row) => row.outcome === "matched").length;
    const differences = rows.length - matched;
    const tiles = this.tiles([
      { label: "All documents", value: rows.length, filter: "all", active: true },
      { label: "Matched", value: matched, filter: "matched" },
      { label: "Needs review", value: differences, filter: "differences" },
    ], "Filter GST documents");
    // one row per portal document; its one button opens our invoice, or shows what differs
    const table = (filter) => UI.dataTable({
      label: "GST credit check documents", worklist: true, empty: "No documents in this view",
      columns: [{ key: "doc", label: "Document" }, { key: "outcome", label: "Status", type: "status", width: 120 },
        { key: "taxable", label: "Taxable", type: "money", width: 108 }, UI.nextStepColumn()],
      rows: rows.filter((row) => filter === "all" || (filter === "matched") === (row.outcome === "matched")).map((row, index) => {
        const why = [...(row.differences || []), row.reason].filter(Boolean).join("; ");
        const invoice = row.our_invoice_no && InvoicesView.canView();
        return { key: index, values: { taxable: row.taxable },
          cells: { doc: UI.tableText(`${row.doc_no} · ${Terms.plain(row.doc_type || "invoice")} · ${UI.listDate(row.doc_date)}`, "",
            `${row.doc_no} · ${row.supplier_gstin}${why ? ` · ${why}` : ""}`) + FinKit.note(why),
            outcome: row.outcome === "matched" ? FinKit.status("Matched") : FinKit.status(this.gstWord(row.outcome), { act: mayReconcile, reason: why }),
            taxable: UI.listMoney(row.taxable),
            actions: invoice ? UI.nextStep("View", { href: `#/invoices/${encodeURIComponent(row.our_invoice_no)}` })
              : UI.nextStep("View", { data: { lineNote: why || `${row.supplier_gstin}: nothing more to add.` }, title: "Show what differs" }) } };
      }),
    });
    box.innerHTML = `<section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">${UI.month(data.period)} · ${this.esc(data.gstin)}</h2></div></div>
      ${rows.length ? `${tiles}<div data-gst-documents>${table("all")}</div>` : UI.emptyState({ title: "This comparison has no documents", icon: "ti-file-off" })}</section>`;
    if (!rows.length) return;
    const lines = box.querySelector("[data-gst-documents]");
    const bind = () => { UI.bindTable(lines); this.bindNotes(lines); };
    bind();
    UI.bindFilterChips(box, (key) => { lines.innerHTML = table(key); bind(); });
  },

  // ---------------------------------------------------------------- price measures

  async prices(body) {
    // The tab and its two cards stay for every role; the measures need price.view.
    if (!Auth.can("price.view")) {
      body.innerHTML = UI.emptyState({ title: "Price reporting access required", compact: true });
      return;
    }
    await this.loadVendors();
    if (!document.body.contains(body)) return;
    const today = businessToday();
    body.innerHTML = `<form id="measureFilters" class="form-grid">
      ${FinanceDisplay.dateField({ label: "From", id: "measureFrom", name: "from", value: today.slice(0, 7) + "-01", optional: true })}
      ${FinanceDisplay.dateField({ label: "To", id: "measureTo", name: "to", value: today, optional: true })}
      <label class="field">Item<input id="measureItem" name="item" type="search" autocomplete="off"></label>
      ${UI.filterSelect({ label: "Supplier", name: "supplier", options: [["", "All suppliers"], ...(this.vendors || []).map((row) => [row.code || row.id, row.name || row.legal_name || row.code])], value: "" })}
      </form>
      <div id="measureSummary"></div><div id="measureBody"></div>
      <details class="card"><summary class="btn">Standard prices</summary><div class="card-body">
        ${Auth.can("price.standard") ? UI.decisionBar({
          fields: `<label class="field">Item code<input id="stdItem" autocomplete="off"></label><label class="field">Price<input id="stdPrice" inputmode="decimal"></label>${FinanceDisplay.dateField({ label: "Effective from", id: "stdFrom" })}<label class="field">Reason<input id="stdReason" autocomplete="off"></label>`,
          actions: `<button type="button" class="btn" id="stdGo">Propose a new price</button>`,
          label: "Propose a standard price",
        }) : `<p class="cell-muted">Read only.</p>`}
        <div id="stdNote" class="field-error" role="alert"></div><div id="stdVersions"></div></div></details>`;
    const form = body.querySelector("#measureFilters");
    UI.bindFilters(form, {
      panel: body.querySelector("#measureBody"),
      read: () => {
        const from = FinanceDisplay.readDate(form.elements.from);
        const to = FinanceDisplay.readDate(form.elements.to);
        if (from === null || to === null) return null;
        if (from && to && from > to) {
          UI.fieldError(form.elements.to, "Choose a date on or after the start date.");
          return null;
        }
        return form.checkValidity() ? { ...Object.fromEntries(new FormData(form)), from, to } : null;
      },
      onChange: (_, { isCurrent }) => this.loadMeasures(isCurrent),
    });
    document.getElementById("stdGo")?.addEventListener("click", () => this.proposeStandard());
    const item = body.querySelector("#stdItem");
    if (item) {
      void FinanceDisplay.itemPicker(item);
      item.addEventListener("change", () => this.loadVersions(item.dataset.itemCode || item.value.trim()));
    }
    await this.loadMeasures();
  },

  async loadMeasures(isCurrent = () => true) {
    const summary = document.getElementById("measureSummary");
    const body = document.getElementById("measureBody");
    if (!summary || !body) return;
    if (!summary.firstElementChild) summary.innerHTML = UI.loadingState(3, "Loading price measures");
    const query = new URLSearchParams();
    const from = UI.filterDate(document.getElementById("measureFrom").value);
    const to = UI.filterDate(document.getElementById("measureTo").value);
    const item = document.getElementById("measureItem").value.trim();
    const supplier = document.getElementById("measureFilters").elements.supplier.value.trim();
    if (from) query.set("from", from);
    if (to) query.set("to", to);
    if (item) query.set("item", item);
    if (supplier) query.set("supplier", supplier);
    try {
      const payload = await API.getJSON(`/api/prices/measures${query.toString() ? `?${query}` : ""}`);
      if (!body.isConnected || !isCurrent()) return;
      const itemNames = await this.measureItemNames(payload);
      if (!body.isConnected || !isCurrent()) return;
      this.measures = payload;
      this.measureNames = itemNames;
      const entries = Object.entries(payload);
      const choose = (key) => {
        this.measureKey = key;
        summary.querySelectorAll("[data-filter-key]").forEach((button) => {
          button.setAttribute("aria-pressed", String(button.dataset.filterKey === key));
        });
        this.showMeasure(key);
      };
      summary.innerHTML = entries.length ? this.tiles(entries.map(([key, value], index) => ({
        label: value.label,
        value: value.rows.length,
        sub: UI.money(value.total, true),
        filter: key,
        active: index === 0,
      })), "Choose a price measure") : UI.emptyState({ title: "No price measures match these filters", icon: "ti-coin" });
      UI.bindFilterChips(summary, choose);
      const active = entries.find(([key]) => key === this.measureKey)?.[0] || entries[0]?.[0];
      if (active) choose(active);
      else body.replaceChildren();
    } catch {
      if (body.isConnected && isCurrent()) summary.innerHTML = UI.errorState({ title: "Price measures could not load", text: "Reload the page to try again." });
    }
  },

  async measureItemNames(measures) {
    const names = new Map();
    const codes = [...new Set(Object.values(measures).flatMap((measure) =>
      measure.rows.filter((row) => row.item_code && !row.item_name && !row.description).map((row) => row.item_code)))];
    const needed = new Set(codes);
    for (let page = 1; needed.size && Auth.can("master.view"); page += 1) {
      const result = await API.getJSON(`/api/masters/items?size=200&page=${page}`).catch(() => null);
      if (!result?.items?.length) break;
      for (const item of result.items) {
        if (needed.delete(item.code)) names.set(item.code, item.name);
      }
      if (page * result.size >= result.total || result.items.length < 200) break;
    }
    const missing = [...needed];
    for (let index = 0; index < missing.length; index += 8) {
      await Promise.all(missing.slice(index, index + 8).map(async (code) => {
        const result = await API.getJSON(`/api/items/${encodeURIComponent(code)}/prices`).catch(() => null);
        if (result?.item?.name) names.set(code, result.item.name);
      }));
    }
    return names;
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
      ? UI.documentNumber(no, { href: TrailPageView.recordLink(no) })
      : "";
    const label = typeof row.reference === "string" ? this.esc(row.reference) : "";
    return doc && label ? `${doc}<div class="cell-muted">${label}</div>` : doc || label || "—";
  },

  showMeasure(key) {
    const box = document.getElementById("measureBody");
    const measure = this.measures && this.measures[key];
    if (!box || !measure) return;
    const names = new Map((this.vendors || []).map((row) => [row.code || row.id, row.name || row.legal_name]));
    const groups = (label, entries, nameFor) => entries?.length ? UI.dataTable({
      label: `Price change by ${label.toLowerCase()}`, open: true,
      columns: [{ key: "name", label, sort: false }, { key: "total", label: "Total vs usual price", numeric: true, sort: false }],
      rows: entries.map(({ code, total }) => ({ key: code || label, cells: {
        name: UI.tableText(nameFor(code) || code || `${label} unavailable`),
        total: PriceVariance.figure({ amount: total }),
      } })),
    }) : "";
    const breakdown = key === "ppv" ? `<div class="u-stack">
      ${groups("Item", measure.by_item, (code) => this.measureNames?.get(code))}
      ${groups("Supplier", measure.by_supplier, (code) => names.get(code))}</div>` : "";
    const amount = [{ key: "qty", label: "Quantity", numeric: true }, { key: "unit_price", label: "Unit price", numeric: true },
      { key: "reference_price", label: "Compared with", numeric: true }, { key: "amount", label: "Amount", numeric: true }];
    box.innerHTML = UI.card({
      title: this.esc(measure.label),
      actions: key === "ppv" ? PriceVariance.figure({ amount: measure.total }) : UI.money(measure.total, true),
      body: `<p class="cell-muted">${this.esc(measure.meaning || "")}</p>${breakdown}<div data-price-measure-lines>` + UI.dataTable({
        label: measure.label, minWidth: 965, open: true, empty: "No lines match these filters",
        columns: [{ key: "date", label: "Date" }, { key: "item", label: "Item" }, { key: "supplier", label: "Supplier" },
          { key: "order", label: "Order" }, ...amount, { key: "reference", label: "Reference" }],
        rows: measure.rows.map((row, index) => {
          const supplier = row.supplier_name || names.get(row.supplier_code);
          const item = row.item_name || row.description || this.measureNames?.get(row.item_code);
          return {
            key: index, values: { ...row, date: row.on_date },
            cells: { date: UI.date(row.on_date),
              item: UI.recordButton(item || "Item"),
              supplier: UI.tableText(supplier || (row.supplier_code ? "Supplier" : "—")),
              order: row.po_no ? InvoicesView.orderLink(row.po_no) : "—",
              qty: this.esc(formatQty(row.qty)), unit_price: UI.listMoney(row.unit_price),
              reference_price: UI.listMoney(row.reference_price), reference: this.measureReference(row),
              amount: key === "ppv" ? PriceVariance.figure({ amount: row.amount }) : UI.listMoney(row.amount) },
          };
        }),
      }) + "</div>",
    });
    UI.bindTable(box.querySelector("[data-price-measure-lines] .suite-table-scroll"), { onOpen: (index, opener) => {
      const row = measure.rows[Number(index)];
      const name = row.item_name || row.description || this.measureNames?.get(row.item_code) || "Item";
      UI.openPreview(box, {
        id: "price-change-preview", title: name, number: row.po_no || "", amount: UI.money(row.amount, true),
        href: row.po_no && Auth.can("track.view") ? TrackView.href(row.po_no, true) : "",
        facets: [["Date", UI.date(row.on_date)], ["Supplier", this.esc(row.supplier_name || names.get(row.supplier_code) || "")]],
        items: UI.facts([["Quantity", formatQty(row.qty)], ["Unit price", UI.money(row.unit_price, true)],
          ["Compared with", UI.money(row.reference_price, true)], ["Price basis", this.measureReference(row)]]),
        activity: row.on_date ? [{ title: measure.label, date: row.on_date }] : [],
        insight: UI.insight({ summary: measure.label, details: this.measureReference(row) }),
      }, { opener });
    } });
  },

  async proposeStandard() {
    const itemField = document.getElementById("stdItem");
    const item = itemField.dataset.itemCode || itemField.value.trim();
    const button = document.getElementById("stdGo");
    const field = document.getElementById("stdFrom");
    const date = FinanceDisplay.readDate(field);
    if (!date) { field.reportValidity(); return; }
    button.disabled = true;
    try {
      const result = await API.postJSON("/api/prices/standard", {
        item,
        price: document.getElementById("stdPrice").value.trim(),
        effective_from: date,
        reason: document.getElementById("stdReason").value.trim(),
      });
      if (!result.ok) {
        this.note("stdNote", FinKit.errorText(result, "The standard price was not proposed."));
        return;
      }
      this.note("stdNote", "Waiting for approval.");
      UI.actionToast({ outcome: "Standard price proposed", next: { message: "Waiting for a second approver" },
        href: "#/budgets-period-close/prices" });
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
      const table = (filter) => UI.dataTable({
        label: "Standard price versions", empty: "No versions in this view",
        columns: [{ key: "version", label: "Version", numeric: true }, { key: "price", label: "Price", numeric: true },
          { key: "from", label: "From", type: "date" }, { key: "to", label: "To", type: "date" }, { key: "status", label: "Status" }],
        rows: rows.filter((row) => filter === "all" || row.status === filter).map((row) => ({
          key: row.version, values: { version: row.version, price: row.price },
          cells: { version: this.esc(row.version), price: UI.listMoney(row.price), from: row.effective_from || "—", to: row.effective_to || "—",
            status: FinKit.status(Terms.plain(row.status), { act: row.status === "proposed", reason: "Waiting for a second approver" }) },
        })),
      });
      box.innerHTML = rows.length ? `${tiles}<div data-version-table>${table("all")}</div>`
        : UI.emptyState({ title: "No standard price versions for this item", text: "A proposed version appears here after it is sent for approval.", icon: "ti-coin", compact: true });
      if (!rows.length) return;
      const bind = () => UI.bindTable(box.querySelector("[data-version-table]"));
      bind();
      UI.bindFilterChips(box, (key) => { box.querySelector("[data-version-table]").innerHTML = table(key); bind(); });
    } catch {
      box.innerHTML = UI.errorState({ title: "Standard price versions could not load", text: "Check the item code and try again." });
    }
  },
};
