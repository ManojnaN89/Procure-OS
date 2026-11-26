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

  async render(container) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div><h1>Close</h1><p>Close what will not arrive, compare the 2B, keep price measures apart, and freeze the month</p></div>
      </div>
      <div class="tabs" id="closeTabs">${this.TABS.map(([key, label], index) => `<button type="button" class="tab${index === 0 ? " active" : ""}" data-tab="${key}">${label}</button>`).join("")}</div>
      <div id="closeBody">${UI.loadingState(4, "Loading close…")}</div>`;
    document.querySelectorAll("#closeTabs .tab").forEach((button) => {
      button.addEventListener("click", () => {
        document.querySelectorAll("#closeTabs .tab").forEach((tab) => tab.classList.toggle("active", tab === button));
        this.show(button.dataset.tab);
      });
    });
    this.show("orders");
  },

  show(tab) {
    const body = document.getElementById("closeBody");
    if (!body) return;
    ({ orders: () => this.orders(body), month: () => this.month(body), gst: () => this.gst(body), prices: () => this.prices(body) }[tab])();
  },

  note(id, text) {
    const box = document.getElementById(id);
    if (box) box.textContent = text;
  },

  money(value) {
    return value == null ? "—" : formatCurrency(value);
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
    body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Order closure</h2><p class="card-sub">Select an order to see supply, money and any balance still to close</p></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th></th><th>Order</th><th>Supplier</th><th>Amount</th><th>Status</th></tr></thead>
      <tbody>${closable.map((row) => `<tr><td><input type="radio" name="closeOrder" value="${this.esc(row.id)}" aria-label="Review ${this.esc(row.id)}"></td>
        <td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(row.id)}">${this.esc(row.id)}</a></td><td>${this.esc(row.supplier)}</td><td>${formatCurrency(row.total || row.amount)}</td><td>${statusBadge(row.status)}</td></tr>`).join("")}</tbody></table></div></section>
      <div id="closureDetail"></div><div id="closureAction"></div>`;
    body.querySelectorAll('input[name="closeOrder"]').forEach((input) => {
      input.addEventListener("change", () => this.openClosure(input.value));
    });
    this.closureAction(null, null, null);
  },

  async openClosure(no) {
    const detail = document.getElementById("closureDetail");
    const action = document.getElementById("closureAction");
    if (!detail || !action) return;
    detail.innerHTML = `<section class="card"><div class="card-body">${UI.loadingState(4, "Loading the order closure…")}</div></section>`;
    action.innerHTML = "";
    let order;
    let controls;
    try {
      [order, controls] = await Promise.all([
        API.getJSON(`/api/purchase-orders/${encodeURIComponent(no)}`),
        API.getJSON(`/api/purchase-orders/${encodeURIComponent(no)}/controls`),
      ]);
    } catch {
      detail.innerHTML = UI.errorState({ title: "This order could not load", text: "Reload the page to try again." });
      return;
    }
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
      { name: "Supply complete", meta: closure.supply_done ? formatDate(closure.supply_done_on) : "still open", state: closure.supply_done ? "done" : "waiting", current: !closure.supply_done },
      { name: "Money settled", meta: closure.settled ? "settled" : closure.blockers && closure.blockers.length ? `${plural(closure.blockers.length, "blocker")}` : "waiting", state: closure.settled ? "done" : "waiting", current: closure.supply_done && !closure.settled },
      { name: "Order closed", meta: order.status === "closed" ? formatDate(order.updated_at || order.sent_at) : "not closed", state: order.status === "closed" ? "done" : "todo" },
    ];
    const blockers = closure.blockers && closure.blockers.length
      ? `<section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">What keeps the money open</h2></div></div><div class="card-body"><ul>${closure.blockers.map((row) => `<li>${this.esc(row.words || row.code)}</li>`).join("")}</ul></div></section>`
      : "";
    const history = closure.short_closes && closure.short_closes.length
      ? `<section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Short-close history</h2></div></div><div class="table-wrap"><table class="data-table"><thead><tr><th>Asked</th><th>Lines</th><th>Value</th><th>Risk</th><th>Approver</th><th>Status</th><th>Reason</th></tr></thead><tbody>${closure.short_closes.map((row) => `<tr><td>${formatDate(row.asked_at)}</td><td>${this.esc(Array.isArray(row.lines) ? row.lines.map((line) => line.line).join(", ") : row.lines)}</td><td>${formatCurrency(row.value)}</td><td>${this.esc(row.risk)}</td><td>${this.esc(row.approver || "—")}</td><td>${statusBadge(row.status)}</td><td>${this.esc(row.reason)}</td></tr>`).join("")}</tbody></table></div></section>`
      : "";
    return `${UI.stageStrip({ stages, note: closure.settled ? "Supply is complete and the API reports the money settled." : "The order closes only when both supply and money are complete.", label: `Two-track closure for ${order.id}` })}
      <section class="card"><div class="card-head"><div><h2 class="card-title"><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(order.id)}">${this.esc(order.id)}</a> · ${this.esc(order.supplier)}</h2><p class="card-sub">${formatCurrency(order.total)} · ${this.esc(order.status.replace(/_/g, " "))}</p></div></div>
        <div class="table-wrap"><table class="data-table"><thead><tr><th>Line</th><th>Item</th><th>Ordered</th><th>Received</th><th>Line status</th><th></th></tr></thead><tbody>${order.lines.map((line) => `<tr><td>${this.esc(line.line_no)}</td><td>${this.esc(line.name)}<div class="cell-muted doc-no">${this.esc(line.item_code || "")}</div></td><td>${this.esc(formatQty(line.qty))} ${this.esc(line.uom)}</td><td>${this.esc(formatQty(line.received_qty))}</td><td>${statusBadge(line.status)}</td><td>${this.closureControls && this.closureControls.can_close_balance && ["open", "part_received", "short_closed"].includes(line.status) ? `<label class="field-label"><input type="checkbox" class="close-line" value="${this.esc(line.line_no)}"> Close balance</label>` : ""}</td></tr>`).join("")}</tbody></table></div></section>${blockers}${history}`;
  },

  async previewClosure(order, selected) {
    const action = document.getElementById("closureAction");
    if (!action) return;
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
        note: `Value ${formatCurrency(preview.value)} · rule ${this.esc(preview.rule.code)} version ${this.esc(preview.rule.version)}${preview.approver ? ` · ${this.esc(preview.approver)} decides` : ""}`,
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
        UI.toast(`Short-close proposed for ${this.esc(result.data.approver)}.`, "success");
      } else {
        UI.toast("Balance closed. The API will close the order when supply and money are both complete.", "success");
      }
      this.openClosure(order.id);
    });
  },

  // ---------------------------------------------------------------- month-end close

  currentFy() {
    const now = new Date();
    const year = now.getMonth() >= 3 ? now.getFullYear() : now.getFullYear() - 1;
    return `${year}-${String((year + 1) % 100).padStart(2, "0")}`;
  },

  async month(body) {
    if (!Auth.can("payment.view")) {
      body.innerHTML = UI.emptyState({ title: "Month-end close is not shown to your role", text: "Finance and close roles can read the periods.", icon: "ti-lock" });
      return;
    }
    body.innerHTML = `<section class="card" style="margin-bottom:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Financial year</h2><p class="card-sub">Choose the year whose months you want to review</p></div></div>
      <div class="card-body">${UI.decisionBar({ fields: `<label class="field">Financial year<input id="closeFy" value="${this.currentFy()}" autocomplete="off"></label>`, actions: `<button type="button" class="btn btn-primary" id="closeLoad">Show the months</button>`, label: "Load close periods" })}</div></section>
      <div id="closeMonths">${UI.loadingState(4, "Loading the close periods…")}</div><div id="closePreview"></div>`;
    document.getElementById("closeLoad").addEventListener("click", () => this.loadMonths());
    await this.loadMonths();
  },

  async loadMonths() {
    const box = document.getElementById("closeMonths");
    if (!box) return;
    const fy = document.getElementById("closeFy").value.trim();
    box.innerHTML = UI.loadingState(4, "Loading the close periods…");
    try {
      const payload = await API.getJSON(`/api/close/periods?fy=${encodeURIComponent(fy)}`);
      box.innerHTML = `<section class="card"><div class="table-wrap"><table class="data-table"><thead><tr><th>Month</th><th>State</th><th>Received not invoiced</th><th></th></tr></thead><tbody>${payload.periods.map((period) => `<tr><td>${this.esc(period.label)}<div class="cell-muted">${this.esc(period.period)}</div></td><td>${statusBadge(period.status)}</td><td>${period.grni_total ? formatCurrency(period.grni_total) : "—"}</td><td><button type="button" class="btn btn-sm" data-preview="${this.esc(period.period)}">Preview</button></td></tr>`).join("")}</tbody></table></div></section>`;
      box.querySelectorAll("[data-preview]").forEach((button) => button.addEventListener("click", () => this.previewMonth(button.dataset.preview)));
    } catch {
      box.innerHTML = UI.errorState({ title: "The close periods could not load", text: "Check the financial year and reload the page." });
    }
  },

  async previewMonth(period) {
    const box = document.getElementById("closePreview");
    if (!box) return;
    box.innerHTML = `<section class="card"><div class="card-body">${UI.loadingState(4, "Loading the month-end preview…")}</div></section>`;
    let preview;
    try {
      preview = await API.getJSON(`/api/close/periods/${encodeURIComponent(period)}`);
    } catch {
      box.innerHTML = UI.errorState({ title: "The month could not be read", text: "Reload the page to try again." });
      return;
    }
    this.monthPreview = preview;
    const warnings = preview.warnings || [];
    const blocking = preview.blocking || [];
    box.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">${this.esc(preview.label)}</h2><p class="card-sub">${statusBadge(preview.status)} · received not invoiced ${preview.grni_total ? formatCurrency(preview.grni_total) : "not frozen yet"}</p></div></div>
      <div class="card-body">
        ${blocking.length ? UI.callout("warning", "This month cannot be closed", `<ul>${blocking.map((row) => `<li>${this.esc(row)}</li>`).join("")}</ul>`) : ""}
        ${warnings.length ? UI.callout("info", "Warnings to read before closing", `<ul>${warnings.map((row) => `<li>${this.esc(row.words)}${row.amount ? ` (${formatCurrency(row.amount)})` : ""}</li>`).join("")}</ul>`) : ""}
        <p class="cell-muted">Closing records the price measures, freezes received-not-invoiced, stores the final export and locks the month.</p>
      </div>
      ${this.monthDecisionBar(preview)}
      <div id="monthGrni"></div><div id="monthNote" class="card-body field-error" role="alert"></div></section>`;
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
    if (mayClose) actions.push(`<button type="button" class="btn btn-primary" id="monthCloseGo">Close the month</button>`);
    if (!actions.length) return "";
    return UI.decisionBar({
      note: preview.status === "closed" ? `Closed by ${this.esc(preview.closed_by || "a close role")} on ${formatDate(preview.closed_at)}.` : "The close is final. Read the warnings before confirming.",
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
    const result = await API.postJSON(`/api/close/periods/${encodeURIComponent(period)}/close`, { reason });
    button.disabled = false;
    if (!result.ok) {
      this.note("monthNote", result.data.detail || "The month was not closed.");
      return;
    }
    UI.toast("Month closed and the final export stored.", "success");
    this.previewMonth(period);
    this.loadMonths();
  },

  async loadGrni(period) {
    const box = document.getElementById("monthGrni");
    if (!box) return;
    try {
      const payload = await API.getJSON(`/api/close/periods/${encodeURIComponent(period)}/grni`);
      box.innerHTML = `<div class="card-head"><div><h2 class="card-title">Frozen received not invoiced</h2><p class="card-sub">${formatCurrency(payload.total)}</p></div></div><div class="table-wrap"><table class="data-table"><thead><tr><th>Order line</th><th>Item</th><th>Not invoiced</th><th>GL account</th></tr></thead><tbody>${payload.lines.map((line) => `<tr><td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(line.po_no)}">${this.esc(line.po_no)}</a> / ${this.esc(line.line_no)}</td><td>${this.esc(line.item_code)}</td><td>${formatCurrency(line.value)}</td><td>${this.esc(line.gl_code)}</td></tr>`).join("")}</tbody></table></div>`;
    } catch {
      box.innerHTML = UI.errorState({ title: "The frozen GRNI could not load", text: "Reload the page to try again." });
    }
  },

  async downloadExport(period, kind) {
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
  },

  // ---------------------------------------------------------------- GSTR-2B

  async gst(body) {
    if (!Auth.can("invoice.view")) {
      body.innerHTML = UI.emptyState({ title: "GSTR-2B is not shown to your role", text: "AP and finance roles can compare the portal file with the books.", icon: "ti-lock" });
      return;
    }
    body.innerHTML = `<section class="card" style="margin-bottom:var(--space-3);"><div class="card-head"><div><h2 class="card-title">GSTR-2B check</h2><p class="card-sub">Upload the portal JSON or the CSV template. The API compares exact amounts and holds no invoice.</p></div></div>
      <div class="card-body">${Auth.can("gst.reconcile") ? UI.decisionBar({
        note: "One file is one comparison. A repeated file returns the result already kept.",
        fields: `<label class="field">GSTR-2B file<input id="gstFile" type="file" accept=".json,.csv"></label>`,
        actions: `<button type="button" class="btn" id="gstTemplate">CSV template</button><button type="button" class="btn btn-primary" id="gstGo">Upload and compare</button>`,
        label: "GSTR-2B upload",
      }) : `<p class="cell-muted">Your role can read comparisons but cannot upload a portal file.</p>`}</div><div id="gstNote" class="card-body field-error" role="alert"></div></section>
      <div id="gstList"></div><div id="gstResult"></div>`;
    document.getElementById("gstTemplate")?.addEventListener("click", () => this.downloadGstTemplate());
    document.getElementById("gstGo")?.addEventListener("click", () => this.uploadGst());
    await this.loadGst();
  },

  async downloadGstTemplate() {
    const response = await Auth.fetch(`${API.base}/api/gst/gstr2b/template`);
    if (!response.ok) return;
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = "gstr2b.csv";
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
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
    const response = await Auth.fetch(`${API.base}/api/gst/gstr2b`, { method: "POST", body: form });
    const data = await response.json().catch(() => ({}));
    button.disabled = false;
    if (!response.ok) {
      this.note("gstNote", data.detail || "The file was not read.");
      return;
    }
    this.note("gstNote", data.already_imported ? "This file was imported before; showing the stored result." : "Comparison stored.");
    this.showGst(data);
    this.loadGst();
  },

  async loadGst() {
    const box = document.getElementById("gstList");
    if (!box) return;
    try {
      const rows = await API.getJSON("/api/gst/gstr2b");
      box.innerHTML = rows.length ? `<section class="card"><div class="card-head"><div><h2 class="card-title">Comparisons kept</h2></div></div><div class="table-wrap"><table class="data-table"><thead><tr><th>Period</th><th>GSTIN</th><th>Documents</th><th>Outcomes</th><th></th></tr></thead><tbody>${rows.map((row) => `<tr><td>${this.esc(row.period)}</td><td class="doc-no">${this.esc(row.gstin)}</td><td>${this.esc(row.documents)}</td><td>${Object.entries(row.outcomes || {}).map(([key, count]) => `${this.esc(key.replace(/_/g, " "))} ${this.esc(count)}`).join(", ")}</td><td><button type="button" class="btn btn-sm" data-gst="${this.esc(row.id)}">Open</button></td></tr>`).join("")}</tbody></table></div></section>`
        : UI.emptyState({ title: "No GSTR-2B has been compared yet", icon: "ti-file-invoice", compact: true });
      box.querySelectorAll("[data-gst]").forEach((button) => button.addEventListener("click", async () => this.showGst(await API.getJSON(`/api/gst/gstr2b/${button.dataset.gst}`))));
    } catch {
      box.innerHTML = UI.errorState({ title: "GSTR-2B comparisons could not load", text: "Reload the page to try again." });
    }
  },

  showGst(data) {
    const box = document.getElementById("gstResult");
    if (!box || !data.results) return;
    box.innerHTML = `<section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">${this.esc(data.period)} · ${this.esc(data.gstin)}</h2><p class="card-sub">Portal figures beside ours; differences never hold an invoice</p></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th>Outcome</th><th>Document</th><th>Supplier GSTIN</th><th>Ours</th><th>2B taxable</th><th>Differences</th></tr></thead><tbody>${data.results.map((row) => `<tr><td>${statusBadge(row.outcome)}</td><td>${this.esc(row.doc_no)}<div class="cell-muted">${this.esc(row.doc_type)} · ${formatDate(row.doc_date)}</div></td><td class="doc-no">${this.esc(row.supplier_gstin)}</td><td>${this.esc(row.our_invoice_no || "—")}</td><td>${formatCurrency(row.taxable)}</td><td>${(row.differences || []).map((difference) => this.esc(difference)).join("; ")}${row.reason ? `<div class="cell-muted">${this.esc(row.reason)}</div>` : ""}</td></tr>`).join("")}</tbody></table></div></section>`;
  },

  // ---------------------------------------------------------------- price measures

  async prices(body) {
    if (!Auth.can("price.view")) {
      body.innerHTML = UI.emptyState({ title: "Price measures are not shown to your role", text: "Buying and close roles can read each measure separately.", icon: "ti-lock" });
      return;
    }
    body.innerHTML = `<section class="card" style="margin-bottom:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Price variance and savings</h2><p class="card-sub">Each measure keeps its own reference and total. They are never added together.</p></div></div>
      <div class="card-body">${UI.decisionBar({
        fields: `<label class="field">From<input id="measureFrom" type="date"></label><label class="field">To<input id="measureTo" type="date"></label><label class="field">Item code<input id="measureItem" autocomplete="off"></label><label class="field">Supplier code<input id="measureSupplier" autocomplete="off"></label>`,
        actions: `<button type="button" class="btn btn-primary" id="measureLoad">Show measures</button>`,
        label: "Filter price measures",
      })}</div></section>
      <div id="measureSummary"></div><div id="measureTabs"></div><div id="measureBody"></div>
      <section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Standard price versions</h2><p class="card-sub">A new price is a proposal for a second person</p></div></div><div class="card-body">
        ${Auth.can("price.standard") ? UI.decisionBar({
          fields: `<label class="field">Item code<input id="stdItem" autocomplete="off"></label><label class="field">Price<input id="stdPrice" inputmode="decimal"></label><label class="field">Effective from<input id="stdFrom" type="date"></label><label class="field">Reason<input id="stdReason" autocomplete="off"></label>`,
          actions: `<button type="button" class="btn btn-primary" id="stdGo">Propose a new price</button>`,
          label: "Propose a standard price",
        }) : `<p class="cell-muted">Your role can read standard prices but cannot propose a new one.</p>`}
        <div id="stdNote" class="field-error" role="alert"></div><div id="stdVersions"></div></div></section>`;
    document.getElementById("measureLoad").addEventListener("click", () => this.loadMeasures());
    document.getElementById("stdGo")?.addEventListener("click", () => this.proposeStandard());
    document.getElementById("stdItem")?.addEventListener("change", () => this.loadVersions(document.getElementById("stdItem").value.trim()));
    await this.loadMeasures();
  },

  async loadMeasures() {
    const summary = document.getElementById("measureSummary");
    const tabs = document.getElementById("measureTabs");
    const body = document.getElementById("measureBody");
    if (!summary || !tabs || !body) return;
    summary.innerHTML = UI.loadingState(3, "Loading price measures…");
    tabs.innerHTML = "";
    body.innerHTML = "";
    const query = new URLSearchParams();
    const from = document.getElementById("measureFrom").value;
    const to = document.getElementById("measureTo").value;
    const item = document.getElementById("measureItem").value.trim();
    const supplier = document.getElementById("measureSupplier").value.trim();
    if (from) query.set("from", from);
    if (to) query.set("to", to);
    if (item) query.set("item", item);
    if (supplier) query.set("supplier", supplier);
    try {
      const payload = await API.getJSON(`/api/prices/measures${query.toString() ? `?${query}` : ""}`);
      this.measures = payload;
      const entries = Object.entries(payload);
      summary.innerHTML = `<div class="card-grid">${entries.map(([key, value]) => UI.kpi({ label: value.label, value: formatCurrency(value.total), sub: plural(value.rows.length, "line") })).join("")}</div>`;
      tabs.innerHTML = entries.map(([key, value], index) => `<button type="button" class="tab${index === 0 ? " active" : ""}" data-measure="${this.esc(key)}">${this.esc(value.label)}</button>`).join("");
      tabs.querySelectorAll("[data-measure]").forEach((button) => button.addEventListener("click", () => {
        tabs.querySelectorAll(".tab").forEach((tab) => tab.classList.toggle("active", tab === button));
        this.showMeasure(button.dataset.measure);
      }));
      if (entries.length) this.showMeasure(entries[0][0]);
    } catch {
      summary.innerHTML = UI.errorState({ title: "Price measures could not load", text: "Reload the page to try again." });
    }
  },

  showMeasure(key) {
    const box = document.getElementById("measureBody");
    const measure = this.measures && this.measures[key];
    if (!box || !measure) return;
    box.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">${this.esc(measure.label)}</h2><p class="card-sub">${formatCurrency(measure.total)}</p></div></div><div class="table-wrap"><table class="data-table"><thead><tr><th>Date</th><th>Item</th><th>Supplier</th><th>Order</th><th>Quantity</th><th>Unit price</th><th>Reference price</th><th>Reference</th><th>Amount</th></tr></thead><tbody>${measure.rows.map((row) => `<tr><td>${formatDate(row.on_date)}</td><td>${this.esc(row.item_code || "—")}</td><td>${this.esc(row.supplier_code || "—")}</td><td>${row.po_no ? `<a class="doc-no" href="#/purchase-orders/${encodeURIComponent(row.po_no)}">${this.esc(row.po_no)}</a>` : "—"}</td><td>${this.esc(formatQty(row.qty))}</td><td>${this.money(row.unit_price)}</td><td>${this.money(row.reference_price)}</td><td>${this.esc(row.reference)}${row.basis ? `<div class="cell-muted">${this.esc(row.basis)}</div>` : ""}</td><td>${formatCurrency(row.amount)}</td></tr>`).join("")}</tbody></table></div></section>`;
  },

  async proposeStandard() {
    const item = document.getElementById("stdItem").value.trim();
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
    this.note("stdNote", `Proposed as ${result.data.proposal_id}; another holder of price.standard decides it.`);
    this.loadVersions(item);
  },

  async loadVersions(item) {
    const box = document.getElementById("stdVersions");
    if (!box || !item) return;
    try {
      const rows = await API.getJSON(`/api/prices/standard?item=${encodeURIComponent(item)}`);
      box.innerHTML = `<div class="table-wrap" style="margin-top:var(--space-3);"><table class="data-table"><thead><tr><th>Version</th><th>Price</th><th>From</th><th>To</th><th>Status</th></tr></thead><tbody>${rows.map((row) => `<tr><td>${this.esc(row.version)}</td><td>${formatCurrency(row.price)}</td><td>${formatDate(row.effective_from)}</td><td>${row.effective_to ? formatDate(row.effective_to) : "—"}</td><td>${statusBadge(row.status)}</td></tr>`).join("")}</tbody></table></div>`;
    } catch {
      box.innerHTML = UI.errorState({ title: "Standard price versions could not load", text: "Check the item code and try again." });
    }
  },
};
