/**
 * Reconciliation: order trace, received-not-invoiced, MSME deadlines, supplier statements and open bank lines.
 *
 * A13a kit: tabs, cards, pills, tables, KPIs and one decision bar for the active workflow. Every amount, quantity,
 * deadline, outcome and suggestion comes from the API.
 */
const TracePanel = {
  STAGE_ROUTE: {
    request: "requisitions",
    rfq: "rfqs",
    po: "purchase-orders",
    invoice: "invoices",
    material_request: "material-requests",
    receipt: "receiving",
    goods_receipt: "receiving",
    service_entry: "services",
    payment: "payments",
  },

  /** Draws the trace and hands it back, so a page can read the same rows (an order shows its invoices from here). */
  async mount(element, no, { filters = false } = {}) {
    if (!element) return null;
    element.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Order trace</h2><p class="card-sub">Loading ${escapeHtml(no)}…</p></div></div></section>`;
    let trace;
    try {
      trace = await API.getJSON(`/api/trace/${encodeURIComponent(no)}`);
    } catch {
      element.innerHTML = `<section class="card"><div class="card-body">${UI.errorState({ title: "The trace could not load", text: `No accessible document has the number ${no}.` })}</div></section>`;
      return null;
    }
    const link = (stage, value) => this.STAGE_ROUTE[stage]
      ? `<a class="doc-no" href="#/${this.STAGE_ROUTE[stage]}/${encodeURIComponent(value)}">${escapeHtml(value)}</a>`
      : escapeHtml(value);
    const groupOf = (stage) => ["invoice", "payment"].includes(stage) ? "money" : "supply";
    const rows = trace.stages.flatMap((stage) => (stage.items || []).map((item, index) => `<tr data-filter-row data-filter-value="${groupOf(stage.stage)}"><td class="cell-muted nowrap">${index === 0 ? escapeHtml(stage.title) : ""}</td><td>${link(stage.stage, item.no)}</td><td class="nowrap">${item.date ? formatDate(item.date) : "—"}</td><td>${statusBadge(item.status)}</td><td>${escapeHtml(item.qty ?? "—")}</td><td>${item.amount == null ? "—" : formatCurrency(item.amount)}</td><td class="nowrap">${escapeHtml(item.who || "—")}</td><td class="cell-muted">${escapeHtml(item.detail || "")}${item.closure ? `<div>${escapeHtml(item.closure.settled ? "Supply complete; money settled" : "Order still open")}</div>` : ""}</td></tr>`)).join("");
    const total = trace.stages.reduce((count, stage) => count + (stage.items || []).length, 0);
    const supply = trace.stages.filter((stage) => groupOf(stage.stage) === "supply").reduce((count, stage) => count + (stage.items || []).length, 0);
    const filterBar = filters ? `${ReconciliationView.tiles([
      { label: "All stages", value: total, sub: "linked documents", filter: "all", active: true },
      { label: "Supply", value: supply, sub: "request to receipt or service", filter: "supply" },
      { label: "Money", value: total - supply, sub: "invoice and payment", filter: "money" },
    ], "Filter the trace")}${ReconciliationView.filterStatus(total, total)}` : "";
    element.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Order trace · ${escapeHtml(trace.document)}</h2><p class="card-sub">From the source requirement to the payment</p></div></div>
      ${filterBar ? `<div class="card-body">${filterBar}</div>` : ""}
      ${total ? `<div class="table-wrap" data-filter-table><table class="data-table"><thead><tr><th>Step</th><th>Document</th><th>Date</th><th>Status</th><th>Quantity</th><th>Amount</th><th>Who</th><th>Detail</th></tr></thead>
      <tbody>${rows}</tbody></table></div>` : `<div class="card-body">${UI.emptyState({ title: "No linked documents were found", text: "No accessible order, receipt, service, invoice or payment is linked to this number.", icon: "ti-file-off" })}</div>`}
      ${filters && total ? `<div class="card-body" data-filter-empty hidden>${UI.emptyState({ title: "No stages in this view", text: "Choose All stages to see the whole trace.", compact: true })}</div>` : ""}</section>`;
    if (filters && total) ReconciliationView.wireFilters(element);
    return trace;
  },
};

const ReconciliationView = {
  esc(value) {
    return escapeHtml(value);
  },

  note(id, text) {
    const el = document.getElementById(id);
    if (el) el.textContent = text;
  },

  TABS: [
    ["trace", "Order trace"],
    ["grni", "Received not invoiced"],
    ["msme", "Small suppliers"],
    ["statements", "Supplier statements"],
    ["bank", "Bank lines"],
  ],

  /** One line says what this job is for; the list beneath it does the work. */
  purpose(text) {
    return `<p class="cx-step-sub">${this.esc(text)}</p>`;
  },

  /** A KPI that is also a filter. Figures still come from the API; only the row counts are counted here. */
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
    const text = shown === total ? plural(total, "row") : `Showing ${plural(shown, "row")} of ${plural(total, "row")}`;
    return `<p class="cell-muted" data-filter-status style="margin:var(--space-2) 0 0;">${this.esc(text)}.</p>`;
  },

  /** Rows opt in with data-filter-row and one or more pipe-separated data-filter-value groups. */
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
    let countedShown = 0;
    rows.forEach((row) => {
      const groups = String(row.dataset.filterValue || "").split("|");
      const hit = filter === "all" || groups.includes(filter);
      row.hidden = !hit;
      if (hit) shown += 1;
    });
    countedShown = counted.filter((row) => !row.hidden).length;
    root.querySelectorAll("[data-filter-tile]").forEach((button) => {
      this.tileState(button, button.dataset.filterTile === filter);
    });
    root.querySelectorAll("[data-filter-table]").forEach((table) => { table.hidden = shown === 0; });
    root.querySelectorAll("[data-filter-empty]").forEach((empty) => { empty.hidden = shown > 0; });
    const status = root.querySelector("[data-filter-status]");
    if (status) status.textContent = counted.length ? `${countedShown === counted.length ? plural(counted.length, "row") : `Showing ${plural(countedShown, "row")} of ${plural(counted.length, "row")}`}.` : "";
  },

  supplierOptions(selected = "", all = "All suppliers") {
    const rows = this.vendors || [];
    const options = rows.map((row) => {
      const code = row.code || row.id;
      return `<option value="${this.esc(code)}"${String(code) === String(selected) ? " selected" : ""}>${this.esc(row.name || row.legal_name || code)} · ${this.esc(code)}</option>`;
    }).join("");
    return `<option value=""${selected ? "" : " selected"}>${this.esc(all)}</option>${options}`;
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

  async render(container, { workSection } = {}) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div><h1>Reconciliation</h1><p>Trace an order, compare receipts with invoices, review supplier statements and clear bank lines</p></div>
      </div>
      ${workSection ? "" : `<div class="tabs" id="recTabs" role="tablist" aria-label="Reconciliation jobs">${this.TABS.map(([key, label], index) => `<button type="button" class="tab${index === 1 ? " active" : ""}" id="recTab-${key}" data-tab="${key}" role="tab" aria-selected="${index === 1 ? "true" : "false"}" aria-controls="recBody">${label}</button>`).join("")}</div>`}
      <div id="recBody"${workSection ? "" : ' role="tabpanel" aria-labelledby="recTab-grni"'}>${UI.loadingState(4, "Loading reconciliation…")}</div>`;
    const tabs = [...document.querySelectorAll("#recTabs .tab")];
    const open = (button) => {
      tabs.forEach((tab) => {
        const active = tab === button;
        tab.classList.toggle("active", active);
        tab.setAttribute("aria-selected", String(active));
      });
      document.getElementById("recBody").setAttribute("aria-labelledby", button.id);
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
    this.show(workSection || "grni");
  },

  show(tab) {
    const body = document.getElementById("recBody");
    if (!body) return;
    ({ trace: () => this.trace(body), grni: () => this.grni(body), msme: () => this.msme(body), statements: () => this.statements(body), bank: () => this.bank(body) }[tab])();
  },

  /** The line in place of a list the role may not read; the tab and its cards stay. */
  withheld(headline) {
    return `<p class="cell-muted">${this.esc(headline)} AP, finance and buying roles see only the reconciliation their permissions allow.</p>`;
  },

  error(title, error = null, what = "this") {
    if (error && error.status === 403) return UI.noAccess({ what, error });
    return UI.errorState({ title, text: error && error.slow ? "The server did not answer in time. Press the button above to try again." : (error && error.detail) || "Reload the page to try again." });
  },
  /** A read that gives up after 20 seconds, so a page never waits for ever. */
  patient(request) {
    return Promise.race([request, new Promise((_, reject) => setTimeout(() => reject(Object.assign(new Error("slow"), { slow: true })), 20000))]);
  },

  trace(body) {
    body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Trace one document</h2><p class="card-sub">A production order, material request, purchase request, quotation request, order, receipt, service entry, invoice or payment</p></div></div>
      <div class="card-body">${this.purpose("Follow one number from the requirement through supply, invoice and payment.")}${UI.decisionBar({
        fields: `<label class="field">Document number<input id="traceNo" class="doc-no" autocomplete="off"></label>`,
        actions: `<button type="button" class="btn btn-primary" id="traceGo">Trace document</button>`,
        label: "Trace a document",
      })}<p class="help u-mt-2">The trace lists every document linked to the number you give, in the order the work went: requirement, request, quotation, order, receipt, invoice, payment. Type a number, or pick a recent order.</p>
      <div id="traceRecent" class="u-mt-2" aria-label="Recent orders"></div></div></section><div id="traceBox"></div>`;
    const go = () => {
      const no = document.getElementById("traceNo").value.trim();
      if (no) TracePanel.mount(document.getElementById("traceBox"), no, { filters: true });
    };
    document.getElementById("traceGo").addEventListener("click", go);
    document.getElementById("traceNo").addEventListener("keydown", (event) => { if (event.key === "Enter") go(); });
    this.recentOrders(go);
  },

  /** The latest orders as buttons, from the register itself; a role that may not read orders sees no buttons. */
  async recentOrders(go) {
    let orders;
    try { orders = await API.getJSON("/api/purchase-orders"); } catch { return; }
    const box = document.getElementById("traceRecent");
    if (!box || !Array.isArray(orders) || !orders.length) return;
    box.innerHTML = `<span class="cell-muted u-text-sm">Recent orders</span> ${orders.slice(0, 5).map((order) => `<button type="button" class="chip" data-no="${this.esc(order.id)}">${this.esc(order.id)} · ${this.esc(order.supplier || "")}</button>`).join(" ")}`;
    box.querySelectorAll("[data-no]").forEach((chip) => chip.addEventListener("click", () => {
      document.getElementById("traceNo").value = chip.dataset.no;
      go();
    }));
  },

  async grni(body) {
    // The card stays for every role; the position needs invoice.view or payment.view.
    if (!Auth.can("invoice.view", "payment.view")) {
      body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Received not invoiced</h2><p class="card-sub">Accepted goods and confirmed services against invoices received by the date, before tax</p></div></div>
        <div class="card-body">${this.purpose("See what arrived without an invoice, and what was invoiced beyond what arrived.")}${this.withheld("Received not invoiced is not shown to your role.")}</div></section>`;
      return;
    }
    body.innerHTML = `<section class="card" style="margin-bottom:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Received not invoiced</h2><p class="card-sub">Accepted goods and confirmed services against invoices received by the date, before tax</p></div></div>
      <div class="card-body">${this.purpose("See what arrived without an invoice, and what was invoiced beyond what arrived.")}${UI.decisionBar({
        fields: `<label class="field">As of<input id="grniDate" type="date" value="${businessToday()}"></label><label class="field">Supplier<select id="grniSupplier">${this.supplierOptions()}</select></label>`,
        actions: `<button type="button" class="btn btn-primary" id="grniGo">Show the position</button>`,
        label: "Load received not invoiced",
      })}</div></section><div id="grniBox">${UI.loadingState(4, "Loading the receipt and invoice position…")}</div>`;
    document.getElementById("grniGo").addEventListener("click", () => this.loadGrni());
    // the supplier list fills in when it arrives; the position does not wait for it
    this.loadVendors().then(() => {
      const select = document.getElementById("grniSupplier");
      if (select && select.options.length <= 1) select.innerHTML = this.supplierOptions();
    });
    await this.loadGrni();
  },

  grniKinds(line) {
    const kinds = [];
    if (Number(line.not_invoiced)) kinds.push("not_invoiced");
    if (Number(line.not_received)) kinds.push("not_received");
    return kinds;
  },

  async loadGrni() {
    const box = document.getElementById("grniBox");
    if (!box) return;
    box.innerHTML = UI.loadingState(4, "Loading the receipt and invoice position…");
    const query = new URLSearchParams({ as_of: document.getElementById("grniDate").value });
    const supplier = document.getElementById("grniSupplier").value.trim();
    if (supplier) query.set("supplier", supplier);
    try {
      const data = await this.patient(API.getJSON(`/api/reconciliation/received-not-invoiced?${query}`));
      this.grniData = data;  // not `this.grni`: that name is the tab's draw method
      const lines = data.lines || [];
      const notInvoiced = lines.filter((line) => this.grniKinds(line).includes("not_invoiced")).length;
      const notReceived = lines.filter((line) => this.grniKinds(line).includes("not_received")).length;
      const supplierRow = (row) => {
        const kinds = [...new Set(lines.filter((line) => line.supplier_code === row.supplier_code).flatMap((line) => this.grniKinds(line)))];
        return `<tr data-filter-row data-filter-value="${kinds.join("|")}"><td>${this.esc(row.supplier)}<div class="cell-muted doc-no">${this.esc(row.supplier_code)}</div></td><td>${this.esc(row.lines)}</td><td>${formatCurrency(row.not_invoiced)}</td><td>${formatCurrency(row.not_received)}</td></tr>`;
      };
      const lineRow = (line) => `<tr data-filter-row data-filter-primary data-po="${this.esc(line.po_no)}" data-filter-value="${this.grniKinds(line).join("|")}"><td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(line.po_no)}">${this.esc(line.po_no)}</a> / ${this.esc(line.line_no)}</td><td>${this.esc(line.supplier)}</td><td>${this.esc(line.description || line.item_code)}<div class="cell-muted doc-no">${this.esc(line.item_code || "")}</div></td><td>${this.esc(formatQty(line.received_qty))}<div class="cell-muted">${formatCurrency(line.received_value)}</div></td><td>${this.esc(formatQty(line.invoiced_qty))}<div class="cell-muted">${formatCurrency(line.invoiced_value)}</div></td><td>${Number(line.not_invoiced) ? formatCurrency(line.not_invoiced) : "—"}</td><td>${Number(line.not_received) ? formatCurrency(line.not_received) : "—"}</td><td class="nowrap">${formatDate(line.since)}</td><td>${this.esc(plural(line.age_days, "day"))}</td></tr>`;
      const tiles = this.tiles([
        { label: "All order lines", value: lines.length, sub: formatDate(data.as_of), filter: "all", active: true },
        { label: "Received, not invoiced", value: formatCurrency(data.not_invoiced), sub: plural(notInvoiced, "line"), filter: "not_invoiced", tone: "warning" },
        { label: "Invoiced, not received", value: formatCurrency(data.not_received), sub: plural(notReceived, "line"), filter: "not_received", tone: "warning" },
      ], "Filter the receipt and invoice position");
      const empty = UI.emptyState({ title: "Everything received by this date is invoiced", text: "Nothing is invoiced beyond what was received on this date.", icon: "ti-checks" });
      box.innerHTML = `${tiles}${this.filterStatus(lines.length, lines.length)}
        ${lines.length ? `<section class="card" style="margin-top:var(--space-3);" data-filter-table><div class="card-head"><div><h2 class="card-title">By supplier</h2></div></div><div class="table-wrap"><table class="data-table"><thead><tr><th>Supplier</th><th>Lines</th><th>Received, not invoiced</th><th>Invoiced, not received</th></tr></thead><tbody>${data.suppliers.map(supplierRow).join("")}</tbody></table></div></section>
        <section class="card" data-filter-table><div class="card-head"><div><h2 class="card-title">Order lines</h2></div></div><div class="table-wrap"><table class="data-table"><thead><tr><th>Order line</th><th>Supplier</th><th>Item</th><th>Received</th><th>Invoiced</th><th>Not invoiced</th><th>Not received</th><th>Since</th><th>Age</th></tr></thead><tbody>${lines.map(lineRow).join("")}</tbody></table></div></section>
        <div data-filter-empty hidden>${UI.emptyState({ title: "No order lines in this view", text: "Choose All order lines to see every difference.", compact: true })}</div>` : empty}`;
      this.wireFilters(box);
    } catch (error) {
      if (document.body.contains(box)) box.innerHTML = this.error("Received not invoiced could not load", error, "received not invoiced");
    }
  },

  async msme(body) {
    // The card stays for every role; the deadlines need invoice.view or payment.view.
    if (!Auth.can("invoice.view", "payment.view")) {
      body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Small suppliers</h2><p class="card-sub">MSMED Act deadlines from the company settings, or the 31 March year-end position</p></div></div>
        <div class="card-body">${this.purpose("Find invoices past the legal payment deadline, or review the year-end interest position.")}${this.withheld("Small supplier deadlines are not shown to your role.")}</div></section>`;
      return;
    }
    body.innerHTML = `<section class="card" style="margin-bottom:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Small suppliers</h2><p class="card-sub">MSMED Act deadlines from the company settings, or the 31 March year-end position</p></div></div>
      <div class="card-body">${this.purpose("Find invoices past the legal payment deadline, or review the year-end interest position.")}${UI.decisionBar({
        fields: `<label class="field">View<select id="msmeMode"><option value="due">Late or due soon</option><option value="year">Year end</option></select></label><label class="field">As of<input id="msmeDate" type="date" value="${businessToday()}"></label><label class="field">Due within (days)<input id="msmeWithin" type="number" min="0" value="7"></label><label class="field">Financial year<input id="msmeFy" value="${this.currentFy()}"></label>`,
        actions: `<button type="button" class="btn btn-primary" id="msmeGo">Show the position</button>`,
        label: "Load small supplier position",
      })}</div></section><div id="msmeBox">${UI.loadingState(4, "Loading small supplier deadlines…")}</div>`;
    const showFields = () => {
      const year = document.getElementById("msmeMode").value === "year";
      document.getElementById("msmeDate").closest(".field").hidden = year;
      document.getElementById("msmeWithin").closest(".field").hidden = year;
      document.getElementById("msmeFy").closest(".field").hidden = !year;
    };
    document.getElementById("msmeMode").addEventListener("change", showFields);
    showFields();
    document.getElementById("msmeGo").addEventListener("click", () => this.loadMsme());
    await this.loadMsme();
  },

  currentFy() {
    const [y, m] = businessToday().split("-").map(Number);
    const year = m >= 4 ? y : y - 1;
    return `${year}-${String((year + 1) % 100).padStart(2, "0")}`;
  },

  async loadMsme() {
    const box = document.getElementById("msmeBox");
    if (!box) return;
    box.innerHTML = UI.loadingState(4, "Loading small supplier deadlines…");
    const year = document.getElementById("msmeMode").value === "year";
    try {
      if (year) {
        const fy = document.getElementById("msmeFy").value.trim();
        const data = await API.getJSON(`/api/reconciliation/msme/year-end?fy=${encodeURIComponent(fy)}`);
        const rows = data.suppliers || [];
        const groups = (row) => [
          Number(row.principal) ? "principal" : "",
          Number(row.past_deadline) ? "past_deadline" : "",
          Number(row.interest_due) ? "interest_due" : "",
          Number(row.interest_paid) ? "interest_paid" : "",
        ].filter(Boolean);
        const count = (group) => rows.filter((row) => groups(row).includes(group)).length;
        const tiles = this.tiles([
          { label: "All suppliers", value: rows.length, sub: formatDate(data.as_of), filter: "all", active: true },
          { label: "Principal unpaid", value: formatCurrency(data.total_principal), sub: plural(count("principal"), "supplier"), filter: "principal" },
          { label: "Past the deadline", value: formatCurrency(data.total_past_deadline), sub: plural(count("past_deadline"), "supplier"), filter: "past_deadline", tone: "warning" },
          { label: "Interest due", value: formatCurrency(data.total_interest_due), sub: plural(count("interest_due"), "supplier"), filter: "interest_due", tone: "warning" },
          { label: "Interest paid", value: formatCurrency(data.interest_paid), sub: plural(count("interest_paid"), "supplier"), filter: "interest_paid" },
        ], "Filter the year-end position");
        box.innerHTML = `${tiles}${this.filterStatus(rows.length, rows.length)}${rows.length ? `<section class="card" style="margin-top:var(--space-3);" data-filter-table><div class="card-head"><div><h2 class="card-title">Suppliers at ${formatDate(data.as_of)}</h2><p class="card-sub">${this.esc(data.note)}</p></div></div><div class="table-wrap"><table class="data-table"><thead><tr><th>Supplier</th><th>Category</th><th>Invoices</th><th>Principal</th><th>Past deadline</th><th>Interest due</th></tr></thead><tbody>${rows.map((row) => `<tr data-filter-row data-filter-primary data-filter-value="${groups(row).join("|")}"><td>${this.esc(row.supplier)}<div class="cell-muted doc-no">${this.esc(row.supplier_code)}</div></td><td>${this.esc(row.msme_category)}</td><td>${this.esc(row.invoices)}</td><td>${formatCurrency(row.principal)}</td><td>${formatCurrency(row.past_deadline)}</td><td>${formatCurrency(row.interest_due)}</td></tr>`).join("")}</tbody></table></div></section><div data-filter-empty hidden>${UI.emptyState({ title: "No suppliers in this view", text: "Choose All suppliers to see the year-end position.", compact: true })}</div>` : UI.emptyState({ title: "No small supplier position for this year", text: "The year-end API returned no supplier balances.", icon: "ti-checks" })}`;
        this.wireFilters(box);
      } else {
        const query = new URLSearchParams({ as_of: document.getElementById("msmeDate").value, within: document.getElementById("msmeWithin").value });
        const data = await API.getJSON(`/api/reconciliation/msme?${query}`);
        const rows = data.invoices || [];
        const late = rows.filter((row) => Number(row.days_late) > 0).length;
        const soon = rows.length - late;
        const today = rows.filter((row) => Number(row.days_late) <= 0 && Number(row.days_left) === 0).length;
        const tiles = this.tiles([
          { label: "All invoices", value: rows.length, sub: formatDate(data.as_of), filter: "all", active: true },
          { label: "Late", value: late, sub: "past the deadline", filter: "late", tone: "danger" },
          { label: "Due soon", value: soon, sub: `within ${this.esc(data.within)} days`, filter: "due_soon", tone: "warning" },
          { label: "Due today", value: today, sub: "deadline is today", filter: "due_today", tone: "warning" },
        ], "Filter small supplier invoices");
        const standing = (row) => Number(row.days_late) > 0
          ? UI.pill(`${plural(row.days_late, "day")} late`, "blocked", { dot: false })
          : UI.pill(row.days_left ? `${plural(row.days_left, "day")} left` : "due today", "waiting", { dot: false });
        const filterValue = (row) => [Number(row.days_late) > 0 ? "late" : "due_soon", Number(row.days_late) <= 0 && Number(row.days_left) === 0 ? "due_today" : ""].filter(Boolean).join("|");
        box.innerHTML = `${tiles}${this.filterStatus(rows.length, rows.length)}${rows.length ? `<section class="card" style="margin-top:var(--space-3);" data-filter-table><div class="card-head"><div><h2 class="card-title">Late or due within ${this.esc(data.within)} days</h2><p class="card-sub">As of ${formatDate(data.as_of)}</p></div></div><div class="table-wrap"><table class="data-table"><thead><tr><th>Invoice</th><th>Supplier</th><th>Total</th><th>Accepted</th><th>Limit</th><th>Deadline</th><th>Standing</th></tr></thead><tbody>${rows.map((row) => `<tr data-filter-row data-filter-primary data-filter-value="${filterValue(row)}"><td><a class="doc-no" href="#/invoices/${encodeURIComponent(row.invoice)}">${this.esc(row.invoice)}</a><div class="cell-muted">${this.esc(row.number)} · ${this.esc(String(row.status).replace(/_/g, " "))}</div></td><td>${this.esc(row.supplier)} ${UI.pill(row.msme_category, "info", { dot: false })}</td><td>${formatCurrency(row.total)}</td><td>${formatDate(row.accepted_on)}</td><td>${this.esc(row.limit_days)} days${row.agreement ? "" : " (no agreement)"}</td><td>${formatDate(row.deadline)}</td><td>${standing(row)}</td></tr>`).join("")}</tbody></table></div></section><div data-filter-empty hidden>${UI.emptyState({ title: "No invoices in this view", text: "Choose All invoices to see every deadline.", compact: true })}</div>` : UI.emptyState({ title: "No small supplier invoice is late or due soon", icon: "ti-checks" })}`;
        this.wireFilters(box);
      }
    } catch {
      box.innerHTML = this.error("The small supplier position could not load");
    }
  },

  // ---------------------------------------------------------------- supplier statements

  async statements(body) {
    // The card stays for every role; the imported statements need invoice.view or payment.view.
    if (!Auth.can("invoice.view", "payment.view")) {
      body.innerHTML = `${this.purpose("Import a supplier's statement, match every line, and explain only the differences that remain.")}<section class="card"><div class="card-head"><div><h2 class="card-title">Import a supplier statement</h2><p class="card-sub">CSV or Excel with date, type, document number, amount and reference</p></div></div><div class="card-body">${this.withheld("Only AP imports a supplier statement.")}</div></section><section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Statements imported</h2></div></div><div class="card-body">${this.withheld("Supplier statements are not shown to your role.")}</div></section>`;
      return;
    }
    await this.loadVendors();
    if (!document.body.contains(body)) return;
    body.innerHTML = `${this.purpose("Import a supplier's statement, match every line, and explain only the differences that remain.")}<div id="statementAction"></div><div id="stmtResult"></div><section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Statements imported</h2></div></div><div id="stmtList">${UI.loadingState(4, "Loading supplier statements…")}</div></section>`;
    this.statementImport(body);
    await this.loadStatements();
  },

  statementImport() {
    const box = document.getElementById("statementAction");
    if (!box) return;
    const mayImport = Auth.can("invoice.book");
    box.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Import a supplier statement</h2><p class="card-sub">CSV or Excel with date, type, document number, amount and reference</p></div></div>
      <div class="card-body">${UI.decisionBar({
        note: mayImport ? "The period is the dates on the statement unless you give one." : "Your role can review statements but cannot import one.",
        fields: mayImport ? `<label class="field">Supplier<select id="stmtSupplier" required>${this.supplierOptions("", "Choose a supplier")}</select></label><label class="field">From (optional)<input id="stmtFrom" type="date"></label><label class="field">To (optional)<input id="stmtTo" type="date"></label><label class="field">Statement file<input id="stmtFile" type="file" accept=".csv,.xlsx" required></label>` : "",
        actions: mayImport ? `<button type="button" class="btn" id="stmtTemplate">Download template</button><button type="button" class="btn btn-primary" id="stmtGo">Import and match</button>` : "",
        label: "Supplier statement import",
      })}<div id="stmtNote" class="field-error" role="alert"></div></div></section>`;
    document.getElementById("stmtTemplate")?.addEventListener("click", () => this.downloadStatementTemplate());
    document.getElementById("stmtGo")?.addEventListener("click", () => this.importStatement());
  },

  async downloadStatementTemplate() {
    try {
      const response = await Auth.fetch(`${API.base}/api/reconciliation/vendor-statements/template`);
      if (!response.ok) {
        this.note("stmtNote", "The statement template could not be downloaded.");
        return;
      }
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = "supplier-statement.csv";
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch {
      this.note("stmtNote", "The statement template could not be downloaded. Reload the page to try again.");
    }
  },

  async importStatement() {
    const supplier = document.getElementById("stmtSupplier").value.trim();
    const file = document.getElementById("stmtFile").files[0];
    if (!supplier || !file) {
      this.note("stmtNote", "Choose the supplier and the statement file.");
      return;
    }
    const query = new URLSearchParams({ supplier });
    const from = document.getElementById("stmtFrom").value;
    const to = document.getElementById("stmtTo").value;
    if (from) query.set("period_from", from);
    if (to) query.set("period_to", to);
    const form = new FormData();
    form.append("file", file, file.name);
    const button = document.getElementById("stmtGo");
    button.disabled = true;
    try {
      const response = await Auth.fetch(`${API.base}/api/reconciliation/vendor-statements?${query}`, { method: "POST", body: form });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        this.note("stmtNote", data.detail || "The statement was not imported.");
        return;
      }
      this.note("stmtNote", data.already_imported ? "This file was imported before; showing the stored result." : "Statement imported and matched.");
      this.showStatement(data);
      this.loadStatements();
    } catch {
      this.note("stmtNote", "The statement was not imported. Reload the page to try again.");
    } finally {
      button.disabled = false;
    }
  },

  async loadStatements() {
    const list = document.getElementById("stmtList");
    if (!list) return;
    try {
      const rows = await API.getJSON("/api/reconciliation/vendor-statements");
      const review = rows.filter((row) => Number(row.amount_differs) || Number(row.only_theirs) || Number(row.only_ours)).length;
      const kind = (row) => Number(row.amount_differs) || Number(row.only_theirs) || Number(row.only_ours) ? "review" : "matched";
      const tiles = this.tiles([
        { label: "All statements", value: rows.length, sub: "imported files", filter: "all", active: true },
        { label: "Needs review", value: review, sub: "a difference remains", filter: "review", tone: review ? "warning" : "" },
        { label: "Fully matched", value: rows.length - review, sub: "every line agrees", filter: "matched" },
      ], "Filter supplier statements");
      list.innerHTML = `${tiles}${this.filterStatus(rows.length, rows.length)}${rows.length ? `<div class="table-wrap" style="margin-top:var(--space-3);" data-filter-table><table class="data-table"><thead><tr><th>Supplier</th><th>Period</th><th>Lines</th><th>Matched</th><th>Amount differs</th><th>Only theirs</th><th>Only ours</th><th>Imported</th><th></th></tr></thead><tbody>${rows.map((row) => `<tr data-filter-row data-filter-primary data-filter-value="${kind(row)}"><td>${this.esc(row.supplier)}<div class="cell-muted doc-no">${this.esc(row.supplier_code)}</div></td><td>${formatDate(row.period_from)} to ${formatDate(row.period_to)}</td><td>${this.esc(row.lines)}</td><td>${this.esc(row.matched)}</td><td>${this.esc(row.amount_differs)}</td><td>${this.esc(row.only_theirs)}</td><td>${this.esc(row.only_ours)}</td><td>${formatDate(row.imported_at)}</td><td><button type="button" class="btn btn-sm" data-statement="${this.esc(row.id)}">Open</button></td></tr>`).join("")}</tbody></table></div><div data-filter-empty hidden>${UI.emptyState({ title: "No statements in this view", text: "Choose All statements to see every import.", compact: true })}</div>` : UI.emptyState({ title: "No supplier statement imported yet", compact: true })}`;
      list.querySelectorAll("[data-statement]").forEach((button) => button.addEventListener("click", async () => this.showStatement(await API.getJSON(`/api/reconciliation/vendor-statements/${button.dataset.statement}`))));
      this.wireFilters(list);
    } catch {
      list.innerHTML = this.error("Supplier statements could not load");
    }
  },

  async showStatement(statement) {
    this.statement = statement;
    const result = document.getElementById("stmtResult");
    const action = document.getElementById("statementAction");
    if (!result || !action) return;
    result.innerHTML = `<section class="card" style="margin-bottom:var(--space-3);"><div class="card-head"><div><h2 class="card-title">${this.esc(statement.supplier)} · ${formatDate(statement.period_from)} to ${formatDate(statement.period_to)}</h2><p class="card-sub">${this.esc(statement.explained_words || "")}</p></div></div>
      ${(statement.unreadable || []).length ? UI.callout("warning", "Lines that could not be read", `<p>${statement.unreadable.map((row) => `line ${this.esc(row.row)}: ${this.esc(row.why)}`).join("; ")}</p>`) : ""}
      ${this.statementTiles(statement.results)}
      ${statement.results.length ? `<div class="table-wrap" data-filter-table><table class="data-table"><thead><tr><th></th><th>Line</th><th>Date</th><th>Document</th><th>Theirs</th><th>Ours</th><th>Difference</th><th>Outcome</th><th>Why</th></tr></thead><tbody>${statement.results.map((row) => this.statementLine(statement, row)).join("")}</tbody></table></div><div data-filter-empty hidden>${UI.emptyState({ title: "No statement lines in this view", text: "Choose All lines to see the complete comparison.", compact: true })}</div>` : UI.emptyState({ title: "This statement has no readable lines", text: "Open the warning above to see what could not be read.", icon: "ti-file-off" })}</section>`;
    this.wireFilters(result);
    const open = statement.results.filter((row) => row.outcome !== "matched" && row.row_no != null && !row.resolved_by);
    if (!Auth.can("invoice.book")) {
      action.innerHTML = UI.decisionBar({ note: "Your role can read this statement but cannot explain a difference.", label: "Supplier statement action" });
    } else {
      action.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Explain a difference</h2><p class="card-sub">Select an unmatched line and record the reason</p></div></div><div class="card-body">${UI.decisionBar({
        note: open.length ? `${open.length} unmatched lines need an explanation.` : "Every difference on this statement is explained.",
        fields: `<label class="field">Explanation note<input id="stmtExplain" autocomplete="off"></label>`,
        actions: `<button type="button" class="btn" id="stmtImportAnother">Import another</button><button type="button" class="btn btn-primary" id="stmtExplainGo"${open.length ? "" : " disabled"}>Mark explained</button>`,
        label: "Explain supplier statement difference",
      })}<div id="stmtExplainNote" class="field-error" role="alert"></div></div></section>`;
      document.getElementById("stmtImportAnother").addEventListener("click", () => this.statementImport());
      document.getElementById("stmtExplainGo").addEventListener("click", () => this.explainStatement());
    }
    result.querySelectorAll('input[name="statementLine"]').forEach((input) => {
      input.addEventListener("change", () => {
        document.getElementById("stmtExplain").value = "";
        document.getElementById("stmtExplainNote").textContent = "";
      });
    });
  },

  statementTiles(rows) {
    const matched = rows.filter((row) => row.outcome === "matched").length;
    const differences = rows.length - matched;
    const unexplained = rows.filter((row) => row.outcome !== "matched" && row.row_no != null && !row.resolved_by).length;
    return `${this.tiles([
      { label: "All lines", value: rows.length, sub: "on this statement", filter: "all", active: true },
      { label: "Matched", value: matched, sub: "both sides agree", filter: "matched" },
      { label: "Differences", value: differences, sub: "amount or document differs", filter: "differences", tone: differences ? "warning" : "" },
      { label: "Unexplained", value: unexplained, sub: "waiting for a note", filter: "unexplained", tone: unexplained ? "warning" : "" },
    ], "Filter statement lines")}${this.filterStatus(rows.length, rows.length)}`;
  },

  statementLine(statement, row) {
    const canExplain = Auth.can("invoice.book") && row.outcome !== "matched" && row.row_no != null && !row.resolved_by;
    const kinds = [row.outcome === "matched" ? "matched" : "differences", canExplain ? "unexplained" : ""].filter(Boolean).join("|");
    return `<tr data-filter-row data-filter-primary data-filter-value="${kinds}"><td>${canExplain ? `<input type="radio" name="statementLine" value="${this.esc(row.id)}" aria-label="Explain line ${this.esc(row.row_no)}">` : ""}</td><td>${this.esc(row.row_no ?? "—")}</td><td>${formatDate(row.doc_date)}</td><td>${this.esc(row.doc_type.replace(/_/g, " "))} ${this.esc(row.doc_no)}${row.our_ref ? `<div class="cell-muted">ours ${this.esc(row.our_ref)}</div>` : ""}</td><td>${formatCurrency(row.their_amount)}</td><td>${row.our_amount == null ? "—" : formatCurrency(row.our_amount)}</td><td>${row.difference != null && Number(row.difference) ? formatCurrency(row.difference) : "—"}</td><td>${statusBadge(row.outcome)}${row.flag ? `<div class="cell-muted">${this.esc(row.flag)}</div>` : ""}${row.resolved_by ? `<div class="cell-muted">explained</div>` : ""}</td><td class="cell-muted">${this.esc(row.reason || "")}${row.note ? `<div>${this.esc(row.note)}</div>` : ""}</td></tr>`;
  },

  async explainStatement() {
    const selected = document.querySelector('input[name="statementLine"]:checked');
    const note = document.getElementById("stmtExplain").value.trim();
    if (!selected || !note) {
      this.note("stmtExplainNote", "Select an unmatched line and enter the explanation.");
      return;
    }
    const button = document.getElementById("stmtExplainGo");
    button.disabled = true;
    const result = await API.postJSON(`/api/reconciliation/vendor-statements/${encodeURIComponent(this.statement.id)}/lines/${encodeURIComponent(selected.value)}/resolve`, { note });
    button.disabled = false;
    if (!result.ok) {
      this.note("stmtExplainNote", result.data.detail || "The explanation was not saved.");
      return;
    }
    UI.toast("Difference explained.", "success");
    this.showStatement(await API.getJSON(`/api/reconciliation/vendor-statements/${encodeURIComponent(this.statement.id)}`));
  },

  // ---------------------------------------------------------------- bank lines

  async bank(body) {
    // The card stays for every role; the queue needs payment.view or payment.propose.
    if (!Auth.can("payment.view", "payment.propose", "payment.record")) {
      body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Open bank lines</h2><p class="card-sub">Imported on a payment run; confirm a payment, record a return, or mark the line not ours</p></div></div><div class="card-body">${this.purpose("This is the one queue for bank lines that still need a person; payment runs link here.")}${this.withheld("Bank lines are not shown to your role.")}</div></section>`;
      return;
    }
    body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Open bank lines</h2><p class="card-sub">Imported on a payment run; confirm a payment, record a return, or mark the line not ours</p></div><div class="card-actions"><a class="btn btn-sm" href="#/payments">Payment runs</a></div></div><div class="card-body">${this.purpose("This is the one queue for bank lines that still need a person; payment runs link here.")}</div><div id="bankBox">${UI.loadingState(4, "Loading open bank lines…")}</div></section><div id="bankAction"></div>`;
    await this.loadBank();
  },

  async loadBank() {
    const box = document.getElementById("bankBox");
    if (!box) return;
    try {
      const rows = await API.getJSON("/api/reconciliation/bank-lines");
      this.bankRows = rows;
      const debit = rows.filter((row) => row.direction !== "credit").length;
      const credit = rows.length - debit;
      const suggested = rows.filter((row) => row.suggestions.length).length;
      const tiles = this.tiles([
        { label: "All open lines", value: rows.length, sub: "imported bank lines", filter: "all", active: true },
        { label: "Debit lines", value: debit, sub: "may settle a payment", filter: "debit" },
        { label: "Credit lines", value: credit, sub: "may be a bank return", filter: "credit", tone: credit ? "warning" : "" },
        { label: "Suggested payment", value: suggested, sub: "ready to match", filter: "suggested" },
        { label: "No suggested payment", value: rows.length - suggested, sub: "needs a person", filter: "unsuggested", tone: rows.length - suggested ? "warning" : "" },
      ], "Filter open bank lines");
      const filterValue = (row) => [row.direction === "credit" ? "credit" : "debit", row.suggestions.length ? "suggested" : "unsuggested"].join("|");
      box.innerHTML = `${tiles}${this.filterStatus(rows.length, rows.length)}${rows.length ? `<div class="table-wrap" style="margin-top:var(--space-3);" data-filter-table><table class="data-table"><thead><tr><th></th><th>Date</th><th>Direction</th><th>Narration</th><th>Amount</th><th>Why open</th><th>Suggested payment</th></tr></thead><tbody>${rows.map((row) => `<tr data-filter-row data-filter-primary data-filter-value="${filterValue(row)}"><td><input type="radio" name="bankLine" value="${this.esc(row.id)}" aria-label="Select bank line ${this.esc(row.id)}"></td><td>${formatDate(row.value_date)}</td><td>${row.direction === "credit" ? "Credit" : "Debit"}</td><td>${this.esc(row.narration || "")}<div class="cell-muted">${this.esc(row.utr || "")}</div></td><td>${formatCurrency(row.amount)}</td><td class="cell-muted">${this.esc(row.why || "")}</td><td>${row.suggestions.length ? row.suggestions.map(this.esc).join(", ") : `<span class="cell-muted">no payment of this amount is waiting</span>`}</td></tr>`).join("")}</tbody></table></div><div data-filter-empty hidden>${UI.emptyState({ title: "No bank lines in this view", text: "Choose All open lines to see the whole queue.", compact: true })}</div>` : UI.emptyState({ title: "Every imported bank line is matched", text: "A new unmatched line appears here after a payment-run statement is imported.", icon: "ti-checks", compact: true })}`;
      box.querySelectorAll('input[name="bankLine"]').forEach((input) => input.addEventListener("change", () => this.bankAction(rows.find((row) => String(row.id) === input.value))));
      this.wireFilters(box);
      this.bankAction(null);
    } catch (error) {
      box.innerHTML = this.error("Open bank lines could not load", error, "bank lines");
    }
  },

  bankAction(row) {
    const box = document.getElementById("bankAction");
    if (!box) return;
    const credit = row && row.direction === "credit";
    const mayPropose = Auth.can("payment.propose");
    const mayRecord = !!credit && Auth.can("payment.record") && row.suggestions.length > 0;
    if (!row || (!mayPropose && !mayRecord)) {
      box.innerHTML = UI.decisionBar({ note: row ? "Your role can read this line but cannot resolve it." : "Select an open bank line to confirm a payment, record a return, or mark it not ours.", label: "Bank line action" });
      return;
    }
    const payments = row.suggestions.map((payment) => `<option value="${this.esc(payment)}">${this.esc(payment)}</option>`).join("");
    const actions = [];
    if (!credit && payments && mayPropose) actions.push(`<button type="button" class="btn btn-primary" id="bankConfirm">Confirm payment</button>`);
    if (credit && payments && mayRecord) actions.push(`<button type="button" class="btn btn-primary" id="bankReturn">Record bank return</button>`);
    if (mayPropose) actions.push(`<button type="button" class="btn" id="bankNotOurs">Not ours</button>`);
    box.innerHTML = UI.decisionBar({
      note: `${formatCurrency(row.amount)} · ${credit ? "credit" : "debit"} · ${this.esc(row.narration || "bank line")}`,
      fields: `<label class="field">Payment<select id="bankPayment"${payments ? "" : " disabled"}>${payments || `<option value="">No suggested payment</option>`}</select></label><label class="field">Reason for a return or when not ours<input id="bankReason" autocomplete="off"></label>`,
      actions: actions.join(""),
      label: `Action for bank line ${row.id}`,
    }) + `<div id="bankActionNote" class="field-error" role="alert"></div>`;
    const say = (message) => this.note("bankActionNote", message);
    document.getElementById("bankConfirm")?.addEventListener("click", async () => {
      const payment = document.getElementById("bankPayment").value;
      if (!payment) return;
      try {
        const result = await API.postJSON(`/api/reconciliation/bank-lines/${encodeURIComponent(row.id)}/confirm`, { payment });
        if (!result.ok) {
          say(result.data.detail || "The payment was not confirmed.");
          return;
        }
        UI.toast("Bank line confirmed and the payment settled.", "success");
        this.loadBank();
      } catch {
        say("The payment was not confirmed. Reload the page to try again.");
      }
    });
    document.getElementById("bankReturn")?.addEventListener("click", async () => {
      const payment = document.getElementById("bankPayment").value;
      const reason = document.getElementById("bankReason").value.trim();
      if (!payment) return;
      if (!reason) {
        say("Give the bank's reason for the return.");
        return;
      }
      const form = new FormData();
      form.append("reason", reason);
      form.append("value_date", row.value_date || businessToday());
      form.append("bank_line_id", row.id);
      try {
        const result = await API.postForm(`/api/payments/${encodeURIComponent(payment)}/failed`, form);
        if (!result.ok) {
          say(result.data.detail || "The return was not recorded.");
          return;
        }
        UI.toast(`${payment} recorded as returned by the bank.`, "success");
        this.loadBank();
      } catch {
        say("The return was not recorded. Reload the page to try again.");
      }
    });
    document.getElementById("bankNotOurs")?.addEventListener("click", async () => {
      const reason = document.getElementById("bankReason").value.trim();
      if (!reason) {
        say("Say why this line is not a payment of ours.");
        return;
      }
      try {
        const result = await API.postJSON(`/api/reconciliation/bank-lines/${encodeURIComponent(row.id)}/not-ours`, { reason });
        if (!result.ok) {
          say(result.data.detail || "The line was not marked not ours.");
          return;
        }
        UI.toast("Bank line marked not ours.", "success");
        this.loadBank();
      } catch {
        say("The line was not marked not ours. Reload the page to try again.");
      }
    });
  },
};
