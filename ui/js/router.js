/**
 * Minimal hash router. Each view module exposes render(container, params).
 * This keeps one shared shell (sidebar/topbar/floating assistant) instead
 * of duplicating that markup across separate HTML pages.
 */
const Router = {
  routes: {
    "my-work": WorkspacePage, // the home: what waits on this person
    decisions: DecisionsView, // the one inbox of everything waiting for their decision
    dashboard: Dashboard,
    "control-tower": ControlTowerView,
    exceptions: ExceptionsView,
    rfqs: RfqsView,
    requisitions: RequisitionsView,
    vendors: VendorsView,
    inventory: InventoryView,
    "material-requests": MaterialRequestsView,
    erp: ErpView,
    mrp: MrpView,
    "plan-tracker": PlanTrackerView,
    items: ItemsView,
    boms: BomsView,
    locations: LocationsView,
    "store-check": StoreCheckView,
    shortages: ShortagesView,
    demand: DemandView,
    "purchase-orders": PurchaseOrdersView,
    receiving: ReceivingView,
    returns: ReturnsView,
    services: ServicesView,
    "receive-without-order": UnorderedView,
    invoices: InvoicesView,
    payments: PaymentsView,
    reconciliation: ReconciliationView,
    close: CloseView,
    contracts: ContractsView,
    assistant: AssistantPageView,
    trail: TrailPageView,
    help: GuideMeView,
    settings: SettingsView,
    setup: SetupView, // the setup checklist over readiness (WP2)
    "notification-history": NotificationHistoryView,
    emails: EmailsView, // development only (dev-switch.js)
  },

  currentView: null,

  init() {
    window.addEventListener("hashchange", () => this.handle());
    this.handle();
  },

  go(route) {
    window.location.hash = `#/${route}`;
  },

  handle() {
    // the app opens on the person's own work; #/dashboard is still there for the figures
    const hash = window.location.hash.replace(/^#\//, "") || "my-work";
    const [route, id] = hash.split("/");
    const view = this.routes[route] || WorkspacePage;

    if (this.currentView && this.currentView.unmount) this.currentView.unmount();
    this.currentView = view;

    document.querySelectorAll(".nav-item").forEach((el) => {
      const on = el.dataset.route === route;
      el.classList.toggle("active", on);
      if (on) el.setAttribute("aria-current", "page");
      else el.removeAttribute("aria-current");
    });
    if (typeof Nav !== "undefined") Nav.reveal(route); // the group the page belongs to, with its item in view
    if (window.MobileNav) MobileNav.close(); // a phone drawer closes once a page is chosen

    const container = document.getElementById("appContent");
    // the business date is read again on every page, so a screen left open past midnight (or a company whose date
    // moved) never defaults a date from yesterday
    const turn = (this.turn = (this.turn || 0) + 1);
    // the old page goes at once: its buttons must not stay live under the new address while the date is fetched
    container.innerHTML = UI.loadingState(4, "Loading…");
    const dated = typeof TopBar !== "undefined" && TopBar.businessDate ? TopBar.businessDate() : Promise.resolve();
    Promise.resolve(dated)
      .then(() => (this.turn === turn && this.currentView === view ? view.render(container, id ? { id } : {}) : null))
      .then(() => {
        if (this.currentView !== view) return;
        ExportList.attach(route, id);
        ListSearch.attach(route, id);
        this.title();
      })
      .catch((err) => console.error(err)); // a page that failed to draw shows its own message
  },

  /** The browser tab says which screen this is, so two windows are told apart at a glance. */
  title() {
    const heading = document.querySelector("#appContent h1");
    const name = heading ? heading.textContent.trim() : "";
    document.title = name ? `${name} · ProcureOS` : "ProcureOS";
  },
};
