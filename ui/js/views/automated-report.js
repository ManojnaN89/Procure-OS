/** Read-only purchasing results from the scoped Autopilot evidence. */
const AutomatedReportView = (() => {
  const route = "automated-report";
  const esc = escapeHtml;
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

  async function details(getJSON, path, records) {
    const rows = [];
    let error;
    for (let start = 0; start < records.length; start += 8) {
      const batch = await Promise.all(records.slice(start, start + 8).map((id) => read(getJSON, `/api/${path}/${encodeURIComponent(id)}`)));
      for (const result of batch) {
        if (result.data) rows.push(result.data);
        else error ||= result.error;
      }
    }
    return { rows, error };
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
    return Number.isNaN(time.valueOf()) ? "" : new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(time);
  }

  function daysBetween(start, end) {
    const from = dayKey(start);
    const to = dayKey(end);
    if (!from || !to || from > to) return null;
    return (Date.parse(to) - Date.parse(from)) / 86400000;
  }

  async function workflow(api, filters, locations, orderList, exceptions, rfqList) {
    const get = (url) => api.getJSON(url);
    const matchesPlant = (place) => inPlants(filters.plant, locations, place);
    const records = (orderList.data || []).filter((row) => matchesPlant(row.ship_to) && (!filters.unassigned || !row.ship_to) && row.status !== "cancelled" &&
      dayKey(row.created_at) >= filters.from && dayKey(row.created_at) <= filters.to);
    const cases = (exceptions.data?.rows || []).filter((row) => buyingStops.has(row.kind));
    const needsPlant = Boolean(filters.plant || locations.length);
    const caseRefs = (path) => needsPlant ? cases.filter((row) => row.link.startsWith("#/" + path + "/"))
      .map((row) => row.ref.split("/")[0]) : [];
    const requestRefs = [...new Set([...records.map((row) => row.request_no).filter(Boolean),
      ...caseRefs("requisitions")])];
    const rfqCandidates = new Map((rfqList.data || []).filter((row) =>
      ["draft", "sent", "award_proposed"].includes(row.status)).map((row) => [row.id, row]));
    const [orders, requests, rfqs] = await Promise.all([
      details(get, "purchase-orders", records.map((row) => row.id)),
      details(get, "requisitions", requestRefs),
      details(get, "rfqs", [...new Set([...rfqCandidates.keys(), ...caseRefs("rfqs")])]),
    ]);
    const plants = new Map([...(orderList.data || []).map((row) => [row.id, row.ship_to]),
      ...requests.rows.map((row) => [row.id, row.ship_to]), ...rfqs.rows.map((row) => [row.id, row.delivery_location])]);
    const byRequest = new Map(requests.rows.map((row) => [row.id, row]));
    const linkedOrders = orders.rows.filter((doc) => doc.request_no || doc.rfq_no);
    const current = openStops(cases, (place) => matchesPlant(place) && (!filters.unassigned || !place), plants);
    for (const doc of rfqs.rows.filter((row) => matchesPlant(row.delivery_location) && (!filters.unassigned || !row.delivery_location))) {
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
    return { orders: linkedOrders, byRequest, current, locations: (orderList.data || []).map((row) => row.ship_to),
      ordersError: orderList.error || orders.error,
      stopsError: exceptions.error || rfqList.error || rfqs.error || (needsPlant && (orderList.error || requests.error)),
      timeError: requests.error };
  }

  async function readLog(api) {
    const entries = [];
    let cursor = 0;
    do {
      const page = await api.getJSON(`/api/autopilot/log?limit=200&after_id=${cursor}`);
      entries.push(...page.entries);
      if (page.next_after_id != null && page.next_after_id <= cursor) throw new Error("Invalid log cursor");
      cursor = page.next_after_id;
    } while (cursor != null);
    return entries.filter((entry) => Object.hasOwn(actions, entry.action));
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
    const parts = /^(-?)(\d+)(?:\.(\d{1,2}))?$/.exec(String(value));
    if (!parts) return null;
    const [, sign, whole, fraction = ""] = parts;
    return BigInt(`${sign}${whole}${fraction.padEnd(2, "0")}`);
  }

  function money(value) {
    if (value == null) return "—";
    const absolute = value < 0n ? -value : value;
    const whole = (absolute / 100n).toLocaleString(AppConfig.currencyLocale);
    const fraction = String(absolute % 100n).padStart(2, "0");
    return `${value < 0n ? "−" : ""}${AppConfig.currencySymbol}${whole}.${fraction}`;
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
      panel.innerHTML = item?.why
        ? `<p class="cell-muted">${esc(tidyMoney(item.why))}</p>`
        : `<p class="cell-muted">No AI explanation was recorded for this event.</p>`;
      panel.dataset.loaded = "true";
    } catch (error) {
      panel.innerHTML = issue(error, "AI evidence");
    }
  }

  function why(row) {
    return `<button type="button" class="btn btn-sm" data-case="${esc(row.case_key)}" data-action="${esc(row.action)}"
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

  function loggedRow(row, trial) {
    return { record: row.subject_ref + (row.subject_type === "po" && row.subject_version ? " · v" + row.subject_version : ""),
      href: subjectHref(row), item: [actions[row.action], row.location_code].filter(Boolean).join(" · "),
      badge: trial ? "Would stop" : "Logged stop", tone: "info", at: row.occurred_at, priority: 3,
      reason: [tidyMoney(row.reason_text), row.next_action?.label, row.policy_revision == null ? "" : "Policy v" + row.policy_revision]
        .filter(Boolean).join(" · "), age: -1,
      owner: row.assignee_id ? "Login " + row.assignee_id + " at stop" : "", time: topbarWhen(row.occurred_at),
      timeTitle: "First stop " + topbarWhen(row.firstAt) + " · Last stop " + topbarWhen(row.occurred_at), action: "Open record" };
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
      reason: [tidyMoney(row.reason), row.next_step].filter(Boolean).join(" · "), owner: row.case?.assignee_name || row.owner,
      time: overdue ? "Overdue" : due ? formatDate(due) : age == null ? "" : plural(age, "working day"),
      timeTone: overdue ? "danger" : soon ? "warning" : "neutral", timeTitle: due ? "Due " + formatDate(due) : "",
      action: "Review handoff" };
  }

  function purchaseRow(row) {
    const dispatch = row.event ? "Autopilot sent " + formatDate(dayKey(row.event.occurred_at)) :
      row.doc.touchless && row.doc.sent_at ? "Touchless order sent " + formatDate(dayKey(row.doc.sent_at)) :
        row.doc.sent_at ? "Sent " + formatDate(dayKey(row.doc.sent_at)) : row.doc.status.replaceAll("_", " ");
    return { record: row.subject_ref + (row.subject_version ? " · v" + row.subject_version : ""), href: subjectHref(row),
      item: row.doc.supplier, badge: dispatch, tone: row.doc.sent_at ? "success" : "info",
      reason: [row.doc.request_no || row.doc.rfq_no, row.location_code, row.source.map((value) => value.replaceAll("_", " ")).join(", ")]
        .filter(Boolean).join(" · "), time: money(row.taxablePaise), timeTitle: "Value before GST", action: "View order" };
  }

  function reportHeader(filters, locations, facts, modeEntries, lastEvent, policies, reportLink) {
    const select = (name, label, values, words = (value) => value) => {
      const selected = filters[name];
      const options = [...new Set([...values, selected].filter(Boolean).map(String))].sort();
      return `<label>${label}<select name="${name}"><option value="">All</option>${options.map((value) =>
        `<option value="${esc(value)}"${value === selected ? " selected" : ""}>${esc(words(value))}</option>`).join("")}</select></label>`;
    };
    const words = (value) => value.replaceAll("_", " ");
    const scope = filters.unassigned ? "Unassigned plant" : filters.plant || (locations.length ? "Assigned plants" : "All plants");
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
      <p>${esc(scope)}${facts || lastEvent ? " · Data last updated " + esc(formatDate(businessToday())) : ""}</p>
      <p>${esc(formatDate(filters.from))} – ${esc(formatDate(filters.to))}${lastEvent ? " · Latest logged event " + esc(topbarWhen(lastEvent)) : ""}
      ${policies.length ? " · Policy versions " + esc(policies.join(", ")) : ""}</p>
      <nav class="dash-filters" aria-label="Report mode">${modeLinks}</nav>
      ${filters.mine || filters.reason ? `<p>${filters.mine ? "Your stops only. " : ""}${filters.reason ? "Reason · " + esc(words(filters.reason)) : ""}
        ${link(reportLink("stops", { mine: "", reason: "" }), "Clear stop filters")}</p>` : ""}</div>${form}</header>`;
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

  function report(entries, filters, me, kpi, locations, facts, logError) {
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
    const policies = [...new Set([...purchases.map((row) => row.event?.policy_revision), ...purchasingStops.map((row) => row.policy_revision)])]
      .filter((value) => value != null);
    const plants = countByPlant(purchases);
    const missing = plants.reduce((sum, plant) => sum + plant.missing, 0);
    const value = plants.reduce((sum, plant) => sum + plant.value, 0n);
    const link = (tab, extras = {}) => href({ ...filters, tab, ...extras });
    const trialAllowed = trial ? entries.filter((row) => inScope(row) && row.decision === "trial" && row.evidence?.would_outcome === "allow") : [];
    const orderError = facts?.ordersError || (filters.policy ? logError : null);
    const loadFailed = "Load failed";
    const observed = average != null ? average + " days" : orderError || facts?.timeError ? loadFailed : "0 linked orders";
    const liveTiles = [
      { label: "Purchasing Workflow Orders", value: orderError && !purchases.length ? loadFailed : purchases.length,
        title: "Orders linked to requisitions or quotations", href: link("purchases", { view: "purchases" }),
        history: observedWeek(purchases, (row) => dayKey(row.createdAt), filters, orderError) },
      { label: "Purchasing Workflow Value", value: orderError && !purchases.length ? loadFailed : money(value),
        title: "Before GST · Current order versions", note: missing ? plural(missing, "order") + " without value" : "",
        href: link("time", { view: "plants" }) },
      { label: "Logged purchasing stops", value: logError ? loadFailed : purchasingStops.length,
        title: "Distinct logged case, action and version in the period", href: link("stops", { work: "logged", view: "work" }),
        history: observedWeek(purchasingStops, (row) => row.business_date, filters, logError) },
      { label: "Open buying handoffs", value: facts?.stopsError && !current.length ? loadFailed : current.length,
        title: "Current buying exceptions and RFQ handoffs across all dates", href: link("stops", { work: "current", view: "work" }) },
    ];
    const trialTiles = [
      { label: "Trial checks that would proceed", value: logError ? loadFailed : trialAllowed.length,
        href: link("purchases", { view: "purchases" }), history: observedWeek(trialAllowed, (row) => row.business_date, filters, logError) },
      { label: "Trial stops", value: logError ? loadFailed : purchasingStops.length, href: link("stops", { work: "logged", view: "work" }),
        history: observedWeek(purchasingStops, (row) => row.business_date, filters, logError) },
    ];
    const modeEntries = entries.filter((row) => trial === (row.decision === "trial"));
    const lastEvent = modeEntries.filter(inScope)
      .reduce((last, row) => !last || Date.parse(row.occurred_at) > Date.parse(last) ? row.occurred_at : last, "");
    const header = reportHeader(filters, locations, facts, modeEntries, lastEvent, policies, link);
    const currentWork = current.map((row) => currentRow(row, businessToday()));
    const loggedWork = purchasingStops.map((row) => loggedRow(row, trial));
    const groups = [["all", "All", [...currentWork, ...loggedWork], facts?.stopsError || logError],
      ...(!trial ? [["current", "Open handoffs", currentWork, facts?.stopsError]] : []),
      ["logged", trial ? "Trial stops" : "Logged stops", loggedWork, logError]];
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
    const work = DashKit.section({ title: "Needs you now", emphasis: true, controls: workControls,
      description: trial ? "Checks that would have stopped under the selected policy." :
        "Current handoffs come first, followed by stops logged during the selected period.",
      body: `<div data-report-work aria-live="polite">${reportWork(filters, group, fullWork)}</div>` });

    const plantPoint = (plant) => ({ label: plant.code || "Unassigned plant", size: Number(plant.value) / 100, text: money(plant.value),
      href: link("purchases", { plant: plant.code, unassigned: plant.code ? "" : "1", view: "purchases" }) });
    const timeError = orderError || facts?.timeError;
    const charts = trial ? [
      DashKit.chart({ title: "Trial checks that would proceed", description: "See where the policy would let purchasing continue.",
        axis: "Checks", error: logError, empty: "No trial checks would have proceeded in this period.",
        points: pointsBy(trialAllowed, (row) => row.action, (key) => actions[key],
          (action) => link("purchases", { view: "purchases", action }), "info") }),
      DashKit.chart({ title: "Trial stops by reason", description: "Open a reason to review the checks that would have stopped.",
        axis: "Stops", error: logError, empty: "No trial stops in this period.",
        points: pointsBy(purchasingStops, stopReason, (reason) => reason.replaceAll("_", " "),
          (reason) => link("stops", { view: "work", work: "logged", reason })) }),
    ] : [
      DashKit.chart({ title: "Order value by plant", description: "Open a plant to review its order value before GST.",
        axis: "Value before GST (₹)", points: plants.map(plantPoint), error: orderError }),
      DashKit.chart({ title: "Requisition-to-order time", description: average == null ? observed : "Average " + observed + " from requisition creation.",
        axis: "Linked orders", orientation: "column", error: timeError, points: timeError && !durations.length ? [] :
          durationBands.map(([days, label, includes]) => ({ label, size: durations.filter((row) => includes(row.days)).length,
            tone: "info", href: link("time", { view: "time", days }) })) }),
    ];

    const fullPurchases = filters.view === "purchases";
    const purchaseRows = trial ? trialAllowed.slice().reverse().filter((row) => !filters.action || row.action === filters.action).map((row) =>
      ({ record: row.subject_ref, href: subjectHref(row), item: actions[row.action], badge: "Would allow", tone: "info",
        reason: row.location_code, time: topbarWhen(row.occurred_at), action: "Open record" })) : purchases.map(purchaseRow);
    const purchaseSection = DashKit.section({ title: trial ? "Trial checks" : "Purchasing Workflow Orders",
      description: filters.action && trial ? actions[filters.action] : "", controls: fullPurchases ? overviewLink : nav,
      body: DashKit.workList({ rows: purchaseRows, limit: fullPurchases ? purchaseRows.length : 5,
        viewAllHref: fullPurchases ? "" : link("purchases", { view: "purchases" }), error: trial ? logError : orderError,
        empty: trial ? "No trial checks would have proceeded in this period." : "No purchasing workflow orders match this period." }) });
    const dispatches = purchases.slice(0, fullPurchases ? purchases.length : 5).filter((row) => row.event);
    const evidenceSection = dispatches.length ? DashKit.section({ title: "Dispatch evidence",
      body: `<ul class="dash-work-list">${dispatches.map(({ event }) => `<li class="dash-list-foot">
        <details><summary>${esc(event.subject_ref)} · ${esc(topbarWhen(event.occurred_at))}</summary>${why(event)}</details></li>`).join("")}</ul>` }) : "";
    const band = durationBands.find(([key]) => key === filters.days);
    const timeRows = durations.filter((row) => !band || band[2](row.days)).map((row) => ({
      record: row.subject_ref, item: row.doc.request_no, badge: plural(row.days, "calendar day"), tone: "info",
      reason: "Order created " + formatDate(dayKey(row.createdAt)), href: subjectHref(row), action: "View order",
    }));
    const fullTime = filters.view === "time";
    const timeSection = DashKit.section({ title: "Time from requisition to order", description: band?.[1] || "Calendar days between document creation dates.",
      controls: fullTime ? overviewLink : nav, body: DashKit.workList({ rows: timeRows, limit: fullTime ? timeRows.length : 5,
        viewAllHref: fullTime ? "" : link("time", { view: "time" }), error: timeError,
        empty: "No orders have a linked requisition date in this period." }) });
    const plantsSection = DashKit.section({ title: "Order value by plant", controls: overviewLink,
      body: DashKit.workList({ error: orderError, rows: plants.map((plant) => ({ record: plant.code || "Unassigned plant",
        item: plural(plant.count, "order"), badge: money(plant.value), href: plantPoint(plant).href, action: "View orders" })),
        empty: "No purchasing workflow order value in this period." }) });
    const touchless = kpi?.touchless?.pct != null ? DashKit.section({ title: "Company-wide touchless requisitions",
      body: DashKit.workList({ rows: [{ record: kpi.touchless.pct + "%", item: "Requisitions that reached an order without staff action",
        reason: plural(kpi.touchless.requests, "requisition") + " reached an order · All recorded dates",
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
    return { groups, html: header + `<div class="dash-grid">${content}</div>` };
  }

  function reportWork(filters, group, full) {
    const rows = [...group[2]].sort((a, b) => a.priority - b.priority || b.age - a.age ||
      (b.at || "").localeCompare(a.at || "") || a.record.localeCompare(b.record));
    return DashKit.workList({ rows, limit: full ? rows.length : 8, error: group[3],
      viewAllHref: full ? "" : href({ ...filters, tab: "stops", work: group[0], view: "work" }),
      empty: "No purchasing stops or handoffs match this filter." });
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
    container.innerHTML = `<div class="dash-kit" data-automated-report-body><header class="dash-header"><h1>Automated Purchasing Report</h1></header>
      ${UI.loadingState(4, "Loading purchasing evidence…")}</div>`;
    const body = container.querySelector("[data-automated-report-body]");
    let groups = [];
    let selectedWork = filters.work;
    body.addEventListener("click", (event) => {
      const filter = event.target.closest("[data-dash-filter]");
      if (filter) {
        const group = groups.find(([key]) => key === filter.dataset.dashFilter) || groups[0];
        selectedWork = group[0];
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
    if (mode === "replay") {
      body.innerHTML = reportHeader(filters, locations, null, [], "", [], (tab, extras) => href({ ...filters, tab, ...extras })) +
        DashKit.section({ title: "Replay", body: DashKit.workList({ rows: [], empty: "Replay report not available yet" }) });
      return;
    }
    try {
      const live = mode === "live";
      const companyWide = live && !plant && !filters.unassigned && !locations.length && typeof ProcurementOverviewView !== "undefined" &&
        ProcurementOverviewView.roleFor(me) === "director";
      const get = (url) => api.getJSON(url);
      const [log, kpi, orders, exceptions, rfqs] = await Promise.all([
        read(() => readLog(api)), companyWide ? read(get, "/api/kpis") : {},
        live ? read(get, "/api/purchase-orders") : {}, live ? read(get, "/api/exceptions") : {},
        live ? read(get, "/api/rfqs") : {},
      ]);
      const facts = live ? await workflow(api, filters, locations, orders, exceptions, rfqs) : null;
      if (!body.isConnected) return;
      const entries = (log.data || []).filter((row) => (!locations.length || locations.includes(row.location_code)) &&
        (!filters.unassigned || !row.location_code));
      const rendered = report(entries, filters, me, kpi.data, locations, facts, log.error);
      groups = rendered.groups;
      body.innerHTML = rendered.html + (kpi.error ? issue(kpi.error, "the touchless purchasing measure") : "");
      body.querySelector("[data-report-filters]").addEventListener("submit", (event) => {
        event.preventDefault();
        const next = Object.fromEntries(new FormData(event.currentTarget));
        if (next.from > next.to) {
          UI.toast("Choose a start date on or before the end date.", "warning");
          return;
        }
        open(params, href({ ...filters, ...next, unassigned: "", work: selectedWork }));
      });
    } catch (error) {
      if (body.isConnected) body.innerHTML = issue(error, "purchasing evidence");
    }
  }

  return { render, readLog, stops, paise, money, read, details, dayKey, openStops, rfqWork };
})();

{
  const register = () => { if (typeof Router.optionalView !== "function") Router.routes["automated-report"] = AutomatedReportView; };
  if (typeof Router !== "undefined") register();
  else document.addEventListener("DOMContentLoaded", register, { once: true });
}
