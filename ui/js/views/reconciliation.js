/**
 * Reconciliation: supplier statements, GST credit check, received not invoiced, bank lines, small supplier payments and the Tracker.
 *
 * A13a kit: tabs, cards, pills, tables, KPIs and one decision bar for the active workflow. Every amount, quantity,
 * deadline, outcome and suggestion comes from the API.
 */
const TracePanel = {
  /** Draws the trace and hands it back, so a page can read the same rows (an order shows its invoices from here). */
  async mount(element, no, { filters = false } = {}) {
    if (!element) return null;
    element.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Tracker</h2><p class="card-sub">Loading ${UI.documentNumber(no)}…</p></div></div></section>`;
    let trace;
    try {
      trace = await TrackView.load(no);
    } catch {
      element.innerHTML = `<section class="card"><div class="card-body">${UI.errorState({ title: "The trace could not load", text: `No accessible document has the number ${no}.` })}</div></section>`;
      return null;
    }
    const groupOf = (stage) => ["invoice", "payment", "payment_run"].includes(stage) ? "money" : "supply";
    const lines = trace.stages.flatMap((stage) => [
      ...stage.items.map((item, index) => ({ stage, item, first: !index })),
      ...(stage.restricted ? [{ stage, item: null, first: !stage.items.length }] : []),
    ]);
    const size = (stage) => stage.items.length + Number(!!stage.restricted);
    const total = trace.stages.reduce((count, stage) => count + size(stage), 0);
    const supply = trace.stages.filter((stage) => groupOf(stage.stage) === "supply").reduce((count, stage) => count + size(stage), 0);
    const filterBar = filters ? ReconciliationView.tiles([
      { label: "All stages", value: total, filter: "all", active: true },
      { label: "Supply", value: supply, filter: "supply" },
      { label: "Money", value: total - supply, filter: "money" },
    ], "Filter the tracker") : "";
    // Tracker: one row per document of the chain, one View button each
    const draw = (group) => UI.dataTable({
      label: "Tracker", worklist: true, empty: "No stages in this view",
      columns: [{ key: "step", label: "Step", type: "person" }, { key: "document", label: "Number", type: "doc" },
        { key: "qty", label: "Qty", type: "qty", sort: false }, { key: "who", label: "Who", type: "person" },
        { key: "date", label: "Date", type: "date" }, { key: "status", label: "Status", type: "status" },
        { key: "amount", label: "Amount", type: "money" }, UI.nextStepColumn()],
      rows: lines.filter(({ stage }) => group === "all" || groupOf(stage.stage) === group).map(({ stage, item, first }, index) => ({
        key: index, values: { date: item?.date ?? "", amount: item?.amount_restricted ? "" : item?.amount ?? "" },
        cells: item ? {
          step: first ? UI.tableText(stage.title) : "", document: TrackView.number(item), qty: UI.tableText(String(item.qty ?? "—")),
          date: item.date ? String(item.date).slice(0, 10) : "—", status: FinKit.status(FinKit.word(item.status)),
          amount: item.amount_restricted ? "Restricted" : UI.listMoney(item.amount), who: UI.tableText(item.who || "—"),
          actions: UI.nextStep("View", { href: item.href || TrackView.href(trace.document) }),
        } : {
          step: first ? UI.tableText(stage.title) : "", document: "Restricted", qty: "—", date: "—", status: "—", amount: "—", who: "—",
          actions: UI.nextStep("View", { href: TrackView.href(trace.document) }),
        },
      })),
    });
    element.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Tracker · ${UI.documentNumber(trace.document)}</h2></div>
      <div class="card-actions">${TrackView.link(trace.document)}</div></div>
      ${filterBar ? `<div class="card-body">${filterBar}</div>` : ""}
      ${total ? `<div data-trace-table>${draw("all")}</div>` : `<div class="card-body">${UI.emptyState({ title: "No linked documents were found", text: "No accessible order, receipt, service, invoice or payment is linked to this number.", icon: "ti-file-off" })}</div>`}</section>`;
    const bind = () => UI.bindTable(element.querySelector("[data-trace-table]"));
    if (total) bind();
    if (filters && total) UI.bindFilterChips(element, (key) => {
      element.querySelector("[data-trace-table]").innerHTML = draw(key);
      bind();
    });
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
    else if (text) UI.toast(text, "warning");
  },

  TABS: [
    ["grni", "Goods vs invoices", "grni"],
    ["statements", "Supplier statements", "supplier-statements"],
    ["bank", "Bank lines", "bank"],
    ["msme", "Small supplier payments", "msme"],
    ["trace", "Tracker", "trace"],
  ],


  tiles(items, label = "Filter this list") {
    return UI.filterChips({ label, items: items.map(({ filter, label, value, sub, active }) => ({
      key: filter, label, description: sub, count: value, active,
    })) });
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
    ["goods", "Goods vs invoices"], ["bank", "Bank lines"], ["msme", "Small supplier payments"],
  ],
  // the legal term of a check shows on hover (FinKit.TERMS)
  CHECK_HINTS: { gst: "gst_credit", msme: "small_supplier" },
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
    FinKit.styles();
    const asked = this.ALIASES[view] || this.ALIASES[id] || (!view && !id ? this.ALIASES[workSection] : undefined);
    if (asked === "trace" || (!view && !asked && workSection === "trace")) {
      return this.renderOld(container, { workSection: "trace", id: undefined, no: no || (asked === "trace" && id !== "trace" ? id : undefined) });
    }
    const turn = Router.turn;
    const visible = this.CHECKS.filter(([key]) => this.canSee(key));
    if (!visible.length) { container.innerHTML = UI.noAccess({ what: "reconciliation" }); return; }
    const active = visible.some(([key]) => key === asked) ? asked : visible[0][0];
    // one statement is a record page: no title and tab row above it
    if (statement && active === "statements") {
      container.innerHTML = '<div id="recBody"></div>';
      return this.statements(container.querySelector("#recBody"), statement);
    }
    container.innerHTML = `${FinKit.listHead("Reconciliation", { sub: " ", actions: '<span class="fin-slot" data-rec-actions data-close-actions></span>' })}
      <div id="recTabs"></div>
      <div id="recBody">${UI.loadingState(4, "Loading reconciliation")}</div>`;
    const read = (path, fallback) => API.getJSON(path).catch(() => fallback);
    const [counts, status, imports] = await Promise.all([
      read("/api/reconciliation/counts", {}), read("/api/reconciliation/status", null),
      Auth.can("invoice.view") ? read("/api/gst/gstr2b", []) : [],
    ]);
    if (!container.isConnected || turn !== Router.turn) return;
    const differing = imports.filter((row) => Number(row.documents) > Number((row.outcomes || {}).matched || 0)).length;
    const numbers = { statements: counts.statements, gst: differing, goods: counts.grni, bank: counts.bank, msme: counts.msme };
    const strip = container.querySelector("[data-rec-strip]");
    if (status) {
      strip.textContent = `${UI.month(status.period)} · ${status.done} of ${status.total} checks done`;
      strip.title = status.checks.map((check) => `${check.label}: ${check.done ? "done" : "open"}`).join(", ");
    }
    const tabs = container.querySelector("#recTabs");
    const open = (key) => {
      tabs.innerHTML = FinKit.pageTabs(visible.map(([name, label]) =>
        ({ key: name, label, count: numbers[name] ? String(numbers[name]) : "",
          title: this.CHECK_HINTS[name] ? FinKit.hint(this.CHECK_HINTS[name]) : "" })), key, "Reconciliation checks");
      FinKit.bindPageTabs(tabs, (next) => {
        Router.rememberFilters({ view: next, statement: null, gst: null });
        open(next);
      });
      container.querySelector("[data-rec-actions]").innerHTML = "";
      const body = container.querySelector("#recBody");
      body.innerHTML = "";
      void ({ statements: () => this.statements(body, statement), gst: () => CloseView.gst(body, gst),
        goods: () => this.grni(body), bank: () => this.bank(body), msme: () => this.msme(body) }[key])();
    };
    open(active);
  },

  /** The page the checks do not cover: tracing one document (the Tracker). */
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
        label, value: counts[key] ?? "—", href: "#/reconciliation/" + path,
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
    return UI.errorState({ title, text: error && error.slow ? "The server did not answer in time. Press the button above to try again." : FinKit.errorText(error, "Reload the page to try again.") });
  },
  /** A read that gives up after 20 seconds, so a page never waits for ever. */
  patient(request) {
    return Promise.race([request, new Promise((_, reject) => setTimeout(() => reject(Object.assign(new Error("slow"), { slow: true })), 20000))]);
  },

  trace(body, number = "") {
    body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Trace one document</h2></div></div>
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
    // The tab stays for every role; the position needs invoice.view or payment.view.
    if (!Auth.can("invoice.view", "payment.view")) {
      body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Goods vs invoices</h2></div></div>
        <div class="card-body">${this.withheld("Goods vs invoices is not shown to your role.")}</div></section>`;
      return;
    }
    const state = { asOf: businessToday(), supplier: "", query: "", filter: "all", data: null };
    body.innerHTML = `<form id="grniFilters" data-grni-bar></form><div class="card" id="grniBox">${UI.loadingState(4, "Loading goods against invoices…")}</div><div data-grni-preview></div>`;
    const bar = body.querySelector("[data-grni-bar]");
    bar.addEventListener("submit", (event) => event.preventDefault());
    const draw = () => {
      const lines = state.data?.lines || [];
      const count = (key) => lines.filter((line) => this.grniKinds(line).includes(key)).length;
      bar.innerHTML = FinKit.listToolbar({
        chips: UI.filterChips({ label: "Goods against invoices", items: [
          { key: "not_invoiced", label: "No invoice yet", count: count("not_invoiced"), active: state.filter === "not_invoiced" },
          { key: "not_received", label: "No goods yet", count: count("not_received"), active: state.filter === "not_received" },
          { key: "all", label: "All", count: lines.length, active: state.filter === "all" },
        ] }),
        extra: `${UI.filterDateField({ label: "As of", name: "as_of", value: state.asOf })}
          <label class="fin-select"><span class="sr-only">Supplier</span><select name="supplier" aria-label="Supplier">${this.supplierOptions(state.supplier, "Supplier: All")}</select></label>`,
        search: `<label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search goods and invoices</span>
          <input type="search" placeholder="PO, item or supplier" data-grni-search value="${this.esc(state.query)}"></label>`,
      });
      UI.bindFilterChips(bar, (key) => { state.filter = key; drawTable(); });
      UI.bindSearch(bar.querySelector("[data-grni-search]"), (query) => { state.query = query; drawTable(); });
      const date = bar.querySelector("[data-filter-date]");
      date.addEventListener("change", () => {
        const iso = UI.filterDate(date.value);
        UI.fieldError(date, iso ? "" : "Use a date like 1 Dec 2026.");
        if (!iso) return;
        date.value = UI.filterDateText(iso);
        state.asOf = iso;
        void load();
      });
      bar.querySelector("select[name=supplier]").addEventListener("change", (event) => { state.supplier = event.target.value; void load(); });
    };
    const drawTable = () => {
      const box = body.querySelector("#grniBox");
      if (!box) return;
      const lower = state.query.toLowerCase();
      const shown = (state.data?.lines || []).filter((line) => (state.filter === "all" || this.grniKinds(line).includes(state.filter))
        && (!lower || [line.po_no, line.description, this.supplierName(line.supplier, line.supplier_code)].join(" ").toLowerCase().includes(lower)));
      const money = (value) => Number(value) ? UI.listMoney(value) : "—";
      box.innerHTML = FinKit.table({
        label: "Goods against invoices by order line", worklist: true, open: true, emptyText: "Every received line is invoiced, and every invoice is received.",
        columns: [{ key: "order", label: "PO no.", type: "doc" }, { key: "item", label: "Item" },
          { key: "supplier", label: "Supplier", type: "person" }, { key: "since", label: "Since", type: "date" },
          { key: "not_invoiced", label: "Not invoiced", type: "money" }, { key: "not_received", label: "Not received", type: "money" }, UI.nextStepColumn()],
        rows: shown.map((line, index) => ({
          key: index, values: { since: line.since, not_invoiced: line.not_invoiced, not_received: line.not_received },
          cells: { order: UI.documentNumber(line.po_no, { showType: false }),
            item: UI.tableText(`${line.description || "Item"} · line ${line.line_no}`),
            supplier: UI.tableText(this.supplierName(line.supplier, line.supplier_code)),
            since: line.since ? `<span title="${this.esc(`${plural(line.age_days, "day")} since`)}">${this.esc(UI.listDate(line.since))}</span>` : "—",
            not_invoiced: money(line.not_invoiced), not_received: money(line.not_received),
            actions: UI.nextStep("View", { data: { rowOpen: "" } }) },
        })),
        foot: shown.length ? { item: "Total", not_invoiced: FinKit.totalMoney(shown.map((line) => line.not_invoiced)),
          not_received: FinKit.totalMoney(shown.map((line) => line.not_received)) } : null,
      });
      UI.bindTable(box, { onOpen: (key, opener) => {
        const line = shown[Number(key)];
        UI.openPreview(body.querySelector("[data-grni-preview]"), {
          id: "grni-preview", title: line.description || "Order line", number: line.po_no,
          href: Auth.can("track.view") ? TrackView.href(line.po_no, true) : "",
          status: UI.statusChip(this.grniKinds(line)[0] === "not_received" ? "No goods yet" : "No invoice yet", "waiting", { act: true }),
          amount: UI.money(line[this.grniKinds(line)[0]], true),
          facets: [["Supplier", this.esc(this.supplierName(line.supplier, line.supplier_code))],
            ["Since", UI.date(line.since)], ["Days", this.esc(line.age_days)]],
          items: UI.facts([["Order item", this.esc(line.line_no)], ["Received", `${formatQty(line.received_qty)} · ${UI.money(line.received_value, true)}`],
            ["Invoiced", `${formatQty(line.invoiced_qty)} · ${UI.money(line.invoiced_value, true)}`],
            ["No invoice yet", UI.money(line.not_invoiced, true)], ["No goods yet", UI.money(line.not_received, true)]]),
          activity: line.since ? [{ title: "Earliest receipt or invoice in this balance", date: line.since }] : [],
        }, { opener });
      } });
    };
    const load = async () => {
      const box = body.querySelector("#grniBox");
      if (!box) return;
      const query = new URLSearchParams({ as_of: state.asOf });
      if (state.supplier) query.set("supplier", state.supplier);
      try {
        const [data] = await Promise.all([this.patient(API.getJSON(`/api/reconciliation/received-not-invoiced?${query}`)), this.loadVendors()]);
        if (!box.isConnected) return;
        state.data = data;
        this.grniData = data;  // not `this.grni`: that name is the tab's draw method
        draw();
        drawTable();
      } catch (error) {
        if (box.isConnected) box.innerHTML = this.error("Goods against invoices could not load", error, "goods against invoices");
      }
    };
    await this.loadVendors();
    draw();
    await load();
  },

  grniKinds(line) {
    const kinds = [];
    if (Number(line.not_invoiced)) kinds.push("not_invoiced");
    if (Number(line.not_received)) kinds.push("not_received");
    return kinds;
  },

  async msme(body) {
    // The card stays for every role; the deadlines need invoice.view or payment.view.
    if (!Auth.can("invoice.view", "payment.view")) {
      body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title" title="${FinKit.hint('small_supplier')}">Small supplier payments</h2></div></div>
        <div class="card-body">${this.withheld("Small supplier deadlines are not shown to your role.")}</div></section>`;
      return;
    }
    body.innerHTML = `<form id="msmeFilters" class="form-grid">
      ${UI.filterSelect({ label: "View", name: "mode", options: [["due", "Late or due soon"], ["year", "Year end"]], value: "due" })}
      ${FinanceDisplay.dateField({ label: "As of", id: "msmeDate", name: "as_of", value: businessToday() })}
      <label class="field">Days ahead<input name="within" id="msmeWithin" type="number" min="0" value="7" required></label>
      <label class="field">Financial year<input name="fy" id="msmeFy" value="${currentFy()}" pattern="[0-9]{4}-[0-9]{2}" required></label>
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

  msmeHandoff(row) {
    return {
      owner: "Finance",
      nextStep: Number(row.days_late) > 0 ? "Review the overdue invoice" : "Schedule payment by the deadline",
    };
  },

  /** Small supplier payments: late or due soon (one row per invoice), or the year-end position (one row per supplier). */
  async loadMsme(isCurrent = () => true) {
    const box = document.getElementById("msmeBox");
    if (!box) return;
    if (!box.firstElementChild) box.innerHTML = UI.loadingState(4, "Loading small supplier payments…");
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
          { label: "Principal unpaid", value: count("principal"), sub: UI.money(data.total_principal, true), filter: "principal" },
          { label: "Past the deadline", value: count("past_deadline"), sub: UI.money(data.total_past_deadline, true), filter: "past_deadline" },
          { label: "Interest due", value: count("interest_due"), sub: UI.money(data.total_interest_due, true), filter: "interest_due" },
          { label: "Interest paid", value: count("interest_paid"), sub: UI.money(data.interest_paid, true), filter: "interest_paid" },
        ], "Filter the year-end position");
        const money = (value) => Number(value) ? UI.listMoney(value) : "—";
        const draw = (filter) => FinKit.table({
          label: "Small supplier payments at year end", worklist: true, empty: "No suppliers in this view",
          columns: [UI.supplierIdColumn("code"), { key: "supplier", label: "Supplier" }, { key: "category", label: "Category", type: "person" },
            { key: "invoices", label: "Invoices", type: "qty" }, { key: "principal", label: "Unpaid", type: "money" },
            { key: "past", label: "Past deadline", type: "money" }, { key: "interest", label: "Interest due", type: "money" },
            UI.nextStepColumn()],
          rows: rows.filter((row) => filter === "all" || groups(row).includes(filter)).map((row) => ({
            key: row.supplier_code, values: { invoices: row.invoices, principal: row.principal, past: row.past_deadline, interest: row.interest_due },
            cells: { code: UI.supplierIdCell(row.supplier_code), supplier: UI.tableText(this.supplierName(row.supplier, row.supplier_code)),
              category: UI.tableText(Terms.plain(row.msme_category)), invoices: this.esc(row.invoices),
              principal: money(row.principal), past: money(row.past_deadline), interest: money(row.interest_due),
              actions: UI.nextStep("View", { href: `#/invoices?tab=all&search=${encodeURIComponent(this.supplierName(row.supplier, row.supplier_code))}` }) },
          })),
        });
        box.innerHTML = `${rows.length ? tiles : ""}
          <div data-msme-table>${rows.length ? draw("all") : UI.emptyState({ title: "No small supplier position for this year", icon: "ti-checks" })}</div>`;
        if (!rows.length) return;
        UI.bindTable(box.querySelector("[data-msme-table]"));
        UI.bindFilterChips(box, (key) => {
          box.querySelector("[data-msme-table]").innerHTML = draw(key);
          UI.bindTable(box.querySelector("[data-msme-table]"));
        });
      } else {
        const query = new URLSearchParams({ as_of: UI.filterDate(document.getElementById("msmeDate").value), within: document.getElementById("msmeWithin").value });
        const [data] = await Promise.all([API.getJSON(`/api/reconciliation/msme?${query}`), this.loadVendors()]);
        if (!box.isConnected || !isCurrent()) return;
        const rows = data.invoices || [];
        const isLate = (row) => Number(row.days_late) > 0;
        const isToday = (row) => !isLate(row) && Number(row.days_left) === 0;
        const tiles = this.tiles([
          { label: "All invoices", value: rows.length, sub: UI.date(data.as_of), filter: "all", active: true },
          { label: "Late", value: rows.filter(isLate).length, filter: "late" },
          { label: "Due soon", value: rows.filter((row) => !isLate(row)).length, sub: `within ${this.esc(data.within)} days`, filter: "due_soon" },
          { label: "Due today", value: rows.filter(isToday).length, filter: "due_today" },
        ], "Filter small supplier invoices");
        // someone must act on a late invoice or one due today; days still left are plain words
        const standing = (row) => isLate(row) ? UI.statusChip(`${plural(row.days_late, "day")} late`, "blocked", { act: true, reason: "Past the legal payment limit" })
          : isToday(row) ? UI.statusChip("Due today", "waiting", { act: true, reason: "The legal payment limit is today" })
          : UI.statusChip(`${plural(row.days_left, "day")} left`, "draft", { act: false });
        const mayPlan = Auth.can("payment.propose");
        const step = (row) => isLate(row) || !mayPlan ? UI.nextStep(isLate(row) ? "Review" : "View", { data: { rowOpen: "" }, title: this.msmeHandoff(row).nextStep })
          : UI.nextStep("Add to run", { href: "#/payments?view=to-pay", title: this.msmeHandoff(row).nextStep });
        const draw = (filter) => FinKit.table({
          label: "Small supplier payments", worklist: true, open: true, empty: "No invoices in this view",
          columns: [UI.supplierIdColumn("code"), { key: "invoice", label: "Invoice no.", type: "doc" }, { key: "supplier", label: "Supplier" },
            { key: "category", label: "Category", type: "person" }, { key: "deadline", label: "Pay by", type: "date" },
            { key: "standing", label: "Status", type: "status" }, { key: "total", label: "Amount", type: "money" }, UI.nextStepColumn()],
          rows: rows.filter((row) => filter === "all" || (filter === "late" ? isLate(row) : filter === "due_today" ? isToday(row) : !isLate(row))).map((row) => ({
            key: row.invoice, values: { deadline: row.deadline, total: row.total },
            cells: { code: UI.supplierIdCell(row.supplier_code), invoice: UI.documentNumber(row.invoice, { showType: false }),
              supplier: UI.tableText(this.supplierName(row.supplier, row.supplier_code)),
              category: UI.tableText(Terms.plain(row.msme_category)),
              deadline: `<span title="${this.esc(`${row.limit_days} days from acceptance${row.agreement ? "" : " (no agreement)"}`)}">${this.esc(UI.listDate(row.deadline))}</span>`,
              standing: standing(row), total: UI.listMoney(row.total), actions: step(row) },
          })),
        });
        box.innerHTML = `${rows.length ? tiles : ""}<div data-msme-table>${rows.length ? draw("all")
          : UI.emptyState({ title: "No small supplier invoice is late or due soon", icon: "ti-checks" })}</div><div data-msme-preview></div>`;
        if (!rows.length) return;
        const bind = () => UI.bindTable(box.querySelector("[data-msme-table]"), { onOpen: (key, opener) => {
          const row = rows.find((entry) => entry.invoice === key);
          UI.openPreview(box.querySelector("[data-msme-preview]"), {
            id: "msme-invoice-preview", title: this.supplierName(row.supplier, row.supplier_code),
            number: row.invoice, status: isLate(row) ? UI.statusChip(`${plural(row.days_late, "day")} late`, "blocked", { act: true })
              : UI.statusChip(isToday(row) ? "Due today" : `${plural(row.days_left, "day")} left`, "waiting", { act: true }), amount: UI.money(row.total, true), ...this.msmeHandoff(row),
            href: InvoicesView.canView() ? `#/invoices/${encodeURIComponent(row.invoice)}` : "",
            facets: [["Deadline", UI.date(row.deadline)], ["Accepted", UI.date(row.accepted_on)]],
            items: UI.facts([["Supplier invoice", this.esc(row.number)], ["Supplier category", this.esc(Terms.plain(row.msme_category))]]),
            insight: UI.insight({ summary: `${plural(row.limit_days, "day")} to pay from acceptance${row.agreement ? "" : " without a payment agreement"}` }),
            activity: row.accepted_on ? [{ title: "Accepted", date: row.accepted_on }] : [],
          }, { opener });
        } });
        bind();
        UI.bindFilterChips(box, (key) => {
          box.querySelector("[data-msme-table]").innerHTML = draw(key);
          bind();
        });
      }
    } catch {
      if (box.isConnected && isCurrent()) box.innerHTML = this.error("Small supplier payments could not load");
    }
  },

  // ---------------------------------------------------------------- supplier statements

  async statements(body, id) {
    // The card stays for every role; the imported statements need invoice.view or payment.view.
    if (!Auth.can("invoice.view", "payment.view")) {
      body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Import a supplier statement</h2></div></div><div class="card-body">${this.withheld("Only AP imports a supplier statement.")}</div></section><section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Statements imported</h2></div></div><div class="card-body">${this.withheld("Supplier statements are not shown to your role.")}</div></section>`;
      return;
    }
    if (id) {
      body.innerHTML = UI.backLink(this.href("statements"), "Supplier statements") + '<div id="stmtResult" data-full-statement></div>';
      await this.loadVendors();
      if (!body.isConnected) return;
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
    const send = () => API.upload(`/api/reconciliation/vendor-statements?${query}`, form, {
      inputs: [input], buttons: [button], success: false, quiet: StatementColumns.needed,
    });
    const { ok, data } = await StatementColumns.upload(StatementColumns.VENDOR, file, `?supplier=${encodeURIComponent(supplier)}`, send);
    if (!button.isConnected) return;
    if (!ok) {
      const message = FinKit.errorText({ data }, "The statement was not imported.");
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
      `<p>${this.esc(message)}</p><a href="${href}">Open comparison</a>${StatementColumns.skippedHtml(data)}`);
    UI.actionToast({ outcome: "Statement ready", next: { message }, href });
    this.showStatement(data, button);
    this.loadStatements();
  },

  async loadStatements() {
    const list = document.getElementById("stmtList");
    if (!list) return;
    try {
      const rows = await API.getJSON("/api/reconciliation/vendor-statements");
      // the difference of each statement is in its own read; a few at a time
      const figures = new Map();
      const queue = [...rows];
      const next = async () => {
        while (queue.length) {
          const row = queue.shift();
          try { figures.set(row.id, (await API.getJSON(`/api/reconciliation/vendor-statements/${encodeURIComponent(row.id)}`)).comparison); }
          catch { /* the cell keeps its dash */ }
        }
      };
      await Promise.all([next(), next(), next(), next()]);
      const differences = (row) => Number(row.amount_differs) + Number(row.only_theirs) + Number(row.only_ours);
      const review = rows.filter((row) => differences(row)).length;
      const kind = (row) => differences(row) ? "review" : "matched";
      const tiles = FinKit.listToolbar({ chips: UI.filterChips({ label: "Filter supplier statements", items: [
        { key: "review", label: "Needs review", count: review },
        { key: "all", label: "All", count: rows.length, active: true },
      ] }) });
      if (!list.isConnected) return;
      list.innerHTML = tiles + '<div class="card" data-statement-table></div>';
      const host = list.querySelector("[data-statement-table]");
      const mayExplain = Auth.can("invoice.book");
      const draw = (key) => {
        const shown = rows.filter((row) => key === "all" || kind(row) === key);
        const diff = (row) => figures.get(row.id)?.difference;
        host.innerHTML = FinKit.table({
          label: "Supplier statements", worklist: true, open: true, emptyText: "No supplier statements.",
          columns: [UI.supplierIdColumn("code"), { key: "supplier", label: "Supplier" },
            { key: "period", label: "Period", width: 130, sort: false }, { key: "date", label: "Imported", type: "date" },
            { key: "lines", label: "Lines matched", width: 112 }, { key: "status", label: "Status", type: "status" },
            { key: "difference", label: "Difference", type: "money" }, UI.nextStepColumn()],
          rows: shown.map((row) => ({
            key: row.id, values: { period: row.period_from, lines: row.lines, date: row.imported_at, difference: diff(row) ?? "" },
            cells: { code: UI.supplierIdCell(row.supplier_code), supplier: UI.tableText(this.supplierName(row.supplier, row.supplier_code)),
              period: UI.tableText(`${UI.listDate(row.period_from)} – ${UI.listDate(row.period_to)}`),
              lines: `${this.esc(figures.get(row.id)?.matched ?? Number(row.lines) - differences(row))} of ${this.esc(figures.get(row.id)?.imported ?? row.lines)}`,
              date: FinKit.day(row.imported_at),
              status: kind(row) === "matched" ? FinKit.status("Matched")
                : FinKit.status("Needs review", { act: mayExplain, reason: `Amount differs ${row.amount_differs} · missing in our books ${row.only_theirs} · missing on their statement ${row.only_ours}` }),
              difference: diff(row) == null ? "—" : Number(diff(row)) ? `<span class="is-late">${UI.listMoney(diff(row))}</span>` : UI.listMoney(diff(row)),
              actions: UI.nextStep(kind(row) === "review" && mayExplain ? "Review" : "View", { data: { rowOpen: "" } }) },
          })),
          foot: shown.length ? { supplier: "Total", difference: FinKit.totalMoney(shown.map((row) => diff(row))) } : null,
        });
        UI.bindTable(host, { onOpen: (id) => { location.hash = this.href("statements", { statement: id }); } });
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

  /**
   * One supplier statement as a record: the supplier and what they say we owe as the title, the comparison as header facts,
   * the trail Imported, Matched, Explained, and one table of lines. "Mark explained" asks for the reason of the first line left.
   */
  showFullStatement(host, statement) {
    this.statement = statement;
    this.statementLine = null;
    const comparison = statement.comparison || {};
    const name = this.supplierName(statement.supplier, statement.supplier_code);
    const unmatched = statement.results.filter((row) => row.outcome !== "matched" && row.row_no != null);
    const open = unmatched.filter((row) => !row.resolved_by);
    const mayExplain = Auth.can("invoice.book");
    const day = (iso) => iso ? UI.date(iso, { short: true }) : "";
    const status = UI.statusChip(open.length ? "Needs review" : "Matched", open.length ? "waiting" : "approved", { act: true, reason: open.length ? "A line differs from our books" : "" });
    const matched = Number(comparison.matched ?? 0);
    const imported = Number(comparison.imported ?? statement.results.length);
    const steps = [
      { name: "Imported", state: "done", lines: [day(statement.imported_at), this.esc(UI.person(statement.imported_by, "", ""))] },
      { name: "Matched", state: matched === imported ? "done" : "part", lines: [{ text: `${matched} of ${imported} lines matched`, tone: "amount" }] },
      ...(unmatched.length ? [{ name: "Explained", state: open.length ? "now" : "done",
        lines: [`${unmatched.length - open.length} of ${unmatched.length} explained`, open.length ? "With you" : ""] }] : []),
    ];
    const first = open[0];
    const money = (row) => UI.money(String(row.their_amount ?? row.our_amount ?? "0"), true);
    const sentence = first
      ? `<b>${plural(open.length, "line")} to explain</b> · <span class="is-red">${this.esc(`${Terms.plain(first.doc_type)} ${first.doc_no || ""}`.trim())} for ${this.esc(money(first))}: ${this.esc(first.reason || this.OUTCOMES[first.outcome] || "")}</span>`
      : unmatched.length ? "<b>Every difference is explained</b>" : "<b>Matched</b> · every line agrees with our books";
    const primary = open.length && mayExplain ? '<button type="button" class="btn btn-primary" id="stmtMarkExplained">Mark explained</button>' : "";
    const activity = statement.imported_at ? [{ title: "Statement imported", date: statement.imported_at }] : [];
    const tabs = [
      { key: "lines", label: "Lines", count: statement.results.length, html: statement.results.length
        ? `<div data-statement-lines>${this.statementTable(statement, "all")}</div>` : UI.emptyState({ title: "This statement has no readable lines", icon: "ti-file-off" }) },
      { key: "history", label: "History", html: DocTimeline.table(activity.map((entry) => ({ at: entry.date, who: "—", what: entry.title })), "Nothing has happened yet.") },
    ];
    host.innerHTML = UI.recordHeader({
      number: "", title: name, value: UI.listMoney(comparison.theirs ?? "0"), status,
      facts: [["Supplier ID", this.esc(statement.supplier_code)],
        ["Period", this.esc(`${UI.listDate(statement.period_from)} – ${UI.listDate(statement.period_to)}`)],
        ["Our books", UI.listMoney(comparison.ours ?? "0")],
        ["Difference", Number(comparison.difference) ? `<span class="fin-late-text">${UI.listMoney(comparison.difference)}</span>` : UI.listMoney(comparison.difference ?? "0")],
        ["Lines matched", this.esc(`${matched} of ${imported}`)]],
      more: [UI.moreItem("Import a newer statement", { id: "stmtImportNewer", icon: "upload" })],
    }) + UI.trailCard({ label: "Statement progress", steps, status: sentence, action: primary })
      + FinKit.tabsCard("statementTabs", tabs, "lines");
    host.querySelector("h1")?.setAttribute("data-fixed-title", "");  // the router would otherwise write the tab's name over the title
    const lines = host.querySelector("[data-statement-lines]");
    if (lines) {
      UI.bindTable(lines);
      this.wireStatementLines(lines, host);
    }
    host.querySelector("#stmtMarkExplained")?.addEventListener("click", () => {
      this.statementLine = first.row_no;
      void this.explainDialog();
    });
    host.querySelector("#stmtImportNewer")?.addEventListener("click", () => { location.hash = this.href("statements"); });
    UI.enhanceTables(host);
  },

  /** Ask for the reason a line differs, then record it against the line chosen (or the first one left). */
  async explainDialog() {
    const line = (this.statement.results || []).find((row) => String(row.row_no) === String(this.statementLine));
    const values = await InvoicesView.decisionDialog(`Explain ${line ? `${Terms.plain(line.doc_type)} ${line.doc_no || ""}`.trim() : "this difference"}`, { required: true });
    if (values) await this.explainStatement(values.text);
  },

  showStatement(statement, opener) {
    const host = document.getElementById("stmtResult");
    if (!host) return;
    if (host.hasAttribute("data-full-statement")) { this.showFullStatement(host, statement); return; }
    this.statement = statement;
    this.statementLine = null;
    const detail = '<div data-statement-detail></div>';
    const resolution = '<div data-statement-resolution role="group" aria-label="Supplier statement action"></div>'; // a slot the side panel keeps while it is empty
    const open = statement.results.filter((row) => row.outcome !== "matched" && row.row_no != null && !row.resolved_by);
    const mayExplain = Auth.can("invoice.book");
    const name = this.supplierName(statement.supplier, statement.supplier_code);
    const status = UI.statusChip(open.length ? "Needs review" : "Matched", open.length ? "waiting" : "approved", { act: true, reason: open.length ? "A line differs from our books" : "" });
    const activity = statement.imported_at ? [{ title: "Statement imported", date: statement.imported_at }] : [];
    const options = {
      id: "statement-preview", title: name, status,
      nextStep: open.length ? "Review differences" : "",
      href: this.href("statements", { statement: statement.id }),
      facets: [["From", UI.date(statement.period_from)], ["To", UI.date(statement.period_to)],
        ["Imported", statement.imported_at ? UI.date(statement.imported_at) : ""], ["Needs review", this.esc(open.length)]],
      activity, insight: statement.explained_words ? UI.insight({ summary: statement.explained_words }) : "",
      items: detail, footer: resolution,
    };
    if (host.hasAttribute("data-full-statement")) {
      // a record: header, then Comparison and History
      host.innerHTML = UI.recordHeader({
        number: `Statement ${statement.id}`, title: name, status,
        facts: [["Period", this.esc(`${UI.listDate(statement.period_from)} – ${UI.listDate(statement.period_to)}`)],
          ["Imported", statement.imported_at ? UI.date(statement.imported_at) : ""], ["Needs review", this.esc(open.length)]],
      }) + `<section class="card rec-doc-tabs">${UI.tabs("statementTabs", [
        { key: "comparison", label: "Comparison", html: `${detail}${resolution}${UI.card({ title: "Other statements", body: '<div data-other-statements>None</div>' })}` },
        { key: "history", label: "History", html: DocTimeline.table(activity.map((entry) => ({ at: entry.date, who: "—", what: entry.title })), "Nothing has happened yet.") },
      ])}</section>`;
      void this.otherStatements(host.querySelector("[data-other-statements]"), statement.id);
    } else {
      const panel = host.querySelector("dialog[open]");
      if (panel) UI.refreshPanel(panel, options);
      else UI.openPreview(host, options, { opener });
    }
    const result = host.querySelector("[data-statement-detail]");
    const action = host.querySelector("[data-statement-resolution]");
    const comparison = statement.comparison;
    const summary = comparison?.imported ? FinKit.figures([
      ["Their statement", UI.listMoney(comparison.theirs)], ["Our books", UI.listMoney(comparison.ours)],
      ["Difference", UI.listMoney(comparison.difference), Number(comparison.difference) ? "bad" : ""],
      ["Lines matched", escapeHtml(`${comparison.matched} of ${comparison.imported}`)],
    ], "Statement comparison totals") : "";
    result.innerHTML = summary + `<section class="card" style="margin-bottom:var(--space-3);"><div class="card-head"><h2 class="card-title">Statement comparison</h2></div>
      ${(statement.unreadable || []).length ? UI.callout("warning", "Lines that could not be read",
        `<details><summary>${plural(statement.unreadable.length, "line")} to review</summary>
          <ul class="u-list">${statement.unreadable.map((row) => `<li>Line ${this.esc(row.row)} · ${this.esc(row.why)}</li>`).join("")}</ul></details>`) : ""}
      ${statement.results.length ? `${this.statementTiles(statement.results)}<div data-statement-lines></div>`
        : UI.emptyState({ title: "This statement has no readable lines", icon: "ti-file-off" })}</section>`;
    if (statement.results.length) {
      const lines = result.querySelector("[data-statement-lines]");
      const draw = (key) => {
        lines.innerHTML = this.statementTable(statement, key);
        UI.bindTable(lines);
        this.wireStatementLines(lines, host);
      };
      draw("all");
      UI.bindFilterChips(result, draw);
    }
    if (!mayExplain) {
      action.innerHTML = "";
    } else {
      action.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Explain a difference</h2></div></div><div class="card-body">${UI.decisionBar({
        note: open.length ? `${plural(open.length, "line")} to explain` : "Every difference is explained",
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
  },

  async otherStatements(host, id) {
    try {
      const all = await API.getJSON("/api/reconciliation/vendor-statements");
      if (!host.isConnected) return;
      const rows = all.filter((row) => String(row.id) !== String(id)).slice(0, 4);
      if (!rows.length) { host.closest(".card")?.remove(); return; }
      host.innerHTML = `<ul class="u-plain-list u-stack">${rows.map((row) =>
        `<li><a href="${this.esc(this.href("statements", { statement: row.id }))}">${this.esc(this.supplierName(row.supplier, row.supplier_code))}</a>
          · ${UI.date(row.period_to)}</li>`).join("")}</ul>`;
    } catch { /* Leave the empty state in place. */ }
  },

  /** A line a person can explain: not matched, has a row number, not yet explained. */
  canExplainLine(row) {
    return Auth.can("invoice.book") && row.outcome !== "matched" && row.row_no != null && !row.resolved_by;
  },

  statementTiles(rows) {
    const matched = rows.filter((row) => row.outcome === "matched").length;
    const unexplained = rows.filter((row) => this.canExplainLine(row)).length;
    return this.tiles([
      { label: "All lines", value: rows.length, filter: "all", active: true },
      { label: "Matched", value: matched, filter: "matched" },
      { label: "Differences", value: rows.length - matched, filter: "differences" },
      { label: "Unexplained", value: unexplained, filter: "unexplained" },
    ], "Filter statement lines");
  },

  /** A statement line's result in words. */
  OUTCOMES: { matched: "Matched", amount_differs: "Amount differs", only_theirs: "Missing in our books", only_ours: "Missing on their statement" },

  /** The comparison as a work list: one row per statement line, one button each. */
  statementTable(statement, filter = "all") {
    // payments and credit notes are shown the way the supplier sends them
    const amount = (row, value) => value == null ? "" : ["payment", "credit_note", "debit_note"].includes(row.doc_type)
      ? String(value).startsWith("-") ? String(value).slice(1) : `-${value}` : value;
    const money = (row, value) => value == null || value === "" ? "—" : UI.listMoney(amount(row, value));
    const shown = statement.results.filter((row) => filter === "all" || (filter === "matched" ? row.outcome === "matched"
      : filter === "differences" ? row.outcome !== "matched" : this.canExplainLine(row)));
    return UI.dataTable({
      label: "Statement lines", worklist: true, empty: "No statement lines in this view",
      columns: [{ key: "line", label: "Their reference" }, { key: "their", label: "Their amount", type: "money", width: 108 },
        { key: "ours", label: "Our books", type: "money", width: 108 }, { key: "difference", label: "Difference", type: "money", width: 108 },
        { key: "result", label: "Status", type: "status" }, UI.nextStepColumn()],
      rows: shown.map((row, index) => {
        const notes = [row.reason, row.flag, row.note].filter(Boolean).join(" · ");
        const invoice = /^(PI|INV)-/.test(row.our_ref || "") && Auth.can("invoice.view", "invoice.match", "invoice.approve");
        const step = this.canExplainLine(row) ? UI.nextStep("Review", { data: { statementLine: row.row_no }, title: "Choose this line to explain it" })
          : invoice ? UI.nextStep("View", { href: `#/invoices/${encodeURIComponent(row.our_ref)}` })
          : UI.nextStep("View", { data: { lineNote: notes || "Nothing more to add." }, title: "Show the note on this line" });
        return { key: index, values: { their: row.their_amount, ours: row.our_amount, difference: row.difference },
          cells: { line: UI.tableText(`${UI.listDate(row.doc_date)} · ${Terms.plain(row.doc_type)} ${row.doc_no}`, "", `${row.doc_no}${row.our_ref ? ` · ours ${row.our_ref}` : ""}`),
            their: money(row, row.their_amount), ours: money(row, row.our_amount),
            difference: Number(row.difference ?? (row.outcome === "only_theirs" ? row.their_amount : 0)) ? `<span class="is-late">${money(row, row.difference ?? row.their_amount)}</span>` : "—",
            result: row.outcome === "matched" ? FinKit.status("Matched") : row.resolved_by ? FinKit.status("Explained", { reason: notes })
              : FinKit.status(this.OUTCOMES[row.outcome] || FinKit.word(row.outcome), { act: this.canExplainLine(row), reason: notes }),
            actions: step } };
      }),
    });
  },

  /** Review picks the line to explain; a View with only a note shows the note. */
  wireStatementLines(lines, host) {
    lines.querySelectorAll("[data-statement-line]").forEach((button) => button.addEventListener("click", () => {
      this.statementLine = button.dataset.statementLine;
      lines.querySelectorAll("tr[aria-current]").forEach((row) => row.removeAttribute("aria-current"));
      button.closest("tr").setAttribute("aria-current", "true");
      const reason = host.querySelector("#stmtExplain");
      if (reason) { reason.value = ""; reason.focus(); }
      if (host.hasAttribute("data-full-statement")) { void this.explainDialog(); return; }
      this.note("stmtExplainNote", `Line ${this.statementLine} selected`);
    }));
    lines.querySelectorAll("[data-line-note]").forEach((button) => button.addEventListener("click", () => UI.toast(button.dataset.lineNote, "info")));
  },

  async explainStatement(noteText) {
    const selected = this.statementLine == null ? null : { value: this.statementLine };
    const note = (typeof noteText === "string" ? noteText : document.getElementById("stmtExplain")?.value || "").trim();
    if (!selected || !note) {
      this.note("stmtExplainNote", "Select an unmatched line and enter the explanation.");
      return;
    }
    const button = document.getElementById("stmtExplainGo") || { disabled: false, isConnected: true };
    button.disabled = true;
    const id = this.statement.id;
    try {
      const result = await API.postJSON(`/api/reconciliation/vendor-statements/${encodeURIComponent(id)}/lines/${encodeURIComponent(selected.value)}/resolve`, { note });
      if (!result.ok) {
        this.note("stmtExplainNote", FinKit.errorText(result, "The explanation was not saved."));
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
        tabs.innerHTML = FinKit.listToolbar({ chips: UI.filterChips({ label: "Bank lines", items: [
          { key: "unmatched", label: "Not matched", count: open.length, active: key === "unmatched" },
          { key: "matched", label: "Matched", count: matched.length, active: key === "matched" },
          { key: "all", label: "All", count: open.length + matched.length, active: key === "all" },
        ] }) });
        UI.bindFilterChips(tabs, draw);
        this.drawBank(box, key, open, matched);
      };
      draw(this.bankView || (open.length || !matched.length ? "unmatched" : "matched"));
    } catch (error) {
      box.innerHTML = this.error("Bank lines could not load", error, "bank lines");
    }
  },

  /** The bank's own words for a line (its narration), with its reference on hover. */
  bankLine(row) {
    return UI.tableText(row.narration || "Bank line", "", [row.narration, row.utr && `Bank reference ${row.utr}`].filter(Boolean).join("\n"));
  },

  /** Not matched, matched or all lines in one table: date, narration, reference, Withdrawal, Deposit, status. No total: money in and out are never added. */
  drawBank(box, key, open, matched) {
    const mayConfirm = Auth.can("payment.propose");
    const how = { matched: "Automatic", waiting: "Payment not recorded", confirmed: "Confirmed by a person" };
    const rows = [...(key === "matched" ? [] : open.map((row) => ({ ...row, kind: "open" }))), ...(key === "unmatched" ? [] : matched.map((row) => ({ ...row, kind: "matched" })))];
    const single = (row) => mayConfirm && row.kind === "open" && row.direction !== "credit" && row.suggestions.length === 1;
    const deposit = (row) => row.direction === "credit";
    box.innerHTML = `<div class="card">${FinKit.table({
      label: key === "matched" ? "Matched bank lines" : "Bank lines", worklist: true, open: true,
      emptyText: key === "matched" ? "No matched bank lines." : "No bank line is waiting to be matched.",
      columns: [{ key: "date", label: "Date", type: "date" }, { key: "line", label: "Narration" }, { key: "ref", label: "Reference", type: "doc" },
        { key: "withdrawal", label: "Withdrawal", type: "money" }, { key: "deposit", label: "Deposit", type: "money" },
        { key: "status", label: "Status", type: "status" }, UI.nextStepColumn()],
      rows: rows.map((row) => ({
        key: `${row.kind}:${row.id}`, values: { date: row.value_date, withdrawal: deposit(row) ? "" : row.amount, deposit: deposit(row) ? row.amount : "" },
        cells: { date: row.value_date || "—", line: this.bankLine(row), ref: row.utr ? UI.documentNumber(row.utr) : "—",
          withdrawal: deposit(row) ? "—" : UI.listMoney(row.amount), deposit: deposit(row) ? UI.listMoney(row.amount) : "—",
          status: row.kind === "open" ? UI.statusChip("Not matched", "waiting", { act: true, reason: row.why || "" })
            : UI.statusChip("Matched", "draft", { act: false, reason: [how[row.status] || row.status, row.payment_no].filter(Boolean).join(" · ") }),
          actions: single(row) ? UI.nextStep("Confirm", { data: { bankConfirm: row.id }, title: `Match to ${row.suggestions[0]}` })
            : UI.nextStep(row.kind === "open" ? "Review" : "View", { data: { rowOpen: "" } }) },
      })),
    })}</div>`;
    UI.bindTable(box, { onOpen: (id, opener) => {
      const [kind, rowId] = id.split(":");
      const row = rows.find((entry) => entry.kind === kind && String(entry.id) === rowId);
      if (!row) return;
      this.bankLinePanel(row, opener, how);
    } });
    box.querySelectorAll("[data-bank-confirm]").forEach((button) => button.addEventListener("click", (event) => {
      event.stopPropagation();
      const row = rows.find((entry) => entry.kind === "open" && String(entry.id) === button.dataset.bankConfirm);
      const payment = row.suggestions[0];
      UI.confirmInline(button, {
        question: `Match to ${payment}?`, yesLabel: "Confirm",
        onYes: async () => {
          const result = await API.postJSON(`/api/reconciliation/bank-lines/${encodeURIComponent(row.id)}/confirm`, { payment });
          if (!result.ok) throw new Error(FinKit.errorText(result, "The payment was not confirmed."));
          UI.actionToast({ outcome: "settled", number: payment, next: { message: "Bank statement matched to the payment" }, href: this.href("bank") });
          await this.loadBank();
        },
      });
    }));
  },

  capital(text) { return String(text).replace(/^./, (first) => first.toUpperCase()); },

  /** The "From the bank" group every bank line panel starts with. */
  bankFacts(row) {
    return { label: "From the bank", html: UI.panelRows([
      ["Narration", this.esc(row.narration || "—")],
      ["Reference", row.utr ? this.esc(row.utr) : "—"],
      ["Date", row.value_date ? UI.date(row.value_date) : "—", row.imported_at ? `statement imported ${UI.listDate(FinKit.day(row.imported_at))}` : ""],
    ]) };
  },

  /**
   * The side panel of a bank line (grouped layout): from the bank, why it is not matched, and what it is (one choice:
   * match to a payment, a bank charge, a bank return or not purchasing). The button at the bottom follows the choice.
   */
  bankLinePanel(row, opener, how) {
    const host = document.getElementById("bankPreview");
    const credit = row.direction === "credit";
    const base = { id: "bank-line-preview", title: row.narration || "Bank line", amount: row.amount, amountNote: credit ? "deposit" : "withdrawal",
      subtitle: `Bank line${row.value_date ? ` · ${UI.date(row.value_date)}` : ""}${row.utr ? ` · ${this.esc(row.utr)}` : ""}` };
    if (row.kind === "matched") {
      UI.openPreview(host, { ...base, status: UI.statusChip(how[row.status] || FinKit.word(row.status), "approved", { act: false }),
        href: row.payment_no && PaymentsView.canRead() ? "#/payments/" + encodeURIComponent(row.payment_no) : "",
        groups: [this.bankFacts(row), { label: "Matched to", html: UI.panelRows([
          ["Payment", row.payment_no ? UI.documentNumber(row.payment_no) : "—"], ["How", this.esc(how[row.status] || row.status || "—")], ...(row.why ? [["Difference accepted", this.esc(row.why)]] : [])]) }],
      }, { opener });
      return;
    }
    const mayPropose = Auth.can("payment.propose");
    const mayRecord = credit && Auth.can("payment.record") && row.suggestions.length > 0;
    const choices = [];
    if (!credit && mayPropose) choices.push({ value: "match", label: "Match to a payment", hint: row.suggestions.length ? "Pick one of ours" : "No payment has this amount; a difference needs a reason" });
    if (mayRecord) choices.push({ value: "return", label: "Returned payment", hint: "A payment of ours that the bank sent back" });
    if (!credit && mayPropose && (row.choices || []).includes("bank_charge")) choices.push({ value: "bank_charge", label: "Bank charge", hint: "Recorded against the bank charges account" });
    if (mayPropose) choices.push({ value: "not_ours", label: "Not purchasing", hint: "Money in or out that is not part of buying (a sales receipt)" });
    const others = credit ? [] : row.other_amounts || []; // payments of another amount
    const named = others.some(({ payment }) => `${row.narration || ""} ${row.why || ""}`.includes(payment));
    const first = (choices.find(({ value }) => (value === "match" || value === "return") && (row.suggestions.length || named)) || choices.at(-1))?.value;
    choices.forEach((choice) => { choice.checked = choice.value === first; });
    const payments = row.suggestions.map((payment) => `<option value="${this.esc(payment)}">${this.esc(payment)}</option>`).join("")
      + others.map(({ payment, amount }) => `<option value="${this.esc(payment)}" data-differs>${this.esc(payment)} · ${UI.money(amount, true)}</option>`).join("");
    const what = choices.length ? `${UI.panelChoices("what", choices)}
      <label class="field" data-bank-payment hidden>Payment<select name="payment"${payments ? "" : " disabled"}>${payments || '<option value="">No suggested payment</option>'}</select></label>
      <p class="note" data-bank-gap role="status" hidden></p>
      <label class="field" data-bank-reason hidden><span data-bank-reason-label>Reason</span><textarea name="reason" rows="2"></textarea></label>` : "";
    const panel = UI.openPreview(host, { ...base, status: UI.statusChip("Not matched", "waiting", { act: true }),
      groups: [this.bankFacts(row),
        { label: "Why not matched", html: UI.panelValue(this.esc(this.capital(row.why || "No payment fits this line")),
          { note: row.suggestions.length ? `Could be ${row.suggestions.join(", ")}` : "" }) },
        choices.length ? { label: "What it is", html: `<div class="sp-fields">${what}</div>` } : null].filter(Boolean),
      form: "bank-line-form", footer: choices.length ? UI.panelButtons({ form: "bank-line-form", primary: "Confirm payment" }) : "",
    }, { opener });
    if (!choices.length) return;
    const form = panel.querySelector("form");
    const primary = panel.querySelector("[data-panel-primary]");
    const labels = { match: "Confirm payment", return: "Record bank return", bank_charge: "Record as bank charge", not_ours: "Mark as not purchasing" };
    const reasonWords = { return: "Reason (the bank's reason for the return)", not_ours: "Reason (needed)", bank_charge: "Reason (optional)" };
    const gapOf = () => form.elements.what.value === "match" && others.find(({ payment }) => payment === form.elements.payment.value);
    const sync = () => {
      const choice = form.elements.what.value;
      const gap = gapOf();
      primary.textContent = gap ? "Accept difference" : labels[choice];
      const gapNote = form.querySelector("[data-bank-gap]");
      gapNote.hidden = !gap;
      gapNote.textContent = gap ? `The bank took ${UI.money(String(gap.difference).replace("-", ""), true)} ${String(gap.difference).startsWith("-") ? "less" : "more"} than the payment.` : "";
      form.querySelector("[data-bank-payment]").hidden = !["match", "return"].includes(choice);
      form.querySelector("[data-bank-reason]").hidden = choice === "match" && !gap;
      form.querySelector("[data-bank-reason-label]").textContent = gap ? "Reason for accepting the difference" : reasonWords[choice] || "Reason";
    };
    form.addEventListener("change", sync);
    sync();
    const note = panel.querySelector("[data-panel-notice]");
    const saved = (outcome, message, number) => {
      UI.actionToast({ outcome, number, next: { message }, href: this.href("bank") });
      panel.querySelector("[data-close-panel]").click();
      void this.loadBank();
    };
    form.onsubmit = async (event) => {
      event.preventDefault();
      note.textContent = "";
      const choice = form.elements.what.value;
      const payment = form.elements.payment.value;
      const reason = form.elements.reason.value.trim();
      if ((choice === "match" || choice === "return") && !payment) { note.textContent = "Pick the payment first."; return; }
      if (gapOf() && !reason) { note.textContent = "Enter a reason for accepting the difference."; return; }
      if ((choice === "return" || choice === "not_ours") && !reason) {
        note.textContent = choice === "return" ? "Give the bank's reason for the return." : "Enter a reason for leaving this bank line out of purchasing.";
        return;
      }
      primary.disabled = true;
      try {
        const id = encodeURIComponent(row.id);
        if (choice === "return") {
          const body = new FormData();
          body.append("reason", reason);
          body.append("value_date", row.value_date || businessToday());
          body.append("bank_line_id", row.id);
          const result = await API.postForm(`/api/payments/${encodeURIComponent(payment)}/failed`, body);
          if (!result.ok) { note.textContent = FinKit.errorText(result, "The return was not recorded."); return; }
          saved("returned by the bank", "The invoices return to payments due", payment);
          return;
        }
        const call = { match: ["confirm", gapOf() ? { payment, reason } : { payment }], bank_charge: ["bank-charge", { reason }], not_ours: ["not-ours", { reason }] }[choice];
        const result = await API.postJSON(`/api/reconciliation/bank-lines/${id}/${call[0]}`, call[1]);
        if (!result.ok) { note.textContent = FinKit.errorText(result, "The bank line was not updated."); return; }
        if (choice === "match") saved("settled", "Bank statement matched to the payment", payment);
        else if (choice === "bank_charge") saved("Bank charge recorded", "Booked to the bank charges account");
        else saved("Bank line marked as not purchasing", "Removed from open bank lines");
      } catch {
        note.textContent = "The bank line was not updated. Reload the page to try again.";
      } finally { primary.disabled = false; }
    };
  },
};

Nav.menus.find((menu) => menu.key === "reconciliation").tabs.unshift(
  ["overview", "Overview", "reconciliation-overview", { needs: "invoice.view payment.view payment.propose track.view" }],
);
document.addEventListener("DOMContentLoaded", () => {
  Router.register("reconciliation-overview", { render: (container) => ReconciliationView.overview(container) });
}, { once: true });
