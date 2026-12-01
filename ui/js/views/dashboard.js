/** The selected work view, with the existing workspace as the default dashboard. */
const Dashboard = {
  async render(container) {
    const role = WorkViews.active();
    if (!RoleDashboards.has(role)) {
      const result = WorkspacePage.render(container);
      container.querySelector("h1").textContent = "Dashboard";
      return result;
    }
    const host = document.createElement("div");
    container.replaceChildren(host);
    await RoleDashboards.render(role, host, {
      api: API, me: Auth.me, role,
      openRoute: (route, params) => Router.go(route, params),
    });
    if (host.isConnected && role !== "buyer") AutopilotUI.mountDashboard(host, { role, plant: Router.context?.params?.plant });
  },

  // The control tower's headline figures. Kept for ControlTowerView, which draws them as its own KPI row.
  figures(d) {
    return `<div class="stat-grid">
      ${UI.kpi({ label: "Ordered", value: UI.money(d.total_po_value), sub: d.purchase_orders == null ? "" : plural(d.purchase_orders, "order"), href: "#/purchase-orders" })}
      ${UI.kpi({ label: "Paid", value: UI.money(d.paid_total), sub: d.invoices_to_pay == null ? "" : plural(d.invoices_to_pay, "invoice due", "invoices due"), href: "#/payments" })}
      ${UI.kpi({ label: "Blocked Invoices", value: d.blocked_invoices ?? "—", href: "#/invoices", tone: d.blocked_invoices > 0 ? "danger" : "" })}
      ${UI.kpi({ label: "Open RFQs", value: d.open_rfqs ?? "—", sub: d.vendors == null ? "" : plural(d.vendors, "active supplier"), href: "#/rfqs" })}
    </div>`;
  },
};
