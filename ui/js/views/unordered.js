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

  async render(container) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div><h1>Receive without order</h1>
          <p>Goods that arrived with no purchase order. They stay out of stock until the exception is decided.</p></div>
      </div>
      ${UI.callout("warning", "There is no order for these goods yet — this is a flagged exception, not a receipt",
        "<p><strong>They are not in stock.</strong> The purchase manager approves or rejects the exception; the buyer raises the after-the-fact order; only then does the store post the normal goods receipt on that order. A rejected exception goes back to the supplier.</p>")}
      <div id="unorderedBody">${UI.tabs("unorderedTabs", [
        { key: "list", label: "Exceptions", html: `<div id="unorderedList">${UI.loadingState(4, "Loading receipts without an order…")}</div>` },
        { key: "new", label: "Record goods", html: '<div id="unorderedRecord"></div>' },
      ], "list")}</div>`;
    this.recordForm();
    this.load();
  },

  show(tab) {
    if (document.getElementById("unorderedTabs")) UI.showTab("unorderedTabs", tab);
    if (tab === "list") this.load();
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
    if (!rows.length) {
      body.innerHTML = UI.emptyState({
        title: "No goods have come without an order",
        text: Auth.can("grn.create")
          ? "When goods arrive with no order, record them on the Record goods tab; they stay out of stock until the exception is decided."
          : "When the store records goods that came with no order, the exception appears here for the purchase manager and the buyer.",
        icon: "ti-alert-triangle",
      });
      return;
    }
    const pending = rows.filter((row) => row.status === "pending").length;
    const open = rows.filter((row) => !["received", "returned"].includes(row.status)).length;
    body.innerHTML = `<div class="filter-bar" role="status">
        ${UI.pill(`${plural(open, "open exception", "open exceptions")}`, pending ? "waiting" : "info", { dot: false })}
        <span class="cell-muted">${plural(pending, "exception", "exceptions")} waiting for the purchase manager</span>
      </div>
      <section class="card"><div class="card-head"><div><h2 class="card-title">Flagged exceptions</h2>
        <p class="card-sub">${plural(rows.length, "record", "records")} · select one to see the action open to your role</p></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th></th><th>Receipt</th><th>Supplier</th><th>Item</th><th class="num">Quantity</th><th>Reason</th><th>Status</th><th>Order / receipt</th></tr></thead>
      <tbody>${rows.map((row) => `<tr><td><input type="radio" name="unorderedChoice" value="${this.esc(row.id)}" aria-label="Select ${this.esc(row.id)}"></td><td><span class="doc-no">${this.esc(row.id)}</span><div class="cell-muted">${formatDate(row.received_on)} · ${this.esc(row.received_by)}</div></td><td>${this.esc(row.supplier)}<div class="cell-muted doc-no">${this.esc(row.supplier_code)}</div></td><td>${this.esc(row.item)}<div class="cell-muted doc-no">${this.esc(row.item_code)}</div>${row.serials.length ? `<div class="cell-muted">${row.serials.map(this.esc).join(", ")}</div>` : ""}</td><td class="num u-nowrap">${this.esc(formatQty(row.qty))} ${this.esc(row.uom || "")}</td><td>${this.esc(row.reason)}<div class="cell-muted">${this.esc(row.challan || "no challan")}</div></td><td>${UI.pill(this.STATUS[row.status] || row.status, this.tone(row.status), { dot: false })}${row.decision_note ? `<div class="cell-muted">${this.esc(row.decision_note)}</div>` : ""}</td><td>${row.po_no ? `<a class="doc-no" href="#/purchase-orders/${encodeURIComponent(row.po_no)}">${this.esc(row.po_no)}</a> ${statusBadge(row.po_status)}` : `<span class="cell-muted">No order yet</span>`}${row.gr_no ? `<div><a class="doc-no" href="#/receiving/${encodeURIComponent(row.gr_no)}">${this.esc(row.gr_no)}</a></div>` : ""}${row.return_ref ? `<div class="cell-muted doc-no">${this.esc(row.return_ref)}</div>` : ""}</td></tr>`).join("")}</tbody></table></div></section><div id="unorderedAction"></div>`;
    document.querySelectorAll('input[name="unorderedChoice"]').forEach((input) => {
      input.addEventListener("change", () => {
        UI.showTabOf(input);
        this.action(rows.find((row) => row.id === input.value));
      });
    });
    this.action(null);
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
        actions: `<button type="button" class="btn btn-danger" id="unorderedReject">Reject</button><button type="button" class="btn btn-primary" id="unorderedApprove">Approve exception</button>`,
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
        if (!window.confirm(`Raise an order to ${row.supplier} for ${formatQty(row.qty)} ${row.uom || ""} of ${row.item} at ${formatMoney(unitPrice)} per unit before GST?`)) return;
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
    body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Record goods that arrived without an order</h2><p class="card-sub">This records the exception only. There is no order, so it does not put stock on the shelf.</p></div></div>
      <div class="card-body">${UI.decisionBar({
        note: "Supplier, item, quantity, location and the reason are needed. Serial numbers are one per unit for a serialised item.",
        fields: `<label class="field">Supplier code<input id="unoSupplier" class="doc-no" autocomplete="off"></label><label class="field">Item code<input id="unoItem" class="doc-no" autocomplete="off"></label><label class="field">Quantity<input id="unoQty" inputmode="decimal" min="0" step="any"></label><label class="field">${Labels.term("location")} code<input id="unoLocation" class="doc-no" autocomplete="off"></label><label class="field">Delivery challan number<input id="unoChallan" autocomplete="off"></label><label class="field">Why did it come without an order?<input id="unoReason" autocomplete="off"></label><label class="field">Serial numbers (optional)<textarea id="unoSerials" rows="2"></textarea></label>`,
        actions: `<button type="button" class="btn btn-primary" id="unoRecord">Record and ask the purchase manager</button>`,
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
