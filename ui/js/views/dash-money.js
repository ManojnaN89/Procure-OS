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

  function installStyles() {
    if (document.getElementById("money-dashboard-styles")) return;
    const style = document.createElement("style");
    style.id = "money-dashboard-styles";
    style.textContent = `
      .money-grid { display:grid; grid-template-columns:repeat(12,minmax(0,1fr)); gap:20px; align-items:start; }
      .money-grid > [data-money-card] { grid-column:span var(--money-span); min-width:0; }
      .money-header { grid-column:1/-1; margin:0; }
      .money-controls > summary { display:none; }
      .money-controls .money-filters { display:flex; flex-wrap:wrap; align-items:end; gap:var(--space-3); }
      .money-controls label { display:grid; gap:var(--space-1); }
      .money-grid .card-body { min-width:0; }
      .money-grid .card-body > .table-wrap { max-width:100%; overflow:auto; }
      .money-grid td { overflow-wrap:anywhere; }
      .money-grid td:last-child a { white-space:normal; }
      .money-list tr[data-money-row] { cursor:pointer; }
      .money-list tr[data-money-row]:focus-within { background:var(--color-hover); }
      .money-grid .money-gap .kpi-value { font-size:var(--text-base); }
      .money-comparison { font-size:var(--text-sm); padding:var(--space-1) var(--space-2); }
      .money-chart { display:grid; gap:var(--space-2); margin-bottom:var(--space-3); }
      .money-chart-row { display:grid; gap:var(--space-1); }
      .money-chart-row svg { display:block; width:100%; height:20px; overflow:visible; }
      .money-chart-axis { stroke:var(--color-border-strong); pointer-events:none; }
      .money-chart a:hover rect, .money-chart a:focus-visible rect { stroke:var(--color-text); stroke-width:2; }
      .money-chart a:focus-visible { outline:none; }
      .money-scroll-chart { overflow:auto; }
      .money-scroll-chart svg { display:block; width:100%; min-width:34rem; }
      .money-heat { display:grid; gap:var(--space-2); }
      .money-heat svg { width:100%; min-width:30rem; }
      .money-grid svg text { fill:var(--color-text); font-family:var(--font-sans); }
      .money-grid .money-heat svg .money-heat-word { fill:var(--color-text); }
      .money-chart-details { margin-top:var(--space-3); }
      .money-chart-details summary { cursor:pointer; }
      .money-chart-key { display:flex; flex-wrap:wrap; gap:var(--space-2); padding:0; list-style:none; font-size:var(--text-sm); }
      .money-chart-key i { display:inline-block; width:.65em; height:.65em; margin-right:var(--space-1); }
      @media (max-width:1050px) {
        .money-grid > [data-money-card] { grid-column:1/-1; }
        .money-grid > [data-money-kpi] { grid-column:span 6; }
        .money-controls > summary { display:list-item; cursor:pointer; margin-bottom:var(--space-2); }
        .money-list .data-table { min-width:0; }
        .money-list thead { position:absolute; width:1px; height:1px; overflow:hidden; clip-path:inset(50%); }
        .money-list tr { display:grid; padding:var(--space-2) 0; border-top:1px solid var(--color-border); }
        .money-list .data-table td { display:flex; justify-content:space-between; align-items:baseline; gap:var(--space-2); text-align:right; border:0; padding:var(--space-1) var(--space-2); }
        .money-list td::before { content:attr(data-caption); font-weight:var(--weight-semibold); text-align:left; }
        .money-list td:first-child { order:-2; }
        .money-list td:last-child { order:-1; justify-content:flex-end; }
        .money-list td:last-child::before { content:none; }
      }
      @media (max-width:400px) { .money-grid > [data-money-kpi] { grid-column:1/-1; } }
    `;
    document.head.append(style);
  }

  function options(values, selected) {
    return values.map(([value, label]) => `<option value="${esc(value)}"${String(value) === String(selected) ? " selected" : ""}>${esc(label)}</option>`).join("");
  }

  function permittedLayout(layout, allowed) {
    let width = 0;
    let row = [];
    return layout.flatMap(([id, span, grant]) => {
      width += span;
      if (!grant || allowed(...grant)) row.push([id, span]);
      if (width < 12) return [];
      const grantedWidth = row.reduce((total, [, cols]) => total + cols, 0);
      const expanded = row.map(([key, cols]) => [key, Math.round(12 * cols / grantedWidth)]);
      row = [];
      width = 0;
      return expanded;
    });
  }

  function render(host, ctx, role, layout, build) {
    installStyles();
    const today = businessToday();
    const locations = ctx.me?.locations || [];
    const fyStart = `${Number(today.slice(0, 4)) - (today.slice(5, 7) < "04" ? 1 : 0)}-04`;
    const identity = [ctx.me?.tenant, ctx.me?.user_id, role].join(":");
    const previous = remembered.get(identity);
    const state = {
      period: "7", plant: "", gstPeriod: "", runDate: today, month: today.slice(0, 7),
      dimension: locations.length ? "location" : "cost_centre", connection: "",
      ...(previous?.day === today ? previous.filters : {}),
    };
    if (!locations.includes(state.plant)) state.plant = "";
    if (locations.length) state.dimension = "location";
    const remember = (scroll) => remembered.set(identity, { day: today, filters: { ...state }, scroll });
    const allowed = (...permissions) => permissions.some((permission) => ctx.me?.permissions?.includes(permission));
    const workViews = typeof WorkViews === "undefined" ? [] : WorkViews.keys();
    const media = window.matchMedia("(max-width: 1050px)");
    const allowedBlocks = permittedLayout(layout.desktop, allowed);
    const slotsHTML = allowedBlocks.map(([id, span]) =>
      `<div data-money-card="${id}" ${id.startsWith("kpi-") ? "data-money-kpi" : ""} style="--money-span:${span}"></div>`).join("");
    host.innerHTML = `<div class="money-grid">
      <header class="page-header money-header">
        <h1>${TITLES[role]}</h1>
        <p data-money-scope></p>
        <details class="money-controls"${media.matches ? "" : " open"}><summary>Filters</summary>
          <div class="money-filters">
            ${workViews.length > 1 ? `<label>Work view<select data-money-filter="workView">${options(workViews.map((key) => [key, WorkViews.label(key)]), role)}</select></label>` : ""}
            ${role === "ap" && allowed("invoice.view") ? `<label>GRNI comparison<select data-money-filter="period">${options(periods, state.period)}</select></label>` : ""}
            ${locations.length > 1 && role !== "admin" ? `<label>${role === "ap" ? "GRNI plant" : "Budget plant"}<select data-money-filter="plant">
              ${options([["", "All assigned plants"], ...locations.map((plant) => [plant, plant])], state.plant)}</select></label>` : ""}
            ${role === "finance" ? `<label>Payment run date<input type="date" value="${esc(state.runDate)}" data-money-filter="runDate"></label>
              ${allowed("payment.view") ? `<label>Close through month<input type="month" min="${esc(fyStart)}" max="${esc(today.slice(0, 7))}" value="${esc(state.month)}" data-money-filter="month"></label>` : ""}
              ${allowed("budget.view") && !locations.length ? `<label>Budget dimension<select data-money-filter="dimension">${options([["cost_centre", "Cost centres"], ["location", "Sites"]], state.dimension)}</select></label>` : ""}` : ""}
            ${role === "admin" && allowed("admin.erp") ? '<label data-money-connections hidden>Connection<select data-money-filter="connection"></select></label>' : ""}
          </div>
        </details>
        <p class="muted" data-money-freshness role="status">Data last updated —</p>
      </header>${slotsHTML}
    </div>`;
    const root = host.firstElementChild;
    const slots = new Map([...root.querySelectorAll("[data-money-card]")].map((slot) => [slot.dataset.moneyCard, slot]));
    const freshness = root.querySelector("[data-money-freshness]");
    const scopeSummary = root.querySelector("[data-money-scope]");
    const connections = root.querySelector("[data-money-connections]");
    let generation = 0;
    let targets = [];
    let seenOnScreen = false;

    function arrange() {
      const order = media.matches ? layout.phone : layout.desktop.map(([id]) => id);
      for (const id of order) if (slots.has(id)) root.append(slots.get(id));
      root.querySelector(".money-controls").open = !media.matches;
    }
    arrange();
    // DOM order follows the layout so keyboard navigation follows the visible order.
    const observer = new ResizeObserver(() => {
      if (root.isConnected) seenOnScreen = true;
      if (seenOnScreen && !root.isConnected) observer.disconnect();
      if (root.isConnected && root.dataset.phone !== String(media.matches)) {
        root.dataset.phone = String(media.matches);
        arrange();
      }
    });
    observer.observe(root);

    function destination(route, params = {}) {
      const { id, ...filters } = params;
      const href = query(`#/${route}${id == null ? "" : `/${encodeURIComponent(id)}`}`, filters);
      return { index: targets.push([route, params]) - 1, href };
    }

    function attrs(route, params) {
      const { index, href } = destination(route, params);
      return `href="${esc(href)}" data-money-link="${index}"`;
    }

    const link = (label, route, params, cls = "") => `<a ${attrs(route, params)} class="${cls}">${esc(label)}</a>`;
    const mark = (label, route, params, shape) => `<a ${attrs(route, params)} tabindex="0" aria-label="${esc(label)}"><title>${esc(label)}</title>${shape}</a>`;
    root.addEventListener("click", (event) => {
      const target = event.target.closest("[data-money-link], [data-money-row]");
      if (!target) return;
      event.preventDefault();
      remember(window.scrollY);
      ctx.openRoute(...targets[Number(target.dataset.moneyLink ?? target.dataset.moneyRow)]);
    });

    const empty = (title) => UI.emptyState({ title, compact: true });
    function metric(label, value, route, params, { basis = "", comparison = null } = {}) {
      const target = destination(route, params);
      const current = UI.kpi({ label, value: String(value), sub: basis, href: target.href })
        .replace("<a ", `<a data-money-link="${target.index}" `);
      if (comparison) {
        return current + `<div class="money-comparison">${link(comparison.label, route, comparison.params)}<br>
          ${esc(`Latest ${comparison.latest} · Previous ${comparison.previous}`)}</div>`;
      }
      return current;
    }

    function list({ title, sub = "", headers, rows, limit = 5, route, params, none, controls = "" }) {
      const body = rows.length ? `<div class="table-wrap money-list">
        <table class="data-table" role="table">
          <thead><tr>${headers.map((heading) => `<th scope="col">${esc(heading)}</th>`).join("")}<th scope="col">Action</th></tr></thead>
          <tbody>${rows.slice(0, limit).map((row) => {
            const target = destination(row.route || route, { ...params, ...row.params });
            return `<tr data-money-row="${target.index}" role="row">
              ${row.cells.map((cell, i) => `<td role="cell" data-caption="${esc(headers[i])}"${cell?.num !== undefined ? ' class="num"' : ""}>${esc(cell?.num ?? cell ?? "—")}</td>`).join("")}
              <td role="cell"><a class="btn btn-sm" href="${esc(target.href)}" data-money-link="${target.index}"${row.label ? ` aria-label="${esc(row.label)}"` : ""}>${esc(row.action)}</a></td>
            </tr>`;
          }).join("")}</tbody>
        </table></div>` : empty(none || "Nothing in this queue");
      return UI.card({ title: esc(title), sub: esc(sub), actions: controls + link("View all", route, params, "btn btn-sm"), body });
    }

    function chartTable(headers, rows) {
      return `<details class="money-chart-details"><summary>View data table</summary>
        <div class="table-wrap"><table class="data-table">
          <thead><tr>${headers.map((heading) => `<th scope="col">${esc(heading)}</th>`).join("")}</tr></thead>
          <tbody>${rows.map(([head, ...cells]) => `<tr><th scope="row">${head}</th>${cells.map((cell) => `<td class="num">${cell}</td>`).join("")}</tr>`).join("")}</tbody>
        </table></div></details>`;
    }

    function stateCard(title, body, route, params) {
      return UI.card({ title: esc(title), actions: route ? link("View all", route, params, "btn btn-sm") : "", body });
    }

    async function refresh() {
      const serial = ++generation;
      const selected = { ...state };
      const loc = selected.plant ? [selected.plant] : locations;
      const plantParams = loc.length > 1 ? { locations: loc.join(",") } : loc.length ? { location: loc[0] } : {};
      const reads = new Map();
      targets = [];
      let lastRead;
      let externalFreshness;
      function paintFreshness() {
        if (serial !== generation) return;
        const value = externalFreshness === undefined ? lastRead && stamp(lastRead) : externalFreshness;
        freshness.textContent = `Data last updated ${value || "—"}`;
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
      let stage = ctx.me?.company_state;
      let connectionName;
      function paintScope() {
        if (serial !== generation) return;
        const roleScope = role === "admin" ? describe(connectionName, stage && `Readiness stage ${words(stage)}`)
          : loc.length ? `${role === "ap" ? "GRNI" : "Budget"}: ${loc.join(", ")}` : "Company scope";
        scopeSummary.textContent = describe(ctx.me?.tenant_name, roleScope, `Business date ${dateText(today)}`);
      }
      paintScope();
      const tools = {
        ...selected, today, locations: loc, plantParams, allowed, get, link, mark, metric, list, empty, chartTable, stateCard,
        setConnections(rows) {
          if (serial !== generation || !connections) return;
          connections.hidden = rows.length < 2;
          connections.querySelector("select").innerHTML = options([["", "All connections"], ...rows.map((row) => [row.id, row.name || row.display_system])], selected.connection);
          const current = rows.length === 1 ? rows[0] : rows.find((row) => String(row.id) === selected.connection);
          connectionName = current?.name || current?.display_system || (rows.length ? "All connections" : "");
          paintScope();
        },
        showStage(value) {
          stage = value;
          paintScope();
        },
        showExternalFreshness(value) {
          externalFreshness = value;
          paintFreshness();
        },
      };
      const blocks = build(tools);
      await Promise.all([...slots].map(async ([id, slot]) => {
        const { title, load } = blocks[id];
        const kpi = id.startsWith("kpi-");
        function failure(titleText, reason) {
          return kpi ? `<div class="money-gap">${UI.kpi({ label: title, value: titleText, sub: reason })}</div>`
            : UI.card({ title: esc(title), body: UI.emptyState({
              title: titleText, text: esc(reason), compact: true,
            }) });
        }
        slot.innerHTML = UI.card({ title: esc(title), body: UI.loadingState(2, "Loading…") });
        try {
          const body = await load();
          if (serial === generation) slot.innerHTML = body;
        } catch (error) {
          if (serial !== generation) return;
          slot.innerHTML = error?.status === 403 ? failure("Access restricted", "This view requires permission.")
            : failure("Could not load", "Reload the dashboard to try again.");
        }
      }));
    }

    root.addEventListener("change", (event) => {
      const key = event.target.dataset.moneyFilter;
      if (!key || !event.target.checkValidity()) return;
      const value = event.target.value;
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
      return refresh();
    });
    return refresh().then(() => {
      if (root.isConnected && previous?.day === today && previous.scroll) window.scrollTo(0, previous.scroll);
    });
  }

  const block = (title, load) => ({ title, load });
  const COLORS = ["var(--color-warning)", "var(--color-primary)", "var(--color-info)"];
  const rect = (x, y, width, height, fill) =>
    `<rect x="${x}" y="${y}" width="${width}" height="${height}" fill="${fill}" rx="1"></rect>`;
  const legend = (labels, colours, entry) => `<ul class="money-chart-key" aria-label="Chart legend">${labels.map((label, i) =>
    `<li><i aria-hidden="true" style="background:${colours[i]}"></i>${entry(label, i)}</li>`).join("")}</ul>`;


  const INVOICE_READ = ["invoice.view", "invoice.book", "invoice.match", "invoice.approve"];
  const DRAFT_READ = ["invoice.view", "invoice.book"];
  const AP_LAYOUT = {
    desktop: [
      ["kpi-blocked", 3, INVOICE_READ], ["kpi-drafts", 3, DRAFT_READ], ["kpi-match", 3, ["invoice.match"]], ["kpi-grni", 3, ["invoice.view"]],
      ["blocked", 8, INVOICE_READ], ["reasons", 4, INVOICE_READ],
      ["drafts", 6, DRAFT_READ], ["receipts", 6, ["invoice.view"]],
      ["age", 7, ["invoice.view"]], ["gst", 5, ["gst.reconcile"]],
    ],
    phone: ["blocked", "drafts", "receipts", "gst", "kpi-blocked", "kpi-drafts", "kpi-match", "kpi-grni", "reasons", "age"],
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
  const COMPANY = "Company-wide register";
  const TO_CHECK = ["received", "matched", "awaiting_authorisation", "awaiting_approval"];

  function grniAgeChart(lines, params, tools) {
    const buckets = [
      { label: "0–7 days", max: 7 }, { label: "8–14 days", max: 14 },
      { label: "15–30 days", max: 30 }, { label: "31+ days", max: Infinity }, { label: "Undated" },
    ];
    const totals = buckets.map((bucket) => ({ ...bucket, count: 0, value: 0n }));
    for (const row of lines) {
      const bucket = row.age_days == null ? totals.at(-1) : totals.find(({ max }) => row.age_days <= max);
      bucket.count += 1;
      bucket.value += paise(row.not_invoiced);
    }
    const largest = totals.reduce((max, row) => row.value > max ? row.value : max, 0n);
    const rows = totals.map((row) => {
      const filter = { ...params, age: row.label };
      const cells = [row.label, row.count, inr(row.value)].map((value) => tools.link(value, GRNI_ROUTE, filter));
      const bar = row.count ? tools.mark(`${row.label}, ${inr(row.value)} before tax`, GRNI_ROUTE, filter,
        rect(1, 4, Math.max(1, scale(row.value, largest, 298)), 12, COLORS[1])) : "";
      return { cells, svg: `<div class="money-chart-row"><div>${cells[0]} · ${cells[2]}</div>
        <svg role="group" aria-label="${esc(row.label)}" viewBox="0 0 300 20" preserveAspectRatio="none">
          <line class="money-chart-axis" x1="1" x2="1" y1="1" y2="19"></line>${bar}</svg></div>` };
    });
    return `<p class="cell-muted">Before-tax value by calendar days since the oldest unmatched acceptance on each order line.</p>
      <div class="money-chart">${rows.map(({ svg }) => svg).join("")}</div>
      ${tools.chartTable(["Age", "Order lines", "Before-tax value"], rows.map(({ cells }) => cells))}`;
  }

  function invoiceReasonsChart(groups, params, tools) {
    const ranked = [...groups].map(([reason, counts]) => ({ reason, counts, total: counts.reduce((a, b) => a + b, 0) }))
      .sort((a, b) => b.total - a.total || byID(a.reason, b.reason));
    const shown = ranked.slice(0, 5);
    if (ranked.slice(5).some(({ reason }) => reason === "duplicate")) shown.push(ranked.find(({ reason }) => reason === "duplicate"));
    if (!shown.length) return tools.empty("No current invoice blocks");
    const rows = shown.map(({ reason, counts, total }) => {
      const label = INVOICE_REASONS[reason] || words(reason);
      const filters = { ...params, reason };
      const series = (index) => ({ ...filters, due_state: BLOCK_FILTERS[index] });
      let x = 1;
      const bars = counts.map((value, index) => {
        const width = 298 * value / ranked[0].total;
        const shape = rect(x, 4, width, 12, COLORS[index]);
        x += width;
        return value ? tools.mark(`${label}, ${BLOCK_COHORTS[index]}, ${plural(value, "invoice")}`, "invoices", series(index), shape) : "";
      }).join("");
      const bar = `<div class="money-chart-row"><div>${tools.link(label, "invoices", filters)} · ${tools.link(total, "invoices", filters)}</div>
        <svg role="group" aria-label="${esc(label)}" viewBox="0 0 300 20" preserveAspectRatio="none">
          <line class="money-chart-axis" x1="1" x2="1" y1="1" y2="19"></line>${bars}</svg></div>`;
      const cells = [tools.link(label, "invoices", filters), ...counts.map((value, i) => tools.link(value, "invoices", series(i))), tools.link(total, "invoices", filters)];
      return { bar, cells };
    });
    const reasons = shown.map(({ reason }) => reason).join(",");
    return `${legend(BLOCK_COHORTS, COLORS, (name, i) =>
      tools.link(name, "invoices", { ...params, reasons, due_state: BLOCK_FILTERS[i] }))}<div class="money-chart">${rows.map(({ bar }) => bar).join("")}</div>
      ${tools.chartTable(["Reason", ...BLOCK_COHORTS, "Total"], rows.map(({ cells }) => cells))}`;
  }

  async function gstExceptions(tools) {
    const { get, today, list } = tools;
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
    return list({
      title: "GSTR-2B exceptions", sub: period ? describe(period, current.map((row) => row.gstin).join(", "))
        : "Book invoices awaiting comparison · no GSTR-2B upload",
      headers: ["GSTIN", "Invoice", "Tax period", "Match reason", "Owner"],
      route: "reconciliation/gstr2b", params: { tab: "gst", period, filter: "differences" },
      controls: periods.length > 1 ? `<label>GST period <select data-money-filter="gstPeriod">${options(periods.map((value) => [value, value]), period)}</select></label>` : "",
      none: period ? "No exceptions in this tax period" : "No book invoices awaiting comparison",
      rows: exceptions.flat().sort((a, b) => byDate(a.doc_date, b.doc_date) || byID(a.our_invoice_no || a.doc_no, b.our_invoice_no || b.doc_no)).map((row) => ({
        cells: [row.gstin || "GSTIN not recorded", row.our_invoice_no || row.doc_no, period || row.doc_date.slice(0, 7),
          describe(GST_OUTCOMES[row.outcome] || words(row.outcome), row.reason), "Accounts payable"],
        params: { importId: row.importId, gstin: row.gstin, outcome: row.outcome, invoice: row.our_invoice_no || row.doc_no },
        action: "Review GST match", label: `Review GST match for ${row.our_invoice_no || row.doc_no}`,
      })),
    });
  }

  function apBlocks(tools) {
    const { get, today, locations, plantParams, list, metric, stateCard } = tools;
    const invoiceParams = { as_of: today, sort: "due_date" };
    const held = { ...invoiceParams, tab: "blocked", status: "blocked" };
    const drafts = { tab: "drafts", filter: "pending_review", sort: "received" };
    const match = { tab: "to_check" };
    const grni = { ...plantParams, tab: "grni", as_of: today, filter: "not_invoiced" };
    const invoices = (status) => get(query("/api/invoices", { status }));
    const blocked = async () => (await invoices("blocked")).filter((row) => row.type === "invoice");
    const pendingDrafts = () => get("/api/invoice-drafts");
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
      "kpi-blocked": block("Blocked invoices due or undated", async () => {
        const due = (await blocked()).filter((row) => !row.due_date || row.due_date <= today);
        return metric("Blocked invoices due or undated", due.length, "invoices", { ...held, due_state: "due_or_undated" },
          { basis: "Due by business date or awaiting a due date · up to 500 recent blocks" });
      }),
      "kpi-drafts": block("Invoice drafts to check", async () =>
        metric("Invoice drafts to check", (await pendingDrafts()).length, "invoices", drafts,
          { basis: "Pending extraction review · up to 200 recent drafts" })),
      "kpi-match": block("Invoices to check", async () => {
        const rows = (await Promise.all(TO_CHECK.map(invoices))).flat().filter((row) => row.type === "invoice");
        return metric("Invoices to check", unique(rows, (row) => row.id).length, "invoices", match,
          { basis: "Received, matched, or awaiting authorisation or approval · up to 500 per state" });
      }),
      "kpi-grni": block("Uninvoiced order lines", async () => {
        const days = Number(tools.period);
        const earlier = shift(today, -days);
      const [rows, previous] = await Promise.all([openLines(), days ? openLines(earlier).catch(() => null) : null]);
        const delta = rows.length - (previous?.length ?? 0);
        return metric("Uninvoiced order lines", rows.length, GRNI_ROUTE, grni, { basis: GRNI_BASIS,
          comparison: previous ? { label: `${delta > 0 ? "+" : ""}${delta} vs ${dateText(earlier, true)}`,
            latest: rows.length, previous: previous.length, params: { ...grni, as_of: earlier } } : null });
      }),
      blocked: block("Blocked invoices to resolve", async () => {
        const [rows, cases] = await Promise.all([blocked(), get("/api/exceptions?kind=invoice").catch(() => null)]);
        const owners = new Map((cases?.rows || []).map((row) => [row.ref, row.case?.assignee_name || row.owner]));
        return list({
          title: "Blocked invoices to resolve", sub: COMPANY, headers: ["Invoice", "Supplier", "Block reason", "Due", "Owner", "Incl. GST"],
          route: "invoices", params: held, none: "No blocked invoices",
          rows: [...rows].sort((a, b) => byDate(a.due_date, b.due_date) || byID(a.id, b.id)).map((row) => ({
            cells: [row.id, row.supplier, row.block === "duplicate" ? describe("Duplicate", row.reason)
              : row.reason || INVOICE_REASONS[row.block] || words(row.block),
              row.due_date ? describe(dateText(row.due_date, true), row.due_date < today ? "Overdue" : row.due_date === today ? "Due today" : "") : "Undated",
              owners.get(row.id) || "Accounts payable triage", { num: money(row.total) }],
            params: { id: row.id }, action: "Review invoice block", label: `Review invoice block ${row.id}`,
          })),
        });
      }),
      drafts: block("Invoice drafts to check", async () => {
        const received = (row) => row.received_on || row.created_at;
        return list({
          title: "Invoice drafts to check", sub: COMPANY, headers: ["Supplier", "Invoice reference", "Received", "Extraction review"],
          route: "invoices", params: drafts, none: "No invoice drafts awaiting review",
          rows: [...await pendingDrafts()].sort((a, b) => byDate(received(a), received(b)) || byID(a.id, b.id)).map((row) => ({
            cells: [row.supplier || "Unknown supplier", row.number || row.filename, dateText(received(row), true),
              describe(row.path === "model" ? "AI extraction" : row.path === "qr" ? "QR extraction" : "Manual review", words(row.source),
                row.problems?.[0] || (row.path === "model" && row.confidence != null ? `${Number(row.confidence).toLocaleString("en-IN", { style: "percent", maximumFractionDigits: 1 })} confidence` : ""))],
            params: { draftId: row.id }, action: "Review draft", label: `Review draft ${row.number || row.id}`,
          })),
        });
      }),
      receipts: block("Receipts awaiting invoices", async () => list({
        title: "Receipts awaiting invoices", sub: `${GRNI_BASIS} · before tax`,
        headers: ["Order line", "Supplier", "Item", "Open since", "Age", "Uninvoiced"],
        route: GRNI_ROUTE, params: grni, none: "No order lines with uninvoiced value",
        rows: [...await openLines()].sort((a, b) => byDate(a.since, b.since) || byID(a.po_no, b.po_no) || a.line_no - b.line_no)
          .map((row) => ({
            cells: [`${row.po_no} / ${row.line_no}`, row.supplier, row.description || row.item_code,
              dateText(row.since, true), row.age_days == null ? "Undated" : plural(row.age_days, "day"), { num: money(row.not_invoiced) }],
            params: { supplier: row.supplier_code, po_no: row.po_no, line_no: row.line_no },
            action: "Review GRNI", label: `Review GRNI on ${row.po_no}, line ${row.line_no}`,
          })),
      })),
      reasons: block("Invoice blocks by reason", async () => {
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
        return stateCard("Invoice blocks by reason", `<p class="cell-muted">Counts by reason and due date. One invoice can have several reasons.</p>
          ${invoiceReasonsChart(byReason, held, tools)}`, "invoices", held);
      }),
      age: block("Uninvoiced receipts by age", async () =>
        stateCard("Uninvoiced receipts by age", grniAgeChart(await openLines(), grni, tools), GRNI_ROUTE, grni)),
      gst: block("GSTR-2B exceptions", () => gstExceptions(tools)),
    };
  }


  const PAYMENT_READ = ["payment.view", "payment.approve"];
  const FINANCE_LAYOUT = {
    desktop: [
      ["kpi-overdue", 3, PAYMENT_READ], ["kpi-through", 3, PAYMENT_READ], ["kpi-runs", 3, PAYMENT_READ],
      ["kpi-bank", 3, ["supplier.verify_bank"]],
      ["runs", 7, PAYMENT_READ], ["bank", 5, ["supplier.verify_bank"]],
      ["cash", 7, PAYMENT_READ], ["budget", 5, ["budget.view"]],
      ["over", 7, ["budget.view"]], ["close", 5, ["payment.view"]],
    ],
    phone: ["runs", "bank", "kpi-overdue", "kpi-through", "kpi-runs", "kpi-bank", "over", "close", "cash", "budget"],
  };
  const CASH_LABELS = ["Micro and small supplier invoices", "Other invoices", "Advances"];
  const CASH_SERIES = ["msme", "other", "advance"];
  const CASH_COLORS = ["var(--color-primary)", "var(--color-info)", "var(--color-warning)"];
  const BUDGET_LABELS = ["Actual", "Remaining open commitment", "Budget"];
  const BUDGET_COLORS = ["var(--color-primary)", "var(--color-info)", "var(--color-text)"];
  const CASH_WINDOW = 120;

  function scale(value, max, range) {
    return max > 0n ? Number(value * BigInt(range * 100) / max) / 100 : 0;
  }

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

  function cashChart(buckets, route, params, tools) {
    const max = buckets.reduce((largest, row) => row.total > largest ? row.total : largest, 0n);
    const filter = (row, series) => ({
      ...params, pay_bucket: row.key, pay_by: isDate(row.key) ? row.key : undefined,
      segment: series === undefined ? undefined : CASH_SERIES[series],
    });
    const chart = buckets.map((row, index) => {
      const x = 32 + index * 62;
      const name = `<text x="${x + 20}" y="156" text-anchor="middle" font-size="10">${esc(row.label)}</text>`;
      let y = 133;
      return name + row.parts.map((value, series) => {
        const height = value > 0n ? Math.max(1, scale(value, max, 115)) : 0;
        y -= height;
        return height > 0 ? tools.mark(`${row.label}, ${CASH_LABELS[series]}, ${inr(value)} net payable`, route, filter(row, series),
          rect(x, y, 40, height, CASH_COLORS[series])) : "";
      }).join("");
    }).join("");
    const table = buckets.map((row) => [
      tools.link(row.label, route, filter(row)),
      ...row.parts.map((amount, series) => tools.link(inr(amount), route, filter(row, series))),
      tools.link(inr(row.total), route, filter(row)),
    ]);
    return `${legend(CASH_LABELS, CASH_COLORS, (name, i) =>
      tools.link(name, route, { ...params, pay_bucket: "through", due_through: shift(params.on, 6), segment: CASH_SERIES[i] }))}
      <div class="money-chart money-scroll-chart"><svg role="group" aria-label="Eligible net payable by payment date in rupees" viewBox="0 0 656 164">
        <line class="money-chart-axis" x1="28" x2="649" y1="133" y2="133"></line>
        <text x="4" y="135" font-size="10">₹0</text>${chart}
      </svg></div>
      <p class="cell-muted">Company-wide. Current eligible balances at the selected run date. Later covers the rest of the ${CASH_WINDOW}-day preview.</p>
      ${tools.chartTable(["Pay-by date", ...CASH_LABELS, "Net payable"], table)}`;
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

  function budgetChart(rows, dimension, params, tools) {
    const grouped = new Map();
    for (const row of rows) {
      const code = row[dimension];
      if (!grouped.has(code)) grouped.set(code, { code, label: row.cost_centre_name || code, actual: 0n, open: 0n, budget: 0n });
      const group = grouped.get(code);
      group.actual += paise(row.spent);
      group.open += paise(row.committed);
      group.budget += paise(row.budget);
    }
    const ranked = [...grouped.values()].map((row) => ({ ...row, over: row.actual + row.open - row.budget }))
      .sort((a, b) => byAmount(b.over, a.over) || byID(a.code, b.code)).slice(0, 5);
    if (!ranked.length) return tools.empty("No budgets in this scope");
    const variance = (row) => row.over > 0n ? `${inr(row.over)} over` : `${inr(-row.over)} left`;
    const amounts = ranked.flatMap((row) => [row.actual, row.actual + row.open, row.budget]);
    const high = amounts.reduce((a, b) => b > a ? b : a, 0n);
    const low = amounts.reduce((a, b) => b < a ? b : a, 0n);
    const x = (amount) => 2 + scale(amount - low, high - low, 294);
    const target = (row, part) => ({ ...params, [dimension]: row.code, component: part });
    const route = "budgets-period-close/budgets";
    const rowBars = ranked.map((row) => {
      const parts = [
        [row.actual, 0n, row.actual, "actual"], [row.open, row.actual, row.actual + row.open, "commitment"],
        [row.budget, row.budget, row.budget, "budget"],
      ];
      const bars = parts.map(([amount, start, end, key], i) => {
        const a = x(start);
        const b = x(end);
        const shape = i === 2 ? rect(a - 1.4, 1, 2.8, 18, BUDGET_COLORS[i]) :
          rect(Math.min(a, b), 4, Math.abs(b - a), 12, BUDGET_COLORS[i]);
        return amount || i === 2 ? tools.mark(`${row.label}, ${BUDGET_LABELS[i]}, ${inr(amount)}`, route, target(row, key), shape) : "";
      }).join("");
      return `<div class="money-chart-row"><div>${tools.link(row.label, route, target(row))} · ${tools.link(variance(row), route, target(row))}</div>
        <svg role="group" aria-label="${esc(row.label)}" viewBox="0 0 300 20" preserveAspectRatio="none">
          <line class="money-chart-axis" x1="${x(0n)}" x2="${x(0n)}" y1="0" y2="20"></line>${bars}
        </svg></div>`;
    }).join("");
    const components = ["actual", "commitment", "budget"];
    return `${legend(BUDGET_LABELS, BUDGET_COLORS, (name, i) => tools.link(name, route, {
      ...params, [dimension === "location" ? "locations" : "cost_centres"]: ranked.map((row) => row.code).join(","), component: components[i],
    }))}
      <div class="money-chart">${rowBars}</div><p class="cell-muted">Shared INR scale · zero baseline</p>
      ${tools.chartTable([dimension === "location" ? "Site" : "Cost centre", ...BUDGET_LABELS, "Budget position"],
        ranked.map((row) => [tools.link(row.label, route, target(row)), tools.link(inr(row.actual), route, target(row, "actual")),
          tools.link(inr(row.open), route, target(row, "commitment")), tools.link(inr(row.budget), route, target(row, "budget")),
          tools.link(variance(row), route, target(row))]))}`;
  }

  function financeBlocks(tools) {
    const { get, today, locations, plantParams, allowed, runDate, dimension, month, list, metric, stateCard } = tools;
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
      "kpi-overdue": block("Overdue net payable", async () => {
        const amounts = await paymentBuckets();
        return metric("Overdue net payable", inr(amounts[0].total), dueRoute, { ...due, pay_bucket: "overdue" },
          { basis: "Current eligible balances with pay-by before the run date" });
      }),
      "kpi-through": block(`Net payable through ${dateText(through, true)}`, async () => {
        const amounts = await paymentBuckets();
        const total = amounts.filter((row) => row.inWeek).reduce((sum, row) => sum + row.total, 0n);
        return metric(`Net payable through ${dateText(through, true)}`, inr(total), dueRoute,
          { ...due, pay_bucket: "through", due_through: through }, { basis: "Current eligible balances · includes overdue and advances" });
      }),
      "kpi-runs": block("Payment runs needing action", async () =>
        metric("Payment runs needing action", (await actionable()).length, runRoute, runParams,
          { basis: "Waiting for approval, bank file or settlement" })),
      "kpi-bank": block("Bank details awaiting verification", async () =>
        metric("Bank details awaiting verification", (await pendingBank()).length, bankRoute, bankParams,
          { basis: "Pending supplier bank submissions" })),
      runs: block("Payment runs needing action", async () => {
        const eligible = await actionable();
        return list({
          title: "Payment runs needing action", sub: "Company-wide · approval, bank file and settlement",
          headers: ["Run", "Date", "Net payable", "State", "Current owner", "Next step"],
          route: runRoute, params: runParams, none: "No runs waiting for approval, bank file or settlement",
          rows: [...eligible].sort((a, b) => byDate(a.run.run_date, b.run.run_date) || byID(a.run.id, b.run.id)).map(({ run, step }) => ({
            cells: [run.id, dateText(run.run_date, true), { num: money(run.total) }, step.state, step.owner, step.next],
            params: { id: run.id, step: step.next }, action: "Open run step", label: `Open run step for ${run.id}`,
          })),
        });
      }),
      bank: block("Bank details awaiting verification", async () => list({
        title: "Bank details awaiting verification", sub: "Pending supplier bank submissions",
        headers: ["Supplier", "Account", "Submitted", "Evidence", "Owner"],
        route: bankRoute, params: bankParams, none: "No pending supplier bank submissions",
        rows: (await pendingBank()).map((row) => ({
          cells: [row.name, row.account_mask, stamp(row.submitted_at), row.evidence_id ? "Attached" : "Awaiting evidence", "Finance"],
          params: { id: row.id, candidate_id: row.candidate_id }, action: "Open supplier bank details",
          label: `Open bank details for ${row.name}`,
        })),
      })),
      cash: block("Cash due by payment date", async () =>
        stateCard("Cash due by payment date", cashChart(await paymentBuckets(), dueRoute, due, tools), dueRoute, due)),
      budget: block("Budget utilisation", async () => {
        const { rows, params, range } = await budgets();
        return UI.card({ title: "Budget utilisation", sub: esc(range), body: budgetChart(rows, dimension, params, tools),
          actions: tools.link("View all", budgetRoute, params, "btn btn-sm") });
      }),
      over: block("Budgets over limit", async () => {
        const { rows, params, range } = await budgets();
        const ranked = rows.map((row) => ({ row, over: -paise(row.left) }))
          .sort((a, b) => byAmount(b.over, a.over) || byID(a.row[dimension], b.row[dimension]) || byID(a.row.gl_code, b.row.gl_code));
        const over = ranked.filter((entry) => entry.row.over);
        return list({
          title: over.length ? "Budgets over limit" : "Budget headroom",
          sub: describe(range, over.length ? "" : "No budgets over limit · smallest balances first"),
          headers: [dimension === "location" ? "Site" : "Cost centre", "Account", "Actual", "Open commitment", "Budget", over.length ? "Overage" : "Remaining"],
          route: budgetRoute, params: { ...params, filter: over.length ? "over_limit" : "headroom" }, none: "No budgets in this scope",
          rows: (over.length ? over : ranked).map(({ row, over: variance }) => ({
            cells: [row.cost_centre_name || row[dimension], row.gl_code, { num: money(row.spent) }, { num: money(row.committed) },
              { num: money(row.budget) }, { num: inr(over.length ? variance : -variance) }],
            params: { [dimension]: row[dimension], gl_code: row.gl_code }, action: "Review budget variance",
            label: `Review budget variance for ${row[dimension]}, ${row.gl_code}`,
          })),
        });
      }),
      close: block("Period close status", async () => {
        const data = await get("/api/close/periods");
        const priority = { open: 0, future: 1, locked: 2, closed: 3 };
        const rows = data.periods.filter((row) => row.period <= month).sort((a, b) =>
          priority[a.status] - priority[b.status] || byID(b.period, a.period));
        return list({
          title: "Period close status", sub: `Company-wide · FY ${data.fy} · through ${month}`,
          headers: ["Fiscal period", "Stage", "Next step or lock", "GRNI at close"],
          limit: 4, route: "budgets-period-close/period-close", params: { tab: "month", fy: data.fy, through: month },
          none: "No periods in this fiscal year",
          rows: rows.map((row) => ({
            cells: [row.label, row.status === "future" ? "Month in progress" : row.status === "locked" ? "Budget locked" : words(row.status),
              row.status === "future" ? "Wait for month end" : row.period === data.can_lock ? "Finance can close"
                : row.locked_at ? describe(row.locked_by && `Locked by ${row.locked_by}`, stamp(row.locked_at)) : "Review period close",
              { num: row.grni_total == null ? "Open balance not frozen" : money(row.grni_total) }],
            params: { period: row.period }, action: "Open period close", label: `Open period close for ${row.label || row.period}`,
          })),
        });
      }),
    };
  }


  const ERP_READ = ["admin.erp"];
  const JOB_READ = ["audit.view"];
  const READY_READ = ["admin.users", "admin.rules", "admin.settings", "audit.view"];
  const ADMIN_LAYOUT = {
    desktop: [
      ["kpi-feeds", 3, ERP_READ], ["kpi-jobs", 3, JOB_READ], ["kpi-refused", 3, ERP_READ], ["kpi-ready", 3, READY_READ],
      ["feeds", 7, ERP_READ], ["jobs", 5, JOB_READ],
      ["latest", 5, ERP_READ], ["history", 7, ERP_READ],
      ["readiness", 12, READY_READ],
    ],
    phone: ["feeds", "jobs", "readiness", "kpi-feeds", "kpi-jobs", "kpi-refused", "kpi-ready", "latest", "history"],
  };

  function outcome(run) {
    const refused = run.outcome_counts.rejected;
    if (!run.finished_at) return { label: run.status ? words(run.status) : "In progress", color: "var(--color-surface-muted)" };
    if (run.status === "complete") {
      if (refused === 0) return { label: "Succeeded", color: "var(--color-success-soft)" };
      return { label: "Completed with refusals", color: "var(--color-warning-soft)" };
    }
    if (run.status === "failed") return { label: "Failed", color: "var(--color-danger-soft)" };
    if (run.status === "partial") return { label: "Partial", color: "var(--color-warning-soft)" };
    return { label: words(run.status), color: "var(--color-surface-muted)" };
  }

  function syncHeat(connections, blocking, tools, route, params) {
    if (!connections.length) return tools.empty("No connections configured");
    const shown = [...connections].sort((a, b) =>
      Number(blocking.has(b.id)) - Number(blocking.has(a.id)) || byID(a.name, b.name) || byID(a.id, b.id)).slice(0, 5);
    const groups = shown.map((connection) => {
      const runs = connection.terminal.slice(0, 7).reverse();
      const cells = [...Array(7 - runs.length).fill(null), ...runs];
      const accessible = cells.map((run, index) => {
        const x = 4 + 97 * index;
        const shape = rect(x, 3, 91, 42, run ? outcome(run).color : "var(--color-surface-muted)");
        const text = (y, value) => `<text class="money-heat-word" x="${x + 45.5}" y="${y}" text-anchor="middle" font-size="9">${esc(value)}</text>`;
        if (!run) return { svg: shape + text(27, "No run"), table: "No run" };
        const status = outcome(run).label;
        const short = status === "Completed with refusals" ? "Refusals" : status;
        const filter = { ...params, id: run.id, connection_id: connection.id };
        const label = `Run ${run.id} · ${status} · ${stamp(run.finished_at)}`;
        return {
          svg: tools.mark(label, route, filter, shape + text(20, stamp(run.finished_at).replace(" IST", "")) + text(34, short)),
          table: tools.link(label, route, filter),
        };
      });
      return {
        row: `<div><strong>${esc(connection.name)}</strong>
          <svg role="group" aria-label="${esc(connection.name)}" viewBox="0 0 681 48">${accessible.map((cell) => cell.svg).join("")}</svg></div>`,
        table: [esc(connection.name), ...accessible.map((cell) => cell.table)],
      };
    });
    return `<p class="cell-muted">Up to seven finished runs per connection from its latest 50 attempts · oldest to newest · IST</p>
      <div class="money-chart money-scroll-chart money-heat">${groups.map(({ row }) => row).join("")}</div>
      ${tools.chartTable(["Connection", ...Array.from({ length: 7 }, (_, i) => `Run ${i + 1}`)], groups.map(({ table }) => table))}`;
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
    const { get, today, connection, metric, list, empty, stateCard, setConnections, showStage, showExternalFreshness } = tools;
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
      "kpi-feeds": block("Feeds needing attention", async () => {
        const { conns, rows } = await feeds();
        return metric("Feeds needing attention", rows.filter((row) => row.rank < 3).length, syncRoute, feedParams,
          { basis: conns.length ? "Feeds with sync activity or a revised freshness policy" : "No ERP connections configured" });
      }),
      "kpi-jobs": block("Open failed jobs", async () =>
        metric("Open failed jobs", (await jobs()).length, jobRoute, jobsParams, { basis: "Unresolved background job cases" })),
      "kpi-refused": block(connection ? "Refused rows in latest run" : "Refused rows in latest runs", async () => {
        const { current, finished, drill, comparison } = refusalComparison(await runs(), syncParams);
        return metric(connection ? "Refused rows in latest run" : "Refused rows in latest runs", current, syncRoute, drill,
          { comparison, basis: finished ? "Latest finished run per connection that has one" : "No finished ERP sync runs" });
      }),
      "kpi-ready": block("Readiness blockers", async () => {
        const { stage, checks, blockers } = await readiness();
        return metric("Readiness blockers", blockers.length, readyRoute, { stage, filter: "blockers" },
          { basis: `${words(stage)} · ${plural(checks.length, "check")} reported` });
      }),
      feeds: block("Data feeds needing attention", async () => {
        const { conns, rows } = await feeds();
        const issues = rows.filter((row) => row.rank < 3);
        return list({
          title: issues.length ? "Data feeds needing attention" : "Data feed status",
          sub: conns.length ? "Feeds with sync activity or a revised freshness policy · issues first" : "",
          headers: ["Dataset", "Connection", "Last successful refresh", "Threshold", "State"],
          route: syncRoute, params: { ...feedParams, filter: issues.length ? "attention" : "" },
          none: conns.length ? "No feed observations reported" : "No ERP connections configured",
          rows: rows.map((row) => ({
            cells: [words(row.label || row.entity), row.connection.name, row.last_synced_at ? stamp(row.last_synced_at) : "No successful sync",
              { num: `${row.threshold_hours} h` }, describe(row.state, row.details)],
            params: { connection_id: row.connection.id, entity: row.entity, state: row.state },
            action: "Inspect feed", label: `Inspect ${row.label || row.entity} on ${row.connection.name}`,
          })),
        });
      }),
      jobs: block("Failed jobs to review", async () => list({
        title: "Failed jobs to review", headers: ["Job", "Error summary", "Age", "Owner"],
        route: jobRoute, params: jobsParams, none: "No unresolved failed jobs",
        rows: (await jobs()).map((row) => ({
          cells: [row.ref, row.reason, { num: plural(row.age_days, "working day") }, row.case?.assignee_name || row.owner],
          params: { taskId: row.task_id, ref: row.ref }, action: "Review job", label: `Review job ${row.ref}`,
        })),
      })),
      latest: block("Latest sync result", async () => {
        const latest = (await runs()).map((conn) => {
          const run = conn.runs[0];
          const previousSuccess = conn.terminal.find((item) => item.status === "complete" && item.outcome_counts?.rejected === 0);
          const last = previousSuccess?.finished_at;
          return { run, last, conn };
        }).sort((a, b) => (b.run?.started_at || "").localeCompare(a.run?.started_at || "") || byID(b.run?.id || 0, a.run?.id || 0));
        return list({
          title: "Latest sync result", headers: ["Connection", "Run", "Time", "Outcome", "Refused", "Last success"],
          route: syncRoute, params: syncParams, limit: connection ? 1 : 5, none: "No ERP connections configured",
          rows: latest.map(({ run, last, conn }) => ({
            cells: [conn.name, run?.id, stamp(run?.finished_at || run?.started_at), run ? outcome(run).label : "No sync attempts",
              { num: run?.outcome_counts.rejected ?? 0 }, last && last === run?.finished_at ? "Same as this run" : stamp(last)],
            params: { id: run?.id, connection_id: conn.id }, action: run ? "Open sync run" : "Open connection",
          })),
        });
      }),
      history: block("Recent sync outcomes", async () => {
        const conns = await runs();
        const blocking = new Set(conns.filter((conn) => conn.terminal.length && ["failed", "partial"].includes(conn.terminal[0].status)).map((conn) => conn.id));
        return stateCard("Recent sync outcomes", syncHeat(conns, blocking, tools, syncRoute, syncParams), syncRoute, syncParams);
      }),
      readiness: block("Readiness blockers", async () => {
        const { stage, checks, blockers } = await readiness();
        const rows = blockers.length ? blockers : [...checks].sort((a, b) => Number(a.ok) - Number(b.ok));
        return list({
          title: blockers.length ? "Readiness blockers" : "Readiness checks",
          sub: describe(words(stage), blockers.length ? "" : "No readiness blockers"),
          headers: ["Check", "Stage", "Result"],
          route: readyRoute, params: { stage, filter: blockers.length ? "blockers" : "" }, none: "No readiness checks reported",
          rows: rows.map((row) => ({
            cells: [row.title, words(row.group), row.ok ? "Passed" : row.problems.join(" · ")],
            params: { check: row.code, group: row.group }, action: "Open setup check", label: `Open setup check ${row.title}`,
          })),
        });
      }),
    };
  }

  RoleDashboards.register("ap", { title: TITLES.ap, render: (host, ctx) => render(host, ctx, "ap", AP_LAYOUT, apBlocks) });
  RoleDashboards.register("finance", { title: TITLES.finance, render: (host, ctx) => render(host, ctx, "finance", FINANCE_LAYOUT, financeBlocks) });
  RoleDashboards.register("admin", { title: TITLES.admin, render: (host, ctx) => render(host, ctx, "admin", ADMIN_LAYOUT, adminBlocks) });
})();
