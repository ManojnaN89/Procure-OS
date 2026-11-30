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

  async function plantExceptions(api, stages, path, kind) {
    const rows = [];
    let partial = false;
    for (let index = 0; index < stages.length; index += 8) {
      const batch = await Promise.allSettled(stages.slice(index, index + 8).map(async (stage) => {
        const doc = await api.getJSON(`/api/${path}/${encodeURIComponent(stage.id)}`);
        const step = doc.approval?.steps?.find((item) => item.status === "pending" && item.reminded_at);
        if (kind === "approval" && step) return { ...stage, ref: stage.id, kind, status: "Approval reminder",
          owner: step.stand_in || step.name, reason: `Reminded on ${formatDate(step.reminded_at)}`, plant: stage.location };
        if (kind === "order" && doc.hold_reason?.startsWith("Nobody may approve it:")) return { ...stage,
          ref: stage.id, kind, status: "Routing gap", owner: "Approval rules administrator", reason: doc.hold_reason, plant: stage.location };
        return null;
      }));
      partial ||= batch.some((result) => result.status === "rejected");
      rows.push(...batch.map((result) => result.value).filter(Boolean));
    }
    return { rows, partial };
  }

  async function approvalCoverage(api, location = "") {
    const reads = [api.getJSON(source("/request_approval", location)), api.getJSON(source("/po_approval", location)), api.getJSON("/api/decisions")];
    if (!location) reads.push(api.getJSON("/api/exceptions?kind=approval"), api.getJSON("/api/exceptions?kind=order"));
    const [requests, orders, decisions, delays, gaps] = await Promise.allSettled(reads);
    const data = (result) => result.status === "fulfilled" ? result.value : null;
    const requestById = new Map((data(requests)?.rows || []).map((row) => [row.id, row]));
    const orderById = new Map((data(orders)?.rows || []).map((row) => [row.id, row]));
    const personal = data(decisions)?.items.filter((item) => (
      item.kind === "request_approval" && requestById.has(item.record) || item.kind === "order_approval" && orderById.has(item.record)
    ));
    let partial = [requests, orders].some((result) => result.status === "rejected");
    let rows;
    if (location) {
      const results = await Promise.all([
        plantExceptions(api, [...requestById.values()], "requisitions", "approval"),
        plantExceptions(api, [...orderById.values()], "purchase-orders", "order"),
      ]);
      rows = results.flatMap((result) => result.rows);
      partial ||= results.some((result) => result.partial);
    } else {
      rows = [[delays, requestById, "Approval reminder"], [gaps, orderById, "Routing gap"]].flatMap(([result, byId, status]) =>
        (data(result)?.rows || []).filter((item) => byId.has(item.ref)).map((item) => ({ ...item, status, plant: byId.get(item.ref).location })));
      partial ||= [delays, gaps].some((result) => result.status === "rejected");
    }
    rows.sort((a, b) => Number(b.kind === "order") - Number(a.kind === "order") ||
      b.age_days - a.age_days || a.ref.localeCompare(b.ref));
    return { rows, personal, partial };
  }

  async function towerFor(api, locations) {
    const views = await Promise.all(locations.map((plant) => api.getJSON(source("", plant))));
    if (views.length === 1) return views[0];
    const stages = new Map();
    views.flatMap((view) => view.stages).forEach((stage) => {
      const total = stages.get(stage.stage) || { ...stage, count: 0, valuePaise: 0n, buckets: {}, by_location: {}, oldest_days: 0 };
      total.count += stage.count;
      const value = AutomatedReportView.paise(stage.value);
      total.valuePaise = value == null || total.valuePaise == null ? null : total.valuePaise + value;
      total.oldest_days = Math.max(total.oldest_days, stage.oldest_days);
      for (const bucket of Object.keys(buckets)) total.buckets[bucket] = (total.buckets[bucket] || 0) + (stage.buckets[bucket] || 0);
      Object.assign(total.by_location, stage.by_location);
      stages.set(stage.stage, total);
    });
    return { as_of: views[0].as_of, locations, stages: [...stages.values()] };
  }

  async function coverageFor(api, locations) {
    const results = await Promise.all(locations.map((plant) => approvalCoverage(api, plant)));
    return {
      rows: results.flatMap((result) => result.rows).sort((a, b) => Number(b.kind === "order") - Number(a.kind === "order") ||
        b.age_days - a.age_days || a.ref.localeCompare(b.ref)),
      personal: results.every((result) => result.personal != null) ? results.flatMap((result) => result.personal) : undefined,
      partial: results.some((result) => result.partial),
    };
  }

  async function stageFor(api, stage, locations, bucket) {
    const results = await Promise.all(locations.map((plant) => api.getJSON(source("/" + stage, plant, bucket))));
    return { ...results[0], rows: results.flatMap((result) => result.rows).sort((a, b) => b.age_days - a.age_days || a.id.localeCompare(b.id)) };
  }

  function table(columns, rows, empty) {
    if (!rows.length) return UI.emptyState({ title: empty, compact: true });
    return `<div class="table-wrap"><table class="data-table"><thead><tr>${columns.map((label) => `<th scope="col">${label}</th>`).join("")}</tr></thead>
      <tbody>${rows.map((cells) => `<tr>${cells.map((cell) => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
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
    const personal = data.personal == null ? "" : `<p class="u-mb-3"><a href="#/decisions">${esc(plural(data.personal.length, "request or order approval"))} awaiting you in this scope</a></p>`;
    return UI.card({ title: "Approval Coverage", cls: "u-mt-4", sub: "Approval reminders and order routing gaps in the records available to you.",
      actions: director ? `<a class="btn btn-sm" href="#/automated-report">Automated Purchasing Report</a>` : "",
      body: personal + table(["Record", "Plant", "Status", "Reason", "Owner", "Waiting"], data.rows.map((row) => [
        record(row.link, row.ref), esc(row.plant || "—"), UI.pill(row.status, row.kind === "order" ? "blocked" : "waiting"),
        esc(tidyMoney(row.reason)), esc(row.case?.assignee_name || row.owner), esc(plural(row.age_days, "working day")),
      ]), data.partial ? "Some approval evidence could not load" : "No approval exceptions surfaced in this scope") +
      `<p class="cell-muted u-mt-3">Full approval routing coverage is not available yet.</p>` });
  }

  function renderDrill(data, filters) {
    const rows = filters.unassigned === "1" ? data.rows.filter((row) => !row.location) : data.rows;
    const location = filters.unassigned === "1" ? "Unassigned plant" : filters.plant || filters.scopeLabel;
    return UI.card({ title: esc(data.title), sub: esc([location, buckets[filters.bucket], plural(rows.length, "case")].filter(Boolean).join(" · ")),
      actions: `<a class="btn btn-sm" href="${esc(href({ plant: filters.plant }))}">Close list</a>`,
      body: table(["Record", "Plant", "Since", "Waiting", "Value"], rows.map((row) => [
        record(data.stage === "awaiting_invoice" ? `#/purchase-orders/${encodeURIComponent(row.id)}` : row.link, row.label),
        esc(row.location || "—"), esc(formatDate(row.since)), esc(plural(row.age_days, "working day")), esc(formatMoney(row.value)),
      ]), "No cases match this stage and age band") });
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
        body.innerHTML = UI.emptyState({ title: "Plant scope is not available yet", text: "Ask your administrator to check your plant assignment." });
        return;
      }
      const [tower, coverage, kpis] = await Promise.allSettled([
        towerFor(api, scopes), coverageFor(api, scopes),
        director && !location && !locations.length ? api.getJSON("/api/kpis") : null,
      ]);
      if (!body.isConnected) return;
      const stage = tower.value?.stages.some((row) => row.stage === query.stage) ? query.stage : "";
      const filters = { plant: location, stage, scopeLabel: locations.length ? "All assigned plants" : "All plants",
        bucket: Object.hasOwn(buckets, query.bucket) ? query.bucket : "",
        unassigned: director && !location && !locations.length ? query.unassigned : "" };
      const kpi = kpis.value?.spend_under_management;
      body.innerHTML = (tower.status === "fulfilled" ? renderPipeline(tower.value, location, locations, director, stage) : failure("the procurement pipeline", tower.reason)) +
        (coverage.status === "fulfilled" ? renderCoverage(coverage.value, director) : failure("approval coverage", coverage.reason)) +
        (kpi?.pct != null ? UI.card({ title: "Company-wide purchasing measures", cls: "u-mt-4", body: UI.kpi({ label: "Spend under management",
          value: `${kpi.pct}%`, sub: "Purchase order value on contracts or awarded quotations · All recorded dates", href: "#/control-tower" }) }) : "");
      body.addEventListener("click", (event) => {
        const link = event.target.closest('a[href^="#/"]');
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
        drill.innerHTML = renderDrill(data, filters);
        UI.enhanceTables(drill);
      } catch (error) {
        if (drill.isConnected) drill.innerHTML = failure("stage records", error);
      }
    } catch (error) {
      if (body.isConnected) body.innerHTML = failure("your plant assignment", error);
    }
  }

  return { render, roleFor, approvalCoverage };
})();

{
  const register = () => { if (typeof Router.optionalView !== "function") Router.routes["procurement-overview"] = ProcurementOverviewView; };
  if (typeof Router !== "undefined") register();
  else document.addEventListener("DOMContentLoaded", register, { once: true });
}
