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
    inventory: "stock_item", items: "stock_item", "plant-stock": "stock_item",
    shortages: "material_request", mrp: "forecast",
  },

  listRoutes: new Set([
    "purchase-orders", "receiving", "returns", "receive-without-order", "services", "store-check",
    "plan-tracker", "demand", "forward-buys", "plant-inbound", "po-commitments",
    "decisions", "exceptions", "payments", "reconciliation", "close", "boms", "locations", "budgets",
    "audit", "audit-agent-runs", "audit-model-calls", "audit-rule-decisions", "notification-history", "emails",
  ]),

  groups: {
    contract: "Price and contracts", rfq: "Price and contracts", supplier: "Supplier risk",
    request: "Purchase requests", stock_item: "Stock and replenishment", invoice: "Invoices and payments",
    forecast: "Planning", material_request: "Planning",
  },

  links: "#/dashboard?show=recommendations",
  dashboardLimit: 3,
  actions: {
    rfq: "Review RFQ", contract: "Review contract", supplier: "Open supplier", request: "Review request",
    invoice: "Review invoice", stock_item: "Review stock", forecast: "Review forecast", material_request: "Review shortage",
  },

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
      card.subject.type, card.subject.ref, card.title, this.factKey(card.facts),
    ]));
  },

  scope({ route, id, params = {}, section = params.tab }) {
    if (id === "new" || !(Object.hasOwn(this.kinds, route) || this.listRoutes.has(route))) return null;
    const kind = this.kinds[route];
    if (route === "inventory") {
      if (params.advice_item) return { kind, ref: params.advice_item, list: true };
      if (params.batch) return { list: false };
      if (params.item) return { kind, item: params.item, list: false,
        ref: params.location ? `${params.item}|${params.location}` : undefined };
      if (["batches", "held"].includes(section)) return { list: true };
    }
    if (route === "shortages" && params.record) {
      const [ref] = params.record.split("|");
      return ref ? { kind, ref, list: false } : { list: false };
    }
    if (route === "mrp") return id ? { list: false } : { kind, ref: params.forecast, list: true };
    if (!id) return { kind, list: true };
    let ref = id;
    try { ref = decodeURIComponent(id); } catch { /* Keep the literal record key. */ }
    if (route === "items") {
      const plant = ItemsView.plantUser === Auth.me ? ItemsView.plant?.code : null;
      return { kind, item: ref, ref: plant ? `${ref}|${plant}` : undefined, list: false };
    }
    return { kind, ref, list: false };
  },

  matches(card, { kind, ref, item }) {
    if (!kind) return false;
    const sameRecord = (type, key) => {
      if (type === kind) {
        if (ref != null) return String(key) === ref;
        return !item || String(key).split("|", 1)[0] === item;
      }
      return type === `${kind}_line` && (ref == null ? !item :
        (String(key).startsWith(`${ref}:`) && /^\d+$/.test(String(key).slice(ref.length + 1))));
    };
    const subject = card.subject;
    if (sameRecord(subject?.type, subject?.ref)) return true;
    // A grouped recommendation can name several records of the same kind in its evidence.
    if (subject?.type === kind && card.facts?.some(({ source }) => sameRecord(source?.type, source?.ref))) return true;
    if (card.href?.startsWith("#/")) {
      const destination = Router.resolve(card.href);
      const linked = !destination.restricted && this.scope(destination);
      if (linked && (linked.ref || linked.item) && sameRecord(linked.kind, linked.ref ?? linked.item)) return true;
    }
    // Stored work advice uses [viewer, kind, reference, rule, part, ...].
    if (card.business_key) {
      try {
        const key = JSON.parse(card.business_key);
        return Array.isArray(key) && sameRecord(key[1], key[2]);
      } catch { /* An unrecognised key carries no record identity. */ }
    }
    return false;
  },

  attachPreview(panel, href) {
    if (!href?.startsWith("#/")) return;
    const context = Router.resolve(href);
    const scope = !context.restricted && this.scope(context);
    const body = panel.querySelector(".suite-side-body");
    if (body && scope && !scope.list) this.attach(body, scope.kind, scope.ref, scope);
  },

  attachPage(root, route, id, params, section) {
    if (["dashboard", "my-work"].includes(route) && !id) {
      // a role's home board (js/views/home-board.js) draws its own recommendations, worked out by the server
      if (params?.show !== "recommendations" && !root.querySelector(".hb")) this.attachDashboard(root);
      return;
    }
    const scope = this.scope({ route, id, params, section });
    if (scope) this.attach(root, scope.kind, scope.ref, scope);
  },

  attachDashboard(root, { present } = {}) {
    const outlet = root.querySelector("[data-dashboard-recommendations]");
    this.attach(outlet || root, undefined, undefined, {
      dashboard: true, emptyState: Boolean(outlet), restock: root.querySelector(".dashboard-restock"), present,
    });
  },

  preferenceKey(type) {
    const { tenant, user_id: user } = Auth.me || {};
    return tenant && user != null ? `procureos.recommendations.${tenant}.${user}.${type}` : null;
  },

  mount(root, type) {
    const host = document.createElement("section");
    host.className = `work-recs work-recs--${type}`;
    host.dataset.workRecommendations = "";
    host.setAttribute("aria-label", "Recommendations");
    const dashboard = type === "dashboard";
    const labelled = dashboard || type === "preview";
    const header = labelled ? "h2" : "div";
    const id = `work-recs-${this.nextDrawerId = (this.nextDrawerId || 0) + 1}`;
    host.innerHTML = `<div class="work-recs-surface">
      <${header} class="work-recs-head">
        ${labelled ? "" : '<h2 class="card-title" hidden>Recommendations</h2>'}
        <button type="button" class="btn btn-sm work-recs-toggle" aria-controls="${id}">
          ${labelled ? '<span>Recommendations</span>' : '<i class="ti ti-sparkles" aria-hidden="true"></i>'}
          <span id="${id}-count" class="work-recs-count" data-work-count hidden></span>
          <i class="ti ti-chevron-right work-recs-chevron" aria-hidden="true"></i>
        </button>
      </${header}>
      <div class="work-recs-body" id="${id}" data-work-recs-body hidden>
        ${UI.loadingState(2, "Loading recommendations")}
      </div>
    </div>`;
    const toggle = host.querySelector(".work-recs-toggle");
    const heading = host.querySelector(".card-title");
    const body = host.querySelector("[data-work-recs-body]");
    if (dashboard) host.querySelector(".work-recs-surface").classList.add("card", "dashboard-recommendations");
    const key = this.preferenceKey(type);
    const expanded = (open, remember) => {
      host.dataset.expanded = String(open);
      toggle.setAttribute("aria-expanded", String(open));
      const label = open ? "Collapse recommendations" : "Expand recommendations";
      toggle.setAttribute("aria-label", label);
      toggle.title = label;
      body.hidden = !open;
      if (heading) heading.hidden = !open;
      if (remember && key) {
        try { localStorage.setItem(key, String(open)); } catch { /* storage blocked */ }
      }
    };
    let saved;
    try { if (key) saved = localStorage.getItem(key); } catch { /* storage blocked */ }
    expanded(saved === "true" || (saved !== "false" && dashboard));
    toggle.onclick = () => expanded(body.hidden, true);
    host.onkeydown = (event) => {
      if (event.key !== "Escape" || body.hidden) return;
      event.preventDefault();
      event.stopPropagation();
      expanded(false, true);
      toggle.focus({ preventScroll: true });
    };

    const recordHeading = root.querySelector(".object-header, .page-header, .dash-header");
    if (type === "preview") root.append(host);
    else if (recordHeading) recordHeading.after(host);
    else if (dashboard && !root.hasAttribute("data-dashboard-recommendations")) root.append(host);
    else root.prepend(host);
    return host;
  },

  attach(root, kind, ref, options = {}) {
    // Buying lists use the dashboard card format with a specific subject kind.
    const list = options.list || (options.dashboard && kind);
    const panel = root.closest(".suite-side");
    const type = panel ? "preview" : list ? "list" : options.dashboard ? "dashboard" : "record";
    const allowed = Auth.can(...this.permissions);
    const page = panel || root.closest("#appContent") || root;
    const existing = panel ? ".work-recs--preview" : "[data-work-recommendations]:not(.work-recs--preview)";
    if ((!allowed && !options.emptyState && type !== "list") || page.querySelector(existing)) return;
    const host = this.mount(root, type);
    const subject = { kind, ref };
    const layout = { ...options, type };
    if (allowed && (kind || options.dashboard)) void this.load(host, subject, layout);
    else this.paint(host, [], subject, layout);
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
      const request = Auth.fetch(this.path, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(subject),
      }).then(async (response) => {
        if (!response.ok) throw await API.failure(this.path, response);
        return response.json();
      });
      const { items } = await UI.readWithin(request, 30_000);
      const matching = subject.kind ? items.filter((card) => this.matches(card, { ...subject, item: options.item })) : items;
      if (options.dashboard) await this.paintDashboard(host, matching, subject, options);
      else if (options.full && host.isConnected) await this.paintPage(host, items);
      else if (host.isConnected) this.paint(host, matching, subject, options);
    } catch (error) {
      if (!host.isConnected) return;
      if (error.status === 403 && !options.full) {
        if (options.dashboard) await this.paintDashboard(host, [], subject, options);
        else this.paint(host, [], subject, options);
        return;
      }
      const body = host.querySelector("[data-work-recs-body]") || host;
      body.innerHTML = UI.errorState({ title: "Recommendations could not load", text: "Reload the page to try again." });
    }
  },

  async paintPage(host, items) {
    let history = await API.getJSON("/api/admin/work-recommendation-history").catch(() => null);
    if (!host.isConnected) return;
    let open = this.dashboardCards(items);
    let active = "pending";
    const fact = (card, label) => card.facts.find((row) => row.label === label)?.value;
    const risk = (card) => /risk|shortage|late supplier|run out|expir/i.test(card.title);
    const saving = (card) => DashKit.paise(String(fact(card, "Estimated saving") || "").replace(/[₹,\s]/g, ""));
    const impact = (card) => saving(card) !== null ? `Estimated saving ${DashKit.inr(saving(card))}`
      : fact(card, "Price difference") ? `${fact(card, "Price difference")} above reference`
        : risk(card) ? card.title : "—";
    const labels = [["pending", "Open"], ["accepted", "Acted on"], ["dismissed", "Dismissed"]];
    const draw = () => {
      const totals = open.map(saving).filter((value) => value !== null);
      const rows = active === "pending" ? open : (history || []).filter((card) => card.status === active);
      host.innerHTML = UI.kpiRow([
        { label: "Possible saving", value: totals.length ? DashKit.inr(totals.reduce((sum, amount) => sum + amount, 0n)) : "No data yet", tone: "violet" },
        { label: "Saved by acting this year", value: "No data yet", tone: "teal" },
        { label: "Risks flagged", value: open.filter(risk).length, tone: "amber" },
      ], "Recommendation figures") + UI.filterChips({ label: "Recommendation status", items: labels.map(([key, label]) => ({
        key, label, active: key === active,
        count: key === "pending" ? open.length : history?.filter((row) => row.status === key).length,
      })) }) + (`<div class="u-stack u-mt-3">${rows.length ? [...Map.groupBy(rows, (card) =>
        this.groups[card.subject.type] || "Other recommendations")].map(([label, cards]) => UI.card({
        title: label, sub: plural(cards.length, "recommendation"),
        body: UI.dataTable({ label, minWidth: 530, columns: [
          { key: "recommendation", label: "Recommendation" }, { key: "impact", label: "Impact" }, { key: "actions", label: "Action" },
        ], rows: cards.map((card) => ({ key: card.id, cells: {
          recommendation: `<strong>${escapeHtml(card.title)}</strong>
            <div class="cell-muted">${UI.documentText(UI.displayText(card.advice, { wholeMoney: true }))}</div>
            ${card.decided_at ? `<div class="cell-muted">${UI.dateTime(card.decided_at)}</div>` : ""}
            ${card.facts.length ? `<details><summary>Details</summary>${UI.facts(card.facts.map((row) =>
              [row.label, UI.documentText(UI.displayText(this.factValue(row), { wholeMoney: true }))]))}</details>` : ""}`,
          impact: UI.tableText(impact(card)),
          actions: card.status === "pending" ? `<div data-work-card="${escapeHtml(card.id)}" class="btn-row">
            <button type="button" class="btn btn-primary btn-sm" id="work-act-${escapeHtml(card.id)}">${this.actions[card.subject.type] || "Open record"}</button>
            <button type="button" class="btn btn-sm" id="work-dismiss-${escapeHtml(card.id)}">Dismiss</button></div>`
            : UI.statusChip(card.status === "accepted" ? "Acted on" : "Dismissed", "draft"),
        } })) }),
      })).join("") : UI.emptyState({ title: active !== "pending" && history === null ? "History could not load" : active === "pending" ? "No recommendations right now" : "Nothing here yet", compact: true })}</div>`);
      host.querySelectorAll(".suite-table-scroll").forEach((table) => UI.bindTable(table));
      for (const card of rows.filter((row) => row.status === "pending")) {
        const controls = host.querySelector(`[data-work-card="${card.id}"]`);
        for (const [key, action] of [["act", "accept"], ["dismiss", "dismiss"]]) {
          controls.querySelector(`#work-${key}-${card.id}`).onclick = async () => {
            controls.querySelectorAll("button").forEach((button) => { button.disabled = true; });
            const saved = await this.decide(card, action);
            if (!host.isConnected) return;
            if (!saved) {
              controls.querySelectorAll("button").forEach((button) => { button.disabled = false; });
              return;
            }
            open = open.filter((row) => row.id !== card.id);
            if (history) history = [{ ...card, status: action === "accept" ? "accepted" : "dismissed" }, ...history];
            draw();
            host.querySelector('[data-filter-key="pending"]')?.focus();
          };
        }
      }
    };
    UI.bindFilterChips(host, (key) => {
      active = key;
      draw();
      host.querySelector(`[data-filter-key="${key}"]`)?.focus();
    });
    draw();
  },

  async paintDashboard(host, items, subject, options) {
    const { restock } = options;
    if (restock) await UI.readWithin(restock.dashboardLoad).catch(() => null);
    if (host.isConnected) this.paint(host, items, subject, {
      ...options, hasRestock: Boolean(restock?.querySelector("[data-restock-card]")),
    });
  },

  paint(host, items, subject, { dashboard = false, hasRestock = false, type, present } = {}) {
    const body = host.querySelector("[data-work-recs-body]") || host;
    const toggle = host.querySelector(".work-recs-toggle");
    const count = host.querySelector("[data-work-count]");
    const cards = (rows) => rows.map((card) => this.card(card, subject.ref, dashboard, present?.(card))).join("");
    let remaining = dashboard ? this.dashboardCards(items) : items;
    const pending = new Set();
    const cardElement = (id) => body.querySelector(`[data-work-card="${id}"]`);
    const setBusy = (wrap, busy) => {
      if (busy) wrap.setAttribute("aria-busy", "true");
      else wrap.removeAttribute("aria-busy");
      wrap.querySelectorAll("button").forEach((button) => { button.disabled = busy; });
    };

    const update = () => {
      if (count) {
        host.dataset.empty = String(!remaining.length);
        count.hidden = type !== "dashboard" && !remaining.length;
        count.textContent = count.hidden ? "" : String(remaining.length);
        if (!count.hidden) toggle.setAttribute("aria-describedby", count.id);
        else toggle.removeAttribute("aria-describedby");
      }
      if (!remaining.length) {
        body.innerHTML = '<p class="work-recs-empty">No open recommendations.</p>';
        return;
      }
      if (dashboard) {
        const moreOpen = body.querySelector(".work-recs-more-cards")?.open;
        const first = hasRestock ? [] : remaining.slice(0, 1);
        const more = remaining.slice(first.length);
        body.innerHTML = cards(first) + (more.length ? `<details class="work-recs-more-cards"${moreOpen ? " open" : ""}>
          <summary>More recommendations</summary>${cards(more)}</details>` : "") +
          `<a class="work-recs-all" href="${this.links}">All recommendations</a>`;
      } else {
        body.innerHTML = cards(remaining);
      }
      for (const card of remaining) {
        const wrap = cardElement(card.id);
        if (pending.has(card.id)) setBusy(wrap, true);
        const decide = async (action) => {
          if (pending.has(card.id)) return;
          pending.add(card.id);
          setBusy(wrap, true);
          const decided = await this.decide(card, action);
          pending.delete(card.id);
          if (!host.isConnected) return;
          if (!decided) {
            const current = cardElement(card.id);
            if (current) setBusy(current, false);
            return;
          }
          remaining = remaining.filter((item) => item.id !== card.id);
          update();
          if (action === "dismiss") {
            const target = toggle || body.querySelector("button, a") ||
              host.closest(".suite-side")?.querySelector(".suite-side-head h2") || host.closest("main");
            target?.focus({ preventScroll: true });
          }
        };
        wrap.querySelector(`#work-act-${card.id}`).onclick = () => decide("accept");
        wrap.querySelector(`#work-dismiss-${card.id}`).onclick = () => decide("dismiss");
      }
    };
    update();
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

  card(card, ref, dashboard = false, presentation) {
    const evidence = card.facts.map((fact) => {
      const value = this.factValue(fact);
      return [fact.label, UI.documentText(dashboard ? UI.displayText(value, { wholeMoney: true }) : value)];
    });
    const number = !dashboard && !ref && this.recordLabel(card);
    const related = number && !card.advice.includes(number) ? UI.documentNumber(number) + " · " : "";
    const advice = related + UI.documentText(UI.displayText(card.advice));
    const brief = dashboard ? UI.documentText(UI.displayText(this.dashboardAdvice(card), { wholeMoney: true })) : advice;
    const type = card.subject.type;
    return `<div data-work-card="${escapeHtml(card.id)}">${UI.aiCard({
      title: card.title, label: "AI insight",
      text: `<span class="work-recs-brief">${brief}</span><span class="work-recs-advice">${advice}</span>`,
      evidence: evidence.length ? `<details class="work-recs-details"><summary>Details</summary>${UI.facts(evidence)}</details>` : "",
      acceptId: `work-act-${card.id}`, acceptLabel: this.actions[type] || "Open record", dismissId: `work-dismiss-${card.id}`,
      ...presentation,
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

  async decide(card, action) {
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
    }
  },
};
