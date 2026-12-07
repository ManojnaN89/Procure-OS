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
  dateField({ label, id, name = id, value, optional = false, min, max, cls = "" }) {
    const field = UI.filterDateField({ label, name, value });
    return field.replace("<input ", `<input${id ? ` id="${escapeHtml(id)}"` : ""}${cls ? ` class="${escapeHtml(cls)}"` : ""} ${min ? `data-min-date="${escapeHtml(min)}" ` : ""}${max ? `data-max-date="${escapeHtml(max)}" ` : ""}`)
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
    const normalize = (text) => text.trim().toLowerCase();
    const selectSupplier = (value) => {
      const error = input.value && !value ? "Choose a supplier from the list." : "";
      input.setCustomValidity(error);
      if (input.dataset.fieldError) UI.fieldError(input, error);
      const changed = select.value !== value;
      select.value = value;
      if (changed) select.dispatchEvent(new Event("change", { bubbles: true }));
    };
    const picker = UI.bindTypeAhead(input, list, () => options.map((option) => ({
      label: labels.get(option.value), detail: option.value, value: option.value,
      search: `${labels.get(option.value)} ${option.value}`,
    })), { onChoose: ({ value }) => selectSupplier(value) });
    input.addEventListener("input", () => {
      const query = normalize(input.value);
      const matches = options.filter(({ value, text }) =>
        [value, text, labels.get(value)].some((candidate) => normalize(candidate) === query));
      const value = matches.length === 1 ? matches[0].value : "";
      if (value) {
        input.value = labels.get(value);
        picker.close();
      }
      selectSupplier(value);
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
    const { minDate: min, maxDate: max } = input.dataset;
    const message = !date && (text || input.required) ? "Use a date like 1 Dec 2026."
      : date && max && date > max ? `Choose ${UI.filterDateText(max)} or earlier.`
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
    gstin_missing: "GSTIN missing",
    tax_not_allowed: "GST charged by a supplier who cannot",
    tax_head: "The tax split does not match the place of supply",
    gst_mismatch: "The GST rate or split does not match the order",
    arithmetic_mismatch: "The invoice does not add up",
  },

  canBook() { return Auth.can("invoice.book"); },
  canMatch() { return Auth.can("invoice.match"); },
  canView() { return Auth.can("invoice.view", "invoice.book", "invoice.match", "invoice.approve", "audit.view"); },
  docNo(value) { return UI.documentNumber(value); },
  orderLink(no, showType = false) {
    return UI.documentNumber(no, { showType, href: Auth.can("po.create", "po.approve", "po.send", "grn.create", "invoice.view", "audit.view")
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
    UI.loadStyles("/css/record-page.css");
    const draft = Router.context?.params?.draft;
    if (draft) return this.renderDraftPage(container, draft);
    if (params && params.id === "new") return this.renderEntry(container, params.po);
    if (params && params.id) return this.renderDetail(container, params.id);
    return this.renderList(container);
  },

  /** The list views, and which server rows each one shows. `data-s` is what the tests and scripts click. */
  VIEWS: {
    all: { label: "All", rows: () => true, empty: "No invoices" },
    needs_ap: {
      label: "Open",
      rows: (r) => r.status === "blocked" || InvoicesView.VIEWS.to_check.rows(r),
      empty: "No invoices waiting for you",
    },
    to_check: {
      label: "To check",
      rows: (r) => r.to_check ?? ["received", "matched", "awaiting_authorisation", "awaiting_approval"].includes(r.status),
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
      label: "Matched, ready to pay",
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

  INBOX_TABS: ["all", "needs_ap", "to_check", "blocked", "approved"],

  async renderList(container) {
    const params = Router.context?.params;
    const requested = params?.filter || params?.tab;
    const tabs = [...this.INBOX_TABS];
    if (requested && Object.hasOwn(this.VIEWS, requested) && !tabs.includes(requested)) tabs.push(requested);
    let selectedView = tabs.includes(requested) ? requested : "all";
    container.innerHTML = `
      <div class="page-header"><h1>${this.pluralLabel("invoice", "Invoices")}</h1></div>
      ${this.canBook() ? this.uploadBar() : '<p class="help">Only AP enters an invoice</p>'}
      <div class="buying-list-tools">
        <div id="invFilter">
          ${UI.filterChips({ label: "Invoice views", items: tabs.map((key) => ({ key, label: this.VIEWS[key].label, count: 0, active: key === selectedView })) })}
        </div>
        <div class="table-toolbar">
        ${Auth.can("invoice.approve", "invoice.match") ? '<label class="check-field"><input type="checkbox" data-invoice-mine> Mine</label>' : ""}
        <label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search invoices</span>
          <input type="search" placeholder="Invoice or supplier" id="listSearch" data-invoice-search></label>
        </div>
      </div>
      <div id="tableWrap" class="card u-mt-3" data-suite-list>${UI.loadingState(4, "Loading invoices")}</div>
      <div id="claimWrap"></div>`;
    this.bindUpload(container);
    this.paintClaims();
    let register;
    let drafts = [];
    let draftsError;
    let turn = 0;
    let table;
    const search = container.querySelector("[data-invoice-search]");
    const onlyMine = container.querySelector("[data-invoice-mine]");
    const filter = container.querySelector("#invFilter");
    filter.querySelectorAll("[data-filter-key]").forEach((button) => { button.dataset.s = button.dataset.filterKey; });
    let assigned;
    if (onlyMine) onlyMine.checked = Router.context?.params?.mine === "true";
    search.value = Router.context?.params?.search || "";
    UI.bindSearch(search, (query) => {
      Router.rememberFilters({ search: query || null });
      table?.search(query);
    });
    const load = async (viewKey) => {
      const wrap = document.getElementById("tableWrap");
      if (!wrap) return;
      const view = this.VIEWS[viewKey] || this.VIEWS.all;
      const current = ++turn;
      if (!register) wrap.innerHTML = UI.loadingState(4, "Loading invoices");
      try {
        // one read of the register; the views group it (the server works out each held invoice's next step)
        if (!register) {
          const [invoices, draftRows] = await Promise.all([
            API.getJSON("/api/invoices"),
            Auth.can("invoice.view", "invoice.book") ? API.getJSON("/api/invoice-drafts").catch((error) => {
              draftsError = error;
              return [];
            }) : [],
          ]);
          register = invoices;
          drafts = draftRows;
        }
        if (onlyMine?.checked && !assigned) {
          const queue = await DashKit.approvals(API);
          if (!wrap.isConnected || turn !== current) return;
          assigned = new Set(queue.items.filter((item) => item.link?.startsWith("#/invoices/")).map((item) => item.record));
          if (queue.error && !assigned.size) throw queue.error;
        }
        if (!wrap.isConnected || turn !== current) return;
        const rows = onlyMine?.checked ? register.filter((row) => assigned.has(row.id)) : register;
        this.paintCounts(rows, filter, onlyMine?.checked ? 0 : drafts.length);
        const mine = rows.filter(view.rows);
        const showDrafts = !onlyMine?.checked && ["to_check", "all"].includes(viewKey);
        const draftRows = showDrafts ? drafts.map((draft) => this.draftInboxRow(draft)) : [];
        const limitNote = rows.length === 500
          ? `<div class="card-foot cell-muted">First 500 records</div>`
          : "";
        wrap.innerHTML = UI.dataTable({
          label: "Invoices", open: true, minWidth: 1000, empty: view.empty,
          columns: [
            { key: "supplier", label: `${this.supplierWord()} and invoice` },
            { key: "orders", label: "Order and receipt" }, { key: "received", label: "Received", width: 104 },
            { key: "date", label: "Invoice date", width: 108 }, { key: "due", label: "Due date", width: 104 },
            { key: "status", label: "Match", width: 190 }, { key: "owner", label: "Owner", width: 100 }, { key: "total", label: "Amount", numeric: true, width: 118 },
          ],
          rows: [...draftRows, ...mine.map((r) => this.listRow(r))],
        }) + limitNote + (showDrafts && draftsError ? UI.recordEmpty("Invoice drafts could not load.") : "");
        table = UI.bindTable(wrap, {
          onOpen: (key) => {
            location.hash = key.startsWith("draft:") ? this.draftHref(key.slice(6)) : `#/invoices/${encodeURIComponent(key)}`;
          },
        });
        wrap.querySelectorAll("[data-row-key]").forEach((row) => { row.dataset.id = row.dataset.rowKey; });
        table.search(search.value);
      } catch (error) {
        register = null;
        if (wrap.isConnected && turn === current) wrap.innerHTML = error.status === 403
          ? UI.noAccess({ what: "invoices", error }) : UI.errorState({ title: "Invoices could not load", text: "Reload the page to try again." });
      }
    };
    UI.bindFilterChips(filter, (key) => {
      selectedView = key;
      Router.rememberFilters({ filter: key === "all" ? null : key, tab: null });
      return load(key);
    });
    onlyMine?.addEventListener("change", () => {
      Router.rememberFilters({ mine: onlyMine.checked ? "true" : null });
      load(selectedView);
    });
    await load(selectedView);
  },

  draftHref(id) {
    return `#/invoices?tab=drafts&draft=${encodeURIComponent(id)}`;
  },

  draftInboxRow(draft) {
    return {
      key: `draft:${draft.id}`, values: { supplier: draft.supplier || draft.filename, date: draft.date,
        received: draft.received_on, total: draft.total, status: "Check what was read", owner: draft.owner || "Accounts payable" },
      cells: {
        supplier: UI.recordButton(draft.supplier || draft.filename || "Invoice draft") +
          `<div class="cell-muted">${this.esc(draft.number || draft.filename || "")}</div>`,
        orders: "—", received: UI.date(draft.received_on || draft.created_at), date: UI.date(draft.date),
        due: '<span class="cell-muted">Set when booked</span>', // the payment terms give the due date once the invoice is booked
        status: UI.statusChip("Check what was read", draft.problems?.length ? "blocked" : "draft"),
        owner: this.esc(draft.owner || "Accounts payable"), total: UI.money(draft.total, true),
      },
    };
  },

  listRow(r) {
    const kind = r.kind === "non_po" ? "Without an order" : this.TYPE[r.type];
    const cause = r.status === "blocked" ? r.block_why?.cause : "";
    return {
      key: r.id,
      values: { supplier: r.supplier, date: r.date, due: r.due_date, received: r.received_on,
        orders: (r.orders || []).join(" "), total: r.total, status: cause || r.status,
        owner: r.owner || (r.to_check ? "Accounts payable" : "") },
      cells: {
        supplier: UI.recordButton(r.supplier && r.supplier !== r.supplier_code ? r.supplier : this.supplierWord(), r.supplier_code) +
          `<div class="cell-muted">${this.docNo(r.id)} · ${this.esc(r.number)}${kind && kind !== "Invoice" ? ` · ${this.esc(kind)}` : ""}</div>
          <div class="cell-muted">${this.esc(this.invoiceSource(r))}</div>`,
        orders: (r.orders || []).map((no) => this.orderLink(no, false)).join("<br>") +
          `<div class="cell-muted">${(r.receipts || []).map((no) => UI.documentNumber(no, { showType: false })).join(" · ") ||
            (r.orders?.length ? "No data yet" : "Without an order")}</div>`,
        received: r.received_on ? UI.date(r.received_on) : '<span class="cell-muted">Not recorded</span>',
        date: UI.date(r.date), due: r.due_date ? UI.date(r.due_date) : '<span class="cell-muted">Not set yet</span>', total: `<span class="u-nowrap">${UI.money(r.total, true)}</span>`,
        owner: this.esc(r.owner || (r.to_check ? "Accounts payable" : "Unassigned")),
        status: this.recordStatus(r) + (r.next_action ? `<div class="cell-muted why-summary">${UI.documentText([cause, r.next_action].filter(Boolean).join(" · "))}</div>` : ""),
      },
    };
  },

  recordStatus(invoice) {
    const cause = invoice.status === "blocked" ? invoice.block_why?.cause : "";
    return UI.statusChip(cause ? `Blocked: ${cause.toLowerCase()}` : this.STATUS[invoice.status] || Terms.plain(invoice.status),
      invoice.status === "blocked" ? "blocked" : "draft");
  },

  invoiceSource(invoice) {
    const source = { manual: "Entered manually", upload: "Uploaded document", email: "Email", portal: "Supplier portal" };
    const channel = source[invoice.channel] || (invoice.channel ? Terms.plain(invoice.channel) : "");
    return [channel, invoice.from_qr ? "E-invoice QR" : ""].filter(Boolean).join(" · ") || "No data yet";
  },

  paintCounts(rows, filter, drafts = 0) {
    Object.entries(this.VIEWS).forEach(([key, view]) => {
      const count = filter.querySelector(`[data-s="${key}"] span`);
      if (!count) return;
      const n = rows.filter(view.rows).length + (["to_check", "all"].includes(key) ? drafts : 0);
      count.textContent = String(n);
      count.hidden = !n;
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

  uploadBar() {
    return `<div class="card card-body rec-upload u-mb-3" data-invoice-drop>
      <span>Drop invoice PDFs or photos here</span>
      <button type="button" class="btn btn-sm" id="uploadInvoice"><i class="ti ti-upload" aria-hidden="true"></i>Upload invoices</button>
      <a class="btn btn-sm" id="newInvoice" href="#/invoices/new">Enter manually</a>
      <input type="file" multiple id="invFile" accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp" class="sr-only" aria-label="Invoice documents" tabindex="-1">
      <span id="invUploadResult" role="status"></span>
    </div>`;
  },

  bindUpload(container) {
    const target = container.querySelector("[data-invoice-drop]");
    if (!target) return;
    const file = target.querySelector("#invFile");
    const choose = target.querySelector("#uploadInvoice");
    const status = target.querySelector("#invUploadResult");
    let reading = false;
    const upload = async (files) => {
      if (reading || !files.length) return;
      reading = true;
      const stop = UI.uploadProgress(files, { inputs: [file], buttons: [choose] });
      let first;
      try {
        for (const picked of files) {
          if (!target.isConnected) return;
          status.textContent = `Reading ${picked.name}…`;
          const form = new FormData();
          form.append("file", picked);
          let result;
          try { result = await API.postForm("/api/invoice-drafts/upload", form); }
          catch { result = { ok: false, data: { detail: "Could not reach the server. Try again." } }; }
          const invoice = result.ok && result.data.invoice;
          const href = invoice ? `#/invoices/${encodeURIComponent(invoice)}` : result.ok ? this.draftHref(result.data.id) : "";
          if (result.ok && !invoice) first ??= href;
          const message = invoice ? "Already entered" : result.ok ? "Ready to check" :
            result.data.detail || "The invoice could not be uploaded.";
          UI.toast(`${picked.name} · ${message}`, result.ok ? "success" : "warning", href);
          status.textContent = message;
        }
        if (first && target.isConnected) location.hash = first;
      } finally {
        reading = false;
        stop();
        file.value = "";
      }
    };
    choose.onclick = () => file.click();
    file.onchange = () => { void upload([...file.files]); };
    target.ondragover = (event) => { event.preventDefault(); };
    target.ondrop = (event) => { event.preventDefault(); void upload([...event.dataTransfer.files]); };
  },

  async renderDraftPage(container, id) {
    const turn = Router.turn;
    container.innerHTML = `${UI.backLink("#/invoices", "Invoices")}<div class="rec-page">
      <header class="card rec-head"><div class="rec-head-title"><h1>Check what was read</h1></div></header>
      <div class="rec-division"><div class="rec-draft-preview" data-invoice-source></div><div data-invoice-review></div></div>
    </div>`;
    const review = container.querySelector("[data-invoice-review]");
    const current = () => review.isConnected && Router.turn === turn;
    await this.reviewDraft(id, review, container.querySelector("[data-invoice-source]"), {
      current, onDismiss: () => { if (current()) location.hash = "#/invoices"; },
    });
  },

  draftFields(form) {
    return [...form.querySelectorAll("input[id], select[id], input[data-pos]")].filter((field) => field.id !== "drSupplierPick");
  },

  entryPrice(value) {
    return value == null || value === "" ? "" : UI.money(value, true).replace(/[₹,]/g, "").replace("−", "-");
  },

  enteredPrice(input) {
    return input.value === input.defaultValue ? input.dataset.exactPrice : input.value;
  },

  async reviewDraft(id, box, preview, { current, onDismiss }) {
    box.innerHTML = UI.skeletonRows(4, "Loading invoice fields");
    preview.innerHTML = UI.skeletonRows(4, "Loading the source document");
    let draft;
    try { draft = await API.getJSON(`/api/invoice-drafts/${encodeURIComponent(id)}`); }
    catch {
      if (!current()) return;
      box.innerHTML = UI.errorState({ title: "The draft could not be opened" });
      preview.innerHTML = UI.recordEmpty("Source document unavailable.");
      return;
    }
    let suppliers = [];
    try { suppliers = await API.getJSON("/api/vendors?status=active"); } catch { /* the code stays editable below */ }
    if (!current()) return;
    const supplierOptions = suppliers.map((s) => `<option value="${this.esc(s.code || s.id)}"${(s.code || s.id) === draft.supplier_code ? " selected" : ""}>${this.esc(s.name || s.legal_name || s.id)}</option>`).join("");
    const fileId = draft.document_id;
    const fileTitle = draft.filename || "Invoice document";
    preview.innerHTML = fileId ? UI.card({
      title: "Supplier document", sub: this.esc(fileTitle),
      actions: `<button type="button" class="btn btn-sm" data-finance-file="${this.esc(fileId)}" data-filename="${this.esc(fileTitle)}">Download</button>`,
      body: '<div data-draft-file>Loading document…</div>',
    }) : UI.card({ title: "Supplier document", body: UI.recordEmpty("No source file is attached to this draft.") });
    const readSource = draft.path === "qr" ? "Read from QR" : draft.read_by === "text" ? "Read from document text"
      : draft.path === "model" ? "Read by the assistant" : "Manual check";
    const confidence = draft.confidence == null ? "Reading confidence unavailable"
      : `Reading confidence ${new Intl.NumberFormat("en-IN", { style: "percent" }).format(draft.confidence)}`;
    const checks = draft.checks || {};
    const problems = [...new Set([...(draft.problems || []), ...Object.values(checks)])];
    const chip = (value, key, fallback) => {
      const why = checks[key] || (value == null || value === "" ? fallback || "No value was read from the document."
        : !draft.read_by && problems.length && draft.path !== "qr" ? "Check this value against the source document." : "");
      return `<span class="draft-source" data-draft-source>${UI.statusChip(why ? "Check" : "Found", why ? "blocked" : "draft")}
        ${why ? `<span class="cell-muted">${this.esc(why)}</span>` : ""}</span>`;
    };
    const input = (label, id, value, source, options = "") => `<div data-draft-field>
      <label class="field">${label}<input id="${id}" value="${this.esc(value || "")}" ${options}></label>${source}</div>`;
    const readonly = (label, value, key, fallback) => `<div data-draft-field><strong>${label}</strong>
      <div>${this.esc(value ?? "—")}</div>${chip(value, key, fallback)}</div>`;
    const header = `<div class="form-grid">
      <div data-draft-field><label class="field">${this.supplierWord()}<select id="drSupplier" required><option value="">Choose a supplier</option>${supplierOptions}
        ${draft.supplier_code && !suppliers.some((s) => (s.code || s.id) === draft.supplier_code) ? `<option value="${this.esc(draft.supplier_code)}" selected>${this.esc(draft.supplier || "Supplier on file")}</option>` : ""}</select></label>
        ${chip(draft.supplier_code, "supplier_name", "Choose the supplier shown on the document.")}</div>
      ${input("Supplier's invoice number", "drNumber", draft.number, chip(draft.number, "invoice_number"), "required")}
      <div data-draft-field>${FinanceDisplay.dateField({ label: "Invoice date", id: "drDate", value: draft.date })}${chip(draft.date, "invoice_date")}</div>
      <div data-draft-field><label class="field">Document type<select id="drType">
        ${Object.entries(this.TYPE).map(([key, label]) => `<option value="${key}"${draft.type === key ? " selected" : ""}>${label}</option>`).join("")}
        </select></label>${chip(draft.type, "document_type")}</div>
      ${readonly("Supplier GSTIN", draft.supplier_gstin, "supplier_gstin")}
      ${readonly("Buyer GSTIN", draft.buyer_gstin, "buyer_gstin")}
      ${draft.irn || checks.irn ? readonly("Invoice reference number (IRN)", draft.irn, "irn") : ""}
      ${draft.eway_bill || checks.eway_bill ? readonly("E-way bill", draft.eway_bill, "eway_bill") : ""}
      ${input("Original invoice for a credit or debit note", "drRef", draft.ref_invoice_no,
        draft.ref_invoice_no || checks.ref_invoice_no ? chip(draft.ref_invoice_no, "ref_invoice_no") : "")}
      ${input("Duplicate review reason, if needed", "drDuplicate", draft.not_duplicate_reason, "")}
      ${draft.lines?.some((line) => line.po_no) ? '<label class="field">Linked goods receipts<input readonly value="—" data-draft-receipt></label>' : ""}
    </div>`;
    const fieldCell = (line, pos, key, label, cls, value, extra = "") => `<td><input class="${cls}" data-pos="${pos}"
      type="number" min="0" step="any" aria-label="Line ${pos + 1} ${label}" value="${this.esc(value ?? "")}" ${extra}>
      ${chip(line[key], `lines[${pos}].${key}`)}</td>`;
    const lines = draft.lines?.length ? `<div class="table-wrap"><table class="data-table" aria-label="Read invoice lines">
      <thead><tr><th>Order line</th><th>Description</th><th>Quantity</th><th>Unit price</th><th>Taxable</th><th>GST %</th></tr></thead>
      <tbody>${draft.lines.map((line, pos) => `<tr>
        <td>${line.po_no ? `${this.docNo(line.po_no)} / ${this.esc(line.po_line_no)}` : "Without an order"}
          ${chip(line.po_no, `lines[${pos}].po_no`, "No order line was linked.")}</td>
        <td>${line.po_no ? this.esc(line.description || "") : `<input class="dr-desc" data-pos="${pos}"
          aria-label="Line ${pos + 1} description" value="${this.esc(line.description || "")}">`}
          ${chip(line.description, `lines[${pos}].description`)}</td>
        ${fieldCell(line, pos, "qty", "quantity", "dr-qty", line.qty)}
        ${fieldCell(line, pos, "unit_price", "unit price", "dr-price", this.entryPrice(line.unit_price),
          `data-exact-price="${this.esc(line.unit_price ?? "")}"`)}
        <td class="num">${UI.money(line.taxable, true)}${chip(line.taxable, `lines[${pos}].taxable`)}</td>
        ${fieldCell(line, pos, "gst_rate", "GST rate", "dr-gst", line.gst_rate)}</tr>`).join("")}
      </tbody></table></div>` : UI.recordEmpty("No lines were read. Use manual entry if you cannot complete this draft.");
    const taxFields = [["Taxable", "taxable", "taxable_total"], ["CGST", "cgst"], ["SGST", "sgst"], ["IGST", "igst"], ["Total", "total"]];
    const tax = UI.facts(taxFields.map(([label, key, source]) => [label,
      `${UI.money(draft[key], true)} ${chip(draft[key], source || key)}`]));
    const warnings = problems.length ? UI.callout("warning", "Check against the document",
      `<ul class="u-list">${problems.map((problem) => `<li>${this.esc(problem)}</li>`).join("")}</ul>`) : "";
    const editable = this.canBook() && ["pending", "needs_person"].includes(draft.status);
    const checkForm = `<form id="draftReviewForm" class="u-stack">
      <p class="cell-muted u-m-0">${readSource} · ${confidence}</p>
      ${warnings}
      ${UI.tabs("draftTabs", [
        { key: "header", label: "Header", html: header },
        { key: "lines", label: "Lines", count: draft.lines?.length, html: lines },
        { key: "tax", label: "Totals & tax", html: tax },
      ], "header")}
      ${editable ? UI.formActions({ primary: '<button type="submit" class="btn btn-primary" id="draftConfirm">Enter invoice</button>',
        secondary: '<button type="button" class="btn" id="draftDismiss">Dismiss draft</button>' }) : ""}
      ${draft.invoice ? `<p>${UI.documentNumber(draft.invoice, { href: `#/invoices/${encodeURIComponent(draft.invoice)}` })}</p>` : ""}
      <div id="draftReviewNote" class="field-error text-sm" role="status"></div>
    </form>`;
    const heading = preview.closest(".rec-page")?.querySelector("h1");
    if (heading && draft.supplier) heading.textContent = `Invoice from ${draft.supplier}`;
    box.innerHTML = UI.card({
      title: "Check what was read",
      sub: `${this.esc(draft.filename || "Invoice draft")} · ${UI.date(draft.received_on)}`,
      body: checkForm,
    });
    FinanceDisplay.bindDownloads(preview, "#/invoices?tab=drafts");
    if (fileId) void FinanceDisplay.previewDocument(preview.querySelector("[data-draft-file]"), fileId, fileTitle);
    const reviewForm = box.querySelector("#draftReviewForm");
    if (!editable) {
      reviewForm.querySelectorAll("input, select").forEach((field) => { field.disabled = true; });
      return;
    }
    this.draftFields(box).forEach((field) => {
      const source = field.closest("td, [data-draft-field]")?.querySelector("[data-draft-source]");
      const readValue = field.value;
      const readChip = source?.innerHTML;
      const showSource = () => {
        if (source) source.innerHTML = field.value === readValue ? readChip : UI.statusChip("Edited", "info");
      };
      if (source) {
        field.addEventListener("input", showSource);
        field.addEventListener("change", showSource);
        showSource();
      }
    });
    FinanceDisplay.picker(box.querySelector("#drSupplier"));
    const draftSupplier = box.querySelector("#drSupplier");
    const drawReceipts = async () => {
      const field = box.querySelector("[data-draft-receipt]");
      if (!field) return;
      const supplier = draftSupplier.value;
      field.value = "No data yet";
      if (!supplier || !draft.lines?.some((line) => line.po_no)) return;
      const ready = await API.getJSON(`/api/invoicing/ready?supplier=${encodeURIComponent(supplier)}`).catch(() => []);
      if (!current() || supplier !== draftSupplier.value) return;
      const receipts = [...new Set(ready.filter((row) => draft.lines.some((line) => line.po_no === row.po_no &&
        Number(line.po_line_no) === row.line_no)).flatMap((row) => row.receipts || []))];
      field.value = receipts.join(", ") || "No data yet";
    };
    draftSupplier.addEventListener("change", drawReceipts);
    void drawReceipts();
    box.querySelector("#draftDismiss").addEventListener("click", (event) => {
      const button = event.currentTarget;
      void this.busy(button, async () => {
        if (!await UI.confirmAction({ title: "Remove this file from To check?", message: fileTitle, danger: true })) return;
        const note = box.querySelector("#draftReviewNote");
        try {
          const res = await API.postJSON(`/api/invoice-drafts/${encodeURIComponent(id)}/dismiss`, {});
          if (!res.ok) throw new Error(res.data.detail || "The draft was not dismissed.");
          UI.actionToast({ outcome: "Invoice draft dismissed", detail: fileTitle,
            next: { message: "Removed from To check" }, href: "#/invoices" });
          onDismiss();
        } catch (error) { note.textContent = error.message || "The draft was not dismissed."; }
      });
    });
    reviewForm.addEventListener("invalid", (event) => UI.showTabOf(event.target), true);
    reviewForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const note = document.getElementById("draftReviewNote");
      const date = FinanceDisplay.readDate(document.getElementById("drDate"));
      if (!date) {
        const dateField = box.querySelector("#drDate");
        UI.showTabOf(dateField);
        dateField.reportValidity();
        return;
      }
      const lines = {};
      box.querySelectorAll(".dr-qty").forEach((input) => {
        const pos = input.dataset.pos;
        lines[pos] = {
          qty: input.value,
          unit_price: this.enteredPrice(box.querySelector(`.dr-price[data-pos="${pos}"]`)),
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
          if (!await UI.confirmAction({ title: `Enter invoice ${edits.invoice_number}?`,
            message: "The invoice will be entered and checked using the values shown here." }) || !current()) return;
          const res = await API.postJSON(`/api/invoice-drafts/${encodeURIComponent(id)}/confirm`, { edits });
          if (res.ok) { this.entered(res.data); return; }
          note.textContent = res.data.detail || "The invoice was not entered.";
        } catch { note.textContent = "The invoice could not be entered. Check your connection and try again."; }
      });
    });
    UI.enhanceTables(box);
    UI.enhanceTables(preview);
  },

  async renderEntry(container, po) {
    if (!this.canBook()) {
      // the two sections of the entry page stay; only the person who may enter an invoice gets the forms
      container.innerHTML = `
        <div class="page-header">${UI.backLink("#/invoices", this.pluralLabel("invoice", "Invoices"))}<h1>Enter an invoice</h1></div>
        ${UI.card({ title: "Invoice basis", body: `<p class="help">Only AP enters an invoice</p>` })}
        <div id="entryBox">${UI.card({ title: "Invoice Details", body: `<p class="help">Only AP enters an invoice</p>` })}</div>`;
      return;
    }
    container.innerHTML = `
      <div class="page-header">${UI.backLink("#/invoices", this.pluralLabel("invoice", "Invoices"))}<h1>Enter an invoice</h1></div>
      ${UI.card({
        title: "Invoice basis",
        body: `<label class="field">Invoice basis<select id="invKind"><option value="po">A purchase order</option><option value="non_po">No purchase order: a bill under an approved category</option></select></label>`,
      })}
      <div id="entryBox">${UI.loadingState(4, "Loading invoice entry")}</div>`;
    document.getElementById("invKind").addEventListener("change", (event) => {
      if (event.target.value === "non_po") this.renderBillEntry(container);
      else this.renderOrderEntry(container, po);
    });
    await this.renderOrderEntry(container, po);
  },

  async renderOrderEntry(container, po) {
    const box = container.querySelector("#entryBox");
    if (!box) return;
    let ready = [];
    try { ready = await API.getJSON("/api/invoicing/ready"); }
    catch { box.innerHTML = UI.errorState({ title: "Invoiceable lines could not load", text: "Reload the page; if it still fails, tell your administrator." }); return; }
    if (!box.isConnected || container.querySelector("#invKind")?.value !== "po") return;
    if (po) ready = ready.filter((line) => line.po_no === po);
    const suppliers = [...new Map(ready.map((row) => [row.supplier_code, row.supplier])).entries()];
    if (!suppliers.length) {
      box.innerHTML = UI.emptyState({ title: "Nothing is waiting to be invoiced", text: "Goods must be accepted, or a service line must be on an issued order, before its invoice can be entered.", icon: "ti-file-invoice" });
      return;
    }
    box.innerHTML = `<div class="doc-layout"><div class="doc-main">${UI.card({
      title: "Invoice details",
      body: `<form id="orderInvoiceForm" class="u-stack">
        <div class="form-grid">
          <label>${this.supplierWord()}<select id="invSupplier">${suppliers.map(([code, name]) => `<option value="${this.esc(code)}">${this.esc(name)}</option>`).join("")}</select></label>
          <label>Purchase order<select id="invOrder"></select></label>
          <label>Goods receipt<select id="invReceipt" aria-describedby="invReceiptHelp"></select>
            <span id="invReceiptHelp" class="cell-muted">Filters order items by receipt.</span></label>
          <label>Supplier's invoice number<input id="invNo" required autocomplete="off"></label>
          ${FinanceDisplay.dateField({ label: "Invoice date", id: "invDate", value: this.today(), max: this.today(), min: AppConfig.inputPolicy.earliest_invoice_date })}
          <label>IRN (e-invoice)<input id="invIrn" autocomplete="off"></label>
          <label>Place of supply<input id="invPlace" readonly aria-describedby="invPlaceHelp">
            <span id="invPlaceHelp" class="cell-muted">From the buyer GSTIN in Tax and document details.</span></label>
        </div>
        <details><summary>Tax and document details</summary><div class="form-grid u-mt-2">
          <label>Document type<select id="invType"><option value="invoice">Invoice</option><option value="credit_note">Credit note</option></select></label>
          <label>Invoice it is for (credit note)<input id="invRef" placeholder="Our invoice number"></label>
          <label>${this.supplierWord()} GSTIN<input id="invSG" autocomplete="off"></label>
          <label>Our GSTIN<input id="invBG" autocomplete="off"></label>
          <label>E-way bill number<input id="invEway" autocomplete="off"></label>
        </div></details>
        ${UI.formSection("Items", '<div id="invLines"></div>')}
        <div id="invNote" class="field-error text-sm" role="status"></div>
        <div id="orderDup" class="form-grid u-mt-2" hidden><label>Duplicate review reason<input id="orderDupReason"></label><button type="button" class="btn" id="orderDupOk">Enter with this reason</button></div>
        ${UI.formActions({ primary: '<button type="submit" class="btn btn-primary" id="invSave">Save and match</button>',
          secondary: '<a class="btn" href="#/invoices">Cancel</a>' })}
      </form>`,
    })}</div><aside class="doc-side" id="invEntryTotals">${UI.card({ title: "Totals", body: UI.recordEmpty("No data yet") })}</aside></div>`;
    const totalCard = box.querySelector("#invEntryTotals");
    const selectedLines = () => [...box.querySelectorAll("#invLines tr[data-po]:not([hidden])")].map((tr) => ({
      po_no: tr.dataset.po,
      po_line_no: Number(tr.dataset.line),
      gst_rate: tr.dataset.rate,
      qty: tr.querySelector(".il-qty").value,
      unit_price: this.enteredPrice(tr.querySelector(".il-price")),
    })).filter((line) => Number(line.qty) > 0);
    const showTotals = (preview, note = "No data yet") => {
      const warnings = (preview?.warnings || []).map((check) => {
        if (check.reason === "price_variance") return `${check.item} · Rate ${UI.wholeMoney(check.billed_price)} against ${UI.wholeMoney(check.order_price)} on the order. The difference is outside tolerance.`;
        const basis = check.reason === "service_not_confirmed" ? "confirmed and unbilled" : "accepted and unbilled";
        return `${check.item} · ${Master.qty(check.billed, check.uom)} invoiced, ${Master.qty(check.available, check.uom)} ${basis}.`;
      });
      totalCard.innerHTML = UI.card({ title: "Totals", body: preview ? this.docTotals([
        ["Taxable", preview.taxable], ["CGST", preview.cgst], ["SGST", preview.sgst], ["IGST", preview.igst],
        ["Round off", preview.round_off], ["Invoice total", preview.total],
      ]) + UI.facts([["Tax at source", "No data yet"], ["To pay", "No data yet"]]) : UI.recordEmpty(note) }) +
        (warnings.length ? UI.insight({ summary: warnings[0],
          details: warnings.slice(1).map((warning) => `<p>${UI.documentText(warning)}</p>`).join("") }) : "");
      for (const tr of box.querySelectorAll("#invLines tr[data-po]")) {
        const line = preview?.lines.find((row) => row.po_no === tr.dataset.po && String(row.line_no) === tr.dataset.line);
        tr.querySelector("[data-line-amount]").textContent = line ? UI.wholeMoney(line.taxable) : "—";
      }
    };
    let timer;
    let previewTurn = 0;
    const previewTotals = () => {
      clearTimeout(timer);
      const turn = ++previewTurn;
      const gstin = box.querySelector("#invBG").value.trim();
      const place = /^[0-9]{2}/.test(gstin) ? gstin.slice(0, 2) : "";
      const placeName = ready.find((line) => line.place_of_supply === place)?.place_of_supply_name;
      box.querySelector("#invPlace").value = place ? placeName || place : "No data yet";
      const lines = selectedLines();
      if (!lines.length || lines.some((row) => row.unit_price === "")) {
        showTotals(null);
        return;
      }
      showTotals(null, "Updating totals…");
      timer = setTimeout(async () => {
        if (!totalCard.isConnected) return;
        const query = new URLSearchParams({ supplier: box.querySelector("#invSupplier").value });
        if (place) query.set("place", place);
        lines.forEach((line) => query.append("lines", [line.po_no, line.po_line_no, line.qty, line.unit_price].join(":")));
        try {
          const preview = await API.getJSON(`/api/invoicing/preview?${query}`);
          if (totalCard.isConnected && turn === previewTurn) showTotals(preview);
        } catch {
          if (totalCard.isConnected && turn === previewTurn) showTotals(null, "Totals unavailable for these lines");
        }
      }, 250);
    };
    const paint = () => {
      const code = document.getElementById("invSupplier").value;
      const mine = ready.filter((row) => row.supplier_code === code);
      const order = document.getElementById("invOrder");
      const orders = [...new Set(mine.map((row) => row.po_no))];
      const selected = orders.includes(order.value) ? order.value : "";
      order.innerHTML = '<option value="">All eligible orders</option>' + orders.map((no) =>
        `<option value="${this.esc(no)}"${no === selected ? " selected" : ""}>Purchase order ${this.esc(no)}</option>`).join("");
      const receipt = box.querySelector("#invReceipt");
      const receipts = [...new Set(mine.filter((row) => !selected || row.po_no === selected).flatMap((row) => row.receipts || []))];
      const chosen = receipts.includes(receipt.value) ? receipt.value : "";
      receipt.innerHTML = `<option value="">${receipts.length ? "All linked goods receipts" : "No data yet"}</option>` + receipts.map((no) =>
        `<option value="${this.esc(no)}"${no === chosen ? " selected" : ""}>${this.esc(no)}</option>`).join("");
      const lines = document.getElementById("invLines");
      const visible = (row) => (!selected || row.po_no === selected) && (!chosen || row.receipts?.includes(chosen));
      const eligible = new Set(mine.filter(visible).map((row) => `${row.po_no}:${row.line_no}`));
      lines.querySelectorAll("tr[data-po]").forEach((row) => { row.hidden = !eligible.has(`${row.dataset.po}:${row.dataset.line}`); });
      const sample = mine.find(visible) || mine[0];
      for (const [id, value] of [["invSG", sample?.supplier_gstin || ""], ["invBG", sample?.buyer_gstin || ""]]) {
        const field = document.getElementById(id);
        if (lines.dataset.supplier !== code || field.value === field.dataset.suggested) field.value = value;
        field.dataset.suggested = value;
      }
      if (lines.dataset.supplier === code) { previewTotals(); return; }
      lines.dataset.supplier = code;
      lines.innerHTML = `<div class="table-wrap"><table class="data-table"><thead><tr><th>Order</th><th>Item</th><th class="num">Ordered</th>
        <th class="num">Received</th><th>Eligible quantity</th><th>Invoiced quantity</th><th>Invoice unit price</th><th class="num">GST</th><th class="num">Amount</th></tr></thead><tbody>
        ${mine.map((row) => `<tr data-po="${this.esc(row.po_no)}" data-line="${this.esc(row.line_no)}" data-rate="${this.esc(row.gst_rate)}"${visible(row) ? "" : " hidden"}>
          <td>${this.orderLink(row.po_no, false)}</td><td>${this.esc(row.name)}<div class="cell-muted text-xs">${this.esc(row.item_code)}</div></td>
          <td class="num">${Master.qty(row.ordered, row.uom)}</td><td class="num">${Master.qty(row.received, row.uom)}</td>
          <td>${Master.qty(row.available, row.uom)}</td>
          <td><input class="il-qty u-w-input-sm" type="number" min="${row.whole_quantity ? "1" : "0.0001"}" max="${this.esc(AppConfig.inputPolicy.max_input_quantity || "")}" data-unit="${this.esc(row.uom)}" step="${row.whole_quantity ? "1" : "0.0001"}" aria-label="Quantity for ${this.esc(row.name)}"></td>
          <td><input class="il-price u-w-input-md" type="number" min="0" step="any" data-exact-price="${this.esc(row.unit_price)}"
            value="${this.esc(this.entryPrice(row.unit_price))}" aria-label="Price for ${this.esc(row.name)}"></td>
          <td class="num">${this.rate(row.gst_rate)}</td><td class="num" data-line-amount>—</td></tr>`).join("")}</tbody></table></div>`;
      UI.enhanceTables(lines);
      previewTotals();
    };
    FinanceDisplay.picker(box.querySelector("#invSupplier"));
    document.getElementById("invSupplier").addEventListener("change", paint);
    document.getElementById("invOrder").addEventListener("change", paint);
    box.querySelector("#invReceipt").addEventListener("change", paint);
    box.querySelector("#orderInvoiceForm").addEventListener("input", ({ target }) => {
      if (target.matches(".il-qty") && target.hasAttribute("aria-invalid")) quantityError(target, { unit: target.dataset.unit, optional: true });
      if (target.matches(".il-qty, .il-price, #invBG")) previewTotals();
    });
    document.getElementById("invType").addEventListener("change", (event) => {
      document.getElementById("invRef").closest("label").hidden = event.target.value !== "credit_note";
    });
    document.getElementById("invRef").closest("label").hidden = true;
    paint();
    const send = async (reason) => {
      const note = document.getElementById("invNote");
      const save = document.getElementById("invSave");
      const date = FinanceDisplay.readDate(document.getElementById("invDate"));
      if (!date) { document.getElementById("invDate").focus(); return; }
      const invalid = [...box.querySelectorAll("#invLines tr:not([hidden]) .il-qty")].find((input) =>
        quantityError(input, { unit: input.dataset.unit, optional: true }));
      if (invalid) { invalid.focus(); return; }
      const lines = selectedLines();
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
      finally { save.disabled = false; save.textContent = "Save and match"; }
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
    const line = () => `<tr><td><input class="bl-desc" placeholder="What was supplied" aria-label="Line description"></td><td><input class="bl-qty" type="number" min="0.0001" max="${this.esc(AppConfig.inputPolicy.max_input_quantity || "")}" step="0.0001" value="1" aria-label="Line quantity"></td><td><input class="bl-price" type="number" min="0" step="any" aria-label="Line unit price"></td><td><input class="bl-rate" type="number" min="0" step="any" placeholder="GST %" aria-label="Line GST rate"></td><td><button type="button" class="icon-btn" data-remove-bill-line aria-label="Remove item" title="Remove item"><i class="ti ti-trash" aria-hidden="true"></i></button></td></tr>`;
    box.innerHTML = UI.card({
      title: "Bill Without a Purchase Order",
      body: `<form id="billInvoiceForm">
        <div class="form-grid">
          <label>${this.supplierWord()}<select id="blSupplier">${vendors.map(([code, name]) => `<option value="${this.esc(code)}">${this.esc(name)}</option>`).join("")}</select></label>
          <label>Supplier's bill number<input id="blNo" required></label>
          ${FinanceDisplay.dateField({ label: "Bill date", id: "blDate", value: this.today(), max: this.today(), min: AppConfig.inputPolicy.earliest_invoice_date })}
          <label>Category<select id="blCategory"></select></label>
          <label>${UI.label("cost_centre", "Cost centre")}<input id="blCC"></label>
          <label>GL account<input id="blGL"></label>
        </div>
        <p id="blLimit" class="help"></p>
        <div class="table-wrap u-mt-3"><table class="data-table"><thead><tr><th>Description</th><th>Quantity</th><th>Unit price</th><th>GST %</th><th></th></tr></thead><tbody>${line()}</tbody></table></div>
        <button type="button" class="btn btn-sm u-mt-2" id="blAdd">Add item</button>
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
      if (!date) { document.getElementById("blDate").focus(); return; }
      const invalid = [...box.querySelectorAll(".bl-qty")].find((input) => quantityError(input, { optional: true }));
      if (invalid) { invalid.focus(); return; }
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

  invoiceFacts(i) {
    const orders = [...new Set((i.lines || []).map((line) => line.po_no).filter(Boolean))];
    return [
      ["Supplier invoice", this.esc(i.number)], ["Invoice date", UI.date(i.date)],
      ["Due", i.due_date ? UI.date(i.due_date) : ""], ["Received", i.received_on ? UI.date(i.received_on) : ""],
      ["Source", this.esc(this.invoiceSource(i))],
      ["Purchase orders", orders.map((no) => this.orderLink(no)).join("<br>")],
      ["Receipts against the order", i.receipts?.length ? i.receipts.map((no) => UI.documentNumber(no)).join("<br>") : ""],
      ["E-invoice", i.irn ? "IRN recorded" : ""],
      ["Place of supply", this.esc(i.place_of_supply_name ? `${i.place_of_supply_name} (${i.place_of_supply})` : i.place_of_supply || "")],
    ];
  },

  matchSummary(i) {
    const match = i.match || [];
    const blocked = match.filter((row) => row.result === "blocked");
    const reasons = [...new Set(blocked.flatMap((row) => row.reasons?.length ? row.reasons : [row.reason]).filter(Boolean))];
    const cause = i.block_why?.cause || reasons.map((reason) => this.REASON[reason] || Terms.plain(reason)).join(" · ");
    return i.status === "blocked" ? (cause ? `Payment is on hold. ${cause}.` : "Payment is on hold pending review.")
      : match.some((row) => row.result === "within_tolerance") ? "The recorded differences are within the match tolerance."
        : match.some((row) => row.result === "matched") ? "The recorded match checks passed."
        : i.kind === "non_po" ? "This invoice was entered without a purchase order. It follows the non-order approval workflow."
          : "A match result has yet to be recorded.";
  },

  recordInsight(i) {
    return UI.insight({ summary: this.matchSummary(i), details: this.insightFacts(i) });
  },

  insightFacts(i) {
    return UI.facts([
      ["Reason", this.esc(UI.displayText(i.reason || ""))],
      ["Suggested next action", this.esc(i.block_why?.next_action || "")],
      ["Price variance", i.release?.variance == null ? "" : UI.wholeMoney(i.release.variance)],
      ["Release approver", this.esc(i.release?.approver_name || "")],
    ]);
  },

  activity(i) {
    const events = (i.steps || []).filter((step) => step.acted_at).map((step) => ({
      title: DecisionsView.statusWords(step.status), detail: step.name, date: step.acted_at,
    }));
    if (i.received_on) events.unshift({ title: "Invoice received", date: i.received_on });
    if (i.authorised_on && !events.some((event) => event.date === i.authorised_on)) {
      events.push({ title: "Invoice authorised", date: i.authorised_on });
    }
    return events;
  },

  async renderDetail(container, id) {
    const turn = Router.turn;
    const back = UI.backLink("#/invoices", this.pluralLabel("invoice", "Invoices"));
    container.innerHTML = `<div class="page-header">${back}<h1>${this.docNo(id)}</h1></div>${UI.loadingState(4, "Loading invoice")}`;
    let i;
    try {
      const [record, ppv] = await Promise.all([
        API.getJSON(`/api/invoices/${encodeURIComponent(id)}`), PriceVariance.read("invoices", id),
      ]);
      i = { ...record, ppv };
    } catch (error) {
      if (container.isConnected && turn === Router.turn) container.innerHTML = `<div class="page-header">${back}<h1>${this.docNo(id)}</h1></div>${error && error.status === 403
        ? UI.noAccess({ what: "this invoice" })
        : UI.errorState({ title: "This invoice could not load", text: "It may not exist, or try again in a moment.", action: `<a class="btn" href="#/invoices">Back to invoices</a>` })}`;
      return;
    }
    if (!container.isConnected || turn !== Router.turn) return;
    if (this.detailRecord !== id) this.detailTab = Router.context?.params?.tab || "match";
    this.detailRecord = id;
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
  detailActions(i, { decisionOnly = false, header = false } = {}) {
    const noteApprove = ["credit_note", "debit_note"].includes(i.type) && i.status === "received" && Auth.can("invoice.approve");
    const actions = [];
    const more = [];
    let primary = false;
    const cls = () => { if (primary) return "btn"; primary = true; return "btn btn-primary"; };
    if (header && i.payment?.can_plan) actions.push(`<button type="button" class="${cls()}" id="invPlanPayment">Add to payment run</button>`);
    if (i.can_authorise) actions.push(`<button type="button" class="${cls()}" id="invAuthorise"><i class="ti ti-check" aria-hidden="true"></i>Authorise</button>`);
    if (i.can_approve || noteApprove) actions.push(`<button type="button" class="${cls()}" id="invApprove"><i class="ti ti-check" aria-hidden="true"></i>${i.type === "invoice" ? "Approve" : "Approve note"}</button>`);
    if (i.can_authorise || i.can_approve) more.push(`<button type="button" class="btn btn-danger" id="invReject"><i class="ti ti-x" aria-hidden="true"></i>Reject</button>`);
    if (!decisionOnly && i.status === "blocked" && (this.canMatch() || Auth.can("invoice.approve"))) {
      actions.push(`<button type="button" class="${cls()}" id="invContact"><i class="ti ti-mail" aria-hidden="true"></i>Contact supplier</button>`);
    }
    if (i.can_act && !decisionOnly) {
      if (i.release && i.release.allowed) actions.push(`<button type="button" class="${cls()}" id="invRelease"><i class="ti ti-lock-open" aria-hidden="true"></i>Propose release</button>`);
      if (i.status === "blocked") actions.push(`<button type="button" class="btn" id="invExplain"><i class="ti ti-sparkles" aria-hidden="true"></i>Analyse hold</button>`);
      actions.push(`<button type="button" class="${cls()}" id="invRematch"><i class="ti ti-refresh" aria-hidden="true"></i>Match again</button>`);
      more.push(`<button type="button" class="btn btn-danger" id="invCancel"><i class="ti ti-x" aria-hidden="true"></i>Cancel invoice</button>`);
    }
    const notes = !decisionOnly && this.canBook() && i.type === "invoice" && i.kind !== "non_po" && !["cancelled", "paid"].includes(i.status);
    if (notes) {
      actions.push(`<button type="button" class="btn" id="invCredit">Credit note</button>`);
      actions.push(`<button type="button" class="btn" id="invDebit">Debit note</button>`);
    }
    actions.push(...more);
    const release = actions.find((action) => action.includes('id="invRelease"'));
    let actionGroup = actions.length ? UI.pageActions(actions[0], actions.slice(1)) : "";
    if (release && header) {
      const visible = new Set([actions[0], release]);
      const extra = actions.filter((action) => !visible.has(action));
      actionGroup = `<div class="page-actions">${[...visible].join("")}${extra.length ? UI.overflowActions(extra.join("")) : ""}</div>`;
    }
    if (header) return actionGroup;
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
    return UI.decisionBar({ label: "Invoice actions", actions: actionGroup, fields });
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
        ? `<td>${this.esc(UI.quantity(line.qty, line.uom))}</td><td>${UI.money(line.unit_price, true)}</td>`
        : `<td><input class="cn-qty u-w-input-sm" type="number" min="0" step="any" value="${this.esc(formatQty(line.qty))}" aria-label="Credit quantity for ${this.esc(line.name)}"></td><td><input class="cn-price u-w-input-md" type="number" min="0" step="any" value="${this.esc(line.unit_price)}" aria-label="Credit price for ${this.esc(line.name)}"></td>`;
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
    const blocked = i.status === "blocked";
    const problems = (i.match || []).filter((match) => match.result === "blocked");
    const actions = this.detailActions(i, { header: true });
    const tabs = [
      { key: "match", label: "Three-way match", html: this.matchTab(i) },
      { key: "lines", label: "Lines & tax", html: `<div class="u-stack">${this.matchTable(i)}${this.taxTab(i)}</div>` },
      { key: "documents", label: "Documents", html: `<div class="u-stack">${this.documentTab(i)}${UI.facts(this.invoiceFacts(i))}</div>` },
      { key: "payment", label: "Payment", html: this.paymentTab(i) },
      { key: "history", label: "History", html: `<div class="u-stack">${this.approvalAndBudget(i)}
        <div data-record-activity></div>${UI.timeline(this.activity(i))}<div data-autopilot-activity></div><div id="invoiceAudit"></div>
        ${Auth.can("track.view") ? '<div id="invoiceTrace"></div>' : ""}</div>` },
    ];
    const orders = [...new Set((i.lines || []).map((line) => line.po_no).filter(Boolean))];
    const isBill = i.type === "invoice" && i.kind === "po";
    const showSchedule = i.type === "invoice" && ["approved", "part_paid", "paid"].includes(i.status);
    container.innerHTML = `
      ${UI.backLink("#/invoices", this.pluralLabel("invoice", "Invoices"))}
      <div class="rec-page">
        <header class="card rec-head"><div><div class="cell-muted">${this.esc(this.TYPE[i.type] || "Invoice")} · ${this.esc(id)}</div>
          <div class="rec-head-title"><h1>${this.esc(i.supplier || "Invoice")}</h1>
          ${UI.statusChip(this.STATUS[i.status] || Terms.plain(i.status), blocked ? "blocked" : "draft")}</div>
          <p class="rec-head-line">${[this.esc(i.number), UI.date(i.date), ...orders.map((no) => this.orderLink(no))].filter(Boolean).join(" · ")}</p></div>
          <div><span class="cell-muted">Total incl. GST</span><div class="rec-fig-value">${UI.money(i.total, true)}</div></div>
        </header>
        <section class="card">${this.invoiceTrail(i, isBill)}</section>
        ${blocked ? this.heldBanner(i, problems) : ""}
        ${actions || showSchedule ? `<section class="card rec-decision page-header-row">
          ${showSchedule ? `<div>
            <h2>${i.payment?.run ? "In a payment run" : this.esc(this.recordNext(i))}</h2>
            ${UI.facts([["Due date", i.due_date ? UI.date(i.due_date) : "Not set"],
              ["Invoice amount", UI.money(i.total, true)], ["Payment run", this.paymentRun(i.payment?.run) ||
                (i.payment?.can_plan ? "" : "No current payment run")]])}</div>`
            : `<p>${this.esc(blocked ? i.block_why?.next_action || "Review the reason for the hold."
              : this.recordNext(i) || this.deciderOf(i))}</p>`}
          ${actions}</section>` : ""}
        <div id="invNote" class="field-error text-sm" role="status"></div>
        <section class="card rec-doc-tabs">${UI.tabs("invoiceTabs", tabs, this.detailTab)}</section>
      </div>`;
    const rememberTab = (event) => {
      if (event.target.dataset.tab) this.detailTab = event.target.dataset.tab;
    };
    container.querySelector("#invoiceTabs").addEventListener("focusin", rememberTab);
    container.querySelector("#invoiceTabs").addEventListener("click", rememberTab);
    this.wireDetail(container, i);
    container.querySelector("#invPlanPayment")?.addEventListener("click", async () => {
      if (!await UI.confirmAction({ title: "Open the payment planner?",
        message: "Review the invoices in the payment window before proposing the run." })) return;
      const today = businessToday();
      const on = i.payment.pay_by > today ? i.payment.pay_by : today;
      location.hash = `#/payments/due?on=${encodeURIComponent(on)}`;
    });
    void UI.activity(container.querySelector("[data-record-activity]"), { type: "invoice", id });
    this.bindMatch(container);
    FinanceDisplay.bindDownloads(container, `#/invoices/${encodeURIComponent(id)}`);
    this.loadInvoiceTds(id);
    this.loadInvoiceTrace(container, id);
    this.loadInvoiceAudit(container, id);
    if (blocked) this.loadDiagnosis(container, id, i);
    UI.enhanceTables(container);
  },

  invoiceTrail(i, isBill) {
    const blocked = i.status === "blocked";
    const paid = i.status === "paid";
    const steps = [
      ...(isBill ? [{ name: "Goods or services received", done: Boolean(i.receipts?.length ||
        i.match?.some((row) => UI.compareValues(row.basis?.received_qty || "0", "0", true) > 0)) }] : []),
      { name: "Invoice entered", done: true },
      { name: isBill ? (blocked ? "Match blocked" : "Matched") : "Checked",
        done: !blocked && ((i.match || []).some((row) => ["matched", "within_tolerance"].includes(row.result)) ||
          (!isBill && Boolean(i.authorised_on))), bad: blocked },
      { name: "Approved for payment", done: ["approved", "part_paid", "paid"].includes(i.status) },
      { name: "Paid", done: paid },
    ];
    return UI.recordTrail({ label: "Invoice trail", steps,
      now: i.status === "cancelled" ? -1 : steps.findIndex((step) => !step.done), compact: true });
  },

  paymentTab(i) {
    const p = i.payment;
    return `<div class="u-stack"><div class="rec-division">
      ${UI.recordFigure("Due date", UI.date(i.due_date), p?.pay_by && p.pay_by !== i.due_date ? `Pay by ${UI.date(p.pay_by)}` : "")}
      ${p?.msme_deadline ? UI.recordFigure("Small supplier deadline", UI.date(p.msme_deadline),
        "Based on acceptance and the supplier’s payment agreement") : ""}
      ${p?.tds_amount != null ? UI.recordFigure("Tax deducted at source", UI.money(p.tds_proposed ?? p.tds_amount, true),
        p.tds_status === "proposed" ? "Proposed amount · waiting for confirmation" : "") : ""}
      </div>
      ${UI.card({ title: "Payment run and payments", body:
        UI.facts([["Current payment run", this.paymentRun(p?.run) || "No current payment run"]]) +
        (p?.recorded?.length ? `<ul class="u-list">${p.recorded.map((row) =>
          `<li>${UI.documentNumber(row.no)} · ${UI.money(row.amount, true)} · ${this.esc(Terms.plain(row.status))}
            ${row.value_date ? ` · ${UI.date(row.value_date)}` : ""} ${row.run_no ? ` · ${this.paymentRun(row.run_no)}` : ""}</li>`).join("")}</ul>`
          : UI.recordEmpty("No payment recorded yet.")) })}
      <div id="invTds"></div></div>`;
  },

  paymentRun(no) {
    return no ? UI.documentNumber(no, { href: Auth.can("payment.view", "payment.approve", "audit.view")
      ? `#/payments/runs/${encodeURIComponent(no)}` : "" }) : "";
  },

  decisionDialog(title, { required = false, budget = false, release = false } = {}) {
    const dialog = document.createElement("dialog");
    dialog.className = "suite-confirm";
    dialog.setAttribute("aria-labelledby", "invoice-decision-title");
    dialog.innerHTML = `<form class="suite-confirm-body u-stack">
      <h2 id="invoice-decision-title">${this.esc(title)}</h2>
      <label class="field">${required ? "Reason" : "Note (optional)"}<textarea name="reason" rows="3"${required ? " required" : ""}></textarea></label>
      ${budget ? '<label class="field">Over-budget reason, if required<input name="budget"></label>' : ""}
      <div class="btn-row suite-confirm-actions"><button type="button" class="btn" data-cancel>Cancel</button>
      <button type="submit" class="btn ${required && !release ? "btn-danger" : "btn-primary"}">Confirm</button></div>
    </form>`;
    const opener = document.activeElement;
    const form = dialog.querySelector("form");
    const reason = form.elements.reason;
    return new Promise((resolve) => {
      const finish = (values) => {
        dialog.close();
        dialog.remove();
        if (opener?.isConnected) opener.focus();
        resolve(values);
      };
      dialog.querySelector("[data-cancel]").onclick = () => finish(null);
      dialog.addEventListener("cancel", (event) => { event.preventDefault(); finish(null); });
      reason.addEventListener("input", () => UI.fieldError(reason, ""));
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        const text = reason.value.trim();
        const minimum = release ? Number(AppConfig.inputPolicy.invoice_release_reason_min || 0) : 0;
        const letters = text.match(/\p{L}/gu) || [];
        if (minimum && (letters.length < minimum || new Set(letters.map((letter) => letter.toLowerCase())).size < 2)) {
          UI.fieldError(reason, `Give a reason with at least ${minimum} letters.`);
        } else if (required && !text) {
          UI.fieldError(reason, "Enter a reason.");
        } else {
          finish({ text, budget: form.elements.budget?.value || "" });
          return;
        }
        reason.reportValidity();
      });
      document.body.append(dialog);
      dialog.showModal();
      reason.focus();
    });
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
            release: "Release requested", rematch: "Match recorded", cancel: "Cancelled",
            "amend-po": res.data.status === "applied" ? "Amendment approved automatically" : "Amendment sent for approval",
            "ask-supplier": "Supplier asked" };
          const next = { approve: this.nextStep(res.data.status) || "Decision recorded on the invoice",
            reject: "Rejection recorded on the invoice", authorise: this.nextStep(res.data.status) || "Awaiting invoice approval",
            release: "Waiting for release approval", rematch: this.nextStep(res.data.status) || "See the updated match",
            cancel: "Cancellation recorded on the invoice", "amend-po": res.data.reason || "Waiting for the order amendment to be approved",
            "ask-supplier": "Held until the corrected invoice or credit note arrives" }[verb];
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
    const fullPage = Boolean(field("invoiceTabs"));
    const decide = async (button, title, verb, required = false) => {
      const values = await this.decisionDialog(title, { required, release: verb === "release",
        budget: i.kind === "non_po" && ["approve", "authorise"].includes(verb) });
      if (values && button.isConnected) await post(button, verb, required ? { reason: values.text }
        : { note: values.text, over_budget_reason: values.budget });
    };
    on("invContact", (button) => this.busy(button, async () => {
      if (!field("invoiceQueryForm")) await this.loadDiagnosis(container, id, i);
      const form = field("invoiceQueryForm");
      if (!form && fullPage) this.showInvoiceAdvice({
        vendor_subject: `Query about invoice ${i.number || id}`,
      }, id, container, i);
      if (!field("invoiceQueryForm")) {
        fail("A supplier query is not available for this invoice.");
        return;
      }
      UI.showTabOf(field("invAdvice"));
      field("invAdvice").querySelectorAll("details").forEach((details) => { details.open = true; });
      field("invQSubject").focus();
    }));
    on("invExplain", (button) => this.busy(button, async () => {
      note.textContent = "Looking into it…";
      try {
        const res = await API.postJSON(`/api/invoices/${encodeURIComponent(id)}/explain`, {});
        note.textContent = res.ok ? "" : (res.data.detail || "That did not work.");
        if (res.ok) this.showInvoiceAdvice(res.data, id, container, i);
      } catch { fail("The explanation did not arrive. Try again."); }
    }));
    on("invRematch", async (button) => {
      if (!fullPage || await UI.confirmAction({ title: "Match the invoice again?" })) await post(button, "rematch");
    });
    const varianceNote = () => (field("invVarianceNote")?.value || "").trim();
    on("invAmendPo", async (button) => {
      if (!varianceNote()) { fail("Give a reason for the amendment."); field("invVarianceNote")?.focus(); return; }
      if (!fullPage || await UI.confirmAction({ title: "Propose a change to the order?" })) return post(button, "amend-po", { reason: varianceNote() });
    });
    on("invAskSupplier", async (button) => {
      if (!fullPage || await UI.confirmAction({ title: "Ask the supplier for a corrected invoice or credit note?" })) {
        await post(button, "ask-supplier", { note: varianceNote() });
      }
    });
    on("invRelease", (button) => {
      if (fullPage) return decide(button, `Request release approval from ${i.release.approver_name || "the approver"}?`, "release", true);
      const strip = field("invWhyConfirm");
      if (strip) strip.hidden = false;
      const reason = field("invReason");
      if (reason) reason.focus();
    });
    on("invWhyNo", () => { const strip = field("invWhyConfirm"); if (strip) strip.hidden = true; });
    on("invWhyOk", (button) => {
      const reason = reasonText();
      const fieldReason = field("invReason");
      const minimum = Number(AppConfig.inputPolicy.invoice_release_reason_min || 0);
      const letters = reason.match(/\p{L}/gu) || [];
      if (minimum && (letters.length < minimum || new Set(letters.map((letter) => letter.toLowerCase())).size < 2)) {
        UI.fieldError(fieldReason, `Give a reason with at least ${minimum} letters.`);
        fieldReason.focus();
        return;
      }
      UI.fieldError(fieldReason);
      return post(button, "release", { reason });
    });
    on("invCancel", (button) => {
      if (fullPage) return decide(button, `Cancel invoice ${i.number || id}?`, "cancel", true);
      if (!needReason("A reason is needed to cancel the invoice.")) return;
      if (this.armed(button, `Cancel ${id} (${total})? Click again`)) post(button, "cancel", { reason: reasonText() });
    });
    on("invAuthorise", (button) => {
      if (fullPage) return decide(button, `Authorise ${total}?`, "authorise");
      if (this.armed(button, `Authorise ${total}? Click again`)) post(button, "authorise", { note: reasonText(), over_budget_reason: budgetText() });
    });
    on("invApprove", (button) => {
      if (fullPage) return decide(button, `Approve ${total} for payment?`, "approve");
      if (this.armed(button, `Approve ${total} for payment? Click again`)) post(button, "approve", { note: reasonText(), over_budget_reason: budgetText() });
    });
    on("invReject", (button) => {
      if (fullPage) return decide(button, `Reject invoice ${i.number || id}?`, "reject", true);
      if (!needReason("A reason is needed to reject the invoice.")) return;
      if (this.armed(button, `Reject ${id} (${total})? Click again`)) post(button, "reject", { reason: reasonText() });
    });
    const showForm = (formId) => {
      const host = field("invNoteForms");
      if (!host) return;
      UI.showTabOf(host);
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

  async loadDiagnosis(container, id, invoice) {
    const advice = container.querySelector("#invAdvice");
    if (!advice) return;
    if (!Auth.can("invoice.match", "invoice.approve")) return;
    const current = advice.firstElementChild;
    try {
      const result = await API.getJSON(`/api/invoices/${encodeURIComponent(id)}/diagnosis`);
      if (advice.isConnected && result.diagnosis) this.showInvoiceAdvice(result.diagnosis, id, container, invoice);
    } catch {
      if (advice.isConnected && advice.firstElementChild === current && !advice.querySelector("[data-diagnosis-error]")) {
        advice.insertAdjacentHTML("beforeend", '<p class="help" role="status" data-diagnosis-error>Detailed analysis is unavailable.</p>');
      }
    }
  },

  matchTab(i) {
    const problems = (i.match || []).filter((match) => match.result === "blocked" || match.reason || (match.reasons || []).length);
    const blocked = i.status === "blocked";
    const facts = [
      ["Invoice note", !blocked ? this.esc(UI.displayText(i.reason || "")) : ""],
      ["Original invoice", i.duplicate_of ? this.docNo(i.duplicate_of) : ""],
      ["Possible duplicate", i.suspect_of && i.suspect_of !== i.duplicate_of ? this.docNo(i.suspect_of) : ""],
      ["Duplicate review", this.esc(i.not_duplicate_reason || "")],
      ["Release request", this.esc(i.pending_release?.summary || "")],
      ["Release", blocked && !i.release?.allowed ? this.esc(i.release?.why_not || "") : ""],
      ...problems.filter((match) => match.line_no == null && match.detail).map((match) => ["Match exception", this.esc(UI.displayText(match.detail))]),
    ].filter(([, value]) => value);
    return `
      ${i.lines?.some((line) => line.po_no) ? this.threeWayTable(i) : UI.card({
        title: i.kind === "non_po" ? "Bill totals" : "Note totals",
        body: this.docTotals([["Taxable", i.taxable], ["CGST", i.cgst], ["SGST", i.sgst], ["IGST", i.igst], ["Total", i.total]]),
      })}
      ${facts.length ? `<details class="card card-body"><summary>Match evidence</summary>${UI.facts(facts)}</details>` : ""}
      ${blocked ? `<div id="invAdvice">${this.recordInsight(i)}</div>` : ""}
      ${i.can_act && i.release?.options?.length ? `<details class="card card-body"><summary>Resolve the price difference</summary>
        <label class="field">Reason or note<textarea id="invVarianceNote" rows="2"></textarea></label>
        <div class="btn-row"><button type="button" class="btn" id="invAmendPo">Propose a change to the order</button>
        <button type="button" class="btn" id="invAskSupplier">Ask for a corrected invoice or credit note</button></div></details>` : ""}
      ${this.noteForms(i, !(this.canBook() && i.type === "invoice" && i.kind !== "non_po" && !["cancelled", "paid"].includes(i.status)))}`;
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

  threeWayTable(i) {
    const amount = (value) => value == null ? "—" : UI.money(value, true);
    const qty = (value, unit) => value == null ? "—" : this.esc(UI.quantity(value, unit));
    const verdict = (label, bad) => UI.statusChip(label, bad ? "blocked" : "draft");
    const header = (i.match || []).findLast((row) => row.line_no == null && row.result === "blocked");
    const gstSkipped = (header?.reasons || []).some((reason) => ["tax_head", "tax_not_allowed"].includes(reason));
    return '<p class="cell-muted">Order and receipt quantities are current. Results show the recorded match.</p>' + UI.dataTable({
      label: "Three-way match", minWidth: 800,
      columns: [
        { key: "item", label: "Item" }, { key: "order", label: "Ordered" },
        { key: "receipt", label: "Received and accepted" }, { key: "invoice", label: "Invoiced" },
        { key: "checks", label: "Price, quantity and GST checks" },
      ].map((column) => ({ ...column, sort: false })),
      rows: i.lines.map((line) => {
        const match = (i.match || []).findLast((row) => row.line_no === line.line_no);
        const b = match?.basis;
        const reasons = new Set(match?.reasons || []);
        const priceBlocked = reasons.has("price_variance");
        const overReceipt = reasons.has("qty_over_received");
        const unconfirmed = reasons.has("service_not_confirmed");
        const gstBlocked = reasons.has("gst_mismatch");
        const rateUp = UI.compareValues(match?.price_var || "0", "0", true) > 0;
        const qtyUp = UI.compareValues(match?.qty_var || "0", "0", true) > 0;
        const priceText = priceBlocked ? "Price above tolerance" : rateUp ? "Higher price within tolerance" : "Price passes";
        const qtyText = unconfirmed ? "Service not confirmed" : overReceipt ? "Quantity above tolerance"
          : qtyUp ? "Extra quantity within tolerance" : "Quantity passes";
        return { key: line.line_no, cells: {
          item: `<strong>${this.esc(line.name)}</strong><div class="cell-muted">${line.po_no ? this.orderLink(line.po_no) : ""}</div>`,
          order: b ? `${qty(b.ordered_qty, line.uom)} × ${amount(b.order_rate)}
            ${b.compared_rate != null && UI.compareValues(b.compared_rate, b.order_rate, true) !== 0
              ? `<div class="cell-muted">Matched at ${amount(b.compared_rate)} per unit</div>` : ""}` : "?",
          receipt: b ? `<div>${qty(b.received_qty, line.uom)} accepted</div>
            ${b.arrived_qty != null ? `<div class="cell-muted">${qty(b.arrived_qty, line.uom)} received</div>` : ""}` : "?",
          invoice: `${qty(line.qty, line.uom)} × ${amount(b?.billed_rate ?? line.unit_price)}<div class="cell-muted">${amount(line.taxable)} before GST</div>`,
          checks: !b ? "No order match recorded" : `<div class="u-stack-sm">
            <div>${verdict(priceText, priceBlocked)} ${verdict(qtyText, overReceipt || unconfirmed)}</div>
            ${match.gst && !gstSkipped ? `<div>${verdict(gstBlocked ? "GST differs" : "GST passes", gstBlocked)}
              <span class="cell-muted">${i.reverse_charge
                ? `${this.rate(match.gst.invoice_rate)} billed · ${this.rate(match.gst.order_rate)} on the order`
                : `${amount(match.gst.charged_total)} billed · ${amount(match.gst.expected_total)} expected`}</span></div>`
              : '<div class="cell-muted">Line GST check unavailable</div>'}
            ${match.tolerance && b.price_pct_limit != null ? `<details><summary>Tolerances used</summary><p class="cell-muted">
              Price increase up to ${this.rate(b.price_pct_limit)} and up to ${amount(b.price_abs_limit)} per line.
              Quantity up to ${this.rate(b.qty_pct_limit)} above the accepted balance available to invoice.
              GST rates must match. ${i.reverse_charge ? "Reverse charge uses the rate check."
                : `Each GST component may differ by up to ${amount(b.gst_abs_limit)} per line.`}
              Version ${this.esc(match.tolerance.version)} from ${UI.date(match.tolerance.effective_from)}.</p></details>` : ""}
            ${match.detail ? `<div class="cell-muted">${UI.documentText(match.detail)}</div>` : ""}
            ${match.resolution ? `<div class="cell-muted">${UI.documentText(match.resolution)}</div>` : ""}
          </div>`,
        } };
      }),
    });
  },

  matchTable(i, compact = false) {
    if (!i.lines?.length) return "";
    const threeWay = compact && i.lines.some((line) => line.po_no);
    const columns = threeWay ? [
      { key: "item", label: "Item" }, { key: "ordered", label: "Ordered", numeric: true, sort: false },
      { key: "received", label: "Received", numeric: true, sort: false }, { key: "billed", label: "Invoiced", numeric: true },
      { key: "status", label: "Result" },
    ] : [{ key: "item", label: "Item" }, { key: "qty", label: "Quantity", numeric: true },
      { key: "price", label: "Unit price", numeric: true }, { key: "taxable", label: "Taxable", numeric: true },
      { key: "status", label: compact ? "Result" : "Match" }];
    if (i.lines.some((line) => line.po_no)) columns.push({ key: "ppv", label: "PPV vs standard", numeric: true, sort: false });
    return `<div data-invoice-match>${UI.dataTable({
      label: threeWay ? "Three-way match" : "Invoice items", minWidth: threeWay ? 505 : 470, columns,
      rows: i.lines.map((line) => this.matchLine(i, line)),
    })}</div>`;
  },

  bindMatch(container) {
    container.querySelectorAll("[data-invoice-match]").forEach((match) => UI.bindTable(match));
  },

  matchLine(i, line) {
    const match = (i.match || []).findLast((row) => row.line_no === line.line_no) || {};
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
    const result = reasons.map((reason) => this.REASON[reason] || Terms.plain(reason)).join(" · ") || Terms.plain(match.result);
    const details = match.result ? `<details class="more"><summary>Match details</summary>
      <p>${UI.documentText(result)}</p>${evidence}</details>` : "";
    return {
      key: line.line_no, values: { qty: line.qty, billed: line.qty, price: line.unit_price, taxable: line.taxable },
      cells: {
        item: `<details><summary>${this.esc(line.name || "Item")}</summary>${basis}${details}</details>`,
        ordered: '<span data-ordered-figure>—</span>', received: '<span data-received-figure>—</span>',
        billed: `${this.esc(formatQty(line.qty))}<div class="cell-muted u-nowrap">${UI.wholeMoney(line.unit_price)} / unit</div>`,
        qty: `${this.esc(formatQty(line.qty))} <span class="cell-muted">${this.esc(UI.unit(line.uom))}</span>`,
        price: UI.money(line.unit_price, true), taxable: UI.money(line.taxable, true),
        ppv: PriceVariance.figure(i.ppv?.[line.line_no], "invoiced"),
        status: match.result ? UI.statusChip(Terms.plain(match.result), match.result === "blocked" ? "blocked" : "draft") : "—",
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
        body: `${i.charges?.length ? UI.facts(i.charges.map((charge) => [
          this.esc(Terms.plain(charge.type)), `${UI.money(charge.amount, true)} · ${this.rate(charge.gst_rate)} GST`,
        ])) : ""}
          ${this.docTotals([["Taxable", i.taxable], ["CGST", i.cgst], ["SGST", i.sgst], ["IGST", i.igst], ["Round off", i.round_off], ["Total", i.total]])}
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
  showInvoiceAdvice(diagnosis, id, container, invoice) {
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
    const match = invoice ? this.matchSummary(invoice) : "";
    const summary = diagnosis.explanation || match;
    const matchDetails = match && match !== summary ? `<p>${UI.documentText(match)}</p>` : "";
    box.innerHTML = UI.insight({
      summary, details: matchDetails + (invoice ? this.insightFacts(invoice) : "") + body, recommendation: true,
    });
    const form = field("invoiceQueryForm");
    if (form) form.addEventListener("submit", (event) => {
      event.preventDefault();
      const out = field("invQNote");
      this.busy(field("invQSend"), async () => {
        try {
          if (!await UI.confirmAction({ title: `Send this query to ${invoice?.supplier || "the supplier"}?` }) || !form.isConnected) return;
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
      box.innerHTML = `<aside class="trace-aside" aria-label="Invoice audit"><div class="trace-aside-head"><h2>Audit History</h2></div>
        ${rows.length ? `<ol class="trace-list">${rows.map((row) => `<li class="trace-entry is-done"><span class="trace-dot" aria-hidden="true"></span><div class="trace-body">
          <div class="trace-who">${this.esc(TrackView.actionWords(row.action))}</div><div class="trace-role">${UI.date(row.at)} · ${this.esc(UI.actor(row))}</div>
          ${row.reason ? `<div class="trace-what">${this.esc(UI.displayText(row.reason))}</div>` : ""}
          ${row.rule_version ? `<div class="trace-role">${this.esc(UI.ruleWords(row.rule_version))}</div>` : ""}
          ${row.before || row.after ? `<details><summary class="text-xs">Changed values</summary><pre class="trace-diff">${this.esc(JSON.stringify({ before: row.before, after: row.after }, null, 2))}</pre></details>` : ""}
        </div></li>`).join("")}</ol>` : `<div class="state is-compact"><p class="state-text">No audit entries yet.</p></div>`}</aside>`;
    } catch { if (box.isConnected) box.innerHTML = UI.errorState({ title: "Audit entries could not load", compact: true }); }
  },
};
