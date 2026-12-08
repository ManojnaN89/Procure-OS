const PortalDashboard = {
  render(host) {
    host.innerHTML = `${PortalUI.heading("Dashboard")}<div class="portal-stack" data-dashboard></div>`;
    const body = host.querySelector("[data-dashboard]");
    return PortalUI.load(body, "Loading dashboard", () => Promise.all([
      PortalWork.get(), PortalAPI.json("/dashboard"), PortalAPI.json("/payments/summary"),
    ]), ([work, dashboard, payments]) => {
      body.innerHTML = `${this.tiles(work, payments)}
        ${UI.card({ cls: "portal-list-card", title: `To do <span class="portal-count">${work.counts.total}</span>`, body: this.todo(work.items) })}
        <div class="portal-three">${this.nextPayment(payments)}${this.record(dashboard.score)}${this.buyers(work.buyers)}</div>`;
      const table = body.querySelector(".suite-table-scroll");
      if (table) {
        table.dataset.portalBound = "";
        UI.bindTable(table, { onOpen: (key) => { location.hash = PortalWork.href(work.items[Number(key)]); } });
      }
    });
  },

  tiles({ counts, items }, payments) {
    const quotes = items.filter((row) => row.type === "quote");
    const confirms = items.filter((row) => row.type === "confirm").length;
    const late = items.filter((row) => row.type === "ship" && row.late_days > 0).length;
    const ship = items.filter((row) => row.type === "ship").length - late;
    const parts = [confirms && `${confirms} to confirm`, late && `${late} late to ship`, ship && `${ship} to ship`].filter(Boolean);
    const message = items.find((row) => row.type === "message");
    return UI.kpiRow([
      { label: "RFQs to quote", value: counts.rfqs, sub: quotes[0] ? `Quote by ${PortalUI.short(quotes[0].due)}` : "", href: "#/rfqs/to-quote", tone: counts.rfqs ? "warning" : "" },
      { label: "Orders to do", value: counts.orders, sub: parts.join(" · "), href: "#/orders/to-do", tone: late ? "danger" : counts.orders ? "warning" : "" },
      { label: "Invoices on hold", value: counts.payments, sub: payments.held.count ? UI.compactMoney(payments.held.amount) : "", title: payments.held.count ? UI.money(payments.held.amount, true) : "", href: "#/payments/on-hold", tone: counts.payments ? "danger" : "" },
      { label: "Unread messages", value: counts.messages, sub: message ? `From ${message.from_name}` : "", href: "#/messages" },
    ], "What waits for you").replace('class="suite-kpi-row"', 'class="portal-tiles"');
  },

  todo(items) {
    if (!items.length) return UI.emptyState({ title: "Nothing to do", compact: true });
    return PortalUI.grid("To do", [
      { key: "doc", label: "Doc no", width: 190 }, { key: "item", label: "Item" }, { key: "qty", label: "Qty", numeric: true, width: 110 },
      { key: "worth", label: "Value", numeric: true, width: 120 }, { key: "due", label: "Due date", width: 100 },
      { key: "status", label: "Status", width: 190 }, { key: "actions", label: "", width: 100 },
    ], items.map((row, index) => {
      const [words, tone] = PortalWork.status(row);
      const [label, primary] = PortalWork.action(row);
      return { key: index, cells: {
        doc: row.doc ? PortalUI.docButton(row.doc) : UI.recordButton("Message"), item: UI.tableText(row.item || "—"),
        qty: row.qty ? escapeHtml(UI.quantity(row.qty, row.uom)) : "—", worth: PortalUI.cell(row.value),
        due: PortalUI.short(row.due), status: UI.pill(words, tone),
        actions: `<a class="btn btn-sm${primary ? " btn-primary" : ""}" href="${escapeHtml(PortalWork.href(row))}">${label}</a>`,
      }, values: { due: row.due, worth: row.value } };
    }));
  },

  nextPayment(summary) {
    const amount = summary.next_amount ?? (summary.due.count ? summary.due.amount : null);
    const when = summary.next_amount ? summary.next_date : summary.due.expected;
    return UI.card({ title: "Next payment", actions: '<a class="btn btn-sm" href="#/payments">Payments</a>',
      body: amount === null ? '<p class="portal-muted">Nothing due.</p>'
        : `<div class="portal-big" title="${escapeHtml(UI.money(amount, true))}">${escapeHtml(UI.compactMoney(amount))}</div>
          <p class="portal-muted">${summary.next_amount ? "Expected" : "Due"} ${escapeHtml(UI.date(when))}</p>` });
  },

  record(score) {
    if (!score) return UI.card({ title: "Delivery record", body: '<p class="portal-muted">No deliveries yet.</p>' });
    const pct = (value) => (value == null ? "—" : `${formatQty(value)}%`);
    return UI.card({ title: "Last 12 months", body: `<dl class="portal-kv">
      <dt>Deliveries</dt><dd>${escapeHtml(score.deliveries)}</dd><dt>On time</dt><dd><b>${pct(score.on_time_pct)}</b></dd>
      <dt>Accepted</dt><dd>${pct(score.accepted_pct)}</dd></dl>` });
  },

  buyers(buyers) {
    return UI.card({ title: "Your buyers", body: buyers.length ? buyers.map((buyer) => `<div class="portal-person">
      <span class="portal-avatar" aria-hidden="true">${escapeHtml(buyer.name.split(/\s+/).map((part) => part[0]).slice(0, 2).join(""))}</span>
      <div><strong>${escapeHtml(buyer.name)}</strong><small class="portal-muted">${escapeHtml([buyer.place, buyer.phone].filter(Boolean).join(" · "))}</small></div></div>`).join("")
      : '<p class="portal-muted">No buyer yet.</p>' });
  },
};
