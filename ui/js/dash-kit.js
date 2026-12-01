/** Shared dashboard markup. Put the components inside .dash-kit and route their hash links from the view. */
const DashKit = (() => {
  const esc = escapeHtml;
  const tones = ["danger", "warning", "success", "info", "neutral"];
  const icons = {
    attention: '<path d="M12 8v4m0 4h.01M10.3 4.5l-7.2 13a1.5 1.5 0 0 0 1.3 2.2h15.2a1.5 1.5 0 0 0 1.3-2.2l-7.2-13a2 2 0 0 0-3.4 0Z"/>',
    source: '<path d="m3 7 9-4 9 4v10l-9 4-9-4V7Zm0 0 9 4 9-4m-9 4v10M7.5 5l9 4"/>',
    quotes: '<path d="M7 3h8l4 4v12a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Zm7 0v5h5M9 12h6m-6 4h6"/>',
    orders: '<path d="M2.5 5h12v12h-3m-5 0h-4V5Zm12 4h4l3 4v4h-2m-5 0h1"/><circle cx="9" cy="17" r="2.5"/><circle cx="17" cy="17" r="2.5"/>',
    arrow: '<path d="M4 12h15m-6-6 6 6-6 6"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-8h.01"/>',
  };

  const hash = (href) => typeof href === "string" && href.startsWith("#/");
  const tone = (value) => tones.includes(value) ? value : "neutral";
  const dateFormat = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", year: "numeric", timeZone: "Asia/Kolkata" });
  const timeFormat = new Intl.DateTimeFormat("en-IN", { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: "Asia/Kolkata" });
  const numberFormat = new Intl.NumberFormat("en-IN");
  const smallWords = new Set(["a", "an", "and", "as", "at", "by", "for", "from", "in", "of", "on", "or", "per", "the", "to", "with"]);

  function titleCase(value) {
    return String(value ?? "").replace(/\b[a-z]+\b/g, (word, position) =>
      position && smallWords.has(word) ? word : word[0].toUpperCase() + word.slice(1));
  }

  function date(value) {
    const parsed = value && new Date(value);
    return parsed && Number.isFinite(parsed.valueOf()) ? dateFormat.format(parsed) : "—";
  }

  function dateTime(value) {
    const day = date(value);
    if (day === "—" || /^\d{4}-\d{2}-\d{2}$/.test(value)) return day;
    return day + ", " + timeFormat.format(new Date(value)) + " IST";
  }

  function text(value) {
    return String(value ?? "")
      .replace(/(?<![\w-])\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?(?![\w-])/g, (raw) => date(raw))
      .replace(/([−-]?)₹[ \u00a0]*([−-]?)(\d+(?:,\d+)*(?:\.\d{1,2})?)(?!\d|\.\d)/g,
        (_, before, after, amount) => inr(paise((before || after ? "-" : "") + amount.replaceAll(",", ""))));
  }

  function person(value) {
    const name = String(value ?? "").trim();
    return /^(?:(?:asked by|approver:?)\s+)?(?:(?:login|user)\s*[:#]?\s*)?(?:U\d+|\d+)(?:\s+at stop)?$/i.test(name) ? "" : name;
  }

  function paise(value) {
    const parts = /^(-?)(\d+)(?:\.(\d{1,2}))?$/.exec(String(value));
    if (!parts) return null;
    const [, sign, whole, fraction = ""] = parts;
    return BigInt(sign + whole + fraction.padEnd(2, "0"));
  }

  function inr(paise) {
    if (paise == null) return "—";
    if (paise === 0n) return "₹0";
    const absolute = paise < 0n ? -paise : paise;
    const fraction = String(absolute % 100n).padStart(2, "0");
    return `${paise < 0n ? "−" : ""}₹${numberFormat.format(absolute / 100n)}.${fraction}`;
  }

  function icon(key) {
    return Object.hasOwn(icons, key) ? `<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor"
      stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[key]}</svg>` : "";
  }

  // History is seven oldest-first daily observations. A null marks an unobserved day.
  function sparkline(history) {
    if (!Array.isArray(history)) return "";
    const values = history.slice(-7);
    const valid = values.filter(Number.isFinite);
    if (valid.length < 2) return "";
    const low = Math.min(...valid);
    const range = Math.max(...valid) - low;
    const points = values.map((value, index) => Number.isFinite(value)
      ? [4 + 76 * index / (values.length - 1), range ? 25 - 20 * (value - low) / range : 15] : null);
    const path = points.map((point, index) => point ? (points[index - 1] ? "L" : "M") + point.join(",") : "").join(" ");
    return `<svg class="dash-sparkline" viewBox="0 0 84 30" role="img" aria-label="Seven-day trend, oldest to newest">
      <title>${esc(values.map((value) => Number.isFinite(value) ? value : "No observation").join(", "))}</title>
      <path d="${path}" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
      ${points.filter(Boolean).map(([x, y]) => `<circle cx="${x}" cy="${y}" r="2" fill="currentColor"/>`).join("")}
    </svg>`;
  }

  // Pass the comparison as {delta, tone}; the caller decides what an increase means.
  function changeChip(change) {
    if (!Number.isFinite(change?.delta)) return "";
    const { delta } = change;
    const direction = delta > 0 ? "▲" : delta < 0 ? "▼" : "";
    const words = delta > 0 ? "Up " + delta : delta < 0 ? "Down " + Math.abs(delta) : "No change";
    return `<span class="dash-chip dash-change" data-tone="${tone(change.tone)}" aria-label="${words} vs last week">
      <span aria-hidden="true">${direction} ${delta ? Math.abs(delta) : "No change"}</span> vs last week</span>`;
  }

  function infoIcon(info) {
    return info ? `<span class="dash-info" role="img" tabindex="0" title="${esc(text(info))}" aria-label="${esc(text(info))}">${icon("info")}</span>` : "";
  }

  function tile({ label, value, href, tint = 1, symbol, history, change, note = "", status = "", info, title = label }) {
    const url = hash(href);
    const tag = url ? "a" : "div";
    const message = status || (value == null ? note : "");
    const card = `<${tag} class="dash-tile" data-tint="${[1, 2, 3, 4].includes(tint) ? tint : 1}"${url ? ` href="${esc(href)}"` : ""}>
      <div class="dash-tile-top">${symbol ? `<span class="dash-tile-icon">${icon(symbol)}</span>` : ""}
        ${url ? `<span class="dash-tile-arrow">${icon("arrow")}</span>` : ""}</div>
      <div class="dash-tile-reading"><strong class="dash-tile-value">${esc(value == null ? "—" : text(value))}</strong>${sparkline(history)}</div>
      <div class="dash-tile-label">${esc(titleCase(label || title))}</div>
      ${changeChip(change)}${message ? `<span class="dash-tile-note">${esc(message)}</span>` : ""}
    </${tag}>`;
    return info ? `<div class="dash-figure">${card}${infoIcon(info)}</div>` : card;
  }

  function section({ title, context = "", info, body, controls = "", emphasis = false }) {
    return `<section class="dash-section${emphasis ? " dash-section-lead" : ""}">
      <header class="dash-section-head"><div class="dash-section-label"><h2>${esc(titleCase(title))}</h2>${infoIcon(info)}
        ${context ? `<span class="dash-context">${esc(text(context))}</span>` : ""}</div>
      ${controls}</header>${body}</section>`;
  }

  function filters({ label, items }) {
    return `<div class="dash-filters" role="group" aria-label="${esc(label)}">
      ${items.map((item) => `<button type="button" class="dash-filter" data-dash-filter="${esc(item.key)}"
        aria-pressed="${Boolean(item.active)}" title="${esc(item.description || item.label)}">${esc(item.label)}
        <span>${esc(item.count)}</span></button>`).join("")}</div>`;
  }

  function workRow(row) {
    const item = text(row.item);
    const badge = text(row.badge);
    const reason = text(row.reason);
    const owner = person(row.owner);
    const summary = [reason, owner].filter(Boolean).join(" · ");
    const time = text(row.time);
    const amount = text(row.amount);
    const timeLabel = time ? `<span class="dash-row-time" data-tone="${tone(row.timeTone)}" title="${esc(text(row.timeTitle || time))}">${esc(time)}</span>` : "";
    return `<li class="dash-row" data-dash-row>
      <div class="dash-row-content">
        <div class="dash-row-heading">
          <strong class="dash-row-record" title="${esc(row.record)}">${esc(row.record)}</strong>
          ${item ? `<span class="dash-row-item" title="${esc(item)}">${esc(item)}</span>` : ""}
          ${badge ? `<span class="dash-chip dash-row-badge" data-tone="${tone(row.tone)}" title="${esc(badge)}">${esc(badge)}</span>` : ""}
        </div>
        ${summary ? `<div class="dash-row-sub"><span title="${esc(reason || owner)}">${esc(reason || owner)}</span>
          ${reason && owner ? `<span class="dash-row-owner" title="${esc(summary)}">${esc(owner)}</span>` : ""}</div>` : ""}
      </div>
      ${amount ? `<div class="dash-row-meta"><span class="dash-row-amount" title="${esc(text(row.amountTitle || amount))}">${esc(amount)}</span>${timeLabel}</div>` : timeLabel}
      ${hash(row.href) ? `<a class="dash-button dash-row-action" href="${esc(row.href)}"
        aria-label="${esc((row.action || "Open") + " " + row.record)}">${esc(row.action || "Open")}</a>` : ""}
    </li>`;
  }

  function notice(error, empty, partial = false) {
    if (!error) return empty ? `<p class="dash-empty">${esc(empty)}</p>` : "";
    return `<p class="dash-empty" role="status">${partial ? "Some records could not load." : "Unable to load records. Reload the page to try again."}</p>`;
  }

  function workList({ rows, limit = rows.length, viewAllHref, viewAllLabel, empty = "No matching records", error }) {
    if (!rows.length) return notice(error, empty);
    return `<ul class="dash-work-list">${rows.slice(0, limit).map(workRow).join("")}</ul>
      ${notice(error, "", true)}
      ${hash(viewAllHref) ? `<div class="dash-list-foot"><a class="dash-text-link" href="${esc(viewAllHref)}">
        ${esc(viewAllLabel || "View all (" + rows.length + ")")}${icon("arrow")}</a></div>` : ""}`;
  }

  function scaleFor(points, currency = false) {
    const high = Math.max(1, ...points.map((point) => point.size));
    const unit = 10 ** Math.floor(Math.log10(Math.max(1, high / 4)));
    const intervals = high / (4 * unit);
    const step = (currency ? [1, 2, 2.5, 5, 10].find((n) => n >= intervals) || 10 : Math.ceil(intervals)) * unit;
    const max = Math.ceil(high / step) * step;
    return { max, ticks: Array.from({ length: Math.round(max / step) + 1 }, (_, index) => index * step) };
  }

  function rupeeTick(value) {
    for (const [divisor, suffix] of [[1e7, "Cr"], [1e5, "L"], [1e3, "K"]]) {
      if (value >= divisor) return `₹${numberFormat.format(value / divisor)}${suffix}`;
    }
    return `₹${numberFormat.format(value)}`;
  }

  function chartMark(point, index, max, body) {
    const linked = hash(point.href);
    const tag = linked ? "a" : "div";
    const caption = (point.fullLabel || point.label) + " · " + pointValue(point);
    const markTone = point.tone && tone(point.tone);
    const colour = markTone === "neutral" ? "muted" : markTone || "chart-" + (index % 5 + 1);
    return `<${tag} class="dash-mark" ${linked ? `href="${esc(point.href)}" aria-label="${esc(caption)}"` : ""} title="${esc(caption)}"
      style="--dash-proportion:${100 * (point.size ?? 0) / max}%;--dash-mark:var(--dash-${colour})">
      ${body}</${tag}>`;
  }

  function pointValue(point) {
    return point.text == null ? (point.size == null ? "—" : numberFormat.format(point.size)) : text(point.text);
  }

  function barChart(points, axis, max, ticks, stacked) {
    const currency = axis === "₹";
    const tickText = currency ? rupeeTick : (value) => numberFormat.format(value);
    return `<div class="dash-bars${stacked ? " dash-bars-stacked" : ""}">${points.map((point, index) => chartMark(point, index, max,
      `<span class="dash-bar-label">${esc(point.label)}</span><span class="dash-bar-track" aria-hidden="true"><span></span></span>
      <strong class="dash-mark-value">${esc(pointValue(point))}</strong>`)).join("")}
      <div class="dash-bar-axis" aria-hidden="true"><div class="dash-bar-ticks">${ticks.map((tick) => `<span>${esc(tickText(tick))}</span>`).join("")}</div>
        ${currency ? "" : `<span>${esc(axis)}</span>`}</div></div>`;
  }

  function columnChart(points, axis, max, ticks) {
    return `<div class="dash-columns"><span class="dash-axis-title">${esc(axis)}</span>
      <div class="dash-column-grid" style="--dash-columns:${points.length}">
        <div class="dash-column-axis" aria-hidden="true">${ticks.map((tick) =>
          `<span class="dash-column-tick" style="--dash-position:${100 * tick / max}%"><span>${numberFormat.format(tick)}</span></span>`).join("")}</div>
        ${points.map((point, index) => chartMark(point, index, max, `<span class="dash-column-track">
          <span class="dash-column-fill" aria-hidden="true"></span>${point.size > 0 ? `<strong class="dash-mark-value">${esc(pointValue(point))}</strong>` : ""}</span>
          <span class="dash-column-label">${esc(point.label)}${point.size > 0 ? "" : ` <strong class="dash-mark-value dash-zero-value">· ${esc(pointValue(point))}</strong>`}</span>`)).join("")}
      </div></div>`;
  }

  // Points use {label, fullLabel?, size, text?, href?, tone?}; size is a nonnegative number.
  function chart({ title, context, info, points, orientation = "bar", axis, error, empty, stacked = false }) {
    const { max, ticks } = scaleFor(points, axis === "₹" && orientation === "bar");
    const hasMarks = points.some((point) => point.size > 0);
    const plot = hasMarks ? (orientation === "column" ? columnChart(points, axis, max, ticks) : barChart(points, axis, max, ticks, stacked)) :
      `<div class="dash-chart-summary">${points.map((point, index) => chartMark(point, index, max,
        `<span>${esc(point.label)}</span><strong class="dash-mark-value">${esc(pointValue(point))}</strong>`)).join("")}
        ${points.length ? "" : notice(error, empty || "No matching records")}</div>`;
    return section({ title, context, info, body: plot + notice(points.length && error, "", true) });
  }

  // All personal approval surfaces use these rows. Record reads enrich the list and
  // check named decisions. A proposal's permission alone does not assign a named step.
  const decisionRoutes = { request_approval: "requisitions", order_approval: "purchase-orders", award: "rfqs",
    invoice_authorise: "invoices", invoice_approve: "invoices" };
  const proposalRecords = {
    "rfq.award_approve": ["rfqs", "rfq_no"], "rfq.award_short": ["rfqs", "rfq_no", "rfq"],
    "rfq.send": ["rfqs", "rfq_no", "rfq"], "invoice.release_block": ["invoices", "invoice"],
    "payment_run.approve": ["payments", "run_no"], "po.accept_variance": ["purchase-orders", "po_no"],
    "po.reduce_source": ["purchase-orders", "po_no"], "po.supplier_price": ["purchase-orders", "po_no"],
    "supplier.set_status": ["vendors", "supplier"], "supplier.set_bank": ["vendors", "supplier"],
    "supplier.approve_category": ["vendors", "supplier"], "contract.price_version": ["contracts", "contract"],
    "forward_buy.approve": ["requisitions", "request_no"],
  };

  function recordAt(link, route) {
    const prefix = "#/" + route + "/";
    if (!link?.startsWith(prefix)) return "";
    try { return decodeURIComponent(link.slice(prefix.length).split(/[/?#]/)[0]); }
    catch { return ""; }
  }

  async function approvals(api) {
    const read = async (url) => {
      try { return { data: await api.getJSON(url) }; }
      catch (error) { return { error }; }
    };
    const [queue, workspace, runs] = await Promise.all([
      read("/api/decisions"), read("/api/workspace"), read("/api/payment-runs?mine=true"),
    ]);
    const raw = queue.data?.items || [];
    const proposalsNeeded = raw.some((item) => /^proposal \d+$/i.test(item.record));
    const releaseNeeded = raw.some((item) => item.kind === "invoice.release_block");
    const [proposals, releases] = await Promise.all([
      proposalsNeeded ? read("/api/admin/proposals?status=pending") : {},
      releaseNeeded ? read("/api/exceptions?kind=invoice&mine=true") : {},
    ]);
    const byId = new Map((proposals.data || []).map((row) => [String(row.id), row]));
    let proposalError = proposals.error;
    const named = raw.filter((item) => ["rfq.award_approve", "invoice.release_block"].includes(item.kind));
    const missing = [...new Set(named.map((item) => /^proposal (\d+)$/i.exec(item.record)?.[1]))]
      .filter((id) => id && !byId.has(id));
    await Promise.all(missing.map(async (id) => {
      const result = await read("/api/admin/proposals?status=pending&proposal_id=" + encodeURIComponent(id));
      proposalError ||= result.error;
      for (const row of result.data || []) byId.set(String(row.id), row);
    }));
    const sections = new Map((workspace.data?.sections || []).map((section) => [section.key, section.rows]));
    const ownReleases = new Set((sections.get("releases") || []).map((row) => String(row.id)));
    const releaseRows = new Map((releases.data?.rows || []).filter((row) => row.kind === "invoice" && row.mine).map((row) => [row.ref, row]));
    const recordLink = (route, record) => "#/" + route + "/" + encodeURIComponent(record);
    const candidates = raw.flatMap((item) => {
      const id = /^proposal (\d+)$/i.exec(item.record)?.[1];
      const proposal = byId.get(id);
      const [route, ...fields] = proposalRecords[item.kind] || [];
      const record = route && (recordAt(item.link, route) || fields.map((field) => proposal?.payload?.[field]).find(Boolean) ||
        (proposal?.document && recordAt(proposal.document, route)));
      if (item.kind === "payment_run.approve") return [];
      if (item.kind === "invoice.release_block") {
        const assigned = id ? ownReleases.has(id) : record && releaseRows.has(record);
        if (!assigned && !(workspace.error && record && releaseRows.has(record))) return [];
        if (record && releases.data && !releaseRows.has(record)) return [];
      }
      if (item.kind === "rfq.award_approve" && !record) return [];
      const kind = item.kind === "rfq.award_approve" ? "award" : item.kind;
      const ref = String(record || item.record);
      return [{ ...item, kind, record: ref, link: record ? recordLink(route, ref) : item.link,
        proposal_id: id, proposal, fromAwardProposal: item.kind === "rfq.award_approve",
        owner: releaseRows.get(ref)?.owner }];
    });

    for (const [key, kind, label] of [["bills_to_authorise", "invoice_authorise", "Bill authorisation"],
      ["bills_to_approve", "invoice_approve", "Bill approval"]]) {
      for (const row of sections.get(key) || []) {
        const record = recordAt(row.link, "invoices");
        if (record) candidates.push({ kind, kind_label: label, what: record, record, link: row.link, detail: row.label, age_days: 0 });
      }
    }
    for (const row of runs.data || []) {
      if (row.status && row.status !== "proposed") continue;
      candidates.push({ kind: "payment_run.approve", kind_label: "Payment run", record: String(row.id), what: row.id,
        detail: "Scheduled bank run", link: recordLink("payments", row.id), value: row.total, owner: row.owner,
        due: row.run_date, age_days: 0, verifyRun: Boolean(row.status) });
    }

    const docs = new Map();
    const checked = await Promise.all(candidates.map(async (item) => {
      const route = decisionRoutes[item.kind] || (item.verifyRun ? "payment-runs" : "");
      if (!route) return { item };
      const url = "/api/" + route + "/" + encodeURIComponent(item.record);
      if (!docs.has(url)) docs.set(url, read(url));
      const { data: doc, error } = await docs.get(url);
      const can = item.kind === "award" ? doc?.award_decision?.can_decide :
        item.kind === "invoice_authorise" ? doc?.can_authorise : item.kind === "invoice_approve" || item.verifyRun ? doc?.can_approve :
          doc?.approval?.can_act;
      if (can === false || (item.fromAwardProposal || item.verifyRun) && can !== true) return { error, kind: item.kind };
      return { item: { ...item, doc, value: item.value ?? doc?.total, due: item.due || doc?.run_date }, error, kind: item.kind };
    }));
    const unique = new Map();
    for (const { item } of checked) {
      if (!item) continue;
      const identity = item.kind + ":" + (item.proposal_id && item.kind !== "award" ? item.proposal_id : item.record);
      const previous = unique.get(identity);
      if (!previous || previous.fromAwardProposal && !item.fromAwardProposal) unique.set(identity, { ...item, identity });
    }
    const items = [...unique.values()].sort((a, b) => (b.age_days || 0) - (a.age_days || 0) || a.record.localeCompare(b.record));
    const readError = queue.error || workspace.error || proposalError || releases.error || (runs.error?.status !== 403 && runs.error);
    const detailErrors = new Map(checked.filter((row) => row.error).map((row) => [row.kind, row.error]));
    return { items, as_of: queue.data?.as_of || workspace.data?.as_of, error: readError || detailErrors.values().next().value, detailErrors };
  }

  return { tile, section, filters, workList, chart, date, dateTime, inr, paise, person, text, approvals };
})();
