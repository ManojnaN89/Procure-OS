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
  const modes = ["Live", "Replay", "Trial"];
  const tabs = [["purchases", "Purchases"], ["stops", "Stops"], ["time", "Time and money"]];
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
    if (error?.status === 403) return UI.noAccess({ what, error });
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

  async function evidence(button, api) {
    const panel = button.nextElementSibling;
    panel.hidden = !panel.hidden;
    button.setAttribute("aria-expanded", String(!panel.hidden));
    if (panel.hidden || panel.dataset.loaded) return;
    panel.innerHTML = UI.loadingState(2, "Loading case evidence…");
    try {
      const query = new URLSearchParams({ case_key: button.dataset.case, capability: button.dataset.action });
      let item;
      let cursor = 0;
      do {
        query.set("after_id", cursor);
        const page = await api.getJSON(`/api/ai/feed?${query}`);
        item = page.items.find((row) => Date.parse(row.occurred_at) === Date.parse(button.dataset.at) && row.subject?.ref === button.dataset.ref);
        if (page.next_after_id != null && page.next_after_id <= cursor) throw new Error("Invalid feed cursor");
        cursor = page.next_after_id;
      } while (!item && cursor != null);
      let card;
      if (item?.recommendation_id) {
        const result = await read((url) => api.getJSON(url), `/api/ai/cards/${encodeURIComponent(item.recommendation_id)}`);
        card = result.data;
      }
      panel.innerHTML = Why.card(card) || (item?.why
        ? Why.render({ reasons: [DashKit.text(item.why)] })
        : `<div class="cell-muted">No explanation recorded</div>`);
      panel.dataset.loaded = "true";
    } catch (error) {
      panel.innerHTML = issue(error, "AI evidence");
    }
  }

  function why(row) {
    return `<button type="button" class="dash-button" data-case="${esc(row.case_key)}" data-action="${esc(row.action)}"
      data-at="${esc(row.occurred_at)}" data-ref="${esc(row.subject_ref)}" aria-expanded="false">Why?</button><div hidden></div>`;
  }

  function slot(span, body) {
    return `<div class="dash-slot" data-dash-span="${span}" style="--dash-span:${span}">${body}</div>`;
  }

  function link(target, label, css = "dash-text-link", current = false) {
    return `<a class="${css}" href="${esc(target)}"${current ? ' aria-current="page"' : ""}>${esc(label)}</a>`;
  }

  function subjectHref(row) {
    const target = subjects[row.subject_type];
    return target ? "#/" + target + "/" + encodeURIComponent(row.subject_ref) : "";
  }

  function loggedRow(row, trial, me) {
    return { record: row.subject_ref + (row.subject_type === "po" && row.subject_version ? " · v" + row.subject_version : ""),
      href: subjectHref(row), item: [actions[row.action], row.location_code].filter(Boolean).join(" · "),
      badge: trial ? "Would stop" : "Logged stop", tone: "info", at: row.occurred_at, priority: 3,
      reason: [row.reason_text, row.next_action?.label, row.policy_revision == null ? "" : "Policy v" + row.policy_revision]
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
      href: row.link.startsWith("#/") ? row.link : "#/exceptions", badge: overdue ? "Overdue" : "Open handoff",
      tone: overdue ? "danger" : "info", priority: overdue ? 0 : soon ? 1 : 2, age: age ?? -1, at: row.since,
      reason: [row.reason, row.next_step].filter(Boolean).join(" · "), owner: row.case?.assignee_name || row.owner,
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
      reason: [row.doc.request_no || row.doc.rfq_no, row.location_code, row.source.map((value) => value.replaceAll("_", " ")).join(", ")]
        .filter(Boolean).join(" · "), time: money(row.taxablePaise), timeTitle: "Value before GST", action: "View order" };
  }

  function reportHeader(filters, locations, facts, modeEntries, reportLink) {
    const select = (name, label, values, words = (value) => value) => {
      const selected = filters[name];
      const options = [...new Set([...values, selected].filter(Boolean).map(String))].sort();
      return `<label>${label}<select name="${name}"><option value="">All</option>${options.map((value) =>
        `<option value="${esc(value)}"${value === selected ? " selected" : ""}>${esc(words(value))}</option>`).join("")}</select></label>`;
    };
    const words = (value) => value.replaceAll("_", " ");
    const modeLinks = modes.map((name) => {
      const mode = name.toLowerCase();
      return link(reportLink("purchases", { mode, mine: "", reason: "", view: "", work: "", days: "", action: "" }), name,
        mode === filters.mode ? "dash-button" : "dash-text-link", mode === filters.mode);
    }).join("");
    const form = filters.mode === "replay" ? "" : `<form class="dash-header-form" data-report-filters>
      <label class="field">From<input type="date" name="from" value="${esc(filters.from)}" required></label>
      <label class="field">To<input type="date" name="to" value="${esc(filters.to)}" max="${esc(businessToday())}" required></label>
      <button type="submit" class="dash-button">Apply</button>
      <details${filters.supplier || filters.buyingRoute || filters.policy || filters.reason ? " open" : ""}>
      <summary class="dash-text-link">More filters</summary><div class="dash-header-form">
      ${select("plant", "Plant", locations.length ? locations : [...modeEntries.map((row) => row.location_code), ...(facts?.locations || [])])}
      ${select("supplier", "Supplier", [...modeEntries.flatMap(suppliers), ...(facts?.orders || []).map((doc) => doc.supplier_code)])}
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

  function pointsBy(rows, keyOf, labelOf, target, tone) {
    const counts = new Map();
    for (const row of rows) {
      const key = keyOf(row);
      if (key) counts.set(key, (counts.get(key) || 0) + 1);
    }
    return [...counts].sort((a, b) => b[1] - a[1]).map(([key, count]) =>
      ({ label: labelOf(key), size: count, href: target(key), tone }));
  }

  function observedWeek(rows, dateOf, { from, to }, error) {
    const start = Date.parse(to) - 6 * 86400000;
    if (error || Date.parse(from) > start) return undefined;
    return Array.from({ length: 7 }, (_, index) => {
      const day = new Date(start + index * 86400000).toISOString().slice(0, 10);
      return rows.filter((row) => dateOf(row) === day).length;
    });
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
    const average = durations.length ? (durations.reduce((sum, row) => sum + row.days, 0) / durations.length).toFixed(1) : null;
    const plants = countByPlant(purchases);
    const missing = plants.reduce((sum, plant) => sum + plant.missing, 0);
    const value = plants.reduce((sum, plant) => sum + plant.value, 0n);
    const link = (tab, extras = {}) => href({ ...filters, tab, ...extras });
    const trialAllowed = trial ? entries.filter((row) => inScope(row) && row.decision === "trial" && row.evidence?.would_outcome === "allow") : [];
    const orderError = facts?.ordersError || (filters.policy ? logError : null);
    const orderLoading = facts?.ordersLoading || Boolean(filters.policy && logLoading);
    const stopsLoading = facts?.stopsLoading;
    const timeLoading = facts?.timeLoading || orderLoading;
    const valueKnown = !purchases.length ? !orderError && !orderLoading : missing < purchases.length;
    const observed = average != null ? "Average " + average + " days" : "";
    const liveTiles = [
      { label: "Purchase Orders", value: !purchases.length && (orderLoading || orderError) ? null : purchases.length,
        status: orderLoading ? "Loading order details" : orderError ? "Unable to load" : "", href: link("purchases", { view: "purchases" }),
        history: observedWeek(purchases, (row) => dayKey(row.createdAt), filters, orderError || orderLoading) },
      { label: "Order Value", value: valueKnown ? money(value) : null, info: "Current order versions, before GST.",
        status: orderLoading ? "Loading order values" : missing ? "Missing order values" : orderError ? "Unable to load" : "",
        href: link("time", { view: "plants" }) },
      { label: "Logged Stops", value: !purchasingStops.length && (logLoading || logError) ? null : purchasingStops.length,
        status: logLoading ? "Loading log" : logError ? "Partial log" : "", href: link("stops", { work: "logged", view: "work" }),
        history: observedWeek(purchasingStops, (row) => row.business_date, filters, logError || logLoading) },
      { label: "Open Handoffs", value: !current.length && (stopsLoading || facts?.stopsError) ? null : current.length,
        info: "Current handoffs across all dates.", status: stopsLoading ? "Loading handoffs" :
          facts?.stopsError ? (current.length ? "Partial results" : "Unable to load") : "",
        href: link("stops", { work: "current", view: "work" }) },
    ];
    const trialTiles = [
      { label: "Trial Checks Allowed", value: !trialAllowed.length && (logLoading || logError) ? null : trialAllowed.length,
        status: logLoading ? "Loading log" : logError ? "Partial log" : "",
        href: link("purchases", { view: "purchases" }), history: observedWeek(trialAllowed, (row) => row.business_date, filters, logError || logLoading) },
      { label: "Trial Stops", value: !purchasingStops.length && (logLoading || logError) ? null : purchasingStops.length,
        status: logLoading ? "Loading log" : logError ? "Partial log" : "", href: link("stops", { work: "logged", view: "work" }),
        history: observedWeek(purchasingStops, (row) => row.business_date, filters, logError || logLoading) },
    ];
    const modeEntries = entries.filter((row) => trial === (row.decision === "trial"));
    const header = reportHeader(filters, locations, facts, modeEntries, link);
    const currentWork = current.map((row) => currentRow(row, businessToday()));
    const loggedWork = purchasingStops.map((row) => loggedRow(row, trial, me));
    const groups = [["all", "All", [...currentWork, ...loggedWork], facts?.stopsError || logError, stopsLoading || logLoading],
      ...(!trial ? [["current", "Open handoffs", currentWork, facts?.stopsError, stopsLoading]] : []),
      ["logged", trial ? "Trial stops" : "Logged stops", loggedWork, logError, logLoading]];
    const group = groups.find(([key]) => key === filters.work) || groups[0];
    const fullWork = filters.view === "work";
    const sectionTabs = trial ? tabs.slice(0, 2) : tabs;
    const nav = `<nav class="dash-filters" aria-label="Report sections">${sectionTabs.map(([key, label]) =>
      `<a class="${filters.tab === key ? "dash-button" : "dash-text-link"}" href="${esc(link(key, { view: "", work: "", days: "", action: "" }))}"
        ${filters.tab === key ? 'aria-current="page"' : ""}>${esc(label)}</a>`).join("")}</nav>`;
    const overviewLink = `<a class="dash-text-link" href="${esc(link(filters.tab, { view: "", days: "", action: "" }))}">Back to report</a>`;
    const workControls = fullWork ? overviewLink : DashKit.filters({ label: "Filter work", items: groups.map(([key, label, rows]) => ({
      key, label, count: rows.length, active: key === group[0],
    })) });
    const work = DashKit.section({ title: "Needs You Now", emphasis: true, controls: workControls,
      context: fullWork && group[0] !== "all" ? group[1] : "",
      body: `<div data-report-work aria-live="polite">${reportWork(filters, group, fullWork)}</div>` });

    const plantValue = (plant) => plant.missing < plant.count ? plant.value : null;
    const plantPoint = (plant) => ({ label: plant.code || "Unassigned plant", size: plantValue(plant) == null ? null : Number(plant.value) / 100,
      text: money(plantValue(plant)),
      href: link("purchases", { plant: plant.code, unassigned: plant.code ? "" : "1", view: "purchases" }) });
    const timeError = orderError || facts?.timeError;
    const charts = trial ? [
      DashKit.chart({ title: "Trial Checks Allowed",
        axis: "Checks", error: logError, empty: logLoading ? "Loading log…" : "No trial checks would have proceeded in this period.",
        points: pointsBy(trialAllowed, (row) => row.action, (key) => actions[key],
          (action) => link("purchases", { view: "purchases", action }), "info") }),
      DashKit.chart({ title: "Trial Stops by Reason",
        axis: "Stops", error: logError, empty: logLoading ? "Loading log…" : "No trial stops in this period.",
        points: pointsBy(purchasingStops, stopReason, (reason) => reason.replaceAll("_", " "),
          (reason) => link("stops", { view: "work", work: "logged", reason })) }),
    ] : [
      DashKit.chart({ title: "Order Value by Plant",
        axis: "Value before GST (₹)", points: plants.map(plantPoint), error: orderError,
        empty: orderLoading ? "Loading order values…" : undefined }),
      DashKit.chart({ title: "Requisition-to-Order Time", context: observed,
        info: "Calendar days between requisition and order creation.",
        axis: "Linked orders", orientation: "column", error: timeError,
        empty: timeLoading ? "Loading requisition dates…" : undefined,
        points: (timeError || timeLoading) && !durations.length ? [] :
          durationBands.map(([days, label, includes]) => ({ label, size: durations.filter((row) => includes(row.days)).length,
            tone: "info", href: link("time", { view: "time", days }) })) }),
    ];

    const fullPurchases = filters.view === "purchases";
    const purchaseRows = trial ? trialAllowed.slice().reverse().filter((row) => !filters.action || row.action === filters.action).map((row) =>
      ({ record: row.subject_ref, href: subjectHref(row), item: actions[row.action], badge: "Would allow", tone: "info",
        reason: row.location_code, time: DashKit.dateTime(row.occurred_at), action: "Open record" })) : purchases.map(purchaseRow);
    const purchaseSection = DashKit.section({ title: trial ? "Trial Checks" : "Purchase Orders",
      context: filters.action && trial ? actions[filters.action] : "", controls: fullPurchases ? overviewLink : nav,
      body: DashKit.workList({ rows: purchaseRows, limit: fullPurchases ? purchaseRows.length : 5,
        viewAllHref: fullPurchases ? "" : link("purchases", { view: "purchases" }), error: trial ? logError : orderError,
        empty: trial ? logLoading ? "Loading log…" : "No trial checks allowed."
          : orderLoading ? "Loading orders…" : "No purchase orders in this period." }) });
    const dispatches = purchases.slice(0, fullPurchases ? purchases.length : 5).filter((row) => row.event);
    const evidenceSection = dispatches.length ? DashKit.section({ title: "Dispatch evidence",
      body: `<ul class="dash-work-list">${dispatches.map(({ event }) => `<li class="dash-list-foot">
        <details><summary>${esc(event.subject_ref)} · ${esc(DashKit.dateTime(event.occurred_at))}</summary>${why(event)}</details></li>`).join("")}</ul>` }) : "";
    const band = durationBands.find(([key]) => key === filters.days);
    const timeRows = durations.filter((row) => !band || band[2](row.days)).map((row) => ({
      record: row.subject_ref, item: row.doc.request_no, time: plural(row.days, "calendar day"),
      reason: "Order created " + DashKit.date(dayKey(row.createdAt)), href: subjectHref(row), action: "View order",
    }));
    const fullTime = filters.view === "time";
    const timeSection = DashKit.section({ title: "Requisition-to-Order Time", context: band?.[1] || "",
      controls: fullTime ? overviewLink : nav, body: DashKit.workList({ rows: timeRows, limit: fullTime ? timeRows.length : 5,
        viewAllHref: fullTime ? "" : link("time", { view: "time" }), error: timeError,
        empty: timeLoading ? "Loading requisition dates…" : "No orders have a linked requisition date in this period." }) });
    const plantsSection = DashKit.section({ title: "Order value by plant", controls: overviewLink,
      body: DashKit.workList({ error: orderError, rows: plants.map((plant) => ({ record: plant.code || "Unassigned plant",
        item: plural(plant.count, "order"), time: money(plantValue(plant)), href: plantPoint(plant).href, action: "View orders" })),
        empty: orderLoading ? "Loading order values…" : "No purchase order values in this period." }) });
    const touchless = kpi?.touchless?.pct != null ? DashKit.section({ title: "Touchless Requisitions",
      info: "Requisitions that reached an order without staff action, across all recorded dates.",
      body: DashKit.workList({ rows: [{ record: "Company-wide", item: plural(kpi.touchless.requests, "requisition"), time: kpi.touchless.pct + "%",
        href: "#/requisitions", action: "View requisitions" }] }) }) : "";
    let content;
    if (fullWork) content = slot(12, work);
    else if (fullPurchases) content = slot(12, purchaseSection) + (evidenceSection ? slot(12, evidenceSection) : "");
    else if (fullTime) content = slot(12, timeSection);
    else if (filters.view === "plants") content = slot(12, plantsSection);
    else {
      const icons = ["orders", "source", "attention", "quotes"];
      content = (trial ? trialTiles : liveTiles).map((tile, index) =>
        slot(3, DashKit.tile({ ...tile, tint: index + 1, symbol: icons[index] }))).join("") +
        slot(12, work) + charts.map((body) => slot(6, body)).join("") +
        (filters.tab === "time" && !trial ? slot(12, timeSection) + (touchless ? slot(12, touchless) : "") :
          slot(12, purchaseSection) + (evidenceSection ? slot(12, evidenceSection) : ""));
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

  async function render(container, params = {}) {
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
    container.innerHTML = `<div class="dash-kit" data-automated-report-body><div data-report-head>${baseHeader}</div>
      <div data-report-content>${UI.loadingState(4, "Loading purchasing evidence…")}</div></div>`;
    const body = container.querySelector("[data-automated-report-body]");
    const head = body.querySelector("[data-report-head]");
    const output = body.querySelector("[data-report-content]");
    let groups = [];
    body.addEventListener("click", (event) => {
      const filter = event.target.closest("[data-dash-filter]");
      if (filter) {
        const group = groups.find(([key]) => key === filter.dataset.dashFilter) || groups[0];
        if (!group) return;
        filters.work = group[0];
        body.querySelectorAll("[data-dash-filter]").forEach((button) => button.setAttribute("aria-pressed", String(button === filter)));
        body.querySelector("[data-report-work]").innerHTML = reportWork(filters, group, false);
        return;
      }
      const explanation = event.target.closest("button[data-case]");
      if (explanation) {
        evidence(explanation, api);
        return;
      }
      if (event.target.closest("button, input, select, summary")) return;
      const anchor = event.target.closest('a[href^="#/"]') || event.target.closest("[data-dash-row]")?.querySelector('a[href^="#/"]');
      if (!anchor || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      open(params, anchor.getAttribute("href"));
    });
    body.addEventListener("submit", (event) => {
      if (!event.target.matches("[data-report-filters]")) return;
      event.preventDefault();
      const next = Object.fromEntries(new FormData(event.target));
      if (next.from > next.to) {
        UI.toast("Choose a start date on or before the end date.", "warning");
        return;
      }
      open(params, href({ ...filters, ...next, unassigned: "" }));
    });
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
        if (!body.isConnected) return;
        const modeEntries = journalOnly ? entries.filter((row) => (row.decision === "trial") === (mode === "trial")) : [];
        const decisions = journalOnly ? modeEntries.filter((row) => row.phase === "decision" &&
          row.business_date >= filters.from && row.business_date <= filters.to && (!filters.plant || row.location_code === filters.plant) &&
          (!filters.supplier || suppliers(row).includes(filters.supplier)) && (!filters.buyingRoute || routes(row).includes(filters.buyingRoute)) &&
          (!filters.policy || String(row.policy_revision) === filters.policy) && (!filters.reason || stopReason(row) === filters.reason) &&
          (!filters.mine || String(row.assignee_id) === String(me.user_id))).reverse() : [];
        const rendered = journalOnly ? {
          groups: [],
          header: reportHeader(filters, locations, null, modeEntries, (tab, extras) => href({ ...filters, tab, ...extras })),
          html: (logLoading ? '<p class="dash-empty" role="status">Loading decision log…</p>' : "") +
            (logError ? issue(logError, "Autopilot decisions") : "") +
            (decisions.length || !logLoading && !logError ? AutopilotUI.logReport(decisions) : ""),
        } : report(entries, filters, me, kpi.data, locations, facts, logError, logLoading);
        groups = rendered.groups;
        if (!head.contains(document.activeElement) && head.innerHTML !== rendered.header) head.innerHTML = rendered.header;
        output.innerHTML = rendered.html + (kpi.error ? issue(kpi.error, "the touchless purchasing measure") : "");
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
      }, () => body.isConnected).catch((error) => {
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
        if (body.isConnected) return rfqDetails((data || [])
          .filter((row) => row.waiting_to_send || row.status === "award_proposed").map((row) => row.id));
      });
      const purchaseDetails = orders.then(async (list) => {
        const records = orderWindow(list, filters, locations);
        publish({ orders: records.filter((row) => row.request_no).map((row) => ({ ...row, lines: [] })),
          locations: (list.data || []).map((row) => row.ship_to), ordersError: list.error });
        if (!body.isConnected) return;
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
        if (!body.isConnected) return;
        const docs = await details(get, "requisitions", [...new Set(missing)], 12);
        for (const row of docs.rows) byRequest.set(row.id, row);
        publish({ byRequest, timeLoading: false, timeError: docs.error });
      });
      const current = Promise.all([orders, exceptions, rfqs]).then(async ([list, stops, quotes]) => {
        if (body.isConnected) publish(await handoffs(get, filters, locations, list, stops, quotes, rfqDetails, publish));
      });
      await Promise.all([log, measures, purchaseDetails, requestDates, current, quotations]);
    } catch (error) {
      if (body.isConnected) output.innerHTML = issue(error, "purchasing evidence");
    }
  }

  return { render, readLog, stops, paise, money, read, details, dayKey, openStops, rfqWork };
})();

{
  const register = () => { if (typeof Router.optionalView !== "function") Router.routes["automated-report"] = AutomatedReportView; };
  if (typeof Router !== "undefined") register();
  else document.addEventListener("DOMContentLoaded", register, { once: true });
}
