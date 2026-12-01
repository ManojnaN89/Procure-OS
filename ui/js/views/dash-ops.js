(() => {
  const dayMissing = "9999-12-31";
  const byId = (a, b) => String(a ?? "").localeCompare(String(b ?? ""), "en", { numeric: true });
  const byDate = (a, b) => (a || dayMissing).localeCompare(b || dayMissing);
  const words = (text) => String(text || "").replace(/_/g, " ").replace(/^./, (first) => first.toUpperCase());
  const join = (...parts) => parts.filter(Boolean).join(" · ");
  const dash = "—";
  const esc = (value) => escapeHtml(value ?? dash);
  const positive = (value) => /^(?=.*[1-9])\d+(?:\.\d+)?$/.test(formatQty(value));
  const qty = (value, unit) => value == null ? dash : [formatQty(value), unit].filter(Boolean).join(" ");
  const action = (route, params = {}) => ({ route, params });
  const read = (path, params = {}) => {
    const query = new URLSearchParams(Object.entries(params).filter(([, value]) => value != null && value !== ""));
    return path + (query.size ? "?" + query : "");
  };
  const byKey = (rows, key) => new Map(rows.map((row) => [key(row), row]));
  const poKey = (row) => `${row.po_no}/${row.line_no}`;
  const time = new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
  const shortDate = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short" });
  const istDay = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" });
  const inIst = (value) => `${time.format(new Date(value))} IST`;
  const onDate = (value) => value ? shortDate.format(new Date(value)) : "Undated";
  const businessDay = (value) => value ? istDay.format(new Date(value)) : null;
  const calendarAge = (today, day) => day ? Math.max(0, (Date.parse(today) - Date.parse(day)) / 86400000) : null;

  function fromDay(day, offset) {
    const date = new Date(`${day}T00:00:00Z`);
    date.setUTCDate(date.getUTCDate() + offset);
    return date.toISOString().slice(0, 10);
  }


  const collect = async (promise) => {
    try { return { data: await promise, error: null }; }
    catch (error) { return { data: null, error }; }
  };
  const tryRead = (promise) => promise.catch(() => null);
  const countOf = (result, count = (rows) => rows.length) => result.error ? null : count(result.data);
  const scopeParams = (env) => env.location ? { location: env.location } : {};
  const atLocation = (env, location) => (!env.location || env.location === location)
    && (!env.locations.length || env.locations.includes(location));
  const move = (target, params) => action(target.route, { ...target.params, ...params });
  const figure = (key, label, value, target, note = "") => ({ key, label, value, target, note });
  const queue = (label, target, result, map) => ({ label, target, rows: (result.data || []).map(map), error: result.error });
  const graph = (key, title, axis, points, description, options) => ({ key, title, axis, points, description, ...options });
  const point = (label, size, target, options) => ({ label, size, target, ...options });

  function dayBuckets(env, rows, targetFor) {
    const days = Array.from({ length: env.period }, (_, index) => fromDay(env.today, index));
    const last = days.at(-1);
    const group = (label, test, filters, options) => point(label, rows.filter(({ date }) => test(date)).length,
      targetFor(filters, test, label), options);
    return [
      group("Overdue", (date) => date && date < env.today, { dueBefore: env.today }, { tone: "danger" }),
      ...days.map((date) => group(onDate(date), (value) => value === date, { dueOn: date })),
      group("Later", (date) => date > last, { dueAfter: last }),
      group("Undated", (date) => !date, { undated: true }),
    ];
  }

  function datedRow(env, row) {
    const days = row.due ? (Date.parse(row.due) - Date.parse(env.today)) / 86400000 : null;
    const overdue = row.overdue || (days != null && days < 0);
    const soon = days != null && days >= 0 && days <= 2;
    const waited = row.age ?? calendarAge(env.today, businessDay(row.since));
    const age = waited == null ? "" : plural(waited, row.ageUnit || "day");
    return { ...row, waited, urgency: overdue ? 0 : soon ? 1 : row.tone === "danger" || row.tone === "warning" ? 2 : 3,
      time: row.due ? overdue ? "Overdue · " + onDate(row.due) : days === 0 ? "Due today" : "Due " + onDate(row.due) : row.time || age,
      timeTone: overdue ? "danger" : soon ? "warning" : "neutral",
      timeTitle: row.timeTitle || join(row.due && "Due " + onDate(row.due), age),
    };
  }

  function workQueues(env, queues) {
    const sorted = (rows) => rows.map((row) => datedRow(env, row)).sort((a, b) => a.urgency - b.urgency
      || byDate(a.due, b.due) || (b.waited ?? -1) - (a.waited ?? -1) || byId(a.record, b.record));
    const activeQueues = Object.fromEntries(Object.entries(queues).filter(([, value]) => value));
    const groups = Object.values(activeQueues);
    const seen = new Set();
    const all = sorted(groups.flatMap(({ rows }) => rows)).filter((row) => {
      const key = JSON.stringify([row.target, row.record, row.item]);
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
    return { all: { label: "All", rows: all, error: groups.find((group) => group.error)?.error },
      ...Object.fromEntries(Object.entries(activeQueues).map(([key, group]) =>
        [key, { ...group, rows: sorted(group.rows) }])) };
  }

  // Store only aggregate observations, scoped to this user, work view, and selection.
  function observedTiles(env, tiles) {
    if (!env.ctx.me?.tenant || env.ctx.me.user_id == null) return {};
    const key = "procureos_ops_counts:" + JSON.stringify([
      env.ctx.me.tenant, env.ctx.me.user_id, env.ctx.role, env.location, env.locations.slice().sort(), env.run,
    ]);
    const priorDate = fromDay(env.today, -7);
    const measured = tiles.filter((tile) => Number.isFinite(tile.value));
    let days;
    try {
      const saved = JSON.parse(localStorage.getItem(key) || "{}") || {};
      days = Object.fromEntries(Object.entries(saved).filter(([date]) => date >= priorDate && date <= env.today));
      days[env.today] = { ...days[env.today], ...Object.fromEntries(measured.map(({ key, value }) => [key, value])) };
      localStorage.setItem(key, JSON.stringify(days));
    } catch { return {}; }
    return Object.fromEntries(measured.map(({ key, value }) => {
      const history = Array.from({ length: 7 }, (_, index) => days[fromDay(env.today, index - 6)]?.[key] ?? null);
      const prior = days[priorDate]?.[key];
      return [key, { history, change: { delta: Number.isFinite(prior) ? value - prior : null, tone: "neutral" } }];
    }));
  }

  function optionList(options, selected) {
    return options.map(([value, label]) => `<option value="${esc(value)}"${String(value) === String(selected) ? " selected" : ""}>${esc(label)}</option>`).join("");
  }

  function header(env, title, view, href, updated) {
    const jobs = typeof WorkViews !== "undefined" ? WorkViews.keys() : [];
    const select = (label, id, options, selected) => `<label>${esc(label)}<select id="${id}">${optionList(options, selected)}</select></label>`;
    const locations = view.locationLabel && env.locations.length > 1 ? select(view.locationLabel, "ops-location",
      [["", "All locations"], ...env.locations.map((key) => [key, key])], env.location) : "";
    const roles = jobs.length > 1 ? select("Work view", "ops-work", jobs.map((key) => [key, WorkViews.label(key)]), env.ctx.role) : "";
    const runs = view.runChoices?.length ? select("Run", "ops-run", view.runChoices, env.run) : "";
    const quality = env.ctx.role === "quality";
    const dates = select(quality ? "Inspection age bands" : "Chart dates", "ops-period",
      quality ? [[7, "7-day bands"], [14, "14-day bands"]] : [[3, "Next 3 days"], [7, "Next 7 days"]], env.period);
    const create = view.create ? `<a class="dash-button" href="${esc(href(action("requisitions", { id: "new" })))}">New purchase request</a>` : "";
    return `<header class="dash-header"><div><h1>${esc(title)}</h1><p>${esc(view.scope)}</p>
      <p data-ops-fresh aria-live="polite">${updated ? "Data last updated " + esc(inIst(updated)) : ""}</p></div>
      <div class="dash-header-form">${locations}${roles}${runs}${dates}${create}</div></header>`;
  }

  function slot(key, span, markup, chart = false) {
    // Keep non-status marks on the cool colours shared by the three palettes.
    const colours = chart ? ";--dash-chart-2:var(--dash-chart-4);--dash-chart-3:var(--dash-chart-5)" : "";
    return `<div class="dash-slot" data-dash-span="${span}" data-ops-block="${key}" style="--dash-span:${span}${colours}">${markup}</div>`;
  }

  function mountRowStyles() {
    if (document.getElementById("ops-dashboard-rows")) return;
    const style = document.createElement("style");
    style.id = "ops-dashboard-rows";
    style.textContent = `
      .ops-dashboard .dash-row-heading { flex-wrap: wrap; row-gap: 4px; }
      .ops-dashboard .dash-row-heading :is(.dash-row-record, .dash-row-item, .dash-row-badge) {
        flex: 0 1 auto;
        max-width: 100%;
        overflow: visible;
        text-overflow: clip;
        white-space: normal;
        overflow-wrap: anywhere;
      }
    `;
    document.head.append(style);
  }

  async function renderRole(host, ctx, title, build) {
    // The application loads the kit after the dashboard modules.
    if (typeof DashKit === "undefined" && document.readyState === "loading") {
      await new Promise((resolve) => document.addEventListener("DOMContentLoaded", resolve, { once: true }));
      if (!host.isConnected) return;
    }
    const secondary = Boolean(ctx.me?.primary_role_key && ctx.me.primary_role_key !== ctx.role);
    const locations = secondary ? [] : [...new Set(ctx.me?.locations || [])];
    const state = window.history.state?.opsDashboard;
    const restore = state?.role === ctx.role && state.user === ctx.me?.user_id && state.tenant === ctx.me?.tenant ? state : null;
    const params = typeof Router !== "undefined" ? Router.context?.params || {} : {};
    const location = locations.length === 1 ? locations[0] :
      [params.opsLocation, restore?.location].find((place) => locations.includes(place) || place === "") ?? "";
    const period = Number(params.opsPeriod || restore?.period);
    const readCache = new Map();
    let updated;
    let revision = 0;
    function get(path) {
      if (!readCache.has(path)) readCache.set(path, Promise.resolve().then(() => ctx.api.getJSON(path)).then((data) => {
        updated = new Date();
        return data;
      }));
      return readCache.get(path);
    }
    const env = {
      ctx, location, locations, today: businessToday(), run: params.opsRun ?? restore?.run ?? "", get,
      period: period === (ctx.role === "quality" ? 14 : 3) ? period : 7,
      can: (...permissions) => !Array.isArray(ctx.me?.permissions) || permissions.some((key) => ctx.me.permissions.includes(key)),
    };
    mountRowStyles();
    const root = document.createElement("div");
    root.className = "dash-kit ops-dashboard";
    root.innerHTML = UI.loadingState(4);
    host.replaceChildren(root);
    let filter = params.opsFilter || restore?.filter || "all";
    const drill = (key, extra = {}) => action("dashboard", {
      opsQueue: key || undefined, opsFilter: filter, opsPeriod: env.period, opsLocation: env.location,
      opsRun: env.run || undefined, ...extra,
    });

    function workPreview(work, href) {
      return DashKit.workList({ ...work, rows: work.rows.map((row) => ({ ...row, href: href(row.target) })), limit: 8,
        viewAllHref: href(drill("work")), empty: "No work in this queue." });
    }

    async function paint(focusId) {
      const turn = ++revision;
      const view = await build({ ...env, drill });
      if (turn !== revision || !host.contains(root)) return;
      if (view.run !== undefined) env.run = view.run;
      const links = new Map();
      function href(target) {
        if (!target) return "";
        const { id, ...filters } = target.params;
        const hash = read("#/" + target.route + (id == null ? "" : "/" + encodeURIComponent(id)), filters);
        links.set(hash, target);
        return hash;
      }
      const queues = workQueues(env, view.queues);
      if (!Object.hasOwn(queues, filter)) filter = "all";
      const rows = (records) => records.map((row) => ({ ...row, href: href(row.target) }));
      const tiles = view.tiles.filter(Boolean);
      const history = observedTiles(env, tiles);
      const trendIcons = ["attention", "source", "quotes", "orders"];
      let content;
      if (params.opsQueue) {
        const work = params.opsQueue === "work" ? queues[filter] : view.drills?.[params.opsQueue];
        const controls = work?.target ? `<a class="dash-button" href="${esc(href(work.target))}">Open register</a>` : "";
        content = slot("drill", 12, DashKit.section({ title: work?.label || "Needs you now",
          controls: `${controls} <a class="dash-text-link" href="${esc(href(drill("")))}">Back to dashboard</a>`,
          body: DashKit.workList({ rows: rows((work?.rows || []).map((row) => datedRow(env, row))), error: work?.error,
            empty: "No work in this queue." }) }));
      } else {
        content = tiles.map((tile, index) => slot(tile.key, 3, DashKit.tile({ ...tile, ...history[tile.key], tint: index + 1,
          href: href(tile.target), symbol: trendIcons[index], note: tile.value == null ? "Unable to load" : tile.note }))).join("");
        const filters = Object.entries(queues).map(([key, group]) => ({
          key, label: group.label, count: group.rows.length, active: filter === key,
        }));
        content += slot("work", 12, DashKit.section({ title: "Needs you now", emphasis: true,
          controls: DashKit.filters({ label: "Filter work", items: filters }),
          body: `<div data-ops-work aria-live="polite">${workPreview(queues[filter], href)}</div>` }));
        content += view.charts.map((chart) => slot(chart.key, 6,
          DashKit.chart({ ...chart, points: chart.points.map((entry) => ({ ...entry, href: href(entry.target) })) }), true)).join("");
        content += view.lists.map((list) => slot(list.key, 12, DashKit.section({
          title: list.label, description: list.description,
          controls: list.alternate ? `<a class="dash-text-link" href="${esc(href(list.alternate))}">Open MRP runs</a>` : "",
          body: DashKit.workList({ ...list, rows: rows(list.rows.map((row) => datedRow(env, row))),
            viewAllHref: href(list.target), limit: 5 }),
        }))).join("");
      }
      root.innerHTML = header(env, title, view, href, updated) + `<div class="dash-grid">${content}</div>`;
      root.onclick = (event) => {
        const chip = event.target.closest("[data-dash-filter]");
        if (chip && Object.hasOwn(queues, chip.dataset.dashFilter)) {
          filter = chip.dataset.dashFilter;
          root.querySelectorAll("[data-dash-filter]").forEach((button) => button.setAttribute("aria-pressed", String(button === chip)));
          root.querySelector("[data-ops-work]").innerHTML = workPreview(queues[filter], href);
          return;
        }
        const anchor = event.target.closest('a[href^="#/"]') ||
          (!window.getSelection()?.toString() && event.target.closest("[data-dash-row]")?.querySelector("a"));
        if (!anchor || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        const target = links.get(anchor.getAttribute("href"));
        if (!target) return;
        event.preventDefault();
        window.history.replaceState({ ...window.history.state, opsDashboard: {
          user: ctx.me?.user_id, tenant: ctx.me?.tenant, role: ctx.role, filter,
          location: env.location, run: env.run, period: env.period, scroll: window.scrollY,
        } }, "");
        ctx.openRoute(target.route, target.params);
      };
      if (focusId) root.querySelector("#" + focusId)?.focus();
    }
    root.addEventListener("change", (event) => {
      const { id, value } = event.target;
      if (id === "ops-work") {
        WorkViews.select(value);
        if (typeof TopBar !== "undefined") TopBar.workViews();
        ctx.openRoute("dashboard");
        return;
      }
      if (id === "ops-location") { env.location = value; env.run = ""; }
      else if (id === "ops-run") env.run = value;
      else if (id === "ops-period") env.period = Number(value);
      else return;
      paint(id);
    });
    await paint();
    if (restore?.scroll && root.isConnected && !params.opsQueue) window.scrollTo(0, restore.scroll);
  }

  const requisitions = (params) => action("requisitions", { tab: "mine", ...params });
  const services = (params) => action("services", { tab: "todo", ...params });

  async function requesterDashboard(env) {
    const canRead = env.can("request.view_own", "request.view", "request.create", "request.submit", "request.approve");
    const toFinish = requisitions({ status: "draft,returned" });
    const inProgress = requisitions({ status: "pending,approved" });
    const [mine, serviceRows] = await Promise.all([
      canRead ? collect(env.get("/api/requisitions").then((rows) => rows.filter((row) => row.mine))) : { data: [] },
      collect(env.get("/api/services/to-confirm").then(({ lines }) => lines.filter((line) => positive(line.left)))),
    ]);
    const own = mine.data || [];
    const counts = (status) => countOf(mine, (rows) => rows.filter((row) => row.status === status).length);
    const drafts = own.filter((row) => ["draft", "returned"].includes(row.status))
      .sort((a, b) => Number(b.status === "returned") - Number(a.status === "returned"));
    const submitted = own.filter((row) => ["pending", "approved"].includes(row.status));
    const details = await Promise.all(drafts.slice(0, 5).map((row) => tryRead(env.get("/api/requisitions/" + encodeURIComponent(row.id)))));
    const finish = queue("Requests to finish", toFinish, { ...mine, data: drafts }, (row, index) => {
      const doc = details[index];
      const reason = row.status === "returned" && doc?.approval?.steps.find((step) => step.status === "returned")?.comment;
      return {
        record: row.id, item: row.title, status: row.status, badge: words(row.status), tone: row.status === "returned" ? "danger" : "info",
        reason: reason || (row.status === "returned" ? "Revise and resubmit the request" : "Finish and submit the draft"),
        owner: row.requested_by || "Requester", due: doc?.need_by, since: row.created_at,
        target: action("requisitions", { id: row.id }), action: "Resume request",
      };
    });
    const confirmations = queue("Service confirmations", services(), serviceRows, (row) => ({
      record: poKey(row), item: row.name, badge: "Service entry", tone: "info",
      reason: join(qty(row.left, row.uom) + " left to confirm", row.supplier), owner: "Requester", due: row.need_by,
      target: services({ po: row.po_no, line: row.line_no }), action: "Confirm service",
    }));
    const progress = queue("Purchases in progress", inProgress, { ...mine, data: submitted }, (row) => ({
      record: row.id, item: row.title, status: row.status, badge: row.status === "pending" ? "Awaiting approval" : "Approved",
      tone: row.status === "pending" ? "info" : "success",
      reason: row.status === "pending" ? "Waiting for approval" : "Open lines still to order",
      owner: row.waiting_for || (row.status === "pending" ? "Approver" : "Purchasing"), since: row.created_at,
      target: action("requisitions", { id: row.id }), action: "Track purchase",
    }));
    const states = [
      ["draft", "Drafts", finish], ["returned", "Returned", finish],
      ["pending", "Awaiting approval", progress], ["approved", "Open approved", progress],
    ];
    const statusDrills = Object.fromEntries(states.map(([key, label, group]) => [key, {
      ...group, label, rows: group.rows.filter((row) => row.status === key), target: requisitions({ status: key }),
    }]));
    const serviceDrills = {};
    const duePoints = serviceRows.data ? dayBuckets(env, confirmations.rows.map((row) => ({ date: row.due })),
      (filters, test, label) => {
        const [field, value] = Object.entries(filters)[0];
        const key = `service-${field}-${value}`;
        serviceDrills[key] = { ...confirmations, label: join(confirmations.label, label),
          rows: confirmations.rows.filter(({ due }) => test(due)) };
        return env.drill(key);
      }) : [];
    return {
      scope: "Own requests and service lines · " + onDate(env.today), create: env.can("request.create"),
      tiles: [
        canRead && figure("returned", "Returned requests", counts("returned"), requisitions({ status: "returned" }),
          "Own returns in the latest 500 requisitions."),
        canRead && figure("drafts", "Draft requests", counts("draft"), requisitions({ status: "draft" }), "Own drafts in the latest 500 requisitions."),
        canRead && figure("progress", "Purchases in progress", mine.error ? null : submitted.length, inProgress,
          "Own open approved requests and requests awaiting approval."),
        figure("pending-service", "Pending service entry", countOf(serviceRows), services(), "Own PO lines with service quantity left to confirm."),
      ],
      queues: { finish: canRead && finish, services: confirmations },
      drills: { ...statusDrills, ...serviceDrills },
      charts: [
        graph("request-states", "My requisitions by state", "Requests", canRead && !mine.error
          ? states.map(([key, label]) => point(label, counts(key), env.drill(key))) : [],
        submitted.length ? plural(submitted.length, "purchase request") + (submitted.length === 1 ? " still has" : " still have") + " an approval or ordering step."
          : "Shows drafts, returns and the two open purchase stages.", { error: mine.error, empty: "No requisitions in scope." }),
        graph("service-dates", "Service confirmations by need-by date", "Service PO lines", duePoints,
          duePoints[0]?.size ? plural(duePoints[0].size, "service line") + " past its need-by date."
            : "Open service lines are grouped by their PO line’s need-by date.",
          { orientation: "column", error: serviceRows.error }),
      ],
      lists: canRead ? [{ ...progress, key: "tracking", description: "Newest first by request creation date.",
        empty: "No open approved requests or requests awaiting approval in this register" }] : [],
    };
  }

  const planning = (tab, params) => action("material-planning/" + tab, params);
  const mrpPath = (run) => "/api/mrp/runs/" + encodeURIComponent(run.no);
  const planStage = (row, key) => row.stages.find((stage) => stage.key === key);
  const planRisk = (row) => row.state === "waiting" || row.state === "blocked";
  const planReady = (row) => planStage(row, "check")?.state === "waiting" || !planStage(row, "mrp")?.no;
  const planSort = (a, b) => byDate(a.date, b.date) || byId(a.id, b.id);
  const lowStock = (row) => ["stockout", "below_safety", "reorder"].includes(row.status);
  const stockLink = (scope, row) => action("inventory", { ...scope, ...(row && { location: row.location_code, search: row.item_code }) });

  async function selectRuns(env) {
    const listing = await env.get("/api/mrp/runs");
    if (!listing.length) return { candidates: [], run: null };
    if (!env.locations.length) {
      const selected = listing.find((row) => row.no === env.run) || listing[0];
      return { candidates: listing, run: await env.get(mrpPath(selected)) };
    }
    const details = await Promise.all(listing.map((row) => env.get(mrpPath(row))));
    const candidates = details.filter((run) => atLocation(env, run.parameters.location));
    return { candidates, run: candidates.find((row) => row.no === env.run) || candidates[0] || null };
  }

  function runRisks(run, items) {
    const byLine = new Map();
    for (const item of items) {
      if (!byLine.has(item.line_no)) byLine.set(item.line_no, []);
      byLine.get(item.line_no).push(item);
    }
    return run.lines.flatMap((line) => {
      const reasons = byLine.get(line.line_no) || [];
      if (!reasons.length && !positive(line.net)) return [];
      const deadlines = reasons.map((item) => item.target_due_on || item.current_due_on).filter(Boolean).sort();
      return [{
        id: line.line_no, record: `${run.no}/${line.line_no}`, item: line.item_name || line.item_code, quantity: qty(positive(line.net) ? line.net : reasons[0]?.qty, line.uom),
        need: line.need_date, date: deadlines[0] || line.order_by || line.need_date,
        state: [...new Set(reasons.map((item) => words(item.kind)))].join(", ") || "Net shortfall", owner: run.by,
        target: planning("requirements", { id: run.no, item: line.item_code }),
      }];
    }).sort(planSort);
  }

  function planPreview(rows, target) {
    return rows.map((row) => ({
      id: row.plan_no, item: row.item_name, quantity: qty(row.qty, row.uom), plant: row.location_code,
      need: row.need_by, date: row.need_by,
      state: planStage(row, "check")?.state === "waiting" ? "Stock check waiting" : row.stage_name,
      owner: row.waiting_on || "Planning",
      target: action(target.route, { ...target.params, search: row.plan_no }),
    })).sort(planSort);
  }


  async function planningDashboard(env) {
    const scope = scopeParams(env);
    const planTarget = planning("plan-tracker", scope);
    const [selected, imported, inventory] = await Promise.all([
      collect(selectRuns(env)),
      collect(env.get("/api/trace/plan").then(({ lines }) => lines.filter((row) => atLocation(env, row.location_code)))),
      collect(env.get(read("/api/inventory", scope)).then(({ lines }) => lines.filter((row) => atLocation(env, row.location_code) && lowStock(row)))),
    ]);
    const { candidates = [], run } = selected.data || {};
    const runChoices = candidates.map((row) => [row.no, join(row.no, onDate(row.run_at))]);
    const runTarget = planning("runs", { ...scope, id: run?.no });
    const requirements = run ? planning("requirements", { ...scope, id: run.no }) : planTarget;
    const canRelease = env.can("mrp.release");
    const riskBasis = run
      ? "Counts run lines with an exception or a net shortfall."
      : "Counts imported plan lines waiting on a step or blocked.";
    const readinessBasis = run ? "Buy lines with a positive release quantity on the current, unreleased run."
      : "Counts imported plan lines awaiting MRP or a stock check.";
    const plans = imported.data || [];
    const risk = run ? await collect(env.get(mrpPath(run) + "/exceptions").then(({ items }) => runRisks(run, items)))
      : { ...imported, data: planPreview(plans.filter(planRisk), planTarget) };
    const release = run ? { data:
      (run.business_date === env.today && run.status === "done" ? run.lines.filter((line) => positive(line.release_qty)) : [])
        .map((line) => ({
          id: run.no, record: `${run.no}/${line.line_no}`, item: line.item_name || line.item_code, plant: run.parameters.location,
          quantity: qty(line.release_qty, line.uom), date: line.order_by || line.need_date,
          state: "Proposed buy", owner: run.by, target: planning("requirements", { id: run.no, item: line.item_code, tab: "short" }),
        })).sort(planSort),
    } : { ...imported, data: planPreview(plans.filter(planReady), planTarget) };
    const shortageRows = plans.filter((row) => planStage(row, "shortage")?.no);
    const usePlanShortages = shortageRows.length > 0;
    const shortageTarget = usePlanShortages ? planTarget : stockLink(scope);
    const shortages = usePlanShortages ? queue("Shortages", shortageTarget, { data: shortageRows }, (row) => {
      const shortage = planStage(row, "shortage");
      const request = planStage(row, "request");
      return {
        record: row.plan_no, item: row.item_name, badge: "Shortage", tone: "warning", due: row.need_by,
        reason: join(shortage.detail, request?.no || request?.detail || "Awaiting requisition"),
        owner: row.waiting_on || row.stage_name, target: planning("plan-tracker", { ...scope, search: row.plan_no }), action: "Trace purchase",
      };
    }) : queue("Low stock", shortageTarget, inventory, (row) => ({
      record: row.item_code, item: row.item_name, badge: words(row.status), tone: "warning",
      reason: join(qty(row.on_hand, row.uom) + " on hand", qty(row.on_order, row.uom) + " on order"),
      owner: row.location_name, target: stockLink(scope, row), action: "Open stock",
    }));
    const risks = queue("At risk", requirements, risk, (row) => ({
      record: row.record || row.id, item: row.item, badge: run ? "Requirement at risk" : row.state, tone: "warning",
      reason: join(run && row.state, row.quantity, run && row.need && "Needed " + onDate(row.need)),
      owner: row.owner, due: row.date, target: row.target, action: run ? "Review requirement" : "Review plan",
    }));
    const ready = queue("Stock check", requirements, release, (row) => ({
      record: row.record || row.id, item: row.item, badge: row.state, tone: "info",
      reason: join(row.plant, row.quantity), owner: row.owner, due: row.date, target: row.target,
      action: run ? "Review release" : "Review plan",
    }));
    const inputRows = [];
    if (!selected.error && run) {
      const inputCounts = join(plural(run.lines.length, "requirement line"), plural(Object.keys(run.bom_versions).length, "BOM version"),
        plural(Object.keys(run.policy_revisions).length, "item policy revision"));
      inputRows.push({ record: run.no, item: run.parameters.location, badge: words(run.status), tone: "info",
        reason: inputCounts, owner: run.by, time: onDate(run.business_date), timeTitle: inIst(run.run_at),
        target: runTarget, action: "Open MRP run" });
    } else if (!selected.error && !imported.error) {
      const latest = plans.map((row) => planStage(row, "erp")?.at).filter(Boolean).sort().at(-1);
      inputRows.push({ record: "Imported production plan", item: plural(plans.length, "open production plan line"),
        reason: latest ? "Latest input " + onDate(latest) : "Open production orders", target: planTarget, action: "Open production plan" });
    }
    const datePoints = risk.error ? [] : dayBuckets(env, risk.data, (filters) => move(requirements, filters));
    const queues = { risk: risks, ready: canRelease && ready, shortage: shortages };
    const counts = Object.entries(queues).flatMap(([key, work]) => work && !work.error
      ? [point(work.label, work.rows.length, env.drill("work", { opsFilter: key }))] : []);
    return {
      locationLabel: "Plant", runChoices, run: run?.no || "", scope: join("Planning", env.location || "All locations", onDate(env.today)),
      tiles: [
        figure("risk", run ? "Requirements at risk" : "Plan lines waiting", countOf(risk), requirements, riskBasis),
        canRelease && figure("ready", run ? "Ready for stock check" : "Plan lines awaiting MRP or stock check", countOf(release), requirements, readinessBasis),
        figure("shortage", usePlanShortages ? "Plan lines with shortages" : "Low-stock positions",
          shortages.error ? null : shortages.rows.length, shortageTarget, usePlanShortages
            ? "Counts plan lines with a confirmed shortage." : "Item-location balances at stockout, below safety stock or at reorder."),
        figure("plan-input", run ? "Requirements in this run" : "Open production plan lines",
          run ? run.lines.length : countOf(imported), run ? runTarget : planTarget),
      ],
      queues,
      charts: [
        graph("risk-chart", run ? "Requirements at risk by action date" : "Waiting plan lines by need-by date",
          run ? "Requirements" : "Plan lines", datePoints,
          datePoints[0]?.size ? plural(datePoints[0].size, "line") + " past the recorded " + (run ? "action date." : "need-by date.")
            : run ? "Uses the exception date, then the order-by or need-by date." : "Production need-by dates show when waiting plans are needed.",
          { orientation: "column", error: risk.error }),
        graph("planning-queues", "Planning work by queue", "Queue entries", counts,
          "A requirement can appear in more than one queue.", { error: Object.values(queues).find((work) => work?.error)?.error }),
      ],
      lists: [{ key: "run", label: "Planning run and input status", rows: inputRows,
        error: selected.error || (!run && imported.error), alternate: run ? null : runTarget }],
    };
  }

  const inbound = (params) => action("goods-receipt/inbound", params);
  const materials = (tab, params) => action("material-requests/" + tab, params);

  function openGoods(env, orders) {
    return orders.filter((order) => atLocation(env, order.ship_to)).flatMap((order) => order.lines.map((line) => ({
      po_no: order.id, line_no: line.line_no, item: line.name, supplier: order.supplier,
      date: line.due, ordered: line.ordered, received: line.received, uom: line.uom,
    }))).sort((a, b) => byDate(a.date, b.date) || byId(a.po_no, b.po_no) || byId(a.line_no, b.line_no));
  }


  async function storeDashboard(env) {
    const canReceive = env.can("grn.create");
    const canStock = env.can("stock.view", "material.manage");
    const canCheck = env.can("material.manage");
    const canShortages = env.can("stock.view");
    const scope = scopeParams(env);
    const inboundTarget = inbound(scope);
    const checksTarget = materials("store-check", scope);
    const unorderedTarget = action("goods-receipt/unordered", { ...scope, openOnly: true });
    const shortageTarget = materials("shortages", scope);
    const requestsTarget = materials("material-requests", scope);
    const dateBasis = "Uses the supplier’s promised date, or the PO line’s need-by date.";
    const waiting = canReceive && env.get("/api/receiving/waiting").then((orders) => openGoods(env, orders));
    const due = canReceive && env.get(read("/api/receiving/due-today", { on: env.today, include_overdue: true, ...scope }))
      .then(({ lines }) => lines.filter((line) => positive(line.remaining) && atLocation(env, line.location))
        .sort((a, b) => byDate(a.due_on, b.due_on) || byId(a.po_no, b.po_no) || byId(a.line_no, b.line_no)));
    const requests = canStock && env.get("/api/material-requests")
      .then(({ requests }) => requests.filter((row) => atLocation(env, row.location_code)));
    const scopedRequests = canStock && env.locations.length ? requests.then((heads) => new Set(heads.map((row) => row.no))) : null;
    const inScope = (rows, scoped) => scoped ? rows.filter((row) => scoped.has(row.mr_no)) : rows;
    const checks = canCheck && Promise.all([env.get("/api/store-checks"), scopedRequests])
      .then(([rows, scoped]) => inScope(rows, scoped).sort((a, b) => byDate(a.created_at, b.created_at) || byId(a.no, b.no)));
    const shortages = canShortages && Promise.all([env.get("/api/shortages"), scopedRequests])
      .then(([rows, scoped]) => inScope(rows, scoped).filter((row) => positive(row.short_qty)));
    const unordered = canReceive && env.get("/api/unordered-receipts?open_only=true")
      .then((rows) => rows.filter((row) => atLocation(env, row.location)));
    const [open, dated, checkRows, heads, stockShorts, unorderedRows] = await Promise.all([
      waiting, due, checks, requests, shortages, unordered,
    ].map(collect));
    const dueRows = dated.data || [];
    const openRows = open.data || [];
    const names = byKey(openRows, poKey);
    const dueKeys = new Set(dueRows.map(poKey));
    const goods = [
      ...dueRows.map((row) => ({
        record: poKey(row), item: names.get(poKey(row))?.item || row.item, badge: row.overdue ? "Overdue receipt" : "Due today",
        tone: row.overdue ? "danger" : "warning", overdue: row.overdue,
        reason: qty(row.remaining, row.uom) + " remaining", owner: names.get(poKey(row))?.supplier || row.supplier,
        due: row.due_on, target: inbound({ ...scope, id: row.po_no, line: row.line_no }), action: "Open receiving",
      })),
      ...openRows.filter((row) => !dueKeys.has(poKey(row))).map((row) => ({
        record: poKey(row), item: row.item, badge: "Inbound goods", tone: "info", due: row.date,
        reason: join(qty(row.ordered, row.uom) + " ordered", qty(row.received, row.uom) + " received"),
        owner: row.supplier, target: inbound({ ...scope, id: row.po_no, line: row.line_no }), action: "Open receiving",
      })),
    ];
    const receiving = { label: "Inbound goods", rows: goods, error: dated.error || open.error,
      target: dueRows.length ? inbound({ ...scope, dueThrough: env.today }) : inboundTarget };
    const confirm = queue("Stock checks", checksTarget, checkRows, (row) => ({
      record: row.no, item: row.lines.length > 1 ? plural(row.lines.length, "item line") : row.lines[0]?.item_name,
      badge: "Check proposed", tone: "info", reason: join(row.location_name, "Confirm stock coverage"),
      owner: "Stores", since: row.created_at,
      target: materials("store-check", { id: row.no, ...scope }), action: "Open check",
    }));
    const unorderedWork = queue("Unordered receipts", unorderedTarget, unorderedRows, (row) => ({
      record: row.id, item: row.item, badge: words(row.status), tone: row.status === "rejected" ? "warning" : "info",
      reason: join("Received without a PO", row.qty != null && qty(row.qty, row.uom), row.supplier, row.location),
      owner: { pending: "Purchase manager", approved: "Buyer" }[row.status] || "Stores", since: row.received_on,
      target: move(unorderedTarget, { search: row.id }), action: "Open receipt",
    }));
    const shortageList = queue("Confirmed stock shortages", shortageTarget, stockShorts, (row) => ({
      record: row.order_no || row.mr_no, item: row.item_name, badge: "Shortage", tone: "warning", due: row.need_by,
      reason: qty(row.short_qty, row.uom) + " confirmed short", owner: row.request_no,
      target: materials("shortages", { ...scope, search: row.mr_no, item: row.item_code }), action: "Review shortage",
    }));
    const requestRows = (heads.data || []).filter((head) => head.status === "open")
      .flatMap((head) => head.lines.filter((line) => line.status === "open")
        .map((line) => ({ ...line, need: head.no, order: head.order_no, date: line.need_by || head.need_by })))
      .sort((a, b) => byDate(a.date, b.date) || byId(a.need, b.need) || byId(a.line_no, b.line_no));
    const materialList = queue("Open material requests", requestsTarget, { ...heads, data: requestRows }, (row) => ({
      record: row.order || row.need, item: row.item_name, badge: "Open", tone: "info", due: row.date,
      reason: join(qty(row.need_qty, row.uom) + " required", qty(row.reserved_qty, row.uom) + " reserved", qty(row.issued_qty, row.uom) + " issued"),
      owner: "Stores", target: materials("material-requests", { ...scope, tab: "open", search: row.need }), action: "Open material request",
    }));
    const dates = canReceive && !open.error ? dayBuckets(env, openRows, (filters) => move(inboundTarget, filters)) : [];
    const followUp = [
      canCheck && ["Stock checks", confirm, env.drill("work", { opsFilter: "checks" })],
      canReceive && ["Unordered receipts", unorderedWork, env.drill("work", { opsFilter: "unordered" })],
      canStock && ["Open material lines", materialList, env.drill("materials")],
      canShortages && ["Confirmed shortages", shortageList, env.drill("shortages")],
    ].filter(Boolean);
    return {
      locationLabel: "Plant / store", scope: join("Receiving and stock", env.location || "All locations", onDate(env.today)),
      tiles: [
        canReceive && figure("overdue", "Overdue goods lines", countOf(dated, (rows) => rows.filter((row) => row.overdue).length),
          inbound({ ...scope, dueBefore: env.today }), dateBasis),
        canReceive && figure("due", "Goods lines due today", countOf(dated, (rows) => rows.filter((row) => row.due_on === env.today).length),
          inbound({ ...scope, dueOn: env.today }), dateBasis),
        canCheck && figure("checks-kpi", "Pending stock checks", countOf(checkRows), checksTarget, "Proposed checks at the selected stores."),
        canReceive && figure("unordered", "Open unordered receipts", countOf(unorderedRows), unorderedTarget, "Open goods receipts raised without a PO."),
      ],
      queues: { receiving: canReceive && receiving, checks: canCheck && confirm, unordered: canReceive && unorderedWork },
      drills: { materials: materialList, shortages: shortageList },
      charts: [
        graph("workload", "Expected receiving workload", "Open goods PO lines", dates,
          dates[0]?.size ? plural(dates[0].size, "open line") + " overdue. " + dateBasis : dateBasis,
          { orientation: "column", error: open.error }),
        graph("store-work", "Stores work by queue", "Queue entries",
          followUp.flatMap(([label, work, target]) => work.error ? [] : [point(label, work.rows.length, target)]),
          "Proposed checks need confirmation before stock is set aside.", { error: followUp.find(([, work]) => work.error)?.[1].error }),
      ],
      lists: [
        canShortages && { ...shortageList, key: "shortages", description: "Quantities from the latest confirmed check.", empty: "No confirmed stock shortages" },
        canStock && { ...materialList, key: "materials", description: "Current request, reservation and issue balances.", empty: "No open material request lines" },
      ].filter(Boolean),
    };
  }

  const inspections = (params) => action("quality-inspection/pending", params);
  const holds = (params) => action("quality-holds/holds", params);

  async function inspectionQueue(env) {
    const all = await env.get("/api/receipts");
    const pending = all.filter((row) => row.status === "posted" && row.inspection === "pending" && atLocation(env, row.location));
    const details = [];
    for (let index = 0; index < pending.length; index += 8) {
      const records = await Promise.all(pending.slice(index, index + 8)
        .map((row) => env.get("/api/receipts/" + encodeURIComponent(row.id))));
      details.push(...records.filter((row) => row.can_inspect && atLocation(env, row.location)));
    }
    return details;
  }

  async function inspectionAges(env, pending) {
    const [details, cases] = await Promise.all([pending, tryRead(env.get("/api/exceptions?kind=inspection"))]);
    const byReceipt = byKey(cases?.rows || [], (row) => row.ref);
    const working = details.length > 0 && details.every((row) => Number.isInteger(byReceipt.get(row.id)?.age_days));
    const days = working ? "Working days" : "Calendar days";
    const rows = details.map((row) => {
      const task = byReceipt.get(row.id);
      return {
        ...row, age: working ? task.age_days : calendarAge(env.today, businessDay(row.received_at)),
        owner: task?.case?.assignee_name || task?.owner || "Quality",
      };
    }).sort((a, b) => (b.age ?? -1) - (a.age ?? -1) || byDate(a.received_at, b.received_at) || byId(a.id, b.id));
    return { rows, days, caption: days + " since receipt, from the latest 500 receipts." };
  }

  function holdReasons(rows, target) {
    const counts = new Map();
    for (const row of rows) {
      const reason = row.reason?.trim() || "Unclassified";
      counts.set(reason, (counts.get(reason) || 0) + 1);
    }
    const sorted = [...counts].sort((a, b) => b[1] - a[1] || byId(a[0], b[0]));
    const items = sorted.slice(0, 5).map(([label, count]) => ({
      label, count,
      target: action(target.route, { ...target.params, reason: label }),
    }));
    const other = sorted.slice(5);
    if (other.length) items.push({
      label: "Other reasons", count: other.reduce((count, [, n]) => count + n, 0),
      target: action(target.route, { ...target.params, reasons: JSON.stringify(other.map(([label]) => label)) }),
    });
    return items;
  }

  function certificateState(line, byLot) {
    if (!line.lot_id) return "No lot recorded";
    const lot = byLot.get(line.lot_id);
    if (lot?.certificate_verified_at) return "Verified";
    if (lot?.certificate_no || lot?.certificate_document_id) return "Awaiting verification";
    return lot ? "No certificate recorded" : "Batch recorded";
  }


  async function qualityDashboard(env) {
    const canInspect = env.can("grn.inspect");
    const canReview = env.can("stock.view", "replenishment.run", "audit.view");
    const scope = scopeParams(env);
    const inspectionTarget = inspections({ ...scope, eligibility: "mine" });
    const holdTarget = holds(scope);
    const olderTarget = move(inspectionTarget, { minAge: 8 });
    const pending = canInspect && inspectionQueue(env);
    const aged = canInspect && inspectionAges(env, pending);
    const held = canReview && env.get(read("/api/inventory/holds", scope)).then(({ holds: rows }) =>
      rows.filter((row) => atLocation(env, row.location_code) && positive(row.left_qty)));
    const [pendingRows, ages, holdRows, stock] = await Promise.all([
      collect(pending), collect(aged), collect(held), canReview ? tryRead(env.get(read("/api/inventory", scope))) : null,
    ]);
    const { rows = [], days = "Calendar days", caption = "" } = ages.data || {};
    const batches = canReview && rows.slice(0, 5).some((row) => row.lines.some((line) => line.lot_id))
      ? await tryRead(env.get(read("/api/inventory/batches", scope))) : null;
    const byLot = byKey(batches?.batches || [], (lot) => lot.lot_id);
    const inspectionRows = queue("Inspections", inspectionTarget, { ...ages, data: rows }, (row) => {
      const lines = row.lines.filter((line) => line.accepted == null);
      const first = lines[0];
      const certificates = [...new Set(lines.map((line) => certificateState(line, byLot)))];
      return {
        record: row.id, item: lines.length > 1 ? plural(lines.length, "inspection line") : join(first?.name, first?.batch_no) || row.po_no,
        badge: "Inspection pending", tone: row.age >= 8 ? "warning" : "info",
        reason: certificates.join(", ") || "Receipt pending", owner: row.owner, age: row.age,
        ageUnit: days === "Working days" ? "working day" : "day",
        target: inspections({ id: row.id, ...scope }), action: "Open inspection",
      };
    });
    const stockKey = (row) => JSON.stringify([row.location_code, row.item_code]);
    const units = byKey(stock?.lines || [], stockKey);
    const holdList = queue("Stock holds", holdTarget, holdRows, (row) => ({
      record: "HOLD-" + row.id, item: join(row.item_name, row.reference), badge: words(row.quality), quality: row.quality,
      tone: row.quality === "blocked" ? "danger" : "info",
      reason: join(qty(row.left_qty, units.get(stockKey(row))?.uom) + " held", row.reason?.trim() || "Unclassified"),
      owner: row.held_by || words(row.source), since: row.held_at,
      target: holds({ hold: row.id, ...scope }), action: "Open hold",
    }));
    const blocked = { ...holdList, label: "Blocked stock holds", rows: holdList.rows.filter((row) => row.quality === "blocked") };
    const older = rows.filter((row) => row.age >= 8).length;
    const limit = env.period;
    const agePoints = canInspect && !ages.error ? [[0, 2], [3, limit], [limit + 1, limit * 2], [limit * 2 + 1, null]].map(([min, max]) =>
      point(`${max == null ? min + "+" : min + "–" + max} ${days.toLowerCase()}`,
        rows.filter((row) => row.age != null && row.age >= min && (max == null || row.age <= max)).length,
        move(inspectionTarget, { minAge: min, maxAge: max }))) : [];
    if (rows.some((row) => row.age == null)) agePoints.push(point("Undated", rows.filter((row) => row.age == null).length, inspectionTarget));
    const reasons = holdRows.data ? holdReasons(holdRows.data, holdTarget) : [];
    const holdPoints = reasons.map((entry) => point(entry.label, entry.count, entry.target));
    if (canReview && !holdRows.error && !holdPoints.length) holdPoints.push(point("Active holds", 0, holdTarget));
    return {
      locationLabel: "Inspection location", scope: join("Inspection and quarantine", env.location || "All locations", onDate(env.today)),
      tiles: [
        canInspect && figure("pending", "Pending inspections", countOf(pendingRows), inspectionTarget,
          "Eligible posted receipts awaiting inspection in the latest 500 receipts."),
        canInspect && figure("older", "Inspections waiting 8+ days", ages.error ? null : older, olderTarget, caption),
        canReview && figure("active", "Active holds", countOf(holdRows), holdTarget, "Open holds with a positive remaining quantity."),
        canReview && figure("blocked", "Blocked stock holds", holdRows.error ? null : blocked.rows.length, env.drill("blocked"),
          "Active holds recorded as blocked."),
      ],
      queues: { inspections: canInspect && inspectionRows, holds: canReview && holdList },
      drills: { blocked },
      charts: [
        graph("inspection-age", "Time waiting for inspection", "Receipts", agePoints,
          older ? join(plural(older, "receipt") + " waiting 8 days or more.", caption) : caption || "Counts receipts by time since arrival.",
          { error: ages.error, empty: "No inspections in scope." }),
        graph("hold-reasons", "Open holds by reason", "Active holds", holdPoints,
          reasons.length ? `${reasons[0].label} accounts for ${plural(reasons[0].count, "hold")}.` : "Counts active holds by their recorded reason.",
          { error: holdRows.error, empty: "No stock holds in scope." }),
      ],
      lists: [],
    };
  }

  for (const [role, title, build] of [
    ["requester", "Requester Dashboard", requesterDashboard],
    ["planner", "Planning Dashboard", planningDashboard],
    ["storekeeper", "Stores Dashboard", storeDashboard],
    ["quality", "Quality Dashboard", qualityDashboard],
  ]) {
    RoleDashboards.register(role, { title, render: (host, ctx) => renderRole(host, ctx, title, build) });
  }
})();
