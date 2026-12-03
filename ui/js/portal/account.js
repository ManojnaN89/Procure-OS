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
          + `<div class="doc-layout"><div class="doc-main">${UI.card({ title: invoice.holds?.length ? "Payment hold" : "Transfers", body: this.paymentDetail(invoice) })}</div>
            <div class="doc-side">${UI.card({ title: "Activity", body: UI.timeline(activity) })}</div></div>`;
      });
    }
    host.innerHTML = `<div class="page-header page-header-row"><h1 tabindex="-1">Payment status</h1>
      <button type="button" class="btn" data-download-payments>Download statement</button></div>` +
      `<div data-payment-figures></div><div class="portal-columns portal-rfq-columns">
        <div class="portal-stack" data-payment-list></div><aside class="portal-stack">
          ${UI.card({ title: "Tax at source certificates", body: UI.recordEmpty("No data yet") })}
          ${UI.card({ title: "Early payment discounts", body: '<div data-portal-discounts>No data yet</div>' })}
        </aside></div>`;
    const figures = host.querySelector("[data-payment-figures]");
    void PortalUI.load(figures, "Loading payment figures",
      () => Promise.all([PortalAPI.json("/dashboard"), PortalAPI.json("/payments/summary")]),
      ([{ amounts, counts }, summary]) => {
      figures.innerHTML = UI.kpiRow([
        { label: "Next payment", value: summary.next_amount == null ? "No data yet" : PortalUI.money(summary.next_amount, "INR", true),
          sub: summary.next_date ? PortalUI.date(summary.next_date) : "", tone: "success" },
        { label: "On hold", value: summary.on_hold, tone: "warning" },
        { label: "Paid this year", value: summary.paid_this_year == null ? "No data yet" : PortalUI.money(summary.paid_this_year, "INR", true),
          sub: `FY ${summary.fy} · ${PortalUI.money(amounts.paid, "INR", true)} across ${plural(counts.paid, "paid invoice")} overall`,
          href: "#/dashboard/paid", tone: "info" },
        { label: "Outstanding", value: PortalUI.money(amounts.due, "INR", true),
          sub: plural(counts.due, "open invoice"), href: "#/dashboard/due", tone: "warning" },
      ], "Payment figures");
    });
    const list = host.querySelector("[data-payment-list]");
    host.querySelector("[data-download-payments]").onclick = (event) => this.downloadStatement(event.currentTarget);
    const filters = [["open", "Open", (row) => row.status !== "paid"], ["on_hold", "On hold", (row) => row.status === "on_hold"],
      ["paid", "Paid", (row) => row.status === "paid"], ["all", "All"]];
    let selected = "all";
    return PortalUI.paged(list, "/payments", "Loading payments…", (items, more) => {
      const discounts = items.filter((row) => Number(row.discount) > 0);
      host.querySelector("[data-portal-discounts]").innerHTML = discounts.length ? UI.facts(discounts.map((row) =>
        [row.invoice_no, PortalUI.money(row.discount, "INR", true)])) : "No data yet";
      return PortalUI.filtered(list, "Show invoices", filters, selected, items,
        (results, rows, filter) => this.paintPayments(host, results, rows, filter), (key) => { selected = key; }, { more });
    });
  },

  async downloadStatement(button) {
    button.disabled = true;
    try {
      const rows = [];
      let after = 0;
      do {
        const page = await PortalAPI.json(`/payments?after_id=${encodeURIComponent(after)}`);
        if (!button.isConnected) return;
        rows.push(...page.items);
        after = page.next_after_id;
      } while (after != null);
      UI.downloadRows("supplier-payment-statement.csv",
        ["Invoice", "Purchase orders", "Status", "Due date", "Invoice value (INR)", "TDS (INR)", "Net paid (INR)", "Last paid"],
        rows.map((row) => [row.invoice_no, row.orders?.join(" · "), PortalUI.labels[row.status]?.[0],
          row.due_date, row.gross_amount, row.tds_deducted, row.net_paid, row.paid_date]));
    } catch (error) {
      UI.toast(PortalUI.error(error), "error");
    } finally {
      button.disabled = false;
    }
  },

  paintPayments(host, results, invoices, filter) {
    results.innerHTML = invoices.length ? UI.card({ cls: "portal-list-card", body: PortalUI.table(
      ["Invoice", "Status", "Due date", "Invoice value", "Tax at source", "Net paid"], invoices.map((invoice) => [
        UI.recordButton("Invoice", invoice.invoice_no) + this.paymentReference(invoice)
          + `<small class="portal-row-detail">Invoice date ${PortalUI.date(invoice.invoice_date)}</small>`
          + (invoice.orders?.length ? `<small class="portal-row-detail">${PortalUI.text(invoice.orders.join(" · "))}</small>` : "")
          + (Number(invoice.discount) > 0 ? `<small class="portal-row-detail">${PortalUI.money(invoice.discount, "INR", true)} early payment discount</small>` : ""),
        PortalUI.status(invoice.status) + this.paymentHolds(invoice), PortalUI.date(invoice.due_date),
        escapeHtml(PortalUI.money(invoice.gross_amount, invoice.currency, invoice.status !== "on_hold")),
        escapeHtml(PortalUI.money(invoice.tds_deducted, invoice.currency, true)),
        escapeHtml(PortalUI.money(invoice.net_paid, invoice.currency, true)),
      ]), { keys: invoices.map((row) => row.id), open: true, values: invoices.map((row) => ({
        2: row.due_date, 3: row.gross_amount, 4: row.tds_deducted, 5: row.net_paid,
      })) }) }) : UI.emptyState({ title: filter === "all" ? "No payment updates yet" : "No invoices in this view" });
    const table = results.querySelector(".suite-table-scroll");
    if (!table) return;
    table.dataset.portalBound = "";
    UI.bindTable(table, { onOpen: (key, opener) => {
      const invoice = invoices.find((row) => String(row.id) === key);
      this.previewPayment(host, invoice, opener);
    } });
  },

  paymentReference(invoice) {
    if (!invoice.paid_date) return "";
    const payment = invoice.payments.find((transfer) => transfer.paid_date === invoice.paid_date && transfer.bank_reference);
    const reference = payment ? `Bank reference ${escapeHtml(payment.bank_reference)} · ` : "";
    return `<small class="portal-row-detail">${reference}${PortalUI.date(invoice.paid_date)}</small>`;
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
      amount: PortalUI.money(invoice.gross_amount, invoice.currency, invoice.status !== "on_hold"), facets: this.paymentFacets(invoice),
      owner: ["approved", "awaiting_payment", "part_paid", "payment_issue", "on_hold"].includes(invoice.status) ? "Finance" : "",
      nextStep: ({
        part_paid: "Balance awaiting payment", approved: "Awaiting payment", awaiting_payment: "Awaiting payment",
        payment_issue: "Finance reviews the payment", on_hold: invoice.holds?.[0]?.next_step,
      })[invoice.status] || "",
    };
  },

  paymentActivity(invoice) {
    return [{ title: "Invoice dated", date: invoice.invoice_date }, ...invoice.payments.map((payment) => ({
      title: "Transfer recorded", date: payment.paid_date, detail: PortalUI.money(payment.net_paid, payment.currency, true),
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
      ["Net paid", escapeHtml(PortalUI.money(invoice.net_paid, invoice.currency, true))],
      ["Latest payment", PortalUI.date(invoice.paid_date)]];
  },

  paymentDetail(invoice) {
    if (invoice.holds?.length) return this.paymentHolds(invoice);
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

  paymentHolds(invoice) {
    return (invoice.holds || []).map((hold) =>
      `<p class="portal-payment-hold">${PortalUI.text(hold.reason)} <span>${PortalUI.text(hold.next_step)}</span></p>`
    ).join("");
  },

  profile(host, edit) {
    host.innerHTML = '<div class="portal-stack" data-profile></div>';
    const profile = host.querySelector("[data-profile]");
    return PortalUI.load(profile, "Loading your profile…", () => PortalUI.profileDetails(),
      (details) => {
        this.paintProfile(profile, details);
        if (["bank", "document"].includes(edit)) profile.querySelector(`[data-open-profile="${edit}"]`).click();
      });
  },

  paintProfile(host, details) {
    const proof = 'accept=".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg" required';
    const contacts = details.contacts;
    const company = details.company || {};
    const bankAction = '<button type="button" class="btn btn-primary" data-open-profile="bank">Update bank details</button>';
    const documentAction = '<button type="button" class="btn" data-open-profile="document">Add document</button>';
    host.innerHTML = `<div><div class="portal-row-detail">Company profile</div>${PortalUI.heading(details.name || "Supplier profile")}</div>` +
      '<div class="portal-columns"><div class="portal-stack">' +
      UI.card({ title: "Company", body: UI.facets([["Supplier name", PortalUI.text(details.name)],
        ["Legal name", PortalUI.text(company.legal_name)], ["GSTIN", PortalUI.text(company.gstin)],
        ["PAN", PortalUI.text(company.pan)],
        ["MSME", PortalUI.text([company.msme_category, company.udyam_no].filter(Boolean).join(" · "))],
        ["Address", PortalUI.text(company.address)]]) }) +
      UI.card({ title: "Contacts", body: contacts.length ? `<ul class="portal-profile-list">${contacts.map((contact) => `<li>
        <div><strong>${PortalUI.text(contact.name)}</strong>${contact.email ? `<small>${escapeHtml(contact.email)}</small>` : ""}
          ${contact.phone ? `<small>${escapeHtml(contact.phone)}</small>` : ""}</div>
        ${contact.role ? UI.pill(contact.role, "info", { dot: false }) : ""}</li>`).join("")}</ul>`
        : UI.recordEmpty("No contacts on file.") }) + '</div><div class="portal-stack">' +
      UI.card({ title: "Bank details", actions: bankAction, body: `<div class="portal-stack">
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
      UI.card({ title: "Documents", actions: documentAction, body: `<div class="portal-stack">
        <div data-documents></div>
        <details data-profile-edit="document"><summary>Submit a document</summary>
          <form class="portal-form" data-document-form>
            <div class="portal-fields">
              <label>Document type<select name="document_type" required><option value="">Choose a document</option>
                ${Object.entries(this.documentTypes).map(([key, label]) => `<option value="${key}">${escapeHtml(label)}</option>`).join("")}
              </select></label>
              ${PortalUI.dateField("Expiry date (if shown)", "expires_on")}
              <label class="portal-dropzone">Document file (PDF, JPG or PNG). Drop or choose a file<input type="file" name="file" ${proof}></label>
            </div>
            ${UI.formActions({ primary: '<button class="btn btn-primary" type="submit">Send for review</button>' })}
            ${PortalUI.notice()}
          </form>
        </details></div>` }) + '</div></div>';
    host.querySelectorAll("[data-open-profile]").forEach((button) => button.onclick = () => {
      const edit = host.querySelector(`[data-profile-edit="${button.dataset.openProfile}"]`);
      edit.open = true;
      edit.querySelector("input, select").focus();
    });

    const bankStatus = host.querySelector("[data-bank-status]");
    const documents = host.querySelector("[data-documents]");
    const bankForm = host.querySelector("[data-bank-form]");
    const docForm = host.querySelector("[data-document-form]");
    const dropzone = docForm.querySelector(".portal-dropzone");
    dropzone.ondragover = (event) => { event.preventDefault(); dropzone.classList.add("is-dragging"); };
    dropzone.ondragleave = () => dropzone.classList.remove("is-dragging");
    dropzone.ondrop = (event) => {
      event.preventDefault();
      dropzone.classList.remove("is-dragging");
      if (event.dataTransfer.files.length === 1) docForm.elements.file.files = event.dataTransfer.files;
    };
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
      const refreshed = await PortalUI.profileDetails().catch(() => null);
      if (!host.isConnected) return;
      this.bank(bankStatus, refreshed?.bank || { ...bank, pending: submission });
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
    host.innerHTML = `<dl class="portal-bank-summary">
      <div><dt>Current verified account</dt><dd>${bank.live_masked_account ? escapeHtml(bank.live_masked_account) : "No verified account on file"}</dd>
        ${bank.live_ifsc ? `<dd class="cell-muted">IFSC ${PortalUI.text(bank.live_ifsc)}</dd>` : ""}</div>
      ${change ? `<div${bank.pending ? ' class="portal-bank-pending"' : ""}><dt>Bank change · ${PortalUI.date(change.submitted_at)}</dt>
        <dd>${bank.pending ? UI.pill("Waiting for Finance", "waiting") : PortalUI.status(change.status)}</dd>
        ${change.masked_account ? `<dd>${PortalUI.text(change.masked_account)}</dd>` : ""}
        ${change.ifsc ? `<dd class="cell-muted">IFSC ${PortalUI.text(change.ifsc)}</dd>` : ""}</div>` : ""}
    </dl>${bank.pending ? '<p class="portal-row-detail">The current account stays in use while Finance verifies the change.</p>' : ""}`;
  },

  documents(host, docs) {
    const profile = host.closest("[data-profile]");
    const upload = (doc) => {
      if (!profile) {
        location.hash = "#/details/document";
        return;
      }
      profile.querySelector('[data-open-profile="document"]').click();
      profile.querySelector('[name="document_type"]').value = doc.document_type;
    };
    host.innerHTML = docs.length ? `<ul class="portal-profile-list">${docs.map((doc, index) => `<li>
      <div>${UI.recordButton(this.documentName(doc))}${doc.expires_on ? `<small><span class="sr-only">Expires </span><time datetime="${escapeHtml(doc.expires_on)}">${PortalUI.date(doc.expires_on)}</time></small>` : ""}</div>
      <div class="btn-row">${PortalUI.status(this.documentStatus(doc))}
        ${doc.expires_on && doc.status !== "pending" ? `<button class="btn btn-sm" type="button" data-renew-document="${index}">Upload renewal</button>` : ""}</div></li>`).join("")}</ul>`
      : UI.emptyState({ title: "No documents on file", compact: true });
    host.querySelectorAll("[data-renew-document]").forEach((button) =>
      button.onclick = () => upload(docs[Number(button.dataset.renewDocument)]));
    host.querySelectorAll("[data-row-open]").forEach((opener, index) => opener.addEventListener("click", () => {
      const doc = docs[index];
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
        upload(doc);
      };
    }));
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
