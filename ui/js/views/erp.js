/**
 * ERP connection: the system we pull master data, stock and the production plan from. Until the client's API is live
 * this is a simulated connector. The screen shows whether it answers, what the latest sync brought in, and every run
 * with the rows it refused and why; an administrator may sync on demand or move the plan to show the flow downstream.
 * Every number is the server's; nothing here computes a figure.
 */
const ErpView = {
  ENTITIES: [
    ["item_master", "Item master"],
    ["bom", "BOMs"],
    ["stock", "Stock on hand"],
    ["open_po", "Open POs"],
    ["production_plan", "Production plan"],
  ],

  connection: null,
  runs: [],
  connectionsFailed: false,
  runsFailed: false,
  expanded: null, // the run whose records are open
  records: {}, // run id -> { records: [...] } or { error: true }
  testResult: null, // { ok, message } from the last Test connection
  syncNote: "", // markup under the card: what a sync or a retry did
  eventResult: "", // markup under the demo event button
  busy: false,

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  async render(container) {
    container.innerHTML = `
      <div class="page-header">
        <h1>ERP connection</h1>
        <p>This is the simulated connection to the client's ERP, used until their API is live: what we pull from it, when we last did, and what it refused</p>
      </div>
      <div id="erpBody">${UI.loadingState(4, "Loading the ERP connection…")}</div>
    `;
    this.expanded = null;
    this.records = {};
    this.testResult = null;
    this.syncNote = "";
    this.eventResult = "";
    await this.loadAll();
  },

  async loadAll() {
    if (!document.getElementById("erpBody")) return; // the person has already gone to another page
    let connections = null;
    let runs = null;
    try {
      connections = await API.getJSON("/api/erp/connections");
    } catch {
      connections = null;
    }
    try {
      runs = await API.getJSON("/api/erp/runs");
    } catch {
      runs = null;
    }
    if (connections === null && runs === null) {
      const box = document.getElementById("erpBody");
      if (box) box.innerHTML = `<div class="empty-state">Couldn't reach the ERP connection. Only the ERP administrator may open this screen.</div>`;
      return;
    }
    const list = Array.isArray(connections) ? connections : [];
    this.connection = list[0] || null;
    this.connectionsFailed = connections === null;
    this.runsFailed = runs === null;
    const startTime = (run) => {
      const at = Date.parse(run?.started_at || "");
      return Number.isNaN(at) ? 0 : at;
    };
    this.runs = (Array.isArray(runs) ? runs : []).slice().sort((a, b) => startTime(b) - startTime(a)); // newest first
    this.draw();
  },

  draw() {
    const body = document.getElementById("erpBody");
    if (!body) return;
    if (!this.connection) {
      body.innerHTML = this.connectionsFailed
        ? `<div class="empty-state">Couldn't load the ERP connection itself. Try again in a moment; only the ERP administrator may open this screen.</div>`
        : `<div class="empty-state">No ERP connection is set up for this company yet. An administrator adds one in the company's setup.</div>`;
      return;
    }
    body.innerHTML = `${this.connectionCard()}${this.entityStrip()}${this.syncLog()}${this.demoEvent()}`;
    this.wire();
  },

  // ---------- the connection ----------

  connectionCard() {
    const c = this.connection;
    const simulated = c.simulated ?? c.kind === "simulated";
    const system = c.system || c.name || "ERP";
    const name = c.name && !String(c.name).toLowerCase().startsWith(String(system).toLowerCase()) ? `${this.esc(c.name)} · ` : "";
    return `
      <div class="panel">
        <div class="panel-row" style="flex-wrap:wrap;">
          <div style="min-width:240px;flex:1 1 320px;">
            <div class="panel-title" style="margin:0 0 2px;">
              ${this.esc(system)}
              <span class="badge badge-sent badge-plain">${simulated ? "Simulated" : "Live"}</span>
            </div>
            <p class="cell-muted" style="margin:0;font-size:12.5px;">${name}pulls the item master, BOMs, stock on hand, open POs and the production plan</p>
          </div>
          <div class="button-row">
            <button type="button" class="btn" id="erpTest"><i class="ti ti-plug-connected" aria-hidden="true"></i>Test connection</button>
            <button type="button" class="btn btn-primary" id="erpSync"><i class="ti ti-refresh" aria-hidden="true"></i>Sync now</button>
          </div>
        </div>
        <dl class="facts">
          <div><dt>Status</dt><dd>${this.connectionStatus()}</dd></div>
          <div><dt>Schedule</dt><dd>${this.esc(c.schedule || "—")}</dd></div>
          <div><dt>Last sync</dt><dd>${this.lastSync()}</dd></div>
        </dl>
        <div id="erpTestResult">${this.testResultHtml()}</div>
        <div id="erpSyncNote">${this.syncNote}</div>
      </div>`;
  },

  connectionStatus() {
    const status = String(this.connection?.status || "").toLowerCase();
    const label = status ? status.charAt(0).toUpperCase() + status.slice(1) : "Unknown";
    const tone = ["connected", "ok", "active", "live"].includes(status)
      ? "approved"
      : ["error", "failed", "down", "disconnected"].includes(status)
        ? "rejected"
        : "waiting";
    return `<span class="badge badge-${tone}">${this.esc(label)}</span>`;
  },

  lastSync() {
    const iso = this.connection?.last_sync_at;
    if (!iso) return `<span class="cell-muted">never</span>`;
    return `${this.esc(this.relative(iso))}<div class="cell-muted" style="font-size:11px;">${this.esc(this.exact(iso))}</div>`;
  },

  testResultHtml() {
    if (!this.testResult) return "";
    const ok = this.testResult.ok === true;
    const message = this.testResult.message || (ok ? "The ERP answered." : "The ERP did not answer.");
    return `<div style="margin-top:10px;">${UI.callout(ok ? "success" : "danger", ok ? "Connection test passed" : "Connection test failed", this.esc(message))}</div>`;
  },

  // ---------- the counts of the latest run ----------

  entityStrip() {
    const latest = this.runs[0] || null;
    const counts = (latest && latest.counts) || {};
    const cards = this.columns()
      .map(([key, label]) => this.entityCard(label, counts[key], Boolean(latest)))
      .join("");
    return `
      <div class="panel-row" style="margin:12px 0 8px;">
        <div class="panel-title" style="margin:0;">What the latest sync brought in</div>
        <span class="cell-muted" style="font-size:12px;">${latest ? `Run ${this.esc(latest.id)} · ${this.esc(this.relative(latest.started_at))}` : "no sync yet"}</span>
      </div>
      <div class="stat-grid">${cards}</div>`;
  },

  entityCard(label, counts, ran) {
    const has = counts && typeof counts === "object";
    const rejected = Number(counts?.rejected || 0);
    return `
      <div class="stat-card">
        <div class="stat-label">${this.esc(label)}</div>
        <div class="stat-value">${this.esc(this.text(has ? counts.loaded : null))}</div>
        <div class="cell-muted" style="font-size:11.5px;">${has ? "loaded" : ran ? "not in this run" : "not pulled yet"}</div>
        ${has ? `<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:6px;font-size:11.5px;">
          <span class="cell-muted">${this.esc(this.text(counts.updated))} updated</span>
          ${rejected > 0
            ? `<span class="badge badge-rejected">${this.esc(this.text(counts.rejected))} rejected</span>`
            : `<span class="cell-muted">${this.esc(this.text(counts.rejected))} rejected</span>`}
        </div>` : ""}
      </div>`;
  },

  // ---------- the sync log ----------

  syncLog() {
    const head = `
      <div class="panel-row" style="flex-wrap:wrap;">
        <div class="panel-title" style="margin:0;">Sync log</div>
        <span class="cell-muted" style="font-size:12px;">Newest first. Open a run to see every row it touched.</span>
      </div>`;
    if (this.runsFailed) {
      return `<div class="panel" style="margin-top:12px;">${head}<div class="empty-state">Couldn't load the sync log just now.</div></div>`;
    }
    if (!this.runs.length) {
      return `<div class="panel" style="margin-top:12px;">${head}<div class="empty-state">No sync has run yet. Sync now pulls the item master, BOMs, stock on hand, open POs and the production plan.</div></div>`;
    }
    const columns = this.columns();
    const header = columns
      .map(
        ([, label]) =>
          `<th>${this.esc(label)}<div class="cell-muted" style="font-size:10px;font-weight:500;letter-spacing:0;text-transform:none;">loaded / updated / rejected</div></th>`,
      )
      .join("");
    return `
      <div style="margin-top:12px;">
        ${head}
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>WHEN</th><th>TRIGGER</th><th>STATUS</th>${header}<th>RECORDS</th></tr></thead>
            <tbody>${this.runs.map((run) => this.runRows(run, columns)).join("")}</tbody>
          </table>
        </div>
      </div>`;
  },

  runRows(run, columns) {
    const id = String(run.id ?? "");
    const counts = run.counts || {};
    const open = this.expanded === id;
    const refused = columns.some(([key]) => Number(counts[key]?.rejected || 0) > 0);
    const cells = columns
      .map(([key]) => {
        const c = counts[key];
        if (!c || typeof c !== "object") return `<td class="cell-muted">—</td>`;
        const bad = Number(c.rejected || 0) > 0;
        return `<td>${this.esc(this.text(c.loaded))} / ${this.esc(this.text(c.updated))} / ${
          bad ? `<strong style="color:var(--color-danger-text);">${this.esc(this.text(c.rejected))}</strong>` : this.esc(this.text(c.rejected))
        }</td>`;
      })
      .join("");
    return `
      <tr class="clickable" data-run="${this.esc(id)}" tabindex="0" aria-expanded="${open ? "true" : "false"}">
        <td><i class="ti ti-chevron-${open ? "down" : "right"}" aria-hidden="true" style="font-size:13px;color:var(--color-text-muted);"></i>
          ${this.esc(this.relative(run.started_at))}
          <div class="cell-muted" style="font-size:11px;">${this.esc(this.exact(run.started_at))}</div></td>
        <td>${this.esc(this.triggerLabel(run.trigger))}</td>
        <td>${this.runBadge(run.status)}</td>
        ${cells}
        <td>${refused ? `<button type="button" class="btn btn-sm" data-retry="${this.esc(id)}">Retry</button>` : `<span class="cell-muted">—</span>`}</td>
      </tr>
      ${this.recordsRow(run)}`;
  },

  recordsRow(run) {
    const id = String(run.id ?? "");
    if (this.expanded !== id) return "";
    const data = this.records[id];
    let inner;
    if (!data) inner = `<div class="empty-state">Loading the records…</div>`;
    else if (data.error) inner = `<div class="empty-state">Couldn't load the records of this run.</div>`;
    else if (!data.records.length) inner = `<div class="empty-state">This run touched no rows.</div>`;
    else {
      const refusedFirst = data.records
        .slice()
        .sort((a, b) => (a.outcome === "rejected" ? 0 : 1) - (b.outcome === "rejected" ? 0 : 1));
      inner = `
        <table class="data-table" style="margin-top:8px;">
          <thead><tr><th>ENTITY</th><th>KEY</th><th>OUTCOME</th><th>REASON</th></tr></thead>
          <tbody>${refusedFirst
            .map(
              (rec) => `<tr>
                <td>${this.esc(this.entityLabel(rec.entity))}</td>
                <td>${rec.key ? this.esc(rec.key) : `<span class="cell-muted">—</span>`}</td>
                <td>${this.outcomeBadge(rec.outcome)}</td>
                <td>${rec.reason ? this.esc(rec.reason) : `<span class="cell-muted">—</span>`}</td>
              </tr>`,
            )
            .join("")}</tbody>
        </table>`;
    }
    return `<tr><td colspan="${this.columns().length + 4}" style="background:var(--color-surface-muted);padding:10px var(--space-4);">${inner}</td></tr>`;
  },

  outcomeBadge(outcome) {
    const key = String(outcome || "").toLowerCase();
    const tone = key === "loaded" ? "approved" : key === "updated" ? "sent" : key === "rejected" ? "rejected" : "draft";
    const label = key ? key.charAt(0).toUpperCase() + key.slice(1) : "Unknown";
    return `<span class="badge badge-${tone}">${this.esc(label)}</span>`;
  },

  runBadge(status) {
    const key = String(status || "").toLowerCase();
    const tone = key === "done" ? "approved" : key === "failed" ? "rejected" : key === "running" ? "waiting" : "draft";
    const label = key ? key.charAt(0).toUpperCase() + key.slice(1) : "Unknown";
    return `<span class="badge badge-${tone}">${this.esc(label)}</span>`;
  },

  triggerLabel(trigger) {
    const key = String(trigger || "").toLowerCase();
    if (!key) return "—";
    return key.charAt(0).toUpperCase() + key.slice(1);
  },

  // ---------- the demo event ----------

  demoEvent() {
    return `
      <div class="panel" style="margin-top:12px;">
        <div class="panel-title">Demo event</div>
        <p class="cell-muted" style="margin:0 0 10px;font-size:12.5px;">Show a change made in the ERP: the quantity of PMP-100 on its production order goes up, and the next MRP run is what sees it.</p>
        <button type="button" class="btn btn-sm" id="erpPlanChange"><i class="ti ti-arrows-diff" aria-hidden="true"></i>ERP changed the plan</button>
        <div id="erpEventNote">${this.eventResult}</div>
      </div>`;
  },

  // ---------- actions ----------

  async testConnection() {
    if (!this.connection) return;
    const btn = document.getElementById("erpTest");
    const box = document.getElementById("erpTestResult");
    this.testResult = null;
    if (box) box.innerHTML = `<div class="cell-muted" style="margin-top:10px;font-size:12.5px;">Testing the connection…</div>`;
    if (btn) {
      btn.disabled = true;
      btn.setAttribute("aria-disabled", "true");
    }
    const res = await API.postJSON(`/api/erp/connections/${encodeURIComponent(this.connection.id)}/test`, {}).catch(() => ({
      ok: false,
      data: { detail: "The screen couldn't reach the server just now." },
    }));
    const data = res.data || {};
    this.testResult = res.ok
      ? { ok: data.ok === true, message: data.message || (data.ok ? "The ERP answered." : "The ERP did not answer.") }
      : { ok: false, message: data.detail || "The connection test could not be run." };
    if (btn) {
      btn.disabled = false;
      btn.removeAttribute("aria-disabled");
    }
    if (box) box.innerHTML = this.testResultHtml();
  },

  async syncNow() {
    if (!this.connection || this.busy) return;
    this.busy = true;
    this.testResult = null;
    this.syncNote = "";
    const btn = document.getElementById("erpSync");
    if (btn) {
      btn.disabled = true;
      btn.setAttribute("aria-disabled", "true");
      btn.textContent = "Syncing…";
    }
    const res = await API.postJSON("/api/erp/sync", { connection_id: this.connection.id }).catch(() => ({
      ok: false,
      data: { detail: "The screen couldn't reach the server just now." },
    }));
    this.busy = false;
    if (btn) {
      btn.disabled = false;
      btn.removeAttribute("aria-disabled");
      btn.innerHTML = `<i class="ti ti-refresh" aria-hidden="true"></i>Sync now`;
    }
    this.syncNote = this.actionNote(res.ok, res.data || {}, "Sync finished", "The sync did not run");
    await this.loadAll();
  },

  async retry(id) {
    if (this.busy) return;
    this.busy = true;
    this.syncNote = `<div class="cell-muted" style="margin-top:10px;font-size:12.5px;">Retrying run ${this.esc(id)}…</div>`;
    const noteBox = document.getElementById("erpSyncNote");
    if (noteBox) noteBox.innerHTML = this.syncNote;
    const res = await API.postJSON(`/api/erp/runs/${encodeURIComponent(id)}/retry`, {}).catch(() => ({
      ok: false,
      data: { detail: "The screen couldn't reach the server just now." },
    }));
    this.busy = false;
    this.syncNote = this.actionNote(res.ok, res.data || {}, "Retry finished", "The retry did not run");
    await this.loadAll();
  },

  /** One sentence under the card for a sync or a retry: what it loaded, or the server's reason it did not. */
  actionNote(ok, data, doneTitle, failTitle) {
    if (!ok) {
      const reason = data.detail || "The ERP connection refused it.";
      return `<div style="margin-top:10px;">${UI.callout("danger", failTitle, this.esc(reason))}</div>`;
    }
    const failed = String(data.status || "").toLowerCase() === "failed";
    const lead = data.run_id !== undefined && data.run_id !== null ? `Run ${this.esc(data.run_id)}: ` : "";
    const counts = this.countsSentence(data.counts);
    const body = `${lead}${counts || "the ERP sent nothing"}.`;
    const hint = failed || counts.includes("rejected") ? " The rows it refused are in the run below." : "";
    return `<div style="margin-top:10px;">${UI.callout(failed ? "danger" : "success", doneTitle, `${body}${this.esc(hint)}`)}</div>`;
  },

  async planChange() {
    const btn = document.getElementById("erpPlanChange");
    this.eventResult = `<div class="cell-muted" style="margin-top:8px;font-size:12.5px;">Asking the ERP to change the plan…</div>`;
    this.drawEventNote();
    if (btn) {
      btn.disabled = true;
      btn.setAttribute("aria-disabled", "true");
    }
    const res = await API.postJSON("/api/erp/events/plan-change", { product_code: "PMP-100", qty_delta: 20 }).catch(() => ({
      ok: false,
      data: { detail: "The screen couldn't reach the server just now." },
    }));
    const data = res.data || {};
    if (!res.ok) {
      this.eventResult = `<div style="margin-top:8px;">${UI.callout("danger", "The ERP event was not applied", this.esc(data.detail || "The ERP refused the change."))}</div>`;
    } else {
      const message = data.message || "The ERP changed the plan.";
      this.eventResult = `<div style="margin-top:8px;">${UI.callout("success", "Plan changed", `${this.esc(message)} <a href="#/mrp">Open MRP</a>`)}</div>`;
    }
    if (btn) {
      btn.disabled = false;
      btn.removeAttribute("aria-disabled");
    }
    this.drawEventNote();
  },

  drawEventNote() {
    const box = document.getElementById("erpEventNote");
    if (box) box.innerHTML = this.eventResult;
  },

  // ---------- expanding a run ----------

  async toggleRun(id) {
    if (this.expanded === id) {
      this.expanded = null;
      this.draw();
      this.focusRun(id);
      return;
    }
    this.expanded = id;
    this.draw();
    this.focusRun(id);
    if (this.records[id]) return;
    try {
      const data = await API.getJSON(`/api/erp/runs/${encodeURIComponent(id)}`);
      this.records[id] = { records: Array.isArray(data.records) ? data.records : [] };
    } catch {
      this.records[id] = { error: true };
    }
    if (this.expanded === id) {
      this.draw();
      this.focusRun(id);
    }
  },

  focusRun(id) {
    const row = document.querySelector(`tr[data-run="${id.replace(/"/g, '\\"')}"]`);
    if (row) row.focus({ preventScroll: true });
  },

  // ---------- the log's columns, including any entity the server sends that we did not expect ----------

  columns() {
    const known = this.ENTITIES.slice();
    const seen = new Set(known.map(([key]) => key));
    this.runs.forEach((run) => {
      Object.keys((run && run.counts) || {}).forEach((key) => {
        if (!key || seen.has(key)) return;
        seen.add(key);
        known.push([key, this.entityLabel(key)]);
      });
    });
    return known;
  },

  entityLabel(key) {
    const found = this.ENTITIES.find(([k]) => k === key);
    if (found) return found[1];
    const words = String(key || "").replace(/_/g, " ").trim();
    return words ? words.charAt(0).toUpperCase() + words.slice(1) : "—";
  },

  // "item master 16 loaded, 2 updated; bom 40 loaded" — the server's figures, never a total of our own
  countsSentence(counts) {
    const parts = [];
    Object.entries(counts || {}).forEach(([entity, c]) => {
      if (!c || typeof c !== "object") return;
      const bits = [`${this.esc(this.text(c.loaded))} loaded`];
      if (Number(c.updated || 0) !== 0) bits.push(`${this.esc(this.text(c.updated))} updated`);
      if (Number(c.rejected || 0) !== 0) bits.push(`${this.esc(this.text(c.rejected))} rejected`);
      parts.push(`${this.esc(this.entityLabel(entity))} ${bits.join(", ")}`);
    });
    return parts.join("; ");
  },

  // ---------- small helpers ----------

  async wire() {
    const test = document.getElementById("erpTest");
    if (test) test.addEventListener("click", () => this.testConnection());
    const sync = document.getElementById("erpSync");
    if (sync) sync.addEventListener("click", () => this.syncNow());
    const event = document.getElementById("erpPlanChange");
    if (event) event.addEventListener("click", () => this.planChange());

    document.querySelectorAll("tr[data-run]").forEach((row) => {
      row.addEventListener("click", (e) => {
        if (e.target.closest("button, a")) return;
        this.toggleRun(row.dataset.run);
      });
      row.addEventListener("keydown", (e) => {
        if (e.target !== row || (e.key !== "Enter" && e.key !== " ")) return;
        e.preventDefault();
        this.toggleRun(row.dataset.run);
      });
    });
    document.querySelectorAll("[data-retry]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        this.retry(btn.dataset.retry);
      });
    });
  },

  // A count as the server sent it, or a dash when the field is missing.
  text(value) {
    return value === null || value === undefined || value === "" ? "—" : String(value);
  },

  relative(iso) {
    if (!iso) return "never";
    const then = new Date(iso).getTime();
    if (Number.isNaN(then)) return "—";
    const mins = Math.floor((Date.now() - then) / 60000);
    if (mins < 1) return "just now";
    if (mins < 60) return `${mins} min ago`;
    const hours = Math.floor(mins / 60);
    if (hours < 24) return `${hours} h ago`;
    return `${Math.floor(hours / 24)} d ago`;
  },

  exact(iso) {
    if (!iso) return "never";
    const at = new Date(iso);
    if (Number.isNaN(at.getTime())) return "—";
    return at.toLocaleString(AppConfig.currencyLocale, {
      day: "numeric",
      month: "short",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  },
};
