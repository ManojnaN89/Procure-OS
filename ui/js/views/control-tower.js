/**
 * Control tower: where every case stands, how long it has waited in working days, and the company's key figures.
 *
 * A13a kit: .page-header/.page-actions, .kpi, .card, .filter-bar/.chip, .table-wrap > table.data-table, .pill,
 * .doc-no, UI.kpi/UI.card/UI.pill/UI.emptyState/UI.loadingState/UI.errorState/UI.why/UI.meter.
 * Every figure comes from /api/dashboard, /api/control-tower, /api/control-tower/{stage}, /api/kpis and (for a finance
 * person) /api/budgets/variance and /api/budgets/periods. Nothing is calculated here except counts of the rows the API
 * sent. Read only, except the month locks and budget adjustments the budget endpoints allow.
 */
const ControlTowerView = {
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  BUCKETS: ["0-2", "3-7", "8-14", "15+"],
  BUCKET_LABEL: { "0-2": "0–2 days", "3-7": "3–7 days", "8-14": "8–14 days", "15+": "15 days or more" },
  BUCKET_TONE: { "0-2": "done", "3-7": "waiting", "8-14": "waiting", "15+": "blocked" },
  KPI_LABELS: {
    spend_under_management: "Spend under management",
    touchless: "Touchless (no person touched it)",
    on_time_delivery: "Delivered by the promised date",
    first_pass_match: "Invoices matched first time",
    msme_on_time_payment: "Small suppliers paid by the due date",
    duplicates_avoided: "Duplicates stopped",
  },

  async render(container) {
    this.location = "";
    this.drillStage = "";
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Control tower</h1>
          <p>Where every case stands, how long it has waited in working days, and the figures behind the flow.</p>
        </div>
        <div class="page-actions">
          <label class="field" style="min-width:180px;">
            <span class="sr-only"><span data-label="location">${UI.label("location", "Place")}</span></span>
            <select id="ctLocation" aria-label="Filter by place"><option value="">All places</option></select>
          </label>
          <a class="btn btn-sm" href="#/exceptions"><i class="ti ti-alert-triangle" aria-hidden="true"></i>Exceptions</a>
        </div>
      </div>
      <div id="ctKpis">${UI.loadingState(2, "Loading the key figures…")}</div>
      <div id="ctBody">${UI.loadingState(6, "Loading the control tower…")}</div>
      <div id="ctQuality"></div>
      ${typeof Auth !== "undefined" && Auth.can("budget.view") ? `<div id="ctBudgets">${UI.loadingState(3, "Loading the budgets…")}</div>` : ""}`;

    document.getElementById("ctLocation").addEventListener("change", (e) => {
      this.location = e.target.value;
      this.closeDrill();
      this.loadTower(false);
    });

    await Promise.all([
      this.loadHeadlines(),
      this.loadTower(true),
      this.loadKpis(),
      typeof Auth !== "undefined" && Auth.can("budget.view") ? this.loadBudgets() : Promise.resolve(),
    ]);
  },

  // ---------------------------------------------------------------- headline figures

  async loadHeadlines() {
    const box = document.getElementById("ctKpis");
    if (!box) return;
    let d;
    try {
      d = await API.getDashboard();
    } catch {
      if (box) box.innerHTML = UI.errorState({ title: "The headline figures could not load", text: "Reload the page to try again." });
      return;
    }
    if (!document.getElementById("ctKpis")) return;
    box.innerHTML = `<div class="stat-grid" style="grid-template-columns:repeat(auto-fit,minmax(190px,1fr));">
      ${UI.kpi({ label: "Ordered so far", value: formatCurrency(d.total_po_value), sub: `${plural(d.purchase_orders, "order")} placed`, href: "#/purchase-orders" })}
      ${UI.kpi({ label: "Paid so far", value: formatCurrency(d.paid_total), sub: `${plural(d.invoices_to_pay, "invoice")} approved and waiting to be paid`, href: "#/payments" })}
      ${UI.kpi({ label: "Invoices blocked", value: String(d.blocked_invoices), sub: "held back by the match", href: "#/invoices", tone: d.blocked_invoices > 0 ? "danger" : "" })}
      ${UI.kpi({ label: "Quotations out", value: String(d.open_rfqs), sub: `${plural(d.vendors, "active supplier")}`, href: "#/rfqs" })}
    </div>`;
  },

  // ---------------------------------------------------------------- stages and ageing

  async loadTower(first) {
    const box = document.getElementById("ctBody");
    if (!box) return;
    let t;
    try {
      t = await API.getJSON(`/api/control-tower${this.location ? `?location=${encodeURIComponent(this.location)}` : ""}`);
    } catch {
      if (box) box.innerHTML = `<div class="card">${UI.errorState({ title: "The control tower could not load", text: "Reload the page to try again." })}</div>`;
      return;
    }
    if (!document.getElementById("ctBody")) return;
    if (first) {
      const sel = document.getElementById("ctLocation");
      if (sel) {
        sel.innerHTML = `<option value="">All places</option>` +
          (t.locations || []).map((l) => `<option value="${this.esc(l)}">${this.esc(l)}</option>`).join("");
        sel.value = this.location;
      }
    }
    const stages = t.stages || [];
    if (!stages.length) {
      box.innerHTML = `<div class="card">${UI.emptyState({ title: "No stages to show", text: "The control tower counts each case from the records the platform holds.", icon: "ti-chart-bar" })}</div>`;
      return;
    }
    box.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div>
            <h2 class="card-title">Where every case stands</h2>
            <p class="card-sub">Each stage says how many cases wait, what they are worth and the longest wait in working days. Pick a number to see those cases. As of ${formatDate(t.as_of)}.</p>
          </div>
        </div>
        <div class="card-body" id="ctTowerTable">
          <div class="table-wrap">
            <table class="data-table" style="min-width:840px;">
              <thead>
                <tr>
                  <th scope="col" style="min-width:220px;">Stage</th>
                  <th scope="col" class="num">Cases</th>
                  <th scope="col" class="num">Value</th>
                  ${this.BUCKETS.map((b) => `<th scope="col" class="num">${this.esc(this.BUCKET_LABEL[b])}</th>`).join("")}
                  <th scope="col" class="num">Oldest</th>
                </tr>
              </thead>
              <tbody>${stages.map((s) => this.stageRow(s)).join("")}</tbody>
            </table>
          </div>
        </div>
      </div>
      <div id="ctDrill"></div>`;
    box.querySelectorAll("[data-bucket]").forEach((btn) => {
      btn.addEventListener("click", () => this.drill(btn.dataset.stage, btn.dataset.bucket));
    });
  },

  stageRow(s) {
    const count = Number(s.count) || 0;
    const ages = this.BUCKETS.map((b) => {
      const n = Number((s.buckets || {})[b]) || 0;
      if (!n) return `<td class="num"><span class="cell-muted">—</span></td>`;
      return `<td class="num"><button type="button" class="chip" data-stage="${this.esc(s.stage)}" data-bucket="${this.esc(b)}"
        aria-label="${this.esc(`${n} cases at ${s.title}, age ${this.BUCKET_LABEL[b]}`)}">${this.esc(n)}</button></td>`;
    }).join("");
    return `<tr>
      <td><strong>${this.esc(s.title)}</strong><div class="cell-muted">${this.esc(s.stage.replace(/_/g, " "))}</div></td>
      <td class="num">${count ? `<strong>${this.esc(count)}</strong>` : `<span class="cell-muted">0</span>`}</td>
      <td class="num">${count ? this.esc(formatCurrency(s.value)) : `<span class="cell-muted">—</span>`}</td>
      ${ages}
      <td class="num">${count ? this.esc(plural(s.oldest_days, "working day")) : `<span class="cell-muted">—</span>`}</td>
    </tr>`;
  },

  closeDrill() {
    const box = document.getElementById("ctDrill");
    if (box) box.innerHTML = "";
    this.drillStage = "";
  },

  async drill(stage, bucket) {
    const box = document.getElementById("ctDrill");
    if (!box) return;
    this.drillStage = stage;
    box.innerHTML = `<div class="card" style="margin-top:var(--space-4);">${UI.loadingState(2, "Loading these cases…")}</div>`;
    const q = new URLSearchParams({ bucket });
    if (this.location) q.set("location", this.location);
    let d;
    try {
      d = await API.getJSON(`/api/control-tower/${encodeURIComponent(stage)}?${q}`);
    } catch {
      if (document.getElementById("ctDrill")) {
        box.innerHTML = `<div class="card" style="margin-top:var(--space-4);">${UI.errorState({ title: "These cases could not load", text: "Reload the page to try again." })}</div>`;
      }
      return;
    }
    if (!document.getElementById("ctDrill")) return;
    box.innerHTML = `
      <div class="card" style="margin-top:var(--space-4);">
        <div class="card-head">
          <div>
            <h2 class="card-title">${this.esc(d.title)}</h2>
            <p class="card-sub">${plural((d.rows || []).length, "case")} aged ${this.esc(this.BUCKET_LABEL[bucket] || bucket)}${this.location ? ` at ${this.esc(this.location)}` : ""}, oldest first.</p>
          </div>
          <div class="card-actions"><button type="button" class="btn btn-sm" id="ctDrillClose">Close</button></div>
        </div>
        <div class="card-body">
          ${(d.rows || []).length ? `<div class="table-wrap"><table class="data-table" style="min-width:680px;">
            <thead><tr><th scope="col">Case</th><th scope="col">Place</th><th scope="col" class="num">Value</th><th scope="col">Since</th><th scope="col" class="num">Age</th></tr></thead>
            <tbody>${d.rows.map((r) => `<tr>
              <td><a class="doc-no" href="${this.esc(r.link)}">${this.esc(r.label)}</a></td>
              <td>${r.location ? `<span class="doc-no">${this.esc(r.location)}</span>` : `<span class="cell-muted">—</span>`}</td>
              <td class="num">${this.esc(formatCurrency(r.value))}</td>
              <td class="nowrap">${formatDate(r.since)}</td>
              <td class="num">${this.esc(plural(r.age_days, "working day"))}</td>
            </tr>`).join("")}</tbody>
          </table></div>` : `<div class="empty-state">No case is in that age band now.</div>`}
        </div>
      </div>`;
    document.getElementById("ctDrillClose")?.addEventListener("click", () => this.closeDrill());
  },

  // ---------------------------------------------------------------- quality figures

  pct(v) {
    return v === null || v === undefined ? "—" : `${this.esc(v)}%`;
  },

  async loadKpis() {
    const box = document.getElementById("ctQuality");
    if (!box) return;
    let k;
    try {
      k = await API.getJSON("/api/kpis");
    } catch {
      if (box) box.innerHTML = `<div class="card" style="margin-top:var(--space-4);">${UI.errorState({ title: "The quality figures could not load", text: "Reload the page to try again." })}</div>`;
      return;
    }
    if (!document.getElementById("ctQuality")) return;
    const cards = [
      ["spend_under_management", this.pct(k.spend_under_management.pct), k.spend_under_management.contract_pct === null ? "no order on contract or award yet" : `${this.esc(k.spend_under_management.contract_pct)}% of it on a contract`],
      ["touchless", this.pct(k.touchless.pct), `${plural(k.touchless.requests, "request")} reached an order`],
      ["on_time_delivery", this.pct(k.on_time_delivery.pct), `${plural(k.on_time_delivery.lines, "order line")}`],
      ["first_pass_match", this.pct(k.first_pass_match.pct), `${plural(k.first_pass_match.invoices, "invoice")}`],
      ["msme_on_time_payment", this.pct(k.msme_on_time_payment.pct), `${plural(k.msme_on_time_payment.invoices, "invoice")} from small suppliers`],
      ["duplicates_avoided", this.esc(k.duplicates_avoided.count), `${formatCurrency(k.duplicates_avoided.value)} stopped: ${this.esc(k.duplicates_avoided.requests.count)} requests, ${this.esc(k.duplicates_avoided.invoices.count)} invoices`],
    ];
    box.innerHTML = `
      <div class="card" style="margin-top:var(--space-4);">
        <div class="card-head">
          <div>
            <h2 class="card-title">Quality of the flow</h2>
            <p class="card-sub">Each figure is counted from the records, over everything the company has bought. Open “Why?” for the test behind it.</p>
          </div>
        </div>
        <div class="card-body">
          <div class="stat-grid" style="grid-template-columns:repeat(auto-fit,minmax(190px,1fr));">
            ${cards.map(([key, value, sub]) => UI.kpi({ label: this.KPI_LABELS[key], value, sub })).join("")}
            ${UI.kpi({ label: "Saving, potential", value: formatCurrency(k.savings.potential), sub: `realised ${formatCurrency(k.savings.realised)} · ${plural(k.savings.awards, "award")}` })}
          </div>
          <div style="margin-top:var(--space-4);display:flex;justify-content:flex-end;">
            ${UI.why({
              title: "How these figures are counted",
              rule: "The count is made by the control tower over the platform's own records; the screen adds nothing.",
              rows: [
                ["Spend under management", "orders made on a contract or an awarded quotation, before tax"],
                ["Touchless", "requests that reached an order with no person acting on the request, its quotations or its orders"],
                ["Delivered on time", "the first receipt was on or before the promised date"],
                ["Matched first time", "the invoice was never blocked by the match"],
                ["Small suppliers paid on time", "paid on or before the due date, for a micro or small supplier"],
              ],
              note: "No confidence percentage is put on a counted figure.",
            })}
          </div>
        </div>
        <div class="card-body" style="border-top:1px solid var(--color-border);">
          <h3 class="card-title" style="font-size:var(--text-md);">Cycle time, request to paid</h3>
          <p class="card-sub">Working days spent in each step, over the requests paid in full.</p>
          <div class="table-wrap" style="margin-top:var(--space-3);">
            <table class="data-table" style="min-width:520px;">
              <thead><tr><th scope="col">Step</th><th scope="col" class="num">Cases</th><th scope="col" class="num">Median</th><th scope="col" class="num">90th percentile</th></tr></thead>
              <tbody>${Object.entries(k.cycle_time || {}).map(([key, v]) => `<tr>
                <td>${this.esc(v.label)}${key === "total" ? " <strong>(total)</strong>" : ""}</td>
                <td class="num">${this.esc(v.cases)}</td>
                <td class="num">${this.esc(v.median ?? "—")}</td>
                <td class="num">${this.esc(v.p90 ?? "—")}</td>
              </tr>`).join("")}</tbody>
            </table>
          </div>
          <p class="cell-muted" style="margin-top:var(--space-2);">A blank median means no paid case has reached that step yet.</p>
        </div>
      </div>`;
  },

  // ---------------------------------------------------------------- budgets (a finance person only)

  FIELD: "min-width:120px;",

  budgetRows(rows, holder) {
    return rows.map((r) => `<tr>
      <td>${holder(r)}</td>
      <td><span class="doc-no">${this.esc(r.gl_code)}</span></td>
      <td class="num">${formatCurrency(r.budget)}</td>
      <td class="num">${formatCurrency(r.held_by_requests)}</td>
      <td class="num">${formatCurrency(r.held_by_orders)}</td>
      <td class="num">${formatCurrency(r.spent)}</td>
      <td class="num">${r.over ? `<span class="badge badge-rejected">${formatCurrency(r.left)}</span>` : formatCurrency(r.left)}</td>
    </tr>`).join("");
  },

  async loadBudgets() {
    const box = document.getElementById("ctBudgets");
    if (!box) return;
    let b;
    let p = null;
    try {
      b = await API.getJSON("/api/budgets/variance");
      p = await API.getJSON("/api/budgets/periods").catch(() => null);
    } catch {
      if (box) box.innerHTML = `<div class="card" style="margin-top:var(--space-4);">${UI.errorState({ title: "The budgets could not load", text: "Reload the page to try again." })}</div>`;
      return;
    }
    if (!document.getElementById("ctBudgets")) return;
    if (!b.rows.length) {
      box.innerHTML = `<div class="card" style="margin-top:var(--space-4);">${UI.emptyState({
        title: "No budgets are set up",
        text: "Budgets are loaded with the company's master data.",
        icon: "ti-wallet",
      })}</div>`;
      return;
    }
    const head = (first) => `<thead><tr><th scope="col">${first}</th><th scope="col">Account</th><th scope="col" class="num">Budget</th><th scope="col" class="num">Held by requests</th><th scope="col" class="num">Held by orders</th><th scope="col" class="num">Spent</th><th scope="col" class="num">Left</th></tr></thead>`;
    const manage = typeof Auth !== "undefined" && Auth.can("budget.manage");
    const f = this.FIELD;
    const lockLabel = p && p.can_lock ? ((p.periods.find((m) => m.period === p.can_lock) || {}).label || p.can_lock) : "";
    box.innerHTML = `
      <div class="card" style="margin-top:var(--space-4);">
        <div class="card-head">
          <div>
            <h2 class="card-title">Budgets, this financial year so far</h2>
            <p class="card-sub">What each cost centre and account holds, and what is left of it. Money is held by a request or an order and spent when it is paid.</p>
          </div>
        </div>
        <div class="card-body">
          <div class="table-wrap">
            <table class="data-table" style="min-width:760px;">${head("Cost centre")}
              <tbody>${this.budgetRows(b.rows, (r) => `${this.esc(r.cost_centre_name || r.cost_centre)}<div class="cell-muted"><span class="doc-no">${this.esc(r.cost_centre)}</span></div>`)}</tbody>
            </table>
          </div>
          ${(b.locations || []).length ? `<div class="table-wrap" style="margin-top:var(--space-3);"><table class="data-table" style="min-width:760px;">${head("Place")}<tbody>${this.budgetRows(b.locations, (r) => this.esc(r.location))}</tbody></table></div>` : ""}
          ${b.unassigned.length ? `<p class="cell-muted" style="margin-top:var(--space-3);">Also held against a place with no cost centre: ${b.unassigned.map((u) => `${this.esc(u.gl_code)} at ${this.esc(u.location)} ${formatCurrency(u.committed)}`).join("; ")}</p>` : ""}
          ${p ? `<div class="filter-bar" style="margin-top:var(--space-3);"><strong class="cell-muted">Periods, FY ${this.esc(p.fy)}${p.year_closed ? " (closed)" : ""}:</strong>
            ${p.periods.map((m) => `<span class="badge badge-${m.status === "locked" ? "draft" : m.status === "open" ? "approved" : "draft"}" title="${this.esc(m.status === "locked" ? `Locked by ${m.locked_by}: ${m.reason}` : m.status === "open" ? "Open" : "Not ended")}">${m.status === "locked" ? '<i class="ti ti-lock" aria-hidden="true"></i> ' : ""}${this.esc(m.label)}</span>`).join("")}</div>` : ""}
          ${manage && p ? `<div class="btn-row" style="margin-top:var(--space-3);flex-wrap:wrap;">
            ${p.can_lock ? `<input id="ctLockReason" placeholder="Why lock it (for example, month-end close)" style="${f}min-width:240px;">` : ""}
            ${p.can_lock ? `<button type="button" class="btn btn-sm" id="ctLock"><i class="ti ti-lock" aria-hidden="true"></i>Close the month ${this.esc(lockLabel)}</button>` : ""}
            ${p.can_close ? `<button type="button" class="btn btn-sm" id="ctClose">Close FY ${this.esc(p.fy)}</button>` : ""}
            <button type="button" class="btn btn-sm" id="ctAdjustOpen">Adjust a budget</button>
          </div>
          <div id="ctAdjust" style="display:none;margin-top:var(--space-3);">
            <div class="callout callout-info"><i class="ti ti-info-circle" aria-hidden="true"></i><div>An adjustment is a proposal: another finance person approves it.</div></div>
            <div class="form-grid" style="margin-top:var(--space-3);">
              <label>Kind<select id="adjKind"><option value="supplement">Supplement</option><option value="return">Return</option><option value="transfer">Transfer</option></select></label>
              <label>Account<input id="adjGl" placeholder="Account"></label>
              <label>Cost centre<input id="adjCc" placeholder="Cost centre"></label>
              <label>or place<input id="adjLoc" placeholder="Place"></label>
              <label>Month<input id="adjPeriod" placeholder="2026-12"></label>
              <label>Amount<input id="adjAmount" placeholder="Amount"></label>
              <label>Transfer to<input id="adjToCc" placeholder="Cost centre"></label>
              <label>Reason<input id="adjReason" placeholder="Required"></label>
            </div>
            <div class="btn-row" style="margin-top:var(--space-3);"><button type="button" class="btn btn-primary btn-sm" id="adjSend">Send for approval</button></div>
            <div id="adjMsg" class="cell-muted" style="margin-top:var(--space-2);"></div>
          </div>` : ""}
        </div>
      </div>`;
    this.wireBudgetActions(p);
  },

  wireBudgetActions(p) {
    const fail = (res, what) => UI.toast(res.data.detail || what, "danger");
    document.getElementById("ctLock")?.addEventListener("click", async () => {
      const reason = document.getElementById("ctLockReason").value.trim();
      if (!reason) { UI.toast("Say why the month is locked.", "warning"); return; }
      const res = await API.postJSON(`/api/budgets/periods/${p.can_lock}/lock`, { reason });
      if (!res.ok) { fail(res, "The month was not locked."); return; }
      UI.toast(`${res.data.period} is closed.`, "success");
      this.loadBudgets();
    });
    document.getElementById("ctClose")?.addEventListener("click", async () => {
      const res = await API.postJSON(`/api/budgets/years/${p.fy}/close`, { note: "" });
      if (!res.ok) { fail(res, "The year was not closed."); return; }
      UI.toast(`FY ${res.data.fy} closed; ${formatCurrency(res.data.carried_total)} carried into the new year.`, "success");
      this.loadBudgets();
    });
    document.getElementById("ctAdjustOpen")?.addEventListener("click", () => {
      const box = document.getElementById("ctAdjust");
      box.style.display = box.style.display === "none" ? "" : "none";
    });
    document.getElementById("adjSend")?.addEventListener("click", async () => {
      const v = (id) => document.getElementById(id).value.trim() || null;
      const kind = v("adjKind");
      const body = { kind, gl_code: v("adjGl"), cost_centre_code: v("adjCc"), location_code: v("adjLoc"), period: v("adjPeriod"), amount: v("adjAmount"), reason: v("adjReason") };
      if (kind === "transfer") body.to = { cost_centre_code: v("adjToCc") };
      const res = await API.postJSON("/api/budgets/adjustments", body);
      document.getElementById("adjMsg").textContent = res.ok
        ? `Sent: proposal ${res.data.proposal_id} waits for another finance person.`
        : (res.data.detail || "The adjustment was not sent.");
    });
  },
};
