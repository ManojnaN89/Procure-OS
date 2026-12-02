/** Read-only pipeline and approval coverage for the active work view. */
const ProcurementOverviewView = (() => {
  const route = "procurement-overview";
  const esc = escapeHtml;
  const approvalStages = ["request_approval", "po_approval"];
  const buckets = { "0-2": "0–2 days", "3-7": "3–7 days", "8-14": "8–14 days", "15+": "15+ days" };
  const flow = [
    ["Requests", ["request_approval"], "Awaiting approval"],
    ["Approved", ["sourcing"], "Awaiting sourcing"],
    ["Sourced", ["rfq_out", "award"], "Awaiting quotes or award"],
    ["Ordered", ["po_approval", "po_sent", "awaiting_receipt"], "Awaiting approval, confirmation or delivery"],
    ["Received", ["awaiting_invoice"], "Awaiting invoice"],
    ["Invoiced", ["invoice_blocked", "awaiting_payment"], "Awaiting release or payment"],
    ["Paid", [], "Invoices paid in this period"],
  ];

  function installStyles() {
    if (document.getElementById("procurement-overview-styles")) return;
    const style = document.createElement("style");
    style.id = "procurement-overview-styles";
    style.textContent = `
      .overview-flow-scroll { padding: 0 var(--dash-inset) var(--dash-inset); overflow-x: auto; }
      .overview-flow { display: grid; grid-template-columns: repeat(7, minmax(7.5rem, 1fr)); gap: var(--space-2); }
      .overview-flow-step {
        display: grid; grid-template-rows: auto auto auto 1fr; align-items: start;
        gap: var(--space-1); padding: var(--space-2); border: 1px solid var(--dash-border);
        border-radius: var(--radius-md); color: var(--color-text); text-decoration: none;
      }
      a.overview-flow-step:hover { background: var(--color-hover); }
      .overview-flow-step strong { font-size: var(--text-xl); font-variant-numeric: tabular-nums; }
      .overview-flow-step small { color: var(--dash-muted); line-height: 1.25; }
      .overview-flow-step .overview-flow-stuck { color: var(--color-danger-text); }
      .overview-flow-step .dashboard-coverage { margin: 0; }
      .overview-summary, .overview-share { padding: 0 var(--dash-inset) var(--dash-inset); }
      .overview-summary > strong { display: block; margin-block-end: var(--space-2); font-size: var(--text-xl); }
      .overview-summary .dashboard-coverage { margin-block-start: 0; }
      .overview-share { display: flex; align-items: center; gap: var(--space-3); }
      .overview-share-ring {
        position: relative; display: grid; place-items: center; flex: 0 0 4.75rem; width: 4.75rem; height: 4.75rem;
        border-radius: 50%; background: conic-gradient(var(--color-primary) var(--overview-share), var(--color-border) 0);
      }
      .overview-share-ring::before {
        content: ""; position: absolute; inset: 6px; border-radius: 50%; background: var(--color-surface);
      }
      .overview-share-ring strong { position: relative; }
      .overview-cycle .dashboard-bars > * { display: grid; grid-template-columns: minmax(9rem, 2fr) minmax(4rem, 3fr) 4rem; align-items: center; }
      .overview-cycle-value { text-align: end; white-space: nowrap; font-variant-numeric: tabular-nums; }
      .overview-title-actions { align-items: baseline; }
      .overview-title-actions .dash-mode { white-space: nowrap; }
      @media (max-width: 560px) {
        .overview-cycle .dashboard-bars > * { grid-template-columns: minmax(6rem, 2fr) minmax(3rem, 2fr) 4rem; }
      }
    `;
    document.head.append(style);
  }
  function roleFor(me) {
    return (typeof WorkViews !== "undefined" && WorkViews.active()) || me?.primary_role_key;
  }

  function href(params = {}) {
    const query = new URLSearchParams(Object.entries(params).filter(([, value]) => value));
    return `#/${route}${query.size ? `?${query}` : ""}`;
  }

  function source(path, location, bucket, approvalSummary) {
    const query = new URLSearchParams();
    if (location) query.set("location", location);
    if (bucket) query.set("bucket", bucket);
    if (approvalSummary) query.set("approval_summary", "true");
    return `/api/control-tower${path}${query.size ? `?${query}` : ""}`;
  }

  function failure(what, error) {
    return error?.status === 403 ? UI.noAccess({ what })
      : UI.errorState({ title: `Unable to load ${what}`, text: "Reload the page to try again." });
  }

  function read(api, url) { return AutomatedReportView.read((path) => api.getJSON(path), url); }
  async function stageFor(api, stage, locations, bucket, approvalSummary = false) {
    const results = await Promise.all(locations.map((plant) => read(api, source("/" + stage, plant, bucket, approvalSummary))));
    const views = results.flatMap((result) => result.data ? [result.data] : []);
    const rows = views.flatMap((view) => view.rows).sort((a, b) => b.age_days - a.age_days || a.id.localeCompare(b.id));
    return { ...views[0], rows, error: results.find((result) => result.error)?.error };
  }

  async function coverageFor(api, locations, personal = DashKit.approvals(api)) {
    const [requests, orders, decisions] = await Promise.all([
      stageFor(api, approvalStages[0], locations, null, true), stageFor(api, approvalStages[1], locations, null, true),
      personal,
    ]);
    const rows = [[requests.rows, "request"], [orders.rows, "order"]]
      .flatMap(([stages, kind]) => {
        return stages.map((stage) => {
          const summary = stage.approval_summary;
          const delayed = Boolean(summary?.reminded_at);
          const routing = kind === "order" && Boolean(summary?.hold_reason?.startsWith("Nobody may approve it:"));
          const status = routing ? "Routing gap" : delayed ? "Approval reminder" : summary?.status === "draft"
            ? "Draft order" : "Awaiting approval";
          const reason = summary?.hold_reason || (delayed ? `Reminded on ${DashKit.date(summary.reminded_at)}` : summary?.route_reason || status);
          return { ...stage, ref: stage.id, plant: stage.location, kind, delayed, routing, status,
            owner: summary?.owner || (routing ? "Approval rules administrator" : "—"), reason };
        });
      }).sort((a, b) => Number(b.routing) - Number(a.routing) || Number(b.delayed) - Number(a.delayed) ||
        b.age_days - a.age_days || a.ref.localeCompare(b.ref));
    return { rows, personal: decisions.items, error: requests.error || orders.error,
      personalError: decisions.error };
  }

  async function towerFor(api, locations) {
    const results = await Promise.all(locations.map((plant) => read(api, source("", plant))));
    const views = results.flatMap((result) => result.data ? [result.data] : []);
    const error = results.find((result) => result.error)?.error;
    if (views.length <= 1) return { data: views[0], error };
    const stages = new Map();
    for (const stage of views.flatMap((view) => view.stages)) {
      const total = stages.get(stage.stage) || { ...stage, count: 0, valuePaise: null, buckets: {}, by_location: {}, oldest_days: 0 };
      total.count += stage.count;
      const value = AutomatedReportView.paise(stage.value);
      if (value != null) total.valuePaise = (total.valuePaise ?? 0n) + value;
      total.oldest_days = Math.max(total.oldest_days, stage.oldest_days);
      for (const bucket of Object.keys(buckets)) total.buckets[bucket] = (total.buckets[bucket] || 0) + stage.buckets[bucket];
      Object.assign(total.by_location, stage.by_location);
      stages.set(stage.stage, total);
    }
    return { data: { as_of: views[0].as_of, locations, stages: [...stages.values()] }, error };
  }

  function link(target, label, css = "dash-text-link") {
    return `<a class="${css}" href="${esc(target)}">${esc(label)}</a>`;
  }

  function slot(span, body) {
    return `<div class="dash-slot" data-dash-span="${span}" style="--dash-span:${span}">${body}</div>`;
  }

  function placeName(code, name) {
    const label = UI.placeName(code, name);
    return label && label !== code ? label : code ? "Unnamed plant" : "";
  }

  function overviewHeader({ tower, location, locations, director, period, periods, names = new Map() }) {
    const allPlants = director && !locations.length;
    const choices = allPlants ? tower?.locations || [] : locations;
    const placeLabel = (place) => placeName(place, names.get(place));
    const picker = (allPlants ? choices.length > 0 : choices.length > 1) ? `<form class="dash-header-form" data-overview-filter>
      ${UI.filterSelect({ label: "Plant", name: "plant", value: location, options:
        [["", allPlants ? "All plants" : "All assigned plants"], ...choices.map((place) => [place, placeLabel(place)])] })}</form>` : "";
    const report = director && Auth.can("po.approve", "po.create", "po.send", "admin.settings")
      ? link("#/automated-report" + (location ? "?" + new URLSearchParams({ plant: location }) : ""), "Automated purchasing report", "btn") : "";
    const context = [location && placeLabel(location), tower?.as_of && DashKit.date(tower.as_of)].filter(Boolean).join(" · ");
    const chips = periods.map(({ key, label }) => `<a class="btn btn-sm dash-mode" href="${esc(href({ plant: location, period: key }))}"
      ${key === period.key ? 'aria-current="page"' : ""}>${esc(label)}</a>`).join("");
    return UI.pageHeader({ title: "Procurement overview", context,
      actions: `<div class="page-actions overview-title-actions">${report}<nav class="dash-filters" aria-label="Report period">${chips}</nav></div>`,
      filters: picker });
  }

  function coverageGroups(coverage, names) {
    const own = coverage.personal.map((item) => ({
      record: item.record, href: item.link?.startsWith("#/") ? item.link : "#/decisions",
      item: item.doc?.lines?.[0]?.name || item.doc?.title || item.doc?.items?.join(", "), counterparty: item.doc?.supplier,
      badge: item.kind_label, decisionId: item.identity, reason: item.detail || item.what, owner: item.owner,
      amount: item.value == null ? "" : DashKit.inr(DashKit.paise(item.value)),
      due: item.due, time: item.age_days ? plural(item.age_days, "working day") : "", action: "Review decision",
    }));
    const rows = coverage.rows.map((row) => ({ ...row, record: row.ref, href: row.link,
      context: [placeName(row.plant, names.get(row.plant) || row.location_name), row.reason].filter(Boolean).join(" · "),
      badge: row.status, tone: row.routing ? "danger" : row.delayed ? "warning" : "info",
      reason: row.reason, evidenceOnly: true, time: plural(row.age_days, "working day"), action: "Open approval" }))
      .sort((a, b) => Number(b.routing) - Number(a.routing) || Number(b.delayed) - Number(a.delayed) ||
        b.age_days - a.age_days || a.ref.localeCompare(b.ref));
    return [
      ["personal", "Your decisions", own],
      ["all", "Plant approvals", rows],
      ["delayed", "Reminders", rows.filter((row) => row.delayed)],
      ["routing", "Routing gaps", rows.filter((row) => row.routing)],
    ];
  }

  function coverageList(coverage, location, group, full) {
    return DashKit.workList({ rows: group[2], error: group[0] === "personal" ? coverage.personalError : coverage.error,
      empty: "No open approvals match this filter.", preview: !full,
      viewAllHref: full ? "" : href({ plant: location, view: "coverage", work: group[0] }) });
  }

  function renderCoverage(coverage, location, groups, group, full) {
    const controls = (full ? link(href({ plant: location }), "Back to overview") : "") +
      DashKit.filters({ label: "Filter approval coverage", items: groups.map(([key, label, rows]) => ({
        key, label, count: rows.length, active: key === group[0],
      })) });
    return DashKit.section({ title: "Approval coverage",
      emphasis: true, controls, body: `<div data-overview-work aria-live="polite">${coverageList(coverage, location, group, full)}</div>` });
  }

  function renderStageTotals(stages, filters, error, full) {
    const columns = [
      { key: "stage", label: "Stage" }, { key: "count", label: "Cases", width: 85, numeric: true },
      { key: "value", label: "Value", width: 150, numeric: true }, { key: "oldest", label: "Oldest", width: 125 },
      { key: "actions", label: "", sort: false, width: 118 },
    ];
    const rows = stages.map((stage) => {
      const value = Object.hasOwn(stage, "valuePaise") ? stage.valuePaise : AutomatedReportView.paise(stage.value);
      return { key: stage.stage, values: { stage: stage.title, count: stage.count, value: value == null ? "" : value, oldest: stage.oldest_days },
        cells: { stage: UI.tableText(stage.title), count: UI.tableText(stage.count, "num"), value: UI.tableText(DashKit.inr(value, false), "num"),
          oldest: stage.count ? UI.tableText(plural(stage.oldest_days, "working day")) : "&mdash;",
          actions: link(href({ plant: filters.plant, period: filters.period, stage: stage.stage }), "View stage") } };
    });
    return DashKit.section({ title: "Stages", controls: full ? link(href({ plant: filters.plant, period: filters.period }), "Back to overview") : "",
      body: (error ? UI.callout("warning", stages.length ? "Partial results" : "Stages unavailable", "") : "") +
        `<div data-overview-stages>${UI.dataTable({ label: "Stages", columns, rows, minWidth: 640, open: true })}</div>` });
  }

  function stageWork(data, filters) {
    const rows = filters.unassigned === "1" ? data.rows.filter((row) => !row.location) : data.rows;
    const work = rows.map((row) => ({ record: row.id, item: row.label === row.id ? "" : row.label,
      context: placeName(row.location, filters.names.get(row.location) || row.location_name),
      amount: DashKit.inr(AutomatedReportView.paise(row.value)), reason: "Since " + DashKit.date(row.since),
      time: plural(row.age_days, "working day"), action: "Open record",
      href: data.stage === "awaiting_invoice" ? "#/purchase-orders/" + encodeURIComponent(row.id) : row.link }));
    return `<div class="dash-list-foot dash-context">${esc(plural(rows.length, "case"))}</div>` +
      DashKit.workList({ rows: work, error: data.error, empty: "No matching cases" });
  }

  function renderDrill(data, filters, stage, plantBreakdown) {
    const location = filters.unassigned === "1" ? "Unassigned plant" : placeName(filters.plant, filters.names.get(filters.plant)) || filters.scopeLabel;
    const age = UI.filterSelect({ label: "Age", name: "bucket", value: filters.bucket,
      options: [["", "All ages"], ...Object.entries(buckets).map(([key, label]) => [key, label + " · " + stage.buckets[key]])] });
    const plantLinks = plantBreakdown ? Object.entries(stage.by_location).map(([plant, value]) =>
      link(href({ stage: stage.stage, period: filters.period, plant: plant === "-" ? "" : plant, unassigned: plant === "-" ? "1" : "" }),
        (plant === "-" ? "Unassigned" : placeName(plant, filters.names.get(plant) || value.name)) + " · " + value.count)).join("") : "";
    return DashKit.section({ title: data.title, context: location,
      controls: `<form class="dash-header-form" data-stage-age>${age}</form>` + link(href({ plant: filters.plant, period: filters.period }), "Close list"),
      body: (plantLinks ? `<nav class="dash-list-foot dash-filters" aria-label="Plants">${plantLinks}</nav>` : "") +
        `<div data-stage-work aria-live="polite">${stageWork(data, filters)}</div>` });
  }

  function pipeline(tower, location, period, paid) {
    if (!tower.data) return failure("the procurement pipeline", tower.error);
    const stages = new Map(tower.data.stages.map((stage) => [stage.stage, stage]));
    const steps = flow.map(([label, keys, description]) => {
      const groups = keys.map((key) => stages.get(key)).filter(Boolean);
      const count = keys.length ? groups.reduce((sum, stage) => sum + stage.count, 0) : paid;
      const waiting = groups.reduce((sum, stage) => sum + (stage.stage === "invoice_blocked" ?
        stage.count : stage.count - (stage.buckets?.["0-2"] || 0)), 0);
      const busiest = [...groups].sort((a, b) => b.count - a.count)[0];
      const target = keys.length ? href({ plant: location, period: period.key, stage: busiest?.stage }) : "";
      return { label, description, count, waiting, target };
    });
    const max = Math.max(1, ...steps.map(({ count }) => count || 0));
    const tiles = steps.map(({ label, description, count, waiting, target }) => {
      const tag = target ? "a" : "div";
      const bar = Dashboard.coverage([{ count: count ?? 0, tone: "primary" }], max);
      const note = waiting ? plural(waiting, "hold or long wait", "holds or long waits") : count == null ? "No data for this view" : description;
      return `<${tag} class="overview-flow-step"${target ? ` href="${esc(target)}"` : ""} title="${esc(description)}">
        <small>${esc(label)}</small><strong>${count ?? "—"}</strong>${bar}
        <small${waiting ? ' class="overview-flow-stuck"' : ""}>${esc(note)}</small></${tag}>`;
    }).join("");
    return DashKit.section({ title: "Flow, start to payment",
      info: [tower.error && "Partial results", "Open queues on " + UI.date(tower.data.as_of),
        "Red shows invoice holds or work waiting more than two working days. Paid uses the selected period."].filter(Boolean).join(" · "),
      controls: link(href({ plant: location, period: period.key, view: "stages" }), "All stages"),
      body: `<div class="overview-flow-scroll" tabindex="0" role="region" aria-label="Procurement flow"><div class="overview-flow">${tiles}</div></div>` });
  }

  function stuckItems(coverage, location, exceptions, names) {
    if (exceptions?.rows) {
      const rows = exceptions.rows.map((row) => ({
        record: row.ref, item: row.kind_title, reason: row.reason, owner: row.owner, nextStep: row.next_step,
        due: row.case?.due_at, overdue: row.case?.overdue, today: exceptions.as_of,
        time: plural(row.age_days, "working day"), href: row.link, action: "Open case",
      }));
      return DashKit.section({ title: "Needs you now", info: "Stuck items", emphasis: true,
        controls: link("#/approvals/exceptions?mine=false", "Open exceptions"),
        body: DashKit.workList({ rows, empty: "No open exceptions.", preview: true }) });
    }
    const rows = coverageGroups(coverage, names)[1][2].filter((row) => row.delayed || row.routing);
    return DashKit.section({ title: "Needs you now", info: "Stuck approvals", emphasis: true,
      controls: link(href({ plant: location, view: "coverage" }), "Approval coverage"),
      body: DashKit.workList({ rows, error: coverage.error, empty: "No approval reminders or routing gaps.", preview: true }) });
  }

  function orderShare(orders, location, locations, start, end) {
    if (!orders) return null;
    const rows = orders.filter((row) => {
      const day = AutomatedReportView.dayKey(row.created_at);
      return day >= start && day <= end && (location ? row.ship_to === location : !locations.length || locations.includes(row.ship_to)) &&
        !["draft", "pending", "cancelled", "rejected"].includes(row.status);
    });
    const partial = orders.length === 500 && AutomatedReportView.dayKey(orders.at(-1).created_at) >= start;
    return { count: rows.length, touchless: rows.filter((row) => row.touchless).length, partial };
  }

  function cycleCard(rows, context, target) {
    const stages = (rows || []).filter((row) => row.completed > 0 && row.median_days != null);
    const max = Math.max(1, ...stages.map((row) => Number(row.median_days)));
    const label = { "Need to PO": "Need to order", "PO to Receipt": "Order to receipt", "Invoice to Payment": "Invoice to payment" };
    const bars = stages.map((row, index) => `<div><span>${esc(label[row.stage] || row.stage)}</span>
      ${Dashboard.coverage([{ count: Number(row.median_days), tone: index ? "info" : "primary" }], max)}
      <span class="overview-cycle-value">${esc(plural(Number(row.median_days), "day"))}</span></div>`).join("");
    return DashKit.section({ title: "Cycle time, working days", context, info: "Median working days for completed milestones.", secondary: "cycle-time",
      controls: target ? link(target, "Cycle time report") : "",
      body: bars ? `<div class="overview-cycle"><div class="dashboard-bars">${bars}</div></div>` :
        '<p class="dash-empty">No cycle time data for this period.</p>' });
  }

  function metricsCards({ spend, share, tower, period, context, reportQuery, canReadReports }) {
    const total = spend?.rows && ReportsView.spendTotal(spend.rows);
    const spendLink = "#/report-spend?" + reportQuery;
    const colors = ["primary", "info", "warning"];
    const rows = spend?.rows || [];
    const categories = rows.length <= 3 ? rows : [
      ...rows.slice(0, 2), { label: "Other categories", paise: ReportsView.spendTotal(rows.slice(2)) },
    ];
    const segments = total > 0n ? categories.map((row, index) => {
      const amount = row.paise ?? DashKit.paise(row.amount);
      const count = Number(amount * 1000n / total) / 10;
      return { count, tone: colors[index], text: `${row.label} ${count}%` };
    }) : [];
    const spendCard = DashKit.section({
      title: period.key === "month" ? "Spend this month" : period.key === "quarter" ? "Spend this quarter" : "Spend this financial year",
      info: context, controls: canReadReports ? link(spendLink, "Spend report") : "",
      body: total == null ? '<p class="dash-empty">No spend data for this view.</p>' :
        `<div class="overview-summary"><strong>${esc(DashKit.inr(total, false))}</strong>
          ${segments.length ? Dashboard.coverage(segments, 100) : ""}</div>`,
    });
    const percent = share?.count ? Math.round(share.touchless * 100 / share.count) : null;
    const shareCard = DashKit.section({ title: "Autopilot share",
      info: (share?.partial ? "Recent orders only. " : "") + "Orders created in the selected period that reached approval.",
      body: percent == null ? '<p class="dash-empty">No order data for this period.</p>' :
        `<div class="overview-share"><div class="overview-share-ring" style="--overview-share:${percent}%"><strong>${percent}%</strong></div>
        <span>${esc(`${share.touchless} of ${plural(share.count, "order")} approved automatically`)}</span></div>` });
    const oldest = (tower.data?.stages || []).filter((stage) => stage.count > 0 && stage.oldest_days > 2)
      .sort((a, b) => b.oldest_days - a.oldest_days)[0];
    const insight = oldest
      ? `${UI.sentenceCase(oldest.title)}. The oldest has waited ${plural(oldest.oldest_days, "working day")}.`
      : tower.data ? "No open stage has a wait longer than two working days." : "No current flow data.";
    return spendCard + shareCard + UI.aiCard({ label: "AI insight", title: "Longest open wait", text: esc(insight) });
  }

  function open(params, target) {
    const [path, search] = target.slice(2).split("?");
    const [name, id] = path.split("/");
    const filters = Object.fromEntries(new URLSearchParams(search));
    if (id) filters.id = decodeURIComponent(id);
    if (typeof params.openRoute === "function") params.openRoute(name, filters);
    else if (typeof Router.resolve === "function") Router.go(name, filters);
    else Router.go(search ? `${path}/${search}` : path);
  }

  async function render(container, params = {}, refresh) {
    if (typeof DashKit === "undefined" && document.readyState === "loading") {
      await new Promise((resolve) => document.addEventListener("DOMContentLoaded", resolve, { once: true }));
      if (!container.isConnected) return;
    }
    installStyles();
    Dashboard.installStyles();
    const query = { ...Object.fromEntries(new URLSearchParams(params.id || "")), ...params };
    const today = businessToday();
    const periods = ReportsView.savingsPeriods(today);
    const period = periods.find(({ key }) => key === query.period) || periods[0];
    const sourceApi = params.api || API;
    const api = { getJSON: (path) => UI.readWithin(sourceApi.getJSON(path)) };
    const me = params.me || Auth.me;
    const director = (params.role || roleFor(me)) === "director";
    const locations = [...new Set((params.locations || me?.locations || []).filter(Boolean))];
    const requested = String(query.plant || "");
    const location = locations.length ? (locations.includes(requested) ? requested : locations.length === 1 ? locations[0] : "") : director ? requested : "";
    const scopes = location ? [location] : !locations.length && director ? [""] : locations;
    if (!refresh) container.innerHTML = `<div class="dash-kit" data-procurement-overview>
      <div data-overview-head>${overviewHeader({ location, locations, director, period, periods })}</div>
      <div data-overview-results>${UI.loadingState(4, "Loading the procurement pipeline…")}</div></div>`;
    const body = container.querySelector("[data-procurement-overview]");
    DashKit.polish(body, "procurement-overview", me);
    const head = body.querySelector("[data-overview-head]");
    const panel = body.querySelector("[data-overview-results]");
    const token = body.overviewRun = {};
    const current = () => body.isConnected && body.overviewRun === token && refresh?.isCurrent() !== false;
    const bindHead = () => {
      const form = head.querySelector("[data-overview-filter]");
      if (!form) return;
      UI.bindFilters(form, {
        panel,
        onChange: ({ plant }, state) => {
          const next = { plant: plant || null, stage: null, bucket: null, view: null, work: null, unassigned: null };
          Router.rememberFilters(next);
          return render(container, { ...params, ...next }, state);
        },
      });
    };
    if (!refresh) bindHead();
    body.onclick = (event) => {
      if (DashKit.preview(event, body)) return;
      const anchor = event.target.closest('a[href^="#/"]');
      if (!anchor || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      open(params, anchor.getAttribute("href"));
    };
    try {
      const towerRead = towerFor(api, scopes).catch((error) => ({ error }));
      const placeRead = Auth.can("master.view", "request.create", "request.view_own")
        ? read(api, "/api/masters/locations") : Promise.resolve({});
      const companyWide = director && !location && !locations.length;
      const overview = !query.view && !query.stage;
      const exceptionsRead = companyWide && overview ? read(api, "/api/exceptions") : Promise.resolve({});
      const reportQuery = new URLSearchParams({ start: period.start, end: today });
      const canReadReports = Auth.can("reports.view");
      const narrower = location && (director && !locations.length || locations.length > 1);
      const reportContext = narrower ? director && !locations.length ? "All plants" : "All assigned plants" : "";
      const spendRead = overview && canReadReports ? read(api, "/api/reports/spend?" + reportQuery) : Promise.resolve({});
      const cycleRead = (overview || !query.view) && canReadReports ? read(api, "/api/reports/cycle-times?" + reportQuery) : Promise.resolve({});
      const coverageRead = overview || query.view === "coverage" ? coverageFor(api, scopes).catch((error) =>
        ({ rows: [], personal: [], error, personalError: error })) : Promise.resolve(null);
      const ordersRead = overview && Auth.can("po.approve", "po.create", "po.send", "invoice.view", "audit.view")
        ? read(api, "/api/purchase-orders") : Promise.resolve({});
      const [tower, places] = await Promise.all([towerRead, placeRead]);
      if (!current()) return;
      const names = new Map((places.data || []).map(({ code, name }) => [code, name]));
      const header = overviewHeader({ tower: tower.data, location, locations, director, period, periods, names });
      if (!head.contains(document.activeElement) && head.innerHTML !== header) {
        head.innerHTML = header;
        bindHead();
      } else {
        for (const option of head.querySelectorAll("[data-overview-filter] option")) {
          if (names.has(option.value)) option.textContent = names.get(option.value);
        }
      }
      if (query.view === "coverage") {
        const coverage = await coverageRead;
        if (!current()) return;
        const groups = coverageGroups(coverage, names);
        const active = groups.find(([key]) => key === (query.work || "all")) || groups[0];
        panel.innerHTML = renderCoverage(coverage, location, groups, active, true);
        UI.bindFilterChips(panel, (key) => {
          const group = groups.find(([name]) => name === key) || groups[0];
          Router.rememberFilters({ work: key });
          panel.querySelector("[data-overview-work]").innerHTML = coverageList(coverage, location, group, true);
        });
        return;
      }
      const stages = [...(tower.data?.stages || [])].sort((a, b) => b.oldest_days - a.oldest_days || b.count - a.count);
      const stage = stages.find((row) => row.stage === query.stage);
      const filters = { plant: location, period: period.key, names, scopeLabel: locations.length ? "All assigned plants" : "All plants",
        bucket: Object.hasOwn(buckets, query.bucket) ? query.bucket : "",
        unassigned: director && !location && !locations.length ? query.unassigned : "" };
      const stagesFull = query.view === "stages";
      const content = (stagesFull ? "" : slot(12, `<div data-overview-flow>${pipeline(tower, location, period)}</div>`)) +
        (overview ? slot(12, `<div class="suite-buyer-columns"><div class="dashboard-stack">
          <div data-overview-stuck>${UI.skeletonRows(3, "Loading stuck items")}</div><div data-overview-cycle></div>
          </div><div class="dashboard-stack" data-overview-metrics></div></div>`) : "") +
        (stage && !stagesFull ? slot(12, `<div data-overview-drill>${UI.skeletonRows(3, "Loading stage records")}</div>`) : "") +
        (stagesFull || stage ? slot(12, renderStageTotals(stages, filters, tower.error, stagesFull)) : "");
      panel.innerHTML = `<div class="dash-grid">${content}</div>`;
      const stagesList = panel.querySelector("[data-overview-stages]");
      if (stagesList) UI.bindTable(stagesList, {
        onOpen: (stage) => open(params, href({ plant: filters.plant, period: filters.period, stage })),
      });
      if (overview) {
        void Promise.all([coverageRead, exceptionsRead]).then(([coverage, exceptions]) => {
          if (current()) panel.querySelector("[data-overview-stuck]").innerHTML = stuckItems(coverage, location, exceptions.data, names);
        });
        void Promise.all([spendRead, ordersRead]).then(([spend, orders]) => {
          if (!current()) return;
          const share = orderShare(orders.data, location, locations, period.start, today);
          panel.querySelector("[data-overview-metrics]").innerHTML = metricsCards({
            spend: spend.data, share, tower, period, context: reportContext, reportQuery, canReadReports,
          });
        });
      }
      if (!stagesFull) void cycleRead.then(({ data }) => {
        if (!current()) return;
        const paid = !narrower ? data?.rows.find((row) => row.stage === "Invoice to Payment")?.completed : null;
        panel.querySelector("[data-overview-flow]").innerHTML = pipeline(tower, location, period, paid);
        if (overview) panel.querySelector("[data-overview-cycle]").innerHTML =
          cycleCard(data?.rows, reportContext, canReadReports ? "#/report-cycle-times?" + reportQuery : "");
      });
      if (!stage || stagesFull) return;
      const drill = body.querySelector("[data-overview-drill]");
      try {
        const data = await stageFor(api, stage.stage, scopes, filters.bucket);
        if (!current() || !drill.isConnected) return;
        drill.innerHTML = data.title ? renderDrill(data, filters, stage, !location && (director || locations.length > 1))
          : failure("stage records", data.error);
        const age = drill.querySelector("[data-stage-age]");
        if (!age) return;
        const work = drill.querySelector("[data-stage-work]");
        UI.bindFilters(age, {
          panel: work,
          onChange: async ({ bucket }, state) => {
            Router.rememberFilters({ bucket: bucket || null });
            const result = await stageFor(api, stage.stage, scopes, bucket);
            if (!current() || !state.isCurrent()) return;
            work.innerHTML = result.title ? stageWork(result, { ...filters, bucket }) : failure("stage records", result.error);
          },
        });
      } catch (error) {
        if (current() && drill.isConnected) drill.innerHTML = failure("stage records", error);
      }
    } catch (error) {
      if (current()) panel.innerHTML = failure("your plant assignment", error);
    }
  }

  return { render, roleFor, towerFor, coverageFor };
})();

{
  const register = () => { if (typeof Router.optionalView !== "function") Router.routes["procurement-overview"] = ProcurementOverviewView; };
  if (typeof Router !== "undefined") register();
  else document.addEventListener("DOMContentLoaded", register, { once: true });
}
