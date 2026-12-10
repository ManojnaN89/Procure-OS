/** Date filters and exportable tables for the management reports. */
const ReportsView = {
  counts: new Intl.NumberFormat("en-IN"),
  specs: {
    charts: { title: "Reports" }, // the charts the dashboards used to carry (board-charts.js)
    spend: { title: "Spend" },
    savings: {
      title: "Savings", columns: [["Month", "month", "month"], ["Compared with", "basis"], ["Savings", "amount", "money"], ["Items", "lines"]],
    },
    "supplier-performance": {
      title: "Supplier Performance",
      columns: [["Supplier", "supplier"], ["On time", "on_time", "percent"], ["Quality", "quality", "percent"],
        ["Price Stability", "price_stability", "percent"]],
    },
    "cycle-times": {
      title: "Cycle Times", columns: [["Stage", "stage"], ["Completed", "completed"], ["Median Days", "median_days"], ["90th Percentile", "p90_days"]],
      charts: [["Median Cycle Time", "stage", "median_days", null, "Working days"]],
    },
  },

  create(name) {
    return { render: (container, params) => this.render(container, name, params) };
  },

  format(value, kind) {
    if (value == null) return "—";
    if (kind === "money") return UI.wholeMoney(value);
    if (kind === "month") return /^\d{4}-\d{2}$/.test(value) ? UI.month(value) : String(value);
    if (kind === "percent") return `${this.count(value)}%`;
    if (typeof value === "number") return this.count(value);
    return String(value);
  },

  async render(container, name, params = {}, refresh) {
    if (name === "charts") return this.renderCharts(container);
    if (name === "overview") return this.renderOverview(container, params, refresh);
    if (name === "spend") return this.renderSpend(container, params, refresh);
    if (name === "savings") return this.renderSavings(container, params, refresh);
    const spec = this.specs[name];
    const turn = Router.turn;
    const query = new URLSearchParams();
    for (const key of ["start", "end", "group"]) if (params[key]) query.set(key, params[key]);
    const data = await API.getJSON(`/api/reports/${name}?${query}`);
    if (Router.turn !== turn || refresh?.isCurrent() === false) return;
    const columns = spec.columns;
    const rates = (row) => [row.on_time, row.quality, row.price_stability].filter((value) => value != null).map(Number);
    const lowest = (row) => Math.min(...rates(row));
    const rows = name === "supplier-performance" ? data.rows.slice().sort((a, b) =>
      lowest(a) - lowest(b) || a.supplier.localeCompare(b.supplier)) : data.rows;
    const charts = (spec.charts || []).map(([title, label, measure, kind, axis, info]) => DashKit.chart({
      title, axis, info,
      points: data.rows.filter((row) => row[measure] != null).map((row) => ({
        label: row[label],
        size: Math.abs(Number(row[measure])),
        text: this.format(row[measure], kind),
        tone: Number(row[measure]) < 0 ? "danger" : undefined,
      })),
    }));
    const filters = `<form class="filter-bar suite-filter-fields u-mb-3" data-report-filters>
        ${UI.filterDateField({ label: "From", name: "start", value: data.start })}
        ${UI.filterDateField({ label: "To", name: "end", value: data.end })}
      </form>`;
    const results =
      (charts.length && rows.length ? `<div class="dash-kit u-mb-3">${charts.join("")}</div>` : "") +
      UI.card({ body: this.table(spec.title, columns, rows) });
    this.paint(container, name, spec.title, data, filters, results, refresh, [{ title: spec.title, columns, rows }]);
  },

  /** The charts that left the dashboards (owner, 11 Dec): incoming supply by week, material readiness, AI calls, payments due. */
  async renderCharts(container) {
    const board = WorkViews.board();
    container.innerHTML = `<div class="page-header page-header-row"><h1>Reports</h1></div><div data-board-charts>${UI.loadingState(3, "Loading charts…")}</div>`;
    const host = container.querySelector("[data-board-charts]");
    if (!board) {
      host.innerHTML = '<div class="hb-empty">No charts for this role.</div>';
      return;
    }
    await BoardCharts.render(host, board);
  },

  async renderOverview(container, params, refresh) {
    const turn = Router.turn;
    const today = businessToday();
    const periods = this.savingsPeriods(today).map((period) => ({
      ...period, label: { month: "This month", quarter: "This quarter", year: "This financial year" }[period.key],
    }));
    const start = params.start || periods[1].start;
    const end = params.end || today;
    const dates = new URLSearchParams({ start, end });
    const report = (name, options = "") => API.getJSON(`/api/reports/${name}?${dates}${options}`);
    const [category, savings, cycle, figures, automatic, ppv] = await Promise.all([
      report("spend"), report("savings"), report("cycle-times"),
      API.getJSON(`/api/workspace/purchasing-figures?${dates}&top_suppliers=true`),
      API.getJSON(`/api/workspace/purchasing-figures?${dates}&automatic_orders=true`).catch(() => null),
      Auth.can("price.view") ? API.getJSON("/api/workspace/price-variance").catch(() => null) : null,
    ]);
    if (Router.turn !== turn || refresh?.isCurrent() === false) return;
    const money = (value) => value == null ? "No data yet" : UI.wholeMoney(value);
    const metric = (value, suffix) => value == null ? "No data yet" : this.count(value) + suffix;
    const open = (path, label) => `<a class="btn btn-sm" href="#/${path}?${dates}">${label}</a>`;
    const realised = savings.rows.filter((row) => row.basis === "Realised Savings");
    const top = figures.top_suppliers || [];
    const points = (rows, category) => rows.map((row) => ({ label: this.groupName(row.label, category), value: row.amount }));
    const tiles = [
      { label: "Spend", value: money(figures.spend), sub: "Before GST", tone: "teal", href: `#/reports/spend?${dates}` },
      { label: "Savings", value: realised.length ? DashKit.inr(this.spendTotal(realised), false) : "No data yet",
        sub: "Realised savings", tone: "teal", href: `#/reports/savings?${dates}` },
      { label: "Orders sent automatically", value: automatic ? automatic.share == null ? "No orders" : metric(automatic.share, "%") : "Unavailable",
        tone: "violet", sub: automatic?.rows.length ? `${automatic.rows.filter((row) => row.automatic).length} of ${plural(automatic.rows.length, "order")}` : "",
        href: `#/automated-report?from=${start}&to=${end}` },
      { label: "On-time delivery", value: metric(figures.on_time_pct, "%"), tone: "amber",
        sub: figures.judged_deliveries ? plural(figures.judged_deliveries, "delivery line") : "",
        href: `#/reports/supplier-performance?${dates}` },
    ];
    const columns = [["Supplier", "label"], ["Spend", "amount", "money"], ["On time", "on_time", "percent"], ["Score / 100", "score"]];
    const cycleColumns = [["Stage", "stage"], ["Median working days", "median_days"]];
    const savingsColumns = [["Compared with", "basis"], ["Savings", "amount", "money"]];
    const bases = [...this.savingsTotals(savings.rows)].map(([basis, row]) => ({ basis, amount: row.value }));
    const body = `<div class="dash-kit u-stack">
      ${UI.kpiRow(tiles, "Reports summary")}
      ${PriceVariance.monthlyLink(ppv)}
      <div class="suite-report-grid">
        ${UI.card({ title: "Spend by category", actions: open("reports/spend", "Open report"),
          body: Charts.hbar({ title: "Spend by category", points: points(category.rows, "category"), format: money }) })}
        ${UI.card({ title: "Top suppliers", actions: open("reports/supplier-performance", "Supplier performance"),
          body: top.length ? this.table("Top suppliers", columns, top) : UI.recordEmpty("No data yet") })}
      </div>
      <div class="suite-report-grid">
        ${AutomatedReportView.summaryCard(figures, dates)}
        ${cycle.rows.length ? UI.card({ title: "Cycle time", body: this.table("Cycle time", cycleColumns, cycle.rows) }) : ""}
        ${bases.length ? UI.card({ title: "Savings by source", body: this.table("Savings by source", savingsColumns, bases) }) : ""}
      </div></div>`;
    const filters = `<form class="filter-bar suite-filter-fields u-mb-3" data-report-filters>
      <div data-overview-periods>${UI.filterChips({ label: "Report period", items: [...periods, { key: "custom", label: "Custom" }] })}</div>
      ${UI.filterDateField({ label: "From", name: "start", value: start })}
      ${UI.filterDateField({ label: "To", name: "end", value: end })}</form>`;
    this.paint(container, "overview", "Reports", { start, end, group: "category" }, filters, body, refresh, [
      ...(top.length ? [{ title: "Top suppliers", columns, rows: top, group: "supplier" }] : []),
      ...(cycle.rows.length ? [{ report: "cycle-times", title: "Cycle time", columns: cycleColumns, rows: cycle.rows }] : []),
      ...(bases.length ? [{ report: "savings", title: "Savings by source", columns: savingsColumns, rows: bases }] : []),
    ]);
    const form = container.querySelector("[data-report-filters]");
    const chips = form.querySelector("[data-overview-periods]");
    const active = end === today && (periods.find((period) => period.key === chips.dataset.preferred && period.start === start)
      || periods.find((period) => period.start === start));
    chips.querySelectorAll("[data-filter-key]").forEach((chip) =>
      chip.setAttribute("aria-pressed", String(chip.dataset.filterKey === (active?.key || "custom"))));
    if (refresh) return;
    const actions = container.querySelector(".page-actions");
    actions.innerHTML = '<button type="button" class="btn btn-sm" data-export="report-overview">Download Excel</button>';
    actions.firstElementChild.onclick = async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        const query = container.querySelector(".page-header").dataset.exportQuery;
        const response = await Auth.fetch(`/api/workspace/report-download?${query}`);
        if (!response.ok) throw new Error("Download failed");
        const href = URL.createObjectURL(await response.blob());
        const link = document.createElement("a");
        link.href = href;
        link.download = "procurement-report.xlsx";
        link.click();
        setTimeout(() => URL.revokeObjectURL(href), 1000);
        UI.toast("Procurement report downloaded.");
      } catch { UI.toast("The procurement report could not be downloaded.", "error"); }
      finally { button.disabled = false; }
    };
    UI.bindFilterChips(chips, (key) => {
      chips.dataset.preferred = key;
      if (key === "custom") { form.elements.start.focus(); return; }
      form.elements.start.value = UI.filterDateText(periods.find((period) => period.key === key).start);
      form.elements.end.value = UI.filterDateText(today);
      form.elements.end.dispatchEvent(new Event("change", { bubbles: true }));
    });
  },

  savingsTotals(rows) {
    const totals = new Map();
    for (const row of rows) {
      const amount = DashKit.paise(row.amount);
      if (amount == null) continue;
      const prior = totals.get(row.basis) || { amount: 0n, lines: 0 };
      const combined = prior.amount + amount;
      const absolute = combined < 0n ? -combined : combined;
      totals.set(row.basis, { amount: combined, lines: prior.lines + row.lines,
        value: `${combined < 0n ? "-" : ""}${absolute / 100n}.${String(absolute % 100n).padStart(2, "0")}` });
    }
    return totals;
  },

  async renderSavings(container, params, refresh) {
    const turn = Router.turn;
    const today = businessToday();
    const periods = this.savingsPeriods(today);
    const start = params.start || periods[2].start;
    const end = params.end || today;
    const query = new URLSearchParams({ start, end });
    const [data, figures] = await Promise.all([
      API.getJSON(`/api/reports/savings?${query}`),
      API.getJSON(`/api/workspace/purchasing-figures?${query}`).catch(() => null),
    ]);
    if (Router.turn !== turn || refresh?.isCurrent() === false) return;
    const filters = `<form class="filter-bar suite-filter-fields u-mb-3" data-report-filters>
      <div data-saving-periods>${UI.filterChips({ label: "Savings period", items: periods.map(({ key, label, start }) =>
        ({ key, label, active: data.start === start && data.end === today })) })}</div>
      ${UI.filterDateField({ label: "From", name: "start", value: data.start })}
      ${UI.filterDateField({ label: "To", name: "end", value: data.end })}
    </form>`;
    const totals = this.savingsTotals(data.rows);
    const tiles = [...totals].map(([label, { amount, lines }]) => ({
      label, value: DashKit.inr(amount, false), sub: plural(lines, "item"), tone: amount < 0n ? "danger" : "",
    }));
    const chart = DashKit.chart({
      title: "Savings by month and comparison", axis: "₹",
      info: "Each comparison has its own baseline. The figures should not be added across baselines.",
      points: data.rows.map((row) => ({ label: `${this.format(row.month, "month")} · ${row.basis}`,
        size: Math.abs(Number(row.amount)), text: this.format(row.amount, "money"),
        tone: Number(row.amount) < 0 ? "danger" : undefined })),
    });
    const { title, columns } = this.specs.savings;
    const realised = totals.get("Realised Savings");
    const negotiated = totals.get("Negotiated vs. First Quote");
    const chartPoints = (key) => (figures?.realised?.[key] || []).map((row) => ({
      label: key === "month" ? UI.month(row.label) : row.label, value: row.amount,
      tone: Number(row.amount) < 0 ? "danger" : "",
    }));
    const byBuyer = figures?.realised?.buyer || [];
    const buyerColumns = [["Buyer", "label"], ["Realised savings", "amount", "money"]];
    const summary = [
      realised && { label: "Total realised savings", value: UI.wholeMoney(realised.value), tone: realised.amount < 0n ? "danger" : "teal" },
      negotiated && { label: "Negotiated vs. first quote", value: UI.wholeMoney(negotiated.value), tone: negotiated.amount < 0n ? "danger" : "violet" },
      figures?.contract_pct != null && { label: "Bought on contract", value: this.count(figures.contract_pct) + "%", tone: "blue",
        sub: "Share of issued spend before GST" },
    ].filter(Boolean);
    const byMonth = chartPoints("month");
    const byCategory = chartPoints("category");
    const breakdowns = [
      byMonth.length && UI.card({ title: "Savings by month", body: Charts.bar({ title: "Realised savings by month",
        points: byMonth, format: (value) => UI.wholeMoney(value) }) }),
      byCategory.length && UI.card({ title: "By category", body: Charts.hbar({ title: "Realised savings by category",
        points: byCategory, format: (value) => UI.wholeMoney(value) }) }),
      byBuyer.length && UI.card({ title: "By buyer", body: this.table("Realised savings by buyer", buyerColumns, byBuyer) }),
      realised && UI.card({ title: "AI insight", body: UI.insight({ summary: `${UI.wholeMoney(realised.value)} in realised savings recorded across ${plural(realised.lines, "price measure")}.` }) }),
    ].filter(Boolean);
    const results = `<div class="suite-report u-stack">
      ${summary.length ? UI.kpiRow(summary, "Savings summary") : ""}
      ${tiles.length && !realised && !negotiated ? '<p class="cell-muted">No realised or negotiated savings recorded in this date range.</p>' : ""}
      ${breakdowns.length ? `<div class="suite-report-grid">${breakdowns.join("")}</div>` : ""}
      ${tiles.length ? UI.kpiRow(tiles, "Savings by comparison") + `<div class="suite-report-grid">
        <div class="dash-kit">${chart}</div>${UI.card({ title: "Comparison details", body: this.table(title, columns, data.rows) })}</div>`
        : '<p class="cell-muted" role="status">No savings recorded in this date range.</p>'}</div>`;
    this.paint(container, "savings", title, data, filters, results, refresh,
      [...(byBuyer.length ? [{ title: "By buyer", columns: buyerColumns, rows: byBuyer }] : []), { title, columns, rows: data.rows }]);
    const form = container.querySelector("[data-report-filters]");
    const chips = form.querySelector("[data-saving-periods]");
    const active = data.end === today && (periods.find((period) => period.key === chips.dataset.preferred && period.start === data.start)
      || periods.findLast((period) => period.start === data.start));
    chips.querySelectorAll("[data-filter-key]").forEach((chip) => {
      chip.setAttribute("aria-pressed", String(active?.key === chip.dataset.filterKey));
    });
    if (!refresh) UI.bindFilterChips(chips, (key) => {
      chips.dataset.preferred = key;
      form.elements.start.value = UI.filterDateText(periods.find((period) => period.key === key).start);
      form.elements.end.value = UI.filterDateText(businessToday());
      form.elements.end.dispatchEvent(new Event("change", { bubbles: true }));
    });
  },

  savingsPeriods(today) {
    const [year, month] = today.split("-").map(Number);
    const quarter = String(3 * Math.floor((month - 1) / 3) + 1).padStart(2, "0");
    return [
      { key: "month", label: "This month", start: today.slice(0, 7) + "-01" },
      { key: "quarter", label: "Quarter", start: `${year}-${quarter}-01` },
      { key: "year", label: "Year to date", start: `${month < 4 ? year - 1 : year}-04-01` },
    ];
  },

  header(title, data) {
    const exportQuery = new URLSearchParams({ start: data.start, end: data.end, group: data.group });
    const context = Router.context?.workArea ? "" : '<p class="control-context">Reports</p>';
    return `<div class="page-header page-header-row" data-export-query="${escapeHtml(exportQuery.toString())}">
      <div>${context}<h1>${escapeHtml(title)}</h1></div><div class="page-actions"></div></div>`;
  },

  async renderSpend(container, params, refresh) {
    const turn = Router.turn;
    const today = businessToday();
    const periods = this.savingsPeriods(today);
    const end = params.end || today;
    const [year, month] = end.split("-").map(Number);
    const start = params.start || (Number.isInteger(year) && Number.isInteger(month) ? `${year - Number(month < 4)}-04-01` : "");
    const group = params.group || "category";
    const previous = this.previousPeriod(start, end);
    const read = (from, to, grouping) => API.getJSON(`/api/reports/spend?${new URLSearchParams({ start: from, end: to, group: grouping })}`);
    const current = read(start, end, group);
    const dates = new URLSearchParams({ start, end });
    const [data, suppliers, prior, cycle] = await Promise.all([
      current,
      group === "supplier" ? current : read(start, end, "supplier").catch(() => null),
      previous ? read(previous.start, previous.end, "supplier").catch(() => null) : null,
      API.getJSON(`/api/reports/cycle-times?${dates}`).catch(() => null),
    ]);
    if (Router.turn !== turn || refresh?.isCurrent() === false) return;

    const groups = { category: "Category", supplier: "Supplier", month: "Month" };
    const groupLabel = groups[data.group];
    const filters = `<form class="card filter-bar suite-filter-fields suite-spend-filters" data-report-filters>
      <div data-spend-periods>${UI.filterChips({ label: "Report period", items: periods.map(({ key, label }) => ({ key, label })) })}</div>
      ${UI.filterDateField({ label: "From", name: "start", value: data.start })}
      ${UI.filterDateField({ label: "To", name: "end", value: data.end })}
      ${UI.filterSelect({ label: "Group by", name: "group", options: Object.entries(groups), value: data.group })}
      </form>`;
    const total = this.spendTotal(data.rows);
    const change = this.spendChange(total, prior && this.spendTotal(prior.rows));
    // Supplier buckets are disjoint for orders. Category buckets can count a multi-category order more than once.
    const orders = suppliers?.rows.reduce((sum, row) => sum + row.orders, 0);
    const needToOrder = cycle?.rows.find((row) => row.stage === "Need to PO");
    const kpis = UI.kpiRow([
      { label: "Total spend", value: DashKit.inr(total, false), sub: "Before GST" },
      { label: "Orders", value: orders == null ? "—" : this.count(orders) },
      { label: "Suppliers", value: suppliers ? this.count(suppliers.rows.length) : "—" },
      ...(needToOrder?.median_days != null ? [{ label: "Need to order", value: this.count(needToOrder.median_days),
        sub: "Median working days", href: `#/reports/cycle-times?${dates}` }] : []),
      { label: "Change vs previous period", value: change, sub: prior ? `${UI.date(prior.start)} – ${UI.date(prior.end)}` : "" },
    ], "Spend summary");
    const chart = DashKit.chart({
      title: `Spend by ${groupLabel.toLowerCase()}`, axis: "₹", stacked: true, empty: "No spend in this date range",
      points: data.rows.map((row) => ({ label: this.groupName(row.label, data.group), size: Math.abs(Number(row.amount)), text: UI.wholeMoney(row.amount) })),
    });
    const spend = (title, label, rows) => ({ title, group: label.toLowerCase(),
      rows: rows?.map((row) => ({ ...row, label: this.groupName(row.label, label.toLowerCase()) })),
      columns: [[label, "label"], ["Spend before GST", "amount", "money"], ["Orders", "orders"]] });
    const grouped = spend(`${groupLabel} totals`, groupLabel, data.rows);
    const bySupplier = data.group === "supplier" ? null : spend("Spend by supplier", "Supplier", suppliers?.rows);
    const section = ({ title, columns, rows }, actions = "") => rows ? UI.card({ title, actions, body: this.table(title, columns, rows) }) :
      UI.card({ title, body: UI.recordEmpty("Supplier spend could not load.") });
    const cycleChart = cycle?.rows.length ? DashKit.chart({
      title: "Cycle time", axis: "Median working days",
      points: cycle.rows.filter((row) => row.median_days != null).map((row) => ({
        label: row.stage, size: Number(row.median_days), text: this.count(row.median_days),
      })),
    }) : "";
    const results = `<div class="suite-report">${kpis}
      <div class="suite-report-grid"><div class="dash-kit suite-spend-chart">${chart}</div>
        ${section(bySupplier || grouped, `<a class="btn btn-sm" href="#/reports/supplier-performance?${dates}">Supplier performance</a>`)}</div>
      ${bySupplier ? section(grouped) : ""}
      ${cycleChart ? `<div class="dash-kit">${cycleChart}</div>` : ""}</div>`;
    this.paint(container, "spend", this.specs.spend.title, data, filters, results, refresh, [bySupplier, grouped].filter((table) => table?.rows));
    const form = container.querySelector("[data-report-filters]");
    const chips = form.querySelector("[data-spend-periods]");
    for (const chip of chips.querySelectorAll("[data-filter-key]")) {
      const period = periods.find(({ key }) => key === chip.dataset.filterKey);
      chip.setAttribute("aria-pressed", String(data.start === period.start && data.end === today));
    }
    if (!refresh) UI.bindFilterChips(chips, (key) => {
      form.elements.start.value = UI.filterDateText(periods.find((period) => period.key === key).start);
      form.elements.end.value = UI.filterDateText(today);
      form.elements.end.dispatchEvent(new Event("change", { bubbles: true }));
    });
  },

  table(title, columns, rows) {
    return `<div data-report-table>${UI.dataTable({
      label: title, empty: "No records in this date range", open: true,
      columns: columns.map(([label, key, kind], index) => ({ label, key,
        numeric: kind === "money" || kind === "percent" || (index > 0 && rows.some((row) => typeof row[key] === "number")) })),
      minWidth: columns.length > 3 ? 490 : 340,
      rows: rows.map((row, index) => ({
        key: index, values: row,
        cells: Object.fromEntries(columns.map(([, key, kind], column) => {
          const label = this.format(row[key], kind);
          return [key, column === 0 ? UI.recordButton(label) : UI.tableText(label)];
        })),
      })),
    })}</div>`;
  },

  count(value) {
    return this.counts.format(value);
  },

  groupName(label, group) {
    if (group === "month" && /^\d{4}-\d{2}$/.test(label)) return UI.month(label);
    if (group === "category") return { RAW: "Raw materials", FGM: "Finished goods", MRO: "Maintenance supplies" }[label] || label;
    return label;
  },

  spendTotal(rows) {
    return rows.reduce((sum, row) => sum + DashKit.paise(row.amount), 0n);
  },

  spendChange(current, prior) {
    if (!prior) return "—";
    const difference = current - prior;
    const base = prior < 0n ? -prior : prior;
    const magnitude = difference < 0n ? -difference : difference;
    const tenths = (magnitude * 1000n + base / 2n) / base;
    const sign = tenths ? (difference < 0n ? "−" : "+") : "";
    return `${sign}${this.count(tenths / 10n)}${tenths % 10n ? "." + tenths % 10n : ""}%`;
  },

  previousPeriod(start, end) {
    const first = Date.parse(start + "T00:00:00Z");
    const last = Date.parse(end + "T00:00:00Z");
    if (!Number.isFinite(first) || !Number.isFinite(last) || last < first) return null;
    const day = 86400000;
    const iso = (timestamp) => new Date(timestamp).toISOString().slice(0, 10);
    return { start: iso(first - (last - first + day)), end: iso(first - day) };
  },

  paint(container, name, title, data, filters, results, refresh, tables) {
    if (!refresh) container.innerHTML = this.header(title, data) + filters + '<div data-report-results></div>';
    const panel = container.querySelector("[data-report-results]");
    panel.innerHTML = results;
    panel.querySelectorAll("[data-report-table]").forEach((table, index) => {
      const { title, columns, rows, group = data.group, report = name === "overview" ? "spend" : name } = tables[index];
      UI.bindTable(table, { onOpen: (key, opener) => {
        const row = rows[Number(key)];
        if (!row) return;
        const query = new URLSearchParams({ start: data.start, end: data.end, group });
        const preview = UI.openPreview(container, {
          id: "reportDetail", title, amount: row.amount == null ? "" : UI.money(row.amount, true),
          facets: [["From", UI.date(data.start)], ["To", UI.date(data.end)]],
          body: UI.facets(columns.filter(([, , kind]) => kind !== "money").map(([label, field, kind]) =>
            [label, UI.documentText(this.format(row[field], kind))])),
          footer: '<div class="suite-side-open"><button type="button" class="btn btn-sm" data-report-export><i class="ti ti-download" aria-hidden="true"></i>Export</button></div>',
        }, { opener });
        const button = preview.querySelector("[data-report-export]");
        button.onclick = () => ExportList.download("report-" + report, button, query.toString());
      } });
    });
    container.querySelector(".page-header").dataset.exportQuery = new URLSearchParams({
      start: data.start, end: data.end, group: data.group,
    }).toString();
    if (refresh) return;
    const form = container.querySelector("[data-report-filters]");
    UI.bindFilters(form, {
      panel, read: () => UI.readFilterRange(form, { display: true }),
      onChange: (values, context) => {
        Router.rememberFilters(values);
        return this.render(container, name, { ...Router.context.params, ...values }, context);
      },
    });
  },
};

// Register the overview before the navigation is rendered. The existing report tabs retain their routes.
Nav.menus.find((menu) => menu.key === "reports").tabs.unshift(
  ["overview", "Reports", "reports-overview", { roles: ["plant_head", "purchase_manager", "director"], needs: "reports.view" }],
);
document.addEventListener("DOMContentLoaded", () => {
  Router.register("reports-overview", ReportsView.create("overview"));
}, { once: true });
