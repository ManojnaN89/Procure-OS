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
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <a class="btn btn-sm" href="#/erp"><i class="ti ti-plug-connected"></i>ERP connection</a>
          <a class="btn btn-sm" href="#/mrp"><i class="ti ti-tree"></i>MRP</a>
        </div>
      </div>
      <div id="ptSummary" class="cell-muted" style="font-size:12.5px;margin-bottom:10px;"></div>
      <div id="ptBody"><div class="empty-state">Loading…</div></div>`;
    try {
      const data = await API.getJSON("/api/trace/plan");
      this.lines = data.lines || [];
    } catch {
      const box = document.getElementById("ptBody");
      if (box) box.innerHTML = `<div class="empty-state">Couldn't load the plan. Reload the page to try again.</div>`;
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
      box.innerHTML = `
        <div class="empty-next">
          <strong>No plan line yet: sync the ERP, then run MRP.</strong><br>
          The plan comes from the ERP connection; the MRP run turns it into what to make and what to buy.
          <div style="display:flex;gap:8px;margin-top:10px;">
            <a class="btn btn-primary btn-sm" href="#/erp">Open the ERP connection</a>
            <a class="btn btn-sm" href="#/mrp">Open MRP</a>
          </div>
        </div>`;
      return;
    }
    box.innerHTML = this.lines.map((line) => this.row(line)).join("");
    if (typeof Trace !== "undefined") Trace.wire(box);
  },

  row(line) {
    const state = line.state === "done" ? "done" : line.state === "blocked" ? "blocked" : "waiting";
    const note = line.state === "done"
      ? "the quotation request is out; nothing waits on a person"
      : line.state === "blocked"
        ? `stopped at ${line.stage_name.toLowerCase()}`
        : `${line.stage_name.toLowerCase()}${line.waiting_on ? ` · waiting for ${line.waiting_on}` : ""}`;
    const badge = `<span class="badge badge-${state === "done" ? "approved" : state === "blocked" ? "rejected" : "waiting"}">${state === "done" ? "complete" : state === "blocked" ? "blocked" : "in progress"}</span>`;
    return `
      <div class="panel" style="padding:0;margin-bottom:12px;">
        <div style="display:flex;justify-content:space-between;gap:12px;align-items:baseline;flex-wrap:wrap;padding:12px 16px 0;">
          <div>
            <strong style="font-size:14px;">${this.esc(line.item_code)}</strong>
            <span class="cell-muted">${this.esc(line.item_name)}</span>
            <span class="cell-muted" style="font-size:12px;">· plan line ${this.esc(line.plan_no)} · ${this.esc(line.qty)} ${this.esc(line.uom)} · due ${formatDate(line.need_by)} · ${this.esc(line.location_code)}</span>
          </div>
          <div style="display:flex;gap:8px;align-items:center;">${badge}
            ${typeof Trace !== "undefined" ? Trace.link("plan", line.plan_no, "Trace") : ""}</div>
        </div>
        <div style="padding:0 8px 8px;">${FlowStrip.plan({ stages: line.stages, current: line.stage, note, bare: true })}</div>
      </div>`;
  },
};
