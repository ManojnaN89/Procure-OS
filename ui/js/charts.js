/* Read-only charts. Callers provide the figures and their display units. */
const Charts = (() => {
  const escape = (value) => String(value).replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[ch]);
  const palette = (tone) => ({
    danger: "var(--color-danger)", warning: "var(--color-warning)",
    success: "var(--color-success)", info: "var(--color-chart-2)",
    violet: "var(--color-ai)",
  })[tone] || "var(--color-chart-1)";
  const number = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 4 });
  const grid = "var(--color-chart-grid)";
  const labelColor = "var(--color-text-muted)";
  const defaultFormat = (value) => number.format(value);
  const figure = (point, format) => `${point.fullLabel || point.label}: ${format(point.value)}`;
  const title = (value) => `<title>${escape(value)}</title>`;
  const label = (value, x, y, anchor = "start") =>
    `<text x="${x}" y="${y}" text-anchor="${anchor}" fill="${labelColor}" font-size="12">${escape(value)}</text>`;

  function render(kind, { points = [], title: name, format = defaultFormat, max, tone, detail = false } = {}) {
    const values = points.filter((point) => point?.value != null && String(point.value).trim() !== ""
      && Number.isFinite(Number(point.value)));
    const spark = kind === "spark";
    const horizontal = kind === "hbar";
    const width = spark ? 220 : 480;
    const height = spark ? 44 : horizontal ? Math.max(44, values.length * 28 + 8) : 158;
    const numbers = values.map((point) => Number(point.value));
    const low = Math.min(...numbers);
    const high = Math.max(...numbers);
    const pad = detail && values.length ? (high - low) / 8 || Math.abs(high) / 8 || 1
      : spark && high > low ? (high - low) / 8 : 0;
    const maximum = pad ? high + pad : Math.max(0, Number(max) || 0, ...numbers);
    const minimum = pad ? low - pad : Math.min(0, ...numbers);
    const span = maximum - minimum || 1;
    const ratio = (value) => (Number(value) - minimum) / span;
    const summary = values.length ? values.map((point) => figure(point, format)).join("; ") : "No data yet";
    const description = name ? `${name}. ${summary}` : summary;
    let shapes;
    if (!values.length) {
      shapes = label(summary, width / 2, height / 2, "middle");
    } else if (horizontal) {
      const left = 155;
      const track = width - left - 88;
      const zero = left + ratio(0) * track;
      shapes = values.map((point, index) => {
        const y = 8 + index * 28;
        const x = left + ratio(point.value) * track;
        const name = String(point.label);
        const short = name.length > 23 ? `${name.slice(0, 22)}…` : name;
        return `<g>${title(figure(point, format))}${label(short, 1, y + 10)}
          <rect x="${left}" y="${y}" width="${track}" height="8" rx="4" fill="${grid}"/>
          <rect x="${Math.min(x, zero)}" y="${y}" width="${Math.abs(x - zero)}" height="8" rx="4" fill="${palette(point.tone || tone)}"/>
          ${label(format(point.value), width - 2, y + 10, "end")}</g>`;
      }).join("");
    } else {
      const baseline = height - (spark ? 4 : 24);
      const annotate = (detail || kind === "bar") && values.length <= 6;
      const y = (value) => baseline - ratio(value) * (baseline - (annotate ? 23 : 8));
      const step = (width - 12) / values.length;
      const x = (index) => 6 + step * (index + 0.5);
      const axis = detail ? baseline : y(0);
      const coordinates = values.map((point, index) => `${x(index)},${y(point.value)}`).join(" ");
      shapes = kind === "bar" || values.length < 2 ? "" : `<polyline points="${coordinates}" fill="none" stroke="${palette(tone)}" stroke-width="2" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>`;
      shapes += values.map((point, index) => {
        const mark = kind === "bar"
          ? `<rect x="${x(index) - step * 0.36}" y="${Math.min(axis, y(point.value))}" width="${step * 0.72}" height="${Math.abs(axis - y(point.value))}" rx="2" fill="${palette(point.tone || tone)}"/>`
          : `<circle cx="${x(index)}" cy="${y(point.value)}" r="${spark ? 2 : 3}" fill="${palette(point.tone || tone)}"/>`;
        const showLabel = !spark && (index % Math.ceil(values.length / 8) === 0 || index === values.length - 1);
        const value = annotate
          ? label(format(point.value), x(index), Math.max(13, Math.min(axis, y(point.value)) - 7), "middle") : "";
        return `<g>${title(figure(point, format))}${mark}${value}${showLabel ? label(point.label, x(index), height - 5, "middle") : ""}</g>`;
      }).join("");
      if (!spark) shapes = `<path d="M6 ${axis}H${width - 6}" stroke="${grid}"/>${shapes}`;
    }
    return `<svg role="img" aria-label="${escape(description)}" viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" style="display:block;width:100%;height:auto" focusable="false">${title(description)}${shapes}</svg>`;
  }

  return {
    bar: (options) => render("bar", options),
    line: (options) => render("line", options),
    spark: (options) => render("spark", options),
    hbar: (options) => render("hbar", options),
  };
})();
