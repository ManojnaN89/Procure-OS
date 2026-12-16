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
    blocked: "On hold",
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
  /** An approved invoice against an order that is in no payment run may have its approval taken back (the route's own permission). */
  canWithdraw(i) {
    return i.status === "approved" && i.type === "invoice" && i.kind === "po" && !i.payment?.run && Auth.can("invoice.approve");
  },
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
    // the buyer of an order may open an invoice that bills it: a price hold is the buyer's to decide (owner 11 Dec); the
    // server refuses any other invoice
    const buyerRecord = Boolean(params?.id && params.id !== "new" && Auth.can("po.create"));
    if (!this.canView() && !buyerRecord) {
      container.innerHTML = UI.errorState({
        title: "Invoices are not available to your role",
        text: "Ask an administrator for invoice access if you need to verify or approve supplier invoices.",
      });
      return;
    }
    UI.loadStyles("/css/record-page.css");
    FinKit.styles();
    const draft = Router.context?.params?.draft;
    if (draft) return this.renderDraftPage(container, draft);
    if (params && params.id === "new") return this.renderEntry(container, params.po, params.fromDraft);
    if (params && params.id) return this.renderDetail(container, params.id);
    return this.renderList(container);
  },

  /**
   * The list views and which register rows each one shows. `data-s` is what the tests and scripts click. `rows(row, ctx)`
   * gets the page's reads: `ctx.toPay`, the set of invoices in To pay (null when the role may not read it).
   */
  VIEWS: {
    open: { label: "Open", rows: (r) => !["paid", "cancelled"].includes(r.status), drafts: true, empty: "No open invoices." },
    new: { label: "New", rows: (r) => r.queue === "new", drafts: true, empty: "Nothing new to confirm." },
    hold: { label: "On hold", rows: (r) => r.queue === "hold", empty: "No invoice on hold." },
    waiting: { label: "Waiting for goods", rows: (r) => r.queue === "waiting", empty: "No invoice is waiting for goods." },
    topay: {
      label: "To pay",
      rows: (r, ctx) => (ctx.toPay ? ctx.toPay.has(r.id) : ["approved", "part_paid"].includes(r.status)),
      empty: "Nothing is approved and waiting to be paid.",
    },
    all: { label: "All", rows: () => true, drafts: true, empty: "No invoices." },
  },

  /** The tabs of the register, in order, "All" last (and paged). Open is where the list starts. */
  INBOX_TABS: ["open", "new", "hold", "waiting", "topay", "all"],
  /** Older addresses and links: the tab (and status) each now opens. */
  TAB_ALIASES: {
    to_check: { tab: "new" }, drafts: { tab: "new" }, needs_ap: { tab: "open" }, awaiting_approval: { tab: "new" },
    blocked: { tab: "hold" }, wait_receipt: { tab: "waiting" },
    approved: { tab: "topay" }, paid: { tab: "all", status: "paid" },
    cancelled: { tab: "all", status: "cancelled" }, non_po: { tab: "all" },
  },
  PAGE_SIZE: 50,

  /** Which tab a link or the router asks for, and the status for All. The register opens on Open. */
  requestedView(params) {
    const asked = params?.filter || params?.tab;
    const alias = this.TAB_ALIASES[asked] || (this.INBOX_TABS.includes(asked) ? { tab: asked } : { tab: "open" });
    return { tab: alias.tab, status: params?.status || alias.status || "" };
  },

  /** What the register needs besides itself: the invoices in To pay, and the payments the bank returned (an invoice back in To pay). */
  async readPaymentFacts() {
    const facts = { toPay: null, returned: new Map() };
    if (!PaymentsView.canRead()) return facts;
    try { facts.toPay = new Set((await API.getJSON("/api/payment-runs/to-pay")).rows.map((row) => row.invoice).filter(Boolean)); }
    catch { return facts; }
    try {
      const runs = (await API.getJSON("/api/payment-runs")).filter((run) => run.returned);
      for (const run of await Promise.all(runs.map((row) => API.getJSON(`/api/payment-runs/${encodeURIComponent(row.id)}`).catch(() => null)))) {
        for (const payment of (run?.payments || []).filter((entry) => ["failed", "reversed"].includes(entry.status))) {
          for (const invoice of payment.invoices || []) {
            facts.returned.set(invoice.id, { payment: payment.id, run: run.id, reason: payment.fail_reason || "Returned by the bank", date: payment.value_date || run.run_date });
          }
        }
      }
    } catch { /* the register works without the returned markers */ }
    return facts;
  },

  async renderList(container) {
    const params = Router.context?.params;
    const wanted = this.requestedView(params);
    const state = { view: wanted.tab, status: wanted.status, supplier: params?.supplier || "", query: params?.search || "", page: 0 };
    container.innerHTML = `
      <div class="page-header page-header-row"><h1>${this.pluralLabel("invoice", "Invoices")}</h1>${this.canBook() ? this.uploadBar() : ""}</div>
      ${FinKit.listToolbar({
        chips: `<div id="invFilter" class="fin-contents">${UI.filterChips({ label: "Invoice views", items: this.INBOX_TABS.map((key) =>
          ({ key, label: this.VIEWS[key].label, count: 0, active: key === state.view })) })}</div>`,
        extra: `<label class="fin-select"><span class="sr-only">Supplier</span><select data-invoice-supplier aria-label="Supplier"><option value="">${this.esc(this.supplierWord())}: All</option></select></label>`,
        search: `<label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search invoices</span>
          <input type="search" placeholder="Invoice, supplier or PO" id="listSearch" data-invoice-search></label>`,
      })}
      <div id="tableWrap" class="card u-mt-3" data-suite-list>${UI.loadingState(4, "Loading invoices")}</div>
      <div id="claimWrap"></div>`;
    this.bindUpload(container);
    this.paintClaims();
    const filter = container.querySelector("#invFilter");
    const search = container.querySelector("[data-invoice-search]");
    const supplierSelect = container.querySelector("[data-invoice-supplier]");
    filter.querySelectorAll("[data-filter-key]").forEach((button) => { button.dataset.s = button.dataset.filterKey; });
    search.value = state.query;
    let register;
    let drafts = [];
    let draftsError;
    let facts = { toPay: null, returned: new Map() };
    let table;
    const wrap = container.querySelector("#tableWrap");
    const matches = (text) => !state.query || text.toLowerCase().includes(state.query.toLowerCase());
    const dueFirst = (a, b) => (a.due_date || "9999").localeCompare(b.due_date || "9999");
    const draw = () => {
      if (!wrap.isConnected) return;
      this.paintCounts(register, filter, drafts, facts);
      const view = this.VIEWS[state.view];
      const ctx = { toPay: facts.toPay };
      let mine = register.filter((row) => view.rows(row, ctx) && (state.view !== "all" || !state.status || row.status === state.status)
        && (!state.supplier || row.supplier_code === state.supplier)
        && matches([row.id, row.number, row.supplier, (row.orders || []).join(" ")].join(" ")));
      if (state.view !== "all") mine = [...mine].sort(dueFirst);
      const draftRows = view.drafts && !state.status ? drafts.filter((draft) => (!state.supplier || draft.supplier_code === state.supplier)
        && matches([draft.supplier, draft.filename, draft.number].join(" "))) : [];
      const rows = [...mine.map((r) => this.listRow(r, facts, state.view)), ...draftRows.map((draft) => this.draftInboxRow(draft))];
      const pages = Math.max(1, Math.ceil(rows.length / this.PAGE_SIZE));
      state.page = Math.min(state.page, pages - 1);
      const shown = rows.slice(state.page * this.PAGE_SIZE, (state.page + 1) * this.PAGE_SIZE);
      const total = FinKit.totalMoney([...draftRows.map((draft) => draft.total), ...mine.map((r) => r.total)]);
      const limitNote = register.length === 500 ? `<div class="card-foot cell-muted">First 500 records</div>` : "";
      wrap.innerHTML = FinKit.table({
        label: "Invoices", open: true, worklist: true, emptyText: view.empty,
        columns: this.listColumns(), rows: shown,
        foot: { supplier: "Total", total },
      }) + FinKit.pager({ total: rows.length, page: state.page, size: this.PAGE_SIZE }) + limitNote
        + (state.view === "new" && draftsError ? UI.recordEmpty("Invoice drafts could not load.") : "");
      table = UI.bindTable(wrap, {
        onOpen: (key) => { location.hash = key.startsWith("draft:") ? this.draftHref(key.slice(6)) : `#/invoices/${encodeURIComponent(key)}`; },
      });
      wrap.querySelectorAll("[data-row-key]").forEach((row) => { row.dataset.id = row.dataset.rowKey; });
      wrap.querySelectorAll("[data-invoice-act]").forEach((button) => button.addEventListener("click", () => {
        const key = button.closest("tr").dataset.rowKey;
        location.hash = key.startsWith("draft:") ? this.draftHref(key.slice(6)) : `#/invoices/${encodeURIComponent(key)}`;
      }));
      wrap.querySelectorAll("[data-page]").forEach((button) => button.addEventListener("click", () => {
        state.page += button.dataset.page === "next" ? 1 : -1;
        draw();
      }));
    };
    UI.bindSearch(search, (query) => {
      Router.rememberFilters({ search: query || null });
      state.query = query;
      state.page = 0;
      if (register) draw();
    });
    supplierSelect.addEventListener("change", () => {
      state.supplier = supplierSelect.value;
      state.page = 0;
      Router.rememberFilters({ supplier: state.supplier || null });
      if (register) draw();
    });
    UI.bindFilterChips(filter, (key) => {
      state.view = key;
      state.page = 0;
      if (key !== "all") state.status = "";
      Router.rememberFilters({ tab: key === "open" ? null : key, filter: null, status: state.status || null });
      if (register) draw();
    });
    try {
      const [invoices, draftRows, paymentFacts] = await Promise.all([
        API.getJSON("/api/invoices"),
        Auth.can("invoice.view", "invoice.book") ? API.getJSON("/api/invoice-drafts").catch((error) => { draftsError = error; return []; }) : [],
        this.readPaymentFacts(),
      ]);
      register = invoices;
      drafts = draftRows;
      facts = paymentFacts;
      const names = new Map(register.map((row) => [row.supplier_code, row.supplier]));
      supplierSelect.insertAdjacentHTML("beforeend", [...names].sort((a, b) => String(a[1]).localeCompare(String(b[1])))
        .map(([code, name]) => `<option value="${this.esc(code)}">${this.esc(name)}</option>`).join(""));
      supplierSelect.value = names.has(state.supplier) ? state.supplier : "";
      state.supplier = supplierSelect.value;
      draw();
    } catch (error) {
      if (wrap.isConnected) wrap.innerHTML = error.status === 403
        ? UI.noAccess({ what: "invoices", error }) : UI.errorState({ title: "Invoices could not load", text: "Reload the page to try again." });
      return;
    }
    Nav.loadFinanceCounts?.();
  },

  /** The columns of every tab, in the one standard order: number, who, the supplier's own number, due, status, amount, Next step. */
  listColumns() {
    return [
      { key: "doc", label: "Invoice no.", type: "doc" }, { key: "supplier", label: this.supplierWord() },
      { key: "no", label: "Supplier's no.", type: "person" }, { key: "due", label: "Due", type: "date" },
      { key: "status", label: "Status", type: "status", width: 176 }, { key: "total", label: "Amount", type: "money" }, UI.nextStepColumn(),
    ];
  },

  /** The cell that opens the row: the document number as its name, with nothing written under it. */
  openButton(text, { muted = false } = {}) {
    return `<button class="suite-record" type="button" data-row-open><span${muted ? ' class="fin-not-numbered"' : ' style="font-weight:500"'}>${UI.tableText(text, "suite-record-name")}</span></button>`;
  },

  /** The one button of a row. It opens the invoice (or the draft); the word says what the person does there. */
  nextButton(verb, href = "") {
    return UI.nextStep(verb, href ? { href } : { data: { invoiceAct: "" } });
  },

  draftHref(id) {
    return `#/invoices?tab=new&draft=${encodeURIComponent(id)}`;
  },

  /** A draft has no number of ours yet: it reads "Not numbered" in grey, and its source is on hover. */
  draftInboxRow(draft) {
    const name = draft.supplier || draft.filename || "Invoice draft";
    return {
      key: `draft:${draft.id}`,
      values: { supplier: name, no: draft.number, total: draft.total, doc: "", due: "" },
      cells: {
        doc: this.openButton("Not numbered", { muted: true }),
        supplier: UI.tableText(name),
        no: this.esc(draft.number || "—"),
        due: "—",
        status: UI.statusChip("Received", "waiting", { act: false, reason: `Not booked yet: read from ${this.draftSource(draft).toLowerCase()}${draft.filename ? ` (${draft.filename})` : ""}. Check the number, date and order line` }),
        total: draft.total == null || draft.total === "" ? "—" : UI.listMoney(draft.total),
        actions: this.nextButton(this.canBook() ? "Confirm" : "View"),
      },
    };
  },

  draftSource(draft) {
    const source = { upload: "Upload", email: "Email", portal: "Supplier portal" };
    return draft.path === "qr" ? "E-invoice QR" : source[draft.source] || "Document";
  },

  /** A held invoice whose price is above the order sits with the buyer, who contacts the supplier and accepts or rejects it. */
  isPriceHold(invoice) {
    return invoice.status === "blocked" && (invoice.block === "price" || /^price/i.test(invoice.block_why?.cause || ""));
  },

  /** Who a held invoice sits with, when it is not Finance: the buyer for a price hold. `name` may be empty. */
  holdOwner(invoice, release = null) {
    if (this.isPriceHold(invoice)) return { elsewhere: true, name: invoice.buyer || invoice.buyer_name || release?.approver_name || "the buyer" };
    return { elsewhere: false, name: "" };
  },

  /** The word on the row's button: what this person does next with the invoice; View when nothing is due. */
  nextVerb(r, facts) {
    if (facts.returned.has(r.id)) return "Review";
    if (this.waitingForGoods(r) || this.isPriceHold(r)) return "View";
    if (r.status === "blocked") return "Follow up";
    if (r.to_check) return this.canBook() && !r.goods_arrived ? "Confirm" : "Review";
    if (r.status === "approved" && facts.toPay?.has(r.id) && Auth.can("payment.propose")) return "Add to run";
    return "View";
  },

  /**
   * One word for a register row, and whether someone must act on it now (a pill) or not (plain words), with the reason
   * for the hover. The list, the search and the tests all read this one place.
   */
  rowState(r, facts) {
    const returned = facts.returned.get(r.id);
    if (r.status === "approved" && returned) {
      return { word: "Returned by the bank", act: true, tone: "rejected", reason: `${returned.payment} returned ${UI.date(returned.date, { short: true })}: ${returned.reason}` };
    }
    if (r.status === "blocked") {
      const why = r.block_why || {};
      const detail = UI.displayText(why.detail || "");
      const reason = [why.words, detail && detail !== why.words ? detail : ""].filter(Boolean).join(": ");
      if (this.waitingForGoods(r)) return { word: "On hold", act: false, reason: `${reason}. Matched again by itself when the goods arrive.` };
      const owner = this.holdOwner(r);
      return { word: "On hold", act: !owner.elsewhere, tone: "held", reason: owner.elsewhere ? `${UI.withWho(owner.name)}. ${reason}` : reason };
    }
    if (r.status === "approved" && facts.toPay && !facts.toPay.has(r.id)) return { word: "In a payment run", act: false, tone: "sent", reason: "" };
    const word = this.STATUS[r.status] || Terms.plain(r.status);
    return { word, act: false, tone: "draft", reason: r.status === "approved" && r.due_date && r.due_date <= this.today() ? "Due today or past and in no payment run" : word };
  },

  listRow(r, facts, viewKey = "open") {
    const orders = (r.orders || []).map((no) => this.orderLink(no, false)).join(" ") || '<span class="cell-muted">Without an order</span>';
    const supplier = r.supplier && r.supplier !== r.supplier_code ? r.supplier : this.supplierWord();
    const state = this.rowState(r, facts);
    const late = r.due_date && r.due_date <= this.today() && !["paid", "cancelled"].includes(r.status);
    const verb = this.nextVerb(r, facts);
    return {
      key: r.id,
      values: { supplier: r.supplier, no: r.number, due: r.due_date, received: r.received_on,
        orders: (r.orders || []).join(" "), total: r.total, status: r.status, doc: r.id, buyer: r.buyer },
      cells: {
        doc: this.openButton(r.id),
        // the supplier cell also carries the orders, so a search for an order number finds the invoice; the code is on hover
        supplier: UI.tableText(supplier, "", [supplier, r.supplier_code, (r.orders || []).join(", ")].filter(Boolean).join(" · ")) +
          (r.orders?.length ? `<span class="sr-only"> ${this.esc(r.orders.join(" "))}</span>` : ""),
        no: UI.tableText(r.number || "—"),
        orders,
        due: r.due_date ? `<span${late ? ' class="is-late"' : ""}>${this.esc(UI.listDate(r.due_date))}</span>` : "—",
        status: UI.statusChip(state.word, state.tone || "draft", { act: state.act, reason: state.reason }),
        total: UI.listMoney(r.total),
        actions: verb === "Add to run" ? this.nextButton(verb, "#/payments?view=to-pay") : this.nextButton(verb),
      },
    };
  },

  /** Only the goods are missing: not a fault of the invoice, so no red hold. It is still unpayable. */
  waitingForGoods(invoice) {
    return invoice.status === "blocked" && Boolean(invoice.block_why?.waiting);
  },

  /** The status in the record header: always the pill, the same word as the list. */
  headerStatus(invoice, facts = { returned: new Map(), toPay: null }) {
    const state = this.rowState(invoice, facts);
    return UI.statusChip(state.word, state.tone || "draft", { act: true, reason: state.reason });
  },

  paintCounts(rows, filter, drafts = [], facts = { toPay: null }) {
    const ctx = { toPay: facts.toPay };
    for (const key of this.INBOX_TABS) {
      const count = filter.querySelector(`[data-s="${key}"] span`);
      if (!count) continue;
      const view = this.VIEWS[key];
      count.textContent = String(rows.filter((row) => view.rows(row, ctx)).length + (view.drafts && key !== "all" ? drafts.length : 0));
      count.hidden = key === "all" ? false : count.textContent === "0";
    }
  },

  async paintClaims() {
    const box = document.getElementById("claimWrap");
    if (!box) return;
    if (!Auth.can("invoice.view", "po.create")) return; // an approver without the invoice register is not sent a refusal to read
    try {
      const claims = await API.getJSON("/api/recovery-claims");
      if (!claims.length || !document.body.contains(box)) { box.innerHTML = ""; return; }
      const gst = (c) => `Taxable ${UI.money(c.taxable, true)} · CGST ${UI.money(c.cgst, true)} · SGST ${UI.money(c.sgst, true)} · IGST ${UI.money(c.igst, true)}`;
      box.innerHTML = UI.card({
        title: `Recovery claims (${claims.length})`,
        body: UI.dataTable({
          label: "Recovery claims", worklist: true, empty: "No recovery claims",
          columns: [{ key: "no", label: "Number", type: "doc" }, { key: "supplier", label: this.supplierWord() },
            { key: "order", label: "Order", type: "doc" }, { key: "qty", label: "Qty", type: "qty" },
            { key: "status", label: "Status", type: "status" }, { key: "total", label: "Total", type: "money" }, UI.nextStepColumn()],
          rows: claims.map((c) => ({
            key: c.no, values: { total: c.total, qty: c.qty },
            cells: { no: this.docNo(c.no), supplier: UI.tableText(c.supplier), order: this.orderLink(c.po_no),
              qty: this.esc(formatQty(c.qty)),
              status: UI.statusChip(Terms.plain(c.status), "draft", { act: false, reason: [c.debit_note_no && `Debit note ${c.debit_note_no}`, (c.invoices || []).join(", ")].filter(Boolean).join(" · ") }),
              total: `<span title="${this.esc(gst(c))}">${UI.listMoney(c.total)}</span>`,
              actions: UI.nextStep("View", { href: `#/purchase-orders/${encodeURIComponent(c.po_no)}` }) },
          })),
        }),
      });
      UI.bindTable(box);
      UI.enhanceTables(box);
    } catch { if (document.body.contains(box)) box.innerHTML = ""; }
  },

  uploadBar() {
    return `<div class="page-actions" data-invoice-drop>
      <a class="btn btn-sm" id="newInvoice" href="#/invoices/new">Enter manually</a>
      <button type="button" class="btn btn-sm btn-primary" id="uploadInvoice"><i class="ti ti-upload" aria-hidden="true"></i>Upload invoices</button>
      <input type="file" multiple id="invFile" accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp" class="sr-only" aria-label="Invoice documents" tabindex="-1">
      <span id="invUploadResult" class="sr-only" role="status"></span>
    </div>`;
  },

  bindUpload(container) {
    const actions = container.querySelector("[data-invoice-drop]");
    if (!actions) return;
    const target = actions;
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
          const message = invoice ? "Already entered" : result.ok ? (result.data.supplier_code || result.data.supplier ? "Ready to check" : "Not read: supplier not on file. Enter it by hand") :
            FinKit.errorText(result, "The invoice could not be uploaded.");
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
    // a file dropped anywhere on the page is read too
    container.ondragover = (event) => { event.preventDefault(); };
    container.ondrop = (event) => { event.preventDefault(); void upload([...event.dataTransfer.files]); };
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

  // A line is ready for the totals preview only when order, line, quantity and price are all there and are numbers.
  previewReady(line) {
    const number = (value) => value != null && String(value).trim() !== "" && Number.isFinite(Number(value)) && Number(value) >= 0;
    return Boolean(line.po_no) && number(line.po_line_no) && number(line.qty) && number(line.unit_price);
  },

  // The percentage is the assistant's own sureness: it says nothing when no line matched or the totals are missing.
  readingNote(draft) {
    const lines = draft.lines || [];
    const missing = [];
    if (!lines.length || lines.every((line) => line.unmatched)) missing.push("no line was matched to an order line");
    const taxRead = ["taxable", "cgst", "sgst", "igst"].some((key) => draft[key] != null);
    if (draft.total == null || (!taxRead && draft.path !== "qr")) missing.push("the totals were not all read");
    if (missing.length) return `Check the lines and totals against the document: ${missing.join("; ")}`;
    return draft.confidence == null ? "Reading confidence unavailable"
      : `Reading confidence ${new Intl.NumberFormat("en-IN", { style: "percent" }).format(draft.confidence)}`;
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
    const confidence = this.readingNote(draft);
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
    const editable = this.canBook() && ["pending", "needs_person"].includes(draft.status);
    const noLines = !draft.lines?.length;
    const manualHref = `#/invoices/new?fromDraft=${encodeURIComponent(id)}`;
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
      </tbody></table></div>` : UI.recordEmpty("No lines were read") + (editable ? `<a class="btn" href="${manualHref}">Enter manually from this draft</a>` : "");
    const taxFields = [["Taxable", "taxable", "taxable_total"], ["CGST", "cgst"], ["SGST", "sgst"], ["IGST", "igst"], ["Total", "total"]];
    const tax = UI.facts(taxFields.map(([label, key, source]) => [label,
      `${UI.money(draft[key], true)} ${chip(draft[key], source || key)}`]));
    const shown = [...new Set([...problems, ...(draft.warnings || [])])]; // warnings are what Enter invoice would refuse or cancel
    const warnings = shown.length ? UI.callout("warning", "Check against the document",
      `<ul class="u-list">${shown.map((problem) => `<li>${this.esc(problem)}</li>`).join("")}</ul>`) : "";
    const noted = (draft.assumptions || []).length ? UI.callout("info", "Noted while reading",
      `<ul class="u-list">${draft.assumptions.map((note) => `<li>${this.esc(note)}</li>`).join("")}</ul>`) : "";
    const checkForm = `<form id="draftReviewForm" class="u-stack">
      <p class="cell-muted u-m-0">${readSource} · ${confidence}</p>
      ${warnings}
      ${noted}
      ${UI.tabs("draftTabs", [
        { key: "header", label: "Header", html: header },
        { key: "lines", label: "Lines", count: draft.lines?.length, html: lines },
        { key: "tax", label: "Totals & tax", html: tax },
      ], "header")}
      ${editable ? UI.formActions({ primary: `<button type="${noLines ? "button" : "submit"}" class="btn btn-primary" id="draftConfirm">${noLines ? "Enter manually" : "Enter invoice"}</button>`,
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
    // nothing to enter here without lines: the manual form takes the header (a plain button, so the empty fields do not block it)
    if (noLines) box.querySelector("#draftConfirm").addEventListener("click", () => { location.hash = manualHref; });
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
          if (!res.ok) throw new Error(FinKit.errorText(res, "The draft was not dismissed."));
          UI.actionToast({ outcome: "Invoice draft dismissed", detail: fileTitle,
            next: { message: "Removed from To check" }, href: "#/invoices" });
          onDismiss();
        } catch (error) { note.textContent = FinKit.errorText(error, "The draft was not dismissed."); }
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
          note.textContent = FinKit.errorText(res, "The invoice was not entered.");
        } catch { note.textContent = "The invoice could not be entered. Check your connection and try again."; }
      });
    });
    UI.enhanceTables(box);
    UI.enhanceTables(preview);
  },

  async renderEntry(container, po, fromDraft) {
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
      if (event.target.value === "non_po") this.renderBillEntry(container, fromDraft);
      else this.renderOrderEntry(container, po);
    });
    if (!fromDraft) { await this.renderOrderEntry(container, po); return; }
    document.getElementById("invKind").value = "non_po"; // an emailed bill with no order lines is entered as a bill
    await this.renderBillEntry(container, fromDraft);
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
    let waiting = false; // a preview is scheduled or in flight
    // Drops a pending or in-flight preview: its answer is ignored, so it can never repaint over a newer state.
    const cancelPreview = () => { clearTimeout(timer); previewTurn += 1; waiting = false; };
    const previewTotals = () => {
      const gstin = box.querySelector("#invBG").value.trim();
      const place = /^[0-9]{2}/.test(gstin) ? gstin.slice(0, 2) : "";
      const placeName = ready.find((line) => line.place_of_supply === place)?.place_of_supply_name;
      box.querySelector("#invPlace").value = place ? placeName || place : "No data yet";
      const lines = selectedLines();
      if (lines.length && !lines.every((row) => this.previewReady(row))) { // still typing: keep the last totals
        if (waiting) { cancelPreview(); showTotals(null, "Totals update when each line has a quantity and price"); } // not for the older values
        return;
      }
      cancelPreview();
      const turn = previewTurn;
      if (!lines.length) {
        showTotals(null);
        return;
      }
      showTotals(null, "Updating totals…");
      waiting = true;
      timer = setTimeout(async () => {
        if (!totalCard.isConnected) return;
        const query = new URLSearchParams({ supplier: box.querySelector("#invSupplier").value });
        if (place) query.set("place", place);
        lines.forEach((line) => query.append("lines", [line.po_no, line.po_line_no, line.qty, line.unit_price].join(":")));
        try {
          const preview = await API.getJSON(`/api/invoicing/preview?${query}`);
          if (totalCard.isConnected && turn === previewTurn) { waiting = false; showTotals(preview); }
        } catch {
          if (totalCard.isConnected && turn === previewTurn) { waiting = false; showTotals(null, "Totals unavailable for these lines"); }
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
      cancelPreview(); // the preview must not answer over the save; the lines above are the latest form values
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
        note.textContent = FinKit.errorText(res, "The invoice was not entered.");
        if ((FinKit.errorText(res, "")).includes("may be the same bill")) document.getElementById("orderDup").hidden = false;
      } catch { note.textContent = "The invoice could not be entered. Check your connection and try again."; }
      finally { save.disabled = false; save.textContent = "Save and match"; }
      previewTotals(); // not entered: bring the totals back for the form as it stands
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
    if (!res.ok) throw new Error(FinKit.errorText(res, "The document could not be uploaded."));
    return res.data.id;
  },

  /** The header of a draft that has no lines: what the bill form starts with, and its source document as the bill copy. */
  async draftForBill(id) {
    try {
      const draft = await API.getJSON(`/api/invoice-drafts/${encodeURIComponent(id)}`);
      const copy = draft.document_id ? await FinanceDisplay.file(draft.document_id).catch(() => null) : null;
      return { draft, copy };
    } catch { return { draft: null, copy: null }; }
  },

  async renderBillEntry(container, fromDraft) {
    const box = document.getElementById("entryBox");
    if (!box) return;
    const { draft, copy: draftCopy } = fromDraft ? await this.draftForBill(fromDraft) : {};
    let vendors = [];
    try { vendors = (await API.getJSON("/api/vendors?status=active")).map((vendor) => [vendor.code || vendor.id, vendor.name || vendor.legal_name]); }
    catch { box.innerHTML = UI.errorState({ title: "Suppliers could not load", text: "Reload the page; if it still fails, tell your administrator." }); return; }
    if (!box.isConnected || container.querySelector("#invKind")?.value !== "non_po") return; // the person has left or changed the basis
    const line = (price = "") => `<tr><td><input class="bl-desc" placeholder="What was supplied" aria-label="Line description"></td><td><input class="bl-qty" type="number" min="0.0001" max="${this.esc(AppConfig.inputPolicy.max_input_quantity || "")}" step="0.0001" value="1" aria-label="Line quantity"></td><td><input class="bl-price" type="number" min="0" step="any" value="${this.esc(price)}" aria-label="Line unit price"></td><td><input class="bl-rate" type="number" min="0" step="any" placeholder="GST %" aria-label="Line GST rate"></td><td><button type="button" class="icon-btn" data-remove-bill-line aria-label="Remove item" title="Remove item"><i class="ti ti-trash" aria-hidden="true"></i></button></td></tr>`;
    box.innerHTML = UI.card({
      title: "Bill Without a Purchase Order",
      body: `<form id="billInvoiceForm">
        <div class="form-grid">
          <label>${this.supplierWord()}<select id="blSupplier">${vendors.map(([code, name]) => `<option value="${this.esc(code)}"${code === draft?.supplier_code ? " selected" : ""}>${this.esc(name)}</option>`).join("")}</select></label>
          <label>Supplier's bill number<input id="blNo" value="${this.esc(draft?.number || "")}" required></label>
          ${FinanceDisplay.dateField({ label: "Bill date", id: "blDate", value: draft?.date || this.today(), max: this.today(), min: AppConfig.inputPolicy.earliest_invoice_date })}
          <label>Category<select id="blCategory"></select></label>
          <label>${UI.label("cost_centre", "Cost centre")}<input id="blCC"></label>
          <label>GL account<input id="blGL"></label>
        </div>
        <p id="blLimit" class="help"></p>
        <div class="table-wrap u-mt-3"><table class="data-table"><thead><tr><th>Description</th><th>Quantity</th><th>Unit price</th><th>GST %</th><th></th></tr></thead><tbody>${line(draft?.taxable ?? "")}</tbody></table></div>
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
    if (draftCopy) { // the draft's own document goes in as the bill copy
      const attached = new DataTransfer();
      attached.items.add(new File([draftCopy.blob], draftCopy.filename || draft.filename || "bill", { type: draftCopy.blob.type }));
      document.getElementById("blCopy").files = attached.files;
    }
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
        if (res.ok) {
          if (fromDraft) { // the invoice exists now: a failed dismissal must not look like a failed entry
            await API.postJSON(`/api/invoice-drafts/${encodeURIComponent(fromDraft)}/dismiss`, { note: `Entered manually as ${res.data.invoice}` }).catch(() => null);
          }
          this.entered(res.data);
          return;
        }
        note.textContent = FinKit.errorText(res, "The bill was not entered.");
        if ((FinKit.errorText(res, "")).includes("may be the same bill")) document.getElementById("blDup").hidden = false;
      } catch (error) { note.textContent = FinKit.errorText(error, "The bill could not be entered."); }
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

  async renderDetail(container, id) {
    const turn = Router.turn;
    const back = UI.backLink("#/invoices", this.pluralLabel("invoice", "Invoices"));
    container.innerHTML = `<div class="page-header">${back}<h1>${this.docNo(id)}</h1></div>${UI.loadingState(4, "Loading invoice")}`;
    let i;
    try {
      // the server gives the variance to an invoice permission, or to the buyer whose price hold it is; asking
      // otherwise (a buyer who has accepted the price) is a refusal in the browser's console
      const invoiceReader = Auth.can("invoice.view", "invoice.book", "invoice.match", "invoice.approve");
      const [record, early] = await Promise.all([
        API.getJSON(`/api/invoices/${encodeURIComponent(id)}`), invoiceReader ? PriceVariance.read("invoices", id) : null,
      ]);
      const ppv = early ?? (record.can_decide_price ? await PriceVariance.read("invoices", id) : null);
      i = { ...record, ppv };
      i.returned = await this.readReturned(i);
      i.buyer_name = this.isPriceHold(i) ? await this.buyerOf(i) : "";
    } catch (error) {
      if (container.isConnected && turn === Router.turn) container.innerHTML = `<div class="page-header">${back}<h1>${this.docNo(id)}</h1></div>${error && error.status === 403
        ? UI.noAccess({ what: "this invoice" })
        : UI.errorState({ title: "This invoice could not load", text: "It may not exist, or try again in a moment.", action: `<a class="btn" href="#/invoices">Back to invoices</a>` })}`;
      return;
    }
    if (!container.isConnected || turn !== Router.turn) return;
    if (this.detailRecord !== id) this.detailTab = Router.context?.params?.tab || (i.status === "blocked" || i.match?.length ? "match" : "items");
    this.detailRecord = id;
    this.drawDetail(container, i);
    Nav.loadFinanceCounts?.();
  },

  /** The payment the bank sent back for an approved invoice that is in no run: its number, run, date and the bank's reason. */
  async readReturned(i) {
    if (i.status !== "approved" || i.payment?.run || !PaymentsView.canRead()) return null;
    return (await this.readPaymentFacts()).returned.get(i.id) || null;
  },

  /** The buyer of the invoice's order, for a price hold that sits with the buyer ("" when the role may not read orders). */
  async buyerOf(i) {
    if (i.block_why?.with?.name) return i.block_why.with.name;
    if (i.release?.role === "Buyer" && i.release.approver_name) return i.release.approver_name;
    const order = (i.lines || []).find((line) => line.po_no)?.po_no;
    if (!order || !Auth.can("po.create", "po.approve", "po.send", "grn.create", "invoice.view", "audit.view")) return "";
    try { return (await API.getJSON("/api/purchase-orders")).find((row) => row.id === order)?.buyer_name || ""; } catch { return ""; }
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
    return name ? `Read only · ${this.esc(UI.you(name))}` : "Read only";
  },

  /** The action bar: one primary action for the person, a reason field only when an action needs it. In the page
   * header (`header`) it returns {primary, more}: one button, the rest under More, one word each. */
  detailActions(i, { decisionOnly = false, header = false } = {}) {
    const noteApprove = ["credit_note", "debit_note"].includes(i.type) && i.status === "received" && Auth.can("invoice.approve");
    const actions = [];
    const more = [];
    let primary = false;
    const cls = () => { if (primary) return "btn"; primary = true; return "btn btn-primary"; };
    // in the header the first action is the one primary button and the rest are More rows (an icon each, the red ones
    // last); the ids stay, the handlers find them there
    const act = (id, label, icon, { danger = false, quiet = false } = {}) => header && (primary || danger || quiet)
      ? UI.moreItem(label, { id, icon, danger })
      : `<button type="button" class="${danger ? "btn btn-danger" : cls()}" id="${id}"><i class="ti ti-${icon}" aria-hidden="true"></i>${this.esc(label)}</button>`;
    // a price hold sits with the buyer: Finance has no button for it, and the ways to clear it are rows on the Checks tab
    const holder = this.holdOwner(i, i.release);
    const sitsElsewhere = holder.elsewhere && holder.name !== Auth.me?.display_name;
    const ways = header && this.isPriceHold(i);
    if (header && i.payment?.can_plan && !i.returned) actions.push(act("invPlanPayment", "Add to run", "calendar-plus"));
    if (i.can_authorise) actions.push(act("invAuthorise", "Authorise", "check"));
    if (i.can_approve || noteApprove) actions.push(act("invApprove", i.type === "invoice" ? "Approve" : "Approve note", "check"));
    if (i.can_authorise || i.can_approve) more.push(act("invReject", "Reject", "circle-x", { danger: true }));
    if (!decisionOnly && i.status === "blocked" && (this.canMatch() || Auth.can("invoice.approve")) && !(header && sitsElsewhere)) {
      actions.push(act("invContact", "Contact supplier", "mail"));
    }
    if (i.can_act && !decisionOnly) {
      if (i.release && i.release.allowed && !ways) actions.push(act("invRelease", "Propose release", "lock-open"));
      if (i.status === "blocked") (header ? more : actions).push(header ? UI.moreItem("Analyse hold", { id: "invExplain", icon: "sparkles" })
        : `<button type="button" class="btn" id="invExplain"><i class="ti ti-sparkles" aria-hidden="true"></i>Analyse hold</button>`);
      actions.push(act("invRematch", "Match again", "refresh", { quiet: true }));
      more.push(act("invCancel", "Cancel invoice", "circle-x", { danger: true }));
    }
    if (!decisionOnly && this.canWithdraw(i)) more.push(act("invWithdraw", "Withdraw approval", "arrow-back-up", { quiet: true }));
    const notes = !decisionOnly && this.canBook() && i.type === "invoice" && i.kind !== "non_po" && !["cancelled", "paid"].includes(i.status);
    if (notes && !ways) {
      (header ? more : actions).push(header ? UI.moreItem("Enter credit note", { id: "invCredit", icon: "receipt-refund" })
        : `<button type="button" class="btn" id="invCredit">Credit note</button>`);
      (header ? more : actions).push(header ? UI.moreItem("Raise debit note", { id: "invDebit", icon: "receipt" })
        : `<button type="button" class="btn" id="invDebit">Debit note</button>`);
    }
    if (header) {
      const main = actions.find((html) => html.includes('class="btn btn-primary"')) || "";
      return { primary: main, more: FinKit.moreOrder([...actions.filter((html) => html !== main), ...more]) };
    }
    actions.push(...more);
    const actionGroup = actions.length ? UI.pageActions(actions[0], actions.slice(1)) : "";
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

  /** The header's facts (the header shows five at most): the supplier's own invoice and date, the order, the goods receipt, the due date. */
  recordFacts(i) {
    const orders = [...new Set((i.lines || []).map((line) => line.po_no).filter(Boolean))];
    const isBill = i.type === "invoice" && i.kind === "po";
    const late = i.due_date && i.due_date <= this.today() && !["paid", "cancelled"].includes(i.status);
    return [
      ["Supplier's invoice", this.esc(i.number)],
      ["Invoice date", i.date ? UI.date(i.date) : ""],
      ["Order", orders.length ? orders.map((no) => this.orderLink(no)).join(", ") : i.kind === "non_po" ? "Without an order" : "None"],
      isBill ? ["Receipt", i.receipts?.length ? i.receipts.map((no) => UI.documentNumber(no)).join(", ") : "None yet"] : ["", ""],
      ["Due", i.due_date ? (late ? `<span class="fin-late-text">${UI.date(i.due_date)}</span>` : UI.date(i.due_date)) : "Not set"],
    ];
  },

  /** The state the record shows, read through the same words as the list (a payment the bank returned is its own state). */
  recordState(i) {
    return this.rowState(i, { toPay: null, returned: new Map(i.returned ? [[i.id, i.returned]] : []) });
  },

  /**
   * The trail of the invoice (style A): Received, Match, Approval, Payment run, Paid, from the server's status. A bill
   * without an order and a credit or debit note have no Match; a note is not paid. The hold names whom it waits for.
   */
  recordSteps(i) {
    const status = i.status;
    const after = (...states) => states.includes(status);
    const matchable = i.type === "invoice" && i.kind !== "non_po";
    const why = i.block_why || {};
    const waitingGoods = this.waitingForGoods(i);
    const holder = this.holdOwner(i, i.release);
    const day = (iso) => iso ? UI.date(iso, { short: true }) : "";
    const steps = [{ name: "Received", state: "done", lines: [day(i.received_on)] }];
    if (matchable) {
      const matched = after("matched", "awaiting_approval", "approved", "part_paid", "paid");
      const holdLine = holder.elsewhere ? this.esc(UI.withWho(holder.name)) : why.waiting_for ? this.esc(UI.withWho(why.waiting_for)) : "";
      steps.push({
        name: "Match", state: matched ? "done" : status === "blocked" ? (waitingGoods ? "now" : "late") : status === "cancelled" ? "todo" : "now",
        lines: matched ? ["Within tolerance"] : status === "blocked" ? [{ text: this.esc(why.words || "On hold"), tone: waitingGoods ? "" : "red",
          title: UI.displayText(why.detail || why.words || "") }, holdLine] : [],
      });
    }
    const approved = after("approved", "part_paid", "paid");
    const decider = this.deciderOf(i);
    steps.push({ name: "Approval", state: approved ? "done" : after("awaiting_authorisation", "awaiting_approval") ? "now" : "todo",
      lines: !approved && decider && !after("blocked", "received") ? [this.esc(UI.you(decider))] : [] });
    if (i.type === "invoice") {
      const run = i.payment?.run;
      const paidRun = (i.payment?.recorded || []).at(-1)?.run_no;
      const returned = i.returned;
      steps.push({
        name: "Payment run", href: (run || paidRun) && PaymentsView.canRead() ? PaymentsView.runHref(run || paidRun) : "",
        state: returned ? "late" : after("paid", "part_paid") || run ? (status === "paid" ? "done" : "now") : approved ? "now" : "todo",
        lines: returned ? [{ text: `Returned ${day(returned.date)}`, tone: "red" }, { text: this.esc(returned.reason), tone: "red", title: returned.reason }]
          : run ? [this.esc(run)] : paidRun ? [this.esc(paidRun)] : [],
      });
      const late = i.due_date && i.due_date <= this.today() && status !== "paid";
      steps.push({ name: "Paid", state: status === "paid" ? "done" : status === "part_paid" ? "part" : "todo",
        lines: status === "paid" || !i.due_date ? [] : [{ text: `Due ${UI.date(i.due_date)}`, tone: late ? "red" : "" }] });
    }
    if (status === "cancelled") return [steps[0], { name: "Cancelled", state: "stop", lines: [] }];
    return steps;
  },

  /** The one sentence under the trail: the state, what is wrong, and whom it waits for, in the server's own facts. */
  recordSentence(i) {
    const esc = (value) => this.esc(value);
    const why = i.block_why || {};
    const detail = esc(UI.displayText(why.detail || why.words || ""));
    const since = i.received_on ? ` · since ${UI.date(i.received_on, { short: true })}` : "";
    if (i.status === "cancelled") return "<b>Cancelled</b>";
    if (i.status === "paid") return `<b>Paid</b>${(i.payment?.recorded || []).at(-1)?.value_date ? ` · ${UI.date(i.payment.recorded.at(-1).value_date)}` : ""}`;
    if (i.returned) {
      return `<b>Late since ${i.due_date ? UI.date(i.due_date, { short: true }) : "its due date"}</b> · <span class="is-red">the bank returned it: ${esc(String(i.returned.reason).replace(/^Bank returned the transfer\.\s*/i, ""))}</span>`
        + ` · <span class="is-with">needs ${esc(i.supplier)}'s correct bank details first</span>`;
    }
    if (i.status === "blocked") {
      const holder = this.holdOwner(i, i.release);
      const who = holder.elsewhere ? holder.name : why.waiting_for || "Finance";
      return `<b>On hold</b> · <span class="${this.waitingForGoods(i) ? "" : "is-red"}">${detail}</span>${since} · <span class="is-with">${esc(UI.withWho(who, { lower: true }))}</span>`;
    }
    const decider = this.deciderOf(i);
    const word = this.STATUS[i.status] || Terms.plain(i.status);
    const next = this.recordNext(i);
    const late = i.due_date && i.due_date <= this.today();
    return `<b>${esc(word)}</b>${i.status === "approved" && i.due_date ? ` · <span class="${late ? "is-red" : ""}">due ${UI.date(i.due_date)}</span>` : ""}`
      + (decider ? ` · <span class="is-with">${esc(UI.withWho(decider, { lower: true }))}</span>` : next ? ` · ${esc(next)}` : "");
  },

  /** The trail card: steps, the one sentence, and the record's one primary button (Ask for new bank details for a returned payment). */
  recordTrailCard(i, primary) {
    const asks = i.returned && Auth.can("supplier.verify_bank")
      ? '<button type="button" class="btn btn-primary" id="invAskBank">Ask for new bank details</button>' : "";
    return UI.trailCard({ label: "Invoice progress", steps: this.recordSteps(i), status: this.recordSentence(i), action: asks || primary });
  },

  /** The item lines with a total row; the tax at source to confirm sits underneath when there is any. */
  itemsTab(i) {
    const rows = (i.lines || []).map((line) => ({
      key: line.line_no,
      values: { qty: line.qty, price: line.unit_price, taxable: line.taxable },
      cells: {
        item: UI.tableText(line.name || "Item"),
        po: line.po_no ? this.orderLink(line.po_no) : "—",
        qty: `${this.esc(formatQty(line.qty))} ${this.esc(UI.unit(line.uom))}`,
        price: UI.listMoney(line.unit_price), gst: this.rate(line.gst_rate), taxable: UI.listMoney(line.taxable),
      },
    }));
    const table = FinKit.table({
      label: "Invoice items", worklist: true,
      columns: [{ key: "item", label: "Item" }, { key: "po", label: "PO no.", type: "doc" }, { key: "qty", label: "Qty", type: "qty" },
        { key: "price", label: "Rate", type: "money" }, { key: "gst", label: "GST", type: "qty" }, { key: "taxable", label: "Amount", type: "money" }],
      rows, foot: { item: "Total", taxable: UI.listMoney(i.taxable) },
    });
    const totals = this.docTotals([["Taxable", i.taxable], ["CGST", i.cgst], ["SGST", i.sgst], ["IGST", i.igst], ["Round off", i.round_off], ["Total", i.total]]);
    return `<div class="u-stack" data-invoice-match>${table}${totals}<div id="invTds"></div></div>`;
  },

  drawDetail(container, i) {
    const id = i.id;
    const blocked = i.status === "blocked";
    const { primary, more } = this.detailActions(i, { header: true });
    const documents = i.documents || [];
    const orders = [...new Set((i.lines || []).map((line) => line.po_no).filter(Boolean))];
    const failed = this.checkRows(i).filter((row) => row.failed).length;
    // the Tracker is the buying case's chain (/api/trace/tree knows requests, quotation requests and orders): the invoice's order opens it
    const tabs = [
      { key: "match", label: "Checks", count: blocked && failed ? `${failed} failed` : "", html: this.matchTab(i) },
      { key: "items", label: "Items", count: i.lines?.length || 0, html: this.itemsTab(i) },
      { key: "attachments", label: "Attachments", count: documents.length, html: this.documentTab(i) },
      ...(orders.length ? [TrackerTab.tab(orders[0])] : []),
      { key: "history", label: "History", html: `<div class="u-stack">${this.approvalAndBudget(i)}<div data-inv-history></div></div>` },
    ];
    const state = this.recordState(i);
    container.innerHTML = `
      ${UI.backLink("#/invoices", this.pluralLabel("invoice", "Invoices"))}
      <div class="rec-page">
        ${UI.recordHeader({
          number: id, title: i.supplier || "Invoice", value: UI.listMoney(i.total),
          status: UI.statusChip(state.word, state.tone || "draft", { act: true, reason: state.reason }),
          facts: this.recordFacts(i), primary: "", more,
        })}
        ${this.recordTrailCard(i, primary)}
        <div id="invNote" class="field-error text-sm" role="status"></div>
        ${FinKit.tabsCard("invoiceTabs", tabs, this.detailTab)}
      </div>`;
    const rememberTab = (event) => {
      if (event.target.dataset.tab) this.detailTab = event.target.dataset.tab;
    };
    container.querySelector("#invoiceTabs")?.addEventListener("focusin", rememberTab);
    container.querySelector("#invoiceTabs")?.addEventListener("click", rememberTab);
    this.wireDetail(container, i);
    container.querySelector("#invAskBank")?.addEventListener("click", (event) => this.askBankDetails(event.currentTarget, container, i));
    container.querySelector("#invPlanPayment")?.addEventListener("click", async () => {
      if (!await UI.confirmAction({ title: "Open the payment planner?",
        message: "Review the invoices in the payment window before proposing the run." })) return;
      const today = businessToday();
      const on = i.payment.pay_by > today ? i.payment.pay_by : today;
      location.hash = `#/payments/due?on=${encodeURIComponent(on)}`;
    });
    DocTimeline.mount(container.querySelector("[data-inv-history]"), `/api/invoices/${encodeURIComponent(id)}/timeline`,
      "Nothing has happened to this invoice yet.", id);
    if (orders.length) void TrackerTab.mount(container).then(() => this.markInvoiceInTracker(container, id));
    this.bindMatch(container);
    FinanceDisplay.bindDownloads(container, `#/invoices/${encodeURIComponent(id)}`);
    this.loadInvoiceTds(id);
    if (blocked) this.loadDiagnosis(container, id, i);
    UI.enhanceTables(container);
  },

  /** Ask the supplier for new bank details: an emailed link to update the account; the new details go through the bank account check. */
  async askBankDetails(button, container, i) {
    if (!await UI.confirmAction({ title: `Ask ${i.supplier} for new bank details?`,
      message: "They get an emailed link to update the account. The new details are checked before any payment goes to them.", confirmLabel: "Ask for new bank details" })) return;
    await this.busy(button, async () => {
      const note = container.querySelector("#invNote");
      try {
        const res = await API.postJSON(`/api/invoices/${encodeURIComponent(i.id)}/ask-bank-details`, {});
        if (!res.ok) { note.textContent = FinKit.errorText(res, "The request was not sent."); return; }
        UI.actionToast({ number: i.id, outcome: "New bank details asked for", next: { message: `${i.supplier} was sent a link to update the account` }, href: `#/invoices/${encodeURIComponent(i.id)}` });
      } catch { note.textContent = "The request did not reach the server. Check your connection and try again."; }
    });
  },

  /** The Tracker opens on the order's chain; this invoice is the highlighted document in it. */
  markInvoiceInTracker(container, id) {
    const docs = [...container.querySelectorAll("[data-tracker] .trk-doc")];
    const mine = docs.find((doc) => doc.textContent.includes(id));
    if (!mine) return;
    docs.forEach((doc) => { doc.classList.remove("is-current"); doc.removeAttribute("aria-current"); });
    mine.classList.add("is-current");
    mine.setAttribute("aria-current", "true");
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
            release: "Release requested", rematch: "Match recorded", cancel: "Cancelled", "withdraw-approval": "Approval withdrawn",
            "amend-po": res.data.status === "applied" ? "Amendment approved automatically" : "Amendment sent for approval",
            "ask-supplier": "Supplier asked",
            "price-decision": body?.decision === "reject" ? "Price rejected, supplier asked" : res.data.status === "pending" ? "Price acceptance waiting" : "Price accepted" };
          const next = { approve: this.nextStep(res.data.status) || "Decision recorded on the invoice",
            reject: "Rejection recorded on the invoice", authorise: this.nextStep(res.data.status) || "Awaiting invoice approval",
            release: "Waiting for release approval", rematch: this.nextStep(res.data.status) || "See the updated match",
            cancel: "Cancellation recorded on the invoice", "withdraw-approval": "Blocked with your reason; match it again or release it",
            "amend-po": res.data.reason || "Waiting for the order amendment to be approved",
            "ask-supplier": "Held until the corrected invoice or credit note arrives",
            "price-decision": body?.decision === "reject" ? "Held until the corrected invoice or credit note arrives" : "The invoice goes back to Finance once the hold is released" }[verb];
          if (onDecision) onDecision(outcomes[verb], res.data, next);
          else {
            UI.actionToast({ number: id, outcome: outcomes[verb], next: res.data.next || { message: next },
              href: `#/invoices/${encodeURIComponent(id)}` });
            reload();
          }
          return;
        }
        fail(FinKit.errorText(res, "That did not work."));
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
      field("invAdvice").hidden = false;
      UI.showTabOf(field("invAdvice"));
      field("invQSubject").focus();
    }));
    on("invExplain", (button) => this.busy(button, async () => {
      note.textContent = "Looking into it…";
      try {
        const res = await API.postJSON(`/api/invoices/${encodeURIComponent(id)}/explain`, {});
        note.textContent = res.ok ? "" : (FinKit.errorText(res, "That did not work."));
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
    on("invWithdraw", (button) => decide(button, `Withdraw the approval of ${i.number || id}?`, "withdraw-approval", true));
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
    // the buyer's decision on a price hold (owner 9 and 11 Dec): a reason either way
    const priceDecision = async (button, decision, title) => {
      const values = await this.decisionDialog(title, { required: true, release: false });
      if (values && button.isConnected) await post(button, "price-decision", { decision, reason: values.text });
    };
    on("invPriceAccept", (button) => priceDecision(button, "accept", `Accept the invoiced price for ${i.number || id}?`));
    on("invPriceReject", (button) => priceDecision(button, "reject", `Reject the price and ask ${i.supplier} for a credit note or a corrected invoice?`));
    on("invPriceAmend", async (button) => {
      const values = await this.decisionDialog(`Propose a change to the order for ${i.number || id}?`, { required: true, release: false });
      if (values && button.isConnected) await post(button, "amend-po", { reason: values.text });
    });
    on("invCredit", () => showForm("creditNoteForm"));
    on("invDebit", () => showForm("debitNoteForm"));
    const enter = (button, path, body, done) => this.busy(button, async () => {
      note.textContent = "";
      try {
        const res = await API.postJSON(path, body);
        if (res.ok) { this.entered({ ...res.data, next: { message: done } }, "created"); return; }
        fail(FinKit.errorText(res, "The note was not entered."));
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

  /**
   * One row per check of each ordered line: what the order says, what was received, what the invoice says, what is allowed,
   * and the result. `failed` marks a check that did not pass (it counts on the tab). All figures are the server's.
   */
  checkRows(i) {
    const rows = [];
    const money = (value) => value == null ? "—" : UI.listMoney(value);
    const qty = (value, unit) => value == null ? "—" : this.esc(UI.quantity(value, unit));
    const lines = (i.lines || []).filter((line) => line.po_no);
    const result = (word, { failed = false, act = true, reason = "" } = {}) => UI.statusChip(word, failed ? "rejected" : "draft", { act: failed && act, reason });
    for (const line of lines) {
      const match = (i.match || []).findLast((row) => row.line_no === line.line_no);
      const b = match?.basis;
      if (!b) continue;
      const reasons = new Set(match.reasons || []);
      const unit = UI.unit(line.uom);
      const tag = lines.length > 1 ? ` · ${line.name}` : "";
      const priceBlocked = reasons.has("price_variance");
      const overReceipt = reasons.has("qty_over_received");
      const unconfirmed = reasons.has("service_not_confirmed");
      const goodsWait = overReceipt && this.waitingForGoods(i);
      const gstBlocked = reasons.has("gst_mismatch");
      const row = (key, cells, failed) => rows.push({ key: `${line.line_no}-${key}`, cells, failed });
      row("price", {
        check: UI.tableText(`Price per ${unit}${tag}`), order: money(b.order_rate), recv: "—", inv: money(b.billed_rate),
        allowed: UI.tableText(b.price_pct_limit != null ? `Up to ${this.rate(b.price_pct_limit)} and ${UI.money(b.price_abs_limit, true)} a line` : "—"),
        result: priceBlocked
          ? result(`${this.rate(b.rate_pct)} over`, { failed: true, reason: match.price_var ? `${UI.money(match.price_var, true)} a ${unit} over on ${formatQty(line.qty)} ${unit}` : "" })
          : result("Passes", { reason: UI.compareValues(match.price_var || "0", "0", true) > 0 ? "A higher price, within what is allowed" : "" }),
      }, priceBlocked);
      row("qty", {
        check: UI.tableText(`Quantity${tag}`), order: qty(b.ordered_qty, line.uom), recv: qty(b.received_qty, line.uom), inv: qty(line.qty, line.uom),
        allowed: UI.tableText(b.qty_pct_limit != null && Number(b.qty_pct_limit) ? `Up to ${this.rate(b.qty_pct_limit)} above what was accepted` : "Not above what was accepted"),
        result: unconfirmed ? result("Service not confirmed", { failed: true })
          : goodsWait ? result("Waiting for goods", { failed: true, act: false, reason: i.block_why?.detail || "" })
          : overReceipt ? result("Above received", { failed: true }) : result("Passes"),
      }, unconfirmed || overReceipt);
      if (match.gst) {
        row("gst", {
          check: UI.tableText(`GST${tag}`), order: this.rate(match.gst.order_rate ?? line.gst_rate), recv: "—",
          inv: i.reverse_charge ? this.rate(match.gst.invoice_rate ?? line.gst_rate) : money(match.gst.charged_total),
          allowed: UI.tableText("At the order's rate on the invoice value"),
          result: gstBlocked ? result("GST differs", { failed: true }) : result("Passes"),
        }, gstBlocked);
      }
    }
    const ordered = (i.match || []).map((row) => row.basis?.compared_taxable).filter((value) => value != null);
    if (lines.length && ordered.length === lines.length && i.order_difference != null) {
      const diff = Number(i.order_difference);
      rows.push({ key: "value", failed: false, cells: {
        check: UI.tableText("Value before GST"), order: money(FinKit.sumMoney(ordered)), recv: "—", inv: money(i.taxable), allowed: "—",
        result: diff > 0 ? `<span class="is-late">${this.esc(UI.money(String(Math.abs(diff)), true))} over</span>` : diff < 0 ? `${this.esc(UI.money(String(Math.abs(diff)), true))} under` : "Matches" } });
    }
    return rows;
  },

  checksTable(i) {
    const rows = this.checkRows(i);
    if (!rows.length) return "";
    return FinKit.table({
      label: "Checks", worklist: true, rows,
      columns: [{ key: "check", label: "Check", sort: false }, { key: "order", label: "Order", type: "money", sort: false },
        { key: "recv", label: "Received", type: "money", sort: false }, { key: "inv", label: "Invoice", type: "money", sort: false },
        { key: "allowed", label: "Allowed", sort: false, width: 210 }, { key: "result", label: "Result", type: "status", sort: false }],
    });
  },

  /**
   * The ways to clear a price hold, as rows: the server's `ways_to_clear` (each way and who decides, owner 11 Dec) and a
   * button for the person who may use it. The hold sits with the buyer (`can_decide_price`): Reject asks the supplier for
   * a credit note or a corrected invoice, Accept opens the price acceptance the rule names. Finance has no button on the
   * price itself; it enters the note or raises the debit note.
   */
  waysToClear(i) {
    const ways = i.ways_to_clear || [];
    if (!this.isPriceHold(i) || !ways.length) return "";
    const mayNote = this.canBook() && i.type === "invoice" && i.kind !== "non_po";
    const decide = Boolean(i.can_decide_price);
    const buttons = {
      ask_supplier: () => [decide && UI.nextStep("Reject", { id: "invPriceReject" }), mayNote && UI.nextStep("Enter note", { id: "invCredit" })],
      accept_price: () => [decide && UI.nextStep("Accept", { id: "invPriceAccept" })],
      amend_po: () => [decide && UI.nextStep("Amend order", { id: "invPriceAmend" })],
      debit_note: () => [mayNote && UI.nextStep("Raise note", { id: "invDebit" })],
    };
    const rows = ways.map((way) => {
      const list = (buttons[way.action]?.() || []).filter(Boolean);
      return { key: way.way, cells: {
        way: UI.tableText(UI.youIn(way.words)), who: UI.tableText(UI.youIn(way.decides)),
        actions: list.length > 1 ? `<div class="btn-row">${list.join("")}</div>` : list[0] || "" } };
    });
    return `<div class="fin-sub-head"><h3>Ways to clear the hold</h3><span class="fin-sub-note">one is enough</span></div>${FinKit.table({
      label: "Ways to clear the hold", worklist: true, rows,
      columns: [{ key: "way", label: "Way to clear the hold", sort: false }, { key: "who", label: "Who decides", sort: false, width: 380 }, UI.nextStepColumn()],
    })}`;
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
    const checks = i.lines?.some((line) => line.po_no) ? this.checksTable(i) : UI.card({
      title: i.kind === "non_po" ? "Bill totals" : "Note totals",
      body: this.docTotals([["Taxable", i.taxable], ["CGST", i.cgst], ["SGST", i.sgst], ["IGST", i.igst], ["Total", i.total]]),
    });
    return `
      ${blocked ? '<div id="invAiLine"></div>' : ""}
      <div data-invoice-match>${checks}</div>
      ${this.waysToClear(i)}
      ${facts.length ? `<div class="card card-body">${UI.facts(facts)}</div>` : ""}
      ${blocked ? '<div id="invAdvice" hidden></div>' : ""}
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
    if (i.lines.some((line) => line.po_no)) columns.push({ key: "ppv", label: "Price vs usual", numeric: true, sort: false });
    return `<div data-invoice-match>${UI.dataTable({
      label: threeWay ? "Three-way match" : "Invoice items", minWidth: threeWay ? 505 : 470, columns,
      rows: i.lines.map((line) => this.matchLine(i, line)),
    })}</div>`;
  },

  bindMatch(container) {
    // a credit note or a bill without an order shows a totals card here, not a table
    container.querySelectorAll("[data-invoice-match]").forEach((match) => {
      if (match.querySelector("[data-suite-table]")) UI.bindTable(match);
    });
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

  /** The supplier's documents: the evidence on this invoice, shown beside the list when the API gives the file. */
  documentTab(i) {
    const documents = i.documents || [];
    return documents.length ? `<ul class="u-plain-list u-text-sm">${documents.map((doc) =>
      `<li><button type="button" class="btn btn-sm" data-finance-file="${this.esc(doc.document_id)}"
        data-filename="${this.esc(doc.filename)}"><i class="ti ti-download" aria-hidden="true"></i>
        ${this.esc(doc.filename)}</button></li>`).join("")}</ul>` : UI.recordEmpty("No supplier document on file.");
  },

  /** The supplier query: the diagnosis's draft of the message, ready to send. Only a person who may query sees it. */
  showInvoiceAdvice(diagnosis, id, container, invoice) {
    const field = (name) => container.querySelector("#" + name);
    const box = field("invAdvice");
    if (!box || !diagnosis) return;
    const mayAsk = (this.canMatch() || Auth.can("invoice.approve"))
      && !(this.holdOwner(invoice).elsewhere && this.holdOwner(invoice, invoice?.release).name !== Auth.me?.display_name);
    // the one violet line: the first sentence of the reading, and a link to the drafted message for a person who may send it
    const aiLine = field("invAiLine");
    const sentence = String(diagnosis.explanation || "").trim().split(/(?<=[.!?])\s/)[0];
    if (aiLine && sentence) {
      aiLine.innerHTML = FinKit.aiLine(this.esc(sentence), mayAsk ? { link: "Show draft", linkId: "invShowDraft" } : {});
      field("invShowDraft")?.addEventListener("click", () => {
        box.hidden = false;
        field("invQSubject")?.focus();
      });
    }
    if (!mayAsk) {
      box.innerHTML = "";
      return;
    }
    box.innerHTML = UI.card({ title: "Ask the supplier", body: `<form id="invoiceQueryForm" class="u-stack">
        <label class="field">Subject<input id="invQSubject" value="${this.esc((diagnosis.vendor_email || {}).subject || diagnosis.vendor_subject || "")}" required></label>
        <label class="field">Message<textarea id="invQBody" rows="6" required>${this.esc((diagnosis.vendor_email || {}).body || diagnosis.vendor_body || "")}</textarea></label>
        ${UI.formActions({ primary: `<button type="submit" class="btn btn-sm" id="invQSend">Send</button>` })}
        <div id="invQNote" class="text-sm" role="status"></div>
      </form>` });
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
          out.textContent = res.ok ? `Sent to ${res.data.to}.` : (FinKit.errorText(res, "The query was not sent."));
        } catch { out.className = "text-sm field-error"; out.textContent = "The query was not sent. Check your connection and try again."; }
      });
    });
  },

  async loadInvoiceTds(id) {
    const box = document.getElementById("invTds");
    if (!box) return;
    if (!Auth.can("tds.confirm")) return;
    try {
      const rows = (await API.getJSON("/api/tds?status=proposed")).filter((row) => row.invoice === id);
      if (!document.body.contains(box)) return;
      if (!rows.length) return;
      box.innerHTML = UI.card({ title: FinKit.term("tax_at_source").replace("</span>", " to confirm</span>"), body: UI.dataTable({
        label: "Tax at source to confirm", empty: "Nothing to confirm",
        columns: [{ key: "section", label: "Section", width: 200 }, { key: "base", label: "Base", type: "money" }, { key: "rate", label: "Rate", numeric: true, width: 80 },
          { key: "amount", label: "Amount", type: "money" }, { key: "basis", label: "Basis" }],
        rows: rows.map((row) => ({ key: String(row.id), values: { base: row.base, rate: row.rate, amount: row.amount },
          cells: { section: UI.tableText(`${row.section} · ${row.section_code}`), base: UI.listMoney(row.base), rate: this.rate(row.rate),
            amount: UI.listMoney(row.amount), basis: UI.tableText(row.words || "") } })),
      }) });
      UI.enhanceTables(box);
    } catch { /* the tax at source is confirmed under Payments; the page works without it */ }
  },
};
