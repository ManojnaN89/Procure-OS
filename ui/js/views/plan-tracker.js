/** Plan tracker and its production order detail, from /api/trace/plan. */
const PlanTrackerView = {
  data: null,
  joiners: [],
  plant: "",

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
    this.purchaseFocus = params.purchase || "";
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
          <h1>Production orders</h1>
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
    if (!line) {
      host.innerHTML = UI.backLink("#/plan-tracker", "Production orders") + UI.emptyState({
        title: "This production order is not open", text: "It may be closed or cancelled in the ERP.", icon: "ti-route",
      });
      return;
    }
    const order = line.progress || this.legacy(line);
    const detail = order.detail || {};
    const parts = detail.parts || [];
    const purchases = detail.purchases || [];
    const waiting = parts.filter((part) => !part.ready);
    const stocked = parts.filter((part) => part.set_aside_complete).length;
    const buying = parts.filter((part) => !part.ready && part.documents.some((doc) => doc.kind === "po")).length;
    const orders = [...new Map(purchases.filter((doc) => doc.kind === "po" && doc.outstanding)
      .map((doc) => [doc.no, doc])).values()];
    const documents = new Set(purchases.map((doc) => doc.no));
    const atRisk = waiting.some((part) => part.risk) || order.production_risk
      || ["late", "at_risk", "not_planned"].includes(order.status);
    const status = detail.ready ? ["Ready", "approved"] : order.status === "late" ? ["Late", "rejected"]
      : atRisk ? ["At risk", "waiting"] : ["On track", "sent"];
    const productCode = detail.product_code || line.item_code;
    const erpComponents = detail.trail?.some((step) => step.name === "ERP components");
    const planBasis = erpComponents ? "ERP components" : detail.mrp_no
      ? `MRP ${this.detailNumber(detail.mrp_no, `#/mrp/${encodeURIComponent(detail.mrp_no)}`)}` : "";
    const bom = this.can("master.view") && productCode
      ? `<a class="btn btn-sm" href="#/boms/${encodeURIComponent(productCode)}">Bill of material</a>` : "";
    const expedition = detail.expedite;
    const expedite = expedition && (this.detailLink(`#/purchase-orders/${encodeURIComponent(expedition.no)}`) || expedition.contact);
    const check = detail.trail?.find((step) => step.name === "Store check" && step.done);
    const checkNo = check?.href?.split("/").at(-1);
    const buySummary = [...new Set(orders.map((doc) => doc.status))].join(", ");
    const figure = (label, value, sub) => UI.recordFigure(label, this.esc(value), sub);
    const holds = waiting.map((part) => {
      const name = this.esc(part.item_name);
      if (!part.expected) return name;
      const due = `${name} due ${UI.date(part.expected, { short: true })}`;
      return part.risk && part.need_by ? `<span class="pt-late">${due}, needed ${UI.date(part.need_by, { short: true })}</span>` : due;
    });
    const focus = this.purchaseFocus;
    const summary = waiting.length
      ? `<strong>Waiting for ${this.esc(plural(waiting.length, "part"))}</strong> · ${holds.slice(0, 2).join(" · ")}${holds.length > 2 ? ` · ${holds.length - 2} more` : ""}`
      : detail.ready ? "<strong>All parts are ready to build</strong>"
        : order.status === "not_planned" ? "Waiting for the plan to be released." : "Waiting for parts to be recorded.";
    const planning = this.detailLink("#/mrp")
      ? '<a href="#/mrp">Material Planning</a>' : "Material Planning";
    host.innerHTML = `<article class="pt-order rec-page">
      <nav class="pt-order-crumb" aria-label="Breadcrumb">${planning} <span aria-hidden="true">›</span>
        <a href="#/plan-tracker">Production orders</a> <span aria-hidden="true">›</span>
        <span aria-current="page">${this.esc(order.plan_no)}</span></nav>
      <section class="card rec-head" aria-label="Production order">
        <div>
          <div class="rec-head-title"><h1>${this.esc(order.product)}</h1>${UI.statusChip(...status)}
            <span class="doc-no cell-muted">${this.esc(order.plan_no)}${productCode ? ` · ${this.esc(productCode)}` : ""}</span></div>
          <p class="rec-head-line">${this.esc(formatQty(order.qty, order.uom))} · ${this.esc(order.plant_name || order.plant)}
            ${detail.start_date ? ` · build starts ${UI.date(detail.start_date, { short: true })}` : ""}
            · need by ${UI.date(order.need_by)} · from ${this.esc(detail.source || "the ERP file")}
            ${detail.imported_at ? `of ${UI.date(detail.imported_at, { short: true })}` : ""}${planBasis ? ` · ${planBasis}` : ""}</p>
        </div>
        <div class="rec-head-actions">${bom}</div>
      </section>
      <section class="rec-cards" aria-label="Production order figures">
        ${figure("Parts", order.legacy ? "—" : parts.length, "bought parts in the bill of material")}
        ${figure("In stock", order.legacy ? "—" : stocked, checkNo
          ? `set aside in store by ${this.detailNumber(decodeURIComponent(checkNo), check.href)}` : "set aside in store")}
        ${figure("Being bought", order.legacy ? "—" : buying,
          orders.length ? this.esc(`${plural(orders.length, "purchase order")} · ${buySummary}`) : "No open purchase orders")}
        ${figure("Needed by", order.need_by ? UI.date(order.need_by) : "—", "the date the parts must be in store")}
      </section>
      <section class="card" aria-label="Trail">
        ${this.detailTrail(detail.trail || [])}
        <div class="pt-order-hold"><div>${summary}</div>
          ${expedite ? `<a class="btn btn-primary btn-sm" href="${this.esc(expedite)}">Ask buyer to expedite</a>` : ""}</div>
      </section>
      <section class="card pt-order-tabs">
        ${UI.tabs("ptOrderTabs", [
          { key: "parts", label: "Parts", count: parts.length, html: order.legacy ? this.legacyParts(order.components) : this.detailParts(order, parts) },
          { key: "purchases", label: "Purchases", count: documents.size, html: this.detailPurchases(order, purchases) },
          { key: "activity", label: "Activity", html: '<div data-plan-activity></div>' },
        ], focus ? "purchases" : "parts")}
      </section>
    </article>`;
    this.detailActivity(host.querySelector("[data-plan-activity]"), detail.events || []);
    if (focus) host.querySelector(`[data-plan-purchase="${CSS.escape(focus)}"]`)?.focus();
  },

  detailLink(href) {
    if (!href) return "";
    const route = href.split("/")[1];
    if (["purchase-orders", "requisitions", "mrp", "items", "receiving", "material-requests"].includes(route)
      && !this.can("price.view")) return "";
    if (route === "items") return this.can("master.view") ? href : "";
    if (route === "receiving") return this.can("grn.create", "po.create", "grn.inspect") ? href : "";
    return this.stageLink({ href });
  },

  detailNumber(no, href) {
    return no ? UI.documentNumber(no, { href: this.detailLink(href), showType: false }) : "—";
  },

  detailTrail(steps) {
    if (!steps.length) return "";
    const trail = steps.map((step) => {
      const [current, total] = step.progress || [];
      const fraction = current && total && current < total ? current / total : 0;
      const href = this.detailLink(step.href);
      const waitsForStore = step.name === "Store check" && !step.done && Boolean(step.href);
      const label = href ? `<a class="rec-step-name" href="${this.esc(href)}">${this.esc(step.name)}</a>`
        : `<span class="rec-step-name">${this.esc(step.name)}</span>`;
      return `<li class="${step.done ? "is-done" : fraction ? "pt-step-part" : "is-todo"}">
        <span class="rec-step-mark" aria-hidden="true"${fraction ? ` style="--pt-progress:${fraction * 100}%"` : ""}>${step.done ? "✓" : ""}</span>
        ${label}<span class="sr-only"> ${step.done ? "done" : fraction ? "partly done" : "to come"}</span>
        ${waitsForStore ? '<span class="rec-step-lines">Waiting for the store to confirm</span>' : ""}
        ${total ? `<span class="rec-step-lines">${current} of ${this.esc(plural(total, "part"))}</span>` : ""}
        ${step.at || step.done ? `<span class="rec-step-lines">${UI.date(step.at, { short: true })}<br>${this.esc(step.who || "—")}</span>` : ""}
      </li>`;
    }).join("");
    return `<ol class="rec-train pt-order-trail" style="--rec-steps:7">${trail}</ol>`;
  },

  detailTable(label, columns, body) {
    return `<div class="table-wrap"><table class="data-table">
      <caption class="sr-only">${this.esc(label)}</caption><thead><tr>${columns.map(([name, numeric]) =>
        `<th scope="col"${numeric ? ' class="num"' : ""}>${this.esc(name)}</th>`).join("")}</tr></thead>
      <tbody>${body}</tbody></table></div>`;
  },

  detailQty(value, uom) {
    return value == null ? "—" : this.esc(formatQty(value, uom));
  },

  detailDate(expected, need, tone, basis) {
    if (!expected && !need) return "—";
    return `<span class="nowrap"><span class="${tone === "rejected" && expected ? "pt-late" : ""}">${UI.date(expected, { short: true })}</span>
      ${need ? `<span class="cell-muted">vs ${UI.date(need, { short: true })}</span>` : ""}
      ${basis === "need_by" ? '<span class="cell-muted">(requested)</span>' : ""}</span>`;
  },

  purchaseNumber(order, number, kind, { local = true } = {}) {
    if (!number) return "—";
    const href = this.detailLink(`#/${kind === "po" ? "purchase-orders" : "requisitions"}/${encodeURIComponent(number)}`);
    const statusHref = `#/plan-tracker?plan=${encodeURIComponent(order.plan_no)}&purchase=${encodeURIComponent(number)}`;
    return UI.documentNumber(number, { href: href || (local ? statusHref : ""), showType: false });
  },

  detailParts(order, parts) {
    if (!parts.length) return UI.emptyState({ title: "No bought parts recorded for this order", compact: true, icon: "ti-packages" });
    const body = parts.map((part) => {
      const itemHref = this.detailLink(`#/items/${encodeURIComponent(part.item_code)}`);
      const item = itemHref ? `<a href="${this.esc(itemHref)}">${this.esc(part.item_name)}</a>` : this.esc(part.item_name);
      return `<tr><td><strong>${item}</strong> <span class="cell-muted">${this.esc(part.item_code)}</span></td>
        <td class="num">${this.detailQty(part.need, part.uom)}</td><td class="num">${this.detailQty(part.stock)}</td>
        <td class="num">${this.detailQty(part.set_aside)}</td><td>${part.documents.map((doc) =>
          `<div>${this.purchaseNumber(order, doc.no, doc.kind)} <span class="cell-muted">${this.esc(doc.status)}</span></div>`).join("") || "—"}</td>
        <td>${part.ready ? "In store" : this.detailDate(part.expected, part.need_by, part.tone)}</td>
        <td>${UI.statusChip(part.status, part.tone)}</td></tr>`;
    }).join("");
    return this.detailTable("Parts", [["Part"], ["Need", true], ["In stock", true], ["Set aside", true], ["Being bought"],
      ["Expected vs need-by"], ["Status"]], body);
  },

  detailPurchases(order, purchases) {
    if (!purchases.length) return UI.emptyState({ title: "No purchases are linked to this order yet", compact: true, icon: "ti-file-text" });
    const body = purchases.map((doc) => {
      const late = doc.expected && doc.need_by && doc.expected > doc.need_by;
      return `<tr tabindex="-1" data-plan-purchase="${this.esc(doc.no)}">
        <td>${this.purchaseNumber(order, doc.no, doc.kind, { local: false })}
          ${doc.request_no ? `<div class="cell-muted">from ${this.purchaseNumber(order, doc.request_no, "request", { local: false })}</div>` : ""}</td>
        <td>${this.esc(doc.part)}</td><td class="num">${this.detailQty(doc.for_order, doc.uom)}</td>
        <td class="num">${this.detailQty(doc.ordered, doc.order_uom)}</td><td>${this.esc(doc.supplier || "—")}</td>
        <td>${UI.statusChip(doc.status, ["Accepted", "Received", "Closed"].includes(doc.status) ? "approved" : "waiting")}</td>
        <td>${this.detailDate(doc.expected, doc.need_by, late ? "rejected" : "", doc.expected_basis)}</td>
        <td>${this.esc(doc.buyer || "—")}</td></tr>`;
    }).join("");
    return this.detailTable("Purchases", [["Document"], ["Part"], ["For this order", true], ["Ordered", true], ["Supplier"],
      ["Status"], ["Expected vs need-by"], ["Buyer"]], body);
  },

  detailActivity(host, events) {
    if (!host) return;
    const sorted = [...events].sort((a, b) => String(b.at || "").localeCompare(String(a.at || "")));
    const stock = sorted.filter((event) => event.stock_update);
    const grouped = stock.length > 1
      ? { at: stock[0].at, since: stock.at(-1).at, who: new Set(stock.map((event) => event.who)).size === 1 ? stock[0].who : "",
        text: `Sent or replaced the stock check ${plural(stock.length, "time")}` } : null;
    const key = grouped ? sorted.filter((event) => !event.stock_update || event === stock[0])
      .map((event) => event === stock[0] ? grouped : event).slice(0, 7) : sorted.slice(0, 7);
    let all = false;
    const draw = () => {
      const body = (all ? sorted : key).map((event) =>
        `<tr${event.since ? ' class="pt-stock-events"' : ""}>
          <td class="nowrap">${event.since ? `${UI.date(event.since, { short: true })} – ${UI.date(event.at, { short: true })}`
            : event.at ? UI.dateTime(event.at) : "—"}</td>
          <td>${this.esc(event.who || "—")}</td><td>${this.esc(event.text)}
          ${event.no ? this.detailNumber(event.no, event.href) : ""}</td></tr>`).join("");
      host.querySelector("[data-plan-events]").innerHTML = this.detailTable("Activity", [["When"], ["Who"], ["What"]], body);
    };
    if (!sorted.length) {
      host.innerHTML = UI.emptyState({ title: "No activity recorded yet", compact: true, icon: "ti-history" });
      return;
    }
    host.innerHTML = `${sorted.length > key.length ? `<div class="pt-order-activity-bar">
      <button type="button" class="btn btn-sm" aria-controls="ptOrderEvents" aria-pressed="false">Show all</button>
      ${grouped ? '<span class="cell-muted">Repeated stock-check updates are grouped</span>' : ""}</div>` : ""}
      <div id="ptOrderEvents" data-plan-events></div>`;
    host.querySelector("button")?.addEventListener("click", (event) => {
      all = !all;
      event.currentTarget.textContent = all ? "Show key events" : "Show all";
      event.currentTarget.setAttribute("aria-pressed", String(all));
      draw();
    });
    draw();
  },

  legacyParts(rows) {
    if (!rows.length) return UI.emptyState({ title: "No parts recorded for this order yet", icon: "ti-packages", compact: true });
    return this.detailTable("Parts", [["Part"], ["Need", true], ["Need by"], ["Status"]],
      rows.map((row) => `<tr><td>${this.esc(row.item || row.item_code)}</td>
        <td class="num">${this.detailQty(row.qty, row.uom)}</td><td>${UI.date(row.need_by)}</td><td>—</td></tr>`).join(""));
  },
};
