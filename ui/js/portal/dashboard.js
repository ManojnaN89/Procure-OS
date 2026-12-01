const PortalDashboard = {
  sections: {
    quotes: { label: "RFQs to Quote", date: "Quote cutoff", action: "Quote", route: "rfqs" },
    confirmations: { label: "POs to Confirm", date: "Confirm by", action: "Review order", route: "orders" },
    changes: { label: "Order Changes", date: "Confirm by", action: "Review changes", route: "orders" },
    deliveries: { label: "Deliveries This Week", date: "Delivery date", action: "View order", route: "orders" },
    due: { label: "Open Invoices", date: "Due date", amount: "Invoice value" },
    paid: { label: "Paid Invoices", date: "Paid date", amount: "Net paid" },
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
    if (route === "details") return "#/details";
    if (route) return `#/${route}/${encodeURIComponent(row.no)}`;
    return "";
  },

  date(section, row) {
    return PortalUI.date(row.due_at || row.submitted_at, section === "quotes");
  },

  needs(items) {
    if (!items.length) return UI.emptyState({ title: "No action needed", compact: true });
    return PortalUI.table(["Reference", "Queue", "Due", "Action"], items.map((row) => {
      const { label, action } = this.sections[row.section];
      const name = this.name(row);
      return [`<span class="doc-no">${escapeHtml(name)}</span>`, escapeHtml(label), this.date(row.section, row),
        `<a class="btn btn-sm" href="${escapeHtml(this.link(row.section, row))}"
          aria-label="${escapeHtml(action + " " + name)}">${escapeHtml(action)}</a>`];
    }), { label: "Needs you now", values: items.map((row) => ({ 2: row.due_at || row.submitted_at })) });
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
      const hasStatus = ["confirmations", "changes", "due", "paid", "documents", "bank"].includes(section);
      const isDelivery = section === "deliveries";
      const hasPaid = section === "due";
      const headings = [section === "documents" ? "Document" : section === "bank" ? "Change" : "Reference", spec.date,
        ...(isDelivery ? ["Items due"] : []), ...(hasStatus ? ["Status"] : []),
        ...(spec.amount ? [spec.amount, ...(hasPaid ? ["Net paid"] : [])] : [])];
      const rows = items.map((row) => {
        const href = this.link(section, row);
        const name = escapeHtml(this.name(row));
        const lines = (row.lines || []).map((line) => {
          const quantity = PortalUI.quantity(line.qty, line.uom);
          return `<div>${escapeHtml(line.item || "Line " + line.line_no)} · ${escapeHtml(quantity)} · ${PortalUI.date(line.due_at)}</div>`;
        }).join("");
        return [
          href ? `<a class="doc-no" href="${escapeHtml(href)}">${name}</a>` : `<span class="doc-no">${name}</span>`,
          this.date(section, row), ...(isDelivery ? [`<div>${lines}</div>`] : []),
          ...(hasStatus ? [PortalUI.status(row.status)] : []),
          ...(spec.amount ? [PortalUI.money(row.amount, "INR", true), ...(hasPaid ? [PortalUI.money(row.paid_amount, "INR", true)] : [])] : []),
        ];
      });
      body.innerHTML = UI.card({ body: PortalUI.table(headings, rows) });
    });
  },
};
