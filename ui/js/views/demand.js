/**
 * Demand from the ERP: a file upload, not a live connector. Choose the kind of file, see how its columns are mapped,
 * check it (every row left out comes back with its line and reason), then load it. The history shows what each import
 * loaded and the orders it made.
 */
const DemandView = {
  kinds: [],
  kind: null,

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  async render(container) {
    container.innerHTML = `
      <div class="page-header">
        <h1>Demand from ERP</h1>
        <p>Production orders, MRP results, the demand plan and joiner plans, as CSV or Excel files</p>
      </div>
      <div id="dmNote"></div>
      <div class="panel" style="margin-bottom:12px;">
        <div class="panel-title">Load a file</div>
        <p class="cell-muted" style="margin:0 0 10px;font-size:12.5px;">This is a file import. Choose the kind of file, check it first, then load it. Rows loaded before are skipped; a row sent again with other values is applied as a change.</p>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
          <select id="dmKind" aria-label="Kind of file" style="padding:6px;"></select>
          <input type="file" id="dmFile" accept=".csv,.xlsx" aria-label="The ERP's file">
          <span class="btn btn-sm" id="dmTemplate">Our template</span>
          <span class="btn btn-sm" id="dmCheck">Check the file</span>
          <span class="btn btn-primary btn-sm" id="dmLoad">Load the file</span>
        </div>
        <div id="dmErr" style="font-size:12.5px;color:var(--warning-text);margin-top:8px;"></div>
      </div>
      <div id="dmMapping"></div>
      <div id="dmResult"></div>
      <div class="panel">
        <div class="panel-title">Imports so far</div>
        <div id="dmHistory"><div class="empty-state">Loading…</div></div>
      </div>
    `;
    try {
      this.kinds = await API.getJSON("/api/demand/kinds");
    } catch {
      this.note("Couldn't load the kinds of ERP file. Only a planner or ERP administrator may import.");
      return;
    }
    const select = document.getElementById("dmKind");
    select.innerHTML = this.kinds.map((k) => `<option value="${this.esc(k.kind)}">${this.esc(k.title)}</option>`).join("");
    this.kind = this.kinds[0] || null;
    select.addEventListener("change", () => {
      this.kind = this.kinds.find((k) => k.kind === select.value) || null;
      this.drawMapping();
    });
    document.getElementById("dmCheck").addEventListener("click", () => this.upload(true));
    document.getElementById("dmLoad").addEventListener("click", () => this.upload(false));
    document.getElementById("dmTemplate").addEventListener("click", () => this.downloadTemplate());
    this.drawMapping();
    await this.loadHistory();
  },

  note(html) {
    const box = document.getElementById("dmNote");
    if (box) box.innerHTML = `<div class="panel" style="margin-bottom:12px;font-size:12.5px;">${html}</div>`;
  },

  // Our columns and the client's names for them, from the saved mapping.
  drawMapping() {
    const box = document.getElementById("dmMapping");
    const k = this.kind;
    if (!box || !k) return;
    const rows = k.columns
      .map((column) => {
        const theirs = k.mapping[column];
        return `<tr><td>${this.esc(column)}</td><td>${k.required.includes(column) ? "required" : ""}</td><td>${this.esc(theirs || "same name")}</td></tr>`;
      })
      .join("");
    box.innerHTML = `
      <div class="panel" style="margin-bottom:12px;">
        <div class="panel-title">How the columns are read: ${this.esc(k.title)}</div>
        <p class="cell-muted" style="margin:0 0 8px;font-size:12px;">${k.mapping_version ? `Mapping version ${k.mapping_version}, saved for this company.` : "No mapping saved: the file uses our column names."}</p>
        <table class="table"><thead><tr><th>Our column</th><th>Required</th><th>The ERP's column</th></tr></thead><tbody>${rows}</tbody></table>
      </div>`;
  },

  async upload(dryRun) {
    const err = document.getElementById("dmErr");
    err.textContent = "";
    const file = document.getElementById("dmFile").files[0];
    const kind = document.getElementById("dmKind").value;
    if (!file) {
      err.textContent = "Choose the file first.";
      return;
    }
    const form = new FormData();
    form.append("file", file);
    const res = await Auth.fetch(`${API.base}/api/demand/import/${encodeURIComponent(kind)}?dry_run=${dryRun}`, {
      method: "POST",
      body: form,
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) {
      err.textContent = body.detail || "The file was not read.";
      return;
    }
    this.show(body, dryRun, file.name);
    await this.loadHistory();
  },

  show(body, dryRun, fileName) {
    const left = (body.rejected || []).map(
      (p) => `<tr><td>${this.esc(p.line)}</td><td>${this.esc(p.reason)}</td></tr>`,
    );
    const changes = (body.changes || []).map(
      (c) => `<li>${this.esc(c.doc_no)}${c.item_code ? ` ${this.esc(c.item_code)}` : ""}: ${this.esc(c.what.join(", "))}</li>`,
    );
    const warnings = (body.warnings || []).map((w) => `<li>${this.esc(w)}</li>`);
    const made = (body.material_requests || []).map((n) => `<a href="#/material-requests">${this.esc(n)}</a>`);
    document.getElementById("dmResult").innerHTML = `
      <div class="panel" style="margin-bottom:12px;">
        <div class="panel-title">${dryRun ? "Check" : "Loaded"}: ${this.esc(fileName)}</div>
        <p style="margin:0 0 8px;font-size:13px;">${this.esc(body.summary)}${dryRun ? " Nothing is saved by a check." : ""}</p>
        <table class="table" style="max-width:520px;"><tbody>
          <tr><td>Rows loaded</td><td>${this.esc(body.loaded)}${body.changed ? ` (${this.esc(body.changed)} changed)` : ""}</td></tr>
          <tr><td>Already loaded, unchanged</td><td>${this.esc(body.already_loaded)}</td></tr>
          <tr><td>Left out</td><td>${this.esc((body.rejected || []).length)}</td></tr>
          <tr><td>Mapping version</td><td>${this.esc(body.mapping_version || "our column names")}</td></tr>
          ${made.length ? `<tr><td>Material requests</td><td>${made.join(", ")}</td></tr>` : ""}
        </tbody></table>
        ${left.length ? `<div class="panel-title" style="margin-top:10px;">Rows left out</div><table class="table"><thead><tr><th>Line</th><th>Why</th></tr></thead><tbody>${left.join("")}</tbody></table>` : ""}
        ${changes.length ? `<div class="panel-title" style="margin-top:10px;">Changes applied</div><ul style="font-size:12.5px;">${changes.join("")}</ul>` : ""}
        ${warnings.length ? `<div class="panel-title" style="margin-top:10px;">Worth knowing</div><ul style="font-size:12.5px;">${warnings.join("")}</ul>` : ""}
      </div>`;
  },

  async loadHistory() {
    let rows = [];
    try {
      rows = await API.getJSON("/api/demand/imports");
    } catch {
      document.getElementById("dmHistory").innerHTML = `<div class="empty-state">Couldn't load the imports.</div>`;
      return;
    }
    if (!rows.length) {
      document.getElementById("dmHistory").innerHTML = `<div class="empty-state">Nothing imported yet.</div>`;
      return;
    }
    const body = rows
      .map((r) => {
        const orders = (r.orders || [])
          .map(
            (o) =>
              `<div style="font-size:12px;">${this.esc(o.order_no)} · ${this.esc(o.product_code)} × ${this.esc(o.qty)} · needed ${formatDate(o.need_by)} · ${this.esc(o.lines)} component lines · ${this.esc(o.status)}</div>`,
          )
          .join("");
        const kinds = Object.entries(r.files || {})
          .map(([kind, c]) => `${this.esc(kind)}: ${this.esc(c.loaded)} loaded${c.changed ? `, ${this.esc(c.changed)} changed` : ""}${c.rejected ? `, ${this.esc(c.rejected)} left out` : ""}`)
          .join("<br>");
        return `<tr>
          <td>${this.esc(r.source)}<div class="cell-muted" style="font-size:11px;">${formatDate(r.imported_at)}</div></td>
          <td>${kinds || "—"}<div class="cell-muted" style="font-size:11px;">${this.esc(r.loaded)} rows${r.rejected ? `, ${this.esc(r.rejected)} left out` : ""}</div></td>
          <td>${orders || "—"}</td>
          <td>${this.esc(r.imported_by || "")}</td>
        </tr>`;
      })
      .join("");
    document.getElementById("dmHistory").innerHTML = `
      <table class="table"><thead><tr><th>File</th><th>What it loaded</th><th>Orders it made</th><th>By</th></tr></thead><tbody>${body}</tbody></table>`;
  },

  async downloadTemplate() {
    const kind = document.getElementById("dmKind").value;
    const res = await Auth.fetch(`${API.base}/api/demand/templates/${encodeURIComponent(kind)}`);
    if (!res.ok) {
      document.getElementById("dmErr").textContent = "The template could not be downloaded.";
      return;
    }
    const blob = await res.blob();
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `${kind}.csv`;
    link.click();
    URL.revokeObjectURL(link.href);
  },
};
