/** The buyer's queues and the three approval work views. */
(() => {
  const esc = escapeHtml;
  const roles = {
    buyer: { title: "Purchasing Dashboard" },
    plant_head: { title: "Approvals Dashboard" },
    purchase_manager: { title: "Approvals Dashboard" },
    director: { title: "Director Dashboard" },
  };
  const periods = { 1: "Today", 7: "Last 7 days", 30: "Last 30 days" };
  const labels = {
    attention: "Purchases Needing Attention", drafts: "Quotes to Check", orders: "Orders to Follow Up",
    requisitions: "Requisitions and Stock to Source", awaiting: "Waiting for you", overdue: "Overdue decisions",
    urgent: "Urgent plant requests", inbox: "Approval Inbox", urgentList: "Plant requests by urgency", needBy: "Plant requests by need-by date",
    recent: "My decisions", flagged: "Commercial reviews", supplier: "Supplier reviews",
    flags: "Orders by review reason", flaggedList: "Commercial reviews", suppliers: "Supplier reviews",
    value: "Order and award value", delayed: "Delayed approvals", gaps: "Approval routing gaps",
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
  function money(value) { return DashKit.inr(paise(value)); }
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
    const item = doc.items.join(", ");
    const quoteValue = (quote) => {
      const amounts = (doc.comparison?.lines || []).flatMap((line) =>
        line.offers.filter((offer) => offer.quote_no === quote.quote_no).map((offer) => paise(offer.landed)));
      return amounts.length && amounts.every((amount) => amount != null) ? DashKit.inr(amounts.reduce((sum, amount) => sum + amount, 0n)) : "";
    };
    return [
      ...doc.drafts.filter((draft) => ["pending", "needs_person"].includes(draft.status)).map((draft) => ({
        id: "draft:" + draft.id, record: doc.id, item, counterparty: draft.supplier_name || draft.supplier_code,
        due: rfq.due_date, cutoff: true, href, badge: "Quote draft", tone: "info", owner: "Buyer", action: "Check quote",
        reason: tidyMoney(draft.problems?.join(" · ") || "Supplier reply needs review"),
      })),
      ...[...latest.values()].map((quote) => ({
        id: "quote:" + quote.quote_no, record: doc.id, item, counterparty: suppliers.get(quote.supplier_code) || quote.supplier_code,
        due: rfq.due_date, cutoff: true, since: quote.received_on, href, badge: "Check quote", tone: "info",
        reason: work + " · Quote" + version(quote.revision) + " · " + quote.channel, owner: "Buyer", action: "Check quote",
        amount: quoteValue(quote),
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
    return { id: doc.id, record: doc.id, href: linkTo("purchase-orders", { id: doc.id }), due, supply, amount: money(doc.total),
      actionDue: doc.status === "sent" ? doc.ack_due_on || due : due,
      mergeKey: excess && !doc.hold_reason ? "excess:" + doc.id : "",
      item: first?.name || doc.lines[0]?.name, counterparty: doc.supplier, owner: "Buyer", action: "Review order",
      badge, tone: excess || doc.hold_reason ? "danger" : doc.status === "approved" ? "warning" : "info",
      since: doc.status === "sent" ? doc.sent_at : "",
      reason: [tidyMoney(next), doc.supplier, reply, doc.version == null ? "" : "v" + doc.version].filter(Boolean).join(" · ") };
  }

  function sourceLine(doc, line, route, plant, next) {
    const ref = line.request_no || doc.id;
    return { id: doc.id + ":" + line.line_no, record: route === "rfqs" ? doc.id : ref,
      item: line.name, due: line.need_by, dueLabel: "Need by", amount: money(line.value),
      href: linkTo(route, { id: doc.id }), badge: next, tone: next === "Ready to send" ? "warning" : "info", action: "Open sourcing",
      reason: [[formatQty(line.qty), UI.unit(line.uom)].filter(Boolean).join(" "), route === "rfqs" && ref !== doc.id ? ref : "",
        UI.placeName(plant, doc.ship_to_name || doc.delivery_location_name)].filter(Boolean).join(" · ") };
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
        item: doc?.lines?.[0]?.name || doc?.title || doc?.items?.join(", "), counterparty: doc?.supplier,
        badge, tone, reason: tidyMoney(row.reason),
        owner: row.case?.assignee_name || row.owner, action: "Review case",
        due: dayKey(row.case?.due_at), overdue: row.case?.overdue, ageDays: row.age_days, since: row.since,
        amount: money(doc?.total ?? doc?.amount ?? row.amount),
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
      ["stockout", "all_reserved", "below_safety", "reorder"].includes(row.status))) {
      sourcing.push({ id: item.location_code + ":" + item.item_code, record: item.item_code, item: item.item_name,
        href: linkTo("inventory", { location: item.location_code, search: item.item_code }),
        badge: item.status === "all_reserved" ? "All reserved" : "Low stock", tone: "warning",
        reason: `${formatQty(item.available)} ${UI.unit(item.uom)} available · ${UI.placeName(item.location_code, item.location_name)}`, action: "Review stock" });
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
    { queue: "requisitions", label: "Requests to buy", tone: "teal", sub: "Request lines and stock positions" },
    { queue: "drafts", label: "Quotes to review", tone: "amber", sub: "Supplier quotes and drafts" },
    { queue: "orders", label: "Orders to follow up", tone: "blue", sub: "Open order work" },
    { queue: "attention", label: "Buying stops", tone: "violet", sub: "Open cases" },
  ];
  const workFilters = [["all", "All"], ["requisitions", "Requests"], ["drafts", "Quotes"], ["orders", "Orders"], ["attention", "Stops"]];

  function daysFrom(today, date) {
    return date ? (Date.parse(date) - Date.parse(today)) / 86400000 : null;
  }

  function buyerRow(ctx, row) {
    const due = row.actionDue || row.due;
    const remaining = daysFrom(ctx.today, due);
    const overdue = row.overdue || (remaining != null && remaining < 0);
    const dueSoon = remaining != null && remaining <= 2;
    const waited = row.ageDays ?? (row.since ? Math.max(0, -daysFrom(ctx.today, dayKey(row.since))) : null);
    const time = waited == null ? "" : waited === 0 ? "Today" : plural(waited, row.ageDays == null ? "day" : "working day");
    return { ...row, today: ctx.today, overdue, time, waited: waited ?? -1,
      urgency: overdue ? 0 : dueSoon ? 1 : row.tone === "danger" || row.tone === "warning" ? 2 : 3 };
  }

  function buyerWork(ctx, lists) {
    const sorted = (rows) => rows.map((row) => buyerRow(ctx, row)).sort((a, b) =>
      a.urgency - b.urgency || b.waited - a.waited || dated(a.actionDue || a.due, b.actionDue || b.due) || byId(a, b));
    const attentionKeys = new Set(lists.attention.rows.flatMap((row) => row.mergeKey ? [row.mergeKey] : []));
    const requests = lists.requisitions.rows.filter((row) => row.badge === "Source approved line");
    const work = {
      all: { rows: sorted([...lists.attention.rows, ...requests, ...lists.drafts.rows, ...lists.orders.rows.filter((row) => !attentionKeys.has(row.mergeKey))]),
        error: lists.attention.error || lists.requisitions.error || lists.drafts.error || lists.orders.error },
    };
    for (const [key] of workFilters.slice(1)) work[key] = { ...lists[key], rows: sorted(lists[key].rows) };
    return work;
  }

  function buyerHeader(ctx) {
    const request = Auth.can("request.create") ? '<a class="btn btn-primary" href="#/requisitions/new">New request</a>' : "";
    const rfqs = Auth.can("rfq.create") ? '<a class="btn" href="#/rfqs">Open RFQs</a>' : "";
    const newRfq = Auth.can("rfq.create") ? '<button type="button" class="btn" id="newPeriodRfq">New RFQ</button>' : "";
    return `<header class="dash-header page-header">${Dashboard.heading(ctx.me, ctx.today, roles.buyer.title, null, ctx.plant)}
      ${UI.pageActions(request, [newRfq, rfqs])}</header><div id="periodForm"></div>`;
  }

  function dashboardFilters(ctx) {
    const jobs = typeof WorkViews !== "undefined" ? WorkViews.keys() : [];
    const select = (label, name, options, value) => UI.filterSelect({ label, name, options, value, places: name === "plant" });
    const plant = ctx.locations.length > 1 ? select("Plant", "plant",
      [["", "All assigned plants"], ...ctx.locations.map((location) => [location, location])], ctx.plant) : "";
    const job = jobs.length > 1 ? select("Work view", "workView", jobs.map((key) => [key, WorkViews.label(key)]), ctx.role) : "";
    return Dashboard.filters(plant + job + UI.periodSelect(Object.entries(periods), ctx.period), "data-dashboard-filters");
  }

  function buyerWorkMarkup(ctx, work, active) {
    const { rows, error } = work[active];
    return DashKit.workList({ rows: rows.map((row) => ({
      ...row, primary: row.urgency < 2 || ["Open sourcing", "Review send"].includes(row.action),
    })), error, preview: true, limit: 5, empty: "No work in this queue", showReason: true,
      viewAllHref: drill(ctx, "work", { work: active }) });
  }

  function autopilotTile(data, report, ctx) {
    return DashKit.tile({ label: "Autopilot today", value: data.done.count, sub: plural(data.stopped.count, "hold"),
      href: report, tone: "violet", delta: "Buying stops", deltaHref: drill(ctx, "attention") });
  }

  function buyerCards(ctx, { lists, deliveries }, work, active, automation) {
    const cards = {};
    cards.kpi = DashKit.figures(buyerTiles.map(({ queue, ...tile }) => {
      const { rows, error } = lists[queue];
      const awaiting = queue === "orders" ? rows.filter((row) => row.badge === "Awaiting reply").length : 0;
      const value = { ...tile, sub: awaiting ? `${awaiting} awaiting supplier reply` : tile.sub,
        href: drill(ctx, queue), value: rows.length || (error ? "—" : 0),
        status: error ? (rows.length ? "Partial results" : "Could not load") : "" };
      const figure = DashKit.tile(value);
      return queue === "attention" ? `<div data-buyer-ap-kpi>${automation ? autopilotTile(...automation, ctx) : figure}</div>` : figure;
    }), "Purchasing queues");
    cards.work = UI.card({ title: "Needs you now", cls: "suite-buyer-work",
      actions: UI.filterChips({ label: "Filter work", items: workFilters.map(([key, label]) => ({
        key, label, count: work[key].rows.length, active: active === key,
      })) }) + dashboardFilters(ctx),
      body: `<div data-buyer-work aria-live="polite">${buyerWorkMarkup(ctx, work, active)}</div>` });
    const reasonLabels = new Map(lists.attention.rows.map((row) => [row.key, row.badge]));
    const reasons = groups(ctx, lists.attention.rows, "attention", (row) => [row.key])
      .map((point) => ({ ...point, fullLabel: point.label, label: reasonLabels.get(point.label) }));
    cards.reasons = DashKit.chart({ title: "Open Buying Stops by Reason", secondary: true,
      points: reasons, axis: "Open cases", error: lists.attention.error, empty: "No open buying stops." });
    const dueTones = ["danger", "warning", "success", "neutral"];
    const dates = lists.orders.error && !deliveries.length ? [] : dateSeries(ctx, deliveries, "orders", (row) => row.due)
      .map((point, index) => ({ ...point, tone: dueTones[index] }));
    cards.risk = DashKit.chart({ title: "Open deliveries by due date", secondary: true, points: dates, axis: "Open orders", error: lists.orders.error });
    cards.requisitions = DashKit.section({ title: labels.requisitions, secondary: true,
      body: DashKit.workList({ ...lists.requisitions, rows: lists.requisitions.rows.map((row) => buyerRow(ctx, row)),
        limit: 5, viewAllHref: drill(ctx, "requisitions"), empty: "No requisitions or stock need sourcing." }) });
    return cards;
  }

  window.BuyerHome = async ({ get, read: readWork, tile, link, section, inScope, exceptions }) => {
    const [requests, quotes, orders, mismatches, drafts] = await Promise.all([
      tile("requests-to-buy", "Requests to buy", "Approved requests with lines still waiting for sourcing.", "Find a supplier", async () =>
        section("to_source", "Find suppliers").map((row) => ({ ...row, pending: true }))),
      tile("quotes-to-compare", "Quotes ready to compare", "Sent RFQs with quotes and an award still to make.", "Compare quotes and choose a supplier", async () => {
        const candidates = (await get("/api/rfqs")).filter((row) => row.status === "sent" && row.quote_count > 0);
        const docs = await Promise.all(candidates.map((row) => get(`/api/rfqs/${encodeURIComponent(row.id)}`)));
        return docs.flatMap((doc, index) => {
          const row = candidates[index];
          if (!inScope(["rfq.create", "rfq.send"], doc.delivery_location) || AutomatedReportView.rfqWork(row, doc) !== "Compare and award") return [];
          return [{ record: doc.id, item: doc.items?.join(", "), since: row.sent_at, due: row.due_date,
            href: link("rfqs", doc.id), action: "Compare quotes", pending: true }];
        });
      }),
      tile("orders-to-accept", "Orders awaiting supplier acceptance", "Sent orders whose current version still needs the supplier’s answer.", "Follow up with suppliers", async () =>
        (await get("/api/purchase-orders")).filter((row) => inScope(["po.send", "po.create"], row.ship_to) && row.answer?.days_waiting != null)
          .map((row) => ({ record: row.id, item: row.supplier, since: row.answer.sent, due: row.delivery?.due,
            href: link("purchase-orders", row.id), action: "Follow up", pending: true }))),
      tile("invoice-mismatches", "Invoice mismatches to decide", "Blocked invoice match cases assigned to you for a decision.", "Review the invoice difference", async () =>
        exceptions.filter((row) => row.kind === "invoice").map((row) => ({
          record: row.ref, reason: row.reason, since: row.since, href: row.link, action: "Review mismatch", pending: true,
        }))),
      readWork("/api/purchase-orders", []).then((rows) =>
        rows.filter((row) => row.status === "draft" && !row.held && row.mine && inScope(["po.create"], row.ship_to))
          .map((row) => ({ record: row.id, item: row.supplier, since: row.created_at,
            href: link("purchase-orders", row.id), action: "Review draft order" }))),
    ]);
    return { tiles: [requests, quotes, orders, mismatches], pending: drafts };
  };

  window.ManagerHome = async ({ get, tile, link, today, approvalRows }) => {
    const start = today.slice(0, 7) + "-01";
    const period = new URLSearchParams({ start, end: today });
    const sum = (rows, key) => rows.reduce((total, row) => total + (DashKit.paise(row[key]) ?? 0n), 0n);
    const [approvals, spend, savings, automatic] = await Promise.all([
      tile("approvals", "Waiting for my approval", "Decisions waiting for you and their recorded values.", "Review the oldest approval first",
        async () => approvalRows, { value: (rows) => `${rows.length} · ${DashKit.inr(sum(rows, "value"))}` }),
      tile("budget", "Spend this month vs budget", "Posted spend compared with the budget for this month.", "Review budget overruns", async () =>
        (await get("/api/workspace/monthly-budget")).rows.map((row) => ({ ...row,
          record: row.gl_code, item: UI.placeName(row.location), reason: row.cost_centre_code,
          amount: `${UI.money(row.spent)} of ${UI.money(row.budget)}`,
          href: link("report-spend", "", { start, end: today }), action: "Review spend" })), {
        value: (rows) => rows.length ? `${DashKit.inr(sum(rows, "spent"))} / ${DashKit.inr(sum(rows, "budget"))}` : "No budget set",
        bad: (rows) => rows.some((row) => sum([row], "spent") > sum([row], "budget")),
      }),
      tile("quote-savings", "Savings from quotes this month", "Difference between suppliers’ first quotes and the prices agreed this month.", "Review quote savings", async () =>
        (await get(`/api/reports/savings?${period}`)).rows.filter((row) => row.basis === "Negotiated vs. First Quote")
          .map((row) => ({ record: row.month, item: plural(row.lines, "line"), amount: UI.money(row.amount),
            quoteSaving: row.amount, href: link("report-savings", "", { start, end: today }), action: "Review savings" })), {
        value: (rows) => DashKit.inr(sum(rows, "quoteSaving")), bad: (rows) => sum(rows, "quoteSaving") < 0n,
      }),
      tile("automatic", "Orders sent automatically", "Share of orders this month that the system sent to the supplier.",
        "Review orders that needed people", async () => {
          const { rows, share } = await get(`/api/workspace/purchasing-figures?${period}&automatic_orders=true`);
          return rows.map((row) => ({ share, record: row.no, item: row.trade_name || row.legal_name,
            reason: row.automatic ? "Automatic dispatch" : "Reviewed by a person",
            href: link("purchase-orders", row.no), action: "Open order" }));
        }, { value: (rows) => rows[0]?.share != null ? `${rows[0].share}%` : "No orders", bad: () => false }),
    ]);
    return { tiles: [approvals, spend, savings, automatic] };
  };

  async function purchaseFigures(ctx, director = false) {
    const date = ctx.today;
    const [month, quarter, year] = ReportsView.savingsPeriods(date);
    const reports = Auth.can("reports.view");
    const readFigures = (start) => read(ctx, "/api/workspace/purchasing-figures?" + new URLSearchParams({
      start, end: date, ...(ctx.plant ? { location: ctx.plant } : {}),
    }));
    const spendRange = director ? quarter : month;
    const range = (start) => new URLSearchParams({ start, end: date });
    const spend = range(spendRange.start);
    const savings = range(year.start);
    const quarterDates = range(quarter.start);
    const historyStart = new Date(date.slice(0, 7) + "-01T00:00:00Z");
    historyStart.setUTCMonth(historyStart.getUTCMonth() - 5);
    const [placed, saved, cycle, metrics, history, annual] = await Promise.all([
      readFigures(spendRange.start),
      reports ? read(ctx, "/api/reports/savings?" + savings) : {},
      director && reports ? read(ctx, "/api/reports/cycle-times?" + quarterDates) : {},
      director && !ctx.plant && !ctx.locations.length ? read(ctx, "/api/kpis") : {},
      director ? {} : readFigures(historyStart.toISOString().slice(0, 10)),
      readFigures(year.start),
    ]);
    const totalFor = (basis) => {
      const rows = saved.data?.rows.filter((row) => row.basis === basis);
      return rows?.length ? DashKit.inr(ReportsView.spendTotal(rows), false) : null;
    };
    const titles = ["Realised Savings", "Negotiated vs. First Quote"];
    const measures = titles.map((title) => ({ label: title, value: totalFor(title) })).filter(({ value }) => value != null);
    if (!reports && annual.data?.realised.month.length) measures.push({ label: "Realised savings",
      value: DashKit.inr(ReportsView.spendTotal(annual.data.realised.month), false) });
    if (annual.data?.contract_pct != null) measures.push({ label: "Bought on contract", value: annual.data.contract_pct + "%" });
    const spendTotal = placed.data?.spend == null ? null : UI.wholeMoney(placed.data.spend);
    const spendHref = linkTo("report-spend", { start: spendRange.start, end: date });
    const savingsHref = linkTo("report-savings", { start: year.start, end: date });
    const orderCycle = cycle.data?.rows.find((row) => row.stage === "Need to PO");
    const orderTime = orderCycle?.completed > 0 ? orderCycle.median_days : null;
    const orderRate = placed.data?.orders > 0 ? placed.data.touchless_pct : null;
    const requestRate = metrics.data?.touchless?.requests > 0 ? metrics.data.touchless.pct : null;
    return {
      tiles: [
        { label: "Spend this quarter", value: spendTotal, sub: "Before GST", href: spendHref, tone: "blue" },
        { label: "Realised savings this year", value: totalFor("Realised Savings"),
          sub: "Financial year to date", href: savingsHref, tone: "teal" },
        { label: "Hands-off orders", value: orderRate == null ? null : orderRate + "%",
          sub: placed.data?.orders ? `${placed.data.touchless} of ${plural(placed.data.orders, "order")}` : "", tone: "violet" },
        { label: "Touchless requests", value: requestRate == null ? null : requestRate + "%",
          sub: "Requests that reached an order", href: "#/procurement-overview", tone: "violet" },
        { label: "Need to purchase order", value: orderTime, sub: "Median working days",
          href: linkTo("report-cycle-times", { start: quarter.start, end: date }), tone: "amber" },
      ].map((tile) => ({ ...tile, empty: tile.value == null, value: tile.value ?? "No data yet" })),
      sections: [
        DashKit.section({ title: "Spend this month", context: spendTotal || "", controls: reports ? link(spendHref, "Spend report", "dash-text-link") : "",
          body: Charts.bar({ title: "Issued spend by month before GST", format: (value) => UI.wholeMoney(value),
            points: (history.data?.monthly_spend || []).map((row) => ({ label: UI.month(row.month), value: row.amount })) }) }),
        DashKit.section({ title: "Savings this financial year",
          controls: reports ? link(savingsHref, "Savings report", "dash-text-link") : "",
          body: measures.length ? UI.statStrip(measures) : UI.recordEmpty("No data yet") }),
      ].filter(Boolean).join(""),
    };
  }

  function buyerDrill(ctx, lists, work, active) {
    const { queue, filter } = ctx.params;
    const list = queue === "work" ? work[active] : Object.hasOwn(lists, queue) ? lists[queue] : null;
    const rows = (list?.rows || []).filter((row) => !list.filter || !filter || list.filter(row, filter));
    const title = queue === "work" ? "Needs you now" : labels[queue] || "Work list";
    const context = queue === "work" ? workFilters.find(([key]) => key === active)?.[1] : filter;
    return DashKit.section({ title, context, controls: link(drill(ctx, "", { work: active }), "Back to dashboard", "dash-text-link") + dashboardFilters(ctx),
      body: DashKit.workList({ rows: rows.map((row) => buyerRow(ctx, row)), error: list?.error, showReason: queue === "work" }) });
  }

  function bindDashboardFilters(host, ctx, grid, update, place) {
    const form = host.querySelector("[data-dashboard-filters]");
    if (!form) return;
    UI.bindFilters(form, {
      panel: grid,
      onChange: (fields, refresh) => {
        if (fields.workView && fields.workView !== ctx.role) {
          WorkViews.select(fields.workView);
          ctx.openRoute("dashboard", { period: fields.period });
          return;
        }
        const next = { period: fields.period, plant: fields.plant ?? ctx.plant };
        Router.rememberFilters(next);
        return update(host, { ...ctx, ...next, period: Number(next.period), params: { ...Router.context.params, ...next },
          read: readOnce(ctx.api) }, place, refresh);
      },
    });
  }

  async function renderBuyer(host, ctx, place, refresh) {
    const { params } = ctx;
    const slot = (key) => `<div data-buy-cell="${key}">${UI.skeletonRows(2)}</div>`;
    host.classList.add("dash-kit", "suite-buyer");
    if (!refresh) host.innerHTML = buyerHeader(ctx) + `<div class="suite-buyer-grid" data-buy-grid>${params.queue ? slot("drill") :
      `${slot("kpi")}<div class="suite-buyer-columns">${slot("work")}<div class="suite-buyer-side"><div data-dashboard-recommendations></div><div data-buyer-autopilot></div></div></div>
        <div class="suite-buyer-financials" data-buyer-figures></div>
        ${DashKit.related(`<div class="suite-buyer-related">${slot("requisitions")}${slot("reasons")}${slot("risk")}</div>`)}`}</div>`;
    if (!refresh) {
      ctx.mountInsights?.();
      host.querySelector("#newPeriodRfq")?.addEventListener("click", () => void RfqsView.periodForm());
    }
    const grid = host.querySelector("[data-buy-grid]");
    const token = grid.dashboardRun = {};
    const current = () => grid.isConnected && grid.dashboardRun === token && refresh?.isCurrent() !== false;
    let active = workFilters.some(([key]) => key === params.work) ? params.work : "all";
    if (!params.queue && grid.autopilotPlant !== ctx.plant) {
      grid.autopilotPlant = ctx.plant;
      grid.autopilotSummary = null;
      grid.querySelector("[data-buyer-autopilot]")?.replaceChildren();
      AutopilotUI.mountDashboard(host, { role: ctx.role, plant: ctx.plant, api: ctx.api, onSummary: (data, report) => {
        grid.autopilotSummary = [data, report];
        const tile = grid.querySelector("[data-buyer-ap-kpi]");
        if (tile) tile.innerHTML = autopilotTile(data, report, ctx);
        queueMicrotask(() => compactAutopilot(host, data));
      } });
    }
    try {
      const model = await buyerModel(ctx);
      if (!current()) return;
      const latestWork = Router.context.params.work;
      if (workFilters.some(([key]) => key === latestWork)) active = latestWork;
      const work = buyerWork(ctx, model.lists);
      const cards = params.queue ? { drill: buyerDrill(ctx, model.lists, work, active) } :
        buyerCards(ctx, model, work, active, grid.autopilotSummary);
      grid.querySelectorAll("[data-buy-cell]").forEach((cell) => { cell.innerHTML = cards[cell.dataset.buyCell]; });
      bindDashboardFilters(host, ctx, grid, renderBuyer, place);
      if (!params.queue) {
        void purchaseFigures(ctx).then((figures) => {
          const outlet = grid.querySelector("[data-buyer-figures]");
          if (current() && outlet) outlet.innerHTML = figures.sections || "";
        });
        const { requisitions, drafts } = model.lists;
        Nav.setCounts("purchasing-workbench", {
          requisitions: requisitions.error ? null : requisitions.rows.length,
          rfqs: drafts.error ? null : drafts.rows.length,
        });
      }
      UI.bindFilterChips(grid, (key) => {
        active = key;
        Router.rememberFilters({ work: key });
        grid.querySelector("[data-buyer-work]").innerHTML = buyerWorkMarkup(ctx, work, active);
      });
      host.onclick = (event) => {
        if (DashKit.preview(event, host)) return;
        const anchor = event.target.closest('a[href^="#/"]') || event.target.closest("[data-dash-row]")?.querySelector("a");
        if (!anchor || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        scrollPositions.set(place, window.scrollY);
        open(ctx, anchor.getAttribute("href"));
      };
      if (!refresh && scrollPositions.has(place)) window.scrollTo(0, scrollPositions.get(place));
    } catch (error) {
      if (refresh && current()) throw error;
      if (current()) grid.innerHTML = '<div class="dash-slot">' + (error?.status === 403
        ? UI.noAccess({ what: "this dashboard", error }) : loadError()) + "</div>";
    }
  }

  const approvalRoutes = { request_approval: "requisitions", order_approval: "purchase-orders", award: "rfqs" };
  const supplierKinds = new Set(["supplier.set_status", "supplier.set_bank", "supplier.approve_category", "supplier.check", "supplier.activate"]);
  const commercialKinds = new Set(["po.accept_variance", "po.supplier_price", "po.reduce_source", "invoice.release_block"]);
  function workingDecision(item, doc, reminder) {
    const request = item.kind === "request_approval";
    const order = item.kind === "order_approval";
    const pending = doc?.approval?.steps?.find((step) => step.status === "pending");
    const line = doc?.lines?.filter((line) => !["cancelled", "rejected", "closed"].includes(line.status))
      .sort((a, b) => dated(a.need_by, b.need_by))[0];
    return { id: item.identity, decisionId: item.identity, record: item.supplier_code || item.record, kind: item.kind_label, key: item.kind,
      href: item.link?.startsWith("#/") ? item.link : linkTo("decisions"),
      request, order, award: item.kind === "award", doc, version: doc?.version ?? doc?.award_decision?.round,
      selectable: DecisionsView.canBulk(item),
      canApprove: doc?.approval?.can_act === true || doc?.award_decision?.can_decide === true ||
        ["invoice_approve", "payment_run.approve"].includes(item.kind) && doc?.can_approve === true,
      plant: doc?.ship_to || doc?.delivery_location, amount: item.value, age: item.age_days,
      due: dayKey(reminder?.case?.due_at || item.due), overdue: Boolean(reminder?.case?.overdue), needBy: line?.need_by || doc?.need_by,
      item: item.title || line?.name || doc?.title || doc?.items?.join(", "), counterparty: item.supplier_name || doc?.supplier,
      basis: request ? "Estimated value" : item.kind === "payment_run.approve" ? "Net payable" :
        approvalRoutes[item.kind] || ["invoice_authorise", "invoice_approve"].includes(item.kind) ? "Including GST" : "",
      reason: pending?.why || doc?.hold_reason || doc?.award_decision?.reason || item.detail || item.what,
      owner: pending?.stand_in || pending?.name || doc?.award_decision?.delegate_name || doc?.award_decision?.approver_name || item.owner };
  }

  async function approvalQueue(ctx, personal) {
    const [queue, reminders] = await Promise.all([
      personal, read(ctx, "/api/exceptions?kind=approval&mine=true"),
    ]);
    const byReminder = new Map((reminders.data?.rows || []).map((row) => [row.ref, row]));
    const rows = queue.items.map((item) => workingDecision(item, item.doc, byReminder.get(item.record)));
    const today = queue.as_of || ctx.today;
    rows.sort((a, b) => Number(Boolean(b.overdue)) - Number(Boolean(a.overdue)) || (b.age ?? -1) - (a.age ?? -1) ||
      dated(a.needBy, b.needBy) || byId(a, b));
    return { today, rows, items: queue.items, reminderError: reminders.error, requestError: queue.detailErrors.get("request_approval") || queue.error,
      orderError: queue.detailErrors.get("order_approval") || queue.error, awardError: queue.detailErrors.get("award") || queue.error,
      decisionError: queue.error, error: queue.error, supplier: queue.items.filter((item) => supplierKinds.has(item.kind)) };
  }

  function approvalRow(ctx, row, options = {}) {
    const amount = row.amount != null || row.basis ? money(row.amount) : "";
    const context = ctx.role === "director" && /\brule\b/i.test(row.reason || "")
      ? DashKit.person(row.owner) ? "With " + DashKit.person(row.owner) : row.kind : row.reason;
    return buyerRow(ctx, { ...row, record: row.record + version(row.version), ageDays: row.age, due: row.due || row.needBy,
      dueLabel: !row.due && row.needBy ? "Need by" : "Due",
      item: row.item || row.kind, badge: row.overdue ? "Overdue" : "Waiting for you", tone: row.overdue ? "danger" : "warning",
      amount, amountTitle: row.basis, reason: row.reason, context, evidenceOnly: true,
      owner: row.owner || ctx.me?.display_name, action: row.canApprove ? "Approve" : "Review decision", ...options });
  }

  function pendingRow(ctx, row) {
    const actionHtml = row.canApprove && row.href?.startsWith("#/") ? `<div class="dash-row-actions btn-row">
      <a class="btn btn-sm btn-primary dash-row-action" href="${esc(row.href)}" aria-label="Approve ${esc(row.record)}">Approve</a>
      <a class="btn btn-sm" href="${esc(row.href)}" aria-label="Open ${esc(row.record)}">Open</a></div>` : "";
    if (ctx.role === "director") {
      const documentType = row.key === "payment_run.approve" ? "Payment run" : supplierKinds.has(row.key) ? "Supplier review" :
        commercialKinds.has(row.key) ? "Commercial review" : row.key?.startsWith("budget.") ? "Budget" : "";
      return { ...row, actionHtml, documentType, primary: row.canApprove };
    }
    const checkbox = `<input type="checkbox" data-dashboard-approval value="${esc(row.id)}"
      aria-label="Select ${esc(row.record)}"${row.selectable ? "" : ' disabled title="Review this decision individually"'}>`;
    const budgetReview = row.doc?.approval?.budget?.some((check) => ["over", "warn"].includes(check.status)) ||
      row.doc?.approval?.budget_outside?.length;
    const advice = budgetReview ? "Review budget before approving" : row.doc?.hold_reason ? "Review the hold" :
      row.needBy && row.needBy >= ctx.today ? "Review by " + DashKit.date(row.needBy) : "";
    return { ...row, actionHtml, checkbox, primary: row.canApprove, progress: advice ? `<div class="dashboard-recommendation-line">
      <i class="ti ti-sparkles" aria-hidden="true"></i> Recommended: ${esc(advice)}</div>` : "" };
  }

  function figure(ctx, key, value, queue, error, { filter, info } = {}) {
    const tone = { awaiting: "amber", overdue: "red", urgent: "blue", flagged: "red", supplier: "blue",
      value: "teal", delayed: "amber", gaps: "red" }[key];
    return { key, label: labels[key], value, info, tone: key === "overdue" && value === 0 ? "neutral" : tone, href: drill(ctx, queue, { filter }),
      status: error ? (value == null ? "Unable to load" : "Partial results") : "" };
  }

  function countFigure(ctx, key, rows, queue, error, options) {
    return figure(ctx, key, rows.length || (error ? null : 0), queue, error, options);
  }

  function decisionChart(ctx, rows, error) {
    const points = groups(ctx, rows, "inbox", (row) => [row.kind]);
    return DashKit.chart({ title: "Decisions by Type", secondary: true,
      axis: "Decisions", points, error, empty: "No decisions are waiting for you" });
  }

  function plantModel(ctx, model, queue) {
    const latest = shift(ctx.today, 7);
    const requests = queue.rows.filter((row) => row.request && (!row.plant || inScope(ctx, row.plant)))
      .sort((a, b) => dated(a.needBy, b.needBy) || byId(a, b));
    const urgent = (row) => row.needBy && row.needBy <= latest;
    model.tiles.push(countFigure(ctx, "overdue", queue.rows.filter((row) => row.overdue), "inbox", queue.reminderError || queue.decisionError,
      { filter: "overdue" }),
    countFigure(ctx, "urgent", requests.filter(urgent), "urgentList", queue.requestError,
      { filter: "urgent", info: "Includes overdue requests and requests due within 7 days." }));
    model.lists.urgentList = { rows: requests.map((row) => approvalRow(ctx, row, {
      due: row.needBy, badge: row.doc?.priority || "Request", reason: DashKit.person(row.doc?.requested_by) || row.reason, action: "Review request",
    })), error: queue.requestError,
      filter: (row, params) => !params.filter || (params.filter === "urgent" ? urgent(row) : dateBucket(row.needBy, ctx.today) === params.filter),
      filterLabel: (params) => params.filter === "urgent" ? "Due within 7 days or overdue" : params.filter };
    const tones = ["danger", "info", "success", "neutral"];
    model.charts.push(DashKit.chart({ title: labels.needBy, secondary: true,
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
      return approvalRow(ctx, row, { reasons, badge: reasons[0],
        tone: doc.hold_reason ? "danger" : reasons[0] === "PO approval" ? "info" : "warning",
        reason: doc.hold_reason || reasons.join(" · "), amount: money(doc.taxable), amountTitle: "Value before GST",
        owner: row.owner || doc.waiting_for, action: "Open review" });
    });
    const commercial = queue.rows.filter((row) => commercialKinds.has(row.key)).map((row) =>
      approvalRow(ctx, row, { reasons: [row.kind], action: "Open review" }));
    const reviews = [...flags, ...commercial];
    const supplier = queue.supplier.map((item) => buyerRow(ctx, { id: item.identity,
      record: item.record, href: item.link?.startsWith("#/") ? item.link : linkTo("decisions"), badge: item.kind_label, tone: "info",
      reason: item.what, owner: item.detail, ageDays: item.age_days, action: "Review supplier" }));
    const supplierDecisions = [...supplier];
    const reviewsOnboarding = Auth.can("supplier.activate", "supplier.verify_docs");
    for (const vendor of (reviewsOnboarding ? [] : vendors.data || []).filter((row) => ["draft", "prospect"].includes(row.status))) {
      const state = !vendor.identity_checked && vendor.status === "prospect" ? "Identity check pending" : "Onboarding review";
      supplier.push(buyerRow(ctx, { id: vendor.id, record: vendor.id, item: vendor.name, href: linkTo("vendors", { id: vendor.id }),
        badge: state, tone: vendor.open_flags ? "warning" : "info",
        reason: vendor.open_flags ? plural(vendor.open_flags, "open flag") : state, action: "Review supplier" }));
    }
    const error = queue.orderError || controls.find((result) => result.error)?.error;
    const supplierError = queue.decisionError || (!reviewsOnboarding && vendors.error);
    model.tiles.push(countFigure(ctx, "flagged", reviews, "flaggedList", error),
      countFigure(ctx, "supplier", supplier, "suppliers", supplierError));
    model.lists.flaggedList = { rows: reviews, error,
      filter: (row, params) => !params.filter || row.reasons.includes(params.filter) };
    model.lists.suppliers = { rows: supplier, error: supplierError };
    const other = new Set([...reviews, ...supplier].map((row) => row.id));
    const remaining = model.work.filter((row) => !other.has(row.id));
    model.work = [...reviews, ...supplierDecisions, ...remaining];
    model.workGroups.push(["commercial", "Commercial", reviews, error], ["suppliers", "Suppliers", supplier, supplierError],
      ["other", "Other decisions", remaining]);
    const orderFlags = flags.length ? flags : commercial;
    model.charts.push(DashKit.chart({ title: labels.flags, secondary: true,
      axis: flags.length ? "Pending orders" : "Commercial proposals", points: groups(ctx, orderFlags, "flaggedList", (row) => row.reasons), error }),
    decisionChart(ctx, queue.rows, queue.error));
    model.support.push("suppliers");
  }

  function directorModel(ctx, model, queue, coverage, tower) {
    const buying = queue.rows.filter((row) => row.order || row.award).map((row) =>
      approvalRow(ctx, row, { value: paise(row.amount),
        context: [UI.placeName(row.plant, row.doc?.ship_to_name || row.doc?.delivery_location_name) || "Unassigned", row.reason].filter(Boolean).join(" · ") }));
    const total = buying.reduce((sum, row) => row.value == null ? sum : (sum ?? 0n) + row.value, buying.length ? null : 0n);
    const byPlant = new Map();
    for (const row of buying) {
      const plant = row.plant || "Unassigned";
      const value = byPlant.get(plant) ?? null;
      byPlant.set(plant, row.value == null ? value : (value ?? 0n) + row.value);
    }
    const orderError = queue.orderError || queue.awardError;
    model.tiles.push(figure(ctx, "value", buying.length || !orderError ? DashKit.inr(total, false) : null,
      "plantValue", orderError, { info: "Includes GST." }));
    model.lists.plantValue = { rows: buying, filter: (row, params) => !params.filter || (row.plant || "Unassigned") === params.filter,
      error: orderError };
    const issues = coverage.rows.map((row) => buyerRow(ctx, { ...row, id: row.kind + ":" + row.ref, href: row.link,
      record: row.ref, item: UI.placeName(row.plant, row.location_name), ageDays: row.age_days, badge: row.status, reason: row.reason, evidenceOnly: true,
      tone: row.routing ? "danger" : row.delayed ? "warning" : "info", action: "Open approval" }));
    const issueFigure = (key, filter) => countFigure(ctx, key, issues.filter((row) => row[filter]), "issues", coverage.error, { filter });
    model.tiles.push(issueFigure("delayed", "delayed"), issueFigure("gaps", "routing"));
    model.lists.issues = { rows: issues, error: coverage.error,
      filter: (row, params) => !params.filter || row[params.filter] === true };
    model.charts.push(DashKit.chart({ title: labels.plantValue, secondary: true,
      axis: "Value including GST (₹)", error: orderError, points: [...byPlant].map(([plant, value]) => ({
        label: UI.placeName(plant), size: value == null ? null : Number(value) / 100, text: DashKit.inr(value, false), href: drill(ctx, "plantValue", { filter: plant }),
      })) }),
    DashKit.chart({ title: labels.pipeline, secondary: true,
      axis: "Open records", error: tower.error, points: (tower.data?.stages || []).map((stage) => ({
        label: stage.title, size: stage.count, href: linkTo("procurement-overview", { stage: stage.stage, plant: ctx.plant }),
      })) }));
    const pending = model.work;
    const flagged = issues.filter((row) => row.routing || row.delayed);
    const byRecord = new Map(flagged.map((row) => [row.href, row]));
    model.work = pending.map((row) => {
      const issue = byRecord.get(row.href);
      return issue ? { ...row, badge: issue.badge, tone: issue.tone, urgency: Math.min(row.urgency, issue.urgency) } : row;
    });
    model.workGroups.push(["inbox", "Your decisions", pending],
      ["delayed", "Reminders", flagged.filter((row) => row.delayed), coverage.error],
      ["routing", "Routing gaps", flagged.filter((row) => row.routing), coverage.error]);
    model.support.push("issues");
  }

  async function approverModel(ctx, showQueue) {
    const api = { getJSON: ctx.read };
    const personal = DashKit.approvals(api);
    const scopes = ctx.plant ? [ctx.plant] : ctx.locations.length ? ctx.locations : [""];
    const [queue, vendors, coverage, tower] = await Promise.all([
      approvalQueue(ctx, personal).then((queue) => { showQueue(queue); return queue; }),
      ctx.role === "purchase_manager" ? read(ctx, "/api/vendors") : {},
      ctx.role === "director" ? ProcurementOverviewView.coverageFor(api, scopes, personal) : null,
      ctx.role === "director" ? ProcurementOverviewView.towerFor(api, scopes) : null,
    ]);
    ctx.today = queue.today;
    const work = queue.rows.map((row) => approvalRow(ctx, row));
    const model = {
      tiles: [countFigure(ctx, "awaiting", queue.rows, "inbox", queue.error)],
      lists: { inbox: { rows: work, error: queue.error, empty: "No decisions are waiting for you",
        filter: (row, params) => !params.filter || (params.filter === "overdue" ? row.overdue : row.kind === params.filter) } },
      charts: [], support: [], work, workError: queue.error, workGroups: [],
    };
    if (ctx.role === "plant_head") plantModel(ctx, model, queue);
    if (ctx.role === "purchase_manager") await managerModel(ctx, model, queue, vendors);
    if (ctx.role === "director") directorModel(ctx, model, queue, coverage, tower);
    return model;
  }

  function approvalBudget(rows) {
    const bars = rows.flatMap((row) => (row.doc?.approval?.budget || [])
      .filter((check) => check.used_pct != null && Number.isFinite(Number(check.used_pct)))
      .map((check) => ({
        label: [check.gl_name || check.gl_code, check.level === "cost_centre" ? "" : check.location_name].filter(Boolean).join(" · "),
        value: new Intl.NumberFormat("en-IN", { maximumFractionDigits: 1 }).format(check.used_pct) + "%",
        fill: Math.max(0, Math.min(Number(check.used_pct), 100)), href: row.href,
        tone: check.status === "over" ? "danger" : check.status === "warn" ? "warning" : "success",
        title: `${row.record} · ${check.period || "Budget period"}`,
      })));
    return bars.length ? DashKit.section({ title: "Budget after pending requests",
      body: Dashboard.bars(bars, { limit: 3 }) }) : "";
  }

  async function budgetCard(ctx, pending) {
    if (!Auth.can("budget.view")) return approvalBudget(pending);
    const result = await read(ctx, "/api/budgets/variance");
    if (!result.data) return approvalBudget(pending);
    const scoped = Boolean(ctx.plant || ctx.locations.length);
    const rows = scoped ? result.data.locations.filter((row) => inScope(ctx, row.location)) : result.data.rows;
    const summary = new Map();
    for (const row of rows) {
      const name = scoped ? UI.placeName(row.location, row.location_name) : row.cost_centre_name || "Cost centre";
      const amounts = summary.get(name) || { budget: 0n, spent: 0n };
      amounts.budget += paise(row.budget) ?? 0n;
      amounts.spent += paise(row.spent) ?? 0n;
      summary.set(name, amounts);
    }
    const href = "#/budgets-period-close/budgets";
    const amount = ({ budget, spent }) => `${DashKit.inr(spent, false)} of ${DashKit.inr(budget, false)}`;
    const percent = ({ budget, spent }) => budget > 0n ? Number(spent * 100n / budget) : null;
    const bars = [...summary].map(([label, row]) => {
      const used = percent(row);
      const fill = Math.max(0, Math.min(used ?? 0, 100));
      return { label, href, fill, title: amount(row), value: used == null ? amount(row) : used + "%",
        tone: (used ?? 0) > 100 ? "danger" : fill >= 80 ? "warning" : "success" };
    });
    return DashKit.section({ title: "Budget spent this financial year",
      body: bars.length ? Dashboard.bars(bars, { limit: 3 }) : '<p class="dash-empty">No budgets in this view.</p>' });
  }

  async function recentDecisions(ctx) {
    const result = await read(ctx, "/api/decisions/mine?limit=50&offset=0");
    const start = shift(ctx.today, 1 - ctx.period);
    const items = result.data?.items || [];
    const weekStart = shift(ctx.today, -6);
    const inWeek = items.filter((item) => dayKey(item.decided_at) >= weekStart);
    return { count: result.data ? items.filter((item) => dayKey(item.decided_at) >= start).length : "—",
      partial: result.data?.next_offset != null && dayKey(items.at(-1)?.decided_at) >= start,
      week: result.data ? inWeek.length : "No data yet",
      partialWeek: result.data?.next_offset != null && dayKey(items.at(-1)?.decided_at) >= weekStart };
  }

  function approverHeader(ctx, role) {
    const overview = ctx.role === "purchase_manager" ? "" :
      link(linkTo("procurement-overview", { plant: ctx.plant }), "Procurement overview", "btn");
    const deputy = ctx.role !== "director" ? '<a class="btn" href="#/settings?tab=deputy">Set a deputy</a>' : "";
    const report = ctx.role === "director" && Auth.can("reports.view")
      ? `<a class="btn btn-primary" href="#/reports?start=${ctx.today.slice(0, 7)}-01&amp;end=${ctx.today}">Monthly report</a><a class="btn" href="#/report-spend">Spend report</a>` : "";
    const bulk = ctx.role === "director" ? "" :
      '<button type="button" class="btn" data-dashboard-bulk hidden disabled>Approve selected</button>';
    return `<header class="dash-header page-header"><div data-approver-heading>${Dashboard.heading(ctx.me, ctx.today, role.title, null, ctx.plant)}</div>
      ${UI.pageActions(report || bulk, [overview, deputy])}</header>`;
  }

  function sortedWork(rows) {
    return [...rows].sort((a, b) => (a.urgency ?? 3) - (b.urgency ?? 3) ||
      (b.waited ?? -1) - (a.waited ?? -1) || dated(a.due || a.needBy, b.due || b.needBy) || byId(a, b));
  }

  function approverWork(ctx, model, group, full) {
    return DashKit.workList({ rows: sortedWork(group[2]).map((row) => pendingRow(ctx, row)), error: group[3] || model.workError, preview: !full, showReason: true,
      viewAllHref: full ? "" : drill(ctx, "work", { work: group[0] }), empty: "No work in this queue." });
  }

  function approverList(ctx, key, list, full) {
    if (!list) return DashKit.section({ title: "Work list", body: DashKit.workList({ rows: [] }),
      controls: link(drill(ctx, ""), "Back to dashboard", "dash-text-link") });
    const rows = full && list.filter ? list.rows.filter((row) => list.filter(row, ctx.params)) : list.rows;
    const filter = { routing: "Routing gaps", delayed: "Reminders", overdue: "Overdue" };
    const context = full ? list.filterLabel?.(ctx.params) || filter[ctx.params.filter] || ctx.params.filter : "";
    return DashKit.section({ title: labels[key], context, secondary: !full,
      controls: full ? link(drill(ctx, ""), "Back to dashboard", "dash-text-link") + dashboardFilters(ctx) : "",
      body: DashKit.workList({ ...list, rows: full && key === "inbox" ? rows.map((row) => pendingRow(ctx, row)) : rows,
        limit: full ? rows.length : 5, viewAllHref: full ? "" : drill(ctx, key) }) });
  }

  async function directorRisks(ctx, issues) {
    const scoped = ctx.plant || ctx.locations.length;
    const { data, error } = scoped ? {} : await read(ctx, "/api/exceptions");
    const priority = new Set(["invoice", "late_supply", "order", "payment_failed", "po_late", "need_at_risk"]);
    const rows = scoped ? issues.rows.filter((row) => row.routing || row.delayed) :
      (data?.rows || []).filter((row) => row.case?.overdue || priority.has(row.kind))
        .map((row) => ({ record: row.ref, item: row.kind_title, reason: row.reason, owner: row.owner,
          due: dayKey(row.case?.due_at), overdue: row.case?.overdue, today: data.as_of || ctx.today,
          time: plural(row.age_days, "working day"), href: row.link, action: "Open case", linkOnly: true }));
    const work = DashKit.workList({ rows, error: error || (scoped && issues.error), preview: true, limit: 3,
      empty: "No high-priority or overdue exceptions." });
    return DashKit.section({ title: "Risks", secondary: true, body: work + `<div class="dash-card-links">
      ${link("#/approvals/exceptions?mine=false", "Open exceptions", "dash-text-link")}</div>` });
  }

  function compactAutopilot(host, summary) {
    const panel = host.querySelector("[data-buyer-autopilot]");
    const lists = panel?.querySelector(".ap-dashboard-lists");
    if (!lists || lists.parentElement.matches(".director-autopilot-activity")) return;
    if (summary?.done.items.length) {
      lists.insertAdjacentHTML("beforebegin", UI.timeline(summary.done.items.slice(0, 3).map((row) => ({
        title: UI.ruleWords(row.action.replaceAll(".", " ")),
        detail: [row.subject?.number || row.subject?.ref, DashKit.dateTime(row.at)].filter(Boolean).join(" · "), date: row.at,
      }))));
    }
    const details = document.createElement("details");
    details.className = "director-autopilot-activity dash-disclosure";
    details.dataset.dashSecondary = "autopilot-activity";
    details.innerHTML = '<summary>Autopilot activity<i class="ti ti-chevron-down" aria-hidden="true"></i></summary>';
    lists.before(details);
    details.append(lists);
  }

  async function renderApprover(host, ctx, place, refresh) {
    const { params } = ctx;
    const slot = (key, span, body) => `<div class="dash-slot" data-dash-span="${span}" data-buy-cell="${key}" style="--dash-span:${span}">${body}</div>`;
    host.classList.add("dash-kit");
    const skeleton = () => slot("loading", 3, UI.loadingState(1, "Loading decision count")) +
      slot("work", 12, DashKit.section({ title: "Needs you now", body: UI.loadingState(5, "Loading decision rows") }));
    if (!refresh) host.innerHTML = approverHeader(ctx, roles[ctx.role]) + '<div class="dash-grid" data-buy-grid>' +
      (params.queue ? slot("loading", 12, UI.loadingState(5, "Loading decision rows")) : skeleton()) + "</div>";
    const grid = host.querySelector("[data-buy-grid]");
    const token = grid.dashboardRun = {};
    const current = () => grid.isConnected && grid.dashboardRun === token && refresh?.isCurrent() !== false;
    let decisions = [];
    const bulk = host.querySelector("[data-dashboard-bulk]");
    const selected = () => [...grid.querySelectorAll("[data-dashboard-approval]:checked")].map((input) => input.value);
    const syncSelection = () => {
      if (!bulk) return;
      bulk.hidden = !grid.querySelector("[data-dashboard-approval]");
      const count = selected().length;
      bulk.disabled = !count;
      bulk.classList.toggle("btn-primary", Boolean(count));
    };
    const reload = () => renderApprover(host, { ...ctx, params: Router.context.params, read: readOnce(ctx.api) },
      place, { isCurrent: () => host.isConnected });
    grid.onchange = (event) => { if (event.target.matches("[data-dashboard-approval]")) syncSelection(); };
    if (bulk) bulk.onclick = () => DecisionsView.confirmBulk.call({
      items: decisions, canBulk: DecisionsView.canBulk, canReadHistory: DecisionsView.canReadHistory,
      historyHref: DecisionsView.historyHref, render: reload,
    }, bulk, selected(), grid, Router.turn);
    host.onclick = (event) => {
      if (DashKit.preview(event, host, { decisions, onDecision: (item) => {
        grid.querySelectorAll("[data-decision-id]").forEach((row) => {
          if (item && row.dataset.decisionId === item.identity) row.remove();
        });
        syncSelection();
        void reload().catch(() => {
          if (host.isConnected) UI.toast("Decision saved. Reload to refresh the dashboard.", "info");
        });
      } })) return;
      const anchor = event.target.closest('a[href^="#/"]');
      if (!anchor || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      scrollPositions.set(place, window.scrollY);
      open(ctx, anchor.getAttribute("href"));
    };
    if (!refresh) {
      grid.autopilotPlant = ctx.plant;
    }
    try {
      const history = (secondary) => DashKit.section({ title: labels.recent, secondary, body: "<div data-decided-dashboard></div>" });
      if (params.queue === "recent") {
        grid.innerHTML = slot("recent", 12, history(false));
        void DecisionsView.mountHistory(grid.querySelector("[data-decided-dashboard]"));
        return;
      }
      const model = await approverModel(ctx, (queue) => {
        decisions = queue.items;
        if (!current() || params.queue) return;
        const heading = host.querySelector("[data-approver-heading]");
        if (heading) heading.innerHTML = Dashboard.heading(ctx.me, queue.today, roles[ctx.role].title,
          queue.error && !queue.rows.length ? null : queue.rows.length, ctx.plant);
        if (refresh) return;
        const tile = countFigure(ctx, "awaiting", queue.rows, "inbox", queue.error);
        grid.innerHTML = slot("awaiting", 3, DashKit.figure(tile)) +
          slot("work", 12, DashKit.section({ title: "Needs you now", emphasis: true,
            body: DashKit.workList({ rows: queue.rows.map((row) => pendingRow(ctx, approvalRow(ctx, row))), preview: true, error: queue.error, showReason: true,
              viewAllHref: drill(ctx, "inbox"), empty: "No decisions are waiting for you" }) }));
      });
      if (!current()) return;
      const groups = [["all", "All", model.work], ...model.workGroups];
      let active = groups.find(([key]) => key === (Router.context.params.work || params.work)) || groups[0];
      const full = params.queue === "work";
      const controls = DashKit.filters({ label: "Filter work", items: groups.map(([key, label, rows]) =>
        ({ key, label, count: rows.length, active: key === active[0] })) });
      const queueTitle = ctx.role === "director" ? "Proposals and decisions" : "To approve";
      const work = () => DashKit.section({ title: full ? queueTitle : "Needs you now", info: full ? "" : queueTitle, emphasis: true,
        controls: (full ? link(drill(ctx, "", { work: active[0] }), "Back to dashboard", "dash-text-link") : controls) + dashboardFilters(ctx),
        body: `<div data-approver-work aria-live="polite">${approverWork(ctx, model, active, full)}</div>` });
      const autopilot = grid.querySelector(".ap-dashboard");
      const recommendations = grid.querySelector("[data-dashboard-recommendations]");
      const figures = (tiles) => DashKit.figures(tiles.map((tile) =>
        `<div data-buy-cell="${tile.key || "summary"}">${DashKit.figure(tile)}</div>`), "Approval queues");
      const periodLabel = periods[ctx.period] + (ctx.plant ? " · All places" : "");
      const recentTile = { key: "decided", label: "My decisions", value: "—",
        sub: periodLabel, tone: "teal", href: DecisionsView.historyHref };
      const canHistory = DecisionsView.canReadHistory();
      const baseTiles = ctx.role !== "director" && canHistory ? [
        model.tiles[0], ...(ctx.role === "plant_head" ? [{ ...recentTile, key: "week", label: "Decided this week", sub: "Last 7 days · All places" }] : []),
        recentTile, ...model.tiles.slice(1),
      ] : model.tiles;
      grid.innerHTML = params.queue ? slot("drill", 12, full ? work() : approverList(ctx, params.queue, model.lists[params.queue], true)) :
        slot("figures", 12, `<div data-director-figures>${figures(baseTiles)}</div>`) +
        slot("work", 12, `<div class="suite-buyer-columns"><div>${work()}</div><div class="suite-buyer-side" data-approver-side>
          ${ctx.role === "director" ? "<div data-buyer-autopilot></div><div data-director-risks></div>" : ""}
          <div data-approver-budget></div><div data-dashboard-recommendations></div>${canHistory ? history(true) : ""}</div></div>`) +
        DashKit.related(model.charts.map((chart, index) => slot("chart-" + index, 6, chart)).join("") +
        model.support.map((key) => slot(key, 12, approverList(ctx, key, model.lists[key], false))).join(""));
      bindDashboardFilters(host, ctx, grid, renderApprover, place);
      syncSelection();
      const historyHost = grid.querySelector("[data-decided-dashboard]");
      if (recommendations) grid.querySelector("[data-dashboard-recommendations]")?.replaceWith(recommendations);
      ctx.mountInsights?.();
      if (historyHost) void DecisionsView.mountHistory(historyHost, { compact: true });
      if (!params.queue) {
        void budgetCard(ctx, model.lists.inbox.rows).then((card) => {
          const outlet = grid.querySelector("[data-approver-budget]");
          if (current() && outlet) outlet.innerHTML = card;
        });
        if (ctx.role === "director") {
          void purchaseFigures(ctx, true).then(({ tiles }) => {
            const outlet = grid.querySelector("[data-director-figures]");
            if (current() && outlet && tiles?.length) outlet.innerHTML = figures([...tiles, ...baseTiles]);
          });
          void directorRisks(ctx, model.lists.issues).then((card) => {
            const outlet = grid.querySelector("[data-director-risks]");
            if (current() && outlet) outlet.innerHTML = card;
          });
        } else if (canHistory) void recentDecisions(ctx).then(({ count, partial, week, partialWeek }) => {
          const outlet = grid.querySelector('[data-buy-cell="decided"]');
          const weekOutlet = grid.querySelector('[data-buy-cell="week"]');
          if (current() && weekOutlet) weekOutlet.innerHTML = DashKit.figure({
            ...baseTiles.find((tile) => tile.key === "week"), value: week, status: partialWeek ? "At least this many" : "",
          });
          if (current() && outlet) outlet.innerHTML = DashKit.figure({ ...recentTile, value: count,
            status: partial ? "At least this many in the period" : "" });
        });
      }
      if ((refresh || ctx.role === "director") && !params.queue) {
        if (autopilot && grid.autopilotPlant === ctx.plant) grid.querySelector("[data-buyer-autopilot], [data-approver-side]")?.append(autopilot);
        else AutopilotUI.mountDashboard(host, { role: ctx.role, plant: ctx.plant,
          onSummary: ctx.role === "director" ? () => queueMicrotask(() => compactAutopilot(host)) : undefined });
        grid.autopilotPlant = ctx.plant;
      }
      UI.bindFilterChips(grid, (key) => {
        active = groups.find(([name]) => name === key) || groups[0];
        Router.rememberFilters({ work: key });
        grid.querySelector("[data-approver-work]").innerHTML = approverWork(ctx, model, active, false);
        syncSelection();
      });
      if (!refresh && scrollPositions.has(place)) window.scrollTo(0, scrollPositions.get(place));
    } catch (error) {
      if (refresh && current()) throw error;
      if (current()) grid.innerHTML = slot("error", 12, error?.status === 403
        ? UI.noAccess({ what: "this dashboard", error }) : loadError());
    }
  }

  function readOnce(api) {
    const requests = new Map();
    return (url) => {
      if (!requests.has(url)) requests.set(url, UI.readWithin(api.getJSON(url)));
      return requests.get(url);
    };
  }

  async function render(host, context) {
    const params = typeof Router !== "undefined" ? Router.context?.params || {} : {};
    const period = Object.hasOwn(periods, params.period) ? Number(params.period) : 7;
    const ctx = { ...context, params, period, read: readOnce(context.api), today: businessToday() };
    Object.assign(ctx, activeLocations(ctx));
    const role = roles[ctx.role];
    const place = [ctx.me?.tenant, ctx.me?.user_id, ctx.role, ctx.plant, ctx.period, params.queue || "", params.filter || "", params.plants || ""].join("|");
    if (typeof DashKit === "undefined" && document.readyState === "loading") {
      await new Promise((resolve) => document.addEventListener("DOMContentLoaded", resolve, { once: true }));
      if (!host.isConnected) return;
    }
    if (ctx.role === "buyer") return renderBuyer(host, ctx, place + "|" + (params.work || ""));
    return renderApprover(host, ctx, place);
  }

  for (const [role, spec] of Object.entries(roles)) RoleDashboards.register(role, { title: spec.title, render });
})();
