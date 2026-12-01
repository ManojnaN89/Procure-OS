const PortalAccount = {
  documentTypes: {
    pan: "PAN card", gst_cert: "GST certificate", udyam: "Udyam certificate", cancelled_cheque: "Cancelled cheque",
    msme_agreement: "MSME agreement", iso: "ISO certificate", licence: "Licence", insurance: "Insurance",
    lower_tds_cert: "Lower TDS certificate",
  },

  payments(host) {
    host.innerHTML = PortalUI.heading("Payment Status", "Payment updates for your invoices.") +
      '<div class="portal-stack" data-payment-list></div>';
    const list = host.querySelector("[data-payment-list]");
    return PortalUI.paged(list, "/payments", "Loading payments…", (items) => {
      if (!items.length) {
        list.innerHTML = UI.emptyState({ title: "No payment updates yet" });
        return;
      }
      const money = (value, currency) => escapeHtml(PortalUI.money(value, currency));
      list.innerHTML = items.map((invoice) => UI.card({
        title: PortalUI.text(invoice.invoice_no),
        actions: PortalUI.status(invoice.status),
        body: `<div class="portal-stack">
          <dl class="portal-facts portal-fields">
            <div><dt>Invoice date</dt><dd>${PortalUI.date(invoice.invoice_date)}</dd></div>
            <div><dt>Gross amount</dt><dd>${money(invoice.gross_amount, invoice.currency)}</dd></div>
            <div><dt>TDS deducted</dt><dd>${money(invoice.tds_deducted, invoice.currency)}</dd></div>
            <div><dt>Net paid</dt><dd>${money(invoice.net_paid, invoice.currency)}</dd></div>
            <div><dt>Due date</dt><dd>${PortalUI.date(invoice.due_date)}</dd></div>
            <div><dt>Latest paid date</dt><dd>${PortalUI.date(invoice.paid_date)}</dd></div>
          </dl>
          ${invoice.payments.length ? `<details><summary>Payments</summary>${PortalUI.table(
            ["Paid date", "Bank reference", "Paid on this invoice", "Transfer amount", "TDS on transfer"],
            invoice.payments.map((payment) => [
              PortalUI.date(payment.paid_date), PortalUI.text(payment.bank_reference),
              money(payment.net_paid, payment.currency), money(payment.transfer_amount, payment.currency),
              money(payment.transfer_tds, payment.currency),
            ]),
          )}</details>` : ""}
        </div>`,
      })).join("");
    });
  },

  profile(host) {
    host.innerHTML = PortalUI.heading("Supplier Profile") + '<div class="portal-stack" data-profile></div>';
    const profile = host.querySelector("[data-profile]");
    return PortalUI.load(profile, "Loading your profile…", () => PortalAPI.json("/details"),
      (details) => this.paintProfile(profile, details));
  },

  paintProfile(host, details) {
    const proof = 'accept=".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg" required';
    const contacts = details.contacts;
    host.innerHTML =
      UI.card({ title: escapeHtml(details.name || details.supplier_code), body: `<dl class="portal-facts portal-fields">
        <div><dt>Supplier code</dt><dd>${PortalUI.text(details.supplier_code)}</dd></div></dl>
        <h3>Contacts</h3>${contacts.length ? PortalUI.table(["Name", "Role", "Email", "Phone"], contacts.map((contact) => [
          PortalUI.text(contact.name), PortalUI.text(contact.role), PortalUI.text(contact.email), PortalUI.text(contact.phone),
        ])) : UI.emptyState({ title: "No contacts on file", compact: true })}` }) +
      UI.card({ title: "Bank details", body: `<div class="portal-stack">
        <div data-bank-status></div>
        <p>A person at the buying company verifies the new account. Until then, the current account stays in use.</p>
        <details><summary>Submit new bank details</summary>
          <form class="portal-form" data-bank-form>
            <p class="muted">A new submission replaces any bank request still under review.</p>
            <div class="portal-fields">
              <label>New account number<input name="account_no" inputmode="numeric" autocomplete="off" required></label>
              <label>IFSC<input name="ifsc" autocapitalize="characters" autocomplete="off" required></label>
              <label>Proof type<select name="proof_type" required>
                <option value="">Choose proof</option><option value="cancelled_cheque">Cancelled cheque</option><option value="bank_letter">Bank letter</option>
              </select></label>
              <label>Proof file (PDF, JPG or PNG)<input type="file" name="file" ${proof}></label>
            </div>
            <div class="btn-row"><button class="btn btn-primary" type="submit">Send bank details for review</button></div>
            ${PortalUI.notice()}
          </form>
        </details></div>` }) +
      UI.card({ title: "Supplier documents", body: `<div class="portal-stack">
        <div data-documents></div>
        <details><summary>Submit a document</summary>
          <form class="portal-form" data-document-form>
            <p class="muted">A person at the buying company checks your file before verifying it.</p>
            <div class="portal-fields">
              <label>Document type<select name="document_type" required><option value="">Choose a document</option>
                ${Object.entries(this.documentTypes).map(([key, label]) => `<option value="${key}">${escapeHtml(label)}</option>`).join("")}
              </select></label>
              <label>Expiry date (if shown)<input type="date" name="expires_on"></label>
              <label>Document file (PDF, JPG or PNG)<input type="file" name="file" ${proof}></label>
            </div>
            <div class="btn-row"><button class="btn btn-primary" type="submit">Send document for review</button></div>
            ${PortalUI.notice()}
          </form>
        </details></div>` });

    const bankStatus = host.querySelector("[data-bank-status]");
    const documents = host.querySelector("[data-documents]");
    const bankForm = host.querySelector("[data-bank-form]");
    const docForm = host.querySelector("[data-document-form]");
    const bank = details.bank;
    let docs = details.documents;
    this.bank(bankStatus, bank);
    this.documents(documents, docs);

    const saveBank = PortalAPI.writer();
    PortalUI.bind(bankForm, async (data, _, notice) => {
      data.set("file", bankForm.elements.file.files[0]);
      data.set("account_no", data.get("account_no").trim());
      data.set("ifsc", data.get("ifsc").trim().toUpperCase());
      const submission = await saveBank("/details/bank", "POST", data);
      if (!host.isConnected) return;
      this.bank(bankStatus, { ...bank, pending: submission });
      bankForm.reset();
      PortalUI.message(notice, "Bank details sent for review.");
    });

    const saveDocument = PortalAPI.writer();
    PortalUI.bind(docForm, async (data, _, notice) => {
      data.set("file", docForm.elements.file.files[0]);
      if (!data.get("expires_on")) data.delete("expires_on");
      const submission = await saveDocument("/details/documents", "POST", data);
      if (!host.isConnected) return;
      docs = docs.filter((row) => row.status !== "pending" || row.document_type !== submission.document_type);
      docs.push(submission);
      this.documents(documents, docs);
      docForm.reset();
      PortalUI.message(notice, "Document sent for review.");
    });
  },

  bank(host, bank) {
    host.innerHTML = `<dl class="portal-facts">
      <dt>Current verified account</dt><dd>${bank.live_masked_account ? escapeHtml(bank.live_masked_account) : "No verified account on file"}</dd>
      ${bank.pending ? `<dt>Bank change</dt><dd>${PortalUI.status(bank.pending.status)} · Sent ${PortalUI.date(bank.pending.submitted_at)}</dd>` : ""}
    </dl>`;
  },

  documents(host, docs) {
    host.innerHTML = docs.length ? PortalUI.table(["Document", "Expiry date", "Status"], docs.map((doc) => [
      PortalUI.text(Object.hasOwn(this.documentTypes, doc.document_type) ? this.documentTypes[doc.document_type] : doc.document_type),
      PortalUI.date(doc.expires_on),
      PortalUI.status(doc.status || (doc.verified ? "verified" : "unverified")),
    ])) : UI.emptyState({ title: "No documents on file", compact: true });
  },
};
