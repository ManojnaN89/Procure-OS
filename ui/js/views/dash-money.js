/* Accounts payable, Finance and Administration dashboards. */
(function () {
  const esc = escapeHtml;
  const TITLES = { ap: "Accounts Payable Dashboard", finance: "Finance Dashboard",
    payment_preparer: "Payment Preparer Dashboard", admin: "Administration Dashboard" };
  const handlesPayments = (role) => role === "finance" || role === "payment_preparer";
  const INR = new Intl.NumberFormat("en-IN");
  const dateText = (day) => DashKit.date(day);
  const monthText = (month) => UI.month(month);
  const stamp = (value) => DashKit.dateTime(value);
  const words = (value) => String(value || "").replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase());
  const personName = (value) => DashKit.person(value);
  const byDate = (a, b) => (a || "9999-99-99").localeCompare(b || "9999-99-99");
  const byID = (a, b) => String(a).localeCompare(String(b), "en", { numeric: true });
  const byAmount = (a, b) => a < b ? -1 : a > b ? 1 : 0;
  const unique = (rows, key) => [...new Map(rows.map((row) => [key(row), row])).values()];
  const describe = (...parts) => parts.filter(Boolean).join(" · ");
  const DAY = 86_400_000;
  const shift = (day, days) => new Date(Date.parse(day) + days * DAY).toISOString().slice(0, 10);
  const isDate = (value) => /^\d{4}-\d{2}-\d{2}$/.test(value) && Number.isFinite(Date.parse(value));
  const periods = [[0, "Today only"], [7, "7 days ago"], [30, "30 days ago"]];
  const inr = (amount) => DashKit.inr(amount, false);
  const money = (amount) => DashKit.inr(amount == null || String(amount).trim() === "" ? null : paise(amount));
  const remembered = new Map();

  // The API sends net amounts as decimal strings. Aggregate and sort using integer paise.
  function paise(value) {
    const [whole, fraction = ""] = String(value).split(".");
    const amount = BigInt(whole.replace("-", "")) * 100n + BigInt(fraction.padEnd(2, "0").slice(0, 2));
    return whole.startsWith("-") ? -amount : amount;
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

  const select = (label, name, choices, value) => UI.filterSelect({ label, name, options: choices, value, places: name === "plant" });
  const actionLink = (label, href) => `<a class="dash-text-link" href="${esc(href)}">${esc(label)}</a>`;
  const source = (title, grants, load) => ({ title, grants, load });
  const metric = (label, value, route, params, { info, comparison, compact } = {}) =>
    ({ label, value, route, params, info, comparison, compact });

  const dayInIndia = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" });
  const dayOf = (value) => value?.length > 10 ? dayInIndia.format(new Date(value)) : value;

  function rowTiming(row, today) {
    const due = dayOf(row.due);
    const remaining = due ? (Date.parse(due) - Date.parse(today)) / DAY : null;
    const since = dayOf(row.since);
    const waited = row.ageDays ?? (since ? Math.max(0, (Date.parse(today) - Date.parse(since)) / DAY) : null);
    const overdue = row.overdue || (remaining != null && remaining < 0);
    const soon = remaining != null && remaining <= 2;
    const time = row.time || (waited == null ? "" : waited === 0 ? "Today" :
      plural(waited, row.ageDays == null ? "day" : row.ageUnit || "day"));
    return { ...row, due, today, overdue, time,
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

  /** The words of a row's one button: the standard verbs of the Finance lists; everything else is Review (View when it is not work). */
  const FIN_VERBS = ["Review", "View", "Match", "Add to run", "Verify", "Confirm"];
  const plain = (value) => value == null ? "" : String(value);
  function stepVerb(row) {
    const verb = /^(Verify|Confirm|Match)\b/.exec(row.action || "")?.[1];
    return verb || (row.contextOnly || row.work === false ? "View" : "Review");
  }

  /** A pre-formatted rupee text ("₹1,23,456.50") back to a decimal string, so the list shows it with paise. */
  const rawMoney = (value) => /^-?₹[\d,]+(?:\.\d{1,2})?$/.test(plain(value).trim()) ? plain(value).trim().replace(/[₹,]/g, "") : null;

  /** The status of a row: plain words, a chip only when someone must act (a hold or an overdue item). */
  function rowStatus(row) {
    const hold = ["danger", "red"].includes(row.tone) || Boolean(row.overdue);
    // `act`: the row waits for this person (a run to approve, an account to verify): a chip, not a red one
    return FinKit.status(row.badge || (row.overdue ? "Overdue" : ""), { act: hold || Boolean(row.act), tone: hold ? "blocked" : "waiting",
      reason: row.time ? `Waiting ${row.time}` : "" });
  }

  /** A work queue as the standard work list: one Next step button per row; the same table on every queue. */
  function queueList(queue, href, { limit, viewAllHref } = {}) {
    const all = (queue.rows || []).map((row) => ({ ...row, href: href(row.route || queue.route, { ...queue.params, ...row.params }) }));
    if (!all.length) return DashKit.workList({ rows: [], error: queue.error, empty: queue.none || "No work in this queue" });
    const rows = limit ? all.slice(0, limit) : all;
    const hasMoney = rows.some((row) => row.amount != null && row.amount !== "");
    const table = UI.dataTable({
      label: UI.sentenceCase(queue.title || queue.label || "Work"), worklist: true, empty: queue.none || "No work in this queue",
      columns: [{ key: "no", label: "Number", type: "doc" }, { key: "item", label: "Item", sort: false },
        { key: "due", label: "Due", type: "date" }, { key: "status", label: "Status", type: "status" },
        ...(hasMoney ? [{ key: "amount", label: "Amount", type: "money" }] : []), UI.nextStepColumn()],
      rows: rows.map((row, index) => {
        const raw = rawMoney(row.amount);
        const what = describe(plain(row.item) || plain(row.counterparty), plain(row.reason));
        return { key: plain(row.record || index), values: { due: row.due || "" },
          cells: { no: UI.documentNumber(row.record || "—", { showType: false }), item: UI.tableText(what || "—", "", what),
            due: /^\d{4}-\d{2}-\d{2}$/.test(plain(row.due)) ? row.due : "—", status: rowStatus(row),
            amount: raw ? UI.listMoney(raw) : esc(plain(row.amount) || "—"),
            actions: FinKit.step(stepVerb(row), /^#\//.test(row.href || "") ? { href: row.href } : {}) } };
      }),
    });
    const foot = /^#\//.test(viewAllHref || "")
      ? `<div class="dash-list-foot"><a class="dash-text-link" href="${esc(viewAllHref)}">View all (${INR.format(all.length)})</a></div>` : "";
    return `<div data-money-table>${table}</div>${foot}`;
  }

  function figureCard(data, href, tone) {
    const value = typeof data.value === "number" ? INR.format(data.value) : data.value;
    const comparison = data.comparison;
    return DashKit.figure({ label: data.label || data.title, value: data.error ? null : value, tone,
      href: data.route && href(data.route, data.params), info: data.info, sub: data.compact ? "" : data.info,
      delta: comparison?.label, deltaHref: comparison ? href(data.route, comparison.params) : "",
      status: data.error ? (data.error.status === 403 ? "Access restricted" : "Could not load") : "" });
  }

  function chartExtraLink(chart, choice, href) {
    const params = chart.extraLink?.params(choice);
    return params ? actionLink(chart.extraLink.label, href(chart.route, params)) : "";
  }

  function chartPlot(chart, choice, href) {
    const series = chart.series?.find((item) => item.key === choice);
    const axis = series?.axis || chart.axis;
    const currency = series?.currency ?? chart.currency;
    const points = (chart.points?.(choice) || []).map(({ params, ...point }) => ({
      ...point, href: point.href === false ? "" : href(chart.route, { ...chart.params, ...params }), text: point.text ?? INR.format(point.size),
    }));
    if (chart.weekly || chart.svg) {
      return (chart.weekly ? Charts.bar : Charts.hbar)({ title: chart.title,
        points: points.map((point) => ({ label: point.label, fullLabel: point.fullLabel, value: point.value ?? point.size, tone: point.tone })),
        format: currency || chart.weekly ? (value) => UI.wholeMoney(value) : undefined });
    }
    if (points.length && chart.labelledBars) return labelPlot(points, chart.previewLimit);
    const markup = DashKit.chart({ ...chart, axis, points, empty: chart.none || "No records to chart" });
    // The chart helper wraps its plot in a section. Use that plot in the section with header controls.
    const headerEnd = "</header>";
    return markup.slice(markup.indexOf(headerEnd) + headerEnd.length, markup.lastIndexOf("</section>"))
      .replace(/(<div class="dash-bar-ticks">)([\s\S]*?)<\/div>/, (markup, start, ticks) =>
        currency ? start + ticks.replaceAll("<span>", "<span>₹") + "</div>" : markup)
      .replace(/<strong class="dash-mark-value">((?:₹)?0)<\/strong>/g, '<strong class="dash-mark-value money-zero">$1</strong>');
  }

  function labelPlot(points, limit) {
    const max = Math.max(1, ...points.map((point) => point.size));
    return Dashboard.bars(points.map((point) => ({ label: point.label, value: point.text, fill: point.size * 100 / max,
      tone: point.tone || "primary", href: point.href, title: point.fullLabel })), { limit });
  }

  function chartCard(key, chart, href, selections, showPicker, secondary) {
    const series = chart.series || [];
    const choice = series.some((item) => item.key === selections[key]) ? selections[key] : series[0]?.key;
    const choices = showPicker && series.length > 1 ? `<form data-money-chart="${key}">${UI.filterSelect({ label: "Group by", name: "breakdown",
      options: series.map((item) => [item.key, item.label]), value: choice })}</form>` : "";
    const links = `<span data-money-chart-link="${key}">${chartExtraLink(chart, choice, href)}</span>` +
      (chart.route ? actionLink("Open list", href(chart.route, chart.params)) : "");
    const controls = choices || chart.route && !secondary ? `<div class="dash-header-form money-chart-controls">${choices}
      ${secondary ? "" : links}</div>` : "";
    const footer = secondary && (choices || chart.route) ? `<div class="dash-card-links money-chart-controls">${links}</div>` : "";
    return DashKit.section({ title: UI.sentenceCase(chart.title), info: chart.info, controls, secondary,
      body: `<div class="money-plot" data-money-plot="${key}">${chartPlot(chart, choice, href)}</div>${footer}` });
  }

  function header(role, today, locations, state, allowed, workViews, me) {
    const actions = role === "ap" && allowed("invoice.book") ? UI.pageActions(
      '<a class="btn btn-primary" href="#/invoices?tab=drafts">Upload invoices</a>',
      '<a class="btn" href="#/invoices/new">Enter manually</a>') :
      handlesPayments(role) ? UI.pageActions(allowed("payment.propose") ? '<a class="btn btn-primary" href="#/payments/due">Propose payment run</a>' : "",
        allowed("payment.view", "payment.propose") ? '<a class="btn" href="#/payments/runs" data-dash-bank-import>Payment runs</a>' : "",
        allowed("supplier.verify_bank") ? '<a class="btn" href="#/supplier-checks?tab=bank">Bank account checks</a>' : "") : "";
    return `<header class="dash-header page-header">${role === "admin" ? `<h1>${UI.sentenceCase(TITLES[role])}</h1>` :
      Dashboard.heading(me, today, TITLES[role], null, state.plant || (locations.length === 1 ? locations[0] : ""))}${actions}</header>`;
  }

  function dashboardFilters(role, today, locations, state, allowed, workViews) {
    const [year, month] = today.split("-").map(Number);
    const months = Array.from({ length: (month + 8) % 12 + 1 }, (_, index) => {
      const value = new Date(Date.UTC(year, month - 1 - index, 1)).toISOString().slice(0, 7);
      return [value, monthText(value)];
    });
    const workView = workViews.length > 1
      ? select("Work view", "workView", workViews.map((key) => [key, WorkViews.label(key)]), role) : "";
    const plant = locations.length > 1 && role !== "admin" ? select("Plant", "plant",
      [["", "All plants"], ...locations.map((place) => [place, place])], state.plant) : "";
    const dates = handlesPayments(role) ? `${UI.filterDateField({ label: "Payment run date", name: "runDate", value: state.runDate })}
      ${allowed("payment.view") ? select("Close through month", "month", months, state.month) : ""}
      ${allowed("budget.view") && !locations.length ? select("Budget dimension", "dimension",
        [["cost_centre", "Cost centres"], ["location", "Sites"]], state.dimension) : ""}` : "";
    const receipts = role === "ap" && allowed("invoice.view") ? select("Compare receipts", "period", periods, state.period) : "";
    const connections = role === "admin" && allowed("admin.erp")
      ? '<div hidden data-money-connections><label>Connection<select name="connection"></select></label></div>' : "";
    const fields = workView + plant + dates + receipts + connections;
    return fields || handlesPayments(role) ? Dashboard.filters(fields + (handlesPayments(role) ? '<div data-money-breakdowns></div>' : ""),
      "data-money-filters") : "";
  }

  function installStyles() {
    if (document.getElementById("money-dashboard-styles")) return;
    const style = document.createElement("style");
    style.id = "money-dashboard-styles";
    style.textContent = `
      .money-dashboard .dash-header-form input { color:var(--dash-text); background:var(--dash-surface); border-color:var(--dash-control); }
      .money-dashboard .suite-buyer-side > .dash-slot { grid-column: auto; }
      .money-dashboard .money-work-controls { display: flex; flex-wrap: wrap; gap: var(--space-2); align-items: center; }
      .money-dashboard .dash-section-head:has(> .money-chart-controls) > div:first-child { flex:1 1 9rem; }
      .money-dashboard .money-chart-controls select { max-inline-size:min(100%, 13rem); }
      .money-dashboard .money-chart-controls > span:empty { display:none; }
      .money-dashboard [data-money-breakdowns]:not(:empty) { display: grid; gap: var(--space-3); }
      .money-dashboard [data-money-breakdowns]:empty { display: none; }
      .money-dashboard [data-money-card="kpi-grni"] :is(.kpi-main, .kpi-delta) { text-decoration: none; }
      .money-dashboard .money-work-links { padding-inline:var(--dash-inset); }
      .money-dashboard .money-plot { --dash-chart-2:var(--dash-chart-4); --dash-chart-3:var(--dash-chart-5); }
      .money-dashboard .dash-section:has(.dash-empty):not(:has(.dash-row, .dash-mark)) { height:auto; }
      .money-dashboard .dash-mark-value { font-variant-numeric:tabular-nums; white-space:nowrap; }
      .money-dashboard .dash-bar-label { overflow:hidden; white-space:nowrap; text-overflow:ellipsis; }
      .money-dashboard .dash-bar-ticks > span:not(:first-child):not(:last-child) { display:none; }
      .money-dashboard .dash-mark > .money-zero { visibility:hidden; }
      .money-dashboard .dash-chart-summary .money-zero { display:none; }
      .money-dashboard .dash-bars > .dash-mark:has(> .money-zero) { min-height:24px; }
      .money-dashboard .dash-mark:has(> .money-zero) > .dash-bar-track { visibility:hidden; }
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
    const params = Router.context?.params || {};
    for (const key of Object.keys(state)) if (params[`money_${key}`] != null) state[key] = params[`money_${key}`];
    if (!locations.includes(state.plant)) state.plant = "";
    if (locations.length) state.dimension = "location";
    const allowed = (...permissions) => permissions.some((permission) => ctx.me?.permissions?.includes(permission));
    const workViews = typeof WorkViews === "undefined" ? [] : WorkViews.keys();
    const fullQueue = typeof Router !== "undefined" ? Router.context?.params?.money_work : "";
    let active = params.money_filter || fullQueue || previous?.active || (role === "ap" ? "blocked" : "all");
    let activeBlock = params.money_block || "";
    const selections = { ...previous?.selections };
    for (const [key, value] of Object.entries(params)) {
      if (key.startsWith("money_chart_")) selections[key.slice("money_chart_".length)] = value;
    }
    const remember = () => remembered.set(identity, { day: today, filters: { ...state }, active, selections: { ...selections }, scroll: window.scrollY });
    const featured = role === "ap" ? ["drafts"] : [];
    const aside = role === "ap" ? ["reasons"] : role === "finance" ? ["budget"] : [];
    const moved = [...featured, ...aside];
    const secondary = (key) => !featured.includes(key) && key;
    const related = fullQueue ? [] : [...layout.charts.filter((key) => !moved.includes(key)).map((id) => [id, 6]),
      ...layout.support.filter((key) => !moved.includes(key)).map((id) => [id, layout.support.length === 1 ? 12 : 6])];
    const slot = ([id, span]) => `<div class="dash-slot" data-dash-span="${span}" data-money-card="${id}"
      style="--dash-span:${span}">${UI.skeletonRows(2)}</div>`;
    host.classList.add("dash-kit", "money-dashboard");
    const work = slot(["work", 12]);
    const columns = role === "admin" ? work : `<div class="dash-slot suite-buyer-columns"><div class="dashboard-stack">
      ${work}${featured.map((key) => slot([key, 12])).join("")}</div>
      <div class="suite-buyer-side"><div data-dashboard-recommendations></div>${aside.map((key) => slot([key, 12])).join("")}</div></div>`;
    const supporting = related.map(slot).join("");
    host.innerHTML = header(role, today, locations, state, allowed, workViews, ctx.me) +
      `<div class="dash-grid">${fullQueue ? work : `<div class="dash-slot" data-money-figures>${UI.skeletonRows(2)}</div>
        ${columns}${handlesPayments(role) ? supporting : DashKit.related(supporting)}`}</div>`;
    ctx.mountInsights?.();
    const slots = new Map([...host.querySelectorAll("[data-money-card]")].map((slot) => [slot.dataset.moneyCard, slot]));
    const filterMarkup = document.createElement("template");
    filterMarkup.innerHTML = dashboardFilters(role, today, locations, state, allowed, workViews);
    const filterMenu = filterMarkup.content.firstElementChild;
    const connections = filterMenu?.querySelector("[data-money-connections]");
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
      const controls = `<div class="money-work-controls">${filters}
        ${role === "ap" ? `<details class="suite-overflow" data-money-reason-menu hidden><summary class="btn btn-sm">Block reasons</summary>
          <div class="suite-overflow-body" data-money-block-reasons></div></details>` : ""}
        <span data-money-filter-slot></span>${fullQueue ? actionLink("Back to dashboard", href("dashboard")) : ""}</div>`;
      slots.get("work").innerHTML = DashKit.section({ title: "Needs you now", emphasis: true, controls,
        info: role === "ap" ? "Invoices on hold, drafts, receipts and the GST credit check" : "",
        body: `<div data-money-work aria-live="polite"></div><div class="money-work-links"${fullQueue ? "" : " hidden"}>
          <span data-money-work-register></span>${fullQueue ? "<div data-money-work-controls></div>" : ""}</div>` });
      if (filterMenu) slots.get("work").querySelector("[data-money-filter-slot]").replaceWith(filterMenu);
      paintWorkRows();
    }

    function paintWorkRows() {
      const group = groups.find(({ key }) => key === active);
      const work = slots.get("work");
      let shown = group;
      const reasonFilters = work.querySelector("[data-money-block-reasons]");
      if (reasonFilters) {
        const menu = reasonFilters.closest("[data-money-reason-menu]");
        menu.hidden = active !== "blocked" || !group.rows.length;
        if (!menu.hidden) {
          const reasons = Map.groupBy(group.rows, (row) => row.badge);
          if (!reasons.has(activeBlock)) activeBlock = "";
          reasonFilters.innerHTML = UI.filterChips({ label: "Block reasons", items: [
            { key: "block/", label: "All reasons", count: group.rows.length, active: !activeBlock },
            ...[...reasons].map(([label, rows]) => ({ key: "block/" + label, label, count: rows.length, active: activeBlock === label })),
          ] });
          if (activeBlock) shown = { ...group, rows: reasons.get(activeBlock) };
        }
      }
      work.querySelector("[data-money-work]").innerHTML = queueList(shown, href, {
        limit: fullQueue ? 0 : 8,
        viewAllHref: fullQueue ? "" : href("dashboard", { money_work: active, money_block: activeBlock || undefined }),
      });
      if (work.querySelector("[data-suite-table]")) UI.bindTable(work.querySelector("[data-money-work]"));
      if (fullQueue) {
        work.querySelector("[data-money-work-register]").innerHTML = group.route
          ? actionLink("Open list", href(group.route, group.params)) : "";
        const controls = work.querySelector("[data-money-work-controls]");
        controls.innerHTML = group.controls || "";
        bindSupportFilters(controls);
      }
    }

    async function refresh() {
      const serial = ++generation;
      const selected = { ...state };
      const loc = selected.plant ? [selected.plant] : locations;
      const plantParams = loc.length > 1 ? { locations: loc.join(",") } : loc.length ? { location: loc[0] } : {};
      const reads = new Map();
      targets = new Map();

      const get = (path) => {
        if (!reads.has(path)) {
          reads.set(path, Promise.resolve().then(() => ctx.api.getJSON(path)));
        }
        return reads.get(path);
      };
      const tools = {
        ...selected, today, locations: loc, plantParams, allowed, get, me: ctx.me,
        setConnections(rows) {
          if (serial !== generation || !connections) return;
          connections.hidden = rows.length < 2;
          connections.querySelector("select").innerHTML = options([["", "All connections"], ...rows.map((row) =>
            [row.id, row.name || row.display_system])], selected.connection);
        },
      };

      for (const [key, slot] of slots) if (key !== "work" || !model) slot.innerHTML = UI.loadingState(2);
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

      host.querySelector("[data-money-figures]").innerHTML = DashKit.figures(layout.tiles.filter((key) => model[key]).map((key) => {
        const ppv = role === "finance" && key === "kpi-runs" && model.ppv?.has_data;
        const figure = ppv ? DashKit.tile(PriceVariance.tile(model.ppv)) : figureCard(model[key], href, layout.tones?.[key]);
        return `<div data-money-card="${key}">${figure}</div>`;
      }));
      const heading = host.querySelector(".dash-identity");
      if (heading) heading.outerHTML = Dashboard.heading(ctx.me, today, TITLES[role], null, selected.plant || (locations.length === 1 ? locations[0] : ""));
      const importAction = host.querySelector("[data-dash-bank-import]");
      if (importAction) {
        const importRun = allowed("payment.propose") && model.runs?.statementRun;
        importAction.href = importRun ? href("payments/runs", { id: importRun }) : "#/payments/runs";
        importAction.textContent = importRun ? "Import bank statement" : "Payment runs";
      }
      for (const key of layout.charts) {
        const slot = slots.get(key);
        const chart = model[key];
        slot.hidden = !chart;
        if (!chart) continue;
        slot.innerHTML = chartCard(key, chart, href, selections, !handlesPayments(role), secondary(key));
        const group = slot.querySelector("[data-money-chart]");
        const plot = slot.querySelector("[data-money-plot]");
        if (group) UI.bindFilters(group, {
          panel: plot,
          onChange: ({ breakdown }) => {
            selections[key] = breakdown;
            Router.rememberFilters({ [`money_chart_${key}`]: breakdown });
            remember();
            plot.innerHTML = chartPlot(chart, breakdown, href);
            slot.querySelector("[data-money-chart-link]").innerHTML = chartExtraLink(chart, breakdown, href);
          },
        });
      }
      const breakdowns = filterMenu?.querySelector("[data-money-breakdowns]");
      if (breakdowns) breakdowns.innerHTML = layout.charts.map((key) => {
        const chart = model[key];
        if (!chart?.series || chart.series.length < 2) return "";
        return select(key === "budget" ? "Budget measure" : "Payment type", "chart_" + key,
          chart.series.map(({ key, label }) => [key, label]), selections[key] || chart.series[0].key);
      }).join("");
      for (const key of [...layout.support, ...featured.filter((key) => !layout.charts.includes(key))]) {
        const queue = model[key];
        if (queue) {
          const viewAllHref = queue.route && href(queue.route, queue.params);
          const controls = (queue.controls || "") + (viewAllHref && !queue.rows?.length ? actionLink("Open list", viewAllHref) : "");
          const slot = slots.get(key);
          slot.hidden = false;
          slot.innerHTML = DashKit.section({ title: key === "drafts" ? "Invoice drafts to check" : UI.sentenceCase(queue.title), info: queue.info, controls, secondary: secondary(key),
            body: queueList({ ...queue, none: queue.emptyPreview || queue.none, rows: (queue.rows || []).map((row) => rowTiming(row, today)) },
              href, { limit: 5, viewAllHref }) });
          bindSupportFilters(slot);
          if (slot.querySelector("[data-suite-table]")) UI.bindTable(slot);
        } else slots.get(key).hidden = true;
      }
    }

    UI.bindFilterChips(host, (key) => {
      if (key.startsWith("block/")) {
        activeBlock = key.slice(6);
        Router.rememberFilters({ money_block: activeBlock || null });
        paintWorkRows();
        [...host.querySelectorAll("[data-money-block-reasons] button")].find((button) => button.dataset.filterKey === key)?.focus({ preventScroll: true });
        return;
      }
      active = key;
      remember();
      Router.rememberFilters({ money_filter: active });
      paintWorkRows();
    });
    host.addEventListener("click", (event) => {
      if (DashKit.preview(event, host)) return;
      const anchor = event.target.closest('a[href^="#/"]');
      const target = targets.get(anchor?.getAttribute("href"));
      if (!target || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      remember();
      ctx.openRoute(...target);
    });
    function updateFilter(_, { field }) {
      const key = field.name;
      const value = key === "runDate" ? UI.filterDate(field.value) : field.value;
      if (key === "workView" && workViews.includes(value)) {
        WorkViews.select(value);
        if (typeof TopBar !== "undefined") TopBar.workViews();
        ctx.openRoute("dashboard", {});
        return;
      }
      if (handlesPayments(role) && key.startsWith("chart_")) {
        const chartKey = key.slice(6);
        const chart = model?.[chartKey];
        if (!chart?.series?.some((entry) => entry.key === value)) return;
        selections[chartKey] = value;
        Router.rememberFilters({ ["money_" + key]: value });
        remember();
        slots.get(chartKey).innerHTML = chartCard(chartKey, chart, href, selections, false, secondary(chartKey));
        return;
      }
      if (!Object.hasOwn(state, key) || state[key] === value) return;
      if (key === "runDate" && !isDate(value)) return;
      if (key === "month" && !/^\d{4}-\d{2}$/.test(value)) return;
      state[key] = value;
      Router.rememberFilters({ [`money_${key}`]: value });
      remember();
      return refresh();
    }

    function bindSupportFilters(root) {
      const form = root.querySelector("[data-money-support-filters]");
      if (form) UI.bindFilters(form, { panel: root, onChange: updateFilter });
    }

    if (filterMenu) UI.bindFilters(filterMenu.querySelector("[data-money-filters]"), {
      panel: host.querySelector(".dash-grid"), onChange: updateFilter,
    });

    await refresh();
    if (host.isConnected && previous?.scroll && !fullQueue) window.scrollTo(0, previous.scroll);
  }

  const INVOICE_READ = ["invoice.view", "invoice.book", "invoice.match", "invoice.approve"];
  const DRAFT_READ = ["invoice.view", "invoice.book"];
  const AP_LAYOUT = {
    tiles: ["kpi-match", "kpi-blocked", "kpi-email", "kpi-touchless", "kpi-drafts", "kpi-grni"],
    tones: { "kpi-match": "teal", "kpi-blocked": "red", "kpi-email": "violet", "kpi-touchless": "amber", "kpi-drafts": "violet", "kpi-grni": "amber" },
    work: [["blocked", "On hold"], ["drafts", "Drafts"], ["match", "To check"], ["receipts", "Receipts"], ["gst", "GST credit check"]],
    charts: ["reasons", "age"],
    support: ["gst"],
  };
  const INVOICE_REASONS = {
    duplicate: "Duplicate", match: "Match discrepancy", tax: "Tax discrepancy",
    price_variance: "Price variance", qty_over_received: "Quantity exceeds receipts", service_not_confirmed: "Service confirmation missing",
    irn_missing: "Invoice reference number missing", gstin_mismatch: "GSTIN mismatch", tax_not_allowed: "GST charged by an ineligible supplier",
    tax_head: "Incorrect tax split", gst_mismatch: "GST mismatch", arithmetic_mismatch: "Invoice arithmetic discrepancy",
  };
  const GST_OUTCOMES = { differs: "Values differ", gstin_differs: "GSTIN differs", only_2b: "Only on the GST statement", only_books: "Only in books", duplicate: "Duplicate" };
  const BLOCK_COHORTS = ["Due today or overdue", "Due later", "Undated"];
  const BLOCK_FILTERS = ["due", "later", "undated"];
  const GRNI_ROUTE = "reconciliation/grni";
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
    return {
      title: "Received, not invoiced, by age", route: GRNI_ROUTE, params,
      info: "Age starts at the oldest uninvoiced receipt on each order line.",
      series: [{ key: "value", label: "Amount before tax", axis: "Amount before tax", currency: true },
        { key: "count", label: "Order lines", axis: "Order lines" }],
      points: (key) => buckets.map((row) => ({
        label: row.label, size: key === "count" ? row.count : Number(row.value) / 100,
        text: key === "count" ? INR.format(row.count) : inr(row.value), params: { age: row.label },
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
    return {
      title: "Blocks by reason", route: "invoices", params, axis: "Invoices", labelledBars: true,
      info: "An invoice can appear under more than one reason.",
      none: "No current invoice blocks",
      series: [{ key: "all", label: "All due dates" },
        ...BLOCK_FILTERS.map((key, index) => ({ key, label: BLOCK_COHORTS[index] }))],
      extraLink: { label: "Open due-date group", params: (key) => key === "all" ? null :
        { ...params, reasons, due_state: key } },
      points: (key) => shown.map(({ reason, counts, total }) => {
        const index = BLOCK_FILTERS.indexOf(key);
        return {
          label: labelFor(reason), size: index < 0 ? total : counts[index], tone: "danger",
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
          rows.push({ our_invoice_no: row.invoice, doc_date: row.date, supplier_gstin: row.supplier_gstin,
            outcome: "only_books", reason: "Invoice not on the GST statement" });
        }
      }
      return rows.map((row) => ({ ...row, buyerGstin: entry.gstin, importId: entry.id }));
    }) : [(await get(query("/api/gst/not-in-2b", { as_of: today }))).map((row) => ({
      our_invoice_no: row.invoice, doc_date: row.date, supplier_gstin: row.supplier_gstin,
      buyerGstin: row.gstin, outcome: "only_books",
    }))];
    return {
      title: FinKit.label("gst_credit"), info: FinKit.hint("gst_credit"),
      route: "reconciliation/gstr2b", params: { tab: "gst", period, filter: "differences" },
      controls: periods.length > 1 ? `<form class="dash-header-form" data-money-support-filters>${select("GST period", "gstPeriod", periods.map((value) => [value, monthText(value)]), period)}</form>` : "",
      none: period ? "No exceptions in this tax period" : "No book invoices awaiting comparison",
      rows: exceptions.flat().sort((a, b) => byDate(a.doc_date, b.doc_date) || byID(a.our_invoice_no || a.doc_no, b.our_invoice_no || b.doc_no)).map((row) => ({
        record: row.our_invoice_no || row.doc_no, item: "Invoice", documentType: "Invoice", counterparty: row.supplier_gstin,
        badge: GST_OUTCOMES[row.outcome] || words(row.outcome), tone: period ? "warning" : "info",
        reason: describe(row.reason || (!period ? "GST statement not uploaded" : ""), monthText(period || row.doc_date.slice(0, 7))),
        owner: "Accounts payable", since: row.doc_date, contextOnly: !period,
        params: { importId: row.importId, gstin: row.buyerGstin, outcome: row.outcome, invoice: row.our_invoice_no || row.doc_no },
        action: "Match",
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
    // an invoice only waiting for its goods is not finance's work: the server puts it in the queue "waiting"
    const blocked = async () => (await invoices("blocked")).filter((row) => row.type === "invoice" && row.queue === "hold");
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
      "kpi-blocked": source("Invoices on hold", INVOICE_READ, async () =>
        metric("Invoices on hold", (await blocked()).length, "invoices", held, { info: "Held from payment. Invoices only waiting for goods are not counted." })),
      "kpi-drafts": source("Invoice drafts to check", DRAFT_READ, async () =>
        metric("Drafts to check", (await pendingDrafts()).length, "invoices", drafts)),
      "kpi-email": source("Read from email", DRAFT_READ, async () =>
        metric("Read from email", (await pendingDrafts()).filter((row) => row.source === "email").length, "invoices", drafts,
          { info: "Email drafts waiting for review." })),
      "kpi-touchless": source("Touchless this month", INVOICE_READ, async () =>
        metric("Touchless this month", "No data yet", "invoices", match)),
      "kpi-match": source("Invoices to Check", ["invoice.match"], async () =>
        metric("Invoices to Check", (await toCheck()).length, "invoices", match)),
      "kpi-grni": source("Uninvoiced lines", ["invoice.view"], async () => {
        const days = Number(tools.period);
        const earlier = shift(today, -days);
        const [rows, previous] = await Promise.all([openLines(), days ? openLines(earlier).catch(() => null) : null]);
        const delta = rows.length - (previous?.length ?? 0);
        return metric("Uninvoiced lines", rows.length, GRNI_ROUTE, grni, {
          compact: true, info: "Order lines with goods or services received and a remaining uninvoiced amount.",
          comparison: previous ? { label: `${delta > 0 ? "+" : ""}${INR.format(delta)} vs ${dateText(earlier)}`,
            params: { ...grni, as_of: earlier } } : null,
        });
      }),
      blocked: source("Invoices on hold", INVOICE_READ, async () => {
        const [rows, exceptions] = await Promise.all([blocked(), get("/api/exceptions?kind=invoice").catch(() => null)]);
        const cases = new Map((exceptions?.rows || []).map((row) => [row.ref, row]));
        return {
          title: "Invoices on hold", route: "invoices", params: held, none: "No invoices on hold",
          rows: rows.map((row) => {
            const entry = cases.get(row.id);
            const due = byDate(row.due_date, dayOf(entry?.case?.due_at)) <= 0 ? row.due_date : entry.case.due_at;
            const badge = INVOICE_REASONS[row.block] || words(row.block) || "On hold";
            return {
              record: row.id, counterparty: row.supplier, amount: money(row.total), badge, tone: "danger",
              reason: row.reason, owner: personName(entry?.case?.assignee_name) || personName(entry?.owner) || "Accounts payable",
              due, overdue: entry?.case?.overdue, since: entry?.since,
              ageDays: entry?.age_days, ageUnit: "working day", params: { id: row.id }, action: "Review block",
            };
          }),
        };
      }),
      drafts: source("Invoice drafts to check", DRAFT_READ, async () => ({
        route: "invoices", params: drafts, none: "No invoice drafts awaiting review",
        rows: (await pendingDrafts()).map((row) => ({
          record: row.number || row.filename || `Draft ${row.id}`, documentType: "Invoice draft",
          item: "Invoice draft", counterparty: row.supplier || "Unknown supplier",
          badge: row.path === "model" ? "Document review" : row.path === "qr" ? "QR scan" : "Manual review", tone: "info",
          reason: describe(/\.pdf$/i.test(row.filename || "") && "PDF", row.problems?.[0] || "Check the invoice details before booking"),
          owner: "Accounts payable", since: row.received_on || row.created_at, params: { draftId: row.id }, action: "Review draft",
        })),
      })),
      match: source("Invoices to Check", ["invoice.match"], async () => ({
        route: "invoices", params: match, none: "No invoices to check",
        rows: (await toCheck()).map((row) => ({
          record: row.id, counterparty: row.supplier, amount: money(row.total), badge: words(row.status), tone: "info",
          reason: row.kind === "non_po" ? "No purchase order" : "",
          owner: row.status === "awaiting_authorisation" ? "Cost centre authoriser"
            : row.status === "awaiting_approval" ? "Invoice approver" : "Accounts payable",
          due: row.due_date, since: row.date, params: { id: row.id }, action: "Review invoice",
        })),
      })),
      receipts: source("Receipts waiting for invoices", ["invoice.view"], async () => ({
        route: GRNI_ROUTE, params: grni, none: "No order lines with uninvoiced value",
        rows: (await openLines()).map((row) => ({
          record: `${row.po_no} / ${row.line_no}`, item: row.description || row.item_code, counterparty: row.supplier,
          badge: "Uninvoiced", tone: "info", amount: money(row.not_invoiced),
          owner: "Accounts payable", ageDays: row.age_days, since: row.since,
          params: { supplier: row.supplier_code, po_no: row.po_no, line_no: row.line_no }, action: "Review receipt",
        })),
      })),
      reasons: source("Invoice holds by reason", INVOICE_READ, async () => {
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
      age: source("Received, not invoiced, by age", ["invoice.view"], async () => grniAgeChart(await openLines(), grni)),
      gst: source("GST credit check", ["gst.reconcile"], () => gstExceptions(tools)),
    };
  }

  const PAYMENT_READ = ["payment.view", "payment.approve"];
  const FINANCE_LAYOUT = {
    tiles: ["kpi-through", "kpi-runs", "kpi-msme", "kpi-bank-lines"],
    tones: { "kpi-through": "blue", "kpi-runs": "amber", "kpi-msme": "red", "kpi-bank-lines": "teal" },
    work: [["runs", "Payment runs"], ["bank", FinKit.label("bank_checks")], ["bank-lines", "Bank lines"]],
    charts: ["daily-cash", "budget"],
    support: ["over", "close"],
  };
  const PAYMENT_PREPARER_LAYOUT = {
    tiles: ["kpi-invoices-due", "kpi-through", "kpi-runs", "kpi-bank-lines"],
    tones: { ...FINANCE_LAYOUT.tones, "kpi-invoices-due": "blue" },
    work: FINANCE_LAYOUT.work.filter(([key]) => key === "runs" || key === "bank-lines"),
    charts: ["daily-cash"], support: [],
  };
  const CASH_LABELS = ["Micro and small supplier invoices", "Other invoices", "Advances"];
  const CASH_SERIES = ["msme", "other", "advance"];
  const CASH_WINDOW = 120;
  const BANK_READ = ["supplier.verify_bank"];
  const BANK_LINES_READ = ["payment.view", "payment.propose"];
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
      const label = key === "overdue" ? "Overdue" : key === "later" ? "Later" : key === "undated" ? "Undated" : dateText(key);
      return { key, label, inWeek: key !== "later" && key !== "undated", parts, total: parts.reduce((sum, value) => sum + value, 0n) };
    });
  }

  function cashChart(buckets, route, params) {
    return {
      title: "Cash due by payment date", route, params, axis: "Net payable", currency: true,
      info: `Later covers the rest of the ${CASH_WINDOW}-day payment window.`,
      series: [{ key: "all", label: "All payments" }, ...CASH_SERIES.map((key, index) => ({ key, label: CASH_LABELS[index] }))],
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
    if (run.awaiting_review) {
      return run.can_submit_review ? { state: "Finance review", owner: "Finance",
        next: "Review the payment run proposed today" } : null;
    }
    if (run.status === "proposed") {
      const step = run.steps.find((candidate) => !candidate.approved_at);
      const name = step?.name !== (step?.delegate || step?.approver) ? personName(step?.name) : "";
      return { state: "Waiting for approval", owner: name || words(step?.role) || "Payment approver",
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

  window.FinanceHome = async ({ get, read, tile, link, today, weekStart, weekEnd }) => {
    const amount = (rows) => DashKit.inr(rows.reduce((sum, row) => sum + (DashKit.paise(row.net) ?? 0n), 0n));
    const [due, blocked, msme, runs, bank, drafts, matches, bankLines] = await Promise.all([
      tile("invoices-due", "Invoices due this week", "Net payable on invoices due Monday to Sunday.", "Plan a payment run", async () =>
        (await get(`/api/payment-runs/due?on=${today}&window=7`)).due
          .filter((row) => row.kind === "invoice" && row.pay_by >= weekStart && row.pay_by <= weekEnd)
          .map((row) => ({ record: row.invoice, item: row.supplier, amount: money(row.net), net: row.net,
            due: row.pay_by, href: link("payments/due", "", { due_through: weekEnd }),
            action: "Plan payment", pending: true })), { value: amount, bad: (rows) => rows.some((row) => row.due <= today) }),
      tile("blocked", "Invoices on hold", "Invoices held from payment while a problem is resolved. Invoices only waiting for goods are not counted.", "Review the invoice holds", async () =>
        (await get("/api/invoices?status=blocked")).filter((row) => row.type === "invoice" && row.queue === "hold")
          .map((row) => ({ record: row.id, item: row.supplier, reason: row.reason || INVOICE_REASONS[row.block],
            amount: money(row.total), since: row.received_on || row.date, href: link("invoices", row.id),
            action: "Review", pending: true }))),
      tile("small-suppliers", FinKit.label("small_supplier"), FinKit.hint("small_supplier") + " Unpaid invoices near or past the legal deadline.",
        "Review the earliest deadlines", async () =>
          (await get("/api/reconciliation/msme")).invoices.map((row) => ({ record: row.invoice, item: row.supplier,
            supplier: row.supplier_code, amount: money(row.total), since: row.accepted_on, due: row.deadline,
            href: link("reconciliation/msme"), action: "Review", pending: true })),
        { value: (rows) => new Set(rows.map((row) => row.supplier)).size }),
      tile("payment-runs", "Payment runs waiting", "Runs waiting for approval, a bank file or settlement.", "Check the next step in each run", async () => {
        const candidates = (await get("/api/payment-runs")).filter((row) => ["proposed", "approved", "file_generated"].includes(row.status));
        const runs = await details(candidates, (row) => get(`/api/payment-runs/${encodeURIComponent(row.id)}`));
        return runs.flatMap((run) => {
          const step = runAction(run, { today, allowed: (...rights) => Auth.can(...rights) });
          if (!step) return [];
          return [{ record: run.id, reason: step.next, owner: step.owner, amount: money(run.total),
            since: run.approved_at || run.created_at, due: run.run_date, href: link("payments/runs", run.id),
            action: "Review run", pending: run.can_submit_review || run.can_approve || Boolean(run.can_file && Auth.can("payment.propose")) ||
              ["Import the bank statement", "Review payment recording"].includes(step.next) }];
        });
      }),
      Auth.can("supplier.verify_bank") ? read(SupplierChecks.path + "/bank-accounts", { accounts: [] }).then(({ accounts }) =>
        accounts.filter((row) => row.can_verify).map((row) => ({ record: row.code, item: row.name, reason: row.account,
          href: link("supplier-checks/bank", "", { supplier: row.code }), action: "Verify" }))) : [],
      Auth.can("invoice.book") ? read("/api/invoice-drafts", []).then((rows) =>
        rows.map((row) => ({ record: row.number || row.filename || `Draft ${row.id}`, item: row.supplier,
            since: row.received_on || row.created_at, href: link("invoices", "", { tab: "drafts", draftId: row.id }),
            action: "Confirm draft" }))) : [],
      Auth.can("invoice.match") ? read("/api/invoices", []).then((rows) =>
        rows.filter((row) => row.type === "invoice" && row.status === "received").map((row) => ({
          record: row.id, item: row.supplier, since: row.received_on, href: link("invoices", row.id), action: "Match",
        }))) : [],
      Auth.can("payment.propose", "payment.record") ? read("/api/reconciliation/bank-lines", []).then((rows) =>
        rows.filter((row) => row.suggestions?.length).map((row) => ({
          record: row.reference || row.id, since: row.date, amount: money(row.amount),
          href: link("reconciliation/bank"), action: "Confirm",
        }))) : [],
    ]);
    return { tiles: [due, blocked, msme, runs], pending: [...bank, ...drafts, ...matches, ...bankLines] };
  };

  window.FinanceHome.queueList = queueList; // the work list the dashboard draws; the tests call it

  function budgetChart(rows, dimension, params) {
    const grouped = new Map();
    for (const row of rows) {
      const code = row[dimension];
      if (!grouped.has(code)) grouped.set(code, { code, label: dimension === "location" ? UI.placeName(code, row.location_name) : row.cost_centre_name || code, actual: 0n, commitment: 0n, budget: 0n });
      const group = grouped.get(code);
      group.actual += paise(row.spent);
      group.commitment += paise(row.committed);
      group.budget += paise(row.budget);
    }
    const ranked = [...grouped.values()].map((row) => ({
      ...row, used: row.actual + row.commitment, over: row.actual + row.commitment - row.budget,
    })).sort((a, b) => byAmount(b.over, a.over) || byID(a.code, b.code)).slice(0, 5);
    const series = [["used", "Actual and commitments"], ["actual", "Actual"], ["commitment", "Open commitment"], ["budget", "Budget"]];
    const position = (row) => row.over > 0n ? `${inr(row.over)} over budget` : `${inr(-row.over)} left`;
    return {
      title: "Budget utilisation", route: "budgets-period-close/budgets", params, axis: "Amount", labelledBars: true, previewLimit: 3,
      info: "Financial year to date.", none: "No budgets",
      series: series.map(([key, label]) => ({ key, label })),
      extraLink: { label: "Open selected view", params: (key) => key === "used" ? null : {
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
    const paymentRows = () => dueRead ||= get(query("/api/payment-runs/due", { on: runDate, window: CASH_WINDOW })).then(({ due: rows }) => rows);
    const paymentBuckets = async () => dueBuckets(await paymentRows(), runDate);
    const bankLines = () => get("/api/reconciliation/bank-lines");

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
      return { rows, params: { ...budgetParams, from: data.from, to: data.to } };
    };

    return {
      "kpi-invoices-due": source("Invoices due this week", PAYMENT_READ, async () => {
        const invoices = (await paymentRows()).filter((row) => row.kind === "invoice" && row.pay_by && row.pay_by <= through);
        return metric("Invoices due this week", invoices.length, dueRoute,
          { ...due, pay_bucket: "through", due_through: through }, { info: "Includes overdue invoices." });
      }),
      "kpi-through": source("Due this week", PAYMENT_READ, async () => {
        const amounts = await paymentBuckets();
        const total = amounts.filter((row) => row.inWeek).reduce((sum, row) => sum + row.total, 0n);
        return metric("Due this week", inr(total), dueRoute,
          { ...due, pay_bucket: "through", due_through: through }, { info: "Includes overdue invoices and advances." });
      }),
      "kpi-runs": source("Payment runs to review", PAYMENT_READ, async () =>
        metric("Payment runs to review", (await actionable()).length, runRoute, runParams)),
      "kpi-msme": source(FinKit.label("small_supplier"), ["payment.view"], async () => {
        const { invoices } = await get(query("/api/reconciliation/msme", { as_of: today, within: 7 }));
        const count = new Set(invoices.map((row) => row.supplier_code || row.supplier)).size;
        return metric(FinKit.label("small_supplier"), count, "reconciliation/msme", {}, { info: "Late or due within seven days. " + FinKit.hint("small_supplier") });
      }),
      "kpi-bank-lines": source("Bank lines to confirm", BANK_LINES_READ, async () =>
        metric("Bank lines to confirm", (await bankLines()).filter((row) => row.suggestions.length).length, "reconciliation/bank", {})),
      ppv: source("Price variance this month", ["price.view"], () => get("/api/workspace/price-variance")),
      runs: source("Payment runs to review", PAYMENT_READ, async () => {
        const runs = await actionable();
        return { route: runRoute, params: runParams, none: "No runs waiting for approval, bank file or settlement",
          statementRun: runs.find(({ run }) => run.can_import_statement)?.run.id,
          rows: runs.map(({ run, step }) => ({
          record: run.id, amount: money(run.total), badge: step.state, tone: "info", act: Boolean(run.can_approve || run.can_file), documentType: "Payment run",
          decisionId: run.can_approve ? `payment_run.approve:${run.id}` : "",
          reason: step.next, owner: step.owner, due: run.run_date, dueLabel: "Run",
          params: { id: run.id, step: step.next }, action: "Review run",
          })) };
      }),
      bank: source(FinKit.label("bank_checks"), BANK_READ, async () => ({
        route: bankRoute, params: bankParams, none: "No bank account checks waiting", info: FinKit.hint("bank_checks"),
        rows: (await pendingBank()).map((row) => ({
          record: row.id, item: row.name, context: row.account_mask, badge: "Call-back due", tone: "info", act: true, documentType: "Bank account check",
          reason: row.evidence_id ? "Proof attached" : "No proof yet", owner: "Finance", since: row.submitted_at,
          params: { id: row.id, candidate_id: row.candidate_id }, action: "Verify",
        })),
      })),
      "bank-lines": source("Bank lines to confirm", BANK_LINES_READ, async () => {
        const rows = (await bankLines()).filter((row) => row.suggestions.length);
        const amount = rows.reduce((sum, row) => sum + paise(row.amount), 0n);
        return { route: "reconciliation/bank", params: {}, none: "No suggested bank matches",
          rows: rows.length ? [{ item: plural(rows.length, "bank line with a suggested match", "bank lines with suggested matches"),
            badge: "Review needed", tone: "info", amount: inr(amount), action: "Review matches", linkOnly: true }] : [] };
      }),
      "daily-cash": source("Cash due by payment date", PAYMENT_READ, async () => cashChart(await paymentBuckets(), dueRoute, due)),
      budget: source("Budget used", BUDGET_READ, async () => {
        const { rows, params } = await budgets();
        return budgetChart(rows, dimension, params);
      }),
      over: source("Budgets over Limit", BUDGET_READ, async () => {
        const { rows, params } = await budgets();
        const ranked = rows.map((row) => ({ row, over: -paise(row.left) }))
          .sort((a, b) => byAmount(b.over, a.over) || byID(a.row[dimension], b.row[dimension]) || byID(a.row.gl_code, b.row.gl_code));
        const over = ranked.filter((entry) => entry.row.over);
        return {
          title: over.length ? "Budgets over Limit" : "Remaining Budget",
          route: budgetRoute, params: { ...params, filter: over.length ? "over_limit" : "headroom" }, none: "No budgets over limit",
          emptyPreview: "No budgets",
          rows: (over.length ? over : ranked).map(({ row, over: variance }) => ({
            record: row.gl_code, item: dimension === "location" ? UI.placeName(row.location, row.location_name) : row.cost_centre_name || row.cost_centre,
            amount: inr(over.length ? variance : -variance), badge: over.length ? "Over budget" : "",
            tone: over.length ? "danger" : "info", work: Boolean(over.length),
            reason: describe(`${money(row.spent)} actual`, `${money(row.committed)} committed`, `${money(row.budget)} budget`), owner: "Finance",
            params: { [dimension]: row[dimension], gl_code: row.gl_code }, action: "Review budget",
          })),
        };
      }),
      close: source("Period close", CLOSE_READ, async () => {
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
          title: "Period close",
          route: "budgets-period-close/period-close", params: { tab: "month", fy: data.fy, through: month },
          none: "No periods ready to close", emptyPreview: "No periods in this fiscal year",
          rows: rows.map((row) => {
            const locker = personName(row.locked_by_name || names.get(row.locked_by) ||
              (row.locked_by === ownCode ? me.display_name : ""));
            const ready = row.status === "open" && row.period === data.can_lock;
            const closed = row.status === "closed" && row.grni_total != null;
            return {
              record: row.label,
              item: closed ? "Uninvoiced receipts" : "",
              amount: closed ? money(row.grni_total) : "",
              badge: states[row.status], tone: row.status === "open" ? "warning" : row.status === "closed" ? "success" : "info",
              work: ready,
              reason: row.status === "future" ? "Wait for month end" : row.status === "open" ? (ready ? "Finance can close" : "Review period close")
                : locker ? `Locked by ${locker}` : "",
              owner: "Finance", time: row.locked_at ? stamp(row.locked_at) : "",
              params: { period: row.period }, action: "Review period",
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
    tiles: ["kpi-feeds", "kpi-jobs", "kpi-refused", "kpi-ready"],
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
      title: "Recent Sync Outcomes", route, params, series, axis: "Refused rows",
      none: connections.length ? "No finished ERP sync runs" : "No ERP connections configured",
      points: (key) => {
        const connection = selected(key);
        return (connection?.terminal.slice(0, 7).reverse() || []).map((run) => {
          const { label, tone } = outcome(run);
          return {
            label: `Run ${run.id} · ${stamp(run.finished_at)}`, size: run.outcome_counts.rejected, tone,
            text: describe(label, run.outcome_counts.rejected ? INR.format(run.outcome_counts.rejected) : ""),
            params: { id: run.id, connection_id: connection.id },
          };
        });
      },
    };
  }

  const FEED_STATES = [
    ["Update failed", "danger"], ["No data received", "info"], ["Update overdue", "danger"], ["Current", "success"],
  ];

  function feedChart({ conns, rows }, route, params) {
    return {
      title: "ERP Feeds by Status", route, params, axis: "Feeds",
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
    return { current, drill: latest.length === 1 ? { ...drill, id: latest[0].id } : drill, comparison: available ? {
      label: `${difference > 0 ? "+" : ""}${INR.format(difference)} vs prior run${latest.length === 1 ? "" : "s"}`,
      latest: current, previous,
      params: { ...drill, compare: "runs", previous_run_ids: prior.map((run) => run.id).join(",") },
    } : null };
  }

  function adminBlocks(tools) {
    const { get, today, connection, setConnections } = tools;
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
      return { conns, rows: rows.sort((a, b) =>
        a.rank - b.rank || byDate(a.ageFrom, b.ageFrom) || byID(a.connection.id, b.connection.id) || byID(a.entity, b.entity)) };
    });
    const jobs = () => get("/api/exceptions?kind=job_failed").then((data) =>
      unique(data.rows, (row) => row.ref).sort((a, b) => byDate(a.since, b.since) || byID(a.ref, b.ref)));
    const readiness = () => get("/api/company/readiness").then((data) => {
      // Setup uses its own checks. Later stages show the full readiness report.
      const checks = data.checks.filter((row) => data.state !== "setup" || row.group === "setup");
      const blockers = checks.filter((row) => !row.ok && row.severity === "blocker");
      return { stage: data.state, checks, blockers };
    });

    return {
      "kpi-feeds": source("Feeds Needing Attention", ERP_READ, async () => {
        const { rows } = await feeds();
        return metric("Feeds to check", rows.filter((row) => row.rank < 3).length, syncRoute, feedParams);
      }),
      "kpi-jobs": source("Open Failed Jobs", JOB_READ, async () =>
        metric("Open Failed Jobs", (await jobs()).length, jobRoute, jobsParams)),
      "kpi-refused": source("Refused Rows", ERP_READ, async () => {
        const { current, drill, comparison } = refusalComparison(await runs(), syncParams);
        return metric("Refused Rows", current, syncRoute, drill, { comparison, info: "Latest finished run per connection." });
      }),
      "kpi-ready": source("Readiness Blockers", READY_READ, async () => {
        const { stage, blockers } = await readiness();
        return metric("Readiness Blockers", blockers.length, readyRoute, { stage, filter: "blockers" });
      }),
      feeds: source("Data Feed Status", ERP_READ, async () => {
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
      jobs: source("Failed Jobs", JOB_READ, async () => ({
        route: jobRoute, params: jobsParams, none: "No unresolved failed jobs",
        rows: (await jobs()).map((row) => ({
          record: row.ref, badge: "Failed job", tone: "danger", reason: row.reason,
          owner: personName(row.case?.assignee_name) || personName(row.owner) || "Administrator",
          due: row.case?.due_at, overdue: row.case?.overdue,
          ageDays: row.age_days, ageUnit: "working day", since: row.since,
          params: { taskId: row.task_id, ref: row.ref }, action: "Review job",
        })),
      })),
      latest: source("Latest Sync Result", ERP_READ, async () => {
        const latest = (await runs()).map((conn) => {
          const run = conn.runs[0];
          const previousSuccess = conn.terminal.find((item) => item.status === "complete" && item.outcome_counts?.rejected === 0);
          return { run, last: previousSuccess?.finished_at, conn };
        }).sort((a, b) => (b.run?.started_at || "").localeCompare(a.run?.started_at || "") || byID(b.run?.id || 0, a.run?.id || 0));
        return {
          title: "Latest Sync Result", route: syncRoute, params: syncParams, none: "No ERP connections configured",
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
      feedChart: source("ERP Feeds by Status", ERP_READ, async () => feedChart(await feeds(), syncRoute, feedParams)),
      history: source("Recent Sync Outcomes", ERP_READ, async () => syncChart(await runs(), syncRoute, syncParams)),
      readiness: source("Readiness Checks", READY_READ, async () => {
        const { stage, checks, blockers } = await readiness();
        const rows = blockers.length ? blockers : [...checks].sort((a, b) => Number(a.ok) - Number(b.ok));
        return {
          route: readyRoute, params: { stage, filter: blockers.length ? "blockers" : "" }, none: "No readiness checks reported",
          rows: rows.map((row) => ({
            record: row.title, item: words(row.group), badge: row.ok ? "Passed" : words(row.severity),
            reason: row.ok ? "" : row.problems.join(" · "), owner: "Administrator",
            tone: row.ok ? "success" : row.severity === "blocker" ? "danger" : "warning", contextOnly: row.ok,
            params: { check: row.code, group: row.group }, action: "Open check",
          })),
        };
      }),
    };
  }

  RoleDashboards.register("ap", { title: TITLES.ap, render: (host, ctx) => render(host, ctx, "ap", AP_LAYOUT, apBlocks) });
  RoleDashboards.register("finance", { title: TITLES.finance, render: (host, ctx) => render(host, ctx, "finance", FINANCE_LAYOUT, financeBlocks) });
  RoleDashboards.register("payment_preparer", { title: TITLES.payment_preparer,
    render: (host, ctx) => render(host, ctx, "payment_preparer", PAYMENT_PREPARER_LAYOUT, financeBlocks) });
  RoleDashboards.register("admin", { title: TITLES.admin, render: (host, ctx) => render(host, ctx, "admin", ADMIN_LAYOUT, adminBlocks) });
})();
