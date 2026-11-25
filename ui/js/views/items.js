/**
 * Items: the item master the ERP sends, read only. Every row says what we make and what we buy, the lead time the
 * planner works with, the least we order at a time and what is on the shelf. The Admin's platform-owned fields (GST,
 * HSN, standard price, ABC class) are shown, never edited here. A row opens the item, with its bill of materials.
 *
 * `Master` (below) is the one place the three master-data screens share: how a row is escaped, how a quantity reads,
 * how "Source: ERP (simulated) · synced <time>" is written, and how a bill of materials is drawn.
 */
/** A code taken from the address bar: the router hands it over still encoded, so it is decoded once here. */
function masterCode(value) {
  try {
    return decodeURIComponent(String(value));
  } catch {
    return String(value);
  }
}

const Master = {
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  /** A quantity: the number as the ERP sent it, with no trailing zeros ("180.0000" reads "180"). */
  qty(value, place) {
    if (value === null || value === undefined || value === "") return "—";
    const n = Number(value);
    if (!Number.isFinite(n)) return this.esc(value);
    const text = n.toLocaleString(AppConfig.currencyLocale, { maximumFractionDigits: 4 });
    return place ? `${text} ${this.esc(place)}` : text;
  },

  /** A percentage as the ERP sent it ("2.0000" reads "2%"). */
  pct(value) {
    if (value === null || value === undefined || value === "") return "—";
    return `${this.qty(value)}%`;
  },

  /** When the ERP last sent this record: the day and the time, in the company's own format. */
  when(iso) {
    if (!iso) return "";
    const at = new Date(iso);
    if (Number.isNaN(at.getTime())) return String(iso);
    return at.toLocaleString(AppConfig.currencyLocale, { day: "numeric", month: "short", year: "numeric", hour: "numeric", minute: "2-digit" });
  },

  /**
   * The line every master-data screen carries: where the rows come from and when they last arrived. The API sends
   * `source` and `synced_at` on the list or on each row; whatever it leaves out reads as not synced yet.
   */
  sourceLine(payload) {
    const rows = Array.isArray(payload) ? payload : (payload && (payload.items || payload.boms || payload.locations)) || [];
    const carriesSync = (value) => Boolean(value) && typeof value === "object" && ("source" in value || "synced_at" in value);
    const knows = carriesSync(payload) || (Array.isArray(rows) && rows.some((row) => carriesSync(row)));
    let source = Array.isArray(payload) ? null : payload && payload.source;
    let synced = Array.isArray(payload) ? null : payload && payload.synced_at;
    if (Array.isArray(rows)) {
      rows.forEach((row) => {
        if (!row) return;
        if (!source && row.source) source = row.source;
        if (row.synced_at && (!synced || new Date(row.synced_at) > new Date(synced))) synced = row.synced_at;
      });
    }
    const label = source && !/erp/i.test(String(source)) ? String(source) : "ERP (simulated)";
    // a list that reports no sync at all (locations) is named without a time; one that does says when, or that it has not
    const when = synced ? ` · synced ${this.esc(this.when(synced))}` : knows ? " · not synced yet" : "";
    return `<div class="cell-muted" style="font-size:11.5px;margin-top:4px;">Source: ${this.esc(label)}${when}</div>`;
  },

  /** The sentence that says nobody edits this data on the screen. */
  readOnly(what) {
    return `<div class="cell-muted" style="font-size:11.5px;margin-top:2px;">Read-only: ${this.esc(what)}</div>`;
  },

  /** Make or buy, as a badge: the word is always shown, so the colour is never the only signal. */
  badge(makeOrBuy) {
    const kind = String(makeOrBuy || "").toLowerCase();
    if (kind !== "make" && kind !== "buy") return `<span class="cell-muted">—</span>`;
    const tone = kind === "make" ? "approved" : "sent";
    return `<span class="badge badge-${tone}" style="font-size:11px;">${kind}</span>`;
  },

  /** The rows of a bill of materials, whichever of the shapes the API sends: nested children, or flat lines with a level. */
  bomRows(payload) {
    const nodes = Array.isArray(payload)
      ? payload
      : (payload && (payload.tree || payload.lines || (payload.bom && payload.bom.lines))) || [];
    if (!Array.isArray(nodes) || !nodes.length) return [];
    const nested = nodes.some((n) => n && (Array.isArray(n.children) || Array.isArray(n.components)));
    if (!nested) return this.withPaths(nodes.map((n) => this.bomRow(n, 1)));
    const rows = [];
    this.bomWalk(nodes, 1, rows);
    return this.withPaths(rows);
  },

  /** Each line's place in the tree ("1.2"), and whether a line under it follows, so a parent can be folded away. */
  withPaths(rows) {
    const counters = [];
    rows.forEach((row) => {
      const level = Math.max(1, row.level || 1);
      counters.length = level;
      for (let i = 0; i < level; i += 1) counters[i] = counters[i] || 1;
      counters[level - 1] = (counters[level - 1] || 0) + 1;
      row.path = counters.join(".");
    });
    rows.forEach((row, index) => {
      const next = rows[index + 1];
      row.has_children = Boolean(next && next.level === row.level + 1);
    });
    return rows;
  },

  bomWalk(nodes, depth, rows) {
    (nodes || []).forEach((node) => {
      const row = this.bomRow(node, depth);
      rows.push(row);
      const children = node.children || node.components;
      if (Array.isArray(children) && children.length) this.bomWalk(children, row.level + 1, rows);
    });
  },

  bomRow(node, depth) {
    if (!node) return { level: depth, code: "", name: "", qty_per: null, uom: "", scrap_pct: null, make_or_buy: "" };
    const level = Number(node.level ?? depth);
    return {
      level: Number.isFinite(level) && level > 0 ? level : depth,
      code: node.component_item_code ?? node.item_code ?? node.code ?? "",
      name: node.component_name ?? node.item_name ?? node.name ?? "",
      qty_per: node.qty_per ?? node.qty ?? null,
      uom: node.uom ?? node.unit ?? "",
      scrap_pct: node.scrap_pct ?? node.scrap ?? null,
      make_or_buy: node.make_or_buy ?? "",
    };
  },

  /** A bill of materials as one table: every line with its level, the quantity for each and the scrap it carries. */
  bomTable(payload) {
    const rows = this.bomRows(payload);
    if (!rows.length) return `<p class="cell-muted" style="font-size:12.5px;margin:0;">No lines on this bill of materials.</p>`;
    return `<div class="table-wrap">
      <table class="data-table">
        <thead><tr><th>LEVEL</th><th>COMPONENT</th><th>QTY PER</th><th>UNIT</th><th>SCRAP</th><th>MAKE OR BUY</th></tr></thead>
        <tbody>
          ${rows.map((r) => `<tr data-path="${this.esc(r.path)}" data-level="${this.esc(r.level)}">
            <td class="cell-muted">${this.esc(r.level)}</td>
            <td style="padding-left:${Math.max(0, (r.level - 1) * 18)}px;">
              ${r.level > 1 ? '<span class="cell-muted" aria-hidden="true">↳ </span>' : ""}${r.has_children
                ? `<button type="button" class="bom-node-toggle" aria-expanded="true" title="Hide or show the parts under this line"
                     style="display:inline-flex;align-items:center;background:none;border:0;padding:0;margin-right:4px;color:var(--text-muted);cursor:pointer;">
                     <i class="ti ti-chevron-down" aria-hidden="true" style="font-size:13px;"></i></button>`
                : ""}${this.esc(r.name || r.code)}
              ${r.name && r.code ? `<div class="cell-muted" style="font-size:11px;padding-left:${r.has_children ? 18 : 0}px;">${this.esc(r.code)}</div>` : ""}
            </td>
            <td>${this.qty(r.qty_per)}</td>
            <td class="cell-muted">${this.esc(r.uom || "—")}</td>
            <td>${this.pct(r.scrap_pct)}</td>
            <td>${this.badge(r.make_or_buy)}</td>
          </tr>`).join("")}
        </tbody>
      </table>
    </div>`;
  },

  /** Makes the chevrons of a drawn bill of materials fold the lines under them. Called after the table is in the page. */
  wireBomTree(root) {
    if (!root) return;
    root.querySelectorAll(".bom-node-toggle").forEach((button) => {
      button.addEventListener("click", (event) => {
        event.stopPropagation();
        const row = button.closest("tr");
        const table = row && row.closest("table");
        if (!row || !table) return;
        if (!table._collapsed) table._collapsed = new Set();
        const open = button.getAttribute("aria-expanded") === "true";
        if (open) table._collapsed.add(row.dataset.path);
        else table._collapsed.delete(row.dataset.path);
        button.setAttribute("aria-expanded", String(!open));
        const icon = button.querySelector("i");
        if (icon) icon.className = `ti ti-chevron-${open ? "right" : "down"}`;
        this.foldBomTree(table);
      });
    });
  },

  foldBomTree(table) {
    const collapsed = table._collapsed || new Set();
    table.querySelectorAll("tbody tr[data-path]").forEach((row) => {
      const path = row.dataset.path || "";
      row.hidden = [...collapsed].some((under) => path.startsWith(`${under}.`));
    });
  },
};

const ItemsView = {
  // the filters stay as the person left them when they come back from an item
  filters: { search: "", makeOrBuy: "" },
  rows: [],
  total: 0,
  seq: 0,

  async render(container, params) {
    const code = params && params.id ? masterCode(params.id) : "";
    if (code) return this.detail(container, code);
    return this.list(container);
  },

  async list(container) {
    container.innerHTML = `
      <div class="page-header">
        <h1>Items</h1>
        <p>The item master from the ERP: what we make, what we buy, and what is on the shelf</p>
        <div id="itemSource"></div>
        ${Master.readOnly("the ERP keeps the item master; nothing is changed on this screen, and the Admin's own fields are edited in Settings.")}
      </div>
      <div style="display:flex;gap:10px;align-items:center;margin-bottom:10px;flex-wrap:wrap;">
        <input id="itemSearch" type="search" autocomplete="off" aria-label="Search items by code, name or category"
          placeholder="Search code, name or category" value="${Master.esc(this.filters.search)}"
          style="background:var(--surface-sunken);border:1px solid var(--border);color:var(--text-primary);border-radius:8px;padding:7px 10px;font-size:12.5px;min-width:260px;">
        <select id="itemKind" aria-label="Show make items, buy items, or both"
          style="background:var(--surface-sunken);border:1px solid var(--border);color:var(--text-primary);border-radius:8px;padding:7px 10px;font-size:12.5px;">
          ${[["", "Make and buy"], ["make", "Make only"], ["buy", "Buy only"]].map(([value, label]) => `<option value="${value}"${value === this.filters.makeOrBuy ? " selected" : ""}>${label}</option>`).join("")}
        </select>
        <span class="cell-muted" id="itemSummary" role="status" style="font-size:12.5px;"></span>
      </div>
      <div id="itemsBody">${UI.loadingState(4, "Loading the item master…")}</div>
    `;
    const search = document.getElementById("itemSearch");
    let debounce;
    search.addEventListener("input", () => {
      this.filters.search = search.value.trim();
      clearTimeout(debounce);
      debounce = setTimeout(() => this.load(), 250);
    });
    document.getElementById("itemKind").addEventListener("change", (event) => {
      this.filters.makeOrBuy = event.target.value;
      this.load();
    });
    await this.load();
  },

  /** What the API sent, whichever wrapper it used. */
  unwrap(payload) {
    if (Array.isArray(payload)) return { items: payload, total: payload.length };
    const items = (payload && (payload.items || payload.rows)) || [];
    return { items: Array.isArray(items) ? items : [], total: Number(payload && payload.total) || items.length };
  },

  async load() {
    const mine = ++this.seq;
    const body = document.getElementById("itemsBody");
    if (!body) return; // the person has already gone to another page
    const params = new URLSearchParams();
    if (this.filters.search) params.set("search", this.filters.search);
    if (this.filters.makeOrBuy) params.set("make_or_buy", this.filters.makeOrBuy);
    const query = params.toString();
    let payload;
    try {
      payload = await API.getJSON(`/api/masters/items${query ? `?${query}` : ""}`);
    } catch {
      if (mine !== this.seq) return;
      body.innerHTML = `<div class="empty-state">Couldn't load the items. The ERP master may not be reachable from this company yet.</div>`;
      return;
    }
    if (mine !== this.seq) return; // a later search has replaced this one
    const { items, total } = this.unwrap(payload);
    this.total = total;
    this.rows = this.match(items);
    const source = document.getElementById("itemSource");
    if (source) source.innerHTML = Master.sourceLine(payload);
    this.table();
  },

  /** The same filter the server was asked for, so a row that does not match never shows even if the server sent it. */
  match(items) {
    const words = this.filters.search.toLowerCase();
    const kind = this.filters.makeOrBuy;
    return items.filter((item) => {
      if (kind && String(item.make_or_buy || "").toLowerCase() !== kind) return false;
      if (!words) return true;
      return [item.code, item.name, item.category_code].some((v) => String(v || "").toLowerCase().includes(words));
    });
  },

  table() {
    const body = document.getElementById("itemsBody");
    const summary = document.getElementById("itemSummary");
    if (!body) return;
    const filtered = Boolean(this.filters.search || this.filters.makeOrBuy);
    if (summary) {
      const count = plural(this.rows.length, "item");
      summary.textContent = filtered ? `${count} ${this.rows.length === 1 ? "matches" : "match"}` : plural(this.total, "item");
    }
    if (!this.rows.length) {
      body.innerHTML = filtered
        ? `<div class="empty-state">No item matches that. Try another word, or show make and buy items.</div>`
        : `<div class="empty-state">No items yet. The ERP sends the item master when the Admin syncs the ERP connection.</div>`;
      return;
    }
    body.innerHTML = `
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>CODE</th><th>NAME</th><th>CATEGORY</th><th>MAKE OR BUY</th><th>LEAD (DAYS)</th><th>MIN LOT</th><th>LOW LEVEL</th><th>ON HAND (USABLE)</th><th>SAFETY</th><th>STD PRICE</th><th>BOM</th></tr></thead>
          <tbody>
            ${this.rows.map((item) => this.row(item)).join("")}
          </tbody>
        </table>
      </div>`;
    body.querySelectorAll("tr[data-code]").forEach((tr) => {
      tr.addEventListener("click", (event) => {
        if (event.target.closest("a")) return; // the code and the BOM link are links of their own
        window.location.hash = `#/items/${encodeURIComponent(tr.dataset.code)}`;
      });
    });
  },

  /** Whether the API says this item has a bill of materials (it may send a flag, or the tree itself). */
  hasBom(item) {
    const flag = item.has_bom;
    return flag === true || flag === 1 || flag === "true" || flag === "yes" || Boolean(item.bom);
  },

  row(item) {
    const code = String(item.code || "");
    const unit = item.base_uom || "";
    const bomCell = this.hasBom(item)
      ? `<a href="#/boms/${encodeURIComponent(code)}" title="Open the bill of materials of ${Master.esc(code)}">BOM</a>`
      : `<span class="cell-muted">—</span>`;
    return `<tr class="clickable" data-code="${Master.esc(code)}">
      <td><a href="#/items/${encodeURIComponent(code)}" style="font-weight:var(--weight-medium);">${Master.esc(code)}</a></td>
      <td>${Master.esc(item.name || "")}</td>
      <td class="cell-muted">${Master.esc(item.category_code || "—")}</td>
      <td>${Master.badge(item.make_or_buy)}</td>
      <td>${Master.qty(item.lead_days ?? item.lead_time_days ?? item.default_lead_days)}</td>
      <td>${Master.qty(item.lot_size_min)}</td>
      <td>${Master.qty(item.low_level_code)}</td>
      <td>${Master.qty(item.on_hand ?? item.usable_on_hand, unit)}</td>
      <td>${Master.qty(item.safety_stock ?? item.safety, unit)}</td>
      <td>${item.standard_price === null || item.standard_price === undefined ? "—" : formatCurrency(item.standard_price)}</td>
      <td>${bomCell}</td>
    </tr>`;
  },

  async detail(container, code) {
    container.innerHTML = `
      <div class="page-header">${UI.backLink("#/items", "Items")}<h1>${Master.esc(code)}</h1></div>
      <div id="itemBody"><div class="empty-state">Loading…</div></div>
    `;
    let item;
    try {
      item = await API.getJSON(`/api/masters/items/${encodeURIComponent(code)}`);
    } catch {
      const body = document.getElementById("itemBody");
      if (body) body.innerHTML = `<div class="empty-state">Couldn't load this item. It may not be in the master the ERP sent.</div>`;
      return;
    }
    if (!document.getElementById("itemBody")) return; // the person has already gone to another page
    const bom = item.bom || null;
    const fields = [
      ["Item code", Master.esc(item.code || code)],
      ["Category", Master.esc(item.category_code || "—")],
      ["Kind", Master.esc(item.kind || "—")],
      ["Base unit", Master.esc(item.base_uom || "—")],
      ["Purchase unit", item.purchase_uom ? Master.esc(item.purchase_uom) : ""],
      ["Make or buy", Master.badge(item.make_or_buy)],
      ["Lead time", item.lead_days !== undefined && item.lead_days !== null ? `${Master.qty(item.lead_days)} days` : ""],
      ["Minimum lot", item.lot_size_min !== undefined && item.lot_size_min !== null ? Master.qty(item.lot_size_min, item.base_uom) : ""],
      ["Low-level code", item.low_level_code !== undefined && item.low_level_code !== null ? Master.qty(item.low_level_code) : ""],
      ["Stock on hand (usable)", Master.qty(item.on_hand ?? item.usable_on_hand, item.base_uom)],
      ["Safety stock", Master.qty(item.safety_stock ?? item.safety, item.base_uom)],
      ["MOQ", item.moq !== undefined && item.moq !== null ? Master.qty(item.moq, item.purchase_uom || item.base_uom) : ""],
      ["Description", item.description ? Master.esc(item.description) : ""],
    ];
    const bomMeta = bom
      ? `<p class="cell-muted" style="margin:0 0 8px;font-size:12px;">Version ${Master.esc(bom.version ?? "—")} · ${statusBadge(bom.status || "active")} · effective from ${formatDate(bom.effective_from)}</p>`
      : "";
    container.innerHTML = `
      <div class="page-header" style="margin-bottom:10px;">
        ${UI.backLink("#/items", "Items")}
        <h1 style="margin-top:6px;">${Master.esc(item.name || item.code || code)} ${Master.badge(item.make_or_buy)}</h1>
        <p>${Master.esc(item.code || code)}${item.category_code ? ` · ${Master.esc(item.category_code)}` : ""}${item.kind ? ` · ${Master.esc(item.kind)}` : ""}</p>
        ${Master.sourceLine(item)}
        ${Master.readOnly("the ERP keeps the item master; nothing is changed on this screen.")}
      </div>
      <div class="panel" style="margin-bottom:16px;">
        <div class="panel-title">Item</div>
        ${UI.facts(fields)}
      </div>
      ${this.ownedPanel(item)}
      <div class="panel">
        <div class="panel-title">Bill of materials</div>
        ${bom ? `${bomMeta}${Master.bomTable(bom)}` : `<p class="cell-muted" style="font-size:12.5px;margin:0;">No bill of materials: this item is bought as it is.${item.make_or_buy === "make" ? " A make item with no BOM cannot be exploded by MRP." : ""}</p>`}
      </div>`;
    Master.wireBomTree(container);
  },

  /** The fields the platform owns (GST, HSN, standard price, ABC class): shown here, changed only by an Admin in Settings. */
  ownedPanel(item) {
    const edit = `<span class="cell-muted" style="font-size:11px;">Edited in Settings</span>`;
    const gst = item.gst_rate ?? item.gst_rate_override ?? item.gst_rate_pct;
    const rows = [
      ["Standard price", item.standard_price === null || item.standard_price === undefined ? "" : formatCurrency(item.standard_price)],
      ["GST rate", gst === null || gst === undefined || gst === "" ? "" : Master.pct(gst)],
      ["HSN/SAC", item.hsn_sac || item.hsn || ""],
      ["ABC class", item.abc_class || ""],
    ].filter(([, value]) => value !== "" && value !== null && value !== undefined);
    if (!rows.length) return "";
    return `<div class="panel" style="margin-bottom:16px;">
      <div class="panel-title">Platform-owned fields</div>
      <p class="cell-muted" style="font-size:12px;margin:0 0 8px;">These belong to the platform, not to the ERP: the sync never changes them, and only an Admin edits them in Settings.</p>
      <dl class="facts">
        ${rows.map(([label, value]) => `<div><dt>${Master.esc(label)}</dt><dd>${Master.esc(value)} ${edit}</dd></div>`).join("")}
      </dl>
    </div>`;
  },
};
