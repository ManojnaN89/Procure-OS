// The agent trail: what the assistant and agents did, oldest first, with the evidence behind each step.
// A person sees their own assistant session. An administrator, who already holds audit.view, sees every run in the
// company. Without that permission the Runs and Recommendations tabs stay on screen with one line saying who sees
// them; nothing is shown from another person's session.
const TrailPageView = {
  esc(value) {
    return escapeHtml(value);
  },

  words(value) {
    return String(value ?? "").trim().replace(/_/g, " ");
  },

  /** An agent or a capability as a person reads it; a tool's own name is left exactly as it is stored. */
  agentName(value) {
    const text = this.words(value);
    return text ? text.charAt(0).toUpperCase() + text.slice(1) : "Assistant";
  },

  /** "awaiting_approval (awaiting_approval)" is one label, not two. A tool name keeps its stored form. */
  skillLabel(value) {
    const text = String(value ?? "").trim() || "step";
    const twice = /^(\S+) \(\1\)$/.exec(text);
    return twice ? twice[1] : text;
  },

  labelKey(value) {
    const text = this.words(value);
    return text ? text.charAt(0).toUpperCase() + text.slice(1) : "";
  },

  recKind(value) {
    const known = {
      rfq_draft: "RFQ draft",
      ranking: "Supplier ranking",
      order_explanation: "Order explanation",
      award: "Award",
      consolidation: "Consolidation",
      negotiation_brief: "Negotiation brief",
    };
    const key = String(value || "").trim();
    return known[key] || this.labelKey(key) || "Recommendation";
  },

  when(iso) {
    if (!iso) return "";
    const at = new Date(iso);
    if (Number.isNaN(at.getTime())) return "";
    return at.toLocaleString(AppConfig.currencyLocale, {
      day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
    });
  },

  /** A stored value as a person reads it: never a JSON dump, and never more than a short line. */
  plain(value, depth = 0) {
    if (value === null || value === undefined || value === "") return "";
    if (typeof value === "string") {
      const text = value.replace(/\s+/g, " ").trim();
      return text.length > 240 ? `${text.slice(0, 237)}…` : text;
    }
    if (typeof value === "number" || typeof value === "boolean") return String(value);
    if (Array.isArray(value)) {
      if (!value.length) return "none";
      return value.slice(0, 6).map((one) => this.plain(one, depth + 1)).filter(Boolean).join(", ") + (value.length > 6 ? ` and ${value.length - 6} more` : "");
    }
    if (typeof value === "object") {
      if (depth > 1) return Object.keys(value).length ? `${Object.keys(value).length} fields` : "";
      return Object.entries(value)
        .slice(0, 6)
        .map(([k, v]) => {
          const one = this.plain(v, depth + 1);
          return one ? `${this.words(k)}: ${one}` : "";
        })
        .filter(Boolean)
        .join(" · ");
    }
    return String(value);
  },

  /** A link to the record an agent worked on, when the evidence names one and the screen exists. */
  recordLink(value) {
    const key = String(value || "").trim();
    const found = [
      [/^REQ-[A-Z0-9-]+$/i, "requisitions"],
      [/^PR-[A-Z0-9-]+$/i, "requisitions"],
      [/^RFQ-[A-Z0-9-]+$/i, "rfqs"],
      [/^PO-[A-Z0-9-]+$/i, "purchase-orders"],
      [/^INV-[A-Z0-9-]+$/i, "invoices"],
      [/^PAY-[A-Z0-9-]+$/i, "payments"],
    ].find(([pattern]) => pattern.test(key));
    return found ? `#/${found[1]}/${encodeURIComponent(key)}` : "";
  },

  /** The proposal behind a recommendation is decided in Decisions; there is no per-proposal page. */
  proposalLink(obj) {
    if (!obj || typeof obj !== "object") return "";
    const id = obj.proposal_id ?? obj[".proposal_id"];
    if (!id) return "";
    return `<a href="#/decisions">Open the proposal in Decisions</a>`;
  },

  /** A short sentence about a step, from the fields the server sent. */
  summary(row) {
    const result = row.result && typeof row.result === "object" ? row.result : null;
    if (result) {
      const preferred = ["error", "message", "summary", "detail", "status", "found", "count", "rows", "document"];
      const key = preferred.find((k) => result[k] !== undefined && result[k] !== null && result[k] !== "");
      if (key) {
        const text = this.plain(result[key]);
        if (text) return `${key === "error" ? "Refused" : this.labelKey(key)}: ${text}`;
      }
      const first = Object.entries(result).find(([, v]) => this.plain(v));
      if (first) return `${this.labelKey(first[0])}: ${this.plain(first[1])}`;
    }
    const args = row.args && typeof row.args === "object" ? row.args : null;
    if (args) {
      const first = Object.entries(args).find(([, v]) => this.plain(v));
      if (first) return `${this.labelKey(first[0])}: ${this.plain(first[1])}`;
    }
    return "";
  },

  /** The evidence behind one step: what it used and what came back, in labelled lines. */
  evidence(row) {
    const blocks = [];
    if (row.args && typeof row.args === "object" && Object.keys(row.args).length) {
      blocks.push(`<div><div class="cell-muted u-strong">What it used</div>${this.evidenceList(row.args)}</div>`);
    }
    if (row.result !== undefined && row.result !== null && row.result !== "") {
      blocks.push(`<div><div class="cell-muted u-strong">What came back</div>${this.evidenceList(row.result)}</div>`);
    }
    return blocks.length ? blocks.join("") : `<div class="cell-muted">No further detail was recorded.</div>`;
  },

  evidenceList(obj) {
    if (obj === null || obj === undefined || obj === "") return `<div class="cell-muted">—</div>`;
    if (typeof obj !== "object" || Array.isArray(obj)) return `<div class="u-text-sm">${this.esc(this.plain(obj))}</div>`;
    const rows = Object.entries(obj).map(([k, v]) => {
      const link = this.recordLink(v);
      const value = link ? `<a href="${this.esc(link)}">${this.esc(this.plain(v))}</a>` : this.esc(this.plain(v));
      return `<div><dt>${this.esc(this.labelKey(k))}</dt><dd>${value || "—"}</dd></div>`;
    }).join("");
    return `<dl class="facts facts-stack">${rows}</dl>`;
  },

  stepCard(row) {
    const summary = this.summary(row);
    const proposal = this.proposalLink(row.result) || this.proposalLink(row.args);
    return `<article class="trail-entry" data-step="${this.esc(row.id)}">
      <div class="trail-entry-top">
        <span class="trail-agent">${this.esc(this.agentName(row.agent))}</span>
        <span class="trail-time">${this.esc(this.when(row.created_at))}</span>
      </div>
      <div class="trail-skill">${this.esc(this.skillLabel(row.skill || row.name))}</div>
      ${summary ? `<div class="trail-meta u-muted">${this.esc(summary)}</div>` : ""}
      <details class="more u-mt-2">
        <summary class="u-text-sm">Show the evidence</summary>
        <div class="u-stack-sm u-mt-2">${this.evidence(row)}${proposal ? `<div class="u-text-sm">${proposal}</div>` : ""}</div>
      </details>
    </article>`;
  },

  runCard(run) {
    return `<article class="card" data-run-card="${this.esc(run.id)}">
      <div class="card-head">
        <div>
          <h3 class="card-title">${this.esc(this.agentName(run.agent))}</h3>
          <p class="card-sub">${this.esc([run.capability ? this.agentName(run.capability) : "", run.started_by ? `started by ${this.words(run.started_by)}` : "", this.when(run.started_at)].filter(Boolean).join(" · "))}</p>
        </div>
        <div class="card-actions">
          ${UI.pill(this.agentName(run.status || "unknown"), run.status === "failed" ? "blocked" : run.status === "waiting" ? "waiting" : run.status === "finished" || run.status === "done" ? "done" : "draft")}
          <button type="button" class="btn btn-sm" data-run="${this.esc(run.id)}">${run._open ? "Hide the steps" : "Show the steps"}</button>
        </div>
      </div>
      <div class="card-body" data-run-body="${this.esc(run.id)}"><p class="cell-muted u-m-0 u-text-sm">${this.esc(this.plain(run.input) || "No input recorded.")}</p></div>
    </article>`;
  },

  async render(container) {
    const canSeeAll = Auth.can("audit.view");
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Agent trail</h1>
          <p>${canSeeAll
            ? "Every step the assistant and agents took in this company, oldest first. Each step keeps the evidence behind it."
            : "What the assistant did for you in this session, oldest first. Each step keeps the evidence behind it."}</p>
        </div>
        <div class="page-actions"><a class="btn btn-primary btn-sm" id="openAssistantBtn" href="#/assistant"><i class="ti ti-sparkles" aria-hidden="true"></i>Ask Assistant</a></div>
      </div>
      <div id="trailBody">${UI.loadingState(4, "Loading the trail…")}</div>`;
    // The tabs stay for everyone; only what is inside them is withheld.
    const withheld = `<p class="cell-muted u-text-sm">Only an auditor sees every agent run.</p>`;
    const [steps, runs, recs] = await Promise.all([
      this.stepsHtml(canSeeAll),
      canSeeAll ? this.runsHtml() : { html: `<div id="fullTrailRuns">${withheld}</div>` },
      canSeeAll ? this.recommendationsHtml() : { html: `<div id="fullTrailRecommendations">${withheld}</div>` },
    ]);
    const body = document.getElementById("trailBody");
    if (!body) return; // the person has gone to another page
    // every tab is drawn; without audit.view the last two hold a quiet line instead of the records
    body.innerHTML = UI.tabs("trailTabs", [
      { key: "steps", label: "Steps", count: steps.count, html: steps.html },
      { key: "runs", label: "Runs", count: runs.count, html: runs.html },
      { key: "recommendations", label: "Recommendations", count: recs.count, html: recs.html },
    ], "steps");
    this.wireRuns();
    this.wireRecommendations();
  },

  async stepsHtml(canSeeAll) {
    let rows;
    try {
      rows = await API.getTrail(canSeeAll ? { limit: 200 } : { session_id: Conversation.sessionId, limit: 200 });
    } catch (error) {
      return { html: `<div id="fullTrailList">${error && error.status === 403 ? UI.noAccess({ what: "the agent trail", error }) : UI.errorState({ title: "The trail could not load", text: "Reload this page; if it still fails, tell your administrator." })}</div>` };
    }
    const shown = (Array.isArray(rows) ? rows : [])
      .filter((row) => canSeeAll || String(row.session_id || "") === String(Conversation.sessionId || ""))
      .map((row) => ({ ...row, _at: Date.parse(row.created_at) || 0 }))
      .sort((a, b) => (a._at - b._at) || (Number(a.id) - Number(b.id))); // oldest first
    const html = shown.length
      ? shown.map((row) => this.stepCard(row)).join("")
      : UI.emptyState({
        title: "No agent steps yet",
        text: canSeeAll ? "When an agent runs a case, its steps and the evidence behind them appear here." : "When the assistant runs a case for you, its steps and the evidence behind them appear here.",
        next: canSeeAll ? "" : "Ask it something with Ask Assistant.",
        icon: "ti-history",
      });
    return { count: shown.length, html: `<div id="fullTrailList" class="trail-list u-stack-sm">${html}</div>` };
  },

  async runsHtml() {
    let runs;
    try {
      runs = await API.getJSON("/api/admin/agent-runs?limit=25");
    } catch {
      return { html: `<div id="fullTrailRuns">${UI.errorState({ title: "Runs could not be loaded", text: "Reload the trail; if it still fails, tell your administrator." })}</div>` };
    }
    const ordered = (Array.isArray(runs) ? runs : []).slice().sort((a, b) => Number(a.id) - Number(b.id));
    const html = ordered.length
      ? `<div class="u-stack">${ordered.map((run) => this.runCard(run)).join("")}</div>`
      : UI.emptyState({ title: "No runs yet", text: "An agent run appears here after an agent starts on a case.", icon: "ti-route" });
    return { count: ordered.length, html: `<div id="fullTrailRuns">${html}</div>` };
  },

  wireRuns() {
    const box = document.getElementById("fullTrailRuns");
    if (!box) return;
    box.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-run]");
      if (!btn) return;
      const id = btn.dataset.run;
      const card = btn.closest("[data-run-card]");
      const body = card && card.querySelector(`[data-run-body="${id}"]`);
      if (!body) return;
      const open = body.dataset.loaded === "1";
      if (open) {
        body.hidden = !body.hidden;
        btn.textContent = body.hidden ? "Show the steps" : "Hide the steps";
        return;
      }
      this.loadRun(id, body, btn);
    });
  },

  async loadRun(id, body, button) {
    body.dataset.loaded = "1";
    body.hidden = false;
    button.textContent = "Hide the steps";
    body.innerHTML = UI.loadingState(3);
    let d;
    try {
      d = await API.getJSON(`/api/admin/agent-runs/${encodeURIComponent(id)}`);
    } catch {
      body.innerHTML = UI.errorState({ title: "This run could not load", text: "Reload the trail; if it still fails, tell your administrator." });
      return;
    }
    const steps = Array.isArray(d.steps) ? d.steps : [];
    const calls = Array.isArray(d.tool_audit) ? d.tool_audit : [];
    const recs = Array.isArray(d.recommendations) ? d.recommendations : [];
    const stepRows = steps.map((s) => `<article class="trail-entry u-mt-3">
      <div class="trail-entry-top"><span class="trail-agent">${this.esc(this.agentName(s.kind))}</span><span class="trail-time">${this.esc(this.when(s.at))}</span></div>
      <div class="trail-skill">${this.esc(s.name || "step")}</div>
      <details class="more u-mt-2"><summary class="u-text-sm">Show the evidence</summary>
        <div class="u-mt-2">${this.evidence({ args: s.detail && s.detail.args, result: s.detail && (s.detail.result || s.detail) })}</div>
      </details>
    </article>`).join("");
    const callRows = calls.map((c) => `<li class="u-text-sm">${this.esc(c.action || "tool call")}${c.after ? `: ${this.esc(this.plain(c.after))}` : ""}${c.at ? ` · ${this.esc(this.when(c.at))}` : ""}</li>`).join("");
    const recRows = recs.map((r) => `<article class="u-mt-3">
      <div class="u-strong u-text-sm">${this.esc(this.recKind(r.kind))} · ${this.esc(this.words(r.status))}</div>
      <p class="u-text-sm u-mt-2">${this.esc(r.summary || "")}</p>
      <p class="u-m-0 u-text-sm">${r.business_key ? `${this.recordLink(r.business_key) ? `<a href="${this.esc(this.recordLink(r.business_key))}">Open ${this.esc(r.business_key)}</a>` : this.esc(r.business_key)} ` : ""}${this.proposalLink(r)}</p>
    </article>`).join("");
    body.innerHTML = `
      <dl class="facts facts-stack">
        <div><dt>Status</dt><dd>${this.esc(this.words(d.run.status) || "unknown")}</dd></div>
        <div><dt>Started</dt><dd>${this.esc(this.when(d.run.started_at) || "—")}</dd></div>
        <div><dt>Finished</dt><dd>${this.esc(this.when(d.run.finished_at) || "—")}</dd></div>
        <div><dt>Input</dt><dd>${this.esc(this.plain(d.run.input) || "—")}</dd></div>
      </dl>
      ${stepRows || `<p class="cell-muted u-text-sm">No steps were recorded.</p>`}
      ${callRows ? `<div class="u-mt-3"><div class="cell-muted u-strong">Tool calls</div><ul class="u-list u-mt-2">${callRows}</ul></div>` : ""}
      ${recRows ? `<div class="u-mt-3"><div class="cell-muted u-strong">Recommendations</div>${recRows}</div>` : ""}`;
  },

  async recommendationsHtml() {
    let rows;
    try {
      rows = await API.getJSON("/api/admin/recommendations?limit=100");
    } catch {
      return { html: `<div id="fullTrailRecommendations">${UI.errorState({ title: "Recommendations could not be loaded", text: "Reload the trail; if it still fails, tell your administrator." })}</div>` };
    }
    const ordered = (Array.isArray(rows) ? rows : []).slice().sort((a, b) => Number(a.id) - Number(b.id));
    const html = ordered.length
      ? `<div class="u-stack">${ordered.map((r) => `<article class="card">
          <div class="card-head"><div><h3 class="card-title">${this.esc(this.recKind(r.kind))}</h3>
            <p class="card-sub">${this.esc([r.capability ? this.agentName(r.capability) : "", r.business_key, this.when(r.created_at)].filter(Boolean).join(" · "))}</p></div>
            ${UI.pill(this.agentName(r.status || "unknown"), r.status === "proposed" ? "waiting" : r.status === "accepted" ? "done" : "muted")}</div>
          <div class="card-body"><p class="u-m-0 u-text-sm">${this.esc(r.summary || "")}</p>
            <p class="u-m-0 u-mt-2 u-text-sm">${r.business_key ? `${this.recordLink(r.business_key) ? `<a href="${this.esc(this.recordLink(r.business_key))}">Open ${this.esc(r.business_key)}</a>` : this.esc(r.business_key)} ` : ""}${this.proposalLink(r)}</p>
            <button type="button" class="btn btn-sm u-mt-2" data-rec="${this.esc(r.id)}">Show the evidence</button>
            <div class="u-mt-2" data-rec-body="${this.esc(r.id)}"></div></div>
        </article>`).join("")}</div>`
      : UI.emptyState({ title: "No recommendations yet", text: "When an agent records a recommendation, it appears here with the evidence and proposal it is tied to.", icon: "ti-sparkles" });
    return { count: ordered.length, html: `<div id="fullTrailRecommendations">${html}</div>` };
  },

  wireRecommendations() {
    const box = document.getElementById("fullTrailRecommendations");
    if (!box) return;
    box.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-rec]");
      if (!btn) return;
      const id = btn.dataset.rec;
      const card = btn.closest("article");
      const body = card && card.querySelector(`[data-rec-body="${id}"]`);
      if (!body) return;
      if (body.dataset.loaded === "1") {
        body.hidden = !body.hidden;
        btn.textContent = body.hidden ? "Show the evidence" : "Hide the evidence";
        return;
      }
      this.loadRecommendation(id, body, btn);
    });
  },

  async loadRecommendation(id, body, button) {
    body.dataset.loaded = "1";
    body.hidden = false;
    button.textContent = "Hide the evidence";
    body.innerHTML = UI.loadingState(2);
    let d;
    try {
      d = await API.getJSON(`/api/admin/recommendations/${encodeURIComponent(id)}`);
    } catch {
      body.innerHTML = UI.errorState({ title: "This recommendation could not load", text: "Reload the trail; if it still fails, tell your administrator." });
      return;
    }
    const figures = d.engine_figures && typeof d.engine_figures === "object" ? d.engine_figures : null;
    const evidence = d.evidence && typeof d.evidence === "object" ? d.evidence : null;
    const rules = d.rule_versions && typeof d.rule_versions === "object" ? d.rule_versions : null;
    body.innerHTML = `
      <div class="u-stack-sm">
        <div><div class="cell-muted u-strong">The figures it used</div>
          ${figures ? this.evidenceList(figures) : `<div class="cell-muted u-text-sm">No figures were recorded.</div>`}</div>
        ${evidence ? `<div><div class="cell-muted u-strong">Its evidence</div>${this.evidenceList(evidence)}</div>` : ""}
        ${rules ? `<div><div class="cell-muted u-strong">Rules and versions</div>${this.evidenceList(rules)}</div>` : ""}
        <div class="u-text-sm">${this.proposalLink(d)}${d.run ? `${d.proposal_id ? " · " : ""}Run ${this.esc(d.run.id)}${d.run.started_by ? `, ${this.esc(this.words(d.run.started_by))}` : ""}` : ""}</div>
      </div>`;
  },
};
