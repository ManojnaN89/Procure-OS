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
      el.classList.toggle("active", el.dataset.route === route);
    });
    if (typeof Nav !== "undefined") Nav.reveal(route); // a page under More shows where it is

    const container = document.getElementById("appContent");
    Promise.resolve(view.render(container, id ? { id } : {}))
      .then(() => {
        if (this.currentView !== view) return;
        ExportList.attach(route, id);
        ListSearch.attach(route, id);
      })
      .catch((err) => console.error(err)); // a page that failed to draw shows its own message
  },
};
