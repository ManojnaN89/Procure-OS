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

  /** The log in one list: orders in the undo window, what Autopilot did, and what it stopped for a person. */
  function logRows(data) {
    const going = (data.outgoing || []).map((item) => ({
      kind: "going", record: item.record, at: item.expires_at, what: "Issued PO", reason: "Goes out to the supplier when the undo window closes",
      passed: [], value: item.value, undo: item.can_undo ? item : null, expires: item.expires_at,
    }));
    // an order a person undid stays listed, with who undid it and why
    const undone = (data.undone || []).map((item) => ({
      kind: "undone", record: item.record, at: item.at, what: "Issued PO", passed: [], value: item.value,
      reason: `Undone by ${item.by || "a buyer"}: ${item.reason || ""}`,
    }));
    const done = data.done.map((item) => ({ kind: "done", ...item, passed: item.passed || [] }));
    const handed = data.handed.map((item) => ({
      kind: item.state === "closed" ? "taken" : "stopped", ...item, reason: item.why, passed: item.passed || [],
    }));
    return [...going, ...undone, ...done, ...handed].sort((a, b) => String(b.at).localeCompare(String(a.at)));
  }

  /** Why Autopilot stopped, grouped: "Over ₹50,000 · 2" in the order of how often. */
  function stopReasons(handed) {
    const counts = new Map();
    for (const item of handed) counts.set(item.short_reason, (counts.get(item.short_reason) || 0) + 1);
    return [...counts].sort((a, b) => b[1] - a[1]);
  }

  function summary(data, period, type) {
    const ofType = (row) => type === "all" || row.record?.kind === type;
    const done = data.done.filter(ofType);
    const handed = data.handed.filter(ofType);
    const stopped = handed.filter((row) => row.state !== "closed");
    const periodLabel = periods.find(([key]) => key === period)[1];
    // all types: the page's own total (a purchase counts once, at its largest step); one type: the sum of its rows
    const value = type === "all" ? (data.summary.done_value == null ? "—" : UI.wholeMoney(data.summary.done_value))
      : money(done.reduce((sum, row) => sum + (paise(row.value) ?? 0n), 0n));
    const reasons = stopReasons(stopped);
    return `<section class="apa-summary" aria-label="${esc(periodLabel)} summary">
      ${UI.statStrip([
        { label: `Done · ${periodLabel.toLowerCase()}`, value: done.length },
        { label: "Value done", value },
        { label: "Stopped for a person", value: stopped.length },
      ], "Autopilot summary")}
      ${reasons.length ? `<p class="apa-why"><strong>Why it stopped</strong> ${reasons.map(([reason, count]) =>
        `<span>${esc(UI.displayText(reason))} · ${count}</span>`).join("")}</p>` : ""}</section>`;
  }

  const RESULT = {
    done: ["Completed", "approved"], going: ["Going out", "sent"], stopped: ["Stopped for a person", "waiting"],
    taken: ["A person took over", "draft"], undone: ["Undone", "draft"],
  };

  function remaining(expires) {
    const minutes = Math.max(0, Math.ceil((Date.parse(expires) - Date.now()) / 60000));
    return minutes ? `${minutes >= 60 ? `${Math.floor(minutes / 60)}h ` : ""}${minutes % 60}m left` : "Window closed";
  }

  function checksCell(row) {
    if (!row.passed.length) return '<span class="cell-muted">—</span>';
    const shown = row.passed.slice(0, 2).map((check) => `<li>${esc(UI.displayText(check))}</li>`).join("");
    const more = row.passed.length > 2 ? `<li title="${esc(row.passed.slice(2).join(" · "))}">+${row.passed.length - 2} more</li>` : "";
    return `<ul class="apa-checks"><li class="apa-checks-count">${esc(plural(row.passed.length, "check"))} passed</li>${shown}${more}</ul>`;
  }

  function table(rows) {
    const body = rows.map((row, index) => {
      const href = row.record ? recordHref(row.record) : "";
      const doc = !row.record ? "" : href ? `<a class="apa-record" href="${esc(href)}">${esc(row.record.ref)}</a>`
        : `<span class="apa-record">${esc(row.record.ref)}</span>`;
      const [result, tone] = RESULT[row.kind];
      const detail = row.kind === "going" ? remaining(row.expires)
        : row.kind === "stopped" ? (row.owner ? `Waiting for ${row.owner}` : "Waiting for a person")
        : row.kind === "taken" ? (row.owner || "") : "";
      const value = row.value == null ? "" : `<div class="apa-title">${esc(UI.wholeMoney(row.value))}</div>`;
      const undo = row.undo ? `<button type="button" class="btn btn-sm" data-apa-undo="${index}">Undo</button>` : "";
      return `<tr data-apa-row="${index}">
        <td class="nowrap">${time(row.at)}</td>
        <td>${esc(row.what)}<div class="apa-title">${esc(UI.displayText(row.reason || ""))}</div>${value}</td>
        <td>${doc}</td>
        <td>${checksCell(row)}</td>
        <td>${UI.pill(result, tone)}${detail ? `<div class="apa-title">${esc(detail)}</div>` : ""}</td>
        <td class="num">${undo}</td></tr>`;
    }).join("");
    return `<div class="card table-wrap apa-table"><table class="data-table" aria-label="Autopilot log">
      <thead><tr><th scope="col">When</th><th scope="col">What Autopilot did</th><th scope="col">Document</th>
        <th scope="col">Checks passed</th><th scope="col">Result</th><th scope="col" class="num">Undo</th></tr></thead>
      <tbody>${body}</tbody></table></div>`;
  }

  /** The Undo of an order in its window: a reason, then the order is withdrawn (the one undo the dashboard also uses). */
  function undoRow(cell, row, api, onDone) {
    cell.innerHTML = `<form class="apa-undo"><input name="reason" aria-label="Reason for undoing ${esc(row.record.ref)}" placeholder="Reason" required>
      <button class="btn btn-sm" type="submit">Undo order</button><button class="btn btn-sm" type="button" data-apa-cancel>Cancel</button>
      <span role="status" class="cell-muted"></span></form>`;
    const form = cell.querySelector("form");
    form.elements.reason.focus();
    form.querySelector("[data-apa-cancel]").onclick = () => onDone(false);
    form.onsubmit = async (event) => {
      event.preventDefault();
      const status = form.querySelector("[role=status]");
      const reason = form.elements.reason.value.trim();
      if (!reason) { status.textContent = "Enter a reason"; return; }
      try {
        const result = await api.postJSON(`/api/purchase-orders/${encodeURIComponent(row.record.ref)}/undo`,
          { version: row.record.version, reason });
        if (!result.ok) throw new Error(typeof result.data?.detail === "string" ? result.data.detail : "Undo unavailable");
        onDone(true);
      } catch (error) {
        status.textContent = error.message || "Undo unavailable";
      }
    };
  }

  async function render(container, params = {}) {
    loadStyles();
    const query = { ...Object.fromEntries(new URLSearchParams(params.id || "")), ...params };
    let period = periods.some(([key]) => key === query.period) ? query.period : query.from ? "month" : query.record ? "recent" : "week";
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
      const ofType = (row) => type === "all" || row.record?.kind === type;
      visible = logRows(data).filter((row) => ofType(row) && (!needsPerson || row.kind === "stopped")
        && (!completedOnly || row.kind === "done") && (!query.record || row.record?.ref === query.record));
      const only = query.record ? `<p class="cell-muted" data-apa-record>Showing ${esc(query.record)} only · <a href="#/automated-report">Show all</a></p>` : "";
      output.innerHTML = UI.autopilotNote(data.policy?.mode) + only + summary(data, period, type) + (visible.length ? table(visible)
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
      const button = event.target.closest("[data-apa-undo]");
      if (!button) return;
      const row = visible[Number(button.dataset.apaUndo)];
      undoRow(button.closest("td"), row, api, (undone) => { if (undone) void load(); else renderRows(); });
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
