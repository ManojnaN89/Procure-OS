/**
 * Suppliers: onboarding and the record a buyer, approver or finance person works from. Every figure and allowed action
 * comes from the supplier, profile, score and contract APIs. The record keeps one status decision bar; bank, document,
 * identity and scope changes keep their own local form because each is a separate audited decision.
 *
 * The record has five jobs, so it is five tabs: Overview (spend, score and the status decision), Details, Documents,
 * Bank account and Orders. Every panel stays in the page, so the section ids and their wiring do not move, and the
 * open tab is remembered when an action redraws the page. Secondary forms open on demand instead of sitting open.
 */
const VendorsView = {
  status: "active",
  tabOf: null,

  esc(value) {
    return escapeHtml(value);
  },

  may(permission) {
    return typeof Auth !== "undefined" && typeof Auth.can === "function" && Auth.can(permission);
  },

  statusPill(status) {
    const key = String(status || "draft").toLowerCase();
    const tones = { active: "done", draft: "waiting", prospect: "info", blocked: "blocked" };
    const words = { active: "Active", draft: "Under review", prospect: "Prospect", blocked: "Blocked" };
    return UI.statusChip(words[key] || key, { done: "approved", waiting: "waiting", info: "sent", blocked: "held" }[tones[key]] || "draft");
  },

  backLink() {
    return Router.context?.menu ? "" : UI.backLink("#/vendors", "Suppliers");
  },

  optionalDate(field) {
    const value = field.value.trim();
    const date = UI.filterDate(value);
    UI.fieldError(field, value && !date ? "Enter a date such as 1 Dec 2026." : "");
    if (value && !date) { field.focus(); return undefined; }
    return date || null;
  },

  prepareOptionalDate(field) {
    field.required = false;
    if (field.value === "—") field.value = "";
  },

  async render(container, params) {
    await Labels.load();
    if (params && params.id) return this.detail(container, masterCode(params.id));
    const onboarding = Router.context?.workArea && Router.context.tab?.key === "onboarding";
    return this.list(container, onboarding, params?.search);
  },

  listStatuses(onboarding) {
    return onboarding
      ? [["", "In progress"], ["draft", "Under review"], ["prospect", "Prospects"]]
      : [["active", "Active"], ["draft", "Under review"], ["prospect", "Prospects"], ["blocked", "Blocked"],
        ["", "All"]];
  },

  async list(container, onboarding, search = "") {
    UI.loadStyles("/css/supply-base.css");
    const canOnboard = this.may("supplier.propose");
    const initial = onboarding ? "" : this.status;
    container.innerHTML = `
      <div class="page-header page-header-row">
        <h1>${onboarding ? "Onboarding" : this.esc(Labels.term("supplier", 2))}</h1>
        ${canOnboard || this.may("supplier.verify_docs") ? `<div class="page-actions">${this.may("supplier.verify_docs")
          ? '<a class="btn" href="#/supplier-checks">Verify supplier documents</a>' : ""}${canOnboard
          ? '<button type="button" class="btn" id="inviteSupplierBtn">Invite supplier</button><button type="button" class="btn btn-primary" id="newSupplierBtn">Add supplier</button>' : ""}</div>` : ""}
      </div>
      <div class="buying-list-tools">
      <div id="vendorFilters">${UI.filterChips({
        label: "Supplier status",
        items: this.listStatuses(onboarding).map(([key, label]) => ({ key, label, active: key === initial })),
      })}</div>
      <div class="table-toolbar"><label class="table-search"><span class="sr-only">Search suppliers</span>
        <input id="listSearch" type="search" placeholder="Search suppliers" value="${this.esc(search)}"></label></div></div>
      <div class="cell-muted u-mb-3" id="supplierSummary" role="status"></div>
      <div id="tableWrap">${UI.skeletonRows(5, "Loading suppliers")}</div>
      <div id="supplierPreview"></div>
      <div id="supplierBatch"></div>
      <div id="supplierOnboarding"></div>`;
    const wrap = container.querySelector("#tableWrap");
    const searchInput = container.querySelector("#listSearch");
    UI.bindSearch(searchInput, (query) => {
      Router.rememberFilters({ search: query || null });
      this.listTable?.search(query);
    });
    UI.bindFilterChips(container.querySelector("#vendorFilters"), (status) => {
      if (!onboarding) this.status = status;
      this.loadList(wrap, status, onboarding);
    });
    container.querySelector("#inviteSupplierBtn")?.addEventListener("click", (event) =>
      SupplierInvite.open(container.querySelector("#supplierPreview"), event.currentTarget));
    const opener = container.querySelector("#newSupplierBtn");
    opener?.addEventListener("click", () => this.onboarding(container.querySelector("#supplierOnboarding"), opener));
    await this.loadList(wrap, initial, onboarding);
  },

  async loadList(wrap, status, onboarding) {
    const request = this.listRequest = Symbol();
    wrap.setAttribute("aria-busy", "true");
    wrap.setAttribute("data-filter-refresh", "");
    try {
      const canVerify = this.may("supplier.verify_docs");
      const [suppliers, directory, health, access] = await Promise.all([
        API.getJSON(`/api/vendors${status ? `?status=${encodeURIComponent(status)}` : ""}`),
        status ? API.getJSON("/api/vendors").catch(() => null) : null,
        !onboarding ? API.getJSON("/api/workspace/supplier-figures").catch(() => null) : null,
        this.may("supplier.activate") ? API.getJSON("/api/supplier-onboarding/queue?include_suppliers=false").catch(() => null) : null,
      ]);
      if (!wrap.isConnected || request !== this.listRequest) return;
      const facts = new Map((health?.suppliers || []).map((row) => [row.id, row]));
      const matches = (row, key) => {
        if (!key) return !onboarding || ["draft", "prospect"].includes(row.status);
        return row.status === key;
      };
      const rows = suppliers.filter((row) => matches(row, status));
      const all = status ? directory : suppliers;
      document.getElementById("vendorFilters").innerHTML = UI.filterChips({ label: "Supplier status",
        items: this.listStatuses(onboarding)
          .map(([key, label]) => ({ key, label, active: key === status,
            count: all ? all.filter((row) => matches(row, key)).length : null })),
      });
      document.getElementById("supplierSummary").textContent = plural(rows.length, "supplier");
      const canActivate = access?.can_activate;
      const selectable = (row) => this.isNew(row) && (canActivate || canVerify && !row.identity_checked);
      const canSelect = rows.some(selectable);
      const table = UI.dataTable({
        label: onboarding ? "Onboarding in progress" : "Suppliers", open: true, select: canSelect,
        columns: [
          UI.supplierIdColumn(),
          { key: "supplier", label: "Supplier" },
          { key: "category", label: "Category", width: 190 },
          // a tab that names one status does not repeat it in every row
          ...(onboarding || status === "" ? [{ key: "status", label: "Status", width: 132 }] : []),
          ...(onboarding ? [{ key: "contact", label: "Contact", width: 212 }, { key: "review", label: "Review", width: 170 }]
            : [{ key: "spend", label: "Ordered to date", numeric: true, width: 138 },
              { key: "score", label: "Score", numeric: true, width: 90 },
              { key: "on_time", label: "On time %", numeric: true, width: 110 },
              { key: "documents", label: "Compliance", width: 170 }]),
        ],
        rows: rows.map((row) => {
          const evidence = facts.get(row.id);
          return {
          key: row.id, selectable: Boolean(selectable(row)), values: { spend: row.total_spend, score: evidence?.score, on_time: evidence?.on_time_pct,
            documents: evidence?.documents },
          cells: {
            supplier_id: UI.supplierIdCell(row.id),
            supplier: `<div class="sup-name"><button class="suite-record" type="button" data-row-open title="${this.esc(row.id)}">${UI.tableText(row.name, "suite-record-name")}</button>${this.msmeTag(evidence?.msme)}</div>`,
            category: UI.tableText(row.category || "—"),
            status: this.statusPill(row.status), contact: UI.tableText(row.email || "—"),
            spend: UI.wholeMoney(row.total_spend),
            review: UI.tableText([
              row.open_flags ? plural(row.open_flags, "flag") : "",
              this.isNew(row) ? row.identity_checked ? "Identity checked" : "Identity check due" : "",
            ].filter(Boolean).join(" · ") || "—"),
            score: evidence?.score == null ? "—" : Number(evidence.score).toLocaleString("en-IN"),
            on_time: evidence?.on_time_pct == null ? "—" : Number(evidence.on_time_pct).toLocaleString("en-IN") + "%",
            documents: this.documentValidity(evidence),
          },
        }; }),
        empty: onboarding ? "No onboarding in progress" : "No suppliers",
      });
      const warning = this.may("supplier.activate") && !access
        ? UI.callout("warning", "Bulk activation unavailable", "Reload the supplier list to try again.") : "";
      wrap.innerHTML = `<div>${warning}${canSelect ? this.bulkBar(canVerify, canActivate) : ""}${table}</div>`;
      const onOpen = (key, opener) => this.previewSupplier(rows.find((row) => row.id === key), opener, wrap, status, onboarding);
      const refresh = () => {
        if (wrap.isConnected && request === this.listRequest) return this.loadList(wrap, status, onboarding);
      };
      this.listTable = this.bindBatchTable(wrap.firstElementChild, rows, document.getElementById("supplierBatch"), refresh, onOpen);
      this.listTable.search(document.getElementById("listSearch").value);
    } catch (error) {
      if (wrap.isConnected && request === this.listRequest) wrap.innerHTML = error.status === 403
        ? UI.noAccess({ what: "suppliers", error }) : UI.errorState({ title: "Suppliers could not load" });
    } finally {
      if (request === this.listRequest) {
        wrap.removeAttribute("aria-busy");
        wrap.removeAttribute("data-filter-refresh");
      }
    }
  },

  isNew(supplier) {
    return ["draft", "prospect"].includes(supplier.status);
  },

  bulkBar(canVerify, canActivate) {
    return UI.bulkBar({ actions: `${canVerify ? '<button type="button" class="btn btn-sm" data-supplier-bulk="verify" disabled>Check identity for selected</button>' : ""}
      ${canActivate ? '<button type="button" class="btn btn-sm" data-supplier-bulk="activate" disabled>Activate selected</button>' : ""}` });
  },

  bindBatchTable(root, rows, host, refresh, onOpen) {
    const buttons = [...root.querySelectorAll("[data-supplier-bulk]")];
    let selected = [];
    const table = UI.bindTable(root, {
      onOpen,
      onSelection: (keys) => {
        selected = rows.filter((row) => keys.includes(row.id));
        buttons.forEach((button) => {
          button.disabled = !selected.length || button.dataset.supplierBulk === "verify" && selected.every((row) => row.identity_checked);
        });
      },
    });
    buttons.forEach((button) => button.addEventListener("click", () =>
      this.runBatch(host, button, button.dataset.supplierBulk, selected, refresh)));
    return table;
  },

  async submitBatch(action, payload) {
    const result = await API.postJSON(`/api/supplier-onboarding/${action}`, payload);
    if (!result.ok) throw new Error(typeof result.data?.detail === "string" ? result.data.detail : "Check the information and try again.");
    return result.data.results;
  },

  runBatch(host, opener, action, selected, refresh) {
    const verifying = action === "verify";
    const title = verifying ? "Check identity for selected" : "Activate selected";
    const panel = UI.openPreview(host, {
      id: "supplierBatchPanel", title, body: `<form novalidate>
        <p>${plural(selected.length, "supplier")} selected.</p>
        <div class="form-grid">${verifying ? this.identityFields() : '<label>Reason<input name="reason" required></label>'}</div>
        ${UI.formActions({ primary: `<button type="submit" class="btn btn-primary">${title}</button>` })}
        <div class="field-error" role="alert"></div>
      </form><div data-supplier-batch-results role="status"></div>`,
    }, { opener, onClose: () => !panel.querySelector("form").matches("[aria-busy=true]") });
    const form = panel.querySelector("form");
    const send = form.querySelector("button[type=submit]");
    const alert = form.querySelector("[role=alert]");
    const resultsBox = panel.querySelector("[data-supplier-batch-results]");
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const payload = Object.fromEntries(new FormData(form));
      for (const name of Object.keys(payload)) {
        payload[name] = payload[name].trim();
        if (!payload[name]) {
          UI.fieldError(form.elements[name], "Fill in this field.");
          form.elements[name].focus();
          return;
        }
        UI.fieldError(form.elements[name]);
      }
      payload.supplier_codes = selected.map((row) => row.id);
      form.setAttribute("aria-busy", "true");
      send.disabled = true;
      alert.textContent = "";
      try {
        const results = await this.submitBatch(action, payload);
        const outcomes = { active: "Activated", checked: "Identity checked", unchanged: "Already active" };
        const names = new Map(selected.map((row) => [row.id, row.name]));
        form.hidden = true;
        resultsBox.innerHTML = `<h3>Results</h3><ul class="u-stack-sm">${results.map((row) =>
          `<li><strong>${this.esc(names.get(row.supplier_code) || row.supplier_code)}</strong> · ${this.esc(outcomes[row.status] || row.reason)}</li>`).join("")}</ul>`;
        const done = results.filter((row) => row.status === (verifying ? "checked" : "active")).length;
        if (done) UI.toast(`${verifying ? "Checked identity for" : "Activated"} ${plural(done, "supplier")}`, "success", "#/supplier-checks");
        if (verifying) {
          form.reset();
          void refresh();
          return;
        }
        form.removeAttribute("aria-busy");
        panel.querySelector("[data-close-panel]").click();
        resultsBox.classList.add("card", "u-mt-3");
        const close = document.createElement("button");
        close.type = "button";
        close.className = "btn btn-sm";
        close.textContent = "Close results";
        const dismiss = () => {
          resultsBox.remove();
          host.parentElement?.querySelector("[data-activate-supplier], [data-supplier-bulk=activate]:enabled")?.focus();
        };
        close.onclick = dismiss;
        resultsBox.onkeydown = (event) => {
          if (event.key !== "Escape") return;
          event.stopPropagation();
          dismiss();
        };
        resultsBox.append(close);
        host.replaceChildren(resultsBox);
        close.focus({ preventScroll: true });
        try { await refresh(); }
        catch { resultsBox.insertAdjacentHTML("beforeend", "<p>Reload the page to refresh the supplier list.</p>"); }
      } catch (error) {
        alert.textContent = error.message || "The server could not be reached.";
        send.disabled = false;
      } finally {
        form.removeAttribute("aria-busy");
      }
    });
  },

  identityFields(list = "") {
    return `<label>Verification method<input name="method" required ${list ? `list="${list}"` : ""} placeholder="e.g. GST portal lookup"></label>
      <label>What you checked<input name="note" required></label>`;
  },

  msmeBadge(category) {
    const label = { micro: "MSME · micro", small: "MSME · small", medium: "MSME · medium" }[category];
    return label ? UI.statusChip(label, "info") : "";
  },

  /** The small inline "MSME" tag the list shows beside a name. */
  msmeTag(category) {
    return category && category !== "none" ? '<span class="sup-msme-tag" title="Registered micro, small or medium enterprise">MSME</span>' : "";
  },

  documentValidity(evidence) {
    if (!evidence?.documents) return UI.tableText("No data yet", "cell-muted");
    const [label, tone] = {
      expired: ["Expired", "blocked"], expiring: ["Expires " + UI.date(evidence.expires_on), "waiting"],
      unverified: ["Awaiting verification", "waiting"], verified: ["Documents valid", "done"],
    }[evidence.documents];
    return UI.statusChip(label, tone);
  },

  async previewSupplier(supplier, opener, tableWrap, status, onboarding, existingPanel, feedback) {
    const host = document.getElementById("supplierPreview");
    if (!supplier || !host || (!existingPanel && host.firstElementChild)) return;
    const id = supplier.id;
    const table = this.listTable;
    table.select(id);
    const panel = existingPanel || UI.openPreview(host, {
      id: "supplierListPanel", title: supplier.name, number: id, status: this.statusPill(supplier.status),
      href: `#/vendors/${encodeURIComponent(id)}`,
      body: UI.skeletonRows(3, "Loading supplier"),
    }, { opener, onClose: () => this.listTable?.select(null) });
    try {
      const key = encodeURIComponent(id);
      const [record, profile, contracts, orders] = await Promise.all([
        API.getVendor(key), API.getJSON(`/api/vendors/${key}/profile`).catch(() => null),
        API.listContracts().catch(() => []), API.listPurchaseOrders().catch(() => []),
      ]);
      if (!panel.isConnected) return;
      const documents = record.documents?.on_file || [];
      const items = documents.length ? `<ul class="u-plain-list u-stack-sm">${documents.map((doc) =>
        `<li><strong>${this.esc(doc.type)}</strong> · ${doc.expired ? "Expired" : doc.verified ? "Verified" : "Waiting for verification"}
          ${doc.expires_on ? ` · Expires ${UI.date(doc.expires_on)}` : ""}</li>`).join("")}</ul>`
        : UI.recordEmpty("No supplier documents recorded.");
      const actions = [
        [this.statusTransitions(record).length, "status", this.statusAction(record)],
        [record.can_add_documents || record.can_verify_documents, "documents", "Review documents"],
        [record.can_check_identity && record.identity && (!record.identity.checked || record.open_flags), "identity", "Review identity"],
        [profile?.can_verify_bank || profile?.can_edit, "bank", "Bank account"],
        [profile?.can_edit, "details", "Edit details"],
        [record.can_propose, "scope", "Change categories"],
      ].filter(([allowed]) => allowed);
      UI.refreshPanel(panel, {
        id: panel.id, title: record.name, number: id, status: this.statusPill(record.status), href: this.href(id),
        amount: UI.money(record.total_spend, true),
        facets: [["Category", this.esc(record.category || "—")], ["Email", this.esc(record.email || "—")]],
        nextStep: this.isNew(record) ? this.supplierFacets(record).find(([key]) => key === "Next step")?.[1] : "",
        items, itemsLabel: "Documents", activity: this.activity(record, profile),
        body: this.panelBody(id, record, profile, contracts, orders) + '<div id="supplierPreviewAction" hidden></div>',
        footer: `<div class="btn-row">${actions.map(([, key, label], index) => `<button class="btn btn-sm${index === 0 ? " btn-primary" : ""}"
          type="button" data-supplier-action="${key}">${label}</button>`).join("")}</div>`,
      });
      const target = panel.querySelector("#supplierPreviewAction");
      this.feedback(panel.querySelector(".suite-side-body"), feedback);
      const redraw = async (result) => {
        if (tableWrap.isConnected) await this.loadList(tableWrap, status, onboarding);
        if (panel.isConnected) await this.previewSupplier(supplier, opener, tableWrap, status, onboarding, panel, result);
      };
      const open = {
        status: (slot) => this.statusDecision(slot, id, record, redraw),
        documents: (slot) => { this.documents(slot, id, record, profile, redraw); this.wireDocuments(id, slot); },
        identity: (slot) => this.identity(slot, id, record, profile, redraw),
        bank: (slot) => this.bank(slot, id, record, profile, redraw),
        details: async (slot) => {
          slot.innerHTML = UI.loadingState(2, "Loading payment terms");
          const terms = await API.getJSON("/api/payment-terms").catch(() => []);
          if (slot.isConnected) this.details(slot, id, record, profile, terms, redraw);
        },
        scope: (slot) => this.scope(slot, id, record),
      };
      panel.querySelectorAll("[data-supplier-action]").forEach((button) => button.addEventListener("click", () => {
        const key = button.dataset.supplierAction;
        const slot = document.createElement("div");
        target.replaceChildren(slot);
        target.hidden = false;
        open[key](slot);
        target.scrollIntoView({ block: "nearest" });
        target.querySelector("input, select, button")?.focus({ preventScroll: true });
      }));
    } catch (error) {
      if (panel.isConnected) panel.querySelector(".suite-side-body").innerHTML = error.status === 403
        ? UI.noAccess({ what: "this supplier", error }) : UI.errorState({ title: "Supplier could not load" });
    }
  },

  href(id) {
    return `#/vendors/${encodeURIComponent(id)}`;
  },

  /** The side panel's sections: payment rule, scorecard, contracts, open orders, contact, link to the full page. */
  panelBody(id, record, profile, contracts, orders) {
    const score = record.score && this.hasEvidence(record.score) ? record.score : null;
    const tile = (label, value) => `<div class="sup-tile"><span>${label}</span><strong>${value}</strong></div>`;
    const percent = (value) => value == null ? "—" : `${this.esc(formatQty(value))}%`;
    const msme = this.msmeBadge(profile?.fields?.msme_category);
    const days = profile?.fields?.agreed_payment_days;
    const own = contracts.filter((contract) => contract.vendor?.id === id && contract.status !== "expired");
    const open = orders.filter((order) => order.supplier_code === id
      && ["approved", "sent", "acknowledged", "part_received"].includes(order.status));
    const contact = [profile?.fields?.contact_name, profile?.fields?.email, profile?.fields?.phone].filter(Boolean);
    const section = (title, body) => UI.formSection(title, body);
    return `${msme ? `<div class="sup-msme">${msme}${days != null ? ` <span>Agreed payment period ${this.esc(plural(days, "day"))}</span>` : ""}</div>` : ""}
      ${section("Scorecard", score ? `<div class="sup-tiles">${tile("Overall", this.esc(formatQty(score.score)))}
        ${tile("On time", percent(score.on_time_pct))}${tile("Quality", percent(score.accepted_pct))}
        ${tile("Price", percent(String(Math.round(Number(score.price) * 100))))}</div>` : UI.recordEmpty("No deliveries yet, so no score."))}
      ${section(`Active contracts (${own.length})`, own.length ? `<ul class="u-plain-list sup-list">${own.slice(0, 4).map((contract) =>
        `<li>${UI.documentNumber(contract.id, { href: `#/contracts/${encodeURIComponent(contract.id)}` })}
          <span class="cell-muted">Used ${UI.wholeMoney(contract.used)} of ${UI.wholeMoney(contract.value)} · until ${UI.date(contract.end_date)}</span></li>`).join("")}</ul>`
        : UI.recordEmpty("No active contracts."))}
      ${section(`Open purchase orders (${open.length})`, open.length ? `<ul class="u-plain-list sup-list">${open.slice(0, 4).map((order) =>
        `<li>${UI.documentNumber(order.id, { href: `#/purchase-orders/${encodeURIComponent(order.id)}` })}
          <span class="cell-muted">${UI.wholeMoney(order.amount)}</span></li>`).join("")}</ul>` : UI.recordEmpty("No open orders."))}
      ${contact.length ? section("Contact", `<div>${this.esc(contact.join(" · "))}</div>`) : ""}
      <a class="sup-full-link" href="${this.href(id)}">Open full page</a>`;
  },

  feedback(box, result) {
    if (result) box.insertAdjacentHTML("afterbegin", UI.callout("success", result.title, this.esc(result.detail)));
  },

  activity(supplier, profile) {
    const identity = supplier.identity || {};
    return [
      ...(identity.registered_at ? [{ title: "Supplier registered", date: identity.registered_at, detail: identity.registered_by_name }] : []),
      ...(identity.checked_at ? [{ title: "Identity checked", date: identity.checked_at, detail: identity.checked_by_name }] : []),
      ...(profile?.bank?.verified_at ? [{ title: "Bank account verified", date: profile.bank.verified_at }] : []),
      ...(supplier.pending_change ? [{ title: "Status change awaiting approval", detail: supplier.pending_change.summary }] : []),
    ].sort((a, b) => String(a.date || "").localeCompare(String(b.date || "")));
  },

  scoreInsight(supplier) {
    const score = supplier.score;
    const risk = supplier.risk || {};
    return score && this.hasEvidence(score) ? UI.insight({
      summary: `Supplier score ${score.score} of 100 · ${score.on_time} of ${score.receipts_judged} deliveries on time`,
      details: UI.facts([
        ["Basis", this.esc(risk.basis)], ["Quality", this.esc(score.accepted_pct ? `${score.accepted_pct}% accepted` : "")],
        ["Price comparisons", this.esc(plural(score.price_items_compared, "item"))], ["Calculated by", "Supplier scoring"],
      ]),
    }) : "";
  },

  FIELDS: [
    ["legal_name", "Legal name", "text", ""], ["trade_name", "Trade name", "text", "If different"],
    ["legal_form", "Legal form", "legal_form", ""], ["pan", "PAN", "text", "ABCDE1234F"],
    ["gst_reg_type", "GST registration", "gst", ""], ["gstin", "GSTIN", "text", "15 characters"],
    ["msme_category", "MSME category", "msme", ""], ["udyam_no", "Udyam number", "text", "UDYAM-MH-00-1234567"],
    ["payment_terms_code", "Payment terms", "terms", ""], ["agreed_payment_days", "Agreed payment days", "number", "Written MSME agreement"],
    ["contact_name", "Primary contact", "text", ""], ["email", "Email", "email", "sales@supplier.example"],
    ["phone", "Phone", "tel", "+91 …"], ["address", "Address", "text", ""],
    ["city", "City", "text", ""], ["pincode", "Pincode", "text", ""],
  ],

  CHOICES: {
    legal_form: [["", "—"], ["proprietorship", "Proprietorship"], ["partnership", "Partnership"], ["llp", "LLP"], ["pvt_ltd", "Private limited"], ["public_ltd", "Public limited"], ["other", "Other"]],
    gst: [["regular", "Regular"], ["composition", "Composition"], ["unregistered", "Not registered"]],
    msme: [["none", "Not an MSME"], ["micro", "Micro"], ["small", "Small"], ["medium", "Medium"]],
  },

  field(key, label, kind, value, terms, disabled = false, help = "") {
    const current = value === null || value === undefined ? "" : String(value);
    const attrs = `data-f="${this.esc(key)}"${disabled ? " disabled" : ""}`;
    let control;
    if (kind === "terms") {
      control = `<select ${attrs}><option value="">—</option>${terms.map((term) => `<option value="${this.esc(term.code)}"${term.code === current ? " selected" : ""}>${this.esc(term.name)}</option>`).join("")}</select>`;
    } else if (this.CHOICES[kind]) {
      control = `<select ${attrs}>${this.CHOICES[kind].map(([choice, text]) => `<option value="${choice}"${choice === current ? " selected" : ""}>${text}</option>`).join("")}</select>`;
    } else {
      const type = kind === "number" ? "number" : kind === "email" ? "email" : kind === "tel" ? "tel" : "text";
      control = `<input ${attrs} type="${type}"${kind === "number" ? ' min="0" max="365"' : ""} value="${this.esc(current)}">`;
    }
    return `<label>${this.esc(label)}${control}${help ? `<span class="help">${this.esc(help)}</span>` : ""}</label>`;
  },

  collect(box) {
    const data = {};
    box.querySelectorAll("[data-f]").forEach((el) => { if (!el.disabled) data[el.dataset.f] = el.value.trim(); });
    return data;
  },

  /** Opens a form that is already in the page but hidden; the button says whether it is open. */
  revealOn(button, wrapId, root = document) {
    if (!button) return;
    button.addEventListener("click", () => {
      const wrap = root.querySelector(`#${wrapId}`);
      if (!wrap) return;
      const open = wrap.hidden;
      wrap.hidden = !open;
      button.setAttribute("aria-expanded", String(open));
      if (open) { const first = wrap.querySelector("input, select"); if (first) first.focus(); }
    });
  },

  /** Writes a problem into a form's note; a note inside a form still closed opens the form first. */
  showNote(box, noteId, text) {
    const target = box.querySelector(`#${noteId}`);
    if (!target) return;
    target.textContent = text;
    const closed = target.closest("div[hidden]");
    if (closed) closed.hidden = false;
  },

  async onboarding(box, opener) {
    if (!box || box.firstElementChild) return;
    box.innerHTML = UI.sidePanel({
      id: "onboardSupplierPanel", title: "Onboard supplier", modal: true,
      body: UI.skeletonRows(3, "Loading onboarding form"),
    });
    const panel = box.firstElementChild;
    let saving = false;
    const close = UI.bindPanel(panel, { opener, onClose: () => !saving });
    const body = panel.querySelector(".suite-side-body");
    let terms = [];
    try { terms = await API.getJSON("/api/payment-terms"); } catch { /* Saved terms are optional. */ }
    if (!panel.isConnected) return;
    const steps = [
      { name: "Details", keys: ["legal_name", "trade_name", "legal_form", "contact_name", "email", "phone", "address", "city", "pincode"],
        extra: '<label>Quote category (prospect)<input data-f="category"></label>' },
      { name: "GST and PAN", keys: ["pan", "gst_reg_type", "gstin", "msme_category", "udyam_no"] },
      { name: "Bank account", keys: ["payment_terms_code", "agreed_payment_days"],
        extra: '<label>Bank account number<input data-f="account_no" inputmode="numeric" autocomplete="off"></label><label>IFSC<input data-f="ifsc" autocomplete="off"></label>' },
    ];
    body.innerHTML = `<form id="supplierOnboardForm" class="buying-onboarding-form" novalidate>
        <div id="onboardingSteps"></div>
        ${steps.map(({ name, keys, extra }, index) => `<div data-onboarding-step="${index}"${index ? " hidden" : ""}>
          ${UI.formSection(name, `<div class="form-grid">${this.FIELDS.filter(([key]) => keys.includes(key)).map(([key, label, kind]) =>
            this.field(key, label, kind, key === "gst_reg_type" ? "regular" : key === "msme_category" ? "none" : "", terms)
          ).join("")}${extra || ""}</div>`)}
        </div>`).join("")}
        <div id="onboardingNote" class="field-error" role="alert"></div>
        <div id="prospectFlags"></div>
        ${UI.formActions({
          secondary: '<button type="button" class="btn" id="cancelOnboarding">Cancel</button><button type="button" class="btn" id="backOnboarding" hidden>Back</button><button type="button" class="btn" id="saveProspect" hidden>Register prospect</button>',
          primary: '<button type="submit" class="btn btn-primary" id="nextOnboarding">Next</button><button type="submit" class="btn btn-primary" id="saveSupplierDraft" hidden>Save draft</button>',
        })}
      </form>`;
    const form = body.querySelector("form");
    const fields = [...form.querySelectorAll("[data-onboarding-step]")];
    const back = form.querySelector("#backOnboarding");
    const next = form.querySelector("#nextOnboarding");
    const save = form.querySelector("#saveSupplierDraft");
    const prospect = form.querySelector("#saveProspect");
    let step = 0;
    const show = (index, focus = true) => {
      step = index;
      body.querySelector("#onboardingSteps").innerHTML = UI.stageStrip({
        label: "Onboarding progress", bare: true,
        stages: [...steps.map(({ name }, i) => ({ name, state: i < step ? "done" : i === step ? "current" : "todo" })),
          { name: "Documents", state: "todo" }, { name: "Approval", state: "todo" }],
      });
      fields.forEach((field, i) => { field.hidden = step !== i; });
      const last = step === steps.length - 1;
      back.hidden = step === 0;
      next.hidden = next.disabled = last;
      save.hidden = save.disabled = !last;
      prospect.hidden = !last;
      if (focus) fields[step].querySelector("input, select").focus();
    };
    show(0, false);
    back.onclick = () => show(step - 1);
    form.querySelector("#cancelOnboarding").onclick = close;
    const submit = async (asProspect) => {
      if (saving) return;
      saving = true;
      save.disabled = prospect.disabled = back.disabled = true;
      const data = this.collect(form);
      const bank = { account_no: data.account_no, ifsc: data.ifsc };
      delete data.account_no; delete data.ifsc;
      if (!asProspect) delete data.category;
      if (bank.account_no || bank.ifsc) data.bank = bank;
      try {
        const created = await this.createSupplier(form, data, asProspect);
        if (created) {
          if (body.querySelector("#prospectFlags").hasChildNodes()) {
            save.hidden = prospect.hidden = back.hidden = true;
            body.querySelector("#prospectFlags a")?.focus();
          }
          if (document.getElementById("tableWrap") && Router.context?.tab?.key === "onboarding") {
            const active = document.querySelector('#vendorFilters [aria-pressed="true"]')?.dataset.filterKey || "";
            this.loadList(document.getElementById("tableWrap"), active, true);
          }
        } else {
          save.disabled = prospect.disabled = back.disabled = false;
        }
      } finally { saving = false; }
    };
    form.onsubmit = (event) => {
      event.preventDefault();
      if (step === steps.length - 1) { submit(false); return; }
      const name = form.querySelector('[data-f="legal_name"]');
      if (!step && !name.value.trim()) {
        UI.fieldError(name, "Enter the legal name.");
        name.focus();
        return;
      }
      UI.fieldError(name);
      show(step + 1);
    };
    prospect.onclick = () => submit(true);
  },

  async createSupplier(box, data, prospect) {
    const note = box.querySelector("#onboardingNote");
    const path = prospect ? "/api/vendors/prospects" : "/api/vendors";
    if (note) note.textContent = prospect ? "Registering the prospect…" : "Saving the draft…";
    let result;
    try { result = await API.postJSON(path, data); } catch { if (note) note.textContent = "The server could not be reached. Nothing was saved."; return; }
    if (!result.ok) { if (note) note.textContent = result.data.detail || "The supplier was not saved."; return; }
    const href = this.href(result.data.id || result.data.code);
    UI.actionToast({ outcome: prospect ? "Prospect registered" : "Supplier draft saved", detail: data.legal_name,
      next: { message: result.data.flags?.length ? "Waiting for independent review" : "Open onboarding to review documents" }, href });
    if (prospect && (result.data.flags || []).length) {
      const flags = result.data.flags || [];
      box.querySelector("#prospectFlags").innerHTML = UI.callout("warning", `Registered ${this.esc(data.legal_name)} with ${this.esc(plural(flags.length, "flag"))} for review`,
        `${flags.map((flag) => `<p>${this.esc(String(flag.kind).replace(/_/g, " "))}: ${this.esc(flag.detail)}</p>`).join("")}<p><a href="#/vendors/${encodeURIComponent(result.data.code)}">Open the prospect</a>. Its quote does not count until an independent person clears the flags.</p>`);
      if (note) note.textContent = "";
      return true;
    }
    const panel = box.closest("dialog");
    if (panel) UI.moveToasts(panel);
    window.location.hash = href;
    return true;
  },

  async detail(container, id, feedback, refresh = false) {
    const turn = Router.turn;
    if (!refresh) container.innerHTML = `<div class="page-header">${this.backLink()}<h1>Supplier ${this.esc(id)}</h1></div>${UI.loadingState(5, "Loading this supplier.")}`;
    try {
      const [supplier, profileResult, termsResult, contractsResult, ordersResult, figuresResult] = await Promise.allSettled([
        API.getVendor(id), API.getJSON(`/api/vendors/${encodeURIComponent(id)}/profile`), API.getJSON("/api/payment-terms"), API.listContracts(), API.listPurchaseOrders(),
        API.getJSON(`/api/workspace/supplier-figures?supplier=${encodeURIComponent(id)}`),
      ]);
      if (!container.isConnected || turn !== Router.turn) return;
      if (supplier.status !== "fulfilled") throw supplier.reason;
      const supplierData = supplier.value;
      if (supplierData.error) throw new Error(supplierData.error);
      const profile = profileResult.status === "fulfilled" ? profileResult.value : null;
      const terms = termsResult.status === "fulfilled" ? termsResult.value : [];
      const contracts = contractsResult.status === "fulfilled" ? contractsResult.value : [];
      const orders = ordersResult.status === "fulfilled" ? ordersResult.value.filter((order) => order.supplier_code === id) : [];
      this.drawDetail(container, id, supplierData, profile, terms, contracts, orders,
        figuresResult.status === "fulfilled" ? figuresResult.value : null);
      this.feedback(container.querySelector("#supplierFeedback"), feedback);
      if (refresh) WorkRecommendations.attachPage(container, "vendors", id, {});
    } catch (error) {
      if (!container.isConnected || turn !== Router.turn) return;
      container.innerHTML = `<div class="page-header">${this.backLink()}<h1>Supplier ${this.esc(id)}</h1></div>${error && error.status === 403 ? UI.noAccess({ what: "this supplier", error }) : UI.errorState({
        title: "This supplier could not load",
        text: error && error.message && !error.message.startsWith("Request failed") ? error.message : "It may not be in the supplier master, or the code in the address is not right.",
        action: '<a class="btn" href="#/vendors">Back to suppliers</a>',
      })}`;
    }
  },

  supplierFacets(supplier) {
    const score = supplier.score && this.hasEvidence(supplier.score) ? `${supplier.score.score} / 100` : "—";
    const next = supplier.pending_change ? "Approve status change"
      : this.isNew(supplier) && !supplier.identity_checked ? "Check identity"
        : this.isNew(supplier) ? supplier.documents?.ok ? "Activate supplier" : "Review documents" : "View supplier activity";
    return [
      ["Score", this.esc(score)],
      ["Owner", this.esc(supplier.owner_name || (supplier.pending_change ? "Approver" : "Supplier management"))],
      ["Next step", next],
      ["Evidence", supplier.verified ? "Complete" : ""],
      ["Category", this.esc(supplier.category || "—")],
      ["Email", this.esc(supplier.email || "—")],
    ];
  },

  drawDetail(container, id, supplier, profile, terms, contracts, orders, figures) {
    const documents = supplier.documents || { ok: true, on_file: [] };
    const tabs = [
      { key: "overview", label: "Overview", html: this.overviewTab(id, supplier, orders, contracts, profile, figures) },
      { key: "documents", label: "Documents", count: (documents.on_file || []).length, hot: !documents.ok, html: '<div class="doc-main"><div id="supplierDocuments"></div></div>' },
      { key: "bank", label: "Bank", html: '<div class="doc-main"><div id="supplierBank"></div></div>' },
      { key: "orders", label: "Orders", count: orders.length, html: '<div class="doc-main"><div id="supplierPrices"></div><div id="supplierOrders"></div></div>' },
    ];
    const actions = (profile?.can_edit ? '<button type="button" class="btn btn-primary" id="editSupplierDetails">Edit details</button>' : "")
      + (this.statusTransitions(supplier).length
        ? `<button type="button" class="btn${profile?.can_edit ? "" : " btn-primary"}" id="changeSupplierStatus">${this.statusAction(supplier)}</button>` : "");
    const pending = supplier.pending_change;
    const status = this.statusPill(supplier.status) + this.msmeBadge(profile?.fields?.msme_category || figures?.suppliers[0]?.msme);
    container.innerHTML = `
      ${this.backLink()}
      ${UI.objectHeader({ title: supplier.name, number: id, status, amount: UI.wholeMoney(supplier.total_spend), facets: this.supplierFacets(supplier), actions })}
      <div id="supplierFeedback" role="status"></div>
      ${pending ? UI.callout("warning", "Status change pending", `<details><summary>Proposed status change</summary>
        <div>${this.esc(pending.summary)}</div></details>
        ${Auth.can("request.approve", "po.approve", "invoice.approve", "payment.approve", "supplier.activate") ? '<a href="#/decisions">Approvals</a>' : ""}`) : ""}
      <div id="supplierStatus"></div>
      ${UI.tabs("vendorTabs", tabs, this.tabOf?.id === id ? this.tabOf.key : "overview")}`;
    container.querySelector("#changeSupplierStatus")?.addEventListener("click", (event) => {
      const opener = event.currentTarget;
      const host = container.querySelector("#supplierStatus");
      const panel = UI.openPreview(host, { id: "supplierStatusPanel", title: this.statusAction(supplier),
        number: id, status, body: '<div id="supplierStatusForm"></div>' }, { opener });
      this.statusDecision(panel.querySelector("#supplierStatusForm"), id, supplier);
    });
    this.score(document.getElementById("supplierScore"), supplier);
    const activity = this.activity(supplier, profile);
    container.querySelector("#supplierActivity").innerHTML = activity.length
      ? UI.historyTable(activity) : UI.recordEmpty("No supplier activity recorded.");
    this.facts(document.getElementById("supplierFacts"), supplier, profile);
    this.details(document.getElementById("supplierDetails"), id, supplier, profile, terms);
    this.identity(document.getElementById("supplierIdentity"), id, supplier, profile);
    this.scope(document.getElementById("supplierScope"), id, supplier);
    this.documents(document.getElementById("supplierDocuments"), id, supplier, profile);
    this.bank(document.getElementById("supplierBank"), id, supplier, profile);
    this.prices(document.getElementById("supplierPrices"), id, supplier, contracts);
    this.orders(document.getElementById("supplierOrders"), orders);
    this.wireDocuments(id);
    container.querySelector("#editSupplierDetails")?.addEventListener("click", () => {
      container.querySelector("#vendorTabs-tab-overview")?.click();
      const details = container.querySelector("#supplierDetails");
      details.closest("details").open = true;
      details.querySelector("input:not([disabled]), select:not([disabled])")?.focus();
    });
    container.querySelectorAll("[data-supplier-tab]").forEach((button) =>
      button.addEventListener("click", () => {
        const tab = container.querySelector(`#vendorTabs-tab-${button.dataset.supplierTab}`);
        tab?.click();
        tab?.focus();
      }));
    const tabList = document.getElementById("vendorTabs");
    if (tabList) tabList.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-tab]");
      if (button) this.tabOf = { id, key: button.dataset.tab };
    });
  },

  overviewTab(id, supplier, orders, contracts, profile, figures) {
    const score = supplier.score || {};
    const kpis = [
      { label: "On time", value: score.receipts_judged ? `${score.on_time_pct}%` : "—",
        sub: score.receipts_judged ? `${score.on_time} of ${plural(score.receipts_judged, "delivery line")}` : "", tone: "teal" },
      { label: "Quality", value: score.accepted_pct != null ? `${score.accepted_pct}%` : "—",
        sub: score.received_qty ? `${formatQty(score.rejected_qty)} rejected of ${formatQty(score.received_qty)} received` : "", tone: "teal" },
      { label: "Ordered to date", value: UI.wholeMoney(supplier.total_spend), sub: plural(orders.length, "listed order"), tone: "blue" },
      { label: "Flags to review", value: supplier.open_flags ?? "—", tone: "amber" },
    ];
    const active = orders.filter((order) => ["approved", "sent", "acknowledged", "part_received"].includes(order.status));
    const docs = (supplier.documents?.on_file || []).slice(0, 4);
    const own = contracts.filter((contract) => contract.vendor?.id === id);
    return `${UI.kpiRow(kpis, "Supplier activity")}
      <div class="doc-layout u-mt-3">
        <div class="doc-main u-stack">
          ${UI.card({ title: "Spend, last 12 months", sub: "Issued orders before GST", body: Charts.bar({
            title: "Monthly supplier spend from issued orders before GST",
            points: (figures?.spend || []).map((row) => ({ label: UI.month(row.month), value: row.amount })),
            format: (value) => UI.wholeMoney(value),
          }) })}
          ${UI.card({ title: "Open orders", actions: '<button class="btn btn-sm" type="button" data-supplier-tab="orders">All orders</button>',
            body: active.length ? `<ul class="u-plain-list u-stack-sm">${active.slice(0, 5).map((order) => `<li>
              ${UI.documentNumber(order.id, { href: `#/purchase-orders/${encodeURIComponent(order.id)}` })}
              · ${statusBadge(order.status)} · ${UI.wholeMoney(order.amount)}</li>`).join("")}</ul>`
              : UI.recordEmpty("No open orders in the register.") })}
          <details class="more"><summary>Supplier score</summary><div id="supplierScore"></div></details>
          <details class="more"><summary>Details and contacts</summary><div id="supplierDetails"></div></details>
          <div id="supplierIdentity"></div>
          <details class="more"><summary>Approved categories</summary><div id="supplierScope"></div></details>
        </div>
        <aside class="doc-side u-stack">
          ${this.scoreInsight(supplier) || UI.card({ title: "AI insight", body: UI.recordEmpty("No data yet") })}
          ${UI.card({ title: "Documents", actions: '<button class="btn btn-sm" type="button" data-supplier-tab="documents">All documents</button>',
            body: docs.length ? `<ul class="u-plain-list u-stack-sm">${docs.map((doc) =>
              `<li>${this.esc(doc.type)} · ${doc.expired ? "Expired" : doc.verified ? "Verified" : "Waiting for verification"}
                ${doc.expires_on ? ` · ${UI.date(doc.expires_on)}` : ""}</li>`).join("")}</ul>` : UI.recordEmpty("No documents recorded.") })}
          ${UI.card({ title: "Contracts", body: own.length ? `<ul class="u-plain-list u-stack-sm">${own.slice(0, 4).map((contract) =>
            `<li>${UI.documentNumber(contract.id, { href: `#/contracts/${encodeURIComponent(contract.id)}` })}
              · Until ${UI.date(contract.end_date)} · ${UI.wholeMoney(contract.used)} used of ${UI.wholeMoney(contract.value)}</li>`).join("")}</ul>`
            : UI.recordEmpty("No data yet") })}
          ${UI.card({ title: "MSME payments", body: profile?.fields?.agreed_payment_days != null && this.msmeBadge(profile.fields.msme_category)
            ? UI.facts([["Agreed payment period", plural(profile.fields.agreed_payment_days, "day")]]) : UI.recordEmpty("No data yet") })}
          ${profile?.bank ? UI.card({ title: "Bank details", body: UI.facts([
            ["Account", this.esc(profile.bank.account)], ["IFSC", this.esc(profile.bank.ifsc)],
            ["Verification", profile.bank.verified ? "Verified" : "Pending verification"],
          ]) }) : ""}
          ${UI.card({ title: "History", body: '<div id="supplierActivity"></div>' })}
          <div id="supplierFacts"></div>
        </aside>
      </div>`;
  },

  details(box, id, supplier, profile, terms, refresh = (result) => this.detail(document.getElementById("appContent"), id, result, true)) {
    if (!box) return;
    if (!profile) {
      box.innerHTML = UI.card({ title: "Details", body: UI.errorState({ title: "The editable record could not load", text: "Documents and the rest of this page are still available. Reload to try the details again.", compact: true }) });
      return;
    }
    const frozen = new Set(profile.frozen_fields || []);
    const fields = profile.fields || {};
    box.innerHTML = UI.card({
      title: "Details and Contacts",
      sub: profile.can_edit ? "The primary contact receives quotation requests and order mail." : "Read only: you do not have permission to edit this supplier.",
      body: `<form id="supplierDetailsForm">
        <div class="form-grid">
          ${this.FIELDS.map(([key, label, kind]) => this.field(key, label, kind, fields[key], terms, !profile.can_edit || frozen.has(key))).join("")}
        </div>
        ${frozen.size ? '<p class="help">PAN, GST and MSME details are locked while the supplier is in use. Put it under review first.</p>' : ""}
        <span id="detailsNote" class="field-error" role="alert"></span>
        ${profile.can_edit ? UI.formActions({ primary: '<button type="submit" class="btn btn-primary" id="saveSupplierDetails">Save details</button>' }) : ""}
      </form>
      `,
    });
    const form = box.querySelector("#supplierDetailsForm");
    if (form && profile.can_edit) form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const note = box.querySelector("#detailsNote");
      const button = box.querySelector("#saveSupplierDetails");
      button.disabled = true;
      try {
        const result = await API.putJSON(`/api/vendors/${encodeURIComponent(id)}`, this.collect(form));
        if (!result.ok) { note.textContent = result.data.detail || "The details were not saved."; return; }
        UI.actionToast({ outcome: result.data.changed?.length ? "Supplier details saved" : "Supplier details are up to date", detail: supplier.name, href: this.href(id) });
        if (box.isConnected) refresh();
      } catch { note.textContent = "The server could not be reached. Nothing was saved."; }
      finally { button.disabled = false; }
    });
  },

  /** The account money is paid into: what is on file, who checked it, and the two changes a person may ask for. */
  bank(box, id, supplier, profile, refresh = (result) => this.detail(document.getElementById("appContent"), id, result, true)) {
    if (!box) return;
    if (!profile) {
      box.innerHTML = UI.card({ title: "Bank Account", body: UI.errorState({ title: "The editable record could not load", text: "The account on file cannot be read right now. Reload to try again.", compact: true }) });
      return;
    }
    const bank = profile.bank;
    const verified = bank && bank.verified
      ? `Verified${bank.method ? ` by ${this.esc(String(bank.method).replace(/_/g, " "))}` : ""}${bank.verified_at ? ` on ${this.esc(UI.date(bank.verified_at))}` : ""}`
      : "Not verified. Nothing is paid into it until a second person checks it.";
    box.innerHTML = UI.card({
      title: "Bank Account",
      body: `${bank ? `<dl class="facts">
          <div><dt>Account number</dt><dd>${this.esc(bank.account)}</dd></div>
          <div><dt>IFSC</dt><dd>${this.esc(bank.ifsc)}</dd></div>
          <div><dt>State</dt><dd>${verified}</dd></div>
        </dl>` : '<p class="cell-muted">No bank account is on file.</p>'}
        ${bank ? `<div class="form-actions">${profile.can_verify_bank ? '<button type="button" class="btn" id="openBankVerify" aria-expanded="false" aria-controls="bankVerifyWrap">Verify this account</button>' : ""}</div>
        <div id="bankVerifyWrap" hidden>
          ${profile.can_verify_bank ? `<form id="bankVerifyForm" class="form-grid">
            <label>How it was checked<select name="bankMethod">${(profile.bank_methods || []).map((method) => `<option value="${this.esc(method)}">${this.esc(String(method).replace(/_/g, " "))}</option>`).join("")}</select></label>
            <label>Proof the account was checked against<input type="file" name="proof" accept=".pdf,.png,.jpg,.jpeg" required></label>
            ${UI.formActions({ primary: '<button type="submit" class="btn btn-primary" id="verifySupplierBank">Verify bank account</button>' })}
          </form>` : ""}
          <span id="bankVerifyNote" class="field-error" role="alert"></span>
        </div>` : ""}
        <div class="form-actions">${profile.can_edit ? `<button type="button" class="btn" id="openBankChange" aria-expanded="false" aria-controls="bankChangeWrap">${supplier.status === "draft" ? "Set a bank account" : "Ask to change the account"}</button>` : ""}</div>
        <div id="bankChangeWrap" hidden>
          ${profile.can_edit ? `<form id="bankChangeForm" class="form-grid">
            <label>Read from cheque or bank letter<input type="file" name="bankDocument" accept=".pdf,.png,.jpg,.jpeg"></label>
            <div style="grid-column: 1 / -1;" data-bank-draft role="status"></div>
            <label>New account number<input name="account_no" autocomplete="off" required></label>
            <label>IFSC<input name="ifsc" autocomplete="off" required></label>
            ${supplier.status !== "draft" ? '<label>Reason for the change<input name="reason" required></label>' : ""}
            ${UI.formActions({ primary: `<button type="submit" class="btn btn-primary" id="changeSupplierBank">${supplier.status === "draft" ? "Set bank account" : "Request bank change"}</button>` })}
          </form>` : ""}
          <span id="bankChangeNote" class="field-error" role="alert"></span>
          ${supplier.status !== "draft" ? '<p class="help">Bank changes require independent approval and verification.</p>' : ""}
        </div>`,
    });
    this.revealOn(box.querySelector("#openBankVerify"), "bankVerifyWrap", box);
    this.revealOn(box.querySelector("#openBankChange"), "bankChangeWrap", box);
    const verify = box.querySelector("#bankVerifyForm");
    if (verify) verify.addEventListener("submit", async (event) => {
      event.preventDefault();
      const note = (text) => this.showNote(box, "bankVerifyNote", text);
      const proof = verify.elements.proof;
      if (!proof.files.length) { note("Attach the proof the account was checked against."); return; }
      const data = new FormData();
      data.append("method", verify.elements.bankMethod.value);
      data.append("file", proof.files[0]);
      const result = await API.upload(`/api/vendors/${encodeURIComponent(id)}/bank/${bank.id}/verify`, data, {
        inputs: [proof], buttons: [verify.querySelector("button")], href: this.href(id), success: () => "uploaded. The bank account is verified on the supplier record.",
      });
      if (!result.ok) { note(result.data.detail || "The bank account was not verified."); return; }
      const feedback = { title: "Bank proof uploaded", detail: "Verified account is on the supplier record." };
      if (box.isConnected) refresh(feedback);
    });
    const change = box.querySelector("#bankChangeForm");
    if (change) change.elements.bankDocument.addEventListener("change", () => this.readBankDocument(change, id));
    if (change) change.addEventListener("submit", async (event) => {
      event.preventDefault();
      const note = (text) => this.showNote(box, "bankChangeNote", text);
      const data = { account_no: change.elements.account_no.value.trim(), ifsc: change.elements.ifsc.value.trim(), reason: change.elements.reason ? change.elements.reason.value.trim() : "" };
      change.querySelector("button").disabled = true;
      try {
        const result = await this.sendBankChange(id, data, supplier.status === "draft" ? null : change.elements.bankDocument.files[0]);
        if (!result.ok) { note(result.data.detail || "The bank account was not changed."); return; }
        const waiting = Boolean(result.data.proposal);
        const feedback = { title: waiting ? "Bank change sent for approval" : "Bank account saved",
          detail: waiting ? "Waiting for an independent approver." : "Ready for independent verification." };
        UI.actionToast({ outcome: feedback.title, detail: supplier.name, next: { message: feedback.detail }, href: this.href(id) });
        refresh(feedback);
      } catch { note("The server could not be reached. Nothing was changed."); }
      finally { change.querySelector("button").disabled = false; }
    });
  },

  /** The bank change: JSON as before, or, with the document that was read, the buyer's bank change that carries it as its
   * evidence (a pending change Finance can check against it). A supplier still in draft has no pending change to attach to. */
  sendBankChange(id, data, file) {
    if (!file) return API.postJSON(`/api/vendors/${encodeURIComponent(id)}/bank`, data);
    const form = new FormData();
    Object.entries(data).forEach(([key, value]) => form.append(key, value));
    form.append("evidence", file, file.name);
    return API.postForm(`/api/suppliers/${encodeURIComponent(id)}/bank-candidates`, form);
  },

  /** What a cheque or bank letter says, as a draft for the person to check: nothing is saved until the form is sent. */
  bankDraftHtml(draft) {
    const verdict = FinKit.nameVerdict(draft.name_check);
    const holder = [["Account holder", this.esc(draft.holder_name || "")], ["Bank", this.esc([draft.bank_name, draft.branch].filter(Boolean).join(", "))],
      ["Compared with", this.esc(verdict.against)]];
    const doubts = [...Object.values(draft.problems || {}), ...(draft.notes || [])]; // problems: field -> sentence
    return UI.callout(verdict.tone, verdict.words, UI.facets(holder))
      + (doubts.length ? UI.callout("warning", "Check before sending", `<ul class="u-plain-list">${doubts.map((doubt) => `<li>${this.esc(doubt)}</li>`).join("")}</ul>`) : "");
  },

  async readBankDocument(form, id) {
    const input = form.elements.bankDocument;
    const out = form.querySelector("[data-bank-draft]");
    const file = input.files[0];
    out.innerHTML = "";
    if (!file) return;
    const data = new FormData();
    data.append("file", file, file.name);
    const result = await API.upload(`/api/suppliers/${encodeURIComponent(id)}/bank-document`, data, { inputs: [input], success: false });
    if (!form.isConnected) return;
    if (!result.ok) { out.innerHTML = UI.callout("danger", "The document was not read", `<p>${this.esc(FinKit.errorText(result, "Try another file, or type the details."))}</p>`); return; }
    const draft = result.data;
    if (draft.account_no) form.elements.account_no.value = draft.account_no;
    if (draft.ifsc) form.elements.ifsc.value = draft.ifsc;
    out.innerHTML = this.bankDraftHtml(draft);
  },

  documents(box, id, supplier, profile, refresh = (result) => this.detail(document.getElementById("appContent"), id, result, true)) {
    if (!box || !supplier.documents) return;
    const documents = supplier.documents;
    const files = (profile && profile.files) || {};
    const problemHtml = [
      ...(documents.problems || []).map((problem) => UI.callout("danger", "", this.esc(problem))),
      ...(documents.warnings || []).map((warning) => UI.callout("warning", "", this.esc(warning))),
    ].join("");
    const rows = (documents.on_file || []).map((document) => {
      const file = files[String(document.id)];
      return `<tr>
        <td>${this.esc(document.type)}</td>
        <td>${this.esc(document.number || "—")}</td>
        <td>${document.expires_on ? this.esc(UI.date(document.expires_on)) : "—"}${document.expired ? ` ${UI.pill("Expired", "blocked")}` : ""}</td>
        <td>${file ? `<button type="button" class="btn btn-sm document-file" data-file="${this.esc(file.id)}" data-name="${this.esc(file.filename)}">${this.esc(file.filename)}</button>` : supplier.can_add_documents ? `<label class="btn btn-sm">Attach scan<input type="file" class="document-attach" data-id="${document.id}" accept=".pdf,.png,.jpg,.jpeg" hidden></label>` : '<span class="cell-muted">No scan</span>'}</td>
        <td>${document.verified ? UI.pill("Verified", "done") : supplier.can_verify_documents ? `<button type="button" class="btn btn-sm document-verify" data-id="${document.id}">Verify</button>` : UI.pill("Not verified", "waiting")}</td>
      </tr>`;
    }).join("");
    box.innerHTML = UI.card({
      title: "Documents",
      sub: documents.ok ? "The required evidence is complete." : "This supplier cannot be used until the blocking evidence is fixed.",
      foot: !supplier.can_add_documents && !supplier.can_verify_documents ? '<p class="help">Your role can read these documents. Adding and checking them is for the purchasing and accounts payable teams.</p>' : "",
      actions: supplier.can_add_documents ? '<button type="button" class="btn btn-sm" id="openDocumentAdd" aria-expanded="false" aria-controls="documentAddWrap">Add document</button>' : "",
      body: `${problemHtml}
        ${rows ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Document</th><th>Number</th><th>Expires</th><th>Scan</th><th>Check</th></tr></thead><tbody>${rows}</tbody></table></div>` : '<p class="cell-muted">No documents are on file.</p>'}
        <div id="documentAddWrap" hidden style="margin-top:var(--space-3);">
          ${supplier.can_add_documents ? `<form id="documentAddForm" class="form-grid">
            <label>Document type<select name="type"><option value="pan">PAN card</option><option value="gst_cert">GST certificate</option><option value="udyam">Udyam certificate</option><option value="cancelled_cheque">Bank proof</option><option value="msme_agreement">MSME agreement</option><option value="iso">ISO certificate</option><option value="licence">Licence</option><option value="insurance">Insurance</option></select></label>
            <label>Number<input name="number"></label>
            ${UI.filterDateField({ label: "Expires on", name: "expires_on" })}
            ${UI.formActions({ primary: '<button type="submit" class="btn btn-primary" id="addSupplierDocument">Add document</button>' })}
          </form>` : ""}
          <span id="documentNote" class="field-error" role="alert"></span>
          <p class="help">Attach a scan for verification.</p>
        </div>`,
    });
    const note = (text) => this.showNote(box, "documentNote", text);
    this.revealOn(box.querySelector("#openDocumentAdd"), "documentAddWrap", box);
    box.querySelectorAll(".document-attach").forEach((input) => input.addEventListener("change", async () => {
      if (!input.files.length) return;
      const data = new FormData(); data.append("file", input.files[0]);
      const result = await API.upload(`/api/vendors/${encodeURIComponent(id)}/documents/${input.dataset.id}/file`, data, {
        inputs: [input], href: this.href(id), success: () => "attached. The supplier document is ready for review.",
      });
      if (!result.ok) { note(result.data.detail || "The scan was not attached."); return; }
      const feedback = { title: "Scan attached", detail: "The document is ready for review." };
      if (box.isConnected) refresh(feedback);
    }));
    box.querySelectorAll(".document-verify").forEach((button) => button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const result = await API.postJSON(`/api/vendors/${encodeURIComponent(id)}/documents/${button.dataset.id}/verify`, { verified: true });
        if (!result.ok) { note(result.data.detail || "The document was not verified."); return; }
        UI.actionToast({ outcome: "Document verified", detail: supplier.name, href: this.href(id) });
        if (box.isConnected) refresh();
      } catch { note("The server could not be reached. Nothing was verified."); }
      finally { button.disabled = false; }
    }));
    const form = box.querySelector("#documentAddForm");
    if (form) this.prepareOptionalDate(form.elements.expires_on);
    if (form) form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const expires = this.optionalDate(form.elements.expires_on);
      if (expires === undefined) return;
      const result = await API.postJSON(`/api/vendors/${encodeURIComponent(id)}/documents`, {
        type: form.elements.type.value, number: form.elements.number.value.trim(), expires_on: expires,
      }).catch(() => ({ ok: false, data: { detail: "The server could not be reached. Nothing was added." } }));
      if (!result.ok) { note(result.data.detail || "The document was not added."); return; }
      UI.actionToast({ outcome: "Document added", detail: supplier.name, next: { message: "Attach its scan" }, href: this.href(id) });
      if (box.isConnected) refresh();
    });
  },

  async identity(box, id, supplier, profile, refresh = (result) => this.detail(document.getElementById("appContent"), id, result, true)) {
    const needsCheck = this.isNew(supplier);
    if (!box || !supplier.identity || !(needsCheck || supplier.identity.checked || supplier.identity.flags?.length)) return;
    const identity = supplier.identity;
    const files = (profile && profile.files) || {};
    const proofs = (supplier.documents && supplier.documents.on_file || []).filter((document) => files[String(document.id)]);
    const canCheck = needsCheck && !identity.checked && supplier.can_check_identity;
    const methods = canCheck ? (await API.getJSON(`/api/vendors/${encodeURIComponent(id)}/identity`).catch(() => null))?.methods || [] : [];
    if (!document.body.contains(box)) return;
    const flags = identity.flags || [];
    box.innerHTML = UI.card({
      title: "Identity Check",
      sub: identity.checked ? `Checked by ${this.esc(UI.person(identity.checked_by, identity.checked_by_name, "reviewer"))} on ${this.esc(UI.date(identity.checked_at))}` : "An independent person checks the supplier's identity before activation.",
      body: `${identity.checked ? `<p>${this.esc(String(identity.method || "").replace(/_/g, " "))}${identity.documents?.length ? ` · Proof ${this.esc(identity.documents.join(", "))}` : ""}${identity.note ? ` · ${this.esc(identity.note)}` : ""}</p>` : ""}
        ${identity.registered_by ? `<details class="more"><summary>Registered by ${this.esc(UI.person(identity.registered_by, identity.registered_by_name, "User"))}</summary>
          <div class="help">A different person checks its identity and clears its flags.</div></details>` : ""}
        ${flags.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Flag</th><th>Matched with</th><th>What matched</th><th>State</th></tr></thead><tbody>${flags.map((flag) => `<tr>
          <td>${this.esc(String(flag.kind).replace(/_/g, " "))}</td><td>${this.esc(flag.other_name || flag.other_ref || "—")}</td><td>${this.esc(flag.detail || "—")}</td>
          <td>${flag.cleared_at ? `Cleared by ${this.esc(flag.cleared_by)}: ${this.esc(flag.clear_reason || "")}` : supplier.can_check_identity ? `<label class="field"><span>Reason for clearing the flag</span><input class="flag-reason" data-id="${flag.id}" required></label><button type="button" class="btn btn-sm flag-clear" data-id="${flag.id}">Clear flag</button>` : UI.pill("Open", "blocked")}</td>
        </tr>`).join("")}</tbody></table></div>` : ""}
        ${canCheck ? `<form id="identityCheckForm" class="form-grid" novalidate style="margin-top:var(--space-3);">
          ${this.identityFields(methods.length ? "supplierIdentityMethods" : "")}
          ${methods.length ? `<datalist id="supplierIdentityMethods">${methods.map((method) => `<option value="${this.esc(method)}">${this.esc(String(method).replace(/_/g, " "))}</option>`).join("")}</datalist>` : ""}
          ${proofs.length ? `<fieldset class="field"><legend>Proof used (optional)</legend>${proofs.map((document) => `<label><input type="checkbox" name="proof" value="${files[String(document.id)].id}"> ${this.esc(document.type)}</label>`).join("")}</fieldset>` : ""}
          ${UI.formActions({ primary: '<button type="submit" class="btn btn-primary" id="recordIdentityCheck">Record identity check</button>' })}
        </form>` : ""}<span id="identityNote" class="field-error" role="alert"></span>`,
    });
    const note = (text) => { const target = box.querySelector("#identityNote"); if (target) target.textContent = text; };
    box.querySelectorAll(".flag-clear").forEach((button) => button.addEventListener("click", async () => {
      const reason = box.querySelector(`.flag-reason[data-id="${button.dataset.id}"]`).value.trim();
      if (!reason) { note("A reason is needed to clear a flag."); return; }
      button.disabled = true;
      const result = await API.postJSON(`/api/vendors/${encodeURIComponent(id)}/flags/${button.dataset.id}/clear`, { reason }).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
      if (!result.ok) { note(result.data.detail || "The flag was not cleared."); button.disabled = false; return; }
      UI.actionToast({ outcome: "Identity flag cleared", detail: supplier.name, next: { message: "Review the remaining onboarding checks" }, href: this.href(id) });
      if (box.isConnected) refresh();
    }));
    const form = box.querySelector("#identityCheckForm");
    if (form) form.addEventListener("submit", async (event) => {
      event.preventDefault();
      for (const field of [form.elements.method, form.elements.note]) {
        const empty = !field.value.trim();
        UI.fieldError(field, empty ? "Fill in this field." : "");
        if (empty) { field.focus(); return; }
      }
      const send = form.querySelector("#recordIdentityCheck");
      send.disabled = true;
      note("");
      try {
        const [result] = await this.submitBatch("verify", {
          supplier_codes: [id],
          method: form.elements.method.value.trim(),
          document_ids: [...form.querySelectorAll('input[name="proof"]:checked')].map((input) => Number(input.value)),
          note: form.elements.note.value.trim(),
        });
        if (result.status === "refused") { note(result.reason); return; }
        UI.actionToast({ outcome: "Identity check recorded", detail: supplier.name, next: { message: "Review activation readiness" }, href: this.href(id) });
        if (box.isConnected) refresh();
      } catch (error) {
        note(error.message || "The identity check could not be recorded.");
      } finally {
        send.disabled = false;
      }
    });
  },

  async scope(box, id, supplier) {
    if (!box) return;
    const rows = supplier.approved_for || [];
    box.innerHTML = UI.card({
      title: "Approved Categories and Regions",
      body: `${rows.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Category</th><th>From</th><th>Where</th></tr></thead><tbody>${rows.map((row) => `<tr><td>${this.esc(row.name || (rows.length === 1 ? supplier.category : "") || "Category")} <span class="doc-no cell-muted">${this.esc(row.code)}</span></td><td>${row.approved_from ? this.esc(UI.date(row.approved_from)) : "—"}</td><td>${this.esc(row.where)}</td></tr>`).join("")}</tbody></table></div>` : '<p class="cell-muted">Not approved for any category. It cannot be asked to quote.</p>'}
        <div style="margin-top:var(--space-3);">${supplier.can_propose ? '<button type="button" class="btn" id="openSupplierScope">Request a change</button>' : ""}</div><div id="supplierScopeForm"></div>`,
    });
    const open = box.querySelector("#openSupplierScope");
    if (!open) return;
    open.addEventListener("click", async () => {
      const form = box.querySelector("#supplierScopeForm");
      if (form.innerHTML) { form.innerHTML = ""; return; }
      form.innerHTML = UI.loadingState(2, "Loading regions.");
      let regions = [];
      try { regions = await API.getJSON("/api/regions"); } catch { /* everywhere remains available */ }
      if (!document.body.contains(form)) return;
      const places = regions.flatMap((region) => [[`r:${region.code}`, `${region.name} (region)`], ...(region.locations || []).map((location) => [`l:${location.code}`, location.name])]);
      form.innerHTML = `<form class="form-grid" style="margin-top:var(--space-3);">
        <label>Category<input name="category" placeholder="For example, PKG" required></label>
        ${UI.filterDateField({ label: "Approved from", name: "approved_from" })}
        <label>Where it applies<select name="where" multiple size="${Math.min(6, Math.max(2, places.length))}"><option value="">Everywhere</option>${places.map(([value, label]) => `<option value="${this.esc(value)}">${this.esc(label)}</option>`).join("")}</select></label>
        <label>Reason for the change<input name="reason" required></label>
        ${UI.formActions({ primary: '<button type="submit" class="btn btn-primary" id="sendSupplierScope">Send for approval</button>' })}
        <span id="supplierScopeNote" class="field-error" role="alert"></span>
      </form><p class="help">Leave locations blank to request approval for all locations.</p>`;
      const editor = form.querySelector("form");
      this.prepareOptionalDate(editor.elements.approved_from);
      editor.addEventListener("submit", async (event) => {
        event.preventDefault();
        const from = this.optionalDate(editor.elements.approved_from);
        if (from === undefined) return;
        const selected = [...form.querySelector('select[name="where"]').selectedOptions].map((option) => option.value).filter(Boolean);
        const result = await API.postJSON(`/api/vendors/${encodeURIComponent(id)}/categories`, {
          category: editor.elements.category.value.trim().toUpperCase(),
          approved_from: from,
          scope: { regions: selected.filter((value) => value.startsWith("r:")).map((value) => value.slice(2)), locations: selected.filter((value) => value.startsWith("l:")).map((value) => value.slice(2)) },
          reason: editor.elements.reason.value.trim(),
        }).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
        const note = form.querySelector("#supplierScopeNote");
        note.textContent = result.ok ? "Waiting for independent approval." : result.data.detail || "The change request was not sent.";
        if (result.ok) {
          editor.reset();
          UI.actionToast({ outcome: "Category change sent for approval", detail: supplier.name, href: this.href(id) });
        }
      });
    });
  },

  async prices(box, id, supplier, contracts) {
    if (!box) return;
    const own = contracts.filter((contract) => contract.vendor && contract.vendor.id === id);
    if (!own.length) {
      box.innerHTML = UI.card({ title: "Contract Prices", body: UI.emptyState({ title: "No contract prices on file", text: "A rate contract and an active price version will appear here.", compact: true, icon: "ti-file-invoice" }) });
      return;
    }
    box.innerHTML = UI.card({ title: "Contract Prices", body: UI.loadingState(4, "Loading this supplier's contract prices.") });
    const results = await Promise.allSettled(own.map((contract) => API.getContract(contract.id)));
    if (!document.body.contains(box)) return;
    const prices = [];
    results.forEach((result, index) => {
      if (result.status !== "fulfilled" || result.value.error) return;
      (result.value.prices || []).filter((price) => price.status !== "withdrawn").forEach((price) => prices.push({ ...price, contract: own[index] }));
    });
    const body = prices.length
      ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Item</th><th>Contract</th><th>Price</th><th>Where</th><th>Valid</th><th>Version</th><th><span class="sr-only">Price view</span></th></tr></thead><tbody>${prices.map((price) => `<tr>
          <td>${Auth.can("master.view") ? `<a href="#/items/${encodeURIComponent(price.item_code)}">${this.esc(price.name || "Item")}</a>` : this.esc(price.name || "Item")}</td>
          <td><a href="#/contracts/${encodeURIComponent(price.contract.id)}">${this.esc(price.contract.title)}</a></td>
          <td>${UI.money(price.price, true)} <span class="cell-muted">/ ${this.esc(UI.unit(price.uom) || "unit")}</span></td>
          <td>${this.esc(price.where || "everywhere")}</td>
          <td>${price.valid_from ? this.esc(UI.date(price.valid_from)) : "—"} → ${price.valid_to ? this.esc(UI.date(price.valid_to)) : "—"}</td>
          <td>${this.esc(price.version)} ${price.status === "draft" ? UI.pill("Draft", "waiting") : price.status === "active" ? UI.pill("In force", "done") : this.esc(price.status)}</td>
          <td><button type="button" class="btn btn-sm supplier-price-view" data-item="${this.esc(price.item_code)}" data-location="${this.esc(price.location_code || "")}"${this.may("price.view") ? "" : ' disabled title="Only a role with price view can open this."'}>Price view</button></td>
        </tr>`).join("")}</tbody></table></div>`
      : UI.emptyState({ title: "No price records yet", text: "The contract exists, but no price version has been entered.", compact: true, icon: "ti-file-invoice" });
    box.innerHTML = UI.card({ title: "Contract Prices", body: `${results.some((result) => result.status === "rejected") ? UI.callout("warning", "Some contracts could not load", "The prices that did load are shown below.") : ""}${body}<div id="supplierPriceView"></div>` });
    box.querySelectorAll(".supplier-price-view").forEach((button) => button.addEventListener("click", () => PriceView.open(document.getElementById("supplierPriceView"), button.dataset.item, button.dataset.location || null)));
  },

  orders(box, orders) {
    if (!box) return;
    box.innerHTML = UI.card({
      title: "Purchase orders",
      body: orders.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Order</th><th>Placed</th><th>Status</th><th>Amount</th></tr></thead><tbody>${orders.map((order) => `<tr>
        <td>${UI.documentNumber(order.id, { href: `#/purchase-orders/${encodeURIComponent(order.id)}` })}</td>
        <td>${order.created_at ? this.esc(UI.date(order.created_at)) : "—"}</td>
        <td>${statusBadge(order.status)}${order.held ? ` ${UI.pill("Held", "blocked")}` : ""}</td>
        <td>${UI.wholeMoney(order.amount)}</td>
      </tr>`).join("")}</tbody></table></div>` : UI.emptyState({ title: "No purchase orders yet", text: "Orders placed with this supplier will appear here.", compact: true, icon: "ti-shopping-cart" }),
    });
  },

  /** A score rests on deliveries (or price comparisons); with none it is not shown, so no number is made up from nothing. */
  hasEvidence(score) {
    return Number(score.receipts_judged) > 0 || Number(score.received_qty) > 0;
  },

  score(box, supplier) {
    if (!box) return;
    const score = supplier.score;
    const risk = supplier.risk || {};
    if (!score) { box.innerHTML = ""; return; }
    if (!this.hasEvidence(score)) {
      box.innerHTML = UI.card({ title: "Supplier Score", body: UI.emptyState({ title: "No deliveries yet", text: "There is no score until this supplier has delivered against an order. Nothing is estimated in the meantime.", icon: "ti-truck-delivery", compact: true }) });
      return;
    }
    const components = [
      ["Price", score.price, score.weights && score.weights.price, `${this.esc(plural(score.price_items_compared, "item"))} compared; ${this.esc(score.price_gap_pct)}% above the lowest on average`],
      ["Delivery", score.delivery, score.weights && score.weights.delivery, `${this.esc(score.on_time)} of ${this.esc(score.receipts_judged)} deliveries on time; ${this.esc(score.acknowledged_quickly)} of ${this.esc(score.acknowledged)} orders acknowledged quickly`],
      ["Quality", score.quality, score.weights && score.weights.quality, `${score.accepted_pct ? `${this.esc(score.accepted_pct)}% accepted` : "No deliveries yet"}; ${this.esc(score.rejected_qty)} rejected of ${this.esc(score.received_qty)} received`],
    ];
    box.innerHTML = UI.card({
      title: `Supplier score: ${this.esc(score.score)} of 100`,
      body: `<dl class="facts facts-stack">${components.map(([label, value, weight, detail]) => `<div><dt>${label}</dt><dd>${this.esc(value)} <span class="cell-muted">· weight ${this.esc(weight)}</span><div class="help">${detail}</div></dd></div>`).join("")}</dl>
        <details class="more"><summary>Risk evidence</summary>
        <dl class="facts facts-stack">
          <div><dt>Risk level</dt><dd>${this.esc(risk.risk_level || "—")}</dd></div>
          <div><dt>Late deliveries</dt><dd>${this.esc(risk.late_delivery_rate_pct)}%</dd></div>
          <div><dt>Above the lowest price</dt><dd>${this.esc(risk.price_volatility_pct)}%</dd></div>
          <div><dt>Flagged incidents</dt><dd>${this.esc(risk.flagged_incidents)}</dd></div>
        </dl></details>`,
    });
  },

  activatesSupplier(supplier, value) {
    return value === "active" && this.isNew(supplier);
  },

  statusAction(supplier) {
    return supplier.can_activate ? "Activate supplier" : "Change status";
  },

  statusTransitions(supplier) {
    const transitions = {
      draft: [["active", "Activate"]], active: [["blocked", "Block"], ["draft", "Put under review"]],
      blocked: [["active", "Reactivate"]], prospect: [["active", "Activate"], ["blocked", "Block"]],
    };
    return (transitions[supplier.status] || []).filter(([value]) => this.activatesSupplier(supplier, value)
      ? supplier.can_activate : supplier.can_propose && !supplier.pending_change);
  },

  statusDecision(box, id, supplier, refresh = (result) => this.detail(document.getElementById("appContent"), id, result, true)) {
    const transitions = this.statusTransitions(supplier);
    box.innerHTML = UI.formSection("Status change", `<div class="form-grid">
      <label>Requested status<select id="supplierStatusTo">${transitions.map(([value, label]) => `<option value="${value}">${label}</option>`).join("")}</select></label>
      <label>Reason<input id="supplierStatusReason" required></label>
    </div>
    ${UI.formActions({ primary: '<button type="button" class="btn btn-primary" id="sendSupplierStatus"></button>' })}
    <div id="supplierStatusNote" class="field-error" role="alert"></div>`);
    const send = box.querySelector("#sendSupplierStatus");
    if (!send) return;
    const status = box.querySelector("#supplierStatusTo");
    const label = () => { send.textContent = this.activatesSupplier(supplier, status.value) ? "Activate supplier" : "Send for approval"; };
    status.addEventListener("change", label);
    label();
    send.addEventListener("click", async () => {
      const reasonField = box.querySelector("#supplierStatusReason");
      const reason = reasonField.value.trim();
      const note = box.querySelector("#supplierStatusNote");
      UI.fieldError(reasonField, reason ? "" : "Enter a reason.");
      if (!reason) { reasonField.focus(); return; }
      send.disabled = true;
      const result = await API.postJSON(`/api/vendors/${encodeURIComponent(id)}/status`, { to: status.value, reason }).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
      if (!result.ok) { note.textContent = result.data.detail || "The status change was not sent."; send.disabled = false; return; }
      const active = result.data.status === "active";
      UI.actionToast({ outcome: active ? "Supplier activated" : "Status change sent for approval",
        detail: supplier.name, next: { message: active ? "Available for buying" : "Waiting for independent approval" }, href: this.href(id) });
      const panel = box.closest("#supplierStatusPanel");
      if (panel) UI.moveToasts(panel);
      if (box.isConnected) refresh();
    });
  },

  facts(box, supplier, profile) {
    if (!box) return;
    const fields = (profile && profile.fields) || {};
    box.innerHTML = UI.card({
      title: "Record Facts",
      body: UI.facts([
        ["Legal name", this.esc(supplier.legal_name || fields.legal_name || "—")],
        ["Supplier code", `<span class="doc-no">${this.esc(supplier.id)}</span>`],
        ["GSTIN", this.esc(fields.gstin || supplier.gstin || "—")],
        ["PAN", this.esc(fields.pan || supplier.pan || "—")],
        ["MSME category", this.esc(this.CHOICES.msme.find(([key]) => key === (fields.msme_category || supplier.msme_category))?.[1] || "—")],
        ["Payment terms", this.esc(Terms.payment(fields.payment_terms_code || supplier.payment_terms_code))],
        ["Primary contact", this.esc(fields.contact_name || "—")],
        ["Phone", this.esc(fields.phone || "—")],
        ["Address", this.esc([fields.address, fields.city, fields.pincode].filter(Boolean).join(", ") || "—")],
      ]),
    });
  },

  async wireDocuments(id, container = document.getElementById("supplierDocuments")) {
    if (!container) return;
    container.querySelectorAll(".document-file").forEach((link) => link.addEventListener("click", async (event) => {
      event.preventDefault();
      try {
        const response = await Auth.fetch(`/api/files/${encodeURIComponent(link.dataset.file)}`);
        if (!response.ok) throw new Error("download failed");
        const url = URL.createObjectURL(await response.blob());
        const anchor = document.createElement("a");
        anchor.href = url; anchor.download = link.dataset.name || "document"; anchor.click();
        setTimeout(() => URL.revokeObjectURL(url), 10000);
      } catch { UI.toast("The document could not be downloaded.", "danger"); }
    }));
  },
};
