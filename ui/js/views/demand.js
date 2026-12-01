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
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  mayImport() {
    return typeof Auth !== "undefined" && typeof Auth.can === "function" && Auth.can("demand.import");
  },

  async render(container, params = {}) {
    this.step = "kind";
    this.busy = false;
    this.mappingEdit = false;
    this.closing = null;
    this.result = null;
    this.pendingFile = null; // a new visit starts with an empty file chooser
    this.tab = params.tab === "load" && this.mayImport() ? "load" : null;
    this.needRows = null;
    this.needCursor = 0;
    this.needError = null;
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Demand Imports</h1>
        </div>
      </div>
      <div id="dmStatus" class="cell-muted u-mb-3" role="status"></div>
      <div id="dmBody">${UI.loadingState(5, "Loading the ERP's demand…")}</div>`;
    try {
      await this.loadAll();
    } catch {
      const box = document.getElementById("dmBody");
      if (box) box.innerHTML = UI.errorState({ title: "The ERP's demand could not be shown", text: "Reload the page to try again." });
    }
  },

  async loadAll() {
    const [kinds, imports, changes, cases] = await Promise.allSettled([
      API.getJSON("/api/demand/kinds"),
      API.getJSON("/api/demand/imports"),
      API.getJSON("/api/demand/changes"),
      API.getJSON("/api/exceptions?kind=demand"),
    ]);
    if (!document.getElementById("dmBody")) return; // the person has already gone to another page
    // without the kinds (a person who does not import) the page still shows their cases and the history it may read
    this.kindsFailed = kinds.status === "rejected";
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
    this.kinds = !this.kindsFailed && Array.isArray(kinds.value) ? kinds.value : [];
    const chosen = this.kind ? this.kinds.find((k) => k.kind === this.kind.kind) : null;
    this.kind = chosen || this.kinds[0] || null;
    this.importsFailed = imports.status === "rejected" ? imports.reason || true : false;
    this.changesFailed = changes.status === "rejected" ? changes.reason || true : false;
    this.casesFailed = cases.status === "rejected" ? cases.reason || true : false;
    this.imports = imports.status === "fulfilled" && Array.isArray(imports.value) ? imports.value : [];
    this.changes = changes.status === "fulfilled" && Array.isArray(changes.value.changes) ? changes.value.changes : [];
    this.cases = cases.status === "fulfilled" && Array.isArray(cases.value.rows) ? cases.value.rows : [];
    if (!this.tab) this.tab = this.firstTab();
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
    const tabs = [
      // loading files and reading the column mapping belong to the store, so others are not shown a tab that is only a refusal
      { key: "load", label: "Load from the ERP", html: this.mayImport() ? (this.kind ? this.loadTab() : this.noKinds()) : "" },
      { key: "loaded", label: "Import history", count: this.imports.length || "", html: this.importsCard() },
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
    const rows = this.needRows.map((line) => `<tr>
      <td><strong>${this.esc(line.item_code || line.source_ref)}</strong><div class="cell-muted">${this.esc(line.source_ref)}</div></td>
      <td>${this.esc(formatQty(line.qty))} ${this.esc(line.uom)}</td>
      <td>${line.need_why ? Why.need(line.need_why) : '<span class="cell-muted">Awaiting check</span>'}</td>
    </tr>`).join("");
    const more = this.needCursor != null ? '<button type="button" class="btn btn-sm u-mt-3" id="dmMoreNeed">Load more</button>' : "";
    return UI.card({ title: "Need checks", body: rows ? `<div class="table-wrap"><table class="table">
      <thead><tr><th>Demand</th><th>Quantity</th><th>Check</th></tr></thead><tbody>${rows}</tbody>
    </table></div>${more}` : UI.emptyState({ title: "No demand lines", compact: true }) });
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
      this.needRows = [...(this.needRows || []), ...page.entries];
      this.needCursor = page.next_after_id;
    } catch (error) {
      if (!panel.isConnected) return;
      this.needError = error;
    } finally {
      delete panel.dataset.loading;
    }
    panel.innerHTML = this.needCard();
    panel.querySelector("#dmMoreNeed")?.addEventListener("click", () => this.loadNeedChecks());
  },

  /** One quiet status line: where the page is in Mode B and how much history it could read. */
  drawStatus() {
    const box = document.getElementById("dmStatus");
    if (!box) return;
    const parts = ["Files from your ERP"];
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
      ["load", "Load"],
    ];
    const current = steps.findIndex(([key]) => key === this.step);
    return `<div class="u-stack">
      ${UI.stageStrip({ label: "Import steps", stages: steps.map(([key, name], index) => ({
        name, state: key === this.step ? "current" : (index < current || this.step === "done") ? "done" : "todo",
      })) })}
      ${this.importCard()}
      ${this.resultCard()}
    </div>`;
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

  importCard() {
    if (this.step === "done") return UI.formActions({
      primary: '<button type="button" class="btn btn-primary" id="dmStartOver">Import another file</button>',
    });
    const back = '<button type="button" class="btn" id="dmBack">Back</button>';
    const field = this.step === "kind" ? UI.filterSelect({
      label: "File kind", name: "kind", value: this.kind.kind, options: this.kinds.map((kind) => [kind.kind, kind.title]),
    }) : this.step === "check"
      ? '<label class="field">ERP file<input type="file" id="dmFile" accept=".csv,.xlsx"><span class="help">CSV or Excel</span></label>'
      : UI.facts([["File kind", this.esc(this.kind.title)], ["File", this.esc(this.pendingFile?.name)]]);
    const action = {
      kind: '<button type="button" class="btn btn-primary" id="dmContinue">Continue</button>',
      check: '<button type="button" class="btn btn-primary" id="dmCheck">Check file</button>',
      load: '<button type="button" class="btn btn-primary" id="dmLoad">Load file</button>',
    };
    const template = this.step !== "load" ?
      '<button type="button" class="btn" id="dmTemplate">Download template</button>' : "";
    return UI.formSection({
      kind: "Choose kind", check: "Upload and check", load: "Load file",
    }[this.step], '<div class="form-grid">' + field + '</div>' + UI.formActions({
      primary: action[this.step], secondary: (this.step === "kind" ? "" : back) + template,
    }) + '<div id="dmErr" class="field-error" role="alert"></div>');
  },

  // ---------- the column mapping ----------

  mappingCard() {
    const k = this.kind;
    const theirs = k.mapping || {};
    const version = k.mapping_version
      ? `Mapping version ${this.esc(k.mapping_version)}, saved for this company.`
      : "No mapping is saved, so the file must use our column names.";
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

  resultCard() {
    const r = this.result;
    if (!r) return "";
    const refused = Array.isArray(r.rejected) ? r.rejected : [];
    const warnings = Array.isArray(r.warnings) ? r.warnings : [];
    const changes = Array.isArray(r.changes) ? r.changes : [];
    const requests = Array.isArray(r.material_requests) ? r.material_requests : [];
    const facts = [
      ["Rows loaded", `${this.esc(this.text(r.loaded))}${r.changed ? ` (${this.esc(this.text(r.changed))} changed)` : ""}`],
      ["Loaded before, unchanged", this.esc(this.text(r.already_loaded))],
      ["Left out", refused.length ? UI.pill(plural(refused.length, "row"), "blocked", { dot: false }) : "Nothing"],
      ["Mapping version", this.esc(r.mapping_version ? `Version ${r.mapping_version}` : "Our column names")],
      ["Material requests", requests.length
        ? requests.map((no) => `<a class="doc-no" href="#/material-requests">${this.esc(no)}</a>`).join(", ")
        : `<span class="cell-muted">None</span>`],
    ];
    const refusedTable = refused.length
      ? `${UI.callout("warning", "Rows left out", "Each of these was not written. The reason says what the file must change.")}
         <div class="table-wrap u-mt-3">
           <table class="data-table">
             <thead><tr><th>Line</th><th>Why it was left out</th></tr></thead>
             <tbody>${refused.map((p) => `<tr><td class="num">${this.esc(this.text(p.line))}</td><td>${this.esc(p.reason)}</td></tr>`).join("")}</tbody>
           </table>
         </div>`
      : "";
    const warningList = warnings.length
      ? `<div class="u-mt-3">${UI.callout("info", "Worth knowing", `<ul class="u-list">${warnings.map((w) => `<li>${this.esc(w)}</li>`).join("")}</ul>`)}</div>`
      : "";
    const changeList = changes.length
      ? `<div class="u-strong u-mt-4 u-mb-2">Changes applied</div>
         <ul class="u-list u-text-sm">
           ${changes.map((c) => `<li>${this.esc(this.changeSentence(c))}</li>`).join("")}
         </ul>`
      : "";
    const next = !r.dry_run && requests.length
      ? `<div class="next-up u-mt-4" role="status"><strong>Next:</strong> the store check proposes what these requests can take from stock.
           <div class="u-mt-2"><a class="btn btn-sm" href="#/store-check">Open the store check</a></div></div>`
      : "";
    return UI.card({
      title: `${r.dry_run ? "Checked" : "Loaded"}: ${this.esc(r.file_name || "the file")}`,
      sub: this.esc(r.summary || ""),
      body: `${facts.length ? `<dl class="facts">${facts.map(([k, v]) => `<div><dt>${this.esc(k)}</dt><dd>${v}</dd></div>`).join("")}</dl>` : ""}
        ${r.dry_run ? `` : ""}
        ${refusedTable}${warningList}${changeList}${next}`,
    });
  },

  /** A read that failed: a refusal says so with its reason, any other failure says to reload. */
  failedBody(error, what, title) {
    if (error && error.status === 403) return UI.noAccess({ what, error });
    return UI.errorState({ title, text: error && error.detail ? error.detail : "Reload the page to try again." });
  },

  // ---------- the cases a change left ----------

  casesCard() {
    const rows = this.cases || [];
    const head = "Cases a change left";
    if (this.casesFailed) {
      return UI.card({ title: head, body: this.failedBody(this.casesFailed, "the open cases", "The open cases could not load") });
    }
    if (!rows.length) {
      return UI.card({
        title: head,
        body: UI.emptyState({
          title: "No case is waiting",
          text: "A change leaves one only when something is already ordered, out for quotation or issued beyond what is now needed.",
          icon: "ti-circle-check",
          compact: true,
        }),
      });
    }
    const body = rows
      .map((row) => {
        const c = row.case || {};
        const task = c.task_id;
        const open = String(this.closing) === String(task);
        const outcomes = Array.isArray(c.outcomes) ? c.outcomes : [];
        const noteNeeded = Array.isArray(c.note_needed) ? c.note_needed : [];
        const form = open
          ? `<tr class="case-form"><td colspan="5">
              <div class="form-grid">
                <label>What was done
                  <select id="dmOutcome">${outcomes.map((o) => `<option value="${this.esc(o)}">${this.esc(this.OUTCOMES[o] || this.word(o))}</option>`).join("")}</select>
                </label>
                <label>Note
                  <input id="dmCaseNote" placeholder="Why (required for some outcomes)" autocomplete="off">
                </label>
              </div>
              <p class="help">A note is required for: ${this.esc(noteNeeded.map((o) => (this.OUTCOMES[o] || this.word(o)).toLowerCase()).join(", "))}.</p>
              <div class="btn-row">
                <button type="button" class="btn btn-sm" id="dmCaseSave" data-task="${this.esc(task)}">Close the case</button>
                <button type="button" class="btn btn-sm" id="dmCaseCancel">Cancel</button>
              </div>
              <div id="dmCaseErr" class="field-error u-mt-2" role="alert"></div>
            </td></tr>`
          : "";
        return `<tr>
          <td>${this.esc(row.reason || "A change in the ERP's demand")}${c.owner_kind ? ` <span class="cell-muted">${this.esc(this.word(c.owner_kind))}</span>` : ""}</td>
          <td>${this.esc(row.owner || "—")}${row.amount ? `<div class="cell-muted u-text-xs">${UI.money(row.amount)}</div>` : ""}</td>
          <td class="nowrap">${UI.date(row.since)}<div class="cell-muted u-text-xs">${plural(row.age_days ?? 0, "working day")}</div></td>
          <td>${this.esc(row.next_step || "—")}</td>
          <td>${row.mine
            ? `<button type="button" class="btn btn-sm" data-case="${this.esc(task)}">Close case</button>`
            : `<span class="cell-muted">Read only</span>`}</td>
        </tr>${form}`;
      })
      .join("");
    return UI.card({
      title: head,
      body: `<div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>Case</th><th>Owner</th><th>Open since</th><th>What to do</th><th><span class="sr-only">Action</span></th></tr></thead>
          <tbody>${body}</tbody>
        </table>
      </div>`,
    });
  },

  // ---------- what the ERP changed ----------

  changesCard() {
    if (this.changesFailed) {
      return UI.card({ title: "What the ERP Changed", body: this.failedBody(this.changesFailed, "what the ERP changed", "The changes could not load") });
    }
    if (!this.changes.length) {
      return UI.card({
        title: "What the ERP Changed",
        body: UI.emptyState({
          title: "No change yet",
          text: "A row sent again with other values is a change; it is listed here with what the platform did about it.",
          icon: "ti-arrows-diff",
          compact: true,
        }),
      });
    }
    const rows = this.changes
      .map((change) => `<tr>
        <td class="nowrap">${UI.date(change.applied_at)}<div class="cell-muted u-text-xs">${this.esc(this.kindTitle(change.kind))}</div></td>
        <td><span class="doc-no">${this.esc(change.doc_no || "—")}</span>${this.lineRef(change)}</td>
        <td>${change.item_code ? this.esc(change.item_code) : `<span class="cell-muted">—</span>`}${change.location_code ? `<div class="cell-muted u-text-xs">${this.esc(change.location_code)}</div>` : ""}</td>
        <td>${this.changeWords(change)}</td>
        <td>${this.changeEffects(change)}</td>
      </tr>`)
      .join("");
    return UI.card({
      title: "What the ERP Changed",
      sub: `Newest first, at most 200. A change is applied to the requests, the stock set aside and the cases it touches.`,
      body: `<div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>When</th><th>Document</th><th>Item</th><th>What changed</th><th>What it did</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`,
    });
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

  changeEffects(change) {
    const lines = [];
    Object.entries(change.released || {}).forEach(([item, qty]) => lines.push(`Set-aside stock released: ${this.esc(formatQty(qty))} ${this.esc(item)}`));
    (change.requests_cut || []).forEach((cut) => lines.push(
      `<a class="doc-no" href="#/requisitions/${encodeURIComponent(cut.request_no)}">${this.esc(cut.request_no)}</a> line ${this.esc(this.text(cut.line_no))}: ${this.esc(formatQty(cut.qty_before))} → ${this.esc(formatQty(cut.qty_after))}`,
    ));
    (change.requests_cancelled || []).forEach((no) => lines.push(
      `<a class="doc-no" href="#/requisitions/${encodeURIComponent(no)}">${this.esc(no)}</a> cancelled`,
    ));
    (change.need_by_moved || []).forEach((moved) => lines.push(
      `<a class="doc-no" href="#/requisitions/${encodeURIComponent(moved.request_no)}">${this.esc(moved.request_no)}</a> line ${this.esc(this.text(moved.line_no))}: needed ${UI.date(moved.from)} → ${UI.date(moved.to)}`,
    ));
    if (change.store_check) lines.push(`The <span data-label="store">store</span> check ran again`);
    (change.cases || []).forEach((c) => lines.push(
      `A case was raised for the ${c.owner_kind === "store" ? `<span data-label="store">store</span>` : "buyer"}${c.assignee ? `: ${this.esc(c.assignee)}` : ""}${c.due_at ? `, due ${UI.date(c.due_at)}` : ""}`,
    ));
    return lines.length
      ? `<ul class="u-list u-text-sm">${lines.map((line) => `<li>${line}</li>`).join("")}</ul>`
      : `<span class="cell-muted">No request, stock or case changed</span>`;
  },

  // A change as one sentence, for the answer under the file that made it.
  changeSentence(change) {
    const head = `${change.doc_no || "a row"}${change.item_code ? ` ${change.item_code}` : ""}`;
    const what = (Array.isArray(change.what) ? change.what : []).map((w) => (this.WHAT[w] || this.word(w)).toLowerCase());
    const effects = [];
    Object.entries(change.released || {}).forEach(([item, qty]) => effects.push(`released ${formatQty(qty)} ${item}`));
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
    if (this.importsFailed) {
      return UI.card({ title: "What Was Loaded", body: this.failedBody(this.importsFailed, "what was loaded", "The imports could not load") });
    }
    if (!this.imports.length) {
      return UI.card({
        title: "What Was Loaded",
        body: UI.emptyState({
          title: "Nothing has been imported yet",
          text: "Every load of an ERP file is kept here: what it brought in, and the orders it made.",
          icon: "ti-database-import",
          compact: true,
        }),
      });
    }
    const rows = this.imports
      .map((imp) => {
        const files = imp.files && typeof imp.files === "object" ? imp.files : {};
        const loaded = Object.entries(files)
          .map(([kind, counts]) => {
            if (typeof counts === "number") {
              return `<div>${this.esc(this.kindTitle(kind))}: ${plural(counts, "row")} loaded</div>`;
            }
            const c = counts && typeof counts === "object" ? counts : {};
            const bits = [`${this.esc(this.text(c.loaded))} loaded`];
            if (Number(c.changed || 0)) bits.push(`${this.esc(this.text(c.changed))} changed`);
            if (Number(c.rejected || 0)) bits.push(`${this.esc(this.text(c.rejected))} left out`);
            return `<div>${this.esc(this.kindTitle(kind))}: ${bits.join(", ")}</div>`;
          })
          .join("");
        const orders = (imp.orders || [])
          .map((o) => `<div><span class="doc-no">${this.esc(o.order_no)}</span> · ${this.esc(o.product_code)} × ${this.esc(formatQty(o.qty))} · needed ${UI.date(o.need_by)} · ${plural(o.lines, "component line")} · ${this.esc(this.word(o.status))}
            ${Auth.can("track.view") ? TrackView.link(o.order_no) : ""}</div>`)
          .join("");
        return `<tr>
          <td>${this.esc(imp.source || "a file")}<div class="cell-muted u-text-xs">Import ${this.esc(imp.id)}</div></td>
          <td class="nowrap">${UI.date(imp.imported_at)}<div class="cell-muted u-text-xs">${this.esc(this.time(imp.imported_at))}</div></td>
          <td class="nowrap">${this.esc(imp.imported_by ? this.actor(imp.imported_by) : "—")}</td>
          <td>${loaded || `<span class="cell-muted">Nothing</span>`}<div class="cell-muted u-text-xs">${this.esc(plural(imp.loaded || 0, "row"))}${imp.changed ? `, ${this.esc(plural(imp.changed, "row"))} changed` : ""}${imp.rejected ? `, ${this.esc(plural(imp.rejected, "row"))} left out` : ""}</div></td>
          <td>${orders || `<span class="cell-muted">None</span>`}</td>
        </tr>`;
      })
      .join("");
    return UI.card({
      title: "What Was Loaded",
      body: `<div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>File</th><th>When</th><th>By</th><th>What it loaded</th><th>Orders it made</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`,
    });
  },

  // ---------- actions ----------

  async upload(dryRun) {
    if (this.busy) return;
    const err = document.getElementById("dmErr");
    const file = dryRun ? document.getElementById("dmFile")?.files?.[0] : this.pendingFile;
    const kind = this.kind?.kind;
    if (err) err.textContent = "";
    if (!file) {
      if (err) err.textContent = "Choose the ERP's file first.";
      return;
    }
    if (!kind) return;
    this.busy = true;
    const buttons = ["dmCheck", "dmLoad"].map((id) => document.getElementById(id)).filter(Boolean);
    buttons.forEach((btn) => {
      btn.disabled = true;
      btn.setAttribute("aria-busy", "true");
    });
    const form = new FormData();
    form.append("file", file);
    let res = null;
    let body = {};
    try {
      res = await Auth.fetch(`${API.base}/api/demand/import/${encodeURIComponent(kind)}?dry_run=${dryRun ? "true" : "false"}`, {
        method: "POST",
        body: form,
      });
      body = await res.json().catch(() => ({}));
    } catch {
      res = null;
    } finally {
      this.busy = false;
      buttons.forEach((btn) => {
        btn.disabled = false;
        btn.removeAttribute("aria-busy");
      });
    }
    if (!res || !res.ok) {
      if (err) err.textContent = (body && body.detail) || "The file was not read. The screen could not reach the server just now.";
      return;
    }
    this.result = body;
    this.step = dryRun ? "load" : "done";
    this.pendingFile = dryRun ? file : null; // a checked file can be loaded without choosing it again
    UI.toast(dryRun ? "The file was checked; nothing was saved." : "The file was loaded.", "success");
    await this.loadAll(); // a load changes the imports and the changes, so both are read again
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
      if (err) err.textContent = (res.data || {}).detail || "The mapping was not saved.";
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
    UI.toast(`Mapping version ${made} saved; the next import uses it.`, "success");
  },

  async closeCase(task) {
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
      if (err) err.textContent = (res.data || {}).detail || "The case was not closed.";
      return;
    }
    this.closing = null;
    UI.toast("The case was closed.", "success");
    // the case is off the open list, and the change it came from stays in the history
    const [cases, changes] = await Promise.allSettled([
      API.getJSON("/api/exceptions?kind=demand"),
      API.getJSON("/api/demand/changes"),
    ]);
    this.casesFailed = cases.status === "rejected" ? cases.reason || true : false;
    this.changesFailed = changes.status === "rejected" ? changes.reason || true : false;
    if (cases.status === "fulfilled" && Array.isArray(cases.value.rows)) this.cases = cases.value.rows;
    if (changes.status === "fulfilled" && Array.isArray(changes.value.changes)) this.changes = changes.value.changes;
    this.draw();
  },

  // ---------- wiring ----------

  wire() {
    document.querySelectorAll('button[data-tabs="dmTabs"]').forEach((button) => {
      button.addEventListener("click", () => {
        this.tab = button.dataset.tab;
        if (this.tab === "need" && this.needRows === null && !this.needError) this.loadNeedChecks();
      });
      if (button.dataset.tab === "need") button.addEventListener("focus", () => {
        if (this.needRows === null && !this.needError) this.loadNeedChecks();
      });
    });
    document.getElementById("dmMoreNeed")?.addEventListener("click", () => this.loadNeedChecks());
    const select = document.querySelector('#dmBody select[name="kind"]');
    if (select) select.addEventListener("change", () => {
      this.kind = this.kinds.find((kind) => kind.kind === select.value) || this.kind;
      this.pendingFile = null;
      this.result = null;
      this.mappingEdit = false;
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
    const check = document.getElementById("dmCheck");
    if (check) check.addEventListener("click", () => this.upload(true));
    const load = document.getElementById("dmLoad");
    if (load) load.addEventListener("click", () => this.upload(false));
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

    document.querySelectorAll("[data-case]").forEach((btn) => {
      btn.addEventListener("click", () => {
        this.closing = btn.dataset.case;
        this.draw();
        const outcome = document.getElementById("dmOutcome");
        if (outcome) outcome.focus();
      });
    });
    const caseCancel = document.getElementById("dmCaseCancel");
    if (caseCancel) caseCancel.addEventListener("click", () => {
      this.closing = null;
      this.draw();
    });
    const caseSave = document.getElementById("dmCaseSave");
    if (caseSave) caseSave.addEventListener("click", () => this.closeCase(caseSave.dataset.task));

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
    if (raw.startsWith("service:")) return "The platform";
    if (raw.startsWith("user:")) return "A signed-in person";
    return raw || "—";
  },

  fieldValue(key, value) {
    if (value === null || value === undefined || value === "") return "—";
    if (key === "qty") return formatQty(value);
    if (key === "need_by") return UI.date(value);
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
