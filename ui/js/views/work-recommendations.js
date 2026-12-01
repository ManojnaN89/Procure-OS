const WorkRecommendations = {
  path: "/api/ai/cards/work/refresh",
  permissions: [
    "request.create", "request.view_own", "request.approve", "rfq.create", "po.create",
    "stock.issue", "material.manage", "invoice.view", "invoice.book", "invoice.match",
    "invoice.approve", "payment.propose", "payment.approve", "mrp.run",
  ],

  kinds: {
    requisitions: "request", rfqs: "rfq", contracts: "contract", vendors: "supplier",
    invoices: "invoice", "material-requests": "material_request",
  },

  groups: {
    contract: "Price and contracts", rfq: "Price and contracts", supplier: "Supplier risk",
    request: "Purchase requests", stock_item: "Stock and replenishment", invoice: "Invoices and payments",
    forecast: "Planning", material_request: "Planning",
  },

  links: "#/dashboard?show=recommendations",
  dashboardLimit: 3,

  unique(items, key) {
    const seen = new Set();
    return items.filter((item) => {
      const value = key(item);
      if (seen.has(value)) return false;
      seen.add(value);
      return true;
    });
  },

  factKey(facts) {
    return [...new Set(facts.map(({ label, value, unit, source }) =>
      JSON.stringify([label, value, unit, source?.type, source?.ref])))].sort();
  },

  dashboardCards(items) {
    return this.unique(items, (card) => JSON.stringify([
      card.subject.type, card.facts.length ? this.factKey(card.facts) : [card.subject.ref, card.title],
    ]));
  },

  attachPreview(panel, href) {
    if (!href?.startsWith("#/")) return;
    const { route, id, restricted } = Router.resolve(href);
    const body = panel.querySelector(".suite-side-body");
    if (body && id && !restricted && this.kinds[route]) this.attach(body, this.kinds[route], decodeURIComponent(id));
  },

  attachPage(root, route, id, params) {
    if (["dashboard", "my-work"].includes(route) && !id) {
      if (params?.show === "recommendations") return;
      if (params?.queue || params?.opsQueue || params?.money_work) return;
      const outlet = root.querySelector("[data-dashboard-recommendations]");
      this.attach(outlet || root, undefined, undefined, {
        dashboard: true, emptyState: Boolean(outlet), restock: root.querySelector(".dashboard-restock"),
      });
    } else if (this.kinds[route] && id && id !== "new") {
      this.attach(root, this.kinds[route], decodeURIComponent(id));
    } else if (route === "inventory" && params.advice_item) {
      this.attach(root, "stock_item", params.advice_item);
    } else if (route === "mrp" && !id) {
      this.attach(root, "forecast", params.forecast);
    }
  },

  attach(root, kind, ref, options = {}) {
    const allowed = Auth.can(...this.permissions);
    if ((!allowed && !options.emptyState) || root.querySelector("[data-work-recommendations]")) return;
    const host = document.createElement("section");
    host.dataset.workRecommendations = "";
    host.setAttribute("aria-label", "Recommendations");
    const heading = root.querySelector(".object-header, .page-header, .dash-header");
    if (heading) heading.after(host);
    else if (options.dashboard && !root.hasAttribute("data-dashboard-recommendations")) root.append(host);
    else root.prepend(host);
    if (allowed) void this.load(host, { kind, ref }, options);
    else void this.paintDashboard(host, [], { kind, ref }, options);
  },

  async render(root) {
    root.innerHTML = `<div class="page-header page-header-row"><div>
      ${UI.backLink("#/dashboard", "Dashboard")}
      <h1>Recommendations for you</h1></div></div>
      <section class="recommendation-page" data-work-recommendations>${UI.skeletonRows(3, "Loading recommendations")}</section>`;
    const host = root.querySelector("[data-work-recommendations]");
    if (!Auth.can(...this.permissions)) {
      host.innerHTML = UI.emptyState({ title: "No recommendations for this work view" });
      return;
    }
    await this.load(host, {}, { full: true });
  },

  async load(host, subject, options = {}) {
    try {
      const response = await Auth.fetch(this.path, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(subject),
      });
      if (!response.ok) throw await API.failure(this.path, response);
      const { items } = await response.json();
      if (options.dashboard) await this.paintDashboard(host, items, subject, options);
      else if (host.isConnected) this.paint(host, items, subject, options);
    } catch (error) {
      if (!host.isConnected) return;
      if (error.status === 403 && !options.full) {
        if (options.dashboard) await this.paintDashboard(host, [], subject, options);
        return;
      }
      host.innerHTML = UI.errorState({ title: "Recommendations could not load", text: "Reload the page to try again." });
    }
  },

  async paintDashboard(host, items, subject, options) {
    const { restock } = options;
    if (restock) await restock.dashboardLoad;
    if (host.isConnected) this.paint(host, items, subject, {
      ...options, reserved: restock?.querySelectorAll("[data-restock-card]").length || 0,
    });
  },

  paint(host, items, subject, { dashboard = false, full = false, reserved = 0 } = {}) {
    const cards = (rows) => rows.map((card) => this.card(card, subject.ref, dashboard)).join("");
    const distinct = dashboard ? this.dashboardCards(items) : items;
    const shown = dashboard ? distinct.slice(0, this.dashboardLimit - reserved) : distinct;
    if (!shown.length) {
      host.innerHTML = full ? UI.emptyState({ title: "No open recommendations", icon: "ti-sparkles" }) :
        dashboard && !reserved ? UI.card({
          title: "Recommendations", body: '<p class="dash-empty">No open recommendations.</p>', cls: "dashboard-recommendations",
        }) : "";
      return;
    }
    if (full) {
      const groups = Map.groupBy(shown, (card) => this.groups[card.subject.type] || "Other recommendations");
      host.innerHTML = UI.statStrip([{ label: "Open recommendations", value: items.length }], "Recommendation counts") +
        [...groups.entries()].map(([label, rows]) => UI.card({
          title: escapeHtml(label), sub: escapeHtml(plural(rows.length, "recommendation")), body: cards(rows),
        })).join("");
    } else {
      host.innerHTML = dashboard ? UI.card({
        title: "Recommendations", sub: escapeHtml(plural(distinct.length, "open recommendation")),
        body: cards(shown), foot: `<a href="${this.links}">All recommendations</a>`, cls: "dashboard-recommendations",
      }) : cards(shown);
    }
    for (const card of shown) {
      const wrap = host.querySelector(`[data-work-card="${card.id}"]`);
      const decide = async (action) => {
        if (!await this.decide(wrap, card, action)) return;
        const visible = dashboard ? distinct : items;
        this.paint(host, visible.filter((item) => item.id !== card.id), subject, { dashboard, full, reserved });
        if (action === "dismiss") (host.querySelector("button, a") || host.closest("main"))?.focus({ preventScroll: true });
      };
      wrap.querySelector(`#work-act-${card.id}`).onclick = () => decide("accept");
      wrap.querySelector(`#work-dismiss-${card.id}`).onclick = () => decide("dismiss");
    }
  },

  dashboardAdvice(card) {
    const facts = new Map(card.facts.map(({ label, value }) => [label, value]));
    const supplier = facts.get("Supplier");
    const quote = facts.get("Quote");
    const premium = facts.get("Price difference");
    if (supplier && quote && premium && card.title === "Quote above last price") {
      const item = facts.get("Item") || /quote for (.+?) is [\d.,]+% above/i.exec(card.advice)?.[1];
      return `${supplier}${item ? ` quoted ${item}` : "'s quote is"} ${premium} above the last price paid.`;
    }
    const requests = ["First request", "Second request"];
    if (card.title === "Combine open requests") {
      const items = [...facts.keys()].filter((label) => !requests.includes(label));
      const subject = requests.every((label) => facts.has(label)) && items.length ? items.slice(0, 2).join(" and ") : "matching items";
      return `Review ${subject} across two requests for the same delivery location.`;
    }
    return card.advice
      .replace(/\brule [A-Z]+-\d+\s+v\d+\b/g, "the approval policy")
      .replace(/\bRFQ-[\w-]+-SUP-[\w-]+-R\d+\b/g, supplier ? `${supplier}'s quote` : "the supplier's quote");
  },

  card(card, ref, dashboard = false) {
    const evidence = card.facts.filter((fact) => !dashboard || fact.label !== "Quote").map((fact) => [fact.label,
      UI.documentText(dashboard ? UI.displayText(this.factValue(fact), { wholeMoney: true }) : this.factValue(fact))]);
    const number = !dashboard && !ref && this.recordLabel(card);
    const related = number && !card.advice.includes(number) ? UI.documentNumber(number) + " · " : "";
    const type = card.subject.type;
    const labels = { rfq: "Review RFQ", contract: "Review contract", supplier: "Open supplier",
      request: "Review request", invoice: "Review invoice", stock_item: "Review stock",
      forecast: "Review forecast", material_request: "Review shortage" };
    return `<div data-work-card="${escapeHtml(card.id)}">${UI.aiCard({
      title: card.title, label: "", text: related + UI.documentText(UI.displayText(
        dashboard ? this.dashboardAdvice(card) : card.advice, { wholeMoney: dashboard })),
      evidence: evidence.length ? `<details><summary>Details</summary>${UI.facts(evidence)}</details>` : "",
      acceptId: `work-act-${card.id}`, acceptLabel: labels[type] || "Open record", dismissId: `work-dismiss-${card.id}`,
    })}</div>`;
  },

  factValue(fact) {
    if (typeof fact.value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(fact.value)) return UI.date(fact.value);
    return fact.value ?? "—";
  },

  recordLabel(card) {
    const { type, ref } = card.subject;
    return ["request", "rfq", "invoice", "material_request", "contract"].includes(type) ? ref : "";
  },

  async decide(wrap, card, action) {
    const buttons = wrap.querySelectorAll("button");
    buttons.forEach((button) => { button.disabled = true; });
    wrap.setAttribute("aria-busy", "true");
    const path = `/api/ai/cards/${card.id}/decide`;
    try {
      const response = await Auth.fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": `work-advice-${card.id}-${card.revision}-${action}` },
        body: JSON.stringify({ revision: card.revision, action }),
      });
      if (!response.ok) throw await API.failure(path, response);
      const decision = await response.json();
      if (decision.href) {
        UI.toast("Recommendation opened", "success", decision.href);
        window.location.hash = decision.href;
      } else {
        UI.toast("Recommendation dismissed", "success");
      }
      return true;
    } catch (error) {
      UI.toast(error.detail || "The recommendation could not be updated. Try again.", "error");
      return false;
    } finally {
      wrap.removeAttribute("aria-busy");
      buttons.forEach((button) => { button.disabled = false; });
    }
  },
};
