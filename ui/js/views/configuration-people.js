/** People, approval limits, deputy cover and the role permission matrix. */
const ConfigurationPeople = (() => {
  const esc = escapeHtml;
  const base = "/api/setup";
  const documents = { request: "Purchase request", po: "Purchase order", invoice: "Invoice", payment_run: "Payment run" };
  const coverKinds = { approvals: "Approve requests", stock_check: "Run the store check", draft_requests: "Create requests" };
  const roleName = (role) => ({ Admin: "Administrator", AP: "Accounts payable", Store: "Storekeeper", "Payment Preparer": "Payment preparer" })[role] || role;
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
  const limitLabel = (row, data) => scoped(documents[row.document] || "Approval", [
    UI.compareValues(String(row.max_value ?? ""), "999999999", true) === 0 ? "No limit" : UI.money(row.max_value), row.category && nameAt(data.categories, row.category),
    row.location && nameAt(data.locations, row.location),
  ]);
  const deputyLabel = (row) => scoped(row.to_name || "Name unavailable", [
    row.end_date ? `${UI.date(row.start_date)} to ${UI.date(row.end_date)}` : `From ${UI.date(row.start_date)}`,
  ]);

  // what each job lets a person do, in a line (the Change jobs panel)
  const jobWords = {
    Requester: "Raises purchase requests", Approver: "Approves requests the approval rules send to them",
    Buyer: "Gets quotes, chooses suppliers, issues orders", Operations: "Store, receiving, quality checks and stock",
    Store: "Receives and issues stock", Quality: "Inspects goods and decides holds", Planner: "Production orders and material planning",
    AP: "Enters and matches supplier invoices", Finance: "Approves invoices and payment runs",
    "Payment Preparer": "Prepares payment runs for Finance", Manager: "Approves by the rules and sees every area", Admin: "Sets the company up; another administrator approves",
  };
  const JOB_ORDER = ["Requester", "Approver", "Buyer", "Operations", "Store", "Quality", "Planner", "AP", "Finance", "Payment Preparer", "Manager", "Admin"];
  const rank = (role) => JOB_ORDER.includes(role) ? JOB_ORDER.indexOf(role) : JOB_ORDER.length;
  const inJobOrder = (roles) => [...roles].sort((a, b) => rank(a) - rank(b));
  const jobDescription = (role) => jobWords[role] || "A job set up by this company";
  const heldRoles = (person) => [...new Set(person.roles.map(({ role }) => role))];
  const jobsText = (person) => heldRoles(person).map(roleName).join(", ") || "—";
  const placeText = (person, data) => [...new Set(person.roles.map(({ location }) => location ? nameAt(data.locations, location) : "All places"))].join(", ") || "—";
  /** The jobs this company really uses: any a person holds. The rest are behind "Show all jobs". */
  const companyJobs = (data) => new Set(data.people.flatMap(heldRoles));

  /**
   * What the rules in force say about the jobs ticked together: [conflicts, notes] as the server's sentences. A conflict is a
   * pair of duties the rule never lets one person hold; a note is a pair it allows with a condition. Null when the server's
   * rules did not load, so the screen says nothing rather than guess.
   */
  function dutyCheck(rules, roles) {
    if (!rules) return null;
    const held = new Set(roles.flatMap((role) => rules.duties[role] || []));
    const hits = rules.pairs.filter(({ a, b }) => held.has(a) && held.has(b));
    return { conflicts: hits.filter(({ mode }) => mode === "block"), notes: hits.filter(({ mode }) => mode !== "block") };
  }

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

  /** The jobs of the panel: a tick per job with its place, only the jobs this company uses until "Show all jobs". */
  function jobsList(state, data) {
    const shown = state.order.filter((role) => state.showAll || state.used.has(role) || state.heldBy.has(role));
    const hiddenCount = state.order.length - shown.length;
    const places = [["", "All places"], ...choices(data.locations)];
    const rows = shown.map((role) => {
      const on = state.ticked.has(role);
      const several = state.placeOf.get(role) === null;
      const place = several ? `<span class="sp-job-place cell-muted">${esc(state.heldBy.get(role).map((row) => row.location ? nameAt(data.locations, row.location) : "All places").join(", "))}</span>`
        : `<select class="sp-job-place" data-place="${esc(role)}" aria-label="Place for ${esc(roleName(role))}"${on && !state.readOnly ? "" : " hidden"}>${places.map(([code, name]) =>
          `<option value="${esc(code)}"${code === (state.placeOf.get(role) || "") ? " selected" : ""}>${esc(name)}</option>`).join("")}</select>`;
      return `<div class="sp-job${on ? " is-on" : ""}"><label><input type="checkbox" data-job="${esc(role)}"${on ? " checked" : ""}${state.readOnly ? " disabled" : ""}>
        <span class="sp-job-name">${esc(roleName(role))}<span class="sp-muted">${esc(jobDescription(role))}</span></span></label>${on || several ? place : ""}</div>`;
    }).join("");
    return `<div class="sp-jobs">${rows}</div>${hiddenCount && !state.readOnly ? `<button type="button" class="btn-link sp-more-jobs" data-show-jobs>Show all jobs (${hiddenCount} more)</button>` : ""}`;
  }

  /** The two-person check of the jobs ticked, in the words of the rules in force (the server's `sod_rule` sentences). */
  function checkHtml(rules, roles, name) {
    const check = dutyCheck(rules, roles);
    if (!check) return '<p class="cell-muted">The two-person check is not available.</p>';
    const lines = (list) => list.map(({ words, rule }) => `<span class="sp-muted" title="${esc(rule)}">${esc(words)}</span>`).join("");
    if (check.conflicts.length) {
      return `<div class="sp-check is-conflict"><i class="ti ti-alert-triangle" aria-hidden="true"></i><div><strong>Two-person rule broken.</strong>${lines(check.conflicts)}${lines(check.notes)}</div></div>`;
    }
    return `<div class="sp-check is-ok"><i class="ti ti-circle-check" aria-hidden="true"></i><div><strong>Two-person rule holds.</strong>${
      check.notes.length ? lines(check.notes) : `<span class="sp-muted">${esc(name)} would not hold two duties of one case.</span>`}</div></div>`;
  }

  function showPerson(root, opener, person, data, refresh) {
    const readOnly = me(person);
    const actions = readOnly ? {} : personActions(person, data);
    const keys = Object.keys(actions);
    const heldBy = new Map();
    for (const row of person.roles) heldBy.set(row.role, [...(heldBy.get(row.role) || []), row]);
    const state = {
      readOnly, heldBy, used: companyJobs(data), order: inJobOrder(data.roles), showAll: false, ticked: new Set(heldBy.keys()),
      placeOf: new Map([...heldBy].map(([role, rows]) => [role, rows.length === 1 ? rows[0].location || "" : null])),
    };
    const first = person.name.split(" ")[0];
    const path = `${base}/people/${encodeURIComponent(person.user_id)}`;
    const manager = person.person?.manager_name || nameAt(data.org, person.person?.manager_code);
    const cover = UI.panelRows([
      ["Department", esc(nameAt(data.departments, person.person?.department_code))],
      ["Approval limit", esc(person.limits.map((row) => limitLabel(row, data)).join(" · ")
        || (person.approval_authority?.length ? "By approval rule" : "—"))],
      ["Deputy", esc(person.deputies?.map(deputyLabel).join(" · ") || "—")],
    ]);
    const fold = keys.length ? `<details class="sp-fold" data-other-changes><summary>Other changes</summary><div class="sp-fields">
      ${select("change", "Change", keys.map((key) => [key, actions[key].label]), keys[0])}
      <div class="u-stack" data-person-fields>${actions[keys[0]].fields}</div></div></details>` : "";
    const groups = [
      { label: readOnly ? "Jobs" : "Jobs · tick every job this person does", html: '<div data-jobs-list></div>' },
      { label: "Two-person check", html: '<div data-duty-check></div>' },
      { label: "Approval and cover", html: cover },
    ];
    async function saveJobs(reason) {
      const grants = [];
      const revokes = [];
      for (const role of state.order) {
        const rows = state.heldBy.get(role) || [];
        const place = state.placeOf.get(role);
        if (state.ticked.has(role) && !rows.length) grants.push({ role, location: place || null, department: null });
        else if (!state.ticked.has(role)) revokes.push(...rows);
        else if (rows.length === 1 && place !== null && (rows[0].location || "") !== place) {
          revokes.push(rows[0]);
          grants.push({ role, location: place || null, department: rows[0].department || null });
        }
      }
      if (!grants.length && !revokes.length) return { ok: false, data: { detail: "Tick or untick a job first." } };
      let result = { ok: true, data: {} };
      for (const grant of grants) {
        result = await API.postJSON(`${path}/roles`, { ...grant, reason });
        if (!result.ok) return result;
      }
      for (const row of revokes) {
        result = await remove(`${path}/roles/${encodeURIComponent(row.id)}`, reason);
        if (!result.ok) return result;
      }
      return result;
    }
    const header = { title: person.name, subtitle: `${esc(person.email || "")}${manager && manager !== "—" ? ` · manager ${esc(manager)}` : ""}`,
      status: UI.statusChip(loginStatus(person), loginStatus(person) === "Active" ? "approved" : "draft") };
    if (readOnly) {
      const panel = UI.openPreview(root, { id: "configuration-editor", ...header, groups: groups.slice(0, 1).concat(groups.slice(2)),
        footer: '<button type="button" class="btn" data-panel-cancel>Close</button>' }, { opener });
      panel.querySelector("[data-jobs-list]").innerHTML = jobsList(state, data);
      return;
    }
    const panel = ConfigUI.open(root, {
      ...header, opener, onSaved: refresh, groups, fields: fold, action: "Save jobs", success: "Saved",
      submit: (values, form) => form.querySelector("[data-other-changes]").open && keys.length
        ? actions[values.change].submit(values) : saveJobs(values.reason),
    });
    if (!panel) return;
    const jobs = panel.querySelector("[data-jobs-list]");
    const check = panel.querySelector("[data-duty-check]");
    const primary = panel.querySelector("[data-panel-primary]");
    const drawJobs = () => { jobs.innerHTML = jobsList(state, data); };
    const drawCheck = () => { check.innerHTML = checkHtml(data.dutyRules, [...state.ticked], first); };
    drawJobs();
    drawCheck();
    jobs.addEventListener("change", ({ target }) => {
      if (target.dataset.job) {
        if (target.checked) state.ticked.add(target.dataset.job); else state.ticked.delete(target.dataset.job);
        drawJobs();
        drawCheck();
        jobs.querySelector(`[data-job="${CSS.escape(target.dataset.job)}"]`)?.focus();
      } else if (target.dataset.place) state.placeOf.set(target.dataset.place, target.value);
    });
    jobs.addEventListener("click", ({ target }) => {
      if (!target.closest("[data-show-jobs]")) return;
      state.showAll = true;
      drawJobs();
    });
    if (!keys.length) return;
    const sync = bindPersonFields(panel, person);
    const form = panel.querySelector("form");
    const other = form.querySelector("[data-other-changes]");
    // while "Other changes" is folded its fields do not count: a required one there must not stop Save jobs
    const lock = () => other.querySelectorAll("input, select, textarea").forEach((field) => { field.disabled = !other.open; });
    const label = () => {
      lock();
      primary.textContent = other.open ? actions[form.elements.change.value].label : "Save jobs";
    };
    other.addEventListener("toggle", label);
    form.elements.change.addEventListener("change", () => {
      panel.querySelector("[data-person-fields]").innerHTML = actions[form.elements.change.value].fields;
      sync();
      label();
    });
    lock();
  }

  function peopleRows(data) {
    return data.people.map((person) => {
      const manager = person.person?.manager_name || nameAt(data.org, person.person?.manager_code);
      const limits = person.limits.map((row) => limitLabel(row, data)).join("; ");
      const status = loginStatus(person);
      return {
        key: person.user_id, values: { name: person.name, status, manager },
        cells: {
          name: `<span title="${esc(person.email || "")}">${UI.recordButton(person.name)}</span>`,
          jobs: UI.tableText(jobsText(person)), place: UI.tableText(placeText(person, data)),
          limits: UI.tableText(limits || (person.approval_authority?.length ? "By approval rule" : "—")),
          manager: UI.tableText(manager),
          status: UI.statusChip(status, status === "Active" ? "approved" : "draft", { act: status !== "Active" }),
          actions: UI.nextStep(me(person) ? "View" : "Change", { data: { rowOpen: "" }, aria: `${me(person) ? "View" : "Change jobs of"} ${person.name}` }),
        },
      };
    });
  }

  /** The active people whose jobs together hold two duties the rules in force never let one person hold (none for a company
   * whose rules allow its pairs): [{ name, words }] in the server's sentences. */
  function realConflicts(people, rules) {
    return people.filter((person) => person.active).flatMap((person) => {
      const check = dutyCheck(rules, heldRoles(person));
      return check?.conflicts.length ? [{ name: person.name, words: check.conflicts.map(({ words }) => words).join(" ") }] : [];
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

  function drawPeople(host, data, history, refresh, page) {
    const people = [...data.people].sort((a, b) => a.name.localeCompare(b.name));
    const rows = peopleRows({ ...data, people });
    const columns = [
      { key: "name", label: "Person" }, { key: "jobs", label: "Jobs", width: 170 }, { key: "place", label: "Place", width: 150 },
      { key: "limits", label: "Approval limit", width: 128 }, { key: "manager", label: "Manager", width: 116 },
      { key: "status", label: "Login", type: "status", width: 80 }, UI.nextStepColumn(),
    ];
    const query = host.querySelector('[name="search"]')?.value || "";
    const jobFilter = host.querySelector('[name="job"]')?.value || "";
    const historyFor = host.querySelector('[name="person_history"]')?.value || people[0]?.user_id;
    const conflicts = realConflicts(people, data.dutyRules);
    const jobs = [...companyJobs({ people })];
    host.innerHTML = `<div class="u-stack">
      ${conflicts.length ? UI.callout("warning", "Two-person rule", conflicts.map(({ name, words }) => `${esc(name)}: ${esc(words)}`).join(" ")) : ""}
      <form data-people-filter>${UI.listToolbar({
        chips: '<div data-people-chips></div>',
        extra: `<select name="job" aria-label="Job">${[["", "Job: All"], ...jobs.map((role) => [role, `Job: ${roleName(role)}`])].map(([key, text]) =>
          `<option value="${esc(key)}"${key === jobFilter ? " selected" : ""}>${esc(text)}</option>`).join("")}</select>`,
        search: `<label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search people</span>
          <input type="search" name="search" placeholder="Name or email" value="${esc(query)}" autocomplete="off"></label>`,
      }).replace("suite-list-toolbar", "suite-list-toolbar is-flat")}</form>
      <section class="card">${UI.dataTable({ label: "Users and roles", columns, rows, open: true, worklist: true, empty: "No people found" })}</section>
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
    const filter = ({ search, job }) => {
      const text = search.trim().toLowerCase();
      for (const row of tableHost.querySelectorAll("tbody tr")) {
        const person = people.find((item) => String(item.user_id) === row.dataset.rowKey);
        row.hidden = Boolean((job && !person?.roles.some(({ role }) => role === job))
          || (category === "inactive" && person?.active) || (category !== "inactive" && category !== "all" && !person?.active)
          || (category === "setup" && !["Invited", "Expired"].includes(loginStatus(person)))
          || (category === "approvers" && !person?.approval_authority?.length)
          || (text && !`${row.textContent} ${person?.email || ""}`.toLowerCase().includes(text)));
      }
      table.refresh();
    };
    UI.bindFilters(searchForm, { onChange: filter });
    const chips = host.querySelector("[data-people-chips]");
    const drawChips = () => {
      chips.innerHTML = UI.filterChips({ label: "People", allFirst: true, items: [
        { key: "all", label: "All", count: people.length, active: category === "all" },
        { key: "active", label: "Active", count: people.filter((person) => person.active).length, active: category === "active" },
        { key: "setup", label: "Awaiting setup", count: people.filter((person) => person.active && ["Invited", "Expired"].includes(loginStatus(person))).length, active: category === "setup" },
        { key: "approvers", label: "Approvers", count: people.filter((person) => person.active && person.approval_authority?.length).length,
          active: category === "approvers" },
        { key: "inactive", label: "Inactive", count: people.filter((person) => !person.active).length, active: category === "inactive" },
      ] });
    };
    UI.bindFilterChips(chips, (key) => {
      category = key;
      filter(Object.fromEntries(new FormData(searchForm)));
      drawChips();
      chips.querySelector(`[data-filter-key="${key}"]`)?.focus();
    });
    drawChips();
    filter({ search: query, job: jobFilter });
    const add = page.querySelector("[data-add-person]");
    add.disabled = false; // the buttons of the header work once the people are here
    add.onclick = (event) => showAdd(host, event.currentTarget, data, refresh);
    const upload = host.closest('[data-people-section]').querySelector("[data-people-upload-host]");
    const uploadButton = page.querySelector("[data-upload-people]");
    uploadButton.disabled = false;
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
    root.innerHTML = ConfigUI.header("Users and roles", `<button type="button" class="btn" data-upload-people aria-expanded="false" disabled>Upload people</button>
      <button type="button" class="btn btn-primary" data-add-person disabled>Add person</button>`) + UI.tabs("configurationPeople", [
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
      const rulesRequest = section === "people" ? API.getJSON(`${base}/duty-rules`).catch(() => null) : null;
      const [data, history, invites, rules] = await Promise.all([API.getJSON(`${base}/${section}`), historyRequest, inviteRequest, rulesRequest]);
      if (invites) {
        data.people = data.people.map((person) => ({ ...person, inviteStatus: invites[person.user_id] }));
      }
      data.dutyRules = rules;
      if (host.isConnected) draw(host, data, history, () => load(section, draw, host), root);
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

  return { render, showAdd, dutyCheck, realConflicts, checkHtml, jobsText, placeText, companyJobs };
})();

function renderConfigurationPeople(root) {
  return ConfigurationPeople.render(root);
}
