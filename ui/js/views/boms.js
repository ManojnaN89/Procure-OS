/**
 * Bills of material: every bill the ERP sends, one row per parent item, read only. A row opens the whole tree in
 * force today: each part with its place in the tree, how much one parent takes, the unit, the scrap it carries and
 * whether the part is made or bought. The parent row stays where it is while its tree opens under it, and a part
 * that is itself made folds away into itself, so a deep tree stays readable.
 */
const BomsView = {
  rows: [],
  trees: new Map(),
  seq: 0,

  usedInCard(parents = []) {
    const grouped = Map.groupBy(parents, (row) => row.item_code);
    return UI.card({ title: "Used in · bill of materials",
      body: parents.length ? [...grouped].map(([code, rows]) => `<details class="more" data-used-in="${escapeHtml(code)}"><summary>
        ${escapeHtml(rows[0].item_name)} <span class="cell-muted">${escapeHtml(code)}</span></summary>
        <div class="u-mb-2">${rows.map((row) => Master.qty(row.qty_per, row.uom) + " per assembly").join(" · ")}
          · <a href="#/boms/${encodeURIComponent(code)}">Open bill of materials</a></div><div data-used-in-tree></div></details>`).join("")
        : UI.recordEmpty("No data yet") });
  },

  wireUsedIn(host) {
    const reader = Object.assign(Object.create(this), { trees: new Map() });
    host.querySelectorAll("[data-used-in]").forEach((parent) => {
      parent.addEventListener("toggle", () => {
        const tree = parent.querySelector("[data-used-in-tree]");
        if (parent.open && !tree.hasChildNodes()) void reader.show({ parent_item_code: parent.dataset.usedIn }, tree);
      });
    });
  },

  async render(container, params) {
    const wanted = params && params.id ? masterCode(params.id) : "";
    this.trees = new Map();
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div style="min-width:0;">
          ${wanted ? "" : "<h1>Bills of material</h1>"}
          <div class="filter-bar" style="margin:var(--space-2) 0 0;">
            <div id="bomSource"></div>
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
          text: "Reload the page to try again.",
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
    await this.draw(wanted);
  },

  async draw(wanted) {
    const body = document.getElementById("bomBody");
    if (!body) return;
    if (wanted) {
      const row = this.rows.find((entry) => this.codeOf(entry) === wanted);
      OpsKit.loadStyles();
      body.classList?.add("ops-record");
      const events = this.activity(row || {}).map((event) => ({ at: event.date, who: "ERP", what: [event.title, event.detail].filter(Boolean).join(" · ") }));
      body.innerHTML = row ? Master.recordBack("#/boms", "Bills of material") + UI.recordHeader({
        number: this.codeOf(row), title: this.nameOf(row) || "Bill of material",
        status: OpsKit.headerStatus(this.statusWord(row), this.statusOf(row) === "active" ? "approved" : "draft"),
        facts: [["Version", Master.dash(this.versionOf(row))], ["In force from", this.effectiveOf(row) ? UI.listDate(this.effectiveOf(row)) : "—"],
          ["Components", Master.esc(this.lineCount(row))],
          ["Item", Auth.can("master.view") ? `<a href="#/items/${encodeURIComponent(wanted)}">${Master.esc(this.codeOf(row))}</a>` : ""]],
      }) + UI.tabs("bomRecord", [
        { key: "components", label: "Components", html: UI.card({ body: '<div data-bom-full></div>' }) },
        { key: "history", label: "History", html: DocTimeline.table(events, "Nothing has happened yet.", this.codeOf(row)) },
      ], "components") :
        UI.emptyState({ title: "No bill of material for this item", compact: true,
          actions: `<a href="#/items/${encodeURIComponent(wanted)}">Open item</a>` });
      if (row) await this.show(row, body.querySelector("[data-bom-full]"));
      return;
    }
    body.innerHTML = (this.rows.length ?
      '<div class="filter-bar"><label class="table-search"><span class="sr-only">Search bills of material</span>' +
      '<input id="bomSearch" type="search" placeholder="Search parent item"></label>' +
      '<span class="cell-muted" role="status">' + Master.esc(plural(this.rows.length, "parent item")) + '</span></div>' : "") +
      UI.dataTable({
        label: "Bills of material", open: true, worklist: true, empty: "No bills of material",
        columns: [{ key: "code", label: "Parent item", type: "doc" }, { key: "parent", label: "Name" },
          { key: "components", label: "Components", type: "qty" }, { key: "version", label: "Version", type: "qty" },
          { key: "effective", label: "In force from", type: "date" }, { key: "status", label: "Status", type: "status" },
          UI.nextStepColumn()],
        rows: this.rows.map((row) => ({
          key: this.codeOf(row), values: { parent: this.nameOf(row), version: this.versionOf(row),
            status: this.statusOf(row), effective: this.effectiveOf(row), components: this.lineCount(row) },
          cells: { code: UI.recordButton(this.codeOf(row)), parent: UI.tableText(this.nameOf(row) || "—"),
            version: Master.dash(this.versionOf(row)), status: OpsKit.status(this.statusWord(row)),
            effective: this.effectiveOf(row) || "", components: Master.esc(this.lineCount(row)),
            actions: UI.nextStep("View", { href: "#/boms/" + encodeURIComponent(this.codeOf(row)) }) },
        })),
      });
    const table = UI.bindTable(body, { onOpen: (key, opener) => {
      const row = this.rows.find((entry) => this.codeOf(entry) === key);
      const panel = UI.openPreview(body, {
        id: "bom-preview", ...this.header(row), href: "#/boms/" + encodeURIComponent(key),
        items: '<div data-bom-preview-lines></div>', activity: this.activity(row),
        footer: `<a class="btn" href="#/items/${encodeURIComponent(key)}">Open item</a>`,
      }, { opener });
      void this.show(row, panel.querySelector("[data-bom-preview-lines]"));
    } });
    const search = body.querySelector("#bomSearch");
    if (search) UI.bindSearch(search, table.search);
  },

  activity(row) {
    const date = this.effectiveOf(row);
    return date ? [{ title: "Effective date", date, detail: this.versionOf(row) == null ? "" : "Version " + this.versionOf(row) }] : [];
  },

  header(row) {
    return {
      title: this.nameOf(row) || "Bill of material", number: this.codeOf(row),
      status: OpsKit.headerStatus(this.statusWord(row), this.statusOf(row) === "active" ? "approved" : "draft"),
      facets: [["Version", Master.dash(this.versionOf(row))], ["In force from", this.effectiveOf(row) ? UI.listDate(this.effectiveOf(row)) : "—"],
        ["Components", Master.esc(this.lineCount(row))]],
    };
  },

  codeOf(row) {
    return String(row.parent_item_code || row.code || "");
  },

  nameOf(row) {
    return Master.name(row.parent_name || row.bom?.parent_name, this.codeOf(row), "");
  },

  versionOf(row) {
    return row.version ?? (row.bom && row.bom.version) ?? null;
  },

  statusOf(row) {
    return row.status || (row.bom && row.bom.status) || "active";
  },

  /** The bill's status in words: In force, or the ERP's own word. */
  statusWord(row) {
    const status = String(this.statusOf(row));
    return status === "active" ? "In force" : UI.sentenceCase(status.replace(/_/g, " "));
  },

  effectiveOf(row) {
    return row.effective_from || (row.bom && row.bom.effective_from) || null;
  },

  lineCount(row) {
    if (Array.isArray(row.lines)) return Master.bomRows(row.lines).length;
    const n = Number(row.lines ?? row.line_count ?? row.lines_count);
    return Number.isFinite(n) ? n : 0;
  },

  /** The tree of one parent, from GET /api/bom/{parent}; the list's own line count stands in until it arrives. */
  treeMarkup(code, row) {
    const payload = this.trees.get(code);
    if (payload === undefined) return `<span class="cell-muted">Opening the bill of materials&hellip;</span>`;
    if (payload && payload.state === "error") {
      return UI.callout(
        "warning",
        "This bill of materials could not be read",
        `<p style="margin:0;">Reload the page to try again.</p>`,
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
    return UI.statStrip([
      { label: "Version", value: payload.version }, { label: "In force from", value: UI.date(payload.effective_from) },
      { label: "Components", value: shape.lines }, { label: "Levels", value: shape.levels },
    ], "Bill of material summary") + Master.bomTable(rows);
  },

  async show(row, box) {
    const code = this.codeOf(row);
    box.innerHTML = UI.skeletonRows(3, "Components");
    if (!this.trees.has(code) || this.trees.get(code)?.state === "error") {
      try {
        this.trees.set(code, await API.getJSON("/api/bom/" + encodeURIComponent(code)));
      } catch (error) {
        this.trees.set(code, { state: error.status === 404 || error.message?.includes("(404)") ? "none" : "error" });
      }
    }
    if (!box.isConnected) return;
    box.innerHTML = this.treeMarkup(code, row);
    Master.wireBomTree(box);
  },
};
