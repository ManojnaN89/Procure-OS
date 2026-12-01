/**
 * Exceptions: one list of everything that is stuck and needs a person (blocked invoices, goods without an order,
 * services not confirmed, approvals past their reminder, decisions waiting, supply promised too late, held stock),
 * nearest deadline first, with the reason, who must act, what they do next, and its working-day age. Rows with no
 * deadline come after them, oldest first. The server shows only the rows this person's roles may see and marks the
 * ones they may act on; a row is closed on its own screen, or here where the case itself is the action (re-check,
 * reassign, close, run a failed job again).
 *
 * Kit: .cx-step, .card-grid/.kpi tiles, .card, .filter-bar, .table-wrap > table.data-table, .pill, .doc-no,
 * UI.kpi/UI.pill/UI.emptyState/UI.loadingState/UI.errorState. The tiles and the kind select filter the one list
 * the server sent; nothing is calculated here. A deadline is shown as its date (the server sends no working days left),
 * compared as text with the server's own date (`as_of`, India time), never with the browser's clock.
 */
const ExceptionsView = {
  rows: [],
  all: [],
  asOf: "",

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  async render(container) {
    this.approvalsPage = typeof Router !== "undefined" && Router.context?.menu?.key === "approvals";
    if (this.approvalsPage && typeof DashKit === "undefined" && document.readyState === "loading") {
      await new Promise((resolve) => document.addEventListener("DOMContentLoaded", resolve, { once: true }));
      if (!container.isConnected) return;
    }
    this.kind = "";
    this.mine = false;
    this.all = [];
    this.rows = [];
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>${this.failedJobs ? "Failed Jobs" : "Exceptions"}</h1>
        </div>
        <div class="page-actions">
          <a class="btn" href="#/decisions"><i class="ti ti-checks" aria-hidden="true"></i>Decisions</a>
        </div>
      </div>
      ${this.approvalsPage ? `<div class="dash-kit" data-approval-exceptions>${UI.loadingState(2, "Loading decisions")}</div>
        <details class="card u-mt-3"><summary>Other exceptions</summary>` : ""}
      <div id="excKpis">${UI.loadingState(2, "Loading the exceptions…")}</div>
      <section class="card" id="excCard">
        <div class="card-head">
          <div>
            <h2 class="card-title">${this.failedJobs ? "Job Failures" : "Stuck Work"}</h2>
            <p class="card-sub" id="excSummary">Loading…</p>
          </div>
        </div>
        <div class="card-body">
          <div id="excTiles"></div>
          <div class="filter-bar" role="group" aria-label="Filter the exceptions">
            <label class="field"><span class="sr-only">Kind</span>
              <select id="excKind" aria-label="Filter by kind"><option value="">All kinds</option></select>
            </label>
            <label class="u-row">
              <input type="checkbox" id="excMine"><span>Only mine</span>
            </label>
          </div>
          <div id="excList">${UI.loadingState(5, "Loading the exceptions…")}</div>
        </div>
      </section>${this.approvalsPage ? "</details>" : ""}`;
    document.getElementById("excKind").addEventListener("change", (e) => { this.kind = e.target.value; this.apply(); this.tiles(); });
    document.getElementById("excMine").addEventListener("change", (e) => { this.mine = e.target.checked; this.apply(); this.tiles(); });
    await this.load();
  },

  async load() {
    const box = document.getElementById("excList");
    if (!box) return;
    const approvalBox = document.querySelector("[data-approval-exceptions]");
    const personal = approvalBox ? DashKit.approvals(API) : null;
    if (personal) void personal.then((queue) => {
      if (!approvalBox.isConnected) return;
      approvalBox.innerHTML = DashKit.section({ title: "Your Decisions",
        context: queue.items.length || !queue.error ? plural(queue.items.length, "decision") : "",
        body: DashKit.workList({ rows: queue.items.map((item) => ({ record: item.record, item: item.doc?.title,
          badge: item.kind_label, reason: item.detail || item.what, owner: item.owner,
          amount: item.value == null ? "" : DashKit.inr(DashKit.paise(item.value)),
          href: item.link?.startsWith("#/") ? item.link : "#/decisions", action: "Review decision" })),
          error: queue.error, empty: "No decisions are waiting for you" }) });
    });
    let data;
    try {
      data = await API.getJSON("/api/exceptions");
    } catch (error) {
      if (box) box.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "the exceptions", error })
        : UI.errorState({ title: "The exceptions could not load", text: "Reload the page to try again." });
      const kpis = document.getElementById("excKpis");
      if (kpis) kpis.innerHTML = "";
      const tiles = document.getElementById("excTiles");
      if (tiles) tiles.innerHTML = "";
      return;
    }
    if (document.getElementById("excList") !== box) return;
    if (personal) {
      const queue = await personal;
      if (!box.isConnected) return;
      const decisions = new Set(queue.items.map((item) => item.link));
      const decisionCases = new Set(["approval", "invoice_authorise", "invoice_approve", "proposal"]);
      data = { ...data, rows: (data.rows || []).filter((row) => !decisionCases.has(row.kind) && !decisions.has(row.link)) };
    }
    const select = document.getElementById("excKind");
    if (select) {
      const present = new Set((data.rows || []).map((r) => r.kind));
      const kinds = (data.kinds || []).filter((k) => present.has(k.key));
      select.innerHTML = `<option value="">All kinds</option>` +
        kinds.map((k) => `<option value="${this.esc(k.key)}">${this.esc(k.title)}</option>`).join("");
      select.value = this.kind;
    }
    this.all = data.rows || [];
    this.rows = this.all;
    this.asOf = data.as_of;
    this.kpis();
    this.tiles();
    this.apply();
  },

  /** One list, filtered here so a tile and the kind select stay in step without a second request. */
  apply() {
    const box = document.getElementById("excList");
    if (!box) return;
    const select = document.getElementById("excKind");
    if (select) select.value = this.kind;
    this.rows = this.all.filter((r) => (!this.kind || r.kind === this.kind) && (!this.mine || r.mine))
      .sort((a, b) => this.order(a, b));
    const summary = document.getElementById("excSummary");
    if (summary) {
      summary.textContent = this.rows.length
        ? `${plural(this.rows.length, "case")}${this.mine ? " assigned to you" : ""}`
        : `No open cases${this.mine ? " assigned to you" : ""}`;
    }
    box.innerHTML = this.rows.length ? this.table() : UI.emptyState({
      title: this.failedJobs ? "No open failed jobs" : this.mine ? "Nothing is stuck on you." : "Nothing is stuck.",
      text: this.failedJobs ? "" : this.mine
        ? "Turn off Only mine to see the other cases, or pick another kind."
        : "Blocked invoices, goods without an order, services not confirmed and decisions that wait appear here.",
      icon: "ti-checks",
    });
    this.wire();
  },

  /** Cases with a deadline first, the least time left at the top; those without one follow, oldest first. */
  deadline(row) {
    const at = Date.parse((row.case || {}).due_at || "");
    return Number.isFinite(at) ? at : Infinity;
  },

  order(a, b) {
    const da = this.deadline(a);
    const db = this.deadline(b);
    if (da !== db) return da - db;
    return (Number(b.age_days) || 0) - (Number(a.age_days) || 0)
      || String(a.since || "").localeCompare(String(b.since || ""))
      || String(a.ref || "").localeCompare(String(b.ref || ""));
  },

  /** The deadline's date, compared with the server's own date (`as_of`) as text; no day count is worked out here. */
  dueDate(row) {
    const raw = String((row.case || {}).due_at || "").slice(0, 10);
    return /^\d{4}-\d{2}-\d{2}$/.test(raw) ? raw : "";
  },

  isOverdue(row) {
    const due = this.dueDate(row);
    return !!(row.case || {}).overdue || (!!due && !!this.asOf && due < String(this.asOf).slice(0, 10));
  },

  isToday(row) {
    return !!this.dueDate(row) && this.dueDate(row) === String(this.asOf || "").slice(0, 10);
  },

  dueWords(row) {
    const due = this.dueDate(row);
    if (!due) return "no deadline";
    if (this.isOverdue(row)) return `overdue, was due ${UI.date(due)}`;
    return this.isToday(row) ? "due today" : `due ${UI.date(due)}`;
  },

  dueCell(row) {
    const due = this.dueDate(row);
    if (!due) return `<span class="cell-muted">No deadline</span>`;
    if (this.isOverdue(row)) return `${UI.pill("Overdue", "blocked")}<div class="cell-muted">due ${UI.date(due)}</div>`;
    return this.isToday(row) ? UI.pill("Due today", "waiting") : this.esc(UI.date(due));
  },

  /** Chips for the busiest kinds; the select still reaches every kind the server sent. */
  tiles() {
    const box = document.getElementById("excTiles");
    if (!box) return;
    const counts = new Map();
    this.all.forEach((row) => {
      const entry = counts.get(row.kind) || { title: row.kind_title, n: 0, mine: 0 };
      entry.n += 1;
      if (row.mine) entry.mine += 1;
      counts.set(row.kind, entry);
    });
    const top = [...counts.entries()]
      .sort((a, b) => b[1].n - a[1].n || String(a[1].title).localeCompare(String(b[1].title)))
      .slice(0, 7);
    if (this.kind && !top.some(([key]) => key === this.kind) && counts.has(this.kind)) {
      top.push([this.kind, counts.get(this.kind)]);
    }
    const mine = this.all.filter((r) => r.mine).length;
    if (!this.all.length) {
      box.innerHTML = "";
      return;
    }
    const chip = (key, title, n, mineN) => `<button type="button" class="chip${this.kind === key ? " is-on" : ""}" data-exc-kind="${this.esc(key)}"
        aria-pressed="${this.kind === key ? "true" : "false"}">${this.esc(title)} <strong>${this.esc(n)}</strong>${mineN ? ` <span class="u-muted">(${this.esc(mineN)} on you)</span>` : ""}</button>`;
    box.innerHTML = `<div class="filter-bar" role="group" aria-label="Show one kind of exception">
      ${chip("", "All kinds", this.all.length, mine)}
      ${top.map(([key, entry]) => chip(key, entry.title, entry.n, entry.mine)).join("")}
    </div>`;
    box.querySelectorAll("[data-exc-kind]").forEach((button) => {
      button.addEventListener("click", () => { this.kind = button.dataset.excKind; this.tiles(); this.apply(); });
    });
  },

  /** The one case to start with: the nearest deadline, else the oldest. The tiles below count the kinds. */
  kpis() {
    const box = document.getElementById("excKpis");
    if (!box) return;
    const next = this.all.slice().sort((a, b) => this.order(a, b))[0];
    box.innerHTML = next ? `<div class="cx-step">
      <div class="cx-step-body">
        <div class="cx-eyebrow">Next up · ${this.esc(this.dueWords(next))}</div>
        <div class="cx-step-title"><strong>${this.esc(next.ref)}</strong><span>${this.esc(next.kind_title)}</span></div>
        <div class="cx-step-sub">${this.esc(next.reason)} · ${this.esc(next.next_step)}</div>
      </div>
      <div class="cx-step-actions"><a class="btn btn-primary" href="${this.esc(next.link)}">Open<i class="ti ti-arrow-right" aria-hidden="true"></i></a></div>
    </div>` : "";
  },

  table() {
    return `<div class="table-wrap">
      <table class="data-table">
        <thead><tr>
          <th scope="col">What</th>
          <th scope="col">Reason</th>
          <th scope="col">Who acts</th>
          <th scope="col">Due</th>
          <th scope="col">Assigned to</th>
          <th scope="col">Next step</th>
          <th scope="col" class="num">Age</th>
          <th scope="col" class="num">Amount</th>
        </tr></thead>
        <tbody>${this.rows.map((r) => this.row(r)).join("")}</tbody>
      </table>
    </div>`;
  },

  row(r) {
    const c = r.case || {};
    const assigned = c.assignee_name
      ? `${this.esc(c.assignee_name)}${c.level ? `<div class="cell-muted">level ${this.esc(c.level)}</div>` : ""}`
      : `<span class="cell-muted">a role</span>`;
    const actions = r.mine && c.task_id ? `
      <div class="u-row u-mt-2">
        ${c.outcomes ? `<button type="button" class="btn btn-sm" data-close="${this.esc(c.task_id)}">Close the case</button>` : ""}
        <button type="button" class="btn btn-sm" data-recheck="${this.esc(c.task_id)}">Check again</button>
        <button type="button" class="btn btn-sm" data-reassign="${this.esc(c.task_id)}">Reassign</button>
        ${r.kind === "job_failed" ? `<button type="button" class="btn btn-sm" data-requeue="${this.esc(c.task_id)}">Run again</button>` : ""}
        ${r.kind === "email_failed" ? `<button type="button" class="btn btn-sm" data-close-email="${this.esc(c.task_id)}">Close the case</button>` : ""}
      </div><div class="u-danger u-text-sm exc-row-error" role="status"></div>` : "";
    return `<tr class="exc-row" data-kind="${this.esc(r.kind)}" data-ref="${this.esc(r.ref)}">
      <td>
        <a class="doc-no" href="${this.esc(r.link)}">${this.esc(r.ref)}</a>
        <div class="cell-muted">${this.esc(r.kind_title)}</div>
      </td>
      <td>${this.esc(r.reason)}</td>
      <td>${this.esc(r.owner)}${r.mine ? ` ${UI.pill("You", "info", { dot: false })}` : ""}</td>
      <td class="nowrap">${this.dueCell(r)}</td>
      <td>${assigned}</td>
      <td>${this.esc(r.next_step)}${actions}</td>
      <td class="num">${this.esc(plural(r.age_days, "working day"))}${r.since ? `<div class="cell-muted">since ${UI.date(r.since)}</div>` : ""}</td>
      <td class="num">${r.amount === null || r.amount === undefined ? `<span class="cell-muted">—</span>` : UI.money(r.amount)}</td>
    </tr>`;
  },

  wire() {
    const box = document.getElementById("excList");
    if (!box) return;
    box.querySelectorAll("[data-close]").forEach((b) => {
      b.addEventListener("click", () => this.closeForm(b, this.rows.find((r) => r.case && String(r.case.task_id) === b.dataset.close)));
    });
    box.querySelectorAll("[data-recheck]").forEach((b) => {
      b.addEventListener("click", () => this.recheck(b));
    });
    box.querySelectorAll("[data-reassign]").forEach((b) => {
      b.addEventListener("click", () => this.reassignForm(b));
    });
    box.querySelectorAll("[data-requeue]").forEach((b) => {
      b.addEventListener("click", async () => {
        const res = await this.send(b, `/api/cases/${encodeURIComponent(b.dataset.requeue)}/requeue`, {});
        if (!res.ok) { this.say(b, res.detail || "The job was not run again."); return; }
        UI.toast("The job was run again.", "success");
        await this.load();
      });
    });
    box.querySelectorAll("[data-close-email]").forEach((b) => {
      b.addEventListener("click", () => this.closeEmailForm(b));
    });
  },

  /** One write: the button is disabled while it runs and comes back after, whatever the answer. */
  async send(button, url, body) {
    button.disabled = true;
    try {
      const res = await API.postJSON(url, body);
      const detail = res.data && typeof res.data.detail === "string" ? res.data.detail : "";
      return { ok: res.ok, detail };
    } catch {
      return { ok: false, detail: "" };
    } finally {
      button.disabled = false;
    }
  },

  /** A failure in words under the row's buttons. */
  say(button, text) {
    const cell = button.closest("td");
    const box = cell ? cell.querySelector(".exc-row-error") : null;
    if (box) box.textContent = text;
    else UI.toast(text, "warning");
  },

  /** A small form under the case's row, so the person stays where they were. */
  formRow(button, html) {
    const tr = button.closest("tr"); // find the row before the button is detached from it
    button.closest("div.u-row")?.remove();
    if (!tr) return null;
    const panel = document.createElement("tr");
    panel.innerHTML = `<td colspan="8"><div class="callout callout-info u-mt-2 u-mb-2">
      <i class="ti ti-info-circle" aria-hidden="true"></i><div>${html}</div></div></td>`;
    tr.after(panel);
    return panel;
  },

  async recheck(button) {
    const res = await this.send(button, `/api/cases/${encodeURIComponent(button.dataset.recheck)}/recheck`, {});
    if (!res.ok) { this.say(button, res.detail || "The check was refused: the case is still stuck."); return; }
    UI.toast("The case is resolved.", "success");
    await this.load();
  },

  async reassignForm(button) {
    let candidates;
    button.disabled = true;
    try {
      candidates = await API.getJSON(`/api/cases/${encodeURIComponent(button.dataset.reassign)}/candidates`);
    } catch {
      this.say(button, "The people who may take this case could not load. Try again.");
      return;
    } finally {
      button.disabled = false;
    }
    if (!candidates.length) {
      this.say(button, "Nobody else may take this case.");
      return;
    }
    const panel = this.formRow(button, `
      <div class="card-title">Move this case</div>
      <div class="u-row u-mt-2">
        <label class="field"><span class="sr-only">Person</span>
          <select id="excTo">${candidates.map((p) => `<option value="${this.esc(p.user_id)}">${this.esc(p.name)}</option>`).join("")}</select>
        </label>
        <label class="field"><span class="sr-only">Why it is moving</span>
          <input id="excWhy" class="u-w-input-lg" placeholder="Why is it moving? (required)">
        </label>
        <button type="button" class="btn btn-primary btn-sm" id="excReassign">Reassign</button>
        <button type="button" class="btn btn-sm" id="excReassignCancel">Cancel</button>
      </div>
      <div id="excReErr" class="u-danger u-text-sm u-mt-2" role="status"></div>`);
    panel.querySelector("#excReassignCancel")?.addEventListener("click", () => panel.remove());
    panel.querySelector("#excReassign")?.addEventListener("click", async (e) => {
      const reason = panel.querySelector("#excWhy").value.trim();
      if (!reason) { panel.querySelector("#excReErr").textContent = "Say why the case is moving."; return; }
      const done = await this.send(e.currentTarget, `/api/cases/${encodeURIComponent(button.dataset.reassign)}/reassign`, {
        to: panel.querySelector("#excTo").value,
        reason,
      });
      if (!done.ok) { panel.querySelector("#excReErr").textContent = done.detail || "The case was not moved."; return; }
      UI.toast("The case was moved.", "success");
      await this.load();
    });
  },

  closeEmailForm(button) {
    const panel = this.formRow(button, `
      <div class="card-title">Close an email that could not be sent</div>
      <p class="cell-muted u-mb-2">Enter a reason to close the case.</p>
      <div class="u-row">
        <label class="field"><span class="sr-only">What was done instead</span>
          <input id="excNote" class="u-w-input-lg" placeholder="What was done instead? (required)">
        </label>
        <button type="button" class="btn btn-primary btn-sm" id="excCloseEmail">Close the case</button>
        <button type="button" class="btn btn-sm" id="excCloseEmailCancel">Cancel</button>
      </div>
      <div id="excEmErr" class="u-danger u-text-sm u-mt-2" role="status"></div>`);
    panel.querySelector("#excCloseEmailCancel")?.addEventListener("click", () => panel.remove());
    panel.querySelector("#excCloseEmail")?.addEventListener("click", async (e) => {
      const note = panel.querySelector("#excNote").value.trim();
      if (!note) { panel.querySelector("#excEmErr").textContent = "Say what was done instead."; return; }
      const res = await this.send(e.currentTarget, `/api/cases/${encodeURIComponent(button.dataset.closeEmail)}/close`, {
        outcome: "handled_otherwise",
        note,
      });
      if (!res.ok) { panel.querySelector("#excEmErr").textContent = res.detail || "The case was not closed."; return; }
      UI.toast("The case is closed.", "success");
      await this.load();
    });
  },

  // A case for a person (a change in the ERP's demand, supply promised too late): say what was done, then it is closed.
  closeForm(button, row) {
    if (!row || !row.case) return;
    const words = {
      reduced: "Order reduced", cancelled: "Order cancelled", kept_for_stock: "Kept for stock",
      expedited: "Supplier asked to deliver earlier", not_possible: "Not possible", returned_to_stock: "Returned to stock",
      kept_for_production: "Kept for production", accepted_late: "Accepted late", bought_elsewhere: "Bought elsewhere",
    };
    const needs = (row.case.note_needed || []).map((o) => (words[o] || o).toLowerCase()).join(" or ");
    const panel = this.formRow(button, `
      <div class="card-title">Close ${this.esc(row.ref)}</div>
      <div class="u-row u-mt-2">
        <label class="field"><span class="sr-only">What was done</span>
          <select id="excOutcome" aria-label="What was done">${(row.case.outcomes || []).map((o) => `<option value="${this.esc(o)}">${this.esc(words[o] || o)}</option>`).join("")}</select>
        </label>
        <label class="field"><span class="sr-only">Note</span>
          <input id="excNote" class="u-w-input-lg" placeholder="Note${needs ? ` (needed for ${needs})` : ""}">
        </label>
        <button type="button" class="btn btn-primary btn-sm" id="excSave">Close the case</button>
        <button type="button" class="btn btn-sm" id="excSaveCancel">Cancel</button>
      </div>
      <div id="excErr" class="u-danger u-text-sm u-mt-2" role="status"></div>`);
    panel.querySelector("#excSaveCancel")?.addEventListener("click", () => panel.remove());
    panel.querySelector("#excSave")?.addEventListener("click", async (e) => {
      const res = await this.send(e.currentTarget, row.case.close_url || `/api/demand/cases/${encodeURIComponent(row.case.task_id)}/close`, {
        outcome: panel.querySelector("#excOutcome").value,
        note: panel.querySelector("#excNote").value,
      });
      if (!res.ok) { panel.querySelector("#excErr").textContent = res.detail || "The case was not closed."; return; }
      UI.toast("The case is closed.", "success");
      await this.load();
    });
  },
};
