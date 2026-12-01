/** The selected work view, with the person's own work as the default dashboard. */
const Dashboard = {
  async render(container) {
    const role = WorkViews.active();
    if (!RoleDashboards.has(role)) {
      const context = Router.context;
      await WorkspacePage.render(container, { dashboard: true });
      if (Router.context === context) this.mountRestock(container);
      return;
    }
    const host = document.createElement("div");
    container.replaceChildren(host);
    await RoleDashboards.render(role, host, {
      api: API, me: Auth.me, role,
      openRoute: (route, params) => Router.go(route, params),
    });
    if (!host.isConnected) return;
    this.mountRestock(host);
    if (role !== "buyer") AutopilotUI.mountDashboard(host, { role, plant: Router.context?.params?.plant });
    if (DecisionsView.canReadHistory() && !["plant_head", "purchase_manager", "director"].includes(role)) {
      const history = document.createElement("div");
      history.className = "dash-kit u-mt-3";
      history.innerHTML = DashKit.section({ title: "Decided by me", body: "<div data-decided-dashboard></div>" });
      host.append(history);
      const update = () => void DecisionsView.mountHistory(history.querySelector("[data-decided-dashboard]"), { compact: true });
      host.addEventListener("decisionchanged", update);
      update();
    }
  },

  mountRestock(host) {
    if (!Auth.can("material.manage", "replenishment.run")) return;
    const restock = document.createElement("div");
    restock.className = "u-mt-3";
    host.append(restock);
    WorkspaceView.restockCards(restock);
  },

  // The control tower's headline figures. Kept for ControlTowerView, which draws them as its own KPI row.
  figures(d) {
    return `<div class="stat-grid">
      ${UI.kpi({ label: "Ordered", value: UI.money(d.total_po_value), sub: d.purchase_orders == null ? "" : plural(d.purchase_orders, "order"),
        href: Auth.can("po.create", "po.approve", "po.send", "grn.create", "invoice.view") ? "#/purchase-orders" : "" })}
      ${UI.kpi({ label: "Paid", value: UI.money(d.paid_total), sub: d.invoices_to_pay == null ? "" : plural(d.invoices_to_pay, "invoice due", "invoices due"),
        href: Auth.can("payment.view", "payment.propose", "payment.approve") ? "#/payments" : "" })}
      ${UI.kpi({ label: "Blocked invoices", value: d.blocked_invoices ?? "—",
        href: Auth.can("invoice.view", "invoice.book", "invoice.match", "invoice.approve") ? "#/invoices?tab=blocked" : "",
        tone: d.blocked_invoices > 0 ? "danger" : "" })}
      ${UI.kpi({ label: "Open RFQs", value: d.open_rfqs ?? "—", sub: d.vendors == null ? "" : plural(d.vendors, "active supplier"),
        href: Auth.can("rfq.create", "rfq.send", "po.approve") ? "#/rfqs" : "" })}
    </div>`;
  },
};
