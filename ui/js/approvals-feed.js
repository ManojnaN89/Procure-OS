/**
 * The one list of decisions waiting for this person (GET /api/approvals). The approval inbox of every approver reads it; the
 * menu badge, the Manager's bell and dashboard card take their number from it too, so they never differ.
 */
const ApprovalsFeed = {
  rows: [],
  tabs: [],
  loaded: false,
  listeners: [],

  /** True for the Manager, whose bell lists these decisions instead of messages. */
  active() {
    return typeof Nav !== "undefined" && Nav.isManager();
  },

  subscribe(fn) {
    this.listeners.push(fn);
    return () => { this.listeners = this.listeners.filter((other) => other !== fn); };
  },

  /** Reads the list again; callers that ask while a read is under way share its answer. */
  refresh() {
    if (this.inflight) return this.inflight;
    const owner = Auth.me;
    this.inflight = API.getJSON("/api/approvals").then((data) => {
      if (Auth.me !== owner) return null;
      this.set(data);
      return data;
    }).catch(() => null) // keep the last numbers
      .finally(() => { this.inflight = null; });
    return this.inflight;
  },

  set(data) {
    this.rows = data.rows;
    this.tabs = data.tabs;
    this.loaded = true;
    Nav.setCounts("approvals", { decisions: this.rows.length || null });
    Notifications.showDecisionCount?.(this.rows.length);
    this.listeners.forEach((fn) => fn(this));
  },

  /** A decision was made here: leave it out at once; the next read confirms. */
  decided(href) {
    this.set({ rows: this.rows.filter((row) => row.href !== href), tabs: this.tabs });
    void this.refresh();
  },

  count() {
    return this.rows.length;
  },
};
