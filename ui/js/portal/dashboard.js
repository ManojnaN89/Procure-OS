const PortalDashboard = {
  sections: {
    quotes: { label: "RFQs to quote", date: "Quote cutoff", action: "Quote", route: "rfqs" },
    confirmations: { label: "POs to confirm", date: "Confirm by", action: "Review order", route: "orders" },
    changes: { label: "Order changes", date: "Confirm by", action: "Review changes", route: "orders" },
    deliveries: { label: "Deliveries this week", date: "Delivery date", action: "View order", route: "orders" },
    due: { label: "Open invoices", date: "Due date", amount: "Invoice value", route: "payments" },
    paid: { label: "Paid invoices", date: "Paid date", amount: "Net paid", route: "payments" },
    documents: { label: "Expiring documents", date: "Expiry date", action: "View documents", route: "details" },
    bank: { label: "Bank change", date: "Submitted", action: "View bank details", route: "details" },
  },

  render(host, section) {
    if (Object.hasOwn(this.sections, section)) return this.list(host, section);
    host.innerHTML = `<div class="page-header"><h1 tabindex="-1" data-portal-greeting>Dashboard</h1></div>
      <div class="portal-stack" data-dashboard></div>`;
    this.greet(host);
    const body = host.querySelector("[data-dashboard]");
    return PortalUI.load(body, "Loading dashboard", () => this.read(), (data) => {
      const tile = (key, tone) => {
        const spec = this.sections[key];
        const amount = spec.amount && data.amounts[key];
        const value = key === "bank" ? PortalUI.labels[data.bank_status]?.[0] || "No change" : data.counts[key];
        return {
          label: spec.label, value, sub: spec.amount ? `${PortalUI.money(amount, "INR", true)} · ${spec.amount}` : "",
          href: `#/dashboard/${key}`, tone,
        };
      };
      body.innerHTML = `
        <div class="portal-dashboard-figures">${UI.kpiRow([
          tile("quotes", "warning"), tile("confirmations", "warning"), tile("deliveries", "info"), tile("due", "success"),
        ], "Supplier work queues")}
        <div class="portal-columns portal-home-columns"><div class="portal-stack">
          ${UI.card({ title: "Needs your attention", body: this.needs(data.needs) })}
          ${UI.card({ title: "Orders", actions: '<a class="btn btn-sm" href="#/orders">All orders</a>',
            body: this.queues([tile("changes"), ...data.orders.map((row) => this.orderRow(row, data.names))]) })}
        </div><div class="portal-stack">
          ${UI.card({ title: "Payments", actions: '<a class="btn btn-sm" href="#/payments">All payments</a>',
            body: this.queues(data.payments.length ? data.payments : [tile("paid")]) })}
          ${UI.card({ title: "Documents and bank details", actions: '<a class="btn btn-sm" href="#/details">View profile</a>',
            body: this.queues([...(data.documents.length ? data.documents : [tile("documents")]), tile("bank")]) })}
        </div></div></div>`;
      body.querySelectorAll("[data-dash-row]").forEach((element, index) => {
        const opener = element.querySelector("[data-row-open]");
        const row = data.needs[index];
        opener?.addEventListener("click", () => this.openRow(host, row.section, row, opener));
      });
    });
  },

  async read() {
    const data = await PortalAPI.json("/dashboard");
    const page = (path) => PortalAPI.json(path).then((result) => result.items || []).catch(() => []);
    const queues = Promise.all([
      page("/orders?limit=3"),
      data.counts.due ? page("/dashboard/due?limit=2") : [],
      data.counts.paid ? page("/dashboard/paid?limit=2") : [],
      data.counts.documents ? page("/dashboard/documents?limit=3") : [],
      data.counts.deliveries ? page("/dashboard/deliveries?limit=10") : [],
    ]);
    const needs = await Promise.all(data.needs.map(async (row) => {
      const route = this.sections[row.section]?.route;
      if (row.lines?.length || !row.no || !["orders", "rfqs"].includes(route)) return row;
      try {
        const record = await PortalAPI.json(`/${route}/${encodeURIComponent(row.no)}`);
        return { ...row, lines: record.lines };
      } catch { return row; }
    }));
    const [orders, due, paid, docs, deliveries] = await queues;
    const payment = (section, row) => ({ label: this.name(row), sub: this.date(section, row),
      value: PortalUI.money(row.amount, "INR", true), href: this.link(section, row) });
    const documents = docs.map((row) => ({ label: this.name(row), sub: this.date("documents", row),
      value: this.statusWords("documents", row)[0], href: this.link("documents", row) }));
    const names = new Map();
    const withNames = [...needs, ...orders];
    for (const row of withNames) {
      const delivery = deliveries.find((record) => record.no === row.no);
      for (const line of row.lines || []) {
        const label = line.item_name || line.description ||
          delivery?.lines?.find((entry) => entry.line_no === line.line_no)?.item || line.item;
        if (line.item_code && label && label !== line.item_code) names.set(line.item_code, label);
      }
    }
    const remaining = new Set(withNames.flatMap((row) => (row.lines || [])
      .filter((line) => line.item_code && !this.itemName(line, names)).map((line) => line.item_code)));
    if (remaining.size) {
      const rfqs = await page("/rfqs?limit=25");
      for (const line of rfqs.flatMap((rfq) => rfq.lines)) {
        if (remaining.has(line.item_code) && line.description && line.description !== line.item_code) {
          names.set(line.item_code, line.description);
          remaining.delete(line.item_code);
        }
      }
    }
    return { ...data, orders, documents, names, payments: [...due.map((row) => payment("due", row)), ...paid.map((row) => payment("paid", row))],
      needs: needs.map((row) => ({ ...row, lines: row.lines?.map((line) =>
        ({ ...line, item_name: this.itemName(line, names) })) })) };
  },

  itemName(line, names) {
    if (!line) return "";
    const label = line.item_name || line.description || line.name || line.item;
    return (label !== line.item_code ? label : "") || names.get(line.item_code) || "";
  },

  orderRow(row, names) {
    const line = row.lines?.[0];
    const sub = this.itemName(line, names);
    return { label: row.no, sub, href: this.link("confirmations", row),
      value: PortalUI.labels[row.answer_status]?.[0] || PortalUI.labels[row.status]?.[0] || "" };
  },

  greet(host) {
    const heading = host.querySelector("[data-portal-greeting]");
    if (heading && PortalApp.contact) heading.textContent = `Welcome, ${PortalApp.contact.trim().split(/\s+/)[0]}`;
  },

  queues(tiles) {
    return `<ul class="portal-queues">${tiles.map(({ href, label, value, sub }) => `<li>
      <a href="${escapeHtml(href)}"><span>${escapeHtml(label)}${sub ? `<small>${escapeHtml(sub)}</small>` : ""}</span>
        <strong>${PortalUI.text(value)}</strong></a></li>`).join("")}</ul>`;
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
    return `<div class="dash-kit portal-worklist"><ul class="dash-work-list">${items.map((row) => {
      const { action } = this.sections[row.section];
      const [badge, tone] = this.statusWords(row.section, row);
      const line = row.lines?.[0];
      const summary = line?.item_name || (line?.item && !line.item_code ? line.item : "") || this.name(row);
      return DashKit.workRow({ record: row.no || "", item: summary, badge,
        reason: line?.qty == null ? "" : PortalUI.quantity(line.qty, line.uom),
        tone: ({ waiting: "warning", info: "info", done: "success", blocked: "danger" })[tone],
        time: this.date(row.section, row), href: this.link(row.section, row), action });
    }).join("")}</ul></div>`;
  },

  statusWords(section, row) {
    if (row.status && PortalUI.labels[row.status]) return PortalUI.labels[row.status];
    return [section === "deliveries" ? "Due this week" : "Open", "waiting"];
  },

  status(section, row) {
    return UI.pill(...this.statusWords(section, row));
  },

  bindQueue(body, host, items, sectionOf) {
    const table = body.querySelector(".suite-table-scroll");
    if (!table) return;
    table.dataset.portalBound = "";
    UI.bindTable(table, { onOpen: (key, opener) => {
      const row = items[Number(key)];
      if (!row) return;
      this.openRow(host, sectionOf(row), row, opener);
    } });
  },

  openRow(host, section, row, opener) {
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
