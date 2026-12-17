/** The sidebar follows one order. Groups disclose their pages without navigating. */
/** `makes: true` marks a page only a company that makes things has: Brightwave (an IT services company) has no MRP and no bills. */
const MASTER_TABS = [
  ["items", "Items"], ["boms", "Bills of material", "boms", { makes: true }],
  ["locations", "Locations", "locations", { term: "location" }],
];
const RULES = { entry: "rules", entryLabel: "Rules and settings", icon: "adjustments" };
const MOVED_NAV_TABS = {
  "material-requests": { demand: "material-planning", shortages: "material-planning" },
  integrations: { items: "master-data", boms: "master-data", locations: "master-data" },
  inventory: {
    stock: "material-requests", reorder: "material-requests", batches: "material-requests",
    held: ["quality-inspection", "holds"],
  },
  "quality-holds": { holds: "quality-inspection" },
};

const SETUP_ACTIONS = [
  '#newRequestBtn', 'a[href="#/requisitions/new"], a[href^="#/requisitions/new?"]',
  '#reqSave', '#reqSubmit', '#submitBtn', '#copyBtn', '#createDraftsBtn', '[data-create-restock]', '[data-reorder-bulk]',
  '#mrpRunBtn', '#mrpReleaseBtn', '#mrpReleaseGo',
  '#planRun', '#approveRun', '#rejectRun', '#cancelRun', '#cancelFile', '[data-bank-verify]', '#makeFile', '[data-file-run]', '#importStmt',
  '#openRunAdvance', '[data-run-advance] button[type="submit"]', '[data-payment-form] button[type="submit"]',
  '[data-approve-advance]', '[data-adv-confirm]',
].join(", ");

/** The heading each work area sits under in the side menu; a heading is drawn where the group changes. */
const NAV_GROUPS = {
  "purchase-requisitions": "Purchasing", "service-confirmations": "Purchasing", "purchasing-workbench": "Purchasing",
  approvals: "Purchasing", exceptions: "",
  "material-planning": "Operations", "material-requests": "Operations", "goods-receipt": "Operations", "quality-inspection": "Operations",
  "master-data": "", "supplier-management": "Supply base", "supplier-checks": "Supply base",
  "procurement-overview": "Finance", reports: "Finance", invoices: "Finance", reconciliation: "Finance", payments: "Finance",
  "budgets-period-close": "Finance",
  configuration: "Administration", "company-setup": "Administration", integrations: "Administration", "audit-jobs": "Administration",
};

/** Finance's menu is Dashboard, Invoices, Payments, Reconciliation: these two are one page each. */
const FINANCE_PAGES = ["payments", "reconciliation"];

const Nav = {
  menus: [
    { key: "dashboard", label: "Dashboard", icon: "layout-dashboard", tabs: [["dashboard", "Dashboard"]] },
    { key: "purchase-requisitions", label: "Purchase Requisitions", icon: "clipboard-check", roles: ["requester"], tabs: [
      ["requisitions", "Purchase Requisitions"],
    ] },
    { key: "service-confirmations", label: "Service confirmations", icon: "checklist", tabs: [
      ["services", "Service confirmations"],
    ] },
    { key: "material-planning", label: "Planning", icon: "sitemap", roles: ["planner"], disclosure: true, tabs: [
      ["plan-tracker", "Production orders"],
      ["runs", "MRP runs", "mrp", { makes: true }],
      ["requirements", "MRP runs", "mrp", { inSidebar: false, makes: true }],
      ["exceptions", "Planning exceptions", "exceptions", { inSidebar: false, kinds: ["demand", "late_supply", "po_late", "plan_changed", "need_at_risk"] }],
      ["forecast", "Demand Forecast", "demand-forecast", { needs: "mrp.run", inSidebar: false, makes: true }],
      ["shortages", "Shortages"],
      ["demand", "Demand imports"],
    ] },
    { key: "material-requests", label: "Store", icon: "packages", roles: ["storekeeper"], disclosure: true, tabs: [
      ["material-requests", "Material requests"], ["store-check", "Stock checks"],
      ["stock", "Stock", "inventory", { section: "stock" }],
      ["reorder", "Below reorder level", "inventory", { section: "reorder" }],
      ["batches", "Batches", "inventory", { section: "batches", needs: "stock.view" }],
    ] },
    { key: "goods-receipt", label: "Receiving", icon: "truck-delivery", roles: ["storekeeper"], disclosure: true, tabs: [
      ["inbound", "Expected deliveries", "receiving"],
      ["receipts", "Goods receipts", "receiving"],
      ["unordered", "Receive without order", "receive-without-order", { inSidebar: false }],
      ["returns", "Returns to supplier", "returns"],
    ] },
    { key: "quality-inspection", label: "Quality", icon: "clipboard-check", roles: ["quality"], disclosure: true, tabs: [
      ["pending", "To inspect", "receiving", { needs: "grn.inspect" }],
      ["holds", "On hold", "returns", { needs: "stock.view", section: "holds" }],
      ["history", "Inspection history", "receiving", { needs: "grn.inspect" }],
    ] },
    { key: "master-data", label: "Master Data", icon: "database", roles: ["planner", "storekeeper", "quality"], disclosure: true, tabs: MASTER_TABS },
    { key: "purchasing-workbench", label: "Purchasing Workbench", icon: "briefcase", roles: ["buyer"], disclosure: true, tabs: [
      ["requisitions", "Purchase requests", "requisitions", { navLabel: "Requisitions", icon: "file-text" }],
      ["rfqs", "RFQs & Quotations", "rfqs", { navLabel: "Sourcing (RFQs)", icon: "scale" }],
      ["purchase-orders", "Purchase Orders", "purchase-orders", { navLabel: "Purchase orders", icon: "shopping-cart" }],
      ["exceptions", "Automated Purchasing Exceptions", "exceptions", { inSidebar: false, needs: "rfq.create po.create po.send", kinds: [
        "supplier", "order", "consolidated_source", "late_supply", "demand", "rfq_no_response",
        "quote_sender_check", "quote_expired", "path_case", "source_again", "po_ack_overdue", "supplier_ack_confirm",
        "supplier_sender_check", "receipt_excess", "po_late",
      ] }],
      ["automated-report", "Autopilot activity", "automated-report", { needs: "rfq.create po.create po.send", navLabel: "Autopilot log", glyph: "✦" }],
    ] },
    { key: "supplier-management", label: "Suppliers", icon: "building-store", roles: ["buyer", "purchase_manager"], disclosure: true, tabs: [
      ["vendors", "Supplier list", "vendors", { navLabel: "Suppliers", icon: "users" }],
      ["documents", "Identity and documents", "supplier-checks", { needs: "supplier.verify_docs supplier.activate", section: "documents" }],
      ["bank", "Bank account checks", "supplier-checks", { needs: "supplier.verify_bank", section: "bank", inSidebar: false }],
      ["onboarding", "Onboarding", "vendors", { needs: "supplier.propose" }],
      ["contracts", "Contracts", "contracts", { icon: "file-certificate" }],
      ["market-prices", "Market prices", "contracts"],
      ["forward-buys", "Forward Buys", "forward-buys", { needs: "po.create price.view sourcing.route_approve" }],
    ] },
    { key: "supplier-checks", label: "Supplier checks", icon: "shield-check", tabs: [
      ["documents", "Identity and documents", "supplier-checks", { needs: "supplier.verify_docs supplier.activate", section: "documents" }],
      ["bank", "Bank account checks", "supplier-checks", { needs: "supplier.verify_bank", section: "bank" }],
    ] },
    { key: "approvals", label: "Approvals", icon: "checks", roles: ["approver", "plant_head", "purchase_manager", "director"], disclosure: true, tabs: [
      ["decisions", "Approval inbox"],
      ["exceptions", "Exceptions", "exceptions", { inSidebar: false }],
      ["automated-report", "Autopilot activity", "automated-report", { roles: ["purchase_manager"], needs: "po.approve" }],
    ] },
    { key: "monthly-review", label: "Monthly review", icon: "calendar-check", tabs: [
      ["monthly-review", "Monthly review", "monthly-review", { needs: "sod.review sod.review_manager" }],
    ] },
    { key: "exceptions", label: "Exceptions", icon: "alert-circle", roles: ["manager"], tabs: [["exceptions", "Exceptions"]] },
    { key: "procurement-overview", label: "Procurement Overview", icon: "radar-2", roles: ["plant_head", "director"], tabs: [
      ["procurement-overview", "Procurement Overview"],
      ["stock", "Plant Stock", "plant-stock", { roles: ["plant_head"], needs: "plant_operations.view" }],
      ["inbound", "Inbound Deliveries", "plant-inbound", { roles: ["plant_head"], needs: "plant_operations.view" }],
    ] },
    { key: "reports", label: "Reports", icon: "chart-bar", roles: ["plant_head", "purchase_manager", "director", "finance"], tabs: [
      ["spend", "Spend", "report-spend", { roles: ["plant_head", "purchase_manager", "director"], needs: "reports.view" }],
      ["savings", "Savings", "report-savings", { roles: ["plant_head", "purchase_manager", "director"], needs: "reports.view" }],
      ["supplier-performance", "Supplier delivery", "report-supplier-performance", { roles: ["plant_head", "purchase_manager", "director"], needs: "reports.view" }],
      ["cycle-times", "Time to order", "report-cycle-times", { roles: ["plant_head", "purchase_manager", "director"], needs: "reports.view" }],
      ["flow-stages", "Where cases stand", "control-tower", { roles: ["finance"], needs: "budget.view budget.manage", section: "stages" }],
      ["flow-quality", "Quality of the flow", "control-tower", { roles: ["finance"], needs: "budget.view budget.manage", section: "quality" }],
    ] },
    { key: "invoices", label: "Invoices", icon: "file-invoice", roles: ["ap"], tabs: [
      ["invoices", "Invoices"],
    ] },
    { key: "payments", label: "Payments", icon: "credit-card", roles: ["finance", "payment_preparer"], disclosure: true, tabs: [
      ["due", "Due for payment", "payments", { needs: "payment.propose tds.confirm", section: "due" }],
      ["tds", "Tax at source", "payments", { needs: "payment.propose tds.confirm", section: "tds" }],
      ["runs", "Payment runs", "payments", { section: "runs" }],
      ["advances", "Advance payments", "payments", { section: "advances" }],
      ["bank-verification", "Bank account checks", "vendors", { needs: "supplier.verify_bank", section: "bank-changes" }],
    ] },
    { key: "finance-suppliers", label: "Suppliers", icon: "users", roles: ["finance"], tabs: [
      ["finance-suppliers", "Suppliers", "finance-suppliers"],
    ] },
    { key: "reconciliation", label: "Reconciliation", icon: "scale", roles: ["ap", "finance", "payment_preparer"], disclosure: true, tabs: [
      ["grni", "Received, not invoiced", "reconciliation", { needs: "invoice.view payment.view", section: "grni" }],
      ["bank", "Bank lines", "reconciliation", { roles: ["finance", "payment_preparer"], needs: "payment.view payment.propose", section: "bank" }],
      ["supplier-statements", "Supplier statements", "reconciliation", { section: "statements" }],
      ["msme", "Small supplier payments", "reconciliation", { section: "msme" }],
      ["trace", "Tracker", "reconciliation", { needs: "track.view", section: "trace" }],
      ["gstr2b", "GST credit check", "close", { roles: ["ap"], needs: "gst.reconcile", section: "gst" }],
    ] },
    { key: "budgets-period-close", label: "Budgets and period close", icon: "lock-square", roles: ["finance"], tabs: [
      ["budgets", "Budgets", "control-tower", { needs: "budget.view budget.manage", section: "budgets" }],
      ["period-close", "Period close", "close", { needs: "budget.manage payment.view", section: "month" }],
      ["prices", "Price changes", "close", { needs: "price.view", section: "prices" }],
      ["order-closure", "Order closure", "close", { section: "orders" }],
      ["commitments", "Open PO Commitments", "po-commitments", { needs: "commitments.view" }],
    ] },
    { key: "company-setup", label: "Company setup", icon: "list-check", tabs: [
      ["company-setup", "Company setup"],
    ] },
    // The Admin's menu (owner, 15 Dec): Dashboard, Company setup, Users and roles, Rules and settings, Integrations, Audit and
    // jobs. The pages behind each keep their addresses; the ones that are not menu items are one click from their page
    // (the strip under its title, `ConfigUI.strip`). The tabs of one `entry` are one menu item: the first the person may open.
    { key: "configuration", label: "Configuration", icon: "settings", disclosure: true, tabs: [
      ["company", "Company", "configuration-company", { inSidebar: false }],
      ["people-roles", "Users and roles", "configuration-people", { icon: "users" }],
      ["approvals", "Approval rules", "configuration-approvals", RULES],
      ["buying-rules", "Buying rules", "configuration-buying", RULES],
      ["policies", "Policies", "configuration-policies", RULES],
      ["automation", "Automation", "configuration-automation", RULES],
      ["ai-models", "AI models", "configuration-ai-models", RULES],
      ["email", "Email", "configuration-email", { ...RULES, needs: "admin.settings" }],
      ["go-live", "Go-live", "configuration-go-live", { inSidebar: false }],
    ] },
    { key: "integrations", label: "Integrations", icon: "plug", roles: ["admin"], tabs: [
      ["erp", "ERP", "erp", { section: "onboarding", sections: [
        ["onboarding", "Onboarding"], ["integrations", "Integrations"], ["master-data", "ERP master data"],
      ] }],
    ] },
    { key: "audit-jobs", label: "Audit and jobs", icon: "history", disclosure: true, tabs: [
      ["audit", "Audit log", "audit", { needs: "audit.view" }],
      ["failed-jobs", "Background jobs", "exceptions", { needs: "audit.view", kinds: ["job_failed"] }],
      ["trail", "AI activity", "trail", { needs: "audit.view" }],
      ["rule-decisions", "Rule decisions", "audit-rule-decisions"],
      ["model-calls", "Model calls", "audit-model-calls"],
      ["agent-runs", "Agent runs", "audit-agent-runs"],
    ] },
  ],

  roles() {
    const me = Auth.me || {};
    const roles = this.workspaceRoles || me.roles;
    return Array.isArray(roles) && roles.length ? roles : String(me.role || "").split(",").map((r) => r.trim()).filter(Boolean);
  },

  async refreshServices() {
    const me = Auth.me;
    try {
      const data = await API.getJSON("/api/services/to-confirm");
      if (Auth.me === me) this.setServices(data.lines);
    } catch {
      if (Auth.me === me) this.setServices([]);
    }
  },

  setServices(lines) {
    const open = !!lines?.length;
    if (open === this.openServices) return;
    this.openServices = open;
    this.build();
  },

  /** True when this person's menu has that page; a link to a page they cannot open should not be drawn. */
  canOpen(menuKey, tabKey) {
    return !!this.visible?.some((area) => area.key === menuKey && area.tabs.some((tab) => tab.key === tabKey));
  },

  /** What the company is, as `/api/me` says it: an ERP that owns items and bills, whether it makes anything, MRP from the ERP. */
  company() {
    const me = Auth.me || {};
    return { hasErp: !!me.has_erp, manufactures: me.manufactures !== false, mrpFromErp: !!me.mrp_from_erp };
  },

  permits(needs) {
    return !needs || Auth.can(...needs.split(" "));
  },

  setupAdmin() {
    return WorkViews.keys().includes("admin") && Auth.can("admin.settings", "admin.users", "admin.rules");
  },

  /** The heading a menu sits under; the monthly review is the approver's under Purchasing, the Admin's under Administration. */
  groupOf(key) {
    if (key === "monthly-review") return Auth.can("sod.review") ? "Purchasing" : "Administration";
    return NAV_GROUPS[key] || "";
  },

  configurationOnly() {
    const roles = WorkViews.keys();
    return roles.length === 1 && roles[0] === "admin";
  },

  home() {
    return "dashboard"; // the administrator's board shows what blocks go-live and what failed
  },

  currentCompanyState() {
    const state = this.companySession?.owner === Auth.me ? this.companySession?.state?.state : null;
    return state ?? Auth.me?.company_state;
  },

  inSetup() {
    return this.currentCompanyState() === "setup";
  },

  inOnboarding() {
    return ["setup", "cutover"].includes(this.currentCompanyState());
  },

  companyState({ refresh = false } = {}) {
    let session = this.companySession;
    if (session?.owner !== Auth.me) session = this.companySession = { owner: Auth.me };
    if (!session.stateRequest || refresh && !session.statePending) {
      session.statePending = true;
      session.stateRequest = API.getJSON("/api/company/state").then((state) => {
        if (Auth.me !== session.owner) return state;
        const wasOnboarding = this.inOnboarding();
        session.state = state;
        this.renderSetupNotice();
        this.syncSetupActions();
        if (wasOnboarding !== this.inOnboarding()) this.build();
        return state;
      }).finally(() => { session.statePending = false; });
    }
    return session.stateRequest;
  },

  setupChecklist({ refresh = false } = {}) {
    this.companyState().catch(() => {});
    const session = this.companySession;
    if (!session.checklistRequest || refresh && !session.checklistPending) {
      session.checklistPending = true;
      session.checklistRequest = API.getJSON("/api/setup/checklist?include_steps=true").then((checklist) => {
        if (Auth.me === session.owner) {
          session.checklist = checklist;
          this.renderSetupNotice();
        }
        return checklist;
      }).catch((error) => {
        session.checklistRequest = null;
        throw error;
      }).finally(() => { session.checklistPending = false; });
    }
    return session.checklistRequest;
  },

  renderSetupNotice() {
    const notice = document.getElementById("setupNotice");
    const badge = document.getElementById("companySetupBadge");
    const active = this.inOnboarding();
    notice.hidden = badge.hidden = !active;
    const session = this.companySession?.owner === Auth.me ? this.companySession : null;
    if (!active) {
      const company = document.getElementById("companyName");
      const banner = session?.state?.banner;
      if (session?.state?.state === "cutover" && banner && !company.querySelector("small")) {
        const detail = document.createElement("small");
        detail.className = "muted";
        detail.setAttribute("role", "status");
        detail.textContent = banner;
        company.append(detail);
        company.title = banner;
      } else if (session?.state?.state === "live") {
        company.querySelector("small")?.remove();
        company.title = "Company";
      }
      return;
    }
    const admin = this.setupAdmin();
    const name = session?.state?.name || Auth.me.tenant_name || "Your company";
    // The state chip has room for the whole word even when the company name is long.
    document.querySelector("#companyName small")?.remove();
    document.getElementById("companyName").title = name;
    const message = admin ? `Company setup · ${name}`
      : `${name} is being set up. Purchasing opens at go-live.`;
    const summary = notice.querySelector("[data-setup-message]");
    if (summary.textContent !== message) summary.textContent = message;
    notice.querySelector("[data-setup-continue]").hidden = !admin;
    const list = notice.querySelector("[data-setup-checklist]");
    list.hidden = !admin;
    if (!admin) list.replaceChildren();
    else if (session?.checklist) list.innerHTML = CompanySetupView.summary(session.checklist);
    else list.innerHTML = '<li>Checking readiness…</li>';
  },

  syncSetupActions() {
    const root = this.railContent;
    if (!root) return;
    const lock = this.inSetup();
    const selector = lock ? SETUP_ACTIONS : "[data-setup-locked]";
    root.querySelectorAll(selector).forEach((control) => {
      if (lock && !control.hasAttribute("data-setup-locked")) {
        control.dataset.setupLocked = control.getAttribute("aria-disabled") ?? "";
        control.setAttribute("aria-disabled", "true");
        control.setAttribute("aria-describedby", [control.getAttribute("aria-describedby"), "setupActionNote"].filter(Boolean).join(" "));
      } else if (!lock) {
        if (control.dataset.setupLocked) control.setAttribute("aria-disabled", control.dataset.setupLocked);
        else control.removeAttribute("aria-disabled");
        delete control.dataset.setupLocked;
        const descriptions = control.getAttribute("aria-describedby")?.split(/\s+/).filter((id) => id !== "setupActionNote");
        if (descriptions?.length) control.setAttribute("aria-describedby", descriptions.join(" "));
        else control.removeAttribute("aria-describedby");
      }
    });
    document.getElementById("setupActionNote").hidden = !lock || !root.querySelector("[data-setup-locked]");
  },

  /** The Manager's menu: Dashboard, Approvals, Exceptions, Monthly review, Budgets, Reports (Budgets and Reports are pages of their own at #/budgets
   * and #/reports). Documents and suppliers open as full pages or side cards from links and search, not from the menu. */
  managerMenus() {
    const find = (key) => this.menus.find((menu) => menu.key === key);
    const page = (key, label, icon) => ({ key, label, icon, inSidebar: true, tabs: [{ key, label, route: key }] });
    const approvals = find("approvals");
    return [
      { ...find("dashboard"), inSidebar: true, tabs: this.tabs(find("dashboard")) },
      { ...approvals, inSidebar: true, tabs: this.tabs(approvals).filter((tab) => tab.key === "decisions").map((tab) => ({ ...tab, label: "Approvals" })) },
      page("exceptions", "Exceptions", "alert-circle"),
      page("monthly-review", "Monthly review", "calendar-check"),
      page("budgets", "Budgets", "wallet"),
      page("reports", "Reports", "chart-bar"),
    ];
  },

  isManager() {
    const roles = WorkViews.keys();
    return roles.length > 0 && roles.every((key) => key === "manager");
  },

  visibleMenus() {
    const roles = WorkViews.keys();
    if (this.isManager()) return this.managerMenus();
    const customRole = roles.some((key) => !Object.hasOwn(WorkViews.labels, key));
    const navigationRoles = new Set(roles);
    if (roles.includes("operations")) for (const key of ["requester", "planner", "storekeeper", "quality"]) navigationRoles.add(key);
    if (roles.includes("manager")) navigationRoles.add("approver");
    if (roles.includes("finance") && Auth.can("invoice.book")) navigationRoles.add("ap");
    const holdsRole = (required) => !required || required.some((key) => navigationRoles.has(key));
    const menuGrant = {
      "purchase-requisitions": "request.create request.view_own", "material-planning": "mrp.run mrp.release",
      "goods-receipt": "grn.create", "material-requests": "material.manage stock.view",
      "purchasing-workbench": "rfq.create po.create po.send",
      "supplier-management": "supplier.propose contract.manage contract.activate", approvals: "request.approve po.approve invoice.approve payment.approve",
      reconciliation: "invoice.view payment.view",
      configuration: "admin.settings admin.users admin.rules",
    };
    const supplierPermission = Auth.can("supplier.activate", "supplier.verify_docs");
    const inboxPermission = supplierPermission || Auth.can("contract.activate");
    const destinations = new Set();
    const financeView = WorkViews.active() === "finance";
    return this.menus.flatMap((menu) => {
      if (this.configurationOnly() && !["dashboard", "configuration", "company-setup", "integrations", "audit-jobs"].includes(menu.key)) return [];
      if (menu.key === "company-setup" && !this.setupAdmin()) return [];
      if (menu.key === "service-confirmations" && !this.openServices) return [];
      if (menu.key === "reports" && !holdsRole(menu.roles)) return [];
      // The checks moved into Suppliers. These other areas stay off the demo menu.
      if (["supplier-checks", "procurement-overview", "reports"].includes(menu.key)) return [];
      // Finance has its own Suppliers page (owner, 12 Dec): the buying side's supplier pages stay off its menu
      if (menu.key === "supplier-management" && financeView && !holdsRole(menu.roles)) return [];
      // Finance has Period close in its menu (owner, 11 Dec); the other pages of Budgets and period close stay off it
      if (menu.key === "budgets-period-close" && !(financeView && navigationRoles.has("finance"))) return [];
      const planning = menu.key === "material-planning";
      const regularMenu = (holdsRole(menu.roles) ||
        (customRole && menu.key !== "procurement-overview" && this.permits(menuGrant[menu.key]))) &&
        (!planning || this.permits(menuGrant[menu.key]));
      const allowed = this.tabs(menu).filter((tab) => (
        (regularMenu || (planning && ["shortages", "demand"].includes(tab.key) && (navigationRoles.has("storekeeper") || customRole)) ||
          (menu.key === "master-data" && tab.key === "items" && Auth.can("master.view") && !roles.includes("buyer")) ||
          (menu.key === "supplier-management" && tab.key === "vendors" && supplierPermission) ||
          (menu.key === "supplier-management" && tab.key === "contracts" && Auth.can("contract.activate")) ||
          (menu.key === "supplier-management" && ["documents", "bank"].includes(tab.key) && this.permits(tab.needs)) ||
          (menu.key === "quality-inspection" && tab.key === "holds" &&
            (holdsRole(["planner", "storekeeper"]) || customRole)) ||
          (menu.key === "approvals" && tab.key === "decisions" && inboxPermission) ||
          (menu.key === "budgets-period-close" && tab.key === "prices" && this.permits(tab.needs))) &&
        (holdsRole(tab.roles) || (customRole && menu.key !== "procurement-overview" && this.permits(tab.needs))) &&
        this.permits(tab.needs) && (!tab.makes || this.company().manufactures)
      ));
      if (menu.key === "approvals" && !this.permits(menuGrant.approvals)) {
        const inbox = inboxPermission && allowed.find((tab) => tab.key === "decisions");
        return inbox ? [{ ...menu, tabs: [inbox] }] : [];
      }
      const goLiveOnly = menu.key === "configuration" && allowed.length === 1 && allowed[0].key === "go-live";
      const entries = new Set();
      const inSidebar = menu.inSidebar !== false && (!goLiveOnly || (this.inOnboarding() && Auth.can("company.cutover"))) &&
        !(menu.key === "purchase-requisitions" && roles.includes("buyer"));
      const tabs = allowed.map((tab) => {
        const section = tab.section || (["receiving", "contracts", "vendors"].includes(tab.route) ? tab.key : "");
        const area = tab.route === "requisitions" ? menu.key : "";
        const destination = JSON.stringify([tab.route, section, area, tab.kinds || []]);
        const otherSupplierRole = menu.key === "supplier-management" &&
          (tab.key === "onboarding" && (roles.includes("purchase_manager") || roles.includes("buyer")) ||
            tab.key === "documents" && roles.includes("buyer") && !roles.includes("purchase_manager"));
        // the tabs of one entry are one menu item, drawn once (the first this person may open) under the entry's name
        const repeated = tab.entry && entries.has(tab.entry);
        if (tab.entry) entries.add(tab.entry);
        if ((tab.inSidebar === false && !(goLiveOnly && tab.key === "go-live")) || repeated || destinations.has(destination) ||
          otherSupplierRole ||
          (menu.key === "payments" && tab.key === "bank-verification") ||
          // hidden until market prices update themselves from real sources (owner, 4 Dec)
          ["market-prices", "forward-buys"].includes(tab.key)) return { ...tab, inSidebar: false };
        destinations.add(destination);
        return tab.entry ? { ...tab, navLabel: tab.entryLabel } : tab;
      });
      if (menu.key === "budgets-period-close") {
        const close = tabs.find((tab) => tab.key === "period-close");
        return close ? [{ ...menu, label: "Period close", inSidebar: true, tabs: [{ ...close, label: "Period close" }] }] : [];
      }
      if (financeView && FINANCE_PAGES.includes(menu.key) && tabs.length) {
        // Finance has one page each for Payments and Reconciliation, with its own tabs; the older pages stay
        // reachable by their addresses but are not in the menu
        const [head] = this.tabs({ tabs: [[menu.key, menu.label, menu.key]] });
        if (this.permits(head.needs)) tabs.splice(0, tabs.length, head, ...tabs.map((tab) => ({ ...tab, inSidebar: false })));
      }
      const first = tabs.find((tab) => tab.inSidebar !== false);
      return tabs.length ? [{ ...menu, inSidebar: inSidebar && !!first,
        tabs: first ? [first, ...tabs.filter((tab) => tab !== first)] : tabs }] : [];
    });
  },

  tabs(menu) {
    const catalog = document.getElementById("navCatalog").content;
    return menu.tabs.map(([key, label, route = key, options = {}]) => {
      const needs = catalog.querySelector(`[data-route="${route}"]`)?.dataset.needs;
      return { key, label, route, needs, ...options };
    });
  },

  href(menu, tab, id = "") {
    if (tab.route === "company-setup") return "#/company-setup";
    const path = menu === tab.key && menu === tab.route ? menu : `${menu}/${tab.key}`;
    return `#/${path}${id ? `/${id}` : ""}`;
  },

  sectionsFor(menu, tab) {
    return (tab.sections || []).filter(([section]) =>
      !menu.tabs.some((other) => other !== tab && other.route === tab.route && other.section === section));
  },

  renderSections(container, { menu, tab, section, params, id }) {
    if (!menu || !tab || !section || id) return;
    const sections = this.sectionsFor(menu, tab);
    if (sections.length < 2) return;
    if (tab.route === "erp" || tab.route === "settings") {
      const links = document.createElement("nav");
      links.className = "tabs";
      links.setAttribute("aria-label", `${tab.label} views`);
      links.innerHTML = sections.map(([key, text]) => {
        const query = new URLSearchParams({ ...params, tab: key });
        return `<a class="tab${section === key ? " active" : ""}"${section === key ? ' aria-current="page"' : ""}
          href="${escapeHtml(this.href(menu.key, tab) + "?" + query)}">${escapeHtml(text)}</a>`;
      }).join("");
      container.querySelector(".page-header")?.after(links);
      return;
    }
    const label = document.createElement("label");
    label.className = "field u-mb-3 u-w-input-lg";
    label.innerHTML = `View<select>${sections.map(([key, text]) =>
      `<option value="${escapeHtml(key)}"${section === key ? " selected" : ""}>${escapeHtml(text)}</option>`).join("")}</select>`;
    label.querySelector("select").addEventListener("change", (event) => {
      Router.go(this.href(menu.key, tab), { ...params, tab: event.target.value });
    });
    container.querySelector(".page-header")?.after(label);
  },

  build() {
    const host = document.getElementById("navGroups");
    if (!host || !Auth.me) return;
    this.initRail();
    this.companyState().catch(() => {});
    this.renderSetupNotice();
    if (this.inOnboarding() && this.setupAdmin() && !this.companySession.checklistRequest) {
      this.setupChecklist().catch(() => {
        if (this.inOnboarding()) document.querySelector("[data-setup-checklist]").innerHTML = '<li>Open Company setup to check progress.</li>';
      });
    }
    this.hideFlyout();
    const { tenant, user_id: user } = Auth.me;
    const viewer = tenant && user != null ? `p2p.sidebar.collapsed:${tenant}:${user}` : null;
    if (this.railViewer !== viewer) {
      this.railViewer = viewer;
      this.railPreference = false;
      this.expandForPanel = false;
      try { this.railPreference = viewer != null && localStorage.getItem(viewer) === "true"; } catch { /* storage blocked */ }
    }
    this.visible = this.visibleMenus();
    if (this.countOwner !== Auth.me) {
      this.countOwner = Auth.me;
      this.counts = new Map();
      this.expanded = new Set(WorkViews.active() === "buyer" ? ["purchasing-workbench"] : []);
    }
    let heading = "";
    const finance = WorkViews.active() === "finance"; // four items need no heading
    const shown = this.headingsTogether(this.visible.filter((menu) => menu.inSidebar !== false), finance);
    // pages under one heading are listed flat; a heading with more than 8 pages keeps a disclosure per area
    const size = new Map();
    for (const menu of shown) {
      const group = finance || this.isManager() ? "" : this.groupOf(menu.key);
      size.set(group, (size.get(group) || 0) + menu.tabs.filter((tab) => tab.inSidebar !== false).length);
    }
    host.replaceChildren(...shown.flatMap((menu) => {
      const group = finance || this.isManager() ? "" : this.groupOf(menu.key);
      // Users and roles and Rules and settings are two menu items of their own, not pages inside a Configuration heading
      const entries = this.areaItem(menu, !group || size.get(group) <= 8 || menu.key === "configuration");
      if (!group || group === heading) return entries;
      heading = group;
      const label = document.createElement("div");
      label.className = "sidebar-label";
      label.textContent = group;
      return [label, ...entries];
    }));
    this.mountRailToggle(host);
    // the Buyer reads supplier mail in the Messages tab of an RFQ or order; Finance works from its four pages and the Manager has no mailbox; the Emails page stays for the others
    const emails = document.querySelector('#navFoot [data-route="emails"]');
    if (emails) emails.hidden = ["buyer", "finance", "manager"].includes(WorkViews.active());
    this.syncRail(true);
    this.reveal(Router.context?.menu?.key || (window.location.hash ? "" : this.home()));
    this.markTab(Router.context?.menu, Router.context?.tab);
    for (const [area, counts] of this.counts) this.setCounts(area, counts);
    this.applyLabels().catch(() => {}); // the company's own words for the pages it renames (Branches, not Locations)
  },

  /** Menus in their order, except that a menu whose heading was already drawn joins the others under it (one heading once). */
  headingsTogether(menus, finance) {
    const blocks = [];
    const byGroup = new Map();
    for (const menu of menus) {
      const group = finance || this.isManager() ? "" : this.groupOf(menu.key);
      const block = group ? byGroup.get(group) : undefined;
      if (block) block.push(menu);
      else {
        const fresh = [menu];
        blocks.push(fresh);
        if (group) byGroup.set(group, fresh);
      }
    }
    return blocks.flat();
  },

  /** One work area in the side menu: a link, or a heading that discloses its pages. */
  areaItem(menu, flat = false) {
    const sidebarTabs = menu.tabs.filter((tab) => tab.inSidebar !== false);
    if (flat && sidebarTabs.length > 1) return sidebarTabs.map((tab, index) => this.flatItem(menu, tab, index === 0));
    return [this.areaEntry(menu, sidebarTabs)];
  },

  /** One page of an area as a menu item of its own (the first carries the area's route). */
  flatItem(menu, tab, first) {
    const link = document.createElement("a");
    link.className = "nav-item";
    link.title = tab.navLabel || tab.label;
    link.href = this.href(menu.key, tab);
    link.dataset.navArea = menu.key;
    link.dataset.navTab = tab.key;
    if (first) link.dataset.route = menu.key;
    const icon = tab.glyph ? `<i class="nav-glyph" aria-hidden="true">${tab.glyph}</i>` : `<i class="ti ti-${tab.icon || menu.icon}" aria-hidden="true"></i>`;
    link.innerHTML = `${icon}<span${tab.term ? ` data-label="${tab.term}"` : ""}>${escapeHtml(tab.navLabel || tab.label)}</span><span class="nav-count" aria-hidden="true" hidden></span>`;
    return link;
  },

  areaEntry(menu, sidebarTabs) {
    const disclosure = this.isDisclosure(menu);
    const link = document.createElement(disclosure ? "button" : "a");
    link.className = "nav-item";
    link.title = menu.label;
    link.dataset.route = menu.key;
    if (disclosure) link.type = "button";
    else {
      link.href = this.href(menu.key, sidebarTabs[0]);
      link.dataset.navTab = sidebarTabs[0].key;
    }
    link.innerHTML = `<i class="ti ti-${menu.icon}" aria-hidden="true"></i><span>${escapeHtml(menu.label)}</span>`;
    if (!disclosure) {
      link.insertAdjacentHTML("beforeend", '<span class="nav-count" aria-hidden="true" hidden></span>');
      return link;
    }
    const group = document.createElement("div");
    group.className = "suite-nav-area";
    const sub = document.createElement("div");
    sub.className = "suite-nav-sub";
    sub.id = `nav-${menu.key}`;
    sub.hidden = !this.expanded.has(menu.key);
    sub.innerHTML = sidebarTabs.map((tab) =>
      `<a class="nav-item" href="${this.href(menu.key, tab)}" data-nav-tab="${tab.key}"><span${tab.term ? ` data-label="${tab.term}"` : ""}>${escapeHtml(tab.label)}</span><span class="nav-count" hidden></span></a>`).join("");
    const row = document.createElement("div");
    row.className = "suite-nav-row";
    link.insertAdjacentHTML("beforeend", '<i class="ti ti-chevron-down" data-nav-disclosure aria-hidden="true"></i>');
    link.setAttribute("aria-controls", sub.id);
    link.setAttribute("aria-expanded", String(!sub.hidden));
    link.onclick = () => {
      if (this.railCollapsed) {
        if (this.flyout === sub) this.hideFlyout(sub);
        else this.showFlyout(sub);
      } else this.openArea(menu.key, sub.hidden);
    };
    row.append(link);
    group.append(row, sub);
    group.onpointerenter = () => this.showFlyout(sub);
    group.onpointerleave = () => {
      if (!group.matches(":focus-within")) this.hideFlyout(sub);
    };
    link.onfocus = () => this.showFlyout(sub);
    group.onfocusout = (event) => {
      if (!group.contains(event.relatedTarget)) this.hideFlyout(sub);
    };
    group.onkeydown = (event) => {
      if (!this.railCollapsed) return;
      if (event.key === "ArrowDown" && event.target === link) {
        event.preventDefault();
        this.showFlyout(sub);
        sub.querySelector("a")?.focus();
        return;
      }
      if (event.key !== "Escape" || this.flyout !== sub) return;
      event.preventDefault();
      event.stopPropagation();
      link.focus();
      this.hideFlyout(sub);
    };
    return group;
  },

  isDisclosure(menu) {
    // a heading with one page left for this person is just a link to it
    return menu.tabs.filter((tab) => tab.inSidebar !== false).length > 1;
  },

  openArea(key, open) {
    const sub = document.getElementById(`nav-${key}`);
    if (!sub) return;
    if (!this.railCollapsed) sub.hidden = !open;
    sub.previousElementSibling.querySelector("button").setAttribute("aria-expanded", String(open));
    if (open) this.expanded.add(key);
    else this.expanded.delete(key);
  },

  /** The collapse button: at the right end of the Dashboard row (below its icon when the menu is narrow). */
  mountRailToggle(host) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "nav-rail-toggle";
    button.setAttribute("aria-controls", "navList");
    button.innerHTML = '<i class="ti" aria-hidden="true"></i>';
    button.onclick = () => this.toggleRail();
    const link = host.querySelector('a.nav-item[data-route="dashboard"]') || host.querySelector(":scope > a.nav-item");
    const row = document.createElement("div");
    row.className = "suite-nav-top";
    if (link) link.replaceWith(row);
    else host.prepend(row);
    row.append(...(link ? [link, button] : [button]));
    this.railButton = button;
  },

  toggleRail() {
    this.railPreference = !this.railCollapsed;
    this.expandForPanel = this.autoCollapse && !this.railPreference;
    try {
      if (this.railViewer) localStorage.setItem(this.railViewer, String(this.railPreference));
    } catch { /* storage blocked */ }
    this.syncRail();
    this.railButton.focus();
  },

  initRail() {
    if (this.railApp) return;
    this.railApp = document.getElementById("app");
    this.railContent = document.getElementById("appContent");
    this.railDesktop = window.matchMedia("(width > 900px)");
    this.railNarrow = window.matchMedia("(width < 1440px)");
    const sync = () => this.syncRail();
    this.railDesktop.addEventListener("change", sync);
    this.railNarrow.addEventListener("change", sync);
    // A route change or a view refresh can remove an open panel directly.
    new MutationObserver(() => {
      sync();
      if (this.inSetup()) this.syncSetupActions();
    }).observe(this.railContent, {
      subtree: true, childList: true, attributes: true, attributeFilter: ["open", "hidden", "href"],
    });
    const guard = (event) => {
      if (!this.inSetup()) return;
      const blocked = event.type === "submit"
        ? event.submitter?.matches(SETUP_ACTIONS) || event.target.matches("#requestEntry, #runPlanForm, [data-payment-form]")
        : event.target.closest(SETUP_ACTIONS);
      if (!blocked) return;
      event.preventDefault();
      event.stopImmediatePropagation();
    };
    this.railContent.addEventListener("click", guard, true);
    this.railContent.addEventListener("auxclick", guard, true);
    this.railContent.addEventListener("submit", guard, true);
    document.getElementById("navList").addEventListener("scroll", () => this.placeFlyout(this.flyout));
    window.addEventListener("resize", () => this.placeFlyout(this.flyout));
  },

  syncRail(rebuilt = false) {
    if (!this.railButton) return;
    const onList = !Router.context?.id;
    this.autoCollapse = this.railDesktop.matches && this.railNarrow.matches &&
      (this.railContent.querySelector(".suite-split .suite-side:not([hidden], [hidden] *)") != null ||
        onList && this.railContent.querySelector("dialog.suite-side[open]") != null);
    if (!this.autoCollapse) this.expandForPanel = false;
    const collapsed = this.railDesktop.matches && (this.railPreference || this.autoCollapse && !this.expandForPanel);
    if (!rebuilt && collapsed === this.railCollapsed) return;
    this.hideFlyout();
    this.railCollapsed = collapsed;
    this.railApp.classList.toggle("sidebar-collapsed", collapsed);
    const label = collapsed ? "Expand side menu" : "Collapse side menu";
    this.railButton.setAttribute("aria-expanded", String(!collapsed));
    this.railButton.setAttribute("aria-label", label);
    this.railButton.title = label;
    // collapsed: three bars where the Dashboard icon sits; open: the sidebar icon at the end of the Dashboard row
    this.railButton.firstElementChild.className = `ti ${collapsed ? "ti-menu-2" : "ti-layout-sidebar-left-collapse"}`;
    document.querySelectorAll("#navGroups .suite-nav-sub").forEach((sub) => {
      const link = sub.previousElementSibling.firstElementChild;
      if (collapsed) {
        sub.hidden = false;
        sub.setAttribute("popover", "manual");
        link.setAttribute("aria-controls", sub.id);
        link.setAttribute("aria-expanded", "false");
      } else {
        sub.removeAttribute("popover");
        sub.hidden = !this.expanded.has(link.dataset.route);
        link.setAttribute("aria-expanded", String(!sub.hidden));
      }
    });
  },

  showFlyout(sub) {
    if (!this.railCollapsed || this.flyout === sub) return;
    this.hideFlyout();
    sub.showPopover();
    sub.previousElementSibling.firstElementChild.setAttribute("aria-expanded", "true");
    this.flyout = sub;
    this.placeFlyout(sub);
  },

  placeFlyout(sub) {
    if (!sub) return;
    const row = sub.previousElementSibling.getBoundingClientRect();
    const list = document.getElementById("navList").getBoundingClientRect();
    if (row.bottom <= list.top || row.top >= list.bottom) {
      this.hideFlyout(sub);
      return;
    }
    sub.style.left = `${row.right - 1}px`;
    sub.style.top = `${Math.max(list.top, Math.min(row.top, window.innerHeight - sub.offsetHeight - 8))}px`;
  },

  hideFlyout(sub = this.flyout) {
    if (!sub || sub !== this.flyout) return;
    sub.hidePopover();
    sub.previousElementSibling.firstElementChild.setAttribute("aria-expanded", "false");
    this.flyout = null;
  },

  setCounts(area, counts) {
    this.counts?.set(area, counts);
    const parent = document.querySelector(`#navList [data-route="${CSS.escape(area)}"]`);
    const children = document.getElementById(`nav-${area}`)?.querySelectorAll("[data-nav-tab]") || [];
    const flat = document.querySelectorAll(`#navList [data-nav-area="${CSS.escape(area)}"]`);
    for (const link of new Set([parent, ...children, ...flat].filter((item) => item?.dataset.navTab))) {
      const badge = link.querySelector(".nav-count");
      const count = counts[link.dataset.navTab];
      badge.hidden = count == null;
      badge.textContent = count ?? "";
      if (this.COUNT_TONES[link.dataset.navTab]) badge.dataset.tone = this.COUNT_TONES[link.dataset.navTab];
    }
  },

  /** Badges that warn (late orders) are red; the rest are plain. */
  COUNT_TONES: { "purchase-orders": "red" },

  /** The buyer's badges: requests to source, quotations ready to award and orders with goods late (nothing shown at zero).
   * The lists ask for them as they load, but they are read again only after a write (`markWritten`) or a few minutes. */
  async loadBuyerCounts() {
    if (!Auth.can("po.create") || !this.visible?.some((menu) => menu.key === "purchasing-workbench")) return;
    if (this.buyerCountsRead && !this.buyerCountsStale && Date.now() - this.buyerCountsRead < this.COUNTS_MAX_AGE_MS) return;
    this.buyerCountsStale = false;
    this.buyerCountsRead = Date.now();
    try {
      const data = await API.getJSON("/api/buyer-menu-counts");
      const area = "purchasing-workbench";
      this.setCounts(area, { ...this.counts?.get(area), rfqs: data.ready_to_award || null, requisitions: data.to_source || null, "purchase-orders": data.late || null });
    } catch { this.buyerCountsRead = 0; /* the menu works without its badges */ }
  },

  COUNTS_MAX_AGE_MS: 3 * 60 * 1000,

  /** A write went through: the badges are read again the next time a list asks for them. */
  markWritten() { this.buyerCountsStale = true; },

  /** Finance's badges: Invoices (new and held) and Payments (to pay and runs), the dashboard cards' own figures (zero shows nothing). */
  async loadFinanceCounts() {
    if (WorkViews.active() !== "finance" || !this.visible?.some((menu) => FINANCE_PAGES.includes(menu.key) || menu.key === "invoices")) return;
    try {
      const data = await API.getJSON("/api/workspace/finance-menu-counts");
      this.financeCounts = data;
      this.setCounts("invoices", { invoices: data.invoices || null });
      this.setCounts("payments", { payments: data.payments || null });
      document.dispatchEvent(new CustomEvent("finance-counts", { detail: data }));
    } catch { /* the menu works without its badges */ }
  },

  reveal(key) {
    this.hideFlyout();
    if (key === "approvals" && Router.context?.tab?.key === "exceptions") key = "exceptions";
    if (key && this.activeArea !== key) this.openArea(key, true);
    this.activeArea = key;
    document.querySelectorAll("#navList .nav-item[data-route]:not([data-nav-area])").forEach((item) => {
      const active = item.dataset.route === key;
      item.classList.toggle("active", active);
      if (active) {
        if (item.tagName === "A") item.setAttribute("aria-current", "page");
        if (typeof item.scrollIntoView === "function") item.scrollIntoView({ block: "nearest" });
      } else item.removeAttribute("aria-current");
    });
  },

  markTab(menu, active) {
    document.querySelectorAll("#navGroups .suite-nav-sub [data-nav-tab], #navGroups [data-nav-area]").forEach((link) => {
      const area = link.dataset.navArea ?? link.closest(".suite-nav-sub").id.replace(/^nav-/, "");
      const current = area === menu?.key && link.dataset.navTab === active?.key;
      link.classList.toggle("active", current);
      if (current) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
  },

  /**
   * The breadcrumb of a record page: only a back link to its list ("‹ Invoices"). The record's number is not repeated; it
   * shows once, in the title (owner, 11 Dec). A page that draws its own back link (UI.backLink, which now reads the same)
   * keeps that one and the breadcrumb stays hidden, so there are never two.
   */
  renderTabs(menu, active, pageTitle = "") {
    const host = document.getElementById("workTabs");
    this.markTab(menu, active);
    const hide = () => { host.hidden = true; host.replaceChildren(); };
    host.hidden = !menu || !active;
    if (host.hidden) return;
    const matchesTitle = (label) => label.trim().toLowerCase() === pageTitle.trim().toLowerCase();
    if (menu.key === "approvals" && active.key === "exceptions") return hide();
    if (!(Router.context?.id || Router.context?.params?.hold) || matchesTitle(active.label)) return hide();
    if (document.getElementById("appContent")?.querySelector(".back-link")) return hide();
    host.innerHTML = `<a class="crumb-back" href="${this.href(menu.key, active)}"${active.term ? ` data-label="${active.term}"` : ""}><i class="ti ti-chevron-left" aria-hidden="true"></i><span>${escapeHtml(active.navLabel || active.label)}</span></a>`;
    this.applyLabels();
  },

  async applyLabels() {
    await Labels.load();
    document.querySelectorAll("#navList [data-label], #workTabs [data-label]").forEach((el) => {
      const term = el.dataset.label;
      if (Object.hasOwn(Labels.words || {}, term)) (el.querySelector("span") || el).textContent = Labels.term(term, 2);
    });
  },
};
