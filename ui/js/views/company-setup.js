/** Company setup (the onboarding steps, open again at any time) uses the same readiness checks as go-live. */
const CompanySetupView = {
  steps: [
    { key: "company", label: "Company profile", help: "Add the company profile, tax registrations and payment bank account.",
      kind: "company", checks: ["company_bank"], review: ["Edit company profile", "#/configuration/company"] },
    { key: "places", label: "Places", help: "Load your locations and mark the ones that hold stock. You can leave heads blank and assign them after adding people.",
      kind: "location", preview: "places" },
    { key: "people", label: "People and roles", help: "Upload or invite your team and assign their roles. You can keep working while they accept.",
      kind: "org_user", review: ["Manage people and roles", "#/configuration/people-roles"] },
    { key: "rules", label: "Approval rules and roles", help: "Set approval limits and map the roles in each rule to the people who can approve.",
      kind: "approval_rule", checks: ["approvers", "approval_bands", "non_po_rules", "payment_payers"],
      review: ["Manage approval rules", "#/configuration/approvals"] },
    { key: "items", label: "Items", help: "Load the items you buy or make, then review their planning settings.",
      kind: "item", preview: "items" },
    { key: "boms", label: "Bills of materials", help: "Load assemblies and components after the item master.",
      kind: "bom", preview: "boms" },
    { key: "stock", label: "Opening stock", help: "Load starting quantities for each item and stock location after loading the items.",
      kind: "stock_opening", preview: "stock", checks: ["stock_position"] },
    { key: "suppliers", label: "Suppliers", help: "Load suppliers after setting up the people who will check and activate them.",
      kind: "supplier", preview: "suppliers" },
    { key: "supplier-checks", label: "Supplier checks", help: "Check identities and documents before activation. Finance checks bank accounts before payment." },
    { key: "contracts", label: "Contracts and prices", help: "After loading suppliers, add contracts and agreed prices if you use them.",
      kind: "contract", preview: "contracts", optional: true },
  ],

  previews: {
    places: { code: "Code", name: "Location", city: "City", is_stock_location: "Holds stock" },
    items: { code: "Code", name: "Item", base_uom: "Unit", make_or_buy: "Make or buy" },
    boms: { parent_item_code: "Assembly", version: "Version", line_no: "Line", component_item_code: "Component", qty_per: "Quantity per", uom: "Unit" },
    stock: { item_code: "Item", location_code: "Location", qty: "Opening quantity", as_of: "As of" },
    suppliers: { code: "Code", legal_name: "Supplier", status: "Status", identity_checked: "Identity checked" },
    contracts: { code: "Code", supplier_code: "Supplier", status: "Status" },
    planning: { item: "Item", location: "Location", reorder_policy: "Reorder policy", reorder_point: "Reorder point" },
  },

  href(step) {
    return "#/company-setup" + (step ? "?step=" + encodeURIComponent(step) : "");
  },

  statuses(data) {
    const records = data.records || {};
    const byCode = new Map(data.areas.map((area) => [area.code, area]));
    return this.steps.map((step) => {
      const count = records[step.key] ?? 0;
      const stockRequired = byCode.get("stock_position")?.applicability === "mandatory";
      const optional = step.optional || step.key === "boms" && data.profile.code === "services_trading" ||
        step.key === "stock" && !stockRequired;
      const checks = (step.checks || []).flatMap((code) => byCode.get(code)?.checks || []);
      const hasBlockers = checks.some((check) => !check.ok && check.severity === "blocker");
      const loaded = {
        company: count === 1 && !hasBlockers,
        places: count > 0 && (!stockRequired || records.stock_places > 0),
        people: records.organisation_people > 0 || count > 1,
        stock: count > 0 || byCode.get("stock_position")?.ok,
        "supplier-checks": records.active_suppliers > 0,
      }[step.key] ?? count > 0;
      return { ...step, count, optional, checks, loaded, ok: loaded && !hasBlockers };
    });
  },

  summary(data) {
    const { done, areas, blockers } = data.counts;
    return `<li>${done} of ${areas} readiness areas complete</li>
      <li>${blockers ? plural(blockers, "blocker") : "No readiness blockers"}</li>`;
  },

  nextStep(data) {
    const steps = this.statuses(data);
    return steps.find((step) => !step.loaded && !step.optional) ||
      steps.find((step) => !step.ok && !step.optional) || { key: "go-live", label: "Go live" };
  },

  nextTask(data) {
    return data.ready ? "Readiness checks passed. Review go-live." : `Next step · ${this.nextStep(data).label}`;
  },

  findings(data, severity) {
    return data.areas.flatMap((area) => area.checks.filter((check) => !check.ok && check.severity === severity)
      .flatMap((check) => check.findings || []));
  },

  planningFinding(missing) {
    return {
      message: `${plural(missing, "item-location pair")} ${missing === 1 ? "has" : "have"} no reorder point`,
      owner: "Company administrator", step: "planning", label: "Item planning",
    };
  },

  findingList(entries, work, tone = "warning") {
    if (!entries.length) return "";
    return `<ul class="onboarding-findings" data-tone="${tone}">${entries.map((finding) => {
      let owner = finding.owner;
      if (owner === "Supplier activation role" && work) {
        const people = work.ready_to_activate ? work.activators : work.verifiers;
        owner = people.map(({ name }) => name).join(", ") || owner;
      }
      const fix = finding.href || (finding.step ? this.href(finding.step) : "");
      return `<li><div>${escapeHtml(finding.message)}${owner ? `<small>Owner · ${escapeHtml(owner)}</small>` : ""}</div>
        ${fix ? `<a class="btn btn-sm" href="${escapeHtml(fix)}">${escapeHtml(finding.label)}</a>` : ""}</li>`;
    }).join("")}</ul>`;
  },

  readiness(data, current) {
    const state = current?.state ?? data?.state ?? Nav.currentCompanyState();
    const { button, reason } = SetupView.goLiveControls(state, current ? data : undefined);
    const blockers = data ? this.findings(data, "blocker") : [];
    const warnings = data ? this.findings(data, "warning") : [];
    const missingPoints = data?.planning?.without_reorder_point;
    if (missingPoints) warnings.push(this.planningFinding(missingPoints));
    return UI.card({
      title: !data ? "Readiness unavailable" : data.counts.blockers ? `Go-live blockers · ${data.counts.blockers}` : "Readiness checks passed",
      sub: data ? `${data.counts.done} of ${data.counts.areas} readiness areas complete` : "",
      cls: "onboarding-readiness",
      actions: `<button type="button" class="btn btn-sm" data-onboarding-refresh>Check again</button>
        ${data && state !== "live" ? `<a class="btn" href="${this.href(data.ready ? "go-live" : this.nextStep(data).key)}">Continue setup</a>` : ""}
        ${button}`,
      body: `${reason ? `<p id="goLiveAvailability" role="status">${reason}${state === "setup" ?
        ` <a href="${this.href("go-live")}">Review cutover</a>` : ""}</p>` : ""}
        ${this.findingList(blockers, data?.supplier_checks, "blocker")}
        ${warnings.length ? `<details><summary>Warnings (optional) · ${warnings.length}</summary>
          ${this.findingList(warnings, data?.supplier_checks)}</details>` : ""}`.trim(),
    });
  },

  loadedRecords(records) {
    const lists = [
      ["items", "Items"], ["boms", "Bills of materials"], ["places", "Locations"],
      ["suppliers", "Suppliers"], ["stock", "Opening stock records"],
    ];
    return UI.card({ title: "What was loaded", body: `<ul class="onboarding-loaded">
      ${lists.map(([kind, label]) => `<li><button class="btn" type="button" data-loaded-preview="${kind}">
        ${label} <strong>${records[kind]}</strong></button></li>`).join("")}</ul>`,
    });
  },

  async render(container, params = {}) {
    container.innerHTML = ConfigUI.header("Company setup");
    if (!Nav.setupAdmin()) {
      container.insertAdjacentHTML("beforeend", UI.noAccess({ what: "company onboarding" }));
      return;
    }
    const host = document.createElement("div");
    host.className = "u-stack company-setup";
    container.append(host);
    const canImport = Nav.inOnboarding() && Auth.can("admin.erp");
    host.innerHTML = `<div data-onboarding-readiness>${UI.skeletonRows(3, "Checking readiness")}</div>
      <div data-onboarding-loaded hidden></div>
      ${canImport ? UI.card({
        title: "Upload master data", body: '<div data-company-master-bulk></div>',
      }) : Auth.can("admin.erp") ? `<p><a href="#/integrations/erp?tab=master-data">Maintain master data in ERP</a></p>` : ""}
      <div class="u-stack" data-company-setup-steps>${this.steps.map((step, index) => this.card(step, index, canImport)).join("")}</div>
      <section class="u-stack" aria-labelledby="companySetupGoLive" data-onboarding-step="go-live">
        ${UI.card({ title: '<span id="companySetupGoLive">11. Go live</span>', body: `
          <div data-cutover-request hidden></div><div data-go-live></div>` })}
      </section>`;
    const readiness = host.querySelector("[data-go-live]");
    const check = SetupView.mount(container, readiness, params, { embedded: true, onChecklist: (data, current) => {
      this.paint(host, data, current);
      readiness.hidden = ["setup", "live"].includes(data?.state);
      void this.cutoverStep(host.querySelector("[data-cutover-request]"), data, () => update({ readState: true }));
    } });
    const update = async ({ readState = false } = {}) => {
      const refresh = await check;
      if (host.isConnected) await refresh?.({ readState, readChecklist: true });
    };
    if (canImport) MasterBulkUpload.render(host.querySelector("[data-company-master-bulk]"), { onLoad: update });
    host.addEventListener("click", (event) => {
      const button = event.target.closest("button");
      if (!button) return;
      const { setupImport, setupPeople, onboardingPreview, loadedPreview, supplierReminder, onboardingRefresh } = button.dataset;
      if (setupImport) this.openImport(container, button, this.steps.find((step) => step.key === setupImport), update);
      if (setupPeople != null) void this.openPeople(container, button, update);
      if (onboardingPreview || loadedPreview) void this.openRecords(container, button, onboardingPreview || loadedPreview, update);
      if (supplierReminder) void this.remind(button, supplierReminder);
      if (onboardingRefresh != null) {
        button.disabled = true;
        void update({ readState: true }).finally(() => {
          host.querySelector("[data-onboarding-refresh]")?.focus();
        });
      }
    });
    await check;
    const target = [...host.querySelectorAll("[data-onboarding-step]")].find((node) => node.dataset.onboardingStep === params.step);
    target?.scrollIntoView({ block: "start" });
    if (params.step === "planning") {
      const button = host.querySelector('[data-onboarding-preview="planning"]');
      if (button) {
        button.scrollIntoView({ block: "center" });
        void this.openRecords(container, button, "planning", update);
      }
    }
  },

  async cutoverStep(host, data, refresh) {
    host.hidden = !["setup", "live"].includes(data?.state);
    if (host.hidden) {
      host.replaceChildren();
      return;
    }
    if (data.state === "live") {
      host.innerHTML = UI.card({ title: "Company is live", actions: UI.pill("Done", "done") });
      return;
    }
    const blockers = data.areas.flatMap(({ checks }) => checks.filter((check) =>
      check.group === "setup" && check.severity === "blocker" && !check.ok));
    const problems = blockers.flatMap((check) => (check.findings?.length ? check.findings : [{ message: check.title }]));
    host.innerHTML = UI.card({ title: "Platform team cutover",
      actions: '<button type="button" class="btn btn-sm" data-check-cutover>Check again</button>',
      body: `<p>The platform team starts cutover and archives the setup workspace. While you wait, finish supplier and contract checks and prepare your open orders, receipts and invoices. Your administrator can go live after those documents pass the cutover checks.</p>
        ${blockers.length ? `<p>Resolve the setup readiness blockers before cutover.</p>
        ${this.findingList(problems, data.supplier_checks, "blocker")}` : ""}
        <div data-request-status role="status"></div>`,
    });
    const checkAgain = host.querySelector("[data-check-cutover]");
    checkAgain.onclick = async () => {
      checkAgain.disabled = true;
      try { await refresh(); } finally {
        (host.querySelector("[data-check-cutover]") || checkAgain).disabled = false;
        host.querySelector("[data-check-cutover]")?.focus();
      }
    };
    if (!Auth.can("admin.settings")) return;

    const status = host.querySelector("[data-request-status]");
    const requestPath = "/api/company/request-cutover";
    const showRequested = (request) => {
      status.textContent = `Cutover requested on ${UI.date(request.requested_on)} by ${request.requested_by}. Waiting for the platform team.`;
    };
    try {
      const { request } = await API.getJSON(requestPath);
      if (!status.isConnected) return;
      if (request) {
        showRequested(request);
        return;
      }
      if (blockers.length) return;
      status.innerHTML = `<p>Ask the platform team to archive setup and prepare the clean company database.</p>
        <button type="button" class="btn btn-primary">Request cutover</button><div class="field-error" role="alert"></div>`;
      const button = status.querySelector("button");
      const error = status.querySelector("[role=alert]");
      button.onclick = async () => {
        button.disabled = true;
        error.textContent = "";
        try {
          const result = await API.postJSON(requestPath);
          if (result.ok) {
            showRequested(result.data.request);
            UI.toast("Cutover requested. Waiting for the platform team.", "success", this.href("go-live"));
            return;
          }
          error.textContent = result.data.detail || "Could not request cutover.";
          if (result.data.findings?.length) {
            error.insertAdjacentHTML("beforeend", this.findingList(result.data.findings, data.supplier_checks, "blocker"));
          }
        } catch {
          error.textContent = "Could not request cutover. Try again.";
        } finally {
          button.disabled = false;
        }
      };
    } catch (error) {
      if (status.isConnected) status.textContent = error.detail || "Could not load the cutover request. Use Check again to retry.";
    }
  },

  card(step, index, canImport) {
    const review = step.review ? `<a class="btn btn-sm" href="${step.review[1]}">${step.review[0]}</a>` : "";
    const preview = step.preview ?
      `<button type="button" class="btn btn-sm" data-onboarding-preview="${step.preview}">View loaded records</button>` : "";
    const upload = canImport && step.kind ? `<button type="button" class="btn btn-sm" data-setup-import="${step.key}"
      aria-label="Upload one file for ${escapeHtml(step.label)}">Upload one file</button>` : "";
    const people = step.key === "people" && Auth.can("admin.users") ?
      '<button type="button" class="btn btn-sm" data-setup-people>Upload and invite people</button>' : "";
    return `<section data-onboarding-step="${step.key}">${UI.card({
      title: `${index + 1}. ${step.label}`, cls: "company-setup-step",
      actions: `<span data-step-status="${step.key}">${UI.pill("Checking", "info")}</span>`,
      body: `<p>${escapeHtml(step.help)}</p><div data-step-findings="${step.key}"></div>
        <div class="btn-row">${people}${upload}${preview}${review}</div>`,
    })}</section>`;
  },

  paint(host, data, current) {
    host.querySelector("[data-onboarding-readiness]").innerHTML = this.readiness(data, current);
    const loadedRecords = host.querySelector("[data-onboarding-loaded]");
    loadedRecords.hidden = !data?.records;
    if (!data) {
      host.querySelectorAll("[data-step-status]").forEach((node) => { node.innerHTML = UI.pill("Unavailable", "draft"); });
      return;
    }
    if (data.state === "live") {
      const bulk = host.querySelector("[data-company-master-bulk]");
      if (bulk) bulk.outerHTML = '<p><a href="#/integrations/erp?tab=master-data">Maintain master data in ERP</a></p>';
      host.querySelectorAll("[data-setup-import]").forEach((button) => button.remove());
    }
    const { records, logins, supplier_checks: work } = data;
    loadedRecords.innerHTML = this.loadedRecords(records);
    this.statuses(data).forEach(({ key, count, ok, loaded, optional, checks }) => {
      let details = "";
      if (key === "people" && logins) {
        details = `<p>${logins.active} active logins · ${logins.accepted} invitations accepted · ${logins.invited} awaiting acceptance</p>
          ${records.organisation_people > 0 && Auth.can("admin.rules") ?
            '<a class="btn btn-sm" href="#/configuration/company">Assign location heads</a>' : ""}`;
      }
      if (key === "items" && data.planning?.without_reorder_point) {
        const finding = this.planningFinding(data.planning.without_reorder_point);
        details = `<p>${finding.message} — set them in
          <button type="button" class="btn btn-sm" data-onboarding-preview="planning">${finding.label}</button></p>`;
      }
      if (key === "suppliers" && work) details = this.supplierSummary(count, work);
      if (key === "supplier-checks" && work) details = this.supplierChecks(records, work);
      if (key === "contracts") details = `${records.draft_contracts ? `<p>${plural(records.draft_contracts, "draft contract")} loaded, not active yet.
        <a href="#/contracts?tab=draft">Review draft contracts</a></p>` : ""}
        <p>Finance maintains standard prices in <a href="#/budgets-period-close/prices">Price variance</a>.</p>`;
      const findings = checks.flatMap((check) => check.findings || []);
      const draftContracts = key === "contracts" && records.draft_contracts;
      const label = draftContracts ? "Loaded, not active yet" : ok ? (["company", "people", "rules", "supplier-checks"].includes(key) ? "Complete" : "Loaded")
        : optional && !loaded ? "Optional" : loaded || key === "supplier-checks" && records.suppliers ? "Needs review" : "To do";
      const tone = draftContracts ? "waiting" : ok ? "done" : optional && !loaded ? "info" : "waiting";
      const figure = draftContracts || count;
      host.querySelector(`[data-step-status="${key}"]`).innerHTML = UI.pill(figure ? `${label} · ${figure}` : label, tone);
      host.querySelector(`[data-step-findings="${key}"]`).innerHTML = details +
        this.findingList(findings, work);
    });
    const bankCount = host.querySelector("[data-onboarding-bank-count]");
    if (bankCount) void API.getJSON("/api/supplier-checks/bank-summary").then(({ count, loaded, missing }) => {
      if (bankCount.isConnected) bankCount.textContent = [loaded ? `${plural(count, "bank account")} to verify` : "No bank accounts loaded",
        missing ? `${plural(missing, "supplier")} ${missing === 1 ? "has" : "have"} no bank account` : ""].filter(Boolean).join(" · ");
    }).catch(() => {
      if (bankCount.isConnected) bankCount.textContent = "Bank account count unavailable";
    });
  },

  supplierSummary(count, work) {
    const names = (people) => escapeHtml(people.map(({ name }) => name).join(", ") || "Unassigned");
    const activationRole = escapeHtml(work.activation_role.replaceAll("_", " "));
    return `<p>${plural(count, "supplier")} loaded — ${work.to_verify + work.waiting_for_documents}
      waiting for identity/document checks (verifier: ${names(work.verifiers)}) · ${work.ready_to_activate}
      waiting for activation (${activationRole}: ${names(work.activators)})</p>
      <p>${plural(work.documents_to_verify, "document")} to verify</p>
      <p><a href="${escapeHtml(work.checks_href)}">Supplier checks</a> ·
        <a href="${escapeHtml(work.href)}">Supplier list</a> ·
        <a href="${this.href("supplier-checks")}">Review supplier checks</a></p>`;
  },

  supplierChecks(records, work) {
    const task = (key, label, people, pending) => {
      const owners = people.map(({ name, status }) => `${escapeHtml(name)}${status === "Active" ? "" : " (invitation pending)"}`).join(", ");
      const canRemind = pending && Nav.inSetup() && Auth.can("admin.settings") && people.some((person) => person.status === "Active");
      return `<li><strong>${label}</strong> · ${owners || "Assign a person in People and roles"}
        ${canRemind ? ` <button type="button" class="btn btn-sm" data-supplier-reminder="${key}">Send reminder</button>` : ""}</li>`;
    };
    return `<p><strong>${records.suppliers} loaded · ${records.checked_suppliers} identity checked · ${records.active_suppliers} active</strong></p>
      ${records.suppliers ? "" : `<p><a href="${this.href("suppliers")}">Load suppliers</a> to start the checks.</p>`}
      <ul class="u-list">
        ${task("verify", "Identity and document verification", work.verifiers, work.to_verify)}
        ${task("activate", "Activation", work.activators, work.ready_to_activate)}
      </ul>
      <p>${work.to_verify} waiting for an identity check · ${work.ready_to_activate} ready to activate
        ${work.waiting_for_documents ? ` · ${work.waiting_for_documents} waiting for valid documents` : ""}</p>
      <p><strong>Finance</strong> · <span data-onboarding-bank-count>Checking bank accounts</span>
        · <a href="#/supplier-checks?tab=bank">Bank account checks</a></p>
      <p>Verifiers can open <a href="${escapeHtml(work.checks_href)}">Supplier checks</a> or the
        <a href="${escapeHtml(work.verify_href)}">Approvals</a>. Activators can use
        <a href="${escapeHtml(work.href)}">Supplier Management → Suppliers</a>.
        <a href="#/configuration/people-roles">Manage people and roles</a></p>`;
  },

  async remind(button, task) {
    button.disabled = true;
    try {
      const result = await API.postJSON("/api/setup/supplier-checks/remind", { task });
      if (!result.ok) {
        UI.toast(result.data.detail || "Reminder could not be queued.", "error");
        return;
      }
      UI.toast(`Reminder queued for ${plural(result.data.queued, "person", "people")}`, "success", this.href("supplier-checks"));
    } catch {
      UI.toast("Reminder could not be queued. Try again.", "error");
    } finally {
      button.disabled = false;
    }
  },

  async openRecords(container, opener, kind, update) {
    const labels = this.previews[kind];
    const title = kind === "planning" ? "Item planning" : this.steps.find((step) => step.preview === kind).label;
    const panel = UI.openPreview(container, { id: "onboarding-records", title, body: '<div data-records></div>' }, { opener });
    const host = panel.querySelector("[data-records]");
    const canEdit = kind === "planning" && Auth.can("admin.settings");
    const load = async (offset) => {
      host.innerHTML = UI.skeletonRows(4, "Loading records");
      try {
        const data = await API.getJSON(`/api/setup/onboarding-records/${kind}?offset=${offset}`);
        if (!host.isConnected) return;
        const columns = Object.entries(labels).map(([key, label]) => ({ key, label }));
        if (canEdit) columns.push({ key: "action", label: "", sort: false });
        const rows = data.rows.map((row, index) => ({ key: index, cells: {
          ...Object.fromEntries(Object.keys(labels).map((key) => {
            const value = row[key];
            return [key, UI.tableText(value === true ? "Yes" : value === false ? "No" : value ?? "—")];
          })),
          ...(canEdit ? { action: `<button type="button" class="btn btn-sm" data-reorder-point="${index}">Set reorder point</button>` } : {}),
        } }));
        host.innerHTML = UI.dataTable({ label: title, columns, rows, empty: "No records to show" }) +
          `<div class="btn-row">${offset ? '<button type="button" class="btn btn-sm" data-record-page="back">Previous</button>' : ""}
            ${data.more ? '<button type="button" class="btn btn-sm" data-record-page="next">Next</button>' : ""}</div>`;
        UI.bindTable(host);
        host.querySelectorAll("[data-record-page]").forEach((button) => {
          button.onclick = () => load(offset + (button.dataset.recordPage === "next" ? 50 : -50));
        });
        host.querySelectorAll("[data-reorder-point]").forEach((button) => {
          button.onclick = () => this.editPlanning(container, button, data.rows[button.dataset.reorderPoint], async () => {
            await Promise.all([load(0), update()]);
          });
        });
      } catch (error) {
        if (host.isConnected) host.innerHTML = UI.errorState({ title: "Records unavailable", text: error.detail, compact: true });
      }
    };
    await load(0);
  },

  editPlanning(container, opener, row, onSaved) {
    const needsPolicy = !row.reorder_policy || row.reorder_policy === "none";
    ConfigUI.open(container, {
      title: "Set reorder point", opener, action: "Save", success: "Item planning saved", onSaved,
      fields: UI.facts([["Item", escapeHtml(row.item)], ["Location", escapeHtml(row.location)]]) +
        '<label class="field">Reorder point<input name="reorder_point" inputmode="decimal" required></label>' +
        (needsPolicy ? '<label class="field">Maximum stock<input name="max_qty" inputmode="decimal" required></label><p class="help">When stock reaches its reorder point, min/max planning orders up to this maximum.</p>' : ""),
      submit: ({ reorder_point, max_qty, reason }) => API.postJSON("/api/setup/item-planning", {
        item_code: row.item_code, location: row.location_code, reorder_point, reason,
        ...(needsPolicy ? { reorder_policy: "minmax", max_qty } : {}),
      }),
    });
  },

  async openPeople(container, opener, onImported) {
    if (typeof globalThis.PeopleBulkUpload === "undefined") await import("/js/views/people-bulk.js");
    const panel = UI.openPreview(container, { id: "setup-people", title: "Upload and invite people",
      body: '<div data-setup-people-host></div>' }, { opener });
    globalThis.PeopleBulkUpload.render(panel.querySelector("[data-setup-people-host]"), { onApplied: onImported });
  },

  openImport(container, opener, step, onImported) {
    const panel = UI.openPreview(container, { id: "setup-master-file", title: `Upload one file · ${step.label}`,
      body: ErpView.masterImportForm() }, { opener });
    ErpView.wireMasterImport(panel, { kind: step.kind, onLoad: onImported });
  },
};

