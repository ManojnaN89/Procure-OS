/**
 * MRP: the planner's screen. Run the production plan through the bills of materials, net every item against usable
 * stock and the supply that arrives in time, then release the buy items to the store check. Every number comes from
 * the server; this screen only groups, formats and links it.
 */
const MrpView = {
  LEVELS: {
    0: "Pumps (finished goods)",
    1: "Sub-assemblies",
    2: "Bought parts",
  },
  STATUS: {
    done: { label: "Done", badge: "badge-approved" },
    superseded: { label: "Superseded", badge: "badge-neutral" },
    released: { label: "Released", badge: "badge-sent" },
  },

  runs: [],
  run: null,
  runNo: null,
  collapsed: {},
  busy: false,

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  num(value) {
    const n = Number(value);
    return Number.isFinite(n) ? n : 0;
  },

  // A stored quantity reads as people write it: 50.0000 -> 50, 2.5000 -> 2.5
  qtyText(value) {
    const s = String(value ?? "").trim();
    if (s === "" || s === "null" || s === "undefined") return "—";
    return s.replace(/,/g, "").replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, "");
  },

  // Quantities are summed on their digits, never as floating point: a total the table shows must be exact.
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

  // The planned quantity per unit: one map keyed by each line's own uom, so a unit can never be shown against
  // another unit's total. Summed on its digits at 4 places, never as a float.
  plannedTotals(lines) {
    const byUnit = new Map();
    lines.forEach((line) => {
      const unit = String(line.uom ?? "").trim().toUpperCase() || "(no unit)";
      const scaled = this.qtyScaled(line.planned_qty ?? line.planned ?? line.net ?? 0, 4);
      if (scaled === null) return;
      byUnit.set(unit, (byUnit.get(unit) || 0n) + scaled);
    });
    return [...byUnit.entries()]
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([unit, scaled]) => ({ unit, total: this.qtyFromScaled(scaled, 4) }));
  },

  when(iso) {
    if (!iso) return "—";
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return String(iso);
    const day = date.toLocaleDateString(AppConfig.currencyLocale, { day: "numeric", month: "short", year: "numeric" });
    if (!/T\d\d:\d\d/.test(String(iso))) return day;
    return `${day}, ${date.toLocaleTimeString(AppConfig.currencyLocale, { hour: "2-digit", minute: "2-digit" })}`;
  },

  levelName(level) {
    const n = Number(level);
    return this.LEVELS[n] || `Level ${level}`;
  },

  statusOf(run) {
    const key = String(run?.status || "done").toLowerCase();
    return this.STATUS[key] || { label: key || "Done", badge: "badge-neutral" };
  },

  lines() {
    return Array.isArray(this.run?.lines) ? this.run.lines : [];
  },

  async render(container, params) {
    this.runNo = this.runId(params);
    this.run = null;
    this.releaseResult = null;
    this.collapsed = {};
    this.busy = false;
    container.innerHTML = `
      <div class="page-header">
        <h1>MRP</h1>
        <p>The production plan exploded through the bills of materials, netted against stock and incoming orders.</p>
      </div>
      <div id="mrpPlan"></div>
      <div id="mrpNote"></div>
      <div id="mrpTop" class="panel" style="margin-bottom:12px;"><div class="empty-state">Loading…</div></div>
      <div id="mrpMain"><div class="empty-state">Loading…</div></div>
      <div class="panel" style="margin-top:12px;">
        <div class="panel-title">Run history</div>
        <div id="mrpHistory"><div class="empty-state">Loading…</div></div>
      </div>
    `;
    await this.load();
  },

  note(html) {
    const box = document.getElementById("mrpNote");
    if (box) box.innerHTML = html ? `<div class="panel" style="margin-bottom:12px;font-size:12.5px;">${html}</div>` : "";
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
    try {
      this.runs = await API.getJSON("/api/mrp/runs");
    } catch {
      this.runs = null;
    }
    if (!document.getElementById("mrpMain")) return; // the person has already gone to another page
    if (this.runs === null) {
      document.getElementById("mrpTop").innerHTML = "";
      document.getElementById("mrpMain").innerHTML = `<div class="empty-state">Couldn't load the MRP runs. Reload the page to try again.</div>`;
      document.getElementById("mrpHistory").innerHTML = `<div class="empty-state">Couldn't load the runs.</div>`;
      return;
    }
    const list = Array.isArray(this.runs) ? this.runs : [];
    if (!list.length) {
      this.run = null;
      this.drawTop();
      document.getElementById("mrpMain").innerHTML = `<div class="empty-state">No MRP run yet. Run MRP to explode the production plan through the bills of materials.</div>`;
      this.drawHistory();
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
      this.drawTop();
      document.getElementById("mrpMain").innerHTML = `<div class="empty-state">Couldn't load run ${this.esc(summary.no)}.</div>`;
      this.drawHistory();
      return;
    }
    // the list row knows who ran it and how many were short; the run itself knows the lines
    this.run = { ...summary, ...detail, by: detail.by || summary.by || "", short: detail.short ?? summary.short };
    this.runNo = this.run.no || summary.no;
    this.drawTop();
    this.drawMain();
    this.drawHistory();
    if (typeof FlowStrip !== "undefined" && FlowStrip.planFor && this.runNo) {
      FlowStrip.planFor("mrp", this.runNo, "mrpPlan");
    }
  },

  // ---------- the top bar: Run MRP, the plan it used, the run's number, when and by whom ----------

  planOrders() {
    const parameters = this.run?.parameters || {};
    const given = parameters.orders || parameters.production_orders || parameters.plan_orders;
    if (Array.isArray(given) && given.length) {
      return given.map((order) => (typeof order === "string" ? { order_no: order } : order || {}));
    }
    // fall back to the orders at the top of the explosion the run kept
    return this.lines()
      .filter((line) => !line.pegged_parent)
      .map((line) => ({
        order_no: line.pegged_order_no,
        product_code: line.item_code,
        item_name: line.item_name,
        qty: line.gross,
        uom: line.uom,
        need_by: line.need_date,
      }));
  },

  planOrderText(order) {
    const code = order.product_code || order.item_code || order.item || "";
    const qty = order.qty ?? order.gross ?? order.quantity;
    const due = order.need_by || order.need_date;
    const parts = [];
    if (order.order_no || order.order) parts.push(`<strong>${this.esc(order.order_no || order.order)}</strong>`);
    if (code) parts.push(`${this.esc(code)}${qty !== undefined && qty !== null ? ` × ${this.esc(this.qtyText(qty))} ${this.esc(order.uom || "")}`.trimEnd() : ""}`);
    if (due) parts.push(`due ${formatDate(due)}`);
    return parts.length ? parts.join(" · ") : "an order the ERP sent";
  },

  drawTop() {
    const box = document.getElementById("mrpTop");
    if (!box) return;
    const canRun = typeof Auth !== "undefined" && Auth.can("mrp.run");
    const run = this.run;
    const runButton = canRun
      ? `<button type="button" class="btn btn-primary" id="mrpRunBtn"${this.busy ? " disabled" : ""}>${this.busy ? "Running MRP…" : "Run MRP"}</button>`
      : `<span class="cell-muted">Only a planner or an administrator may run MRP.</span>`;
    const meta = run
      ? `<div style="display:flex;gap:16px;flex-wrap:wrap;font-size:12.5px;margin-top:10px;">
           <span><span class="cell-muted">Run</span> <strong>${this.esc(run.no)}</strong></span>
           <span><span class="cell-muted">When</span> ${this.esc(this.when(run.run_at))}</span>
           <span><span class="cell-muted">By</span> ${this.esc(run.by || "—")}</span>
           <span><span class="cell-muted">Status</span> <span class="badge ${this.statusOf(run).badge}">${this.esc(this.statusOf(run).label)}</span></span>
         </div>`
      : `<div class="cell-muted" style="font-size:12.5px;margin-top:10px;">No run yet.</div>`;
    const orders = run ? this.planOrders() : [];
    const orderList = orders.length
      ? orders.map((order) => `<li style="margin:2px 0;">${this.planOrderText(order)}</li>`).join("")
      : `<li style="margin:2px 0;" class="cell-muted">the orders are not named on the run</li>`;
    box.innerHTML = `
      <div style="display:flex;gap:12px;align-items:flex-start;justify-content:space-between;flex-wrap:wrap;">
        <div>
          <div class="panel-title" style="margin:0;">${run ? `Run ${this.esc(run.no)}` : "MRP run"}</div>
          <p class="cell-muted" style="margin:2px 0 0;font-size:12.5px;">Every run replaces the last: a new run supersedes the one before it.</p>
        </div>
        ${runButton}
      </div>
      ${meta}
      <div style="margin-top:10px;">
        <div class="stat-label" style="margin-bottom:4px;">The plan's orders it used</div>
        <ul style="margin:0;padding-left:18px;font-size:12.5px;">${orderList}</ul>
      </div>`;
    const button = document.getElementById("mrpRunBtn");
    if (button) button.addEventListener("click", () => this.runMrp());
  },

  async runMrp() {
    if (this.busy) return;
    this.busy = true;
    this.note("");
    this.drawTop();
    const res = await API.postJSON("/api/mrp/run", {});
    this.busy = false;
    if (!res.ok) {
      this.note(this.esc(res.data.detail || "MRP did not run."));
      this.drawTop();
      return;
    }
    const result = res.data || {};
    const no = result.no;
    if (!no) {
      this.note("MRP ran but the run's number did not come back. Reload the page to see it.");
      await this.load();
      return;
    }
    this.runNo = no;
    await this.load();
    const lines = Array.isArray(result.lines) ? result.lines : this.lines();
    const buy = lines.filter((line) => String(line.make_or_buy || "").toLowerCase() !== "make");
    const short = buy.filter((line) => this.num(line.net) > 0).length;
    const plannedOrders = lines.filter(
      (line) => String(line.make_or_buy || "").toLowerCase() === "make" && this.num(line.net) > 0,
    ).length;
    this.note(
      `${this.esc(no)} run: ${plural(lines.length, "item")}, ${plural(short, "buy item")} short${plannedOrders ? `, ${plural(plannedOrders, "planned production order")}` : ""}.`,
    );
  },

  // ---------- the rest of the screen, one part at a time ----------

  drawMain() {
    const box = document.getElementById("mrpMain");
    if (!box) return;
    box.innerHTML = `<div id="mrpTree" style="margin-bottom:12px;"></div><div id="mrpSummary" style="margin-bottom:12px;"></div><div id="mrpTable"></div><div id="mrpRelease" style="margin-top:12px;"></div>`;
    this.drawTree();
    this.drawSummary();
    this.drawTable();
    this.drawRelease();
  },

  // The nearest parent first, then its own parent: a bought part knows the sub-assembly and the pump above it.
  parentChain(code) {
    const byCode = new Map(this.lines().map((line) => [String(line.item_code), line]));
    const chain = [];
    const seen = new Set([String(code)]);
    let current = byCode.get(String(code));
    while (current && current.pegged_parent && byCode.has(String(current.pegged_parent)) && !seen.has(String(current.pegged_parent))) {
      seen.add(String(current.pegged_parent));
      chain.push(String(current.pegged_parent));
      current = byCode.get(String(current.pegged_parent));
    }
    return chain;
  },

  // The lines by level, and inside a level by the parent that asked for them: a bill of materials, not a flat list.
  explosion() {
    const levels = new Map();
    this.lines().forEach((line) => {
      const level = Number(line.level ?? 0);
      if (!levels.has(level)) levels.set(level, new Map());
      const groups = levels.get(level);
      const parent = line.pegged_parent ? String(line.pegged_parent) : "";
      if (!groups.has(parent)) groups.set(parent, []);
      groups.get(parent).push(line);
    });
    return [...levels.entries()]
      .sort((a, b) => a[0] - b[0])
      .map(([level, groups]) => ({
        level,
        groups: [...groups.entries()]
          .map(([parent, items]) => ({ parent, items: items.slice().sort((a, b) => String(a.item_code).localeCompare(String(b.item_code))) }))
          .sort((a, b) => a.parent.localeCompare(b.parent)),
      }));
  },

  drawTree() {
    const box = document.getElementById("mrpTree");
    if (!box) return;
    if (!this.lines().length) {
      box.innerHTML = `<div class="empty-state">This run has no lines.</div>`;
      return;
    }
    const sections = this.explosion().map((section) => this.levelSection(section)).join("");
    box.innerHTML = `
      <p class="cell-muted" style="margin:0 0 8px;font-size:12.5px;">The explosion, level by level, each item under the parent that asked for it.</p>
      ${sections}`;
    box.querySelectorAll("[data-level]").forEach((button) => {
      button.addEventListener("click", () => {
        const level = button.dataset.level;
        this.collapsed[level] = !this.collapsed[level];
        this.drawTree();
      });
    });
  },

  levelSection(section) {
    const key = String(section.level);
    const collapsed = !!this.collapsed[key];
    const count = section.groups.reduce((total, group) => total + group.items.length, 0);
    const short = section.groups.reduce(
      (total, group) => total + group.items.filter((line) => String(line.make_or_buy || "").toLowerCase() !== "make" && this.num(line.net) > 0).length,
      0,
    );
    const body = collapsed
      ? ""
      : section.groups.map((group) => this.parentGroup(group, section.level)).join("");
    return `
      <div class="panel" style="margin-bottom:10px;">
        <button type="button" class="btn btn-ghost btn-sm" data-level="${this.esc(key)}" aria-expanded="${collapsed ? "false" : "true"}"
                style="width:100%;justify-content:space-between;padding:0;min-height:26px;">
          <span style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <i class="ti ti-${collapsed ? "chevron-right" : "chevron-down"}"></i>
            <span style="font-weight:600;">Level ${this.esc(section.level)} · ${this.esc(this.levelName(section.level))}</span>
            <span class="cell-muted" style="font-weight:400;">${plural(count, "item")}${short ? ` · ${this.esc(short)} short` : ""}</span>
          </span>
          <span class="cell-muted" style="font-weight:400;">${collapsed ? "show" : "hide"}</span>
        </button>
        ${body}
      </div>`;
  },

  parentGroup(group, level) {
    const heading = group.parent
      ? `<div class="cell-muted" style="font-size:11.5px;margin:8px 0 2px;">Under <strong style="color:var(--color-text-secondary);">${this.esc(group.parent)}</strong></div>`
      : `<div class="cell-muted" style="font-size:11.5px;margin:8px 0 2px;">${Number(level) === 0 ? "Asked for by the production plan" : "No parent recorded"}</div>`;
    return `${heading}
      <div style="border-left:2px solid var(--color-border);padding-left:12px;">
        ${group.items.map((line) => this.treeNode(line)).join("")}
      </div>`;
  },

  treeNode(line) {
    const make = String(line.make_or_buy || "").toLowerCase() === "make";
    const chain = this.parentChain(line.item_code);
    const ancestors = chain.slice(1);
    const net = this.num(line.net);
    const planned = line.planned_qty ?? line.planned;
    const pegged = line.pegged_parent
      ? `Pegged to <strong>${this.esc(line.pegged_parent)}</strong>${ancestors.length ? ` for ${ancestors.map((code) => this.esc(code)).join(" › ")}` : ""}`
      : "Top of the explosion";
    const figures = [
      `need by ${formatDate(line.need_date)}`,
      `gross ${this.esc(this.qtyText(line.gross))}`,
      net > 0
        ? make
          ? `net ${this.esc(this.qtyText(line.net))}`
          : `<strong style="color:var(--warning-text);">short ${this.esc(this.qtyText(line.net))}</strong>`
        : "covered by stock and incoming",
      planned !== undefined && planned !== null ? `planned ${this.esc(this.qtyText(planned))} ${this.esc(line.uom || "")}`.trimEnd() : "",
    ].filter(Boolean);
    return `
      <div style="display:flex;gap:10px;align-items:flex-start;padding:6px 0;border-bottom:1px solid var(--color-border);">
        <span aria-hidden="true" style="color:var(--color-border-strong);font-family:var(--font-code);font-size:12px;line-height:18px;">└─</span>
        <div style="flex:1;min-width:0;">
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <strong style="font-size:13px;">${this.esc(line.item_name || line.item_code)}</strong>
            <span class="cell-muted" style="font-size:11.5px;font-family:var(--font-code);">${this.esc(line.item_code)}</span>
            <span class="badge ${make ? "badge-sent" : "badge-neutral"}">${make ? "MAKE" : "BUY"}</span>
          </div>
          <div class="cell-muted" style="font-size:11.5px;margin-top:2px;">${pegged}${line.pegged_order_no ? ` · order ${this.esc(line.pegged_order_no)}` : ""}</div>
          <div class="cell-muted" style="font-size:11.5px;">${figures.join(" · ")}</div>
        </div>
      </div>`;
  },

  drawSummary() {
    const box = document.getElementById("mrpSummary");
    if (!box) return;
    const lines = this.lines();
    if (!lines.length) {
      box.innerHTML = "";
      return;
    }
    // a shortage is something to buy; a MAKE item that is short becomes a planned production order
    const make = lines.filter((line) => String(line.make_or_buy || "").toLowerCase() === "make");
    const buy = lines.filter((line) => String(line.make_or_buy || "").toLowerCase() !== "make");
    const plannedOrders = make.filter((line) => this.num(line.net) > 0).length;
    const short = buy.filter((line) => this.num(line.net) > 0).length;
    const totals = this.plannedTotals(lines);
    const plannedValue = totals.length
      ? totals.map((total) => `<div style="font-size:20px;line-height:1.35;">${this.esc(total.total)} <span class="cell-muted" style="font-size:12px;">${this.esc(total.unit)}</span></div>`).join("")
      : `<div class="stat-value" style="font-size:20px;">—</div>`;
    box.innerHTML = `
      <div class="stat-grid" style="grid-template-columns:repeat(auto-fit,minmax(150px,1fr));margin-bottom:0;">
        <div class="stat-card"><div class="stat-label">Items</div><div class="stat-value" style="font-size:20px;">${lines.length}</div><div class="cell-muted">in the explosion</div></div>
        <div class="stat-card"><div class="stat-label">Make</div><div class="stat-value" style="font-size:20px;">${make.length}</div><div class="cell-muted">planned production orders</div></div>
        <div class="stat-card"><div class="stat-label">Buy</div><div class="stat-value" style="font-size:20px;">${buy.length}</div><div class="cell-muted">to buy</div></div>
        <div class="stat-card"${short ? ` style="border-color:var(--color-warning);"` : ""}>
          <div class="stat-label">Short</div>
          <div class="stat-value" style="font-size:20px;${short ? "color:var(--warning-text);" : ""}">${short}</div>
          <div class="cell-muted">to buy</div>
          ${plannedOrders ? `<div class="cell-muted" style="font-size:11.5px;">${plural(plannedOrders, "planned production order")}</div>` : ""}
        </div>
        <div class="stat-card"><div class="stat-label">Planned quantity</div>${plannedValue}<div class="cell-muted">all items, by unit</div></div>
      </div>`;
  },

  sortedLines() {
    return this.lines()
      .slice()
      .sort((a, b) => this.num(a.level) - this.num(b.level) || String(a.item_code).localeCompare(String(b.item_code)));
  },

  drawTable() {
    const box = document.getElementById("mrpTable");
    if (!box) return;
    const lines = this.sortedLines();
    if (!lines.length) {
      box.innerHTML = `<div class="empty-state">No items to net. The run found no confirmed order for its lines.</div>`;
      return;
    }
    const released = String(this.run?.status || "").toLowerCase() === "released";
    const amber = "background:var(--warning-bg);color:var(--warning-text);font-weight:600;";
    const rows = lines
      .map((line) => {
        const make = String(line.make_or_buy || "").toLowerCase() === "make";
        const net = this.num(line.net);
        const planned = line.planned_qty ?? line.planned;
        const note = make
          ? "Planned production order"
          : released
            ? "Released to the store check"
            : "To buy, request on release";
        const pegged = line.pegged_parent
          ? `${this.esc(line.pegged_parent)}${line.pegged_order_no ? `<div class="cell-muted" style="font-size:11px;">${this.esc(line.pegged_order_no)}</div>` : ""}`
          : `<span class="cell-muted">the plan</span>`;
        return `<tr>
          <td>${this.esc(line.item_name || line.item_code)}<div class="cell-muted" style="font-size:11px;font-family:var(--font-code);">${this.esc(line.item_code)}</div></td>
          <td class="cell-muted">${this.esc(line.level ?? "—")}</td>
          <td><span class="badge ${make ? "badge-sent" : "badge-neutral"}">${make ? "MAKE" : "BUY"}</span></td>
          <td style="white-space:nowrap;">${formatDate(line.need_date)}</td>
          <td class="num">${this.esc(this.qtyText(line.gross))}</td>
          <td class="num">${this.esc(this.qtyText(line.on_hand))}</td>
          <td class="num">${this.esc(this.qtyText(line.incoming))}</td>
          <td class="num">${this.esc(this.qtyText(line.safety))}</td>
          <td class="num"${net > 0 ? ` style="${amber}"` : ""}>${net > 0 ? `<strong>${this.esc(this.qtyText(line.net))}</strong>` : `<span class="cell-muted">${this.esc(this.qtyText(line.net))}</span>`}</td>
          <td class="num" style="white-space:nowrap;">${this.esc(this.qtyText(planned))} <span class="cell-muted">${this.esc(line.uom || "")}</span>
            <div class="cell-muted" style="font-size:11px;">${this.esc(note)}</div></td>
          <td style="white-space:nowrap;">${formatDate(line.order_by)}</td>
          <td>${pegged}</td>
        </tr>`;
      })
      .join("");
    box.innerHTML = `
      <div style="margin-bottom:8px;">
        <div class="panel-title" style="margin:0;">Netting</div>
        <p class="cell-muted" style="margin:2px 0 0;font-size:12.5px;">Stock and the incoming orders that arrive by the need date cover the gross need; what is left is short and gets a planned order at the order-by date.</p>
      </div>
      <div class="table-wrap" style="overflow-x:auto;">
        <table class="data-table" style="min-width:1080px;">
          <thead><tr>
            <th>ITEM</th><th>LEVEL</th><th>MAKE/BUY</th><th>NEED BY</th><th class="num">GROSS</th><th class="num">STOCK</th>
            <th class="num">INCOMING</th><th class="num">SAFETY</th><th class="num">NET</th><th class="num">PLANNED</th>
            <th>ORDER BY</th><th>PEGGED TO</th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`;
  },

  noOf(entry) {
    if (entry === null || entry === undefined) return "";
    if (typeof entry === "string" || typeof entry === "number") return String(entry);
    return String(entry.no || entry.mr_no || entry.check_no || entry.number || "");
  },

  releaseLinks(entries, prefix) {
    const seen = new Set();
    return (Array.isArray(entries) ? entries : [])
      .map((entry) => this.noOf(entry))
      .filter((no) => {
        if (!no || seen.has(no)) return false;
        seen.add(no);
        return true;
      })
      .map((no) => `<a href="#/${prefix}/${encodeURIComponent(no)}">${this.esc(no)}</a>`)
      .join(", ");
  },

  drawRelease() {
    const box = document.getElementById("mrpRelease");
    if (!box) return;
    if (!this.run) {
      box.innerHTML = "";
      return;
    }
    const run = this.run;
    const status = String(run.status || "done").toLowerCase();
    const releasedAt = run.released_at;
    const released = status === "released" || !!releasedAt;
    const superseded = status === "superseded";
    const buyShort = this.lines().filter(
      (line) => String(line.make_or_buy || "").toLowerCase() !== "make" && this.num(line.net) > 0,
    ).length;
    const buy = this.lines().filter((line) => String(line.make_or_buy || "").toLowerCase() !== "make").length;
    const canRelease = typeof Auth !== "undefined" && Auth.can("mrp.release");
    const result = this.releaseResult && this.releaseResult.no === run.no ? this.releaseResult : null;
    // a run loaded again after its release may carry the numbers itself
    const fromRun = Array.isArray(run.material_requests) || Array.isArray(run.checks)
      ? { material_requests: run.material_requests || [], checks: run.checks || [], make: run.make || [] }
      : null;
    const made = result || fromRun;

    let action = "";
    let sentence = "";
    if (released) {
      sentence = `Already released${releasedAt ? ` on ${this.esc(this.when(releasedAt))}` : ""}: the buy items are material requests, and the store has a stock check from this run.`;
      action = `<span class="btn btn-primary" aria-disabled="true" style="opacity:0.5;cursor:not-allowed;">Release buy items to the store check</span>`;
    } else if (superseded) {
      sentence = "This run was superseded by a later one. Release the latest run instead.";
      action = `<span class="btn btn-primary" aria-disabled="true" style="opacity:0.5;cursor:not-allowed;">Release buy items to the store check</span>`;
    } else if (!buy) {
      sentence = "This run has no buy items: everything it needs is made or covered.";
      action = `<span class="btn btn-primary" aria-disabled="true" style="opacity:0.5;cursor:not-allowed;">Release buy items to the store check</span>`;
    } else if (!buyShort) {
      sentence = `All ${plural(buy, "buy item")} are covered by stock and incoming orders: there is nothing to release.`;
      action = `<span class="btn btn-primary" aria-disabled="true" style="opacity:0.5;cursor:not-allowed;">Release buy items to the store check</span>`;
    } else if (!canRelease) {
      sentence = "Only a planner or an administrator may release a run to the store check.";
      action = `<span class="btn btn-primary" aria-disabled="true" style="opacity:0.5;cursor:not-allowed;">Release buy items to the store check</span>`;
    } else {
      sentence = `${plural(buyShort, "buy item")} short in ${this.esc(run.no)}, ready to hand to the store.`;
      action = `<button type="button" class="btn btn-primary" id="mrpReleaseBtn"${this.busy ? " disabled" : ""}>${this.busy ? "Releasing…" : "Release buy items to the store check"}</button>`;
    }

    const numbers = made
      ? `<div class="panel" style="margin-top:10px;font-size:12.5px;">
           <div class="panel-title" style="margin-bottom:6px;">What release made</div>
           <div>Material requests: ${this.releaseLinks(made.material_requests, "requisitions") || `<span class="cell-muted">none raised</span>`}</div>
           <div>Stock checks for the storekeeper: ${this.releaseLinks(made.checks, "store-check") || `<span class="cell-muted">none proposed</span>`}</div>
           ${Array.isArray(made.make) && made.make.length ? `<div>${plural(made.make.length, "make item")} stays a planned production order.</div>` : ""}
         </div>`
      : "";

    box.innerHTML = `
      <div class="panel">
        <div style="display:flex;gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap;">
          <div>
            <div class="panel-title" style="margin:0;">Release to the store check</div>
            <p class="cell-muted" style="margin:2px 0 0;font-size:12.5px;">${sentence}</p>
          </div>
          ${action}
        </div>
        <div id="mrpReleaseConfirm"></div>
        ${numbers}
      </div>`;

    const button = document.getElementById("mrpReleaseBtn");
    if (button) button.addEventListener("click", () => this.confirmRelease(run.no, buyShort));
  },

  confirmRelease(no, buyShort) {
    const box = document.getElementById("mrpReleaseConfirm");
    if (!box) return;
    box.innerHTML = `
      <div class="panel" style="margin-top:10px;border-color:var(--color-warning);">
        <p style="margin:0 0 10px;font-size:12.5px;">Release the buy items from ${this.esc(no)} to the store check? Each short buy item becomes a material request line, and the storekeeper gets a stock check proposal to confirm. Nothing is set aside and nothing is bought until the storekeeper confirms.</p>
        <div class="btn-row">
          <button type="button" class="btn btn-primary btn-sm" id="mrpReleaseGo">Yes, release ${plural(buyShort, "buy item")}</button>
          <button type="button" class="btn btn-sm" id="mrpReleaseCancel">Cancel</button>
        </div>
      </div>`;
    document.getElementById("mrpReleaseCancel").addEventListener("click", () => {
      box.innerHTML = "";
    });
    document.getElementById("mrpReleaseGo").addEventListener("click", () => this.release(no));
  },

  async release(no) {
    if (this.busy) return;
    this.busy = true;
    this.note("");
    this.drawRelease();
    const res = await API.postJSON(`/api/mrp/runs/${encodeURIComponent(no)}/release`, {});
    this.busy = false;
    if (!res.ok) {
      this.note(this.esc(res.data.detail || "The run was not released."));
      this.drawRelease();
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
    const requests = this.releaseLinks(this.releaseResult.material_requests, "requisitions");
    const checks = this.releaseLinks(this.releaseResult.checks, "store-check");
    this.note(
      `Released ${this.esc(no)}. ` +
        (requests ? `Material requests: ${requests}. ` : "") +
        (checks ? `Stock checks for the storekeeper: ${checks}.` : ""),
    );
  },

  countOf(value) {
    if (Array.isArray(value)) return value.length;
    const n = Number(value);
    return Number.isFinite(n) ? n : 0;
  },

  drawHistory() {
    const box = document.getElementById("mrpHistory");
    if (!box) return;
    if (this.runs === null) {
      box.innerHTML = `<div class="empty-state">Couldn't load the runs.</div>`;
      return;
    }
    const rows = Array.isArray(this.runs) ? this.runs : [];
    if (!rows.length) {
      box.innerHTML = `<div class="empty-state">No runs yet. The first run's history appears here.</div>`;
      return;
    }
    box.innerHTML = `
      <table class="data-table">
        <thead><tr><th>NUMBER</th><th>WHEN</th><th>LINES</th><th class="num">NET &gt; 0</th><th>STATUS</th></tr></thead>
        <tbody>
          ${rows
            .map((run) => {
              const status = this.statusOf(run);
              const current = run.no === this.runNo;
              return `<tr data-id="${this.esc(run.no)}"${current ? ` style="background:var(--color-primary-soft);"` : ""}>
                <td><a href="#/mrp/${encodeURIComponent(run.no)}">${this.esc(run.no)}</a>${current ? ` <span class="cell-muted" style="font-size:11px;">on screen</span>` : ""}</td>
                <td>${this.esc(this.when(run.run_at))}${run.by ? `<div class="cell-muted" style="font-size:11px;">${this.esc(run.by)}</div>` : ""}</td>
                <td>${this.countOf(run.lines)}</td>
                <td class="num">${this.countOf(run.short)}</td>
                <td><span class="badge ${status.badge}">${this.esc(status.label)}</span>${run.released_at ? `<div class="cell-muted" style="font-size:11px;">released ${formatDate(run.released_at)}</div>` : ""}</td>
              </tr>`;
            })
            .join("")}
        </tbody>
      </table>`;
    box.querySelectorAll("tbody tr[data-id]").forEach((row) => {
      row.addEventListener("click", (event) => {
        if (event.target.closest("a")) return;
        window.location.hash = `#/mrp/${encodeURIComponent(row.dataset.id)}`;
      });
    });
  },
};
