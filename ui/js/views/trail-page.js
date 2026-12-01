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
    return iso ? UI.dateTime(iso) : "";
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

  async audit(container) {
    if (!Auth.can("audit.view")) {
      container.innerHTML = UI.noAccess({ what: "audit" });
      return;
    }
    container.innerHTML = `<div class="page-header page-header-row"><h1>Audit</h1>
      <a class="btn" href="/admin/audit">Advanced search</a></div>
      <form class="form-grid" data-audit-filters>
        <label>From<input type="date" name="since"></label>
        ${UI.filterSelect({ label: "Person", name: "actor", options: [["", "All people"]], value: "" })}
        <label>Document number<input type="search" name="document" autocomplete="off"></label>
      </form><div data-audit-results>${UI.loadingState(4)}</div>`;
    const form = container.querySelector("[data-audit-filters]");
    const host = container.querySelector("[data-audit-results]");
    let request;
    const load = async ({ since, actor, document }, isCurrent = () => true) => {
      const turn = request = {};
      const current = () => host.isConnected && isCurrent() && turn === request;
      const query = new URLSearchParams();
      if (since) query.set("since", `${since}T00:00:00+05:30`);
      if (actor) query.set("actor_id", actor);
      if (document.trim()) query.set("entity_id", document.trim());
      try {
        const rows = await API.getJSON(`/api/admin/audit${query.size ? "?" + query : ""}`);
        if (!current()) return;
        for (const row of rows.filter((entry) => entry.actor_id != null)) {
          const select = form.elements.actor;
          if ([...select.options].some((option) => option.value === String(row.actor_id))) continue;
          const label = UI.actor(row);
          select.add(new Option(label === "User" ? `User · ${row.actor_id}` : label, row.actor_id));
        }
        host.innerHTML = UI.dataTable({
          label: "Audit events", minWidth: 730, open: true, empty: "No audit events match",
          columns: [{ key: "date", label: "Time" }, { key: "actor", label: "Person" },
            { key: "action", label: "Action" }, { key: "document", label: "Document" }, { key: "reason", label: "Reason" }],
          rows: rows.map((row) => ({
            key: row.id, values: { date: row.at },
            cells: {
              date: UI.dateTime(row.at), actor: UI.tableText(UI.actor(row)),
              action: UI.recordButton(this.auditAction(row.action)),
              document: UI.tableText(row.entity_id || "—", "doc-no"), reason: UI.tableText(row.reason || "—"),
            },
          })),
        });
        UI.bindTable(host, { onOpen: (key, opener) => {
          const row = rows.find((entry) => String(entry.id) === key);
          UI.openPreview(host, {
            id: "audit-preview", title: this.auditAction(row.action), number: row.entity_id || "",
            href: this.recordLink(row.entity_id) || "/admin/audit",
            facets: [["Person", this.esc(UI.actor(row))], ["Time", UI.dateTime(row.at)]],
            body: UI.facts([["Record type", this.esc(this.auditAction(row.entity))],
              ["Reason", this.esc(row.reason || "")], ["Rule version", this.esc(row.rule_version || "")]]),
          }, { opener });
        } });
      } catch (error) {
        if (!current()) return;
        host.innerHTML = error.status === 403 ? UI.noAccess({ what: "audit", error }) : UI.errorState({ title: "Audit could not load" });
      }
    };
    UI.bindFilters(form, { panel: host, onChange: (values, { isCurrent }) => load(values, isCurrent) });
    await load(Object.fromEntries(new FormData(form)));
  },

  auditAction(code) {
    return String(code || "").split(".").map((part) =>
      part.replace(/_/g, " ").replace(/^./, (initial) => initial.toUpperCase())).join(" · ") || "—";
  },

  activityStatus(value) {
    const tone = ({ failed: "blocked", rejected: "blocked", waiting: "waiting", proposed: "waiting",
      accepted: "done", finished: "done", done: "done" })[value] || "draft";
    return UI.statusChip(this.agentName(value || "Unknown"), tone);
  },

  activityList(label, rows) {
    const columns = [
      { key: "title", label: "Activity" }, { key: "ref", label: "Reference" },
      { key: "date", label: "Time" }, { key: "status", label: "Status" },
    ];
    return UI.dataTable({ label, columns, open: true, minWidth: 525, empty: `No ${label.toLowerCase()} yet`,
      rows: rows.map((row) => ({
        key: row.id, values: { date: row.at },
        cells: { title: UI.recordButton(row.title), date: this.when(row.at) || "—",
          ref: UI.tableText(row.ref || "—", "doc-no"), status: row.status ? this.activityStatus(row.status) : "—" },
      })),
    });
  },

  async render(container) {
    const canSeeAll = Auth.can("audit.view");
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>AI Activity</h1>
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
    [steps, runs, recs].forEach(({ id, rows, preview }) => {
      if (!rows) return;
      const list = body.querySelector(`#${id}`);
      const table = list?.querySelector(".suite-table-scroll");
      if (!table) return;
      UI.bindTable(table, { onOpen: (key, opener) => {
        const row = rows.find((entry) => String(entry.id) === key);
        const options = preview(row);
        const panel = UI.openPreview(body, {
          id: "activity-preview", title: row.title, number: row.ref || "",
          status: row.status ? this.activityStatus(row.status) : "",
          facets: [["Time", this.when(row.at)]], ...options,
        }, { opener });
        options.load?.(panel.querySelector("[data-activity-detail]"));
      } });
    });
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
    const id = "fullTrailList";
    const items = shown.map((row) => ({
      ...row, title: this.skillLabel(row.skill || row.name), ref: this.agentName(row.agent),
      at: row.created_at, status: row.status,
    }));
    return { id, rows: items, count: items.length, html: `<div id="${id}">${this.activityList("Agent steps", items)}</div>`,
      preview: (row) => ({ body: UI.facts([["Summary", this.esc(this.summary(row))]]) +
        this.evidence(row) + (this.proposalLink(row.result) || this.proposalLink(row.args)) }) };
  },

  async runsHtml() {
    let runs;
    try {
      runs = await API.getJSON("/api/admin/agent-runs?limit=25");
    } catch {
      return { html: `<div id="fullTrailRuns">${UI.errorState({ title: "Runs could not be loaded", text: "Reload the trail; if it still fails, tell your administrator." })}</div>` };
    }
    const id = "fullTrailRuns";
    const rows = (Array.isArray(runs) ? runs : []).slice().sort((a, b) => Number(a.id) - Number(b.id))
      .map((run) => ({ ...run, title: this.agentName(run.agent), ref: `Run ${run.id}`, at: run.started_at }));
    return { id, rows, count: rows.length, html: `<div id="${id}">${this.activityList("Runs", rows)}</div>`,
      preview: (run) => ({ href: "/admin/runs", body: '<div data-activity-detail></div>',
        load: (detail) => this.loadRun(run.id, detail) }) };
  },

  async loadRun(id, body) {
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
    const id = "fullTrailRecommendations";
    const items = (Array.isArray(rows) ? rows : []).slice().sort((a, b) => Number(a.id) - Number(b.id))
      .map((row) => ({ ...row, title: this.recKind(row.kind), ref: row.business_key, at: row.created_at }));
    return { id, rows: items, count: items.length, html: `<div id="${id}">${this.activityList("Recommendations", items)}</div>`,
      preview: (row) => ({
        href: this.recordLink(row.business_key), body: UI.facts([["Summary", this.esc(row.summary || "")]]) +
          this.proposalLink(row) + '<div data-activity-detail></div>',
        load: (detail) => this.loadRecommendation(row.id, detail),
      }) };
  },

  async loadRecommendation(id, body) {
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
