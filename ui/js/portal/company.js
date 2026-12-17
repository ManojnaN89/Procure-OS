const PortalCompany = {
  documentTypes: {
    pan: "PAN card", gst_cert: "GST certificate", udyam: "Udyam certificate", cancelled_cheque: "Cancelled cheque",
    msme_agreement: "MSME agreement", iso: "ISO certificate", licence: "Licence", insurance: "Insurance",
    lower_tds_cert: "Lower TDS certificate",
  },
  proof: 'accept=".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg" required',

  render(host, open) {
    host.innerHTML = `${PortalUI.heading("Company")}<div class="portal-stack" data-company></div>`;
    const body = host.querySelector("[data-company]");
    return PortalUI.load(body, "Loading company…", () => PortalUI.profileDetails(), (details) => {
      this.paint(body, details);
      if (open === "bank") body.querySelector("[data-change-bank]")?.click();
      if (open === "document") body.querySelector("[data-add-document]")?.click();
    });
  },

  paint(host, details) {
    const company = details.company || {};
    const contacts = details.contacts || [];
    host.innerHTML = `<div class="portal-two">
      ${UI.card({ title: "Details", body: `<dl class="portal-bank-lines">
        <dt>Legal name</dt><dd>${PortalUI.text(company.legal_name || details.name)}</dd><dt>GSTIN</dt><dd>${PortalUI.text(company.gstin)}</dd>
        <dt>PAN</dt><dd>${PortalUI.text(company.pan)}</dd>
        ${company.msme_category || company.udyam_no ? `<dt>Udyam</dt><dd>${PortalUI.text([company.udyam_no, company.msme_category && UI.sentenceCase(company.msme_category)].filter(Boolean).join(" · "))}</dd>` : ""}
        <dt>Address</dt><dd>${PortalUI.text(company.address)}</dd></dl>` })}
      ${UI.card({ title: "Bank account", actions: '<button type="button" class="btn btn-sm" data-change-bank>Change</button>',
        body: '<div data-bank></div>' })}</div>
      ${UI.card({ title: "Contacts", cls: "portal-list-card", body: contacts.length ? PortalUI.grid("Contacts", [
        { key: "name", label: "Name", width: 220 }, { key: "role", label: "Role", width: 180 }, { key: "phone", label: "Phone", width: 180 }, { key: "email", label: "Email" },
      ], contacts.map((contact, index) => ({ key: index, cells: {
        name: escapeHtml(contact.name || "—"), role: escapeHtml(contact.role ? UI.sentenceCase(contact.role) : "—"), phone: escapeHtml(contact.phone || "—"), email: escapeHtml(contact.email || "—"),
      } })), { open: false }) : UI.emptyState({ title: "No contacts on file", compact: true }) })}
      ${UI.card({ title: "Documents", cls: "portal-list-card", actions: '<button type="button" class="btn btn-sm" data-add-document>Add document</button>',
        body: '<div data-documents></div>' })}`;
    this.bank(host.querySelector("[data-bank]"), details.bank);
    this.documents(host.querySelector("[data-documents]"), details.documents || []);
    host.querySelector("[data-change-bank]").onclick = () => this.changeBank(host, details);
    host.querySelector("[data-add-document]").onclick = () => this.addDocument(host, details);
    PortalUI.bindTables(host);
  },

  bank(host, bank) {
    const change = bank.pending || bank.latest;
    host.innerHTML = `<dl class="portal-bank-lines"><dt>Account</dt><dd>${bank.live_masked_account ? escapeHtml(bank.live_masked_account) : "None verified"}</dd>
      ${bank.live_ifsc ? `<dt>IFSC</dt><dd>${escapeHtml(bank.live_ifsc)}</dd>` : ""}
      ${bank.live_masked_account ? `<dt>Status</dt><dd>${UI.pill("Verified", "done")}</dd>` : ""}
      ${change && (bank.pending || change.status !== "verified") ? `<dt>Change</dt><dd>${bank.pending ? UI.pill("Waiting for Finance", "waiting") : PortalUI.status(change.status)}
        <span class="portal-muted"> ${escapeHtml(PortalUI.date(change.submitted_at))}</span></dd>` : ""}</dl>`;
  },

  documents(host, docs) {
    host.innerHTML = docs.length ? PortalUI.grid("Documents", [
      { key: "name", label: "Document" }, { key: "until", label: "Valid until", width: 160 }, { key: "status", label: "Status", width: 200 },
    ], docs.map((doc, index) => ({ key: index, cells: {
      name: `<strong>${escapeHtml(this.documentName(doc))}</strong>`, until: doc.expires_on ? PortalUI.date(doc.expires_on) : "—",
      status: PortalUI.status(this.documentStatus(doc)),
    }, values: { until: doc.expires_on } })), { open: false }) : UI.emptyState({ title: "No documents on file", compact: true });
    PortalUI.bindTables(host);
  },

  changeBank(host, details) {
    PortalUI.dialog({
      title: "Change bank account", sub: details.name, submit: "Send",
      body: `<div class="portal-fields">
        <label>Account number<input name="account_no" inputmode="numeric" autocomplete="off" required></label>
        <label>Confirm account number<input name="confirm_account_no" inputmode="numeric" autocomplete="off" required></label>
        <label>IFSC<input name="ifsc" autocapitalize="characters" autocomplete="off" required></label>
        <label>Proof<select name="proof_type" required><option value="cancelled_cheque">Cancelled cheque</option><option value="bank_letter">Bank letter</option></select></label></div>
        <label>Proof file (PDF, JPG or PNG)<input type="file" name="file" ${this.proof}></label>`,
      onSubmit: async (data) => {
        const account = data.get("account_no").trim();
        if (account !== data.get("confirm_account_no").trim()) throw new Error("The account numbers do not match.");
        data.delete("confirm_account_no");
        data.set("account_no", account);
        data.set("ifsc", data.get("ifsc").trim().toUpperCase());
        const submission = await PortalAPI.writer()("/details/bank", "POST", data);
        const refreshed = await PortalUI.profileDetails().catch(() => null);
        if (host.isConnected) this.bank(host.querySelector("[data-bank]"), refreshed?.bank || { ...details.bank, pending: submission });
        UI.toast("Bank details sent for verification");
      },
    });
  },

  addDocument(host, details) {
    PortalUI.dialog({
      title: "Add document", sub: details.name, submit: "Send",
      body: `<div class="portal-fields"><label>Document<select name="document_type" required><option value="">Choose a document</option>
        ${Object.entries(this.documentTypes).map(([key, label]) => `<option value="${key}">${escapeHtml(label)}</option>`).join("")}</select></label>
        ${PortalUI.dateField("Valid until (if shown)", "expires_on")}</div>
        <label>File (PDF, JPG or PNG)<input type="file" name="file" ${this.proof}></label>`,
      onSubmit: async (data) => {
        if (!data.get("expires_on")) data.delete("expires_on");
        const submission = await PortalAPI.writer()("/details/documents", "POST", data);
        const refreshed = await PortalUI.profileDetails().catch(() => null);
        if (host.isConnected) this.documents(host.querySelector("[data-documents]"), refreshed?.documents || [...(details.documents || []), submission]);
        UI.toast("Document sent for review");
      },
    });
  },

  documentName(doc) {
    return this.documentTypes[doc.document_type] || "Supplier document";
  },

  documentStatus(doc) {
    if (doc.status) return doc.status;
    if (doc.expires_on && doc.expires_on < businessToday()) return "expired";
    return doc.verified ? "verified" : "unverified";
  },
};
