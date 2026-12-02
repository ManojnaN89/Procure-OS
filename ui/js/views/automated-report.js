/** Read-only purchasing results from the scoped Autopilot evidence. */
const AutomatedReportView = (() => {
  const route = "automated-report";
  const esc = escapeHtml;
  const businessDayFormat = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" });
  const actions = {
    "request.create": "Create purchase requisition", "request.approve": "Approve purchase requisition",
    "source.route": "Choose buying route", "rfq.send": "Send quotation request", "quote.read": "Read quotation",
    "rfq.award": "Award quotation", "po.draft": "Draft purchase order", "po.issue": "Issue purchase order",
    "po.send": "Send purchase order", "supplier.change": "Review supplier change",
    "supplier.remind": "Remind supplier", "delivery.remind": "Follow up delivery",
  };
  const subjects = { request: "requisitions", rfq: "rfqs", po: "purchase-orders" };
  const subjectPermissions = {
    request: ["request.view", "request.view_own", "request.create"],
    rfq: ["rfq.create", "rfq.send", "po.approve"],
    po: ["po.create", "po.send", "po.approve", "grn.create", "invoice.view"],
  };
  const modes = ["Live", "Replay", "Trial"];
  const tabs = [["purchases", "Orders"], ["stops", "Stops"], ["time", "Time and value"]];
  const buyingStops = new Set([
    "rfq_no_response", "quote_sender_check", "quote_expired", "path_case", "po_ack_overdue", "supplier_ack_confirm",
    "supplier_sender_check", "order", "consolidated_source", "receipt_excess", "late_supply",
  ]);

  async function read(getJSON, url) {
    try { return { data: await getJSON(url) }; }
    catch (error) { return { error }; }
  }

  async function details(getJSON, path, records, concurrency = 8) {
    const results = [];
    let next = 0;
    await Promise.all(Array.from({ length: Math.min(concurrency, records.length) }, async () => {
      while (next < records.length) {
        const index = next++;
        results[index] = await read(getJSON, `/api/${path}/${encodeURIComponent(records[index])}`);
      }
    }));
    return { rows: results.flatMap((result) => result.data ? [result.data] : []),
      error: results.find((result) => result.error)?.error };
  }

  function openStops(rows, scope, documents) {
    return rows.filter((row) => buyingStops.has(row.kind) && scope(documents.get(row.ref.split("/")[0])));
  }

  function rfqWork(row, doc) {
    if (doc.award_decision?.status === "waiting") return "Award awaiting approval";
    if (["open", "overdue"].includes(doc.no_response_task?.status)) return "Closed short";
    if (doc.closed) return "";
    if (row.waiting_to_send) return "Ready to send";
    if (row.status === "sent") return row.quote_count > 0 ? "Compare and award" : "Awaiting quotes";
    return "";
  }

  function inPlants(plant, locations, place) {
    return plant ? place === plant : !locations.length || locations.includes(place);
  }

  function dayKey(value) {
    if (!value) return "";
    if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
    const time = new Date(value);
    return Number.isNaN(time.valueOf()) ? "" : businessDayFormat.format(time);
  }

  function daysBetween(start, end) {
    const from = dayKey(start);
    const to = dayKey(end);
    if (!from || !to || from > to) return null;
    return (Date.parse(to) - Date.parse(from)) / 86400000;
  }

  function orderWindow(orderList, filters, locations) {
    return (orderList.data || []).filter((row) => inPlants(filters.plant, locations, row.ship_to) && (!filters.unassigned || !row.ship_to) && row.status !== "cancelled" &&
      dayKey(row.created_at) >= filters.from && dayKey(row.created_at) <= filters.to);
  }

  async function handoffs(get, filters, locations, orderList, exceptions, rfqList, rfqDetails, publish) {
    const matchesPlant = (place) => inPlants(filters.plant, locations, place) && (!filters.unassigned || !place);
    const cases = (exceptions.data?.rows || []).filter((row) => buyingStops.has(row.kind));
    const needsPlant = Boolean(filters.plant || locations.length || filters.unassigned);
    const caseRefs = (path) => needsPlant ? cases.filter((row) => row.link.startsWith("#/" + path + "/"))
      .map((row) => row.ref.split("/")[0]) : [];
    const closedShort = new Set(cases.filter((row) => row.kind === "rfq_no_response").map((row) => row.ref));
    const today = businessToday();
    const rfqCandidates = new Map((rfqList.data || []).filter((row) =>
      row.waiting_to_send || row.status === "award_proposed" ||
      row.status === "sent" && !closedShort.has(row.id) && (exceptions.error || row.due_date <= today))
      .map((row) => [row.id, row]));
    if (!needsPlant && cases.length) publish({ current: cases });
    const [requests, rfqs] = await Promise.all([
      details(get, "requisitions", [...new Set(caseRefs("requisitions"))]),
      rfqDetails([...new Set([...rfqCandidates.keys(), ...caseRefs("rfqs")])]),
    ]);
    const plants = new Map([...(orderList.data || []).map((row) => [row.id, row.ship_to]),
      ...requests.rows.map((row) => [row.id, row.ship_to]), ...rfqs.rows.map((row) => [row.id, row.delivery_location])]);
    const current = openStops(cases, matchesPlant, plants);
    for (const doc of rfqs.rows.filter((row) => matchesPlant(row.delivery_location))) {
      const listRow = rfqCandidates.get(doc.id);
      if (!listRow) continue;
      const work = rfqWork(listRow, doc);
      if (!["Ready to send", "Award awaiting approval", "Closed short"].includes(work)) continue;
      if (work === "Closed short" && current.some((row) => row.kind === "rfq_no_response" && row.ref === doc.id)) continue;
      current.push({ kind: work === "Closed short" ? "rfq_no_response" : listRow.waiting_to_send ? "rfq.send" : "award",
        kind_title: work, link: "#/rfqs/" + encodeURIComponent(doc.id), ref: doc.id, reason: doc.award_decision?.reason || work,
        next_step: work === "Closed short" ? "Review quotation coverage" : "Open quotation request",
        owner: doc.award_decision?.approver_name || "Buyer", due: work === "Ready to send" ? listRow.due_date : "", mine: false });
    }
    return { current, stopsLoading: false,
      stopsError: exceptions.error || rfqList.error || rfqs.error || (needsPlant && (orderList.error || requests.error)) };
  }

  async function readLog(api, onPage, active = () => true) {
    const entries = [];
    let cursor = 0;
    do {
      const page = await api.getJSON(`/api/autopilot/log?limit=200&after_id=${cursor}`);
      if (!active()) break;
      entries.push(...page.entries.filter((entry) => Object.hasOwn(actions, entry.action)));
      if (page.next_after_id != null && page.next_after_id <= cursor) throw new Error("Invalid log cursor");
      cursor = page.next_after_id;
      onPage?.(entries, cursor != null);
    } while (cursor != null && active());
    return entries;
  }

  function stops(entries) {
    const cases = new Map();
    for (const row of entries) {
      const key = JSON.stringify([row.case_key, row.action, row.subject_version]);
      const previous = cases.get(key);
      cases.set(key, { ...row, firstAt: previous?.firstAt ?? row.occurred_at });
    }
    return [...cases.values()].reverse();
  }

  function paise(value) {
    return DashKit.paise(value);
  }

  function money(value) {
    return DashKit.inr(value);
  }

  function check(row, code) {
    return row.checks?.find((item) => item.code === code)?.evidence;
  }

  function suppliers(row) {
    return [check(row, "supplier_ineligible")?.supplier].flat().map((supplier) => supplier?.code).filter(Boolean);
  }

  function routes(row) {
    return [check(row, "unclear_rule")?.buying_route].flat().filter(Boolean);
  }

  function stopReason(row) {
    return row.decision === "trial" ? row.checks?.find((item) => item.status === "fail")?.code || row.reason_code : row.reason_code;
  }

  function firstSends(entries) {
    const sent = new Map();
    for (const row of entries) {
      if (row.phase !== "sent" || row.decision !== "allow" || row.actor !== "service:autopilot" ||
          row.subject_type !== "po" || !["po.issue", "po.send"].includes(row.action)) continue;
      const earlier = sent.get(row.subject_ref);
      if (earlier && Date.parse(earlier.occurred_at) <= Date.parse(row.occurred_at)) continue;
      const amount = check(row, "over_limit_po")?.taxable;
      sent.set(row.subject_ref, { ...row, taxablePaise: paise(amount) });
    }
    return [...sent.values()].sort((a, b) => Date.parse(b.occurred_at) - Date.parse(a.occurred_at));
  }

  function href(params = {}) {
    const query = new URLSearchParams(Object.entries(params).filter(([, value]) => value));
    return `#/${route}${query.size ? `?${query}` : ""}`;
  }

  function issue(error, what) {
    if (error?.status === 403) return UI.noAccess({ what });
    return UI.errorState({ title: `Unable to load ${what}`, text: "Reload the page to try again." });
  }

  function countByPlant(rows) {
    const plants = new Map();
    for (const row of rows) {
      const code = row.location_code || "";
      const plant = plants.get(code) || { code, value: 0n, count: 0, missing: 0 };
      plant.count++;
      if (row.taxablePaise == null) plant.missing++;
      else plant.value += row.taxablePaise;
      plants.set(code, plant);
    }
    return [...plants.values()].sort((a, b) => a.missing - b.missing || (a.value > b.value ? -1 : Number(a.value < b.value)));
  }

  async function evidence(panel, row, api) {
    panel.innerHTML = UI.skeletonRows(2, "Loading evidence");
    try {
      const query = new URLSearchParams({ case_key: row.case_key, capability: row.action });
      let item;
      let cursor = 0;
      do {
        query.set("after_id", cursor);
        const page = await api.getJSON(`/api/ai/feed?${query}`);
        item = page.items.find((entry) => Date.parse(entry.occurred_at) === Date.parse(row.occurred_at) &&
          entry.subject?.ref === row.subject_ref);
        if (page.next_after_id != null && page.next_after_id <= cursor) throw new Error("Invalid feed cursor");
        cursor = page.next_after_id;
      } while (!item && cursor != null && panel.isConnected);
      if (!panel.isConnected) return;
      let card;
      if (item?.recommendation_id) {
        const result = await read((url) => api.getJSON(url), `/api/ai/cards/${encodeURIComponent(item.recommendation_id)}`);
        card = result.data;
      }
      const reason = item?.why || row.reason_text;
      panel.innerHTML = Why.card(card) || (reason ? Why.render({ reasons: [DashKit.text(reason)] }) :
        UI.emptyState({ title: "No evidence recorded", compact: true }));
    } catch (error) {
      panel.innerHTML = issue(error, "AI evidence");
    }
  }

  function decisionInsight(row) {
    const triggered = row.actor === "service:autopilot" ? "Autopilot" : row.actor_name || "Purchasing workflow";
    return UI.insight({ summary: [row.reason_text || "See the recorded evidence.", triggered, DashKit.dateTime(row.occurred_at)].join(" · "), details:
      `<div data-auto-evidence data-auto-case="${esc(row.case_key)}" data-auto-action="${esc(row.action)}"
        data-auto-at="${esc(row.occurred_at)}" data-auto-ref="${esc(row.subject_ref)}" data-auto-reason="${esc(row.reason_text)}"></div>` });
  }

  function bindEvidence(root, api) {
    root.querySelectorAll("[data-auto-evidence]").forEach((target) => {
      const insight = target.closest("details");
      insight.addEventListener("toggle", () => {
        if (!insight.open || target.dataset.loaded) return;
        target.dataset.loaded = "true";
        const data = target.dataset;
        void evidence(target, { case_key: data.autoCase, action: data.autoAction, occurred_at: data.autoAt,
          subject_ref: data.autoRef, reason_text: data.autoReason }, api);
      });
    });
  }

  function slot(span, body) {
    return `<div class="dash-slot" data-dash-span="${span}" style="--dash-span:${span}">${body}</div>`;
  }

  function link(target, label, css = "dash-text-link", current = false) {
    return `<a class="${css}" href="${esc(target)}"${current ? ' aria-current="page"' : ""}>${esc(label)}</a>`;
  }

  function subjectHref(row) {
    const target = subjects[row.subject_type];
    return target && Auth.can(...subjectPermissions[row.subject_type]) ? "#/" + target + "/" + encodeURIComponent(row.subject_ref) : "";
  }

  function loggedRow(row, trial, me) {
    return { record: row.subject_ref + (row.subject_type === "po" && row.subject_version ? " · v" + row.subject_version : ""),
      href: subjectHref(row), item: [actions[row.action], UI.placeName(row.location_code, row.location_name)].filter(Boolean).join(" · "),
      badge: trial ? "Would stop" : "Logged stop", tone: "info", at: row.occurred_at, priority: 3,
      nextStep: row.next_action?.label,
      reason: [row.reason_text, row.policy_revision == null ? "" : "Policy version " + row.policy_revision]
        .filter(Boolean).join(" · "), age: -1,
      owner: row.assignee_id != null && String(row.assignee_id) === String(me?.user_id) ? me.display_name : "", time: DashKit.dateTime(row.occurred_at),
      timeTitle: "First stop " + DashKit.dateTime(row.firstAt) + " · Last stop " + DashKit.dateTime(row.occurred_at), action: "Open record" };
  }

  function currentRow(row, today) {
    const due = dayKey(row.case?.due_at || row.due);
    const remaining = due ? daysBetween(today, due) : null;
    const overdue = row.case?.overdue || Boolean(due && due < today);
    const soon = !overdue && remaining != null && remaining <= 2;
    const age = row.age_days;
    return { record: row.ref, item: row.kind_title,
      href: ExceptionsView.recordLink(row), badge: overdue ? "Overdue" : "Open",
      tone: overdue ? "danger" : "info", priority: overdue ? 0 : soon ? 1 : 2, age: age ?? -1, at: row.since,
      reason: row.reason, nextStep: row.next_step, owner: row.case?.assignee_name || row.owner,
      time: overdue ? "Overdue" : due ? DashKit.date(due) : age == null ? "" : plural(age, "working day"),
      timeTone: overdue ? "danger" : soon ? "warning" : "neutral", timeTitle: due ? "Due " + DashKit.date(due) : "",
      action: "Review handoff" };
  }

  function purchaseRow(row) {
    const dispatch = row.event ? "Autopilot sent " + DashKit.date(dayKey(row.event.occurred_at)) :
      row.doc.touchless && row.doc.sent_at ? "Touchless order sent " + DashKit.date(dayKey(row.doc.sent_at)) :
        row.doc.sent_at ? "Sent " + DashKit.date(dayKey(row.doc.sent_at)) : row.doc.status.replaceAll("_", " ");
    return { record: row.subject_ref + (row.subject_version ? " · v" + row.subject_version : ""), href: subjectHref(row),
      item: row.doc.supplier, badge: dispatch, tone: row.doc.sent_at ? "success" : "info",
      reason: [row.doc.request_no || row.doc.rfq_no, UI.placeName(row.location_code, row.doc.ship_to_name), row.source.map((value) => value.replaceAll("_", " ")).join(", ")]
        .filter(Boolean).join(" · "), time: money(row.taxablePaise), timeTitle: "Value before GST", action: "View order" };
  }

  function reportHeader(filters, locations, facts, modeEntries, reportLink) {
    const supplierNames = new Map((facts?.orders || []).filter((doc) => doc.supplier && doc.supplier_code)
      .map((doc) => [doc.supplier_code, doc.supplier]));
    const select = (name, label, values, words = (value) => value) => {
      const selected = filters[name];
      const options = [...new Set([...values, selected].filter(Boolean).map(String))].sort();
      return UI.filterSelect({ label, name, options: [["", "All"], ...options.map((value) => [value, words(value)])],
        value: selected, places: name === "plant" });
    };
    const words = (value) => value.replaceAll("_", " ");
    const modeLinks = modes.map((name) => {
      const mode = name.toLowerCase();
      return link(reportLink("purchases", { mode, mine: "", reason: "", view: "", work: "", days: "", action: "" }), name,
        "dash-mode", mode === filters.mode);
    }).join("");
    const form = filters.mode === "replay" ? "" : `<form class="dash-header-form" data-report-filters>
      ${UI.filterDateField({ label: "From", name: "from", value: filters.from })}
      ${UI.filterDateField({ label: "To", name: "to", value: filters.to, max: businessToday() })}
      <label class="u-row"><input type="checkbox" name="mine" value="1"${filters.mine ? " checked" : ""}> Mine</label>
      <details${filters.supplier || filters.buyingRoute || filters.policy || filters.reason ? " open" : ""}>
      <summary class="dash-text-link">More filters</summary><div class="dash-header-form">
      ${select("plant", "Plant", locations.length ? locations : [...modeEntries.map((row) => row.location_code), ...(facts?.locations || [])])}
      ${select("supplier", "Supplier", [...modeEntries.flatMap(suppliers), ...supplierNames.keys()], (code) => supplierNames.get(code) || code)}
      ${select("buyingRoute", "Buying source", [...modeEntries.flatMap(routes), ...(facts?.orders || []).flatMap((doc) => doc.lines.map((line) => line.source))], words)}
      ${select("policy", "Policy version", modeEntries.map((row) => row.policy_revision))}
      ${select("reason", "Stop reason", modeEntries.filter((row) => row.decision === "stop" || row.evidence?.would_outcome === "stop")
        .map(stopReason).concat((facts?.current || []).map((row) => row.kind)), words)}
      </div></details></form>`;
    return `<header class="dash-header"><div><h1>Automated Purchasing Report</h1>
      <nav class="dash-filters" aria-label="Report mode">${modeLinks}</nav>
      ${filters.mine || filters.reason ? link(reportLink("stops", { mine: "", reason: "" }), "Clear stop filters") : ""}</div>${form}</header>`;
  }

  const durationBands = [
    ["0", "Same day", (days) => days === 0], ["1", "1 day", (days) => days === 1],
    ["2-7", "2–7 days", (days) => days >= 2 && days <= 7], ["8+", "8+ days", (days) => days >= 8],
  ];

  function actionOutcome(row) {
    if (row.decision === "trial") return row.evidence?.would_outcome === "allow" ? ["Would allow", "info"] : ["Would stop", "waiting"];
    if (row.decision === "stop") return ["Stopped", "blocked"];
    return row.phase === "sent" ? ["Sent", "done"] : ["Allowed", "info"];
  }

  function actionTable(entries, logError, logLoading) {
    const columns = [
      { key: "action", label: "Action", width: 235 },
      { key: "document", label: "Document" },
      { key: "outcome", label: "Outcome", width: 132 },
      { key: "date", label: "Date", width: 115 },
    ];
    const rows = entries.map((row, index) => {
      const [outcome, tone] = actionOutcome(row);
      const label = actions[row.action];
      return { key: index, values: { action: label, document: row.subject_ref, outcome, date: row.occurred_at },
        cells: { action: UI.recordButton(label), document: UI.documentNumber(row.subject_ref),
          outcome: UI.statusChip(outcome, tone), date: UI.tableText(UI.date(row.occurred_at)) } };
    });
    return `<div data-auto-actions>${logError ? issue(logError, "Autopilot actions") : ""}
      ${UI.dataTable({ label: "Automated actions", columns, rows, minWidth: 625, open: true,
        empty: logLoading ? "Loading automated actions" : "No automated actions" })}</div>`;
  }

  function report(entries, filters, me, kpi, locations, facts, logError, logLoading) {
    const trial = filters.mode === "trial";
    const inWindow = (row) => row.business_date >= filters.from && row.business_date <= filters.to;
    const inScope = (row) => inWindow(row) && (!filters.plant || row.location_code === filters.plant) &&
      (!filters.supplier || suppliers(row).includes(filters.supplier)) && (!filters.buyingRoute || routes(row).includes(filters.buyingRoute)) &&
      (!filters.policy || String(row.policy_revision) === filters.policy);
    const purchasingStops = stops(entries.filter((row) => inScope(row) && (trial
      ? row.decision === "trial" && row.evidence?.would_outcome === "stop"
      : row.decision === "stop")))
      .filter((row) => (!filters.mine || String(row.assignee_id) === String(me?.user_id)) &&
        (!filters.reason || stopReason(row) === filters.reason));
    const autoSends = new Map(firstSends(entries).map((row) => [row.subject_ref, row]));
    const purchases = (facts?.orders || []).map((doc) => {
      const event = autoSends.get(doc.id);
      const source = [...new Set(doc.lines.map((line) => line.source).filter(Boolean))];
      return { doc, event, source, subject_type: "po", subject_ref: doc.id, subject_version: doc.version,
        location_code: doc.ship_to, taxablePaise: paise(doc.taxable), createdAt: doc.created_at,
        days: daysBetween(facts.byRequest.get(doc.request_no)?.created_at, doc.created_at) };
    }).filter((row) => (!filters.supplier || row.doc.supplier_code === filters.supplier) &&
      (!filters.buyingRoute || row.source.includes(filters.buyingRoute)) &&
      (!filters.policy || String(row.event?.policy_revision) === filters.policy));
    const current = (facts?.current || []).filter((row) => (!filters.mine || row.mine) && (!filters.reason || row.kind === filters.reason));
    const durations = purchases.filter((row) => row.days != null);
    const plants = countByPlant(purchases);
    const missing = plants.reduce((sum, plant) => sum + plant.missing, 0);
    const value = plants.reduce((sum, plant) => sum + plant.value, 0n);
    const hrefFor = (tab, extras = {}) => href({ ...filters, tab, ...extras });
    const trialAllowed = trial ? entries.filter((row) => inScope(row) && row.decision === "trial" && row.evidence?.would_outcome === "allow") : [];
    const orderError = facts?.ordersError || (filters.policy ? logError : null);
    const orderLoading = facts?.ordersLoading || Boolean(filters.policy && logLoading);
    const stopsLoading = facts?.stopsLoading;
    const timeLoading = facts?.timeLoading || orderLoading;
    const valueKnown = !purchases.length ? !orderError && !orderLoading : missing < purchases.length;
    const liveTiles = [
      { label: "Purchase Orders", value: !purchases.length && (orderLoading || orderError) ? null : purchases.length,
        status: orderLoading ? "Loading order details" : orderError ? "Unable to load" : "", href: hrefFor("purchases", { view: "purchases" }) },
      { label: "Order Value", value: valueKnown ? money(value) : null, info: "Current order versions, before GST.",
        status: orderLoading ? "Loading order values" : missing ? "Missing order values" : orderError ? "Unable to load" : "",
        href: hrefFor("time", { view: "plants" }) },
      { label: "Logged Stops", value: !purchasingStops.length && (logLoading || logError) ? null : purchasingStops.length,
        status: logLoading ? "Loading log" : logError ? "Partial log" : "", href: hrefFor("stops", { work: "logged", view: "work" }) },
      { label: "Open Handoffs", value: !current.length && (stopsLoading || facts?.stopsError) ? null : current.length,
        info: "Current handoffs across all dates.", status: stopsLoading ? "Loading handoffs" :
          facts?.stopsError ? (current.length ? "Partial results" : "Unable to load") : "",
        href: hrefFor("stops", { work: "current", view: "work" }) },
    ];
    const trialTiles = [
      { label: "Trial Checks Allowed", value: !trialAllowed.length && (logLoading || logError) ? null : trialAllowed.length,
        status: logLoading ? "Loading log" : logError ? "Partial log" : "",
        href: hrefFor("purchases", { view: "purchases" }) },
      { label: "Trial Stops", value: !purchasingStops.length && (logLoading || logError) ? null : purchasingStops.length,
        status: logLoading ? "Loading log" : logError ? "Partial log" : "", href: hrefFor("stops", { work: "logged", view: "work" }) },
    ];
    const modeEntries = entries.filter((row) => trial === (row.decision === "trial"));
    const header = reportHeader(filters, locations, facts, modeEntries, hrefFor);
    const currentWork = current.map((row) => currentRow(row, businessToday()));
    const loggedWork = purchasingStops.map((row) => loggedRow(row, trial, me));
    const groups = [["all", "All", [...currentWork, ...loggedWork], facts?.stopsError || logError, stopsLoading || logLoading],
      ...(!trial ? [["current", "Open handoffs", currentWork, facts?.stopsError, stopsLoading]] : []),
      ["logged", trial ? "Trial stops" : "Logged stops", loggedWork, logError, logLoading]];
    const group = groups.find(([key]) => key === filters.work) || groups[0];
    const fullWork = filters.view === "work" || !filters.view && filters.tab === "stops";
    const sectionTabs = trial ? tabs.slice(0, 2) : tabs;
    const nav = `<nav class="dash-filters" aria-label="Report sections">
      ${link(hrefFor("purchases", { view: "", work: "", days: "", action: "" }), "Actions")}
      ${sectionTabs.map(([key, label]) => link(hrefFor(key, {
        view: { purchases: "purchases", stops: "work", time: "time" }[key], work: "", days: "", action: "",
      }), trial && key === "purchases" ? "Trial checks" : label)).join("")}</nav>`;
    const overviewLink = link(hrefFor("purchases", { view: "", work: "", days: "", action: "" }), "Back to report");
    const workControls = overviewLink + DashKit.filters({ label: "Filter work", items: groups.map(([key, label, rows]) => ({
      key, label, count: rows.length, active: key === group[0],
    })) });
    const work = DashKit.section({ title: "Stops and handoffs", controls: workControls,
      context: fullWork && group[0] !== "all" ? group[1] : "",
      body: `<div data-report-work aria-live="polite">${reportWork(filters, group, fullWork)}</div>` });

    const plantValue = (plant) => plant.missing < plant.count ? plant.value : null;
    const plantLink = (plant) => hrefFor("purchases", { plant: plant.code, unassigned: plant.code ? "" : "1", view: "purchases" });
    const timeError = orderError || facts?.timeError;
    const fullPurchases = filters.view === "purchases";
    const purchaseRows = trial ? trialAllowed.slice().reverse().filter((row) => !filters.action || row.action === filters.action).map((row) =>
      ({ record: row.subject_ref, href: subjectHref(row), item: actions[row.action], badge: "Would allow", tone: "info",
        reason: UI.placeName(row.location_code, row.location_name), time: DashKit.dateTime(row.occurred_at), action: "Open record" })) : purchases.map(purchaseRow);
    const purchaseSection = DashKit.section({ title: trial ? "Trial Checks" : "Purchase Orders",
      context: filters.action && trial ? actions[filters.action] : "", controls: fullPurchases ? overviewLink : nav,
      body: DashKit.workList({ rows: purchaseRows, limit: fullPurchases ? purchaseRows.length : 5,
        viewAllHref: fullPurchases ? "" : hrefFor("purchases", { view: "purchases" }), error: trial ? logError : orderError,
        empty: trial ? logLoading ? "Loading log…" : "No trial checks allowed."
          : orderLoading ? "Loading orders…" : "No purchase orders in this period." }) });
    const dispatches = purchases.slice(0, fullPurchases ? purchases.length : 5).filter((row) => row.event);
    const evidenceSection = dispatches.length ? DashKit.section({ title: "Dispatch evidence",
      body: `<ul class="dash-work-list">${dispatches.map(({ event }) => `<li class="dash-list-foot">
        <details><summary>${UI.documentNumber(event.subject_ref)} · ${esc(DashKit.dateTime(event.occurred_at))}</summary>${decisionInsight(event)}</details></li>`).join("")}</ul>` }) : "";
    const band = durationBands.find(([key]) => key === filters.days);
    const timeRows = durations.filter((row) => !band || band[2](row.days)).map((row) => ({
      record: row.subject_ref, item: row.doc.request_no, time: plural(row.days, "calendar day"),
      reason: "Order created " + DashKit.date(dayKey(row.createdAt)), href: subjectHref(row), action: "View order",
    }));
    const fullTime = filters.view === "time" || !filters.view && filters.tab === "time";
    const timeControls = `<nav class="dash-filters" aria-label="Order time">
      ${link(hrefFor("time", { days: "", view: "time" }), "All orders", "dash-mode", !band)}
      ${durationBands.map(([days, label, includes]) => link(hrefFor("time", { days, view: "time" }),
        label + " · " + durations.filter((row) => includes(row.days)).length, "dash-mode", band?.[0] === days)).join("")}</nav>`;
    const timeSection = DashKit.section({ title: "Requisition-to-Order Time", context: band?.[1] || "",
      controls: overviewLink + timeControls, body: DashKit.workList({ rows: timeRows, limit: fullTime ? timeRows.length : 5,
        viewAllHref: fullTime ? "" : hrefFor("time", { view: "time" }), error: timeError,
        empty: timeLoading ? "Loading requisition dates…" : "No orders have a linked requisition date in this period." }) });
    const plantsSection = DashKit.section({ title: "Order value by plant", controls: overviewLink,
      body: DashKit.workList({ error: orderError, rows: plants.map((plant) => ({ record: plural(plant.count, "order"),
        item: UI.placeName(plant.code) || "Unassigned plant", amount: money(plantValue(plant)), href: plantLink(plant),
        linkOnly: true, action: "View orders" })),
        empty: orderLoading ? "Loading order values…" : "No purchase order values in this period." }) });
    const touchless = kpi?.touchless?.pct != null ? DashKit.section({ title: "Touchless Requisitions",
      info: "Requisitions that reached an order without staff action, across all recorded dates.",
      body: DashKit.workList({ rows: [{ record: "Company-wide", item: plural(kpi.touchless.requests, "requisition"), time: kpi.touchless.pct + "%",
        href: Auth.can(...subjectPermissions.request) ? "#/requisitions" : "", linkOnly: true, action: "View requisitions" }] }) }) : "";
    let content;
    if (fullWork) content = slot(12, work);
    else if (fullPurchases) content = slot(12, purchaseSection) + (evidenceSection ? slot(12, evidenceSection) : "");
    else if (fullTime) content = slot(12, timeSection) + (touchless ? slot(12, touchless) : "");
    else if (filters.view === "plants") content = slot(12, plantsSection);
    else {
      const actionRows = modeEntries.filter((row) => inScope(row) && (!filters.mine || String(row.assignee_id) === String(me?.user_id)) &&
        (!filters.reason || stopReason(row) === filters.reason)).slice().reverse();
      const figures = (trial ? trialTiles : liveTiles).map((tile) => ({
        ...tile, value: tile.value == null ? "—" : UI.displayText(tile.value, { wholeMoney: true }), sub: tile.status || "",
      }));
      content = slot(12, UI.kpiStrip(figures, "Purchasing figures")) + slot(12, DashKit.section({
        title: "Automated actions", controls: nav, body: actionTable(actionRows, logError, logLoading),
      }));
      return { groups, header, actionRows, html: `<div class="dash-grid">${content}</div>` };
    }
    return { groups, header, html: `<div class="dash-grid">${content}</div>` };
  }

  function reportWork(filters, group, full) {
    const rows = [...group[2]].sort((a, b) => a.priority - b.priority || b.age - a.age ||
      (b.at || "").localeCompare(a.at || "") || a.record.localeCompare(b.record));
    return DashKit.workList({ rows, limit: full ? rows.length : 8, error: group[3],
      viewAllHref: full ? "" : href({ ...filters, tab: "stops", work: group[0], view: "work" }),
      empty: group[4] ? "Loading stops and handoffs…" : "No purchasing stops or handoffs match this filter." });
  }

  function open(params, target) {
    const [path, search] = target.slice(2).split("?");
    const [name, id] = path.split("/");
    const filters = Object.fromEntries(new URLSearchParams(search));
    if (id) filters.id = decodeURIComponent(id);
    if (typeof params.openRoute === "function") params.openRoute(name, filters);
    else if (typeof Router.resolve === "function") Router.go(name, filters);
    else Router.go(search ? `${path}/${search}` : path);
  }

  async function render(container, params = {}, refresh) {
    if (typeof DashKit === "undefined" && document.readyState === "loading") {
      await new Promise((resolve) => document.addEventListener("DOMContentLoaded", resolve, { once: true }));
      if (!container.isConnected) return;
    }
    const query = { ...Object.fromEntries(new URLSearchParams(params.id || "")), ...params };
    const mode = modes.some((name) => name.toLowerCase() === query.mode) ? query.mode : "live";
    const today = businessToday();
    const date = (value) => {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(value || "") || value > today) return false;
      const parsed = new Date(`${value}T00:00:00Z`);
      return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
    };
    const to = date(query.to) ? query.to : today;
    const api = params.api || API;
    const me = params.me || Auth.me;
    const locations = [...new Set((me?.locations || []).filter(Boolean))];
    const plant = !locations.length || locations.includes(query.plant) ? query.plant || "" : "";
    const filters = { mode, tab: tabs.some(([key]) => key === query.tab) ? query.tab : "purchases",
      from: date(query.from) && query.from <= to ? query.from : [businessDate(-29), to].sort()[0], to,
      plant, unassigned: !locations.length && !plant && query.unassigned === "1" ? "1" : "",
      mine: query.mine === "1" ? "1" : "", reason: query.reason || "", supplier: query.supplier || "",
      buyingRoute: query.buyingRoute || "", policy: query.policy || "",
      work: query.work || "", view: query.view || "", days: query.days || "", action: Object.hasOwn(actions, query.action) ? query.action : "" };
    const baseHeader = reportHeader(filters, locations, null, [], (tab, extras) => href({ ...filters, tab, ...extras }));
    if (!refresh) container.innerHTML = `<div class="dash-kit" data-automated-report-body><div data-report-head>${baseHeader}</div>
      <div data-report-content>${UI.loadingState(4, "Loading purchasing evidence…")}</div></div>`;
    const body = container.querySelector("[data-automated-report-body]");
    const head = body.querySelector("[data-report-head]");
    const output = body.querySelector("[data-report-content]");
    const token = body.reportRun = {};
    const current = () => body.isConnected && body.reportRun === token && refresh?.isCurrent() !== false;
    let groups = [];
    UI.bindFilterChips(output, (key) => {
      filters.work = key;
      Router.rememberFilters({ work: key });
      const group = groups.find(([name]) => name === key) || groups[0];
      if (!group) return;
      output.querySelector("[data-report-work]").innerHTML = reportWork(filters, group, true);
    });
    body.onclick = (event) => {
      if (DashKit.preview(event, body)) return;
      const anchor = event.target.closest('a[href^="#/"]');
      if (!anchor || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      open(params, anchor.getAttribute("href"));
    };
    const bindHead = () => {
      const form = head.querySelector("[data-report-filters]");
      if (!form) return;
      UI.bindFilters(form, {
        panel: output, read: () => {
          const values = UI.readFilterRange(form, { start: "from", end: "to", display: true });
          return values && { ...values, mine: values.mine || "" };
        },
        onChange: (next, state) => {
          Router.rememberFilters({ ...next, unassigned: null });
          return render(container, { ...params, ...Router.context.params, ...next, unassigned: "" }, state);
        },
      });
    };
    if (!refresh) bindHead();
    if (mode === "replay") {
      output.innerHTML = DashKit.section({ title: "Replay", body: DashKit.workList({ rows: [], empty: "Replay report not available yet" }) });
      return;
    }
    try {
      const live = mode === "live";
      const journalOnly = me?.permissions?.includes("admin.settings") &&
        !me.permissions.some((right) => ["rfq.create", "po.create", "po.send", "po.approve"].includes(right));
      const companyWide = live && !plant && !filters.unassigned && !locations.length && typeof ProcurementOverviewView !== "undefined" &&
        ProcurementOverviewView.roleFor(me) === "director";
      const requests = new Map();
      const get = (url) => {
        if (!requests.has(url)) requests.set(url, api.getJSON(url));
        return requests.get(url);
      };
      const workflow = live && !journalOnly;
      const facts = workflow ? { orders: [], byRequest: new Map(), current: [], locations: [],
        ordersLoading: true, timeLoading: true, stopsLoading: true } : null;
      let entries = [];
      let logLoading = true;
      let logError;
      let kpi = {};
      function paint() {
        if (!current()) return;
        const modeEntries = journalOnly ? entries.filter((row) => (row.decision === "trial") === (mode === "trial")) : [];
        const decisions = journalOnly ? modeEntries.filter((row) => row.phase === "decision" &&
          row.business_date >= filters.from && row.business_date <= filters.to && (!filters.plant || row.location_code === filters.plant) &&
          (!filters.supplier || suppliers(row).includes(filters.supplier)) && (!filters.buyingRoute || routes(row).includes(filters.buyingRoute)) &&
          (!filters.policy || String(row.policy_revision) === filters.policy) && (!filters.reason || stopReason(row) === filters.reason) &&
          (!filters.mine || String(row.assignee_id) === String(me.user_id))).reverse() : [];
        const rendered = journalOnly ? {
          groups: [], actionRows: decisions,
          header: reportHeader(filters, locations, null, modeEntries, (tab, extras) => href({ ...filters, tab, ...extras })),
          html: DashKit.section({ title: "Automated actions", body: actionTable(decisions, logError, logLoading) }),
        } : report(entries, filters, me, kpi.data, locations, facts, logError, logLoading);
        groups = rendered.groups;
        if (!head.contains(document.activeElement) && head.innerHTML !== rendered.header) {
          head.innerHTML = rendered.header;
          bindHead();
        }
        output.innerHTML = rendered.html + (kpi.error ? issue(kpi.error, "touchless purchasing") : "");
        const table = output.querySelector("[data-auto-actions]");
        bindEvidence(output, api);
        if (table) UI.bindTable(table, { onOpen: (key, opener) => {
          const row = rendered.actionRows[Number(key)];
          if (!row) return;
          const options = { id: "autoAction", title: actions[row.action], number: row.subject_ref, href: subjectHref(row),
            status: UI.statusChip(...actionOutcome(row)),
            owner: row.assignee_name || (String(row.assignee_id) === String(me?.user_id) ? me?.display_name : ""),
            nextStep: row.next_action?.label || "Review recorded evidence",
            amount: check(row, "over_limit_po")?.taxable == null ? "" : UI.money(check(row, "over_limit_po").taxable, true),
            facets: [["Date", UI.date(row.occurred_at)], ["Plant", UI.placeText(row.location_code, row.location_name)]],
            items: "", insight: decisionInsight(row),
            activity: [{ title: actionOutcome(row)[0], date: row.occurred_at, detail: actions[row.action] }],
          };
          const preview = UI.openPreview(body, options, { opener });
          bindEvidence(preview, api);
          if (!options.href || !Auth.can("track.view")) return;
          void TrackView.previewData(row.subject_ref).then((data) => {
            if (!preview.isConnected || preview.querySelector("details[open]")) return;
            UI.refreshPanel(preview, { ...options, owner: options.owner || data.owner, amount: options.amount || data.amount,
              facets: [...new Map([...(data.facets || []), ...options.facets])], items: data.items,
              activity: data.activity.length ? data.activity : options.activity });
            TrackView.bindItems(preview);
            bindEvidence(preview, api);
          }).catch((error) => {
            if (preview.isConnected) preview.querySelector(".suite-side-body").insertAdjacentHTML("afterbegin",
              UI.recordEmpty(error?.status === 403 ? "Document details are restricted." : "Document details could not load."));
          });
        } });
      }
      function publish(next) {
        Object.assign(facts, next);
        paint();
      }

      const log = readLog(api, (page, more) => {
        entries = page.filter((row) => (!locations.length || locations.includes(row.location_code)) &&
          (!filters.unassigned || !row.location_code));
        logLoading = more;
        paint();
      }, current).catch((error) => {
        logLoading = false;
        logError = error;
        paint();
      });
      const measures = companyWide ? read(get, "/api/kpis").then((data) => { kpi = data; paint(); }) : null;
      if (!workflow) {
        await log;
        return;
      }
      const orders = read(get, "/api/purchase-orders");
      const exceptions = read(get, "/api/exceptions");
      const rfqs = read(get, "/api/rfqs");
      const requestIndex = read(get, "/api/requisitions");
      const rfqDetails = (ids) => details(get, "rfqs", ids, 12);
      const quotations = rfqs.then(({ data }) => {
        if (current()) return rfqDetails((data || [])
          .filter((row) => row.waiting_to_send || row.status === "award_proposed").map((row) => row.id));
      });
      const purchaseDetails = orders.then(async (list) => {
        const records = orderWindow(list, filters, locations);
        publish({ orders: records.filter((row) => row.request_no).map((row) => ({ ...row, lines: [] })),
          locations: (list.data || []).map((row) => row.ship_to), ordersError: list.error });
        if (!current()) return;
        const docs = await details(get, "purchase-orders", records.map((row) => row.id), 16);
        const provided = new Set(docs.rows.map((row) => row.id));
        const known = [...docs.rows.filter((row) => row.request_no || row.rfq_no),
          ...records.filter((row) => row.request_no && !provided.has(row.id)).map((row) => ({ ...row, lines: [] }))];
        publish({ orders: known, ordersLoading: false, ordersError: list.error || docs.error });
      });
      const requestDates = Promise.all([orders, requestIndex]).then(async ([list, requests]) => {
        const byRequest = new Map((requests.data || []).map((row) => [row.id, row]));
        const missing = orderWindow(list, filters, locations).map((row) => row.request_no)
          .filter((ref) => ref && !byRequest.get(ref)?.created_at);
        if (!current()) return;
        const docs = await details(get, "requisitions", [...new Set(missing)], 12);
        for (const row of docs.rows) byRequest.set(row.id, row);
        publish({ byRequest, timeLoading: false, timeError: docs.error });
      });
      const work = Promise.all([orders, exceptions, rfqs]).then(async ([list, stops, quotes]) => {
        if (current()) publish(await handoffs(get, filters, locations, list, stops, quotes, rfqDetails, publish));
      });
      await Promise.all([log, measures, purchaseDetails, requestDates, work, quotations]);
    } catch (error) {
      if (current()) output.innerHTML = issue(error, "purchasing evidence");
    }
  }

  function summaryCard(figures, dates) {
    const report = Auth.can("rfq.create", "po.create", "po.send", "po.approve")
      ? `<a class="btn btn-sm" href="#/automated-report?from=${dates.get("start")}&amp;to=${dates.get("end")}">Full report</a>` : "";
    return UI.card({ title: "Automated purchasing", actions: report, body: figures.orders ? UI.statStrip([
      { label: "Hands-off orders", value: figures.touchless }, { label: "Issued order value", value: UI.wholeMoney(figures.touchless_value) },
      { label: "Orders placed", value: figures.orders },
    ]) : UI.recordEmpty("No data yet") });
  }

  return { render, readLog, stops, paise, money, read, details, dayKey, openStops, rfqWork, summaryCard };
})();

{
  const register = () => { if (typeof Router.optionalView !== "function") Router.routes["automated-report"] = AutomatedReportView; };
  if (typeof Router !== "undefined") register();
  else document.addEventListener("DOMContentLoaded", register, { once: true });
}
