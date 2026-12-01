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
      return PortalUI.load(body, "Loading invoice", () => this.readPayment(id, body), (invoice) => {
        const activity = this.paymentActivity(invoice);
        body.innerHTML = UI.objectHeader(this.paymentOptions(invoice))
          + `<div class="doc-layout"><div class="doc-main">${UI.card({ title: "Transfers", body: this.paymentDetail(invoice) })}</div>
            <div class="doc-side">${UI.card({ title: "Activity", body: UI.timeline(activity) })}</div></div>`;
      });
    }
    host.innerHTML = PortalUI.heading("Payment Status") +
      '<div class="portal-stack" data-payment-list></div>';
    const list = host.querySelector("[data-payment-list]");
    return PortalUI.paged(list, "/payments", "Loading payments…", (items) => {
      list.innerHTML = items.length ? PortalUI.table(["Invoice", "Status", "Due date", "Invoice value", "TDS deducted", "Net paid"],
        items.map((invoice) => [
          UI.recordButton("Invoice", invoice.invoice_no), PortalUI.status(invoice.status), PortalUI.date(invoice.due_date),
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
        this.previewPayment(host, invoice, opener);
      } });
    });
  },

  async readPayment(id, host) {
    let after = null;
    do {
      const page = await PortalAPI.json(`/payments${after === null ? "" : "?after_id=" + encodeURIComponent(after)}`);
      const invoice = page.items.find((row) => String(row.id) === String(id));
      if (invoice) return invoice;
      after = page.next_after_id ?? null;
    } while (after !== null && host.isConnected);
    throw Object.assign(new Error("Invoice unavailable"), { status: 404 });
  },

  openPayment(host, id, opener) {
    const href = `#/payments/${encodeURIComponent(id)}`;
    return PortalUI.recordPreview(host, opener, { title: "Invoice", href }, () => this.readPayment(id, host), (panel, invoice) => {
      UI.refreshPanel(panel, { id: "portal-preview", ...this.paymentPreview(invoice) });
      PortalUI.bindTables(panel);
    });
  },

  paymentOptions(invoice) {
    return {
      title: "Invoice", number: invoice.invoice_no, status: PortalUI.status(invoice.status),
      amount: PortalUI.money(invoice.gross_amount, invoice.currency), facets: this.paymentFacets(invoice),
      owner: ["approved", "awaiting_payment", "part_paid", "payment_issue"].includes(invoice.status) ? "Finance" : "",
      nextStep: ({
        part_paid: "Balance awaiting payment", approved: "Awaiting payment", awaiting_payment: "Awaiting payment",
        payment_issue: "Finance reviews the payment",
      })[invoice.status] || "",
    };
  },

  paymentActivity(invoice) {
    return [{ title: "Invoice dated", date: invoice.invoice_date }, ...invoice.payments.map((payment) => ({
      title: "Transfer recorded", date: payment.paid_date, detail: PortalUI.money(payment.net_paid, payment.currency),
    }))].sort((a, b) => String(a.date).localeCompare(String(b.date)));
  },

  paymentPreview(invoice) {
    return { ...this.paymentOptions(invoice), href: `#/payments/${encodeURIComponent(invoice.id)}`,
      items: this.paymentDetail(invoice), activity: this.paymentActivity(invoice) };
  },

  previewPayment(host, invoice, opener) {
    return PortalUI.preview(host, opener, this.paymentPreview(invoice));
  },

  paymentFacets(invoice) {
    return [["Invoice date", PortalUI.date(invoice.invoice_date)], ["Due date", PortalUI.date(invoice.due_date)],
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

  profile(host, edit) {
    host.innerHTML = '<div class="portal-stack" data-profile></div>';
    const profile = host.querySelector("[data-profile]");
    return PortalUI.load(profile, "Loading your profile…", () => PortalAPI.json("/details"),
      (details) => {
        this.paintProfile(profile, details);
        if (["bank", "document"].includes(edit)) profile.querySelector(`[data-open-profile="${edit}"]`).click();
      });
  },

  paintProfile(host, details) {
    const proof = 'accept=".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg" required';
    const contacts = details.contacts;
    host.innerHTML =
      UI.objectHeader({ title: details.name || "Supplier profile",
        actions: '<button type="button" class="btn btn-primary" data-open-profile="bank">Update bank details</button><button type="button" class="btn" data-open-profile="document">Add document</button>' }) +
      '<div class="doc-layout"><div class="doc-main">' +
      UI.card({ title: "Bank Details", body: `<div class="portal-stack">
        <div data-bank-status></div>
        <details data-profile-edit="bank"><summary>Submit new bank details</summary>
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
            ${UI.formActions({ primary: '<button class="btn btn-primary" type="submit">Send for verification</button>' })}
            ${PortalUI.notice()}
          </form>
        </details></div>` }) +
      UI.card({ title: "Supplier Documents", body: `<div class="portal-stack">
        <div data-documents></div>
        <details data-profile-edit="document"><summary>Submit a document</summary>
          <form class="portal-form" data-document-form>
            <div class="portal-fields">
              <label>Document type<select name="document_type" required><option value="">Choose a document</option>
                ${Object.entries(this.documentTypes).map(([key, label]) => `<option value="${key}">${escapeHtml(label)}</option>`).join("")}
              </select></label>
              ${PortalUI.dateField("Expiry date (if shown)", "expires_on")}
              <label>Document file (PDF, JPG or PNG)<input type="file" name="file" ${proof}></label>
            </div>
            ${UI.formActions({ primary: '<button class="btn btn-primary" type="submit">Send for review</button>' })}
            ${PortalUI.notice()}
          </form>
        </details></div>` }) + '</div><div class="doc-side">' +
      UI.card({ title: "Contacts", body: contacts.length ? PortalUI.table(["Name", "Role", "Email", "Phone"], contacts.map((contact) => [
        PortalUI.text(contact.name), PortalUI.text(contact.role), PortalUI.text(contact.email), PortalUI.text(contact.phone),
      ])) : UI.recordEmpty("No contacts on file.") }) + '</div></div>';
    host.querySelectorAll("[data-open-profile]").forEach((button) => button.onclick = () => {
      const edit = host.querySelector(`[data-profile-edit="${button.dataset.openProfile}"]`);
      edit.open = true;
      edit.querySelector("input, select").focus();
    });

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
      data.set("account_no", data.get("account_no").trim());
      data.set("ifsc", data.get("ifsc").trim().toUpperCase());
      const submission = await saveBank("/details/bank", "POST", data);
      if (!host.isConnected) return;
      this.bank(bankStatus, { ...bank, pending: submission });
      bankForm.reset();
      PortalUI.message(notice, "Bank details sent for review.");
      UI.actionToast({ outcome: "Bank details submitted", next: { message: "Finance verifies the account" }, href: "#/details" });
    }, { uploadFeedback: false });

    const saveDocument = PortalAPI.writer();
    PortalUI.bind(docForm, async (data, _, notice) => {
      if (!data.get("expires_on")) data.delete("expires_on");
      const submission = await saveDocument("/details/documents", "POST", data);
      if (!host.isConnected) return;
      docs = docs.filter((row) => row.status !== "pending" || row.document_type !== submission.document_type);
      docs.push(submission);
      this.documents(documents, docs);
      docForm.reset();
      PortalUI.message(notice, "Document sent for review.");
      UI.actionToast({ outcome: "Supplier document submitted", next: { message: "Awaiting document verification" }, href: "#/details" });
    }, { uploadFeedback: false });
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
      UI.recordButton(this.documentName(doc)), PortalUI.date(doc.expires_on), PortalUI.status(this.documentStatus(doc)),
    ]), { open: true }) : UI.emptyState({ title: "No documents on file", compact: true });
    const table = host.querySelector(".suite-table-scroll");
    if (!table) return;
    table.dataset.portalBound = "";
    UI.bindTable(table, { onOpen: (key, opener) => {
      const doc = docs[Number(key)];
      const status = this.documentStatus(doc);
      PortalUI.preview(host, opener, {
        title: this.documentName(doc), status: PortalUI.status(status),
        owner: status === "pending" ? "Verification team" : "",
        nextStep: status === "pending" ? "Await document verification" : "",
        facets: [["Expires", PortalUI.date(doc.expires_on)]],
        items: UI.facts([["Document type", escapeHtml(this.documentName(doc))]]),
        activity: doc.submitted_at ? [{ title: "Document submitted", date: doc.submitted_at }] : [],
        footer: '<button type="button" class="btn" data-update-portal-document>Submit a document</button>',
      });
      host.querySelector("[data-update-portal-document]").onclick = () => {
        host.querySelector("dialog[open] [data-close-panel]").click();
        host.closest("[data-profile]").querySelector('[data-open-profile="document"]').click();
      };
    } });
  },

  documentName(doc) {
    return this.documentTypes[doc.document_type] || "Supplier document";
  },

  documentStatus(doc) {
    return doc.status || (doc.verified ? "verified" : "unverified");
  },
};
