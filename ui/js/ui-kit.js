/**
 * Small shared pieces of the interface, used by every screen, built from the design system in DESIGN.md
 * (`ui/css/tokens.css` and `ui/css/kit.css`):
 *   UI.toast(text, kind)        a short message in the corner that goes away by itself
 *   UI.backLink(href, label)    "← Purchase orders" above a document's title
 *   UI.callout(kind, title, html)  a hold, an error or a tip explained in words (kind: info, warning, danger, success)
 *   UI.pill(text, tone)         a status pill (draft, waiting, done, blocked, info, ai)
 *   UI.kpi({label, value, sub, href})  one key figure, linking to the screen behind it
 *   UI.card({title, sub, body, actions, foot})  a bordered surface with a header
 *   UI.stageStrip({stages, note})  where a case is, one segment per stage
 *   UI.why({title, rule, rows, note})  the rule, its version and the numbers behind a calculated figure
 *   UI.aiCard({title, text, evidence, acceptId, dismissId})  one suggestion, never applied without a person
 *   UI.decisionBar({note, actions})  the one place a screen's decision lives
 *   UI.confirmInline(button, {question, onYes})  "Are you sure? Yes / Not yet" in place of a button, for approve, send, award
 *   UI.tracePanel({title, rows})  the side panel: where this record came from and what it made
 *   UI.tabs(id, tabs, active)   one page, several jobs: [{key, label, count, hot, html}]; an empty tab is left out
 *   UI.showTabOf(el)            opens the tab an element sits in (before scrolling to it)
 *   UI.label(key, fallback)     the company's own word for a thing (A3's labels), else the plain English one
 *   UI.ruleWords(raw)           a stored rule and version in words: "mrp v1" reads "MRP rule, version 1"
 *   UI.noAccess({what, error})  a page the person may not open: why, what permission, a way back
 *   UI.emptyState / UI.loadingState / UI.errorState  a screen with nothing, still loading, or broken
 *   UI.enhanceTables(root)      right-aligns columns of amounts and quantities, and labels cells for the phone layout
 *   Theme.init()                light by default, with a remembered dark choice
 *   ListSearch.attach(route)    a search box over a list page's table (called by the router)
 * Enterprise suite components
 *   UI.kpiStrip(items, label)   an array of UI.kpi options, rendered as one count strip
 *   UI.wholeMoney(value)      rounded rupees for a list or KPI; UI.money(value, true) for document amounts
 *   UI.displayText(value)     formats dates and INR already embedded in server text
 *   UI.dataTable({label, columns, rows, minWidth, select, open, empty, emptyActions})
 *     Columns: {key, label, numeric?, sort?, width?}. Widths are pixels. One column can take the remaining space.
 *     Rows: {key, cells, values?, selectable?, selected?}.
 *     cells are escaped HTML by column key. values are raw sort keys, especially for money and dates.
 *     UI.tableText(text, className) keeps long text on one line with the original text in a tooltip.
 *     select adds checkboxes. open supports row clicks. UI.recordButton(label, secondary) provides keyboard access.
 *   UI.bindTable(root, {onOpen, onSelection}) → {selected(), select(key), search(query), refresh()}
 *     root contains one dataTable. Callbacks get a row key and opener, or an array of checked keys.
 *   UI.bulkBar({actions})       selection count and caller-owned action buttons in one bar
 *   UI.statusChip(text, tone)   a text status from the shared status palette
 *   UI.filterSelect({label, name, options, value}), UI.periodSelect(options, value)
 *   UI.filterDateField({label, name, value, max}) displays a date as 1 Dec 2026.
 *   UI.bindFilters(form, {panel, read, onChange}) applies immediately and dims panel until async work settles.
 *     read defaults to FormData. Return null when invalid. onChange(values, {isCurrent}) ignores stale responses.
 *   UI.readFilterRange(form, {start, end, display}) validates dates and returns ISO values.
 *   UI.filterChips({label, items}) and UI.bindFilterChips(root, onChange) apply a new chip immediately.
 *   UI.bindSearch(input, onChange) waits 300 ms and returns {apply, sync, cancel}.
 *   UI.sidePanel({id, title, number, status, facets, href, tabs, active, body, footer, modal})
 *     UI.bindPanel(panel, {opener, onClose, focus}) mounts it and returns a close function. modal uses a native dialog.
 *     UI.openPreview(host, options, binding) opens a modal side panel and returns its element.
 *   UI.objectHeader({title, number, status, facets, actions})  document title and key facts.
 *     facets are [label, escaped HTML] pairs. status, actions, body and footer are escaped HTML.
 *   UI.timeline(items)         items: [{title, date?, detail?}], in the caller's order
 *   UI.whyDrawer(evidence) and UI.bindWhy(root, onOpen?)  a Why button and a modal evidence drawer.
 *     onOpen(opener, panel) can load evidence into the drawer on demand.
 *   UI.formSection(title, body) and UI.formActions({primary, secondary})
 *   UI.fieldError(input, message)  set or clear inline validation for an input, including aria-invalid
 *   UI.emptyState, UI.skeletonRows(rows, label), UI.toast, UI.tooltip(text)
 * Every table drawn into the page is enhanced, so new screens get it without doing anything.
 */
const UI = {
  dateFormatter: new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", year: "numeric" }),
  dateTimeFormatter: new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata", day: "numeric", month: "short", year: "numeric", hour: "numeric", minute: "2-digit",
  }),
  monthFormatter: new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", month: "short", year: "numeric" }),
  wholeRupees: new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 }),
  rupeesAndPaise: new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }),

  date(value) {
    if (value === null || value === undefined || value === "") return "—";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "—" : this.dateFormatter.format(date).replace(/\bSept\b/, "Sep");
  },

  dateTime(value) {
    if (value === null || value === undefined || value === "") return "—";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "—" : this.dateTimeFormatter.format(date).replace(/\bSept\b/, "Sep");
  },

  month(value) {
    if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(value || "")) return "—";
    return this.monthFormatter.format(new Date(value + "-01")).replace(/\bSept\b/, "Sep");
  },

  person(reference, name = "", fallback = "—") {
    if (name) return name;
    const key = String(reference ?? "").trim();
    if (!key) return fallback;
    const me = typeof Auth === "undefined" ? null : Auth.me;
    if (me?.display_name && [me.id, me.user_id, me.org_code, me.user_code].some((id) => id != null && String(id) === key)) return me.display_name;
    if (/^(?:service|system)(?::|$)/i.test(key)) return "System";
    // Some older records carry a display name where imports carry an employee code.
    return (/\s/.test(key) && !/[:@]/.test(key)) || /^[A-Z][a-z]{2,}$/.test(key) ? key : fallback;
  },

  actor(row) {
    if (row.actor_type === "user") return this.person(row.actor_id, row.actor_name, "User");
    return row.actor_name || ({ supplier: "Supplier", agent: "Assistant", model: "Assistant", service: "System" })[row.actor_type] || "—";
  },

  money(value, paise = false) {
    if ((typeof value !== "number" && typeof value !== "string") || !String(value).trim()) return "—";
    const decimal = /^([+-]?)(\d+)(?:\.(\d{1,2}))?$/.exec(String(value).trim());
    if (decimal) {
      const [, sign, whole, part = ""] = decimal;
      const integer = BigInt(whole);
      const hasPaise = /[1-9]/.test(part);
      if (integer === 0n && !hasPaise) return paise ? "₹0.00" : "₹0";
      const fraction = paise || hasPaise ? "." + part.padEnd(2, "0") : "";
      return `${sign === "-" ? "−" : ""}₹${this.wholeRupees.format(integer)}${fraction}`;
    }
    const amount = Number(value);
    if (!Number.isFinite(amount)) return "—";
    if (amount === 0) return paise ? "₹0.00" : "₹0";
    const formatter = paise || !Number.isInteger(amount) ? this.rupeesAndPaise : this.wholeRupees;
    return `${amount < 0 ? "−" : ""}₹${formatter.format(Math.abs(amount))}`;
  },

  wholeMoney(value) {
    const parts = /^([+-]?)(\d+)(?:\.(\d+))?$/.exec(String(value ?? "").trim());
    if (!parts) return "—";
    const [, sign, whole, fraction = ""] = parts;
    const rounded = BigInt(whole) + (fraction[0] >= "5" ? 1n : 0n);
    return `${sign === "-" && rounded ? "−" : ""}₹${this.wholeRupees.format(rounded)}`;
  },

  displayText(value, { wholeMoney = false } = {}) {
    return String(value ?? "")
      .replace(/(?<![\w-])\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?(?![\w-])/g, (date) => this.date(date))
      .replace(/\b0([1-9]) (?=(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sept?|Oct|Nov|Dec) \d{4}\b)/g, "$1 ")
      .replace(/\bSept(?= \d{4}\b)/g, "Sep")
      .replace(/([−-]?)(?:₹|\bRs\.?(?=[\s\d]))\s*([−-]?)(\d[\d,]*(?:\.\d{1,2})?)(?!\d|\.\d)/gi,
        (_, before, after, raw) => {
          const amount = (before || after ? "-" : "") + raw.replaceAll(",", "");
          return wholeMoney ? this.wholeMoney(amount) : this.money(amount, raw.includes("."));
        });
  },

  unit(value) { return String(value ?? "").trim().toUpperCase(); },

  placeName(code, name) {
    return name || this.placeNames?.get(code) || code || "";
  },

  placeText(code, name) {
    return `<span${code && !name ? ` data-place-code="${escapeHtml(code)}"` : ""}>${escapeHtml(this.placeName(code, name))}</span>`;
  },

  setPlaces(rows) {
    this.placeNames = new Map(rows.map(({ code, name }) => [code, name]));
    document.querySelectorAll("[data-place-code]").forEach((label) => {
      label.textContent = this.placeName(label.dataset.placeCode);
    });
  },

  async readWithin(request, milliseconds = 8000) {
    let timer;
    const deadline = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error("The request timed out")), milliseconds);
    });
    try {
      return await Promise.race([request, deadline]);
    } finally {
      clearTimeout(timer);
    }
  },

  info(text) {
    const description = escapeHtml(text);
    return `<span class="card-info" role="img" tabindex="0" title="${description}" aria-label="${description}"><i class="ti ti-info-circle" aria-hidden="true"></i></span>`;
  },

  toast(message, kind = "info", open = null) {
    let host = document.getElementById("toastHost");
    if (!host) {
      host = document.createElement("div");
      host.id = "toastHost";
      host.className = "toast-host";
      host.setAttribute("role", "status");
      host.setAttribute("aria-live", "polite");
      document.body.appendChild(host);
    }
    const el = document.createElement(open ? "button" : "div");
    el.className = `toast toast-${kind}`;
    el.textContent = message;
    if (open) {
      el.type = "button";
      el.addEventListener("click", () => { el.remove(); open(); });
    }
    host.appendChild(el);
    const dismiss = () => { if (document.activeElement !== el && !el.matches(":hover")) el.remove(); };
    setTimeout(dismiss, open ? 10000 : 4500);
    el.addEventListener("blur", () => setTimeout(dismiss, 4500));
    el.addEventListener("mouseleave", () => setTimeout(dismiss, 4500));
  },

  uploadProgress(files, { inputs = [], buttons = [] } = {}) {
    const names = files.map((file) => file.name).join(", ");
    if (!names) return () => {};
    const controls = [...new Set([...inputs, ...buttons])].filter(Boolean);
    const saved = controls.map((control) => [control, control.disabled, control.getAttribute("aria-busy")]);
    controls.forEach((control) => {
      control.disabled = true;
      control.setAttribute("aria-busy", "true");
    });
    const labels = buttons.filter(Boolean).map((button) => [button, button.innerHTML, button.classList.contains("loading")]);
    labels.forEach(([button]) => { button.classList.add("loading"); button.textContent = "Uploading…"; });
    const zones = [...new Set(inputs.filter(Boolean).map((input) => input.closest("label") || input.parentElement))].filter(Boolean);
    const indicators = zones.map((zone) => {
      const status = document.createElement("span");
      status.className = "loading upload-status";
      status.setAttribute("role", "status");
      status.textContent = `Uploading and checking ${names}…`;
      zone.append(status);
      return status;
    });
    return () => {
      indicators.forEach((status) => status.remove());
      labels.forEach(([button, html, loading]) => { button.classList.toggle("loading", loading); button.innerHTML = html; });
      saved.forEach(([control, disabled, busy]) => {
        control.disabled = disabled;
        if (busy === null) control.removeAttribute("aria-busy");
        else control.setAttribute("aria-busy", busy);
      });
    };
  },

  backLink(href, label) {
    return `<a class="back-link" href="${escapeHtml(href)}"><i class="ti ti-arrow-left" aria-hidden="true"></i>${escapeHtml(label)}</a>`;
  },

  CALLOUT_ICONS: { info: "ti-info-circle", warning: "ti-alert-triangle", danger: "ti-alert-octagon", success: "ti-circle-check" },

  /** `html` is markup the caller has already escaped. */
  callout(kind, title, html) {
    return `<div class="callout callout-${kind}" role="${kind === "danger" ? "alert" : "note"}"><i class="ti ${this.CALLOUT_ICONS[kind] || this.CALLOUT_ICONS.info}" aria-hidden="true"></i>
      <div>${title ? `<div class="callout-title">${escapeHtml(title)}</div>` : ""}${html || ""}</div></div>`;
  },

  // ---------------------------------------------------------------- the design system's pieces

  /** A status pill. `tone` is one of draft, waiting, done, blocked, info, ai, muted; the word is always shown. */
  pill(text, tone = "draft", { dot = true } = {}) {
    const cls = tone ? `pill pill-${tone}` : "pill";
    return `<span class="${cls}${dot ? "" : " pill-no-dot"}">${escapeHtml(text)}</span>`;
  },

  /** One key figure: what it counts, the number, and a quiet line under it. */
  kpi({ label, value, sub = "", href = "", tone = "" }) {
    const tag = href ? "a" : "div";
    const attrs = href ? ` href="${escapeHtml(href)}"` : "";
    return `<${tag} class="kpi${tone ? ` is-${tone}` : ""}"${attrs}>
      <div class="kpi-label">${escapeHtml(label)}</div>
      <div class="kpi-value">${escapeHtml(value)}</div>
      ${sub ? `<div class="kpi-sub">${escapeHtml(sub)}</div>` : ""}
    </${tag}>`;
  },

  kpiStrip(items, label = "Key figures") {
    return `<section class="suite-kpi-strip" aria-label="${escapeHtml(label)}">${items.map((item) => this.kpi(item)).join("")}</section>`;
  },

  statusChip(text, tone = "draft") {
    const tones = ["draft", "waiting", "approved", "sent", "received", "held", "paid", "rejected"];
    const status = { done: "approved", blocked: "rejected", info: "sent" }[tone] || tone;
    return this.pill(text, tones.includes(status) ? status : "draft", { dot: false });
  },

  filterChips({ label, items }) {
    const esc = escapeHtml;
    return `<div class="suite-filters" role="group" aria-label="${esc(label)}">${items.map(({ key, label, count, active, description }) =>
      `<button type="button" data-filter-key="${esc(key)}" aria-pressed="${Boolean(active)}"${description ? ` title="${esc(description)}"` : ""}>${esc(label)}
        ${count == null ? "" : `<span>${esc(count)}</span>`}</button>`).join("")}</div>`;
  },

  filterSelect({ label, name, options, value, places = false }) {
    const esc = escapeHtml;
    return `<label>${esc(label)}<select name="${esc(name)}">${options.map(([key, text]) =>
      `<option value="${esc(key)}"${places && key ? ` data-place-code="${esc(key)}"` : ""}${String(key) === String(value) ? " selected" : ""}>${esc(places && key ? this.placeName(key) : text)}</option>`).join("")}</select></label>`;
  },

  periodSelect(options, value) {
    return this.filterSelect({ label: "Period", name: "period", options, value });
  },

  filterDateField({ label, name, value, max }) {
    const esc = escapeHtml;
    return `<label class="field">${esc(label)}<input type="text" name="${esc(name)}" data-filter-date
      ${max ? `data-filter-max="${esc(max)}"` : ""} value="${esc(this.filterDateText(value))}"
      placeholder="DD Mmm YYYY" autocomplete="off" required></label>`;
  },

  bindFilters(root, { panel, read = () => root.checkValidity() ? Object.fromEntries(new FormData(root)) : null, onChange }) {
    const signature = (values) => values == null ? null : JSON.stringify(Object.entries(values).sort(([a], [b]) => a.localeCompare(b)));
    let last = signature(read());
    let timer;
    const area = panel || root;
    const runs = this.filterRuns ||= new WeakMap();
    const cancel = () => clearTimeout(timer);
    const apply = async (event) => {
      cancel();
      if (!root.isConnected) return;
      const values = read();
      const key = signature(values);
      if (key == null || key === last) return;
      last = key;
      const token = {};
      runs.set(area, token);
      const isCurrent = () => area.isConnected && runs.get(area) === token;
      if (panel) {
        panel.setAttribute("aria-busy", "true");
        panel.setAttribute("data-filter-refresh", "");
      }
      try {
        return await onChange(values, { isCurrent, field: event?.target });
      } catch (error) {
        if (isCurrent()) this.toast(error?.detail || "Filters could not refresh.", "error");
      } finally {
        if (panel && runs.get(area) === token) {
          panel.removeAttribute("aria-busy");
          panel.removeAttribute("data-filter-refresh");
        }
      }
    };
    root.addEventListener("change", (event) => {
      if (!event.target.matches('input[type="search"]')) void apply(event);
    });
    root.addEventListener("focusout", (event) => {
      if (event.target.matches('input[type="date"], [data-filter-date]')) void apply(event);
    });
    root.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || !event.target.matches("[data-filter-date]")) return;
      event.preventDefault();
      void apply(event);
    });
    root.addEventListener("input", (event) => {
      if (!event.target.matches('input[type="search"]') || event.isComposing) return;
      cancel();
      timer = setTimeout(() => void apply(event), 300);
    });
    root.addEventListener("submit", (event) => { event.preventDefault(); void apply(event); });
    return { apply, cancel, sync: () => { cancel(); last = signature(read()); } };
  },

  bindSearch(input, onChange) {
    return this.bindFilters(input, {
      read: () => ({ query: input.value.trim() }),
      onChange: ({ query }, context) => onChange(query, context),
    });
  },

  bindFilterChips(root, onChange) {
    const bindings = this.filterChipBindings ||= new WeakMap();
    bindings.get(root)?.abort();
    const binding = new AbortController();
    bindings.set(root, binding);
    const selector = "[data-filter-key], [data-dash-filter]";
    root.addEventListener("click", (event) => {
      const button = event.target.closest(selector);
      if (!button || !root.contains(button) || button.getAttribute("aria-pressed") === "true") return;
      const group = button.closest('[role="group"]') || root;
      group.querySelectorAll(selector).forEach((item) => item.setAttribute("aria-pressed", String(item === button)));
      onChange(button.dataset.filterKey ?? button.dataset.dashFilter);
    }, { signal: binding.signal });
  },

  filterDate(value) {
    let iso = value.trim();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(iso)) {
      const match = /^(\d{1,2})\s+([a-z]{3}|sept)\s+(\d{4})$/i.exec(iso);
      if (!match) return "";
      const [, day, name, year] = match;
      const month = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"].indexOf(name.slice(0, 3).toLowerCase()) + 1;
      if (!month) return "";
      iso = `${year}-${String(month).padStart(2, "0")}-${day.padStart(2, "0")}`;
    }
    const date = new Date(iso + "T00:00:00Z");
    return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === iso ? iso : "";
  },

  filterDateText(iso) {
    return this.date(iso).replace(/\bSept\b/, "Sep");
  },

  readFilterRange(form, { start = "start", end = "end", display = false } = {}) {
    const values = Object.fromEntries(new FormData(form));
    const fields = [start, end].map((key) => form.elements.namedItem(key));
    const parsed = fields.map((field) => this.filterDate(field.value));
    fields.forEach((field, index) => {
      const message = !parsed[index] ? "Use a date like 1 Dec 2026."
        : field.validity.rangeOverflow || (field.dataset.filterMax && parsed[index] > field.dataset.filterMax)
          ? "Choose a date on or before the latest available date."
        : index === 1 && parsed[0] > parsed[1] ? "Choose an end date on or after the start date." : "";
      this.fieldError(field, message);
      if (display && parsed[index]) field.value = this.filterDateText(parsed[index]);
    });
    if (!parsed[0] || !parsed[1] || parsed[0] > parsed[1] || !form.checkValidity()) return null;
    return { ...values, [start]: parsed[0], [end]: parsed[1] };
  },

  recordButton(label, secondary = "") {
    return `<button class="suite-record" type="button" data-row-open>${this.tableText(label)}${secondary ? this.tableText(secondary, "doc-no") : ""}</button>`;
  },

  tableText(text, className = "") {
    const value = escapeHtml(text);
    return `<span class="suite-cell-text${className ? " " + escapeHtml(className) : ""}" title="${value}">${value}</span>`;
  },

  bulkBar({ actions = "" } = {}) {
    return `<div class="suite-bulk"><span data-selection-count role="status">0 selected</span><div class="btn-row">${actions}</div></div>`;
  },

  dataTable({ label, columns, rows, minWidth, select = false, open = false, empty = "No records", emptyActions = "" }) {
    const esc = escapeHtml;
    const check = (attrs) => `<label class="suite-check"><input type="checkbox" ${attrs}></label>`;
    const hasWidths = columns.some(({ width, key }) => Number.isFinite(width) || key === "actions");
    const colgroup = hasWidths ? `<colgroup>${select ? '<col class="suite-select-col">' : ""}${columns.map(({ key, width }) => {
      const style = Number.isFinite(width) && width > 0 ? ` style="width:${width}px"` : "";
      return `<col${key === "actions" ? ' class="suite-actions-col"' : ""}${style}>`;
    }).join("")}</colgroup>` : "";
    const sortable = columns.filter((column) => column.sort !== false);
    const phone = sortable.length || select ? `<div class="suite-table-mobile">
      ${select ? `<label class="suite-mobile-select"><input type="checkbox" data-check-all> Select visible</label>` : ""}
      ${sortable.length ? `<label>Sort by <select data-mobile-sort><option value="">Default</option>
        ${sortable.map((column) => `<option value="${esc(column.key)}">${esc(column.label)}</option>
          <option value="-${esc(column.key)}">${esc(column.label)} (descending)</option>`).join("")}</select></label>` : ""}
    </div>` : "";
    return `<div class="suite-table-scroll">${phone}<table class="data-table suite-table${hasWidths ? " suite-table-fixed" : ""}" data-suite-table${open ? " data-open-rows" : ""}
        role="table" aria-label="${esc(label)}"${Number.isFinite(minWidth) ? ` style="--suite-table-min:${minWidth}px"` : ""}>
      ${colgroup}
      <thead role="rowgroup"><tr role="row">${select ? `<th scope="col" role="columnheader" class="suite-select">${check('data-check-all aria-label="Select visible records"')}</th>` : ""}
        ${columns.map(({ key, label, numeric, sort }) => `<th scope="col" role="columnheader" data-column="${esc(key)}" aria-label="${esc(label || "Actions")}"${numeric ? ' class="num"' : ""}>
          ${sort === false ? esc(label) : `<button type="button" class="suite-sort" data-sort="${esc(key)}"${numeric ? " data-number" : ""}>${esc(label)}<i class="ti ti-selector" aria-hidden="true"></i></button>`}
        </th>`).join("")}</tr></thead>
      <tbody role="rowgroup">${rows.map((row) => `<tr role="row" data-row-key="${esc(row.key)}"${row.selected ? ' aria-current="true"' : ""}>
        ${select ? `<td role="cell" class="suite-select">${row.selectable === false ? "" : check(`data-check-row aria-label="Select ${esc(row.key)}"`)}</td>` : ""}
        ${columns.map(({ key, label, numeric }) => `<td role="cell" data-column="${esc(key)}" data-label="${esc(label)}"${numeric ? ' class="num"' : ""}
          ${row.values?.[key] != null ? `data-value="${esc(row.values[key])}"` : ""}>${row.cells[key] ?? ""}</td>`).join("")}
      </tr>`).join("")}</tbody>
    </table><div data-table-empty${rows.length ? " hidden" : ""}>${this.emptyState({ title: empty, compact: true, actions: emptyActions })}</div></div>`;
  },

  compareValues(a, b, numeric) {
    if (numeric) {
      const parts = (v) => /^([−+-]?\s*₹?)(\d[\d,]*)(?:\.(\d+))?$/.exec(v);
      const x = parts(a);
      const y = parts(b);
      if (x && y) {
        const places = Math.max(x[3]?.length || 0, y[3]?.length || 0);
        const exact = ([, sign, whole, fraction = ""]) =>
          BigInt(whole.replaceAll(",", "") + fraction.padEnd(places, "0")) * (/^[-−]/.test(sign) ? -1n : 1n);
        const first = exact(x);
        const second = exact(y);
        return first < second ? -1 : first > second ? 1 : 0;
      }
    }
    return a.localeCompare(b, "en-IN", { sensitivity: "base", numeric: true });
  },

  bindTable(root, { onOpen, onSelection } = {}) {
    const table = root.querySelector("[data-suite-table]");
    const body = table.tBodies[0];
    const rows = [...body.rows];
    const masters = [...root.querySelectorAll("[data-check-all]")];
    const mobileSort = root.querySelector("[data-mobile-sort]");
    const visible = () => rows.filter((row) => !row.hidden);
    const boxes = () => visible().map((row) => row.querySelector("[data-check-row]")).filter(Boolean);
    const selected = () => boxes().filter((box) => box.checked).map((box) => box.closest("tr").dataset.rowKey);
    const refresh = () => {
      const keys = selected();
      masters.forEach((master) => {
        const count = boxes().length;
        master.disabled = !count;
        master.checked = count > 0 && keys.length === count;
        master.indeterminate = keys.length > 0 && keys.length < count;
      });
      const counter = root.querySelector("[data-selection-count]");
      if (counter) counter.textContent = `${keys.length} selected`;
      root.querySelector("[data-table-empty]").hidden = Boolean(visible().length);
      if (onSelection) onSelection(keys);
    };
    const select = (key) => rows.forEach((row) => {
      if (row.dataset.rowKey === key) row.setAttribute("aria-current", "true");
      else row.removeAttribute("aria-current");
      row.querySelector("[data-row-open]")?.setAttribute("aria-expanded", String(row.dataset.rowKey === key));
    });
    const search = (query) => {
      const text = query.trim().toLowerCase();
      rows.forEach((row) => { row.hidden = !row.textContent.toLowerCase().includes(text); });
      refresh();
    };
    root.addEventListener("change", (event) => {
      if (masters.includes(event.target)) boxes().forEach((box) => { box.checked = event.target.checked; });
      if (event.target.matches("[data-check-all], [data-check-row]")) refresh();
    });
    const sortRows = (control, ascending) => {
      table.querySelector("[aria-sort]")?.removeAttribute("aria-sort");
      if (!control) { body.append(...rows); return; }
      const head = control.closest("th");
      head.setAttribute("aria-sort", ascending ? "ascending" : "descending");
      const value = (row) => {
        const cell = row.cells[head.cellIndex];
        return cell.dataset.value ?? cell.textContent.trim();
      };
      body.append(...[...rows].sort((a, b) => this.compareValues(value(a), value(b), control.hasAttribute("data-number")) * (ascending ? 1 : -1)));
    };
    if (mobileSort) mobileSort.onchange = () => {
      const ascending = !mobileSort.value.startsWith("-");
      const key = ascending ? mobileSort.value : mobileSort.value.slice(1);
      sortRows([...table.querySelectorAll("[data-sort]")].find((control) => control.dataset.sort === key), ascending);
    };
    table.addEventListener("click", (event) => {
      const sort = event.target.closest("[data-sort]");
      if (sort) {
        const head = sort.closest("th");
        const ascending = head.getAttribute("aria-sort") !== "ascending";
        sortRows(sort, ascending);
        if (mobileSort) mobileSort.value = `${ascending ? "" : "-"}${sort.dataset.sort}`;
        return;
      }
      const row = event.target.closest("[data-row-key]");
      const trigger = event.target.closest("[data-row-open]");
      if (row && onOpen && (trigger || table.hasAttribute("data-open-rows")
        && !event.target.closest("a, button, input, select, textarea, label, summary"))) {
        onOpen(row.dataset.rowKey, trigger || row.querySelector("[data-row-open]"));
      }
    });
    refresh();
    return { selected, select, search, refresh };
  },

  facets(pairs = []) {
    const visible = pairs.filter(([, value]) => value != null && value !== "");
    return visible.length ? `<dl class="suite-facets">${visible.map(([label, value]) =>
      `<div><dt>${escapeHtml(label)}</dt><dd>${value}</dd></div>`).join("")}</dl>` : "";
  },

  objectHeader({ title, number = "", status = "", facets = [], actions = "" }) {
    const esc = escapeHtml;
    return `<section class="suite-object card"><div class="page-header page-header-row">
      <div><div class="suite-heading"><h1>${esc(title)}</h1>${status}</div>
        ${number ? `<div class="doc-no cell-muted">${esc(number)}</div>` : ""}</div>
      ${actions ? `<div class="page-actions">${actions}</div>` : ""}</div>${this.facets(facets)}</section>`;
  },

  sidePanel({ id, title, number = "", status = "", facets = [], href = "", tabs = [], active, body = "", footer = "", modal = false }) {
    const esc = escapeHtml;
    const tag = modal ? "dialog" : "aside";
    return `<${tag} class="suite-side${modal ? " suite-side-modal" : ""}" id="${esc(id)}" aria-labelledby="${esc(id)}-title">
      <header class="suite-side-head"><div class="suite-side-tools">
        ${href ? `<a href="${esc(href)}" class="btn btn-sm">Open in full page <i class="ti ti-external-link" aria-hidden="true"></i></a>` : ""}
        <button class="icon-btn suite-side-close" data-close-panel type="button" aria-label="Close panel"><i class="ti ti-x" aria-hidden="true"></i></button></div>
        <div class="suite-heading"><h2 id="${esc(id)}-title" tabindex="-1">${esc(title)}</h2>${status}</div>
        ${number ? `<div class="doc-no cell-muted">${esc(number)}</div>` : ""}${this.facets(facets)}</header>
      <div class="suite-side-body">${tabs.length ? this.tabs(id + "-tabs", tabs, active || tabs[0].key) : body}</div>
      ${footer ? `<footer class="suite-side-foot">${footer}</footer>` : ""}
    </${tag}>`;
  },

  bindPanel(panel, { opener, onClose, focus = true } = {}) {
    const modal = panel.tagName === "DIALOG";
    const close = () => {
      if (onClose?.() === false) return;
      if (modal && panel.open) panel.close();
      panel.remove();
      if (opener?.isConnected) opener.focus({ preventScroll: true });
    };
    panel.querySelector("[data-close-panel]").onclick = close;
    panel.addEventListener(modal ? "cancel" : "keydown", (event) => {
      if (modal || event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        close();
      }
    });
    if (modal) panel.showModal();
    if (focus && (modal || opener)) panel.querySelector("h2").focus({ preventScroll: true });
    return close;
  },

  openPreview(host, options, binding) {
    host.querySelector(".suite-side-modal[data-record-preview]")?.remove();
    host.insertAdjacentHTML("beforeend", this.sidePanel({ ...options, modal: true }));
    const panel = host.lastElementChild;
    panel.dataset.recordPreview = "";
    this.bindPanel(panel, binding);
    this.bindWhy(panel);
    return panel;
  },

  whyDrawer(evidence) {
    return evidence ? `<span class="suite-why-trigger"><button type="button" class="btn btn-sm" data-open-why>Why</button><template>${evidence}</template></span>` : "";
  },

  bindWhy(root, onOpen) {
    root.querySelectorAll("[data-open-why]").forEach((opener) => {
      opener.onclick = () => {
        const host = root.closest("#appContent") || root;
        if (host.querySelector("#suiteWhy")) return;
        host.insertAdjacentHTML("beforeend", this.sidePanel({
          id: "suiteWhy", title: "Why", body: opener.nextElementSibling.innerHTML, modal: true,
        }));
        const panel = host.querySelector("#suiteWhy");
        this.bindPanel(panel, { opener });
        onOpen?.(opener, panel);
      };
    });
  },

  timeline(items) {
    return `<ol class="suite-timeline">${items.map(({ title, date, detail }) =>
      `<li><div><strong>${escapeHtml(title)}</strong>${detail ? `<div class="cell-muted">${escapeHtml(detail)}</div>` : ""}</div>
        ${date ? `<time>${escapeHtml(this.date(date))}</time>` : ""}</li>`).join("")}</ol>`;
  },

  formSection(title, body) {
    return `<section class="suite-form-section">${title ? `<h3>${escapeHtml(title)}</h3>` : ""}${body}</section>`;
  },

  formActions({ primary, secondary = "" }) {
    return `<div class="suite-form-actions">${secondary}${primary}</div>`;
  },

  fieldError(input, message = "") {
    const id = input.dataset.fieldError;
    let error = id && document.getElementById(id);
    if (!error && message) {
      error = document.createElement("span");
      error.id = `fieldError-${this.nextErrorId = (this.nextErrorId || 0) + 1}`;
      error.className = "field-error suite-field-error";
      error.setAttribute("aria-live", "polite");
      input.after(error);
      input.dataset.fieldError = error.id;
      input.setAttribute("aria-describedby", [input.getAttribute("aria-describedby"), error.id].filter(Boolean).join(" "));
    }
    if (error) error.textContent = message;
    if (message) input.setAttribute("aria-invalid", "true");
    else input.removeAttribute("aria-invalid");
  },

  skeletonRows(rows, label) {
    return `<div class="suite-skeleton">${this.loadingState(rows, label)}</div>`;
  },

  tooltip(text) {
    const id = `suite-tooltip-${this.nextTooltipId = (this.nextTooltipId || 0) + 1}`;
    return `<span class="suite-tooltip" tabindex="0" aria-label="More information" aria-describedby="${id}">
      <i class="ti ti-info-circle" aria-hidden="true"></i><span id="${id}" role="tooltip">${escapeHtml(text)}</span></span>`;
  },

  /** A bordered surface with a header, a body and an optional footer. All parts are markup the caller escaped. */
  card({ title = "", sub = "", body = "", actions = "", foot = "", cls = "", id = "", info = "" } = {}) {
    return `<section class="card ${cls}"${id ? ` id="${escapeHtml(id)}"` : ""}>
      ${title ? `<div class="card-head"><div><h2 class="card-title">${title}${info ? " " + this.info(info) : ""}</h2>${sub ? `<p class="card-sub">${sub}</p>` : ""}</div>${actions ? `<div class="card-actions">${actions}</div>` : ""}</div>` : ""}
      <div class="card-body">${body}</div>
      ${foot ? `<div class="card-foot">${foot}</div>` : ""}
    </section>`;
  },

  STAGE_MARKS: { done: "✓", blocked: "✕", waiting: "", todo: "" },

  /**
   * Where a case is, one segment per stage: done, current, waiting, blocked or not started. Each stage may link to its
   * record. `note` is the sentence under the strip ("Now: …").
   */
  stageStrip({ stages = [], label = "Where this case is", note = "", bare = false } = {}) {
    const items = stages.map((s, i) => {
      const state = ["done", "current", "waiting", "todo", "blocked"].includes(s.state) ? s.state : "todo";
      const mark = state === "done" ? "✓" : state === "blocked" ? "✕" : String(i + 1);
      const body = `<span class="stage-mark" aria-hidden="true">${mark}</span>
        <span class="stage-body"><span class="stage-name">${escapeHtml(s.name || "")}</span>${s.meta ? `<span class="stage-meta">${escapeHtml(s.meta)}</span>` : ""}</span>`;
      return s.href
        ? `<a class="stage stage-${state}${s.current ? " stage-current" : ""}" href="${escapeHtml(s.href)}"${state === "current" ? ' aria-current="step"' : ""}>${body}</a>`
        : `<span class="stage stage-${state}${s.current ? " stage-current" : ""}"${state === "current" ? ' aria-current="step"' : ""}>${body}</span>`;
    }).join("");
    return `<div class="stage-strip${bare ? " is-bare" : ""}"><div role="list" aria-label="${escapeHtml(label)}" style="display:flex;flex:1;min-width:0;">${items}</div></div>
      ${note ? `<div class="stage-note"><strong>Now:</strong> ${note}</div>` : ""}`;
  },

  /**
   * The rule, its version and the numbers behind a calculated figure. A calculated number never carries a confidence
   * percentage: it carries the rule that made it and the inputs it used. `rows` is [[label, value], …] (escaped here).
   */
  why({ title = "How this is worked out", rule = "", rows = [], note = "" } = {}) {
    return Why.render({ title, rule, rows, note });
  },

  /**
   * One compact suggestion: what it noticed, the evidence, and Accept or Dismiss for a person. It is markup only; the
   * screen wires the two buttons. It never changes a price, a ranking or a quantity by itself.
   */
  aiCard({ title = "Suggested by AI", text = "", evidence = "", acceptId = "", dismissId = "", acceptLabel = "Accept", dismissLabel = "Dismiss" } = {}) {
    return `<div class="ai-card" role="note">
      <i class="ti ti-sparkles" aria-hidden="true"></i>
      <div class="ai-card-body">
        <div class="ai-card-head"><strong>${escapeHtml(title)}</strong>${this.pill("Suggestion", "ai", { dot: false })}</div>
        <div class="ai-card-text">${text}</div>
        ${evidence ? `<div class="ai-card-evidence">${evidence}</div>` : ""}
        <div class="ai-card-actions">
          ${acceptId ? `<button type="button" class="btn btn-sm btn-primary" id="${escapeHtml(acceptId)}">${escapeHtml(acceptLabel)}</button>` : ""}
          ${dismissId ? `<button type="button" class="btn btn-sm" id="${escapeHtml(dismissId)}">${escapeHtml(dismissLabel)}</button>` : ""}
        </div>
      </div>
    </div>`;
  },

  /** The one place a screen's decision lives. `actions` is markup (buttons with ids for the screen to wire). */
  decisionBar({ note = "", actions = "", fields = "", sticky = false, label = "Decision" } = {}) {
    return `<div class="decision-bar${sticky ? " is-sticky" : ""}" role="group" aria-label="${escapeHtml(label)}">
      ${note ? `<div class="decision-bar-note">${note}</div>` : ""}${fields}
      <div class="decision-bar-actions">${actions}</div>
    </div>`;
  },

  /**
   * "Are you sure? Yes / Not yet" in place of a button, for the few actions that cannot be taken back (approve, send, award).
   * The button steps aside, the pair takes its place, focus moves to "Not yet" (the safe answer), Escape is "Not yet" and
   * focus goes back to the button. Both answers are off while `onYes` runs; if it throws, the message is shown in words
   * beside the pair and the pair stays for another try. Call it from the button's click handler.
   */
  confirmInline(button, { question = "Are you sure?", yesLabel = "Yes", noLabel = "Not yet", yesId = "", noId = "", onYes } = {}) {
    if (!button || button.dataset.confirming) return null;
    button.dataset.confirming = "1";
    // ids for tests and scripts: the button's own id plus Yes / No
    if (!yesId && button.id) yesId = `${button.id}Yes`;
    if (!noId && button.id) noId = `${button.id}No`;
    const group = document.createElement("span");
    group.className = "btn-row confirm-inline";
    group.setAttribute("role", "group");
    group.setAttribute("aria-label", question);
    group.innerHTML = `<span class="confirm-inline-q">${escapeHtml(question)}</span>
      <button type="button" class="btn btn-sm btn-primary"${yesId ? ` id="${escapeHtml(yesId)}"` : ""}>${escapeHtml(yesLabel)}</button>
      <button type="button" class="btn btn-sm"${noId ? ` id="${escapeHtml(noId)}"` : ""}>${escapeHtml(noLabel)}</button>
      <span class="u-danger u-text-sm confirm-inline-err" role="alert"></span>
      <span class="sr-only" role="status" aria-live="polite"></span>`;
    const [yes, no] = group.querySelectorAll("button");
    const err = group.querySelector(".confirm-inline-err");
    const live = group.querySelector('[role="status"]');
    let running = false;
    const close = (refocus = true) => {
      group.remove();
      delete button.dataset.confirming;
      if (!button.isConnected) return;
      button.style.display = "";
      if (refocus && !button.hidden) button.focus();
    };
    group.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !running) { e.preventDefault(); e.stopPropagation(); close(); }
    });
    no.addEventListener("click", () => { if (!running) close(); });
    yes.addEventListener("click", async () => {
      if (running) return;
      running = true;
      yes.disabled = true;
      no.disabled = true;
      err.textContent = "";
      try {
        await onYes();
        if (group.isConnected) close(false);
      } catch (e) {
        err.textContent = (e && e.message) || "That did not work. Try again.";
        yes.disabled = false;
        no.disabled = false;
        yes.focus();
      } finally {
        running = false;
      }
    });
    button.style.display = "none"; // not `hidden`: a screen may show or hide the button itself meanwhile
    button.after(group);
    no.focus();
    // said after it is on the page, so a screen reader announces it
    setTimeout(() => { live.textContent = `${question} Choose ${yesLabel} or ${noLabel}.`; }, 50);
    return group;
  },

  /** The side panel: where this record came from, and what it made. One entry per step, oldest first. */
  tracePanel({ title = "Trace", rows = [], foot = "" } = {}) {
    return `<aside class="trace-aside" aria-label="${escapeHtml(title)}">
      <div class="trace-aside-head"><h2>${escapeHtml(title)}</h2></div>
      <ol class="trace-list">${rows.map((r) => `<li class="trace-entry ${r.state ? `is-${escapeHtml(r.state)}` : ""}">
        <span class="trace-dot" aria-hidden="true"></span>
        <div class="trace-body">
          <div class="trace-who">${r.href ? `<a href="${escapeHtml(r.href)}">${escapeHtml(r.who || r.what || "")}</a>` : escapeHtml(r.who || r.what || "")}</div>
          ${r.role || r.when ? `<div class="trace-role">${escapeHtml([r.role, r.when].filter(Boolean).join(" · "))}</div>` : ""}
          ${r.what && r.who ? `<div class="trace-what">${escapeHtml(r.what)}</div>` : ""}
          ${r.diff ? `<div class="trace-diff">${escapeHtml(r.diff)}</div>` : ""}
        </div></li>`).join("")}</ol>
      ${foot ? `<div class="card-foot">${foot}</div>` : ""}
    </aside>`;
  },

  /** A screen or list with nothing in it: what is missing, and the next step. */
  emptyState({ title = "Nothing here yet", text = "", next = "", actions = "", icon = "ti-inbox", compact = false } = {}) {
    return `<div class="state${compact ? " is-compact" : ""}">
      <div class="state-icon"><i class="ti ${escapeHtml(icon)}" aria-hidden="true"></i></div>
      <strong class="state-title">${escapeHtml(title)}</strong>
      ${text || next ? `<p class="state-text">${text}${next ? `${text ? " " : ""}Next: ${next}` : ""}</p>` : ""}
      ${actions ? `<div class="state-actions">${actions}</div>` : ""}
    </div>`;
  },

  /**
   * A page the person may not open: say so in words, name what is missing, and give a way back. `error` is a failed
   * `API.getJSON` (its `detail` and `permission` come from the server). Use it where a screen would otherwise say
   * "could not load".
   */
  noAccess({ what = "this page", error = null } = {}) {
    const permission = error && error.permission ? error.permission : "";
    const text = (error && error.detail ? `${escapeHtml(error.detail)} ` : "")
      + (permission ? `Ask your administrator for the permission <code>${escapeHtml(permission)}</code>.` : "Ask your administrator if you need it.");
    return this.emptyState({
      title: `You do not have access to ${what}`,
      text,
      icon: "ti-lock",
      actions: '<a class="btn btn-sm" href="#/my-work">Back to My work</a>',
    });
  },

  /** While a page waits for the server: a quiet skeleton, so nothing jumps when the figures arrive. */
  loadingState(rows = 3, label = "Loading…") {
    return `<div class="state-loading" role="status"><span class="sr-only">${escapeHtml(label)}</span>
      ${Array.from({ length: rows }, (_, i) => `<div class="skeleton-line w-${i % 3 === 0 ? 80 : i % 3 === 1 ? 60 : 40}"></div>`).join("")}
    </div>`;
  },

  /** A page that could not load: what failed, and the one thing to try. */
  errorState({ title = "This page could not load", text = "Reload the page; if it still fails, tell your administrator.", action = "" } = {}) {
    return `<div class="state is-error" role="alert">
      <div class="state-icon"><i class="ti ti-alert-triangle" aria-hidden="true"></i></div>
      <strong class="state-title">${escapeHtml(title)}</strong>
      <p class="state-text">${escapeHtml(text)}</p>
      ${action ? `<div class="state-actions">${action}</div>` : ""}
    </div>`;
  },

  /**
   * The company's own word for a thing (plant / branch, store / warehouse) once A3 sends it with the person
   * (`GET /api/me` → `labels`). The screen keeps the plain English word as the fallback, so it reads today and
   * changes to the company's word the day the API sends one.
   */
  label(key, fallback) {
    const labels = ((typeof Auth !== "undefined" && Auth.me) || {}).labels || {};
    return escapeHtml(labels[key] || fallback);
  },

  /** A stored rule and its version in words ("mrp v1" → "MRP rule, version 1"); an unknown label is left as stored. */
  ruleWords(raw) {
    const text = String(raw || "").trim();
    const found = /^([a-z_]+) v(\d+)/.exec(text);
    if (!found) return text;
    const names = {
      mrp: "MRP rule",
      stock_check: "Store check rule",
      supplier_selection: "Supplier selection rule",
      buying_route: "Buying route rule",
      touchless_po: "Touchless order rule",
      approval: "Approval rule",
    };
    const name = names[found[1]];
    return name ? `${name}, version ${found[2]} (${text})` : text;
  },

  /** Where a record came from, and when it was last brought in. Never a made-up system. */
  sourceTag(source, at) {
    if (!source && !at) return "";
    const when = at ? ` · ${this.date(at)}` : "";
    return `<span class="src-tag"><span class="dot" aria-hidden="true"></span>${escapeHtml(`Source: ${source || "ERP"}${when}`)}</span>`;
  },

  /** A meter: how much of a budget or a quantity is used, with the two figures in words. */
  meter({ label = "", value = 0, max = 100, text = "", tone = "" }) {
    const pct = max ? Math.max(0, Math.min(100, (Number(value) / Number(max)) * 100)) : 0;
    return `<div><div class="meter-label"><span>${escapeHtml(label)}</span><span>${escapeHtml(text || `${Math.round(pct)}%`)}</span></div>
      <div class="meter${tone ? ` is-${tone}` : ""}" role="img" aria-label="${escapeHtml(`${label}: ${Math.round(pct)}%`)}"><span style="width:${pct.toFixed(1)}%"></span></div></div>`;
  },

  // ---------------------------------------------------------------- the document page helpers

  /** The approval steps of a request or an order as a timeline: who, in what role, their decision and when. */
  approvalSteps(steps, labels) {
    if (!steps || !steps.length) return "";
    return `<ol class="timeline">${steps.map((s) => {
      const tone = s.status === "waiting" ? "draft" : statusTone(s.status);
      return `<li class="tl-${tone}">
        <div class="tl-head"><span class="tl-who">${escapeHtml(s.name)}</span><span class="badge badge-${tone}">${escapeHtml(labels[s.status] || s.status)}</span></div>
        <div class="tl-meta">${escapeHtml(s.designation || s.role)}${s.stand_in ? ` · ${escapeHtml(s.stand_in)} standing in` : ""}${s.acted_at ? ` · ${this.date(s.acted_at)}` : ""}</div>
        ${s.comment ? `<div class="tl-note">“${escapeHtml(s.comment)}”</div>` : ""}
        ${s.why ? Why.approval(s, { note: s.why }) || Why.render({ reasons: [s.why] }) : ""}
      </li>`;
    }).join("")}</ol>`;
  },

  /** Label and value pairs for the side of a document page. Values are markup the caller has escaped; empty ones are left out. */
  facts(pairs) {
    const rows = pairs.filter(([, v]) => v !== "" && v !== null && v !== undefined);
    return `<dl class="facts facts-stack">${rows.map(([k, v]) => `<div><dt>${escapeHtml(k)}</dt><dd>${v}</dd></div>`).join("")}</dl>`;
  },

  /** The totals under a document's lines: [label, amount] pairs; the last one is the grand total. Zero tax lines are left out. */
  totals(pairs) {
    const rows = pairs.filter(([label, v], i) => i === pairs.length - 1 || !/GST|cess/i.test(label) || Number(v) !== 0);
    return `<dl class="totals">${rows.map(([label, v], i) => {
      const grand = i === rows.length - 1 ? " grand" : "";
      return `<dt class="${grand}">${escapeHtml(label)}</dt><dd class="${grand}">${this.money(v)}</dd>`;
    }).join("")}</dl>`;
  },

  // An amount, a quantity with its unit, or a percentage: "₹1,890", "10 NOS", "18%", "1,274.40"
  FIGURE: /^[-−]?(?:[₹$€£]\s?)?\d[\d,]*(?:\.\d+)?(?:\s?%|\s[A-Za-z]{1,6})?$/,
  FIGURE_COLUMN: /^(?:amount|quantity|qty|unit price|price|value|total|gross amount|net paid|taxable amount|tds|gst|rate|on hand|on order|short)$/i,

  /** Right-aligns the columns of figures, and labels each cell with its column (a list stacks into cards on a phone). */
  enhanceTables(root) {
    (root || document).querySelectorAll("table.data-table:not([data-aligned])").forEach((table) => {
      const heads = table.querySelectorAll("thead th");
      const rows = [...table.querySelectorAll("tbody tr")].filter((tr) => tr.children.length === heads.length);
      if (!heads.length || !rows.length) return;
      table.dataset.aligned = "1";
      heads.forEach((th, i) => {
        const label = th.textContent.trim();
        rows.forEach((tr) => { if (label && !tr.children[i].dataset.label) tr.children[i].dataset.label = label; });
        const firstLines = rows.map((tr) => tr.children[i].innerText.trim().split("\n")[0].trim()).filter((t) => t && t !== "—");
        const numeric = th.classList.contains("num") || this.FIGURE_COLUMN.test(label)
          || firstLines.length && firstLines.every((t) => this.FIGURE.test(t));
        if (!numeric) return;
        th.classList.add("num");
        rows.forEach((tr) => tr.children[i].classList.add("num"));
      });
    });
    this.fitTables(root);
  },

  /** Legacy tables scroll within their card. Suite tables have their own scroll container. */
  fitTables(root) {
    (root || document).querySelectorAll("table.data-table, table.table").forEach((table) => {
      if (table.closest(".suite-table-scroll")) return;
      const card = table.closest(".table-wrap, .panel, .card");
      if (!card) return;
      const measure = () => card.classList.toggle("is-scroll", table.scrollWidth > card.clientWidth + 2);
      measure();
      if (!card.dataset.fitWatched) {
        card.dataset.fitWatched = "1";
        if (typeof ResizeObserver === "function") new ResizeObserver(measure).observe(card);
      }
    });
  },
};

const ListSearch = {
  /** A search box above the table of a list page; it hides the rows that do not contain the words typed. */
  attach(route, id) {
    const wrap = document.getElementById("tableWrap");
    if (id || !wrap || !ExportList.NAMES[route] || document.getElementById("listSearch")) return;
    const bar = document.createElement("div");
    bar.className = "table-toolbar";
    bar.innerHTML = `<label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search this list</span>
      <input id="listSearch" type="search" placeholder="Search this list" autocomplete="off"></label>`;
    const tabs = wrap.previousElementSibling && wrap.previousElementSibling.classList.contains("tabs") ? wrap.previousElementSibling : null;
    (tabs || wrap).before(bar);
    const input = bar.querySelector("input");
    let query = Router.context?.params.search || "";
    input.value = query;
    const apply = () => {
      const words = query.toLowerCase();
      let shown = 0;
      const rows = wrap.querySelectorAll("tbody tr");
      rows.forEach((tr) => {
        const hit = !words || tr.textContent.toLowerCase().includes(words);
        tr.hidden = !hit;
        if (hit) shown += 1;
      });
      let none = wrap.querySelector(".table-search-empty");
      if (words && rows.length && !shown) {
        if (!none) {
          none = document.createElement("div");
          none.className = "table-search-empty";
          wrap.appendChild(none);
        }
        none.textContent = `Nothing in this list matches "${query}".`;
      } else if (none) none.remove();
    };
    UI.bindSearch(input, (value) => {
      query = value;
      Router.rememberFilters({ search: query || null });
      apply();
    });
    if (query) apply();
    new MutationObserver(() => { if (query) apply(); }).observe(wrap, { childList: true });
  },
};

/**
 * The shell sets the saved theme before painting. Light is the default on new browsers.
 */
const Theme = {
  KEY: "procureos_theme",
  choice() { try { return localStorage.getItem(this.KEY); } catch { return null; } },
  apply(choice = this.choice(), { remember = true } = {}) {
    const dark = choice === "dark";
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    if (remember) { try { localStorage.setItem(this.KEY, dark ? "dark" : "light"); } catch { /* storage blocked */ } }
    const btn = document.getElementById("themeBtn");
    if (btn) {
      btn.innerHTML = `<i class="ti ${dark ? "ti-sun" : "ti-moon"}" aria-hidden="true"></i>`;
      const label = dark ? "Switch to light theme" : "Switch to dark theme";
      btn.setAttribute("aria-label", label);
      btn.title = label;
    }
    document.dispatchEvent(new CustomEvent("themechange", { detail: { theme: dark ? "dark" : "light" } }));
  },
  toggle() { this.apply(document.documentElement.dataset.theme === "dark" ? "light" : "dark"); },
  init() {
    this.apply(this.choice(), { remember: false });
    const btn = document.getElementById("themeBtn");
    if (btn) btn.addEventListener("click", () => this.toggle());
  },
};

/**
 * The "Why?" panel is fixed to the viewport and placed on opening, so a table's clipped card can never cut it off. One
 * open at a time; a scroll, a resize, Escape or a click elsewhere closes it.
 */
(function () {
  const closeAll = (except) => document.querySelectorAll(".why[open]").forEach((d) => { if (d !== except) d.open = false; });
  const place = (details) => {
    const pop = details.querySelector(".why-pop");
    if (!pop) return;
    pop.style.visibility = "hidden";
    pop.style.left = "0px"; pop.style.top = "0px";
    const anchor = details.getBoundingClientRect();
    const box = pop.getBoundingClientRect();
    const vw = document.documentElement.clientWidth;
    const vh = window.innerHeight;
    let left = Math.min(Math.max(8, anchor.left), Math.max(8, vw - box.width - 8));
    let top = anchor.bottom + 6;
    if (top + box.height > vh - 8) top = Math.max(8, anchor.top - box.height - 6);
    pop.style.left = `${Math.round(left)}px`;
    pop.style.top = `${Math.round(top)}px`;
    pop.style.visibility = "";
  };
  document.addEventListener("toggle", (e) => {
    const details = e.target;
    if (!details || !details.classList || !details.classList.contains("why")) return;
    closeAll(details);
    if (details.open) place(details);
  }, true);
  document.addEventListener("click", (e) => { if (!e.target.closest || !e.target.closest(".why")) closeAll(null); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeAll(null); });
  document.addEventListener("scroll", () => closeAll(null), true);
  window.addEventListener("resize", () => closeAll(null));
})();

(function () {
  let queued = false;
  const run = () => { queued = false; UI.enhanceTables(document.getElementById("appContent")); };
  const start = () => new MutationObserver(() => {
    if (!queued) { queued = true; requestAnimationFrame(run); }
  }).observe(document.getElementById("appContent") || document.body, { childList: true, subtree: true });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();

/**
 * Tabs for a page that holds several jobs: the first view is the job the person came for, the rest is one click away.
 * Every panel stays in the page (hidden), so a screen's ids and wiring do not change.
 */
UI.tabs = function (id, tabs, active) {
  const live = tabs.filter((t) => t && t.html && String(t.html).trim());
  if (!live.length) return "";
  if (live.length === 1) return live[0].html;
  const on = live.some((t) => t.key === active) ? active : live[0].key;
  const esc = (v) => String(v).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const buttons = live.map((t) => `<button type="button" role="tab" id="${id}-tab-${t.key}" data-tabs="${id}" data-tab="${t.key}"
      aria-controls="${id}-panel-${t.key}" aria-selected="${t.key === on}" tabindex="${t.key === on ? 0 : -1}" class="${t.key === on ? "is-active" : ""}">${esc(t.label)}${
      t.count ? ` <span class="cx-tab-count${t.hot ? " is-hot" : ""}">${esc(t.count)}</span>` : ""}</button>`).join("");
  const panels = live.map((t) => `<div role="tabpanel" id="${id}-panel-${t.key}" data-tabs-panel="${id}" data-tab="${t.key}"
      aria-labelledby="${id}-tab-${t.key}"${t.key === on ? "" : " hidden"}>${t.html}</div>`).join("");
  return `<div class="cx-tabs" role="tablist" id="${id}">${buttons}</div>${panels}`;
};
UI.showTab = function (id, key) {
  document.querySelectorAll(`[data-tabs="${id}"]`).forEach((b) => {
    const on = b.dataset.tab === key;
    b.classList.toggle("is-active", on);
    b.setAttribute("aria-selected", String(on));
    b.tabIndex = on ? 0 : -1; // one stop in the tab order; the arrow keys move between tabs
  });
  document.querySelectorAll(`[data-tabs-panel="${id}"]`).forEach((p) => { p.hidden = p.dataset.tab !== key; });
};
/** Left and right move between tabs, Home and End jump to the first and last (the tab pattern of WAI-ARIA). */
document.addEventListener("keydown", (e) => {
  const b = e.target.closest ? e.target.closest('button[role="tab"][data-tabs]') : null;
  if (!b || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
  const all = [...document.querySelectorAll(`button[role="tab"][data-tabs="${b.dataset.tabs}"]`)];
  const at = all.indexOf(b);
  const next = e.key === "Home" ? 0 : e.key === "End" ? all.length - 1 : (at + (e.key === "ArrowRight" ? 1 : -1) + all.length) % all.length;
  e.preventDefault();
  all[next].focus();
  UI.showTab(b.dataset.tabs, all[next].dataset.tab);
});
UI.showTabOf = function (el) {
  const panel = el && el.closest ? el.closest("[data-tabs-panel]") : null;
  if (panel && panel.hidden) UI.showTab(panel.dataset.tabsPanel, panel.dataset.tab);
};
document.addEventListener("click", (e) => {
  const b = e.target.closest ? e.target.closest("button[data-tabs]") : null;
  if (b) UI.showTab(b.dataset.tabs, b.dataset.tab);
});

/**
 * A list with a detail pane (the decision queue) on a phone: the list shows first; choosing a row opens the detail on
 * its own with a "Back to the list" button above it. Wide screens show both side by side and this does nothing.
 */
(function () {
  const phone = () => window.matchMedia("(max-width: 900px)").matches;
  const open = (row) => {
    const queue = row.closest(".cx-queue");
    if (!queue || !phone() || !queue.querySelector(".cx-detail")) return;
    let back = queue.querySelector(":scope > .cx-queue-back");
    if (!back) {
      back = document.createElement("button");
      back.type = "button";
      back.className = "btn btn-sm cx-queue-back";
      back.innerHTML = '<i class="ti ti-arrow-left" aria-hidden="true"></i>Back to the list';
      queue.prepend(back);
    }
    queue.classList.add("is-detail");
    back.scrollIntoView({ block: "start" });
    back.focus({ preventScroll: true });
  };
  document.addEventListener("click", (e) => {
    const row = e.target.closest ? e.target.closest(".cx-queue-row") : null;
    if (row && !e.target.closest("a")) { open(row); return; }
    const back = e.target.closest ? e.target.closest(".cx-queue-back") : null;
    if (!back) return;
    const queue = back.closest(".cx-queue");
    queue.classList.remove("is-detail");
    const picked = queue.querySelector(".cx-queue-row.is-selected");
    if (picked) { picked.scrollIntoView({ block: "center" }); picked.focus({ preventScroll: true }); }
  });
  document.addEventListener("keydown", (e) => {
    if ((e.key === "Enter" || e.key === " ") && e.target.classList && e.target.classList.contains("cx-queue-row")) open(e.target);
  });
})();
