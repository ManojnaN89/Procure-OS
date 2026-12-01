/**
 * Plan to RFQ: every open plan line the ERP sent, through the seven stages — ERP sync, MRP run, store check,
 * shortages, purchase request, approval, RFQ. The Stitch layout's weekly matrix becomes one row per plan line (the
 * API gives no week number on a line, so none is invented); each stage cell shows its own state, record and person.
 *
 * A13a kit: .page-header/.page-actions, .kpi, .card, .filter-bar/.chip, .table-wrap > table.data-table, .pill,
 * .doc-no, .stage-strip, UI.kpi/UI.pill/UI.stageStrip/UI.card/UI.emptyState/UI.loadingState/UI.errorState.
 * Read only: everything comes from /api/trace/plan, /api/shortages and /api/rfqs (the tracker endpoint is
 * /api/trace/plan; there is no /api/plan-tracker route).
 */
const PlanTrackerView = {
  lines: [],
  shortages: 0,
  rfqs: [],
  asOf: "",
  filter: "all",

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  can(permission) {
    return typeof Auth !== "undefined" && Auth.can(permission);
  },

  /** The doors to the ERP connection and MRP, only for people who may open them. */
  links(primary) {
    const erp = this.can("admin.erp")
      ? `<a class="btn btn-sm${primary ? " btn-primary" : ""}" href="#/erp"><i class="ti ti-plug-connected" aria-hidden="true"></i>${primary ? "Open the ERP connection" : "ERP connection"}</a>` : "";
    const mrp = this.can("mrp.run")
      ? `<a class="btn btn-sm" href="#/mrp"><i class="ti ti-sitemap" aria-hidden="true"></i>${primary ? "Open MRP" : "MRP"}</a>` : "";
    return erp + mrp;
  },

  async render(container, params = {}) {
    this.filter = "all";
    this.record = params.plan || "";
    const links = this.links(false);
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Plan to RFQ</h1>
        </div>
        ${links ? `<div class="page-actions">${links}</div>` : ""}
      </div>
      <div id="ptKpis"></div>
      <div id="ptBody">${UI.loadingState(5, "Loading the plan lines…")}</div>`;

    const canReadStock = typeof Auth !== "undefined" && Auth.can("stock.view");
    const canReadRfqs = typeof Auth !== "undefined" && ["rfq.create", "rfq.send", "po.approve"].some((code) => Auth.can(code));
    const [plan, shortages, rfqs] = await Promise.allSettled([
      API.getJSON("/api/trace/plan"),
      canReadStock ? API.getJSON("/api/shortages") : Promise.resolve(null),
      canReadRfqs ? API.getJSON("/api/rfqs") : Promise.resolve(null),
    ]);
    if (!document.getElementById("ptBody")) return; // the person has already gone to another page
    if (plan.status !== "fulfilled") {
      const error = plan.reason;
      document.getElementById("ptBody").innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "the plan", error })
        : UI.errorState({
          title: "The plan could not load",
          text: (error && error.detail) || "Reload the page to try again. The plan comes from the ERP connection and the MRP runs.",
        });
      return;
    }
    this.lines = plan.value.lines || [];
    this.asOf = plan.value.as_of || "";
    const shortageRows = shortages.status === "fulfilled" && Array.isArray(shortages.value) ? shortages.value : null;
    this.shortages = shortageRows ? shortageRows.length : 0;
    this.rfqs = rfqs.status === "fulfilled" ? rfqs.value || [] : [];
    this.drawKpis(!!shortageRows, rfqs.status === "fulfilled");
    this.draw();
  },

  drawKpis(shortagesKnown, rfqsKnown) {
    const box = document.getElementById("ptKpis");
    if (!box) return;
    if (!this.lines.length) {
      box.innerHTML = "";
      return;
    }
    const waiting = this.lines.filter((line) => line.state === "waiting" || line.state === "blocked").length;
    const names = [...new Set(this.lines.filter((line) => line.state !== "done" && line.waiting_on).map((line) => line.waiting_on))];
    const sent = this.rfqs.filter((r) => r.status === "sent");
    const due = sent.map((r) => r.due_date).filter(Boolean).sort()[0];
    const cards = [
      { label: "Plan lines", value: this.lines.length },
      { label: "Awaiting action", value: waiting, sub: names[0] || "" },
      shortagesKnown ? { label: "Shortages", value: this.shortages, href: "#/shortages" } : null,
      rfqsKnown ? { label: "Quotations out", value: sent.length, sub: due ? UI.date(due) : "", href: "#/rfqs" } : null,
    ].filter(Boolean);
    box.innerHTML = UI.kpiStrip(cards, "Plan summary");
  },

  draw() {
    const box = document.getElementById("ptBody");
    if (!box) return;
    if (!this.lines.length) {
      box.innerHTML = `<div class="card">${UI.emptyState({
        title: "No plan lines",
        actions: this.links(true),
        icon: "ti-route",
      })}</div>`;
      return;
    }
    const states = [["all", "All"], ["waiting", "Waiting"], ["blocked", "Blocked"], ["done", "Complete"]];
    const count = (key) => (key === "all" ? this.lines.length : this.lines.filter((line) => line.state === key).length);
    box.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div>
            <h2 class="card-title">Plan Lines</h2>
            <p class="card-sub" id="ptSummary">${this.summary()}</p>
          </div>
        </div>
        <div class="card-body">
          <div class="filter-bar" role="group" aria-label="Filter the plan lines">
            <label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search the plan lines</span>
              <input id="ptSearch" type="search" placeholder="Plan line, item code or name" autocomplete="off"></label>
            ${UI.filterChips({ label: "Plan status", items: states.map(([key, label]) => ({
              key, label, count: count(key), active: this.filter === key,
            })) })}
          </div>
          <div class="table-wrap" id="ptTable"></div>
        </div>
      </div>`;
    UI.bindSearch(document.getElementById("ptSearch"), () => this.table());
    UI.bindFilterChips(box, (key) => {
      this.filter = key;
      this.table();
    });
    this.table();
  },

  summary() {
    const waiting = this.lines.filter((line) => line.state === "waiting" || line.state === "blocked").length;
    const done = this.lines.filter((line) => line.state === "done").length;
    return `${plural(this.lines.length, "plan line")}, ${done} at the RFQ${waiting ? `, ${waiting} waiting on a person` : ""}`;
  },

  matching() {
    const needle = (document.getElementById("ptSearch")?.value || "").trim().toLowerCase();
    return this.lines.filter((line) => {
      if (this.record && line.plan_no !== this.record) return false;
      if (this.filter !== "all" && line.state !== this.filter) return false;
      if (!needle) return true;
      return [line.plan_no, line.item_code, line.item_name, line.location_code, line.stage_name]
        .some((value) => String(value || "").toLowerCase().includes(needle));
    });
  },

  table() {
    const box = document.getElementById("ptTable");
    if (!box) return;
    const lines = this.matching();
    const summary = document.getElementById("ptSummary");
    if (summary) summary.textContent = lines.length === this.lines.length ? this.summary() : `${plural(lines.length, "plan line")} shown · ${this.lines.length} total`;
    box.innerHTML = UI.dataTable({
      label: "Plan lines", open: true, empty: "No matching plan lines",
      columns: [
        { key: "item", label: "Plan line" }, { key: "quantity", label: "Quantity", numeric: true },
        { key: "due", label: "Due" }, { key: "stage", label: "Current stage" },
        { key: "owner", label: "Owner" }, { key: "blocker", label: "Blocker" },
        { key: "actions", label: "", sort: false },
      ],
      rows: lines.map((line, index) => {
        const stage = this.activeStage(line);
        const blocker = line.state === "blocked" ? stage.detail || "Blocked" : "—";
        const tone = { done: "done", blocked: "blocked", waiting: "waiting" }[line.state] || "info";
        return {
          key: index, values: { item: line.item_name, quantity: line.qty, due: line.need_by, stage: line.stage_name, owner: line.waiting_on, blocker },
          cells: {
            item: UI.recordButton(line.item_name || line.item_code, line.plan_no),
            quantity: UI.tableText(formatQty(line.qty) + " " + line.uom), due: UI.date(line.need_by),
            stage: UI.statusChip(line.stage_name || "—", tone),
            owner: UI.tableText(line.waiting_on || stage.who || "—"), blocker: UI.tableText(blocker),
            actions: stage.action && stage.href ? `<a href="${this.esc(stage.href)}">${this.esc(stage.action)}</a>` : "",
          },
        };
      }),
    });
    UI.bindTable(box, { onOpen: (key, opener) => this.preview(box, lines[Number(key)], opener) });
    if (this.record && lines.length === 1) box.insertAdjacentHTML("beforeend", this.trail(lines[0]));
    if (typeof Trace !== "undefined") Trace.wire(box);
  },

  activeStage(line) {
    return (line.stages || []).find((stage) => stage.key === line.stage) || {};
  },

  trail(line) {
    return UI.timeline((line.stages || []).map((stage) => ({
      title: stage.name || planStageName(stage.key), date: stage.at,
      detail: [PLAN_STATE_WORDS[stage.state] || stage.state, stage.who, stage.no, stage.detail].filter(Boolean).join(" · "),
    }))) + '<div class="btn-row">' + (line.stages || []).filter((stage) => stage.href).map((stage) =>
      `<a class="btn btn-sm" href="${this.esc(stage.href)}">${this.esc(stage.no || stage.action || stage.name)}</a>`).join("") +
      (typeof Trace !== "undefined" ? Trace.link("plan", line.plan_no, "Trace") : "") + "</div>";
  },

  preview(host, line, opener) {
    const panel = UI.openPreview(host, {
      id: "plan-preview", title: line.item_name || line.item_code, number: line.plan_no,
      href: "#/plan-tracker?plan=" + encodeURIComponent(line.plan_no),
      status: UI.statusChip(line.stage_name || "—", line.state === "blocked" ? "blocked" : line.state === "done" ? "done" : "waiting"),
      facets: [["Owner", this.esc(line.waiting_on || "—")], ["Due", UI.date(line.need_by)],
        ["Quantity", this.esc(formatQty(line.qty) + " " + line.uom)],
        [Labels.term("location"), this.esc(line.location_name || line.location_code)]],
      body: this.trail(line),
    }, { opener });
    if (typeof Trace !== "undefined") Trace.wire(panel);
  },
};
