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
 * the server sent; no figure is calculated here except the days left before a case's deadline.
 */
const ExceptionsView = {
  rows: [],
  all: [],
  asOf: "",

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  async render(container) {
    this.kind = "";
    this.mine = false;
    this.all = [];
    this.rows = [];
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Exceptions</h1>
          <p>Everything that is stuck and needs a person. The shortest time left comes first; age is in working days.
             A row opens the screen where it is worked, and “Check again” runs its source once more.</p>
        </div>
        <div class="page-actions">
          <a class="btn btn-primary" href="#/decisions"><i class="ti ti-checks" aria-hidden="true"></i>Decisions</a>
        </div>
      </div>
      <div id="excKpis">${UI.loadingState(4, "Loading the exceptions…")}</div>
      <div id="excTiles"></div>
      <section class="card" id="excCard">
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
      </section>`;
    document.getElementById("excKind").addEventListener("change", (e) => { this.kind = e.target.value; this.apply(); this.tiles(); });
    document.getElementById("excMine").addEventListener("change", (e) => { this.mine = e.target.checked; this.apply(); this.tiles(); });
    await this.load();
  },

  async load() {
    const box = document.getElementById("excList");
    if (!box) return;
    let data;
    try {
      data = await API.getJSON("/api/exceptions");
    } catch {
      if (box) box.innerHTML = UI.errorState({ title: "The exceptions could not load", text: "Reload the page to try again." });
      const kpis = document.getElementById("excKpis");
      if (kpis) kpis.innerHTML = "";
      const tiles = document.getElementById("excTiles");
      if (tiles) tiles.innerHTML = "";
      return;
    }
    if (!document.getElementById("excList")) return; // the person has already gone to another page
    const select = document.getElementById("excKind");
    if (select) {
      select.innerHTML = `<option value="">All kinds</option>` +
        (data.kinds || []).map((k) => `<option value="${this.esc(k.key)}">${this.esc(k.title)}</option>`).join("");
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
      const first = this.rows[0];
      const next = first && this.deadline(first) !== Infinity ? `Closest deadline: ${this.dueWords(first)}. ` : "";
      summary.textContent = this.rows.length
        ? `${plural(this.rows.length, "case")}${this.mine ? " on you" : ""}${this.kind ? " of this kind" : ""}, shortest time left first. ${next}As of ${formatDate(this.asOf)}.`
        : `Nothing is stuck${this.mine ? " on you" : ""} as of ${formatDate(this.asOf)}.`;
    }
    box.innerHTML = this.rows.length ? this.table() : UI.emptyState({
      title: this.mine ? "Nothing is stuck on you." : "Nothing is stuck.",
      text: this.mine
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

  dueWords(row) {
    const raw = (row.case || {}).due_at;
    const at = Date.parse(raw || "");
    if (!Number.isFinite(at)) return "no deadline";
    if ((row.case || {}).overdue || at < Date.now()) return `overdue, was due ${formatDate(raw)}`;
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    const day = new Date(at);
    day.setHours(0, 0, 0, 0);
    const days = Math.round((day - today) / 86400000);
    if (days <= 0) return "due today";
    if (days === 1) return "due tomorrow";
    return `due in ${plural(days, "day")}`;
  },

  dueCell(row) {
    const raw = (row.case || {}).due_at;
    const at = Date.parse(raw || "");
    if (!Number.isFinite(at)) return `<span class="cell-muted">No deadline</span>`;
    if ((row.case || {}).overdue || at < Date.now()) {
      return `${UI.pill("Overdue", "blocked")}<div class="cell-muted">due ${formatDate(raw)}</div>`;
    }
    const words = this.dueWords(row);
    return words === "due today" || words === "due tomorrow"
      ? UI.pill(words === "due today" ? "Due today" : "Due tomorrow", "waiting")
      : `${this.esc(words)}<div class="cell-muted">due ${formatDate(raw)}</div>`;
  },

  /** Tiles for the busiest kinds; the select still reaches every kind the server sent. */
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
    box.innerHTML = `<div class="card-grid" role="group" aria-label="Filter the exceptions by kind">
      <button type="button" class="kpi" data-exc-kind="" aria-pressed="${this.kind ? "false" : "true"}" style="font:inherit;text-align:left;cursor:pointer;">
        <span class="kpi-label">All kinds</span><span class="kpi-value" style="display:block;">${this.all.length}</span>
        <span class="kpi-sub" style="display:block;">${plural(mine, "case")} on you</span></button>
      ${top.map(([key, entry]) => `<button type="button" class="kpi" data-exc-kind="${this.esc(key)}" aria-pressed="${this.kind === key ? "true" : "false"}" style="font:inherit;text-align:left;cursor:pointer;">
        <span class="kpi-label">${this.esc(entry.title)}</span><span class="kpi-value" style="display:block;">${entry.n}</span>
        <span class="kpi-sub" style="display:block;">${entry.mine ? `${plural(entry.mine, "case")} on you` : "none on you"}</span></button>`).join("")}
    </div>`;
    box.querySelectorAll("[data-exc-kind]").forEach((button) => {
      button.addEventListener("click", () => { this.kind = button.dataset.excKind; this.tiles(); this.apply(); });
    });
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
    const next = this.all.slice().sort((a, b) => this.order(a, b))[0];
    box.innerHTML = `${next ? `<div class="cx-step">
      <div class="cx-step-body">
        <div class="cx-eyebrow">Next up - ${this.esc(this.dueWords(next))}</div>
        <div class="cx-step-title"><strong>${this.esc(next.ref)}</strong><span>${this.esc(next.kind_title)}</span></div>
        <div class="cx-step-sub">${this.esc(next.reason)} - ${this.esc(next.next_step)}</div>
      </div>
      <div class="cx-step-actions"><a class="btn btn-sm" href="${this.esc(next.link)}">Open</a></div>
    </div>` : ""}
    <div class="card-grid">
      ${UI.kpi({ label: "Stuck cases", value: String(this.rows.length), sub: `${plural(kinds, "kind")} of work` })}
      ${UI.kpi({ label: "On you", value: String(mine), sub: mine ? "you may act on these" : "none is yours to act on", tone: mine ? "warning" : "" })}
      ${UI.kpi({ label: "Oldest", value: plural(oldest.age_days, "working day"), sub: `${this.esc(oldest.kind_title)}: ${this.esc(oldest.ref)}`, tone: Number(oldest.age_days) >= 8 ? "danger" : "warning" })}
      ${UI.kpi({ label: "With a person", value: String(owned), sub: owned === this.rows.length ? "every case has someone" : `${this.rows.length - owned} wait for a role` })}
    </div>`;
  },

  table() {
    return `<div class="table-wrap">
      <table class="data-table" style="min-width:920px;">
        <thead><tr>
          <th scope="col">What</th>
          <th scope="col">Reason</th>
          <th scope="col">Who acts</th>
          <th scope="col">Time left</th>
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
      <td class="nowrap">${this.dueCell(r)}</td>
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
    const tr = button.closest("tr"); // find the row before the button is detached from it
    button.closest("div.btn-row")?.remove();
    if (!tr) return null;
    const panel = document.createElement("tr");
    panel.innerHTML = `<td colspan="8"><div class="callout callout-info" style="margin:var(--space-2) 0;">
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
