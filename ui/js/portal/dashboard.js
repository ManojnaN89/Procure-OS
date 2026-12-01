const PortalDashboard = {
  sections: {
    quotes: { label: "RFQs to Quote", date: "Quote cutoff", action: "Quote", route: "rfqs" },
    confirmations: { label: "POs to Confirm", date: "Confirm by", action: "Review order", route: "orders" },
    changes: { label: "Order Changes", date: "Confirm by", action: "Review changes", route: "orders" },
    deliveries: { label: "Deliveries This Week", date: "Delivery date", action: "View order", route: "orders" },
    due: { label: "Open Invoices", date: "Due date", amount: "Invoice value", route: "payments" },
    paid: { label: "Paid Invoices", date: "Paid date", amount: "Net paid", route: "payments" },
    documents: { label: "Expiring Documents", date: "Expiry date", action: "View documents", route: "details" },
    bank: { label: "Bank Change", date: "Submitted", action: "View bank details", route: "details" },
  },

  render(host, section) {
    if (Object.hasOwn(this.sections, section)) return this.list(host, section);
    host.innerHTML = PortalUI.heading("Dashboard") + '<div class="portal-stack" data-dashboard></div>';
    const body = host.querySelector("[data-dashboard]");
    return PortalUI.load(body, "Loading dashboard", () => PortalAPI.json("/dashboard"), (data) => {
      const cards = Object.entries(this.sections).map(([key, spec]) => {
        const amount = spec.amount && data.amounts[key];
        const value = key === "bank" ? PortalUI.labels[data.bank_status]?.[0] || "No change" : data.counts[key];
        return {
          label: spec.label, value, sub: spec.amount ? `${PortalUI.money(amount, "INR", true)} · ${spec.amount}` : "",
          href: `#/dashboard/${key}`,
        };
      });
      body.innerHTML = `
        <div class="portal-dashboard-figures">${UI.kpiStrip(cards, "Supplier work queues")}</div>
        ${UI.card({ title: "Needs You Now", body: this.needs(data.needs) })}`;
      this.bindQueue(body, host, data.needs, (row) => row.section);
    });
  },

  name(row) {
    if (row.document_type && Object.hasOwn(PortalAccount.documentTypes, row.document_type)) {
      return PortalAccount.documentTypes[row.document_type];
    }
    if (row.document_type) return row.document_type;
    return row.no || "Bank details";
  },

  link(section, row) {
    const route = this.sections[section].route;
    if (route === "details") return section === "bank" ? "#/details/bank" : "#/details/document";
    if (route === "payments") return `#/payments/${encodeURIComponent(row.id)}`;
    if (route) return `#/${route}/${encodeURIComponent(row.no)}`;
    return "";
  },

  date(section, row) {
    return PortalUI.date(row.due_at || row.submitted_at, section === "quotes");
  },

  needs(items) {
    if (!items.length) return UI.emptyState({ title: "No action needed", compact: true });
    return `<div class="portal-worklist">${PortalUI.table(["Reference", "Queue", "Status", "Due", "Action"], items.map((row) => {
      const { label, action } = this.sections[row.section];
      const name = this.name(row);
      return [UI.recordButton(name), escapeHtml(label), this.status(row.section, row), this.date(row.section, row),
        `<a class="btn btn-sm" href="${escapeHtml(this.link(row.section, row))}"
          aria-label="${escapeHtml(action + " " + name)}">${escapeHtml(action)}</a>`];
    }), { label: "Needs you now", open: true, values: items.map((row) => ({ 3: row.due_at || row.submitted_at })) })}</div>`;
  },

  status(section, row) {
    if (row.status) return PortalUI.status(row.status);
    return section === "deliveries" ? UI.pill("Due this week", "waiting") : UI.pill("Open", "waiting");
  },

  bindQueue(body, host, items, sectionOf) {
    const table = body.querySelector(".suite-table-scroll");
    if (!table) return;
    table.dataset.portalBound = "";
    UI.bindTable(table, { onOpen: (key, opener) => {
      const row = items[Number(key)];
      if (!row) return;
      const section = sectionOf(row);
      const route = this.sections[section].route;
      if (route === "rfqs") return PortalRFQs.open(host, row.no, opener);
      if (route === "orders") return PortalOrders.open(host, row.no, opener);
      if (route === "payments") return PortalAccount.openPayment(host, row.id, opener);
      const href = this.link(section, row);
      PortalUI.preview(host, opener, {
        title: this.name(row), status: this.status(section, row), href,
        owner: section === "bank" && row.status === "pending" ? "Finance" : "",
        nextStep: section === "documents" ? "Update the document in your profile" : "",
        facets: [[this.sections[section].date, this.date(section, row)]],
        items: UI.recordEmpty(section === "bank" ? "Account information is in your profile." : "The document is listed in your profile."),
        activity: row.submitted_at ? [{ title: "Bank change submitted", date: row.submitted_at }] : [],
        footer: `<a class="btn btn-primary" href="${href}">${escapeHtml(this.sections[section].action)}</a>`,
      });
    } });
  },

  list(host, section) {
    const spec = this.sections[section];
    host.innerHTML = UI.backLink("#/dashboard", "Dashboard") + PortalUI.heading(spec.label)
      + '<div class="portal-stack" data-dashboard-list></div>';
    const body = host.querySelector("[data-dashboard-list]");
    return PortalUI.paged(body, `/dashboard/${section}`, "Loading list", (items) => {
      if (!items.length) {
        body.innerHTML = UI.emptyState({ title: "No records", compact: true });
        return;
      }
      const headings = [section === "documents" ? "Document" : section === "bank" ? "Change" : "Reference", spec.date,
        "Status", ...(spec.amount ? [spec.amount] : [])];
      const rows = items.map((row) => {
        const name = this.name(row);
        return [
          spec.route === "payments" ? UI.recordButton("Invoice", name) : UI.recordButton(name),
          this.date(section, row), this.status(section, row),
          ...(spec.amount ? [PortalUI.money(row.amount, "INR", true)] : []),
        ];
      });
      body.innerHTML = UI.card({ body: PortalUI.table(headings, rows, { open: true }) });
      this.bindQueue(body, host, items, () => section);
    });
  },
};
