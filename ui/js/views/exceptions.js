/**
 * Exceptions: one list of everything that is stuck and needs a person (blocked invoices, goods without an order,
 * services not confirmed, approvals past their reminder, decisions waiting, supply promised too late, held stock),
 * nearest deadline first, with the reason, who must act, what they do next, and its working-day age. Rows with no
 * deadline come after them, oldest first. The server shows only the rows this person's roles may see and marks the
 * ones they may act on; a row is closed on its own screen, or here where the case itself is the action (re-check,
 * reassign, close, run a failed job again).
 *
 * Dates are compared with the server's as_of date. Case writes remain on their service routes.
 */
const ExceptionsView = {
  rows: [],
  all: [],
  asOf: "",

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  async render(container) {
    const { menu, params = {} } = Router.context || {};
    this.approvalsPage = menu?.key === "approvals";
    this.kind = params.kind || "";
    this.mine = params.mine == null ? !this.failedJobs : params.mine === "true";
    this.all = [];
    this.rows = [];
    container.innerHTML = `
      <div class="page-header page-header-row"><h1>${this.failedJobs ? "Failed jobs" : "Exceptions"}</h1>
        <div class="page-actions"><a class="btn" href="#/decisions">Decisions</a></div></div>
      ${this.approvalsPage ? `<div class="dash-kit" data-approval-exceptions>${UI.skeletonRows(2, "Loading decisions")}</div>` : ""}
      <section class="card u-mt-3" id="excCard">
        <div class="card-head"><div><h2 class="card-title">Open cases</h2><p class="card-sub" id="excSummary"></p></div>
          <label class="field"><span class="sr-only">Search cases</span><input type="search" id="excSearch" placeholder="Search cases"></label>
        </div>
        <div class="card-body" id="excFilters"><div id="excScope"></div><div id="excKinds" class="u-mt-2"></div></div>
        <div id="excList">${UI.skeletonRows(6, "Loading exceptions")}</div>
      </section>`;
    const card = container.querySelector("#excCard");
    const search = card.querySelector("#excSearch");
    search.value = params.excSearch || "";
    this.search = search.value;
    UI.bindSearch(search, (value) => {
      this.search = value;
      Router.rememberFilters({ excSearch: value || null });
      this.tableBinding?.search(value);
    });
    UI.bindFilterChips(card.querySelector("#excScope"), (key) => {
      this.mine = key === "mine";
      Router.rememberFilters({ mine: String(this.mine) });
      this.apply();
    });
    UI.bindFilterChips(card.querySelector("#excKinds"), (key) => {
      this.kind = key;
      Router.rememberFilters({ kind: key || null });
      this.apply();
    });
    if (this.approvalsPage) container.querySelector("[data-approval-exceptions]").onclick = (event) =>
      DashKit.preview(event, container);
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
    this.all = data.rows || [];
    this.asOf = data.as_of;
    if (this.kind && !this.all.some((row) => row.kind === this.kind)) this.kind = "";
    this.tiles();
    this.apply();
  },

  apply() {
    const box = document.getElementById("excList");
    if (!box) return;
    box.closest(".card").querySelector("[data-record-preview]")?.remove();
    this.rows = this.all.filter((row) => (!this.kind || row.kind === this.kind) && (!this.mine || row.mine))
      .sort((a, b) => this.order(a, b));
    document.getElementById("excSummary").textContent = plural(this.rows.length, "case");
    box.innerHTML = this.table();
    this.tableBinding = UI.bindTable(box, { onOpen: (key, opener) => this.preview(box.closest(".card"), this.rows[Number(key)], opener) });
    this.tableBinding.search(this.search || "");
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

  dueCell(row) {
    const date = this.dueDate(row);
    return date ? UI.tableText(UI.date(date)) : "&mdash;";
  },

  tiles() {
    const counts = new Map();
    for (const row of this.all) {
      const entry = counts.get(row.kind) || { label: row.kind_title, count: 0 };
      entry.count += 1;
      counts.set(row.kind, entry);
    }
    document.getElementById("excScope").innerHTML = UI.filterChips({ label: "Assignment", items: [
      { key: "mine", label: "Mine", count: this.all.filter((row) => row.mine).length, active: this.mine },
      { key: "all", label: "All", count: this.all.length, active: !this.mine },
    ] });
    document.getElementById("excKinds").innerHTML = UI.filterChips({ label: "Case type", items: [
      { key: "", label: "All types", count: this.all.length, active: !this.kind },
      ...[...counts].map(([key, entry]) => ({ key, ...entry, active: this.kind === key })),
    ] });
  },

  status(row) {
    return this.isOverdue(row) ? UI.statusChip("Overdue", "blocked") :
      this.isToday(row) ? UI.statusChip("Due today", "waiting") : UI.statusChip("Open", "info");
  },

  table() {
    const columns = [
      { key: "case", label: "Case", width: 200 },
      { key: "status", label: "Status", width: 94 },
      { key: "reason", label: "Reason" },
      { key: "owner", label: "Owner", width: 125 },
      { key: "due", label: "Due", width: 102 },
      { key: "age", label: "Age", numeric: true, width: 58 },
      { key: "amount", label: "Amount", numeric: true, width: 112 },
      { key: "actions", label: "", sort: false, width: 148 },
    ];
    const rows = this.rows.map((row, index) => ({
      key: index,
      values: { case: row.kind_title, due: this.dueDate(row), age: row.age_days, amount: row.amount },
      cells: {
        case: UI.recordButton(row.kind_title, row.ref),
        status: this.status(row),
        reason: UI.tableText(DashKit.text(row.reason, { wholeMoney: true })),
        owner: UI.tableText(row.case?.assignee_name || row.owner),
        due: this.dueCell(row),
        age: row.age_days == null ? "&mdash;" : UI.tableText(row.age_days, "num"),
        amount: UI.tableText(UI.wholeMoney(row.amount), "num"),
        actions: (row.link ? `<a class="btn btn-sm btn-ghost" href="${this.esc(row.link)}">Open record</a>` : "") +
          (row.mine && row.case?.task_id ? '<button type="button" class="icon-btn" data-row-open aria-label="More actions"><i class="ti ti-dots" aria-hidden="true"></i></button>' : ""),
      },
    }));
    return UI.dataTable({ label: "Open cases", columns, rows, minWidth: 990, open: true, empty: "No matching cases" });
  },

  preview(host, row, opener) {
    const c = row.case || {};
    const canAct = row.mine && c.task_id;
    const task = this.esc(c.task_id);
    const primary = row.kind === "job_failed" ? `<button type="button" class="btn btn-primary" data-requeue="${task}">Run again</button>` :
      `<button type="button" class="btn btn-primary" data-recheck="${task}">Check again</button>`;
    const more = `<details class="suite-case-actions"><summary><i class="ti ti-dots" aria-hidden="true"></i> More actions</summary><div class="btn-row">
      <button type="button" class="btn btn-sm" data-reassign="${task}">Reassign</button>
      ${row.kind === "job_failed" ? `<button type="button" class="btn btn-sm" data-recheck="${task}">Check again</button>` : ""}
      ${c.outcomes ? `<button type="button" class="btn btn-sm" data-close="${task}">Close case</button>` : ""}
      ${row.kind === "email_failed" ? `<button type="button" class="btn btn-sm" data-close-email="${task}">Close email case</button>` : ""}
    </div></details>`;
    const panel = UI.openPreview(host, { id: "excRecord", title: row.kind_title, number: row.ref, status: this.status(row), href: row.link,
      facets: [["Owner", this.esc(c.assignee_name || row.owner)], ["Role", c.assignee_name ? this.esc(row.owner) : ""],
        ["Due", this.dueCell(row)], ["Age", row.age_days == null ? "" : this.esc(plural(row.age_days, "working day"))],
        ["Amount", UI.money(row.amount, true)], ["Next step", this.esc(UI.displayText(row.next_step))]],
      body: UI.whyDrawer(this.esc(DashKit.text(row.reason))) + '<div data-exc-form></div>',
      footer: canAct ? `<div class="btn-row">${primary}${more}</div><div class="u-danger u-text-sm exc-row-error" role="status"></div>` : "",
    }, { opener });
    if (!canAct) return;
    panel.querySelector("[data-close]")?.addEventListener("click", (event) => this.closeForm(event.currentTarget, row));
    panel.querySelector("[data-recheck]")?.addEventListener("click", (event) => this.recheck(event.currentTarget));
    panel.querySelector("[data-reassign]").addEventListener("click", (event) => this.reassignForm(event.currentTarget));
    panel.querySelector("[data-requeue]")?.addEventListener("click", async (event) => {
      const b = event.currentTarget;
      const res = await this.send(b, `/api/cases/${encodeURIComponent(b.dataset.requeue)}/requeue`, {});
      if (!res.ok) { this.say(b, res.detail || "The job was not run again."); return; }
      UI.toast("The job was run again.", "success");
      await this.load();
    });
    panel.querySelector("[data-close-email]")?.addEventListener("click", (event) => this.closeEmailForm(event.currentTarget));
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

  say(button, text) {
    const box = button.closest(".suite-side")?.querySelector(".exc-row-error");
    if (box) box.textContent = text;
    else UI.toast(text, "warning");
  },

  formRow(button, html) {
    const dialog = button.closest(".suite-side");
    const host = dialog.querySelector("[data-exc-form]");
    host.innerHTML = UI.formSection("", html);
    dialog.querySelector(".suite-side-foot").hidden = true;
    const form = host.firstElementChild;
    form.querySelector("select, input")?.focus();
    form.querySelector("button[id$='Cancel']")?.addEventListener("click", () => {
      dialog.querySelector(".suite-side-foot").hidden = false;
      button.focus();
    });
    return form;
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
    if (!button.isConnected) return;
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
      <div class="u-row">
        <label class="field"><span class="sr-only">What was done instead</span>
          <input id="excNote" class="u-w-input-lg" placeholder="What was done instead? (required)">
        </label>
        <button type="button" class="btn btn-primary btn-sm" id="excCloseEmail">Close case</button>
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
        <button type="button" class="btn btn-primary btn-sm" id="excSave">Close case</button>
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
