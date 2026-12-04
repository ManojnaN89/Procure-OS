/**
 * Plan tracker (#/plan-tracker): every open production order with where its bought parts stand, and one order's own
 * page (?plan=NO): the trail from the ERP file to ready to build, then its parts grouped by stage. Every figure, status
 * and next step comes from /api/trace/plan (`progress`, `cards`); the page only lays them out. The header, cards and
 * trail are the shared record page pieces (UI.recordTrail, UI.recordFigure, css/record-page.css), the grouped table is
 * the MRP run page's (css/mrp-run.css); css/plan-tracker.css adds the bar of bought parts.
 */
const PlanTrackerView = {
  data: null,
  joiners: [],
  plant: "",
  expanded: new Set(),

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  can(...permissions) {
    return typeof Auth !== "undefined" && Auth.can(...permissions);
  },

  /** A record screen the person may open (MrpView reads this too); "" when their permissions do not reach it. */
  stageLink(stage) {
    const route = /^#\/([\w-]+)(?:\/|\?|$)/.exec(stage.href || "")?.[1];
    const permissions = {
      erp: ["admin.erp"], mrp: ["mrp.run"], "store-check": ["material.manage"],
      shortages: ["stock.view"],
      "material-requests": ["material.manage"], "purchase-orders": ["po.create", "po.send", "po.approve"],
      requisitions: ["request.view", "request.view_own", "request.create", "audit.view"],
      rfqs: ["rfq.create", "rfq.send", "po.approve", "contract.manage", "contract.activate", "audit.view"],
    }[route];
    if (permissions && Auth.can(...permissions)) return stage.href;
    return route === "material-requests" && stage.no && Auth.can("track.view") ? TrackView.href(stage.no) : "";
  },

  link(href) {
    if (!href) return "";
    if (/^#\/(?:demand|mrp|plan-tracker)\b/.test(href)) return href;
    if (/^#\/receiving\b/.test(href)) return this.can("grn.create", "stock.view") ? href : "";
    return this.stageLink({ href });
  },

  planUrl(no) {
    return "/api/trace/plan" + (no ? `?plan_no=${encodeURIComponent(no)}` : "");
  },

  loadStyles() {
    UI.loadStyles("/css/record-page.css", "/css/mrp-run.css", "/css/plan-tracker.css");
  },

  async render(container, params = {}) {
    this.loadStyles();
    this.record = params.plan || params.id || "";
    this.plant = params.location || "";
    this.risky = ["risk", "short"].includes(params.filter);
    this.search = params.search || "";
    this.expanded = new Set();
    container.innerHTML = `<div class="rec-page" id="ptBody">${UI.loadingState(5, "Loading the production orders…")}</div>`;
    const host = container.querySelector("#ptBody");
    const [plan, readiness] = await Promise.allSettled([
      API.getJSON(this.planUrl(this.record)),
      this.record ? Promise.resolve(null) : API.getJSON("/api/demand/plan-readiness"),
    ]);
    if (!host.isConnected) return;
    if (plan.status !== "fulfilled") {
      const error = plan.reason;
      host.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "the plan" })
        : UI.errorState({
          title: "The plan could not load",
          text: (error && error.detail) || "Reload the page to try again. The plan comes from the ERP file and the MRP runs.",
        });
      return;
    }
    this.data = plan.value;
    this.joiners = readiness.status === "fulfilled" ? (readiness.value?.rows || []).filter((row) => row.kind === "joiner") : [];
    if (this.record) this.orderPage(host, (plan.value.lines || [])[0]);
    else this.listPage(host);
  },

  orders() {
    return (this.data?.lines || []).map((line) => line.progress || this.legacy(line));
  },

  /** A server from before the progress figures sends only the plan line and its current stage: show that much. */
  legacy(line) {
    return {
      legacy: true, plan_no: line.plan_no, product: line.item_name, qty: line.qty, uom: line.uom, need_by: line.need_by,
      location_code: line.location_code, plant: line.location_code, plant_name: line.location_code, status: "",
      status_label: line.stage_name || "—", status_reason: "", bar: { total: 0 }, components: line.components || [],
      next_step: line.waiting_on ? { who: line.waiting_on, action: String(line.stage_name || "").toLowerCase(), detail: "", href: "" } : null,
    };
  },

  // ---------------------------------------------------------------- the list

  listPage(host) {
    const plants = [...new Map(this.orders().map((order) => [order.location_code, order.plant])).entries()];
    const options = plants.map(([code, name]) =>
      `<option value="${this.esc(code)}"${code === this.plant ? " selected" : ""}>${this.esc(name)}</option>`).join("");
    host.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Plan tracker</h1>
          <p class="rec-head-line">Where every production order stands, part by part, from the ERP file to the goods in the store</p>
        </div>
        ${plants.length > 1 ? `<div class="page-actions pt-plant"><label for="ptPlant">Plant</label>
          <select id="ptPlant"><option value="">All plants</option>${options}</select></div>` : ""}
      </div>
      <section class="rec-cards" id="ptCards" aria-label="Production orders at a glance"></section>
      <section class="card" id="ptOrders" aria-labelledby="ptOrdersTitle"></section>
      <div id="ptJoiners"></div>`;
    host.querySelector("#ptPlant")?.addEventListener("change", (event) => {
      this.plant = event.target.value;
      Router.rememberFilters({ location: this.plant || null });
      this.drawList();
    });
    this.drawList();
  },

  drawList() {
    const all = this.orders();
    const needle = this.search.toLowerCase();
    const rows = all.filter((order) => (!this.plant || order.location_code === this.plant)
      && (!this.risky || (order.production_risk ?? ["late", "at_risk"].includes(order.status)))
      && (!needle || `${order.plan_no} ${order.product}`.toLowerCase().includes(needle)));
    const cards = (this.plant && this.data.cards_by_plant?.[this.plant]) || this.data.cards;
    document.getElementById("ptCards").innerHTML = cards ? this.cards(cards) : "";
    document.getElementById("ptOrders").innerHTML = this.ordersTable(rows, all.length);
    document.getElementById("ptJoiners").innerHTML = this.risky ? "" : this.joinersCard();
  },

  cards(cards) {
    const card = (label, figure, tone) => UI.recordFigure(label, this.esc(figure.value), this.esc(figure.sub), figure.value ? tone : "");
    return card("Open production orders", cards.open, "")
      + card("On track", cards.on_track, "stock")
      + card("Not planned yet", cards.not_planned, "request")
      + card("Late or at risk", cards.late_or_risk, "over");
  },

  key() {
    return `<div class="pt-key" aria-hidden="true"><span><i class="pt-done"></i>in stock or received</span>
      <span><i class="pt-ordered"></i>ordered</span><span><i class="pt-quoting"></i>waiting for quotes</span>
      <span><i class="pt-not-started"></i>not started</span></div>`;
  },

  ordersTable(rows, total) {
    const narrowed = [this.risky ? "late or at risk" : "", this.search ? `matching "${this.search}"` : ""].filter(Boolean);
    const sub = narrowed.length
      ? `<p class="card-sub">${this.esc(plural(rows.length, "order"))} ${this.esc(narrowed.join(", "))} · <a href="#/plan-tracker">Show all ${this.esc(total)}</a></p>` : "";
    const head = `<div class="card-head"><div><h2 class="card-title" id="ptOrdersTitle">Production orders</h2>${sub}</div>${rows.length ? this.key() : ""}</div>`;
    if (!rows.length) {
      return head + UI.emptyState({
        title: total ? "No production order matches" : "No open production orders",
        text: total ? "" : "Production orders arrive from the ERP file.",
        actions: this.can("mrp.run") && !total ? '<a class="btn btn-sm" href="#/demand">Open Demand Imports</a>' : "",
        icon: "ti-route",
      });
    }
    return head + `<div class="table-wrap"><table class="data-table" id="ptTable">
      <caption class="sr-only">Production orders and where their bought parts stand</caption>
      <thead><tr><th scope="col">Order</th><th scope="col">Product</th><th scope="col" class="num">Qty</th><th scope="col">Plant</th>
        <th scope="col">Need by</th><th scope="col">Parts (bought)</th><th scope="col">Status</th><th scope="col">Next step</th></tr></thead>
      <tbody>${rows.map((order) => this.orderRow(order)).join("")}</tbody></table></div>`;
  },

  orderRow(order) {
    const href = `#/plan-tracker?plan=${encodeURIComponent(order.plan_no)}`;
    return `<tr data-plan="${this.esc(order.plan_no)}">
      <td><a class="doc-no" href="${this.esc(href)}">${this.esc(order.plan_no)}</a></td>
      <td>${this.esc(order.product)}</td>
      <td class="num">${this.esc(formatQty(order.qty, order.uom))}</td>
      <td>${this.esc(order.plant)}</td>
      <td class="nowrap">${UI.date(order.need_by)}</td>
      <td>${this.bar(order)}</td>
      <td>${this.statusChip(order)}</td>
      <td>${this.nextStep(order)}</td>
    </tr>`;
  },

  statusChip(order) {
    const tone = { on_track: "approved", not_planned: "held", at_risk: "waiting", late: "rejected" }[order.status] || "draft";
    const chip = UI.statusChip(order.status_label || "—", tone);
    return order.status_reason ? `${chip}<div class="cell-muted">${this.esc(order.status_reason)}</div>` : chip;
  },

  nextStep(order) {
    const next = order.next_step;
    if (!next) return "—";
    const href = this.link(next.href);
    const action = href ? `<a href="${this.esc(href)}">${this.esc(next.action)}</a>` : this.esc(next.action);
    return `<strong>${this.esc(next.who)}:</strong> ${action}${next.detail ? ` · ${this.esc(next.detail)}` : ""}`;
  },

  /** The bought parts of one order as one bar: in stock or received, ordered, waiting for quotes, not started. */
  bar(order) {
    const bar = order.bar || {};
    if (order.legacy) return "—";
    if (!bar.total) {
      return `<div class="pt-seg" role="img" aria-label="No bought parts yet"></div>
        <div class="pt-bar-sub">${order.status === "not_planned" ? "MRP not released" : "no bought parts"}</div>`;
    }
    const kinds = [["done", "in stock", "in stock or received"], ["ordered", "ordered", "ordered"],
      ["quoting", "quoting", "waiting for quotes"], ["not_started", "not started", "not started"]];
    const shown = kinds.filter(([key]) => bar[key]);
    const label = `${plural(bar.total, "part")}: ${shown.map(([key, , words]) => `${bar[key]} ${words}`).join(", ")}`;
    const segments = shown.map(([key]) =>
      `<span class="pt-${key.replace("_", "-")}" style="width:${(bar[key] * 100) / bar.total}%"></span>`).join("");
    return `<div class="pt-seg" role="img" aria-label="${this.esc(label)}">${segments}</div>
      <div class="pt-bar-sub">${this.esc([plural(bar.total, "part"), ...shown.map(([key, words]) => `${bar[key]} ${words}`)].join(" · "))}</div>`;
  },

  /** Joiner kits (an office's joiner plan) keep their own small list under the production orders. */
  joinersCard() {
    const rows = this.joiners.filter((row) => !this.plant || row.location_code === this.plant);
    if (!rows.length) return "";
    const body = rows.map((row) => {
      const ready = row.items && row.ready === row.items;
      const href = row.material_request ? this.stageLink({ href: `#/material-requests/${encodeURIComponent(row.material_request)}`, no: row.material_request }) : "";
      return `<tr><td>${this.esc(row.department || "Joiner kits")}</td><td class="nowrap">${UI.date(row.need_by)}</td>
        <td class="num">${this.esc(`${row.ready ?? 0} of ${row.items ?? 0}`)}</td>
        <td>${UI.statusChip(ready ? "Kits ready" : row.short ? "Short" : "Waiting for kits", ready ? "approved" : row.short ? "rejected" : "waiting")}</td>
        <td>${row.material_request ? UI.documentNumber(row.material_request, { href, showType: false }) : "—"}</td></tr>`;
    }).join("");
    return UI.card({
      title: "Joiner kits",
      body: `<div class="table-wrap"><table class="data-table"><thead><tr><th scope="col">Department</th><th scope="col">Start date</th>
        <th scope="col" class="num">Items ready</th><th scope="col">Status</th><th scope="col">Material request</th></tr></thead>
        <tbody>${body}</tbody></table></div>`,
    });
  },

  // ---------------------------------------------------------------- one order

  orderPage(host, line) {
    const order = line && (line.progress || this.legacy(line));
    if (!order) {
      host.innerHTML = UI.backLink("#/plan-tracker", "Plan tracker") + UI.emptyState({
        title: "This production order is not open", text: "It may be closed or cancelled in the ERP.", icon: "ti-route",
      });
      return;
    }
    host.innerHTML = `${UI.backLink("#/plan-tracker", "Plan tracker")}
      <section class="card rec-head" aria-label="Production order">
        <div>
          <div class="rec-head-title"><h1>${this.esc(order.plan_no)} · ${this.esc(order.product)}</h1>${UI.statusChip(order.status_label, { on_track: "approved", not_planned: "held", at_risk: "waiting", late: "rejected" }[order.status] || "draft")}</div>
          <p class="rec-head-line">${this.esc(UI.quantity(order.qty, order.uom))} · ${this.esc(order.plant_name)} · need by ${UI.date(order.need_by)}${order.status_reason ? ` · <strong class="rec-hold">${this.esc(order.status_reason)}</strong>` : ""}</p>
        </div>
        <div class="rec-head-actions"><span class="cell-muted">Next step</span><span>${this.nextStep(order)}</span></div>
      </section>
      ${order.legacy ? "" : `<section class="card" id="ptTrail" aria-label="From the ERP file to ready to build">${this.trail(order)}</section>`}
      <section class="card mrp-buy" id="ptParts" aria-labelledby="ptPartsTitle"></section>
      <div data-record-activity></div>`;
    this.order = order;
    this.drawParts();
    host.querySelector("#ptParts").addEventListener("click", (event) => {
      const button = event.target.closest("[data-pt-show]");
      if (!button) return;
      this.expanded.add(button.dataset.ptShow);
      this.drawParts();
      document.querySelector(`#ptParts [data-pt-group="${CSS.escape(button.dataset.ptShow)}"]`)?.focus();
    });
    void UI.activity(host.querySelector("[data-record-activity]"), { type: "production_order", id: order.plan_no });
  },

  trail(order) {
    const steps = (order.trail || []).map((step) => ({
      name: step.name, href: this.link(step.href), done: step.done,
      lines: [...(step.lines || []).map((text) => this.esc(text)), step.at ? this.esc(UI.dateTime(step.at)) : ""],
    }));
    return UI.recordTrail({
      title: "From the ERP file to ready to build", sub: "Each step opens its record",
      label: `Steps of production order ${order.plan_no}`, steps, now: steps.findIndex((step) => !step.done),
    });
  },

  drawParts() {
    const box = document.getElementById("ptParts");
    const order = this.order;
    if (!box || !order) return;
    const groups = (order.groups || []).filter((group) => group.parts.length);
    const total = groups.reduce((sum, group) => sum + group.parts.length, 0);
    const head = `<div class="card-head"><div><h2 class="card-title" id="ptPartsTitle">Bought parts · ${this.esc(total)}</h2>
      <p class="card-sub">Grouped by stage · each document opens its record</p></div></div>`;
    if (order.legacy) {
      box.innerHTML = head + this.legacyParts(order.components);
      return;
    }
    if (!groups.length) {
      box.innerHTML = head + UI.emptyState({
        title: order.status === "not_planned" ? "No parts until the MRP run is released" : "No bought parts for this order",
        text: order.status === "not_planned" ? "The parts show here once MRP has planned this order and the run is released." : "",
        icon: "ti-packages", compact: true,
      });
      return;
    }
    const first = groups.flatMap((group) => group.parts)
      .filter((part) => !["received", "in_stock"].includes(part.group) && part.order_by).map((part) => part.order_by).sort()[0];
    const body = groups.map((group) => {
      const open = this.expanded.has(group.key);
      const folded = group.key === "in_stock" && !open;
      const limit = open || group.parts.length <= 8 ? group.parts.length : 6;
      const rows = folded ? "" : group.parts.slice(0, limit).map((part) => this.partRow(part, first)).join("");
      const rest = group.parts.length - (folded ? 0 : limit);
      const more = folded
        ? `<tr class="pt-more"><td colspan="8">${this.esc(this.names(group.parts))} · <button type="button" class="pt-show" data-pt-show="${this.esc(group.key)}">Show all</button></td></tr>`
        : rest > 0 ? `<tr class="pt-more"><td colspan="8">+ ${this.esc(rest)} more · <button type="button" class="pt-show" data-pt-show="${this.esc(group.key)}">Show all</button></td></tr>` : "";
      return `<tr class="mrp-group" data-pt-group="${this.esc(group.key)}" tabindex="-1"><td colspan="8">${this.esc(group.label)} · ${this.esc(group.parts.length)}
        <span class="mrp-group-reason">· ${this.esc(group.note)}</span></td></tr>${rows}${more}`;
    }).join("");
    box.innerHTML = head + `<div class="table-wrap"><table class="data-table">
        <caption class="sr-only">Bought parts of ${this.esc(order.plan_no)} grouped by stage</caption>
        <thead><tr><th scope="col">Part</th><th scope="col" class="num">Need</th><th scope="col" class="num">To buy</th>
          <th scope="col">Stage</th><th scope="col">Document</th><th scope="col">Supplier</th><th scope="col">Order by</th>
          <th scope="col">Expected</th></tr></thead>
        <tbody>${body}</tbody></table></div>`;
  },

  legacyParts(rows) {
    if (!rows.length) return UI.emptyState({ title: "No parts recorded for this order yet", icon: "ti-packages", compact: true });
    return `<div class="table-wrap"><table class="data-table"><thead><tr><th scope="col">Part</th><th scope="col" class="num">Quantity</th>
      <th scope="col">Need by</th><th scope="col">Stage</th><th scope="col">Document</th></tr></thead><tbody>${rows.map((row) => `<tr>
        <td>${this.esc(row.item || row.item_code)} <span class="doc-no cell-muted">${this.esc(row.item_code)}</span></td>
        <td class="num">${this.esc(UI.quantity(row.qty, row.uom))}</td><td class="nowrap">${UI.date(row.need_by)}</td>
        <td>${UI.statusChip(row.stage || "—", { done: "approved", blocked: "rejected", waiting: "waiting" }[row.state] || "draft")}</td>
        <td>${row.no ? UI.documentNumber(row.no, { href: this.link(row.href), showType: false }) : "—"}</td></tr>`).join("")}</tbody></table></div>`;
  },

  names(parts) {
    const shown = parts.slice(0, 8).map((part) => part.item_name);
    return parts.length > shown.length ? `${shown.join(", ")} and ${parts.length - shown.length} more` : shown.join(", ");
  },

  partRow(part, first) {
    const done = ["received", "in_stock"].includes(part.group);
    const tone = { success: "approved", warning: "waiting", info: "sent", danger: "rejected" }[part.tone] || "draft";
    const href = part.doc ? this.link(part.doc.href) : "";
    const orderBy = done || !part.order_by ? "—"
      : part.overdue ? `<strong class="pt-late">${UI.date(part.order_by)}</strong> <span class="cell-muted">passed</span>`
        : part.order_by === first ? `<strong>${UI.date(part.order_by)}</strong>` : UI.date(part.order_by);
    const expected = !part.expected ? "—"
      : /^\d{4}-\d{2}-\d{2}$/.test(part.expected)
        ? `${UI.date(part.expected)}${part.late ? ` <span class="pt-late">after the need date, ${UI.date(part.need_by)}</span>` : ""}`
        : this.esc(part.expected);
    return `<tr>
      <td>${this.esc(part.item_name)} <span class="doc-no cell-muted">${this.esc(part.item_code)}</span></td>
      <td class="num">${this.esc(formatQty(part.need, part.uom))}</td>
      <td class="num">${part.to_buy == null ? "—" : this.esc(UI.quantity(part.to_buy, part.uom))}</td>
      <td>${UI.statusChip(part.stage, tone)}</td>
      <td>${part.doc ? UI.documentNumber(part.doc.no, { href, showType: false }) : "—"}</td>
      <td class="cell-muted">${this.esc(part.suppliers || "—")}</td>
      <td class="nowrap">${orderBy}</td>
      <td>${expected}</td>
    </tr>`;
  },
};
