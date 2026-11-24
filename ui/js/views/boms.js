/**
 * BOMs: every bill of materials the ERP sends, one row per parent item, read only. A row expands to the whole tree the
 * planner and MRP work from: each component with its level, how much one parent takes, the scrap it carries and whether
 * it is made or bought. A parent that is itself a component of another parent appears inside that tree, indented.
 */
const BomsView = {
  rows: [],
  open: new Set(), // the parents the person left expanded
  trees: {}, // what the API sent for a parent, so opening it again is instant

  async render(container, params) {
    const wanted = params && params.id ? masterCode(params.id) : "";
    container.innerHTML = `
      <div class="page-header">
        <h1>BOMs</h1>
        <p>Every bill of materials the ERP sends, parent by parent: what a make item needs, level by level</p>
        <div id="bomSource"></div>
        ${Master.readOnly("the ERP keeps the bills of materials; nothing is changed on this screen.")}
      </div>
      <div id="bomBody"><div class="empty-state">Loading…</div></div>
    `;
    let payload;
    try {
      payload = await API.getJSON("/api/bom");
    } catch {
      const body = document.getElementById("bomBody");
      if (body) body.innerHTML = `<div class="empty-state">Couldn't load the bills of materials. The ERP master may not be reachable from this company yet.</div>`;
      return;
    }
    const body = document.getElementById("bomBody");
    if (!body) return; // the person has already gone to another page
    this.rows = Array.isArray(payload) ? payload : (payload && (payload.boms || payload.items || payload.rows)) || [];
    const source = document.getElementById("bomSource");
    if (source) source.innerHTML = Master.sourceLine(payload);
    if (!this.rows.length) {
      body.innerHTML = `<div class="empty-state">No bills of materials yet. The ERP sends them with the item master when the Admin syncs the ERP connection.</div>`;
      return;
    }
    body.innerHTML = `
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>PARENT</th><th>NAME</th><th>VERSION</th><th>STATUS</th><th>EFFECTIVE FROM</th><th>LINES</th></tr></thead>
          <tbody>
            ${this.rows.map((row, index) => this.row(row, index)).join("")}
          </tbody>
        </table>
      </div>`;
    body.querySelectorAll(".bom-toggle").forEach((button) => {
      button.addEventListener("click", (event) => {
        event.stopPropagation();
        this.toggle(button.dataset.code, Number(button.dataset.index));
      });
    });
    body.querySelectorAll("tr[data-parent]").forEach((tr) => {
      tr.addEventListener("click", (event) => {
        if (event.target.closest("a, button")) return;
        this.toggle(tr.dataset.parent, Number(tr.dataset.index));
      });
    });
    // a parent left open stays open, and a link from Items opens its own
    if (wanted) this.open.add(wanted);
    const opening = [...this.open];
    this.open.clear();
    opening.forEach((code) => {
      const index = this.rows.findIndex((row) => String(row.parent_item_code || row.code) === code);
      if (index >= 0) this.show(code, index);
    });
    if (wanted) {
      const index = this.rows.findIndex((row) => String(row.parent_item_code || row.code) === wanted);
      if (index >= 0) document.getElementById(`bom-detail-${index}`)?.scrollIntoView({ block: "nearest" });
      else {
        this.open.delete(wanted);
        body.insertAdjacentHTML("afterbegin", `<div class="empty-state">There is no bill of materials for ${Master.esc(wanted)}.</div>`);
      }
    }
  },

  lineCount(row) {
    if (Array.isArray(row.lines)) return Master.bomRows(row.lines).length;
    const n = Number(row.lines ?? row.line_count ?? row.lines_count);
    return Number.isFinite(n) ? n : 0;
  },

  row(row, index) {
    const code = String(row.parent_item_code || row.code || "");
    const detailId = `bom-detail-${index}`;
    return `<tr class="clickable" data-parent="${Master.esc(code)}" data-index="${index}">
        <td>
          <button type="button" class="bom-toggle" data-code="${Master.esc(code)}" data-index="${index}"
            aria-expanded="false" aria-controls="${detailId}"
            style="display:inline-flex;align-items:center;gap:6px;background:none;border:0;padding:0;font:inherit;font-weight:var(--weight-medium);color:var(--text-primary);cursor:pointer;">
            <i class="ti ti-chevron-right" aria-hidden="true" style="font-size:14px;color:var(--text-muted);"></i>${Master.esc(code)}
          </button>
        </td>
        <td>${Master.esc(row.parent_name || (row.bom && row.bom.parent_name) || "")}</td>
        <td>${Master.esc(row.version ?? (row.bom && row.bom.version) ?? "—")}</td>
        <td>${statusBadge(row.status || (row.bom && row.bom.status) || "active")}</td>
        <td>${formatDate(row.effective_from || (row.bom && row.bom.effective_from))}</td>
        <td>${plural(this.lineCount(row), "line")}</td>
      </tr>
      <tr id="${detailId}" data-for="${Master.esc(code)}" hidden>
        <td colspan="6" style="padding:0;background:var(--surface-sunken);">
          <div class="bom-tree" style="padding:10px 12px 14px 34px;"></div>
        </td>
      </tr>`;
  },

  /** The tree of one parent, from GET /api/bom/{parent}; the list's own lines stand in until it arrives. */
  treeMarkup(code, row) {
    const payload = this.trees[code] || (Array.isArray(row.lines) ? row.lines : null);
    if (!payload) return `<span class="cell-muted" style="font-size:12.5px;">Opening…</span>`;
    const rows = Master.bomRows(payload).filter((line) => line.code !== code);
    if (!rows.length) return `<p class="cell-muted" style="margin:0;font-size:12.5px;">This bill of materials has no lines.</p>`;
    return `<p class="cell-muted" style="margin:0 0 8px;font-size:11.5px;">Quantity per is what one ${Master.esc(row.parent_name || code)} takes. Scrap % is the allowance MRP adds to it.</p>
      ${Master.bomTable(rows)}`;
  },

  async expand(code, index) {
    const detail = document.getElementById(`bom-detail-${index}`);
    if (!detail) return;
    const row = this.rows[index] || {};
    if (!this.trees[code] && !Array.isArray(row.lines)) {
      try {
        this.trees[code] = await API.getJSON(`/api/bom/${encodeURIComponent(code)}`);
      } catch {
        this.trees[code] = null;
        detail.hidden = false;
        const box = detail.querySelector(".bom-tree");
        if (box) box.innerHTML = `<p class="cell-muted" style="margin:0;font-size:12.5px;">Couldn't load this bill of materials.</p>`;
        return;
      }
    }
    if (!document.getElementById(`bom-detail-${index}`)) return; // the person has already gone to another page
    const box = detail.querySelector(".bom-tree");
    if (!box) return;
    box.innerHTML = this.trees[code] || Array.isArray(row.lines)
      ? this.treeMarkup(code, row)
      : `<p class="cell-muted" style="margin:0;font-size:12.5px;">Couldn't load this bill of materials.</p>`;
    Master.wireBomTree(box);
  },

  /** Opens one parent: its row and its tree, without scrolling (render calls this for what was left open). */
  async show(code, index) {
    const detail = document.getElementById(`bom-detail-${index}`);
    if (!detail) return;
    this.open.add(code);
    detail.hidden = false;
    const button = document.querySelector(`.bom-toggle[data-index="${index}"]`);
    if (button) {
      button.setAttribute("aria-expanded", "true");
      const icon = button.querySelector("i");
      if (icon) icon.className = "ti ti-chevron-down";
    }
    await this.expand(code, index);
  },

  async toggle(code, index) {
    const detail = document.getElementById(`bom-detail-${index}`);
    const button = document.querySelector(`.bom-toggle[data-index="${index}"]`);
    if (this.open.has(code)) {
      this.open.delete(code);
      if (detail) detail.hidden = true;
      if (button) {
        button.setAttribute("aria-expanded", "false");
        const icon = button.querySelector("i");
        if (icon) icon.className = "ti ti-chevron-right";
      }
      return;
    }
    await this.show(code, index);
    detail?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  },
};
