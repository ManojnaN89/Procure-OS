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
          text: OpsKit.errorText(error, "Reload the page to try again."),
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
        <h1>Production orders</h1>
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
    return `<div class="pt-key" aria-hidden="true"><span><i class="pt-done"></i>Covered</span>
      <span><i class="pt-ordered"></i>Ordered</span><span><i class="pt-quoting"></i>Quoting</span>
      <span><i class="pt-not-started"></i>To buy</span></div>`;
  },

  ordersTable(rows, total) {
    const narrowed = [this.risky ? "late or at risk" : "", this.search ? `matching "${this.search}"` : ""].filter(Boolean);
    const sub = narrowed.length
      ? `<p class="card-sub">${this.esc(plural(rows.length, "order"))} ${this.esc(narrowed.join(", "))} · <a href="#/plan-tracker">Show all ${this.esc(total)}</a></p>` : "";
    const head = `<div class="card-head"><div><h2 class="card-title" id="ptOrdersTitle">Production orders</h2>${sub}</div>${rows.length ? this.key() : ""}</div>`;
    if (!rows.length) {
      return head + UI.emptyState({
        title: total ? "No production order matches" : "No open production orders",
        actions: this.can("mrp.run") && !total ? '<a class="btn btn-sm" href="#/demand">Open Demand imports</a>' : "",
        icon: "ti-route",
      });
    }
    return head + `<div id="ptTable">${UI.dataTable({
      label: "Production orders", worklist: true, empty: "No production order matches",
      columns: [
        { key: "order", label: "Order", type: "doc" }, { key: "product", label: "Product" }, { key: "qty", label: "Qty", type: "qty" },
        { key: "who", label: "Waiting on", type: "person" }, { key: "need", label: "Need by", type: "date" },
        { key: "parts", label: "Parts", sort: false, width: 150 }, { key: "status", label: "Status", type: "status" },
        UI.nextStepColumn(),
      ],
      rows: rows.map((order) => ({
        key: order.plan_no,
        values: { order: order.plan_no, product: order.product, qty: order.qty, who: order.next_step?.who || "", need: order.need_by },
        cells: {
          order: UI.documentNumber(order.plan_no, { href: this.orderHref(order), showType: false }),
          product: UI.tableText(order.product || "—", "", [order.product, order.plant].filter(Boolean).join(" · ")),
          qty: UI.tableText(formatQty(order.qty, order.uom)),
          who: UI.tableText(order.next_step?.who || "—"),
          need: order.need_by || "",
          parts: this.bar(order),
          status: this.statusChip(order),
          actions: this.nextStep(order),
        },
      })),
    })}</div>`;
  },

  orderHref(order) {
    return `#/plan-tracker?plan=${encodeURIComponent(order.plan_no)}`;
  },

  /** The order's status: the server's words on the list and the order page; a chip only when it is late or at risk. */
  statusChip(order, { header = false } = {}) {
    const tone = { on_track: "approved", not_planned: "held", at_risk: "waiting", late: "rejected" }[order.status] || "draft";
    const label = order.status_label || "—";
    if (header) return OpsKit.headerStatus(label, tone, order.status_reason || "");
    return OpsKit.status(label, { act: ["late", "at_risk"].includes(order.status), tone, reason: order.status_reason || "" });
  },

  /** The one button of a row: the next step's own verb where it leads to a screen this person may open, else View. */
  nextStep(order) {
    const next = order.next_step;
    const title = next ? `${next.who}: ${next.action}${next.detail ? ` · ${next.detail}` : ""}` : "";
    const href = next ? this.link(next.href) : "";
    const action = String(next?.action || "");
    const verb = href ? UI.stepVerb(action.charAt(0).toUpperCase() + action.slice(1)) : "View";
    return UI.nextStep(verb === "Review" && !href ? "View" : verb, { href: href || this.orderHref(order), title });
  },

  /** The bought parts of one order as one bar: in stock or received, ordered, waiting for quotes, not started. */
  bar(order) {
    const bar = order.bar || {};
    if (order.legacy) return "—";
    if (!bar.total) {
      return `<div class="pt-seg" role="img" aria-label="No bought parts yet"></div>
        <div class="pt-bar-sub">${order.status === "not_planned" ? "Not released" : "No bought parts"}</div>`;
    }
    const kinds = [["done", "covered", "in stock or received"], ["ordered", "ordered", "ordered"],
      ["quoting", "quoting", "waiting for quotes"], ["not_started", "to buy", "not bought yet"]];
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
      return `<tr><td>${this.esc(row.department || "Joiner kits")}</td><td class="nowrap">${UI.listDate(row.need_by)}</td>
        <td class="num">${this.esc(`${row.ready ?? 0} of ${row.items ?? 0}`)}</td>
        <td>${OpsKit.status(ready ? "Kits ready" : row.short ? "Material short" : "Kits not ready", { act: Boolean(row.short) && !ready, tone: row.short ? "rejected" : "waiting" })}</td>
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
    const documents = new Set(purchases.map((doc) => doc.no));
    const productCode = detail.product_code || line.item_code;
    const bom = this.can("master.view") && productCode
      ? UI.documentNumber(productCode, { href: `#/boms/${encodeURIComponent(productCode)}`, showType: false }) : this.esc(productCode || "");
    const expedition = detail.expedite;
    const expedite = expedition && (this.detailLink(`#/purchase-orders/${encodeURIComponent(expedition.no)}`) || expedition.contact);
    const focus = this.purchaseFocus;
    // the status line says what the purchases of the short parts stand at; the header and the trail say the rest
    const approved = waiting.filter((part) => this.isApprovedNoPo(part));
    const requestNos = [...new Set(approved.flatMap((part) => part.documents.filter((doc) => doc.kind === "request").map((doc) => doc.no)))];
    const summary = approved.length
      ? `${plural(approved.length, "part")} approved on ${requestNos.join(", ")}, no PO yet`
      : waiting.length ? `Waiting for ${plural(waiting.length, "part")}` : detail.ready ? "All parts are ready to build" : "";
    const check = (detail.trail || []).find((step) => step.name === "Store check" && !step.done && step.href);
    const confirmHref = check && this.can("material.manage") ? this.detailLink(check.href) : "";
    const action = confirmHref ? `<a class="btn btn-primary" href="${this.esc(confirmHref)}">Confirm stock check</a>`
      : expedite ? `<a class="btn btn-primary" href="${this.esc(expedite)}" title="Ask the buyer to expedite">Follow up</a>` : "";
    OpsKit.loadStyles();
    host.innerHTML = `<article class="pt-order rec-page ops-record">
      ${UI.backLink("#/plan-tracker", "Production orders")}
      ${UI.recordHeader({
        number: order.plan_no, title: order.product || "", status: this.statusChip(order, { header: true }),
        facts: [["Qty", this.esc(formatQty(order.qty, order.uom))], ["Plant", this.esc(order.plant_name || order.plant || "")],
          ["Build starts", detail.start_date ? UI.listDate(detail.start_date) : ""], ["Need by", order.need_by ? UI.listDate(order.need_by) : ""],
          ["Bill of material", bom]],
      })}
      ${this.detailTrail(detail.trail || [], { status: action ? OpsKit.statusLine([summary]) : "", action })}
      <section class="card pt-order-tabs">
        ${UI.tabs("ptOrderTabs", [
          { key: "parts", label: "Parts", count: parts.length, html: order.legacy ? this.legacyParts(order.components) : this.detailParts(order, parts) },
          { key: "purchases", label: "Purchases", count: documents.size, html: this.detailPurchases(order, purchases) },
          { key: "tracker", label: "Tracker", html: `<div class="card-body">${this.tracker(order, detail)}</div>` },
          { key: "activity", label: "History", html: '<div data-plan-activity></div>' },
        ], focus ? "purchases" : "parts")}
      </section>
    </article>`;
    this.detailActivity(host.querySelector("[data-plan-activity]"), detail.events || []);
    if (focus) host.querySelector(`[data-plan-purchase="${CSS.escape(focus)}"]`)?.focus();
  },

  /** The documents of this production order as the Tracker: its MRP run, stock check, material requests, purchases, receipts. */
  tracker(order, detail) {
    const events = detail.events || [];
    const purchases = detail.purchases || [];
    const fromEvents = (route) => [...new Map(events.filter((event) => event.no && String(event.href || "").startsWith(`#/${route}/`))
      .map((event) => [event.no, { no: event.no, href: this.detailLink(event.href), date: OpsKit.day(event.at) }])).values()];
    const check = (detail.trail || []).find((step) => step.name === "Store check" && step.href);
    const checkNo = check ? decodeURIComponent(check.href.split("/").at(-1)) : "";
    const requests = [...new Map([
      ...purchases.filter((doc) => doc.kind === "request").map((doc) => [doc.no, doc.status]),
      ...purchases.filter((doc) => doc.request_no).map((doc) => [doc.request_no, ""]),
    ]).entries()];
    const orders = [...new Map(purchases.filter((doc) => doc.kind === "po").map((doc) => [doc.no, doc])).values()];
    return UI.trackerTree({ label: "Documents of this production order", steps: [
      { name: "Production order", docs: [{ no: order.plan_no, label: order.product, status: order.status_label, date: order.need_by, dateLabel: "needed", current: true }] },
      { name: "MRP run", docs: detail.mrp_no ? [{ no: detail.mrp_no, href: this.detailLink(`#/mrp/${encodeURIComponent(detail.mrp_no)}`) }] : [] },
      { name: "Stock check", docs: checkNo ? [{ no: checkNo, href: this.detailLink(check.href), status: check.done ? "Confirmed" : "To confirm" }] : [] },
      { name: "Material requests", docs: fromEvents("material-requests") },
      { name: "Purchase requests", docs: requests.map(([no, status]) => ({ no, status,
        href: this.detailLink(`#/requisitions/${encodeURIComponent(no)}`) })) },
      { name: "Purchase orders", docs: orders.map((doc) => ({ no: doc.no, label: doc.supplier || "", status: doc.status,
        href: this.detailLink(`#/purchase-orders/${encodeURIComponent(doc.no)}`), date: doc.expected, dateLabel: "expected" })) },
      { name: "Goods receipts", docs: fromEvents("receiving") },
    ] });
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

  /**
   * The order's trail card from the server's steps: "Store check" reads Stock check, a step with parts says how many, the
   * ERP file reads "From the ERP", and the stock check the viewer has to confirm says "With you". The status line (and its
   * one button) is drawn only when there is an action.
   */
  detailTrail(steps, { status = "", action = "" } = {}) {
    if (!steps.length) return "";
    const names = { "Store check": ["Stock check", "Stock checked"], Released: ["Release", "Released"],
      "Parts bought": ["Parts bought", "Parts bought"], "Parts received": ["Parts received", "Parts received"] };
    return OpsKit.trailCard(steps.map((step) => {
      const [current, total] = step.progress || [];
      const [name, doneName] = names[step.name] || [step.name, step.name];
      const toConfirm = step.name === "Store check" && !step.done && step.href;
      return {
        name, doneName, done: Boolean(step.done), part: Boolean(current && total && current < total), now: Boolean(toConfirm),
        href: this.detailLink(step.href),
        lines: [toConfirm ? "To confirm" : "", total ? `${current} of ${plural(total, "part")}` : "", step.at ? UI.listDate(OpsKit.day(step.at)) : "",
          step.done && step.who ? (step.who === "ERP file" ? "From the ERP" : OpsKit.person(step.who)) : "",
          toConfirm && this.can("material.manage") ? OpsKit.withWho(Auth.me?.display_name) : ""].filter(Boolean),
      };
    }), { label: "Production order progress", status, action });
  },

  /** A short part whose purchase request is approved and has no order yet (the request's own status word says Approved). */
  isApprovedNoPo(part) {
    const docs = part.documents || [];
    return !part.ready && docs.some((doc) => doc.kind === "request" && doc.status === "Approved") && !docs.some((doc) => doc.kind === "po");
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

  /** The expected date; the need-by under it only when the date misses it (or the need-by has passed). */
  detailDate(expected, need, late, basis) {
    const date = expected ? `<span class="${late ? "pt-late" : ""}">${UI.listDate(expected)}</span>` : '<span class="cell-muted">—</span>';
    const note = [expected && basis === "need_by" ? "requested date" : "", late && need ? `needed ${UI.listDate(need)}` : ""].filter(Boolean);
    return `<span class="nowrap">${date}</span>${note.length ? `<div class="cell-muted">${note.join(" · ")}</div>` : ""}`;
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
      // A part holding up an order past its need-by is late whatever its stage (the server's `risk`)
      const late = !part.ready && (Boolean(part.risk) || part.tone === "rejected");
      return `<tr><td><strong>${item}</strong> <span class="cell-muted">${this.esc(part.item_code)}</span></td>
        <td class="num">${this.detailQty(part.need, part.uom)}</td><td class="num">${this.detailQty(part.stock)}</td>
        <td class="num">${this.detailQty(part.set_aside)}</td><td>${part.documents.map((doc) =>
          `<div>${this.purchaseNumber(order, doc.no, doc.kind)} <span class="cell-muted">${this.esc(doc.status)}</span></div>`).join("") || "—"}</td>
        <td>${part.ready ? '<span class="cell-muted">—</span>' : this.detailDate(part.expected, part.need_by, late)}</td>
        <td>${this.isApprovedNoPo(part) && !late ? OpsKit.status("Approved, no PO yet")
          : OpsKit.status(part.status, { act: late, tone: late ? "rejected" : part.tone,
            reason: late && part.need_by ? `Needed ${UI.listDate(part.need_by)}` : "" })}</td></tr>`;
    }).join("");
    return this.detailTable("Parts", [["Part"], ["Need", true], ["In stock", true], ["Set aside", true], ["Being bought"],
      ["Expected"], ["Status"]], body);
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
        <td>${OpsKit.status(doc.status, { act: late, tone: late ? "rejected" : "waiting" })}</td>
        <td>${this.detailDate(doc.expected, doc.need_by, late, doc.expected_basis)}</td>
        <td>${this.esc(doc.buyer || "—")}</td></tr>`;
    }).join("");
    return this.detailTable("Purchases", [["Document"], ["Part"], ["For this order", true], ["Ordered", true], ["Supplier"],
      ["Status"], ["Expected"], ["Buyer"]], body);
  },

  /** History: every event of the order and its documents, oldest first, the same table as every record. */
  detailActivity(host, events) {
    if (!host) return;
    const rows = events.map((event) => ({ at: event.at, who: event.who || "—", automated: UI.isAutomatedActor(event.who),
      what: [event.text, event.no].filter(Boolean).join(" · ") }))
      .sort((a, b) => String(a.at || "").localeCompare(String(b.at || "")));
    host.innerHTML = DocTimeline.table(rows, "Nothing has happened yet.", "");
  },

  legacyParts(rows) {
    if (!rows.length) return UI.emptyState({ title: "No parts recorded for this order yet", icon: "ti-packages", compact: true });
    return this.detailTable("Parts", [["Part"], ["Need", true], ["Need by"], ["Status"]],
      rows.map((row) => `<tr><td>${this.esc(row.item || row.item_code)}</td>
        <td class="num">${this.detailQty(row.qty, row.uom)}</td><td>${row.need_by ? UI.listDate(row.need_by) : "—"}</td><td>—</td></tr>`).join(""));
  },
};
