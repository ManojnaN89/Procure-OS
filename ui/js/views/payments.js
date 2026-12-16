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
    proposed: "Waiting for approval", approved: "Approved", file_generated: "In the bank file", paid: "Paid",
    cancelled: "Cancelled", planned: "Planned", ready_for_file: "Awaiting bank file",
    in_file: "In the bank file", recorded: "Sent to bank",
    settled: "Paid", failed: "Returned by the bank", reversed: "Reversed", part_paid: "Part paid", returned: "Payment returned",
    requested: "Requested", in_run: "In a payment run", recovering: "Recovering", recovered: "Recovered",
    used: "Used", rejected: "Rejected",
  },
  TONE: {
    proposed: "waiting", approved: "done", file_generated: "info", paid: "done", cancelled: "draft",
    planned: "waiting", ready_for_file: "waiting", in_file: "info", recorded: "waiting", settled: "done", failed: "blocked", reversed: "draft", part_paid: "waiting", returned: "blocked",
    requested: "waiting", in_run: "info", recovering: "waiting", recovered: "done", used: "done", rejected: "blocked",
  },

  canRead() { return Auth.can("payment.view", "payment.approve"); },
  canPropose() { return Auth.can("payment.propose"); },
  canRecord() { return Auth.can("payment.record"); },
  docNo(value) { return UI.documentNumber(value); },
  runHref(id) { return `#/payments/${encodeURIComponent(id)}`; },
  invoiceHref(id) { return `#/invoices/${encodeURIComponent(id)}`; },
  invoiceLink(id) {
    return UI.documentNumber(id, { href: InvoicesView.canView() ? `#/invoices/${encodeURIComponent(id)}` : "" });
  },
  status(value) {
    const raw = String(value || "").replace(/_/g, " ");
    const label = this.STATUS[value] || raw.charAt(0).toUpperCase() + raw.slice(1);
    return UI.pill(label, this.TONE[value] || "draft");
  },
  supplierWord() { return UI.label("supplier", "Supplier"); },
  ruleText(raw) {
    return UI.ruleWords(raw || "");
  },
  pluralLabel(key, fallback) {
    const labels = ((typeof Auth !== "undefined" && Auth.me) || {}).labels || {};
    return escapeHtml((labels[key] || {}).plural || fallback);
  },

  async render(container, { id, workSection, on, window, filter, advances, payment, view, change } = {}) {
    if (!this.canRead() && !(workSection === "tds" && Auth.can("tds.confirm"))) {
      container.innerHTML = UI.errorState({ title: "Payments are not available to your role", text: "Ask an administrator for payment access if you need to plan or approve a run." });
      return;
    }
    FinKit.styles();
    // the sub-paths of the old menu (`#/payments/due`, `/runs`, `/tds`) and a run's number share one position
    if (["tds", "advances"].includes(id)) { workSection = id; id = undefined; }
    // tax at source is a tab of the Payments page
    if (workSection === "tds") { view = "tds"; workSection = undefined; }
    const asView = FinancePayments.ALIASES[id];
    if (asView && !workSection) { view = view || asView; id = undefined; }
    if (id?.startsWith("PAY-") || (!id && payment)) {
      const number = id || payment;
      const turn = Router.turn;
      try {
        const { run } = await API.getJSON(`/api/payments/${encodeURIComponent(number)}/run`);
        if (container.isConnected && turn === Router.turn) return FinancePayments.run(container, run, number);
      } catch (error) {
        if (container.isConnected && turn === Router.turn) container.innerHTML = error.status === 403
          ? UI.noAccess({ what: "this payment", error }) : UI.errorState({ title: "Payment run could not load" });
      }
      return;
    }
    if (id && workSection !== "advances") return FinancePayments.run(container, id, payment);
    // the plan preview of "due by" (a dashboard link) and the TDS and advance pages keep their own screens
    const old = workSection === "advances" || filter === "pay_by";
    if (!old) return FinancePayments.page(container, { view, change, id, filter });
    return this.renderList(container, workSection, { on, window, filter, id, advances });
  },

  // ------------------------------------------------------------------ the list page

  async renderList(container, workSection, params) {
    // The card is the same for every role; only the form inside it is for a person who may propose a run.
    const mayPropose = this.canPropose();
    const dueBy = workSection === "due" && params.filter === "pay_by" && /^\d{4}-\d{2}-\d{2}$/.test(params.on)
      && /^\d{1,3}$/.test(params.window);
    const dueThrough = dueBy ? UI.date(businessDate(Number(params.window), params.on)) : "";
    const planMax = AppConfig.inputPolicy.payment_window_max || 60;
    const title = { due: "Payments due", runs: "Payment runs", tds: "Tax at source", advances: "Advances", bank: "Bank lines" }[workSection]
      || this.pluralLabel("payment", "Payments");
    const context = Router.context;
    if (workSection === "due" && context?.tab?.key === "due") context.tab = { ...context.tab, label: title };
    const headerActions = workSection === "runs" && mayPropose
      ? UI.pageActions('<a class="btn btn-primary" href="#/payments/due">Propose payment run</a>',
        Auth.can("advance.request") ? '<button type="button" class="btn" id="openRunAdvance">New advance</button>' : "")
      : dueBy && mayPropose ? UI.pageActions(`<a class="btn" href="#/payments/due?${new URLSearchParams({ on: params.on, window: params.window, advances: "off" })}">Plan a payment run</a>`)
      : mayPropose && (!workSection || workSection === "due")
        ? UI.pageActions('<button type="submit" form="runPlanForm" class="btn btn-primary" id="planRun" disabled>Propose run</button>') : "";
    container.innerHTML = `
      ${UI.pageHeader({ title, actions: headerActions })}
      ${dueBy ? `<p class="cell-muted">Invoices due through ${this.esc(dueThrough)}</p><div id="duePreview"></div>` :
        !workSection || workSection === "due" ? (mayPropose ? `
          <form id="runPlanForm" class="filter-bar suite-filter-fields payment-run-plan u-mb-3" aria-label="Payment window">
          ${FinanceDisplay.dateField({ label: "Run date", id: "runDate", name: "on", value: params.on || businessToday() })}
          ${UI.filterSelect({ label: "Window", name: "preset", value: "", options: [["", "Custom"], ["week", "This week"]] })}
          <label>Days ahead<input id="runWindow" name="window" type="number" min="0" max="${Math.max(planMax, Number(params.window) || 0)}" step="1" value="${this.esc(params.window ?? 7)}" required></label>
          <label class="check-field" style="display:flex;flex-direction:row;gap:8px;align-items:center;align-self:end;padding-bottom:9px;"><input id="runAdvances" name="advances" type="checkbox"${params.advances === "off" ? "" : " checked"}> Include approved advances</label>
        </form>
        <div id="planNote" class="field-error text-sm" role="status"></div>
        <div id="duePreview"></div>` : UI.callout("info", "Read only", "<p>Only someone with permission to propose a payment run can make one.</p>")
      ) : ""}
      ${workSection ? "" : `<div class="tabs" id="paymentTabs" role="tablist" aria-label="Payment views">
        <button type="button" class="tab active" role="tab" aria-selected="true" data-tab="runs">Runs</button>
        <button type="button" class="tab" role="tab" aria-selected="false" data-tab="tds" title="${this.esc(FinKit.hint("tax_at_source"))}">Tax at source</button>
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
          const daysError = quantityError(days, { field: "payment window in days" });
          if (selection.run_date) date.value = UI.filterDateText(selection.run_date);
          return selection.run_date && !daysError && planForm.checkValidity() ? selection : null;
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
        if (res.ok) {
          const href = this.runHref(res.data.run);
          UI.actionToast({ number: res.data.run, outcome: "created", next: res.data.next || { message: "Waiting for payment approval" }, href });
          window.location.hash = href; return;
        }
        note.textContent = FinKit.errorText(res, "The run was not planned.");
      } catch { note.textContent = "The run could not be planned. Check your connection and try again."; }
      finally {
        delete button.dataset.writing;
        button.textContent = "Propose run";
        if (button.isConnected) this.stepSend(this.dueBasis === JSON.stringify(this.planSelection(planForm)));
      }
    });
    const draw = { runs: () => this.listRuns(params.filter), tds: () => this.tds(container), advances: () => this.advances(container, params.id), bank: () => this.bankLines(container) };
    document.querySelectorAll("#paymentTabs .tab").forEach((button) => button.addEventListener("click", () => {
      document.querySelectorAll("#paymentTabs .tab").forEach((tab) => {
        const active = tab === button;
        tab.classList.toggle("active", active);
        tab.setAttribute("aria-selected", String(active));
      });
      draw[button.dataset.tab]();
    }));
    if (planForm) await this.preview();
    if (dueBy) await this.preview(undefined, { run_date: params.on, window_days: params.window, include_advances: false });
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

  selectedBand(rows, actions = "") {
    return UI.card({
      title: "Due for payment", sub: this.previewCounts(rows), actions,
      body: `<div data-due-list>${UI.dataTable({
        label: "Due for payment", open: true, empty: "Nothing due in this window",
        columns: [{ key: "supplier", label: `${this.supplierWord()} and invoice` },
          { key: "date", label: "Pay by", width: 105 }, { key: "total", label: "Gross", numeric: true, width: 90 },
          { key: "tds", label: "Tax at source", numeric: true, width: 105 }, { key: "net", label: "To pay", numeric: true, width: 100 },
          { key: "owner", label: "Owner", sort: false, width: 72 }],
        rows: rows.map((row, index) => ({
          key: index, values: { supplier: row.supplier, date: row.pay_by, total: row.total, tds: row.tds, net: row.net },
          cells: {
            supplier: UI.recordButton(row.supplier || "Supplier") + `<div class="cell-muted">
              ${row.kind === "advance" || !row.invoice ? `${row.kind === "advance" ? "Advance on " : ""}${this.docNo(row.po_no)}` : this.invoiceLink(row.invoice)}
              ${row.msme ? ` ${UI.pill("MSME", "info", { dot: false })}` : ""}
              ${Number(row.discount) && row.discount_until ? ` ${UI.pill(`Discount to ${UI.date(row.discount_until)}`, "done", { dot: false })}` : ""}</div>`,
            date: UI.date(row.pay_by), total: UI.wholeMoney(row.total), tds: UI.wholeMoney(row.tds), net: UI.wholeMoney(row.net),
            owner: "Finance",
          },
        })),
      })}</div>`,
    });
  },

  selectedSummary(rows) {
    const values = [["Gross", "total"], ["Discount taken", "discount"], ["Tax at source", "tds"], ["To pay", "net"]];
    return UI.card({ title: "Selected", sub: this.previewCounts(rows) || "No payments selected",
      body: `<dl class="totals">${values.map(([label, key]) =>
        `<dt${key === "net" ? ' class="grand"' : ""}>${label}</dt><dd${key === "net" ? ' class="grand"' : ""}>
          ${this.dueMoney(rows, key)}</dd>`).join("")}</dl>`,
      foot: "A payment run is a proposal. Approval is required before the bank file is made.",
    });
  },

  dueMoney(rows, key) {
    return DashKit.inr(rows.reduce((total, row) => total + (DashKit.paise(row[key]) ?? 0n), 0n), false);
  },

  dueDetails(host, row, opener) {
    const amount = (key) => row[key] == null ? "" : UI.wholeMoney(row[key]);
    const figures = UI.facts([
      ["Gross amount", amount("total")], ["Tax at source", amount("tds")], ["Credit", amount("credit")], ["Advance", amount("advance")],
      ["Discount", amount("discount")], ["Interest", amount("interest")],
    ]);
    const href = row.invoice && InvoicesView.canView() ? `#/invoices/${encodeURIComponent(row.invoice)}`
      : row.po_no && Auth.can("track.view") ? TrackView.href(row.po_no, true) : "";
    UI.openPreview(host, {
      id: "due-payment-preview", title: row.supplier || "Due for payment", number: row.invoice || row.po_no,
      status: UI.pill("Due", "waiting"), owner: "Finance", amount: UI.wholeMoney(row.net),
      nextStep: "Propose a payment run", href,
      facets: [["Invoice", row.invoice ? this.invoiceLink(row.invoice) : ""], ["Pay by", UI.date(row.pay_by)], ["Invoice due", UI.date(row.due_date)],
        ["Small supplier deadline", row.msme_deadline ? UI.date(row.msme_deadline) : ""]],
      items: figures,
      insight: Number(row.discount) && row.discount_until ? UI.insight({
        summary: `Pay by ${UI.date(row.discount_until)} to receive a discount of ${UI.wholeMoney(row.discount)}.`,
        recommendation: true,
      }) : "",
      activity: [],
    }, { opener });
  },

  /** Approved advances this plan's own choice leaves out — the only rows the screen itself can hold back. */
  notSelectedBand(rows) {
    return UI.card({
      title: "Excluded advances",
      body: rows.length
        ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>For</th><th data-label="supplier">${this.supplierWord()}</th><th>Pay by</th><th>Total</th><th>Tax at source</th><th>To pay</th></tr></thead><tbody>
            ${rows.map((row) => `<tr><td>Advance on ${InvoicesView.orderLink(row.po_no)}</td>
              <td>${UI.nameAndCode(this.heldSupplier(row), row.supplier_code)}</td><td>${row.pay_by ? UI.date(row.pay_by) : "—"}</td>
              <td>${UI.wholeMoney(row.total)}</td><td>${row.tds ? UI.wholeMoney(row.tds) : "—"}</td><td>${UI.wholeMoney(row.net)}</td></tr>`).join("")}
          </tbody></table></div>`
        : UI.emptyState({ title: "Nothing is left out by choice", text: "Approved advances are in Selected. Untick “Include approved advances” above and preview again to see them here first.", icon: "ti-square-check", compact: true }),
    });
  },

  /** Approved items the server holds back, with its reason for each (a block, tax to confirm, an unverified account). */
  heldBand(rows, actions = "") {
    return UI.card({
      title: "On hold", actions,
      body: `<div data-held-payments>${UI.dataTable({
        label: "Invoices on hold", open: true, minWidth: 620, empty: "Nothing is on hold",
        columns: [{ key: "supplier", label: `${this.supplierWord()} and invoice` }, { key: "date", label: "Invoice due" },
          { key: "amount", label: "Amount", numeric: true }, { key: "reason", label: "Hold reason" }],
        rows: rows.map((row, index) => ({
          key: index, values: { date: row.due_date, amount: row.amount },
          cells: { supplier: UI.recordButton(this.heldSupplier(row), row.item), date: UI.date(row.due_date),
            amount: UI.wholeMoney(row.amount), reason: UI.documentText(row.reason || "") },
        })),
      })}</div>`,
    });
  },

  heldSupplier(row) {
    return ReconciliationView.supplierName(row.supplier || row.supplier_name, row.supplier_code);
  },

  heldDetails(host, row, opener) {
    const reason = row.reason || "Review the invoice hold";
    UI.openPreview(host, {
      id: "held-payment-preview", title: this.heldSupplier(row), number: row.item,
      status: UI.pill("On hold", "blocked"), owner: "Finance", amount: UI.wholeMoney(row.amount),
      nextStep: "Review the hold", href: InvoicesView.canView() ? `#/invoices/${encodeURIComponent(row.item)}` : "",
      facets: [["Invoice due", UI.date(row.due_date)]], items: UI.facts([["Hold reason", UI.documentText(reason)]]), activity: [],
    }, { opener });
  },

  /** Step 2 (send) is open only after step 1 (the preview) has shown what is due for the details in the form. */
  stepSend(ready) {
    const send = document.getElementById("planRun");
    if (send) send.disabled = !ready || send.dataset.writing === "true" ||
      Number(send.form.elements.window.value) > Number(AppConfig.inputPolicy.payment_window_max || 60);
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

  async preview(isCurrent = () => true, dueBySelection = null) {
    const box = document.getElementById("duePreview");
    if (!box) return;
    const form = document.getElementById("runPlanForm");
    const read = () => dueBySelection || this.planSelection(form);
    const selection = read();
    const basis = JSON.stringify(selection);
    if (!selection.run_date || selection.window_days === "" || (form && !form.checkValidity())) return;
    const request = this.dueRequest = {};
    this.dueBasis = null;
    const current = () => box.isConnected && this.dueRequest === request && isCurrent() && basis === JSON.stringify(read());
    if (!box.firstElementChild) box.innerHTML = UI.loadingState(4, "Loading what is due");
    this.stepSend(false);
    try {
      const query = new URLSearchParams({ on: selection.run_date, window: selection.window_days, include_later: "true" });
      const data = await API.getJSON(`/api/payment-runs/due?${query}`);
      if (!current()) return;
      const includeAdvances = selection.include_advances;
      const through = dueBySelection ? businessDate(Number(selection.window_days), selection.run_date) : "";
      const due = (data.due || []).filter((row) => !through || row.kind === "invoice" && row.pay_by <= through);
      const selected = due.filter((row) => includeAdvances || row.kind !== "advance");
      const leftOut = includeAdvances ? [] : due.filter((row) => row.kind === "advance");
      const held = data.held || [];
      if (held.length) await ReconciliationView.loadVendors();
      if (!current()) return;
      const groups = [
        { key: "due", label: "Due", count: selected.length, active: true },
        { key: "msme", label: "Small suppliers", count: selected.filter((row) => row.msme).length },
        { key: "discount", label: "Early discounts", count: selected.filter((row) => Number(row.discount)).length },
        { key: "held", label: "On hold", count: held.length },
      ];
      const overdue = selected.filter((row) => row.pay_by && row.pay_by < selection.run_date);
      const discounts = selected.filter((row) => Number(row.discount));
      box.innerHTML = (due.length || held.length ? UI.kpiRow([
        { label: "Overdue", value: this.dueMoney(overdue, "net"), sub: this.previewCounts(overdue), tone: "red" },
        { label: "Due in this window", value: this.dueMoney(selected, "net"), sub: this.previewCounts(selected), tone: "amber" },
        { label: "Discounts available", value: this.dueMoney(discounts, "discount"), sub: this.previewCounts(discounts), tone: "teal" },
        { label: "On hold", value: this.dueMoney(held, "amount"), sub: plural(held.length, "invoice"), tone: "blue" },
      ], "Payment position") : "") + `<div class="${selected.length ? "doc-layout " : ""}u-mt-3">
        <div class="doc-main"><div data-due-results></div>${leftOut.length ? this.notSelectedBand(leftOut) : ""}</div>
        ${selected.length ? `<aside class="doc-side u-stack">${this.selectedSummary(selected)}${this.dueRecommendations(overdue, discounts)}</aside>` : ""}
        </div><div data-due-record></div>`;
      const results = box.querySelector("[data-due-results]");
      const later = data.later;
      const laterQuery = later && new URLSearchParams({ on: selection.run_date, window: later.window_days });
      if (laterQuery && !includeAdvances) laterQuery.set("advances", "off");
      const emptyDue = laterQuery ? `Nothing due in the next ${plural(selection.window_days, "day")} ·
        ${plural(later.count, "invoice")} due later: ${later.count === 1
          ? `${this.esc(later.supplier)} ${UI.money(later.total, true)} on ${UI.date(later.first_due_date)}`
          : `${UI.money(later.total, true)} total, first due on ${UI.date(later.first_due_date)}`} ·
        <a href="#/payments/due?${laterQuery}">Show all due</a>` : "Nothing due in this window.";
      const draw = (key) => {
        const shown = selected.filter((row) => key === "due" || key === "msme" && row.msme || key === "discount" && Number(row.discount));
        const chips = UI.filterChips({ label: "Filter payments", items: groups.map((item) => ({ ...item, active: item.key === key })) });
        const records = key === "held" ? held : shown;
        results.innerHTML = records.length ? (key === "held" ? this.heldBand(held, chips) : this.selectedBand(shown, chips)) :
          chips + `<p class="cell-muted u-mt-2" role="status">${key === "due" ? emptyDue :
            key === "held" ? "No payments on hold." : "Nothing due in this view."}</p>`;
        const table = results.querySelector("[data-due-list]");
        const record = box.querySelector("[data-due-record]");
        if (table) UI.bindTable(table, { onOpen: (index, opener) => this.dueDetails(record, shown[Number(index)], opener) });
        const heldTable = results.querySelector("[data-held-payments]");
        if (heldTable) UI.bindTable(heldTable, { onOpen: (index, opener) => this.heldDetails(record, held[Number(index)], opener) });
        UI.enhanceTables(results);
      };
      draw("due");
      UI.bindFilterChips(results, (key) => {
        draw(key);
        results.querySelector(`[data-filter-key="${key}"]`)?.focus();
      });
      this.dueBasis = basis;
      this.stepSend(true);
      const button = document.getElementById("planRun");
      if (button && selected.length) button.textContent = `Propose run · ${selected.length}`;
    } catch (error) {
      if (!current()) return;
      box.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "what is due" })
        : UI.errorState({ title: "What is due could not load", text: "Reload the page; if it still fails, tell your administrator." });
    }
  },

  dueRecommendations(overdue, discounts) {
    const notes = [
      ...overdue.filter((row) => row.msme).slice(0, 3).map((row) =>
        `${row.supplier} has ${UI.wholeMoney(row.net)} due on ${UI.date(row.pay_by)}. Review it in this run.`),
      ...discounts.slice(0, 3).map((row) =>
        `${row.supplier} offers a ${UI.wholeMoney(row.discount)} discount${row.discount_until ? ` if paid by ${UI.date(row.discount_until)}` : ""}.`),
    ];
    return notes.length ? UI.insight({ summary: notes[0], details: notes.slice(1).map((note) => `<p>${this.esc(note)}</p>`).join(""),
      recommendation: true }) : "";
  },

  // ------------------------------------------------------------------ tab: runs

  runNext(status, approver, awaitingReview, returned = 0) {
    if (awaitingReview) return "Finance reviews the run";
    if (returned && ["file_generated", "paid"].includes(status)) return "Pay the returned payment again";
    if (status === "proposed") return approver ? `Waiting for ${approver} to approve` : "Waiting for approval";
    return ({ approved: "Make bank file", file_generated: "Reconcile payments" })[status] || "—";
  },

  /** Payments of a run the bank sent back (the list carries a count, the run its payments). */
  returnedCount(run) {
    return run.returned ?? (run.payments || []).filter((payment) => ["failed", "reversed"].includes(payment.status)).length;
  },

  /** The word comes from the API (`shown`: derived from the run's payments); the counts go under it. */
  runStatus(run) {
    if (run.awaiting_review) return UI.pill("Waiting for Finance review", "waiting");
    if (run.shown) return this.status(run.shown.status);
    return this.returnedCount(run) && ["file_generated", "paid"].includes(run.status)
      ? UI.pill("Payment returned", "blocked") : this.status(run.status);
  },

  runStatusNote(run) {
    return run.shown?.note ? `<div class="cell-muted">${this.esc(run.shown.note)}</div>` : "";
  },

  async listRuns(filter = "") {
    const body = document.getElementById("paymentBody");
    if (!body) return;
    const filters = [["all", "All"], ["open", "Open"], ["review", "Finance review"], ["proposed", "Waiting for approval"], ["approved", "Approved"], ["finished", "Run history"]];
    const initial = filters.some(([key]) => key === filter) ? filter : "all";
    body.innerHTML = `<form class="filter-bar" data-run-filters>
      <input type="hidden" name="status" value="${initial}">
      <label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search runs</span>
        <input type="search" name="search" id="listSearch" placeholder="Run number"></label>
      <label class="check-field"><input type="checkbox" name="mine"> Mine</label>
      </form><div data-run-advance></div><div data-run-layout><div class="doc-main u-stack">
        <div data-run-chips></div><div id="tableWrap">${UI.loadingState(4, "Loading payment runs")}</div><div data-run-preview></div>
        </div><aside class="doc-side u-stack" data-run-side hidden></aside></div>`;
    const wrap = body.querySelector("#tableWrap");
    this.wireNewAdvance(body);
    try {
      let [rows, mine] = await Promise.all([
        API.getJSON("/api/payment-runs"),
        API.getJSON("/api/payment-runs?mine=true").catch(() => []),
      ]);
      if (!wrap.isConnected) return;
      const side = body.querySelector("[data-run-side]");
      void this.runSideCards(side, rows);
      const form = body.querySelector("[data-run-filters]");
      form.elements.mine.checked = Router.context?.params?.mine === "true";
      form.elements.search.value = Router.context?.params?.search || "";
      const update = async () => {
        [rows, mine] = await Promise.all([API.getJSON("/api/payment-runs"), API.getJSON("/api/payment-runs?mine=true").catch(() => [])]);
        if (wrap.isConnected) {
          render(Object.fromEntries(new FormData(form)));
          void this.runSideCards(side, rows);
        }
      };
      const render = ({ status, search, mine: onlyMine }) => {
        const owners = new Map(mine.map((row) => [row.id, row.owner]));
        const filterRows = (key) => rows.filter((row) => (!onlyMine || owners.has(row.id) || (row.awaiting_review && this.canPropose())) && (key === "all" ||
          (key === "finished" ? ["paid", "cancelled", "file_generated"].includes(row.status)
            : key === "open" ? !["paid", "cancelled"].includes(row.status)
              : key === "review" ? row.awaiting_review : row.status === key && !row.awaiting_review)));
        const shown = filterRows(status);
        const chips = body.querySelector("[data-run-chips]");
        chips.innerHTML = UI.filterChips({ label: "Payment run status", items: filters.map(([key, label]) =>
          ({ key, label, count: filterRows(key).length, active: key === status })) });
        wrap.innerHTML = shown.length ? UI.dataTable({
          label: "Payment runs", open: true, empty: "No payment runs", minWidth: 670,
          columns: [{ key: "run", label: "Run", width: 186 }, { key: "date", label: "Pay date", width: 112 },
            { key: "payments", label: "Payments", numeric: true, width: 96 }, { key: "total", label: "Amount", numeric: true, width: 112 },
            { key: "status", label: "Status" }, { key: "actions", label: "Actions", sort: false }],
          rows: shown.map((row) => ({
            key: row.id, values: { date: row.run_date, total: row.total },
            cells: { run: UI.recordButton(row.id) + `<div class="cell-muted">${row.approved_at ? "Approved " + UI.date(row.approved_at)
                : row.created_at ? (row.automatic ? "Proposed automatically " : "Proposed ") + UI.date(row.created_at) : ""}</div>`,
              date: UI.date(row.run_date), payments: this.esc(row.payments ?? "—"),
              total: UI.wholeMoney(row.total), status: this.runStatus(row) + this.runStatusNote(row) + (["proposed", "approved", "file_generated"].includes(row.status)
                ? `<div class="cell-muted">${this.esc(this.runNext(row.status, row.next_approver || owners.get(row.id), row.awaiting_review, this.returnedCount(row)))}</div>` : "")
                + (row.status === "file_generated" ? `<div class="cell-muted">${row.bank_matched} of ${row.payments} in the bank statement</div>` : ""),
              actions: this.canPropose() && row.status === "approved"
                ? `<button type="button" class="btn btn-sm" data-file-run="${this.esc(row.id)}">Make bank file</button>`
                : `<a class="btn btn-sm" href="${this.runHref(row.id)}">${row.status === "file_generated" && !this.returnedCount(row) ? "Reconcile payments" : this.returnedCount(row) ? "Review returned payment" : "Open run"}</a>` },
          })),
        }) : '<p class="cell-muted" role="status">No payment runs in this view.</p>';
        if (shown.length) UI.bindTable(wrap, { onOpen: (id, opener) => {
          const row = shown.find((entry) => entry.id === id);
          if (row) this.previewRun(body.querySelector("[data-run-preview]"), row, opener, update);
        } }).search(search);
        wrap.querySelectorAll("[data-file-run]").forEach((button) => {
          button.onclick = () => UI.confirmInline(button, {
            question: `Make bank file for ${button.dataset.fileRun}?`, yesLabel: "Make bank file",
            onYes: async () => {
              const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(button.dataset.fileRun)}/file`, {});
              if (!res.ok) throw new Error(FinKit.errorText(res, "The file was not made."));
              UI.actionToast({ number: button.dataset.fileRun, outcome: "bank file ready",
                next: { message: "Finance can download the file" }, href: this.runHref(button.dataset.fileRun) });
              try { await update(); } catch { UI.toast("The list could not refresh. Reload to see the bank file status.", "warning"); }
            },
          });
        });
      };
      render(Object.fromEntries(new FormData(form)));
      UI.bindFilterChips(body.querySelector("[data-run-chips]"), (key) => {
        form.elements.status.value = key;
        form.dispatchEvent(new Event("change", { bubbles: true }));
      });
      UI.bindFilters(form, { onChange: (values) => {
        Router.rememberFilters({ filter: values.status === "all" ? null : values.status, search: values.search || null, mine: values.mine ? "true" : null });
        render(values);
      } });
    } catch {
      if (wrap.isConnected) wrap.innerHTML = UI.errorState({ title: "Payment runs could not load" });
    }
  },

  wireNewAdvance(body) {
    const opener = document.getElementById("openRunAdvance");
    if (!opener) return;
    const host = body.querySelector("[data-run-advance]");
    host.innerHTML = `<details class="card card-body"><summary>New advance</summary><form class="form-grid u-mt-2">
      <label>Purchase order number<input name="order" required></label>
      <label>Advance percentage<input name="pct" inputmode="decimal" pattern="[0-9]+([.][0-9]+)?"></label>
      <label>Reason<input name="reason" required></label>
      ${UI.formActions({ primary: '<button type="submit" class="btn btn-primary">Request advance</button>' })}
      <p role="status"></p></form></details>`;
    const details = host.querySelector("details");
    const form = details.querySelector("form");
    opener.onclick = () => { details.open = true; form.elements.order.focus(); };
    form.onsubmit = (event) => {
      event.preventDefault();
      const button = form.querySelector("button[type=submit]");
      const note = form.querySelector("[role=status]");
      void this.guarded(button, note, async () => {
        const order = form.elements.order.value.trim();
        const response = await API.postJSON(`/api/purchase-orders/${encodeURIComponent(order)}/advance`, {
          pct: form.elements.pct.value || null, reason: form.elements.reason.value.trim(),
        });
        if (!response.ok) { note.textContent = FinKit.errorText(response, "The advance was not requested."); return; }
        form.reset();
        UI.actionToast({ number: order, outcome: "advance requested", next: { message: "Waiting for approval" },
          href: "#/payments/advances" });
      });
    };
  },

  async runSideCards(host, runs) {
    const request = {};
    host.runSideRequest = request;
    const [advances, tds] = await Promise.allSettled([API.getJSON("/api/advances"), API.getJSON("/api/tds/monthly")]);
    if (!host.isConnected || host.runSideRequest !== request) return;
    const open = advances.status === "fulfilled" ? advances.value.filter((row) =>
      !["rejected", "recovered", "used", "cancelled"].includes(row.status)) : [];
    const tax = tds.status === "fulfilled" ? tds.value : null;
    const inBank = runs.find((run) => run.status === "file_generated" && run.bank_matched < run.payments);
    host.innerHTML = (open.length ? UI.card({ title: "Advances", actions: '<a href="#/payments/advances">All advances</a>',
      body: UI.facts(open.slice(0, 3).map((row) =>
        [`${row.supplier || row.po_no} · ${row.po_no}`, UI.wholeMoney(row.unused ?? row.gross)])) }) : "")
      + (tax?.sections.length ? UI.card({ title: `Tax at source · ${UI.month(tax.month)}`,
        body: UI.facts([
          ...tax.sections.map((row) => [`${row.section_code || row.section} · ${formatQty(row.rate)}%`, UI.wholeMoney(row.amount)]),
          ["Confirmed deductions", UI.wholeMoney(tax.total)],
        ]) + '<button type="button" class="btn btn-sm" data-challan-download>Download challan data</button>' }) : "")
      + (inBank ? UI.insight({ summary: `${inBank.bank_matched} of ${inBank.payments} payments from ${inBank.id} are matched to the bank statement.` })
        : "");
    host.hidden = !host.firstElementChild;
    host.closest("[data-run-layout]").classList.toggle("doc-layout", !host.hidden);
    host.querySelector("[data-challan-download]")?.addEventListener("click", async () => {
      try {
        const response = await Auth.fetch("/api/tds/monthly?download=true");
        if (!response.ok) throw new Error();
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement("a");
        link.href = url;
        link.download = `tds-${tax.month}.csv`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } catch {
        UI.toast("Challan data could not download.", "warning");
      }
    });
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
          if (bank && !bank.verified) pending.push({ supplier, account_mask: bank.account, account_id: bank.id, ifsc: bank.ifsc });
          return pending.map((row) => ({
            ...row, currentBank: bank?.verified ? bank : null, methods: profile.value?.bank_methods || [],
            contactPhone: profile.value?.fields?.phone,
          }));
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
          { key: "date", label: "Submitted" }, { key: "status", label: "Status" }, { key: "review", label: "Actions", sort: false }],
        rows: rows.map((row) => ({
          key: keyOf(row), values: { date: row.submitted_at },
          cells: { supplier: UI.recordButton(row.supplier.name, row.supplier.id), account: this.esc(row.account_mask || "—"),
            date: UI.date(row.submitted_at), status: UI.statusChip("Pending verification", "waiting"),
            review: `<a class="btn btn-sm" href="#/payments/bank-verification/${encodeURIComponent(keyOf(row))}">Review change</a>` },
        })),
      });
      const open = async (key, opener) => {
        const row = rows.find((entry) => keyOf(entry) === key);
        if (!row) return;
        const href = `#/payments/bank-verification/${encodeURIComponent(key)}`;
        if (row.candidate_id) {
          try {
            row.review = await API.getJSON(this.bankReviewPath(row));
          } catch {
            if (host.isConnected) host.innerHTML = UI.errorState({ title: "This bank change could not load" });
            return;
          }
          if (!host.isConnected) return;
        }
        const options = this.bankReview(row);
        if (id) {
          container.querySelector("[data-bank-queue]").hidden = true;
          container.querySelector("#listSearch").closest("label").hidden = true;
          const record = container.querySelector("[data-bank-record]");
          record.innerHTML = UI.backLink("#/payments/bank-verification", "Bank verification")
            + UI.objectHeader(options) + `<div class="doc-layout"><div class="doc-main u-stack">${options.items}${options.body}${options.footer}</div>
              <div class="doc-side u-stack">${options.insight}${UI.card({ title: "Activity", body: options.activity.length ? UI.timeline(options.activity) : UI.recordEmpty("No activity recorded.") })}</div></div>`;
          this.wireBankReview(record, row, container);
        } else {
          const panel = UI.openPreview(container.querySelector("[data-bank-record]"), { ...options, href }, { opener });
          this.wireBankReview(panel, row, container);
        }
      };
      const table = UI.bindTable(host, { onOpen: open });
      UI.bindSearch(container.querySelector("#listSearch"), table.search);
      if (id) {
        let selected = id;
        try { selected = decodeURIComponent(id); } catch { /* An invalid link has no match. */ }
        const row = rows.find((entry) => keyOf(entry) === selected) || rows.find((entry) => entry.supplier.id === selected);
        if (row) await open(keyOf(row));
        else host.innerHTML = UI.backLink("#/payments/bank-verification", "Bank verification")
          + UI.emptyState({ title: "No bank change is waiting for this supplier", compact: true });
      }
    } catch (error) {
      if (host.isConnected) host.innerHTML = error.status === 403
        ? UI.noAccess({ what: "bank verification" }) : UI.errorState({ title: "Bank changes could not load" });
    }
  },

  bankReviewPath(row) {
    return `/api/vendors/${encodeURIComponent(row.supplier.id)}/bank-review/${row.candidate_id}`;
  },

  bankReview(row, { rejectInMore = false } = {}) {
    const candidate = row.candidate_id;
    const canReview = !candidate || row.review?.can_review && row.review?.status === "pending";
    const callback = row.review?.callback;
    const methods = row.review?.methods?.length ? row.review.methods : row.methods;
    const form = canReview && methods.length ? `<form class="form-grid" data-verify-account>
      ${candidate ? `<label>Spoke to<input name="spoke_to" maxlength="160" autocomplete="off"></label>
        <label class="check-field"><input type="checkbox" name="confirmed"> They confirmed the new account ending
          ${this.esc((row.account_mask || "").slice(-4))}</label>
        <div class="btn-row"><button type="button" class="btn" data-bank-code disabled>Verify with one-time code</button></div>
        <label>Account number on the proof<input name="confirmed_account_no" inputmode="numeric" autocomplete="off" required></label>
        <label>One-time code<input name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" disabled required></label>` : ""}
      <label>Verification method<select name="method" required><option value="">Choose a method</option>
        ${methods.map((method) => `<option value="${this.esc(method)}">${this.esc(UI.sentenceCase(String(method).replaceAll("_", " ")))}</option>`).join("")}</select></label>
      <label>Proof of account<input type="file" name="proof" accept=".pdf,.png,.jpg,.jpeg"${row.evidence_id ? "" : " required"}></label>
      ${UI.formActions({ primary: `<button type="submit" class="btn btn-primary"${candidate ? " disabled" : ""}>Verify and make live</button>` })}
      <div data-bank-result role="status"></div>
    </form>` : UI.recordEmpty("Verification options are unavailable.");
    const reject = candidate && canReview ? `<div data-bank-reject-box${rejectInMore ? " hidden" : ""}><details class="card card-body"><summary>Reject change</summary>
      <form class="form-grid u-mt-2" data-bank-reject><label>Rejection reason<input name="reason" required maxlength="500"></label>
        <button type="submit" class="btn btn-danger">Reject change</button><div role="status"></div>
      </form></details></div>` : "";
    const documentCheck = candidate && canReview && row.evidence_id && Auth.can("supplier.verify_bank")
      ? '<button type="button" class="btn btn-sm" data-doc-check>Check the document</button><div data-doc-check-result role="status"></div>' : "";
    const current = row.currentBank;
    const accounts = `<div class="card-grid">
      ${UI.card({ title: "Current account", body: current
        ? UI.facts([["Account", this.esc(current.account)], ["IFSC", this.esc(current.ifsc || "")],
          ["Verified on", current.verified_at ? UI.date(current.verified_at) : ""]])
        : UI.recordEmpty("No verified account on file.") })}
      ${UI.card({ title: "Account to verify", body: UI.facts([
        ["Account", this.esc(row.account_mask || "—")], ["IFSC", this.esc(row.review?.ifsc || row.ifsc || "")],
        ["Channel", this.esc(row.review?.channel === "portal" ? "Supplier portal" : row.review?.channel || "")],
        ["Reason for change", this.esc(row.review?.reason || "")],
      ]) })}
      </div>`;
    const proof = row.evidence_id
      ? `<button type="button" class="btn btn-sm" data-finance-file="${this.esc(row.evidence_id)}" data-filename="bank-proof">Download submitted proof</button>`
      : UI.recordEmpty("No proof attached.");
    return {
      id: "bank-verification-preview", title: row.supplier.name,
      status: UI.statusChip("Pending verification", "waiting"), owner: "Finance",
      nextStep: "Check the proof and verify the account",
      facets: [["Submitted", row.submitted_at ? UI.date(row.submitted_at) : ""],
        ["Number to call", this.esc(row.contactPhone || "")]],
      items: accounts, body: UI.card({ title: "Checks", body: UI.facts([
        ["Proof of account", proof],
        ["Document check", documentCheck],
        ["Call-back to the number on file", callback ? UI.statusChip("Done", "approved", { act: false })
          : UI.statusChip("Call the supplier", "waiting")],
      ]) }) + UI.card({ title: "Payments held for bank verification",
        body: row.review?.held?.length ? UI.facts(row.review.held.map((invoice) =>
          [`${invoice.id} · Due ${UI.date(invoice.due_date)}`, UI.money(invoice.amount, true)]))
          : UI.recordEmpty("None") }),
      insight: UI.insight({ summary: "Call the supplier using the number already on file before verifying the account.", recommendation: true }),
      activity: [
        ...(current?.verified_at ? [{ title: "Current account verified", date: current.verified_at }] : []),
        ...(row.submitted_at ? [{ title: "Bank details submitted", date: row.submitted_at }] : []),
        ...(callback ? [{ title: "Call-back recorded", date: callback.at, detail: callback.spoke_to }] : []),
      ],
      footer: UI.card({ title: candidate ? "Record the call-back and verify" : "Verify bank account", body: form }) + reject,
    };
  },

  /** Finance's reading of a pending change against its document: the account and IFSC are on it or not, and the name's verdict. */
  documentCheckHtml(result) {
    const yes = (found) => (found ? "Yes" : "No");
    const verdict = FinKit.nameVerdict(result.name_check);
    const word = { match: "Match", partial: "Partial", mismatch: "Mismatch" }[result.name_check?.verdict] || "Not found";
    const facts = UI.facets([["Account on document", yes(result.account_on_document)], ["IFSC on document", yes(result.ifsc_on_document)],
      ["Name", this.esc(word)], ["Compared with", this.esc(verdict.against)]]);
    const clean = result.account_on_document && result.ifsc_on_document && result.name_check?.verdict === "match";
    return clean ? facts : UI.callout("warning", "The document does not fully agree", facts);
  },

  wireBankReview(host, row, container, { href = "#/payments/bank-verification", reload = () => this.bankVerification(container) } = {}) {
    FinanceDisplay.bindDownloads(host, href);
    const done = async (outcome) => {
      UI.actionToast({ outcome, detail: row.supplier.name, next: { message: "Bank verification queue updated" }, href });
      UI.moveToasts(host);
      if (host.tagName === "DIALOG") host.querySelector("[data-close-panel]").click();
      if (location.hash !== href) location.hash = href;
      else await reload();
    };
    const reject = host.querySelector("[data-bank-reject]");
    if (reject) reject.onsubmit = (event) => {
      event.preventDefault();
      const submit = reject.querySelector("button[type=submit]");
      void this.guarded(submit, reject.querySelector("[role=status]"), async () => {
        const response = await API.postJSON(this.bankReviewPath(row) + "/reject", { reason: reject.elements.reason.value.trim() });
        if (!response.ok) {
          reject.querySelector("[role=status]").textContent = FinKit.errorText(response, "The bank change could not be rejected.");
          return;
        }
        await done("Bank change rejected");
      });
    };
    const check = host.querySelector("[data-doc-check]");
    if (check) check.onclick = () => {
      const out = host.querySelector("[data-doc-check-result]");
      void this.guarded(check, out, async () => {
        const response = await API.postJSON(`/api/suppliers/${encodeURIComponent(row.supplier.id)}/bank-candidates/${row.candidate_id}/document-check`, {});
        out.innerHTML = response.ok ? this.documentCheckHtml(response.data)
          : `<span class="field-error">${this.esc(FinKit.errorText(response, "The document could not be checked."))}</span>`;
      });
    };
    const form = host.querySelector("[data-verify-account]");
    if (!form) return;
    const note = form.querySelector("[data-bank-result]");
    const button = form.querySelector("button[type=submit]");
    const codeButton = form.querySelector("[data-bank-code]");
    if (codeButton) {
      const update = () => { codeButton.disabled = !form.elements.confirmed.checked || !form.elements.spoke_to.value.trim(); };
      form.addEventListener("input", update);
      update();
      codeButton.onclick = () => this.guarded(codeButton, note, async () => {
        const response = await API.postJSON(this.bankReviewPath(row) + "/code", {
          spoke_to: form.elements.spoke_to.value.trim(), confirmed: form.elements.confirmed.checked,
        });
        if (!response.ok) { note.textContent = FinKit.errorText(response, "The code could not be sent."); return; }
        note.textContent = "Call-back recorded. Check your email for the one-time code.";
        form.elements.code.disabled = button.disabled = false;
        form.elements.code.focus();
      });
    }
    form.onsubmit = (event) => {
      event.preventDefault();
      const proof = form.elements.proof;
      const file = proof.files[0];
      const data = new FormData();
      data.append("method", form.elements.method.value);
      if (file) data.append("file", file);
      if (row.candidate_id) {
        data.append("code", form.elements.code.value.trim());
        data.append("confirmed_account_no", form.elements.confirmed_account_no.value.trim());
      }
      const code = encodeURIComponent(row.supplier.id);
      const path = row.candidate_id ? this.bankReviewPath(row) + "/verify"
        : `/api/vendors/${code}/bank/${row.account_id}/verify`;
      UI.confirmInline(button, {
        question: `Verify the bank account for ${row.supplier.name}?`, yesLabel: "Verify account",
        onYes: async () => {
          const response = await API.upload(path, data, { inputs: [proof], success: false });
          if (!response.ok) throw new Error(FinKit.errorText(response, "The account could not be verified."));
          await done("Bank account verified");
        },
      });
      note.textContent = "";
    };
  },

  // ------------------------------------------------------------------ tab: tax at source to confirm

  /**
   * What a tax row is for, in plain words: the table's own "nature of payment" cut at its first aside ("Purchase of goods by
   * buyer with turnover > Rs 10 cr" becomes "Purchase of goods"). The words come from the tax section reference data
   * (`row.nature`); a row without them reads as its code alone.
   */
  plainNature(nature) {
    return String(nature || "").split(/\s+\(|;|\s+by\s+|\s+incl\./i)[0].trim();
  },
  natureCell(row) {
    const plain = this.plainNature(row.nature);
    const legal = [row.nature, row.section ? `Section ${row.section}` : "", `${formatQty(row.rate)}%`].filter(Boolean).join(" · ");
    return UI.tableText(plain ? `${plain} · ${row.section_code}` : row.section_code || "—", "", legal);
  },
  /** Where the section came from: the item category is a rule's answer; the supplier's default always needs a person. */
  sectionFrom(row) {
    if (row.from_category === true) return UI.tableText("Item category", "", "The item category names this section");
    if (row.from_category === false) return UI.tableText("Supplier's default", "", "The item has no section; the supplier record names it, so a person confirms it");
    return "—";
  },

  // ------------------------------------------------------------------ tab: tax at source to confirm

  async tds(container, body = document.getElementById("paymentBody")) {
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
      const refresh = () => FinancePayments.page(container, { view: "tds" });
      let query = "";
      body.innerHTML = `<form id="tdsForm"><div data-tds-bar></div><div class="card" data-tds-table></div><div id="tdsNote" class="field-error text-sm" role="status"></div></form><div data-tds-preview></div>`;
      const bar = body.querySelector("[data-tds-bar]");
      const host = body.querySelector("[data-tds-table]");
      const form = body.querySelector("#tdsForm");
      let table;
      const draw = () => {
        const lower = query.toLowerCase();
        const shown = rows.filter((row) => !lower || [row.invoice, row.supplier, row.invoice_no].join(" ").toLowerCase().includes(lower));
        host.innerHTML = FinKit.table({
          label: "Tax at source to confirm", select: rows.length > 0, open: true, worklist: true, emptyText: "No tax at source waits for you.",
          columns: [{ key: "invoice", label: "Invoice no.", type: "doc" }, { key: "supplier", label: this.supplierWord() },
            { key: "section", label: "Nature of payment", width: 190 }, { key: "from", label: "Section from", type: "person" },
            { key: "base", label: "Taxable", type: "money" }, { key: "amount", label: "Tax", type: "money" }, UI.nextStepColumn()],
          rows: shown.map((row) => ({
            key: row.id, values: { base: row.base, rate: row.rate, amount: row.amount }, selectable: row.from_category !== false,
            cells: { supplier: UI.recordButton(row.supplier || "Supplier"),
              invoice: `<span title="Supplier's invoice ${this.esc(row.invoice_no || "")}">${this.invoiceLink(row.invoice)}</span>`,
              section: this.natureCell(row), from: this.sectionFrom(row),
              base: UI.listMoney(row.base), amount: UI.listMoney(row.amount),
              actions: UI.nextStep(row.from_category === false ? "Review" : "Confirm", { data: { rowOpen: "" } }) },
          })),
          foot: shown.length ? { supplier: "Total", base: FinKit.totalMoney(shown.map((row) => row.base)), amount: FinKit.totalMoney(shown.map((row) => row.amount)) } : null,
        });
        table = UI.bindTable(host, {
          onSelection: (ids) => {
            const confirm = bar.querySelector("[data-tds-confirm]");
            if (confirm) { confirm.disabled = !ids.length; confirm.textContent = `Confirm selected${ids.length ? ` (${ids.length})` : ""}`; }
          },
          onOpen: (key, opener) => {
            const row = rows.find((entry) => String(entry.id) === key);
            if (row) this.previewTax(body.querySelector("[data-tds-preview]"), row, opener, container);
          },
        });
        UI.enhanceTables(host);
      };
      bar.innerHTML = FinKit.listToolbar({
        chips: UI.filterChips({ label: "Tax at source views", items: [{ key: "confirm", label: "To confirm", count: rows.length, active: true }] }),
        extra: rows.length ? '<button type="submit" class="btn btn-sm" data-tds-confirm disabled>Confirm selected</button>' : "",
        search: `<label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search tax at source</span>
          <input type="search" placeholder="Invoice or supplier" data-tds-search></label>`,
      });
      UI.bindSearch(bar.querySelector("[data-tds-search]"), (value) => { query = value; draw(); });
      draw();
      // the rows that are fine are confirmed together, as the tax table worked them out; a changed section is made in the side panel
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const ids = table.selected().map(Number);
        const note = document.getElementById("tdsNote");
        if (!ids.length) { note.textContent = "Select at least one tax row."; return; }
        await this.confirmTax(form.querySelector("[data-tds-confirm]"), note, ids, "", "", refresh);
      });
    } catch { if (document.body.contains(body)) body.innerHTML = UI.errorState({ title: "Tax rows could not load", text: "Reload the page; if it still fails, tell your administrator." }); }
  },

  /** The side panel of one tax row (grouped layout): who and how much, the section picked and why, this year with the
   * supplier, the tax on the invoice, and "Change section" folded. The tax is worked out from the tax table, never typed. */
  previewTax(host, row, opener, container) {
    const esc = this.esc;
    const code = row.section_code || "";
    const plain = this.plainNature(row.nature);
    const rate = `${formatQty(row.rate)}%`;
    const supplier = row.supplier || "the supplier";
    const hasLimit = row.threshold != null && row.year_total != null;
    const share = hasLimit ? FinKit.share(row.year_total, row.threshold) : null;
    const zero = !Number(row.amount);
    const why = zero ? (hasLimit && FinKit.sumMoney([row.year_total, "-" + row.threshold]).startsWith("-") ? "below the yearly limit" : "nothing to hold back")
      : `${rate} of ${UI.money(row.base, true)}`;
    const groups = [
      { label: "Section picked", html: UI.panelRows([
        ["Nature of payment", `<span title="${esc([row.nature, row.section].filter(Boolean).join(" · "))}">${esc(plain ? `${plain} · ${code}` : code || "—")}</span>`],
        ["Picked from", row.from_category === true ? "Item category" : row.from_category === false ? "Supplier's default" : "—",
          row.from_category === false ? `the item has no section; the supplier record names ${code}` : ""],
        ["Rate", esc(row.threshold != null ? `${rate} a year above ${UI.money(row.threshold, true)}` : rate)],
      ]) },
      hasLimit ? { label: `This year with ${supplier}`, html: UI.panelValue(esc(`${UI.money(row.year_total, true)} of ${UI.money(row.threshold, true)}`),
        { share, shareLabel: `${share}% of the yearly limit`, note: `${share}% of the yearly limit · this invoice included` }) } : null,
      { label: "Tax on this invoice", html: `<div title="${esc(row.words || "")}">` + UI.panelValue(`${esc(UI.money(row.amount, true))}<span class="sp-muted"> · ${esc(why)}</span>`) + "</div>" },
    ].filter(Boolean);
    const choose = `<label class="field">Change the section to<select name="section"><option value="">Keep ${esc(code)}</option></select>
        <span class="help">The tax is worked out again from the table row of the new section</span></label>
      <label class="field">Reason (needed to change)<textarea name="reason" rows="2" placeholder="Why this section fits"></textarea></label>`;
    const panel = UI.openPreview(host, {
      id: "tds-preview", title: row.supplier || "Tax at source",
      subtitle: `${UI.documentNumber(row.invoice)}${row.invoice_no ? ` · Supplier invoice ${esc(row.invoice_no)}` : ""}`,
      amount: row.invoice_taxable ?? row.base, amountNote: "taxable", status: UI.pill("To confirm", "waiting"),
      href: InvoicesView.canView() ? `#/invoices/${encodeURIComponent(row.invoice)}` : "",
      groups, change: { label: "Change section", html: choose }, form: "tds-form",
      footer: UI.panelButtons({ form: "tds-form", primary: `Confirm ${code}` }),
    }, { opener });
    const form = panel.querySelector("form");
    const primary = panel.querySelector("[data-panel-primary]");
    const note = panel.querySelector("[data-panel-notice]");
    const pick = form.elements.section;
    void API.getJSON("/api/tds/sections").then((list) => {
      for (const { code: value, nature } of list) {
        if (value !== code) pick.add(new Option(`${value}${nature ? ` · ${this.plainNature(nature)}` : ""}`, value));
      }
    }).catch(() => {});
    pick.addEventListener("change", () => { primary.textContent = pick.value ? `Change to ${pick.value}` : `Confirm ${code}`; });
    form.onsubmit = (event) => {
      event.preventDefault();
      note.textContent = "";
      this.confirmTax(primary, note, [Number(row.id)], pick.value, form.elements.reason.value.trim(), () => {
        panel.querySelector("[data-close-panel]").click();
        return FinancePayments.page(container, { view: "tds" });
      });
    };
  },

  async confirmTax(button, note, ids, section, reason, refresh) {
    if (section && !reason) { note.textContent = "Give a reason for changing the section."; return; }
    await this.guarded(button, note, async () => {
      const res = await API.postJSON("/api/tds/confirm", { ids, section_code: section || undefined, reason: reason || undefined });
      if (!res.ok) { note.textContent = FinKit.errorText(res, "The rows could not be confirmed."); return; }
      UI.actionToast({ outcome: `${plural(ids.length, "tax row")} confirmed`,
        next: { message: "Tax confirmed for payment planning" }, href: "#/payments/due" });
      await refresh();
    });
  },

  // ------------------------------------------------------------------ tab: advances

  async advances(container, id) {
    const body = document.getElementById("paymentBody");
    if (!body) return;
    body.innerHTML = UI.loadingState(3, "Loading advances");
    try {
      const rows = await API.getJSON("/api/advances");
      if (!body.isConnected) return;
      if (id) {
        const row = rows.find((entry) => String(entry.id) === String(id));
        const back = UI.backLink("#/payments/advances", "Advances");
        if (!row) {
          body.innerHTML = back + UI.emptyState({ title: "This advance is unavailable", compact: true });
          return;
        }
        const options = this.advanceOptions(row);
        body.innerHTML = back + UI.objectHeader(options) + `<div class="doc-layout"><div class="doc-main">
          ${UI.card({ title: "Advance details", body: options.items })}${options.footer}</div><div class="doc-side">${options.insight}
          ${UI.card({ title: "Activity", body: options.activity.length ? UI.timeline(options.activity) : UI.recordEmpty("No activity recorded.") })}</div></div>`;
        this.wireAdvanceActions(body, row, () => this.advances(container, id));
        return;
      }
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
        if (!row) return;
        const panel = UI.openPreview(body.querySelector("[data-advance-preview]"), this.advanceOptions(row), { opener });
        this.wireAdvanceActions(panel, row, () => this.advances(container));
      } });
      UI.enhanceTables(body);
    } catch { if (body.isConnected) body.innerHTML = UI.errorState({ title: "Advances could not load", text: "Reload the page to try again." }); }
  },

  advanceOptions(row) {
    const canRecover = Auth.can("advance.request") && ["paid", "in_run", "recovering"].includes(row.status) && row.unused != null;
    const canDecide = Auth.can("advance.approve") && row.status === "requested";
    const ref = this.esc(row.id);
    const owner = UI.person(row.approver, row.approver_name, "Finance");
    const reasons = row.reason || row.cancel_reason ? `<details class="more"><summary>Advance reasons</summary>
      ${UI.facts([["Request reason", this.esc(row.reason || "")], ["Outcome", this.esc(row.cancel_reason || "")]])}</details>` : "";
    return {
      id: "advance-preview", title: row.supplier || "Advance", number: row.po_no,
      status: this.status(row.status), amount: UI.money(row.gross, true), href: `#/payments/advances/${encodeURIComponent(row.id)}`,
      owner,
      nextStep: row.status === "requested" ? "Review advance request" : row.status === "approved" ? "Include in a payment run" : "",
      facets: [["Unused", UI.money(row.unused, true)], ["Taxable", UI.money(row.taxable, true)]],
      items: UI.facts([["Purchase order", InvoicesView.orderLink(row.po_no)], ["Advance", `${this.esc(formatQty(row.pct))}%`]]) + reasons,
      insight: row.rule ? UI.insight({
        summary: `Advance of ${UI.money(row.gross, true)} · ${owner}`,
        details: UI.facts([["Approval rule", this.esc(this.ruleText(row.rule))]]),
      }) : "",
      activity: [...(row.requested_at ? [{ title: "Advance requested", date: row.requested_at }] : []),
        ...(row.approved_at ? [{ title: "Advance approved", date: row.approved_at }] : [])],
      footer: (canDecide && row.proposal_id ? '<button type="button" class="btn btn-primary" data-approve-advance>Approve advance</button>' : "")
        + (canRecover ? `<button type="button" class="btn btn-primary" data-recover="${ref}">Recover</button>` : "")
        + (canDecide ? `<button type="button" class="btn btn-danger" data-reject-advance="${ref}">Reject</button>` : "")
        + (canRecover || canDecide ? `<div class="u-stack-sm" data-advance-editor="${ref}" hidden>
          <label>Reason<input data-adv-reason="${ref}" autocomplete="off"></label>
          ${UI.formActions({ primary: `<button type="button" class="btn" data-adv-confirm="${ref}">Confirm</button>` })}</div>` : "")
        + '<div id="advanceNote" class="field-error" role="status"></div>',
    };
  },

  /** Recover or reject from a reason typed on the page (never a browser prompt box). */
  wireAdvanceActions(body, row, refresh) {
    const note = body.querySelector("#advanceNote");
    const finish = async () => {
      if (body.tagName === "DIALOG") body.querySelector("[data-close-panel]").click();
      await refresh();
    };
    body.querySelector("[data-approve-advance]")?.addEventListener("click", (event) => {
      const button = event.currentTarget;
      UI.confirmInline(button, {
        question: `Approve the advance of ${UI.money(row.gross, true)} for ${row.supplier}?`, yesLabel: "Approve advance",
        onYes: async () => {
          const res = await API.postJSON(`/api/admin/proposals/${encodeURIComponent(row.proposal_id)}/approve`, {});
          if (!res.ok) throw new Error(FinKit.errorText(res, "The advance could not be approved."));
          UI.actionToast({ outcome: "Advance approved", number: row.po_no, next: { message: "Ready for payment planning" },
            href: `#/payments/advances/${encodeURIComponent(row.id)}` });
          await finish();
        },
      });
    });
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
      const reason = (editor.querySelector("[data-adv-reason]") || {}).value || "";
      if (!reason.trim()) { note.textContent = editor.dataset.mode === "recover" ? "Give the reason the advance is recovered." : "Give the reason the advance is rejected."; return; }
      const recover = editor.dataset.mode === "recover";
      await this.guarded(button, note, async () => {
        const res = await API.postJSON(`/api/advances/${encodeURIComponent(id)}/${recover ? "recover" : "reject"}`, { reason });
        if (!res.ok) { note.textContent = FinKit.errorText(res, recover ? "The advance was not recovered." : "The advance was not rejected."); return; }
        UI.actionToast({ outcome: recover ? "Debit note raised for recovery" : "Advance rejected",
          number: recover ? res.data.note : "", next: { message: recover ? "Recovery recorded against the advance" : "Removed from advance approval" },
          href: recover && InvoicesView.canView() && res.data.note ? `#/invoices/${encodeURIComponent(res.data.note)}` : "#/payments/advances" });
        await finish();
      });
    }));
  },

  // ------------------------------------------------------------------ tab: bank lines (the one queue; Reconciliation links here)

  async bankLines(container) {
    const body = container.querySelector("#paymentBody");
    if (body) await ReconciliationView.bank(body);
  },

  approvalControls(run) {
    return {
      code: run.needs_code ? '<button type="button" class="btn" id="sendCode"><i class="ti ti-mail" aria-hidden="true"></i>Email me a code</button>' : "",
      approve: '<button type="button" class="btn btn-primary" id="approveRun">Approve run</button>',
      fields: '<label class="field">Approval note (optional)<input id="approvalNote"></label>' + (run.needs_code ?
        '<label class="field">One-time code from your email<input id="code" inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="Six digits"></label>' : ""),
      reject: '<label class="field">Rejection reason<input id="rejectReason"></label><button type="button" class="btn btn-danger" id="rejectRun">Reject run</button>',
    };
  },

  async renderRun(container, id, payment) {
    const turn = Router.turn;
    container.innerHTML = `<div class="page-header">${UI.backLink("#/payments", this.pluralLabel("payment", "Payments"))}<h1>${this.docNo(id)}</h1></div>${UI.loadingState(4, "Loading payment run")}`;
    let run;
    try {
      run = await API.getJSON(`/api/payment-runs/${encodeURIComponent(id)}`);
    } catch (error) {
      if (!container.isConnected || turn !== Router.turn) return;
      container.innerHTML = `<div class="page-header">${UI.backLink("#/payments", this.pluralLabel("payment", "Payments"))}<h1>${this.docNo(id)}</h1></div>
        ${error && error.status === 403
          ? UI.noAccess({ what: "this payment run" })
          : UI.errorState({ title: "This payment run could not load", text: "It may not exist, or try again in a moment.", action: `<a class="btn" href="#/payments">Back to payments</a>` })}`;
      return;
    }
    if (!container.isConnected || turn !== Router.turn) return;
    this.drawRun(container, run, payment);
    AutopilotUI.mountRecord(container, "payment_run", run.id, { headingEvidence: false });
  },

  pendingApprover(run) {
    if (run.status !== "proposed") return "";
    const step = run.steps?.find((entry) => !entry.approved_at);
    return step ? UI.person(step.delegate || step.approver, step.name, "") : "";
  },

  runOwner(run) {
    if (run.automatic) return this.pendingApprover(run) || "Finance";
    return this.pendingApprover(run) || UI.person(run.proposed_by, "", "Finance");
  },

  runInsight(run) {
    const approver = this.runOwner(run);
    const amount = UI.wholeMoney(run.total);
    return run.rule ? UI.insight({
      summary: `${amount} · ${approver}`,
      details: UI.facts([["Approval rule", this.esc(this.ruleText(run.rule))],
        ["Approver", this.esc(approver)], ["Run amount", amount]]),
    }) : "";
  },

  /**
   * The controls of a payment run. `actions` is the old joined markup (the side panel); `parts` is the same buttons one by one,
   * in order, so the run page can show one primary and put the rest under More: {html, primary, code} (`code` is the
   * "Email me a code" button, which belongs beside the one-time code field).
   */
  runControls(run, { preview = true } = {}) {
    const parts = [];
    const fields = [];
    const reasons = [];
    // each part also carries its id, words and icon, so the run page can draw it as a More row
    const add = (html, flags = {}) => parts.push({ html, primary: html.includes("btn-primary"), ...flags });
    if (run.can_submit_review) {
      if (run.pending_tds_invoices.length && Auth.can("tds.confirm")) {
        add('<a class="btn btn-primary" href="#/payments/tds">Confirm tax at source</a>');
      } else if (!run.pending_tds_invoices.length) {
        add('<button type="button" class="btn btn-primary" id="submitRunReview">Send for approval</button>');
      }
    }
    if (run.can_approve) {
      const approval = this.approvalControls(run);
      add(approval.approve);
      if (approval.code) add(approval.code, { code: true });
      add('<button type="button" class="btn btn-danger" id="rejectRun">Reject run</button>', { id: "rejectRun", label: "Reject run", icon: "circle-x", danger: true });
      fields.push(approval.fields);
      reasons.push('<label class="field" data-reason-field="rejectRun">Rejection reason<input id="rejectReason"></label>');
    }
    if (run.can_file && this.canPropose()) parts.unshift({ html: '<button type="button" class="btn btn-primary" id="makeFile">Make bank file</button>', primary: true });
    if (run.has_file && Auth.can("payment.view")) {
      if (preview) add('<button type="button" class="btn" id="showFile">Show bank file</button>');
      add('<button type="button" class="btn" id="downloadFile">Download bank file</button>', { download: true, id: "downloadFile", label: "Download bank file", icon: "file-download" });
    }
    if (run.status === "file_generated" && !run.file_take_back && this.canPropose()) {
      add('<button type="button" class="btn" id="cancelFile">Take back bank file</button>', { id: "cancelFile", label: "Take back bank file", icon: "arrow-back-up" });
    }
    if (run.can_cancel && this.canPropose()) {
      reasons.push('<label class="field" data-reason-field="cancelRun">Cancellation reason<input id="cancelReason"></label>');
      add('<button type="button" class="btn btn-danger" id="cancelRun">Cancel run</button>', { id: "cancelRun", label: "Cancel run", icon: "circle-x", danger: true });
    }
    return { actions: parts.map((part) => part.html).join(""), parts, fields: [...fields, ...reasons].join(""),
      approvalFields: fields.join(""), reasons: reasons.join("") };
  },

  /**
   * The run page's header buttons: the one next step (Download bank file when nothing else is due) and the rest for More,
   * an icon each. Reject and Cancel are the red rows at the end: they only open the reason (`<id>Open`); the red button
   * that does it (`confirm`, keyed by id) sits beside the reason field.
   */
  runHeaderActions(controls, run = null) {
    const shown = controls.parts.filter((part) => !part.code);
    // the bank file is the next step only while it waits to go to the bank; a paid or cancelled run has no primary
    const fileNext = !run || (run.status === "file_generated" && !this.returnedCount(run));
    const primary = shown.find((part) => part.primary) || (fileNext ? shown.find((part) => part.download) : undefined);
    const style = (part) => (part === primary && !part.primary ? part.html.replace('class="btn"', 'class="btn btn-primary"') : part.html);
    const rest = shown.filter((part) => part !== primary);
    const row = (part) => !part.id ? part.html
      : UI.moreItem(part.label, { id: part.danger ? `${part.id}Open` : part.id, icon: part.icon, danger: part.danger });
    return { primary: primary ? style(primary) : "", more: FinKit.moreOrder(rest.map(row)),
      confirm: Object.fromEntries(rest.filter((part) => part.danger).map((part) => [part.id, part.html])),
      code: controls.parts.find((part) => part.code)?.html || "" };
  },

  /**
   * The one-line trail of a run: Proposed › Approval › Bank file › Paid (owner, 11 Dec: the last step is Paid, never Payment
   * or Closed). A step is named for what it waits for until it is done ("Approval", then "Approved"); the current step is
   * the first not done. A cancelled run is Proposed › Cancelled.
   */
  runStage(run) {
    const settled = (run.payments || []).filter((payment) => payment.status === "settled");
    const allAdvised = settled.length && settled.every((payment) => payment.remittance_sent || !Number(payment.amount));
    const returned = this.returnedCount(run);
    const proposed = { name: "Proposed", done: true, lines: run.created_at ? [UI.date(run.created_at, { short: true })] : [] };
    if (run.status === "cancelled") return FinKit.trail([proposed, { name: "Cancelled", bad: true }], -1, "Payment run progress");
    const current = { proposed: 1, approved: 2, file_generated: 3, paid: allAdvised && !returned ? 4 : 3 }[run.status] ?? 1;
    const approver = run.awaiting_review ? "Finance review first" : this.pendingApprover(run);
    const steps = [
      proposed,
      { name: current > 1 ? "Approved" : "Approval", lines: current === 1 && approver ? [this.esc(approver)] : [],
        title: run.needs_code ? "Signed with a one-time code sent by email" : "" },
      { name: current > 2 ? "Bank file made" : "Bank file" },
      { name: "Paid", bad: returned > 0, lines: returned ? [plural(returned, "payment") + " returned"] : [],
        title: "Done when every payment is settled and its payment advice sent" },
    ].map((step, index) => ({ ...step, done: index < current }));
    return FinKit.trail(steps, current, "Payment run progress");
  },

  runPayments(run, { includeActions = true } = {}) {
    return `<div data-run-items>${UI.dataTable({
      label: "Payments in this run", empty: "No payments in this run", minWidth: 600,
      columns: [{ key: "supplier", label: `${this.supplierWord()} and invoice` },
        { key: "due", label: "Pay by" }, { key: "gross", label: "Invoice", numeric: true },
        { key: "deductions", label: "Deductions", numeric: true }, { key: "tds", label: "Tax at source", numeric: true },
        { key: "amount", label: "To pay", numeric: true }, { key: "status", label: "Status" }],
      rows: (run.payments || []).map((payment) => ({
        key: payment.id, values: { supplier: payment.supplier, due: payment.due_date, gross: payment.invoice_total,
          deductions: payment.deductions, tds: payment.tds, amount: payment.amount },
        cells: {
          supplier: this.paymentCard(payment, run, includeActions),
          due: UI.date(payment.due_date), gross: UI.wholeMoney(payment.invoice_total), deductions: UI.wholeMoney(payment.deductions),
          tds: UI.wholeMoney(payment.tds), amount: UI.wholeMoney(payment.amount),
          status: this.status(this.paymentState(payment, run)),
        },
      })),
    })}</div>`;
  },

  runTotals(run) {
    const rows = run.payments || [];
    return UI.card({ title: "Totals", body: UI.facts([
      ["Payments", rows.length],
      ["Bank settlements", rows.filter((row) => row.status === "settled").length],
      ["Invoices", UI.wholeMoney(run.totals?.invoice_total)],
      ["Discount taken", UI.wholeMoney(run.totals?.discount)],
      ["Tax at source", UI.wholeMoney(run.totals?.tds)],
      [run.awaiting_review ? "Estimated run total" : "Run total", UI.wholeMoney(run.total)],
    ]) });
  },

  async previewRun(host, row, opener, reloadList) {
    const base = { id: "payment-run-preview", title: "Payment run", number: row.id, href: this.runHref(row.id),
      status: this.runStatus(row), amount: UI.wholeMoney(row.total), facets: [["Run date", UI.date(row.run_date)]] };
    let changed = false;
    const panel = UI.openPreview(host, { ...base, body: UI.skeletonRows(4, "Loading the run") }, { opener, onClose: () => {
      if (changed) reloadList().catch(() => UI.toast("The payment runs could not refresh. Reload to see the latest statuses.", "warning"));
    } });
    const refresh = async () => {
      try {
        const run = await API.getJSON(`/api/payment-runs/${encodeURIComponent(row.id)}`);
        if (!panel.open) return;
        const controls = this.runControls(run);
        UI.refreshPanel(panel, {
          ...base, status: this.runStatus(run), amount: UI.wholeMoney(run.total),
          owner: this.runOwner(run), nextStep: this.runNext(run.status, this.pendingApprover(run), run.awaiting_review, this.returnedCount(run)),
          items: this.runPayments(run, { includeActions: false }), insight: this.runInsight(run), activity: '<div data-run-history></div>',
          body: this.runStage(run) + this.runTaxHold(run) + this.bankChecks(run) + this.runTotals(run) + this.bankFilePanel(run)
            + '<div data-payment-decisions></div><div data-record-activity></div>',
          footer: UI.decisionBar({ label: "Payment run actions", ...controls })
            + this.statementImport(run)
            + (run.payments || []).map((payment) => this.paymentForms(payment, run)).join("")
            + '<div id="runNote" class="field-error" role="status"></div>',
        });
        this.mountRunActivity(panel, run);
        UI.bindTable(panel.querySelector("[data-run-items]"));
        const update = async () => { changed = true; await refresh(); };
        const note = panel.querySelector("#runNote");
        this.wireRun(panel, run, note, update, (outcome, data, destination) => {
          UI.actionToast({ outcome, number: run.id, next: data.next || { message: destination }, href: base.href });
          void update();
        });
        this.wirePaymentActions(panel, run, note, update);
      } catch (error) {
        if (panel.open) panel.querySelector(".suite-side-body").innerHTML = error.status === 403
          ? UI.noAccess({ what: "this payment run" }) : UI.errorState({ title: "The payment run could not load", compact: true });
      }
    };
    await refresh();
  },

  runTaxHold(run) {
    const pending = run.pending_tds_invoices || [];
    return pending.length ? UI.callout("warning", "Tax at source to confirm",
      `${pending.map((id) => this.invoiceLink(id)).join(", ")}${Auth.can("tds.confirm") ? ` · <a href="#/payments/tds">Confirm tax at source</a>` : ""}`) : "";
  },

  mountRunActivity(container, run) {
    const decisions = run.proposal_decisions || [];
    const record = { type: "payment_run", id: run.id };
    void DocTimeline.mount(container.querySelector("[data-run-history]"), `/api/payment-runs/${encodeURIComponent(run.id)}/timeline`,
      "Nothing has happened to this payment run yet.", run.id);
    if (!decisions.length) {
      void DecisionTrail.mount(container.querySelector("[data-record-activity]"), record);
      return;
    }
    const first = decisions.map((action) => ({ action }));
    const data = DecisionTrail.read(record.type, record.id).catch(() => ({ steps: [] })).then((trail) => ({
      ...trail, steps: [...first, ...trail.steps],
      ...(run.awaiting_review ? { current: { who: "Finance", action: "Review the payment run" } } : {}),
    }));
    void DecisionTrail.mount(container.querySelector("[data-payment-decisions]"), { ...record, data, expanded: true });
  },

  bankFilePanel(run) {
    return `<div id="runFilePanel"${run.bank_preview ? "" : " hidden"}>${UI.card({ title: "Bank file preview",
      sub: "Account numbers are masked", body: `<pre id="fileText" class="bank-file">${this.esc(run.bank_preview || "")}</pre>` })}</div>`;
  },

  // run is null on the Bank lines page: the statement is not tied to one run.
  statementImport(run) {
    if (!this.canPropose() || (run && (!run.has_file || !run.can_import_statement))) return "";
    return `<form id="statementForm" class="form-grid"><label>Bank statement CSV<input id="stmtFile" type="file" accept=".csv,.xlsx,text/csv" required></label>
      ${UI.formActions({ primary: '<button type="submit" class="btn" id="importStmt">Import statement</button>' })}
      <div id="stmtResult" class="text-sm" role="status"></div></form>`;
  },

  drawRun(container, run, payment) {
    const id = run.id;
    const steps = (run.steps || []).map((step) => ({ ...step, status: step.approved_at ? "approved" : "pending" }));
    const controls = this.runControls(run);
    const decisionBar = controls.fields ? UI.decisionBar({ label: "Payment run actions", fields: controls.fields }) : "";
    const canOpenReconciliation = Auth.can("invoice.view", "payment.view");
    const reload = () => this.renderRun(container, id, payment);

    // the statement card is on the run page for every role; only a person who may propose a run gets the form
    const settleable = (run.payments || []).some((payment) => ["in_file", "recorded", "settled"].includes(payment.status));
    const importBody = this.statementImport(run) || UI.recordEmpty("Finance imports bank statements.");
    const importCard = run.has_file || settleable ? UI.card({
      title: "Bank Statement",
      body: importBody,
    }) : "";

    container.innerHTML = `
      ${UI.backLink("#/payments", this.pluralLabel("payment", "Payments"))}
      ${UI.objectHeader({
        title: "Payment run", number: id, status: this.runStatus(run), actions: controls.actions,
        amount: UI.wholeMoney(run.total), owner: this.runOwner(run), nextStep: this.runNext(run.status, this.pendingApprover(run), run.awaiting_review, this.returnedCount(run)),
        facets: [["Run date", UI.date(run.run_date)], ...(run.shown?.note ? [["Payments", run.shown.note]] : [])],
      })}
      ${this.runStage(run)}
      ${this.runTaxHold(run)}
      ${this.bankChecks(run)}
      ${decisionBar}
      <div id="runNote" class="field-error text-sm" role="status"></div>
      ${run.cancel_reason ? UI.callout("warning", "Run cancelled",
        `<details><summary>Cancellation reason</summary><p>${this.esc(run.cancel_reason)}</p></details>`) : ""}
      <div class="doc-layout" style="margin-top:var(--space-4);">
        <div class="doc-main">
          ${UI.card({ title: "Payments in this run", sub: plural(run.payments?.length || 0, "payment"), body: this.runPayments(run) })}
          ${this.bankFilePanel(run)}
          ${steps.length ? `<details class="card card-body"><summary>Approval steps</summary>${UI.approvalSteps(steps, { pending: "Waiting", approved: "Approved", rejected: "Rejected" })}</details>` : ""}
          ${(run.removed || []).length ? UI.card({ title: "Left Out", body: `<ul style="margin:0 0 0 18px;">${run.removed.map((item) => `<li>${this.docNo(item.item)}: ${this.esc(item.reason)}</li>`).join("")}</ul>` }) : ""}
          ${importCard}
        </div>
        <div class="doc-side">
          ${this.runTotals(run)}
          ${this.runInsight(run)}<div data-payment-decisions></div><div data-record-activity></div>
          ${UI.card({ title: "History", body: '<div data-run-history></div><div data-autopilot-activity></div><div id="runAudit"></div>' })}
          ${canOpenReconciliation ? `<a class="btn btn-sm" href="#/reconciliation">Open reconciliation</a>` : ""}
        </div>
      </div>`;
    const note = container.querySelector("#runNote");
    this.mountRunActivity(container, run);
    this.wireRun(container, run, note, reload);
    this.wirePaymentActions(container, run, note, reload);
    this.loadRunAudit(container, id);
    UI.bindTable(container.querySelector("[data-run-items]"));
    UI.enhanceTables(container);
    if (payment) {
      const selected = container.querySelector(`[data-run-items] tr[data-row-key="${CSS.escape(payment)}"]`);
      selected?.setAttribute("aria-current", "true");
      const panel = selected?.querySelector("details");
      if (panel) panel.open = true;
      selected?.scrollIntoView({ block: "center" });
    }
  },

  wireRun(container, run, note, reload, onDecision) {
    const id = run.id;
    const field = (id) => container.querySelector("#" + id);
    const done = (outcome, data, destination) => {
      if (onDecision) onDecision(outcome, data, destination);
      else {
        UI.actionToast({ number: id, outcome: outcome.toLowerCase(), next: data.next || { message: destination },
          href: `#/payments/${encodeURIComponent(id)}` });
        reload();
      }
    };
    const on = (elementId, handler) => {
      const element = field(elementId);
      if (element) element.addEventListener("click", () => this.guarded(element, note, handler));
    };
    if (run.file_take_back) this.showFileTakeBack(container, note, id, run.file_take_back);
    on("submitRunReview", async () => {
      if (!await UI.confirmAction({ title: "Send this run for approval?", confirmLabel: "Send for approval" })) return;
      const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(id)}/submit`, {});
      if (res.ok) { done("Sent for approval", res.data, "Waiting for the payment approver"); return; }
      note.textContent = FinKit.errorText(res, "The run could not be sent for approval.");
    });
    on("sendCode", async () => {
      const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(id)}/code`, {});
      if (res.ok) UI.actionToast({ number: id, outcome: "approval code sent", next: { message: "Check your email" }, href: this.runHref(id) });
      note.textContent = res.ok ? `The code went to ${res.data.sent_to}.` : (FinKit.errorText(res, "The code was not sent."));
    });
    on("approveRun", async () => {
      const code = field("code")?.value || null;
      if (run.needs_code && !code) { note.textContent = "Enter the one-time code from your email."; return; }
      const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(id)}/approve`, { code, note: field("approvalNote")?.value || "" });
      if (res.ok) { done(res.data.status === "approved" ? "Approved" : "Approval recorded", res.data,
        res.data.status === "approved" ? "Ready for Finance to prepare the bank file" : "Waiting for the next approver"); return; }
      note.textContent = FinKit.errorText(res, "The run was not approved.");
    });
    on("rejectRun", async () => {
      const reason = field("rejectReason")?.value.trim();
      if (!reason) { note.textContent = "Give a reason to reject the run."; return; }
      const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(id)}/reject`, { reason });
      if (res.ok) { done("Rejected", res.data, "Its items are due again"); return; }
      note.textContent = FinKit.errorText(res, "The run was not rejected.");
    });
    const cancel = field("cancelRun");
    if (cancel) cancel.onclick = () => {
      const reason = field("cancelReason").value.trim();
      if (!reason) { note.textContent = "Enter a cancellation reason."; return; }
      UI.confirmInline(cancel, {
        question: `Cancel ${id} (${UI.money(run.total, true)})?`, yesLabel: "Cancel run", noLabel: "Keep run",
        onYes: async () => {
          const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(id)}/cancel`, { reason });
          if (!res.ok) throw new Error(FinKit.errorText(res, "The run was not cancelled."));
          done("Cancelled", res.data, "Invoices return to payments due");
        },
      });
    };
    on("cancelFile", async () => {
      const values = await InvoicesView.decisionDialog(`Take back the bank file of ${id}?`, { required: true });
      if (!values) return;
      const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(id)}/cancel-file`, { reason: values.text });
      if (!res.ok) { note.textContent = FinKit.errorText(res, "The request was not sent."); return; }
      this.showFileTakeBack(container, note, id, values.text);
      UI.actionToast({ number: id, outcome: "Take-back asked for", next: { message: "Waiting for a second person's approval" }, href: this.runHref(id) });
    });
    on("makeFile", async () => {
      const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(id)}/file`, {});
      if (res.ok) { done("Bank file ready", res.data, "Finance can download the file"); return; }
      note.textContent = FinKit.errorText(res, "The file was not made.");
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
          setTimeout(() => URL.revokeObjectURL(url), 5000);
          UI.actionToast({ number: id, outcome: "bank file downloaded", next: { message: "Check your downloads" }, href: this.runHref(id) });
          return;
        }
        field("fileText").textContent = result.file;
        field("fileText").hidden = false;
        field("runFilePanel").hidden = false;
        field("runFilePanel").scrollIntoView({ behavior: "smooth", block: "start" });
      } catch { note.textContent = "The bank file could not be loaded."; }
    };
    on("showFile", () => showFile(false));
    on("downloadFile", () => showFile(true));
    this.wireStatementImport(container, { href: this.runHref(id),
      refresh: (result) => result.settled?.length ? reload() : undefined });
  },

  wireStatementImport(container, { href, refresh }) {
    const form = container.querySelector("#statementForm");
    if (!form) return;
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const input = form.querySelector("#stmtFile");
      const file = input.files[0];
      const out = form.querySelector("#stmtResult");
      if (!file) { out.textContent = "Choose the statement file first."; return; }
      out.textContent = "";
      const importButton = form.querySelector("#importStmt");
      const send = () => {
        const body = new FormData();
        body.append("file", file, file.name);
        return API.uploadFiles([file], () => API.postForm("/api/payment-runs/statement", body), {
          inputs: [input], buttons: [importButton], href, quiet: StatementColumns.needed,
          success: (data) => `Bank statement imported · ${plural((data.settled || []).length, "payment")} settled`,
        });
      };
      const res = await StatementColumns.upload(StatementColumns.BANK, file, "", send);
      if (!form.isConnected) return;
      if (!res.ok) {
        out.innerHTML = UI.callout("danger", "Bank statement import failed", `<p>${this.esc(FinKit.errorText(res, "The statement was not read."))}</p>`);
        return;
      }
      input.value = "";
      const data = res.data;
      out.innerHTML = `<div>${plural((data.settled || []).length, "payment")} settled${(data.runs_paid || []).length ? `, ${plural((data.runs_paid || []).length, "run")} paid` : ""}.</div>
        ${(data.already_paid || []).length ? `<div>${plural((data.already_paid || []).length, "line")} had already settled.</div>` : ""}
        ${(data.for_a_person || []).length ? `<div class="field-error">${plural((data.for_a_person || []).length, "line")} needs a person in Reconciliation → Bank lines:<ul style="margin:4px 0 0 18px;">${(data.for_a_person || []).slice(0, 10).map((line) => `<li>${this.esc(line.why || "")}${line.utr ? ` · ${this.esc(line.utr)}` : ""}</li>`).join("")}</ul></div>` : ""}
        ${(data.returns || []).length ? `<div class="field-error">${plural((data.returns || []).length, "credit line")} may be a bank return; none was applied automatically.</div>` : ""}
        ${StatementColumns.skippedHtml(data)}`;
      const report = out.innerHTML;
      await refresh(data);
      const refreshed = container.querySelector("#stmtResult");
      if (refreshed && refreshed !== out) refreshed.innerHTML = report;
    });
  },

  /** One payment (one supplier): what it settles, its figures, and the forms its status allows. */
  paymentForms(payment, run) {
    const canRecord = Boolean(run.can_record) && this.canRecord();
    return canRecord && ["in_file", "recorded", "settled"].includes(payment.status)
      ? `<details class="payment-actions"><summary>Record or correct payment for ${this.esc(payment.supplier)}</summary>
          ${payment.status === "in_file" ? `<form data-payment-form="record" data-payment="${this.esc(payment.id)}" class="form-grid"><label title="UTR: the unique transaction reference the bank gives the payment">Bank reference<input class="pay-utr" autocomplete="off"></label>${FinanceDisplay.dateField({ label: "Value date", name: "value_date", cls: "pay-date", value: payment.value_date || run.run_date })}<label>Proof of payment (PDF or image, if no reference)<input class="pay-proof" type="file" accept=".pdf,image/*"></label><div class="form-actions fin-form-wide"><button type="submit" class="btn btn-sm">Record payment</button></div></form>` : ""}
          ${["in_file", "recorded"].includes(payment.status) ? `<form data-payment-form="failed" data-payment="${this.esc(payment.id)}" class="form-grid"><label>What did the bank say?<textarea class="pay-reason" rows="2" required></textarea></label>${FinanceDisplay.dateField({ label: "Value date", name: "value_date", cls: "pay-date", value: payment.value_date || run.run_date })}<label>Proof of return (PDF or image)<input class="pay-proof" type="file" accept=".pdf,image/*"></label><label>Bank line number (optional)<input class="pay-line" type="number" min="1"></label><div class="form-actions fin-form-wide"><button type="submit" class="btn btn-danger btn-sm">Record bank return</button></div></form>` : ""}
          ${payment.status === "settled" ? `<form data-payment-form="reverse" data-payment="${this.esc(payment.id)}" class="form-grid"><label>Reversal reason<textarea class="pay-reason" rows="2" required></textarea></label><label>Proof of reversal (PDF or image)<input class="pay-proof" type="file" accept=".pdf,image/*"></label><label>Bank line number (optional)<input class="pay-line" type="number" min="1"></label><div class="form-actions fin-form-wide"><button type="submit" class="btn btn-danger btn-sm">Reverse settlement</button></div></form>` : ""}
        </details>`
      : "";
  },

  paymentCard(payment, run, includeActions) {
    const first = payment.invoices?.[0];
    const ref = first ? this.docNo(first.id) + ` · ${this.esc(first.number)}`
      : payment.po_no ? `Advance on ${this.docNo(payment.po_no)}` : this.docNo(payment.id);
    const note = this.paymentNote(payment, run);
    return `<details><summary><strong>${this.esc(payment.supplier)}</strong>
      ${payment.msme ? UI.pill("MSME", "info") : ""}
      ${this.bankChip(payment)}
      ${Number(payment.discount) > 0 ? UI.pill(`${UI.wholeMoney(payment.discount)} discount`, "done") : ""}
      <span class="cell-muted">${ref}${payment.account_mask ? ` · ${this.esc(payment.account_mask)}` : ""}${payment.invoices?.length > 1 ? ` · ${plural(payment.invoices.length, "invoice")}` : ""}</span></summary>
      <div class="u-stack u-mt-2">${this.docNo(payment.id)}${note ? `<p class="help">${this.esc(note)}</p>` : ""}
        ${payment.invoices?.length ? `<ul class="u-plain-list u-stack">${payment.invoices.map((invoice) => `<li>${this.invoiceLink(invoice.id)}
          <span class="cell-muted">${this.esc(invoice.number)}${invoice.type && invoice.type !== "invoice" ? ` · ${this.esc(Terms.plain(invoice.type))}` : ""}</span>
          ${UI.facets([["Allocated", UI.money(invoice.amount, true)], ["Discount", Number(invoice.discount) ? UI.money(invoice.discount, true) : ""]])}</li>`).join("")}</ul>` : ""}
        ${UI.facts([["Payment amount", UI.money(payment.amount, true)], ["Payment method", this.esc((payment.mode || "").toUpperCase())],
          ["Tax at source", Number(payment.tds) ? UI.money(payment.tds, true) : ""], ["Small supplier interest", Number(payment.interest) ? UI.money(payment.interest, true) : ""], ["Bank reference", payment.utr ? this.docNo(payment.utr) : ""], ["Value date", payment.value_date ? UI.date(payment.value_date) : ""], ["Paid on", payment.settled_at ? UI.date(payment.settled_at) : ""], ["Evidence", payment.evidence ? `<button type="button" class="btn btn-sm" data-finance-file="${this.esc(payment.evidence)}"
          data-filename="payment-proof">Download proof</button>` : ""]])}
        ${payment.status === "failed" ? UI.facts([["Owner", this.esc(payment.owner_name || "Unassigned")],
          ["Next step", "Review the bank return and schedule the replacement payment"]]) : ""}
        ${payment.fail_reason ? UI.callout("warning", "Bank return or reversal", `<p>${this.esc(payment.fail_reason)}</p>`) : ""}
        ${includeActions ? this.paymentForms(payment, run) : ""}</div></details>`;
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
      case "settled": return payment.settled_at ? `Paid on ${UI.date(payment.settled_at)}; its invoices are paid.` : "Paid by the bank; its invoices are paid.";
      case "failed": return "Returned by the bank; its invoices are due again.";
      case "reversed": return "The settlement was reversed; the payment waits again.";
      case "cancelled": return "Cancelled.";
      default: return "";
    }
  },

  /** The take-back of a bank file is a proposal: say so where the buttons were, and take the action away. */
  showFileTakeBack(container, note, id, reason) {
    let slot = container.querySelector("[data-run-notice]");
    if (!slot) {
      slot = document.createElement("div");
      slot.dataset.runNotice = "";
      note.before(slot);
    }
    slot.innerHTML = UI.callout("info", "Waiting for a second person's approval", `<p>Taking back the bank file of ${this.esc(id)}: ${this.esc(reason)}</p>`);
    container.querySelectorAll("#cancelFile").forEach((button) => { button.hidden = true; });
    note.textContent = "";
  },

  /** A payment to a bank account changed a few days ago: when it changed, from when it may be paid, who checked it and why. */
  bankChanged(payment) { return payment.bank_changed || null; },
  checkedBy(flag) { return flag.checked_by_name || UI.person(flag.checked_by, "", "Finance"); },
  bankChip(payment) {
    const flag = this.bankChanged(payment);
    if (!flag) return "";
    const tip = [`Paid from ${UI.date(flag.paid_from)}`, flag.checked ? `checked with the supplier by ${this.checkedBy(flag)}: ${flag.reason}` : "not yet checked with the supplier"].join(" · ");
    return UI.statusChip(`Bank changed ${UI.date(flag.changed_on, { short: true })}`, "waiting", { act: !flag.checked, reason: tip });
  },
  bankChecks(run) {
    const flagged = (run.payments || []).filter((payment) => this.bankChanged(payment));
    if (!flagged.length) return "";
    const waiting = flagged.some((payment) => !payment.bank_changed.checked);
    const items = flagged.map((payment) => {
      const flag = payment.bank_changed;
      const state = flag.checked ? `Checked by ${this.esc(this.checkedBy(flag))}: ${this.esc(flag.reason)}`
        : `Not checked yet${run.can_verify_bank ? ` <button type="button" class="btn btn-sm" data-bank-verify="${this.esc(payment.id)}">Verified with supplier</button>` : ""}`;
      return `<li>${this.esc(payment.supplier)} <span class="cell-muted">${this.esc(flag.account || "")}</span> · Bank changed ${UI.date(flag.changed_on)}, paid from ${UI.date(flag.paid_from)} · ${state}</li>`;
    }).join("");
    return UI.callout(waiting ? "warning" : "info", waiting ? "Bank account changed recently" : "Changed bank accounts checked", `<ul class="u-plain-list">${items}</ul>`);
  },
  wireBankChecks(container, run, note, reload) {
    container.querySelectorAll("[data-bank-verify]").forEach((button) => button.addEventListener("click", () => this.guarded(button, note, async () => {
      const payment = (run.payments || []).find((entry) => entry.id === button.dataset.bankVerify);
      const values = await InvoicesView.decisionDialog(`Account of ${payment.supplier} checked with the supplier?`, { required: true });
      if (!values) return;
      const res = await API.postJSON(`/api/payment-runs/${encodeURIComponent(run.id)}/payments/${encodeURIComponent(payment.id)}/bank-verified`, { reason: values.text });
      if (!res.ok) { note.textContent = FinKit.errorText(res, "The check was not recorded."); return; }
      UI.actionToast({ number: payment.id, outcome: "Bank account checked", next: { message: "The run can go on" }, href: this.runHref(run.id) });
      reload();
    })));
  },

  wirePaymentActions(container, run, note, reload) {
    FinanceDisplay.bindDownloads(container, this.runHref(run.id));
    this.wireBankChecks(container, run, note, reload);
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
      if ((verb === "failed" || verb === "reverse") && !(proof && proof.files[0]) && !(line && line.value)) { note.textContent = "Attach the bank's proof or give its bank line number."; return; }
      const button = form.querySelector('button[type="submit"]');
      await this.guarded(button, note, async () => {
        const title = verb === "record" ? "Payment recorded" : verb === "failed" ? "Bank return recorded" : "Settlement reversed";
        const res = await API.upload(`/api/payments/${encodeURIComponent(payment)}/${verb}`, body, {
          inputs: [proof], buttons: [button], success: false,
        });
        if (res.ok) {
          const message = verb === "record" ? "Awaiting bank settlement" : verb === "failed" ? "Invoices return to payments due" : "Payment awaits settlement again";
          UI.actionToast({ number: payment, outcome: title, next: { message }, href: this.runHref(run.id) });
          reload(); return;
        }
        note.textContent = FinKit.errorText(res, "The payment was not updated.");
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
          ${row.reason ? `<div class="trace-what">${this.esc(row.reason)}</div>` : ""}${row.rule_version ? `<div class="trace-role">${this.esc(UI.ruleWords(row.rule_version))}</div>` : ""}
          ${row.before || row.after ? `<details><summary class="text-xs">Changed values</summary><pre class="trace-diff">${this.esc(JSON.stringify({ before: row.before, after: row.after }, null, 2))}</pre></details>` : ""}
        </div></li>`).join("")}</ol>` : `<div class="state is-compact"><p class="state-text">No audit entries yet.</p></div>`}</aside>`;
    } catch { if (box.isConnected) box.innerHTML = UI.errorState({ title: "Audit entries could not load", compact: true }); }
  },
};
