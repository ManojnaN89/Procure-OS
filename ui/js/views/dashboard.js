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

  bars(rows, { limit = rows.length } = {}) {
    const esc = escapeHtml;
    const plot = (points) => `<div class="dashboard-bars">${points.map(({ label, value, fill, tone, href, title }) => {
      const tag = href ? "a" : "div";
      return `<${tag}${href ? ` href="${esc(href)}"` : ""}${title ? ` title="${esc(title)}"` : ""}>
        <span class="dashboard-bar-label"><span>${esc(label)}</span><span>${esc(value)}</span></span>
        ${this.coverage([{ count: fill, tone }], 100)}</${tag}>`;
    }).join("")}</div>`;
    return plot(rows.slice(0, limit)) + (rows.length > limit ? DashKit.moreRows(`View all (${rows.length})`, plot(rows.slice(limit))) : "");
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
      .dashboard-recommendation-line { color: var(--color-ai-text); font-size: var(--text-sm); font-weight: 400; }
      .suite-buyer-side .work-recs--dashboard[data-expanded="true"] { max-inline-size: none; margin-inline-start: 0; }
      .dashboard-restock .dashboard-recommendations { background: var(--color-surface); border-color: var(--color-border); }
      .dashboard-restock .dashboard-recommendations .ai-card-label { display: flex; }
      .dash-kit [data-dashboard-recommendations] .work-recs--dashboard { inline-size: 100%; max-inline-size: none; }
      .director-autopilot-activity > summary { padding: var(--space-2) var(--dash-inset); cursor: pointer; }
      .director-autopilot-activity .ap-dashboard-lists { border-top: 1px solid var(--dash-border); }
      .dashboard-bars { display: grid; gap: var(--space-3); padding: 0 var(--dash-inset) var(--dash-inset); }
      .dashboard-bars > * { display: grid; gap: var(--space-1); color: var(--color-text); text-decoration: none; }
      .dashboard-bars a:hover .dashboard-bar-label { text-decoration: underline; }
      .dashboard-bar-label { display: flex; justify-content: space-between; gap: var(--space-2); font-size: var(--text-sm); }
      .suite-buyer-side .dashboard-bars { gap: var(--space-2); }
      .dashboard-bar-label > :last-child { text-align: end; white-space: nowrap; font-variant-numeric: tabular-nums; }
      .dashboard-bars .dashboard-coverage { margin-block-start: 0; }
    `;
    document.head.append(style);
  },

  async render(container) {
    const context = Router.context;
    if (context?.params?.show === "recommendations") return WorkRecommendations.render(container);
    const board = WorkViews.board();
    if (board && !context?.params?.queue && await HomeBoard.render(container, board)) return;
    const combined = WorkViews.dashboard();
    if (combined) return WorkspaceHome.render(container, combined, context?.params?.queue);
    const role = WorkViews.active();
    this.installStyles();
    const host = document.createElement("div");
    container.replaceChildren(host);
    DashKit.polish(host, role);
    if (!RoleDashboards.has(role)) {
      await WorkspacePage.render(host, { dashboard: true });
      if (host.isConnected && Router.context === context) this.mountInsights(host);
      return;
    }
    await RoleDashboards.render(role, host, {
      api: API, me: Auth.me, role,
      openRoute: (route, params) => Router.go(route, params),
      mountInsights: () => {
        if (host.isConnected && Router.context === context) this.mountInsights(host, { fallback: false });
      },
    });
    if (!host.isConnected) return;
    if (role === "admin" && Nav.inOnboarding() && Nav.setupAdmin()) void this.setupWork(host);
    host.addEventListener("click", (event) => {
      const button = event.target.closest("[data-guide-dashboard]");
      if (button) GuideMeView.startTour(host, button);
    });
    this.mountInsights(host);
    if (!["buyer", "director"].includes(role)) AutopilotUI.mountDashboard(host, { role, plant: Router.context?.params?.plant });
    if (DecisionsView.canReadHistory() && !["plant_head", "purchase_manager", "director"].includes(role)) {
      const history = document.createElement("div");
      history.className = "dash-kit u-mt-3";
      history.innerHTML = DashKit.section({ title: "My decisions", secondary: "history", body: "<div data-decided-dashboard></div>" });
      host.append(history);
      const update = () => void DecisionsView.mountHistory(history.querySelector("[data-decided-dashboard]"), { compact: true });
      host.addEventListener("decisionchanged", update);
      update();
    }
  },

  async setupWork(host) {
    const work = host.querySelector('[data-money-card="work"]');
    if (!work) return;
    const row = document.createElement("div");
    row.className = "company-setup-dashboard-row";
    row.innerHTML = '<span data-setup-task>Checking readiness…</span><a class="btn btn-primary btn-sm" href="#/company-setup">Continue onboarding</a>';
    const place = () => {
      const list = work.querySelector("[data-money-work]");
      if (list && !work.contains(row)) list.before(row);
    };
    place();
    new MutationObserver(place).observe(work, { childList: true, subtree: true });
    const summary = row.querySelector("[data-setup-task]");
    try {
      summary.textContent = CompanySetupView.nextTask(await Nav.setupChecklist({ refresh: true }));
    } catch {
      summary.textContent = "Open Company onboarding to check readiness.";
    }
  },

  mountInsights(host, { fallback = true } = {}) {
    const { queue, opsQueue, money_work } = Router.context?.params || {};
    const recommendations = host.querySelector("[data-dashboard-recommendations]");
    if (!recommendations && !fallback) return;
    if (!recommendations && !queue && !opsQueue && !money_work && Auth.can(...WorkRecommendations.permissions)) {
      const outlet = document.createElement("div");
      outlet.dataset.dashboardRecommendations = "";
      host.append(outlet);
    }
    if (!opsQueue && Auth.can("material.manage", "replenishment.run") && !host.querySelector(".dashboard-restock")) {
      const restock = document.createElement("div");
      restock.className = "dashboard-restock";
      const outlet = host.querySelector("[data-dashboard-restock]") || host;
      outlet.append(restock);
      restock.dashboardLoad = WorkspaceView.restockCards(restock);
    }
    WorkRecommendations.attachDashboard(host, { present: WorkViews.active() === "requester" ? this.requesterInsight : undefined });
  },

  requesterInsight(card) {
    if (card.subject.type !== "request") return;
    const facts = new Map(card.facts.map(({ label, value }) => [label, value]));
    const request = card.subject.ref;
    const points = [];
    if (card.title === "Combine open requests") {
      const matches = card.facts.filter(({ label, source }) =>
        source?.type === "request" && !["First request", "Second request"].includes(label));
      const items = [...new Set(matches.map(({ label }) => label))].join(", ");
      const first = facts.get("First request");
      const second = facts.get("Second request");
      if (!first || !second) return;
      points.push(`${first} and ${second} ask for the same ${matches.length ? "materials" : "item"} at one delivery location.`);
      if (items) points.push(`Both requests list ${items}.`);
      points.push("Check both requests and tell Purchasing if they can be bought together.");
    } else if (card.title === "Possible duplicate request") {
      const other = facts.get("Other request");
      if (!other) return;
      const item = facts.get("Matching items");
      points.push(`${request} and ${other} may cover the same need.`);
      if (item) points.push(`Both requests list ${item}.`);
      points.push("Check the other request before submitting or ordering the same item again.");
    } else if (card.title === "Lower-cost alternative") {
      const item = facts.get("Item");
      points.push(`${request} has a lower-cost option${item ? ` for ${item}` : ""}.`);
      points.push("Open the request and check whether the option meets your need.");
    } else {
      return;
    }
    return { text: `<span class="work-recs-brief">${escapeHtml(points.join("\n"))}</span>
      <span class="work-recs-advice">${escapeHtml(card.advice)}</span>` };
  },

  // The control tower's headline figures. Kept for ControlTowerView, which draws them as its own KPI row.
  figures(d) {
    return DashKit.figures([
      { label: "Ordered", value: UI.money(d.total_po_value), sub: d.purchase_orders == null ? "" : plural(d.purchase_orders, "order"),
        href: Auth.can("po.create", "po.approve", "po.send", "grn.create", "invoice.view") ? "#/purchase-orders" : "" },
      { label: "Paid", value: UI.money(d.paid_total), sub: d.invoices_to_pay == null ? "" : plural(d.invoices_to_pay, "invoice due", "invoices due"),
        href: Auth.can("payment.view", "payment.propose", "payment.approve") ? "#/payments" : "" },
      { label: "Blocked invoices", value: d.blocked_invoices ?? "—",
        href: Auth.can("invoice.view", "invoice.book", "invoice.match", "invoice.approve") ? "#/invoices?tab=blocked" : "",
        tone: d.blocked_invoices > 0 ? "danger" : "" },
      { label: "Open RFQs", value: d.open_rfqs ?? "—", sub: d.vendors == null ? "" : plural(d.vendors, "active supplier"),
        href: Auth.can("rfq.create", "rfq.send", "po.approve") ? "#/rfqs" : "" },
    ].map(DashKit.figure), "Control tower figures");
  },
};
