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

  function shift(day, offset) {
    const date = new Date(day + "T00:00:00Z");
    date.setUTCDate(date.getUTCDate() + offset);
    return date.toISOString().slice(0, 10);
  }

  function day(value) { return esc(value ? formatDate(value) : "—"); }
  function age(value) { return value == null ? "—" : esc(plural(value, "working day")); }
  function paise(value) { return AutomatedReportView.paise(value); }
  function money(value) { return esc(AutomatedReportView.money(paise(value))); }
  function version(value) { return value == null ? "" : " · v" + value; }
  function dayKey(value) { return AutomatedReportView.dayKey(value); }
  function details(...args) { return AutomatedReportView.details(...args); }
  function read(ctx, url) { return AutomatedReportView.read(ctx.read, url); }
  function loadError() {
    return UI.errorState({ title: "Unable to load records", text: "Reload the page to try again." });
  }

  function metric(ctx, key, value, queue, definition, filters = {}, error) {
    if (error && value == null) return UI.card({ title: labels[key], body: loadError() });
    return UI.kpi({ label: labels[key], value, sub: definition + (error ? " · Some records could not load" : ""),
      href: drill(ctx, queue, filters) });
  }

  function preview(columns, rows, action, options = {}) {
    return { columns, rows, action, ...options };
  }

  function listTable(list, rows) {
    if (!rows.length) return list.error ? loadError() : UI.emptyState({ title: list.empty || "No matching records", compact: true });
    return '<div class="table-wrap"><table class="data-table"><thead><tr>' +
      list.columns.map((col) => '<th scope="col">' + esc(col) + '</th>').join("") + '<th scope="col">Action</th></tr></thead><tbody>' +
      rows.map((row) => '<tr data-buy-record>' + row.cells.map((value, index) => {
        const numeric = list.numeric?.includes(index);
        return '<td data-label="' + esc(list.columns[index]) + '"' + (numeric ? ' class="num" data-buy-number' : '') + '>' + value + '</td>';
      }).join("") + '<td>' + link(row.href, list.action, "btn btn-sm") + '</td></tr>').join("") + '</tbody></table></div>' +
      (list.error ? '<p class="cell-muted u-mt-3">Some records could not load.</p>' : "");
  }

  function listCard(ctx, key, list, full = false) {
    const rows = full ? list.rows.filter((row) => !list.filter || list.filter(row, ctx.params)) : list.rows.slice(0, list.limit || 5);
    return UI.card({ title: labels[key], sub: esc([list.note, full && list.filterLabel?.(ctx.params)].filter(Boolean).join(" · ")),
      actions: link(full ? drill(ctx, "") : drill(ctx, key), full ? "Back to dashboard" : "View all", "btn btn-sm"),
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

  function chart(key, series, { label, unit, horizontal = false, note = "", error }) {
    if (!series.length) return UI.card({ title: labels[key], sub: esc(note),
      body: error ? loadError() : UI.emptyState({ title: "No matching records", compact: true }) });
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
      (note ? '<p class="cell-muted u-mt-3">' + esc(note) + '</p>' : "") +
      (error ? '<p class="cell-muted u-mt-3">Some records could not load.</p>' : "") });
  }

  function groups(ctx, rows, queue, keys) {
    const counts = new Map();
    for (const row of rows) for (const key of keys(row)) counts.set(key, (counts.get(key) || 0) + 1);
    return [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).slice(0, 5)
      .map(([label, count]) => ({ label, size: count, text: String(count), href: drill(ctx, queue, { filter: label }) }));
  }

  function countMetric(ctx, key, rows, queue, note, error, filters) {
    return metric(ctx, key, rows.length || (error ? null : 0), queue, note, filters, error);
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
    return [
      ...doc.drafts.filter((draft) => ["pending", "needs_person"].includes(draft.status)).map((draft) => ({
        id: "draft:" + draft.id, due: rfq.due_date, href,
        cells: [esc(doc.id), esc(draft.supplier_name || draft.supplier_code),
          esc(tidyMoney(draft.problems?.join(" · ") || "Supplier reply needs review")), day(rfq.due_date)],
      })),
      ...[...latest.values()].map((quote) => ({ id: "quote:" + quote.quote_no, due: rfq.due_date, href,
        cells: [esc(doc.id + " · Quote" + version(quote.revision)), esc(suppliers.get(quote.supplier_code) || quote.supplier_code),
          esc(work + " · " + quote.channel), day(rfq.due_date)] })),
    ];
  }

  function orderFollowUp(doc) {
    const open = doc.lines.filter((line) => ["open", "part_received"].includes(line.status));
    const supply = ["sent", "acknowledged", "part_received"].includes(doc.status) && open.length > 0;
    const due = open.sort((a, b) => dated(a.due, b.due))[0]?.due;
    const excess = doc.excess.some((item) => item.status === "waiting");
    const next = doc.hold_reason || (excess ? "Review excess receipt" : doc.status === "approved" ? "Send approved order" :
      doc.status === "sent" ? "Follow up supplier acknowledgement" : supply ? "Track remaining delivery" : "");
    if (!next || doc.status === "cancelled") return null;
    const reply = doc.acknowledged_version === doc.version ? "Acknowledged" : doc.status.replaceAll("_", " ");
    return { id: doc.id, href: linkTo("purchase-orders", { id: doc.id }), due, supply,
      cells: [esc(doc.id + version(doc.version)), esc(doc.supplier), day(due), esc(reply), esc(tidyMoney(next))] };
  }

  function sourceLine(doc, line, route, plant, next) {
    const ref = line.request_no || doc.id;
    return { id: doc.id + ":" + line.line_no, due: line.need_by, href: linkTo(route, { id: doc.id }),
      cells: [esc(ref + " / " + (line.request_line_no || line.line_no)), esc(line.name), esc(plant || "—"),
        esc([line.qty, line.uom].filter(Boolean).join(" ")), day(line.need_by), esc(next)] };
  }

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
      const doc = documents.get(row.ref.split("/")[0]);
      return { id: row.kind + ":" + row.ref, key: row.kind_title, href: row.link,
        cells: [esc(row.ref), esc(doc?.lines?.[0]?.name || doc?.title || row.kind_title), esc(row.kind_title),
          esc(tidyMoney(row.reason)), age(row.age_days), esc([row.case?.assignee_name || row.owner, row.next_step].filter(Boolean).join(" · "))] };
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
        current.push({ id: doc.id, key: work, href: linkTo("rfqs", { id: doc.id }),
          cells: [esc(doc.id), esc(doc.items.join(", ")), "Quotation request", esc(work),
            esc("Cutoff " + formatDate(rfq.due_date)), esc(doc.award_decision?.approver_name || "Buyer")] });
      }
    }
    for (const item of (inventory.data?.lines || []).filter((row) => inPlant(row.location_code) &&
      ["stockout", "below_safety", "reorder"].includes(row.status))) {
      sourcing.push({ id: item.location_code + ":" + item.item_code, href: linkTo("inventory", { location: item.location_code, search: item.item_code }),
        cells: [esc(item.item_code), esc(item.item_name), esc(item.location_code), esc(item.available + " " + item.uom + " available"), "—", "Review replenishment"] });
    }
    const follow = orders.rows.map(orderFollowUp).filter(Boolean);
    for (const rows of [sourcing, replies, follow]) rows.sort((a, b) => dated(a.due, b.due) || byId(a, b));
    const deliveries = follow.filter((row) => row.supply);
    const quoteError = rfqs.error || quotations.error;
    const orderError = pos.error || orders.error;
    const stopsError = exceptions.error || quoteError || ((ctx.plant || ctx.locations.length) && (pos.error || requests.error));
    const sourceError = reqs.error || requests.error || quoteError || inventory.error;
    return {
      metrics: {
        auto: countMetric(ctx, "auto", current, "attention", "Open buying cases and RFQs awaiting send or award approval", stopsError),
        source: countMetric(ctx, "source", sourcing, "requisitions", "Approved lines, live RFQ lines and low-stock item locations", sourceError),
        quote: countMetric(ctx, "quote", replies, "drafts", "Reply drafts and latest entered quotes on RFQs that need review", quoteError),
        follow: countMetric(ctx, "follow", follow, "orders", "Orders to dispatch, acknowledge, receive or resolve", orderError),
      },
      lists: {
        attention: preview(["Record", "Item / case type", "Step", "Reason", "Wait / cutoff", "Owner / next step"], current, "Review case",
          { error: stopsError, filter: (row, params) => !params.filter || row.key === params.filter }),
        drafts: preview(["RFQ / quote revision", "Supplier", "Review reason", "Cutoff"], replies, "Open quotation request", { error: quoteError }),
        orders: preview(["PO / version", "Supplier", "Earliest open due", "Current state", "Next action"], follow, "Review order",
          { error: orderError, filter: (row, params) => !params.filter || row.supply && dateBucket(row.due, ctx.today) === params.filter }),
        requisitions: preview(["Request line / item", "Item", "Plant", "Quantity", "Need by", "Next step"], sourcing, "Open record",
          { error: sourceError, note: "Quantity is the requisition or RFQ quantity, or available stock for replenishment rows." }),
      },
      cards: {
        reasons: chart("reasons", groups(ctx, current, "attention", (row) => [row.key]),
          { horizontal: true, label: "Reason", unit: "Open cases", error: stopsError }),
        risk: chart("risk", orderError && !deliveries.length ? [] : dateSeries(ctx, deliveries, "orders", (row) => row.due),
          { label: "Earliest due", unit: "Orders with supply still due", error: orderError }),
      },
    };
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
          amount: run.total, due: run.run_date, basis: "Net payable", reason: "Scheduled bank run" + (name ? " · " + name : "") });
      }
    }
    for (const section of billSections) {
      for (const item of section.rows) {
        const record = item.link.split("/").at(-1);
        const bill = billsById.get(record);
        rows.push({ id: "bill:" + item.id, record, kind: section.key === "bills_to_authorise" ? "Bill authorisation" : "Bill approval",
          href: item.link, amount: bill?.total, basis: bill ? "Including GST" : "",
          reason: [bill?.supplier, item.label].filter(Boolean).join(" · ") });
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

  function inbox(rows, error) {
    return preview(["Record / type", "Plant", "Amount / basis", "Due / run date", "Waiting", "Decision context"],
      rows.map((row) => ({ ...row, cells: [esc(row.record + version(row.version)) + '<div class="cell-muted">' + esc(row.kind) + '</div>',
        esc(row.plant || "—"), money(row.amount) + '<div class="cell-muted">' + esc(row.basis || "") + '</div>',
        day(row.due), age(row.age), esc(tidyMoney(row.reason))] })), "Review decision", { numeric: [2, 4], error,
        note: "Waiting is in working days. Dates come from approval reminders or the scheduled bank run.",
        empty: "No decisions are waiting for you", filter: (row, params) => params.filter !== "overdue" || row.overdue });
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
          cells: [esc(doc.id + version(doc.version) + " · " + label), esc(doc.ship_to || "—"), esc(name || "—"),
            esc(decisionOutcomes[outcome]), esc(topbarWhen(at))] });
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
    return preview(["Record / type", "Plant", "Approval owner", "Outcome", "Decided on"], rows, "View decision", {
      error: requests.error || orders.error || reqs.error || pos.error, empty: "No completed purchasing approvals in this period",
      note: ctx.role === "plant_head" ? "Latest requisition approval steps at your plants." :
        "Latest requisition and PO approval steps in this scope, including short closes.",
    });
  }

  function plantModel(ctx, model, queue) {
    const latest = shift(ctx.today, 7);
    const requests = queue.rows.filter((row) => row.request).sort((a, b) => dated(a.needBy, b.needBy) || byId(a, b));
    const urgent = (row) => row.needBy && row.needBy <= latest;
    model.metrics.overdue = countMetric(ctx, "overdue", queue.rows.filter((row) => row.overdue), "inbox",
      "Open approval reminders marked overdue", queue.reminderError || queue.decisionError, { filter: "overdue" });
    model.metrics.urgent = countMetric(ctx, "urgent", requests.filter(urgent), "urgentList",
      "Your pending requests due by " + formatDate(latest), queue.requestError, { filter: "urgent" });
    model.lists.urgentList = preview(["Request", "Requester", "Item", "Need by", "Priority"], requests.map((row) => ({
      ...row, cells: [esc(row.record), esc(row.doc?.requested_by || "—"), esc(row.item || "—"), day(row.needBy), esc(row.doc?.priority || "—")],
    })), "Review request", { error: queue.requestError, note: "Pending requests assigned to you, earliest need-by first.",
      filter: (row, params) => !params.filter || (params.filter === "urgent" ? urgent(row) : dateBucket(row.needBy, ctx.today) === params.filter),
      filterLabel: (params) => params.filter === "urgent" ? "Due within 7 days or overdue" : params.filter });
    model.cards.needBy = chart("needBy", queue.requestError && !requests.length ? [] : dateSeries(ctx, requests, "urgentList", (row) => row.needBy),
      { label: "Need by", unit: "Pending requisitions assigned to you", error: queue.requestError });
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
      return { ...row, reasons, cells: [esc(row.record + version(row.version)), esc(doc.supplier), money(doc.taxable),
        esc(tidyMoney(doc.hold_reason || reasons.join(" · "))), esc(row.owner || doc.waiting_for || "—")] };
    });
    const commercial = queue.rows.filter((row) => commercialKinds.has(row.key)).map((row) => ({
      ...row, reasons: [row.kind], cells: [esc(row.record), "—", money(row.amount), esc(tidyMoney(row.reason)), "—"],
    }));
    const reviews = [...flags, ...commercial];
    const supplier = queue.supplier.map((item) => ({ id: item.record, href: item.link,
      cells: [esc(item.what), esc(item.kind_label), age(item.age_days)] }));
    for (const vendor of (vendors.data || []).filter((row) => ["draft", "prospect"].includes(row.status))) {
      const state = !vendor.identity_checked && vendor.status === "prospect" ? "Identity check pending" : "Onboarding review";
      supplier.push({ id: vendor.id, href: linkTo("vendors", { id: vendor.id }), cells: [esc(vendor.name),
        esc(state + (vendor.open_flags ? " · " + plural(vendor.open_flags, "open flag") : "")), "—"] });
    }
    const error = queue.orderError || controls.find((result) => result.error)?.error;
    const supplierError = vendors.error || queue.decisionError;
    model.metrics.flagged = countMetric(ctx, "flagged", reviews, "flaggedList", "Pending PO approvals and commercial proposals in your inbox", error);
    model.metrics.supplier = countMetric(ctx, "supplier", supplier, "suppliers", "Supplier proposals and suppliers still in onboarding", supplierError);
    model.lists.flaggedList = preview(["Record / version", "Supplier", "Value", "Review reason", "Approval owner"], reviews, "Open review",
      { numeric: [2], error, note: "Order values are before GST. Proposal values use the amount on the decision record.",
        filter: (row, params) => !params.filter || row.reasons.includes(params.filter), filterLabel: (params) => params.filter });
    model.lists.suppliers = preview(["Supplier / proposal", "Review reason", "Waiting"], supplier, "Review supplier",
      { numeric: [2], error: supplierError });
    const orderFlags = flags.length ? flags : commercial;
    model.cards.flags = chart("flags", groups(ctx, orderFlags, "flaggedList", (row) => row.reasons),
      { horizontal: true, label: "Review reason", unit: flags.length ? "Pending orders per reason" : "Commercial proposals per reason", error });
  }

  function directorModel(ctx, model, queue, coverage, tower) {
    const buying = queue.rows.filter((row) => row.order || row.award).map((row) => ({
      ...row, value: paise(row.amount), cells: [esc(row.record + version(row.version)), esc(row.plant || "Unassigned"),
        esc(row.kind), money(row.amount), age(row.age)],
    }));
    const total = buying.reduce((sum, row) => sum + (row.value ?? 0n), 0n);
    const byPlant = new Map();
    for (const row of buying) {
      const plant = row.plant || "Unassigned";
      byPlant.set(plant, (byPlant.get(plant) || 0n) + (row.value ?? 0n));
    }
    const orderError = queue.orderError || queue.awardError;
    model.metrics.value = metric(ctx, "value", buying.length || !orderError ? AutomatedReportView.money(total) : null,
      "plantValue", "Pending order and award approval values, including GST", {}, orderError);
    model.lists.plantValue = preview(["Record / version", "Plant", "Type", "Value including GST", "Waiting"], buying, "Review decision",
      { numeric: [3, 4], filter: (row, params) => !params.filter || (row.plant || "Unassigned") === params.filter,
        filterLabel: (params) => params.filter, error: orderError });
    model.cards.plantValue = chart("plantValue", [...byPlant].map(([plant, value]) => ({
      label: plant, size: Number(value), text: AutomatedReportView.money(value), href: drill(ctx, "plantValue", { filter: plant }),
    })), { horizontal: true, label: "Plant", unit: "Pending order and award value including GST", error: orderError });
    const issues = coverage.rows.map((row) => ({ ...row, id: row.kind + ":" + row.ref, href: row.link,
      cells: [esc(row.ref), esc(row.plant || "—"), age(row.age_days), esc(row.owner), esc(tidyMoney(row.reason))] }));
    const issueMetric = (key, field, note) => countMetric(ctx, key, issues.filter((row) => row[field]), "issues", note,
      coverage.error, { filter: field });
    model.metrics.delayed = issueMetric("delayed", "delayed", "Open requisitions with an approval reminder");
    model.metrics.gaps = issueMetric("gaps", "routing", "PO drafts held because nobody may approve");
    model.lists.issues = preview(["Record", "Plant", "Waiting", "Approval owner", "Status / reason"], issues,
      "Open approval", { numeric: [2], error: coverage.error, note: "Open requisition and PO stages, including reminders and routing holds.",
        filter: (row, params) => !params.filter || row[params.filter] === true });
    model.cards.pipeline = chart("pipeline", (tower.data?.stages || []).map((stage) => ({
      label: stage.title, size: stage.count, text: String(stage.count),
      href: linkTo("procurement-overview", { stage: stage.stage, plant: ctx.plant }),
    })), { horizontal: true, label: "Stage", unit: "Open records at each stage", note: "Each stage counts its own records in the selected plants.",
      error: tower.error });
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
    const model = {
      metrics: { awaiting: countMetric(ctx, "awaiting", queue.rows, "inbox", "Current decisions and assigned bills", queue.error) },
      lists: { inbox: inbox(queue.rows, queue.error), recent },
      cards: {},
    };
    if (ctx.role === "plant_head") plantModel(ctx, model, queue);
    if (ctx.role === "purchase_manager") await managerModel(ctx, model, queue, vendors);
    if (ctx.role === "director") directorModel(ctx, model, queue, coverage, tower);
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
      ctx.role === "plant_head" ? "Assigned decisions" : ctx.role === "director" ? "All authorised plants" : "Assigned procurement scope");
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
    host.classList.add("buy-dashboard");
    host.innerHTML = header(ctx, role) + '<div class="buy-dashboard-grid u-mt-4" data-buy-grid>' +
      (params.queue ? '<div data-buy-cell="drill" style="--buy-span:12">' + UI.loadingState(4) + '</div>' : role.grid.map(([key, span]) =>
        '<div data-buy-cell="' + key + '" style="--buy-span:' + span + '">' + UI.loadingState(2, "Loading " + labels[key]) + '</div>').join("")) + '</div>';
    const grid = host.querySelector("[data-buy-grid]");
    if (!params.queue) layout(grid, role);
    host.onclick = (event) => {
      const anchor = event.target.closest('a[href^="#/"]') || event.target.closest("[data-buy-record]")?.querySelector("a");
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
      freshness.textContent = loaded ? " · As of " + formatDate(ctx.today) : "";
      UI.enhanceTables(grid);
      if (scrollPositions.has(place)) window.scrollTo(0, scrollPositions.get(place));
    } catch (error) {
      if (grid.isConnected) grid.innerHTML = '<div style="grid-column:1/-1">' + (error?.status === 403
        ? UI.noAccess({ what: "this dashboard", error }) : UI.errorState({ title: "Unable to load this dashboard", text: "Reload the page to try again." })) + '</div>';
    }
  }

  for (const [role, spec] of Object.entries(roles)) RoleDashboards.register(role, { title: spec.title, render });
})();
