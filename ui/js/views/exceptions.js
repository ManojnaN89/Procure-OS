/**
 * Exceptions: one list of everything that is stuck and needs a person (blocked invoices, goods without an order,
 * services not confirmed, approvals past their reminder, decisions waiting, supply promised too late, held stock),
 * oldest first, with the reason, who must act, what they do next, and its working-day age. The server shows only the
 * rows this person's roles may see and marks the ones they may act on; a row is closed on its own screen, or here where
 * the case itself is the action (re-check, reassign, close, run a failed job again).
 *
 * A13a kit: .page-header/.page-actions, .kpi, .card, .filter-bar, .table-wrap > table.data-table, .pill, .doc-no,
 * UI.kpi/UI.pill/UI.emptyState/UI.loadingState/UI.errorState.
 */
const ExceptionsView = {
  rows: [],

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  async render(container) {
    this.kind = "";
    this.mine = false;
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Exceptions</h1>
          <p>Everything that is stuck and needs a person, oldest first. Age is in working days; a row opens the screen where
             it is worked, and “Check again” runs its source once more.</p>
        </div>
        <div class="page-actions">
          <a class="btn btn-sm" href="#/decisions"><i class="ti ti-checks" aria-hidden="true"></i>Decisions</a>
        </div>
      </div>
      <div id="excKpis"></div>
      <div class="card">
        <div class="card-head">
          <div>
            <h2 class="card-title">Stuck work</h2>
            <p class="card-sub" id="excSummary">Loading…</p>
          </div>
        </div>
        <div class="card-body">
          <div class="filter-bar" role="group" aria-label="Filter the exceptions">
            <label class="field"><span class="sr-only">Kind</span>
              <select id="excKind" aria-label="Filter by kind"><option value="">All kinds</option></select>
            </label>
            <label class="field" style="flex-direction:row;align-items:center;gap:var(--space-2);">
              <input type="checkbox" id="excMine"><span>Only mine</span>
            </label>
          </div>
          <div id="excList">${UI.loadingState(5, "Loading the exceptions…")}</div>
        </div>
      </div>`;
    document.getElementById("excKind").addEventListener("change", (e) => { this.kind = e.target.value; this.load(); });
    document.getElementById("excMine").addEventListener("change", (e) => { this.mine = e.target.checked; this.load(); });
    await this.load(true);
  },

  async load(first) {
    const box = document.getElementById("excList");
    if (!box) return;
    const q = new URLSearchParams();
    if (this.kind) q.set("kind", this.kind);
    if (this.mine) q.set("mine", "true");
    let data;
    try {
      data = await API.getJSON(`/api/exceptions${q.toString() ? `?${q}` : ""}`);
    } catch {
      if (box) box.innerHTML = `<div class="card">${UI.errorState({ title: "The exceptions could not load", text: "Reload the page to try again." })}</div>`;
      return;
    }
    if (!document.getElementById("excList")) return; // the person has already gone to another page
    if (first) {
      const select = document.getElementById("excKind");
      if (select) {
        select.innerHTML = `<option value="">All kinds</option>` +
          data.kinds.map((k) => `<option value="${this.esc(k.key)}">${this.esc(k.title)}</option>`).join("");
      }
    }
    this.rows = data.rows || [];
    this.kpis();
    const summary = document.getElementById("excSummary");
    if (summary) {
      summary.textContent = this.rows.length
        ? `${plural(this.rows.length, "case")}${this.mine ? " on you" : ""}${this.kind ? " of this kind" : ""}, oldest first. As of ${formatDate(data.as_of)}.`
        : `Nothing is stuck${this.mine ? " on you" : ""} as of ${formatDate(data.as_of)}.`;
    }
    box.innerHTML = this.rows.length ? this.table() : `<div class="empty-state">${
      this.mine ? "Nothing is stuck on you." : "Nothing is stuck. Blocked invoices, goods without an order, services not confirmed and decisions that wait appear here."
    }</div>`;
    this.wire();
  },

  kpis() {
    const box = document.getElementById("excKpis");
    if (!box) return;
    if (!this.rows.length) {
      box.innerHTML = "";
      return;
    }
    const mine = this.rows.filter((r) => r.mine).length;
    const oldest = this.rows.reduce((a, b) => (Number(b.age_days) > Number(a.age_days) ? b : a), this.rows[0]);
    const kinds = new Set(this.rows.map((r) => r.kind)).size;
    const owned = this.rows.filter((r) => r.case && r.case.assignee_name).length;
    box.innerHTML = `<div class="stat-grid" style="grid-template-columns:repeat(auto-fit,minmax(190px,1fr));">
      ${UI.kpi({ label: "Stuck cases", value: String(this.rows.length), sub: `${plural(kinds, "kind")} of work` })}
      ${UI.kpi({ label: "On you", value: String(mine), sub: mine ? "you may act on these" : "none is yours to act on", tone: mine ? "warning" : "" })}
      ${UI.kpi({ label: "Oldest", value: plural(oldest.age_days, "working day"), sub: `${this.esc(oldest.kind_title)}: ${this.esc(oldest.ref)}`, tone: Number(oldest.age_days) >= 8 ? "danger" : "warning" })}
      ${UI.kpi({ label: "With a person", value: String(owned), sub: owned === this.rows.length ? "every case has someone" : `${this.rows.length - owned} wait for a role` })}
    </div>`;
  },

  table() {
    return `<div class="table-wrap">
      <table class="data-table" style="min-width:820px;">
        <thead><tr>
          <th scope="col">What</th>
          <th scope="col">Reason</th>
          <th scope="col">Who acts</th>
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
      ? `${this.esc(c.assignee_name)}${c.level ? `<div class="cell-muted">level ${this.esc(c.level)}</div>` : ""}${c.due_at ? `<div class="cell-muted">due ${formatDate(c.due_at)}${c.overdue ? ` ${UI.pill("Overdue", "blocked")}` : ""}</div>` : ""}`
      : `<span class="cell-muted">a role</span>${c.due_at ? `<div class="cell-muted">due ${formatDate(c.due_at)}${c.overdue ? ` ${UI.pill("Overdue", "blocked")}` : ""}</div>` : ""}`;
    const actions = r.mine && c.task_id ? `
      <div class="btn-row" style="margin-top:var(--space-1);flex-wrap:wrap;">
        ${c.outcomes ? `<button type="button" class="btn btn-sm" data-close="${this.esc(c.task_id)}">Close the case</button>` : ""}
        <button type="button" class="btn btn-sm" data-recheck="${this.esc(c.task_id)}">Check again</button>
        <button type="button" class="btn btn-sm" data-reassign="${this.esc(c.task_id)}">Reassign</button>
        ${r.kind === "job_failed" ? `<button type="button" class="btn btn-sm" data-requeue="${this.esc(c.task_id)}">Run again</button>` : ""}
        ${r.kind === "email_failed" ? `<button type="button" class="btn btn-sm" data-close-email="${this.esc(c.task_id)}">Close the case</button>` : ""}
      </div>` : "";
    return `<tr class="exc-row" data-kind="${this.esc(r.kind)}" data-ref="${this.esc(r.ref)}">
      <td>
        <a class="doc-no" href="${this.esc(r.link)}">${this.esc(r.ref)}</a>
        <div class="cell-muted">${this.esc(r.kind_title)}</div>
      </td>
      <td style="overflow-wrap:break-word;">${this.esc(r.reason)}</td>
      <td>${this.esc(r.owner)}${r.mine ? ` ${UI.pill("You", "info", { dot: false })}` : ""}</td>
      <td>${assigned}</td>
      <td style="overflow-wrap:break-word;">${this.esc(r.next_step)}${actions}</td>
      <td class="num">${this.esc(plural(r.age_days, "working day"))}${r.since ? `<div class="cell-muted">since ${formatDate(r.since)}</div>` : ""}</td>
      <td class="num">${r.amount === null || r.amount === undefined ? `<span class="cell-muted">—</span>` : formatCurrency(r.amount)}</td>
    </tr>`;
  },

  wire() {
    const box = document.getElementById("excList");
    if (!box) return;
    box.querySelectorAll("[data-close]").forEach((b) => {
      b.addEventListener("click", () => this.closeForm(b, this.rows.find((r) => r.case && String(r.case.task_id) === b.dataset.close)));
    });
    box.querySelectorAll("[data-recheck]").forEach((b) => {
      b.addEventListener("click", () => this.recheck(b.dataset.recheck));
    });
    box.querySelectorAll("[data-reassign]").forEach((b) => {
      b.addEventListener("click", () => this.reassignForm(b));
    });
    box.querySelectorAll("[data-requeue]").forEach((b) => {
      b.addEventListener("click", async () => {
        const res = await API.postJSON(`/api/cases/${encodeURIComponent(b.dataset.requeue)}/requeue`, {});
        if (!res.ok) { UI.toast(res.data.detail || "The job was not run again.", "danger"); return; }
        UI.toast("The job was run again.", "success");
        await this.load();
      });
    });
    box.querySelectorAll("[data-close-email]").forEach((b) => {
      b.addEventListener("click", () => this.closeEmailForm(b));
    });
  },

  /** A small form under the case's row, so the person stays where they were. */
  formRow(button, html) {
    button.closest("div.btn-row")?.remove();
    const tr = button.closest("tr");
    const panel = document.createElement("tr");
    panel.innerHTML = `<td colspan="7"><div class="callout callout-info" style="margin:var(--space-2) 0;">
      <i class="ti ti-info-circle" aria-hidden="true"></i><div style="flex:1;">${html}</div></div></td>`;
    tr.after(panel);
    return panel;
  },

  async recheck(taskId) {
    const res = await API.postJSON(`/api/cases/${encodeURIComponent(taskId)}/recheck`, {});
    if (!res.ok) { UI.toast(res.data.detail || "The check was refused: the case is still stuck.", "warning"); return; }
    UI.toast("The case is resolved.", "success");
    await this.load();
  },

  async reassignForm(button) {
    let candidates;
    try {
      candidates = await API.getJSON(`/api/cases/${encodeURIComponent(button.dataset.reassign)}/candidates`);
    } catch {
      UI.toast("The people who may take this case could not load.", "danger");
      return;
    }
    const panel = this.formRow(button, `
      <div class="card-title" style="font-size:var(--text-base);">Move this case</div>
      <div class="btn-row" style="margin-top:var(--space-2);flex-wrap:wrap;">
        <label class="field"><span class="sr-only">Person</span>
          <select id="excTo">${candidates.map((p) => `<option value="${this.esc(p.user_id)}">${this.esc(p.name)}</option>`).join("")}</select>
        </label>
        <label class="field" style="flex:1;"><span class="sr-only">Why it is moving</span>
          <input id="excWhy" placeholder="Why is it moving? (required)" style="min-width:240px;">
        </label>
        <button type="button" class="btn btn-primary btn-sm" id="excReassign">Reassign</button>
        <button type="button" class="btn btn-sm" id="excReassignCancel">Cancel</button>
      </div>
      <div id="excReErr" class="cell-muted" style="margin-top:var(--space-2);"></div>`);
    panel.querySelector("#excReassignCancel")?.addEventListener("click", () => panel.remove());
    panel.querySelector("#excReassign")?.addEventListener("click", async () => {
      const done = await API.postJSON(`/api/cases/${encodeURIComponent(button.dataset.reassign)}/reassign`, {
        to: panel.querySelector("#excTo").value,
        reason: panel.querySelector("#excWhy").value,
      });
      if (!done.ok) { panel.querySelector("#excReErr").textContent = done.data.detail || "The case was not moved."; return; }
      UI.toast("The case was moved.", "success");
      await this.load();
    });
  },

  closeEmailForm(button) {
    const panel = this.formRow(button, `
      <div class="card-title" style="font-size:var(--text-base);">Close an email that could not be sent</div>
      <p class="cell-muted" style="margin:var(--space-1) 0 var(--space-2);">Say what was done instead; the case closes on that note.</p>
      <div class="btn-row" style="flex-wrap:wrap;">
        <label class="field" style="flex:1;"><span class="sr-only">What was done instead</span>
          <input id="excNote" placeholder="What was done instead? (required)" style="min-width:280px;">
        </label>
        <button type="button" class="btn btn-primary btn-sm" id="excCloseEmail">Close the case</button>
        <button type="button" class="btn btn-sm" id="excCloseEmailCancel">Cancel</button>
      </div>
      <div id="excEmErr" class="cell-muted" style="margin-top:var(--space-2);"></div>`);
    panel.querySelector("#excCloseEmailCancel")?.addEventListener("click", () => panel.remove());
    panel.querySelector("#excCloseEmail")?.addEventListener("click", async () => {
      const res = await API.postJSON(`/api/cases/${encodeURIComponent(button.dataset.closeEmail)}/close`, {
        outcome: "handled_otherwise",
        note: panel.querySelector("#excNote").value,
      });
      if (!res.ok) { panel.querySelector("#excEmErr").textContent = res.data.detail || "The case was not closed."; return; }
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
      <div class="card-title" style="font-size:var(--text-base);">Close ${this.esc(row.ref)}</div>
      <div class="btn-row" style="margin-top:var(--space-2);flex-wrap:wrap;">
        <label class="field"><span class="sr-only">What was done</span>
          <select id="excOutcome" aria-label="What was done">${(row.case.outcomes || []).map((o) => `<option value="${this.esc(o)}">${this.esc(words[o] || o)}</option>`).join("")}</select>
        </label>
        <label class="field" style="flex:1;"><span class="sr-only">Note</span>
          <input id="excNote" placeholder="Note${needs ? ` (needed for ${needs})` : ""}" style="min-width:260px;">
        </label>
        <button type="button" class="btn btn-primary btn-sm" id="excSave">Close the case</button>
        <button type="button" class="btn btn-sm" id="excSaveCancel">Cancel</button>
      </div>
      <div id="excErr" class="cell-muted" style="margin-top:var(--space-2);"></div>`);
    panel.querySelector("#excSaveCancel")?.addEventListener("click", () => panel.remove());
    panel.querySelector("#excSave")?.addEventListener("click", async () => {
      const res = await API.postJSON(row.case.close_url || `/api/demand/cases/${encodeURIComponent(row.case.task_id)}/close`, {
        outcome: panel.querySelector("#excOutcome").value,
        note: panel.querySelector("#excNote").value,
      });
      if (!res.ok) { panel.querySelector("#excErr").textContent = res.data.detail || "The case was not closed."; return; }
      UI.toast("The case is closed.", "success");
      await this.load();
    });
  },
};
