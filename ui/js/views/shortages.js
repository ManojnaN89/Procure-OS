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
    this.filter = "all";
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Shortages</h1>
          <p>What the store confirmed it cannot cover from stock, and the purchase request raised for each line.</p>
        </div>
        ${this.mayManage() ? `<div class="page-actions">
          <a class="btn btn-sm" href="#/store-check"><i class="ti ti-clipboard-check" aria-hidden="true"></i>Store checks</a>
          <a class="btn btn-sm" href="#/material-requests"><i class="ti ti-clipboard-list" aria-hidden="true"></i>Material requests</a>
        </div>` : ""}
      </div>
      <div id="shKpis"></div>
      <div id="shBody">${UI.loadingState(4, "Loading the shortages…")}</div>`;
    try {
      this.rows = await API.getJSON("/api/shortages");
    } catch (error) {
      const box = document.getElementById("shBody");
      if (!box) return;
      box.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "the shortages", error })
        : UI.errorState({ title: "The shortages could not load", text: (error && error.detail) || "Reload the page to try again." });
      return;
    }
    if (!document.getElementById("shBody")) return; // the person has already gone to another page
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
    box.innerHTML = `<div class="stat-grid">
      ${UI.kpi({ label: "Short lines", value: String(this.rows.length), sub: "confirmed by the store" })}
      ${UI.kpi({ label: "Items", value: String(items), sub: items === 1 ? "one item to buy" : "different items to buy" })}
      ${UI.kpi({ label: "Requests raised", value: String(raised), sub: raised === this.rows.length ? "every line has one" : `${plural(this.rows.length - raised, "line")} still to raise`, href: "#/requisitions" })}
      ${UI.kpi({ label: "Earliest need", value: formatDate(first), sub: "the earliest need-by on the list", tone: "warning" })}
    </div>`;
  },

  skeleton() {
    const box = document.getElementById("shBody");
    if (!box) return;
    if (!this.rows.length) {
      box.innerHTML = `<div class="card">${UI.emptyState({
        title: "No shortages",
        text: "A line appears here when a storekeeper confirms a stock check and something is still short.",
        icon: "ti-circle-check",
      })}</div>`;
      return;
    }
    box.innerHTML = UI.card({
      title: "Short lines",
      sub: `<span id="shSummary"></span>`,
      body: `
        <div class="filter-bar" role="group" aria-label="Filter the shortages">
          <label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search the shortages</span>
            <input id="shSearch" type="search" placeholder="Order, item or request number" autocomplete="off"></label>
          <button type="button" class="chip is-on" data-sh-filter="all" aria-pressed="true">All <span class="cell-muted">${this.rows.length}</span></button>
          <button type="button" class="chip" data-sh-filter="raised" aria-pressed="false">Request raised <span class="cell-muted">${this.rows.filter((r) => r.request_no).length}</span></button>
          <button type="button" class="chip" data-sh-filter="waiting" aria-pressed="false">Still to raise <span class="cell-muted">${this.rows.filter((r) => !r.request_no).length}</span></button>
        </div>
        <div id="shTable"></div>`,
    });
    const search = document.getElementById("shSearch");
    search.addEventListener("input", () => this.table());
    box.querySelectorAll("[data-sh-filter]").forEach((chip) => chip.addEventListener("click", () => {
      this.filter = chip.dataset.shFilter;
      box.querySelectorAll("[data-sh-filter]").forEach((el) => {
        el.classList.toggle("is-on", el.dataset.shFilter === this.filter);
        el.setAttribute("aria-pressed", String(el.dataset.shFilter === this.filter));
      });
      this.table();
    }));
    this.table();
  },

  matching() {
    const needle = (document.getElementById("shSearch")?.value || "").trim().toLowerCase();
    return this.rows.filter((r) => {
      if (this.filter === "raised" && !r.request_no) return false;
      if (this.filter === "waiting" && r.request_no) return false;
      if (!needle) return true;
      return [r.order_no, r.mr_no, r.item_code, r.item_name, r.request_no, r.cost_centre_code]
        .some((value) => String(value || "").toLowerCase().includes(needle));
    });
  },

  table() {
    const box = document.getElementById("shTable");
    if (!box) return;
    const rows = this.matching();
    const summary = document.getElementById("shSummary");
    if (summary) {
      summary.textContent = rows.length === this.rows.length
        ? `${plural(rows.length, "line")}, earliest need-by first`
        : `${plural(rows.length, "line")} of ${this.rows.length}`;
    }
    if (!rows.length) {
      box.innerHTML = UI.emptyState({
        title: "No shortage matches that filter",
        text: "Try another order, item or request number, or show all short lines.",
        compact: true,
      });
      return;
    }
    box.innerHTML = `
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th scope="col">Source order</th><th scope="col">Item</th><th scope="col" class="num">Needed</th><th scope="col" class="num">Short</th><th scope="col">Need by</th><th scope="col">Cost centre</th><th scope="col">Request</th></tr></thead>
          <tbody>${rows.map((r) => this.row(r)).join("")}</tbody>
        </table>
      </div>`;
    if (typeof Trace !== "undefined") Trace.wire(box);
  },

  row(r) {
    const request = r.request_no
      ? `<a class="doc-no" href="#/requisitions/${encodeURIComponent(r.request_no)}">${this.esc(r.request_no)}</a> ${r.request_status ? statusBadge(r.request_status) : ""}
         <div class="cell-muted">line ${this.esc(r.request_line_no)} · ${this.esc(formatQty(r.request_qty))} ${this.esc(r.uom)}</div>`
      : `<span class="cell-muted">not raised</span>`;
    const trace = typeof Trace !== "undefined" ? Trace.link("plan", r.order_no, "Trace") : "";
    return `<tr>
      <td><strong class="doc-no">${this.esc(r.order_no)}</strong>
        <div class="cell-muted"><span class="doc-no">${this.esc(r.mr_no)}</span></div>
        ${trace ? `<div class="cell-muted">${trace}</div>` : ""}</td>
      <td>${this.esc(r.item_name)}<div class="cell-muted"><span class="doc-no">${this.esc(r.item_code)}</span></div></td>
      <td class="num">${this.esc(formatQty(r.need_qty))} <span class="cell-muted">${this.esc(r.uom)}</span><div class="cell-muted">${this.esc(formatQty(r.from_stock))} from stock</div></td>
      <td class="num"><strong>${this.esc(formatQty(r.short_qty))}</strong></td>
      <td class="nowrap">${formatDate(r.need_by)}</td>
      <td>${r.cost_centre_code ? `<span class="doc-no">${this.esc(r.cost_centre_code)}</span>` : `<span class="cell-muted">—</span>`}</td>
      <td>${request}</td>
    </tr>`;
  },
};
