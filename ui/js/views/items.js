/**
 * Items: the item master the ERP sends, read only. Every row says what we make and what we buy, the lead time the
 * planner works with, the least we order at a time and what is on the shelf. A row opens the item: its planning
 * figures, the fields the platform owns (GST, HSN, standard price, ABC class) and its bill of materials.
 *
 * `Master` (below) is the one place the three master-data screens share: how a row is escaped, how a quantity reads,
 * how the ERP source is shown and how a bill of materials is drawn and folded.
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

  qty(value, unit) {
    const number = formatQty(value, unit);
    const parts = /^([+-]?)(\d+)(\.\d+)?$/.exec(number);
    const formatted = parts ? parts[1] + UI.wholeRupees.format(BigInt(parts[2])) + (parts[3] || "") : number;
    return this.esc(formatted + (unit && number !== "—" ? " " + UI.unit(unit) : ""));
  },

  money(value, document = false) {
    return document ? UI.money(value, true) : UI.wholeMoney(value);
  },

  name(name, code, fallback) {
    return name && name !== code ? name : fallback;
  },

  recordBack(href, label) {
    return Router.context?.menu && Router.context?.id ? "" : UI.backLink(href, label);
  },

  async stockDirectory() {
    if (!Auth.can("stock.view", "replenishment.run", "material.manage", "master.view", "grn.create",
      "request.view", "request.view_own", "request.create", "audit.view")) return {};
    if (this.stockTurn !== Router.turn || this.stockUser !== Auth.me || !this.stockRead) {
      this.stockTurn = Router.turn;
      this.stockUser = Auth.me;
      this.stockRead = API.getJSON("/api/inventory").catch(() => ({}));
    }
    return this.stockRead;
  },

  async placeNames() {
    let rows = [];
    if (Auth.can("master.view", "request.create", "request.view_own")) {
      rows = await API.getJSON("/api/masters/locations").catch(() => []);
    }
    if (!Array.isArray(rows) || !rows.length) rows = (await this.stockDirectory()).locations || [];
    return new Map([...(UI.placeNames || []), ...rows.map(({ code, name }) => [code, name])]);
  },

  async costCentreNames() {
    if (Auth.can("master.view")) {
      const organisation = await API.getJSON("/api/org/units").catch(() => ({}));
      return new Map((organisation.units || []).filter((unit) => unit.cost_centre_code)
        .map((unit) => [unit.cost_centre_code, unit.name]));
    }
    if (Auth.can("request.create")) {
      const form = await API.getJSON("/api/requisition-form").catch(() => ({}));
      return new Map((form.cost_centres || []).map(({ code, name }) => [code, name]));
    }
    return new Map();
  },

  async itemNames(codes) {
    const wanted = new Set(codes.filter(Boolean));
    const names = new Map();
    if (!wanted.size) return names;
    const stock = (await this.stockDirectory()).lines || [];
    for (const { item_code, item_name } of stock) if (wanted.has(item_code)) names.set(item_code, item_name);
    if (!Auth.can("master.view")) return names;
    const missing = [...wanted].filter((code) => !names.has(code));
    for (let i = 0; i < missing.length; i += 6) {
      await Promise.all(missing.slice(i, i + 6).map(async (code) => {
        const payload = await API.getJSON("/api/masters/items?size=25&search=" + encodeURIComponent(code)).catch(() => ({}));
        const item = (payload.items || []).find((entry) => entry.code === code);
        if (item?.name) names.set(code, item.name);
      }));
    }
    return names;
  },

  /** A percentage as the ERP sent it ("2.0000" reads "2%"). */
  pct(value) {
    if (value === null || value === undefined || value === "") return "&mdash;";
    return `${this.qty(value)}%`;
  },

  /** When the ERP last sent this record: the day and the time, in the company's own format. */
  when(iso) {
    return iso ? UI.dateTime(iso) : "";
  },

  /** Source of the master records. The top bar carries the reporting date. */
  sourceLine(payload) {
    const rows = Array.isArray(payload) ? payload : (payload && (payload.items || payload.boms || payload.locations)) || [];
    const first = Array.isArray(rows) ? rows.find((row) => row?.source) : null;
    const source = payload?.source || first?.source || "ERP";
    return `<span class="src-tag"><span class="dot" aria-hidden="true"></span>${this.esc(source)}</span>`;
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
    const itemName = this.name(row.name, row.code, "Component");
    const label = this.esc(itemName);
    const toggle = row.has_children
      ? `<button type="button" class="bom-node-toggle" aria-expanded="true" aria-label="Hide the parts under ${label}" style="${this.TOGGLE_STYLE}"><i class="ti ti-chevron-down" aria-hidden="true" style="font-size:var(--text-sm);"></i></button>`
      : `<span aria-hidden="true" style="display:inline-block;width:18px;flex-shrink:0;"></span>`;
    const name = row.code
      ? `<a href="#/items/${encodeURIComponent(row.code)}">${UI.tableText(itemName)}</a>`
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
      <td class="cell-muted nowrap">${this.dash(UI.unit(row.uom))}</td>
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
    if (this.plantUser === Auth.me && this.plant !== undefined) return this.plant;
    this.plantUser = Auth.me;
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
          <div class="filter-bar" style="margin:var(--space-2) 0 0;">
            <div id="itemSource"></div>
            </div>
        </div>
        ${UI.pageActions('<a class="btn btn-primary" href="#/boms">Open bills of material</a>', '<button class="btn" type="button" id="itemExport" disabled>Export page</button>')}
      </div>
      <form class="filter-bar" style="align-items:end" aria-label="Item filters">
        <label class="field u-m-0">Search
          <input id="itemSearch" name="search" type="search" autocomplete="off" placeholder="Search code or name" value="${Master.esc(this.filters.search)}">
        </label>
        ${UI.filterSelect({ label: "Make or buy", name: "kind", value: this.filters.kind,
          options: [["", "All items"], ["make", "Make"], ["buy", "Buy"]] }).replace("<label>", '<label class="field u-m-0">')}
        <span class="cell-muted" id="itemSummary" role="status" aria-live="polite"></span>
      </form>
      <div id="itemsBody">${UI.skeletonRows(5, "Items")}</div>
      <div data-item-preview></div>
    `;
    const form = container.querySelector("form");
    UI.bindFilters(form, { panel: container.querySelector("#itemsBody"), onChange: ({ search, kind }) => {
      this.filters = { search: search.trim(), kind };
      this.pageNo = 1;
      return this.load();
    } });
    container.querySelector("#itemExport").onclick = () => this.exportPage();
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
    if (mine !== this.seq || !body.isConnected) return;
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
    const exportButton = document.getElementById("itemExport");
    if (exportButton) exportButton.disabled = !this.rows.length;
    body.innerHTML = UI.dataTable({
      label: "Items", open: true, empty: filtered ? "No matching items" : "No items",
      columns: [
        { key: "name", label: "Item" }, { key: "category", label: "Category" },
        { key: "make_or_buy", label: "Make or buy" }, { key: "lead_days", label: "Lead time", numeric: true },
        { key: "on_hand", label: "On hand", numeric: true }, { key: "standard_price", label: "Standard price", numeric: true },
      ],
      rows: this.rows.map((item) => ({
        key: item.code, values: { ...item, category: this.category(item) },
        cells: {
          name: UI.recordButton(Master.name(item.name, item.code, "Item"), item.code),
          category: UI.tableText(this.category(item)) + (item.category_code ? UI.tableText(item.category_code, "cell-muted doc-no") : ""),
          make_or_buy: Master.badge(item.make_or_buy),
          lead_days: item.lead_days == null ? "—" : UI.tableText(plural(item.lead_days, "day")),
          on_hand: this.measured(item.on_hand, item.base_uom),
          standard_price: Master.money(item.standard_price),
        },
      })),
    }) + this.pager();
    UI.bindTable(body, { onOpen: (code, opener) => this.preview(this.rows.find((item) => item.code === code), opener) });
    body.querySelector("#itemPrev")?.addEventListener("click", () => this.turn(-1));
    body.querySelector("#itemNext")?.addEventListener("click", () => this.turn(1));
  },

  category(item) {
    const labels = { RAW: "Raw materials", FGM: "Finished goods", MRO: "Maintenance spares" };
    return item.category_name || labels[item.category_code] || "—";
  },

  preview(item, opener) {
    const host = document.querySelector("[data-item-preview]");
    const panel = UI.openPreview(host, {
      id: "item-preview", title: Master.name(item.name, item.code, "Item"), number: item.code, status: Master.badge(item.make_or_buy),
      href: "#/items/" + encodeURIComponent(item.code),
      facets: [["Category", Master.esc(this.category(item))], ["On hand", this.measured(item.on_hand, item.base_uom)]],
      items: this.stockSummary(item, this.plant) + this.itemFacts(item),
      body: this.planningCard(item) + '<div class="u-stack" data-item-evidence></div>',
      footer: this.hasBom(item) ? `<a class="btn" href="#/boms/${encodeURIComponent(item.code)}">Open bill of materials</a>` : "",
    }, { opener });
    void this.itemEvidence(panel, item, this.plant);
  },

  exportPage() {
    const fields = ["code", "name", "category", "make_or_buy", "lead_days", "on_hand", "base_uom", "standard_price"];
    const rows = new Map(this.rows.map((item) => [item.code, item]));
    const csv = (value) => {
      const text = String(value ?? "");
      const safe = /^[=+@\t\r]|^-(?!\d+(?:\.\d+)?$)/.test(text) ? "'" + text : text;
      return '"' + safe.replaceAll('"', '""') + '"';
    };
    const records = [...document.querySelectorAll("#itemsBody [data-row-key]")].map((row) => rows.get(row.dataset.rowKey));
    const lines = [fields.map(csv), ...records.map((item) => fields.map((field) =>
      csv(field === "category" ? this.category(item) : item[field])))];
    const url = URL.createObjectURL(new Blob(["\uFEFF", lines.map((line) => line.join(",")).join("\r\n")],
      { type: "text/csv;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = "items.csv";
    link.click();
    UI.actionToast({ outcome: "Item list downloaded", detail: plural(records.length, "item"), href: "#/items" });
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  },

  /** The pages under a long master: only when the API says there are more items than one page holds. */
  pager() {
    const pages = Math.ceil(this.total / this.size);
    if (pages <= 1) return "";
    return `<div class="filter-bar" style="margin:var(--space-3) 0 0;justify-content:flex-end;">
      <button type="button" class="btn btn-sm" id="itemPrev"${this.pageNo <= 1 ? " disabled" : ""}>Previous</button>
      <span class="cell-muted">Page ${this.pageNo} / ${pages}</span>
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
    return Master.qty(value, unit);
  },

  /** One item: what MRP plans with, the fields the platform owns, its stock at the plant and its bill of materials. */
  async detail(container, code) {
    container.innerHTML = `
      <div class="page-header">${Master.recordBack("#/items", "Items")}<h1>Item</h1></div>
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
    void this.itemEvidence(container, item, plant);
  },

  async itemEvidence(root, item, plant) {
    const host = root.querySelector("[data-item-evidence]");
    const side = root.querySelector("[data-item-evidence-side]") || host;
    if (!host || !side) return;
    host.innerHTML = UI.loadingState(2, "Loading item activity");
    const code = encodeURIComponent(item.code);
    const query = new URLSearchParams({ item: item.code });
    if (plant?.code) query.set("location", plant.code);
    const read = (path) => API.getJSON(path).catch(() => null);
    const [prices, usage, cover, directory, batches] = await Promise.all([
      Auth.can("price.view") ? read(`/api/items/${code}/prices${plant?.code ? "?location=" + encodeURIComponent(plant.code) : ""}`) : null,
      read(`/api/workspace/item-usage?item=${code}`),
      read(`/api/workspace/stock-cover?${query}`),
      Master.stockDirectory(),
      Auth.can("stock.view") ? read(`/api/inventory/batches?item_code=${code}${plant?.code ? "&location=" + encodeURIComponent(plant.code) : ""}`) : null,
    ]);
    if (!host.isConnected) return;
    const stock = (directory?.lines || []).filter((line) => line.item_code === item.code && (!plant?.code || plant.code === line.location_code));
    const position = stock.find((line) => line.location_code === plant?.code);
    const metrics = cover?.lines.find((line) => line.location_code === plant?.code);
    const days = metrics?.days_of_cover;
    const displayQty = (value) => `${formatQty(value, item.base_uom)} ${UI.unit(item.base_uom)}`;
    const noData = UI.recordEmpty("No data yet");
    const lots = [...(batches?.batches || [])].sort((a, b) =>
      String(a.created_at || "").localeCompare(String(b.created_at || "")));
    const stockTable = UI.dataTable({ label: "Stock by store", empty: "No data yet", columns: [
      { key: "place", label: "Store" }, { key: "hand", label: "On hand", numeric: true },
      { key: "reserved", label: "Set aside", numeric: true }, { key: "free", label: "Free", numeric: true },
      { key: "order", label: "On order", numeric: true },
    ], rows: stock.map((line) => ({ key: line.location_code, cells: {
      place: escapeHtml(line.location_name || line.location_code),
      hand: this.measured(line.on_hand, line.uom), reserved: this.measured(line.reserved, line.uom),
      free: this.measured(line.available, line.uom), order: this.measured(line.on_order, line.uom),
    } })) });
    const batchTable = UI.dataTable({ label: "Batches", empty: "No data yet", columns: [
      { key: "batch", label: "Batch" }, { key: "place", label: "Store" },
      { key: "received", label: "Received" }, { key: "qty", label: "Usable", numeric: true },
    ], rows: lots.map((lot) => ({ key: lot.lot_id, cells: {
      batch: escapeHtml(lot.batch_no), place: escapeHtml(lot.location_name || lot.location_code),
      received: UI.date(lot.created_at), qty: this.measured(lot.on_hand, lot.uom),
    } })) });
    const positionCard = position ? UI.statStrip([
      { label: "Status", value: InventoryView.LABELS[position.status] || position.status },
      { label: "Days of cover", value: days == null ? "No data yet" : plural(formatQty(days), "day") },
      { label: "Set aside", value: displayQty(position.reserved) },
      { label: "Free", value: displayQty(position.available) },
      { label: "On order", value: displayQty(position.on_order) },
      { label: "Stock value at standard price", value: metrics?.stock_value == null ? "No data yet" : UI.wholeMoney(metrics.stock_value) },
    ]) : "";
    host.innerHTML = positionCard + UI.card({ title: "Stock by store and batch",
      body: `<div data-item-table>${stockTable}</div><div data-item-table>${batchTable}</div>` }) +
      UI.card({ title: "Price paid, 12 months", sub: prices?.last_paid?.price == null ? "" : `Last price ${UI.wholeMoney(prices.last_paid.price)}`,
        body: Charts.line({ title: "Quantity-weighted monthly order prices", format: (value) => UI.wholeMoney(value),
          points: (prices?.price_history || []).map((row) => ({ label: UI.month(row.month), value: row.avg_price })) }) }) +
      UI.card({ title: "Movements", body: InventoryView.movementList(cover?.movements) });
    const suppliers = prices?.contract_prices || [];
    const supplierCard = UI.card({ title: "Suppliers and contracts", body: suppliers.length ? UI.facts(suppliers.map((row) => [
      row.supplier, `${UI.wholeMoney(row.price)} · ${UI.documentNumber(row.contract, { href: "#/contracts/" + encodeURIComponent(row.contract) })}${row.valid_to ? " · " + UI.date(row.valid_to) : ""}`,
    ])) : noData });
    side.insertAdjacentHTML("beforeend", supplierCard + BomsView.usedInCard(usage?.parents) + '<div data-item-recommendation></div>');
    BomsView.wireUsedIn(side);
    if (plant?.code) WorkRecommendations.attach(side.querySelector("[data-item-recommendation]"), "stock_item", `${item.code}|${plant.code}`);
    for (const table of host.querySelectorAll("[data-item-table]")) UI.bindTable(table);
  },

  page(item, plant) {
    const code = String(item.code || "");
    const stockHref = plant && Auth.can("stock.view")
      ? InventoryView.stockHref({ item_code: code, location_code: plant.code }, "stock") : "";
    return `<div class="page-header">
      ${Master.recordBack("#/items", "Items")}
      <div id="itemSource">${Master.sourceLine(item)}</div>
      </div>
      ${UI.objectHeader({
        title: Master.name(item.name, item.code, "Item"), number: code, status: Master.badge(item.make_or_buy),
        facets: [["Category", Master.esc(this.category(item))], ["Base unit", Master.dash(UI.unit(item.base_uom))],
          ["HSN/SAC", Master.esc(item.hsn_sac || "")], ["GST rate", item.gst_rate == null ? "" : Master.pct(item.gst_rate)]],
        actions: stockHref ? `<a class="btn" href="${stockHref}">Open stock</a>${Auth.can("material.manage", "replenishment.run")
          ? `<a class="btn btn-primary" href="${InventoryView.stockHref({ item_code: code, location_code: plant.code }, "reorder")}">Reorder</a>` : ""}` : "",
      })}
      ${this.stockSummary(item, plant)}
      <div class="doc-layout">
        <div class="doc-main u-stack">
          ${String(item.make_or_buy || "").toLowerCase() === "make" || this.hasBom(item) ? this.bomCard(item) : ""}
          <div class="u-stack" data-item-evidence></div>
          <details class="card"><summary class="card-head">Item details</summary><div class="card-body">${this.itemFacts(item)}</div></details>
        </div>
        <div class="doc-side u-stack">
          ${this.stockCard(item, plant)}${this.ownedCard(item)}
          <div class="u-stack" data-item-evidence-side></div>
        </div>
      </div>`;
  },

  stockSummary(item, plant) {
    const unit = UI.unit(item.base_uom);
    return UI.statStrip([
      { label: "On hand", value: item.on_hand == null ? "—" : `${formatQty(item.on_hand, item.base_uom)} ${unit}`.trim() },
      { label: "Safety stock", value: item.safety_stock == null ? "—" : `${formatQty(item.safety_stock, item.base_uom)} ${unit}`.trim() },
      { label: "Lead time", value: item.lead_days == null ? "—" : plural(item.lead_days, "day") },
      { label: "Standard price", value: Master.money(item.standard_price) },
    ], plant?.name ? `Stock at ${plant.name}` : "Stock and planning");
  },

  /** The bill of materials in force today, level by level; a part that is made shows what it is made of. */
  bomCard(item) {
    const bom = item.bom || null;
    if (!bom) {
      return UI.card({
        title: "Bill of material",
        body: UI.emptyState({ title: "No active bill of material", compact: true,
          actions: '<a class="btn btn-sm" href="#/boms">View all bills</a>' }),
      });
    }
    const rows = Master.bomRows(bom);
    const shape = Master.bomShape(rows);
    const version = bom.version === null || bom.version === undefined ? "no version" : `version ${bom.version}`;
    return UI.card({
      title: "Bill of Materials",
      sub: `${Master.esc(version.charAt(0).toUpperCase() + version.slice(1))} &middot; in force from ${UI.date(bom.effective_from)} &middot; ${plural(shape.lines, "line")} over ${plural(shape.levels, "level")}`,
      body: `
        <div id="itemBom">${Master.bomTable(rows)}</div>`,
    });
  },

  /** Lead time, minimum lot and low-level code: the figures MRP plans back from the need-by date with. */
  planningFacts(item) {
    const unit = item.base_uom || "";
    return [
      ["Make or buy", Master.badge(item.make_or_buy)],
      ["Lead time", item.lead_days == null ? "—" : Master.esc(plural(item.lead_days, "day"))],
      ["Minimum lot", this.measured(item.lot_size_min, unit)],
      ["Low-level code", Master.qty(item.low_level_code)],
      ["Minimum order quantity", this.measured(item.moq, item.purchase_uom || unit)],
    ];
  },

  planningCard(item) {
    return UI.card({ title: "Planning", body: UI.facts(this.planningFacts(item)) });
  },

  /** The fields recorded on the item (GST, HSN, standard price, ABC class): shown here, not edited on this page. */
  ownedCard(item) {
    const gst = item.gst_rate ?? item.gst_rate_override ?? item.gst_rate_pct;
    const rows = [
      ["Standard price", item.standard_price === null || item.standard_price === undefined ? "" : Master.money(item.standard_price)],
      ["GST rate", gst === null || gst === undefined || gst === "" ? "" : Master.pct(gst)],
      ["HSN/SAC", Master.esc(item.hsn_sac || item.hsn || "")],
      ["ABC class", Master.esc(item.abc_class || "")],
    ].filter(([, value]) => value !== "" && value !== null && value !== undefined);
    if (!rows.length) return "";
    return UI.card({
      title: "Pricing and tax",
      body: `<dl class="facts">${rows
        .map(([label, value]) => `<div><dt>${Master.esc(label)}</dt><dd>${value}</dd></div>`)
        .join("")}</dl>`,
    });
  },

  itemFacts(item) {
    return UI.facts([
        ["Item code", `<span class="doc-no">${Master.esc(item.code || "")}</span>`],
        ["Name", Master.esc(item.name || "")],
        ["Category", Master.esc(this.category(item)) + (item.category_code ? " " + UI.tableText(item.category_code, "cell-muted doc-no") : "")],
        ["Kind", Master.dash(item.kind, (word) => Master.esc(word.charAt(0).toUpperCase() + word.slice(1)))],
        ["Base unit", Master.dash(UI.unit(item.base_uom))],
        ["Purchase unit", Master.dash(UI.unit(item.purchase_uom))],
        ["Description", Master.dash(item.description)],
      ]);
  },

  /** Stock at the plant the rest of the screen reads: usable only, and said so. */
  stockCard(item, plant) {
    return UI.card({
      title: "Stock and planning",
      body: UI.facts([
        [Labels.term("plant"), Master.esc(plant?.name || plant?.code || "—")],
        ...this.planningFacts(item),
      ]),
      actions: (!plant || !Auth.can("stock.view")) && Auth.can("stock.view", "replenishment.run") ?
        '<a class="btn btn-sm" href="#/inventory">Open stock</a>' : "",
    });
  },
};
