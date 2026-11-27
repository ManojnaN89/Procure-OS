/**
 * MRP: the list of runs (#/mrp), and one run (#/mrp/{no}) with four jobs — what is short and what to release, every
 * material, how the figures were worked out, and what the release made. One route is one job; the list is no longer
 * stacked under the run. Every figure comes from /api/mrp: quantities stay strings, and the only total added here is
 * the planned quantity per unit, which is labelled as the lines added up.
 *
 * Kit: .page-header/.page-actions, UI.tabs, UI.card, UI.kpi, UI.pill, UI.why, UI.stageStrip, UI.facts,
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

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  num(value) {
    const n = Number(value);
    return Number.isFinite(n) ? n : 0;
  },

  when(iso) {
    if (!iso) return "—";
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return String(iso);
    const day = date.toLocaleDateString(AppConfig.currencyLocale, { day: "numeric", month: "short", year: "numeric" });
    if (!/T\d\d:\d\d/.test(String(iso))) return day;
    return `${day}, ${date.toLocaleTimeString(AppConfig.currencyLocale, { hour: "2-digit", minute: "2-digit" })}`;
  },

  lines() {
    return Array.isArray(this.run?.lines) ? this.run.lines : [];
  },

  makeBuy(line) {
    return String(line.make_or_buy || "").toLowerCase() === "make" ? "make" : "buy";
  },

  statusOf(run) {
    const key = String(run?.status || "done").toLowerCase();
    return this.STATUS[key] || { label: key || "Done", tone: "draft" };
  },

  rule() {
    return (this.run?.parameters || {}).rule || "";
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

  // A quantity is summed on its digits, never as a float: a total the table shows must be exact.
  qtyScaled(value, scale) {
    const raw = String(value ?? "").replace(/,/g, "").trim();
    if (!/^-?\d+(\.\d+)?$/.test(raw)) return null;
    const negative = raw.startsWith("-");
    const [whole, fraction = ""] = (negative ? raw.slice(1) : raw).split(".");
    const padded = (fraction + "0".repeat(scale)).slice(0, scale);
    const scaled = BigInt(whole || "0") * 10n ** BigInt(scale) + BigInt(padded || "0");
    return negative ? -scaled : scaled;
  },

  qtyFromScaled(value, scale) {
    const negative = value < 0n;
    const abs = negative ? -value : value;
    const unit = 10n ** BigInt(scale);
    const whole = abs / unit;
    const fraction = (abs % unit).toString().padStart(scale, "0").replace(/0+$/, "");
    return `${negative ? "-" : ""}${whole}${fraction ? "." + fraction : ""}`;
  },

  // The planned quantity per unit: one total for each unit the run uses, so a unit is never added to another.
  plannedTotals(lines) {
    const byUnit = new Map();
    lines.forEach((line) => {
      const unit = String(line.uom ?? "").trim().toUpperCase() || "(no unit)";
      const scaled = this.qtyScaled(line.planned_qty ?? line.net ?? 0, 4);
      if (scaled === null) return;
      byUnit.set(unit, (byUnit.get(unit) || 0n) + scaled);
    });
    return [...byUnit.entries()]
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([unit, scaled]) => ({ unit, total: this.qtyFromScaled(scaled, 4) }));
  },

  render(container, params) {
    if (params && params.id) return this.renderRun(container, this.runId(params));
    return this.renderList(container);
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

  async renderList(container) {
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
          <h1>MRP runs</h1>
          <p>Each run explodes the production plan through the bills of material and nets it against usable stock and
             the orders that arrive in time. Open a run to see what is short and what its release made.</p>
        </div>
        <div class="page-actions" id="mrpActions"></div>
      </div>
      <div id="mrpNote"></div>
      <div id="tableWrap"><div class="card"><div class="card-body">${UI.loadingState(4, "Loading the MRP runs…")}</div></div></div>`;
    this.actions(null);
    if (this.pendingNote) {
      this.note(this.pendingNote);
      this.pendingNote = null;
    }
    try {
      this.runs = await API.getJSON("/api/mrp/runs");
    } catch {
      this.runs = null;
    }
    if (!document.getElementById("tableWrap")) return; // the person has already gone to another page
    this.drawList();
  },

  drawList() {
    const wrap = document.getElementById("tableWrap");
    if (!wrap) return;
    if (this.runs === null) {
      wrap.innerHTML = UI.errorState({
        title: "The MRP runs could not load",
        text: "Reload the page to try again; only a planner or an administrator may read a run.",
      });
      return;
    }
    const rows = Array.isArray(this.runs) ? this.runs : [];
    if (!rows.length) {
      wrap.innerHTML = `<div class="card"><div class="card-body">${UI.emptyState({
        title: "No MRP run yet",
        text: "Run MRP to explode the production plan through the bills of material and net it against stock.",
        next: "run MRP, then release what is short to the store check.",
        icon: "ti-sitemap",
      })}</div></div>`;
      return;
    }
    const filters = [
      ["all", "All", rows.length],
      ["current", "Not superseded", rows.filter((r) => String(r.status || "").toLowerCase() !== "superseded").length],
      ["released", "Released", rows.filter((r) => this.isReleased(r)).length],
    ];
    const shown = this.listFilter === "all" ? rows : rows.filter((r) => {
      const key = String(r.status || "").toLowerCase();
      if (this.listFilter === "released") return this.isReleased(r);
      return key !== "superseded";
    });
    const body = shown.length
      ? `<div class="table-wrap"><table class="data-table">
          <thead><tr><th scope="col">Run</th><th scope="col">When</th><th scope="col">By</th><th scope="col" class="num">Lines</th><th scope="col" class="num">Short</th>
            <th scope="col" class="num">Make</th><th scope="col">Status</th></tr></thead>
          <tbody>${shown.map((run) => {
            const status = this.statusOf(run);
            return `<tr>
              <td><a class="doc-no" href="#/mrp/${encodeURIComponent(run.no)}">${this.esc(run.no)}</a></td>
              <td class="nowrap">${this.when(run.run_at)}</td>
              <td>${this.esc(run.by || "—")}</td>
              <td class="num">${this.esc(run.lines)}</td>
              <td class="num">${this.esc(run.short)}</td>
              <td class="num">${this.esc(run.make ?? "—")}</td>
              <td>${UI.pill(status.label, status.tone)}${this.isReleased(run) ? `<div class="cell-muted">released ${formatDate(run.released_at)}</div>` : ""}</td>
            </tr>`;
          }).join("")}</tbody>
        </table></div>`
      : `<div class="card-body">${UI.emptyState({ title: "No run in this view", text: "Choose another filter above." })}</div>`;
    wrap.innerHTML = `<div class="card">
      <div class="card-head">
        <div><h2 class="card-title">Run history</h2>
          <p class="card-sub">Every run replaces the last: a new run supersedes the one before it.</p></div>
        <div class="card-actions filter-bar" role="group" aria-label="Filter the runs">
          ${filters.map(([key, label, n]) => `<button type="button" class="chip${this.listFilter === key ? " is-on" : ""}"
            data-mrp-run-filter="${key}" aria-pressed="${this.listFilter === key}">${label} <span class="cell-muted">${n}</span></button>`).join("")}
        </div>
      </div>
      <div class="card-body">${body}</div>
    </div>`;
    wrap.querySelectorAll("[data-mrp-run-filter]").forEach((chip) => chip.addEventListener("click", () => {
      this.listFilter = chip.dataset.mrpRunFilter;
      this.drawList();
    }));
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

  async renderRun(container, no, tab = null) {
    this.runNo = no;
    this.run = null;
    this.chain = null;
    if (this.releaseResult?.no !== no) this.releaseResult = null; // keep the answer while redrawing a release
    this.filter = "all";
    this.query = "";
    this.busy = false;
    this.confirming = false;
    this.tab = tab;
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          ${UI.backLink("#/mrp", "MRP runs")}
          <h1>MRP run <span class="doc-no">${this.esc(no)}</span></h1>
          <div id="mrpMeta"></div>
        </div>
        <div class="page-actions" id="mrpActions"></div>
      </div>
      <div id="mrpNote"></div>
      <div id="mrpConfirm"></div>
      <div id="mrpPlan"></div>
      <div id="mrpMain"><div class="card"><div class="card-body">${UI.loadingState(5, "Loading the MRP run…")}</div></div></div>`;
    this.actions(null);
    let detail = null;
    try {
      detail = await API.getJSON(`/api/mrp/runs/${encodeURIComponent(no)}`);
    } catch {
      detail = null;
    }
    if (!document.getElementById("mrpMain") || this.runNo !== no) return; // gone, or another run is on screen
    if (!detail || typeof detail !== "object" || String(detail.no || "") !== no) {
      this.meta({ no, status: "done" });
      document.getElementById("mrpMain").innerHTML = `<div class="card"><div class="card-body">${UI.errorState({
        title: `Run ${no} could not load`,
        text: "It may not exist, or you may not have access to it. Reload the page to try again.",
      })}</div></div>`;
      return;
    }
    this.run = { ...detail, by: detail.by || "the system" };
    if (!this.tab) this.tab = this.firstTab(this.run);
    this.actions(this.run);
    this.draw();
    this.loadChain();
  },

  async loadChain() {
    if (!this.runNo) return;
    try {
      this.chain = await API.getJSON(`/api/trace/chain/mrp/${encodeURIComponent(this.runNo)}?soft=1`);
    } catch {
      this.chain = { rows: [] };
    }
    if (!document.getElementById("mrpPlan") || this.runNo !== this.run?.no) return;
    this.drawStrip();
  },

  // The facts line under the title: status, when, by whom, the rule that made the figures and the release date.
  meta(run) {
    const box = document.getElementById("mrpMeta");
    if (!box || !run) return;
    const status = this.statusOf(run);
    const rule = (run.parameters || {}).rule || this.rule();
    box.innerHTML = `<p class="cell-muted u-row u-mt-2 u-mb-0">
      <span class="doc-no">${this.esc(run.no)}</span>
      ${UI.pill(status.label, status.tone)}
      <span>ran ${this.when(run.run_at)}${run.by ? ` by ${this.esc(run.by)}` : ""}</span>
      ${rule ? `<span>· ${this.esc(UI.ruleWords(rule))}</span>` : ""}
      ${run.released_at ? `<span>· released ${formatDate(run.released_at)}</span>` : ""}
    </p>`;
  },

  // The stage strip stays above the tabs: it says where this run sits on its plan line, whatever tab is open.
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
      state: row.status === "done" ? "done" : row.status === "blocked" ? "blocked" : row.status === "waiting" ? "current" : "todo",
      current: row.status === "waiting",
      href: row.href,
    }));
    // the record numbers sit under the strip, each one whole: a document number is never cut by a strip's width
    const records = [...new Set(rows.filter((row) => row.no && row.kind !== "erp").map((row) => row.no))]
      .map((no) => {
        const row = rows.find((r) => r.no === no);
        return `<a class="doc-no" href="${this.esc(row.href || "#/mrp")}">${this.esc(no)}</a>`;
      })
      .join(" · ");
    // the stage that waits; when none does, the flow is complete and the run sits at the last stage
    const step = rows.findIndex((row) => row.status === "waiting" || row.status === "blocked") + 1 || rows.length;
    box.innerHTML = UI.card({
      title: `Where ${this.esc(this.run.no)} is`,
      sub: `${(this.chain && this.chain.plan_no) ? `Plan line <span class="doc-no">${this.esc(this.chain.plan_no)}</span> · ` : ""}stage ${step} of ${rows.length}`,
      body: `${UI.stageStrip({ stages, bare: true, label: `Stages of MRP run ${this.run.no}`, note: this.stripNote() })}
        ${records ? `<p class="cell-muted u-mt-2 u-mb-0">Records: ${records}</p>` : ""}`,
    });
  },

  stripNote() {
    const current = ((this.chain && this.chain.rows) || []).find((row) => row.status === "waiting" || row.status === "blocked");
    if (!current) return "the flow is complete: the quotation request is out";
    return `${this.esc(current.label)}${current.who ? ` · waiting for ${this.esc(current.who)}` : ""}`;
  },

  // The four figures and the planned totals are the run's summary, not a tab: they read with its status.
  summary() {
    const box = document.getElementById("mrpSummary");
    if (!box) return;
    const lines = this.lines();
    const make = lines.filter((line) => this.makeBuy(line) === "make");
    const buy = lines.filter((line) => this.makeBuy(line) === "buy");
    const short = this.shortBuy();
    const plannedOrders = this.plannedMake().length;
    const totals = this.plannedTotals(lines);
    const planned = totals.length
      ? `<p class="cell-muted u-mb-4">Planned quantity, the lines added up by unit:
           <strong class="u-strong">${totals.map((t) => `${this.esc(t.total)} ${this.esc(t.unit)}`).join(" · ")}</strong></p>`
      : "";
    box.innerHTML = `<div class="stat-grid">
        ${UI.kpi({ label: "Items", value: String(lines.length), sub: "in the explosion" })}
        ${UI.kpi({ label: "Make", value: String(make.length), sub: make.length ? "planned production orders" : "nothing to make" })}
        ${UI.kpi({ label: "Buy", value: String(buy.length), sub: "to buy" })}
        ${UI.kpi({
          label: "Short",
          value: String(short.length),
          sub: plannedOrders ? `to buy · ${plural(plannedOrders, "planned production order")}` : "to buy",
          tone: short.length ? "warning" : "success",
        })}
      </div>${planned}`;
  },

  draw() {
    const box = document.getElementById("mrpMain");
    if (!box || !this.run) return;
    const short = this.shortBuy().length;
    const made = this.releaseResult?.no === this.run.no ? this.releaseResult : null;
    const madeCount = made ? [...new Set([...(made.material_requests || []), ...(made.checks || [])].map((e) => String(e?.no || e?.mr_no || e?.check_no || e)))].filter(Boolean).length
      : [...new Set([...(this.run.material_requests || []), ...(this.run.checks || [])])].length;
    box.innerHTML = `
      <div id="mrpSummary"></div>
      ${UI.tabs("mrpTabs", [
        { key: "short", label: "Shortages and what to release", count: short, hot: short > 0, html: this.shortTab() },
        { key: "all", label: "All materials", count: this.lines().length, html: this.allTab() },
        { key: "how", label: "How it was worked out", html: this.howTab() },
        { key: "made", label: "What the release made", count: madeCount, html: this.madeTab() },
      ], this.tab)}`;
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
      return UI.card({ title: "What is short", body: UI.emptyState({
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
      title: "What is short, and what to do",
      sub: `${plural(short.length, "buy item")} short${make.length ? ` · ${plural(make.length, "planned production order")} ${make.length === 1 ? "stays" : "stay"} planned` : ""}, earliest need-by first.`
        + (this.released() ? " This run was released; what it made is on the last tab." : ""),
      actions: this.netWhy(),
      body,
    });
  },

  /** The netting columns, figures right-aligned, shared by the two tables. */
  heads() {
    return ["Item", "Need by", "#Gross", "#Usable", "#Incoming", "#Safety", "#Net", "#Planned", "Order by"]
      .map((h) => (h.startsWith("#") ? `<th scope="col" class="num">${h.slice(1)}</th>` : `<th scope="col">${h}</th>`)).join("");
  },

  /** One netting row. The material-request link goes to the material requests screen, not to a purchase requisition. */
  lineRow(line, withWhere) {
    const make = this.makeBuy(line) === "make";
    const net = this.num(line.net);
    const planned = line.planned_qty ?? line.net;
    const indent = Math.max(0, Math.min(3, this.num(line.level))) * 14;
    const pegged = line.pegged_parent
      ? `for ${this.esc(line.pegged_parent)}${line.pegged_order_no ? ` · <span class="doc-no">${this.esc(line.pegged_order_no)}</span>` : ""}`
      : `${line.pegged_order_no ? `for <span class="doc-no">${this.esc(line.pegged_order_no)}</span>` : "the plan"}`;
    const made = line.request_no
      ? `<div class="cell-muted">material request <a class="doc-no" href="#/material-requests">${this.esc(line.request_no)}</a>${line.check_no ? ` · <a class="doc-no" href="#/store-check/${encodeURIComponent(line.check_no)}">${this.esc(line.check_no)}</a>` : ""}</div>`
      : this.released() && !make ? `<div class="cell-muted">released to the store check</div>` : "";
    const next = make
      ? "Planned production order"
      : this.released()
        ? (line.request_no ? "With the store" : "Released to the store check")
        : "Release to the store check";
    return `<tr>
      <td><div style="padding-left:${indent}px;">${this.esc(line.item_name || line.item_code)} ${UI.pill(make ? "MAKE" : "BUY", make ? "info" : "draft", { dot: false })}</div>
        <div class="cell-muted"><a class="doc-no" href="#/items/${encodeURIComponent(line.item_code)}">${this.esc(line.item_code)}</a> · level ${this.esc(line.level ?? "—")} · ${pegged}</div></td>
      <td class="nowrap">${formatDate(line.need_date)}</td>
      <td class="num">${this.esc(formatQty(line.gross))}</td>
      <td class="num">${this.esc(formatQty(line.on_hand))}</td>
      <td class="num">${this.esc(formatQty(line.incoming))}</td>
      <td class="num">${this.esc(formatQty(line.safety))}</td>
      <td class="num">${net > 0 ? `<strong>${this.esc(formatQty(line.net))}</strong>` : `<span class="cell-muted">${this.esc(formatQty(line.net))}</span>`}</td>
      <td class="num">${this.esc(formatQty(planned))} <span class="cell-muted">${this.esc(line.uom || "")}</span>${made}</td>
      <td class="nowrap">${formatDate(line.order_by)}${line.lead_days ? `<div class="cell-muted">${plural(line.lead_days, "day")} lead</div>` : ""}</td>
      ${withWhere ? `<td>${next}</td>` : ""}
    </tr>`;
  },

  netWhy() {
    return UI.why({
      title: "How the net, and so the shortage, is worked out",
      rule: this.rule() ? UI.ruleWords(this.rule()) : "",
      rows: [
        ["Net", "max(0, gross + safety − usable on hand − incoming)"],
        ["Gross", "the plan and the bills of material above this item"],
        ["Usable on hand", "stock at the place; quarantine and blocked stock is not counted"],
        ["Incoming", "acknowledged orders promised by the need date (D-5)"],
        ["Safety stock", "the quantity kept on the shelf"],
        ["Planned quantity", "the net, never below the item's smallest lot"],
      ],
      note: "The server works every figure out; this screen only shows it. Order by is the need date less the lead time, in the place's working days.",
    });
  },

  // ---------------------------------------------------------------- 2. every material, with its filters

  allTab() {
    const lines = this.lines();
    if (!lines.length) {
      return UI.card({ title: "All materials", body: UI.emptyState({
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
    ];
    return UI.card({
      title: "All materials",
      sub: `Every item the explosion found, sorted by bill of material level${this.rule() ? ` · ${this.esc(UI.ruleWords(this.rule()))}` : ""}.`,
      body: `<div class="filter-bar" role="group" aria-label="Filter the netting">
          <label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search the materials</span>
            <input id="mrpSearch" type="search" value="${this.esc(this.query)}" placeholder="Item code or name" autocomplete="off"></label>
          ${filters.map(([key, label, n]) => `<button type="button" class="chip${this.filter === key ? " is-on" : ""}"
            data-mrp-filter="${key}" aria-pressed="${this.filter === key}">${label} <span class="cell-muted">${n}</span></button>`).join("")}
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
      if (!needle) return true;
      return [line.item_code, line.item_name, line.pegged_order_no, line.pegged_parent]
        .some((value) => String(value || "").toLowerCase().includes(needle));
    });
  },

  tableHtml() {
    const lines = this.matching();
    if (!lines.length) return `<div class="empty-state">No material matches that filter.</div>`;
    return `${lines.length !== this.lines().length ? `<p class="cell-muted">${plural(lines.length, "line")} of ${this.lines().length}.</p>` : ""}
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
    const search = document.getElementById("mrpSearch");
    if (search) search.addEventListener("input", () => { this.query = search.value; this.table(); });
    document.querySelectorAll("#mrpMain [data-mrp-filter]").forEach((chip) => chip.addEventListener("click", () => {
      this.filter = chip.dataset.mrpFilter;
      document.querySelectorAll("#mrpMain [data-mrp-filter]").forEach((el) => {
        const on = el.dataset.mrpFilter === this.filter;
        el.classList.toggle("is-on", on);
        el.setAttribute("aria-pressed", String(on));
      });
      this.table();
    }));
  },

  // ---------------------------------------------------------------- 3. the working behind the figures

  howTab() {
    const p = this.run?.parameters || {};
    const orders = Array.isArray(p.orders) ? p.orders : [];
    const orderRows = orders.length
      ? orders.map((order) => `<li><span class="doc-no u-strong">${this.esc(order.order_no)}</span> · ${this.esc(order.product_code || "")}${order.qty ? ` × ${this.esc(formatQty(order.qty))} ${this.esc(order.uom || "")}` : ""}${order.need_by ? ` · due ${formatDate(order.need_by)}` : ""}</li>`).join("")
      : `<li class="cell-muted">The run does not name the orders it used.</li>`;
    const boms = p.boms && Object.keys(p.boms).length
      ? Object.entries(p.boms).map(([item, version]) => `<li><span class="doc-no">${this.esc(item)}</span> · version ${this.esc(version)}</li>`).join("")
      : "";
    const offDays = Array.isArray(p.working_days_off) ? p.working_days_off.map(String) : [];
    const facts = [
      ["Rule", this.rule() ? this.esc(UI.ruleWords(this.rule())) : "—"],
      [UI.label("location", "Place"), this.esc(p.location || "—")],
      ["Business day", formatDate(p.today)],
      ["Receiving buffer", p.receiving_buffer_days !== undefined && p.receiving_buffer_days !== null
        ? plural(p.receiving_buffer_days, "working day") : "—"],
      ["Weekly off", offDays.length ? this.esc(offDays.join(", ")) : "—"],
      ...(p.plan ? [["Plan named", this.esc(p.plan)]] : []),
      ...(p.bom_version !== undefined && p.bom_version !== null ? [["Newest bill version", this.esc(p.bom_version)]] : []),
    ];
    return UI.card({
      title: "How this run was worked out",
      sub: "The rule and the plan behind every figure; no estimate and no confidence score.",
      body: `<p class="cell-muted u-mt-0">Net = gross + safety − usable on hand − supply due by the need date less the receiving buffer (D-5).
          The server works every figure out; this screen only shows it. The quick formula is under <strong>Why?</strong> on the shortages tab.</p>
        ${UI.facts(facts)}`,
    }) + UI.card({
      id: "mrpPlanUsed",
      title: "The plan it used",
      sub: `${orders.length ? plural(orders.length, "order") : "no order named"} · <span data-label="location">${UI.label("location", "Place")}</span> ${this.esc(p.location || "—")}${p.today ? ` · business day ${formatDate(p.today)}` : ""}`,
      body: `<ul class="u-list">${orderRows}</ul>
        <dl class="facts facts-stack u-mt-3">
          ${boms ? `<div><dt>Bills of material</dt><dd><ul class="u-list">${boms}</ul></dd></div>` : ""}
        </dl>`,
    });
  },

  // ---------------------------------------------------------------- 4. what the release made

  releaseLinks(entries, prefix) {
    const seen = new Set();
    return (Array.isArray(entries) ? entries : [])
      .map((entry) => (typeof entry === "string" || typeof entry === "number" ? String(entry) : String(entry?.no || entry?.mr_no || entry?.check_no || "")))
      .filter((no) => {
        if (!no || seen.has(no)) return false;
        seen.add(no);
        return true;
      })
      // a material request has no one-record screen: the link opens the list that holds its card
      .map((no) => prefix === "material-requests"
        ? `<a class="doc-no" href="#/material-requests" title="Open material requests">${this.esc(no)}</a>`
        : `<a class="doc-no" href="#/${prefix}/${encodeURIComponent(no)}">${this.esc(no)}</a>`)
      .join(", ");
  },

  madeTab() {
    if (!this.run) return "";
    const released = this.released();
    const result = this.releaseResult?.no === this.run.no ? this.releaseResult : null;
    const requests = result ? result.material_requests || [] : this.run.material_requests || [];
    const checks = result ? result.checks || [] : this.run.checks || [];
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
            <td class="num">${this.esc(formatQty(line.planned_qty))} <span class="cell-muted">${this.esc(line.uom || "")}</span></td>
            <td class="nowrap">${formatDate(line.need_date)}</td>
            <td class="nowrap">${formatDate(line.order_by)}${line.lead_days ? `<div class="cell-muted">${plural(line.lead_days, "day")} lead</div>` : ""}</td>
          </tr>`).join("")}</tbody>
        </table></div>`
      : `<p class="cell-muted">This run planned no production order.</p>`;
    const carried = result?.carried && Object.keys(result.carried).length
      ? UI.callout("info", "Carried from an earlier release", `<p>${Object.entries(result.carried)
        .map(([item, qty]) => `${this.esc(item)} ${this.esc(formatQty(qty))}`).join(", ")} were still waiting with the store; this release did not ask for them again.</p>`)
      : "";
    const body = released && (requests.length || checks.length)
      ? `${UI.facts([
        ["Material requests", this.releaseLinks(requests, "material-requests") || "—"],
        ["Store checks", this.releaseLinks(checks, "store-check") || "—"],
        ["Planned production orders", `${plural(this.plannedMake().length, "make item")} ${this.plannedMake().length === 1 ? "stays" : "stay"} planned`],
      ])}${carried}<h3 class="card-title u-mt-4">What stays planned</h3>${makeRows}`
      : UI.emptyState({
        title: released ? "The release made no records" : "Nothing was released from this run yet",
        text: released ? "The run was released, but no material request or store check is recorded against it."
          : "Each short buy item will become a material request line, and the store will get a check to confirm before anything is set aside.",
        next: released ? "" : "release the short buy items on the first tab.",
        compact: released,
      });
    return UI.card({
      id: "mrpRelease",
      title: "What release made",
      sub: released
        ? `Released${this.run.released_at ? ` on ${this.when(this.run.released_at)}` : ""}: each short buy line became a material request line, and the store has a check to confirm before anything is set aside.`
        : "The release turns short buy lines into material requests and proposes a store check; nothing is set aside or bought until the storekeeper confirms.",
      body,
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
    if (this.canRelease() && run && !released && status === "done" && shortBuy && !this.confirming) {
      parts.push(`<button type="button" class="btn btn-primary" id="mrpReleaseBtn"${this.busy ? " disabled" : ""}>Release ${plural(shortBuy, "buy item")}</button>`);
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
    if (this.busy) return;
    this.busy = true;
    this.confirming = false;
    const confirmBox = document.getElementById("mrpConfirm");
    if (confirmBox) confirmBox.innerHTML = "";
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

  // The confirmation sits at the top, where the action is; the header then shows no second primary button.
  confirmRelease() {
    const box = document.getElementById("mrpConfirm");
    if (!box || !this.run) return;
    const buyShort = this.shortBuy().length;
    this.confirming = true;
    this.actions(this.run);
    box.innerHTML = `
      <div class="card">
        <div class="card-head"><div><h2 class="card-title">Release the buy items from ${this.esc(this.run.no)} to the store check?</h2>
          <p class="card-sub">Each short buy item becomes a material request line, and the storekeeper gets a stock check to confirm.
             Nothing is set aside and nothing is bought until the storekeeper confirms.</p></div></div>
        <div class="card-body"><div class="btn-row">
          <button type="button" class="btn btn-primary btn-sm" id="mrpReleaseGo">Yes, release ${plural(buyShort, "buy item")}</button>
          <button type="button" class="btn btn-sm" id="mrpReleaseCancel">Cancel</button>
        </div></div>
      </div>`;
    box.scrollIntoView({ block: "start", behavior: "auto" });
    window.scrollBy(0, -96); // clear of the fixed top bar
    document.getElementById("mrpReleaseCancel").addEventListener("click", () => {
      this.confirming = false;
      box.innerHTML = "";
      this.actions(this.run);
    });
    document.getElementById("mrpReleaseGo").addEventListener("click", () => this.release());
  },

  async release() {
    if (this.busy || !this.run) return;
    const no = this.run.no;
    this.busy = true;
    this.confirming = false;
    const confirmBox = document.getElementById("mrpConfirm");
    if (confirmBox) confirmBox.innerHTML = "";
    this.actions(this.run);
    let res;
    try {
      res = await API.postJSON(`/api/mrp/runs/${encodeURIComponent(no)}/release`, {});
    } catch {
      res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
    } finally {
      this.busy = false;
    }
    if (!res.ok) {
      this.fail(res.data.detail || "The run was not released.");
      this.actions(this.run);
      return;
    }
    const data = res.data || {};
    this.releaseResult = {
      no,
      material_requests: data.material_requests || [],
      checks: data.checks || [],
      make: data.make || [],
      carried: data.carried || {},
    };
    const container = document.getElementById("appContent");
    if (container) await this.renderRun(container, no, "made"); // show what it made, not the work it replaced
    const requests = (this.releaseResult.material_requests || []).map((entry) => (typeof entry === "string" ? entry : entry.no || "")).filter(Boolean);
    const checks = (this.releaseResult.checks || []).map((entry) => (typeof entry === "string" ? entry : entry.no || "")).filter(Boolean);
    this.note(`Released ${this.esc(no)}.${requests.length ? ` Material requests: ${requests.map((x) => this.esc(x)).join(", ")}.` : ""}${checks.length ? ` Store checks for the storekeeper: ${checks.map((x) => this.esc(x)).join(", ")}.` : ""}`);
    const box = document.getElementById("mrpRelease");
    if (box) box.scrollIntoView({ block: "start", behavior: "smooth" });
  },
};
