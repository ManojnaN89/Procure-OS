/** The buyer's queues and the three approval work views. */
(() => {
  const esc = escapeHtml;
  const titles = { buyer: "Purchasing Dashboard", plant_head: "Approvals Dashboard",
    purchase_manager: "Approvals Dashboard", director: "Director Dashboard" };
  const buyingKinds = new Set(["order", "consolidated_source", "demand", "late_supply", "rfq_no_response",
    "quote_sender_check", "quote_expired", "path_case", "po_ack_overdue", "supplier_ack_confirm",
    "supplier_sender_check", "po_late"]);
  const openOrders = new Set(["draft", "pending", "approved", "sent", "acknowledged", "part_received"]);
  const doneActions = {
    "request.approve": ["requisitions", "Approved"], "request.reject": ["requisitions", "Rejected"],
    "request.return": ["requisitions", "Returned"], "po.approve": ["purchase-orders", "Approved"],
    "po.reject": ["purchase-orders", "Rejected"], "award.approve": ["rfqs", "Approved"], "award.reject": ["rfqs", "Rejected"],
  };

  function href(route, params = {}) {
    const { id, ...filters } = params;
    const query = new URLSearchParams(filters);
    return `#/${route}${id ? `/${encodeURIComponent(id)}` : ""}${query.size ? `?${query}` : ""}`;
  }

  function link(target, label, className = "doc-no") {
    if (!/^#\/[\w-]+(?:\/[^?#]+)?(?:\?[^#]*)?$/.test(target || "")) return esc(label);
    return `<a class="${className}" href="${esc(target)}">${esc(label)}</a>`;
  }

  function wire(host, ctx) {
    host.addEventListener("click", (event) => {
      const anchor = event.target.closest('a[href^="#/"]');
      if (!anchor || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      const [path, query] = anchor.getAttribute("href").slice(2).split("?");
      const [route, id] = path.split("/");
      const params = Object.fromEntries(new URLSearchParams(query));
      if (id) params.id = decodeURIComponent(id);
      event.preventDefault();
      ctx.openRoute(route, params);
    });
  }

  function table(columns, rows, empty) {
    if (!rows.length) return UI.emptyState({ title: empty, compact: true });
    return `<div class="table-wrap"><table class="data-table"><thead><tr>${columns.map((label) => `<th scope="col">${label}</th>`).join("")}</tr></thead>
    <tbody>${rows.map((cells) => `<tr>${cells.map((cell) => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }

  function missing(text) {
    return UI.emptyState({ title: "Not available yet", text, compact: true });
  }

  function failure(title, error) {
    return error?.status === 403 ? UI.noAccess({ what: title.toLowerCase(), error })
      : UI.errorState({ title: `Unable to load ${title.toLowerCase()}`, text: "Reload the dashboard to try again." });
  }

  function card(title, body, { target, count, sub } = {}) {
    const countLabel = count == null ? "View list" : `${count} · View list`;
    return UI.card({ title, sub, cls: "u-mb-3", body, actions: target ? link(target, countLabel, "btn btn-sm") : "" });
  }

  function day(value) { return esc(value ? formatDate(value) : "—"); }
  function age(value) { return esc(value == null ? "—" : plural(value, "working day")); }
  function money(value) { return esc(formatMoney(value)); }
  function scope(me) { return me?.scope_location || me?.plant_code || me?.location_code || ""; }
  function detail(api, route, id) { return api.getJSON(`/api/${route}/${encodeURIComponent(id)}`); }

  async function batches(rows, read) {
    const result = [];
    for (let index = 0; index < rows.length; index += 8) {
      result.push(...await Promise.all(rows.slice(index, index + 8).map(read)));
    }
    return result;
  }

  async function section(host, title, load) {
    try {
      const html = await load();
      if (!host.isConnected) return;
      host.innerHTML = html;
      UI.enhanceTables(host);
    } catch (error) {
      if (host.isConnected) host.innerHTML = card(title, failure(title, error));
    }
  }

  async function recent(ctx) {
    if (!ctx.me?.permissions?.includes("audit.view") || ctx.me.user_id == null) {
      return card("Recent Decisions", missing("A personal decision history is not available for this login."));
    }
    const rows = await ctx.api.getJSON(`/api/admin/audit?actor_id=${encodeURIComponent(ctx.me.user_id)}&limit=100`);
    const acted = rows.filter((row) => row.actor_type === "user" && Object.hasOwn(doneActions, row.action));
    return card("Recent Decisions", table(["Record", "Decision", "Date"], acted.slice(0, 6).map((row) => {
      const [route, outcome] = doneActions[row.action];
      return [link(href(route, { id: row.entity_id }), row.entity_id), outcome, esc(topbarWhen(row.at))];
    }), "No recent purchasing decisions"));
  }

  async function buyerStops(ctx) {
    const title = "Automated Purchasing Exceptions";
    if (typeof AutomatedReportView === "undefined") return card(title, missing("The purchasing log view is unavailable."));
    const entries = await AutomatedReportView.readLog(ctx.api);
    const to = businessToday();
    const from = businessDate(-29);
    const selected = AutomatedReportView.stops(entries.filter((row) => row.decision === "stop" &&
      row.business_date >= from && row.business_date <= to))
      .filter((row) => ctx.me?.user_id != null && String(row.assignee_id) === String(ctx.me.user_id) &&
        (!scope(ctx.me) || row.location_code === scope(ctx.me)));
    const target = href("automated-report", { tab: "stops", from, to, mine: "1", ...(scope(ctx.me) ? { plant: scope(ctx.me) } : {}) });
    const routes = { request: "requisitions", po: "purchase-orders", rfq: "rfqs" };
    return card(title, table(["Record", "Reason", "Last stopped", "Next action"], selected.slice(0, 6).map((row) => [
      link(routes[row.subject_type] ? href(routes[row.subject_type], { id: row.subject_ref }) : target, row.subject_ref),
      esc(tidyMoney(row.reason_text)), esc(topbarWhen(row.occurred_at)), esc(row.next_action?.label || "Review the case"),
    ]), "No purchasing stops were logged against your login in this period"), {
      count: selected.length, target, sub: "Stops assigned to you when logged · Last 30 days",
    });
  }

  function buyingExceptions(data) {
    return data.rows.filter((row) => buyingKinds.has(row.kind));
  }

  async function reasons(ctx, exceptions) {
    const rows = buyingExceptions(await exceptions);
    const groups = new Map();
    for (const row of rows) {
      const group = groups.get(row.kind) || { title: row.kind_title, count: 0, overdue: 0, cases: new Set() };
      const key = row.task_id || row.ref;
      if (group.cases.has(key)) continue;
      group.cases.add(key);
      group.count++;
      if (row.case?.overdue) group.overdue++;
      groups.set(row.kind, group);
    }
    const title = "Open exceptions by reason";
    const sorted = [...groups].sort(([, a], [, b]) => b.overdue - a.overdue || b.count - a.count || a.title.localeCompare(b.title));
    const most = Math.max(0, ...sorted.map(([, group]) => group.count));
    return card(title, table(["Reason", "Open", "Overdue"], sorted.map(([kind, group]) => {
      const target = href("exceptions", { kind, mine: "true" });
      return [link(target, group.title), `<a href="${esc(target)}">${UI.meter({ label: "Open cases", value: group.count,
        max: most, text: String(group.count) })}</a>`, link(target, group.overdue, "")];
    }), "No open buying exceptions you can act on"), { sub: "Buying cases you are eligible to act on" });
  }

  async function toSource(ctx) {
    const location = scope(ctx.me);
    const data = await ctx.api.getJSON(`/api/control-tower/sourcing${location ? `?${new URLSearchParams({ location })}` : ""}`);
    const rows = await batches(data.rows, async (row) => ({ ...row,
      request: await detail(ctx.api, "requisitions", row.id).catch(() => null) }));
    rows.sort((a, b) => (a.request?.need_by || "9999").localeCompare(b.request?.need_by || "9999") || b.age_days - a.age_days);
    return card("Requisitions to Source", table(["Requisition", "Item", "Plant", "Need by", "Estimated value"], rows.slice(0, 6).map((row) => [
      link(row.link, row.id), esc(row.request?.lines?.[0]?.name || row.request?.title || "—"), esc(row.location || "—"),
      day(row.request?.need_by), money(row.value),
    ]), "No approved requisitions are waiting to be sourced"), { count: rows.length, target: href("requisitions", { tab: "approved" }) });
  }

  async function quotes(ctx, workspace) {
    const [rows, work] = await Promise.all([ctx.api.getJSON("/api/rfqs"), workspace]);
    const drafts = work?.sections.find((group) => group.key === "drafts");
    const draftRefs = new Set((drafts?.rows || []).map((row) => row.link.split("/").at(-1)));
    const pending = rows.filter((row) => draftRefs.has(row.id) || row.waiting_to_send || row.status === "sent" && row.quote_count > 0);
    pending.sort((a, b) => a.due_date.localeCompare(b.due_date) || a.id.localeCompare(b.id));
    const location = scope(ctx.me);
    const detailed = await batches(location ? pending : pending.slice(0, 6), async (row) => ({ ...row,
      details: await detail(ctx.api, "rfqs", row.id).catch(() => null) }));
    const scoped = location ? detailed.filter((row) => row.details?.delivery_location === location) : detailed;
    const incomplete = !work || rows.length === 500 || drafts?.count > drafts?.rows.length || !!location && detailed.some((row) => !row.details);
    return card("Quotations to Review", table(["Quotation request", "Supplier / action", "Cutoff"], scoped.slice(0, 6).map((row) => {
      const draft = row.details?.drafts?.find((entry) => ["pending", "needs_person"].includes(entry.status));
      const supplier = draft?.supplier_name || draft?.supplier_code;
      const draftText = [supplier, draft?.problems?.[0] || "Check supplier reply"].filter(Boolean).join(" · ");
      const next = draft ? draftText : row.waiting_to_send ? "Confirm before sending" : "Compare supplier replies";
      return [link(href("rfqs", { id: row.id }), row.id), esc(tidyMoney(next)), day(row.due_date)];
    }), incomplete ? "No quotations found in the available records" : "No quotations need review"), {
      count: location ? scoped.length : pending.length, target: href("rfqs"),
      sub: incomplete ? "Limited to the available quotation register and draft preview" : "Earliest cutoff first",
    });
  }

  async function orders(ctx, exceptions) {
    const [rows, stuck] = await Promise.all([ctx.api.getJSON("/api/purchase-orders"), exceptions.catch(() => null)]);
    const location = scope(ctx.me);
    const open = rows.filter((row) => openOrders.has(row.status) && (!location || row.ship_to === location));
    const follow = new Map((stuck?.rows || []).filter((row) => buyingKinds.has(row.kind) && row.link.startsWith("#/purchase-orders/")).map((row) => [row.ref, row]));
    const priority = (row) => follow.has(row.id) ? 0 : row.status === "sent" ? 1 : 2;
    open.sort((a, b) => priority(a) - priority(b) || a.created_at.localeCompare(b.created_at));
    const preview = await batches(open.slice(0, 6), async (row) => {
      const order = await detail(ctx.api, "purchase-orders", row.id).catch(() => null);
      const due = order?.lines?.filter((line) => ["open", "part_received"].includes(line.status) && line.due).map((line) => line.due).sort()[0];
      return { ...row, due: row.status === "sent" ? order?.ack_due_on || due : due };
    });
    preview.sort((a, b) => priority(a) - priority(b) || (a.due || "9999").localeCompare(b.due || "9999"));
    return card("Open Purchase Orders", table(["Order", "Supplier", "Due", "Status", "Next action"], preview.map((row) => [
      link(href("purchase-orders", { id: row.id }), row.id), esc(row.supplier), day(row.due), statusBadge(row.status),
      esc(follow.get(row.id)?.next_step || ({ sent: "Follow up acknowledgement", approved: row.held ? "Review hold" : "Send order",
        draft: "Review draft", pending: "Await approval", acknowledged: "Follow delivery", part_received: "Follow remaining delivery" })[row.status]),
    ]), "No open purchase orders in the available register"), { count: open.length, target: href("purchase-orders"),
      sub: rows.length === 500 ? "Latest 500 register records" : "Orders needing follow-up appear first" });
  }

  function buyer(host, ctx) {
    const workspace = ctx.api.getJSON("/api/workspace").catch(() => null);
    const exceptions = ctx.api.getJSON("/api/exceptions?mine=true");
    const blocks = [["Automated Purchasing Exceptions", () => buyerStops(ctx)], ["Requisitions to Source", () => toSource(ctx)],
      ["Quotations to Review", () => quotes(ctx, workspace)], ["Open Purchase Orders", () => orders(ctx, exceptions)],
      ["Open exceptions by reason", () => reasons(ctx, exceptions)], ["Recent Decisions", () => recent(ctx)]];
    return dashboard(host, ctx, blocks, "Buyer", "Resolve purchasing exceptions and follow orders through delivery.");
  }

  async function routedDecisions(ctx) {
    const { items, as_of: asOf } = await ctx.api.getJSON("/api/decisions");
    const routed = items.filter((item) => ["request_approval", "order_approval", "award"].includes(item.kind));
    let unavailable = false;
    let ordersUnavailable = false;
    const rows = (await batches(routed, async (item) => {
      const request = item.kind === "request_approval";
      const order = item.kind === "order_approval";
      const path = request ? "requisitions" : order ? "purchase-orders" : "rfqs";
      const doc = await detail(ctx.api, path, item.record).catch(() => null);
      if (!doc) {
        unavailable = true;
        ordersUnavailable ||= order;
      }
      const canAct = request || order ? doc?.approval?.can_act : doc?.award_decision?.can_decide;
      const plant = doc?.ship_to || doc?.delivery_location;
      if (!canAct || (ctx.role === "plant_head" && scope(ctx.me) && plant !== scope(ctx.me))) return null;
      const buying = order ? await ctx.api.getJSON(`/api/purchase-orders/${encodeURIComponent(item.record)}/buying-decision`).catch(() => null) : null;
      const currentBuying = buying && String(buying.version) === String(doc.version) ? buying : null;
      const step = doc.approval?.steps?.find((entry) => entry.status === "pending");
      const due = request ? doc.need_by : order ? doc.lines?.map((line) => line.due).filter(Boolean).sort()[0] : null;
      const ai = currentBuying?.recommendation;
      const recommendation = Number.isInteger(ai?.id) ? await ctx.api.getJSON(`/api/ai/cards/${ai.id}`).catch(() => null) : null;
      const advice = recommendation && !["stale", "handed_over", "changed"].includes(recommendation.status) ? recommendation.advice : "";
      const evidence = advice || ai?.explanation;
      const flags = currentBuying?.comparison?.some((line) => line.qualifying_count < line.minimum) ? "Too few qualifying quotations" : "";
      return { ...item, doc, due, advice, evidence, plant, buying: currentBuying, request, order, escalated: !!step?.reminded_at,
        flag: doc.hold_reason || currentBuying?.override_reason || flags, basis: request ? "Estimated value" : "Including GST" };
    })).filter(Boolean);
    if (ctx.role === "director" && ctx.me?.permissions?.includes("payment.approve")) {
      const runs = await ctx.api.getJSON("/api/payment-runs").catch(() => null);
      if (!runs) unavailable = true;
      const approvals = await batches((runs || []).filter((run) => run.status === "proposed"), async (run) => {
        const doc = await detail(ctx.api, "payment-runs", run.id).catch(() => null);
        if (!doc) unavailable = true;
        return doc?.can_approve && String(doc.proposed_by) !== String(ctx.me.user_id) ? { record: run.id, kind_label: "Payment run", doc, value: doc.total,
          due: doc.run_date, basis: "Net payable", link: href("payments", { id: run.id }) } : null;
      });
      rows.push(...approvals.filter(Boolean));
    }
    const supplier = items.filter((item) => ["supplier.set_status", "supplier.approve_category"].includes(item.kind));
    const dueNow = (row) => Number(Boolean(row.escalated || row.due && row.due <= asOf));
    rows.sort((a, b) => dueNow(b) - dueNow(a) ||
      (b.age_days ?? -1) - (a.age_days ?? -1) || (a.since || "").localeCompare(b.since || "") ||
      (ctx.role === "purchase_manager" ? Number(!!b.flag) - Number(!!a.flag) : 0) ||
      (ctx.role === "plant_head" ? (a.due || "9999").localeCompare(b.due || "9999") : 0) ||
      (ctx.role === "director" ? compareValue(a, b) : 0));
    return { rows, supplier, asOf, unavailable, ordersUnavailable };
  }

  function compareValue(a, b) {
    if (typeof AutomatedReportView === "undefined") return 0;
    const left = AutomatedReportView.paise(a.doc.taxable ?? a.value) ?? 0n;
    const right = AutomatedReportView.paise(b.doc.taxable ?? b.value) ?? 0n;
    return left === right ? 0 : left > right ? -1 : 1;
  }

  function adviceLine(row) {
    if (!row.evidence) return '<span class="cell-muted">Advice not available yet</span>';
    const sentence = row.evidence.trim().split(/(?<=[.!?])\s+|\r?\n/, 1)[0];
    const summary = sentence.length > 160 ? `${sentence.slice(0, 157).trimEnd()}…` : sentence;
    return `${row.advice ? UI.pill("AI", "ai", { dot: false }) : ""} ${esc(tidyMoney(summary))}`;
  }

  async function inbox(decisions) {
    const { rows, asOf, unavailable } = await decisions;
    return card("Approval Inbox", table(["Decision", "Plant", "Amount", "Due", "Waiting", "Advice", ""], rows.slice(0, 8).map((row) => [
      `${esc(row.record)}<div class="cell-muted">${esc(row.kind_label)}${row.doc.version ? ` · v${esc(row.doc.version)}` : ""}</div>`,
      esc(row.plant || "—"), `${money(row.value)}<div class="cell-muted">${esc(row.basis)}</div>`, day(row.due), age(row.age_days),
      adviceLine(row),
      link(row.link, "Review", "btn btn-sm"),
    ]), unavailable ? "Current approval eligibility could not be verified" : "No buying approvals are waiting for you"), {
      target: href("decisions"), count: rows.length, sub: `Decisions awaiting you · ${day(asOf)}${unavailable ? " · Some records unavailable" : ""}`,
    });
  }

  async function urgent(decisions) {
    const { rows, asOf, unavailable } = await decisions;
    const urgentRows = rows.filter((row) => row.request && (row.due && row.due <= asOf || row.doc.priority === "urgent" || row.escalated));
    urgentRows.sort((a, b) => (a.due || "9999").localeCompare(b.due || "9999") || b.age_days - a.age_days);
    return card("Urgent plant requests", table(["Requisition", "Requester", "Item", "Need by", "Flag"], urgentRows.slice(0, 6).map((row) => [
      link(row.link, row.record), esc(row.doc.requested_by), esc(row.doc.lines?.[0]?.name || row.doc.title), day(row.due),
      UI.pill(row.due && row.due <= asOf ? "Due or overdue" : row.escalated ? "Approval reminded" : "Urgent request", "waiting"),
    ]), unavailable ? "Some requisitions could not be verified" : "No urgent plant requests are waiting for you"), {
      target: href("decisions"), count: urgentRows.length, sub: "Need-check flags are not available yet.",
    });
  }

  async function orderExceptions(decisions) {
    const { rows } = await decisions;
    const flagged = rows.filter((row) => row.order && row.flag);
    const incomplete = rows.some((row) => row.order && !row.buying);
    return card("Orders with buying exceptions", table(["Order", "Supplier", "Value before GST", "Buying exception"], flagged.slice(0, 6).map((row) => [
      link(row.link, row.record), esc(row.doc.supplier), money(row.doc.taxable), esc(tidyMoney(row.flag)),
    ]), incomplete ? "Some order buying evidence is unavailable" : "No buying exceptions on orders waiting for you"), {
      target: href("decisions"), count: flagged.length, sub: "Order holds, supplier choice overrides and quotation coverage",
    });
  }

  async function supplierDecisions(ctx, decisions) {
    const { supplier } = await decisions;
    const canActivate = ctx.me?.permissions?.includes("supplier.activate");
    let activations = [];
    let partial = false;
    if (canActivate) {
      const registers = await Promise.allSettled([ctx.api.getJSON("/api/vendors?status=draft"), ctx.api.getJSON("/api/vendors?status=prospect")]);
      partial = registers.some((result) => result.status === "rejected");
      const checked = registers.flatMap((result) => result.value || []).filter((row) => row.identity_checked);
      activations = (await batches(checked, async (row) => {
        const vendor = await detail(ctx.api, "vendors", row.id).catch(() => null);
        if (!vendor) partial = true;
        return vendor?.can_activate && vendor.identity_checked && vendor.documents?.ok ? vendor : null;
      })).filter(Boolean);
    }
    const rows = [...supplier.map((row) => [link(row.link, row.what), age(row.age_days)]),
      ...activations.map((row) => [link(href("vendors", { id: row.id }), `${row.name} · Ready for activation`), "—"])];
    return card("Supplier decisions awaiting you", table(["Decision", "Waiting"], rows.slice(0, 6),
      partial ? "Some supplier records could not load" : "No supplier decisions are available to you"), {
      target: href(activations.length ? "vendors" : "decisions"), count: rows.length,
      sub: partial ? "Some supplier records are unavailable" : "Eligible proposals and suppliers ready for activation",
    });
  }

  async function orderValue(decisions) {
    const { rows, ordersUnavailable } = await decisions;
    const orders = new Map(rows.filter((row) => row.order).map((row) => [JSON.stringify([row.record, row.doc.version]), row]));
    const amounts = typeof AutomatedReportView === "undefined" ? [null] : [...orders.values()].map((row) => AutomatedReportView.paise(row.doc.taxable));
    const complete = !ordersUnavailable && amounts.every((value) => value != null);
    const value = complete ? AutomatedReportView.money(amounts.reduce((sum, amount) => sum + amount, 0n)) : "—";
    return `<div class="card-grid u-mb-3">${UI.kpi({ label: "Order value awaiting your decision", value,
      sub: complete ? `${plural(orders.size, "order")} · Before GST` : "Complete eligible order value not available yet", href: href("decisions") })}</div>`;
  }

  async function delays(ctx) {
    const title = "Approval delays and routing gaps";
    const target = href("procurement-overview");
    if (typeof ProcurementOverviewView === "undefined") return card(title, missing("Approval coverage is unavailable."));
    const coverage = await ProcurementOverviewView.approvalCoverage(ctx.api);
    return card(title, table(["Record", "Plant", "Reason", "Owner", "Waiting"], coverage.rows.slice(0, 6).map((row) => [
      link(row.link, row.ref), esc(row.plant || "—"), esc(tidyMoney(row.reason)), esc(row.case?.assignee_name || row.owner), age(row.age_days),
    ]), coverage.partial ? "Some approval evidence is unavailable" : "No approval exceptions surfaced"), {
      target, count: coverage.rows.length, sub: "Full approval routing coverage is not available yet.",
    });
  }

  function approver(host, ctx) {
    const decisions = routedDecisions(ctx);
    const blocks = [["Approval Inbox", () => inbox(decisions)]];
    if (ctx.role === "plant_head") blocks.push(["Urgent plant requests", () => urgent(decisions)]);
    if (ctx.role === "purchase_manager") blocks.push(["Orders with buying exceptions", () => orderExceptions(decisions)],
      ["Supplier decisions awaiting you", () => supplierDecisions(ctx, decisions)]);
    if (ctx.role === "director") blocks.push(["Order value awaiting your decision", () => orderValue(decisions)],
      ["Approval delays and routing gaps", () => delays(ctx)]);
    blocks.push(["Recent Decisions", () => recent(ctx)]);
    const jobs = { plant_head: "Plant head", purchase_manager: "Purchase manager", director: "Director" };
    const overview = ctx.role !== "purchase_manager" ? link(href("procurement-overview"), "Procurement Overview", "btn btn-sm") : "";
    return dashboard(host, ctx, blocks, jobs[ctx.role], "Review decisions routed to you.", overview);
  }

  function dashboard(host, ctx, blocks, job, description, action = "") {
    const location = ctx.role === "director" ? "All plants" : scope(ctx.me);
    host.innerHTML = `<div class="page-header page-header-row"><div><h1>${titles[ctx.role]}</h1>
      <p>${esc(job)}${location ? ` · ${esc(location)}` : ""} · ${esc(description)}</p></div>${action ? `<div class="page-actions">${action}</div>` : ""}</div>
      ${blocks.map(([title]) => `<div data-buy-block>${card(title, UI.loadingState(2))}</div>`).join("")}`;
    wire(host, ctx);
    const targets = host.querySelectorAll("[data-buy-block]");
    return Promise.all(blocks.map(([title, load], index) => section(targets[index], title, load)));
  }

  for (const role of Object.keys(titles)) {
    RoleDashboards.register(role, { title: titles[role], render: role === "buyer" ? buyer : approver });
  }
})();
