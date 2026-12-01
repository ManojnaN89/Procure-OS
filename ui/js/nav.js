/** The sidebar follows one order. A menu opens the first tab the person can use. */
const MASTER_TABS = [
  ["items", "Items"], ["boms", "Bills of Material"], ["locations", "Locations", "locations", { term: "location" }],
];

const Nav = {
  menus: [
    { key: "dashboard", label: "Dashboard", icon: "layout-dashboard", tabs: [["dashboard", "Dashboard"]] },
    { key: "purchase-requisitions", label: "Purchase Requisitions", icon: "clipboard-check", roles: ["requester"], tabs: [
      ["requisitions", "Purchase Requisitions"],
    ] },
    { key: "service-confirmations", label: "Service Confirmations", icon: "checklist", tabs: [
      ["services", "Service Confirmations"],
    ] },
    { key: "material-planning", label: "Material Planning", icon: "sitemap", roles: ["planner"], tabs: [
      ["runs", "MRP", "mrp"],
      ["requirements", "MRP", "mrp", { inSidebar: false }],
      ["exceptions", "Planning Exceptions", "exceptions", { kinds: ["demand", "late_supply", "po_late", "plan_changed", "need_at_risk"] }],
      ["forecast", "Demand Forecast", "demand-forecast", { needs: "mrp.run", inSidebar: false }],
      ["shortages", "Material Shortages"],
      ["plan-tracker", "Plan to RFQ"],
      ["demand", "Demand Imports"],
    ] },
    { key: "master-data", label: "Master Data", icon: "database", roles: ["planner"], tabs: MASTER_TABS },
    { key: "goods-receipt", label: "Goods Receipt", icon: "truck-delivery", roles: ["storekeeper"], tabs: [
      ["inbound", "Inbound Deliveries", "receiving"],
      ["receipts", "Goods Receipts", "receiving"],
      ["unordered", "Unordered Receipts", "receive-without-order"],
      ["returns", "Supplier Returns", "returns"],
    ] },
    { key: "inventory", label: "Inventory", icon: "packages", roles: ["storekeeper"], tabs: [
      ["stock", "Stock", "inventory", { section: "stock" }],
      ["reorder", "To reorder", "inventory", { section: "reorder" }],
      ["held", "Held", "inventory", { section: "held", needs: "stock.view" }],
      ["batches", "Batches", "inventory", { section: "batches", needs: "stock.view" }],
    ] },
    { key: "material-requests", label: "Material Requests", icon: "building-factory-2", roles: ["storekeeper"], tabs: [
      ["material-requests", "Requests"], ["store-check", "Stock Checks"], ["shortages", "Material Shortages"], ["demand", "Demand Imports"],
    ] },
    { key: "quality-inspection", label: "Quality Inspection", icon: "clipboard-check", roles: ["quality"], tabs: [
      ["pending", "Pending Inspections", "receiving", { needs: "grn.inspect" }],
      ["history", "Inspection History", "receiving", { needs: "grn.inspect" }],
    ] },
    { key: "quality-holds", label: "Quality Holds", icon: "shield-check", roles: ["quality"], tabs: [
      ["holds", "Quality Holds", "returns", { needs: "stock.view" }],
    ] },
    { key: "purchasing-workbench", label: "Purchasing Workbench", icon: "briefcase", roles: ["buyer"], tabs: [
      ["requisitions", "Requisitions to Source", "requisitions"],
      ["rfqs", "RFQs & Quotations"],
      ["purchase-orders", "Purchase Orders"],
      ["exceptions", "Automated Purchasing Exceptions", "exceptions", { inSidebar: false, needs: "rfq.create po.create po.send", kinds: [
        "supplier", "order", "consolidated_source", "late_supply", "demand", "rfq_no_response",
        "quote_sender_check", "quote_expired", "path_case", "po_ack_overdue", "supplier_ack_confirm",
        "supplier_sender_check", "receipt_excess", "po_late",
      ] }],
      ["automated-report", "Automated Purchasing Report", "automated-report", { needs: "rfq.create po.create po.send" }],
    ] },
    { key: "supplier-management", label: "Supplier Management", icon: "building-store", roles: ["buyer"], tabs: [
      ["vendors", "Suppliers"],
      ["onboarding", "Onboarding", "vendors", { needs: "supplier.propose" }],
      ["contracts", "Contracts"],
      ["market-prices", "Market prices", "contracts"],
      ["forward-buys", "Forward Buys", "forward-buys", { needs: "po.create price.view sourcing.route_approve" }],
    ] },
    { key: "approvals", label: "Approvals", icon: "checks", roles: ["approver", "plant_head", "purchase_manager", "director"], tabs: [
      ["decisions", "Approval Inbox"],
      ["exceptions", "Exceptions", "exceptions", { inSidebar: false }],
      ["automated-report", "Automated Purchasing Report", "automated-report", { roles: ["purchase_manager"], needs: "po.approve" }],
    ] },
    { key: "exceptions", label: "Exceptions", icon: "alert-circle", tabs: [["exceptions", "Exceptions"]] },
    { key: "procurement-overview", label: "Procurement Overview", icon: "radar-2", roles: ["plant_head", "director"], tabs: [
      ["procurement-overview", "Procurement Overview"],
      ["stock", "Plant Stock", "plant-stock", { roles: ["plant_head"], needs: "plant_operations.view" }],
      ["inbound", "Inbound Deliveries", "plant-inbound", { roles: ["plant_head"], needs: "plant_operations.view" }],
    ] },
    { key: "reports", label: "Reports", icon: "chart-bar", roles: ["plant_head", "purchase_manager", "director", "finance"], tabs: [
      ["spend", "Spend", "report-spend", { roles: ["plant_head", "purchase_manager", "director"], needs: "reports.view" }],
      ["savings", "Savings", "report-savings", { roles: ["plant_head", "purchase_manager", "director"], needs: "reports.view" }],
      ["supplier-performance", "Supplier Performance", "report-supplier-performance", { roles: ["plant_head", "purchase_manager", "director"], needs: "reports.view" }],
      ["cycle-times", "Cycle Times", "report-cycle-times", { roles: ["plant_head", "purchase_manager", "director"], needs: "reports.view" }],
      ["flow-stages", "Where cases stand", "control-tower", { roles: ["finance"], needs: "budget.view budget.manage", section: "stages" }],
      ["flow-quality", "Quality of the flow", "control-tower", { roles: ["finance"], needs: "budget.view budget.manage", section: "quality" }],
    ] },
    { key: "invoices", label: "Invoices", icon: "file-invoice", roles: ["ap"], tabs: [
      ["invoices", "Invoices"],
    ] },
    { key: "reconciliation", label: "Reconciliation", icon: "scale", roles: ["ap", "finance"], tabs: [
      ["grni", "Received not invoiced", "reconciliation", { needs: "invoice.view payment.view", section: "grni" }],
      ["bank", "Bank Lines", "reconciliation", { roles: ["finance"], needs: "payment.view payment.propose", section: "bank" }],
      ["supplier-statements", "Supplier Statements", "reconciliation", { section: "statements" }],
      ["msme", "MSME dues", "reconciliation", { section: "msme" }],
      ["trace", "Order Trace", "reconciliation", { needs: "track.view", section: "trace" }],
      ["gstr2b", "GSTR-2B Reconciliation", "close", { roles: ["ap"], needs: "gst.reconcile", section: "gst" }],
    ] },
    { key: "payments", label: "Payments", icon: "credit-card", roles: ["finance"], tabs: [
      ["due", "Due", "payments", { needs: "payment.propose tds.confirm", section: "due" }],
      ["tds", "TDS to confirm", "payments", { needs: "payment.propose tds.confirm", section: "tds" }],
      ["runs", "Runs", "payments", { section: "runs" }],
      ["advances", "Advances", "payments", { section: "advances" }],
      ["bank-verification", "Bank Verification", "vendors", { needs: "supplier.verify_bank" }],
    ] },
    { key: "budgets-period-close", label: "Budgets & Period Close", icon: "lock-square", roles: ["finance"], tabs: [
      ["budgets", "Budgets", "control-tower", { needs: "budget.view budget.manage", section: "budgets" }],
      ["period-close", "Period Close", "close", { needs: "budget.manage payment.view", section: "month" }],
      ["prices", "Price variance", "close", { needs: "budget.manage payment.view", section: "prices" }],
      ["order-closure", "Order Closure", "close", { section: "orders" }],
      ["commitments", "Open PO Commitments", "po-commitments", { needs: "commitments.view" }],
    ] },
    { key: "configuration", label: "Configuration", icon: "settings", tabs: [
      ["company", "Company", "configuration-company"],
      ["people-roles", "Users and roles", "configuration-people"],
      ["approvals", "Approval rules", "configuration-approvals"],
      ["buying-rules", "Buying rules", "configuration-buying"],
      ["policies", "Policies", "configuration-policies"],
      ["automation", "Automation", "configuration-automation"],
      ["ai-models", "AI models", "configuration-ai-models"],
      ["email", "Email", "configuration-email", { needs: "admin.settings" }],
      ["go-live", "Go-live", "configuration-go-live"],
      ["help", "Help Centre"],
    ] },
    { key: "integrations", label: "Integrations", icon: "plug", roles: ["admin"], tabs: [
      ["erp", "ERP", "erp", { section: "onboarding", sections: [
        ["onboarding", "Onboarding"], ["integrations", "Integrations"], ["master-data", "ERP master data"],
      ] }], ...MASTER_TABS,
    ] },
    { key: "audit-jobs", label: "Audit & Jobs", icon: "history", tabs: [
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

  permits(needs) {
    return !needs || Auth.can(...needs.split(" "));
  },

  visibleMenus() {
    const roles = WorkViews.keys();
    const customRole = roles.some((key) => !Object.hasOwn(WorkViews.labels, key));
    const holdsRole = (required) => !required || required.some((key) => roles.includes(key));
    const menuGrant = {
      "purchase-requisitions": "request.create request.view_own", "material-planning": "mrp.run mrp.release",
      "goods-receipt": "grn.create", "purchasing-workbench": "rfq.create po.create po.send",
      "supplier-management": "supplier.propose contract.manage", approvals: "request.approve po.approve invoice.approve payment.approve",
      reconciliation: "invoice.view payment.view",
      configuration: "admin.settings admin.users admin.rules",
    };
    return this.menus.flatMap((menu) => {
      if (menu.key === "service-confirmations" && !this.openServices) return [];
      if (menu.key === "reports" && !holdsRole(menu.roles)) return [];
      if (!holdsRole(menu.roles) && !(customRole && menu.key !== "procurement-overview" && this.permits(menuGrant[menu.key]))) return [];
      const tabs = this.tabs(menu).filter((tab) => (
        (holdsRole(tab.roles) || (customRole && menu.key !== "procurement-overview" && this.permits(tab.needs))) &&
        this.permits(tab.needs) && (tab.route !== "help" || this.permits(menuGrant.configuration))
      ));
      if (menu.key === "approvals" && !this.permits(menuGrant.approvals)) return [];
      if (menu.key === "material-planning" && !this.permits(menuGrant["material-planning"])) return [];
      return tabs.length ? [{ ...menu, tabs }] : [];
    });
  },

  tabs(menu) {
    const catalog = document.getElementById("navCatalog").content;
    return menu.tabs.map(([key, label, route = key, options = {}]) => ({
      key, label, route, needs: catalog.querySelector(`[data-route="${route}"]`)?.dataset.needs, ...options,
    }));
  },

  href(menu, tab, id = "") {
    const path = menu === tab.key && menu === tab.route ? menu : `${menu}/${tab.key}`;
    return `#/${path}${id ? `/${id}` : ""}`;
  },

  sectionsFor(menu, tab) {
    return (tab.sections || []).filter(([section]) =>
      !menu.tabs.some((other) => other !== tab && other.route === tab.route && other.section === section));
  },

  renderSections(container, { menu, tab, section, params, id }) {
    if (!section || id) return;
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
    this.visible = this.visibleMenus();
    if (this.countOwner !== Auth.me) {
      this.countOwner = Auth.me;
      this.counts = new Map();
      this.expanded = new Set(WorkViews.active() === "buyer" ? ["purchasing-workbench"] : []);
    }
    host.replaceChildren(...this.visible.map((menu) => {
      const link = document.createElement("a");
      link.className = "nav-item";
      link.dataset.route = menu.key;
      const approvalExceptions = menu.key === "exceptions" && this.visible.some((area) => area.key === "approvals");
      link.href = approvalExceptions ? "#/approvals/exceptions" : this.href(menu.key, menu.tabs[0]);
      link.innerHTML = `<i class="ti ti-${menu.icon}" aria-hidden="true"></i><span>${escapeHtml(menu.label)}</span>`;
      const sidebarTabs = menu.tabs.filter((tab) => tab.inSidebar !== false);
      if (sidebarTabs.length < 2 && menu.tabs[0] === sidebarTabs[0]) return link;
      const group = document.createElement("div");
      group.className = "suite-nav-area";
      const sub = document.createElement("div");
      sub.className = "suite-nav-sub";
      sub.id = `nav-${menu.key}`;
      sub.hidden = !this.expanded.has(menu.key);
      sub.innerHTML = sidebarTabs.map((tab) =>
        `<a class="nav-item" href="${this.href(menu.key, tab)}" data-nav-tab="${tab.key}"><span${tab.term ? ` data-label="${tab.term}"` : ""}>${escapeHtml(tab.label)}</span><span class="nav-count" hidden></span></a>`).join("");
      const toggle = document.createElement("button");
      toggle.type = "button";
      toggle.className = "icon-btn suite-nav-toggle";
      toggle.setAttribute("aria-controls", sub.id);
      toggle.setAttribute("aria-expanded", String(!sub.hidden));
      toggle.setAttribute("aria-label", `${menu.label} pages`);
      toggle.innerHTML = '<i class="ti ti-chevron-down" aria-hidden="true"></i>';
      toggle.onclick = () => this.openArea(menu.key, sub.hidden);
      const row = document.createElement("div");
      row.className = "suite-nav-row";
      row.append(link, toggle);
      group.append(row, sub);
      return group;
    }));
    this.reveal(Router.context?.menu?.key || (window.location.hash ? "" : "dashboard"));
    this.markTab(Router.context?.menu, Router.context?.tab);
    for (const [area, counts] of this.counts) this.setCounts(area, counts);
  },

  openArea(key, open) {
    const sub = document.getElementById(`nav-${key}`);
    if (!sub) return;
    sub.hidden = !open;
    sub.previousElementSibling.querySelector("button").setAttribute("aria-expanded", String(open));
    if (open) this.expanded.add(key);
    else this.expanded.delete(key);
  },

  setCounts(area, counts) {
    this.counts?.set(area, counts);
    document.getElementById(`nav-${area}`)?.querySelectorAll("[data-nav-tab]").forEach((link) => {
      const badge = link.querySelector(".nav-count");
      const count = counts[link.dataset.navTab];
      badge.hidden = count == null;
      badge.textContent = count ?? "";
    });
  },

  reveal(key) {
    if (key === "approvals" && Router.context?.tab?.key === "exceptions") key = "exceptions";
    if (key && this.activeArea !== key) this.openArea(key, true);
    this.activeArea = key;
    document.querySelectorAll("#navList .nav-item[data-route]").forEach((item) => {
      const active = item.dataset.route === key;
      item.classList.toggle("active", active);
      if (active) {
        item.setAttribute("aria-current", "page");
        if (typeof item.scrollIntoView === "function") item.scrollIntoView({ block: "nearest" });
      } else item.removeAttribute("aria-current");
    });
  },

  markTab(menu, active) {
    document.querySelectorAll("#navGroups [data-nav-tab]").forEach((link) => {
      const current = link.closest(".suite-nav-sub").id === `nav-${menu?.key}` && link.dataset.navTab === active?.key;
      link.classList.toggle("active", current);
      if (current) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
  },

  renderTabs(menu, active, pageTitle = "") {
    const host = document.getElementById("workTabs");
    this.markTab(menu, active);
    host.hidden = !menu || !active;
    if (host.hidden) return;
    const matchesTitle = (label) => label.trim().toLowerCase() === pageTitle.trim().toLowerCase();
    const samePage = menu.key === active.key || menu.label === active.label || matchesTitle(menu.label);
    if (samePage || menu.key === "approvals" && active.key === "exceptions") {
      host.hidden = true;
      host.replaceChildren();
      return;
    }
    const base = `<a href="${this.href(menu.key, menu.tabs[0])}">${escapeHtml(menu.label)}</a>`;
    const parent = Router.context?.id && !samePage && !matchesTitle(active.label)
      ? `<i class="ti ti-chevron-right" aria-hidden="true"></i><a href="${this.href(menu.key, active)}"${active.term ? ` data-label="${active.term}"` : ""}>${escapeHtml(active.label)}</a>` : "";
    host.innerHTML = base + parent;
    this.applyLabels();
  },

  async applyLabels() {
    await Labels.load();
    document.querySelectorAll("#navList [data-label], #workTabs [data-label]").forEach((el) => {
      const term = el.dataset.label;
      if (Object.hasOwn(Labels.words || {}, term)) el.textContent = Labels.term(term, 2);
    });
  },
};
