const ConfigurationAutomationView = {
  base: "/api/setup",
  modes: [["erp", "ERP"], ["local", "Here"], ["off", "Off"]],
  switches: [["true", "On"], ["false", "Off"]],
  stages: [
    ["mrp_mode", "Material planning (MRP)"], ["request_mode", "Purchase requisitions"], ["po_mode", "Purchase orders"],
    ["receipt_mode", "Goods receipt"], ["invoice_mode", "Invoices"],
  ],
  limits: [
    ["autopilot_limit", "Largest order before GST (₹)", { step: ".01", help: "Orders above this amount go to a person." }],
    ["daily_cap_count", "Actions per day", { step: "1", max: "2147483647", help: "Automatic actions stop at this daily count." }],
    ["daily_cap_value", "Value per day (₹)", { step: ".01", help: "Maximum total value of orders issued by Autopilot each day." }],
    ["undo_minutes", "Undo window (minutes)", { step: "1", max: "2147483647", help: "A buyer can undo an automatic order before this window ends." }],
    ["price_check_pct", "Price check tolerance (%)", { max: "100", help: "Hold an order when its price exceeds the allowed variance." }],
    ["duplicate_window_days", "Duplicate window (days)", { step: "1", max: "2147483647", help: "Look back this far when checking for duplicate purchases." }],
  ],
  fraction: new Intl.NumberFormat("en-IN", { style: "percent", maximumFractionDigits: 4 }),
  checks: [
    ["permission_tests", "Permission tests"], ["eval", "Evaluation"], ["eval_threshold", "Pass mark"],
    ["eval_result", "Result"], ["tracing", "Tracing verified", true], ["switch_off_tested", "Switch-off tested", true],
  ],

  async render(container) {
    container.innerHTML = ConfigUI.header("Automation") + '<div data-config-automation></div>';
    await this.mount(container.querySelector("[data-config-automation]"), container.querySelector(".page-header"));
  },

  async mount(host, heading) {
    const canEdit = Auth.can("admin.settings");
    const canAudit = Auth.can("audit.view");
    if (!canEdit && !canAudit) {
      host.innerHTML = UI.noAccess({ what: "automation" });
      return;
    }
    host.innerHTML = '<div class="u-stack" data-automation-content></div>';
    const content = host.firstElementChild;
    const refresh = async (focusKey) => {
      const read = (path, allowed = true) => allowed ? API.getJSON(this.base + path) : null;
      const [policy, automation, capabilities, cost, handover, freshness, policyHistory, policies] = await Promise.allSettled([
        read("/autopilot", canEdit), read("/automation", canEdit), read("/capabilities"), read("/ai-cost"),
        SettingsView.mayAny(["po.create", "grn.create", "grn.unordered_approve", "invoice.match",
          "invoice.approve", "payment.approve", "request.approve", "audit.view"]) ? API.getJSON("/api/exceptions?kind=ai_handover") : null,
        canEdit && Auth.can("admin.erp") ? API.getJSON("/api/erp/freshness") : null,
        read("/changes?area=autopilot&key=policy&limit=6", canAudit),
        read("/policies", canEdit),
      ]);
      if (!content.isConnected) return;
      const editors = new Map();
      const addAction = (key, edit, history, label = "Change", css = "", name = edit?.title, state) => {
        editors.set(key, { edit, history });
        const esc = escapeHtml;
        return [edit ? `<button type="button" class="btn btn-sm ${css}" data-automation-change="${esc(key)}"
          aria-label="${esc(state == null ? edit.title : name)}"${state == null ? "" : ` role="switch" aria-checked="${state}"`}>${esc(label)}</button>` : "",
          history ? `<button type="button" class="btn btn-sm" data-automation-history="${esc(key)}" aria-label="History · ${esc(name || key)}">History</button>` : ""].filter(Boolean).join(" ");
      };
      // a table row has the one soft Action button; the history of that row is in its change panel
      const addStep = (key, edit, history, name) => {
        editors.set(key, { edit, history });
        return edit ? UI.nextStep("Change", { data: { automationChange: key }, aria: edit.title })
          : history ? UI.nextStep("View", { data: { automationHistory: key }, aria: `History · ${name || key}` }) : "";
      };
      const capabilityRows = capabilities.value?.capabilities || [];
      const current = policy.value?.policy;
      const latest = policy.value?.versions?.[0]?.revision ?? policy.value?.revision;
      const toggle = current && canEdit ? `<button class="btn btn-sm" type="button" role="switch"
        aria-checked="${current.enabled}" aria-label="Autopilot" data-automation-change="policy-enabled">
        Autopilot <i class="ti ti-toggle-${current.enabled ? "right" : "left"}" aria-hidden="true"></i>
        ${current.enabled ? "On" : "Off"}</button>` : "";
      if (heading) {
        heading.querySelector("[data-automation-toggle]")?.remove();
        heading.insertAdjacentHTML("beforeend", `<div class="page-actions" data-automation-toggle>${toggle}</div>`);
      }
      content.innerHTML = (canEdit
        ? `<div class="control-columns"><div class="u-stack">
          ${heading ? "" : toggle}${this.policyCard(policy, automation.value?.kill_switch, addAction, canAudit)}
          ${this.freshnessCard(freshness, addAction)}
          ${this.mrpGuardCard(policies, addAction, canAudit)}
          ${this.paymentRunCard(policies, addAction, canAudit)}
          ${this.behaviourCard(automation.value, addAction)}</div>
          <aside class="u-stack">${this.stopCard(automation, addAction, canAudit)}
          ${this.policySummary(policy.value, automation.value, addAction, canAudit, policyHistory.value)}</aside></div>`
        : UI.callout("info", "Read only", "An administrator manages Autopilot and decision levels."))
        + `<details class="card"><summary class="card-body">Decision levels, AI capabilities and usage</summary><div class="card-body u-stack">
          ${canEdit ? this.decisionsCard(automation, addStep, canAudit) : ""}
          ${this.capabilitiesCard(capabilities, addStep, canAudit, canEdit)}
          ${SettingsView.costCard(cost, capabilityRows)}
          ${handover.value || handover.reason && handover.reason.status !== 403 ? SettingsView.handoverCard(handover) : ""}
        </div></details>`;
      content.querySelectorAll("[data-automation-table]").forEach((table) => UI.bindTable(table));
      const controls = [...content.querySelectorAll("[data-automation-change], [data-automation-history]"),
        ...(heading?.querySelectorAll("[data-automation-change]") || [])];
      controls.forEach((button) => {
        if (button.dataset.automationChange === "policy-enabled") return;
        button.addEventListener("click", () => {
          const { edit, history } = editors.get(button.dataset.automationChange || button.dataset.automationHistory);
          if (button.dataset.automationChange) this.openEditor(host, button, edit, refresh, history);
          else this.openHistory(host, button, history);
        });
      });
      const inline = content.querySelector("[data-autopilot-policy]");
      const switchButton = (heading || content).querySelector('[data-automation-change="policy-enabled"]');
      if (inline && switchButton) this.wirePolicy(inline, switchButton, this.policyEditor(current, latest), refresh);
      if (focusKey) controls.find((button) => button.dataset.automationChange === focusKey)?.focus({ preventScroll: true });
    };
    content.innerHTML = UI.skeletonRows(8, "Loading automation");
    await refresh();
  },

  mrpGuardCard(result, action, canAudit) {
    if (result.status !== "fulfilled") return SettingsView.failedCard("MRP release", result);
    const rows = (result.value?.settings || []).filter(({ key }) => key === "mrp_auto_release" || key.startsWith("mrp_guard_"));
    return UI.card({ title: "MRP release", body: this.policyRows(rows.map((row) => {
      const toggle = row.kind === "bool";
      const on = row.value === "true";
      const value = toggle ? (on ? "On" : "Off") : row.key === "mrp_guard_buy_limit" ? UI.money(row.value, true) : `${row.value}×`;
      const editor = {
        title: row.label, path: `/policies/${encodeURIComponent(row.key)}`,
        body: toggle ? UI.filterSelect({ label: "Setting", name: "value", options: this.switches, value: String(!on) })
          : this.numberField(row.label, "value", row.value, { max: row.max, step: row.key === "mrp_guard_buy_limit" ? ".01" : "any" }),
        payload: ({ value }) => ({ value }),
        success: "MRP release setting saved",
      };
      return [`<strong>${escapeHtml(row.label)}</strong><div class="cell-muted">${escapeHtml(row.help)}</div>`,
        action(row.key, editor, canAudit ? { area: "policy", key: row.key } : null, value, "", row.label, toggle ? on : null)];
    })) });
  },

  paymentRunCard(result, action, canAudit) {
    const row = result.value?.settings.find(({ key }) => key === "auto_payment_run");
    if (!row) return "";
    const on = row.value === "true";
    const edit = {
      title: row.label, path: "/policies/auto_payment_run",
      body: UI.filterSelect({ label: "Setting", name: "value", options: this.switches, value: String(!on) }),
      payload: ({ value }) => ({ value }), success: "Payment run setting saved",
    };
    return UI.card({ title: "Payment runs", body: this.policyRows([
      [escapeHtml(row.label), action(row.key, edit, canAudit ? { area: "policy", key: row.key } : null,
        on ? "On" : "Off", "", row.label, on)],
    ]) });
  },

  freshnessCard(result, action) {
    if (!result.value) return result.status === "rejected" ? SettingsView.failedCard("Demand freshness", result) : "";
    const demand = new Set(["production_plan", "production_order_line", "mrp_results",
      "erp_purchase_requests", "sales_orders", "demand_plan"]);
    const rows = result.value.filter((row) => demand.has(row.entity)).map((row) =>
      [escapeHtml(row.label), action(`freshness-${row.entity}`, {
        title: `Change freshness for ${row.label}`,
        path: `/api/erp/freshness/${encodeURIComponent(row.entity)}`,
        body: this.numberField("Hours", "hours", row.threshold_hours, { step: "1", help: "Allow this many hours since the last ERP update." }),
        payload: ({ hours }) => ({ hours, expected_revision: row.revision }),
        success: "Demand freshness saved",
      }, null, plural(row.threshold_hours, "hour"))]);
    return rows.length ? UI.card({ title: "Demand freshness", body: this.policyRows(rows) }) : "";
  },

  stopCard(result, action, canAudit) {
    if (result.status !== "fulfilled") return SettingsView.failedCard("Emergency stop", result);
    const { kill_switch: stopped, last_kill_switch: last } = result.value;
    const label = stopped ? "Resume automation" : "Stop automation";
    const history = canAudit ? { area: "automation", key: "kill_switch" } : last ? { fallback: [last] } : null;
    return UI.card({
      title: "Emergency stop",
      actions: action("stop", {
        title: label, submit: label, danger: !stopped, path: "/automation-kill-switch",
        body: UI.callout(stopped ? "info" : "warning", stopped ? "Automation resumes immediately" : "Automatic actions stop at once"),
        payload: () => ({ on: !stopped }), success: stopped ? "Automation resumed" : "Automation stopped",
      }, history, label, stopped ? "" : "btn-danger", "Emergency stop"),
      body: `<div class="u-row">${UI.statusChip(stopped ? "Stopped" : "Ready", stopped ? "blocked" : "done")}
        ${last ? UI.tableText(UI.dateTime(last.at) + " · " + (last.reason || ""), "cell-muted") : ""}</div>`,
    });
  },

  policyCard(result, stopped, action, canAudit) {
    if (result.status !== "fulfilled") return SettingsView.failedCard("Autopilot policy", result);
    const { policy, revision, versions = [] } = result.value;
    const status = !policy.enabled ? ["Off", "draft"] : stopped === true ? ["Paused", "blocked"]
      : stopped !== false ? ["Status unavailable", "draft"]
        : policy.trial_mode ? ["Trial", "waiting"] : ["Live", "done"];
    const versionRows = (changes = []) => {
      const records = new Map(changes.map((row) => [Number(row.new_value?.revision), row]));
      return versions.map((version) => ({
        ...version, ...records.get(Number(version.revision)), at: version.created_at,
        label: `Version ${version.revision} · ${ConfigUI.effectiveDate(version.effective_from)}`,
      }));
    };
    const history = canAudit ? { area: "autopilot", key: "policy", merge: versionRows } : { fallback: versionRows() };
    const latest = versions[0]?.revision ?? revision;
    const editor = this.policyEditor(policy, latest);
    return UI.card({
      title: "Autopilot policy",
      actions: action("policy", null, history, "", "", "Autopilot policy"),
      sub: `Version ${escapeHtml(revision)} · ${ConfigUI.effectiveDate(policy.effective_from, "In force from ")}`,
      body: `<div class="u-stack">
        <div>${UI.statusChip(...status)}</div>
        <form class="u-stack" data-automation-edit data-autopilot-policy="${escapeHtml(latest)}">
          ${editor.body}
          <label class="field">Reason<textarea name="reason" rows="2" required></textarea></label>
          <div class="field-error" role="alert" data-write-error></div>
          ${ConfigUI.saveNote(true)}
          ${UI.formActions({ primary: '<button type="submit" class="btn btn-primary">Publish version</button>' })}
        </form>
        </div>`,
    });
  },

  wirePolicy(form, toggle, edit, refresh) {
    const enabled = form.elements.enabled;
    const reason = form.elements.reason;
    const note = form.querySelector("[data-write-error]");
    const submit = form.querySelector('[type="submit"]');
    const update = () => {
      const on = enabled.value === "true";
      toggle.setAttribute("aria-checked", String(on));
      toggle.innerHTML = `Autopilot <i class="ti ti-toggle-${on ? "right" : "left"}" aria-hidden="true"></i> ${on ? "On" : "Off"}`;
    };
    toggle.onclick = () => {
      enabled.value = enabled.value === "true" ? "false" : "true";
      update();
      reason.focus();
      note.textContent = "Publish a policy version to apply this change.";
    };
    enabled.onchange = update;
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (submit.disabled) return;
      note.textContent = "";
      const values = Object.fromEntries(new FormData(form));
      const payload = edit.payload(values, form);
      if (!payload) return form.elements.effective_from.focus();
      if (!values.reason.trim()) {
        UI.fieldError(reason, "Enter a reason.");
        return reason.focus();
      }
      UI.fieldError(reason);
      submit.disabled = toggle.disabled = true;
      try {
        const { ok, data } = await API.putJSON(this.base + edit.path, { ...payload, reason: values.reason.trim() });
        if (!ok) return this.writeError(form, note, data.detail);
        UI.toast(data.status === "unchanged" ? "No change needed" : edit.success, "success");
        if (form.isConnected) await refresh();
      } catch {
        note.textContent = "The policy could not be published. Try again.";
      } finally { submit.disabled = toggle.disabled = false; }
    };
  },

  behaviourCard(automation, action) {
    if (!automation) return "";
    const entries = [
      ["rfq.send", "Send RFQs to suppliers", "A buyer confirms each RFQ before it goes out."],
      ["po.issue", "Issue purchase orders", "Qualifying orders stay within the policy limits."],
      ["supplier.remind", "Remind suppliers", "Reminders cover confirmations and deliveries."],
      ["rfq.negotiate", "Negotiate with suppliers", "A buyer decides every counter-offer."],
    ];
    return UI.card({ title: "What Autopilot may do", body: this.policyRows(entries.map(([key, label, help]) => {
      const row = automation.decisions.find((decision) => decision.decision_type === key);
      const on = row?.level === "auto";
      const edit = row && !row.locked ? this.decisionEditor({ ...row, level: on ? "propose" : "auto" }) : null;
      return [`<strong>${escapeHtml(label)}</strong><div class="cell-muted">${escapeHtml(help)}</div>`,
        edit ? action(`toggle-${key}`, edit, null, on ? "On" : "Off", on ? "btn-primary" : "", label, on) :
          '<button type="button" class="btn btn-sm" role="switch" aria-checked="false" disabled>Person only</button>'];
    })) });
  },

  policyRows(rows) {
    return `<dl class="u-stack-sm">${rows.map(([label, value]) => `<div
      style="display:grid;grid-template-columns:minmax(0,1fr) minmax(8rem,28%);align-items:center;gap:var(--space-2);padding-block:var(--space-2);border-bottom:1px solid var(--color-border)">
      <dt>${label}</dt><dd class="num" style="margin:0;text-align:end">${value}</dd></div>`).join("")}</dl>`;
  },

  policySummary(result, automation, action, canAudit, history) {
    if (!result) return "";
    const { policy, versions = [] } = result;
    const summary = automation?.kill_switch ? "The emergency stop is holding automatic actions."
      : !policy.enabled ? "Autopilot is off."
        : policy.trial_mode ? "Autopilot is in trial mode. It checks orders without issuing them."
          : `Autopilot can issue qualifying orders up to ${UI.wholeMoney(policy.autopilot_limit)} before GST.`;
    const changes = versions.slice(0, 4).map((row) => ({
      title: `Policy version ${row.revision}`, date: row.created_at, detail: row.reason || ConfigUI.effectiveDate(row.effective_from),
    }));
    const fields = [["enabled", "Autopilot"], ["trial_mode", "Mode"], ...this.limits, ...this.stages];
    const show = (key, value) => {
      if (value == null) return "—";
      if (key === "enabled") return value ? "On" : "Off";
      if (key === "trial_mode") return value ? "Trial" : "Live";
      if (key.endsWith("_mode")) return this.modes.find(([code]) => code === value)?.[1] || value;
      return ["autopilot_limit", "daily_cap_value"].includes(key) ? UI.wholeMoney(value) : formatQty(value);
    };
    const differences = (history || []).flatMap((row) => fields.flatMap(([key, label]) => {
      const before = show(key, row.old_value?.[key]);
      const after = show(key, row.new_value?.[key]);
      return before === after ? [] : [{
        title: `${label} · ${before} → ${after}`, date: row.at,
        detail: [row.by_name, row.reason].filter(Boolean).join(" · "),
      }];
    }));
    return UI.insight({ summary }) + UI.card({ title: "Changes",
      actions: canAudit ? action("recent-policy", null, { area: "autopilot", key: "policy" }, "", "", "Autopilot policy") : "",
      body: (differences.length ? UI.timeline(differences.slice(0, 6)) : "")
        + (changes.length ? `<details><summary>Policy versions</summary>${UI.timeline(changes)}</details>` : UI.recordEmpty("No policy changes recorded.")),
    });
  },

  policyEditor(policy, latest, enabled = policy.enabled) {
    const choose = (label, name, options) => UI.filterSelect({ label, name, options, value: policy[name] });
    return {
      title: "Change Autopilot policy", path: "/autopilot", submit: "Publish version", policyRevision: Number(latest),
      body: `<div class="form-grid">
        ${UI.filterSelect({ label: "Autopilot", name: "enabled", options: this.switches, value: enabled })}
        ${choose("Mode", "trial_mode", [["true", "Trial"], ["false", "Live"]])}</div>
        ${UI.formSection("Limits", `<div class="u-stack-sm">${this.limits.map(([key, label, options]) =>
          this.numberField(label, key, policy[key], options)).join("")}</div>`)}
        ${UI.formSection("Who runs each step", `<div class="form-grid">${this.stages.map(([key, label]) =>
          `<fieldset class="field"><legend>${escapeHtml(label)}</legend><div class="btn-row">
            ${this.modes.map(([value, name]) => `<label class="btn btn-sm">
              <input type="radio" name="${key}" value="${value}"${policy[key] === value ? " checked" : ""} required> ${name}</label>`).join("")}
          </div></fieldset>`).join("")}</div>`)}
        ${FinanceDisplay.dateField({ label: "New version from", name: "effective_from", value: businessToday(), min: businessToday() })}`,
      payload: (values, form) => {
        const date = FinanceDisplay.readDate(form.elements.effective_from);
        if (!date) return null;
        if (values.enabled === "false" && date !== businessToday()) {
          UI.fieldError(form.elements.effective_from, "Choose today to turn Autopilot off.");
          return null;
        }
        return {
          ...values, effective_from: date, expected_revision: Number(latest),
          enabled: values.enabled === "true", trial_mode: values.trial_mode === "true",
          daily_cap_count: Number(values.daily_cap_count), undo_minutes: Number(values.undo_minutes),
          duplicate_window_days: Number(values.duplicate_window_days),
        };
      },
      success: "Autopilot policy published",
    };
  },

  numberField(label, name, value, { max, step = "any", optional = false, help } = {}) {
    const esc = escapeHtml;
    const currency = label.includes("₹");
    const rawValue = String(value ?? "").replace(/\.0+$/, "");
    return `<label style="display:grid;grid-template-columns:minmax(0,1fr) minmax(7rem,38%);align-items:center;gap:var(--space-2)">
      <span>${esc(label)}${currency && value != null ? ` <strong>${UI.wholeMoney(value)}</strong>` : ""}
        ${help ? `<small class="cell-muted" style="display:block">${esc(help)}</small>` : ""}</span>
      <input type="number" name="${esc(name)}" value="${esc(rawValue)}" min="0" style="text-align:end"
      ${max ? `max="${esc(max)}"` : ""} step="${esc(step)}"${optional ? "" : " required"}></label>`;
  },

  level(decision) {
    if (decision.locked || decision.decision_type === "invoice.read") return "Person only";
    if (decision.decision_type === "po.send") return decision.level === "auto" ? "Send after approval" : "Buyer sends";
    return SettingsView.levelWord(decision.level);
  },

  decisionsCard(result, action, canAudit) {
    if (result.status !== "fulfilled") return SettingsView.failedCard("Decision levels", result);
    const decisions = new Map();
    for (const row of result.value.decisions) {
      if (row.decision_type === "invoice.read" && !row.locked) continue;
      if (!decisions.has(row.decision_type) || row.locked) decisions.set(row.decision_type, row);
    }
    const columns = [{ key: "decision", label: "Decision" }, { key: "level", label: "Level", type: "status", width: 150 },
      { key: "cap", label: "Value cap", type: "money", width: 96 },
      { key: "confidence", label: "Min. confidence", numeric: true, width: 112 },
      { key: "errors", label: "Max. error rate", numeric: true, width: 112 },
      { key: "actions30", label: "Last 30 days", width: 112 },
      UI.nextStepColumn()];
    const rows = [...decisions.values()].map((row) => {
      const code = row.decision_type;
      const po = code === "po.send";
      const area = po ? "policy" : "automation";
      const history = canAudit ? { area, key: po ? "po_send_requires_confirmation" : code } : null;
      const rate = (value) => value == null ? "—" : this.fraction.format(value);
      return {
        key: code, values: { cap: row.value_cap, confidence: row.min_confidence, errors: row.max_wrong_rate, actions30: row.record.automatic },
        cells: {
          decision: UI.tableText(row.label) + (row.locked && code === "stock_check.confirm"
            ? '<div class="cell-muted">Locked because a storekeeper confirms every stock check in Phase 1.</div>' : ""),
          level: row.locked ? UI.statusChip("Person only", "info") : escapeHtml(this.level(row)),
          cap: row.value_cap == null ? "—" : UI.listMoney(row.value_cap),
          confidence: rate(row.min_confidence), errors: rate(row.max_wrong_rate),
          actions30: UI.tableText(`${row.record.automatic} automatic${row.record.wrong ? ` · ${row.record.wrong} wrong` : ""}`),
          actions: row.locked ? "" : action(code, this.decisionEditor(row), history, row.label),
        },
      };
    });
    return UI.card({ title: "Decision levels", body: `<div data-automation-table>${UI.dataTable({
      label: "Decision levels", columns, rows, minWidth: 0, worklist: true, empty: "No decision levels",
    })}</div>` });
  },

  decisionEditor(row) {
    const po = row.decision_type === "po.send";
    const options = row.levels.map((level) => [level, this.level({ ...row, level })]);
    return {
      title: `Change ${row.label}`, path: `/automation/${encodeURIComponent(row.decision_type)}`,
      body: UI.filterSelect({ label: "Level", name: "level", options, value: row.level })
        + (po ? "" : `<div class="form-grid">
          ${this.numberField("Value cap (₹)", "value_cap", row.value_cap, { step: ".01", optional: true })}
          ${this.numberField("Minimum confidence (0–1)", "min_confidence", row.min_confidence, { max: "1" })}
          ${this.numberField("Maximum error rate (0–1)", "max_wrong_rate", row.max_wrong_rate, { max: "1" })}
        </div>`),
      payload: (values) => po ? values : { ...values, value_cap: values.value_cap || null },
      success: "Decision level saved",
    };
  },

  capabilitiesCard(result, action, canAudit, canEdit) {
    if (result.status !== "fulfilled") return SettingsView.failedCard("AI capabilities", result);
    const columns = [{ key: "capability", label: "Capability" }, { key: "state", label: "State", type: "status", width: 96 },
      { key: "decisions", label: "Decisions" }, { key: "work", label: "Open work", width: 150 },
      UI.nextStepColumn()];
    const nouns = { jobs: "job", workflows: "workflow", runs: "run", recommendations: "recommendation" };
    const rows = result.value.capabilities.map((row) => {
      const history = canAudit ? { area: "capability", key: row.code } : null;
      return { key: row.code, cells: {
        capability: UI.tableText(row.label), state: row.enabled ? "On" : "Off",
        decisions: UI.tableText(row.decisions.map((decision) => `${decision.label} · ${this.level(decision)}`).join("; ") || "—"),
        work: UI.tableText(Object.entries(nouns).filter(([key]) => row.open_work?.[key] > 0)
          .map(([key, noun]) => plural(row.open_work[key], noun)).join(", ") || "None"),
        actions: action(row.code, canEdit ? this.capabilityEditor(row) : null, history, row.label),
      } };
    });
    return UI.card({ title: "AI capabilities", body: `<div data-automation-table>${UI.dataTable({
      label: "AI capabilities", columns, rows, minWidth: 0, worklist: true, empty: "No AI capabilities",
    })}</div>` });
  },

  capabilityEditor(row) {
    const on = !row.enabled;
    const esc = escapeHtml;
    return {
      title: `Change ${row.label}`, path: `/capabilities/${encodeURIComponent(row.code)}`,
      submit: on ? "Switch on" : "Switch off", danger: !on,
      body: on ? UI.formSection("Readiness checks", `<div class="u-stack-sm">${this.checks.map(([key, label, flag]) =>
        flag ? `<label><input type="checkbox" name="${key}" required> ${esc(label)}</label>`
          : `<label>${esc(label)}<input name="${key}" value="${esc(row.checks?.[key])}" required></label>`).join("")}</div>`)
        : UI.callout("warning", "Open work goes to people"),
      payload: (values) => ({
        on, ...(on ? { checks: Object.fromEntries(this.checks.map(([key, , flag]) =>
          [key, flag ? values[key] === "on" : values[key].trim()])) } : {}),
      }),
      success: on ? "Capability switched on" : "Capability switched off",
    };
  },

  /** The rows of a history: the audited changes of an area and key (merged with the policy versions), else the fallback. */
  async historyRows({ area, key, merge, fallback }) {
    if (!area) return fallback || [];
    try {
      const params = new URLSearchParams({ area, key, limit: "500" });
      const changes = await API.getJSON(`${this.base}/changes?${params}`);
      return merge ? merge(changes) : changes;
    } catch (error) {
      if (!merge) throw error;
      return merge();
    }
  },

  historyTable(rows) {
    return UI.dataTable({
      label: "Change history", minWidth: 0,
      columns: [{ key: "when", label: "When", type: "date", width: 150 }, { key: "person", label: "Changed by", width: 120 }, { key: "reason", label: "Why" }],
      rows: rows.map((row, key) => ({
        key, values: { when: row.at },
        cells: {
          when: escapeHtml(UI.dateTime(row.at)),
          person: UI.tableText(UI.person(String(row.by_user ?? row.created_by ?? "").replace(/^user:/, ""), row.by_name, "User")),
          reason: UI.tableText(row.reason || "—", "", row.label ? `${row.reason || ""} ${row.label}` : ""),
        },
      })),
      empty: "No changes recorded",
    });
  },

  async openHistory(host, opener, history) {
    const title = "Change history";
    const panel = UI.openPreview(host, { id: "automation-history", title, subtitle: escapeHtml(opener.getAttribute("aria-label") || ""),
      groups: [{ label: "", flush: true, html: `<div data-history-body>${UI.skeletonRows(4, title)}</div>` }] }, { opener });
    const body = panel.querySelector("[data-history-body]");
    let rows;
    try {
      rows = await this.historyRows(history);
    } catch (error) {
      if (panel.isConnected) body.innerHTML = error.status === 403
        ? UI.noAccess({ what: title.toLowerCase(), error })
        : UI.errorState({ title: "History could not load", text: error.detail || "Reopen the history to try again." });
      return;
    }
    if (!panel.isConnected) return;
    body.innerHTML = this.historyTable(rows);
    UI.bindTable(body);
  },

  /** The change panel (grouped layout): what is changed in the header, the fields and the reason, the buttons at the bottom. */
  openEditor(host, opener, edit, refresh, history = null) {
    const formId = "automation-form";
    let busy = false;
    let dirty = false;
    const panel = UI.openPreview(host, {
      id: "automation-editor", title: edit.title, subtitle: edit.subtitle || "", form: formId, novalidate: true,
      groups: [{ label: "", html: `<div class="sp-fields"><span data-automation-edit hidden></span>${edit.body}
        <label class="field">Reason<textarea name="reason" rows="2" required></textarea></label>
        <div class="field-error" role="alert" data-write-error></div></div>` },
      ...(history ? [{ label: "Recent changes", flush: true, html: '<div data-recent-changes><p class="sp-note">Loading…</p></div>' }] : [])],
      footer: UI.panelButtons({ form: formId, primary: edit.submit || "Save change", danger: edit.danger,
        note: !edit.submit || edit.policyRevision ? ConfigUI.saveText(Boolean(edit.policyRevision)) : "" }),
    }, {
      opener, onClose: () => !busy && (!dirty || UI.confirmAction({
        title: "Discard this change?", confirmLabel: "Discard", danger: true,
      })),
    });
    const form = panel.querySelector("form");
    if (history) {
      const recent = panel.querySelector("[data-recent-changes]");
      void this.historyRows(history).then((rows) => {
        if (!panel.isConnected) return;
        recent.innerHTML = this.historyTable(rows.slice(0, 5));
        UI.bindTable(recent);
      }).catch(() => { if (panel.isConnected) recent.replaceChildren(); });
    }
    if (edit.focusField) form.elements[edit.focusField]?.focus();
    const note = form.querySelector("[data-write-error]");
    const submit = panel.querySelector("[data-panel-primary]");
    const fields = [...form.elements].filter((field) => field.name && field.willValidate);
    const valid = (field) => {
      const message = field.validity.valueMissing ? "Complete this field."
        : field.name === "reason" && !field.value.trim() ? "Enter a reason." : field.validationMessage;
      if (field.name === "effective_from" && !message) return Boolean(FinanceDisplay.readDate(field));
      UI.fieldError(field, message);
      return !message;
    };
    form.addEventListener("focusout", ({ target }) => { if (fields.includes(target)) valid(target); });
    form.addEventListener("input", ({ target }) => {
      dirty = true;
      if (target.dataset.fieldError) UI.fieldError(target);
      note.textContent = "";
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (busy) return;
      note.textContent = "";
      const invalid = fields.filter((field) => !valid(field));
      if (invalid.length) { invalid[0].focus(); return; }
      const values = Object.fromEntries(new FormData(form));
      const payload = edit.payload(values, form);
      if (!payload) { form.elements.effective_from.focus(); return; }
      busy = true;
      form.setAttribute("aria-busy", "true");
      fields.forEach((field) => { field.disabled = true; });
      submit.disabled = true;
      try {
        const path = edit.path.startsWith("/api/") ? edit.path : this.base + edit.path;
        const { ok, data } = await API.putJSON(path, { ...payload, reason: values.reason.trim() });
        if (!ok) {
          fields.forEach((field) => { field.disabled = false; });
          this.writeError(form, note, data.detail);
          return;
        }
        const versionDate = data.effective_from && data.effective_from > businessToday() ? UI.date(data.effective_from) : "";
        UI.toast(data.status === "unchanged" ? "No change needed"
          : versionDate ? `Autopilot policy published for ${versionDate}` : edit.success, "success", window.location.hash);
        dirty = false;
        busy = false;
        if (panel.isConnected) {
          panel.querySelector("[data-close-panel]").click();
          await refresh(opener.dataset.automationChange);
        }
      } catch {
        note.textContent = "Could not reach the server. Try again.";
      } finally {
        busy = false;
        form.removeAttribute("aria-busy");
        fields.forEach((field) => { field.disabled = false; });
        submit.disabled = false;
      }
    });
  },

  writeError(form, note, detail) {
    const issues = Array.isArray(detail) ? detail : [{ msg: typeof detail === "string" ? detail : detail?.message }];
    const hints = [
      [/effective date/i, "effective_from"], [/reason is needed/i, "reason"], [/cap cannot/i, "value_cap"],
      [/confidence threshold/i, "min_confidence"], [/wrong-decision rate/i, "max_wrong_rate"], [/eval result/i, "eval_result"],
    ];
    const general = [];
    let invalid;
    for (const issue of issues) {
      const message = issue.msg || "The change could not be saved.";
      const name = issue.loc?.at(-1) || hints.find(([pattern]) => pattern.test(message))?.[1];
      const field = name && form.elements.namedItem(name);
      if (field) {
        UI.fieldError(field, message);
        invalid ||= field;
      } else general.push(message);
    }
    note.textContent = general.join(" ");
    invalid?.focus();
  },
};

Router.register("configuration-automation", ConfigurationAutomationView);
