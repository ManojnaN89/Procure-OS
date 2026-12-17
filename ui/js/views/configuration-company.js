/** Company details, organisation responsibilities and the operating profile. */
const CompanyConfiguration = {
  async render(root) {
    root.innerHTML = ConfigUI.header("Company") +
      `<div class="control-columns" data-company-configuration>${UI.loadingState(7)}</div>`;
    const content = root.querySelector("[data-company-configuration]");
    await this.load(root, content);
  },

  async load(root, content, focusKey) {
    const mayChangeHeads = Auth.can("admin.rules");
    const [entity, profile, organisation, approvers, history, checklist, calendar] = await Promise.allSettled([
      Auth.can("master.view") ? API.getJSON("/api/org/entity") : null,
      API.getJSON("/api/setup/profiles"),
      API.getJSON("/api/setup/company-organisation"),
      mayChangeHeads ? API.getJSON("/api/setup/approvers") : null,
      Auth.can("audit.view") ? this.readHistory() : null,
      API.getJSON("/api/setup/checklist?group=setup"),
      API.getJSON("/api/setup/place-calendars"),
      Labels.load(),
    ]);
    if (!content.isConnected) return;

    const changes = new Map();
    const subjects = new Map();
    const people = (approvers.value?.people || []).slice().sort((a, b) => a.name.localeCompare(b.name));
    const organisationCards = organisation.status === "fulfilled"
        ? this.organisationCards(organisation.value, people, mayChangeHeads, approvers, changes, subjects)
        : UI.card({ title: "Organisation", body: this.readError("the organisation", organisation.reason) });
    content.innerHTML = `<div class="u-stack">
      ${this.entityCard(entity)}
      ${this.moneyCard(entity.value, calendar.value)}
      ${this.labelsCard(changes)}
      ${this.profileCard(profile, changes)}</div>
      <aside class="u-stack">${this.calendarCard(checklist, calendar)}
        ${this.readinessInsight(checklist)}
        ${this.historyCard(history, subjects)}</aside>
      <div class="control-full u-stack">${organisationCards}</div>`;

    content.querySelectorAll(".suite-table-scroll").forEach((table) => UI.bindTable(table));
    this.bindErpToggle(content.querySelector('[data-company-form="profile"]'), profile.value?.profiles || []);
    for (const form of content.querySelectorAll("[data-company-form]")) {
      const key = form.dataset.companyForm;
      const edit = changes.get(key);
      form.onsubmit = async (event) => {
        event.preventDefault();
        const values = Object.fromEntries(new FormData(form));
        values.reason = values.reason.trim();
        if (!values.reason) {
          UI.fieldError(form.elements.reason, "Enter a reason.");
          return form.elements.reason.focus();
        }
        const submit = form.querySelector('[type="submit"]');
        const error = form.querySelector("[data-config-error]");
        submit.disabled = true;
        error.textContent = "";
        try {
          const { ok, data } = await (edit.save ? edit.save(values) : API.putJSON(edit.route, values));
          if (!form.isConnected) return;
          if (!ok) return ConfigUI.showValidation(form, error, data);
          edit.afterSave?.(data);
          UI.toast(edit.success, "success");
          await this.load(root, content, key);
        } catch {
          error.textContent = "The change could not be saved. Try again.";
        } finally { submit.disabled = false; }
      };
      if (focusKey === key) form.querySelector("input, select")?.focus({ preventScroll: true });
    }
    content.querySelectorAll("[data-config-change]").forEach((opener) => {
      const key = opener.dataset.configChange;
      const edit = changes.get(key);
      if (!edit) return;
      opener.setAttribute("aria-label", edit.label || edit.title);
      opener.addEventListener("click", () => ConfigUI.open(root, {
        ...edit,
        opener,
        submit: (values) => API.putJSON(edit.route, values),
        onSaved: (data) => {
          edit.afterSave?.(data);
          return this.load(root, content, key);
        },
      }));
      if (key === focusKey) opener.focus({ preventScroll: true });
    });
  },

  entityCard(result) {
    const entity = result.value;
    const company = Auth.me?.tenant_name || entity?.legal_name;
    const facts = [
      ["Legal name", entity?.legal_name],
      ["Company name", company],
      ["GSTIN", entity?.gstin],
      ["PAN", entity?.pan],
      ["Registered address", entity?.registered_address],
      ["CIN", entity?.cin],
    ];
    return UI.card({
      title: "Profile",
      body: entity ? `<div class="u-stack">
        <div class="u-row">
          <span class="kpi is-teal" style="padding:12px 16px" aria-hidden="true">${escapeHtml(company?.[0] || "")}</span>
          <div><strong>Logo</strong><div class="cell-muted">Company initial shown here. Logo upload is unavailable.</div></div>
        </div>
        ${this.readOnlyFields(facts)}
        <small class="cell-muted">Profile fields are read only.</small></div>` : this.readError("the company profile", result.reason),
    });
  },

  moneyCard(entity, calendar) {
    if (!entity) return "";
    const first = Number(entity.fy_start_month);
    const months = new Intl.DateTimeFormat("en-IN", { month: "long", timeZone: "UTC" });
    const monthName = (month) => months.format(Date.UTC(2000, month, 1));
    const validStart = Number.isInteger(first) && first >= 1 && first <= 12;
    const [year, month] = businessToday().split("-").map(Number);
    const startYear = year - Number(month < first);
    const endYear = startYear + Number(first > 1);
    return UI.card({
      title: "Money and dates",
      body: this.readOnlyFields([
        ["Currency", entity.currency === "INR" ? "Indian rupee (₹)" : entity.currency || "—"],
        ["Financial year", validStart ? monthName(first - 1) + " to " + monthName((first + 10) % 12) : "—"],
        ["Current year", validStart ? (first === 1 ? String(startYear) : `${startYear}–${String(endYear).slice(-2)}`) : "—"],
        ["Number format", "Indian digit grouping"],
        ["Time zone", "India (IST)"],
        ["Working week", [...new Set((calendar?.places || []).map((place) => place.working_days).filter(Boolean))].join(" · ")],
      ]),
    });
  },

  readOnlyFields(facts) {
    return `<div class="form-grid">${facts.map(([label, value]) => `<label class="field">${escapeHtml(label)}
      <input readonly value="${escapeHtml(value || "—")}"></label>`).join("")}</div>`;
  },

  calendarCard(checklist, calendar) {
    const area = checklist.value?.areas?.find((entry) => entry.code === "holidays");
    const problems = (area?.checks || []).flatMap((check) => check.problems || []);
    return UI.card({ title: "Business calendar", body: `<div class="u-stack-sm">
      ${calendar.value ? ConfigUI.holidays(calendar.value.holidays) : this.readError("holiday dates", calendar.reason)}
      ${problems.length ? `<details class="more"><summary>${plural(problems.length, "calendar issue")}</summary>
        <ul class="u-list">${problems.map((problem) => `<li>${escapeHtml(problem)}</li>`).join("")}</ul></details>` :
        area?.ok ? '<div>Holidays are loaded for the financial year.</div>' : ""}
      <details class="more"><summary>Working days</summary><div class="cell-muted">Due dates and reminders count working days.
        Holiday dates and working weeks are read only here.</div></details></div>` });
  },

  readinessInsight(checklist) {
    const data = checklist.value;
    if (!data) return "";
    const next = data.areas?.find((entry) => entry.blocked) || data.areas?.find((entry) => !entry.ok);
    const problem = next?.checks?.flatMap((check) => check.problems || [])[0];
    return UI.insight({ summary: problem ? `${next.title} · ${problem}` :
      plural(data.counts.done, "setup area") + " complete", details: '<a href="#/configuration/go-live">Open setup checklist</a>' });
  },

  inlineForm(key, title, fields) {
    return `<form class="u-stack-sm" data-company-form="${escapeHtml(key)}" aria-label="${escapeHtml(title)}">
      ${fields}<label class="field">Reason<input name="reason" required></label>
      <div class="field-error" data-config-error role="alert"></div>
      ${ConfigUI.saveNote()}
      ${UI.formActions({ primary: '<button type="submit" class="btn btn-primary btn-sm">Save change</button>' })}</form>`;
  },

  labelsCard(changes) {
    const terms = [["location", "Location"], ["department", "Department"], ["org_unit", "Organisation unit"]];
    const mayEdit = Auth.can("admin.settings");
    const fields = terms.map(([key, label]) => UI.formSection(label, this.readOnlyFields([
      ["Singular", Labels.term(key)], ["Plural", Labels.term(key, 2)],
    ]))).join("");
    if (!mayEdit) return UI.card({ title: "Labels", sub: "Words used on screens and documents", body: fields });
    changes.set("labels", {
      save: async (values) => {
        const updates = terms.map(([key, label]) => ({
          key, label, singular: values[key + "_singular"].trim(), plural: values[key + "_plural"].trim(),
        }));
        const invalid = updates.find(({ singular, plural }) => !singular || !plural);
        if (invalid) return { ok: false, data: { detail: `Enter both labels for ${invalid.label.toLowerCase()}.` } };
        let saved = 0;
        for (const { key, label, singular, plural } of updates) {
          if (singular === Labels.term(key) && plural === Labels.term(key, 2)) continue;
          const result = await API.putJSON(`/api/labels/${key}`, { singular, plural, reason: values.reason });
          if (!result.ok) return { ok: false, data: {
            detail: `${label} could not be saved. ${typeof result.data.detail === "string" ? result.data.detail : ""}${saved ? " Earlier changes were saved." : ""}`,
          } };
          Labels.words[key] = { singular: result.data.singular, plural: result.data.plural };
          saved += 1;
        }
        return { ok: true };
      },
      success: "Company labels saved",
    });
    const inputs = terms.map(([key, label]) => UI.formSection(label, `<div class="form-grid">
      <label class="field">Singular<input name="${key}_singular" value="${escapeHtml(Labels.term(key))}" required></label>
      <label class="field">Plural<input name="${key}_plural" value="${escapeHtml(Labels.term(key, 2))}" required></label>
    </div>`)).join("");
    return UI.card({ title: "Labels", sub: "Words used on screens and documents",
      body: this.inlineForm("labels", "Change company labels", inputs) });
  },

  profileCard(result, changes) {
    const data = result.value;
    if (result.status === "rejected") {
      return UI.card({ title: "Operating profile", body: this.readError("the operating profile", result.reason) });
    }
    const mayChange = Auth.can("admin.settings") && data.profiles.length > 0;
    if (mayChange) changes.set("profile", {
      title: "Change operating profile",
      route: "/api/setup/operating-profile",
      fields: this.erpToggle(data) + this.select("Profile", "profile", data.profiles, data.profile.code),
      success: "Operating profile saved",
      afterSave: () => Auth.refreshCompany?.(),
    });
    return UI.card({
      title: "How the company runs",
      sub: data.profile.description,
      body: mayChange ? this.inlineForm("profile", "Operating profile", changes.get("profile").fields) :
        this.readOnlyFields([["In force", data.profile.name]]),
    });
  },

  organisationCards(organisation, people, mayChange, approvers, changes, subjects) {
    const department = Labels.term("department");
    const location = Labels.term("location");
    const definitions = [
      {
        title: "Plants & locations", records: organisation.locations, area: "location_head",
        base: "locations", recordLabel: location, roleLabel: "Head", roleField: "head",
        extras: [{ key: "type", label: "Type", format: (row) => Labels.kind(row.type) },
          { key: "city", label: "City", format: (row) => row.city }],
      },
      {
        title: Labels.term("department", 2), records: organisation.departments, area: "department_head",
        base: "departments", recordLabel: department, roleLabel: "Head", roleField: "head", extras: [],
      },
      {
        title: Labels.term("cost_centre", 2), records: organisation.cost_centres, area: "cost_centre_owner",
        base: "cost-centres", recordLabel: Labels.term("cost_centre"), roleLabel: "Owner", roleField: "owner",
        extras: [
          { key: "department", label: department, format: (row) => row.department_name },
          { key: "location", label: location, format: (row) => row.location_name },
          { key: "status", label: "Status", format: (row) => row.active ? "Active" : "Inactive" },
        ],
      },
    ];
    return definitions.map(({ title, records, area, base, recordLabel, roleLabel, roleField, extras }) => {
      const columns = [
        { key: "name", label: recordLabel },
        ...extras.map(({ key, label }) => ({ key, label })),
        { key: "person", label: roleLabel },
        { key: "actions", label: "Action", width: 130, sort: false },
      ];
      const rows = records.map((row) => {
        const key = `${area}:${row.code}`;
        const name = row.name || recordLabel;
        subjects.set(key, name);
        const personCode = row[roleField + "_user"];
        const person = row[roleField + "_name"] || (personCode ? "Person unavailable" : "Unassigned");
        if (mayChange && people.length) changes.set(key, {
          title: `Change ${roleLabel.toLowerCase()}`,
          label: `Change ${roleLabel.toLowerCase()} for ${name}`,
          route: `/api/setup/${base}/${encodeURIComponent(row.code)}/${roleField}`,
          fields: UI.facts([[recordLabel, escapeHtml(name)], ["In force", escapeHtml(person)]])
            + this.select(roleLabel, "person_code", people, personCode),
          success: `${roleLabel} saved`,
        });
        return {
          key: row.code,
          cells: {
            name: UI.tableText(name),
            ...Object.fromEntries(extras.map(({ key, format }) => [key, UI.tableText(format(row) || "—")])),
            person: UI.tableText(person),
            actions: changes.has(key) ? ConfigUI.button("Change", key) : "",
          },
        };
      });
      const note = !mayChange ? "Read only" : approvers.status === "rejected" ? "People unavailable"
        : people.length ? "" : "No active people";
      return UI.card({
        title: escapeHtml(title),
        actions: note ? `<span class="cell-muted">${note}</span>` : "",
        body: UI.dataTable({ label: title, columns, rows, minWidth: 290 + extras.length * 96 }),
      });
    }).join("");
  },

  /** Has ERP or Standalone: one choice that decides who owns the items and bills and whether MRP runs here. */
  erpToggle(data) {
    const has = data.profiles.find(({ code }) => code === data.profile.code)?.has_erp ?? false;
    return `<fieldset class="field" data-erp-toggle><legend>The company</legend>
      ${[[true, "Has an ERP", "The ERP owns items and bills of material; they are read only here"],
        [false, "Standalone", "The Planner adds and changes items and bills here; MRP runs here"]].map(([value, label, hint]) =>
        `<label><input type="radio" name="mode" value="${value ? "erp" : "standalone"}"${value === has ? " checked" : ""}>
          <span>${escapeHtml(label)}<span class="cell-muted"> · ${escapeHtml(hint)}</span></span></label>`).join("")}</fieldset>`;
  },

  /** Only the profiles of the chosen side are on offer in the list under the toggle. */
  bindErpToggle(form, profiles) {
    const select = form?.elements.profile;
    if (!select || !form.querySelector("[data-erp-toggle]")) return;
    const apply = () => {
      const hasErp = form.elements.mode.value === "erp";
      for (const option of select.options) {
        const profile = profiles.find(({ code }) => code === option.value);
        option.hidden = option.disabled = !!profile && profile.has_erp !== hasErp;
      }
      if (select.selectedOptions[0]?.disabled) select.value = [...select.options].find((option) => !option.disabled)?.value ?? "";
    };
    form.querySelectorAll('[name="mode"]').forEach((radio) => radio.addEventListener("change", apply));
    apply();
  },

  select(label, name, options, current) {
    const placeholder = options.some(({ code }) => code === current) ? "" : '<option value="">Choose</option>';
    return `<label class="field">${escapeHtml(label)}<select name="${name}" required>
      ${placeholder}${options.map(({ code, name }) =>
        `<option value="${escapeHtml(code)}"${code === current ? " selected" : ""}>${escapeHtml(name)}</option>`).join("")}
    </select></label>`;
  },

  async readHistory() {
    const queries = ["company&key=operating_profile", "location_head", "department_head", "cost_centre_owner"];
    const rows = await Promise.all(queries.map((query) => API.getJSON("/api/setup/changes?area=" + query)));
    return rows.flat().sort((a, b) => b.id - a.id);
  },

  historyCard(result, subjects) {
    const fallback = { company: "Operating profile", location_head: "Location head",
      department_head: "Department head", cost_centre_owner: "Cost centre owner" };
    const rows = result.value?.map((row) => ({
      ...row, by: row.by_user, subject: subjects.get(`${row.area}:${row.key}`) || fallback[row.area],
    }));
    return UI.card({
      title: "Recent changes",
      body: rows ? (rows.length ? UI.timeline(rows.slice(0, 4).map((row) => ({
        title: row.subject || "Company settings", date: row.at,
        detail: [row.by_name, row.reason].filter(Boolean).join(" · "),
      }))) + `<details><summary>Change history</summary>${ConfigUI.history(rows, { subjectLabel: "Setting" })}</details>` :
        UI.recordEmpty("No changes recorded.")) : this.readError("the change history", result.reason),
    });
  },

  readError(what, error) {
    if (!error) return '<p class="cell-muted">Read access required</p>';
    if (error.status === 403) return UI.noAccess({ what, error });
    if (error.status === 404) return UI.emptyState({ title: "Company profile unavailable", compact: true });
    return UI.errorState({ title: "Could not load " + what, text: error.detail || "Reload to try again." });
  },
};

async function renderConfigurationCompany(root) {
  await CompanyConfiguration.render(root);
}
