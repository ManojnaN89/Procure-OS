const AgentRunsView = {
  title: "Agent runs",
  path: "/agent-runs",
  statuses: {
    done: ["Finished", "done"], waiting: ["Waiting for a person", "waiting"],
    running: ["Running", "info"], failed: ["Failed", "blocked"],
  },

  status(key) {
    return UI.statusChip(...(this.statuses[key] || [AuditList.words(key), "draft"]));
  },

  async render(container, { id, status = "", capability = "", search = "" } = {}) {
    if (id) return this.fullRecord(container, id);
    const shell = AuditList.mount(container, this.title, `
      ${UI.filterSelect({ label: "Status", name: "status", value: status, options: [
        ["", "All statuses"], ...Object.entries(this.statuses).map(([key, [label]]) => [key, label]),
      ] })}
      ${UI.filterSelect({ label: "Capability", name: "capability", value: capability, options: [["", "All capabilities"]] })}
      ${AuditList.search("Task or agent", "search", search)}`);
    if (!shell) return;
    const { form, results } = shell;
    const query = (values) => {
      const params = new URLSearchParams({ limit: "200" });
      for (const key of ["status", "capability"]) if (values[key]) params.set(key, values[key]);
      return API.getJSON(`${AuditList.base}${this.path}?${params}`);
    };
    let revision = 0;
    let recent;
    try {
      recent = await query({});
    } catch (error) {
      if (results.isConnected) results.innerHTML = AuditList.error(error, this.title);
      return;
    }
    if (!results.isConnected) return;
    AuditList.fill(form.elements.capability,
      AuditList.options(recent, "capability", AuditList.words, capability, "All capabilities"), capability);
    const draw = (rows, search) => {
      const needle = search.trim().toLowerCase();
      this.draw(container, results, needle ? rows.filter((row) => [
        row.input, row.result, AuditList.words(row.agent), AuditList.words(row.capability), AuditList.person(row.started_by),
      ].some((value) => String(value ?? "").toLowerCase().includes(needle))) : rows);
    };
    const update = async (values, isCurrent = () => results.isConnected) => {
      const turn = ++revision;
      const current = () => turn === revision && isCurrent();
      try {
        const rows = values.status || values.capability ? await query(values) : recent;
        if (current()) draw(rows, values.search);
      } catch (error) {
        if (current()) results.innerHTML = AuditList.error(error, this.title);
      }
    };
    UI.bindFilters(form, { panel: results, onChange: (values, { isCurrent }) => {
      Router.rememberFilters(AuditList.params(values));
      return update(values, isCurrent);
    } });
    await update(Object.fromEntries(new FormData(form)));
  },

  draw(container, results, rows) {
    const columns = [{ key: "at", label: "Started", width: 162 }, { key: "agent", label: "Agent", width: 160 },
      { key: "who", label: "Started by", width: 118 }, { key: "task", label: "Task", width: 320 }, // a set width clips a long task to one line
      { key: "status", label: "Status", width: 156 }];
    results.innerHTML = UI.dataTable({ label: this.title, columns, minWidth: 740, open: true, empty: "No agent runs",
      rows: rows.map((row) => ({
        key: row.id, values: { at: row.started_at }, cells: {
          at: UI.dateTime(row.started_at),
          agent: UI.recordButton(AuditList.words(row.agent), row.capability ? AuditList.words(row.capability) : ""),
          who: escapeHtml(AuditList.person(row.started_by, row.started_by_name)),
          task: UI.tableText(UI.displayText(row.input || "—")), status: this.status(row.status),
        },
      })),
    });
    UI.bindTable(results, { onOpen: (id, opener) => this.open(container, opener, id) });
  },

  open(container, opener, id) {
    return AuditList.preview(container, opener, {
      id: "audit-run-detail", title: "Agent run", path: `${this.path}/${encodeURIComponent(id)}`,
      draw: (data) => this.detail(data),
    });
  },

  async fullRecord(container, id) {
    if (!Auth.can("audit.view")) { container.innerHTML = UI.noAccess({ what: "agent runs" }); return; }
    const back = UI.backLink("#/audit-jobs/agent-runs", "Agent runs");
    container.innerHTML = back + UI.loadingState(4, "Loading agent run");
    const turn = Router.turn;
    try {
      const data = await API.getJSON(`${AuditList.base}${this.path}/${encodeURIComponent(id)}`);
      if (turn !== Router.turn) return;
      const options = this.detail(data);
      container.innerHTML = back + UI.objectHeader({ ...options, actions: options.footer }) +
        `<div class="doc-layout"><div class="doc-main">${UI.card({ title: "Run steps", body: options.items })}</div>
          <div class="doc-side">${options.insight}${UI.card({ title: "History", body: UI.historyTable(options.activity) })}</div></div>`;
    } catch (error) {
      if (turn === Router.turn) container.innerHTML = back + AuditList.error(error, "Agent run");
    }
  },

  detail({ run, steps, model_calls: calls = [], recommendations = [] }) {
    const esc = escapeHtml;
    const label = (value) => esc(AuditList.words(value));
    const person = AuditList.person(run.started_by, run.started_by_name);
    const facets = [
      ["Agent", label(run.agent)], ["Capability", label(run.capability)],
      ["Started", UI.dateTime(run.started_at)], ["Finished", run.finished_at ? UI.dateTime(run.finished_at) : ""],
      ["Task", esc(UI.displayText(run.input))], ["Result", esc(UI.displayText(run.result))],
    ];
    const progress = (steps || []).map((step) => `<details><summary>${label(step.name || step.kind)}
      <span class="cell-muted"> · ${label(step.kind)} · ${UI.dateTime(step.at)}</span></summary>
      ${TrailPageView.evidenceList(step.detail)}</details>`).join("");
    const related = calls.length ? `<a class="btn btn-sm" href="#/audit-jobs/model-calls?run_id=${encodeURIComponent(run.id)}">Open model calls</a>` : "";
    const suggestions = recommendations.map((row) => UI.insight({
      summary: UI.displayText(row.summary), recommendation: true, details: UI.facts([["Status", label(row.status)]]),
    })).join("");
    return {
      title: AuditList.words(run.agent), status: this.status(run.status), owner: person,
      nextStep: run.waiting_for ? AuditList.words(run.waiting_for) : "",
      facets, items: progress || UI.recordEmpty("No steps recorded."), insight: suggestions,
      href: `#/audit-jobs/agent-runs/${encodeURIComponent(run.id)}`,
      activity: [{ title: "Run started", date: run.started_at, detail: person }, ...(run.finished_at ? [
        { title: "Run finished", date: run.finished_at },
      ] : [])],
      footer: related,
    };
  },
};

Router.register("audit-agent-runs", AgentRunsView);
