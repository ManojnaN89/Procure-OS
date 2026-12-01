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
  };

  const hash = (href) => typeof href === "string" && href.startsWith("#/");
  const tone = (value) => tones.includes(value) ? value : "neutral";

  function choosePalette() {
    const key = "procureos_dashboard_palette";
    const choices = new Set(["a", "b", "c"]);
    const requested = new URLSearchParams(window.location.search).get("palette");
    let selected = choices.has(requested) ? requested : "a";
    try {
      if (choices.has(requested)) localStorage.setItem(key, requested);
      else {
        const saved = localStorage.getItem(key);
        if (choices.has(saved)) selected = saved;
      }
    } catch { /* The URL choice works even when storage is blocked. */ }
    document.documentElement.dataset.palette = selected;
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

  function tile({ label, value, href, tint = 1, symbol, history, change, note = "", title = label }) {
    const url = hash(href);
    const tag = url ? "a" : "div";
    return `<${tag} class="dash-tile" data-tint="${[1, 2, 3, 4].includes(tint) ? tint : 1}" title="${esc(title)}"${url ? ` href="${esc(href)}"` : ""}>
      <div class="dash-tile-top">${symbol ? `<span class="dash-tile-icon">${icon(symbol)}</span>` : ""}
        ${url ? `<span class="dash-tile-arrow">${icon("arrow")}</span>` : ""}</div>
      <div class="dash-tile-reading"><strong class="dash-tile-value">${esc(value ?? "—")}</strong>${sparkline(history)}</div>
      <div class="dash-tile-label">${esc(label)}</div>
      ${changeChip(change)}${note ? `<span class="dash-tile-note">${esc(note)}</span>` : ""}
    </${tag}>`;
  }

  function section({ title, description = "", body, controls = "", emphasis = false }) {
    return `<section class="dash-section${emphasis ? " dash-section-lead" : ""}">
      <header class="dash-section-head"><div><h2>${esc(title)}</h2>${description ? `<p>${esc(description)}</p>` : ""}</div>
      ${controls}</header>${body}</section>`;
  }

  function filters({ label, items }) {
    return `<div class="dash-filters" role="group" aria-label="${esc(label)}">
      ${items.map((item) => `<button type="button" class="dash-filter" data-dash-filter="${esc(item.key)}"
        aria-pressed="${Boolean(item.active)}" title="${esc(item.description || item.label)}">${esc(item.label)}
        <span>${esc(item.count)}</span></button>`).join("")}</div>`;
  }

  function workRow(row) {
    const summary = [row.reason, row.owner].filter(Boolean).join(" · ");
    return `<li class="dash-row" data-dash-row>
      <div class="dash-row-content">
        <div class="dash-row-heading">
          <strong class="dash-row-record" title="${esc(row.record)}">${esc(row.record)}</strong>
          ${row.item ? `<span class="dash-row-item" title="${esc(row.item)}">${esc(row.item)}</span>` : ""}
          ${row.badge ? `<span class="dash-chip dash-row-badge" data-tone="${tone(row.tone)}" title="${esc(row.badge)}">${esc(row.badge)}</span>` : ""}
        </div>
        ${summary ? `<div class="dash-row-sub"><span title="${esc(row.reason || row.owner)}">${esc(row.reason || row.owner)}</span>
          ${row.reason && row.owner ? `<span class="dash-row-owner" title="${esc(summary)}">${esc(row.owner)}</span>` : ""}</div>` : ""}
      </div>
      ${row.time ? `<span class="dash-row-time" data-tone="${tone(row.timeTone)}" title="${esc(row.timeTitle || row.time)}">${esc(row.time)}</span>` : ""}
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

  function scaleFor(points) {
    const high = Math.max(1, ...points.map((point) => point.size));
    const unit = 10 ** Math.floor(Math.log10(Math.max(1, high / 4)));
    const step = Math.ceil(high / (4 * unit)) * unit;
    const max = Math.ceil(high / step) * step;
    return { max, ticks: Array.from({ length: max / step + 1 }, (_, index) => index * step) };
  }

  function chartMark(point, index, max, body) {
    const linked = hash(point.href);
    const tag = linked ? "a" : "div";
    const caption = (point.fullLabel || point.label) + " · " + (point.text ?? point.size);
    const markTone = point.tone && tone(point.tone);
    const colour = markTone === "neutral" ? "muted" : markTone || "chart-" + (index % 5 + 1);
    return `<${tag} class="dash-mark" ${linked ? `href="${esc(point.href)}" aria-label="${esc(caption)}"` : ""} title="${esc(caption)}"
      style="--dash-proportion:${100 * point.size / max}%;--dash-mark:var(--dash-${colour})">
      ${body}</${tag}>`;
  }

  function barChart(points, axis, max, ticks) {
    return `<div class="dash-bars">${points.map((point, index) => chartMark(point, index, max,
      `<span class="dash-bar-label">${esc(point.label)}</span><span class="dash-bar-track" aria-hidden="true"><span></span></span>
      <strong class="dash-mark-value">${esc(point.text ?? point.size)}</strong>`)).join("")}
      <div class="dash-bar-axis" aria-hidden="true"><div class="dash-bar-ticks">${ticks.map((tick) => `<span>${tick}</span>`).join("")}</div>
        <span>${esc(axis)}</span></div></div>`;
  }

  function columnChart(points, axis, max, ticks) {
    return `<div class="dash-columns"><span class="dash-axis-title">${esc(axis)}</span>
      <div class="dash-column-grid" style="--dash-columns:${points.length}">
        <div class="dash-column-axis" aria-hidden="true">${ticks.map((tick) =>
          `<span class="dash-column-tick" style="--dash-position:${100 * tick / max}%"><span>${tick}</span></span>`).join("")}</div>
        ${points.map((point, index) => chartMark(point, index, max, `<span class="dash-column-track">
          <span class="dash-column-fill" aria-hidden="true"></span><strong class="dash-mark-value">${esc(point.text ?? point.size)}</strong></span>
          <span class="dash-column-label">${esc(point.label)}</span>`)).join("")}
      </div></div>`;
  }

  // Points use {label, fullLabel?, size, text?, href?, tone?}; size is a nonnegative number.
  function chart({ title, description, points, orientation = "bar", axis, error, empty }) {
    const { max, ticks } = scaleFor(points);
    const body = points.length ? (orientation === "column" ? columnChart(points, axis, max, ticks) : barChart(points, axis, max, ticks)) +
      notice(error, "", true) : notice(error, empty || "No matching records");
    return section({ title, description, body });
  }

  choosePalette();
  return { tile, section, filters, workList, chart };
})();
