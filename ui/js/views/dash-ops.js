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
  const unique = (rows, key) => [...new Map(rows.map((row) => [key(row), row])).values()];
  const byKey = (rows, key) => new Map(rows.map((row) => [key(row), row]));
  const poKey = (row) => `${row.po_no}/${row.line_no}`;
  const missing = (text) => UI.emptyState({ title: "Not available yet", text: esc(text), compact: true });
  const note = (text) => text ? `<p class="cell-muted u-mt-2 u-mb-0">${esc(text)}</p>` : "";
  const time = new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
  const shortDate = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short" });
  const istDay = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" });
  const inIst = (value) => value ? `${time.format(new Date(value))} IST` : dash;
  const onDate = (value) => value ? shortDate.format(new Date(value)) : dash;

  function fromDay(day, offset) {
    const date = new Date(`${day}T00:00:00Z`);
    date.setUTCDate(date.getUTCDate() + offset);
    return date.toISOString().slice(0, 10);
  }

  function layoutStyle() {
    if (document.getElementById("ops-dashboard-layout")) return;
    const style = document.createElement("style");
    style.id = "ops-dashboard-layout";
    style.textContent = `
      .ops-dashboard { container-type: inline-size; }
      .ops-grid { display: grid; grid-template-columns: repeat(12,minmax(0,1fr)); gap: var(--space-5); align-items: start; }
      .ops-band { display: grid; grid-column: 1 / -1; grid-template-columns: subgrid; gap: inherit; align-items: start; }
      .ops-cell { grid-column: span var(--ops-span); min-width: 0; }
      .ops-header { margin: 0; }
      .ops-controls { display: flex; flex-wrap: wrap; gap: var(--space-3); align-items: end; }
      .ops-controls label { display: grid; gap: var(--space-1); }
      .ops-kpi { height: 100%; }
      .ops-kpi .kpi-value { text-align: right; font-variant-numeric: tabular-nums; }
      .ops-table td, .ops-table th { overflow-wrap: anywhere; }
      .ops-table .num { white-space: normal; }
      .ops-table [data-ops-row] { cursor: pointer; }
      .ops-action { white-space: nowrap; }
      .ops-chart { width: 100%; display: block; overflow: visible; }
      .ops-chart text { fill: var(--color-text); font-family: var(--font-sans); font-variant-numeric: tabular-nums; }
      .ops-chart .ops-axis { stroke: var(--color-border-strong); }
      .ops-chart .ops-mark { fill: var(--color-primary); }
      .ops-chart .ops-overdue { fill: var(--color-warning-text); }
      .ops-chart .ops-hit { fill: transparent; stroke: transparent; }
      .ops-chart a:is(:focus-visible,:hover) .ops-hit { stroke: var(--color-primary); stroke-width: 2; }
      .ops-chart-table { margin-top: var(--space-2); }
      .ops-chart-table summary { cursor: pointer; }
      @container (max-width: 750px) {
        .ops-band:not(.ops-tiles) { display: contents; }
        .ops-cell { grid-column: 1 / -1; }
        .ops-tiles .ops-cell { grid-column: span 6; }
      }
      @container (max-width: 400px) { .ops-tiles .ops-cell { grid-column: 1 / -1; } }
      @media (max-width: 760px) {
        .ops-grid > .ops-cell { grid-column: 1 / -1; }
        .ops-grid > .ops-band { grid-column: 1 / -1; }
        .ops-header .ops-controls { padding: var(--space-2) 0; }
      }
      @media (min-width: 761px) { .ops-filter-drawer > summary { display: none; } }
    `;
    document.head.append(style);
  }

  function linkMarkup(links, target, content, cls = "") {
    const { route, params } = target;
    const { id, ...filters } = params;
    const path = "#/" + route + (id == null ? "" : "/" + encodeURIComponent(id));
    const index = links.push(target) - 1;
    return `<a class="${cls}" href="${esc(read(path, filters))}" data-ops-link="${index}">${content}</a>`;
  }

  const tile = (key, title, span, data, target, explanation = "") => ({
    key, title, span, kind: "tile", async draw({ link }) {
      const value = await data;
      return link(target, `<div class="kpi-label">${esc(title)}</div>
        <div class="kpi-value">${value == null ? "Not available yet" : esc(value)}</div>
        <div class="kpi-sub">Comparison unavailable</div>${explanation ? `<div class="kpi-sub">${esc(explanation)}</div>` : ""}`, "kpi ops-kpi");
    },
  });
  const card = (key, title, span, draw) => ({ key, title, span, draw });

  function table({ columns, rows, max, target, empty, extra }, link) {
    const head = columns.map((column) => `<th scope="col"${column.num ? ' class="num"' : ""}>${esc(column.name || column)}</th>`).join("");
    const body = rows.slice(0, max).map((row) => `<tr data-ops-row>
      ${row.cells.map((cell, i) => `<td${columns[i].num ? ' class="num"' : ""}>${esc(cell)}</td>`).join("")}
      <td class="ops-action">${link(row.target, esc(row.label))}</td></tr>`).join("");
    return (rows.length
      ? `<div class="table-wrap"><table class="data-table ops-table"><thead><tr>${head}<th scope="col">Action</th></tr></thead><tbody>${body}</tbody></table></div>`
      : UI.emptyState({ title: empty, compact: true })) + note(extra) + (target ? `<div class="u-mt-2">${link(target, "View all", "btn btn-sm")}</div>` : "");
  }

  const numberColumn = (name) => ({ name, num: true });
  const listRow = (cells, target, label) => ({ cells, target, label });

  function chart(title, items, link, horizontal = false) {
    const peak = Math.max(1, ...items.map((item) => item.count));
    const width = horizontal ? 420 : Math.max(360, items.length * 42);
    const slot = horizontal ? 32 : (width - 12) / items.length;
    const height = horizontal ? items.length * slot + 18 : 148;
    const zero = horizontal ? 156 : 110;
    const maxBar = horizontal ? width - zero - 33 : 91;
    const font = horizontal ? 14 : 13;
    const marks = items.map((item, i) => {
      const length = item.count / peak * maxBar;
      const x = horizontal ? zero : 6 + i * slot + 7;
      const y = horizontal ? 8 + i * slot : zero - length;
      const size = horizontal ? 15 : slot - 14;
      const countX = horizontal ? x + length + 5 : x + size / 2;
      const label = item.short || item.label;
      const SVGlink = link(item.target, `
        <title>${esc(item.label)}: ${item.count}</title>
        <rect class="ops-hit" x="${horizontal ? 1 : x - 5}" y="${horizontal ? y - 4 : 5}"
          width="${horizontal ? width - 2 : slot - 4}" height="${horizontal ? 29 : height - 6}" rx="3"/>
        <rect class="ops-mark${item.overdue ? " ops-overdue" : ""}" x="${x}" y="${y}" width="${horizontal ? length : size}" height="${horizontal ? size : length}"/>
        <text x="${countX}" y="${horizontal ? y + 12 : y - 4}" text-anchor="${horizontal ? "start" : "middle"}">${item.count}</text>
        <text x="${horizontal ? 2 : countX}" y="${horizontal ? y + 12 : zero + 22}"
          text-anchor="${horizontal ? "start" : "middle"}">${esc(label)}</text>`);
      return SVGlink.replace('<a class=""', `<a tabindex="0" aria-label="${esc(item.label + ": " + item.count)}"`);
    }).join("");
    return `<svg class="ops-chart" viewBox="0 0 ${width} ${height}" role="group" aria-label="${esc(title)}" font-size="${font}">
        <line class="ops-axis" x1="${horizontal ? zero : 0}" y1="${horizontal ? 0 : zero}"
          x2="${horizontal ? zero : width}" y2="${horizontal ? height : zero}"/>${marks}
      </svg>
      <details class="ops-chart-table"><summary>Chart data</summary><div class="table-wrap">
      <table class="data-table ops-table"><thead><tr><th scope="col">Bucket</th><th scope="col" class="num">Count</th></tr></thead>
      <tbody>${items.map((item) => `<tr><th scope="row">${esc(item.label)}</th>
        <td class="num">${link(item.target, `<span class="sr-only">${esc(item.label)}: </span>${item.count}`)}</td></tr>`).join("")}</tbody></table>
      </div></details>`;
  }

  function dayBuckets(day, records, target, later = false) {
    const days = Array.from({ length: 7 }, (_, i) => fromDay(day, i));
    const last = days[6];
    const group = (label, short, test, filters, overdue = false) => ({
      label, short, count: records.filter((row) => test(row.date)).length, overdue, target: action(target.route, { ...target.params, ...filters }),
    });
    return [
      group("Overdue", "Overdue", (date) => date && date < day, { dueBefore: day }, true),
      ...days.map((date) => group(onDate(date), date.slice(8), (value) => value === date, { dueOn: date })),
      ...(later ? [group("Later", "Later", (date) => date > last, { dueAfter: last })] : []),
      group("Undated", "Undated", (date) => !date, { undated: true }),
    ];
  }

  function optionList(options, selected) {
    return options.map(([value, label]) => `<option value="${esc(value)}"${value === selected ? " selected" : ""}>${esc(label)}</option>`).join("");
  }

  function renderRole(host, ctx, title, build) {
    layoutStyle();
    const locations = [...new Set(ctx.me?.locations || [])];
    const secondary = Boolean(ctx.me?.primary_role_key && ctx.me.primary_role_key !== ctx.role);
    const saved = window.history.state?.opsDashboard;
    const restore = saved?.role === ctx.role && saved.user === ctx.me?.user_id && saved.tenant === ctx.me?.tenant ? saved : null;
    const location = secondary ? "" : locations.includes(restore?.location) ? restore.location : locations[0] || "";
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
      ctx, location, scopeKnown: !secondary, today: businessToday(), run: restore?.run || "", period: restore?.period || "7", get,
      can: (...permissions) => !Array.isArray(ctx.me?.permissions) || permissions.some((key) => ctx.me.permissions.includes(key)),
    };
    const root = document.createElement("div");
    root.className = "ops-dashboard";
    host.replaceChildren(root);
    const phone = window.matchMedia("(max-width: 760px)");
    let links = [];
    let blocks;
    let liveCells;
    function putInOrder() {
      if (!root.isConnected && !host.contains(root)) return;
      const grid = root.querySelector(".ops-grid");
      if (!grid || !liveCells) return;
      const focused = document.activeElement;
      const move = document.createDocumentFragment();
      move.append(root.querySelector(".ops-header"));
      for (const group of phone.matches ? blocks.phone : blocks.desktop) {
        const keys = Array.isArray(group) ? group : [group];
        const cells = keys.map((key) => liveCells.get(key)).filter(Boolean);
        if (!cells.length) continue;
        const tiles = cells.every((cell) => cell.dataset.kind === "tile");
        if (phone.matches && !tiles) {
          cells.forEach((cell) => move.append(cell));
        } else {
          const band = document.createElement("div");
          band.className = `ops-band${tiles ? " ops-tiles" : ""}`;
          if (cells.length === 1 && !tiles) cells[0].style.setProperty("--ops-span", 12);
          else if (tiles) cells.forEach((cell) => cell.style.setProperty("--ops-span", 12 / cells.length));
          else cells.forEach((cell) => cell.style.setProperty("--ops-span", cell.dataset.span));
          band.append(...cells);
          move.append(band);
        }
      }
      grid.replaceChildren(move);
      if (focused && grid.contains(focused)) focused.focus({ preventScroll: true });
    }
    const resize = () => {
      if (root.isConnected) putInOrder();
      else phone.removeEventListener("change", resize);
    };
    phone.addEventListener("change", resize);

    async function paint(focusId) {
      const turn = ++revision;
      const link = linkMarkup.bind(null, links = []);
      const pending = build(env);
      const view = pending && typeof pending.then === "function" ? await pending : pending;
      if (turn !== revision || !host.contains(root)) return;
      blocks = view;
      const workViews = typeof WorkViews !== "undefined" ? WorkViews.keys() : [];
      const filters = `
        ${workViews.length > 1 ? `<label>Work view<select id="ops-work">${optionList(workViews.map((key) => [key, WorkViews.label(key)]), ctx.role)}</select></label>` : ""}
        ${view.locationLabel && env.scopeKnown && locations.length > 1 ? `<label>${esc(view.locationLabel)}
          <select id="ops-location">${optionList(locations.map((key) => [key, key]), env.location)}</select></label>` : ""}
        ${view.runChoices?.length ? `<label>Run<select id="ops-run">${optionList(view.runChoices, env.run)}</select></label>` : ""}
        <label>Period<select id="ops-period">${optionList([["1", "Today"], ["7", "Last 7 days"], ["30", "Last 30 days"]], env.period)}</select></label>`;
      root.innerHTML = `<div class="ops-grid"><header class="ops-header ops-cell page-header page-header-row" style="--ops-span:12">
        <div><h1>${esc(title)}</h1><p>${esc(view.scope)}</p><div class="cell-muted" data-ops-fresh aria-live="polite">Data last updated · Not available yet</div></div>
        <div class="page-actions">${view.create ? link(action("requisitions", { id: "new" }), "New purchase request", "btn btn-primary") : ""}
          <details class="ops-filter-drawer" open><summary>Dashboard filters</summary><div class="ops-controls">${filters}</div></details>
        </div></header></div>`;
      if (phone.matches && !focusId) root.querySelector(".ops-filter-drawer").open = false;
      liveCells = new Map(view.blocks.filter(Boolean).map((block) => {
        const item = document.createElement("div");
        item.className = "ops-cell";
        item.dataset.span = block.span;
        item.dataset.kind = block.kind || "card";
        item.style.setProperty("--ops-span", block.span);
        item.innerHTML = block.kind === "tile" ? UI.loadingState(1) : UI.card({ title: esc(block.title), body: UI.loadingState(2) });
        return [block.key, item];
      }));
      putInOrder();
      if (focusId) root.querySelector("#" + focusId)?.focus();
      const draws = view.blocks.filter(Boolean).map(async (block) => {
        let html;
        try {
          html = await block.draw({ link });
        } catch (error) {
          html = error?.status === 403 ? UI.noAccess({ what: block.title, error })
            : UI.errorState({ title: block.title + " could not load", text: "Reload the page to try again." });
        }
        if (turn !== revision) return;
        liveCells.get(block.key).innerHTML = block.kind === "tile" ? html : UI.card({ title: esc(block.title), body: html });
      });
      const fresh = view.feeds ? feedSummary(env, view.feeds) : Promise.all(draws)
        .then(() => updated ? "Data last updated " + inIst(updated) : "Data last updated · Not available yet");
      await Promise.all([...draws, fresh.then((message) => {
        if (turn === revision) root.querySelector("[data-ops-fresh]").textContent = message;
      })]);
    }
    root.addEventListener("click", (event) => {
      const link = event.target.closest("[data-ops-link]") ||
        (!window.getSelection()?.toString() && event.target.closest("[data-ops-row]")?.querySelector("[data-ops-link]"));
      if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      const target = links[Number(link.getAttribute("data-ops-link"))];
      event.preventDefault();
      window.history.replaceState({ ...window.history.state, opsDashboard: {
        user: ctx.me?.user_id, tenant: ctx.me?.tenant, role: ctx.role,
        location: env.location, run: env.run, period: env.period, scroll: window.scrollY,
      } }, "");
      ctx.openRoute(target.route, target.params);
    });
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
      else if (id === "ops-period") env.period = value;
      else return;
      paint(id);
    });
    return paint().then(() => {
      if (restore?.scroll && root.isConnected) window.scrollTo(0, restore.scroll);
    });
  }

  async function feedSummary(env, required) {
    if (!env.can("admin.erp") || env.location) return "Data last updated · Scoped ERP freshness not available yet";
    try {
      const feeds = (await env.get("/api/erp/freshness")).filter((feed) => required.includes(feed.entity));
      const times = feeds.map((feed) => feed.last_synced_at).filter(Boolean);
      if (!times.length) return "Data last updated · No data received";
      if (times.length < required.length) return "Data last updated · Required feed data missing";
      const oldest = times.reduce((a, b) => new Date(a) < new Date(b) ? a : b);
      return join("Data last updated " + inIst(oldest), feeds.some((feed) => feed.stale) && "Update overdue");
    } catch {
      return "Data last updated · Feed status unavailable";
    }
  }

  function scopeParams(env) {
    return env.location ? { location: env.location } : {};
  }

  function atLocation(env, location) {
    return env.scopeKnown && (!env.location || env.location === location);
  }

  // A read failure in a preview should leave the dashboard and its independent queues usable.
  const tryRead = (promise) => promise.catch(() => null);

  const requisitions = (params) => action("requisitions", { tab: "mine", ...params });
  const services = (params) => action("services", { tab: "todo", ...params });

  async function requesterDashboard(env) {
    const showReqs = env.can("request.view_own", "request.view", "request.create", "request.submit");
    const toFinish = requisitions({ status: "draft,returned", sort: "returned_then_updated" });
    const inProgress = requisitions({ status: "in_progress", sort: "submitted_desc" });
    const serviceRows = await tryRead(env.get("/api/services/to-confirm").then(({ lines }) => unique(lines.filter((line) => positive(line.left)), poKey)));
    const serviceVisible = serviceRows === null || serviceRows.length > 0;
    const work = showReqs ? env.get("/api/workspace") : Promise.resolve(null);
    const mine = showReqs ? env.get("/api/requisitions").then((rows) => ({
      own: unique(rows.filter((row) => row.mine), (row) => row.id), capped: rows.length >= 500,
    })) : Promise.resolve(null);
    const submitted = showReqs ? mine.then(({ own, capped }) => ({
      rows: own.filter((row) => ["pending", "approved"].includes(row.status))
        .sort((a, b) => byDate(b.created_at, a.created_at) || byId(a.id, b.id)),
      incomplete: capped || own.some((row) => row.status === "closed"),
    })) : Promise.resolve(null);
    // The workspace owns the full personal draft and return counts, before its preview limit.
    const groups = work.then((data) => data?.sections || []);
    const finish = showReqs && card("finish", "Requests to finish", 7, async ({ link }) => {
      const sections = await groups;
      const rows = ["returned", "drafts"].flatMap((key) => (sections.find((group) => group.key === key)?.rows || [])
        .map((row) => ({ id: row.id, status: key === "returned" ? "Returned" : "Draft" })));
      const preview = await Promise.all(rows.slice(0, 5).map(async (row) => ({
        ...row, record: await tryRead(env.get("/api/requisitions/" + encodeURIComponent(row.id))),
      })));
      return table({
        columns: ["Request", "Item / service", "State or return reason", "Need-by"],
        rows: preview.map(({ id, status, record }) => listRow([
          id, record?.title, (status === "Returned" && record?.approval?.steps?.find((step) => step.status === "returned")?.comment) || status,
          onDate(record?.need_by),
        ], action("requisitions", { id }), "Resume request")),
        max: 5, target: toFinish, empty: "No requisitions to finish",
        extra: preview.length ? "The workspace supplies creation order within each state. Last edit times are unavailable." : "",
      }, link);
    });
    const svc = serviceVisible && card("services", "Services awaiting confirmation", 5, ({ link }) => {
      if (serviceRows === null) return missing("Service confirmation data could not be read.");
      return table({
        columns: ["Supplier", "Service / PO line", "Service period", numberColumn("Remaining quantity")],
        rows: serviceRows.map((row) => listRow([
          row.supplier, join(row.name, poKey(row)), dash, qty(row.left, row.uom),
        ], services({ po: row.po_no, line: row.line_no }), "Confirm service")),
        max: 4, target: services(), empty: "No services awaiting confirmation",
        extra: "Open service lines are ordered by PO sent date. Service periods and remaining values are unavailable.",
      }, link);
    });
    const tracking = showReqs && card("tracking", "Purchases in progress", 12, async ({ link }) => {
      const { rows, incomplete } = await submitted;
      if (incomplete && !rows.length) return missing("The register cannot identify all open fulfilment and downstream steps.");
      return table({
        columns: ["Request", "Item / service", "Current status", "Waiting on", "Since"],
        rows: rows.map((row) => listRow([
          row.id, row.title, row.status === "pending" ? "Waiting for approval" : words(row.status), row.waiting_for, dash,
        ], action("requisitions", { id: row.id }), "Track purchase")),
        max: 5, target: inProgress, empty: "No purchases in progress",
        extra: join("Preview uses creation order. Submission and current-step times are unavailable.",
          incomplete && "Purchases still being fulfilled may be missing."),
      }, link);
    });
    const tiles = ["returned", "progress", "pending-service"];
    return {
      scope: "Own requests and service lines · " + onDate(env.today),
      create: env.can("request.create"),
      desktop: [tiles, ["finish", "services"], "tracking"],
      phone: ["finish", "services", tiles, "tracking"],
      blocks: [
        showReqs && tile("returned", "Returned requests", 4,
          groups.then((rows) => rows.find((group) => group.key === "returned")?.count ?? 0),
          requisitions({ status: "returned" })),
        showReqs && tile("progress", "Purchases in progress", 4,
          submitted.then((result) => result.incomplete ? null : result.rows.length), inProgress,
          "Open fulfilment coverage depends on the requisition register."),
        serviceVisible && tile("pending-service", "Pending service entry", 4, serviceRows?.length, services()),
        finish, svc, tracking,
      ],
    };
  }

  const planning = (tab, params) => action("material-planning/" + tab, params);
  const mrpPath = (run) => "/api/mrp/runs/" + encodeURIComponent(run.no);
  const planningFeeds = ["production_plan", "stock", "bom", "item_master", "open_po"];

  async function selectRuns(env) {
    if (!env.can("mrp.run")) return { candidates: [], selected: null };
    const listing = await tryRead(env.get("/api/mrp/runs"));
    if (listing === null) return { candidates: [], selected: null, failed: true };
    // The list is already permission-filtered. Plant and scenario are only available in the run detail.
    const byNewest = listing.slice().sort((a, b) => byDate(b.run_at, a.run_at) || byId(b.no, a.no));
    if (env.location && !env.scopeKnown) return { candidates: [], selected: null };
    if (!env.location) {
      const selected = byNewest.find((run) => run.no === env.run) || byNewest[0];
      return { candidates: byNewest, selected: selected ? await tryRead(env.get(mrpPath(selected))) : null };
    }
    const details = [];
    for (let start = 0; start < byNewest.length; start += 6) {
      const chunk = await Promise.all(byNewest.slice(start, start + 6).map((run) => tryRead(env.get(mrpPath(run)))));
      details.push(...chunk.filter((run) => run?.parameters?.location === env.location));
    }
    return { candidates: details, selected: details.find((run) => run.no === env.run) || details[0] };
  }

  function planningAdvice(run, items) {
    const lines = byKey(run.lines, (line) => line.line_no);
    const matched = items.filter((item) => lines.has(item.line_no))
      .sort((a, b) => byDate(a.action_due_on, b.action_due_on) || byId(a.id, b.id));
    const groups = new Map();
    for (const item of matched) {
      if (!groups.has(item.line_no)) groups.set(item.line_no, { line: lines.get(item.line_no), items: [] });
      groups.get(item.line_no).items.push(item);
    }
    return [...groups.values()].map(({ line, items: reasons }) => ({
      line, items: reasons, date: reasons[0].action_due_on,
    })).sort((a, b) => byDate(a.date, b.date) || byDate(a.line.need_date, b.line.need_date) || byId(a.line.line_no, b.line.line_no));
  }

  async function planningDashboard(env) {
    const { candidates, selected: run, failed } = await selectRuns(env);
    env.run = run?.no || "";
    const runChoices = candidates.map((item) => [item.no, join(item.no, onDate(item.run_at))]);
    const criteria = { ...scopeParams(env), run: run?.no };
    const runTarget = planning("runs", { ...criteria, id: run?.no });
    const riskTarget = planning("exceptions", { ...criteria, groupBy: "requirement", state: "open", sort: "action_date" });
    const readyTarget = planning("requirements", { ...criteria, id: run?.no, eligibility: "ready_for_stock_check", sort: "order_by" });
    const shortageTarget = planning("shortages", { ...criteria, state: "open", sort: "need_by" });
    const advice = run ? env.get(mrpPath(run) + "/exceptions").then(({ items }) => planningAdvice(run, items)) : Promise.resolve(null);
    const canRelease = env.can("mrp.release");
    const canShortages = env.can("stock.view");
    const currentRun = Boolean(run && run.business_date === env.today && ["done", "released"].includes(run.status));
    const release = run?.status === "done" && currentRun
      ? run.lines.filter((line) => positive(line.release_qty)).sort((a, b) => byDate(a.order_by, b.order_by) || byId(a.line_no, b.line_no))
      : [];
    const shorts = canShortages && run?.material_requests?.length
      ? env.get("/api/shortages").then((rows) => rows.filter((row) =>
        run.material_requests.includes(row.mr_no) && positive(row.short_qty)).sort((a, b) => byDate(a.need_by, b.need_by)
          || byId(a.mr_no, b.mr_no) || byId(a.item_code, b.item_code)))
      : Promise.resolve(run ? [] : null);
    const tiles = ["risk", "ready", "shortage"];
    return {
      locationLabel: "Plant", runChoices, feeds: planningFeeds,
      scope: join("Planning", env.location || (env.scopeKnown ? "Permitted plants" : "Run permission scope"), onDate(env.today)),
      desktop: ["run", tiles, ["risk-list", "risk-chart"], ["ready-list", "shortage-list"]],
      phone: ["run", "risk-list", "ready-list", "shortage-list", tiles, "risk-chart"],
      blocks: [
        card("run", "Planning run and input status", 12, async ({ link }) => {
          if (!run) return failed ? missing("The MRP run register could not be read.")
            : UI.emptyState({ title: "No MRP run in scope", actions: link(runTarget, "Open MRP Runs"), compact: true });
          const unsafe = !currentRun;
          const feedDetail = env.can("admin.erp") && !env.location
            ? await tryRead(env.get("/api/erp/freshness").then((rows) => rows.filter((row) => planningFeeds.includes(row.entity)))) : null;
          return `${link(runTarget, esc(run.no), "doc-no")} · ${esc(inIst(run.run_at))} · ${UI.pill(words(run.status), unsafe ? "waiting" : "info")}
            ${unsafe ? UI.callout("warning", "Review this run before release", note("The selected run is superseded or outside the current business date.")) : ""}
            ${note("Inputs captured at run time and their current validation status are not available yet.")}
            ${feedDetail ? `<dl>${feedDetail.map((row) => `<dt>${esc(words(row.label || row.entity))}</dt>
              <dd>${esc(join(row.last_synced_at ? inIst(row.last_synced_at) : "No data received", row.stale && "Update overdue"))}</dd>`).join("")}</dl>` : ""}
            ${link(runTarget, "Open MRP run", "btn btn-sm")}`;
        }),
        env.can("mrp.run") && tile("risk", "Requirements at risk", 4, advice.then((rows) => currentRun && rows?.length === 0 ? 0 : null),
          riskTarget, "The MRP register does not record which advice has been resolved."),
        canRelease && tile("ready", "Ready for stock check", 4, run && (!currentRun || run.status === "released" || !release.length) ? 0 : null,
          readyTarget, "Release eligibility is checked when the run is released."),
        canShortages && tile("shortage", "Open material shortages", 4,
          shorts.then((rows) => rows && rows.length),
          shortageTarget),
        card("risk-list", "Requirements at risk", 8, async ({ link }) => {
          const rows = await advice;
          if (!rows) return missing("Select an MRP run to review planning exceptions.");
          return table({
            columns: ["Item", numberColumn("Uncovered quantity"), "Need-by", "Next action date", "Exception reason", "Owner"],
            rows: rows.map(({ line, items, date }) => listRow([
              line.item_name || line.item_code, qty(line.net, line.uom), onDate(line.need_date), onDate(date),
              [...new Set(items.map((item) => words(item.kind)))].join(", "), dash,
            ], planning("requirements", { id: run.no, item: line.item_code }), "Review requirement")),
            max: 5, target: riskTarget, empty: "No exceptions in this run",
            extra: rows.length ? "Showing the run’s recorded advice. Next action dates, ownership and resolution state are unavailable." : "",
          }, link);
        }),
        card("risk-chart", "Requirements at risk by action date", 4, async ({ link }) => {
          const rows = await advice;
          if (!rows || !currentRun || rows.some(({ items }) => items.some((item) => !Object.hasOwn(item, "action_due_on")))) {
            return missing("The selected run does not supply a complete set of unresolved requirements with next action dates.");
          }
          return chart("Requirements at risk by action date", dayBuckets(run.business_date, rows, riskTarget, true), link);
        }),
        canRelease && card("ready-list", "Requirements ready for stock check", 7, ({ link }) => {
          if (!run || !currentRun) return missing("Select a current run before reviewing lines for release.");
          return table({
            columns: ["Run", "Item", "Plant", numberColumn("Net buy quantity"), "Order-by"],
            rows: release.map((line) => listRow([
              run.no, line.item_name || line.item_code, run.parameters?.location, qty(line.net, line.uom), onDate(line.order_by),
            ], planning("requirements", { id: run.no, item: line.item_code, tab: "short" }), "Review release")),
            max: 5, target: readyTarget, empty: "No buy lines to review for release",
            extra: release.length ? "These are the run’s proposed buy lines. Eligibility is rechecked at release." : "",
          }, link);
        }),
        card("shortage-list", "Shortages and purchase progress", 5, async ({ link }) => {
          if (!canShortages) return missing("This work view cannot read the scoped shortage projection.");
          const rows = await shorts;
          if (!rows) return missing("Select an MRP run to see its linked material shortages.");
          return table({
            columns: ["Need", "Item", numberColumn("Uncovered quantity"), "Request / PO", "State"],
            rows: rows.map((row) => listRow([
              row.order_no || row.mr_no, row.item_name, qty(row.short_qty, row.uom), row.request_no, words(row.request_status) || "Open",
            ], planning("plan-tracker", { search: row.order_no, run: run.no, mr: row.mr_no }), "Trace purchase")),
            max: 5, target: shortageTarget, empty: "No confirmed shortages linked to this run",
            extra: "The shortage register links purchase requisitions. Linked purchase orders and historical shortage state are unavailable.",
          }, link);
        }),
      ],
    };
  }

  const inbound = (params) => action("goods-receipt/inbound", params);
  const materials = (tab, params) => action("material-requests/" + tab, params);
  const receivingFeeds = ["stock", "open_po", "goods_receipts"];

  // Compare quantities as decimals even when they have more digits than a JS number can represent.
  function outstanding(ordered, received) {
    const parts = [ordered, received].map((value) => formatQty(value).split("."));
    if (!parts.every((part) => part.every((digits) => /^\d+$/.test(digits)))) return false;
    const scale = Math.max(...parts.map((part) => part[1]?.length || 0));
    const scaled = ([whole, fraction = ""]) => BigInt(whole + fraction.padEnd(scale, "0"));
    return scaled(parts[0]) > scaled(parts[1]);
  }

  function earliestLines(rows) {
    const sorted = rows.slice().sort((a, b) => byDate(a.date, b.date) || byId(a.po_no, b.po_no) || byId(a.line_no, b.line_no));
    const found = new Map();
    for (const row of sorted) if (!found.has(poKey(row))) found.set(poKey(row), row);
    return [...found.values()];
  }

  function storeDashboard(env) {
    const canReceive = env.can("grn.create");
    const canStock = env.can("stock.view", "material.manage");
    const canCheck = env.can("material.manage");
    const canShortages = env.can("stock.view");
    const scope = scopeParams(env);
    const inboundTarget = inbound({ ...scope, sort: "due_then_po_line", groupBy: "po_line", dueBasis: "promised" });
    const checksTarget = materials("store-check", { ...scope, status: "proposed", sort: "oldest" });
    const unorderedTarget = action("goods-receipt/unordered", { ...scope, openOnly: true });

    const waiting = canReceive && env.scopeKnown ? env.get("/api/receiving/waiting").then((orders) =>
      earliestLines(orders.filter((order) => atLocation(env, order.ship_to)).flatMap((order) => order.lines
        .filter((line) => outstanding(line.ordered, line.received))
        .map((line) => ({
          po_no: order.id, line_no: line.line_no, name: line.name, supplier: order.supplier,
          date: line.due_source === "promised" ? line.due : null,
        }))))) : Promise.resolve(null);
    const due = canReceive && env.scopeKnown ? env.get(read("/api/receiving/due-today", {
      on: env.today, include_overdue: true, ...scope,
    })).then(({ lines }) => earliestLines(lines
      .filter((line) => line.due_basis === "promised" && positive(line.remaining) && (!env.location || env.location === line.location))
      .map((line) => ({ ...line, date: line.due_on })))) : Promise.resolve(null);
    const requests = canStock && env.scopeKnown
      ? env.get("/api/material-requests").then(({ requests }) => requests.filter((row) => atLocation(env, row.location_code)))
      : Promise.resolve(null);
    const unordered = canReceive && env.scopeKnown
      ? env.get("/api/unordered-receipts?open_only=true")
        .then((rows) => unique(rows.filter((row) => atLocation(env, row.location)), (row) => row.id).length)
      : null;

    const tiles = ["overdue", "due", "checks-kpi", "unordered"];
    return {
      locationLabel: "Plant / store", feeds: receivingFeeds,
      scope: join("Receiving and stock", env.scopeKnown ? env.location || "All authorised stores" : "Store scope unavailable", onDate(env.today)),
      desktop: [tiles, ["receiving", "checks"], ["materials", "workload"]],
      phone: ["receiving", "checks", tiles, "materials", "workload"],
      blocks: [
        canReceive && tile("overdue", "Overdue goods lines", 3, due.then((rows) => rows?.filter((row) => row.date < env.today).length),
          inbound({ ...inboundTarget.params, dueBefore: env.today })),
        canReceive && tile("due", "Goods lines due today", 3, due.then((rows) => rows?.filter((row) => row.date === env.today).length),
          inbound({ ...inboundTarget.params, dueOn: env.today })),
        canCheck && tile("checks-kpi", "Pending stock checks", 3, null, checksTarget, "Personal and team eligibility is unavailable."),
        canReceive && tile("unordered", "Open unordered receipts", 3, unordered, unorderedTarget),
        canReceive && card("receiving", "Goods due today and overdue", 7, async ({ link }) => {
          const [lines, open] = await Promise.all([due, tryRead(waiting)]);
          if (!lines) return missing("The sign-in profile does not supply the Stores work view’s scope.");
          const names = byKey(open || [], poKey);
          return table({
            columns: ["PO / line", "Supplier", "Item", "Promised due", numberColumn("Remaining quantity")],
            rows: lines.map((row) => listRow([
              poKey(row), names.get(poKey(row))?.supplier || row.supplier, names.get(poKey(row))?.name || row.item,
              join(onDate(row.date), row.date < env.today ? "Overdue" : "Due today"), qty(row.remaining, row.uom),
            ], inbound({ ...scope, id: row.po_no, line: row.line_no }), "Open receiving")),
            max: 5, target: inbound({ ...inboundTarget.params, dueThrough: env.today }), empty: "No goods due today or overdue",
          }, link);
        }),
        canCheck && card("checks", "Stock checks awaiting confirmation", 5, async ({ link }) => {
          if (!env.scopeKnown) return missing("The sign-in profile does not supply the Stores work view’s scope.");
          const [checks, heads] = await Promise.all([env.get("/api/store-checks"), requests]);
          const atStore = byKey(heads, (row) => row.no);
          return table({
            columns: ["Check", "Item", "Store", numberColumn("Working-day age"), "Owner / team"],
            rows: checks.filter((row) => atStore.has(row.mr_no))
              .sort((a, b) => byDate(a.created_at, b.created_at) || byId(a.no, b.no))
              .map((row) => listRow([
                row.no, row.lines[0]?.item_name, row.location_name || atStore.get(row.mr_no).location_code, dash, dash,
              ], materials("store-check", { id: row.no, ...scope }), "Open check")),
            max: 5, target: checksTarget, empty: "No proposed stock checks in this store",
            extra: "The register supplies proposed checks. Assignment, team claims and working-day ages are not available yet.",
          }, link);
        }),
        canStock && card("materials", "Material Requests", 7, async ({ link }) => {
          const heads = await requests;
          if (!heads) return missing("The sign-in profile does not supply the Stores work view’s scope.");
          const atStore = byKey(heads, (row) => row.no);
          const shortages = canShortages ? await tryRead(env.get("/api/shortages")) : null;
          const shortageRows = shortages?.filter((row) => atStore.has(row.mr_no) && positive(row.short_qty))
            .sort((a, b) => byDate(a.need_by, b.need_by) || byId(a.mr_no, b.mr_no) || byId(a.item_code, b.item_code));
          const requestRows = heads.filter((head) => head.status === "open").flatMap((head) => head.lines
            .map((line) => ({ ...line, need: head.no, order: head.order_no, date: line.need_by || head.need_by })))
            .sort((a, b) => byDate(a.date, b.date) || byId(a.need, b.need) || byId(a.line_no, b.line_no));
          return UI.tabs("ops-materials-tabs", [
            ...(canShortages ? [{ key: "shortages", label: "Stock shortages", html: shortageRows ? table({
              columns: ["Need", "Item", numberColumn("Open quantity"), "Due"],
              rows: shortageRows.map((row) => listRow([
                row.order_no || row.mr_no, row.item_name, qty(row.short_qty, row.uom), onDate(row.need_by),
              ], materials("shortages", { ...scope, search: row.mr_no, item: row.item_code }), "Review shortage")),
              max: 5, target: materials("shortages", { ...scope, sort: "need_by" }), empty: "No confirmed stock shortages",
            }, link) : missing("Stock shortages could not be read.") }] : []),
            { key: "open", label: "Open material requests", html: table({
              columns: ["Need", "Item", "Need-by", numberColumn("Required"), numberColumn("Reserved"), numberColumn("Issued"), "State"],
              rows: requestRows.map((row) => listRow([
                row.order || row.need, row.item_name, onDate(row.date), qty(row.need_qty, row.uom),
                qty(row.reserved_qty, row.uom), qty(row.issued_qty, row.uom), words(row.status),
              ], materials("material-requests", { ...scope, tab: "open", search: row.need, line: row.line_no }), "Open material request")),
              max: 5, target: materials("material-requests", { ...scope, tab: "open", status: "open", sort: "need_by" }),
              empty: "No open material requests",
            }, link) },
          ], canShortages ? "shortages" : "open");
        }),
        canReceive && card("workload", "Expected receiving workload", 5, async ({ link }) => {
          const rows = await waiting;
          if (rows === null) return missing("A complete receiving queue for the selected store is unavailable.");
          return chart("Expected receiving workload", dayBuckets(env.today, rows, inboundTarget), link) +
            note("Counts open goods PO lines using the recorded promised date. Separate outstanding schedule dates are unavailable.");
        }),
      ],
    };
  }

  const inspections = (params) => action("quality-inspection/pending", { eligibility: "mine", groupBy: "receipt", ...params });
  const holds = (params) => action("quality-holds/holds", { status: "open", eligibility: "mine", ...params });

  async function inspectionQueue(env) {
    if (!env.scopeKnown) return null;
    const [all, cases] = await Promise.all([env.get("/api/receipts"), tryRead(env.get("/api/exceptions?kind=inspection"))]);
    const byReceipt = byKey(cases?.rows || [], (row) => row.ref);
    const pending = unique(all.filter((row) => row.status === "posted" && row.inspection === "pending" && atLocation(env, row.location)),
      (row) => row.id);
    const details = [];
    for (let index = 0; index < pending.length; index += 8) {
      const records = await Promise.all(pending.slice(index, index + 8)
        .map((row) => env.get("/api/receipts/" + encodeURIComponent(row.id)).catch((error) => {
          if (error?.status !== 404) throw error;
          return null;
        })));
      details.push(...records.filter((row) => row?.can_inspect && atLocation(env, row.location)));
    }
    const rows = details.map((row) => ({ ...row, wait: byReceipt.get(row.id) }));
    const due = ({ wait }) => {
      const task = wait?.case;
      return Boolean(task?.overdue || (task?.due_at && istDay.format(new Date(task.due_at)) <= env.today));
    };
    rows.sort((a, b) => Number(due(b)) - Number(due(a))
      || (b.wait?.age_days ?? -1) - (a.wait?.age_days ?? -1) || byDate(a.received_at, b.received_at) || byId(a.id, b.id));
    return { rows, capped: all.length >= 500, hasAges: rows.every((row) => Number.isInteger(row.wait?.age_days)) };
  }

  function holdReasons(rows, target) {
    const classified = new Map();
    let unknown = 0;
    for (const row of rows) {
      const reason = row.reason?.trim();
      if (reason) classified.set(reason, (classified.get(reason) || 0) + 1);
      else unknown += 1;
    }
    const sorted = [...classified].sort((a, b) => b[1] - a[1] || byId(a[0], b[0]));
    const bucket = (label, count, filters) => ({
      label, short: label.length > 22 ? label.slice(0, 20) + "…" : label, count,
      target: action(target.route, { ...target.params, ...filters }),
    });
    const items = sorted.slice(0, 5).map(([label, count]) => bucket(label, count, { reason: label }));
    const other = sorted.slice(5);
    if (other.length) items.push(bucket("Other", other.reduce((count, [, n]) => count + n, 0), { reasons: JSON.stringify(other.map(([label]) => label)) }));
    if (unknown) items.push(bucket("Unclassified", unknown, { unclassified: true }));
    return items;
  }

  function qualityDashboard(env) {
    const canInspect = env.can("grn.inspect");
    const canReview = env.can("stock.quality") && env.can("stock.view");
    const scope = scopeParams(env);
    const inspectionTarget = inspections({ ...scope, sort: "oldest" });
    const holdTarget = holds({ ...scope, sort: "oldest" });
    const pending = canInspect ? inspectionQueue(env) : Promise.resolve(null);
    const held = canReview && env.scopeKnown ? Promise.all([
      env.get(read("/api/inventory/holds", scope)), env.get("/api/exceptions?kind=held_stock&mine=true"),
      env.get(read("/api/inventory", scope)).catch(() => ({ lines: [] })),
    ]).then(([{ holds: rows }, { rows: disposition }, { lines }]) => {
      const cases = byKey(disposition, (row) => row.ref);
      const units = byKey(lines, (row) => JSON.stringify([row.location_code, row.item_code]));
      return unique(rows.filter((row) => atLocation(env, row.location_code) && cases.has("HOLD-" + row.id) && positive(row.left_qty)),
        (row) => row.id).sort((a, b) => byDate(a.held_at, b.held_at) || byId(a.id, b.id)).map((row) => ({
        ...row, task: cases.get("HOLD-" + row.id), unit: units.get(JSON.stringify([row.location_code, row.item_code]))?.uom,
      }));
    }) : Promise.resolve(null);
    const tiles = ["pending", "older", "active"];
    return {
      locationLabel: "Inspection location", scope: join("Inspection and quarantine", env.scopeKnown ? env.location || "All authorised locations" : "Location scope unavailable", onDate(env.today)),
      desktop: [tiles, ["inspection-list", "inspection-age"], ["hold-list", "hold-reasons"]],
      phone: ["inspection-list", "hold-list", tiles, "inspection-age", "hold-reasons"],
      blocks: [
        canInspect && tile("pending", "Pending inspections", 4, pending.then((queue) => queue && !queue.capped ? queue.rows.length : null), inspectionTarget,
          "Totals require the complete eligible receipt register."),
        canInspect && tile("older", "Inspections waiting 8+ working days", 4, pending.then((queue) => queue && !queue.capped && queue.hasAges
          ? queue.rows.filter((row) => row.wait?.age_days >= 8).length : null), inspections({ ...inspectionTarget.params, minAge: 8 })),
        canReview && tile("active", "Active holds", 4, held.then((rows) => rows?.length), holdTarget),
        canInspect && card("inspection-list", "Receipts awaiting inspection", 8, async ({ link }) => {
          const queue = await pending;
          if (!queue) return missing("The sign-in profile does not supply the Quality work view’s location scope.");
          const preview = queue.rows.slice(0, 5);
          const hasLots = preview.some((row) => row.lines.some((line) => line.lot_id));
          const batches = hasLots ? await tryRead(env.get(read("/api/inventory/batches", scope))) : null;
          const byLot = byKey(batches?.batches || [], (lot) => lot.lot_id);
          return table({
            columns: ["Goods Receipt Note", "Item / lot", numberColumn("Working-day age"), "Certificate", "Owner"],
            rows: preview.map((row) => {
              const open = row.lines.filter((line) => line.accepted == null || line.accepted === "");
              const first = open[0];
              const facts = unique(open.filter((line) => line.lot_id).map((line) => ({ id: line.lot_id, lot: byLot.get(line.lot_id) })), (lot) => lot.id);
              const certs = facts.map(({ lot }) => lot?.certificate_verified_at ? "Verified"
                : lot?.certificate_no || lot?.certificate_document_id ? "Awaiting verification" : "Status unavailable");
              return listRow([
                row.id, open.length > 1 ? plural(open.length, "inspection line") : join(first?.name, first?.batch_no),
                row.wait?.age_days, unique(certs, (state) => state).join(", ") || dash, row.wait?.case?.assignee_name || row.wait?.owner,
              ], inspections({ id: row.id }), "Open inspection");
            }),
            max: 5, target: inspectionTarget, empty: "No eligible receipts in the register",
            extra: join(queue.capped && "The receipt register is capped. This is a partial preview.",
              queue.hasAges ? "Working-day age starts at receipt." : "Working-day ages are unavailable for some receipts."),
          }, link);
        }),
        canInspect && card("inspection-age", "Time waiting for inspection", 4, async ({ link }) => {
          const queue = await pending;
          if (!queue || queue.capped || !queue.hasAges) return missing("A complete eligible receipt queue with working-day ages is unavailable.");
          return chart("Time waiting for inspection", [[0, 2], [3, 7], [8, 14], [15, null]].map(([min, max]) => ({
            label: `${max == null ? min + "+" : min + "–" + max} working days`,
            count: queue.rows.filter((row) => row.wait.age_days >= min && (max == null || row.wait.age_days <= max)).length,
            target: inspections({ ...inspectionTarget.params, minAge: min, maxAge: max }),
          })), link, true) + note("Working-day age is measured from receipt. A separate queue-entry date is unavailable.");
        }),
        canReview && card("hold-list", "Stock holds to review", 7, async ({ link }) => {
          const rows = await held;
          if (!rows) return missing("The Quality work view’s location scope is unavailable.");
          return table({
            columns: ["Hold", "Item / lot", numberColumn("Held quantity"), numberColumn("Working-day age"), "Reason", "Owner"],
            rows: rows.map((row) => listRow([
              "HOLD-" + row.id, join(row.item_name, row.reference), qty(row.left_qty, row.unit), row.task.age_days,
              row.reason?.trim() || "Unclassified", row.task.case?.assignee_name || row.task.owner,
            ], holds({ hold: row.id, ...scope }), "Review disposition")),
            max: 5, target: holdTarget, empty: "No open holds await disposition",
          }, link);
        }),
        canReview && card("hold-reasons", "Open holds by reason", 5, async ({ link }) => {
          const rows = await held;
          if (!rows) return missing("The Quality work view’s location scope is unavailable.");
          const items = holdReasons(rows, holdTarget);
          if (!items.length) return UI.emptyState({ title: "No open holds await disposition", compact: true });
          return chart("Open holds by reason", items, link, true);
        }),
      ],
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
