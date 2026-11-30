/** The buyer's queues and the three approval work views. */
(() => {
  const esc = escapeHtml;
  const roles = {
    buyer: { title: "Purchasing Dashboard", job: "Buyer",
      grid: [["auto", 3], ["source", 3], ["quote", 3], ["follow", 3], ["attention", 8], ["reasons", 4],
        ["drafts", 6], ["orders", 6], ["requisitions", 7], ["risk", 5]],
      phone: ["attention", "drafts", "orders", "requisitions", "auto", "source", "quote", "follow", "reasons", "risk"] },
    plant_head: { title: "Approvals Dashboard", job: "Plant head",
      grid: [["awaiting", 4], ["overdue", 4], ["urgent", 4], ["inbox", 7], ["urgentList", 5], ["needBy", 7], ["recent", 5]],
      phone: ["inbox", "urgentList", "awaiting", "overdue", "urgent", "recent", "needBy"] },
    purchase_manager: { title: "Approvals Dashboard", job: "Purchase manager",
      grid: [["awaiting", 4], ["flagged", 4], ["supplier", 4], ["inbox", 8], ["flags", 4], ["flaggedList", 7], ["suppliers", 5], ["recent", 12]],
      phone: ["inbox", "flaggedList", "suppliers", "awaiting", "flagged", "supplier", "recent", "flags"] },
    director: { title: "Director Dashboard", job: "Director",
      grid: [["awaiting", 3], ["value", 3], ["delayed", 3], ["gaps", 3], ["inbox", 7], ["issues", 5], ["plantValue", 6], ["pipeline", 6], ["recent", 12]],
      phone: ["inbox", "issues", "awaiting", "value", "delayed", "gaps", "recent", "plantValue", "pipeline"] },
  };
  const periods = { 1: "Today", 7: "Last 7 days", 30: "Last 30 days" };
  const decisionActions = {
    "request.approve": ["requisitions", "Purchase requisition", "Approved"],
    "request.reject": ["requisitions", "Purchase requisition", "Rejected"],
    "request.return": ["requisitions", "Purchase requisition", "Returned"],
    "po.approve": ["purchase-orders", "Purchase order", "Approved"],
    "po.reject": ["purchase-orders", "Purchase order", "Rejected"],
    "award.approve": ["rfqs", "Quotation award", "Approved"],
    "award.reject": ["rfqs", "Quotation award", "Rejected"],
    "payment_run.step_approved": ["payments", "Payment run", "Approved"],
    "payment_run.reject": ["payments", "Payment run", "Rejected"],
  };
  const labels = {
    auto: "Automated purchasing exceptions", source: "Requisitions to source", quote: "Quote drafts to check", follow: "Orders needing follow-up",
    attention: "Purchases needing attention", reasons: "Open buying stops by reason", drafts: "Quote drafts to check", orders: "Orders needing follow-up",
    requisitions: "Requisitions to source", risk: "Orders at risk by delivery date", awaiting: "Decisions awaiting you", overdue: "Overdue decisions",
    urgent: "Urgent plant requests", inbox: "Approval Inbox", urgentList: "Urgent plant requests", needBy: "Plant requests by need-by date",
    recent: "Recent decisions", flagged: "Orders with buying exceptions", supplier: "Supplier decisions awaiting you",
    flags: "Pending orders by commercial flag", flaggedList: "Orders with buying exceptions", suppliers: "Supplier decisions awaiting you",
    value: "Order value awaiting your decision", delayed: "Delayed approval steps", gaps: "Approval routing gaps",
    issues: "Approval delays and routing gaps", plantValue: "PO value awaiting you by plant", pipeline: "Cross-plant pipeline",
  };
  const colours = { primary: "var(--color-primary)", warning: "var(--color-warning)", neutral: "var(--color-text-muted)" };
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

  function dayKey(value) {
    if (!value) return "";
    if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
    const time = new Date(value);
    return Number.isNaN(time.valueOf()) ? "" : new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(time);
  }

  function shift(day, offset) {
    const date = new Date(day + "T00:00:00Z");
    date.setUTCDate(date.getUTCDate() + offset);
    return date.toISOString().slice(0, 10);
  }

  function day(value) { return esc(value ? formatDate(value) : "—"); }
  function age(value) { return value == null ? "—" : esc(plural(value, "working day")); }
  function paise(value) { return AutomatedReportView.paise(value); }
  function money(value) { return esc(AutomatedReportView.money(paise(value))); }
  function readDoc(ctx, route, id) { return ctx.read("/api/" + route + "/" + encodeURIComponent(id)); }
  function version(value) { return value == null ? "" : " · v" + value; }
  function missing(text) { return UI.emptyState({ title: "Not available yet", text, compact: true }); }

  async function batches(rows, read) {
    const result = [];
    for (let start = 0; start < rows.length; start += 8) {
      result.push(...await Promise.allSettled(rows.slice(start, start + 8).map(read)));
    }
    return { rows: result.flatMap((item) => item.value == null ? [] : [item.value]),
      partial: result.some((item) => item.status === "rejected") };
  }

  function metric(ctx, key, value, queue, definition, filters = {}) {
    return UI.kpi({ label: labels[key], value: value ?? "Not available yet",
      sub: definition + " · Comparison unavailable",
      href: value == null ? "" : drill(ctx, queue, filters) });
  }

  function preview(columns, rows, action, options = {}) {
    return { columns, rows, action, ...options };
  }

  function listTable(list, rows) {
    if (!rows.length) return list.notice ? missing(list.notice) : UI.emptyState({ title: list.empty || "No matching records", compact: true });
    return '<div class="table-wrap"><table class="data-table"><thead><tr>' +
      list.columns.map((col) => '<th scope="col">' + esc(col) + '</th>').join("") + '<th scope="col">Action</th></tr></thead><tbody>' +
      rows.map((row) => '<tr data-buy-record>' + row.cells.map((value, index) => {
        const numeric = list.numeric?.includes(index);
        return '<td data-label="' + esc(list.columns[index]) + '"' + (numeric ? ' class="num" data-buy-number' : '') + '>' + value + '</td>';
      }).join("") + '<td>' + link(row.href, list.action, "btn btn-sm") + '</td></tr>').join("") + '</tbody></table></div>' +
      (list.notice ? '<p class="cell-muted u-mt-3">' + esc(list.notice) + '</p>' : "");
  }

  function listCard(ctx, key, list, full = false) {
    const rows = full ? list.rows.filter((row) => !list.filter || list.filter(row, ctx.params)) : list.rows.slice(0, list.limit || 5);
    return UI.card({ title: labels[key], sub: full && list.filterLabel ? esc(list.filterLabel(ctx.params)) : "",
      actions: list.rows.length || !list.notice || full
        ? link(full ? drill(ctx, "") : drill(ctx, key), full ? "Back to dashboard" : "View all", "btn btn-sm") : "",
      body: listTable(list, rows) });
  }

  function chartTable(series, label) {
    return '<details class="buy-chart-data"><summary>View data table</summary><div class="table-wrap"><table class="data-table">' +
      '<thead><tr><th scope="col">' + esc(label) + '</th><th scope="col" class="num">Value</th></tr></thead><tbody>' +
      series.map((point) => '<tr><th scope="row">' + esc(point.label) + '</th><td class="num">' +
        link(point.href, point.text) + '</td></tr>').join("") + '</tbody></table></div></details>';
  }

  function chartLink(point, svg) {
    return '<a href="' + esc(point.href) + '" tabindex="0" aria-label="' + esc(point.label + ", " + point.text) + '">' +
      '<title>' + esc(point.label + " · " + point.text) + '</title>' + svg + '</a>';
  }

  function chart(key, series, { label, unit, horizontal = false, note = "" }) {
    if (!series.length) return UI.card({ title: labels[key], body: UI.emptyState({ title: "No matching records", compact: true }) });
    const largest = Math.max(1, ...series.map((point) => point.size));
    const header = '<svg class="buy-chart" aria-label="' + esc(labels[key] + " · " + unit) + '" role="group"';
    let svg;
    if (horizontal) {
      svg = header + ' viewBox="0 0 420 ' + (series.length * 38 + 20) + '"><path d="M 4 0 V ' +
        series.length * 38 + '" class="buy-axis"/>' + series.map((point, index) => {
        const y = index * 38;
        const width = 412 * point.size / largest;
        const text = point.label.length > 28 ? point.label.slice(0, 26) + "…" : point.label;
        return '<text x="5" y="' + (y + 13) + '">' + esc(text) + '</text>' + chartLink(point,
          '<text x="416" y="' + (y + 13) + '" text-anchor="end" class="buy-chart-value">' + esc(point.text) + '</text>' +
          '<rect x="4" y="' + (y + 18) + '" width="' + width + '" height="11" fill="' + (point.colour || colours.primary) + '" rx="2"/>');
      }).join("") + '<text x="4" y="' + (series.length * 38 + 14) + '">0</text></svg>';
    } else {
      const slot = 480 / series.length;
      svg = header + ' viewBox="0 0 510 190"><path d="M 21 10 V 148 H 505" class="buy-axis"/>' +
        '<text x="4" y="147">0</text>' + series.map((point, index) => {
          const x = 23 + slot * (index + 0.5);
          const height = 116 * point.size / largest;
          return chartLink(point, '<rect x="' + (x - slot / 3) + '" y="' + (148 - height) + '" width="' + (slot * 2 / 3) +
            '" height="' + height + '" fill="' + (point.colour || colours.primary) + '" rx="2"/>' +
            '<text text-anchor="middle" x="' + x + '" y="' + (140 - height) + '" class="buy-chart-value">' + esc(point.text) + '</text>') +
            '<text text-anchor="middle" x="' + x + '" y="167">' + esc(point.short || point.label) + '</text>';
        }).join("") + '</svg>';
    }
    return UI.card({ title: labels[key], sub: esc(unit), body: svg + chartTable(series, label) +
      (note ? '<p class="cell-muted u-mt-3">' + esc(note) + '</p>' : "") });
  }

  function gapCard(key, reason, target) {
    return UI.card({ title: labels[key], body: missing(reason), actions: target ? link(target, "View all", "btn btn-sm") : "" });
  }

  function distinct(rows) {
    return [...new Map(rows.map((row) => [row.id, row])).values()];
  }

  async function quoteDrafts(ctx) {
    const work = await ctx.read("/api/workspace");
    const drafts = work.sections.find((section) => section.key === "drafts");
    const rows = drafts?.rows || [];
    const refs = [...new Set(rows.map((row) => row.link.split("/").at(-1)))];
    const found = await batches(refs, async (id) => {
      const rfq = await readDoc(ctx, "rfqs", id);
      if (!inScope(ctx, rfq.delivery_location)) return [];
      return (rfq.drafts || []).filter((draft) => ["pending", "needs_person"].includes(draft.status)).map((draft) => ({
        id: id + ":" + draft.id, due: rfq.due_date, href: linkTo("rfqs", { id, tab: "drafts" }),
        cells: [esc(id + version(rfq.version)), esc(draft.supplier_name || draft.supplier_code || "—"),
          esc(tidyMoney(draft.problems?.filter(Boolean).join(" · ") || "Supplier reply needs review")), day(rfq.due_date)],
      }));
    });
    const uncapped = !found.partial && (drafts ? drafts.count <= rows.length : work.roles?.includes("Buyer"));
    return { rows: distinct(found.rows.flat()).sort((a, b) => dated(a.due, b.due) || byId(a, b)), complete: uncapped };
  }

  async function buyerModel(ctx) {
    const drafts = ctx.me?.permissions?.includes("rfq.create")
      ? await quoteDrafts(ctx).catch(() => ({ rows: [], complete: false })) : { rows: [], complete: false };
    const stopGap = "Current automation tasks with a named buyer, primary reason and deadline are not available yet.";
    const sourceGap = "Approved lines with a current assigned sourcing action and positive unsourced quantity are not available yet.";
    const followGap = "Buyer assignment, current supplier reply and the earliest affected delivery schedule are not available together yet.";
    return {
      metrics: {
        auto: metric(ctx, "auto", null, "attention", "Open automation cases assigned to you"),
        source: metric(ctx, "source", null, "requisitions", "Assigned lines with an open sourcing action"),
        quote: metric(ctx, "quote", drafts.complete ? drafts.rows.length : null, "drafts", "Current supplier replies flagged for review"),
        follow: metric(ctx, "follow", null, "orders", "Open PO versions requiring buyer follow-up"),
      },
      lists: {
        attention: preview(["Case", "Item", "Stopped step", "Reason", "Waiting", "Owner and next step"], [], "Review exception", { notice: stopGap }),
        drafts: preview(["RFQ / revision", "Supplier", "Draft issue", "Cutoff"], drafts.rows, "Review quote draft",
          { notice: drafts.complete ? "" : "The available draft preview may omit supplier replies.", empty: "No quote drafts need review" }),
        orders: preview(["PO / version", "Supplier", "Delivery due", "Current reply", "Next action"], [], "Review order", { notice: followGap }),
        requisitions: preview(["Request / line", "Item", "Plant", "Remaining quantity", "Need by"], [], "Open sourcing", { notice: sourceGap }),
      },
      cards: {
        reasons: gapCard("reasons", stopGap),
        risk: gapCard("risk", followGap),
      },
    };
  }

  function commercialFlags(doc, buying) {
    return [
      ...(doc.hold_reason ? [{ key: "hold", label: "Order on hold", detail: doc.hold_reason }] : []),
      ...(buying?.comparison?.some((line) => line.qualifying_count < line.minimum)
        ? [{ key: "quotes", label: "Too few qualifying quotations" }] : []),
    ];
  }

  async function approvalQueue(ctx) {
    const [{ items, as_of: today }, followUps] = await Promise.all([
      ctx.read("/api/decisions"),
      ctx.read("/api/exceptions?kind=approval&mine=true").catch(() => null),
    ]);
    const reminders = new Map((followUps?.rows || []).map((row) => [row.ref, row.case]));
    const routes = { request_approval: "requisitions", order_approval: "purchase-orders", award: "rfqs" };
    const routed = items.filter((item) => Object.hasOwn(routes, item.kind));
    const found = await batches(routed, async (item) => {
      const request = item.kind === "request_approval";
      const order = item.kind === "order_approval";
      const route = routes[item.kind];
      const doc = await readDoc(ctx, route, item.record);
      const canAct = request || order ? doc.approval?.can_act : doc.award_decision?.can_decide;
      const plant = doc.ship_to || doc.delivery_location || "";
      if (!canAct || !inScope(ctx, plant)) return null;
      const pending = doc.approval?.steps?.find((step) => step.status === "pending");
      const reminder = request && pending?.reminded_at ? reminders.get(item.record) : null;
      const openLines = (doc.lines || []).filter((line) => !["cancelled", "rejected", "closed"].includes(line.status));
      const firstLine = [...openLines].sort((a, b) => dated(a.need_by, b.need_by) || (a.line_no || 0) - (b.line_no || 0))[0];
      const buying = order ? await ctx.read("/api/purchase-orders/" + encodeURIComponent(item.record) + "/buying-decision").catch(() => null) : null;
      const current = buying && String(buying.version) === String(doc.version) ? buying : null;
      const rec = current?.recommendation;
      const card = Number.isInteger(rec?.id) ? await ctx.read("/api/ai/cards/" + rec.id).catch(() => null) : null;
      const advice = card && !["stale", "handed_over", "changed"].includes(card.status) ? card.advice : "";
      const revision = doc.version ?? doc.award_decision?.round;
      return { id: item.kind + ":" + item.record + ":" + (pending?.step ?? ""), record: item.record, kind: item.kind_label,
        href: linkTo(route, { id: item.record }), version: revision, plant, request, order, doc, needBy: firstLine?.need_by || "",
        item: firstLine?.name || doc.title, due: dayKey(pending?.due_at || item.due_at || reminder?.due_at), age: item.age_days,
        escalated: Boolean(pending?.escalated || item.escalated || reminder?.level > 0), advice, evidence: advice || rec?.explanation || "",
        flags: order ? commercialFlags(doc, current) : [], controls: !order || Boolean(current),
        amount: item.value, basis: request ? "Estimated value" : "Including GST" };
    });
    const supplierKinds = new Set(["supplier.set_status", "supplier.approve_category"]);
    const kinds = new Set([...Object.keys(routes), "store_check", "service_confirmation"]);
    let payments = { rows: [], partial: false };
    if (ctx.role === "director" && !ctx.locations.length && ctx.me?.permissions?.includes("payment.approve")) {
      try {
        const runs = await ctx.read("/api/payment-runs");
        payments = await batches(runs.filter((run) => run.status === "proposed"), async (run) => {
          const doc = await readDoc(ctx, "payment-runs", run.id);
          if (!doc.can_approve || String(doc.proposed_by) === String(ctx.me.user_id)) return null;
          const step = doc.steps?.find((item) => !item.approved_at);
          return { id: "payment:" + run.id + ":" + (step?.step ?? ""), record: run.id, kind: "Payment run",
            href: linkTo("payments", { id: run.id }), amount: doc.total, basis: "Net payable",
            due: dayKey(step?.due_at), age: step?.age_days, advice: "", evidence: "", flags: [] };
        });
        kinds.add("payment_run.approve");
      } catch { payments.partial = true; }
    }
    const unsupported = items.some((item) => !kinds.has(item.kind));
    return { today, rows: distinct([...found.rows, ...payments.rows]), partial: found.partial || payments.partial, ordersPartial: found.partial, unsupported,
      supplier: items.filter((item) => supplierKinds.has(item.kind)) };
  }

  function urgency(row, today) {
    if (row.escalated) return 0;
    if (row.due && row.due < today) return 1;
    if (row.due === today) return 2;
    return 3;
  }

  function decisionSort(role, today) {
    return (a, b) => {
      let tie = 0;
      if (role === "plant_head") tie = dated(a.needBy, b.needBy);
      if (role === "purchase_manager") tie = Number(Boolean(b.flags.length)) - Number(Boolean(a.flags.length));
      if (role === "director" && a.basis === b.basis) {
        const left = paise(a.amount);
        const right = paise(b.amount);
        if (left != null && right != null) tie = left > right ? -1 : left < right ? 1 : 0;
      }
      return urgency(a, today) - urgency(b, today) || (b.age ?? -1) - (a.age ?? -1) || tie || byId(a, b);
    };
  }

  function adviceLine(row) {
    const text = row.evidence.trim().split(/(?<=[.!?])\s+|\r?\n/, 1)[0];
    const summary = text.length > 140 ? text.slice(0, 137).trimEnd() + "…" : text;
    const parts = [row.flags.map((flag) => flag.label).join(" · "), summary].filter(Boolean);
    return parts.length ? (row.advice ? UI.pill("AI", "ai", { dot: false }) + " " : "") + esc(tidyMoney(parts.join(" · ")))
      : '<span class="cell-muted">Advice not available yet</span>';
  }

  function inbox(rows, today, notice) {
    return preview(["Record / type / version", "Plant", "Amount and basis", "Decision due", "Waiting", "Advice / flag"],
      rows.map((row) => ({ ...row, cells: [esc(row.record + version(row.version)) + '<div class="cell-muted">' + esc(row.kind) + '</div>',
        esc(row.plant || "—"), money(row.amount) + '<div class="cell-muted">' + esc(row.basis) + '</div>',
        day(row.due), age(row.age), adviceLine(row)] })), "Review decision", { numeric: [2, 4], notice,
        empty: "No decisions are waiting for you", filter: (row, params) => params.filter !== "overdue" || row.due && row.due < today,
        filterLabel: (params) => params.filter === "overdue" ? "Overdue" : "" });
  }

  async function recentDecisions(ctx) {
    const broad = ctx.role === "director" || ctx.role === "purchase_manager";
    const columns = ["Record / type" + (broad ? " / version" : ""), ...(broad ? ["Plant"] : []),
      ...(ctx.role === "director" ? ["Amount and basis"] : []), "Outcome", "Decided on"];
    const makeList = (rows, notice = "") => preview(columns, rows, "View decision", { notice, limit: broad ? 5 : 4,
      numeric: ctx.role === "director" ? [2] : [], empty: "No purchasing decisions in this period" });
    if (!ctx.me?.permissions?.includes("audit.view") || ctx.me.user_id == null) {
      return makeList([], "Personal decision history is not available for this login.");
    }
    const from = shift(ctx.today, 1 - ctx.period);
    const query = new URLSearchParams({ actor_id: ctx.me.user_id, since: from + "T00:00:00+05:30", limit: 500 });
    const audit = await ctx.read("/api/admin/audit?" + query);
    const events = audit.filter((row) => row.actor_type === "user" &&
      dayKey(row.at) <= ctx.today && Object.hasOwn(decisionActions, row.action));
    const rows = events.flatMap((row) => {
      const [route, kind, outcome] = decisionActions[row.action];
      const plant = row.after?.ship_to_location || row.after?.location || "";
      if (ctx.role !== "director" && route === "payments" || !inScope(ctx, plant)) return [];
      const value = route === "purchase-orders" && paise(row.after?.taxable) != null ? money(row.after.taxable) + " before GST" : "—";
      return [{ id: row.id, at: row.at, href: linkTo(route, { id: row.entity_id }),
        cells: [esc(row.entity_id + " · " + kind + (broad ? version(row.after?.version) : "")), ...(broad ? [esc(plant || "—")] : []),
          ...(ctx.role === "director" ? [value] : []), esc(outcome), esc(topbarWhen(row.at))] }];
    }).sort((a, b) => Date.parse(b.at) - Date.parse(a.at) || byId(a, b));
    const limited = audit.length === 500 ? "The audit feed returned its latest 500 events for this period." : "";
    const locationGap = ctx.locations.length && events.some((row) => !row.after?.ship_to_location && !row.after?.location)
      ? "Historical plant scope is not available yet for some decisions." : "";
    return makeList(rows, [limited, locationGap].filter(Boolean).join(" "));
  }

  function requestBuckets(today) {
    return [{ key: "past", label: "Past need-by", short: "Past", colour: colours.warning },
      ...Array.from({ length: 7 }, (_, n) => {
        const date = shift(today, n);
        return { key: date, label: formatDate(date), short: new Date(date + "T00:00:00Z")
          .toLocaleDateString(AppConfig.currencyLocale, { day: "numeric", month: "short", timeZone: "UTC" }) };
      }), { key: "later", label: "Later" }, { key: "undated", label: "Undated", colour: colours.neutral }];
  }

  function plantModel(ctx, model, queue) {
    const { today, rows, partial } = queue;
    const latest = shift(today, 6);
    const requestBucket = (row) => !row.needBy ? "undated" : row.needBy < today ? "past" : row.needBy > latest ? "later" : row.needBy;
    const urgent = (row) => Boolean(row.needBy && row.needBy <= latest);
    const requests = distinct(rows.filter((row) => row.request).map((row) => ({ ...row, id: row.record })))
      .sort((a, b) => dated(a.needBy, b.needBy) || byId(a, b));
    const all = preview(["Request", "Requester", "Item", "Need by", "Need-check flag"], requests.map((row) => ({
      ...row, cells: [esc(row.record), esc(row.doc.requested_by || "—"), esc(row.item || "—"), day(row.needBy), "Not available yet"],
    })), "Review request", { empty: "No eligible requests in this need-by range",
      filter: (row, params) => params.filter ? requestBucket(row) === params.filter : urgent(row),
      filterLabel: (params) => requestBuckets(today).find((bucket) => bucket.key === params.filter)?.label ||
        "Need by " + formatDate(latest) + " or earlier" });
    const urgentRows = all.rows.filter(urgent);
    const complete = !partial && ctx.locations.length;
    const dueComplete = complete && !queue.unsupported && rows.every((row) => row.due);
    model.metrics.overdue = metric(ctx, "overdue", dueComplete ? rows.filter((row) => row.due < today).length : null,
      "inbox", "Eligible steps due before today", { filter: "overdue" });
    model.metrics.urgent = metric(ctx, "urgent", complete ? urgentRows.length : null, "urgentList", "Eligible requests due by " + formatDate(latest));
    model.lists.urgentList = { ...all, rows: urgentRows, fullCohort: all.rows, notice: complete ? "" : "Plant-scoped eligibility is not available for some requests." };
    model.cards.needBy = complete ? chart("needBy", requestBuckets(today).map((bucket) => {
      const count = requests.filter((row) => requestBucket(row) === bucket.key).length;
      return { ...bucket, size: count, text: String(count), href: drill(ctx, "urgentList", { filter: bucket.key }) };
    }), { label: "Need by", unit: "Eligible purchase requisitions" }) :
      gapCard("needBy", "The plant or current requisition eligibility is unavailable.");
  }

  async function supplierList(ctx, proposals) {
    const eligible = ctx.me?.permissions?.includes("supplier.activate");
    let candidates = [];
    if (eligible) {
      const results = await Promise.allSettled(["draft", "prospect"].map((status) => ctx.read("/api/vendors?status=" + status)));
      const found = await batches(results.flatMap((result) => result.value || []).filter((supplier) => supplier.identity_checked),
        (supplier) => readDoc(ctx, "vendors", supplier.id));
      candidates = found.rows.filter((vendor) => vendor.can_activate && vendor.identity_checked && vendor.documents?.ok)
        .map((vendor) => ({ id: vendor.id, href: linkTo("vendors", { id: vendor.id }), cells: [esc(vendor.name), "Ready for activation", "—", "—"] }))
        .sort(byId);
    }
    const rows = [...proposals.map((item) => ({ id: item.record, due: dayKey(item.due_at), age: item.age_days, href: linkTo("decisions"),
      cells: [esc(item.what), esc(item.kind_label), age(item.age_days), day(dayKey(item.due_at))] })), ...candidates];
    const overdue = (row) => Number(Boolean(row.due && row.due < ctx.today));
    rows.sort((a, b) => overdue(b) - overdue(a) || (b.age ?? -1) - (a.age ?? -1) || byId(a, b));
    return preview(["Supplier", "Decision / reason", "Waiting", "Decision due"], rows, "Review supplier decision",
      { numeric: [2], notice: "Named supplier steps and complete due dates are not available yet. These are eligible proposals and activation candidates." });
  }

  async function managerModel(ctx, model, queue) {
    const orders = queue.rows.filter((row) => row.order);
    const flagged = orders.filter((row) => row.flags.length).map((row) => ({ ...row,
      cells: [esc(row.record + version(row.version)), esc(row.doc.supplier || "—"), money(row.doc.taxable),
        esc(tidyMoney(row.flags.map((flag) => flag.detail || flag.label).join(" · "))), day(row.due)] }));
    flagged.sort((a, b) => Number(urgency(a, queue.today) > 1) - Number(urgency(b, queue.today) > 1) ||
      (b.age ?? -1) - (a.age ?? -1) || byId(a, b));
    const complete = !queue.partial && orders.every((row) => row.controls);
    const flagGroups = new Map();
    for (const row of flagged) for (const flag of row.flags) {
      const group = flagGroups.get(flag.key) || { ...flag, count: 0 };
      group.count++;
      flagGroups.set(flag.key, group);
    }
    model.metrics.flagged = metric(ctx, "flagged", complete ? flagged.length : null, "flaggedList", "Eligible PO versions with an open commercial flag");
    model.metrics.supplier = metric(ctx, "supplier", null, "suppliers", "Assigned, eligible supplier decision steps");
    model.lists.flaggedList = preview(["PO / version", "Supplier", "Value before GST", "Open flag", "Decision due"], flagged,
      "Review order controls", { numeric: [2], notice: complete ? "" : "Some current PO buying controls are unavailable.",
        filter: (row, params) => !params.filter || row.flags.some((flag) => flag.key === params.filter),
        filterLabel: (params) => flagGroups.get(params.filter)?.label || "" });
    model.lists.suppliers = await supplierList(ctx, queue.supplier);
    model.cards.flags = complete ? chart("flags", [...flagGroups.values()].sort((a, b) => b.count - a.count || a.label.localeCompare(b.label))
      .slice(0, 5).map((flag) => ({ label: flag.label, size: flag.count, text: String(flag.count),
        href: drill(ctx, "flaggedList", { filter: flag.key }) })), { horizontal: true, label: "Commercial flag", unit: "Eligible PO versions per flag" }) :
      gapCard("flags", "Current unresolved commercial flags or quotation comparison are unavailable for part of the eligible queue.");
  }

  async function directorModel(ctx, model, queue) {
    const orders = distinct(queue.rows.filter((row) => row.order).map((row) => ({ ...row,
      id: row.record + ":" + row.version, value: paise(row.doc.taxable),
      cells: [esc(row.record + version(row.version)), esc(row.plant || "Plant unavailable"),
        esc(row.doc.supplier || "—"), money(row.doc.taxable), day(row.due)] })));
    const complete = !queue.ordersPartial && orders.every((row) => row.value != null && row.version != null);
    const total = complete ? orders.reduce((sum, row) => sum + row.value, 0n) : null;
    const byPlant = new Map();
    for (const row of orders) {
      const group = byPlant.get(row.plant) || { value: 0n, plants: [row.plant], label: row.plant || "Plant unavailable" };
      group.value += row.value ?? 0n;
      byPlant.set(row.plant, group);
    }
    const ranked = [...byPlant.values()].filter((row) => row.plants[0])
      .sort((a, b) => a.value === b.value ? a.label.localeCompare(b.label) : a.value > b.value ? -1 : 1);
    const top = ranked.slice(0, 6);
    if (ranked.length > 6) top.push({ label: "Other", plants: ranked.slice(6).flatMap((row) => row.plants),
      value: ranked.slice(6).reduce((sum, row) => sum + row.value, 0n) });
    if (byPlant.has("")) top.push(byPlant.get(""));
    const selectedPlants = (params) => {
      if (!params.plants) return null;
      try {
        const plants = JSON.parse(params.plants);
        return Array.isArray(plants) ? plants : [];
      } catch { return []; }
    };
    model.metrics.value = metric(ctx, "value", total == null ? null : AutomatedReportView.money(total), "plantValue", "Distinct eligible PO versions · Before GST");
    model.lists.plantValue = preview(["Order / version", "Plant", "Supplier", "Value before GST", "Decision due"], orders, "Review decision",
      { numeric: [3], filter: (row, params) => selectedPlants(params)?.includes(row.plant) ?? true,
        filterLabel: (params) => selectedPlants(params)?.map((plant) => plant || "Plant unavailable").join(" · ") || "",
        notice: complete ? "" : "Complete version-bound INR order values are not available yet." });
    model.cards.plantValue = complete ? chart("plantValue", top.map((group) => ({
      label: group.label, size: Number(group.value), text: AutomatedReportView.money(group.value),
      href: drill(ctx, "plantValue", { plants: JSON.stringify(group.plants) }),
    })), { horizontal: true, label: "Plant", unit: "INR before GST" }) :
      gapCard("plantValue", "Complete version-bound INR order values are not available yet.");
    model.metrics.delayed = metric(ctx, "delayed", null, "issues", "Overdue approval steps with eligible coverage");
    model.metrics.gaps = metric(ctx, "gaps", null, "issues", "Pending approval steps with no eligible owner");
    const scopes = ctx.plant ? [ctx.plant] : ctx.locations.length ? ctx.locations : [""];
    const coverage = await Promise.allSettled(scopes.map((plant) => ProcurementOverviewView.approvalCoverage({ getJSON: ctx.read }, plant)));
    const issues = coverage.flatMap((result) => result.value?.rows || []).map((row) => ({
      id: row.kind + ":" + row.ref, routing: row.kind === "order", age: row.age_days, href: row.link,
      cells: [esc(row.ref) + '<div class="cell-muted">' + esc(row.status) + '</div>', esc(row.plant || "—"), age(row.age_days),
        esc(row.case?.assignee_name || row.owner || "—"), esc(tidyMoney(row.reason))],
    })).sort((a, b) => Number(b.routing) - Number(a.routing) || b.age - a.age || byId(a, b));
    model.lists.issues = preview(["Record / step", "Plant", "Oldest wait", "Owner / coverage", "Reason"], distinct(issues),
      "Open control issue", { numeric: [2], notice: "This preview shows documented reminders and routing holds. Complete approval deadlines and eligible coverage are not available yet." });
    model.cards.pipeline = gapCard("pipeline", "Stage records are available. A shared case ID and owning plant across stages are not available yet.",
      linkTo("procurement-overview", { plant: ctx.plant }));
  }

  async function approverModel(ctx) {
    let queue;
    if (ctx.role === "plant_head" && !ctx.locations.length) queue = { rows: [], today: ctx.today, partial: true, unsupported: true, supplier: [] };
    else queue = await approvalQueue(ctx);
    ctx.today = queue.today || ctx.today;
    queue.rows.sort(decisionSort(ctx.role, ctx.today));
    const notice = queue.partial || queue.unsupported
      ? "Some decision types or current step eligibility are not available yet." : "";
    const model = {
      metrics: { awaiting: metric(ctx, "awaiting", notice ? null : queue.rows.length, "inbox", "Current steps assigned and eligible for your decision") },
      lists: { inbox: inbox(queue.rows, ctx.today, notice), recent: await recentDecisions(ctx).catch(() =>
        preview(["Record", "Outcome", "Decided on"], [], "View decision", { notice: "Personal decision history could not load." })) },
      cards: {},
    };
    if (ctx.role === "plant_head") plantModel(ctx, model, queue);
    if (ctx.role === "purchase_manager") await managerModel(ctx, model, queue);
    if (ctx.role === "director") await directorModel(ctx, model, queue);
    return model;
  }

  function mountStyles() {
    if (document.getElementById("buy-dashboard-styles")) return;
    const style = document.createElement("style");
    style.id = "buy-dashboard-styles";
    style.textContent = [
      ".buy-dashboard-grid{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));gap:20px;align-items:start}",
      ".buy-dashboard-grid > [data-buy-cell]{grid-column:span var(--buy-span);min-width:0}",
      ".buy-dashboard .buy-header{margin:0}.buy-dashboard :is(.card,.kpi){margin-bottom:0}",
      ".buy-dashboard .data-table .num,.buy-dashboard .kpi-value{font-variant-numeric:tabular-nums}",
      ".buy-dashboard td[data-buy-number]{cursor:pointer}.buy-dashboard td[data-buy-number]:hover{text-decoration:underline}",
      ".buy-chart{display:block;width:100%;height:auto;overflow:visible;color:var(--color-text);font:13px var(--font-sans)}",
      ".buy-chart text{fill:currentColor}.buy-chart .buy-axis{fill:none;stroke:var(--color-border)}",
      ".buy-chart .buy-chart-value{font-weight:600;fill:var(--color-primary-text);font-variant-numeric:tabular-nums}",
      ".buy-chart a:focus-visible rect,.buy-chart a:hover rect{stroke:var(--color-text);stroke-width:2}",
      ".buy-chart a:focus-visible text,.buy-chart a:hover text{text-decoration:underline}",
      ".buy-chart-data{margin-top:var(--space-3)}.buy-chart-data summary{cursor:pointer}",
      ".buy-filter-dialog{color:var(--color-text);background:var(--color-surface);border:1px solid var(--color-border);border-radius:var(--radius-lg);padding:var(--space-5)}",
      ".buy-filter-dialog::backdrop{background:var(--color-bg);opacity:.65}.buy-filter-drawer{display:none}",
      "@media(max-width:1100px){.buy-dashboard-grid > [data-buy-cell]{grid-column:1/-1}}",
      "@media(max-width:600px){.buy-filters-inline{display:none}.buy-filter-drawer{display:inline-flex}.buy-filter-dialog{margin:auto 0 0;max-width:none;width:100%;border-radius:var(--radius-lg) var(--radius-lg) 0 0}.buy-filter-dialog .filter-bar{align-items:stretch;flex-direction:column}",
      ".buy-dashboard .data-table td[data-buy-number]{text-align:left}.buy-dashboard .buy-chart{font-size:15px}}",
    ].join("");
    document.head.append(style);
  }

  function header(ctx, role) {
    const jobs = typeof WorkViews !== "undefined" ? WorkViews.keys() : [];
    const filters = '<label class="field">Period <select name="period">' +
      Object.entries(periods).map(([key, name]) => '<option value="' + key + '"' + (Number(key) === ctx.period ? ' selected' : '') + '>' +
        esc(name) + '</option>').join("") + '</select></label>' +
      (ctx.locations.length > 1 ? '<label class="field">Plant <select name="plant"><option value="">All assigned plants</option>' +
        ctx.locations.map((plant) => '<option value="' + esc(plant) + '"' + (plant === ctx.plant ? ' selected' : '') + '>' + esc(plant) + '</option>').join("") +
        '</select></label>' : "") +
      (jobs.length > 1 ? '<label class="field">Work view <select name="workView">' +
        jobs.map((key) => '<option value="' + esc(key) + '"' + (key === ctx.role ? ' selected' : '') + '>' + esc(WorkViews.label(key)) + '</option>').join("") +
        '</select></label>' : "") + '<button type="submit" class="btn btn-sm">Apply</button>';
    const scope = ctx.plant || (ctx.locations.length ? ctx.locations.join(" · ") :
      ctx.role === "plant_head" ? "Plant assignment not available yet" : ctx.role === "director" ? "All authorised plants" : "Assigned procurement scope");
    const overview = ["plant_head", "director"].includes(ctx.role) ? link(linkTo("procurement-overview", { plant: ctx.plant }), "Procurement Overview", "btn btn-sm") : "";
    return '<header class="page-header page-header-row buy-header"><div><h1>' + esc(role.title) +
      '</h1><p>' + esc(role.job + " · " + scope) + ' <span data-buy-freshness></span></p></div><div class="page-actions">' +
      '<form class="filter-bar buy-filters-inline" data-buy-filters>' + filters + '</form>' + overview +
      '<button type="button" class="btn btn-sm buy-filter-drawer" data-buy-show-filters>Filters</button></div>' +
      '<dialog class="buy-filter-dialog" data-buy-filter-dialog aria-label="Dashboard filters"><form class="filter-bar" data-buy-filters>' +
      filters + '<button type="button" class="btn btn-ghost btn-sm" data-buy-close-filters>Close</button></form></dialog></header>';
  }

  function layout(grid, role) {
    const compact = window.matchMedia("(max-width: 1100px)");
    const cells = new Map([...grid.querySelectorAll("[data-buy-cell]")].map((cell) => [cell.dataset.buyCell, cell]));
    const apply = () => {
      if (!grid.isConnected) {
        compact.removeEventListener("change", apply);
        return;
      }
      const order = compact.matches ? role.phone : role.grid.map(([key]) => key);
      order.forEach((key) => { if (cells.has(key)) grid.append(cells.get(key)); });
    };
    apply();
    compact.addEventListener("change", apply);
  }

  async function render(host, context) {
    mountStyles();
    const params = typeof Router !== "undefined" ? Router.context?.params || {} : {};
    const period = Object.hasOwn(periods, params.period) ? Number(params.period) : 7;
    const queriedAt = [];
    const read = async (url) => {
      const data = await context.api.getJSON(url);
      queriedAt.push(Date.now());
      return data;
    };
    const ctx = { ...context, params, period, read, today: businessToday() };
    Object.assign(ctx, activeLocations(ctx));
    const role = roles[ctx.role];
    const place = [ctx.me?.tenant, ctx.me?.user_id, ctx.role, ctx.plant, ctx.period, params.queue || "", params.filter || "", params.plants || ""].join("|");
    host.classList.add("buy-dashboard");
    host.innerHTML = header(ctx, role) + '<div class="buy-dashboard-grid u-mt-4" data-buy-grid>' +
      (params.queue ? '<div data-buy-cell="drill" style="--buy-span:12">' + UI.loadingState(4) + '</div>' : role.grid.map(([key, span]) =>
        '<div data-buy-cell="' + key + '" style="--buy-span:' + span + '">' + UI.loadingState(2, "Loading " + labels[key]) + '</div>').join("")) + '</div>';
    const grid = host.querySelector("[data-buy-grid]");
    if (!params.queue) layout(grid, role);
    host.onclick = (event) => {
      const anchor = event.target.closest('a[href^="#/"]') || event.target.closest("[data-buy-number]")?.closest("tr")?.querySelector("a");
      if (!anchor || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      const target = anchor.getAttribute("href");
      if (!target?.startsWith("#/")) return;
      event.preventDefault();
      scrollPositions.set(place, window.scrollY);
      open(ctx, target);
    };
    const dialog = host.querySelector("[data-buy-filter-dialog]");
    host.querySelector("[data-buy-show-filters]").onclick = () => dialog.showModal();
    host.querySelector("[data-buy-close-filters]").onclick = () => dialog.close();
    host.querySelectorAll("[data-buy-filters]").forEach((form) => {
      form.onsubmit = (event) => {
        event.preventDefault();
        const fields = Object.fromEntries(new FormData(form));
        if (dialog.open) dialog.close();
        if (fields.workView && fields.workView !== ctx.role) {
          WorkViews.select(fields.workView);
          ctx.openRoute("dashboard", { period: fields.period });
        } else {
          ctx.openRoute("dashboard", { queue: params.queue, filter: params.filter, plants: params.plants,
            period: fields.period, plant: fields.plant ?? ctx.plant });
        }
      };
    });
    try {
      const model = ctx.role === "buyer" ? await buyerModel(ctx) : await approverModel(ctx);
      if (!grid.isConnected) return;
      if (params.queue) {
        const list = model.lists[params.queue];
        const body = list ? listCard(ctx, params.queue, { ...list, rows: list.fullCohort || list.rows }, true)
          : UI.emptyState({ title: "This queue is not available", actions: link(drill(ctx, ""), "Back to dashboard", "btn btn-sm") });
        grid.querySelector("[data-buy-cell]").innerHTML = body;
      } else {
        grid.querySelectorAll("[data-buy-cell]").forEach((cell) => {
          const key = cell.dataset.buyCell;
          cell.innerHTML = model.metrics[key] || model.cards[key] || listCard(ctx, key, model.lists[key]);
        });
      }
      const freshness = host.querySelector("[data-buy-freshness]");
      freshness.textContent = queriedAt.length ? " · Data last updated " + topbarWhen(new Date(Math.min(...queriedAt)).toISOString()) : " · Data last updated not available yet";
      UI.enhanceTables(grid);
      if (scrollPositions.has(place)) window.scrollTo(0, scrollPositions.get(place));
    } catch (error) {
      if (grid.isConnected) grid.innerHTML = '<div style="grid-column:1/-1">' + (error?.status === 403
        ? UI.noAccess({ what: "this dashboard", error }) : UI.errorState({ title: "Unable to load this dashboard", text: "Reload the page to try again." })) + '</div>';
    }
  }

  for (const [role, spec] of Object.entries(roles)) RoleDashboards.register(role, { title: spec.title, render });
})();
