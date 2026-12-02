const ModelCallsView = {
  title: "Model calls",
  path: "/model-calls",
  outcomeLabels: { ok: "Succeeded", error: "Failed", invalid: "Answer rejected", refusal: "Refused" },

  outcome(row) {
    return this.outcomeLabels[row.outcome] || AuditList.words(row.outcome);
  },

  model(row) {
    if (!row.model) return "—";
    const name = ConfigUI.modelName(row.model);
    return row.provider ? `${name} (${AuditList.words(row.provider)})` : name;
  },

  async render(container, { month = "", step = "", outcome = "", search = "", run_id, call = "", embedded = false } = {}) {
    const [year, businessMonth] = businessToday().slice(0, 7).split("-").map(Number);
    const months = [["", "All months"], ...Array.from({ length: 12 }, (_, offset) => {
      const index = year * 12 + businessMonth - 1 - offset;
      const value = `${Math.floor(index / 12)}-${String(index % 12 + 1).padStart(2, "0")}`;
      return [value, UI.month(value)];
    })];
    if (/^\d{4}-(0[1-9]|1[0-2])$/.test(month) && !months.some(([value]) => value === month)) months.push([month, UI.month(month)]);
    const runId = /^\d+$/.test(run_id || "") ? run_id : "";
    const shell = AuditList.mount(container, this.title, `
      ${UI.filterSelect({ label: "Month", name: "month", options: months, value: month })}
      ${UI.filterSelect({ label: "Step", name: "step", options: [["", "All steps"]], value: step })}
      ${UI.filterSelect({ label: "Outcome", name: "outcome", value: outcome, options: [
        ["", "All outcomes"], ["trouble", "Failed or retried"], ...Object.entries(this.outcomeLabels),
      ] })}
      ${AuditList.search("Model or step", "search", search)}`, { embedded });
    if (!shell) return;
    const { form, results } = shell;
    if (call) form.insertAdjacentHTML("beforebegin", '<div class="u-mb-3"><a class="btn btn-sm" href="#/audit-jobs/model-calls">Show all model calls</a></div>');
    if (runId) form.insertAdjacentHTML("beforebegin", `<div class="btn-row"><a class="btn btn-sm" href="#/audit-jobs/agent-runs/${encodeURIComponent(runId)}">Open agent run</a>
      <a class="btn btn-sm" href="#/audit-jobs/model-calls">Show all runs</a></div>`);
    const read = () => Object.fromEntries(new FormData(form));
    const request = (values) => {
      const query = new URLSearchParams({ limit: "500" });
      if (runId) query.set("run_id", runId);
      for (const key of ["month", "step"]) if (values[key]) query.set(key, values[key]);
      return API.getJSON(`${AuditList.base}${this.path}?${query}`);
    };
    const cache = new Map();
    const get = (values) => {
      const key = JSON.stringify([values.month || "", values.step || ""]);
      if (!cache.has(key)) cache.set(key, request(values).catch((error) => { cache.delete(key); throw error; }));
      return cache.get(key);
    };
    let revision = 0;
    const update = async (values, isCurrent = () => results.isConnected) => {
      const turn = ++revision;
      const current = () => turn === revision && isCurrent();
      try {
        const data = await get(values);
        if (current()) this.draw(container, results, data, { ...values, call });
      } catch (error) {
        if (current()) results.innerHTML = AuditList.error(error, this.title);
      }
    };
    try {
      const { calls } = await get({});
      if (!results.isConnected) return;
      AuditList.fill(form.elements.step, AuditList.options(calls, "step", AuditList.words, step, "All steps"), step);
    } catch (error) {
      if (results.isConnected) results.innerHTML = AuditList.error(error, this.title);
      return;
    }
    UI.bindFilters(form, { panel: results, read, onChange: (values, { isCurrent }) => {
      if (!embedded) Router.rememberFilters(AuditList.params(values));
      return update(values, isCurrent);
    } });
    await update(read());
  },

  draw(container, results, data, filters) {
    const search = filters.search?.trim().toLowerCase();
    const filtered = data.calls.filter((row) => {
      const matchesOutcome = !filters.outcome || (filters.outcome === "trouble"
        ? row.outcome !== "ok" || row.attempts > 1 : row.outcome === filters.outcome);
      return (!filters.call || String(row.id) === filters.call) && matchesOutcome && (!search || [this.model(row), AuditList.words(row.step), row.error]
        .some((value) => String(value ?? "").toLowerCase().includes(search)));
    });
    if (filters.call && filtered.length) {
      const [row] = filtered;
      results.innerHTML = UI.card({ title: AuditList.words(row.step), body: this.detail(row) });
      return;
    }
    const shown = filters.call || filters.outcome || search;
    const figure = (value) => value == null ? "—" : UI.wholeRupees.format(value);
    const totals = shown ? [["Calls shown", figure(filtered.length)]] : [
      ["Calls", figure(data.totals.calls)], ["Input tokens", figure(data.totals.tokens_in)],
      ["Output tokens", figure(data.totals.tokens_out)], ["Cost (USD)", AuditList.money(data.totals.cost_usd)],
    ];
    totals.push(["Evidence check passed", "No data yet"], ["Fell back to templates", "No data yet"]);
    const columns = [{ key: "at", label: "Time", width: 148 }, { key: "step", label: "Step and document" },
      { key: "model", label: "Model" }, { key: "tokens", label: "Tokens", width: 90, numeric: true },
      { key: "cost", label: "Cost (USD)", width: 102, numeric: true },
      { key: "ms", label: "Duration", width: 92, numeric: true }, { key: "outcome", label: "Outcome", width: 144 }];
    results.innerHTML = `<div class="u-stack">${UI.kpiRow(totals.map(([label, value]) => ({ label, value })), "Model call totals")}
      ${UI.card({ title: "Model calls", actions: '<button class="btn btn-sm" type="button" data-model-calls-export>Export</button>',
        cls: "control-wrap-table", body: UI.dataTable({ label: this.title, columns, minWidth: 775, open: true, empty: "No model calls", rows: filtered.map((row) => {
        const tokens = row.tokens_in == null || row.tokens_out == null ? null : Number(row.tokens_in) + Number(row.tokens_out);
        return {
          key: row.id, values: { at: row.at, tokens, cost: row.cost_usd, ms: row.ms },
          cells: {
            at: UI.dateTime(row.at), step: UI.recordButton(AuditList.words(row.step), row.entity_id), model: UI.tableText(this.model(row)),
            tokens: figure(tokens), cost: AuditList.money(row.cost_usd),
            ms: row.ms == null ? "—" : figure(row.ms) + " ms",
            outcome: UI.statusChip(this.outcome(row), row.outcome === "ok" ? "done" : "blocked")
              + (row.attempts > 1 ? `<div class="cell-muted">${plural(figure(row.attempts), "attempt")}</div>` : ""),
          },
        };
      }) }) })}</div>`;
    const download = results.querySelector("[data-model-calls-export]");
    download.disabled = !filtered.length;
    download.onclick = () => ConfigUI.exportRows("model-calls",
      ["Time", "Step", "Model", "Document", "Input tokens", "Output tokens", "Cost USD", "Duration ms", "Outcome"],
      filtered.map((row) => [row.at, AuditList.words(row.step), this.model(row), row.entity_id, row.tokens_in,
        row.tokens_out, row.cost_usd, row.ms, this.outcome(row)]));
    UI.bindTable(results, { onOpen: (id, opener) => {
      const row = filtered.find((entry) => String(entry.id) === id);
      if (!row) return;
      const document = TrailPageView.recordLink(row.entity_id);
      const callQuery = new URLSearchParams({ call: row.id, month: filters.month, step: filters.step });
      const href = row.run_id ? "#/audit-jobs/agent-runs/" + encodeURIComponent(row.run_id)
        : document || (!filters.call ? "#/audit-jobs/model-calls?" + callQuery : "");
      UI.openPreview(container, {
        id: "audit-call-detail", title: AuditList.words(row.step),
        status: UI.pill(this.outcome(row), row.outcome === "ok" ? "done" : "blocked"),
        owner: this.model(row), amount: AuditList.money(row.cost_usd), items: this.detail(row),
        activity: [{ title: this.outcome(row), date: row.at }],
        insight: row.error ? UI.insight({ summary: UI.displayText(row.error) }) : "",
        href, openLabel: row.run_id ? "Open agent run" : document ? "Open document" : "Open full page",
      }, { opener });
    } });
  },

  detail(row) {
    return UI.facts([
      ["Outcome", UI.statusChip(this.outcome(row), row.outcome === "ok" ? "done" : "blocked")],
      ["When", UI.dateTime(row.at)], ["Model", escapeHtml(this.model(row))],
      ["Capability", escapeHtml(AuditList.words(row.capability))],
      ["Prompt version", escapeHtml(row.prompt_version || "—")], ["Attempts", escapeHtml(row.attempts ?? "—")],
      ["Input tokens", escapeHtml(row.tokens_in ?? "—")], ["Output tokens", escapeHtml(row.tokens_out ?? "—")],
      ["Cost (USD)", AuditList.money(row.cost_usd)], ["Time", row.ms == null ? "—" : escapeHtml(`${row.ms} ms`)],
      ["Record", AuditList.record(row.entity_id)], ["Error", escapeHtml(UI.displayText(row.error))],
    ]);
  },
};

Router.register("audit-model-calls", ModelCallsView);
