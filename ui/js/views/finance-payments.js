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
  VIEWS: [["to-pay", "To pay"], ["runs", "Payment runs"], ["tds", "Tax at source"], ["bank", "Bank account checks"]],
  // old sub-paths and the tab each now shows
  ALIASES: { due: "to-pay", "to-pay": "to-pay", runs: "runs", tds: "tds", bank: "bank", "bank-verification": "bank" },
  BUCKETS: [["overdue", "Overdue"], ["this_week", "This week"], ["next_week", "Next week"], ["later", "Later"]],
  RUN_STATES: [["proposed", "Waiting for approval"], ["failed", "Returned by the bank"], ["approved", "Approved"], ["file_generated", "In the bank file"],
    ["part_paid", "Part paid"], ["reversed", "Reversed"], ["paid", "Paid"], ["cancelled", "Cancelled"]],
  RUN_TONES: { proposed: "waiting", approved: "approved", file_generated: "sent", paid: "paid", failed: "rejected", cancelled: "draft",
    part_paid: "waiting", reversed: "rejected" },
  NEEDS: ["proposed", "failed", "part_paid", "reversed"], // a person must act: approve, or pay what came back again

  esc(value) { return escapeHtml(value); },
  href(view, extra = {}) {
    const query = new URLSearchParams({ view, ...extra });
    return `#/payments?${query}`;
  },

  /** Which tab a request asks for: the `view` query, else an old sub-path (`#/payments/due`, `/runs`, ...). */
  viewOf({ view, id }) {
    return this.ALIASES[view] || this.ALIASES[id] || "to-pay";
  },

  sumMoney(values) { return FinKit.sumMoney(values); },

  // ------------------------------------------------------------------ the page

  /** The tabs this person may open, in the one row: To pay, Payment runs, Tax at source, Bank account checks. */
  visibleViews() {
    const reads = PaymentsView.canRead();
    return this.VIEWS.filter(([key]) => (key === "tds" ? Auth.can("tds.confirm") : reads));
  },

  async page(container, params = {}) {
    const turn = Router.turn;
    FinKit.styles();
    const visible = this.visibleViews();
    const asked = params.change ? "bank" : this.viewOf(params);
    const view = visible.some(([key]) => key === asked) ? asked : visible[0]?.[0] || "to-pay";
    container.innerHTML = `${FinKit.listHead("Payments")}<div id="payTabs"></div>
      <div id="payBody">${UI.loadingState(4, "Loading payments")}</div>`;
    const tabs = container.querySelector("#payTabs");
    const body = container.querySelector("#payBody");
    const reads = PaymentsView.canRead();
    let toPay = { rows: [] };
    let changes = [];
    let taxRows = [];
    let runs = [];
    try {
      [toPay, changes, runs, taxRows] = await Promise.all([
        reads ? API.getJSON("/api/payment-runs/to-pay") : toPay, reads ? API.getJSON("/api/supplier-bank-changes") : changes,
        reads ? API.getJSON("/api/payment-runs") : runs, Auth.can("tds.confirm") ? API.getJSON("/api/tds?status=proposed").catch(() => []) : taxRows,
      ]);
    } catch (error) {
      if (container.isConnected && turn === Router.turn) container.innerHTML = error.status === 403
        ? UI.noAccess({ what: "payments", error }) : UI.errorState({ title: "Payments could not load" });
      return;
    }
    if (!container.isConnected || turn !== Router.turn) return;
    const needsYou = runs.filter((run) => this.NEEDS.includes(this.runState(run))).length;
    const draw = (key) => {
      tabs.innerHTML = FinKit.pageTabs(visible.map(([name, label]) => ({
        key: name, label, count: { "to-pay": toPay.rows.length, runs: needsYou, tds: taxRows.length, bank: changes.length }[name] || "",
      })), key, "Payments sections");
      FinKit.bindPageTabs(tabs, (next) => {
        Router.rememberFilters({ view: next === "to-pay" ? null : next, change: null, filter: null });
        draw(next);
      });
      if (key === "to-pay") this.toPay(body, toPay, params);
      else if (key === "runs") void this.runs(body, params, runs);
      else if (key === "tds") void PaymentsView.tds(container, body);
      else this.bankChanges(container, body, changes, params, toPay);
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
          { key: "due", label: "Pay by", type: "date" }, { key: "status", label: "Status", type: "status" },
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
    if (["part_paid", "reversed"].includes(run.shown?.status)) return run.shown.status;
    if (PaymentsView.returnedCount(run) && ["approved", "file_generated", "paid"].includes(run.status)) return "failed";
    return run.status === "proposed" || run.status === "approved" || run.status === "file_generated" || run.status === "paid"
      ? run.status : "proposed";
  },
  /** A run's status: a pill only while it waits for approval or the bank sent a payment back; every other state is plain words. */
  runPill(run, { header = false, reason = "" } = {}) {
    const key = this.runState(run);
    const label = this.RUN_STATES.find(([name]) => name === key)[1];
    return UI.statusChip(label, this.RUN_TONES[key], { act: header || ["proposed", "failed"].includes(key), reason });
  },

  /** The word on a run's button: Review while a person must act (approve, a returned payment), View otherwise. */
  runVerb(run) {
    return this.NEEDS.includes(this.runState(run)) ? "Review" : "View";
  },

  /** Who a run pays, from its payments: two names, then "and 3 more". Read once per run and kept. */
  runNames: new Map(),
  async readRunNames(ids, paint) {
    const queue = ids.filter((id) => !this.runNames.has(id));
    for (const id of ids.filter((entry) => this.runNames.has(entry))) paint(id, this.runNames.get(id));
    const next = async () => {
      while (queue.length) {
        const id = queue.shift();
        try {
          const run = await API.getJSON(`/api/payment-runs/${encodeURIComponent(id)}`);
          const names = [...new Set((run.payments || []).map((payment) => payment.supplier).filter(Boolean))];
          this.runNames.set(id, names);
          paint(id, names);
        } catch { /* the cell keeps its dash */ }
      }
    };
    await Promise.all([next(), next(), next(), next()]);
  },
  namesText(names) {
    if (!names.length) return "—";
    return names.length <= 2 ? names.join(" and ") : `${names.slice(0, 2).join(", ")} and ${names.length - 2} more`;
  },

  async runs(body, { filter } = {}, preloaded = null) {
    let rows = preloaded;
    if (!rows) {
      body.innerHTML = UI.loadingState(4, "Loading payment runs");
      try {
        rows = await API.getJSON("/api/payment-runs");
      } catch (error) {
        if (body.isConnected) body.innerHTML = error.status === 403 ? UI.noAccess({ what: "payment runs", error })
          : UI.errorState({ title: "Payment runs could not load" });
        return;
      }
    }
    if (!body.isConnected) return;
    const isNeeds = (row) => this.NEEDS.includes(this.runState(row));
    const needs = rows.filter(isNeeds).length;
    const keys = ["needs", ...this.RUN_STATES.map(([key]) => key), "all"];
    // the list opens on the runs that need a person; with none it opens on All
    let active = keys.includes(filter) ? filter : needs ? "needs" : "all";
    let query = "";
    const matches = (row, key) => key === "all" || (key === "needs" ? isNeeds(row) : this.runState(row) === key);
    body.innerHTML = `<div data-run-toolbar></div><div class="card" data-run-table></div>`;
    const bar = body.querySelector("[data-run-toolbar]");
    const host = body.querySelector("[data-run-table]");
    const draw = () => {
      const count = (key) => rows.filter((row) => matches(row, key)).length;
      const items = [
        needs ? { key: "needs", label: "Needs you", count: needs, active: active === "needs" } : null,
        ...this.RUN_STATES.filter(([key]) => count(key)).map(([key, label]) => ({ key, label, count: count(key), active: active === key })),
        { key: "all", label: "All", count: rows.length, active: active === "all" },
      ].filter(Boolean);
      bar.innerHTML = FinKit.listToolbar({
        chips: UI.filterChips({ label: "Payment run status", items }),
        search: `<label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search payment runs</span>
          <input type="search" placeholder="Run, invoice or supplier" data-run-search value="${this.esc(query)}"></label>`,
      });
      UI.bindFilterChips(bar, (key) => {
        active = key;
        Router.rememberFilters({ filter: key === "needs" ? null : key });
        draw();
        bar.querySelector(`[data-filter-key="${key}"]`)?.focus();
      });
      const search = bar.querySelector("[data-run-search]");
      UI.bindSearch(search, (value) => { query = value; drawTable(); search.focus(); });
      drawTable();
    };
    const drawTable = () => {
      const lower = query.toLowerCase();
      const shown = rows.filter((row) => matches(row, active)
        && (!lower || [row.id, ...(this.runNames.get(row.id) || [])].join(" ").toLowerCase().includes(lower)));
      host.innerHTML = FinKit.table({
        label: "Payment runs", open: true, worklist: true, emptyText: active === "needs" ? "No payment run needs you." : "No payment runs.",
        columns: [{ key: "run", label: "Run no.", type: "doc" }, { key: "paying", label: "Paying" }, { key: "by", label: "Proposed by", type: "person" },
          { key: "date", label: "Pay date", type: "date" }, { key: "status", label: "Status", type: "status" },
          { key: "amount", label: "Amount", type: "money" }, UI.nextStepColumn()],
        rows: shown.map((row) => ({
          key: row.id, values: { date: row.run_date, amount: row.total, paying: (this.runNames.get(row.id) || []).join(" ") },
          cells: { run: UI.documentNumber(row.id, { href: PaymentsView.runHref(row.id) }),
            paying: `<span class="suite-cell-text" data-paying="${this.esc(row.id)}">…</span>`,
            by: row.automatic ? UI.automatedAction(row.id) : UI.tableText("Finance"),
            date: row.run_date, amount: UI.listMoney(row.total),
            status: this.runPill(row, { reason: row.status === "proposed" && row.next_approver ? `Waiting for ${row.next_approver}` : this.runState(row) === "failed" ? "The bank returned a payment of this run" : row.shown?.note || "" }),
            actions: UI.nextStep(this.runVerb(row), { href: PaymentsView.runHref(row.id) }) },
        })),
        foot: shown.length ? { paying: "Total", amount: FinKit.totalMoney(shown.map((row) => row.total)) } : null,
      });
      UI.bindTable(host, { onOpen: (id) => { window.location.hash = PaymentsView.runHref(id); } });
      void this.readRunNames(shown.map((row) => row.id), (id, names) => {
        const cell = host.querySelector(`[data-paying="${CSS.escape(id)}"]`);
        if (cell) { const text = this.namesText(names); cell.textContent = text; cell.title = names.join(", "); cell.closest("td")?.setAttribute("title", names.join(", ")); }
      });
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

  bankChanges(container, body, changes, params, toPay = { rows: [] }) {
    if (params.change) {
      container.querySelector("#payTabs").innerHTML = "";
      void this.bankChange(container, body, changes, params.change);
      return;
    }
    const mayReview = Auth.can("supplier.verify_bank");
    // what is due to each supplier while its change waits: its approved invoices in To pay
    const due = (code) => FinKit.sumMoney(toPay.rows.filter((row) => row.supplier_code === code).map((row) => row.amount));
    let query = "";
    body.innerHTML = `<div data-bank-bar></div><div class="card" data-bank-table></div>`;
    const bar = body.querySelector("[data-bank-bar]");
    const host = body.querySelector("[data-bank-table]");
    const draw = () => {
      const lower = query.toLowerCase();
      const shown = changes.filter((row) => !lower || [row.supplier, row.supplier_code].join(" ").toLowerCase().includes(lower));
      host.innerHTML = FinKit.table({
        label: FinKit.label("bank_checks"), emptyText: "No bank account change waits for a check.", open: true, worklist: true,
        columns: [UI.supplierIdColumn("code"), { key: "supplier", label: UI.label("supplier", "Supplier") },
          { key: "old", label: "Account now", type: "person" }, { key: "new", label: "New account", type: "person" },
          { key: "date", label: "Asked on", type: "date" }, { key: "status", label: "Status", type: "status" },
          { key: "due", label: "Due to them", type: "money" }, UI.nextStepColumn()],
        rows: shown.map((row) => ({
          key: row.key, values: { date: row.submitted_at, status: row.callback_at ? "done" : "waiting", due: due(row.supplier_code) },
          cells: { code: UI.supplierIdCell(row.supplier_code), supplier: UI.tableText(row.supplier),
            old: UI.tableText(row.old_account || "—", "", row.old_account ? "The account payments go to now" : "No account on file"),
            new: UI.tableText(row.new_account, "", row.ifsc ? `IFSC ${row.ifsc}` : ""),
            date: FinKit.day(row.submitted_at), status: this.callback(row, mayReview),
            due: UI.listMoney(due(row.supplier_code)),
            actions: UI.nextStep(mayReview ? "Verify" : "View", { href: this.href("bank", { change: row.key }) }) },
        })),
        foot: shown.length ? { supplier: "Total", due: FinKit.totalMoney(shown.map((row) => due(row.supplier_code))) } : null,
      });
      UI.bindTable(host, { onOpen: (key) => { window.location.hash = this.href("bank", { change: key }); } });
    };
    bar.innerHTML = FinKit.listToolbar({
      chips: UI.filterChips({ label: "Bank account check views", items: [{ key: "verify", label: "To verify", count: changes.length, active: true }] }),
      search: `<label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search bank account checks</span>
        <input type="search" placeholder="Supplier" data-bank-search></label>`,
    });
    UI.bindSearch(bar.querySelector("[data-bank-search]"), (value) => { query = value; draw(); });
    draw();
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
    let phone = "";
    const header = (extra = {}) => UI.recordHeader({
      number: row.supplier_code, title: row.supplier,
      more: mayVerify ? [UI.moreItem("Reject the change", { id: "bankRejectOpen", icon: "circle-x", danger: true })] : [],
      status: UI.statusChip(row.callback_at ? "Waiting for verification" : "Waiting for call-back", "waiting", { act: true, reason: FinKit.hint("bank_checks") }),
      facts: phone ? [...this.bankFacts(row).filter(([label]) => label !== "IFSC"), ["Number to call", this.esc(phone)]] : this.bankFacts(row),
      trail: this.bankTrail(row), ...extra,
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
      phone = profile.fields?.phone || "";
      const detail = { supplier: { id: row.supplier_code, name: row.supplier }, candidate_id: row.candidate_id,
        account_mask: row.new_account, ifsc: row.ifsc, evidence_id: row.evidence_id, submitted_at: row.submitted_at,
        methods: profile.bank_methods || [], currentBank: profile.bank?.verified ? profile.bank : null,
        contactPhone: profile.fields?.phone, review };
      const options = PaymentsView.bankReview(detail, { rejectInMore: true });
      draw([{ key: "checks", label: "Checks", html: `<div class="u-stack">${options.insight}${options.items}${options.body}${options.footer}</div>` }, history],
        () => {
          PaymentsView.wireBankReview(body, detail, container, { href: this.href("bank"), reload: () => this.page(container, { view: "bank" }) });
          // Reject is a row under More: it opens the reason beside the check
          body.querySelector("#bankRejectOpen")?.addEventListener("click", (event) => {
            event.target.closest("details")?.removeAttribute("open");
            const box = body.querySelector("[data-bank-reject-box]");
            if (!box) return;
            box.hidden = false;
            box.querySelector("details")?.setAttribute("open", "");
            box.querySelector("input")?.focus();
          });
        });
    } catch (error) {
      if (body.isConnected) body.innerHTML = back + (error.status === 403 ? UI.noAccess({ what: "bank account checks", error })
        : UI.errorState({ title: "This bank account check could not load" }));
    }
  },

  // ------------------------------------------------------------------ a payment run, as a page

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

  /** The one button of a payment in a run: Confirm to record it paid, Review to correct it, else View. A returned payment opens its invoice (the run never pays it again). */
  paymentStep(payment, run, mayRecord) {
    const first = payment.invoices?.[0];
    const open = first ? PaymentsView.invoiceHref(first.id) : "#/payments/advances";
    if (["failed", "reversed"].includes(payment.status)) return UI.nextStep("Review", { href: open, title: "Open the invoice: the bank details come first" });
    if (mayRecord && payment.status === "in_file") return UI.nextStep("Confirm", { data: { recordOpen: payment.id }, title: "Record that the bank paid it" });
    if (mayRecord && ["recorded", "settled"].includes(payment.status)) return UI.nextStep("Review", { data: { recordOpen: payment.id }, title: "Correct the payment" });
    return UI.nextStep("View", { href: open });
  },

  /** One line per payment: Bank reference, Tax at source, Interest and Status only when some payment has them. */
  paymentRows(run) {
    const mayRecord = Boolean(run.can_record) && PaymentsView.canRecord();
    const payments = run.payments || [];
    const has = (key) => payments.some((payment) => (key === "utr" ? payment.utr : Number(payment[key])));
    const afterFile = !["proposed", "approved"].includes(run.status);
    const columns = [{ key: "supplier", label: UI.label("supplier", "Supplier") }, { key: "invoice", label: "Invoice", type: "doc" },
      { key: "payby", label: "Pay by", type: "date" }, { key: "account", label: "Account", type: "person" },
      ...(has("utr") ? [{ key: "utr", label: "Bank reference", type: "person" }] : []),
      ...(has("tds") ? [{ key: "tax", label: "Tax at source", type: "money" }] : []),
      ...(has("interest") ? [{ key: "interest", label: "Interest", type: "money" }] : []),
      ...(afterFile ? [{ key: "status", label: "Status", type: "status" }] : []),
      { key: "amount", label: "To pay", type: "money" }, UI.nextStepColumn()];
    const foot = { supplier: "Total", amount: FinKit.totalMoney(payments.map((payment) => payment.amount)) };
    if (has("tds")) foot.tax = FinKit.totalMoney(payments.map((payment) => payment.tds));
    if (has("interest")) foot.interest = FinKit.totalMoney(payments.map((payment) => payment.interest));
    return FinKit.table({
      label: "Payments in this run", emptyText: "No payments in this run.", worklist: true, columns, foot: payments.length ? foot : null,
      rows: payments.map((payment) => {
        const state = PaymentsView.paymentState(payment, run);
        const first = payment.invoices?.[0];
        const more = payment.invoices?.length > 1 ? ` + ${payment.invoices.length - 1} more` : "";
        const failed = ["failed", "reversed"].includes(payment.status);
        const late = payment.due_date && payment.due_date < run.run_date;
        const interest = Number(payment.interest) ? `<span class="is-late" title="Interest for paying after the MSMED Act limit, worked out by the system">${UI.listMoney(payment.interest)}</span>` : "—";
        return {
          key: payment.id, values: { supplier: payment.supplier, amount: payment.amount, tax: payment.tds, interest: payment.interest, payby: payment.due_date },
          cells: {
            supplier: UI.tableText(payment.supplier, "", [payment.supplier, payment.msme ? "Small supplier (MSMED Act)" : ""].filter(Boolean).join(" · ")) + PaymentsView.bankChip(payment),
            invoice: first ? `<span title="Supplier's invoice ${this.esc(first.number || "")}${this.esc(more)}">${PaymentsView.invoiceLink(first.id)}</span>`
              : payment.po_no ? `<span title="Advance on ${this.esc(payment.po_no)}">${PaymentsView.docNo(payment.po_no)}</span>` : PaymentsView.docNo(payment.id),
            payby: payment.due_date ? `<span${late ? ' class="is-late"' : ""}>${this.esc(UI.listDate(payment.due_date))}</span>` : "—",
            account: `<span title="${this.esc(String(payment.mode || "").toUpperCase())}">${this.esc(payment.account_mask || "—")}</span>`,
            utr: payment.utr ? PaymentsView.docNo(payment.utr) : "—",
            status: UI.statusChip(PaymentsView.STATUS[state] || state, failed ? "rejected" : "draft", { act: failed, reason: payment.fail_reason || "" }),
            tax: Number(payment.tds) ? `<span title="${this.esc(FinKit.hint("tax_at_source"))}">${UI.listMoney(payment.tds)}</span>` : "—",
            interest,
            amount: Number(payment.interest) ? `<span title="Invoice ${this.esc(UI.money(payment.invoice_total, true))} + interest ${this.esc(UI.money(payment.interest, true))}">${UI.listMoney(payment.amount)}</span>` : UI.listMoney(payment.amount),
            actions: this.paymentStep(payment, run, mayRecord),
          },
        };
      }),
    });
  },

  /** The bank file as a table people can read: the file's own columns in words, account numbers masked. */
  bankFileTable(csv) {
    const lines = String(csv || "").trim().split(/\r?\n/).map((line) => line.match(/("([^"]|"")*"|[^,]*)(,|$)/g)?.map((cell) => cell.replace(/,$/, "").replace(/^"|"$/g, "").replace(/""/g, '"')) || []);
    const [head = [], ...body] = lines.filter((line) => line.length);
    const labels = { payment_no: "Payment no.", beneficiary: "Beneficiary", account_no: "Account", ifsc: "IFSC", amount: "Amount", mode: "Mode", reference: "Reference" };
    const money = (key) => key === "amount";
    return FinKit.table({
      label: "Bank file", worklist: true, emptyText: "The bank file has no payments.",
      columns: head.map((key, index) => ({ key: `c${index}`, label: labels[key] || Terms.plain(key), sort: false,
        ...(money(key) ? { type: "money" } : key === "payment_no" ? { type: "doc" } : {}) })),
      rows: body.map((cells, row) => ({ key: row, cells: Object.fromEntries(head.map((key, index) => {
        const value = cells[index] ?? "";
        return [`c${index}`, key === "account_no" && value ? `••••${this.esc(value.slice(-4))}` : money(key) && value ? UI.listMoney(value) : this.esc(value)];
      })) })),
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

  /** The trail of a run: Proposed, Approval, Bank file, Sent to bank, Paid. A returned payment stops it at Sent to bank. */
  runSteps(run, returned) {
    const P = PaymentsView;
    const day = (iso) => iso ? UI.date(iso, { short: true }) : "";
    const who = run.automatic ? `${UI.autopilotStar()}Autopilot` : this.esc(UI.person(run.proposed_by, "", "Finance"));
    const proposed = { name: "Proposed", state: "done", lines: [day(run.created_at), who] };
    if (run.status === "cancelled") return [proposed, { name: "Cancelled", state: "stop", lines: [{ text: this.esc(run.cancel_reason || ""), title: run.cancel_reason || "" }] }];
    const rank = { proposed: 1, approved: 2, file_generated: 3, paid: 4 }[run.status] ?? 1;
    const settled = (run.payments || []).filter((payment) => payment.status === "settled");
    const allPaid = settled.length && settled.length === (run.payments || []).filter((payment) => Number(payment.amount)).length;
    const approver = run.awaiting_review ? "Finance review first" : P.pendingApprover(run);
    const steps = [proposed,
      { name: "Approval", state: rank > 1 ? "done" : "now",
        lines: rank > 1 ? [day(run.approved_at), this.esc(UI.person(run.approved_by, "", ""))] : [run.needs_code && run.can_approve ? "Code needed" : "", approver ? this.esc(UI.withWho(approver)) : ""] },
      { name: "Bank file", state: rank > 2 ? "done" : rank === 2 ? "now" : "todo", lines: [] }];
    if (returned) {
      const first = (run.payments || []).find((payment) => ["failed", "reversed"].includes(payment.status));
      const reason = String(first?.fail_reason || "Returned by the bank").replace(/^Bank returned the transfer\.\s*/i, "");
      steps.push({ name: "Sent to bank", state: "stop", lines: [{ text: `Returned ${day(first?.value_date || run.run_date)}`, tone: "red" }, { text: this.esc(reason), tone: "red", title: first?.fail_reason || "" }] });
      return steps;
    }
    steps.push({ name: "Sent to bank", state: rank > 3 ? "done" : rank === 3 ? "now" : "todo", lines: [] },
      { name: "Paid", state: allPaid ? "done" : rank === 4 ? "now" : "todo", lines: [] });
    return steps;
  },

  /** The one sentence under the trail. */
  runSentence(run, returned) {
    const P = PaymentsView;
    const approver = P.pendingApprover(run);
    const late = (run.payments || []).filter((payment) => Number(payment.interest));
    if (run.status === "cancelled") return `<b>Cancelled</b>${run.cancel_reason ? ` · ${this.esc(run.cancel_reason)}` : ""}`;
    if (returned) {
      const first = (run.payments || []).find((payment) => ["failed", "reversed"].includes(payment.status));
      const reason = String(first?.fail_reason || "Returned by the bank").replace(/^Bank returned the transfer\.\s*/i, "");
      const ids = (run.payments || []).filter((payment) => ["failed", "reversed"].includes(payment.status)).flatMap((payment) => (payment.invoices || []).map((entry) => entry.id));
      return `<b>Returned by the bank${first?.value_date ? ` on ${UI.date(first.value_date, { short: true })}` : ""}</b> · <span class="is-red">${this.esc(reason)}</span>`
        + `${ids.length ? ` · ${this.esc(ids.join(", "))} ${ids.length === 1 ? "is" : "are"} due again` : ""} · <span class="is-with">with Finance</span>`;
    }
    if (run.status === "proposed") {
      const interest = late.length ? ` · <span class="is-red">${this.esc(late[0].supplier)}${late.length > 1 ? ` and ${late.length - 1} more are` : " is"} paid after the legal limit</span>` : "";
      if (run.awaiting_review) return `<b>Waiting for Finance review</b>${interest}`;
      return run.can_approve ? `<b>Waiting for your approval</b>${interest}` : `<b>Waiting for approval</b>${interest} · <span class="is-with">${this.esc(UI.withWho(approver || "the approver", { lower: true }))}</span>`;
    }
    if (run.status === "approved") return "<b>Approved</b> · make the bank file";
    if (run.status === "file_generated") return "<b>In the bank file</b> · record what the bank paid, or import its statement in Reconciliation";
    return "<b>Paid</b>";
  },

  drawRun(container, run, payment) {
    const P = PaymentsView;
    const reload = () => this.run(container, run.id, payment);
    const controls = P.runControls(run, { preview: false });
    const head = P.runHeaderActions(controls, run);
    const returned = P.returnedCount(run);
    // the code field sits beside Approve in the status line; Reject is under More
    const approveButton = run.can_approve ? controls.parts.find((part) => part.html.includes('id="approveRun"'))?.html || "" : "";
    const codeField = run.can_approve && run.needs_code
      ? `<span class="fin-code-field"><input id="code" inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="6-digit code" aria-label="One-time code from your email">
          <button type="button" class="btn btn-sm fin-link" id="sendCode">Email me a code</button></span>` : "";
    const action = approveButton ? `<span class="fin-status-end">${codeField}${approveButton}</span>` : head.primary;
    const forms = (run.payments || []).map((entry) => {
      const html = P.paymentForms(entry, run);
      return html && `<div data-pay-form-for="${this.esc(entry.id)}" hidden>${html}</div>`;
    }).join("");
    // the bank statement is imported where the file went to the bank (the same import lives in Reconciliation, Bank lines)
    const statement = !returned && ["file_generated", "paid"].includes(run.status) ? P.statementImport(run) : "";
    const names = [...new Set((run.payments || []).map((entry) => entry.supplier))];
    const interest = FinKit.sumMoney((run.payments || []).map((entry) => entry.interest));
    const proposedBy = run.automatic ? `${UI.autopilotStar()}Autopilot` : this.esc(UI.person(run.proposed_by, "", "Finance"));
    const tabs = [
      { key: "payments", label: "Payments", count: (run.payments || []).length, html: `<div data-run-items>${this.paymentRows(run)}</div>${forms}` },
      ...((run.removed || []).length ? [{ key: "left", label: "Left out", html: `<ul class="u-plain-list fin-pad">${run.removed.map((item) =>
        `<li>${P.docNo(item.item)} · ${this.esc(item.reason)}</li>`).join("")}</ul>` }] : []),
      ...(run.has_file ? [{ key: "file", label: "Bank file", html: '<div data-run-file>' + UI.loadingState(2, "Loading the bank file") + '</div>' }] : []),
      { key: "tracker", label: "Tracker", html: `<div class="card trk">${this.runTracker(run)}</div>` },
      { key: "history", label: "History", html: `<div data-run-history></div><div data-payment-decisions></div><div data-record-activity></div>` },
    ];
    container.innerHTML = `${UI.backLink(this.href("runs"), "Payments")}
      <div class="rec-page">
      ${UI.recordHeader({
        number: run.id, title: `Payment run for ${UI.date(run.run_date)}`, value: UI.listMoney(run.total), status: this.runPill(run, { header: true }),
        facts: [["Suppliers", String(names.length)],
          ["Tax at source", `<span title="${this.esc(FinKit.hint("tax_at_source"))}">${UI.listMoney(run.totals?.tds || "0")}</span>`],
          Number(interest) ? ["Interest", `<span title="Interest for paying after the MSMED Act limit, worked out by the system">${UI.listMoney(interest)}</span>`] : ["", ""],
          ["Proposed", `${UI.date(run.created_at)}, ${proposedBy}`],
          run.rule ? ["Approval rule", this.esc(P.ruleText(run.rule))] : ["", ""]],
        primary: "", more: head.more,
      })}
      ${UI.trailCard({ label: "Payment run progress", steps: this.runSteps(run, returned), status: this.runSentence(run, returned), action })}
      ${P.runTaxHold(run)}
      ${P.bankChecks(run)}
      ${Object.entries(head.confirm).map(([key, button]) => `<div data-reason-box="${key}" hidden>${UI.decisionBar({ label: "Reason",
        fields: controls.reasons.split("</label>").filter((html) => html.includes(`data-reason-field="${key}"`)).map((html) => html + "</label>").join(""),
        actions: `<button type="button" class="btn btn-sm" data-reason-close>Keep run</button>${button}` })}</div>`).join("")}
      <div id="runNote" class="field-error text-sm" role="status"></div>
      ${FinKit.tabsCard("runTabs", tabs, "payments")}
      ${statement ? `<div class="fin-gap-top">${UI.card({ title: "Bank statement", body: statement })}</div>` : ""}</div>`;
    const note = container.querySelector("#runNote");
    P.mountRunActivity(container, run);
    P.wireRun(container, run, note, reload);
    P.wirePaymentActions(container, run, note, reload);
    UI.bindTable(container.querySelector("[data-run-items]"));
    const fileHost = container.querySelector("[data-run-file]");
    if (fileHost) {
      API.getJSON(`/api/payment-runs/${encodeURIComponent(run.id)}/file`).then(({ file }) => { if (fileHost.isConnected) fileHost.innerHTML = this.bankFileTable(file); })
        .catch(() => { if (fileHost.isConnected) fileHost.innerHTML = UI.recordEmpty("The bank file could not be loaded."); });
    }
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
