/** The selected work view, with the person's own work as the default dashboard. */
const Dashboard = {
  filters(fields, attributes = "") {
    return `<details class="suite-overflow dashboard-filters"><summary class="btn btn-sm">Filters</summary>
      <form class="suite-overflow-body dash-header-form" ${attributes}>${fields}</form></details>`;
  },

  heading(me, today, title, count, place) {
    return DashKit.heading(me, today, title, count, { place: UI.placeName(place) });
  },

  coverage(segments, total) {
    if (!total) return "";
    const text = segments.map((segment) => segment.text).filter(Boolean).join(" · ");
    return `<div class="dashboard-coverage"><div class="dashboard-coverage-track" aria-hidden="true">${segments.map(({ count, tone }) =>
      `<span style="width:${100 * count / total}%;background:var(--color-${tone})"></span>`).join("")}</div>
      ${text ? `<small>${escapeHtml(text)}</small>` : ""}</div>`;
  },

  bars(rows) {
    const esc = escapeHtml;
    return `<div class="dashboard-bars">${rows.map(({ label, value, fill, tone, href, title }) => {
      const tag = href ? "a" : "div";
      return `<${tag}${href ? ` href="${esc(href)}"` : ""}${title ? ` title="${esc(title)}"` : ""}>
        <span class="dashboard-bar-label"><span>${esc(label)}</span><span>${esc(value)}</span></span>
        ${this.coverage([{ count: fill, tone }], 100)}</${tag}>`;
    }).join("")}</div>`;
  },

  installStyles() {
    if (document.getElementById("role-dashboard-styles")) return;
    const style = document.createElement("style");
    style.id = "role-dashboard-styles";
    style.textContent = `
      .dash-kit .dashboard-filters > form {
        display: grid; min-inline-size: max(13rem, 100%); gap: var(--space-3); padding: var(--space-3);
      }
      .suite-buyer-work.card:has(.dashboard-filters[open]) { overflow: visible; }
      .dashboard-coverage { min-width: 0; margin-block-start: var(--space-2); color: var(--dash-muted); }
      .dashboard-coverage-track { display: flex; overflow: hidden; height: 8px; background: var(--color-border); border-radius: 999px; }
      .dashboard-coverage small { display: block; margin-block-start: var(--space-1); font-weight: 400; }
      .dashboard-recommendation-line { grid-column: 2; color: var(--color-ai-text); font-size: var(--text-sm); font-weight: 400; }
      .dash-row-content > [data-dashboard-approval] { margin: 0; accent-color: var(--color-primary); }
      .dashboard-recommendations .ai-card-text, .dashboard-restock .ai-card-text {
        display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden;
      }
      [data-decided-dashboard] .dash-row {
        grid-template-columns: minmax(0, 1fr) max-content max-content;
        grid-template-areas: "content status action";
      }
      [data-decided-dashboard] .dash-row-meta { display: none; }
      [data-decided-dashboard] .dash-row-action { white-space: nowrap; }
      [data-director-risks] > .dash-section { background: var(--color-ai-soft); }
      [data-director-risks] h2 { color: var(--color-ai-text); }
      .director-autopilot-activity > summary { padding: var(--space-2) var(--dash-inset); cursor: pointer; }
      .director-autopilot-activity .ap-dashboard-lists { border-top: 1px solid var(--dash-border); }
      .dash-row-content:has(> .dashboard-work-icon) { position: relative; padding-inline-start: 44px; }
      .dashboard-work-icon { position: absolute; inset-inline-start: 0; inset-block-start: 50%; transform: translateY(-50%);
        display: grid; place-items: center; width: 32px; height: 32px; border-radius: var(--radius-md);
        background: var(--color-primary-soft); color: var(--color-primary-text); }
      .dashboard-work-icon.is-info { background: var(--color-info-soft); color: var(--color-info-text); }
      .dashboard-work-icon.is-ai { background: var(--color-ai-soft); color: var(--color-ai-text); }
      .dashboard-bars { display: grid; gap: var(--space-3); padding: 0 var(--dash-inset) var(--dash-inset); }
      .dashboard-bars > * { display: grid; gap: var(--space-1); color: var(--color-text); text-decoration: none; }
      .dashboard-bars a:hover .dashboard-bar-label { text-decoration: underline; }
      .dashboard-bar-label { display: flex; justify-content: space-between; gap: var(--space-2); font-size: var(--text-sm); }
      .dashboard-bar-label > :last-child { text-align: end; white-space: nowrap; font-variant-numeric: tabular-nums; }
      .dashboard-bars .dashboard-coverage { margin-block-start: 0; }
    `;
    document.head.append(style);
  },

  async render(container) {
    if (Router.context?.params?.show === "recommendations") return WorkRecommendations.render(container);
    const role = WorkViews.active();
    this.installStyles();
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
    host.addEventListener("click", (event) => {
      const button = event.target.closest("[data-guide-dashboard]");
      if (button) GuideMeView.startTour(host, button);
    });
    this.mountRestock(host);
    if (!["buyer", "director"].includes(role)) AutopilotUI.mountDashboard(host, { role, plant: Router.context?.params?.plant });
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
    if (Router.context?.params?.opsQueue) return;
    if (!Auth.can("material.manage", "replenishment.run")) return;
    const restock = document.createElement("div");
    restock.className = "dashboard-restock";
    const outlet = host.querySelector("[data-dashboard-restock]") || host;
    outlet.append(restock);
    restock.dashboardLoad = WorkspaceView.restockCards(restock);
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
