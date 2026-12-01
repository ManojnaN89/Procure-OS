/**
 * Invoices: the register, and one invoice with its match to the order and the accepted supply.
 *
 * The register shows the invoices by the job they ask of accounts payable: to check (typed, authorisation,
 * approval and notes waiting for a second person), held (the match blocked payment, each with its reason and
 * the next step), waiting for receipt (held only because the goods or the confirmation have not arrived),
 * approved for payment, paid, and bills without an order. Invoices read from documents (drafts) and recovery
 * claims sit above the list when there are any.
 *
 * The invoice page is four tabs: Match (why it is held, the per-line match, what to do), Tax and TDS (the GST
 * check and the tax at source to confirm), Document (the supplier's papers) and History (the order trace and the
 * audit). Every figure, permission and next step comes from the server (a held invoice's next step is the
 * register's `next_action`); this screen only lays the server's words out. Money on the invoice itself is shown
 * with paise (`formatMoney`); the register uses `formatCurrency`.
 */
const InvoicesView = {
  esc(value) {
    return escapeHtml(value);
  },

  STATUS: {
    received: "Received",
    matched: "Matched",
    blocked: "Blocked",
    awaiting_authorisation: "Waiting for authorisation",
    awaiting_approval: "Waiting for approval",
    approved: "Approved for payment",
    part_paid: "Part paid",
    paid: "Paid",
    cancelled: "Cancelled",
  },
  TONE: {
    received: "waiting", matched: "done", blocked: "blocked", awaiting_authorisation: "waiting",
    awaiting_approval: "waiting", approved: "done", part_paid: "waiting", paid: "done", cancelled: "draft",
  },
  TYPE: { invoice: "Invoice", credit_note: "Credit note", debit_note: "Debit note" },
  REASON: {
    price_variance: "Price above the order price",
    qty_over_received: "Quantity more than was received",
    service_not_confirmed: "The service is not confirmed",
    irn_missing: "No IRN on an e-invoice",
    gstin_mismatch: "GSTIN does not match",
    tax_not_allowed: "GST charged by a supplier who cannot",
    tax_head: "The tax split does not match the place of supply",
    gst_mismatch: "The GST rate or split does not match the order",
    arithmetic_mismatch: "The invoice does not add up",
  },

  canBook() { return Auth.can("invoice.book"); },
  canMatch() { return Auth.can("invoice.match"); },
  canView() { return Auth.can("invoice.view", "invoice.match", "invoice.approve"); },
  docNo(value) { return `<span class="doc-no">${this.esc(value)}</span>`; },
  status(value) {
    const raw = String(value || "").replace(/_/g, " ");
    const label = this.STATUS[value] || raw.charAt(0).toUpperCase() + raw.slice(1);
    return UI.pill(label, this.TONE[value] || "draft");
  },
  supplierWord() { return UI.label("supplier", "Supplier"); },
  pluralLabel(key, fallback) {
    const labels = ((typeof Auth !== "undefined" && Auth.me) || {}).labels || {};
    return escapeHtml((labels[key] || {}).plural || fallback);
  },
  /** India's business day (never the browser's UTC day). */
  today() { return businessToday(); },
  /** A rate as people read it: "5.00" is "5%". */
  rate(value) { return `${formatQty(value)}%`; },
  /**
   * The totals under an invoice's lines, in rupees and paise (UI.totals shows whole rupees). Zero tax lines are
   * left out; the last pair is the grand total.
   */
  docTotals(pairs) {
    const rows = pairs.filter(([label, v], i) => i === pairs.length - 1 || !/GST|cess|Round off/i.test(label) || Number(v) !== 0);
    return `<dl class="totals">${rows.map(([label, v], i) => {
      const grand = i === rows.length - 1 ? " grand" : "";
      return `<dt class="${grand}">${escapeHtml(label)}</dt><dd class="${grand}">${formatMoney(v)}</dd>`;
    }).join("")}</dl>`;
  },
  /**
   * A button that asks before it acts: the first click says what will happen in its own words, the second does it.
   * Returns true on the second click. (No browser dialog; the wording restates what and how much.)
   */
  armed(button, question) {
    if (button.dataset.armed === "1") { delete button.dataset.armed; return true; }
    button.dataset.armed = "1";
    button.dataset.label = button.dataset.label || button.innerHTML;
    button.textContent = question;
    setTimeout(() => { if (button.dataset.armed === "1") { delete button.dataset.armed; button.innerHTML = button.dataset.label; } }, 6000);
    return false;
  },
  /** Runs a write with its button disabled, and gives the button back whatever happens. */
  async busy(button, work) {
    if (button) button.disabled = true;
    try { return await work(); }
    finally { if (button && document.body.contains(button)) { button.disabled = false; if (button.dataset.label) button.innerHTML = button.dataset.label; } }
  },

  async render(container, params) {
    if (!this.canView()) {
      container.innerHTML = UI.errorState({
        title: "Invoices are not available to your role",
        text: "Ask an administrator for invoice access if you need to verify or approve supplier invoices.",
      });
      return;
    }
    if (params && params.id === "new") return this.renderEntry(container);
    if (params && params.id) return this.renderDetail(container, params.id);
    return this.renderList(container);
  },

  /** The list views, and which server rows each one shows. `data-s` is what the tests and scripts click. */
  VIEWS: {
    to_check: {
      label: "To check",
      rows: (r) => ["received", "matched", "awaiting_authorisation", "awaiting_approval"].includes(r.status),
      empty: "Nothing is waiting to be checked",
      emptyText: "Invoices you enter, notes waiting for a second person, and authorisation steps appear here.",
    },
    blocked: {
      label: "Held",
      rows: (r) => r.status === "blocked",
      empty: "Nothing is held",
      emptyText: "An invoice the match cannot agree to appears here with its reason and the next step.",
    },
    wait_receipt: {
      label: "Waiting for receipt",
      rows: (r) => r.status === "blocked" && /^Wait for/.test(r.next_action || ""),
      empty: "Nothing is waiting for a receipt or a confirmation",
      emptyText: "A held invoice whose goods have not been accepted, or whose service is not confirmed, appears here. It is matched again by itself when they arrive.",
    },
    approved: {
      label: "Approved",
      rows: (r) => ["approved", "part_paid"].includes(r.status),
      empty: "Nothing is approved for payment",
      emptyText: "Invoices the match agreed to appear here until finance pays them.",
    },
    paid: {
      label: "Paid",
      rows: (r) => r.status === "paid",
      empty: "Nothing is paid yet",
      emptyText: "Invoices a payment run settled appear here.",
    },
    cancelled: {
      label: "Cancelled",
      rows: (r) => r.status === "cancelled",
      empty: "Nothing is cancelled",
      emptyText: "An invoice withdrawn before payment is kept here for its audit trail.",
    },
    non_po: {
      label: "Without an order",
      kind: true,
      rows: (r) => r.kind === "non_po",
      empty: "No bills without an order",
      emptyText: "A bill under an approved category appears here.",
    },
  },

  async renderList(container) {
    // the action area stays in the page for every role; a role that may not enter an invoice reads who does
    const actions = this.canBook()
      ? `<button type="button" class="btn btn-primary" id="uploadInvoice"><i class="ti ti-upload" aria-hidden="true"></i>Upload an invoice</button>
         <button type="button" class="btn" id="newInvoice"><i class="ti ti-plus" aria-hidden="true"></i>Enter an invoice</button>
         <input type="file" id="invFile" accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp" class="sr-only" aria-label="Invoice document">`
      : `<span class="help">Only AP enters an invoice</span>`;
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div><h1>${this.pluralLabel("invoice", "Invoices")}</h1><p>Supplier invoices checked against the order and the accepted goods or confirmed service.</p></div>
        <div class="page-actions">${actions}</div>
      </div>
      <div id="invDrafts"></div>
      <div id="claimWrap"></div>
      <div class="tabs" id="invFilter" role="tablist" aria-label="Invoice views">
        ${Object.entries(this.VIEWS).map(([key, view], index) => `<button type="button" class="tab${index === 0 ? " active" : ""}" role="tab" aria-selected="${index === 0}" data-s="${key}">
          ${view.label}<span class="count cx-tab-count" hidden></span></button>`).join("")}
      </div>
      <div id="tableWrap" class="table-wrap">${UI.loadingState(4, "Loading invoices")}</div>`;
    const newButton = document.getElementById("newInvoice");
    if (newButton) newButton.addEventListener("click", () => { window.location.hash = "#/invoices/new"; });
    this.wireDrafts(container);
    this.paintClaims();
    let register = null;
    const load = async (viewKey) => {
      const wrap = document.getElementById("tableWrap");
      if (!wrap) return;
      const view = this.VIEWS[viewKey] || this.VIEWS.to_check;
      if (!register) wrap.innerHTML = UI.loadingState(4, "Loading invoices");
      try {
        // one read of the register; the views group it (the server works out each held invoice's next step)
        register = register || await API.getJSON("/api/invoices");
        const rows = register;
        if (!document.body.contains(wrap)) return;
        this.paintCounts(rows);
        const mine = rows.filter(view.rows);
        const limitNote = rows.length === 500
          ? `<div class="card-foot cell-muted">Showing the first 500. Use the search or a view to narrow it.</div>`
          : "";
        const shown = mine.length
          ? `<table class="data-table"><thead><tr><th>Invoice</th><th>${this.supplierWord()}</th><th>Supplier's number</th><th>Date</th><th>Amount</th><th>Status and next step</th></tr></thead><tbody>
              ${mine.map((r) => this.listRow(r)).join("")}</tbody></table>`
          : UI.emptyState({
              title: rows.length ? view.empty : "No invoices yet",
              text: rows.length ? view.emptyText : "",
              next: rows.length ? "" : "enter a supplier invoice for accepted goods, or upload the document.",
              icon: "ti-file-invoice",
            });
        wrap.innerHTML = shown + limitNote;
        wrap.querySelectorAll("tr[data-id]").forEach((tr) => {
          const open = () => { window.location.hash = `#/invoices/${encodeURIComponent(tr.dataset.id)}`; };
          tr.addEventListener("click", open);
          tr.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
        });
        UI.enhanceTables(wrap);
      } catch {
        register = null;
        if (document.body.contains(wrap)) wrap.innerHTML = UI.errorState({ title: "Invoices could not load", text: "Reload the page; if it still fails, tell your administrator." });
      }
    };
    document.querySelectorAll("#invFilter .tab").forEach((button) => button.addEventListener("click", () => {
      document.querySelectorAll("#invFilter .tab").forEach((tab) => {
        const active = tab === button;
        tab.classList.toggle("active", active);
        tab.setAttribute("aria-selected", String(active));
      });
      load(button.dataset.s || "to_check");
    }));
    await load("to_check");
  },

  /** One row of the register: the invoice, its supplier, and its status with the next step in the server's words. */
  listRow(r) {
    return `<tr data-id="${this.esc(r.id)}" tabindex="0" aria-label="Open invoice ${this.esc(r.id)}">
      <td>${this.docNo(r.id)}${r.type !== "invoice" ? ` ${UI.pill(this.TYPE[r.type] || r.type, "info", { dot: false })}` : ""}${r.kind === "non_po" ? ` ${UI.pill("Without an order", "muted", { dot: false })}` : ""}</td>
      <td>${this.esc(r.supplier)}${r.category ? `<div class="cell-muted text-xs">${this.esc(r.category)}</div>` : ""}</td>
      <td>${this.esc(r.number)}</td><td>${formatDate(r.date)}</td><td class="num">${formatCurrency(r.total)}</td>
      <td>${this.status(r.status)}${r.reason ? `<div class="cell-muted text-xs">${this.esc(r.reason)}</div>` : ""}${r.next_action ? `<div class="next-action text-xs"><strong>Next:</strong> ${this.esc(r.next_action)}</div>` : ""}</td>
    </tr>`;
  },

  /** How many invoices each view holds, on the tab itself; a held count reads hot. */
  paintCounts(rows) {
    Object.entries(this.VIEWS).forEach(([key, view]) => {
      const tab = document.querySelector(`#invFilter .tab[data-s="${key}"]`);
      const count = tab ? tab.querySelector(".count") : null;
      if (!count) return;
      const n = rows.filter(view.rows).length;
      count.textContent = String(n);
      count.hidden = !n;
      count.classList.toggle("is-hot", key === "blocked" && n > 0);
    });
  },

  async paintClaims() {
    const box = document.getElementById("claimWrap");
    if (!box) return;
    if (!Auth.can("invoice.view", "po.create")) return; // an approver without the invoice register is not sent a refusal to read
    try {
      const claims = await API.getJSON("/api/recovery-claims");
      if (!claims.length || !document.body.contains(box)) { box.innerHTML = ""; return; }
      box.innerHTML = UI.card({
        title: `Recovery claims (${claims.length})`,
        sub: "Returns with no replacement; read only for accounts payable.",
        body: `<div class="table-wrap"><table class="data-table"><thead><tr><th>Claim</th><th data-label="supplier">${this.supplierWord()}</th><th>Order</th><th>Quantity</th><th>Taxable</th><th>CGST</th><th>SGST</th><th>IGST</th><th>Total</th><th>Invoices</th><th>Status</th></tr></thead><tbody>
          ${claims.map((c) => `<tr><td>${this.docNo(c.no)}<div class="cell-muted text-xs">${this.docNo(c.return_no)}</div></td><td>${this.esc(c.supplier)}</td>
            <td><a href="#/purchase-orders/${encodeURIComponent(c.po_no)}">${this.docNo(c.po_no)}</a></td><td>${this.esc(formatQty(c.qty))}</td>
            <td>${formatCurrency(c.taxable)}</td><td>${formatCurrency(c.cgst)}</td><td>${formatCurrency(c.sgst)}</td><td>${formatCurrency(c.igst)}</td><td>${formatCurrency(c.total)}</td>
            <td class="cell-muted text-xs">${(c.invoices || []).map((no) => this.docNo(no)).join(", ")}</td><td>${statusBadge(c.status)}${c.debit_note_no ? ` · ${this.docNo(c.debit_note_no)}` : ""}</td></tr>`).join("")}
        </tbody></table></div>`,
      });
      UI.enhanceTables(box);
    } catch { if (document.body.contains(box)) box.innerHTML = ""; }
  },

  async wireDrafts() {
    const box = document.getElementById("invDrafts");
    const file = document.getElementById("invFile");
    const upload = document.getElementById("uploadInvoice");
    if (!box) return;
    if (upload && file) {
      upload.addEventListener("click", () => file.click());
      file.addEventListener("change", async () => {
        if (!file.files.length) return;
        const form = new FormData();
        form.append("file", file.files[0]);
        upload.disabled = true;
        upload.textContent = "Reading…";
        try {
          const res = await Auth.fetch("/api/invoice-drafts/upload", { method: "POST", body: form });
          if (res.ok) UI.toast("Invoice read. Check the draft before entering it.", "success");
          else {
            const data = await res.json().catch(() => ({}));
            UI.toast(data.detail || "The invoice could not be read.", "warning");
          }
        } catch { UI.toast("The invoice could not be uploaded.", "warning"); }
        finally { file.value = ""; upload.disabled = false; upload.innerHTML = `<i class="ti ti-upload" aria-hidden="true"></i>Upload an invoice`; }
        this.paintDrafts(box);
      });
    }
    this.paintDrafts(box);
  },

  async paintDrafts(box) {
    if (!Auth.can("invoice.view", "invoice.book")) { box.innerHTML = ""; return; }
    try {
      const drafts = await API.getJSON("/api/invoice-drafts");
      if (!drafts.length || !document.body.contains(box)) { box.innerHTML = ""; return; }
      const WAY = { qr: "Read from its QR code", model: "Read by the assistant and checked against the page", none: "Not read" };
      box.innerHTML = UI.card({
        title: `Invoices read from documents (${drafts.length})`,
        sub: "Check what was read, correct any value, then enter the invoice.",
        body: drafts.map((d) => `<div class="draft-row" data-id="${this.esc(d.id)}">
          <div><strong>${this.esc(d.supplier || "Unknown supplier")}</strong> · ${this.docNo(d.number || d.filename || "")} ${d.date ? `· ${formatDate(d.date)}` : ""} ${d.total ? `· ${formatCurrency(d.total)}` : ""}</div>
          <div class="cell-muted text-xs">${d.path === "model" ? `${UI.pill("Read by the assistant", "ai", { dot: false })} ` : ""}${this.esc(WAY[d.path] || "Read from the document")} · ${this.esc(d.source)}${d.kind === "non_po" ? " · without an order" : ""}${d.received_on ? ` · received ${formatDate(d.received_on)}` : ""}</div>
          ${d.problems.map((p) => `<div class="field-error">${this.esc(p)}</div>`).join("")}
          ${d.assumptions.map((p) => `<div class="cell-muted text-xs">Assumed: ${this.esc(p)}</div>`).join("")}
          <div class="btn-row u-mt-2">${this.canBook() ? `<button type="button" class="btn btn-primary btn-sm" data-review="${this.esc(d.id)}" data-act="confirm">Check and enter</button><button type="button" class="btn btn-sm" data-dismiss="${this.esc(d.id)}" data-act="dismiss">Dismiss</button>` : `<span class="help">Only AP enters an invoice</span>`}</div>
          <div class="draft-note field-error text-xs" role="status"></div>
        </div>`).join(""),
      });
      box.querySelectorAll("[data-review]").forEach((button) => button.addEventListener("click", () => this.reviewDraft(button.dataset.review, box)));
      box.querySelectorAll("[data-dismiss]").forEach((button) => button.addEventListener("click", async () => {
        const row = button.closest(".draft-row");
        const note = row.querySelector(".draft-note");
        if (!this.armed(button, "Dismiss this draft? Click again")) return;
        note.textContent = "";
        await this.busy(button, async () => {
          try {
            const res = await API.postJSON(`/api/invoice-drafts/${encodeURIComponent(button.dataset.dismiss)}/dismiss`, {});
            if (res.ok) { this.paintDrafts(box); return; }
            note.textContent = res.data.detail || "The draft was not dismissed.";
          } catch { note.textContent = "The draft was not dismissed. Check your connection and try again."; }
        });
      }));
    } catch { if (document.body.contains(box)) box.innerHTML = ""; }
  },

  async reviewDraft(id, box) {
    let draft;
    try { draft = await API.getJSON(`/api/invoice-drafts/${encodeURIComponent(id)}`); }
    catch { UI.toast("The draft could not be opened.", "warning"); return; }
    let suppliers = [];
    try { suppliers = await API.getJSON("/api/vendors?status=active"); } catch { /* the code stays editable below */ }
    const supplierOptions = suppliers.map((s) => `<option value="${this.esc(s.code || s.id)}"${(s.code || s.id) === draft.supplier_code ? " selected" : ""}>${this.esc(s.name || s.legal_name || s.id)}</option>`).join("");
    // the document beside the fields when the API gives it (a draft read from an upload or a mail keeps its file)
    const documentUrl = draft.document_id ? `/api/files/${encodeURIComponent(draft.document_id)}` : draft.document_url || "";
    const documentPane = documentUrl
      ? `<div class="doc-side"><div class="card"><div class="card-head"><div><h2 class="card-title">The document</h2><p class="card-sub">${this.esc(draft.filename || "Uploaded document")}</p></div></div>
          <div class="card-body" style="padding:0;">
            ${String(draft.filename || "").toLowerCase().endsWith(".pdf")
              ? `<iframe src="${this.esc(documentUrl)}" title="Invoice document" style="width:100%;height:560px;border:0;background:var(--color-surface-sunken);"></iframe>`
              : `<img src="${this.esc(documentUrl)}" alt="Invoice document" style="width:100%;display:block;">`}
          </div></div></div>`
      : "";
    const checkForm = `<form id="draftReviewForm">
        <div class="form-grid">
          <label>${this.supplierWord()}<select id="drSupplier" required>${supplierOptions}${draft.supplier_code && !supplierOptions.includes(`value="${this.esc(draft.supplier_code)}"`) ? `<option value="${this.esc(draft.supplier_code)}" selected>${this.esc(draft.supplier || draft.supplier_code)}</option>` : ""}</select></label>
          <label>Supplier's invoice number<input id="drNumber" required value="${this.esc(draft.number || "")}"></label>
          <label>Invoice date<input id="drDate" type="date" required value="${this.esc(draft.date || "")}"></label>
          <label>Document type<select id="drType"><option value="invoice"${draft.type === "invoice" ? " selected" : ""}>Invoice</option><option value="credit_note"${draft.type === "credit_note" ? " selected" : ""}>Credit note</option><option value="debit_note"${draft.type === "debit_note" ? " selected" : ""}>Debit note</option></select></label>
          <label>Invoice it is for (credit or debit note)<input id="drRef" value="${this.esc(draft.ref_invoice_no || "")}" placeholder="Our invoice number"></label>
          <label>Why this is not a duplicate (when asked)<input id="drDuplicate" value="${this.esc(draft.not_duplicate_reason || "")}"></label>
        </div>
        ${draft.problems.length ? UI.callout("warning", "Correct what could not be read", `<p>${draft.problems.map((p) => this.esc(p)).join("<br>")}</p><p>If a bill without an order needs a category or cost centre that was not read, enter it by hand instead.</p>`) : ""}
        <div class="table-wrap u-mt-3"><table class="data-table"><thead><tr><th>Order line</th><th>Description</th><th>Quantity</th><th>Unit price</th><th>Taxable</th><th>GST %</th></tr></thead><tbody>
          ${(draft.lines || []).map((line, pos) => `<tr><td>${line.po_no ? `${this.docNo(line.po_no)} / ${this.esc(line.po_line_no)}` : "Without an order"}</td>
            <td>${line.po_no ? this.esc(line.description || "") : `<input class="dr-desc" data-pos="${pos}" aria-label="Line ${pos + 1} description" value="${this.esc(line.description || "")}">`}</td>
            <td><input class="dr-qty" data-pos="${pos}" type="number" min="0" step="any" aria-label="Line ${pos + 1} quantity" value="${this.esc(line.qty || "")}"></td>
            <td><input class="dr-price" data-pos="${pos}" type="number" min="0" step="any" aria-label="Line ${pos + 1} unit price" value="${this.esc(line.unit_price || "")}"></td>
            <td class="num">${formatMoney(line.taxable)}</td>
            <td><input class="dr-gst" data-pos="${pos}" type="number" min="0" step="any" aria-label="Line ${pos + 1} GST rate" value="${this.esc(line.gst_rate || "")}"></td></tr>`).join("")}
        </tbody></table></div>
        <p class="help u-mt-2">Taxable is the amount printed on the document. ${draft.total ? `The document reads ${formatMoney(draft.total)} with tax.` : ""} The platform works the totals out again when the invoice is entered.</p>
        <div class="form-actions u-mt-3"><button type="submit" class="btn btn-primary" id="draftConfirm" data-act="confirm">Enter and match</button><button type="button" class="btn" id="draftBack">Back to drafts</button></div>
        <div id="draftReviewNote" class="field-error text-sm" role="status"></div>
      </form>`;
    box.innerHTML = UI.card({
      title: "Check the invoice read from the document",
      sub: `${draft.path === "model" ? `${UI.pill("Read by the assistant", "ai", { dot: false })} ` : ""}${this.esc(draft.filename || "Uploaded document")} · received ${formatDate(draft.received_on)}`,
      body: documentUrl ? `<div class="doc-layout"><div class="doc-main">${checkForm}</div>${documentPane}</div>` : checkForm,
    });
    document.getElementById("draftBack").addEventListener("click", () => this.paintDrafts(box));
    document.getElementById("draftReviewForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      const note = document.getElementById("draftReviewNote");
      const lines = {};
      box.querySelectorAll(".dr-qty").forEach((input) => {
        const pos = input.dataset.pos;
        lines[pos] = {
          qty: input.value,
          unit_price: box.querySelector(`.dr-price[data-pos="${pos}"]`).value,
          gst_rate: box.querySelector(`.dr-gst[data-pos="${pos}"]`).value,
          description: (box.querySelector(`.dr-desc[data-pos="${pos}"]`) || {}).value || undefined,
        };
      });
      const edits = {
        supplier_code: document.getElementById("drSupplier").value,
        invoice_number: document.getElementById("drNumber").value,
        invoice_date: document.getElementById("drDate").value,
        doc_type: document.getElementById("drType").value,
        ref_invoice_no: document.getElementById("drRef").value,
        not_duplicate_reason: document.getElementById("drDuplicate").value,
        lines,
      };
      note.textContent = "";
      await this.busy(document.getElementById("draftConfirm"), async () => {
        try {
          const res = await API.postJSON(`/api/invoice-drafts/${encodeURIComponent(id)}/confirm`, { edits });
          if (res.ok) { UI.toast("Invoice entered and matched.", "success"); window.location.hash = `#/invoices/${encodeURIComponent(res.data.invoice)}`; return; }
          note.textContent = res.data.detail || "The invoice was not entered.";
        } catch { note.textContent = "The invoice could not be entered. Check your connection and try again."; }
      });
    });
    UI.enhanceTables(box);
    box.scrollIntoView({ behavior: "smooth", block: "start" });
  },

  async renderEntry(container) {
    if (!this.canBook()) {
      // the two sections of the entry page stay; only the person who may enter an invoice gets the forms
      container.innerHTML = `
        <div class="page-header">${UI.backLink("#/invoices", this.pluralLabel("invoice", "Invoices"))}<h1>Enter an invoice</h1><p>Choose the supplier, then enter what the supplier's document says. The platform matches it immediately.</p></div>
        ${UI.card({ title: "What is the invoice against?", body: `<p class="help">Only AP enters an invoice</p>` })}
        <div id="entryBox">${UI.card({ title: "Invoice details", body: `<p class="help">Only AP enters an invoice</p>` })}</div>`;
      return;
    }
    container.innerHTML = `
      <div class="page-header">${UI.backLink("#/invoices", this.pluralLabel("invoice", "Invoices"))}<h1>Enter an invoice</h1><p>Choose the supplier, then enter what the supplier's document says. The platform matches it immediately.</p></div>
      ${UI.card({
        title: "What is the invoice against?",
        body: `<label class="field">Invoice basis<select id="invKind"><option value="po">A purchase order</option><option value="non_po">No purchase order: a bill under an approved category</option></select></label>`,
      })}
      <div id="entryBox">${UI.loadingState(4, "Loading invoice entry")}</div>`;
    document.getElementById("invKind").addEventListener("change", (event) => {
      if (event.target.value === "non_po") this.renderBillEntry(container);
      else this.renderOrderEntry(container);
    });
    await this.renderOrderEntry(container);
  },

  async renderOrderEntry(container) {
    const box = document.getElementById("entryBox");
    if (!box) return;
    let ready = [];
    try { ready = await API.getJSON("/api/invoicing/ready"); }
    catch { box.innerHTML = UI.errorState({ title: "Invoiceable lines could not load", text: "Reload the page; if it still fails, tell your administrator." }); return; }
    const suppliers = [...new Map(ready.map((row) => [row.supplier_code, row.supplier])).entries()];
    if (!suppliers.length) {
      box.innerHTML = UI.emptyState({ title: "Nothing is waiting to be invoiced", text: "Goods must be accepted, or a service line must be on an issued order, before its invoice can be entered.", icon: "ti-file-invoice" });
      return;
    }
    box.innerHTML = UI.card({
      title: "Invoice details",
      body: `<form id="orderInvoiceForm">
        <div class="form-grid">
          <label>${this.supplierWord()}<select id="invSupplier">${suppliers.map(([code, name]) => `<option value="${this.esc(code)}">${this.esc(name)}</option>`).join("")}</select></label>
          <label>Document type<select id="invType"><option value="invoice">Invoice</option><option value="credit_note">Credit note</option></select></label>
          <label>Supplier's invoice number<input id="invNo" required autocomplete="off"></label>
          <label>Invoice date<input id="invDate" type="date" required value="${this.today()}"></label>
          <label>Invoice it is for (credit note)<input id="invRef" placeholder="Our invoice number"></label>
          <label>${this.supplierWord()} GSTIN<input id="invSG" autocomplete="off"></label>
          <label>Our GSTIN<input id="invBG" autocomplete="off"></label>
          <label>IRN (e-invoice)<input id="invIrn" autocomplete="off"></label>
          <label>E-way bill number<input id="invEway" autocomplete="off"></label>
        </div>
        <div id="invLines" class="u-mt-3"></div>
        <div class="form-actions u-mt-3"><button type="submit" class="btn btn-primary" id="invSave">Enter and match</button></div>
        <div id="invNote" class="field-error text-sm" role="status"></div>
        <div id="orderDup" class="form-grid u-mt-2" hidden><label>Why is it not a duplicate?<input id="orderDupReason"></label><button type="button" class="btn" id="orderDupOk">Enter with this reason</button></div>
      </form>`,
    });
    const paint = () => {
      const code = document.getElementById("invSupplier").value;
      const mine = ready.filter((row) => row.supplier_code === code);
      document.getElementById("invSG").value = (mine[0] || {}).supplier_gstin || "";
      document.getElementById("invBG").value = (mine[0] || {}).buyer_gstin || "";
      document.getElementById("invLines").innerHTML = `<div class="table-wrap"><table class="data-table"><thead><tr><th>Order</th><th>Item</th><th>Can be invoiced</th><th>Quantity on the invoice</th><th>Price on the invoice</th></tr></thead><tbody>
        ${mine.map((row) => `<tr data-po="${this.esc(row.po_no)}" data-line="${this.esc(row.line_no)}" data-rate="${this.esc(row.gst_rate)}">
          <td><a href="#/purchase-orders/${encodeURIComponent(row.po_no)}">${this.docNo(row.po_no)}</a></td><td>${this.esc(row.name)}<div class="cell-muted text-xs">${this.esc(row.item_code)}</div></td>
          <td>${this.esc(formatQty(row.available))} <span class="cell-muted">${this.esc(row.uom)}</span></td>
          <td><input class="il-qty u-w-input-sm" type="number" min="0" step="any" aria-label="Quantity for ${this.esc(row.name)}"></td>
          <td><input class="il-price u-w-input-md" type="number" min="0" step="any" value="${this.esc(row.unit_price)}" aria-label="Price for ${this.esc(row.name)}"></td></tr>`).join("")}</tbody></table></div>`;
      UI.enhanceTables(document.getElementById("invLines"));
    };
    document.getElementById("invSupplier").addEventListener("change", paint);
    document.getElementById("invType").addEventListener("change", (event) => {
      document.getElementById("invRef").closest("label").hidden = event.target.value !== "credit_note";
    });
    document.getElementById("invRef").closest("label").hidden = true;
    paint();
    const send = async (reason) => {
      const note = document.getElementById("invNote");
      const save = document.getElementById("invSave");
      const lines = [...document.querySelectorAll("#invLines tr[data-po]")].map((tr) => ({
        po_no: tr.dataset.po,
        po_line_no: Number(tr.dataset.line),
        gst_rate: tr.dataset.rate,
        qty: tr.querySelector(".il-qty").value,
        unit_price: tr.querySelector(".il-price").value,
      })).filter((line) => line.qty !== "" && Number(line.qty) > 0);
      if (!lines.length) { note.textContent = "Enter the quantity on at least one line."; return; }
      note.textContent = "";
      save.disabled = true;
      save.textContent = "Entering…";
      try {
        const res = await API.postJSON("/api/invoices", {
          supplier_code: document.getElementById("invSupplier").value,
          type: document.getElementById("invType").value,
          number: document.getElementById("invNo").value,
          date: document.getElementById("invDate").value,
          supplier_gstin: document.getElementById("invSG").value,
          buyer_gstin: document.getElementById("invBG").value,
          irn: document.getElementById("invIrn").value,
          eway_bill_no: document.getElementById("invEway").value,
          ref_invoice_no: document.getElementById("invRef").value,
          lines,
          ...(reason ? { not_duplicate_reason: reason } : {}),
        });
        if (res.ok) { window.location.hash = `#/invoices/${encodeURIComponent(res.data.invoice)}`; return; }
        note.textContent = res.data.detail || "The invoice was not entered.";
        if ((res.data.detail || "").includes("may be the same bill")) document.getElementById("orderDup").hidden = false;
      } catch { note.textContent = "The invoice could not be entered. Check your connection and try again."; }
      finally { save.disabled = false; save.textContent = "Enter and match"; }
    };
    document.getElementById("orderInvoiceForm").addEventListener("submit", (event) => { event.preventDefault(); send(null); });
    document.getElementById("orderDupOk").addEventListener("click", () => {
      const reason = document.getElementById("orderDupReason").value.trim();
      if (!reason) { document.getElementById("invNote").textContent = "Give a reason before entering a possible duplicate."; return; }
      send(reason);
    });
  },

  async uploadEvidence(file) {
    const form = new FormData();
    form.append("file", file);
    const res = await Auth.fetch("/api/files?doc_type=invoice_evidence", { method: "POST", body: form });
    if (!res.ok) throw new Error("The document could not be uploaded.");
    return (await res.json()).id;
  },

  async renderBillEntry(container) {
    const box = document.getElementById("entryBox");
    if (!box) return;
    let vendors = [];
    try { vendors = (await API.getJSON("/api/vendors?status=active")).map((vendor) => [vendor.code || vendor.id, vendor.name || vendor.legal_name]); }
    catch { box.innerHTML = UI.errorState({ title: "Suppliers could not load", text: "Reload the page; if it still fails, tell your administrator." }); return; }
    const line = () => `<tr><td><input class="bl-desc" placeholder="What was supplied" aria-label="Line description"></td><td><input class="bl-qty" type="number" min="0" step="any" value="1" aria-label="Line quantity"></td><td><input class="bl-price" type="number" min="0" step="any" aria-label="Line unit price"></td><td><input class="bl-rate" type="number" min="0" step="any" placeholder="GST %" aria-label="Line GST rate"></td></tr>`;
    box.innerHTML = UI.card({
      title: "Bill without a purchase order",
      sub: "Only an approved category may be billed this way. The bill copy is required.",
      body: `<form id="billInvoiceForm">
        <div class="form-grid">
          <label>${this.supplierWord()}<select id="blSupplier">${vendors.map(([code, name]) => `<option value="${this.esc(code)}">${this.esc(name)}</option>`).join("")}</select></label>
          <label>Supplier's bill number<input id="blNo" required></label>
          <label>Bill date<input id="blDate" type="date" required value="${this.today()}"></label>
          <label>Category<select id="blCategory"></select></label>
          <label>${UI.label("cost_centre", "Cost centre")}<input id="blCC"></label>
          <label>GL account<input id="blGL"></label>
        </div>
        <p id="blLimit" class="help"></p>
        <div class="table-wrap u-mt-3"><table class="data-table"><thead><tr><th>Description</th><th>Quantity</th><th>Unit price</th><th>GST %</th></tr></thead><tbody>${line()}</tbody></table></div>
        <button type="button" class="btn btn-sm u-mt-2" id="blAdd">Add a line</button>
        <div class="form-grid u-mt-3">
          <label>Bill copy (required)<input id="blCopy" type="file" accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp" required></label>
          <label>Supporting document (when the category asks for one)<input id="blSupport" type="file"></label>
        </div>
        <div class="form-actions u-mt-3"><button type="submit" class="btn btn-primary" id="blSave">Enter the bill</button></div>
        <div id="blNote" class="field-error text-sm" role="status"></div>
        <div id="blDup" class="form-grid u-mt-2" hidden><label>Why is it not a duplicate?<input id="blDupReason"></label><button type="button" class="btn" id="blDupOk">Enter with this reason</button></div>
      </form>`,
    });
    document.getElementById("blAdd").addEventListener("click", () => document.querySelector("#billInvoiceForm tbody").insertAdjacentHTML("beforeend", line()));
    const paintOptions = async () => {
      const supplier = document.getElementById("blSupplier").value;
      let options = [];
      try { options = await API.getJSON(`/api/invoices/non-po/options?supplier=${encodeURIComponent(supplier)}`); } catch { options = []; }
      const category = document.getElementById("blCategory");
      category.innerHTML = options.length
        ? options.map((option) => `<option value="${this.esc(option.category)}" data-max="${this.esc(option.max_value)}" data-gl="${this.esc(option.gl_code || "")}" data-cc="${this.esc(option.cost_centre_code || "")}" data-doc="${this.esc(option.supporting_doc || "")}">${this.esc(option.name)}</option>`).join("")
        : `<option value="">No category may be billed without an order</option>`;
      const paint = () => {
        const selected = category.options[category.selectedIndex];
        document.getElementById("blGL").value = selected ? selected.dataset.gl || "" : "";
        if (selected && selected.dataset.cc && !document.getElementById("blCC").value) document.getElementById("blCC").value = selected.dataset.cc;
        document.getElementById("blLimit").textContent = selected && selected.dataset.max
          ? `Up to ${formatMoney(selected.dataset.max)}${selected.dataset.doc ? ` · supporting document: ${selected.dataset.doc}` : ""}.`
          : "";
      };
      category.onchange = paint;
      paint();
    };
    document.getElementById("blSupplier").addEventListener("change", paintOptions);
    await paintOptions();
    const save = async (reason) => {
      const note = document.getElementById("blNote");
      const button = document.getElementById("blSave");
      note.textContent = "";
      const copy = document.getElementById("blCopy").files[0];
      const support = document.getElementById("blSupport").files[0];
      if (!copy) { note.textContent = "Attach the bill copy."; return; }
      const lines = [...document.querySelectorAll("#billInvoiceForm tbody tr")].map((tr) => ({
        description: tr.querySelector(".bl-desc").value,
        qty: tr.querySelector(".bl-qty").value,
        unit_price: tr.querySelector(".bl-price").value,
        gst_rate: tr.querySelector(".bl-rate").value,
      })).filter((entry) => entry.description && Number(entry.qty) > 0 && entry.unit_price !== "" && entry.gst_rate !== "");
      if (!lines.length) { note.textContent = "Enter at least one line with a description, quantity, price and GST rate."; return; }
      button.disabled = true;
      button.textContent = "Entering…";
      try {
        const documents = [{ id: await this.uploadEvidence(copy), kind: "copy" }];
        if (support) documents.push({ id: await this.uploadEvidence(support), kind: "supporting" });
        const res = await API.postJSON("/api/invoices", {
          supplier_code: document.getElementById("blSupplier").value,
          kind: "non_po",
          category_code: document.getElementById("blCategory").value,
          cost_centre_code: document.getElementById("blCC").value,
          gl_code: document.getElementById("blGL").value || null,
          number: document.getElementById("blNo").value,
          date: document.getElementById("blDate").value,
          documents,
          not_duplicate_reason: reason || null,
          lines,
        });
        if (res.ok) { window.location.hash = `#/invoices/${encodeURIComponent(res.data.invoice)}`; return; }
        note.textContent = res.data.detail || "The bill was not entered.";
        if ((res.data.detail || "").includes("may be the same bill")) document.getElementById("blDup").hidden = false;
      } catch (error) { note.textContent = error.message || "The bill could not be entered."; }
      finally { button.disabled = false; button.textContent = "Enter the bill"; }
    };
    document.getElementById("billInvoiceForm").addEventListener("submit", (event) => { event.preventDefault(); save(null); });
    document.getElementById("blDupOk").addEventListener("click", () => {
      const reason = document.getElementById("blDupReason").value.trim();
      if (!reason) { document.getElementById("blNote").textContent = "Give a reason before entering a possible duplicate."; return; }
      save(reason);
    });
    UI.enhanceTables(box);
  },

  /** Who approved: a name, never the stored user id. The API names an approver only on a pending step or a bill without an order. */
  approverName(i) {
    if (i.approved_by_name) return i.approved_by_name;
    const done = [...(i.steps || [])].reverse().find((step) => step.status === "approved" && step.name);
    return done ? done.name : "a colleague";
  },

  invoiceStages(i) {
    const status = String(i.status || "");
    const stopped = ["cancelled", "rejected"].includes(status);
    const paid = status === "paid";
    const approved = ["approved", "part_paid", "paid"].includes(status);
    const nonPo = i.kind === "non_po";
    const stages = [{ name: "Received", state: "done", meta: formatDate(i.received_on || i.date) }];
    const approver = this.approverName(i);
    if (nonPo) {
      const authorised = Boolean(i.authorised_on) || ["awaiting_approval", "approved", "part_paid", "paid"].includes(status);
      stages.push({ name: "Authorisation", state: stopped ? "blocked" : authorised ? "done" : status === "awaiting_authorisation" ? "current" : "waiting", meta: i.authorised_by_name || i.authoriser_name || (status === "awaiting_authorisation" ? i.authoriser : "") });
    } else {
      stages.push({ name: "Order and receipt match", state: stopped ? "blocked" : status === "blocked" ? "blocked" : status === "received" ? "current" : "done", meta: status === "blocked" ? "Payment block" : i.tolerance_version ? `Tolerance version ${i.tolerance_version}` : "" });
    }
    stages.push({ name: "Approval", state: stopped ? "blocked" : approved ? "done" : status === "awaiting_approval" ? "current" : "waiting", meta: approved ? approver : (status === "awaiting_approval" ? "Waiting for an approver" : "") });
    stages.push({ name: "Payment", state: paid ? "done" : approved ? "current" : "todo", meta: paid ? "Settled" : approved ? formatDate(i.due_date) : "" });
    const note = stopped ? `This invoice is ${this.esc(status)}.`
      : paid ? "Paid in full; nothing is left to do."
      : status === "part_paid" ? "Part paid; the rest goes in a later payment run."
      : status === "blocked" ? (i.pending_release ? "A release request waits for its approver; the invoice stays held until they decide." : "Accounts payable fixes the difference, asks for a release, or waits for the missing receipt or confirmation.")
      : status === "awaiting_authorisation" ? `${this.esc(i.authoriser_name || i.authoriser || "The cost centre authoriser")} confirms the supply.`
      : status === "awaiting_approval" ? "An approver decides the invoice."
      : approved ? "Finance includes it in a payment run when it is due."
      : status === "matched" ? "Matched to the order and the accepted supply."
      : "The invoice is being matched to the order and the accepted supply.";
    return UI.stageStrip({ stages, note });
  },

  /**
   * One invoice, four tabs. The one action bar sits above them, where it applies to the whole invoice; the first
   * view is the Match: why it is held, the per-line match and what to do. Tax and TDS, the supplier's documents
   * and the history are one click away, and every panel stays in the page so the wiring does not change.
   */
  async renderDetail(container, id) {
    const back = UI.backLink("#/invoices", this.pluralLabel("invoice", "Invoices"));
    container.innerHTML = `<div class="page-header">${back}<h1>${this.docNo(id)}</h1></div>${UI.loadingState(4, "Loading invoice")}`;
    let i;
    try {
      i = await API.getJSON(`/api/invoices/${encodeURIComponent(id)}`);
    } catch (error) {
      if (document.body.contains(container)) container.innerHTML = `<div class="page-header">${back}<h1>${this.docNo(id)}</h1></div>${error && error.status === 403
        ? UI.noAccess({ what: "this invoice", error })
        : UI.errorState({ title: "This invoice could not load", text: "It may not exist, or try again in a moment.", action: `<a class="btn" href="#/invoices">Back to invoices</a>` })}`;
      return;
    }
    if (!document.body.contains(container)) return;
    this.drawDetail(container, i);
  },

  /**
   * The person the server names as the next decider. `release.approver_name` is the named price-release approver;
   * `release.waiting_for` is used when an API gives it. A pending approval step names its approver (or delegate),
   * and a non-PO bill names its authoriser. Nothing here invents a role.
   */
  deciderOf(i) {
    const release = i.release || {};
    const step = (i.steps || []).find((row) => row.status === "pending");
    const name = release.approver_name
      || (typeof release.waiting_for === "string" ? release.waiting_for : "")
      || (step && (step.delegate || step.name))
      || (i.status === "awaiting_authorisation" ? (i.authoriser_name || i.authoriser) : "");
    return name ? String(name) : "";
  },

  /** The read-only sentence: who decides, in the server's own facts, never a list of roles. */
  readOnlyNote(i) {
    const name = this.deciderOf(i);
    if (name) return `${this.esc(name)} decides what happens next on this invoice; your role can read it.`;
    const why = (i.release || {}).why_not;
    return why
      ? `${this.esc(why)}; your role can read this invoice.`
      : "No person is named as the next decider; your role can read this invoice.";
  },

  /** The action bar: one primary action for the person, a reason field only when an action needs it. */
  detailActions(i) {
    const noteApprove = ["credit_note", "debit_note"].includes(i.type) && i.status === "received" && Auth.can("invoice.approve");
    const actions = [];
    let primary = false;
    const cls = () => { if (primary) return "btn"; primary = true; return "btn btn-primary"; };
    if (i.can_authorise) actions.push(`<button type="button" class="${cls()}" id="invAuthorise"><i class="ti ti-check" aria-hidden="true"></i>Authorise</button>`);
    if (i.can_approve || noteApprove) actions.push(`<button type="button" class="${cls()}" id="invApprove"><i class="ti ti-check" aria-hidden="true"></i>${i.type === "invoice" ? "Approve" : "Approve note"}</button>`);
    if (i.can_authorise || i.can_approve) actions.push(`<button type="button" class="btn btn-danger" id="invReject"><i class="ti ti-x" aria-hidden="true"></i>Reject</button>`);
    if (i.can_act) {
      if (i.release && i.release.allowed) actions.push(`<button type="button" class="${cls()}" id="invRelease"><i class="ti ti-lock-open" aria-hidden="true"></i>${i.release.kind === "price" ? "Accept the price and request payment" : "Ask to pay it anyway"}</button>`);
      actions.push(`<button type="button" class="btn" id="invExplain"><i class="ti ti-search" aria-hidden="true"></i>Explain why and what to do</button>`);
      actions.push(`<button type="button" class="btn" id="invRematch"><i class="ti ti-refresh" aria-hidden="true"></i>Match again</button>`);
      actions.push(`<button type="button" class="btn btn-danger" id="invCancel"><i class="ti ti-x" aria-hidden="true"></i>Cancel</button>`);
    }
    const notes = this.canBook() && i.type === "invoice" && i.kind !== "non_po" && !["cancelled", "paid"].includes(i.status);
    if (notes) {
      actions.push(`<button type="button" class="btn" id="invCredit">Credit note</button>`);
      actions.push(`<button type="button" class="btn" id="invDebit">Debit note</button>`);
    }
    if (!actions.length) {
      return UI.decisionBar({ label: "Invoice actions", note: this.readOnlyNote(i), fields: this.noteForms(i, true) });
    }
    const decides = Boolean(i.can_authorise || i.can_approve || noteApprove || i.can_act);
    const fields = `${decides ? `<label class="field">Decision note or reason<textarea id="invReason" rows="2" placeholder="Needed to reject, cancel or request a release"></textarea></label>` : ""}
        ${i.kind === "non_po" && (i.can_authorise || i.can_approve) ? `<label class="field">Over-budget reason (when asked)<input id="invBudgetReason"></label>` : ""}
        ${i.release && i.release.allowed ? `<div id="invWhyConfirm" hidden>${UI.callout("info", "", `<p>Asking for a release is a proposal: ${this.esc(i.release.approver_name || "another authorised person")} decides it${i.release.kind === "price" && Number(i.release.variance) ? ` (a variance of ${formatMoney(i.release.variance)})` : ""}, and the invoice stays held until they do. The reason field above goes with it.</p>
            <div class="btn-row"><button type="button" class="btn btn-primary btn-sm" id="invWhyOk">Send the release for approval</button><button type="button" class="btn btn-sm" id="invWhyNo">Cancel</button></div>`)}</div>` : ""}
        ${this.noteForms(i, !notes)}`;
    const note = noteApprove ? "A second person approves a note. The person who entered it cannot approve it."
      : i.can_act ? "A release is only a proposal; another authorised person decides it."
      : decides ? "Only the actions your role may take are shown."
      : "Raise a credit or debit note against this invoice; a second person approves it.";
    return UI.decisionBar({ label: "Invoice actions", note, actions: actions.join(""), fields });
  },

  /**
   * The credit and debit note forms, opened inside the action bar. A reader gets the same heading and line table,
   * with the figures as text and the person who decides in place of the controls.
   */
  noteForms(i, readOnly = false) {
    // A reader has nothing to enter, and the page does not show an empty card: the forms exist only for a person who may add a note.
    if (readOnly) return "";
    const named = readOnly ? this.deciderOf(i) : "";
    const help = readOnly ? `<p class="help">The lines are read-only. ${named
      ? `${this.esc(named)} decides whether a credit or debit note may be entered.`
      : "No person is named as the next decider for a note."}</p>` : "";
    const creditFields = readOnly ? "" : `<div class="form-grid">
          <label>Supplier's credit note number<input id="cnNumber" required></label>
          <label>Credit note date<input id="cnDate" type="date" required value="${this.today()}"></label>
        </div>`;
    const creditSave = readOnly ? "" : `<div class="form-actions"><button type="submit" class="btn btn-primary btn-sm" id="cnSave">Enter credit note</button></div>`;
    const debitFields = readOnly ? "" : `<div class="form-grid">
          <label>Taxable value<input id="dnTaxable" type="number" min="0" step="any" required></label>
          <label>GST %<input id="dnGst" type="number" min="0" step="any" required></label>
          <label>Source reference<input id="dnSource" value="invoice:${this.esc(i.id)}"></label>
        </div>`;
    const debitReason = readOnly ? "" : `<label class="field">Reason<textarea id="dnReason" rows="2" required></textarea></label>`;
    const debitSave = readOnly ? "" : `<div class="form-actions"><button type="submit" class="btn btn-primary btn-sm" id="dnSave">Raise debit note</button></div>`;
    const lines = i.lines.map((line) => {
      const figures = readOnly
        ? `<td>${this.esc(line.qty)}</td><td>${this.esc(line.unit_price)}</td>`
        : `<td><input class="cn-qty u-w-input-sm" type="number" min="0" step="any" value="${this.esc(line.qty)}" aria-label="Credit quantity for ${this.esc(line.name)}"></td><td><input class="cn-price u-w-input-md" type="number" min="0" step="any" value="${this.esc(line.unit_price)}" aria-label="Credit price for ${this.esc(line.name)}"></td>`;
      return `<tr data-po="${this.esc(line.po_no)}" data-line="${this.esc(line.po_line_no)}" data-rate="${this.esc(line.gst_rate)}"><td class="u-nowrap">${this.docNo(line.po_no)} / ${this.esc(line.po_line_no)}</td><td>${this.esc(line.name)}</td>${figures}<td>${this.rate(line.gst_rate)}</td></tr>`;
    }).join("");
    return `<div id="invNoteForms"${readOnly ? "" : " hidden"}>
      <h2 class="card-title">Credit and debit notes</h2>
      ${help}
      <form id="creditNoteForm" class="u-stack"${readOnly ? "" : " hidden"}>
        ${creditFields}
        <div class="table-wrap"><table class="data-table"><thead><tr><th>Order line</th><th>Item</th><th>Quantity</th><th>Unit price</th><th>GST</th></tr></thead><tbody>
          ${lines}
        </tbody></table></div>
        ${creditSave}
      </form>
      <form id="debitNoteForm" class="u-stack" hidden>
        ${debitFields}
        ${debitReason}
        ${debitSave}
      </form>
    </div>`;
  },

  drawDetail(container, i) {
    const id = i.id;
    const tabs = [
      { key: "match", label: "Match", html: this.matchTab(i) },
      { key: "tax", label: "Tax and TDS", html: this.taxTab(i) },
      { key: "document", label: "Document", html: this.documentTab(i) },
      { key: "history", label: "History", html: this.historyTab() },
    ];
    container.innerHTML = `
      <div class="page-header">${UI.backLink("#/invoices", this.pluralLabel("invoice", "Invoices"))}
        <h1>${this.docNo(i.id)} · ${this.esc(i.supplier)}</h1>
        <p>${this.status(i.status)} · ${formatMoney(i.total)} · supplier's number ${this.docNo(i.number)} · ${formatDate(i.date)}${i.type !== "invoice" ? ` · ${this.esc(this.TYPE[i.type] || i.type)}${i.ref_invoice_no ? ` for ${this.docNo(i.ref_invoice_no)}` : ""}` : ""}${i.kind === "non_po" ? ` · without an order${i.category_name ? ` (${this.esc(i.category_name)})` : ""}` : ""}</p>
      </div>
      ${this.invoiceStages(i)}
      ${this.detailActions(i)}
      <div id="invNote" class="field-error text-sm" role="status"></div>
      ${UI.tabs("invTabs", tabs, "match")}`;
    this.wireDetail(container, i);
    this.loadInvoiceTds(id);
    this.loadInvoiceTrace(container, id);
    this.loadInvoiceAudit(container, id);
    if (i.status === "blocked") this.loadNextStep(container, id);
    UI.enhanceTables(container);
  },

  wireDetail(container, i) {
    const id = i.id;
    const note = document.getElementById("invNote");
    const reasonText = () => ((document.getElementById("invReason") || {}).value || "").trim();
    const budgetText = () => (document.getElementById("invBudgetReason") || {}).value || "";
    const fail = (text) => { note.textContent = text; };
    const post = (button, verb, body) => this.busy(button, async () => {
      note.textContent = "";
      try {
        const res = await API.postJSON(`/api/invoices/${encodeURIComponent(id)}/${verb}`, body || {});
        if (res.ok) { UI.toast("Invoice updated.", "success"); this.renderDetail(container, id); return; }
        fail(res.data.detail || "That did not work.");
      } catch { fail("That did not reach the server. Check your connection and try again."); }
    });
    const on = (elementId, handler) => { const element = document.getElementById(elementId); if (element) element.addEventListener("click", () => handler(element)); };
    const needReason = (words) => {
      if (reasonText()) return true;
      fail(words);
      const field = document.getElementById("invReason");
      if (field) field.focus();
      return false;
    };
    const total = formatMoney(i.total);
    on("invExplain", (button) => this.busy(button, async () => {
      note.textContent = "Looking into it…";
      try {
        const res = await API.postJSON(`/api/invoices/${encodeURIComponent(id)}/explain`, {});
        note.textContent = res.ok ? "" : (res.data.detail || "That did not work.");
        if (res.ok) this.showInvoiceAdvice(res.data, id);
      } catch { fail("The explanation did not arrive. Try again."); }
    }));
    on("invRematch", (button) => post(button, "rematch"));
    on("invRelease", () => {
      const strip = document.getElementById("invWhyConfirm");
      if (strip) strip.hidden = false;
      const reason = document.getElementById("invReason");
      if (reason) reason.focus();
    });
    on("invWhyNo", () => { const strip = document.getElementById("invWhyConfirm"); if (strip) strip.hidden = true; });
    on("invWhyOk", (button) => post(button, "release", { reason: reasonText() }));
    on("invCancel", (button) => {
      if (!needReason("A reason is needed to cancel the invoice.")) return;
      if (this.armed(button, `Cancel ${id} (${total})? Click again`)) post(button, "cancel", { reason: reasonText() });
    });
    on("invAuthorise", (button) => {
      if (this.armed(button, `Authorise ${total}? Click again`)) post(button, "authorise", { note: reasonText(), over_budget_reason: budgetText() });
    });
    on("invApprove", (button) => {
      if (this.armed(button, `Approve ${total} for payment? Click again`)) post(button, "approve", { note: reasonText(), over_budget_reason: budgetText() });
    });
    on("invReject", (button) => {
      if (!needReason("A reason is needed to reject the invoice.")) return;
      if (this.armed(button, `Reject ${id} (${total})? Click again`)) post(button, "reject", { reason: reasonText() });
    });
    const showForm = (formId) => {
      const host = document.getElementById("invNoteForms");
      if (!host) return;
      host.hidden = false;
      host.querySelectorAll("form").forEach((form) => { form.hidden = form.id !== formId; });
      const first = host.querySelector(`#${formId} input, #${formId} textarea`);
      if (first) first.focus();
    };
    on("invCredit", () => showForm("creditNoteForm"));
    on("invDebit", () => showForm("debitNoteForm"));
    const enter = (button, path, body, done) => this.busy(button, async () => {
      note.textContent = "";
      try {
        const res = await API.postJSON(path, body);
        if (res.ok) { UI.toast(done, "success"); window.location.hash = `#/invoices/${encodeURIComponent(res.data.invoice)}`; return; }
        fail(res.data.detail || "The note was not entered.");
      } catch { fail("The note did not reach the server. Check your connection and try again."); }
    });
    const creditForm = document.getElementById("creditNoteForm");
    if (creditForm) creditForm.addEventListener("submit", (event) => {
      event.preventDefault();
      const lines = [...creditForm.querySelectorAll("tbody tr")].map((tr) => ({
        po_no: tr.dataset.po,
        po_line_no: Number(tr.dataset.line),
        qty: tr.querySelector(".cn-qty").value,
        unit_price: tr.querySelector(".cn-price").value,
        gst_rate: tr.dataset.rate,
      })).filter((line) => line.qty !== "" && Number(line.qty) > 0);
      if (!lines.length) { fail("Enter the quantity on at least one credit note line."); return; }
      enter(document.getElementById("cnSave"), "/api/invoices", {
        supplier_code: i.supplier_code, type: "credit_note", number: document.getElementById("cnNumber").value,
        date: document.getElementById("cnDate").value, ref_invoice_no: i.id, lines,
      }, "Credit note entered. A second person must approve it.");
    });
    const debitForm = document.getElementById("debitNoteForm");
    if (debitForm) debitForm.addEventListener("submit", (event) => {
      event.preventDefault();
      enter(document.getElementById("dnSave"), "/api/debit-notes", {
        supplier: i.supplier_code, taxable: document.getElementById("dnTaxable").value,
        gst_pct: document.getElementById("dnGst").value, reason: document.getElementById("dnReason").value,
        source_ref: document.getElementById("dnSource").value, ref_invoice_no: i.id,
      }, "Debit note raised. A second person must approve it.");
    });
  },

  /**
   * A held invoice's next step in the server's words (the register's `next_action`), then the diagnosis when the
   * person may read it. The invoice page itself does not carry the sentence, so it is read from the register.
   */
  async loadNextStep(container, id) {
    let nextAction = "";
    try {
      const held = await API.getJSON("/api/invoices?status=blocked");
      const row = held.find((entry) => entry.id === id);
      nextAction = (row && row.next_action) || "";
    } catch { /* the banner keeps the reason; the next step is left out rather than guessed */ }
    if (!document.body.contains(container)) return;
    const next = document.getElementById("invHeldNext");
    if (next && nextAction) { next.innerHTML = `<strong>Next:</strong> ${this.esc(nextAction)}.`; next.hidden = false; }
    if (!Auth.can("invoice.match", "invoice.approve")) {
      const advice = document.getElementById("invAdvice");
      if (advice) advice.innerHTML = `<p class="help">Only AP or an invoice approver reads the diagnosis.</p>`;
      return;
    }
    try {
      const result = await API.getJSON(`/api/invoices/${encodeURIComponent(id)}/diagnosis`);
      if (document.body.contains(container) && result.diagnosis) this.showInvoiceAdvice(result.diagnosis, id);
    } catch { /* the advice is extra; the held banner already says why */ }
  },

  // ------------------------------------------------------------------ the four tabs of the invoice page

  /** The match: why it is held, the callouts, what to do and the facts beside them; the per-line match below. */
  matchTab(i) {
    const problems = (i.match || []).filter((match) => match.result === "blocked" || match.reason || (match.reasons || []).length);
    const blocked = i.status === "blocked";
    const current = (i.steps || []).find((step) => step.status === "pending");
    // The match leads in the main column; the details sit beside it, so no column stands empty.
    return `<div class="doc-layout"><div class="doc-main">
      ${blocked ? this.heldBanner(i, problems) : ""}
      ${!blocked && i.reason ? UI.callout("info", i.status === "cancelled" && i.duplicate_of ? "Copy of another invoice" : "Invoice note", `<p>${i.status === "cancelled" && i.duplicate_of ? `This is a copy of ${this.docNo(i.duplicate_of)}. ` : ""}${this.esc(i.reason)}</p>`) : ""}
      ${i.suspect_of && i.suspect_of !== i.duplicate_of ? UI.callout("warning", "Possible duplicate", `<p>This may be the same bill as ${this.docNo(i.suspect_of)}. Check it before entering or paying it.</p>`) : ""}
      ${i.not_duplicate_reason ? UI.callout("info", "Why it was not treated as a duplicate", `<p>${this.esc(i.not_duplicate_reason)}</p>`) : ""}
      ${i.pending_release ? UI.callout("info", "Waiting for approval", `<p>${this.esc(i.pending_release.summary)}. An approver decides it in Approvals.</p>`) : ""}
      ${i.status === "awaiting_authorisation" ? UI.callout("info", "Waiting for the cost centre authoriser", `<p>${this.esc(i.authoriser_name || i.authoriser || "The authoriser")} confirms the supply was received and belongs to ${this.esc(i.cost_centre_name || i.cost_centre)}.</p>`) : ""}
      ${i.status === "awaiting_approval" ? UI.callout("info", "Waiting for approval", `<p>${current ? `Waiting for ${this.esc(current.name)}${current.designation ? ` (${this.esc(current.designation)})` : ""}.` : "An approver decides this invoice."}</p>`) : ""}
      <div id="invAdvice"></div>
      ${problems.filter((match) => match.line_no === null && match.detail).map((match) => UI.callout("warning", "Match exception", `<p>${this.esc(match.detail)}</p>`)).join("")}
      ${blocked && i.release && !i.release.allowed && i.release.why_not ? UI.callout("info", "Not released by a person", `<p>${this.esc(i.release.why_not)}</p>`) : ""}
      ${i.lines.length ? this.matchCard(i) : UI.card({
        title: i.kind === "non_po" ? "Bill totals" : "Note totals",
        sub: i.kind === "non_po" ? "The bill's own lines are on the bill copy in the Document tab." : "This note has no order lines; its taxable value and tax are below.",
        body: this.docTotals([["Taxable", i.taxable], ["CGST", i.cgst], ["SGST", i.sgst], ["IGST", i.igst], ["Total", i.total]]),
      })}
    </div>
    <div class="doc-side">
      ${UI.card({ title: "Invoice details", body: UI.facts([
        ["Supplier's number", this.docNo(i.number)], ["Invoice date", formatDate(i.date)], ["Due", i.due_date ? formatDate(i.due_date) : ""],
        [this.supplierWord() + " GSTIN", this.esc(i.supplier_gstin || "none")], ["Our GSTIN", this.esc(i.buyer_gstin || "none")],
        ["IRN", i.irn ? `<span class="mono" title="${this.esc(i.irn)}">${this.esc(i.irn.slice(0, 16))}…</span>` : ""],
        ["E-way bill", this.esc(i.eway_bill_no || "not entered")], ["Received", formatDate(i.received_on)],
        ...(i.kind === "non_po" ? [["Category", this.esc(i.category_name || i.category || "")], [UI.label("cost_centre", "Cost centre"), this.esc(i.cost_centre_name || i.cost_centre || "")], ["GL account", this.esc(i.gl_code || "")], ["Authoriser", this.esc(i.authoriser_name || i.authoriser || "")], ["Approved by", ["approved", "part_paid", "paid"].includes(i.status) ? this.esc(this.approverName(i)) : ""]] : []),
      ]) })}
      ${i.steps && i.steps.length ? UI.card({ title: "Approval steps", body: UI.approvalSteps(i.steps, { pending: "Waiting", approved: "Approved", rejected: "Rejected", returned: "Returned" }) }) : ""}
      ${i.budget && i.budget.length ? UI.card({ title: "Budget", body: `<ul class="u-plain-list u-text-sm">${i.budget.map((entry) => `<li>${this.esc(entry.gl_code)} · ${this.esc(entry.holder)}: ${this.esc(entry.status)}${entry.used_pct ? ` (${this.esc(entry.used_pct)}% used)` : ""}${Number(entry.over_by) ? `, over by ${formatMoney(entry.over_by)}` : ""}</li>`).join("")}</ul>` }) : ""}
    </div></div>`;
  },

  /** The held banner: the server's reason, who decides a release, and the next step in the server's words. */
  heldBanner(i, problems) {
    const codes = [...new Set(problems.flatMap((match) => match.reasons && match.reasons.length ? match.reasons : (match.reason ? [match.reason] : [])))];
    const labels = codes.map((code) => this.REASON[code] || code).join(", ");
    const reason = i.reason || labels;
    let owner = "";
    if (i.pending_release) owner = "A release request waits for its approver (below).";
    else if (i.release && i.release.allowed) owner = `${i.release.approver_name || "Another authorised person"}${i.release.role ? ` (${i.release.role})` : ""} decides whether to release it${i.release.kind === "price" && Number(i.release.variance) ? `; the variance is ${formatMoney(i.release.variance)}` : ""}.`;
    return UI.callout("danger", "Why it is blocked", `
      <p>Payment is held: ${this.esc(reason)}.</p>
      ${labels && i.reason && !i.reason.startsWith(labels) ? `<p class="text-xs cell-muted">${this.esc(labels)}</p>` : ""}
      ${owner ? `<p>${this.esc(owner)}</p>` : ""}
      <p id="invHeldNext" hidden></p>`);
  },

  /** The per-line match table, its charges, the totals, and the tolerance the judgement used. */
  matchCard(i) {
    return UI.card({
      title: "Invoice lines and match",
      sub: i.kind === "non_po" ? "A bill without an order is checked against its category rule and authorisation." : "Goods are matched to the order and accepted receipt; services are matched to the order and requester confirmation.",
      body: `<div class="table-wrap"><table class="data-table"><thead><tr><th data-label="purchase_order">Order line</th><th data-label="item">Item</th><th>Quantity</th><th>Price</th><th>Taxable</th><th>GST</th><th>Match</th></tr></thead><tbody>
        ${i.lines.map((line) => this.matchLine(i, line)).join("")}</tbody></table></div>
        ${i.charges && i.charges.length ? `<div class="table-wrap u-mt-3"><table class="data-table"><thead><tr><th>Charge</th><th>Amount</th><th>GST</th></tr></thead><tbody>${i.charges.map((charge) => `<tr><td>${this.esc(charge.type.replace(/_/g, " "))}</td><td>${formatMoney(charge.amount)}</td><td>${this.rate(charge.gst_rate)}</td></tr>`).join("")}</tbody></table></div>` : ""}
        <div class="table-foot">${this.docTotals([["Taxable", i.taxable], ["CGST", i.cgst], ["SGST", i.sgst], ["IGST", i.igst], ["Round off", i.round_off], ["Total", i.total]])}</div>
        ${i.tolerance_version ? `<p class="help">Judged under tolerance version ${this.esc(i.tolerance_version)}${i.match_rules != null ? ` and match rules ${this.esc(i.match_rules)}` : ""}.</p>` : ""}`,
    });
  },

  /** One line of the match table: the invoice's figures, the GST check, and the match result with its reasons. */
  matchLine(i, line) {
    const match = (i.match || []).find((row) => row.line_no === line.line_no) || {};
    const gst = match.gst;
    const reasons = match.reasons && match.reasons.length ? match.reasons : (match.reason ? [match.reason] : []);
    const rule = match.tolerance ? `Tolerance version ${match.tolerance.version}, from ${formatDate(match.tolerance.effective_from)}` : "Invoice match rules";
    const whyRows = [
      ["Price difference", Number(match.price_var) ? formatMoney(match.price_var) : "—"],
      ["Quantity difference", match.qty_var && Number(match.qty_var) ? formatQty(match.qty_var) : "—"],
      ["Variance value", Number(match.variance_value) ? formatMoney(match.variance_value) : "—"],
    ];
    const gstCell = `<div class="u-nowrap">${this.rate(line.gst_rate)}${gst && formatQty(gst.order_rate) !== formatQty(line.gst_rate) ? ` · order ${this.rate(gst.order_rate)}` : ""}</div>
      ${gst ? UI.why({ title: "GST check", rule, rows: [["Order rate", this.rate(gst.order_rate)], ["Invoice rate", this.rate(gst.invoice_rate)], ["Expected CGST", formatMoney(gst.expected.cgst)], ["Charged CGST", formatMoney(gst.charged.cgst)], ["Expected SGST", formatMoney(gst.expected.sgst)], ["Charged SGST", formatMoney(gst.charged.sgst)], ["Expected IGST", formatMoney(gst.expected.igst)], ["Charged IGST", formatMoney(gst.charged.igst)]] }) : ""}`;
    return `<tr><td class="u-nowrap">${i.kind === "non_po" ? "Without an order" : `<a href="#/purchase-orders/${encodeURIComponent(line.po_no)}">${this.docNo(line.po_no)}</a> / ${this.esc(line.po_line_no)}`}</td>
      <td>${this.esc(line.name)}${line.hsn_sac ? `<div class="cell-muted text-xs">HSN/SAC ${this.esc(line.hsn_sac)}</div>` : ""}</td>
      <td class="u-nowrap">${this.esc(formatQty(line.qty))} <span class="cell-muted">${this.esc(line.uom)}</span></td><td class="u-nowrap">${formatMoney(line.unit_price)}</td><td class="u-nowrap">${formatMoney(line.taxable)}</td><td>${gstCell}</td>
      <td>${match.result ? `${UI.pill(String(match.result).replace(/_/g, " "), match.result === "blocked" ? "blocked" : "done")}${reasons.map((reason) => `<div class="cell-muted text-xs">${this.esc(this.REASON[reason] || reason)}</div>`).join("")}${match.detail ? `<div class="text-xs">${this.esc(match.detail)}</div>` : ""}${match.resolution ? `<div class="cell-muted text-xs">${this.esc(match.resolution)}</div>` : ""}${Number(match.variance_value) ? UI.why({ title: "How this line was judged", rule, rows: whyRows, note: match.detail || "" }) : ""}` : ""}</td></tr>`;
  },

  /** Tax: the GST the invoice charged against what the order's rates expect, and the tax at source to confirm. */
  taxTab(i) {
    const gstLines = (i.match || []).filter((match) => match.gst && match.line_no !== null);
    // a charged figure that differs from the expected one: the server's own two figures compared, nothing worked out
    const charged = (expected, value) => Number(expected) === Number(value) ? formatMoney(value) : `<span class="u-danger u-strong">${formatMoney(value)}</span>`;
    return `<div class="u-stack">
      ${UI.card({
        title: "Tax on this invoice",
        sub: "The rates and amounts as the supplier charged them, against what the order's rates expect. The platform works every figure out; none is edited here.",
        body: `${this.docTotals([["Taxable", i.taxable], ["CGST", i.cgst], ["SGST", i.sgst], ["IGST", i.igst], ["Round off", i.round_off], ["Total", i.total]])}
          ${gstLines.length ? `<div class="table-wrap u-mt-3"><table class="data-table"><thead><tr><th>Line</th><th class="num">Invoice rate</th><th class="num">Order rate</th><th class="num">Expected CGST</th><th class="num">Charged CGST</th><th class="num">Expected SGST</th><th class="num">Charged SGST</th><th class="num">Expected IGST</th><th class="num">Charged IGST</th></tr></thead><tbody>
            ${gstLines.map((match) => {
              const line = (i.lines || []).find((ln) => ln.line_no === match.line_no) || {};
              const gst = match.gst;
              return `<tr><td>${this.esc(line.name || `Line ${match.line_no}`)}</td><td class="num">${this.rate(gst.invoice_rate)}</td><td class="num">${this.rate(gst.order_rate)}</td>
                <td class="num">${formatMoney(gst.expected.cgst)}</td><td class="num">${charged(gst.expected.cgst, gst.charged.cgst)}</td>
                <td class="num">${formatMoney(gst.expected.sgst)}</td><td class="num">${charged(gst.expected.sgst, gst.charged.sgst)}</td>
                <td class="num">${formatMoney(gst.expected.igst)}</td><td class="num">${charged(gst.expected.igst, gst.charged.igst)}</td></tr>`;
            }).join("")}</tbody></table></div>
            <p class="help">A charged figure in red differs from what the order's rates expect. The rule behind each line's check is under Why? in the match table.</p>`
          : `<p class="help">No line-by-line GST check was recorded for this invoice${i.kind === "non_po" ? "; a bill without an order carries the GST its lines state" : ""}.</p>`}
          ${i.tolerance_version ? `<p class="help">Judged under tolerance version ${this.esc(i.tolerance_version)}${i.match_rules != null ? ` and match rules ${this.esc(i.match_rules)}` : ""}.</p>` : ""}`,
      })}
      <div id="invTds"></div>
    </div>`;
  },

  /** The supplier's documents: the evidence on this invoice, shown beside the list when the API gives the file. */
  documentTab(i) {
    const documents = i.documents || [];
    const inline = (documents[0] || {}).document_url || i.document_url || "";
    return documents.length ? UI.card({
      title: "The supplier's documents",
      sub: "The bill copy and anything supporting it, filed with the invoice.",
      body: `<div class="doc-layout">
        <div><ul class="u-plain-list u-text-sm">${documents.map((doc) => `<li><i class="ti ti-paperclip" aria-hidden="true"></i> <a href="/api/files/${encodeURIComponent(doc.document_id)}" target="_blank" rel="noopener">${this.esc(doc.filename)}</a> <span class="cell-muted text-xs">${this.esc(doc.kind)}</span></li>`).join("")}</ul>
          <p class="help">The files open in a new tab; the platform checks them again at payment.</p></div>
        ${inline ? `<div class="doc-side"><iframe src="${this.esc(inline)}" title="Invoice document" style="width:100%;height:560px;border:1px solid var(--color-border);border-radius:var(--radius-md);background:var(--color-surface-sunken);"></iframe></div>` : ""}
      </div>`,
    }) : UI.emptyState({
      title: "No document is filed with this invoice",
      text: i.channel === "manual" ? "It was typed in by hand; the supplier's paper is not on file." : "The document it arrived with is not on file.",
      icon: "ti-file-invoice",
    });
  },

  /** History: where this invoice sits in the order's chain, and who did what to it. */
  historyTab() {
    return `<div class="u-stack">
      <div id="invoiceTrace">${UI.loadingState(2, "Loading the order trace")}</div>
      <div id="invoiceAudit"></div>
    </div>`;
  },

  /**
   * What to do about a held invoice. The rule-based diagnosis is a plain card; when the assistant wrote the wording it
   * is an AI card. The next step is said once, in the held banner above; the advice never releases anything.
   */
  showInvoiceAdvice(diagnosis, id) {
    const box = document.getElementById("invAdvice");
    if (!box || !diagnosis) return;
    const canQuery = this.canMatch() || Auth.can("invoice.approve");
    const body = `<p>${this.esc(diagnosis.explanation)}</p>
      <p>Only a person can release the block; this is advice.</p>
      ${canQuery ? `<details><summary>Draft a query to the supplier</summary><form id="invoiceQueryForm" class="u-stack u-mt-2">
        <label class="field">Subject<input id="invQSubject" value="${this.esc((diagnosis.vendor_email || {}).subject || diagnosis.vendor_subject || "")}" required></label>
        <label class="field">Message<textarea id="invQBody" rows="6" required>${this.esc((diagnosis.vendor_email || {}).body || diagnosis.vendor_body || "")}</textarea></label>
        <div class="form-actions"><button type="submit" class="btn btn-sm" id="invQSend">Send query to supplier</button></div>
        <div id="invQNote" class="text-sm" role="status"></div>
      </form></details>` : `<p class="help">Only AP or an invoice approver sends a supplier query; your role can read the diagnosis.</p>`}`;
    const byAssistant = diagnosis.source && diagnosis.source !== "rules";
    box.innerHTML = byAssistant
      ? UI.aiCard({ title: "What to do", text: body, evidence: "The assistant's wording, checked against the rule-based diagnosis." })
      : UI.card({ title: "What to do", sub: "Rule-based diagnosis", body });
    const form = document.getElementById("invoiceQueryForm");
    if (form) form.addEventListener("submit", (event) => {
      event.preventDefault();
      const out = document.getElementById("invQNote");
      this.busy(document.getElementById("invQSend"), async () => {
        try {
          const res = await API.postJSON(`/api/invoices/${encodeURIComponent(id)}/query`, {
            subject: document.getElementById("invQSubject").value,
            body: document.getElementById("invQBody").value,
          });
          out.className = res.ok ? "text-sm u-success" : "text-sm field-error";
          out.textContent = res.ok ? `Sent to ${res.data.to}.` : (res.data.detail || "The query was not sent.");
        } catch { out.className = "text-sm field-error"; out.textContent = "The query was not sent. Check your connection and try again."; }
      });
    });
  },

  async loadInvoiceTds(id) {
    const box = document.getElementById("invTds");
    if (!box) return;
    if (!Auth.can("tds.confirm")) {
      box.innerHTML = `<p class="help">Only finance confirms tax at source.</p>`;
      return;
    }
    try {
      const rows = (await API.getJSON("/api/tds?status=proposed")).filter((row) => row.invoice === id);
      if (!document.body.contains(box)) return;
      if (!rows.length) {
        box.innerHTML = `<p class="help">No tax at source has been proposed for this invoice.</p>`;
        return;
      }
      box.innerHTML = UI.card({ title: "Tax at source to confirm", body: `<div class="table-wrap"><table class="data-table"><thead><tr><th>Section</th><th>Base</th><th>Rate</th><th>Amount</th><th>Why</th></tr></thead><tbody>
        ${rows.map((row) => `<tr><td>${this.esc(row.section)}<div class="cell-muted text-xs">${this.esc(row.section_code)}</div></td><td>${formatMoney(row.base)}</td><td>${this.rate(row.rate)}</td><td>${formatMoney(row.amount)}</td><td class="cell-muted text-xs">${this.esc(row.words)}</td></tr>`).join("")}
      </tbody></table></div><p class="help">Confirm or correct these rows on <a href="#/payments?tab=tds">Payments → TDS to confirm</a>. A proposed row holds the invoice out of a payment run.</p>` });
      UI.enhanceTables(box);
    } catch { if (document.body.contains(box)) box.innerHTML = `<p class="help">The tax at source for this invoice could not load. The rest of the invoice is unaffected; reload to try again.</p>`; }
  },

  async loadInvoiceTrace(container, id) {
    const box = document.getElementById("invoiceTrace");
    if (!box) return;
    try {
      const trace = await API.getJSON(`/api/trace/${encodeURIComponent(id)}`);
      if (!document.body.contains(box)) return;
      const routes = {
        production_order: "plan-tracker", material_request: "material-requests", request: "requisitions",
        rfq: "rfqs", po: "purchase-orders", goods_receipt: "receiving", service_entry: "services",
        invoice: "invoices", payment: "payments",
      };
      const entries = (trace.stages || []).flatMap((stage) => (stage.items || []).map((item) => {
        const route = routes[stage.stage];
        return `<li class="trace-entry is-done"><span class="trace-dot" aria-hidden="true"></span><div class="trace-body">
          <div class="trace-who">${route ? `<a href="#/${route}/${encodeURIComponent(item.no)}">${this.docNo(item.no)}</a>` : this.docNo(item.no)}</div>
          <div class="trace-role">${this.esc(stage.title)}${item.date ? ` · ${formatDate(item.date)}` : ""}</div>
          ${item.status ? `<div class="trace-what">${this.esc(String(item.status).replace(/_/g, " "))}</div>` : ""}
          ${item.detail ? `<div class="trace-what">${this.esc(item.detail)}</div>` : ""}
        </div></li>`;
      }));
      box.innerHTML = `<aside class="trace-aside" aria-label="Order trace"><div class="trace-aside-head"><h2>Order trace</h2><a class="text-xs" href="#/reconciliation">Full reconciliation</a></div>
        ${entries.length ? `<ol class="trace-list">${entries.join("")}</ol>` : `<div class="state is-compact"><p class="state-text">No linked order, receipt or payment was found for this document.</p></div>`}</aside>`;
    } catch {
      if (document.body.contains(box)) box.innerHTML = UI.card({ title: "Order trace", body: `<p class="help">The linked order trace is not available for this invoice.</p>` });
    }
  },

  async loadInvoiceAudit(container, id) {
    const box = document.getElementById("invoiceAudit");
    if (!box) return;
    if (!Auth.can("audit.view")) {
      box.innerHTML = `<p class="help">Only an administrator reads the audit trail.</p>`;
      return;
    }
    try {
      const rows = await API.getJSON(`/api/admin/audit?entity=invoice&entity_id=${encodeURIComponent(id)}&limit=100`);
      if (!document.body.contains(box)) return;
      const actionWords = (action) => String(action || "").replace(/^invoice\./, "").replace(/[._]/g, " ").replace(/^./, (letter) => letter.toUpperCase());
      box.innerHTML = `<aside class="trace-aside" aria-label="Invoice audit"><div class="trace-aside-head"><h2>Audit history</h2></div>
        ${rows.length ? `<ol class="trace-list">${rows.map((row) => `<li class="trace-entry is-done"><span class="trace-dot" aria-hidden="true"></span><div class="trace-body">
          <div class="trace-who">${this.esc(actionWords(row.action))}</div><div class="trace-role">${formatDate(row.at)} · ${this.esc(row.actor_id || row.actor_type)}</div>
          ${row.reason ? `<div class="trace-what">${this.esc(row.reason)}</div>` : ""}
          ${row.rule_version ? `<div class="trace-role">Rule ${this.esc(row.rule_version)}</div>` : ""}
          ${row.before || row.after ? `<details><summary class="text-xs">Changed values</summary><pre class="trace-diff">${this.esc(JSON.stringify({ before: row.before, after: row.after }, null, 2))}</pre></details>` : ""}
        </div></li>`).join("")}</ol>` : `<div class="state is-compact"><p class="state-text">No audit entries yet.</p></div>`}</aside>`;
    } catch { /* audit is an additional administrator-only view */ }
  },
};
