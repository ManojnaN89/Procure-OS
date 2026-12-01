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

  function source(path, location, bucket) {
    const query = new URLSearchParams();
    if (location) query.set("location", location);
    if (bucket) query.set("bucket", bucket);
    return `/api/control-tower${path}${query.size ? `?${query}` : ""}`;
  }

  function failure(what, error) {
    return error?.status === 403 ? UI.noAccess({ what, error })
      : UI.errorState({ title: `Unable to load ${what}`, text: "Reload the page to try again." });
  }

  function read(api, url) { return AutomatedReportView.read((path) => api.getJSON(path), url); }
  function readDetails(api, path, rows) {
    return AutomatedReportView.details((url) => api.getJSON(url), path, rows.map((row) => row.id));
  }

  async function stageFor(api, stage, locations, bucket) {
    const results = await Promise.all(locations.map((plant) => read(api, source("/" + stage, plant, bucket))));
    const views = results.flatMap((result) => result.data ? [result.data] : []);
    const rows = views.flatMap((view) => view.rows).sort((a, b) => b.age_days - a.age_days || a.id.localeCompare(b.id));
    return { ...views[0], rows, error: results.find((result) => result.error)?.error };
  }

  async function coverageFor(api, locations) {
    const [requests, orders, decisions] = await Promise.all([
      stageFor(api, approvalStages[0], locations), stageFor(api, approvalStages[1], locations), read(api, "/api/decisions"),
    ]);
    const [requestDocs, orderDocs] = await Promise.all([
      readDetails(api, "requisitions", requests.rows), readDetails(api, "purchase-orders", orders.rows),
    ]);
    const personal = decisions.data?.items.filter((item) =>
      (item.kind === "request_approval" ? requests.rows : item.kind === "order_approval" ? orders.rows : [])
        .some((row) => row.id === item.record));
    const rows = [[requests.rows, requestDocs.rows, "request"], [orders.rows, orderDocs.rows, "order"]]
      .flatMap(([stages, docs, kind]) => {
        const byId = new Map(docs.map((doc) => [doc.id, doc]));
        return stages.map((stage) => {
          const doc = byId.get(stage.id);
          const step = doc?.approval.steps.find((item) => item.status === "pending");
          const delayed = Boolean(step?.reminded_at);
          const routing = kind === "order" && Boolean(doc?.hold_reason?.startsWith("Nobody may approve it:"));
          const status = routing ? "Routing gap" : delayed ? "Approval reminder" : doc?.status === "draft"
            ? "Draft order" : "Awaiting approval";
          const reason = doc?.hold_reason || (delayed ? `Reminded on ${formatDate(step.reminded_at)}` : step?.why || status);
          return { ...stage, ref: stage.id, plant: stage.location, kind, delayed, routing, status,
            owner: step?.stand_in || step?.name || doc?.waiting_for || (routing ? "Approval rules administrator" : "—"), reason };
        });
      }).sort((a, b) => Number(b.routing) - Number(a.routing) || Number(b.delayed) - Number(a.delayed) ||
        b.age_days - a.age_days || a.ref.localeCompare(b.ref));
    return { rows, personal, error: requests.error || orders.error || requestDocs.error || orderDocs.error,
      personalError: decisions.error };
  }

  async function towerFor(api, locations) {
    const results = await Promise.all(locations.map((plant) => read(api, source("", plant))));
    const views = results.flatMap((result) => result.data ? [result.data] : []);
    const error = results.find((result) => result.error)?.error;
    if (views.length <= 1) return { data: views[0], error };
    const stages = new Map();
    for (const stage of views.flatMap((view) => view.stages)) {
      const total = stages.get(stage.stage) || { ...stage, count: 0, valuePaise: 0n, buckets: {}, by_location: {}, oldest_days: 0 };
      total.count += stage.count;
      total.valuePaise += AutomatedReportView.paise(stage.value);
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
    const scope = location || (allPlants ? "All plants" : "All assigned plants");
    const picker = (allPlants ? choices.length > 0 : choices.length > 1) ? `<form class="dash-header-form" data-overview-filter>
      <label>Plant<select name="plant"><option value="">${allPlants ? "All plants" : "All assigned plants"}</option>
      ${choices.map((place) => `<option${place === location ? " selected" : ""} value="${esc(place)}">${esc(place)}</option>`).join("")}</select></label>
      <button class="dash-button" type="submit">Apply</button></form>` : "";
    return `<header class="dash-header"><div><h1>Procurement Overview</h1><p>${esc(scope)}
      ${tower?.as_of ? " · Data last updated " + esc(formatDate(tower.as_of)) : ""}</p>
      ${director ? link("#/automated-report", "Automated Purchasing Report") : ""}</div>${picker}</header>`;
  }

  function coverageGroups(coverage) {
    const yours = new Set((coverage.personal || []).map((item) => item.record));
    const rows = coverage.rows.map((row) => ({ ...row, record: row.ref, href: row.link, item: row.plant,
      badge: row.status, tone: row.routing ? "danger" : row.delayed ? "warning" : "info",
      reason: tidyMoney(row.reason), time: plural(row.age_days, "working day"), action: "Open approval" }))
      .sort((a, b) => Number(b.routing) - Number(a.routing) || Number(b.delayed) - Number(a.delayed) ||
        Number(yours.has(b.ref)) - Number(yours.has(a.ref)) || b.age_days - a.age_days || a.ref.localeCompare(b.ref));
    return [
      ["all", "All", rows],
      ["personal", "Your approvals", rows.filter((row) => yours.has(row.ref))],
      ["delayed", "Reminders", rows.filter((row) => row.delayed)],
      ["routing", "Routing gaps", rows.filter((row) => row.routing)],
    ];
  }

  function coverageList(coverage, location, group, full) {
    return DashKit.workList({ rows: group[2], error: coverage.error || (group[0] === "personal" && coverage.personalError),
      empty: "No open approvals match this filter.", limit: full ? group[2].length : 8,
      viewAllHref: full ? "" : href({ plant: location, view: "coverage", work: group[0] }) });
  }

  function renderCoverage(coverage, location, groups, group, full) {
    const controls = full ? link(href({ plant: location, work: group[0] }), "Back to overview") :
      DashKit.filters({ label: "Filter approval coverage", items: groups.map(([key, label, rows]) => ({
        key, label, count: rows.length, active: key === group[0],
      })) });
    return DashKit.section({ title: "Needs you now", description: "Open requisition and PO approvals, with routing gaps and reminders first.",
      emphasis: true, controls, body: `<div data-overview-work aria-live="polite">${coverageList(coverage, location, group, full)}</div>` });
  }

  function renderStageTotals(stages, filters, error, full) {
    const rows = stages.map((stage) => ({
      record: stage.title, badge: plural(stage.count, "open case"),
      item: Object.hasOwn(stage, "valuePaise") ? AutomatedReportView.money(stage.valuePaise) : formatMoney(stage.value),
      reason: Object.entries(buckets).map(([key, label]) => label + " · " + stage.buckets[key]).join(" / "),
      time: stage.count ? "Oldest " + plural(stage.oldest_days, "working day") : "",
      href: href({ plant: filters.plant, stage: stage.stage }), action: "View stage",
    }));
    return DashKit.section({ title: "Stage totals", description: "Values and age bands for open records in the selected plants.",
      controls: full ? link(href({ plant: filters.plant }), "Back to overview") : "",
      body: DashKit.workList({ rows, error, limit: full ? rows.length : 5,
        viewAllHref: full ? "" : href({ plant: filters.plant, view: "stages" }) }) });
  }

  function renderDrill(data, filters, stage, plantBreakdown) {
    const rows = filters.unassigned === "1" ? data.rows.filter((row) => !row.location) : data.rows;
    const location = filters.unassigned === "1" ? "Unassigned plant" : filters.plant || filters.scopeLabel;
    const ageLinks = Object.entries(buckets).map(([key, label]) => link(href({ plant: filters.plant, stage: stage.stage,
      bucket: key, unassigned: filters.unassigned }), label + " · " + stage.buckets[key])).join("");
    const plantLinks = plantBreakdown ? Object.entries(stage.by_location).map(([plant, value]) =>
      link(href({ stage: stage.stage, plant: plant === "-" ? "" : plant, unassigned: plant === "-" ? "1" : "" }),
        (plant === "-" ? "Unassigned" : plant) + " · " + value.count)).join("") : "";
    const work = rows.map((row) => ({ record: row.label, item: row.location, badge: formatMoney(row.value), tone: "neutral",
      reason: "Since " + formatDate(row.since), time: plural(row.age_days, "working day"), action: "Open record",
      href: data.stage === "awaiting_invoice" ? "#/purchase-orders/" + encodeURIComponent(row.id) : row.link }));
    return DashKit.section({ title: data.title, description: [location, buckets[filters.bucket], plural(rows.length, "case")].filter(Boolean).join(" · "),
      controls: link(href({ plant: filters.plant }), "Close list"),
      body: `<nav class="dash-list-foot dash-filters" aria-label="Stage filters">${link(href({ plant: filters.plant, stage: stage.stage,
        unassigned: filters.unassigned }), "All ages")}${ageLinks}${plantLinks}</nav>` +
        DashKit.workList({ rows: work, error: data.error, empty: "No cases match this stage and age band." }) });
  }

  function overviewTiles(tower, coverage, kpi, kpiError, location) {
    const stages = tower.data?.stages || [];
    const stageTotal = stages.reduce((total, stage) => total + stage.count, 0);
    const oldest = stages.reduce((max, stage) => stage.count && stage.oldest_days > (max?.oldest_days ?? -1) ? stage : max, null);
    return [
      { label: "Open stage records", value: tower.data ? stageTotal : null, href: href({ plant: location, view: "stages" }),
        note: tower.error ? "Some pipeline records could not load" : "", title: "Sum of open records across purchasing stages" },
      { label: "Approval coverage", value: coverage.rows.length || (coverage.error ? null : 0), href: href({ plant: location, view: "coverage" }),
        note: coverage.error ? "Some approval records could not load" : "", title: "Requisition and PO approval stages" },
      { label: "Awaiting you", value: coverage.personal?.length, href: "#/decisions", note: coverage.personalError ? "Unable to load" : "",
        title: "Request or order approvals awaiting you in this scope" },
      kpi?.pct != null || kpiError ? { label: "Spend under management", value: kpi?.pct == null ? null : kpi.pct + "%", href: "#/purchase-orders",
        title: "Purchase order value on contracts or awarded quotations across all recorded dates", note: kpiError ? "Unable to load" : "" } :
        { label: "Oldest stage wait", value: oldest ? plural(oldest.oldest_days, "working day") : tower.data ? "0 working days" : null,
          href: href({ plant: location, stage: oldest?.stage, view: oldest ? "" : "stages" }), title: "Longest wait on any open stage" },
    ];
  }

  function overviewCharts(stages, location, error) {
    const stageLink = (stage) => href({ stage: stage.stage, plant: location });
    return [
      DashKit.chart({ title: "Cross-Plant Pipeline", description: "See which stages hold the most open purchasing records.",
        axis: "Open records", error, points: stages.map((stage) => ({ label: stage.title, size: stage.count, href: stageLink(stage) })) }),
      DashKit.chart({ title: "Oldest wait by stage", description: "Open a stage to see which records have waited the longest.",
        axis: "Working days", error, points: stages.map((stage) => ({
          label: stage.title, size: stage.oldest_days, href: stageLink(stage), tone: "info",
        })) }),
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

  async function render(container, params = {}) {
    if (typeof DashKit === "undefined" && document.readyState === "loading") {
      await new Promise((resolve) => document.addEventListener("DOMContentLoaded", resolve, { once: true }));
      if (!container.isConnected) return;
    }
    const query = { ...Object.fromEntries(new URLSearchParams(params.id || "")), ...params };
    const api = params.api || API;
    const me = params.me || Auth.me;
    const director = (params.role || roleFor(me)) === "director";
    const locations = [...new Set((params.locations || me?.locations || []).filter(Boolean))];
    const requested = String(query.plant || "");
    const location = locations.length ? (locations.includes(requested) ? requested : locations.length === 1 ? locations[0] : "") : director ? requested : "";
    const scopes = location ? [location] : locations.length ? locations : [""];
    container.innerHTML = `<div class="dash-kit" data-procurement-overview>${overviewHeader({ location, locations, director })}
      ${UI.loadingState(4, "Loading the procurement pipeline…")}</div>`;
    const body = container.querySelector("[data-procurement-overview]");
    try {
      if (!director && !locations.length) {
        body.innerHTML = overviewHeader({ location, locations, director }) +
          DashKit.section({ title: "Approval Coverage", body: failure("plant-scoped records", { status: 403 }) });
        return;
      }
      const [tower, coverage, kpis] = await Promise.all([
        towerFor(api, scopes), coverageFor(api, scopes),
        director && !location && !locations.length ? read(api, "/api/kpis") : {},
      ]);
      if (!body.isConnected) return;
      const stages = [...(tower.data?.stages || [])].sort((a, b) => b.oldest_days - a.oldest_days || b.count - a.count);
      const stage = stages.find((row) => row.stage === query.stage);
      const filters = { plant: location, scopeLabel: locations.length ? "All assigned plants" : "All plants",
        bucket: Object.hasOwn(buckets, query.bucket) ? query.bucket : "",
        unassigned: director && !location && !locations.length ? query.unassigned : "" };
      const groups = coverageGroups(coverage);
      let active = groups.find(([key]) => key === query.work) || groups[0];
      const coverageFull = query.view === "coverage";
      const stagesFull = query.view === "stages";
      const icons = ["orders", "attention", "quotes", "source"];
      const content = coverageFull ? slot(12, renderCoverage(coverage, location, groups, active, true)) :
        stagesFull ? slot(12, renderStageTotals(stages, filters, tower.error, true)) :
          overviewTiles(tower, coverage, kpis.data?.spend_under_management, kpis.error, location)
            .map((tile, index) => slot(3, DashKit.tile({ ...tile, tint: index + 1, symbol: icons[index] }))).join("") +
          (stage ? slot(12, `<div data-overview-drill>${UI.loadingState(3, "Loading stage records…")}</div>`) : "") +
          slot(12, renderCoverage(coverage, location, groups, active, false)) +
          overviewCharts(stages, location, tower.error).map((chart) => slot(6, chart)).join("") +
          slot(12, renderStageTotals(stages, filters, tower.error, false));
      body.innerHTML = overviewHeader({ tower: tower.data, location, locations, director }) +
        `<div class="dash-grid">${content}</div>`;
      body.addEventListener("click", (event) => {
        const filter = event.target.closest("[data-dash-filter]");
        if (filter) {
          active = groups.find(([key]) => key === filter.dataset.dashFilter) || groups[0];
          body.querySelectorAll("[data-dash-filter]").forEach((button) => button.setAttribute("aria-pressed", String(button === filter)));
          body.querySelector("[data-overview-work]").innerHTML = coverageList(coverage, location, active, false);
          return;
        }
        if (event.target.closest("button, input, select")) return;
        const anchor = event.target.closest('a[href^="#/"]') || event.target.closest("[data-dash-row]")?.querySelector("a");
        if (!anchor || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        open(params, anchor.getAttribute("href"));
      });
      body.querySelector("[data-overview-filter]")?.addEventListener("submit", (event) => {
        event.preventDefault();
        open(params, href({ plant: new FormData(event.currentTarget).get("plant") }));
      });
      if (!stage || coverageFull || stagesFull) return;
      const drill = body.querySelector("[data-overview-drill]");
      try {
        const data = await stageFor(api, stage.stage, scopes, filters.bucket);
        if (!drill.isConnected) return;
        drill.innerHTML = data.title ? renderDrill(data, filters, stage, !location && (director || locations.length > 1))
          : failure("stage records", data.error);
      } catch (error) {
        if (drill.isConnected) drill.innerHTML = failure("stage records", error);
      }
    } catch (error) {
      if (body.isConnected) body.innerHTML = failure("your plant assignment", error);
    }
  }

  return { render, roleFor, towerFor, coverageFor };
})();

{
  const register = () => { if (typeof Router.optionalView !== "function") Router.routes["procurement-overview"] = ProcurementOverviewView; };
  if (typeof Router !== "undefined") register();
  else document.addEventListener("DOMContentLoaded", register, { once: true });
}
