/**
 * Autopilot activity (#/automated-report): what Autopilot did by itself in a period, what it handed to a person, and
 * the checks it ran. Every figure comes from /api/autopilot/activity. The helpers before the page are shared with the buying
 * dashboard (dash-buy.js), the procurement overview and the reports page.
 */
const AutomatedReportView = (() => {
  const esc = escapeHtml;
  const businessDayFormat = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" });
  const actions = {
    "request.create": "Create purchase requisition", "request.approve": "Approve purchase requisition",
    "source.route": "Choose buying route", "rfq.send": "Send quotation request", "quote.read": "Read quotation",
    "rfq.award": "Award quotation", "po.draft": "Draft purchase order", "po.issue": "Issue purchase order",
    "po.send": "Send purchase order", "supplier.change": "Review supplier change",
    "supplier.remind": "Remind supplier", "delivery.remind": "Follow up delivery",
  };
  const subjects = {
    mrp_run: "mrp", request: "requisitions", material_request: "material-requests", stock_check: "store-check",
    rfq: "rfqs", po: "purchase-orders", goods_receipt: "receiving", invoice: "invoices", payment_run: "payments/runs",
  };
  const subjectPermissions = {
    mrp_run: ["mrp.run", "mrp.release"],
    request: ["request.view", "request.view_own", "request.create", "request.approve"],
    rfq: ["rfq.create", "rfq.send", "po.approve"],
    po: ["po.create", "po.send", "po.approve", "grn.create", "invoice.view"],
    material_request: ["material.manage", "stock.view", "mrp.run"],
    stock_check: ["material.manage", "stock.view", "mrp.run", "mrp.release"],
    goods_receipt: ["grn.create", "grn.inspect", "po.create"],
    invoice: ["invoice.view", "invoice.match", "invoice.book", "invoice.approve"],
    payment_run: ["payment.view", "payment.propose", "payment.approve"],
  };
  const buyingStops = new Set([
    "rfq_no_response", "quote_sender_check", "quote_expired", "path_case", "po_ack_overdue", "supplier_ack_confirm",
    "supplier_sender_check", "order", "consolidated_source", "receipt_excess", "late_supply",
  ]);

  // ---------------------------------------------------------------- shared helpers (other screens use these)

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

  function dayKey(value) {
    if (!value) return "";
    if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
    const time = new Date(value);
    return Number.isNaN(time.valueOf()) ? "" : businessDayFormat.format(time);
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

  function summaryCard(figures, dates) {
    const report = Auth.can("rfq.create", "po.create", "po.send", "po.approve")
      ? `<a class="btn btn-sm" href="#/automated-report?from=${dates.get("start")}&amp;to=${dates.get("end")}">Full report</a>` : "";
    return UI.card({ title: "Automated purchasing", actions: report, body: figures.orders ? UI.statStrip([
      { label: "Hands-off orders", value: figures.touchless }, { label: "Issued order value", value: UI.wholeMoney(figures.touchless_value) },
      { label: "Orders placed", value: figures.orders },
    ]) : UI.recordEmpty("No data yet") });
  }

  // ---------------------------------------------------------------- the page

  const periods = [["today", "Today"], ["week", "This week"], ["month", "This month"]];
  const groups = [["all", "All"], ["done", "Done by itself"], ["handed", "Handed to a person"], ["checks", "Checks"]];
  const clock = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", hour: "numeric", minute: "2-digit" });

  function loadStyles() {
    const href = "/css/autopilot-activity.css";
    if (document.querySelector(`link[href="${href}"]`)) return;
    const stylesheet = document.createElement("link");
    stylesheet.rel = "stylesheet";
    stylesheet.href = href;
    document.head.append(stylesheet);
  }

  function issue(error) {
    if (error?.status === 403) return UI.noAccess({ what: "Autopilot activity" });
    return UI.errorState({ title: "Unable to load Autopilot activity", text: "Reload the page to try again." });
  }

  function recordHref(record) {
    const target = subjects[record?.kind];
    return target && record?.ref && Auth.can(...subjectPermissions[record.kind])
      ? `#/${target}/${encodeURIComponent(record.ref)}` : "";
  }

  function recordLink(record) {
    if (!record?.ref) return '<span class="cell-muted">—</span>';
    const href = recordHref(record);
    return href ? `<a class="apa-record" href="${esc(href)}">${esc(record.ref)}</a>`
      : `<span class="apa-record">${esc(record.ref)}</span>`;
  }

  function duration(minutes) {
    if (minutes < 60) return `${minutes} min`;
    const hours = Math.floor(minutes / 60);
    const rest = minutes % 60;
    return rest ? `${hours} h ${rest} min` : `${hours} h`;
  }

  function time(at, period) {
    if (!at) return "—";
    const label = clock.format(new Date(at));
    const display = period === "today" ? label : `${UI.date(at, { short: true })} · ${label}`;
    return `<time datetime="${esc(at)}" title="${esc(UI.dateTime(at))}">${esc(display)}</time>`;
  }

  function policyLine(policy) {
    if (policy.mode === "off") return "<strong>Policy off</strong>";
    const money = (value) => esc(UI.wholeMoney(value));
    const mode = policy.mode === "trial" ? "Policy in trial" : "Policy on";
    return `<strong>${mode}</strong> · POs up to <b>${money(policy.order_limit)}</b> before GST ·
      ${esc(plural(policy.daily_count, "order"))} or ${money(policy.daily_value)} a day
      <span class="cell-muted">(used today ${esc(policy.used_count)}, ${money(policy.used_value)})</span>
      · Undo in ${esc(policy.undo_minutes)} min`;
  }

  function kpis({ summary, figures }) {
    const figure = (label, value, sub = "", estimate = false) => `<div class="card apa-kpi">
      <div class="apa-kpi-label">${esc(label)}${estimate ? ' <span class="apa-estimate">Estimate</span>' : ""}</div>
      <div class="apa-kpi-value">${esc(value)}</div>
      ${sub ? `<div class="apa-kpi-sub">${esc(sub)}</div>` : ""}</div>`;
    return `<section class="apa-kpis" aria-label="Key figures">
      ${figure("Done by itself", `${summary.done} · ${UI.wholeMoney(summary.done_value)}`)}
      ${figure("Handed to a person", `${summary.handed} · ${summary.open} waiting`,
        figures.oldest_wait_minutes == null ? "" : `Oldest ${duration(figures.oldest_wait_minutes)}`)}
      ${figure("Time saved", duration(figures.estimated_minutes_saved),
        `${figures.rfq_minutes} min per RFQ · ${figures.order_minutes} min per order`, true)}
      ${figure("Undone", figures.undone)}
    </section>`;
  }

  function metro({ chains, period }) {
    const rows = chains.map(({ trigger, stations }) => {
      const verb = trigger.label === "Request approved" ? "approved" : trigger.label === "MRP released" ? "released" : "";
      const action = verb ? ` ${verb}` : trigger.label ? ` · ${esc(trigger.label)}` : "";
      return `<div class="apa-chain">
        <h3 class="apa-trigger">${recordLink(trigger)}${action}${trigger.at ? ` · ${time(trigger.at, period)}` : ""}</h3>
        <ol class="apa-track" role="list" aria-label="Stations for ${esc(trigger.ref)}">
          ${stations.map((station) => `<li class="apa-station" data-state="${esc(station.state)}">
            <strong>${esc(station.label)}</strong>
            ${recordLink(station.record)}
            <span class="apa-station-time">${station.state === "waiting" ? "Waiting since " : ""}${time(station.at, period)}</span>
            ${station.state === "person" ? '<span class="apa-sr-only">Person needed</span>' : ""}
          </li>`).join("")}
        </ol>
      </div>`;
    }).join("");
    return `<section class="card apa-map" aria-labelledby="apa-map-title">
      <div class="apa-card-head"><h2 id="apa-map-title">Trigger to result</h2>
        <span class="cell-muted">${esc(plural(chains.length, "chain"))}</span></div>
      ${rows || UI.emptyState({ title: "No chains in this period", compact: true })}
      ${rows ? `<div class="apa-legend"><span><i aria-hidden="true"></i>Autopilot</span>
        <span><i class="apa-person" aria-hidden="true"></i>Person needed</span>
        <span><i class="apa-waiting" aria-hidden="true"></i>Still waiting</span></div>` : ""}
    </section>`;
  }

  function activityRows(data, group) {
    const entries = groups.slice(1).filter(([key]) => group === "all" || key === group);
    const priority = (row) => row.group === "handed" && row.state !== "closed" ? 0 : row.group === "checks" ? 2 : 1;
    return entries.flatMap(([key]) => data[key].map((row) => ({ ...row, group: key })))
      .sort((a, b) => priority(a) - priority(b) || Date.parse(b.at) - Date.parse(a.at));
  }

  function tableRows(data, state) {
    const rows = activityRows(data, state.group);
    if (!rows.length) return UI.emptyState({ title: "No activity in this view", compact: true });
    const visible = state.showAll ? rows : rows.slice(0, 8);
    const body = visible.map((row) => {
      const status = row.group === "done" ? "Done" : row.group === "checks" ? "Checked"
        : row.state === "closed" ? "Closed" : row.state === "overdue" ? "Overdue" : "Waiting";
      const waiting = row.group === "handed" && row.state !== "closed";
      const reason = row.short_reason || row.result || "—";
      const amount = row.value == null ? "—" : UI.wholeMoney(row.value);
      return `<tr${recordHref(row.record) ? " data-apa-linked" : ""}>
        <td class="nowrap">${time(row.at, data.period)}</td>
        <td>${esc(row.what)}</td><td>${recordLink(row.record)}</td><td class="num">${esc(amount)}</td>
        <td>${esc(reason)}</td><td class="apa-status${waiting ? " apa-needs-person" : ""}">${status}</td></tr>`;
    }).join("");
    return `<div class="table-wrap"><table class="data-table" aria-labelledby="apa-table-title">
      <thead><tr><th scope="col">When</th><th scope="col">What</th><th scope="col">Record</th>
        <th scope="col" class="num">Value</th><th scope="col">Why</th><th scope="col">Status</th></tr></thead>
      <tbody>${body}</tbody></table></div>
      ${rows.length > 8 ? `<button type="button" class="apa-show" data-apa-show aria-expanded="${state.showAll}">
        ${state.showAll ? "Show fewer" : `Show all ${rows.length}`}</button>` : ""}`;
  }

  function whatHappened(state) {
    const chips = UI.filterChips({ label: "Activity", items: groups.map(([key, label]) =>
      ({ key, label, active: key === state.group })) });
    return `<section class="card apa-table" aria-labelledby="apa-table-title">
      <div class="apa-card-head"><h2 id="apa-table-title" tabindex="-1">What happened</h2><span class="cell-muted">Before GST</span></div>
      <div class="apa-table-filters" data-apa-groups>${chips}</div>
      <div data-apa-rows aria-live="polite"></div>
    </section>`;
  }

  async function render(container, params = {}) {
    loadStyles();
    const query = { ...Object.fromEntries(new URLSearchParams(params.id || "")), ...params };
    // Links from older reports give a date range and open on the month.
    const period = periods.some(([key]) => key === query.period) ? query.period : query.from ? "month" : "week";
    const state = { period, plant: query.plant || "", group: "all", showAll: false };
    const api = params.api || API;
    const chips = UI.filterChips({ label: "Period", items: periods.map(([key, label]) =>
      ({ key, label, active: key === state.period })) });
    const place = state.plant ? UI.placeName(state.plant) : "";
    container.innerHTML = `<div class="apa-page" data-automated-report-body>
      ${UI.pageHeader({ title: "Autopilot activity", context: place, actions: '<div class="page-actions" data-apa-next></div>' })}
      <div class="card apa-bar"><div data-apa-periods>${chips}</div><div class="apa-policy" data-apa-policy></div>
        ${Auth.can("admin.settings") ? '<a class="apa-edit-policy" href="#/configuration/automation">Edit policy</a>' : ""}
      </div>
      <div class="apa-content" data-report-content>${UI.loadingState(4, "Loading Autopilot activity…")}</div></div>`;
    const body = container.querySelector("[data-automated-report-body]");
    const output = body.querySelector("[data-report-content]");
    const next = body.querySelector("[data-apa-next]");
    const policy = body.querySelector("[data-apa-policy]");
    let data;

    function renderRows() {
      output.querySelector("[data-apa-rows]").innerHTML = tableRows(data, state);
    }

    async function load() {
      const token = body.reportRun = {};
      output.setAttribute("aria-busy", "true");
      next.innerHTML = "";
      try {
        const search = new URLSearchParams({ period: state.period, ...(state.plant ? { plant: state.plant } : {}) });
        const result = await api.getJSON(`/api/autopilot/activity?${search}`);
        if (body.reportRun !== token || !body.isConnected) return;
        data = result;
        policy.innerHTML = policyLine(data.policy);
        state.showAll = false;
        output.innerHTML = kpis(data) + metro(data) + whatHappened(state);
        renderRows();

        const inbox = data.handed.filter((row) => row.assigned_to_you && row.state !== "closed" &&
          (row.action === "request.approve" && Auth.can("request.approve") ||
           ["rfq.award", "po.issue"].includes(row.action) && Auth.can("po.approve"))).length;
        next.innerHTML = inbox
          ? `<a class="btn btn-primary" href="#/decisions">${esc(inbox)} waiting for you · Open Approval Inbox</a>`
          : `<button type="button" class="btn btn-primary" data-apa-review>${data.summary.open ? "Review waiting work" : "See what happened"}</button>`;
        UI.bindFilterChips(output.querySelector("[data-apa-groups]"), (key) => {
          state.group = key;
          state.showAll = false;
          renderRows();
        });
      } catch (error) {
        if (body.reportRun === token && body.isConnected) {
          policy.innerHTML = "";
          output.innerHTML = issue(error);
        }
      } finally {
        if (body.reportRun === token) output.removeAttribute("aria-busy");
      }
    }

    next.addEventListener("click", (event) => {
      if (!event.target.closest("[data-apa-review]")) return;
      if (data.summary.open) output.querySelector('[data-apa-groups] [data-filter-key="handed"]')?.click();
      output.querySelector("#apa-table-title").focus();
    });

    output.addEventListener("click", (event) => {
      if (event.target.closest("[data-apa-show]")) {
        state.showAll = !state.showAll;
        renderRows();
        output.querySelector("[data-apa-show]")?.focus();
      }
      if (event.target.closest("a") || window.getSelection()?.toString()) return;
      event.target.closest("[data-apa-linked]")?.querySelector("a")?.click();
    });

    UI.bindFilterChips(body.querySelector("[data-apa-periods]"), (key) => {
      if (!periods.some(([name]) => name === key)) return;
      state.period = key;
      if (typeof Router.rememberFilters === "function") Router.rememberFilters({ period: key });
      void load();
    });
    await load();
  }

  return { render, readLog, stops, paise, money, read, details, dayKey, openStops, rfqWork, summaryCard };
})();

{
  const register = () => { if (typeof Router.optionalView !== "function") Router.routes["automated-report"] = AutomatedReportView; };
  if (typeof Router !== "undefined") register();
  else document.addEventListener("DOMContentLoaded", register, { once: true });
}
