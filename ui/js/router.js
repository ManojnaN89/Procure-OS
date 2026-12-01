/** The work areas route to existing views. Flat hashes still open the same records. */
const Router = {
  routes: {
    "my-work": WorkspacePage,
    dashboard: Dashboard,
    decisions: DecisionsView,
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
    setup: SetupView,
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
    const [path, query] = (hash.replace(/^#\//, "") || "dashboard").split("?");
    const [key, part, record] = path.split("/");
    const params = Object.fromEntries(new URLSearchParams(query));
    const menu = Nav.visible?.find((area) => area.key === key);
    if (key === "reconciliation" && part === "supplier-statements" && params.tab === "trace") {
      const trace = menu?.tabs.find((tab) => tab.key === "trace");
      if (trace) return this.areaContext(menu, trace, record, params);
    }
    if (key === "service-confirmations" && !menu) return { route: "services", id: record, params };
    const named = menu?.tabs.find((tab) => tab.key === part || !part && tab.key === params.tab);
    if (named && !part) delete params.tab;
    if (named || (menu && !part && !Object.hasOwn(this.routes, key))) {
      const tab = named || menu.tabs[0];
      return this.areaContext(menu, tab, record, params);
    }

    // Old links continue to address the underlying view, with its new menu and tab highlighted.
    const areas = Nav.visible || [];
    if (!part) {
      const route = key === "payments" && params.tab === "bank" ? "reconciliation" : key;
      const sectionLinks = areas.flatMap((area) => area.tabs
        .filter((tab) => tab.route === route && tab.section)
        .map((tab) => ({ area, tab })));
      const defaults = { reconciliation: "grni", payments: "runs", close: "orders", "control-tower": "stages", settings: "mine" };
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
      return this.filteredExceptions(workArea ? tab?.kinds : null, params);
    }
    if (route === "receiving" && context.menu?.key === "quality-inspection" && !context.id) {
      const pending = tab.key === "pending";
      return Object.assign(Object.create(ReceivingView), {
        paintReceipts(rows) {
          const inspections = rows.filter((row) => pending ? row.inspection === "pending" : ["passed", "failed"].includes(row.inspection));
          if (inspections.length) return ReceivingView.paintReceipts.call(this, inspections);
          const wrap = document.getElementById("receiptsWrap");
          if (wrap) wrap.innerHTML = UI.emptyState({ title: pending ? "No inspections pending" : "No completed inspections", compact: true });
        },
      });
    }
    if (route === "payments" && tab?.key === "history" && workArea && !context.id) return null;
    if (Object.hasOwn(this.routes, route)) return this.routes[route];
    return this.optionalView(route);
  },

  /** Apply the work-area filter before the existing view draws its counts, rows and actions. */
  filteredExceptions(kinds, params) {
    return Object.create(ExceptionsView, {
      failedJobs: { value: kinds?.length === 1 && kinds[0] === "job_failed" },
      all: {
        get() { return this.filtered || []; },
        set(rows) { this.filtered = kinds ? rows.filter((row) => kinds.includes(row.kind)) : rows; },
      },
      load: { value: async function () {
        await ExceptionsView.load.call(this);
        const select = document.getElementById("excKind");
        if (!select || Router.currentView !== this) return;
        if (kinds) [...select.options].filter((o) => o.value && !kinds.includes(o.value)).forEach((o) => o.remove());
        if (!this.initialFilterApplied) {
          this.initialFilterApplied = true;
          this.kind = [...select.options].some((o) => o.value === params.kind) ? params.kind : "";
          this.mine = params.mine === "true";
          document.getElementById("excMine").checked = this.mine;
          this.apply();
          this.tiles();
        }
      } },
    });
  },

  /** Visit the same list with its normal controls set to the chosen tab. */
  selectTab(container, context) {
    const { menu, tab, route, id, params, workArea, section } = context;
    if (!workArea && !params.tab) return;
    const heading = container.querySelector("h1");
    if (heading && workArea && !id && !tab.term) {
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
      const mayReport = Auth.can("admin.settings", "rfq.create", "po.create", "po.send") ||
        Auth.can("po.approve") && WorkViews.keys().some((key) => ["director", "purchase_manager"].includes(key));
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
      } else if (["audit", "roles-permissions", "forward-buys"].includes(route) || route === "payments" && tab?.key === "history") {
        await this.renderRegister(container, route);
      } else if (["automated-report", "procurement-overview", "demand-forecast"].includes(route)) {
        const titles = {
          "automated-report": "Automated Purchasing Report", "procurement-overview": "Procurement Overview",
          "demand-forecast": "Demand Forecast",
        };
        const text = route === "demand-forecast" ? "Demand forecast data is not available yet." : "This view is currently unavailable.";
        this.unavailable(container, titles[route], text);
      } else {
        await Dashboard.render(container);
      }
      if (this.turn !== turn) return;
      this.selectTab(container, context);
      Nav.renderSections(container, context);
      if (typeof TrackView !== "undefined") TrackView.attach(container, route, id);
      ExportList.attach(route, id);
      ListSearch.attach(route, id);
      this.applyListFilters(container, context);
      this.title();
    } catch (error) {
      if (this.turn !== turn) return;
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
    if (route === "returns" && params.hold) {
      const input = [...container.querySelectorAll('input[name="holdChoice"]')].find((row) => row.value === params.hold);
      if (input) { input.click(); input.scrollIntoView({ block: "nearest" }); }
    }
    if (route === "payments" && !id && section === "due") {
      fill("#runDate", params.on);
      fill("#runWindow", params.window);
      if (params.on || params.window || params.filter) container.querySelector("#previewRun")?.click();
    }
    if (route === "close" && fill("#closeFy", params.fy)) container.querySelector("#closeLoad")?.click();
  },

  unavailable(container, title, text) {
    container.innerHTML = `<div class="page-header"><h1>${escapeHtml(title)}</h1></div>${UI.emptyState({ title: text })}`;
    this.title();
  },

  async renderRegister(container, route) {
    const esc = escapeHtml;
    const link = (route, id) => `<a class="doc-no" href="#/${route}/${encodeURIComponent(id)}">${esc(id)}</a>`;
    const content = {
      audit: {
        title: "Audit", url: "/api/admin/audit", needs: "audit.view", more: "/admin/audit", moreLabel: "Open audit search",
        headers: ["Time", "Actor", "Action", "Record", "Reason"],
        rows: (data) => data.map((r) => [UI.dateTime(r.at), esc(UI.actor(r)), esc(r.action), esc([r.entity, r.entity_id].filter(Boolean).join(" ")), esc(r.reason || "—")]),
      },
      "roles-permissions": {
        title: "Roles & Permissions", url: "/api/setup/roles", needs: "admin.users", more: "/admin/setup", moreLabel: "Manage roles in Company setup",
        headers: ["Role", "Permissions"],
        rows: (data) => {
          const labels = new Map(data.permissions.map((p) => [p.action, p.label]));
          return data.roles.map((r) => [esc(r.role), r.permissions.length ? esc(r.permissions.map((action) => labels.get(action) || action).join(" · ")) : "—"]);
        },
      },
      "forward-buys": {
        title: "Forward Buys", url: "/api/forward-buys", needs: "po.create price.view sourcing.route_approve",
        headers: ["Requisition", "Item", "Location", "Quantity", "Value", "Status"],
        rows: (data) => data.forward_buys.map((r) => [link("requisitions", r.request_no), esc(r.item_code), esc(r.location_code), esc(`${formatQty(r.qty)} ${r.uom}`), UI.money(r.value), statusBadge(r.status)]),
      },
      payments: {
        title: "Payment History", url: "/api/payment-runs", needs: "payment.view payment.approve",
        headers: ["Run", "Run date", "Payments", "Total", "Status"],
        rows: (data) => data.filter((r) => ["paid", "cancelled", "file_generated"].includes(r.status))
          .map((r) => [link("payments", r.id), UI.date(r.run_date), esc(r.payments), UI.money(r.total), PaymentsView.status(r.status)]),
      },
    }[route];
    if (!Nav.permits(content.needs)) {
      container.innerHTML = UI.noAccess({ what: content.title });
      return;
    }
    container.innerHTML = `<div class="page-header page-header-row"><h1>${esc(content.title)}</h1>
      ${content.more ? `<div class="page-actions"><a class="btn" href="${content.more}">${esc(content.moreLabel)}</a></div>` : ""}</div>
      <div class="table-wrap" id="tableWrap">${UI.loadingState(4, "Loading…")}</div>`;
    const host = container.querySelector("#tableWrap");
    const data = await API.getJSON(content.url);
    if (!host.isConnected) return;
    const rows = content.rows(data);
    host.innerHTML = rows.length ? `<table class="data-table"><thead><tr>${content.headers.map((name) => `<th scope="col">${esc(name)}</th>`).join("")}</tr></thead>
      <tbody>${rows.map((cells) => `<tr>${cells.map((cell) => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody></table>`
      : UI.emptyState({ title: "No records yet" });
    UI.enhanceTables(host);
  },

  title() {
    const heading = document.querySelector("#appContent h1");
    const name = heading?.textContent.trim();
    document.title = name ? `${name} · ProcureOS` : "ProcureOS";
  },
};
