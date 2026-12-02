/**
 * MRP runs (#/mrp) and run detail (#/mrp/{no}), including materials, release, progress and calculation details.
 * Quantities come from /api/mrp and stay strings.
 *
 * Kit: .page-header/.page-actions, UI.tabs, UI.card, UI.kpi, UI.pill, UI.insight, UI.stageStrip, UI.facts,
 * UI.emptyState/UI.loadingState/UI.errorState, .table-wrap > table.data-table, .doc-no, .cell-muted and planStageName.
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
  filter: "all",
  query: "",
  listFilter: "all",
  releaseResult: null,
  tab: "short",
  pendingNote: null,
  releaseTime: new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }),

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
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

  makeBuyPill(line) {
    const make = this.makeBuy(line) === "make";
    const label = make ? "Make" : "Buy";
    const hint = make ? "Made in-house from its bill of materials. Shortages become planned production orders."
      : "Purchased from suppliers. Shortages go to Stores first, then Purchasing for anything still short.";
    return `<span title="${hint}" aria-label="${label}. ${hint}" role="img" tabindex="0">${UI.pill(label, make ? "info" : "draft", { dot: false })}</span>`;
  },

  makeBuySummary(run) {
    const lines = run.lines || [];
    const make = lines.filter((line) => this.makeBuy(line) === "make").length;
    return `<p class="cell-muted u-mt-2 u-mb-0">${plural(lines.length, "item")} · ${make} make → planned production orders · ${lines.length - make} buy → store check, then purchasing</p>`;
  },

  statusOf(run) {
    const key = String(run?.status || "done").toLowerCase();
    return this.STATUS[key] || { label: key || "Done", tone: "draft" };
  },

  rule() {
    return (this.run?.parameters || {}).rule || "";
  },

  nettingRule() {
    return "Net need = max(0, gross + safety − usable on hand − eligible incoming supply). Net need is never below zero.";
  },

  released() {
    const status = String(this.run?.status || "").toLowerCase();
    return status === "released" || !!this.run?.released_at;
  },

  canRun() {
    return typeof Auth !== "undefined" && Auth.can("mrp.run");
  },

  canRelease() {
    return typeof Auth !== "undefined" && Auth.can("mrp.release");
  },

  shortBuy() {
    return this.lines().filter((line) => this.makeBuy(line) === "buy" && this.num(line.net) > 0);
  },

  plannedMake() {
    return this.lines().filter((line) => this.makeBuy(line) === "make" && this.num(line.net) > 0);
  },

  render(container, params) {
    if (params?.id) return this.renderRun(container, this.runId(params), params.tab === "all" ? "all" : null, params.check);
    return this.renderList(container, Router.context?.tab?.key === "requirements" || params?.view === "requirements");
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

  async renderList(container, showRequirements = false) {
    this.run = null;
    this.runNo = null;
    this.chain = null;
    this.releaseResult = null;
    this.busy = false;
    this.confirming = false;
    this.listFilter = "all";
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>MRP</h1>
        </div>
        <div class="page-actions" id="mrpActions"></div>
      </div>
      <div id="mrpNote"></div>
      <div id="mrpListViews"></div><div id="tableWrap">${UI.skeletonRows(4, "Loading MRP runs")}</div>
      <div data-mrp-preview></div>`;
    this.actions(null);
    if (this.pendingNote) {
      this.note(this.pendingNote);
      this.pendingNote = null;
    }
    this.runsError = null;
    try {
      this.runs = await API.getJSON("/api/mrp/runs");
    } catch (error) {
      this.runs = null;
      this.runsError = error;
    }
    if (!document.getElementById("tableWrap")) return; // the person has already gone to another page
    this.drawList();
    if (showRequirements && this.runs?.length) {
      const run = this.runs[0];
      this.previewRun(run);
    }
  },

  drawList() {
    const wrap = document.getElementById("tableWrap");
    const filters = document.getElementById("mrpListViews");
    if (!wrap) return;
    if (this.runs === null) {
      const error = this.runsError;
      wrap.innerHTML = error?.status === 403 ? UI.noAccess({ what: "MRP runs", error })
        : UI.errorState({ title: "MRP runs could not load", text: error?.detail || "Reload to try again." });
      return;
    }
    const rows = Array.isArray(this.runs) ? this.runs : [];
    const views = [
      { key: "all", label: "All", test: () => true },
      { key: "current", label: "Current runs", test: (run) => String(run.status || "").toLowerCase() !== "superseded" },
      { key: "released", label: "Released", test: (run) => this.isReleased(run) },
    ];
    const draw = () => {
      const shown = rows.filter(views.find((view) => view.key === this.listFilter).test);
      wrap.innerHTML = UI.dataTable({
        label: "MRP runs", open: true, empty: rows.length ? "No matching runs" : "No MRP runs",
        emptyActions: rows.length ? "" : '<a class="btn btn-sm" href="#/plan-tracker">View plan lines</a>',
        columns: [
          { key: "run", label: "Run" }, { key: "when", label: "Date" }, { key: "by", label: "Run by" },
          { key: "lines", label: "Lines", numeric: true }, { key: "short", label: "Short", numeric: true },
          { key: "make", label: "Make", numeric: true }, { key: "status", label: "Status" },
          { key: "actions", label: "", sort: false },
        ],
        rows: shown.map((run) => {
          const status = this.statusOf(run);
          return {
            key: run.no, values: { ...run, run: run.no, when: run.run_at, status: status.label },
            cells: {
              run: UI.recordButton(run.no), when: this.when(run.run_at), by: UI.tableText(run.by || "—"),
              lines: this.esc(run.lines), short: this.esc(run.short), make: this.esc(run.make ?? "—"),
              status: UI.statusChip(status.label, status.tone),
              actions: '<button class="btn btn-sm" type="button" data-row-open>Net requirements</button>',
            },
          };
        }),
      });
      UI.bindTable(wrap, { onOpen: (key, opener) => this.previewRun(shown.find((run) => run.no === key), opener) });
    };
    if (rows.length) {
      filters.innerHTML = UI.filterChips({ label: "Run status", items: views.map((view) => ({
        ...view, count: rows.filter(view.test).length, active: view.key === this.listFilter,
      })) });
      UI.bindFilterChips(filters, (key) => { this.listFilter = key; draw(); });
    }
    draw();
  },

  async previewRun(run, opener) {
    const status = this.statusOf(run);
    const panel = UI.openPreview(document.querySelector("[data-mrp-preview]"), {
      id: "mrp-preview", title: "Net requirements", number: run.no,
      href: "#/mrp/" + encodeURIComponent(run.no) + "?tab=all",
      status: UI.statusChip(status.label, status.tone),
      facets: [["Run by", this.esc(run.by || "—")], ["Date", this.when(run.run_at)],
        ["Released", UI.date(run.released_at)]],
      owner: run.by, nextStep: this.isReleased(run) ? "Store check" : "Review requirements",
      items: '<div data-mrp-net>' + UI.skeletonRows(4, "Net requirements") + '</div>',
      activity: this.runActivity(run),
    }, { opener });
    let body = panel.querySelector("[data-mrp-net]");
    try {
      const detail = await API.getJSON("/api/mrp/runs/" + encodeURIComponent(run.no));
      if (!panel.isConnected) return;
      const canRelease = this.canRelease() && !this.isReleased(detail) && detail.status === "done" &&
        (detail.lines || []).some((line) => this.makeBuy(line) === "buy" && this.num(line.net) > 0);
      UI.refreshPanel(panel, {
        id: "mrp-preview", title: "Net requirements", number: detail.no,
        href: "#/mrp/" + encodeURIComponent(detail.no) + "?tab=all",
        status: UI.statusChip(this.statusOf(detail).label, this.statusOf(detail).tone),
        owner: detail.by || run.by, nextStep: canRelease ? "Release shortages" : this.isReleased(detail) ? "Store check" : "Review requirements",
        facets: [["Run date", UI.date(detail.run_at)], ["Released", UI.date(detail.released_at)]],
        items: this.makeBuySummary(detail) + this.releaseStatus(detail) + '<div data-mrp-net></div><div data-mrp-line-detail></div>',
        insight: this.netInsight(detail), activity: this.runActivity(detail),
        footer: canRelease ? `<button type="button" class="btn${detail.trigger_mode === "automatic" ? "" : " btn-primary"}" data-release-mrp>Release shortages</button>` : "",
      });
      body = panel.querySelector("[data-mrp-net]");
      panel.querySelector("[data-release-mrp]")?.addEventListener("click", async (event) => {
        const button = event.currentTarget;
        if (!await this.askRelease(detail) || !button.isConnected) return;
        button.disabled = true;
        const result = await this.releaseRun(detail.no);
        if (!result.ok) {
          button.disabled = false;
          UI.toast(result.data.detail || "The run could not be released.", "error");
          return;
        }
        this.releaseToast(detail.no, result.data);
        if (!panel.isConnected) return;
        UI.moveToasts(panel);
        panel.querySelector("[data-close-panel]").click();
        await this.refreshRuns();
      });
      body.innerHTML = UI.dataTable({
        label: "Net requirements", empty: "No net requirements", open: true,
        columns: [
          { key: "item", label: "Item" }, { key: "kind", label: "Make or buy" }, { key: "need", label: "Need by" },
          { key: "gross", label: "Gross", numeric: true }, { key: "net", label: "Net", numeric: true },
          { key: "planned", label: "Planned", numeric: true },
        ],
        rows: (detail.lines || []).map((line, index) => ({
          key: index, values: { ...line, item: line.item_name, kind: this.makeBuy(line), need: line.need_date, planned: line.planned_qty ?? line.net },
          cells: {
            item: UI.recordButton(line.item_name || line.item_code, line.item_code),
            kind: this.makeBuyPill(line), need: UI.date(line.need_date),
            gross: this.esc(formatQty(line.gross)), net: this.esc(formatQty(line.net)),
            planned: Master.qty(line.planned_qty ?? line.net, line.uom),
          },
        })),
      });
      UI.bindTable(body, { onOpen: (key) => this.showLine(panel.querySelector("[data-mrp-line-detail]"), detail.lines[Number(key)]) });
    } catch (error) {
      if (panel.open) body.innerHTML = error?.status === 403 ? UI.noAccess({ what: "MRP run", error })
        : UI.errorState({ title: "Net requirements could not load", text: error?.detail });
    }
  },

  async refreshRuns() {
    const host = document.querySelector("[data-mrp-preview]");
    try {
      const runs = await API.getJSON("/api/mrp/runs");
      if (host?.isConnected) { this.runs = runs; this.drawList(); }
    } catch {
      if (host?.isConnected) UI.toast("Release saved. Reload to see the current run status.", "info");
    }
  },

  runActivity(run) {
    return [{ title: "MRP run completed", date: run.run_at, detail: run.by },
      ...(run.released_at ? [{ title: "Released to Stores", date: run.released_at, detail: run.released_by?.name }] : []),
      ...(run.status === "superseded" ? [{ title: "Superseded by a later run" }] : [])];
  },

  showLine(host, line) {
    if (!host || !line) return;
    const orders = new Map((this.run?.parameters?.orders || []).map((order) => [order.order_no, order]));
    const demand = (line.pegs || []).filter((peg) => peg.demand_ref);
    const sources = demand.length ? demand.map((peg) => {
      const order = orders.get(peg.demand_ref);
      return `<li>${UI.documentNumber(peg.demand_ref)} · ${this.esc(UI.quantity(peg.qty, line.uom))}
        ${order?.need_by ? UI.tableText(`Need by ${UI.date(order.need_by)}`, "cell-muted") : ""}</li>`;
    }).join("") : line.pegged_order_no ? `<li>${UI.documentNumber(line.pegged_order_no)}</li>` : "";
    const facts = UI.statStrip([
      { label: "Net need", value: UI.quantity(line.net, line.uom) },
      { label: "Planned", value: UI.quantity(line.planned_qty ?? line.net, line.uom) },
    ], "Planned requirement") + UI.facts([
      ["Asked", this.esc(UI.quantity(line.gross, line.uom))], ["In stock", this.esc(UI.quantity(line.on_hand, line.uom))],
      ["On order", this.esc(UI.quantity(line.incoming, line.uom))], ["Safety stock", this.esc(UI.quantity(line.safety, line.uom))],
      ["Source order", line.pegged_order_no ? UI.documentNumber(line.pegged_order_no) : "—"],
      ["Need by", UI.date(line.need_date)], ["Order by", UI.date(line.order_by)], ["Lead time", plural(line.lead_days || 0, "day")],
    ]);
    UI.openPreview(host, {
      id: "mrp-requirement", title: line.item_name || "Material", number: line.item_code,
      itemsLabel: "Where the need comes from", items: sources ? `<ul class="u-plain-list">${sources}</ul>` : UI.recordEmpty("No data yet"),
      body: facts, insight: UI.insight({ summary: `The MRP run found a net need of ${UI.quantity(line.net, line.uom)} from a gross need of ${UI.quantity(line.gross, line.uom)}.` }),
    }, { opener: document.activeElement });
  },

  isReleased(run) {
    return String(run?.status || "").toLowerCase() === "released" || !!run?.released_at;
  },

  // ---------------------------------------------------------------- #/mrp/{no}: the one run

  /** The tab a run opens on: what was made once it is released, every material once a later run replaced it. */
  firstTab(run) {
    if (this.released()) return "made";
    if (String(run?.status || "").toLowerCase() === "superseded") return "all";
    return "short";
  },

  async renderRun(container, no, tab = null, check = null) {
    if (!document.querySelector('link[href="/css/record-progress.css"]')) {
      const stylesheet = document.createElement("link");
      stylesheet.rel = "stylesheet";
      stylesheet.href = "/css/record-progress.css";
      document.head.append(stylesheet);
    }
    this.runNo = no;
    this.run = null;
    this.chain = null;
    if (this.releaseResult?.no !== no) this.releaseResult = null; // keep the answer while redrawing a release
    this.filter = "all";
    this.query = "";
    this.busy = false;
    this.confirming = false;
    this.tab = tab === "made" ? null : tab;
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          ${Master.recordBack("#/mrp", "MRP")}
          <div id="mrpMeta"><h1>MRP run</h1></div>
        </div>
        <div class="page-actions" id="mrpActions"></div>
      </div>
      <div id="mrpNote"></div>
      <div id="mrpConfirm"></div>
      <div class="record-progress-layout">
        <div class="doc-main" id="mrpMain">${UI.loadingState(5, "Loading the MRP run…")}</div>
        <div id="mrpPlan"></div>
        <div class="record-progress-layout" id="mrpAside"></div>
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
          text: (failure && failure.detail) || "It may not exist. Reload the page to try again.",
        })}</div></div>`;
      return;
    }
    this.run = { ...detail, by: detail.by || "the system" };
    if (!this.tab) this.tab = this.firstTab(this.run);
    this.actions(this.run);
    this.draw();
    this.loadChain();
    if (check && this.run.checks?.includes(check)) this.focusRelease(check);
  },

  async loadChain() {
    const box = document.getElementById("mrpPlan");
    const no = this.runNo;
    if (!box || !no) return;
    let chain;
    try {
      chain = await API.getJSON(`/api/trace/chain/mrp/${encodeURIComponent(no)}?soft=1`);
    } catch {
      chain = { rows: [] };
    }
    if (!box.isConnected || this.runNo !== no) return;
    this.chain = chain;
    this.drawStrip();
  },

  // The facts line under the title: status, when, by whom, the rule that made the figures and the release date.
  meta(run) {
    const box = document.getElementById("mrpMeta");
    if (!box || !run) return;
    const status = this.statusOf(run);
    const rule = (run.parameters || {}).rule || this.rule();
    const needsRelease = this.canRelease() && status.label === "Done" && this.shortBuy().length;
    const pending = (run.store_checks || []).some((check) => this.checkPending(check));
    box.innerHTML = UI.objectHeader({
      title: "MRP run", number: run.no, status: UI.statusChip(status.label, status.tone),
      facets: [["Owner", this.esc(run.by || "—")], ["Next step", needsRelease ? "Release shortages" :
        pending ? "Stock check" : "—"], ["Run date", UI.date(run.run_at)],
        ["Released", run.released_at ? UI.date(run.released_at) : ""],
        ["Planning trigger", ({ automatic: "Automatic", manual: "Manual" })[run.trigger_mode] || ""],
        ["Rule", rule ? this.esc(UI.ruleWords(rule)) : ""]],
    }) + this.releaseStatus(run) + (run.lines ? this.makeBuySummary(run) : "");
  },

  // The plan's stages stay visible below either tab.
  drawStrip() {
    const box = document.getElementById("mrpPlan");
    if (!box || !this.run) return;
    const rows = (this.chain && this.chain.rows) || [];
    if (!rows.length) {
      box.innerHTML = "";
      return;
    }
    const stages = rows.map((row) => ({
      name: planStageName(row.kind) || row.label,
      state: row.kind === this.chain.stage && row.status !== "blocked" ? "current" : row.status,
      current: row.kind === this.chain.stage,
      href: PlanTrackerView.stageLink(row),
    }));
    // the record numbers sit under the strip, each one whole: a document number is never cut by a strip's width
    const records = [...new Set(rows.filter((row) => row.no && row.kind !== "erp").map((row) => row.no))]
      .map((no) => {
        const row = rows.find((r) => r.no === no);
        return UI.documentNumber(no, { href: PlanTrackerView.stageLink(row) });
      })
      .join(" · ");
    const step = rows.findIndex((row) => row.kind === this.chain.stage) + 1;
    box.innerHTML = UI.card({
      title: "Plan progress",
      sub: `${UI.documentNumber(this.chain.plan_no)} · ${step ? `Stage ${step} of ${rows.length}` : "Complete"}`,
      cls: "record-progress-steps",
      body: `${UI.stageStrip({ stages, bare: true, label: `Stages of MRP run ${this.run.no}`, note: this.stripNote() })}
        ${records ? `<p class="cell-muted u-mt-2 u-mb-0">Records: ${records}</p>` : ""}`,
    });
  },

  stripNote() {
    const current = this.chain.rows.find((row) => row.kind === this.chain.stage);
    if (!current) return "Plan to RFQ complete";
    return `${this.esc(current.label)}${current.who ? ` · waiting for ${this.esc(current.who)}` : ""}`;
  },

  // The four figures are the run's summary, not a tab: they read with its status. No quantity is added up in the browser.
  summary() {
    const box = document.getElementById("mrpSummary");
    if (!box) return;
    const lines = this.lines();
    const buy = lines.filter((line) => this.makeBuy(line) === "buy");
    const short = this.shortBuy();
    const plannedOrders = this.plannedMake().length;
    box.innerHTML = UI.kpiRow([
      { label: "Items", value: lines.length }, { label: "Make", value: plannedOrders, sub: "planned" },
      { label: "Buy", value: buy.length, sub: "to buy" },
      { label: "Short", value: short.length, tone: short.length ? "warning" : "success" },
    ], "MRP results");
  },

  draw() {
    const box = document.getElementById("mrpMain");
    if (!box || !this.run) return;
    const short = this.shortBuy().length;
    box.innerHTML = `
      <div id="mrpSummary"></div>
      ${UI.tabs("mrpTabs", [
        { key: "short", label: "To buy and make", count: short + this.plannedMake().length, hot: short > 0, html: this.shortTab() },
        { key: "all", label: "All", count: this.lines().length, html: this.allTab() },
      ], this.tab)}
      <div data-mrp-line-detail></div>
      ${this.netInsight(this.run)}
      ${this.released() ? this.madeTab() : ""}`;
    document.getElementById("mrpAside").innerHTML =
      UI.card({ title: "Activity", cls: "record-progress-timeline", body: UI.timeline(this.runActivity(this.run)) }) +
      `<details class="card record-progress-details" open><summary class="card-head">Calculation details</summary>
        <div class="card-body record-progress-cards">${this.howTab()}</div>
      </details>`;
    this.summary();
    this.meta(this.run);
    this.wireTable();
    if (this.pendingNote) {
      this.note(this.pendingNote);
      this.pendingNote = null;
    }
  },

  // ---------------------------------------------------------------- 1. shortages, the job the planner came for

  shortTab() {
    const lines = this.lines();
    if (!lines.length) {
      return UI.card({ title: "What Is Short", body: UI.emptyState({
        title: "This run has no lines", text: "The run found no confirmed order to explode.", compact: true,
      }) });
    }
    const short = this.shortBuy();
    const make = this.plannedMake();
    const rows = [...short, ...make].sort((a, b) =>
      String(a.need_date || "").localeCompare(String(b.need_date || ""))
      || this.num(a.level) - this.num(b.level)
      || String(a.item_code).localeCompare(String(b.item_code)));
    const body = rows.length
      ? `<div class="table-wrap"><table class="data-table">
          <thead><tr>${this.heads()}<th scope="col">What happens next</th></tr></thead>
          <tbody>${rows.map((line) => this.lineRow(line, true)).join("")}</tbody>
        </table></div>`
      : UI.emptyState({
        title: "Nothing is short in this run",
        text: "Usable stock and supply arriving in time cover every buy line.",
        compact: true,
      });
    return UI.card({
      title: "What Is Short, and What to Do",
      sub: `${plural(short.length, "buy item")} short${make.length ? ` · ${plural(make.length, "planned production order")} ${make.length === 1 ? "stays" : "stay"} planned` : ""}, earliest need-by first.`,
      body,
    });
  },

  /** The netting columns, figures right-aligned, shared by the two tables. */
  heads() {
    return ["Item", "Need by", "#Gross need", "#In stock", "#On order", "#Safety stock", "#Net need", "#Planned order", "Order by"]
      .map((h) => (h.startsWith("#") ? `<th scope="col" class="num">${h.slice(1)}</th>` : `<th scope="col">${h}</th>`)).join("");
  },

  /** One netting row. The material-request link goes to the material requests screen, not to a purchase requisition. */
  lineRow(line, withWhere) {
    const make = this.makeBuy(line) === "make";
    const net = this.num(line.net);
    const planned = line.planned_qty ?? line.net;
    const indent = Math.max(0, Math.min(3, this.num(line.level))) * 14;
    const pegged = line.pegged_parent
      ? `for ${this.esc(line.pegged_parent)}${line.pegged_order_no ? ` · ${UI.documentNumber(line.pegged_order_no)}` : ""}`
      : `${line.pegged_order_no ? `for ${UI.documentNumber(line.pegged_order_no)}` : "the plan"}`;
    const made = line.request_no
      ? `<div class="cell-muted">${this.releaseLinks([line.request_no], "material-requests")}${line.check_no ? " · " + this.releaseLinks([line.check_no], "store-check") : ""}</div>`
      : this.released() && !make ? `<div class="cell-muted">released to the store check</div>` : "";
    const next = make
      ? "Planned production order"
      : this.released()
        ? (line.request_no ? "With the store" : "Released to the store check")
        : "Release to the store check";
    return `<tr data-mrp-line="${this.lines().indexOf(line)}">
      <td><div style="padding-left:${indent}px;">${UI.recordButton(line.item_name || "Material", line.item_code)}
        ${this.makeBuyPill(line)}</div>
        <div class="cell-muted">${pegged}</div></td>
      <td class="nowrap">${UI.date(line.need_date)}</td>
      <td class="num">${this.esc(formatQty(line.gross, line.uom))}</td>
      <td class="num">${this.esc(formatQty(line.on_hand, line.uom))}</td>
      <td class="num">${this.esc(formatQty(line.incoming, line.uom))}</td>
      <td class="num">${this.esc(formatQty(line.safety, line.uom))}</td>
      <td class="num">${net > 0 ? `<strong>${this.esc(formatQty(line.net, line.uom))}</strong>` : `<span class="cell-muted">${this.esc(formatQty(line.net, line.uom))}</span>`}</td>
      <td class="num">${this.esc(UI.quantity(planned, line.uom))}${made}
        ${line.request_no ? UI.statusChip("Requested", "info") : net === 0 ? UI.statusChip("Covered", "done") : ""}</td>
      <td class="nowrap">${UI.date(line.order_by)}${line.lead_days ? `<div class="cell-muted">${plural(line.lead_days, "day")} lead</div>` : ""}</td>
      ${withWhere ? `<td>${next}</td>` : ""}
    </tr>`;
  },

  netInsight(run) {
    const lines = Array.isArray(run.lines) ? run.lines : [];
    return UI.stockInsight({ lines: lines.map((line) => ({
      item_name: line.item_name, need_qty: line.gross, short_qty: line.net, uom: line.uom,
    })), triggerLabel: run.by || "MRP", triggered_at: run.run_at, rule: run.parameters?.rule,
    reason: "Material requirements use available stock, incoming supply and safety stock." });
  },

  // ---------------------------------------------------------------- 2. every material, with its filters

  allTab() {
    const lines = this.lines();
    if (!lines.length) {
      return UI.card({ title: "All Materials", body: UI.emptyState({
        title: "This run has no lines", text: "The run found no confirmed order to explode.", compact: true,
      }) });
    }
    const make = lines.filter((line) => this.makeBuy(line) === "make").length;
    const short = this.shortBuy().length;
    const filters = [
      ["all", "All", lines.length],
      ["make", "Make", make],
      ["buy", "Buy", lines.length - make],
      ["short", "Short", short],
      ["to_buy", "To buy", lines.filter((line) => this.makeBuy(line) === "buy" && this.num(line.net) > 0 && !line.request_no).length],
      ["covered", "Covered", lines.filter((line) => this.num(line.net) === 0).length],
      ["requested", "Requested", lines.filter((line) => line.request_no).length],
    ];
    return UI.card({
      title: "All Materials",
      sub: `${this.rule() ? this.esc(UI.ruleWords(this.rule())) : ""}`,
      body: `<div class="filter-bar" role="group" aria-label="Filter the netting">
          <label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search the materials</span>
            <input id="mrpSearch" type="search" value="${this.esc(this.query)}" placeholder="Item code or name" autocomplete="off"></label>
          ${UI.filterChips({ label: "Requirements", items: filters.map(([key, label, count]) => ({
            key, label, count, active: key === this.filter,
          })) })}
        </div>
        <div id="mrpTable">${this.tableHtml()}</div>`,
    });
  },

  sortedLines() {
    return this.lines()
      .slice()
      .sort((a, b) => this.num(a.level) - this.num(b.level) || String(a.item_code).localeCompare(String(b.item_code)));
  },

  matching() {
    const needle = (this.query || "").trim().toLowerCase();
    return this.sortedLines().filter((line) => {
      const kind = this.makeBuy(line);
      if (this.filter === "make" && kind !== "make") return false;
      if (this.filter === "buy" && kind !== "buy") return false;
      if (this.filter === "short" && !(this.num(line.net) > 0)) return false;
      if (this.filter === "to_buy" && (kind !== "buy" || this.num(line.net) <= 0 || line.request_no)) return false;
      if (this.filter === "covered" && this.num(line.net) !== 0) return false;
      if (this.filter === "requested" && !line.request_no) return false;
      if (!needle) return true;
      return [line.item_code, line.item_name, line.pegged_order_no, line.pegged_parent]
        .some((value) => String(value || "").toLowerCase().includes(needle));
    });
  },

  tableHtml() {
    const lines = this.matching();
    if (!lines.length) return `<div class="empty-state">No material matches that filter.</div>`;
    return `${lines.length !== this.lines().length ? `<p class="cell-muted">${plural(lines.length, "line")} shown · ${this.lines().length} total</p>` : ""}
      <div class="table-wrap"><table class="data-table">
        <thead><tr>${this.heads()}</tr></thead>
        <tbody>${lines.map((line) => this.lineRow(line, false)).join("")}</tbody>
      </table></div>`;
  },

  table() {
    const box = document.getElementById("mrpTable");
    if (box) box.innerHTML = this.tableHtml();
  },

  wireTable() {
    const main = document.getElementById("mrpMain");
    main.onclick = (event) => {
      const row = event.target.closest("[data-mrp-line]");
      if (!row || event.target.closest("a")) return;
      this.showLine(main.querySelector("[data-mrp-line-detail]"), this.lines()[Number(row.dataset.mrpLine)]);
    };
    const search = document.getElementById("mrpSearch");
    if (search) UI.bindSearch(search, (query) => { this.query = query; this.table(); });
    UI.bindFilterChips(main, (key) => {
      this.filter = key;
      this.table();
    });
  },

  // ---------------------------------------------------------------- 3. the working behind the figures

  howTab() {
    const p = this.run?.parameters || {};
    const orders = Array.isArray(p.orders) ? p.orders : [];
    const orderRows = orders.length
      ? orders.map((order) => `<li>${UI.documentNumber(order.order_no)}${order.product_code ? ` · ${this.esc(order.product_code)}` : ""}${order.qty ? ` × ${this.esc(formatQty(order.qty))} ${this.esc(UI.unit(order.uom))}` : ""}${order.need_by ? ` · due ${UI.date(order.need_by)}` : ""}</li>`).join("")
      : `<li class="cell-muted">The run does not name the orders it used.</li>`;
    const boms = p.boms && Object.keys(p.boms).length
      ? Object.entries(p.boms).map(([item, version]) => `<li><span class="doc-no">${this.esc(item)}</span> · version ${this.esc(version)}</li>`).join("")
      : "";
    const offDays = Array.isArray(p.working_days_off) ? p.working_days_off.map(String) : [];
    const facts = [
      ["Run rule", this.rule() ? this.esc(UI.ruleWords(this.rule())) : "—"],
      ["Incoming supply rule", "D-5"],
      [UI.label("location", "Place"), this.esc(p.location || "—")],
      ["Business day", UI.date(p.today)],
      ["Receiving buffer", p.receiving_buffer_days !== undefined && p.receiving_buffer_days !== null
        ? plural(p.receiving_buffer_days, "working day") : "—"],
      ["Weekly off", offDays.length ? this.esc(offDays.join(", ")) : "—"],
      ...(p.plan ? [["Plan named", this.esc(p.plan)]] : []),
      ...(p.bom_version !== undefined && p.bom_version !== null ? [["Newest bill version", this.esc(p.bom_version)]] : []),
    ];
    return UI.card({
      title: "How This Run Was Worked Out",
      body: `<p class="cell-muted u-mt-0">${this.nettingRule()} Under D-5, acknowledged supply counts only if it is usable by the need date after allowing for the receiving buffer.</p>
        ${UI.facts(facts)}`,
    }) + UI.card({
      id: "mrpPlanUsed",
      title: "The plan it used",
      sub: `${orders.length ? plural(orders.length, "order") : "no order named"} · <span data-label="location">${UI.label("location", "Place")}</span> ${this.esc(p.location || "—")}${p.today ? ` · business day ${UI.date(p.today)}` : ""}`,
      body: `<ul class="u-list">${orderRows}</ul>
        <dl class="facts facts-stack u-mt-3">
          ${boms ? `<div><dt>Bills of material</dt><dd><ul class="u-list">${boms}</ul></dd></div>` : ""}
        </dl>`,
    });
  },

  // ---------------------------------------------------------------- 4. what the release made

  checkHref(no, runNo) {
    const check = encodeURIComponent(no);
    return Auth.can("stock.view", "material.manage") ? `#/store-check/${check}`
      : `#/mrp/${encodeURIComponent(runNo)}?check=${check}`;
  },

  namedCheck(check, runNo) {
    return UI.documentNumber(check.no, { href: this.checkHref(check.no, runNo), showType: false }) + ` with ${this.esc(check.owner || "Stores")}`;
  },

  checkPending(check) {
    return ["proposed", "confirming"].includes(check.status);
  },

  releaseStatus(run) {
    if (!this.isReleased(run)) return "";
    const by = run.released_by;
    const automatic = run.trigger_mode === "automatic" && by?.kind === "autopilot";
    const at = new Date(run.released_at);
    const when = run.released_at && !Number.isNaN(at.getTime()) ? ` at ${this.releaseTime.format(at)}` : "";
    const checks = run.store_checks || [];
    const pending = checks.filter((check) => this.checkPending(check));
    const shown = pending.length ? pending : checks;
    const next = shown.length
      ? ` — ${pending.length ? "next: " : ""}store ${shown.length === 1 ? "check" : "checks"} ${shown.map((check) => this.namedCheck(check, run.no)).join(", ")}`
      : "";
    return `<p class="callout callout-success u-mt-2"><span><strong>Released${automatic ? " automatically" : ""}${by ? ` by ${this.esc(by.name)}` : ""}${when}</strong>${next}</span></p>`;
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

  madeTab() {
    if (!this.run) return "";
    const released = this.released();
    const result = this.releaseResult?.no === this.run.no ? this.releaseResult : null;
    const requests = result ? result.material_requests || [] : this.run.material_requests || [];
    const checks = result ? result.checks || [] : this.run.checks || [];
    const owners = new Map((this.run.store_checks || []).map((check) => [check.no, check.owner]));
    const make = result && Array.isArray(result.make) && result.make.length
      ? result.make
      : this.plannedMake().map((line) => ({
        item_code: line.item_code, item_name: line.item_name, planned_qty: line.planned_qty ?? line.net,
        uom: line.uom, need_date: line.need_date, order_by: line.order_by, lead_days: line.lead_days,
      }));
    const makeRows = make.length
      ? `<div class="table-wrap"><table class="data-table">
          <thead><tr><th scope="col">Planned production item</th><th scope="col" class="num">Planned</th><th scope="col">Need by</th><th scope="col">Order by</th></tr></thead>
          <tbody>${make.map((line) => `<tr>
            <td>${this.esc(line.item_name || line.item_code)}<div class="cell-muted"><span class="doc-no">${this.esc(line.item_code)}</span></div></td>
            <td class="num">${this.esc(formatQty(line.planned_qty))} <span class="cell-muted">${this.esc(UI.unit(line.uom))}</span></td>
            <td class="nowrap">${UI.date(line.need_date)}</td>
            <td class="nowrap">${UI.date(line.order_by)}${line.lead_days ? `<div class="cell-muted">${plural(line.lead_days, "day")} lead</div>` : ""}</td>
          </tr>`).join("")}</tbody>
        </table></div>`
      : `<p class="cell-muted">This run planned no production order.</p>`;
    const carried = result?.carried && Object.keys(result.carried).length
      ? UI.callout("info", "Carried from an earlier release", `<details><summary>${plural(Object.keys(result.carried).length, "item")} still waiting with the store</summary>
        <ul class="u-list">${Object.entries(result.carried)
          .map(([item, qty]) => `<li>${this.esc(item)} · ${this.esc(formatQty(qty))}</li>`).join("")}</ul>
        <div>This release did not ask for these items again.</div></details>`)
      : "";
    const releaseDetails = released
      ? "Each short buy line became a material request line, and the store has a check to confirm before anything is set aside."
      : "The release turns short buy lines into material requests and proposes a store check. The storekeeper must confirm before anything is set aside or bought.";
    const body = released && (requests.length || checks.length)
      ? `${UI.facts([
        ["Material requests", this.releaseLinks(requests, "material-requests") || "—"],
        ["Store checks", checks.map((no) => `<span data-mrp-check="${this.esc(no)}">${this.namedCheck({ no, owner: owners.get(no) }, this.run.no)}</span>`).join(", ") || "—"],
        ["Planned production orders", `${plural(this.plannedMake().length, "make item")} ${this.plannedMake().length === 1 ? "stays" : "stay"} planned`],
      ])}${carried}<h3 class="card-title u-mt-4">What Stays Planned</h3>${makeRows}`
      : UI.emptyState({
        title: released ? "The release made no records" : "Nothing was released from this run yet",
        text: released ? "No material request or store check is recorded for this released run." : "",
        next: released ? "" : "release the short buy items on the first tab.",
        compact: released,
      });
    return UI.card({
      id: "mrpRelease",
      title: "What release made",
      sub: released ? `Released${this.run.released_at ? ` on ${this.when(this.run.released_at)}` : ""}` : "",
      body: `${body}<details class="more"><summary>What releasing does</summary><div class="cell-muted">${releaseDetails}</div></details>`,
    });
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
      parts.push(`<button type="button" class="btn ${run ? "btn-sm" : "btn-primary btn-sm"}" id="mrpRunBtn"${this.busy ? " disabled" : ""}><i class="ti ti-refresh" aria-hidden="true"></i>${this.busy ? "Running…" : run ? "Run MRP again" : "Run MRP"}</button>`);
    }
    if (this.canRelease() && run && !released && status === "done" && shortBuy) {
      parts.push(`<button type="button" class="btn${run.trigger_mode === "automatic" ? "" : " btn-primary"}" id="mrpReleaseBtn"${this.busy ? " disabled" : ""}>Release ${plural(shortBuy, "buy item")}</button>`);
    } else if (run && !released && status === "done" && shortBuy && !this.canRelease()) {
      parts.push(`<span class="cell-muted">Only a planner or an administrator may release this run.</span>`);
    } else if (run && !released && status === "done" && !shortBuy) {
      parts.push(`<span class="cell-muted">Every buy item is covered: nothing to release.</span>`);
    } else if (run && status === "superseded") {
      parts.push(`<span class="cell-muted">A later run superseded this one.</span>`);
    }
    box.innerHTML = parts.join("");
    const runBtn = document.getElementById("mrpRunBtn");
    if (runBtn) runBtn.addEventListener("click", () => this.runMrp());
    const releaseBtn = document.getElementById("mrpReleaseBtn");
    if (releaseBtn) releaseBtn.addEventListener("click", () => this.confirmRelease());
  },

  async runMrp() {
    if (this.busy || this.confirming) return;
    this.busy = true;
    this.actions(this.run);
    let res;
    try {
      res = await API.postJSON("/api/mrp/run", {});
    } catch {
      res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
    } finally {
      this.busy = false;
    }
    if (!res.ok) {
      this.fail(res.data.detail || "MRP did not run.");
      UI.toast(res.data.detail || "MRP did not run.", "error");
      this.actions(this.run);
      return;
    }
    const lines = Array.isArray(res.data?.lines) ? res.data.lines : [];
    const short = lines.filter((line) => String(line.make_or_buy || "").toLowerCase() !== "make" && this.num(line.net) > 0).length;
    const made = lines.filter((line) => String(line.make_or_buy || "").toLowerCase() === "make" && this.num(line.net) > 0).length;
    const no = res.data?.no;
    this.pendingNote = no
      ? `${this.esc(no)} run: ${plural(lines.length, "item")}, ${plural(short, "buy item")} short${made ? `, ${plural(made, "planned production order")}` : ""}.`
      : "";
    const container = document.getElementById("appContent");
    if (no) {
      const target = `#/mrp/${encodeURIComponent(no)}`;
      UI.toast(`${no} completed · ${plural(short, "short buy item")} · Review net requirements`, "success", target);
      if (container && window.location.hash === target) await this.renderRun(container, no);
      else window.location.hash = target; // the list leads to the run it just made
    } else if (container) {
      await this.renderList(container);
    }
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
      const message = res.data.detail || "The run was not released.";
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
