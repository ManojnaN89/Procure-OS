/**
 * Items: the item master the ERP sends, read only. Every row says what we make and what we buy, the lead time the
 * planner works with, the least we order at a time and what is on the shelf. A row opens the item: its planning
 * figures, the fields the platform owns (GST, HSN, standard price, ABC class) and its bill of materials.
 *
 * `Master` (below) is the one place the three master-data screens share: how a row is escaped, how a quantity reads,
 * how "Source: ERP (simulated) · synced <time>" is written, and how a bill of materials is drawn and folded.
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
  /** The chevron that opens and closes a line of a bill of materials (no stylesheet rule of its own, so it is here). */
  TOGGLE_STYLE:
    "display:inline-flex;align-items:center;justify-content:center;width:16px;height:18px;margin:1px 2px 0 0;background:none;border:0;padding:0;color:var(--color-text-muted);cursor:pointer;flex-shrink:0;",
  INDENT: 16,

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  /** A quantity: the number as the ERP sent it, with no trailing zeros ("180.0000" reads "180"). */
  qty(value, place) {
    if (value === null || value === undefined || value === "") return "&mdash;";
    const n = Number(value);
    if (!Number.isFinite(n)) return this.esc(value);
    const text = n.toLocaleString(AppConfig.currencyLocale, { maximumFractionDigits: 4 });
    return place ? `${text} ${this.esc(place)}` : text;
  },

  /** A percentage as the ERP sent it ("2.0000" reads "2%"). */
  pct(value) {
    if (value === null || value === undefined || value === "") return "&mdash;";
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
    const when = synced ? ` \u00b7 synced ${this.when(synced)}` : knows ? " \u00b7 not synced yet" : "";
    return `<span class="src-tag"><span class="dot" aria-hidden="true"></span>${this.esc(`Source: ${label}${when}`)}</span>`;
  },

  /** The sentence that says nobody edits this data on the screen (a block of its own: Locations uses it in its header). */
  readOnly(what) {
    return `<div class="cell-muted u-text-xs" style="margin-top:var(--space-1);">Read-only: ${this.esc(what)}</div>`;
  },

  /** A value the API sent, or a quiet dash where it sent nothing. `render` formats the value; the default escapes it. */
  dash(value, render) {
    if (value === null || value === undefined || value === "") return `<span class="cell-muted">&mdash;</span>`;
    return render ? render(value) : this.esc(value);
  },

  /** Make or buy, as a pill: the word is always shown, so the colour is never the only signal. */
  badge(makeOrBuy) {
    const kind = String(makeOrBuy || "").toLowerCase();
    if (kind === "make") return UI.pill("Make", "info");
    if (kind === "buy") return UI.pill("Buy", "draft");
    return `<span class="cell-muted">&mdash;</span>`;
  },

  /**
   * The lines of a bill of materials, whichever of the shapes the API sends: nested children, or flat lines with a
   * level (which is what /api/bom and /api/masters/items/{code} send).
   */
  bomRows(payload) {
    const nodes = Array.isArray(payload) ? payload : (payload && (payload.tree || payload.lines || (payload.bom && payload.bom.lines))) || [];
    if (!Array.isArray(nodes) || !nodes.length) return [];
    const nested = nodes.some((n) => n && (Array.isArray(n.children) || Array.isArray(n.components)));
    if (!nested) return this.withPaths(nodes.map((n) => this.bomRow(n, 1)));
    const rows = [];
    this.bomWalk(nodes, 1, rows);
    return this.withPaths(rows);
  },

  /** Each line's place in the tree ("1", "1.2"), and whether a line under it follows, so a parent can be folded away. */
  withPaths(rows) {
    const counters = [];
    rows.forEach((row) => {
      const level = Math.max(1, row.level || 1);
      counters.length = level; // a deeper count from an earlier branch starts again at 0
      for (let i = 0; i < level; i += 1) counters[i] = counters[i] || 0;
      counters[level - 1] += 1;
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

  /** How many lines the tree holds and how deep it goes, counted over the lines the API sent. */
  bomShape(rows) {
    const levels = rows.reduce((deepest, row) => Math.max(deepest, row.level || 1), 0);
    return { lines: rows.length, levels };
  },

  /**
   * A bill of materials as one table: every line with its place in the tree, the quantity one parent takes, the unit
   * it is taken in, the scrap the line carries and whether the part is made or bought. Lines under a made part fold
   * away into it, so a long tree stays readable; the parent line is never lost (`wireBomTree` folds them).
   */
  bomTable(rows) {
    if (!rows.length) return `<p class="cell-muted" style="margin:0;">No lines on this bill of materials.</p>`;
    return `<div class="table-wrap">
      <table class="data-table" style="table-layout:fixed;min-width:640px;">
        <colgroup>
          <col style="width:60px;"><col><col style="width:96px;"><col style="width:56px;"><col style="width:64px;"><col style="width:104px;">
        </colgroup>
        <thead><tr><th>Level</th><th>Component</th><th style="white-space:normal;">Quantity per</th><th>Unit</th><th>Scrap</th><th>Make or buy</th></tr></thead>
        <tbody>
          ${rows.map((row) => this.bomRowMarkup(row)).join("")}
        </tbody>
      </table>
    </div>`;
  },

  bomRowMarkup(row) {
    const indent = Math.min(6, Math.max(0, row.level - 1)) * this.INDENT;
    const label = this.esc(row.name || row.code || "this part");
    const toggle = row.has_children
      ? `<button type="button" class="bom-node-toggle" aria-expanded="true" aria-label="Hide the parts under ${label}" style="${this.TOGGLE_STYLE}"><i class="ti ti-chevron-down" aria-hidden="true" style="font-size:var(--text-sm);"></i></button>`
      : `<span aria-hidden="true" style="display:inline-block;width:18px;flex-shrink:0;"></span>`;
    const name = row.code
      ? `<a href="#/items/${encodeURIComponent(row.code)}">${label}</a>`
      : label;
    const code = row.code
      ? `<span class="cell-muted doc-no u-text-xs">${this.esc(row.code)}</span>`
      : "";
    return `<tr data-path="${this.esc(row.path)}" data-level="${this.esc(row.level)}">
      <td class="cell-muted nowrap"><span class="doc-no">${this.esc(row.path)}</span></td>
      <td>
        <div style="display:flex;align-items:center;gap:6px;padding-left:${indent}px;">
          ${toggle}
          <div style="min-width:0;">${name}${code ? ` ${code}` : ""}</div>
        </div>
      </td>
      <td class="nowrap">${this.qty(row.qty_per)}</td>
      <td class="cell-muted nowrap">${this.dash(row.uom)}</td>
      <td class="nowrap">${this.pct(row.scrap_pct)}</td>
      <td class="nowrap">${this.badge(row.make_or_buy)}</td>
    </tr>`;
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
        const label = row.querySelector("td:nth-child(2) a, td:nth-child(2) div div");
        button.setAttribute("aria-label", `${open ? "Show" : "Hide"} the parts under ${label ? label.textContent.trim() : "this part"}`);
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
  // the filters and the page stay as the person left them when they come back from an item
  filters: { search: "", kind: "" },
  pageNo: 1,
  size: 50,
  rows: [],
  total: 0,
  seq: 0,
  plant: undefined, // the plant the figures are read for, read once; undefined until it is known

  async render(container, params) {
    const code = params && params.id ? masterCode(params.id) : "";
    if (code) return this.detail(container, code);
    return this.list(container);
  },

  /**
   * The place the lead time, safety stock and on-hand figures are for. The API reads the company's first plant
   * unless it is told which one; the screen asks for that same plant by name, so the label and the figure agree.
   */
  async place() {
    if (this.plant !== undefined) return this.plant;
    try {
      const rows = await API.getJSON("/api/masters/locations");
      this.plant = (Array.isArray(rows) ? rows : []).find((row) => String(row.type || "").toLowerCase() === "plant") || null;
    } catch {
      this.plant = null; // the master still reads; the place is then the one the server picks
    }
    return this.plant;
  },

  async list(container) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div style="min-width:0;">
          <h1>Items</h1>
          <p>The item master the ERP sends: what we make, what we buy, and what is on the shelf at the plant</p>
          <div class="filter-bar" style="margin:var(--space-2) 0 0;">
            <div id="itemSource"></div>
            ${Master.readOnly("the ERP keeps the item master; nothing is changed on this screen. The platform's own fields are shown as recorded; a new standard price is proposed on Close.")}
          </div>
        </div>
      </div>
      <div class="filter-bar">
        <label class="table-search" style="min-width:240px;">
          <i class="ti ti-search" aria-hidden="true"></i>
          <span class="sr-only">Search items by code or name</span>
          <input id="itemSearch" type="search" autocomplete="off" placeholder="Search code or name" value="${Master.esc(this.filters.search)}">
        </label>
        ${[["", "All items"], ["make", "Make"], ["buy", "Buy"]]
          .map(
            ([value, label]) =>
              `<button type="button" class="chip${value === this.filters.kind ? " is-on" : ""}" data-kind="${value}" aria-pressed="${value === this.filters.kind}">${label}</button>`,
          )
          .join("")}
        <span class="cell-muted" id="itemSummary" role="status" aria-live="polite"></span>
      </div>
      <div id="itemsBody">${UI.loadingState(5, "Loading the item master.")}</div>
    `;
    const search = document.getElementById("itemSearch");
    let debounce;
    search.addEventListener("input", () => {
      this.filters.search = search.value.trim();
      this.pageNo = 1;
      clearTimeout(debounce);
      debounce = setTimeout(() => this.load(), 250);
    });
    container.querySelectorAll(".chip[data-kind]").forEach((chip) => {
      chip.addEventListener("click", () => {
        this.filters.kind = chip.dataset.kind || "";
        this.pageNo = 1;
        container.querySelectorAll(".chip[data-kind]").forEach((other) => {
          const on = other === chip;
          other.classList.toggle("is-on", on);
          other.setAttribute("aria-pressed", String(on));
        });
        this.load();
      });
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
    const plant = await this.place();
    if (mine !== this.seq) return; // a later search replaced this one while the place was being read
    const params = new URLSearchParams();
    if (this.filters.search) params.set("search", this.filters.search);
    if (this.filters.kind) params.set("make_or_buy", this.filters.kind);
    if (plant) params.set("location", plant.code);
    params.set("page", String(this.pageNo));
    params.set("size", String(this.size));
    let payload;
    try {
      payload = await API.getJSON(`/api/masters/items?${params.toString()}`);
    } catch (error) {
      if (mine !== this.seq) return;
      body.innerHTML = error && error.status === 403 ? UI.noAccess({ what: "the items", error }) : UI.errorState({
        title: "The items could not load",
        text: "Reload the page to try again. If it still fails, the ERP master may not be reachable from this company yet.",
      });
      return;
    }
    if (mine !== this.seq) return;
    const { items, total } = this.unwrap(payload);
    this.total = total;
    this.rows = items;
    const source = document.getElementById("itemSource");
    if (source) source.innerHTML = Master.sourceLine(payload);
    this.table();
  },

  /** How many items the API found, in the words the filter asked for. */
  summaryText() {
    const filtered = Boolean(this.filters.search || this.filters.kind);
    const count = plural(this.total, "item");
    return filtered ? `${count} ${this.total === 1 ? "matches" : "match"}` : count;
  },

  table() {
    const body = document.getElementById("itemsBody");
    const summary = document.getElementById("itemSummary");
    if (!body) return;
    if (summary) summary.textContent = this.summaryText();
    const filtered = Boolean(this.filters.search || this.filters.kind);
    if (!this.rows.length) {
      body.innerHTML = filtered
        ? UI.emptyState({
            title: "No item matches that",
            text: "Try another word, or show make and buy items together.",
            icon: "ti-search",
            compact: true,
          })
        : UI.emptyState({
            title: "No items yet",
            text: "The ERP sends the item master when an Admin syncs the ERP connection.",
            next: "open the ERP connection from the Admin group.",
            icon: "ti-box",
          });
      return;
    }
    body.innerHTML = `
      <div class="table-wrap" id="tableWrap">
        <table class="data-table">
          <thead><tr><th>Item</th><th>Make and level</th><th>Lead and lot</th><th>On hand</th><th>Standard price</th></tr></thead>
          <tbody>
            ${this.rows.map((item) => this.row(item)).join("")}
          </tbody>
        </table>
      </div>
      <p class="cell-muted" style="margin:var(--space-2) 0 0;">On hand is the usable stock ${this.plant ? `at ${Master.esc(this.plant.name || this.plant.code)}` : "at the plant the master reads"}: quarantine and blocked stock are held apart and are not counted. Quantities are in the item's own unit; the unit it is bought in is on the item.</p>
      ${this.pager()}
    `;
    body.querySelectorAll("tr[data-code]").forEach((tr) => {
      tr.addEventListener("click", (event) => {
        if (event.target.closest("a, button")) return; // the item's own link goes where the person meant
        window.location.hash = `#/items/${encodeURIComponent(tr.dataset.code)}`;
      });
    });
    const previous = document.getElementById("itemPrev");
    if (previous) previous.addEventListener("click", () => this.turn(-1));
    const next = document.getElementById("itemNext");
    if (next) next.addEventListener("click", () => this.turn(1));
  },

  /** The pages under a long master: only when the API says there are more items than one page holds. */
  pager() {
    const pages = Math.ceil(this.total / this.size);
    if (pages <= 1) return "";
    return `<div class="filter-bar" style="margin:var(--space-3) 0 0;justify-content:flex-end;">
      <button type="button" class="btn btn-sm" id="itemPrev"${this.pageNo <= 1 ? " disabled" : ""}>Previous</button>
      <span class="cell-muted">Page ${this.pageNo} of ${pages}</span>
      <button type="button" class="btn btn-sm" id="itemNext"${this.pageNo >= pages ? " disabled" : ""}>Next</button>
    </div>`;
  },

  turn(step) {
    const pages = Math.ceil(this.total / this.size);
    const next = Math.min(Math.max(1, this.pageNo + step), pages);
    if (next === this.pageNo) return;
    this.pageNo = next;
    this.load();
  },

  /** Whether the API says this item has a bill of materials (it may send a flag, or the tree itself). */
  hasBom(item) {
    const flag = item.has_bom;
    return flag === true || flag === 1 || flag === "true" || flag === "yes" || Boolean(item.bom);
  },

  /** A quantity with its unit, or a dash when the API sent none: never "— NOS". */
  measured(value, unit) {
    if (value === null || value === undefined || value === "") return `<span class="cell-muted">&mdash;</span>`;
    return `${Master.qty(value)}${unit ? ` <span class="cell-muted">${Master.esc(unit)}</span>` : ""}`;
  },

  row(item) {
    const code = String(item.code || "");
    const made = String(item.make_or_buy || "").toLowerCase() === "make";
    // has_bom is "a bill of materials in force today", so a made item without one says exactly that
    const bomCell = this.hasBom(item)
      ? `<a href="#/boms/${encodeURIComponent(code)}">Open</a>`
      : made
        ? `<span class="cell-muted">None</span>`
        : `<span class="cell-muted">&mdash;</span>`;
    const lead = item.lead_days === null || item.lead_days === undefined
      ? `<span class="cell-muted">&mdash;</span>`
      : `${Master.qty(item.lead_days)} <span class="cell-muted">${Number(item.lead_days) === 1 ? "day" : "days"}</span>`;
    // a unit it is bought in that is not the unit it is held in is worth saying here, not only on the item
    const buys = item.purchase_uom && item.purchase_uom !== item.base_uom
      ? `<div class="cell-muted u-text-xs">Buys in ${Master.esc(item.purchase_uom)}</div>`
      : "";
    // Six columns instead of nine: category and buy unit sit with the item, the level with make or buy, the lot with
    // its lead time. Every field the API sent is still on the row, and each cell is labelled for the phone layout.
    return `<tr class="clickable" data-code="${Master.esc(code)}">
      <td style="height:auto;">
        <a href="#/items/${encodeURIComponent(code)}" class="doc-no">${Master.esc(code)}</a>
        <div class="cell-muted">${Master.esc(item.name || "")}</div>
        <div class="help">${Master.dash(item.category_code)}${buys}</div>
      </td>
      <td>${Master.badge(item.make_or_buy)}<div class="help">Level ${Master.dash(item.low_level_code, (value) => Master.qty(value))}${made || this.hasBom(item) ? ` · Bill of materials: ${bomCell}` : ""}</div></td>
      <td>${lead}<div class="help">Lot ${this.measured(item.lot_size_min, item.base_uom)}</div></td>
      <td>${this.measured(item.on_hand, item.base_uom)}</td>
      <td>${item.standard_price === null || item.standard_price === undefined ? `<span class="cell-muted">&mdash;</span>` : formatCurrency(item.standard_price)}</td>
    </tr>`;
  },

  /** One item: what MRP plans with, the fields the platform owns, its stock at the plant and its bill of materials. */
  async detail(container, code) {
    container.innerHTML = `
      <div class="page-header">
        ${UI.backLink("#/items", "Items")}
        <h1>${Master.esc(code)}</h1>
      </div>
      <div id="itemBody">${UI.loadingState(4, "Loading this item.")}</div>
    `;
    const plant = await this.place();
    const query = plant ? `?location=${encodeURIComponent(plant.code)}` : "";
    let item;
    try {
      item = await API.getJSON(`/api/masters/items/${encodeURIComponent(code)}${query}`);
    } catch (error) {
      const body = document.getElementById("itemBody");
      if (body && error && error.status === 403) body.innerHTML = UI.noAccess({ what: "this item", error });
      else if (body) {
        body.innerHTML = UI.errorState({
          title: "That item could not load",
          text: "It may not be in the master the ERP sent, or the code in the address is not right.",
          action: `<a class="btn" href="#/items">Back to items</a>`,
        });
      }
      return;
    }
    if (!document.getElementById("itemBody")) return; // the person has already gone to another page
    container.innerHTML = this.page(item, plant);
    Master.wireBomTree(container);
  },

  page(item, plant) {
    const code = String(item.code || "");
    const where = [
      `<span class="doc-no">${Master.esc(code)}</span>`,
      item.category_code ? Master.esc(item.category_code) : "",
      item.kind ? Master.esc(item.kind) : "",
      Master.badge(item.make_or_buy),
    ].filter(Boolean).join(" &middot; ");
    return `
      <div class="page-header page-header-row">
        <div style="min-width:0;">
          ${UI.backLink("#/items", "Items")}
          <h1>${Master.esc(item.name || code)}</h1>
          <p>${where}</p>
          <div class="filter-bar" style="margin:var(--space-2) 0 0;">
            <div id="itemSource">${Master.sourceLine(item)}</div>
            ${Master.readOnly("the ERP keeps the item master; nothing is changed on this screen.")}
          </div>
        </div>
      </div>
      ${this.bomCard(item)}
      <div class="card-grid" style="margin-top:var(--space-3);">
        ${this.itemCard(item)}
        ${this.planningCard(item)}
        ${this.stockCard(item, plant)}
        ${this.ownedCard(item)}
      </div>`;
  },

  /** The bill of materials in force today, level by level; a part that is made shows what it is made of. */
  bomCard(item) {
    const bom = item.bom || null;
    if (!bom) {
      const made = String(item.make_or_buy || "").toLowerCase() === "make";
      return UI.card({
        title: "Bill of materials",
        body: UI.callout(
          "info",
          "No bill of materials",
          `<p style="margin:0;">${made
            ? "This item is made, but no bill of materials is in force today, so MRP cannot explode it into parts."
            : "This item is bought as it is: it needs no bill of materials."}</p>
           <p style="margin:var(--space-2) 0 0;"><a href="#/boms">See every bill of materials the ERP sent</a></p>`,
        ),
      });
    }
    const rows = Master.bomRows(bom);
    const shape = Master.bomShape(rows);
    const version = bom.version === null || bom.version === undefined ? "no version" : `version ${bom.version}`;
    return UI.card({
      title: "Bill of materials",
      sub: `${Master.esc(version.charAt(0).toUpperCase() + version.slice(1))} &middot; in force from ${formatDate(bom.effective_from)} &middot; ${plural(shape.lines, "line")} over ${plural(shape.levels, "level")}`,
      body: `
        <p class="cell-muted" style="margin:0 0 var(--space-2);">Quantity per is what one ${Master.esc(item.name || item.code)} takes. Scrap is the allowance MRP adds for what the process loses. The number on the left is the line's place in the tree.</p>
        <div id="itemBom">${Master.bomTable(rows)}</div>`,
    });
  },

  /** Lead time, minimum lot and low-level code: the figures MRP plans back from the need-by date with. */
  planningCard(item) {
    const unit = item.base_uom || "";
    const rows = [
      ["Make or buy", Master.badge(item.make_or_buy)],
      ["Lead time", item.lead_days === null || item.lead_days === undefined ? "" : `${Master.qty(item.lead_days)} ${Number(item.lead_days) === 1 ? "day" : "days"}`],
      ["Minimum lot", item.lot_size_min === null || item.lot_size_min === undefined ? "" : Master.qty(item.lot_size_min, unit)],
      ["Low-level code", item.low_level_code === null || item.low_level_code === undefined ? "" : Master.qty(item.low_level_code)],
      ["Minimum order quantity", item.moq === null || item.moq === undefined ? "" : Master.qty(item.moq, item.purchase_uom || unit)],
    ].filter(([, value]) => value !== "" && value !== null && value !== undefined);
    return UI.card({
      title: "Planning",
      sub: "What MRP works with for this item.",
      body: `<dl class="facts">${rows
        .map(([label, value]) => `<div><dt>${Master.esc(label)}</dt><dd>${value}</dd></div>`)
        .join("")}</dl>
      <p class="cell-muted" style="margin:var(--space-3) 0 0;">The lead time is read at the plant; a planned quantity is rounded up to the minimum lot and never ordered below the minimum order quantity. The low-level code is the ERP's planning level for the item.</p>`,
    });
  },

  /** The fields recorded on the item (GST, HSN, standard price, ABC class): shown here, not edited on this page. */
  ownedCard(item) {
    const gst = item.gst_rate ?? item.gst_rate_override ?? item.gst_rate_pct;
    const rows = [
      ["Standard price", item.standard_price === null || item.standard_price === undefined ? "" : formatCurrency(item.standard_price)],
      ["GST rate", gst === null || gst === undefined || gst === "" ? "" : Master.pct(gst)],
      ["HSN/SAC", item.hsn_sac || item.hsn || ""],
      ["ABC class", item.abc_class || ""],
    ].filter(([, value]) => value !== "" && value !== null && value !== undefined);
    if (!rows.length) return "";
    return UI.card({
      title: "Fields the platform owns",
      sub: "Recorded on the item and read here only; a new standard price is proposed on Close.",
      body: `<dl class="facts">${rows
        .map(([label, value]) => `<div><dt>${Master.esc(label)}</dt><dd>${value}</dd></div>`)
        .join("")}</dl>`,
    });
  },

  itemCard(item) {
    return UI.card({
      title: "Item",
      body: UI.facts([
        ["Item code", `<span class="doc-no">${Master.esc(item.code || "")}</span>`],
        ["Name", Master.esc(item.name || "")],
        ["Category", Master.dash(item.category_code)],
        ["Kind", Master.dash(item.kind)],
        ["Base unit", Master.dash(item.base_uom)],
        ["Purchase unit", Master.dash(item.purchase_uom)],
        ["Description", Master.dash(item.description)],
      ]),
    });
  },

  /** Stock at the plant the rest of the screen reads: usable only, and said so. */
  stockCard(item, plant) {
    const unit = item.base_uom || "";
    const title = plant ? `Stock at ${plant.name || plant.code}` : "Stock at the plant";
    return UI.card({
      title,
      body: `
        <dl class="facts facts-stack">
          <div><dt>On hand (usable)</dt><dd>${this.measured(item.on_hand, unit)}</dd></div>
          <div><dt>Safety stock</dt><dd>${this.measured(item.safety_stock, unit)}</dd></div>
        </dl>
        <p class="cell-muted" style="margin:var(--space-3) 0 var(--space-3);">Usable stock only: quarantine and blocked stock are held apart and are not counted here.</p>
        <a class="btn btn-sm" href="#/inventory">Open Stock</a>`,
    });
  },
};
