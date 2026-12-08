const PortalPayments = {
  tabs: [["on-hold", "On hold", (invoice) => invoice.tab === "on_hold"], ["due", "Due", (invoice) => invoice.tab === "due"],
    ["paid", "Paid", (invoice) => invoice.tab === "paid"], ["all", "All"]],

  render(host, key) {
    if (key && !this.tabs.some(([name]) => name === key)) return this.detail(host, key);
    host.innerHTML = `${PortalUI.heading("Payments")}<div class="portal-stack"><div data-payment-figures></div><div data-payment-list></div></div>`;
    const figures = host.querySelector("[data-payment-figures]");
    const list = host.querySelector("[data-payment-list]");
    void PortalAPI.json("/payments/summary").then((summary) => {
      if (figures.isConnected) figures.innerHTML = this.figures(summary);
    }).catch(() => {});
    return PortalUI.load(list, "Loading payments…", () => PortalWork.all("/payments"), (invoices) => {
      const first = this.tabs.find(([, , match]) => match && invoices.some(match));
      const selected = this.tabs.some(([name]) => name === key) ? key : first ? first[0] : "all";
      PortalUI.filtered(list, "Show invoices", this.tabs, selected, invoices, (results, rows, tab) => {
        results.innerHTML = rows.length ? UI.card({ cls: "portal-list-card", body: this.list(rows, tab) })
          : UI.emptyState({ title: "No invoices in this view", compact: true });
        const table = results.querySelector(".suite-table-scroll");
        if (!table) return;
        table.dataset.portalBound = "";
        UI.bindTable(table, { onOpen: (id) => { location.hash = `#/payments/${encodeURIComponent(id)}`; } });
      }, (name) => history.replaceState(null, "", `#/payments/${name}`));
    });
  },

  figures(summary) {
    const card = (label, amount, count, line, tone = "") => `<div class="card portal-figure${tone ? " is-" + tone : ""}">
      <div class="portal-muted">${label}</div><div class="portal-big" title="${escapeHtml(UI.money(amount, true))}">${escapeHtml(UI.compactMoney(amount))}</div>
      <div class="portal-muted">${escapeHtml(line)}</div></div>`;
    return `<div class="portal-tiles portal-tiles-3">
      ${card("On hold", summary.held.amount, summary.held.count, plural(summary.held.count, "invoice"), summary.held.count ? "danger" : "")}
      ${card("Due", summary.due.amount, summary.due.count, summary.due.expected ? `Expected ${UI.date(summary.next_date || summary.due.expected, { short: true })}` : plural(summary.due.count, "invoice"))}
      ${card("Paid, last 90 days", summary.paid_90.amount, summary.paid_90.count, plural(summary.paid_90.count, "invoice"))}</div>`;
  },

  reason(invoice) {
    if (invoice.short) return `<span class="portal-late">${escapeHtml(UI.quantity(invoice.short.qty, invoice.short.uom))} short</span>`;
    return UI.tableText(invoice.holds?.[0]?.reason || "On hold");
  },

  status(invoice) {
    return UI.pill(PortalUI.labels[invoice.status]?.[0] || "Status unavailable", { on_hold: "blocked", paid: "done", payment_issue: "blocked" }[invoice.status] || "info");
  },

  list(rows, tab) {
    const held = tab === "on-hold";
    return PortalUI.grid("Invoices", [
      { key: "no", label: "Invoice no", width: 190 }, { key: "po", label: "PO no", width: 190 },
      { key: "date", label: "Invoice date", width: 120 }, { key: "due", label: "Due date", width: 130 },
      { key: "worth", label: "Value", numeric: true, width: 130 }, { key: "status", label: held ? "Reason" : "Status" },
      { key: "actions", label: "", width: 100 },
    ], rows.map((invoice) => ({ key: invoice.id, cells: {
      no: PortalUI.docButton(invoice.invoice_no), po: escapeHtml((invoice.orders || []).join(", ") || "—"), date: PortalUI.short(invoice.invoice_date),
      due: invoice.tab === "paid" ? `<span class="portal-muted">Paid ${PortalUI.short(invoice.paid_date)}</span>` : PortalUI.short(invoice.due_date),
      worth: PortalUI.cell(invoice.gross_amount), status: held ? this.reason(invoice) : this.status(invoice),
      actions: invoice.tab === "on_hold" ? `<a class="btn btn-sm btn-primary" href="#/payments/${invoice.id}">Resolve</a>` : "",
    }, values: { date: invoice.invoice_date, due: invoice.due_date, worth: invoice.gross_amount } })));
  },

  detail(host, id) {
    host.innerHTML = '<div class="rec-page portal-record" data-payment-record></div>';
    const body = host.querySelector("[data-payment-record]");
    return PortalUI.load(body, "Loading the invoice", async () => {
      const invoices = await PortalWork.all("/payments");
      const found = invoices.find((invoice) => String(invoice.id) === String(id));
      if (!found) throw Object.assign(new Error("Invoice unavailable"), { status: 404 });
      return found;
    }, (invoice) => this.paint(body, invoice));
  },

  trail(invoice) {
    const held = invoice.status === "on_hold";
    const paid = invoice.status === "paid";
    const steps = [
      { name: "Invoice received", done: true, lines: [PortalUI.short(invoice.invoice_date)] },
      { name: "Matched", done: !held, bad: held },
      { name: "Approved", done: !held },
      { name: "Paid", done: paid, part: invoice.status === "part_paid", bad: invoice.status === "payment_issue", lines: paid ? [PortalUI.short(invoice.paid_date)] : [] },
    ];
    return UI.recordTrail({ label: "Invoice progress", steps, now: steps.findIndex((step) => !step.done), plain: true });
  },

  paint(host, invoice) {
    const held = invoice.status === "on_hold";
    const orders = (invoice.orders || []).map((no) => `<a href="#/orders/${encodeURIComponent(no)}">${escapeHtml(no)}</a>`).join(", ");
    const hold = invoice.holds?.[0];
    const note = held ? `${escapeHtml(hold?.reason || "On hold")} ${hold?.next_step ? `<b>${escapeHtml(hold.next_step)}</b>` : ""}`
      : invoice.status === "paid" ? `Paid <b>${escapeHtml(UI.date(invoice.paid_date))}</b>`
      : `Due date <b>${escapeHtml(UI.date(invoice.due_date))}</b>`;
    const hasReceived = invoice.lines.some((line) => line.received !== null);
    host.innerHTML = `${PortalUI.dbar(note, "")}${UI.backLink("#/payments", "Payments")}
      <div class="portal-title"><h1><span class="portal-doc">${escapeHtml(invoice.invoice_no)}</span> · ${PortalUI.money(invoice.gross_amount, invoice.currency)}</h1>${this.status(invoice)}</div>
      <p class="portal-facts-line">${[orders ? `Order ${orders}` : "", PortalUI.fact("Invoice date", UI.date(invoice.invoice_date)),
        PortalUI.fact("Due date", invoice.due_date ? UI.date(invoice.due_date) : ""),
        invoice.msme_deadline ? PortalUI.fact("MSME deadline", UI.date(invoice.msme_deadline)) : ""].filter(Boolean).join(" · ")}</p>
      <div class="card portal-record-trail">${this.trail(invoice)}</div>
      ${invoice.lines.length ? UI.card({ title: "Items", cls: "portal-list-card", body: PortalUI.grid("Items", [
        { key: "item", label: "Item" }, { key: "invoiced", label: "Invoiced", numeric: true, width: 130 },
        ...(hasReceived ? [{ key: "received", label: "Received", numeric: true, width: 130 }, { key: "diff", label: "Difference", numeric: true, width: 130 }] : []),
        { key: "amount", label: "Amount", numeric: true, width: 140 },
      ], invoice.lines.map((line) => {
        const short = line.difference !== null && Number(line.difference) > 0;
        return { key: line.line_no, cells: {
          item: UI.tableText(line.item || "Item"), invoiced: escapeHtml(UI.quantity(line.invoiced, line.uom)),
          received: line.received === null ? "—" : escapeHtml(UI.quantity(line.received, line.uom)),
          diff: line.difference === null ? "—" : short ? `<span class="portal-late">−${escapeHtml(UI.quantity(line.difference, line.uom))}</span>` : "—",
          amount: PortalUI.exact(line.amount),
        } };
      }), { open: false }) }) : ""}
      ${invoice.payments.length ? UI.card({ title: "Transfers", cls: "portal-list-card", body: this.transfers(invoice) }) : ""}`;
    PortalUI.bindTables(host);
  },

  transfers(invoice) {
    return PortalUI.grid("Transfers", [
      { key: "date", label: "Paid date", width: 140 }, { key: "ref", label: "Bank reference" },
      { key: "net", label: "Paid on this invoice", numeric: true, width: 180 }, { key: "transfer", label: "Transfer amount", numeric: true, width: 160 },
      { key: "tds", label: "TDS on transfer", numeric: true, width: 150 },
    ], invoice.payments.map((payment, index) => ({ key: index, cells: {
      date: PortalUI.date(payment.paid_date), ref: PortalUI.text(payment.bank_reference),
      net: PortalUI.exact(payment.net_paid, payment.currency), transfer: PortalUI.exact(payment.transfer_amount, payment.currency),
      tds: PortalUI.exact(payment.transfer_tds, payment.currency),
    } })), { open: false });
  },
};
