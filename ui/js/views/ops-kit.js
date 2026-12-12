/**
 * Small shared helpers of the Operations screens (requester and store): the History tab of a record that has no
 * timeline endpoint of its own yet, and the item and status words of a work-list row. The standard pieces themselves
 * (work-list table, Next step, record header) come from ui-kit.js; nothing here restyles them.
 *
 * History: each record's page calls `OpsKit.mountHistory(root, type, id, fallback)`. A record with a timeline endpoint
 * of its own (`TIMELINES`) is drawn by `DocTimeline.mount` from that endpoint, the same table as every other record.
 * A record without one still reads the `/api/activity/{type}/{id}` feed (oldest first) and draws it with
 * `DocTimeline.table`.
 */
const OpsKit = {
  /** The History endpoint of each record type that has one (platform/record_history_api.py), by the record's number. */
  TIMELINES: {
    goods_receipt: (no) => `/api/receipts/${encodeURIComponent(no)}/timeline`,
    material_request: (no) => `/api/material-requests/${encodeURIComponent(no)}/timeline`,
    service_entry: (no) => `/api/services/entries/${encodeURIComponent(no)}/timeline`,
    stock_check: (no) => `/api/store-checks/${encodeURIComponent(no)}/timeline`,
  },

  /** The History tab for `UI.tabs`; `mountHistory` fills it once the page is in the document. */
  historyTab(label = "History") {
    return { key: "history", label, html: `<div data-ops-history>${UI.loadingState(3, "Loading the history…")}</div><div data-ops-trail></div>` };
  },

  /** The events of one record as DocTimeline rows: {at, who, automated, what}. */
  async historyEvents(type, id) {
    const view = typeof WorkViews !== "undefined" ? WorkViews.active() : "";
    const data = await API.getJSON(`/api/activity/${encodeURIComponent(type)}/${encodeURIComponent(id)}?view=${encodeURIComponent(view || "")}`);
    return (data.events || []).map((step) => {
      const automated = UI.isAutomatedActor(step.who) || step.who === "System";
      const mark = step.id && step.id !== id ? `${step.id} · ` : "";
      return { at: step.at, who: step.mine ? "You" : UI.actorName(step.who) || "—", automated, what: `${mark}${step.action}`, own: step.id === id };
    }).sort((a, b) => String(a.at || "").localeCompare(String(b.at || "")));
  },

  /**
   * Draw the History tab inside `root`: from the record's own timeline endpoint when it has one. For a record without
   * one, `fallback` ([{title, detail, date}], the record's own dates) is shown when the feed is empty or the person
   * may not read it, so the tab never holds only an error.
   */
  async mountHistory(root, type, id, fallback = [], empty = "Nothing has happened yet.") {
    const host = root?.querySelector("[data-ops-history]");
    if (!host) return;
    // "How the system decided" stays under the table when the record has decision steps (it hides itself when it has none)
    if (typeof DecisionTrail !== "undefined") void DecisionTrail.mount(root.querySelector("[data-ops-trail]"), { type, id });
    const timeline = this.TIMELINES[type];
    if (timeline) return DocTimeline.mount(host, timeline(id), empty, id);
    const own = fallback.map((item) => ({ at: item.date, who: item.who || item.detail || "—", what: item.title }));
    try {
      const events = await this.historyEvents(type, id);
      // the feed follows the whole chain; when it holds nothing of this record itself, add the record's own dates
      const all = events.some((event) => event.own) ? events : [...events, ...own].sort((a, b) => String(a.at || "").localeCompare(String(b.at || "")));
      if (host.isConnected) host.innerHTML = DocTimeline.table(all, empty, id);
    } catch {
      if (host.isConnected) host.innerHTML = DocTimeline.table(own, empty, id);
    }
  },

  /** "Ball bearing +3 more", every item on hover; one item shows its name alone. */
  itemText(names, fallback = "—", hover = "") {
    const list = (names || []).filter(Boolean);
    if (!list.length) return UI.tableText(fallback);
    const shown = list.length === 1 ? list[0] : `${list[0]} +${list.length - 1} more`;
    return UI.tableText(shown, "", list.join("\n"));
  },

  /** A material line MRP planned only to reach the item's minimum lot: a small grey label, the minimum on hover. */
  minimumLot(line) {
    if (!line?.minimum_lot) return "";
    const title = `Planned to reach the item's minimum lot of ${UI.quantity(line.minimum_lot, line.uom)}`;
    return `<div class="cell-muted" data-minimum-lot title="${escapeHtml(title)}">Minimum lot</div>`;
  },

  /** The one quantity of a row: "40 pcs", or "3 items" when the lines differ (each on hover). */
  qtyText(lines, { qty = "qty", uom = "uom", name = "name" } = {}) {
    const list = (lines || []).filter((line) => line[qty] != null);
    if (!list.length) return "—";
    if (list.length === 1) return UI.tableText(UI.quantity(list[0][qty], list[0][uom], 4));
    const detail = list.map((line) => `${line[name] || ""} ${UI.quantity(line[qty], line[uom], 4)}`.trim()).join("\n");
    return UI.tableText(`${list.length} items`, "", detail);
  },

  /** The business day (India time) of a timestamp as YYYY-MM-DD, for a `date` column; a bare date is kept. */
  day(value) {
    if (!value) return "";
    if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value;
    const at = new Date(value);
    return Number.isNaN(at.getTime()) ? "" : new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Kolkata" }).format(at);
  },

  /** A status: plain words, a chip only when this person must act. */
  status(text, { act = false, tone = "waiting", reason = "" } = {}) {
    return UI.statusChip(text, act ? tone : "draft", { act, reason });
  },

  /** The status in a record header: always the pill (ui/STANDARDS.md), whoever looks at it. */
  headerStatus(text, tone = "draft", reason = "") {
    return UI.statusChip(text, tone, { act: true, reason });
  },

  /** Styles of an Operations page: the record page trail and the few Operations rules (the trail card is in kit.css). */
  loadStyles() {
    UI.loadStyles("/css/record-page.css", "/css/ops-pages.css");
  },

  /**
   * The trail of a record as the card of design system section 5 (style A), built by `FinKit.trailCard`. Steps are the ones
   * `trail` takes ({ name, doneName, done, now, part, bad, skipped, href, lines, title }). A step that does not apply
   * (`skipped`) is left out. `status` is the one sentence under the hairline (`statusLine`) and `action` the page's one
   * primary button; with neither, the card has no status line (nothing is said twice).
   */
  trailCard(steps, { label = "Progress", stopped = false, status = "", action = "" } = {}) {
    const given = steps.filter((step) => step && !step.skipped);
    const last = given.map((step) => Boolean(step.done)).lastIndexOf(true);
    const list = given.map((step, at) => ({ ...step, done: !step.now && (Boolean(step.done) || at < last) }));
    const marked = list.findIndex((step) => step.now);
    const now = stopped ? -1 : marked >= 0 ? marked : list.findIndex((step) => !step.done);
    const drawn = list.map((step, at) => ({
      name: step.done && step.doneName ? step.doneName : step.name, href: step.href, title: step.title, lines: step.lines,
      state: step.bad ? (stopped ? "stop" : "late") : step.done ? "done" : step.part ? "part" : at === now ? "now" : "todo",
    }));
    const html = FinKit.trailCard({ label, steps: drawn, status, action });
    return status || action ? html : html.replace(/<div class="fin-status-line"><p><\/p><\/div>/, "");
  },

  /** A person on a line of a trail, as HTML: "You" for the viewer's own name, else the name. */
  person(name) {
    const who = UI.you(name);
    return escapeHtml(who === "you" ? "You" : who);
  },

  /** "With you" or "With Neha Kulkarni" on a line of a trail, as HTML. */
  withWho(name) {
    return escapeHtml(UI.withWho(name));
  },

  /**
   * The sentence of a status line: parts are plain text, or { b } (the state, 600), { red } (lateness, a problem) or
   * { with } (who has it, muted). Joined with " · "; all escaped here.
   */
  statusLine(parts) {
    const esc = escapeHtml;
    return parts.filter(Boolean).map((part) => typeof part === "string" ? esc(part)
      : part.b ? `<b>${esc(part.b)}</b>` : part.red ? `<span class="is-red">${esc(part.red)}</span>`
      : `<span class="is-with">${esc(part.with)}</span>`).join(" · ");
  },

  /**
   * The one-line trail under a record header. Each step is { name, doneName, done, part, bad, skipped, href, lines, title }:
   * `name` is the step to come ("Approval"), `doneName` its words once done ("Approved"). A step before a done step is
   * done too, unless it is marked `now` (a step waiting again, like a new stock check). The current step is the one
   * marked `now`, else the first step not done; none when `stopped` (cancelled, rejected, closed).
   */
  trail(steps, { label = "Progress", stopped = false } = {}) {
    const given = steps.filter(Boolean);
    const last = given.map((step) => Boolean(step.done)).lastIndexOf(true);
    const list = given.map((step, at) => {
      const done = !step.now && (Boolean(step.done) || (at < last && !step.skipped));
      return { ...step, done, name: done && step.doneName ? step.doneName : step.name };
    });
    const marked = list.findIndex((step) => step.now);
    const now = stopped ? -1 : marked >= 0 ? marked : list.findIndex((step) => !step.done && !step.skipped);
    return UI.recordTrail({ label, steps: list, now, plain: true, compact: true });
  },

  /**
   * A record's page header from the side-panel record shape ({ title, number, status, owner, amount, facets, actions }):
   * the standard record header, the owner as a fact, the page's one action as the soft primary.
   */
  recordHeader({ title = "", number = "", status = "", owner = "", amount = "", facets = [], actions = "" } = {}) {
    this.loadStyles();
    return `<div class="ops-record">${UI.recordHeader({
      number, title, status, value: amount ? escapeHtml(amount) : "",
      facts: [...facets, ["Owner", owner ? escapeHtml(owner) : ""]],
      primary: actions.replace(/class="btn btn-primary"/, 'class="btn btn-sm btn-next"'),
    })}</div>`;
  },

  /**
   * The words of a refusal for a person: the server's own sentence when it is one, else `fallback`. A list of field
   * errors, an object or a bare code is never shown.
   */
  errorText(data, fallback = "That did not work. Reload the page and try again.") {
    const detail = data && typeof data === "object" && "detail" in data ? data.detail : data;
    if (typeof detail !== "string") return fallback;
    const text = detail.trim();
    if (!text || /^[a-z0-9_.:-]+$/.test(text) || /^\{|^\[|Traceback|HTTP \d{3}|^\(\d{3}\)/.test(text)) return fallback;
    return text;
  },
};
