/**
 * Settings: app-local preferences in the main app, plus read-only summaries of the company controls that the React
 * /admin app owns. People, roles, approval rules, policies, tolerances, automation and capability forms are never
 * duplicated here. Every summary figure comes from its setup API; forbidden reads are skipped rather than failing.
 */
const SettingsView = {
  esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  },

  may(permission) {
    return typeof Auth !== "undefined" && typeof Auth.can === "function" && Auth.can(permission);
  },

  async render(container, { workSection } = {}) {
    await Labels.load();
    const admin = this.may("admin.settings");
    const sections = [
      {
        key: "mine",
        label: "My settings",
        html: `<div style="display:grid;gap:var(--space-4);">
          <div id="settingsAdminLinks"></div>
          ${admin
            ? '<section class="card" id="settingsForm"><div class="card-body">' + UI.loadingState(5, "Loading app settings…") + "</div></section>"
            : UI.callout("info", "App settings are read only", "An administrator changes app preferences. Company controls are in the Admin app.")}
        </div>`,
      },
      {
        key: "deputy",
        label: "Deputy while away",
        html: '<section class="card" id="deputyPanel"><div class="card-body">' + UI.loadingState(3, "Loading deputy cover…") + "</div></section>",
      },
      {
        key: "company",
        label: "Company",
        html: `<div id="companyControls">${UI.loadingState(4, "Loading company controls…")}</div>`,
      },
      {
        key: "automation",
        label: "Automation",
        html: `<div id="settingsAutomation">${UI.loadingState(6, "Loading automation controls…")}</div>`,
      },
    ];
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Settings</h1>
        </div>
      </div>
      ${workSection ? sections.find(({ key }) => key === workSection).html : UI.tabs("settingsTabs", sections, "mine")}
    `;
    this.wireTabs();
    this.adminLinks(document.getElementById("settingsAdminLinks"));
    await Promise.allSettled([
      admin && (!workSection || workSection === "mine") ? this.load() : null,
      !workSection || workSection === "company" ? this.loadCompanyControls() : null,
      !workSection || workSection === "automation" ? this.loadAutomationControls() : null,
      !workSection || workSection === "deputy" ? this.loadDeputies() : null,
    ]);
  },

  async roles(container) {
    if (!this.may("admin.users")) {
      container.innerHTML = UI.noAccess({ what: "roles and permissions" });
      return;
    }
    container.innerHTML = `<div class="page-header page-header-row"><h1>Roles &amp; Permissions</h1>
      <a class="btn" href="/admin/setup">Manage roles</a></div>
      <label class="field">Search permissions<input type="search" data-role-search></label>
      <div data-role-matrix class="card">${UI.loadingState(4)}</div>`;
    const host = container.querySelector("[data-role-matrix]");
    const data = await API.getJSON("/api/setup/roles");
    if (!host.isConnected) return;
    const roleName = (code) => WorkViews.labels[code] || code.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
    const permissions = new Map(data.permissions.map((row) => [row.action, row.label]));
    data.roles.forEach((role) => role.permissions.forEach((action) => {
      if (!permissions.has(action)) permissions.set(action, action.replace(/[_.]/g, " "));
    }));
    const permissionWidth = 280;
    const roleWidth = 112;
    host.innerHTML = UI.dataTable({
      label: "Role permissions", minWidth: permissionWidth + roleWidth * data.roles.length,
      columns: [{ key: "permission", label: "Permission", width: permissionWidth },
        ...data.roles.map((role) => ({ key: role.role, label: roleName(role.role), width: roleWidth, sort: false }))],
      rows: [...permissions].map(([action, label]) => ({
        key: action, cells: {
          permission: this.esc(label),
          ...Object.fromEntries(data.roles.map((role) => [role.role, role.permissions.includes(action)
            ? '<i class="ti ti-check" aria-hidden="true"></i><span class="sr-only">Granted</span>' : '<span class="cell-muted" aria-label="Not granted">—</span>'])),
        },
      })),
    });
    const scroll = host.querySelector(".suite-table-scroll");
    scroll.setAttribute("tabindex", "0");
    scroll.setAttribute("role", "region");
    scroll.setAttribute("aria-label", "Role permissions matrix");
    const table = UI.bindTable(scroll);
    UI.bindSearch(container.querySelector("[data-role-search]"), table.search);
  },

  wireTabs() {
    const tabs = document.getElementById("settingsTabs");
    if (!tabs) return;
    const buttons = [...tabs.querySelectorAll('[role="tab"]')];
    const syncTabStop = () => buttons.forEach((button) => { button.tabIndex = button.getAttribute("aria-selected") === "true" ? 0 : -1; });
    syncTabStop();
    tabs.addEventListener("click", (event) => {
      if (event.target.closest('[role="tab"]')) queueMicrotask(syncTabStop);
    });
    tabs.addEventListener("keydown", (event) => {
      const keys = ["ArrowLeft", "ArrowRight", "Home", "End"];
      if (!keys.includes(event.key)) return;
      const at = buttons.indexOf(document.activeElement);
      if (at < 0) return;
      event.preventDefault();
      const next = event.key === "Home" ? 0 : event.key === "End" ? buttons.length - 1 : (at + (event.key === "ArrowRight" ? 1 : -1) + buttons.length) % buttons.length;
      buttons[next].focus();
      buttons[next].click();
    });
  },

  adminLinks(box) {
    if (!box) return;
    const links = [];
    if (this.may("admin.users")) links.push(["Users and roles", "/admin/users"]);
    if (this.may("admin.rules")) links.push(["Approvals and rules", "/admin/setup"], ["Decision approvals", "/admin/approvals"], ["Rule editor", "/admin/rules"]);
    if (this.may("admin.settings")) links.push(["Company setup and policies", "/admin/setup"], ["Automation and AI capabilities", "/admin/automation"]);
    if (this.may("audit.view")) links.push(["Audit trail", "/admin/audit"], ["Agent runs", "/admin/runs"], ["Model calls", "/admin/model-calls"]);
    box.innerHTML = links.length ? UI.card({
      title: "Admin App",
      body: `<div class="btn-row">${links.map(([label, href]) => `<a class="btn" href="${this.esc(href)}" target="_blank" rel="noopener">${this.esc(label)}<i class="ti ti-external-link" aria-hidden="true"></i></a>`).join("")}</div>`,
    }) : "";
  },

  FIELDS: [
    { key: "exception_flag_threshold_pct", label: "Exception flag threshold", suffix: "% above category average", group: "Alerts" },
    { key: "stale_requisition_days", label: "Stale requisition after", suffix: "days pending", group: "Alerts" },
    { key: "contract_expiring_days", label: "Contract expiring warning", suffix: "days before end date", group: "Alerts" },
    { key: "signal_check_interval_minutes", label: "Background check interval", suffix: "minutes", group: "Alerts" },
    { key: "risk_score_medium_cutoff", label: "Risk score: medium starts at", suffix: "points of 100", group: "Supplier risk" },
    { key: "risk_score_high_cutoff", label: "Risk score: high starts at", suffix: "points of 100", group: "Supplier risk" },
    { key: "currency_preset", label: "Currency Format", suffix: "", group: "Display", readOnly: "India (₹)" },
    { key: "launch_in_focus_mode", label: "Launch in Focus mode", suffix: "open Focus mode instead of My work", group: "Display", isBoolean: true },
    { key: "assistant_enabled", label: "Assistant", suffix: "answer questions about requests, quotations, orders and stock", group: "App behaviour", isBoolean: true },
    { key: "replenishment_department", label: "Department for automatic requests", suffix: "its head approves them, for example LOG", group: "App behaviour", isText: true },
    { key: "sourcing_mode", label: "How suppliers are chosen", suffix: "quotation comparison or the best-scored supplier with a price on file", group: "App behaviour", isSelect: true, options: [
      { value: "compare", label: "Compare quotations" }, { value: "best_vendor", label: "Order from the best-scored supplier" },
    ] },
  ],

  async load() {
    const box = document.getElementById("settingsForm");
    if (!box) return;
    let values;
    try { values = await API.getSettings(); }
    catch (error) { box.innerHTML = error && error.status === 403 ? UI.noAccess({ what: "app settings", error }) : UI.errorState({ title: "App settings could not load", text: "Reload the page to try again." }); return; }
    if (!document.body.contains(box)) return;
    const groups = {};
    this.FIELDS.forEach((field) => { (groups[field.group] = groups[field.group] || []).push(field); });
    box.innerHTML = `
      <div class="card-head"><div>
        <h2 class="card-title">App Preferences</h2>
      </div></div>
      <div class="card-body">
        ${Object.entries(groups).map(([group, fields]) => `<section class="settings-group" style="margin-top:var(--space-4);"><h3 class="section-title">${this.esc(group)}</h3><div class="form-grid">${fields.map((field) => this.settingField(field, values[field.key])).join("")}</div></section>`).join("")}
        <div id="settingsError" class="field-error" role="alert" style="margin-top:var(--space-4);"></div>
        <div class="form-actions"><button type="button" class="btn btn-primary" id="saveSettingsBtn"><i class="ti ti-check" aria-hidden="true"></i>Save app settings</button><span id="settingsSavedMsg" role="status" aria-live="polite"></span></div>
      </div>`;
    document.getElementById("saveSettingsBtn").addEventListener("click", () => this.save());
  },

  settingField(field, value) {
    const current = String(value ?? "");
    const helpId = `setting-help-${field.key}`;
    let control;
    if (field.readOnly) {
      return `<div class="field"><span class="label">${this.esc(field.label)}</span><div id="setting-readonly-${field.key}">${this.esc(field.readOnly)}</div></div>`;
    }
    if (field.isBoolean) {
      control = `<select data-key="${field.key}" aria-describedby="${helpId}"><option value="true"${current.toLowerCase() === "true" ? " selected" : ""}>Enabled</option><option value="false"${current.toLowerCase() === "false" ? " selected" : ""}>Disabled</option></select>`;
    } else if (field.isSelect) {
      control = `<select data-key="${field.key}" aria-describedby="${helpId}">${field.options.map((option) => `<option value="${this.esc(option.value)}"${current === option.value ? " selected" : ""}>${this.esc(option.label)}</option>`).join("")}</select>`;
    } else {
      control = `<input data-key="${field.key}" type="${field.isText ? "text" : "number"}" value="${this.esc(current)}" aria-describedby="${helpId}"${field.isText ? "" : ' inputmode="decimal" min="0" step="any"'}>`;
    }
    return `<label>${this.esc(field.label)}${control}<span class="help" id="${helpId}">${this.esc(field.suffix)}</span></label>`;
  },

  async save() {
    const payload = {};
    document.querySelectorAll("#settingsForm [data-key]").forEach((element) => { payload[element.dataset.key] = element.value.trim(); });
    const button = document.getElementById("saveSettingsBtn");
    const saved = document.getElementById("settingsSavedMsg");
    const error = document.getElementById("settingsError");
    if (!button || !saved || !error) return;
    button.disabled = true; button.setAttribute("aria-busy", "true"); saved.textContent = ""; error.textContent = "";
    document.querySelectorAll("#settingsForm [aria-invalid]").forEach((element) => element.removeAttribute("aria-invalid"));
    try {
      const result = await API.updateSettings(payload);
      if (!document.body.contains(button)) return;
      if (result.error) {
        const field = this.FIELDS.filter((item) => result.error.startsWith(item.key)).sort((a, b) => b.key.length - a.key.length)[0];
        error.textContent = field ? `${field.label}${result.error.slice(field.key.length)}` : result.error;
        const input = field && document.querySelector(`#settingsForm [data-key="${field.key}"]`);
        if (input) { input.setAttribute("aria-invalid", "true"); input.focus(); }
        return;
      }
      if (payload.currency_preset && CURRENCY_PRESETS[payload.currency_preset]) {
        const preset = CURRENCY_PRESETS[payload.currency_preset];
        AppConfig.currencyPreset = payload.currency_preset; AppConfig.currencySymbol = preset.symbol; AppConfig.currencyLocale = preset.locale;
      }
      if (payload.launch_in_focus_mode !== undefined) {
        AppConfig.launchInFocusMode = payload.launch_in_focus_mode === "true";
        try { localStorage.setItem("procureos_launch_focus_mode", payload.launch_in_focus_mode); } catch {}
      }
      saved.textContent = "Saved. The new app preferences are in effect.";
      UI.toast("App settings saved.", "success");
    } catch {
      if (document.body.contains(error)) error.textContent = "The server could not be reached. Nothing was saved.";
    }
    finally {
      if (document.body.contains(button)) { button.disabled = false; button.removeAttribute("aria-busy"); }
    }
  },

  mayAny(permissions) {
    return permissions.some((permission) => this.may(permission));
  },

  async loadCompanyControls() {
    const box = document.getElementById("companyControls");
    if (!box) return;
    if (!this.may("admin.settings")) {
      box.innerHTML = UI.card({
        title: "Company Policies",
        body: UI.callout("info", "Administrator only", "Company policies and tolerances are managed in the Admin app."),
      });
      return;
    }
    box.innerHTML = UI.loadingState(6, "Loading company policies…");
    const policies = await Promise.allSettled([API.getJSON("/api/setup/policies")]);
    if (!document.body.contains(box)) return;
    box.innerHTML = this.policiesCard(policies[0]);
    const search = box.querySelector("[data-policy-search]");
    if (!search) return;
    const tables = [...box.querySelectorAll("[data-policy-group]")].map((group) => ({
      group, table: UI.bindTable(group.querySelector(".suite-table-scroll")),
    }));
    UI.bindSearch(search, (query) => tables.forEach(({ group, table }) => {
      table.search(query);
      group.hidden = Boolean(query && !group.querySelector("tbody tr:not([hidden])"));
    }));
    box.querySelectorAll("[data-policy-edit]").forEach((form) => form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = event.submitter;
      button.disabled = true;
      const note = form.querySelector('[role="alert"]');
      note.textContent = "";
      try {
        const { ok, data } = await API.putJSON(`/api/setup/policies/${encodeURIComponent(form.dataset.policyEdit)}`,
          Object.fromEntries(new FormData(form)));
        if (!ok) { note.textContent = typeof data.detail === "string" ? data.detail : "Check the value and reason."; return; }
        UI.toast(data.message || "Policy saved", "success");
        if (box.isConnected) await this.loadCompanyControls();
      } catch {
        note.textContent = "Policy could not be saved.";
      } finally { button.disabled = false; }
    }));
  },

  async loadAutomationControls() {
    const box = document.getElementById("settingsAutomation");
    if (!box) return;
    const settingsAdmin = this.may("admin.settings");
    const reader = settingsAdmin || this.may("audit.view");
    if (!reader) {
      // The four-card shape stays; without a read permission no endpoint is called.
      box.innerHTML = `<div style="display:grid;gap:var(--space-4);">${[
        UI.card({ title: "Automation", body: `` }),
        UI.card({ title: "AI Capabilities", body: `` }),
        UI.card({ title: "AI Cost", body: `` }),
        UI.card({ title: "AI Handover", body: `` }),
      ].join("")}</div>`;
      return;
    }
    box.innerHTML = UI.loadingState(6, "Loading automation and AI summaries…");
    const canSeeExceptions = this.mayAny(["po.create", "grn.create", "grn.unordered_approve", "invoice.match", "invoice.approve", "payment.approve", "request.approve", "audit.view"]);
    const [automation, capabilities, cost, handover, autopilot] = await Promise.allSettled([
      settingsAdmin ? API.getJSON("/api/setup/automation") : Promise.resolve(null),
      reader ? API.getJSON("/api/setup/capabilities") : Promise.resolve(null),
      reader ? API.getJSON("/api/setup/ai-cost") : Promise.resolve(null),
      canSeeExceptions ? API.getJSON("/api/exceptions?kind=ai_handover") : Promise.resolve(null),
      settingsAdmin ? API.getJSON("/api/setup/autopilot") : Promise.resolve(null),
    ]);
    if (!document.body.contains(box)) return;
    box.innerHTML = UI.tabs("automationViews", [
      { key: "decisions", label: "Decisions", html: this.automationCard(automation) + (settingsAdmin ? this.autopilotCard(autopilot, automation.value?.kill_switch) : "") },
      { key: "capabilities", label: "Capabilities", html: this.capabilitiesCard(capabilities) + this.handoverCard(handover) },
      { key: "costs", label: "Costs", html: this.costCard(cost, capabilities.value?.capabilities || []) },
    ], "decisions");
    const table = box.querySelector("[data-automation-table]");
    if (table) UI.bindTable(table);
    const form = box.querySelector("[data-autopilot-policy]");
    form?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = event.submitter;
      const note = form.querySelector('[role="alert"]');
      const date = form.elements.effective_from;
      const effectiveFrom = FinanceDisplay.readDate(date);
      if (!effectiveFrom || !date.checkValidity()) { date.reportValidity(); return; }
      const values = { ...Object.fromEntries(new FormData(form)), effective_from: effectiveFrom };
      values.expected_revision = Number(form.dataset.autopilotPolicy);
      ["daily_cap_count", "undo_minutes", "duplicate_window_days"].forEach((key) => { values[key] = Number(values[key]); });
      ["enabled", "trial_mode"].forEach((key) => { values[key] = values[key] === "true"; });
      button.disabled = true;
      note.textContent = "";
      try {
        const result = await API.putJSON("/api/setup/autopilot", values);
        if (!result.ok) { note.textContent = typeof result.data.detail === "string" ? result.data.detail : "Check policy values."; return; }
        UI.toast("Autopilot policy saved", "success");
        await this.loadAutomationControls();
      } catch { note.textContent = "The Autopilot policy could not be saved."; }
      finally { button.disabled = false; }
    });
  },

  autopilotCard(result, stopped) {
    if (result.status !== "fulfilled") return this.failedCard("Autopilot policy", result);
    const { policy, revision, versions } = result.value || {};
    if (!policy) return "";
    const toggles = [["enabled", "Autopilot"], ["trial_mode", "Trial mode"]];
    const limits = [
      ["autopilot_limit", "Order limit (₹)", "0.01"], ["daily_cap_count", "Daily action limit", "1"],
      ["daily_cap_value", "Daily limit (₹)", "0.01"], ["undo_minutes", "Undo window (minutes)", "1"],
      ["price_check_pct", "Price tolerance (%)", "any"], ["duplicate_window_days", "Duplicate window (days)", "1"],
    ];
    const stages = [["mrp_mode", "MRP"], ["request_mode", "Requisitions"], ["po_mode", "Purchase orders"],
      ["receipt_mode", "Receipts"], ["invoice_mode", "Invoices"]];
    const latest = versions?.[0]?.revision ?? revision;
    const status = !policy.enabled ? ["Off", "muted"]
      : stopped === true ? ["Paused by emergency stop", "blocked"]
      : stopped !== false ? ["Status unavailable", "muted"]
      : policy.trial_mode ? ["Trial", "waiting"] : ["Live", "done"];
    return UI.card({
      title: "Autopilot policy",
      body: UI.facts([
        ["Status", UI.statusChip(...status)],
        ...(stopped ? [["Published policy", policy.enabled ? "Enabled" : "Disabled"]] : []),
        ["Order limit", UI.wholeMoney(policy.autopilot_limit)], ["Effective from", UI.date(policy.effective_from)],
        ["Revision", this.esc(revision)],
      ]) + `<details><summary class="btn">Edit policy</summary>
        <form data-autopilot-policy="${this.esc(latest)}" class="u-stack">
          ${UI.formSection("Autopilot", `<div class="form-grid">
            ${toggles.map(([key, label]) => UI.filterSelect({ label, name: key, value: policy[key],
              options: [["true", "On"], ["false", "Off"]] })).join("")}
            ${limits.map(([key, label, step]) => `<label>${this.esc(label)}<input name="${key}" type="number"
              min="0" step="${step}" value="${this.esc(policy[key])}" required></label>`).join("")}
          </div>`)}
          ${UI.formSection("Processing", `<div class="form-grid">${stages.map(([key, label]) => UI.filterSelect({
            label, name: key, value: policy[key], options: [["local", "ProcureOS"], ["erp", "ERP"], ["off", "Off"]],
          })).join("")}</div>`)}
          ${UI.formSection("Effective date", `<div class="form-grid">${FinanceDisplay.dateField({ label: "Effective from", name: "effective_from", value: businessToday(), min: businessToday() })}
            <label>Reason<input name="reason" required></label></div>`)}
          ${UI.formActions({ primary: '<button class="btn btn-primary" type="submit">Publish policy</button>' })}
          <div class="field-error" role="alert"></div>
        </form></details>`,
    });
  },

  failedCard(title, result) {
    const error = result && result.reason;
    if (error && error.status === 403) return UI.card({ title, body: UI.noAccess({ what: title.toLowerCase(), error }) });
    return UI.card({ title, body: UI.errorState({ title: `${title} could not load`, text: "The other summaries are still available. Reload to try this one again.", compact: true }) });
  },

  /** A stored value or label in words: no decision code such as "(D-03)", no snake_case lists. */
  plain(text) {
    return String(text ?? "").replace(/\s*\((?:D|DF|AT)-\d+(?:\s*R\d+)?\)/g, "")
      .replace(/^(?:D|DF|AT|G)\d+:\s*/, "").replace(/\(Rs\)/gi, "(₹)").trim();
  },

  words(value) {
    const text = String(value ?? "").trim();
    const labels = {
      block: "Block over-budget requests", warn: "Warn on over-budget requests",
      platform: "ProcureOS", erp: "ERP", invoice_ap: "Accounts payable automation",
      ANY: "All categories", RAW: "Raw materials", FGM: "Finished goods", MRO: "Maintenance, repair and operations",
    };
    if (Object.hasOwn(labels, text)) return labels[text];
    return /^[a-z][a-z0-9_]*$/i.test(text) ? Terms.plain(text) : text;
  },

  templateText(value) {
    const names = {
      po_no: "Purchase order number", payment_terms: "Payment terms", delivery_terms: "Delivery terms",
      ack_days: "Acknowledgement window", reference: "RFQ reference", items: "Requested items",
    };
    const pattern = /\{\{\s*([\w]+)\s*\}\}|\{\s*([\w]+)\s*\}/g;
    let html = "";
    let start = 0;
    for (const match of value.matchAll(pattern)) {
      const key = match[1] || match[2];
      html += this.esc(value.slice(start, match.index)) + `<strong>[${this.esc(names[key] || this.words(key))}]</strong>`;
      start = match.index + match[0].length;
    }
    return html + this.esc(value.slice(start));
  },

  numericPolicy(key, value, label = "") {
    if (!/^[+-]?\d+(?:\.\d+)?$/.test(value)) return this.esc(this.words(value));
    if (/_abs$|(?:\brupees?\b|\bRs\b|₹)/i.test(key + " " + label)) return UI.wholeMoney(value);
    return this.esc(formatQty(value)) + (/_pct$|%/.test(key + " " + label) ? "%" : "");
  },

  policiesCard(result) {
    if (!result) return UI.card({ title: "Company Policies", body: UI.callout("info", "Administrator only", "Policy and tolerance values are managed in the Admin app.") });
    if (result.status !== "fulfilled") return this.failedCard("Company policies", result);
    const data = result.value;
    const groups = Map.groupBy(data.settings, (policy) => this.policyGroup(policy.key));
    const settings = [...groups].map(([title, policies]) => `<section data-policy-group>${UI.card({
      title, body: UI.dataTable({
        label: title, minWidth: 725,
        columns: [{ key: "policy", label: "Policy" }, { key: "value", label: "Value", width: 205 },
          { key: "date", label: "Last change", width: 123 }, { key: "actions", label: "", sort: false, width: 78 }],
        rows: policies.map((policy) => ({
          key: policy.key, values: { date: policy.last_change?.at },
          cells: {
            policy: `<span style="white-space:normal;overflow-wrap:normal"${policy.help ? ` title="${this.esc(this.plain(policy.help).replace(/\{+\s*([\w]+)\s*\}+/g, (_, field) => this.words(field)))}"` : ""}>${this.esc(this.plain(policy.label))}</span>`,
            value: this.policyValue(policy) + (policy.set ? "" : ' <span class="cell-muted">Default</span>'),
            date: policy.last_change ? `<span title="${this.esc(policy.last_change.reason)}">${UI.date(policy.last_change.at)}</span>` : "—",
            actions: this.policyEdit(policy),
          },
        })),
      }),
    })}</section>`).join("");
    const tolerance = data.tolerances.map((row) => `<tr><td>${this.esc(row.label)}</td><td>${row.values.length ? row.values.map((value) => `<span class="u-nowrap">${this.esc(value.category_name || this.words(value.category))} · ${this.numericPolicy(row.key, value.value, row.label)}</span>`).join("<br>") : "Not set"}</td></tr>`).join("");
    return UI.card({
      title: "Company Policies",
      sub: `Active version · ${this.esc(data.in_force)}`,
      actions: '<a class="btn btn-sm" href="/admin/setup" target="_blank" rel="noopener">Manage in Admin<i class="ti ti-external-link" aria-hidden="true"></i></a>',
      body: `<div class="u-stack">
        <label class="field">Search settings<input type="search" data-policy-search></label>
        ${settings}
        <div class="section-title">Tolerances in force</div>${tolerance
          ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Tolerance</th><th>Category: value</th></tr></thead><tbody>${tolerance}</tbody></table></div>`
          : UI.emptyState({ title: "No tolerances are set", text: "The Admin app manages the tolerance version and its category values.", compact: true, icon: "ti-scale" })}</div>`,
    });
  },

  policyGroup(key) {
    if (/^(gst|tds|invoice|credit|match|po_receipt)/.test(key)) return "Invoices and tax";
    if (/^(stock|store|receiv|mrp|replenish|auto_store)/.test(key)) return "Planning and receiving";
    if (/^(rfq|supplier|po_|buying|contract|quote)/.test(key)) return "Purchasing and suppliers";
    if (/^(payment|advance|budget|grni|close|msme)/.test(key)) return "Finance";
    if (/mail|otp|notification/.test(key)) return "Notifications and access";
    return "General";
  },

  policyEdit(policy) {
    const value = String(policy.value ?? "");
    const label = this.plain(policy.label);
    const options = policy.kind === "bool" ? [["true", "Enabled"], ["false", "Disabled"]]
      : (policy.choices || []).map((choice) => [choice, this.words(choice)]);
    const field = options.length ? UI.filterSelect({ label, name: "value", value, options })
      : policy.kind === "text" ? `<label>${this.esc(label)}<textarea name="value">${this.esc(value)}</textarea></label>`
      : `<label>${this.esc(label)}<input name="value" value="${this.esc(value)}"
          ${policy.kind === "int" || policy.kind === "decimal" ? 'inputmode="decimal"' : ""}></label>`;
    return `<details><summary class="btn btn-sm" aria-label="Edit ${this.esc(label)}">Edit</summary>
      <form data-policy-edit="${this.esc(policy.key)}" class="u-stack-sm">
        ${field}<label>Reason<input name="reason" required></label>
        <button class="btn btn-sm" type="submit">Save change</button><div role="alert" class="field-error"></div>
      </form></details>`;
  },

  policyValue(policy) {
    const value = String(policy.value ?? "");
    if (policy.kind === "bool") return value === "true" ? "Enabled" : "Disabled";
    if (policy.kind === "text") return value ? `<details><summary>Show wording</summary><p style="white-space:pre-wrap;margin:var(--space-2) 0 0;">${this.templateText(value)}</p></details>` : "Standard default";
    if (/payment_terms/.test(String(policy.key))) return this.esc(Terms.payment(value));
    if (/delivery_terms/.test(String(policy.key))) return this.esc(Terms.delivery(value));
    return value ? this.numericPolicy(policy.key, value, policy.label) : "Empty";
  },

  levelWord(value) {
    return { off: "Off", propose: "Recommend", auto: "Act within limits" }[value] || String(value || "—");
  },

  automationCard(result) {
    if (!result) return UI.card({ title: "Automation", body: UI.callout("info", "Administrator only", "Automation controls are managed in the Admin app.") });
    if (result.status !== "fulfilled") return this.failedCard("Automation", result);
    const data = result.value;
    const decisions = new Map();
    for (const decision of data.decisions) {
      if (!decisions.has(decision.decision_type) || decision.locked) decisions.set(decision.decision_type, decision);
    }
    return UI.card({
      title: "Decisions",
      actions: '<a class="btn btn-sm" href="/admin/automation" target="_blank" rel="noopener">Manage automation</a>',
      body: UI.facts([
        ["Emergency stop", UI.statusChip(data.kill_switch ? "On" : "Off", data.kill_switch ? "blocked" : "done")],
        ["Last change", data.last_kill_switch ? `${UI.date(data.last_kill_switch.at)} · ${this.esc(data.last_kill_switch.reason)}` : ""],
      ]) + `<div data-automation-table>${UI.dataTable({
        label: "Automation decisions", minWidth: 585, empty: "No automation decisions",
        columns: [{ key: "decision", label: "Decision" }, { key: "level", label: "Level", width: 145 },
          { key: "cap", label: "Limit", numeric: true, width: 108 }, { key: "count", label: "Actions in 30 days", numeric: true, width: 152 }],
        rows: [...decisions.values()].map((decision) => ({
          key: decision.decision_type, values: { cap: decision.value_cap, count: decision.record.automatic },
          cells: {
            decision: `<span style="display:flex;align-items:center;gap:var(--space-1);min-inline-size:0">${UI.tableText(decision.label)}${decision.note || decision.help
              ? `<span style="flex:none">${UI.tooltip(this.plain(decision.note || decision.help))}</span>` : ""}</span>`,
            level: decision.locked ? UI.statusChip("Person only", "info") : this.esc(this.levelWord(decision.level)),
            cap: decision.value_cap == null ? "—" : UI.wholeMoney(decision.value_cap),
            count: this.esc(decision.record.automatic ?? 0) + (decision.record.wrong
              ? ` <span class="cell-muted">· ${plural(Number(decision.record.wrong), "wrong action")}</span>` : ""),
          },
        })),
      })}</div>`,
    });
  },

  capabilitiesCard(result) {
    if (result.status !== "fulfilled") return this.failedCard("AI capabilities", result);
    const data = result.value;
    const workLabels = { jobs: "job", workflows: "workflow", runs: "run", recommendations: "recommendation" };
    const rows = data.capabilities.map((capability) => `<tr>
      <td>${UI.tableText(capability.label)}</td>
      <td>${capability.enabled ? UI.pill("On", "done") : UI.pill("Off", "muted")}${capability.waiting ? `<div class="help">Switch-on waiting (change ${this.esc(capability.waiting)})</div>` : ""}</td>
      <td>${capability.decisions.length ? capability.decisions.map((decision) => `${this.esc(decision.label)}: ${this.esc(decision.decision_type === "invoice.read" ? "Person only" : this.levelWord(decision.level))}`).join("<br>") : "—"}</td>
      <td>${Object.entries(capability.open_work || {}).filter(([, count]) => Number(count) > 0).map(([kind, count]) =>
        this.esc(workLabels[kind] ? plural(Number(count), workLabels[kind]) : `${count} ${kind.replace(/_/g, " ")}`)).join("<br>") || "None"}</td>
    </tr>`).join("");
    return UI.card({
      title: "AI Capabilities",
      actions: '<a class="btn btn-sm" href="/admin/automation" target="_blank" rel="noopener">Manage in Admin<i class="ti ti-external-link" aria-hidden="true"></i></a>',
      body: rows
        ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Capability</th><th>State</th><th>Decisions it owns</th><th>Open work</th></tr></thead><tbody>${rows}</tbody></table></div>`
        : UI.emptyState({ title: "No AI capabilities are configured", text: "Capabilities and their switch-on checks are managed in the Admin app.", compact: true, icon: "ti-sparkles" }),
    });
  },

  costCard(result, capabilities = []) {
    if (result.status !== "fulfilled") return this.failedCard("AI cost", result);
    const data = result.value;
    const usd = new Intl.NumberFormat("en-IN", { style: "currency", currency: "USD", maximumFractionDigits: 6 });
    const money = (value) => value != null && value !== "" && Number.isFinite(Number(value)) ? usd.format(Number(value)) : "—";
    const names = new Map(capabilities.map((row) => [row.code, row.label]));
    const rows = data.by_capability.map((row) => `<tr><td>${this.esc(names.get(row.capability) || this.words(row.capability))}</td><td>${this.esc(row.calls)}</td><td>${money(row.cost_usd)}</td></tr>`).join("");
    const models = data.by_model.map((row) => `<tr><td>${this.esc(row.provider)}</td><td>${this.esc(row.model)}</td><td>${this.esc(row.calls)}</td><td>${money(row.cost_usd)}</td></tr>`).join("");
    return UI.card({
      title: "AI Cost",
      sub: `${UI.month(data.month)}`,
      body: `<div class="stat-grid">
        ${UI.kpi({ label: "Spent this month", value: money(data.spent_usd) })}
        ${UI.kpi({ label: "Monthly budget", value: data.cap_usd ? money(data.cap_usd) : "Not set", sub: data.cap_usd ? `Warning at ${this.esc(data.warn_pct)}%` : "No budget cap is set" })}
      </div>${data.unpriced_models.length ? UI.callout("warning", "Some models have no known price", this.esc(data.unpriced_models.join(", "))) : ""}
        <div class="section-title">Spend by capability</div>${rows ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Capability</th><th>Calls</th><th>Cost (USD)</th></tr></thead><tbody>${rows}</tbody></table></div>` : UI.emptyState({ title: "No priced model calls this month", text: "Spend appears after a model call has a known price.", compact: true, icon: "ti-coin" })}
        <div class="section-title">Spend by model</div>${models ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Provider</th><th>Model</th><th>Calls</th><th>Cost (USD)</th></tr></thead><tbody>${models}</tbody></table></div>` : UI.emptyState({ title: "No model calls this month", text: "The server records each priced and unpriced model call here.", compact: true, icon: "ti-coin" })}`,
    });
  },

  handoverCard(result) {
    if (!result) return "";
    if (result.status !== "fulfilled") return this.failedCard("AI handover", result);
    const rows = result.value.rows || [];
    return UI.card({
      title: "AI Handover",
      actions: '<a class="btn btn-sm" href="#/exceptions">Open exceptions</a>',
      body: rows.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Work</th><th>Owner</th><th>Next step</th><th>Age</th><th></th></tr></thead><tbody>${rows.map((row) => `<tr>
        <td><a href="${this.esc(row.link || "#/exceptions")}">${this.esc(row.reason || `${row.kind_title} ${row.ref}`)}</a><div class="help">${this.esc(row.kind_title)} ${this.esc(row.ref)}</div></td>
        <td>${this.esc(row.owner)}${row.mine ? ` ${UI.pill("You", "waiting")}` : ""}</td><td>${this.esc(row.next_step)}</td><td>${plural(Number(row.age_days) || 0, "day")}</td><td><a class="btn btn-sm" href="${this.esc(row.link || "#/exceptions")}">Open</a></td>
      </tr>`).join("")}</tbody></table></div>` : UI.emptyState({ title: "No AI work is waiting for a person", text: "When a capability is switched off, any open work that needs a person appears here and on Exceptions.", compact: true, icon: "ti-user-check" }),
    });
  },

  async loadDeputies() {
    const box = document.getElementById("deputyPanel");
    if (!box) return;
    const head = `<div class="card-head"><div>
      <h2 class="card-title">Deputy While Away</h2>

    </div></div>`;
    if (!this.may("request.approve")) {
      box.innerHTML = `${head}<div class="card-body">${UI.callout("info", "Approver only", "A person who may approve requests can name a deputy for the dates they are away.")}</div>`;
      return;
    }
    let data;
    try { data = await API.getJSON("/api/me/deputies"); }
    catch {
      if (!document.body.contains(box)) return;
      box.innerHTML = `${head}<div class="card-body">${UI.errorState({ title: "Deputy cover could not load", text: "Reload the page to try again. Your current deputies are unchanged.", compact: true })}</div>`;
      return;
    }
    if (!document.body.contains(box)) return;
    const today = businessToday();
    const deputies = data.deputies || [];
    const people = data.people || [];
    box.innerHTML = `${head}<div class="card-body">
      ${deputies.length
        ? `<div style="display:grid;gap:var(--space-2);margin-bottom:var(--space-4);">${deputies.map((deputy) => `<div class="deputy-row" style="display:flex;align-items:center;justify-content:space-between;gap:var(--space-3);flex-wrap:wrap;padding-bottom:var(--space-2);border-bottom:1px solid var(--color-border);">
            <span>${this.esc(deputy.to_name || "Approver")} · ${UI.date(deputy.start_date)} – ${UI.date(deputy.end_date)}</span>
            <button type="button" class="btn btn-sm" data-remove-deputy="${this.esc(deputy.id)}">Remove</button>
          </div>`).join("")}</div>`
        : `<p class="help" style="margin:0 0 var(--space-4);">No deputy assigned.</p>`}
      ${people.length
        ? `<form id="deputyForm" class="form-grid">
            <label>Deputy<select name="deputy" required>${people.map((person) => `<option value="${this.esc(person.code)}">${this.esc(person.name)}</option>`).join("")}</select></label>
            ${UI.filterDateField({ label: "From", name: "start", value: today })}
            ${UI.filterDateField({ label: "To", name: "end", value: today })}
            <div class="form-actions"><button type="submit" class="btn btn-primary" id="saveDeputy">Name deputy</button></div>
            <span id="deputyNote" class="field-error" role="alert" style="grid-column:1/-1;"></span>
          </form>`
        : `${UI.callout("warning", "No other approver available", "Ask an administrator to give another approver access before naming them here.")}
           <form id="deputyForm" class="form-grid">
             <label>Deputy<select name="deputy" disabled><option value="">No approver available</option></select></label>
             <label>From<input name="start" value="${UI.filterDateText(today)}" disabled></label>
             <label>To<input name="end" value="${UI.filterDateText(today)}" disabled></label>
             <div class="form-actions"><button type="submit" class="btn btn-primary" id="saveDeputy" disabled>Name deputy</button></div>
             <span id="deputyNote" class="field-error" role="alert" style="grid-column:1/-1;"></span>
           </form>`}
    </div>`;
    box.querySelectorAll("[data-remove-deputy]").forEach((button) => button.addEventListener("click", async () => {
      button.disabled = true;
      button.setAttribute("aria-busy", "true");
      const response = await Auth.fetch(`/api/me/deputies/${encodeURIComponent(button.dataset.removeDeputy)}`, { method: "DELETE" }).catch(() => null);
      if (!response || !response.ok) {
        const note = box.querySelector("#deputyNote");
        if (note) note.textContent = "The deputy was not removed.";
        button.disabled = false;
        button.removeAttribute("aria-busy");
        return;
      }
      UI.toast("Deputy removed.", "success");
      this.loadDeputies();
    }));
    box.querySelector("#deputyForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const button = form.querySelector("#saveDeputy");
      const note = form.querySelector("#deputyNote");
      if (!button || button.disabled) return;
      const range = UI.readFilterRange(form, { display: true });
      if (!range) { form.reportValidity(); return; }
      button.disabled = true;
      button.setAttribute("aria-busy", "true");
      if (note) note.textContent = "";
      const result = await API.postJSON("/api/me/deputies", { deputy: form.elements.deputy.value, start: range.start, end: range.end }).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
      if (!document.body.contains(form)) return;
      if (!result.ok) {
        if (note) note.textContent = result.data.detail || "The deputy was not named.";
        button.disabled = false;
        button.removeAttribute("aria-busy");
        return;
      }
      UI.toast("Deputy named.", "success");
      this.loadDeputies();
    });
  },
};
