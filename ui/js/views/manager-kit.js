/**
 * Shared pieces of the Manager's pages: small inline-SVG charts (horizontal bars with a target line, columns, stacked
 * columns, a line), a segmented switch, a bar-in-a-cell, the dialog that asks for a choice and a reason, and the record
 * header pieces of the decision page. Read only: every figure comes from the server and is drawn as given.
 *
 * To move to the shared kit (js/ui-kit.js) and delete here once it has them: `moreItem` (UI.moreItem on the req-ui
 * branch), `purchaseTrail` (UI.purchaseTrail names the approval step "Approval" until it is done on that branch) and
 * `recordHeader` (UI.recordHeader should give a number it does not recognise the same document-number span).
 */
const ManagerKit = (() => {
  const esc = (value) => escapeHtml(value);
  const grid = "var(--color-chart-grid)";
  const muted = "var(--color-text-muted)";
  const ink = "var(--color-text)";
  const WIDTH = 1100;

  /** A round axis for values from `low` (zero or below) to `max`: ticks in steps of 1, 2, 2.5 or 5 times a power of ten. */
  function scale(max, wanted = 4, low = 0) {
    const top = Number(max) > 0 ? Number(max) : 0;
    const bottom = Number(low) < 0 ? Number(low) : 0;
    const span = top - bottom || 1;
    const rough = span / wanted;
    const power = 10 ** Math.floor(Math.log10(rough));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((s) => s >= rough);
    const first = Math.floor(bottom / step - 1e-9), last = Math.max(Math.ceil(top / step - 1e-9), first + 1);
    return { min: step * first, max: step * last, ticks: Array.from({ length: last - first + 1 }, (_, i) => step * (first + i)) };
  }

  const text = (value, x, y, { anchor = "start", fill = muted, size = 12, weight = 400 } = {}) =>
    `<text x="${x}" y="${y}" text-anchor="${anchor}" fill="${fill}" font-size="${size}" font-weight="${weight}">${esc(value)}</text>`;

  const frame = (height, label, body) => `<svg class="mgr-chart" role="img" aria-label="${esc(label)}" viewBox="0 0 ${WIDTH} ${height}"
    width="${WIDTH}" height="${height}" focusable="false"><title>${esc(label)}</title>${body}</svg>`;

  const empty = (label, note = "Nothing to show for this period") => `<div class="mgr-chart-empty" role="img" aria-label="${esc(label)}">${esc(note)}</div>`;

  /** Horizontal bars, biggest first. rows: [{ label, value, tone, muted }]; target draws a dashed line at that value. */
  function hbar({ rows, format, label, max, target = null }) {
    if (!rows.length) return empty(label);
    const left = 230, right = 90, top = 26, gap = 32, track = WIDTH - left - right;
    const axis = scale(Math.max(max ?? 0, target ?? 0, ...rows.map((r) => Math.abs(r.value))));
    const height = top + rows.length * gap + 14;
    const x = (v) => left + (v / axis.max) * track;
    const lines = axis.ticks.map((t) => `<line x1="${x(t)}" y1="${top - 6}" x2="${x(t)}" y2="${height - 10}" stroke="${grid}"/>
      ${text(format(t), x(t), 14, { anchor: "middle" })}`).join("");
    const bars = rows.map((r, i) => {
      const y = top + i * gap;
      const colour = r.tone === "warning" ? "var(--color-warning)" : r.tone === "danger" ? "var(--color-danger)" : "var(--color-chart-1)";
      return `<g><title>${esc(`${r.label}: ${format(r.value)}`)}</title>
        ${text(r.label.length > 30 ? `${r.label.slice(0, 29)}…` : r.label, left - 12, y + 15, { anchor: "end", fill: ink })}
        <rect x="${left}" y="${y + 3}" width="${Math.max(0, x(r.value) - left)}" height="20" fill="${colour}"${r.muted ? ' opacity="0.45"' : ""}/>
        ${text(format(r.value), x(r.value) + 8, y + 17, { fill: ink })}</g>`;
    }).join("");
    const mark = target == null ? "" : `<line x1="${x(target)}" y1="${top - 6}" x2="${x(target)}" y2="${height - 10}" stroke="${ink}" stroke-dasharray="4 4"/>`;
    return frame(height, label, lines + bars + mark);
  }

  /** The frame of a chart with columns or a line: a left axis with ticks and one label per month. */
  function plot({ points, format, label, max, low = 0, height = 280 }) {
    const left = 70, right = 20, top = 34, bottom = 34;
    const axis = scale(max, 4, low);
    const inner = height - top - bottom;
    const y = (v) => top + inner - ((v - axis.min) / (axis.max - axis.min)) * inner;
    const step = (WIDTH - left - right) / points.length;
    const x = (i) => left + step * (i + 0.5);
    const lines = axis.ticks.map((t) => `<line x1="${left}" y1="${y(t)}" x2="${WIDTH - right}" y2="${y(t)}" stroke="${grid}"/>
      ${text(format(t), left - 10, y(t) + 4, { anchor: "end" })}`).join("");
    const labels = points.map((p, i) => text(p.label, x(i), height - 10, { anchor: "middle" })).join("");
    return { left, step, x, y, base: y(0), frame: (body) => frame(height, label, lines + labels + body) };
  }

  /** Columns, one per point: { label, value }. Values are labelled above the column. */
  function columns({ points, format, label }) {
    if (!points.length) return empty(label);
    const p = plot({ points, format, label, max: Math.max(...points.map((q) => q.value), 0), low: Math.min(...points.map((q) => q.value), 0) });
    const w = Math.min(46, p.step * 0.5);
    return p.frame(points.map((q, i) => {
      const top = Math.min(p.y(q.value), p.base), height = Math.abs(p.base - p.y(q.value));
      const at = q.value < 0 ? p.base + height + 15 : top - 7; // a negative column is labelled under it
      return `<g><title>${esc(`${q.label}: ${format(q.value)}`)}</title>
        <rect x="${p.x(i) - w / 2}" y="${top}" width="${w}" height="${height}" fill="${q.value < 0 ? "var(--color-danger)" : "var(--color-chart-1)"}"/>
        ${q.value ? text(format(q.value), p.x(i), at, { anchor: "middle", fill: ink }) : ""}</g>`;
    }).join(""));
  }

  /** Stacked columns: { label, a, b, note }; a on the bottom (teal), b above it (amber); note is written above the stack. */
  function stacked({ points, format, label }) {
    if (!points.length) return empty(label);
    const p = plot({ points, format, label, max: Math.max(...points.map((q) => q.a + q.b), 0) });
    const w = Math.min(46, p.step * 0.5);
    return p.frame(points.map((q, i) => {
      const a = p.base - p.y(q.a), b = p.base - p.y(q.a + q.b) - a;
      return `<g><title>${esc(`${q.label}: on contract ${format(q.a)}, off contract ${format(q.b)}`)}</title>
        <rect x="${p.x(i) - w / 2}" y="${p.base - a}" width="${w}" height="${a}" fill="var(--color-chart-1)"/>
        <rect x="${p.x(i) - w / 2}" y="${p.base - a - b}" width="${w}" height="${b}" fill="#E8B05A"/>
        ${q.note ? text(q.note, p.x(i), p.base - a - b - 7, { anchor: "middle", fill: ink }) : ""}</g>`;
    }).join(""));
  }

  /** A line over months: { label, value | null }. A month with no value breaks the line. */
  function line({ points, format, label }) {
    if (!points.some((q) => q.value != null)) return empty(label);
    const p = plot({ points, format, label, max: Math.max(...points.map((q) => q.value ?? 0)) });
    let path = "", open = false;
    points.forEach((q, i) => {
      if (q.value == null) { open = false; return; }
      path += `${open ? "L" : "M"}${p.x(i)} ${p.y(q.value)} `;
      open = true;
    });
    const dots = points.map((q, i) => q.value == null ? "" : `<g><title>${esc(`${q.label}: ${format(q.value)}`)}</title>
      <circle cx="${p.x(i)}" cy="${p.y(q.value)}" r="4" fill="var(--color-surface)" stroke="var(--color-chart-1)" stroke-width="2"/>
      ${text(format(q.value), p.x(i), p.y(q.value) - 10, { anchor: "middle", fill: ink })}</g>`).join("");
    return p.frame(`<path d="${path}" fill="none" stroke="var(--color-chart-1)" stroke-width="2.5" stroke-linejoin="round"/>${dots}`);
  }

  /** A bar in a table cell: `value` of 100 (or of `max`); `mark` puts a tick at a value (the 80% alert, the 95% target). */
  function cellBar({ value, max = 100, tone = "", mark = null, label = "" }) {
    const share = (v) => Math.max(0, Math.min(100, (Number(v) / max) * 100));
    return `<span class="mgr-bar${tone ? ` is-${tone}` : ""}" role="img" aria-label="${esc(label)}"><i style="width:${share(value)}%"></i>${
      mark == null ? "" : `<b style="left:${share(mark)}%"></b>`}</span>`;
  }

  /** Two or three buttons that switch a view in place; "All" goes last. items: [{ key, label, count }] */
  function seg(items, active, name) {
    return `<div class="mgr-seg" role="group" aria-label="${esc(name)}">${items.map((item) =>
      `<button type="button" data-seg="${esc(item.key)}" aria-pressed="${item.key === active}">${esc(item.label)}${
        item.count == null ? "" : ` <span class="mgr-seg-count">${esc(item.count)}</span>`}</button>`).join("")}</div>`;
  }

  /**
   * A dialog that asks for a choice and a reason, then does the work. fields: [{ name, label, type: "choice" | "text" |
   * "number" | "area" | "select" | "check", options: [{ value, label, note, disabled }], required, value, hint }].
   * `submit(values)` may throw an Error: its message is shown in the dialog and nothing closes. Resolves true after it worked.
   */
  function ask({ title, sub = "", fields, confirm, submit }) {
    return new Promise((resolve) => {
      const dialog = document.createElement("dialog");
      dialog.className = "mgr-dialog";
      const control = (f) => {
        if (f.type === "choice") {
          return `<div class="mgr-choices" role="radiogroup" aria-label="${esc(f.label)}">${f.options.map((o, i) => `<label class="mgr-choice${o.disabled ? " is-off" : ""}">
            <input type="radio" name="${esc(f.name)}" value="${esc(o.value)}"${o.disabled ? " disabled" : ""}${f.value === o.value || (!f.value && i === 0 && !o.disabled && f.first) ? " checked" : ""}>
            <span>${esc(o.label)}</span>${o.note ? `<span class="mgr-choice-note">${esc(o.note)}</span>` : ""}</label>`).join("")}</div>`;
        }
        if (f.type === "area") return `<textarea name="${esc(f.name)}" rows="3"${f.required ? " required" : ""}>${esc(f.value ?? "")}</textarea>`;
        if (f.type === "select") return `<select name="${esc(f.name)}">${f.options.map((o) =>
          `<option value="${esc(o.value)}"${o.value === f.value ? " selected" : ""}>${esc(o.label)}</option>`).join("")}</select>`;
        if (f.type === "check") return `<label class="mgr-check"><input type="checkbox" name="${esc(f.name)}"${f.required ? " required" : ""}> ${esc(f.hint)}</label>`;
        return `<input name="${esc(f.name)}" type="text"${f.type === "number" ? ' inputmode="decimal"' : ""}
          value="${esc(f.value ?? "")}"${f.required ? " required" : ""} autocomplete="off">`;
      };
      dialog.innerHTML = `<form method="dialog" novalidate>
        <header><h2>${esc(title)}</h2>${sub ? `<p>${esc(sub)}</p>` : ""}</header>
        <div class="mgr-dialog-body">${fields.map((f) => f.type === "check"
          ? `<div class="mgr-field">${control(f)}</div>`
          : `<div class="mgr-field"><div class="mgr-label">${esc(f.label)}</div>${control(f)}</div>`).join("")}
          <div class="mgr-dialog-error field-error" role="alert"></div></div>
        <footer><button type="button" class="btn" data-cancel>Cancel</button><button type="submit" class="btn btn-primary">${esc(confirm)}</button></footer>
      </form>`;
      const form = dialog.querySelector("form");
      const error = dialog.querySelector(".mgr-dialog-error");
      const opener = document.activeElement;
      const finish = (done) => {
        dialog.close();
        dialog.remove();
        if (opener?.isConnected) opener.focus({ preventScroll: true });
        resolve(done);
      };
      dialog.querySelector("[data-cancel]").onclick = () => finish(false);
      dialog.addEventListener("cancel", (event) => { event.preventDefault(); finish(false); });
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        error.textContent = "";
        const values = {};
        for (const f of fields) {
          const el = form.elements[f.name];
          values[f.name] = f.type === "check" ? el.checked : f.type === "choice" ? form.querySelector(`input[name="${f.name}"]:checked`)?.value ?? "" : el.value.trim();
          if (f.required && (values[f.name] === "" || values[f.name] === false)) {
            error.textContent = f.type === "choice" ? `Choose: ${f.label.toLowerCase()}.` : f.type === "check" ? "Tick the box to continue." : `${f.label} is needed.`;
            return;
          }
        }
        const button = form.querySelector("button[type=submit]");
        button.disabled = true;
        try {
          await submit(values);
          finish(true);
        } catch (failure) {
          error.textContent = failure?.detail || failure?.message || "That did not work. Try again.";
          button.disabled = false;
        }
      });
      document.body.append(dialog);
      dialog.showModal();
      form.querySelector("input:checked, input:not([type=radio]), textarea, select")?.focus();
    });
  }

  /** Doc number as a link to its page when the number says what it is. */
  function docLink(no) {
    const href = /^PO-/.test(no) ? `#/purchase-orders/${no}` : /^PR-/.test(no) ? `#/requisitions/${no}` : /^RFQ-/.test(no) ? `#/rfqs/${no}` : "";
    return UI.documentNumber(no, { href });
  }

  /** Run a POST that answers { ok, data }; a refusal becomes an Error that carries the server's sentence. */
  async function post(path, body) {
    const { ok, data } = await API.postJSON(path, body);
    if (!ok) throw Object.assign(new Error(data?.detail || "That did not work."), { detail: typeof data?.detail === "string" ? data.detail : "" });
    return data;
  }

  /**
   * One row of a record header's More menu: an icon (Tabler name) and the words; `danger` (reject, cancel) is drawn in red
   * and goes last. The shared UI.moreItem where the kit has it, else the same markup.
   */
  function moreItem(label, { id = "", icon = "", danger = false, data = {}, title = "" } = {}) {
    if (typeof UI.moreItem === "function") return UI.moreItem(label, { id, icon, danger, data, title });
    const attrs = (id ? ` id="${esc(id)}"` : "") + (title ? ` title="${esc(title)}"` : "") + Object.entries(data).map(([key, value]) =>
      ` data-${esc(key.replace(/[A-Z]/g, (c) => "-" + c.toLowerCase()))}="${esc(value)}"`).join("");
    return `<button type="button" class="btn btn-sm${danger ? " is-danger" : ""}"${attrs}>${icon ? `<i class="ti ti-${esc(icon)}" aria-hidden="true"></i>` : ""}${esc(label)}</button>`;
  }

  /**
   * The trail of a buying case, as UI.purchaseTrail draws it (Request, Approval, RFQ, PO, Goods received, Invoice, Paid), with
   * the approval step named "Approval" until it is done and "Approved" after, so a step that waits never reads "Approved".
   */
  function purchaseTrail({ label = "Progress", stopped = false, compact = false, ...facts }) {
    const NAMES = { request: "Request", approved: "Approved", rfq: "RFQ", po: "PO", goods: "Goods received", invoice: "Invoice", paid: "Paid" };
    const steps = Object.entries(NAMES).filter(([key]) => facts[key]).map(([key, name]) => {
      const { done = false, href, by, autopilot, lines = [], part = false, bad = false, title } = facts[key];
      const who = key === "approved" ? [[autopilot ? UI.actorName("Autopilot") : by, autopilot ? "auto" : ""]] : [];
      return { name: key === "approved" && !done ? "Approval" : name, href, done, part, bad, who, lines, title };
    });
    const now = stopped ? -1 : steps.findIndex((step) => !step.done);
    return UI.recordTrail({ label, steps, now, plain: true, compact });
  }

  /** UI.recordHeader, with a number the kit does not recognise (SUP-008, Proposal 12) in the same document-number span. */
  function recordHeader(options) {
    const html = UI.recordHeader(options);
    if (UI.documentInfo(options.number)) return html;
    const plain = esc(options.number);
    return html.replace(`<h1 class="rec-std-title">${plain}`,
      `<h1 class="rec-std-title"><span class="document-number"><span class="doc-no">${plain}</span></span>`);
  }

  return { hbar, columns, stacked, line, cellBar, seg, ask, docLink, post, scale, moreItem, purchaseTrail, recordHeader };
})();
