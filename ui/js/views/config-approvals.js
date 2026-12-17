/* Approval bands, approver assignments and the configured chain for an example document. */
const ConfigurationApprovalsView = (() => {
  const F = ConfigRuleForm;
  const { esc, button, step, grid, input, select, table } = F;
  const rulesPath = "/api/setup/approval-rules";
  const approversPath = "/api/setup/approvers";
  const decisionPath = "/api/admin/rules";
  const documents = {
    request: "Purchase requests", po: "Purchase orders", invoice: "Bills", non_po_invoice: "Bills without an order",
    po_amendment: "Order changes", price_variance: "Price variances", payment_run: "Payment runs",
    supplier_activation: "Supplier activation", short_close: "Short closes", forward_buy: "Forward buys",
  };
  const dimensions = { category: "Category", department: "Department", location: "Location", spend_type: "Spend type" };
  const spend = { ANY: "All spend", opex: "Running costs", capex: "Capital spend" };
  const sources = {
    requester_manager: "Requester’s manager", department_head: "Department head", department_head_of: "Named department head",
    designation: "Designation", location_head: "Delivery location head",
  };
  const buyerBand = (row) => row?.document === "po" && row.chain.length === 1 && row.chain[0] === "buyer";
  const chainText = (row) => buyerBand(row) ? "Buyer band" : row.chain[0] === "auto" ? "Automatic approval" :
    (row.adds ? "Add " : "") + row.chain.map(F.words).join(" → ");
  const band = (row) => row.max_pct == null ? row.band : `${row.band} and up to ${formatQty(row.max_pct)}%`;
  const percentageBand = (doc) => ["po_amendment", "price_variance"].includes(doc);
  const docName = (code) => documents[code] || F.words(code);
  const docOptions = (data) => [...new Set(["request", "po", "invoice", ...data.documents])].map((key) => [key, docName(key)]);
  const nameOptions = (rows, any, title) => [[any, title], ...F.options(rows)];
  const scopeName = (data, row) => [
    row.category && row.category !== "ANY" ? F.label(data.categories, row.category, "Former category") : "All categories",
    row.department && row.department !== "ANY" ? F.label(data.departments, row.department, "Former department") : "All departments",
    row.location && row.location !== "ANY" ? F.label(data.locations, row.location, "Former location") : "All locations",
    spend[row.spend_type] || F.words(row.spend_type),
  ].join(" · ");

  function scopeFields(data, row = {}, preview = false) {
    const any = preview ? "" : "ANY";
    const name = (key) => preview ? key : `${key}_code`;
    return [
      select(name("category"), "Category", nameOptions(data.categories, any, "All categories"), row.category || any),
      select(name("department"), "Department", nameOptions(data.departments, any, "All departments"), row.department || any),
      select(name("location"), "Location", nameOptions(data.locations, any, "All locations"), row.location || any),
      select("spend_type", "Spend type", Object.entries(spend), row.spend_type || "opex"),
    ].join("");
  }

  function orderedEditor(form, host, items, names, { available = [], addText = "Add role", remove = false, markDirty }) {
    function draw(focus) {
      host.innerHTML = `<ol class="suite-timeline">${items.map((key, i) => `<li><strong>${esc(names(key))}</strong>
        <div class="btn-row"><button class="btn btn-sm" type="button" data-move="${i}"${i === 0 ? " disabled" : ""} aria-label="Move ${esc(names(key))} earlier">Earlier</button>
        ${remove ? `<button class="btn btn-sm" type="button" data-remove="${i}" aria-label="Remove ${esc(names(key))}">Remove</button>` : ""}</div></li>`).join("")}</ol>
        ${remove ? select("next_role", addText, [["", "Choose a role"], ...available.filter((key) => !items.includes(key)).map((key) => [key, names(key)])]) : ""}`;
      if (focus !== undefined) {
        const target = host.querySelector(`[data-move="${focus}"]:not(:disabled), [data-remove="${focus}"], select, [data-move]:not(:disabled)`);
        (target || form.elements.namedItem("reason"))?.focus();
      }
    }
    host.onchange = (event) => {
      if (event.target.name !== "next_role" || !event.target.value) return;
      items.push(event.target.value);
      markDirty();
      draw(items.length - 1);
    };
    host.onclick = (event) => {
      const control = event.target.closest("[data-move], [data-remove]");
      if (!control) return;
      const i = Number(control.dataset.move ?? control.dataset.remove);
      if (control.dataset.move !== undefined) [items[i - 1], items[i]] = [items[i], items[i - 1]];
      else items.splice(i, 1);
      markDirty();
      draw(control.dataset.move !== undefined ? i - 1 : Math.min(i, items.length - 1));
    };
    draw();
  }

  function changeRule(host, opener, data, row, doc, refresh) {
    const mode = buyerBand(row) ? "buyer" : row?.chain[0] === "auto" ? "auto" : row?.adds ? "add" : "replace";
    const roles = ["auto", "buyer"].includes(mode) ? [] : [...(row?.chain || [])];
    const latest = data.rules.filter((item) => item.rule_code === row?.rule_code).at(-1);
    F.open(host, opener, {
      title: row ? "Change approval rule" : "Add approval rule", version: true, minDate: latest?.effective_from, refresh,
      subtitle: row ? esc(`${docName(row.document)} · ${band(row)} · ${scopeName(data, row)}`) : esc(docName(doc)),
      status: row?.in_force ? UI.pill("In force", "done", { dot: false }) : "",
      fields: grid(select("document", "Document", docOptions(data), row?.document || doc, { locked: !!row }) +
        input("min_value", "From (₹)", row?.min_value, { kind: "inr", required: true }) +
        input("max_value", "Up to (₹)", row?.max_value, { kind: "inr", required: true }) +
        `<div data-approval-percentage>${input("max_pct", "Percentage cap (%)", row?.max_pct, { kind: "pct" })}</div>` +
        scopeFields(data, row)) +
        UI.formSection("Approvers", '<div data-rule-mode></div><div data-chain></div>'),
      bind(form, markDirty) {
        const chain = form.querySelector("[data-chain]");
        const modeField = form.querySelector("[data-rule-mode]");
        const updateMode = (value) => {
          const options = [["replace", "Set the chain"], ["add", "Add to the chain"], ["auto", "Approve automatically"]];
          if (form.elements.document.value === "po") options.push(["buyer", "Buyer band"]);
          modeField.innerHTML = select("mode", "Rule action", options, value);
          const updateChain = () => {
            const doc = form.elements.document.value;
            const auto = form.elements.mode.value === "auto";
            chain.hidden = auto || form.elements.mode.value === "buyer";
            const cap = form.elements.max_pct;
            cap.disabled = !percentageBand(doc) || (doc === "po_amendment" && !auto);
            cap.required = doc === "po_amendment" && auto;
            form.querySelector("[data-approval-percentage]").hidden = cap.disabled;
          };
          form.elements.mode.onchange = updateChain;
          updateChain();
        };
        orderedEditor(form, chain, roles, F.words, { available: data.roles, remove: true, markDirty });
        form.elements.document.onchange = () => updateMode(form.elements.mode.value);
        updateMode(mode);
      },
      save({ mode, next_role, max_pct, ...values }) {
        const noChain = ["auto", "buyer"].includes(mode);
        if (!noChain && !roles.length) return { ok: false, data: { detail: [{ loc: ["next_role"], msg: "Add at least one approver." }] } };
        return F.write(rulesPath, "POST", {
          ...values, document: row?.document || values.document, rule_code: row?.rule_code || null,
          max_pct: F.nullable(max_pct),
          approver_chain: noChain ? mode : `${mode === "add" ? "+" : ""}${roles.join(">")}`,
        });
      },
    });
  }

  function changePrecedence(host, opener, data, refresh) {
    const order = [...(data.precedence.length ? data.precedence : Object.keys(dimensions))];
    F.open(host, opener, {
      title: "Change precedence", subtitle: "Which rule wins when two overlap", fields: '<div data-precedence-editor></div>', refresh,
      bind(form, markDirty) {
        orderedEditor(form, form.querySelector("[data-precedence-editor]"), order, (key) => dimensions[key], { markDirty });
      },
      save: ({ reason }) => F.write(`${rulesPath}/precedence`, "PUT", { order, reason }),
    });
  }

  function rulesPanel(panel, host, data, state, refresh) {
    const renderRows = () => {
      panel.querySelector("[data-approval-documents]").innerHTML = UI.filterChips({
        label: "Approval document", items: docOptions(data).map(([key, label]) => ({
          key, label, active: state.document === key,
        })),
      });
      const versionRows = data.rules.filter((row) => row.document === state.document);
      const byKey = new Map((data.ruleHistory || []).map((record) => [record.key, record]));
      const current = versionRows.filter((row) => row.in_force).sort((a, b) => UI.compareValues(a.min_value, b.min_value, true) || a.id - b.id);
      const latest = current.slice().sort((a, b) => b.effective_from.localeCompare(a.effective_from) || b.version - a.version)[0];
      const version = latest && byKey.get(`${latest.rule_code}:v${latest.version}`);
      panel.querySelector("[data-approval-version]").textContent = latest ?
        `Latest active rule version ${latest.version} · From ${UI.date(latest.effective_from)}${version?.by_name ? " · " + version.by_name : ""}`
        : "No data yet";
      const history = versionRows.slice().reverse().map((row) => {
        const change = byKey.get(`${row.rule_code}:v${row.version}`);
        const status = row.in_force ? "In force" : row.effective_from > businessToday() &&
          (!row.effective_to || row.effective_to >= row.effective_from) ? "Scheduled" : "Earlier";
        return {
          version: `${row.version} · ${status}`, scope: esc(scopeName(data, row)), band: esc(band(row)), chain: esc(chainText(row)),
          dates: esc(UI.date(row.effective_from)), actor: esc(change ? UI.person(change.by_user, change.by_name, "Administrator") : "—"),
          when: esc(UI.dateTime(change?.at)), reason: esc(change?.reason || "—"),
          actions: status === "Scheduled" ? step("rule", "Change", row.id, `Change scheduled rule for ${band(row)}`) : "",
        };
      });
      panel.querySelector("[data-approval-rows]").innerHTML = table("Approval rules in force", [
        ["band", "Value band", true], ["scope", "Applies to"], ["chain", "Approvers in order"], ["from", "In force from", false, "date"], ["actions", ""],
      ], current.map((row) => ({
        band: esc(band(row)), scope: esc(scopeName(data, row)), chain: row.adds ? UI.pill("Adds", "info") + " " + esc(chainText(row))
          : esc(chainText(row)), from: esc(UI.date(row.effective_from)),
        actions: step("rule", "Change", row.id, `Change rule for ${band(row)}`),
      })), "No rules in force");
      panel.querySelector("[data-approval-history]").innerHTML = F.history(table("Versions and changes", [
        ["version", "Version"], ["band", "Value band", true], ["scope", "Applies to"], ["chain", "Approvers"],
        ["dates", "From", false, "date"], ["actor", "Changed by"], ["when", "Changed on", false, "date"], ["reason", "Reason"], ["actions", ""],
      ], history, "No versions"));
    };
    panel.innerHTML = `<div class="control-columns"><div>${UI.card({ title: "Rules in force", actions: button("add", "Add rule", "", true),
      body: `<div data-approval-documents></div><form data-approval-filter class="btn-row" hidden>${UI.filterSelect({ label: "Document", name: "document",
        options: docOptions(data), value: state.document })}</form><p data-approval-version class="cell-muted"></p><div data-approval-rows></div>` })}</div>
      <aside class="u-stack">${UI.card({ title: "Rule precedence", actions: button("precedence", "Change"),
        body: `<p>${esc(data.precedence.map((key) => dimensions[key]).join(" → ") || "Precedence needs attention")}</p>${
          data.precedenceHistory === null ? F.historyUnavailable() : F.changes(data.precedenceHistory,
            (row) => row.new_value?.value?.split(">").map((key) => dimensions[key]).filter(Boolean).join(" → "))}` })}
        ${UI.card({ title: "History", body: '<div data-approval-history></div>' })}
        <div data-inline-approval-test></div>
      </aside></div>` + (data.problems.length ? UI.callout("warning", "Rules need attention", `<ul>${data.problems.map((problem) => `<li>${esc(UI.displayText(problem))}</li>`).join("")}</ul>`) : "");
    const filter = panel.querySelector("[data-approval-filter]");
    const documents = panel.querySelector("[data-approval-documents]");
    const inline = panel.querySelector("[data-inline-approval-test]");
    testerPanel(inline, data, { ...state, example: {} });
    UI.bindFilters(filter, { onChange: ({ document }) => {
      state.document = document;
      renderRows();
      testerPanel(inline, data, { ...state, example: {} });
    } });
    UI.bindFilterChips(documents, (key) => {
      filter.elements.document.value = key;
      filter.elements.document.dispatchEvent(new Event("change", { bubbles: true }));
    });
    renderRows();
    panel.onclick = (event) => {
      const opener = event.target.closest("[data-config-action]");
      if (!opener) return;
      if (opener.dataset.configAction === "precedence") changePrecedence(host, opener, data, refresh);
      else changeRule(host, opener, data, data.rules.find((row) => String(row.id) === opener.dataset.key), state.document, refresh);
    };
  }

  function approverDescription(data, row) {
    if (row.source === "department_head_of") {
      const dept = data.departments.find((item) => item.code === row.value);
      return [dept?.name || "Former department", F.label(data.people, dept?.head_user, "Head unassigned")].join(" · ");
    }
    if (row.source === "designation") {
      const people = data.people.filter((person) => person.designation === row.value).map((person) => person.name);
      return [row.value, people.join(", ") || "Unassigned"].filter(Boolean).join(" · ");
    }
    return "—";
  }

  function changeApprover(host, opener, data, row, remove, refresh) {
    F.open(host, opener, {
      title: remove ? "Remove approver role" : row ? "Change approver" : "Add approver role",
      subtitle: row ? esc(F.words(row.role)) : "",
      footerExtra: row && !remove && !row.in_use ? '<button type="button" class="btn btn-danger" data-remove-approver>Remove role</button>' : "",
      fields: remove ? `<p>${esc(F.words(row.role))}</p>` : grid(
        (row ? `<strong>${esc(F.words(row.role))}</strong>` : input("role", "Role name", "", { required: true })) +
        select("source", "Assigned by", data.sources.map((key) => [key, sources[key]]), row?.source || "designation") +
        '<div data-approver-value></div>'),
      submit: remove ? "Remove role" : "Save change", refresh,
      bind(form) {
        if (remove) return;
        const target = form.querySelector("[data-approver-value]");
        const draw = (value) => {
          const source = form.elements.source.value;
          target.innerHTML = source === "designation" ? select("value", "Designation", [
            ["", "Choose a designation"], ...data.designations.map((name) => [name, name]),
          ], value, { required: true }) : source === "department_head_of" ? select("value", "Department",
            nameOptions(data.departments, "", "Choose a department"), value, { required: true }) : "";
        };
        form.elements.source.onchange = () => draw("");
        draw(row?.value);
      },
      save({ role, source, value, reason }) {
        const key = row?.role || role.trim().toLowerCase().replace(/\s+/g, "_");
        if (!key) return { ok: false, data: { detail: [{ loc: ["role"], msg: "Enter a role name." }] } };
        if (!row && data.approvers.some((item) => item.role === key)) {
          return { ok: false, data: { detail: [{ loc: ["role"], msg: "This role already exists. Use Change on its row." }] } };
        }
        return F.write(`${approversPath}/${encodeURIComponent(key)}`, remove ? "DELETE" : "PUT", { source, value: F.nullable(value), reason });
      },
    });
  }

  function approversPanel(panel, host, data, refresh) {
    panel.innerHTML = UI.card({ title: "Approver roles", actions: button("add", "Add role", "", true), body:
      table("Approver roles", [["role", "Role"], ["source", "Assigned by"], ["people", "People"], ["status", "Used in rules", false, "status"], ["actions", ""]],
        data.approvers.map((row) => ({
          role: esc(F.words(row.role)), source: esc(sources[row.source] || F.words(row.source)), people: esc(approverDescription(data, row)),
          status: row.in_use ? "Yes" : "No", actions: step("change", "Change", row.role, `Change ${F.words(row.role)}`),
        })), "No approver roles") + (data.approverHistory === null ? F.historyUnavailable() : F.changes(data.approverHistory,
          (row) => `${F.words(row.key)} · ${row.new_value ? sources[row.new_value.source] || "Assignment changed" : "Removed"}`)),
    });
    panel.onclick = (event) => {
      const opener = event.target.closest("[data-config-action]");
      if (opener) changeApprover(host, opener, data, data.approvers.find((row) => row.role === opener.dataset.key),
        opener.dataset.configAction === "remove", refresh);
    };
  }

  function testerPanel(panel, data, state) {
    panel.innerHTML = UI.card({ title: "Who would approve this?", body: `<form novalidate aria-label="Approval example">${grid(
      select("document", "Document", docOptions(data), state.example.document || state.document) + input("value", "Value (₹)", state.example.value, { kind: "inr", required: true }) +
      scopeFields(data, state.example, true) + select("requester", "Requester", nameOptions(data.people, "", "No requester"), state.example.requester))}</form>
      <div class="suite-form-section" data-preview role="status" aria-live="polite"></div>` });
    const form = panel.querySelector("form");
    const remember = () => { state.example = Object.fromEntries(new FormData(form)); };
    form.addEventListener("input", remember);
    form.addEventListener("change", remember);
    F.preview(form, panel.querySelector("[data-preview]"), `${rulesPath}/preview`, (result) => {
      if (result.automatic) {
        const label = form.elements.document.value === "po" ? "Touchless checks apply"
          : result.max_pct == null ? "Automatic approval" : `Automatic within ${formatQty(result.max_pct)}% of the order`;
        return `<strong>${esc(label)}</strong>`;
      }
      return `<strong>Configured chain</strong>${UI.timeline(result.steps.map((step) => ({
        title: step.deputy || step.approver || "Unassigned", detail: `${F.words(step.role)}${step.deputy ? ` · Deputy for ${step.approver}` : ""}`,
      })))}`;
    });
  }

  const decisionName = (key) => F.words(key.replaceAll(".", " "));
  const decisionNodes = (version) => version?.jdm?.nodes?.filter((node) => node.type === "decisionTableNode") || [];
  const columnsOf = (node) => [...node.content.inputs, ...node.content.outputs];

  function decisionRows(version) {
    const nodes = decisionNodes(version);
    if (!nodes.length) return UI.emptyState({ title: version ? "No rule rows" : "No version in force", compact: true });
    return nodes.map((node) => {
      const columns = columnsOf(node);
      const headings = columns.map((column) => [column.id, decisionName(column.name || column.field || "Condition")]);
      return UI.formSection(decisionName(node.name), table("Decision rows", headings, node.content.rules.map((row) =>
        Object.fromEntries(columns.map(({ id }) => [id, esc(row[id] || "—")]))), "No rule rows"));
    }).join("");
  }

  function bindDecisionRows(form, version, markDirty) {
    const host = form.querySelector("[data-decision-editor]");
    const nodes = decisionNodes(version);
    function draw(focus) {
      host.innerHTML = nodes.map((node, i) => UI.formSection(decisionName(node.name), node.content.rules.map((row, n) =>
        `<fieldset class="suite-form-section" data-decision-node="${i}" data-decision-row="${n}"><legend>Row ${n + 1}</legend>${grid(
          columnsOf(node).map((column, c) => input(`${i}-${n}-${c}`, decisionName(column.name || column.field || "Condition"), row[column.id])).join(""))}
          <div class="btn-row"><button type="button" class="btn btn-sm" data-decision-move${n === 0 ? " disabled" : ""}>Earlier</button>
          <button type="button" class="btn btn-sm" data-decision-remove>Remove row</button></div></fieldset>`).join("") +
        `<button type="button" class="btn btn-sm" data-decision-add="${i}">Add row</button>`)).join("");
      if (focus) {
        const [i, n, action] = focus;
        const target = host.querySelector(`[data-decision-node="${i}"][data-decision-row="${n}"]`);
        (target?.querySelector(action) || target?.querySelector("input") || host.querySelector(`[data-decision-add="${i}"]`))?.focus();
      }
    }
    host.oninput = (event) => {
      const [i, n, c] = event.target.name.split("-").map(Number);
      const node = nodes[i];
      node.content.rules[n][columnsOf(node)[c].id] = event.target.value;
    };
    host.onclick = (event) => {
      const btn = event.target.closest("[data-decision-add], [data-decision-move], [data-decision-remove]");
      if (!btn) return;
      const context = btn.closest("[data-decision-row]")?.dataset;
      const i = Number(btn.dataset.decisionAdd ?? context.decisionNode);
      const rows = nodes[i].content.rules;
      markDirty();
      if (!context) {
        rows.push({ _id: globalThis.crypto.randomUUID(), ...Object.fromEntries(columnsOf(nodes[i]).map(({ id }) => [id, ""])) });
        draw([i, rows.length - 1, "input"]);
        return;
      }
      const n = Number(context.decisionRow);
      if (btn.hasAttribute("data-decision-move")) {
        [rows[n - 1], rows[n]] = [rows[n], rows[n - 1]];
        draw([i, n - 1, "[data-decision-move]:not(:disabled)"]);
      } else {
        rows.splice(n, 1);
        draw([i, Math.min(n, rows.length - 1), "[data-decision-remove]"]);
      }
    };
    draw();
  }

  function changeDecision(host, opener, key, start, refresh) {
    const edited = structuredClone(start);
    F.open(host, opener, {
      title: `Change ${decisionName(key)}`, version: true, currentDateOnly: true,
      fields: '<div data-decision-editor></div>', refresh,
      bind: (form, markDirty) => bindDecisionRows(form, edited, markDirty),
      save: ({ effective_from, reason }) => F.write(`${decisionPath}/${encodeURIComponent(key)}/publish`, "POST", {
        jdm: edited.jdm, base_jdm: start.jdm, base_version: start.version, effective_from, reason,
      }),
    });
  }

  async function decisionTables(panel, host) {
    try {
      const list = await API.getJSON(decisionPath);
      if (!panel.isConnected) return;
      if (!list.length) { panel.innerHTML = UI.emptyState({ title: "No decision tables", compact: true }); return; }
      panel.innerHTML = UI.card({ title: "Decision tables", body: `<form class="btn-row">${UI.filterSelect({ label: "Table",
        name: "table", options: list.map(({ key }) => [key, decisionName(key)]), value: list[0].key })}</form><div data-decision-version></div>` });
      const form = panel.querySelector("form");
      const results = panel.querySelector("[data-decision-version]");
      async function load(key, isCurrent = () => results.isConnected && form.elements.table.value === key) {
        results.innerHTML = UI.skeletonRows(3, "Loading decision table");
        results.onclick = null;
        try {
          const versions = await API.getJSON(`${decisionPath}/${encodeURIComponent(key)}`);
          if (!isCurrent()) return;
          const live = versions.find((row) => row.status === "published");
          const start = versions.find((row) => row.status === "draft") || live;
          const summary = live ? `Version ${live.version} in force` : "No version in force";
          results.innerHTML = `<div class="suite-form-section"><div class="btn-row"><strong>${esc(summary)}</strong>${
            decisionNodes(start).length ? button("decision", "Change", "", true) : ""}</div>${live ? decisionRows(live) : ""}</div>${
            F.history(table("Decision table versions", [["version", "Version"], ["by", "Changed by"], ["date", "Changed on"], ["reason", "Reason"]],
              versions.map((row) => ({
                version: `${row.version} · ${row.status === "published" ? "In force" : row.status === "draft" ? "Draft" : "Earlier"}`,
                by: esc(UI.person(row.created_by, row.name, "Administrator")), date: esc(UI.dateTime(row.published_at || row.created_at)),
                reason: esc(row.note || "—"),
              })), "No versions"))}`;
          results.onclick = (event) => {
            const opener = event.target.closest('[data-config-action="decision"]');
            if (opener) changeDecision(host, opener, key, start, () => load(key));
          };
        } catch (error) {
          if (isCurrent()) results.innerHTML = UI.errorState({ title: "Decision table unavailable", text: error.detail || "Choose a table to try again." });
        }
      }
      UI.bindFilters(form, { panel: results, onChange: ({ table: key }, { isCurrent }) => load(key, isCurrent) });
      await load(list[0].key);
    } catch (error) {
      if (panel.isConnected) panel.innerHTML = error.status === 403 ? UI.noAccess({ error, what: "decision tables" }) :
        UI.errorState({ title: "Decision tables unavailable", text: error.detail || "Reload to try again." });
    }
  }

  async function render(container) {
    if (!Auth.can("admin.rules")) { container.innerHTML = UI.noAccess({ what: "approval configuration" }); return; }
    container.innerHTML = ConfigUI.header("Approval rules") + `<div data-config-approvals>${UI.tabs("config-approval-tabs", [
      ["rules", "Approval rules"], ["approvers", "Approvers"], ["tester", "Test approvals"], ["tables", "Decision tables"],
    ].map(([key, label]) => ({ key, label, html: `<div data-approval-panel="${key}">${UI.skeletonRows(3, `Loading ${label.toLowerCase()}`)}</div>` })), "rules")}</div>`;
    const host = container.querySelector("[data-config-approvals]");
    const panels = Object.fromEntries([...host.querySelectorAll("[data-approval-panel]")].map((panel) => [panel.dataset.approvalPanel, panel]));
    const state = { document: "request", example: {} };
    async function refresh() {
      try {
        const [rules, people, ruleHistory, approverHistory, policies] = await Promise.all([
          API.getJSON(rulesPath), API.getJSON(approversPath), F.readChanges("approval_rule"),
          F.readChanges("approver_role"), F.readChanges("policy", "approval_precedence"),
        ]);
        if (!host.isConnected) return;
        const { roles: approvers, ...lookups } = people;
        const data = { ...rules, ...lookups, approvers, ruleHistory, approverHistory, precedenceHistory: policies };
        rulesPanel(panels.rules, host, data, state, refresh);
        approversPanel(panels.approvers, host, data, refresh);
        testerPanel(panels.tester, data, state);
      } catch (error) {
        if (host.isConnected) [panels.rules, panels.approvers, panels.tester].forEach((panel) => {
          panel.innerHTML = error.status === 403 ? UI.noAccess({ error, what: "approval configuration" }) :
            UI.errorState({ title: "Approval configuration unavailable", text: error.detail || "Reload to try again." });
        });
      }
    }
    await Promise.all([refresh(), decisionTables(panels.tables, host)]);
  }

  return { render };
})();

Router.register("configuration-approvals", ConfigurationApprovalsView);
