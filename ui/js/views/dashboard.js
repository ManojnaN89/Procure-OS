/**
 * Dashboard: a short view of what waits on the person, then the company figures and the flow by stage and age.
 * My work owns the task table and its inline actions; this page only links to those lists.
 *
 * A13a kit: .page-header/.page-actions, .kpi, .card, .todo-head/.todo-row, .attention-row, UI.kpi/UI.card/
 * UI.emptyState/UI.loadingState/UI.errorState. Figures come from /api/dashboard and /api/control-tower, the work summary
 * from /api/workspace, and notices from /api/notifications. Nothing on this page changes a record.
 */
const Dashboard = {
  mounted: false,
  analyticsLoaded: false,

  // What waits on you is a summary here. My work has the full queue, the stages and the inline actions.
  async render(container) {
    this.mounted = true;
    this.analyticsLoaded = false;
    const canRaise = typeof Auth !== "undefined" && Auth.can("request.create");
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Dashboard</h1>
          <p>What waits on you, where the purchases in progress stand, and what the system noticed.</p>
        </div>
        <div class="page-actions">
          ${canRaise ? `<a class="btn btn-primary" href="#/requisitions/new"><i class="ti ti-plus" aria-hidden="true"></i>New request</a>` : ""}
        </div>
      </div>

      <section class="card" aria-labelledby="waitingTitle">
        <div class="card-head">
          <div>
            <h2 class="card-title" id="waitingTitle">Waiting on you</h2>
            <p class="card-sub">A short list of what needs your attention. Open My work for the full queue and its actions.</p>
          </div>
          <div class="card-actions">
            <span id="waitingCount"></span>
            <a class="btn btn-sm" href="#/my-work">Open My work</a>
          </div>
        </div>
        <div id="myWork" class="cx-section-body flush">${UI.loadingState(4, "Loading what waits on you…")}</div>
      </section>

      <section class="card u-mt-4">
        <div class="card-head">
          <div>
            <h2 class="card-title">Where things stand</h2>
            <p class="card-sub">What has been ordered and paid, and every case in the flow by stage: how many, what they are worth, and the longest wait in working days.</p>
          </div>
          <div class="card-actions"><a class="btn btn-sm" href="#/control-tower">Open the control tower</a></div>
        </div>
        <div class="card-body" id="stageRow">${UI.loadingState(5, "Loading where things stand…")}</div>
      </section>

      <section class="card u-mt-4" id="attentionPanel" hidden>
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
    this.loadWork();
    this.loadStages();
    await this.loadAttention();
  },

  workVerb(key, viewing) {
    if (viewing) return "View";
    return typeof WorkspaceView !== "undefined" && WorkspaceView.VERBS[key] ? WorkspaceView.VERBS[key] : "Open";
  },

  // The row's amount and words as My work reads them; the amount is the server's, only formatted here.
  workSub(sub) {
    if (typeof WorkspaceView === "undefined") return String(sub ?? "");
    const { value, note } = WorkspaceView.rowFacts(sub);
    return [value, note].filter(Boolean).join(" · ");
  },

  // A compact, link-only summary. Section titles and record links stay stable: the evals open cases from here.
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
    const total = sections.reduce((n, s) => n + (Number(s.count) || 0), 0);
    const viewing = (w.roles || []).join() === "Admin" && !!w.flow;
    const title = document.getElementById("waitingTitle");
    const count = document.getElementById("waitingCount");
    if (title) title.textContent = viewing ? "Everything in the flow" : "Waiting on you";
    if (count) count.innerHTML = total ? UI.pill(plural(total, "item"), "waiting", { dot: false }) : UI.pill("All clear", "done", { dot: false });
    if (!sections.length) {
      box.innerHTML = UI.emptyState({
        title: "Nothing is waiting for you",
        text: viewing ? "Nothing is in the flow now. The figures below show what the company has completed." : "Nothing needs your attention now. My work will show each item when it reaches you.",
        icon: "ti-checks",
      });
      return;
    }
    box.innerHTML = sections.map((s) => {
      const href = s.link || "#/my-work";
      const rows = s.rows || [];
      const verb = this.workVerb(s.key, viewing);
      const items = rows.map((r) => {
        const sub = r.sub ? this.workSub(r.sub) : "";
        return `<a class="todo-row" href="${escapeHtml(r.link || href)}">
          <span><strong>${escapeHtml(r.label || r.id || "Open")}</strong>${sub ? `<span class="sub"> · ${escapeHtml(sub)}</span>` : ""}</span>
          <span class="go">${escapeHtml(verb)}<i class="ti ti-arrow-right" aria-hidden="true"></i></span>
        </a>`;
      }).join("");
      const more = Math.max(0, Number(s.count) - rows.length);
      return `<div class="todo-head">
          <h2>${escapeHtml(s.title)} <span class="todo-count" aria-label="${escapeHtml(plural(Number(s.count), "item"))}">${escapeHtml(s.count)}</span></h2>
          <a class="btn btn-sm" href="${escapeHtml(href)}">See all</a>
        </div>
        ${items}
        ${more ? `<div class="todo-more">and ${escapeHtml(more)} more in <a href="#/my-work">My work</a></div>` : ""}`;
    }).join("");
  },

  async loadStages() {
    const row = document.getElementById("stageRow");
    if (!row) return;
    const [tower, dash] = await Promise.allSettled([
      API.getJSON("/api/control-tower"),
      API.getDashboard(),
    ]);
    if (!document.body.contains(row)) return;
    const figures = dash.status === "fulfilled"
      ? this.figures(dash.value)
      : UI.errorState({ title: "The company figures could not load", text: "Reload the page to try again." });
    const stages = tower.status === "fulfilled"
      ? this.stageAgeing(tower.value)
      : UI.emptyState({
          title: "Where every case stands could not load",
          text: "This view needs the control tower read. Reload the page, or open the work that waits for you.",
          actions: `<a class="btn" href="#/my-work">Work that waits for you</a>`,
          icon: "ti-chart-bar",
        });
    row.innerHTML = figures + stages;
  },

  figures(d) {
    return `<div class="stat-grid">
      ${UI.kpi({ label: "Ordered so far", value: formatCurrency(d.total_po_value), sub: `${plural(d.purchase_orders, "order")} placed`, href: "#/purchase-orders" })}
      ${UI.kpi({ label: "Paid so far", value: formatCurrency(d.paid_total), sub: `${plural(d.invoices_to_pay, "invoice")} approved and waiting to be paid`, href: "#/payments" })}
      ${UI.kpi({ label: "Invoices blocked", value: String(d.blocked_invoices), sub: "held back by the match", href: "#/invoices", tone: d.blocked_invoices > 0 ? "danger" : "" })}
      ${UI.kpi({ label: "Quotations out", value: String(d.open_rfqs), sub: `${plural(d.vendors, "active supplier")}`, href: "#/rfqs" })}
    </div>`;
  },

  stageAgeing(t) {
    const open = (t.stages || []).filter((s) => Number(s.count) > 0);
    if (!open.length) {
      return UI.emptyState({
        title: "No case is in these ten stages now",
        text: "What waits on a role is listed above.",
        icon: "ti-checks",
        compact: true,
      });
    }
    return `<div class="table-wrap u-mt-3">
        <table class="data-table">
          <thead><tr><th scope="col">Stage</th><th scope="col" class="num">Cases</th><th scope="col" class="num">Value</th><th scope="col" class="num">Oldest</th></tr></thead>
          <tbody>${open.map((s) => `<tr>
            <td><strong>${escapeHtml(s.title)}</strong></td>
            <td class="num">${escapeHtml(String(s.count))}</td>
            <td class="num">${escapeHtml(formatCurrency(s.value))}</td>
            <td class="num">${escapeHtml(plural(s.oldest_days, "working day"))}</td>
          </tr>`).join("")}</tbody>
        </table>
      </div>
      <p class="cell-muted u-mt-3">As of ${formatDate(t.as_of)}. ${plural(open.length, "stage")} with a case open; the <a href="#/control-tower">control tower</a> shows them by age and value.</p>`;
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
      this.loadWork();
      this.loadStages();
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
      const panel = document.getElementById("attentionPanel");
      if (panel) panel.hidden = false;
      if (badges) badges.innerHTML = "";
      if (document.body.contains(list)) list.innerHTML = UI.errorState({ title: "The notices could not load", text: "Reload the page to try again." });
      return;
    }
    if (!document.getElementById("attentionList")) return;
    const panel = document.getElementById("attentionPanel");
    if (panel) panel.hidden = !rows.length;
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
    list.innerHTML = `<div class="u-stack-sm">
      ${rows.slice(0, 5).map((n) => `
        <div class="attention-row" data-id="${escapeHtml(n.id)}" role="button" tabindex="0">
          <div class="attention-row-icon"><i class="ti ${this.TYPE_ICONS[n.type] || "ti-bell"}" aria-hidden="true"></i></div>
          <div class="attention-row-body">
            <div class="attention-row-type">${escapeHtml(this.TYPE_WORDS[n.type] || n.type.replace(/_/g, " "))}</div>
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
