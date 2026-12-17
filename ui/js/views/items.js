/**
 * The item master with stock, open supply, and usage. Each row opens the item record.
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
    return escapeText(value);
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
    return `<span class="src-tag"><span class="dot" aria-hidden="true"></span>${this.esc(source === "erp" ? "ERP" : source)}</span>`;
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
  filters: { search: "", category: "", location: "", stocked: "", below_reorder: "" },
  pageNo: 1,
  size: 50,
  seq: 0,
  columns: [
    ["item", "Item"], ["category", "Category"], ["unit", "Unit"], ["on_hand", "On hand", true],
    ["reorder", "Reorder level", true], ["supply", "Open supply", true], ["lead", "Lead time", true],
    ["supplier", "Main supplier"], ["status", "Status"],
  ],
  statuses: { ok: ["OK", "done"], below_reorder: ["Below reorder", "waiting"], no_stock: ["No stock", "blocked"] },

  render(container, params) {
    if (this.filterUser !== Auth.me) {
      this.filterUser = Auth.me;
      this.filters = { search: "", category: "", location: "", stocked: "", below_reorder: "" };
      this.pageNo = 1;
      this.categories = [];
      this.plants = [];
    }
    return params?.id ? this.detail(container, masterCode(params.id)) : this.list(container);
  },

  options(rows, all, selected) {
    return [["", all], ...rows.map(({ code, name }) => [code, name || code])].map(([value, label]) =>
      `<option value="${Master.esc(value)}"${value === selected ? " selected" : ""}>${Master.esc(label)}</option>`).join("");
  },

  list(container) {
    const { search, category, location, stocked, below_reorder } = this.filters;
    container.innerHTML = `
      <div class="page-header page-header-row"><h1>Items</h1>
        ${MasterLoad.note("item")}
        <button class="btn btn-sm" type="button" id="itemExport" disabled>Export</button>
      </div>
      <form class="filter-bar items-filters" aria-label="Item filters">
        <input name="search" type="search" aria-label="Code or name" placeholder="Code or name"
          autocomplete="off" value="${Master.esc(search)}">
        <label>Category <select name="category">${this.options(this.categories, "All", category)}</select></label>
        <label>Plant <select name="location">${this.options(this.plants, "All plants", location)}</select></label>
        <fieldset class="items-stock-filter" aria-label="Stocked items">
          ${[["", "All"], ["true", "Stocked"], ["false", "Not stocked"]].map(([value, label]) =>
            `<label><input type="radio" name="stocked" value="${value}"${value === stocked ? " checked" : ""}>
              <span>${label}</span></label>`).join("")}
        </fieldset>
        <label><input name="below_reorder" type="checkbox" value="true"${below_reorder ? " checked" : ""}> Below reorder level</label>
        <span class="cell-muted items-filter-count" id="itemSummary" role="status"></span>
      </form>
      <section class="card" id="itemsBody">${UI.skeletonRows(5, "Items")}</section>`;
    UI.bindFilters(container.querySelector("form"), { panel: container.querySelector("#itemsBody"), onChange: (values) => {
      this.filters = { ...values, search: values.search.trim() };
      this.pageNo = 1;
      return this.load(container);
    } });
    container.querySelector("#itemExport").onclick = () => this.exportPage(container);
    MasterLoad.bind(container, "item", () => this.load(container));
    return this.load(container);
  },

  async load(container) {
    const mine = ++this.seq;
    const body = container.querySelector("#itemsBody");
    const button = container.querySelector("#itemExport");
    button.disabled = true;
    for (const pager of body.querySelectorAll("#itemPrev, #itemNext")) pager.disabled = true;
    const params = new URLSearchParams({ overview: "true", page: this.pageNo, size: this.size });
    for (const [key, value] of Object.entries(this.filters)) if (value) params.set(key, value);
    let payload;
    try {
      payload = await API.getJSON("/api/masters/items?" + params);
    } catch (error) {
      if (mine !== this.seq || !body.isConnected) return;
      body.innerHTML = error.status === 403 ? UI.noAccess({ what: "the items", error }) :
        UI.errorState({ title: "The items could not load", text: "Reload the page to try again." });
      return;
    }
    if (mine !== this.seq || !body.isConnected) return;
    this.rows = payload.items;
    this.total = payload.total;
    this.categories = payload.categories;
    this.plants = payload.plants;
    const form = container.querySelector("form");
    form.elements.category.innerHTML = this.options(this.categories, "All", this.filters.category);
    form.elements.location.innerHTML = this.options(this.plants, "All plants", this.filters.location);
    container.querySelector("#itemSummary").textContent = plural(this.total, "item");
    button.disabled = !this.rows.length;
    this.table(container, body);
  },

  href(route, id) {
    return "#/" + route + "/" + encodeURIComponent(id);
  },

  status(item) {
    return UI.pill(...this.statuses[item.stock_status]);
  },

  breakdown(item) {
    return item.stock_by_place.map((place) => `${Master.esc(place.name || place.code)} ${Master.qty(place.on_hand)}`).join(" · ");
  },

  lead(days) {
    return days == null ? "—" : Master.esc(plural(days, "day"));
  },

  table(container, body) {
    body.innerHTML = this.dataTable("Items", this.columns, this.rows.map((item) => ({
      key: item.code,
      values: { item: item.name, on_hand: item.on_hand_total, supply: item.open_supply,
        reorder: item.reorder_level, lead: item.lead_days },
      cells: {
        item: `<a class="items-record" href="${this.href("items", item.code)}">${Master.esc(item.name || item.code)}
          <span class="cell-muted doc-no">${Master.esc(item.code)}</span></a>`,
        category: Master.dash(item.category_name), unit: Master.dash(UI.unit(item.base_uom)),
        on_hand: `<span title="${this.breakdown(item)}">${Master.qty(item.on_hand_total)}</span>`,
        reorder: item.reorder_level == null ? '<span class="cell-muted">Not set</span>' : Master.qty(item.reorder_level),
        supply: Master.qty(item.open_supply), lead: this.lead(item.lead_days),
        supplier: Master.dash(item.main_supplier?.name), status: this.status(item),
      },
    })), { open: true, empty: "No matching items" }) + this.pager();
    UI.bindTable(body, { onOpen: (code) => Router.go("items", { id: code }) });
    for (const [id, step] of [["itemPrev", -1], ["itemNext", 1]]) {
      body.querySelector("#" + id)?.addEventListener("click", () => {
        this.pageNo += step;
        this.load(container);
      });
    }
  },

  exportPage(container) {
    const byCode = new Map(this.rows.map((item) => [item.code, item]));
    const records = [...container.querySelectorAll("#itemsBody [data-row-key]")].map(({ dataset }) => {
      const item = byCode.get(dataset.rowKey);
      return [item.code, item.name, item.category_name, UI.unit(item.base_uom), item.on_hand_total,
        item.reorder_level ?? "Not set", item.open_supply, item.lead_days, item.main_supplier?.name,
        this.statuses[item.stock_status][0]];
    });
    const csv = (value) => {
      const text = String(value ?? "");
      const safe = /^[=+@\t\r]|^-(?!\d+(?:\.\d+)?$)/.test(text) ? "'" + text : text;
      return '"' + safe.replaceAll('"', '""') + '"';
    };
    const lines = [["Item code", "Item name", ...this.columns.slice(1).map(([, label]) => label)], ...records];
    const url = URL.createObjectURL(new Blob(["\uFEFF", lines.map((line) => line.map(csv).join(",")).join("\r\n")],
      { type: "text/csv;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = "items.csv";
    link.click();
    UI.actionToast({ outcome: "Item list downloaded", detail: plural(records.length, "item"), href: "#/items" });
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  },

  pager() {
    const pages = Math.ceil(this.total / this.size);
    if (pages <= 1) return "";
    return `<div class="filter-bar items-pager">
      <button type="button" class="btn btn-sm" id="itemPrev"${this.pageNo <= 1 ? " disabled" : ""}>Previous</button>
      <span class="cell-muted">Page ${this.pageNo} / ${pages}</span>
      <button type="button" class="btn btn-sm" id="itemNext"${this.pageNo >= pages ? " disabled" : ""}>Next</button>
    </div>`;
  },

  async detail(container, code) {
    container.innerHTML = `<div class="page-header">${Master.recordBack("#/items", "Items")}<h1>Item</h1></div>
      <div id="itemBody">${UI.loadingState(4, "Loading this item.")}</div>`;
    const body = container.querySelector("#itemBody");
    const key = encodeURIComponent(code);
    const params = new URLSearchParams({ overview: "true" });
    if (this.filters.location) params.set("location", this.filters.location);
    let item;
    try {
      item = await API.getJSON(`/api/masters/items/${key}?${params}`);
    } catch (error) {
      if (body.isConnected) body.innerHTML = error.status === 403 ? UI.noAccess({ what: "this item", error }) :
        UI.errorState({ title: "That item could not load", action: '<a class="btn" href="#/items">Back to items</a>' });
      return;
    }
    if (!body.isConnected) return;
    this.plantUser = Auth.me;
    this.plant = item.planning_place;
    container.innerHTML = this.page(item);
    for (const host of container.querySelectorAll("[data-items-table]")) UI.bindTable(host);
    ItemCostRecipe.mount(container, item.code);
    const usage = container.querySelector("[data-items-parents]");
    let parents;
    try {
      ({ parents } = await API.getJSON(`/api/workspace/item-usage?item=${key}`));
    } catch {
      if (usage.isConnected) usage.innerHTML = UI.recordEmpty("—");
      return;
    }
    if (!usage.isConnected) return;
    usage.innerHTML = this.usedIn(item, parents);
    UI.bindTable(usage);
  },

  page(item) {
    const unit = item.base_uom;
    const code = Master.esc(item.code);
    const description = [
      Master.esc(item.description), Master.esc(item.category_name),
      unit && `${item.make_or_buy === "make" ? "Made" : "Bought"} in ${Master.esc(UI.unit(item.purchase_uom || unit))}`,
      item.lot_size_min != null && `lot of ${Master.qty(item.lot_size_min, unit)}`,
      item.lead_days != null && `lead time ${this.lead(item.lead_days)}`,
      item.reorder_level != null && `reorder level ${Master.qty(item.reorder_level, unit)}`,
    ].filter(Boolean).join(" · ");
    const price = Auth.can("price.view") ? item.last_price : null;
    const orderCount = new Set(item.suppliers.flatMap((supplier) => supplier.open_orders || [])).size;
    const nextDelivery = item.stock_by_place.map((place) => place.next_date).filter(Boolean).sort()[0];
    const deliveryNote = [orderCount ? plural(orderCount, "purchase order") : "",
      nextDelivery ? "Next " + UI.date(nextDelivery, { short: true }) : ""].filter(Boolean).join(" · ");
    const figures = [
      ["On hand", Master.qty(item.on_hand_total, unit), this.breakdown(item)],
      ["Set aside", Master.qty(item.reserved_total, unit)],
      ["On order", Master.qty(item.open_supply, unit), deliveryNote],
      ["Free to use", Master.qty(item.free_total, unit), "After what is set aside"],
    ];
    if (Auth.can("price.view")) figures.push(["Last price", this.price(price), price && this.doc(price.no, "purchase-orders")]);
    const tabs = [
      { key: "stock", label: "Stock by place", html: this.stockByPlace(item) },
      { key: "movements", label: "Movements", html: this.movements(item) },
      { key: "suppliers", label: "Suppliers", html: this.suppliers(item) },
      { key: "usage", label: "Usage", html: this.usage(item) },
      ItemCostRecipe.tab(item),
    ];
    return `<div class="items-record-page">
      ${UI.backLink("#/items", "Items")}
      <section class="card items-record-header">
        <div><h1>${Master.esc(item.name || item.code)}</h1>${this.status(item)}
          <span class="doc-no cell-muted">${code}${item.hsn_sac ? ` · HSN ${Master.esc(item.hsn_sac)}` : ""}</span></div>
        <p class="cell-muted">${description}</p>
      </section>
      <div class="items-figures">${figures.map(([label, value, note]) => `<div class="card items-figure">
        <div class="cell-muted">${label}</div><strong>${value}</strong>${note ? `<div class="cell-muted">${note}</div>` : ""}
      </div>`).join("")}</div>
      <section class="card items-record-tabs">${UI.tabs("itemTabs", tabs, "stock")}</section>
    </div>`;
  },

  dataTable(label, columns, rows, options = {}) {
    return UI.dataTable({ label, empty: "—", ...options,
      columns: columns.map(([key, title, numeric]) => ({ key, label: title, numeric })), rows });
  },

  doc(no, route, label = no) {
    if (!no) return "—";
    const allowed = {
      "purchase-orders": Auth.can("price.view") && Auth.can("po.create", "po.approve", "po.send", "grn.create", "invoice.view", "audit.view"),
      receiving: Auth.can("grn.create", "po.create", "grn.inspect", "audit.view"),
      "material-requests": Auth.can("material.manage"),
    };
    return UI.documentNumber(label, { href: allowed[route] ? this.href(route, no) : "", showType: false });
  },

  stockByPlace(item) {
    return `<div data-items-table>${this.dataTable("Stock by place", [
      ["place", "Place"], ["store", "Store"], ["hand", "On hand", true], ["reserved", "Set aside", true],
      ["hold", "On hold", true], ["free", "Free", true], ["order", "On order", true], ["delivery", "Next delivery"],
    ], item.stock_by_place.map((place) => ({ key: place.code, cells: {
      place: Master.esc(place.name || place.code), store: "—", hand: Master.qty(place.on_hand),
      reserved: Master.qty(place.reserved), hold: Master.qty(place.held), free: Master.qty(place.free),
      order: Master.qty(place.on_order), delivery: place.next_order ?
        `${this.doc(place.next_order, "purchase-orders")} · ${UI.date(place.next_date)}` : "—",
    } })))}</div>`;
  },

  movements(item) {
    const names = { opening: "Opening stock", issue: "Issue", receipt: "Receipt", adjust: "Adjustment", requalify: "Quality change",
      return: "Return", transfer_in: "Transfer in", transfer_out: "Transfer out", receipt_reversal: "Receipt reversal" };
    return `<div data-items-table>${this.dataTable("Movements", [
      ["date", "Date"], ["type", "Movement"], ["doc", "Document"], ["place", "Place"], ["qty", "Quantity", true],
      ["balance", "Balance", true], ["actor", "By"],
    ], item.movements.map((move) => ({ key: move.id, cells: {
      date: move.date, type: Master.esc(move.ref_doc === "stock count" ? "Count" : names[move.type] || move.type),
      doc: move.ref_doc === "stock count" ? "—" : this.doc(move.ref_doc, move.route),
      place: Master.dash(move.place), qty: Master.qty(move.qty), balance: Master.qty(move.balance), actor: Master.dash(move.actor),
    } })))}</div>`;
  },

  price(row) {
    return row?.price == null ? "—" : `${UI.money(row.price, true)}${row.uom ? ` / ${Master.esc(UI.unit(row.uom))}` : ""}`;
  },

  suppliers(item) {
    const prices = Auth.can("price.view");
    return `<div data-items-table>${this.dataTable("Suppliers", [
      ["name", "Supplier"], ["places", "Supplies to"], ["lead", "Lead time", true], ["delivery", "Last delivery"],
      ["on_time", "On time, 12 months"], ["orders", "Open orders"], ...(prices ? [["price", "Last price", true]] : []),
    ], item.suppliers.map((supplier, index) => {
      const name = Master.dash(supplier.name);
      const link = supplier.name && prices && Auth.can("supplier.view", "supplier.propose", "supplier.documents", "supplier.activate", "supplier.verify_bank");
      return { key: supplier.code, cells: {
        name: (link ? `<a href="${this.href("vendors", supplier.code)}">${name}</a>` : name) +
          (index === 0 ? " " + UI.pill("Main", "info", { dot: false }) : ""),
        places: Master.dash(supplier.destinations?.join(", ")), lead: this.lead(supplier.lead_days),
        delivery: supplier.last_delivery ? UI.date(supplier.last_delivery) +
          (supplier.last_units === 1 ? ` · ${Master.qty(supplier.last_qty, supplier.last_uom)}` : "") : "—",
        on_time: supplier.delivery_count ? `${supplier.on_time} of ${supplier.delivery_count}` : "—",
        orders: supplier.open_orders?.map((no) => this.doc(no, "purchase-orders")).join(", ") || "—",
        ...(prices ? { price: this.price(item.supplier_prices?.[supplier.code]) } : {}),
      } };
    }))}</div>`;
  },

  usage(item) {
    const unit = UI.unit(item.base_uom);
    const chart = item.monthly_issues.length ? Charts.bar({
      title: "Monthly issues", points: item.monthly_issues.map(({ month, qty }) => ({ label: UI.month(month), value: qty })),
      format: (value) => formatQty(value),
    }) : UI.recordEmpty("—");
    const bom = item.bom ? `<p class="items-bom-link"><a href="${this.href("boms", item.code)}">Bill of materials</a></p>` : "";
    return `<div class="items-usage">
      <section>${UI.card({ title: "Monthly issues", sub: unit ? Master.esc(unit) + " per month" : "", body: chart })}</section>
      <section>${UI.card({ title: "Used in", body: `<div data-items-parents>${UI.loadingState(1, "Loading usage.")}</div>` })}</section>
    </div>${bom}`;
  },

  usedIn(item, parents) {
    return this.dataTable("Used in", [["product", "Product"], ["qty", "Per unit", true], ["orders", "Open production orders"]],
      parents.map((parent) => ({ key: `${parent.item_code}:${parent.line_no}`, cells: {
        product: `<a href="${this.href("boms", parent.item_code)}">${Master.esc(parent.item_name || parent.item_code)}</a>
          <div class="doc-no cell-muted">${Master.esc(parent.item_code)}</div>`,
        qty: Master.qty(parent.qty_per, parent.uom),
        orders: item.production_orders.filter((order) => order.product_code === parent.item_code)
          .map((order) => this.doc(order.material_request, "material-requests", order.order_no)).join(", ") || "—",
      } })));
  },
};

/**
 * Who changes the items and the bills of material. With an ERP they are the ERP's: read only here, kept up to date by
 * its import. Standalone, the Planner loads them from a file here, checked first and loaded only on the person's say.
 */
const MasterLoad = {
  BUTTONS: { item: "Upload items", bom: "Upload bills of material" },

  note(kind) {
    if (typeof Nav === "undefined") return "";
    if (Nav.company().hasErp) {
      return `<span class="cell-muted" data-master-note>Kept by the ERP: read only here, updated when its import runs</span>`;
    }
    if (!Auth.can("master.edit")) return "";
    return `<button type="button" class="btn btn-sm" data-master-load="${kind}">${this.BUTTONS[kind]}</button>`;
  },

  bind(root, kind, reload) {
    const opener = root.querySelector(`[data-master-load="${kind}"]`);
    if (!opener) return;
    opener.addEventListener("click", () => {
      if (root.querySelector("[data-master-load-form]")) return;
      const form = document.createElement("form");
      form.dataset.masterLoadForm = "";
      form.className = "card u-stack-sm";
      form.innerHTML = `<label class="field">File (CSV or Excel, in the template's columns)
          <input name="file" type="file" accept=".csv,.xlsx" required></label>
        ${UI.formActions({
          primary: '<button type="submit" class="btn btn-primary btn-sm">Check</button>',
          secondary: '<button type="button" class="btn btn-sm" data-master-load-go hidden>Load</button>',
        })}
        <div class="field-error" data-master-load-error role="alert"></div><div data-master-load-result role="status"></div>`;
      opener.closest(".page-header").after(form);
      this.wire(form, kind, reload);
    });
  },

  wire(form, kind, reload) {
    const error = form.querySelector("[data-master-load-error]");
    const result = form.querySelector("[data-master-load-result]");
    const go = form.querySelector("[data-master-load-go]");
    const send = async (dryRun) => {
      error.textContent = "";
      const path = `/api/masters/imports/${encodeURIComponent(kind)}${dryRun ? "?dry_run=true" : ""}`;
      const { ok, data } = await UploadColumns.send(path, form.elements.file.files[0], { inputs: [form.elements.file], buttons: [go] });
      if (!ok) {
        error.textContent = UploadColumns.error(data) || "The file could not be uploaded.";
        return;
      }
      if (data.column_matching?.status === "confirmation_required") {
        error.textContent = "Some columns could not be matched. Use the template's column names and check again.";
        return;
      }
      go.hidden = !dryRun || !data.loaded;
      result.innerHTML = `<p>${escapeHtml(plural(data.loaded, "row"))} ${dryRun ? "checked" : "loaded"} · ${escapeHtml(plural(data.rejected.length, "row"))} left out</p>` +
        (data.rejected.length ? `<ul class="u-list">${data.rejected.map((r) => `<li>Line ${escapeHtml(r.line)}: ${escapeHtml(r.reason)}</li>`).join("")}</ul>` : "") +
        (data.warnings.length ? `<ul class="u-list">${data.warnings.map((w) => `<li>${escapeHtml(w)}</li>`).join("")}</ul>` : "");
      if (!dryRun) {
        UI.toast(`${plural(data.added + data.changed, "row")} saved`, "success");
        reload();
      }
    };
    form.addEventListener("submit", (event) => { event.preventDefault(); void send(true); });
    go.addEventListener("click", () => send(false));
  },
};
