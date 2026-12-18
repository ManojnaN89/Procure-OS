const UploadColumns = {
  escape(value) {
    return escapeText(value);
  },

  result(matching, dryRun) {
    if (!matching) return "";
    const automatic = matching.status === "automatic";
    if (!dryRun && !automatic) return "";
    const entries = matching.columns.filter((c) => c.header && (dryRun || c.name !== c.header));
    const list = entries.map((c) => `<li>${this.escape(c.label)} &larr; ${this.escape(c.header)}</li>`).join("");
    return list ? `<details${automatic ? " open" : ""}>
      <summary>${automatic ? "Columns matched automatically" : "Column matching"}</summary>
      <ul class="u-list">${list}</ul>
    </details>` : "";
  },

  confirmation(matching, confirmLabel = "Confirm and load") {
    const rows = matching.columns.map((c) => `<tr>
      <th scope="row">${this.escape(c.label)}${c.required ? " (required)" : ""}</th>
      <td><select aria-label="${this.escape(c.label)}" data-column-match="${this.escape(c.name)}"
        ${c.required ? "required" : ""}>
        <option value="">${c.required ? "Choose a column" : "Not in this file"}</option>
        ${matching.headers.map((h) => `<option value="${this.escape(h)}"${h === c.header ? " selected" : ""}>${this.escape(h)}</option>`).join("")}
      </select></td>
      <td data-match-confidence>${this.escape(c.confidence)}</td>
      <td data-match-sample>${this.escape(Object.hasOwn(matching.samples, c.header) ? matching.samples[c.header] : "")}</td>
    </tr>`).join("");
    return `<section data-upload-columns>
      <p>${this.escape(matching.reason)}</p>
      <div class="table-wrap"><table class="data-table">
        <thead><tr><th>Our column</th><th>File column</th><th>Confidence</th><th>Sample value</th></tr></thead>
        <tbody>${rows}</tbody>
      </table></div>
      ${UI.formActions({
        primary: `<button type="button" class="btn btn-primary" data-confirm-columns>${this.escape(confirmLabel)}</button>`,
        secondary: '<button type="button" class="btn" data-cancel-columns>Cancel</button>',
      })}
      <div class="field-error" data-column-error role="alert"></div>
    </section>`;
  },

  wire(root, matching, confirm, cancel) {
    const section = root?.querySelector("[data-upload-columns]");
    if (!section || !matching) return;
    const selects = [...section.querySelectorAll("[data-column-match]")];
    for (const select of selects) {
      select.addEventListener("change", () => {
        const row = select.closest("tr");
        const proposal = matching.columns.find((c) => c.name === select.dataset.columnMatch);
        row.querySelector("[data-match-confidence]").textContent = !select.value ? "Missing"
          : select.value === proposal.header ? proposal.confidence : "Check";
        row.querySelector("[data-match-sample]").textContent =
          Object.hasOwn(matching.samples, select.value) ? matching.samples[select.value] : "";
      });
    }
    section.querySelector("[data-confirm-columns]").addEventListener("click", () => {
      const error = section.querySelector("[data-column-error]");
      error.textContent = "";
      const missing = selects.find((s) => s.required && !s.value);
      const chosen = selects.filter((s) => s.value);
      const duplicate = chosen.find((s, i) => chosen.slice(0, i).some((other) => other.value === s.value));
      if (missing || duplicate) {
        error.textContent = missing ? "Choose a file column for each required column." : "Use each file column only once.";
        (missing || duplicate).focus();
        return;
      }
      confirm(Object.fromEntries(chosen.map((s) => [s.dataset.columnMatch, s.value])), error);
    });
    section.querySelector("[data-cancel-columns]").addEventListener("click", cancel);
  },

  async send(path, file, { columns, inputs, buttons }) {
    const form = new FormData();
    form.append("file", file);
    if (columns) form.append("columns", JSON.stringify(columns));
    const done = UI.uploadProgress([file], { inputs, buttons });
    try {
      return await API.postForm(path, form);
    } catch {
      return { ok: false, data: { detail: "Could not reach the server. Try again." } };
    } finally {
      done();
    }
  },

  error(data) {
    const detail = data?.detail;
    return (typeof detail === "string" ? detail : detail?.message || detail?.[0]?.msg) || data?.rejected?.[0]?.reason;
  },
};

/**
 * Demand from ERP: the ERP runs its own planning and sends what to buy as files. This screen reads one
 * file at a time (CSV or Excel), checks it before anything is written, shows every row it refused with the reason, and
 * lists what each import brought in. A row sent again with other values is a change: the server applies it and this
 * screen says what it did — requests cut, stock released, or a case for the buyer or the store, which is closed here.
 * The column mapping per kind of file is shown and can be saved as a new version. Every figure is the server's.
 * Four tabs keep the file job first and the import history, mapping and change work one click away.
 */
const DemandView = {
  // What the platform calls our columns, in words a person reads. The kind's own title comes from the API.
  WHAT: {
    qty_up: "Quantity up",
    qty_down: "Quantity down",
    header_qty: "Order quantity changed",
    earlier: "Needed earlier",
    later: "Needed later",
    unit: "Unit changed",
    basis: "Basis changed",
    reference: "Reference changed",
    cancelled: "Cancelled",
  },

  OUTCOMES: {
    reduced: "The order was reduced",
    cancelled: "The order was cancelled",
    kept_for_stock: "The goods were kept for stock",
    expedited: "The supplier was asked to deliver earlier",
    not_possible: "It was not possible",
    returned_to_stock: "What was issued was returned to stock",
    kept_for_production: "It was kept for production",
  },

  kinds: [],
  kind: null,
  imports: [],
  changes: [],
  cases: [], // the cases still open, as the exceptions service lists them for this person
  casesFailed: false,
  importsFailed: false,
  changesFailed: false,
  result: null, // the answer to a check or a load
  pendingFile: null, // the file just checked, kept in the input so it can be loaded without choosing it again
  mappingEdit: false,
  closing: null, // the task of the case whose outcomes are open
  busy: false,
  tab: null, // the tab the person came for, kept through a redraw (chosen on the first load)

  esc(value) {
    return UploadColumns.escape(value);
  },

  mayImport() {
    return this.importAllowed;
  },

  async render(container, params = {}) {
    this.step = "kind";
    this.importId = params.import || "";
    this.caseId = params.case || "";
    this.needId = params.need || "";
    this.changeId = params.change || "";
    this.beforeImport = params.before || "";
    this.busy = false;
    this.mappingEdit = false;
    this.result = null;
    if (this.resultOwner !== Auth.me) {
      this.loadedResult = null;
      this.resultOwner = Auth.me;
    }
    this.pendingFile = null; // a new visit starts with an empty file chooser
    this.importAllowed = false;
    this.tab = ["load", "loaded", "orders", "changes", "need"].includes(params.tab) ? params.tab : null;
    this.needRows = null;
    this.needNames = new Map();
    this.needCursor = 0;
    this.needError = null;
    container.innerHTML = `
      ${this.importId || this.caseId || this.needId || this.changeId ? "" : `<div class="page-header page-header-row">
        <h1>Demand imports</h1>
      </div>`}
      <div id="dmStatus" class="cell-muted u-mb-3" role="status"></div>
      <div id="dmResult" class="u-mb-3"></div>
      <div id="dmBody">${UI.loadingState(5, "Loading the ERP's demand…")}</div>`;
    try {
      await this.loadAll();
    } catch {
      const box = document.getElementById("dmBody");
      if (box) box.innerHTML = UI.errorState({ title: "The ERP's demand could not be shown", text: "Reload the page to try again." });
    }
  },

  async loadAll() {
    const host = document.getElementById("dmBody");
    const search = new URLSearchParams();
    if (this.importId) search.set("import_id", this.importId);
    else if (this.beforeImport) search.set("before_id", this.beforeImport);
    const [kinds, imports, changes, cases] = await Promise.allSettled([
      API.getJSON("/api/demand/kinds"),
      API.getJSON("/api/demand/imports" + (search.size ? `?${search}` : "")),
      API.getJSON("/api/demand/changes"),
      API.getJSON("/api/exceptions?kind=demand"),
    ]);
    if (!host?.isConnected) return;
    // The kinds endpoint uses the same live grant as the upload endpoint; the sign-in profile can be stale.
    this.kindsFailed = kinds.status === "rejected";
    this.importAllowed = kinds.status === "fulfilled" || (kinds.reason?.status !== 403 && Auth.can("demand.import"));
    if (this.kindsFailed && [imports, changes, cases].every((r) => r.status === "rejected")) {
      const box = document.getElementById("dmBody");
      const status = document.getElementById("dmStatus");
      if (status) status.textContent = "";
      const refused = [kinds, imports, changes, cases].map((r) => r.reason).find((e) => e && e.status === 403);
      box.innerHTML = refused
        ? UI.noAccess({ what: "the ERP's demand", error: refused })
        : UI.errorState({
          title: "The ERP's demand could not load",
          text: "Reload the page to try again.",
          action: `<a class="btn btn-sm" href="#/my-work">My work</a>`,
        });
      return;
    }
    this.kinds = !this.kindsFailed && Array.isArray(kinds.value)
      ? kinds.value.filter((kind) => kind.kind !== "goods_receipt" || Auth.can("grn.create")) : [];
    const chosen = this.kind ? this.kinds.find((k) => k.kind === this.kind.kind) : null;
    this.kind = chosen || this.kinds[0] || null;
    this.importsFailed = imports.status === "rejected" ? imports.reason || true : false;
    this.changesFailed = changes.status === "rejected" ? changes.reason || true : false;
    this.casesFailed = cases.status === "rejected" ? cases.reason || true : false;
    this.imports = imports.status === "fulfilled" && Array.isArray(imports.value) ? imports.value : [];
    this.changes = changes.status === "fulfilled" && Array.isArray(changes.value.changes) ? changes.value.changes : [];
    this.cases = cases.status === "fulfilled" && Array.isArray(cases.value.rows) ? cases.value.rows : [];
    const [items, places] = await Promise.all([
      Master.itemNames([...this.imports.flatMap((entry) => (entry.orders || []).map((order) => order.product_code)),
        ...this.changes.map((change) => change.item_code)]),
      this.changes.some((change) => change.location_code) ? Master.placeNames() : null,
    ]);
    if (!host.isConnected) return;
    this.items = items;
    this.places = places || new Map();
    if (!this.tab || (this.tab === "load" && !this.mayImport())) this.tab = this.firstTab();
    this.draw();
  },

  /** The job the person came for: their own open case first, then the file to load, else what was loaded. */
  firstTab() {
    if (this.cases.some((row) => row.mine)) return "changes";
    if (this.mayImport() && this.kind) return "load";
    return "loaded";
  },

  draw() {
    const box = document.getElementById("dmBody");
    if (!box) return;
    this.drawStatus();
    const result = document.getElementById("dmResult");
    result.innerHTML = this.loadedResult ? this.resultCard(this.loadedResult) : "";
    result.querySelector("[data-dismiss-import]")?.addEventListener("click", () => {
      this.loadedResult = null;
      result.innerHTML = "";
      document.querySelector('#dmBody button[aria-selected="true"]')?.focus();
    });
    if (this.changeId) {
      const change = this.changes.find((row) => this.changeKey(row) === this.changeId);
      box.innerHTML = UI.backLink("#/demand?tab=changes", "Changes and cases");
      if (!change) {
        box.innerHTML += UI.recordEmpty("Demand change unavailable.");
        return;
      }
      const record = this.changeRecord(change);
      box.innerHTML += OpsKit.recordHeader(record) + `<div class="doc-layout">
        <div class="doc-main">${UI.card({ title: "Items", body: record.items + record.body })}</div>
        <aside class="doc-side">${UI.card({ title: "History", body: UI.historyTable(record.activity) })}</aside></div>`;
      return;
    }
    if (this.caseId) {
      const row = this.cases.find((entry) => String(entry.case?.task_id) === this.caseId);
      box.innerHTML = UI.backLink("#/demand?tab=changes", "Changes and cases") +
        (row ? this.casePage(row) : UI.recordEmpty("Demand case closed or unavailable."));
      this.wireCase(box);
      return;
    }
    if (this.needId) {
      void this.needPage(box, this.needId);
      return;
    }
    if (this.importId) {
      box.innerHTML = this.importsCard();
      this.wire();
      return;
    }
    const tabs = [
      { key: "load", label: "Load from the ERP", html: this.mayImport() ? (this.kind ? this.loadTab() : this.noKinds()) : "" },
      { key: "loaded", label: "Import history", count: this.imports.length || "", html: this.importsCard() },
      { key: "orders", label: "Open orders", html: this.mayImport() ? DemandOrders.placeholder() : "" },
      { key: "mapping", label: "Column mapping", html: this.kind && this.mayImport() ? this.mappingCard() : "" },
      { key: "need", label: "Need checks", html: Auth.can("request.create", "request.approve", "material.manage", "mrp.run", "rfq.create", "grn.create")
        ? this.needCard() : "" },
      {
        key: "changes",
        label: "Changes and cases",
        count: this.cases.length || "",
        hot: this.cases.length > 0,
        html: this.changesTab(),
      },
    ];
    box.innerHTML = UI.tabs("dmTabs", tabs, this.tab || "load");
    this.wire();
  },

  needCard() {
    if (this.needError) return this.failedBody(this.needError, "need checks", "Need checks could not load");
    if (this.needRows === null) return UI.loadingState(3, "Loading need checks");
    const table = UI.dataTable({
      label: "Need checks", open: true, empty: "No demand lines",
      columns: [{ key: "demand", label: "Demand" }, { key: "qty", label: "Quantity", numeric: true },
        { key: "need_by", label: "Need by" }, { key: "status", label: "Status" }],
      rows: this.needRows.map((line) => ({
        key: line.id, values: { ...line, demand: this.needNames.get(line.item_code) || line.source_ref },
        cells: {
          demand: UI.recordButton(this.needNames.get(line.item_code) || "Demand line", line.source_ref),
          qty: Master.qty(line.qty, line.uom), need_by: line.need_by ? UI.listDate(line.need_by) : "—", status: this.needStatus(line),
        },
      })),
    });
    const more = this.needCursor != null ? '<button type="button" class="btn btn-sm" id="dmMoreNeed">Load more</button>' : "";
    return UI.autopilotNote(this.needMode) + '<div data-demand-needs>' + table + "</div>" + more;
  },

  /** Where a need-checked demand line stands: its own status first (a person's decision ends the flag), then the check. */
  needState(line) {
    const outcome = line.need_why?.outcome;
    if (line.status === "held") return { label: "Held", tone: "waiting", act: true, next: "Review need check" };
    if (line.status === "declined") return { label: "Declined", tone: "rejected", act: false, next: "Closed" };
    if (line.status === "submitted") {
      const label = outcome === "Flag" ? "Confirmed" : "Checked"; // a flagged line only moves on when a person confirms it
      return { label, tone: "approved", act: false, next: "Follow the demand" };
    }
    if (!outcome && line.waiting_reason) return { label: "Waiting", tone: "waiting", act: true, next: "Review need check" };
    if (!outcome) return { label: "Not checked", tone: "draft", act: false, next: "Review need check" };
    return outcome === "Flag"
      ? { label: "Flagged", tone: "waiting", act: true, next: "Review need check" }
      : { label: "Checked", tone: "approved", act: false, next: "Follow the demand" };
  },

  needStatus(line) {
    const state = this.needState(line);
    return state.act ? OpsKit.status(state.label, { act: true, tone: state.tone }) : OpsKit.status(state.label);
  },

  needRecord(line) {
    const name = this.needNames.get(line.item_code);
    const state = this.needState(line);
    return {
      title: name || "Demand line", number: line.source_ref,
      status: OpsKit.headerStatus(state.label, state.tone),
      nextStep: state.next,
      facets: [["Source", this.esc(this.kindTitle(line.source_kind))], ["Need by", line.need_by ? UI.listDate(line.need_by) : "—"]],
      items: UI.facts([["Item", this.esc(name || line.item_code || "—")], ["Asked", Master.qty(line.qty, line.uom)]]),
      insight: (line.waiting_reason ? UI.callout("warning", "Waiting", this.esc(line.waiting_reason)) : "")
        + (line.need_why ? Why.render(line.need_why) : ""),
      activity: [{ title: "Demand recorded", date: line.created_at }],
      href: "#/demand?need=" + encodeURIComponent(line.id),
    };
  },

  async needPage(box, id) {
    const back = UI.backLink("#/demand?tab=need", "Need checks");
    box.innerHTML = back + UI.loadingState(3, "Loading demand line");
    const after = Number(id) - 1;
    if (!Number.isSafeInteger(after) || after < 0) {
      box.innerHTML = back + UI.recordEmpty("Demand line unavailable.");
      return;
    }
    try {
      const page = await API.getJSON(`/api/demand-lines?after_id=${after}&limit=1`);
      const line = page.entries.find((entry) => String(entry.id) === id);
      if (!box.isConnected || this.needId !== id) return;
      if (!line) {
        box.innerHTML = back + UI.recordEmpty("Demand line unavailable.");
        return;
      }
      this.needNames = await Master.itemNames([line.item_code]);
      if (!box.isConnected || this.needId !== id) return;
      const record = this.needRecord(line);
      box.innerHTML = back + OpsKit.recordHeader(record) +
        `<div class="doc-layout"><div class="doc-main">${UI.card({ title: "Items", body: record.items })}</div>
          <aside class="doc-side">${record.insight}${UI.card({ title: "History", body: UI.historyTable(record.activity) })}</aside></div>`;
    } catch (error) {
      if (box.isConnected && this.needId === id) box.innerHTML = back + this.failedBody(error, "the demand line", "Demand line unavailable");
    }
  },

  wireNeeds(root) {
    const table = root.querySelector("[data-demand-needs]");
    if (!table) return;
    UI.bindTable(table, { onOpen: (key, opener) => {
      const line = this.needRows.find((row) => String(row.id) === key);
      if (line) UI.openPreview(table, { id: "need-preview", ...this.needRecord(line) }, { opener });
    } });
    root.querySelector("#dmMoreNeed")?.addEventListener("click", () => this.loadNeedChecks());
  },

  async loadNeedChecks() {
    const panel = document.querySelector('[data-tabs-panel="dmTabs"][data-tab="need"]');
    if (!panel || panel.dataset.loading || this.needCursor == null) return;
    panel.dataset.loading = "true";
    const more = panel.querySelector("#dmMoreNeed");
    if (more) more.disabled = true;
    try {
      const page = await API.getJSON(`/api/demand-lines?after_id=${encodeURIComponent(this.needCursor)}`);
      if (!panel.isConnected) return;
      const names = await Master.itemNames(page.entries.map((line) => line.item_code));
      if (!panel.isConnected) return;
      for (const [code, name] of names) this.needNames.set(code, name);
      this.needRows = [...(this.needRows || []), ...page.entries];
      this.needCursor = page.next_after_id;
      this.needMode = page.autopilot_mode;
    } catch (error) {
      if (!panel.isConnected) return;
      this.needError = error;
    } finally {
      delete panel.dataset.loading;
    }
    panel.innerHTML = this.needCard();
    this.wireNeeds(panel);
  },

  /** One quiet status line: where the page is in Mode B and how much history it could read. */
  drawStatus() {
    const box = document.getElementById("dmStatus");
    if (!box) return;
    const parts = [];
    if (this.importsFailed || this.changesFailed || this.casesFailed) {
      parts.push("some history could not load");
    } else {
      if (this.imports.length) parts.push(plural(this.imports.length, "import"));
      if (this.changes.length) parts.push(plural(this.changes.length, "change"));
      if (this.cases.length) parts.push(plural(this.cases.length, "open case"));
    }
    const last = this.imports[0];
    if (last && !this.importsFailed) {
      parts.push(`last import ${UI.date(last.imported_at)}${this.time(last.imported_at) ? `, ${this.time(last.imported_at)}` : ""}`);
    }
    box.innerHTML = parts.join(" · ");
  },

  loadTab() {
    const steps = [
      ["kind", "Choose kind"],
      ["check", "Upload and check"],
      ...(this.step === "match" ? [["match", "Confirm column matching"]] : []),
      ["load", "Load"],
    ];
    const current = steps.findIndex(([key]) => key === this.step);
    const earlier = this.imports.slice(0, 4);
    const history = this.importsFailed ? UI.recordEmpty("Earlier imports could not load.") : earlier.length ?
      `<ul class="u-list">${earlier.map((entry) => `<li><a href="#/demand?tab=loaded&import=${encodeURIComponent(entry.id)}">${this.esc(Object.keys(entry.files || {}).map((kind) => this.kindTitle(kind)).join(" · ") || this.importSource(entry))} · ${plural(entry.loaded ?? 0, "row")} loaded</a>
        <div class="cell-muted">${this.esc(this.importSource(entry))} · ${UI.dateTime(entry.imported_at)}</div></li>`).join("")}</ul>` :
      UI.recordEmpty("No earlier imports.");
    return `<div class="doc-layout"><div class="doc-main u-stack">
      ${UI.stageStrip({ label: "Import steps", stages: steps.map(([key, name], index) => ({
        name, state: key === this.step ? "current" : (index < current || this.step === "done") ? "done" : "todo",
      })) })}
      ${this.importCard()}
      ${this.resultCard()}
    </div><aside class="doc-side">${UI.card({ title: "Earlier imports", body: history })}</aside></div>`;
  },

  /** No kind of file is set up: say so, instead of waiting on a list that will never come. */
  noKinds() {
    if (this.kindsFailed) {
      return UI.card({
        title: "Load the ERP's file",
        body: UI.emptyState({
          title: "The kinds of file could not load",
          text: "Reload the page to try again.",
          icon: "ti-database-import",
          compact: true,
        }),
      });
    }
    return UI.card({
      title: "Load the ERP's file",
      body: UI.emptyState({
        title: "No kind of ERP file is set up yet",
        text: "This company has no kind of ERP file to load, so there is nothing to load or map here.",
        next: "ask your administrator to set up the ERP connection.",
        icon: "ti-database-import",
        compact: true,
      }),
    });
  },

  /** Cases are work to do; the change log below them is the history of what the ERP changed. */
  changesTab() {
    return `<div class="u-stack">
      ${this.casesCard()}
      ${this.changesCard()}
    </div>`;
  },

  previewOnly() {
    return Nav.inSetup() && this.kind?.kind !== "goods_receipt";
  },

  importCard() {
    if (this.step === "match") return UI.formSection(
      "Confirm column matching",
      `<p>${this.esc(this.pendingFile?.name)}<input type="hidden" id="dmUploadStatusAnchor"></p>`
        + UploadColumns.confirmation(this.result.column_matching, this.previewOnly() ? "Confirm and check" : undefined),
    );
    if (this.step === "done") return UI.formActions({
      primary: '<button type="button" class="btn btn-primary" id="dmStartOver">Import another file</button>',
    });
    const back = '<button type="button" class="btn" id="dmBack">Back</button>';
    const kinds = { production_order: "Production orders", production_order_line: "Component lines",
      mrp_result: "MRP results", erp_pr: "ERP requisitions", sales_order: "Sales orders",
      demand_plan: "Demand plan", joiner_plan: "Joiner plan", goods_receipt: "Goods receipts" };
    const field = this.step === "kind" ? '<div><div data-demand-kind-chips>' +
      UI.filterChips({ label: "Demand file types", items: this.kinds.filter((kind) => kinds[kind.kind])
        .map((kind) => ({ key: kind.kind, label: kinds[kind.kind], active: this.kind.kind === kind.kind })) }) +
      '</div>' + UI.filterSelect({
        label: "File kind", name: "kind", value: this.kind.kind,
        options: this.kinds.map((kind) => [kind.kind, kind.title]),
      }) + '</div>' : this.step === "check"
      ? '<label class="field c3-upload-drop" data-demand-drop><i class="ti ti-upload" aria-hidden="true"></i><strong>Drop a CSV or Excel file, or choose one</strong><input type="file" id="dmFile" accept=".csv,.xlsx"></label>'
      : UI.facts([["File kind", this.esc(this.kind.title)],
        ["File", this.esc(this.pendingFile?.name) + '<input type="hidden" id="dmUploadStatusAnchor">']]);
    const action = {
      kind: '<button type="button" class="btn btn-primary" id="dmContinue">Continue</button>',
      check: '<button type="button" class="btn btn-primary" id="dmCheck">Check file</button>',
      load: this.previewOnly() ? "" : '<button type="button" class="btn btn-primary" id="dmLoad">Load file</button>',
    };
    const template = this.step !== "load" ?
      '<button type="button" class="btn" id="dmTemplate">Download template</button>' : "";
    return UI.formSection({
      kind: "What are you uploading?", check: "Upload and check", load: this.previewOnly() ? "File checked" : "Load file",
    }[this.step], (this.previewOnly() ? '<p class="help">You can check files during setup. Load them during cutover or after go-live.</p>' : "") +
      '<div class="form-grid u-mb-4">' + field + '</div>' + UI.formActions({
      primary: action[this.step], secondary: (this.step === "kind" ? "" : back) + template,
    }) + '<div id="dmErr" class="field-error" role="alert"></div>');
  },

  // ---------- the column mapping ----------

  mappingCard() {
    const k = this.kind;
    const theirs = k.mapping || {};
    const version = k.mapping_version
      ? `Mapping version ${this.esc(k.mapping_version)}, saved for this company.`
      : "No mapping is saved. Column matching runs when you check a file.";
    const kindOptions = this.kinds
      .map((item) => `<option value="${this.esc(item.kind)}"${item.kind === k.kind ? " selected" : ""}>${this.esc(item.title)}</option>`)
      .join("");
    const rows = (k.columns || [])
      .map((column) => {
        const required = (k.required || []).includes(column);
        return `<tr>
          <td>${this.esc(this.fieldLabel(column))}</td>
          <td>${required ? UI.pill("Required", "waiting", { dot: false }) : `<span class="cell-muted">Optional</span>`}</td>
          <td>${theirs[column] ? this.esc(theirs[column]) : `<span class="cell-muted">Same name</span>`}</td>
        </tr>`;
      })
      .join("");
    const form = this.mappingEdit && this.mayImport()
      ? `<div class="form-grid u-mt-4">
          ${(k.columns || [])
            .map(
              (column) => `<label>${this.esc(this.fieldLabel(column))}
                <input data-map="${this.esc(column)}" value="${this.esc(theirs[column] || "")}" placeholder="Same name" autocomplete="off">
              </label>`,
            )
            .join("")}
        </div>
        <p class="help">Blank fields use the default column names.</p>
        <div class="btn-row">
          <button type="button" class="btn" id="dmMapSave">Save the mapping</button>
          <button type="button" class="btn" id="dmMapCancel">Cancel</button>
        </div>
        <div id="dmMapErr" class="field-error u-mt-2" role="alert"></div>`
      : this.mayImport()
        ? `<div class="btn-row u-mt-3">
            <button type="button" class="btn" id="dmMapEdit">Change the mapping</button>
          </div>`
        : "";
    return UI.card({
      title: `How the columns are read: ${this.esc(k.title)}`,
      sub: version,
      body: `<div class="form-grid u-mb-3">
          <label>Kind of file
            <select id="dmMapKind">${kindOptions}</select>
            <span class="help">This is the same kind selected on Load files.</span>
          </label>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Our column</th><th>Needed</th><th>The ERP's column</th></tr></thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
        ${form}`,
    });
  },

  // ---------- the answer to a check or a load ----------

  resultCard(r = this.result) {
    if (!r) return "";
    if (r.column_matching?.status === "confirmation_required") return "";
    if (r.error) return UI.card({ title: "Upload failed · " + this.esc(r.file_name),
      actions: '<button type="button" class="btn btn-sm" data-dismiss-import>Dismiss</button>',
      body: `<p role="alert">${this.esc(r.error)}</p>` });
    const refused = Array.isArray(r.rejected) ? r.rejected : [];
    const warnings = Array.isArray(r.warnings) ? r.warnings : [];
    const changes = Array.isArray(r.changes) ? r.changes : [];
    const stats = UI.kpiRow([
      { label: r.dry_run ? "Will load" : "Loaded", value: r.loaded, tone: "teal" }, { label: "Already loaded", value: r.already_loaded },
      { label: r.dry_run ? "Will change" : "Changed", value: r.changed, tone: "amber" },
      { label: r.dry_run ? "Will leave out" : "Left out", value: refused.length, tone: "rose" },
      ...(r.reversed ? [{ label: "Reversed", value: r.reversed }] : []),
    ], "Import results");
    const warningList = warnings.length
      ? `<div class="u-mt-3">${UI.callout("info", "Warnings", `<ul class="u-list">${warnings.map((w) => `<li>${UI.documentText(w)}</li>`).join("")}</ul>`)}</div>`
      : "";
    // each sales order line, routed by how its product is fulfilled: made, bought or subcontracted
    const routed = Array.isArray(r.routed) ? r.routed : [];
    const routedList = routed.length
      ? `<div class="u-strong u-mt-4 u-mb-2">Sales order lines routed</div>
         <ul class="u-list u-text-sm">
           ${routed.map((x) => `<li>${this.esc(`${x.order_no} ${x.product_code} at ${x.location_code}: ${x.note}`)}</li>`).join("")}
         </ul>`
      : "";
    const changeList = changes.length
      ? `<div class="u-strong u-mt-4 u-mb-2">Changes applied</div>
         <ul class="u-list u-text-sm">
           ${changes.map((c) => `<li>${this.esc(this.changeSentence(c))}</li>`).join("")}
         </ul>`
      : "";
    return UI.card({
      title: `${r.dry_run ? "File checked" : this.loadOutcome(r)} · ${this.esc(r.file_name || "ERP file")}`,
      actions: r.dry_run ? "" : '<button type="button" class="btn btn-sm" data-dismiss-import>Dismiss</button>',
      sub: this.esc(r.mapping_version ? `Column mapping version ${r.mapping_version}` : "Default column mapping"),
      body: UploadColumns.result(r.column_matching, r.dry_run) + stats + this.rowReasons("Rows left out", refused) +
        this.rowReasons("Skipped rows", r.skipped_rows || []) + warningList + routedList + changeList +
        (r.dry_run ? "" : this.documentResult(r.documents, { refused: refused.length, changed: r.changed, loaded: r.loaded })) +
        this.mrpNext(r) +
        UI.pageActions(!r.dry_run && r.documents?.materials?.some((row) => row.stock_check) && Auth.can("material.manage")
          ? '<a class="btn btn-primary" href="#/store-check">Open stock checks</a>' : "",
          refused.length ? '<button type="button" class="btn" data-download-refused>Download left-out rows</button>' : ""),
    });
  },

  mrpNext(r) {
    if (r.dry_run) return "";
    if (r.mrp_queued) {
      return UI.callout("info", "Autopilot queued MRP",
        "Autopilot will plan the imported orders and check stock. Any step that needs a person will appear in Exceptions.");
    }
    if (this.kind?.kind !== "production_order" || !Auth.can("mrp.run") || (typeof Nav !== "undefined" && Nav.company().mrpFromErp)) return "";
    if (r.loaded || r.changed) {
      return UI.callout("info", "Next: plan these orders",
        `MRP works out the parts to make and buy for ${plural(r.loaded + r.changed, "new or changed order")}.
        <div class="u-mt-2"><a class="btn btn-primary" href="#/mrp?run=1">Run MRP for these orders</a></div>`);
    }
    return UI.callout("info", "No new orders",
      `Every order in this file was already loaded, so MRP does not need to run again. <a href="#/mrp">Open MRP</a>`);
  },

  loadOutcome(r) {
    if (r.loaded || r.changed || r.reversed) return "File processed";
    return r.rejected?.length ? "Rows left out" : "No new rows";
  },

  downloadRefused(result) {
    UI.downloadRows("left-out-rows.csv", ["Row", "Reason"], (result?.rejected || []).map((row) => [row.line, row.reason]));
  },

  rowReasons(title, rows) {
    if (!rows.length) return "";
    return `<details class="u-mt-3"${["Rows left out", "Refused rows"].includes(title) ? " open" : ""}>
      <summary>${this.esc(title)} (${rows.length})</summary>${UI.dataTable({
        label: title,
        columns: [{ key: "line", label: "Row", numeric: true, sort: false }, { key: "reason", label: "Reason", sort: false }],
        rows: rows.map((row, key) => ({ key, cells: { line: this.esc(row.line || "—"), reason: this.esc(row.reason) } })),
      })}</details>`;
  },

  resultLink(kind, no) {
    const [label, href] = {
      order: ["Production order", Auth.can("track.view") ? TrackView.href(no) : `#/plan-tracker?plan=${encodeURIComponent(no)}`],
      material: ["Material request", Auth.can("material.manage") ? `#/material-requests/${encodeURIComponent(no)}`
        : Auth.can("track.view") ? TrackView.href(no) : ""],
      request: ["Request", Auth.can("request.view") ? `#/requisitions/${encodeURIComponent(no)}`
        : Auth.can("track.view") ? TrackView.href(no) : ""],
      check: ["Stock check", Auth.can("material.manage") ? `#/store-check/${encodeURIComponent(no)}` : ""],
    }[kind];
    const caption = `${this.esc(label)} ${this.esc(no)}`;
    return UI.documentInfo(no) ? UI.documentNumber(no, { href }) : href ? `<a href="${this.esc(href)}">${caption}</a>` : caption;
  },

  requestProgress(row) {
    if (row.message) return [row.message, row.next_owner && UI.withWho(row.next_owner, { lower: true })].filter(Boolean).join(" ");
    return {
      submitted: row.owner ? `Waiting for approval by ${UI.you(row.owner)}` : "Waiting for approval",
      approved: "Ready for sourcing",
      draft: row.owner ? `Draft ${UI.withWho(row.owner, { lower: true })}` : "Draft",
      returned: row.owner ? `Sent back to ${UI.you(row.owner)}` : "Sent back",
      cancelled: "Cancelled", rejected: "Rejected",
    }[row.status] || "Open in Track for the current stage";
  },

  autopilotProgress(row, enabled) {
    if (row.status === "held") return `Held · ${row.reason || "Review needed"}${row.owner ? ` · ${UI.withWho(row.owner)}` : ""}`;
    if (row.status === "submitted") return row.disposition === "reserve_stock"
      ? "Stock set aside for this demand" : "Passed the need check and sent onward";
    if (row.status === "pending" && enabled === false) return "Autopilot is off. The demand is recorded.";
    return { pending: "Waiting for its need check", advancing: "Need check in progress", cancelled: "Cancelled", closed: "Closed" }[row.status]
      || "Recorded";
  },

  documentResult(documents, counts = {}) {
    const { production_orders: orders = [], materials = [], requests = [], autopilot = [] } = documents || {};
    const links = [
      ...orders.map((no) => this.resultLink("order", no)),
      ...materials.map((row) => this.resultLink("material", row.mr_no) +
        (row.stock_check ? ` · Waiting for ${this.resultLink("check", row.stock_check)} to be confirmed` : "")),
      ...requests.map((row) => this.resultLink("request", row.no) +
        ` · ${this.esc(this.requestProgress(row))}${row.source_ref ? ` · From ${UI.documentText(row.source_ref)}` : ""}`),
    ];
    const held = autopilot.find((row) => row.status === "held");
    const check = materials.find((row) => row.stock_check);
    const waiting = requests.find((row) => row.status === "submitted" || row.status === "draft" || row.status === "returned");
    const next = held ? `Review the automated hold${held.owner ? ` with ${this.esc(held.owner)}` : ""}.
      <a href="#/exceptions?mine=false">Open exceptions</a>`
      : check ? `Stores confirms ${this.resultLink("check", check.stock_check)}.`
      : waiting ? `${this.resultLink("request", waiting.no)} · ${this.esc(this.requestProgress(waiting))}.`
      : requests.some((row) => row.status === "approved") ? "Purchasing takes approved requests into sourcing."
      : orders.length > 0 && !materials.length ? "Planning reviews the production orders and runs MRP when components are needed."
      : counts.refused ? "Correct the rows left out and upload them again."
      : "Open Import history to review this load.";
    return `<div class="u-stack u-mt-3">
      ${UI.formSection("Documents", links.length ? `<ul class="u-list">${links.map((link) => `<li>${link}</li>`).join("")}</ul>` : '<p class="cell-muted">No linked documents.</p>')}
      ${UI.formSection("Autopilot", autopilot.length
        ? `<ul class="u-list">${autopilot.map((row) => `<li>${UI.documentText(row.source_ref)} · ${UI.documentText(this.autopilotProgress(row, documents.autopilot_enabled))}</li>`).join("")}</ul>`
        : '<p class="cell-muted">No Autopilot decision recorded for this load.</p>')}
      ${UI.callout("info", "Next step", next + (counts.refused && (held || check || waiting) ? " Correct and reload any rows left out." : ""))}
    </div>`;
  },

  /** A read that failed: a refusal says so with its reason, any other failure says to reload. */
  failedBody(error, what, title) {
    if (error && error.status === 403) return UI.noAccess({ what, error });
    return UI.errorState({ title, text: error && error.detail ? error.detail : "Reload the page to try again." });
  },

  // ---------- the cases a change left ----------

  casesCard() {
    if (this.casesFailed) return UI.card({ title: "Open cases",
      body: this.failedBody(this.casesFailed, "the open cases", "Open cases could not load") });
    return '<div data-demand-cases>' + UI.dataTable({
      label: "Open demand cases", open: true, empty: "No open cases",
      columns: [{ key: "reason", label: "Case" }, { key: "owner", label: "Owner" },
        { key: "since", label: "Open since" }, { key: "next_step", label: "Next step" }, { key: "actions", label: "Action", sort: false }],
      rows: this.cases.map((row, index) => ({
        key: index, values: row, cells: {
          reason: UI.recordButton(UI.displayText(row.reason || "Demand change", { wholeMoney: true })),
          owner: UI.tableText(row.owner || "—"), since: row.since ? UI.listDate(OpsKit.day(row.since)) : "—", next_step: UI.tableText(row.next_step || "—"),
          actions: row.mine && row.case?.outcomes?.length ? '<button type="button" class="btn btn-sm" data-row-open>Close case</button>' : "",
        },
      })),
    }) + '</div>';
  },

  caseRecord(row) {
    const task = row.case?.task_id;
    return {
      title: "Demand case", number: row.doc_no, status: OpsKit.headerStatus("Needs a decision", "waiting"),
      owner: row.owner, nextStep: UI.displayText(row.next_step),
      amount: row.amount == null ? "" : Master.money(row.amount, true),
      facets: [["Open since", row.since ? UI.listDate(OpsKit.day(row.since)) : "—"]],
      items: UI.facts([["Change", UI.documentText(UI.displayText(row.reason || "Demand change"))]]),
      activity: [{ title: "Case opened", date: row.since }],
      href: task == null ? "" : "#/demand?case=" + encodeURIComponent(task),
    };
  },

  caseFields(row) {
    if (!row.mine || !row.case?.outcomes?.length) return "";
    const outcomes = row.case.outcomes;
    const noteNeeded = row.case.note_needed || [];
    return `<div class="form-grid">
      <label class="field">Outcome<select id="dmOutcome">${outcomes.map((key) =>
        `<option value="${this.esc(key)}">${this.esc(this.OUTCOMES[key] || this.word(key))}</option>`).join("")}</select></label>
      <label class="field">Decision reason<input id="dmCaseNote" autocomplete="off"></label>
    </div>${noteNeeded.length ? '<p class="help">Reason required for ' +
      this.esc(noteNeeded.map((key) => this.OUTCOMES[key] || this.word(key)).join(", ")) + '.</p>' : ""}
    <div id="dmCaseErr" class="field-error" role="alert"></div>`;
  },

  caseButton(row) {
    return row.mine && row.case?.outcomes?.length ?
      `<button type="button" class="btn btn-primary" id="dmCaseSave" data-task="${this.esc(row.case.task_id)}">Close case</button>` : "";
  },

  casePage(row) {
    const record = this.caseRecord(row);
    return OpsKit.recordHeader({ ...record, actions: this.caseButton(row) }) +
      `<div class="doc-layout"><div class="doc-main">${UI.card({ title: "Change", body: record.items + this.caseFields(row) })}</div>
        <aside class="doc-side">${UI.card({ title: "History", body: UI.historyTable(record.activity) })}</aside></div>`;
  },

  wireCase(root) {
    const save = root.querySelector("#dmCaseSave");
    if (save) save.onclick = () => this.closeCase(save.dataset.task);
  },

  // ---------- what the ERP changed ----------

  changesCard() {
    if (this.changesFailed) {
      return UI.card({ title: "Demand changes", body: this.failedBody(this.changesFailed, "what the ERP changed", "The changes could not load") });
    }
    const changes = this.changes;
    return '<div data-demand-changes>' + UI.dataTable({
      label: "Demand changes", open: true, empty: "No demand changes",
      columns: [
        { key: "when", label: "Date", width: 106 }, { key: "document", label: "Document", width: 180 },
        { key: "item", label: "Item" }, { key: "change", label: "Change", width: 190 },
        { key: "effects", label: "Effects", width: 110 },
      ],
      rows: changes.map((change, index) => {
        const item = this.itemName(change.item_code);
        const words = (change.what || []).map((key) => this.WHAT[key] || this.word(key)).join(" · ");
        const effects = this.effectList(change);
        return {
          key: index, values: { when: change.applied_at, document: change.doc_no, item, change: words, effects: effects.length },
          cells: {
            when: UI.listDate(OpsKit.day(change.applied_at)),
            document: UI.recordButton(change.doc_no || "Open change"),
            item: UI.tableText(item) + (change.item_code ? UI.tableText(change.item_code, "doc-no cell-muted") : ""),
            change: UI.tableText(words || "Changed"),
            effects: UI.tableText(effects.length ? plural(effects.length, "effect") : "—"),
          },
        };
      }),
    }) + '</div>';
  },

  itemName(code) {
    return this.items?.get(code) || (code ? "Item" : "—");
  },

  changeKey(change) {
    return String(change.id ?? [change.doc_no, change.line_key, change.applied_at].join("|"));
  },

  changeRecord(change) {
    return {
      title: this.kindTitle(change.kind), number: change.doc_no, status: OpsKit.headerStatus("Applied", "approved"),
      facets: [["Changed", UI.listDate(OpsKit.day(change.applied_at))], ["Item", this.esc(this.itemName(change.item_code))],
        ["Location", this.esc(change.location_name || this.places.get(change.location_code) || "—")]],
      items: this.changeWords(change) + this.lineRef(change),
      body: UI.formSection("Effects", this.changeEffects(change)),
      activity: [{ title: "Change applied", date: change.applied_at }],
      href: "#/demand?change=" + encodeURIComponent(this.changeKey(change)),
    };
  },

  previewChange(root, change, opener) {
    UI.openPreview(root, { id: "demand-change", ...this.changeRecord(change) }, { opener });
  },

  changeWords(change) {
    const what = Array.isArray(change.what) ? change.what : [];
    const pills = what.length
      ? what.map((w) => {
          const tone = w === "cancelled" ? "blocked" : w === "qty_up" ? "info" : w === "later" ? "muted" : "waiting";
          return UI.pill(this.WHAT[w] || this.word(w), tone, { dot: false });
        }).join(" ")
      : `<span class="cell-muted">—</span>`;
    const before = change.before || {};
    const after = change.after || {};
    const keys = ["qty", "need_by", "unit", "basis", "customer", "period", "status"];
    const moved = keys
      .filter((key) => before[key] !== undefined && after[key] !== undefined && String(before[key]) !== String(after[key]))
      .map((key) => `${this.fieldLabel(key)}: ${this.fieldValue(key, before[key])} → ${this.fieldValue(key, after[key])}`);
    return `${pills}${moved.length ? `<div class="cell-muted u-text-xs">${moved.map((m) => this.esc(m)).join("<br>")}</div>` : ""}`;
  },

  effectList(change) {
    const lines = [];
    Object.entries(change.released || {}).forEach(([item, qty]) => lines.push(`Stock released · ${Master.qty(qty)} ${this.esc(this.itemName(item))}`));
    (change.requests_cut || []).forEach((cut) => lines.push(
      `<a class="doc-no" href="#/requisitions/${encodeURIComponent(cut.request_no)}">${this.esc(cut.request_no)}</a> line ${this.esc(this.text(cut.line_no))}: ${this.esc(formatQty(cut.qty_before))} → ${this.esc(formatQty(cut.qty_after))}`,
    ));
    (change.requests_cancelled || []).forEach((no) => lines.push(
      `<a class="doc-no" href="#/requisitions/${encodeURIComponent(no)}">${this.esc(no)}</a> cancelled`,
    ));
    (change.need_by_moved || []).forEach((moved) => lines.push(
      `<a class="doc-no" href="#/requisitions/${encodeURIComponent(moved.request_no)}">${this.esc(moved.request_no)}</a> line ${this.esc(this.text(moved.line_no))}: needed ${UI.date(moved.from)} → ${UI.date(moved.to)}`,
    ));
    if (change.store_check) lines.push("Stock check rerun");
    (change.cases || []).forEach((c) => lines.push(
      `Case · ${c.owner_kind === "store" ? `<span data-label="store">store</span>` : "buyer"}${c.assignee ? `: ${this.esc(c.assignee)}` : ""}${c.due_at ? `, due ${UI.date(c.due_at)}` : ""}`,
    ));
    return lines;
  },

  changeEffects(change) {
    const lines = this.effectList(change);
    return lines.length ? `<ul class="u-list">${lines.map((line) => `<li>${line}</li>`).join("")}</ul>` : "No effects";
  },

  // A change as one sentence, for the answer under the file that made it.
  changeSentence(change) {
    const head = `${change.doc_no || "Row"}${change.item_code ? " · " + this.itemName(change.item_code) : ""}`;
    const what = (Array.isArray(change.what) ? change.what : []).map((w) => (this.WHAT[w] || this.word(w)).toLowerCase());
    const effects = [];
    Object.entries(change.released || {}).forEach(([item, qty]) => effects.push(`Released ${formatQty(qty)} ${this.itemName(item)}`));
    (change.requests_cut || []).forEach((cut) => effects.push(`${cut.request_no} line ${cut.line_no}: ${formatQty(cut.qty_before)} → ${formatQty(cut.qty_after)}`));
    (change.requests_cancelled || []).forEach((no) => effects.push(`${no} cancelled`));
    (change.need_by_moved || []).forEach((moved) => effects.push(`${moved.request_no} now needed ${UI.date(moved.to)}`));
    (change.cases || []).forEach((c) => effects.push(`a case was raised for the ${c.owner_kind === "store" ? "store" : "buyer"}${c.assignee ? ` (${c.assignee})` : ""}`));
    if (change.store_check) effects.push("the store check ran again");
    const tail = effects.length ? `; ${effects.join("; ")}` : "";
    return `${head}: ${what.length ? what.join(", ") : "changed"}${tail}`;
  },

  // ---------- the imports so far ----------

  importsCard() {
    if (this.importsFailed) return this.failedBody(this.importsFailed, "import history", "Import history could not load");
    const selected = this.importId && this.imports.find((entry) => String(entry.id) === this.importId);
    const back = this.importId || this.beforeImport ? UI.backLink("#/demand?tab=loaded", "Latest imports") : "";
    if (selected) return back + OpsKit.recordHeader(this.importHeader(selected)) + `<div class="doc-layout">
      <div class="doc-main">${this.importDetail(selected)}</div>
      <aside class="doc-side">${UI.card({ title: "History", body: UI.historyTable(this.importActivity(selected)) })}</aside></div>`;
    if (this.importId) return back + UI.recordEmpty("Import unavailable.");
    const older = this.imports.length === 50
      ? `<a class="btn btn-sm" href="#/demand?tab=loaded&before=${encodeURIComponent(this.imports.at(-1).id)}">Older imports</a>` : "";
    return back + '<div data-demand-imports>' + UI.dataTable({
      label: "Import history", open: true, empty: "No imports",
      columns: [
        { key: "source", label: "Source" }, { key: "when", label: "Imported", width: 110 },
        { key: "by", label: "Imported by", width: 180 }, { key: "loaded", label: "Loaded", width: 80, numeric: true },
        { key: "changed", label: "Changed", width: 84, numeric: true },
        { key: "skipped", label: "Skipped", width: 84, numeric: true },
        { key: "rejected", label: "Left out", width: 82, numeric: true },
        { key: "orders", label: "Orders", width: 80, numeric: true },
      ],
      rows: this.imports.map((entry) => {
        const source = this.importSource(entry);
        const by = this.importActor(entry);
        const orders = entry.orders?.length || 0;
        return {
          key: entry.id, values: { ...entry, source, by, orders, skipped: entry.already_loaded, when: entry.imported_at },
          cells: {
            source: UI.recordButton(source), when: UI.listDate(OpsKit.day(entry.imported_at)), by: UI.tableText(by),
            loaded: Master.qty(entry.loaded || 0), changed: Master.qty(entry.changed || 0), skipped: Master.qty(entry.already_loaded || 0),
            rejected: Master.qty(entry.rejected || 0), orders: Master.qty(orders),
          },
        };
      }),
    }) + '</div>' + older;
  },

  importSource(entry) {
    const raw = String(entry.source || "");
    if (/^Automatic replenishment\b/i.test(raw)) return "Automatic replenishment";
    const request = /^Request from .+? by (\w+) on /i.exec(raw);
    if (request) return "Request " + (request[1].toLowerCase() === "form" ? "form" : "via " + this.word(request[1]).toLowerCase());
    return raw || "ERP file";
  },

  importActor(entry) {
    const request = /^Request from (.+?) by \w+ on /i.exec(String(entry.source || ""));
    return entry.imported_by_name || request?.[1] || this.actor(entry.imported_by);
  },

  importHeader(entry) {
    return { title: this.importSource(entry), number: "Import " + entry.id,
      status: OpsKit.headerStatus(entry.rejected ? "Loaded, rows left out" : "Loaded", entry.rejected ? "waiting" : "approved"),
      owner: this.importActor(entry), nextStep: entry.rejected ? "Review the rows left out" : "Review created documents",
      facets: [["Imported", UI.listDate(OpsKit.day(entry.imported_at))]] };
  },

  importActivity(entry) {
    return [{ title: "File processed", date: entry.imported_at, detail: this.importActor(entry) }];
  },

  importDetail(entry) {
    const kinds = Object.entries(entry.files || {}).map(([kind, counts]) => {
      const figures = typeof counts === "number" ? { loaded: counts } : (counts || {});
      return [this.kindTitle(kind), [
        Master.qty(figures.loaded || 0) + " loaded",
        figures.changed ? Master.qty(figures.changed) + " changed" : "",
        figures.rejected ? Master.qty(figures.rejected) + " left out" : "",
      ].filter(Boolean).join(" · ")];
    });
    const orders = (entry.orders || []).map((order) => {
      const item = Master.name(order.product_name || this.items?.get(order.product_code), order.product_code, "Production order");
      const link = Auth.can("track.view") ? TrackView.link(order.order_no) : "";
      return UI.card({ title: this.esc(item), sub: this.esc(order.order_no), actions: link, body: UI.facts([
        ["Quantity", Master.qty(order.qty, order.uom)], ["Need by", UI.date(order.need_by)],
        ["Component lines", Master.qty(order.lines)], ["Status", this.esc(this.word(order.status))],
      ]) });
    });
    const skipped = Object.values(entry.files || {}).flatMap((result) => result?.skipped_rows || []);
    const refused = Object.values(entry.files || {}).flatMap((result) => result?.rejected_rows || []);
    return UI.formSection("Rows", UI.facts([
      ["Loaded", Master.qty(entry.loaded || 0)], ["Changed", Master.qty(entry.changed || 0)],
      ["Rows left out", Master.qty(entry.rejected || 0)],
      ["Rows skipped", Master.qty(entry.already_loaded || 0) + (entry.already_loaded ? " · Already loaded and unchanged" : "")],
      ...kinds,
    ])) + this.rowReasons("Rows left out", refused) + this.rowReasons("Skipped rows", skipped) +
      (entry.rejected && !refused.length ? '<p class="cell-muted">The rows left out by this earlier import were not kept.</p>' : "") +
      (orders.length ? UI.formSection("Production orders", orders.join("")) : "") +
      `<div data-import-result="${this.esc(entry.id)}">${UI.skeletonRows(2, "Loading documents and routing")}</div>`;
  },

  previewImport(root, entry, opener) {
    const panel = UI.openPreview(root, {
      id: "demand-import-preview", ...this.importHeader(entry),
      href: "#/demand?tab=loaded&import=" + encodeURIComponent(entry.id),
      items: this.importDetail(entry), activity: this.importActivity(entry),
    }, { opener });
    void this.loadImportResult(panel.querySelector("[data-import-result]"), entry);
  },

  async loadImportResult(host, entry) {
    try {
      const data = await API.getJSON(`/api/demand/imports/${encodeURIComponent(entry.id)}`);
      if (host.isConnected) host.innerHTML = this.documentResult(data, { refused: entry.rejected });
    } catch (error) {
      if (host.isConnected) host.innerHTML = this.failedBody(error, "import results", "Documents and routing unavailable");
    }
  },

  // ---------- actions ----------

  async upload(dryRun, columns = null, columnError = null) {
    if (this.busy) return;
    const err = columnError || document.getElementById("dmErr");
    const input = document.getElementById("dmFile");
    const file = dryRun && !columns ? input?.files?.[0] : this.pendingFile;
    const kind = this.kind?.kind;
    if (err) err.textContent = "";
    if (!file) {
      if (err) err.textContent = "Choose the ERP's file first.";
      return;
    }
    if (!kind) return;
    const host = document.getElementById("dmBody");
    this.busy = true;
    const buttons = [...host.querySelectorAll("#dmCheck, #dmLoad, [data-confirm-columns], [data-cancel-columns]")];
    // The load step has a file summary in place of the picker. Anchor progress beside its filename.
    const inputs = [input || document.getElementById("dmUploadStatusAnchor")];
    const endpoint = kind === "goods_receipt" ? "/api/demand/receipts" : `/api/demand/import/${encodeURIComponent(kind)}`;
    let result;
    try {
      result = await UploadColumns.send(dryRun ? `${endpoint}?dry_run=true` : endpoint, file, { columns, inputs, buttons });
    } finally {
      if (host?.isConnected) this.busy = false;
    }
    if (!host?.isConnected || this.kind?.kind !== kind) return;
    const { ok, data: body } = result;
    if (ok && body.column_matching?.status === "confirmation_required") {
      this.result = body;
      this.pendingFile = file;
      this.step = "match";
      this.draw();
      document.querySelector("#dmBody [data-column-match]")?.focus();
      return;
    }
    const allRefused = body?.rejected?.length && !(body.loaded || body.changed || body.already_loaded || body.reversed);
    if (!ok || (dryRun && allRefused)) {
      const message = UploadColumns.error(body) || "The file could not be uploaded. Check the file kind and try again.";
      if (err) err.textContent = message;
      if (columnError) return;
      if (!dryRun) UI.toast(`${file.name} · ${message}`, "error");
      if (!ok) {
        this.loadedResult = { error: message, file_name: file.name };
        this.draw();
        const field = document.getElementById("dmErr");
        if (field) field.textContent = message;
      }
      if (dryRun && allRefused) {
        this.result = body;
        this.draw();
        document.getElementById("dmErr").textContent = "Every row was left out. Review the reasons and choose a corrected file.";
      }
      return;
    }
    this.result = dryRun ? body : null;
    if (!dryRun) {
      this.loadedResult = body;
      const refused = body.rejected?.length || 0;
      const figures = [`${body.loaded || 0} loaded`, `${body.already_loaded || 0} skipped`, `${refused} left out`];
      if (body.changed) figures.splice(1, 0, `${body.changed} updated`);
      if (body.reversed) figures.splice(1, 0, `${body.reversed} reversed`);
      const documents = body.documents || {};
      const held = documents.autopilot?.find((row) => row.status === "held");
      const request = documents.requests?.find((row) => row.status === "submitted") || documents.requests?.[0];
      const check = documents.materials?.find((row) => row.stock_check);
      const outcome = held ? this.autopilotProgress(held)
        : request ? `${request.no} · ${this.requestProgress(request)}`
        : check ? `${check.stock_check} waiting for Stores`
        : documents.production_orders?.length ? "Production orders ready for Planning" : "";
      const href = body.import_id ? `#/demand?tab=loaded&import=${encodeURIComponent(body.import_id)}` : "";
      UI.toast([this.loadOutcome(body), file.name, figures.join(", "), outcome].filter(Boolean).join(" · "),
        refused && !(body.loaded || body.changed || body.reversed) ? "error" : "success", href || undefined);
    }
    this.step = dryRun ? "load" : "done";
    this.pendingFile = dryRun ? file : null; // a checked file can be loaded without choosing it again
    this.draw();
    if (!dryRun) await this.loadAll();
  },

  async downloadTemplate() {
    const kind = this.kind?.kind;
    if (!kind) return;
    const button = document.getElementById("dmTemplate");
    const err = document.getElementById("dmErr");
    if (err) err.textContent = "";
    if (button) button.disabled = true;
    let blob = null;
    try {
      const res = await Auth.fetch(`${API.base}/api/demand/templates/${encodeURIComponent(kind)}`);
      if (res.ok) blob = await res.blob();
    } catch {
      blob = null;
    } finally {
      if (button) button.disabled = false;
    }
    if (!blob) {
      if (err) err.textContent = "The template could not be downloaded.";
      return;
    }
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `${kind}.csv`;
    link.click();
    URL.revokeObjectURL(link.href);
  },

  async saveMapping() {
    const err = document.getElementById("dmMapErr");
    if (err) err.textContent = "";
    const columns = {};
    document.querySelectorAll("#dmBody [data-map]").forEach((input) => {
      const value = input.value.trim();
      if (value) columns[input.dataset.map] = value;
    });
    const save = document.getElementById("dmMapSave");
    if (save) save.disabled = true;
    const res = await API.putJSON(`/api/demand/mappings/${encodeURIComponent(this.kind.kind)}`, { columns }).catch(() => ({
      ok: false,
      data: { detail: "The screen could not reach the server just now." },
    }));
    if (save) save.disabled = false;
    if (!res.ok) {
      if (err) err.textContent = OpsKit.errorText(res.data, "The mapping was not saved.");
      return;
    }
    const made = (res.data || {}).version;
    try {
      this.kinds = await API.getJSON("/api/demand/kinds");
      this.kind = this.kinds.find((k) => k.kind === this.kind.kind) || this.kind;
    } catch {
      this.kind = { ...this.kind, mapping_version: made };
    }
    this.mappingEdit = false;
    this.draw();
    UI.actionToast({ outcome: `Mapping version ${made} saved`, next: { message: "The next upload uses this mapping" },
      href: "#/demand?tab=load" });
  },

  async closeCase(task) {
    const host = document.getElementById("dmBody");
    const err = document.getElementById("dmCaseErr");
    const outcome = document.getElementById("dmOutcome")?.value;
    const note = document.getElementById("dmCaseNote")?.value.trim() || "";
    if (err) err.textContent = "";
    if (!outcome) return;
    const save = document.getElementById("dmCaseSave");
    if (save) {
      save.disabled = true;
      save.setAttribute("aria-busy", "true");
    }
    const res = await API.postJSON(`/api/demand/cases/${encodeURIComponent(task)}/close`, { outcome, note }).catch(() => ({
      ok: false,
      data: { detail: "The screen could not reach the server just now." },
    }));
    if (save) {
      save.disabled = false;
      save.removeAttribute("aria-busy");
    }
    if (!res.ok) {
      if (err) err.textContent = OpsKit.errorText(res.data, "The case was not closed.");
      return;
    }
    UI.actionToast({ outcome: "Demand case closed", next: { message: "Demand Imports updated" }, href: "#/demand?tab=changes" });
    const panel = save?.closest("dialog");
    if (panel) UI.moveToasts(panel);
    // the case is off the open list, and the change it came from stays in the history
    const [cases, changes] = await Promise.allSettled([
      API.getJSON("/api/exceptions?kind=demand"),
      API.getJSON("/api/demand/changes"),
    ]);
    if (!host?.isConnected) return;
    this.casesFailed = cases.status === "rejected" ? cases.reason || true : false;
    this.changesFailed = changes.status === "rejected" ? changes.reason || true : false;
    if (cases.status === "fulfilled" && Array.isArray(cases.value.rows)) this.cases = cases.value.rows;
    if (changes.status === "fulfilled" && Array.isArray(changes.value.changes)) this.changes = changes.value.changes;
    this.draw();
  },

  // ---------- wiring ----------

  wire() {
    document.getElementById("dmBody")?.querySelector("[data-download-refused]")?.addEventListener("click", () => this.downloadRefused(this.result));
    document.getElementById("dmResult")?.querySelector("[data-download-refused]")?.addEventListener("click", () => this.downloadRefused(this.loadedResult));
    const result = document.querySelector("#dmBody [data-import-result]");
    if (result) {
      const entry = this.imports.find((row) => String(row.id) === result.dataset.importResult);
      if (entry) void this.loadImportResult(result, entry);
    }
    const imports = document.querySelector("[data-demand-imports]");
    if (imports) UI.bindTable(imports, { onOpen: (key, opener) =>
      this.previewImport(imports, this.imports.find((entry) => String(entry.id) === key), opener) });
    DemandOrders.mount(document.querySelector("#dmBody [data-dm-orders]"));
    const changes = document.querySelector("[data-demand-changes]");
    if (changes) UI.bindTable(changes, { onOpen: (key, opener) => this.previewChange(changes, this.changes[Number(key)], opener) });
    document.querySelectorAll('button[data-tabs="dmTabs"]').forEach((button) => {
      button.addEventListener("click", () => {
        this.tab = button.dataset.tab;
        if (this.tab === "need" && this.needRows === null && !this.needError) this.loadNeedChecks();
      });
      if (button.dataset.tab === "need") button.addEventListener("focus", () => {
        if (this.needRows === null && !this.needError) this.loadNeedChecks();
      });
    });
    this.wireNeeds(document.getElementById("dmBody"));
    if (this.tab === "need" && this.needRows === null && !this.needError) void this.loadNeedChecks();
    const select = document.querySelector('#dmBody select[name="kind"]');
    if (select) select.addEventListener("change", () => {
      this.kind = this.kinds.find((kind) => kind.kind === select.value) || this.kind;
      this.pendingFile = null;
      this.result = null;
      this.mappingEdit = false;
      document.querySelectorAll("[data-demand-kind-chips] [data-filter-key]").forEach((chip) => {
        const active = chip.dataset.filterKey === select.value;
        chip.setAttribute("aria-pressed", String(active));
        chip.classList.toggle("active", active);
      });
    });
    const chips = document.querySelector("[data-demand-kind-chips]");
    if (chips && select) UI.bindFilterChips(chips, (key) => {
      select.value = key;
      select.dispatchEvent(new Event("change"));
    });
    const go = (step) => { this.step = step; this.draw(); };
    document.getElementById("dmContinue")?.addEventListener("click", () => go("check"));
    document.getElementById("dmBack")?.addEventListener("click", () => {
      if (!this.busy) go(this.step === "load" ? "check" : "kind");
    });
    document.getElementById("dmStartOver")?.addEventListener("click", () => {
      this.result = null;
      this.pendingFile = null;
      go("kind");
    });
    const mapKind = document.getElementById("dmMapKind");
    if (mapKind) {
      mapKind.addEventListener("change", () => {
        this.kind = this.kinds.find((k) => k.kind === mapKind.value) || this.kind;
        this.pendingFile = null;
        this.result = null;
        this.step = "kind";
        this.mappingEdit = false;
        this.draw();
      });
    }
    const template = document.getElementById("dmTemplate");
    if (template) template.addEventListener("click", () => this.downloadTemplate());
    const drop = document.querySelector("[data-demand-drop]");
    if (drop) {
      drop.ondragover = (event) => {
        event.preventDefault();
        if (!this.busy) drop.classList.add("is-dragging");
      };
      drop.ondragleave = () => drop.classList.remove("is-dragging");
      drop.ondrop = (event) => {
        event.preventDefault();
        drop.classList.remove("is-dragging");
        if (this.busy) return;
        const files = event.dataTransfer.files;
        const error = document.getElementById("dmErr");
        if (files.length !== 1 || !/\.(csv|xlsx)$/i.test(files[0].name)) {
          error.textContent = "Choose one CSV or Excel file.";
          return;
        }
        error.textContent = "";
        drop.querySelector("input").files = files;
      };
    }
    const check = document.getElementById("dmCheck");
    if (check) check.addEventListener("click", () => this.upload(true));
    const load = document.getElementById("dmLoad");
    if (load) load.addEventListener("click", () => this.upload(false));
    UploadColumns.wire(document.getElementById("dmBody"), this.result?.column_matching,
      (columns, error) => this.upload(this.previewOnly(), columns, error), () => {
        if (this.busy) return;
        this.result = null;
        this.pendingFile = null;
        go("check");
        document.getElementById("dmFile")?.focus();
      });
    const edit = document.getElementById("dmMapEdit");
    if (edit) edit.addEventListener("click", () => {
      this.mappingEdit = true;
      this.draw();
      const first = document.querySelector("#dmBody [data-map]");
      if (first) first.focus();
    });
    const cancel = document.getElementById("dmMapCancel");
    if (cancel) cancel.addEventListener("click", () => {
      this.mappingEdit = false;
      this.draw();
    });
    const save = document.getElementById("dmMapSave");
    if (save) save.addEventListener("click", () => this.saveMapping());

    const cases = document.querySelector("[data-demand-cases]");
    if (cases) UI.bindTable(cases, { onOpen: (key, opener) => {
      const row = this.cases[Number(key)];
      const panel = UI.openPreview(cases, { id: "demand-case", ...this.caseRecord(row),
        body: this.caseFields(row), footer: this.caseButton(row) }, { opener });
      this.wireCase(panel);
    } });

    // a file just checked stays chosen, so Load reads the same one without a second trip to the file picker
    const input = document.getElementById("dmFile");
    if (input && this.pendingFile) {
      try {
        const held = new DataTransfer();
        held.items.add(this.pendingFile);
        input.files = held.files;
      } catch {
        this.pendingFile = null; // the browser will not take it back; the person chooses the file again
      }
    }
  },

  // ---------- words and small helpers ----------

  kindTitle(kind) {
    const found = this.kinds.find((k) => k.kind === kind);
    if (found) return found.title;
    return this.word(kind);
  },

  fieldLabel(key) {
    return { qty: "Quantity", need_by: "Needed by", unit: "Unit", basis: "Basis", customer: "Customer", period: "Period", status: "Status" }[key] || this.word(key);
  },

  /** A line's own reference, shown only when it is not the item code the Item column already holds. */
  lineRef(change) {
    const key = change.line_key === null || change.line_key === undefined ? "" : String(change.line_key);
    if (!key || key === String(change.item_code || "")) return "";
    return `<div class="cell-muted u-text-xs">line ${this.esc(key)}</div>`;
  },

  /** Who ran an import, as the API records it: a person who was signed in, or the platform's own command. */
  actor(identity) {
    const raw = String(identity || "");
    if (raw.startsWith("service:")) return "System";
    if (raw.startsWith("agent:")) return "Assistant";
    if (raw.startsWith("user:")) return UI.person(raw.slice(5), "", "User");
    return UI.person(raw, "", raw ? "User" : "—");
  },

  fieldValue(key, value) {
    if (value === null || value === undefined || value === "") return "—";
    if (key === "qty") return formatQty(value);
    if (key === "need_by") return UI.date(value);
    if (key === "unit") return UI.unit(value);
    return String(value);
  },

  text(value) {
    return value === null || value === undefined || value === "" ? "—" : String(value);
  },

  word(value) {
    const words = String(value ?? "").replace(/_/g, " ").trim();
    return words ? words.charAt(0).toUpperCase() + words.slice(1) : "—";
  },

  time(iso) {
    if (!iso) return "";
    const at = new Date(iso);
    if (Number.isNaN(at.getTime())) return "";
    return at.toLocaleTimeString(AppConfig.currencyLocale, { hour: "2-digit", minute: "2-digit" });
  },
};

/**
 * Open orders: the open production orders and sales order lines, each with Change and Cancel where they may be changed
 * here (GET /api/demand/orders). A change goes through the same path as a re-sent file (PUT
 * /api/demand/production-orders/{no} or /sales-orders/{no}/{product}), so what is cut, released, bought again or put to
 * the buyer is what the file would do. The ERP's own orders show why they are changed in the ERP instead.
 */
const DemandOrders = {
  data: null,

  placeholder() {
    return '<div data-dm-orders>' + UI.loadingState(3, "Loading the open orders…") + "</div>";
  },

  async mount(host) {
    if (!host) return;
    try {
      this.data = await API.getJSON("/api/demand/orders");
    } catch (error) {
      if (host.isConnected) host.innerHTML = error?.status === 403 ? UI.noAccess({ what: "the open orders", error })
        : UI.errorState({ title: "The open orders could not load", text: "Reload the page to try again." });
      return;
    }
    if (host.isConnected) this.draw(host);
  },

  rows(kind) {
    return (this.data && this.data[kind === "production" ? "production_orders" : "sales_orders"]) || [];
  },

  key(kind, row) {
    return kind === "production" ? row.order_no : `${row.order_no}|${row.product_code}`;
  },

  table(kind) {
    const rows = this.rows(kind);
    const title = kind === "production" ? "Production orders" : "Sales orders";
    if (!rows.length) return UI.card({ title, body: `<p class="cell-muted">No open ${title.toLowerCase()}.</p>` });
    return UI.card({ title, body: `<div class="table-wrap"><table class="data-table" aria-label="${title}">
      <thead><tr><th scope="col">Order</th><th scope="col">Product</th><th scope="col" class="num">Quantity</th><th scope="col">Needed by</th><th scope="col"><span class="sr-only">Change</span></th></tr></thead>
      <tbody>${rows.map((row) => `<tr data-dm-order="${escapeHtml(this.key(kind, row))}" data-kind="${kind}">
        <td>${UI.documentNumber(row.order_no)}${row.customer ? ` <span class="cell-muted">${escapeHtml(row.customer)}</span>` : ""}</td>
        <td>${escapeHtml(row.product_code)}</td><td class="num">${escapeHtml(row.qty)}</td>
        <td>${row.need_by ? UI.listDate(row.need_by) : "—"}</td>
        <td>${row.read_only_reason ? `<span class="cell-muted">${escapeHtml(row.read_only_reason)}</span>`
          : '<button type="button" class="btn btn-sm" data-dm-change>Change</button>'}</td></tr>`).join("")}</tbody></table></div>` });
  },

  draw(host) {
    host.innerHTML = this.table("production") + this.table("sales") + '<div data-dm-order-form></div>';
    host.querySelectorAll("[data-dm-change]").forEach((button) => button.addEventListener("click", () => {
      const tr = button.closest("tr");
      const row = this.rows(tr.dataset.kind).find((entry) => this.key(tr.dataset.kind, entry) === tr.dataset.dmOrder);
      if (row) this.open(host, tr.dataset.kind, row);
    }));
  },

  path(kind, row) {
    return kind === "production" ? `/api/demand/production-orders/${encodeURIComponent(row.order_no)}`
      : `/api/demand/sales-orders/${encodeURIComponent(row.order_no)}/${encodeURIComponent(row.product_code)}`;
  },

  open(host, kind, row) {
    const box = host.querySelector("[data-dm-order-form]");
    box.innerHTML = `<form class="card u-stack-sm u-mt-3" data-dm-order-edit>
      <h2 class="panel-title">Change ${escapeHtml(row.order_no)} · ${escapeHtml(row.product_code)}</h2>
      <div class="form-grid">
        <label>Quantity<input name="qty" inputmode="decimal" required value="${escapeHtml(row.qty)}"></label>
        <label>Needed by<input type="date" name="need_by" value="${escapeHtml(row.need_by || "")}"></label>
        <label>Reason<input name="reason" required autocomplete="off"></label>
      </div>
      <p class="help">The change is applied as if the order were sent again: more buys only the difference, less cuts what the buyer does not have yet and releases stock, and the buyer gets a case for what is already ordered. Zero cancels the order.</p>
      ${UI.formActions({ primary: '<button type="submit" class="btn btn-primary btn-sm">Save change</button>',
        secondary: '<button type="button" class="btn btn-sm" data-dm-order-back>Back</button>' })}
      <div class="field-error" data-dm-order-error role="alert"></div></form>`;
    const form = box.querySelector("form");
    form.querySelector("[data-dm-order-back]").addEventListener("click", () => { box.innerHTML = ""; });
    form.elements.qty.focus();
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const err = form.querySelector("[data-dm-order-error]");
      err.textContent = "";
      const button = form.querySelector('button[type="submit"]');
      button.disabled = true;
      const res = await API.putJSON(this.path(kind, row), {
        qty: form.elements.qty.value.trim(), need_by: form.elements.need_by.value || null, reason: form.elements.reason.value.trim(),
      }).catch(() => ({ ok: false, data: {} }));
      button.disabled = false;
      if (!res.ok) {
        err.textContent = (typeof res.data.detail === "string" && res.data.detail) || "The change could not be saved. Try again.";
        return;
      }
      const made = res.data.material_requests || [];
      UI.toast(`${row.order_no} changed${made.length ? `; ${made.join(", ")} updated` : ""}. The stock check runs again for what needs more.`, "success");
      await this.mount(host);
    });
  },
};
