/** People, approval limits, deputy cover and the role permission matrix. */
const ConfigurationPeople = (() => {
  const esc = escapeHtml;
  const base = "/api/setup";
  const documents = { request: "Purchase request", po: "Purchase order", invoice: "Invoice", payment_run: "Payment run" };
  const coverKinds = { approvals: "Approve requests", stock_check: "Run the store check", draft_requests: "Create requests" };
  const roleName = (role) => ({ Admin: "Administrator", AP: "Accounts payable", Store: "Storekeeper" })[role] || role;
  const permissionName = ({ label, action }) => label === action
    ? action.replace(/[._]/g, " ").replace(/^./, (first) => first.toUpperCase())
    : label;
  const nameAt = (rows, code, fallback) => !code || code === "ANY" ? (fallback || "—")
    : rows?.find((row) => row.code === code)?.name || "Name unavailable";
  const choices = (rows) => (rows || []).map(({ code, name }) => [code, name]);
  const rolesOf = (roles) => roles.map((role) => [role, roleName(role)]);
  const me = (person) => String(person.user_id) === String(Auth.me?.user_id);
  const loginStatus = (person) => person.inviteStatus || (person.active ? "Active" : "Inactive");
  const scoped = (name, parts) => [name, ...parts.filter(Boolean)].join(" · ");
  const roleLabel = (row, data) => scoped(roleName(row.role), [
    row.location && nameAt(data.locations, row.location),
    row.department && nameAt(data.departments, row.department),
  ]);
  const limitLabel = (row, data) => scoped(documents[row.document] || "Approval", [
    UI.compareValues(String(row.max_value ?? ""), "999999999", true) === 0 ? "No limit" : UI.money(row.max_value), row.category && nameAt(data.categories, row.category),
    row.location && nameAt(data.locations, row.location),
  ]);
  const deputyLabel = (row) => scoped(row.to_name || "Name unavailable", [
    row.end_date ? `${UI.date(row.start_date)} to ${UI.date(row.end_date)}` : `From ${UI.date(row.start_date)}`,
  ]);

  function select(name, label, options, value = "", required = false, help = "") {
    return `<label class="field">${esc(label)}<select name="${esc(name)}"${required ? " required" : ""}>
      ${options.map(([key, text]) => `<option value="${esc(key)}"${String(key) === String(value) ? " selected" : ""}>${esc(text)}</option>`).join("")}
    </select>${help ? `<span class="help">${esc(help)}</span>` : ""}</label>`;
  }

  const field = (name, label, attributes) =>
    `<label class="field">${esc(label)}<input name="${esc(name)}" ${attributes}></label>`;
  const noChoice = (options, label) => [["", label], ...options];

  async function remove(path, reason) {
    const res = await Auth.fetch(`${path}?${new URLSearchParams({ reason })}`, { method: "DELETE" });
    return { ok: res.ok, data: await res.json().catch(() => ({})) };
  }

  function showAdd(root, opener, data, refresh) {
    ConfigUI.open(root, {
      title: "Add person", opener, action: "Send invite", success: "Invitation queued", onSaved: refresh,
      fields: UI.formSection("", [
        field("display_name", "Full name", 'required autocomplete="off"'),
        field("email", "Work email", 'type="email" required autocomplete="off"'),
        select("role", "Role", rolesOf(data.roles.filter((role) => role !== "Admin")), "Requester", true),
      ].join("")),
      submit: (values) => API.postJSON(`${base}/people/invite`, { ...values, display_name: values.display_name.trim() }),
    });
  }

  function personActions(person, data) {
    const actions = {};
    const path = `${base}/people/${encodeURIComponent(person.user_id)}`;
    if (!me(person)) {
      if (["Invited", "Expired"].includes(loginStatus(person))) {
        actions.invite = {
          label: "Resend invite",
          fields: '<p class="cell-muted">Send a fresh invitation to this person’s work email.</p>',
          submit: ({ reason }) => API.postJSON(`${path}/resend-invite`, { reason }),
        };
      }
      actions.role = {
        label: "Add role",
        fields: select("role", "Role", noChoice(rolesOf(data.roles), "Choose role"), "", true)
          + select("location", "Location", noChoice(choices(data.locations), "All locations"))
          + select("department", "Department", noChoice(choices(data.departments), "All departments")),
        submit: ({ role, location, department, reason }) => API.postJSON(`${path}/roles`, {
          role, location: location || null, department: department || null, reason,
        }),
      };
      actions.limit = {
        label: "Set approval limit",
        fields: select("document", "Document", (data.documents || []).map((value) => [value, documents[value]]), "po", true)
          + select("category", "Category", noChoice(choices(data.categories), "All categories"))
          + select("location", "Location", noChoice(choices(data.locations), "All locations"))
          + field("max_value", "Limit (₹)", 'inputmode="decimal" pattern="[0-9]+(\\.[0-9]{1,2})?" required'),
        submit: ({ document, category, location, max_value, reason }) => API.putJSON(`${path}/limits`, {
          document, category: category || null, location: location || null, max_value, reason,
        }),
      };
      if (person.person) {
        const otherPeople = choices(data.org).filter(([code]) => code !== person.person.code);
        const currentManager = person.person.manager_code;
        const managers = otherPeople.some(([code]) => code === currentManager) || !currentManager
          ? otherPeople : [...otherPeople, [currentManager, person.person.manager_name || "Current manager"]];
        actions.manager = {
          label: "Change manager",
          fields: select("manager_code", "Manager", noChoice(managers, "No manager"), currentManager),
          submit: ({ manager_code, reason }) => API.putJSON(`${path}/manager`, { manager_code: manager_code || null, reason }),
        };
        if (otherPeople.length && person.active) {
          const today = businessToday();
          actions.deputy = {
            label: "Name deputy",
            fields: select("deputy", "Deputy", noChoice(otherPeople, "Choose a person"), "", true)
              + select("covers", "Cover", Object.entries(coverKinds), "approvals", true)
              + field("start", "From", `type="date" min="${today}" value="${today}" required`)
              + field("end", "Through", `type="date" min="${today}" required`),
            submit: ({ deputy, start, end, covers, reason }) =>
              API.postJSON(`${path}/deputies`, { deputy, start, end, covers: [covers], reason }),
          };
        }
      }
      actions.login = {
        label: person.active ? "Deactivate login" : "Reactivate login",
        fields: `<p class="cell-muted">${esc(person.active ? `${person.name} will lose access.` : `${person.name} can sign in again.`)}</p>`,
        submit: ({ reason }) => API.postJSON(`${path}/active`, { active: !person.active, reason }),
      };
    }
    const removable = [
      ["remove-role", "Remove role", person.roles.filter(({ role }) => role !== "Admin" || !me(person)), "roles",
        (row) => roleLabel(row, data)],
      ["remove-limit", "Remove approval limit", person.limits, "limits", (row) => limitLabel(row, data)],
      ["remove-deputy", "End deputy cover", person.deputies || [], "deputies", deputyLabel],
    ];
    for (const [key, label, rows, resource, describe] of removable) {
      if (!rows.length) continue;
      actions[key] = {
        label,
        fields: select("entry", label, noChoice(rows.map((row) => [row.id, describe(row)]), "Choose entry"), "", true),
        submit: ({ entry, reason }) => remove(`${path}/${resource}/${encodeURIComponent(entry)}`, reason),
      };
    }
    return actions;
  }

  function bindPersonFields(panel, person) {
    const form = panel.querySelector("form");
    const sync = () => {
      if (form.elements.change.value !== "limit") return;
      const { document, category, location, max_value: amount } = form.elements;
      const limit = person.limits.find((row) => row.document === document.value
        && (row.category || "") === category.value && (row.location || "") === location.value);
      amount.value = limit?.max_value || "";
    };
    sync();
    panel.querySelector("[data-person-fields]").addEventListener("change", ({ target }) => {
      if (["document", "category", "location"].includes(target.name)) sync();
      if (target.name === "start") {
        const end = form.elements.end;
        end.min = target.value || businessToday();
      }
    });
    return sync;
  }

  function showPerson(root, opener, person, data, refresh) {
    const actions = personActions(person, data);
    const first = Object.keys(actions)[0];
    if (!first) return;
    const panel = ConfigUI.open(root, {
      title: person.name, opener, onSaved: refresh,
      status: UI.statusChip(loginStatus(person), loginStatus(person) === "Active" ? "done" : "draft"),
      fields: UI.facts([
        ["Work email", esc(person.email || "—")],
        ["Roles", person.roles.map((row) => UI.pill(roleLabel(row, data), "info")).join(" ") || "None assigned"],
        ["Department", esc(nameAt(data.departments, person.person?.department_code))],
        ["Approval limits", esc(person.limits.map((row) => limitLabel(row, data)).join(" · ")
          || (person.approval_authority?.length ? "Approval rules and scope apply" : "None assigned"))],
        ["Deputy", esc(person.deputies?.map(deputyLabel).join(" · ") || "None assigned")],
      ]) + select("change", "Change", Object.entries(actions).map(([key, value]) => [key, value.label]), first)
        + `<div class="u-stack" data-person-fields>${actions[first].fields}</div>`,
      submit: (values) => actions[values.change].submit(values),
    });
    if (!panel) return;
    const sync = bindPersonFields(panel, person);
    const form = panel.querySelector("form");
    form.elements.change.addEventListener("change", () => {
      const { label, fields } = actions[form.elements.change.value];
      panel.querySelector("[data-person-fields]").innerHTML = fields;
      panel.querySelector('[type="submit"]').textContent = label;
      sync();
    });
    panel.querySelector('[type="submit"]').textContent = actions[first].label;
  }

  function peopleRows(data) {
    return data.people.map((person) => {
      const manager = person.person?.manager_name || nameAt(data.org, person.person?.manager_code);
      const roles = person.roles.map((row) => UI.pill(roleLabel(row, data), "info")).join(" ");
      const limits = person.limits.map((row) => limitLabel(row, data)).join("; ");
      const deputies = (person.deputies || []).map(deputyLabel).join("; ");
      const status = loginStatus(person);
      const contact = person.email ? `<small class="cell-muted">${esc(person.email)}</small>` : "";
      const mayChange = !me(person) || person.roles.some(({ role }) => role !== "Admin")
        || person.limits.length || person.deputies?.length;
      return {
        key: person.user_id, values: { name: person.name, status, manager },
        cells: {
          name: (mayChange ? UI.recordButton(person.name) : `<strong>${esc(person.name)}</strong>`) + (contact ? `<br>${contact}` : ""),
          roles: roles || "—", limits: UI.tableText(limits || (person.approval_authority?.length ? "By approval rule" : "—")),
          manager: UI.tableText(manager), deputies: UI.tableText(deputies || "—"),
          status: UI.statusChip(status, status === "Active" ? "done" : "draft"),
          actions: mayChange ? ConfigUI.button("Change", person.user_id) : '<span class="cell-muted">Another administrator</span>',
        },
      };
    });
  }

  function showRole(root, opener, data, role, refresh) {
    const isAdmin = role.role === "Admin";
    const required = new Set(["admin.users", "admin.rules", "admin.settings", "audit.view"]);
    const permissionItems = data.permissions.map((permission) => {
      const { action, admin_only: adminOnly } = permission;
      const granted = role.permissions.includes(action);
      const adminCanGrant = adminOnly || action.startsWith("audit.") || action.endsWith(".view") || action === "receipt.reconcile";
      const fixed = isAdmin ? required.has(action) || !adminCanGrant : adminOnly;
      return `<label><input type="checkbox" data-grant value="${esc(action)}"
        ${granted ? " checked" : ""}${fixed ? " disabled" : ""}> ${esc(permissionName(permission))}</label>`;
    });
    ConfigUI.open(root, {
      title: `${roleName(role.role)} permissions`, opener, onSaved: refresh,
      fields: UI.formSection("Permissions", `<div class="u-stack-sm">${permissionItems.join("")}</div>`),
      submit: ({ reason }, form) => API.putJSON(`${base}/roles/${encodeURIComponent(role.role)}`, {
        permissions: [...form.querySelectorAll("[data-grant]:checked")].map((input) => input.value), reason,
      }),
    });
  }

  function matrix(data) {
    const { roles, permissions } = data;
    const columns = [{ key: "permission", label: "Permission", width: 260 },
      ...roles.map(({ role }) => ({ key: role, label: roleName(role), width: 120, sort: false }))];
    const rows = permissions.map((permission) => ({
      key: permission.action,
      cells: { permission: UI.tableText(permissionName(permission)), ...Object.fromEntries(roles.map((row) => [
        row.role, row.permissions.includes(permission.action)
          ? '<i class="ti ti-check" aria-hidden="true"></i><span class="sr-only">Granted</span>'
          : '<span class="cell-muted" aria-hidden="true">—</span><span class="sr-only">Not granted</span>',
      ])) },
    }));
    return UI.dataTable({ label: "Role permissions", columns, rows, minWidth: 260 + 120 * roles.length, empty: "No permissions found" });
  }

  function changeHistory(host, rows) {
    host.innerHTML = rows
      ? ConfigUI.history(rows.map((row) => ({ ...row, by: row.by_user })))
      : `<p class="cell-muted">${Auth.can("audit.view") ? "History unavailable" : "Audit access is required to see the history."}</p>`;
    const table = host.querySelector(".suite-table-scroll");
    if (table) UI.bindTable(table);
  }

  const personHistory = (rows, person) => rows?.filter((row) => {
    if (["person", "role_grant", "role_revoke", "deputy"].includes(row.area)) return row.key === String(person.user_id);
    if (row.area === "limit") return row.key.split(":")[0] === String(person.user_id);
    return row.area === "manager" && row.key === person.person?.code;
  });

  const historyBox = (selector) => `<section class="card"><div class="card-head"><h2 class="card-title">Change history</h2></div>
    <div class="card-body u-stack">${selector}<div data-people-history></div></div></section>`;

  function drawPeople(host, data, history, refresh) {
    const people = [...data.people].sort((a, b) => a.name.localeCompare(b.name));
    const rows = peopleRows({ ...data, people });
    const columns = [
      { key: "name", label: "Person" }, { key: "roles", label: "Roles", width: 146 },
      { key: "limits", label: "Approval limits", width: 150 }, { key: "manager", label: "Manager", width: 126 },
      { key: "deputies", label: "Deputy", width: 158 }, { key: "status", label: "Login", width: 80 },
      { key: "actions", label: "Action", width: 120, sort: false },
    ];
    const query = host.querySelector('[name="search"]')?.value || "";
    const login = host.querySelector('[name="login"]')?.value || "";
    const historyFor = host.querySelector('[name="person_history"]')?.value || people[0]?.user_id;
    const conflicts = people.filter((person) => person.active && person.overlapping_payment_duties);
    host.innerHTML = `<div class="u-stack">
      ${conflicts.length ? UI.callout("warning", "Segregation of duties", `${esc(conflicts.map((person) => person.name).join(", "))}
        ${conflicts.length === 1 ? "holds" : "hold"} invoice approval and payment permissions. The same person cannot approve and pay an invoice.`) : ""}
      <section class="card">
        <div class="card-head page-header-row"><h2 class="card-title">People</h2>
          <div class="u-inline">
            ${data.org.length && Auth.can("admin.rules") ? '<a class="btn" href="#/configuration/company">Assign location heads</a>' : ""}
            <button type="button" class="btn" data-upload-people aria-expanded="false">Upload people</button>
            <button type="button" class="btn btn-primary" data-add-person>Add person</button>
          </div>
        </div>
        <div class="card-body u-stack">
          <div data-people-chips></div>
          <form class="suite-filters suite-filter-fields" data-people-filter>
            ${field("search", "Search people", `type="search" value="${esc(query)}"`)}
            ${select("login", "Login", [["", "All logins"], ...["Active", "Invited", "Expired", "Inactive"].map((state) => [state, state])], login)}
          </form>
          ${UI.dataTable({ label: "Users and roles", columns, rows, open: true, minWidth: 830, empty: "No people found" })}
        </div>
      </section>
      ${historyBox(select("person_history", "Person", people.map((p) => [p.user_id, p.name]), historyFor))}
    </div>`;
    const searchForm = host.querySelector("[data-people-filter]");
    const tableHost = host.querySelector(".suite-table-scroll");
    const openPerson = (key, opener) => {
      const person = people.find((row) => String(row.user_id) === key);
      if (person) showPerson(host, opener, person, data, refresh);
    };
    const table = UI.bindTable(tableHost, { onOpen: openPerson });
    let category = Router.context?.params?.people === "setup" ? "setup" : "active";
    const filter = ({ search, login }) => {
      const query = search.trim().toLowerCase();
      for (const row of tableHost.querySelectorAll("tbody tr")) {
        const person = people.find((item) => String(item.user_id) === row.dataset.rowKey);
        row.hidden = Boolean((login && login !== row.querySelector('[data-column="status"]').textContent.trim())
          || (category === "inactive" ? person?.active : !person?.active)
          || (category === "setup" && !["Invited", "Expired"].includes(loginStatus(person)))
          || (category === "approvers" && !person?.approval_authority?.length)
          || (query && !row.textContent.toLowerCase().includes(query)));
      }
      table.refresh();
    };
    UI.bindFilters(searchForm, { onChange: filter });
    const chips = host.querySelector("[data-people-chips]");
    const drawChips = () => {
      chips.innerHTML = UI.filterChips({ label: "People", items: [
        { key: "active", label: "Active", count: people.filter((person) => person.active).length, active: category === "active" },
        { key: "setup", label: "Awaiting setup", count: people.filter((person) => person.active && ["Invited", "Expired"].includes(loginStatus(person))).length, active: category === "setup" },
        { key: "approvers", label: "Approvers", count: people.filter((person) => person.active && person.approval_authority?.length).length,
          active: category === "approvers" },
        { key: "inactive", label: "Inactive", count: people.filter((person) => !person.active).length, active: category === "inactive" },
      ] });
    };
    UI.bindFilterChips(chips, (key) => {
      category = key;
      searchForm.elements.login.value = "";
      filter(Object.fromEntries(new FormData(searchForm)));
      drawChips();
      chips.querySelector(`[data-filter-key="${key}"]`)?.focus();
    });
    drawChips();
    filter({ search: query, login });
    host.querySelector("[data-add-person]").onclick = (event) => showAdd(host, event.currentTarget, data, refresh);
    const upload = host.closest('[data-people-section]').querySelector("[data-people-upload-host]");
    const uploadButton = host.querySelector("[data-upload-people]");
    uploadButton.setAttribute("aria-expanded", String(!upload.hidden));
    uploadButton.onclick = async () => {
      upload.hidden = !upload.hidden;
      uploadButton.setAttribute("aria-expanded", String(!upload.hidden));
      if (upload.hidden || upload.childElementCount) return;
      try {
        if (!globalThis.PeopleBulkUpload) await import("/js/views/people-bulk.js");
        globalThis.PeopleBulkUpload.render(upload, { onApplied: refresh });
        upload.querySelector("input")?.focus();
      } catch {
        upload.textContent = "Could not open the people upload. Try again.";
      }
    };
    for (const button of host.querySelectorAll("[data-config-change]")) {
      button.onclick = () => openPerson(button.dataset.configChange, button);
    }
    const selector = host.querySelector('[name="person_history"]');
    const show = () => {
      const selected = people.find((p) => String(p.user_id) === selector.value);
      const entries = selected ? personHistory(history, selected) : history && [];
      changeHistory(host.querySelector("[data-people-history]"), entries);
    };
    selector.addEventListener("change", show);
    show();
  }

  function drawRoles(host, data, history, refresh) {
    const query = host.querySelector('[name="permission_search"]')?.value || "";
    const role = host.querySelector('[name="permissions_role"]')?.value || data.roles[0]?.role;
    host.innerHTML = `<div class="u-stack">
      <section class="card">
        <div class="card-head"><h2 class="card-title">Role permissions</h2></div>
        <div class="card-body u-stack">
          <div class="suite-filters suite-filter-fields">
            ${field("permission_search", "Search permissions", `type="search" value="${esc(query)}"`)}
            ${select("permissions_role", "Role to change", rolesOf(data.roles.map((row) => row.role)), role)}
            ${ConfigUI.button("Change", "role")}
          </div>
          <div data-role-matrix>${matrix(data)}</div>
        </div>
      </section>
      ${historyBox("")}
    </div>`;
    const scroll = host.querySelector(".suite-table-scroll");
    scroll.tabIndex = 0;
    scroll.setAttribute("role", "region");
    scroll.setAttribute("aria-label", "Role permissions matrix");
    const table = UI.bindTable(scroll);
    UI.bindSearch(host.querySelector('[name="permission_search"]'), table.search);
    table.search(query);
    const selected = host.querySelector('[name="permissions_role"]');
    const show = () => changeHistory(host.querySelector("[data-people-history]"),
      history?.filter((row) => row.area === "role_permission" && row.key === selected.value));
    selected.addEventListener("change", show);
    show();
    const change = host.querySelector("[data-config-change]");
    change.hidden = !data.roles.length;
    change.onclick = () => showRole(host, change, data, data.roles.find(({ role }) => role === selected.value), refresh);
  }

  async function render(root) {
    if (!Auth.can("admin.users")) {
      root.innerHTML = UI.noAccess({ what: "People & Roles" });
      return;
    }
    root.innerHTML = ConfigUI.header("Users and roles") + UI.tabs("configurationPeople", [
      { key: "people", label: "People", html: `<div class="u-stack" data-people-section>
        <div data-people-upload-host hidden></div>
        <div data-configuration-people>${UI.loadingState(5, "Loading people…")}</div></div>` },
      { key: "roles", label: "Role permissions", html: `<div data-configuration-roles>${UI.loadingState(5, "Loading roles…")}</div>` },
    ], "people");
    const loadHistory = () => Auth.can("audit.view")
      ? API.getJSON(`${base}/changes?limit=500`).catch(() => null)
      : null;
    const load = async (section, draw, host, historyRequest = loadHistory()) => {
      const inviteRequest = section === "people" ? API.getJSON(`${base}/people/invite-status`) : null;
      const [data, history, invites] = await Promise.all([API.getJSON(`${base}/${section}`), historyRequest, inviteRequest]);
      if (invites) {
        data.people = data.people.map((person) => ({ ...person, inviteStatus: invites[person.user_id] }));
      }
      if (host.isConnected) draw(host, data, history, () => load(section, draw, host));
    };
    const history = loadHistory();
    const panels = [
      ["people", drawPeople, root.querySelector("[data-configuration-people]")],
      ["roles", drawRoles, root.querySelector("[data-configuration-roles]")],
    ];
    await Promise.all(panels.map(([section, draw, host]) => load(section, draw, host, history).catch((error) => {
      if (host.isConnected) host.innerHTML = error.status === 403 ? UI.noAccess({ what: section, error })
        : UI.errorState({ title: `Could not load ${section}`, text: error.detail || "Reload to try again." });
    })));
  }

  return { render, showAdd };
})();

function renderConfigurationPeople(root) {
  return ConfigurationPeople.render(root);
}
