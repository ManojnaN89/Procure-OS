/**
 * Dashboard: the whole application at a glance, every detail one click away. A greeting, five key figures, the flow in
 * one row, the one thing that needs this person now, and only the notices that are really waiting; the company figures
 * stay folded at the bottom. My work owns the task table and its actions, Exceptions the stuck cases.
 *
 * A13a kit: .page-header/.page-actions, .kpi/.stat-grid, .card, .flow-step, .attention-row, UI.kpi/UI.card/
 * UI.emptyState/UI.loadingState/UI.errorState. Figures come from /api/dashboard and /api/control-tower, the work summary
 * from /api/workspace, and notices from /api/notifications. Nothing on this page changes a record.
 */
const Dashboard = {
  mounted: false,
  analyticsLoaded: false,

  // One line, no paragraph: a plain greeting (no time of day: the browser's clock is not India's) and the company.
  greeting() {
    const me = (typeof Auth !== "undefined" && Auth.me) || {};
    const first = String(me.display_name || "").trim().split(/\s+/)[0];
    return first ? `Good day, ${first}` : "Good day";
  },

  async render(container) {
    this.mounted = true;
    this.analyticsLoaded = false;
    const me = (typeof Auth !== "undefined" && Auth.me) || {};
    const canRaise = typeof Auth !== "undefined" && Auth.can("request.create");
    container.innerHTML = `
      <div class="page-header page-header-row">
        <h1 class="u-m-0">${escapeHtml(this.greeting())}<span class="muted u-text-sm"> · ${escapeHtml(me.tenant_name || "Your company")}</span></h1>
        <div class="page-actions">
          ${canRaise ? `<a class="btn btn-primary" href="#/requisitions/new"><i class="ti ti-plus" aria-hidden="true"></i>New request</a>` : ""}
        </div>
      </div>

      <section class="stat-grid" id="dashKpis" aria-label="The company at a glance">${UI.loadingState(2, "Loading the figures…")}</section>

      <section class="card" aria-labelledby="flowTitle">
        <div class="card-head">
          <div><h2 class="card-title" id="flowTitle">The flow at a glance</h2></div>
          <div class="card-actions"><a class="btn btn-sm" href="#/control-tower">Control tower</a></div>
        </div>
        <div class="card-body" id="stageRow">${UI.loadingState(2, "Loading where things stand…")}</div>
      </section>

      <section class="card u-mt-4" aria-labelledby="needsYouTitle">
        <div class="card-head">
          <div><h2 class="card-title" id="needsYouTitle">Needs you</h2></div>
          <div class="card-actions"><a class="btn btn-sm" href="#/my-work">See all in My work</a></div>
        </div>
        <div class="card-body" id="myWork">${UI.loadingState(2, "Loading what waits on you…")}</div>
      </section>

      <section class="card u-mt-4" id="attentionPanel">
        <div class="card-head">
          <div><h2 class="card-title">Notifications</h2></div>
          <div class="card-actions">
            <a class="btn btn-sm" href="#/notification-history">All notifications</a>
          </div>
        </div>
        <div class="card-body" id="attentionList">${UI.loadingState(2, "Loading the notifications…")}</div>
      </section>

      <details class="cx-collapse u-mt-4" id="analytics">
        <summary>The company in figures<span class="cx-meta">The requests by state and the spend by category</span><span class="cx-show">Show</span></summary>
        <div class="cx-collapse-body" id="figuresBody">
          <div class="two-col">
            <div><h3 class="card-title u-mb-2">Requests by state</h3><div id="reqStatusBlock"></div></div>
            <div><h3 class="card-title u-mb-2">Ordered by category (goods, before tax)</h3><div id="spendBlock"></div></div>
          </div>
        </div>
      </details>`;
    document.getElementById("analytics").addEventListener("toggle", (e) => {
      if (e.target.open && !this.analyticsLoaded) {
        this.analyticsLoaded = true;
        ["reqStatusBlock", "spendBlock"].forEach((id) => {
          const box = document.getElementById(id);
          if (box) box.innerHTML = UI.loadingState(3, "Loading the company figures…");
        });
        this.load();
      }
    });
    this.loadOverview();
    this.loadWork();
    await this.loadAttention();
  },

  // The row's amount and words, split as My work reads them; the amount is the server's, only formatted here.
  facts(sub) {
    if (typeof WorkspaceView === "undefined") return { value: "", note: String(sub || "") };
    return WorkspaceView.rowFacts(sub);
  },

  shorten(text, max) {
    const s = String(text || "").trim();
    return s.length > max ? `${s.slice(0, max - 1).trimEnd()}…` : s;
  },

  // One line, never the queue: the count the workspace sends and the first item, which My work itself puts first.
  // The full list stays in My work, one click away.
  async loadWork() {
    const box = document.getElementById("myWork");
    if (!box) return;
    let w;
    try {
      w = await API.getJSON("/api/workspace");
    } catch {
      if (document.body.contains(box)) box.innerHTML = UI.errorState({ title: "Your work could not load", text: "Reload the page; if it still fails, tell your administrator." });
      return;
    }
    if (!document.body.contains(box)) return; // the person has already gone to another page
    const sections = (w.sections || []).filter((s) => Number(s.count) > 0);
    const sent = w.total === null || w.total === undefined ? NaN : Number(w.total);
    const total = Number.isFinite(sent) ? sent : sections.reduce((n, s) => n + (Number(s.count) || 0), 0);
    const viewing = (w.roles || []).join() === "Admin" && !!w.flow; // the administrator only watches
    if (!sections.length || !total) {
      box.innerHTML = `<p class="u-m-0 muted">${viewing ? "Nothing is in the flow now." : "Nothing is waiting for you now."}</p>`;
      return;
    }
    const first = sections.find((s) => (s.rows || []).length);
    const row = first ? first.rows[0] : null;
    const { value, note } = row ? this.facts(row.sub) : { value: "", note: "" };
    const said = value || this.shorten(note, 90);
    box.innerHTML = `<p class="u-m-0"><strong>${escapeHtml(plural(total, "item"))}</strong> ${viewing ? "in the flow" : "waiting"}${row ? ` · start with <a href="${escapeHtml(row.link || first.link || "#/my-work")}">${escapeHtml(row.label || row.id || "Open")}</a>${said ? ` <span class="muted">· ${escapeHtml(said)}</span>` : ""}` : ""}</p>`;
  },

  // The five key figures of the whole company and the page that owns each; no delta, no share (the API sends neither).
  // figures(d) below is the control tower's headline set and stays as it is.
  kpiTiles(d) {
    if (d.company_figures === false) {
      // outside the flow's roles the server sends only the request counts: show those, never an empty company figure
      return `<div class="stat-grid">
        ${UI.kpi({ label: "Requests waiting", value: String(d.pending_requisitions ?? 0), href: "#/requisitions" })}
        ${UI.kpi({ label: "Approved requests", value: String(d.approved_requisitions ?? 0), href: "#/requisitions" })}
        ${UI.kpi({ label: "Drafts", value: String(d.draft_requisitions ?? 0), href: "#/requisitions" })}
      </div>`;
    }
    const tiles = [
      UI.kpi({ label: "Requests waiting", value: String(d.pending_requisitions), href: "#/requisitions" }),
      UI.kpi({ label: "Quotations open", value: String(d.open_rfqs), href: "#/rfqs" }),
      UI.kpi({ label: "Purchase orders", value: String(d.purchase_orders), sub: formatCurrency(d.total_po_value), href: "#/purchase-orders" }),
      UI.kpi({ label: "Invoices blocked", value: String(d.blocked_invoices), href: "#/invoices", tone: Number(d.blocked_invoices) > 0 ? "danger" : "" }),
      UI.kpi({ label: "Invoices to pay", value: String(d.invoices_to_pay), href: "#/payments" }),
    ];
    const quiet = ["pending_requisitions", "open_rfqs", "purchase_orders", "blocked_invoices", "invoices_to_pay"]
      .every((key) => !Number(d[key])) && !Number(d.total_po_value);
    return `<div class="stat-grid">${tiles.join("")}</div>
      ${quiet ? `<p class="cell-muted u-mt-2">Nothing has been raised, ordered or paid yet.</p>` : ""}`;
  },

  // The flow in one row of small figures, each linking to its page: order to paid. The counts are the control tower's
  // stage counts grouped; the paid figure is the dashboard's own total. No money is worked out here, only formatted.
  stageStrip(t, d) {
    const stages = t.stages || [];
    const count = (...keys) => keys.reduce((n, key) => {
      const found = stages.find((s) => s.stage === key);
      return n + (found ? Number(found.count) || 0 : 0);
    }, 0);
    const title = (key, fallback) => (stages.find((s) => s.stage === key) || {}).title || fallback;
    const orders = count("po_approval", "po_sent");
    const goods = count("awaiting_receipt");
    const unbilled = count("awaiting_invoice");
    const toPay = count("awaiting_payment");
    const paid = d ? Number(d.paid_total) : null;
    if (!orders && !goods && !unbilled && !toPay && !paid) {
      return UI.emptyState({
        title: "Nothing is in the flow now",
        text: "Requests, orders, receipts and invoices appear here as they move from one stage to the next.",
        icon: "ti-checks",
        compact: true,
      });
    }
    const step = (href, n, label) => `<a class="flow-step${n ? " has" : ""}" href="${href}"><span class="n">${escapeHtml(String(n))}</span><span>${escapeHtml(label)}</span></a>`;
    return `<div class="flow-steps u-mb-0">
        ${step("#/control-tower", orders, "Orders being approved or sent")}
        ${step("#/control-tower", goods, title("awaiting_receipt", "Goods to come"))}
        ${step("#/control-tower", unbilled, title("awaiting_invoice", "Goods received, no invoice yet"))}
        ${step("#/control-tower", toPay, title("awaiting_payment", "Awaiting payment"))}
        <a class="flow-step${paid ? " has" : ""}" href="#/payments"><span class="n">${paid === null ? "—" : escapeHtml(formatCurrency(paid))}</span><span>Paid</span></a>
      </div>
      <p class="cell-muted u-mt-3">As of ${escapeHtml(formatDate(t.as_of))}. The <a href="#/control-tower">control tower</a> shows every stage, what it is worth and its oldest wait.</p>`;
  },

  // Both reads at once, each drawn only when it comes back; a failure says so in the place it would have filled.
  async loadOverview() {
    // The control tower is read only by the roles that run the flow; others get the request counts and no company figures.
    const towerRoles = ["po.approve", "payment.approve", "request.approve", "po.create", "payment.propose", "audit.view"];
    const seesTower = Auth.can(...towerRoles);
    const [dash, tower] = await Promise.allSettled([
      API.getDashboard(),
      seesTower ? API.getJSON("/api/control-tower") : Promise.reject(new Error("not for this role")),
    ]);
    const kpis = document.getElementById("dashKpis");
    if (!document.body.contains(kpis)) return;
    const d = dash.status === "fulfilled" ? dash.value : null;
    const t = tower.status === "fulfilled" ? tower.value : null;
    kpis.innerHTML = d
      ? this.kpiTiles(d)
      : UI.errorState({ title: "The company figures could not load", text: "Reload the page to try again." });
    const row = document.getElementById("stageRow");
    if (!document.body.contains(row)) return;
    row.innerHTML = t
      ? this.stageStrip(t, d)
      : !seesTower
        ? UI.emptyState({ title: "Where things stand is for the people who run the flow", text: "You see your own work on My work.", icon: "ti-lock", compact: true })
        : UI.errorState({
          title: "Where things stand could not load",
          text: "This view needs the control tower read. Reload the page, or open the control tower yourself.",
          action: `<a class="btn btn-sm" href="#/control-tower">Open the control tower</a>`,
        });
  },

  // The control tower's headline figures. Kept for ControlTowerView, which draws them as its own KPI row.
  figures(d) {
    return `<div class="stat-grid">
      ${UI.kpi({ label: "Ordered so far", value: formatCurrency(d.total_po_value), sub: `${plural(d.purchase_orders, "order")} placed`, href: "#/purchase-orders" })}
      ${UI.kpi({ label: "Paid so far", value: formatCurrency(d.paid_total), sub: d.invoices_to_pay ? `${plural(d.invoices_to_pay, "invoice")} still to pay` : "Nothing waits for payment", href: "#/payments" })}
      ${UI.kpi({ label: "Invoices blocked", value: String(d.blocked_invoices), sub: "held back by the match", href: "#/invoices", tone: d.blocked_invoices > 0 ? "danger" : "" })}
      ${UI.kpi({ label: "Quotations out", value: String(d.open_rfqs), sub: `${plural(d.vendors, "active supplier")}`, href: "#/rfqs" })}
    </div>`;
  },

  async load() {
    try {
      const d = await API.getDashboard();
      this.renderReqStatus(d);
      this.renderSpend(d);
    } catch {
      ["reqStatusBlock", "spendBlock"].forEach((id) => {
        const box = document.getElementById(id);
        if (box) box.innerHTML = UI.errorState({ title: "The figures could not load", text: "Reload the page to try again.", action: "" });
      });
    }
  },

  refreshIfMounted() {
    if (this.mounted && document.getElementById("stageRow")) {
      if (this.analyticsLoaded) this.load();
      this.loadOverview();
      this.loadWork();
      this.loadAttention();
    }
  },

  // Counts only: the screen draws no share of its own (a share is a figure the server does not send).
  renderReqStatus(d) {
    const el = document.getElementById("reqStatusBlock");
    if (!el) return;
    const rows = [
      ["Drafts and returned", d.draft_requisitions],
      ["Waiting for approval", d.pending_requisitions],
      ["Approved", d.approved_requisitions],
      ["Rejected", d.rejected_requisitions],
    ];
    if (!rows.some((r) => Number(r[1]) > 0)) {
      el.innerHTML = UI.emptyState({ title: "No requests yet", text: "A purchase request appears here once one is raised.", compact: true, icon: "ti-file-text" });
      return;
    }
    el.innerHTML = `<div class="progress-legend">${rows.map((r) => `<div class="row"><span>${escapeHtml(r[0])}</span><span>${escapeHtml(String(r[1] || 0))}</span></div>`).join("")}</div>`;
  },

  renderSpend(d) {
    const el = document.getElementById("spendBlock");
    if (!el) return;
    if (d.company_figures === false) {
      el.innerHTML = UI.emptyState({ title: "Spend is for the people who run the flow", text: "You see your own requests here.", icon: "ti-lock", compact: true });
      return;
    }
    const entries = Object.entries(d.spend_by_category || {});
    if (!entries.length) {
      el.innerHTML = UI.emptyState({ title: "Nothing has been ordered yet", text: "The spend by category appears once an order is made.", compact: true, icon: "ti-chart-pie" });
      return;
    }
    el.innerHTML = `<div class="progress-legend">${entries.map(([cat, val]) => `<div class="row">
        <span>${escapeHtml(cat)} <button type="button" class="btn btn-ghost btn-sm category-ask" data-category="${escapeHtml(cat)}" aria-label="${escapeHtml(`Ask the assistant about ${cat} spend`)}"><i class="ti ti-sparkles" aria-hidden="true"></i>Ask</button></span>
        <span>${escapeHtml(formatCurrency(val))}</span>
      </div>`).join("")}</div>`;
    el.querySelectorAll(".category-ask").forEach((btn) => btn.addEventListener("click", () => {
      if (typeof FloatingAssistant !== "undefined") FloatingAssistant.open();
      if (typeof Conversation !== "undefined") Conversation.send(`Tell me about ${btn.dataset.category} spend`);
    }));
  },

  TYPE_ICONS: {
    exception_flagged: "ti-alert-triangle",
    vendor_risk: "ti-building-store",
    stale_requisition: "ti-clock",
    budget_overrun: "ti-chart-bar",
    contract_expiring: "ti-file-certificate",
    alert: "ti-bell",
    task: "ti-checkbox",
  },

  async loadAttention() {
    const list = document.getElementById("attentionList");
    if (!list) return;
    let rows;
    try {
      // a task notice repeats what My work already lists, so only the other notifications are shown here
      rows = (await API.listNotifications({ unresolved_only: true, limit: 20 })).filter((n) => n.type !== "task");
    } catch {
      const panel = document.getElementById("attentionPanel");
      if (panel) panel.hidden = false;
      if (document.body.contains(list)) list.innerHTML = UI.errorState({ title: "The notifications could not load", text: "Reload the page to try again." });
      return;
    }
    if (!document.getElementById("attentionList")) return;
    const panel = document.getElementById("attentionPanel");
    if (panel) panel.hidden = false; // the same blocks for every role; an empty one says so
    if (!rows.length) {
      list.innerHTML = UI.emptyState({ title: "No notifications", text: "Nothing new has been sent to you.", compact: true });
      return;
    }
    list.innerHTML = `<div class="u-stack-sm">
      ${rows.slice(0, 3).map((n) => `
        <div class="attention-row" data-id="${escapeHtml(n.id)}" role="button" tabindex="0">
          <div class="attention-row-icon"><i class="ti ${this.TYPE_ICONS[n.type] || "ti-bell"}" aria-hidden="true"></i></div>
          <div class="attention-row-body">
            <div class="attention-row-msg">${escapeHtml(n.message)}</div>
          </div>
          <i class="ti ti-chevron-right attention-row-chevron" aria-hidden="true"></i>
        </div>`).join("")}
    </div>`;
    list.querySelectorAll(".attention-row").forEach((row) => {
      const open = () => {
        const n = rows.find((r) => String(r.id) === row.dataset.id);
        if (n) Notifications.handleClick(n);
      };
      row.addEventListener("click", open);
      row.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
    });
  },
};
