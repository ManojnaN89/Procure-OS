/** One date filter, chart and exportable table for each management report. */
const ReportsView = {
  counts: new Intl.NumberFormat("en-IN"),
  specs: {
    spend: { title: "Spend" },
    savings: {
      title: "Savings", columns: [["Month", "month", "month"], ["Compared with", "basis"], ["Savings", "amount", "money"], ["Items", "lines"]],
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
    if (kind === "money") return UI.wholeMoney(value);
    if (kind === "month") return /^\d{4}-\d{2}$/.test(value) ? UI.month(value) : String(value);
    if (kind === "percent") return `${this.count(value)}%`;
    if (typeof value === "number") return this.count(value);
    return String(value);
  },

  async render(container, name, params = {}, refresh) {
    if (name === "spend") return this.renderSpend(container, params, refresh);
    if (name === "savings") return this.renderSavings(container, params, refresh);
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
      (data.rows.length ? `<div class="dash-kit u-mb-3">${charts.join("")}</div>` : "") +
      UI.card({ body: this.table(spec.title, columns, data.rows) });
    this.paint(container, name, spec.title, data, filters, results, refresh, [{ title: spec.title, columns, rows: data.rows }]);
  },

  async renderSavings(container, params, refresh) {
    const turn = Router.turn;
    const today = businessToday();
    const periods = this.savingsPeriods(today);
    const start = params.start || periods[2].start;
    const end = params.end || today;
    const query = new URLSearchParams({ start, end });
    const data = await API.getJSON(`/api/reports/savings?${query}`);
    if (Router.turn !== turn || refresh?.isCurrent() === false) return;
    const filters = `<form class="filter-bar suite-filter-fields u-mb-3" data-report-filters>
      <div data-saving-periods>${UI.filterChips({ label: "Savings period", items: periods.map(({ key, label, start }) =>
        ({ key, label, active: data.start === start && data.end === today })) })}</div>
      ${UI.filterDateField({ label: "From", name: "start", value: data.start })}
      ${UI.filterDateField({ label: "To", name: "end", value: data.end })}
    </form>`;
    const totals = new Map();
    for (const row of data.rows) {
      const amount = DashKit.paise(row.amount);
      if (amount == null) continue;
      const basis = totals.get(row.basis) || { amount: 0n, lines: 0 };
      totals.set(row.basis, { amount: basis.amount + amount, lines: basis.lines + row.lines });
    }
    const tiles = [...totals].map(([label, { amount, lines }]) => ({
      label, value: DashKit.inr(amount, false), sub: plural(lines, "item"),
    }));
    const chart = DashKit.chart({
      title: "Savings by month and comparison", axis: "₹",
      info: "Each comparison has its own baseline. The figures should not be added across baselines.",
      points: data.rows.map((row) => ({ label: `${this.format(row.month, "month")} · ${row.basis}`,
        size: Math.abs(Number(row.amount)), text: this.format(row.amount, "money"),
        tone: Number(row.amount) < 0 ? "danger" : undefined })),
    });
    const { title, columns } = this.specs.savings;
    const results = `<div class="suite-report">
      ${tiles.length ? UI.kpiRow(tiles, "Savings by comparison") : ""}
      <div${tiles.length ? ' class="suite-report-grid"' : ""}>${tiles.length ? `<div class="dash-kit">${chart}</div>` : ""}
        ${UI.card({ title: "Comparison details", body: this.table(title, columns, data.rows) })}</div></div>`;
    this.paint(container, "savings", title, data, filters, results, refresh, [{ title, columns, rows: data.rows }]);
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
      const { title, columns, rows, group = data.group } = tables[index];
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
        button.onclick = () => ExportList.download("report-" + name, button, query.toString());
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

  async placeNames() {
    const [master, organisation, orders] = await Promise.all([
      Master.placeNames().catch(() => new Map()),
      Auth.can("admin.users", "admin.rules", "admin.settings", "audit.view")
        ? API.getJSON("/api/setup/company-organisation").catch(() => null) : null,
      Auth.can("payment.view", "invoice.view", "invoice.approve", "budget.manage", "po.view")
        ? API.listPurchaseOrders().catch(() => []) : [],
    ]);
    return new Map([
      ...orders.filter((row) => row.ship_to && row.ship_to_name).map((row) => [row.ship_to, row.ship_to_name]),
      ...(organisation?.locations || []).map((row) => [row.code, row.name]),
      ...master,
    ]);
  },
};

document.addEventListener("DOMContentLoaded", () => {
  const view = Router.routes["control-tower"];
  Router.register("control-tower", {
    async render(container, params) {
      const turn = Router.turn;
      if (Router.context?.menu?.key !== "reports" || params.workSection !== "stages") return view.render(container, params);
      const [, names] = await Promise.all([view.render(container, params), ReportsView.placeNames()]);
      if (Router.turn !== turn) return;
      for (const option of container.querySelectorAll("#ctLocation [data-place-code]")) {
        const place = names.get(option.value) || UI.placeName(option.value);
        option.textContent = place && place !== option.value ? place : "Place name unavailable";
      }
    },
  });
}, { once: true });
