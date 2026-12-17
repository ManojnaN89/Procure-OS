/**
 * The charts of the role boards (incoming supply by week, material readiness, AI calls, payments due by week). They are no
 * longer on the dashboards (owner, 11 Dec): Reports shows them (`BoardCharts.render`, from reports.js). The server draws no
 * chart; it sends the figures with each board (GET /api/workspace/board/{board}), and this file draws them as plain inline SVG.
 */
const BoardCharts = (() => {
  const esc = escapeHtml;
  const NS = 'xmlns="http://www.w3.org/2000/svg"';
  const shortDay = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", timeZone: "Asia/Kolkata" });
  const toNumber = (value) => Number(value) || 0;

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

  /** Draws the charts of one board into `container`; the board is the one this person's dashboard would show. */
  async function render(container, board) {
    UI.loadStyles("css/home-board.css");
    let data;
    try {
      data = await API.getJSON(`/api/workspace/board/${encodeURIComponent(board)}`);
    } catch (error) {
      container.innerHTML = error?.status === 403 ? UI.noAccess({ what: "these charts", error }) : UI.errorState({});
      return false;
    }
    const html = charts(data.charts || []);
    container.innerHTML = html || '<div class="hb-empty">No charts for this role.</div>';
    return Boolean(html);
  }

  return { render, charts };
})();
