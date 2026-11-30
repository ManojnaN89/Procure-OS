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
        owner: doc.award_decision?.approver_name || "Buyer", mine: false });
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

  function recordLink(row) {
    const target = subjects[row.subject_type];
    const label = `${row.subject_ref}${row.subject_type === "po" && row.subject_version ? ` · v${row.subject_version}` : ""}`;
    return target
      ? `<a class="doc-no" href="#/${target}/${encodeURIComponent(row.subject_ref)}">${esc(label)}</a>`
      : esc(label);
  }

  function table(columns, rows, empty) {
    if (!rows.length) return UI.emptyState({ title: empty, compact: true });
    return `<div class="table-wrap"><table class="data-table"><thead><tr>${columns.map((label) => `<th scope="col">${label}</th>`).join("")}</tr></thead>
      <tbody>${rows.map((cells) => `<tr data-report-row>${cells.map((cell) => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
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

  function stopList(rows, trial) {
    return table(["Case", "Plant", "Stopped step", "Reason", "First stop", "Last stop", "Owner", "Next action", "Policy"], rows.map((row) => [
      recordLink(row), esc(row.location_code || "—"), esc(actions[row.action]), esc(tidyMoney(row.reason_text)),
      esc(topbarWhen(row.firstAt) || "—"), esc(topbarWhen(row.occurred_at) || "—"),
      esc(row.assignee_id ? `Login ${row.assignee_id} at stop` : "—"), esc(row.next_action?.label || "—"),
      esc(row.policy_revision ?? "—"),
    ]), trial ? "No trial stops in this period" : "No purchasing stops in this period");
  }

  function currentStopList(rows) {
    return table(["Record", "Stop", "Reason", "Next action", "Owner", "Waiting"], rows.map((row) => [
      `<a href="${esc(row.link.startsWith("#/") ? row.link : "#/exceptions")}">${esc(row.ref)}</a>`,
      esc(row.kind_title), esc(tidyMoney(row.reason)), esc(row.next_step), esc(row.case?.assignee_name || row.owner),
      esc(row.age_days == null ? "—" : plural(row.age_days, "working day")),
    ]), "No open buying exceptions match these filters");
  }

  function sourceContent(error, count, what, body) {
    if (!error) return body;
    return count ? body + '<p class="cell-muted u-mt-3">Some records could not load.</p>' : issue(error, what);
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
    const unavailable = "Load failed";
    const tiles = [
      ...(trial ? [{ label: "Trial checks that would proceed", value: logError ? unavailable : trialAllowed.length, href: link("purchases") }] : [
        { label: "Purchasing Workflow Orders", value: orderError && !purchases.length ? unavailable : purchases.length,
          sub: "Orders linked to requisitions or quotations", href: link("purchases") },
        { label: "Purchasing Workflow Value", value: orderError && !purchases.length ? unavailable : money(value),
          sub: "Before GST · Current order versions" + (missing ? ` · ${plural(missing, "order")} without value` : ""), href: link("time") },
      ]),
      { label: trial ? "Trial stops" : "Logged purchasing stops", value: logError ? unavailable : purchasingStops.length,
        sub: trial ? "Cases that would have stopped" : "Distinct logged case, action and version in the period", href: link("stops") },
      ...(trial ? [] : [
        { label: "Requisition-to-Order Time", value: average == null ? (orderError || facts.timeError ? unavailable : "0 linked orders") : average + " days",
          sub: "Average calendar days from requisition to PO creation", href: link("time") },
        { label: "Open buying handoffs", value: facts.stopsError && !current.length ? unavailable : current.length,
          sub: "Buying exceptions and RFQs needing send, award approval or review · Across all dates", href: link("stops") },
      ]),
    ];
    const buyBody = trial
      ? table(["Case", "Plant", "Check", "Checked on", "Outcome"], trialAllowed.slice().reverse().map((row) => [
        recordLink(row), esc(row.location_code || "—"), esc(actions[row.action]), esc(topbarWhen(row.occurred_at)), UI.pill("Would allow", "info"),
      ]), "No trial checks would have proceeded in this period")
      : table(["Purchase order", "Source record", "Plant", "Supplier", "Buying source", "Dispatch", "Value before GST", "Evidence"], purchases.map((row) => [
        recordLink(row), esc(row.doc.request_no || row.doc.rfq_no), esc(row.location_code || "—"), esc(row.doc.supplier),
        esc(row.source.map((value) => value.replaceAll("_", " ")).join(", ") || "—"),
        esc(row.event ? "Autopilot sent " + formatDate(dayKey(row.event.occurred_at)) :
          row.doc.touchless && row.doc.sent_at ? "Touchless order sent " + formatDate(dayKey(row.doc.sent_at)) :
            row.doc.sent_at ? "Sent " + formatDate(dayKey(row.doc.sent_at)) : row.doc.status.replaceAll("_", " ")),
        esc(money(row.taxablePaise)), row.event ? why(row.event) : "—",
      ]), "No purchasing workflow orders match this period");
    const timeBody = UI.card({ title: "Time from requisition to order", sub: "Calendar days between document creation dates.",
      body: sourceContent(orderError || facts?.timeError, durations.length, "order timings",
        table(["Purchase order", "Requisition", "Created on", "Calendar days"], durations.map((row) => [
          recordLink(row), esc(row.doc.request_no), esc(formatDate(dayKey(row.createdAt))), String(row.days),
        ]), "No orders have a linked requisition date in this period")) }) +
      UI.card({ title: "Order value by plant", cls: "u-mt-4", body: sourceContent(orderError, plants.length, "plant order values",
        table(["Plant", "Orders", "Value before GST"], plants.map((plant) => {
          const target = esc(link("purchases", { plant: plant.code, unassigned: plant.code ? "" : "1" }));
          return [esc(plant.code || "Unassigned plant"), `<a href="${target}">${plant.count}</a>`,
            `<a href="${target}">${esc(money(plant.value))}</a>`];
        }), "No purchasing workflow order value in this period")) }) +
      (kpi?.touchless?.pct != null ? UI.card({ title: "Company-wide touchless requisitions", cls: "u-mt-4",
        body: UI.kpi({ label: "Requisitions that reached an order without staff action", value: `${kpi.touchless.pct}%`,
          sub: `${plural(kpi.touchless.requests, "requisition")} reached an order · All recorded dates`, href: "#/requisitions" }) }) : "");
    const modeEntries = entries.filter((row) => trial === (row.decision === "trial"));
    const lastEvent = modeEntries.filter(inScope)
      .reduce((last, row) => !last || Date.parse(row.occurred_at) > Date.parse(last) ? row.occurred_at : last, "");
    const select = (name, label, values, words = (value) => value) => {
      const selected = filters[name];
      const options = [...new Set([...values, selected].filter(Boolean).map(String))].sort();
      return `<label class="field">${label} <select name="${name}"><option value="">All</option>${options.map((value) =>
        `<option value="${esc(value)}"${value === selected ? " selected" : ""}>${esc(words(value))}</option>`).join("")}</select></label>`;
    };
    const words = (value) => value.replaceAll("_", " ");
    return `<form class="filter-bar" data-report-filters>
      <label class="field">From <input type="date" name="from" value="${esc(filters.from)}" required></label>
      <label class="field">To <input type="date" name="to" value="${esc(filters.to)}" max="${esc(businessToday())}" required></label>
      ${select("plant", "Plant", locations.length ? locations : [...modeEntries.map((row) => row.location_code), ...(facts?.locations || [])])}
      ${select("supplier", "Supplier", [...modeEntries.flatMap(suppliers), ...(facts?.orders || []).map((doc) => doc.supplier_code)])}
      ${select("buyingRoute", "Buying source", [...modeEntries.flatMap(routes), ...(facts?.orders || []).flatMap((doc) => doc.lines.map((line) => line.source))], words)}
      ${select("policy", "Policy version", modeEntries.map((row) => row.policy_revision))}
      ${select("reason", "Stop reason", modeEntries.filter((row) => row.decision === "stop" || row.evidence?.would_outcome === "stop")
        .map(stopReason).concat((facts?.current || []).map((row) => row.kind)), words)}
      <button type="submit" class="btn btn-sm">Apply filters</button>
    </form>
    <p class="cell-muted u-mb-3">${esc(formatDate(filters.from))} – ${esc(formatDate(filters.to))}${lastEvent ? ` · Latest logged event ${esc(topbarWhen(lastEvent))}` : ""}${policies.length ? ` · Policy versions ${esc(policies.join(", "))}` : ""}</p>
    ${filters.mine || filters.reason ? `<p class="cell-muted u-mb-3">${filters.mine ? "Stops logged against your login. " : ""}${filters.reason ? `Reason filter ${esc(filters.reason.replaceAll("_", " "))}. ` : ""}<a href="${esc(link("stops", { mine: "", reason: "" }))}">Clear stop filters</a></p>` : ""}
    <div class="card-grid u-mb-3">${tiles.map((tile) => UI.kpi(tile)).join("")}</div>
    ${UI.tabs("automatedPurchasingReportTabs", [
      { key: "purchases", label: "Purchases", html: UI.card({ title: trial ? "Trial checks" : "Purchasing Workflow Orders",
        body: sourceContent(trial ? logError : orderError, trial ? trialAllowed.length : purchases.length, "purchase records", buyBody) }) },
      { key: "stops", label: "Stops", html: UI.card({ title: "Logged during period",
        body: sourceContent(logError, purchasingStops.length, "logged stops", stopList(purchasingStops, trial)) }) +
        (trial ? "" : UI.card({ title: "Open now", cls: "u-mt-4", sub: "Current buying exceptions and RFQ handoffs, filtered by plant, reason and ownership.",
          body: sourceContent(facts.stopsError, current.length, "open buying exceptions", currentStopList(current)) })) },
      ...(trial ? [] : [{ key: "time", label: "Time and money", html: timeBody }]),
    ], filters.tab)}`;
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
      buyingRoute: query.buyingRoute || "", policy: query.policy || "" };
    container.innerHTML = `<div class="page-header"><h1>Automated Purchasing Report</h1></div>
      <div class="btn-row u-mb-3" role="group" aria-label="Report mode">${modes.map((name) => {
        const key = name.toLowerCase();
        return `<a class="btn ${mode === key ? "btn-primary" : ""}"${mode === key ? ' aria-current="true"' : ""} href="${esc(href({ ...filters, mode: key, mine: "", reason: "" }))}">${name}</a>`;
      }).join("")}</div>
      <div data-automated-report-body>${UI.loadingState(4, "Loading purchasing evidence…")}</div>`;
    const body = container.querySelector("[data-automated-report-body]");
    for (const anchor of container.querySelectorAll('.btn-row a[href^="#/"]')) {
      anchor.addEventListener("click", (event) => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        open(params, anchor.getAttribute("href"));
      });
    }
    if (mode === "replay") {
      body.innerHTML = UI.card({ title: "Replay", body: UI.emptyState({ title: "Replay report not available yet", compact: true }) });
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
      body.innerHTML = (mode === "trial" ? UI.callout("info", "Trial results", "These are hypothetical policy checks.") : "") +
        report(entries, filters, me, kpi.data, locations, facts, log.error) +
        (kpi.error ? issue(kpi.error, "the touchless purchasing measure") : "");
      body.querySelector("[data-report-filters]").addEventListener("submit", (event) => {
        event.preventDefault();
        const next = Object.fromEntries(new FormData(event.currentTarget));
        if (next.from > next.to) {
          UI.toast("Choose a start date on or before the end date.", "warning");
          return;
        }
        const active = body.querySelector('[data-tabs="automatedPurchasingReportTabs"][aria-selected="true"]');
        open(params, href({ ...filters, ...next, unassigned: "", tab: active?.dataset.tab || filters.tab }));
      });
      body.addEventListener("click", (event) => {
        if (event.target.closest("button, input, select")) return;
        const anchor = event.target.closest('a[href^="#/"]') || event.target.closest("[data-report-row]")?.querySelector('a[href^="#/"]');
        if (!anchor || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        open(params, anchor.getAttribute("href"));
      });
      for (const button of body.querySelectorAll("button[data-case]")) button.addEventListener("click", () => evidence(button, api));
      UI.enhanceTables(body);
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
