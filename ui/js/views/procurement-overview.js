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

  function table(columns, rows, empty) {
    if (!rows.length) return UI.emptyState({ title: empty, compact: true });
    return `<div class="table-wrap"><table class="data-table"><thead><tr>${columns.map((label) => `<th scope="col">${label}</th>`).join("")}</tr></thead>
      <tbody>${rows.map((cells) => `<tr data-overview-row>${cells.map((cell) => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }

  function record(link, label) {
    return /^#\/[\w-]+(?:\/[^/?#]+)?$/.test(link || "")
      ? `<a class="doc-no" href="${esc(link)}">${esc(label)}</a>` : esc(label);
  }

  function renderPipeline(tower, location, locations, director, active) {
    const stages = [...tower.stages].sort((a, b) => b.oldest_days - a.oldest_days || b.count - a.count);
    const drill = (stage, value, filter = {}) => `<a href="${esc(href({ plant: location, stage, ...filter }))}">${esc(value)}</a>`;
    const rows = stages.map((stage) => [
      drill(stage.stage, stage.title),
      drill(stage.stage, stage.count),
      drill(stage.stage, Object.hasOwn(stage, "valuePaise") ? AutomatedReportView.money(stage.valuePaise) : formatMoney(stage.value)),
      ...Object.keys(buckets).map((bucket) => drill(stage.stage, stage.buckets[bucket], { bucket })),
      stage.count ? drill(stage.stage, plural(stage.oldest_days, "working day")) : "—",
      ...(!location && (director || locations.length > 1) ? [Object.entries(stage.by_location).map(([plant, value]) => plant === "-"
        ? `Unassigned ${drill(stage.stage, value.count, { unassigned: "1" })}`
        : `${esc(plant)} ${drill(stage.stage, value.count, { plant })}`).join(" · ") || "—"] : []),
    ]);
    const allPlants = director && !locations.length;
    const choices = allPlants ? tower.locations : locations;
    const select = allPlants || choices.length > 1 ? `<form class="filter-bar" data-overview-filter>
      <label class="field">Plant <select name="plant"><option value="">${allPlants ? "All plants" : "All assigned plants"}</option>
      ${choices.map((place) => `<option${place === location ? " selected" : ""} value="${esc(place)}">${esc(place)}</option>`).join("")}</select></label>
      <button class="btn btn-sm" type="submit">Apply</button></form>` : "";
    return UI.card({ title: "Cross-Plant Pipeline", sub: `${esc(location || (allPlants ? "All plants" : "All assigned plants"))} · ${esc(formatDate(tower.as_of))} · Age in working days`,
      body: select + table(["Stage", "Open cases", "Stage value", ...Object.values(buckets), "Oldest wait",
        ...(!location && (director || locations.length > 1) ? ["By plant"] : [])], rows, "No purchasing stages to show") +
        (active ? `<div class="u-mt-4" data-overview-drill>${UI.loadingState(3, "Loading stage records…")}</div>` : "") });
  }

  function renderCoverage(data, director) {
    const personal = data.personal == null ? (data.personalError ? "<p>Unable to load your decision count.</p>" : "")
      : `<p class="u-mb-3"><a href="#/decisions">${esc(plural(data.personal.length, "request or order approval"))} awaiting you in this scope</a></p>`;
    return UI.card({ title: "Approval Coverage", cls: "u-mt-4", sub: "Open requisition and PO stages with the approver, reminder or routing hold recorded on each document.",
      actions: director ? `<a class="btn btn-sm" href="#/automated-report">Automated Purchasing Report</a>` : "",
      body: personal + table(["Record", "Plant", "Status", "Reason", "Owner", "Waiting"], data.rows.map((row) => [
        record(row.link, row.ref), esc(row.plant || "—"), UI.pill(row.status, row.routing ? "blocked" : "waiting"),
        esc(tidyMoney(row.reason)), esc(row.owner), esc(plural(row.age_days, "working day")),
      ]), data.error ? "Unable to load approval coverage" : "No open requisition or PO approvals in this scope") +
      (data.error && data.rows.length ? '<p class="cell-muted u-mt-3">Some approval records could not load.</p>' : "") });
  }

  function renderDrill(data, filters) {
    const rows = filters.unassigned === "1" ? data.rows.filter((row) => !row.location) : data.rows;
    const location = filters.unassigned === "1" ? "Unassigned plant" : filters.plant || filters.scopeLabel;
    return UI.card({ title: esc(data.title), sub: esc([location, buckets[filters.bucket], plural(rows.length, "case")].filter(Boolean).join(" · ")),
      actions: `<a class="btn btn-sm" href="${esc(href({ plant: filters.plant }))}">Close list</a>`,
      body: table(["Record", "Plant", "Since", "Waiting", "Value"], rows.map((row) => [
        record(data.stage === "awaiting_invoice" ? `#/purchase-orders/${encodeURIComponent(row.id)}` : row.link, row.label),
        esc(row.location || "—"), esc(formatDate(row.since)), esc(plural(row.age_days, "working day")), esc(formatMoney(row.value)),
      ]), data.error ? "Unable to load stage records" : "No cases match this stage and age band") +
        (data.error && rows.length ? '<p class="cell-muted u-mt-3">Some stage records could not load.</p>' : "") });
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
    const query = { ...Object.fromEntries(new URLSearchParams(params.id || "")), ...params };
    const api = params.api || API;
    const me = params.me || Auth.me;
    const director = (params.role || roleFor(me)) === "director";
    const locations = [...new Set((params.locations || me?.locations || []).filter(Boolean))];
    const requested = String(query.plant || "");
    const location = locations.length ? (locations.includes(requested) ? requested : locations.length === 1 ? locations[0] : "") : director ? requested : "";
    const scopes = location ? [location] : locations.length ? locations : [""];
    container.innerHTML = `<div class="page-header"><h1>Procurement Overview</h1></div>
      <div data-procurement-overview>${UI.loadingState(4, "Loading the procurement pipeline…")}</div>`;
    const body = container.querySelector("[data-procurement-overview]");
    try {
      if (!director && !locations.length) {
        body.innerHTML = UI.card({ title: "Approval Coverage", body: failure("plant-scoped records", { status: 403 }) });
        return;
      }
      const [tower, coverage, kpis] = await Promise.all([
        towerFor(api, scopes), coverageFor(api, scopes),
        director && !location && !locations.length ? read(api, "/api/kpis") : {},
      ]);
      if (!body.isConnected) return;
      const stage = tower.data?.stages.some((row) => row.stage === query.stage) ? query.stage : "";
      const filters = { plant: location, stage, scopeLabel: locations.length ? "All assigned plants" : "All plants",
        bucket: Object.hasOwn(buckets, query.bucket) ? query.bucket : "",
        unassigned: director && !location && !locations.length ? query.unassigned : "" };
      const kpi = kpis.data?.spend_under_management;
      body.innerHTML = (tower.data ? renderPipeline(tower.data, location, locations, director, stage) : failure("the procurement pipeline", tower.error)) +
        (tower.data && tower.error ? '<p class="cell-muted">Some plant stages could not load.</p>' : "") +
        renderCoverage(coverage, director) +
        (kpi?.pct != null ? UI.card({ title: "Company-wide purchasing measures", cls: "u-mt-4", body: UI.kpi({ label: "Spend under management",
          value: `${kpi.pct}%`, sub: "Purchase order value on contracts or awarded quotations · All recorded dates", href: "#/purchase-orders" }) })
          : kpis.error ? failure("purchasing measures", kpis.error) : "");
      body.addEventListener("click", (event) => {
        if (event.target.closest("button, input, select")) return;
        const link = event.target.closest('a[href^="#/"]') || event.target.closest("[data-overview-row]")?.querySelector("a");
        if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        open(params, link.getAttribute("href"));
      });
      body.querySelector("[data-overview-filter]")?.addEventListener("submit", (event) => {
        event.preventDefault();
        open(params, href({ plant: new FormData(event.currentTarget).get("plant") }));
      });
      UI.enhanceTables(body);
      if (!stage) return;
      const drill = body.querySelector("[data-overview-drill]");
      try {
        const data = await stageFor(api, stage, scopes, filters.bucket);
        if (!drill.isConnected) return;
        drill.innerHTML = data.title ? renderDrill(data, filters) : failure("stage records", data.error);
        UI.enhanceTables(drill);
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
