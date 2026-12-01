/** One date filter, chart and exportable table for each management report. */
const ReportsView = {
  counts: new Intl.NumberFormat("en-IN"),
  specs: {
    spend: { title: "Spend" },
    savings: {
      title: "Savings", columns: [["Month", "month"], ["Compared With", "basis"], ["Savings", "amount", "money"], ["Lines", "lines"]],
      charts: [["Savings", "basis", "amount", "money", "₹", "Each comparison stands on its own. The values should not be added."]],
    },
    "supplier-performance": {
      title: "Supplier Performance",
      columns: [["Supplier", "supplier"], ["On Time", "on_time", "percent"], ["Quality", "quality", "percent"],
        ["Price Stability", "price_stability", "percent"]],
      charts: [["On Time", "supplier", "on_time", "percent", "%"], ["Quality", "supplier", "quality", "percent", "%"],
        ["Price Stability", "supplier", "price_stability", "percent", "%", "Share of repeat orders with an unchanged unit price."]],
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
    if (kind === "money") return UI.money(value);
    if (kind === "percent") return `${value}%`;
    return String(value);
  },

  async render(container, name, params = {}, refresh) {
    if (name === "spend") return this.renderSpend(container, params, refresh);
    const spec = this.specs[name];
    const turn = Router.turn;
    const query = new URLSearchParams();
    for (const key of ["start", "end", "group"]) if (params[key]) query.set(key, params[key]);
    const data = await API.getJSON(`/api/reports/${name}?${query}`);
    if (Router.turn !== turn || refresh?.isCurrent() === false) return;
    const columns = spec.columns;
    const charts = spec.charts.map(([title, label, measure, kind, axis, info]) => DashKit.chart({
      title, axis, info,
      points: data.rows.filter((row) => row[measure] != null).map((row) => ({
        label: name === "savings" ? `${row.month} · ${row[label]}` : row[label],
        size: Math.abs(Number(row[measure])),
        text: this.format(row[measure], kind),
        tone: Number(row[measure]) < 0 ? "danger" : undefined,
      })),
    }));
    const filters = `<form class="filter-bar u-mb-3" data-report-filters>
        <label class="field">From<input type="date" name="start" value="${escapeHtml(data.start)}" required></label>
        <label class="field">To<input type="date" name="end" value="${escapeHtml(data.end)}" required></label>
      </form>`;
    const results =
      (data.rows.length ? `<div class="dash-kit u-mb-3">${charts.join("")}</div>` : "") +
      TrackView.table(columns.map(([label]) => label), data.rows.map((row) =>
        columns.map(([, field, kind]) => escapeHtml(this.format(row[field], kind)))), "No records in this date range");
    this.paint(container, name, spec.title, data, filters, results, refresh);
  },

  header(title, data) {
    const exportQuery = new URLSearchParams({ start: data.start, end: data.end, group: data.group });
    return `<div class="page-header page-header-row" data-export-query="${escapeHtml(exportQuery.toString())}"><h1>${escapeHtml(title)}</h1><div class="page-actions"></div></div>`;
  },

  async renderSpend(container, params, refresh) {
    const turn = Router.turn;
    const end = params.end || businessToday();
    const [year, month] = end.split("-").map(Number);
    const start = params.start || (Number.isInteger(year) && Number.isInteger(month) ? `${year - Number(month < 4)}-04-01` : "");
    const group = params.group || "category";
    const previous = this.previousPeriod(start, end);
    const read = (from, to, grouping) => API.getJSON(`/api/reports/spend?${new URLSearchParams({ start: from, end: to, group: grouping })}`);
    const current = read(start, end, group);
    const [data, suppliers, prior] = await Promise.all([
      current,
      group === "supplier" ? current : read(start, end, "supplier").catch(() => null),
      previous ? read(previous.start, previous.end, "supplier").catch(() => null) : null,
    ]);
    if (Router.turn !== turn || refresh?.isCurrent() === false) return;

    const groups = { category: "Category", supplier: "Supplier", month: "Month" };
    const groupLabel = groups[data.group];
    const dateField = (label, id, value) => `<label class="field">${label}
      <input type="text" name="${id}" data-filter-date value="${escapeHtml(UI.filterDateText(value))}" placeholder="DD Mmm YYYY" autocomplete="off" required></label>`;
    const filters = `<form class="card filter-bar suite-spend-filters" data-report-filters>
      ${dateField("From", "start", data.start)}${dateField("To", "end", data.end)}
      <label class="field">Group by<select name="group">${Object.entries(groups).map(([key, label]) =>
        `<option value="${key}"${data.group === key ? " selected" : ""}>${label}</option>`).join("")}</select></label>
      </form>`;
    const total = this.spendTotal(data.rows);
    const change = this.spendChange(total, prior && this.spendTotal(prior.rows));
    // Supplier buckets are disjoint for orders. Category buckets can count a multi-category order more than once.
    const orders = suppliers?.rows.reduce((sum, row) => sum + row.orders, 0);
    const kpis = UI.kpiStrip([
      { label: "Total spend", value: DashKit.inr(total), sub: "Before GST" },
      { label: "Orders", value: orders == null ? "—" : this.count(orders) },
      { label: "Suppliers", value: suppliers ? this.count(suppliers.rows.length) : "—" },
      { label: "Change vs previous period", value: change, sub: prior ? `${UI.date(prior.start)} – ${UI.date(prior.end)}` : "" },
    ], "Spend summary");
    const chart = DashKit.chart({
      title: `Spend by ${groupLabel.toLowerCase()}`, axis: "₹", stacked: true, empty: "No spend in this date range",
      points: data.rows.map((row) => ({ label: row.label, size: Math.abs(Number(row.amount)), text: UI.money(row.amount, true) })),
    });
    const grouped = this.spendTable(`${groupLabel} totals`, groupLabel, data.rows);
    const bySupplier = data.group !== "supplier" ? this.spendTable("Spend by supplier", "Supplier", suppliers?.rows) : "";
    const results = `<div class="suite-report">${kpis}
      <div class="suite-report-grid"><div class="dash-kit suite-spend-chart">${chart}</div>${grouped}</div>${bySupplier}</div>`;
    this.paint(container, "spend", this.specs.spend.title, data, filters, results, refresh);
  },

  spendTable(title, groupLabel, rows) {
    const table = rows ? UI.dataTable({
      label: title, empty: "No spend in this date range",
      columns: [
        { key: "label", label: groupLabel }, { key: "amount", label: "Spend", numeric: true, width: 152 },
        { key: "orders", label: "Orders", numeric: true, width: 84 },
      ],
      minWidth: 340,
      rows: rows.map((row, index) => ({
        key: index, values: row,
        cells: { label: UI.tableText(row.label), amount: escapeHtml(UI.money(row.amount, true)), orders: escapeHtml(this.count(row.orders)) },
      })),
    }) : UI.emptyState({ title: "Supplier spend unavailable", compact: true });
    return `<section class="card suite-spend-table"${rows ? " data-spend-table" : ""}>
      <div class="card-head"><h2 class="card-title">${escapeHtml(title)}</h2></div>${table}</section>`;
  },

  count(value) {
    return this.counts.format(value);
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

  paint(container, name, title, data, filters, results, refresh) {
    if (!refresh) container.innerHTML = this.header(title, data) + filters + '<div data-report-results></div>';
    const panel = container.querySelector("[data-report-results]");
    panel.innerHTML = results;
    panel.querySelectorAll("[data-spend-table]").forEach((table) => UI.bindTable(table));
    container.querySelector(".page-header").dataset.exportQuery = new URLSearchParams({
      start: data.start, end: data.end, group: data.group,
    }).toString();
    if (refresh) return;
    const form = container.querySelector("[data-report-filters]");
    UI.bindFilters(form, {
      panel, read: () => UI.readFilterRange(form, { display: name === "spend" }),
      onChange: (values, context) => {
        Router.rememberFilters(values);
        return this.render(container, name, { ...Router.context.params, ...values }, context);
      },
    });
  },
};
