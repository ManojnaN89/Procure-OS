/**
 * ERP connection and its sync log: the one system this company pulls master data, stock and the production plan from.
 * Until the client's own API is live it is the simulated connector. The screen says whether that system answers, what
 * the latest sync took in, every run with the rows it left out and why, and lets an ERP administrator sync on demand or
 * pull a failed entity again. Every figure is the server's; nothing here computes one.
 */
const ErpView = {
  ENTITIES: [
    ["item_master", "Item master"],
    ["bom", "Bills of material"],
    ["stock", "Stock on hand"],
    ["open_po", "Open orders"],
    ["production_plan", "Production plan"],
  ],

  connections: [],
  connection: null,
  runs: [],
  run: null, // the run opened at #/erp/<id>, with every row it touched
  runId: null,
  connectionsFailed: false,
  runsFailed: false,
  testResult: null, // { ok, message, checked_at } from the last test
  syncNote: "", // markup under the connection: what a sync did, or why it did not run
  eventResult: "", // markup under the demo event
  busy: false, // a sync is running; it does not stop a retry on another page
  retrying: false,

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  /** The whole screen is the ERP administrator's; without the permission the server refuses every call. */
  mayManage() {
    return typeof Auth !== "undefined" && typeof Auth.can === "function" && Auth.can("erp.manage");
  },

  async render(container, params) {
    this.runId = params && params.id ? String(params.id) : null;
    this.connections = [];
    this.connection = null;
    this.runs = [];
    this.run = null;
    this.testResult = null;
    this.syncNote = "";
    this.eventResult = "";
    const detail = Boolean(this.runId);
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          ${detail ? UI.backLink("#/erp", "ERP connection") : ""}
          <div style="display:flex;align-items:center;gap:var(--space-2);flex-wrap:wrap;">
            <h1>${detail ? `Sync run ${this.esc(this.runId)}` : "ERP connection"}</h1>
            <span id="erpHeaderStatus">${UI.pill(detail ? "Loading" : "Checking", "draft")}</span>
          </div>
          <p>${detail
            ? "Every row this sync pulled, in the order it was written, and what was left out."
            : "The system this company pulls its item master, bills of material, stock and production plan from, and what each sync took in"}</p>
        </div>
        <div class="page-actions" id="erpActions"></div>
      </div>
      <div id="erpBody">${UI.loadingState(detail ? 3 : 5, detail ? "Loading the sync run…" : "Loading the ERP connection…")}</div>`;
    if (detail) await this.loadRun();
    else await this.loadAll();
  },

  // ---------- the connection and its log ----------

  async loadAll() {
    if (!document.getElementById("erpBody")) return; // the person has already gone to another page
    const [connections, runs] = await Promise.allSettled([
      API.getJSON("/api/erp/connections"),
      API.getJSON("/api/erp/runs"),
    ]);
    if (!document.getElementById("erpBody")) return;
    if (this.runId) return; // a run was opened while this read waited: its page owns the body now
    this.connectionsFailed = connections.status === "rejected";
    this.runsFailed = runs.status === "rejected";
    if (connections.status === "rejected" && runs.status === "rejected") {
      this.refused("The ERP connection could not load");
      return;
    }
    this.connections = connections.status === "fulfilled" && Array.isArray(connections.value) ? connections.value : [];
    this.connection = this.connections[0] || null;
    const all = runs.status === "fulfilled" && Array.isArray(runs.value) ? runs.value : [];
    const start = (run) => {
      const at = Date.parse(run?.started_at || "");
      return Number.isNaN(at) ? 0 : at;
    };
    // newest first, and only this connection's runs (a company has one today; the filter keeps it honest if it gets two)
    this.runs = all
      .filter((run) => !this.connection || run.connection_id === undefined || run.connection_id === this.connection.id)
      .slice()
      .sort((a, b) => start(b) - start(a));
    this.drawList();
  },

  async loadRun() {
    const wanted = this.runId;
    let detail = null;
    try {
      detail = await API.getJSON(`/api/erp/runs/${encodeURIComponent(wanted)}`);
    } catch {
      detail = null;
    }
    if (!document.getElementById("erpBody") || this.runId !== wanted) return; // another page, or another run, opened
    this.run = detail;
    this.drawRun();
  },

  /** Neither the connection nor the log answered: say who may open this screen, not just "failed". */
  refused(title) {
    const box = document.getElementById("erpBody");
    const status = document.getElementById("erpHeaderStatus");
    if (status) status.innerHTML = UI.pill("Unavailable", "blocked");
    if (!box) return;
    const text = this.mayManage()
      ? "Reload the page to try again. If it still fails, the platform logs say why."
      : "Only the ERP administrator may open this screen.";
    box.innerHTML = UI.errorState({ title, text });
  },

  drawList() {
    if (this.runId) return; // a sync that finished after a run was opened never paints the list over that run
    const box = document.getElementById("erpBody");
    if (!box) return;
    const status = document.getElementById("erpHeaderStatus");
    if (status) {
      status.innerHTML = this.connectionsFailed
        ? UI.pill("Unavailable", "blocked")
        : this.connection
          ? this.statusPill(this.connection.status)
          : UI.pill("Not connected", "draft");
    }
    const actions = document.getElementById("erpActions");
    if (actions) actions.innerHTML = this.connection && this.mayManage()
      ? `<button type="button" class="btn" id="erpTest"><i class="ti ti-plug-connected" aria-hidden="true"></i>Test connection</button>
         <button type="button" class="btn btn-primary" id="erpSync"><i class="ti ti-refresh" aria-hidden="true"></i>Sync now</button>`
      : "";
    if (this.connectionsFailed && !this.runsFailed) {
      box.innerHTML = UI.errorState({
        title: "The ERP connection could not load",
        text: "The sync log is below, but the connection itself did not answer. Reload the page to try again.",
      }) + this.syncLogCard();
      return;
    }
    if (!this.connection) {
      box.innerHTML = UI.emptyState({
        title: "No ERP connection yet",
        text: "An ERP administrator adds one in the company's setup; the demo company is made with a simulated one.",
        icon: "ti-plug-connected",
      });
      return;
    }
    const parts = [this.connectionCard(), this.latestCard(), this.syncLogCard()];
    // the demo's "change made in the ERP" is a test tool, not the page's job: it sits below the connection's own record
    if (this.mayManage()) parts.push(this.planChangeCard());
    box.innerHTML = parts.join("");
    this.wireList();
  },

  // ---------- the connection ----------

  connectionCard() {
    const c = this.connection;
    const simulated = c.simulated ?? c.kind === "simulated";
    const kind = simulated ? "Simulated" : this.word(c.kind);
    return UI.card({
      title: `${this.esc(c.system || "ERP")} ${UI.pill(kind, simulated ? "info" : "done", { dot: false })}`,
      sub: this.esc(c.name && c.name !== c.system ? c.name : "The company's ERP connection"),
      body: `
        <dl class="facts">
          <div><dt>Status</dt><dd>${this.statusPill(c.status)}</dd></div>
          <div><dt>Schedule</dt><dd>${this.esc(c.schedule || "—")}</dd></div>
          <div><dt>Last sync</dt><dd>${this.lastSync(c.last_sync_at)}</dd></div>
        </dl>
        <p class="help">The ERP is read here, never written to. A sync pulls the five entities below; a row it refuses is listed in the log with the reason.</p>
        ${this.testResultHtml()}
        ${this.syncNote}`,
      foot: this.mayManage()
        ? ""
        : UI.callout("info", "Read only", "An ERP administrator runs a sync and tests the connection."),
    });
  },

  statusPill(status) {
    const key = String(status || "").toLowerCase();
    const tone = ["connected", "ok", "active", "live"].includes(key)
      ? "done"
      : ["error", "failed", "down", "disconnected"].includes(key)
        ? "blocked"
        : "waiting";
    return UI.pill(this.word(key || "unknown"), tone);
  },

  lastSync(iso) {
    if (!iso) return `<span class="cell-muted">never</span>`;
    return `${this.esc(this.relative(iso))}<div class="help">${this.esc(this.exact(iso))}</div>`;
  },

  testResultHtml() {
    if (!this.testResult) return "";
    const ok = this.testResult.ok === true;
    const message = this.testResult.message || (ok ? "The ERP answered." : "The ERP did not answer.");
    const when = this.testResult.checked_at ? ` Tested ${this.exact(this.testResult.checked_at)}.` : "";
    return `<div style="margin-top:var(--space-3);">${UI.callout(
      ok ? "success" : "danger",
      ok ? "Connection test passed" : "Connection test failed",
      `${this.esc(message)}${this.esc(when)}`,
    )}</div>`;
  },

  // ---------- what the latest run took in ----------

  latestCard() {
    if (this.runsFailed) {
      return UI.card({
        title: "What the latest sync brought in",
        body: UI.errorState({
          title: "The latest sync could not load",
          text: "The connection is available, but its sync history did not answer. Reload the page to try again.",
          compact: true,
        }),
      });
    }
    const latest = this.runs[0] || null;
    const columns = this.entityColumns();
    const cards = columns
      .map(([key, label]) => {
        const counts = latest && latest.counts ? latest.counts[key] : null;
        if (!counts || typeof counts !== "object") {
          return UI.kpi({ label, value: "—", sub: latest ? "not in this run" : "no sync yet" });
        }
        const sub = [`${plural(Number(counts.updated) || 0, "row")} updated`];
        sub.push(Number(counts.rejected || 0) > 0 ? `${plural(Number(counts.rejected), "row")} left out` : "none left out");
        return UI.kpi({
          label,
          value: this.text(counts.loaded),
          sub: sub.join(" · "),
          tone: Number(counts.rejected || 0) > 0 ? "danger" : "",
        });
      })
      .join("");
    const sub = latest
      ? `Run ${this.esc(latest.id)} · ${this.esc(this.relative(latest.started_at))} · loaded, then updated or left out, as the server counted them`
      : "Nothing has been pulled yet, so every entity is empty";
    return UI.card({ title: "What the latest sync brought in", sub, body: `<div class="stat-grid" style="margin:0;">${cards}</div>` });
  },

  // ---------- the sync log ----------

  syncLogCard() {
    if (this.runsFailed) {
      return UI.card({
        title: "Sync log",
        body: UI.errorState({ title: "The sync log could not load", text: "Reload the page to try again." }),
      });
    }
    if (!this.runs.length) {
      return UI.card({
        title: "Sync log",
        body: UI.emptyState({
          title: "No sync has run yet",
          text: this.mayManage()
            ? "Sync now pulls the item master, bills of material, stock on hand, open orders and the production plan."
            : "A sync pulls the item master, bills of material, stock on hand, open orders and the production plan.",
          next: this.mayManage() ? "use Sync now above." : "an ERP administrator starts one.",
          icon: "ti-history",
          compact: true,
        }),
      });
    }
    const rows = this.runs
      .map(
        (run) => `<tr>
          <td><a class="doc-no" href="#/erp/${encodeURIComponent(run.id)}">Run ${this.esc(run.id)}</a></td>
          <td class="nowrap">${this.esc(this.exact(run.started_at))}<div class="help">${this.esc(this.relative(run.started_at))}</div></td>
          <td>${this.esc(this.word(run.trigger))}</td>
          <td>${this.runPill(run.status)}</td>
          <td>${this.esc(this.runSentence(run))}</td>
          <td><a class="btn btn-sm" href="#/erp/${encodeURIComponent(run.id)}">Open</a></td>
        </tr>`,
      )
      .join("");
    return UI.card({
      title: "Sync log",
      sub: "Newest first. Open a run to see every row it touched, and the ones it left out with the reason.",
      body: `<div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>Run</th><th>Started</th><th>Trigger</th><th>Status</th><th>What it did</th><th></th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`,
    });
  },

  runPill(status) {
    const key = String(status || "").toLowerCase();
    const tone = key === "done" ? "done" : key === "failed" ? "blocked" : key === "running" ? "waiting" : "draft";
    return UI.pill(this.word(key || "unknown"), tone);
  },

  /** What a run did in one line: the server's note, with the count of rows left out said in the right number. */
  runSentence(run) {
    const rejected = Object.values(run.counts || {}).reduce((n, counts) => n + Number((counts && counts.rejected) || 0), 0);
    const failed = String(run.status || "").toLowerCase() === "failed";
    if (!failed && rejected) return `${plural(rejected, "row")} left out`;
    return run.note || (failed ? "The run did not finish" : "Every row was taken in");
  },

  // ---------- the demo event ----------

  planChangeCard() {
    if (!this.mayManage()) return "";
    return UI.card({
      title: "A change made in the ERP",
      sub: "Demo: the ERP raises the quantity on its first open production order, and the next MRP run is what sees it",
      body: `
        <p class="help" style="margin:0 0 var(--space-3);">
          This is the inbound direction only: the ERP changes its plan and the platform reads it again. No document is posted back to the ERP.
        </p>
        <button type="button" class="btn" id="erpPlanChange"><i class="ti ti-arrows-diff" aria-hidden="true"></i>Change the plan in the ERP</button>
        ${this.eventResult}`,
    });
  },

  // ---------- one run ----------

  drawRun() {
    const box = document.getElementById("erpBody");
    if (!box) return;
    if (!this.run) {
      const status = document.getElementById("erpHeaderStatus");
      if (status) status.innerHTML = UI.pill("Not found", "blocked");
      box.innerHTML = UI.errorState({
        title: "That sync run was not found",
        text: "It may have been opened from an old link. The sync log lists every run.",
        action: `<a class="btn btn-primary btn-sm" href="#/erp">Back to the sync log</a>`,
      });
      return;
    }
    const run = this.run;
    const status = document.getElementById("erpHeaderStatus");
    if (status) status.innerHTML = this.runPill(run.status);
    const records = Array.isArray(run.records) ? run.records : [];
    const rejected = records.filter((r) => String(r.outcome).toLowerCase() === "rejected").length;
    const ordered = records
      .map((record, index) => ({ record, index }))
      .sort((a, b) => (String(a.record.outcome).toLowerCase() === "rejected" ? 0 : 1) - (String(b.record.outcome).toLowerCase() === "rejected" ? 0 : 1) || a.index - b.index)
      .map(({ record }) => record);
    const counts = this.entityColumns()
      .map(([key, label]) => {
        const c = run.counts ? run.counts[key] : null;
        const value = c && typeof c === "object"
          ? `${this.esc(this.text(c.loaded))} / ${this.esc(this.text(c.updated))} / ${this.esc(this.text(c.rejected))}`
          : `<span class="cell-muted">—</span>`;
        return `<tr><td>${this.esc(label)}</td><td class="num">${value}</td></tr>`;
      })
      .join("");
    box.innerHTML = `
      ${this.runCard(run, rejected)}
      <div id="erpRunNote"></div>
      ${UI.card({
        title: "Rows this run touched",
        sub: `${plural(records.length, "row")}${rejected ? `, ${plural(rejected, "row")} left out; the ones left out come first` : ", none left out"}`,
        body: ordered.length
          ? `<div class="table-wrap">
              <table class="data-table">
                <thead><tr><th>Entity</th><th>Key</th><th>Outcome</th><th>Reason</th></tr></thead>
                <tbody>${ordered.map((record) => this.recordRow(record)).join("")}</tbody>
              </table>
            </div>`
          : UI.emptyState({ title: "This run touched no rows", text: "The ERP sent nothing for the entities it pulled.", compact: true, icon: "ti-inbox" }),
      })}
      ${UI.card({
        title: "Counts by entity",
        sub: "Loaded / updated / left out, as the run recorded them",
        body: `<div class="table-wrap" style="max-width:420px;">
          <table class="data-table">
            <thead><tr><th>Entity</th><th class="num">Loaded / updated / left out</th></tr></thead>
            <tbody>${counts}</tbody>
          </table>
        </div>`,
      })}
      ${UI.decisionBar({
        label: "Sync run actions",
        note: rejected
          ? `${plural(rejected, "row")} ${rejected === 1 ? "was" : "were"} left out. A retry pulls again only the entities they belong to, as a new run.`
          : "Every row this run pulled was taken in; there is nothing to retry.",
        actions: `${rejected && this.mayManage() ? `<button type="button" class="btn btn-primary" id="erpRetry">Retry what was left out</button>` : ""}
                  <a class="btn" href="#/erp">Back to the sync log</a>`,
      })}`;
    const retry = document.getElementById("erpRetry");
    if (retry) retry.addEventListener("click", () => this.retry(run.id));
  },

  runCard(run, rejected) {
    return UI.card({
      title: `Run ${this.esc(run.id)} ${this.runPill(run.status)}`,
      sub: this.esc(this.runSentence(run)),
      body: `<dl class="facts">
          <div><dt>Trigger</dt><dd>${this.esc(this.word(run.trigger))}</dd></div>
          <div><dt>Started</dt><dd>${this.esc(this.exact(run.started_at))}</dd></div>
          <div><dt>Finished</dt><dd>${run.finished_at ? this.esc(this.exact(run.finished_at)) : `<span class="cell-muted">still running</span>`}</dd></div>
          <div><dt>Left out</dt><dd>${rejected ? plural(rejected, "row") : "Nothing"}</dd></div>
        </dl>`,
    });
  },

  recordRow(record) {
    const key = record.key === null || record.key === undefined || record.key === "" ? null : String(record.key);
    return `<tr>
      <td>${this.esc(this.entityLabel(record.entity))}</td>
      <td>${key ? `<span class="doc-no">${this.esc(key)}</span>` : `<span class="cell-muted">—</span>`}</td>
      <td>${this.outcomePill(record.outcome)}</td>
      <td>${record.reason ? this.esc(record.reason) : `<span class="cell-muted">—</span>`}</td>
    </tr>`;
  },

  outcomePill(outcome) {
    const key = String(outcome || "").toLowerCase();
    const tone = key === "loaded" ? "done" : key === "updated" ? "info" : key === "rejected" ? "blocked" : "draft";
    return UI.pill(this.word(key || "unknown"), tone);
  },

  // ---------- actions ----------

  async testConnection() {
    if (!this.connection || this.busy) return;
    const btn = document.getElementById("erpTest");
    this.testResult = null;
    if (btn) {
      btn.disabled = true;
      btn.setAttribute("aria-busy", "true");
    }
    const res = await API.postJSON(`/api/erp/connections/${encodeURIComponent(this.connection.id)}/test`, {}).catch(() => ({
      ok: false,
      data: { detail: "The screen could not reach the server just now." },
    }));
    const data = res.data || {};
    this.testResult = res.ok
      ? { ok: data.ok === true, message: data.message, checked_at: data.checked_at }
      : { ok: false, message: data.detail || "The connection test could not be run." };
    if (btn) {
      btn.disabled = false;
      btn.removeAttribute("aria-busy");
    }
    // redraw so the answer sits under the facts; the button comes back in its resting state
    this.drawList();
  },

  async syncNow() {
    if (!this.connection || this.busy) return;
    this.busy = true;
    this.testResult = null;
    this.syncNote = "";
    const btn = document.getElementById("erpSync");
    if (btn) {
      btn.disabled = true;
      btn.setAttribute("aria-busy", "true");
      btn.innerHTML = `<i class="ti ti-loader" aria-hidden="true"></i>Syncing…`;
    }
    const res = await API.postJSON("/api/erp/sync", { connection_id: this.connection.id }).catch(() => ({
      ok: false,
      data: { detail: "The screen could not reach the server just now." },
    }));
    this.busy = false;
    this.syncNote = this.actionNote(res.ok, res.data || {}, "Sync finished", "The sync did not run");
    if (res.ok) {
      const failed = String((res.data || {}).status || "").toLowerCase() === "failed";
      UI.toast(failed ? "The sync ran, and one entity could not be loaded." : "The ERP sync finished.", failed ? "warning" : "success");
    }
    await this.loadAll();
  },

  async retry(id) {
    if (this.retrying) return;
    this.retrying = true;
    const btn = document.getElementById("erpRetry");
    if (btn) {
      btn.disabled = true;
      btn.setAttribute("aria-busy", "true");
    }
    const res = await API.postJSON(`/api/erp/runs/${encodeURIComponent(id)}/retry`, {}).catch(() => ({
      ok: false,
      data: { detail: "The screen could not reach the server just now." },
    }));
    this.retrying = false;
    if (btn) {
      btn.disabled = false;
      btn.removeAttribute("aria-busy");
    }
    if (!res.ok) {
      this.testResult = null;
      this.runCardNote = UI.callout("danger", "The retry did not run", this.esc((res.data || {}).detail || "The ERP connection refused it."));
      const note = document.getElementById("erpRunNote");
      if (note) note.innerHTML = this.runCardNote;
      return;
    }
    const made = (res.data || {}).run_id;
    if (made === undefined || made === null) {
      UI.toast("The retry ran, but the new run's number was not sent.", "warning");
      Router.go("erp");
      return;
    }
    UI.toast(`Retry finished as run ${made}.`, "success");
    Router.go(`erp/${encodeURIComponent(made)}`);
  },

  /** One sentence under the connection for a sync: what it loaded, or the server's reason it did not. */
  actionNote(ok, data, doneTitle, failTitle) {
    if (!ok) {
      const reason = data.detail || "The ERP connection refused it.";
      return `<div style="margin-top:var(--space-3);">${UI.callout("danger", failTitle, this.esc(reason))}</div>`;
    }
    const failed = String(data.status || "").toLowerCase() === "failed";
    const lead = data.run_id !== undefined && data.run_id !== null ? `Run ${this.esc(data.run_id)}: ` : "";
    const counts = this.countsSentence(data.counts);
    const body = `${lead}${counts || "the ERP sent nothing"}.`;
    const hint = failed || body.includes("left out") ? " The rows it refused are in the log below." : "";
    const link = data.run_id !== undefined && data.run_id !== null
      ? ` <a href="#/erp/${encodeURIComponent(data.run_id)}">Open the run</a>`
      : "";
    return `<div style="margin-top:var(--space-3);">${UI.callout(failed ? "danger" : "success", doneTitle, `${this.esc(body)}${this.esc(hint)}${link}`)}</div>`;
  },

  async planChange() {
    const btn = document.getElementById("erpPlanChange");
    this.eventResult = `<div class="help" style="margin-top:var(--space-2);" role="status">Asking the ERP to change its plan…</div>`;
    this.drawList();
    const again = document.getElementById("erpPlanChange");
    if (again) {
      again.disabled = true;
      again.setAttribute("aria-busy", "true");
    }
    const res = await API.postJSON("/api/erp/events/plan-change", { product_code: "PMP-100", qty_delta: 20 }).catch(() => ({
      ok: false,
      data: { detail: "The screen could not reach the server just now." },
    }));
    const data = res.data || {};
    if (!res.ok) {
      this.eventResult = `<div style="margin-top:var(--space-3);">${UI.callout("danger", "The ERP event was not applied", this.esc(data.detail || "The ERP refused the change."))}</div>`;
    } else {
      const message = data.message || "The ERP changed the plan.";
      this.eventResult = `<div style="margin-top:var(--space-3);">${UI.callout("success", "Plan changed", `${this.esc(message)} <a href="#/mrp">Open MRP</a>`)}</div>`;
    }
    if (btn) {
      btn.disabled = false;
      btn.removeAttribute("aria-busy");
    }
    this.drawList();
  },

  // ---------- wiring ----------

  wireList() {
    const test = document.getElementById("erpTest");
    if (test) test.addEventListener("click", () => this.testConnection());
    const sync = document.getElementById("erpSync");
    if (sync) sync.addEventListener("click", () => this.syncNow());
    const event = document.getElementById("erpPlanChange");
    if (event) event.addEventListener("click", () => this.planChange());
  },

  // ---------- labels and small helpers ----------

  /** The five entities the ERP sends, plus any other the server names, so a new one still shows its own column. */
  entityColumns() {
    const known = this.ENTITIES.slice();
    const seen = new Set(known.map(([key]) => key));
    this.runs.forEach((run) => Object.keys((run && run.counts) || {}).forEach((key) => {
      if (key && !seen.has(key)) {
        seen.add(key);
        known.push([key, this.entityLabel(key)]);
      }
    }));
    if (this.run && this.run.counts) {
      Object.keys(this.run.counts).forEach((key) => {
        if (key && !seen.has(key)) {
          seen.add(key);
          known.push([key, this.entityLabel(key)]);
        }
      });
    }
    return known;
  },

  entityLabel(key) {
    const found = this.ENTITIES.find(([k]) => k === key);
    if (found) return found[1];
    return this.word(key);
  },

  // "item master 16 loaded, 2 updated; bills of material 40 loaded" — the server's figures, never a total of our own
  countsSentence(counts) {
    const parts = [];
    Object.entries(counts || {}).forEach(([entity, c]) => {
      if (!c || typeof c !== "object") return;
      const bits = [`${this.text(c.loaded)} loaded`];
      if (Number(c.updated || 0) !== 0) bits.push(`${this.text(c.updated)} updated`);
      if (Number(c.rejected || 0) !== 0) bits.push(`${this.text(c.rejected)} left out`);
      parts.push(`${this.entityLabel(entity).toLowerCase()} ${bits.join(", ")}`);
    });
    return parts.join("; ");
  },

  text(value) {
    return value === null || value === undefined || value === "" ? "—" : String(value);
  },

  // a stored word as a person reads it: item_master → Item master, retry → Retry
  word(value) {
    const words = String(value ?? "").replace(/_/g, " ").trim();
    return words ? words.charAt(0).toUpperCase() + words.slice(1) : "—";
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
