const ConfigurationPolicies = {
  areas: {
    Requests: ["combine_window_days", "demand_change_case_days", "duplicate_window_days", "auto_replenishment", "store_check_submit",
      "auto_submit_stock_check_requests", "system_requests_need_approval", "system_request_sources", "max_input_quantity", "max_input_line_value", "max_need_by_days", "whole_number_units"],
    Sourcing: ["identity_check_methods", "prospect_qualification_days", "public_mail_domains", "default_rfq_response_days",
      "rfq_supplier_count", "min_quotes_default", "low_price_flag_pct", "cost_of_money_pct", "score_weight_price", "score_weight_delivery",
      "score_weight_quality", "supplier_activation_role", "bank_verification_methods"],
    Orders: ["po_terms_template", "supplier_ack_due_days", "supplier_date_days", "po_send_requires_confirmation",
      "price_band_pct", "approval_otp_above", "supplier_change_pct", "supplier_price_pct", "supplier_price_buyer_pct"],
    Receiving: ["receiving_buffer_days", "stock_freshness_days", "auto_store_check", "inventory_owner", "receipt_over_pct",
      "count_auto_value"],
    Invoices: ["tds_auto_confirm_zero", "tds_applicable_on_goods", "price_pct", "price_abs", "qty_pct", "tax_line_abs", "small_diff_abs", "max_invoice_age_days", "invoice_release_reason_min"],
    Payments: ["auto_payment_run", "payment_run_day", "payment_run_window_days", "payment_run_otp_above", "payment_run_single_signer",
      "rtgs_from", "msme_max_days", "msme_no_agreement_days"],
    Budget: ["budget_policy", "auto_approve_requires_budget", "budget_warn_pct", "budget_block_pct", "ai_monthly_cost_cap_usd"],
    Notifications: ["ai_cost_warn_pct", "rfq_reminder_after_days", "rfq_max_reminders", "mail_authserv_id", "rfq_email_template",
      "delivery_reminder_before_days", "delivery_overdue_after_days", "delivery_overdue_every_days", "delivery_overdue_max",
      "approval_reminder_hours", "approval_reminder_days", "approval_escalation_days", "supplier_document_warn_days",
      "msme_warn_days", "request_mailbox", "invoice_receipt_mailbox", "late_supply_case_days", "case_due_days"],
  },

  toleranceLabels: {
    price_pct: "Invoice price above order",
    price_abs: "Invoice price above order per line",
    qty_pct: "Invoice quantity above receipt",
    tax_line_abs: "Invoice GST difference per tax head",
    receipt_over_pct: "Receipt quantity above order",
    small_diff_abs: "Small invoice difference",
    supplier_change_pct: "Supplier quantity change",
    supplier_price_pct: "Automatic supplier price rise",
    supplier_price_buyer_pct: "Supplier price rise the buyer can approve",
    supplier_date_days: "Supplier delivery date limit",
  },

  valueLabels: {
    warn: "Warn", block: "Block", platform: "ProcureOS", erp: "ERP",
    pan_and_gstin_online: "Check PAN and GSTIN online", gst_certificate_seen: "Review GST certificate",
    call_back_registered_number: "Call the registered number",
    po_no: "Purchase order number", payment_terms: "Payment terms", delivery_terms: "Delivery terms",
    ack_days: "Acknowledgement window", reference: "Quotation reference", items: "Requested items",
  },

  area(key) {
    return Object.keys(this.areas).find((area) => this.areas[area].includes(key)) || "Requests";
  },

  words(value) {
    return this.valueLabels[value] || Terms.plain(value);
  },

  label(text) {
    return UI.displayText(text).replace(/\s*\((?:D-?\d+|Q\d+|Rs|days|working days|hours|%)\)/gi, "").trim();
  },

  valueText(row, value) {
    if (value == null || value === "") return "Not set";
    const text = String(value);
    const key = row.spec.key;
    if (row.spec.kind === "bool") return text === "true" ? "Yes" : text === "false" ? "No" : "Unknown";
    if (row.spec.kind === "choice") return this.words(text);
    if (row.spec.kind === "list") {
      return text.split(",").map((word) => key === "public_mail_domains" ? word.trim() : this.words(word.trim())).join(", ");
    }
    if (row.spec.kind === "text") {
      return text.replace(/\{\{?\s*(\w+)\s*\}\}?/g, (_, name) => `[${this.words(name)}]`).trim();
    }
    if (key.endsWith("_abs") || key.endsWith("_otp_above") || ["rtgs_from", "count_auto_value"].includes(key)) return UI.money(text);
    if (key.endsWith("_pct")) return text + "%";
    if (key === "ai_monthly_cost_cap_usd") return "US$" + text;
    const unit = key.endsWith("_hours") ? "hour"
      : /working days/i.test(row.spec.label + " " + (row.spec.help || "")) ? "working day"
      : key.endsWith("_days") ? "day" : "";
    return unit ? `${text} ${unit}${/^1(?:\.0+)?$/.test(text) ? "" : "s"}` : text;
  },

  category(data, code) {
    if (code === "ANY") return "All categories";
    return data.category_names?.[code] || "Former category";
  },

  entries(data) {
    return [
      ...data.settings.map((spec) => ({
        id: `policy/${spec.key}`, spec, label: this.label(spec.label), area: this.area(spec.key), value: spec.value,
      })),
      ...data.tolerances.flatMap((spec) => {
        const values = spec.values.some((entry) => entry.category === "ANY") ? spec.values
          : [{ category: "ANY", value: spec.default ?? null }, ...spec.values];
        return values.map(({ category, value }) => ({
          id: `tolerance/${spec.key}/${category}`, spec, label: this.toleranceLabels[spec.key] || this.label(spec.label),
          area: this.area(spec.key),
          category, scope: this.category(data, category), value, formerCategory: !data.categories.includes(category),
        }));
      }),
    ];
  },

  groups(entries, area, query) {
    const keyword = query.trim().toLowerCase();
    const groups = Object.keys(this.areas).filter((name) => !area || name === area).map((name) => {
      const rows = entries.filter((row) => row.area === name &&
        [name, row.label, row.scope, row.spec.help, this.valueText(row, row.value), row.category ? "tolerance" : "policy"]
          .some((word) => word?.toLowerCase().includes(keyword)));
      if (!rows.length) return "";
      return UI.card({
        title: name,
        body: UI.dataTable({
          label: `${name} policies`, columns: [
            { key: "setting", label: "Setting", sort: false },
            { key: "value", label: "In force", sort: false, width: 230 },
            { key: "actions", label: "Action", sort: false, width: 166 },
          ],
          rows: rows.map((row) => ({
            key: row.id,
            cells: {
              setting: `${escapeHtml(row.label)}${row.scope ? ` <span class="cell-muted">· ${escapeHtml(row.scope)}</span>` : ""}`,
              value: UI.tableText(this.valueText(row, row.value)),
              actions: `<div class="control-row-actions">${this.historyButton(row.id)}${row.formerCategory ? "" : ConfigUI.button("Change", row.id)}</div>`,
            },
          })),
        }),
      });
    }).join("");
    return groups || UI.emptyState({ title: "No matching policies", text: "Try another area or search." });
  },

  historyButton(id, label = "History") {
    return `<button class="btn btn-sm" type="button" data-policy-history="${escapeHtml(id)}">${escapeHtml(label)}</button>`;
  },

  policyField(row) {
    const { kind, choices, default: initial, help } = row.spec;
    const editableNames = kind === "list" && row.spec.key !== "public_mail_domains";
    const value = escapeHtml(editableNames && row.value ? this.valueText(row, row.value) : row.value);
    const label = escapeHtml(row.label);
    const guidance = editableNames ? "Enter comma-separated names." : this.label(help);
    const hint = guidance ? `<span class="help">${escapeHtml(guidance)}</span>` : "";
    if (kind === "choice" || kind === "bool") {
      const options = kind === "bool" ? [["true", "Yes"], ["false", "No"]] : choices.map((choice) => [choice, this.words(choice)]);
      if (!options.some(([key]) => key === row.value)) options.unshift([row.value, this.valueText(row, row.value)]);
      return UI.filterSelect({ label: row.label, name: "value", options, value: row.value }) + hint;
    }
    if (kind === "text") {
      return `<label class="field">${label}<textarea name="value" rows="8">${value}</textarea>${hint}</label>`;
    }
    const mode = ({ email: "email", host: "url", int: "numeric", decimal: "decimal" })[kind] || "text";
    return `<label class="field">${label}<input name="value" inputmode="${mode}" autocomplete="off"
      value="${value}"${initial !== "" ? " required" : ""}>${hint}</label>`;
  },

  fieldResponse(result, field) {
    const detail = result.data?.detail;
    if (result.ok || typeof detail !== "string" || !field) return result;
    return { ...result, data: { ...result.data, detail: [{ loc: ["body", field], msg: detail }] } };
  },

  changePolicy(root, opener, row, refresh) {
    const list = row.spec.kind === "list" && row.spec.key !== "public_mail_domains";
    const names = list ? new Map(String(row.value).split(",").map((entry) => [this.words(entry.trim()).toLowerCase(), entry.trim()])) : null;
    ConfigUI.open(root, {
      title: row.label, opener, fields: this.policyField(row), success: "Policy saved",
      submit: async (values) => {
        const raw = values.value.trim();
        const value = names ? raw.toLowerCase().split(",").map((entry) => {
          const name = entry.trim();
          return names.get(name) || name.replace(/\s+/g, "_");
        }).join(",") : raw;
        const result = await API.putJSON(`/api/setup/policies/${encodeURIComponent(row.spec.key)}`, {
          value, reason: values.reason,
        });
        return this.fieldResponse(result, result.data?.detail?.startsWith?.(row.spec.label + ":") ? "value" : "");
      },
      onSaved: () => refresh(opener),
    });
  },

  effectiveValues(data, date) {
    return data.versions.find((version) => !version.never_used && version.effective_from <= date &&
      (!version.effective_to || version.effective_to >= date))?.values || [];
  },

  changeTolerance(root, opener, data, row, refresh) {
    const { key } = row.spec;
    const start = data.versions.reduce((date, version) => version.effective_from > date ? version.effective_from : date, businessToday());
    const initial = this.effectiveValues(data, start).find((entry) => entry.key === key && entry.category === row.category)?.value || "";
    const options = data.categories.map((category) => [category, this.category(data, category)]);
    const allCategories = options.shift();
    options.sort((left, right) => left[1].localeCompare(right[1]));
    if (allCategories) options.unshift(allCategories);
    const panel = ConfigUI.open(root, {
      title: row.label, opener, action: "Save version", success: "Tolerance version saved",
      fields: `${UI.filterSelect({ label: "Category", name: "category", options, value: row.category })}
        <label class="field">New value (${key.endsWith("_abs") ? "₹" : key === "supplier_date_days" ? "working days" : key.endsWith("_days") ? "days" : "%"})
          <input name="value" inputmode="decimal" value="${escapeHtml(initial)}" required>
        </label>
        ${FinanceDisplay.dateField({ label: "New version from", name: "effective_from", value: start, min: start })}`,
      submit: async (values, form) => {
        const input = form.elements.effective_from;
        const date = FinanceDisplay.readDate(input);
        if (!date) return { ok: false, data: { detail: [{ loc: ["body", "effective_from"],
          msg: form.ownerDocument.getElementById(input.dataset.fieldError)?.textContent || "Choose an effective date." }] } };
        const result = await API.putJSON(`/api/setup/tolerances/${encodeURIComponent(key)}`, {
          category: values.category, value: values.value.trim(), effective_from: date, reason: values.reason,
        });
        const detail = result.data?.detail;
        const field = typeof detail === "string" && (
          detail.startsWith(row.spec.label + ":") ? "value" : detail.startsWith("there is no category") ? "category"
            : /^(a new version starts|the latest version starts)/.test(detail) ? "effective_from" : ""
        );
        return this.fieldResponse(result, field);
      },
      onSaved: () => refresh(opener),
    });
    const form = panel?.querySelector("form");
    if (!form) return;
    form.elements.category.addEventListener("change", () => {
      const date = FinanceDisplay.readDate(form.elements.effective_from) || start;
      form.elements.value.value = this.effectiveValues(data, date)
        .find((entry) => entry.key === key && entry.category === form.elements.category.value)?.value || "";
      UI.fieldError(form.elements.value);
    });
    form.elements.effective_from.addEventListener("blur", () => FinanceDisplay.readDate(form.elements.effective_from));
  },

  async policyHistory(root, opener, row) {
    const mayRead = Auth.can("audit.view");
    const panel = UI.openPreview(root, {
      id: "policyHistory", title: row.label,
      facets: [["In force", escapeHtml(this.valueText(row, row.value))]],
      body: mayRead ? UI.skeletonRows(3, "Loading history…") : ConfigUI.history([row.spec.last_change].filter(Boolean)),
    }, { opener });
    const body = panel.querySelector(".suite-side-body");
    if (!mayRead) {
      UI.bindTable(body);
      return;
    }
    try {
      const history = await API.getJSON(`/api/setup/changes?area=policy&key=${encodeURIComponent(row.spec.key)}`);
      if (!body.isConnected) return;
      body.innerHTML = ConfigUI.history(history.map((item) => ({
        ...item,
        subject: this.valueText(row, item.new_value?.value),
      })), { subjectLabel: "New value" });
      UI.bindTable(body);
    } catch (error) {
      if (!body.isConnected) return;
      body.innerHTML = error.status === 403 ? UI.noAccess({ what: "policy history", error })
        : UI.errorState({ title: "Policy history could not load", compact: true });
    }
  },

  toleranceHistory(root, opener, data, row) {
    const versions = data.versions.map((version, index) => {
      const former = data.versions[index + 1]?.values || [];
      const changes = version.values.filter((entry) =>
        (!row || entry.key === row.spec.key && entry.category === row.category) &&
        !former.some((old) => old.key === entry.key && old.category === entry.category && old.value === entry.value));
      if (row && !changes.length) return "";
      const state = version.in_force ? UI.statusChip("In force", "done") : version.never_used ? UI.statusChip("Replaced", "muted")
        : version.effective_from > businessToday() ? UI.statusChip("Scheduled", "waiting") : UI.statusChip("Ended", "muted");
      const values = changes.map((entry) => {
        const value = this.valueText({ spec: { key: entry.key } }, entry.value);
        const label = this.toleranceLabels[entry.key] || this.label(data.tolerances.find((t) => t.key === entry.key)?.label || "Tolerance");
        return [`${label} · ${this.category(data, entry.category)}`, escapeHtml(value)];
      });
      return UI.card({
        title: `Version ${escapeHtml(version.version)}`, actions: state,
        body: UI.facts([["Effective from", UI.date(version.effective_from)], ...values]) +
          ConfigUI.history([{ at: version.at, by_name: UI.person(version.by, "", "Administrator"),
            reason: version.note }]),
      });
    }).join("");
    const panel = UI.openPreview(root, {
      id: "toleranceHistory", title: row?.label || "Tolerance history",
      facets: row ? [["Category", escapeHtml(row.scope)], ["In force", escapeHtml(this.valueText(row, row.value))]] : [],
      body: versions ? `<div class="u-stack">${versions}</div>` : UI.emptyState({ title: "No changes yet", compact: true }),
    }, { opener });
    panel.querySelectorAll(".suite-table-scroll").forEach((table) => UI.bindTable(table));
  },
};

async function renderConfigurationPolicies(root, { email = false } = {}) {
  if (!Auth.can("admin.settings")) {
    root.innerHTML = UI.noAccess({ what: email ? "email settings" : "policies" });
    return;
  }
  const view = ConfigurationPolicies;
  root.innerHTML = ConfigUI.header(email ? "Email" : "Policies", email ? "" : '<div class="control-row-actions" data-tolerance-versions></div>') +
    ConfigUI.saveNote(false, true) +
    (email ? '<div class="u-stack" data-policy-groups>' + UI.skeletonRows(5, "Loading email settings…") + "</div>" : `
    <div class="u-stack">
      <form class="suite-filters" data-policy-filters>
        <label class="field">Search policies<input name="query" type="search"></label>
        ${UI.filterSelect({ label: "Area", name: "area", options: [["", "All areas"], ...Object.keys(view.areas).map((area) => [area, area])], value: "" })}
      </form>
      <div class="u-stack" data-policy-groups>${UI.skeletonRows(8, "Loading policies…")}</div>
    </div>`);
  const groups = root.querySelector("[data-policy-groups]");
  const versions = root.querySelector("[data-tolerance-versions]");
  const filters = root.querySelector("[data-policy-filters]");
  let data;
  let entries;
  let activity;
  let rfq;
  const draw = () => {
    groups.innerHTML = email ? drawConfigurationEmail(entries, activity, rfq) :
      view.groups(entries, filters.elements.area.value, filters.elements.query.value);
  };
  const refresh = async (opener) => {
    groups.setAttribute("aria-busy", "true");
    try {
      const [response, emailActivity, preview] = await Promise.all([
        API.getJSON("/api/setup/policies"),
        email ? API.getJSON("/api/setup/email-activity").catch(() => null) : null,
        email && Auth.can("rfq.create", "rfq.send", "po.approve", "contract.manage", "contract.activate")
          ? readEmailPreview().catch(() => null) : null,
      ]);
      if (!groups.isConnected) return;
      data = response;
      activity = emailActivity;
      rfq = preview;
      entries = view.entries(data);
      const current = data.versions.find((version) => version.version === data.in_force);
      if (versions) versions.innerHTML = current ? `<span class="cell-muted">Tolerances from ${UI.date(current.effective_from)}</span>
        ${view.historyButton("versions", "Tolerance history")}` : view.historyButton("versions", "Tolerance history");
      const restoreFocus = opener && document.activeElement === opener;
      draw();
      if (restoreFocus) {
        [...groups.querySelectorAll("[data-config-change]")]
          .find((button) => button.dataset.configChange === opener.dataset.configChange)?.focus({ preventScroll: true });
      }
    } catch (error) {
      if (!groups.isConnected) return;
      const what = email ? "email settings" : "policies";
      groups.innerHTML = error.status === 403 ? UI.noAccess({ what, error })
        : UI.errorState({ title: email ? "Email settings could not load" : "Policies could not load", text: "Reload to try again." });
    } finally {
      groups.removeAttribute("aria-busy");
    }
  };
  if (filters) UI.bindFilters(filters, { onChange: () => { if (entries) draw(); } });
  groups.addEventListener("click", (event) => {
    const button = event.target.closest("[data-config-change], [data-policy-history]");
    if (!button) return;
    const row = entries.find(({ id }) => id === (button.dataset.configChange || button.dataset.policyHistory));
    if (!row) return;
    if (button.hasAttribute("data-policy-history")) {
      if (row.category) view.toleranceHistory(root, button, data, row);
      else void view.policyHistory(root, button, row);
    } else if (row.category) {
      view.changeTolerance(root, button, data, row, refresh);
    } else {
      view.changePolicy(root, button, row, refresh);
    }
  });
  versions?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-policy-history]");
    if (button && data) view.toleranceHistory(root, button, data);
  });
  await refresh();
}

async function readEmailPreview() {
  const rows = await API.getJSON("/api/rfqs");
  const rfq = rows.find((row) => row.status !== "draft") || rows[0];
  return rfq ? API.getJSON(`/api/rfqs/${encodeURIComponent(rfq.no)}`) : null;
}

function rfqEmailPreview(template, activity, rfq) {
  if (!rfq) return UI.recordEmpty("No quotation request exists yet to show the email on");
  if (!template.value) return UI.recordEmpty("No email wording is set yet");
  const items = rfq.lines.map((line) => [line.name, formatQty(line.qty, line.uom), UI.unit(line.uom)].filter(Boolean).join(" · "));
  const supplier = rfq.suppliers[0];
  const fields = {
    company: Auth.me?.tenant_name,
    contact: supplier?.name,
    reference: rfq.id,
    due_date: rfq.due_date ? UI.date(rfq.due_date) : null,
    deliver_to: rfq.delivery_location_name,
    items: items.join("\n"),
  };
  const body = template.value.replace(/\{\{?\s*(\w+)\s*\}\}?/g, (_, key) => Object.hasOwn(fields, key) ? fields[key] || "—" : "—");
  return UI.facts([["From", escapeHtml(activity?.sender || "—")], ["Supplier", escapeHtml(supplier?.name || "—")],
    ["Quotation request", UI.documentNumber(rfq.id, { href: `#/rfqs/${encodeURIComponent(rfq.id)}` })]])
    + `<div class="control-template">${escapeHtml(body)}</div>`;
}

function drawConfigurationEmail(entries, activity, rfq) {
  const view = ConfigurationPolicies;
  const sections = [
    ["Mailbox reading", ["request_mailbox", "invoice_receipt_mailbox", "mail_authserv_id"]],
    ["Supplier reminders", ["rfq_reminder_after_days", "rfq_max_reminders", "delivery_reminder_before_days",
      "delivery_overdue_after_days", "delivery_overdue_every_days", "delivery_overdue_max"]],
  ];
  const cards = sections.map(([title, keys]) => UI.card({
    title,
    body: `<div class="u-stack">${title === "Mailbox reading" && activity ? UI.kpiRow([
      { label: "Read today", value: activity.read_today, tone: "blue" },
      { label: "Matched to a record", value: activity.matched_today, tone: "teal" },
      { label: "Unmatched", value: activity.read_today - activity.matched_today, tone: "amber" },
    ], "Mailbox activity") : ""}${entries.filter((entry) => keys.includes(entry.spec.key)).map((entry) =>
      `<div class="page-header-row"><div><strong>${escapeHtml(entry.label)}</strong>
        <div class="cell-muted">${escapeHtml(view.valueText(entry, entry.value))}</div></div>
        <div class="control-row-actions">${view.historyButton(entry.id)}${ConfigUI.button("Change", entry.id)}</div></div>`).join("")}</div>`,
  }));
  const sending = UI.card({ title: "Sending", body: activity ?
    UI.facts([["From address", escapeHtml(activity.sender)], ["Sent in the last 7 days", String(activity.sent)]]) :
    UI.recordEmpty("Email activity could not be read") });
  const template = entries.find(({ spec }) => spec.key === "rfq_email_template");
  const descriptions = [
    ["Purchase order", "Order PDF and a link to answer."],
    ["Quote reminder", "Reminds a supplier about an open quotation request."],
    ["Counter-offer", "Requests a revised quote for the negotiation round."],
    ["Delivery reminder", "Reminds the supplier about the purchase order delivery date."],
    ["Approval request", "Lets the assigned approver open the request and decide."],
    ["Confirm services", "Asks requesters to confirm service items."],
  ];
  return `<div class="control-columns"><div class="u-stack">${sending}${cards.join("")}</div><aside class="u-stack">${template ? UI.card({
    title: "Request for quotation",
    sub: "Email template",
    actions: '<div class="control-row-actions">' + view.historyButton(template.id) + ConfigUI.button("Edit wording", template.id) + "</div>",
    body: rfqEmailPreview(template, activity, rfq)
      + (template.value ? `<details><summary>Template wording</summary>
        <div class="control-template">${escapeHtml(view.valueText(template, template.value))}</div></details>`
        : UI.recordEmpty("Uses the standard quotation email.")),
  }) : ""}${UI.card({ title: "Other templates", body: `<dl class="u-stack-sm">${descriptions.map(([name, purpose]) =>
    `<div><dt><strong>${escapeHtml(name)}</strong></dt><dd class="cell-muted u-m-0">${escapeHtml(purpose)}</dd></div>`).join("")}</dl>` })}</aside></div>`;
}
