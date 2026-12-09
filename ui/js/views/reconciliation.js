/**
 * Reconciliation: order trace, received-not-invoiced, MSME deadlines, supplier statements and open bank lines.
 *
 * A13a kit: tabs, cards, pills, tables, KPIs and one decision bar for the active workflow. Every amount, quantity,
 * deadline, outcome and suggestion comes from the API.
 */
const TracePanel = {
  /** Draws the trace and hands it back, so a page can read the same rows (an order shows its invoices from here). */
  async mount(element, no, { filters = false } = {}) {
    if (!element) return null;
    element.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Order Trace</h2><p class="card-sub">Loading ${UI.documentNumber(no)}…</p></div></div></section>`;
    let trace;
    try {
      trace = await TrackView.load(no);
    } catch {
      element.innerHTML = `<section class="card"><div class="card-body">${UI.errorState({ title: "The trace could not load", text: `No accessible document has the number ${no}.` })}</div></section>`;
      return null;
    }
    const groupOf = (stage) => ["invoice", "payment", "payment_run"].includes(stage) ? "money" : "supply";
    const rows = trace.stages.flatMap((stage) => {
      const group = groupOf(stage.stage);
      return TrackView.stageRows(stage).map((cells) => `<tr data-filter-row data-filter-value="${group}">
        ${cells.map((cell) => `<td>${cell}</td>`).join("")}</tr>`);
    }).join("");
    const size = (stage) => stage.items.length + Number(!!stage.restricted);
    const total = trace.stages.reduce((count, stage) => count + size(stage), 0);
    const supply = trace.stages.filter((stage) => groupOf(stage.stage) === "supply").reduce((count, stage) => count + size(stage), 0);
    const filterBar = filters ? `${ReconciliationView.tiles([
      { label: "All stages", value: total, filter: "all", active: true },
      { label: "Supply", value: supply, filter: "supply" },
      { label: "Money", value: total - supply, filter: "money" },
    ], "Filter the trace")}${ReconciliationView.filterStatus(total, total)}` : "";
    element.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Order trace · ${UI.documentNumber(trace.document)}</h2></div>
      <div class="card-actions">${TrackView.link(trace.document)}</div></div>
      ${filterBar ? `<div class="card-body">${filterBar}</div>` : ""}
      ${total ? `<div class="table-wrap" data-filter-table><table class="data-table"><thead><tr><th>Step</th><th>Document</th><th>Date</th><th>Status</th><th>Quantity</th><th>Amount</th><th>Who</th></tr></thead>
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
    ["grni", "Received not invoiced", "grni"],
    ["statements", "Supplier statements", "supplier-statements"],
    ["bank", "Bank lines", "bank"],
    ["msme", "Small suppliers (MSME)", "msme"],
    ["trace", "Order trace", "trace"],
  ],


  tiles(items, label = "Filter this list") {
    return UI.filterChips({ label, items: items.map(({ filter, label, value, sub, active }) => ({
      key: filter, label, description: sub, count: value, active,
    })) });
  },

  filterStatus(shown, total) {
    if (!total) return "";
    const text = shown === total ? plural(total, "row") : `${plural(shown, "row")} shown · ${total} total`;
    return `<p class="cell-muted" data-filter-status style="margin:var(--space-2) 0 0;">${this.esc(text)}.</p>`;
  },

  /** Rows opt in with data-filter-row and one or more pipe-separated data-filter-value groups. */
  wireFilters(root, filter = "all") {
    if (!root) return;
    UI.bindFilterChips(root, (key) => this.applyFilter(root, key));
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
    root.querySelectorAll("[data-filter-key]").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.filterKey === filter));
    });
    root.querySelectorAll("[data-filter-table]").forEach((table) => { table.hidden = shown === 0; });
    root.querySelectorAll("[data-filter-empty]").forEach((empty) => { empty.hidden = shown > 0; });
    const status = root.querySelector("[data-filter-status]");
    if (status) status.textContent = counted.length ? `${countedShown === counted.length ? plural(counted.length, "row") : `${plural(countedShown, "row")} shown · ${counted.length} total`}.` : "";
  },

  supplierName(name, code) {
    if (name && name !== code && !/^SUP[-_][\w-]+$/i.test(name)) return name;
    const row = (this.vendors || []).find((vendor) => (vendor.code || vendor.id) === (code || name));
    return row?.name || row?.legal_name || "Supplier";
  },

  supplierOptions(selected = "", all = "All suppliers") {
    const rows = (this.vendors || []).filter((row) => !row.status || row.status === "active");
    const options = rows.map((row) => {
      const code = row.code || row.id;
      return `<option value="${this.esc(code)}"${String(code) === String(selected) ? " selected" : ""}>${this.esc(this.supplierName(row.name, code))}</option>`;
    }).join("");
    return `<option value=""${selected ? "" : " selected"}>${this.esc(all)}</option>${options}`;
  },

  async loadVendors() {
    if (this.vendors) return this.vendors;
    if (!this.vendorRead) {
      this.vendorRead = API.getJSON("/api/vendors")
        .then((rows) => { this.vendors = rows; return rows; })
        .catch(() => [])
        .finally(() => { this.vendorRead = null; });
    }
    return this.vendorRead;
  },

  // ---------------------------------------------------------------- the page: four checks, one tab each

  CHECKS: [
    ["statements", "Supplier statements"], ["gst", "GST credit check"],
    ["goods", "Goods received, no invoice"], ["bank", "Bank reconciliation"],
  ],
  // the old sub-paths and the check each now shows
  ALIASES: {
    statements: "statements", "supplier-statements": "statements", gst: "gst", gstr2b: "gst", goods: "goods", grni: "goods",
    bank: "bank", msme: "msme", trace: "trace",
  },

  href(view, extra = {}) {
    return `#/reconciliation?${new URLSearchParams({ view, ...extra })}`;
  },

  canSee(key) {
    if (key === "bank") return Auth.can("payment.view", "payment.propose", "payment.record");
    return Auth.can("invoice.view", "payment.view");
  },

  async render(container, { workSection, id, no, view, statement, gst } = {}) {
    const asked = this.ALIASES[view] || this.ALIASES[id];
    if (["msme", "trace"].includes(asked) || (!view && !asked && ["msme", "trace"].includes(workSection))) {
      return this.renderOld(container, { workSection: asked || workSection, id: undefined, no: no || (asked === "trace" && id !== "trace" ? id : undefined) });
    }
    const turn = Router.turn;
    const visible = this.CHECKS.filter(([key]) => this.canSee(key));
    if (!visible.length) { container.innerHTML = UI.noAccess({ what: "reconciliation" }); return; }
    const active = visible.some(([key]) => key === asked) ? asked : visible[0][0];
    container.innerHTML = `${UI.pageHeader({ title: "Reconciliation", fixed: true, actions: '<div class="page-actions" data-rec-actions data-close-actions></div>' })}
      <div class="cell-muted" data-rec-strip role="status"></div><div id="recTabs"></div>
      <div id="recBody">${UI.loadingState(4, "Loading reconciliation")}</div>`;
    const read = (path, fallback) => API.getJSON(path).catch(() => fallback);
    const [counts, status, imports] = await Promise.all([
      read("/api/reconciliation/counts", {}), read("/api/reconciliation/status", null),
      Auth.can("invoice.view") ? read("/api/gst/gstr2b", []) : [],
    ]);
    if (!container.isConnected || turn !== Router.turn) return;
    const differing = imports.filter((row) => Number(row.documents) > Number((row.outcomes || {}).matched || 0)).length;
    const numbers = { statements: counts.statements, gst: differing, goods: counts.grni, bank: counts.bank };
    const strip = container.querySelector("[data-rec-strip]");
    if (status) {
      strip.textContent = `${UI.month(status.period)} · ${status.done} of ${status.total} reconciled`;
      strip.title = status.checks.map((check) => `${check.label}: ${check.done ? "done" : "open"}`).join(", ");
    }
    const tabs = container.querySelector("#recTabs");
    const open = (key) => {
      tabs.innerHTML = UI.filterChips({ label: "Reconciliation checks", items: visible.map(([name, label]) =>
        ({ key: name, label, count: numbers[name] ?? null, active: name === key })) });
      UI.bindFilterChips(tabs, (next) => {
        Router.rememberFilters({ view: next, statement: null, gst: null });
        open(next);
      });
      container.querySelector("[data-rec-actions]").innerHTML = "";
      const body = container.querySelector("#recBody");
      body.innerHTML = "";
      void ({ statements: () => this.statements(body, statement), gst: () => CloseView.gst(body, gst),
        goods: () => this.grni(body), bank: () => this.bank(body) }[key])();
    };
    open(active);
  },

  /** The two pages the four checks do not cover (small suppliers' deadlines, tracing one document). */
  async renderOld(container, { workSection, id, no } = {}) {
    const active = workSection || "grni";
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div><h1>${this.TABS.find(([key]) => key === active)?.[1] || "Reconciliation"}</h1></div>
        <div class="page-actions" data-rec-actions></div>
      </div>
      <div id="recBody">${UI.loadingState(4, "Loading reconciliation…")}</div>`;
    await this.show(active, id ? decodeURIComponent(id) : no);
  },

  async overview(container) {
    const books = Auth.can("invoice.view", "payment.view");
    const tabs = this.TABS.filter(([key]) => key === "bank" ? Auth.can("payment.view", "payment.propose")
      : key === "trace" ? Auth.can("track.view") : books);
    container.innerHTML = UI.pageHeader({ title: "Reconciliation", fixed: true }) + '<div id="recTabs"></div>';
    const host = container.querySelector("#recTabs");
    if (!tabs.length) {
      host.innerHTML = UI.noAccess({ what: "reconciliation" });
      return;
    }
    const draw = (counts) => {
      host.innerHTML = UI.kpiRow(tabs.map(([key, label, path]) => ({
        label, value: counts[key] ?? (key === "trace" ? "Trace" : "Open"), href: "#/reconciliation/" + path,
      })), "Reconciliation jobs");
    };
    draw({});
    if (!books) return;
    try {
      const counts = await API.getJSON("/api/reconciliation/counts");
      if (host.isConnected) draw(counts);
    } catch { /* Keep all available routes when counts cannot load. */ }
  },

  show(tab, number) {
    const body = document.getElementById("recBody");
    if (!body) return;
    return ({ trace: () => this.trace(body, number), grni: () => this.grni(body), msme: () => this.msme(body), statements: () => this.statements(body, number), bank: () => this.bank(body) }[tab])();
  },

  /** The line in place of a list the role may not read; the tab and its cards stay. */
  withheld(headline) {
    return `<p class="cell-muted">${this.esc(headline)}</p>`;
  },

  error(title, error = null, what = "this") {
    if (error && error.status === 403) return UI.noAccess({ what });
    return UI.errorState({ title, text: error && error.slow ? "The server did not answer in time. Press the button above to try again." : (error && error.detail) || "Reload the page to try again." });
  },
  /** A read that gives up after 20 seconds, so a page never waits for ever. */
  patient(request) {
    return Promise.race([request, new Promise((_, reject) => setTimeout(() => reject(Object.assign(new Error("slow"), { slow: true })), 20000))]);
  },

  trace(body, number = "") {
    body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Trace One Document</h2></div></div>
      <div class="card-body">${UI.decisionBar({
        fields: `<label class="field">Document number<input id="traceNo" class="doc-no" autocomplete="off"></label>`,
        actions: UI.formActions({ primary: '<button type="button" class="btn btn-primary" id="traceGo">Trace document</button>' }),
        label: "Trace a document",
      })}
      <div id="traceRecent" class="u-mt-2" aria-label="Recent orders"></div></div></section><div id="traceBox"></div>`;
    const input = document.getElementById("traceNo");
    const go = () => {
      const no = input.value.trim();
      if (no) {
        UI.fieldError(input);
        TracePanel.mount(document.getElementById("traceBox"), no, { filters: true });
      } else {
        UI.fieldError(input, "Enter a document number.");
        input.focus();
      }
    };
    document.getElementById("traceGo").addEventListener("click", go);
    input.addEventListener("keydown", (event) => { if (event.key === "Enter") go(); });
    if (number) {
      input.value = number;
      go();
    }
    this.recentOrders(go);
  },

  /** The latest orders as buttons, from the register itself; a role that may not read orders sees no buttons. */
  async recentOrders(go) {
    let orders;
    try { orders = await API.getJSON("/api/purchase-orders"); } catch { return; }
    const box = document.getElementById("traceRecent");
    if (!box || !Array.isArray(orders) || !orders.length) return;
    box.innerHTML = `<span class="cell-muted u-text-sm">Recent orders</span> ${orders.slice(0, 5).map((order) => `<button type="button" class="chip" data-no="${this.esc(order.id)}">${UI.documentNumber(order.id)} · ${this.esc(order.supplier || "")}</button>`).join(" ")}`;
    box.querySelectorAll("[data-no]").forEach((chip) => chip.addEventListener("click", () => {
      document.getElementById("traceNo").value = chip.dataset.no;
      go();
    }));
  },

  async grni(body) {
    // The card stays for every role; the position needs invoice.view or payment.view.
    if (!Auth.can("invoice.view", "payment.view")) {
      body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Received Not Invoiced</h2></div></div>
        <div class="card-body">${this.withheld("Received not invoiced is not shown to your role.")}</div></section>`;
      return;
    }
    body.innerHTML = `<form id="grniFilters" class="filter-bar suite-filter-fields u-mb-3">
      ${FinanceDisplay.dateField({ label: "As of", id: "grniDate", name: "as_of", value: businessToday() })}
      ${UI.filterSelect({ label: "Supplier", name: "supplier", options: [["", "All suppliers"]], value: "" })}
      </form><div id="grniBox"></div>`;
    const form = body.querySelector("#grniFilters");
    UI.bindFilters(form, {
      panel: body.querySelector("#grniBox"),
      read: () => {
        const field = form.elements.as_of;
        const as_of = UI.filterDate(field.value);
        UI.fieldError(field, as_of ? "" : "Use a date like 1 Dec 2026.");
        if (as_of) field.value = UI.filterDateText(as_of);
        return as_of ? { as_of, supplier: form.elements.supplier.value } : null;
      },
      onChange: (_, { isCurrent }) => this.loadGrni(isCurrent),
    });
    // the supplier list fills in when it arrives; the position does not wait for it
    this.loadVendors().then(() => {
      const select = form.elements.supplier;
      if (form.isConnected && select.options.length <= 1) select.innerHTML = this.supplierOptions();
    });
    await this.loadGrni();
  },

  grniKinds(line) {
    const kinds = [];
    if (Number(line.not_invoiced)) kinds.push("not_invoiced");
    if (Number(line.not_received)) kinds.push("not_received");
    return kinds;
  },

  async loadGrni(isCurrent = () => true) {
    const box = document.getElementById("grniBox");
    if (!box) return;
    if (!box.firstElementChild) box.innerHTML = UI.loadingState(4, "Loading the receipt and invoice position…");
    const query = new URLSearchParams({ as_of: UI.filterDate(document.getElementById("grniDate").value) });
    const supplier = document.getElementById("grniFilters").elements.supplier.value.trim();
    if (supplier) query.set("supplier", supplier);
    try {
      const [data] = await Promise.all([
        this.patient(API.getJSON(`/api/reconciliation/received-not-invoiced?${query}`)),
        this.loadVendors(),
      ]);
      if (!box.isConnected || !isCurrent()) return;
      this.grniData = data;  // not `this.grni`: that name is the tab's draw method
      const lines = data.lines || [];
      const amounts = [["not_invoiced", "Received, not invoiced"], ["not_received", "Invoiced, not received"]];
      const count = (key) => lines.filter((line) => this.grniKinds(line).includes(key)).length;
      box.innerHTML = UI.kpiStrip([
        { label: "Order lines", value: lines.length, sub: UI.date(data.as_of) },
        ...amounts.map(([key, label]) => ({ label, value: UI.compactMoney(data[key]), title: UI.money(data[key], true), sub: plural(count(key), "line") })),
      ], "Receipt and invoice position") + UI.filterChips({
        label: "Filter order lines",
        items: [{ key: "all", label: "All", active: true }, ...amounts.map(([key, label]) => ({ key, label }))],
      }) + '<div class="u-stack" data-grni-tables></div><div data-grni-preview></div>';
      const host = box.querySelector("[data-grni-tables]");
      const cols = amounts.map(([key, label]) => ({ key, label, numeric: true }));
      const cells = (row) => Object.fromEntries(amounts.map(([key]) => [key, UI.compactMoneySpan(row[key])]));
      const draw = (filter) => {
        const shown = lines.filter((line) => filter === "all" || this.grniKinds(line).includes(filter));
        const visibleSuppliers = new Set(shown.map((line) => line.supplier_code));
        host.innerHTML = UI.card({ title: "By supplier", body: `<div data-grni-suppliers>${UI.dataTable({
          label: "GRNI by supplier", minWidth: 650, empty: "No supplier balances",
          columns: [{ key: "supplier", label: "Supplier" }, { key: "lines", label: "Lines", numeric: true }, ...cols],
          rows: (data.suppliers || []).filter((row) => filter === "all" || visibleSuppliers.has(row.supplier_code)).map((row) => ({
            key: row.supplier_code, values: row,
            cells: { supplier: UI.tableText(this.supplierName(row.supplier, row.supplier_code)),
              lines: this.esc(row.lines), ...cells(row) },
          })),
        })}</div>` }) + UI.card({ title: "Order lines", body: `<div data-grni-lines>${UI.dataTable({
          label: "Receipt and invoice balances by order line", minWidth: 950, open: true, empty: "No order lines in this view",
          columns: [{ key: "item", label: "Item and supplier" }, { key: "order", label: "Order line", width: 178 },
            { key: "age", label: "Days", numeric: true, width: 84 }, { key: "since", label: "Since", width: 105 },
            { key: "received", label: "Received", numeric: true }, { key: "invoiced", label: "Invoiced", numeric: true },
            ...cols],
          rows: shown.map((line, index) => ({
            key: index, values: { ...line, received: line.received_qty, invoiced: line.invoiced_qty, age: line.age_days },
            cells: { item: UI.recordButton(line.description || "Item", line.item_code) +
                `<div class="cell-muted">${UI.tableText(this.supplierName(line.supplier, line.supplier_code))}</div>`,
              order: `${UI.documentNumber(line.po_no, { stacked: true })}<div class="cell-muted">Item ${this.esc(line.line_no)}</div>`,
              received: `${this.esc(formatQty(line.received_qty))} · ${UI.compactMoneySpan(line.received_value)}`,
              invoiced: `${this.esc(formatQty(line.invoiced_qty))} · ${UI.compactMoneySpan(line.invoiced_value)}`,
              since: UI.date(line.since), age: this.esc(line.age_days), ...cells(line) },
          })),
        })}</div>` });
        UI.bindTable(host.querySelector("[data-grni-suppliers]"));
        UI.bindTable(host.querySelector("[data-grni-lines]"), { onOpen: (key, opener) => {
          const line = shown[Number(key)];
          UI.openPreview(box.querySelector("[data-grni-preview]"), {
            id: "grni-preview", title: line.description || "Order line", number: line.po_no,
            href: Auth.can("track.view") ? TrackView.href(line.po_no, true) : "",
            status: UI.pill("Open balance", "waiting"), owner: "Finance", nextStep: "Review receipts and invoices",
            amount: UI.money(line[this.grniKinds(line)[0]], true),
            facets: [["Supplier", this.esc(this.supplierName(line.supplier, line.supplier_code))],
              ["Since", UI.date(line.since)], ["Days", this.esc(line.age_days)]],
            items: UI.facts([["Order item", this.esc(line.line_no)], ["Received quantity", formatQty(line.received_qty)],
              ["Invoiced quantity", formatQty(line.invoiced_qty)], ...amounts.map(([key, label]) => [label, UI.money(line[key], true)])]),
            activity: line.since ? [{ title: "Earliest receipt or invoice in this balance", date: line.since }] : [],
          }, { opener });
        } });
      };
      draw("all");
      UI.bindFilterChips(box, draw);
    } catch (error) {
      if (box.isConnected && isCurrent()) box.innerHTML = this.error("Received not invoiced could not load", error, "received not invoiced");
    }
  },

  async msme(body) {
    // The card stays for every role; the deadlines need invoice.view or payment.view.
    if (!Auth.can("invoice.view", "payment.view")) {
      body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Small Suppliers</h2></div></div>
        <div class="card-body">${this.withheld("Small supplier deadlines are not shown to your role.")}</div></section>`;
      return;
    }
    body.innerHTML = `<form id="msmeFilters" class="form-grid">
      ${UI.filterSelect({ label: "View", name: "mode", options: [["due", "Late or due soon"], ["year", "Year end"]], value: "due" })}
      ${FinanceDisplay.dateField({ label: "As of", id: "msmeDate", name: "as_of", value: businessToday() })}
      <label class="field">Days ahead<input name="within" id="msmeWithin" type="number" min="0" value="7" required></label>
      <label class="field">Financial year<input name="fy" id="msmeFy" value="${this.currentFy()}" pattern="[0-9]{4}-[0-9]{2}" required></label>
      </form><div id="msmeBox"></div>`;
    const form = body.querySelector("#msmeFilters");
    const showFields = () => {
      const year = form.elements.mode.value === "year";
      [form.elements.as_of, form.elements.within, form.elements.fy].forEach((input) => {
        input.disabled = input === form.elements.fy ? !year : year;
        input.closest("label").hidden = input.disabled;
      });
    };
    form.elements.mode.addEventListener("change", showFields);
    showFields();
    UI.bindFilters(form, {
      panel: body.querySelector("#msmeBox"),
      read: () => {
        const values = Object.fromEntries(new FormData(form));
        const date = form.elements.as_of;
        if (!date.disabled) {
          values.as_of = UI.filterDate(date.value);
          UI.fieldError(date, values.as_of ? "" : "Use a date like 1 Dec 2026.");
          if (values.as_of) date.value = UI.filterDateText(values.as_of);
        }
        return form.checkValidity() ? values : null;
      },
      onChange: (_, { isCurrent }) => this.loadMsme(isCurrent),
    });
    await this.loadMsme();
  },

  currentFy() {
    const [y, m] = businessToday().split("-").map(Number);
    const year = m >= 4 ? y : y - 1;
    return `${year}-${String((year + 1) % 100).padStart(2, "0")}`;
  },

  msmeHandoff(row) {
    return {
      owner: "Finance",
      nextStep: Number(row.days_late) > 0 ? "Review the overdue invoice" : "Schedule payment by the deadline",
    };
  },

  async loadMsme(isCurrent = () => true) {
    const box = document.getElementById("msmeBox");
    if (!box) return;
    if (!box.firstElementChild) box.innerHTML = UI.loadingState(4, "Loading small supplier deadlines…");
    const year = document.getElementById("msmeFilters").elements.mode.value === "year";
    try {
      if (year) {
        const fy = document.getElementById("msmeFy").value.trim();
        const [data] = await Promise.all([API.getJSON(`/api/reconciliation/msme/year-end?fy=${encodeURIComponent(fy)}`), this.loadVendors()]);
        if (!box.isConnected || !isCurrent()) return;
        const rows = data.suppliers || [];
        const groups = (row) => [
          Number(row.principal) ? "principal" : "",
          Number(row.past_deadline) ? "past_deadline" : "",
          Number(row.interest_due) ? "interest_due" : "",
          Number(row.interest_paid) ? "interest_paid" : "",
        ].filter(Boolean);
        const count = (group) => rows.filter((row) => groups(row).includes(group)).length;
        const tiles = this.tiles([
          { label: "All suppliers", value: rows.length, sub: UI.date(data.as_of), filter: "all", active: true },
          { label: "Principal unpaid", value: UI.wholeMoney(data.total_principal), sub: plural(count("principal"), "supplier"), filter: "principal" },
          { label: "Past the deadline", value: UI.wholeMoney(data.total_past_deadline), sub: plural(count("past_deadline"), "supplier"), filter: "past_deadline", tone: "warning" },
          { label: "Interest due", value: UI.wholeMoney(data.total_interest_due), sub: plural(count("interest_due"), "supplier"), filter: "interest_due", tone: "warning" },
          { label: "Interest paid", value: UI.wholeMoney(data.interest_paid), sub: plural(count("interest_paid"), "supplier"), filter: "interest_paid" },
        ], "Filter the year-end position");
        box.innerHTML = `${tiles}${this.filterStatus(rows.length, rows.length)}${rows.length ? `<section class="card" style="margin-top:var(--space-3);" data-filter-table><div class="card-head"><div><h2 class="card-title">Suppliers at ${UI.date(data.as_of)}</h2>${data.note ? `<details><summary>Year-end report details</summary><div class="cell-muted">${this.esc(data.note)}</div></details>` : ""}</div></div><div class="table-wrap"><table class="data-table"><thead><tr><th>Supplier</th><th>Category</th><th>Invoices</th><th>Principal</th><th>Past deadline</th><th>Interest due</th></tr></thead><tbody>${rows.map((row) => `<tr data-filter-row data-filter-primary data-filter-value="${groups(row).join("|")}"><td>${UI.tableText(this.supplierName(row.supplier, row.supplier_code))}</td><td>${this.esc(Terms.plain(row.msme_category))}</td><td>${this.esc(row.invoices)}</td><td>${UI.wholeMoney(row.principal)}</td><td>${UI.wholeMoney(row.past_deadline)}</td><td>${UI.wholeMoney(row.interest_due)}</td></tr>`).join("")}</tbody></table></div></section><div data-filter-empty hidden>${UI.emptyState({ title: "No suppliers in this view", text: "Choose All suppliers to see the year-end position.", compact: true })}</div>` : UI.emptyState({ title: "No small supplier position for this year", text: "The year-end API returned no supplier balances.", icon: "ti-checks" })}`;
        this.wireFilters(box);
      } else {
        const query = new URLSearchParams({ as_of: UI.filterDate(document.getElementById("msmeDate").value), within: document.getElementById("msmeWithin").value });
        const [data] = await Promise.all([API.getJSON(`/api/reconciliation/msme?${query}`), this.loadVendors()]);
        if (!box.isConnected || !isCurrent()) return;
        const rows = data.invoices || [];
        const late = rows.filter((row) => Number(row.days_late) > 0).length;
        const soon = rows.length - late;
        const today = rows.filter((row) => Number(row.days_late) <= 0 && Number(row.days_left) === 0).length;
        const tiles = this.tiles([
          { label: "All invoices", value: rows.length, sub: UI.date(data.as_of), filter: "all", active: true },
          { label: "Late", value: late, filter: "late", tone: "danger" },
          { label: "Due soon", value: soon, sub: `within ${this.esc(data.within)} days`, filter: "due_soon", tone: "warning" },
          { label: "Due today", value: today, filter: "due_today", tone: "warning" },
        ], "Filter small supplier invoices");
        const standing = (row) => Number(row.days_late) > 0
          ? UI.pill(`${plural(row.days_late, "day")} late`, "blocked", { dot: false })
          : UI.pill(row.days_left ? `${plural(row.days_left, "day")} left` : "due today", "waiting", { dot: false });
        const filterValue = (row) => [Number(row.days_late) > 0 ? "late" : "due_soon", Number(row.days_late) <= 0 && Number(row.days_left) === 0 ? "due_today" : ""].filter(Boolean).join("|");
        const tableRows = rows.map((row) => {
          const { owner, nextStep } = this.msmeHandoff(row);
          return `<tr data-filter-row data-filter-primary data-filter-value="${filterValue(row)}">
            <td>${UI.recordButton(row.invoice)}</td><td>${UI.tableText(this.supplierName(row.supplier, row.supplier_code))}</td>
            <td>${UI.statusChip(Terms.plain(row.msme_category), "info")}</td><td>${UI.wholeMoney(row.total)}</td>
            <td>${UI.date(row.accepted_on)}</td><td>${this.esc(row.limit_days)} days${row.agreement ? "" : " (no agreement)"}</td>
            <td>${UI.date(row.deadline)}</td><td>${standing(row)}</td>
            <td>${UI.tableText(owner)}</td><td>${UI.tableText(nextStep)}</td></tr>`;
        }).join("");
        box.innerHTML = `${tiles}${this.filterStatus(rows.length, rows.length)}${rows.length ? `<section class="card" style="margin-top:var(--space-3);" data-filter-table>
          <div class="card-head"><div><h2 class="card-title">Late or due within ${this.esc(data.within)} days</h2></div></div>
          <div class="table-wrap"><table class="data-table"><thead><tr>
            <th>Invoice</th><th>Supplier</th><th>MSME</th><th>Total</th><th>Accepted</th><th>Limit</th><th>Deadline</th>
            <th>Standing</th><th>Owner</th><th>Next step</th></tr></thead><tbody>${tableRows}</tbody></table></div></section>
          <div data-filter-empty hidden>${UI.emptyState({ title: "No invoices in this view", text: "Choose All invoices to see every deadline.", compact: true })}</div>`
          : UI.emptyState({ title: "No small supplier invoice is late or due soon", icon: "ti-checks" })}`;
        this.wireFilters(box);
        const preview = document.createElement("div");
        box.append(preview);
        box.querySelectorAll("[data-row-open]").forEach((button, index) => {
          const row = rows[index];
          const open = () => UI.openPreview(preview, {
            id: "msme-invoice-preview", title: this.supplierName(row.supplier, row.supplier_code),
            number: row.invoice, status: standing(row), amount: UI.money(row.total, true), ...this.msmeHandoff(row),
            href: InvoicesView.canView() ? `#/invoices/${encodeURIComponent(row.invoice)}` : "",
            facets: [["Deadline", UI.date(row.deadline)], ["Accepted", UI.date(row.accepted_on)]],
            items: UI.facts([["Supplier invoice", this.esc(row.number)], ["Supplier category", this.esc(Terms.plain(row.msme_category))]]),
            insight: UI.insight({ summary: `${plural(row.limit_days, "day")} to pay from acceptance${row.agreement ? "" : " without a payment agreement"}` }),
            activity: row.accepted_on ? [{ title: "Accepted", date: row.accepted_on }] : [],
          }, { opener: button });
          button.closest("tr").onclick = open;
        });
      }
    } catch {
      if (box.isConnected && isCurrent()) box.innerHTML = this.error("MSME dues could not load");
    }
  },

  // ---------------------------------------------------------------- supplier statements

  async statements(body, id) {
    // The card stays for every role; the imported statements need invoice.view or payment.view.
    if (!Auth.can("invoice.view", "payment.view")) {
      body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Import a Supplier Statement</h2></div></div><div class="card-body">${this.withheld("Only AP imports a supplier statement.")}</div></section><section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Statements Imported</h2></div></div><div class="card-body">${this.withheld("Supplier statements are not shown to your role.")}</div></section>`;
      return;
    }
    if (id) {
      body.innerHTML = UI.backLink(this.href("statements"), "Supplier statements") +
        '<div id="statementAction"></div><div id="stmtImportResult" role="status"></div><div id="stmtResult" data-full-statement></div>';
      await this.loadVendors();
      if (!body.isConnected) return;
      this.statementImport(body);
      await this.openStatement(id, null);
      return;
    }
    await this.loadVendors();
    if (!document.body.contains(body)) return;
    body.innerHTML = `<div id="statementAction"></div><div id="stmtImportResult" role="status"></div><div id="stmtResult"></div><div id="stmtList">${UI.loadingState(4, "Loading supplier statements…")}</div>`;
    this.statementImport(body);
    await this.loadStatements();
  },

  statementImport() {
    const box = document.getElementById("statementAction");
    if (!box) return;
    const mayImport = Auth.can("invoice.book");
    const actions = document.querySelector("[data-rec-actions]");
    if (actions) actions.innerHTML = mayImport
      ? '<button type="button" class="btn btn-primary" id="stmtOpen">Import</button>' : "";
    box.innerHTML = `<details class="card"><summary>Import supplier statement</summary>
      <div class="card-body">${UI.decisionBar({
        note: mayImport ? "" : "Read only",
        fields: mayImport ? `<label class="field">Supplier<select id="stmtSupplier" required>${this.supplierOptions("", "Choose a supplier")}</select></label>${FinanceDisplay.dateField({ label: "From", id: "stmtFrom", optional: true })}${FinanceDisplay.dateField({ label: "To", id: "stmtTo", optional: true })}<label class="field">Statement file<input id="stmtFile" type="file" accept=".csv,.xlsx" required></label>` : "",
        actions: mayImport ? UI.formActions({ primary: '<button type="button" class="btn btn-primary" id="stmtGo">Import and match</button>',
          secondary: '<button type="button" class="btn" id="stmtTemplate">Download template</button>' }) : "",
        label: "Supplier statement import",
      })}<div id="stmtNote" class="field-error" role="alert"></div></div></details>`;
    document.getElementById("stmtOpen")?.addEventListener("click", () => {
      const details = box.querySelector("details");
      details.open = true;
      details.querySelector("input, select")?.focus();
    });
    FinanceDisplay.picker(box.querySelector("#stmtSupplier"));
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
      UI.actionToast({ outcome: "Statement template downloaded", next: { message: "Fill it in and import it here" }, href: this.href("statements") });
    } catch {
      this.note("stmtNote", "The statement template could not be downloaded. Reload the page to try again.");
    }
  },

  async importStatement() {
    const supplier = document.getElementById("stmtSupplier").value.trim();
    const input = document.getElementById("stmtFile");
    const file = input.files[0];
    if (!supplier || !file) {
      this.note("stmtNote", "Choose the supplier and the statement file.");
      return;
    }
    const query = new URLSearchParams({ supplier });
    const start = document.getElementById("stmtFrom");
    const end = document.getElementById("stmtTo");
    const from = FinanceDisplay.readDate(start);
    const to = FinanceDisplay.readDate(end);
    if (from === null || to === null) return;
    if (from && to && to < from) {
      UI.fieldError(end, "Choose a date on or after the start date.");
      return;
    }
    if (from) query.set("period_from", from);
    if (to) query.set("period_to", to);
    const form = new FormData();
    form.append("file", file, file.name);
    const button = document.getElementById("stmtGo");
    const { ok, data } = await API.upload(`/api/reconciliation/vendor-statements?${query}`, form, {
      inputs: [input], buttons: [button], success: false,
    });
    if (!button.isConnected) return;
    if (!ok) {
      const message = data.detail || "The statement was not imported.";
      this.note("stmtNote", message);
      const result = document.getElementById("stmtImportResult");
      if (result) result.innerHTML = UI.callout("danger", "Statement import failed", `<p>${this.esc(message)}</p>`);
      return;
    }
    input.value = "";
    const href = this.href("statements", { statement: data.id });
    const message = data.already_imported ? "Stored comparison opened" : `${plural(data.results?.length || 0, "statement line")} compared`;
    const result = document.getElementById("stmtImportResult");
    if (result) result.innerHTML = UI.callout("success", "Statement comparison ready",
      `<p>${this.esc(message)}</p><a href="${href}">Open comparison</a>`);
    UI.actionToast({ outcome: "Statement ready", next: { message }, href });
    this.showStatement(data, button);
    this.loadStatements();
  },

  async loadStatements() {
    const list = document.getElementById("stmtList");
    if (!list) return;
    try {
      const rows = await API.getJSON("/api/reconciliation/vendor-statements");
      const review = rows.filter((row) => Number(row.amount_differs) || Number(row.only_theirs) || Number(row.only_ours)).length;
      const kind = (row) => Number(row.amount_differs) || Number(row.only_theirs) || Number(row.only_ours) ? "review" : "matched";
      const tiles = this.tiles([
        { label: "Needs review", value: review, filter: "review", tone: review ? "warning" : "" },
        { label: "Matched", value: rows.length - review, filter: "matched" },
        { label: "All", value: rows.length, filter: "all", active: true },
      ], "Filter supplier statements");
      if (!list.isConnected) return;
      const numeric = [["lines", "Lines"], ["matched", "Matched"], ["amount_differs", "Amount differs"],
        ["only_theirs", "Only theirs"], ["only_ours", "Only ours"]];
      list.innerHTML = tiles + '<div data-statement-table></div>';
      const host = list.querySelector("[data-statement-table]");
      const draw = (key) => {
        const shown = rows.filter((row) => key === "all" || kind(row) === key);
        host.innerHTML = UI.dataTable({
          label: "Supplier statements", minWidth: 890, open: true, empty: "No supplier statements",
          columns: [{ key: "supplier", label: "Supplier" }, { key: "period", label: "Period" },
            ...numeric.map(([key, label]) => ({ key, label, numeric: true })),
            { key: "date", label: "Imported" }, { key: "status", label: "Status" }],
          rows: shown.map((row) => ({
            key: row.id, values: { period: row.period_from, date: row.imported_at },
            cells: { supplier: UI.recordButton(this.supplierName(row.supplier, row.supplier_code)),
              period: `${UI.date(row.period_from)} – ${UI.date(row.period_to)}`, date: UI.date(row.imported_at),
              ...Object.fromEntries(numeric.map(([key]) => [key, this.esc(row[key])])),
              status: kind(row) === "matched" ? UI.statusChip("Matched", "done") : UI.statusChip("Needs review", "waiting") },
          })),
        });
        UI.bindTable(host, { onOpen: (id, opener) => this.openStatement(id, opener) });
      };
      draw("all");
      UI.bindFilterChips(list, draw);
    } catch {
      list.innerHTML = this.error("Supplier statements could not load");
    }
  },

  async openStatement(id, opener) {
    const host = document.getElementById("stmtResult");
    if (!host) return;
    const request = this.statementRequest = {};
    const current = () => host.isConnected && this.statementRequest === request;
    try {
      const [data] = await Promise.all([API.getJSON(`/api/reconciliation/vendor-statements/${encodeURIComponent(id)}`), this.loadVendors()]);
      if (current()) this.showStatement(data, opener);
    } catch (error) {
      if (current()) host.innerHTML = this.error("Statement could not load", error, "supplier statement");
    }
  },

  showStatement(statement, opener) {
    const host = document.getElementById("stmtResult");
    if (!host) return;
    this.statement = statement;
    const detail = '<div data-statement-detail></div>';
    const resolution = '<div data-statement-resolution role="group" aria-label="Supplier statement action"></div>'; // a slot the side panel keeps while it is empty
    const open = statement.results.filter((row) => row.outcome !== "matched" && row.row_no != null && !row.resolved_by);
    const options = {
      id: "statement-preview", title: this.supplierName(statement.supplier, statement.supplier_code),
      status: UI.pill(open.length ? "Needs review" : "Reviewed", open.length ? "waiting" : "done"),
      owner: open.length ? "Accounts payable" : "", nextStep: open.length ? "Review differences" : "",
      href: this.href("statements", { statement: statement.id }),
      facets: [["From", UI.date(statement.period_from)], ["To", UI.date(statement.period_to)],
        ["Imported", statement.imported_at ? UI.date(statement.imported_at) : ""], ["Needs review", this.esc(open.length)]],
      activity: statement.imported_at ? [{ title: "Statement imported", date: statement.imported_at }] : [],
      insight: statement.explained_words ? UI.insight({ summary: statement.explained_words }) : "",
      items: detail, footer: resolution,
    };
    if (host.hasAttribute("data-full-statement")) {
      host.innerHTML = UI.objectHeader(options) + `<div class="doc-layout"><div class="doc-main">${detail}</div>
        <div class="doc-side">${options.insight}${resolution}${UI.card({ title: "Activity",
          body: options.activity.length ? UI.timeline(options.activity) : UI.recordEmpty("No activity recorded.") })}
          ${UI.card({ title: "Other statements", body: '<div data-other-statements>No data yet</div>' })}</div></div>`;
      void this.otherStatements(host.querySelector("[data-other-statements]"), statement.id);
    } else {
      const panel = host.querySelector("dialog[open]");
      if (panel) UI.refreshPanel(panel, options);
      else UI.openPreview(host, options, { opener });
    }
    const result = host.querySelector("[data-statement-detail]");
    const action = host.querySelector("[data-statement-resolution]");
    const comparison = statement.comparison;
    const summary = comparison?.imported ? UI.kpiRow([
      { label: "They say", value: UI.wholeMoney(comparison.theirs), sub: "Imported document movement" },
      { label: "We say", value: UI.wholeMoney(comparison.ours), sub: "Movement in our books" },
      { label: "Difference", value: UI.wholeMoney(comparison.difference), tone: Number(comparison.difference) ? "red" : "green" },
      { label: "Lines matched", value: `${comparison.matched} of ${comparison.imported}`, tone: "green" },
    ], "Statement comparison totals") : "";
    result.innerHTML = summary + `<section class="card" style="margin-bottom:var(--space-3);"><div class="card-head"><h2 class="card-title">Statement comparison</h2></div>
      ${(statement.unreadable || []).length ? UI.callout("warning", "Lines that could not be read",
        `<details><summary>${plural(statement.unreadable.length, "line")} to review</summary>
          <ul class="u-list">${statement.unreadable.map((row) => `<li>Line ${this.esc(row.row)} · ${this.esc(row.why)}</li>`).join("")}</ul></details>`) : ""}
      ${this.statementTiles(statement.results)}
      ${statement.results.length ? `<div class="table-wrap" data-filter-table><table class="data-table"><thead><tr><th scope="col" aria-label="Select line"></th><th>Date</th><th>Their reference</th><th class="num">Their amount</th><th class="num">Our books</th><th class="num">Difference</th><th>Result</th></tr></thead><tbody>${statement.results.map((row) => this.statementLine(statement, row)).join("")}</tbody></table></div><div data-filter-empty hidden>${UI.emptyState({ title: "No statement lines in this view", text: "Choose All lines to see the complete comparison.", compact: true })}</div>` : UI.emptyState({ title: "This statement has no readable lines", text: "Open the warning above to see what could not be read.", icon: "ti-file-off" })}</section>`;
    this.wireFilters(result);
    if (!Auth.can("invoice.book")) {
      action.innerHTML = UI.decisionBar({ note: "Your role can read this statement but cannot explain a difference.", label: "Supplier statement action" });
    } else {
      action.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Explain a Difference</h2></div></div><div class="card-body">${UI.decisionBar({
        note: open.length ? `${open.length} unmatched lines need an explanation.` : "Every difference on this statement is explained.",
        fields: `<label class="field">Explanation note<input id="stmtExplain" autocomplete="off"></label>`,
        actions: `<button type="button" class="btn" id="stmtImportAnother">Import another</button><button type="button" class="btn btn-primary" id="stmtExplainGo"${open.length ? "" : " disabled"}>Mark explained</button>`,
        label: "Explain supplier statement difference",
      })}<div id="stmtExplainNote" class="field-error" role="alert"></div></div></section>`;
      document.getElementById("stmtImportAnother").addEventListener("click", () => {
        if (host.hasAttribute("data-full-statement")) { location.hash = this.href("statements"); return; }
        host.querySelector("[data-close-panel]")?.click();
        const form = document.querySelector("#statementAction details");
        if (form) { form.open = true; form.querySelector("select")?.focus(); }
      });
      document.getElementById("stmtExplainGo").addEventListener("click", () => this.explainStatement());
    }
    result.querySelectorAll('input[name="statementLine"]').forEach((input) => {
      input.addEventListener("change", () => {
        const reason = action.querySelector("#stmtExplain");
        if (!reason) return;
        reason.value = "";
        action.querySelector("#stmtExplainNote").textContent = "";
        reason.focus();
      });
    });
  },

  async otherStatements(host, id) {
    try {
      const all = await API.getJSON("/api/reconciliation/vendor-statements");
      if (!host.isConnected) return;
      const rows = all.filter((row) => String(row.id) !== String(id)).slice(0, 4);
      if (!rows.length) return;
      host.innerHTML = `<ul class="u-plain-list u-stack">${rows.map((row) =>
        `<li><a href="${this.esc(this.href("statements", { statement: row.id }))}">${this.esc(this.supplierName(row.supplier, row.supplier_code))}</a>
          · ${UI.date(row.period_to)}</li>`).join("")}</ul>`;
    } catch { /* Leave the empty state in place. */ }
  },

  statementTiles(rows) {
    const matched = rows.filter((row) => row.outcome === "matched").length;
    const differences = rows.length - matched;
    const unexplained = rows.filter((row) => row.outcome !== "matched" && row.row_no != null && !row.resolved_by).length;
    return `${this.tiles([
      { label: "All lines", value: rows.length, filter: "all", active: true },
      { label: "Matched", value: matched, filter: "matched" },
      { label: "Differences", value: differences, filter: "differences", tone: differences ? "warning" : "" },
      { label: "Unexplained", value: unexplained, filter: "unexplained", tone: unexplained ? "warning" : "" },
    ], "Filter statement lines")}${this.filterStatus(rows.length, rows.length)}`;
  },

  statementLine(statement, row) {
    const canExplain = Auth.can("invoice.book") && row.outcome !== "matched" && row.row_no != null && !row.resolved_by;
    const kinds = [row.outcome === "matched" ? "matched" : "differences", canExplain ? "unexplained" : ""].filter(Boolean).join("|");
    const invoice = /^(PI|INV)-/.test(row.our_ref || "") && Auth.can("invoice.view", "invoice.match", "invoice.approve");
    const ours = row.our_ref ? UI.documentNumber(row.our_ref,
      invoice ? { href: `#/invoices/${encodeURIComponent(row.our_ref)}` } : {}) : "";
    const amount = (value) => UI.wholeMoney(value == null ? value
      : ["payment", "credit_note", "debit_note"].includes(row.doc_type)
        ? String(value).startsWith("-") ? String(value).slice(1) : `-${value}` : value);
    const notes = [row.reason, row.flag, row.note].filter(Boolean).map((note) => `<div class="cell-muted">${this.esc(note)}</div>`).join("");
    return `<tr data-filter-row data-filter-primary data-filter-value="${kinds}">
      <td>${canExplain ? `<input type="radio" name="statementLine" value="${this.esc(row.row_no)}" aria-label="Explain line ${this.esc(row.row_no)}">` : ""}</td>
      <td>${UI.date(row.doc_date)}</td><td>${UI.documentText(Terms.plain(row.doc_type) + " " + row.doc_no)}</td>
      <td class="num">${amount(row.their_amount)}</td>
      <td class="num">${amount(row.our_amount)}${ours ? `<div>${ours}</div>` : ""}</td>
      <td class="num">${row.difference != null && Number(row.difference) ? amount(row.difference) : "—"}</td>
      <td>${statusBadge(row.outcome)}${row.resolved_by ? ' <span class="cell-muted">Explained</span>' : ""}${notes ? `<details><summary>Line details</summary>${notes}</details>` : ""}</td></tr>`;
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
    const id = this.statement.id;
    try {
      const result = await API.postJSON(`/api/reconciliation/vendor-statements/${encodeURIComponent(id)}/lines/${encodeURIComponent(selected.value)}/resolve`, { note });
      if (!result.ok) {
        this.note("stmtExplainNote", result.data.detail || "The explanation was not saved.");
        return;
      }
      UI.actionToast({ outcome: "Difference explained", next: { message: "The note is on the supplier statement" },
        href: this.href("statements", { statement: id }) });
      const statement = await API.getJSON(`/api/reconciliation/vendor-statements/${encodeURIComponent(id)}`);
      if (button.isConnected) this.showStatement(statement);
      if (document.getElementById("stmtList")) this.loadStatements();
    } catch {
      if (button.isConnected) this.note("stmtExplainNote", "The statement could not be updated. Reload to check its status.");
    } finally { button.disabled = false; }
  },

  // ---------------------------------------------------------------- bank lines

  async bank(body) {
    const mayImport = Auth.can("payment.propose");
    const actions = document.querySelector("[data-rec-actions]");
    if (mayImport && actions) actions.innerHTML = '<button type="button" class="btn btn-primary" id="bankImportOpen">Import</button>';
    body.innerHTML = `${mayImport ? `<details class="card" id="bankImport"><summary>Import bank statement</summary>
      <div class="card-body">${PaymentsView.statementImport(null)}</div></details>` : ""}
      <div id="bankTabs"></div><div id="bankBox">${UI.loadingState(4, "Loading bank lines…")}</div><div id="bankPreview"></div>`;
    actions?.querySelector("#bankImportOpen")?.addEventListener("click", () => {
      const importBox = body.querySelector("#bankImport");
      importBox.open = true;
      importBox.querySelector("#stmtFile").focus();
    });
    PaymentsView.wireStatementImport(body, { href: this.href("bank"), refresh: () => this.loadBank() });
    await this.loadBank();
  },

  async loadBank() {
    const box = document.getElementById("bankBox");
    if (!box) return;
    try {
      const [open, matched] = await Promise.all([API.getJSON("/api/reconciliation/bank-lines"), API.getJSON("/api/reconciliation/bank-lines/matched")]);
      if (!box.isConnected) return;
      this.bankRows = open;
      const tabs = document.getElementById("bankTabs");
      const draw = (key) => {
        this.bankView = key;
        tabs.innerHTML = UI.filterChips({ label: "Bank lines", items: [
          { key: "matched", label: "Matched", count: matched.length, active: key === "matched" },
          { key: "unmatched", label: "Unmatched", count: open.length, active: key === "unmatched" },
        ] });
        UI.bindFilterChips(tabs, draw);
        if (key === "matched") this.drawMatchedBank(box, matched);
        else this.drawOpenBank(box, open);
      };
      draw(this.bankView || (open.length || !matched.length ? "unmatched" : "matched"));
    } catch (error) {
      box.innerHTML = this.error("Bank lines could not load", error, "bank lines");
    }
  },

  bankLine(row) {
    return `${UI.tableText(row.narration || "Bank line")}${row.utr ? `<div class="cell-muted">${this.esc(row.utr)}</div>` : ""}`;
  },

  drawMatchedBank(box, rows) {
    const how = { matched: "Automatic", waiting: "Waiting for the payment", confirmed: "Confirmed by a person" };
    box.innerHTML = UI.dataTable({
      label: "Matched bank lines", minWidth: 760, empty: "No matched bank lines",
      columns: [{ key: "line", label: "Bank line" }, { key: "date", label: "Date", width: 120 },
        { key: "amount", label: "Amount", numeric: true, width: 120 }, { key: "payment", label: "Payment", width: 190 },
        { key: "how", label: "Matched" }],
      rows: rows.map((row) => ({
        key: row.id, values: { date: row.value_date, amount: row.amount },
        cells: { line: this.bankLine(row), date: row.value_date || "—", amount: UI.compactMoneySpan(row.amount),
          payment: row.payment_no ? UI.documentNumber(row.payment_no, { href: PaymentsView.canRead() ? "#/payments/" + encodeURIComponent(row.payment_no) : "" }) : "—",
          how: UI.statusChip(how[row.status] || row.status, row.status === "waiting" ? "waiting" : "done") },
      })),
    });
    UI.bindTable(box);
  },

  drawOpenBank(box, rows) {
    const mayConfirm = Auth.can("payment.propose");
    const single = (row) => mayConfirm && row.direction !== "credit" && row.suggestions.length === 1;
    box.innerHTML = UI.dataTable({
      label: "Unmatched bank lines", open: true, minWidth: 800, empty: "No unmatched bank lines",
      columns: [{ key: "line", label: "Bank line" }, { key: "date", label: "Date", width: 120 },
        { key: "direction", label: "Direction", width: 90 }, { key: "amount", label: "Amount", numeric: true, width: 120 },
        { key: "suggested", label: "Suggested payment", width: 190 }, { key: "actions", label: "Action", sort: false, width: 100 }],
      rows: rows.map((row) => ({
        key: row.id, values: { date: row.value_date, amount: row.amount },
        cells: { line: this.bankLine(row), date: row.value_date || "—", direction: row.direction === "credit" ? "Credit" : "Debit",
          amount: UI.compactMoneySpan(row.amount),
          suggested: row.suggestions.length ? row.suggestions.map((no) => UI.documentNumber(no)).join(" ") : "—",
          actions: single(row) ? `<button type="button" class="btn btn-sm btn-primary" data-bank-confirm="${this.esc(row.id)}">Confirm</button>`
            : `<button type="button" class="btn btn-sm" data-row-open>Review</button>` },
      })),
    });
    UI.bindTable(box, { onOpen: (id, opener) => {
      const row = rows.find((entry) => String(entry.id) === id);
      UI.openPreview(document.getElementById("bankPreview"), {
        id: "bank-line-preview", title: "Bank line", number: row.utr || "",
        status: UI.statusChip("Unmatched", "waiting"),
        amount: UI.money(row.amount, true), owner: "Finance", nextStep: "Review the bank line",
        facets: [["Date", UI.date(row.value_date)], ["Narration", this.esc(row.narration || "")]],
        items: row.suggestions.length ? row.suggestions.map((payment) => `<div>${UI.documentNumber(payment)}</div>`).join("") : UI.recordEmpty("No suggested payments."),
        insight: row.why ? UI.insight({ summary: row.why, recommendation: Boolean(row.suggestions.length) }) : "",
        activity: row.value_date ? [{ title: "Bank value date", date: row.value_date }] : [], footer: '<div id="bankAction"></div>',
      }, { opener });
      this.bankAction(row);
    } });
    box.querySelectorAll("[data-bank-confirm]").forEach((button) => button.addEventListener("click", (event) => {
      event.stopPropagation();
      const row = rows.find((entry) => String(entry.id) === button.dataset.bankConfirm);
      const payment = row.suggestions[0];
      UI.confirmInline(button, {
        question: `Match to ${payment}?`, yesLabel: "Confirm",
        onYes: async () => {
          const result = await API.postJSON(`/api/reconciliation/bank-lines/${encodeURIComponent(row.id)}/confirm`, { payment });
          if (!result.ok) throw new Error(result.data.detail || "The payment was not confirmed.");
          UI.actionToast({ outcome: "settled", number: payment, next: { message: "Bank statement matched to the payment" }, href: this.href("bank") });
          await this.loadBank();
        },
      });
    }));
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
      note: `${UI.money(row.amount, true)} · ${credit ? "credit" : "debit"} · ${this.esc(row.narration || "bank line")}`,
      fields: `<label class="field">Payment<select id="bankPayment"${payments ? "" : " disabled"}>${payments || `<option value="">No suggested payment</option>`}</select></label><label class="field">Reason for a return or when not ours<input id="bankReason" autocomplete="off"></label>`,
      actions: actions.join(""),
      label: `Action for bank line ${row.id}`,
    }) + `<div id="bankActionNote" class="field-error" role="alert"></div>`;
    const say = (message) => this.note("bankActionNote", message);
    const saved = (outcome, message, number) => {
      UI.actionToast({ outcome, number, next: { message }, href: this.href("bank") });
      box.closest("dialog")?.querySelector("[data-close-panel]").click();
      void this.loadBank();
    };
    document.getElementById("bankConfirm")?.addEventListener("click", async () => {
      const payment = document.getElementById("bankPayment").value;
      if (!payment) return;
      try {
        const result = await API.postJSON(`/api/reconciliation/bank-lines/${encodeURIComponent(row.id)}/confirm`, { payment });
        if (!result.ok) {
          say(result.data.detail || "The payment was not confirmed.");
          return;
        }
        saved("settled", "Bank statement matched to the payment", payment);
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
        saved("returned by the bank", "The invoices return to payments due", payment);
      } catch {
        say("The return was not recorded. Reload the page to try again.");
      }
    });
    document.getElementById("bankNotOurs")?.addEventListener("click", async () => {
      const reason = document.getElementById("bankReason").value.trim();
      if (!reason) {
        say("Enter a reason for excluding this bank line.");
        return;
      }
      try {
        const result = await API.postJSON(`/api/reconciliation/bank-lines/${encodeURIComponent(row.id)}/not-ours`, { reason });
        if (!result.ok) {
          say(result.data.detail || "The line was not marked not ours.");
          return;
        }
        saved("Bank line marked as not ours", "Removed from open bank lines");
      } catch {
        say("The line was not marked not ours. Reload the page to try again.");
      }
    });
  },
};

Nav.menus.find((menu) => menu.key === "reconciliation").tabs.unshift(
  ["overview", "Overview", "reconciliation-overview", { needs: "invoice.view payment.view payment.propose track.view" }],
);
document.addEventListener("DOMContentLoaded", () => {
  Router.register("reconciliation-overview", { render: (container) => ReconciliationView.overview(container) });
}, { once: true });
