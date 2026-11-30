(() => {
  const DAY_MISSING = "9999-12-31";
  const PREVIEW = 5;
  const byDate = (a, b) => String(a || DAY_MISSING).localeCompare(String(b || DAY_MISSING));
  const words = (value) => String(value || "").replace(/_/g, " ").replace(/^./, (letter) => letter.toUpperCase());
  const join = (...parts) => parts.filter(Boolean).join(" · ");
  const dated = (label, date) => date ? `${label} ${formatDate(date)}` : "";
  const qty = (value, unit) => [formatQty(value), unit].filter(Boolean).join(" ");
  const positive = (value) => /^(?=.*[1-9])\d+(?:\.\d+)?$/.test(formatQty(value));
  const when = new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata", day: "numeric", month: "short",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
  const inIst = (value) => `${when.format(new Date(value))} IST`;
  const unavailable = (text) => UI.emptyState({ title: "Not available yet", text, compact: true });
  const linkTo = (route, params = {}) => ({ route, params });
  const placeOf = ({ me }) => me?.plant_code || me?.location_code || me?.scope_location;

  async function dashboard(host, ctx, title, scope, blocks, create) {
    const links = [];
    function anchor(target, content, cls = "") {
      const { route, params } = target;
      const { id, ...filters } = params;
      const query = new URLSearchParams(Object.entries(filters).filter(([, value]) => value != null));
      const href = `#/${route}${id ? "/" + encodeURIComponent(id) : ""}${query.size ? "?" + query : ""}`;
      const index = links.push(target) - 1;
      return `<a class="${cls}" href="${escapeHtml(href)}" data-ops-link="${index}">${content}</a>`;
    }
    function row({ title, detail, status, target }) {
      return anchor(target, `
        <span><strong>${escapeHtml(title)}</strong>${detail ? `<br><span class="sub">${escapeHtml(detail)}</span>` : ""}</span>
        ${status || '<i class="ti ti-chevron-right" aria-hidden="true"></i>'}`, "todo-row");
    }
    function queue({ rows, target, label, empty, note = "" }) {
      return anchor(target,
        `<div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-value">${rows.length}</div>`, "kpi") +
        (rows.length ? rows.slice(0, PREVIEW).map(row).join("") : UI.emptyState({ title: empty, compact: true })) +
        (note ? `<p class="cell-muted u-mt-2 u-mb-0">${escapeHtml(note)}</p>` : "");
    }
    function buckets(items) {
      const max = Math.max(1, ...items.map((item) => item.count));
      return `<div class="u-stack-sm">${items.map((item) => anchor(item.target, `
        <span class="meter-label"><span>${escapeHtml(item.label)}</span><strong>${item.count}</strong></span>
        <div class="meter" aria-hidden="true"><span style="width:${100 * item.count / max}%"></span></div>`)).join("")}</div>`;
    }
    const root = document.createElement("div");
    root.className = "u-stack";
    root.innerHTML = `<div class="page-header page-header-row">
        <div><h1>${escapeHtml(title)}</h1><p>${escapeHtml(scope)}</p></div>
        ${create ? `<div class="page-actions">${anchor(
          linkTo("requisitions", { id: "new" }), "Create Purchase Requisition", "btn btn-primary",
        )}</div>` : ""}
      </div>
      <div class="u-grid-2">${blocks.map(({ title, question }) => UI.card({
        title, sub: question, body: `<div data-ops-block aria-live="polite">${UI.loadingState(2)}</div>`,
      })).join("")}</div>`;
    root.addEventListener("click", (event) => {
      const link = event.target.closest("[data-ops-link]");
      if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const { route, params } = links[link.dataset.opsLink];
      event.preventDefault();
      ctx.openRoute(route, params);
    });
    host.replaceChildren(root);
    const slots = root.querySelectorAll("[data-ops-block]");
    await Promise.all(blocks.map(async ({ title, load }, index) => {
      try {
        slots[index].innerHTML = await load({ row, queue, buckets, anchor });
      } catch (error) {
        slots[index].innerHTML = error?.status === 403
          ? UI.noAccess({ what: title, error })
          : UI.errorState({ title: `${title} could not load`, text: "Reload the page to try again." });
      }
    }));
  }

  RoleDashboards.register("requester", {
    title: "Requester Dashboard",
    render(host, ctx) {
      const list = linkTo("requisitions", { tab: "mine", mine: true });
      return dashboard(host, ctx, this.title, "Own purchases", [
        {
          title: "My Purchase Requisitions",
          question: "Which requisitions can I move, and who has the ones I submitted?",
          async load({ queue, row }) {
            const requisitions = await ctx.api.getJSON("/api/requisitions");
            const mine = requisitions.filter((req) => req.mine);
            const toFinish = (req) => req.status === "returned" || req.status === "draft";
            const actionRows = mine.filter(toFinish).sort((a, b) => Number(b.status === "returned") - Number(a.status === "returned"));
            const requisitionRow = (req) => ({
              title: join(req.id, req.title),
              detail: join(
                req.status === "returned" ? "Correct and resubmit" : req.status === "draft" ? "Finish and submit" :
                  req.waiting_for ? `Waiting for ${req.waiting_for}` :
                    req.status === "pending" ? "Waiting for approval" : "Approved for purchasing",
                toFinish(req) && req.reason,
                dated("Created", req.created_at),
              ),
              status: statusBadge(req.status), target: linkTo("requisitions", { id: req.id }),
            });
            const progress = mine.filter((req) => ["pending", "approved"].includes(req.status));
            return queue({
              rows: actionRows.map(requisitionRow), target: list, label: "Requests to finish",
              empty: "No returned requisitions or drafts", note: requisitions.length === 500
                ? "Shows your requisitions within the register’s latest 500 records." : "",
            }) + `<h3 class="u-mt-3">Purchases in progress</h3>${progress.length
              ? progress.slice(0, PREVIEW).map(requisitionRow).map(row).join("")
              : '<p class="cell-muted">No purchases in progress in the register.</p>'}`;
          },
        },
        {
          title: "Pending Service Entry",
          question: "Which services need my confirmation?",
          async load({ queue }) {
            const { lines } = await ctx.api.getJSON("/api/services/to-confirm");
            return queue({
              rows: lines.map((line) => ({
                title: join(line.name, line.supplier),
                detail: join(`${line.po_no} / ${line.line_no}`, `${qty(line.left, line.uom)} left to confirm`, dated("Needed by", line.need_by)),
                target: linkTo("services", { tab: "todo", po: line.po_no, line: line.line_no }),
              })),
              target: linkTo("services", { tab: "todo" }), label: "Service lines to confirm", empty: "Nothing awaits your confirmation",
            });
          },
        },
      ], ctx.me?.permissions?.includes("request.create"));
    },
  });

  async function freshness(ctx, entities) {
    if (!ctx.me?.permissions?.includes("admin.erp")) {
      return '<p class="cell-muted">Data last updated · Not available yet for this work view.</p>';
    }
    try {
      const feeds = (await ctx.api.getJSON("/api/erp/freshness")).filter((feed) => entities.includes(feed.entity));
      if (!feeds.length) return '<p class="cell-muted">Data last updated · No data received.</p>';
      return feeds.map((feed) => `<p class="cell-muted u-mb-2">${escapeHtml(join(
        words(feed.label?.replace(/^the /, "") || feed.entity),
        feed.last_synced_at ? `Data last updated ${inIst(feed.last_synced_at)}` : "Data last updated · No data received",
        feed.last_synced_at && feed.stale && "Update overdue",
      ))}</p>`).join("");
    } catch {
      return '<p class="cell-muted">Data last updated · Feed status could not load.</p>';
    }
  }

  RoleDashboards.register("planner", {
    title: "Planning Dashboard",
    render(host, ctx) {
      const latest = ctx.api.getJSON("/api/mrp/runs").then((runs) => runs[0]);
      const detail = latest.then((run) => run && ctx.api.getJSON(`/api/mrp/runs/${encodeURIComponent(run.no)}`));
      const runList = linkTo("mrp");
      const through = businessDate(6);
      const now = businessToday();
      return dashboard(host, ctx, this.title, "Planning · latest permitted run", [
        {
          title: "Latest MRP Run", question: "Is the latest plan ready to use?",
          async load({ row, anchor }) {
            const [run, feeds] = await Promise.all([
              detail, freshness(ctx, ["production_plan", "stock", "bom", "item_master", "open_po"]),
            ]);
            return (run ? row({
              title: run.no, detail: join(run.parameters.location, `Run at ${inIst(run.run_at)}`, dated("Business date", run.business_date)),
              status: UI.pill(words(run.status === "done" ? "Completed" : run.status), run.status === "superseded" ? "muted" : "done"),
              target: linkTo("mrp", { id: run.no }),
            }) : UI.emptyState({ title: "No MRP run is available", actions: anchor(runList, "Open MRP Runs", "btn btn-sm"), compact: true })) + feeds;
          },
        },
        {
          title: "Planning Exceptions", question: "Which requirements need intervention this week?",
          async load({ queue }) {
            const run = await latest;
            if (!run) return unavailable("Run MRP to see planning exceptions.");
            const { items } = await ctx.api.getJSON(`/api/mrp/runs/${encodeURIComponent(run.no)}/exceptions`);
            const actionDate = (item) => item.target_due_on || item.current_due_on;
            const target = linkTo("mrp", { id: run.no, tab: "exceptions", dueThrough: through });
            const rows = items.filter((item) => !actionDate(item) || actionDate(item) <= through)
              .sort((a, b) => byDate(actionDate(a), actionDate(b)));
            return queue({
              target, label: "Exceptions due through " + formatDate(through), empty: "No exceptions due in this period",
              rows: rows.map((item) => ({
                title: join(item.item_code, words(item.kind)),
                detail: join(item.source_ref, qty(item.qty, item.uom), dated("Due", actionDate(item))),
                target: linkTo("mrp", { ...target.params, line: item.line_no, exception: item.id }),
              })),
              note: `Run ${run.no} · Includes overdue exceptions.`,
            });
          },
        },
        {
          title: "Requirements ready for stock check", question: "What can I send for stock check?",
          async load({ queue }) {
            const run = await detail;
            if (!run) return unavailable("Run MRP to review requirements for stock check.");
            if (!ctx.me?.permissions?.includes("mrp.release")) return UI.noAccess({ what: "release to stock check" });
            const target = linkTo("mrp", { id: run.no, tab: "short" });
            if (run.status === "superseded" || (run.status === "done" && run.business_date !== now)) {
              return unavailable("Open the run to refresh the plan before release.");
            }
            const rows = run.status === "done" ? run.lines.filter((line) => positive(line.release_qty)) : [];
            return queue({
              target, label: "Buy lines to review", empty: "No buy lines to release from this run",
              rows: rows.sort((a, b) => byDate(a.order_by, b.order_by)).map((line) => ({
                title: line.item_name, detail: join(qty(line.release_qty, line.uom), dated("Order by", line.order_by)),
                target: linkTo("mrp", { ...target.params, line: line.line_no }),
              })),
              note: "The release rechecks the run against current inputs.",
            });
          },
        },
        {
          title: "Material Shortages", question: "Which shortages need follow-up, and which became requisitions?",
          async load({ queue }) {
            const run = await detail;
            if (!run) return unavailable("Run MRP to see planned shortages.");
            const target = linkTo("mrp", { id: run.no, tab: "short" });
            const short = run.lines.filter((line) => positive(line.net)).sort((a, b) => byDate(a.need_date, b.need_date));
            const planNos = new Set(short.slice(0, PREVIEW)
              .filter((line) => line.request_no && line.pegged_order_no).map((line) => line.pegged_order_no));
            const progress = new Map(await Promise.all([...planNos].map(async (no) => {
              const result = await ctx.api.getJSON(`/api/trace/plan?plan_no=${encodeURIComponent(no)}`).catch(() => null);
              return [no, result?.lines?.[0]?.stages];
            })));
            return queue({
              target, label: "Short lines at the time of the run", empty: "No shortages in this run",
              rows: short.map((line) => {
                const stages = progress.get(line.pegged_order_no);
                const requisition = stages?.some((stage) => stage.key === "shortage" && stage.no === line.request_no)
                  && stages.find((stage) => stage.key === "request" && stage.no);
                return {
                  title: line.item_name,
                  detail: join(line.pegged_order_no, `${qty(line.net, line.uom)} short`, dated("Needed by", line.need_date),
                    line.request_no && `Material request ${line.request_no}`,
                    requisition && `Plan requisition ${requisition.no} · ${requisition.detail}`),
                  target: linkTo("mrp", { ...target.params, line: line.line_no }),
                };
              }),
              note: "Purchase order progress is unavailable for these run lines.",
            });
          },
        },
      ]);
    },
  });

  const receiving = (params = {}) => linkTo("goods-receipt/inbound", params);
  const shortages = linkTo("shortages");
  const openRequests = linkTo("material-requests", { tab: "open", status: "open" });
  const companyRegister = "Company register · Store filters are unavailable for this queue.";

  RoleDashboards.register("storekeeper", {
    title: "Stores Dashboard",
    render(host, ctx) {
      const location = placeOf(ctx);
      const receivingScope = location ? { location } : {};
      const requestsAt = ctx.api.getJSON(location ? "/api/material-requests" : "/api/material-requests?status=open")
        .then(({ requests }) => location ? requests.filter((request) => request.location_code === location) : requests);
      const scopeNote = location ? "" : companyRegister;
      const freshnessText = freshness(ctx, ["stock", "goods_receipt", "open_po"]);
      return dashboard(host, ctx, this.title, join("Receiving and stock", location), [
        {
          title: "Inbound Deliveries", question: "Which goods are due today or overdue?",
          async load({ queue }) {
            const { on, lines } = await ctx.api.getJSON("/api/receiving/due-today?" +
              new URLSearchParams({ include_overdue: true, ...receivingScope }));
            return queue({
              target: receiving({ ...receivingScope, dueThrough: on }), label: "Goods lines due or overdue", empty: "No deliveries due today or overdue",
              rows: lines.slice().sort((a, b) => byDate(a.due_on, b.due_on)).map((line) => ({
                title: join(line.po_no, line.item),
                detail: join(line.supplier, line.location, `${qty(line.remaining, line.uom)} remaining`, dated("Due", line.due_on)),
                status: UI.pill(line.overdue ? "Overdue" : "Due today", line.overdue ? "blocked" : "waiting"),
                target: receiving({ id: line.po_no, ...receivingScope, line: line.line_no }),
              })),
            }) + await freshnessText;
          },
        },
        {
          title: "Unordered Receipts", question: "Which arrivals still need an order or a disposition?",
          async load({ queue }) {
            const target = linkTo("goods-receipt/unordered", { ...receivingScope, openOnly: true });
            const rows = await ctx.api.getJSON("/api/unordered-receipts?open_only=true");
            return queue({
              target, label: "Open unordered receipts", empty: "No unordered receipts need follow-up", note: scopeNote,
              rows: rows.filter((receipt) => !location || receipt.location === location)
                .sort((a, b) => byDate(a.received_on, b.received_on)).map((receipt) => ({
                title: join(receipt.id, receipt.item),
                detail: join(receipt.supplier, receipt.location, qty(receipt.qty, receipt.uom), dated("Arrived", receipt.received_on)),
                status: statusBadge(receipt.status), target: linkTo(target.route, { ...target.params, search: receipt.id }),
              })),
            });
          },
        },
        {
          title: "Open Material Requests", question: "Which material requests still need stock or an issue?",
          async load({ queue }) {
            const requests = (await requestsAt).filter((request) => request.status === "open");
            const target = linkTo(openRequests.route, { ...openRequests.params, ...receivingScope });
            return queue({
              target, label: "Open requests", empty: "No open material requests", note: scopeNote,
              rows: requests.map((request) => ({
                title: join(request.no, request.lines[0]?.item_name || request.lines[0]?.item_code),
                detail: join(request.order_no, request.location_code, dated("Needed by", request.need_by)),
                target: linkTo(target.route, { ...target.params, search: request.no }),
              })),
            });
          },
        },
        {
          title: "Material Shortages", question: "Which needs still have an uncovered quantity?",
          async load({ queue }) {
            const [rows, requests] = await Promise.all([ctx.api.getJSON("/api/shortages"), location ? requestsAt : []]);
            const atSite = new Set(requests.map((request) => request.no));
            const target = linkTo(shortages.route, receivingScope);
            return queue({
              target, label: "Confirmed short lines", empty: "No confirmed shortages", note: scopeNote,
              rows: rows.filter((line) => !location || atSite.has(line.mr_no)).map((line) => ({
                title: join(line.mr_no, line.item_name),
                detail: join(line.order_no, `${qty(line.short_qty, line.uom)} short`, dated("Needed by", line.need_by),
                  line.request_no ? join(line.request_no, words(line.request_status)) : "Awaiting a purchase requisition"),
                target: linkTo(target.route, { ...target.params, search: line.mr_no, item: line.item_code }),
              })),
            });
          },
        },
        {
          title: "Stock checks awaiting confirmation", question: "What must we count or confirm this shift?",
          async load({ queue }) {
            const target = linkTo("store-check", receivingScope);
            const [checks, requests] = await Promise.all([ctx.api.getJSON("/api/store-checks"), location ? requestsAt : []]);
            const atSite = new Set(requests.map((request) => request.no));
            return queue({
              target, label: "Checks to confirm", empty: "No stock checks await confirmation", note: scopeNote,
              rows: checks.filter((check) => !location || atSite.has(check.mr_no)).map((check) => ({
                title: join(check.no, check.lines[0]?.item_name),
                detail: join(check.mr_no, check.location_name, dated("Proposed", check.as_of)),
                target: linkTo("store-check", { id: check.no }),
              })),
            });
          },
        },
        {
          title: "Expected receiving workload", question: "Which days need extra receiving capacity?",
          async load({ buckets }) {
            const orders = await ctx.api.getJSON("/api/receiving/waiting");
            const lines = orders.filter((order) => !location || order.ship_to === location).flatMap((order) => order.lines);
            const today = businessToday();
            const days = Array.from({ length: 7 }, (_, i) => businessDate(i));
            return buckets([
              { label: "Overdue", count: lines.filter((line) => line.due && line.due < today).length,
                target: receiving({ ...receivingScope, dueBefore: today }) },
              ...days.map((date) => ({ label: formatDate(date), count: lines.filter((line) => line.due === date).length,
                target: receiving({ ...receivingScope, dueOn: date }) })),
              { label: "Undated", count: lines.filter((line) => !line.due).length,
                target: receiving({ ...receivingScope, undated: true }) },
            ]) + (scopeNote ? `<p class="cell-muted u-mt-2 u-mb-0">${scopeNote}</p>` : "");
          },
        },
        {
          title: "Assigned to me / Team queue", question: "Which work is assigned to me or ready for the team to take?",
          load() {
            return UI.tabs("opsStoreOwnership", [
              { key: "assigned", label: "Assigned to me", html: unavailable("Receiving and stock checks do not expose personal assignments.") },
              { key: "team", label: "Team queue", html: unavailable("Team membership and claimable work are not available.") },
            ], "assigned");
          },
        },
      ]);
    },
  });

  const inspectionList = linkTo("quality-inspection/pending");
  const holdList = linkTo("quality-holds/holds");
  const quarantineList = linkTo("inventory", { tab: "held", quality: "quarantine" });

  async function eligibleInspections(api, location) {
    const queue = await api.getJSON("/api/receipts");
    const pending = queue.filter((receipt) => receipt.inspection === "pending" && receipt.status === "posted"
      && (!location || receipt.location === location));
    const eligible = [];
    // Keep the number of concurrent reads bounded. Receipt detail makes the actor and segregation-of-duties check.
    for (let start = 0; start < pending.length; start += 8) {
      const details = await Promise.all(pending.slice(start, start + 8)
        .map(async (receipt) => {
          try {
            return await api.getJSON(`/api/receipts/${encodeURIComponent(receipt.id)}`);
          } catch (error) {
            if (error?.status !== 404) throw error;
            return null;
          }
        }));
      eligible.push(...details.filter((receipt) => receipt?.can_inspect));
    }
    return { eligible, limited: queue.length === 500 };
  }

  RoleDashboards.register("quality", {
    title: "Quality Dashboard",
    render(host, ctx) {
      const location = placeOf(ctx);
      const locationParams = location ? { location } : {};
      const locationQuery = location ? `?location=${encodeURIComponent(location)}` : "";
      const inspections = eligibleInspections(ctx.api, location);
      const ages = ctx.api.getJSON("/api/exceptions?kind=inspection")
        .then(({ rows }) => new Map(rows.map((item) => [item.ref, item])));
      const holds = ctx.api.getJSON("/api/inventory/holds" + locationQuery).then(({ holds }) => holds);
      return dashboard(host, ctx, this.title, join("Inspection and quarantine", location), [
        {
          title: "Pending Inspections", question: "What can I inspect next?",
          async load({ queue }) {
            const [{ eligible, limited }, ageByReceipt] = await Promise.all([inspections, ages.catch(() => new Map())]);
            const isOverdue = (receipt) => Boolean(ageByReceipt.get(receipt.id)?.case?.overdue);
            eligible.sort((a, b) => Number(isOverdue(b)) - Number(isOverdue(a)) || byDate(a.received_at, b.received_at));
            const hasLots = eligible.slice(0, PREVIEW).some((receipt) => receipt.lines.some((line) => line.lot_id));
            const batches = hasLots ? await ctx.api.getJSON("/api/inventory/batches" + locationQuery)
              .then((data) => data.batches).catch(() => []) : [];
            const batchById = new Map(batches.map((lot) => [lot.lot_id, lot]));
            return queue({
              target: linkTo(inspectionList.route, { ...inspectionList.params, ...locationParams }),
              label: "Receipts you can inspect", empty: "No receipts in this register are ready for you",
              note: limited ? "Inspections are checked within the register’s latest 500 receipts." : "",
              rows: eligible.map((receipt) => {
                const age = ageByReceipt.get(receipt.id)?.age_days;
                const lots = [...new Map(receipt.lines.filter((line) => line.batch_no)
                  .map((line) => [line.batch_no, batchById.get(line.lot_id)])).entries()];
                const batchInfo = lots.map(([no, lot]) => join(`Batch ${no}`, lot?.certificate_verified_at
                  ? "Certificate verified"
                  : (lot?.certificate_no || lot?.certificate_document_id) && "Certificate awaiting verification"));
                return {
                  title: join(receipt.id, receipt.lines[0]?.name),
                  detail: join(receipt.po_no, receipt.location, ...batchInfo,
                    Number.isInteger(age) ? plural(age, "working day") : dated("Received", receipt.received_at)),
                  target: linkTo(inspectionList.route, { id: receipt.id }),
                };
              }),
            });
          },
        },
        {
          title: "Active Holds", question: "Which lots need disposition?",
          async load({ queue }) {
            const [openHolds, cases] = await Promise.all([holds, ctx.api.getJSON("/api/exceptions?kind=held_stock&mine=true")]);
            const byRef = new Map(cases.rows.map((item) => [item.ref, item]));
            return queue({
              target: linkTo(holdList.route, { ...holdList.params, ...locationParams }),
              label: "Holds to review", empty: "No holds await your review",
              rows: openHolds.filter((hold) => byRef.has(`HOLD-${hold.id}`)).map((hold) => ({
                title: join(hold.item_name, hold.reference),
                detail: join(hold.location_code, `${formatQty(hold.left_qty)} held`, hold.reason,
                  plural(byRef.get(`HOLD-${hold.id}`).age_days, "working day")),
                status: UI.pill(words(hold.quality), hold.quality === "blocked" ? "blocked" : "waiting"),
                target: linkTo(holdList.route, { ...holdList.params, hold: hold.id, location: hold.location_code }),
              })),
            });
          },
        },
        {
          title: "Quarantined Stock", question: "Which stock is still in quarantine?",
          async load({ queue }) {
            const { lines } = await ctx.api.getJSON("/api/inventory" + locationQuery);
            return queue({
              target: linkTo(quarantineList.route, { ...quarantineList.params, ...locationParams }),
              label: "Item balances in quarantine", empty: "No stock is in quarantine",
              note: location ? "" : "Company inventory register · Location scope is unavailable.",
              rows: lines.filter((line) => positive(line.quarantine)).map((line) => ({
                title: line.item_name, detail: join(line.location_name || line.location_code, `${qty(line.quarantine, line.uom)} in quarantine`),
                target: linkTo("inventory", { ...quarantineList.params, item: line.item_code, location: line.location_code }),
              })),
            });
          },
        },
        {
          title: "Time waiting for inspection", question: "Where should I start to clear the oldest quarantined goods?",
          async load({ buckets }) {
            const [{ eligible, limited }, ageByReceipt] = await Promise.all([inspections, ages]);
            const waits = eligible.map((receipt) => ageByReceipt.get(receipt.id)?.age_days);
            if (waits.some((age) => !Number.isInteger(age))) {
              return unavailable("Working-day ages are missing for one or more eligible receipts.");
            }
            return buckets([[0, 2], [3, 7], [8, 14], [15, null]].map(([min, max]) => ({
              label: `${max === null ? min + "+" : min + "–" + max} working days`,
              count: waits.filter((age) => age >= min && (max === null || age <= max)).length,
              target: linkTo(inspectionList.route, { ...inspectionList.params, ...locationParams, minAge: min, maxAge: max }),
            }))) + (limited ? '<p class="cell-muted u-mt-2 u-mb-0">Based on the register’s latest 500 receipts.</p>' : "");
          },
        },
      ]);
    },
  });
})();
