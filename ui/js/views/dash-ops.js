(() => {
  const dayMissing = "9999-12-31";
  const byId = (a, b) => String(a ?? "").localeCompare(String(b ?? ""), "en", { numeric: true });
  const byDate = (a, b) => (a || dayMissing).localeCompare(b || dayMissing);
  const words = (text) => String(text || "").replace(/_/g, " ").replace(/^./, (first) => first.toUpperCase());
  const join = (...parts) => parts.filter(Boolean).join(" · ");
  const dash = "—";
  const esc = (value) => escapeHtml(value ?? dash);
  const positive = (value) => /^(?=.*[1-9])\d+(?:\.\d+)?$/.test(formatQty(value));
  const qty = (value, unit) => value == null ? dash : [formatQty(value, unit), UI.unit(unit)].filter(Boolean).join(" ");
  const action = (route, params = {}) => ({ route, params });
  const read = (path, params = {}) => {
    const query = new URLSearchParams(Object.entries(params).filter(([, value]) => value != null && value !== ""));
    return path + (query.size ? "?" + query : "");
  };
  const byKey = (rows, key) => new Map(rows.map((row) => [key(row), row]));
  const poKey = (row) => `${row.po_no}/${row.line_no}`;
  const time = new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
  const shortDate = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short" });
  const istDay = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" });
  const inIst = (value) => `${time.format(new Date(value))} IST`;
  const onDate = (value) => DashKit.date(value);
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
  const figure = (key, label, value, target, tone, sub) => ({ key, label, value, target, tone, sub });
  const queue = (label, target, result, map) => ({ label, target, rows: (result.data || []).map(map), error: result.error });
  const graph = (key, title, axis, points, options) => ({ key, title, axis, points, ...options });
  const point = (label, size, target, options) => ({ label, size, target, ...options });

  function dayBuckets(env, rows, targetFor) {
    const days = Array.from({ length: env.period }, (_, index) => fromDay(env.today, index));
    const last = days.at(-1);
    const group = (label, test, filters, options) => point(label, rows.filter(({ date }) => test(date)).length,
      targetFor(filters, test, options?.fullLabel || label), options);
    return [
      group("Overdue", (date) => date && date < env.today, { dueBefore: env.today }, { tone: "danger" }),
      ...days.map((date) => group(shortDate.format(new Date(date)), (value) => value === date,
        { dueOn: date }, { fullLabel: onDate(date) })),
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
    return { ...row, today: env.today, overdue, waited,
      urgency: overdue ? 0 : soon ? 1 : row.tone === "danger" || row.tone === "warning" ? 2 : 3,
      time: row.time || age,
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

  function header(env, title, view, href) {
    const actions = (view.actions || []).map(([label, target], index) =>
      `<a class="btn${index ? "" : " btn-primary"}" href="${esc(href(target))}">${esc(label)}</a>`);
    return `<header class="dash-header page-header">${Dashboard.heading(env.ctx.me, env.today, title, null, env.location)}
      ${view.freshness ? UI.statusChip(view.freshness, "info") : ""}
      ${UI.pageActions(actions[0], actions.slice(1))}</header>`;
  }

  function dashboardFilters(env, view) {
    const jobs = typeof WorkViews !== "undefined" ? WorkViews.keys() : [];
    const select = (label, name, options, value) => UI.filterSelect({ label, name, options, value, places: name === "ops-location" });
    const locations = view.locationLabel && env.locations.length > 1 ? select(view.locationLabel, "ops-location",
      [["", "All locations"], ...env.locations.map((key) => [key, key])], env.location) : "";
    const roles = jobs.length > 1 ? select("Work view", "ops-work", jobs.map((key) => [key, WorkViews.label(key)]), env.ctx.role) : "";
    const runs = view.runChoices?.length ? select("Run", "ops-run", view.runChoices, env.run) : "";
    const quality = env.ctx.role === "quality";
    const dates = select(quality ? "Age bands" : "Date range", "ops-period",
      quality ? [[7, "7-day bands"], [14, "14-day bands"]] : [[3, "Next 3 days"], [7, "Next 7 days"]], env.period);
    return Dashboard.filters(locations + roles + runs + dates, "data-ops-filters");
  }

  function slot(key, span, markup, chart = false) {
    // Keep non-status marks on the cool colours shared by the three palettes.
    const colours = chart ? ";--dash-chart-2:var(--dash-chart-4);--dash-chart-3:var(--dash-chart-5)" : "";
    return `<div class="dash-slot" data-dash-span="${span}" data-ops-block="${key}" style="--dash-span:${span}${colours}">${markup}</div>`;
  }

  function chartCard(chart, href, secondary = false) {
    const points = chart.points.map((entry) => ({ ...entry, href: href(entry.target) }));
    if (chart.key === "supplier-rejections") return DashKit.section({ title: chart.title, info: chart.info,
      body: chart.error ? UI.recordEmpty("Rejection rates could not load.") : Charts.hbar({ title: chart.title,
        max: 100, points: points.map((entry) => ({ label: entry.label, value: entry.size, tone: "danger" })),
        format: (value) => value + "%" }) });
    if (points.some((entry) => entry.size > 0)) {
      if (chart.key === "hold-reasons") {
        const max = Math.max(...points.map((entry) => entry.size));
        return DashKit.section({ title: chart.title, secondary, body: Dashboard.bars(points.map((entry) => ({
          ...entry, value: entry.size, fill: entry.size * 100 / max, tone: "primary",
        }))) });
      }
      return DashKit.chart({ ...chart, points, secondary });
    }
    const groups = points.filter((entry) => entry.href);
    const links = groups.map((entry) => {
      const label = entry.fullLabel || entry.label;
      return `<a class="dash-text-link" href="${esc(entry.href)}" aria-label="${esc(label)}, 0">${esc(label)}</a>`;
    }).join("");
    return DashKit.section({ title: chart.title, info: chart.info, secondary,
      body: DashKit.workList({ rows: [], empty: chart.empty || "No records", error: chart.error })
        + (links ? `<details class="ops-chart-groups"><summary>View groups</summary><div>${links}</div></details>` : "") });
  }

  function mountRowStyles() {
    if (document.getElementById("ops-dashboard-rows")) return;
    const style = document.createElement("style");
    style.id = "ops-dashboard-rows";
    style.textContent = `
      .ops-dashboard .dash-section-label { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; min-width: 0; }
      .ops-dashboard .dash-info { display: inline-flex; color: var(--dash-muted); padding: 4px; }
      .ops-dashboard .dash-info svg { width: 16px; height: 16px; }
      .ops-dashboard .dash-mark[style*="--dash-proportion:0%;"] .dash-mark-value { visibility: hidden; }
      .ops-dashboard .dash-zero-value { display: none; }
      .ops-dashboard .dash-column-label { overflow-wrap: anywhere; }
      .ops-dashboard .ops-chart-groups { margin: 0 20px 12px; color: var(--dash-muted); font-size: .8125rem; }
      .ops-dashboard .ops-chart-groups summary { width: fit-content; cursor: pointer; }
      .ops-dashboard .ops-chart-groups div { display: flex; flex-wrap: wrap; gap: 0 16px; }
      .ops-dashboard .ops-tracker { display: flex; flex-wrap: wrap; gap: var(--space-1) var(--space-2);
        margin-block-start: var(--space-2); color: var(--dash-muted); font-size: .75rem; font-weight: 500; }
      .ops-dashboard .ops-tracker > span { display: inline-flex; gap: 4px; align-items: center; white-space: nowrap; }
      .ops-dashboard .ops-tracker > span::before { content: ""; width: 8px; height: 8px; border-radius: 50%; background: var(--color-border); }
      .ops-dashboard .ops-tracker .is-done { color: var(--color-success-text); }
      .ops-dashboard .ops-tracker .is-done::before { background: var(--color-success); }
      .ops-dashboard .ops-tracker [aria-current] { color: var(--color-warning-text); }
      .ops-dashboard .ops-tracker [aria-current]::before { background: transparent; border: 2px solid var(--color-warning); }
      .ops-dashboard [data-ops-block="hold-reasons"] .dashboard-bar-label > :first-child {
        min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
      }
      .ops-dashboard .dash-row-progress .ops-tracker { flex-wrap: nowrap; margin: 0; }
      .ops-dashboard .dash-row-progress .dashboard-coverage { display: flex; align-items: center; gap: var(--space-2); margin: 0; }
      .ops-dashboard .dash-row-progress .dashboard-coverage-track { flex: 0 0 6rem; }
      .ops-dashboard .dash-row-progress .dashboard-coverage small { margin: 0; }
      @container (max-width: 560px) {
        .ops-dashboard .ops-chart-groups { margin-inline: 12px; }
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
    let revision = 0;
    function get(path) {
      if (!readCache.has(path)) readCache.set(path, Promise.resolve().then(() => ctx.api.getJSON(path)));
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
    let filter = params.opsFilter || restore?.filter;
    const drill = (key, extra = {}) => action("dashboard", {
      opsQueue: key || undefined, opsFilter: filter, opsPeriod: env.period, opsLocation: env.location,
      opsRun: env.run || undefined, ...extra,
    });

    function workPreview(work, href) {
      if (env.ctx.role === "quality" && !work.rows.length && !work.error) {
        return UI.emptyState({ title: work.empty || "No inspections or stock holds", icon: "ti-clipboard-check" });
      }
      return DashKit.workList({ ...work, rows: work.rows.map((row) => ({ ...datedRow(env, row), href: href(row.target) })), preview: true, showReason: true,
        viewAllHref: href(drill("work")), empty: work.empty || "No work to show" });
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
      if (view.allRequests) {
        queues.all = { ...view.allRequests, label: "All", rows: view.allRequests.rows.map((row) => datedRow(env, row)) };
      }
      const defaultFilter = ctx.role === "storekeeper"
        ? Object.keys(queues).find((key) => queues[key].rows.length) : view.initialFilter;
      if (!Object.hasOwn(queues, filter) || (!params.opsFilter && ctx.role === "storekeeper" && !queues[filter].rows.length)) {
        filter = defaultFilter || "all";
      }
      const rows = (records) => records.map((row) => ({ ...row, href: href(row.target) }));
      const tiles = view.tiles.filter(Boolean);
      const history = observedTiles(env, tiles);
      const filterMenu = dashboardFilters(env, view);
      let content;
      if (params.opsQueue) {
        const work = params.opsQueue === "work" ? queues[filter] : view.drills?.[params.opsQueue];
        const controls = work?.target ? `<a class="dash-button" href="${esc(href(work.target))}">Open register</a>` : "";
        content = slot("drill", 12, DashKit.section({ title: work?.label || "Needs you now",
          controls: `${controls} <a class="dash-text-link" href="${esc(href(drill("")))}">Back to dashboard</a>${filterMenu}`,
          body: DashKit.workList({ rows: rows((work?.rows || []).map((row) => datedRow(env, row))), error: work?.error, showReason: params.opsQueue === "work",
            empty: "No records" }) }));
      } else {
        const renderTile = env.ctx.role === "requester" ? DashKit.figure : DashKit.tile;
        content = slot("figures", 12, DashKit.figures(tiles.map((tile) => renderTile({ ...tile, ...history[tile.key],
          href: href(tile.target), status: tile.value == null ? "Unable to load" : tile.status }))));
        const filters = Object.entries(queues).map(([key, group]) => ({
          key, label: group.label, count: group.rows.length, active: filter === key,
        }));
        const work = DashKit.section({ title: "Needs you now", info: view.workTitle, emphasis: true,
          controls: DashKit.filters({ label: "Filter work", items: filters }) + filterMenu,
          body: `<div data-ops-work aria-live="polite">${workPreview(queues[filter], href)}</div>` });
        const listCard = (list, limit = 5, secondary = false) => DashKit.section({
          title: list.label, secondary,
          controls: list.alternate ? `<a class="dash-text-link" href="${esc(href(list.alternate))}">Open MRP runs</a>` : "",
          body: DashKit.workList({ ...list, rows: rows(list.rows.map((row) => datedRow(env, row))),
            viewAllHref: href(list.target), limit }),
        });
        const featured = (view.featured || []).filter(Boolean);
        content += slot("work", 12, `<div class="suite-buyer-columns">
          <div class="dashboard-stack">${env.ctx.role === "requester" ? work : ""}${featured.map((list) => listCard(list, 6)).join("")}
            ${view.shortageCards || ""}${env.ctx.role === "requester" ? "" : work}</div>
          <div class="suite-buyer-side">${env.ctx.role === "storekeeper" ? "<div data-dashboard-restock></div>" : ""}
            <div data-dashboard-recommendations></div>${(view.side || []).filter(Boolean).map((list) => listCard(list, 4, true)).join("")}
            ${view.sideChart ? slot(view.sideChart.key, 12, chartCard(view.sideChart, href, true), true) : ""}</div></div>`);
        const chartSpan = view.charts.every((chart) => chart.points.some((entry) => entry.size > 0)) ? 6 : 12;
        const charts = view.charts.map((chart) => slot(chart.key, chartSpan, chartCard(chart, href, true), true)).join("");
        const relatedLists = view.lists.map((list) => slot(list.key, 12, listCard(list, 5, true))).join("");
        content += DashKit.related(charts + relatedLists);
      }
      const outlets = ["[data-dashboard-recommendations]", "[data-dashboard-restock]"];
      const mounted = outlets.map((selector) => [selector, root.querySelector(selector)]);
      root.innerHTML = header(env, title, view, href) + `<div class="dash-grid">${content}</div>`;
      for (const [selector, panel] of mounted) if (panel) root.querySelector(selector)?.replaceWith(panel);
      ctx.mountInsights?.();
      UI.bindFilterChips(root, (key) => {
        if (!Object.hasOwn(queues, key)) return;
        filter = key;
        Router.rememberFilters({ opsFilter: filter });
        root.querySelector("[data-ops-work]").innerHTML = workPreview(queues[filter], href);
      });
      root.onclick = (event) => {
        if (!window.getSelection()?.toString() && DashKit.preview(event, root, { onReceipt: async () => {
          readCache.clear();
          try { await paint(); }
          catch { UI.toast("Receipt posted. Reload to refresh your work.", "info"); }
        } })) return;
        const anchor = event.target.closest('a[href^="#/"]');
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
      const controls = root.querySelector("[data-ops-filters]");
      UI.bindFilters(controls, {
        panel: root.querySelector(".dash-grid"),
        onChange: (_, { field: control }) => {
          const { name: id, value } = control;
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
          Router.rememberFilters({ opsLocation: env.location, opsRun: env.run || null, opsPeriod: env.period });
          return paint(id);
        },
      });
      if (focusId) {
        controls.closest("details").open = true;
        controls.elements.namedItem(focusId)?.focus();
      }
    }
    await paint();
    if (restore?.scroll && root.isConnected && !params.opsQueue) window.scrollTo(0, restore.scroll);
  }

  const requisitions = (params) => action("requisitions", { tab: "all", mine: "1", ...params });
  const services = (params) => action("services", { tab: "todo", ...params });

  function requestProgress(row) {
    const stage = RequisitionsView.stageOf(row);
    const current = row.status === "draft" ? 0 : row.delivered ? 4 : { request: 0, approval: 1, sourcing: 2, quotation: 2, order: 2 }[stage];
    const terminal = ["cancelled", "rejected", "returned", "closed"].includes(row.status);
    const buying = stage === "order" ? "Ordered" : stage === "quotation" ? "Quotes" : "Buying";
    return `<div class="ops-tracker" role="group" aria-label="Request progress">${[row.status === "draft" ? "Draft" : "Sent", "Approval", buying, "Delivered"].map((label, index) => {
      const done = index < current;
      const active = index === current && !terminal;
      return `<span class="${done ? "is-done" : ""}"${active ? ' aria-current="step"' : ""}>${label}
        ${done ? '<span class="sr-only">complete</span>' : ""}</span>`;
    }).join("")}</div>`;
  }

  async function requesterDashboard(env) {
    const canRead = env.can("request.view_own", "request.view", "request.create", "request.submit", "request.approve");
    const toFinish = requisitions({ status: "draft,returned" });
    const inProgress = requisitions({ status: "pending,approved" });
    const [mine, serviceRows] = await Promise.all([
      canRead ? collect(env.get("/api/requisitions").then((rows) => (rows ?? []).filter((row) => row.mine))) : { data: [] },
      collect(env.get("/api/services/to-confirm").then((data) => (data?.lines ?? []).filter((line) => positive(line.left)))),
    ]);
    const own = mine.data || [];
    const counts = (status) => countOf(mine, (rows) => rows.filter((row) => row.status === status).length);
    const drafts = own.filter((row) => ["draft", "returned"].includes(row.status))
      .sort((a, b) => Number(b.status === "returned") - Number(a.status === "returned"));
    const request = (row) => tryRead(env.get("/api/requisitions/" + encodeURIComponent(row.id)));
    const ordered = own.filter((row) => row.stage === "order" || row.status === "closed").slice(0, 8);
    const [details, fulfilled] = await Promise.all([
      Promise.all(drafts.slice(0, 5).map(request)),
      Promise.all(ordered.map(async (row) => {
        const doc = await request(row);
        const orders = doc?.related_documents?.filter((entry) => entry.kind === "po" && entry.status !== "cancelled") || [];
        const waiting = doc?.lines?.some((line) => ["open", "part_ordered"].includes(line.status));
        return orders.length && !waiting && orders.every((order) => order.status === "received") ? row.id : "";
      })),
    ]);
    const delivered = new Set(fulfilled.filter(Boolean));
    const finish = queue("Requests to finish", toFinish, { ...mine, data: drafts }, (row, index) => {
      const doc = details[index];
      const reason = row.status === "returned" && doc?.approval?.steps?.find((step) => step.status === "returned")?.comment;
      return {
        record: row.id, item: row.title, status: row.status, badge: words(row.status), tone: row.status === "returned" ? "danger" : "info",
        amount: row.amount, progress: requestProgress(row),
        reason: reason || (row.status === "returned" ? "Revise and resubmit the request" : "Finish and submit the draft"),
        owner: row.owner_name || row.requested_by || "Requester", due: doc?.need_by, dueLabel: "Need by",
        target: action("requisitions", { id: row.id }), action: row.needs_me || doc?.approval?.can_submit ? "Submit" : "Open request",
      };
    });
    const confirmations = queue("Service confirmations", services(), serviceRows, (row) => ({
      record: poKey(row), item: row.name, badge: "Service to confirm", tone: "danger", amount: row.amount,
      reason: join(qty(row.left, row.uom) + " left to confirm", row.supplier), owner: "Requester",
      counterparty: row.supplier, due: row.need_by, dueLabel: "Need by",
      target: services({ po: row.po_no, line: row.line_no }), action: "Confirm service",
    }));
    const tracked = queue("My requests", requisitions(), { ...mine, data: own }, (row) => ({
      record: row.id, item: row.title, status: row.status, amount: row.amount,
      badge: !delivered.has(row.id) && ["cancelled", "rejected", "returned", "closed"].includes(row.status) ? words(row.status) : "",
      tone: row.status === "pending" ? "warning" : row.status === "approved" ? "success" : "neutral",
      reason: DashKit.person(row.waiting_for) ? "With " + DashKit.person(row.waiting_for) : "",
      progress: requestProgress({ ...row, delivered: delivered.has(row.id) }),
      owner: DashKit.person(row.waiting_for) || (row.status === "pending" ? "Approver" : "Purchasing"),
      age: row.waiting_working_days, ageUnit: "working day",
      time: row.waiting_working_days === 0 ? businessDay(row.submitted_at) === env.today ? "Today" : "Less than 1 working day" : "",
      target: action("requisitions", { id: row.id }), action: "Track purchase",
    }));
    const progress = { ...tracked, target: inProgress, rows: tracked.rows.filter((row) => ["pending", "approved"].includes(row.status)) };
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
      actions: [
        env.can("request.create") && ["New request", action("requisitions", { id: "new" })],
        canRead && ["Request history", requisitions()],
      ].filter(Boolean),
      workTitle: "My requests",
      allRequests: canRead && { ...tracked, rows: [...finish.rows, ...tracked.rows.filter((row) =>
        !["draft", "returned"].includes(row.status)), ...confirmations.rows] },
      tiles: [
        canRead && figure("waiting", "Waiting for approval", counts("pending"), requisitions({ status: "pending" }), "amber"),
        canRead && figure("progress", "Approved requests", counts("approved"), requisitions({ status: "approved" }), "blue"),
        canRead && figure("drafts", "Draft requests", counts("draft"), requisitions({ status: "draft" }), "teal"),
        figure("pending-service", "Services to confirm", countOf(serviceRows), services(), "red", "Confirm services you received"),
      ],
      queues: {
        open: canRead && { ...tracked, label: "Open", rows: [...finish.rows, ...progress.rows, ...confirmations.rows] },
        pending: canRead && { ...statusDrills.pending, label: "Waiting for approval" },
        approved: canRead && { ...statusDrills.approved, label: "Approved" },
        services: confirmations,
      },
      initialFilter: "open",
      drills: { ...statusDrills, ...serviceDrills },
      charts: [
        graph("request-states", "My Requisitions by Status", "Requests", canRead && !mine.error
          ? states.map(([key, label]) => point(label, counts(key), env.drill(key))) : [],
          { error: mine.error, empty: "No open requisitions" }),
        graph("service-dates", "Service Due Dates", "Service PO lines", duePoints,
          { orientation: "column", error: serviceRows.error, empty: "No services to confirm" }),
      ],
      lists: canRead ? [{ ...progress, key: "tracking", empty: "No purchases in progress" }] : [],
    };
  }

  const planning = (tab, params) => action("material-planning/" + tab, params);
  const readinessPath = "/api/demand/plan-readiness";
  const productionRisks = (rows) => rows.filter((row) => row.kind === "production_order" && row.short > 0);
  const productionRiskFilter = { filter: "short", kind: "production" };
  const mrpPath = (run) => "/api/mrp/runs/" + encodeURIComponent(run.no);
  const needsMrpReview = (run) => run.status === "done" && !run.released_at && run.release_guard?.status === "held";
  const mrpReview = (run) => `Review ${run.no} before release: ${run.release_guard.reason.replace(/^Held for Operations: /, "")}`;
  const planStage = (row, key) => row.stages.find((stage) => stage.key === key);
  const planRisk = (row) => row.state === "waiting" || row.state === "blocked";
  const planReady = (row) => planStage(row, "check")?.state === "waiting" || !planStage(row, "mrp")?.no;
  const planSort = (a, b) => byDate(a.date, b.date) || byId(a.id, b.id);
  const lowStock = (row) => ["stockout", "all_reserved", "below_safety", "reorder"].includes(row.status);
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

  function planCoverage(components = [], state) {
    if (state === "done") return Dashboard.coverage([{ count: 1, tone: "success" }], 1);
    if (!components.length) return Dashboard.coverage([{
      count: 1, tone: { blocked: "danger", waiting: "warning" }[state] || "info",
    }], 1);
    const coveredStages = new Set(["Issued", "Ready to issue", "Received", "Covered by stock or supply"]);
    const covered = components.filter((row) => coveredStages.has(row.stage)).length;
    const short = components.filter((row) => row.state === "blocked" || row.stage === "Shortage").length;
    const underway = components.filter((row) => !coveredStages.has(row.stage) && row.state !== "blocked" &&
      row.stage !== "Shortage" && row.state === "waiting").length;
    const sourced = components.length - covered - short - underway;
    return Dashboard.coverage([
      { count: covered, tone: "success", text: covered ? `${covered} covered` : "" },
      { count: sourced, tone: "info", text: sourced ? `${sourced} in buying` : "" },
      { count: underway, tone: "warning", text: underway ? `${underway} in progress` : "" },
      { count: short, tone: "danger", text: short ? `${short} short` : "" },
    ], components.length);
  }

  function productName(row = {}, order = {}) {
    const code = row.item_code || order.product_code || row.product_code;
    const masterName = row.item_name || order.product_name || row.product_name;
    return masterName && masterName !== code ? masterName :
      row.product_description?.trim() || order.product_description?.trim() || code || "";
  }


  async function planningDashboard(env) {
    const scope = scopeParams(env);
    const planTarget = planning("plan-tracker", scope);
    const canImport = env.can("demand.import");
    const [selected, imported, inventory, imports, master, production] = await Promise.all([
      collect(selectRuns(env)),
      collect(env.get("/api/trace/plan").then(({ lines }) => lines.filter((row) => atLocation(env, row.location_code)))),
      collect(env.get(read("/api/inventory", scope)).then(({ lines }) => lines.filter((row) => atLocation(env, row.location_code)))),
      canImport ? collect(env.get("/api/demand/imports")) : { data: [] },
      tryRead(env.get("/api/masters/items?size=100")),
      collect(env.get(readinessPath).then(({ rows }) => productionRisks(rows).filter((row) => atLocation(env, row.location_code)))),
    ]);
    const { candidates = [], run } = selected.data || {};
    const positions = byKey(inventory.data || [], (row) => `${row.location_code}/${row.item_code}`);
    const lowPositions = { ...inventory, data: [...positions.values()].filter(lowStock) };
    const runChoices = candidates.map((row) => [row.no, join(row.no, onDate(row.run_at))]);
    const runTarget = planning("runs", { ...scope, id: run?.no });
    const requirements = run ? planning("requirements", { ...scope, id: run.no }) : planTarget;
    const canRelease = env.can("mrp.release");
    const planRows = imported.data || [];
    const preview = planRows.slice(0, 6);
    const planDetails = await Promise.all(preview.map((row) => tryRead(env.get(read("/api/trace/plan", { plan_no: row.plan_no })))));
    const importedOrders = byKey((imports.data || []).flatMap((entry) => entry.orders || []), (row) => row.order_no);
    const itemNames = byKey(master?.items || [], (row) => row.code);
    const plans = planRows.map((row) => ({ ...row, item_name:
      itemNames.get(row.item_code || row.product_code)?.name || productName(row, importedOrders.get(row.plan_no)) }));
    const coverageByPlan = byKey(planDetails.flatMap((detail) => detail?.lines || []), (row) => row.plan_no);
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
      record: row.plan_no, item: row.item_name, badge: "Shortage", tone: "warning", due: row.need_by, dueLabel: "Need by",
        reason: join(shortage.detail, request?.no || request?.detail || "Awaiting requisition"),
        owner: row.waiting_on || row.stage_name, target: planning("plan-tracker", { ...scope, search: row.plan_no }), action: "Trace purchase",
      };
    }) : queue("Low stock", shortageTarget, lowPositions, (row) => ({
      record: row.item_code, item: row.item_name, badge: words(row.status), tone: "warning",
      reason: join(qty(row.on_hand, row.uom) + " on hand", qty(row.on_order, row.uom) + " on order"),
      owner: row.location_name, target: stockLink(scope, row), action: "Open stock",
    }));
    const risks = queue("At risk", requirements, risk, (row) => ({
      record: row.record || row.id, item: row.item, badge: run ? "Requirement at risk" : row.state, tone: "warning",
      reason: join(run && row.state, row.quantity, run && row.need && "Needed " + onDate(row.need)),
      owner: row.owner, due: row.date, target: row.target, action: run ? "Review line" : "Review plan",
    }));
    const ready = queue("Stock check", requirements, release, (row) => ({
      record: row.record || row.id, item: row.item, badge: row.state, tone: "info",
      reason: join(row.plant, row.quantity), owner: row.owner, due: row.date, target: row.target,
      action: run ? "Review release" : "Review plan",
    }));
    const inputRows = [];
    if (!selected.error && run) {
      const inputCounts = join(plural(run.lines.length, "requirement line"), plural(Object.keys(run.bom_versions).length, "BOM version"),
        plural(Object.keys(run.policy_revisions).length, "planning rule version"));
      inputRows.push({ record: run.no, item: run.parameters.location, badge: words(run.status), tone: "info",
        reason: inputCounts, owner: run.by, time: onDate(run.business_date), timeTitle: inIst(run.run_at),
        target: runTarget, action: "Open MRP run" });
    } else if (!selected.error && !imported.error) {
      const latest = plans.map((row) => planStage(row, "erp")?.at).filter(Boolean).sort().at(-1);
      inputRows.push({ record: "Imported production plan", item: plural(plans.length, "open production plan line"),
        reason: latest ? "Latest input " + onDate(latest) : "Open production orders", target: planTarget, action: "Open plan" });
    }
    const datePoints = risk.error ? [] : dayBuckets(env, risk.data, (filters) => move(requirements, filters));
    const reviewRuns = candidates.filter(needsMrpReview);
    const reviews = queue("MRP release", runTarget, { data: reviewRuns }, (row) => ({
      record: row.no, badge: "Held for review", tone: "warning", reason: mrpReview(row), owner: "Operations",
      target: action("mrp", { id: row.no }), action: "Open MRP run",
    }));
    const atRiskTarget = planning("plan-tracker", { ...scope, ...productionRiskFilter });
    const builds = queue("Production orders at risk", atRiskTarget, production, (row) => ({
      record: row.plan_no, badge: "Build at risk", reason: plural(row.short, "short item"), due: row.need_by, tone: "danger",
      target: move(planTarget, { plan: row.plan_no }), action: "Review plan",
    }));
    const queues = { mrp: canRelease && reviewRuns.length > 0 && reviews, builds, risk: risks, ready: canRelease && ready, shortage: shortages };
    const recentImport = (imports.data || []).map((row) => row.imported_at).filter(Boolean).sort().at(-1);
    const runPlace = run?.parameters?.location;
    const datedShortages = (run?.lines || []).filter((line) => line.make_or_buy === "buy" && positive(line.net) && line.need_date)
      .map((line) => ({ ...line, location_code: runPlace, due: line.need_date, item: line.item_name || line.item_code,
        target: planning("requirements", { ...scope, id: run.no, item: line.item_code }) }));
    for (const order of plans) {
      for (const line of coverageByPlan.get(order.plan_no)?.components || []) {
        if (line.stage !== "Shortage" || !line.need_by) continue;
        datedShortages.push({ ...line, location_code: order.location_code, due: line.need_by,
          target: planning("plan-tracker", { ...scope, search: order.plan_no }) });
      }
    }
    const firstByItem = new Map();
    for (const row of datedShortages.sort((a, b) => byDate(a.due, b.due))) {
      const key = `${row.location_code}/${row.item_code}`;
      if (firstByItem.has(key)) continue;
      const stock = positions.get(key);
      firstByItem.set(key, { ...row, on_hand: stock?.on_hand, on_order: stock?.on_order });
    }
    const dated = firstByItem.size > 0;
    const cardRows = dated ? [...firstByItem.values()] : (lowPositions.data || []).map((row) => ({
      ...row, item: row.item_name || row.item_code, target: stockLink(scope, row),
    }));
    const shortageCards = cardRows.length ? UI.card({ title: dated ? "Shortages by need date" : "Low stock",
      body: `<div class="table-wrap"><table class="data-table" style="table-layout:fixed; min-width:${dated ? 30 : 24}rem">
        <thead><tr><th scope="col" style="width:46%">Item</th><th scope="col" class="num">On hand</th>
          <th scope="col" class="num">On order</th>${dated ? '<th scope="col">Need by</th>' : '<th scope="col">Plant</th>'}</tr></thead>
        <tbody>${cardRows.slice(0, 4).map((row) => `<tr><td><a class="suite-cell-text" title="${esc(join(row.item, row.location_code))}"
          href="${esc(read("#/" + row.target.route, row.target.params))}">${esc(row.item)}</a></td>
          <td class="num nowrap">${esc(qty(row.on_hand, row.uom))}</td><td class="num nowrap">${esc(qty(row.on_order, row.uom))}</td>
          <td class="nowrap">${esc(dated ? onDate(row.due) : row.location_name || row.location_code)}</td></tr>`).join("")}</tbody></table></div>` }) : "";
    const counts = Object.entries(queues).flatMap(([key, work]) => work && !work.error
      ? [point(work.label, work.rows.length, env.drill("work", { opsFilter: key }))] : []);
    return {
      locationLabel: "Plant", runChoices, run: run?.no || "",
      freshness: recentImport ? "Latest demand import " + DashKit.dateTime(recentImport) : "",
      shortageCards,
      actions: [
        env.can("demand.import") && ["Upload demand", action("demand", { tab: "load" })],
        env.can("mrp.run") && ["MRP runs", planning("runs", scope)],
      ].filter(Boolean),
      workTitle: "Shortages and stock checks",
      featured: [queue("Production orders and materials", planTarget, { ...imported, data: plans }, (row) => ({
        record: row.plan_no, item: row.item_name, badge: row.stage_name, due: row.need_by, dueLabel: "Need by",
        reason: qty(row.qty, row.uom),
        tone: { done: "success", blocked: "danger", waiting: "warning" }[row.state] || "info",
        progress: planCoverage(coverageByPlan.get(row.plan_no)?.components, row.state),
        target: move(planTarget, { search: row.plan_no }), action: "Open plan",
      }))],
      side: [canImport && queue("Recent imports", action("demand", { tab: "loaded" }), imports, (row) => ({
          record: row.orders?.length === 1 ? row.orders[0].order_no : "",
          item: row.orders?.length ? plural(row.orders.length, "production order") :
            Array.isArray(row.files) && row.files.length ? row.files.join(", ") : "Demand import",
          reason: row.orders?.length && Array.isArray(row.files) ? row.files.join(", ") : "",
          badge: plural(row.loaded, "row loaded", "rows loaded"), tone: row.rejected ? "warning" : "success",
          time: DashKit.dateTime(row.imported_at), target: action("demand", { tab: "loaded", import: row.id }),
          linkOnly: true, action: "Open import",
        }))],
      tiles: [
        figure("plan-input", run ? "Run requirements" : "Open production plan lines",
          run ? run.lines.length : countOf(imported), run ? runTarget : planTarget, "teal"),
        figure("shortage", usePlanShortages ? "Plan lines with shortages" : "Low-stock positions",
          shortages.error ? null : shortages.rows.length, shortageTarget, "red"),
        canRelease && figure("ready", run ? "Ready for stock check" : "Awaiting MRP or stock check", countOf(release), requirements, "blue"),
        figure("production-risk", "Production orders at risk", countOf(production), atRiskTarget, builds.rows.length ? "red" : ""),
      ],
      queues,
      charts: [
        graph("risk-chart", run ? "At-Risk Requirements by Date" : "Waiting Plan Lines by Date",
          run ? "Requirements" : "Plan lines", datePoints,
          { orientation: "column", error: risk.error, empty: run ? "No requirements at risk" : "No plan lines waiting" }),
        graph("planning-queues", "Planning Work by Queue", "Queue entries", counts,
          { error: Object.values(queues).find((work) => work?.error)?.error, empty: "No planning work" }),
      ],
      lists: [{ key: "run", label: "Planning Inputs", rows: inputRows,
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

  function stockCheckCoverage(lines) {
    const buy = lines.filter((line) => positive(line.uncovered)).length;
    const incoming = lines.filter((line) => !positive(line.uncovered) && positive(line.from_incoming)).length;
    const stock = lines.filter((line) => !positive(line.uncovered) && !positive(line.from_incoming) &&
      positive(line.counted_qty ?? line.from_stock)).length;
    const covered = lines.length - buy - incoming - stock;
    return Dashboard.coverage([
      { count: stock, tone: "success", text: stock ? `${stock} from stock` : "" },
      { count: covered, tone: "success", text: covered ? `${covered} already covered` : "" },
      { count: incoming, tone: "info", text: incoming ? `${incoming} from incoming stock` : "" },
      { count: buy, tone: "warning", text: buy ? `${buy} to buy` : "" },
    ], lines.length);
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
    const stockRead = env.can("stock.view", "replenishment.run") && env.get(read("/api/inventory", scope));
    const reorderPoints = stockRead && stockRead.then(({ lines }) => InventoryView.reorderRows(lines));
    const forecasts = stockRead && Promise.all([stockRead, env.get(read("/api/workspace/stock-cover", scope))]);
    const qualityHolds = env.can("stock.view", "audit.view", "replenishment.run") && env.get(read("/api/inventory/holds", scope))
      .then(({ holds }) => holds.filter((row) => atLocation(env, row.location_code) && positive(row.left_qty)));
    const plan = canCheck && env.get("/api/trace/plan");
    const [open, dated, checkRows, heads, stockShorts, unorderedRows, reorder, held, planRows, forecast] = await Promise.all([
      waiting, due, checks, requests, shortages, unordered, reorderPoints, qualityHolds, plan, forecasts,
    ].map(collect));
    const dueRows = dated.data || [];
    const openRows = open.data || [];
    const names = byKey(openRows, poKey);
    const dueKeys = new Set(dueRows.map(poKey));
    const goods = [
      ...dueRows.map((row) => ({
        record: poKey(row), item: names.get(poKey(row))?.item || row.item, badge: row.overdue ? "Overdue receipt" : "Due today",
        tone: row.overdue ? "danger" : "warning", overdue: row.overdue,
        reason: qty(row.remaining, row.uom) + " remaining", counterparty: names.get(poKey(row))?.supplier || row.supplier,
        owner: names.get(poKey(row))?.supplier || row.supplier,
        due: row.due_on, target: inbound({ ...scope, id: row.po_no, line: row.line_no }), action: "Receive",
      })),
      ...openRows.filter((row) => !dueKeys.has(poKey(row))).map((row) => ({
        record: poKey(row), item: row.item, badge: "Inbound goods", tone: "info", due: row.date,
        reason: join(qty(row.ordered, row.uom) + " ordered", qty(row.received, row.uom) + " received"),
        owner: row.supplier, counterparty: row.supplier,
        target: inbound({ ...scope, id: row.po_no, line: row.line_no }), action: "Open receiving",
      })),
    ];
    const receiving = { label: "Inbound goods", rows: goods, error: dated.error || open.error,
      target: dueRows.length ? inbound({ ...scope, dueThrough: env.today }) : inboundTarget };
    const planByOrder = byKey((planRows.data?.lines || []).filter((row) => atLocation(env, row.location_code)), (row) => row.plan_no);
    const requestByNo = byKey(heads.data || [], (row) => row.no);
    const confirm = queue("Stock checks", checksTarget, checkRows, (row) => {
      const plan = planByOrder.get(row.order_no);
      const product = productName(plan, requestByNo.get(row.mr_no)) || (row.lines.length === 1 ? row.lines[0].item_name : "");
      const order = row.order_no && (plan || row.source_kind === "production_order") ? "Production order " + row.order_no : row.order_no;
      return {
        record: row.no, item: product || order,
        badge: "Check proposed", tone: "info", reason: join(product && order, row.location_name, plural(row.lines.length, "item line")),
        due: row.lines[0]?.need_by, dueLabel: "Need by",
        progress: stockCheckCoverage(row.lines), primary: true,
        owner: "Stores", since: row.created_at, decisionId: `store_check:${row.no}`,
        target: materials("store-check", { id: row.no, ...scope }), action: "Confirm check",
      };
    });
    const unorderedWork = queue("Unordered receipts", unorderedTarget, unorderedRows, (row) => ({
      record: row.id, item: row.item, badge: words(row.status), tone: row.status === "rejected" ? "warning" : "info",
      counterparty: row.supplier, reason: join("Received without a PO", row.qty != null && qty(row.qty, row.uom), row.supplier, row.location),
      owner: { pending: "Purchase manager", approved: "Buyer" }[row.status] || "Stores", since: row.received_on,
      target: move(unorderedTarget, { search: row.id }), action: "Open receipt",
    }));
    const shortageList = queue("Confirmed stock shortages", shortageTarget, stockShorts, (row) => ({
      record: row.order_no || row.mr_no, item: row.item_name, badge: "Shortage", tone: "warning", due: row.need_by, dueLabel: "Need by",
      reason: join(qty(row.short_qty, row.uom) + " confirmed short", row.request_no),
      target: materials("shortages", { ...scope, search: row.mr_no, item: row.item_code }), action: "Review shortage",
    }));
    const requestRows = (heads.data || []).filter((head) => head.status === "open")
      .flatMap((head) => head.lines.filter((line) => line.status === "open")
        .map((line) => ({ ...line, need: head.no, order: head.order_no, date: line.need_by || head.need_by })))
      .sort((a, b) => byDate(a.date, b.date) || byId(a.need, b.need) || byId(a.line_no, b.line_no));
    const materialList = queue("Open material requests", requestsTarget, { ...heads, data: requestRows }, (row) => ({
      record: row.need, item: row.item_name, badge: positive(row.reserved_qty) ? "Stock set aside" : "Open", tone: "info", due: row.date, dueLabel: "Need by",
      reason: join(row.order, qty(row.need_qty, row.uom) + " required", qty(row.reserved_qty, row.uom) + " reserved", qty(row.issued_qty, row.uom) + " issued"),
      owner: "Stores", target: materials("material-requests", { ...scope, tab: positive(row.reserved_qty) ? "ready" : "open", search: row.need }),
      action: positive(row.reserved_qty) ? "Issue" : "Open request",
    }));
    const [stock, cover] = forecast.data || [];
    const places = new Map((stock?.lines || []).filter((row) => atLocation(env, row.location_code))
      .map((row) => [JSON.stringify([row.item_code, row.location_code]), row]));
    const nearStockouts = (cover?.lines || []).filter((row) => row.runs_out_on > env.today)
      .sort((a, b) => byDate(a.runs_out_on, b.runs_out_on))
      .flatMap((row) => {
        const line = places.get(JSON.stringify([row.item_code, row.location_code]));
        if (!line) return [];
        const canReorder = InventoryView.REORDER_STATUSES.includes(line.status);
        return [{ item: line.item_name, record: line.item_code, reason: join(line.location_name, "Before further receipts"),
          badge: "Runs out " + onDate(row.runs_out_on),
          tone: "warning", due: row.runs_out_on, target: action("inventory", { location: row.location_code, item: row.item_code,
            tab: canReorder ? "reorder" : "stock" }), action: canReorder ? "Reorder" : "Open stock" }];
      });
    const issues = { ...materialList, label: "Material requests to issue",
      rows: materialList.rows.filter((row) => row.badge === "Stock set aside") };
    return {
      locationLabel: "Plant / store",
      actions: [
        canReceive && ["Receive goods", inboundTarget],
        env.can("stock.issue") && ["Issue stock", action("inventory", scope)],
      ].filter(Boolean),
      side: [nearStockouts.length > 0 && { label: "Projected stockouts", rows: nearStockouts, target: action("inventory", scope) }],
      tiles: [
        canCheck && figure("checks-kpi", "Stock checks to confirm", countOf(checkRows), checksTarget, "teal", "Proposed checks"),
        canReceive && figure("due", "Deliveries today", countOf(dated, (rows) => rows.filter((row) => row.due_on === env.today).length),
          inbound({ ...scope, dueOn: env.today }), "blue", "Open delivery lines due today"),
        reorderPoints && figure("reorder", "Items to reorder", countOf(reorder), action("inventory", { ...scope, tab: "reorder" }),
          reorder.data?.length ? "red" : "", "Item and place pairs on Inventory → To reorder"),
        qualityHolds && figure("held", "Quality holds", countOf(held), action("inventory", { ...scope, tab: "held" }), "amber", "Open holds with quantity remaining"),
      ],
      queues: { checks: canCheck && confirm, receiving: canReceive && receiving, issues: canStock && issues,
        unordered: canReceive && unorderedWork },
      drills: { materials: materialList, shortages: shortageList },
      charts: [],
      lists: [
        canReceive && { ...receiving, key: "overdue", label: "Overdue deliveries", rows: receiving.rows.filter((row) => row.due && row.due < env.today),
          target: inbound({ ...scope, dueBefore: env.today }), empty: "No overdue deliveries" },
        canShortages && { ...shortageList, key: "shortages", empty: "No confirmed stock shortages" },
        canStock && { ...materialList, key: "materials", empty: "No open material requests" },
      ].filter(Boolean),
    };
  }

  const inspections = (params) => action("quality-inspection/pending", params);
  const holds = (params) => action("quality-holds/holds", params);

  async function inspectionQueue(env) {
    const all = (await env.get("/api/receipts")) ?? [];
    const pending = all.filter((row) => row.status === "posted" && row.inspection === "pending" && atLocation(env, row.location));
    const details = [];
    for (let index = 0; index < pending.length; index += 8) {
      const records = await Promise.all(pending.slice(index, index + 8)
        .map((row) => env.get("/api/receipts/" + encodeURIComponent(row.id))));
      details.push(...records.filter((row) => row?.can_inspect && atLocation(env, row.location)));
    }
    return details;
  }

  window.OperationsHome = async ({ get, read: readWork, tile, link, today, inScope }) => {
    const plan = link("plan-tracker", "", productionRiskFilter);
    const [risk, shortages, goods, stock, mrp] = await Promise.all([
      Auth.can("mrp.run", "mrp.release", "demand.import", "material.manage") &&
        tile("production-risk", "Production orders at risk", "Production orders with at least one component short by its need date.",
          "Review production orders", async () =>
            productionRisks((await get(readinessPath)).rows)
              .map((row) => ({ record: row.plan_no, badge: "Build at risk", reason: plural(row.short, "short item"),
                due: row.need_by, href: link("plan-tracker", "", { plan: row.plan_no }), action: "Review plan", pending: true })),
          { href: plan }),
      Auth.can("stock.view") &&
        tile("shortages", "Shortages with no request yet", "Confirmed, uncovered shortages with no purchase request.", "Review the shortages", async () =>
        (await get("/api/shortages")).filter((row) => !row.request_no && !row.covered
          && inScope(["stock.view"], row.location_code, row.department_code))
          .map((row) => ({ record: row.item_code, item: row.item_name, reason: `${qty(row.short_qty, row.uom)} short`,
            due: row.need_by, href: link("shortages", "", { filter: "waiting", search: row.mr_no }),
            action: "Review shortage", pending: true })),
          { href: link("shortages", "", { filter: "waiting" }) }),
      Auth.can("grn.create", "grn.inspect") &&
        tile("goods", "Goods waiting to be received or inspected", "Open goods deliveries due by today or dispatched, plus receipts you can inspect.", "Open receiving and inspection work", async () => {
        const [orders, receipts] = await Promise.all([
          Auth.can("grn.create") ? get("/api/receiving/waiting") : [],
          Auth.can("grn.inspect") ? inspectionQueue({ get, locations: [] }) : [],
        ]);
        const toReceive = orders.filter((row) => inScope(["grn.create"], row.ship_to)).flatMap((row) => {
          const due = row.lines.filter((line) => positive(line.still_due) && line.due).map((line) => line.due).sort()[0];
          return due && due <= today || row.dispatches?.length ? [{ record: row.id, item: row.supplier,
            reason: "Receive goods", due, since: row.dispatches?.[0]?.received_at || row.acknowledged_at || due,
            href: link("receiving", row.id), action: "Receive goods", pending: true }] : [];
        });
        return toReceive.concat(receipts.map((row) => ({ record: row.id, item: row.supplier,
          since: row.received_at, href: link("quality-inspection/pending", row.id), action: "Inspect goods", pending: true })));
      }, { bad: (rows) => rows.some((row) => row.due && row.due < today) }),
      Auth.can("stock.view", "replenishment.run") &&
        tile("reorder", "Items to reorder", "Item and place pairs on Inventory → To reorder.", "Review stock to reorder", async () =>
          InventoryView.reorderRows((await get("/api/inventory")).lines), { href: link("inventory/reorder") }),
      Auth.can("mrp.run", "mrp.release") ? readWork("/api/mrp/runs", []).then((rows) =>
        rows.filter((run) => needsMrpReview(run) || (!run.released_at && ["done", "draft", "planned"].includes(run.status) && run.short > 0))
          .map((run) => ({ record: run.no, since: run.run_at, reason: needsMrpReview(run) ? mrpReview(run) : plural(run.short, "short line"),
            href: link("mrp", run.no), action: "Review the plan for release" }))) : [],
    ]);
    return { tiles: [risk, shortages, goods, stock].filter(Boolean), pending: mrp };
  };

  async function inspectionAges(env, pending) {
    const [details, cases] = await Promise.all([pending, tryRead(env.get("/api/exceptions?kind=inspection"))]);
    const byReceipt = byKey(cases?.rows || [], (row) => row.ref);
    const working = details.length > 0 && details.every((row) => Number.isInteger(byReceipt.get(row.id)?.age_days));
    const days = working ? "Working days" : "Calendar days";
    const rows = details.map((row) => {
      const task = byReceipt.get(row.id);
      return {
        ...row, age: working ? task.age_days : calendarAge(env.today, businessDay(row.received_at)),
        owner: DashKit.person(task?.case?.assignee_name) || DashKit.person(task?.owner) || "Quality",
      };
    }).sort((a, b) => (b.age ?? -1) - (a.age ?? -1) || byDate(a.received_at, b.received_at) || byId(a.id, b.id));
    return { rows, days };
  }

  function holdReasons(rows) {
    const category = (reason = "") => {
      if (/above the order|excess|over.?receipt/i.test(reason)) return "Excess receipt";
      if (/moist|rust|damag|crush|corros|storage|scrap/i.test(reason)) return "Damage or storage";
      if (/certificate|\bcoa\b/i.test(reason)) return "Certificate check";
      if (/inspect|check|test|dimension|face/i.test(reason)) return "Inspection";
      return "Other holds";
    };
    return [...Map.groupBy(rows, (row) => category(row.reason || ""))]
      .sort(([a, first], [b, second]) => second.length - first.length || byId(a, b))
      .map(([label, group]) => ({ label, ids: new Set(group.map((row) => "HOLD-" + row.id)) }));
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
    const held = canReview && env.get(read("/api/inventory/holds", scope)).then((data) =>
      (data?.holds ?? []).filter((row) => atLocation(env, row.location_code) && positive(row.left_qty)));
    const returnDrafts = canInspect && env.get("/api/returns?status=draft").then((rows) => rows.filter((row) => atLocation(env, row.location)));
    const [pendingRows, ages, holdRows, stock, draftReturns, figures] = await Promise.all([
      collect(pending), collect(aged), collect(held), canReview ? tryRead(env.get(read("/api/inventory", scope))) : null, collect(returnDrafts),
      canInspect ? collect(env.get(read("/api/workspace/quality-figures", scope))) : {},
    ]);
    const { rows = [], days = "Calendar days" } = ages.data || {};
    const batches = canReview && rows.slice(0, 5).some((row) => row.lines?.some((line) => line.lot_id))
      ? await tryRead(env.get(read("/api/inventory/batches", scope))) : null;
    const byLot = byKey(batches?.batches || [], (lot) => lot.lot_id);
    const inspectionRows = queue("Inspections", inspectionTarget, { ...ages, data: rows }, (row) => {
      const lines = (row.lines ?? []).filter((line) => line.accepted == null);
      const first = lines[0];
      const certificates = [...new Set(lines.map((line) => certificateState(line, byLot)))];
      return {
        record: row.id, item: lines.length > 1 ? plural(lines.length, "inspection line") : join(first?.name, first?.batch_no) || row.po_no,
        badge: "Inspection pending", tone: row.age >= 8 ? "warning" : "info",
        reason: certificates.join(", ") || "Receipt pending", owner: row.owner, age: row.age,
        ageUnit: days === "Working days" ? "working day" : "day",
        target: inspections({ id: row.id, ...scope }), action: "Inspect",
      };
    });
    const stockKey = (row) => JSON.stringify([row.location_code, row.item_code]);
    const units = byKey(stock?.lines || [], stockKey);
    const holdList = queue("Stock holds", holdTarget, holdRows, (row) => ({
      record: "HOLD-" + row.id, item: join(row.item_name, row.reference), badge: words(row.quality), quality: row.quality,
      tone: row.quality === "blocked" ? "danger" : "info",
      reason: join(qty(row.left_qty, units.get(stockKey(row))?.uom) + " held", row.reason?.trim() || "Unclassified"),
      since: row.held_at,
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
    const reasons = holdReasons(holdRows.data || []);
    const reasonDrills = {};
    const holdPoints = reasons.map(({ label, ids }) => {
      const key = `hold-reason-${label.toLowerCase().replaceAll(" ", "-")}`;
      reasonDrills[key] = { ...holdList, label, rows: holdList.rows.filter((row) => ids.has(row.record)) };
      return point(label, ids.size, env.drill(key));
    });
    if (canReview && !holdRows.error && !holdPoints.length) holdPoints.push(point("Active holds", 0, holdTarget));
    return {
      locationLabel: "Inspection location",
      workTitle: "Inspections and stock holds",
      actions: [
        canInspect && ["Start next inspection", inspectionRows.rows[0]?.target || inspectionTarget],
        canInspect && ["Return to supplier", action("returns", { tab: "returns" })],
      ].filter(Boolean),
      tiles: [
        canInspect && figure("pending", "Inspections due", countOf(pendingRows), inspectionTarget, "amber"),
        canReview && (figures.data?.hold_value != null
          ? figure("quality-value", "On quality hold", UI.wholeMoney(figures.data.hold_value), holdTarget, "red",
            `${plural(holdList.rows.length, "open hold")} · At standard prices`)
          : figure("active", "Quality holds", countOf(holdRows), holdTarget, "red")),
        canInspect && figure("first-time", "Accepted first time", figures.data?.accepted_pct == null ? "No data yet" :
          Number(figures.data.accepted_pct).toLocaleString("en-IN") + "%", inspectionTarget, "teal",
        figures.data?.inspected ? "Last 30 days · " + plural(figures.data.inspected, "inspection") : "Last 30 days"),
        canInspect && figure("returns", "Returns to dispatch", countOf(draftReturns), action("returns", { tab: "returns" }), "blue"),
        canInspect && figure("older", "Inspections waiting 8+ " + (ages.error ? "days" : days.toLowerCase()),
          ages.error ? null : older, olderTarget, "teal"),
      ],
      queues: { inspections: canInspect && { ...inspectionRows, empty: "No inspections due" },
        holds: canReview && { ...holdList, empty: "No active stock holds" } },
      initialFilter: "all",
      drills: { blocked, ...reasonDrills },
      sideChart: canInspect && graph("supplier-rejections", "Rejection rate by supplier · 90 days", "% of completed inspections",
        (figures.data?.suppliers || []).map((row) => point(row.supplier, row.rejected_pct, null)), { error: figures.error }),
      charts: [
        ...(canReview ? [graph("hold-reasons", "Holds by reason", "Active holds", holdPoints,
          { error: holdRows.error, empty: "No stock holds" })] : []),
        graph("inspection-age", "Inspection Age", "Receipts", agePoints,
          { error: ages.error, empty: "No pending inspections" }),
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
