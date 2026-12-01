/* Accounts payable, Finance and Administration dashboards. */
(function () {
  const esc = escapeHtml;
  const TITLES = { ap: "Accounts Payable Dashboard", finance: "Finance Dashboard", admin: "Administration Dashboard" };
  const INR = new Intl.NumberFormat("en-IN");
  const calendar = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", year: "numeric" });
  const shortCalendar = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short" });
  const time = new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
  const dateText = (day, short = false) => day ? (short ? shortCalendar : calendar).format(new Date(day.slice(0, 10))) : "—";
  const stamp = (value) => value ? `${time.format(new Date(value))} IST` : "—";
  const words = (value) => String(value || "").replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase());
  const byDate = (a, b) => (a || "9999-99-99").localeCompare(b || "9999-99-99");
  const byID = (a, b) => String(a).localeCompare(String(b), "en", { numeric: true });
  const byAmount = (a, b) => a < b ? -1 : a > b ? 1 : 0;
  const unique = (rows, key) => [...new Map(rows.map((row) => [key(row), row])).values()];
  const describe = (...parts) => parts.filter(Boolean).join(" · ");
  const DAY = 86_400_000;
  const shift = (day, days) => new Date(Date.parse(day) + days * DAY).toISOString().slice(0, 10);
  const isDate = (value) => /^\d{4}-\d{2}-\d{2}$/.test(value) && Number.isFinite(Date.parse(value));
  const periods = [[0, "Today only"], [7, "7 days ago"], [30, "30 days ago"]];
  const money = (amount) => amount == null ? "—" : inr(paise(amount));
  const remembered = new Map();

  // The API sends net amounts as decimal strings. Aggregate and sort using integer paise.
  function paise(value) {
    const [whole, fraction = ""] = String(value).split(".");
    const amount = BigInt(whole.replace("-", "")) * 100n + BigInt(fraction.padEnd(2, "0").slice(0, 2));
    return whole.startsWith("-") ? -amount : amount;
  }

  function inr(value) {
    const amount = value < 0n ? -value : value;
    return `${value < 0n ? "−" : ""}₹${INR.format(amount / 100n)}.${String(amount % 100n).padStart(2, "0")}`;
  }

  function query(path, params) {
    const values = new URLSearchParams(Object.entries(params || {}).filter(([, value]) => value != null && value !== ""));
    return `${path}${values.size ? `?${values}` : ""}`;
  }

  async function details(rows, read) {
    const out = [];
    for (let i = 0; i < rows.length; i += 6) {
      out.push(...await Promise.all(rows.slice(i, i + 6).map(read)));
    }
    return out;
  }

  function options(values, selected) {
    return values.map(([value, label]) => `<option value="${esc(value)}"${String(value) === String(selected) ? " selected" : ""}>${esc(label)}</option>`).join("");
  }

  const select = (label, key, choices, value) =>
    `<label>${label}<select data-money-filter="${key}">${options(choices, value)}</select></label>`;
  const actionLink = (label, href) => `<a class="dash-text-link" href="${esc(href)}">${esc(label)}</a>`;
  const source = (title, grants, load) => ({ title, grants, load });
  const metric = (label, value, route, params, { basis = "", comparison } = {}) => ({ label, value, route, params, basis, comparison });

  const dayInIndia = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" });
  const dayOf = (value) => value?.length > 10 ? dayInIndia.format(new Date(value)) : value;

  function rowTiming(row, today) {
    const due = dayOf(row.due);
    const remaining = due ? (Date.parse(due) - Date.parse(today)) / DAY : null;
    const since = dayOf(row.since);
    const waited = row.ageDays ?? (since ? Math.max(0, (Date.parse(today) - Date.parse(since)) / DAY) : null);
    const overdue = row.overdue || (remaining != null && remaining < 0);
    const soon = remaining != null && remaining <= 2;
    let time = row.time;
    if (due) {
      const kind = row.dueLabel || "Due";
      time = overdue ? `${kind} ${dateText(due, true)} · overdue` : remaining === 0 ? `${kind} today` : `${kind} ${dateText(due, true)}`;
    } else if (overdue) time = "Overdue";
    else if (!time && waited != null) time = waited === 0 ? "Today" : plural(waited, row.ageDays == null ? "day" : row.ageUnit || "day");
    return { ...row, time, timeTone: overdue ? "danger" : soon ? "warning" : "neutral",
      urgency: overdue ? 0 : soon ? 1 : row.tone === "danger" ? 2 : row.tone === "warning" ? 3 : 4, waited: waited ?? -1 };
  }

  function workGroups(sources, filters, today) {
    const priority = (a, b) =>
      a.urgency - b.urgency || byDate(dayOf(a.due), dayOf(b.due)) || b.waited - a.waited || byID(a.record, b.record);
    const groups = filters.map(([key, label]) => {
      const queue = sources[key];
      const rows = (queue.rows || []).filter((row) => row.work !== false).map((row) => rowTiming({
        ...row, route: row.route || queue.route, params: { ...queue.params, ...row.params },
      }, today));
      return { ...queue, key, label, rows: rows.sort(priority) };
    });
    const allRows = groups.flatMap(({ rows }) => rows);
    const actions = allRows.filter((row) => !row.contextOnly);
    return [{ key: "all", label: "All", rows: (actions.length ? actions : allRows).sort(priority),
      error: groups.some((group) => group.error), none: "No work in this queue" }, ...groups];
  }

  function queueList(queue, href, { limit, viewAllHref } = {}) {
    const rows = (queue.rows || []).map((row) => ({
      ...row, href: href(row.route || queue.route, { ...queue.params, ...row.params }),
    }));
    return DashKit.workList({ rows, error: queue.error, empty: queue.none || "No work in this queue", limit, viewAllHref });
  }

  function figureCard(data, tint, symbol, href) {
    const comparison = data.comparison;
    const delta = comparison?.latest - comparison?.previous;
    const change = comparison?.week ? { delta, tone: delta > 0 ? "danger" : delta < 0 ? "success" : "neutral" } : undefined;
    const tile = DashKit.tile({ label: data.label || data.title, value: data.error ? null : data.value, tint, symbol, change,
      href: data.route && href(data.route, data.params),
      note: data.error ? (data.error.status === 403 ? "Access restricted" : "Could not load") : data.basis });
    const compare = comparison ? actionLink(`${comparison.label} · latest ${comparison.latest} · previous ${comparison.previous}`,
      href(data.route, comparison.params)) : "";
    return compare ? `<div class="money-tile-comparison">${tile}${compare}</div>` : tile;
  }

  function chartExtraLink(chart, choice, href) {
    const params = chart.extraLink?.params(choice);
    return params ? actionLink(chart.extraLink.label, href(chart.route, params)) : "";
  }

  function chartDescription(chart, choice) {
    return typeof chart.description === "function" ? chart.description(choice) : chart.description;
  }

  function chartPlot(chart, choice, href) {
    const axis = chart.series?.find((series) => series.key === choice)?.axis || chart.axis;
    const points = (chart.points?.(choice) || []).map(({ params, ...point }) => ({
      ...point, href: href(chart.route, { ...chart.params, ...params }),
    }));
    const markup = DashKit.chart({ ...chart, axis, description: "", points, empty: chart.none || "No records to chart" });
    // The chart helper wraps its plot in a section. Use that plot in the section with header controls.
    const headerEnd = "</header>";
    return markup.slice(markup.indexOf(headerEnd) + headerEnd.length, markup.lastIndexOf("</section>"));
  }

  function chartCard(key, chart, href, selections) {
    const series = chart.series || [];
    const choice = series.some((item) => item.key === selections[key]) ? selections[key] : series[0]?.key;
    const choices = series.length > 1 ? `<label>Show <select aria-label="${esc(chart.title)} breakdown" data-money-chart="${key}">
      ${options(series.map((item) => [item.key, item.label]), choice)}</select></label>` : "";
    const controls = choices || chart.route ? `<div class="dash-header-form money-chart-controls">${choices}
        <span data-money-chart-link="${key}">${chartExtraLink(chart, choice, href)}</span>
        ${chart.route ? actionLink("Open list", href(chart.route, chart.params)) : ""}</div>` : "";
    return DashKit.section({ title: chart.title, description: chartDescription(chart, choice), controls,
      body: `<div class="money-plot" data-money-plot="${key}">${chartPlot(chart, choice, href)}</div>` });
  }

  function header(role, today, locations, state, allowed, workViews) {
    const fiscalStart = `${Number(today.slice(0, 4)) - (today.slice(5, 7) < "04" ? 1 : 0)}-04`;
    const workView = workViews.length > 1
      ? select("Work view", "workView", workViews.map((key) => [key, WorkViews.label(key)]), role) : "";
    const plant = locations.length > 1 && role !== "admin" ? select(role === "ap" ? "GRNI plant" : "Budget plant", "plant",
      [["", "All assigned plants"], ...locations.map((place) => [place, place])], state.plant) : "";
    const dates = role === "finance" ? `<label>Payment run date<input type="date" value="${esc(state.runDate)}" data-money-filter="runDate"></label>
      ${allowed("payment.view") ? `<label>Close through month<input type="month" min="${esc(fiscalStart)}" max="${esc(today.slice(0, 7))}"
        value="${esc(state.month)}" data-money-filter="month"></label>` : ""}
      ${allowed("budget.view") && !locations.length ? select("Budget dimension", "dimension",
        [["cost_centre", "Cost centres"], ["location", "Sites"]], state.dimension) : ""}` : "";
    return `<header class="dash-header"><div><h1>${TITLES[role]}</h1><p data-money-scope></p>
      <p data-money-freshness role="status">Data last updated —</p></div>
      <div class="dash-header-form">${workView}${plant}${dates}
        ${role === "ap" && allowed("invoice.view") ? select("GRNI comparison", "period", periods, state.period) : ""}
        ${role === "admin" && allowed("admin.erp") ? '<div hidden data-money-connections><label>Connection<select data-money-filter="connection"></select></label></div>' : ""}
      </div></header>`;
  }

  function installStyles() {
    if (document.getElementById("money-dashboard-styles")) return;
    const style = document.createElement("style");
    style.id = "money-dashboard-styles";
    style.textContent = `
      .money-dashboard .dash-header-form input { min-height:44px; color:var(--dash-text); background:var(--dash-surface); border-color:var(--dash-control); }
      .money-dashboard .dash-tile-value { font-size:clamp(1.25rem, 3cqi, 2.125rem); overflow-wrap:anywhere; }
      .money-dashboard .money-tile-comparison { display:grid; grid-template-rows:1fr auto; height:100%; }
      .money-dashboard .money-tile-comparison > a + a { padding-inline:4px; text-align:center; }
      .money-dashboard .dash-section-head:has(> .money-chart-controls) > div:first-child { flex:1 1 9rem; }
      .money-dashboard .money-chart-controls select { max-inline-size:min(100%, 13rem); }
      .money-dashboard .money-chart-controls > span:empty { display:none; }
      .money-dashboard .money-work-links { padding-inline:20px; }
      .money-dashboard .money-plot { --dash-chart-2:var(--dash-chart-4); --dash-chart-3:var(--dash-chart-5); }
    `;
    document.head.append(style);
  }

  async function render(host, ctx, role, layout, build) {
    if (typeof DashKit === "undefined" && document.readyState === "loading") {
      await new Promise((resolve) => document.addEventListener("DOMContentLoaded", resolve, { once: true }));
      if (!host.isConnected) return;
    }

    installStyles();
    const today = businessToday();
    const locations = ctx.me?.locations || [];
    const identity = [ctx.me?.tenant, ctx.me?.user_id, role].join(":");
    const saved = remembered.get(identity);
    const previous = saved?.day === today ? saved : null;
    const state = {
      period: "7", plant: "", gstPeriod: "", runDate: today, month: today.slice(0, 7),
      dimension: locations.length ? "location" : "cost_centre", connection: "", ...previous?.filters,
    };
    if (!locations.includes(state.plant)) state.plant = "";
    if (locations.length) state.dimension = "location";
    const allowed = (...permissions) => permissions.some((permission) => ctx.me?.permissions?.includes(permission));
    const workViews = typeof WorkViews === "undefined" ? [] : WorkViews.keys();
    const fullQueue = typeof Router !== "undefined" ? Router.context?.params?.money_work : "";
    let active = fullQueue || previous?.active || "all";
    const selections = { ...previous?.selections };
    const remember = () => remembered.set(identity, { day: today, filters: { ...state }, active, selections: { ...selections }, scroll: window.scrollY });
    const grid = fullQueue ? [["work", 12]] : [
      ...layout.tiles.map(([id]) => [id, 3]), ["work", 12],
      ...layout.charts.map((id) => [id, 6]), ...layout.support.map((id) => [id, layout.support.length === 1 ? 12 : 6]),
    ];

    host.classList.add("dash-kit", "money-dashboard");
    host.innerHTML = header(role, today, locations, state, allowed, workViews) + `<div class="dash-grid">${grid.map(([id, span]) =>
      `<div class="dash-slot" data-dash-span="${span}" data-money-card="${id}" style="--dash-span:${span}">${UI.loadingState(2)}</div>`).join("")}</div>`;
    const slots = new Map([...host.querySelectorAll("[data-money-card]")].map((slot) => [slot.dataset.moneyCard, slot]));
    const freshness = host.querySelector("[data-money-freshness]");
    const scopeSummary = host.querySelector("[data-money-scope]");
    const connections = host.querySelector("[data-money-connections]");
    let generation = 0;
    let targets = new Map();
    let model;
    let groups = [];

    function href(route, params = {}) {
      const { id, ...filters } = params;
      const url = query(`#/${route}${id == null ? "" : `/${encodeURIComponent(id)}`}`, filters);
      targets.set(url, [route, params]);
      return url;
    }

    function paintWork() {
      if (!groups.some(({ key }) => key === active)) active = "all";
      const filters = DashKit.filters({ label: "Filter work", items: groups.map(({ key, label, rows }) =>
        ({ key, label, count: rows.length, active: key === active })) });
      const controls = filters + (fullQueue ? actionLink("Back to dashboard", href("dashboard")) : "");
      slots.get("work").innerHTML = DashKit.section({ title: "Needs you now", emphasis: true, controls,
        body: `<div data-money-work aria-live="polite"></div><div class="money-work-links">
          <span data-money-work-register></span>${fullQueue ? "<div data-money-work-controls></div>" : ""}</div>` });
      paintWorkRows();
    }

    function paintWorkRows() {
      const group = groups.find(({ key }) => key === active);
      host.querySelector("[data-money-work]").innerHTML = queueList(group, href, fullQueue ? {} : {
        limit: 8, viewAllHref: href("dashboard", { money_work: active }),
      });
      host.querySelector("[data-money-work-register]").innerHTML = group.route
        ? actionLink(`Open ${group.label.toLowerCase()} list`, href(group.route, group.params)) : "";
      if (fullQueue) host.querySelector("[data-money-work-controls]").innerHTML = group.controls || "";
    }

    async function refresh() {
      const serial = ++generation;
      const selected = { ...state };
      const loc = selected.plant ? [selected.plant] : locations;
      const plantParams = loc.length > 1 ? { locations: loc.join(",") } : loc.length ? { location: loc[0] } : {};
      const reads = new Map();
      let lastRead;
      let externalFreshness;
      let stage = ctx.me?.company_state;
      let connectionName;
      targets = new Map();

      function paintFreshness() {
        if (serial !== generation) return;
        const value = externalFreshness === undefined ? lastRead && stamp(lastRead) : externalFreshness;
        freshness.textContent = `Data last updated ${value || "—"}`;
      }
      function paintScope() {
        if (serial !== generation) return;
        const roleScope = role === "admin" ? describe(connectionName, stage && `Readiness stage ${words(stage)}`)
          : loc.length ? `${role === "ap" ? "GRNI" : "Budget"} plants ${loc.join(", ")}` : "Company scope";
        scopeSummary.textContent = describe(ctx.me?.tenant_name, roleScope, `Business date ${dateText(today)}`);
      }
      const get = (path) => {
        if (!reads.has(path)) {
          reads.set(path, Promise.resolve().then(() => ctx.api.getJSON(path)).then((data) => {
            lastRead = new Date(); // Observation time only. Queue windows are anchored to the business date.
            paintFreshness();
            return data;
          }));
        }
        return reads.get(path);
      };
      paintScope();
      const tools = {
        ...selected, today, locations: loc, plantParams, allowed, get, me: ctx.me,
        setConnections(rows) {
          if (serial !== generation || !connections) return;
          connections.hidden = rows.length < 2;
          connections.querySelector("select").innerHTML = options([["", "All connections"], ...rows.map((row) =>
            [row.id, row.name || row.display_system])], selected.connection);
          const current = rows.length === 1 ? rows[0] : rows.find((row) => String(row.id) === selected.connection);
          connectionName = current?.name || current?.display_system || (rows.length ? "All connections" : "");
          paintScope();
        },
        showStage(value) { stage = value; paintScope(); },
        showExternalFreshness(value) { externalFreshness = value; paintFreshness(); },
      };

      for (const slot of slots.values()) slot.innerHTML = UI.loadingState(2);
      const permitted = Object.entries(build(tools)).filter(([, entry]) => allowed(...entry.grants));
      const entries = await Promise.all(permitted.map(async ([key, entry]) => {
        try { return [key, await entry.load()]; }
        catch (error) { return [key, { title: entry.title, error: error || true }]; }
      }));
      if (serial !== generation) return;

      model = Object.fromEntries(entries);
      groups = workGroups(model, layout.work.filter(([key]) => model[key]), today);
      paintWork();
      if (fullQueue) return;

      layout.tiles.forEach(([key, symbol], index) => {
        if (model[key]) slots.get(key).innerHTML = figureCard(model[key], index + 1, symbol, href);
        else slots.get(key).hidden = true;
      });
      for (const key of layout.charts) {
        if (model[key]) slots.get(key).innerHTML = chartCard(key, model[key], href, selections);
        else slots.get(key).hidden = true;
      }
      for (const key of layout.support) {
        const queue = model[key];
        if (queue) {
          const viewAllHref = queue.route && href(queue.route, queue.params);
          const controls = (queue.controls || "") + (viewAllHref && !queue.rows.length ? actionLink("Open list", viewAllHref) : "");
          slots.get(key).innerHTML = DashKit.section({ title: queue.title, description: queue.description, controls,
            body: queueList({ ...queue, none: queue.emptyPreview || queue.none, rows: (queue.rows || []).map((row) => rowTiming(row, today)) },
              href, { limit: 5, viewAllHref }) });
        } else slots.get(key).hidden = true;
      }
    }

    host.addEventListener("click", (event) => {
      const filter = event.target.closest("[data-dash-filter]");
      if (filter) {
        active = filter.dataset.dashFilter;
        remember();
        host.querySelectorAll("[data-dash-filter]").forEach((button) => button.setAttribute("aria-pressed", String(button === filter)));
        paintWorkRows();
        return;
      }
      const anchor = event.target.closest('a[href^="#/"]') || event.target.closest("[data-dash-row]")?.querySelector("a");
      const target = targets.get(anchor?.getAttribute("href"));
      if (!target || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      remember();
      ctx.openRoute(...target);
    });
    host.addEventListener("change", (event) => {
      const chart = event.target.dataset.moneyChart;
      const key = event.target.dataset.moneyFilter;
      const value = event.target.value;
      if (chart && model?.[chart]) {
        selections[chart] = value;
        const spec = model[chart];
        host.querySelector(`[data-money-plot="${chart}"]`).innerHTML = chartPlot(spec, value, href);
        if (typeof spec.description === "function") {
          slots.get(chart).querySelector(".dash-section-head p").textContent = chartDescription(spec, value);
        }
        host.querySelector(`[data-money-chart-link="${chart}"]`).innerHTML = chartExtraLink(spec, value, href);
        return;
      }
      if (!key || !event.target.checkValidity()) return;
      if (key === "workView" && workViews.includes(value)) {
        WorkViews.select(value);
        if (typeof TopBar !== "undefined") TopBar.workViews();
        ctx.openRoute("dashboard", {});
        return;
      }
      if (!Object.hasOwn(state, key)) return;
      if (key === "runDate" && !isDate(value)) return;
      if (key === "month" && !/^\d{4}-\d{2}$/.test(value)) return;
      state[key] = value;
      remember();
      return refresh();
    });

    await refresh();
    if (host.isConnected && previous?.scroll && !fullQueue) window.scrollTo(0, previous.scroll);
  }

  const INVOICE_READ = ["invoice.view", "invoice.book", "invoice.match", "invoice.approve"];
  const DRAFT_READ = ["invoice.view", "invoice.book"];
  const AP_LAYOUT = {
    tiles: [["kpi-blocked", "attention"], ["kpi-drafts", "quotes"], ["kpi-match", "source"], ["kpi-grni", "orders"]],
    work: [["blocked", "Blocked"], ["drafts", "Drafts"], ["match", "To check"], ["receipts", "Receipts"], ["gst", "GST"]],
    charts: ["reasons", "age"],
    support: ["gst"],
  };
  const INVOICE_REASONS = {
    duplicate: "Duplicate", match: "Match discrepancy", tax: "Tax discrepancy",
    price_variance: "Price variance", qty_over_received: "Quantity exceeds receipts", service_not_confirmed: "Service confirmation missing",
    irn_missing: "Invoice reference number missing", gstin_mismatch: "GSTIN mismatch", tax_not_allowed: "GST charged by an ineligible supplier",
    tax_head: "Incorrect tax split", gst_mismatch: "GST mismatch", arithmetic_mismatch: "Invoice arithmetic discrepancy",
  };
  const GST_OUTCOMES = { differs: "Values differ", gstin_differs: "GSTIN differs", only_2b: "Only in GSTR-2B", only_books: "Only in books", duplicate: "Duplicate" };
  const BLOCK_COHORTS = ["Due today or overdue", "Due later", "Undated"];
  const BLOCK_FILTERS = ["due", "later", "undated"];
  const GRNI_ROUTE = "reconciliation/grni";
  const GRNI_BASIS = "Accepted goods and confirmed services by order line";
  const TO_CHECK = ["received", "matched", "awaiting_authorisation", "awaiting_approval"];

  function grniAgeChart(lines, params) {
    const buckets = [
      { label: "0–7 days", max: 7 }, { label: "8–14 days", max: 14 },
      { label: "15–30 days", max: 30 }, { label: "31+ days", max: Infinity }, { label: "Undated" },
    ].map((bucket) => ({ ...bucket, count: 0, value: 0n }));
    for (const row of lines) {
      const bucket = row.age_days == null ? buckets.at(-1) : buckets.find(({ max }) => row.age_days <= max);
      bucket.count += 1;
      bucket.value += paise(row.not_invoiced);
    }
    const aged = buckets[2].value + buckets[3].value;
    return {
      title: "Uninvoiced receipts by age", route: GRNI_ROUTE, params,
      description: aged ? `${inr(aged)} before tax has been open for more than 14 calendar days.`
        : "Before-tax value by calendar days since the oldest unmatched acceptance on each line.",
      series: [{ key: "value", label: "Before-tax value", axis: "INR before tax" }, { key: "count", label: "Order lines", axis: "Order lines" }],
      points: (key) => buckets.map((row) => ({
        label: row.label, size: key === "count" ? row.count : Number(row.value) / 100,
        text: key === "count" ? String(row.count) : inr(row.value), params: { age: row.label },
      })),
    };
  }

  function invoiceReasonsChart(groups, params) {
    const ranked = [...groups].map(([reason, counts]) => ({ reason, counts, total: counts.reduce((a, b) => a + b, 0) }))
      .sort((a, b) => b.total - a.total || byID(a.reason, b.reason));
    const shown = ranked.slice(0, 5);
    if (ranked.slice(5).some(({ reason }) => reason === "duplicate")) shown.push(ranked.find(({ reason }) => reason === "duplicate"));
    const reasons = shown.map(({ reason }) => reason).join(",");
    const labelFor = (reason) => INVOICE_REASONS[reason] || words(reason);
    const lead = shown[0];
    return {
      title: "Invoice blocks by reason", route: "invoices", params, axis: "Invoices",
      description: lead ? `${labelFor(lead.reason)} affects ${plural(lead.total, "invoice")}. One invoice can have several reasons.` : "",
      none: "No current invoice blocks",
      series: [{ key: "all", label: "All due dates" },
        ...BLOCK_FILTERS.map((key, index) => ({ key, label: BLOCK_COHORTS[index] }))],
      extraLink: { label: "Open due-date group", params: (key) => key === "all" ? null :
        { ...params, reasons, due_state: key } },
      points: (key) => shown.map(({ reason, counts, total }) => {
        const index = BLOCK_FILTERS.indexOf(key);
        return {
          label: labelFor(reason), size: index < 0 ? total : counts[index],
          params: { reason, due_state: index < 0 ? undefined : key },
        };
      }),
    };
  }

  async function gstExceptions(tools) {
    const { get, today } = tools;
    const imports = await get("/api/gst/gstr2b");
    const periods = [...new Set(imports.map((row) => row.period))].sort().reverse();
    const period = periods.includes(tools.gstPeriod) ? tools.gstPeriod : periods[0];
    const current = imports.filter((row) => row.period === period);
    const exceptions = period ? await details(current, async (entry) => {
      const [data, missing] = await Promise.all([
        get(`/api/gst/gstr2b/${encodeURIComponent(entry.id)}`),
        get(query("/api/gst/not-in-2b", { as_of: today, gstin: entry.gstin })),
      ]);
      const known = new Set(data.results.map((row) => row.our_invoice_no).filter(Boolean));
      const rows = data.results.filter((row) => row.outcome !== "matched");
      for (const row of missing) {
        if (row.date.slice(0, 7) === period && !known.has(row.invoice)) {
          rows.push({ our_invoice_no: row.invoice, doc_date: row.date, outcome: "only_books", reason: "Invoice absent from GSTR-2B" });
        }
      }
      return rows.map((row) => ({ ...row, gstin: entry.gstin, importId: entry.id }));
    }) : [(await get(query("/api/gst/not-in-2b", { as_of: today }))).map((row) => ({
      our_invoice_no: row.invoice, doc_date: row.date, gstin: row.gstin, outcome: "only_books",
    }))];
    return {
      title: "GSTR-2B exceptions", description: period ? describe(period, current.map((row) => row.gstin).join(", "))
        : "Book invoices awaiting comparison · no GSTR-2B upload",
      route: "reconciliation/gstr2b", params: { tab: "gst", period, filter: "differences" },
      controls: periods.length > 1 ? `<div class="dash-header-form">${select("GST period", "gstPeriod", periods.map((value) => [value, value]), period)}</div>` : "",
      none: period ? "No exceptions in this tax period" : "No book invoices awaiting comparison",
      rows: exceptions.flat().sort((a, b) => byDate(a.doc_date, b.doc_date) || byID(a.our_invoice_no || a.doc_no, b.our_invoice_no || b.doc_no)).map((row) => ({
        record: row.our_invoice_no || row.doc_no, item: describe(row.gstin || "GSTIN not recorded", period || row.doc_date.slice(0, 7)),
        badge: GST_OUTCOMES[row.outcome] || words(row.outcome), tone: period ? "warning" : "info",
        reason: row.reason || (period ? "Review the GST comparison" : "Awaiting GSTR-2B upload"),
        owner: "Accounts payable", since: row.doc_date, contextOnly: !period,
        params: { importId: row.importId, gstin: row.gstin, outcome: row.outcome, invoice: row.our_invoice_no || row.doc_no },
        action: "Review GST match",
      })),
    };
  }

  function apBlocks(tools) {
    const { get, today, locations, plantParams } = tools;
    const invoiceParams = { as_of: today, sort: "due_date" };
    const held = { ...invoiceParams, tab: "blocked", status: "blocked" };
    const drafts = { tab: "drafts", filter: "pending_review", sort: "received" };
    const match = { tab: "to_check" };
    const grni = { ...plantParams, tab: "grni", as_of: today, filter: "not_invoiced" };
    const invoices = (status) => get(query("/api/invoices", { status }));
    const blocked = async () => (await invoices("blocked")).filter((row) => row.type === "invoice");
    const pendingDrafts = () => get("/api/invoice-drafts");
    let checkRead;
    const toCheck = () => checkRead ||= Promise.all(TO_CHECK.map(invoices)).then((rows) =>
      unique(rows.flat().filter((row) => row.type === "invoice"), (row) => row.id));
    const grniReads = new Map();

    function openLines(day = today) {
      if (!grniReads.has(day)) {
        grniReads.set(day, get(query("/api/reconciliation/received-not-invoiced", { as_of: day })).then(async (data) => {
          const lines = data.lines.filter((row) => paise(row.not_invoiced) > 0n);
          if (!locations.length) return lines;
          const poNumbers = [...new Set(lines.map((row) => row.po_no))];
          const orders = await details(poNumbers, (id) => get(`/api/purchase-orders/${encodeURIComponent(id)}`));
          const inScope = new Set(orders.filter((row) => locations.includes(row.ship_to)).map((row) => row.id));
          return lines.filter((row) => inScope.has(row.po_no));
        }));
      }
      return grniReads.get(day);
    }
    return {
      "kpi-blocked": source("Blocked invoices due or undated", INVOICE_READ, async () => {
        const due = (await blocked()).filter((row) => !row.due_date || row.due_date <= today);
        return metric("Blocked invoices due or undated", due.length, "invoices", { ...held, due_state: "due_or_undated" },
          { basis: "Due by business date or awaiting a due date · up to 500 recent blocks" });
      }),
      "kpi-drafts": source("Invoice drafts to check", DRAFT_READ, async () =>
        metric("Invoice drafts to check", (await pendingDrafts()).length, "invoices", drafts,
          { basis: "Pending extraction review · up to 200 recent drafts" })),
      "kpi-match": source("Invoices to check", ["invoice.match"], async () =>
        metric("Invoices to check", (await toCheck()).length, "invoices", match,
          { basis: "Received, matched, or awaiting authorisation or approval · up to 500 per state" })),
      "kpi-grni": source("Uninvoiced order lines", ["invoice.view"], async () => {
        const days = Number(tools.period);
        const earlier = shift(today, -days);
        const [rows, previous] = await Promise.all([openLines(), days ? openLines(earlier).catch(() => null) : null]);
        const delta = rows.length - (previous?.length ?? 0);
        return metric("Uninvoiced order lines", rows.length, GRNI_ROUTE, grni, { basis: GRNI_BASIS,
          comparison: previous ? { label: `${delta > 0 ? "+" : ""}${delta} vs ${dateText(earlier, true)}`,
            week: days === 7, latest: rows.length, previous: previous.length, params: { ...grni, as_of: earlier } } : null });
      }),
      blocked: source("Blocked invoices to resolve", INVOICE_READ, async () => {
        const [rows, exceptions] = await Promise.all([blocked(), get("/api/exceptions?kind=invoice").catch(() => null)]);
        const cases = new Map((exceptions?.rows || []).map((row) => [row.ref, row]));
        return {
          title: "Blocked invoices to resolve", route: "invoices", params: held, none: "No blocked invoices",
          rows: rows.map((row) => {
            const entry = cases.get(row.id);
            const due = byDate(row.due_date, dayOf(entry?.case?.due_at)) <= 0 ? row.due_date : entry.case.due_at;
            const badge = INVOICE_REASONS[row.block] || words(row.block) || "Blocked";
            return {
              record: row.id, item: describe(row.supplier, money(row.total)), badge, tone: "danger",
              reason: row.reason || badge, owner: entry?.case?.assignee_name || entry?.owner || "Accounts payable triage",
              due, overdue: entry?.case?.overdue, since: entry?.since,
              ageDays: entry?.age_days, ageUnit: "working day", params: { id: row.id }, action: "Review invoice block",
            };
          }),
        };
      }),
      drafts: source("Invoice drafts to check", DRAFT_READ, async () => ({
        route: "invoices", params: drafts, none: "No invoice drafts awaiting review",
        rows: (await pendingDrafts()).map((row) => ({
          record: row.number || row.filename || `Draft ${row.id}`, item: row.supplier || "Unknown supplier",
          badge: row.path === "model" ? "AI extraction" : row.path === "qr" ? "QR extraction" : "Manual review", tone: "info",
          reason: describe(words(row.source), row.problems?.[0] ||
            (row.path === "model" && row.confidence != null ? `${Number(row.confidence).toLocaleString("en-IN", { style: "percent", maximumFractionDigits: 1 })} confidence` : "")),
          owner: "Accounts payable", since: row.received_on || row.created_at, params: { draftId: row.id }, action: "Review draft",
        })),
      })),
      match: source("Invoices to check", ["invoice.match"], async () => ({
        route: "invoices", params: match, none: "No invoices to check",
        rows: (await toCheck()).map((row) => ({
          record: row.id, item: describe(row.supplier, money(row.total)), badge: words(row.status), tone: "info",
          reason: row.kind === "non_po" ? "Bill without a purchase order" : "Check invoice against the order and receipt",
          owner: row.status === "awaiting_authorisation" ? "Cost centre authoriser"
            : row.status === "awaiting_approval" ? "Invoice approver" : "Accounts payable",
          due: row.due_date, since: row.date, params: { id: row.id }, action: "Open invoice",
        })),
      })),
      receipts: source("Receipts awaiting invoices", ["invoice.view"], async () => ({
        route: GRNI_ROUTE, params: grni, none: "No order lines with uninvoiced value",
        rows: (await openLines()).map((row) => ({
          record: `${row.po_no} / ${row.line_no}`, item: describe(row.description || row.item_code, row.supplier),
          badge: "Receipt uninvoiced", tone: "info", reason: `${money(row.not_invoiced)} before tax awaiting an invoice`,
          owner: "Accounts payable", ageDays: row.age_days, since: row.since,
          params: { supplier: row.supplier_code, po_no: row.po_no, line_no: row.line_no }, action: "Review GRNI",
        })),
      })),
      reasons: source("Invoice blocks by reason", INVOICE_READ, async () => {
        const rows = await blocked();
        const byReason = new Map();
        await details(rows, async (row) => {
          const invoice = row.block === "duplicate" ? row : await get(`/api/invoices/${encodeURIComponent(row.id)}`).catch(() => row);
          if (invoice.status !== "blocked") return;
          const reasons = new Set((invoice.match || []).filter((result) => result.result === "blocked" && !result.resolution)
            .flatMap((result) => result.reasons));
          if (!reasons.size) reasons.add(invoice.block && invoice.block !== "none" ? invoice.block : "other");
          const segment = !invoice.due_date ? 2 : invoice.due_date > today ? 1 : 0;
          for (const reason of reasons) {
            if (!byReason.has(reason)) byReason.set(reason, [0, 0, 0]);
            byReason.get(reason)[segment] += 1;
          }
        });
        return invoiceReasonsChart(byReason, held);
      }),
      age: source("Uninvoiced receipts by age", ["invoice.view"], async () => grniAgeChart(await openLines(), grni)),
      gst: source("GSTR-2B exceptions", ["gst.reconcile"], () => gstExceptions(tools)),
    };
  }

  const PAYMENT_READ = ["payment.view", "payment.approve"];
  const FINANCE_LAYOUT = {
    tiles: [["kpi-overdue", "attention"], ["kpi-through", "orders"], ["kpi-runs", "quotes"], ["kpi-bank", "source"]],
    work: [["runs", "Runs"], ["bank", "Bank details"], ["over", "Budget overages"], ["close", "Close"]],
    charts: ["cash", "budget"],
    support: ["over", "close"],
  };
  const CASH_LABELS = ["Micro and small supplier invoices", "Other invoices", "Advances"];
  const CASH_SERIES = ["msme", "other", "advance"];
  const CASH_WINDOW = 120;
  const BANK_READ = ["supplier.verify_bank"];
  const BUDGET_READ = ["budget.view"];
  const CLOSE_READ = ["payment.view"];

  function dueBuckets(rows, run) {
    const dated = Array.from({ length: 7 }, (_, i) => shift(run, i));
    const keys = ["overdue", ...dated, "later", "undated"];
    const amounts = new Map(keys.map((key) => [key, [0n, 0n, 0n]]));
    for (const row of rows) {
      const key = !row.pay_by ? "undated" : row.pay_by < run ? "overdue" : row.pay_by > dated.at(-1) ? "later" : row.pay_by;
      const series = row.kind === "advance" ? 2 : row.msme ? 0 : 1;
      amounts.get(key)[series] += paise(row.net);
    }
    return keys.map((key) => {
      const parts = amounts.get(key);
      const label = key === "overdue" ? "Overdue" : key === "later" ? "Later" : key === "undated" ? "Undated" : dateText(key, true);
      return { key, label, inWeek: key !== "later" && key !== "undated", parts, total: parts.reduce((sum, value) => sum + value, 0n) };
    });
  }

  function cashChart(buckets, route, params) {
    const available = buckets.filter((row) => row.inWeek).reduce((sum, row) => sum + row.total, 0n);
    const later = buckets.find((row) => row.key === "later").total;
    return {
      title: "Cash due by payment date", route, params, axis: "Net payable (INR)",
      description: `${inr(available)} due through the selected week · ${inr(later)} later in the ${CASH_WINDOW}-day preview.`,
      series: [{ key: "all", label: "All eligible balances" }, ...CASH_SERIES.map((key, index) => ({ key, label: CASH_LABELS[index] }))],
      extraLink: { label: "Open this week's list", params: (key) => key === "all" ? null :
        { ...params, pay_bucket: "through", due_through: shift(params.on, 6), segment: key } },
      points: (key) => buckets.map((row) => {
        const index = CASH_SERIES.indexOf(key);
        const amount = index < 0 ? row.total : row.parts[index];
        return {
          label: row.label, fullLabel: describe(row.label, CASH_LABELS[index]), size: Number(amount < 0n ? -amount : amount) / 100,
          text: inr(amount), tone: row.key === "overdue" ? "danger" : undefined,
          params: { pay_bucket: row.key, pay_by: isDate(row.key) ? row.key : undefined, segment: index < 0 ? undefined : key },
        };
      }),
    };
  }

  function runAction(run, tools) {
    const { today, allowed } = tools;
    if (run.status === "proposed") {
      const step = run.steps.find((candidate) => !candidate.approved_at);
      return { state: "Waiting for approval", owner: step?.name || words(step?.role) || "Payment approver",
        next: run.can_approve ? "Review for approval" : "Await approval" };
    }
    if (run.status === "approved" && run.can_file) {
      return { state: "Approved", owner: "Finance", next: run.run_date < today ? "Review run date" : "Prepare the bank file" };
    }
    if (run.status === "file_generated" && run.payments.some((payment) => ["in_file", "recorded"].includes(payment.status))) {
      let next = "Await bank settlement";
      if (run.run_date <= today && run.can_import_statement) next = "Import the bank statement";
      else if (run.run_date <= today && run.can_record && !run.steps.length && allowed("payment.record") &&
        run.payments.some((payment) => payment.status === "in_file")) next = "Review payment recording";
      return { state: "Bank file made", owner: "Finance", next };
    }
    return null;
  }

  function budgetChart(rows, dimension, params, range) {
    const grouped = new Map();
    for (const row of rows) {
      const code = row[dimension];
      if (!grouped.has(code)) grouped.set(code, { code, label: row.cost_centre_name || code, actual: 0n, commitment: 0n, budget: 0n });
      const group = grouped.get(code);
      group.actual += paise(row.spent);
      group.commitment += paise(row.committed);
      group.budget += paise(row.budget);
    }
    const ranked = [...grouped.values()].map((row) => ({
      ...row, used: row.actual + row.commitment, over: row.actual + row.commitment - row.budget,
    })).sort((a, b) => byAmount(b.over, a.over) || byID(a.code, b.code)).slice(0, 5);
    const series = [["used", "Actual and commitments"], ["actual", "Actual"], ["commitment", "Open commitment"], ["budget", "Budget"]];
    const nearest = ranked[0];
    const position = (row) => row.over > 0n ? `${inr(row.over)} over budget` : `${inr(-row.over)} left`;
    return {
      title: "Budget utilisation", route: "budgets-period-close/budgets", params, axis: "INR",
      description: nearest ? `${nearest.label} has ${position(nearest)} · ${range}.` : range,
      none: "No budgets in this scope",
      series: series.map(([key, label]) => ({ key, label })),
      extraLink: { label: "Open this component", params: (key) => key === "used" ? null : {
        ...params, [dimension === "location" ? "locations" : "cost_centres"]: ranked.map((row) => row.code).join(","), component: key,
      } },
      points: (key) => ranked.map((row) => ({
        label: row.label, fullLabel: describe(row.label, position(row)), size: Number(row[key] < 0n ? -row[key] : row[key]) / 100,
        text: inr(row[key]), tone: key === "used" && row.over > 0n ? "danger" : undefined,
        params: { [dimension]: row.code, component: key === "used" ? undefined : key },
      })),
    };
  }

  function financeBlocks(tools) {
    const { get, today, locations, plantParams, allowed, runDate, dimension, month, me } = tools;
    const through = shift(runDate, 6);
    const due = { on: runDate, window: CASH_WINDOW, sort: "pay_by", eligibility: "eligible" };
    const dueRoute = allowed("payment.propose") ? "payments/due" : "payments";
    const runRoute = "payments/runs";
    const runParams = { filter: "in_progress", as_of: today, sort: "run_date" };
    const bankRoute = "payments/bank-verification";
    const bankParams = { filter: "pending" };
    const budgetRoute = "budgets-period-close/budgets";
    const budgetParams = { ...plantParams, dimension, sort: "overage" };
    let dueRead;
    let runRead;
    let bankRead;
    const paymentBuckets = () => dueRead ||= get(query("/api/payment-runs/due", { on: runDate, window: CASH_WINDOW }))
      .then(({ due: rows }) => dueBuckets(rows, runDate));

    const actionable = () => runRead ||= get("/api/payment-runs").then(async (rows) => {
      const candidates = rows.filter((row) => ["proposed", "approved", "file_generated"].includes(row.status));
      const runs = await details(candidates, (row) => get(`/api/payment-runs/${encodeURIComponent(row.id)}`));
      return runs.map((run) => ({ run, step: runAction(run, tools) })).filter(({ step }) => step);
    });

    const pendingBank = () => bankRead ||= get("/api/vendors").then(async (vendors) => {
      const rows = await details(vendors, async ({ id, name }) => {
        const { candidates } = await get(`/api/suppliers/${encodeURIComponent(id)}/bank-candidates`);
        return candidates.filter((row) => row.status === "pending").map((row) => ({ ...row, id, name }));
      });
      return rows.flat().sort((a, b) => byDate(a.submitted_at, b.submitted_at) || byID(a.candidate_id, b.candidate_id));
    });

    const budgets = async () => {
      const data = await get("/api/budgets/variance");
      const rows = dimension === "location" ? data.locations.filter((row) => !locations.length || locations.includes(row.location)) : data.rows;
      return { rows, params: { ...budgetParams, from: data.from, to: data.to }, range: `Fiscal year to date · ${data.from} to ${data.to}` };
    };

    return {
      "kpi-overdue": source("Overdue net payable", PAYMENT_READ, async () => {
        const amounts = await paymentBuckets();
        return metric("Overdue net payable", inr(amounts[0].total), dueRoute, { ...due, pay_bucket: "overdue" },
          { basis: "Current eligible balances with pay-by before the run date" });
      }),
      "kpi-through": source(`Net payable through ${dateText(through, true)}`, PAYMENT_READ, async () => {
        const amounts = await paymentBuckets();
        const total = amounts.filter((row) => row.inWeek).reduce((sum, row) => sum + row.total, 0n);
        return metric(`Net payable through ${dateText(through, true)}`, inr(total), dueRoute,
          { ...due, pay_bucket: "through", due_through: through }, { basis: "Current eligible balances · includes overdue and advances" });
      }),
      "kpi-runs": source("Payment runs needing action", PAYMENT_READ, async () =>
        metric("Payment runs needing action", (await actionable()).length, runRoute, runParams,
          { basis: "Waiting for approval, bank file or settlement" })),
      "kpi-bank": source("Bank details awaiting verification", BANK_READ, async () =>
        metric("Bank details awaiting verification", (await pendingBank()).length, bankRoute, bankParams,
          { basis: "Pending supplier bank submissions" })),
      runs: source("Payment runs needing action", PAYMENT_READ, async () => ({
        route: runRoute, params: runParams, none: "No runs waiting for approval, bank file or settlement",
        rows: (await actionable()).map(({ run, step }) => ({
          record: run.id, item: money(run.total), badge: step.state, tone: "info",
          reason: step.next, owner: step.owner, due: run.run_date, dueLabel: "Run",
          params: { id: run.id, step: step.next }, action: "Open run step",
        })),
      })),
      bank: source("Bank details awaiting verification", BANK_READ, async () => ({
        route: bankRoute, params: bankParams, none: "No pending supplier bank submissions",
        rows: (await pendingBank()).map((row) => ({
          record: row.id, item: describe(row.name, row.account_mask), badge: "Bank verification", tone: "info",
          reason: row.evidence_id ? "Verification evidence attached" : "Awaiting evidence", owner: "Finance", since: row.submitted_at,
          params: { id: row.id, candidate_id: row.candidate_id }, action: "Open supplier bank details",
        })),
      })),
      cash: source("Cash due by payment date", PAYMENT_READ, async () => cashChart(await paymentBuckets(), dueRoute, due)),
      budget: source("Budget utilisation", BUDGET_READ, async () => {
        const { rows, params, range } = await budgets();
        return budgetChart(rows, dimension, params, range);
      }),
      over: source("Budgets over limit", BUDGET_READ, async () => {
        const { rows, params, range } = await budgets();
        const ranked = rows.map((row) => ({ row, over: -paise(row.left) }))
          .sort((a, b) => byAmount(b.over, a.over) || byID(a.row[dimension], b.row[dimension]) || byID(a.row.gl_code, b.row.gl_code));
        const over = ranked.filter((entry) => entry.row.over);
        return {
          title: over.length ? "Budgets over limit" : "Budget headroom",
          description: describe(range, over.length ? "" : "No budgets over limit · smallest balances first"),
          route: budgetRoute, params: { ...params, filter: over.length ? "over_limit" : "headroom" }, none: "No budgets over limit",
          emptyPreview: "No budgets in this scope",
          rows: (over.length ? over : ranked).map(({ row, over: variance }) => ({
            record: row.gl_code, item: row.cost_centre_name || row[dimension],
            badge: over.length ? `${inr(variance)} over` : `${inr(-variance)} left`, tone: over.length ? "danger" : "info", work: Boolean(over.length),
            reason: describe(`${money(row.spent)} actual`, `${money(row.committed)} committed`, `${money(row.budget)} budget`), owner: "Finance",
            params: { [dimension]: row[dimension], gl_code: row.gl_code }, action: "Review budget variance",
          })),
        };
      }),
      close: source("Period close status", CLOSE_READ, async () => {
        const data = await get("/api/close/periods");
        const priority = { open: 0, future: 1, locked: 2, closed: 3 };
        const rows = data.periods.filter((row) => row.period <= month).sort((a, b) =>
          priority[a.status] - priority[b.status] || byID(b.period, a.period));
        const ownCode = `user:${me?.user_id}`;
        const directory = rows.some((row) => row.locked_by && row.locked_by !== ownCode && !row.locked_by_name) &&
          allowed("request.approve", "material.manage", "request.create")
          ? await get("/api/me/deputies").catch(() => null) : null;
        const names = new Map((directory?.people || []).map(({ code, name }) => [code, name]));
        const states = { future: "Month in progress", open: "Open", locked: "Budget locked", closed: "Closed" };
        return {
          title: "Period close status", description: `Company-wide · FY ${data.fy} · through ${month}`,
          route: "budgets-period-close/period-close", params: { tab: "month", fy: data.fy, through: month },
          none: "No periods ready to close", emptyPreview: "No periods in this fiscal year",
          rows: rows.map((row) => {
            const locker = row.locked_by_name || names.get(row.locked_by) ||
              (row.locked_by === ownCode ? me.display_name : "") || row.locked_by;
            const ready = row.status === "open" && row.period === data.can_lock;
            const lockNote = describe(locker && `Locked by ${locker}`, row.locked_at && stamp(row.locked_at));
            return {
              record: row.label,
              item: row.status === "closed" && row.grni_total != null ? `GRNI at close ${money(row.grni_total)}` : "",
              badge: states[row.status], tone: row.status === "open" ? "warning" : row.status === "closed" ? "success" : "info",
              work: ready,
              reason: row.status === "future" ? "Wait for month end" : row.status === "open" ? (ready ? "Finance can close" : "Review period close")
                : lockNote || row.reason,
              owner: "Finance", time: row.locked_at ? dateText(dayOf(row.locked_at), true) : "",
              params: { period: row.period }, action: "Open period close",
            };
          }),
        };
      }),
    };
  }

  const ERP_READ = ["admin.erp"];
  const JOB_READ = ["audit.view"];
  const READY_READ = ["admin.users", "admin.rules", "admin.settings", "audit.view"];
  const ADMIN_LAYOUT = {
    tiles: [["kpi-feeds", "attention"], ["kpi-jobs", "source"], ["kpi-refused", "orders"], ["kpi-ready", "quotes"]],
    work: [["feeds", "Feeds"], ["jobs", "Failed jobs"], ["readiness", "Readiness"]],
    charts: ["feedChart", "history"],
    support: ["latest"],
  };

  function outcome(run) {
    if (!run.finished_at) return { label: words(run.status) || "In progress", tone: "info" };
    if (run.status === "complete") {
      if (run.outcome_counts.rejected === 0) return { label: "Succeeded", tone: "success" };
      return { label: "Completed with refusals", tone: "warning" };
    }
    if (run.status === "failed") return { label: "Failed", tone: "danger" };
    if (run.status === "partial") return { label: "Partial", tone: "warning" };
    return { label: words(run.status), tone: "neutral" };
  }

  function syncChart(connections, route, params) {
    const hasIssue = (row) => ["failed", "partial"].includes(row.terminal[0]?.status);
    const shown = [...connections].sort((a, b) =>
      Number(hasIssue(b)) - Number(hasIssue(a)) || byID(a.name, b.name) || byID(a.id, b.id)).slice(0, 5);
    const series = shown.map((connection) => ({ key: String(connection.id), label: connection.name }));
    const selected = (key) => shown.find(({ id }) => String(id) === key);
    return {
      title: "Recent sync outcomes", route, params, series, axis: "Refused rows",
      description: (key) => {
        const connection = selected(key);
        const latest = connection?.terminal[0];
        return latest ? `${connection.name} last finished run: ${outcome(latest).label} · ${plural(latest.outcome_counts.rejected, "refused row")}.`
          : "Up to seven finished runs per connection.";
      },
      none: connections.length ? "No finished ERP sync runs" : "No ERP connections configured",
      points: (key) => {
        const connection = selected(key);
        return (connection?.terminal.slice(0, 7).reverse() || []).map((run) => {
          const { label, tone } = outcome(run);
          return {
            label: `Run ${run.id} · ${stamp(run.finished_at)}`, size: run.outcome_counts.rejected, tone,
            text: `${label} · ${run.outcome_counts.rejected}`, params: { id: run.id, connection_id: connection.id },
          };
        });
      },
    };
  }

  const FEED_STATES = [
    ["Update failed", "danger"], ["No data received", "info"], ["Update overdue", "danger"], ["Current", "success"],
  ];

  function feedChart({ conns, rows }, route, params) {
    const issues = rows.filter((row) => row.rank < 3).length;
    return {
      title: "ERP feeds by status", route, params, axis: "Feeds",
      description: issues ? `${plural(issues, "feed")} ${issues === 1 ? "needs" : "need"} attention across the selected connections.`
        : "Shows feeds with sync activity or a revised freshness policy.",
      none: conns.length ? "No feed observations reported" : "No ERP connections configured",
      points: () => rows.length ? FEED_STATES.map(([label, tone], index) => ({
        label, tone, size: rows.filter((row) => row.rank === index).length,
        params: { filter: index === 3 ? "" : "attention", state: label },
      })) : [],
    };
  }

  function feedRows(connection, feeds) {
    const latest = new Map();
    connection.terminal.forEach((run) => {
      Object.entries(run.entities || {}).forEach(([entity, report]) => {
        if (!latest.has(entity)) latest.set(entity, { report, at: run.finished_at });
      });
    });
    return feeds.filter((row) => row.tracked || row.revision > 1 || latest.has(row.entity)).map((row) => {
      const attempt = latest.get(row.entity);
      const failed = ["failed", "partial"].includes(attempt?.report.status) &&
        (!row.last_synced_at || Date.parse(attempt.at) >= Date.parse(row.last_synced_at));
      const state = failed ? "Update failed" : !row.last_synced_at ? "No data received" : row.stale ? "Update overdue" : "Current";
      return { ...row, connection, state, rank: failed ? 0 : !row.last_synced_at ? 1 : row.stale ? 2 : 3,
        ageFrom: row.last_synced_at || attempt?.at, details: failed ? attempt.report.reason : row.reason };
    });
  }

  function refusalComparison(connections, params) {
    const finished = connections.filter((connection) => connection.terminal.length);
    const latest = finished.map((connection) => connection.terminal[0]);
    const scope = (run) => Object.keys(run.entities || {}).sort().join(",");
    const prior = finished.map((connection, i) => {
      const dataset = scope(latest[i]);
      return dataset && connection.terminal.slice(1).find((run) => scope(run) === dataset &&
        run.policy_revision === latest[i].policy_revision);
    });
    const sum = (rows) => rows.reduce((total, run) => total + run.outcome_counts.rejected, 0);
    const current = sum(latest);
    const latestIds = latest.map((run) => run.id).join(",");
    const available = prior.length && prior.every(Boolean);
    const previous = available ? sum(prior) : null;
    const difference = current - (previous ?? 0);
    const drill = { ...params, filter: "refused", run_ids: latestIds };
    return { current, finished: finished.length, drill: latest.length === 1 ? { ...drill, id: latest[0].id } : drill, comparison: available ? {
      label: `${difference > 0 ? "+" : ""}${difference} vs previous comparable run${latest.length === 1 ? "" : "s"}`,
      latest: current, previous,
      params: { ...drill, compare: "runs", previous_run_ids: prior.map((run) => run.id).join(",") },
    } : null };
  }

  function adminBlocks(tools) {
    const { get, today, connection, setConnections, showStage, showExternalFreshness } = tools;
    const syncRoute = "integrations/erp";
    const jobRoute = "audit-jobs/failed-jobs";
    const readyRoute = "configuration/setup";
    const connectorParams = { connection_id: connection, as_of: today, tab: "integrations" };
    const feedParams = { ...connectorParams, section: "freshness", filter: "attention" };
    const syncParams = { ...connectorParams, section: "runs", sort: "latest" };
    const jobsParams = { kind: "job_failed", sort: "oldest" };
    let runRead;
    let feedRead;
    const inventory = () => get("/api/erp/connections").then((rows) => {
      setConnections(rows);
      return rows.filter((row) => !connection || String(row.id) === connection);
    });
    const runs = () => runRead ||= inventory().then((rows) => details(rows, async (row) => {
      const found = await get(query("/api/erp/runs", { connection_id: row.id, limit: 50 }));
      const sorted = unique(found, (run) => run.id).sort((a, b) => byDate(b.started_at, a.started_at) || byID(b.id, a.id));
      return { ...row, name: row.name || row.display_system, runs: sorted, terminal: sorted.filter((run) => run.finished_at)
        .sort((a, b) => byDate(b.finished_at, a.finished_at) || byID(b.id, a.id)) };
    }));
    const feeds = () => feedRead ||= inventory().then(async (conns) => {
      const [allFeeds, history] = await Promise.all([
        details(conns, (conn) => get(query("/api/erp/freshness", { connection_id: conn.id }))),
        runs().catch(() => []),
      ]);
      const latest = new Map(history.map((conn) => [conn.id, conn.terminal]));
      const rows = conns.flatMap((conn, i) => feedRows({
        ...conn, name: conn.name || conn.display_system, terminal: latest.get(conn.id) || [],
      }, allFeeds[i]));
      const oldest = rows.map((row) => row.last_synced_at).filter(Boolean).sort()[0];
      showExternalFreshness(oldest ? `${stamp(oldest)} · oldest reported feed` : conns.length ? "— no successful feed reported" : "— no connections");
      return { conns, rows: rows.sort((a, b) =>
        a.rank - b.rank || byDate(a.ageFrom, b.ageFrom) || byID(a.connection.id, b.connection.id) || byID(a.entity, b.entity)) };
    });
    const jobs = () => get("/api/exceptions?kind=job_failed").then((data) =>
      unique(data.rows, (row) => row.ref).sort((a, b) => byDate(a.since, b.since) || byID(a.ref, b.ref)));
    const readiness = () => get("/api/company/readiness").then((data) => {
      showStage(data.state);
      // Setup uses its own checks. Later stages show the full readiness report.
      const checks = data.checks.filter((row) => data.state !== "setup" || row.group === "setup");
      const blockers = checks.filter((row) => !row.ok && row.severity === "blocker");
      return { stage: data.state, checks, blockers };
    });

    return {
      "kpi-feeds": source("Feeds needing attention", ERP_READ, async () => {
        const { conns, rows } = await feeds();
        return metric("Feeds needing attention", rows.filter((row) => row.rank < 3).length, syncRoute, feedParams,
          { basis: conns.length ? "Feeds with sync activity or a revised freshness policy" : "No ERP connections configured" });
      }),
      "kpi-jobs": source("Open failed jobs", JOB_READ, async () =>
        metric("Open failed jobs", (await jobs()).length, jobRoute, jobsParams, { basis: "Unresolved background job cases" })),
      "kpi-refused": source(connection ? "Refused rows in latest run" : "Refused rows in latest runs", ERP_READ, async () => {
        const { current, finished, drill, comparison } = refusalComparison(await runs(), syncParams);
        return metric(connection ? "Refused rows in latest run" : "Refused rows in latest runs", current, syncRoute, drill,
          { comparison, basis: finished ? "Latest finished run per connection that has one" : "No finished ERP sync runs" });
      }),
      "kpi-ready": source("Readiness blockers", READY_READ, async () => {
        const { stage, checks, blockers } = await readiness();
        return metric("Readiness blockers", blockers.length, readyRoute, { stage, filter: "blockers" },
          { basis: `${words(stage)} · ${plural(checks.length, "check")} reported` });
      }),
      feeds: source("Data feed status", ERP_READ, async () => {
        const { conns, rows } = await feeds();
        const issues = rows.some((row) => row.rank < 3);
        return {
          route: syncRoute, params: { ...feedParams, filter: issues ? "attention" : "" },
          none: conns.length ? "No feed observations reported" : "No ERP connections configured",
          rows: rows.map((row) => ({
            record: words(row.label || row.entity), item: row.connection.name, badge: row.state,
            tone: FEED_STATES[row.rank][1], overdue: row.stale, since: row.ageFrom, contextOnly: row.rank === 3,
            reason: describe(row.details || (row.last_synced_at ? `Last successful sync ${stamp(row.last_synced_at)}` : "No successful sync"),
              `${row.threshold_hours} h threshold`), owner: "Administrator",
            params: { connection_id: row.connection.id, entity: row.entity, state: row.state }, action: "Inspect feed",
          })),
        };
      }),
      jobs: source("Failed jobs to review", JOB_READ, async () => ({
        route: jobRoute, params: jobsParams, none: "No unresolved failed jobs",
        rows: (await jobs()).map((row) => ({
          record: row.ref, badge: "Failed job", tone: "danger", reason: row.reason,
          owner: row.case?.assignee_name || row.owner, due: row.case?.due_at, overdue: row.case?.overdue,
          ageDays: row.age_days, ageUnit: "working day", since: row.since,
          params: { taskId: row.task_id, ref: row.ref }, action: "Review job",
        })),
      })),
      latest: source("Latest sync result", ERP_READ, async () => {
        const latest = (await runs()).map((conn) => {
          const run = conn.runs[0];
          const previousSuccess = conn.terminal.find((item) => item.status === "complete" && item.outcome_counts?.rejected === 0);
          return { run, last: previousSuccess?.finished_at, conn };
        }).sort((a, b) => (b.run?.started_at || "").localeCompare(a.run?.started_at || "") || byID(b.run?.id || 0, a.run?.id || 0));
        return {
          title: "Latest sync result", route: syncRoute, params: syncParams, none: "No ERP connections configured",
          rows: latest.map(({ run, last, conn }) => {
            const result = run ? outcome(run) : { label: "No sync attempts", tone: "neutral" };
            return {
              record: run ? `Run ${run.id}` : conn.name, item: run ? conn.name : "", badge: result.label, tone: result.tone,
              reason: describe(plural(run?.outcome_counts.rejected ?? 0, "refused row"),
                last ? (last === run?.finished_at ? "Latest success" : `Last success ${stamp(last)}`) : "No successful run"),
              time: run ? stamp(run.finished_at || run.started_at) : "",
              params: { id: run?.id, connection_id: conn.id }, action: run ? "Open sync run" : "Open connection",
            };
          }),
        };
      }),
      feedChart: source("ERP feeds by status", ERP_READ, async () => feedChart(await feeds(), syncRoute, feedParams)),
      history: source("Recent sync outcomes", ERP_READ, async () => syncChart(await runs(), syncRoute, syncParams)),
      readiness: source("Readiness checks", READY_READ, async () => {
        const { stage, checks, blockers } = await readiness();
        const rows = blockers.length ? blockers : [...checks].sort((a, b) => Number(a.ok) - Number(b.ok));
        return {
          route: readyRoute, params: { stage, filter: blockers.length ? "blockers" : "" }, none: "No readiness checks reported",
          rows: rows.map((row) => ({
            record: row.title, item: words(row.group), badge: row.ok ? "Passed" : words(row.severity),
            reason: row.ok ? "Readiness check passed" : row.problems.join(" · "), owner: "Administrator",
            tone: row.ok ? "success" : row.severity === "blocker" ? "danger" : "warning", contextOnly: row.ok,
            params: { check: row.code, group: row.group }, action: "Open setup check",
          })),
        };
      }),
    };
  }

  RoleDashboards.register("ap", { title: TITLES.ap, render: (host, ctx) => render(host, ctx, "ap", AP_LAYOUT, apBlocks) });
  RoleDashboards.register("finance", { title: TITLES.finance, render: (host, ctx) => render(host, ctx, "finance", FINANCE_LAYOUT, financeBlocks) });
  RoleDashboards.register("admin", { title: TITLES.admin, render: (host, ctx) => render(host, ctx, "admin", ADMIN_LAYOUT, adminBlocks) });
})();
