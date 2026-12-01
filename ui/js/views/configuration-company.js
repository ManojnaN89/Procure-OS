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
    const [entity, profile, organisation, approvers, history] = await Promise.allSettled([
      Auth.can("master.view") ? API.getJSON("/api/org/entity") : null,
      API.getJSON("/api/setup/profiles"),
      API.getJSON("/api/setup/company-organisation"),
      mayChangeHeads ? API.getJSON("/api/setup/approvers") : null,
      Auth.can("audit.view") ? this.readHistory() : null,
      Labels.load(),
    ]);
    if (!content.isConnected) return;

    const changes = new Map();
    const subjects = new Map();
    const people = (approvers.value?.people || []).slice().sort((a, b) => a.name.localeCompare(b.name));
    content.innerHTML = `<div class="u-stack">
      ${this.entityCard(entity)}
      ${this.labelsCard(changes)}
      </div><aside class="u-stack">${this.moneyCard(entity.value)}
      ${this.profileCard(profile, changes)}</aside>
      <div class="control-full u-stack">
      ${organisation.status === "fulfilled"
        ? this.organisationCards(organisation.value, people, mayChangeHeads, approvers, changes, subjects)
        : UI.card({ title: "Organisation", body: this.readError("the organisation", organisation.reason) })}
      ${this.historyCard(history, subjects)}</div>`;

    content.querySelectorAll(".suite-table-scroll").forEach((table) => UI.bindTable(table));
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
    const facts = [
      ["Legal name", entity?.legal_name],
      ["Company name", Auth.me?.tenant_name],
      ["Registered address", entity?.registered_address],
      ["PAN", entity?.pan],
      ["CIN", entity?.cin],
    ];
    return UI.card({
      title: "Profile",
      body: entity ? UI.facts(facts.map(([label, value]) => [label, escapeHtml(value || "—")]))
        : this.readError("the company profile", result.reason),
    });
  },

  moneyCard(entity) {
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
      body: UI.facts([
        ["Currency", escapeHtml(entity.currency === "INR" ? "Indian rupee (₹)" : entity.currency || "—")],
        ["Financial year", validStart ? monthName(first - 1) + " to " + monthName((first + 10) % 12) : "—"],
        ["Current year", validStart ? (first === 1 ? String(startYear) : `${startYear}–${String(endYear).slice(-2)}`) : "—"],
        ["Number format", "Indian digit grouping"],
        ["Time zone", "India (IST)"],
      ]),
    });
  },

  labelsCard(changes) {
    const terms = [["location", "Location"], ["department", "Department"], ["org_unit", "Organisation unit"]];
    return UI.card({ title: "Labels", body: `<div class="u-stack">${terms.map(([key, label]) => {
      const singular = Labels.term(key);
      const plural = Labels.term(key, 2);
      if (Auth.can("admin.settings")) changes.set(key, {
        title: `Change ${label.toLowerCase()} label`,
        route: `/api/labels/${key}`,
        fields: `<label class="field">Singular<input name="singular" value="${escapeHtml(singular)}" required></label>
          <label class="field">Plural<input name="plural" value="${escapeHtml(plural)}" required></label>`,
        afterSave: (data) => { Labels.words[key] = { singular: data.singular, plural: data.plural }; },
        success: "Company label saved",
      });
      return `<div class="page-header-row"><div><strong>${label}</strong>
        <div class="cell-muted">${escapeHtml(singular)} · ${escapeHtml(plural)}</div></div>
        ${changes.has(key) ? ConfigUI.button("Change", key) : ""}</div>`;
    }).join("")}</div>` });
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
      fields: this.select("Profile", "profile", data.profiles, data.profile.code),
      success: "Operating profile saved",
    });
    return UI.card({
      title: "Operating profile",
      actions: mayChange ? ConfigUI.button("Change", "profile") : '<span class="cell-muted">Read only</span>',
      body: UI.facts([["In force", escapeHtml(data.profile.name)]]),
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
        { key: "actions", label: "", width: 130, sort: false },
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
      title: "Change history",
      body: rows ? ConfigUI.history(rows, { subjectLabel: "Setting" }) : this.readError("the change history", result.reason),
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
