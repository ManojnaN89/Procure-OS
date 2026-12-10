/**
 * Payments for Finance, on one page with three tabs: To pay (every approved invoice not yet in a run, soonest due
 * first; choose rows and propose a run), Payment runs (one list, a run opens as a page) and Bank account checks
 * (supplier bank-detail changes waiting for a call-back and verification).
 *
 * Nothing is worked out here: the list, the tax at source, the small-supplier deadline, the flags and the run status
 * all come from the server (`/api/payment-runs/to-pay`, `/api/payment-runs`, `/api/supplier-bank-changes`). The run
 * page re-uses PaymentsView's controls and forms (approve, bank file, record, statement import); it only lays them out.
 */
const FinancePayments = {
  VIEWS: [["to-pay", "To pay"], ["runs", "Payment runs"], ["bank", "Bank account checks"]],
  // old sub-paths and the tab each now shows
  ALIASES: { due: "to-pay", "to-pay": "to-pay", runs: "runs", bank: "bank", "bank-verification": "bank" },
  BUCKETS: [["overdue", "Overdue"], ["this_week", "This week"], ["next_week", "Next week"], ["later", "Later"]],
  RUN_STATES: [["proposed", "Waiting for approval"], ["approved", "Approved"], ["file_generated", "Bank file made"],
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
    FinKit.styles();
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

  /**
   * The one status of a To pay row, the most pressing thing; plain words when nothing is wrong. A chip only where someone
   * must act. Every note is on hover (the small-supplier limit is the MSMED Act's).
   */
  payStatus(row) {
    const items = [];
    if (row.small) {
      const left = row.small_days_left;
      const words = left < 0 ? `${plural(-left, "day")} late` : left === 0 ? "due today" : `${plural(left, "day")} left`;
      items.push({ text: `Small supplier · ${words}`, act: left <= 0, tone: "blocked", priority: left <= 0 ? 3 : 5,
        note: `Small supplier: the legal limit is ${UI.date(row.small_deadline)} (MSMED Act)` });
    }
    if (row.tax_to_confirm) {
      items.push({ text: "Tax at source to confirm", act: true, tone: "waiting", priority: 2, link: Auth.can("tds.confirm") ? "#/payments/tds" : "",
        note: row.hold || FinKit.hint("tax_at_source") });
    } else if (row.hold) items.push({ text: "On hold", act: true, tone: "held", priority: 1, note: row.hold });
    if (row.bank_changed_on) {
      items.push({ text: `Bank changed ${UI.date(row.bank_changed_on, { short: true })}`, act: true, tone: "waiting", priority: 4,
        note: "Bank details changed in the last 30 days: check the call-back before paying" });
    }
    if (!items.length) return UI.statusChip("Ready to pay", "draft", { act: false });
    items.sort((a, b) => a.priority - b.priority);
    const chip = UI.statusChip(items[0].text, items[0].tone, { act: items[0].act, reason: items.map((item) => item.note).join("\n") });
    return items[0].link ? `<a href="${this.esc(items[0].link)}">${chip}</a>` : chip;
  },

  /** The one button of a To pay row: Add to run ticks the row (the run is proposed from the bulk bar); Review for a held row; View for a reader. */
  payStep(row, mayPropose) {
    const open = row.kind === "advance" ? "#/payments/advances" : InvoicesView.canView() ? `#/invoices/${encodeURIComponent(row.invoice)}` : "#/payments";
    if (!mayPropose) return UI.nextStep("View", { href: open });
    if (row.hold) return UI.nextStep("Review", { href: open, title: row.hold });
    return UI.nextStep("Add to run", { data: { addToRun: this.rowKey(row) } });
  },

  toPay(body, data) {
    const rows = data.rows;
    const mayPropose = Auth.can("payment.propose");
    const state = { bucket: "all", small: false };
    body.innerHTML = `<div class="suite-list-tools"><div data-due-chips></div>
      <label class="check-field" style="display:flex;gap:8px;align-items:center" title="${this.esc(FinKit.hint("small_supplier"))}"><input type="checkbox" data-small-only> Small suppliers only</label></div>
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
        label: "Invoices to pay", select: mayPropose, worklist: true, empty: "Nothing to pay",
        columns: [
          { key: "supplier", label: UI.label("supplier", "Supplier") }, { key: "invoice", label: "Invoice", type: "doc" },
          { key: "due", label: "Due", type: "date" }, { key: "status", label: "Status", type: "status" },
          { key: "tax", label: "Tax at source", type: "money" }, { key: "amount", label: "Amount", type: "money" }, UI.nextStepColumn(),
        ],
        rows: shown.map((row) => ({
          key: this.rowKey(row), selectable: !row.hold,
          values: { supplier: row.supplier, due: row.due_date, amount: row.amount, tax: row.tds },
          cells: {
            supplier: UI.tableText(row.supplier),
            invoice: row.kind === "advance"
              ? `<span title="Advance on ${this.esc(row.po_no)}">${UI.documentNumber(row.po_no)}</span>`
              : `<span title="Supplier's invoice ${this.esc(row.number || "")}">${UI.documentNumber(row.invoice, { href: InvoicesView.canView() ? `#/invoices/${encodeURIComponent(row.invoice)}` : "" })}</span>`,
            due: row.due_date || "—", status: this.payStatus(row), amount: UI.listMoney(row.amount),
            tax: Number(row.tds) ? `<span title="${this.esc(FinKit.hint("tax_at_source"))}">${UI.listMoney(row.tds)}</span>` : "—",
            actions: this.payStep(row, mayPropose),
          },
        })),
      });
      const button = host.querySelector("[data-propose-run]");
      const table = UI.bindTable(host, { onSelection: (keys) => { if (button) button.disabled = !keys.length; } });
      if (button) button.onclick = () => this.propose(button, rows.filter((row) => table.selected().includes(this.rowKey(row))), data.run_date);
      // "Add to run" only ticks the row's box: the run itself is proposed from the bulk bar and still waits for approval
      host.querySelectorAll("[data-add-to-run]").forEach((add) => add.addEventListener("click", () => {
        const box = add.closest("tr")?.querySelector("[data-check-row]");
        if (!box || box.disabled) return;
        box.checked = !box.checked;
        box.dispatchEvent(new Event("change", { bubbles: true }));
        add.setAttribute("aria-pressed", String(box.checked));
        add.textContent = box.checked ? "Added" : "Add to run";
      }));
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
        UI.toast(FinKit.errorText(res, "The run was not proposed."), "warning");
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
  /** A run's status: a chip only while it waits for approval or a payment failed; every other state is plain words. */
  runPill(run, { header = false } = {}) {
    const key = this.runState(run);
    const label = this.RUN_STATES.find(([name]) => name === key)[1];
    return UI.statusChip(label, this.RUN_TONES[key], { act: header || ["proposed", "failed"].includes(key) });
  },

  /** The word on a run's button: Review while anything is still to do (approve, bank file, payments), View once it is done. */
  runVerb(run) {
    return ["paid", "cancelled"].includes(this.runState(run)) ? "View" : "Review";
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
        label: "Payment runs", open: true, worklist: true, empty: "No payment runs",
        columns: [{ key: "run", label: "Number", type: "doc" }, { key: "owner", label: "Waiting for", type: "person" },
          { key: "date", label: "Pay date", type: "date" }, { key: "invoices", label: "Invoices", type: "qty" },
          { key: "status", label: "Status", type: "status" }, { key: "amount", label: "Amount", type: "money" }, UI.nextStepColumn()],
        rows: shown.map((row) => ({
          key: row.id, values: { date: row.run_date, invoices: row.invoices, amount: row.total, owner: row.next_approver || "" },
          cells: { run: UI.documentNumber(row.id, { href: PaymentsView.runHref(row.id) }),
            owner: row.status === "proposed" && row.next_approver ? UI.tableText(row.next_approver) : "—",
            date: row.run_date, invoices: this.esc(row.invoices ?? 0), amount: UI.listMoney(row.total), status: this.runPill(row),
            actions: UI.nextStep(this.runVerb(row), { href: PaymentsView.runHref(row.id) } ) },
        })),
      });
      UI.bindTable(host, { onOpen: (id) => { window.location.hash = PaymentsView.runHref(id); } });
    };
    draw();
  },

  // ------------------------------------------------------------------ Bank changes

  /** The call-back state: a chip while it waits (someone must call), plain words once done. */
  callback(row, mustAct = true) {
    // the same words as the record header: after the call-back it waits for the verification
    return UI.statusChip(row.callback_at ? "Waiting for verification" : "Waiting for call-back", "waiting",
      { act: mustAct, reason: FinKit.hint("bank_checks") });
  },

  bankChanges(container, body, changes, params) {
    if (params.change) {
      container.querySelector("#payTabs").innerHTML = "";
      void this.bankChange(container, body, changes, params.change);
      return;
    }
    const mayReview = Auth.can("supplier.verify_bank");
    body.innerHTML = UI.dataTable({
      label: FinKit.label("bank_checks"), empty: "No bank accounts waiting to be checked", open: true, worklist: true,
      columns: [{ key: "supplier", label: UI.label("supplier", "Supplier") }, { key: "old", label: "Old account", width: 130 },
        { key: "new", label: "New account", width: 130 }, { key: "by", label: "Requested by", type: "person" },
        { key: "date", label: "Date", type: "date" }, { key: "status", label: "Status", type: "status" }, UI.nextStepColumn()],
      rows: changes.map((row) => ({
        key: row.key, values: { date: row.submitted_at, status: row.callback_at ? "done" : "waiting" },
        cells: { supplier: UI.tableText(row.supplier), old: this.esc(row.old_account || "—"), new: this.esc(row.new_account),
          by: UI.tableText(row.requested_by), date: FinKit.day(row.submitted_at), status: this.callback(row, mayReview),
          actions: UI.nextStep(mayReview ? "Verify" : "View", { href: this.href("bank", { change: row.key }) }) },
      })),
    });
    UI.bindTable(body, { onOpen: (key) => { window.location.hash = this.href("bank", { change: key }); } });
  },

  /** Requested › Call-back › Verified: the call-back is made on the number already on file, then a second person verifies. */
  bankTrail(row) {
    const steps = [
      { name: "Requested", done: true, lines: row.submitted_at ? [UI.date(FinKit.day(row.submitted_at), { short: true })] : [] },
      { name: row.callback_at ? "Call-back done" : "Call-back", done: Boolean(row.callback_at),
        title: "Call the supplier on the number already on file" },
      { name: "Verification", done: false },
    ];
    return FinKit.trail(steps, row.callback_at ? 2 : 1, "Bank account check progress");
  },

  /** The facts of one bank change that every reader of the list may see (the accounts are masked). */
  bankFacts(row) {
    return [["Old account", this.esc(row.old_account || "None on file")], ["New account", this.esc(row.new_account)],
      ["IFSC", this.esc(row.ifsc || "")], ["Requested by", this.esc(row.requested_by || "")],
      ["Date", row.submitted_at ? UI.listDate(FinKit.day(row.submitted_at)) : ""]];
  },

  /**
   * One bank account check on its own page: the header, then Checks (both accounts, the call-back and the verification,
   * as PaymentsView draws them) and History from the change's own timeline. A reader without the verify right sees
   * the details and History, with no controls.
   */
  async bankChange(container, body, changes, key) {
    const turn = Router.turn;
    const row = changes.find((entry) => entry.key === key);
    const back = UI.backLink(this.href("bank"), FinKit.label("bank_checks"));
    if (!row) { body.innerHTML = back + UI.emptyState({ title: "This bank account is no longer waiting to be checked", compact: true }); return; }
    const history = DocTimeline.tab(`/api/supplier-bank-changes/${encodeURIComponent(row.candidate_id)}/timeline`, "Nothing has happened to this bank account yet.", String(row.candidate_id));
    const mayVerify = Auth.can("supplier.verify_bank");
    const header = (extra = {}) => UI.recordHeader({
      number: row.supplier_code, title: row.supplier,
      status: UI.statusChip(row.callback_at ? "Waiting for verification" : "Waiting for call-back", "waiting", { act: true, reason: FinKit.hint("bank_checks") }),
      facts: this.bankFacts(row), trail: this.bankTrail(row), ...extra,
    });
    const draw = (tabs, wire) => {
      body.innerHTML = back + header() + `<section class="card rec-doc-tabs">${UI.tabs("bankTabs", tabs, "checks")}</section>`;
      DocTimeline.mountIn(body);
      wire?.();
    };
    if (!mayVerify) {
      draw([{ key: "checks", label: "Details", html: UI.facts(this.bankFacts(row)) }, history]);
      return;
    }
    body.innerHTML = back + UI.loadingState(4, "Loading the bank account check");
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
      draw([{ key: "checks", label: "Checks", html: `<div class="u-stack">${options.insight}${options.items}${options.body}${options.footer}</div>` }, history],
        () => PaymentsView.wireBankReview(body, detail, container, { href: this.href("bank"), reload: () => this.page(container, { view: "bank" }) }));
    } catch (error) {
      if (body.isConnected) body.innerHTML = back + (error.status === 403 ? UI.noAccess({ what: "bank account checks", error })
        : UI.errorState({ title: "This bank account check could not load" }));
    }
  },

  // ------------------------------------------------------------------ a payment run, as a page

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
  },

  /** The one button of a payment in a run: Confirm to record it paid, Review to correct it or look at a failed one, else View. */
  paymentStep(payment, run, mayRecord) {
    const first = payment.invoices?.[0];
    const open = first ? PaymentsView.invoiceHref(first.id) : "#/payments/advances";
    if (["failed", "reversed"].includes(payment.status)) return UI.nextStep("Review", { href: this.href("to-pay"), title: "The invoices are back in To pay; check the bank account first" });
    if (mayRecord && payment.status === "in_file") return UI.nextStep("Confirm", { data: { recordOpen: payment.id }, title: "Record that the bank paid it" });
    if (mayRecord && ["recorded", "settled"].includes(payment.status)) return UI.nextStep("Review", { data: { recordOpen: payment.id }, title: "Correct the payment" });
    return UI.nextStep("View", { href: open });
  },

  /** One line per payment: what it pays, its state, and the one thing to do next. */
  paymentRows(run) {
    const mayRecord = Boolean(run.can_record) && PaymentsView.canRecord();
    return UI.dataTable({
      label: "Payments in this run", empty: "No payments in this run", worklist: true,
      columns: [{ key: "supplier", label: UI.label("supplier", "Supplier") }, { key: "invoice", label: "Invoice", type: "doc" },
        { key: "account", label: "Account", width: 100 },
        { key: "utr", label: "Bank reference", width: 130 }, { key: "status", label: "Status", type: "status" },
        { key: "tax", label: "Tax at source", type: "money" }, { key: "amount", label: "Amount", type: "money" }, UI.nextStepColumn()],
      rows: (run.payments || []).map((payment) => {
        const state = PaymentsView.paymentState(payment, run);
        const first = payment.invoices?.[0];
        const more = payment.invoices?.length > 1 ? ` + ${payment.invoices.length - 1} more` : "";
        const failed = ["failed", "reversed"].includes(payment.status);
        return {
          key: payment.id, values: { supplier: payment.supplier, amount: payment.amount, tax: payment.tds },
          cells: {
            supplier: UI.tableText(payment.supplier, "", [payment.supplier, payment.msme ? "Small supplier" : ""].filter(Boolean).join(" · ")),
            invoice: first ? `<span title="Supplier's invoice ${this.esc(first.number || "")}${this.esc(more)}">${PaymentsView.invoiceLink(first.id)}</span>`
              : payment.po_no ? `<span title="Advance on ${this.esc(payment.po_no)}">${PaymentsView.docNo(payment.po_no)}</span>` : PaymentsView.docNo(payment.id),
            account: `<span title="${this.esc(String(payment.mode || "").toUpperCase())}">${this.esc(payment.account_mask || "—")}</span>`,
            utr: payment.utr ? PaymentsView.docNo(payment.utr) : "—",
            status: UI.statusChip(PaymentsView.STATUS[state] || state, failed ? "blocked" : "draft", { act: failed, reason: payment.fail_reason || "" }),
            tax: Number(payment.tds) ? `<span title="${this.esc(FinKit.hint("tax_at_source"))}">${UI.listMoney(payment.tds)}</span>` : "—",
            amount: UI.listMoney(payment.amount), actions: this.paymentStep(payment, run, mayRecord),
          },
        };
      }),
    });
  },

  /** The Tracker of a run: its invoices and its payments with the bank's state (the buying-case tree has no run step). */
  runTracker(run) {
    const P = PaymentsView;
    const seen = new Set();
    const invoices = (run.payments || []).flatMap((payment) => payment.invoices || []).filter((entry) => !seen.has(entry.id) && seen.add(entry.id));
    return UI.trackerTree({ label: "Documents of this payment run", steps: [
      { key: "invoice", name: "Invoices", docs: invoices.map((entry) => ({ no: entry.id, href: InvoicesView.canView() ? P.invoiceHref(entry.id) : "",
        label: entry.number ? `Supplier's invoice ${entry.number}` : "", status: "In this run" })) },
      { key: "payment", name: "Payment", docs: [
        { no: run.id, label: "Payment run", status: P.STATUS[this.runState(run)] || this.RUN_STATES.find(([key]) => key === this.runState(run))?.[1], date: run.run_date, current: true },
        ...(run.payments || []).map((payment) => ({ no: payment.id, label: payment.supplier, status: P.STATUS[P.paymentState(payment, run)] || "", date: payment.value_date || payment.settled_at?.slice(0, 10) })),
      ] },
    ] });
  },

  drawRun(container, run, payment) {
    const P = PaymentsView;
    const reload = () => this.run(container, run.id, payment);
    const controls = P.runControls(run, { preview: false });
    const head = P.runHeaderActions(controls, run);
    const failed = (run.payments || []).filter((entry) => ["failed", "reversed"].includes(entry.status));
    const approvals = (run.steps || []).map((step) => ({ ...step, status: step.approved_at ? "approved" : "pending" }));
    const forms = (run.payments || []).map((entry) => {
      const html = P.paymentForms(entry, run);
      return html && `<div data-pay-form-for="${this.esc(entry.id)}" hidden>${html}</div>`;
    }).join("");
    const statement = P.statementImport(run);
    const tabs = [
      { key: "payments", label: "Payments", count: (run.payments || []).length, html: `${failed.length ? UI.callout("warning", "Payment failed", `<ul class="u-plain-list">${failed.map((entry) =>
        `<li>${this.esc(entry.supplier)} · ${this.esc(entry.fail_reason || "Returned by the bank")}</li>`).join("")}</ul>
        <p><a href="${this.esc(this.href("bank"))}">Check the supplier's bank account</a> · <a href="${this.esc(this.href("to-pay"))}">Pay again from To pay</a></p>`) : ""}
        <div data-run-items>${this.paymentRows(run)}</div>${forms}${statement ? `<div class="fin-gap-top">${UI.card({ title: "Bank statement", body: statement })}</div>` : ""}
        ${(run.removed || []).length ? UI.card({ title: "Left out", body: `<ul class="u-plain-list">${run.removed.map((item) =>
          `<li>${P.docNo(item.item)} · ${this.esc(item.reason)}</li>`).join("")}</ul>` }) : ""}` },
      { key: "approval", label: "Approval", html: approvals.length ? UI.approvalSteps(approvals, { pending: "Waiting", approved: "Approved", rejected: "Rejected" })
        : UI.recordEmpty("No approval steps.") },
      { key: "file", label: "Bank file", html: `${P.bankFilePanel(run)}${run.has_file ? "" : UI.recordEmpty("No bank file yet.")}` },
      { key: "tracker", label: "Tracker", html: `<div class="card trk">${this.runTracker(run)}</div>` },
      { key: "history", label: "History", html: `<div data-run-history></div><div data-payment-decisions></div><div data-record-activity></div>` },
    ];
    container.innerHTML = `${UI.backLink(this.href("runs"), "Payments")}
      <div class="rec-page">
      ${UI.recordHeader({
        number: run.id, title: "Payment run", value: UI.listMoney(run.total), status: this.runPill(run, { header: true }),
        facts: [["Pay date", UI.listDate(run.run_date)], ["Invoices", String(this.invoiceCount(run))],
          ["Tax at source", `<span title="${this.esc(FinKit.hint("tax_at_source"))}">${UI.listMoney(run.totals?.tds || "0")}</span>`],
          run.status === "proposed" && P.pendingApprover(run) ? ["Waiting for", this.esc(P.pendingApprover(run))]
            : ["Proposed by", run.automatic ? UI.automatedAction(run.id) : run.proposed_by ? this.esc(UI.person(run.proposed_by, "", "")) : ""]],
        trail: P.runStage(run), primary: head.primary, more: head.more,
      })}
      ${P.runTaxHold(run)}
      ${controls.approvalFields ? UI.decisionBar({ label: "Payment run actions", fields: controls.approvalFields, actions: head.code }) : ""}
      ${Object.entries(head.confirm).map(([key, button]) => `<div data-reason-box="${key}" hidden>${UI.decisionBar({ label: "Reason",
        fields: controls.reasons.split("</label>").filter((html) => html.includes(`data-reason-field="${key}"`)).map((html) => html + "</label>").join(""),
        actions: `<button type="button" class="btn btn-sm" data-reason-close>Keep run</button>${button}` })}</div>`).join("")}
      <div id="runNote" class="field-error text-sm" role="status"></div>
      ${run.cancel_reason ? UI.callout("warning", "Run cancelled", `<p>${this.esc(run.cancel_reason)}</p>`) : ""}
      <section class="card rec-doc-tabs">${UI.tabs("runTabs", tabs, "payments")}</section></div>`;
    const note = container.querySelector("#runNote");
    P.mountRunActivity(container, run);
    P.wireRun(container, run, note, reload);
    P.wirePaymentActions(container, run, note, reload);
    UI.bindTable(container.querySelector("[data-run-items]"));
    // Reject and Cancel under More open their reason first; the red button beside it does the deed
    ["rejectRun", "cancelRun"].forEach((key) => container.querySelector(`#${key}Open`)?.addEventListener("click", (event) => {
      event.target.closest("details")?.removeAttribute("open");
      container.querySelectorAll("[data-reason-box]").forEach((box) => { box.hidden = box.dataset.reasonBox !== key; });
      container.querySelector(`[data-reason-box="${key}"] input`)?.focus();
    }));
    container.querySelectorAll("[data-reason-close]").forEach((button) => button.addEventListener("click", () => {
      button.closest("[data-reason-box]").hidden = true;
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
