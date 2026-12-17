/**
 * Receive without order: goods that arrived with no purchase order stay a flagged exception, out of stock. The banner
 * says there is no order; the action bar says who acts next (purchase manager, buyer, then store). Tabs, cards, pills,
 * tables, the decision bar and the empty/loading/error states come from the kit; every figure and action flag is API data.
 * Record goods is a page of its own (#/receive-without-order/new); without grn.create it holds one line saying who
 * records the goods.
 */
const UnorderedView = {
  esc(value) {
    return escapeHtml(value);
  },

  STATUS: {
    pending: "Waiting for the approver", approved: "Approved", rejected: "Rejected",
    ordered: "Ordered", received: "Received", returned: "Returned",
  },

  /** What comes next after each status, shown on hover of the status. */
  STATUS_NEXT: {
    pending: "The approver decides", approved: "The buyer raises the order", rejected: "The store returns the goods",
    ordered: "The store receives the goods once the order is sent", received: "Received on the order", returned: "Returned to the supplier",
  },

  statusWord(row) {
    return this.STATUS[row.status] || UI.sentenceCase(String(row.status || "").replace(/_/g, " "));
  },

  async render(container, params = {}) {
    this.container = container;
    this.recordId = params.id ? decodeURIComponent(params.id) : "";
    this.closePreview = null;
    this.filter = "open";
    this.suppliers = new Map();
    if (this.recordId === "new") return this.renderNew(container);
    container.innerHTML = `
      <div class="page-header page-header-row">
        <h1>Receive without order</h1>
        <div class="page-actions">${Auth.can("grn.create") && !this.recordId ? '<a class="btn btn-primary" id="unorderedNew" href="#/receive-without-order/new">Record goods</a>' : ""}</div>
      </div>
      <div id="unorderedList">${UI.loadingState(4, "Loading receipts without an order…")}</div>`;
    await this.load();
  },

  /** Record goods: its own page, so the list stays a list. */
  async renderNew(container) {
    container.innerHTML = `<div class="page-header">${Master.recordBack("#/receive-without-order", "Receive without order")}
      <h1>Record goods without an order</h1></div><div id="unorderedRecord"></div>`;
    this.recordForm();
    const rows = await API.getJSON("/api/unordered-receipts").catch(() => []);
    this.suppliers = new Map(rows.filter((row) => row.supplier_code).map((row) => [row.supplier_code, row.supplier]));
  },

  /** After an action or a new receipt: the list, or the open receipt, drawn again from the server. */
  async reload() {
    this.closePreview?.();
    if (!this.container?.isConnected) return;
    await this.render(this.container, { id: this.recordId });
  },

  async load() {
    const body = document.getElementById("unorderedList");
    if (!body) return;
    body.innerHTML = UI.loadingState(5, "Loading receipts without an order…");
    let rows;
    try {
      rows = await API.getJSON("/api/unordered-receipts");
    } catch (error) {
      body.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "receipts without an order", error })
        : UI.errorState({ title: "Receipts without an order could not load", text: OpsKit.errorText(error, "Reload the page to try again.") });
      return;
    }
    if (!body.isConnected) return;
    this.suppliers = new Map(rows.filter((row) => row.supplier_code).map((row) => [row.supplier_code, row.supplier]));
    this.draw(body, rows);
  },

  draw(body, rows) {
    if (this.recordId) {
      const row = rows.find((entry) => entry.id === this.recordId);
      const related = rows.filter((entry) => entry.id !== this.recordId).slice(0, 3);
      OpsKit.loadStyles();
      body.classList?.add("ops-record");
      body.innerHTML = Master.recordBack("#/receive-without-order", "Receive without order") + (row ?
        this.header(row) + UI.tabs("unorderedRecordTabs", [
          { key: "details", label: "Details", html: `
            ${UI.card({ title: "Receipt details", body: this.recordFacts(row) })}
            ${UI.card({ title: "Items", body: this.recordItems(row) })}
            <div id="unorderedAction"></div>
            ${related.length ? UI.card({ title: "Other receipts without order", body: `<ul class="u-list">${related.map((entry) =>
              `<li>${this.esc(entry.supplier)} · ${UI.documentNumber(entry.id, { href: `#/receive-without-order/${encodeURIComponent(entry.id)}` })}
                ${this.statusText(entry)}</li>`).join("")}</ul>` }) : ""}` },
          { key: "history", label: "History", html: DocTimeline.table(this.events(row), "Nothing has happened yet.", row.id) },
        ], "details") :
        UI.emptyState({ title: "Receipt could not be found", compact: true }));
      if (row) this.action(row);
      body.querySelector("[data-unordered-review]")?.addEventListener("click", () => {
        const action = body.querySelector("#unorderedAction");
        action.scrollIntoView({ block: "nearest" });
        action.querySelector("input, button")?.focus();
      });
      return;
    }
    const filters = [
      { key: "open", label: "Open", matches: (row) => !["received", "returned"].includes(row.status) },
      { key: "pending", label: "Waiting for approval", matches: (row) => row.status === "pending" },
      { key: "approved", label: "Approved", matches: (row) => ["approved", "ordered", "received"].includes(row.status) },
      { key: "all", label: "All", matches: () => true },
    ];
    const matching = rows.filter(filters.find((entry) => entry.key === this.filter).matches);
    body.innerHTML = (rows.length ? '<div class="filter-bar">' + UI.filterChips({ label: "Receipt status",
      items: filters.map((entry) => ({ ...entry, active: entry.key === this.filter, count: rows.filter(entry.matches).length })) }) + "</div>" : "") +
      UI.dataTable({
      label: "Receipts without order", open: true, worklist: true, empty: "No receipts without order",
      columns: [
        { key: "receipt", label: "Number", type: "doc" }, { key: "item", label: "Item" }, { key: "qty", label: "Qty", type: "qty" },
        { key: "supplier", label: "Supplier", type: "supplier" }, { key: "received", label: "Arrived", type: "date" },
        { key: "status", label: "Status", type: "status" }, UI.nextStepColumn(),
      ],
      rows: matching.map((row) => ({
        key: row.id, values: { receipt: row.id, supplier: row.supplier, item: row.item, qty: row.qty, received: row.received_on },
        cells: {
          receipt: UI.documentNumber(row.id, { href: "#/receive-without-order/" + encodeURIComponent(row.id) }),
          item: UI.recordButton(row.item || "—"), qty: Master.qty(row.qty, row.uom), supplier: UI.tableText(row.supplier),
          received: row.received_on || "—", status: this.statusText(row),
          actions: UI.nextStep(this.stepVerb(row), { data: { rowOpen: "" } }),
        },
      })),
    }) + '<div data-unordered-preview></div>';
    UI.bindFilterChips(body, (key) => {
      this.filter = key;
      this.draw(body, rows);
      body.querySelector('[data-filter-key="' + CSS.escape(key) + '"]')?.focus();
    });
    UI.bindTable(body, { onOpen: (key, opener) => {
      const row = rows.find((entry) => entry.id === key);
      const host = body.querySelector("[data-unordered-preview]");
      const panel = UI.openPreview(host, {
        id: "unordered-preview", ...this.recordHeader(row),
        href: "#/receive-without-order/" + encodeURIComponent(row.id),
        items: this.recordItems(row), activity: this.activity(row), insight: this.insight(row),
        body: this.progress(row) + this.recordFacts(row),
        footer: this.actionLabel(row) ? '<div id="unorderedAction"></div>' : "",
      }, { opener, onClose: () => { this.closePreview = null; } });
      this.closePreview = () => panel.querySelector("[data-close-panel]").click();
      this.action(row);
    } });
  },

  /** The status in words; a chip only when this person has the next step. */
  statusText(row) {
    return OpsKit.status(this.statusWord(row), { act: Boolean(this.actionLabel(row)), tone: this.tone(row.status), reason: this.STATUS_NEXT[row.status] || "" });
  },

  /** The one button verb of a row: Review (decide or return), Create PO, Receive, else View. */
  stepVerb(row) {
    if (row.can_order) return "Create PO";
    if (row.can_receive) return "Receive";
    return this.actionLabel(row) ? "Review" : "View";
  },

  /** The header of a receipt's own page: the number, the supplier, one next step. */
  header(row) {
    return UI.recordHeader({
      number: row.id, title: row.supplier || row.item || "Receipt without order",
      value: row.value != null && Auth.can("price.view") ? UI.listMoney(row.value) : "",
      status: OpsKit.headerStatus(this.statusWord(row), this.tone(row.status), this.STATUS_NEXT[row.status] || ""),
      facts: [["Item", this.esc(row.item)], ["Qty", Master.qty(row.qty, row.uom)], ["Arrived", UI.listDate(row.received_on)],
        ["Place", this.esc(UI.placeNames?.get(row.location) || row.location || "—")], ["Received by", this.esc(row.received_by_name || row.received_by || "")]],
      trail: this.progress(row),
      primary: this.actionLabel(row) ? UI.nextStep(this.stepVerb(row), { data: { unorderedReview: "" } }) : "",
      more: row.can_decide ? [UI.moreItem("Reject", { id: "unorderedRejectMore", icon: "x", danger: true })] : [],
    });
  },

  /** The receipt's own history from its record (no timeline endpoint yet): in the order the steps happen. */
  events(row) {
    return [
      { at: row.created_at || row.received_on, who: row.received_by_name || row.received_by || "—", what: "Goods arrived" },
      ...(row.decided_at || row.decision_note ? [{ at: row.decided_at, who: row.decided_by_name || "—", what: "Decision recorded", detail: row.decision_note }] : []),
      ...(row.po_no ? [{ who: "—", what: "Order raised · " + row.po_no }] : []),
      ...(row.gr_no ? [{ who: "—", what: "Goods received · " + row.gr_no }] : []),
      ...(row.returned_on ? [{ at: row.returned_on, who: "—", what: "Returned to supplier", detail: row.return_ref }] : []),
    ];
  },

  actionLabel(row) {
    if (row.can_decide) return "Review decision";
    if (row.can_order) return "Make order";
    if (row.can_receive) return "Post receipt";
    if (row.can_return) return "Record return";
    return "";
  },

  recordItems(row) {
    return UI.dataTable({ label: "Goods received", empty: "No goods recorded",
      columns: [{ key: "item", label: "Item", sort: false }, { key: "qty", label: "Quantity", numeric: true, sort: false },
        { key: "rate", label: "Rate", numeric: true, sort: false }, { key: "amount", label: "Amount", numeric: true, sort: false }],
      rows: [{ key: row.id, cells: { item: this.esc(row.item) + UI.tableText(row.item_code, "cell-muted"),
        qty: Master.qty(row.qty, row.uom), rate: row.rate == null ? "—" : UI.listMoney(row.rate),
        amount: row.value == null ? "—" : UI.listMoney(row.value) } }],
    });
  },

  /** The receipt's trail: arrived, the approval, then the order, receipt and invoice match, or the return. */
  progress(row) {
    const returned = row.status === "rejected" || row.status === "returned";
    const decided = row.status !== "pending";
    const po = row.po_no ? ReceivingView.orderHref(row.po_no) : "";
    const gr = row.gr_no && Auth.can("grn.create", "po.create", "grn.inspect") ? "#/receiving/" + encodeURIComponent(row.gr_no) : "";
    return OpsKit.trail([
      { name: "Goods arrived", done: true, lines: [row.received_on ? UI.listDate(row.received_on) : ""].filter(Boolean) },
      { name: "Approval", doneName: returned ? "Rejected" : "Approved", done: decided, bad: returned },
      ...(returned ? [{ name: "Return", doneName: "Returned", done: row.status === "returned" }] : [
        { name: "PO", doneName: "PO raised", done: Boolean(row.po_no), href: po },
        { name: "Goods receipt", done: row.status === "received", href: gr },
        { name: "Invoice match", doneName: "Invoice matched", done: Boolean(row.invoice_matched) },
      ]),
    ], { label: "Receipt progress" });
  },

  activity(row) {
    return [{ title: "Goods arrived", date: row.created_at || row.received_on, detail: row.received_by_name || row.received_by },
      ...(row.decided_at || row.decision_note ? [{ title: "Decision recorded", date: row.decided_at, detail: row.decision_note }] : []),
      ...(row.po_no ? [{ title: "Order raised", detail: row.po_no }] : []),
      ...(row.gr_no ? [{ title: "Goods received", detail: row.gr_no }] : []),
      ...(row.returned_on ? [{ title: "Returned to supplier", date: row.returned_on, detail: row.return_ref }] : [])];
  },

  insight(row) {
    if (!row.value) return "";
    return UI.insight({ summary: `${row.supplier} · ${Master.qty(row.qty, row.uom)} ordered at ${UI.money(row.rate, true)} per unit.`,
      details: UI.facts([["Recorded by", this.esc(row.received_by_name || row.received_by)], ["Purchase order", UI.documentNumber(row.po_no)]]) });
  },

  recordHeader(row) {
    return {
      title: row.supplier || row.item || "Unordered receipt", number: row.id,
      status: OpsKit.headerStatus(this.statusWord(row), this.tone(row.status), this.STATUS_NEXT[row.status] || ""),
      owner: { pending: "Approver", approved: "Buyer", ordered: "Store team", rejected: "Store team" }[row.status],
      nextStep: { pending: "Review receipt", approved: "Make the after-the-fact order", ordered: "Receive against order",
        rejected: "Return to supplier", received: row.invoice_matched ? "Complete" : "Invoice match" }[row.status] || "Complete",
      facets: [["Supplier", this.esc(row.supplier)], ["Arrived", UI.listDate(row.received_on)],
        ["Delivery challan", this.esc(row.challan || "")], ["Place", this.esc(UI.placeNames?.get(row.location) || "—")]],
    };
  },

  recordFacts(row) {
    const link = (route, id) => id ? UI.documentNumber(id, { href: route === "purchase-orders" ? ReceivingView.orderHref(id) :
      Auth.can("grn.create", "po.create", "grn.inspect") ? "#/receiving/" + encodeURIComponent(id) : "" }) : "—";
    const warning = row.warning ? UI.callout("warning", "Check the supplier", `<div>${this.esc(row.warning)}</div>`) : "";
    return warning + UI.facts([
      ["Reason", this.esc(row.reason)], ["Delivery challan", this.esc(row.challan || "—")],
      ["Received by", this.esc(row.received_by_name || row.received_by || "")],
      ["Price basis", row.rate == null ? "—" : "Agreed price on the after-the-fact order"],
      ["Value before GST", row.value == null ? "—" : UI.listMoney(row.value)],
      ["Serial numbers", this.esc(row.serials?.join(", ") || "—")], ["Decision note", this.esc(row.decision_note || "—")],
      ["Purchase order", link("purchase-orders", row.po_no) + (row.po_status ? ` · ${this.esc(UI.sentenceCase(String(row.po_status).replace(/_/g, " ")))}` : "")],
      ["Goods receipt", link("receiving", row.gr_no)], ["Return reference", this.esc(row.return_ref || "—")],
    ]);
  },

  tone(status) {
    return ({ pending: "waiting", approved: "info", ordered: "info", received: "done", rejected: "blocked", returned: "done" })[status] || "draft";
  },

  action(row) {
    const box = document.getElementById("unorderedAction");
    if (!box) return;
    if (!row) {
      box.innerHTML = "";
      return;
    }
    if (row.can_decide) {
      // on the receipt's page Reject sits under More (red, last); the side panel has no More, so it stays in the bar
      const panel = Boolean(box.closest("dialog"));
      box.innerHTML = UI.decisionBar({
        fields: `<label class="field">Reason (needed to reject)<input id="unorderedDecisionNote" autocomplete="off"></label>`,
        actions: `${panel ? '<button type="button" class="btn btn-danger" id="unorderedReject">Reject</button>' : ""}
          <button type="button" class="btn btn-primary" id="unorderedApprove">Approve receipt</button>`,
        label: `Approval decision for ${row.id}`,
      });
      document.getElementById("unorderedApprove").addEventListener("click", () => this.act(row, "approve", { note: document.getElementById("unorderedDecisionNote").value.trim() }));
      const reject = document.getElementById(panel ? "unorderedReject" : "unorderedRejectMore");
      reject?.addEventListener("click", async () => {
        reject.closest("details")?.removeAttribute("open");
        const reason = document.getElementById("unorderedDecisionNote").value.trim();
        if (!reason) {
          this.actionNote("Enter the reason for rejecting the goods.");
          document.getElementById("unorderedDecisionNote").focus();
          return;
        }
        if (!await UI.confirmAction({
          title: `Reject ${row.id}?`, confirmLabel: "Reject goods", danger: true,
          message: `${formatQty(row.qty)} ${UI.unit(row.uom)} of ${row.item} go back to ${row.supplier}.`,
        })) return;
        this.act(row, "reject", { reason });
      });
      return;
    }
    if (row.can_order) {
      box.innerHTML = UI.decisionBar({
        fields: `<label class="field">Price per unit agreed with the supplier, before GST<input id="unorderedPrice" inputmode="decimal"></label>`,
        actions: `<button type="button" class="btn btn-primary" id="unorderedOrder">Raise the after-the-fact order</button>`,
        label: `Raise the order for ${row.id}`,
      });
      document.getElementById("unorderedOrder").addEventListener("click", async () => {
        const unitPrice = document.getElementById("unorderedPrice").value.trim();
        if (!unitPrice || Number(unitPrice) <= 0) {
          this.actionNote("Enter the agreed unit price.");
          return;
        }
        if (!await UI.confirmAction({
          title: "Raise an after-the-fact order?", confirmLabel: "Raise order",
          message: `Order ${formatQty(row.qty)} ${UI.unit(row.uom)} of ${row.item} from ${row.supplier} at ${UI.money(unitPrice, true)} per unit before GST.`,
        })) return;
        this.act(row, "order", { unit_price: unitPrice });
      });
      return;
    }
    if (row.can_receive) {
      box.innerHTML = UI.decisionBar({
        actions: `<button type="button" class="btn btn-primary" id="unorderedReceive">Post the goods receipt</button>`,
        label: `Receive ${row.id}`,
      });
      document.getElementById("unorderedReceive").addEventListener("click", () => this.reviewReceive(row));
      return;
    }
    if (row.can_return) {
      box.innerHTML = UI.decisionBar({
        fields: `<label class="field">Return challan number<input id="unorderedChallan" autocomplete="off"></label><label class="field">Vehicle number<input id="unorderedVehicle" autocomplete="off"></label>`,
        actions: `<button type="button" class="btn btn-primary" id="unorderedReturn">Mark returned</button>`,
        label: `Return ${row.id}`,
      });
      document.getElementById("unorderedReturn").addEventListener("click", async () => {
        const challan = document.getElementById("unorderedChallan").value.trim();
        const vehicle = document.getElementById("unorderedVehicle").value.trim();
        if (!challan || !vehicle) {
          this.actionNote("A return challan and vehicle are needed.");
          return;
        }
        if (!await UI.confirmAction({
          title: "Mark the goods returned?", confirmLabel: "Mark returned",
          message: `Mark ${row.id} returned to ${row.supplier} on challan ${challan}?`,
        })) return;
        this.act(row, "returned", { challan, vehicle });
      });
      return;
    }
    box.innerHTML = "";
  },

  /** The exception now has an order; check that fact once before the store posts stock. */
  reviewReceive(row) {
    const box = document.getElementById("unorderedAction");
    if (!box) return;
    const existing = document.getElementById("unorderedReceiveConfirm");
    if (existing) existing.remove();
    const first = box.querySelector(".decision-bar");
    if (first) first.hidden = true; // the check below replaces it, so one bar shows
    box.insertAdjacentHTML("beforeend", `<div id="unorderedReceiveConfirm">
      ${UI.callout("warning", `Check the receipt for ${this.esc(row.id)}`, `<div><strong>${this.esc(row.item)}</strong> · ${formatQty(row.qty)} ${this.esc(UI.unit(row.uom))} from ${this.esc(row.supplier)} on ${this.esc(row.po_no || "the order")}.</div>`)}
      ${UI.decisionBar({
        actions: `<button type="button" class="btn" id="unorderedReceiveBack">Back</button>
          <button type="button" class="btn btn-primary" id="unorderedReceiveGo">Post the goods receipt</button>`,
        label: `Confirm the receipt for ${row.id}`,
      })}</div>`);
    document.getElementById("unorderedReceiveBack").addEventListener("click", () => {
      const panel = document.getElementById("unorderedReceiveConfirm");
      if (panel) panel.remove();
      if (first) first.hidden = false;
    });
    document.getElementById("unorderedReceiveGo").addEventListener("click", () => this.act(row, "receive", {}));
    document.getElementById("unorderedReceiveConfirm").scrollIntoView({ behavior: "smooth", block: "nearest" });
  },

  actionNote(text) {
    let note = document.getElementById("unorderedActionNote");
    if (!note) {
      document.getElementById("unorderedAction").insertAdjacentHTML("beforeend", `<div id="unorderedActionNote" class="field-error" role="alert"></div>`);
      note = document.getElementById("unorderedActionNote");
    }
    note.textContent = text;
  },

  async act(row, action, payload) {
    const buttons = [...document.querySelectorAll("#unorderedAction button")];
    buttons.forEach((b) => { b.disabled = true; });
    let result;
    try {
      result = await API.postJSON(`/api/unordered-receipts/${encodeURIComponent(row.id)}/${action}`, payload);
    } catch {
      result = { ok: false, data: { detail: "The server could not be reached; nothing was recorded." } };
    } finally {
      buttons.forEach((b) => { b.disabled = false; });
    }
    if (!result.ok) {
      this.actionNote(OpsKit.errorText(result.data, "That action was refused."));
      return;
    }
    const fallback = "#/receive-without-order/" + encodeURIComponent(row.id);
    const { po_no: order, goods_receipt: receipt, return_no: returned } = result.data;
    const feedback = {
      order: { number: order, outcome: "raised", next: { message: "Stores to receive after the order is sent" }, href: ReceivingView.orderHref(order) },
      receive: { number: receipt, outcome: "posted", next: { message: "See receipt for stock and inspection status" }, href: "#/receiving/" + encodeURIComponent(receipt) },
      returned: { number: returned, outcome: "recorded", next: { message: "Goods returned to supplier" }, href: "#/returns/" + encodeURIComponent(returned) },
      approve: { number: row.id, outcome: "approved", next: { message: "Buyer to raise order" } },
      reject: { number: row.id, outcome: "rejected", next: { message: "Stores to return the goods" } },
    }[action];
    UI.actionToast({ ...feedback, href: feedback.href || fallback });
    if (!this.recordId && ["receive", "returned"].includes(action)) this.filter = "all";
    await this.reload();
  },

  recordForm() {
    const body = document.getElementById("unorderedRecord");
    if (!body) return;
    if (!Auth.can("grn.create")) {
      body.innerHTML = UI.noAccess({ what: "recording goods without an order" });
      return;
    }
    OpsKit.loadStyles();
    body.innerHTML = `<section class="card"><div class="card-head"><h2 class="card-title">Goods received without an order</h2></div>
      <form id="unorderedNewForm" class="card-body" novalidate aria-label="Record goods without an order"><div class="ops-form-grid">
        <label class="field">Supplier<input id="unoSupplier" autocomplete="off"></label>
        <label class="field">Item<input id="unoItem" autocomplete="off"></label>
        <label class="field">Quantity<input id="unoQty" type="number" min="0.0001" step="0.0001" max="${this.esc(AppConfig.inputPolicy.max_input_quantity || "")}" required></label>
        <label class="field">${Labels.term("location")}<input id="unoLocation" autocomplete="off"></label>
        <label class="field">Delivery challan number<input id="unoChallan" autocomplete="off"></label>
        <label class="field">Reason for receiving without an order<input id="unoReason" autocomplete="off"></label>
        <label class="field field-wide">Serial numbers (optional)<textarea id="unoSerials" rows="2" placeholder="One per unit, separated by commas"></textarea></label>
      </div><div id="unoNote" class="field-error" role="alert"></div>${UI.formActions({
        primary: '<button type="submit" class="btn btn-primary" id="unoRecord">Record goods</button>',
      })}</form></section>`;
    body.querySelector("form").onsubmit = (event) => { event.preventDefault(); this.record(); };
    void this.receiptPickers(body);
  },

  async receiptPickers(body) {
    const [stock, places] = await Promise.all([Master.stockDirectory(), Master.placeNames()]);
    if (!body.isConnected) return;
    const bind = (id, choices) => {
      const input = body.querySelector("#" + id);
      const options = () => [...choices()].map(([code, name]) => ({ code, label: name ? `${name} (${code})` : code }));
      input.receiptChoices = options;
      const field = input.closest("label");
      field.classList.add("req-picker");
      field.insertAdjacentHTML("beforeend", '<ul class="req-picker-options" hidden></ul>');
      UI.bindTypeAhead(input, field.querySelector("ul"), options);
    };
    bind("unoItem", () => new Map((stock.lines || []).map((line) => [line.item_code, line.item_name])));
    bind("unoLocation", () => places);
    let directory = null;
    bind("unoSupplier", () => directory || this.suppliers);
    if (Auth.can("supplier.view", "supplier.propose", "supplier.documents", "supplier.activate", "supplier.verify_bank", "po.create")) {
      try {
        const suppliers = await API.getJSON("/api/vendors");
        if (body.isConnected) directory = new Map(suppliers.map((row) => [row.id, row.name]));
      } catch {
        if (body.isConnected) this.note("unoNote", "Supplier suggestions are not available. Enter the supplier code.");
      }
    }
  },

  async record() {
    const value = (id) => {
      const input = document.getElementById(id);
      const value = input.value.trim();
      return input.receiptChoices?.().find((choice) => choice.label === value)?.code || value;
    };
    const supplier = value("unoSupplier");
    const item = value("unoItem");
    const qty = value("unoQty");
    const location = value("unoLocation");
    const reason = value("unoReason");
    const quantity = document.getElementById("unoQty");
    if (quantityError(quantity)) { quantity.focus(); return; }
    if (!supplier || !item || !location || !reason) {
      this.note("unoNote", "Supplier, item, location and the reason are needed.");
      return;
    }
    const button = document.getElementById("unoRecord");
    button.disabled = true;
    this.note("unoNote", "");
    let result;
    try {
      result = await API.postJSON("/api/unordered-receipts", {
        supplier_code: supplier,
        item_code: item,
        qty,
        location_code: location,
        challan: value("unoChallan"),
        reason,
        serials: value("unoSerials"),
      });
    } catch {
      result = { ok: false, data: { detail: "The server could not be reached; nothing was recorded." } };
    } finally {
      button.disabled = false;
    }
    if (!result.ok) {
      const detail = OpsKit.errorText(result.data, "The goods were not recorded.");
      if (result.status === 422 && /^Quantity received/.test(detail)) {
        UI.fieldError(quantity, detail);
        quantity.focus();
      } else this.note("unoNote", detail);
      return;
    }
    UI.actionToast({ number: result.data.receipt, outcome: "recorded", next: { message: result.data.warning || "Approver to decide" },
      href: "#/receive-without-order/" + encodeURIComponent(result.data.receipt) });
    window.location.hash = "#/receive-without-order";
  },

  note(id, text) {
    const box = document.getElementById(id);
    if (box) box.textContent = text;
  },
};
