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
          <p>Personal preferences and deputy cover here. Company policies and automation are read-only summaries; their forms live once in the Admin app.</p>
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
      title: "Admin app",
      sub: "These forms live in one place. A new tab opens with your current sign-in.",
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
    { key: "currency_preset", label: "Currency", suffix: "Every amount is shown in rupees with lakh and crore grouping. A supplier's other currency belongs to the document, not to this display.", group: "Display", readOnly: "India (₹)" },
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
        <h2 class="card-title">App preferences</h2>
        <p class="card-sub">These preferences apply to this company. A policy change that needs a second administrator stays in the Admin app.</p>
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
      return `<div class="field"><span class="label">${this.esc(field.label)}</span><div id="setting-readonly-${field.key}" aria-describedby="${helpId}">${this.esc(field.readOnly)}</div><span class="help" id="${helpId}">${this.esc(field.suffix)}</span></div>`;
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
        title: "Company policies",
        body: UI.callout("info", "Administrator only", "Company policies and tolerances are managed in the Admin app."),
      });
      return;
    }
    box.innerHTML = UI.loadingState(6, "Loading company policies…");
    const policies = await Promise.allSettled([API.getJSON("/api/setup/policies")]);
    if (!document.body.contains(box)) return;
    box.innerHTML = this.policiesCard(policies[0]);
  },

  async loadAutomationControls() {
    const box = document.getElementById("settingsAutomation");
    if (!box) return;
    const settingsAdmin = this.may("admin.settings");
    const reader = settingsAdmin || this.may("audit.view");
    if (!reader) {
      // The four-card shape stays; without a read permission no endpoint is called.
      box.innerHTML = `<div style="display:grid;gap:var(--space-4);">${[
        UI.card({ title: "Automation", body: `<p class="help" style="margin:0;">Read only. Holds each decision's level, limits and last-30-day record; an administrator manages it in the Admin app.</p>` }),
        UI.card({ title: "AI capabilities", body: `<p class="help" style="margin:0;">Read only. Holds each capability's on/off state, the decisions it owns and open work; an administrator manages it in the Admin app.</p>` }),
        UI.card({ title: "AI cost", body: `<p class="help" style="margin:0;">Read only. Holds this month's recorded model calls, spend and budget; an administrator manages it in the Admin app.</p>` }),
        UI.card({ title: "AI handover", body: `<p class="help" style="margin:0;">Read only. Holds work a switched-off capability gave to a person; finish it on Exceptions.</p>` }),
      ].join("")}</div>`;
      return;
    }
    box.innerHTML = UI.loadingState(6, "Loading automation and AI summaries…");
    const canSeeExceptions = this.mayAny(["po.create", "grn.create", "grn.unordered_approve", "invoice.match", "invoice.approve", "payment.approve", "request.approve", "audit.view"]);
    const [automation, capabilities, cost, handover] = await Promise.allSettled([
      settingsAdmin ? API.getJSON("/api/setup/automation") : Promise.resolve(null),
      reader ? API.getJSON("/api/setup/capabilities") : Promise.resolve(null),
      reader ? API.getJSON("/api/setup/ai-cost") : Promise.resolve(null),
      canSeeExceptions ? API.getJSON("/api/exceptions?kind=ai_handover") : Promise.resolve(null),
    ]);
    if (!document.body.contains(box)) return;
    box.innerHTML = `<div style="display:grid;gap:var(--space-4);">${[
      this.automationCard(automation), this.capabilitiesCard(capabilities), this.costCard(cost), this.handoverCard(handover),
    ].join("")}</div>`;
  },

  failedCard(title, result) {
    const error = result && result.reason;
    if (error && error.status === 403) return UI.card({ title, body: UI.noAccess({ what: title.toLowerCase(), error }) });
    return UI.card({ title, body: UI.errorState({ title: `${title} could not load`, text: "The other summaries are still available. Reload to try this one again.", compact: true }) });
  },

  /** A stored value or label in words: no decision code such as "(D-03)", no snake_case lists. */
  plain(text) {
    return String(text ?? "").replace(/\s*\((?:D|DF|AT)-\d+(?:\s*R\d+)?\)/g, "").trim();
  },

  words(value) {
    const text = String(value ?? "");
    if (!/^[a-z0-9]+(?:[_,][a-z0-9]+)*$/.test(text) || !/[_,]/.test(text)) return text;
    const spoken = text.split(",").map((part) => part.replace(/_/g, " ")).join(", ");
    return spoken.charAt(0).toUpperCase() + spoken.slice(1);
  },

  policiesCard(result) {
    if (!result) return UI.card({ title: "Company policies", body: UI.callout("info", "Administrator only", "Policy and tolerance values are managed in the Admin app.") });
    if (result.status !== "fulfilled") return this.failedCard("Company policies", result);
    const data = result.value;
    const rows = data.settings.map((policy) => `<tr>
      <td>${this.esc(this.plain(policy.label))}${policy.help ? `<div class="help">${this.esc(this.plain(policy.help))}</div>` : ""}</td>
      <td>${this.policyValue(policy)}<div class="help">${policy.set ? "Explicitly set" : "Default"}</div></td>
      <td>${policy.last_change ? `${this.esc(formatDate(policy.last_change.at))}<div class="help">${this.esc(policy.last_change.reason)}</div>` : "Never changed"}</td>
    </tr>`).join("");
    const tolerance = data.tolerances.map((row) => `<tr><td>${this.esc(row.label)}</td><td>${row.values.length ? row.values.map((value) => `${this.esc(value.category)}: ${this.esc(value.value)}`).join("<br>") : "Not set"}</td></tr>`).join("");
    return UI.card({
      title: "Company policies",
      sub: `Read only here. Invoice tolerance version ${this.esc(data.in_force)} is in force.`,
      actions: '<a class="btn btn-sm" href="/admin/setup" target="_blank" rel="noopener">Manage in Admin<i class="ti ti-external-link" aria-hidden="true"></i></a>',
      body: `<div class="table-wrap"><table class="data-table"><thead><tr><th>Policy</th><th>Value</th><th>Last change</th></tr></thead><tbody>${rows}</tbody></table></div>
        <div class="section-title">Tolerances in force</div>${tolerance
          ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Tolerance</th><th>Category: value</th></tr></thead><tbody>${tolerance}</tbody></table></div>`
          : UI.emptyState({ title: "No tolerances are set", text: "The Admin app manages the tolerance version and its category values.", compact: true, icon: "ti-scale" })}`,
    });
  },

  policyValue(policy) {
    const value = String(policy.value ?? "");
    if (policy.kind === "bool") return value === "true" ? "Enabled" : "Disabled";
    if (policy.kind === "text") return value ? `<details><summary>Show wording</summary><p style="white-space:pre-wrap;margin:var(--space-2) 0 0;">${this.esc(value)}</p></details>` : "Standard default";
    if (/payment_terms/.test(String(policy.key))) return this.esc(Terms.payment(value));
    if (/delivery_terms/.test(String(policy.key))) return this.esc(Terms.delivery(value));
    return this.esc(this.words(value) || "Empty");
  },

  levelWord(value) {
    return { off: "Off", propose: "Recommend", auto: "Act within limits" }[value] || String(value || "—");
  },

  automationCard(result) {
    if (!result) return UI.card({ title: "Automation", body: UI.callout("info", "Administrator only", "Automation controls are managed in the Admin app.") });
    if (result.status !== "fulfilled") return this.failedCard("Automation", result);
    const data = result.value;
    const rows = data.decisions.map((decision) => `<tr>
      <td>${this.esc(decision.label)}<div class="help">${this.esc(decision.locked ? decision.note : decision.help || decision.decision_type)}</div></td>
      <td>${decision.locked ? UI.pill("Person only", "info") : this.esc(this.levelWord(decision.level))}</td>
      <td>${decision.value_cap ? formatCurrency(decision.value_cap) : "—"}${decision.locked || decision.decision_type === "po.send" ? "" : `<div class="help">Confidence ≥ ${this.esc(decision.min_confidence)} · wrong rate ≤ ${this.esc(decision.max_wrong_rate)}</div>`}</td>
      <td>${plural(Number(decision.record.automatic) || 0, "automatic action")}${decision.record.wrong ? `, ${plural(Number(decision.record.wrong), "wrong action")}` : ""}</td>
    </tr>`).join("");
    return UI.card({
      title: "Automation",
      sub: "Read only here. Payment runs, supplier activation and payment-block release always need a person.",
      actions: '<a class="btn btn-sm" href="/admin/automation" target="_blank" rel="noopener">Manage in Admin<i class="ti ti-external-link" aria-hidden="true"></i></a>',
      body: `${data.kill_switch ? UI.callout("danger", "The kill switch is on", "No automatic action runs. People can still do everything by hand.") : UI.callout("success", "The kill switch is off", "Automatic actions still obey each decision's own limits.")}
        ${data.last_kill_switch ? `<p class="help">Last changed ${this.esc(formatDate(data.last_kill_switch.at))}: ${this.esc(data.last_kill_switch.reason)}</p>` : ""}
        ${rows ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Decision</th><th>Level</th><th>Limits</th><th>Last 30 days</th></tr></thead><tbody>${rows}</tbody></table></div>` : UI.emptyState({ title: "No automation decisions are configured", text: "The Admin app lists each decision the platform can recommend or take within limits.", compact: true, icon: "ti-settings" })}`,
    });
  },

  capabilitiesCard(result) {
    if (result.status !== "fulfilled") return this.failedCard("AI capabilities", result);
    const data = result.value;
    const rows = data.capabilities.map((capability) => `<tr>
      <td>${this.esc(capability.label)}<div class="help doc-no">${this.esc(capability.code)}</div></td>
      <td>${capability.enabled ? UI.pill("On", "done") : UI.pill("Off", "muted")}${capability.waiting ? `<div class="help">Switch-on waiting (change ${this.esc(capability.waiting)})</div>` : ""}</td>
      <td>${capability.decisions.length ? capability.decisions.map((decision) => `${this.esc(decision.label)}: ${this.esc(this.levelWord(decision.level))}`).join("<br>") : "—"}</td>
      <td>${Object.entries(capability.open_work || {}).filter(([, count]) => Number(count) > 0).map(([kind, count]) => plural(Number(count), String(kind).replace(/_/g, " "))).join("<br>") || "None"}</td>
    </tr>`).join("");
    return UI.card({
      title: "AI capabilities",
      sub: "Switching on waits for a second administrator. Switching off is immediate and hands open work to people.",
      actions: '<a class="btn btn-sm" href="/admin/automation" target="_blank" rel="noopener">Manage in Admin<i class="ti ti-external-link" aria-hidden="true"></i></a>',
      body: rows
        ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Capability</th><th>State</th><th>Decisions it owns</th><th>Open work</th></tr></thead><tbody>${rows}</tbody></table></div>`
        : UI.emptyState({ title: "No AI capabilities are configured", text: "Capabilities and their switch-on checks are managed in the Admin app.", compact: true, icon: "ti-sparkles" }),
    });
  },

  costCard(result) {
    if (result.status !== "fulfilled") return this.failedCard("AI cost", result);
    const data = result.value;
    const money = (value) => `$${Number(value || 0).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 6 })}`;
    const rows = data.by_capability.map((row) => `<tr><td>${this.esc(row.capability)}</td><td>${this.esc(row.calls)}</td><td>${money(row.cost_usd)}</td></tr>`).join("");
    const models = data.by_model.map((row) => `<tr><td>${this.esc(row.provider)}</td><td>${this.esc(row.model)}</td><td>${this.esc(row.calls)}</td><td>${money(row.cost_usd)}</td></tr>`).join("");
    return UI.card({
      title: "AI cost",
      sub: `${this.esc(data.month)} · server-recorded model calls only`,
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
      title: "AI handover",
      sub: "Work a switched-off capability gave to a person. Finish it on Exceptions, then close the task there.",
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
      <h2 class="card-title">Deputy while away</h2>
      <p class="card-sub">Approvals that come up while you are away go to your deputy, who must also be an approver.</p>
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
            <span>${this.esc(deputy.to_name || deputy.to_user)} · ${this.esc(deputy.start_date)} to ${this.esc(deputy.end_date)}</span>
            <button type="button" class="btn btn-sm" data-remove-deputy="${this.esc(deputy.id)}">Remove</button>
          </div>`).join("")}</div>`
        : `<p class="help" style="margin:0 0 var(--space-4);">No deputy is named yet. Add the dates and person below.</p>`}
      ${people.length
        ? `<form id="deputyForm" class="form-grid">
            <label>Deputy<select name="deputy" required>${people.map((person) => `<option value="${this.esc(person.code)}">${this.esc(person.name)}</option>`).join("")}</select></label>
            <label>From<input name="start" type="date" value="${today}" required></label>
            <label>To<input name="end" type="date" value="${today}" required></label>
            <div class="form-actions"><button type="submit" class="btn btn-primary" id="saveDeputy">Name deputy</button></div>
            <span id="deputyNote" class="field-error" role="alert" style="grid-column:1/-1;"></span>
          </form>`
        : `${UI.callout("warning", "No eligible deputy is available", "Ask an administrator to give another approver access before naming them here.")}
           <form id="deputyForm" class="form-grid">
             <label>Deputy<select name="deputy" disabled><option value="">No eligible deputy</option></select></label>
             <label>From<input name="start" type="date" value="${today}" disabled></label>
             <label>To<input name="end" type="date" value="${today}" disabled></label>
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
      button.disabled = true;
      button.setAttribute("aria-busy", "true");
      if (note) note.textContent = "";
      const result = await API.postJSON("/api/me/deputies", { deputy: form.elements.deputy.value, start: form.elements.start.value, end: form.elements.end.value }).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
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
