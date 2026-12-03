/**
 * Autopilot activity (#/automated-report): what Autopilot did by itself in a period, what it handed to a person, and
 * the checks it ran. Every figure comes from /api/autopilot/activity; the page only lays them out (css/mrp-run.css for
 * the small figures, css/autopilot-activity.css for the rest). The helpers before the page are shared with the buying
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
    request: "requisitions", material_request: "material-requests", stock_check: "store-check",
    rfq: "rfqs", po: "purchase-orders", goods_receipt: "receiving", invoice: "invoices", payment_run: "payments/runs",
  };
  const subjectPermissions = {
    request: ["request.view", "request.view_own", "request.create"],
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
  const states = { open: ["Open", "waiting"], overdue: ["Overdue", "rejected"], closed: ["Closed", "approved"] };

  function loadStyles() {
    for (const href of ["/css/mrp-run.css", "/css/autopilot-activity.css"]) {
      if (document.querySelector(`link[href="${href}"]`)) continue;
      const stylesheet = document.createElement("link");
      stylesheet.rel = "stylesheet";
      stylesheet.href = href;
      document.head.append(stylesheet);
    }
  }

  function issue(error, what) {
    if (error?.status === 403) return UI.noAccess({ what });
    return UI.errorState({ title: `Unable to load ${what}`, text: "Reload the page to try again." });
  }

  function recordLink(record) {
    if (!record?.ref) return '<span class="cell-muted">—</span>';
    const target = subjects[record.kind];
    const may = target && Auth.can(...(subjectPermissions[record.kind] || []));
    return UI.documentNumber(record.ref, { href: may ? `#/${target}/${encodeURIComponent(record.ref)}` : "" });
  }

  function amount(value) {
    return value == null ? '<span class="cell-muted">—</span>' : esc(UI.wholeMoney(value));
  }

  function when(value) {
    return value ? esc(UI.dateTime(value)) : "—";
  }

  function detailsLine(text) {
    return text ? `<div class="apa-details">${esc(tidyMoney(text))}</div>` : "";
  }

  function table(label, headings, rows) {
    const head = headings.map(([text, css]) => `<th scope="col"${css ? ` class="${css}"` : ""}>${esc(text)}</th>`).join("");
    return `<div class="table-wrap"><table class="data-table" aria-label="${esc(label)}">
      <thead><tr>${head}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
  }

  function topLine(data, label) {
    const summary = data.summary;
    return `<p class="apa-topline" data-apa-topline><strong>${esc(label)}:</strong>
      ${esc(summary.done)} done by itself (${esc(UI.wholeMoney(summary.done_value))}) ·
      ${esc(summary.handed)} handed to a person · ${esc(plural(summary.checks, "check"))}</p>`;
  }

  function strip(data) {
    const figures = data.strip;
    const days = figures.request_to_order_days;
    const figure = (label, value, sub) => `<div class="card mrp-fig"><div class="mrp-fig-label">${esc(label)}</div>
      <div class="mrp-fig-value">${esc(value)}</div><div class="mrp-fig-sub">${esc(sub)}</div></div>`;
    return `<section class="mrp-cards apa-strip" aria-label="Time and value">
      ${figure("Orders placed", String(figures.orders), "in this period")}
      ${figure("Order value", UI.wholeMoney(figures.orders_value), "before GST")}
      ${figure("Orders Autopilot sent", String(figures.by_autopilot), "issued and sent with no person")}
      ${figure("Request to order", days == null ? "—" : `${days} days`, days == null ? "no order with a request yet"
        : `average of ${plural(figures.measured, "order")}`)}
    </section>`;
  }

  function doneCard(rows) {
    const body = rows.length ? table("Done by itself", [["What"], ["Record"], ["Value", "num"], ["Why"], ["When"]],
      rows.map((row) => `<tr>
        <td><strong>${esc(row.what)}</strong></td>
        <td>${recordLink(row.record)}</td>
        <td class="num">${amount(row.value)}</td>
        <td>${esc(tidyMoney(row.reason))}</td>
        <td class="nowrap">${when(row.at)}</td></tr>`))
      : UI.emptyState({ title: "Nothing done by itself in this period", compact: true });
    return UI.card({ cls: "apa-group", id: "apaDone", title: `Done by itself · ${esc(rows.length)}`, body });
  }

  function handedCard(rows) {
    const open = rows.filter((row) => row.state !== "closed").length;
    const body = rows.length ? table("Handed to a person",
      [["Stopped before"], ["Record"], ["Why"], ["Who has it now"], ["Since"], ["Status"]],
      rows.map((row) => {
        const [label, tone] = states[row.state] || states.open;
        return `<tr>
        <td><strong>${esc(row.what)}</strong></td>
        <td>${recordLink(row.record)}</td>
        <td>${esc(tidyMoney(row.why))}${detailsLine(row.details)}</td>
        <td>${esc(row.owner || "—")}</td>
        <td class="nowrap">${when(row.since)}</td>
        <td>${UI.statusChip(label, tone)}</td></tr>`;
      }))
      : UI.emptyState({ title: "Nothing handed to a person in this period", compact: true });
    return UI.card({ cls: "apa-group", id: "apaHanded", title: `Handed to a person · ${esc(rows.length)}`,
      sub: rows.length ? esc(`${open} still open`) : "", body });
  }

  function checksCard(rows, total) {
    const shown = total > rows.length ? ` · the latest ${rows.length} shown` : "";
    const body = rows.length ? table("Checks only", [["Step"], ["Record"], ["Result"], ["Times", "num"], ["Last"]],
      rows.map((row) => `<tr>
        <td>${esc(row.what)}</td>
        <td>${recordLink(row.record)}</td>
        <td>${esc(row.result)}${detailsLine(row.details)}</td>
        <td class="num">${esc(row.times)}</td>
        <td class="nowrap">${when(row.at)}</td></tr>`))
      : UI.emptyState({ title: "No checks in this period", compact: true });
    return `<details class="card apa-group apa-checks" id="apaChecks">
      <summary><span class="card-title">Checks only · ${esc(total)}</span>
        <span class="card-sub">Routine checks with no action${esc(shown)}</span></summary>
      <div class="card-body">${body}</div></details>`;
  }

  function page(data, label) {
    return topLine(data, label) + strip(data) + doneCard(data.done) + handedCard(data.handed) +
      checksCard(data.checks, data.summary.checks);
  }

  async function render(container, params = {}) {
    loadStyles();
    const query = { ...Object.fromEntries(new URLSearchParams(params.id || "")), ...params };
    // older links (the reports page) give a date range: they open on the month
    const period = periods.some(([key]) => key === query.period) ? query.period : query.from ? "month" : "today";
    const state = { period, plant: query.plant || "" };
    const api = params.api || API;
    const chips = () => UI.filterChips({ label: "Period", items: periods.map(([key, label]) =>
      ({ key, label, active: key === state.period })) });
    const place = state.plant ? `Plant: ${UI.placeName(state.plant)}` : "";
    container.innerHTML = `<div class="apa-page" data-automated-report-body>
      ${UI.pageHeader({ title: "Autopilot activity", context: place, filters: `<div data-apa-periods>${chips()}</div>` })}
      <div class="apa-content" data-report-content aria-live="polite">${UI.loadingState(4, "Loading Autopilot activity…")}</div></div>`;
    const body = container.querySelector("[data-automated-report-body]");
    const output = body.querySelector("[data-report-content]");

    async function load() {
      const token = body.reportRun = {};
      output.setAttribute("aria-busy", "true");
      try {
        const search = new URLSearchParams({ period: state.period, ...(state.plant ? { plant: state.plant } : {}) });
        const data = await api.getJSON(`/api/autopilot/activity?${search}`);
        if (body.reportRun !== token || !body.isConnected) return;
        output.innerHTML = page(data, periods.find(([key]) => key === state.period)[1]);
        UI.enhanceTables?.(output);
      } catch (error) {
        if (body.reportRun === token && body.isConnected) output.innerHTML = issue(error, "Autopilot activity");
      } finally {
        if (body.reportRun === token) output.removeAttribute("aria-busy");
      }
    }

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
