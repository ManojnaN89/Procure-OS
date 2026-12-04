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
  categories: [["all", "All"], ["unread", "Unread"], ["unresolved", "Unresolved"],
    ["autopilot", "Autopilot"], ["suppliers", "Suppliers"], ["approvals", "Approvals"]],
  day: new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }),

  matches(n, category) {
    const type = n.type || "";
    if (category === "unread") return !n.read && !n.resolved;
    if (category === "unresolved") return !n.resolved;
    if (category === "autopilot") return type.startsWith("autopilot");
    if (category === "suppliers") return /supplier|vendor|contract_expiring/.test(type);
    if (category === "approvals") return /approv|decision|reject|send_back/.test(type);
    return true;
  },

  esc(value) {
    return escapeHtml(value);
  },

  async render(container) {
    this.category = "all";
    this.page = 1;
    container.innerHTML = `
      <div class="page-header page-header-row">
        <h1>Notifications</h1>
        ${UI.pageActions('<button type="button" class="btn" data-notification-mark-all>Mark all as read</button>')}
      </div>
      <div class="notification-history">
          <div class="notification-tools">
            <div data-notification-categories></div>
            <div class="filter-bar" role="group" aria-label="Filter the notifications">
            <label class="field u-m-0"><span class="sr-only">Type</span>
              <select id="typeFilter"><option value="">All types</option></select>
            </label>
            <label class="field u-m-0"><span class="sr-only">Status</span>
              <select id="statusFilter">
                <option value="all">All</option>
                <option value="unresolved">Unresolved</option>
                <option value="resolved">Resolved</option>
                <option value="unread">Unread</option>
              </select>
            </label>
            </div></div>
          <p class="cell-muted" id="nhSummary" aria-live="polite">Loading…</p>
          <div id="historyList">${UI.loadingState(5, "Loading the notifications…")}</div>
      </div>`;

    const refilter = () => { this.page = 1; this.draw(); };
    document.getElementById("typeFilter").addEventListener("change", refilter);
    document.getElementById("statusFilter").addEventListener("change", refilter);
    const categories = container.querySelector("[data-notification-categories]");
    UI.bindFilterChips(categories, (key) => {
      this.category = key;
      document.getElementById("statusFilter").value = "all";
      document.getElementById("typeFilter").value = "";
      refilter();
      [...categories.querySelectorAll("button")].find((btn) => btn.dataset.filterKey === key)?.focus({ preventScroll: true });
    });
    container.querySelector("[data-notification-mark-all]").addEventListener("click", async (event) => {
      const button = event.currentTarget;
      await Notifications.markAllRead(button);
      if (button.isConnected) await this.load();
    });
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
    if (!list.isConnected) return;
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
      return this.matches(n, this.category);
    });
  },

  draw() {
    const list = document.getElementById("historyList");
    if (!list) return;
    const rows = this.shown();
    const categories = document.querySelector("[data-notification-categories]");
    categories.innerHTML = UI.filterChips({ label: "Notification categories", items: this.categories.map(([key, label]) => ({
      key, label, active: this.category === key, count: key === "unread" ? this.rows.filter((n) => this.matches(n, key)).length : null,
    })) });
    const summary = document.getElementById("nhSummary");
    if (summary) {
      summary.textContent = rows.length
        ? `${plural(rows.length, "notification")} shown · ${this.rows.length} total`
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
    const today = businessToday();
    const yesterday = businessDate(-1);
    const dateKey = (row) => row.created_at && Number.isFinite(Date.parse(row.created_at)) ? this.day.format(new Date(row.created_at)) : "";
    const pageSize = 25;
    const days = Map.groupBy(rows.slice(0, this.page * pageSize), dateKey);
    list.innerHTML = [...days].map(([day, notices]) => {
      const label = day === today ? "Today" : day === yesterday ? "Yesterday" : day ? UI.date(day) : "Date not recorded";
      return `<section class="notification-day"><h2>${this.esc(label)}</h2><div class="notification-day-list" role="list">
        ${notices.map((notice) => this.row(notice, day === today)).join("")}</div></section>`;
    }).join("") + (rows.length > this.page * pageSize ?
      '<button class="btn btn-sm u-mt-3" type="button" data-more-notifications>Show more</button>' : "");
    list.querySelector("[data-more-notifications]")?.addEventListener("click", () => {
      this.page += 1;
      this.draw();
      const first = list.querySelectorAll(".notification-history-row .notification-copy")[(this.page - 1) * pageSize];
      first?.focus();
    });
    list.querySelectorAll(".nh-open").forEach((el) => {
      el.addEventListener("click", () => {
        const n = this.rows.find((r) => String(r.id) === el.dataset.id);
        if (n) Notifications.handleClick(n);
      });
    });
    list.querySelectorAll("[data-read]").forEach((b) => {
      b.addEventListener("click", (e) => { e.stopPropagation(); this.act(b, "read", b.dataset.read); });
    });
    list.querySelectorAll("[data-resolve]").forEach((b) => {
      b.addEventListener("click", (e) => { e.stopPropagation(); this.act(b, "resolve", b.dataset.resolve); });
    });
  },

  row(n, today) {
    const id = this.esc(n.id);
    const state = n.resolved ? "Resolved" : n.read ? "" : "Unread";
    const at = DashKit.dateTime(n.created_at);
    const time = today ? at.split(", ").at(-1) : at;
    return `<article class="notification-history-row${state === "Unread" ? " is-unread" : ""}" role="listitem">
      <span class="u-row">${state === "Unread" ? Notifications.dot(n) : ""}${Notifications.chip(n)}</span>
      <button type="button" class="nh-open notification-copy" data-id="${id}">
        ${Notifications.rowCopy(n)}</button>
      <div class="notification-time"><span>${this.esc(time)}</span>
        ${state ? `<span class="cell-muted">${state}</span>` : ""}</div>
      <div class="notification-actions">
        <button type="button" class="btn btn-sm nh-open" data-id="${id}">${Notifications.actionLabel(n)}</button>
        ${n.resolved ? "" : `<details class="suite-overflow"><summary class="btn btn-sm" aria-label="Notification actions">
          <i class="ti ti-dots" aria-hidden="true"></i></summary><div class="suite-overflow-body">
            ${n.read ? "" : `<button type="button" class="btn btn-sm" data-read="${id}">Mark read</button>`}
            <button type="button" class="btn btn-sm" data-resolve="${id}">Dismiss</button>
          </div></details>`}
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
    void Notifications.refreshUnreadCount();
    const row = this.rows.find((notice) => String(notice.id) === id);
    if (row) {
      row[what === "read" ? "read" : "resolved"] = true;
      this.draw();
    }
    UI.toast(what === "read" ? "Notification marked read" : "Notification resolved", "success");
  },
};

