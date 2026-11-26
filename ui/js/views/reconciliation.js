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
    service_entry: "services",
    payment: "payments",
  },

  async mount(element, no) {
    if (!element) return;
    element.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Order trace</h2><p class="card-sub">Loading ${escapeHtml(no)}…</p></div></div></section>`;
    let trace;
    try {
      trace = await API.getJSON(`/api/trace/${encodeURIComponent(no)}`);
    } catch {
      element.innerHTML = `<section class="card"><div class="card-body">${UI.errorState({ title: "The trace could not load", text: `No accessible document has the number ${no}.` })}</div></section>`;
      return;
    }
    const link = (stage, value) => this.STAGE_ROUTE[stage]
      ? `<a class="doc-no" href="#/${this.STAGE_ROUTE[stage]}/${encodeURIComponent(value)}">${escapeHtml(value)}</a>`
      : escapeHtml(value);
    element.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Order trace · ${escapeHtml(trace.document)}</h2><p class="card-sub">From the source requirement to the payment</p></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th>Step</th><th>Document</th><th>Date</th><th>Status</th><th>Quantity</th><th>Amount</th><th>Who</th><th>Detail</th></tr></thead>
      <tbody>${trace.stages.map((stage) => stage.items.map((item, index) => `<tr><td class="cell-muted">${index === 0 ? escapeHtml(stage.title) : ""}</td><td>${link(stage.stage, item.no)}</td><td>${item.date ? formatDate(item.date) : "—"}</td><td>${statusBadge(item.status)}</td><td>${escapeHtml(item.qty ?? "—")}</td><td>${item.amount == null ? "—" : formatCurrency(item.amount)}</td><td>${escapeHtml(item.who || "—")}</td><td class="cell-muted">${escapeHtml(item.detail || "")}${item.closure ? `<div>${escapeHtml(item.closure.settled ? "Supply complete; money settled" : "Order still open")}</div>` : ""}</td></tr>`).join("")).join("")}</tbody></table></div></section>`;
  },
};

const ReconciliationView = {
  esc(value) {
    return escapeHtml(value);
  },

  TABS: [
    ["trace", "Order trace"],
    ["grni", "Received not invoiced"],
    ["msme", "Small suppliers"],
    ["statements", "Supplier statements"],
    ["bank", "Bank lines"],
  ],

  async render(container) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div><h1>Reconciliation</h1><p>Trace an order, compare receipts with invoices, review supplier statements and clear bank lines</p></div>
      </div>
      <div class="tabs" id="recTabs">${this.TABS.map(([key, label], index) => `<button type="button" class="tab${index === 1 ? " active" : ""}" data-tab="${key}">${label}</button>`).join("")}</div>
      <div id="recBody">${UI.loadingState(4, "Loading reconciliation…")}</div>`;
    document.querySelectorAll("#recTabs .tab").forEach((button) => {
      button.addEventListener("click", () => {
        document.querySelectorAll("#recTabs .tab").forEach((tab) => tab.classList.toggle("active", tab === button));
        this.show(button.dataset.tab);
      });
    });
    this.show("grni");
  },

  show(tab) {
    const body = document.getElementById("recBody");
    if (!body) return;
    ({ trace: () => this.trace(body), grni: () => this.grni(body), msme: () => this.msme(body), statements: () => this.statements(body), bank: () => this.bank(body) }[tab])();
  },

  denied(title = "This reconciliation is not shown to your role") {
    return UI.emptyState({ title, text: "AP, finance and buying roles see only the reconciliation their permissions allow.", icon: "ti-lock" });
  },

  error(title) {
    return UI.errorState({ title, text: "Reload the page to try again." });
  },

  trace(body) {
    body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Trace one document</h2><p class="card-sub">A production order, material request, purchase request, quotation request, order, receipt, service entry, invoice or payment</p></div></div>
      <div class="card-body">${UI.decisionBar({
        fields: `<label class="field">Document number<input id="traceNo" class="doc-no" autocomplete="off"></label>`,
        actions: `<button type="button" class="btn btn-primary" id="traceGo">Trace document</button>`,
        label: "Trace a document",
      })}</div></section><div id="traceBox"></div>`;
    const go = () => {
      const no = document.getElementById("traceNo").value.trim();
      if (no) TracePanel.mount(document.getElementById("traceBox"), no);
    };
    document.getElementById("traceGo").addEventListener("click", go);
    document.getElementById("traceNo").addEventListener("keydown", (event) => { if (event.key === "Enter") go(); });
  },

  async grni(body) {
    if (!Auth.can("invoice.view", "payment.view")) {
      body.innerHTML = this.denied();
      return;
    }
    body.innerHTML = `<section class="card" style="margin-bottom:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Received not invoiced</h2><p class="card-sub">Accepted goods and confirmed services against invoices received by the date, before tax</p></div></div>
      <div class="card-body">${UI.decisionBar({
        fields: `<label class="field">As of<input id="grniDate" type="date" value="${new Date().toISOString().slice(0, 10)}"></label><label class="field">Supplier code (optional)<input id="grniSupplier" autocomplete="off"></label>`,
        actions: `<button type="button" class="btn btn-primary" id="grniGo">Show the position</button>`,
        label: "Load received not invoiced",
      })}</div></section><div id="grniBox">${UI.loadingState(4, "Loading the receipt and invoice position…")}</div>`;
    document.getElementById("grniGo").addEventListener("click", () => this.loadGrni());
    await this.loadGrni();
  },

  async loadGrni() {
    const box = document.getElementById("grniBox");
    if (!box) return;
    box.innerHTML = UI.loadingState(4, "Loading the receipt and invoice position…");
    const query = new URLSearchParams({ as_of: document.getElementById("grniDate").value });
    const supplier = document.getElementById("grniSupplier").value.trim();
    if (supplier) query.set("supplier", supplier);
    try {
      const data = await API.getJSON(`/api/reconciliation/received-not-invoiced?${query}`);
      box.innerHTML = `<div class="card-grid" style="margin-bottom:var(--space-3);">${UI.kpi({ label: "Received, not invoiced", value: formatCurrency(data.not_invoiced), sub: formatDate(data.as_of) })}${UI.kpi({ label: "Invoiced, not received", value: formatCurrency(data.not_received), sub: formatDate(data.as_of) })}</div>
        ${data.suppliers.length ? `<section class="card" style="margin-bottom:var(--space-3);"><div class="card-head"><div><h2 class="card-title">By supplier</h2></div></div><div class="table-wrap"><table class="data-table"><thead><tr><th>Supplier</th><th>Lines</th><th>Received, not invoiced</th><th>Invoiced, not received</th></tr></thead><tbody>${data.suppliers.map((row) => `<tr><td>${this.esc(row.supplier)}<div class="cell-muted doc-no">${this.esc(row.supplier_code)}</div></td><td>${this.esc(row.lines)}</td><td>${formatCurrency(row.not_invoiced)}</td><td>${formatCurrency(row.not_received)}</td></tr>`).join("")}</tbody></table></div></section>` : ""}
        ${data.lines.length ? `<section class="card"><div class="card-head"><div><h2 class="card-title">Order lines</h2></div></div><div class="table-wrap"><table class="data-table"><thead><tr><th>Order line</th><th>Supplier</th><th>Item</th><th>Received</th><th>Invoiced</th><th>Not invoiced</th><th>Not received</th><th>Since</th><th>Age</th></tr></thead><tbody>${data.lines.map((line) => `<tr><td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(line.po_no)}">${this.esc(line.po_no)}</a> / ${this.esc(line.line_no)}</td><td>${this.esc(line.supplier)}</td><td>${this.esc(line.description || line.item_code)}<div class="cell-muted doc-no">${this.esc(line.item_code || "")}</div></td><td>${this.esc(formatQty(line.received_qty))}<div class="cell-muted">${formatCurrency(line.received_value)}</div></td><td>${this.esc(formatQty(line.invoiced_qty))}<div class="cell-muted">${formatCurrency(line.invoiced_value)}</div></td><td>${Number(line.not_invoiced) ? formatCurrency(line.not_invoiced) : "—"}</td><td>${Number(line.not_received) ? formatCurrency(line.not_received) : "—"}</td><td>${formatDate(line.since)}</td><td>${this.esc(plural(line.age_days, "day"))}</td></tr>`).join("")}</tbody></table></div></section>` : UI.emptyState({ title: "Everything reconciles on this date", text: "Nothing received is waiting for an invoice, and nothing is invoiced beyond what was received.", icon: "ti-checks" })}`;
    } catch {
      box.innerHTML = this.error("The receipt and invoice position could not load");
    }
  },

  async msme(body) {
    if (!Auth.can("invoice.view", "payment.view")) {
      body.innerHTML = this.denied();
      return;
    }
    body.innerHTML = `<section class="card" style="margin-bottom:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Small suppliers</h2><p class="card-sub">MSMED Act deadlines from the company settings, or the 31 March year-end position</p></div></div>
      <div class="card-body">${UI.decisionBar({
        fields: `<label class="field">View<select id="msmeMode"><option value="due">Late or due soon</option><option value="year">Year end</option></select></label><label class="field">As of<input id="msmeDate" type="date" value="${new Date().toISOString().slice(0, 10)}"></label><label class="field">Due within (days)<input id="msmeWithin" type="number" min="0" value="7"></label><label class="field">Financial year<input id="msmeFy" value="${this.currentFy()}"></label>`,
        actions: `<button type="button" class="btn btn-primary" id="msmeGo">Show the position</button>`,
        label: "Load small supplier position",
      })}</div></section><div id="msmeBox">${UI.loadingState(4, "Loading small supplier deadlines…")}</div>`;
    document.getElementById("msmeMode").addEventListener("change", () => {
      const year = document.getElementById("msmeMode").value === "year";
      document.getElementById("msmeDate").hidden = year;
      document.getElementById("msmeWithin").hidden = year;
      document.getElementById("msmeFy").hidden = !year;
    });
    document.getElementById("msmeFy").hidden = true;
    document.getElementById("msmeGo").addEventListener("click", () => this.loadMsme());
    await this.loadMsme();
  },

  currentFy() {
    const now = new Date();
    const year = now.getMonth() >= 3 ? now.getFullYear() : now.getFullYear() - 1;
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
        box.innerHTML = `<div class="card-grid" style="margin-bottom:var(--space-3);">${UI.kpi({ label: "Principal unpaid", value: formatCurrency(data.total_principal), sub: formatDate(data.as_of) })}${UI.kpi({ label: "Past the deadline", value: formatCurrency(data.total_past_deadline), tone: "warning" })}${UI.kpi({ label: "Interest due", value: formatCurrency(data.total_interest_due), tone: "warning" })}${UI.kpi({ label: "Interest paid", value: formatCurrency(data.interest_paid) })}</div>
          <section class="card"><div class="card-head"><div><h2 class="card-title">Suppliers at ${formatDate(data.as_of)}</h2><p class="card-sub">${this.esc(data.note)}</p></div></div><div class="table-wrap"><table class="data-table"><thead><tr><th>Supplier</th><th>Category</th><th>Invoices</th><th>Principal</th><th>Past deadline</th><th>Interest due</th></tr></thead><tbody>${data.suppliers.map((row) => `<tr><td>${this.esc(row.supplier)}<div class="cell-muted doc-no">${this.esc(row.supplier_code)}</div></td><td>${this.esc(row.msme_category)}</td><td>${this.esc(row.invoices)}</td><td>${formatCurrency(row.principal)}</td><td>${formatCurrency(row.past_deadline)}</td><td>${formatCurrency(row.interest_due)}</td></tr>`).join("")}</tbody></table></div></section>`;
      } else {
        const query = new URLSearchParams({ as_of: document.getElementById("msmeDate").value, within: document.getElementById("msmeWithin").value });
        const data = await API.getJSON(`/api/reconciliation/msme?${query}`);
        box.innerHTML = data.invoices.length ? `<section class="card"><div class="card-head"><div><h2 class="card-title">Late or due within ${this.esc(data.within)} days</h2><p class="card-sub">As of ${formatDate(data.as_of)}</p></div></div><div class="table-wrap"><table class="data-table"><thead><tr><th>Invoice</th><th>Supplier</th><th>Total</th><th>Accepted</th><th>Limit</th><th>Deadline</th><th>Standing</th></tr></thead><tbody>${data.invoices.map((row) => `<tr><td><a class="doc-no" href="#/invoices/${encodeURIComponent(row.invoice)}">${this.esc(row.invoice)}</a><div class="cell-muted">${this.esc(row.number)} · ${this.esc(row.status.replace(/_/g, " "))}</div></td><td>${this.esc(row.supplier)} ${UI.pill(row.msme_category, "info", { dot: false })}</td><td>${formatCurrency(row.total)}</td><td>${formatDate(row.accepted_on)}</td><td>${this.esc(row.limit_days)} days${row.agreement ? "" : " (no agreement)"}</td><td>${formatDate(row.deadline)}</td><td>${row.days_late > 0 ? UI.pill(`${this.esc(plural(row.days_late, "day"))} late`, "blocked", { dot: false }) : UI.pill(row.days_left ? `${this.esc(plural(row.days_left, "day"))} left` : "due today", "waiting", { dot: false })}</td></tr>`).join("")}</tbody></table></div></section>` : UI.emptyState({ title: "No small supplier invoice is late or due soon", icon: "ti-checks" });
      }
    } catch {
      box.innerHTML = this.error("The small supplier position could not load");
    }
  },

  // ---------------------------------------------------------------- supplier statements

  async statements(body) {
    if (!Auth.can("invoice.view", "payment.view")) {
      body.innerHTML = this.denied();
      return;
    }
    body.innerHTML = `<div id="statementAction"></div><div id="stmtResult"></div><section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Statements imported</h2></div></div><div id="stmtList">${UI.loadingState(4, "Loading supplier statements…")}</div></section>`;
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
        fields: mayImport ? `<label class="field">Supplier code<input id="stmtSupplier" class="doc-no" autocomplete="off"></label><label class="field">From (optional)<input id="stmtFrom" type="date"></label><label class="field">To (optional)<input id="stmtTo" type="date"></label><label class="field">Statement file<input id="stmtFile" type="file" accept=".csv,.xlsx"></label>` : "",
        actions: mayImport ? `<button type="button" class="btn" id="stmtTemplate">Download template</button><button type="button" class="btn btn-primary" id="stmtGo">Import and match</button>` : "",
        label: "Supplier statement import",
      })}<div id="stmtNote" class="field-error" role="alert"></div></div></section>`;
    document.getElementById("stmtTemplate")?.addEventListener("click", () => this.downloadStatementTemplate());
    document.getElementById("stmtGo")?.addEventListener("click", () => this.importStatement());
  },

  async downloadStatementTemplate() {
    const response = await Auth.fetch(`${API.base}/api/reconciliation/vendor-statements/template`);
    if (!response.ok) return;
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = "supplier-statement.csv";
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  },

  async importStatement() {
    const supplier = document.getElementById("stmtSupplier").value.trim();
    const file = document.getElementById("stmtFile").files[0];
    if (!supplier || !file) {
      this.note("stmtNote", "Choose the supplier code and the statement file.");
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
    const response = await Auth.fetch(`${API.base}/api/reconciliation/vendor-statements?${query}`, { method: "POST", body: form });
    const data = await response.json().catch(() => ({}));
    button.disabled = false;
    if (!response.ok) {
      this.note("stmtNote", data.detail || "The statement was not imported.");
      return;
    }
    this.note("stmtNote", data.already_imported ? "This file was imported before; showing the stored result." : "Statement imported and matched.");
    this.showStatement(data);
    this.loadStatements();
  },

  async loadStatements() {
    const list = document.getElementById("stmtList");
    if (!list) return;
    try {
      const rows = await API.getJSON("/api/reconciliation/vendor-statements");
      list.innerHTML = rows.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Supplier</th><th>Period</th><th>Lines</th><th>Matched</th><th>Amount differs</th><th>Only theirs</th><th>Only ours</th><th>Imported</th><th></th></tr></thead><tbody>${rows.map((row) => `<tr><td>${this.esc(row.supplier)}<div class="cell-muted doc-no">${this.esc(row.supplier_code)}</div></td><td>${formatDate(row.period_from)} to ${formatDate(row.period_to)}</td><td>${this.esc(row.lines)}</td><td>${this.esc(row.matched)}</td><td>${this.esc(row.amount_differs)}</td><td>${this.esc(row.only_theirs)}</td><td>${this.esc(row.only_ours)}</td><td>${formatDate(row.imported_at)}</td><td><button type="button" class="btn btn-sm" data-statement="${this.esc(row.id)}">Open</button></td></tr>`).join("")}</tbody></table></div>` : UI.emptyState({ title: "No supplier statement imported yet", compact: true });
      list.querySelectorAll("[data-statement]").forEach((button) => button.addEventListener("click", async () => this.showStatement(await API.getJSON(`/api/reconciliation/vendor-statements/${button.dataset.statement}`))));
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
      <div class="table-wrap"><table class="data-table"><thead><tr><th></th><th>Line</th><th>Date</th><th>Document</th><th>Theirs</th><th>Ours</th><th>Difference</th><th>Outcome</th><th>Why</th></tr></thead><tbody>${statement.results.map((row) => this.statementLine(statement, row)).join("")}</tbody></table></div></section>`;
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

  statementLine(statement, row) {
    const canExplain = Auth.can("invoice.book") && row.outcome !== "matched" && row.row_no != null && !row.resolved_by;
    return `<tr><td>${canExplain ? `<input type="radio" name="statementLine" value="${this.esc(row.id)}" aria-label="Explain line ${this.esc(row.row_no)}">` : ""}</td><td>${this.esc(row.row_no ?? "—")}</td><td>${formatDate(row.doc_date)}</td><td>${this.esc(row.doc_type.replace(/_/g, " "))} ${this.esc(row.doc_no)}${row.our_ref ? `<div class="cell-muted">ours ${this.esc(row.our_ref)}</div>` : ""}</td><td>${formatCurrency(row.their_amount)}</td><td>${row.our_amount == null ? "—" : formatCurrency(row.our_amount)}</td><td>${row.difference != null && Number(row.difference) ? formatCurrency(row.difference) : "—"}</td><td>${statusBadge(row.outcome)}${row.flag ? `<div class="cell-muted">${this.esc(row.flag)}</div>` : ""}${row.resolved_by ? `<div class="cell-muted">explained</div>` : ""}</td><td class="cell-muted">${this.esc(row.reason || "")}${row.note ? `<div>${this.esc(row.note)}</div>` : ""}</td></tr>`;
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
    if (!Auth.can("payment.view", "payment.propose")) {
      body.innerHTML = this.denied("Bank lines are not shown to your role");
      return;
    }
    body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Open bank lines</h2><p class="card-sub">Imported on a payment run; confirm a payment or mark the line not ours</p></div></div><div id="bankBox">${UI.loadingState(4, "Loading open bank lines…")}</div></section><div id="bankAction"></div>`;
    await this.loadBank();
  },

  async loadBank() {
    const box = document.getElementById("bankBox");
    if (!box) return;
    try {
      const rows = await API.getJSON("/api/reconciliation/bank-lines");
      this.bankRows = rows;
      box.innerHTML = rows.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th></th><th>Date</th><th>Narration</th><th>Amount</th><th>Why open</th><th>Suggested payment</th></tr></thead><tbody>${rows.map((row) => `<tr><td><input type="radio" name="bankLine" value="${this.esc(row.id)}" aria-label="Select bank line ${this.esc(row.id)}"></td><td>${formatDate(row.value_date)}</td><td>${this.esc(row.narration || "")}<div class="cell-muted">${this.esc(row.utr || "")}</div></td><td>${formatCurrency(row.amount)}</td><td class="cell-muted">${this.esc(row.why || "")}</td><td>${row.suggestions.length ? row.suggestions.map(this.esc).join(", ") : "No waiting payment of this amount"}</td></tr>`).join("")}</tbody></table></div>` : UI.emptyState({ title: "Every imported bank line is matched", text: "A new unmatched line appears here after a payment-run statement is imported.", icon: "ti-checks", compact: true });
      box.querySelectorAll('input[name="bankLine"]').forEach((input) => input.addEventListener("change", () => this.bankAction(rows.find((row) => String(row.id) === input.value))));
      this.bankAction(null);
    } catch {
      box.innerHTML = this.error("Open bank lines could not load");
    }
  },

  bankAction(row) {
    const box = document.getElementById("bankAction");
    if (!box) return;
    if (!row || !Auth.can("payment.propose")) {
      box.innerHTML = UI.decisionBar({ note: row ? "Your role can read this line but cannot resolve it." : "Select an open bank line to confirm a payment or mark it not ours.", label: "Bank line action" });
      return;
    }
    const payments = row.suggestions.map((payment) => `<option value="${this.esc(payment)}">${this.esc(payment)}</option>`).join("");
    box.innerHTML = UI.decisionBar({
      note: `${formatCurrency(row.amount)} · ${this.esc(row.narration || "bank line")}`,
      fields: `<label class="field">Payment<select id="bankPayment"${payments ? "" : " disabled"}>${payments || `<option value="">No suggested payment</option>`}</select></label><label class="field">Reason when not ours<input id="bankReason" autocomplete="off"></label>`,
      actions: `<button type="button" class="btn btn-primary" id="bankConfirm"${payments ? "" : " disabled"}>Confirm payment</button><button type="button" class="btn" id="bankNotOurs">Not ours</button>`,
      label: `Action for bank line ${row.id}`,
    }) + `<div id="bankActionNote" class="field-error" role="alert"></div>`;
    document.getElementById("bankConfirm").addEventListener("click", async () => {
      const payment = document.getElementById("bankPayment").value;
      if (!payment) return;
      const result = await API.postJSON(`/api/reconciliation/bank-lines/${encodeURIComponent(row.id)}/confirm`, { payment });
      if (!result.ok) {
        this.note("bankActionNote", result.data.detail || "The payment was not confirmed.");
        return;
      }
      UI.toast("Bank line confirmed and the payment settled.", "success");
      this.loadBank();
    });
    document.getElementById("bankNotOurs").addEventListener("click", async () => {
      const reason = document.getElementById("bankReason").value.trim();
      if (!reason) {
        if (!document.getElementById("bankActionNote")) box.insertAdjacentHTML("beforeend", `<div id="bankActionNote" class="field-error" role="alert"></div>`);
        this.note("bankActionNote", "Say why this line is not a payment of ours.");
        return;
      }
      const result = await API.postJSON(`/api/reconciliation/bank-lines/${encodeURIComponent(row.id)}/not-ours`, { reason });
      if (!result.ok) {
        if (!document.getElementById("bankActionNote")) box.insertAdjacentHTML("beforeend", `<div id="bankActionNote" class="field-error" role="alert"></div>`);
        this.note("bankActionNote", result.data.detail || "The line was not marked not ours.");
        return;
      }
      UI.toast("Bank line marked not ours.", "success");
      this.loadBank();
    });
  },
};
