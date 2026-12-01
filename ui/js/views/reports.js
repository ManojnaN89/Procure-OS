/** One date filter, chart and exportable table for each management report. */
const ReportsView = {
  specs: {
    spend: {
      title: "Spend", columns: [["Group", "label"], ["Spend", "amount", "money"], ["Orders", "orders"]],
      charts: [["Spend", "label", "amount", "money", "₹", "Value of issued orders before tax."]],
    },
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

  async render(container, name, params) {
    const spec = this.specs[name];
    const turn = Router.turn;
    const query = new URLSearchParams();
    for (const key of ["start", "end", "group"]) if (params[key]) query.set(key, params[key]);
    const data = await API.getJSON(`/api/reports/${name}?${query}`);
    if (Router.turn !== turn) return;
    const columns = name === "spend"
      ? [[{ category: "Category", supplier: "Supplier", month: "Month" }[data.group], "label"], ...spec.columns.slice(1)]
      : spec.columns;
    const charts = spec.charts.map(([title, label, measure, kind, axis, info]) => DashKit.chart({
      title, axis, info,
      points: data.rows.filter((row) => row[measure] != null).map((row) => ({
        label: name === "savings" ? `${row.month} · ${row[label]}` : row[label],
        size: Math.abs(Number(row[measure])),
        text: this.format(row[measure], kind),
        tone: Number(row[measure]) < 0 ? "danger" : undefined,
      })),
    }));
    const grouping = name === "spend" ? `<label class="field">Group by<select name="group">${[
      ["category", "Category"], ["supplier", "Supplier"], ["month", "Month"],
    ].map(([key, text]) => `<option value="${key}"${data.group === key ? " selected" : ""}>${text}</option>`).join("")}
      </select></label>` : "";
    const exportQuery = new URLSearchParams({ start: data.start, end: data.end, group: data.group });
    container.innerHTML = `<div class="page-header" data-export-query="${escapeHtml(exportQuery.toString())}"><h1>${spec.title}</h1></div>
      <form class="filter-bar u-mb-3" data-report-filters>
        <label class="field">From<input type="date" name="start" value="${escapeHtml(data.start)}" required></label>
        <label class="field">To<input type="date" name="end" value="${escapeHtml(data.end)}" required></label>
        ${grouping}<button class="btn btn-primary" type="submit">Apply</button>
      </form>
      ${data.rows.length ? `<div class="dash-kit u-mb-3">${charts.join("")}</div>` : ""}
      ${TrackView.table(columns.map(([label]) => label), data.rows.map((row) =>
        columns.map(([, field, kind]) => escapeHtml(this.format(row[field], kind)))), "No records in this date range")}`;
    container.querySelector("[data-report-filters]").addEventListener("submit", (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const filters = Object.fromEntries(new FormData(form));
      const end = form.elements.namedItem("end");
      end.setCustomValidity(filters.start > filters.end ? "Choose an end date on or after the start date." : "");
      if (form.reportValidity()) Router.go(`reports/${name}`, filters);
    });
    container.querySelector("[data-report-filters]").addEventListener("input", (event) => {
      event.currentTarget.elements.namedItem("end").setCustomValidity("");
    });
  },
};
