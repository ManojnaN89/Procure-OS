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
  onboardingOpen: false,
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
    return UI.pill(words[key] || this.esc(key), tones[key] || "draft");
  },

  async render(container, params) {
    await Labels.load();
    if (params && params.id) return this.detail(container, masterCode(params.id));
    return this.list(container);
  },

  async list(container) {
    this.onboardingOpen = false;
    const canOnboard = this.may("supplier.propose");
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>${escapeHtml(Labels.term("supplier", 2))}</h1>
          <p>Onboard suppliers, keep their evidence current, and see the record behind every buying decision</p>
        </div>
        ${canOnboard ? '<div class="page-actions"><button type="button" class="btn btn-primary" id="newSupplierBtn"><i class="ti ti-plus" aria-hidden="true"></i>Onboard supplier</button></div>' : ""}
      </div>
      <div id="supplierOnboarding"></div>
      <div class="filter-bar" aria-label="Filter suppliers">
        ${[["", "All"], ["active", "Active"], ["draft", "Under review"], ["prospect", "Prospects"], ["blocked", "Blocked"]].map(([value, label]) => `
          <button type="button" class="chip${value === this.status ? " is-on" : ""}" data-status="${value}" aria-pressed="${value === this.status}">${label}</button>`).join("")}
        <span class="cell-muted" id="supplierSummary" role="status" aria-live="polite"></span>
      </div>
      <div class="table-wrap" id="tableWrap">${UI.loadingState(5, "Loading suppliers.")}</div>`;
    container.querySelectorAll(".chip[data-status]").forEach((chip) => chip.addEventListener("click", () => {
      this.status = chip.dataset.status;
      this.list(container);
    }));
    const add = document.getElementById("newSupplierBtn");
    if (add) add.addEventListener("click", () => this.onboarding(document.getElementById("supplierOnboarding")));
    await this.loadList();
  },

  async loadList() {
    const wrap = document.getElementById("tableWrap");
    if (!wrap) return;
    let rows;
    try {
      rows = await API.getJSON(`/api/vendors${this.status ? `?status=${encodeURIComponent(this.status)}` : ""}`);
    } catch (error) {
      wrap.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "the suppliers", error })
        : UI.errorState({ title: "Suppliers could not load", text: "Reload the page to try again. If it still fails, tell your administrator." });
      return;
    }
    if (!document.body.contains(wrap)) return;
    const summary = document.getElementById("supplierSummary");
    if (summary) summary.textContent = plural(rows.length, "supplier");
    if (!rows.length) {
      wrap.innerHTML = UI.emptyState({
        title: this.status ? `No ${this.status === "draft" ? "suppliers under review" : `${this.status} suppliers`}` : "No suppliers yet",
        text: this.status ? "Show all suppliers to see the rest of the directory." : "A supplier is saved as a draft until its evidence is checked and a person approves its activation.",
        next: this.may("supplier.propose") && !this.status ? "use Onboard supplier above." : "",
        icon: "ti-building-store",
      });
      return;
    }
    wrap.innerHTML = `
      <table class="data-table">
        <thead><tr><th>Supplier</th><th>Status</th><th>Supplies</th><th>Contact</th><th>Ordered so far</th><th></th></tr></thead>
        <tbody>${rows.map((row) => `
          <tr data-id="${this.esc(row.id)}">
            <td><a class="doc-no" href="#/vendors/${encodeURIComponent(row.id)}">${this.esc(row.name)}</a>
              <div class="cell-muted">${this.esc(row.id)}${row.open_flags ? ` · ${this.esc(plural(row.open_flags, "flag"))} to review` : ""}</div></td>
            <td>${this.statusPill(row.status)}${row.prospect && !row.identity_checked ? '<div class="cell-muted">Identity not checked</div>' : ""}</td>
            <td>${this.esc(row.category || "—")}</td>
            <td>${this.esc(row.email || "—")}</td>
            <td>${formatCurrency(row.total_spend)}</td>
            <td><a class="btn btn-sm" href="#/vendors/${encodeURIComponent(row.id)}" aria-label="Open ${this.esc(row.name)}">Open</a></td>
          </tr>`).join("")}</tbody>
      </table>`;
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

  async onboarding(box) {
    if (!box) return;
    if (this.onboardingOpen) { this.onboardingOpen = false; box.innerHTML = ""; return; }
    this.onboardingOpen = true;
    box.innerHTML = UI.loadingState(3, "Loading the onboarding form.");
    let terms = [];
    try { terms = await API.getJSON("/api/payment-terms"); } catch { /* the form still works without saved terms */ }
    if (!document.body.contains(box) || !this.onboardingOpen) return;
    box.innerHTML = UI.card({
      title: "Onboard a supplier",
      sub: "Saved as a draft. Evidence is checked by a second person before activation.",
      body: `<form id="supplierOnboardForm">
        <div class="form-grid">
          ${this.FIELDS.map(([key, label, kind]) => this.field(key, label, kind, key === "gst_reg_type" ? "regular" : key === "msme_category" ? "none" : "", terms)).join("")}
          <label>Bank account number<input data-f="account_no" inputmode="numeric" autocomplete="off"></label>
          <label>IFSC<input data-f="ifsc" autocomplete="off"></label>
          <label>Category to quote for (prospect)<input data-f="category" placeholder="For example, PKG"></label>
        </div>
        <div class="form-actions">
          <button type="submit" class="btn btn-primary" id="saveSupplierDraft">Save as draft</button>
          <button type="button" class="btn" id="saveProspect">Register a prospect</button>
          <button type="button" class="btn" id="cancelOnboarding">Cancel</button>
          <span id="onboardingNote" class="field-error" role="alert"></span>
        </div>
      </form>
      <p class="help">After saving, add PAN, bank proof, GST and Udyam documents. A prospect may be invited to quote immediately, but its quote counts only after an independent identity check.</p>
      <div id="prospectFlags"></div>`,
    });
    document.getElementById("cancelOnboarding").addEventListener("click", () => { this.onboardingOpen = false; box.innerHTML = ""; });
    document.getElementById("saveSupplierDraft").addEventListener("click", async (event) => {
      event.preventDefault();
      const data = this.collect(box);
      const bank = { account_no: data.account_no, ifsc: data.ifsc };
      delete data.account_no; delete data.ifsc; delete data.category;
      if (bank.account_no || bank.ifsc) data.bank = bank;
      await this.createSupplier(box, data, false);
    });
    document.getElementById("saveProspect").addEventListener("click", async () => {
      const data = this.collect(box);
      const bank = { account_no: data.account_no, ifsc: data.ifsc };
      delete data.account_no; delete data.ifsc;
      if (bank.account_no || bank.ifsc) data.bank = bank;
      await this.createSupplier(box, data, true);
    });
  },

  async createSupplier(box, data, prospect) {
    const note = document.getElementById("onboardingNote");
    const path = prospect ? "/api/vendors/prospects" : "/api/vendors";
    if (note) note.textContent = prospect ? "Registering the prospect…" : "Saving the draft…";
    let result;
    try { result = await API.postJSON(path, data); } catch { if (note) note.textContent = "The server could not be reached. Nothing was saved."; return; }
    if (!result.ok) { if (note) note.textContent = result.data.detail || "The supplier was not saved."; return; }
    this.onboardingOpen = false;
    if (prospect && (result.data.flags || []).length) {
      const flags = result.data.flags || [];
      document.getElementById("prospectFlags").innerHTML = UI.callout("warning", `Registered ${this.esc(result.data.code)} with ${this.esc(plural(flags.length, "flag"))} for review`,
        `${flags.map((flag) => `<p>${this.esc(String(flag.kind).replace(/_/g, " "))}: ${this.esc(flag.detail)}</p>`).join("")}<p><a href="#/vendors/${encodeURIComponent(result.data.code)}">Open the prospect</a>. Its quote does not count until an independent person clears the flags.</p>`);
      if (note) note.textContent = "";
      return;
    }
    window.location.hash = `#/vendors/${encodeURIComponent(result.data.id || result.data.code)}`;
  },

  async detail(container, id) {
    container.innerHTML = `<div class="page-header">${UI.backLink("#/vendors", "Suppliers")}<h1>Supplier ${this.esc(id)}</h1></div>${UI.loadingState(5, "Loading this supplier.")}`;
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
      container.innerHTML = `<div class="page-header">${UI.backLink("#/vendors", "Suppliers")}<h1>Supplier ${this.esc(id)}</h1></div>${error && error.status === 403 ? UI.noAccess({ what: "this supplier", error }) : UI.errorState({
        title: "This supplier could not load",
        text: error && error.message && !error.message.startsWith("Request failed") ? error.message : "It may not be in the supplier master, or the code in the address is not right.",
        action: '<a class="btn" href="#/vendors">Back to suppliers</a>',
      })}`;
    }
  },

  /**
   * One supplier, five jobs, so five tabs. The first view is the overview: what the supplier is worth to us, how it
   * has performed, and the one status decision. The details, the evidence, the bank account and the orders are one
   * click away. The panels keep their section ids, so the drawers and their wiring do not move.
   */
  drawDetail(container, id, supplier, profile, terms, contracts, orders) {
    const identity = supplier.identity || {};
    const openFlags = (identity.flags || []).filter((flag) => !flag.cleared_at).length;
    const documents = supplier.documents || { ok: true, on_file: [] };
    const tabs = [
      { key: "overview", label: "Overview", html: this.overviewTab(supplier, orders) },
      { key: "details", label: "Details", count: openFlags, hot: openFlags > 0, html: '<div class="doc-main"><div id="supplierDetails"></div><div id="supplierIdentity"></div><div id="supplierScope"></div></div>' },
      { key: "documents", label: "Documents", count: (documents.on_file || []).length, hot: !documents.ok, html: '<div class="doc-main"><div id="supplierDocuments"></div></div>' },
      { key: "bank", label: "Bank account", html: '<div class="doc-main"><div id="supplierBank"></div></div>' },
      { key: "orders", label: "Orders", count: orders.length, html: '<div class="doc-main"><div id="supplierPrices"></div><div id="supplierOrders"></div></div>' },
    ];
    container.innerHTML = `
      <div class="page-header">
        ${UI.backLink("#/vendors", "Suppliers")}
        <h1>${this.esc(supplier.name)}</h1>
        <p><span class="doc-no">${this.esc(id)}</span> · ${this.esc(supplier.category || "No category on file")} · ${this.esc(supplier.email || "No email on file")}</p>
        <div class="btn-row">${this.statusPill(supplier.status)}${supplier.verified ? UI.pill("Evidence complete", "done") : ""}${supplier.prospect && !supplier.identity_checked ? UI.pill("Identity not checked", "waiting") : ""}</div>
      </div>
      ${UI.tabs("vendorTabs", tabs, this.tabOf && this.tabOf.id === id ? this.tabOf.key : "overview")}`;
    this.statusDecision(document.getElementById("supplierStatus"), id, supplier);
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

  /** The first view: the spend, the score, the flags that wait, and the one status decision of the record. */
  overviewTab(supplier, orders) {
    const score = supplier.score;
    const risk = supplier.risk || {};
    const kpis = [UI.kpi({
      label: "Ordered so far",
      value: formatCurrency(supplier.total_spend),
      sub: orders.length ? `${plural(orders.length, "order")} placed with this supplier` : "purchase orders placed with this supplier",
    })];
    if (score && this.hasEvidence(score)) kpis.push(UI.kpi({ label: "Supplier score", value: `${score.score} of 100`, sub: `price, delivery and quality · ${risk.risk_level || "no"} risk` }));
    else if (score) kpis.push(UI.kpi({ label: "Supplier score", value: "No deliveries yet", sub: "a score needs delivered orders to judge" }));
    if (Number(supplier.open_flags) > 0) {
      kpis.push(UI.kpi({ label: "Flags to review", value: String(supplier.open_flags), sub: "identity or evidence matches waiting for a person", tone: "danger" }));
    }
    return `<div class="stat-grid" style="grid-template-columns:repeat(auto-fit,minmax(180px,1fr));">${kpis.join("")}</div>
      <div class="doc-layout" style="margin-top:var(--space-3);">
        <div class="doc-main">
          <div id="supplierStatus"></div>
          <div id="supplierScore"></div>
        </div>
        <div class="doc-side">
          <div id="supplierFacts"></div>
        </div>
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
      title: "Details and contacts",
      sub: profile.can_edit ? "The primary contact receives quotation requests and order mail." : "Read only: you do not have permission to edit this supplier.",
      body: `<form id="supplierDetailsForm">
        <div class="form-grid">
          ${this.FIELDS.map(([key, label, kind]) => this.field(key, label, kind, fields[key], terms, !profile.can_edit || frozen.has(key))).join("")}
        </div>
        ${frozen.size ? '<p class="help">PAN, GST and MSME details are locked while the supplier is in use. Put it under review first.</p>' : ""}
        <div class="form-actions">${profile.can_edit ? '<button type="submit" class="btn btn-primary" id="saveSupplierDetails">Save details</button>' : ""}<span id="detailsNote" class="field-error" role="alert"></span></div>
      </form>
      <p class="help">The bank account this supplier is paid into is its own tab, with its own checks. Additional registered contacts are kept by the supplier master import; the primary contact above is the one this record edits.</p>`,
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
      box.innerHTML = UI.card({ title: "Bank account", body: UI.errorState({ title: "The editable record could not load", text: "The account on file cannot be read right now. Reload to try again.", compact: true }) });
      return;
    }
    const bank = profile.bank;
    const verified = bank && bank.verified
      ? `Verified${bank.method ? ` by ${this.esc(String(bank.method).replace(/_/g, " "))}` : ""}${bank.verified_at ? ` on ${this.esc(formatDate(bank.verified_at))}` : ""}`
      : "Not verified. Nothing is paid into it until a second person checks it.";
    box.innerHTML = UI.card({
      title: "Bank account",
      sub: "Nothing is paid into an account until a second person has checked it against proof.",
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
          <p class="help">A person other than the one who recorded the account checks it, and the proof is kept with the record.</p>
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
          ${supplier.status !== "draft" ? '<p class="help">For a supplier in use, another person approves the change and the new proof is checked again.</p>' : ""}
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
        <td>${document.expires_on ? this.esc(formatDate(document.expires_on)) : "—"}${document.expired ? ` ${UI.pill("Expired", "blocked")}` : ""}</td>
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
            <label>Expires on<input type="date" name="expires_on"></label>
            <div class="form-actions"><button type="submit" class="btn btn-primary" id="addSupplierDocument">Add document</button></div>
          </form>` : ""}
          <span id="documentNote" class="field-error" role="alert"></span>
          <p class="help">Add the document, then attach its scan. A person other than the one who added it verifies it against the original.</p>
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
    if (form) form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const result = await API.postJSON(`/api/vendors/${encodeURIComponent(id)}/documents`, {
        type: form.elements.type.value, number: form.elements.number.value.trim(), expires_on: form.elements.expires_on.value || null,
      }).catch(() => ({ ok: false, data: { detail: "The server could not be reached. Nothing was added." } }));
      if (!result.ok) { note(result.data.detail || "The document was not added."); return; }
      UI.toast("Document added. Attach its scan next.", "success");
      this.detail(document.getElementById("appContent"), id);
    });
  },

  async identity(box, id, supplier, profile) {
    if (!box || !supplier.identity || !(supplier.identity.prospect || supplier.identity.checked || (supplier.identity.flags || []).length)) return;
    const identity = supplier.identity;
    const files = (profile && profile.files) || {};
    const proofs = (supplier.documents && supplier.documents.on_file || []).filter((document) => files[String(document.id)]);
    let methods = [];
    if (identity.prospect && !identity.checked && supplier.can_check_identity) {
      try { methods = (await API.getJSON(`/api/vendors/${encodeURIComponent(id)}/identity`)).methods || []; } catch { /* the check form is left out */ }
    }
    if (!document.body.contains(box)) return;
    const flags = identity.flags || [];
    box.innerHTML = UI.card({
      title: "Identity check",
      sub: identity.checked ? `Checked by ${this.esc(identity.checked_by)} on ${this.esc(formatDate(identity.checked_at))}` : "An independent person checks a prospect before its quote counts.",
      body: `${identity.checked ? `<p>${this.esc(String(identity.method || "").replace(/_/g, " "))} · proof ${this.esc((identity.documents || []).join(", ") || "none")}${identity.note ? ` · ${this.esc(identity.note)}` : ""}</p>` : ""}
        ${identity.registered_by ? `<p class="help">Registered by ${this.esc(identity.registered_by)}. They do not check its identity or clear its flags.</p>` : ""}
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
      title: "Category and region scope",
      sub: "Where this supplier is approved to quote, and from when.",
      body: `${rows.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Category</th><th>From</th><th>Where</th></tr></thead><tbody>${rows.map((row) => `<tr><td>${this.esc(row.code)}</td><td>${row.approved_from ? this.esc(formatDate(row.approved_from)) : "—"}</td><td>${this.esc(row.where)}</td></tr>`).join("")}</tbody></table></div>` : '<p class="cell-muted">Not approved for any category. It cannot be asked to quote.</p>'}
        <div style="margin-top:var(--space-3);">${supplier.can_propose ? '<button type="button" class="btn" id="openSupplierScope">Ask for a scope change</button>' : ""}</div><div id="supplierScopeForm"></div>`,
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
        <label>Approved from<input type="date" name="approved_from"></label>
        <label>Where it applies<select name="where" multiple size="${Math.min(6, Math.max(2, places.length))}"><option value="">Everywhere</option>${places.map(([value, label]) => `<option value="${this.esc(value)}">${this.esc(label)}</option>`).join("")}</select></label>
        <label>Reason for the change<input name="reason" required></label>
        <div class="form-actions"><button type="submit" class="btn btn-primary" id="sendSupplierScope">Send for approval</button></div>
        <span id="supplierScopeNote" class="field-error" role="alert"></span>
      </form><p class="help">Choose no place, or Everywhere, for all locations. Another person approves the change.</p>`;
      form.querySelector("form").addEventListener("submit", async (event) => {
        event.preventDefault();
        const selected = [...form.querySelector('select[name="where"]').selectedOptions].map((option) => option.value).filter(Boolean);
        const result = await API.postJSON(`/api/vendors/${encodeURIComponent(id)}/categories`, {
          category: form.elements.category.value.trim().toUpperCase(),
          approved_from: form.elements.approved_from.value || null,
          scope: { regions: selected.filter((value) => value.startsWith("r:")).map((value) => value.slice(2)), locations: selected.filter((value) => value.startsWith("l:")).map((value) => value.slice(2)) },
          reason: form.elements.reason.value.trim(),
        }).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
        const note = form.querySelector("#supplierScopeNote");
        note.textContent = result.ok ? `Waiting for approval (proposal ${this.esc(result.data.proposal_id)}). Nothing changes until another person approves it.` : result.data.detail || "The scope change was not sent.";
      });
    });
  },

  async prices(box, id, supplier, contracts) {
    if (!box) return;
    const own = contracts.filter((contract) => contract.vendor && contract.vendor.id === id);
    if (!own.length) {
      box.innerHTML = UI.card({ title: "Contract prices", body: UI.emptyState({ title: "No contract prices on file", text: "A rate contract and an active price version will appear here.", compact: true, icon: "ti-file-invoice" }) });
      return;
    }
    box.innerHTML = UI.card({ title: "Contract prices", body: UI.loadingState(4, "Loading this supplier's contract prices.") });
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
          <td>${formatCurrency(price.price)} <span class="cell-muted">/ ${this.esc(price.uom || "unit")}</span></td>
          <td>${this.esc(price.where || "everywhere")}</td>
          <td>${price.valid_from ? this.esc(formatDate(price.valid_from)) : "—"} → ${price.valid_to ? this.esc(formatDate(price.valid_to)) : "—"}</td>
          <td>${this.esc(price.version)} ${price.status === "draft" ? UI.pill("Draft", "waiting") : price.status === "active" ? UI.pill("In force", "done") : this.esc(price.status)}</td>
          <td><button type="button" class="btn btn-sm supplier-price-view" data-item="${this.esc(price.item_code)}" data-location="${this.esc(price.location_code || "")}"${this.may("price.view") ? "" : ' disabled title="Only a role with price view can open this."'}>Price view</button></td>
        </tr>`).join("")}</tbody></table></div>`
      : UI.emptyState({ title: "No price records yet", text: "The contract exists, but no price version has been entered.", compact: true, icon: "ti-file-invoice" });
    box.innerHTML = UI.card({ title: "Contract prices", sub: "Each price type stays separate. A draft version is not in force.", body: `${results.some((result) => result.status === "rejected") ? UI.callout("warning", "Some contracts could not load", "The prices that did load are shown below.") : ""}${body}<div id="supplierPriceView"></div>` });
    box.querySelectorAll(".supplier-price-view").forEach((button) => button.addEventListener("click", () => PriceView.open(document.getElementById("supplierPriceView"), button.dataset.item, button.dataset.location || null)));
  },

  orders(box, orders) {
    if (!box) return;
    box.innerHTML = UI.card({
      title: "Purchase order history",
      body: orders.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Order</th><th>Placed</th><th>Status</th><th>Amount</th></tr></thead><tbody>${orders.map((order) => `<tr>
        <td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(order.id)}">${this.esc(order.id)}</a></td>
        <td>${order.created_at ? this.esc(formatDate(order.created_at)) : "—"}</td>
        <td>${statusBadge(order.status)}${order.held ? ` ${UI.pill("Held", "blocked")}` : ""}</td>
        <td>${formatCurrency(order.amount)}</td>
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
      box.innerHTML = UI.card({ title: "Supplier score", sub: "The versioned score uses price, delivery and quality evidence.", body: UI.emptyState({ title: "No deliveries yet", text: "There is no score until this supplier has delivered against an order. Nothing is estimated in the meantime.", icon: "ti-truck-delivery", compact: true }) });
      return;
    }
    const components = [
      ["Price", score.price, score.weights && score.weights.price, `${this.esc(plural(score.price_items_compared, "item"))} compared; ${this.esc(score.price_gap_pct)}% above the lowest on average`],
      ["Delivery", score.delivery, score.weights && score.weights.delivery, `${this.esc(score.on_time)} of ${this.esc(score.receipts_judged)} deliveries on time; ${this.esc(score.acknowledged_quickly)} of ${this.esc(score.acknowledged)} orders acknowledged quickly`],
      ["Quality", score.quality, score.weights && score.weights.quality, `${score.accepted_pct ? `${this.esc(score.accepted_pct)}% accepted` : "No deliveries yet"}; ${this.esc(score.rejected_qty)} rejected of ${this.esc(score.received_qty)} received`],
    ];
    box.innerHTML = UI.card({
      title: `Supplier score: ${this.esc(score.score)} of 100`,
      sub: "The versioned score uses price, delivery and quality evidence. It never changes a quotation ranking by itself.",
      body: `<dl class="facts facts-stack">${components.map(([label, value, weight, detail]) => `<div><dt>${label}</dt><dd>${this.esc(value)} <span class="cell-muted">· weight ${this.esc(weight)}</span><div class="help">${detail}</div></dd></div>`).join("")}</dl>
        ${risk.basis ? UI.why({ title: "What the score is based on", rows: [["Basis", risk.basis], ["Total score", `${score.score} of 100`], ["Price weight", String((score.weights && score.weights.price) ?? "—")], ["Delivery weight", String((score.weights && score.weights.delivery) ?? "—")], ["Quality weight", String((score.weights && score.weights.quality) ?? "—")]], note: "Calculated by the supplier scoring service from receipts and item prices." }) : ""}
        <div class="section-title">Risk evidence</div>
        <dl class="facts facts-stack">
          <div><dt>Risk level</dt><dd>${this.esc(risk.risk_level || "—")}</dd></div>
          <div><dt>Late deliveries</dt><dd>${this.esc(risk.late_delivery_rate_pct)}%</dd></div>
          <div><dt>Above the lowest price</dt><dd>${this.esc(risk.price_volatility_pct)}%</dd></div>
          <div><dt>Flagged incidents</dt><dd>${this.esc(risk.flagged_incidents)}</dd></div>
        </dl>`,
    });
  },

  statusDecision(box, id, supplier) {
    if (!box) return;
    const transitions = ({ draft: [["active", "Activate"]], active: [["blocked", "Block"], ["draft", "Put under review"]], blocked: [["active", "Reactivate"]], prospect: [["active", "Activate"], ["blocked", "Block"]] })[supplier.status] || [];
    const pending = supplier.pending_change;
    // one bar for every role: the fields and button belong to a person who may propose, the bar belongs to the page
    const canChange = supplier.can_propose && !pending && transitions.length > 0;
    const actions = canChange
      ? `<label class="field" for="supplierStatusTo"><span>Requested status</span><select id="supplierStatusTo">${transitions.map(([value, label]) => `<option value="${value}">${label}</option>`).join("")}</select></label>
         <label class="field" for="supplierStatusReason"><span>Reason</span><input id="supplierStatusReason" required></label>`
      : "";
    const buttons = canChange ? '<button type="button" class="btn btn-primary" id="sendSupplierStatus">Send for approval</button>' : "";
    const note = !supplier.can_propose
      ? "You do not have permission to propose a supplier status change."
      : pending
        ? "A change is waiting for approval. Nothing can be proposed again until it is decided."
        : transitions.length
          ? "Another person with the right permission approves this change."
          : "No status change is available for the current state.";
    box.innerHTML = UI.card({
      title: "Supplier status",
      sub: "A status change is a proposal. It never applies itself.",
      body: `${pending ? UI.callout("warning", "Waiting for approval", `${this.esc(pending.summary)}. Approve it in the <a href="/admin/approvals">Admin approvals</a> screen.`) : ""}
        ${UI.decisionBar({ label: "Supplier status decision", note, fields: actions, actions: buttons })}
        <div id="supplierStatusNote" class="field-error" role="alert"></div>`,
    });
    const send = box.querySelector("#sendSupplierStatus");
    if (!send) return;
    send.addEventListener("click", async () => {
      const reason = box.querySelector("#supplierStatusReason").value.trim();
      const note = box.querySelector("#supplierStatusNote");
      if (!reason) { note.textContent = "A reason is needed."; return; }
      send.disabled = true;
      const result = await API.postJSON(`/api/vendors/${encodeURIComponent(id)}/status`, { to: box.querySelector("#supplierStatusTo").value, reason }).catch(() => ({ ok: false, data: { detail: "The server could not be reached." } }));
      if (!result.ok) { note.textContent = result.data.detail || "The status change was not sent."; send.disabled = false; return; }
      UI.toast(`Sent for approval (proposal ${result.data.proposal_id}).`, "success");
      this.detail(document.getElementById("appContent"), id);
    });
  },

  facts(box, supplier, profile) {
    if (!box) return;
    const fields = (profile && profile.fields) || {};
    box.innerHTML = UI.card({
      title: "Record facts",
      body: UI.facts([
        ["Legal name", this.esc(supplier.legal_name || fields.legal_name || "—")],
        ["Supplier code", `<span class="doc-no">${this.esc(supplier.id)}</span>`],
        ["GSTIN", this.esc(fields.gstin || supplier.gstin || "—")],
        ["PAN", this.esc(fields.pan || supplier.pan || "—")],
        ["MSME category", this.esc(fields.msme_category || supplier.msme_category || "—")],
        ["Payment terms", this.esc(fields.payment_terms_code || supplier.payment_terms_code || "—")],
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
