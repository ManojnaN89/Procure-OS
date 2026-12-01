/** The bell, notification history and Focus Mode share the signed-in person's notifications. */
const SEVERITY_COLORS = {
  high: "var(--color-danger)",
  medium: "var(--color-warning)",
  low: "var(--color-primary)",
};

const TYPE_LABELS = {
  exception_flagged: "EXCEPTION",
  vendor_risk: "HIGH RISK",
  stale_requisition: "STUCK",
  budget_overrun: "BUDGET",
  contract_expiring: "CONTRACT",
  autopilot_progress: "AUTOPILOT",
  autopilot_stop: "AUTOPILOT HOLD",
};

const Notifications = {
  socket: null,
  recent: [], // ring buffer, newest first — mirrors Trail's pattern
  maxBuffer: 30,
  listeners: [],
  unreadCount: 0,

  init() {
    this.bellBtn = document.getElementById("notificationBellBtn");
    this.dropdown = document.getElementById("notifDropdown");
    this.badge = document.getElementById("notificationDot");
    this.dropdown.innerHTML = `
      <div class="notif-dropdown-header">
        <div class="btn-row" role="group" aria-label="Show notifications">
          <button type="button" class="chip" data-notif-filter="unread">Unread</button>
          <button type="button" class="chip" data-notif-filter="all">All</button>
        </div>
      </div>
      <div id="notifRows"></div>
      <a class="notif-dropdown-footer" href="#/notification-history" id="notifViewAllFooter">Notification history</a>`;
    this.bellBtn.addEventListener("click", () => this.toggleDropdown());
    this.dropdown.querySelectorAll("[data-notif-filter]").forEach((button) => {
      button.addEventListener("click", () => this.renderDropdown(button.dataset.notifFilter));
    });
    document.addEventListener("click", (event) => {
      if (!this.dropdown.parentElement.contains(event.target)) this.closeDropdown();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && this.dropdown.classList.contains("open")) {
        this.closeDropdown();
        this.bellBtn.focus();
      }
    });
    this.connect();
    this.refreshUnreadCount();
  },

  subscribe(fn) {
    this.listeners.push(fn);
    return () => { this.listeners = this.listeners.filter((l) => l !== fn); };
  },

  notify(evt) {
    this.listeners.forEach((fn) => fn(evt, this.recent));
  },

  connect() {
    const url = Auth.socketUrl("/ws/notifications");
    try {
      this.socket = new WebSocket(url);
    } catch {
      return;
    }
    // The server pushes only rows newer than those it saw when the socket opened; a row made between the first count
    // and that moment would never arrive, so the count is read again once the socket is open.
    this.socket.addEventListener("open", () => this.refreshUnreadCount());
    this.socket.addEventListener("message", (msg) => {
      try {
        const evt = JSON.parse(msg.data);
        this.recent.unshift(evt);
        if (this.recent.length > this.maxBuffer) this.recent.pop();
        this.refreshUnreadCount();
        if (["autopilot_progress", "autopilot_stop"].includes(evt.type)) {
          UI.toast(evt.message, evt.type === "autopilot_stop" ? "error" : "success", () => this.handleClick(evt));
        }
        this.notify(evt);
      } catch { /* ignore malformed frames */ }
    });
  },

  colorFor(severity) { return Object.hasOwn(SEVERITY_COLORS, severity) ? SEVERITY_COLORS[severity] : "var(--color-text-muted)"; },
  labelFor(type) { return Object.hasOwn(TYPE_LABELS, type) ? TYPE_LABELS[type] : String(type || "Notification").replace(/_/g, " ").toUpperCase(); },

  async refreshUnreadCount() {
    const seq = this.badgeRequest = (this.badgeRequest || 0) + 1;
    try {
      const result = await API.getUnreadNotificationCount();
      if (seq !== this.badgeRequest) return;
      this.unreadCount = result.count || 0;
      this.updateBadge();
    } catch { /* keep the last count */ }
  },

  updateBadge() {
    this.badge.hidden = this.unreadCount === 0;
    this.badge.textContent = this.unreadCount > 99 ? "99+" : this.unreadCount;
    this.bellBtn.setAttribute("aria-label", this.unreadCount ? `Notifications, ${this.unreadCount} unread` : "Notifications");
  },

  toggleDropdown() {
    if (this.dropdown.classList.contains("open")) { this.closeDropdown(); return; }
    FloatingAssistant.close();
    this.dropdown.classList.add("open");
    this.bellBtn.setAttribute("aria-expanded", "true");
    this.renderDropdown("unread");
  },

  closeDropdown() {
    this.dropdownRequest = (this.dropdownRequest || 0) + 1;
    this.dropdown.classList.remove("open");
    this.bellBtn.setAttribute("aria-expanded", "false");
  },

  async renderDropdown(filter) {
    const request = this.dropdownRequest = (this.dropdownRequest || 0) + 1;
    const unread = filter === "unread";
    const list = this.dropdown.querySelector("#notifRows");
    this.dropdown.querySelectorAll("[data-notif-filter]").forEach((button) => {
      const selected = button.dataset.notifFilter === filter;
      button.classList.toggle("is-on", selected);
      button.setAttribute("aria-pressed", String(selected));
    });
    list.innerHTML = UI.loadingState(2, "Loading notifications?");
    let rows;
    try {
      rows = await API.listNotifications({ unread_only: unread, unresolved_only: unread, limit: 20 });
    } catch {
      if (request === this.dropdownRequest) list.innerHTML = UI.errorState({ title: "Notifications could not load" });
      return;
    }
    if (request !== this.dropdownRequest) return;
    list.innerHTML = rows.length ? rows.map((n) => `
      <button type="button" class="notif-row" data-id="${escapeHtml(n.id)}" style="border-left-color:${this.colorFor(n.severity)}">
        <span class="notif-row-top">
          <span class="notif-row-type" style="color:${this.colorFor(n.severity)}">${escapeHtml(this.labelFor(n.type))}</span>
          <span class="notif-row-time">${escapeHtml(topbarWhen(n.created_at))}</span>
        </span>
        <span class="notif-row-msg">${escapeHtml(n.message)}</span>
        ${n.related_id ? `<span class="cell-muted">${escapeHtml(n.related_id)}</span>` : ""}
      </button>`).join("") : UI.emptyState({ title: unread ? "No unread notifications" : "No notifications yet", compact: true });

    list.querySelectorAll(".notif-row").forEach((row, index) => {
      row.addEventListener("click", () => this.handleClick(rows[index]));
    });

    // Reading a page of notifications leaves any unread notifications outside that page in the count.
    const unseen = rows.filter((n) => !n.read && !n.resolved);
    if (unseen.length) {
      await Promise.allSettled(unseen.map((n) => API.markNotificationRead(n.id)));
      this.refreshUnreadCount();
    }
  },

  /**
   * Routes each signal type to whichever surface fits it. When Focus Mode
   * is active, review happens entirely in conversation instead — the
   * assistant explains the item and offers real next-step suggestions
   * (including dismiss/accept, now that both exist as real capabilities),
   * so the whole review-and-resolve loop stays inside Focus Mode without
   * ever navigating out. Outside Focus Mode, behavior is unchanged: read-
   * oriented signals (risk, contract, exception) go straight to the
   * record's detail page, and the one signal with an unambiguous write
   * action (a stuck requisition) opens the Assistant with a decision prompt.
   */
  handleClick(n) {
    this.closeDropdown();
    if (typeof FloatingAssistant !== "undefined") FloatingAssistant.close();
    if (typeof TrailDrawer !== "undefined") TrailDrawer.close();

    if (n.link?.startsWith("#/track/")) {
      if (!n.read) void API.markNotificationRead(n.id).then(() => this.refreshUnreadCount()).catch(() => {});
      InteractiveElements.navigateTo(n.link);
      return;
    }

    if (typeof FocusMode !== "undefined" && FocusMode.active) {
      const { text, agent } = this._focusModePrompt(n);
      Conversation.send(text, { agent });
      return;
    }

    // routed through InteractiveElements.navigateTo() rather than setting
    // window.location.hash directly — a plain hash change while Focus Mode
    // is active re-renders the target page correctly, but that page stays
    // invisible behind Focus Mode's overlay; navigateTo() exits Focus Mode
    // first (only if it's actually on) so the navigation is visible
    switch (n.type) {
      case "vendor_risk":
        InteractiveElements.navigateTo(`#/vendors/${n.related_id}`);
        break;
      case "contract_expiring":
        InteractiveElements.navigateTo(`#/contracts/${n.related_id}`);
        break;
      case "exception_flagged":
        // related_type is either "rfq" or "purchase_order" — routing both
        // to /rfqs previously sent flagged-PO clicks to the wrong page,
        // using a PO id as if it were an RFQ id
        InteractiveElements.navigateTo(
          n.related_type === "purchase_order" ? `#/purchase-orders/${n.related_id}` : `#/rfqs/${n.related_id}`
        );
        break;
      case "stale_requisition":
        InteractiveElements.navigateTo(`#/requisitions/${n.related_id}`);
        break;
      case "budget_overrun":
        Prefill.set(`Why is spend over budget in this category, and what should I do about it? `);
        FloatingAssistant.open();
        break;
      default:
        InteractiveElements.navigateTo("#/dashboard");
    }
  },

  /** The conversational prompt sent when a signal is clicked from inside
   *  Focus Mode — one per type, matching what a real, useful question
   *  about that specific item would look like. */
  _focusModePrompt(n) {
    // Each prompt names the exact record (RFQ #, PO #, vendor #...) and
    // carries the agent that owns it, so the backend doesn't have to guess
    // from the wording. Without this, a flagged-quote Review was routed to
    // the Source-to-Pay Agent, which has no quote tools.
    const id = n.related_id;
    switch (n.type) {
      case "exception_flagged":
        if (n.related_type === "purchase_order") {
          return {
            agent: "source_to_pay",
            text: `Review the flagged purchase order PO #${id}: explain why it was flagged and what I should do. (${n.message})`,
          };
        }
        return {
          agent: "rfq",
          text: `Review the flagged quote on RFQ #${id}: explain why it was flagged, compare it with the other quotes on this RFQ, and recommend what I should do. (${n.message})`,
        };
      case "vendor_risk":
        return {
          agent: "insights",
          text: `Why is vendor #${id} high risk, and what should I do about it? (${n.message})`,
        };
      case "stale_requisition":
        return {
          agent: "requisition",
          text: `Show me requisition #${id}: what it's for, how long it's been pending, and what I should do next.`,
        };
      case "budget_overrun":
        return {
          agent: "insights",
          text: `Why is spend over budget here, which vendors are driving it, and what should I do about it? (${n.message})`,
        };
      case "contract_expiring":
        return {
          agent: "source_to_pay",
          text: `Tell me about contract #${id} that's expiring soon and what my options are. (${n.message})`,
        };
      default:
        return { agent: null, text: `Tell me more about this: ${n.message}` };
    }
  },
};
