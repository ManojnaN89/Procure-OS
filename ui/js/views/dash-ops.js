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
  const note = (text) => text ? `<p class="cell-muted u-mt-2 u-mb-0">${esc(text)}</p>` : "";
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
      const [value, caption] = await Promise.all([data, explanation]);
      return link(target, `<div class="kpi-label">${esc(title)}</div>
        <div class="kpi-value">${esc(value)}</div>
        ${caption ? `<div class="kpi-sub">${esc(caption)}</div>` : ""}`, "kpi ops-kpi");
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
    const secondary = Boolean(ctx.me?.primary_role_key && ctx.me.primary_role_key !== ctx.role);
    const locations = secondary ? [] : [...new Set(ctx.me?.locations || [])];
    const saved = window.history.state?.opsDashboard;
    const restore = saved?.role === ctx.role && saved.user === ctx.me?.user_id && saved.tenant === ctx.me?.tenant ? saved : null;
    const location = locations.length === 1 ? locations[0] : locations.includes(restore?.location) ? restore.location : "";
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
      ctx, location, locations, today: businessToday(), run: restore?.run || "", get,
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
      const pending = build(env);
      const view = pending && typeof pending.then === "function" ? await pending : pending;
      if (turn !== revision || !host.contains(root)) return;
      const link = linkMarkup.bind(null, links = []);
      blocks = view;
      if (view.run !== undefined) env.run = view.run;
      const workViews = typeof WorkViews !== "undefined" ? WorkViews.keys() : [];
      const filters = `
        ${workViews.length > 1 ? `<label>Work view<select id="ops-work">${optionList(workViews.map((key) => [key, WorkViews.label(key)]), ctx.role)}</select></label>` : ""}
        ${view.locationLabel && locations.length > 1 ? `<label>${esc(view.locationLabel)}
          <select id="ops-location">${optionList([["", "All locations"], ...locations.map((key) => [key, key])], env.location)}</select></label>` : ""}
        ${view.runChoices?.length ? `<label>Run<select id="ops-run">${optionList(view.runChoices, env.run)}</select></label>` : ""}`;
      root.innerHTML = `<div class="ops-grid"><header class="ops-header ops-cell page-header page-header-row" style="--ops-span:12">
        <div><h1>${esc(title)}</h1><p>${esc(view.scope)}</p><div class="cell-muted" data-ops-fresh aria-live="polite"></div></div>
        <div class="page-actions">${view.create ? link(action("requisitions", { id: "new" }), "New purchase request", "btn btn-primary") : ""}
          ${filters.trim() ? `<details class="ops-filter-drawer" open><summary>Dashboard filters</summary><div class="ops-controls">${filters}</div></details>` : ""}
        </div></header></div>`;
      const drawer = root.querySelector(".ops-filter-drawer");
      if (drawer && phone.matches && !focusId) drawer.open = false;
      liveCells = new Map(view.blocks.filter(Boolean).map((block) => {
        const item = document.createElement("div");
        item.className = "ops-cell";
        item.dataset.opsBlock = block.key;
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
      await Promise.all(draws);
      if (turn === revision && updated) root.querySelector("[data-ops-fresh]").textContent = "Dashboard data loaded " + inIst(updated);
    }
    root.addEventListener("click", (event) => {
      const link = event.target.closest("[data-ops-link]") ||
        (!window.getSelection()?.toString() && event.target.closest("[data-ops-row]")?.querySelector("[data-ops-link]"));
      if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      const target = links[Number(link.getAttribute("data-ops-link"))];
      if (!target) return;
      event.preventDefault();
      window.history.replaceState({ ...window.history.state, opsDashboard: {
        user: ctx.me?.user_id, tenant: ctx.me?.tenant, role: ctx.role,
        location: env.location, run: env.run, scroll: window.scrollY,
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
      else return;
      paint(id);
    });
    return paint().then(() => {
      if (restore?.scroll && root.isConnected) window.scrollTo(0, restore.scroll);
    });
  }

  function scopeParams(env) {
    return env.location ? { location: env.location } : {};
  }

  function atLocation(env, location) {
    return (!env.location || env.location === location) && (!env.locations.length || env.locations.includes(location));
  }

  // A read failure in a preview should leave the dashboard and its independent queues usable.
  const tryRead = (promise) => promise.catch(() => null);

  const requisitions = (params) => action("requisitions", { tab: "mine", ...params });
  const services = (params) => action("services", { tab: "todo", ...params });

  function requesterDashboard(env) {
    const canRead = env.can("request.view_own", "request.view", "request.create", "request.submit", "request.approve");
    const toFinish = requisitions({ status: "draft,returned" });
    const inProgress = requisitions({ status: "pending,approved" });
    const mine = canRead && env.get("/api/requisitions").then((rows) => ({
      rows: rows.filter((row) => row.mine), capped: rows.length >= 500,
    }));
    const submitted = canRead && mine.then(({ rows }) => rows.filter((row) => ["pending", "approved"].includes(row.status)));
    const serviceRows = env.get("/api/services/to-confirm").then(({ lines }) => lines.filter((line) => positive(line.left)));
    const tiles = ["returned", "progress", "pending-service"];
    return {
      scope: "Own requests and service lines · " + onDate(env.today),
      create: env.can("request.create"),
      desktop: [tiles, ["finish", "services"], "tracking"],
      phone: ["finish", "services", tiles, "tracking"],
      blocks: [
        canRead && tile("returned", "Returned requests", 4,
          mine.then(({ rows }) => rows.filter((row) => row.status === "returned").length),
          requisitions({ status: "returned" }), "Own returns in the latest 500 requisitions."),
        canRead && tile("progress", "Purchases in progress", 4, submitted.then((rows) => rows.length),
          inProgress, "Own requests awaiting approval or approved and still open, in the latest 500 requisitions."),
        tile("pending-service", "Pending service entry", 4, serviceRows.then((rows) => rows.length),
          services(), "Own PO lines with service quantity left to confirm."),
        canRead && card("finish", "Requests to finish", 7, async ({ link }) => {
          const { rows, capped } = await mine;
          const drafts = rows.filter((row) => ["draft", "returned"].includes(row.status))
            .sort((a, b) => Number(b.status === "returned") - Number(a.status === "returned"));
          const preview = await Promise.all(drafts.slice(0, 5).map(async (row) => ({
            ...row, record: await tryRead(env.get("/api/requisitions/" + encodeURIComponent(row.id))),
          })));
          return table({
            columns: ["Request", "Item / service", "State or return reason", "Need-by / raised"],
            rows: preview.map(({ id, title, status, record, created_at }) => listRow([
              id, title, (status === "returned" && record?.approval?.steps.find((step) => step.status === "returned")?.comment)
                || words(status),
              record?.need_by ? onDate(record.need_by) : `Raised ${onDate(created_at)}`,
            ], action("requisitions", { id }), "Resume request")),
            max: 5, target: toFinish, empty: "No drafts or returns in this register",
            extra: join("Returns first, then drafts. Dates use the need-by date when recorded.", capped && "Latest 500 company requisitions."),
          }, link);
        }),
        card("services", "Services awaiting confirmation", 5, async ({ link }) => table({
          columns: ["Supplier", "Service / PO line", "Need-by", numberColumn("Remaining quantity")],
          rows: (await serviceRows).map((row) => listRow([
            row.supplier, join(row.name, poKey(row)), onDate(row.need_by), qty(row.left, row.uom),
          ], services({ po: row.po_no, line: row.line_no }), "Confirm service")),
          max: 4, target: services(), empty: "No services awaiting confirmation",
          extra: "Dates are the PO line’s need-by dates.",
        }, link)),
        canRead && card("tracking", "Purchases in progress", 12, async ({ link }) => table({
          columns: ["Request", "Item / service", "Current status", "Waiting on", "Raised"],
          rows: (await submitted).map((row) => listRow([
            row.id, row.title, row.status === "pending" ? "Waiting for approval" : "Approved",
            row.waiting_for || (row.status === "pending" ? "Approver" : "Purchasing"), onDate(row.created_at),
          ], action("requisitions", { id: row.id }), "Track purchase")),
          max: 5, target: inProgress, empty: "No open approved requests or requests awaiting approval in this register",
          extra: "Newest first by request creation date. Open approved requests still have lines to order.",
        }, link)),
      ],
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
        id: line.line_no, item: line.item_name || line.item_code, quantity: qty(positive(line.net) ? line.net : reasons[0]?.qty, line.uom),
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

  function readResult(result) {
    if (result.status === "rejected") throw result.reason;
    return result.value;
  }

  async function planningDashboard(env) {
    const scope = scopeParams(env);
    const planTarget = planning("plan-tracker", scope);
    const [selected, imported, inventory] = await Promise.allSettled([
      selectRuns(env),
      env.get("/api/trace/plan").then(({ lines }) => lines.filter((row) => atLocation(env, row.location_code))),
      env.get(read("/api/inventory", scope)).then(({ lines }) => lines.filter((row) => atLocation(env, row.location_code) && lowStock(row))),
    ]);
    const { candidates = [], run } = selected.value || {};
    const runChoices = candidates.map((row) => [row.no, join(row.no, onDate(row.run_at))]);
    const runTarget = planning("runs", { ...scope, id: run?.no });
    const requirements = run ? planning("requirements", { ...scope, id: run.no }) : planTarget;
    const riskBasis = run
      ? "Counts run lines with an exception or net shortfall. Dates use the exception’s target or current date, then the order-by or need-by date."
      : "Counts imported plan lines waiting on a step or blocked. Dates use the production need-by date.";
    const readinessBasis = run
      ? "Counts buy lines with a positive release quantity on the current, unreleased run."
      : "Counts imported plan lines awaiting MRP or a stock check.";
    const risk = run ? env.get(mrpPath(run) + "/exceptions").then(({ items }) => runRisks(run, items))
      : Promise.resolve().then(() => planPreview(readResult(imported).filter(planRisk), planTarget));
    const release = Promise.resolve().then(() => run
      ? (run.business_date === env.today && run.status === "done" ? run.lines.filter((line) => positive(line.release_qty)) : [])
        .map((line) => ({
          id: run.no, item: line.item_name || line.item_code, plant: run.parameters.location,
          quantity: qty(line.release_qty, line.uom), date: line.order_by || line.need_date,
          state: "Proposed buy", target: planning("requirements", { id: run.no, item: line.item_code, tab: "short" }),
        })).sort(planSort)
      : planPreview(readResult(imported).filter(planReady), planTarget));
    const shortageRows = (imported.value || []).filter((row) => planStage(row, "shortage")?.no);
    const usePlanShortages = shortageRows.length > 0;
    const shortageTarget = usePlanShortages ? planTarget : stockLink(scope);
    const shorts = Promise.resolve().then(() => usePlanShortages ? shortageRows.map((row) => {
      const shortage = planStage(row, "shortage");
      const request = planStage(row, "request");
      return listRow([
        row.plan_no, row.item_name, shortage.detail, request?.no || request?.detail || "Awaiting requisition", row.stage_name,
      ], planning("plan-tracker", { ...scope, search: row.plan_no }), "Trace purchase");
    }) : readResult(inventory).map((row) => listRow([
      row.location_name, row.item_name, qty(row.on_hand, row.uom), qty(row.on_order, row.uom), words(row.status),
    ], stockLink(scope, row), "Open stock")));
    const shortageBasis = usePlanShortages
      ? "Counts plan lines with a confirmed shortage recorded in the plan tracker."
      : "Counts item-location balances at stockout, below safety stock or at reorder.";
    const tiles = ["risk", "ready", "shortage"];
    const canRelease = env.can("mrp.release");
    return {
      locationLabel: "Plant", runChoices, run: run?.no || "",
      scope: join("Planning", env.location || "All locations", onDate(env.today)),
      desktop: ["run", tiles, ["risk-list", "risk-chart"], ["ready-list", "shortage-list"]],
      phone: ["run", "risk-list", "ready-list", "shortage-list", tiles, "risk-chart"],
      blocks: [
        card("run", "Planning run and input status", 12, ({ link }) => {
          readResult(selected);
          if (run) {
            const inputCounts = join(plural(run.lines.length, "requirement line"),
              plural(Object.keys(run.bom_versions).length, "BOM version"),
              plural(Object.keys(run.policy_revisions).length, "item policy revision"));
            return `${link(runTarget, esc(run.no), "doc-no")} · ${esc(inIst(run.run_at))} · ${UI.pill(words(run.status), "info")}
              ${note(join(run.parameters.location, "Business date " + onDate(run.business_date), "Run by " + run.by))}
              <p class="cell-muted u-mt-2">${link(runTarget, esc(inputCounts))}</p>
              ${link(runTarget, "Open MRP run", "btn btn-sm")}`;
          }
          const rows = readResult(imported);
          const latest = rows.map((row) => planStage(row, "erp")?.at).filter(Boolean).sort().at(-1);
          return link(planTarget, esc(plural(rows.length, "open production plan line")), "doc-no")
            + note(join("Imported production plan", latest && "Latest input " + onDate(latest)))
            + `<div class="u-mt-2">${link(planTarget, "Open production plan", "btn btn-sm")} ${link(runTarget, "Open MRP runs", "btn btn-sm")}</div>`;
        }),
        tile("risk", run ? "Requirements at risk" : "Plan lines waiting", 4, risk.then((rows) => rows.length), requirements, riskBasis),
        canRelease && tile("ready", run ? "Ready for stock check" : "Plan lines awaiting MRP or stock check", 4,
          release.then((rows) => rows.length), requirements, readinessBasis),
        tile("shortage", usePlanShortages ? "Plan lines with shortages" : "Low-stock positions", 4, shorts.then((rows) => rows.length),
          shortageTarget, shortageBasis),
        card("risk-list", run ? "Requirements at risk" : "Production plan waiting on a step", 8, async ({ link }) => table({
          columns: ["Item", numberColumn(run ? "Requirement quantity" : "Planned quantity"), "Need-by", run ? "Action date" : "Plan",
            "Reason / stage", run ? "Run by" : "Waiting on"],
          rows: (await risk).map((row) => listRow([
            row.item, row.quantity, onDate(row.need), run ? onDate(row.date) : row.id, row.state, row.owner,
          ], row.target, run ? "Review requirement" : "Review plan")),
          max: 5, target: requirements, empty: run ? "No shortfall or exceptions in this run" : "No imported plan lines waiting",
          extra: riskBasis,
        }, link)),
        card("risk-chart", run ? "Requirements at risk by action date" : "Waiting plan lines by need-by date", 4, async ({ link }) =>
          chart(run ? "Requirements at risk by action date" : "Waiting plan lines by need-by date",
            dayBuckets(env.today, await risk, requirements, true), link) + note(riskBasis)),
        canRelease && card("ready-list", run ? "Requirements ready for stock check" : "Plan lines awaiting MRP or stock check", 7, async ({ link }) => table({
          columns: [run ? "Run" : "Plan", "Item", "Plant", numberColumn(run ? "Release quantity" : "Planned quantity"),
            run ? "Order-by" : "Need-by", "Stage"],
          rows: (await release).map((row) => listRow([
            row.id, row.item, row.plant, row.quantity, onDate(row.date), row.state,
          ], row.target, run ? "Review release" : "Review plan")),
          max: 5, target: requirements, empty: run ? "No buy lines ready for release" : "No plan lines awaiting MRP or a stock check",
          extra: readinessBasis,
        }, link)),
        card("shortage-list", usePlanShortages ? "Shortages and purchase progress" : "Low stock and incoming supply", 5, async ({ link }) => table({
          columns: usePlanShortages ? ["Plan", "Item", "Confirmed shortage", "Requisition", "Stage"]
            : ["Location", "Item", numberColumn("On hand"), numberColumn("On order"), "State"],
          rows: await shorts, max: 5, target: shortageTarget,
          empty: usePlanShortages ? "No confirmed shortages on the open plan" : "No low-stock positions", extra: shortageBasis,
        }, link)),
      ],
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

  function storeDashboard(env) {
    const canReceive = env.can("grn.create");
    const canStock = env.can("stock.view", "material.manage");
    const canCheck = env.can("material.manage");
    const canShortages = env.can("stock.view");
    const scope = scopeParams(env);
    const inboundTarget = inbound(scope);
    const checksTarget = materials("store-check", scope);
    const unorderedTarget = action("goods-receipt/unordered", { ...scope, openOnly: true });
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
      .then((rows) => rows.filter((row) => atLocation(env, row.location)).length);
    const tiles = ["overdue", "due", "checks-kpi", "unordered"];

    return {
      locationLabel: "Plant / store",
      scope: join("Receiving and stock", env.location || "All locations", onDate(env.today)),
      desktop: [tiles, ["receiving", "checks"], ["materials", "workload"]],
      phone: ["receiving", "checks", tiles, "materials", "workload"],
      blocks: [
        canReceive && tile("overdue", "Overdue goods lines", 3, due.then((rows) => rows.filter((row) => row.overdue).length),
          inbound({ ...scope, dueBefore: env.today }), dateBasis),
        canReceive && tile("due", "Goods lines due today", 3, due.then((rows) => rows.filter((row) => row.due_on === env.today).length),
          inbound({ ...scope, dueOn: env.today }), dateBasis),
        canCheck && tile("checks-kpi", "Pending stock checks", 3, checks.then((rows) => rows.length), checksTarget,
          "Counts proposed checks at the selected stores."),
        canReceive && tile("unordered", "Open unordered receipts", 3, unordered, unorderedTarget,
          "Counts open goods receipts raised without a PO."),
        canReceive && card("receiving", "Goods to receive", 7, async ({ link }) => {
          const [dated, open] = await Promise.all([tryRead(due), tryRead(waiting)]);
          const names = byKey(open || [], poKey);
          if (dated?.length) return table({
            columns: ["PO / line", "Supplier", "Item", "Due", numberColumn("Remaining quantity")],
            rows: dated.map((row) => listRow([
              poKey(row), names.get(poKey(row))?.supplier || row.supplier, names.get(poKey(row))?.item || row.item,
              join(onDate(row.due_on), row.overdue ? "Overdue" : "Due today"), qty(row.remaining, row.uom),
            ], inbound({ ...scope, id: row.po_no, line: row.line_no }), "Open receiving")),
            max: 5, target: inbound({ ...scope, dueThrough: env.today }), extra: dateBasis,
          }, link);
          return table({
            columns: ["PO / line", "Supplier", "Item", "Due", numberColumn("Ordered"), numberColumn("Received")],
            rows: (open || await waiting).map((row) => listRow([
              poKey(row), row.supplier, row.item, onDate(row.date), qty(row.ordered, row.uom), qty(row.received, row.uom),
            ], inbound({ ...scope, id: row.po_no, line: row.line_no }), "Open receiving")),
            max: 5, target: inboundTarget, empty: "No open goods PO lines",
            extra: join(dated && open?.length && "Nothing due today or overdue. Showing the next open goods lines.", dateBasis),
          }, link);
        }),
        canCheck && card("checks", "Stock checks awaiting confirmation", 5, async ({ link }) => table({
          columns: ["Check", "Item", "Store", numberColumn("Calendar-day age"), "Team"],
          rows: (await checks).map((row) => listRow([
            row.no, row.lines.length > 1 ? plural(row.lines.length, "item line") : row.lines[0]?.item_name,
            row.location_name, calendarAge(env.today, businessDay(row.created_at)), "Stores",
          ], materials("store-check", { id: row.no, ...scope }), "Open check")),
          max: 5, target: checksTarget, empty: "No proposed stock checks in scope",
          extra: "Age is measured from proposal creation.",
        }, link)),
        canStock && card("materials", "Material Requests", 7, async ({ link }) => {
          const [heads, shortResult] = await Promise.all([requests, canShortages ? tryRead(shortages) : null]);
          const requestRows = heads.filter((head) => head.status === "open").flatMap((head) => head.lines.filter((line) => line.status === "open")
            .map((line) => ({ ...line, need: head.no, order: head.order_no, date: line.need_by || head.need_by })))
            .sort((a, b) => byDate(a.date, b.date) || byId(a.need, b.need) || byId(a.line_no, b.line_no));
          const shortageTarget = materials("shortages", scope);
          const requestsTarget = materials("material-requests", scope);
          return UI.tabs("ops-materials-tabs", [
            ...(canShortages ? [{ key: "shortages", label: "Stock shortages", html: shortResult ? table({
              columns: ["Need", "Item", numberColumn("Confirmed short"), "Need-by"],
              rows: shortResult.map((row) => listRow([
                row.order_no || row.mr_no, row.item_name, qty(row.short_qty, row.uom), onDate(row.need_by),
              ], materials("shortages", { ...scope, search: row.mr_no, item: row.item_code }), "Review shortage")),
              max: 5, target: shortageTarget, empty: "No confirmed stock shortages",
              extra: "Quantities from the latest confirmed check on each material request.",
            }, link) : UI.errorState({ title: "Stock shortages could not load", text: "Reload the page to try again." }) }] : []),
            { key: "open", label: "Open material requests", html: table({
              columns: ["Need", "Item", "Need-by", numberColumn("Required"), numberColumn("Reserved"), numberColumn("Issued")],
              rows: requestRows.map((row) => listRow([
                row.order || row.need, row.item_name, onDate(row.date), qty(row.need_qty, row.uom),
                qty(row.reserved_qty, row.uom), qty(row.issued_qty, row.uom),
              ], materials("material-requests", { ...scope, tab: "open", search: row.need }), "Open material request")),
              max: 5, target: requestsTarget, empty: "No open material request lines",
              extra: "Quantities are the current request, reservation and issue balances.",
            }, link) },
          ], shortResult?.length ? "shortages" : "open");
        }),
        canReceive && card("workload", "Expected receiving workload", 5, async ({ link }) =>
          chart("Expected receiving workload", dayBuckets(env.today, await waiting, inboundTarget, true), link)
          + note("Counts open goods PO lines. " + dateBasis)),
      ],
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
      label, short: label.length > 21 ? label.slice(0, 20) + "…" : label, count,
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

  function qualityDashboard(env) {
    const canInspect = env.can("grn.inspect");
    const canReview = env.can("stock.view", "replenishment.run", "audit.view");
    const scope = scopeParams(env);
    const inspectionTarget = inspections({ ...scope, eligibility: "mine" });
    const holdTarget = holds(scope);
    const pending = canInspect && inspectionQueue(env);
    const aged = canInspect && inspectionAges(env, pending);
    const held = canReview && env.get(read("/api/inventory/holds", scope)).then(({ holds: rows }) =>
      rows.filter((row) => atLocation(env, row.location_code) && positive(row.left_qty)));
    const tiles = ["pending", "older", "active"];
    return {
      locationLabel: "Inspection location", scope: join("Inspection and quarantine", env.location || "All locations", onDate(env.today)),
      desktop: [tiles, ["inspection-list", "inspection-age"], ["hold-list", "hold-reasons"]],
      phone: ["inspection-list", "hold-list", tiles, "inspection-age", "hold-reasons"],
      blocks: [
        canInspect && tile("pending", "Pending inspections", 4, pending.then((rows) => rows.length), inspectionTarget,
          "Counts eligible posted receipts awaiting inspection in the latest 500 receipts."),
        canInspect && tile("older", "Inspections waiting 8+ days", 4,
          aged.then(({ rows }) => rows.filter((row) => row.age >= 8).length),
          inspections({ ...inspectionTarget.params, minAge: 8 }), aged.then(({ caption }) => caption)),
        canReview && tile("active", "Active holds", 4, held.then((rows) => rows.length), holdTarget,
          "Counts open stock holds with a positive remaining quantity."),
        canInspect && card("inspection-list", "Receipts awaiting inspection", 8, async ({ link }) => {
          const { rows, days, caption } = await aged;
          const preview = rows.slice(0, 5);
          const batches = canReview && preview.some((row) => row.lines.some((line) => line.lot_id))
            ? await tryRead(env.get(read("/api/inventory/batches", scope))) : null;
          const byLot = byKey(batches?.batches || [], (lot) => lot.lot_id);
          return table({
            columns: ["Goods Receipt Note", "Item / lot", numberColumn(days), "Certificate", "Owner / team"],
            rows: preview.map((row) => {
              const lines = row.lines.filter((line) => line.accepted == null);
              const first = lines[0];
              const certificates = [...new Set(lines.map((line) => certificateState(line, byLot)))];
              return listRow([
                row.id, lines.length > 1 ? plural(lines.length, "inspection line") : join(first?.name, first?.batch_no) || row.po_no,
                row.age, certificates.join(", ") || "Receipt pending", row.owner,
              ], inspections({ id: row.id, ...scope }), "Open inspection");
            }),
            max: 5, target: inspectionTarget, empty: "No eligible receipts awaiting inspection in this register",
            extra: caption,
          }, link);
        }),
        canInspect && card("inspection-age", "Time waiting for inspection", 4, async ({ link }) => {
          const { rows, days, caption } = await aged;
          const items = [[0, 2], [3, 7], [8, 14], [15, null]].map(([min, max]) => ({
            label: `${max == null ? min + "+" : min + "–" + max} ${days.toLowerCase()}`,
            count: rows.filter((row) => row.age != null && row.age >= min && (max == null || row.age <= max)).length,
            target: inspections({ ...inspectionTarget.params, minAge: min, maxAge: max }),
          }));
          if (rows.some((row) => row.age == null)) items.push({
            label: "Undated", count: rows.filter((row) => row.age == null).length, target: inspectionTarget,
          });
          return chart("Time waiting for inspection", items, link, true) + note(caption);
        }),
        canReview && card("hold-list", "Stock holds to review", 7, async ({ link }) => {
          const [rows, stock] = await Promise.all([held, tryRead(env.get(read("/api/inventory", scope)))]);
          const stockKey = (row) => JSON.stringify([row.location_code, row.item_code]);
          const units = byKey(stock?.lines || [], stockKey);
          return table({
            columns: ["Hold", "Item / reference", numberColumn("Held quantity"), numberColumn("Calendar-day age"), "Reason", "Held by"],
            rows: rows.map((row) => listRow([
              "HOLD-" + row.id, join(row.item_name, row.reference), qty(row.left_qty, units.get(stockKey(row))?.uom),
              calendarAge(env.today, businessDay(row.held_at)), row.reason?.trim() || "Unclassified", row.held_by || words(row.source),
            ], holds({ hold: row.id, ...scope }), "Open hold")),
            max: 5, target: holdTarget, empty: "No open stock holds",
            extra: "Shows remaining held quantity and calendar days since the hold was recorded.",
          }, link);
        }),
        canReview && card("hold-reasons", "Open holds by reason", 5, async ({ link }) => {
          const items = holdReasons(await held, holdTarget);
          return chart("Open holds by reason", items.length ? items : [{ label: "Active holds", count: 0, target: holdTarget }], link, true)
            + note("Counts active stock holds by their recorded reason.");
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
