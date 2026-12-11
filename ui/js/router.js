/** The work areas route to existing views. Flat hashes still open the same records. */
const Router = {
  routes: {
    "my-work": WorkspacePage,
    dashboard: Dashboard,
    decisions: ApprovalsInbox,
    decision: DecisionPage,
    "control-tower": ControlTowerView,
    exceptions: ExceptionsView,
    rfqs: RfqsView,
    requisitions: RequisitionsView,
    vendors: VendorsView,
    "supplier-checks": SupplierChecksView,
    "finance-suppliers": FinanceSuppliers,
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
    "configuration-company": { render: (...args) => renderConfigurationCompany(...args) },
    "configuration-people": { render: (...args) => renderConfigurationPeople(...args) },
    "configuration-ai-models": AIModelsView,
    "configuration-policies": { render: (...args) => renderConfigurationPolicies(...args) },
    "configuration-email": { render: (root) => renderConfigurationPolicies(root, { email: true }) },
    "configuration-go-live": { render: (...args) => SetupView.render(...args) },
    "company-setup": CompanySetupView,
    "notification-history": NotificationHistoryView,
    emails: EmailsView,
  },

  register(route, view) {
    this.routes[route] = view;
  },

  init(workspace) {
    window.addEventListener("hashchange", () => {
      if (!window.location.hash || window.location.hash.startsWith("#/")) this.handle();
    });
    this.handle(workspace);
  },

  go(route, params = {}) {
    const [path, search] = String(route).replace(/^#?\/?/, "").split("?");
    const query = new URLSearchParams(search);
    const { id, ...filters } = typeof params === "string" ? { id: params } : params || {};
    Object.entries(filters).forEach(([key, value]) => {
      if (value !== null && value !== undefined) query.set(key, value);
    });
    const hash = `#/${path}${id != null ? `/${encodeURIComponent(id)}` : ""}${query.size ? `?${query}` : ""}`;
    if (window.location.hash === hash) this.handle();
    else window.location.hash = hash;
  },

  rememberFilters(values) {
    const [path, search] = window.location.hash.split("?");
    const query = new URLSearchParams(search);
    for (const [key, value] of Object.entries(values)) {
      if (value == null) {
        query.delete(key);
        if (this.context?.params) delete this.context.params[key];
      } else {
        query.set(key, value);
        if (this.context?.params) this.context.params[key] = String(value);
      }
    }
    const hash = `${path || "#/dashboard"}${query.size ? `?${query}` : ""}`;
    if (hash !== window.location.hash) window.history.replaceState(window.history.state, "", hash);
  },

  resolve(hash) {
    const [path, query] = (hash.replace(/^#\//, "") || Nav.home()).split("?");
    const [key, part, record] = path.split("/");
    const params = Object.fromEntries(new URLSearchParams(query));
    if (key === "decision") { // one decision as a full page: #/decision/<type>/<reference>, under Approvals in the menu
      // open to anyone the inbox links here (Finance releasing a block has no Approvals menu); the server shows a decision
      // only while it waits for this person
      const area = Nav.visible?.find((entry) => entry.key === "approvals");
      return { route: "decision", id: record, section: part, params, menu: area, tab: area?.tabs[0], workArea: false };
    }
    if (key === "budgets-period-close" && part === "period-close" && (!params.tab || params.tab === "month")) {
      const area = Nav.visible?.find((entry) => entry.key === "budgets-period-close"); // Finance's Period close menu item
      return { route: "close", section: "month", id: record, params, restricted: !Auth.can("payment.view"),
        menu: area, tab: area?.tabs[0] };
    }
    if (key === "payments" && part === "due" && params.filter === "pay_by" &&
        !Nav.visible?.some((area) => area.key === "payments" && area.tabs.some((tab) => tab.key === "due"))) {
      return { route: "payments", section: "due", params, restricted: !Auth.can("payment.view", "payment.approve") };
    }
    const movedTab = part || params.tab || (key === "quality-holds" ? "holds" : null);
    const destination = Object.hasOwn(MOVED_NAV_TABS[key] || {}, movedTab) ? MOVED_NAV_TABS[key][movedTab] : null;
    if (destination) {
      const [areaKey, tabKey] = Array.isArray(destination) ? destination : [destination, movedTab];
      const area = Nav.visible?.find((entry) => entry.key === areaKey);
      const tab = area?.tabs.find((entry) => entry.key === tabKey);
      if (!tab) {
        if (key === "inventory" && !part && movedTab !== "held") return { route: "inventory", params };
        return { restricted: true, params };
      }
      if (params.tab === movedTab) delete params.tab;
      if (areaKey === "quality-inspection" && params.hold) params.view = "holds";
      const search = new URLSearchParams(params);
      return { ...this.areaContext(area, tab, record, params),
        redirect: Nav.href(area.key, tab, record) + (search.size ? `?${search}` : "") };
    }
    const menu = Nav.visible?.find((area) => area.key === key);
    const oldConfiguration = {
      setup: "go-live", "roles-permissions": "people-roles", "configuration/setup": "go-live",
      "configuration/roles-permissions": "people-roles",
    }[part ? `${key}/${part}` : key];
    if (key === "configuration" && ["company-setup", "help"].includes(part)) {
      return this.resolve(`#/${part}${query ? `?${query}` : ""}`);
    }
    const oldSettings = key === "settings" || key === "configuration" && part === "settings";
    const configTab = oldConfiguration || (oldSettings && (params.tab === "automation" ? "automation"
      : params.tab === "company" || part && !params.tab ? "company" : null));
    if (configTab) {
      const area = Nav.visible?.find((entry) => entry.key === "configuration");
      const tab = area?.tabs.find((entry) => entry.key === configTab);
      return tab ? this.areaContext(area, tab, record, params) : { restricted: true, params };
    }
    if (oldSettings) return { route: "settings", section: params.tab === "deputy" ? "deputy" : "mine", params };
    const moved = {
      "reconciliation/supplier-statements": { trace: ["reconciliation", "trace"], grni: ["reconciliation", "grni"], msme: ["reconciliation", "msme"] },
      payments: { history: ["payments", "runs"] },
      "payments/due": { tds: ["payments", "tds"] },
      "payments/history": { "": ["payments", "runs"] },
      "budgets-period-close/budgets": { stages: ["reports", "flow-stages"], quality: ["reports", "flow-quality"] },
      "budgets-period-close/period-close": { prices: ["budgets-period-close", "prices"] },
    }[part ? `${key}/${part}` : key]?.[params.tab || ""];
    if (moved) {
      const area = Nav.visible?.find((entry) => entry.key === moved[0]);
      const tab = area?.tabs.find((entry) => entry.key === moved[1]);
      if (tab) {
        if (part === "history" || params.tab === "history") params.filter = "finished";
        delete params.tab;
        return this.areaContext(area, tab, record, params);
      }
    }
    if (key === "service-confirmations" && !menu) return { route: "services", id: record, params };
    const named = menu?.tabs.find((tab) => tab.key === part || !part && tab.key === params.tab);
    if (named && !part) delete params.tab;
    if (named || (menu && !part && !Object.hasOwn(this.routes, key))) {
      const tab = named || (key === "material-planning" && menu.tabs.find((entry) => entry.key === "runs")) || menu.tabs[0];
      return this.areaContext(menu, tab, record, params);
    }
    if (/^(?:configuration|audit)-/.test(key) && !menu) return { restricted: true, params };

    // Old links continue to address the underlying view, with its new menu and tab highlighted.
    const areas = Nav.visible || [];
    if (!part) {
      const route = key === "payments" && params.tab === "bank" ? "reconciliation" : key;
      const sectionLinks = areas.flatMap((area) => area.tabs
        .filter((tab) => tab.route === route && tab.section)
        .map((tab) => ({ area, tab })));
      const defaults = { reconciliation: "grni", payments: "runs", close: "orders", "control-tower": "stages" };
      const section = params.tab || defaults[key];
      const link = sectionLinks.find(({ tab }) => tab.section === section)
        || sectionLinks.find(({ area, tab }) => Nav.sectionsFor(area, tab).some(([name]) => name === section))
        || (!params.tab && sectionLinks[0]);
      if (link) return this.areaContext(link.area, link.tab, undefined, { ...params, tab: section });
      if (sectionLinks.length) return { route: key, params };
    }
    const destinations = {
      "my-work": "dashboard", "control-tower": "procurement-overview",
    };
    const target = key === "control-tower" && params.tab === "budgets" ? key : destinations[key] || key;
    const direct = menu || areas.find((area) => area.key === target);
    const matching = direct || areas.find((area) => area.tabs.some((tab) => tab.route === target));
    const defaultTab = { close: "order-closure", payments: "runs" };
    const tab = matching?.tabs.find((item) => item.route === target && item.key === defaultTab[key])
      || matching?.tabs.find((item) => item.route === target) || matching?.tabs[0];
    const declared = Nav.menus.find((area) => area.key === key);
    const restricted = declared && (declared.tabs.some(([name]) => name === part) || (!menu && !Object.hasOwn(this.routes, key)));
    return { route: key, id: part, params, menu: matching, tab, restricted, workArea: false };
  },

  areaContext(menu, tab, id, params) {
    const section = Nav.sectionsFor(menu, tab).some(([key]) => key === params.tab) ? params.tab : tab.section;
    return { route: tab.route, id, params, menu, tab, section, workArea: true };
  },

  optionalView(route) {
    if (route === "track") return TrackView;
    if (route === "plant-stock") return ReadOnlyView.stock();
    if (route === "plant-inbound") return ReadOnlyView.inbound();
    if (route === "po-commitments") return ReadOnlyView.commitments();
    if (route.startsWith("report-") && Object.hasOwn(ReportsView.specs, route.slice(7))) return ReportsView.create(route.slice(7));
    if (route === "automated-report" && typeof AutomatedReportView !== "undefined") return AutomatedReportView;
    if (route === "procurement-overview" && typeof ProcurementOverviewView !== "undefined") return ProcurementOverviewView;
    return null;
  },

  viewFor(context) {
    const { route, params, tab, workArea } = context;
    if (route === "services") {
      return Object.assign(Object.create(ServicesView), {
        toConfirm(data) {
          Nav.setServices(data.lines);
          return ServicesView.toConfirm.call(this, data);
        },
      });
    }
    if (route === "exceptions" && (workArea && tab?.kinds || params.kind || params.mine === "true")) {
      return this.filteredExceptions(workArea ? tab?.kinds : null);
    }
    if (route === "receiving" && !context.id && context.workArea) {
      const listMode = ["inbound", "receipts", "pending", "history"].includes(tab.key) ? tab.key : null;
      if (listMode) return Object.assign(Object.create(ReceivingView), { listMode });
    }
    if (tab?.key === "bank-verification") {
      return { render: PaymentsView.bankVerification.bind(PaymentsView) };
    }
    if (route === "audit") return { render: TrailPageView.audit.bind(TrailPageView) };
    if (Object.hasOwn(this.routes, route)) return this.routes[route];
    return this.optionalView(route);
  },

  /** Apply the work-area filter before the existing view draws its counts, rows and actions. */
  filteredExceptions(kinds) {
    return Object.create(ExceptionsView, {
      failedJobs: { value: kinds?.length === 1 && kinds[0] === "job_failed" },
      all: {
        get() { return this.filtered || []; },
        set(rows) { this.filtered = kinds ? rows.filter((row) => kinds.includes(row.kind)) : rows; },
      },
    });
  },

  /** Visit the same list with its normal controls set to the chosen tab. */
  selectTab(container, context) {
    const { menu, tab, route, id, params, workArea, section } = context;
    if (!workArea && !params.tab) return;
    const heading = container.querySelector("h1");
    if (heading && workArea && !id && !tab.term && !heading.hasAttribute("data-fixed-title")) {
      const subpage = section !== tab.section && tab.sections?.find(([key]) => key === section);
      heading.textContent = subpage ? subpage[1] : tab.label;
    }
    const select = (control) => {
      if (control && control.getAttribute("aria-selected") !== "true") control.click();
    };
    if (workArea && tab.control) select(container.querySelector(tab.control));
    if (params.tab && !section) {
      const controls = [...container.querySelectorAll('button[data-tab], a[data-tab], #invFilter button[data-s]')];
      const key = route === "invoices" && params.tab === "match" ? "to_check" : params.tab;
      select(controls.find((button) => (button.dataset.tab || button.dataset.s) === key));
      if (route === "invoices" && key === "drafts") container.querySelector("#invDrafts")?.scrollIntoView({ block: "start" });
      if (route === "control-tower" && key === "budgets") container.querySelector("#ctBudgets")?.scrollIntoView({ block: "start" });
    }
    if (!workArea) return;
    if (tab.key === "bank-verification" && id) {
      container.querySelector('[data-tabs="vendorTabs"][data-tab="bank"]')?.click();
    }
    if (["bank-verification", "requirements", "history", "receipts", "pending"].includes(tab.key)) {
      const prefix = `#/${route}/`;
      container.querySelectorAll("a[href]").forEach((link) => {
        const target = link.getAttribute("href");
        if (target.startsWith(prefix)) link.href = Nav.href(menu.key, tab, target.slice(prefix.length));
        if (id && target === `#/${route}`) link.href = Nav.href(menu.key, tab);
      });
    }
  },

  async handle(workspace) {
    if (this.currentView?.unmount) this.currentView.unmount();
    this.currentView = null;
    const turn = this.turn = (this.turn || 0) + 1;
    const context = this.context = this.resolve(window.location.hash);
    if (context.redirect) window.history.replaceState(window.history.state, "", context.redirect);
    const { route, id, menu, tab, restricted, params, workArea } = context;
    const container = document.getElementById("appContent");
    if (workArea && !id) container.dataset.workTab = menu.key + "-" + tab.key;
    else delete container.dataset.workTab;
    Nav.reveal(menu?.key || route);
    Nav.renderTabs(menu, tab);
    if (window.MobileNav) MobileNav.close();
    Notifications.closeDropdown();
    FloatingAssistant.updateContext();
    container.innerHTML = UI.loadingState(4, "Loading…");

    try {
      TopBar.businessDate(workspace);
      if (this.turn !== turn) return;
      const overview = route === "procurement-overview";
      // whoever may read the Autopilot log (autopilot_api.LOG_READ) opens its activity page from the dashboard
      const mayReport = this.mayReadAutopilotLog();
      if (restricted || overview && !menu || route === "automated-report" && !menu && !mayReport) {
        container.innerHTML = UI.noAccess({ what: "this work area" });
        this.title();
        return;
      }
      if (overview) {
        const roles = WorkViews.keys();
        const active = WorkViews.active();
        const role = ["plant_head", "director"].includes(active) ? active : roles.find((key) => ["plant_head", "director"].includes(key));
        Object.assign(params, { role, locations: WorkViews.locations() });
      }

      const view = this.currentView = this.viewFor(context);
      if (view) {
        await view.render(container, { ...params, ...(id ? { id } : {}), workSection: context.section });
      } else if (route === "forward-buys") {
        await RequisitionsView.renderForwardBuys(container, { ...params, id });
      } else if (["automated-report", "procurement-overview", "demand-forecast"].includes(route)) {
        const titles = {
          "automated-report": "Autopilot activity", "procurement-overview": "Procurement Overview",
          "demand-forecast": "Demand Forecast",
        };
        const text = route === "demand-forecast" ? "Demand forecast data is not available yet." : "This view is currently unavailable.";
        this.unavailable(container, titles[route], text);
      } else {
        await Dashboard.render(container);
      }
      if (this.turn !== turn) return;
      this.selectTab(container, context);
      if (id || params.hold) Nav.renderTabs(menu, tab, container.querySelector("h1")?.textContent);
      Nav.renderSections(container, context);
      if (!id && !params.hold && !params.claim) ReceivingView.mountQueueTabs(container, context);
      WorkRecommendations.attachPage(container, route, id, params, context.section);
      if (typeof TrackView !== "undefined") TrackView.attach(container, route, id);
      ExportList.attach(route, id);
      ListSearch.attach(route, id);
      this.applyListFilters(container, context);
      this.title();
    } catch (error) {
      if (this.turn !== turn) return;
      console.error("page failed to render", route, error);  // the reason, for support; the person sees the plain message
      container.innerHTML = error?.status === 403
        ? UI.noAccess({ what: "this work area", error })
        : UI.errorState({ title: "This page could not load", text: "Reload the page to try again." });
      this.title();
    }
  },

  applyListFilters(container, { route, id, params, section }) {
    const fill = (selector, value, event = "change") => {
      if (value == null) return false;
      const control = container.querySelector(selector);
      if (!control) return false;
      control.value = value;
      if (control.value !== String(value)) return false;
      control.dispatchEvent(new Event(event, { bubbles: true }));
      return true;
    };
    if (route === "shortages") fill("#shSearch", params.search || params.item, "input");
    else fill("#listSearch", params.search, "input");
    if (route === "inventory") fill("#invLocation", params.location);
    if (route === "mrp") fill("#mrpSearch", params.item || params.search, "input");
    if (route === "services" && params.po && params.line) {
      const item = container.querySelector(`#svc-${CSS.escape(`${params.po}-${params.line}`)}`);
      item?.scrollIntoView({ block: "nearest" });
    }
    if (route === "close") fill("#closeFy", params.fy);
  },

  /** Whoever may read the Autopilot log (autopilot_api.LOG_READ). */
  mayReadAutopilotLog() {
    return Auth.can("admin.settings", "admin.rules", "rfq.create", "rfq.send", "po.create", "po.send", "mrp.run",
      "material.manage", "request.approve", "grn.create", "budget.manage") ||
      Auth.can("po.approve") && WorkViews.keys().some((key) => ["director", "purchase_manager"].includes(key));
  },

  unavailable(container, title, text) {
    container.innerHTML = `<div class="page-header"><h1>${escapeHtml(title)}</h1></div>${UI.emptyState({ title: text })}`;
    this.title();
  },

  title() {
    const heading = document.querySelector("#appContent h1");
    const name = heading?.textContent.trim();
    document.title = name ? `${name} · ProcureOS` : "ProcureOS";
  },
};
