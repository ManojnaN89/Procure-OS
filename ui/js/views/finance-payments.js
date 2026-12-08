/**
 * Payments for Finance, on one page with three tabs: To pay (every approved invoice not yet in a run, soonest due
 * first; choose rows and propose a run), Payment runs (one list, a run opens as a page) and Bank changes (supplier
 * bank-detail changes waiting for a call-back and verification).
 *
 * Nothing is worked out here: the list, the tax at source, the small-supplier deadline, the flags and the run status
 * all come from the server (`/api/payment-runs/to-pay`, `/api/payment-runs`, `/api/supplier-bank-changes`). The run
 * page re-uses PaymentsView's controls and forms (approve, bank file, record, statement import); it only lays them out.
 */
const FinancePayments = {
  VIEWS: [["to-pay", "To pay"], ["runs", "Payment runs"], ["bank", "Bank changes"]],
  // old sub-paths and the tab each now shows
  ALIASES: { due: "to-pay", "to-pay": "to-pay", runs: "runs", bank: "bank", "bank-verification": "bank" },
  BUCKETS: [["overdue", "Overdue"], ["this_week", "This week"], ["next_week", "Next week"], ["later", "Later"]],
  RUN_STATES: [["proposed", "Waiting for approval"], ["approved", "Approved"], ["file_generated", "Bank file sent"],
    ["paid", "Paid"], ["failed", "Payment failed"], ["cancelled", "Cancelled"]],
  RUN_TONES: { proposed: "waiting", approved: "done", file_generated: "info", paid: "done", failed: "blocked", cancelled: "draft" },

  esc(value) { return escapeHtml(value); },
  href(view, extra = {}) {
    const query = new URLSearchParams({ view, ...extra });
    return `#/payments?${query}`;
  },

  /** Which tab a request asks for: the `view` query, else an old sub-path (`#/payments/due`, `/runs`, ...). */
  viewOf({ view, id }) {
    return this.ALIASES[view] || this.ALIASES[id] || "to-pay";
  },

  /** Money text summed in paise, so no float ever holds an amount. */
  sumMoney(values) {
    let total = 0n;
    for (const value of values) {
      const parts = /^(-?)(\d+)(?:\.(\d+))?$/.exec(String(value ?? "").trim());
      if (!parts) continue;
      const paise = BigInt(parts[2]) * 100n + BigInt((parts[3] || "").padEnd(2, "0").slice(0, 2));
      total += parts[1] ? -paise : paise;
    }
    return `${total / 100n}.${String(total % 100n).padStart(2, "0")}`;
  },

  // ------------------------------------------------------------------ the page

  async page(container, params = {}) {
    const turn = Router.turn;
    const view = params.change ? "bank" : this.viewOf(params);
    container.innerHTML = `${UI.pageHeader({ title: "Payments", fixed: true })}<div id="payTabs"></div>
      <div id="payBody">${UI.loadingState(4, "Loading payments")}</div>`;
    const tabs = container.querySelector("#payTabs");
    const body = container.querySelector("#payBody");
    let toPay;
    let changes;
    try {
      [toPay, changes] = await Promise.all([API.getJSON("/api/payment-runs/to-pay"), API.getJSON("/api/supplier-bank-changes")]);
    } catch (error) {
      if (container.isConnected && turn === Router.turn) container.innerHTML = error.status === 403
        ? UI.noAccess({ what: "payments", error }) : UI.errorState({ title: "Payments could not load" });
      return;
    }
    if (!container.isConnected || turn !== Router.turn) return;
    const draw = (key) => {
      tabs.innerHTML = UI.filterChips({ label: "Payment views", items: this.VIEWS.map(([name, label]) => ({
        key: name, label, active: name === key,
        count: name === "to-pay" ? toPay.rows.length : name === "bank" ? changes.length : null,
      })) });
      UI.bindFilterChips(tabs, (next) => {
        Router.rememberFilters({ view: next === "to-pay" ? null : next, change: null, filter: null });
        draw(next);
      });
      if (key === "to-pay") this.toPay(body, toPay, params);
      else if (key === "runs") void this.runs(body, params);
      else this.bankChanges(container, body, changes, params);
    };
    draw(view);
  },

  // ------------------------------------------------------------------ To pay

  flags(row) {
    const out = [];
    if (row.small) {
      const left = row.small_days_left;
      const words = left < 0 ? `${plural(-left, "day")} late` : left === 0 ? "due today" : `${plural(left, "day")} left`;
      out.push(`<span title="Legal limit ${this.esc(UI.date(row.small_deadline))}">${UI.pill(`Small supplier · ${words}`, "blocked")}</span>`);
    }
    if (row.tax_to_confirm) {
      const pill = UI.pill("Tax to confirm", "waiting");
      out.push(`<span title="${this.esc(row.hold || "Tax at source to confirm")}">${Auth.can("tds.confirm") ? `<a href="#/payments/tds">${pill}</a>` : pill}</span>`);
    }
    else if (row.hold) out.push(`<span title="${this.esc(row.hold)}">${UI.pill("On hold", "held")}</span>`);
    if (row.bank_changed_on) out.push(`<span title="Bank details changed">${UI.pill(`Bank changed ${UI.date(row.bank_changed_on, { short: true })}`, "waiting")}</span>`);
    return `<div style="display:flex;gap:6px;flex-wrap:wrap">${out.join("")}</div>`;
  },

  toPay(body, data) {
    const rows = data.rows;
    const mayPropose = Auth.can("payment.propose");
    const state = { bucket: "all", small: false };
    body.innerHTML = `<div class="suite-list-tools"><div data-due-chips></div>
      <label class="check-field" style="display:flex;gap:8px;align-items:center"><input type="checkbox" data-small-only> Small suppliers only</label></div>
      <div data-to-pay-table></div>`;
    const chips = body.querySelector("[data-due-chips]");
    const host = body.querySelector("[data-to-pay-table]");
    const matches = (row) => !state.small || row.small;
    const draw = () => {
      const counts = Object.fromEntries(this.BUCKETS.map(([key]) => [key, rows.filter((row) => matches(row) && row.bucket === key).length]));
      chips.innerHTML = UI.filterChips({ label: "Due", items: [
        ...this.BUCKETS.map(([key, label]) => ({ key, label, count: counts[key], active: state.bucket === key })),
        { key: "all", label: "All", count: rows.filter(matches).length, active: state.bucket === "all" },
      ] });
      UI.bindFilterChips(chips, (key) => { state.bucket = key; draw(); chips.querySelector(`[data-filter-key="${key}"]`)?.focus(); });
      const shown = rows.filter((row) => matches(row) && (state.bucket === "all" || row.bucket === state.bucket));
      const bulk = mayPropose ? UI.bulkBar({ actions: '<button type="button" class="btn btn-primary btn-sm" data-propose-run>Propose run</button>' }) : "";
      host.innerHTML = bulk + UI.dataTable({
        label: "Invoices to pay", select: mayPropose, minWidth: 880, empty: "Nothing to pay",
        columns: [
          { key: "supplier", label: UI.label("supplier", "Supplier") }, { key: "invoice", label: "Invoice", width: 190 },
          { key: "due", label: "Due date", width: 120 }, { key: "amount", label: "Amount", numeric: true, width: 110 },
          { key: "tax", label: "Tax at source", numeric: true, width: 120 }, { key: "flags", label: "Flags", sort: false },
        ],
        rows: shown.map((row) => ({
          key: this.rowKey(row), selectable: !row.hold,
          values: { supplier: row.supplier, due: row.due_date, amount: row.amount, tax: row.tds },
          cells: {
            supplier: UI.tableText(row.supplier),
            invoice: row.kind === "advance" ? `Advance on ${UI.documentNumber(row.po_no)}`
              : UI.documentNumber(row.invoice, { href: InvoicesView.canView() ? `#/invoices/${encodeURIComponent(row.invoice)}` : "" })
                + `<div class="cell-muted">${this.esc(row.number || "")}</div>`,
            due: row.due_date || "—", amount: UI.compactMoneySpan(row.amount),
            tax: Number(row.tds) ? UI.compactMoneySpan(row.tds) : "—", flags: this.flags(row),
          },
        })),
      });
      const button = host.querySelector("[data-propose-run]");
      const table = UI.bindTable(host, { onSelection: (keys) => { if (button) button.disabled = !keys.length; } });
      if (button) button.onclick = () => this.propose(button, rows.filter((row) => table.selected().includes(this.rowKey(row))), data.run_date);
    };
    body.querySelector("[data-small-only]").addEventListener("change", (event) => { state.small = event.target.checked; draw(); });
    draw();
  },

  rowKey(row) { return row.kind === "advance" ? `advance:${row.po_no}` : row.invoice; },

  async propose(button, picked, runDate) {
    if (!picked.length) return;
    const total = this.sumMoney(picked.map((row) => row.net));
    const changed = picked.filter((row) => row.bank_changed_on);
    const advances = picked.filter((row) => row.kind === "advance");
    const accepted = await UI.confirmAction({
      title: "Propose payment run",
      message: `${plural(picked.filter((row) => row.kind !== "advance").length, "invoice")}${advances.length ? ` · ${plural(advances.length, "advance")}` : ""} · ${UI.money(total, true)} to pay`
        + (changed.length ? ". Bank details changed in the last 30 days:" : ""),
      links: changed.filter((row) => row.invoice).map((row) => ({ href: `#/invoices/${encodeURIComponent(row.invoice)}`, label: row.supplier,
        detail: `changed ${UI.date(row.bank_changed_on)}` })),
      confirmLabel: "Propose run",
    });
    if (!accepted) return;
    button.disabled = true;
    try {
      const res = await API.postJSON("/api/payment-runs", { invoices: picked.filter((row) => row.kind !== "advance").map((row) => row.invoice),
        advances: advances.map((row) => row.po_no), run_date: runDate });
      if (!res.ok) {
        UI.toast(res.data.detail || "The run was not proposed.", "warning");
        return;
      }
      const href = PaymentsView.runHref(res.data.run);
      UI.actionToast({ number: res.data.run, outcome: "proposed", next: res.data.next || { message: "Waiting for approval" }, href });
      window.location.hash = href;
    } catch {
      UI.toast("The run could not be proposed. Check your connection and try again.", "warning");
    } finally {
      if (button.isConnected) button.disabled = false;
    }
  },

  // ------------------------------------------------------------------ Payment runs

  /** One state for a run: a returned payment makes it failed; waiting for review is waiting for approval. */
  runState(run) {
    if (run.status === "cancelled") return "cancelled";
    if (PaymentsView.returnedCount(run) && ["approved", "file_generated", "paid"].includes(run.status)) return "failed";
    return run.status === "proposed" || run.status === "approved" || run.status === "file_generated" || run.status === "paid"
      ? run.status : "proposed";
  },
  runPill(run) {
    const key = this.runState(run);
    return UI.pill(this.RUN_STATES.find(([name]) => name === key)[1], this.RUN_TONES[key]);
  },

  async runs(body, { filter } = {}) {
    body.innerHTML = UI.loadingState(4, "Loading payment runs");
    let rows;
    try {
      rows = await API.getJSON("/api/payment-runs");
    } catch (error) {
      if (body.isConnected) body.innerHTML = error.status === 403 ? UI.noAccess({ what: "payment runs", error })
        : UI.errorState({ title: "Payment runs could not load" });
      return;
    }
    if (!body.isConnected) return;
    const keys = this.RUN_STATES.slice(0, 5).map(([key]) => key);
    let active = [...keys, "all"].includes(filter) ? filter : "all";
    const draw = () => {
      const inState = (key) => rows.filter((row) => key === "all" || this.runState(row) === key);
      body.innerHTML = `<div data-run-chips></div><div data-run-table></div>`;
      const chips = body.querySelector("[data-run-chips]");
      chips.innerHTML = UI.filterChips({ label: "Payment run status", items: [
        ...this.RUN_STATES.slice(0, 5).map(([key, label]) => ({ key, label, count: inState(key).length, active: active === key })),
        { key: "all", label: "All", count: rows.length, active: active === "all" },
      ] });
      UI.bindFilterChips(chips, (key) => {
        active = key;
        Router.rememberFilters({ filter: key === "all" ? null : key });
        draw();
        body.querySelector(`[data-filter-key="${key}"]`)?.focus();
      });
      const shown = inState(active);
      const host = body.querySelector("[data-run-table]");
      host.innerHTML = UI.dataTable({
        label: "Payment runs", open: true, minWidth: 640, empty: "No payment runs",
        columns: [{ key: "run", label: "Run", width: 200 }, { key: "date", label: "Date", width: 130 },
          { key: "invoices", label: "Invoices", numeric: true, width: 100 }, { key: "amount", label: "Amount", numeric: true, width: 120 },
          { key: "status", label: "Status" }],
        rows: shown.map((row) => ({
          key: row.id, values: { date: row.run_date, invoices: row.invoices, amount: row.total },
          cells: { run: UI.documentNumber(row.id, { href: PaymentsView.runHref(row.id) }), date: row.run_date, invoices: this.esc(row.invoices ?? 0),
            amount: UI.compactMoneySpan(row.total), status: this.runPill(row) },
        })),
      });
      UI.bindTable(host, { onOpen: (id) => { window.location.hash = PaymentsView.runHref(id); } });
    };
    draw();
  },

  // ------------------------------------------------------------------ Bank changes

  callback(row) {
    return row.callback_at ? UI.pill("Call-back done", "info") : UI.pill("Waiting for call-back", "waiting");
  },

  bankChanges(container, body, changes, params) {
    if (params.change) {
      container.querySelector("#payTabs").innerHTML = "";
      void this.bankChange(container, body, changes, params.change);
      return;
    }
    const mayReview = Auth.can("supplier.verify_bank");
    body.innerHTML = UI.dataTable({
      label: "Bank changes", minWidth: 860, empty: "No bank changes waiting", open: mayReview,
      columns: [{ key: "supplier", label: UI.label("supplier", "Supplier") }, { key: "old", label: "Old account" },
        { key: "new", label: "New account" }, { key: "by", label: "Requested by" }, { key: "date", label: "Date", width: 120 },
        { key: "status", label: "Status" }, { key: "actions", label: "Action", sort: false, width: 90 }],
      rows: changes.map((row) => ({
        key: row.key, values: { date: row.submitted_at },
        cells: { supplier: UI.tableText(row.supplier), old: this.esc(row.old_account || "—"), new: this.esc(row.new_account),
          by: UI.tableText(row.requested_by), date: UI.date(row.submitted_at), status: this.callback(row),
          actions: mayReview ? `<a class="btn btn-sm" href="${this.esc(this.href("bank", { change: row.key }))}">Review</a>` : "" },
      })),
    });
    UI.bindTable(body, { onOpen: (key) => { if (mayReview) window.location.hash = this.href("bank", { change: key }); } });
  },

  /** One change on its own page: both accounts, the call-back and the verification, as PaymentsView draws them. */
  async bankChange(container, body, changes, key) {
    const turn = Router.turn;
    const row = changes.find((entry) => entry.key === key);
    const back = UI.backLink(this.href("bank"), "Bank changes");
    if (!row) { body.innerHTML = back + UI.emptyState({ title: "This bank change is no longer waiting", compact: true }); return; }
    if (!Auth.can("supplier.verify_bank")) { body.innerHTML = back + UI.noAccess({ what: "bank verification" }); return; }
    body.innerHTML = back + UI.loadingState(4, "Loading the bank change");
    const code = encodeURIComponent(row.supplier_code);
    try {
      const [profile, review] = await Promise.all([API.getJSON(`/api/vendors/${code}/profile`),
        API.getJSON(`/api/vendors/${code}/bank-review/${row.candidate_id}`)]);
      if (!container.isConnected || turn !== Router.turn) return;
      const detail = { supplier: { id: row.supplier_code, name: row.supplier }, candidate_id: row.candidate_id,
        account_mask: row.new_account, ifsc: row.ifsc, evidence_id: row.evidence_id, submitted_at: row.submitted_at,
        methods: profile.bank_methods || [], currentBank: profile.bank?.verified ? profile.bank : null,
        contactPhone: profile.fields?.phone, review };
      const options = PaymentsView.bankReview(detail);
      body.innerHTML = back + UI.objectHeader(options) + `<div class="doc-layout"><div class="doc-main u-stack">${options.items}${options.body}${options.footer}</div>
        <div class="doc-side u-stack">${options.insight}${UI.card({ title: "Activity", body: options.activity.length ? UI.timeline(options.activity) : UI.recordEmpty("No activity recorded.") })}</div></div>`;
      PaymentsView.wireBankReview(body, detail, container, { href: this.href("bank"), reload: () => this.page(container, { view: "bank" }) });
    } catch (error) {
      if (body.isConnected) body.innerHTML = back + (error.status === 403 ? UI.noAccess({ what: "bank verification", error })
        : UI.errorState({ title: "This bank change could not load" }));
    }
  },

  // ------------------------------------------------------------------ a payment run, as a page

  next(run) {
    const state = this.runState(run);
    if (run.awaiting_review) return "Review, then send for sign-off";
    if (state === "cancelled") return "None";
    if (state === "failed") return "Pay again or fix bank details";
    const approver = PaymentsView.pendingApprover(run);
    return { proposed: approver ? `Waiting for ${approver} to approve` : "Waiting for approval", approved: "Make bank file",
      file_generated: "Record payments", paid: "None" }[state] || "None";
  },

  invoiceCount(run) {
    return new Set((run.payments || []).flatMap((payment) => (payment.invoices || []).filter((entry) => entry.type === "invoice").map((entry) => entry.id))).size;
  },

  async run(container, id, payment) {
    const turn = Router.turn;
    const back = UI.backLink(this.href("runs"), "Payments");
    container.innerHTML = `${back}<h1>${PaymentsView.docNo(id)}</h1>${UI.loadingState(4, "Loading payment run")}`;
    let run;
    try {
      run = await API.getJSON(`/api/payment-runs/${encodeURIComponent(id)}`);
    } catch (error) {
      if (!container.isConnected || turn !== Router.turn) return;
      container.innerHTML = `${back}<h1>${PaymentsView.docNo(id)}</h1>${error?.status === 403 ? UI.noAccess({ what: "this payment run", error })
        : UI.errorState({ title: "This payment run could not load", text: "It may not exist, or try again in a moment." })}`;
      return;
    }
    if (!container.isConnected || turn !== Router.turn) return;
    this.drawRun(container, run, payment);
    AutopilotUI.mountRecord(container, "payment_run", run.id, { headingEvidence: false });
  },

  /** One line per payment: what it pays, its state, and the one thing to do next. */
  paymentRows(run) {
    const mayRecord = Boolean(run.can_record) && PaymentsView.canRecord();
    return UI.dataTable({
      label: "Payments in this run", minWidth: 880, empty: "No payments in this run",
      columns: [{ key: "supplier", label: UI.label("supplier", "Supplier") }, { key: "invoice", label: "Invoice" },
        { key: "account", label: "Account" }, { key: "mode", label: "Mode", width: 80 },
        { key: "amount", label: "Amount", numeric: true, width: 120 }, { key: "tax", label: "Tax at source", numeric: true, width: 120 },
        { key: "utr", label: "Reference" }, { key: "status", label: "Status" }, { key: "actions", label: "Action", sort: false, width: 240 }],
      rows: (run.payments || []).map((payment) => {
        const state = PaymentsView.paymentState(payment, run);
        const first = payment.invoices?.[0];
        const failed = ["failed", "reversed"].includes(payment.status);
        const actions = failed
          ? `<span style="display:flex;gap:6px;flex-wrap:wrap"><a class="btn btn-sm" href="${this.esc(this.href("to-pay"))}">Pay again</a><a class="btn btn-sm" href="${this.esc(this.href("bank"))}">Fix bank details</a></span>`
          : mayRecord && ["in_file", "recorded", "settled"].includes(payment.status)
            ? `<button type="button" class="btn btn-sm" data-record-open="${this.esc(payment.id)}">${payment.status === "in_file" ? "Record paid" : "Correct"}</button>` : "";
        return {
          key: payment.id, values: { supplier: payment.supplier, amount: payment.amount, tax: payment.tds },
          cells: {
            supplier: UI.tableText(payment.supplier) + (payment.msme ? ` ${UI.pill("Small supplier", "info")}` : ""),
            invoice: first ? PaymentsView.invoiceLink(first.id) + `<div class="cell-muted">${this.esc(first.number || "")}${payment.invoices.length > 1 ? ` + ${payment.invoices.length - 1} more` : ""}</div>`
              : payment.po_no ? `Advance on ${PaymentsView.docNo(payment.po_no)}` : PaymentsView.docNo(payment.id),
            account: this.esc(payment.account_mask || "—"), mode: this.esc((payment.mode || "").toUpperCase()),
            amount: UI.money(payment.amount, true), tax: Number(payment.tds) ? UI.money(payment.tds, true) : "—",
            utr: payment.utr ? PaymentsView.docNo(payment.utr) : "—",
            status: `<span title="${this.esc(payment.fail_reason || "")}">${PaymentsView.status(state)}</span>`, actions,
          },
        };
      }),
    });
  },

  drawRun(container, run, payment) {
    const P = PaymentsView;
    const reload = () => this.run(container, run.id, payment);
    const controls = P.runControls(run, { preview: false });
    const failed = (run.payments || []).filter((entry) => ["failed", "reversed"].includes(entry.status));
    const approvals = (run.steps || []).map((step) => ({ ...step, status: step.approved_at ? "approved" : "pending" }));
    const forms = (run.payments || []).map((entry) => {
      const html = P.paymentForms(entry, run);
      return html && `<div data-pay-form-for="${this.esc(entry.id)}" hidden>${html}</div>`;
    }).join("");
    const statement = P.statementImport(run);
    const panels = {
      payments: `${failed.length ? UI.callout("warning", "Payment failed", `<ul class="u-plain-list">${failed.map((entry) =>
        `<li>${this.esc(entry.supplier)} · ${this.esc(entry.fail_reason || "Returned by the bank")}</li>`).join("")}</ul>`) : ""}
        <div data-run-items>${this.paymentRows(run)}</div>${forms}${statement ? UI.card({ title: "Bank statement", body: statement }) : ""}
        ${(run.removed || []).length ? UI.card({ title: "Left out", body: `<ul class="u-plain-list">${run.removed.map((item) =>
          `<li>${P.docNo(item.item)} · ${this.esc(item.reason)}</li>`).join("")}</ul>` }) : ""}`,
      approval: approvals.length ? UI.approvalSteps(approvals, { pending: "Waiting", approved: "Approved", rejected: "Rejected" })
        : UI.recordEmpty("No approval steps."),
      file: `${P.bankFilePanel(run)}${run.has_file ? "" : UI.recordEmpty("No bank file yet.")}`,
      activity: `${UI.timeline(P.runActivity(run))}<div data-payment-decisions></div><div data-record-activity></div>
        <div data-autopilot-activity></div><div id="runAudit"></div>`,
    };
    const labels = { payments: "Payments", approval: "Approval", file: "Bank file", activity: "Activity" };
    container.innerHTML = `${UI.backLink(this.href("runs"), "Payments")}
      ${UI.objectHeader({
        title: "Payment run", number: run.id, status: this.runPill(run), actions: controls.actions,
        amount: UI.money(run.total, true), owner: P.runOwner(run), nextStep: this.next(run),
        facets: [["Pay date", UI.date(run.run_date)], ["Invoices", String(this.invoiceCount(run))],
          ["Tax at source", UI.money(run.totals?.tds || "0", true)]],
      })}
      ${P.runStage(run)}${P.runTaxHold(run)}
      ${controls.approvalFields ? UI.decisionBar({ label: "Payment run actions", fields: controls.approvalFields }) : ""}
      <div data-reasons hidden>${UI.decisionBar({ label: "Reason", fields: controls.reasons })}</div>
      <div id="runNote" class="field-error text-sm" role="status"></div>
      ${run.cancel_reason ? UI.callout("warning", "Run cancelled", `<p>${this.esc(run.cancel_reason)}</p>`) : ""}
      <div id="runTabs" class="u-mt-3"></div>
      ${Object.entries(panels).map(([key, html]) => `<div data-run-panel="${key}"${key === "payments" ? "" : " hidden"}>${html}</div>`).join("")}`;
    const tabs = container.querySelector("#runTabs");
    const show = (key) => {
      tabs.innerHTML = UI.filterChips({ label: "Payment run sections", items: Object.entries(labels).map(([name, label]) => ({ key: name, label, active: name === key })) });
      UI.bindFilterChips(tabs, show);
      container.querySelectorAll("[data-run-panel]").forEach((panel) => { panel.hidden = panel.dataset.runPanel !== key; });
    };
    show("payments");
    const note = container.querySelector("#runNote");
    P.mountRunActivity(container, run);
    P.wireRun(container, run, note, reload);
    P.wirePaymentActions(container, run, note, reload);
    P.loadRunAudit(container, run.id);
    UI.bindTable(container.querySelector("[data-run-items]"));
    // the reason a rejection or a cancellation needs is asked for when the button is first pressed
    ["rejectRun", "cancelRun"].forEach((buttonId) => container.querySelector("#" + buttonId)?.addEventListener("click", () => {
      const box = container.querySelector("[data-reasons]");
      box.hidden = false;
      container.querySelectorAll("[data-reason-field]").forEach((field) => { field.hidden = !field.querySelector("input#" + buttonId.replace("Run", "Reason")); });
      box.querySelector("input#" + buttonId.replace("Run", "Reason"))?.focus();
    }));
    container.querySelectorAll("[data-record-open]").forEach((button) => button.addEventListener("click", () => {
      container.querySelectorAll("[data-pay-form-for]").forEach((box) => { box.hidden = box.dataset.payFormFor !== button.dataset.recordOpen; });
      const box = container.querySelector(`[data-pay-form-for="${CSS.escape(button.dataset.recordOpen)}"]`);
      const details = box?.querySelector("details");
      if (details) details.open = true;
      box?.scrollIntoView({ block: "center" });
    }));
    UI.enhanceTables(container);
  },
};
