/** Company state, readiness checks and cutover loads. */
const SetupView = {
  templates: {
    po: "Purchase orders", po_line: "Purchase order lines", goods_receipt: "Goods receipts",
    gr_line: "Goods receipt lines", service_entry: "Service entries", invoice: "Invoices",
    invoice_line: "Invoice lines", advance: "Advances", supplier_ytd: "Supplier year-to-date",
    control: "Control totals",
  },

  stateLabel(value) {
    return { setup: "Setup", cutover: "Cutover", live: "Live", suspended: "Suspended" }[value] || "—";
  },

  async render(container, params = {}) {
    container.innerHTML = ConfigUI.header("Go-live") + '<div class="u-stack" data-go-live></div>';
    const host = container.querySelector("[data-go-live]");
    const canRead = Auth.can("admin.users", "admin.rules", "admin.settings", "audit.view");
    const canLoad = Auth.can("company.cutover");
    if (!canRead && !canLoad) {
      host.innerHTML = UI.noAccess({ what: "go-live" });
      return;
    }
    let report;
    let loading = false;
    const refresh = async () => {
      if (loading) return;
      loading = true;
      if (!host.innerHTML) host.innerHTML = UI.skeletonRows(6, "Checking readiness");
      const [state, checklist, imports] = await Promise.allSettled([
        API.getJSON("/api/company/state"),
        canRead ? API.getJSON("/api/setup/checklist") : null,
        canLoad ? API.getJSON("/api/company/cutover/imports") : null,
      ]);
      loading = false;
      if (!host.isConnected) return;
      const current = state.value;
      const ready = checklist.value;
      const area = ready?.areas.find((entry) => entry.code === params.area) || null;
      host.innerHTML = (ready?.areas.length ? this.steps(ready, area) : "") +
        `<div class="control-columns"><div class="u-stack">${this.checklistCard(checklist, params.checks, area)}${
          current?.state === "cutover" || imports.value?.length || report
          ? this.cutoverCard(imports, report, current?.state === "cutover" && canLoad) : ""
        }</div><aside>${this.companyCard(state, ready)}</aside></div>`;
      host.querySelectorAll(".suite-table-scroll").forEach((table) => UI.bindTable(table));
      const filters = host.querySelector("[data-readiness-filter]");
      if (filters) UI.bindFilters(filters, { onChange: ({ checks }) => {
        params.checks = checks;
        Router.rememberFilters({ checks: checks || null });
        const list = host.querySelector("[data-readiness-table]");
        list.innerHTML = this.checklistTable(ready, checks, area);
        UI.bindTable(list);
      } });
      const refreshButton = host.querySelector("[data-readiness-refresh]");
      if (refreshButton) refreshButton.onclick = async () => {
        refreshButton.disabled = true;
        try { await refresh(); } finally {
          const next = host.querySelector("[data-readiness-refresh]");
          if (next?.isConnected) next.focus();
        }
      };
      const change = host.querySelector("[data-go-live-change]");
      if (change) change.onclick = () => ConfigUI.open(container, {
        title: "Take company live", opener: change, action: "Go live", success: "Company is live",
        fields: UI.facts([["Company", escapeHtml(current.name)], ["New state", "Live"]]),
        submit: async ({ reason }) => {
          const result = await API.postJSON("/api/company/go-live", { reason });
          if (!result.ok && result.data.blockers?.length) {
            const titles = new Map(ready.areas.flatMap((area) => area.checks.map((check) => [check.code, check.title])));
            result.data.blockers = result.data.blockers.map((code) => titles.get(code) || "Readiness check failed");
          }
          return result;
        },
        onSaved: refresh,
      });
      const openLoad = host.querySelector("[data-cutover-load]");
      if (openLoad) openLoad.onclick = () => this.openLoad(container, openLoad, async (data) => {
        report = data;
        await refresh();
        host.querySelector("[data-cutover-report]")?.focus();
      });
    };
    await refresh();
  },

  readError(result, title) {
    return result.reason?.status === 403 ? UI.noAccess({ what: title.toLowerCase(), error: result.reason })
      : UI.errorState({ title: title + " unavailable", text: result.reason?.detail, compact: true });
  },

  steps(data, selected) {
    const active = data.areas.findIndex((area) => selected ? area === selected : !area.ok);
    return UI.stageStrip({ label: "Company setup", stages: data.areas.map((area, index) => ({
      name: area.title,
      state: index === active ? (area.blocked ? "blocked" : "current") : area.ok ? "done" : "todo",
      current: index === active,
      meta: area.ok ? "Complete" : area.blocked ? "Needs attention" : "Review",
      href: `#/configuration/go-live?area=${encodeURIComponent(area.code)}`,
    })) });
  },

  companyCard(result, readiness) {
    const data = result.value;
    if (!data) return UI.card({ title: "Company state", body: this.readError(result, "Company state") });
    const canGoLive = data.state === "cutover" && Auth.can("admin.settings");
    const tone = { live: "done", suspended: "blocked", cutover: "waiting", setup: "info" }[data.state];
    const history = [...(data.history || [])].reverse().map((row) => ({
      ...row,
      by_name: row.by_name || (row.by?.startsWith("operator:") ? row.by.slice("operator:".length)
        : UI.person(row.by, "", "Former user")),
      subject: row.from ? `${this.stateLabel(row.from)} → ${this.stateLabel(row.to)}` : this.stateLabel(row.to),
    }));
    return UI.card({
      title: "Company state",
      actions: canGoLive && readiness?.ready ? '<button type="button" class="btn btn-primary" data-go-live-change>Go live</button>' : "",
      body: UI.facts([["Company", escapeHtml(data.name)], ["State", UI.pill(this.stateLabel(data.state), tone)],
        ["Since", UI.dateTime(data.since)]])
        + (Auth.can("admin.users", "admin.rules", "admin.settings", "audit.view")
          ? `<details class="u-mt-3"><summary>State history</summary>${ConfigUI.history(history, { subjectLabel: "State change" })}</details>` : ""),
    });
  },

  checklistCard(result, selected = "", area = null) {
    const data = result.value;
    if (!data) return UI.card({ title: "Readiness checklist", body: result.reason ? this.readError(result, "Readiness checklist")
      : '<span class="cell-muted">For administrators and auditors.</span>' });
    const { done, areas, blockers, warnings } = data.counts;
    return UI.card({
      title: area ? escapeHtml(area.title) : "Readiness checklist",
      sub: escapeHtml(data.profile.name),
      actions: (area ? '<a class="btn btn-sm" href="#/configuration/go-live">All steps</a> ' : "") +
        '<button type="button" class="btn btn-sm" data-readiness-refresh>Check again</button>',
      body: `<div class="u-stack">${UI.kpiRow([
        { label: "Completed", value: `${done} / ${areas}` }, { label: "Blockers", value: blockers },
        { label: "Warnings", value: warnings }, { label: "Status", value: data.ready ? "Ready" : "Not ready" },
      ], "Readiness")}
        <form data-readiness-filter class="form-grid">${UI.filterSelect({
          label: "Show", name: "checks", value: selected,
          options: [["", "All checks"], ["blockers", "Blockers"], ["warnings", "Warnings"], ["done", "Completed"]],
        })}</form>
        <div data-readiness-table>${this.checklistTable(data, selected, area)}</div></div>`,
    });
  },

  checklistTable(data, selected, area) {
    const checks = (area ? [area] : data.areas).flatMap((area) => area.checks.map((check) => ({ ...check, area: area.title })));
    const state = (check) => check.ok ? "done" : check.severity === "blocker" ? "blockers" : "warnings";
    return UI.dataTable({
      label: "Readiness checks", empty: "No checks match", minWidth: 590,
      columns: [{ key: "check", label: "Check" }, { key: "area", label: "Area", width: 146 },
        { key: "status", label: "Status", width: 94 }, { key: "detail", label: "Findings", width: 83, sort: false },
        { key: "actions", label: "", width: 70, sort: false }],
      rows: checks.filter((check) => !selected || state(check) === selected).map((check, index) => {
        const link = check.link?.startsWith("#/") && !Router.resolve(check.link).restricted ? check.link : "";
        return {
          key: index, cells: {
            check: UI.tableText(check.title), area: UI.tableText(check.area),
            status: check.ok ? UI.pill("Done", "done")
              : check.severity === "blocker" ? UI.pill("Blocker", "blocked") : UI.pill("Warning", "waiting"),
            detail: check.problems.length ? `<details><summary>${plural(check.problems.length, "finding")}</summary>
              <ul>${check.problems.map((problem) => `<li>${escapeHtml(UI.displayText(problem))}</li>`).join("")}</ul></details>` : "—",
            actions: link && !check.ok ? `<a class="btn btn-sm" aria-label="Fix ${escapeHtml(check.title)}" href="${escapeHtml(link)}">Fix</a>` : "",
          },
        };
      }),
    });
  },

  cutoverCard(result, report, canLoad) {
    const history = result.value || [];
    const log = history.map((row) => ({
      id: row.id, at: row.at, by: row.imported_by, by_name: row.imported_by_name || "Former user",
      subject: row.control_ok ? "Totals match" : "Totals differ", reason: row.reason,
    }));
    return UI.card({
      title: "Cutover loads",
      actions: canLoad ? '<button type="button" class="btn" data-cutover-load>Load documents</button>' : "",
      body: `${report ? this.report(report) : ""}
        ${result.reason ? this.readError(result, "Load history")
          : result.value == null ? '<span class="cell-muted">Load history is available to cutover loaders.</span>'
            : ConfigUI.history(log, { subjectLabel: "Control totals" })}`,
    });
  },

  openLoad(container, opener, onSaved) {
    const panel = ConfigUI.open(container, {
      title: "Cutover documents", opener, action: "Check files", requireReason: false, success: "",
      fields: `<div class="form-grid">
        ${UI.filterSelect({ label: "Template", name: "template", value: "po", options: Object.entries(this.templates) })}
        <div class="form-actions"><button class="btn" type="button" data-cutover-template>Download template</button></div>
        <label class="field">Cutover files<input type="file" name="files" accept=".csv,.xlsx" multiple required></label>
        ${UI.filterSelect({ label: "Mode", name: "mode", value: "check", options: [["check", "Check only"], ["load", "Load files"]] })}
      </div><div data-cutover-reason hidden><label class="field">Reason<textarea name="reason" rows="2" disabled></textarea></label></div>`,
      submit: (values, form) => {
        const input = form.elements.files;
        const files = [...input.files];
        const dryRun = values.mode === "check";
        const reason = values.reason?.trim();
        if (!dryRun && !reason) return { ok: false, data: { detail: [{ loc: ["body", "reason"], msg: "Enter a reason." }] } };
        const upload = new FormData();
        for (const file of files) upload.append("files", file);
        upload.append("dry_run", String(dryRun));
        if (reason) upload.append("reason", reason);
        return API.upload("/api/company/cutover/import", upload, {
          inputs: [input], buttons: [form.querySelector('[type="submit"]')],
          success: () => dryRun ? "checked" : "loaded",
          problem: (data) => data.rejected?.length ? plural(data.rejected.length, "row") + " left out"
            : !data.control_ok ? "Control totals need review" : "",
        });
      },
      onSaved,
    });
    if (!panel) return;
    const form = panel.querySelector("form");
    form.elements.mode.onchange = () => {
      const load = form.elements.mode.value === "load";
      form.querySelector("[data-cutover-reason]").hidden = !load;
      form.elements.reason.disabled = !load;
      form.elements.reason.required = load;
      form.querySelector('[type="submit"]').textContent = load ? "Load files" : "Check files";
    };
    form.querySelector("[data-cutover-template]").onclick = () => this.downloadTemplate(form.elements.template.value);
  },

  async downloadTemplate(kind) {
    try {
      const path = `/api/company/cutover/templates/${encodeURIComponent(kind)}`;
      const response = await Auth.fetch(API.base + path);
      if (!response.ok) throw await API.failure(path, response);
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = kind + ".csv";
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 0);
    } catch (error) {
      UI.toast(error.detail || "Template could not be downloaded.", "error");
    }
  },

  report(data) {
    const control = Object.entries(data.control || {});
    const kinds = [...new Set([...Object.keys(data.loaded || {}), ...Object.keys(data.already || {})])];
    const kindsTable = UI.dataTable({
      label: "Documents", empty: "No documents", columns: [{ key: "kind", label: "Document" },
        { key: "loaded", label: data.dry_run ? "Would load" : "Loaded", numeric: true },
        { key: "already", label: "Loaded before", numeric: true }],
      rows: kinds.map((kind) => ({ key: kind, cells: {
        kind: escapeHtml(this.templates[kind] || "Other documents"),
        loaded: escapeHtml(data.loaded?.[kind] || 0), already: escapeHtml(data.already?.[kind] || 0),
      } })),
    });
    const controlTable = UI.dataTable({
      label: "Control totals", empty: "No control totals supplied", minWidth: 464,
      columns: [{ key: "kind", label: "Document" }, { key: "file", label: "Old system" },
        { key: "loaded", label: "Company" }, { key: "status", label: "Totals" }],
      rows: control.map(([kind, row]) => ({ key: kind, cells: {
        kind: escapeHtml(this.templates[kind] || "Other documents"),
        file: `${escapeHtml(row.file_count)} · ${UI.money(row.file_total, true)}`,
        loaded: `${escapeHtml(row.loaded_count)} · ${UI.money(row.loaded_total, true)}`,
        status: row.ok ? UI.pill("Match", "done") : UI.pill("Differ", "blocked"),
      } })),
    });
    return `<section class="u-stack u-mb-3" data-cutover-report tabindex="-1">
      <h3 class="section-title">${data.dry_run ? "Check results" : "Load results"}</h3>
      ${kindsTable}${controlTable}
      ${data.rejected?.length ? `<details open><summary>${plural(data.rejected.length, "row")} left out</summary><ul>
        ${data.rejected.map((row) => `<li>${escapeHtml(row.file)} · Line ${escapeHtml(row.line)} · ${escapeHtml(row.reason)}</li>`).join("")}
      </ul></details>` : ""}
      ${data.warnings?.length ? `<details><summary>${plural(data.warnings.length, "warning")}</summary><ul>
        ${data.warnings.map((warning) => `<li>${escapeHtml(warning)}</li>`).join("")}
      </ul></details>` : ""}
    </section>`;
  },
};
