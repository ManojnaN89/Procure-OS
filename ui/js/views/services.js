/**
 * Confirm services: the requester records what was done by percent, quantity or amount, and can reverse a confirmation.
 * The two jobs sit in tabs. Ordered, confirmed, remaining, amount and signed-link status all come from the API; the
 * screen never calculates a service value. A service's invoice stays on hold until the requester confirms it.
 */
const ServicesView = {
  esc(value) {
    return escapeHtml(value);
  },

  async render(container) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div><h1>Confirm services</h1>
          <p>Services you asked for that the supplier has delivered. Your confirmation is the service receipt.</p></div>
      </div>
      ${UI.callout("info", "Why your confirmation is needed", "<p>A service is not received by the store: you confirm what was done. Its invoice stays on hold until you do. If you get it wrong, you can reverse the confirmation inside the correction window.</p>")}
      <div id="serviceBody">${UI.tabs("serviceTabs", [
        { key: "todo", label: "To confirm", html: `<div id="serviceTodo">${UI.loadingState(4, "Loading services…")}</div>` },
        { key: "done", label: "Your confirmations", html: '<div id="serviceDone"></div>' },
      ], "todo")}</div>`;
    this.show("todo");
  },

  show(tab) {
    UI.showTab("serviceTabs", tab);
    this.activeTab = tab;
    tab === "todo" ? this.toConfirm() : this.confirmations();
  },

  async load() {
    try {
      return await API.getJSON("/api/services/to-confirm");
    } catch {
      return null;
    }
  },

  async toConfirm() {
    const body = document.getElementById("serviceTodo");
    if (!body) return;
    body.innerHTML = UI.loadingState(5, "Loading services waiting for confirmation…");
    const data = await this.load();
    if (!data) {
      body.innerHTML = UI.errorState({ title: "Services could not load", text: "Reload the page to try again." });
      return;
    }
    if (!document.body.contains(body)) return;
    this.serviceData = data;
    const reversible = data.entries.filter((entry) => entry.can_reverse).length;
    const figures = `<div class="card-grid" style="margin-bottom:var(--space-3);">
      ${UI.kpi({ label: "To confirm", value: String(data.lines.length), sub: data.lines.length ? "Your confirmation is the receipt" : "Nothing waiting" })}
      ${UI.kpi({ label: "Your confirmations", value: String(data.entries.length), sub: "Recorded with amount and date" })}
      ${UI.kpi({ label: "Can still reverse", value: String(reversible), sub: "Inside the correction window" })}
    </div>`;
    if (!data.lines.length) {
      body.innerHTML = figures + UI.emptyState({ title: "Nothing is waiting for your confirmation", text: "A service appears here after its order has been sent to the supplier.", icon: "ti-clipboard-check" });
      return;
    }
    body.innerHTML = figures + `<section class="card"><div class="card-head"><div><h2 class="card-title">Services to confirm</h2><p class="card-sub">${plural(data.lines.length, "service", "services")} · select one, then say how much was done</p></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th></th><th>Service</th><th>Supplier</th><th>Order</th><th>Ordered</th><th>Confirmed so far</th><th>Left</th><th>Need by</th></tr></thead>
      <tbody>${data.lines.map((line) => `<tr><td><input type="radio" name="serviceLine" value="${this.esc(`${line.po_no}-${line.line_no}`)}" aria-label="Confirm ${this.esc(line.name)}"></td>
        <td>${this.esc(line.name)}<div class="cell-muted">${this.esc(line.uom || "")}</div></td><td>${this.esc(line.supplier)}</td><td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(line.po_no)}">${this.esc(line.po_no)}</a> line ${this.esc(line.line_no)}</td>
        <td>${this.esc(formatQty(line.ordered))} ${this.esc(line.uom || "")}<div class="cell-muted">${formatCurrency(line.amount)}</div></td><td>${this.esc(formatQty(line.confirmed))}<div class="cell-muted">${formatCurrency(line.confirmed_amount)}</div></td><td>${this.esc(formatQty(line.left))}</td><td>${formatDate(line.need_by)}</td></tr>`).join("")}</tbody></table></div></section>
      <div id="serviceAction"></div>`;
    body.querySelectorAll('input[name="serviceLine"]').forEach((input) => {
      input.addEventListener("change", () => this.serviceAction(data.lines.find((line) => `${line.po_no}-${line.line_no}` === input.value)));
    });
    this.serviceAction(null);
  },

  serviceAction(line) {
    const box = document.getElementById("serviceAction");
    if (!box) return;
    if (!line) {
      box.innerHTML = UI.decisionBar({ note: "Now: select a service you asked for. You confirm how much was done; the API converts your percent, quantity or amount into the accepted service quantity and value.", label: "Service confirmation" });
      return;
    }
    box.innerHTML = UI.decisionBar({
      note: `Now: you confirm this service. ${this.esc(line.name)} · ${this.esc(line.supplier)} · ${this.esc(formatQty(line.left))} ${this.esc(line.uom || "")} left`,
      fields: `<label class="field">Basis<select id="serviceBasis"><option value="pct">Percent of the order</option><option value="qty">Quantity</option><option value="amount">Amount in rupees</option></select></label>
        <label class="field">Value<input id="serviceValue" inputmode="decimal" min="0" step="any"></label>
        <label class="field">Period from (optional)<input id="serviceFrom" type="date"></label>
        <label class="field">Period to (optional)<input id="serviceTo" type="date"></label>
        <label class="field">Remarks (optional)<input id="serviceRemarks" autocomplete="off"></label>`,
      actions: `<button type="button" class="btn btn-primary" id="serviceGo"><i class="ti ti-check" aria-hidden="true"></i>Confirm service</button>`,
      label: `Confirm ${line.name}`,
    });
    document.getElementById("serviceGo").addEventListener("click", async () => this.confirm(line));
  },

  async confirm(line) {
    const basis = document.getElementById("serviceBasis").value;
    const value = document.getElementById("serviceValue").value;
    if (value === "" || Number(value) <= 0) {
      this.serviceNote("Say how much of the service was done.");
      return;
    }
    const button = document.getElementById("serviceGo");
    button.disabled = true;
    const result = await API.postJSON("/api/services/confirm", {
      po_no: line.po_no,
      line_no: Number(line.line_no),
      basis,
      value,
      period_from: document.getElementById("serviceFrom").value || null,
      period_to: document.getElementById("serviceTo").value || null,
      remarks: document.getElementById("serviceRemarks").value,
    });
    button.disabled = false;
    if (!result.ok) {
      this.serviceNote(result.data.detail || "The confirmation was not recorded.");
      return;
    }
    UI.toast(`Service confirmed as ${this.esc(result.data.entry)} for ${formatCurrency(result.data.amount)}.`, "success");
    this.show("todo");
  },

  serviceNote(text) {
    let note = document.getElementById("serviceNote");
    if (!note) {
      const box = document.getElementById("serviceAction");
      box.insertAdjacentHTML("beforeend", `<div id="serviceNote" class="field-error" role="alert"></div>`);
      note = document.getElementById("serviceNote");
    }
    note.textContent = text;
  },

  async confirmations() {
    const body = document.getElementById("serviceDone");
    if (!body) return;
    body.innerHTML = UI.loadingState(5, "Loading your service confirmations…");
    const data = this.serviceData || await this.load();
    if (!data) {
      body.innerHTML = UI.errorState({ title: "Service confirmations could not load", text: "Reload the page to try again." });
      return;
    }
    if (!document.body.contains(body)) return;
    if (!data.entries.length) {
      body.innerHTML = UI.emptyState({ title: "You have not confirmed a service yet", text: "Confirm a service on the To confirm tab and it will appear here.", icon: "ti-history" });
      return;
    }
    body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Your confirmations</h2>
      <p class="card-sub">${plural(data.entries.length, "confirmation", "confirmations")} · how each arrived and whether it can still be reversed</p></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th></th><th>Entry</th><th>Order</th><th>Service</th><th>Confirmed</th><th>Amount</th><th>On</th><th>How</th><th>Status</th></tr></thead>
      <tbody>${data.entries.map((entry) => `<tr><td>${entry.can_reverse ? `<input type="radio" name="serviceEntry" value="${this.esc(entry.id)}" aria-label="Reverse ${this.esc(entry.id)}">` : ""}</td><td class="doc-no">${this.esc(entry.id)}</td><td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(entry.po_no)}">${this.esc(entry.po_no)}</a> line ${this.esc(entry.line_no)}</td><td>${this.esc(entry.name)}<div class="cell-muted">${this.esc(entry.supplier)}</div></td><td>${this.esc(formatQty(entry.qty))} ${this.esc(entry.uom || "")}</td><td>${formatCurrency(entry.amount)}</td><td>${formatDate(entry.on)}</td><td>${this.via(entry)}${entry.period_from || entry.period_to ? `<div class="cell-muted">${entry.period_from ? formatDate(entry.period_from) : "—"} to ${entry.period_to ? formatDate(entry.period_to) : "—"}</div>` : ""}</td><td>${statusBadge(entry.status)}${entry.reversed_on ? `<div class="cell-muted">reversed ${formatDate(entry.reversed_on)}</div>` : ""}</td></tr>`).join("")}</tbody></table></div></section><div id="serviceReverseAction"></div>`;
    body.querySelectorAll('input[name="serviceEntry"]').forEach((input) => {
      input.addEventListener("change", () => this.reverseAction(data.entries.find((entry) => String(entry.id) === input.value)));
    });
    this.reverseAction(null);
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
        note: entry ? `Now: this confirmation can no longer be reversed; ${this.esc(entry.id)} is final.`
          : "Now: select a confirmation to reverse it. The API decides whether it is inside the correction window or needs approval.",
        label: "Reverse service confirmation",
      });
      return;
    }
    box.innerHTML = UI.decisionBar({
      note: `Now: you can reverse this confirmation. ${this.esc(entry.id)} · ${this.esc(entry.name)} · ${formatCurrency(entry.amount)}`,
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
      const button = document.getElementById("serviceReverseGo");
      button.disabled = true;
      const result = await API.postJSON(`/api/services/entries/${encodeURIComponent(entry.id)}/reverse`, { reason });
      button.disabled = false;
      if (!result.ok) {
        this.reverseNote(result.data.detail || "The confirmation was not reversed.");
        return;
      }
      if (result.data.proposal_id) UI.toast(`Reversal proposed for approval (proposal ${result.data.proposal_id}).`, "success");
      else UI.toast("Service confirmation reversed.", "success");
      this.show("done");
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
