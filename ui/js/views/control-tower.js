/**
 * Control tower: where every case stands, how long it has waited in working days, and the company's key figures.
 * Read only. Month locks, year close and budget adjustments belong to Close now; this page only reads the budget
 * position and the period status the API sends.
 *
 * Kit: .cx-step, .card-grid/.kpi, .card, .filter-bar/.chip, .table-wrap > table.data-table, .pill, .doc-no,
 * UI.kpi/UI.card/UI.pill/UI.emptyState/UI.loadingState/UI.errorState/UI.why.
 * Every figure comes from /api/dashboard, /api/control-tower, /api/control-tower/{stage}, /api/kpis and (for a finance
 * person) /api/budgets/variance and /api/budgets/periods; "left" on a budget is the server's. Nothing is calculated here
 * except counts of the rows the API sent. The headline figures are the dashboard's own (`Dashboard.figures`).
 */
const ControlTowerView = {
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  BUCKETS: ["0-2", "3-7", "8-14", "15+"],
  BUCKET_LABEL: { "0-2": "0–2 working days", "3-7": "3–7 working days", "8-14": "8–14 working days", "15+": "15 working days or more" },
  BUCKET_TONE: { "0-2": "done", "3-7": "waiting", "8-14": "waiting", "15+": "blocked" },
  KPI_LABELS: {
    spend_under_management: "Spend under management",
    touchless: "Touchless (no person touched it)",
    on_time_delivery: "Delivered by the promised date",
    first_pass_match: "Invoices matched first time",
    msme_on_time_payment: "Small suppliers paid by the due date",
    duplicates_avoided: "Duplicates stopped",
  },

  async render(container, { workSection, min_age, watch, holder, centre, open } = {}) {
    if (min_age || watch || holder) {
      await this.renderBoardList(container, { min_age, watch, holder, centre });
      return;
    }
    if (workSection === "budgets") {
      const mayReadClose = Auth.can("payment.view");
      const mayAdjust = mayReadClose && Auth.can("budget.manage");
      container.innerHTML = `<div class="page-header page-header-row"><h1>Budgets</h1>
        ${UI.pageActions(mayAdjust ? '<a class="btn btn-primary" href="#/budgets-period-close/period-close?adjust=true">Propose adjustment</a>' : "",
          mayReadClose ? '<a class="btn" href="#/budgets-period-close/period-close">Open period close</a>' : "")}</div>
        <div id="ctBudgets">${Auth.can("budget.view") ? UI.loadingState(3) : UI.noAccess({ what: "budgets" })}</div>`;
      if (Auth.can("budget.view")) await this.loadBudgets(open);
      return;
    }
    this.location = "";
    this.drillStage = "";
    const budgets = typeof Auth !== "undefined" && Auth.can("budget.view");
    const sections = [
      { key: "stages", label: "Where cases stand", html: `<div id="ctBody">${UI.loadingState(6, "Loading the control tower…")}</div>` },
      { key: "quality", label: "Quality of the flow", html: `<div id="ctQuality">${UI.loadingState(4, "Loading the quality figures…")}</div>` },
      { key: "budgets", label: "Budgets", html: `<div id="ctBudgets">${budgets ? UI.loadingState(3, "Loading the budgets…") : UI.callout("info", "", "<p>Only Finance and the budget owner see the budgets.</p>")}</div>` },
    ];
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Control Tower</h1>
        </div>
        <div class="page-actions">
          ${!workSection || workSection === "stages" ? `<label class="field u-w-input-lg">
            <span class="sr-only">${UI.label("location", "Place")}</span>
            <select id="ctLocation" aria-label="Filter by place"><option value="">All places</option></select>
          </label>` : ""}
          <a class="btn" href="#/exceptions"><i class="ti ti-alert-triangle" aria-hidden="true"></i>Exceptions</a>
        </div>
      </div>
      <div id="ctKpis" class="dash-kit">${UI.loadingState(4, "Loading the key figures…")}</div>
      ${workSection ? sections.find(({ key }) => key === workSection).html : UI.tabs("ctTabs", sections, "stages")}`;

    const location = document.getElementById("ctLocation");
    if (location) UI.bindFilters(location, {
      panel: container.querySelector("#ctBody"),
      read: () => ({ location: location.value }),
      onChange: ({ location }, state) => {
        this.location = location;
        this.closeDrill();
        return this.loadTower(false, state.isCurrent);
      },
    });

    await Promise.all([
      this.loadHeadlines(),
      this.loadTower(true),
      this.loadKpis(),
      budgets ? this.loadBudgets(open) : Promise.resolve(),
    ]);
  },

  async renderBoardList(container, { min_age, watch, holder, centre }) {
    const title = min_age ? "Cases stuck" : watch ? "Budgets at or above 90%" : "Budget use";
    container.innerHTML = `<div class="page-header"><h1>${title}</h1></div><div class="card" data-board-list>${UI.loadingState(3)}</div>`;
    const box = container.querySelector("[data-board-list]");
    const url = min_age ? "/api/control-tower?" + new URLSearchParams({ min_age })
      : "/api/workspace/budget-use?" + new URLSearchParams(watch ? { watch } : { holder, centre });
    try {
      const { rows } = await API.getJSON(url);
      if (!box.isConnected) return;
      box.innerHTML = DashKit.workList({
        showReason: true,
        rows: rows.map((row) => min_age ? {
          record: row.label, badge: row.stage, owner: row.owner, showOwner: true,
          reason: row.next_step,
          time: plural(row.age_days, "working day"), amount: UI.money(row.value, true),
          href: row.link, linkOnly: true,
          action: "Open record",
        } : {
          record: row.name || row.holder, badge: row.centre ? "Cost centre" : "Location", linkOnly: true,
          href: typeof Auth !== "undefined" && Auth.can("budget.view") // the budgets page needs it
            ? "#/control-tower?tab=budgets&open=" + encodeURIComponent(row.name || row.holder) : "",
          owner: row.owner || "Budget owner", showOwner: true,
          reason: `${UI.money(row.used, true)} of ${UI.money(row.budget, true)} spent or committed. Review commitments and spending.`,
          amount: row.percent == null ? "" : `${row.percent}% used`,
        }),
        empty: min_age ? `No cases waiting ${min_age} or more working days` : "No matching budgets",
      });
      box.onclick = (event) => DashKit.preview(event, box);
    } catch (error) {
      if (box.isConnected) box.innerHTML = error.status === 403
        ? UI.noAccess({ what: title.toLowerCase(), error }) : UI.errorState({ title: `${title} could not load` });
    }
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
    if (!box.isConnected) return;
    box.innerHTML = Dashboard.figures(d);
  },

  // ---------------------------------------------------------------- stages and ageing

  async loadTower(first, isCurrent = () => true) {
    const box = document.getElementById("ctBody");
    if (!box) return;
    let t;
    try {
      t = await API.getJSON(`/api/control-tower${this.location ? `?location=${encodeURIComponent(this.location)}` : ""}`);
    } catch (error) {
      if (box.isConnected && isCurrent()) box.innerHTML = `<div class="card">${error?.status === 403 ? UI.noAccess({ what: "the control tower" }) : UI.errorState({ title: "The control tower could not load", text: "Reload the page to try again." })}</div>`;
      return;
    }
    if (!box.isConnected || !isCurrent()) return;
    if (first) {
      const sel = document.getElementById("ctLocation");
      if (sel) {
        sel.innerHTML = `<option value="">All places</option>` + (t.locations || []).flatMap((code) => {
          const name = UI.placeName(code, t.location_names?.[code]);
          return name && name !== code ? [`<option value="${this.esc(code)}">${this.esc(name)}</option>`] : [];
        }).join("");
        this.locations = t.location_names || {};
        sel.value = this.location;
      }
    }
    const stages = t.stages || [];
    if (!stages.length) {
      box.innerHTML = `<div class="card">${UI.emptyState({ title: "No stages to show", text: "The control tower counts each case from the records the platform holds.", icon: "ti-chart-bar" })}</div>`;
      return;
    }
    box.innerHTML = `
      <div class="card" id="ctTower">
        <div class="card-head">
          <div>
            <h2 class="card-title">Where Every Case Stands</h2>
          </div>
        </div>
        <div class="card-body" id="ctTowerTable">
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th scope="col">Stage</th>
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
      <td><strong>${this.esc(s.title)}</strong></td>
      <td class="num">${count ? `<strong>${this.esc(count)}</strong>` : `<span class="cell-muted">0</span>`}</td>
      <td class="num">${count ? this.esc(UI.money(s.value)) : `<span class="cell-muted">—</span>`}</td>
      ${ages}
      <td class="num">${count ? this.esc(plural(s.oldest_days, "working day")) : `<span class="cell-muted">—</span>`}</td>
    </tr>`;
  },

  closeDrill() {
    const box = document.getElementById("ctDrill");
    if (box) box.innerHTML = "";
    this.drillStage = null;
  },

  async drill(stage, bucket) {
    const box = document.getElementById("ctDrill");
    if (!box) return;
    const token = this.drillStage = {};
    const current = () => box.isConnected && this.drillStage === token;
    box.innerHTML = `<div class="card u-mt-4">${UI.loadingState(2, "Loading these cases…")}</div>`;
    const q = new URLSearchParams({ bucket });
    if (this.location) q.set("location", this.location);
    let d;
    try {
      d = await API.getJSON(`/api/control-tower/${encodeURIComponent(stage)}?${q}`);
    } catch {
      if (current()) {
        box.innerHTML = `<div class="card u-mt-4">${UI.errorState({ title: "These cases could not load", text: "Reload the page to try again." })}</div>`;
      }
      return;
    }
    if (!current()) return;
    const rows = (d.rows || []).map((row) => ({
      record: row.label, item: UI.placeName(row.location, row.location_name || this.locations?.[row.location]),
      amount: row.value == null ? "" : UI.money(row.value, true), time: plural(row.age_days, "working day"),
      href: Auth.can("track.view") && UI.documentInfo(row.id) ? TrackView.href(row.id, true) : "",
      reason: `Open since ${UI.date(row.since)}`, badge: "Open", action: "Track document",
    }));
    box.innerHTML = `
      <div class="card u-mt-4">
        <div class="card-head">
          <div>
            <h2 class="card-title">${this.esc(d.title)}</h2>
            <p class="card-sub">${plural(rows.length, "case")} · ${this.esc(this.BUCKET_LABEL[bucket])}${this.location ? ` · ${UI.placeText(this.location, this.locations?.[this.location])}` : ""}</p>
          </div>
          <div class="card-actions"><button type="button" class="btn btn-sm" id="ctDrillClose">Close</button></div>
        </div>
        <div class="dash-kit">${DashKit.workList({ rows, empty: "No cases in this age range." })}</div>
      </div>`;
    box.querySelector("#ctDrillClose").addEventListener("click", () => this.closeDrill());
    box.onclick = (event) => DashKit.preview(event, box);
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
      if (box) box.innerHTML = `<div class="card u-mt-4">${UI.errorState({ title: "The quality figures could not load", text: "Reload the page to try again." })}</div>`;
      return;
    }
    if (!box.isConnected) return;
    const cards = [
      ["spend_under_management", this.pct(k.spend_under_management.pct), k.spend_under_management.contract_pct === null ? "no order on contract or award yet" : `${this.esc(k.spend_under_management.contract_pct)}% of it on a contract`],
      ["touchless", this.pct(k.touchless.pct), `${plural(k.touchless.requests, "request")} reached an order`],
      ["on_time_delivery", this.pct(k.on_time_delivery.pct), `${plural(k.on_time_delivery.lines, "order line")}`],
      ["first_pass_match", this.pct(k.first_pass_match.pct), `${plural(k.first_pass_match.invoices, "invoice")}`],
      ["msme_on_time_payment", this.pct(k.msme_on_time_payment.pct), `${plural(k.msme_on_time_payment.invoices, "invoice")} from small suppliers`],
      ["duplicates_avoided", this.esc(k.duplicates_avoided.count), `${UI.money(k.duplicates_avoided.value)} stopped: ${this.esc(k.duplicates_avoided.requests.count)} requests, ${this.esc(k.duplicates_avoided.invoices.count)} invoices`],
    ].map(([key, value, sub]) => DashKit.figure({ label: this.KPI_LABELS[key], value, sub }));
    cards.push(DashKit.figure({ label: "Saving, potential", value: UI.money(k.savings.potential),
      sub: `realised ${UI.money(k.savings.realised)} · ${plural(k.savings.awards, "award")}` }));
    DashKit.polish(box, "control-tower-quality");
    box.innerHTML = `
      <div class="card u-mt-4">
        <div class="card-head">
          <div>
            <h2 class="card-title">Quality of the Flow</h2>
          </div>
        </div>
        <div class="card-body">
          ${DashKit.figures(cards, "Quality of the flow figures", 0)}
          <details class="u-mt-4"><summary>Measure definitions</summary>
            ${UI.facets([
              ["Spend under management", "Order value before GST on contracts and awarded quotations"],
              ["Automated purchasing", "Requests that reached a purchase order without staff action"],
              ["On-time delivery", "First receipt by the promised date"],
              ["First-pass matching", "Invoices that cleared matching without a block"],
              ["On-time small supplier payments", "Micro and small suppliers paid by the due date"],
            ])}
          </details>
        </div>
        <div class="card-body">
          <h3 class="card-title">Time to Payment ${UI.info("Working days for requests paid in full.")}</h3>
          <div class="table-wrap u-mt-3">
            <table class="data-table">
              <thead><tr><th scope="col">Step</th><th scope="col" class="num">Cases</th><th scope="col" class="num">Median</th><th scope="col" class="num">90th percentile</th></tr></thead>
              <tbody>${Object.entries(k.cycle_time || {}).map(([key, v]) => `<tr>
                <td>${this.esc(v.label)}${key === "total" ? " <strong>(total)</strong>" : ""}</td>
                <td class="num">${this.esc(v.cases)}</td>
                <td class="num">${this.esc(v.median === null || v.median === undefined ? "—" : formatQty(v.median))}</td>
                <td class="num">${this.esc(v.p90 === null || v.p90 === undefined ? "—" : formatQty(v.p90))}</td>
              </tr>`).join("")}</tbody>
            </table>
          </div>
        </div>
      </div>`;
  },

  // ---------------------------------------------------------------- budgets (a finance person only, read only)

  accountName(row) {
    return [row.gl_code, row.gl_name].filter(Boolean).join(" · ") || "GL account";
  },

  budgetTable(label, rows, holder) {
    const figures = [["budget", "Budget"], ["spent", "Spent"], ["committed", "Committed"], ["left", "Available"]];
    return UI.dataTable({
      label, minWidth: 670, open: true, empty: "No budgets in this view",
      columns: [{ key: "holder", label }, { key: "account", label: "Account" },
        ...figures.map(([key, caption]) => ({ key, label: caption, numeric: true, width: 112 })),
        { key: "status", label: "Status", width: 104 }],
      rows: rows.map((row, index) => ({
        key: index, values: Object.fromEntries(figures.map(([key]) => [key, row[key]])),
        cells: {
          holder: UI.recordButton(holder(row)), account: UI.tableText(this.accountName(row)),
          status: UI.statusChip(...(row.over ? ["Over budget", "blocked"] : row.near ? ["Near limit", "waiting"] : ["Within budget", "done"])),
          ...Object.fromEntries(figures.map(([key]) => [key, UI.wholeMoney(row[key])])),
        },
      })),
    });
  },

  // `open` names a budget (its cost centre or place) to show at once, as the 90% list links it
  async loadBudgets(open) {
    const box = document.getElementById("ctBudgets");
    if (!box) return;
    let b, p, locations;
    try {
      [b, p, locations] = await Promise.all([
        API.getJSON("/api/budgets/variance"),
        API.getJSON("/api/budgets/periods").catch(() => null),
        Auth.can("master.view", "request.create", "request.view_own")
          ? API.getJSON("/api/masters/locations").catch(() => []) : [],
      ]);
    } catch {
      if (box) box.innerHTML = `<div class="card u-mt-4">${UI.errorState({ title: "The budgets could not load", text: "Reload the page to try again." })}</div>`;
      return;
    }
    if (!box.isConnected) return;
    if (!b.rows.length && !b.locations?.length && !b.unassigned?.length) {
      box.innerHTML = `<div class="card u-mt-4">${UI.emptyState({
        title: "No budgets are set up",
        text: "Budgets are loaded with the company's master data.",
        icon: "ti-wallet",
      })}</div>`;
      return;
    }
    const places = new Map(locations.map((row) => [row.code, row.name]));
    const place = (row) => row.location_name || places.get(row.location) || "Location";
    const groups = [
      { label: "Cost centres", column: "Cost centre", rows: b.rows, holder: (row) => row.cost_centre_name || "Cost centre" },
      { label: "Places", column: UI.label("location", "Place"), rows: b.locations || [], holder: place },
    ].filter(({ rows }) => rows.length);
    const rows = groups.flatMap((group) => group.rows);
    const over = rows.filter((row) => row.over).length;
    box.innerHTML = `<div class="u-stack">
      ${UI.kpiStrip([
        { label: "Budget period", value: p ? `FY ${p.fy}` : UI.month(b.to), sub: [UI.month(b.from), UI.month(b.to)].join(" to ") },
        { label: "Budget lines", value: rows.length },
        { label: "Over budget", value: over, tone: over ? "warning" : "" },
      ], "Budget position")}
      ${UI.filterChips({ label: "Filter budgets", items: [
        { key: "all", label: "All", active: true, count: rows.length },
        { key: "over", label: "Over budget", count: over },
      ] })}
      <div data-budget-tables class="u-stack"></div>
      ${(b.unassigned || []).length ? UI.card({ title: "Commitments without a cost centre", body: UI.facets(
        b.unassigned.map((entry) => [`${place(entry)} · ${this.accountName(entry)}`, UI.money(entry.committed, true)])) }) : ""}
      ${p ? `<details class="card card-body"><summary>Financial year periods</summary><div class="filter-bar u-mt-2">
        ${p.periods.map((period) => UI.pill(`${period.label} · ${({ locked: "Locked", open: "Open", future: "Upcoming", closed: "Closed" })[period.status] || "Open"}`,
          period.status === "locked" || period.status === "closed" ? "done" : "draft")).join(" ")}</div></details>` : ""}
      <div data-budget-preview></div>
    </div>`;
    const tables = box.querySelector("[data-budget-tables]");
    const preview = box.querySelector("[data-budget-preview]");
    const draw = (filter) => {
      const shown = groups.map((group) => ({ ...group, rows: group.rows.filter((row) => filter !== "over" || row.over) }));
      tables.innerHTML = shown.map(({ label, column, rows, holder }) => UI.card({
        title: label,
        body: this.budgetTable(column, rows, holder),
      })).join("");
      tables.querySelectorAll(".suite-table-scroll").forEach((table, index) => UI.bindTable(table, { onOpen: (key, opener) =>
        show(shown[index], shown[index].rows[Number(key)], opener) }));
    };
    const show = (group, budget, opener) => {
        UI.openPreview(preview, {
          id: "budget-preview", title: group.holder(budget),
          // the Budgets page's words and rule: a chip only near or over the limit, plain words within it
          status: budget.over ? UI.statusChip("Over budget", "rejected") : budget.near ? UI.statusChip("Near limit", "waiting")
            : UI.statusChip("Within budget", "approved", { act: false }),
          owner: "Finance", amount: UI.money(budget.budget, true), nextStep: budget.over ? "Review commitments and spending" : "",
          facets: [["Account", this.esc(this.accountName(budget))], ["Available", UI.money(budget.left, true)]],
          items: UI.facts([["Held by requests", UI.money(budget.held_by_requests, true)],
            ["Held by orders", UI.money(budget.held_by_orders, true)], ["Spent", UI.money(budget.spent, true)]]),
          href: Auth.can("payment.view") ? "#/budgets-period-close/period-close" : "",
          footer: Auth.can("budget.manage") && Auth.can("payment.view")
            ? '<a class="btn btn-primary" href="#/budgets-period-close/period-close?adjust=true">Propose adjustment</a>' : "",
          activity: [],
        }, { opener });
    };
    if (groups.length) {
      draw("all");
      const target = open && groups.map((group) => [group, group.rows.find((row) => group.holder(row) === open)]).find(([, row]) => row);
      if (target) show(target[0], target[1], null);
      UI.bindFilterChips(box, draw);
    } else {
      tables.innerHTML = UI.emptyState({ title: "No budget lines", compact: true });
    }
  },
};
