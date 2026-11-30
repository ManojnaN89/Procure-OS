/** Read-only pipeline and approval coverage for the active work view. */
const ProcurementOverviewView = (() => {
  const route = "procurement-overview";
  const esc = escapeHtml;
  const approvalStages = ["request_approval", "po_approval"];
  const buckets = { "0-2": "0–2 days", "3-7": "3–7 days", "8-14": "8–14 days", "15+": "15+ days" };
  function roleFor(me) {
    if (typeof WorkViews !== "undefined") return WorkViews.active();
    return String(me?.designation || me?.role || "").toLowerCase().replaceAll(" ", "_");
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

  async function ownPlant(api, me, assignedPlant) {
    const location = assignedPlant || me?.plant_code || me?.scope_location || me?.location_code;
    if (typeof location === "string" && location) return location;
    const form = await api.getJSON("/api/requisition-form");
    return form.location || "";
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
    rows.sort((a, b) => b.age_days - a.age_days || a.since.localeCompare(b.since));
    return { rows, personal, partial };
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

  function renderPipeline(tower, location, director, active) {
    const stages = [...tower.stages].sort((a, b) => b.oldest_days - a.oldest_days || b.count - a.count);
    const drill = (stage, value, filter = {}) => `<a href="${esc(href({ plant: location, stage, ...filter }))}">${esc(value)}</a>`;
    const rows = stages.map((stage) => [
      drill(stage.stage, stage.title),
      drill(stage.stage, stage.count),
      drill(stage.stage, formatMoney(stage.value)),
      ...Object.keys(buckets).map((bucket) => drill(stage.stage, stage.buckets[bucket], { bucket })),
      stage.count ? drill(stage.stage, plural(stage.oldest_days, "working day")) : "—",
      ...(!location && director ? [Object.entries(stage.by_location).map(([plant, value]) => plant === "-"
        ? `Unassigned ${drill(stage.stage, value.count, { unassigned: "1" })}`
        : `${esc(plant)} ${drill(stage.stage, value.count, { plant })}`).join(" · ") || "—"] : []),
    ]);
    const select = director ? `<form class="filter-bar" data-overview-filter>
      <label class="field">Plant <select name="plant"><option value="">All plants</option>
      ${tower.locations.map((place) => `<option${place === location ? " selected" : ""} value="${esc(place)}">${esc(place)}</option>`).join("")}</select></label>
      <button class="btn btn-sm" type="submit">Apply</button></form>` : "";
    return UI.card({ title: "Cross-Plant Pipeline", sub: `${esc(location || "All plants")} · ${esc(formatDate(tower.as_of))} · Age in working days`,
      body: select + table(["Stage", "Open cases", "Stage value", ...Object.values(buckets), "Oldest wait",
        ...(!location && director ? ["By plant"] : [])], rows, "No purchasing stages to show") +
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
    const location = filters.unassigned === "1" ? "Unassigned plant" : filters.plant || "All plants";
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
    container.innerHTML = `<div class="page-header"><h1>Procurement Overview</h1></div>
      <div data-procurement-overview>${UI.loadingState(4, "Loading the procurement pipeline…")}</div>`;
    const body = container.querySelector("[data-procurement-overview]");
    try {
      const location = director ? String(query.plant || "") : await ownPlant(api, me, params.location);
      if (!body.isConnected) return;
      if (!director && !location) {
        body.innerHTML = UI.emptyState({ title: "Plant scope is not available yet", text: "Ask your administrator to check your plant assignment." });
        return;
      }
      const [tower, coverage, kpis] = await Promise.allSettled([
        api.getJSON(source("", location)), approvalCoverage(api, location),
        director && !location ? api.getJSON("/api/kpis") : null,
      ]);
      if (!body.isConnected) return;
      const stage = tower.value?.stages.some((row) => row.stage === query.stage) ? query.stage : "";
      const filters = { plant: location, stage, bucket: Object.hasOwn(buckets, query.bucket) ? query.bucket : "",
        unassigned: director && !location ? query.unassigned : "" };
      const kpi = kpis.value?.spend_under_management;
      body.innerHTML = (tower.status === "fulfilled" ? renderPipeline(tower.value, location, director, stage) : failure("the procurement pipeline", tower.reason)) +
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
        const data = await api.getJSON(source(`/${stage}`, location, filters.bucket));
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
