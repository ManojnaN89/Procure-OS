/**
 * Payments: plan a payment run, and work one run from approval to the bank's settlement.
 *
 * The planner shows what a run on a date would do in three bands, all of them the server's own answer
 * (`GET /api/payment-runs/due`; nothing is added up or classified on this screen):
 *   Selected              the invoices and approved advances the run would pay, small suppliers first;
 *   Not selected and why  what this plan's own choice leaves out (approved advances when the tick box is off);
 *   On hold               approved items the server holds back, with its reason for each.
 *
 * The run page follows each payment from approval (a one-time code when the rule asks for one) through the bank file
 * and the bank's reference to settlement; the statement is imported on the run, and the open bank-line queue is worked
 * once, on the Bank lines tab (Reconciliation links to the same lines).
 *
 * A13a kit: UI.card/pill/why/decisionBar/callout/state and FlowStrip; every permission and `can_*` comes from the API.
 */
const PaymentsView = {
  esc(value) { return escapeHtml(value); },

  STATUS: {
    proposed: "Waiting for approval", approved: "Approved", file_generated: "Bank file made", paid: "Paid",
    cancelled: "Cancelled", planned: "Planned", ready_for_file: "Awaiting bank file",
    in_file: "In the bank file", recorded: "Recorded, waiting for the bank",
    settled: "Settled by the bank", failed: "Returned by the bank", reversed: "Reversed",
    requested: "Requested", in_run: "In a payment run", recovering: "Recovering", recovered: "Recovered",
    used: "Used", rejected: "Rejected",
  },
  TONE: {
    proposed: "waiting", approved: "done", file_generated: "info", paid: "done", cancelled: "draft",
    planned: "waiting", ready_for_file: "waiting", in_file: "info", recorded: "waiting", settled: "done", failed: "blocked", reversed: "draft",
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

  async render(container, { id, workSection, on, window, filter } = {}) {
    if (!this.canRead() && !(workSection === "tds" && Auth.can("tds.confirm"))) {
      container.innerHTML = UI.errorState({ title: "Payments are not available to your role", text: "Ask an administrator for payment access if you need to plan or approve a run." });
      return;
    }
    if (id) return this.renderRun(container, id);
    return this.renderList(container, workSection, { on, window, filter });
  },

  // ------------------------------------------------------------------ the list page

  async renderList(container, workSection, params) {
    // The card is the same for every role; only the form inside it is for a person who may propose a run.
    const mayPropose = this.canPropose();
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div><h1>${this.pluralLabel("payment", "Payments")}</h1></div>
      </div>
      ${!workSection || workSection === "due" ? UI.card({
        title: "Plan a Payment Run",
        body: mayPropose ? `<form id="runPlanForm" class="form-grid">
          ${FinanceDisplay.dateField({ label: "Run date", id: "runDate", name: "on", value: params.on || businessToday() })}
          ${UI.filterSelect({ label: "Window", name: "preset", value: "", options: [["", "Custom"], ["week", "This week"]] })}
          <label>Days ahead<input id="runWindow" name="window" type="number" min="0" value="${this.esc(params.window ?? 7)}" required></label>
          <label class="check-field" style="display:flex;flex-direction:row;gap:8px;align-items:center;align-self:end;padding-bottom:9px;"><input id="runAdvances" name="advances" type="checkbox" checked> Include approved advances</label>
          <div class="form-actions"><button type="submit" class="btn btn-primary" id="planRun" disabled>Create run</button></div>
          <div id="planNote" class="field-error text-sm" role="status" style="grid-column:1/-1;"></div>
        </form>
        <div id="duePreview"></div>` : UI.callout("info", "Read only", "<p>Only Finance or the purchase manager can make a payment run.</p>"),
      }) : ""}
      ${workSection ? "" : `<div class="tabs" id="paymentTabs" role="tablist" aria-label="Payment views">
        <button type="button" class="tab active" role="tab" aria-selected="true" data-tab="runs">Runs</button>
        <button type="button" class="tab" role="tab" aria-selected="false" data-tab="tds">TDS to confirm</button>
        <button type="button" class="tab" role="tab" aria-selected="false" data-tab="advances">Advances</button>
        <button type="button" class="tab" role="tab" aria-selected="false" data-tab="bank">Bank lines</button>
      </div>`}
      ${workSection === "due" ? "" : `<div id="paymentBody">${UI.loadingState(4, "Loading payment runs")}</div>`}`;
    const planForm = document.getElementById("runPlanForm");
    if (planForm) {
      const panel = document.getElementById("duePreview");
      const preset = planForm.elements.preset;
      const date = planForm.elements.on;
      const days = planForm.elements.window;
      preset.addEventListener("change", () => {
        if (preset.value !== "week") return;
        const today = businessToday();
        date.value = UI.filterDateText(today);
        const day = new Date(today + "T00:00:00Z").getUTCDay();
        days.value = (7 - day) % 7;
      });
      planForm.addEventListener("input", (event) => {
        if (event.target === date || event.target === days) preset.value = "";
      });
      UI.bindFilters(planForm, {
        panel,
        read: () => {
          const selection = this.planSelection(planForm);
          UI.fieldError(date, selection.run_date ? "" : "Use a date like 1 Dec 2026.");
          if (selection.run_date) date.value = UI.filterDateText(selection.run_date);
          return selection.run_date && planForm.checkValidity() ? selection : null;
        },
        onChange: (values, { isCurrent }) => {
          Router.rememberFilters({ on: values.run_date, window: values.window_days });
          return this.preview(isCurrent);
        },
      });
      planForm.addEventListener("input", () => {
        this.stepSend(this.dueBasis === JSON.stringify(this.planSelection(planForm)));
      });
    }
    if (planForm) planForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const note = document.getElementById("planNote");
      const button = document.getElementById("planRun");
      const selection = this.planSelection(planForm);
      if (button.disabled || this.dueBasis !== JSON.stringify(selection)) return;
      button.disabled = true;
      button.dataset.writing = "true";
      button.textContent = "Planning…";
      try {
        const res = await API.postJSON("/api/payment-runs", selection);
        if (res.ok) { UI.toast("Payment run planned. It now waits for the rule's approver.", "success"); window.location.hash = `#/payments/${encodeURIComponent(res.data.run)}`; return; }
        note.textContent = res.data.detail || "The run was not planned.";
      } catch { note.textContent = "The run could not be planned. Check your connection and try again."; }
      finally {
        delete button.dataset.writing;
        button.textContent = "Create run";
        if (button.isConnected) this.stepSend(this.dueBasis === JSON.stringify(this.planSelection(planForm)));
      }
    });
    const draw = { runs: () => this.listRuns(params.filter), tds: () => this.tds(container), advances: () => this.advances(container), bank: () => this.bankLines(container) };
    document.querySelectorAll("#paymentTabs .tab").forEach((button) => button.addEventListener("click", () => {
      document.querySelectorAll("#paymentTabs .tab").forEach((tab) => {
        const active = tab === button;
        tab.classList.toggle("active", active);
        tab.setAttribute("aria-selected", String(active));
      });
      draw[button.dataset.tab]();
    }));
    if (planForm) await this.preview();
    if (workSection !== "due") await draw[workSection || "runs"]();
  },

  // ------------------------------------------------------------------ the plan preview: three bands

  /** Counts in words for a band's sub-line (a count with its noun; the mix of invoices and advances said apart). */
  previewCounts(rows) {
    const invoices = rows.filter((row) => row.kind !== "advance").length;
    const advances = rows.length - invoices;
    const parts = [];
    if (invoices) parts.push(plural(invoices, "invoice"));
    if (advances) parts.push(plural(advances, "advance"));
    return parts.join(" · ");
  },

  selectedBand(rows) {
    const columns = [
      { key: "supplier", label: this.supplierWord() }, { key: "reference", label: "Reference" },
      { key: "date", label: "Pay by" }, { key: "msme", label: "MSME" },
      { key: "net", label: "To pay", numeric: true }, { key: "actions", label: "Details", sort: false },
    ];
    return UI.card({
      title: "Due for payment", sub: this.previewCounts(rows),
      body: UI.dataTable({
        label: "Due for payment", columns, minWidth: 640, empty: "Nothing due in this window",
        rows: rows.map((row) => ({
          key: row.invoice || row.po_no, values: { date: row.pay_by, net: row.net },
          cells: {
            supplier: UI.tableText(row.supplier || "Supplier"),
            reference: row.kind === "advance"
              ? `<a class="doc-no" href="#/purchase-orders/${encodeURIComponent(row.po_no)}">${this.esc(row.po_no)}</a> <span class="cell-muted">Advance</span>`
              : `<a class="doc-no" href="#/invoices/${encodeURIComponent(row.invoice)}">${this.esc(row.invoice)}</a>`,
            date: UI.date(row.pay_by), net: UI.wholeMoney(row.net),
            msme: row.msme ? (row.msme_deadline ? `Yes · ${UI.date(row.msme_deadline)}` : "Yes") : "No",
            actions: UI.whyDrawer(UI.facts([
              ["Total", UI.money(row.total, true)],
              ["TDS", UI.money(row.tds, true) + (row.tds_status === "proposed" ? " · To confirm" : "")],
              ["Credit", UI.money(row.credit, true)], ["Advance", UI.money(row.advance, true)],
              ["Discount", UI.money(row.discount, true)], ["Interest", UI.money(row.interest, true)], ["To pay", UI.money(row.net, true)],
            ])),
          },
        })),
      }),
    });
  },

  /** Approved advances this plan's own choice leaves out — the only rows the screen itself can hold back. */
  notSelectedBand(rows) {
    return UI.card({
      title: "Excluded advances",
      body: rows.length
        ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>For</th><th data-label="supplier">${this.supplierWord()}</th><th>Pay by</th><th>Total</th><th>TDS</th><th>To pay</th></tr></thead><tbody>
            ${rows.map((row) => `<tr><td>Advance on <a href="#/purchase-orders/${encodeURIComponent(row.po_no)}">${this.docNo(row.po_no)}</a></td>
              <td>${this.esc(row.supplier)}</td><td>${row.pay_by ? UI.date(row.pay_by) : "—"}</td>
              <td>${UI.wholeMoney(row.total)}</td><td>${row.tds ? UI.wholeMoney(row.tds) : "—"}</td><td>${UI.wholeMoney(row.net)}</td></tr>`).join("")}
          </tbody></table></div>`
        : UI.emptyState({ title: "Nothing is left out by choice", text: "Approved advances are in Selected. Untick “Include approved advances” above and preview again to see them here first.", icon: "ti-square-check", compact: true }),
    });
  },

  /** Approved items the server holds back, with its reason for each (a block, tax to confirm, an unverified account). */
  heldBand(rows) {
    return UI.card({
      title: "On Hold",
      body: rows.length
        ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Invoice</th><th data-label="supplier">${this.supplierWord()}</th><th>Pay by</th><th>Amount</th><th>Why it is held</th></tr></thead><tbody>
            ${rows.map((row) => `<tr><td><a href="#/invoices/${encodeURIComponent(row.item)}">${this.docNo(row.item)}</a></td>
              <td>${this.esc(row.supplier || row.supplier_name || "Supplier")}</td><td>${row.due_date ? UI.date(row.due_date) : "—"}</td>
              <td>${UI.wholeMoney(row.amount)}</td><td class="cell-muted">${this.esc(row.reason || "")}</td></tr>`).join("")}
          </tbody></table></div>`
        : UI.emptyState({ title: "Nothing is on hold", text: "An approved invoice the run cannot pay yet (a payment block, tax to confirm, an unverified bank account) appears here with the reason.", icon: "ti-alert-triangle", compact: true }),
    });
  },

  /** Step 2 (send) is open only after step 1 (the preview) has shown what is due for the details in the form. */
  stepSend(ready) {
    const send = document.getElementById("planRun");
    if (send) send.disabled = !ready || send.dataset.writing === "true";
  },

  /** A write: the button is off while it runs, and a failure is said in words (the server's own sentence is set by the caller). */
  async guarded(button, note, work) {
    if (button.disabled) return;
    button.disabled = true;
    try { await work(); }
    catch { if (note) note.textContent = "That did not go through. Check your connection and try again."; }
    finally { if (document.body.contains(button)) button.disabled = false; }
  },

  planSelection(form) {
    return {
      run_date: UI.filterDate(form.elements.on.value),
      window_days: form.elements.window.value,
      include_advances: form.elements.advances.checked,
    };
  },

  async preview(isCurrent = () => true) {
    const box = document.getElementById("duePreview");
    if (!box) return;
    const form = document.getElementById("runPlanForm");
    const read = () => this.planSelection(form);
    const selection = read();
    const basis = JSON.stringify(selection);
    if (!selection.run_date || selection.window_days === "" || !form.checkValidity()) return;
    const request = this.dueRequest = {};
    this.dueBasis = null;
    const current = () => box.isConnected && this.dueRequest === request && isCurrent() && basis === JSON.stringify(read());
    if (!box.firstElementChild) box.innerHTML = UI.loadingState(4, "Loading what is due");
    this.stepSend(false);
    try {
      const query = new URLSearchParams({ on: selection.run_date, window: selection.window_days });
      const data = await API.getJSON(`/api/payment-runs/due?${query}`);
      if (!current()) return;
      const includeAdvances = selection.include_advances;
      const due = data.due || [];
      const selected = due.filter((row) => includeAdvances || row.kind !== "advance");
      const leftOut = includeAdvances ? [] : due.filter((row) => row.kind === "advance");
      box.innerHTML = `${this.selectedBand(selected)}${leftOut.length ? this.notSelectedBand(leftOut) : ""}${(data.held || []).length ? this.heldBand(data.held) : ""}`;
      UI.bindTable(box.querySelector(".suite-table-scroll"));
      UI.bindWhy(box);
      UI.enhanceTables(box);
      this.dueBasis = basis;
      this.stepSend(true);
    } catch (error) {
      if (!current()) return;
      box.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "what is due", error })
        : UI.errorState({ title: "What is due could not load", text: "Reload the page; if it still fails, tell your administrator." });
    }
  },

  // ------------------------------------------------------------------ tab: runs

  runNext(status) {
    return ({ proposed: "Approve run", approved: "Make bank file", file_generated: "Reconcile payments" })[status] || "—";
  },

  async listRuns(filter = "") {
    const body = document.getElementById("paymentBody");
    if (!body) return;
    const initial = filter === "finished" ? filter : "";
    body.innerHTML = `<form class="suite-filterbar" data-run-filters>
      ${UI.filterSelect({ label: "View", name: "status", options: [["", "All runs"], ["finished", "Finished"]], value: initial })}
      <label class="field">Search<input type="search" name="search" id="listSearch" placeholder="Run number"></label>
      </form><div id="tableWrap">${UI.loadingState(4, "Loading payment runs")}</div><div data-run-preview></div>`;
    const wrap = body.querySelector("#tableWrap");
    try {
      const [rows, mine] = await Promise.all([
        API.getJSON("/api/payment-runs"),
        API.getJSON("/api/payment-runs?mine=true").catch(() => []),
      ]);
      if (!wrap.isConnected) return;
      const owners = new Map(mine.map((row) => [row.id, row.owner]));
      const render = ({ status, search }) => {
        const shown = rows.filter((row) => status !== "finished" || ["paid", "cancelled", "file_generated"].includes(row.status));
        wrap.innerHTML = UI.dataTable({
          label: "Payment runs", open: true, empty: "No payment runs", minWidth: 665,
          columns: [{ key: "run", label: "Run", width: 177 }, { key: "date", label: "Date", width: 106 },
            { key: "payments", label: "Payments", numeric: true }, { key: "total", label: "Amount", numeric: true },
            { key: "status", label: "Status" }, { key: "owner", label: "Owner" }, { key: "next", label: "Next step" },
            { key: "actions", label: "Actions", sort: false }],
          rows: shown.map((row) => ({
            key: row.id, values: { date: row.run_date, total: row.total },
            cells: { run: UI.recordButton(row.id), date: UI.date(row.run_date), payments: this.esc(row.payments ?? "—"),
              total: UI.wholeMoney(row.total), status: this.status(row.status), owner: UI.tableText(owners.get(row.id) || row.owner || "—"),
              next: this.esc(this.runNext(row.status)),
              actions: this.canPropose() && row.status === "approved"
                ? `<button type="button" class="btn btn-sm" data-file-run="${this.esc(row.id)}">Make bank file</button>` : "" },
          })),
        });
        const open = (row, opener) => {
          const host = body.querySelector("[data-run-preview]");
          host.innerHTML = UI.sidePanel({
            id: "payment-run-preview", title: "Payment run", number: row.id, status: this.status(row.status), modal: true,
            href: `#/payments/${encodeURIComponent(row.id)}`,
            facets: [["Amount", UI.money(row.total, true)], ["Run date", UI.date(row.run_date)]],
            body: UI.facts([["Owner", this.esc(owners.get(row.id) || row.owner || "—")], ["Next step", this.esc(this.runNext(row.status))],
              ["Reason", this.esc(row.cancel_reason || "")]]),
          });
          UI.bindPanel(host.querySelector("dialog"), { opener });
        };
        UI.bindTable(wrap, { onOpen: (id, opener) => open(shown.find((r) => r.id === id), opener) }).search(search);
        wrap.querySelectorAll("[data-file-run]").forEach((button) => {
          button.onclick = () => UI.confirmInline(button, {
            question: `Make bank file for ${button.dataset.fileRun}?`, yesLabel: "Make bank file",
            onYes: async () => {
              const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(button.dataset.fileRun)}/file`, {});
              if (!res.ok) throw new Error(res.data.detail || "The file was not made.");
              UI.toast("Bank file made", "success");
              await this.listRuns(status);
            },
          });
        });
      };
      const form = body.querySelector("[data-run-filters]");
      render(Object.fromEntries(new FormData(form)));
      UI.bindFilters(form, { onChange: (values) => {
        Router.rememberFilters({ filter: values.status || null, search: values.search || null });
        render(values);
      } });
    } catch {
      if (wrap.isConnected) wrap.innerHTML = UI.errorState({ title: "Payment runs could not load" });
    }
  },

  async bankVerification(container, { id } = {}) {
    if (!Auth.can("supplier.verify_bank")) {
      container.innerHTML = UI.noAccess({ what: "bank verification" });
      return;
    }
    container.innerHTML = `<div class="page-header"><h1>Bank Verification</h1></div>
      <label class="field">Search suppliers<input type="search" id="listSearch"></label>
      <div data-bank-queue>${UI.loadingState(4, "Loading bank changes")}</div><div data-bank-record></div>`;
    const host = container.querySelector("[data-bank-queue]");
    try {
      const suppliers = await API.getJSON("/api/vendors");
      const rows = [];
      let unavailable = 0;
      for (let offset = 0; offset < suppliers.length && host.isConnected; offset += 8) {
        const batch = await Promise.allSettled(suppliers.slice(offset, offset + 8).map(async (supplier) => {
          const code = encodeURIComponent(supplier.id);
          const [changes, profile] = await Promise.allSettled([
            API.getJSON(`/api/suppliers/${code}/bank-candidates`),
            API.getJSON(`/api/vendors/${code}/profile`),
          ]);
          if (changes.status === "rejected" || profile.status === "rejected") unavailable += 1;
          const pending = (changes.value?.candidates || []).filter((candidate) => candidate.status === "pending")
            .map((candidate) => ({ ...candidate, supplier }));
          const bank = profile.value?.bank;
          if (bank && !bank.verified) pending.push({ supplier, account_mask: bank.account });
          return pending;
        }));
        batch.forEach((result) => {
          if (result.status === "fulfilled") rows.push(...result.value);
          else unavailable += 1;
        });
      }
      if (!host.isConnected) return;
      const keyOf = ({ supplier, candidate_id }) => `${supplier.id}:${candidate_id || "account"}`;
      host.innerHTML = (unavailable ? '<div class="suite-list-foot" role="status">Some suppliers are unavailable</div>' : "") + UI.dataTable({
        label: "Pending bank changes", open: true, minWidth: 570, empty: "No pending bank changes",
        columns: [{ key: "supplier", label: this.supplierWord() }, { key: "account", label: "Account" },
          { key: "date", label: "Submitted" }, { key: "status", label: "Status" }],
        rows: rows.map((row) => ({
          key: keyOf(row), values: { date: row.submitted_at },
          cells: { supplier: UI.recordButton(row.supplier.name, row.supplier.id), account: this.esc(row.account_mask || "—"),
            date: UI.date(row.submitted_at), status: UI.statusChip("Pending verification", "waiting") },
        })),
      });
      const open = (key, opener) => {
        const row = rows.find((entry) => keyOf(entry) === key);
        UI.openPreview(container.querySelector("[data-bank-record]"), {
          id: "bank-verification-preview", title: row.supplier.name, number: row.supplier.id,
          status: UI.statusChip("Pending verification", "waiting"),
          href: `#/payments/bank-verification/${encodeURIComponent(row.supplier.id)}`,
          facets: [["Account", this.esc(row.account_mask || "—")], ["Submitted", UI.date(row.submitted_at)]],
          body: UI.facts([["Evidence", row.evidence_id ? "On file" : "—"]]),
        }, { opener });
      };
      const table = UI.bindTable(host, { onOpen: open });
      UI.bindSearch(container.querySelector("#listSearch"), table.search);
      if (id) {
        const row = rows.find((entry) => entry.supplier.id === id);
        if (row) open(keyOf(row));
      }
    } catch (error) {
      if (host.isConnected) host.innerHTML = error.status === 403
        ? UI.noAccess({ what: "bank verification", error }) : UI.errorState({ title: "Bank changes could not load" });
    }
  },

  // ------------------------------------------------------------------ tab: TDS to confirm

  async tds(container) {
    const body = document.getElementById("paymentBody");
    if (!body) return;
    // The tab is the same for every role; only the tax owner confirms the rows.
    if (!Auth.can("tds.confirm")) {
      body.innerHTML = UI.callout("info", "Read only", "<p>Only Finance confirms the tax at source.</p>");
      return;
    }
    body.innerHTML = UI.loadingState(3, "Loading tax rows");
    try {
      const rows = await API.getJSON("/api/tds?status=proposed");
      if (!document.body.contains(body)) return;
      body.innerHTML = rows.length ? UI.card({
        title: "TDS to confirm",
        body: `<form id="tdsForm">${UI.dataTable({
          label: "TDS to confirm", select: true, minWidth: 785,
          columns: [{ key: "supplier", label: this.supplierWord() }, { key: "invoice", label: "Invoice" },
            { key: "section", label: "Section" }, { key: "base", label: "Base", numeric: true },
            { key: "rate", label: "Rate", numeric: true }, { key: "amount", label: "TDS", numeric: true },
            { key: "actions", label: "Details", sort: false }],
          rows: rows.map((row) => ({
            key: row.id, values: { base: row.base, rate: row.rate, amount: row.amount },
            cells: { supplier: UI.tableText(row.supplier),
              invoice: `<a class="doc-no" href="#/invoices/${encodeURIComponent(row.invoice)}">${this.esc(row.invoice)}</a>` +
                (row.invoice_no ? ` <span class="cell-muted">${this.esc(row.invoice_no)}</span>` : ""),
              section: UI.tableText(row.section) + ` <span class="cell-muted">${this.esc(row.section_code)}</span>`,
              base: UI.wholeMoney(row.base), rate: `${this.esc(formatQty(row.rate))}%`, amount: UI.wholeMoney(row.amount),
              actions: UI.whyDrawer(this.esc(row.words)) },
          })),
        })}
          ${UI.decisionBar({ label: "Confirm TDS",
            fields: '<label class="field">Change section<input id="tdsSection"></label><label class="field">Reason<input id="tdsReason"></label>',
            actions: '<button type="submit" class="btn btn-primary" disabled>Confirm selected</button>',
          })}
          <div id="tdsNote" class="field-error text-sm" role="status"></div></form>`,
      }) : UI.emptyState({ title: "No TDS to confirm", compact: true });
      const form = document.getElementById("tdsForm");
      const submit = form?.querySelector('button[type="submit"]');
      const table = form && UI.bindTable(form, { onSelection: (ids) => { submit.disabled = !ids.length; } });
      if (form) UI.bindWhy(form);
      if (form) form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const ids = table.selected().map(Number);
        const note = document.getElementById("tdsNote");
        if (!ids.length) { note.textContent = "Select at least one tax row."; return; }
        const section = document.getElementById("tdsSection").value.trim();
        const reason = document.getElementById("tdsReason").value.trim();
        if (section && !reason) { note.textContent = "Give a reason for changing the section."; return; }
        await this.guarded(form.querySelector('button[type="submit"]'), note, async () => {
          const res = await API.postJSON("/api/tds/confirm", { ids, section_code: section || undefined, reason: reason || undefined });
          if (res.ok) { UI.toast(`${plural(ids.length, "tax row")} confirmed.`, "success"); this.tds(container); return; }
          note.textContent = res.data.detail || "The rows were not confirmed.";
        });
      });
      UI.enhanceTables(body);
    } catch { if (document.body.contains(body)) body.innerHTML = UI.errorState({ title: "Tax rows could not load", text: "Reload the page; if it still fails, tell your administrator." }); }
  },

  // ------------------------------------------------------------------ tab: advances

  async advances(container) {
    const body = document.getElementById("paymentBody");
    if (!body) return;
    body.innerHTML = UI.loadingState(3, "Loading advances");
    try {
      const rows = await API.getJSON("/api/advances");
      if (!document.body.contains(body)) return;
      body.innerHTML = UI.card({
        title: "Advances",
        body: `<div data-advance-list>${UI.dataTable({
          label: "Advances", minWidth: 875, open: true, empty: "No advances",
          columns: [{ key: "supplier", label: this.supplierWord() }, { key: "order", label: "Order" },
            { key: "pct", label: "Percent", numeric: true }, { key: "gross", label: "Gross", numeric: true },
            { key: "taxable", label: "Taxable", numeric: true }, { key: "unused", label: "Unused", numeric: true },
            { key: "status", label: "Status" }, { key: "approver", label: "Approver" }],
          rows: rows.map((row) => ({
            key: row.id, values: row,
            cells: { supplier: UI.recordButton(row.supplier || "Supplier"), order: this.docNo(row.po_no),
              pct: `${this.esc(formatQty(row.pct))}%`, gross: UI.wholeMoney(row.gross), taxable: UI.wholeMoney(row.taxable), unused: UI.wholeMoney(row.unused),
              status: this.status(row.status), approver: UI.tableText(UI.person(row.approver, row.approver_name)) },
          })),
        })}</div><div data-advance-preview></div>`,
      });
      UI.bindTable(body.querySelector("[data-advance-list]"), { onOpen: (key, opener) => {
        const row = rows.find((entry) => String(entry.id) === key);
        const canRecover = Auth.can("advance.request") && ["paid", "in_run", "recovering"].includes(row.status) && row.unused != null;
        const canReject = Auth.can("advance.approve") && row.status === "requested";
        const ref = this.esc(row.id);
        const panel = UI.openPreview(body.querySelector("[data-advance-preview]"), {
          id: "advance-preview", title: row.supplier || "Advance", number: row.po_no,
          status: this.status(row.status), href: `#/purchase-orders/${encodeURIComponent(row.po_no)}`,
          facets: [["Gross", UI.money(row.gross, true)], ["Unused", UI.money(row.unused, true)]],
          body: (canRecover ? `<button type="button" class="btn btn-primary" data-recover="${ref}">Recover</button>` : "") +
            (canReject ? `<details><summary class="btn">More actions</summary>
              <button type="button" class="btn btn-danger" data-reject-advance="${ref}">Reject</button></details>` : "") +
            (canRecover || canReject ? `<div class="u-stack-sm" data-advance-editor="${ref}" hidden>
              <label>Reason<input data-adv-reason="${ref}" autocomplete="off"></label>
              <button type="button" class="btn" data-adv-confirm="${ref}">Confirm</button></div>` : "") +
            '<div id="advanceNote" class="field-error" role="status"></div>',
        }, { opener });
        this.wireAdvanceActions(panel, container);
      } });
      UI.enhanceTables(body);
    } catch { if (document.body.contains(body)) body.innerHTML = UI.errorState({ title: "Advances could not load", text: "Reload the page; if it still fails, tell your administrator." }); }
  },

  /** Recover or reject from a reason typed on the page (never a browser prompt box). */
  wireAdvanceActions(body, container) {
    const open = (button, mode) => {
      const editor = body.querySelector(`[data-advance-editor="${CSS.escape(button.dataset[mode === "recover" ? "recover" : "rejectAdvance"])}"]`);
      if (!editor) return;
      editor.hidden = false;
      editor.dataset.mode = mode;
      const input = editor.querySelector("input");
      if (input) input.focus();
    };
    body.querySelectorAll("[data-recover]").forEach((button) => button.addEventListener("click", () => open(button, "recover")));
    body.querySelectorAll("[data-reject-advance]").forEach((button) => button.addEventListener("click", () => open(button, "reject")));
    body.querySelectorAll("[data-adv-confirm]").forEach((button) => button.addEventListener("click", async () => {
      const id = button.dataset.advConfirm;
      const editor = body.querySelector(`[data-advance-editor="${CSS.escape(id)}"]`);
      const note = document.getElementById("advanceNote");
      const reason = (editor.querySelector("[data-adv-reason]") || {}).value || "";
      if (!reason.trim()) { note.textContent = editor.dataset.mode === "recover" ? "Give the reason the advance is recovered." : "Give the reason the advance is rejected."; return; }
      const recover = editor.dataset.mode === "recover";
      await this.guarded(button, note, async () => {
        const res = await API.postJSON(`/api/advances/${encodeURIComponent(id)}/${recover ? "recover" : "reject"}`, { reason });
        if (!res.ok) { note.textContent = res.data.detail || (recover ? "The advance was not recovered." : "The advance was not rejected."); return; }
        UI.toast(recover ? `Debit note ${res.data.note} raised for recovery.` : "Advance rejected; it is not paid.", "success");
        this.advances(container);
      });
    }));
  },

  // ------------------------------------------------------------------ tab: bank lines (the one queue; Reconciliation links here)

  async bankLines(container) {
    const body = document.getElementById("paymentBody");
    if (!body) return;
    if (!Auth.can("payment.view", "payment.propose")) {
      body.innerHTML = UI.noAccess({ what: "bank lines", error: { detail: "Bank lines are worked by the people who plan and record payments.", permission: "payment.view" } });
      return;
    }
    body.innerHTML = UI.loadingState(3, "Loading open bank lines");
    try {
      const rows = await API.getJSON("/api/reconciliation/bank-lines");
      if (!document.body.contains(body)) return;
      body.innerHTML = rows.length ? UI.card({
        title: "Bank Lines to Reconcile",
        actions: '<a class="btn btn-sm" href="#/reconciliation">Open reconciliation</a>',
        body: `<div class="table-wrap"><table class="data-table"><thead><tr><th>Date</th><th>Direction</th><th>Narration</th><th>Amount</th><th>Why open</th><th>Payment</th><th>Reason</th><th>Action</th></tr></thead><tbody>
          ${rows.map((row) => `<tr data-bank-row="${this.esc(row.id)}"><td>${row.value_date ? UI.date(row.value_date) : "—"}</td><td>${this.esc(row.direction === "credit" ? "Credit" : "Debit")}</td>
            <td>${this.esc(row.narration || "")}${row.utr ? `<div class="cell-muted text-xs">${this.esc(row.utr)}</div>` : ""}</td><td>${UI.wholeMoney(row.amount)}</td><td class="cell-muted text-xs">${this.esc(row.why || "")}</td>
            <td>${row.suggestions.length ? `<select data-payment="${this.esc(row.id)}" aria-label="Payment for bank line ${this.esc(row.id)}">${row.suggestions.map((payment) => `<option value="${this.esc(payment)}">${this.docNo(payment)}</option>`).join("")}</select>` : `<span class="cell-muted text-xs">No payment of this amount is waiting</span>`}</td>
            <td><input data-reason="${this.esc(row.id)}" aria-label="Reason for bank line ${this.esc(row.id)}" placeholder="Reason for return or not ours"></td>
            <td>${row.direction === "debit" && row.suggestions.length && this.canPropose() ? `<button type="button" class="btn btn-sm" data-confirm="${this.esc(row.id)}">Confirm settlement</button>` : ""}${row.direction === "credit" && row.suggestions.length && this.canRecord() ? `<button type="button" class="btn btn-sm" data-return="${this.esc(row.id)}">Record bank return</button>` : ""}${this.canPropose() ? `<button type="button" class="btn btn-sm" data-notours="${this.esc(row.id)}">Not ours</button>` : ""}<div class="field-error text-xs" data-note="${this.esc(row.id)}" role="status"></div></td></tr>`).join("")}
        </tbody></table></div>
        `,
      }) : UI.emptyState({ title: "Every imported bank line is matched", text: "Import a bank statement on a payment run to bring in new lines.", icon: "ti-file-check", compact: true });
      const fail = (button, message) => {
        const key = button.dataset.confirm || button.dataset.return || button.dataset.notours;
        const note = body.querySelector(`[data-note="${CSS.escape(key)}"]`);
        if (note) note.textContent = message;
      };
      body.querySelectorAll("[data-confirm]").forEach((button) => button.addEventListener("click", async () => {
        const payment = body.querySelector(`select[data-payment="${CSS.escape(button.dataset.confirm)}"]`).value;
        const note = body.querySelector(`[data-note="${CSS.escape(button.dataset.confirm)}"]`);
        await this.guarded(button, note, async () => {
          const res = await API.postJSON(`/api/reconciliation/bank-lines/${button.dataset.confirm}/confirm`, { payment });
          if (res.ok) { UI.toast(`Bank line confirmed against ${payment}.`, "success"); this.bankLines(container); return; }
          fail(button, res.data.detail || "The bank line was not confirmed.");
        });
      }));
      body.querySelectorAll("[data-return]").forEach((button) => button.addEventListener("click", async () => {
        const id = button.dataset.return;
        const payment = body.querySelector(`select[data-payment="${CSS.escape(id)}"]`).value;
        const reason = body.querySelector(`[data-reason="${CSS.escape(id)}"]`).value.trim();
        if (!reason) { fail(button, "Give the bank's reason for the return."); return; }
        const row = rows.find((entry) => String(entry.id) === id);
        const form = new FormData();
        form.append("reason", reason);
        form.append("value_date", (row || {}).value_date || businessToday());
        form.append("bank_line_id", id);
        const note = body.querySelector(`[data-note="${CSS.escape(id)}"]`);
        await this.guarded(button, note, async () => {
          const res = await API.postForm(`/api/payments/${encodeURIComponent(payment)}/failed`, form);
          if (res.ok) { UI.toast(`${payment} recorded as returned by the bank.`, "success"); this.bankLines(container); return; }
          fail(button, res.data.detail || "The return was not recorded.");
        });
      }));
      body.querySelectorAll("[data-notours]").forEach((button) => button.addEventListener("click", async () => {
        const id = button.dataset.notours;
        const reason = body.querySelector(`[data-reason="${CSS.escape(id)}"]`).value.trim();
        if (!reason) { fail(button, "Give a reason for marking this line as not ours."); return; }
        const note = body.querySelector(`[data-note="${CSS.escape(id)}"]`);
        await this.guarded(button, note, async () => {
          const res = await API.postJSON(`/api/reconciliation/bank-lines/${id}/not-ours`, { reason });
          if (res.ok) { UI.toast("Bank line marked as not ours.", "success"); this.bankLines(container); return; }
          fail(button, res.data.detail || "The bank line was not updated.");
        });
      }));
      UI.enhanceTables(body);
    } catch (error) {
      if (!document.body.contains(body)) return;
      body.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "bank lines", error })
        : UI.errorState({ title: "Bank lines could not load", text: "Reload the page; if it still fails, tell your administrator." });
    }
  },

  // ------------------------------------------------------------------ the run page

  async renderRun(container, id) {
    container.innerHTML = `<div class="page-header">${UI.backLink("#/payments", this.pluralLabel("payment", "Payments"))}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>${UI.loadingState(4, "Loading payment run")}`;
    let run;
    try {
      run = await API.getJSON(`/api/payment-runs/${encodeURIComponent(id)}`);
    } catch (error) {
      if (!document.body.contains(container)) return;
      container.innerHTML = `<div class="page-header">${UI.backLink("#/payments", this.pluralLabel("payment", "Payments"))}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>
        ${error && error.status === 403
          ? UI.noAccess({ what: "this payment run", error })
          : UI.errorState({ title: "This payment run could not load", text: "It may not exist, or try again in a moment.", action: `<a class="btn" href="#/payments">Back to payments</a>` })}`;
      return;
    }
    if (!document.body.contains(container)) return;
    this.drawRun(container, run);
    AutopilotUI.mountRecord(container, "payment_run", run.id);
  },

  drawRun(container, run) {
    const id = run.id;
    const steps = (run.steps || []).map((step) => ({ ...step, status: step.approved_at ? "approved" : "pending" }));
    const canApprove = Boolean(run.can_approve);
    const canFile = Boolean(run.can_file) && this.canPropose();
    const canCancel = Boolean(run.can_cancel) && this.canPropose();
    const canShowFile = Boolean(run.has_file) && Auth.can("payment.view");
    const canImport = Boolean(run.can_import_statement) && this.canPropose();
    const canOpenReconciliation = Auth.can("invoice.view", "payment.view"); // the same permissions the menu item needs
    const note = () => document.getElementById("runNote");
    const reload = () => this.renderRun(container, id);

    // the one action bar: one primary action for the state, the rest quiet
    const actions = [];
    const fields = [];
    const more = [];
    let primary = "";
    if (canApprove) {
      if (run.needs_code) actions.push(`<button type="button" class="btn" id="sendCode"><i class="ti ti-mail" aria-hidden="true"></i>Email me a code</button>`);
      primary = '<button type="button" class="btn btn-primary" id="approveRun">Approve run</button>';
      fields.push(`<label class="field">Approval note (optional)<input id="approvalNote"></label>`);
      if (run.needs_code) fields.push(`<label class="field">One-time code from your email<input id="code" inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="Six digits"></label>`);
      more.push('<label class="field">Rejection reason<input id="rejectReason"></label><button type="button" class="btn btn-danger" id="rejectRun">Reject run</button>');
    }
    if (canFile) primary = '<button type="button" class="btn btn-primary" id="makeFile">Make bank file</button>';
    if (canShowFile) actions.push(`<button type="button" class="btn" id="showFile">Show the bank file</button><button type="button" class="btn" id="downloadFile">Download the bank file</button>`);
    if (canCancel) {
      more.push('<label class="field">Cancellation reason<input id="cancelReason"></label><button type="button" class="btn btn-danger" id="cancelRun">Cancel run</button>');
    }
    const decisionBar = actions.length || fields.length || more.length ? UI.decisionBar({
      label: "Payment run actions", fields: fields.join(""),
      actions: actions.join("") + (more.length ? `<details><summary class="btn">More actions</summary>${more.join("")}</details>` : ""),
    }) : "";

    // the statement card is on the run page for every role; only a person who may propose a run gets the form
    const settleable = (run.payments || []).some((payment) => ["in_file", "recorded", "settled"].includes(payment.status));
    const importBody = canImport
      ? `<form id="statementForm" class="form-grid"><label>Bank statement CSV<input id="stmtFile" type="file" accept=".csv,text/csv" required></label><div class="form-actions"><button type="submit" class="btn${!canApprove && !canFile ? " btn-primary" : ""}" id="importStmt">Import and reconcile</button></div><div id="stmtResult" class="text-sm" role="status" style="grid-column:1/-1;"></div></form>`
      : UI.callout("info", "Read only", "<p>Only Finance imports the bank statement and settles the run.</p>");
    const importCard = run.has_file || settleable ? UI.card({
      title: "Bank Statement",
      body: importBody,
    }) : "";

    container.innerHTML = `
      ${UI.backLink("#/payments", this.pluralLabel("payment", "Payments"))}
      ${UI.objectHeader({
        title: "Payment run", number: id, status: this.status(run.status), actions: primary,
        facets: [["Amount", UI.money(run.total, true)], ["Run date", UI.date(run.run_date)],
          ["Owner", this.esc((run.steps || []).find((step) => !step.approved_at)?.name || UI.person(run.proposed_by))],
          ["Next step", this.esc(this.runNext(run.status))]],
      })}
      ${decisionBar}
      <div id="runNote" class="field-error text-sm" role="status"></div>
      ${run.cancel_reason ? UI.callout("warning", "Run cancelled", `<p>${this.esc(run.cancel_reason)}</p>`) : ""}
      <div class="doc-layout" style="margin-top:var(--space-4);">
        <div class="doc-main">
          ${steps.length ? UI.card({ title: "Approval Chain", sub: canApprove ? "You are the current approver." : "Each person decides in order; the server enforces segregation of duties.", body: UI.approvalSteps(steps, { pending: "Waiting", approved: "Approved", rejected: "Rejected" }) }) : ""}
          ${(run.removed || []).length ? UI.card({ title: "Left Out", body: `<ul style="margin:0 0 0 18px;">${run.removed.map((item) => `<li>${this.docNo(item.item)}: ${this.esc(item.reason)}</li>`).join("")}</ul>` }) : ""}
          ${(run.payments || []).length ? (run.payments || []).map((payment) => this.paymentCard(payment, run)).join("") : UI.emptyState({ title: "This run has no payments", text: "Everything it covered was left out, or it was planned on an empty window.", icon: "ti-wallet" })}
          ${importCard}
          <div id="runFilePanel" hidden>${UI.card({ title: "Bank File", info: "The bank file is a payment instruction. Settlement requires bank confirmation.", body: `<pre id="fileText" class="bank-file"></pre>` })}</div>
        </div>
        <div class="doc-side">
          ${UI.card({ title: "Run Details", body: UI.facts([
            ["Total to pay", UI.money(run.total, true)],
            ["Run date", UI.date(run.run_date)],
            ["Payments", plural((run.payments || []).length, "payment")],
            ["Approval rule", run.rule ? this.esc(this.ruleText(run.rule)) : ""],
          ]) })}
          <div data-autopilot-activity></div>
          <div id="runAudit"></div>
          ${canOpenReconciliation ? `<a class="btn btn-sm" href="#/reconciliation">Open reconciliation</a>` : ""}
        </div>
      </div>`;
    this.wireRun(container, run, note(), reload);
    this.wirePaymentActions(container, run, note(), reload);
    this.loadRunAudit(container, id);
    UI.enhanceTables(container);
  },

  wireRun(container, run, note, reload) {
    const id = run.id;
    const on = (elementId, handler) => {
      const element = document.getElementById(elementId);
      if (element) element.addEventListener("click", () => this.guarded(element, note, handler));
    };
    on("sendCode", async () => {
      const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(id)}/code`, {});
      note.textContent = res.ok ? `The code went to ${res.data.sent_to}.` : (res.data.detail || "The code was not sent.");
    });
    on("approveRun", async () => {
      const code = (document.getElementById("code") || {}).value || null;
      if (run.needs_code && !code) { note.textContent = "Enter the one-time code from your email."; return; }
      const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(id)}/approve`, { code, note: (document.getElementById("approvalNote") || {}).value || "" });
      if (res.ok) { UI.toast(res.data.status === "approved" ? "Payment run approved." : "Approval step recorded. The next approver is now waiting.", "success"); reload(); return; }
      note.textContent = res.data.detail || "The run was not approved.";
    });
    on("rejectRun", async () => {
      const reason = (document.getElementById("rejectReason") || {}).value.trim();
      if (!reason) { note.textContent = "Give a reason to reject the run."; return; }
      const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(id)}/reject`, { reason });
      if (res.ok) { UI.toast("Payment run rejected; its items are due again.", "success"); reload(); return; }
      note.textContent = res.data.detail || "The run was not rejected.";
    });
    const cancel = document.getElementById("cancelRun");
    if (cancel) cancel.onclick = () => {
      const reason = document.getElementById("cancelReason").value.trim();
      if (!reason) { note.textContent = "Enter a cancellation reason."; return; }
      UI.confirmInline(cancel, {
        question: `Cancel ${id} (${UI.money(run.total, true)})?`, yesLabel: "Cancel run", noLabel: "Keep run",
        onYes: async () => {
          const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(id)}/cancel`, { reason });
          if (!res.ok) throw new Error(res.data.detail || "The run was not cancelled.");
          UI.toast("Payment run cancelled", "success");
          reload();
        },
      });
    };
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
      const input = document.getElementById("stmtFile");
      const file = input.files[0];
      const out = document.getElementById("stmtResult");
      if (!file) { out.textContent = "Choose the statement file first."; return; }
      out.textContent = "";
      const importButton = document.getElementById("importStmt");
      const res = await API.uploadFiles([file], async () => API.postJSON("/api/payment-runs/statement", { csv: await file.text() }), {
        inputs: [input], buttons: [importButton], success: (data) => `imported: ${plural((data.settled || []).length, "payment")} settled`,
      });
      if (!res.ok) { out.textContent = res.data.detail || "The statement was not read."; return; }
      const data = res.data;
      out.innerHTML = `<div>${plural((data.settled || []).length, "payment")} settled${(data.runs_paid || []).length ? `, ${plural((data.runs_paid || []).length, "run")} paid` : ""}.</div>
        ${(data.already_paid || []).length ? `<div>${plural((data.already_paid || []).length, "line")} had already settled.</div>` : ""}
        ${(data.for_a_person || []).length ? `<div class="field-error">${plural((data.for_a_person || []).length, "line")} needs a person in Reconciliation → Bank lines:<ul style="margin:4px 0 0 18px;">${(data.for_a_person || []).slice(0, 10).map((line) => `<li>${this.esc(line.why || "")}${line.utr ? ` · ${this.esc(line.utr)}` : ""}</li>`).join("")}</ul></div>` : ""}
        ${(data.returns || []).length ? `<div class="field-error">${plural((data.returns || []).length, "credit line")} may be a bank return; none was applied automatically.</div>` : ""}`;
      if ((data.settled || []).length) {
        const report = out.innerHTML;
        await reload();
        const refreshed = document.getElementById("stmtResult");
        if (refreshed) refreshed.innerHTML = report;
      }
    });
  },

  /** One payment (one supplier): what it settles, its figures, and the forms its status allows. */
  paymentCard(payment, run) {
    const state = this.paymentState(payment, run);
    const canRecord = Boolean(run.can_record) && this.canRecord();
    const action = canRecord && ["in_file", "recorded", "settled"].includes(payment.status)
      ? `<details class="payment-actions"><summary>Record or correct this payment</summary>
          ${payment.status === "in_file" ? `<form data-payment-form="record" data-payment="${this.esc(payment.id)}" class="form-grid"><label>Bank reference (UTR)<input class="pay-utr" autocomplete="off"></label>${FinanceDisplay.dateField({ label: "Value date", name: "value_date", cls: "pay-date", value: payment.value_date || run.run_date })}<label>Proof of payment (PDF or image, if no reference)<input class="pay-proof" type="file" accept=".pdf,image/*"></label><div class="form-actions" style="grid-column:1/-1;"><button type="submit" class="btn btn-sm">Record payment</button></div><p class="help" style="grid-column:1/-1;">Settlement requires a confirmed bank line.</p></form>` : ""}
          ${["in_file", "recorded"].includes(payment.status) ? `<form data-payment-form="failed" data-payment="${this.esc(payment.id)}" class="form-grid"><label>What did the bank say?<textarea class="pay-reason" rows="2" required></textarea></label>${FinanceDisplay.dateField({ label: "Value date", name: "value_date", cls: "pay-date", value: payment.value_date || run.run_date })}<label>Proof of return (PDF or image)<input class="pay-proof" type="file" accept=".pdf,image/*"></label><label>Bank statement line ID (optional)<input class="pay-line" type="number" min="1"></label><div class="form-actions" style="grid-column:1/-1;"><button type="submit" class="btn btn-danger btn-sm">Record bank return</button></div></form>` : ""}
          ${payment.status === "settled" ? `<form data-payment-form="reverse" data-payment="${this.esc(payment.id)}" class="form-grid"><label>Why is the settlement reversed?<textarea class="pay-reason" rows="2" required></textarea></label><label>Proof of reversal (PDF or image)<input class="pay-proof" type="file" accept=".pdf,image/*"></label><label>Bank statement line ID (optional)<input class="pay-line" type="number" min="1"></label><div class="form-actions" style="grid-column:1/-1;"><button type="submit" class="btn btn-danger btn-sm">Reverse settlement</button></div></form>` : ""}
        </details>`
      : "";
    return UI.card({
      title: this.esc(payment.supplier),
      sub: `${this.docNo(payment.id)} · ${this.esc((payment.mode || "").toUpperCase())} · ${this.status(state)}${payment.kind === "advance" ? ` · advance on ${this.docNo(payment.po_no)}` : ""}`,
      body: `<p class="help" style="margin:0 0 8px;">${this.esc(this.paymentNote(payment, run))}</p>
        <div class="table-wrap"><table class="data-table"><thead><tr><th>Invoice</th><th>Supplier's number</th><th>Allocated</th><th>Discount</th></tr></thead><tbody>
          ${(payment.invoices || []).map((invoice) => `<tr><td><a href="#/invoices/${encodeURIComponent(invoice.id)}">${this.docNo(invoice.id)}</a>${invoice.type !== "invoice" ? ` ${UI.pill(String(invoice.type).replace(/_/g, " "), "info", { dot: false })}` : ""}</td><td>${this.esc(invoice.number)}</td><td>${UI.money(invoice.amount, true)}</td><td>${Number(invoice.discount) ? UI.money(invoice.discount, true) : "—"}</td></tr>`).join("")}
        </tbody></table></div>
        ${UI.facts([["Payment amount", UI.money(payment.amount, true)], ["TDS", Number(payment.tds) ? UI.money(payment.tds, true) : ""], ["MSME interest", Number(payment.interest) ? UI.money(payment.interest, true) : ""], ["Bank reference", payment.utr ? this.docNo(payment.utr) : ""], ["Value date", payment.value_date ? UI.date(payment.value_date) : ""], ["Settled", payment.settled_at ? UI.date(payment.settled_at) : ""], ["Evidence", payment.evidence ? `<a href="/api/files/${payment.evidence}" target="_blank" rel="noopener">Open proof</a>` : ""]])}
        ${payment.fail_reason ? UI.callout("warning", "Bank return or reversal", `<p>${this.esc(payment.fail_reason)}</p>`) : ""}
        ${action}`,
    });
  },

  paymentState(payment, run) {
    return payment.status === "planned" && run.status === "approved" ? "ready_for_file" : payment.status;
  },

  paymentNote(payment, run) {
    switch (this.paymentState(payment, run)) {
      case "planned": return run.status === "proposed" ? "Awaiting run approval." : "";
      case "ready_for_file": return "Run approved. The bank file is ready to generate.";
      case "in_file": return "Included in the bank file. Record the bank reference or import the statement.";
      case "recorded": return "Recorded with the bank's reference; the statement or a confirmed bank line settles it.";
      case "settled": return payment.settled_at ? `Settled on ${UI.date(payment.settled_at)}; its invoices are paid.` : "Settled by the bank; its invoices are paid.";
      case "failed": return "Returned by the bank; its invoices are due again.";
      case "reversed": return "The settlement was reversed; the payment waits again.";
      case "cancelled": return "Cancelled.";
      default: return "";
    }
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
      if (date) {
        const value = FinanceDisplay.readDate(date);
        if (!value) { date.reportValidity(); return; }
        body.append("value_date", value);
      }
      if (line && line.value) body.append("bank_line_id", line.value);
      if (proof && proof.files[0]) body.append("proof", proof.files[0]);
      if (verb === "record" && !(utr && utr.value.trim()) && !(proof && proof.files[0])) { note.textContent = "Give the bank reference or a proof of payment."; return; }
      if ((verb === "failed" || verb === "reverse") && !(proof && proof.files[0]) && !(line && line.value)) { note.textContent = "Attach the bank's proof or give its statement line ID."; return; }
      const button = form.querySelector('button[type="submit"]');
      await this.guarded(button, note, async () => {
        const title = verb === "record" ? "Payment recorded" : verb === "failed" ? "Bank return recorded" : "Settlement reversed";
        const res = await API.upload(`/api/payments/${encodeURIComponent(payment)}/${verb}`, body, {
          inputs: [proof], buttons: [button], success: () => `uploaded: ${title}`,
        });
        if (res.ok) { if (!proof?.files[0]) UI.toast(title, "success"); reload(); return; }
        note.textContent = res.data.detail || "The payment was not updated.";
      });
    }));
  },

  async loadRunAudit(container, id) {
    const box = document.getElementById("runAudit");
    if (!box || !Auth.can("audit.view")) return;
    try {
      const rows = await API.getJSON(`/api/admin/audit?entity=payment_run&entity_id=${encodeURIComponent(id)}&limit=100`);
      if (!document.body.contains(box)) return;
      const words = (action) => String(action || "").replace(/^payment_run\./, "").replace(/[._]/g, " ").replace(/^./, (letter) => letter.toUpperCase());
      box.innerHTML = `<aside class="trace-aside" aria-label="Payment run audit"><div class="trace-aside-head"><h2>Audit History</h2></div>
        ${rows.length ? `<ol class="trace-list">${rows.map((row) => `<li class="trace-entry is-done"><span class="trace-dot" aria-hidden="true"></span><div class="trace-body">
          <div class="trace-who">${this.esc(words(row.action))}</div><div class="trace-role">${UI.date(row.at)} · ${this.esc(UI.actor(row))}</div>
          ${row.reason ? `<div class="trace-what">${this.esc(row.reason)}</div>` : ""}${row.rule_version ? `<div class="trace-role">Rule ${this.esc(row.rule_version)}</div>` : ""}
          ${row.before || row.after ? `<details><summary class="text-xs">Changed values</summary><pre class="trace-diff">${this.esc(JSON.stringify({ before: row.before, after: row.after }, null, 2))}</pre></details>` : ""}
        </div></li>`).join("")}</ol>` : `<div class="state is-compact"><p class="state-text">No audit entries yet.</p></div>`}</aside>`;
    } catch { /* audit is an additional administrator-only view */ }
  },
};
