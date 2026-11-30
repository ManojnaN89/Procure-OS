/** The selected work view, with the existing workspace as the default dashboard. */
const Dashboard = {
  render(container) {
    const role = WorkViews.active();
    if (!RoleDashboards.has(role)) {
      const result = WorkspacePage.render(container);
      container.querySelector("h1").textContent = "Dashboard";
      return result;
    }
    const host = document.createElement("div");
    container.replaceChildren(host);
    return RoleDashboards.render(role, host, {
      api: API, me: Auth.me, role,
      openRoute: (route, params) => Router.go(route, params),
    });
  },

  // The control tower's headline figures. Kept for ControlTowerView, which draws them as its own KPI row.
  figures(d) {
    return `<div class="stat-grid">
      ${UI.kpi({ label: "Ordered so far", value: formatCurrency(d.total_po_value), sub: `${plural(d.purchase_orders, "order")} placed`, href: "#/purchase-orders" })}
      ${UI.kpi({ label: "Paid so far", value: formatCurrency(d.paid_total), sub: d.invoices_to_pay ? `${plural(d.invoices_to_pay, "invoice")} still to pay` : "Nothing waits for payment", href: "#/payments" })}
      ${UI.kpi({ label: "Invoices blocked", value: String(d.blocked_invoices), sub: "held back by the match", href: "#/invoices", tone: d.blocked_invoices > 0 ? "danger" : "" })}
      ${UI.kpi({ label: "Quotations out", value: String(d.open_rfqs), sub: `${plural(d.vendors, "active supplier")}`, href: "#/rfqs" })}
    </div>`;
  },
};
