/**
 * The role home boards (Operations, Buyer, Manager, Finance, Admin): one frame for every role. The server works out
 * every figure and every sentence (GET /api/workspace/board/{board}); this file only draws them, with the charts as
 * plain inline SVG. A row opens its record's full page; the Autopilot line counts today's work from its own page's API.
 */
const HomeBoard = (() => {
  const esc = escapeHtml;
  const NS = 'xmlns="http://www.w3.org/2000/svg"';
  const SHOWN = 8;
  // who may read the Autopilot log (autopilot_api.LOG_READ); the line is left out for anyone else
  const LOG_READERS = ["admin.settings", "admin.rules", "mrp.run", "material.manage", "request.approve", "rfq.send",
    "po.create", "po.approve", "grn.create", "budget.manage"];
  const dateLine = new Intl.DateTimeFormat("en-IN", {
    weekday: "long", day: "numeric", month: "long", year: "numeric", timeZone: "Asia/Kolkata",
  });
  const shortDay = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", timeZone: "Asia/Kolkata" });

  const arrow = '<i class="ti ti-arrow-right" aria-hidden="true"></i>';
  const toNumber = (value) => Number(value) || 0;

  function header(data) {
    const day = dateLine.format(new Date(data.as_of + "T12:00:00+05:30"));
    const names = data.places || [];
    const placeLabel = names.length > 1 ? plural(names.length, "location") : names[0];
    const places = placeLabel ? ` · ${placeLabel}` : "";
    const action = data.action ? `<a class="btn btn-primary" href="${esc(data.action.href)}">${esc(data.action.label)}${arrow}</a>` : "";
    const title = data.headline ? `<h1>${esc(UI.displayText(data.headline))}</h1>` : "";
    return `<header class="hb-head"><div><div class="hb-date">${esc(day + places)}</div>
      ${title}</div>${action}</header>`;
  }

  function figures(kpis) {
    return UI.kpiRow(kpis.map((k) => ({ label: k.label, value: k.value, sub: k.sub, href: k.href, tone: k.tone })), "Key figures");
  }

  function chip(text, tone) {
    const kind = tone === "red" ? "blocked" : tone === "amber" ? "waiting" : "muted";
    return text ? UI.pill(text, kind, { dot: false }) : "";
  }

  /** The row's one button: the soft Next step, its verb from the standard list, spoken with the record it opens. */
  function step(item, record) {
    const verb = UI.stepVerb(item.action);
    return UI.nextStep(verb, { href: item.href || "#", aria: `${verb} ${record}` });
  }

  /** The Manager's list: the same columns as the Approvals inbox (number and what, type, due, value, Next step); the type is
   * plain words, as the inbox writes it, and the date is short ("23 Dec"). */
  function flatRow(item) {
    const number = item.href ? `<a class="hb-no" href="${esc(item.href)}">${esc(item.record)}</a>` : `<span class="hb-no">${esc(item.record)}</span>`;
    return `<li class="hb-row hb-flat" data-href="${esc(item.href || "")}">
      <div class="hb-what"><div class="hb-title">${number}</div><div class="hb-detail">${esc(UI.displayText(item.detail || ""))}</div></div>
      <div class="hb-reason hb-type">${esc(item.reason || "")}</div>
      <div class="hb-due">${item.due ? esc(UI.listDate(item.due)) : '<span class="cell-muted">—</span>'}</div>
      <div class="hb-amount">${item.amount != null ? UI.listMoney(item.amount) : '<span class="cell-muted">—</span>'}</div>
      <div class="hb-act">${step(item, item.record)}</div></li>`;
  }

  function row(item) {
    const tile = `<span class="hb-tile${item.tone ? ` is-${esc(item.tone)}` : ""}" aria-hidden="true"><i class="ti ti-${esc(item.icon || "file-text")}"></i></span>`;
    const number = item.record ? (item.href ? `<a class="hb-no" href="${esc(item.href)}">${esc(item.record)}</a>` : `<span class="hb-no">${esc(item.record)}</span>`) : "";
    const others = (item.links || []).map((link) => `<a class="hb-no" href="${esc(link.href)}">${esc(link.no)}</a>`);
    const detail = [number ? esc(UI.displayText(item.title || "")) : "", esc(UI.displayText(item.detail || "")), ...others].filter(Boolean).join(" · ");
    const figure = item.amount != null ? UI.listMoney(item.amount) : esc(item.when || "");
    const note = item.note ? `<div class="hb-note">${esc(UI.displayText(item.note))}</div>` : "";
    return `<li class="hb-row" data-href="${esc(item.href || "")}">${tile}
      <div class="hb-what"><div class="hb-title">${number || esc(UI.displayText(item.title))}</div>${detail ? `<div class="hb-detail">${detail}</div>` : ""}</div>
      <div class="hb-reason">${chip(item.reason, item.tone)}</div>
      <div class="hb-amount">${figure}${note}</div>
      <div class="hb-act">${item.href ? step(item, item.record || item.title) : ""}</div></li>`;
  }

  function queue(rows, data = {}) {
    const flat = data.board === "manager";
    const shown = data.queue_limit || SHOWN;
    const draw = flat ? flatRow : row;
    const head = flat ? `<div class="hb-flat-head" aria-hidden="true"><span>Number</span><span>Type</span><span>Due</span><span class="hb-amount">Value</span><span class="hb-act">Next step</span></div>` : "";
    const list = rows.length ? head + `<ol class="hb-queue">${rows.slice(0, shown).map(draw).join("")}</ol>` +
      (rows.length > shown && !flat ? `<details class="hb-more"><summary>Show all (${rows.length})</summary>
        <ol class="hb-queue">${rows.slice(shown).map(draw).join("")}</ol></details>` : "")
      : `<div class="hb-empty">Nothing needs you now.</div>`;
    const counter = flat && rows.length > shown ? `${shown} of ${rows.length}` : rows.length;
    const all = flat && data.queue_href && rows.length ? `<a class="hb-all" href="${esc(data.queue_href)}">View all ${rows.length}</a>` : "";
    return `<section class="card hb-card" aria-labelledby="hbQueueTitle"><div class="hb-card-head">
      <div class="hb-title-row"><h2 id="hbQueueTitle">Needs you now</h2><span class="hb-count">${counter}</span></div>${all}</div>${list}</section>`;
  }

  // ---- the Recommendations panel: open, or one slim bar, remembered for each login -------------------------------------

  const recsKey = () => {
    const me = typeof Auth !== "undefined" ? Auth.me : null;
    return me?.tenant && me.user_id != null ? `p2p.recommendations.collapsed:${me.tenant}:${me.user_id}` : null;
  };

  function recsCollapsed() {
    const key = recsKey();
    try { return key != null && localStorage.getItem(key) === "true"; } catch { return false; /* storage blocked */ }
  }

  function rememberRecs(collapsed) {
    const key = recsKey();
    try { if (key) localStorage.setItem(key, String(collapsed)); } catch { /* storage blocked */ }
  }

  const recsLabel = (count, collapsed) => collapsed ? `Recommendations · ${count}` : "Recommendations";

  /** One recommendation; the Combine card names its requisitions as links and does the combining from one button. */
  function recommendation(r, index) {
    if (r.kind !== "combine") {
      return `<div class="hb-rec"><div class="hb-rec-area">${esc(r.area)}</div>
        <div class="hb-rec-fig">${esc(UI.displayText(r.figure))}</div><div class="hb-rec-why">${esc(UI.displayText(r.why))}</div>
        <a class="hb-rec-go" href="${esc(r.href)}">${esc(r.action)}${arrow}</a></div>`;
    }
    const links = r.links.map((link) => `<a class="hb-no" href="${esc(link.href)}">${esc(link.no)}</a>`).join(", ");
    const go = r.how
      ? `<button type="button" class="hb-rec-go" data-combine="${index}">${esc(r.action)}${arrow}</button>`
      : `<a class="hb-rec-go" href="${esc(r.href)}">${esc(r.action)}${arrow}</a>`;
    return `<div class="hb-rec" data-rec="combine"><div class="hb-rec-area">${esc(r.area)}</div>
      <div class="hb-rec-fig">${esc(UI.displayText(r.figure))}</div><div class="hb-rec-why">${links}</div>${go}</div>`;
  }

  function recommendations(recs, collapsed = false) {
    if (!recs.length) return "";
    return `<aside class="hb-recs${collapsed ? " is-collapsed" : ""}" aria-labelledby="hbRecsTitle"><div class="hb-card-head">
      <h2 id="hbRecsTitle"><button type="button" class="hb-recs-toggle" data-recs-toggle aria-expanded="${!collapsed}" aria-controls="hbRecsBody">
        <i class="ti ti-sparkles" aria-hidden="true"></i><span data-recs-label>${esc(recsLabel(recs.length, collapsed))}</span>
        <i class="ti ti-chevron-down hb-recs-chevron" aria-hidden="true"></i></button></h2></div>
      <div id="hbRecsBody" data-recs-body${collapsed ? " hidden" : ""}>${recs.map(recommendation).join("")}</div></aside>`;
  }

  /** Opens or folds the panel: the bar goes above the main column, which then has the whole width. */
  function foldRecs(columns, collapsed, count) {
    columns.classList.toggle("is-recs-collapsed", collapsed);
    const panel = columns.querySelector(".hb-recs");
    panel.classList.toggle("is-collapsed", collapsed);
    panel.querySelector("[data-recs-toggle]").setAttribute("aria-expanded", String(!collapsed));
    panel.querySelector("[data-recs-label]").textContent = recsLabel(count, collapsed);
    panel.querySelector("[data-recs-body]").hidden = collapsed;
  }

  /** The buyer confirms in one dialog that lists the lines; the server makes one RFQ or one order, or refuses. */
  async function combine(card, button) {
    const rfq = card.how === "rfq";
    const label = rfq ? "Create one RFQ" : "Create one PO";
    const sure = await UI.confirmAction({
      title: `${label} for ${plural(card.links.length, "requisition")}?`,
      message: rfq
        ? "These lines are quoted together in one draft quotation request. Nothing goes to a supplier until a buyer confirms it."
        : "These lines are ordered together: one order for each supplier, approved by the usual rule.",
      links: card.lines.map((line) => ({ href: `#/requisitions/${line.request_no}`,
        label: `${line.request_no} line ${line.line_no}`, detail: `${line.name} · ${UI.displayText(`${line.qty} ${line.uom || ""}`.trim())}` })),
      confirmLabel: label,
    });
    if (!sure || !button.isConnected) return false;
    button.disabled = true;
    const res = await API.postJSON("/api/buying/combine", { how: card.how,
      lines: card.lines.map(({ request_no, line_no }) => ({ request_no, line_no })) });
    if (!res.ok) {
      const detail = res.data?.detail;
      UI.toast(typeof detail === "string" ? detail : "These lines could not be combined.", "error");
      button.disabled = false;
      return true; // the board may have changed under the buyer: draw it again
    }
    const [number] = res.data.rfqs || res.data.pos || [];
    UI.actionToast({ number, outcome: rfq ? "made, waiting for you to confirm sending" : "made",
      href: number ? `#/${rfq ? "rfqs" : "purchase-orders"}/${number}` : undefined });
    return true;
  }

  async function autopilot(outlet) {
    let data;
    if (!Auth.can(...LOG_READERS)) {
      outlet.remove();
      return;
    }
    try {
      data = await API.getJSON("/api/autopilot/activity?period=recent");
    } catch {
      outlet.remove();
      return;
    }
    if (!outlet.isConnected) return;
    const done = data.done || [];
    const groups = [...Map.groupBy(done, (item) => item.what || item.action)].map(([what, items]) => `${what}: ${items.length}`);
    const what = groups.length ? groups.join(" · ") : "No completed actions in the last 30 days";
    outlet.outerHTML = `<a class="card hb-auto" href="#/automated-report?period=recent&amp;view=done"><span class="hb-tile is-auto" aria-hidden="true"><i class="ti ti-bolt"></i></span>
      <span><strong>${esc(plural(data.summary?.done ?? done.length, "automated action"))} in the last 30 days</strong>
      <span class="hb-auto-what">${esc(what)}</span></span><span class="hb-auto-more">see each with its reason${arrow}</span></a>`;
  }

  // ---- charts: plain SVG, bar and line only ----------------------------------------------------------------------

  function legend(series) {
    return `<div class="hb-legend">${series.map((s) => `<span><i class="${s.dash ? "is-dash" : s.line ? "is-line" : ""}"
      style="${s.dash ? `border-color:${esc(s.color)}` : `background:${esc(s.color)}`}"></i>${esc(s.label)}</span>`).join("")}</div>`;
  }

  /** The top of an axis with `ticks` equal, round steps (20, 40, 60, 80 for 58 on four ticks). */
  function niceMax(value, ticks = 4) {
    if (value <= 0) return ticks;
    const raw = value / ticks;
    const power = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((m) => m >= raw);
    const whole = Number.isInteger(value) && value < ticks ? 1 : 0; // a few cases still count in whole steps
    return Math.max(step, whole) * ticks;
  }

  function amount(value, unit) {
    if (unit !== "Rs") return Number(value).toLocaleString("en-IN");
    if (value >= 1e7) return `${+(value / 1e7).toFixed(1)} Cr`;
    if (value >= 1e5) return `${+(value / 1e5).toFixed(1)} L`;
    if (value >= 1e3) return `${+(value / 1e3).toFixed(0)} K`;
    return String(Math.round(value));
  }

  function weekLabel(key) {
    return key === "overdue" ? "Overdue" : shortDay.format(new Date(key + "T12:00:00+05:30"));
  }

  function weeksChart(chart) {
    const W = 1110, H = 250, left = 56, right = 10, top = 34, bottom = 30;
    const slots = chart.weeks;
    const slotWidth = (W - left - right) / slots.length;
    const totals = chart.bars.map((bar) => chart.series.reduce((sum, s) => sum + toNumber(bar.values[s.key]), 0));
    const max = niceMax(Math.max(0, ...totals));
    const y = (value) => H - bottom - (value / max) * (H - top - bottom);
    const parts = [];
    for (let i = 0; i <= 4; i++) {
      const value = (max / 4) * i;
      parts.push(`<line x1="${left}" y1="${y(value)}" x2="${W - right}" y2="${y(value)}" stroke="${i ? "#E6ECF0" : "#B7C3CC"}"/>`,
        `<text x="${left - 8}" y="${y(value) + 4}" text-anchor="end" font-size="11" fill="#566673">${esc(amount(value, chart.unit))}</text>`);
    }
    parts.push(`<text x="12" y="${(top + H - bottom) / 2}" text-anchor="middle" font-size="11" fill="#566673"
      transform="rotate(-90 12 ${(top + H - bottom) / 2})">${esc(chart.unit === "Rs" ? "Rs" : chart.unit)}</text>`);
    slots.forEach((key, i) => parts.push(`<text x="${left + slotWidth * (i + 0.5)}" y="${H - 10}" text-anchor="middle"
      font-size="11" fill="#566673">${esc(weekLabel(key))}</text>`));
    const bySlot = Map.groupBy(chart.bars.map((bar, i) => ({ bar, total: totals[i] })), ({ bar }) => bar.week);
    for (const [key, group] of bySlot) {
      const index = slots.indexOf(key);
      if (index < 0) continue;
      const width = Math.min(64, (slotWidth * 0.7) / group.length);
      group.forEach(({ bar, total }, n) => {
        const x = left + slotWidth * index + (slotWidth - width * group.length) / 2 + n * width;
        let base = 0;
        for (const s of chart.series) {
          const value = toNumber(bar.values[s.key]);
          if (!value) continue;
          parts.push(`<rect x="${x + 1}" y="${y(base + value)}" width="${width - 2}" height="${y(base) - y(base + value)}"
            fill="${esc(s.color)}"><title>${esc(`${bar.label}: ${amount(value, chart.unit)} ${s.label}`)}</title></rect>`);
          base += value;
        }
        const label = chart.unit === "Rs" ? UI.displayText(bar.label) : bar.label;
        parts.push(`<text x="${x + width / 2}" y="${y(total) - (bar.caption ? 18 : 6)}" text-anchor="middle" font-size="11"
          font-weight="600" fill="#182733">${esc(label)}</text>`);
        if (bar.caption) parts.push(`<text x="${x + width / 2}" y="${y(total) - 5}" text-anchor="middle" font-size="10.5"
          fill="#566673">${esc(bar.caption)}</text>`);
      });
    }
    const summary = chart.bars.map((bar, i) => `${weekLabel(bar.week)}: ${bar.label} ${amount(totals[i], chart.unit)}`).join("; ");
    return svg(W, H, `${chart.title}. ${summary}`, parts);
  }

  function hbarsChart(chart) {
    const W = 540, rowH = 31, top = 8, labelW = 150, right = 30;
    const H = top + chart.bars.length * rowH + 26;
    const totals = chart.bars.map((bar) => chart.series.reduce((sum, s) => sum + toNumber(bar.values[s.key]), 0));
    const max = niceMax(Math.max(1, ...totals));
    const x = (value) => labelW + (value / max) * (W - labelW - right);
    const parts = [];
    for (let i = 0; i <= 4; i++) {
      const value = (max / 4) * i;
      parts.push(`<line x1="${x(value)}" y1="${top}" x2="${x(value)}" y2="${H - 26}" stroke="${i ? "#E6ECF0" : "#B7C3CC"}"/>`,
        `<text x="${x(value)}" y="${H - 9}" text-anchor="middle" font-size="11" fill="#566673">${+value.toFixed(1)}</text>`);
    }
    chart.bars.forEach((bar, i) => {
      const yy = top + i * rowH + 6;
      parts.push(`<text x="${labelW - 10}" y="${yy + 13}" text-anchor="end" font-size="12" fill="#182733">${esc(bar.label)}</text>`);
      let base = 0;
      for (const s of chart.series) {
        const value = toNumber(bar.values[s.key]);
        if (!value) continue;
        parts.push(`<rect x="${x(base)}" y="${yy}" width="${x(base + value) - x(base)}" height="18" fill="${esc(s.color)}">
          <title>${esc(`${bar.label}: ${value} waiting ${s.label}`)}</title></rect>`);
        base += value;
      }
      parts.push(`<text x="${x(base) + 6}" y="${yy + 13}" font-size="11.5" font-weight="600" fill="#3B4A55">${totals[i]}</text>`);
    });
    const summary = chart.bars.map((bar, i) => `${bar.label} ${totals[i]}`).join(", ");
    return svg(W, H, `${chart.title}: ${summary}.`, parts);
  }

  function lineChart(chart) {
    const W = 540, H = 250, left = 52, right = 112, top = 22, bottom = 28;
    const plan = chart.plan.map(toNumber);
    const actual = chart.actual.map(toNumber);
    const projection = chart.projection == null ? null : toNumber(chart.projection);
    const max = niceMax(Math.max(1, ...plan, ...actual, projection || 0));
    const step = (W - left - right) / (chart.labels.length - 1);
    const px = (i) => left + i * step;
    const py = (value) => H - bottom - (value / max) * (H - top - bottom);
    const points = (values) => values.map((value, i) => `${px(i).toFixed(1)},${py(value).toFixed(1)}`).join(" ");
    const parts = [];
    for (let i = 0; i <= 4; i++) {
      const value = (max / 4) * i;
      parts.push(`<line x1="${left}" y1="${py(value)}" x2="${W - right}" y2="${py(value)}" stroke="${i ? "#E6ECF0" : "#B7C3CC"}"/>`,
        `<text x="${left - 8}" y="${py(value) + 4}" text-anchor="end" font-size="11" fill="#566673">${esc(amount(value, "Rs"))}</text>`);
    }
    chart.labels.forEach((label, i) => parts.push(`<text x="${px(i)}" y="${H - 8}" text-anchor="middle" font-size="11" fill="#566673">${esc(label)}</text>`));
    parts.push(`<polyline points="${points(plan)}" fill="none" stroke="#798B99" stroke-width="2" stroke-dasharray="5 4"/>`);
    if (actual.length) {
      parts.push(`<polyline points="${points(actual)}" fill="none" stroke="#0F6F6B" stroke-width="2.5" stroke-linejoin="round"/>`);
      actual.forEach((value, i) => parts.push(`<circle cx="${px(i)}" cy="${py(value)}" r="2.6" fill="#0F6F6B"/>`));
      const last = actual.length - 1;
      if (projection != null && last < plan.length - 1) {
        parts.push(`<polyline points="${px(last)},${py(actual[last])} ${px(plan.length - 1)},${py(projection)}" fill="none"
          stroke="#0F6F6B" stroke-width="2" stroke-dasharray="2 4" stroke-linecap="round"/>`,
        `<text x="${W - right + 8}" y="${py(projection) - 4}" font-size="11" fill="#0F6F6B">₹${esc(amount(projection, "Rs"))} by March</text>`);
      }
      parts.push(`<text x="${px(last)}" y="${py(actual[last]) - 10}" text-anchor="middle" font-size="11" font-weight="600"
        fill="#182733">₹${esc(amount(actual[last], "Rs"))} today</text>`);
    }
    parts.push(`<text x="${W - right + 8}" y="${py(plan.at(-1)) + 4}" font-size="11" fill="#3B4A55">budget ₹${esc(amount(plan.at(-1), "Rs"))}</text>`);
    return svg(W, H, `${chart.title}: ${UI.displayText(chart.notes.actual)} against ${UI.displayText(chart.notes.plan)}.`, parts);
  }

  function bulletsChart(chart) {
    const W = 1110, rowH = 46, labelW = 300, trackW = 600;
    const H = chart.bars.length * rowH + 10;
    const parts = [];
    chart.bars.forEach((bar, i) => {
      const yy = i * rowH + 10;
      const share = bar.limit ? Math.min(1, bar.value / bar.limit) : 0;
      const colour = bar.tone === "red" ? "#B42318" : "#0F6F6B";
      parts.push(`<text x="0" y="${yy + 14}" font-size="12.5" font-weight="600" fill="#182733">${esc(bar.label)}</text>`,
        `<rect x="${labelW}" y="${yy}" width="${trackW}" height="16" rx="3" fill="#E6ECF0"/>`);
      if (bar.limit) {
        parts.push(`<rect x="${labelW}" y="${yy + 4}" width="${Math.max(2, share * trackW)}" height="8" rx="2" fill="${colour}"/>`,
          `<line x1="${labelW + trackW}" y1="${yy - 4}" x2="${labelW + trackW}" y2="${yy + 20}" stroke="#182733" stroke-width="2"/>`);
      }
      const words = bar.limit ? `${bar.value.toLocaleString("en-IN")} of ${bar.limit.toLocaleString("en-IN")}`
        : `${bar.value.toLocaleString("en-IN")} calls · no published daily limit`;
      parts.push(`<text x="${labelW + trackW + 14}" y="${yy + 13}" font-size="12" font-weight="600" fill="${bar.tone === "red" ? "#A61B1B" : "#182733"}">${esc(words)}</text>`);
    });
    return svg(W, H, `${chart.title}: ${chart.bars.map((bar) => `${bar.label} ${bar.value}${bar.limit ? ` of ${bar.limit}` : ""}`).join(", ")}.`, parts);
  }

  function svg(width, height, label, parts) {
    return `<svg ${NS} viewBox="0 0 ${width} ${height}" width="100%" role="img" aria-label="${esc(label)}">
      <title>${esc(label)}</title>${parts.join("")}</svg>`;
  }

  const DRAW = { weeks: weeksChart, hbars: hbarsChart, line: lineChart, bullets: bulletsChart };

  /** A small table in place of a chart (Finance: payments due by week): a label, a count and a compact amount. */
  function tableCard(chart) {
    if (chart.empty) {
      return `<section class="card hb-card" data-chart="${esc(chart.key)}"><div class="hb-card-head"><h2>${esc(chart.title)}</h2></div>
        <div class="hb-empty">${esc(chart.empty)}</div></section>`;
    }
    const rows = chart.rows.map((row) => `<tr${row.tone ? ` class="is-${esc(row.tone)}"` : ""}><th scope="row">${esc(row.label)}</th>
      <td class="num">${esc(row.count)}</td><td class="num" title="${esc(UI.money(row.amount, true))}">${esc(UI.compactMoney(row.amount))}</td></tr>`);
    return `<section class="card hb-card" data-chart="${esc(chart.key)}"><div class="hb-card-head"><h2>${esc(chart.title)}</h2></div>
      <table class="hb-table"><thead><tr>${chart.columns.map((name, i) => `<th scope="col"${i ? ' class="num"' : ""}>${esc(name)}</th>`).join("")}</tr></thead>
      <tbody>${rows.join("")}</tbody></table></section>`;
  }

  function chartCard(chart) {
    if (chart.kind === "table") return tableCard(chart);
    const empty = Boolean(chart.empty); // the server says, in words, when there is nothing to draw
    const series = chart.kind === "line" ? chart.series.map((s) => ({ ...s, line: !s.dash }))
      : chart.kind === "bullets" ? chart.series.filter((s) => s.key === "ok" || chart.bars.some((bar) => bar.tone === "red")) : chart.series;
    const body = empty ? `<div class="hb-empty">${esc(chart.empty)}</div>` :`<div class="hb-chart">${DRAW[chart.kind](chart)}</div>`;
    return `<section class="card hb-card" data-chart="${esc(chart.key)}"><div class="hb-card-head"><div><h2>${esc(chart.title)}</h2>
      <div class="hb-sub">${esc(chart.sub || "")}</div></div>${empty ? "" : legend(series)}</div>${body}</section>`;
  }

  function charts(list) {
    if (!list.length) return "";
    return `<div class="hb-charts${list.length > 1 ? " is-pair" : ""}">${list.map(chartCard).join("")}</div>`;
  }

  function open(event) {
    const item = event.target.closest(".hb-row");
    if (!item || event.target.closest("a, button, summary")) return;
    const href = item.dataset.href;
    if (href) window.location.hash = UI.recordPage(href) || href;
  }

  /** Draws the board; false when the server has no boards yet (an older backend), so the caller keeps its own page. */
  async function render(container, board) {
    UI.loadStyles("css/home-board.css");
    const host = document.createElement("div");
    host.className = "hb role-dashboard";
    host.dataset.board = board;
    container.replaceChildren(host);
    host.innerHTML = UI.loadingState(5, "Loading your dashboard…");
    let data;
    try {
      data = await API.getJSON(`/api/workspace/board/${encodeURIComponent(board)}`);
    } catch (error) {
      if (error?.status === 404) return false;
      host.innerHTML = error?.status === 403 ? UI.noAccess({ what: "this dashboard", error }) : UI.errorState({});
      return true;
    }
    if (!host.isConnected) return true;
    const folded = recsCollapsed();
    host.innerHTML = header(data) + figures(data.kpis) +
      `<div class="hb-columns${data.recommendations.length ? "" : " is-single"}${folded && data.recommendations.length ? " is-recs-collapsed" : ""}"><div class="hb-main">${queue(data.queue, data)}
        ${data.activity === false ? "" : "<div data-hb-autopilot></div>"}</div>${recommendations(data.recommendations, folded)}</div>` + charts(data.charts);
    host.addEventListener("click", open);
    host.addEventListener("click", async (event) => {
      const toggle = event.target.closest("[data-recs-toggle]");
      if (toggle) {
        const collapsed = toggle.getAttribute("aria-expanded") === "true";
        foldRecs(host.querySelector(".hb-columns"), collapsed, data.recommendations.length);
        rememberRecs(collapsed);
        return;
      }
      const button = event.target.closest("[data-combine]");
      if (button && await combine(data.recommendations[Number(button.dataset.combine)], button)) await render(container, board);
    });
    const activity = host.querySelector("[data-hb-autopilot]");
    if (activity) void autopilot(activity);
    return true;
  }

  return { render, queue, recommendations, foldRecs, recsCollapsed, rememberRecs, recommendation };
})();
