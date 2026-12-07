/**
 * Autopilot activity (#/automated-report). The helpers before the page are shared with the buying dashboard,
 * procurement overview and reports.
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

  const periods = [["today", "Today"], ["week", "This week"], ["month", "This month"], ["recent", "Last 30 days"]];
  const types = [["all", "All"], ["request", "Requests"], ["po", "POs"], ["rfq", "RFQs"], ["invoice", "Invoices"]];
  const labels = {
    request: ["Request", "request"], default: ["Record", "record"], po: ["PO", "PO"], rfq: ["RFQ", "RFQ"],
    invoice: ["Invoice", "invoice"], material_request: ["Material request", "material request"],
    stock_check: ["Stock check", "stock check"], goods_receipt: ["Receipt", "receipt"], payment_run: ["Payment run", "payment run"],
  };
  const clock = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", hour: "numeric", minute: "2-digit" });
  const day = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", day: "numeric", month: "short" });

  function loadStyles() {
    const href = "/css/autopilot-activity.css";
    if (document.querySelector(`link[href="${href}"]`)) return;
    const stylesheet = document.createElement("link");
    stylesheet.rel = "stylesheet";
    stylesheet.href = href;
    document.head.append(stylesheet);
  }

  function recordHref({ kind, ref }) {
    const target = subjects[kind];
    return target && ref && Auth.can(...subjectPermissions[kind]) ? `#/${target}/${encodeURIComponent(ref)}` : "";
  }

  function time(at, end) {
    const date = new Date(at);
    const hour = clock.format(date).toLowerCase();
    const range = end ? ` to ${clock.format(new Date(end)).toLowerCase()}` : "";
    return `<time datetime="${esc(at)}">${esc(`${day.format(date)}, ${hour}${range}`)}</time>`;
  }

  function periodSummary(data, period, type = "all") {
    const ofType = (row) => type === "all" || row.record?.kind === type;
    const done = data.done.filter(ofType);
    const handed = data.handed.filter(ofType);
    const invoices = type === "all" || type === "invoice";
    const completed = (...actions) => done.filter((row) => actions.includes(row.action)).length;
    const stopped = handed.length + (invoices ? data.invoice_stops : 0);
    const total = done.length + handed.length + (invoices ? data.invoice_actions : 0);
    const words = [
      [completed("po.issue", "po.send"), "PO", "sent"],
      [completed("rfq.send"), "RFQ", "sent"],
      [completed("request.approve"), "request", "approved"],
    ].filter(([count]) => count > 0).map(([count, noun, verb]) => `${plural(count, noun)} ${verb}`);
    const typeLabel = types.find(([key]) => key === type)[1];
    const periodLabel = periods.find(([key]) => key === period)[1] + (type === "all" ? "" : `, ${typeLabel}`);
    return `<p class="apa-summary"><strong>${esc(periodLabel)}: ${esc(plural(total, "action"))}</strong>
      ${words.map((word) => ` · ${esc(word)}`).join("")}
      ${stopped ? ` · <span class="apa-stopped">${stopped} stopped for a person</span>` : ""}</p>`;
  }

  function expanded(row) {
    const href = recordHref(row.record);
    const [, recordName] = labels[row.record.kind] || labels.default;
    const trail = row.trail.map((step) => `<li class="apa-station${step.handoff ? " apa-handoff" : ""}" data-progress="${esc(step.progress)}">
      <span class="apa-marker" role="img" aria-label="${step.handoff ? "Handed over" : { done: "Done", partial: "In progress", next: "To come" }[step.progress]}">
        ${step.progress === "done" ? "✓" : ""}</span>
      <strong>${esc(step.label)}</strong>
      ${step.at ? time(step.at, step.end) : ""}
      ${step.reason ? `<span class="apa-reason" title="${esc(UI.displayText(step.reason))}">${esc(UI.displayText(step.short_reason || step.reason))}</span>` : ""}
      ${step.due ? `<span>Due ${esc(day.format(new Date(step.due + "T00:00:00+05:30")))}</span>` : ""}
    </li>`).join("");
    return `<td colspan="6">
      <ol class="apa-track" aria-label="Activity trail">${trail}</ol>
      ${href || row.checks_passed.length ? `<div class="apa-detail-foot">
        ${row.checks_passed.length ? `<span><strong>Checks passed</strong>:
          ${row.checks_passed.map((check) => esc(UI.displayText(check))).join(" · ")}</span>` : ""}
        ${href ? `<a class="btn btn-sm" href="${esc(href)}">Open ${esc(recordName)}</a>` : ""}
      </div>` : ""}
    </td>`;
  }

  function table(rows) {
    const body = rows.map((row, index) => {
      const { record } = row;
      const href = recordHref(record);
      const number = href ? `<a class="apa-record" href="${esc(href)}">${esc(record.ref)}</a>`
        : `<span class="apa-record">${esc(record.ref)}</span>`;
      const detailId = `apa-detail-${index}`;
      const title = [(labels[record.kind] || labels.default)[0], row.title, row.subtitle].filter(Boolean).join(" · ");
      return `<tr class="apa-entry${index === 0 ? " is-expanded" : ""}" data-apa-row="${index}">
        <td><button type="button" class="apa-expand" aria-label="Activity trail for ${esc(record.ref)}"
            aria-controls="${detailId}" aria-expanded="${index === 0}"><span aria-hidden="true">›</span></button>
          ${number}<div class="apa-title">${esc(title)}</div></td>
        <td>${esc(row.what)}</td>
        <td class="num">${esc(row.value == null ? "—" : UI.money(row.value, !String(row.value).endsWith(".00")))}</td>
        <td class="nowrap">${time(row.at)}</td>
        <td>${UI.pill(row.status, row.tone)}</td>
        <td>${row.person_action ? UI.statusChip(row.person_action, "waiting") : '<span class="cell-muted">—</span>'}</td>
      </tr><tr class="apa-detail" id="${detailId}"${index === 0 ? "" : " hidden"}>${index === 0 ? expanded(row) : ""}</tr>`;
    }).join("");
    return `<div class="card table-wrap apa-table"><table class="data-table" aria-label="Autopilot activity">
      <thead><tr><th scope="col">Record</th><th scope="col">What Autopilot did</th>
        <th scope="col" class="num">Amount</th><th scope="col">When</th>
        <th scope="col">Status now</th><th scope="col">Person needed</th></tr></thead>
      <tbody>${body}</tbody></table></div>`;
  }

  async function render(container, params = {}) {
    loadStyles();
    const query = { ...Object.fromEntries(new URLSearchParams(params.id || "")), ...params };
    let period = periods.some(([key]) => key === query.period) ? query.period : query.from ? "month" : "week";
    const completedOnly = query.view === "done";
    let type = "all";
    let needsPerson = false;
    let data;
    let visible = [];
    let request = 0;
    const api = params.api || API;
    const chips = (label, options, selected) => UI.filterChips({ label,
      items: options.map(([key, text]) => ({ key, label: text, active: key === selected })) });
    container.innerHTML = `<div class="apa-page" data-automated-report-body>
      <div class="apa-head">
        <h1>Autopilot activity</h1>
        <div class="apa-filters">
          <div data-apa-periods>${chips("Period", periods, period)}</div>
          <div data-apa-types>${chips("Type", types, type)}</div>
          ${completedOnly ? '' : '<label class="apa-toggle"><input type="checkbox" data-apa-person> Needs a person</label>'}
        </div>
      </div>
      <div data-report-content aria-live="polite"></div>
    </div>`;
    const body = container.querySelector("[data-automated-report-body]");
    const output = body.querySelector("[data-report-content]");

    function renderRows() {
      if (!data) return;
      if (completedOnly) {
        const done = data.done.filter((row) => type === "all" || row.record?.kind === type);
        output.innerHTML = `<p class="apa-summary">${esc(plural(done.length, "completed action"))}</p>` +
          DashKit.workList({ showReason: true, empty: "No completed actions in this view", rows: done.map((row) => ({
            record: row.record?.ref, item: row.what, reason: row.reason, time: UI.dateTime(row.at),
            amount: row.value == null ? "" : UI.money(row.value, true),
            href: row.record ? recordHref(row.record) : "", linkOnly: true, action: "Open record",
          })) });
        return;
      }
      visible = data.records.filter((row) =>
        (type === "all" || row.record.kind === type) && (!needsPerson || row.person_action));
      output.innerHTML = periodSummary(data, period, type) + (visible.length ? table(visible)
        : UI.emptyState({ title: "No activity in this view", compact: true }));
    }

    async function load() {
      const pending = ++request;
      data = null;
      output.setAttribute("aria-busy", "true");
      output.innerHTML = UI.loadingState(4, "Loading Autopilot activity…");
      try {
        const search = new URLSearchParams({ period, ...(query.plant ? { plant: query.plant } : {}) });
        const result = await api.getJSON(`/api/autopilot/activity?${search}`);
        if (pending !== request || !body.isConnected) return;
        data = result;
        renderRows();
      } catch (error) {
        if (pending !== request || !body.isConnected) return;
        output.innerHTML = error?.status === 403 ? UI.noAccess({ what: "Autopilot activity" })
          : UI.errorState({ title: "Unable to load Autopilot activity", text: "Reload the page to try again." });
      } finally {
        if (pending === request) output.removeAttribute("aria-busy");
      }
    }

    UI.bindFilterChips(body.querySelector("[data-apa-periods]"), (key) => {
      if (key === period) return;
      period = key;
      Router.rememberFilters?.({ period });
      void load();
    });
    UI.bindFilterChips(body.querySelector("[data-apa-types]"), (key) => {
      type = key;
      renderRows();
    });
    body.querySelector("[data-apa-person]")?.addEventListener("change", (event) => {
      needsPerson = event.target.checked;
      renderRows();
    });
    output.addEventListener("click", (event) => {
      if (event.target.closest("a") || window.getSelection()?.toString()) return;
      const row = event.target.closest("[data-apa-row]");
      if (!row) return;
      const detail = row.nextElementSibling;
      const open = detail.hidden;
      detail.innerHTML = open ? expanded(visible[Number(row.dataset.apaRow)]) : "";
      detail.hidden = !open;
      row.classList.toggle("is-expanded", open);
      row.querySelector(".apa-expand").setAttribute("aria-expanded", String(open));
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
