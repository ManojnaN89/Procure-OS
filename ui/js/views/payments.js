/** Payment run on the A13a kit: UI.card/pill/stageStrip/decisionBar/why and the shared table/trace classes. */
const PaymentsView = {
  esc(value) { return escapeHtml(value); },

  STATUS: {
    proposed: "Waiting for approval", approved: "Approved", file_generated: "Bank file made", paid: "Paid",
    cancelled: "Cancelled", planned: "Planned", in_file: "In the bank file", recorded: "Recorded, waiting for the bank",
    settled: "Settled by the bank", failed: "Returned by the bank", reversed: "Reversed",
    requested: "Requested", in_run: "In a payment run", recovering: "Recovering", recovered: "Recovered",
    used: "Used", rejected: "Rejected",
  },
  TONE: {
    proposed: "waiting", approved: "done", file_generated: "info", paid: "done", cancelled: "draft",
    planned: "waiting", in_file: "info", recorded: "waiting", settled: "done", failed: "blocked", reversed: "draft",
    requested: "waiting", in_run: "info", recovering: "waiting", recovered: "done", used: "done", rejected: "blocked",
  },

  canRead() { return Auth.can("payment.view", "payment.approve"); },
  canPropose() { return Auth.can("payment.propose"); },
  canRecord() { return Auth.can("payment.record"); },
  docNo(value) { return `<span class="doc-no">${this.esc(value)}</span>`; },
  status(value) {
    const raw = String(value || "").replace(/_/g, " ");
    const label = this.STATUS[value] || raw.charAt(0).toUpperCase() + raw.slice(1);
    return UI.pill(label, this.TONE[value] || "draft");
  },
  supplierWord() { return UI.label("supplier", "Supplier"); },
  ruleText(raw) {
    const text = UI.ruleWords(raw || "");
    const found = /^([A-Z]+-\d+) v(\d+)$/.exec(text);
    if (!found) return text;
    const name = found[1].startsWith("PAY") ? "Payment approval rule" : found[1].startsWith("ADV") ? "Advance approval rule" : "Approval rule";
    return `${name} ${found[1]}, version ${found[2]}`;
  },
  pluralLabel(key, fallback) {
    const labels = ((typeof Auth !== "undefined" && Auth.me) || {}).labels || {};
    return escapeHtml((labels[key] || {}).plural || fallback);
  },

  async render(container, params) {
    if (!this.canRead()) {
      container.innerHTML = UI.errorState({ title: "Payments are not available to your role", text: "Ask an administrator for payment access if you need to plan or approve a run." });
      return;
    }
    if (params && params.id) return this.renderRun(container, params.id);
    return this.renderList(container);
  },

  async renderList(container) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div><h1>${this.pluralLabel("payment", "Payments")}</h1><p>What is due, the approval chain for a run, the bank file and the bank's own settlement.</p></div>
      </div>
      ${this.canPropose() ? UI.card({
        title: "Plan a payment run",
        sub: "Small suppliers are considered first. The server checks every invoice, advance, tax row and bank account again before approval and before the file is made.",
        body: `<form id="runPlanForm" class="form-grid">
          <label>Run date<input id="runDate" type="date" required value="${new Date().toISOString().slice(0, 10)}"></label>
          <label>Pay what is due within (days)<input id="runWindow" type="number" min="0" value="7" required></label>
          <label class="check-field"><input id="runAdvances" type="checkbox" checked> Include approved advances</label>
          <div class="form-actions" style="grid-column:1/-1;"><button type="button" class="btn" id="previewRun">See what is due</button><button type="submit" class="btn btn-primary" id="planRun">Send the run for approval</button></div>
          <div id="planNote" class="field-error text-sm" role="status" style="grid-column:1/-1;"></div>
        </form>
        <div id="duePreview"></div>`,
      }) : UI.callout("info", "Read only", "<p>Your role can review due invoices and payment runs, but cannot plan a run.</p>")}
      <div class="tabs" id="paymentTabs" role="tablist" aria-label="Payment views">
        <button type="button" class="tab active" role="tab" aria-selected="true" data-tab="runs">Runs</button>
        ${Auth.can("tds.confirm") ? `<button type="button" class="tab" role="tab" aria-selected="false" data-tab="tds">TDS to confirm</button>` : ""}
        <button type="button" class="tab" role="tab" aria-selected="false" data-tab="advances">Advances</button>
        <button type="button" class="tab" role="tab" aria-selected="false" data-tab="bank">Bank lines</button>
      </div>
      <div id="paymentBody">${UI.loadingState(4, "Loading payment runs")}</div>`;
    const previewButton = document.getElementById("previewRun");
    if (previewButton) previewButton.addEventListener("click", () => this.preview());
    const planForm = document.getElementById("runPlanForm");
    if (planForm) planForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const note = document.getElementById("planNote");
      const button = document.getElementById("planRun");
      button.disabled = true;
      button.textContent = "Planning…";
      try {
        const res = await API.postJSON("/api/payment-runs", {
          run_date: document.getElementById("runDate").value,
          window_days: document.getElementById("runWindow").value,
          include_advances: document.getElementById("runAdvances").checked,
        });
        if (res.ok) { UI.toast("Payment run planned. It now waits for the rule's approver.", "success"); window.location.hash = `#/payments/${encodeURIComponent(res.data.run)}`; return; }
        note.textContent = res.data.detail || "The run was not planned.";
      } catch { note.textContent = "The run could not be planned. Check your connection and try again."; }
      finally { button.disabled = false; button.textContent = "Send the run for approval"; }
    });
    document.querySelectorAll("#paymentTabs .tab").forEach((button) => button.addEventListener("click", () => {
      document.querySelectorAll("#paymentTabs .tab").forEach((tab) => {
        const active = tab === button;
        tab.classList.toggle("active", active);
        tab.setAttribute("aria-selected", String(active));
      });
      const draw = { runs: () => this.listRuns(), tds: () => this.tds(container), advances: () => this.advances(container), bank: () => this.bankLines(container) };
      draw[button.dataset.tab]();
    }));
    await this.listRuns();
  },

  async preview() {
    const box = document.getElementById("duePreview");
    if (!box) return;
    const date = document.getElementById("runDate");
    const windowDays = document.getElementById("runWindow");
    if (!date.value || windowDays.value === "") { box.innerHTML = UI.callout("warning", "Choose the run details", "<p>Enter a run date and a window in days.</p>"); return; }
    box.innerHTML = UI.loadingState(4, "Loading what is due");
    try {
      const data = await API.getJSON(`/api/payment-runs/due?on=${encodeURIComponent(date.value)}&window=${encodeURIComponent(windowDays.value)}`);
      if (!document.body.contains(box)) return;
      const includeAdvances = document.getElementById("runAdvances").checked;
      const rows = (data.due || []).filter((row) => includeAdvances || row.kind !== "advance");
      box.innerHTML = rows.length
        ? `<div class="table-wrap" style="margin-top:12px;"><table class="data-table"><thead><tr><th>For</th><th data-label="supplier">${this.supplierWord()}</th><th>Pay by</th><th>Small supplier</th><th>Total</th><th>TDS</th><th>Credit</th><th>Advance</th><th>Discount</th><th>Interest</th><th>To pay</th></tr></thead><tbody>
            ${rows.map((row) => `<tr><td>${row.kind === "advance" ? `Advance on ${this.docNo(row.po_no)}` : `<a href="#/invoices/${encodeURIComponent(row.invoice)}">${this.docNo(row.invoice)}</a>`}</td>
              <td>${this.esc(row.supplier)}</td><td>${formatDate(row.pay_by)}</td><td>${row.msme ? `Yes${row.msme_deadline ? ` · by ${formatDate(row.msme_deadline)}` : ""}` : "No"}</td>
              <td>${formatCurrency(row.total)}</td><td>${row.tds ? formatCurrency(row.tds) : "—"}${row.tds_status === "proposed" ? ` ${UI.pill("To confirm", "waiting", { dot: false })}` : ""}</td>
              <td>${row.credit ? formatCurrency(row.credit) : "—"}</td><td>${row.advance ? formatCurrency(row.advance) : "—"}</td><td>${row.discount ? formatCurrency(row.discount) : "—"}</td><td>${row.interest ? formatCurrency(row.interest) : "—"}</td>
              <td>${formatCurrency(row.net)} ${UI.why({ title: "How the amount to pay is worked out", rule: "Payment rule · server-calculated", rows: [["Invoice or advance total", formatCurrency(row.total)], ["TDS", formatCurrency(row.tds)], ["Credit note", formatCurrency(row.credit)], ["Advance taken off", formatCurrency(row.advance)], ["Discount", formatCurrency(row.discount)], ["Interest", formatCurrency(row.interest)], ["To pay", formatCurrency(row.net)]], note: "These are the inputs and result returned by the payment API. No figure is calculated in this screen." })}</td></tr>`).join("")}
          </tbody></table></div>`
        : UI.emptyState({ title: "Nothing is due in this window", text: "Approved invoices and advances appear here when their pay-by date is within the window.", icon: "ti-calendar-dollar", compact: true });
      if ((data.held || []).length) {
        box.insertAdjacentHTML("beforeend", UI.card({ title: "Held back", sub: "These items are not included in the preview.", body: `<ul class="list-plain">${data.held.map((held) => `<li>${this.docNo(held.item)}: ${this.esc(held.reason)}${held.amount ? ` · ${formatCurrency(held.amount)}` : ""}</li>`).join("")}</ul>` }));
      }
      UI.enhanceTables(box);
    } catch { if (document.body.contains(box)) box.innerHTML = UI.errorState({ title: "What is due could not load", text: "Reload the page; if it still fails, tell your administrator." }); }
  },

  async listRuns() {
    const body = document.getElementById("paymentBody");
    if (!body) return;
    body.innerHTML = UI.loadingState(4, "Loading payment runs");
    try {
      const rows = await API.getJSON("/api/payment-runs");
      if (!document.body.contains(body)) return;
      body.innerHTML = `<div id="tableWrap" class="table-wrap">${rows.length
        ? `<table class="data-table"><thead><tr><th>Run</th><th>Date</th><th>Payments</th><th>Total</th><th>Status</th></tr></thead><tbody>
            ${rows.map((row) => `<tr data-id="${this.esc(row.id)}" tabindex="0" aria-label="Open payment run ${this.esc(row.id)}"><td>${this.docNo(row.id)}</td><td>${formatDate(row.run_date)}</td>
              <td>${this.esc(plural(row.payments, "payment"))}</td><td>${formatCurrency(row.total)}</td><td>${this.status(row.status)}${row.cancel_reason ? `<div class="cell-muted text-xs">${this.esc(row.cancel_reason)}</div>` : ""}</td></tr>`).join("")}</tbody></table>`
        : UI.emptyState({ title: "No payment runs yet", next: this.canPropose() ? "choose a date above and press See what is due." : "wait for finance to plan a run.", icon: "ti-calendar-dollar" })}</div>`;
      body.querySelectorAll("tr[data-id]").forEach((tr) => {
        const open = () => { window.location.hash = `#/payments/${encodeURIComponent(tr.dataset.id)}`; };
        tr.addEventListener("click", open);
        tr.addEventListener("keydown", (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); open(); } });
      });
      UI.enhanceTables(body);
    } catch { if (document.body.contains(body)) body.innerHTML = UI.errorState({ title: "Payment runs could not load", text: "Reload the page; if it still fails, tell your administrator." }); }
  },

  async tds(container) {
    const body = document.getElementById("paymentBody");
    if (!body) return;
    body.innerHTML = UI.loadingState(3, "Loading tax rows");
    try {
      const rows = await API.getJSON("/api/tds?status=proposed");
      if (!document.body.contains(body)) return;
      body.innerHTML = rows.length ? UI.card({
        title: "Tax at source to confirm",
        sub: "The tax owner confirms the proposed section and amount, or changes the section with a reason.",
        body: `<form id="tdsForm"><div class="table-wrap"><table class="data-table"><thead><tr><th>Confirm</th><th>Invoice</th><th data-label="supplier">${this.supplierWord()}</th><th>Section</th><th>Base</th><th>Rate</th><th>Amount</th><th>Why</th></tr></thead><tbody>
          ${rows.map((row) => `<tr><td><input type="checkbox" data-tds="${this.esc(row.id)}" aria-label="Confirm TDS for ${this.esc(row.invoice)}"></td><td>${this.docNo(row.invoice)}<div class="cell-muted text-xs">${this.esc(row.invoice_no || "")}</div></td><td>${this.esc(row.supplier)}</td>
            <td>${this.esc(row.section)}<div class="cell-muted text-xs">${this.esc(row.section_code)}</div></td><td>${formatCurrency(row.base)}</td><td>${this.esc(row.rate)}%</td><td>${formatCurrency(row.amount)}</td><td class="cell-muted text-xs">${this.esc(row.words)}</td></tr>`).join("")}</tbody></table></div>
          ${UI.decisionBar({ label: "Confirm TDS", note: "A changed section needs a reason. The server recalculates the amount.", fields: `<label class="field">Change section (optional)<input id="tdsSection"></label><label class="field">Reason for a change<input id="tdsReason"></label>`, actions: `<button type="submit" class="btn btn-primary">Confirm selected</button>` })}
          <div id="tdsNote" class="field-error text-sm" role="status"></div></form>`,
      }) : UI.emptyState({ title: "Nothing waits for the tax owner", text: "Proposed TDS rows appear here before their invoices can enter a payment run.", icon: "ti-receipt-tax", compact: true });
      const form = document.getElementById("tdsForm");
      if (form) form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const ids = [...body.querySelectorAll("[data-tds]:checked")].map((input) => Number(input.dataset.tds));
        const note = document.getElementById("tdsNote");
        if (!ids.length) { note.textContent = "Select at least one tax row."; return; }
        const section = document.getElementById("tdsSection").value.trim();
        const reason = document.getElementById("tdsReason").value.trim();
        if (section && !reason) { note.textContent = "Give a reason for changing the section."; return; }
        const res = await API.postJSON("/api/tds/confirm", { ids, section_code: section || undefined, reason: reason || undefined });
        if (res.ok) { UI.toast(`${plural(ids.length, "tax row")} confirmed.`, "success"); this.tds(container); return; }
        note.textContent = res.data.detail || "The rows were not confirmed.";
      });
      UI.enhanceTables(body);
    } catch { if (document.body.contains(body)) body.innerHTML = UI.errorState({ title: "Tax rows could not load", text: "Reload the page; if it still fails, tell your administrator." }); }
  },

  async advances(container) {
    const body = document.getElementById("paymentBody");
    if (!body) return;
    body.innerHTML = UI.loadingState(3, "Loading advances");
    try {
      const rows = await API.getJSON("/api/advances");
      if (!document.body.contains(body)) return;
      body.innerHTML = rows.length ? UI.card({
        title: "Advances",
        sub: "An advance is paid only after approval. An unused paid advance can be recovered through a debit note.",
        body: `<div class="table-wrap"><table class="data-table"><thead><tr><th>Order</th><th data-label="supplier">${this.supplierWord()}</th><th>Percent</th><th>Gross</th><th>Taxable</th><th>Unused</th><th>Status</th><th>Approver</th><th>Action</th></tr></thead><tbody>
          ${rows.map((row) => `<tr><td><a href="#/purchase-orders/${encodeURIComponent(row.po_no)}">${this.docNo(row.po_no)}</a></td><td>${this.esc(row.supplier)}</td><td>${this.esc(row.pct)}%</td>
            <td>${formatCurrency(row.gross)}</td><td>${formatCurrency(row.taxable)}</td><td>${row.unused == null ? "—" : formatCurrency(row.unused)}</td><td>${this.status(row.status)}</td><td>${this.esc(row.approver || "")}</td>
            <td>${Auth.can("advance.request") && ["paid", "in_run", "recovering"].includes(row.status) && row.unused != null ? `<button type="button" class="btn btn-sm" data-recover="${this.esc(row.id)}">Recover</button>` : ""}${Auth.can("advance.approve") && row.status === "requested" ? `<button type="button" class="btn btn-sm" data-reject-advance="${this.esc(row.id)}">Reject</button>` : ""}</td></tr>`).join("")}</tbody></table></div>
          <div id="advanceNote" class="field-error text-sm" role="status"></div>`,
      }) : UI.emptyState({ title: "No advances yet", text: "A buyer requests an advance on the purchase order.", icon: "ti-wallet", compact: true });
      body.querySelectorAll("[data-recover]").forEach((button) => button.addEventListener("click", async () => {
        const reason = window.prompt("Why is this advance recovered?");
        if (!reason || !reason.trim()) return;
        const res = await API.postJSON(`/api/advances/${button.dataset.recover}/recover`, { reason });
        if (res.ok) { UI.toast(`Debit note ${res.data.note} raised for recovery.`, "success"); this.advances(container); return; }
        document.getElementById("advanceNote").textContent = res.data.detail || "The advance was not recovered.";
      }));
      body.querySelectorAll("[data-reject-advance]").forEach((button) => button.addEventListener("click", async () => {
        const reason = window.prompt("Why is this advance rejected?");
        if (!reason || !reason.trim()) return;
        const res = await API.postJSON(`/api/advances/${button.dataset.rejectAdvance}/reject`, { reason });
        if (res.ok) this.advances(container);
        else document.getElementById("advanceNote").textContent = res.data.detail || "The advance was not rejected.";
      }));
      UI.enhanceTables(body);
    } catch { if (document.body.contains(body)) body.innerHTML = UI.errorState({ title: "Advances could not load", text: "Reload the page; if it still fails, tell your administrator." }); }
  },

  async bankLines(container) {
    const body = document.getElementById("paymentBody");
    if (!body) return;
    body.innerHTML = UI.loadingState(3, "Loading open bank lines");
    try {
      const rows = await API.getJSON("/api/reconciliation/bank-lines");
      if (!document.body.contains(body)) return;
      body.innerHTML = rows.length ? UI.card({
        title: "Bank lines to reconcile",
        sub: "A debit line can settle a payment. A credit line may be a returned payment; it is never applied automatically. The person who approved a run cannot confirm its settlement.",
        body: `<div class="table-wrap"><table class="data-table"><thead><tr><th>Date</th><th>Direction</th><th>Narration</th><th>Amount</th><th>Why open</th><th>Payment</th><th>Reason</th><th>Action</th></tr></thead><tbody>
          ${rows.map((row) => `<tr data-bank-row="${this.esc(row.id)}"><td>${row.value_date ? formatDate(row.value_date) : "—"}</td><td>${this.esc(row.direction === "credit" ? "Credit" : "Debit")}</td>
            <td>${this.esc(row.narration || "")}${row.utr ? `<div class="cell-muted text-xs">${this.esc(row.utr)}</div>` : ""}</td><td>${formatCurrency(row.amount)}</td><td class="cell-muted text-xs">${this.esc(row.why || "")}</td>
            <td>${row.suggestions.length ? `<select data-payment="${this.esc(row.id)}" aria-label="Payment for bank line ${this.esc(row.id)}">${row.suggestions.map((payment) => `<option value="${this.esc(payment)}">${this.docNo(payment)}</option>`).join("")}</select>` : `<span class="cell-muted text-xs">No payment of this amount is waiting</span>`}</td>
            <td><input data-reason="${this.esc(row.id)}" aria-label="Reason for bank line ${this.esc(row.id)}" placeholder="Reason for return or not ours"></td>
            <td>${row.direction === "debit" && row.suggestions.length && this.canPropose() ? `<button type="button" class="btn btn-primary btn-sm" data-confirm="${this.esc(row.id)}">Confirm settlement</button>` : ""}${row.direction === "credit" && row.suggestions.length && this.canRecord() ? `<button type="button" class="btn btn-sm" data-return="${this.esc(row.id)}">Record bank return</button>` : ""}${this.canPropose() ? `<button type="button" class="btn btn-sm" data-notours="${this.esc(row.id)}">Not ours</button>` : ""}<div class="field-error text-xs" data-note="${this.esc(row.id)}" role="status"></div></td></tr>`).join("")}
        </tbody></table></div>`,
      }) : UI.emptyState({ title: "Every imported bank line is matched", text: "Import a bank statement on a payment run to bring in new lines.", icon: "ti-file-check", compact: true });
      const fail = (button, message) => {
        const key = button.dataset.confirm || button.dataset.return || button.dataset.notours;
        const note = body.querySelector(`[data-note="${CSS.escape(key)}"]`);
        if (note) note.textContent = message;
      };
      body.querySelectorAll("[data-confirm]").forEach((button) => button.addEventListener("click", async () => {
        const payment = body.querySelector(`select[data-payment="${CSS.escape(button.dataset.confirm)}"]`).value;
        const res = await API.postJSON(`/api/reconciliation/bank-lines/${button.dataset.confirm}/confirm`, { payment });
        if (res.ok) { UI.toast(`Bank line confirmed against ${payment}.`, "success"); this.bankLines(container); return; }
        fail(button, res.data.detail || "The bank line was not confirmed.");
      }));
      body.querySelectorAll("[data-return]").forEach((button) => button.addEventListener("click", async () => {
        const id = button.dataset.return;
        const payment = body.querySelector(`select[data-payment="${CSS.escape(id)}"]`).value;
        const reason = body.querySelector(`[data-reason="${CSS.escape(id)}"]`).value.trim();
        if (!reason) { fail(button, "Give the bank's reason for the return."); return; }
        const row = rows.find((entry) => String(entry.id) === id);
        const form = new FormData();
        form.append("reason", reason);
        form.append("value_date", (row || {}).value_date || new Date().toISOString().slice(0, 10));
        form.append("bank_line_id", id);
        const res = await API.postForm(`/api/payments/${encodeURIComponent(payment)}/failed`, form);
        if (res.ok) { UI.toast(`${payment} recorded as returned by the bank.`, "success"); this.bankLines(container); return; }
        fail(button, res.data.detail || "The return was not recorded.");
      }));
      body.querySelectorAll("[data-notours]").forEach((button) => button.addEventListener("click", async () => {
        const id = button.dataset.notours;
        const reason = body.querySelector(`[data-reason="${CSS.escape(id)}"]`).value.trim();
        if (!reason) { fail(button, "Give a reason for marking this line as not ours."); return; }
        const res = await API.postJSON(`/api/reconciliation/bank-lines/${id}/not-ours`, { reason });
        if (res.ok) { UI.toast("Bank line marked as not ours.", "success"); this.bankLines(container); return; }
        fail(button, res.data.detail || "The bank line was not updated.");
      }));
      UI.enhanceTables(body);
    } catch { if (document.body.contains(body)) body.innerHTML = UI.errorState({ title: "Bank lines could not load", text: "Reload the page; if it still fails, tell your administrator." }); }
  },
  runStages(run) {
    const status = String(run.status || "");
    const stopped = ["cancelled", "rejected"].includes(status);
    const hasFile = Boolean(run.has_file);
    const payments = run.payments || [];
    const settled = payments.length > 0 && payments.every((payment) => payment.status === "settled");
    const waitingBank = payments.some((payment) => ["in_file", "recorded"].includes(payment.status));
    const returned = payments.some((payment) => ["failed", "reversed"].includes(payment.status));
    const stages = [
      { name: "Approval", state: stopped ? "blocked" : status === "proposed" ? "current" : "done", meta: status === "proposed" ? "Waiting for the rule's approver" : status === "cancelled" ? "" : "Approved" },
      { name: "Bank file", state: stopped ? "todo" : hasFile ? "done" : status === "approved" ? "current" : "waiting", meta: hasFile ? "File made" : "" },
      { name: "Bank settlement", state: stopped ? "todo" : settled || status === "paid" ? "done" : returned ? "blocked" : waitingBank ? "current" : "waiting", meta: status === "paid" ? "Settled" : returned ? "A payment needs attention" : waitingBank ? "Waiting for the bank" : "" },
    ];
    const note = stopped ? `This run is ${status}.`
      : status === "proposed" ? "The current approver checks segregation of duties and gives a one-time code when the rule requires it."
      : status === "approved" ? "Finance makes the bank file after the server checks every item again."
      : hasFile && waitingBank ? "Record the bank reference, or import the bank statement to settle each payment."
      : status === "paid" ? "Every payment in this run is settled."
      : "The run is waiting for the next payment step.";
    return UI.stageStrip({ stages, note });
  },

  async renderRun(container, id) {
    container.innerHTML = `<div class="page-header"><h1>${this.docNo(id)}</h1></div>${UI.loadingState(4, "Loading payment run")}`;
    try {
      const run = await API.getJSON(`/api/payment-runs/${encodeURIComponent(id)}`);
      if (!document.body.contains(container)) return;
      const steps = (run.steps || []).map((step) => ({ ...step, status: step.approved_at ? "approved" : "pending" }));
      const canApprove = Boolean(run.can_approve);
      const canFile = Boolean(run.can_file) && this.canPropose();
      const canCancel = Boolean(run.can_cancel) && this.canPropose();
      const canShowFile = Boolean(run.has_file) && Auth.can("payment.view");
      const actions = [];
      if (canApprove) {
        if (run.needs_code) actions.push(`<button type="button" class="btn" id="sendCode">Email me a code</button>`);
        actions.push(`<button type="button" class="btn btn-primary" id="approveRun">Approve this run</button>`);
        actions.push(`<button type="button" class="btn btn-danger" id="rejectRun">Reject</button>`);
      }
      if (canFile) actions.push(`<button type="button" class="btn btn-primary" id="makeFile">Make the bank file</button>`);
      if (canShowFile) actions.push(`<button type="button" class="btn" id="showFile">Show the bank file</button><button type="button" class="btn" id="downloadFile">Download the bank file</button>`);
      if (canCancel) actions.push(`<button type="button" class="btn btn-danger" id="cancelRun">Cancel run</button>`);
      const fields = canApprove || canCancel ? `
        ${canApprove ? `<label class="field">Approval note (optional)<input id="approvalNote"></label>${run.needs_code ? `<label class="field">One-time code<input id="approvalCode" inputmode="numeric" autocomplete="one-time-code"></label>` : ""}<label class="field">Reason to reject (needed)<input id="rejectReason"></label>` : ""}
        ${canCancel ? `<label class="field">Reason to cancel (needed)<input id="cancelReason"></label>` : ""}` : "";
      const decisionBar = actions.length ? UI.decisionBar({
        label: "Payment run actions",
        note: canApprove ? "The server checks again that no approver requested, confirmed or approved an item in this run." : canFile ? "The file is made only for an approved run and only on or before its run date." : "Only the actions your role may take are shown.",
        fields,
        actions: actions.join(""),
      }) : "";
      container.innerHTML = `
        <div class="page-header">${UI.backLink("#/payments", this.pluralLabel("payment", "Payments"))}
          <h1>${this.docNo(run.id)}</h1>
          <p>${this.status(run.status)} · ${formatCurrency(run.total)} · run date ${formatDate(run.run_date)}${run.rule ? ` · ${this.esc(this.ruleText(run.rule))}` : ""}</p>
        </div>
        ${this.runStages(run)}
        ${decisionBar}
        <div id="runNote" class="field-error text-sm" role="status"></div>
        ${run.cancel_reason ? UI.callout("warning", "Run cancelled", `<p>${this.esc(run.cancel_reason)}</p>`) : ""}
        ${steps.length ? UI.card({ title: "Approval chain", sub: canApprove ? "You are the current approver." : "Each person decides in order; the server enforces segregation of duties.", body: UI.approvalSteps(steps, { pending: "Waiting", approved: "Approved", rejected: "Rejected" }) }) : ""}
        ${(run.removed || []).length ? UI.card({ title: "Left out", sub: "These items were removed by the server's checks.", body: `<ul class="list-plain">${run.removed.map((item) => `<li>${this.docNo(item.item)}: ${this.esc(item.reason)}</li>`).join("")}</ul>` }) : ""}
        <div class="card-grid" style="margin-bottom:12px;">
          ${(run.payments || []).map((payment) => this.paymentCard(payment, run)).join("")}
        </div>
        ${(run.has_file || (run.payments || []).some((payment) => ["in_file", "recorded", "settled"].includes(payment.status))) && run.can_import_statement && this.canPropose() ? UI.card({
          title: "Import the bank statement",
          sub: "CSV with a date, bank reference or narration carrying the payment number, and debit/credit amounts. Each debit settles its own payment; a credit is kept for a person.",
          body: `<form id="statementForm" class="form-grid"><label>Bank statement CSV<input id="stmtFile" type="file" accept=".csv,text/csv" required></label><div class="form-actions"><button type="submit" class="btn btn-primary">Import and reconcile</button></div><div id="stmtResult" class="text-sm" role="status" style="grid-column:1/-1;"></div></form>`,
        }) : ""}
        <div id="runFilePanel" hidden>${UI.card({ title: "Bank file", sub: "The bank instruction exactly as generated. This is not proof that the bank paid.", body: `<pre id="fileText" class="bank-file"></pre>` })}</div>
        <div id="runAudit"></div>
        ${canShowFile || run.can_import_statement ? `<p class="help"><a href="#/reconciliation">Open reconciliation</a> for received-not-invoiced, supplier statements and all open bank lines.</p>` : ""}`;
      const note = document.getElementById("runNote");
      const on = (elementId, handler) => { const element = document.getElementById(elementId); if (element) element.addEventListener("click", handler); };
      const reload = () => this.renderRun(container, id);
      on("sendCode", async () => {
        const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(id)}/code`, {});
        note.textContent = res.ok ? `The code went to ${res.data.sent_to}.` : (res.data.detail || "The code was not sent.");
      });
      on("approveRun", async () => {
        const code = (document.getElementById("approvalCode") || {}).value || null;
        if (run.needs_code && !code) { note.textContent = "Enter the one-time code from your email."; return; }
        const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(id)}/approve`, { code, note: document.getElementById("approvalNote").value });
        if (res.ok) { UI.toast(res.data.status === "approved" ? "Payment run approved." : "Approval step recorded. The next approver is now waiting.", "success"); reload(); return; }
        note.textContent = res.data.detail || "The run was not approved.";
      });
      on("rejectRun", async () => {
        const reason = document.getElementById("rejectReason").value.trim();
        if (!reason) { note.textContent = "Give a reason to reject the run."; return; }
        const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(id)}/reject`, { reason });
        if (res.ok) { UI.toast("Payment run rejected; its items are due again.", "success"); reload(); return; }
        note.textContent = res.data.detail || "The run was not rejected.";
      });
      on("cancelRun", async () => {
        const reason = document.getElementById("cancelReason").value.trim();
        if (!reason) { note.textContent = "Give a reason to cancel the run."; return; }
        const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(id)}/cancel`, { reason });
        if (res.ok) { UI.toast("Payment run cancelled.", "success"); reload(); return; }
        note.textContent = res.data.detail || "The run was not cancelled.";
      });
      on("makeFile", async () => {
        const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(id)}/file`, {});
        if (res.ok) { UI.toast("Bank file made. Recording or the bank statement settles each payment.", "success"); reload(); return; }
        note.textContent = res.data.detail || "The file was not made.";
      });
      const showFile = async (download = false) => {
        try {
          const result = await API.getJSON(`/api/payment-runs/${encodeURIComponent(id)}/file`);
          if (download) {
            const url = URL.createObjectURL(new Blob([result.file], { type: "text/csv;charset=utf-8" }));
            const anchor = document.createElement("a");
            anchor.href = url;
            anchor.download = `${id}-bank-file.csv`;
            document.body.appendChild(anchor);
            anchor.click();
            anchor.remove();
            setTimeout(() => URL.revokeObjectURL(url), 0);
            return;
          }
          document.getElementById("fileText").textContent = result.file;
          document.getElementById("runFilePanel").hidden = false;
          document.getElementById("runFilePanel").scrollIntoView({ behavior: "smooth", block: "start" });
        } catch { note.textContent = "The bank file could not be loaded."; }
      };
      on("showFile", () => showFile(false));
      on("downloadFile", () => showFile(true));
      const statementForm = document.getElementById("statementForm");
      if (statementForm) statementForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        const file = document.getElementById("stmtFile").files[0];
        const out = document.getElementById("stmtResult");
        if (!file) { out.textContent = "Choose the statement file first."; return; }
        out.textContent = "Importing…";
        const res = await API.postJSON("/api/payment-runs/statement", { csv: await file.text() });
        if (!res.ok) { out.textContent = res.data.detail || "The statement was not read."; return; }
        const data = res.data;
        out.innerHTML = `<div>${plural((data.settled || []).length, "payment")} settled${(data.runs_paid || []).length ? `, ${plural((data.runs_paid || []).length, "run")} paid` : ""}.</div>
          ${(data.already_paid || []).length ? `<div>${plural((data.already_paid || []).length, "line")} had already settled.</div>` : ""}
          ${(data.for_a_person || []).length ? `<div class="field-error">${plural((data.for_a_person || []).length, "line")} needs a person in Reconciliation → Bank lines.</div>` : ""}
          ${(data.returns || []).length ? `<div class="field-error">${plural((data.returns || []).length, "credit line")} may be a bank return; none was applied automatically.</div>` : ""}`;
        if ((data.settled || []).length) {
          UI.toast(`${plural((data.settled || []).length, "payment")} settled by the bank${(data.for_a_person || []).length ? `; ${plural((data.for_a_person || []).length, "line")} still needs a person` : ""}.`, "success");
          reload();
        }
      });
      this.wirePaymentActions(container, run, note, reload);
      this.loadRunAudit(container, id);
      UI.enhanceTables(container);
    } catch {
      if (document.body.contains(container)) container.innerHTML = UI.errorState({ title: "This payment run could not load", text: "It may not exist, or your role may not open it.", action: `<a class="btn" href="#/payments">Back to payments</a>` });
    }
  },

  paymentCard(payment, run) {
    const canRecord = Boolean(run.can_record) && this.canRecord();
    const action = canRecord && ["in_file", "recorded", "settled"].includes(payment.status)
      ? `<details class="payment-actions"><summary>Record or correct this payment</summary>
          ${payment.status === "in_file" ? `<form data-payment-form="record" data-payment="${this.esc(payment.id)}" class="form-grid"><label>Bank reference (UTR)<input class="pay-utr" autocomplete="off"></label><label>Value date<input class="pay-date" type="date" required value="${this.esc(payment.value_date || run.run_date)}"></label><label>Proof of payment (PDF or image, if no reference)<input class="pay-proof" type="file" accept=".pdf,image/*"></label><div class="form-actions" style="grid-column:1/-1;"><button type="submit" class="btn btn-primary btn-sm">Record payment</button></div><p class="help" style="grid-column:1/-1;">Recording is not settlement. The bank statement or a confirmed bank line settles it.</p></form>` : ""}
          ${["in_file", "recorded"].includes(payment.status) ? `<form data-payment-form="failed" data-payment="${this.esc(payment.id)}" class="form-grid"><label>What did the bank say?<textarea class="pay-reason" rows="2" required></textarea></label><label>Value date<input class="pay-date" type="date" required value="${this.esc(payment.value_date || run.run_date)}"></label><label>Proof of return (PDF or image)<input class="pay-proof" type="file" accept=".pdf,image/*"></label><label>Bank statement line ID (optional)<input class="pay-line" type="number" min="1"></label><div class="form-actions" style="grid-column:1/-1;"><button type="submit" class="btn btn-danger btn-sm">Record bank return</button></div></form>` : ""}
          ${payment.status === "settled" ? `<form data-payment-form="reverse" data-payment="${this.esc(payment.id)}" class="form-grid"><label>Why is the settlement reversed?<textarea class="pay-reason" rows="2" required></textarea></label><label>Proof of reversal (PDF or image)<input class="pay-proof" type="file" accept=".pdf,image/*"></label><label>Bank statement line ID (optional)<input class="pay-line" type="number" min="1"></label><div class="form-actions" style="grid-column:1/-1;"><button type="submit" class="btn btn-danger btn-sm">Reverse settlement</button></div></form>` : ""}
        </details>`
      : "";
    return UI.card({
      title: this.esc(payment.supplier),
      sub: `${this.docNo(payment.id)} · ${this.esc((payment.mode || "").toUpperCase())} · ${this.status(payment.status)}${payment.kind === "advance" ? ` · advance on ${this.docNo(payment.po_no)}` : ""}`,
      body: `<div class="table-wrap"><table class="data-table"><thead><tr><th>Invoice</th><th>Supplier's number</th><th>Allocated</th><th>Discount</th></tr></thead><tbody>
          ${(payment.invoices || []).map((invoice) => `<tr><td><a href="#/invoices/${encodeURIComponent(invoice.id)}">${this.docNo(invoice.id)}</a>${invoice.type !== "invoice" ? ` ${UI.pill(String(invoice.type).replace(/_/g, " "), "info", { dot: false })}` : ""}</td><td>${this.esc(invoice.number)}</td><td>${formatCurrency(invoice.amount)}</td><td>${invoice.discount ? formatCurrency(invoice.discount) : "—"}</td></tr>`).join("")}
        </tbody></table></div>
        ${UI.facts([["Payment amount", formatCurrency(payment.amount)], ["TDS", payment.tds ? formatCurrency(payment.tds) : ""], ["MSME interest", payment.interest ? formatCurrency(payment.interest) : ""], ["Bank reference", payment.utr ? this.docNo(payment.utr) : ""], ["Value date", payment.value_date ? formatDate(payment.value_date) : ""], ["Settled", payment.settled_at ? formatDate(payment.settled_at) : ""], ["Evidence", payment.evidence ? `<a href="/api/files/${payment.evidence}" target="_blank" rel="noopener">Open proof</a>` : ""]])}
        ${payment.fail_reason ? UI.callout("warning", "Bank return or reversal", `<p>${this.esc(payment.fail_reason)}</p>`) : ""}
        ${action}`,
    });
  },

  wirePaymentActions(container, run, note, reload) {
    container.querySelectorAll("form[data-payment-form]").forEach((form) => form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const payment = form.dataset.payment;
      const verb = form.dataset.paymentForm;
      const body = new FormData();
      const reason = form.querySelector(".pay-reason");
      const utr = form.querySelector(".pay-utr");
      const date = form.querySelector(".pay-date");
      const line = form.querySelector(".pay-line");
      const proof = form.querySelector(".pay-proof");
      if (reason) body.append("reason", reason.value);
      if (utr && utr.value.trim()) body.append("utr", utr.value.trim());
      if (date) body.append("value_date", date.value);
      if (line && line.value) body.append("bank_line_id", line.value);
      if (proof && proof.files[0]) body.append("proof", proof.files[0]);
      if (verb === "record" && !(utr && utr.value.trim()) && !(proof && proof.files[0])) { note.textContent = "Give the bank reference or a proof of payment."; return; }
      if ((verb === "failed" || verb === "reverse") && !(proof && proof.files[0]) && !(line && line.value)) { note.textContent = "Attach the bank's proof or give its statement line ID."; return; }
      const button = form.querySelector('button[type="submit"]');
      button.disabled = true;
      const res = await API.postForm(`/api/payments/${encodeURIComponent(payment)}/${verb}`, body);
      button.disabled = false;
      if (res.ok) { UI.toast(verb === "record" ? "Payment recorded; it still waits for the bank." : verb === "failed" ? "Bank return recorded; the invoices are due again." : "Settlement reversed.", "success"); reload(); return; }
      note.textContent = res.data.detail || "The payment was not updated.";
    }));
  },
  async loadRunAudit(container, id) {
    const box = document.getElementById("runAudit");
    if (!box || !Auth.can("audit.view")) return;
    try {
      const rows = await API.getJSON(`/api/admin/audit?entity=payment_run&entity_id=${encodeURIComponent(id)}&limit=100`);
      if (!document.body.contains(box)) return;
      const words = (action) => String(action || "").replace(/^payment_run\./, "").replace(/[._]/g, " ").replace(/^./, (letter) => letter.toUpperCase());
      box.innerHTML = `<aside class="trace-aside" aria-label="Payment run audit"><div class="trace-aside-head"><h2>Audit history</h2></div>
        ${rows.length ? `<ol class="trace-list">${rows.map((row) => `<li class="trace-entry is-done"><span class="trace-dot" aria-hidden="true"></span><div class="trace-body">
          <div class="trace-who">${this.esc(words(row.action))}</div><div class="trace-role">${formatDate(row.at)} · ${this.esc(row.actor_id || row.actor_type)}</div>
          ${row.reason ? `<div class="trace-what">${this.esc(row.reason)}</div>` : ""}${row.rule_version ? `<div class="trace-role">Rule ${this.esc(row.rule_version)}</div>` : ""}
          ${row.before || row.after ? `<details><summary class="text-xs">Changed values</summary><pre class="trace-diff">${this.esc(JSON.stringify({ before: row.before, after: row.after }, null, 2))}</pre></details>` : ""}
        </div></li>`).join("")}</ol>` : `<div class="state is-compact"><p class="state-text">No audit entries yet.</p></div>`}</aside>`;
    } catch { /* audit is an additional administrator-only view */ }
  },
};
