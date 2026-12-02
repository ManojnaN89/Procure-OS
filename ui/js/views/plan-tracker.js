/**
 * Plan to RFQ: a worklist and a record of one production order's progress and components.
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

  stageLink(stage) {
    const route = /^#\/([\w-]+)(?:\/|\?|$)/.exec(stage.href || "")?.[1];
    const permissions = {
      erp: ["admin.erp"], mrp: ["mrp.run"], "store-check": ["material.manage"],
      shortages: ["stock.view"],
      "material-requests": ["material.manage"], "purchase-orders": ["po.create", "po.send", "po.approve"],
      requisitions: ["request.view", "request.view_own", "request.create", "audit.view"],
      rfqs: ["rfq.create", "rfq.send", "po.approve", "contract.manage", "contract.activate", "audit.view"],
    }[route];
    if (permissions && Auth.can(...permissions)) return stage.href;
    return route === "material-requests" && stage.no && Auth.can("track.view") ? TrackView.href(stage.no) : "";
  },

  product(line) {
    return Master.name(line.item_name, line.item_code, this.items.get(line.item_code) || "Production order");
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
      ${this.record ? "" : `<div class="page-header page-header-row">
        <div>
          <h1>Plan tracker</h1>
          <div class="cell-muted" data-plan-date></div>
        </div>
        ${links ? `<div class="page-actions">${links}</div>` : ""}
      </div>`}
      <div id="ptKpis"></div>
      <div id="ptBody">${UI.loadingState(5, "Loading the plan lines…")}</div>`;

    const host = container.querySelector("#ptBody");
    const canReadStock = typeof Auth !== "undefined" && Auth.can("stock.view");
    const canReadRfqs = typeof Auth !== "undefined" && ["rfq.create", "rfq.send", "po.approve"].some((code) => Auth.can(code));
    const [plan, shortages, rfqs, readiness] = await Promise.allSettled([
      API.getJSON(this.planUrl(this.record)),
      !this.record && canReadStock ? API.getJSON("/api/shortages") : Promise.resolve(null),
      !this.record && canReadRfqs ? API.getJSON("/api/rfqs") : Promise.resolve(null),
      !this.record ? API.getJSON("/api/demand/plan-readiness") : Promise.resolve(null),
    ]);
    if (!host.isConnected) return;
    if (plan.status !== "fulfilled") {
      const error = plan.reason;
      host.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "the plan" })
        : UI.errorState({
          title: "The plan could not load",
          text: (error && error.detail) || "Reload the page to try again. The plan comes from the ERP connection and the MRP runs.",
        });
      return;
    }
    const progress = readiness.status === "fulfilled" ? readiness.value?.rows || [] : [];
    const production = new Map(progress.filter((row) => row.kind === "production_order")
      .map((row) => [`${row.location_code}/${row.plan_no}`, row]));
    this.lines = (plan.value.lines || []).map((line) => ({
      ...line, readiness: production.get(`${line.location_code}/${line.plan_no}`),
    }));
    this.lines.push(...progress.filter((row) => row.kind === "joiner").map((row) => ({
      ...row, item_name: row.department || "Joiner kits", readiness: row, stages: [],
      state: row.items && row.ready === row.items ? "done" : row.short ? "blocked" : "waiting",
      stage_name: row.items && row.ready === row.items ? "Kits ready" : row.short ? "Short" : "Waiting for kits",
    })));
    const [items, places] = await Promise.all([
      Master.itemNames(this.lines.filter((line) => !line.item_name || line.item_name === line.item_code).map((line) => line.item_code)),
      Master.placeNames(),
    ]);
    if (!host.isConnected) return;
    this.items = items;
    this.places = places;
    if (this.record) {
      this.fullPage(host, this.lines[0]);
      return;
    }
    this.asOf = plan.value.as_of || "";
    const asOf = container.querySelector("[data-plan-date]");
    if (asOf && this.asOf) asOf.textContent = `Four-week view · As of ${UI.date(this.asOf)}`;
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
      rfqsKnown ? { label: "Quotations out", value: sent.length, sub: due ? UI.date(due) : "",
        href: this.stageLink({ href: "#/rfqs" }) } : null,
    ].filter(Boolean);
    box.innerHTML = UI.kpiRow(cards, "Plan summary");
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
    const states = [["all", "All"], ["short", "Short"], ["production", "Production"], ["joiners", "Joiners"],
      ["waiting", "Waiting"], ["blocked", "Blocked"], ["done", "Complete"]];
    const count = (key) => this.lines.filter((line) => this.matchesFilter(line, key)).length;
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
          <div class="u-row u-mb-2" aria-label="Readiness key">${UI.statusChip("Ready", "done")} ${UI.statusChip("On order", "waiting")}
            ${UI.statusChip("Short", "blocked")}</div>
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
      if (!this.matchesFilter(line, this.filter)) return false;
      if (!needle) return true;
      return [line.plan_no, line.item_code, line.item_name, line.location_code, line.stage_name]
        .some((value) => String(value || "").toLowerCase().includes(needle));
    });
  },

  matchesFilter(line, filter) {
    if (filter === "all") return true;
    if (filter === "short") return Boolean(line.readiness?.short);
    if (filter === "production") return line.kind !== "joiner";
    if (filter === "joiners") return line.kind === "joiner";
    return line.state === filter;
  },

  weekBlock(line, week) {
    const inside = (date) => date && week.from <= date && week.through >= date;
    const need = inside(line.need_by);
    const current = inside(this.asOf || businessToday());
    const facts = line.readiness;
    if (!need && !current) return '<span aria-hidden="true" style="display:block;background:var(--color-surface-sunken);border-radius:6px;text-align:center">—</span>';
    const ready = facts?.items && facts.ready === facts.items;
    const short = Boolean(facts?.short);
    const when = line.kind === "joiner" ? "Join" : "Build";
    const status = [
      current && short ? `${plural(facts.short, "item")} short` : "",
      current && facts?.on_order ? `${plural(facts.on_order, "item")} on order` : "",
      current && ready ? (line.kind === "joiner" ? "Kits ready" : "Ready") : "",
      need ? short ? `${when} at risk` : facts ? when : "Needed" : "",
    ].filter(Boolean).join(" · ");
    if (!status) return UI.tableText("—", "cell-muted");
    const tone = short ? "danger" : ready ? "success" : "warning";
    return `<span style="display:block;padding:4px 6px;text-align:center;border-radius:6px;background:var(--color-${tone}-soft);color:var(--color-${tone}-text)">${this.esc(status)}</span>`;
  },

  weeks() {
    const start = new Date(this.asOf || businessToday());
    start.setUTCDate(start.getUTCDate() - ((start.getUTCDay() + 6) % 7));
    const date = (offset) => new Date(start.getTime() + offset * 86400000).toISOString().slice(0, 10);
    return Array.from({ length: 4 }, (_, index) => {
      const from = date(index * 7);
      const through = date(index * 7 + 6);
      return { key: `week${index + 1}`, from, through, label: `${UI.date(from).replace(/ \d{4}$/, "")} – ${UI.date(through).replace(/ \d{4}$/, "")}` };
    });
  },

  table() {
    const box = document.getElementById("ptTable");
    if (!box) return;
    const lines = this.matching();
    const weeks = this.weeks();
    const summary = document.getElementById("ptSummary");
    if (summary) summary.textContent = lines.length === this.lines.length ? this.summary() : `${plural(lines.length, "plan line")} shown · ${this.lines.length} total`;
    box.innerHTML = UI.dataTable({
      label: "Plan lines", open: true, empty: "No matching plan lines",
      columns: [
        { key: "item", label: "Plan line" },
        ...weeks.map(({ key, label }) => ({ key, label, sort: false })),
        { key: "readiness", label: "Readiness", numeric: true, width: 90 },
        { key: "stage", label: "Current stage" },
        { key: "actions", label: "", sort: false },
      ],
      rows: lines.map((line, index) => {
        const stage = this.activeStage(line);
        const blocker = line.state === "blocked" ? UI.displayText(stage.detail || "Blocked", { wholeMoney: true }) : "—";
        const actionHref = stage.action && this.stageLink(stage);
        const tone = { done: "done", blocked: "blocked", waiting: "waiting" }[line.state] || "info";
        return {
          key: index, group: line.kind === "joiner" ? "Joiner plan (kits)" : "Production orders",
          values: { item: line.item_name, quantity: line.qty, due: line.need_by, stage: line.stage_name, owner: line.waiting_on, blocker,
            readiness: line.readiness?.readiness_pct },
          cells: {
            item: UI.recordButton(this.product(line)) + `<div>${UI.documentNumber(line.plan_no)}${line.qty ? ` · ${this.esc(UI.quantity(line.qty, line.uom))}` : ""}</div>` +
              (line.need_by ? `<div class="cell-muted">Need by ${UI.date(line.need_by)}</div>` : ""),
            ...Object.fromEntries(weeks.map((week) => [week.key, this.weekBlock(line, week)])),
            readiness: line.readiness?.readiness_pct != null ? `${line.readiness.readiness_pct}%` : UI.tableText("No data yet", "cell-muted"),
            stage: UI.statusChip(line.stage_name || "—", tone) + (line.waiting_on || stage.who ? UI.tableText(line.waiting_on || stage.who, "cell-muted") : "") +
              (line.state === "blocked" ? UI.tableText(blocker, "cell-muted") : ""),
            actions: actionHref ? `<a href="${this.esc(actionHref)}">${this.esc(stage.action)}</a>` : "",
          },
        };
      }),
    });
    UI.bindTable(box, { onOpen: (key, opener) => {
      const line = lines[Number(key)];
      if (line.kind !== "joiner") return this.preview(box, line, opener);
      const href = this.stageLink({ href: `#/material-requests/${encodeURIComponent(line.material_request)}`, no: line.material_request });
      const data = line.readiness;
      UI.openPreview(box, { id: "plan-kit", title: `Joiner kits · ${line.item_name}`, number: line.material_request, href,
        facets: [["Start date", UI.date(line.need_by)], ["Ready", `${data.ready} of ${data.items} items`]] }, { opener });
    } });
  },

  activeStage(line) {
    return (line.stages || []).find((stage) => stage.key === line.stage) || {};
  },

  planUrl(no) {
    return "/api/trace/plan" + (no ? `?plan_no=${encodeURIComponent(no)}` : "");
  },

  activity(line) {
    return (line.stages || []).filter((stage) => stage.at).map((stage) => ({
      title: stage.name || planStageName(stage.key), date: stage.at,
      detail: [stage.who, stage.no, UI.displayText(stage.detail)].filter(Boolean).join(" · "),
    }));
  },

  progress(line) {
    const stages = line.stages || [];
    const index = stages.findIndex((stage) => stage.key === line.stage);
    const position = line.state === "done" ? stages.length : Math.max(index + 1, 0);
    const stage = this.activeStage(line);
    const label = line.stage_name || "Current stage";
    return `<div class="u-stack-sm u-mb-3">
      <strong>${this.esc(label)}</strong>
      <span class="cell-muted">${this.esc([line.waiting_on || stage.who, line.state === "blocked" && UI.displayText(stage.detail)].filter(Boolean).join(" · "))}</span>
      ${stages.length ? `<progress class="plan-progress" max="${stages.length}" value="${position}" aria-label="${this.esc(label)}"></progress>` : ""}
    </div>`;
  },

  components(line) {
    const rows = line.components || [];
    if (!rows.length) return UI.recordEmpty("No components recorded for this plan line yet.");
    return UI.dataTable({
      label: "Components", open: true,
      columns: [
        { key: "item", label: "Component" }, { key: "qty", label: "Quantity", numeric: true },
        { key: "due", label: "Need by" }, { key: "stage", label: "Stage" }, { key: "record", label: "Document" },
      ],
      rows: rows.map((row, key) => ({
        key, values: { ...row, due: row.need_by, record: row.no },
        cells: {
          item: UI.recordButton(row.item || "Component", row.item_code), qty: Master.qty(row.qty, row.uom), due: UI.date(row.need_by),
          stage: UI.statusChip(row.stage, planTone(row.state)),
          record: row.no ? UI.documentNumber(row.no, { href: this.stageLink(row) }) : "—",
        },
      })),
    });
  },

  bindComponents(root, line) {
    UI.bindTable(root.querySelector("[data-plan-components]"), { onOpen: (key) => {
      const item = line.components[Number(key)];
      root.querySelector("[data-plan-component]").innerHTML = UI.formSection(item.item || "Component", UI.facts([
        ["Quantity", Master.qty(item.qty, item.uom)], ["Need by", UI.date(item.need_by)],
        ["Stage", this.esc(item.stage)], ["Document", item.no ? UI.documentNumber(item.no, { href: this.stageLink(item) }) : "—"],
      ]));
    } });
  },

  recordOptions(line) {
    const stage = this.activeStage(line);
    const completed = (line.stages || []).at(-1) || {};
    const blocked = (line.components || []).filter((row) => row.state === "blocked").length;
    const next = stage.action || (line.state === "done"
      ? completed.action || (completed.no ? "Follow the quotation" : "Stores issue the material when needed")
      : stage.detail || "Follow the current stage");
    const href = this.stageLink(line.state === "done" ? completed : stage);
    return {
      id: "plan-preview", title: this.product(line), number: line.plan_no,
      href: "#/plan-tracker?plan=" + encodeURIComponent(line.plan_no),
      status: UI.statusChip(({ done: "Complete", blocked: "Blocked", waiting: "Waiting", todo: "In progress" })[line.state] || "—", planTone(line.state)),
      owner: line.waiting_on || stage.who || completed.who || "—", nextStep: UI.displayText(next),
      facets: [["Due", UI.date(line.need_by)],
        ["Quantity", Master.qty(line.qty, line.uom)],
        [Labels.term("location"), this.esc(line.location_name || this.places.get(line.location_code) || "—")],
        ["Blocker", line.state === "blocked" ? this.esc(UI.displayText(stage.detail || "Review required"))
          : blocked ? this.esc(`${plural(blocked, "component")} to review`) : "—"]],
      insight: UI.insight({
        summary: [`Asked ${formatQty(line.qty)} ${UI.unit(line.uom)}`, UI.displayText(stage.detail || completed.detail),
          UI.date(line.stages?.[0]?.at)].filter(Boolean).join(" · "),
      }),
      activity: this.activity(line),
      footer: href ? `<a class="btn btn-primary" href="${this.esc(href)}">${this.esc({
        erp: "Open ERP", mrp: "Open MRP", check: "Open stock check", shortage: "Review shortages",
        request: "Open request", approval: "Open request", rfq: "Open RFQ",
      }[stage.key || completed.key] || "Open next step")}</a>` : "",
    };
  },

  fullPage(host, line) {
    if (!line) {
      host.innerHTML = UI.emptyState({ title: "Plan line unavailable", actions: UI.backLink("#/plan-tracker", "Plan to RFQ") });
      return;
    }
    const options = this.recordOptions(line);
    host.innerHTML = UI.backLink("#/plan-tracker", "Plan to RFQ") + UI.objectHeader({
      ...options, facets: [["Owner", this.esc(options.owner)], ["Next step", this.esc(options.nextStep)], ...options.facets],
      actions: options.footer,
    }) + this.progress(line) + `<div class="suite-record-layout">
      <div>${UI.formSection("Components", `<div data-plan-components>${this.components(line)}</div><div data-plan-component></div>`)}</div>
      <div>${options.insight}${UI.formSection("Activity", options.activity.length ? UI.timeline(options.activity) :
        UI.recordEmpty("No activity recorded."))}</div>
    </div>`;
    if (line.components?.length) this.bindComponents(host, line);
  },

  async preview(host, line, opener) {
    const panel = UI.openPreview(host, {
      ...this.recordOptions(line),
      items: this.progress(line) + '<div data-plan-components>' + UI.skeletonRows(3, "Loading components") + '</div>',
    }, { opener });
    const items = panel.querySelector("[data-plan-components]");
    try {
      const data = await API.getJSON(this.planUrl(line.plan_no));
      if (!items.isConnected) return;
      const detail = data.lines?.[0];
      if (!detail) {
        items.innerHTML = UI.recordEmpty("This plan line is no longer open.");
        return;
      }
      UI.refreshPanel(panel, {
        ...this.recordOptions(detail),
        items: this.progress(detail) + `<div data-plan-components>${this.components(detail)}</div><div data-plan-component></div>`,
      });
      if (detail.components?.length) this.bindComponents(panel, detail);
    } catch (error) {
      if (items.isConnected) items.innerHTML = UI.errorState({ title: "Components unavailable", text: error.detail || "Open the full page to try again." });
    }
  },
};
