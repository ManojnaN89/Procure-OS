const PortalAccount = {
  documentTypes: {
    pan: "PAN card", gst_cert: "GST certificate", udyam: "Udyam certificate", cancelled_cheque: "Cancelled cheque",
    msme_agreement: "MSME agreement", iso: "ISO certificate", licence: "Licence", insurance: "Insurance",
    lower_tds_cert: "Lower TDS certificate",
  },

  payments(host, id) {
    if (id) {
      host.innerHTML = UI.backLink("#/payments", "Payment status") + '<div data-payment-record></div>';
      const body = host.querySelector("[data-payment-record]");
      return PortalUI.load(body, "Loading invoice", async () => {
        let after = null;
        do {
          const page = await PortalAPI.json(`/payments${after === null ? "" : "?after_id=" + encodeURIComponent(after)}`);
          const invoice = page.items.find((row) => String(row.id) === id);
          if (invoice) return invoice;
          after = page.next_after_id ?? null;
        } while (after !== null && body.isConnected);
        throw Object.assign(new Error("Invoice unavailable"), { status: 404 });
      }, (invoice) => {
        body.innerHTML = UI.objectHeader({
          title: invoice.invoice_no, status: PortalUI.status(invoice.status), facets: this.paymentFacets(invoice),
        }) + UI.card({ title: "Payments", body: this.paymentDetail(invoice) });
      });
    }
    host.innerHTML = PortalUI.heading("Payment Status") +
      '<div class="portal-stack" data-payment-list></div>';
    const list = host.querySelector("[data-payment-list]");
    return PortalUI.paged(list, "/payments", "Loading payments…", (items) => {
      list.innerHTML = items.length ? PortalUI.table(["Invoice", "Status", "Due date", "Invoice value", "TDS deducted", "Net paid"],
        items.map((invoice) => [
          UI.recordButton(invoice.invoice_no), PortalUI.status(invoice.status), PortalUI.date(invoice.due_date),
          escapeHtml(PortalUI.money(invoice.gross_amount, invoice.currency, true)), escapeHtml(PortalUI.money(invoice.tds_deducted, invoice.currency, true)),
          escapeHtml(PortalUI.money(invoice.net_paid, invoice.currency, true)),
        ]), { keys: items.map((row) => row.id), open: true, values: items.map((row) => ({
          2: row.due_date, 3: row.gross_amount, 4: row.tds_deducted, 5: row.net_paid,
        })) }) : UI.emptyState({ title: "No payment updates yet" });
      if (!items.length) return;
      const table = list.querySelector(".suite-table-scroll");
      table.dataset.portalBound = "";
      UI.bindTable(table, { onOpen: (key, opener) => {
        const invoice = items.find((row) => String(row.id) === key);
        PortalUI.preview(host, opener, {
          title: "Invoice", number: invoice.invoice_no, status: PortalUI.status(invoice.status),
          href: `#/payments/${encodeURIComponent(key)}`, facets: this.paymentFacets(invoice), body: this.paymentDetail(invoice),
        });
      } });
    });
  },

  paymentFacets(invoice) {
    return [["Invoice date", PortalUI.date(invoice.invoice_date)], ["Due date", PortalUI.date(invoice.due_date)],
      ["Invoice value", escapeHtml(PortalUI.money(invoice.gross_amount, invoice.currency))],
      ["TDS deducted", escapeHtml(PortalUI.money(invoice.tds_deducted, invoice.currency))],
      ["Net paid", escapeHtml(PortalUI.money(invoice.net_paid, invoice.currency))],
      ["Latest payment", PortalUI.date(invoice.paid_date)]];
  },

  paymentDetail(invoice) {
    return invoice.payments.length ? PortalUI.table(
      ["Paid date", "Bank reference", "Paid on this invoice", "Transfer amount", "TDS on transfer"],
      invoice.payments.map((payment) => [
        PortalUI.date(payment.paid_date), PortalUI.text(payment.bank_reference),
        escapeHtml(PortalUI.money(payment.net_paid, payment.currency)),
        escapeHtml(PortalUI.money(payment.transfer_amount, payment.currency)),
        escapeHtml(PortalUI.money(payment.transfer_tds, payment.currency)),
      ]), { values: invoice.payments.map((payment) => ({ 0: payment.paid_date })) },
    ) : UI.emptyState({ title: "No transfers recorded" });
  },

  profile(host) {
    host.innerHTML = '<div class="portal-stack" data-profile></div>';
    const profile = host.querySelector("[data-profile]");
    return PortalUI.load(profile, "Loading your profile…", () => PortalAPI.json("/details"),
      (details) => this.paintProfile(profile, details));
  },

  paintProfile(host, details) {
    const proof = 'accept=".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg" required';
    const contacts = details.contacts;
    host.innerHTML =
      UI.objectHeader({ title: details.name || "Supplier profile", number: details.supplier_code }) +
      UI.card({ title: "Contacts", body: contacts.length ? PortalUI.table(["Name", "Role", "Email", "Phone"], contacts.map((contact) => [
        PortalUI.text(contact.name), PortalUI.text(contact.role), PortalUI.text(contact.email), PortalUI.text(contact.phone),
      ])) : UI.emptyState({ title: "No contacts on file", compact: true }) }) +
      UI.card({ title: "Bank Details", body: `<div class="portal-stack">
        <div data-bank-status></div>
        <details><summary>Submit new bank details</summary>
          <form class="portal-form" data-bank-form>
            <p class="muted">The current account stays active until verification. A new submission replaces any pending request.</p>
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
      UI.card({ title: "Supplier Documents", body: `<div class="portal-stack">
        <div data-documents></div>
        <details><summary>Submit a document</summary>
          <form class="portal-form" data-document-form>
            <div class="portal-fields">
              <label>Document type<select name="document_type" required><option value="">Choose a document</option>
                ${Object.entries(this.documentTypes).map(([key, label]) => `<option value="${key}">${escapeHtml(label)}</option>`).join("")}
              </select></label>
              ${PortalUI.dateField("Expiry date (if shown)", "expires_on")}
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
    const change = bank.pending || bank.latest;
    host.innerHTML = `<dl class="portal-facts">
      <dt>Current verified account</dt><dd>${bank.live_masked_account ? escapeHtml(bank.live_masked_account) : "No verified account on file"}</dd>
      ${change ? `<dt>Bank change</dt><dd>${PortalUI.status(change.status)} · ${PortalUI.date(change.submitted_at)}</dd>` : ""}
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
