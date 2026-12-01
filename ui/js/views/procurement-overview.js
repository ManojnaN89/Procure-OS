/** Read-only pipeline and approval coverage for the active work view. */
const ProcurementOverviewView = (() => {
  const route = "procurement-overview";
  const esc = escapeHtml;
  const approvalStages = ["request_approval", "po_approval"];
  const buckets = { "0-2": "0–2 days", "3-7": "3–7 days", "8-14": "8–14 days", "15+": "15+ days" };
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

  function overviewHeader({ tower, location, locations, director }) {
    const allPlants = director && !locations.length;
    const choices = allPlants ? tower?.locations || [] : locations;
    const picker = (allPlants ? choices.length > 0 : choices.length > 1) ? `<form class="dash-header-form" data-overview-filter>
      ${UI.filterSelect({ label: "Plant", name: "plant", value: location, places: true, options:
        [["", allPlants ? "All plants" : "All assigned plants"], ...choices.map((place) => [place, place])] })}</form>`
      : location ? `<span class="dash-context">${UI.placeText(location)}</span>` : "";
    const report = director && Auth.can("po.approve", "po.create", "po.send", "admin.settings")
      ? link("#/automated-report", "Automated Purchasing Report", "btn") : "";
    return `<header class="dash-header page-header"><h1>Procurement Overview</h1><div class="dash-header-form">${picker}${report}</div></header>`;
  }

  function coverageGroups(coverage) {
    const own = coverage.personal.map((item) => ({
      record: item.record, href: item.link?.startsWith("#/") ? item.link : "#/decisions", item: item.doc?.title,
      badge: item.kind_label, decisionId: item.identity, reason: item.detail || item.what, owner: item.owner,
      amount: item.value == null ? "" : DashKit.inr(DashKit.paise(item.value)),
      time: item.age_days ? plural(item.age_days, "working day") : "", action: "Review decision",
    }));
    const rows = coverage.rows.map((row) => ({ ...row, record: row.ref, href: row.link, item: UI.placeName(row.plant, row.location_name),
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
      empty: "No open approvals match this filter.", limit: full ? group[2].length : 8,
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
          actions: link(href({ plant: filters.plant, stage: stage.stage }), "View stage") } };
    });
    return DashKit.section({ title: "Stages", controls: full ? link(href({ plant: filters.plant }), "Back to overview") : "",
      body: (error ? UI.callout("warning", stages.length ? "Partial results" : "Stages unavailable", "") : "") +
        `<div data-overview-stages>${UI.dataTable({ label: "Stages", columns, rows, minWidth: 640, open: true })}</div>` });
  }

  function stageWork(data, filters) {
    const rows = filters.unassigned === "1" ? data.rows.filter((row) => !row.location) : data.rows;
    const work = rows.map((row) => ({ record: row.label, item: UI.placeName(row.location, row.location_name),
      amount: DashKit.inr(AutomatedReportView.paise(row.value)), reason: "Since " + DashKit.date(row.since),
      time: plural(row.age_days, "working day"), action: "Open record",
      href: data.stage === "awaiting_invoice" ? "#/purchase-orders/" + encodeURIComponent(row.id) : row.link }));
    return `<div class="dash-list-foot dash-context">${esc(plural(rows.length, "case"))}</div>` +
      DashKit.workList({ rows: work, error: data.error, empty: "No matching cases" });
  }

  function renderDrill(data, filters, stage, plantBreakdown) {
    const location = filters.unassigned === "1" ? "Unassigned plant" : UI.placeName(filters.plant) || filters.scopeLabel;
    const age = UI.filterSelect({ label: "Age", name: "bucket", value: filters.bucket,
      options: [["", "All ages"], ...Object.entries(buckets).map(([key, label]) => [key, label + " · " + stage.buckets[key]])] });
    const plantLinks = plantBreakdown ? Object.entries(stage.by_location).map(([plant, value]) =>
      link(href({ stage: stage.stage, plant: plant === "-" ? "" : plant, unassigned: plant === "-" ? "1" : "" }),
        (plant === "-" ? "Unassigned" : UI.placeName(plant, value.name)) + " · " + value.count)).join("") : "";
    return DashKit.section({ title: data.title, context: location,
      controls: `<form class="dash-header-form" data-stage-age>${age}</form>` + link(href({ plant: filters.plant }), "Close list"),
      body: (plantLinks ? `<nav class="dash-list-foot dash-filters" aria-label="Plants">${plantLinks}</nav>` : "") +
        `<div data-stage-work aria-live="polite">${stageWork(data, filters)}</div>` });
  }

  function overviewTiles(tower, coverage, kpi, kpiError, location) {
    const stages = tower.data?.stages || [];
    const stageTotal = stages.reduce((total, stage) => total + stage.count, 0);
    const oldest = stages.reduce((max, stage) => stage.count && stage.oldest_days > (max?.oldest_days ?? -1) ? stage : max, null);
    return [
      { label: "Open Stage Records", value: tower.data ? stageTotal : null, href: href({ plant: location, view: "stages" }),
        status: tower.error ? (tower.data ? "Partial results" : "Unable to load") : "",
        info: "Counts records at each stage. A purchase can appear at more than one stage." },
      { label: "Approval coverage", value: coverage ? coverage.rows.length || (coverage.error ? null : 0) : null, href: href({ plant: location, view: "coverage" }),
        status: coverage?.error ? (coverage.rows.length ? "Partial results" : "Unable to load") : "" },
      { label: "Awaiting You", value: coverage ? coverage.personal.length || (coverage.personalError ? null : 0) : null, href: "#/decisions",
        status: coverage?.personalError ? coverage.personal.length ? "Partial results" : "Unable to load" : "" },
      kpi?.pct != null || kpiError ? { label: "Spend under management", value: kpi?.pct == null ? null : kpi.pct + "%", href: "#/purchase-orders",
        info: "Share of purchase order value on contracts or awarded quotations, across all recorded dates.",
        status: kpiError ? "Unable to load" : "" } :
        { label: "Oldest stage wait", value: oldest ? plural(oldest.oldest_days, "working day") : tower.data ? "0 working days" : null,
          href: href({ plant: location, stage: oldest?.stage, view: oldest ? "" : "stages" }) },
    ];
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
    const query = { ...Object.fromEntries(new URLSearchParams(params.id || "")), ...params };
    const sourceApi = params.api || API;
    const api = { getJSON: (path) => UI.readWithin(sourceApi.getJSON(path)) };
    const me = params.me || Auth.me;
    const director = (params.role || roleFor(me)) === "director";
    const locations = [...new Set((params.locations || me?.locations || []).filter(Boolean))];
    const requested = String(query.plant || "");
    const location = locations.length ? (locations.includes(requested) ? requested : locations.length === 1 ? locations[0] : "") : director ? requested : "";
    const scopes = location ? [location] : !locations.length && director ? [""] : locations;
    if (!refresh) container.innerHTML = `<div class="dash-kit" data-procurement-overview>
      <div data-overview-head>${overviewHeader({ location, locations, director })}</div>
      <div data-overview-results>${UI.loadingState(4, "Loading the procurement pipeline…")}</div></div>`;
    const body = container.querySelector("[data-procurement-overview]");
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
      const coverageRead = coverageFor(api, scopes).catch((error) =>
        ({ rows: [], personal: [], error, personalError: error }));
      const kpiRead = director && !location && !locations.length ? read(api, "/api/kpis") : Promise.resolve({});
      if (query.view === "coverage") {
        const coverage = await coverageRead;
        if (!current()) return;
        const groups = coverageGroups(coverage);
        const active = groups.find(([key]) => key === (query.work || "all")) || groups[0];
        panel.innerHTML = renderCoverage(coverage, location, groups, active, true);
        UI.bindFilterChips(panel, (key) => {
          const group = groups.find(([name]) => name === key) || groups[0];
          Router.rememberFilters({ work: key });
          panel.querySelector("[data-overview-work]").innerHTML = coverageList(coverage, location, group, true);
        });
        return;
      }
      const tower = await towerRead;
      if (!current()) return;
      const stages = [...(tower.data?.stages || [])].sort((a, b) => b.oldest_days - a.oldest_days || b.count - a.count);
      const stage = stages.find((row) => row.stage === query.stage);
      const filters = { plant: location, scopeLabel: locations.length ? "All assigned plants" : "All plants",
        bucket: Object.hasOwn(buckets, query.bucket) ? query.bucket : "",
        unassigned: director && !location && !locations.length ? query.unassigned : "" };
      const stagesFull = query.view === "stages";
      const content = (stagesFull ? "" : slot(12, '<div data-overview-figures></div>')) +
        (stage && !stagesFull ? slot(12, `<div data-overview-drill>${UI.skeletonRows(3, "Loading stage records")}</div>`) : "") +
        slot(12, renderStageTotals(stages, filters, tower.error, stagesFull));
      const header = overviewHeader({ tower: tower.data, location, locations, director });
      if (!head.contains(document.activeElement) && head.innerHTML !== header) {
        head.innerHTML = header;
        bindHead();
      }
      panel.innerHTML = `<div class="dash-grid">${content}</div>`;
      UI.bindTable(panel.querySelector("[data-overview-stages]"), {
        onOpen: (stage) => open(params, href({ plant: filters.plant, stage })),
      });
      const figures = panel.querySelector("[data-overview-figures]");
      if (figures) {
        let coverage;
        let kpis;
        const paintFigures = () => {
          if (!current()) return;
          const tiles = overviewTiles(tower, coverage, kpis?.data?.spend_under_management, kpis?.error, location);
          figures.innerHTML = UI.kpiStrip(tiles.map((tile) => ({ ...tile, value: tile.value ?? "?", sub: tile.status || "" })), "Procurement overview");
        };
        paintFigures();
        void coverageRead.then((result) => { coverage = result; paintFigures(); });
        void kpiRead.then((result) => { kpis = result; paintFigures(); });
      }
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
