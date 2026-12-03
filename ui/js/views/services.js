/**
 * Confirm services: the requester records what was done by percent, quantity or amount, and can reverse a confirmation.
 * The two jobs sit in tabs, both drawn from one read. Each service waiting is a card with its own short form (the
 * walk-through fills `[data-po] .svc-basis / .svc-value / .svc-send` and reads `#svcDone`). Ordered, confirmed, left,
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
        <h1>Confirm services</h1>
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
    body.querySelectorAll(".svc-send").forEach((button) => button.addEventListener("click", () => this.confirm(button.closest("[data-po]"))));
    body.querySelectorAll('input[name="serviceEntry"]').forEach((input) => {
      input.addEventListener("change", () => this.reverseAction(data.entries.find((entry) => String(entry.id) === input.value)));
    });
    this.reverseAction(null);
    const entries = new Map(data.entries.map((entry) => [String(entry.id), entry]));
    body.querySelectorAll("[data-service-activity]").forEach((button) => {
      button.onclick = () => this.openActivity(body, entries.get(button.dataset.serviceActivity), button);
    });
    if (params?.entry && entries.has(params.entry)) this.openActivity(body, entries.get(params.entry));
  },

  openActivity(host, entry, opener) {
    const panel = UI.openPreview(host, {
      id: "service-activity-preview", title: entry.name || "Service confirmation", number: entry.id,
      status: statusBadge(entry.status),
      href: Auth.can("track.view") ? TrackView.href(entry.id) : "", openLabel: "Track service confirmation",
      facets: [["Order", UI.documentNumber(entry.po_no)], ["Confirmed", UI.date(entry.on)]],
      body: '<div data-record-activity></div>',
    }, { opener });
    void UI.activity(panel.querySelector("[data-record-activity]"), { type: "service_entry", id: entry.id });
  },

  toConfirm(data) {
    if (!data.lines.length) {
      return UI.emptyState({ title: "Nothing is waiting for your confirmation", text: "A service you asked for appears here once its order has been sent to the supplier.", icon: "ti-clipboard-check" });
    }
    return `<div class="card c3-service-list">${data.lines.map((line) => this.card(line, data.lines.length === 1)).join("")}</div>
      ${data.lines.length === 500 ? `<div class="card-foot cell-muted">First 500 records</div>` : ""}`;
  },

  /** One service waiting: what was ordered and confirmed so far (the API's figures), and the form to confirm more.
   * With several cards no button is primary, so the page never shows more than one. */
  card(line, only) {
    const key = `${line.po_no}-${line.line_no}`;
    return `<section class="c3-service-row" id="svc-${this.esc(key)}" data-po="${this.esc(line.po_no)}" data-line="${this.esc(line.line_no)}">
      <div class="c3-service-head"><div>
        <h2 class="card-title">${this.esc(line.name)}</h2>
        <p class="card-sub">${this.esc(line.supplier)} · ${UI.documentNumber(line.po_no, { href: ReceivingView.orderHref(line.po_no) })}${line.need_by ? ` · needed by ${UI.date(line.need_by)}` : ""}</p>
      </div><div class="c3-service-amount"><strong>${UI.wholeMoney(line.amount)}</strong>
        ${this.invoiceChip(line)}${UI.statusChip("To confirm", "waiting")}</div></div>
        ${UI.statStrip([
          { label: "Ordered", value: `${formatQty(line.ordered)} ${UI.unit(line.uom)}`.trim() },
          { label: "Confirmed so far", value: `${formatQty(line.confirmed)} ${UI.unit(line.uom)}`.trim() },
          { label: "Left to confirm", value: `${formatQty(line.left)} ${UI.unit(line.uom)}`.trim() },
        ], "Service quantities")}
        ${this.confirmFields(line)}
        ${this.confirmButton(only)}
    </section>`;
  },

  invoiceChip(line) {
    const state = {
      held: ["Invoice held", "waiting"],
      invoiced: ["Invoiced", "info"],
      not_invoiced: ["Not invoiced", "draft"],
    }[line.invoice_state];
    return state ? UI.statusChip(...state) : "";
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

  confirmButton(primary = true) {
    return `<span class="field-error svc-note" role="alert"></span>${UI.formActions({
      primary: `<button type="button" class="btn${primary ? " btn-primary" : ""} svc-send"><i class="ti ti-check" aria-hidden="true"></i>Confirm service</button>`,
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

  confirmations(data) {
    const list = data.entries.length
      ? `<section class="card"><div class="card-head"><div><h2 class="card-title">Your Confirmations</h2>
      <p class="card-sub">${plural(data.entries.length, "confirmation")}</p></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th><span class="sr-only">Select</span></th><th>Entry</th><th>Order</th><th>Service</th><th class="num">Confirmed</th><th class="num">Amount</th><th>On</th><th>How</th><th>Status</th></tr></thead>
      <tbody>${data.entries.map((entry) => `<tr><td>${entry.can_reverse ? `<input type="radio" name="serviceEntry" value="${this.esc(entry.id)}" aria-label="Reverse ${this.esc(entry.id)}">` : `<span class="cell-muted text-xs">Cannot be reversed</span>`}</td><td class="doc-no"><button type="button" class="btn btn-sm" data-service-activity="${this.esc(entry.id)}">${this.esc(entry.id)}</button></td><td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(entry.po_no)}">${this.esc(entry.po_no)}</a> line ${this.esc(entry.line_no)}</td><td>${this.esc(entry.name)}<div class="cell-muted">${this.esc(entry.supplier)}</div></td><td class="num">${this.esc(formatQty(entry.qty))} ${this.esc(entry.uom || "")}</td><td class="num">${UI.money(entry.amount)}</td><td>${UI.date(entry.on)}</td><td>${this.via(entry)}${entry.period_from || entry.period_to ? `<div class="cell-muted">${entry.period_from ? UI.date(entry.period_from) : "—"} to ${entry.period_to ? UI.date(entry.period_to) : "—"}</div>` : ""}</td><td>${statusBadge(entry.status)}${entry.reversed_on ? `<div class="cell-muted">reversed ${UI.date(entry.reversed_on)}</div>` : ""}</td></tr>`).join("")}</tbody></table></div>
      ${data.entries.length === 500 ? `<div class="card-foot cell-muted">First 500 records</div>` : ""}</section><div id="serviceReverseAction"></div>`
      : UI.emptyState({ title: "You have not confirmed a service yet", text: "Confirm a service on the To confirm tab and it will appear here.", icon: "ti-history" });
    return `<div id="svcDone">${list}</div>`;
  },

  via(entry) {
    if (entry.status === "reversed") return "Reversed";
    if (entry.via === "emailed link") return "Confirmed through the emailed link";
    if (entry.via === "app") return "Confirmed in the app";
    return this.esc(entry.via || "Confirmation recorded");
  },

  reverseAction(entry) {
    const box = document.getElementById("serviceReverseAction");
    if (!box) return;
    if (!entry || !entry.can_reverse) {
      box.innerHTML = UI.decisionBar({
        note: entry ? `${this.esc(entry.id)} can no longer be reversed; it is final.`
          : "Select a confirmation to reverse it. Inside the correction window it is reversed at once; after it, the purchase manager approves.",
        label: "Reverse service confirmation",
      });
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
