/**
 * MRP runs (#/mrp) and one run (#/mrp/{no}): header, trail from the ERP file to purchase orders, buying figures,
 * summary, production orders, what to buy grouped by buying route, and the product structure (css/mrp-run.css).
 * Quantities and money come from /api/mrp as strings; nothing is added up in the browser.
 *
 * Kit: .page-header/.page-actions, UI.card, UI.pill, UI.statusChip, UI.documentNumber, UI.insight, UI.facts,
 * UI.emptyState/UI.loadingState/UI.errorState, .table-wrap > table.data-table, .doc-no, .cell-muted.
 */
const MrpView = {
  STATUS: {
    done: { label: "Done", tone: "done" },
    superseded: { label: "Superseded", tone: "muted" },
    released: { label: "Released", tone: "info" },
  },

  runs: null,
  run: null,
  runNo: null,
  chain: null,
  busy: false,
  confirming: false,
  listFilter: "all",
  releaseResult: null,
  pendingNote: null,
  pendingSweep: null,

  esc(value) {
    return escapeText(value);
  },

  num(value) {
    const n = Number(value);
    return Number.isFinite(n) ? n : 0;
  },

  when(iso) {
    return /T\d\d:\d\d/.test(String(iso)) ? UI.dateTime(iso) : UI.date(iso);
  },

  lines() {
    return Array.isArray(this.run?.lines) ? this.run.lines : [];
  },

  makeBuy(line) {
    return String(line.make_or_buy || "").toLowerCase() === "make" ? "make" : "buy";
  },

  /** A run's status on the list, the run page and the dashboards: released, superseded, held, ready or nothing to release. */
  statusOf(run) {
    const key = String(run?.status || "done").toLowerCase();
    if (this.isReleased(run)) return { label: "Released", tone: "sent" };
    if (key === "superseded") return { label: "Superseded", tone: "draft", reason: "A later run replaced this one" };
    if (run?.release_guard?.status === "held") return { label: "Held for review", tone: "waiting", act: true, reason: run.release_guard.reason || "" };
    const short = run?.lines && Array.isArray(run.lines) ? this.shortBuyOf(run).length : this.num(run?.short);
    if (key === "done" && !short) return { label: "Nothing to release", tone: "draft", reason: "Every bought part is covered" };
    if (key === "done") return { label: "Ready to release", tone: "approved", act: true };
    return this.STATUS[key] || { label: UI.sentenceCase(key.replace(/_/g, " ")) || "Run complete", tone: "draft" };
  },

  released() {
    const status = String(this.run?.status || "").toLowerCase();
    return status === "released" || !!this.run?.released_at;
  },

  /** The ERP sends its own MRP results (`mrp_from_erp`): they are read here, and MRP is neither run nor released here. */
  fromErp() {
    return typeof Nav !== "undefined" && Nav.company().mrpFromErp;
  },

  canRun() {
    return typeof Auth !== "undefined" && Auth.can("mrp.run") && !this.fromErp();
  },

  canRelease() {
    return typeof Auth !== "undefined" && Auth.can("mrp.release") && !this.fromErp();
  },

  shortBuy() {
    return this.shortBuyOf(this.run);
  },

  shortBuyOf(run) {
    const lines = Array.isArray(run?.lines) ? run.lines : [];
    return lines.filter((line) => this.makeBuy(line) === "buy" && this.num(line.net) > 0);
  },

  render(container, params) {
    if (params?.id) return this.renderRun(container, this.runId(params), ["all", "bom"].includes(params.tab) ? params.tab : null, params.check);
    return this.renderList(container, Router.context?.tab?.key === "requirements" || params?.view === "requirements", params?.run === "1");
  },

  runId(params) {
    if (!params || !params.id) return null;
    try {
      return decodeURIComponent(params.id);
    } catch {
      return String(params.id);
    }
  },

  // ---------------------------------------------------------------- #/mrp: the runs, not a run

  async renderList(container, showRequirements = false, openRun = false) {
    this.run = null;
    this.runNo = null;
    this.chain = null;
    this.releaseResult = null;
    this.busy = false;
    this.confirming = false;
    this.listFilter = "current";
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>MRP</h1>
        </div>
        <div class="page-actions" id="mrpActions"></div>
      </div>
      <div id="mrpNote"></div>
      <div id="mrpListViews"></div><div id="tableWrap">${UI.skeletonRows(4, "Loading MRP runs")}</div>`;
    this.actions(null);
    if (this.fromErp()) {
      document.getElementById("mrpNote").innerHTML = '<p class="cell-muted" role="status">The ERP plans material for this company. Its MRP results are shown here; MRP is not run here.</p>';
    }
    const runButton = document.getElementById("mrpRunBtn");
    if (openRun && runButton) void this.chooseRun(runButton); // arrived from a demand import's "Run MRP for these orders"
    if (this.pendingNote) {
      this.note(this.pendingNote);
      this.pendingNote = null;
    }
    this.showSweep();
    this.runsError = null;
    try {
      this.runs = await API.getJSON("/api/mrp/runs");
    } catch (error) {
      this.runs = null;
      this.runsError = error;
    }
    if (!document.getElementById("tableWrap")) return; // the person has already gone to another page
    this.drawList();
    if (showRequirements && this.runs?.length) window.location.hash = this.runHref(this.runs[0].no); // the newest run's page
  },

  drawList() {
    const wrap = document.getElementById("tableWrap");
    const filters = document.getElementById("mrpListViews");
    if (!wrap) return;
    if (this.runs === null) {
      const error = this.runsError;
      wrap.innerHTML = error?.status === 403 ? UI.noAccess({ what: "MRP runs", error })
        : UI.errorState({ title: "MRP runs could not load", text: OpsKit.errorText(error, "Reload to try again.") });
      return;
    }
    const rows = Array.isArray(this.runs) ? this.runs : [];
    const views = [
      { key: "current", label: "Open runs", test: (run) => String(run.status || "").toLowerCase() !== "superseded" && !this.isReleased(run) },
      { key: "released", label: "Released", test: (run) => this.isReleased(run) },
      { key: "all", label: "All", test: () => true },
    ];
    const draw = () => {
      const shown = rows.filter(views.find((view) => view.key === this.listFilter).test);
      wrap.innerHTML = UI.dataTable({
        label: "MRP runs", open: true, worklist: true, empty: rows.length ? "No matching runs" : "No MRP runs",
        emptyActions: rows.length ? "" : '<a class="btn btn-sm" href="#/plan-tracker">View production orders</a>',
        columns: [
          { key: "run", label: "Run", type: "doc" }, { key: "place", label: "Place" },
          { key: "lines", label: "Lines", type: "qty" }, { key: "short", label: "Short", type: "qty" },
          { key: "by", label: "Run by", type: "person" }, { key: "when", label: "Run on", type: "date" },
          { key: "status", label: "Status", type: "status" }, UI.nextStepColumn(),
        ],
        rows: shown.map((run) => {
          const status = this.statusOf(run);
          const act = Boolean(status.act) && this.canRelease();
          return {
            key: run.no, values: { ...run, run: run.no, place: run.location_name || "", when: OpsKit.day(run.run_at), status: status.label },
            cells: {
              run: UI.documentNumber(run.no, { href: this.runHref(run.no), showType: false }),
              place: UI.tableText(run.location_name || run.location || "—", "", run.make != null ? `${plural(this.num(run.make), "part")} to make` : ""),
              lines: this.esc(run.lines), short: this.esc(run.short), by: UI.tableText(run.by || "—"),
              when: OpsKit.day(run.run_at),
              status: OpsKit.status(status.label, { act, tone: status.tone, reason: status.reason || "" }),
              actions: UI.nextStep(act ? "Review" : "View", { href: this.runHref(run.no) }),
            },
          };
        }),
      });
      UI.bindTable(wrap, { onOpen: (key) => { window.location.hash = this.runHref(key); } }); // the run's own page, never a side panel
    };
    if (rows.length) {
      filters.innerHTML = UI.filterChips({ label: "Run status", items: views.map((view) => ({
        ...view, count: rows.filter(view.test).length, active: view.key === this.listFilter,
      })) });
      UI.bindFilterChips(filters, (key) => { this.listFilter = key; draw(); });
    }
    draw();
  },

  runHref(no) {
    return `#/mrp/${encodeURIComponent(no)}`;
  },

  isReleased(run) {
    return String(run?.status || "").toLowerCase() === "released" || !!run?.released_at;
  },

  // ---------------------------------------------------------------- #/mrp/{no}: the one run
  // Every figure on this page comes from /api/mrp/runs/{no}: estimates, routes, totals and the summary are worked out on
  // the server. The page only lays them out.

  loadStyles() {
    UI.loadStyles("/css/record-progress.css", "/css/record-page.css", "/css/mrp-run.css");
  },

  async renderRun(container, no, tab = null, check = null) {
    this.loadStyles();
    this.runNo = no;
    this.run = null;
    this.chain = null;
    if (this.releaseResult?.no !== no) this.releaseResult = null; // keep the answer while redrawing a release
    this.busy = false;
    this.confirming = false;
    container.innerHTML = `
      <div class="rec-page ops-record">
        ${Master.recordBack("#/mrp", "MRP")}
        <div id="mrpMeta">${UI.recordHeader({ number: no, primary: '<div class="mrp-actions" id="mrpActions"></div>' })}</div>
        <div id="mrpNote"></div>
        <div id="mrpConfirm"></div>
        <div class="rec-page" id="mrpMain">${UI.loadingState(5, "Loading the MRP run…")}</div>
      </div>`;
    this.actions(null);
    let detail = null;
    let failure = null;
    try {
      detail = await API.getJSON(`/api/mrp/runs/${encodeURIComponent(no)}`);
    } catch (error) {
      detail = null;
      failure = error;
    }
    if (!document.getElementById("mrpMain") || this.runNo !== no) return; // gone, or another run is on screen
    if (!detail || typeof detail !== "object" || String(detail.no || "") !== no) {
      this.meta({ no, status: "done" });
      document.getElementById("mrpMain").innerHTML = `<div class="card"><div class="card-body">${failure && failure.status === 403
        ? UI.noAccess({ what: "MRP runs", error: failure })
        : UI.errorState({
          title: `Run ${no} could not load`,
          text: OpsKit.errorText(failure, "It may not exist. Reload the page to try again."),
        })}</div></div>`;
      return;
    }
    this.run = { ...detail, by: detail.by || "the system" };
    this.actions(this.run);
    this.draw();
    this.loadChain();
    if (check && this.run.checks?.includes(check)) this.focusRelease(check);
  },

  async loadChain() {
    const no = this.runNo;
    if (!document.getElementById("mrpRelease") || !no) return;
    let chain;
    try {
      chain = await API.getJSON(`/api/trace/chain/mrp/${encodeURIComponent(no)}?soft=1`);
    } catch {
      chain = { rows: [] };
    }
    if (!document.getElementById("mrpRelease") || this.runNo !== no) return;
    this.chain = chain;
    this.drawTrail();
  },

  /** The status a person reads on the run: the same words as the list. */
  pageStatus(run) {
    return this.statusOf(run);
  },

  /** Rupees with paise, as every list and header writes them. */
  amount(value) {
    if (value === null || value === undefined || value === "") return "—";
    return UI.money(value, true);
  },

  qty(value, uom) {
    return this.esc(formatQty(value, uom));
  },

  // The header: number, place, value to buy and status; who started it, when, and the release; Run again and Release.
  meta(run) {
    const box = document.getElementById("mrpMeta");
    if (!box || !run) return;
    const status = this.pageStatus(run);
    const started = run.started || {};
    const by = run.released_by;
    const hold = run.hold && !this.isReleased(run) && run.status !== "superseded" ? tidyMoney(run.hold) : "";
    OpsKit.loadStyles();
    box.innerHTML = UI.recordHeader({
      number: run.no, title: run.location_name || "",
      value: run.buying?.total != null ? UI.listMoney(run.buying.total) : "",
      status: OpsKit.headerStatus(status.label, status.tone, [status.reason, hold].filter(Boolean).join(" · ")),
      facts: [
        ["Run by", this.esc(started.mode === "automatic" ? "Automatic" : started.by || run.by || "—")],
        ["Run on", run.run_at ? this.esc(UI.dateTime(run.run_at)) : ""],
        ["Released", this.isReleased(run) ? this.esc(`${by?.kind === "autopilot" ? "Automatically" : by?.name || ""} ${UI.dateTime(run.released_at)}`.trim()) : ""],
        ["Parts to buy", run.buying?.lines != null ? this.esc(String(run.buying.lines)) : ""],
        ["Audit trail", run.run_at && Auth.can("audit.view") ? `<a href="#/audit?document=${encodeURIComponent(run.no)}">Open</a>` : ""],
      ],
      primary: '<div class="mrp-actions" id="mrpActions"></div>',
    });
    this.actions(run);
  },

  draw() {
    const box = document.getElementById("mrpMain");
    if (!box || !this.run) return;
    box.innerHTML = `
      <section class="card" id="mrpRelease" aria-label="From the ERP file to purchase orders"></section>
      ${this.cards()}
      ${this.summaryCard()}
      ${this.ordersCard()}
      ${this.buyCard()}
      ${this.structureCard()}`;
    this.drawTrail();
    this.meta(this.run);
    this.wire();
    if (this.pendingNote) {
      this.note(this.pendingNote);
      this.pendingNote = null;
    }
    this.showSweep();
  },

  showSweep() {
    const box = document.getElementById("mrpNote");
    if (!this.pendingSweep || !box) return;
    box.insertAdjacentHTML("beforeend", `<div role="status">${this.pendingSweep}</div>`);
    this.pendingSweep = null;
  },

  // ---------------------------------------------------------------- 1. the trail, from the ERP file to purchase orders

  /** A link the person may open: record screens are checked against their permissions (PlanTrackerView.stageLink). */
  link(href) {
    if (!href) return "";
    return /^#\/(?:demand|mrp|plan-tracker)\b/.test(href) ? href : PlanTrackerView.stageLink({ href });
  },

  chainHref(kind) {
    const row = (this.chain?.rows || []).find((r) => r.kind === kind && r.href);
    return row ? row.href : "";
  },

  trailSteps() {
    const run = this.run;
    const no = encodeURIComponent(run.no);
    const released = this.isReleased(run);
    const buying = run.buying || {};
    const controls = run.controls || {};
    const down = run.downstream || { requests: [], rfqs: [], pos: [] };
    const quality = down.quality || {};
    const orders = run.parameters?.orders || [];
    const loaded = run.demand_import;
    const started = run.started || {};
    const parts = buying.lines ?? this.shortBuy().length;
    const checked = this.lines().filter((line) => this.makeBuy(line) === "buy").length;
    const checks = run.store_checks?.length ? run.store_checks : (run.checks || []).map((check) => ({ no: check }));
    const held = run.release_guard?.status === "held";
    const requests = down.requests || [];
    const decided = requests.length && requests.every((r) => !["draft", "pending", "submitted", "returned"].includes(String(r.status)));
    const one = (rows, base) => rows.length === 1 ? `${base}/${encodeURIComponent(rows[0].no)}` : base;
    const numbers = (rows, base) => rows.map((r) => UI.documentNumber(r.no, { href: this.link(`${base}/${encodeURIComponent(r.no)}`), showType: false })).join(", ");
    const contract = buying.contract || {};
    const rfq = buying.rfq || {};
    return [
      {
        name: "Orders", href: "#/demand", done: true, who: [["Operations"]],
        lines: [loaded?.source ? this.esc(loaded.source) : "", plural(orders.length, "order"), loaded?.at ? this.esc(UI.dateTime(loaded.at)) : ""],
      },
      {
        name: "MRP run", href: `#/mrp/${no}`, done: true,
        who: [[started.mode === "automatic" ? "Automatic" : started.by || run.by, started.mode === "automatic" ? "auto" : ""]],
        lines: [`${plural(checked, "bought part")} checked`, `${this.shortBuy().length} short · ${this.esc(UI.dateTime(run.run_at))}`],
      },
      {
        name: "Release", href: `#/mrp/${no}`, done: released,
        who: released ? [[run.released_by?.kind === "autopilot" ? "Automatic" : run.released_by?.name || "Released", "auto"]]
          : controls.auto_release && !held ? [["Automatic", "auto"]]
            : [[`You${controls.above_limit ? ` · above ${tidyMoney(controls.release_limit_words || "")}` : ""}`, "you"]],
        lines: released ? [`Released ${this.esc(UI.dateTime(run.released_at))}`]
          : [`${plural(parts, "part")} · ${this.amount(buying.total)}`,
            controls.auto_release ? `Automatic up to ${this.esc(tidyMoney(controls.release_limit_words || ""))}` : "Released by hand"],
      },
      {
        name: "Stock check", href: checks.length === 1 ? this.checkHref(checks[0].no, run.no) : this.chainHref("check") || "#/store-check",
        done: released && checks.length > 0 && !checks.some((check) => this.checkPending(check)),
        who: [[controls.autopilot ? "Automatic" : "Store", controls.autopilot ? "auto" : ""]],
        lines: released && checks.length
          ? [checks.map((check) => `<span data-mrp-check="${this.esc(check.no)}">${UI.documentNumber(check.no, { href: this.checkHref(check.no, run.no), showType: false })}</span>`).join(", "),
            checks.some((check) => this.checkPending(check)) ? "To confirm" : "Confirmed"]
          : ["Confirms what is still short"],
      },
      {
        name: "Purchase request", href: one(requests, "#/requisitions"), done: !!decided,
        who: [["Automatic", "auto"], ["Manager approves", decided ? "" : "you"]],
        lines: requests.length
          ? [numbers(requests, "#/requisitions"), requests.map((r) => `${plural(r.lines, "line")} · ${this.amount(r.value)} · ${
            this.esc(UI.sentenceCase(String(r.status).replace(/_/g, " ")).toLowerCase())}`).join("; ")]
          : [`${plural(parts, "line")} · ${this.amount(buying.total)}`,
            controls.requests_need_approval === false ? "No approval needed" : "Approval rules apply"],
      },
      {
        // the RFQs and the orders are one step, so the trail keeps room for the quality check
        name: "RFQs and POs", href: one(down.pos?.length ? down.pos : down.rfqs || [], down.pos?.length ? "#/purchase-orders" : "#/rfqs"),
        done: (down.pos || []).length > 0,
        who: [...(contract.lines ? [["Automatic", "auto"]] : []), ...(rfq.lines ? [[controls.autopilot ? "Automatic" : "Buyer", controls.autopilot ? "auto" : "you"]] : [])],
        lines: [
          (down.rfqs || []).length ? `<strong>${plural(down.rfqs.length, "RFQ")}</strong> ${numbers(down.rfqs, "#/rfqs")}`
            : rfq.lines ? `<strong>${plural(rfq.count, "RFQ")}</strong> for ${plural(rfq.lines, "part")}` : "",
          (down.pos || []).length ? `<strong>${plural(down.pos.length, "PO")}</strong> ${numbers(down.pos, "#/purchase-orders")}`
            : contract.lines ? `<strong>${plural(contract.suppliers?.length || 1, "contract PO")}</strong> to ${this.esc((contract.suppliers || []).join(", "))} at once` : "",
          !(down.rfqs || []).length && !(down.pos || []).length && !rfq.lines && !contract.lines ? (this.run.buying ? "Nothing to buy" : "After the purchase request") : "",
        ],
      },
      {
        name: "Goods received", href: one((quality.receipts || []).map((no) => ({ no })), "#/receiving"),
        done: Boolean(quality.received?.done && quality.quality?.done), who: [["Store"], ["Quality"]],
        lines: !quality.received || quality.received.lines?.[0] === "Not started" ? ["Not started"]
          : [...(quality.received?.lines || []), ...(quality.quality?.lines || [])].map((text) => this.esc(text)),
      },
      {
        name: "In stock", href: "", done: Boolean(quality.stock?.done), who: [["Store"]],
        lines: (quality.stock?.lines || ["Not started"]).map((text) => this.esc(text)),
      },
    ];
  },

  drawTrail() {
    const box = document.getElementById("mrpRelease");
    if (!box || !this.run) return;
    const steps = this.trailSteps();
    const superseded = String(this.run.status || "").toLowerCase() === "superseded";
    const now = superseded ? -1 : steps.findIndex((step) => !step.done);
    box.innerHTML = UI.recordTrail({
      title: "From the ERP file to stock",
      label: `Steps of MRP run ${this.run.no}`, now,
      steps: steps.map((step) => ({ ...step, href: this.link(step.href) })),
    });
  },

  // ---------------------------------------------------------------- 2. the buying figures and the summary

  cards() {
    const buying = this.run.buying;
    if (!buying || (!buying.lines && !buying.in_stock)) return "";
    const card = (label, value, sub, tone = "") => UI.recordFigure(label, value, sub, tone);
    const contract = buying.contract || {};
    const rfq = buying.rfq || {};
    const direct = buying.direct || {};
    return `<section class="rec-cards" id="mrpSummary" aria-label="What will be bought">
      ${card("Purchase request on release (estimate)", this.amount(buying.total), `${plural(buying.lines, "part")} · before GST`, "request")}
      ${card("Under contract", contract.lines ? `${plural(contract.lines, "part")} · ${this.amount(contract.value)}` : "None",
        contract.lines ? `${this.esc((contract.suppliers || []).join(", "))} · PO goes by itself` : "no part has a contract price here")}
      ${card("Through RFQs (estimate)", rfq.lines ? `${plural(rfq.lines, "part")} · ${this.amount(rfq.value)}` : "None",
        `${rfq.lines ? `${plural(rfq.count, "RFQ")}, one per category · the price comes from the quotes` : "no part needs quotes"}${direct.lines ? ` · ${plural(direct.lines, "part")} bought directly (${this.amount(direct.value)})` : ""}`)}
      ${card("Already in stock", plural(buying.in_stock, "part"), "nothing to buy", "stock")}
    </section>`;
  },

  summaryCard() {
    const summary = this.run.summary;
    if (!summary?.text || !this.run.buying?.lines) return "";
    const attention = summary.attention || [];
    return `<section class="card rec-summary" aria-label="Summary">
      <div><h2>Summary</h2><p>${this.esc(tidyMoney(summary.text))}</p></div>
      ${attention.length ? `<div class="rec-summary-side"><h3>Needs attention</h3>${attention.map((item) =>
        `<div><strong>${this.esc(tidyMoney(item.title))}</strong><div class="cell-muted">${this.esc(tidyMoney(item.detail))}</div></div>`).join("")}</div>` : ""}
    </section>`;
  },

  // ---------------------------------------------------------------- 3. the production orders

  ordersCard() {
    const orders = this.run.run_orders || [];
    if (!orders.length) return "";
    const rows = orders.map((order) => {
      const status = !order.parts ? UI.statusChip("Covered by stock", "approved")
        : order.late ? UI.statusChip("Buying needed · late", "rejected") : UI.statusChip("Buying needed · on time", "info");
      return `<tr>
        <td>${UI.documentNumber(order.order_no, { href: `#/plan-tracker?plan=${encodeURIComponent(order.order_no)}`, showType: false })}</td>
        <td>${this.esc(order.product_name || order.product_code)}</td>
        <td class="num">${this.qty(order.qty, order.uom)}</td>
        <td class="nowrap">${UI.date(order.need_by)}</td>
        <td class="num">${this.esc(order.parts)}</td>
        <td class="num">${this.amount(order.value)}</td>
        <td>${status}</td>
      </tr>`;
    }).join("");
    return UI.card({
      title: "Production orders in this run", sub: "The product structure for each is below",
      body: `<div class="table-wrap"><table class="data-table"><thead><tr><th scope="col">Order</th><th scope="col">Product</th>
        <th scope="col" class="num">Qty</th><th scope="col">Need by</th><th scope="col" class="num">Parts to buy</th>
        <th scope="col" class="num">Value to buy</th><th scope="col">Status</th></tr></thead><tbody>${rows}</tbody></table></div>`,
    });
  },

  // ---------------------------------------------------------------- 4. what to buy, grouped by how it is bought

  /** How the quantity was worked out: need + safety − in stock − on order = short, then the lot and the purchase unit. */
  working(line) {
    const uom = line.uom;
    const onHand = line.usable_on_hand ?? line.on_hand;
    let text = `Need ${formatQty(line.gross, uom)} + safety stock ${formatQty(line.safety, uom)} − in stock ${formatQty(onHand, uom)} − on order ${formatQty(line.incoming, uom)} = short ${formatQty(line.net, uom)}`;
    if (this.num(line.planned_qty) !== this.num(line.net)) text += ` → lot size ${formatQty(line.planned_qty, uom)}`;
    if (line.purchase_uom && line.purchase_uom !== uom) text += ` → buy ${formatQty(line.purchase_qty, line.purchase_uom)} ${UI.unit(line.purchase_uom)}`;
    if (line.estimate_unit) {
      const basis = line.estimate_source === "average_paid"
        ? `${UI.estimateSource(line.estimate_source)} ·`
        : `estimate from the ${line.estimate_source} at`;
      text += ` · ${basis} ${this.amount(line.estimate_unit)} per ${UI.unit(line.purchase_uom || uom)}`;
    }
    return this.esc(text);
  },

  ordersOf(line) {
    const refs = [...new Set((line.pegs || line.claims || []).map((peg) => peg.demand_ref).filter(Boolean))];
    if (!refs.length && line.pegged_order_no) refs.push(line.pegged_order_no);
    return refs.map((ref) => `<span class="doc-no">${this.esc(ref)}</span>`).join(", ") || "—";
  },

  buyRow(line) {
    const no = this.esc(line.line_no);
    const uom = line.uom;
    const buyAs = line.purchase_uom && line.purchase_uom !== uom
      ? `<div class="cell-muted">buy as ${this.qty(line.purchase_qty, line.purchase_uom)} ${this.esc(UI.unit(line.purchase_uom))}</div>` : "";
    const orderBy = line.order_by ? (line.late ? `<strong>${UI.date(line.order_by)}</strong> <span class="cell-muted">late</span>` : UI.date(line.order_by)) : "—";
    return `<tr data-mrp-buy="${no}">
        <td><button type="button" class="rec-chev" aria-expanded="false" aria-controls="mrpWork${no}"
          aria-label="How the quantity of ${this.esc(line.item_name)} was worked out"><i class="ti ti-chevron-right" aria-hidden="true"></i></button></td>
        <td>${this.esc(line.item_name)} <span class="doc-no cell-muted">${this.esc(line.item_code)}</span></td>
        <td>${this.ordersOf(line)}</td>
        <td class="num">${this.qty(line.gross, uom)}</td>
        <td class="num">${this.qty(line.usable_on_hand ?? line.on_hand, uom)}</td>
        <td class="num"><strong>${this.qty(line.planned_qty, uom)} ${this.esc(UI.unit(uom))}</strong>${buyAs}</td>
        <td class="nowrap">${orderBy}${line.lead_days ? `<div class="cell-muted">${this.esc(line.lead_days)}-day lead</div>` : ""}</td>
        <td class="cell-muted">${this.esc((line.likely_suppliers || []).join(", ") || "—")}</td>
        <td class="num cell-muted">${line.last_paid ? this.amount(line.last_paid) : "—"}</td>
        <td class="num">${this.amount(line.estimate_value)}</td>
      </tr>
      <tr class="rec-work" id="mrpWork${no}" hidden><td></td><td colspan="9">${this.working(line)}</td></tr>`;
  },

  buyCard() {
    const buying = this.run.buying || { lines: this.shortBuy().length };
    // a server that does not yet work out the buying routes still shows the parts to buy, in one group
    const groups = buying.groups || (this.run.buying || !this.shortBuy().length ? [] : [{
      label: "To buy", reason: "how each part will be bought shows once the server is updated", value: null,
      lines: this.shortBuy().map((line) => line.line_no),
    }]);
    const byNo = new Map(this.lines().map((line) => [line.line_no, line]));
    const stocked = this.lines().filter((line) => this.makeBuy(line) === "buy" && this.num(line.planned_qty) <= 0);
    const inStock = stocked.length ? `<details class="mrp-instock"><summary>Already in stock · ${plural(stocked.length, "part")}, nothing to buy</summary>
        <div class="table-wrap"><table class="data-table"><thead><tr><th scope="col">Part</th><th scope="col" class="num">Need</th>
          <th scope="col" class="num">In stock</th></tr></thead><tbody>${stocked.map((line) => `<tr>
            <td>${this.esc(line.item_name)} <span class="doc-no cell-muted">${this.esc(line.item_code)}</span></td>
            <td class="num">${this.qty(line.gross, line.uom)} ${this.esc(UI.unit(line.uom))}</td>
            <td class="num">${this.qty(line.usable_on_hand ?? line.on_hand, line.uom)}</td></tr>`).join("")}</tbody></table></div>
      </details>` : "";
    if (!groups.length) {
      const failed = this.run.parameters?.planning_failed;
      return UI.card({
        title: "To buy",
        body: UI.emptyState({
          title: failed ? "Planning failed for this run" : this.lines().length ? "Nothing to buy in this run" : "This run has no lines",
          text: failed ? "Fix the planning data and run MRP again." : this.lines().length ? "Usable stock and supply arriving in time cover every bought part." : "The run found no confirmed order to explode.",
          compact: true,
        }) + inStock,
      });
    }
    const byDate = (a, b) => String(a.order_by || "9").localeCompare(String(b.order_by || "9")) || String(a.item_code).localeCompare(String(b.item_code));
    const body = groups.map((group) => {
      const lines = group.lines.map((no) => byNo.get(no)).filter(Boolean).sort(byDate);
      return `<tr class="mrp-group"><td colspan="9">${this.esc(group.label)} <span class="mrp-group-reason">· ${this.esc(tidyMoney(group.reason))}</span></td>
        <td class="num">${this.amount(group.value)}</td></tr>${lines.map((line) => this.buyRow(line)).join("")}`;
    }).join("");
    const unpriced = buying.unpriced ? ` · ${plural(buying.unpriced, "part")} without a price` : "";
    return UI.card({
      cls: "mrp-buy",
      title: `To buy · ${plural(buying.lines, "part")} ${UI.pill("Prices are estimates", "draft", { dot: false })}`,
      sub: `Grouped by how each part will be bought · the arrow opens how the quantity was worked out${unpriced}`,
      body: `<div class="table-wrap"><table class="data-table">
          <thead><tr><th scope="col"><span class="sr-only">Details</span></th><th scope="col">Part</th><th scope="col">For order</th>
            <th scope="col" class="num">Need</th><th scope="col" class="num">In stock</th><th scope="col" class="num">To buy</th>
            <th scope="col">Order by</th><th scope="col">Likely suppliers</th><th scope="col" class="num">Last paid</th>
            <th scope="col" class="num">Estimated value</th></tr></thead>
          <tbody>${body}</tbody>
          <tfoot><tr><td></td><td colspan="8">Total to buy (estimate)</td><td class="num">${this.amount(buying.total)}</td></tr></tfoot>
        </table></div>${inStock}`,
    });
  },

  // ---------------------------------------------------------------- 5. the product structure, one tree per order

  structureCard() {
    const tree = this.run.bom_tree;
    const orders = this.run.run_orders || this.run.parameters?.orders || [];
    if (!tree?.items || !orders.length) return "";
    const byCode = new Map(this.lines().map((line) => [line.item_code, line]));
    const kindOf = (code) => {
      const item = tree.items[code];
      if (String(item?.make_or_buy || "").toLowerCase() === "make") return "made";
      return this.num(byCode.get(code)?.planned_qty) > 0 ? "buy" : "stock";
    };
    const buys = new Map();
    const hasBuy = (code, path) => {
      if (buys.has(code)) return buys.get(code);
      const found = kindOf(code) === "buy" || (tree.items[code]?.children || []).some((child) => !path.includes(child) && hasBuy(child, [...path, code]));
      buys.set(code, found);
      return found;
    };
    let budget = 3000; // a very wide structure stops drawing instead of freezing the page
    const node = (code, path) => {
      const item = tree.items[code];
      if (!item || budget-- <= 0) return "";
      const line = byCode.get(code);
      const kind = kindOf(code);
      const words = { made: "made here", buy: "to buy", stock: "in stock" }[kind];
      let facts = "";
      if (kind === "made") facts = line ? ` · ${this.qty(line.gross, line.uom)} ${this.esc(UI.unit(line.uom))}` : "";
      else if (kind === "buy") {
        facts = ` · need ${this.qty(line.gross, line.uom)}, in stock ${this.qty(line.usable_on_hand ?? line.on_hand, line.uom)} · <strong>buy ${this.qty(line.planned_qty, line.uom)} ${this.esc(UI.unit(line.uom))}</strong>${line.route?.kind === "contract" ? " · contract" : ""}`;
      } else facts = " · in stock";
      const label = `<span class="mrp-dot is-${kind}" aria-hidden="true"></span><span class="sr-only">${words}: </span>${this.esc(item.name || code)}${facts}`;
      const children = kind === "made" ? (item.children || []).filter((child) => !path.includes(child)) : [];
      if (!children.length) return `<li>${label}</li>`;
      return `<li><details${hasBuy(code, path) ? " open" : ""}><summary>${label}</summary>
        <ul>${children.map((child) => node(child, [...path, code])).join("")}</ul></details></li>`;
    };
    const legend = `<span class="mrp-legend"><span><span class="mrp-dot is-buy" aria-hidden="true"></span>to buy</span>
      <span><span class="mrp-dot is-stock" aria-hidden="true"></span>in stock</span>
      <span><span class="mrp-dot is-made" aria-hidden="true"></span>made here</span></span>`;
    const body = orders.map((order, index) => `<details class="mrp-order"${index === 0 ? " open" : ""}>
        <summary><strong>${this.esc(order.order_no)} · ${this.esc(order.product_name || order.product_code)}${order.parts == null ? "" : ` · ${plural(order.parts, "part")} to buy`}</strong></summary>
        <ul class="mrp-tree">${node(order.product_code, [])}</ul>
      </details>`).join("");
    return UI.card({ title: "Product structure", sub: legend, body });
  },

  wire() {
    const main = document.getElementById("mrpMain");
    main.onclick = (event) => {
      const chevron = event.target.closest(".rec-chev");
      if (!chevron) return;
      const open = chevron.getAttribute("aria-expanded") !== "true";
      chevron.setAttribute("aria-expanded", String(open));
      const work = document.getElementById(chevron.getAttribute("aria-controls"));
      if (work) work.hidden = !open;
    };
  },

  // ---------------------------------------------------------------- what the release made

  checkHref(no, runNo) {
    const check = encodeURIComponent(no);
    return Auth.can("stock.view", "material.manage") ? `#/store-check/${check}`
      : `#/mrp/${encodeURIComponent(runNo)}?check=${check}`;
  },

  checkPending(check) {
    return ["proposed", "confirming"].includes(check.status);
  },

  focusRelease(no) {
    const box = document.getElementById("mrpRelease");
    if (!box) return;
    const check = no && [...box.querySelectorAll("[data-mrp-check]")]
      .find((entry) => entry.dataset.mrpCheck === no);
    const target = check || box;
    target.tabIndex = -1;
    target.focus({ preventScroll: true });
    target.scrollIntoView({ block: "center", behavior: "smooth" });
  },

  releaseLinks(entries, prefix) {
    const seen = new Set();
    return (Array.isArray(entries) ? entries : [])
      .map((entry) => (typeof entry === "string" || typeof entry === "number" ? String(entry) : String(entry?.no || entry?.mr_no || entry?.check_no || "")))
      .filter((no) => {
        if (!no || seen.has(no)) return false;
        seen.add(no);
        return true;
      })
      .map((no) => UI.documentNumber(no, { href: prefix === "store-check" ? this.checkHref(no, this.runNo)
        : Auth.can("material.manage") ? `#/${prefix}/${encodeURIComponent(no)}`
          : Auth.can("track.view") ? TrackView.href(no) : "" }))
      .join(", ");
  },

  // ---------------------------------------------------------------- the one action that applies to this page

  actions(run) {
    const box = document.getElementById("mrpActions");
    if (!box) return;
    const shortBuy = run ? this.shortBuy().length : 0;
    const status = String(run?.status || "").toLowerCase();
    const released = run ? this.released() : false;
    const parts = [];
    if (this.canRun()) {
      parts.push(`<button type="button" class="btn btn-sm${run ? "" : " btn-primary"}" id="mrpRunBtn"${this.busy ? " disabled" : ""}>${run ? "" : '<i class="ti ti-refresh" aria-hidden="true"></i>'}${this.busy ? "Running…" : run ? "Run again" : "Run MRP"}</button>`);
    }
    if (this.canRelease() && run && !released && status === "done" && shortBuy) {
      parts.push(`<button type="button" class="btn btn-sm btn-next rec-main-action" id="mrpReleaseBtn"${this.busy ? " disabled" : ""}>Release ${plural(run.buying?.lines || shortBuy, "part")} to buy</button>`);
    }
    box.innerHTML = parts.join("");
    const runBtn = document.getElementById("mrpRunBtn");
    if (runBtn) runBtn.addEventListener("click", () => this.chooseRun(runBtn));
    const releaseBtn = document.getElementById("mrpReleaseBtn");
    if (releaseBtn) releaseBtn.addEventListener("click", () => this.confirmRelease());
  },

  async chooseRun(opener) {
    if (this.busy || this.confirming || document.querySelector(".suite-confirm[open]")) return;
    const dialog = document.createElement("dialog");
    dialog.className = "suite-confirm";
    dialog.id = "mrpRunDialog";
    dialog.setAttribute("aria-labelledby", "mrpRunTitle");
    dialog.innerHTML = `<form class="suite-confirm-body">
      <h2 id="mrpRunTitle">Run MRP</h2>
      <div data-run-options role="group" aria-label="What to plan">${UI.loadingState(2, "Loading open orders…")}</div>
      <p data-run-error class="field-error" role="alert" hidden></p>
      <div class="btn-row suite-confirm-actions">
        <button class="btn" type="button" autofocus>Cancel</button>
        <button class="btn btn-primary" type="submit" disabled>Run MRP</button>
      </div>
    </form>`;
    const form = dialog.querySelector("form");
    const [cancel, submit] = form.querySelectorAll("button");
    const options = form.querySelector("[data-run-options]");
    const error = form.querySelector("[data-run-error]");
    const showError = (message) => { error.textContent = message; error.hidden = false; };
    let running = false;
    cancel.onclick = () => dialog.close();
    dialog.addEventListener("cancel", (event) => { if (running) event.preventDefault(); });
    dialog.addEventListener("close", () => {
      UI.moveToasts(dialog);
      dialog.remove();
      if (opener.isConnected) opener.focus({ preventScroll: true });
    });
    (opener.closest(".page-header, .rec-page") || document.body).append(dialog);
    dialog.showModal();
    let choices;
    try {
      choices = await API.getJSON("/api/mrp/run-options");
    } catch (failure) {
      if (!dialog.open || !dialog.isConnected) return;
      options.innerHTML = "";
      const message = OpsKit.errorText(failure, "Open orders could not load. Try again.");
      showError(message);
      UI.toast(message, "error");
      return;
    }
    if (!dialog.open || !dialog.isConnected) return;
    if (!choices.orders.length) {
      options.innerHTML = "";
      showError("There are no open production orders you can plan. Load the orders first.");
      if (Auth.can("demand.import")) {
        options.innerHTML = '<a href="#/demand?tab=load">Open Demand Imports</a>';
      }
      return;
    }
    const placeNames = new Map(choices.locations.map((place) => [place.code, place.name]));
    const planned = choices.locations.filter((place) => place.open_orders > 0);
    const everywhere = `${plural(planned.length, "place")} · ${plural(choices.orders.length, "open order")}. Each place is netted on its own stock and supply.`;
    options.innerHTML = `<label class="field">Plan by<select name="scope">
      <option value="all" selected>All places</option><option value="location">Place</option><option value="plan">Production order</option></select></label>
      <p class="cell-muted" data-run-all>${this.esc(everywhere)}</p>
      <label class="field" data-run-place hidden>Place<select name="location" required disabled>
        <option value="">Choose a place</option>${choices.locations.map((place) => `<option value="${this.esc(place.code)}"
          ${place.code === choices.default_location ? "selected" : ""}>${this.esc(place.name)} · ${plural(place.open_orders, "open order")}</option>`).join("")}
      </select></label>
      <label class="field" data-run-order hidden>Production order<select name="plan" required disabled>
        <option value="">Choose a production order</option>${choices.orders.map((order) => `<option value="${this.esc(order.order_no)}">
          ${this.esc(order.order_no)} · ${this.esc(order.product_code)} · ${this.esc(placeNames.get(order.location_code))} · ${UI.date(order.need_by)}</option>`).join("")}
      </select></label>`;
    const { scope, location, plan } = form.elements;
    const allNote = form.querySelector("[data-run-all]");
    form.addEventListener("change", () => {
      for (const [select, active] of [[location, scope.value === "location"], [plan, scope.value === "plan"]]) {
        select.disabled = !active;
        select.parentElement.hidden = !active;
      }
      allNote.hidden = scope.value !== "all";
      error.hidden = true;
    });
    submit.disabled = false;
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (running) return;
      const key = scope.value;
      const chosen = key === "all" ? null : form.elements.namedItem(key);
      running = true;
      cancel.disabled = submit.disabled = scope.disabled = true;
      if (chosen) chosen.disabled = true;
      submit.textContent = "Running…";
      error.hidden = true;
      const result = await this.runMrp(chosen ? { [key]: chosen.value } : {}); // an empty body sweeps every place
      running = false;
      if (!dialog.isConnected) return;
      if (result.ok) {
        dialog.close();
        await this.showNewRun(result.data);
      } else {
        submit.textContent = "Run MRP";
        cancel.disabled = submit.disabled = scope.disabled = false;
        if (chosen) chosen.disabled = false;
        showError(result.message);
        UI.toast(result.message, "error");
      }
    };
  },

  async runMrp(selection) {
    this.busy = true;
    try {
      const res = await API.postJSON("/api/mrp/run", selection);
      return res.ok ? res : { ok: false, message: OpsKit.errorText(res.data, "MRP did not run.") };
    } catch {
      return { ok: false, message: "The screen could not reach the server. Try again." };
    } finally {
      this.busy = false;
    }
  },

  async showNewRun(run) {
    // one place planned reads as that run; several places, a failure or items at a reorder point show the sweep
    if (run?.sweep && (!run.no || run.sweep.reorder_points?.length)) this.pendingSweep = this.sweepNote(run.sweep);
    const lines = Array.isArray(run?.lines) ? run.lines : [];
    const short = lines.filter((line) => String(line.make_or_buy || "").toLowerCase() !== "make" && this.num(line.net) > 0).length;
    const made = lines.filter((line) => String(line.make_or_buy || "").toLowerCase() === "make" && this.num(line.net) > 0).length;
    const no = run?.no;
    this.pendingNote = no && run.release_guard?.status !== "held"
      ? `${this.esc(no)} run: ${plural(lines.length, "item")}, ${plural(short, "buy item")} short${made ? `, ${plural(made, "planned production order")}` : ""}.`
      : "";
    const container = document.getElementById("appContent");
    if (no) {
      const target = `#/mrp/${encodeURIComponent(no)}`;
      if (run.status === "released") {
        this.releaseToast(no, run);
      } else if (run.release_guard?.status === "held") {
        UI.toast(`${no} · ${run.release_guard.reason}`, "info", target);
      } else {
        UI.toast(`${no} completed · ${plural(short, "short buy item")} · Planning reviews net requirements`, "success", target);
      }
      if (container && window.location.hash === target) await this.renderRun(container, no);
      else window.location.hash = target; // the list leads to the run it just made
    } else if (container) {
      if (run?.sweep) UI.toast(`MRP ran for ${plural(run.sweep.planned, "place")}`, run.sweep.failed ? "info" : "success");
      await this.renderList(container);
    }
  },

  /** What a sweep over every place did, place by place, and the items at their reorder point (shown, not requested). */
  sweepNote(sweep) {
    const places = (sweep.places || []).map((place) => {
      const name = this.esc(place.location_name || place.location);
      if (place.outcome !== "planned") return `<li><strong>${name}</strong>: not planned. ${this.esc(place.detail || "")}</li>`;
      const run = `<a href="#/mrp/${encodeURIComponent(place.no)}">${this.esc(place.no)}</a>`;
      const made = place.make ? `, ${plural(place.make, "planned production order")}` : "";
      const held = place.release_guard?.status === "held" ? ` Held: ${this.esc(place.release_guard.reason)}` : "";
      const released = place.status === "released" ? " Released to the store check." : "";
      return `<li><strong>${name}</strong>: ${run}, ${plural(place.lines, "item")}, ${plural(place.short, "buy item")} short${made}.${released}${held}</li>`;
    });
    const reorder = sweep.reorder_points || [];
    const restock = reorder.length
      ? `<p>${plural(reorder.length, "item")} at or below the reorder point: ${reorder.slice(0, 8).map((row) =>
        `${this.esc(row.item_name)} at ${this.esc(row.location_name)} (${this.esc(row.free)} ${this.esc(row.uom || "")} free, point ${this.esc(row.reorder_point)})`).join("; ")}${reorder.length > 8 ? "; …" : ""}.</p>
        <p class="cell-muted">${this.esc(sweep.reorder_note)}</p>`
      : "";
    const title = `MRP ran for ${plural(sweep.planned, "place")}${sweep.failed ? `; ${plural(sweep.failed, "place")} not planned` : ""}`;
    return UI.callout(sweep.failed ? "warning" : "success", title, `<ul>${places.join("")}</ul>${restock}`);
  },

  note(html) {
    const box = document.getElementById("mrpNote");
    if (box) box.innerHTML = html ? `<div class="callout callout-success" role="status"><i class="ti ti-circle-check" aria-hidden="true"></i><div>${html}</div></div>` : "";
  },

  /** A refusal in words, under the header where the button was pressed. */
  fail(text) {
    const box = document.getElementById("mrpNote");
    if (box) box.innerHTML = `<div role="alert">${UI.callout("danger", "That did not work", `<p>${this.esc(text)}</p>`)}</div>`;
  },

  async askRelease(run) {
    if (this.busy || this.confirming || document.querySelector(".suite-confirm[open]")) return false;
    this.confirming = true;
    try {
      const shortages = run.lines.filter((line) => this.makeBuy(line) === "buy" && this.num(line.net) > 0);
      const pending = UI.confirmAction({
        title: `Release the buy items from ${run.no} to the store check?`,
        message: "Short buy items become material request lines. The storekeeper must confirm before stock is set aside or bought.",
        confirmLabel: `Yes, release ${plural(shortages.length, "buy item")}`,
      });
      // Keep the demo walk's button hooks on the shared dialog.
      const dialog = document.querySelector(".suite-confirm[open]");
      dialog?.querySelector(".suite-confirm-actions .btn-primary")?.setAttribute("id", "mrpReleaseGo");
      dialog?.querySelector(".suite-confirm-actions [autofocus]")?.setAttribute("id", "mrpReleaseCancel");
      return await pending;
    } finally {
      this.confirming = false;
    }
  },

  async confirmRelease() {
    const run = this.run;
    if (run && await this.askRelease(run) && this.run === run) await this.release();
  },

  async release() {
    if (this.busy || !this.run) return;
    const no = this.run.no;
    const main = document.getElementById("mrpMain");
    this.busy = true;
    this.actions(this.run);
    const res = await this.releaseRun(no);
    if (!res.ok) {
      const message = OpsKit.errorText(res.data, "The run was not released.");
      UI.toast(message, "error");
      if (main?.isConnected) {
        this.fail(message);
        this.actions(this.run);
      }
      return;
    }
    const data = res.data || {};
    this.releaseToast(no, data);
    if (!main?.isConnected) return;
    this.releaseResult = {
      no,
      material_requests: data.material_requests || [],
      checks: data.checks || [],
      make: data.make || [],
      carried: data.carried || {},
    };
    const container = document.getElementById("appContent");
    if (container) await this.renderRun(container, no, "made"); // show what it made, not the work it replaced
    if (this.runNo !== no) return;
    const requests = this.releaseLinks(this.releaseResult.material_requests, "material-requests");
    const checks = this.releaseLinks(this.releaseResult.checks, "store-check");
    this.note(`${UI.documentNumber(no)} released.${requests ? ` ${requests}.` : ""}${checks ? ` Stores to confirm ${checks}.` : ""}`);
    this.focusRelease();
  },

  async releaseRun(no) {
    this.busy = true;
    try {
      return await API.postJSON(`/api/mrp/runs/${encodeURIComponent(no)}/release`, {});
    } catch {
      return { ok: false, data: { detail: "Could not reach the server. Try again." } };
    } finally {
      this.busy = false;
    }
  },

  releaseToast(no, data) {
    const checks = data.store_checks || (data.checks || []).map((check) => ({ no: check }));
    const created = checks.map((check) => `${check.no} with ${check.owner || "Stores"}`).join(", ");
    const message = created ? `${no} released — ${plural(checks.length, "store check")} created · ${created}`
      : `${no} released — see the release results`;
    const runHref = `#/mrp/${encodeURIComponent(no)}`;
    const href = checks.length === 1 ? this.checkHref(checks[0].no, no)
      : checks.length ? `${runHref}?check=${encodeURIComponent(checks[0].no)}` : runHref;
    UI.toast(message, "success", href);
  },
};
