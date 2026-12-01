/**
 * Invoices: the register, and one invoice with its match to the order and the accepted supply.
 *
 * The register shows the invoices by the job they ask of accounts payable: to check (typed, authorisation,
 * approval and notes waiting for a second person), held (the match blocked payment, each with its reason and
 * the next step), waiting for receipt (held only because the goods or the confirmation have not arrived),
 * approved for payment, paid, and bills without an order. Invoices read from documents (drafts) and recovery
 * claims sit above the list when there are any.
 *
 * The record shows the match, approval, activity and related documents. Tax and source documents expand on demand.
 */
const FinanceDisplay = {
  dateField({ label, id, name = id, value, optional = false, min, cls = "" }) {
    const field = UI.filterDateField({ label, name, value });
    return field.replace("<input ", `<input${id ? ` id="${escapeHtml(id)}"` : ""}${cls ? ` class="${escapeHtml(cls)}"` : ""} ${min ? `data-min-date="${escapeHtml(min)}" ` : ""}`)
      .replace('value="—"', 'value=""').replace(/ required(?=>)/, optional ? "" : " required");
  },

  picker(select) {
    if (!select || ![...select.options].some((option) => option.value)) return;
    const options = [...select.options].filter((option) => option.value && !option.disabled);
    const labels = new Map(options.map((option) => [option.value,
      options.some((other) => other !== option && other.text === option.text) ? `${option.text} · ${option.value}` : option.text]));
    const wrapper = document.createElement("div");
    wrapper.className = "req-picker";
    const input = document.createElement("input");
    input.type = "search";
    input.id = select.id + "Pick";
    const label = select.closest("label");
    if (label) label.htmlFor = input.id;
    input.autocomplete = "off";
    input.required = true;
    input.value = labels.get(select.value) || "";
    const list = document.createElement("ul");
    list.className = "req-picker-options";
    wrapper.append(input, list);
    select.after(wrapper);
    select.hidden = true;
    select.required = false;
    UI.bindTypeAhead(input, list, () => options.map((option) => ({ label: labels.get(option.value), meta: option.value })));
    input.addEventListener("input", () => {
      const value = options.find((option) => labels.get(option.value) === input.value)?.value || "";
      const error = input.value && !value ? "Choose a supplier from the list." : "";
      input.setCustomValidity(error);
      if (input.dataset.fieldError) UI.fieldError(input, error);
      const changed = select.value !== value;
      select.value = value;
      if (changed && value) select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    input.addEventListener("blur", () => UI.fieldError(input, input.validationMessage && input.value ? input.validationMessage : ""));
  },

  async file(id) {
    const response = await Auth.fetch(`/api/files/${encodeURIComponent(id)}`);
    if (!response.ok) throw new Error("The file is unavailable.");
    const filename = response.headers.get("Content-Disposition")?.match(/filename="([^"]+)"/)?.[1];
    return { blob: await response.blob(), filename };
  },

  bindDownloads(root, href) {
    root.querySelectorAll("[data-finance-file]").forEach((button) => button.onclick = async () => {
      button.disabled = true;
      try {
        const { blob, filename } = await this.file(button.dataset.financeFile);
        if (!button.isConnected) return;
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = filename || button.dataset.filename || "document";
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        UI.actionToast({ outcome: "Document downloaded", detail: link.download, next: { message: "Check your downloads" }, href });
      } catch {
        if (button.isConnected) UI.toast("The document could not be downloaded.", "error");
      } finally { button.disabled = false; }
    });
  },

  async previewDocument(host, id, title) {
    if (!host) return;
    try {
      const { blob: file } = await this.file(id);
      if (!host.isConnected) return;
      const image = ["image/jpeg", "image/png", "image/webp", "image/gif", "image/bmp"].includes(file.type);
      if (!image && file.type !== "application/pdf") {
        host.innerHTML = UI.recordEmpty("Download the document to view it.");
        return;
      }
      const url = URL.createObjectURL(file);
      const viewer = document.createElement(image ? "img" : "iframe");
      viewer.src = url;
      if (image) viewer.alt = title;
      else viewer.title = title;
      viewer.style.width = "100%";
      if (!image) viewer.style.height = "560px";
      host.replaceChildren(viewer);
      const observer = new MutationObserver(() => {
        if (viewer.isConnected) return;
        URL.revokeObjectURL(url);
        observer.disconnect();
      });
      observer.observe(document.body, { childList: true, subtree: true });
    } catch {
      if (host.isConnected) host.innerHTML = UI.recordEmpty("The document could not be opened.");
    }
  },

  async itemPicker(input) {
    if (!input || !Auth.can("master.view")) return;
    let items;
    try { items = (await API.getJSON("/api/masters/items?size=200&page=1")).items; }
    catch { return; }
    if (!input.isConnected || !items?.length) return;
    const field = input.closest("label");
    field.classList.add("req-picker");
    field.insertAdjacentHTML("beforeend", '<ul class="req-picker-options"></ul>');
    const choices = new Map(items.map((item) => [`${item.name} (${item.code})`, item.code]));
    UI.bindTypeAhead(input, field.querySelector("ul"), () => [...choices.keys()].map((label) => ({ label })));
    input.addEventListener("input", () => { input.dataset.itemCode = choices.get(input.value) || ""; });
  },

  readDate(input) {
    const text = input.value.trim();
    const date = UI.filterDate(text);
    const min = input.dataset.minDate;
    const message = !date && (text || input.required) ? "Use a date like 1 Dec 2026."
      : date && min && date < min ? `Choose ${UI.filterDateText(min)} or later.` : "";
    UI.fieldError(input, message);
    if (message) return null;
    if (date) input.value = UI.filterDateText(date);
    return date;
  },
};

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
  canView() { return Auth.can("invoice.view", "invoice.book", "invoice.match", "invoice.approve", "audit.view"); },
  docNo(value) { return UI.documentNumber(value); },
  orderLink(no) {
    return UI.documentNumber(no, { href: Auth.can("po.create", "po.approve", "po.send", "grn.create", "invoice.view", "audit.view")
      ? `#/purchase-orders/${encodeURIComponent(no)}` : "" });
  },
  entered(data, outcome = "entered") {
    const href = `#/invoices/${encodeURIComponent(data.invoice)}`;
    UI.actionToast({ number: data.invoice, outcome, next: data.next || { message: this.nextStep(data.status) }, href });
    const panel = document.querySelector("dialog[open]");
    if (panel) UI.moveToasts(panel);
    window.location.hash = href;
  },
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
      return `<dt class="${grand}">${escapeHtml(label)}</dt><dd class="${grand}">${UI.money(v, true)}</dd>`;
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
    needs_ap: {
      label: "Open",
      rows: (r) => r.status === "blocked" || InvoicesView.VIEWS.to_check.rows(r),
      empty: "No invoices need AP",
    },
    to_check: {
      label: "To check",
      rows: (r) => ["received", "matched", "awaiting_authorisation", "awaiting_approval"].includes(r.status),
      empty: "Nothing is waiting to be checked",
      emptyText: "Invoices you enter, notes waiting for a second person, and authorisation steps appear here.",
    },
    blocked: {
      label: "Blocked",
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
    awaiting_approval: {
      label: "Waiting for approval", rows: (r) => r.status === "awaiting_approval", empty: "No invoices waiting for approval",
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
    all: { label: "All", rows: () => true, empty: "No invoices" },
  },

  async renderList(container) {
    // the action area stays in the page for every role; a role that may not enter an invoice reads who does
    const actions = this.canBook()
      ? `<button type="button" class="btn btn-primary" id="uploadInvoice"><i class="ti ti-upload" aria-hidden="true"></i>Upload invoice</button>
         <button type="button" class="btn" id="newInvoice">Enter manually</button>
         <input type="file" id="invFile" accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp" class="sr-only" aria-label="Invoice document">`
      : `<span class="help">Only AP enters an invoice</span>`;
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div><h1>${this.pluralLabel("invoice", "Invoices")}</h1></div>
        <div class="page-actions">${actions}</div>
      </div>
      <div id="invUploadResult" role="status"></div>
      <label class="field">Search<input type="search" placeholder="Invoice or supplier" id="listSearch" data-invoice-search></label>
      ${Auth.can("invoice.approve", "invoice.match") ? '<label class="check-field"><input type="checkbox" data-invoice-mine> Mine</label>' : ""}
      <div class="tabs u-mt-3" id="invFilter" role="tablist" aria-label="Invoice views">
        ${Object.entries(this.VIEWS).map(([key, view], index) => `<button type="button" class="tab${index === 0 ? " active" : ""}" role="tab" aria-selected="${index === 0}" data-s="${key}">
          ${view.label}<span class="count cx-tab-count" hidden></span></button>`).join("")}
      </div>
      <div id="tableWrap" data-suite-list>${UI.loadingState(4, "Loading invoices")}</div>
      <div data-invoice-preview></div>
      <div id="invDrafts"></div>
      <div id="claimWrap"></div>`;
    const newButton = document.getElementById("newInvoice");
    if (newButton) newButton.addEventListener("click", () => { window.location.hash = "#/invoices/new"; });
    this.wireDrafts();
    this.paintClaims();
    let register;
    let turn = 0;
    let table;
    const search = container.querySelector("[data-invoice-search]");
    const onlyMine = container.querySelector("[data-invoice-mine]");
    const filter = container.querySelector("#invFilter");
    let assigned;
    if (onlyMine) onlyMine.checked = Router.context?.params?.mine === "true";
    UI.bindSearch(search, (query) => table?.search(query));
    const load = async (viewKey) => {
      const wrap = document.getElementById("tableWrap");
      if (!wrap) return;
      const view = this.VIEWS[viewKey] || this.VIEWS.needs_ap;
      const current = ++turn;
      if (!register) wrap.innerHTML = UI.loadingState(4, "Loading invoices");
      try {
        // one read of the register; the views group it (the server works out each held invoice's next step)
        register = register || await API.getJSON("/api/invoices");
        if (onlyMine?.checked && !assigned) {
          const queue = await DashKit.approvals(API);
          if (!wrap.isConnected || turn !== current) return;
          assigned = new Set(queue.items.filter((item) => item.link?.startsWith("#/invoices/")).map((item) => item.record));
          if (queue.error && !assigned.size) throw queue.error;
        }
        if (!wrap.isConnected || turn !== current) return;
        const rows = onlyMine?.checked ? register.filter((row) => assigned.has(row.id)) : register;
        this.paintCounts(rows);
        const mine = rows.filter(view.rows);
        const limitNote = rows.length === 500
          ? `<div class="card-foot cell-muted">First 500 records</div>`
          : "";
        wrap.innerHTML = UI.dataTable({
          label: "Invoices", open: true, minWidth: 790, empty: rows.length ? view.empty : "No invoices yet",
          columns: [
            { key: "supplier", label: this.supplierWord() }, { key: "invoice", label: "Invoice", width: 197 },
            { key: "number", label: "Supplier invoice", width: 145 }, { key: "date", label: "Date", width: 115 },
            { key: "total", label: "Amount", numeric: true, width: 122 }, { key: "status", label: "Status", width: 215 },
          ],
          rows: mine.map((r) => this.listRow(r)),
        }) + limitNote;
        table = UI.bindTable(wrap, {
          onOpen: (key, opener) => this.previewInvoice(container, mine.find((r) => String(r.id) === key), opener, () => { register = null; assigned = null; return load(viewKey); }),
        });
        table.search(search.value);
      } catch {
        register = null;
        if (wrap.isConnected && turn === current) wrap.innerHTML = UI.errorState({ title: "Invoices could not load", text: "Reload the page; if it still fails, tell your administrator." });
      }
    };
    const buttons = [...filter.querySelectorAll(".tab")];
    const activate = (button) => {
      buttons.forEach((tab) => {
        const active = tab === button;
        tab.classList.toggle("active", active);
        tab.setAttribute("aria-selected", String(active));
        tab.tabIndex = active ? 0 : -1;
      });
      return load(button.dataset.s);
    };
    buttons.forEach((button, index) => {
      button.addEventListener("click", () => activate(button));
      button.addEventListener("keydown", (event) => {
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const next = event.key === "Home" ? 0 : event.key === "End" ? buttons.length - 1
          : (index + (event.key === "ArrowRight" ? 1 : -1) + buttons.length) % buttons.length;
        buttons[next].focus();
        activate(buttons[next]);
      });
    });
    onlyMine?.addEventListener("change", () => {
      Router.rememberFilters({ mine: onlyMine.checked ? "true" : null });
      activate(filter.querySelector(".active"));
    });
    await activate(buttons[0]);
  },

  listRow(r) {
    const kind = r.kind === "non_po" ? "Without an order" : this.TYPE[r.type];
    return {
      key: r.id,
      values: { date: r.date, total: r.total },
      cells: {
        supplier: UI.recordButton(r.supplier || "Supplier", r.category),
        invoice: this.docNo(r.id) + (kind && kind !== "Invoice" ? ` <span class="cell-muted">${this.esc(kind)}</span>` : ""),
        number: UI.tableText(r.number), date: UI.date(r.date), total: UI.wholeMoney(r.total),
        status: this.status(r.status) + (r.next_action ? ` ${UI.tableText(r.next_action, "cell-muted")}` : ""),
      },
    };
  },

  async previewInvoice(container, invoice, opener, reload, onUpdate) {
    if (!invoice) return;
    const host = container.querySelector("[data-invoice-preview]") || container;
    const options = {
      id: "invoice-preview", title: invoice.supplier || "Invoice", number: invoice.id,
      status: this.status(invoice.status), href: `#/invoices/${encodeURIComponent(invoice.id)}`,
      amount: UI.money(invoice.total, true), facets: [["Invoice date", UI.date(invoice.date)]],
      body: UI.skeletonRows(3, "Loading invoice"),
    };
    let changed = false;
    const panel = UI.openPreview(host, options, { opener, onClose: () => { if (changed) void reload?.(); } });
    const refresh = async () => {
      try {
        const record = await API.getJSON(`/api/invoices/${encodeURIComponent(invoice.id)}`);
        if (!panel.isConnected) return;
        if (changed) onUpdate?.(record);
        UI.refreshPanel(panel, { ...options, status: this.status(record.status), owner: this.deciderOf(record),
          nextStep: this.recordNext(record),
          facets: [...options.facets, ["Supplier invoice", this.esc(invoice.number)], ["Due", record.due_date ? UI.date(record.due_date) : ""]],
          items: this.matchTable(record), insight: this.recordInsight(record), activity: this.activity(record),
          body: '<div id="invAdvice"></div>',
          footer: this.detailActions(record) + '<div id="invNote" class="field-error" role="status"></div>',
        });
        this.bindMatch(panel);
        if (record.status === "blocked") this.loadDiagnosis(panel, record.id);
        this.wireDetail(panel, record, refresh, (outcome, data, next) => {
          changed = true;
          UI.actionToast({ number: invoice.id, outcome, next: data.next || { message: next }, href: options.href });
          void refresh();
        });
      } catch (error) {
        if (panel.isConnected) panel.querySelector(".suite-side-body").innerHTML = error.status === 403
          ? UI.noAccess({ what: "this invoice" }) : UI.errorState({ title: "Invoice details unavailable", compact: true });
      }
    };
    await refresh();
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
        body: `<div class="table-wrap"><table class="data-table"><thead><tr><th>Claim</th><th data-label="supplier">${this.supplierWord()}</th><th>Order</th><th>Quantity</th><th>Taxable</th><th>CGST</th><th>SGST</th><th>IGST</th><th>Total</th><th>Invoices</th><th>Status</th></tr></thead><tbody>
          ${claims.map((c) => `<tr><td>${this.docNo(c.no)}<div class="cell-muted text-xs">${this.docNo(c.return_no)}</div></td><td>${this.esc(c.supplier)}</td>
            <td>${this.orderLink(c.po_no)}</td><td>${this.esc(formatQty(c.qty))}</td>
            <td>${UI.wholeMoney(c.taxable)}</td><td>${UI.wholeMoney(c.cgst)}</td><td>${UI.wholeMoney(c.sgst)}</td><td>${UI.wholeMoney(c.igst)}</td><td>${UI.wholeMoney(c.total)}</td>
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
    const status = document.getElementById("invUploadResult");
    if (!box) return;
    if (upload && file) {
      upload.addEventListener("click", () => file.click());
      file.addEventListener("change", async () => {
        if (!file.files.length) return;
        const picked = file.files[0];
        const form = new FormData();
        form.append("file", picked);
        const readProblem = (data) => data.path === "none" ? data.problems?.[0] || "Could not read the invoice." : "";
        const done = UI.uploadProgress([picked], { inputs: [file], buttons: [upload] });
        let result;
        try { result = await API.postForm("/api/invoice-drafts/upload", form); }
        catch { result = { ok: false, data: { detail: "Could not reach the server. Try again." } }; }
        finally { done(); }
        file.value = "";
        this.paintDrafts(box);
        if (status?.isConnected) {
          const problem = result.ok ? readProblem(result.data)
            : result.data.detail || "The invoice could not be uploaded.";
          const href = "#/invoices?tab=drafts";
          const message = problem || "Draft ready for AP to check and enter.";
          status.innerHTML = UI.callout(problem ? "warning" : "success", picked.name,
            `<p>${this.esc(message)}</p>${result.ok ? `<a href="${href}">Open invoice drafts</a>` : ""}`);
          UI.toast(message, problem ? "warning" : "success", result.ok ? href : undefined);
        }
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
        body: drafts.map((d) => `<div class="draft-row" data-id="${this.esc(d.id)}">
          <div><strong>${this.esc(d.supplier || "Unknown supplier")}</strong> · ${this.docNo(d.number || d.filename || "")} ${d.date ? `· ${UI.date(d.date)}` : ""} ${d.total ? `· ${UI.wholeMoney(d.total)}` : ""}</div>
          <div class="cell-muted text-xs">${d.path === "model" ? `${UI.pill("Read by the assistant", "ai", { dot: false })} ` : ""}${this.esc(WAY[d.path] || "Read from the document")} · ${this.esc(d.source)}${d.kind === "non_po" ? " · without an order" : ""}${d.received_on ? ` · received ${UI.date(d.received_on)}` : ""}</div>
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
            if (res.ok) {
              UI.actionToast({ outcome: "Invoice draft dismissed", next: { message: "Removed from invoice drafts" }, href: "#/invoices?tab=drafts" });
              this.paintDrafts(box); return;
            }
            note.textContent = res.data.detail || "The draft was not dismissed.";
          } catch { note.textContent = "The draft was not dismissed. Check your connection and try again."; }
        });
      }));
    } catch { if (box.isConnected) box.innerHTML = UI.errorState({ title: "Invoice drafts could not load", compact: true }); }
  },

  async reviewDraft(id, box) {
    let draft;
    try { draft = await API.getJSON(`/api/invoice-drafts/${encodeURIComponent(id)}`); }
    catch { UI.toast("The draft could not be opened.", "warning"); return; }
    let suppliers = [];
    try { suppliers = await API.getJSON("/api/vendors?status=active"); } catch { /* the code stays editable below */ }
    const supplierOptions = suppliers.map((s) => `<option value="${this.esc(s.code || s.id)}"${(s.code || s.id) === draft.supplier_code ? " selected" : ""}>${this.esc(s.name || s.legal_name || s.id)}</option>`).join("");
    const fileId = draft.document_id;
    const fileTitle = draft.filename || "Invoice document";
    const documentPane = fileId ? `<div class="doc-side">${UI.card({
      title: "Supplier document", sub: this.esc(fileTitle),
      actions: `<button type="button" class="btn btn-sm" data-finance-file="${this.esc(fileId)}" data-filename="${this.esc(fileTitle)}">Download</button>`,
      body: '<div data-draft-file>Loading document…</div>',
    })}</div>` : "";
    const checkForm = `<form id="draftReviewForm">
        <div class="form-grid">
          <label>${this.supplierWord()}<select id="drSupplier" required>${supplierOptions}${draft.supplier_code && !supplierOptions.includes(`value="${this.esc(draft.supplier_code)}"`) ? `<option value="${this.esc(draft.supplier_code)}" selected>${this.esc(draft.supplier || draft.supplier_code)}</option>` : ""}</select></label>
          <label>Supplier's invoice number<input id="drNumber" required value="${this.esc(draft.number || "")}"></label>
          ${FinanceDisplay.dateField({ label: "Invoice date", id: "drDate", value: draft.date })}
          <label>Document type<select id="drType"><option value="invoice"${draft.type === "invoice" ? " selected" : ""}>Invoice</option><option value="credit_note"${draft.type === "credit_note" ? " selected" : ""}>Credit note</option><option value="debit_note"${draft.type === "debit_note" ? " selected" : ""}>Debit note</option></select></label>
          <label>Invoice it is for (credit or debit note)<input id="drRef" value="${this.esc(draft.ref_invoice_no || "")}" placeholder="Our invoice number"></label>
          <label>Duplicate review reason<input id="drDuplicate" value="${this.esc(draft.not_duplicate_reason || "")}"></label>
        </div>
        ${draft.problems.length ? UI.callout("warning", "Correct what could not be read", `<p>${draft.problems.map((p) => this.esc(p)).join("<br>")}</p><p>If a bill without an order needs a category or cost centre that was not read, enter it by hand instead.</p>`) : ""}
        <div class="table-wrap u-mt-3"><table class="data-table"><thead><tr><th>Order line</th><th>Description</th><th>Quantity</th><th>Unit price</th><th>Taxable</th><th>GST %</th></tr></thead><tbody>
          ${(draft.lines || []).map((line, pos) => `<tr><td>${line.po_no ? `${this.docNo(line.po_no)} / ${this.esc(line.po_line_no)}` : "Without an order"}</td>
            <td>${line.po_no ? this.esc(line.description || "") : `<input class="dr-desc" data-pos="${pos}" aria-label="Line ${pos + 1} description" value="${this.esc(line.description || "")}">`}</td>
            <td><input class="dr-qty" data-pos="${pos}" type="number" min="0" step="any" aria-label="Line ${pos + 1} quantity" value="${this.esc(line.qty || "")}"></td>
            <td><input class="dr-price" data-pos="${pos}" type="number" min="0" step="any" aria-label="Line ${pos + 1} unit price" value="${this.esc(line.unit_price || "")}"></td>
            <td class="num">${UI.money(line.taxable, true)}</td>
            <td><input class="dr-gst" data-pos="${pos}" type="number" min="0" step="any" aria-label="Line ${pos + 1} GST rate" value="${this.esc(line.gst_rate || "")}"></td></tr>`).join("")}
        </tbody></table></div>
        <p class="help u-mt-2">Taxable is the amount printed on the document. ${draft.total ? `The document reads ${UI.money(draft.total, true)} with tax.` : ""} The platform works the totals out again when the invoice is entered.</p>
        ${UI.formActions({ primary: `<button type="submit" class="btn btn-primary" id="draftConfirm" data-act="confirm">Enter and match</button>`, secondary: `<button type="button" class="btn" id="draftBack">Back to drafts</button>` })}
        <div id="draftReviewNote" class="field-error text-sm" role="status"></div>
      </form>`;
    box.innerHTML = UI.card({
      title: "Check the Invoice Read from the Document",
      sub: `${draft.path === "model" ? `${UI.pill("Read by the assistant", "ai", { dot: false })} ` : ""}${this.esc(draft.filename || "Uploaded document")} · received ${UI.date(draft.received_on)}`,
      body: documentUrl ? `<div class="doc-layout"><div class="doc-main">${checkForm}</div>${documentPane}</div>` : checkForm,
    });
    FinanceDisplay.picker(box.querySelector("#drSupplier"));
    FinanceDisplay.bindDownloads(box, "#/invoices?tab=drafts");
    if (fileId) void FinanceDisplay.previewDocument(box.querySelector("[data-draft-file]"), fileId, fileTitle);
    document.getElementById("draftBack").addEventListener("click", () => this.paintDrafts(box));
    document.getElementById("draftReviewForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      const note = document.getElementById("draftReviewNote");
      const date = FinanceDisplay.readDate(document.getElementById("drDate"));
      if (!date) { document.getElementById("drDate").reportValidity(); return; }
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
        invoice_date: date,
        doc_type: document.getElementById("drType").value,
        ref_invoice_no: document.getElementById("drRef").value,
        not_duplicate_reason: document.getElementById("drDuplicate").value,
        lines,
      };
      note.textContent = "";
      await this.busy(document.getElementById("draftConfirm"), async () => {
        try {
          const res = await API.postJSON(`/api/invoice-drafts/${encodeURIComponent(id)}/confirm`, { edits });
          if (res.ok) { this.entered(res.data); return; }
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
        <div class="page-header">${UI.backLink("#/invoices", this.pluralLabel("invoice", "Invoices"))}<h1>New Invoice</h1></div>
        ${UI.card({ title: "What Is the Invoice Against?", body: `<p class="help">Only AP enters an invoice</p>` })}
        <div id="entryBox">${UI.card({ title: "Invoice Details", body: `<p class="help">Only AP enters an invoice</p>` })}</div>`;
      return;
    }
    container.innerHTML = `
      <div class="page-header">${UI.backLink("#/invoices", this.pluralLabel("invoice", "Invoices"))}<h1>New Invoice</h1></div>
      ${UI.card({
        title: "What Is the Invoice Against?",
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
      title: "Invoice Details",
      body: `<form id="orderInvoiceForm">
        <div class="form-grid">
          <label>${this.supplierWord()}<select id="invSupplier">${suppliers.map(([code, name]) => `<option value="${this.esc(code)}">${this.esc(name)}</option>`).join("")}</select></label>
          <label>Document type<select id="invType"><option value="invoice">Invoice</option><option value="credit_note">Credit note</option></select></label>
          <label>Supplier's invoice number<input id="invNo" required autocomplete="off"></label>
          ${FinanceDisplay.dateField({ label: "Invoice date", id: "invDate", value: this.today() })}
          <label>Invoice it is for (credit note)<input id="invRef" placeholder="Our invoice number"></label>
          <label>${this.supplierWord()} GSTIN<input id="invSG" autocomplete="off"></label>
          <label>Our GSTIN<input id="invBG" autocomplete="off"></label>
          <label>IRN (e-invoice)<input id="invIrn" autocomplete="off"></label>
          <label>E-way bill number<input id="invEway" autocomplete="off"></label>
        </div>
        <div id="invLines" class="u-mt-3"></div>
        ${UI.formActions({ primary: `<button type="submit" class="btn btn-primary" id="invSave">Enter and match</button>` })}
        <div id="invNote" class="field-error text-sm" role="status"></div>
        <div id="orderDup" class="form-grid u-mt-2" hidden><label>Duplicate review reason<input id="orderDupReason"></label><button type="button" class="btn" id="orderDupOk">Enter with this reason</button></div>
      </form>`,
    });
    const paint = () => {
      const code = document.getElementById("invSupplier").value;
      const mine = ready.filter((row) => row.supplier_code === code);
      document.getElementById("invSG").value = (mine[0] || {}).supplier_gstin || "";
      document.getElementById("invBG").value = (mine[0] || {}).buyer_gstin || "";
      document.getElementById("invLines").innerHTML = `<div class="table-wrap"><table class="data-table"><thead><tr><th>Order</th><th>Item</th><th>Can be invoiced</th><th>Quantity on the invoice</th><th>Price on the invoice</th></tr></thead><tbody>
        ${mine.map((row) => `<tr data-po="${this.esc(row.po_no)}" data-line="${this.esc(row.line_no)}" data-rate="${this.esc(row.gst_rate)}">
          <td>${this.orderLink(row.po_no)}</td><td>${this.esc(row.name)}<div class="cell-muted text-xs">${this.esc(row.item_code)}</div></td>
          <td>${this.esc(formatQty(row.available))} <span class="cell-muted">${this.esc(String(row.uom || "").toUpperCase())}</span></td>
          <td><input class="il-qty u-w-input-sm" type="number" min="0" step="any" aria-label="Quantity for ${this.esc(row.name)}"></td>
          <td><input class="il-price u-w-input-md" type="number" min="0" step="any" value="${this.esc(row.unit_price)}" aria-label="Price for ${this.esc(row.name)}"></td></tr>`).join("")}</tbody></table></div>`;
      UI.enhanceTables(document.getElementById("invLines"));
    };
    FinanceDisplay.picker(box.querySelector("#invSupplier"));
    document.getElementById("invSupplier").addEventListener("change", paint);
    document.getElementById("invType").addEventListener("change", (event) => {
      document.getElementById("invRef").closest("label").hidden = event.target.value !== "credit_note";
    });
    document.getElementById("invRef").closest("label").hidden = true;
    paint();
    const send = async (reason) => {
      const note = document.getElementById("invNote");
      const save = document.getElementById("invSave");
      const date = FinanceDisplay.readDate(document.getElementById("invDate"));
      if (!date) { document.getElementById("invDate").reportValidity(); return; }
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
          date: date,
          supplier_gstin: document.getElementById("invSG").value,
          buyer_gstin: document.getElementById("invBG").value,
          irn: document.getElementById("invIrn").value,
          eway_bill_no: document.getElementById("invEway").value,
          ref_invoice_no: document.getElementById("invRef").value,
          lines,
          ...(reason ? { not_duplicate_reason: reason } : {}),
        });
        if (res.ok) { this.entered(res.data); return; }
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

  async uploadEvidence(file, input, button) {
    const form = new FormData();
    form.append("file", file);
    const res = await API.upload("/api/files?doc_type=invoice_evidence", form, { inputs: [input], buttons: [button] });
    if (!res.ok) throw new Error(res.data.detail || "The document could not be uploaded.");
    return res.data.id;
  },

  async renderBillEntry(container) {
    const box = document.getElementById("entryBox");
    if (!box) return;
    let vendors = [];
    try { vendors = (await API.getJSON("/api/vendors?status=active")).map((vendor) => [vendor.code || vendor.id, vendor.name || vendor.legal_name]); }
    catch { box.innerHTML = UI.errorState({ title: "Suppliers could not load", text: "Reload the page; if it still fails, tell your administrator." }); return; }
    const line = () => `<tr><td><input class="bl-desc" placeholder="What was supplied" aria-label="Line description"></td><td><input class="bl-qty" type="number" min="0" step="any" value="1" aria-label="Line quantity"></td><td><input class="bl-price" type="number" min="0" step="any" aria-label="Line unit price"></td><td><input class="bl-rate" type="number" min="0" step="any" placeholder="GST %" aria-label="Line GST rate"></td><td><button type="button" class="icon-btn" data-remove-bill-line aria-label="Remove line" title="Remove line"><i class="ti ti-trash" aria-hidden="true"></i></button></td></tr>`;
    box.innerHTML = UI.card({
      title: "Bill Without a Purchase Order",
      body: `<form id="billInvoiceForm">
        <div class="form-grid">
          <label>${this.supplierWord()}<select id="blSupplier">${vendors.map(([code, name]) => `<option value="${this.esc(code)}">${this.esc(name)}</option>`).join("")}</select></label>
          <label>Supplier's bill number<input id="blNo" required></label>
          ${FinanceDisplay.dateField({ label: "Bill date", id: "blDate", value: this.today() })}
          <label>Category<select id="blCategory"></select></label>
          <label>${UI.label("cost_centre", "Cost centre")}<input id="blCC"></label>
          <label>GL account<input id="blGL"></label>
        </div>
        <p id="blLimit" class="help"></p>
        <div class="table-wrap u-mt-3"><table class="data-table"><thead><tr><th>Description</th><th>Quantity</th><th>Unit price</th><th>GST %</th><th></th></tr></thead><tbody>${line()}</tbody></table></div>
        <button type="button" class="btn btn-sm u-mt-2" id="blAdd">Add a line</button>
        <div class="form-grid u-mt-3">
          <label>Bill copy (required)<input id="blCopy" type="file" accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp" required></label>
          <label>Supporting document (when the category asks for one)<input id="blSupport" type="file"></label>
        </div>
        ${UI.formActions({ primary: `<button type="submit" class="btn btn-primary" id="blSave">Enter the bill</button>` })}
        <div id="blNote" class="field-error text-sm" role="status"></div>
        <div id="blDup" class="form-grid u-mt-2" hidden><label>Duplicate review reason<input id="blDupReason"></label><button type="button" class="btn" id="blDupOk">Enter with this reason</button></div>
      </form>`,
    });
    document.getElementById("blAdd").addEventListener("click", () => document.querySelector("#billInvoiceForm tbody").insertAdjacentHTML("beforeend", line()));
    box.querySelector("tbody").addEventListener("click", (event) => {
      const remove = event.target.closest("[data-remove-bill-line]");
      if (!remove) return;
      const row = remove.closest("tr");
      const table = row.parentElement;
      const next = row.nextElementSibling;
      row.remove();
      UI.toast("Invoice line removed", "success", () => table.insertBefore(row, next?.parentElement === table ? next : null));
    });
    let optionsRequest = 0;
    const paintOptions = async () => {
      const request = ++optionsRequest;
      const supplier = document.getElementById("blSupplier").value;
      let options = [];
      let error;
      try { options = await API.getJSON(`/api/invoices/non-po/options?supplier=${encodeURIComponent(supplier)}`); }
      catch { error = "Categories could not load. Select the supplier again to retry."; }
      const category = box.querySelector("#blCategory");
      if (!category?.isConnected || request !== optionsRequest) return;
      box.querySelector("#blSave").disabled = !options.length;
      box.querySelector("#blNote").textContent = error || "";
      category.innerHTML = options.length
        ? options.map((option) => `<option value="${this.esc(option.category)}" data-max="${this.esc(option.max_value)}" data-gl="${this.esc(option.gl_code || "")}" data-cc="${this.esc(option.cost_centre_code || "")}" data-doc="${this.esc(option.supporting_doc || "")}">${this.esc(option.name)}</option>`).join("")
        : `<option value="">No category may be billed without an order</option>`;
      const paint = () => {
        const selected = category.options[category.selectedIndex];
        document.getElementById("blGL").value = selected ? selected.dataset.gl || "" : "";
        if (selected && selected.dataset.cc && !document.getElementById("blCC").value) document.getElementById("blCC").value = selected.dataset.cc;
        document.getElementById("blLimit").textContent = selected && selected.dataset.max
          ? `Up to ${UI.money(selected.dataset.max, true)}${selected.dataset.doc ? ` · supporting document: ${selected.dataset.doc}` : ""}.`
          : "";
      };
      category.onchange = paint;
      paint();
    };
    FinanceDisplay.picker(box.querySelector("#blSupplier"));
    document.getElementById("blSupplier").addEventListener("change", paintOptions);
    await paintOptions();
    const save = async (reason) => {
      const note = document.getElementById("blNote");
      const button = document.getElementById("blSave");
      const date = FinanceDisplay.readDate(document.getElementById("blDate"));
      if (!date) { document.getElementById("blDate").reportValidity(); return; }
      note.textContent = "";
      const copyInput = document.getElementById("blCopy");
      const supportInput = document.getElementById("blSupport");
      const copy = copyInput.files[0];
      const support = supportInput.files[0];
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
        const documents = [{ id: await this.uploadEvidence(copy, copyInput, button), kind: "copy" }];
        if (support) documents.push({ id: await this.uploadEvidence(support, supportInput, button), kind: "supporting" });
        const res = await API.postJSON("/api/invoices", {
          supplier_code: document.getElementById("blSupplier").value,
          kind: "non_po",
          category_code: document.getElementById("blCategory").value,
          cost_centre_code: document.getElementById("blCC").value,
          gl_code: document.getElementById("blGL").value || null,
          number: document.getElementById("blNo").value,
          date: date,
          documents,
          not_duplicate_reason: reason || null,
          lines,
        });
        if (res.ok) { this.entered(res.data); return; }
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

  nextStep(status) {
    return ({
      received: "Match invoice", matched: "Review match", blocked: "Review hold",
      awaiting_authorisation: "Authorise invoice", awaiting_approval: "Approve invoice",
      approved: "Schedule payment", part_paid: "Pay balance", paid: "Payment recorded", cancelled: "Invoice closed",
    })[status] || "";
  },

  recordNext(i) {
    return i.pending_release?.summary || i.block_why?.next_action || i.next_action || this.nextStep(i.status);
  },

  recordInsight(i) {
    return Why.invoice(i.block_why) || Why.approval((i.steps || []).find((step) => step.status === "pending"), {
      note: i.reason, who: this.deciderOf(i),
    });
  },

  activity(i) {
    const events = (i.steps || []).filter((step) => step.acted_at).map((step) => ({
      title: DecisionsView.statusWords(step.status), detail: step.name, date: step.acted_at,
    }));
    return i.date ? [{ title: "Invoice recorded", date: i.date }, ...events] : events;
  },

  async renderDetail(container, id) {
    const turn = Router.turn;
    const back = UI.backLink("#/invoices", this.pluralLabel("invoice", "Invoices"));
    container.innerHTML = `<div class="page-header">${back}<h1>${this.docNo(id)}</h1></div>${UI.loadingState(4, "Loading invoice")}`;
    let i;
    try {
      i = await API.getJSON(`/api/invoices/${encodeURIComponent(id)}`);
    } catch (error) {
      if (container.isConnected && turn === Router.turn) container.innerHTML = `<div class="page-header">${back}<h1>${this.docNo(id)}</h1></div>${error && error.status === 403
        ? UI.noAccess({ what: "this invoice" })
        : UI.errorState({ title: "This invoice could not load", text: "It may not exist, or try again in a moment.", action: `<a class="btn" href="#/invoices">Back to invoices</a>` })}`;
      return;
    }
    if (!container.isConnected || turn !== Router.turn) return;
    this.drawDetail(container, i);
    AutopilotUI.mountRecord(container, "invoice", i.id);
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
    return name ? `Read only · ${this.esc(name)}` : "Read only";
  },

  /** The action bar: one primary action for the person, a reason field only when an action needs it. */
  detailActions(i, { decisionOnly = false, header = false, fieldsOnly = false } = {}) {
    const noteApprove = ["credit_note", "debit_note"].includes(i.type) && i.status === "received" && Auth.can("invoice.approve");
    const actions = [];
    const more = [];
    let primary = false;
    const cls = () => { if (primary) return "btn"; primary = true; return "btn btn-primary"; };
    if (i.can_authorise) actions.push(`<button type="button" class="${cls()}" id="invAuthorise"><i class="ti ti-check" aria-hidden="true"></i>Authorise</button>`);
    if (i.can_approve || noteApprove) actions.push(`<button type="button" class="${cls()}" id="invApprove"><i class="ti ti-check" aria-hidden="true"></i>${i.type === "invoice" ? "Approve" : "Approve note"}</button>`);
    if (i.can_authorise || i.can_approve) more.push(`<button type="button" class="btn btn-danger" id="invReject"><i class="ti ti-x" aria-hidden="true"></i>Reject</button>`);
    if (i.can_act && !decisionOnly) {
      if (i.release && i.release.allowed) actions.push(`<button type="button" class="${cls()}" id="invRelease"><i class="ti ti-lock-open" aria-hidden="true"></i>${i.release.kind === "price" ? "Accept the price and request payment" : "Ask to pay it anyway"}</button>`);
      if (i.status === "blocked") actions.push(`<button type="button" class="btn" id="invExplain"><i class="ti ti-sparkles" aria-hidden="true"></i>Analyse hold</button>`);
      actions.push(`<button type="button" class="${cls()}" id="invRematch"><i class="ti ti-refresh" aria-hidden="true"></i>Match again</button>`);
      more.push(`<button type="button" class="btn btn-danger" id="invCancel"><i class="ti ti-x" aria-hidden="true"></i>Cancel</button>`);
    }
    const notes = !decisionOnly && this.canBook() && i.type === "invoice" && i.kind !== "non_po" && !["cancelled", "paid"].includes(i.status);
    if (notes) {
      actions.push(`<button type="button" class="btn" id="invCredit">Credit note</button>`);
      actions.push(`<button type="button" class="btn" id="invDebit">Debit note</button>`);
    }
    actions.push(...more);
    if (header) return actions.join("");
    if (!actions.length) {
      return UI.decisionBar({ label: "Invoice actions", note: this.readOnlyNote(i), fields: this.noteForms(i, true) });
    }
    const decides = Boolean(i.can_authorise || i.can_approve || noteApprove || i.can_act);
    const fields = `${decides ? `<label class="field">Decision note or reason<textarea id="invReason" rows="2" placeholder="Needed to reject, cancel or request a release"></textarea></label>` : ""}
        ${i.kind === "non_po" && (i.can_authorise || i.can_approve) ? `<label class="field">Over-budget reason (when asked)<input id="invBudgetReason"></label>` : ""}
        ${!decisionOnly && i.release && i.release.allowed ? `<div id="invWhyConfirm" hidden>${UI.callout("info", "Release proposal", UI.facts([
          ["Approver", this.esc(i.release.approver_name || "Authorised approver")],
          ["Variance", i.release.kind === "price" && Number(i.release.variance) ? UI.money(i.release.variance, true) : ""],
        ]) + `
            <div class="btn-row"><button type="button" class="btn btn-primary btn-sm" id="invWhyOk">Send the release for approval</button><button type="button" class="btn btn-sm" id="invWhyNo">Cancel</button></div>`)}</div>` : ""}
        ${this.noteForms(i, !notes)}`;
    return UI.decisionBar({ label: "Invoice actions", actions: fieldsOnly ? "" : actions.join(""), fields });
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
          ${FinanceDisplay.dateField({ label: "Credit note date", id: "cnDate", value: this.today() })}
        </div>`;
    const creditSave = readOnly ? "" : `${UI.formActions({ primary: `<button type="submit" class="btn btn-primary btn-sm" id="cnSave">Enter credit note</button>` })}`;
    const debitFields = readOnly ? "" : `<div class="form-grid">
          <label>Taxable value<input id="dnTaxable" type="number" min="0" step="any" required></label>
          <label>GST %<input id="dnGst" type="number" min="0" step="any" required></label>
          <label>Source reference<input id="dnSource" value="invoice:${this.esc(i.id)}"></label>
        </div>`;
    const debitReason = readOnly ? "" : `<label class="field">Reason<textarea id="dnReason" rows="2" required></textarea></label>`;
    const debitSave = readOnly ? "" : `${UI.formActions({ primary: `<button type="submit" class="btn btn-primary btn-sm" id="dnSave">Raise debit note</button>` })}`;
    const lines = i.lines.map((line) => {
      const figures = readOnly
        ? `<td>${this.esc(line.qty)}</td><td>${this.esc(line.unit_price)}</td>`
        : `<td><input class="cn-qty u-w-input-sm" type="number" min="0" step="any" value="${this.esc(line.qty)}" aria-label="Credit quantity for ${this.esc(line.name)}"></td><td><input class="cn-price u-w-input-md" type="number" min="0" step="any" value="${this.esc(line.unit_price)}" aria-label="Credit price for ${this.esc(line.name)}"></td>`;
      return `<tr data-po="${this.esc(line.po_no)}" data-line="${this.esc(line.po_line_no)}" data-rate="${this.esc(line.gst_rate)}"><td class="u-nowrap">${this.docNo(line.po_no)} / ${this.esc(line.po_line_no)}</td><td>${this.esc(line.name)}</td>${figures}<td>${this.rate(line.gst_rate)}</td></tr>`;
    }).join("");
    return `<div id="invNoteForms"${readOnly ? "" : " hidden"}>
      <h2 class="card-title">Credit and Debit Notes</h2>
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
    container.innerHTML = `
      ${UI.backLink("#/invoices", this.pluralLabel("invoice", "Invoices"))}
      ${UI.objectHeader({
        title: i.supplier || "Invoice", number: i.id, status: this.status(i.status),
        amount: UI.money(i.total, true), owner: this.deciderOf(i), nextStep: this.recordNext(i),
        actions: this.detailActions(i, { header: true }),
        facets: [["Supplier invoice", this.esc(i.number)], ["Date", UI.date(i.date)], ["Due", UI.date(i.due_date)],
          ["Type", this.esc(this.TYPE[i.type] || "")],
          ["Related invoice", i.ref_invoice_no ? UI.documentNumber(i.ref_invoice_no, { href: `#/invoices/${encodeURIComponent(i.ref_invoice_no)}` }) : ""],
          ["Category", this.esc(i.category_name || "")]],
      })}
      ${this.detailActions(i, { fieldsOnly: true })}
      <div id="invNote" class="field-error text-sm" role="status"></div>
      <div class="doc-layout">
        <div class="doc-main">${this.matchTab(i)}
          <details class="card card-body"><summary>Tax and TDS</summary>${this.taxTab(i)}</details>
          <details class="card card-body"><summary>Supplier document</summary>${this.documentTab(i)}</details>
        </div>
        <div class="doc-side">
          ${this.recordInsight(i)}
          ${this.approvalAndBudget(i)}
          ${UI.card({ title: "Activity", body: UI.timeline(this.activity(i)) + '<div data-autopilot-activity></div><div id="invoiceAudit"></div>' })}
          ${Auth.can("track.view") ? '<div id="invoiceTrace"></div>' : ""}
        </div>
      </div>`;
    this.wireDetail(container, i);
    this.bindMatch(container);
    FinanceDisplay.bindDownloads(container, `#/invoices/${encodeURIComponent(id)}`);
    this.loadInvoiceTds(id);
    this.loadInvoiceTrace(container, id);
    this.loadInvoiceAudit(container, id);
    if (i.status === "blocked") this.loadDiagnosis(container, id);
    UI.enhanceTables(container);
  },

  wireDetail(container, i, reload = () => this.renderDetail(container, i.id), onDecision) {
    const id = i.id;
    const field = (id) => container.querySelector("#" + id);
    const note = field("invNote");
    const reasonText = () => (field("invReason")?.value || "").trim();
    const budgetText = () => field("invBudgetReason")?.value || "";
    const fail = (text) => { note.textContent = text; };
    const post = (button, verb, body) => this.busy(button, async () => {
      note.textContent = "";
      try {
        const res = await API.postJSON(`/api/invoices/${encodeURIComponent(id)}/${verb}`, body || {});
        if (res.ok) {
          const outcomes = { approve: "Approved", reject: "Rejected", authorise: "Authorised",
            release: "Release requested", rematch: "Match recorded", cancel: "Cancelled" };
          const next = { approve: this.nextStep(res.data.status) || "Decision recorded on the invoice",
            reject: "Rejection recorded on the invoice", authorise: this.nextStep(res.data.status) || "Awaiting invoice approval",
            release: "Waiting for release approval", rematch: this.nextStep(res.data.status) || "See the updated match",
            cancel: "Cancellation recorded on the invoice" }[verb];
          if (onDecision) onDecision(outcomes[verb], res.data, next);
          else {
            UI.actionToast({ number: id, outcome: outcomes[verb], next: res.data.next || { message: next },
              href: `#/invoices/${encodeURIComponent(id)}` });
            reload();
          }
          return;
        }
        fail(res.data.detail || "That did not work.");
      } catch { fail("That did not reach the server. Check your connection and try again."); }
    });
    const on = (elementId, handler) => { const element = field(elementId); if (element) element.addEventListener("click", () => handler(element)); };
    const needReason = (words) => {
      if (reasonText()) return true;
      fail(words);
      field("invReason")?.focus();
      return false;
    };
    const total = UI.money(i.total, true);
    on("invExplain", (button) => this.busy(button, async () => {
      note.textContent = "Looking into it…";
      try {
        const res = await API.postJSON(`/api/invoices/${encodeURIComponent(id)}/explain`, {});
        note.textContent = res.ok ? "" : (res.data.detail || "That did not work.");
        if (res.ok) this.showInvoiceAdvice(res.data, id, container);
      } catch { fail("The explanation did not arrive. Try again."); }
    }));
    on("invRematch", (button) => post(button, "rematch"));
    on("invRelease", () => {
      const strip = field("invWhyConfirm");
      if (strip) strip.hidden = false;
      const reason = field("invReason");
      if (reason) reason.focus();
    });
    on("invWhyNo", () => { const strip = field("invWhyConfirm"); if (strip) strip.hidden = true; });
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
      const host = field("invNoteForms");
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
        if (res.ok) { this.entered({ ...res.data, next: { message: done } }, "created"); return; }
        fail(res.data.detail || "The note was not entered.");
      } catch { fail("The note did not reach the server. Check your connection and try again."); }
    });
    const creditForm = field("creditNoteForm");
    if (creditForm) creditForm.addEventListener("submit", (event) => {
      event.preventDefault();
      const date = FinanceDisplay.readDate(field("cnDate"));
      if (!date) { field("cnDate").reportValidity(); return; }
      const lines = [...creditForm.querySelectorAll("tbody tr")].map((tr) => ({
        po_no: tr.dataset.po,
        po_line_no: Number(tr.dataset.line),
        qty: tr.querySelector(".cn-qty").value,
        unit_price: tr.querySelector(".cn-price").value,
        gst_rate: tr.dataset.rate,
      })).filter((line) => line.qty !== "" && Number(line.qty) > 0);
      if (!lines.length) { fail("Enter the quantity on at least one credit note line."); return; }
      enter(field("cnSave"), "/api/invoices", {
        supplier_code: i.supplier_code, type: "credit_note", number: field("cnNumber").value,
        date: date, ref_invoice_no: i.id, lines,
      }, "Credit note entered. A second person must approve it.");
    });
    const debitForm = field("debitNoteForm");
    if (debitForm) debitForm.addEventListener("submit", (event) => {
      event.preventDefault();
      enter(field("dnSave"), "/api/debit-notes", {
        supplier: i.supplier_code, taxable: field("dnTaxable").value,
        gst_pct: field("dnGst").value, reason: field("dnReason").value,
        source_ref: field("dnSource").value, ref_invoice_no: i.id,
      }, "Debit note raised. A second person must approve it.");
    });
  },

  async loadDiagnosis(container, id) {
    const advice = container.querySelector("#invAdvice");
    if (!advice) return;
    if (!Auth.can("invoice.match", "invoice.approve")) return;
    try {
      const result = await API.getJSON(`/api/invoices/${encodeURIComponent(id)}/diagnosis`);
      if (advice.isConnected && result.diagnosis) this.showInvoiceAdvice(result.diagnosis, id, container);
    } catch {
      if (advice.isConnected && !advice.childElementCount) advice.innerHTML = UI.recordEmpty("Detailed analysis is unavailable.");
    }
  },

  matchTab(i) {
    const problems = (i.match || []).filter((match) => match.result === "blocked" || match.reason || (match.reasons || []).length);
    const blocked = i.status === "blocked";
    const facts = [
      ["Invoice note", !blocked ? this.esc(i.reason || "") : ""],
      ["Original invoice", i.duplicate_of ? this.docNo(i.duplicate_of) : ""],
      ["Possible duplicate", i.suspect_of && i.suspect_of !== i.duplicate_of ? this.docNo(i.suspect_of) : ""],
      ["Duplicate review", this.esc(i.not_duplicate_reason || "")],
      ["Release request", this.esc(i.pending_release?.summary || "")],
      ["Release", blocked && !i.release?.allowed ? this.esc(i.release?.why_not || "") : ""],
      ...problems.filter((match) => match.line_no == null && match.detail).map((match) => ["Match exception", this.esc(match.detail)]),
    ].filter(([, value]) => value);
    return `
      ${blocked ? this.heldBanner(i, problems) : ""}
      <div id="invAdvice"></div>
      ${i.lines?.length ? this.matchCard(i) : UI.card({
        title: i.kind === "non_po" ? "Bill totals" : "Note totals",
        body: this.docTotals([["Taxable", i.taxable], ["CGST", i.cgst], ["SGST", i.sgst], ["IGST", i.igst], ["Total", i.total]]),
      })}
      ${facts.length ? `<details class="card card-body"><summary>Match evidence</summary>${UI.facts(facts)}</details>` : ""}`;
  },

  approvalAndBudget(i) {
    return `${i.steps?.length ? UI.card({ title: "Approval", body: UI.approvalSteps(i.steps, { pending: "Waiting", approved: "Approved", rejected: "Rejected", returned: "Returned" }) }) : ""}
      ${i.budget?.length ? UI.card({ title: "Budget", body: i.budget.map((entry) => {
        const account = entry.budget_name || entry.gl_name || entry.account_name || "Account budget";
        const centre = entry.cost_centre_name || (entry.cost_centres || []).includes(i.cost_centre) && i.cost_centre_name;
        const state = ({ ok: "Within budget", warn: "Near limit", over: "Over budget", no_budget: "No budget" })[entry.status] || statusBadge(entry.status);
        return UI.facts([
          ["Budget", this.esc(account) + (entry.gl_code ? ` <span class="doc-no cell-muted">${this.esc(entry.gl_code)}</span>` : "")],
          ["Cost centre", this.esc(centre || "—")],
          ["Used", entry.used_pct == null ? "—" : `${this.esc(formatQty(entry.used_pct))}%`],
          ["Status", state],
          ["Over budget", Number(entry.over_by) ? UI.money(entry.over_by, true) : ""],
        ]);
      }).join("") }) : ""}
    `;
  },

  /** The held banner: the server's reason, who decides a release, and the next step in the server's words. */
  heldBanner(i, problems) {
    const codes = [...new Set(problems.flatMap((match) => match.reasons?.length ? match.reasons : (match.reason ? [match.reason] : [])))];
    const cause = i.block_why?.cause || codes.map((code) => this.REASON[code] || Terms.plain(code)).join(", ") || i.reason;
    return UI.callout("danger", "Payment blocked", UI.facts([
      ["Reason", this.esc(cause || "—")],
      ["Next step", this.esc(i.pending_release ? "Release awaiting approval" : i.block_why?.next_action || "")],
      ["Approver", this.esc(i.release?.allowed ? i.release.approver_name || "Authorised approver" : "")],
      ["Price variance", i.release?.kind === "price" && i.release.variance ? UI.money(i.release.variance, true) : ""],
    ]));
  },

  /** The per-line match table, its charges, the totals, and the tolerance the judgement used. */
  matchCard(i) {
    return UI.card({
      title: "Three-way match",
      body: `${this.matchTable(i)}
        ${i.charges && i.charges.length ? `<div class="table-wrap u-mt-3"><table class="data-table"><thead><tr><th>Charge</th><th>Amount</th><th>GST</th></tr></thead><tbody>${i.charges.map((charge) => `<tr><td>${this.esc(charge.type.replace(/_/g, " "))}</td><td>${UI.money(charge.amount, true)}</td><td>${this.rate(charge.gst_rate)}</td></tr>`).join("")}</tbody></table></div>` : ""}
        <div class="table-foot">${this.docTotals([["Taxable", i.taxable], ["CGST", i.cgst], ["SGST", i.sgst], ["IGST", i.igst], ["Round off", i.round_off], ["Total", i.total]])}</div>
        ${i.tolerance_version ? `<p class="help">Judged under tolerance version ${this.esc(i.tolerance_version)}${i.match_rules != null ? ` and match rules ${this.esc(i.match_rules)}` : ""}.</p>` : ""}`,
    });
  },

  matchTable(i) {
    if (!i.lines?.length) return "";
    return `<div data-invoice-match>${UI.dataTable({
      label: "Invoice items", minWidth: 470,
      columns: [{ key: "item", label: "Item" }, { key: "qty", label: "Quantity", numeric: true },
        { key: "price", label: "Unit price", numeric: true }, { key: "taxable", label: "Taxable", numeric: true },
        { key: "status", label: "Match" }],
      rows: i.lines.map((line) => this.matchLine(i, line)),
    })}</div>`;
  },

  bindMatch(container) {
    const match = container.querySelector("[data-invoice-match]");
    if (match) UI.bindTable(match);
  },

  matchLine(i, line) {
    const match = (i.match || []).find((row) => row.line_no === line.line_no) || {};
    const gst = match.gst;
    const reasons = match.reasons?.length ? match.reasons : match.reason ? [match.reason] : [];
    const rule = match.tolerance ? `Tolerance version ${match.tolerance.version} · ${UI.date(match.tolerance.effective_from)}` : "";
    const basis = UI.facts([
      ["Order line", line.po_no ? `${this.orderLink(line.po_no)} / ${this.esc(line.po_line_no)}` : "Without an order"],
      ["Receipt or service", line.po_no && Auth.can("track.view") ? TrackView.link(line.po_no, "Open order trace") : ""],
      ["GST", this.rate(line.gst_rate)], ["HSN/SAC", this.esc(line.hsn_sac || "")],
    ]);
    const evidence = UI.facts([
      ["Check", this.esc(rule)], ["Details", this.esc(match.detail || "")], ["Resolution", this.esc(match.resolution || "")],
      ["Price difference", match.price_var == null ? "" : UI.money(match.price_var, true)],
      ["Quantity difference", match.qty_var == null ? "" : formatQty(match.qty_var)],
      ["Variance value", match.variance_value == null ? "" : UI.money(match.variance_value, true)],
      ...(!gst ? [] : [["Order GST rate", this.rate(gst.order_rate)], ...["cgst", "sgst", "igst"].flatMap((tax) => [
        [`Expected ${tax.toUpperCase()}`, UI.money(gst.expected?.[tax], true)],
        [`Charged ${tax.toUpperCase()}`, UI.money(gst.charged?.[tax], true)],
      ])]),
    ]);
    const insight = match.result ? UI.insight({
      summary: reasons.map((reason) => this.REASON[reason] || Terms.plain(reason)).join(" · ") || Terms.plain(match.result),
      details: evidence,
    }) : "";
    return {
      key: line.line_no, values: { qty: line.qty, price: line.unit_price, taxable: line.taxable },
      cells: {
        item: `<details><summary>${this.esc(line.name || "Item")}</summary>${basis}${insight}</details>`,
        qty: `${this.esc(formatQty(line.qty))} <span class="cell-muted">${this.esc(UI.unit(line.uom))}</span>`,
        price: UI.money(line.unit_price, true), taxable: UI.money(line.taxable, true),
        status: match.result ? UI.pill(Terms.plain(match.result), match.result === "blocked" ? "blocked" : "done") : "?",
      },
    };
  },

  /** Tax: the GST the invoice charged against what the order's rates expect, and the tax at source to confirm. */
  taxTab(i) {
    const gstLines = (i.match || []).filter((match) => match.gst && match.line_no !== null);
    // a charged figure that differs from the expected one: the server's own two figures compared, nothing worked out
    const charged = (expected, value) => Number(expected) === Number(value) ? UI.money(value, true) : `<span class="u-danger u-strong">${UI.money(value, true)}</span>`;
    return `<div class="u-stack">
      ${UI.card({
        title: "Tax on This Invoice",
        body: `${this.docTotals([["Taxable", i.taxable], ["CGST", i.cgst], ["SGST", i.sgst], ["IGST", i.igst], ["Round off", i.round_off], ["Total", i.total]])}
          ${gstLines.length ? `<div class="table-wrap u-mt-3"><table class="data-table"><thead><tr><th>Line</th><th class="num">Invoice rate</th><th class="num">Order rate</th><th class="num">Expected CGST</th><th class="num">Charged CGST</th><th class="num">Expected SGST</th><th class="num">Charged SGST</th><th class="num">Expected IGST</th><th class="num">Charged IGST</th></tr></thead><tbody>
            ${gstLines.map((match) => {
              const line = (i.lines || []).find((ln) => ln.line_no === match.line_no) || {};
              const gst = match.gst;
              return `<tr><td>${this.esc(line.name || `Line ${match.line_no}`)}</td><td class="num">${this.rate(gst.invoice_rate)}</td><td class="num">${this.rate(gst.order_rate)}</td>
                <td class="num">${UI.money(gst.expected.cgst, true)}</td><td class="num">${charged(gst.expected.cgst, gst.charged.cgst)}</td>
                <td class="num">${UI.money(gst.expected.sgst, true)}</td><td class="num">${charged(gst.expected.sgst, gst.charged.sgst)}</td>
                <td class="num">${UI.money(gst.expected.igst, true)}</td><td class="num">${charged(gst.expected.igst, gst.charged.igst)}</td></tr>`;
            }).join("")}</tbody></table></div>
            `
          : `<p class="help">No line-by-line GST check was recorded for this invoice${i.kind === "non_po" ? "; a bill without an order carries the GST its lines state" : ""}.</p>`}
          ${i.tolerance_version ? `<p class="help">Judged under tolerance version ${this.esc(i.tolerance_version)}${i.match_rules != null ? ` and match rules ${this.esc(i.match_rules)}` : ""}.</p>` : ""}`,
      })}
      <div id="invTds"></div>
    </div>`;
  },

  /** The supplier's documents: the evidence on this invoice, shown beside the list when the API gives the file. */
  documentTab(i) {
    const documents = i.documents || [];
    return documents.length ? `<ul class="u-plain-list u-text-sm">${documents.map((doc) =>
      `<li><button type="button" class="btn btn-sm" data-finance-file="${this.esc(doc.document_id)}"
        data-filename="${this.esc(doc.filename)}"><i class="ti ti-download" aria-hidden="true"></i>
        ${this.esc(doc.filename)}</button></li>`).join("")}</ul>` : UI.recordEmpty("No supplier document on file.");
  },

  /** History: where this invoice sits in the order's chain, and who did what to it. */
  showInvoiceAdvice(diagnosis, id, container) {
    const field = (name) => container.querySelector("#" + name);
    const box = field("invAdvice");
    if (!box || !diagnosis) return;
    const canQuery = this.canMatch() || Auth.can("invoice.approve");
    const body = `${canQuery ? `<details><summary>Draft a query to the supplier</summary><form id="invoiceQueryForm" class="u-stack u-mt-2">
        <label class="field">Subject<input id="invQSubject" value="${this.esc((diagnosis.vendor_email || {}).subject || diagnosis.vendor_subject || "")}" required></label>
        <label class="field">Message<textarea id="invQBody" rows="6" required>${this.esc((diagnosis.vendor_email || {}).body || diagnosis.vendor_body || "")}</textarea></label>
        ${UI.formActions({ primary: `<button type="submit" class="btn btn-sm" id="invQSend">Send query to supplier</button>` })}
        <div id="invQNote" class="text-sm" role="status"></div>
      </form></details>` : `<p class="help">Only AP or an invoice approver sends a supplier query; your role can read the diagnosis.</p>`}`;
    box.innerHTML = UI.insight({ summary: diagnosis.explanation, details: body, recommendation: true });
    const form = field("invoiceQueryForm");
    if (form) form.addEventListener("submit", (event) => {
      event.preventDefault();
      const out = field("invQNote");
      this.busy(field("invQSend"), async () => {
        try {
          const res = await API.postJSON(`/api/invoices/${encodeURIComponent(id)}/query`, {
            subject: field("invQSubject").value,
            body: field("invQBody").value,
          });
          if (res.ok) UI.actionToast({ number: id, outcome: "supplier query sent",
            next: { message: "Sent to " + res.data.to }, href: `#/invoices/${encodeURIComponent(id)}` });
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
      box.innerHTML = UI.card({ title: "Tax at Source to Confirm", body: `<div class="table-wrap"><table class="data-table"><thead><tr><th>Section</th><th>Base</th><th>Rate</th><th>Amount</th><th>Basis</th></tr></thead><tbody>
        ${rows.map((row) => `<tr><td>${this.esc(row.section)}<div class="cell-muted text-xs">${this.esc(row.section_code)}</div></td><td>${UI.money(row.base, true)}</td><td>${this.rate(row.rate)}</td><td>${UI.money(row.amount, true)}</td><td class="cell-muted text-xs">${this.esc(row.words)}</td></tr>`).join("")}
      </tbody></table></div><p class="help"><a href="#/payments?tab=tds">Confirm TDS in Payments</a></p>` });
      UI.enhanceTables(box);
    } catch { if (document.body.contains(box)) box.innerHTML = `<p class="help">TDS could not load. Reload the page.</p>`; }
  },

  async loadInvoiceTrace(container, id) {
    const box = document.getElementById("invoiceTrace");
    if (!box) return;
    try {
      const trace = await API.getJSON(`/api/trace/${encodeURIComponent(id)}`);
      if (!document.body.contains(box)) return;
      const entries = trace.stages.flatMap((stage) => [
        ...stage.items.map((item) => `<li class="trace-entry is-done"><span class="trace-dot" aria-hidden="true"></span><div class="trace-body">
          <div class="trace-who">${TrackView.number(item)}</div>
          <div class="trace-role">${this.esc(stage.title)}${item.date ? ` · ${UI.date(item.date)}` : ""}</div>
          ${item.status ? `<div class="trace-what">${TrackView.status(item.status)}</div>` : ""}
        </div></li>`),
        ...(stage.restricted ? [`<li class="trace-entry"><span class="trace-dot" aria-hidden="true"></span>
          <div class="trace-body"><div class="trace-who">Restricted</div><div class="trace-role">${this.esc(stage.title)}</div></div></li>`] : []),
      ]);
      box.innerHTML = `<aside class="trace-aside" aria-label="Order trace"><div class="trace-aside-head"><h2>Order Trace</h2>${TrackView.link(id)}</div>
        ${entries.length ? `<ol class="trace-list">${entries.join("")}</ol>` : `<div class="state is-compact"><p class="state-text">No linked order, receipt or payment was found for this document.</p></div>`}</aside>`;
    } catch {
      if (document.body.contains(box)) box.innerHTML = UI.card({ title: "Order Trace", body: `<p class="help">The linked order trace is not available for this invoice.</p>` });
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
      box.innerHTML = `<aside class="trace-aside" aria-label="Invoice audit"><div class="trace-aside-head"><h2>Audit History</h2></div>
        ${rows.length ? `<ol class="trace-list">${rows.map((row) => `<li class="trace-entry is-done"><span class="trace-dot" aria-hidden="true"></span><div class="trace-body">
          <div class="trace-who">${this.esc(actionWords(row.action))}</div><div class="trace-role">${UI.date(row.at)} · ${this.esc(UI.actor(row))}</div>
          ${row.reason ? `<div class="trace-what">${this.esc(row.reason)}</div>` : ""}
          ${row.rule_version ? `<div class="trace-role">Rule ${this.esc(row.rule_version)}</div>` : ""}
          ${row.before || row.after ? `<details><summary class="text-xs">Changed values</summary><pre class="trace-diff">${this.esc(JSON.stringify({ before: row.before, after: row.after }, null, 2))}</pre></details>` : ""}
        </div></li>`).join("")}</ol>` : `<div class="state is-compact"><p class="state-text">No audit entries yet.</p></div>`}</aside>`;
    } catch { if (box.isConnected) box.innerHTML = UI.errorState({ title: "Audit entries could not load", compact: true }); }
  },
};
