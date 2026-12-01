/** The buyer's queues and the three approval work views. */
(() => {
  const esc = escapeHtml;
  const roles = {
    buyer: { title: "Purchasing Dashboard", job: "Buyer" },
    plant_head: { title: "Approvals Dashboard", job: "Plant head" },
    purchase_manager: { title: "Approvals Dashboard", job: "Purchase manager" },
    director: { title: "Director Dashboard", job: "Director" },
  };
  const periods = { 1: "Today", 7: "Last 7 days", 30: "Last 30 days" };
  const labels = {
    auto: "Purchases needing attention", source: "Requisitions and stock to source", quote: "Quotes to check", follow: "Orders needing follow-up",
    attention: "Purchases needing attention", reasons: "Open buying stops by reason", drafts: "Quotes to check", orders: "Orders needing follow-up",
    requisitions: "Requisitions and stock to source", risk: "Open deliveries by due date", awaiting: "Decisions awaiting you", overdue: "Overdue decisions",
    urgent: "Urgent plant requests", inbox: "Approval Inbox", urgentList: "Plant requests by urgency", needBy: "Plant requests by need-by date",
    recent: "Recent decisions", flagged: "Commercial reviews", supplier: "Supplier reviews",
    flags: "Orders by review reason", flaggedList: "Commercial reviews", suppliers: "Supplier reviews",
    value: "Order and award value awaiting you", delayed: "Delayed approval steps", gaps: "Approval routing gaps",
    issues: "Approval coverage", plantValue: "Order and award value by plant", pipeline: "Cross-plant pipeline",
  };
  const scrollPositions = new Map();
  const byId = (a, b) => String(a.id).localeCompare(String(b.id), undefined, { numeric: true });
  const dated = (a, b) => (a || "9999").localeCompare(b || "9999");

  function linkTo(route, params = {}) {
    const { id, ...filters } = params;
    const query = new URLSearchParams(Object.entries(filters).filter(([, value]) => value != null && value !== ""));
    return "#/" + route + (id ? "/" + encodeURIComponent(id) : "") + (query.size ? "?" + query : "");
  }

  function link(target, text, cls = "") {
    if (!target?.startsWith("#/")) return esc(text);
    return '<a class="' + cls + '" href="' + esc(target) + '">' + esc(text) + '</a>';
  }

  function open(ctx, target) {
    const [path, search] = target.slice(2).split("?");
    const [route, id] = path.split("/");
    const params = Object.fromEntries(new URLSearchParams(search));
    if (id) params.id = decodeURIComponent(id);
    ctx.openRoute(route, params);
  }

  function activeLocations(ctx) {
    const locations = [...new Set((ctx.me?.locations || []).filter(Boolean))];
    const plant = locations.includes(ctx.params.plant) ? ctx.params.plant : locations.length === 1 ? locations[0] : "";
    return { locations, plant };
  }

  function inScope(ctx, plant) {
    return ctx.plant ? plant === ctx.plant : !ctx.locations.length || ctx.locations.includes(plant);
  }

  function drill(ctx, queue, filters = {}) {
    return linkTo("dashboard", { period: ctx.period, plant: ctx.plant, queue, ...filters });
  }

  function shift(day, offset) {
    const date = new Date(day + "T00:00:00Z");
    date.setUTCDate(date.getUTCDate() + offset);
    return date.toISOString().slice(0, 10);
  }

  function paise(value) { return AutomatedReportView.paise(value); }
  function money(value) { return AutomatedReportView.money(paise(value)); }
  function version(value) { return value == null ? "" : " · v" + value; }
  function dayKey(value) { return AutomatedReportView.dayKey(value); }
  function details(...args) { return AutomatedReportView.details(...args); }
  function read(ctx, url) { return AutomatedReportView.read(ctx.read, url); }
  function loadError() {
    return UI.errorState({ title: "Unable to load records", text: "Reload the page to try again." });
  }

  function groups(ctx, rows, queue, keys) {
    const counts = new Map();
    for (const row of rows) for (const key of keys(row)) counts.set(key, (counts.get(key) || 0) + 1);
    return [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).slice(0, 5)
      .map(([label, count]) => ({ label, size: count, text: String(count), href: drill(ctx, queue, { filter: label }) }));
  }

  function dateBucket(due, today) {
    return !due ? "Undated" : due < today ? "Overdue" : due <= shift(today, 7) ? "Next 7 days" : "Later";
  }

  function dateSeries(ctx, rows, queue, dateOf) {
    return ["Overdue", "Next 7 days", "Later", "Undated"].map((label) => {
      const count = rows.filter((row) => dateBucket(dateOf(row), ctx.today) === label).length;
      return { label, size: count, text: String(count), href: drill(ctx, queue, { filter: label }) };
    });
  }

  function quoteRows(rfq, doc, work) {
    const href = linkTo("rfqs", { id: doc.id });
    const latest = new Map();
    if (["Compare and award", "Closed short"].includes(work)) {
      for (const quote of doc.quotes) {
        if ((latest.get(quote.supplier_code)?.revision ?? -1) < quote.revision) latest.set(quote.supplier_code, quote);
      }
    }
    const suppliers = new Map(doc.suppliers.map((supplier) => [supplier.code, supplier.name]));
    const quoteItem = (supplier) => [doc.items.join(", "), supplier].filter(Boolean).join(" · ");
    return [
      ...doc.drafts.filter((draft) => ["pending", "needs_person"].includes(draft.status)).map((draft) => ({
        id: "draft:" + draft.id, record: doc.id, item: quoteItem(draft.supplier_name || draft.supplier_code),
        due: rfq.due_date, cutoff: true, href, badge: "Quote draft", tone: "info", owner: "Buyer", action: "Check quote",
        reason: tidyMoney(draft.problems?.join(" · ") || "Supplier reply needs review"),
      })),
      ...[...latest.values()].map((quote) => ({
        id: "quote:" + quote.quote_no, record: doc.id, item: quoteItem(suppliers.get(quote.supplier_code) || quote.supplier_code),
        due: rfq.due_date, cutoff: true, since: quote.received_on, href, badge: "Check quote", tone: "info",
        reason: work + " · Quote" + version(quote.revision) + " · " + quote.channel, owner: "Buyer", action: "Check quote",
      })),
    ];
  }

  function orderFollowUp(doc) {
    const open = doc.lines.filter((line) => ["open", "part_received"].includes(line.status));
    const supply = ["sent", "acknowledged", "part_received"].includes(doc.status) && open.length > 0;
    const first = open.sort((a, b) => dated(a.due, b.due))[0];
    const due = first?.due;
    const excess = doc.excess.some((item) => item.status === "waiting");
    const next = doc.hold_reason || (excess ? "Review excess receipt" : doc.status === "approved" ? "Send approved order" :
      doc.status === "sent" ? "Follow up supplier acknowledgement" : supply ? "Track remaining delivery" : "");
    if (!next || doc.status === "cancelled") return null;
    const reply = doc.acknowledged_version === doc.version ? "Acknowledged" : doc.status.replaceAll("_", " ");
    const badge = doc.hold_reason ? "On hold" : excess ? "Excess goods" : doc.status === "approved" ? "Ready to send" :
      doc.status === "sent" ? "Awaiting reply" : "Delivery follow-up";
    return { id: doc.id, record: doc.id, href: linkTo("purchase-orders", { id: doc.id }), due, supply,
      actionDue: doc.status === "sent" ? doc.ack_due_on || due : due,
      mergeKey: excess && !doc.hold_reason ? "excess:" + doc.id : "",
      item: first?.name || doc.lines[0]?.name || doc.supplier, owner: "Buyer", action: "Review order",
      badge, tone: excess || doc.hold_reason ? "danger" : doc.status === "approved" ? "warning" : "info",
      since: doc.status === "sent" ? doc.sent_at : "",
      reason: [tidyMoney(next), doc.supplier, reply, doc.version == null ? "" : "v" + doc.version].filter(Boolean).join(" · ") };
  }

  function sourceLine(doc, line, route, plant, next) {
    const ref = line.request_no || doc.id;
    return { id: doc.id + ":" + line.line_no, record: ref, item: line.name, due: line.need_by,
      href: linkTo(route, { id: doc.id }), badge: next, tone: next === "Ready to send" ? "warning" : "info", action: "Open sourcing",
      reason: ["Line " + (line.request_line_no || line.line_no), [line.qty, line.uom].filter(Boolean).join(" "), plant].filter(Boolean).join(" · ") };
  }

  const buyerReasons = {
    receipt_excess: ["Excess goods", "danger"], rfq_no_response: ["Closed short", "warning"],
    order: ["Approval blocked", "danger"], quote_sender_check: ["Quote sender check", "warning"],
    quote_expired: ["Quote expired", "danger"], path_case: ["Buying route", "info"],
    po_ack_overdue: ["Late reply", "danger"], supplier_ack_confirm: ["Confirm reply", "info"],
    supplier_sender_check: ["Order sender check", "warning"], consolidated_source: ["Consolidated order", "info"],
    late_supply: ["Late supply", "danger"],
  };

  async function buyerModel(ctx) {
    const [reqs, rfqs, pos, exceptions, inventory] = await Promise.all([
      read(ctx, "/api/requisitions"), read(ctx, "/api/rfqs"), read(ctx, "/api/purchase-orders"),
      read(ctx, "/api/exceptions?mine=true"), read(ctx, "/api/inventory"),
    ]);
    ctx.today = exceptions.data?.as_of || ctx.today;
    const refs = new Set((exceptions.data?.rows || []).map((row) => row.ref.split("/")[0]));
    const rfqCandidates = (rfqs.data || []).filter((row) => ["draft", "sent", "award_proposed"].includes(row.status) || refs.has(row.id));
    const inPlant = (plant) => inScope(ctx, plant);
    const [requests, quotations, orders] = await Promise.all([
      details(ctx.read, "requisitions", (reqs.data || []).filter((row) => row.status === "approved" || refs.has(row.id)).map((row) => row.id)),
      details(ctx.read, "rfqs", rfqCandidates.map((row) => row.id)),
      details(ctx.read, "purchase-orders", (pos.data || []).filter((row) => inPlant(row.ship_to) &&
        (row.held || ["approved", "sent", "acknowledged", "part_received"].includes(row.status) || refs.has(row.id))).map((row) => row.id)),
    ]);
    const rfqById = new Map(rfqCandidates.map((row) => [row.id, row]));
    const plants = new Map([...requests.rows.map((row) => [row.id, row.ship_to]),
      ...quotations.rows.map((row) => [row.id, row.delivery_location]), ...(pos.data || []).map((row) => [row.id, row.ship_to])]);
    const documents = new Map([...requests.rows, ...quotations.rows, ...orders.rows].map((row) => [row.id, row]));
    const current = AutomatedReportView.openStops(exceptions.data?.rows || [], inPlant, plants).map((row) => {
      const ref = row.ref.split("/")[0];
      const doc = documents.get(ref);
      const [badge, tone] = buyerReasons[row.kind] || [row.kind_title, "warning"];
      return { id: row.kind + ":" + row.ref, key: row.kind_title, record: row.ref, href: row.link,
        item: doc?.lines?.[0]?.name || doc?.title, badge, tone, reason: tidyMoney(row.reason),
        owner: row.case?.assignee_name || row.owner, action: "Review case",
        due: dayKey(row.case?.due_at), overdue: row.case?.overdue, ageDays: row.age_days, since: row.since,
        mergeKey: row.kind === "receipt_excess" ? "excess:" + ref : "" };
    });
    const sourcing = requests.rows.filter((doc) => inPlant(doc.ship_to) && doc.status === "approved").flatMap((doc) =>
      doc.lines.filter((line) => line.status === "open" && !line.source).map((line) =>
        sourceLine(doc, line, "requisitions", doc.ship_to, "Source approved line")));
    const replies = [];
    for (const doc of quotations.rows.filter((row) => inPlant(row.delivery_location))) {
      const rfq = rfqById.get(doc.id);
      const work = AutomatedReportView.rfqWork(rfq, doc);
      if (["Ready to send", "Compare and award", "Awaiting quotes"].includes(work)) {
        sourcing.push(...doc.lines.filter((line) => line.request_no).map((line) =>
          sourceLine(doc, line, "rfqs", doc.delivery_location, work)));
      }
      replies.push(...quoteRows(rfq, doc, work));
      if (["Ready to send", "Award awaiting approval"].includes(work)) {
        const send = work === "Ready to send";
        current.push({ id: doc.id, key: work, record: doc.id, href: linkTo("rfqs", { id: doc.id }), item: doc.items.join(", "),
          badge: send ? work : "Award approval", tone: send ? "warning" : "info",
          reason: send ? "Confirm and send the quotation request" : doc.award_decision.reason || "Supplier selection awaits approval",
          cutoff: true, due: rfq.due_date, since: rfq.created_at, owner: doc.award_decision?.approver_name || "Buyer",
          action: send ? "Review send" : "View award" });
      }
    }
    for (const item of (inventory.data?.lines || []).filter((row) => inPlant(row.location_code) &&
      ["stockout", "below_safety", "reorder"].includes(row.status))) {
      sourcing.push({ id: item.location_code + ":" + item.item_code, record: item.item_code, item: item.item_name,
        href: linkTo("inventory", { location: item.location_code, search: item.item_code }),
        badge: "Low stock", tone: "warning", reason: `${item.available} ${item.uom} available · ${item.location_code}`, action: "Review stock" });
    }
    const follow = orders.rows.map(orderFollowUp).filter(Boolean);
    for (const rows of [sourcing, replies, follow]) rows.sort((a, b) => dated(a.due, b.due) || byId(a, b));
    const deliveries = follow.filter((row) => row.supply);
    const quoteError = rfqs.error || quotations.error;
    const orderError = pos.error || orders.error;
    const stopsError = exceptions.error || quoteError || ((ctx.plant || ctx.locations.length) && (pos.error || requests.error));
    const sourceError = reqs.error || requests.error || quoteError || inventory.error;
    return { deliveries, lists: {
      attention: { rows: current, error: stopsError, filter: (row, value) => row.key === value },
      drafts: { rows: replies, error: quoteError },
      orders: { rows: follow, error: orderError, filter: (row, value) => row.supply && dateBucket(row.due, ctx.today) === value },
      requisitions: { rows: sourcing, error: sourceError },
    } };
  }

  const buyerTiles = [
    { key: "auto", queue: "attention", label: "Needs attention", symbol: "attention", title: "Open buying cases and RFQs awaiting send or award approval" },
    { key: "source", queue: "requisitions", label: "To source", symbol: "source", title: "Approved lines, live RFQ lines and low-stock item locations" },
    { key: "quote", queue: "drafts", label: "Quotes to check", symbol: "quotes", title: "Reply drafts and latest entered quotes on RFQs that need review" },
    { key: "follow", queue: "orders", label: "Order follow-up", symbol: "orders", title: "Orders to dispatch, acknowledge, receive or resolve" },
  ];
  const workFilters = [["all", "All"], ["attention", "Attention"], ["drafts", "Quotes"], ["orders", "Orders"]];
  const buyerGrid = [...buyerTiles.map(({ key }) => [key, 3]), ["work", 12], ["reasons", 6], ["risk", 6], ["requisitions", 12]];

  function daysFrom(today, date) {
    return date ? (Date.parse(date) - Date.parse(today)) / 86400000 : null;
  }

  function buyerRow(ctx, row) {
    const due = row.actionDue || row.due;
    const remaining = daysFrom(ctx.today, due);
    const overdue = row.overdue || (remaining != null && remaining < 0);
    const dueSoon = remaining != null && remaining <= 2;
    const waited = row.ageDays ?? (row.since ? Math.max(0, -daysFrom(ctx.today, dayKey(row.since))) : null);
    const time = due ? (overdue ? "Overdue" : remaining === 0 ? "Due today" :
      (row.cutoff ? "Cutoff " : "Due ") + formatDate(due)) :
      overdue ? "Overdue" : waited == null ? "" : waited === 0 ? "Today" : plural(waited, row.ageDays == null ? "day" : "working day");
    return { ...row, time, timeTitle: due ? (row.cutoff ? "Cutoff " : "Due ") + formatDate(due) +
      (waited > 0 ? " · Waiting " + plural(waited, row.ageDays == null ? "day" : "working day") : "") : time,
      timeTone: overdue ? "danger" : dueSoon ? "warning" : "neutral", waited: waited ?? -1,
      urgency: overdue ? 0 : dueSoon ? 1 : row.tone === "danger" || row.tone === "warning" ? 2 : 3 };
  }

  function buyerWork(ctx, lists) {
    const sorted = (rows) => rows.map((row) => buyerRow(ctx, row)).sort((a, b) =>
      a.urgency - b.urgency || b.waited - a.waited || dated(a.actionDue || a.due, b.actionDue || b.due) || byId(a, b));
    const attentionKeys = new Set(lists.attention.rows.flatMap((row) => row.mergeKey ? [row.mergeKey] : []));
    const work = {
      all: { rows: sorted([...lists.attention.rows, ...lists.drafts.rows, ...lists.orders.rows.filter((row) => !attentionKeys.has(row.mergeKey))]),
        error: lists.attention.error || lists.drafts.error || lists.orders.error },
    };
    for (const [key] of workFilters.slice(1)) work[key] = { ...lists[key], rows: sorted(lists[key].rows) };
    return work;
  }

  function buyerHistory(ctx, lists) {
    if (!ctx.me?.tenant || ctx.me.user_id == null) return {};
    const key = "procureos_buy_counts:" + JSON.stringify([ctx.me.tenant, ctx.me.user_id, ctx.plant, [...ctx.locations].sort()]);
    const weekAgo = shift(ctx.today, -7);
    const counts = Object.fromEntries(buyerTiles.filter(({ queue }) => !lists[queue].error)
      .map(({ key, queue }) => [key, lists[queue].rows.length]));
    let days = {};
    try {
      const saved = JSON.parse(localStorage.getItem(key) || "{}") || {};
      days = Object.fromEntries(Object.entries(saved).filter(([date]) => date >= weekAgo && date <= ctx.today));
      days[ctx.today] = { ...days[ctx.today], ...counts };
      localStorage.setItem(key, JSON.stringify(days));
    } catch { /* These comparisons are optional when browser storage is blocked. */ }
    return Object.fromEntries(Object.entries(counts).map(([key, count]) => {
      const history = Array.from({ length: 7 }, (_, index) => days[shift(ctx.today, index - 6)]?.[key] ?? null);
      const prior = days[weekAgo]?.[key];
      const delta = Number.isFinite(prior) ? count - prior : null;
      return [key, { history, change: { delta, tone: delta > 0 ? "danger" : delta < 0 ? "success" : "neutral" } }];
    }));
  }

  function buyerHeader(ctx) {
    const jobs = typeof WorkViews !== "undefined" ? WorkViews.keys() : [];
    const select = (label, name, choices, value) => `<label>${label}<select name="${name}">${choices.map(([key, text]) =>
      `<option value="${esc(key)}"${String(key) === String(value) ? " selected" : ""}>${esc(text)}</option>`).join("")}</select></label>`;
    const plant = ctx.locations.length > 1 ? select("Plant", "plant",
      [["", "All assigned plants"], ...ctx.locations.map((location) => [location, location])], ctx.plant) : "";
    const job = jobs.length > 1 ? select("Work view", "workView", jobs.map((key) => [key, WorkViews.label(key)]), ctx.role) : "";
    const scope = ctx.plant || (ctx.locations.length ? ctx.locations.join(" · ") : "Assigned procurement scope");
    return `<header class="dash-header"><div><h1>${roles.buyer.title}</h1><p>Buyer · ${esc(scope)}<span data-buy-freshness></span></p></div>
      <form class="dash-header-form" data-buyer-filters>${plant}${job}${select("Period", "period", Object.entries(periods), ctx.period)}
      <button type="submit" class="dash-button">Apply</button></form></header>`;
  }

  function buyerWorkMarkup(ctx, work, active) {
    return DashKit.workList({ ...work[active], limit: 8, viewAllHref: drill(ctx, "work", { work: active }),
      empty: "No work in this queue." });
  }

  function buyerCards(ctx, { lists, deliveries }, work, active) {
    const history = buyerHistory(ctx, lists);
    const cards = Object.fromEntries(buyerTiles.map(({ key, queue, ...tile }, index) => {
      const { rows, error } = lists[queue];
      return [key, DashKit.tile({ ...tile, ...history[key], tint: index + 1, href: drill(ctx, queue),
        value: rows.length || (error ? null : 0), note: error ? (rows.length ? "Some records could not load" : "Unable to load") : "" })];
    }));
    cards.work = DashKit.section({ title: "Needs you now", emphasis: true,
      controls: DashKit.filters({ label: "Filter work", items: workFilters.map(([key, label]) => ({
        key, label, count: work[key].rows.length, active: active === key,
      })) }),
      body: `<div data-buyer-work aria-live="polite">${buyerWorkMarkup(ctx, work, active)}</div>` });
    const reasonLabels = new Map(lists.attention.rows.map((row) => [row.key, row.badge]));
    const reasons = groups(ctx, lists.attention.rows, "attention", (row) => [row.key])
      .map((point) => ({ ...point, fullLabel: point.label, label: reasonLabels.get(point.label) }));
    const leadReason = reasons[0];
    cards.reasons = DashKit.chart({ title: "Open buying stops by reason",
      description: leadReason ? `${leadReason.label} accounts for ${plural(leadReason.size, "open case")}.` : "",
      points: reasons, axis: "Open cases", error: lists.attention.error, empty: "No open buying stops." });
    const dueTones = ["danger", "warning", "success", "neutral"];
    const dates = lists.orders.error && !deliveries.length ? [] : dateSeries(ctx, deliveries, "orders", (row) => row.due)
      .map((point, index) => ({ ...point, tone: dueTones[index] }));
    const overdue = dates[0]?.size;
    cards.risk = DashKit.chart({ title: "Open deliveries by due date",
      description: overdue ? `${plural(overdue, "order")} past the earliest open delivery date.` : "Each order counts under its earliest open delivery date.",
      orientation: "column", points: dates, axis: "Open orders", error: lists.orders.error });
    cards.requisitions = DashKit.section({ title: labels.requisitions, description: "Approved lines, live quotation requests and low-stock items.",
      body: DashKit.workList({ ...lists.requisitions, rows: lists.requisitions.rows.map((row) => buyerRow(ctx, row)),
        limit: 5, viewAllHref: drill(ctx, "requisitions"), empty: "No requisitions or stock need sourcing." }) });
    return cards;
  }

  function buyerDrill(ctx, lists, work, active) {
    const { queue, filter } = ctx.params;
    const list = queue === "work" ? work[active] : Object.hasOwn(lists, queue) ? lists[queue] : null;
    const rows = (list?.rows || []).filter((row) => !list.filter || !filter || list.filter(row, filter));
    const title = queue === "work" ? "Needs you now" : labels[queue] || "Work list";
    const description = queue === "work" ? workFilters.find(([key]) => key === active)?.[1] : filter;
    return DashKit.section({ title, description, controls: link(drill(ctx, "", { work: active }), "Back to dashboard", "dash-text-link"),
      body: DashKit.workList({ rows: rows.map((row) => buyerRow(ctx, row)), error: list?.error }) });
  }

  async function renderBuyer(host, ctx, loaded, place) {
    const { params } = ctx;
    const slots = params.queue ? [["drill", 12]] : buyerGrid;
    host.classList.add("dash-kit");
    host.innerHTML = buyerHeader(ctx) + '<div class="dash-grid" data-buy-grid>' + slots.map(([key, span]) =>
      `<div class="dash-slot" data-dash-span="${span}" data-buy-cell="${key}" style="--dash-span:${span}">${UI.loadingState(2)}</div>`).join("") + "</div>";
    const grid = host.querySelector("[data-buy-grid]");
    let active = workFilters.some(([key]) => key === params.work) ? params.work : "all";
    const form = host.querySelector("[data-buyer-filters]");
    form.onsubmit = (event) => {
      event.preventDefault();
      const fields = Object.fromEntries(new FormData(form));
      if (fields.workView && fields.workView !== ctx.role) {
        WorkViews.select(fields.workView);
        ctx.openRoute("dashboard", { period: fields.period });
      } else ctx.openRoute("dashboard", { queue: params.queue, filter: params.filter, work: active,
        period: fields.period, plant: fields.plant ?? ctx.plant });
    };
    try {
      const model = await buyerModel(ctx);
      if (!grid.isConnected) return;
      const work = buyerWork(ctx, model.lists);
      const cards = params.queue ? { drill: buyerDrill(ctx, model.lists, work, active) } : buyerCards(ctx, model, work, active);
      grid.querySelectorAll("[data-buy-cell]").forEach((cell) => { cell.innerHTML = cards[cell.dataset.buyCell]; });
      const freshness = host.querySelector("[data-buy-freshness]");
      freshness.textContent = loaded() ? " · Data last updated " + formatDate(ctx.today) : "";
      host.onclick = (event) => {
        const filter = event.target.closest("[data-dash-filter]");
        if (filter) {
          active = filter.dataset.dashFilter;
          grid.querySelectorAll("[data-dash-filter]").forEach((button) =>
            button.setAttribute("aria-pressed", String(button === filter)));
          grid.querySelector("[data-buyer-work]").innerHTML = buyerWorkMarkup(ctx, work, active);
          return;
        }
        const anchor = event.target.closest('a[href^="#/"]') || event.target.closest("[data-dash-row]")?.querySelector("a");
        if (!anchor || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        scrollPositions.set(place, window.scrollY);
        open(ctx, anchor.getAttribute("href"));
      };
      if (scrollPositions.has(place)) window.scrollTo(0, scrollPositions.get(place));
    } catch (error) {
      if (grid.isConnected) grid.innerHTML = '<div class="dash-slot">' + (error?.status === 403
        ? UI.noAccess({ what: "this dashboard", error }) : loadError()) + "</div>";
    }
  }

  const approvalRoutes = { request_approval: "requisitions", order_approval: "purchase-orders", award: "rfqs" };
  const supplierKinds = new Set(["supplier.set_status", "supplier.set_bank", "supplier.approve_category"]);
  const commercialKinds = new Set(["po.accept_variance", "po.supplier_price", "po.reduce_source", "invoice.release_block"]);
  const decisionOutcomes = { approved: "Approved", rejected: "Rejected", returned: "Returned", closed: "Balance closed" };

  function workingDecision(item, doc, reminder) {
    const request = item.kind === "request_approval";
    const order = item.kind === "order_approval";
    const pending = doc?.approval?.steps.find((step) => step.status === "pending");
    const line = doc?.lines.filter((line) => !["cancelled", "rejected", "closed"].includes(line.status))
      .sort((a, b) => dated(a.need_by, b.need_by))[0];
    return { id: item.kind + ":" + item.record, record: item.record, kind: item.kind_label, key: item.kind,
      href: item.link.startsWith("#/") ? item.link : linkTo("decisions"),
      request, order, award: item.kind === "award", doc, version: doc?.version ?? doc?.award_decision?.round,
      plant: doc?.ship_to || doc?.delivery_location, amount: item.value, age: item.age_days,
      due: dayKey(reminder?.case?.due_at), overdue: Boolean(reminder?.case?.overdue), needBy: line?.need_by || doc?.need_by,
      item: line?.name || doc?.title, basis: request ? "Estimated value" : approvalRoutes[item.kind] ? "Including GST" : "",
      reason: pending?.why || doc?.hold_reason || doc?.award_decision?.reason || item.detail || item.what,
      owner: pending?.stand_in || pending?.name || doc?.award_decision?.approver_name };
  }

  async function approvalQueue(ctx) {
    const [queue, reminders, work, runs] = await Promise.all([
      read(ctx, "/api/decisions"), read(ctx, "/api/exceptions?kind=approval&mine=true"), read(ctx, "/api/workspace"),
      ctx.role === "director" ? read(ctx, "/api/payment-runs") : {},
    ]);
    const itemsByRecord = new Map();
    for (const item of queue.data?.items || []) {
      // The period award proposal backs the named award decision, whose record and link identify the RFQ.
      if (item.kind === "rfq.award_approve") continue;
      itemsByRecord.set(item.kind + ":" + item.record, item);
    }
    const items = [...itemsByRecord.values()];
    const records = (kind) => items.filter((item) => item.kind === kind).map((item) => item.record);
    const sections = work.data?.sections || [];
    const billSections = sections.filter((row) => ["bills_to_authorise", "bills_to_approve"].includes(row.key));
    const billIds = [...new Set(billSections.flatMap((section) => section.rows.map((item) => item.link.split("/").at(-1))))];
    const [reqs, pos, rfqs, payments, bills] = await Promise.all([
      details(ctx.read, "requisitions", records("request_approval")),
      details(ctx.read, "purchase-orders", records("order_approval")),
      details(ctx.read, "rfqs", records("award")),
      details(ctx.read, "payment-runs", (runs.data || []).filter((row) => row.status === "proposed").map((row) => row.id)),
      details(ctx.read, "invoices", billIds),
    ]);
    const byRef = new Map([...reqs.rows, ...pos.rows, ...rfqs.rows].map((row) => [row.id, row]));
    const billsById = new Map(bills.rows.map((row) => [row.id, row]));
    const byReminder = new Map((reminders.data?.rows || []).map((row) => [row.ref, row]));
    const rows = [];
    const releases = new Set(sections.find((section) => section.key === "releases")?.rows.map((row) => "proposal " + row.id));
    for (const item of items) {
      // These decisions have a named approver in addition to a permission check.
      if (item.kind === "payment_run.approve") continue;
      if (item.kind === "invoice.release_block" && !releases.has(item.record)) continue;
      const doc = byRef.get(item.record);
      const canDecide = item.kind === "award" ? doc?.award_decision?.can_decide : doc?.approval?.can_act;
      if (canDecide === false) continue;
      const row = workingDecision(item, doc, byReminder.get(item.record));
      if (row.plant ? inScope(ctx, row.plant) : !doc || inScope(ctx, row.plant)) rows.push(row);
    }
    if (!ctx.plant && !ctx.locations.length) {
      for (const run of payments.rows.filter((run) => run.can_approve && String(run.proposed_by) !== String(ctx.me.user_id))) {
        const name = run.steps.find((step) => !step.approved_at)?.name;
        rows.push({ id: "payment:" + run.id, record: run.id, kind: "Payment run", href: linkTo("payments", { id: run.id }),
          amount: run.total, due: run.run_date, basis: "Net payable", reason: "Scheduled bank run", owner: name });
      }
    }
    for (const section of billSections) {
      for (const item of section.rows) {
        const record = item.link.split("/").at(-1);
        const bill = billsById.get(record);
        rows.push({ id: "bill:" + item.id, record, kind: section.key === "bills_to_authorise" ? "Bill authorisation" : "Bill approval",
          href: item.link, amount: bill?.total, basis: bill ? "Including GST" : "",
          reason: [bill?.supplier, item.label].filter(Boolean).join(" · "), owner: ctx.me?.display_name });
      }
    }
    const today = queue.data?.as_of || work.data?.as_of || ctx.today;
    rows.sort((a, b) => Number(Boolean(b.overdue)) - Number(Boolean(a.overdue)) || (b.age ?? -1) - (a.age ?? -1) ||
      dated(a.needBy, b.needBy) || byId(a, b));
    return { today, rows, reminderError: reminders.error, requestError: reqs.error || queue.error,
      orderError: pos.error || queue.error, awardError: rfqs.error || queue.error, decisionError: queue.error,
      error: queue.error || work.error || reminders.error || reqs.error || pos.error || rfqs.error || runs.error || payments.error || bills.error,
      supplier: items.filter((item) => supplierKinds.has(item.kind)) };
  }

  function approvalRow(ctx, row, options = {}) {
    const amount = row.amount == null ? "" : [money(row.amount), row.basis].filter(Boolean).join(" ");
    const shown = buyerRow(ctx, { ...row, record: row.record + version(row.version), ageDays: row.age, due: row.due || row.needBy,
      item: row.item || row.plant, badge: row.kind, tone: row.overdue ? "danger" : "info",
      reason: [row.reason, amount].filter(Boolean).map(tidyMoney).join(" · "),
      owner: row.owner || (row.request || row.order || row.award ? ctx.me?.display_name : ""), action: "Review decision", ...options });
    if (row.needBy && shown.due === row.needBy && shown.due !== row.due) {
      shown.time = shown.time === "Overdue" ? "Past need-by" : "Need by " + formatDate(row.needBy);
      shown.timeTitle = shown.timeTitle.replace(/^Due /, "Need by ");
    }
    return shown;
  }

  async function recentDecisions(ctx) {
    const [requests, orders] = await Promise.all([
      read(ctx, "/api/requisitions"), ctx.role === "plant_head" ? {} : read(ctx, "/api/purchase-orders"),
    ]);
    const reqIds = (requests.data || []).filter((row) => !["draft", "cancelled", "withdrawn"].includes(row.status)).map((row) => row.id);
    const poIds = (orders.data || []).filter((row) => inScope(ctx, row.ship_to) && row.status !== "draft").map((row) => row.id);
    const [reqs, pos] = await Promise.all([details(ctx.read, "requisitions", reqIds), details(ctx.read, "purchase-orders", poIds)]);
    const rows = [];
    const from = shift(ctx.today, 1 - ctx.period);
    const recent = (value) => dayKey(value) >= from && dayKey(value) <= ctx.today;
    const recentCloses = (doc) => (doc.closure?.short_closes || []).filter((row) => row.status === "closed" && recent(row.decided_at));
    const people = pos.rows.some((doc) => recentCloses(doc).some((close) => close.approver))
      ? await read(ctx, "/api/me/deputies") : {};
    const names = new Map((people.data?.people || []).map((person) => [person.code, person.name]));
    for (const [route, docs, label] of [
      ["requisitions", reqs.rows, "Requisition"], ["purchase-orders", pos.rows, "Purchase order"],
    ]) {
      for (const doc of docs.filter((row) => inScope(ctx, row.ship_to))) {
        const add = (outcome, at, name, id) => rows.push({ id: doc.id + ":" + id, at, href: linkTo(route, { id: doc.id }),
          record: doc.id + version(doc.version), item: label, badge: decisionOutcomes[outcome],
          tone: outcome === "rejected" ? "danger" : outcome === "returned" ? "info" : "success",
          reason: doc.ship_to || label, owner: name, time: topbarWhen(at), action: "View decision" });
        for (const step of doc.approval.steps.filter((row) => recent(row.acted_at) && Object.hasOwn(decisionOutcomes, row.status))) {
          add(step.status, step.acted_at, step.stand_in || step.name, step.step);
        }
        for (const close of recentCloses(doc)) {
          const ownName = close.decided_by === String(ctx.me.user_id) ? ctx.me.display_name : "";
          add(close.status, close.decided_at, names.get(close.approver) || ownName || close.approver, "close:" + close.id);
        }
      }
    }
    rows.sort((a, b) => Date.parse(b.at) - Date.parse(a.at) || byId(a, b));
    return { rows,
      error: requests.error || orders.error || reqs.error || pos.error, empty: "No completed purchasing approvals in this period",
      note: ctx.role === "plant_head" ? "Latest requisition approval steps at your plants." :
        "Latest requisition and PO approval steps in this scope, including short closes.",
    };
  }

  function figure(ctx, key, value, queue, title, error, filter) {
    return { key, label: labels[key], value, title, href: drill(ctx, queue, { filter }),
      note: error ? (value == null ? "Unable to load" : "Some records could not load") : "" };
  }

  function countFigure(ctx, key, rows, queue, title, error, filter) {
    return figure(ctx, key, rows.length || (error ? null : 0), queue, title, error, filter);
  }

  function decisionChart(ctx, rows, error) {
    const points = groups(ctx, rows, "inbox", (row) => [row.kind]);
    return DashKit.chart({ title: "Decisions by type", description: "The largest groups in your decision queue.",
      axis: "Decisions", points, error, empty: "No decisions are waiting for you" });
  }

  function plantModel(ctx, model, queue) {
    const latest = shift(ctx.today, 7);
    const requests = queue.rows.filter((row) => row.request).sort((a, b) => dated(a.needBy, b.needBy) || byId(a, b));
    const urgent = (row) => row.needBy && row.needBy <= latest;
    model.tiles.push(countFigure(ctx, "overdue", queue.rows.filter((row) => row.overdue), "inbox",
      "Open approval reminders marked overdue", queue.reminderError || queue.decisionError, "overdue"),
    countFigure(ctx, "urgent", requests.filter(urgent), "urgentList",
      "Your pending requests due by " + formatDate(latest), queue.requestError, "urgent"));
    model.lists.urgentList = { rows: requests.map((row) => approvalRow(ctx, row, {
      due: row.needBy, badge: row.doc?.priority || "Request", reason: row.doc?.requested_by || row.reason, action: "Review request",
    })), error: queue.requestError, note: "Pending requests assigned to you, earliest need-by first.",
      filter: (row, params) => !params.filter || (params.filter === "urgent" ? urgent(row) : dateBucket(row.needBy, ctx.today) === params.filter),
      filterLabel: (params) => params.filter === "urgent" ? "Due within 7 days or overdue" : params.filter };
    const tones = ["danger", "info", "success", "neutral"];
    model.charts.push(DashKit.chart({ title: labels.needBy, description: "Use need-by dates to identify requests that may affect plant work.",
      orientation: "column", axis: "Pending requisitions", error: queue.requestError,
      points: queue.requestError && !requests.length ? [] : dateSeries(ctx, requests, "urgentList", (row) => row.needBy)
        .map((point, index) => ({ ...point, tone: tones[index] })) }), decisionChart(ctx, queue.rows, queue.error));
    model.support.push("urgentList");
    model.workGroups.push(["requests", "Requests", model.work.filter((row) => row.request)], ["other", "Other decisions", model.work.filter((row) => !row.request)]);
  }

  async function managerModel(ctx, model, queue, vendors) {
    const waiting = queue.rows.filter((row) => row.order && row.doc);
    const controls = await Promise.all(waiting.map((row) =>
      read(ctx, "/api/purchase-orders/" + encodeURIComponent(row.record) + "/buying-decision")));
    const flags = waiting.map((row, index) => {
      const doc = row.doc;
      const buying = controls[index].data;
      const current = buying?.version === doc.version ? buying : null;
      const reasons = [
        doc.hold_reason ? "Order on hold" : "",
        current?.comparison.some((line) => line.qualifying_count < line.minimum) ? "Too few qualifying quotations" : "",
        current?.override_reason ? "Supplier selection overridden" : "",
      ].filter(Boolean);
      if (!reasons.length) reasons.push("PO approval");
      return approvalRow(ctx, row, { reasons, item: doc.supplier, badge: reasons[0],
        tone: doc.hold_reason ? "danger" : reasons[0] === "PO approval" ? "info" : "warning",
        reason: [tidyMoney(doc.hold_reason || reasons.join(" · ")), money(doc.taxable) + " before GST"].join(" · "),
        owner: row.owner || doc.waiting_for, action: "Open review" });
    });
    const commercial = queue.rows.filter((row) => commercialKinds.has(row.key)).map((row) =>
      approvalRow(ctx, row, { reasons: [row.kind], action: "Open review" }));
    const reviews = [...flags, ...commercial];
    const supplier = queue.supplier.map((item) => buyerRow(ctx, { id: item.kind + ":" + item.record,
      record: item.record, href: item.link, badge: item.kind_label, tone: "info",
      reason: item.what, owner: item.detail, ageDays: item.age_days, action: "Review supplier" }));
    for (const vendor of (vendors.data || []).filter((row) => ["draft", "prospect"].includes(row.status))) {
      const state = !vendor.identity_checked && vendor.status === "prospect" ? "Identity check pending" : "Onboarding review";
      supplier.push(buyerRow(ctx, { id: vendor.id, record: vendor.id, item: vendor.name, href: linkTo("vendors", { id: vendor.id }),
        badge: state, tone: vendor.open_flags ? "warning" : "info",
        reason: vendor.open_flags ? plural(vendor.open_flags, "open flag") : state, action: "Review supplier" }));
    }
    const error = queue.orderError || controls.find((result) => result.error)?.error;
    const supplierError = vendors.error || queue.decisionError;
    model.tiles.push(countFigure(ctx, "flagged", reviews, "flaggedList", "Pending PO approvals and commercial proposals in your inbox", error),
      countFigure(ctx, "supplier", supplier, "suppliers", "Supplier proposals and suppliers still in onboarding", supplierError));
    model.lists.flaggedList = { rows: reviews, error, note: "Order values are before GST. Proposal values use the amount on the decision record.",
      filter: (row, params) => !params.filter || row.reasons.includes(params.filter) };
    model.lists.suppliers = { rows: supplier, error: supplierError };
    const other = new Set([...reviews, ...supplier].map((row) => row.id));
    const remaining = model.work.filter((row) => !other.has(row.id));
    model.work = [...reviews, ...supplier, ...remaining];
    model.workError ||= error || supplierError;
    model.workGroups.push(["commercial", "Commercial", reviews], ["suppliers", "Suppliers", supplier], ["other", "Other decisions", remaining]);
    const orderFlags = flags.length ? flags : commercial;
    model.charts.push(DashKit.chart({ title: labels.flags, description: "See which commercial checks are holding up approvals.",
      axis: flags.length ? "Pending orders" : "Commercial proposals", points: groups(ctx, orderFlags, "flaggedList", (row) => row.reasons), error }),
    decisionChart(ctx, queue.rows, queue.error));
    model.support.push("suppliers");
  }

  function directorModel(ctx, model, queue, coverage, tower) {
    const buying = queue.rows.filter((row) => row.order || row.award).map((row) =>
      approvalRow(ctx, row, { value: paise(row.amount), item: row.plant || "Unassigned" }));
    const total = buying.reduce((sum, row) => sum + (row.value ?? 0n), 0n);
    const byPlant = new Map();
    for (const row of buying) {
      const plant = row.plant || "Unassigned";
      byPlant.set(plant, (byPlant.get(plant) || 0n) + (row.value ?? 0n));
    }
    const orderError = queue.orderError || queue.awardError;
    model.tiles.push(figure(ctx, "value", buying.length || !orderError ? AutomatedReportView.money(total) : null,
      "plantValue", "Pending order and award approval values, including GST", orderError));
    model.lists.plantValue = { rows: buying, filter: (row, params) => !params.filter || (row.plant || "Unassigned") === params.filter,
      error: orderError };
    const issues = coverage.rows.map((row) => buyerRow(ctx, { ...row, id: row.kind + ":" + row.ref, href: row.link,
      record: row.ref, item: row.plant, ageDays: row.age_days, badge: row.status, reason: tidyMoney(row.reason),
      tone: row.routing ? "danger" : row.delayed ? "warning" : "info", action: "Open approval" }));
    const issueFigure = (key, field, note) => countFigure(ctx, key, issues.filter((row) => row[field]), "issues", note, coverage.error, field);
    model.tiles.push(issueFigure("delayed", "delayed", "Open requisitions with an approval reminder"),
      issueFigure("gaps", "routing", "PO drafts held because nobody may approve"));
    model.lists.issues = { rows: issues, error: coverage.error, note: "Open requisition and PO stages, including reminders and routing holds.",
      filter: (row, params) => !params.filter || row[params.filter] === true };
    model.charts.push(DashKit.chart({ title: labels.plantValue, description: "Compare the value awaiting your decision across plants.",
      axis: "Value including GST (₹)", error: orderError, points: [...byPlant].map(([plant, value]) => ({
        label: plant, size: Number(value) / 100, text: AutomatedReportView.money(value), href: drill(ctx, "plantValue", { filter: plant }),
      })) }),
    DashKit.chart({ title: labels.pipeline, description: "See where open purchasing records are concentrated.",
      axis: "Open records", error: tower.error, points: (tower.data?.stages || []).map((stage) => ({
        label: stage.title, size: stage.count, href: linkTo("procurement-overview", { stage: stage.stage, plant: ctx.plant }),
      })) }));
    const pending = model.work;
    const flagged = issues.filter((row) => row.routing || row.delayed);
    const byRecord = new Map(flagged.map((row) => [row.href, row]));
    const pendingLinks = new Set(pending.map((row) => row.href));
    model.work = [...pending.map((row) => {
      const issue = byRecord.get(row.href);
      return issue ? { ...row, badge: issue.badge, tone: issue.tone, urgency: Math.min(row.urgency, issue.urgency) } : row;
    }), ...flagged.filter((row) => !pendingLinks.has(row.href))];
    model.workError ||= coverage.error;
    model.workGroups.push(["inbox", "Your decisions", pending], ["delayed", "Reminders", flagged.filter((row) => row.delayed)],
      ["routing", "Routing gaps", flagged.filter((row) => row.routing)]);
    model.support.push("issues");
  }

  async function approverModel(ctx) {
    const api = { getJSON: ctx.read };
    const scopes = ctx.plant ? [ctx.plant] : ctx.locations.length ? ctx.locations : [""];
    const [queue, recent, vendors, coverage, tower] = await Promise.all([
      approvalQueue(ctx), recentDecisions(ctx),
      ctx.role === "purchase_manager" ? read(ctx, "/api/vendors") : {},
      ctx.role === "director" ? ProcurementOverviewView.coverageFor(api, scopes) : null,
      ctx.role === "director" ? ProcurementOverviewView.towerFor(api, scopes) : null,
    ]);
    ctx.today = queue.today;
    const work = queue.rows.map((row) => approvalRow(ctx, row));
    const model = {
      tiles: [countFigure(ctx, "awaiting", queue.rows, "inbox", "Current decisions and assigned bills", queue.error)],
      lists: { inbox: { rows: work, error: queue.error, empty: "No decisions are waiting for you",
        note: "Waiting is in working days. Dates come from approval reminders or the scheduled bank run.",
        filter: (row, params) => !params.filter || (params.filter === "overdue" ? row.overdue : row.kind === params.filter) }, recent },
      charts: [], support: [], work, workError: queue.error, workGroups: [],
    };
    if (ctx.role === "plant_head") plantModel(ctx, model, queue);
    if (ctx.role === "purchase_manager") await managerModel(ctx, model, queue, vendors);
    if (ctx.role === "director") directorModel(ctx, model, queue, coverage, tower);
    if (ctx.role !== "director") {
      const history = !recent.error && ctx.period >= 7 ? Array.from({ length: 7 }, (_, index) =>
        recent.rows.filter((row) => dayKey(row.at) === shift(ctx.today, index - 6)).length) : undefined;
      model.tiles.push({ ...countFigure(ctx, "recent", recent.rows, "recent", "Completed purchasing decisions in this period", recent.error),
        key: "recentCount", history });
    }
    model.support.push("recent");
    return model;
  }

  function approverHeader(ctx, role) {
    const jobs = WorkViews.keys();
    const select = (label, name, values, selected) => `<label>${label}<select name="${name}">${values.map(([key, text]) =>
      `<option value="${esc(key)}"${String(key) === String(selected) ? " selected" : ""}>${esc(text)}</option>`).join("")}</select></label>`;
    const plant = ctx.locations.length > 1 ? select("Plant", "plant",
      [["", "All assigned plants"], ...ctx.locations.map((location) => [location, location])], ctx.plant) : "";
    const jobsField = jobs.length > 1 ? select("Work view", "workView", jobs.map((key) => [key, WorkViews.label(key)]), ctx.role) : "";
    const scope = ctx.plant || (ctx.locations.length ? ctx.locations.join(" · ") :
      ctx.role === "plant_head" ? "Assigned decisions" : ctx.role === "director" ? "All authorised plants" : "Assigned procurement scope");
    const overview = ctx.role === "purchase_manager" ? "" :
      link(linkTo("procurement-overview", { plant: ctx.plant }), "Procurement Overview", "dash-text-link");
    return `<header class="dash-header"><div><h1>${esc(role.title)}</h1><p>${esc(role.job + " · " + scope)}<span data-buy-freshness></span></p>
      ${overview}</div><form class="dash-header-form" data-approver-filters>${plant}${jobsField}
      ${select("Period", "period", Object.entries(periods), ctx.period)}<button type="submit" class="dash-button">Apply</button></form></header>`;
  }

  function sortedWork(rows) {
    return [...rows].sort((a, b) => (a.urgency ?? 3) - (b.urgency ?? 3) ||
      (b.waited ?? -1) - (a.waited ?? -1) || dated(a.due || a.needBy, b.due || b.needBy) || byId(a, b));
  }

  function approverWork(ctx, model, group, full) {
    return DashKit.workList({ rows: sortedWork(group[2]), error: model.workError, limit: full ? group[2].length : 8,
      viewAllHref: full ? "" : drill(ctx, "work", { work: group[0] }), empty: "No work in this queue." });
  }

  function approverList(ctx, key, list, full) {
    if (!list) return DashKit.section({ title: "Work list", body: DashKit.workList({ rows: [] }),
      controls: link(drill(ctx, ""), "Back to dashboard", "dash-text-link") });
    const rows = full && list.filter ? list.rows.filter((row) => list.filter(row, ctx.params)) : list.rows;
    return DashKit.section({ title: labels[key], description: [list.note, full && (list.filterLabel?.(ctx.params) || ctx.params.filter)].filter(Boolean).join(" · "),
      controls: full ? link(drill(ctx, ""), "Back to dashboard", "dash-text-link") : "",
      body: DashKit.workList({ ...list, rows, limit: full ? rows.length : 5, viewAllHref: full ? "" : drill(ctx, key) }) });
  }

  async function renderApprover(host, ctx, loaded, place) {
    const { params } = ctx;
    const slot = (key, span, body) => `<div class="dash-slot" data-dash-span="${span}" data-buy-cell="${key}" style="--dash-span:${span}">${body}</div>`;
    host.classList.add("dash-kit");
    host.innerHTML = approverHeader(ctx, roles[ctx.role]) + '<div class="dash-grid" data-buy-grid>' +
      slot("loading", 12, UI.loadingState(4, "Loading decisions…")) + "</div>";
    const grid = host.querySelector("[data-buy-grid]");
    host.querySelector("[data-approver-filters]").onsubmit = (event) => {
      event.preventDefault();
      const fields = Object.fromEntries(new FormData(event.currentTarget));
      if (fields.workView && fields.workView !== ctx.role) {
        WorkViews.select(fields.workView);
        ctx.openRoute("dashboard", { period: fields.period });
      } else ctx.openRoute("dashboard", { queue: params.queue, filter: params.filter, plants: params.plants, work: params.work,
        period: fields.period, plant: fields.plant ?? ctx.plant });
    };
    try {
      const model = await approverModel(ctx);
      if (!grid.isConnected) return;
      const groups = [["all", "All", model.work], ...model.workGroups];
      let active = groups.find(([key]) => key === params.work) || groups[0];
      const full = params.queue === "work";
      const controls = DashKit.filters({ label: "Filter work", items: groups.map(([key, label, rows]) =>
        ({ key, label, count: rows.length, active: key === active[0] })) });
      const work = () => DashKit.section({ title: "Needs you now", emphasis: true,
        controls: full ? link(drill(ctx, "", { work: active[0] }), "Back to dashboard", "dash-text-link") : controls,
        body: `<div data-approver-work aria-live="polite">${approverWork(ctx, model, active, full)}</div>` });
      const icons = ["attention", "quotes", "source", "orders"];
      grid.innerHTML = params.queue ? slot("drill", 12, full ? work() : approverList(ctx, params.queue, model.lists[params.queue], true)) :
        model.tiles.map(({ key, ...tile }, index) => slot(key, 3, DashKit.tile({ ...tile, tint: index + 1, symbol: icons[index] }))).join("") +
        slot("work", 12, work()) + model.charts.map((chart, index) => slot("chart-" + index, 6, chart)).join("") +
        model.support.map((key) => slot(key, 12, approverList(ctx, key, model.lists[key], false))).join("");
      host.querySelector("[data-buy-freshness]").textContent = loaded() ? " · Data last updated " + formatDate(ctx.today) : "";
      host.onclick = (event) => {
        const filter = event.target.closest("[data-dash-filter]");
        if (filter) {
          active = groups.find(([key]) => key === filter.dataset.dashFilter) || groups[0];
          grid.querySelectorAll("[data-dash-filter]").forEach((button) => button.setAttribute("aria-pressed", String(button === filter)));
          grid.querySelector("[data-approver-work]").innerHTML = approverWork(ctx, model, active, false);
          return;
        }
        const anchor = event.target.closest('a[href^="#/"]') || event.target.closest("[data-dash-row]")?.querySelector("a");
        if (!anchor || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        scrollPositions.set(place, window.scrollY);
        open(ctx, anchor.getAttribute("href"));
      };
      if (scrollPositions.has(place)) window.scrollTo(0, scrollPositions.get(place));
    } catch (error) {
      if (grid.isConnected) grid.innerHTML = slot("error", 12, error?.status === 403
        ? UI.noAccess({ what: "this dashboard", error }) : loadError());
    }
  }

  async function render(host, context) {
    const params = typeof Router !== "undefined" ? Router.context?.params || {} : {};
    const period = Object.hasOwn(periods, params.period) ? Number(params.period) : 7;
    let loaded = false;
    const requests = new Map();
    const read = (url) => {
      if (!requests.has(url)) requests.set(url, context.api.getJSON(url).then((data) => {
        loaded = true;
        return data;
      }));
      return requests.get(url);
    };
    const ctx = { ...context, params, period, read, today: businessToday() };
    Object.assign(ctx, activeLocations(ctx));
    const role = roles[ctx.role];
    const place = [ctx.me?.tenant, ctx.me?.user_id, ctx.role, ctx.plant, ctx.period, params.queue || "", params.filter || "", params.plants || ""].join("|");
    if (typeof DashKit === "undefined" && document.readyState === "loading") {
      await new Promise((resolve) => document.addEventListener("DOMContentLoaded", resolve, { once: true }));
      if (!host.isConnected) return;
    }
    if (ctx.role === "buyer") return renderBuyer(host, ctx, () => loaded, place + "|" + (params.work || ""));
    return renderApprover(host, ctx, () => loaded, place);
  }

  for (const [role, spec] of Object.entries(roles)) RoleDashboards.register(role, { title: spec.title, render });
})();
