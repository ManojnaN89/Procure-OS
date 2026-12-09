/** The bell, notification history and Focus Mode share the signed-in person's notifications. */
const SEVERITY_COLORS = {
  high: "var(--color-danger)",
  medium: "var(--color-warning)",
  low: "var(--color-primary)",
};

const TYPE_LABELS = {
  exception_flagged: "Exception",
  vendor_risk: "Supplier risk",
  stale_requisition: "Request delayed",
  budget_overrun: "Budget overrun",
  contract_expiring: "Contract expiring",
  autopilot_progress: "Automated action",
  autopilot_stop: "Automated hold",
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
        <div class="notification-heading"><h2>Notifications</h2>
          <button type="button" class="btn btn-ghost btn-sm" data-notif-mark-all>Mark all read</button></div>
        ${UI.filterChips({ label: "Show notifications", items: [
          { key: "all", label: "All", active: true }, { key: "unread", label: "Unread" },
        ] })}
      </div>
      <div id="notifRows" aria-live="polite"></div>
      <a class="notif-dropdown-footer" href="#/notification-history" id="notifViewAllFooter">All notifications</a>`;
    this.dropdown.querySelectorAll("[data-filter-key]").forEach((button) => { button.dataset.notifFilter = button.dataset.filterKey; });
    this.bellBtn.addEventListener("click", () => this.toggleDropdown());
    UI.bindFilterChips(this.dropdown, (key) => this.renderDropdown(key));
    this.dropdown.querySelector("[data-notif-mark-all]").addEventListener("click", async (event) => {
      await this.markAllRead(event.currentTarget);
      if (this.dropdown.classList.contains("open")) this.renderDropdown(this.activeFilter);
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
        if (this.dropdown.classList.contains("open") && !this.markingAll) this.renderDropdown(this.activeFilter, { quiet: true });
      } catch { /* ignore malformed frames */ }
    });
  },

  colorFor(severity) { return Object.hasOwn(SEVERITY_COLORS, severity) ? SEVERITY_COLORS[severity] : "var(--color-text-muted)"; },
  labelFor(type) {
    if (Object.hasOwn(TYPE_LABELS, type)) return TYPE_LABELS[type];
    return String(type || "Notification").replace(/_/g, " ").replace(/^./, (letter) => letter.toUpperCase());
  },

  iconFor(n) {
    const type = n.type || "";
    if (type.startsWith("autopilot")) return "bolt";
    if (type.includes("approv") || type.includes("decision")) return "clipboard-check";
    const record = n.related_id || n.message?.match(UI.documentPattern())?.[0];
    return UI.documentInfo(record)?.icon || "bell";
  },

  rowCopy(n) {
    const message = UI.displayText(n.message, { wholeMoney: true });
    const task = /^(?:New task: )?(.+?) at ([\w-]+): (.+)$/i.exec(message);
    const title = task ? `${task[1]} · ${this.labelFor(n.type === "task" ? "needs_attention" : n.type)}` : message;
    const detail = [task && `${task[2]} · ${task[3]}`, n.detail?.trim()].filter((text) => text && text !== n.message);
    return `<span class="notification-message">${UI.documentText(title)}</span>
      ${detail.length ? `<span class="notification-detail">${UI.documentText(detail.join(" · "))}</span>` : ""}`;
  },

  dot(n) {
    const color = n.severity === "high" ? "danger" : n.type?.startsWith("autopilot") ? "ai"
      : n.severity === "medium" ? "warning" : "success";
    return `<span aria-hidden="true" style="width:7px;height:7px;border-radius:50%;flex:none;background:var(--color-${color}, var(--color-primary))"></span>`;
  },

  chip(n) {
    const type = n.type || "";
    const ref = n.related_id || n.message?.match(UI.documentPattern())?.[0] || "";
    const prefix = String(ref).split("-")[0];
    const document = ({ RFQ: "RFQ", PO: "PO", REQ: "REQ", PR: "PR", PYR: "PYR", GRN: "GR", SUP: "SUP", INV: "INV", PI: "INV" })[prefix];
    if (type.startsWith("autopilot")) return UI.pill("Auto", "info");
    return UI.pill(document || this.labelFor(type), n.severity === "high" ? "blocked" : "draft");
  },

  actionLabel(n) {
    if (/quote.*(ready|received)|rfq.*(reply|response)/.test(n.type)) return "Compare";
    if (/change|hold|risk|exception|overrun/.test(n.type)) return "Review";
    if (/approv|decision/.test(n.type)) return "Review decision";
    return "Open";
  },

  async markAllRead(button) {
    if (this.markingAll) return;
    this.markingAll = true;
    button.disabled = true;
    const label = button.textContent;
    button.textContent = "Marking read…";
    let updated = 0;
    let failed = false;
    try {
      while (true) {
        const rows = await API.listNotifications({ unread_only: true, unresolved_only: false, limit: 50 });
        for (let at = 0; at < rows.length; at += 8) {
          const results = await Promise.allSettled(rows.slice(at, at + 8).map((row) => API.markNotificationRead(row.id)));
          const read = results.filter((result) => result.status === "fulfilled" && result.value?.read).length;
          updated += read;
          if (read !== results.length) throw new Error("Notification unread");
        }
        if (rows.length < 50) break;
      }
    } catch {
      failed = true;
    } finally {
      this.markingAll = false;
      button.disabled = false;
      button.textContent = label;
      void this.refreshUnreadCount();
    }
    UI.toast(failed ? "Some notifications could not be marked read. Try again." :
      updated ? `${plural(updated, "notification")} marked read` : "All notifications are read",
    failed ? "error" : "success");
  },

  /** The Manager's bell counts and lists the decisions waiting for them (the approval inbox's own rows), not messages. */
  decisionBell() {
    return typeof ApprovalsFeed !== "undefined" && ApprovalsFeed.active();
  },

  showDecisionCount(count) {
    if (!this.decisionBell() || !this.badge) return;
    this.unreadCount = count;
    this.updateBadge();
    if (this.dropdown.classList.contains("open")) this.renderDecisions();
  },

  async renderDecisions() {
    const list = this.dropdown.querySelector("#notifRows");
    this.dropdown.querySelector(".notification-heading h2").textContent = "Approvals";
    this.dropdown.querySelector("[data-notif-mark-all]").hidden = true;
    this.dropdown.querySelector(".notif-dropdown-header > :not(.notification-heading)")?.setAttribute("hidden", "");
    const footer = this.dropdown.querySelector("#notifViewAllFooter");
    footer.href = "#/approvals/decisions";
    footer.textContent = "All approvals";
    if (!ApprovalsFeed.loaded) {
      list.innerHTML = UI.loadingState(2, "Loading approvals");
      await ApprovalsFeed.refresh();
    }
    const rows = ApprovalsFeed.rows.slice(0, 12);
    list.innerHTML = rows.length ? rows.map((row, index) => `
      <button type="button" class="notif-row is-unread" data-index="${index}">
        <span aria-hidden="true" style="width:7px;height:7px;border-radius:50%;flex:none;background:var(--color-primary)"></span>
        <span class="notification-copy"><span class="notification-message">${escapeHtml(
          `${row.action} · ${row.doc_no} · ${row.what}${row.value != null ? " · " + UI.compactMoney(row.value) : ""}`)}</span></span>
      </button>`).join("") : UI.emptyState({ title: "Nothing waits for you", compact: true });
    list.querySelectorAll(".notif-row").forEach((button) => button.addEventListener("click", () => {
      const row = rows[Number(button.dataset.index)];
      this.closeDropdown();
      InteractiveElements.navigateTo(row.href);
    }));
  },

  async refreshUnreadCount() {
    if (this.decisionBell()) {
      await ApprovalsFeed.refresh();
      return;
    }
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
    const decisions = this.decisionBell();
    this.bellBtn.setAttribute("aria-label", this.unreadCount ? (decisions ? `Approvals, ${this.unreadCount} waiting` : `Notifications, ${this.unreadCount} unread`)
      : decisions ? "Approvals" : "Notifications");
  },

  toggleDropdown() {
    if (this.dropdown.classList.contains("open")) { this.closeDropdown(); return; }
    FloatingAssistant.close();
    this.dropdown.classList.add("open");
    this.bellBtn.setAttribute("aria-expanded", "true");
    this.renderDropdown("all");
  },

  closeDropdown() {
    this.dropdownRequest = (this.dropdownRequest || 0) + 1;
    this.dropdown.classList.remove("open");
    this.bellBtn.setAttribute("aria-expanded", "false");
  },

  async renderDropdown(filter = "all", { quiet = false } = {}) {
    if (this.decisionBell()) return this.renderDecisions();
    this.activeFilter = filter;
    const request = this.dropdownRequest = (this.dropdownRequest || 0) + 1;
    const unread = filter === "unread";
    const list = this.dropdown.querySelector("#notifRows");
    this.dropdown.querySelectorAll("[data-notif-filter]").forEach((button) => {
      const selected = button.dataset.notifFilter === filter;
      button.classList.toggle("is-on", selected);
      button.setAttribute("aria-pressed", String(selected));
    });
    if (!quiet) list.innerHTML = UI.loadingState(2, "Loading notifications");
    let rows;
    try {
      rows = await API.listNotifications({ unread_only: unread, unresolved_only: unread, limit: 12 });
    } catch {
      if (request === this.dropdownRequest) list.innerHTML = UI.errorState({ title: "Notifications could not load" });
      return;
    }
    if (request !== this.dropdownRequest) return;
    list.innerHTML = rows.length ? rows.map((n) => `
      <button type="button" class="notif-row${!n.read && !n.resolved ? " is-unread" : ""}" data-id="${escapeHtml(n.id)}">
        ${this.dot(n)}
        <span class="notification-copy">${this.rowCopy(n)}</span>
        <span class="notif-row-time">${escapeHtml(topbarWhen(n.created_at))}${!n.read && !n.resolved ? '<span class="sr-only">, unread</span>' : ""}</span>
      </button>`).join("") : UI.emptyState({ title: unread ? "No unread notifications" : "No notifications yet", compact: true });

    list.querySelectorAll(".notif-row").forEach((row, index) => {
      row.addEventListener("click", () => this.handleClick(rows[index]));
    });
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

    if (!n.read && n.id != null) void API.markNotificationRead(n.id).then(() => this.refreshUnreadCount()).catch(() => {});
    if (n.link?.startsWith("#/track/")) {
      InteractiveElements.navigateTo(n.link);
      return;
    }

    if (typeof FocusMode !== "undefined" && FocusMode.active) {
      const { text, agent } = this._focusModePrompt(n);
      Conversation.send(text, { agent });
      return;
    }

    if (n.link?.startsWith("#/") && !Router.resolve(n.link).restricted) {
      InteractiveElements.navigateTo(n.link);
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
