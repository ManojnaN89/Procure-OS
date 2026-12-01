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
  status: "",
  tabOf: null,

  esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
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

  async list(container, onboarding, search = "") {
    const canOnboard = this.may("supplier.propose");
    const statuses = onboarding
      ? [["", "In progress"], ["draft", "Under review"], ["prospect", "Prospects"]]
      : [["", "All"], ["active", "Active"], ["draft", "Under review"], ["prospect", "Prospects"], ["blocked", "Blocked"]];
    const initial = onboarding ? "" : this.status;
    container.innerHTML = `
      <div class="page-header page-header-row">
        <h1>${onboarding ? "Onboarding" : this.esc(Labels.term("supplier", 2))}</h1>
        ${canOnboard ? '<div class="page-actions"><button type="button" class="btn btn-primary" id="newSupplierBtn">Onboard supplier</button></div>' : ""}
      </div>
      <div class="table-toolbar"><label class="table-search"><span class="sr-only">Search suppliers</span>
        <input id="listSearch" type="search" placeholder="Search suppliers" value="${this.esc(search)}"></label></div>
      <div id="vendorFilters">${UI.filterChips({
        label: "Supplier status",
        items: statuses.map(([key, label]) => ({ key, label, active: key === initial })),
      })}</div>
      <div class="cell-muted u-mb-3" id="supplierSummary" role="status"></div>
      <div id="tableWrap">${UI.skeletonRows(5, "Loading suppliers")}</div>
      <div id="supplierPreview"></div>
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
    const opener = container.querySelector("#newSupplierBtn");
    opener?.addEventListener("click", () => this.onboarding(container.querySelector("#supplierOnboarding"), opener));
    await this.loadList(wrap, initial, onboarding);
  },

  async loadList(wrap, status, onboarding) {
    const request = this.listRequest = Symbol();
    wrap.setAttribute("aria-busy", "true");
    wrap.setAttribute("data-filter-refresh", "");
    try {
      const suppliers = await API.getJSON(`/api/vendors${status ? `?status=${encodeURIComponent(status)}` : ""}`);
      if (!wrap.isConnected || request !== this.listRequest) return;
      const rows = onboarding ? suppliers.filter((row) => ["draft", "prospect"].includes(row.status)) : suppliers;
      document.getElementById("supplierSummary").textContent = plural(rows.length, "supplier");
      const table = UI.dataTable({
        label: onboarding ? "Onboarding in progress" : "Suppliers", open: true,
        columns: [
          { key: "supplier", label: "Supplier" },
          { key: "status", label: "Status", width: 132 },
          { key: "category", label: "Category", width: 170 }, { key: "contact", label: "Contact", width: 212 },
          { key: "spend", label: "Ordered to date", numeric: true, width: 138 }, { key: "review", label: "Review", width: 170 },
        ],
        rows: rows.map((row) => ({
          key: row.id, values: { spend: row.total_spend },
          cells: {
            supplier: `${UI.recordButton(row.name)}<span class="sr-only">${this.esc(row.id)}</span>`, status: this.statusPill(row.status),
            category: UI.tableText(row.category || "—"), contact: UI.tableText(row.email || "—"),
            spend: UI.wholeMoney(row.total_spend),
            review: UI.tableText([
              row.open_flags ? plural(row.open_flags, "flag") : "",
              row.prospect && !row.identity_checked ? "Identity check due" : "",
            ].filter(Boolean).join(" · ") || "—"),
          },
        })),
        empty: onboarding ? "No onboarding in progress" : "No suppliers",
      });
      wrap.innerHTML = `<div>${table}</div>`;
      this.listTable = UI.bindTable(wrap.firstElementChild, { onOpen: (key, opener) => this.previewSupplier(rows.find((row) => row.id === key), opener) });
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

  async previewSupplier(supplier, opener) {
    const host = document.getElementById("supplierPreview");
    if (!host || host.firstElementChild) return;
    const id = supplier.id;
    const table = this.listTable;
    table.select(id);
    const panel = UI.openPreview(host, {
      id: "supplierListPanel", title: supplier.name, number: id, status: this.statusPill(supplier.status),
      href: `#/vendors/${encodeURIComponent(id)}`,
      body: UI.skeletonRows(3, "Loading supplier"),
    }, { opener, onClose: () => table.select(null) });
    const body = panel.querySelector(".suite-side-body");
    try {
      const record = await API.getVendor(encodeURIComponent(id));
      if (panel.isConnected) body.innerHTML = UI.facts([
        ...this.supplierFacets(record),
        ["Legal name", this.esc(record.legal_name || record.name)],
        ["Ordered to date", UI.money(record.total_spend, true)],
        ["Documents", this.esc(plural(record.documents?.on_file?.length || 0, "document"))],
      ]);
    } catch (error) {
      if (panel.isConnected) body.innerHTML = error.status === 403
        ? UI.noAccess({ what: "this supplier", error }) : UI.errorState({ title: "Supplier could not load" });
    }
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
      control = `<select ${attrs}><option value="">—</option>${terms.map((term) => `<option value="${this.esc(term.code)}"${term.code === current ? " selected" : ""}>${this.esc(term.name)} (${this.esc(term.code)})</option>`).join("")}</select>`;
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
  revealOn(button, wrapId) {
    if (!button) return;
    button.addEventListener("click", () => {
      const wrap = document.getElementById(wrapId);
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
      { name: "Identity", keys: ["legal_name", "trade_name", "legal_form"] },
      { name: "Tax & bank", keys: ["pan", "gst_reg_type", "gstin", "msme_category", "udyam_no", "payment_terms_code", "agreed_payment_days"],
        extra: '<label>Bank account number<input data-f="account_no" inputmode="numeric" autocomplete="off"></label><label>IFSC<input data-f="ifsc" autocomplete="off"></label>' },
      { name: "Contacts", keys: ["contact_name", "email", "phone", "address", "city", "pincode"],
        extra: '<label>Quote category (prospect)<input data-f="category"></label>' },
    ];
    body.innerHTML = `<div id="onboardingSteps"></div>
      <form id="supplierOnboardForm" novalidate>
        ${steps.map(({ name, keys, extra }, index) => `<div data-onboarding-step="${index}"${index ? " hidden" : ""}>
          ${UI.formSection(name, `<div class="form-grid">${this.FIELDS.filter(([key]) => keys.includes(key)).map(([key, label, kind]) =>
            this.field(key, label, kind, key === "gst_reg_type" ? "regular" : key === "msme_category" ? "none" : "", terms)
          ).join("")}${extra || ""}</div>`)}
        </div>`).join("")}
        ${UI.formActions({
          secondary: '<button type="button" class="btn" id="cancelOnboarding">Cancel</button><button type="button" class="btn" id="backOnboarding" hidden>Back</button><button type="button" class="btn" id="saveProspect" hidden>Register prospect</button>',
          primary: '<button type="submit" class="btn btn-primary" id="nextOnboarding">Next</button><button type="submit" class="btn btn-primary" id="saveSupplierDraft" hidden>Save draft</button>',
        })}
        <div id="onboardingNote" class="field-error" role="alert"></div>
        <div id="prospectFlags"></div>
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
        stages: steps.map(({ name }, i) => ({ name, state: i < step ? "done" : i === step ? "current" : "todo" })),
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
    if (prospect && (result.data.flags || []).length) {
      const flags = result.data.flags || [];
      box.querySelector("#prospectFlags").innerHTML = UI.callout("warning", `Registered ${this.esc(result.data.code)} with ${this.esc(plural(flags.length, "flag"))} for review`,
        `${flags.map((flag) => `<p>${this.esc(String(flag.kind).replace(/_/g, " "))}: ${this.esc(flag.detail)}</p>`).join("")}<p><a href="#/vendors/${encodeURIComponent(result.data.code)}">Open the prospect</a>. Its quote does not count until an independent person clears the flags.</p>`);
      if (note) note.textContent = "";
      return true;
    }
    window.location.hash = `#/vendors/${encodeURIComponent(result.data.id || result.data.code)}`;
    return true;
  },

  async detail(container, id) {
    container.innerHTML = `<div class="page-header">${this.backLink()}<h1>Supplier ${this.esc(id)}</h1></div>${UI.loadingState(5, "Loading this supplier.")}`;
    try {
      const [supplier, profileResult, termsResult, contractsResult, ordersResult] = await Promise.allSettled([
        API.getVendor(id), API.getJSON(`/api/vendors/${encodeURIComponent(id)}/profile`), API.getJSON("/api/payment-terms"), API.listContracts(), API.listPurchaseOrders(),
      ]);
      if (!document.body.contains(container)) return;
      if (supplier.status !== "fulfilled") throw supplier.reason;
      const supplierData = supplier.value;
      if (supplierData.error) throw new Error(supplierData.error);
      const profile = profileResult.status === "fulfilled" ? profileResult.value : null;
      const terms = termsResult.status === "fulfilled" ? termsResult.value : [];
      const contracts = contractsResult.status === "fulfilled" ? contractsResult.value : [];
      const orders = ordersResult.status === "fulfilled" ? ordersResult.value.filter((order) => order.supplier_code === id) : [];
      this.drawDetail(container, id, supplierData, profile, terms, contracts, orders);
    } catch (error) {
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
      : supplier.prospect && !supplier.identity_checked ? "Check identity"
        : supplier.status === "draft" ? "Review documents" : "—";
    return [
      ["Score", this.esc(score)],
      ["Owner", this.esc(supplier.owner_name || "—")],
      ["Next step", next],
      ["Evidence", supplier.verified ? "Complete" : ""],
      ["Category", this.esc(supplier.category || "—")],
      ["Email", this.esc(supplier.email || "—")],
    ];
  },

  drawDetail(container, id, supplier, profile, terms, contracts, orders) {
    const documents = supplier.documents || { ok: true, on_file: [] };
    const tabs = [
      { key: "overview", label: "Overview", html: this.overviewTab(supplier, orders) },
      { key: "documents", label: "Documents", count: (documents.on_file || []).length, hot: !documents.ok, html: '<div class="doc-main"><div id="supplierDocuments"></div></div>' },
      { key: "bank", label: "Bank", html: '<div class="doc-main"><div id="supplierBank"></div></div>' },
      { key: "orders", label: "Orders", count: orders.length, html: '<div class="doc-main"><div id="supplierPrices"></div><div id="supplierOrders"></div></div>' },
    ];
    const actions = this.statusTransitions(supplier).length ? `<details class="suite-overflow">
      <summary class="btn btn-sm">More actions</summary>
      <div class="suite-overflow-body"><button type="button" class="btn btn-sm" id="changeSupplierStatus">Change status</button></div>
    </details>` : "";
    const pending = supplier.pending_change;
    const status = this.statusPill(supplier.status);
    container.innerHTML = `
      ${this.backLink()}
      ${UI.objectHeader({ title: supplier.name, number: id, status, facets: this.supplierFacets(supplier), actions })}
      ${pending ? UI.callout("warning", "Status change pending", `${this.esc(pending.summary)} · <a href="/admin/approvals">Admin approvals</a>`) : ""}
      <div id="supplierStatus"></div>
      ${UI.tabs("vendorTabs", tabs, this.tabOf?.id === id ? this.tabOf.key : "overview")}`;
    container.querySelector("#changeSupplierStatus")?.addEventListener("click", (event) => {
      const opener = event.currentTarget;
      const host = container.querySelector("#supplierStatus");
      const panel = UI.openPreview(host, { id: "supplierStatusPanel", title: "Change supplier status",
        number: id, status, body: '<div id="supplierStatusForm"></div>' }, { opener });
      this.statusDecision(panel.querySelector("#supplierStatusForm"), id, supplier);
    });
    this.score(document.getElementById("supplierScore"), supplier);
    this.facts(document.getElementById("supplierFacts"), supplier, profile);
    this.details(document.getElementById("supplierDetails"), id, supplier, profile, terms);
    this.identity(document.getElementById("supplierIdentity"), id, supplier, profile);
    this.scope(document.getElementById("supplierScope"), id, supplier);
    this.documents(document.getElementById("supplierDocuments"), id, supplier, profile);
    this.bank(document.getElementById("supplierBank"), id, supplier, profile);
    this.prices(document.getElementById("supplierPrices"), id, supplier, contracts);
    this.orders(document.getElementById("supplierOrders"), orders);
    this.wireDocuments(id);
    const tabList = document.getElementById("vendorTabs");
    if (tabList) tabList.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-tab]");
      if (button) this.tabOf = { id, key: button.dataset.tab };
    });
  },

  overviewTab(supplier, orders) {
    const kpis = [{ label: "Ordered to date", value: UI.wholeMoney(supplier.total_spend), sub: plural(orders.length, "order") }];
    if (supplier.open_flags) kpis.push({ label: "Flags to review", value: String(supplier.open_flags) });
    return `${UI.kpiStrip(kpis, "Supplier activity")}
      <div class="doc-layout u-mt-3">
        <div class="doc-main">
          <div id="supplierScore"></div>
          <div id="supplierDetails"></div>
          <div id="supplierIdentity"></div>
          <div id="supplierScope"></div>
        </div>
        <div class="doc-side"><div id="supplierFacts"></div></div>
      </div>`;
  },

  details(box, id, supplier, profile, terms) {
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
        <div class="form-actions">${profile.can_edit ? '<button type="submit" class="btn btn-primary" id="saveSupplierDetails">Save details</button>' : ""}<span id="detailsNote" class="field-error" role="alert"></span></div>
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
        UI.toast(result.data.changed && result.data.changed.length ? "Supplier details saved." : "Nothing changed.", "success");
        this.detail(document.getElementById("appContent"), id);
      } catch { note.textContent = "The server could not be reached. Nothing was saved."; }
      finally { button.disabled = false; }
    });
  },

  /** The account money is paid into: what is on file, who checked it, and the two changes a person may ask for. */
  bank(box, id, supplier, profile) {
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
            <div class="form-actions"><button type="submit" class="btn btn-primary" id="verifySupplierBank">Verify bank account</button></div>
          </form>` : ""}
          <span id="bankVerifyNote" class="field-error" role="alert"></span>
        </div>` : ""}
        <div class="form-actions">${profile.can_edit ? `<button type="button" class="btn" id="openBankChange" aria-expanded="false" aria-controls="bankChangeWrap">${supplier.status === "draft" ? "Set a bank account" : "Ask to change the account"}</button>` : ""}</div>
        <div id="bankChangeWrap" hidden>
          ${profile.can_edit ? `<form id="bankChangeForm" class="form-grid">
            <label>New account number<input name="account_no" autocomplete="off" required></label>
            <label>IFSC<input name="ifsc" autocomplete="off" required></label>
            ${supplier.status !== "draft" ? '<label>Reason for the change<input name="reason" required></label>' : ""}
            <div class="form-actions"><button type="submit" class="btn" id="changeSupplierBank">${supplier.status === "draft" ? "Set bank account" : "Ask to change bank account"}</button></div>
          </form>` : ""}
          <span id="bankChangeNote" class="field-error" role="alert"></span>
          ${supplier.status !== "draft" ? '<p class="help">Bank changes require independent approval and verification.</p>' : ""}
        </div>`,
    });
    this.revealOn(box.querySelector("#openBankVerify"), "bankVerifyWrap");
    this.revealOn(box.querySelector("#openBankChange"), "bankChangeWrap");
    const verify = box.querySelector("#bankVerifyForm");
    if (verify) verify.addEventListener("submit", async (event) => {
      event.preventDefault();
      const note = (text) => this.showNote(box, "bankVerifyNote", text);
      const proof = verify.elements.proof;
      if (!proof.files.length) { note("Attach the proof the account was checked against."); return; }
      const data = new FormData();
      data.append("method", verify.elements.bankMethod.value);
      data.append("file", proof.files[0]);
      verify.querySelector("button").disabled = true;
      try {
        const response = await Auth.fetch(`/api/vendors/${encodeURIComponent(id)}/bank/${bank.id}/verify`, { method: "POST", body: data });
        if (!response.ok) {
          let detail = "The bank account was not verified.";
          try { detail = (await response.json()).detail || detail; } catch {}
          note(detail); return;
        }
        UI.toast("Bank account verified.", "success");
        this.detail(document.getElementById("appContent"), id);
      } catch { note("The server could not be reached. The account was not verified."); }
      finally { verify.querySelector("button").disabled = false; }
    });
    const change = box.querySelector("#bankChangeForm");
    if (change) change.addEventListener("submit", async (event) => {
      event.preventDefault();
      const note = (text) => this.showNote(box, "bankChangeNote", text);
      const data = { account_no: change.elements.account_no.value.trim(), ifsc: change.elements.ifsc.value.trim(), reason: change.elements.reason ? change.elements.reason.value.trim() : "" };
      change.querySelector("button").disabled = true;
      try {
        const result = await API.postJSON(`/api/vendors/${encodeURIComponent(id)}/bank`, data);
        if (!result.ok) { note(result.data.detail || "The bank account was not changed."); return; }
        if (result.data.proposal) { note(`Sent for approval (proposal ${this.esc(result.data.proposal)}). The account does not change until another person approves it.`); change.reset(); return; }
        UI.toast("Bank account saved.", "success");
        this.detail(document.getElementById("appContent"), id);
      } catch { note("The server could not be reached. Nothing was changed."); }
      finally { change.querySelector("button").disabled = false; }
    });
  },

  documents(box, id, supplier, profile) {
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
            <div class="form-actions"><button type="submit" class="btn btn-primary" id="addSupplierDocument">Add document</button></div>
          </form>` : ""}
          <span id="documentNote" class="field-error" role="alert"></span>
          <p class="help">Attach a scan for verification.</p>
        </div>`,
    });
    const note = (text) => this.showNote(box, "documentNote", text);
    this.revealOn(box.querySelector("#openDocumentAdd"), "documentAddWrap");
    box.querySelectorAll(".document-attach").forEach((input) => input.addEventListener("change", async () => {
      if (!input.files.length) return;
      const data = new FormData(); data.append("file", input.files[0]);
      input.disabled = true;
      try {
        const result = await API.postForm(`/api/vendors/${encodeURIComponent(id)}/documents/${input.dataset.id}/file`, data);
        if (!result.ok) { note(result.data.detail || "The scan was not attached."); return; }
        UI.toast("Document scan attached.", "success");
        this.detail(document.getElementById("appContent"), id);
      } catch { note("The server could not be reached. The scan was not attached."); }
      finally { input.disabled = false; }
    }));
    box.querySelectorAll(".document-verify").forEach((button) => button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const result = await API.postJSON(`/api/vendors/${encodeURIComponent(id)}/documents/${button.dataset.id}/verify`, { verified: true });
        if (!result.ok) { note(result.data.detail || "The document was not verified."); return; }
        UI.toast("Document verified.", "success");
        this.detail(document.getElementById("appContent"), id);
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
      UI.toast("Document added. Attach its scan next.", "success");
      this.detail(document.getElementById("appContent"), id);
    });
  },

  async identity(box, id, supplier, profile) {
    const needsCheck = ["draft", "prospect"].includes(supplier.status);
    if (!box || !supplier.identity || !(needsCheck || supplier.identity.checked || (supplier.identity.flags || []).length)) return;
    const identity = supplier.identity;
    const files = (profile && profile.files) || {};
    const proofs = (supplier.documents && supplier.documents.on_file || []).filter((document) => files[String(document.id)]);
    let methods = [];
    if (needsCheck && !identity.checked && supplier.can_check_identity) {
      try { methods = (await API.getJSON(`/api/vendors/${encodeURIComponent(id)}/identity`)).methods || []; } catch { /* the check form is left out */ }
    }
    if (!document.body.contains(box)) return;
    const flags = identity.flags || [];
    box.innerHTML = UI.card({
      title: "Identity Check",
      sub: identity.checked ? `Checked by ${this.esc(UI.person(identity.checked_by, identity.checked_by_name, "reviewer"))} on ${this.esc(UI.date(identity.checked_at))}` : "An independent person checks the supplier's identity before activation.",
      body: `${identity.checked ? `<p>${this.esc(String(identity.method || "").replace(/_/g, " "))} · proof ${this.esc((identity.documents || []).join(", ") || "none")}${identity.note ? ` · ${this.esc(identity.note)}` : ""}</p>` : ""}
        ${identity.registered_by ? `<p class="help">Registered by ${this.esc(UI.person(identity.registered_by, identity.registered_by_name, "User"))}. They do not check its identity or clear its flags.</p>` : ""}
        ${flags.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Flag</th><th>Matched with</th><th>What matched</th><th>State</th></tr></thead><tbody>${flags.map((flag) => `<tr>
          <td>${this.esc(String(flag.kind).replace(/_/g, " "))}</td><td>${this.esc(flag.other_ref || "—")}</td><td>${this.esc(flag.detail || "—")}</td>
          <td>${flag.cleared_at ? `Cleared by ${this.esc(flag.cleared_by)}: ${this.esc(flag.clear_reason || "")}` : supplier.can_check_identity ? `<label class="field"><span>Why it is fine</span><input class="flag-reason" data-id="${flag.id}" required></label><button type="button" class="btn btn-sm flag-clear" data-id="${flag.id}">Clear flag</button>` : UI.pill("Open", "blocked")}</td>
        </tr>`).join("")}</tbody></table></div>` : ""}
        ${methods.length ? `<form id="identityCheckForm" class="form-grid" style="margin-top:var(--space-3);">
          <label>How it was checked<select name="method">${methods.map((method) => `<option value="${this.esc(method)}">${this.esc(String(method).replace(/_/g, " "))}</option>`).join("")}</select></label>
          <label>What you checked<input name="note" required></label>
          <fieldset class="field"><legend>Proof used</legend>${proofs.length ? proofs.map((document) => `<label><input type="checkbox" name="proof" value="${files[String(document.id)].id}"> ${this.esc(document.type)}</label>`).join("") : '<span class="help">Attach a PAN or GST scan under Documents first.</span>'}</fieldset>
          <div class="form-actions"><button type="submit" class="btn btn-primary" id="recordIdentityCheck">Record identity check</button></div>
          <span id="identityNote" class="field-error" role="alert"></span>
        </form>` : ""}`,
    });
    const note = (text) => { const target = box.querySelector("#identityNote"); if (target) target.textContent = text; };
    box.querySelectorAll(".flag-clear").forEach((button) => button.addEventListener("click", async () => {
      const reason = box.querySelector(`.flag-reason[data-id="${button.dataset.id}"]`).value.trim();
      if (!reason) { note("A reason is needed to clear a flag."); return; }
      button.disabled = true;
      const result = await API.postJSON(`/api/vendors/${encodeURIComponent(id)}/flags/${button.dataset.id}/clear`, { reason }).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
      if (!result.ok) { note(result.data.detail || "The flag was not cleared."); button.disabled = false; return; }
      UI.toast("Flag cleared.", "success");
      this.detail(document.getElementById("appContent"), id);
    }));
    const form = box.querySelector("#identityCheckForm");
    if (form) form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const result = await API.postJSON(`/api/vendors/${encodeURIComponent(id)}/identity-check`, {
        method: form.elements.method.value,
        document_ids: [...form.querySelectorAll('input[name="proof"]:checked')].map((input) => Number(input.value)),
        note: form.elements.note.value.trim(),
      }).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
      if (!result.ok) { note(result.data.detail || "The identity check was not recorded."); return; }
      UI.toast("Identity check recorded.", "success");
      this.detail(document.getElementById("appContent"), id);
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
        <div class="form-actions"><button type="submit" class="btn btn-primary" id="sendSupplierScope">Send for approval</button></div>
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
        note.textContent = result.ok ? `Waiting for approval (proposal ${this.esc(result.data.proposal_id)}). Nothing changes until another person approves it.` : result.data.detail || "The change request was not sent.";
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
          <td><a href="#/items/${encodeURIComponent(price.item_code)}">${this.esc(price.name || price.item_code)}</a><div class="cell-muted doc-no">${this.esc(price.item_code)}</div></td>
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
      title: "Purchase Order History",
      body: orders.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Order</th><th>Placed</th><th>Status</th><th>Amount</th></tr></thead><tbody>${orders.map((order) => `<tr>
        <td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(order.id)}">${this.esc(order.id)}</a></td>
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
        ${risk.basis ? UI.why({ title: "What the score is based on", rows: [["Basis", risk.basis], ["Total score", `${score.score} / 100`], ["Price weight", String((score.weights && score.weights.price) ?? "—")], ["Delivery weight", String((score.weights && score.weights.delivery) ?? "—")], ["Quality weight", String((score.weights && score.weights.quality) ?? "—")]], note: "Calculated by the supplier scoring service from receipts and item prices." }) : ""}
        <div class="section-title">Risk evidence</div>
        <dl class="facts facts-stack">
          <div><dt>Risk level</dt><dd>${this.esc(risk.risk_level || "—")}</dd></div>
          <div><dt>Late deliveries</dt><dd>${this.esc(risk.late_delivery_rate_pct)}%</dd></div>
          <div><dt>Above the lowest price</dt><dd>${this.esc(risk.price_volatility_pct)}%</dd></div>
          <div><dt>Flagged incidents</dt><dd>${this.esc(risk.flagged_incidents)}</dd></div>
        </dl>`,
    });
  },

  activatesSupplier(supplier, value) {
    return value === "active" && ["draft", "prospect"].includes(supplier.status);
  },

  statusTransitions(supplier) {
    const transitions = {
      draft: [["active", "Activate"]], active: [["blocked", "Block"], ["draft", "Put under review"]],
      blocked: [["active", "Reactivate"]], prospect: [["active", "Activate"], ["blocked", "Block"]],
    };
    return (transitions[supplier.status] || []).filter(([value]) => this.activatesSupplier(supplier, value)
      ? supplier.can_activate : supplier.can_propose && !supplier.pending_change);
  },

  statusDecision(box, id, supplier) {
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
      UI.toast(result.data.status === "active" ? "Supplier activated." : `Sent for approval (proposal ${result.data.proposal_id}).`, "success");
      this.detail(document.getElementById("appContent"), id);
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
        ["MSME category", this.esc(fields.msme_category || supplier.msme_category || "—")],
        ["Payment terms", this.esc(Terms.payment(fields.payment_terms_code || supplier.payment_terms_code))],
        ["Primary contact", this.esc(fields.contact_name || "—")],
        ["Phone", this.esc(fields.phone || "—")],
        ["Address", this.esc([fields.address, fields.city, fields.pincode].filter(Boolean).join(", ") || "—")],
      ]),
      foot: supplier.verification_note ? this.esc(supplier.verification_note) : "",
    });
  },

  async wireDocuments(id) {
    const container = document.getElementById("supplierDocuments");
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
