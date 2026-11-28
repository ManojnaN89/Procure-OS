/**
 * Notification history: every notice the system raised for this person, resolved or not, with the two things they can do
 * here: mark it read, or resolve it. Opening a row goes to the record it is about.
 *
 * A13a kit: .page-header/.page-actions, .card, .filter-bar/.chip, .attention-row, .pill, UI.pill/UI.emptyState/
 * UI.loadingState/UI.errorState. Everything comes from /api/notifications; read and resolve call the notification's own
 * endpoints and the list is read again after either. The screen invents no figure and no kind: the kinds are the ones
 * the rows carry, named by the bell's one vocabulary (`Notifications.labelFor`), here in sentence case.
 */
const NotificationHistoryView = {
  rows: [],

  esc(value) {
    return escapeHtml(value);
  },

  async render(container) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Notifications</h1>
          <p>Every notification the system raised for you, resolved and unresolved. Open one to go to its record, mark it read,
             or resolve it once it needs nothing more.</p>
        </div>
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
            <label class="field u-m-0"><span class="sr-only">Type</span>
              <select id="typeFilter"><option value="">All types</option></select>
            </label>
            <label class="field u-m-0"><span class="sr-only">Status</span>
              <select id="statusFilter">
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
    const type = document.getElementById("typeFilter");
    const keep = type ? type.value : "";
    let rows;
    try {
      rows = await API.listNotifications({ limit: 200, unresolved_only: false });
    } catch (error) {
      if (list) list.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "your notifications", error })
        : UI.errorState({ title: "The notifications could not load", text: "Reload the page to try again." });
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
    if (kinds.includes(keep)) select.value = keep;
    this.draw();
  },

  /** The bell's word for a kind, in sentence case: one vocabulary for the bell and this page. */
  label(kind) {
    if (!kind) return "Notification";
    const words = typeof Notifications !== "undefined" ? Notifications.labelFor(kind) : String(kind).replace(/_/g, " ");
    const lower = words.toLowerCase();
    return lower.charAt(0).toUpperCase() + lower.slice(1);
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
        ? `${plural(rows.length, "notification")} shown of ${plural(this.rows.length, "notification")}. Newest first.`
        : this.rows.length ? "No notification matches this filter." : "No notifications yet.";
    }
    if (!rows.length) {
      list.innerHTML = UI.emptyState({
        title: this.rows.length ? "No notifications match this filter" : "No notifications yet",
        text: this.rows.length ? "Choose another type or status to see more notifications." : "A notification the system raises for you appears here.",
        icon: "ti-bell",
      });
      return;
    }
    list.innerHTML = `<div class="u-stack-sm" role="list">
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
      b.addEventListener("click", (e) => { e.stopPropagation(); this.act(b, "read", b.dataset.read); });
    });
    list.querySelectorAll("[data-resolve]").forEach((b) => {
      b.addEventListener("click", (e) => { e.stopPropagation(); this.act(b, "resolve", b.dataset.resolve); });
    });
  },

  row(n) {
    const tone = n.severity === "high" ? "blocked" : n.severity === "medium" ? "waiting" : "info";
    const state = n.resolved ? UI.pill("Resolved", "done", { dot: false }) : n.read ? UI.pill("Read", "draft", { dot: false }) : UI.pill("Unread", "waiting", { dot: false });
    return `<article class="attention-row" role="listitem">
      <div class="attention-row-icon" aria-hidden="true"><i class="ti ti-bell"></i></div>
      <div class="attention-row-body nh-open" data-id="${this.esc(n.id)}" role="button" tabindex="0" aria-label="Open: ${this.esc(n.message)}">
        <div class="u-row">${UI.pill(this.label(n.type), tone, { dot: false })}${state}</div>
        <div class="attention-row-msg u-mt-2">${this.esc(n.message)}</div>
        <div class="cell-muted u-text-sm">${formatDate(n.created_at)}${n.resolved_at ? ` · resolved ${formatDate(n.resolved_at)}` : ""}</div>
      </div>
      <div class="btn-row">
        ${n.read || n.resolved ? "" : `<button type="button" class="btn btn-sm" data-read="${this.esc(n.id)}">Mark read</button>`}
        ${n.resolved ? "" : `<button type="button" class="btn btn-sm" data-resolve="${this.esc(n.id)}">Resolve</button>`}
        <button type="button" class="btn btn-sm nh-open" data-id="${this.esc(n.id)}">Open</button>
      </div>
    </article>`;
  },

  /** Mark read or resolve one notice, then read the list again so its state and time are the server's. */
  async act(button, what, id) {
    button.disabled = true;
    try {
      const out = await (what === "read" ? API.markNotificationRead(id) : API.resolveNotification(id));
      if (!out || out.error) throw new Error(out && out.error);
    } catch {
      button.disabled = false;
      UI.toast(what === "read" ? "The notification was not marked read. Try again." : "The notification was not resolved. Try again.", "danger");
      return;
    }
    if (typeof Notifications !== "undefined") Notifications.refreshUnreadCount();
    await this.load();
  },
};

