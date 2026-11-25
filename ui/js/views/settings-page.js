/**
 * Configuration page: the frontend half of settings.py. Exposes the
 * thresholds/cutoffs that drive proactive monitoring — deliberately not
 * the underlying risk-score formula itself (see settings.py's docstring
 * for why). Reachable via the gear icon in the top bar, not a sidebar
 * item, since this is app configuration, not a working page.
 */
const SettingsView = {
  async render(container) {
    if (!Auth.can("admin.settings")) {
      container.innerHTML = `<div class="page-header"><h1>Settings</h1></div>
        <div class="empty-next"><strong>Settings are changed by the administrator.</strong><br>Ask them if a limit or a policy needs to change.</div>
        <div class="panel" id="deputyPanel" style="margin-top:16px;display:none;"></div>`;
      await this.loadDeputies();
      return;
    }
    container.innerHTML = `
      <div class="page-header">
        <h1>Settings</h1>
        <p>Limits that raise alerts and score suppliers, and what runs by itself. Approval chains and people are under Admin.</p>
      </div>
      <div class="panel" id="settingsForm"><div class="empty-state">Loading\u2026</div></div>
      <div class="panel" id="deputyPanel" style="margin-top:16px;display:none;"></div>
    `;
    await this.load();
    await this.loadDeputies();
  },

  esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  },

  // An approver who will be away names a deputy for some days; approvals that open meanwhile go to the deputy.
  async loadDeputies() {
    const el = document.getElementById("deputyPanel");
    if (!el || !Auth.can("request.approve")) return;
    let data;
    try {
      data = await API.getJSON("/api/me/deputies");
    } catch {
      return; // not linked to a person in the organisation: nothing to offer
    }
    const today = new Date().toISOString().slice(0, 10);
    const field = "background:var(--surface-sunken);border:1px solid var(--border);border-radius:6px;padding:6px 8px;color:var(--text-primary);font-size:12.5px;";
    el.style.display = "";
    el.innerHTML = `
      <div class="panel-title" style="margin-bottom:6px;">Away? Name a deputy</div>
      <p class="cell-muted" style="font-size:12px;margin:0 0 10px;">Approvals that come up while you are away go to your deputy, who must be an approver.</p>
      ${(data.deputies || []).map((d) => `
        <div style="display:flex;flex-wrap:wrap;justify-content:space-between;gap:8px;padding:6px 0;border-bottom:1px solid var(--border);font-size:12.5px;">
          <span>${this.esc(d.to_name || d.to_user)} · ${this.esc(d.start_date)} to ${this.esc(d.end_date)}</span>
          <span class="btn btn-sm" data-remove="${this.esc(d.id)}">Remove</span>
        </div>`).join("")}
      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:10px;">
        <select id="deputyWho" style="${field}" aria-label="Deputy">
          ${(data.people || []).map((p) => `<option value="${this.esc(p.code)}">${this.esc(p.name)}</option>`).join("")}
        </select>
        <input id="deputyFrom" type="date" value="${today}" style="${field}" aria-label="From" />
        <input id="deputyTo" type="date" value="${today}" style="${field}" aria-label="To" />
        <div class="btn btn-primary btn-sm" id="deputySave">Name deputy</div>
      </div>
      <div id="deputyMsg" class="cell-muted" style="font-size:11.5px;margin-top:6px;"></div>`;
    el.querySelectorAll("[data-remove]").forEach((b) => b.addEventListener("click", async () => {
      await Auth.fetch(`/api/me/deputies/${encodeURIComponent(b.dataset.remove)}`, { method: "DELETE" });
      await this.loadDeputies();
    }));
    document.getElementById("deputySave").addEventListener("click", async () => {
      const res = await API.postJSON("/api/me/deputies", {
        deputy: document.getElementById("deputyWho").value,
        start: document.getElementById("deputyFrom").value,
        end: document.getElementById("deputyTo").value,
      });
      if (!res.ok) {
        document.getElementById("deputyMsg").textContent = res.data.detail || "Couldn't name the deputy.";
        return;
      }
      await this.loadDeputies();
    });
  },

  FIELDS: [
    { key: "exception_flag_threshold_pct", label: "Exception flag threshold", suffix: "% above category average", group: "Flagging" },
    { key: "stale_requisition_days", label: "Stale requisition after", suffix: "days pending", group: "Signals" },
    { key: "contract_expiring_days", label: "Contract expiring warning", suffix: "days before end date", group: "Signals" },
    { key: "signal_check_interval_minutes", label: "Background check interval", suffix: "minutes", group: "Signals" },
    { key: "risk_score_medium_cutoff", label: "Risk score \u2014 medium starts at", suffix: "points (of 100)", group: "Risk scoring" },
    { key: "risk_score_high_cutoff", label: "Risk score \u2014 high starts at", suffix: "points (of 100)", group: "Risk scoring" },
    { key: "currency_preset", label: "Currency", suffix: "symbol and number formatting, bundled together", group: "Display", isSelect: true, options: [
      { value: "INR", label: "India (\u20b9)" },
      { value: "USD", label: "United States ($)" },
      { value: "EUR", label: "Eurozone (\u20ac)" },
      { value: "GBP", label: "United Kingdom (\u00a3)" },
    ] },
    { key: "launch_in_focus_mode", label: "Launch in Focus Mode", suffix: "on app open, instead of the dashboard", group: "Display", isBoolean: true },
    { key: "auto_replenishment", label: "Create purchase requests automatically", suffix: "every morning for stock at its reorder point", group: "Automation", isBoolean: true },
    { key: "replenishment_department", label: "Department for automatic requests", suffix: "its head approves them, e.g. LOG", group: "Automation", isText: true },
    { key: "assistant_enabled", label: "Assistant", suffix: "answers questions about requests, quotations, orders and stock", group: "Automation", isBoolean: true },
    { key: "rfq_supplier_count", label: "Suppliers asked for each quotation", suffix: "at least; a category may ask for more", group: "Automation" },
    { key: "sourcing_mode", label: "How suppliers are chosen", suffix: "compare asks several suppliers; the best supplier mode orders from the top-scored supplier with a price on file", group: "Sourcing", isSelect: true, options: [
      { value: "compare", label: "Compare quotations (default)" },
      { value: "best_vendor", label: "Order from the best-scored supplier" },
    ] },
    { key: "score_weight_price", label: "Supplier score: price", suffix: "weight, out of 100 together with the next two", group: "Sourcing" },
    { key: "score_weight_delivery", label: "Supplier score: delivery", suffix: "weight (on time and quick to acknowledge)", group: "Sourcing" },
    { key: "score_weight_quality", label: "Supplier score: quality", suffix: "weight (share of goods accepted)", group: "Sourcing" },
    { key: "duplicate_window_days", label: "Repeat request window", suffix: "days: the same item for the same place within this is flagged", group: "Requests" },
  ],

  async load() {
    const el = document.getElementById("settingsForm");
    let values;
    try {
      values = await API.getSettings();
    } catch {
      el.innerHTML = `<div class="empty-state">Couldn't load settings.</div>`;
      return;
    }

    const groups = {};
    this.FIELDS.forEach((f) => { (groups[f.group] = groups[f.group] || []).push(f); });

    el.innerHTML = Object.entries(groups).map(([group, fields]) => `
      <div style="margin-bottom:22px;">
        <div class="panel-title" style="margin-bottom:10px;">${group}</div>
        ${fields.map((f) => `
          <div style="display:flex;align-items:center;justify-content:space-between;padding:8px 0;border-bottom:1px solid var(--border);">
            <span style="color:var(--text-secondary);font-size:12.5px;">${f.label}</span>
            <div style="display:flex;align-items:center;gap:8px;">
              ${f.isBoolean ? `
                <select data-key="${f.key}" style="background:var(--surface-sunken);border:1px solid var(--border);
                        border-radius:6px;padding:6px 8px;color:var(--text-primary);font-size:12.5px;">
                  <option value="true" ${String(values[f.key]).toLowerCase() === "true" ? "selected" : ""}>Enabled</option>
                  <option value="false" ${String(values[f.key]).toLowerCase() === "false" ? "selected" : ""}>Disabled</option>
                </select>
              ` : f.isSelect ? `
                <select data-key="${f.key}" style="background:var(--surface-sunken);border:1px solid var(--border);
                        border-radius:6px;padding:6px 8px;color:var(--text-primary);font-size:12.5px;">
                  ${f.options.map((o) => `<option value="${o.value}" ${values[f.key] === o.value ? "selected" : ""}>${o.label}</option>`).join("")}
                </select>
              ` : `
                <input type="${f.isText ? "text" : "number"}" data-key="${f.key}" value="${values[f.key]}"
                       style="width:${f.isText ? 60 : 80}px;background:var(--surface-sunken);border:1px solid var(--border);
                              border-radius:6px;padding:6px 8px;color:var(--text-primary);font-size:12.5px;text-align:right;" />
              `}
              <span style="color:var(--text-muted);font-size:11px;min-width:150px;">${f.suffix}</span>
            </div>
          </div>
        `).join("")}
      </div>
    `).join("") + `
      <div style="display:flex;align-items:center;gap:10px;">
        <div class="btn btn-primary" id="saveSettingsBtn"><i class="ti ti-check"></i>Save changes</div>
        <span id="settingsSavedMsg" style="font-size:11.5px;color:var(--success-text);display:none;">Saved</span>
      </div>
    `;

    const saveBtn = document.getElementById("saveSettingsBtn");
    if (saveBtn) saveBtn.addEventListener("click", () => this.save()); // the page may have been left while this loaded
  },

  async save() {
    const payload = {};
    document.querySelectorAll("#settingsForm input[data-key], #settingsForm select[data-key]").forEach((el) => {
      payload[el.dataset.key] = el.value;
    });
    const btn = document.getElementById("saveSettingsBtn");
    btn.style.opacity = "0.6";
    try {
      const result = await API.updateSettings(payload);
      if (result.error) {
        // the server names the setting by its key; show the label people see on this page instead
        const field = this.FIELDS.filter((f) => result.error.startsWith(f.key)).sort((a, b) => b.key.length - a.key.length)[0];
        alert(field ? `${field.label}${result.error.slice(field.key.length)}` : result.error);
        return;
      }
      if (payload.currency_preset && CURRENCY_PRESETS[payload.currency_preset]) {
        const preset = CURRENCY_PRESETS[payload.currency_preset];
        AppConfig.currencyPreset = payload.currency_preset;
        AppConfig.currencySymbol = preset.symbol;
        AppConfig.currencyLocale = preset.locale;
      }
      if (payload.launch_in_focus_mode !== undefined) {
        AppConfig.launchInFocusMode = payload.launch_in_focus_mode === "true";
        try { localStorage.setItem("procureos_launch_focus_mode", payload.launch_in_focus_mode); } catch {}
      }
      const msg = document.getElementById("settingsSavedMsg");
      msg.style.display = "inline";
      setTimeout(() => { msg.style.display = "none"; }, 2000);
    } catch {
      alert("Couldn't save settings \u2014 is the backend running?");
    } finally {
      btn.style.opacity = "1";
    }
  },
};
