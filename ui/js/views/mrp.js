/**
 * MRP run results: the plan exploded through the bills of material, netted against usable stock and the orders that
 * arrive in time, then released to the store check. Every number comes from /api/mrp: the runs, the one run's lines,
 * its parameters (the rule and the plan it used) and what its release made. Nothing is summed here except the planned
 * quantity per unit, which is the run's own lines added up and is labelled as such.
 *
 * A13a kit: .page-header/.page-actions, .kpi, .card/.card-head, .filter-bar/.chip, .table-wrap > table.data-table,
 * .pill, .doc-no, .stage-strip, .why, .facts, UI.* and Trace.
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
  releaseResult: null,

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

  async render(container, params) {
    this.runNo = this.runId(params);
    this.run = null;
    this.chain = null;
    this.releaseResult = null;
    this.filter = "all";
    this.query = "";
    this.busy = false;
    this.confirming = false;
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>MRP run</h1>
          <p>The production plan exploded through the bills of material, netted against usable stock and the orders that
             arrive in time; what is still short becomes a purchase or a planned production order.</p>
        </div>
        <div class="page-actions" id="mrpActions"></div>
      </div>
      <div id="mrpMeta"></div>
      <div id="mrpConfirm"></div>
      <div id="mrpPlan"></div>
      <div id="mrpNote"></div>
      <div id="mrpMain">${UI.loadingState(4, "Loading the MRP runs…")}</div>`;
    await this.load();
  },

  runId(params) {
    if (!params || !params.id) return null;
    try {
      return decodeURIComponent(params.id);
    } catch {
      return String(params.id);
    }
  },

  async load() {
    let runs = null;
    try {
      runs = await API.getJSON("/api/mrp/runs");
    } catch {
      runs = null;
    }
    this.runs = runs;
    if (!document.getElementById("mrpMain")) return; // the person has already gone to another page
    if (runs === null) {
      this.actions(null);
      document.getElementById("mrpMain").innerHTML = UI.errorState({
        title: "The MRP runs could not load",
        text: "Reload the page to try again; only a planner or an administrator may read a run.",
      });
      return;
    }
    const list = Array.isArray(runs) ? runs : [];
    if (!list.length) {
      this.actions(null);
      document.getElementById("mrpPlan").innerHTML = "";
      document.getElementById("mrpMain").innerHTML = `<div class="card">${UI.emptyState({
        title: "No MRP run yet",
        text: "Run MRP to explode the production plan through the bills of material and net it against stock.",
        next: "run MRP, then release what is short to the store check.",
        icon: "ti-sitemap",
      })}</div>`;
      return;
    }
    const known = list.find((r) => r.no === this.runNo);
    const active = list.find((r) => String(r.status || "").toLowerCase() !== "superseded");
    const pick = known || active || list[0];
    this.runNo = pick.no;
    await this.loadRun(pick);
  },

  async loadRun(summary) {
    let detail = null;
    try {
      detail = await API.getJSON(`/api/mrp/runs/${encodeURIComponent(summary.no)}`);
    } catch {
      detail = null;
    }
    if (!document.getElementById("mrpMain")) return;
    if (!detail || typeof detail !== "object") {
      this.run = { ...summary };
      this.actions(this.run);
      document.getElementById("mrpMain").innerHTML = UI.errorState({
        title: `Run ${summary.no} could not load`,
        text: "Reload the page to try again.",
      });
      return;
    }
    this.run = { ...summary, ...detail, by: detail.by || summary.by || "" };
    this.runNo = this.run.no || summary.no;
    this.chain = null;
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
    if (!document.getElementById("mrpPlan")) return;
    this.drawStrip();
  },

  // The run's own line under the title: number, status, when and by whom, and the rule that made the figures.
  drawMeta(run) {
    const box = document.getElementById("mrpMeta");
    if (!box) return;
    if (!run) {
      box.innerHTML = "";
      return;
    }
    const status = this.statusOf(run);
    const rule = (run.parameters || {}).rule;
    box.innerHTML = `<p class="cell-muted" style="margin:0 0 var(--space-3);display:flex;gap:var(--space-2);align-items:center;flex-wrap:wrap;">
      <span class="doc-no" style="font-weight:var(--weight-semibold);color:var(--color-text);">${this.esc(run.no)}</span>
      ${UI.pill(status.label, status.tone)}
      <span>ran ${this.when(run.run_at)}${run.by ? ` by ${this.esc(run.by)}` : ""}</span>
      ${rule ? `<span>· ${this.esc(UI.ruleWords(rule))}</span>` : ""}
      ${run.released_at ? `<span>· released ${formatDate(run.released_at)}</span>` : ""}
    </p>`;
  },

  // ---------------------------------------------------------------- one action bar

  actions(run) {
    const box = document.getElementById("mrpActions");
    if (!box) return;
    this.drawMeta(run);
    const canRun = typeof Auth !== "undefined" && Auth.can("mrp.run");
    const canRelease = typeof Auth !== "undefined" && Auth.can("mrp.release");
    const buyShort = run ? this.lines().filter((line) => this.makeBuy(line) === "buy" && this.num(line.net) > 0).length : 0;
    const status = String(run?.status || "").toLowerCase();
    const released = status === "released" || !!run?.released_at;
    const parts = [];
    if (canRun) {
      parts.push(`<button type="button" class="btn btn-sm" id="mrpRunBtn"${this.busy ? " disabled" : ""}><i class="ti ti-refresh" aria-hidden="true"></i>${this.busy ? "Running…" : run ? "Run MRP again" : "Run MRP"}</button>`);
    }
    if (canRelease && run && !released && status === "done" && buyShort && !this.confirming) {
      parts.push(`<button type="button" class="btn btn-primary" id="mrpReleaseBtn"${this.busy ? " disabled" : ""}>Release ${plural(buyShort, "buy item")}</button>`);
    } else if (run && !released && status === "done" && buyShort && !canRelease) {
      parts.push(`<span class="cell-muted">Only a planner or an administrator may release this run.</span>`);
    } else if (run && !released && status === "done" && !buyShort) {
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
    const res = await API.postJSON("/api/mrp/run", {});
    this.busy = false;
    if (!res.ok) {
      UI.toast(res.data.detail || "MRP did not run.", "warning");
      this.actions(this.run);
      return;
    }
    const no = (res.data || {}).no;
    if (!no) {
      await this.load();
      return;
    }
    this.runNo = no;
    await this.load();
    const lines = this.lines();
    const short = lines.filter((line) => this.makeBuy(line) === "buy" && this.num(line.net) > 0).length;
    const made = lines.filter((line) => this.makeBuy(line) === "make" && this.num(line.net) > 0).length;
    this.note(`${this.esc(no)} run: ${plural(lines.length, "item")}, ${plural(short, "buy item")} short${made ? `, ${plural(made, "planned production order")}` : ""}.`);
  },

  note(html) {
    const box = document.getElementById("mrpNote");
    if (box) box.innerHTML = html ? `<div class="callout callout-success" role="status"><i class="ti ti-circle-check" aria-hidden="true"></i><div>${html}</div></div>` : "";
  },

  // ---------------------------------------------------------------- the page

  draw() {
    const box = document.getElementById("mrpMain");
    if (!box) return;
    box.innerHTML = `
      <div id="mrpSummary"></div>
      <div id="mrpNetting"></div>
      <div id="mrpRelease"></div>
      <div id="mrpPlanUsed"></div>
      <div id="mrpHistory"></div>`;
    this.drawSummary();
    this.drawNetting();
    this.drawRelease();
    this.drawPlanUsed();
    this.drawHistory();
    this.drawStrip();
  },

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
    const step = rows.findIndex((row) => row.status === "waiting" || row.status === "blocked") + 1;
    box.innerHTML = UI.card({
      title: `Where ${this.esc(this.run.no)} is`,
      sub: `${(this.chain && this.chain.plan_no) ? `Plan line <span class="doc-no">${this.esc(this.chain.plan_no)}</span> · ` : ""}stage ${step || 1} of ${rows.length}`,
      body: `${UI.stageStrip({ stages, bare: true, label: `Stages of MRP run ${this.run.no}`, note: this.stripNote() })}
        ${records ? `<p class="cell-muted" style="margin:var(--space-2) 0 0;">Records: ${records}</p>` : ""}`,
    });
  },

  stripNote() {
    const current = ((this.chain && this.chain.rows) || []).find((row) => row.status === "waiting" || row.status === "blocked");
    if (!current) return "the flow is complete: the quotation request is out";
    return `${this.esc(current.label)}${current.who ? ` · waiting for ${this.esc(current.who)}` : ""}`;
  },

  kpis() {
    const lines = this.lines();
    const make = lines.filter((line) => this.makeBuy(line) === "make");
    const buy = lines.filter((line) => this.makeBuy(line) === "buy");
    const short = buy.filter((line) => this.num(line.net) > 0);
    const plannedOrders = make.filter((line) => this.num(line.net) > 0).length;
    return [
      UI.kpi({ label: "Items", value: String(lines.length), sub: "in the explosion" }),
      UI.kpi({ label: "Make", value: String(make.length), sub: make.length ? "planned production orders" : "nothing to make" }),
      UI.kpi({ label: "Buy", value: String(buy.length), sub: "to buy" }),
      UI.kpi({
        label: "Short",
        value: String(short.length),
        sub: plannedOrders ? `to buy · ${plural(plannedOrders, "planned production order")}` : "to buy",
        tone: short.length ? "warning" : "success",
      }),
    ].join("");
  },

  drawSummary() {
    const box = document.getElementById("mrpSummary");
    if (!box) return;
    const totals = this.plannedTotals(this.lines());
    // the planned quantity is the lines added up, per unit; it sits under the four figures rather than in a card that wraps
    const planned = totals.length
      ? `<p class="cell-muted" style="margin:calc(-1 * var(--space-1)) 0 var(--space-4);">Planned quantity, the lines added up by unit:
           <strong style="color:var(--color-text);">${totals.map((t) => `${this.esc(t.total)} ${this.esc(t.unit)}`).join(" · ")}</strong></p>`
      : "";
    box.innerHTML = `<div class="stat-grid" style="grid-template-columns:repeat(auto-fit,minmax(160px,1fr));">${this.kpis()}</div>${planned}`;
  },

  // The rule behind the net and the planned quantity: the figure carries the rule, never a confidence percentage.
  netWhy() {
    return UI.why({
      title: "How the net and the planned quantity are worked out",
      rule: this.rule() ? UI.ruleWords(this.rule()) : "",
      rows: [
        ["Net", "max(0, gross + safety − usable on hand − incoming)"],
        ["Gross", "the plan and the bills of material above this item"],
        ["Usable on hand", "stock at the place; quarantine and blocked stock is not counted"],
        ["Incoming", "acknowledged orders promised by the need date"],
        ["Safety stock", "the quantity kept on the shelf"],
        ["Planned quantity", "the net, never below the item's smallest lot"],
      ],
      note: "The server works every figure out; this screen only shows it. Order by is the need date less the lead time, in the place's working days.",
    });
  },

  drawNetting() {
    const box = document.getElementById("mrpNetting");
    if (!box) return;
    const lines = this.lines();
    if (!lines.length) {
      box.innerHTML = `<div class="card">${UI.emptyState({ title: "This run has no lines", text: "The run found no confirmed order to explode.", compact: true })}</div>`;
      return;
    }
    const make = lines.filter((line) => this.makeBuy(line) === "make").length;
    const buy = lines.length - make;
    const short = lines.filter((line) => this.makeBuy(line) === "buy" && this.num(line.net) > 0).length;
    const filters = [
      ["all", "All", lines.length],
      ["make", "Make", make],
      ["buy", "Buy", buy],
      ["short", "Short", short],
    ];
    box.innerHTML = `<div class="card">
      <div class="card-head">
        <div>
          <h2 class="card-title">Netting</h2>
          <p class="card-sub">Net = gross + safety − usable stock − supply arriving in time${this.rule() ? ` · ${this.esc(UI.ruleWords(this.rule()))}` : ""}. What is left is short.</p>
        </div>
        <div class="card-actions">${this.netWhy()}</div>
      </div>
      <div class="card-body">
        <div class="filter-bar" role="group" aria-label="Filter the netting">
          <label class="table-search" style="min-width:220px;"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search the materials</span>
            <input id="mrpSearch" type="search" value="${this.esc(this.query)}" placeholder="Item code or name" autocomplete="off"></label>
          ${filters.map(([key, label, n]) => `<button type="button" class="chip${this.filter === key ? " is-on" : ""}" data-mrp-filter="${key}" aria-pressed="${this.filter === key}">${label} <span class="cell-muted">${n}</span></button>`).join("")}
        </div>
        <div id="mrpTable"></div>
      </div>
    </div>`;
    const search = document.getElementById("mrpSearch");
    search.addEventListener("input", () => {
      this.query = search.value;
      this.table();
    });
    box.querySelectorAll("[data-mrp-filter]").forEach((chip) => chip.addEventListener("click", () => {
      this.filter = chip.dataset.mrpFilter;
      box.querySelectorAll("[data-mrp-filter]").forEach((el) => {
        el.classList.toggle("is-on", el.dataset.mrpFilter === this.filter);
        el.setAttribute("aria-pressed", String(el.dataset.mrpFilter === this.filter));
      });
      this.table();
    }));
    this.table();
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

  table() {
    const box = document.getElementById("mrpTable");
    if (!box) return;
    const lines = this.matching();
    if (!lines.length) {
      box.innerHTML = `<div class="empty-state">No material matches that filter.</div>`;
      return;
    }
    const released = String(this.run?.status || "").toLowerCase() === "released" || !!this.run?.released_at;
    const rows = lines.map((line) => {
      const make = this.makeBuy(line) === "make";
      const net = this.num(line.net);
      const planned = line.planned_qty ?? line.net;
      const indent = Math.max(0, Math.min(3, this.num(line.level))) * 14;
      const pegged = line.pegged_parent
        ? `for ${this.esc(line.pegged_parent)}${line.pegged_order_no ? ` · <span class="doc-no">${this.esc(line.pegged_order_no)}</span>` : ""}`
        : `${line.pegged_order_no ? `for <span class="doc-no">${this.esc(line.pegged_order_no)}</span>` : "the plan"}`;
      const made = line.request_no
        ? `<div class="cell-muted">request <a class="doc-no" href="#/requisitions/${encodeURIComponent(line.request_no)}">${this.esc(line.request_no)}</a>${line.check_no ? ` · <a class="doc-no" href="#/store-check/${encodeURIComponent(line.check_no)}">${this.esc(line.check_no)}</a>` : ""}</div>`
        : released && !make
          ? `<div class="cell-muted">released to the store check</div>`
          : "";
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
      </tr>`;
    }).join("");
    box.innerHTML = `${lines.length !== this.lines().length ? `<p class="cell-muted">${plural(lines.length, "line")} of ${this.lines().length}.</p>` : ""}
      <div class="table-wrap">
      <table class="data-table">
        <thead><tr><th>Item</th><th>Need by</th><th>Gross</th><th>Usable</th><th>Incoming</th><th>Safety</th><th>Net</th><th>Planned</th><th>Order by</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
      </div>`;
  },

  // ---------------------------------------------------------------- release, one decision, at the foot of the work

  releaseLinks(entries, prefix) {
    const seen = new Set();
    return (Array.isArray(entries) ? entries : [])
      .map((entry) => (typeof entry === "string" || typeof entry === "number" ? String(entry) : String(entry?.no || entry?.mr_no || entry?.check_no || "")))
      .filter((no) => {
        if (!no || seen.has(no)) return false;
        seen.add(no);
        return true;
      })
      .map((no) => `<a class="doc-no" href="#/${prefix}/${encodeURIComponent(no)}">${this.esc(no)}</a>`)
      .join(", ");
  },

  drawRelease() {
    const box = document.getElementById("mrpRelease");
    if (!box || !this.run) {
      if (box) box.innerHTML = "";
      return;
    }
    const run = this.run;
    const status = String(run.status || "done").toLowerCase();
    const releasedAt = run.released_at;
    const released = status === "released" || !!releasedAt;
    const result = this.releaseResult && this.releaseResult.no === run.no ? this.releaseResult : null;
    const requests = result ? result.material_requests : run.material_requests || [];
    const checks = result ? result.checks : run.checks || [];
    // only after the release, and only when it made records: before it there is nothing, and "none" reads as a failure
    box.innerHTML = released && (requests.length || checks.length)
      ? UI.card({
        title: "What release made",
        sub: `Released${releasedAt ? ` on ${this.when(releasedAt)}` : ""}: each short buy line became a material request line, and the store has a check to confirm before anything is set aside.`,
        body: `<dl class="facts facts-stack">
          <div><dt>Material requests</dt><dd>${this.releaseLinks(requests, "requisitions")}</dd></div>
          <div><dt>Store checks</dt><dd>${this.releaseLinks(checks, "store-check")}</dd></div>
          <div><dt>Planned production orders</dt><dd>${plural(this.lines().filter((line) => this.makeBuy(line) === "make" && this.num(line.net) > 0).length, "make item")} stays planned</dd></div>
        </dl>`,
      })
      : "";
  },

  // The confirmation sits at the top, where the action is, and the action bar shows one primary action at a time.
  confirmRelease() {
    const box = document.getElementById("mrpConfirm");
    if (!box) return;
    const buyShort = this.lines().filter((line) => this.makeBuy(line) === "buy" && this.num(line.net) > 0).length;
    this.confirming = true;
    this.actions(this.run);
    box.innerHTML = `
      <div class="card" style="border-color:var(--color-warning);margin-bottom:var(--space-3);">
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
    if (this.busy) return;
    const no = this.run.no;
    this.busy = true;
    this.confirming = false;
    const confirmBox = document.getElementById("mrpConfirm");
    if (confirmBox) confirmBox.innerHTML = "";
    this.actions(this.run);
    const res = await API.postJSON(`/api/mrp/runs/${encodeURIComponent(no)}/release`, {});
    this.busy = false;
    if (!res.ok) {
      UI.toast(res.data.detail || "The run was not released.", "warning");
      this.actions(this.run);
      return;
    }
    const data = res.data || {};
    this.releaseResult = {
      no,
      material_requests: data.material_requests || [],
      checks: data.checks || [],
      make: data.make || [],
    };
    await this.load();
    const requests = (this.releaseResult.material_requests || []).map((entry) => (typeof entry === "string" ? entry : entry.no || "")).filter(Boolean);
    const checks = (this.releaseResult.checks || []).map((entry) => (typeof entry === "string" ? entry : entry.no || "")).filter(Boolean);
    this.note(`Released ${this.esc(no)}.${requests.length ? ` Material requests: ${requests.map((x) => this.esc(x)).join(", ")}.` : ""}${checks.length ? ` Store checks for the storekeeper: ${checks.map((x) => this.esc(x)).join(", ")}.` : ""}`);
    const box = document.getElementById("mrpRelease");
    if (box) box.scrollIntoView({ block: "start", behavior: "smooth" });
  },

  drawHistory() {
    const box = document.getElementById("mrpHistory");
    if (!box) return;
    const rows = Array.isArray(this.runs) ? this.runs : [];
    if (!rows.length) {
      box.innerHTML = "";
      return;
    }
    box.innerHTML = UI.card({
      title: "Run history",
      sub: "Every run replaces the last: a new run supersedes the one before it.",
      body: `<div class="table-wrap"><table class="data-table">
        <thead><tr><th>Run</th><th>When</th><th>By</th><th>Lines</th><th>Short</th><th>Status</th></tr></thead>
        <tbody>${rows.map((run) => {
          const status = this.statusOf(run);
          const current = run.no === this.runNo;
          return `<tr${current ? ' style="background:var(--color-primary-soft);"' : ""}>
            <td><a class="doc-no" href="#/mrp/${encodeURIComponent(run.no)}">${this.esc(run.no)}</a>${current ? ` <span class="cell-muted">on screen</span>` : ""}</td>
            <td class="nowrap">${this.when(run.run_at)}</td>
            <td>${this.esc(run.by || "—")}</td>
            <td class="num">${this.esc(run.lines)}</td>
            <td class="num">${this.esc(run.short)}</td>
            <td>${UI.pill(status.label, status.tone)}${run.released_at ? `<div class="cell-muted">released ${formatDate(run.released_at)}</div>` : ""}</td>
          </tr>`;
        }).join("")}</tbody>
      </table></div>`,
    });
  },

  /** The plan and the rule the run used, on one card under the netting: what its figures were made from. */
  drawPlanUsed() {
    const box = document.getElementById("mrpPlanUsed");
    if (!box || !this.run) return;
    const parameters = this.run.parameters || {};
    const orders = Array.isArray(parameters.orders) ? parameters.orders : [];
    const orderRows = orders.length
      ? orders.map((order) => `<li><span class="doc-no" style="font-weight:var(--weight-semibold);">${this.esc(order.order_no)}</span> · ${this.esc(order.product_code || "")}${order.qty ? ` × ${this.esc(formatQty(order.qty))} ${this.esc(order.uom || "")}` : ""}${order.need_by ? ` · due ${formatDate(order.need_by)}` : ""}</li>`).join("")
      : `<li class="cell-muted">The run does not name the orders it used.</li>`;
    const boms = parameters.boms && Object.keys(parameters.boms).length
      ? Object.entries(parameters.boms).map(([item, version]) => `<li><span class="doc-no">${this.esc(item)}</span> · version ${this.esc(version)}</li>`).join("")
      : "";
    box.innerHTML = UI.card({
      title: "The plan it used",
      sub: `${orders.length ? plural(orders.length, "order") : "no order named"} · <span data-label="location">${UI.label("location", "Place")}</span> ${this.esc(parameters.location || "—")}${parameters.today ? ` · business day ${formatDate(parameters.today)}` : ""}`,
      body: `<ul style="margin:0;padding-left:18px;">${orderRows}</ul>
        <dl class="facts facts-stack" style="margin-top:var(--space-3);">
          ${boms ? `<div><dt>Bills of material</dt><dd><ul style="margin:0;padding-left:16px;">${boms}</ul></dd></div>` : ""}
          ${this.rule() ? `<div><dt>Rule</dt><dd>${this.esc(UI.ruleWords(this.rule()))}</dd></div>` : ""}
        </dl>`,
    });
  },
};

