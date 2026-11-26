/**
 * Dashboard: the person's own work first, then where the purchases in progress stand and the company in figures.
 *
 * A13a kit: .page-header/.page-actions, .kpi, .card, .stack-card, .attention-row, .meter, UI.kpi/UI.card/UI.emptyState/
 * UI.loadingState/UI.errorState. Every figure comes from /api/control-tower, /api/dashboard and /api/notifications; the
 * block of work that waits on the person is drawn by WorkspaceView from /api/workspace.
 */
const Dashboard = {
  mounted: false,

  greeting() {
    const h = new Date().getHours();
    const part = h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
    const name = String((Auth.me && Auth.me.display_name) || "").trim();
    return name ? `${part}, ${name}` : part;
  },

  // The start page: what needs this person first, then where everything stands. Figures and charts are one click away.
  async render(container) {
    this.mounted = true;
    this.analyticsLoaded = false;
    const canRaise = typeof Auth !== "undefined" && Auth.can("request.create");
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>${escapeHtml(this.greeting())}</h1>
          <p>What needs you today, and where the purchases in progress stand.</p>
        </div>
        <div class="page-actions">
          ${canRaise ? `<a class="btn btn-primary" href="#/requisitions/new"><i class="ti ti-plus" aria-hidden="true"></i>New request</a>` : ""}
          <a class="btn btn-sm" href="#/control-tower"><i class="ti ti-chart-bar" aria-hidden="true"></i>Control tower</a>
        </div>
      </div>

      <div id="myWork"></div>

      <section class="card" style="margin-top:var(--space-5);">
        <div class="card-head">
          <div>
            <h2 class="card-title">Where things stand</h2>
            <p class="card-sub">What has been ordered and paid, and every case in the flow by stage: how many, what they are worth, and the longest wait in working days.</p>
          </div>
          <div class="card-actions"><a class="btn btn-sm" href="#/control-tower">Open the control tower</a></div>
        </div>
        <div class="card-body" id="stageRow">${UI.loadingState(3, "Loading where things stand…")}</div>
      </section>

      <section class="card" id="attentionPanel" style="margin-top:var(--space-4);display:none;">
        <div class="card-head">
          <div>
            <h2 class="card-title">Notices</h2>
            <p class="card-sub">What the system noticed: a stuck request, a budget nearly used, a contract near its end.</p>
          </div>
          <div class="card-actions">
            <span id="attentionBadges"></span>
            <a class="btn btn-sm" href="#/notification-history">All notifications</a>
          </div>
        </div>
        <div class="card-body" id="attentionList"></div>
      </section>

      <details class="card" id="analytics" style="margin-top:var(--space-4);">
        <summary class="card-head" style="cursor:pointer;list-style:none;">
          <div>
            <h2 class="card-title">The company in figures</h2>
            <p class="card-sub">The requests by state and the spend by category. Open to load.</p>
          </div>
          <span class="card-actions"><i class="ti ti-chevron-down" aria-hidden="true"></i></span>
        </summary>
        <div class="card-body" id="figuresBody">
          <div class="two-col">
            <div><h3 class="card-title" style="font-size:var(--text-md);">Requests by state</h3><div id="reqStatusBlock"></div></div>
            <div><h3 class="card-title" style="font-size:var(--text-md);">Ordered by category (goods, before tax)</h3><div id="spendBlock"></div></div>
          </div>
        </div>
      </details>`;
    if (typeof WorkspaceView !== "undefined") WorkspaceView.mount(document.getElementById("myWork"));
    document.getElementById("analytics").addEventListener("toggle", (e) => {
      if (e.target.open && !this.analyticsLoaded) { this.analyticsLoaded = true; this.load(); }
    });
    this.loadStages();
    await this.loadAttention();
  },

  async loadStages() {
    const row = document.getElementById("stageRow");
    if (!row) return;
    const [tower, dash] = await Promise.allSettled([
      API.getJSON("/api/control-tower"),
      API.getDashboard(),
    ]);
    if (!document.getElementById("stageRow")) return;
    if (tower.status !== "fulfilled") {
      row.innerHTML = `<div class="empty-state">Where every case stands is shown to the roles that read the flow. Open the <a href="#/my-work">work that waits for you</a>.</div>`;
      return;
    }
    const t = tower.value;
    const d = dash.status === "fulfilled" ? dash.value : null;
    const stages = t.stages || [];
    const open = stages.filter((s) => Number(s.count) > 0);
    const kpis = d ? `<div class="stat-grid" style="grid-template-columns:repeat(auto-fit,minmax(180px,1fr));">
      ${UI.kpi({ label: "Ordered so far", value: formatCurrency(d.total_po_value), sub: `${plural(d.purchase_orders, "order")} placed`, href: "#/purchase-orders" })}
      ${UI.kpi({ label: "Paid so far", value: formatCurrency(d.paid_total), sub: `${plural(d.invoices_to_pay, "invoice")} approved and waiting to be paid`, href: "#/payments" })}
      ${UI.kpi({ label: "Invoices blocked", value: String(d.blocked_invoices), sub: "held back by the match", href: "#/invoices", tone: d.blocked_invoices > 0 ? "danger" : "" })}
      ${UI.kpi({ label: "Quotations out", value: String(d.open_rfqs), sub: `${plural(d.vendors, "active supplier")}`, href: "#/rfqs" })}
    </div>` : "";
    row.innerHTML = `${kpis}
      ${open.length ? `<div class="table-wrap" style="margin-top:var(--space-3);">
        <table class="data-table" style="min-width:660px;">
          <thead><tr><th scope="col">Stage</th><th scope="col" class="num">Cases</th><th scope="col" class="num">Value</th><th scope="col" class="num">Oldest</th></tr></thead>
          <tbody>${open.map((s) => `<tr>
            <td><strong>${escapeHtml(s.title)}</strong></td>
            <td class="num">${escapeHtml(String(s.count))}</td>
            <td class="num">${escapeHtml(formatCurrency(s.value))}</td>
            <td class="num">${escapeHtml(plural(s.oldest_days, "working day"))}</td>
          </tr>`).join("")}</tbody>
        </table>
      </div>` : `<div class="empty-state" style="margin-top:var(--space-3);">No case is in these ten stages now. What waits on a role is listed above.</div>`}
      <p class="cell-muted" style="margin-top:var(--space-3);">As of ${formatDate(t.as_of)}. ${open.length ? `${plural(open.length, "stage")} have a case open; ` : ""}the <a href="#/control-tower">control tower</a> shows them by age and value.</p>`;
  },

  async load() {
    try {
      const d = await API.getDashboard();
      this.renderReqStatus(d);
      this.renderSpend(d);
    } catch {
      const box = document.getElementById("reqStatusBlock");
      if (box) box.innerHTML = `<div class="empty-state">The figures could not load. Reload the page to try again.</div>`;
    }
  },

  refreshIfMounted() {
    if (this.mounted && document.getElementById("stageRow")) {
      if (this.analyticsLoaded) this.load();
      this.loadStages();
      this.loadAttention();
    }
  },

  renderReqStatus(d) {
    const el = document.getElementById("reqStatusBlock");
    if (!el) return;
    const rows = [
      ["Drafts and returned", d.draft_requisitions, "var(--color-text-muted)"],
      ["Waiting for approval", d.pending_requisitions, "var(--color-warning)"],
      ["Approved", d.approved_requisitions, "var(--color-success)"],
      ["Rejected", d.rejected_requisitions, "var(--color-danger)"],
    ];
    const total = rows.reduce((sum, r) => sum + (r[1] || 0), 0);
    if (!total) {
      el.innerHTML = UI.emptyState({ title: "No requests yet", text: "A purchase request appears here once one is raised.", compact: true, icon: "ti-file-text" });
      return;
    }
    el.innerHTML = `
      <div class="progress-bar">${rows.map((r) => `<div style="width:${((r[1] || 0) / total) * 100}%;background:${r[2]}" aria-hidden="true"></div>`).join("")}</div>
      <div class="progress-legend">${rows.map((r) => `<div class="row"><span>\u25cf ${r[0]}</span><span>${r[1] || 0}</span></div>`).join("")}</div>`;
  },

  renderSpend(d) {
    const el = document.getElementById("spendBlock");
    if (!el) return;
    const entries = Object.entries(d.spend_by_category || {});
    if (!entries.length) {
      el.innerHTML = UI.emptyState({ title: "Nothing has been ordered yet", text: "The spend by category appears once an order is made.", compact: true, icon: "ti-chart-pie" });
      return;
    }
    const max = Math.max(...entries.map(([, v]) => Number(v)));
    el.innerHTML = entries.map(([cat, val]) => `
      <div class="category-row" data-category="${escapeHtml(cat)}" style="margin-bottom:var(--space-3);cursor:pointer;" title="Ask the assistant about this category" role="button" tabindex="0">
        <div style="display:flex;justify-content:space-between;font-size:var(--text-sm);margin-bottom:var(--space-1);">
          <span class="cell-muted">${escapeHtml(cat)}</span>
          <span>${formatCurrency(val)}</span>
        </div>
        <div style="background:var(--color-surface-sunken);border-radius:6px;height:6px;overflow:hidden;" aria-hidden="true">
          <div style="width:${max ? (Number(val) / max) * 100 : 0}%;background:var(--color-primary);height:100%;"></div>
        </div>
      </div>`).join("");

    el.querySelectorAll(".category-row").forEach((row) => {
      const ask = () => {
        const category = row.dataset.category;
        if (typeof FloatingAssistant !== "undefined") FloatingAssistant.open();
        Conversation.send(`Tell me about ${category} spend`);
      };
      row.addEventListener("click", ask);
      row.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); ask(); } });
    });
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

  TYPE_WORDS: {
    exception_flagged: "Exception",
    vendor_risk: "Supplier risk",
    stale_requisition: "Stuck request",
    budget_overrun: "Budget overrun",
    contract_expiring: "Contract near its end",
    alert: "Alert",
    task: "Task",
  },

  async loadAttention() {
    const list = document.getElementById("attentionList");
    const badges = document.getElementById("attentionBadges");
    if (!list) return;
    let rows;
    try {
      // a task notice repeats what My work already lists, so only the other notices are shown here
      rows = (await API.listNotifications({ unresolved_only: true, limit: 20 })).filter((n) => n.type !== "task");
    } catch {
      list.innerHTML = `<div class="empty-state">The notices could not load.</div>`;
      return;
    }
    if (!document.getElementById("attentionList")) return;
    const panel = document.getElementById("attentionPanel");
    if (panel) panel.style.display = rows.length ? "" : "none";
    if (!rows.length) {
      list.innerHTML = "";
      if (badges) badges.innerHTML = "";
      return;
    }
    const counts = { high: 0, medium: 0, low: 0 };
    rows.forEach((n) => { counts[n.severity] = (counts[n.severity] || 0) + 1; });
    if (badges) {
      badges.innerHTML = ["high", "medium", "low"].filter((s) => counts[s])
        .map((s) => UI.pill(`${counts[s]} ${s}`, s === "high" ? "blocked" : s === "medium" ? "waiting" : "info", { dot: false }))
        .join(" ");
    }
    list.innerHTML = `<div style="display:flex;flex-direction:column;gap:var(--space-2);">
      ${rows.slice(0, 5).map((n) => `
        <div class="attention-row" data-id="${escapeHtml(n.id)}" role="button" tabindex="0">
          <div class="attention-row-icon"><i class="ti ${this.TYPE_ICONS[n.type] || "ti-bell"}" aria-hidden="true"></i></div>
          <div class="attention-row-body">
            <div class="attention-row-type" style="text-transform:none;letter-spacing:0;">${escapeHtml(this.TYPE_WORDS[n.type] || n.type.replace(/_/g, " "))}</div>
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
