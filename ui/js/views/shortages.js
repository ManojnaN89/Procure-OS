/**
 * Shortages: what a storekeeper's confirmed stock check could not cover, earliest need-by first. Read only.
 *
 * A13a kit: .page-header/.page-actions, .kpi, .card, .filter-bar/.chip, .table-wrap > table.data-table, .pill,
 * .doc-no, UI.kpi/UI.card/UI.pill/UI.emptyState/UI.loadingState/UI.errorState, Trace drawer.
 * Every figure comes from /api/shortages. The read carries no severity and no export name, so neither is shown.
 */
const ShortagesView = {
  rows: [],
  filter: "all",

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  // the two store screens need material.manage: a reader without it is not offered a door that refuses them
  mayManage() {
    return typeof Auth !== "undefined" && Auth.can("material.manage");
  },

  async render(container) {
    this.filter = "uncovered";
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Material Shortages</h1>
          <p class="cell-muted u-mb-0">Earliest need first</p>
        </div>
        ${this.mayManage() ? `<div class="page-actions">
          <a class="btn btn-sm" href="#/store-check"><i class="ti ti-clipboard-check" aria-hidden="true"></i>Store checks</a>
          <a class="btn btn-sm" href="#/material-requests"><i class="ti ti-clipboard-list" aria-hidden="true"></i>Material requests</a>
        </div>` : ""}
      </div>
      <div id="shKpis"></div>
      <div id="shBody">${UI.loadingState(4, "Loading the shortages…")}</div>`;
    try {
      const host = document.getElementById("shBody");
      const [rows, centres, levels] = await Promise.all([API.getJSON("/api/shortages"), Master.costCentreNames(),
        Auth.can("stock.issue") ? API.getJSON("/api/inventory").catch(() => null) : null]);
      if (!host?.isConnected) return;
      this.rows = rows;
      this.centres = centres;
      this.levels = levels?.lines || [];
    } catch (error) {
      const box = document.getElementById("shBody");
      if (!box) return;
      box.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "the shortages", error })
        : UI.errorState({ title: "The shortages could not load", text: (error && error.detail) || "Reload the page to try again." });
      return;
    }
    if (!document.getElementById("shBody")) return; // the person has already gone to another page
    const record = Router.context?.params?.record;
    if (record) {
      const row = this.rows.find((entry) => this.recordKey(entry) === record);
      const box = document.getElementById("shBody");
      box.innerHTML = UI.backLink("#/shortages", "Material shortages") + (row ? (() => {
        const detail = this.record(row);
        return UI.objectHeader({ ...detail, actions: detail.footer }) + `<div class="doc-layout">
          <div class="doc-main">${UI.card({ title: "Items", body: detail.items })}</div>
          <aside class="doc-side">${detail.insight}${UI.card({ title: "Activity", body: detail.activity.length ?
            UI.timeline(detail.activity) : UI.recordEmpty("No activity recorded.") })}</aside></div>`;
      })() : UI.emptyState({ title: "Shortage unavailable", compact: true }));
      return;
    }
    this.kpis();
    this.skeleton();
  },

  kpis() {
    const box = document.getElementById("shKpis");
    if (!box) return;
    if (!this.rows.length) {
      box.innerHTML = "";
      return;
    }
    const items = new Set(this.rows.map((r) => r.item_code)).size;
    const raised = this.rows.filter((r) => r.request_no).length;
    const first = this.rows.map((r) => r.need_by).filter(Boolean).sort()[0];
    box.innerHTML = UI.kpiRow([
      { label: "Short lines", value: this.rows.length },
      { label: "Items", value: items },
      { label: "Requests raised", value: raised, href: Auth.can("request.view") ? "#/requisitions" : "" },
      { label: "Earliest need", value: UI.date(first) },
    ], "Shortage summary");
  },

  skeleton() {
    const box = document.getElementById("shBody");
    if (!box) return;
    if (!this.rows.length) {
      box.innerHTML = `<div class="card">${UI.emptyState({
        title: "No shortages",
        icon: "ti-circle-check",
      })}</div>`;
      return;
    }
    box.innerHTML = UI.card({
      title: "Items to cover",
      sub: `<span id="shSummary"></span>`,
      body: `
        <div class="filter-bar" role="group" aria-label="Filter the shortages">
          <label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search the shortages</span>
            <input id="shSearch" type="search" placeholder="Order, item or request number" autocomplete="off"></label>
          ${UI.filterChips({ label: "Shortage status", items: [
            { key: "uncovered", label: "Not covered", count: this.rows.filter((row) => !row.covered).length, active: true },
            { key: "covered", label: "Covered", count: this.rows.filter((row) => row.covered).length },
            { key: "all", label: "All", count: this.rows.length },
            { key: "raised", label: "Requested", count: this.rows.filter((row) => row.request_no).length },
            { key: "waiting", label: "Without request", count: this.rows.filter((row) => !row.request_no).length },
          ] })}
        </div>
        <div id="shOptions" class="u-stack u-mb-3"></div>
        <details open><summary>Shortage register</summary><div id="shTable"></div></details>`,
    });
    UI.bindSearch(document.getElementById("shSearch"), () => this.table());
    UI.bindFilterChips(box, (key) => {
      this.filter = key;
      this.table();
    });
    this.table();
  },

  recordKey(row) {
    return [row.mr_no, row.item_code, row.department_code, row.request_no, row.request_line_no, row.need_by, row.need_qty].join("|");
  },

  requestHref(row) {
    return row.request_no && Auth.can("request.view") ? "#/requisitions/" + encodeURIComponent(row.request_no) : "";
  },

  record(row) {
    const href = this.requestHref(row) || (row.request_no && Auth.can("track.view") ? TrackView.href(row.request_no) : "");
    const materialHref = row.mr_no && this.mayManage() ? "#/material-requests/" + encodeURIComponent(row.mr_no) : "";
    return {
      title: row.item_name || "Material shortage", number: row.mr_no,
      status: row.request_status ? statusBadge(row.request_status) : UI.statusChip(row.request_no ? "Request raised" : "Open", "waiting"),
      owner: row.request_no ? "" : "Store team", nextStep: row.request_no ? "Follow purchase request" : "Review shortage",
      facets: [["Source order", UI.documentNumber(row.order_no)], ["Need by", UI.date(row.need_by)],
        [Labels.term("cost_centre"), this.esc(row.cost_centre_name || this.centres?.get(row.cost_centre_code) || "")]],
      items: UI.facts([["Asked", Master.qty(row.need_qty, row.uom)], ["From stock", Master.qty(row.from_stock, row.uom)],
        ["Extra needed", Master.qty(row.short_qty, row.uom)], ["Requested quantity", Master.qty(row.request_qty, row.uom)]]),
      insight: UI.stockInsight({ lines: [row], triggerLabel: "Confirmed stock check" }),
      activity: row.request_no ? [{ title: "Request raised", detail: row.request_no }] : [],
      footer: href ? `<a class="btn btn-primary" href="${href}">Follow request</a>` :
        materialHref ? `<a class="btn btn-primary" href="${materialHref}">Review material request</a>` : "",
    };
  },

  matching() {
    const needle = (document.getElementById("shSearch")?.value || "").trim().toLowerCase();
    return this.rows.filter((r) => {
      if (this.filter === "uncovered" && r.covered) return false;
      if (this.filter === "covered" && !r.covered) return false;
      if (this.filter === "raised" && !r.request_no) return false;
      if (this.filter === "waiting" && r.request_no) return false;
      if (!needle) return true;
      return [r.order_no, r.mr_no, r.item_code, r.item_name, r.request_no, r.cost_centre_code, this.centres?.get(r.cost_centre_code)]
        .some((value) => String(value || "").toLowerCase().includes(needle));
    });
  },

  optionsCard(row) {
    const due = Number(row.days_left);
    const timing = row.days_left == null ? "No data yet" : due < 0 ? `${plural(-due, "day")} overdue`
      : due === 0 ? "Needed today" : `${plural(due, "day")} left`;
    const qty = UI.quantity(row.short_qty, row.uom);
    const buy = row.request_no ? this.requestHref(row) : Auth.can("request.create") && row.uom === row.purchase_uom
      ? `#/requisitions/new?item=${encodeURIComponent(row.item_code)}&qty=${encodeURIComponent(row.short_qty)}&location=${encodeURIComponent(row.location_code)}&need=${encodeURIComponent(row.need_by)}` : "";
    const transfers = this.levels.filter((stock) => stock.item_code === row.item_code && stock.location_code !== row.location_code &&
      stock.uom === row.uom && UI.compareValues(String(stock.available ?? "0"), "0", true) > 0);
    const options = [
      ["Expedite", (row.late_orders || []).length ? (row.late_orders || []).map((order) =>
        `<div>${UI.documentNumber(order.no, { href: Auth.can("po.create", "po.send", "po.approve", "audit.view") ?
          `#/purchase-orders/${encodeURIComponent(order.no)}?tab=supplier` : "" })}
          ${UI.tableText([order.supplier, UI.quantity(order.qty, row.uom), "Due " + UI.date(order.due)].filter(Boolean).join(" · "), "cell-muted")}</div>`).join("") : ""],
      ["Transfer", transfers.length ? transfers.map((stock) => `<div>${UI.tableText(`${stock.location_name || stock.location_code} · ${UI.quantity(stock.available, stock.uom)} free`)}
        <a href="#/inventory/stock?location=${encodeURIComponent(stock.location_code)}">Open source stock</a></div>`).join("") : ""],
      ["Buy", buy ? `<a class="btn btn-sm" href="${buy}">${row.request_no ? "Follow request" : "Create request"}</a>
        ${row.request_no ? UI.tableText(row.request_no, "cell-muted") + (row.request_status ? statusBadge(row.request_status) : "") : UI.tableText(qty, "cell-muted")}` : ""],
    ];
    const context = [row.order_no, row.need_by ? `Need by ${UI.date(row.need_by)}` : "",
      row.cost_centre_name || this.centres?.get(row.cost_centre_code)].filter(Boolean).join(" · ");
    return UI.card({ title: this.esc(`${row.item_name} · ${qty} short at check`), sub: this.esc(context),
      actions: UI.statusChip(row.covered ? "Covered" : timing, row.covered ? "done" : due <= 0 ? "blocked" : "waiting"),
      body: row.covered ? "" : `<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(155px,1fr));gap:var(--space-2)">${options.map(([title, body]) =>
        UI.card({ title, body: body || UI.recordEmpty("No data yet") })).join("")}</div>`,
    });
  },

  table() {
    const box = document.getElementById("shTable");
    if (!box) return;
    const rows = this.matching().sort((a, b) => (a.need_by || "9999-12-31").localeCompare(b.need_by || "9999-12-31"));
    const options = document.getElementById("shOptions");
    if (options) options.innerHTML = rows.map((row) => this.optionsCard(row)).join("") +
      (rows.length ? UI.insight({ summary: `${plural(rows.filter((row) => !row.covered).length, "line")} still need cover after the latest stock check.` }) : "");
    const summary = document.getElementById("shSummary");
    if (summary) {
      summary.textContent = rows.length === this.rows.length
        ? `${plural(rows.length, "line")}`
        : `${plural(rows.length, "line")} shown · ${this.rows.length} total`;
    }
    box.innerHTML = UI.dataTable({
      label: "Material shortages", open: true, empty: "No matching shortages",
      columns: [
        { key: "item", label: "Item and source" },
        { key: "needed", label: "Needed", numeric: true }, { key: "short", label: "Short", numeric: true },
        { key: "date", label: "Need by" }, { key: "centre", label: "Cost centre" }, { key: "request", label: "Request" },
      ],
      rows: rows.map((row, index) => ({
        key: index, values: { item: row.item_name, needed: row.need_qty,
          short: row.short_qty, date: row.need_by, centre: row.cost_centre_name || this.centres?.get(row.cost_centre_code), request: row.request_no },
        cells: {
          item: UI.recordButton(row.item_name, row.item_code) + `<div class="cell-muted">${UI.documentNumber(row.order_no)}</div>`,
          needed: this.esc(UI.quantity(row.need_qty, row.uom)), short: this.esc(formatQty(row.short_qty, row.uom)),
          date: UI.date(row.need_by), centre: UI.tableText(row.cost_centre_name || this.centres?.get(row.cost_centre_code) || "—"),
          request: row.request_no ? UI.documentNumber(row.request_no, { href: this.requestHref(row) }) +
            (row.request_status ? " " + statusBadge(row.request_status) : "") : UI.statusChip("Open", "waiting"),
        },
      })),
    }) + '<div data-shortage-panel></div>';
    UI.bindTable(box, { onOpen: (key, opener) => {
      const row = rows[Number(key)];
      const host = box.querySelector("[data-shortage-panel]");
      UI.openPreview(host, { id: "shortage-preview", ...this.record(row),
        href: "#/shortages?record=" + encodeURIComponent(this.recordKey(row)),
      }, { opener });
    } });
  },
};
