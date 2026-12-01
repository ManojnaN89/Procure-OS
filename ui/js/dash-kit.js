/** Shared dashboard markup. Put the components inside .dash-kit and route their hash links from the view. */
const DashKit = (() => {
  const esc = escapeHtml;
  const tones = ["danger", "warning", "success", "info", "neutral"];
  const icons = {
    arrow: '<path d="M4 12h15m-6-6 6 6-6 6"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-8h.01"/>',
  };

  const hash = (href) => typeof href === "string" && href.startsWith("#/");
  const tone = (value) => tones.includes(value) ? value : "neutral";
  const timeFormat = new Intl.DateTimeFormat("en-IN", { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: "Asia/Kolkata" });
  const numberFormat = new Intl.NumberFormat("en-IN");

  function date(value) {
    return UI.date(value);
  }

  function dateTime(value) {
    const day = date(value);
    if (day === "—" || /^\d{4}-\d{2}-\d{2}$/.test(value)) return day;
    return day + ", " + timeFormat.format(new Date(value)) + " IST";
  }

  function text(value) {
    return UI.displayText(value);
  }

  function person(value) {
    const name = String(value ?? "").trim();
    return /^(?:(?:asked by|approver:?)\s+)?(?:(?:login|user)\s*[:#]?\s*)?(?:U\d+|\d+)(?:\s+at stop)?$/i.test(name) ? "" : name;
  }

  function paise(value) {
    const parts = /^([+-]?)(\d+)(?:\.(\d{1,2}))?$/.exec(String(value).trim());
    if (!parts) return null;
    const [, sign, whole, fraction = ""] = parts;
    return BigInt(sign + whole + fraction.padEnd(2, "0"));
  }

  function inr(value) {
    if (value == null) return "—";
    const absolute = value < 0n ? -value : value;
    const fraction = String(absolute % 100n).padStart(2, "0");
    return UI.money(`${value < 0n ? "-" : ""}${absolute / 100n}.${fraction}`);
  }

  function icon(key) {
    return Object.hasOwn(icons, key) ? `<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor"
      stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[key]}</svg>` : "";
  }

  function infoIcon(info) {
    return info ? `<span class="dash-info" role="img" tabindex="0" title="${esc(text(info))}" aria-label="${esc(text(info))}">${icon("info")}</span>` : "";
  }

  function tile({ label, value, href, history, change, note = "", sub = note, status = "", info, title = label, tone = "",
    delta = "", deltaHref = "" }) {
    const card = UI.kpi({ label: label || title, value: value ?? "—", sub: status || sub, href: hash(href) ? href : "", tone,
      delta, deltaHref: hash(deltaHref) ? deltaHref : "" });
    const trend = history?.filter(Number.isFinite).length > 1 ? "7-day trend: " + history.map((n) => n ?? "—").join(", ") : "";
    const weekly = Number.isFinite(change?.delta) ? "Weekly change: " + change.delta : "";
    const detail = [info, trend, weekly].filter(Boolean).join(" · ");
    return `<div class="dash-figure">${card}${infoIcon(detail)}</div>`;
  }

  function section({ title, context = "", info, body, controls = "", filters = "", emphasis = false }) {
    return `<section class="dash-section${emphasis ? " dash-section-lead" : ""}">
      <header class="dash-section-head"><div class="dash-section-label"><h2>${esc(title)}</h2>${infoIcon(info)}
        ${context ? `<span class="dash-context">${esc(text(context))}</span>` : ""}</div>
      ${controls}</header>${filters ? `<div class="dash-block-filters">${filters}</div>` : ""}${body}</section>`;
  }

  function related(body, open = false) {
    return body ? `<details class="dash-related"${open ? " open" : ""}><summary>Related work</summary><div class="dash-grid">${body}</div></details>` : "";
  }

  function filters({ label, items }) {
    return UI.filterChips({ label, items });
  }

  function heading(me, today, fallback, count, { place = "" } = {}) {
    const first = String(me?.display_name || "").trim().split(/\s+/)[0];
    const title = count == null ? first ? `Good morning, ${first}` : fallback
      : `${plural(count, "decision")} waiting${first ? ", " + first : ""}`;
    const recommendations = typeof WorkRecommendations !== "undefined" && Auth.can(...WorkRecommendations.permissions);
    return `<div class="dash-identity"><div class="dash-heading-context">
      <span class="dash-context"><time datetime="${esc(today)}">${esc(date(today))}</time>${place ? " · " + esc(place) : ""}</span>
      <button type="button" class="btn btn-sm btn-ghost" data-guide-dashboard>Guide me</button>
      ${recommendations ? `<a class="btn btn-sm btn-ghost" href="${WorkRecommendations.links}">Recommendations</a>` : ""}</div>
      <h1>${esc(first ? title : UI.sentenceCase(title))}</h1></div>`;
  }

  function workRow(row) {
    const item = text(row.item);
    const state = text(row.badge);
    const actionLabel = row.action || "Open";
    const sameLabel = state.trim().toLowerCase() === actionLabel.trim().toLowerCase();
    const receivedQuote = sameLabel && actionLabel === "Check quote";
    const badge = receivedQuote ? "Quote received" : sameLabel ? "" : state;
    const action = receivedQuote ? "Compare" : actionLabel;
    const reason = text(row.reason);
    const owner = person(row.owner);
    const due = row.due || row.actionDue;
    const time = text(row.time) || (due ? date(due) : "");
    const amount = row.amount == null || row.amount === "" ? "" : /^[-+]?\d+(?:\.\d+)?$/.test(String(row.amount))
      ? UI.money(row.amount) : text(row.amount);
    const timeLabel = time ? `<span class="dash-row-time" data-tone="${tone(row.timeTone)}" title="${esc(text(row.timeTitle || time))}">${esc(time)}</span>` : "";
    const status = badge ? UI.statusChip(badge, { danger: "blocked", warning: "waiting", info: "info", success: "done" }[tone(row.tone)]) : "";
    const title = item || row.record;
    const number = row.record || "";
    const linked = hash(row.href);
    const primary = row.primary || row.urgent || row.timeTone === "danger" || row.tone === "danger";
    const context = text(row.context ?? reason);
    const supporting = number !== title ? number : "";
    const label = row.linkOnly ? UI.recordLabel(title, supporting, context) : UI.recordButton(title, supporting, context);
    return `<li class="dash-row" data-dash-row
      data-title="${esc(title)}" data-number="${esc(number)}" data-reason="${esc(reason)}" data-owner="${esc(owner)}"
      data-amount="${esc(amount)}" data-due="${esc(due)}" data-age="${esc(row.time)}" data-decision-id="${esc(row.decisionId || "")}"
      data-href="${esc(row.href)}" data-action="${esc(row.action ? action : "Open document")}" data-next-step="${esc(text(row.nextStep))}">
      <div class="dash-row-content">${row.checkbox || ""}${label}${row.progress || ""}</div>
      <div class="dash-row-status">${status}</div>
      <div class="dash-row-meta">${amount && amount !== "—" ?
        `<strong class="dash-row-amount">${esc(amount)}</strong>` : ""}${timeLabel}</div>
      ${row.actionHtml || (linked ? `<a class="btn btn-sm${primary ? " btn-primary" : ""} dash-row-action" href="${esc(row.href)}"
        aria-label="${esc(action + " " + (number || title))}">${esc(action)}</a>` : "")}
    </li>`;
  }

  function preview(event, root, { decisions, onDecision, onReceipt } = {}) {
    const row = event.target.closest("[data-dash-row]");
    const opener = row?.querySelector("[data-row-open]");
    const direct = event.target.closest("a");
    if (!opener || direct && (!direct.matches(".dash-row-action") || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) ||
        event.target.closest("input, select, summary, [data-record-preview]") ||
        (event.target.closest("button") && !event.target.closest("[data-row-open]"))) return false;
    if (direct) event.preventDefault();
    const { title, number, owner, reason, amount, age, decisionId, href, action, due, nextStep } = row.dataset;
    const complete = (item) => {
      if (onDecision) onDecision(item);
      else row.remove();
    };
    const update = (record) => {
      if (!record.status) return;
      row.querySelector(".dash-row-status").innerHTML = statusBadge(record.status);
      if (record.status !== "draft" && record.status !== "returned") row.querySelector(".draft-submit")?.remove();
    };
    openRow(root, { title, number, owner, reason, amount, href,
      status: row.querySelector(".pill")?.outerHTML, nextStep: nextStep || action,
      facets: [["Due", due ? esc(date(due)) : ""], ["Timing", esc(age)]] },
    opener, { decision: decisions?.find((item) => item.identity === decisionId),
      lookupDecision: !decisions ? decisionId : "", onDecision: complete, onUpdate: update, onReceipt });
    return true;
  }

  function openRow(root, options, opener, { decision, lookupDecision = "", onDecision, onUpdate, onReceipt } = {}) {
    if (decision && decision.kind !== "store_check") {
      DecisionsView.open(root, decision, opener, onDecision);
      return;
    }
    const match = String(options.number || "").match(UI.documentPattern());
    const no = match?.[0] || "";
    const [path, query] = String(options.href || "").split("?");
    const params = new URLSearchParams(query);
    if (path === "#/services" && params.get("po") === no && params.has("line")) {
      DecisionsView.open(root, { kind: "service_confirmation", kind_label: "Service confirmation",
        record: `${no} line ${params.get("line")}`, link: options.href, detail: options.reason, owner: options.owner },
      opener, onDecision);
      return;
    }
    if (no.startsWith("SC-") && Auth.can("material.manage") && StoreCheckView.openPreview) {
      void StoreCheckView.openPreview(root, no, opener, onDecision);
      return;
    }
    if (no.startsWith("PO-") && options.href?.startsWith("#/goods-receipt/inbound") && Auth.can("grn.create")) {
      let host = root.querySelector("[data-dashboard-receive]");
      if (!host) {
        host = document.createElement("div");
        host.dataset.dashboardReceive = "";
        root.append(host);
      }
      void ReceivingView.openOrder(no, opener, host, onReceipt);
      return;
    }
    if (!lookupDecision && onUpdate) {
      const record = { id: no, title: options.title, supplier: options.title };
      const isRecord = (route) => path === `#/${route}/${encodeURIComponent(no)}`;
      const openRecord = no && (isRecord("purchase-orders") && ((settings) => PurchaseOrdersView.previewOrder(no, opener, settings)) ||
        isRecord("rfqs") && ((settings) => RfqsView.previewRfq(no, opener, settings)) ||
        isRecord("requisitions") && ((settings) => RequisitionsView.previewRequest(no, opener, settings)) ||
        isRecord("invoices") && ((settings) => InvoicesView.previewInvoice(settings.host, record, opener, null, onUpdate)) ||
        isRecord("quality-inspection/pending") && Auth.can("grn.inspect") && ((settings) =>
          ReceivingView.previewReceipt(settings.host, record, opener, "pending", (receipt) => {
            if (receipt.inspection !== "pending") onDecision?.();
            else onUpdate(receipt);
          })));
      if (openRecord) {
        let host = root.querySelector(":scope > [data-dashboard-preview]");
        if (!host) {
          host = document.createElement("div");
          host.dataset.dashboardPreview = "";
          root.append(host);
        }
        void openRecord({ host, row: record, onUpdate });
        return;
      }
    }
    const insight = options.insight || UI.insight({ summary: options.reason });
    const base = { id: "dashRecord", items: "", activity: [], ...options, number: no || options.number, insight };
    const panel = UI.openPreview(root, base, { opener });
    TrackView.bindItems(panel);
    const showError = (message) => {
      if (!panel.isConnected) return;
      panel.querySelector(".suite-side-body").insertAdjacentHTML("afterbegin", UI.recordEmpty(message));
    };
    const load = async () => {
      if (path === "#/audit-jobs/failed-jobs" && params.has("taskId")) {
        const cases = await API.getJSON("/api/exceptions?kind=job_failed");
        if (!panel.isConnected) return;
        const job = cases.rows.find((row) => String(row.task_id) === params.get("taskId"));
        if (!job) { showError("This job is no longer waiting for review."); return; }
        ExceptionsView.preview(root, job, opener, (result) => {
          if (result.status === "Reassigned") onUpdate?.(result);
          else onDecision?.();
        });
        return;
      }
      if (path === "#/quality-holds/holds" && params.has("hold")) {
        const getHold = async () => (await API.getJSON("/api/inventory/holds")).holds
          .find((hold) => String(hold.id) === params.get("hold"));
        const hold = await getHold();
        if (!panel.isConnected) return;
        if (!hold) { showError("This stock hold is closed."); return; }
        const openHold = (row) => ReturnsView.previewHold(root, row, opener, async () => {
          try {
            const latest = await getHold();
            const active = root.querySelector("#hold-preview");
            if (!active) return;
            if (latest && Number(latest.left_qty) > 0) openHold(latest);
            else {
              UI.refreshPanel(active, { id: "hold-preview", ...ReturnsView.holdRecord(row),
                status: UI.statusChip("Closed", "done"), nextStep: "View inventory" });
              onDecision?.();
            }
          } catch { UI.toast("Stock updated. Reload to refresh the hold.", "info"); }
        });
        openHold(hold);
        return;
      }
      if (lookupDecision) {
        const queue = await approvals(API);
        if (!panel.isConnected) return;
        const match = queue.items.find((item) => item.identity === lookupDecision) ||
          queue.items.find((item) => item.record === (no || options.number) && item.link === options.href);
        if (match) {
          DecisionsView.open(root, match, opener, onDecision);
          return;
        }
        showError(queue.error ? "Available decisions could not load." : "This decision is no longer waiting for you.");
      }
      if (!/^(?:MO|MR|REQ|RFQ|PO|GRN|SRN|PI|INV|PR|PAY)-/.test(no) || !Auth.can("track.view")) return;
      const data = await TrackView.previewData(no);
      if (!panel.isConnected) return;
      UI.refreshPanel(panel, { ...base, ...data, items: data.items || base.items, activity: data.activity.length ? data.activity : base.activity,
        owner: base.owner || data.owner, amount: base.amount || data.amount, facets: [...new Map([...(base.facets || []), ...(data.facets || [])])],
        insight: data.insight || insight, nextStep: base.nextStep || data.nextStep });
      TrackView.bindItems(panel);
    };
    void load().catch((error) => showError(error?.status === 403 ? "Additional document details are restricted." :
      "Additional document details could not load."));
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
    invoice_authorise: "invoices", invoice_approve: "invoices", "payment_run.approve": "payment-runs" };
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
        due: row.run_date, age_days: 0 });
    }

    const docs = new Map();
    const checked = await Promise.all(candidates.map(async (item) => {
      const route = decisionRoutes[item.kind];
      if (!route) return { item };
      const url = "/api/" + route + "/" + encodeURIComponent(item.record);
      if (!docs.has(url)) docs.set(url, read(url));
      const { data: doc, error } = await docs.get(url);
      const can = item.kind === "award" ? doc?.award_decision?.can_decide :
        item.kind === "invoice_authorise" ? doc?.can_authorise : ["invoice_approve", "payment_run.approve"].includes(item.kind) ? doc?.can_approve :
          doc?.approval?.can_act;
      if (can === false || item.fromAwardProposal && can !== true) return { error, kind: item.kind };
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

  return { tile, section, related, filters, heading, workRow, workList, preview, openRow, chart, date, dateTime, inr, paise, person, text, approvals };
})();
