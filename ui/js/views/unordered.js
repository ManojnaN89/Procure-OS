/**
 * Receive without order: goods that arrived with no purchase order stay a flagged exception, out of stock. The banner
 * says there is no order; the action bar says who acts next (purchase manager, buyer, then store). Tabs, cards, pills,
 * tables, the decision bar and the empty/loading/error states come from the kit; every figure and action flag is API data.
 * The Record goods tab is there for everyone; without grn.create it holds one line saying who records the goods.
 */
const UnorderedView = {
  esc(value) {
    return escapeHtml(value);
  },

  STATUS: {
    pending: "Waiting for the purchase manager",
    approved: "Approved: waiting for the buyer's order",
    rejected: "Rejected: to go back to the supplier",
    ordered: "Ordered: receive it once the order is sent",
    received: "Received on the order",
    returned: "Returned to the supplier",
  },

  async render(container, params = {}) {
    this.recordId = params.id ? decodeURIComponent(params.id) : "";
    this.closePreview = null;
    container.innerHTML = `
      <div class="page-header page-header-row">
        <h1>Unordered Receipts</h1>
        <div class="page-actions">${Auth.can("grn.create") ? '<button type="button" class="btn btn-primary" id="unorderedNew">Record goods</button>' : ""}</div>
      </div>
      <p class="cell-muted">Stock updates after an order and receipt.</p>
      <div id="unorderedBody">${UI.tabs("unorderedTabs", [
        { key: "list", label: "Exceptions", html: `<div id="unorderedList">${UI.loadingState(4, "Loading receipts without an order…")}</div>` },
        { key: "new", label: "Record goods", html: Auth.can("grn.create") ? '<div id="unorderedRecord"></div>' : "" },
      ], "list")}</div>`;
    const start = container.querySelector("#unorderedNew");
    const sync = (tab) => { if (start) start.hidden = tab === "new"; };
    start?.addEventListener("click", () => { this.show("new"); sync("new"); container.querySelector("#unoSupplier")?.focus(); });
    container.querySelectorAll('[data-tabs="unorderedTabs"]').forEach((button) => button.addEventListener("click", () => sync(button.dataset.tab)));
    this.recordForm();
    await this.load();
  },

  show(tab) {
    if (document.getElementById("unorderedTabs")) UI.showTab("unorderedTabs", tab);
    if (tab === "list") {
      this.closePreview?.();
      const start = document.getElementById("unorderedNew");
      if (start) start.hidden = false;
      this.load();
    }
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
        : UI.errorState({ title: "Receipts without an order could not load", text: (error && error.detail) || "Reload the page to try again." });
      return;
    }
    if (!document.body.contains(body)) return;
    if (this.recordId) {
      const row = rows.find((entry) => entry.id === this.recordId);
      body.innerHTML = UI.backLink("#/receive-without-order", "Unordered receipts") + (row ?
        UI.objectHeader(this.recordHeader(row)) + this.recordFacts(row) + '<div id="unorderedAction"></div>' :
        UI.emptyState({ title: "Exception unavailable", compact: true }));
      if (row) this.action(row);
      return;
    }
    const pending = rows.filter((row) => row.status === "pending").length;
    const open = rows.filter((row) => !["received", "returned"].includes(row.status)).length;
    body.innerHTML = (rows.length ? '<div class="suite-list-foot">' + this.esc(plural(open, "open exception") +
      " · " + pending + " pending approval") + '</div>' : "") + UI.dataTable({
      label: "Unordered receipts", open: true, empty: "No unordered receipts",
      columns: [
        { key: "receipt", label: "Exception" }, { key: "supplier", label: "Supplier" }, { key: "item", label: "Item" },
        { key: "qty", label: "Quantity", numeric: true }, { key: "received", label: "Arrived" },
        { key: "status", label: "Status" }, { key: "actions", label: "", sort: false },
      ],
      rows: rows.map((row) => ({
        key: row.id, values: { receipt: row.id, supplier: row.supplier, item: row.item, qty: row.qty, received: row.received_on },
        cells: {
          receipt: UI.recordButton(row.id), supplier: UI.tableText(row.supplier), item: UI.tableText(row.item),
          qty: UI.tableText(formatQty(row.qty) + " " + (row.uom || "")), received: UI.date(row.received_on),
          status: UI.statusChip(this.STATUS[row.status] || row.status, this.tone(row.status)),
          actions: row.can_decide ? '<button type="button" class="btn btn-sm" data-row-open>Review</button>' : "",
        },
      })),
    }) + '<div data-unordered-preview></div>';
    UI.bindTable(body, { onOpen: (key, opener) => {
      const row = rows.find((entry) => entry.id === key);
      const host = body.querySelector("[data-unordered-preview]");
      const panel = UI.openPreview(host, {
        id: "unordered-preview", ...this.recordHeader(row),
        href: "#/receive-without-order/" + encodeURIComponent(row.id),
        body: this.recordFacts(row) + '<div id="unorderedAction"></div>',
      }, { opener, onClose: () => { this.closePreview = null; } });
      this.closePreview = () => panel.querySelector("[data-close-panel]").click();
      this.action(row);
    } });
  },

  recordHeader(row) {
    return {
      title: row.item || "Unordered receipt", number: row.id,
      status: UI.statusChip(this.STATUS[row.status] || row.status, this.tone(row.status)),
      facets: [["Supplier", this.esc(row.supplier)], ["Quantity", this.esc(formatQty(row.qty) + " " + (row.uom || ""))],
        ["Received by", this.esc(UI.person(row.received_by, row.received_by_name))]],
    };
  },

  recordFacts(row) {
    const link = (route, id) => id ? `<a class="doc-no" href="#/${route}/${encodeURIComponent(id)}">${this.esc(id)}</a>` : "—";
    return UI.facts([
      ["Reason", this.esc(row.reason)], ["Delivery challan", this.esc(row.challan || "—")],
      ["Serial numbers", this.esc(row.serials?.join(", ") || "—")], ["Decision note", this.esc(row.decision_note || "—")],
      ["Purchase order", link("purchase-orders", row.po_no) + (row.po_status ? " " + statusBadge(row.po_status) : "")],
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
      box.innerHTML = UI.decisionBar({ note: "Select an exception. The purchase manager decides it, the buyer orders it, and the store receives or returns it, each in turn.", label: "Receive without order action" });
      return;
    }
    if (row.can_decide) {
      box.innerHTML = UI.decisionBar({
        note: `You decide this exception as purchase manager: ${this.esc(row.id)} · ${this.esc(row.item)} · ${this.esc(formatQty(row.qty))} ${this.esc(row.uom || "")}`,
        fields: `<label class="field">Decision note (needed to reject)<input id="unorderedDecisionNote" autocomplete="off"></label>`,
        actions: `<button type="button" class="btn btn-primary" id="unorderedApprove">Approve exception</button>
          <details class="suite-overflow"><summary class="btn">More actions</summary><div class="suite-overflow-body"><button type="button" class="btn btn-danger" id="unorderedReject">Reject</button></div></details>`,
        label: `Purchase manager decision for ${row.id}`,
      });
      document.getElementById("unorderedApprove").addEventListener("click", () => this.act(row, "approve", { note: document.getElementById("unorderedDecisionNote").value.trim() }));
      document.getElementById("unorderedReject").addEventListener("click", () => {
        const reason = document.getElementById("unorderedDecisionNote").value.trim();
        if (!reason) {
          this.actionNote("Say why the goods are rejected; they will go back to the supplier.");
          return;
        }
        if (!window.confirm(`Reject ${row.id}? ${formatQty(row.qty)} ${row.uom || ""} of ${row.item} go back to ${row.supplier}.`)) return;
        this.act(row, "reject", { reason });
      });
      return;
    }
    if (row.can_order) {
      box.innerHTML = UI.decisionBar({
        note: `The exception is approved; you raise the after-the-fact order: ${this.esc(row.id)} · ${this.esc(row.item)} · ${this.esc(row.supplier)}`,
        fields: `<label class="field">Price per unit agreed with the supplier, before GST<input id="unorderedPrice" inputmode="decimal"></label>`,
        actions: `<button type="button" class="btn btn-primary" id="unorderedOrder">Raise the after-the-fact order</button>`,
        label: `Raise the order for ${row.id}`,
      });
      document.getElementById("unorderedOrder").addEventListener("click", () => {
        const unitPrice = document.getElementById("unorderedPrice").value.trim();
        if (!unitPrice || Number(unitPrice) <= 0) {
          this.actionNote("Enter the agreed unit price.");
          return;
        }
        if (!window.confirm(`Raise an order to ${row.supplier} for ${formatQty(row.qty)} ${row.uom || ""} of ${row.item} at ${UI.money(unitPrice, true)} per unit before GST?`)) return;
        this.act(row, "order", { unit_price: unitPrice });
      });
      return;
    }
    if (row.can_receive) {
      box.innerHTML = UI.decisionBar({
        note: `${this.esc(row.po_no)} is with the supplier. Posting the receipt moves the goods into stock under the normal receipt rules.`,
        actions: `<button type="button" class="btn btn-primary" id="unorderedReceive">Post the goods receipt</button>`,
        label: `Receive ${row.id}`,
      });
      document.getElementById("unorderedReceive").addEventListener("click", () => this.reviewReceive(row));
      return;
    }
    if (row.can_return) {
      box.innerHTML = UI.decisionBar({
        note: `${this.esc(row.id)} was rejected. Record the return to the supplier.`,
        fields: `<label class="field">Return challan number<input id="unorderedChallan" autocomplete="off"></label><label class="field">Vehicle number<input id="unorderedVehicle" autocomplete="off"></label>`,
        actions: `<button type="button" class="btn btn-primary" id="unorderedReturn">Mark returned</button>`,
        label: `Return ${row.id}`,
      });
      document.getElementById("unorderedReturn").addEventListener("click", () => {
        const challan = document.getElementById("unorderedChallan").value.trim();
        const vehicle = document.getElementById("unorderedVehicle").value.trim();
        if (!challan || !vehicle) {
          this.actionNote("A return challan and vehicle are needed.");
          return;
        }
        if (!window.confirm(`Mark ${row.id} returned to ${row.supplier} on challan ${challan}?`)) return;
        this.act(row, "returned", { challan, vehicle });
      });
      return;
    }
    box.innerHTML = UI.decisionBar({ note: `${this.esc(row.id)}: ${this.esc(this.STATUS[row.status] || row.status)}. No action on it is open to your role.`, label: "Receive without order status" });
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
      ${UI.callout("warning", `Check the receipt for ${this.esc(row.id)}`, `<p>There was no order when these goods arrived. ${this.esc(row.po_no || "the after-the-fact order")} now exists, so posting records them under the normal receipt rules.</p>
        <p><strong>${this.esc(row.item)}</strong> · ${formatQty(row.qty)} ${this.esc(row.uom || "")} from ${this.esc(row.supplier)}. Nothing is posted until you confirm.</p>`)}
      ${UI.decisionBar({
        note: "Posting moves the goods into stock and tells the requester.",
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
      this.actionNote(result.data.detail || "That action was refused.");
      return;
    }
    if (action === "order") UI.toast(`After-the-fact order ${result.data.po_no} raised.`, "success");
    else if (action === "receive") UI.toast(`Goods receipt ${result.data.goods_receipt} posted.`, "success");
    else if (action === "returned") UI.toast(`Return ${result.data.return_no} recorded.`, "success");
    else UI.toast(`${row.id} ${action === "approve" ? "approved" : "rejected"}.`, "success");
    this.show("list");
  },

  recordForm() {
    const body = document.getElementById("unorderedRecord");
    if (!body) return;
    if (!Auth.can("grn.create")) {
      body.innerHTML = `<p class="cell-muted">Only the store records goods without an order.</p>`;
      return;
    }
    body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">New Unordered Receipt</h2></div></div>
      <div class="card-body">${UI.decisionBar({
        note: "Recording this exception does not add stock. Enter one serial number per unit if required.",
        fields: `<label class="field">Supplier code<input id="unoSupplier" class="doc-no" autocomplete="off"></label><label class="field">Item code<input id="unoItem" class="doc-no" autocomplete="off"></label><label class="field">Quantity<input id="unoQty" inputmode="decimal" min="0" step="any"></label><label class="field">${Labels.term("location")} code<input id="unoLocation" class="doc-no" autocomplete="off"></label><label class="field">Delivery challan number<input id="unoChallan" autocomplete="off"></label><label class="field">Why did it come without an order?<input id="unoReason" autocomplete="off"></label><label class="field">Serial numbers (optional)<textarea id="unoSerials" rows="2"></textarea></label>`,
        actions: `<button type="button" class="btn btn-primary" id="unoRecord">Record goods</button>`,
        label: "Record goods without an order",
      })}<div id="unoNote" class="field-error" role="alert"></div></div></section>`;
    document.getElementById("unoRecord").addEventListener("click", () => this.record());
  },

  async record() {
    const value = (id) => document.getElementById(id).value.trim();
    const supplier = value("unoSupplier");
    const item = value("unoItem");
    const qty = value("unoQty");
    const location = value("unoLocation");
    const reason = value("unoReason");
    if (!supplier || !item || !qty || !location || !reason) {
      this.note("unoNote", "Supplier, item, quantity, location and the reason are needed.");
      return;
    }
    if (!(Number(qty) > 0)) {
      this.note("unoNote", "The quantity must be more than zero.");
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
      this.note("unoNote", result.data.detail || "The exception was not recorded.");
      return;
    }
    UI.toast(`Recorded as ${result.data.receipt}; the purchase manager has been asked.`, "success");
    document.querySelectorAll("#unorderedRecord input, #unorderedRecord textarea").forEach((field) => { field.value = ""; });
    this.show("list");
  },

  note(id, text) {
    const box = document.getElementById(id);
    if (box) box.textContent = text;
  },
};
