const AIModelsView = {
  base: "/api/setup/ai-models",
  get heading() { return ConfigUI.header("AI models"); },

  async render(root) {
    root.innerHTML = this.heading + UI.loadingState(5, "Loading model settings…");
    try {
      const data = await API.getJSON(this.base);
      if (root.isConnected) this.draw(root, data);
    } catch (error) {
      if (root.isConnected) root.innerHTML = this.heading + (error.status === 403
        ? UI.noAccess({ what: "AI model settings", error })
        : UI.errorState({ title: "AI models could not load", text: "Reload the page to try again." }));
    }
  },

  draw(root, data) {
    const label = (provider) => data.providers.find((row) => row.id === provider)?.label || provider;
    const modelName = (entry) => entry ? `${ConfigUI.modelName(entry.model)} · ${label(entry.provider)}` : "No model set";
    const keyOf = ({ provider, model }) => `${provider}:${model}`;
    const routes = data.tasks.flatMap((task) => [task.route, ...task.step_routes.map((step) => step.route)]);
    const served = new Set(data.tasks.map((task) => task.last_used?.provider));
    const providers = data.providers.map((provider) => {
      const configured = provider.key_set || provider.development_key;
      const key = escapeHtml(provider.id);
      const hint = provider.key_set ? `Key set · ends in …${provider.key_suffix || "—"}`
        : provider.development_key ? "Development key" : "";
      const role = routes.some((route) => route[0]?.provider === provider.id) ? "Main" :
        routes.some((route) => route.slice(1).some((entry) => entry.provider === provider.id)) ? "Fallback" : "";
      return `<section class="control-provider"><div class="page-header-row">
        <h3>${escapeHtml(provider.label)} ${role ? UI.statusChip(role, role === "Main" ? "done" : "draft") : ""}</h3>
        <span data-provider-status="${key}">${UI.statusChip(configured ? "Configured" : served.has(provider.id) ? "Served requests" : "No key",
          configured || served.has(provider.id) ? "info" : "draft")}</span>
        </div>${hint ? `<p class="cell-muted">${escapeHtml(hint)}</p>` : ""}
        <div class="btn-row"><button class="btn btn-sm" type="button" data-provider-edit="${key}">
          ${provider.key_set ? "Replace or remove key" : "Set key"}</button>
          <button class="btn btn-sm" type="button" data-provider-test="${key}"
            ${configured ? "" : "disabled"}>Test connection</button></div>
          <div class="cell-muted" data-provider-checked="${key}">Last tested · Not tested yet</div>
          <span role="status" data-provider-result="${key}"></span></section>`;
    }).join("");
    const known = new Map([
      ...data.providers.map((provider) => ({ provider: provider.id, model: provider.test_model })),
      ...data.tasks.flatMap((task) => [...task.route, ...task.default, ...task.step_routes.flatMap((step) => step.route)]),
    ].filter((entry) => entry.model).map((entry) => [keyOf(entry), entry]));
    const custom = data.tasks.filter((task) => task.custom);
    const taskRows = data.tasks.map((task) => ({
      key: task.id,
      cells: {
        task: escapeHtml(task.label) + (task.step_routes.length ? `<details><summary>Step routes</summary>
          ${task.step_routes.map((step) => `<p><strong>${escapeHtml(step.label)}</strong><br>
            ${step.route.map((entry) => escapeHtml(modelName(entry))).join("<br>")}</p>`).join("")}</details>` : ""),
        primary: `<select data-task-model="${escapeHtml(task.id)}" aria-label="Main model for ${escapeHtml(task.label)}">
          ${task.route.length ? "" : '<option value="" selected disabled>Choose a model</option>'}
          ${[...known].map(([key, entry]) => `<option value="${escapeHtml(key)}"${task.route[0] && keyOf(task.route[0]) === key ? " selected" : ""}>
            ${escapeHtml(modelName(entry))}</option>`).join("")}</select>
          ${task.last_used ? UI.tableText(`Last used · ${modelName(task.last_used)}`, "cell-muted") : ""}`,
        fallbacks: task.route.slice(1).map((entry) => escapeHtml(modelName(entry))).join(" · ") || "—",
        actions: `<button class="btn btn-sm" type="button" popovertarget="model-actions-${escapeHtml(task.id)}"
          aria-label="Actions for ${escapeHtml(task.label)}">Actions</button>
          <div id="model-actions-${escapeHtml(task.id)}" popover class="suite-row-menu">
          <button class="btn btn-sm" type="button" data-task-edit="${task.id}">Change route</button>
          <button class="btn btn-sm" type="button" data-task-reset="${task.id}" ${task.custom ? "" : "disabled"}>
            Reset to default</button></div>`,
      },
    }));
    root.innerHTML = `${this.heading}<div class="control-columns"><div class="u-stack">
      ${UI.card({ title: "Providers", body: `<div class="control-provider-grid" style="grid-template-columns:repeat(auto-fit,minmax(min(100%,15rem),1fr))">${providers}</div>` })}
      ${UI.card({ title: "Model for each task", cls: "control-wrap-table",
        actions: custom.length ? '<button type="button" class="btn btn-sm" data-model-reset-all>Reset all to default</button>' : "",
        body: UI.dataTable({
        label: "Model routes", minWidth: 570, columns: [
          { key: "task", label: "Task" }, { key: "primary", label: "Main model" },
          { key: "fallbacks", label: "Fallback models" }, { key: "actions", label: "Actions", width: 86, sort: false },
        ], rows: taskRows,
      }), foot: '<span class="cell-muted">Models read and draft. Platform rules calculate totals, tax, prices and matches.</span>' })}
      </div><aside class="u-stack" data-ai-usage></aside>
    </div>`;
    root.querySelectorAll(".suite-table-scroll").forEach((table) => UI.bindTable(table));
    this.drawUsage(root, data.usage, label);
    void this.connectionChecks(root);
    const resetAll = root.querySelector("[data-model-reset-all]");
    if (resetAll) resetAll.onclick = () => this.resetAll(root, resetAll, custom);
    for (const provider of data.providers) {
      const edit = root.querySelector(`[data-provider-edit="${provider.id}"]`);
      edit.onclick = () => this.editKey(root, edit, provider);
      const test = root.querySelector(`[data-provider-test="${provider.id}"]`);
      test.onclick = () => this.testKey(root, test, provider, label);
    }
    for (const task of data.tasks) {
      const select = root.querySelector(`[data-task-model="${task.id}"]`);
      select.onchange = async () => {
        const chosen = known.get(select.value);
        if (!chosen) return;
        const controls = [...root.querySelectorAll("[data-task-model]")];
        controls.forEach((control) => { control.disabled = true; });
        const [previous, ...fallbacks] = task.route;
        const route = [chosen, ...fallbacks.map((entry) => keyOf(entry) === select.value ? previous : entry)];
        try {
          const { ok, data: next } = await API.putJSON(`${this.base}/tasks/${encodeURIComponent(task.id)}`, { route });
          if (!ok) throw new Error(typeof next.detail === "string" ? next.detail : "The model route could not be saved.");
          if (!select.isConnected) return;
          this.draw(root, next);
          root.querySelector(`[data-task-model="${task.id}"]`)?.focus();
          UI.toast("Main model saved", "success");
        } catch (error) {
          if (select.isConnected) {
            select.value = previous ? keyOf(previous) : "";
            UI.toast(error.message || "The model route could not be saved.", "error");
          }
        } finally {
          controls.forEach((control) => { control.disabled = false; });
        }
      };
      const edit = root.querySelector(`[data-task-edit="${task.id}"]`);
      edit.onclick = () => {
        const menu = edit.closest("[popover]");
        menu.hidePopover();
        this.editRoute(root, root.querySelector(`[popovertarget="${menu.id}"]`), task, data.providers);
      };
      const reset = root.querySelector(`[data-task-reset="${task.id}"]`);
      reset.onclick = () => this.resetRoute(root, reset, task);
    }
  },

  async connectionChecks(root) {
    const providers = [...root.querySelectorAll("[data-provider-checked]")];
    try {
      const rows = await API.getJSON("/api/setup/model-connection-checks");
      const checks = new Map(rows.map((row) => [row.provider, row]));
      for (const host of providers) {
        const row = checks.get(host.dataset.providerChecked);
        if (host.isConnected && row) host.textContent = `Last tested ${UI.dateTime(row.at)} · ${row.outcome === "ok" ? "Connected" : "Test failed"}`;
      }
    } catch {
      providers.forEach((host) => { if (host.isConnected) host.textContent = "Connection test history unavailable"; });
    }
  },

  drawUsage(root, usage, label) {
    const dollars = (value) => new Intl.NumberFormat("en", { style: "currency", currency: "USD",
      minimumFractionDigits: 2, maximumFractionDigits: 6 }).format(value);
    const monthKey = usage.month?.slice(0, 7);
    const month = UI.month(monthKey);
    const warning = usage.stopped ? "AI is paused for this month. Work continues without AI."
      : usage.warning ? `AI has used at least ${usage.warning_at}% of this month's budget.` : "";
    const budget = usage.budget_usd === null ? "No limit" : dollars(usage.budget_usd);
    const microdollars = (value) => {
      const parts = /^(\d+)(?:\.(\d{1,6}))?$/.exec(String(value));
      return parts ? BigInt(parts[1] + (parts[2] || "").padEnd(6, "0")) : 0n;
    };
    const limit = microdollars(usage.budget_usd);
    const used = microdollars(usage.spent_usd);
    const progress = limit > 0n ?
      `<div><progress aria-label="Monthly AI budget used" max="100" value="${used >= limit ? 100 : Number(used * 10000n / limit) / 100}"></progress>
        <span class="cell-muted"> ${dollars(usage.spent_usd)} of ${budget}</span></div>` : "";
    root.querySelector("[data-ai-usage]").innerHTML = UI.card({ title: "Usage this month", sub: month,
      body: `<div class="u-stack">
        ${UI.statStrip([{ label: "Spent", value: dollars(usage.spent_usd) }])}
        ${progress}<span class="cell-muted">Provider currency · USD</span>
        ${UI.dataTable({ label: "Usage by provider and task", empty: "No model calls this month", minWidth: 0,
          columns: [
            { key: "provider", label: "Provider and task" },
            { key: "calls", label: "Calls", numeric: true }, { key: "spend", label: "Cost (USD)", numeric: true },
          ],
          rows: usage.items.map((row, i) => ({
            key: i, cells: { provider: escapeHtml(label(row.provider)) + `<div class="cell-muted">${escapeHtml(row.task)}</div>`,
              calls: String(row.calls), spend: dollars(row.cost_usd) },
          })),
        })}
        <details><summary>Usage by model</summary><div data-ai-model-cost>${UI.loadingState(2)}</div></details>
      </div>`,
    }) + UI.card({ title: "Monthly budget", actions: '<button class="btn btn-sm" type="button" data-budget-edit>Edit budget</button>',
      body: `<div class="u-stack-sm"><strong class="num">${budget}</strong>
        ${warning ? `<p class="u-m-0" role="status">${escapeHtml(warning)}</p>` : ""}</div>`,
    });
    UI.bindTable(root.querySelector("[data-ai-usage]"));
    void this.modelCosts(root.querySelector("[data-ai-model-cost]"), monthKey || businessToday().slice(0, 7), dollars, label);
    const edit = root.querySelector("[data-budget-edit]");
    edit.onclick = () => ConfigUI.open(root, {
      title: "Monthly AI budget", opener: edit, requireReason: false, success: "Monthly AI budget saved",
      fields: `<label class="field">Budget in USD
        <input name="amount" type="number" min="0" step="0.000001" value="${escapeHtml(usage.budget_usd ?? "")}">
        <span class="hint">Leave blank for no limit. Set to zero to pause AI.</span></label>`,
      submit: ({ amount }) => API.putJSON(`${this.base}/budget`, { amount: amount || null }),
      onSaved: (next) => this.drawUsage(root, next, label),
    });
  },

  async modelCosts(host, month, dollars, label) {
    try {
      const data = await API.getJSON(`/api/setup/ai-cost?${new URLSearchParams({ month })}`);
      if (!host.isConnected) return;
      host.innerHTML = UI.dataTable({ label: "Usage by model", empty: "No data yet", columns: [
        { key: "model", label: "Model" }, { key: "calls", label: "Calls", numeric: true },
        { key: "cost", label: "Cost (USD)", numeric: true },
      ], rows: data.by_model.map((row, key) => ({ key, cells: {
        model: UI.tableText([ConfigUI.modelName(row.model), label(row.provider)].filter(Boolean).join(" · ")),
        calls: UI.tableText(String(row.calls)), cost: UI.tableText(dollars(row.cost_usd)),
      } })) });
      UI.bindTable(host);
    } catch (error) {
      if (host.isConnected) host.innerHTML = UI.errorState({ title: "Model usage unavailable", text: error.detail, compact: true });
    }
  },

  editKey(root, opener, provider) {
    const path = `${this.base}/providers/${provider.id}`;
    const panel = ConfigUI.open(root, {
      title: `${provider.label} API key`, opener, requireReason: false,
      fields: `<label class="field">New API key
        <input name="key" type="password" required minlength="8" maxlength="1024" autocomplete="new-password"
          spellcheck="false" autocapitalize="off">
      </label>
      ${provider.key_set ? '<div><button class="btn btn-sm" type="button" data-remove-key>Remove key</button></div>' : ""}`,
      submit: ({ key }) => API.putJSON(path, { key }),
      success: `${provider.label} API key saved`,
      onSaved: () => this.render(root),
    });
    const remove = panel?.querySelector("[data-remove-key]");
    if (remove) remove.onclick = async () => {
      if (!await UI.confirmAction({
        title: `Remove the saved ${provider.label} API key?`, confirmLabel: "Remove key", danger: true,
      })) return;
      remove.disabled = true;
      try {
        const response = await Auth.fetch(path, { method: "DELETE" });
        if (!response.ok) throw await API.failure(path, response);
        UI.toast(`${provider.label} API key removed`, "success", "#/configuration/ai-models");
        if (panel.isConnected) await this.render(root);
      } catch (error) {
        panel.querySelector("[data-config-error]").textContent = error.detail || "The key could not be removed. Try again.";
      } finally {
        remove.disabled = false;
      }
    };
  },

  editRoute(root, opener, task, providers) {
    const options = (selected, first) => `${first ? "" : '<option value="">None</option>'}${providers.map((provider) =>
      `<option value="${provider.id}" ${selected === provider.id ? "selected" : ""}>${escapeHtml(provider.label)}</option>`,
    ).join("")}`;
    const fields = Array.from({ length: 4 }, (_, i) => {
      const entry = task.route[i] || {};
      return `<fieldset class="u-stack"><legend>${i === 0 ? "First model" : `Fallback ${i}`}</legend>
        <label class="field">Provider<select name="provider${i}">${options(entry.provider, i === 0)}</select></label>
        <label class="field">Model<input name="model${i}" maxlength="120" spellcheck="false"
          ${i === 0 ? "required" : ""} value="${escapeHtml(entry.model || "")}"></label>
      </fieldset>`;
    }).join("");
    const panel = ConfigUI.open(root, {
      title: task.label, opener, fields, requireReason: false, success: "Model route saved",
      submit: (values) => API.putJSON(`${this.base}/tasks/${task.id}`, {
        route: Array.from({ length: 4 }, (_, i) => ({ provider: values[`provider${i}`], model: String(values[`model${i}`] ?? "").trim() }))
          .filter((entry) => entry.provider),
      }),
      onSaved: (data) => this.draw(root, data),
    });
    for (let i = 0; i < 4; i += 1) {
      if (!panel) break;
      const select = panel.querySelector(`[name="provider${i}"]`);
      const input = panel.querySelector(`[name="model${i}"]`);
      input.required = Boolean(select.value);
      input.disabled = !select.value;
      select.onchange = () => {
        const provider = providers.find((row) => row.id === select.value);
        input.value = provider ? task.default.find((entry) => entry.provider === provider.id)?.model || provider.test_model : "";
        input.required = Boolean(provider);
        input.disabled = !provider;
      };
    }
  },

  async resetRoute(root, button, task) {
    const path = `${this.base}/tasks/${task.id}`;
    button.disabled = true;
    try {
      const response = await Auth.fetch(path, { method: "DELETE" });
      if (!response.ok) throw await API.failure(path, response);
      const data = await response.json();
      UI.toast("Default model route restored", "success", "#/configuration/ai-models");
      if (button.isConnected) this.draw(root, data);
    } catch (error) {
      UI.toast(error.detail || "The route could not be reset. Try again.", "error");
    } finally {
      button.disabled = false;
    }
  },

  resetAll(root, button, tasks) {
    ConfigUI.open(root, {
      title: "Reset all model routes", action: "Restore defaults", opener: button, requireReason: false,
      success: "Default model routes restored",
      fields: `<ul>${tasks.map((task) => `<li>${escapeHtml(task.label)}</li>`).join("")}</ul>`,
      submit: async () => {
        let latest;
        let saved = 0;
        for (const task of tasks) {
          const response = await Auth.fetch(`${this.base}/tasks/${encodeURIComponent(task.id)}`, { method: "DELETE" });
          if (!response.ok) return { ok: false, data: {
            detail: `${task.label} could not be reset.${saved ? " Earlier routes were restored." : ""}`,
          } };
          latest = await response.json();
          saved += 1;
        }
        return { ok: true, data: latest };
      },
      onSaved: (data) => this.draw(root, data),
    });
  },

  async testKey(root, button, provider, label) {
    const result = root.querySelector(`[data-provider-result="${provider.id}"]`);
    const status = root.querySelector(`[data-provider-status="${provider.id}"]`);
    button.disabled = true;
    result.textContent = "Connecting…";
    try {
      const answer = await API.postJSON(`${this.base}/providers/${provider.id}/test`);
      result.textContent = answer.data.message || answer.data.detail || "The connection could not be tested.";
      if (answer.ok && typeof answer.data.ok === "boolean") {
        status.innerHTML = answer.data.ok ? UI.statusChip("Connected", "done") : UI.statusChip("Connection failed", "blocked");
      }
      if (result.isConnected) void this.connectionChecks(root);
      if (answer.data.ok && result.isConnected) {
        const data = await API.getJSON(this.base);
        if (result.isConnected) this.drawUsage(root, data.usage, label);
      }
    } catch {
      result.textContent = "The connection could not be tested. Try again.";
    } finally {
      button.disabled = false;
    }
  },
};
