/**
 * Shortages: what a storekeeper confirmed the stock cannot cover, earliest need-by first. Read only. Each line shows the
 * order it is for and the draft purchase request it went into; a line still waiting for a price has no request yet.
 * Every number comes from the server.
 */
const ShortagesView = {
  rows: [],

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  async render(container, params) {
    this.focus = params && params.id ? params.id : null;
    container.innerHTML = `
      <div class="page-header">
        <h1>Shortages</h1>
        <p>What the store confirmed it cannot cover from stock, and the purchase request raised for each line</p>
      </div>
      <div id="shPlan"></div>
      <div id="shBody"><div class="empty-state">Loading…</div></div>
    `;
    try {
      this.rows = await API.getJSON("/api/shortages");
    } catch {
      const box = document.getElementById("shBody");
      if (box) box.innerHTML = `<div class="empty-state">Couldn't load the shortages.</div>`;
      return;
    }
    if (this.focus) FlowStrip.planFor("shortage", this.focus, "shPlan");
    this.skeleton();
  },

  skeleton() {
    const box = document.getElementById("shBody");
    if (!box) return; // the person has already gone to another page
    if (!this.rows.length) {
      box.innerHTML = `<div class="empty-state">No shortages. A line appears here when a storekeeper confirms a stock check and something is still short.</div>`;
      return;
    }
    box.innerHTML = `
      <div style="display:flex;gap:10px;align-items:center;margin-bottom:10px;flex-wrap:wrap;">
        <input id="shOrder" placeholder="Filter by source order" aria-label="Source order" style="background:var(--surface-sunken);border:1px solid var(--border);color:var(--text-primary);border-radius:8px;padding:7px 10px;font-size:12.5px;">
        <span class="cell-muted" id="shSummary" style="font-size:12.5px;"></span>
      </div>
      <div id="shTable"></div>
    `;
    const filter = document.getElementById("shOrder");
    filter.addEventListener("input", () => this.table());
    this.table();
  },

  matching() {
    const needle = (document.getElementById("shOrder")?.value || "").trim().toLowerCase();
    return needle ? this.rows.filter((r) => String(r.order_no || "").toLowerCase().includes(needle)) : this.rows;
  },

  table() {
    const box = document.getElementById("shTable");
    if (!box) return;
    const rows = this.matching();
    document.getElementById("shSummary").textContent =
      rows.length === this.rows.length
        ? `${plural(rows.length, "line")}, earliest need-by first`
        : `${plural(rows.length, "line")} of ${this.rows.length}`;
    if (!rows.length) {
      box.innerHTML = `<div class="empty-state">No shortage on that order.</div>`;
      return;
    }
    box.innerHTML = `
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>SOURCE ORDER</th><th>ITEM</th><th>NEEDED</th><th>FROM STOCK</th><th>SHORT</th><th>NEED BY</th><th>COST CENTRE</th><th>REQUEST</th><th>TRACE</th></tr></thead>
          <tbody>
            ${rows.map((r) => this.row(r)).join("")}
          </tbody>
        </table>
      </div>`;
    if (typeof Trace !== "undefined") Trace.wire(box);
  },

  row(r) {
    const order = r.source_kind === "mrp" ? "MRP plan" : r.source_kind === "joiner" ? "Joiner plan" : "";
    const request = r.request_no
      ? `<a href="#/requisitions/${encodeURIComponent(r.request_no)}">${this.esc(r.request_no)}</a>
         <span class="cell-muted">line ${this.esc(r.request_line_no)} · ${this.esc(formatQty(r.request_qty))} ${this.esc(r.uom)}</span>`
      : `<span class="cell-muted">not raised</span>`;
    const mrNo = this.esc(r.mr_no);
    return `<tr>
      <td><a href="#/shortages/${encodeURIComponent(r.mr_no)}" style="color:inherit;">${this.esc(r.order_no)}</a><div class="cell-muted" style="font-size:11px;">${mrNo}${order ? ` · ${this.esc(order)}` : ""}${r.department_code ? ` · ${this.esc(r.department_code)}` : ""}</div></td>
      <td>${this.esc(r.item_name)}<div class="cell-muted" style="font-size:11px;">${this.esc(r.item_code)}</div></td>
      <td>${this.esc(formatQty(r.need_qty))} <span class="cell-muted">${this.esc(r.uom)}</span></td>
      <td>${this.esc(formatQty(r.from_stock))}</td>
      <td><strong>${this.esc(formatQty(r.short_qty))}</strong></td>
      <td>${formatDate(r.need_by)}</td>
      <td>${this.esc(r.cost_centre_code || "—")}</td>
      <td>${request}</td>
      <td><a href="#/shortages/${mrNo}" class="trace-link">This line</a> ${typeof Trace !== "undefined" ? Trace.link("shortage", r.mr_no, "Trace") : ""}</td>
    </tr>`;
  },
};
