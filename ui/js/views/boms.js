/**
 * Bills of material: every bill, one row per parent item. A row opens the whole tree in
 * force today: each part with its place in the tree, how much one parent takes, the unit, the scrap it carries and
 * whether the part is made or bought. The parent row stays where it is while its tree opens under it, and a part
 * that is itself made folds away into itself, so a deep tree stays readable. Where the platform keeps the bills (no
 * ERP owns them) the Planner changes one on its page: Edit opens its components with their quantity and scrap, adds or
 * takes off a component, and Save makes the next version from a date with a reason (PUT /api/bom/{parent}). The ERP's
 * bills stay read only, with the reason in words.
 */
const BomsView = {
  rows: [],
  trees: new Map(),
  seq: 0,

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
        ${wanted ? "" : MasterLoad.note("bom")}
      </div>
      <div id="bomBody">${UI.loadingState(4, "Loading the bills of material.")}</div>
    `;
    const mine = ++this.seq;
    MasterLoad.bind(container, "bom", () => this.render(container, params));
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
      if (row) await this.show(row, body.querySelector("[data-bom-full]"), { edit: true });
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

  async show(row, box, { edit = false } = {}) {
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
    box.innerHTML = this.treeMarkup(code, row) + (edit ? this.editNote(this.trees.get(code)) : "");
    Master.wireBomTree(box);
    box.querySelector("[data-bom-edit]")?.addEventListener("click", () => this.openEditor(box, code));
  },

  // ---- changing a bill: a new version from a date -------------------------------------------------------

  /** Edit for a bill the platform keeps; the reason in words where it is read only. */
  editNote(payload) {
    if (!payload || payload.state) return "";
    if (payload.editable) {
      return '<div class="btn-row u-mt-3"><button type="button" class="btn btn-sm" data-bom-edit>Edit bill</button></div>';
    }
    return payload.read_only_reason ? `<p class="cell-muted u-mt-3" data-bom-read-only>${Master.esc(payload.read_only_reason)}</p>` : "";
  },

  editRow(line) {
    const code = line.component_item_code || "";
    const name = Master.esc(line.component_name || "");
    const component = code
      ? `${Master.esc(code)}${name ? ` <span class="cell-muted">${name}</span>` : ""}`
      : '<input name="component_item_code" aria-label="Component item code" placeholder="Item code" required>';
    return `<tr data-bom-edit-line data-line-no="${Master.esc(line.line_no || "")}" data-code="${Master.esc(code)}">
      <td>${component}</td>
      <td><input name="qty_per" inputmode="decimal" required aria-label="Quantity per of ${Master.esc(code || "the new component")}" value="${Master.esc(line.qty_per || "")}"></td>
      <td><input name="scrap_pct" inputmode="decimal" aria-label="Scrap percentage of ${Master.esc(code || "the new component")}" value="${Master.esc(line.scrap_pct || "0")}"></td>
      <td><button type="button" class="btn btn-sm btn-ghost" data-bom-remove>Remove</button></td></tr>`;
  },

  openEditor(box, code) {
    const payload = this.trees.get(code);
    if (!payload || box.querySelector("[data-bom-editor]")) return;
    const lines = (payload.lines || []).filter((line) => Number(line.level || 1) === 1);
    const form = document.createElement("form");
    form.dataset.bomEditor = "";
    form.className = "card u-stack-sm u-mt-3";
    form.innerHTML = `<h2 class="panel-title">Change ${Master.esc(code)}: a new version</h2>
      <div class="table-wrap"><table class="data-table"><thead><tr><th>Component</th><th>Quantity per</th><th>Scrap %</th><th><span class="sr-only">Remove</span></th></tr></thead>
      <tbody data-bom-edit-lines>${lines.map((line) => this.editRow(line)).join("")}</tbody></table></div>
      <div class="btn-row"><button type="button" class="btn btn-sm" data-bom-add>Add component</button></div>
      <div class="form-grid">
        <label>In force from<input type="date" name="effective_from" required min="${businessToday()}" value="${businessToday()}"></label>
        <label>Reason<input name="reason" required placeholder="Why the bill changes"></label>
      </div>
      <p class="help">The version in force now stays for history. A plan made before this change has to run again.</p>
      ${UI.formActions({
        primary: '<button type="submit" class="btn btn-primary btn-sm">Save new version</button>',
        secondary: '<button type="button" class="btn btn-sm" data-bom-edit-cancel>Cancel</button>',
      })}
      <div class="field-error" data-bom-edit-error role="alert"></div>`;
    box.append(form);
    const body = form.querySelector("[data-bom-edit-lines]");
    form.addEventListener("click", (event) => {
      const remove = event.target.closest("[data-bom-remove]");
      if (remove) remove.closest("tr").remove();
    });
    form.querySelector("[data-bom-add]").addEventListener("click", () => {
      body.insertAdjacentHTML("beforeend", this.editRow({}));
      body.lastElementChild.querySelector("input")?.focus();
    });
    form.querySelector("[data-bom-edit-cancel]").addEventListener("click", () => form.remove());
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      void this.saveVersion(form, box, code);
    });
    form.querySelector('input[name="qty_per"]')?.focus();
  },

  async saveVersion(form, box, code) {
    const error = form.querySelector("[data-bom-edit-error]");
    error.textContent = "";
    const lines = [...form.querySelectorAll("[data-bom-edit-line]")].map((tr) => ({
      ...(tr.dataset.lineNo ? { line_no: Number(tr.dataset.lineNo) } : {}),
      component_item_code: tr.dataset.code || tr.querySelector('[name="component_item_code"]').value.trim(),
      qty_per: tr.querySelector('[name="qty_per"]').value.trim(),
      scrap_pct: tr.querySelector('[name="scrap_pct"]').value.trim() || "0",
    }));
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    const { ok, data } = await API.putJSON("/api/bom/" + encodeURIComponent(code), {
      lines, effective_from: form.elements.effective_from.value, reason: form.elements.reason.value.trim(),
    }).catch(() => ({ ok: false, data: {} }));
    button.disabled = false;
    if (!ok) {
      error.textContent = (typeof data.detail === "string" && data.detail) || "The bill could not be saved. Try again.";
      return;
    }
    const orders = (data.orders || []).length;
    UI.toast(`Version ${data.version} of ${code} saved, in force from ${UI.date(data.effective_from)}` +
      (orders ? `. Run MRP again for ${plural(orders, "open production order")}` : ""), "success");
    this.trees.delete(code);
    const row = this.rows.find((entry) => this.codeOf(entry) === code) || { parent_item_code: code };
    await this.show(row, box, { edit: true });
  },
};
