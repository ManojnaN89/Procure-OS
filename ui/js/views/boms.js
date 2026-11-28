/**
 * Bills of material: every bill the ERP sends, one row per parent item, read only. A row opens the whole tree in
 * force today: each part with its place in the tree, how much one parent takes, the unit, the scrap it carries and
 * whether the part is made or bought. The parent row stays where it is while its tree opens under it, and a part
 * that is itself made folds away into itself, so a deep tree stays readable.
 */
const BomsView = {
  /** The parent cell is one button, so the whole row opens and closes the tree (no one-off stylesheet rule for it). */
  TOGGLE_STYLE:
    "display:flex;align-items:flex-start;gap:6px;width:100%;margin:0;padding:0;background:none;border:0;font:inherit;color:inherit;text-align:left;cursor:pointer;",
  rows: [],
  open: new Set(), // the parents the person left expanded
  trees: {}, // what the API sent for a parent (or false when it could not be read), so opening it again is instant
  filter: "",
  seq: 0,

  async render(container, params) {
    const wanted = params && params.id ? masterCode(params.id) : "";
    if (wanted) this.open.add(wanted);
    this.filter = "";
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div style="min-width:0;">
          <h1>Bills of material</h1>
          <p>Every bill of materials the ERP sends, parent by parent: what a make item needs, level by level</p>
          <div class="filter-bar" style="margin:var(--space-2) 0 0;">
            <div id="bomSource"></div>
            ${Master.readOnly("the ERP keeps the bills of materials; nothing is changed on this screen.")}
          </div>
        </div>
      </div>
      <div id="bomBody">${UI.loadingState(4, "Loading the bills of material.")}</div>
    `;
    const mine = ++this.seq;
    let payload;
    try {
      payload = await API.getJSON("/api/bom");
    } catch (error) {
      if (mine !== this.seq) return;
      const body = document.getElementById("bomBody");
      if (body && error && error.status === 403) body.innerHTML = UI.noAccess({ what: "the bills of material", error });
      else if (body) {
        body.innerHTML = UI.errorState({
          title: "The bills of material could not load",
          text: "Reload the page to try again. If it still fails, the ERP master may not be reachable from this company yet.",
        });
      }
      return;
    }
    if (mine !== this.seq) return;
    const body = document.getElementById("bomBody");
    if (!body) return; // the person has already gone to another page
    this.rows = Array.isArray(payload) ? payload : (payload && (payload.boms || payload.items || payload.rows)) || [];
    const source = document.getElementById("bomSource");
    if (source) source.innerHTML = Master.sourceLine(payload);
    this.draw(wanted);
  },

  draw(wanted) {
    const body = document.getElementById("bomBody");
    if (!body) return;
    if (!this.rows.length) {
      body.innerHTML = UI.emptyState({
        title: "No bills of material yet",
        text: "The ERP sends them with the item master when an Admin syncs the ERP connection.",
        next: "open the ERP connection from the Admin group.",
        icon: "ti-sitemap",
      });
      return;
    }
    body.innerHTML = `
      <div class="filter-bar">
        <label class="table-search" style="min-width:240px;">
          <i class="ti ti-search" aria-hidden="true"></i>
          <span class="sr-only">Search a bill of materials by parent code or name</span>
          <input id="bomSearch" type="search" autocomplete="off" placeholder="Search a parent item">
        </label>
        <span class="cell-muted" id="bomSummary" role="status" aria-live="polite">${plural(this.rows.length, "parent item")}</span>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>Parent item</th><th>Version and status</th><th>In force from</th><th>Components</th></tr></thead>
          <tbody>
            ${this.rows.map((row, index) => this.row(row, index)).join("")}
          </tbody>
        </table>
      </div>
    `;
    const search = document.getElementById("bomSearch");
    search.addEventListener("input", () => this.applyFilter());
    body.querySelectorAll(".bom-toggle").forEach((button) => {
      button.addEventListener("click", (event) => {
        event.stopPropagation();
        this.toggle(button.dataset.code, Number(button.dataset.index));
      });
    });
    body.querySelectorAll("tr[data-parent]").forEach((tr) => {
      tr.addEventListener("click", (event) => {
        if (event.target.closest("a, button")) return; // the chevron and the item links go where the person meant
        this.toggle(tr.dataset.code, Number(tr.dataset.index));
      });
    });
    // a parent left open stays open, and a link from an item opens its own
    [...this.open].forEach((code) => {
      const index = this.indexOf(code);
      if (index < 0) {
        this.open.delete(code); // the ERP no longer sends it
        return;
      }
      this.show(code, index, { scroll: code === wanted }).catch(() => {});
    });
    if (wanted && this.indexOf(wanted) < 0) {
      body.insertAdjacentHTML(
        "afterbegin",
        UI.callout("info", "No bill of materials for that item", `<p style="margin:0;">The ERP sent no bill of materials in force for <span class="doc-no">${Master.esc(wanted)}</span>. <a href="#/items/${encodeURIComponent(wanted)}">Open the item</a> to see whether it is made or bought.</p>`),
      );
    }
  },

  indexOf(code) {
    return this.rows.findIndex((row) => this.codeOf(row) === String(code));
  },

  codeOf(row) {
    return String(row.parent_item_code || row.code || "");
  },

  nameOf(row) {
    return String(row.parent_name || (row.bom && row.bom.parent_name) || "");
  },

  versionOf(row) {
    return row.version ?? (row.bom && row.bom.version) ?? null;
  },

  statusOf(row) {
    return row.status || (row.bom && row.bom.status) || "active";
  },

  effectiveOf(row) {
    return row.effective_from || (row.bom && row.bom.effective_from) || null;
  },

  lineCount(row) {
    if (Array.isArray(row.lines)) return Master.bomRows(row.lines).length;
    const n = Number(row.lines ?? row.line_count ?? row.lines_count);
    return Number.isFinite(n) ? n : 0;
  },

  row(row, index) {
    const code = this.codeOf(row);
    const name = this.nameOf(row);
    const detailId = `bom-detail-${index}`;
    const version = this.versionOf(row);
    return `<tr class="clickable" data-parent="${Master.esc(code)}" data-index="${index}" data-code="${Master.esc(code)}" data-name="${Master.esc(name)}">
        <td>
          <button type="button" class="bom-toggle" data-code="${Master.esc(code)}" data-index="${index}"
            aria-expanded="false" aria-controls="${detailId}" style="${this.TOGGLE_STYLE}">
            <i class="ti ti-chevron-right" aria-hidden="true" style="font-size:var(--text-base);color:var(--color-text-muted);flex-shrink:0;"></i>
            <span style="min-width:0;">
              <span class="doc-no" style="font-weight:var(--weight-medium);">${Master.esc(code)}</span>
              <span class="cell-muted" style="display:block;">${Master.esc(name)}</span>
            </span>
          </button>
        </td>
        <td>${version === null || version === undefined ? `<span class="cell-muted">&mdash;</span>` : Master.esc(version)}<div class="help">${statusBadge(this.statusOf(row))}</div></td>
        <td class="nowrap">${this.effectiveOf(row) ? formatDate(this.effectiveOf(row)) : `<span class="cell-muted">&mdash;</span>`}</td>
        <td class="nowrap">${plural(this.lineCount(row), "component")}<div class="help">at level 1</div></td>
      </tr>
      <tr id="${detailId}" data-for="${Master.esc(code)}" hidden>
        <td colspan="4" style="padding:0;background:var(--color-surface-sunken);">
          <div class="bom-tree" style="padding:var(--space-3) var(--space-4) var(--space-4) var(--space-6);"></div>
        </td>
      </tr>`;
  },

  /** The tree of one parent, from GET /api/bom/{parent}; the list's own line count stands in until it arrives. */
  treeMarkup(code, row) {
    const payload = this.trees[code];
    if (payload === undefined) return `<span class="cell-muted">Opening the bill of materials&hellip;</span>`;
    if (payload && payload.state === "error") {
      return UI.callout(
        "warning",
        "This bill of materials could not be read",
        `<p style="margin:0;">Reload the page to try again. If it still fails, the ERP master may not be reachable from this company.</p>`,
      );
    }
    if (payload && payload.state === "none") {
      const version = this.versionOf(row);
      return UI.callout(
        "warning",
        "No version of this bill is in force today",
        `<p style="margin:0;">The newest the ERP sent is ${version === null || version === undefined ? "an earlier version" : `version ${Master.esc(version)}`}, and it is not active today. Nothing can be planned against its lines until it takes effect.</p>`,
      );
    }
    const rows = Master.bomRows(payload).filter((line) => line.code !== code);
    if (!rows.length) return `<p class="cell-muted" style="margin:0;">This bill of materials has no lines.</p>`;
    const shape = Master.bomShape(rows);
    const version = payload.version === null || payload.version === undefined ? "no version" : `version ${Master.esc(payload.version)}`;
    return `
      <div style="display:flex;gap:var(--space-4);align-items:baseline;flex-wrap:wrap;margin-bottom:var(--space-1);">
        <span class="cell-muted">${version.charAt(0).toUpperCase() + version.slice(1)} &middot; in force from ${formatDate(payload.effective_from)}</span>
        <span class="cell-muted">${plural(shape.lines, "line")} over ${plural(shape.levels, "level")}</span>
        <a href="#/items/${encodeURIComponent(code)}" style="margin-left:auto;">Open the item</a>
      </div>
      <p class="cell-muted" style="margin:0 0 var(--space-2);">Quantity per is what one ${Master.esc(this.nameOf(row) || code)} takes. Scrap % is the allowance MRP adds to it.</p>
      ${Master.bomTable(rows)}`;
  },

  async show(code, index, { scroll = false } = {}) {
    const detail = document.getElementById(`bom-detail-${index}`);
    const button = document.querySelector(`.bom-toggle[data-index="${index}"]`);
    if (!detail) return;
    this.open.add(code);
    detail.hidden = false;
    if (button) {
      button.setAttribute("aria-expanded", "true");
      const icon = button.querySelector("i");
      if (icon) icon.className = "ti ti-chevron-down";
    }
    const box = detail.querySelector(".bom-tree");
    if (!box) return;
    if (this.trees[code] === undefined) {
      box.innerHTML = `<span class="cell-muted">Opening the bill of materials&hellip;</span>`;
      try {
        this.trees[code] = await API.getJSON(`/api/bom/${encodeURIComponent(code)}`);
      } catch (error) {
        // a 404 is the API saying no version is in force today; anything else is the read itself failing
        this.trees[code] = { state: String((error && error.message) || "").includes("(404)") ? "none" : "error" };
      }
    }
    if (!document.getElementById(`bom-detail-${index}`)) return; // the person has already gone to another page
    box.innerHTML = this.treeMarkup(code, this.rows[index] || {});
    Master.wireBomTree(box);
    if (scroll) detail.scrollIntoView({ block: "nearest" });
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
    if (this.trees[code] && this.trees[code].state === "error") delete this.trees[code]; // opening it again tries the read again
    await this.show(code, index);
  },

  /** The search box hides the parents that do not match, and the trees of the ones it hides with them. */
  applyFilter() {
    const input = document.getElementById("bomSearch");
    if (!input) return;
    const needle = input.value.trim().toLowerCase();
    this.filter = needle;
    const hidden = new Set();
    let shown = 0;
    document.querySelectorAll("tbody tr[data-parent]").forEach((tr) => {
      const hit = !needle || `${tr.dataset.code} ${tr.dataset.name}`.toLowerCase().includes(needle);
      tr.hidden = !hit;
      if (hit) shown += 1;
      else hidden.add(tr.dataset.code);
    });
    document.querySelectorAll("tr[data-for]").forEach((detail) => {
      detail.hidden = hidden.has(detail.dataset.for) || !this.open.has(detail.dataset.for);
    });
    const summary = document.getElementById("bomSummary");
    if (summary) {
      summary.textContent = needle
        ? `${plural(shown, "parent item")} of ${this.rows.length}`
        : plural(this.rows.length, "parent item");
    }
  },
};
