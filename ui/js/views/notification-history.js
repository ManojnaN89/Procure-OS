/**
 * Notification history: every notice the system raised for this person, resolved or not, with the two things they can do
 * here: mark it read, or resolve it. Opening a row goes to the record it is about.
 *
 * A13a kit: .page-header/.page-actions, .card, .filter-bar/.chip, .attention-row, .pill, UI.pill/UI.emptyState/
 * UI.loadingState/UI.errorState. Everything comes from /api/notifications; read and resolve call the notification's own
 * endpoints. The screen invents no figure and no kind: the kinds are the ones the rows carry.
 */
const NotificationHistoryView = {
  rows: [],

  LABELS: {
    exception_flagged: "Exception",
    vendor_risk: "Supplier risk",
    stale_requisition: "Stuck request",
    budget_overrun: "Budget overrun",
    contract_expiring: "Contract near its end",
    alert: "Alert",
    task: "Task",
  },

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  async render(container) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Notifications</h1>
          <p>Every notice the system raised for you, resolved and unresolved. Open one to go to its record, mark it read,
             or resolve it once it needs nothing more.</p>
        </div>
        <div class="page-actions"><a class="btn btn-sm" href="#/dashboard"><i class="ti ti-layout-dashboard" aria-hidden="true"></i>Dashboard</a></div>
      </div>
      <div class="card">
        <div class="card-head">
          <div>
            <h2 class="card-title">All notifications</h2>
            <p class="card-sub" id="nhSummary">Loading…</p>
          </div>
        </div>
        <div class="card-body">
          <div class="filter-bar" role="group" aria-label="Filter the notifications">
            <label class="field" style="margin:0;"><span class="sr-only">Type</span>
              <select id="typeFilter" aria-label="Type"><option value="">All types</option></select>
            </label>
            <label class="field" style="margin:0;"><span class="sr-only">Status</span>
              <select id="statusFilter" aria-label="Status">
                <option value="all">All</option>
                <option value="unresolved" selected>Unresolved</option>
                <option value="resolved">Resolved</option>
                <option value="unread">Unread</option>
              </select>
            </label>
          </div>
          <div id="historyList">${UI.loadingState(5, "Loading the notifications…")}</div>
        </div>
      </div>`;

    document.getElementById("typeFilter").addEventListener("change", () => this.draw());
    document.getElementById("statusFilter").addEventListener("change", () => this.draw());
    await this.load();
  },

  async load() {
    const list = document.getElementById("historyList");
    if (!list) return;
    let rows;
    try {
      rows = await API.listNotifications({ limit: 200, unresolved_only: false });
    } catch {
      if (list) list.innerHTML = UI.errorState({ title: "The notifications could not load", text: "Reload the page to try again." });
      const summary = document.getElementById("nhSummary");
      if (summary) summary.textContent = "The notifications could not load.";
      return;
    }
    if (!document.getElementById("historyList")) return;
    this.rows = Array.isArray(rows) ? rows : [];
    const select = document.getElementById("typeFilter");
    const kinds = [...new Set(this.rows.map((n) => n.type))].sort();
    select.innerHTML = `<option value="">All types</option>` +
      kinds.map((k) => `<option value="${this.esc(k)}">${this.esc(this.label(k))}</option>`).join("");
    this.draw();
  },

  label(kind) {
    if (this.LABELS[kind]) return this.LABELS[kind];
    const words = String(kind || "").replace(/_/g, " ");
    return words ? words.charAt(0).toUpperCase() + words.slice(1) : "Notice";
  },

  shown() {
    const type = document.getElementById("typeFilter").value;
    const status = document.getElementById("statusFilter").value;
    return this.rows.filter((n) => {
      if (type && n.type !== type) return false;
      if (status === "unresolved" && n.resolved) return false;
      if (status === "resolved" && !n.resolved) return false;
      if (status === "unread" && n.read) return false;
      return true;
    });
  },

  draw() {
    const list = document.getElementById("historyList");
    if (!list) return;
    const rows = this.shown();
    const summary = document.getElementById("nhSummary");
    if (summary) {
      summary.textContent = rows.length
        ? `${plural(rows.length, "notice")} shown of ${plural(this.rows.length, "notice")}. Newest first.`
        : `No notice of ${this.rows.length ? "this filter" : "any kind"} yet.`;
    }
    if (!rows.length) {
      list.innerHTML = UI.emptyState({
        title: this.rows.length ? "No notices match this filter" : "No notices yet",
        text: this.rows.length ? "Choose another type or status to see more notices." : "A notice the system raises for you appears here.",
        icon: "ti-bell",
      });
      return;
    }
    list.innerHTML = `<div style="display:flex;flex-direction:column;gap:var(--space-2);" role="list">
      ${rows.map((n) => this.row(n)).join("")}
    </div>`;
    list.querySelectorAll(".nh-open").forEach((el) => {
      el.addEventListener("click", () => {
        const n = this.rows.find((r) => String(r.id) === el.dataset.id);
        if (n) Notifications.handleClick(n);
      });
    });
    list.querySelectorAll('.nh-open[role="button"]').forEach((el) => {
      el.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          el.click();
        }
      });
    });
    list.querySelectorAll("[data-read]").forEach((b) => {
      b.addEventListener("click", (e) => { e.stopPropagation(); this.markRead(b.dataset.read); });
    });
    list.querySelectorAll("[data-resolve]").forEach((b) => {
      b.addEventListener("click", (e) => { e.stopPropagation(); this.resolve(b.dataset.resolve); });
    });
  },

  row(n) {
    const tone = n.severity === "high" ? "blocked" : n.severity === "medium" ? "waiting" : "info";
    const state = n.resolved ? UI.pill("Resolved", "done", { dot: false }) : n.read ? UI.pill("Read", "draft", { dot: false }) : UI.pill("Unread", "waiting", { dot: false });
    return `<article class="attention-row" role="listitem" style="align-items:flex-start;flex-wrap:wrap;">
      <div class="attention-row-icon" aria-hidden="true"><i class="ti ti-bell"></i></div>
      <div class="attention-row-body nh-open" data-id="${this.esc(n.id)}" role="button" tabindex="0" style="cursor:pointer;">
        <div style="display:flex;gap:var(--space-2);align-items:center;flex-wrap:wrap;margin-bottom:2px;">
          ${UI.pill(this.label(n.type), tone, { dot: false }).replace('class="pill', 'style="text-transform:none;letter-spacing:0;" class="pill')}${state}
        </div>
        <div class="attention-row-msg">${this.esc(n.message)}</div>
        <div class="cell-muted" style="font-size:var(--text-xs);margin-top:2px;">${formatDate(n.created_at)}${n.resolved_at ? ` · resolved ${formatDate(n.resolved_at)}` : ""}</div>
      </div>
      <div class="btn-row" style="margin-left:auto;">
        ${n.read || n.resolved ? "" : `<button type="button" class="btn btn-sm" data-read="${this.esc(n.id)}">Mark read</button>`}
        ${n.resolved ? "" : `<button type="button" class="btn btn-sm" data-resolve="${this.esc(n.id)}">Resolve</button>`}
        <button type="button" class="btn btn-sm nh-open" data-id="${this.esc(n.id)}">Open</button>
      </div>
    </article>`;
  },

  async markRead(id) {
    try {
      const out = await API.markNotificationRead(id);
      if (!out || out.error) throw new Error("Notification not found");
    } catch {
      UI.toast("The notification was not marked read.", "danger");
      return;
    }
    const row = this.rows.find((r) => String(r.id) === String(id));
    if (row) row.read = true;
    if (typeof Notifications !== "undefined") Notifications.refreshUnreadCount();
    this.draw();
  },

  async resolve(id) {
    try {
      const out = await API.resolveNotification(id);
      if (!out || out.error) throw new Error("Notification not found");
    } catch {
      UI.toast("The notification was not resolved.", "danger");
      return;
    }
    const row = this.rows.find((r) => String(r.id) === String(id));
    if (row) { row.resolved = true; row.resolved_at = new Date().toISOString(); }
    if (typeof Notifications !== "undefined") Notifications.refreshUnreadCount();
    this.draw();
  },
};

