/**
 * Plan to RFQ: every open production plan line through the seven stages — ERP sync, MRP run, store check,
 * shortages, purchase request, approval, RFQ. Each stage shows its record, when it happened and who it waits on;
 * clicking one opens that record. Read only: everything comes from /api/trace/plan.
 */
const PlanTrackerView = {
  lines: [],

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  async render(container) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Plan to RFQ</h1>
          <p>Every plan line the ERP sent, from the sync and the MRP run through the store check and the purchase request
             to the quotation request waiting for a buyer.</p>
        </div>
        <div class="page-actions">
          <a class="btn btn-sm" href="#/erp"><i class="ti ti-plug-connected" aria-hidden="true"></i>ERP connection</a>
          <a class="btn btn-sm" href="#/mrp"><i class="ti ti-sitemap" aria-hidden="true"></i>MRP</a>
        </div>
      </div>
      <div id="ptSummary" class="cell-muted" style="margin-bottom:10px;"></div>
      <div id="ptBody">${UI.loadingState(4, "Loading the plan lines…")}</div>`;
    try {
      const data = await API.getJSON("/api/trace/plan");
      this.lines = data.lines || [];
    } catch {
      const box = document.getElementById("ptBody");
      if (box) box.innerHTML = UI.errorState({ title: "The plan could not load", text: "Reload the page to try again." });
      return;
    }
    this.summary();
    this.draw();
  },

  summary() {
    const box = document.getElementById("ptSummary");
    if (!box) return;
    if (!this.lines.length) {
      box.textContent = "";
      return;
    }
    const waiting = {};
    this.lines.forEach((line) => {
      if (line.state === "done") return;
      const key = `${line.stage_name}${line.waiting_on ? `: ${line.waiting_on}` : ""}`;
      waiting[key] = (waiting[key] || 0) + 1;
    });
    const parts = Object.entries(waiting).map(([key, n]) => `${n} waiting for ${this.esc(key)}`);
    box.innerHTML = `${plural(this.lines.length, "plan line")}${parts.length ? ` · ${parts.join(" · ")}` : " · all of them at the RFQ"}`;
  },

  draw() {
    const box = document.getElementById("ptBody");
    if (!box) return;
    if (!this.lines.length) {
      box.innerHTML = UI.emptyState({
        title: "No plan line yet: sync the ERP, then run MRP.",
        text: "The plan comes from the ERP connection; the MRP run turns it into what to make and what to buy.",
        actions: `<a class="btn btn-primary btn-sm" href="#/erp">Open the ERP connection</a>
                  <a class="btn btn-sm" href="#/mrp">Open MRP</a>`,
        icon: "ti-route",
      });
      return;
    }
    box.innerHTML = this.lines.map((line) => this.row(line)).join("");
    if (typeof Trace !== "undefined") Trace.wire(box);
  },

  /** One plan line: what it is, where it stands, and its seven stages as the shared stage strip. */
  row(line) {
    const state = line.state === "done" ? "done" : line.state === "blocked" ? "blocked" : "waiting";
    const note = line.state === "done"
      ? "the quotation request is out; nothing waits on a person"
      : line.state === "blocked"
        ? `stopped at ${line.stage_name}`
        : `${line.stage_name}${line.waiting_on ? ` · waiting for ${line.waiting_on}` : ""}`;
    const pill = UI.pill(
      state === "done" ? "complete" : state === "blocked" ? "blocked" : "in progress",
      state === "done" ? "done" : state === "blocked" ? "blocked" : "waiting",
    );
    const stages = (line.stages || []).map((st, i) => {
      const key = String(st.key || "");
      const stageState = String(st.state || st.status || "todo");
      const name = st.name || planStageName(key);
      const meta = (stageState === "waiting" ? [st.who, st.no] : [st.no, st.who]).filter(Boolean).join(" · ");
      return {
        name,
        meta: meta || PLAN_STATE_WORDS[stageState] || "",
        state: ["done", "waiting", "blocked", "todo"].includes(stageState) ? stageState : "todo",
        current: st.key === line.stage,
        href: st.href || (PLAN_STAGES.find((s) => s.key === key) || {}).screen || "#/plan-tracker",
        index: i,
      };
    });
    return `<section class="card" style="margin-bottom:12px;">
      <div class="card-head">
        <div style="min-width:0;">
          <h2 class="card-title nowrap">${this.esc(line.item_code)} <span class="cell-muted" style="font-weight:var(--weight-medium);">${this.esc(line.item_name)}</span></h2>
          <p class="card-sub">Plan line ${this.esc(line.plan_no)} · ${this.esc(formatQty(line.qty))} ${this.esc(line.uom)} · due ${formatDate(line.need_by)} · ${this.esc(line.location_code)}</p>
        </div>
        <div class="card-actions">${pill}
          ${typeof Trace !== "undefined" ? Trace.link("plan", line.plan_no, "Trace") : ""}</div>
      </div>
      <div class="card-body" style="padding:var(--space-3) var(--space-3) 0;">
        ${UI.stageStrip({ stages, bare: true, label: `Stages of plan line ${line.plan_no}` })}
        <p class="card-sub" style="margin:8px 0 12px;">${this.esc(note)}</p>
      </div>
    </section>`;
  },
};
