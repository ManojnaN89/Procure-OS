/**
 * Agent Trail: one WebSocket feed that drives three surfaces — the drawer,
 * the floating assistant's live ticker, and (via API.getTrail) the full
 * history page. This module owns the live connection and a small in-memory
 * ring buffer; each surface renders from it independently.
 */
const AGENT_COLORS = {
  "Orchestrator": "#5B47D6",
  "Auction Agent": "#B45309",
  "RFQ Agent": "#2453C7",
  "Requisition Agent": "#13683A",
  "Source-to-Pay Agent": "#BE185D",
};

/**
 * The trace of one record on the plan-to-RFQ chain: back to the plan line it came from, forward to the RFQ, with the
 * stage it stands at. A screen places `Trace.link(kind, no)` (or any `data-trace-kind` link) and calls `Trace.wire`.
 * Read only: `/api/trace/chain/{kind}/{no}` is the only thing it asks for.
 */
const Trace = {
  panel: null,

  link(kind, no, label = "Full trace") {
    return `<a href="#" class="trace-link" data-trace-kind="${escapeHtml(kind)}" data-trace-no="${escapeHtml(no)}">${escapeHtml(label)}</a>`;
  },

  wire(root) {
    if (!root) return;
    root.querySelectorAll("[data-trace-kind]").forEach((a) => {
      if (a.dataset.traceWired) return;
      a.dataset.traceWired = "1";
      a.addEventListener("click", (evt) => {
        evt.preventDefault();
        this.open(a.dataset.traceKind, a.dataset.traceNo);
      });
    });
  },

  async open(kind, no) {
    this.close();
    FlowStrip.ensureStyles(); // the dots and the panel's look live in one place, with the plan strip
    const overlay = document.createElement("div");
    overlay.className = "trace-overlay";
    const panel = document.createElement("aside");
    panel.className = "trace-panel";
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-modal", "true");
    panel.setAttribute("aria-label", "Trace of this record through the plan");
    panel.innerHTML = `
      <div class="trace-panel-head">
        <div><div class="panel-title" style="margin:0;">Trace</div>
          <div class="cell-muted" style="font-size:12px;">${escapeHtml(`${kind} ${no}`)}</div></div>
        <button class="btn btn-sm" type="button" data-trace-close>Close</button>
      </div>
      <div class="trace-panel-body"><div class="empty-state">Loading…</div></div>`;
    document.body.append(overlay, panel);
    this.panel = panel;
    overlay.addEventListener("click", () => this.close());
    panel.querySelector("[data-trace-close]").addEventListener("click", () => this.close());
    this.onKey = (evt) => {
      if (evt.key === "Escape") this.close();
    };
    document.addEventListener("keydown", this.onKey);
    try {
      const chain = await API.getJSON(`/api/trace/chain/${encodeURIComponent(kind)}/${encodeURIComponent(no)}`);
      if (this.panel !== panel) return; // the person closed it while it loaded
      const rows = (chain.rows || []).map((r) => {
        const state = String(r.status || "todo");
        const mark = state === "done" ? "✓" : state === "blocked" ? "✕" : state === "waiting" ? "•" : "";
        const who = state === "done" ? (r.who ? `by ${r.who}` : "") : r.who ? `waiting for ${r.who}` : "";
        const when = [who, r.at ? formatDate(r.at) : "", PLAN_STATE_WORDS[state] || ""].filter(Boolean).join(" · ");
        return `<a class="trace-row${r.current ? " is-current" : ""}" href="${escapeHtml(r.href || "#")}">
          <span class="pfs-${escapeHtml(state)}" style="display:flex;"><span class="pfs-dot" aria-hidden="true">${mark}</span></span>
          <span style="flex:1;min-width:0;">
            <span style="display:block;font-size:12.5px;">${escapeHtml(r.label)}${r.current ? ' <span class="cell-muted">· you are here</span>' : ""}</span>
            <span class="trace-when">${escapeHtml(when)}</span>
          </span></a>`;
      }).join("");
      panel.innerHTML = `
        <div class="trace-panel-head">
          <div><div class="panel-title" style="margin:0;">Trace</div>
            <div class="cell-muted" style="font-size:12px;">${escapeHtml(chain.title || `${kind} ${no}`)}</div></div>
          <button class="btn btn-sm" type="button" data-trace-close>Close</button>
        </div>
        <div class="trace-panel-body">
          <div class="cell-muted" style="font-size:12px;margin-bottom:6px;">Plan line ${escapeHtml(chain.plan_no)}</div>
          ${rows}
          <div style="margin-top:12px;"><a class="btn btn-sm" href="#/plan-tracker">Open plan to RFQ</a></div>
        </div>`;
      panel.querySelector("[data-trace-close]").addEventListener("click", () => this.close());
      panel.querySelectorAll(".trace-row").forEach((a) => a.addEventListener("click", () => this.close()));
    } catch (err) {
      const body = panel.querySelector(".trace-panel-body");
      const missing = String(err && err.message).includes("404");
      if (body) body.innerHTML = `<div class="empty-state">${missing ? "This record is not on a plan line yet, so there is nothing to trace." : "Couldn't load the trace. Try again."}</div>`;
    }
  },

  close() {
    if (this.onKey) document.removeEventListener("keydown", this.onKey);
    this.onKey = null;
    this.panel = null;
    document.querySelectorAll(".trace-panel, .trace-overlay").forEach((el) => el.remove());
  },
};

const Trail = {
  socket: null,
  recent: [], // ring buffer, newest first
  maxBuffer: 30,
  listeners: [],

  init(sessionId) {
    this.connect(sessionId);
  },

  subscribe(fn) {
    this.listeners.push(fn);
    return () => { this.listeners = this.listeners.filter((l) => l !== fn); };
  },

  notify(event) {
    this.listeners.forEach((fn) => fn(event, this.recent));
  },

  connect(sessionId) {
    const url = Auth.socketUrl(`/ws/trail/${sessionId}`);
    try {
      this.socket = new WebSocket(url);
    } catch {
      return;
    }

    this.socket.addEventListener("open", () => {
      const dotEl = document.getElementById("trailDot");
      if (dotEl) dotEl.style.display = "none";
    });

    this.socket.addEventListener("message", (msg) => {
      try {
        const evt = JSON.parse(msg.data);
        this.recent.unshift(evt);
        if (this.recent.length > this.maxBuffer) this.recent.pop();
        const dotEl = document.getElementById("trailDot");
        if (dotEl) dotEl.style.display = "block";
        this.notify(evt);
      } catch { /* ignore malformed frames */ }
    });
  },

  colorFor(agent) {
    return AGENT_COLORS[agent] || "#2453C7";
  },

  summarize(result) {
    if (!result || typeof result !== "object") return String(result);
    if (result.error) return `\u26a0 ${escapeHtml(result.error)}`;
    return Object.entries(result).slice(0, 3)
      .map(([k, v]) => `${k}: ${JSON.stringify(v)}`).join("  \u00b7  ");
  },

  /** Builds one trail-entry DOM node — shared markup for drawer, ticker detail, and full page. */
  renderEntry(evt, { expandable = true, isNew = false } = {}) {
    const el = document.createElement("div");
    el.className = "trail-entry" + (isNew ? " new" : "");
    el.style.setProperty("--agent-color", this.colorFor(evt.agent));
    el.style.borderLeftColor = this.colorFor(evt.agent);
    const time = evt.created_at || evt.timestamp
      ? new Date(evt.created_at || evt.timestamp).toLocaleTimeString()
      : "";
    el.innerHTML = `
      <div class="trail-entry-top">
        <span class="trail-agent" style="color:${this.colorFor(evt.agent)}">${escapeHtml(evt.agent)}</span>
        <span class="trail-time">${time}</span>
      </div>
      <div class="trail-skill">\u2192 ${escapeHtml(evt.skill)}</div>
      <div class="trail-meta">${this.summarize(evt.result)}</div>
      <div class="trail-detail">Arguments\n${JSON.stringify(evt.args, null, 2)}\n\nResult\n${JSON.stringify(evt.result, null, 2)}</div>
    `;
    if (expandable) {
      el.addEventListener("click", () => el.classList.toggle("expanded"));
    }
    return el;
  },

  /** Exports the persisted trail from Postgres (via /api/trail), not the
   *  live in-memory buffer — the buffer resets on every page refresh even
   *  though the real audit trail survives in the database the whole time. */
  async exportLog() {
    try {
      const rows = await API.getTrail({ session_id: Conversation.sessionId, limit: 500 });
      const blob = new Blob([JSON.stringify(rows, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `procureos-agent-trail-${Date.now()}.json`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      alert("Couldn't export the trail log: " + err.message);
    }
  },
};
