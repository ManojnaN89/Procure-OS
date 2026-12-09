/**
 * Service confirmations: the requester records what was done by percent, quantity or amount, and can reverse a confirmation.
 * The two jobs sit in tabs, both drawn from one read, both work lists with one Next step button per row. Confirm opens
 * the service's short form in a side panel (`[data-po] .svc-basis / .svc-value / .svc-send`); View opens a confirmation
 * with its History and, while allowed, the reversal. `#svcDone` holds the confirmations. Ordered, confirmed, left,
 * amount and signed-link status all come from the API; the screen never calculates a service value. A service's
 * invoice stays on hold until the requester confirms it.
 */
const ServicesView = {
  esc(value) {
    return escapeHtml(value);
  },

  async render(container, params, tab = params?.tab === "done" ? "done" : "todo") {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <h1>Service confirmations</h1>
      </div>
      <details class="more"><summary>Invoice holds</summary>
        <div class="cell-muted">Any invoice for an unconfirmed service stays on hold.</div>
      </details>
      <div id="serviceBody">${UI.loadingState(4, "Loading services…")}</div>`;
    let data;
    try {
      data = await API.getJSON("/api/services/to-confirm");
    } catch (error) {
      const body = document.getElementById("serviceBody");
      if (!body) return;
      body.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "service confirmations", error })
        : UI.errorState({ title: "Services could not load", text: (error && error.detail) || "Reload the page to try again." });
      return;
    }
    const body = document.getElementById("serviceBody");
    if (!body || !document.body.contains(body)) return;
    body.innerHTML = UI.tabs("serviceTabs", [
      { key: "todo", label: "To confirm", count: data.lines.length, hot: !!data.lines.length, html: this.toConfirm(data) },
      { key: "done", label: "Your confirmations", count: data.entries.length, html: this.confirmations(data) },
    ], tab);
    const lines = new Map(data.lines.map((line) => [this.key(line), line]));
    body.querySelectorAll("[data-svc-open]").forEach((button) => {
      button.onclick = () => this.openConfirm(body, lines.get(button.dataset.svcOpen), button);
    });
    const entries = new Map(data.entries.map((entry) => [String(entry.id), entry]));
    body.querySelectorAll("[data-service-activity]").forEach((button) => {
      button.onclick = () => this.openEntry(body, entries.get(button.dataset.serviceActivity), button);
    });
    if (params?.entry && entries.has(params.entry)) this.openEntry(body, entries.get(params.entry));
  },

  key(line) {
    return `${line.po_no}-${line.line_no}`;
  },

  /** A confirmation's own page of detail: the reversal while allowed, then its History. */
  openEntry(host, entry, opener) {
    const panel = UI.openPreview(host, {
      id: "service-activity-preview", title: entry.name || "Service confirmation", number: entry.id,
      status: this.entryStatus(entry),
      href: Auth.can("track.view") ? TrackView.href(entry.id) : "", openLabel: "Track service confirmation",
      facets: [["Order", UI.documentNumber(entry.po_no)], ["Confirmed", UI.date(entry.on)],
        ["Amount", Auth.can("price.view") ? UI.money(entry.amount) : ""], ["How", this.via(entry)]],
      tabs: [{ key: "details", label: "Reversal", html: '<div id="serviceReverseAction"></div>' }, OpsKit.historyTab()],
    }, { opener });
    this.reverseAction(entry);
    void OpsKit.mountHistory(panel, ...this.historySource(entry));
  },

  /** What the History tab reads for a confirmation: the record type, its number and the dates the row itself carries. */
  historySource(entry) {
    return ["service_entry", entry.id, [{ title: "Service confirmed", date: entry.on },
      ...(entry.reversed_on ? [{ title: "Confirmation reversed", date: entry.reversed_on }] : [])]];
  },

  /** The form of one service, in a side panel opened by its Confirm button. */
  openConfirm(host, line, opener) {
    if (!line) return;
    const panel = UI.openPreview(host, {
      id: "service-confirm-preview", title: line.name, number: line.po_no, status: this.invoiceStatus(line),
      facets: [["Supplier", this.esc(line.supplier)], ["Needed by", line.need_by ? UI.date(line.need_by) : ""],
        ["Value", Auth.can("price.view") ? UI.money(line.amount) : ""]],
      body: `<section class="c3-service-row" id="svc-${this.esc(this.key(line))}" data-po="${this.esc(line.po_no)}" data-line="${this.esc(line.line_no)}">
        ${UI.statStrip([
    { label: "Ordered", value: `${formatQty(line.ordered)} ${UI.unit(line.uom)}`.trim() },
    { label: "Confirmed so far", value: `${formatQty(line.confirmed)} ${UI.unit(line.uom)}`.trim() },
    { label: "Left to confirm", value: `${formatQty(line.left)} ${UI.unit(line.uom)}`.trim() },
  ], "Service quantities")}
        ${this.confirmFields(line)}
        ${this.confirmButton()}
      </section>`,
    }, { opener });
    panel.querySelector(".svc-send").addEventListener("click", () => this.confirm(panel.querySelector("[data-po]")));
  },

  toConfirm(data) {
    if (!data.lines.length) {
      return UI.emptyState({ title: "Nothing is waiting for your confirmation", text: "A service you asked for appears here once its order has been sent to the supplier.", icon: "ti-clipboard-check" });
    }
    const priced = Auth.can("price.view");
    const table = UI.dataTable({
      label: "Services to confirm", worklist: true, empty: "Nothing is waiting for your confirmation",
      columns: [
        { key: "no", label: "Number", type: "doc" }, { key: "item", label: "Service" },
        { key: "qty", label: "Qty", type: "qty" }, { key: "supplier", label: "Supplier", type: "person" },
        { key: "need", label: "Needed by", type: "date" }, { key: "state", label: "Status", type: "status" },
        ...(priced ? [{ key: "amount", label: "Value", type: "money" }] : []),
        UI.nextStepColumn(),
      ],
      rows: data.lines.map((line) => ({
        key: this.key(line),
        values: { no: line.po_no, item: line.name, qty: line.left, supplier: line.supplier, need: line.need_by || "", amount: line.amount },
        cells: {
          no: UI.documentNumber(line.po_no, { href: ReceivingView.orderHref(line.po_no) }),
          item: UI.tableText(line.name),
          qty: UI.tableText(`${formatQty(line.left)} ${UI.unit(line.uom)}`.trim()),
          supplier: UI.tableText(line.supplier),
          need: line.need_by || "",
          state: this.invoiceStatus(line),
          amount: UI.listMoney(line.amount),
          actions: UI.nextStep("Confirm", { data: { svcOpen: this.key(line) } }),
        },
      })),
    });
    return `<div class="card c3-service-list">${table}</div>
      ${data.lines.length === 500 ? `<div class="card-foot cell-muted">First 500 records</div>` : ""}`;
  },

  /** "Invoice held" is the one chip (someone waits on this person); the other invoice states are plain words. */
  invoiceStatus(line) {
    if (line.invoice_state === "held") {
      return OpsKit.status("Invoice held", { act: true, reason: "The supplier's invoice stays on hold until you confirm this service" });
    }
    return OpsKit.status({ invoiced: "Invoiced", not_invoiced: "Not invoiced" }[line.invoice_state] || "");
  },

  confirmFields(line) {
    return `<div class="form-grid u-mt-3">
      <label>How you measure it<select class="svc-basis"><option value="pct">Percent of the order</option><option value="qty">Quantity</option><option value="amount">Amount in rupees</option></select></label>
      <label>How much was done<input class="svc-value" type="number" inputmode="decimal" min="0.0001" step="0.0001" data-whole="${Boolean(line?.whole_quantity)}" data-unit="${this.esc(line?.uom)}"></label>
      </div><details class="u-mt-2"><summary>Period and remarks (optional)</summary>
        <div class="form-grid u-mt-2">
          <label>Period from<input class="svc-from" type="date"></label>
          <label>Period to<input class="svc-to" type="date"></label>
          <label>Remarks<input class="svc-remarks" autocomplete="off"></label>
        </div></details>`;
  },

  confirmButton() {
    return `<span class="field-error svc-note" role="alert"></span>${UI.formActions({
      primary: `<button type="button" class="btn btn-primary svc-send"><i class="ti ti-check" aria-hidden="true"></i>Confirm service</button>`,
    })}`;
  },

  async confirm(box, onDecision) {
    if (!box) return;
    const note = box.querySelector(".svc-note");
    const basis = box.querySelector(".svc-basis");
    const field = box.querySelector(".svc-value");
    const whole = basis.value === "qty" && field.dataset.whole === "true";
    field.step = whole ? "1" : "0.0001";
    field.min = whole ? "1" : "0.0001";
    if (quantityError(field, { field: "amount completed", unit: basis.value === "qty" ? field.dataset.unit : "" })) {
      field.focus();
      return;
    }
    const value = field.value;
    note.textContent = "";
    const button = box.querySelector(".svc-send");
    button.disabled = true;
    let result;
    try {
      result = await API.postJSON("/api/services/confirm", {
        po_no: box.dataset.po,
        line_no: Number(box.dataset.line),
        basis: basis.value,
        value,
        period_from: box.querySelector(".svc-from").value || null,
        period_to: box.querySelector(".svc-to").value || null,
        remarks: box.querySelector(".svc-remarks").value,
      });
    } catch {
      result = { ok: false, data: { detail: "The server could not be reached; nothing was confirmed." } };
    } finally {
      button.disabled = false;
    }
    if (!result.ok) {
      note.textContent = result.data.detail || "The confirmation was not recorded.";
      return;
    }
    if (onDecision) onDecision(result.data);
    else {
      const href = `#/services?tab=done&entry=${encodeURIComponent(result.data.entry)}`;
      UI.actionToast({ number: result.data.entry, outcome: "confirmed", detail: UI.money(result.data.amount),
        next: { message: result.data.rematched ? "Invoices checked again" : "Recorded against the purchase order", documents: [{ no: box.dataset.po }] }, href });
      this.render(document.getElementById("appContent"));
    }
  },

  entryStatus(entry) {
    const words = { posted: "Confirmed", reversed: "Reversed" };
    return OpsKit.status(words[entry.status] || String(entry.status || "").replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()),
      { reason: entry.reversed_on ? `Reversed ${UI.date(entry.reversed_on)}` : "" });
  },

  confirmations(data) {
    if (!data.entries.length) {
      return `<div id="svcDone">${UI.emptyState({ title: "You have not confirmed a service yet", text: "Confirm a service on the To confirm tab and it will appear here.", icon: "ti-history" })}</div>`;
    }
    const priced = Auth.can("price.view");
    const table = UI.dataTable({
      label: "Your service confirmations", worklist: true, empty: "You have not confirmed a service yet",
      columns: [
        { key: "no", label: "Number", type: "doc" }, { key: "order", label: "Order", type: "doc" },
        { key: "item", label: "Service" }, { key: "qty", label: "Qty", type: "qty" },
        { key: "on", label: "Confirmed", type: "date" }, { key: "state", label: "Status", type: "status", width: 120 },
        ...(priced ? [{ key: "amount", label: "Value", type: "money" }] : []),
        UI.nextStepColumn(),
      ],
      rows: data.entries.map((entry) => ({
        key: String(entry.id),
        values: { no: entry.id, order: entry.po_no, item: entry.name, qty: entry.qty, on: entry.on, amount: entry.amount },
        cells: {
          no: UI.documentNumber(entry.id), order: UI.documentNumber(entry.po_no, { href: `#/purchase-orders/${encodeURIComponent(entry.po_no)}` }),
          item: UI.tableText(entry.name, "", `${entry.name} · ${entry.supplier || ""}`),
          qty: UI.tableText(`${formatQty(entry.qty)} ${entry.uom || ""}`.trim()),
          on: entry.on, state: this.entryStatus(entry), amount: UI.listMoney(entry.amount),
          actions: UI.nextStep("View", { data: { serviceActivity: entry.id } }),
        },
      })),
    });
    return `<div id="svcDone"><section class="card">${table}
      ${data.entries.length === 500 ? `<div class="card-foot cell-muted">First 500 records</div>` : ""}</section></div>`;
  },

  via(entry) {
    if (entry.status === "reversed") return "Reversed";
    if (entry.via === "emailed link") return "Through the emailed link";
    if (entry.via === "app") return "In the app";
    return this.esc(entry.via || "Recorded");
  },

  reverseAction(entry) {
    const box = document.getElementById("serviceReverseAction");
    if (!box) return;
    if (!entry.can_reverse) {
      box.innerHTML = UI.recordEmpty(`${entry.id} cannot be reversed; it is final.`);
      return;
    }
    box.innerHTML = UI.decisionBar({
      note: `You can reverse ${this.esc(entry.id)} · ${this.esc(entry.name)} · ${UI.money(entry.amount)}`,
      fields: `<label class="field">Reason for reversal<input id="serviceReverseReason" autocomplete="off"></label>`,
      actions: `<button type="button" class="btn btn-danger" id="serviceReverseGo">Reverse confirmation</button>`,
      label: `Reverse ${entry.id}`,
    });
    document.getElementById("serviceReverseGo").addEventListener("click", async () => {
      const reason = document.getElementById("serviceReverseReason").value.trim();
      if (!reason) {
        this.reverseNote("Say why the confirmation is reversed.");
        return;
      }
      if (!await UI.confirmAction({
        title: "Reverse service confirmation?", confirmLabel: "Reverse confirmation", danger: true,
        message: `Reverse ${entry.id}: ${formatQty(entry.qty)} ${entry.uom || ""} of ${entry.name} for ${UI.money(entry.amount)}? Its invoice goes back on hold.`,
      })) return;
      this.reverseNote("");
      const button = document.getElementById("serviceReverseGo");
      button.disabled = true;
      let result;
      try {
        result = await API.postJSON(`/api/services/entries/${encodeURIComponent(entry.id)}/reverse`, { reason });
      } catch {
        result = { ok: false, data: { detail: "The server could not be reached; nothing was reversed." } };
      } finally {
        button.disabled = false;
      }
      if (!result.ok) {
        this.reverseNote(result.data.detail || "The confirmation was not reversed.");
        return;
      }
      const href = `#/services?tab=done&entry=${encodeURIComponent(entry.id)}`;
      if (result.data.proposal_id) UI.toast(`${entry.id} reversal proposed · Waiting for approval`, "success", href);
      else UI.toast(`${entry.id} reversed · Accounts reviews the invoice hold`, "success", href);
      this.render(document.getElementById("appContent"), null, "done");
    });
  },

  reverseNote(text) {
    let note = document.getElementById("serviceReverseNote");
    if (!note) {
      document.getElementById("serviceReverseAction").insertAdjacentHTML("beforeend", `<div id="serviceReverseNote" class="field-error" role="alert"></div>`);
      note = document.getElementById("serviceReverseNote");
    }
    note.textContent = text;
  },
};
