const EmailsView = {
  render(container, params = {}) {
    if (params.view === "supplier" && Auth.can("po.send")) return this.supplierMail(container, params);
    this.dispose = Inbox.mount(container, {
      title: "Emails",
      path: "/api/emails",
      firstId: params.id,
      full: Boolean(params.id && params.view === "message"),
      recordHref: (id) => `#/emails/${encodeURIComponent(id)}?view=message`,
      instantSearch: true,
      split: "staff",
      request: async (path, { method = "GET", body } = {}) => {
        const response = await Auth.fetch(path, {
          method,
          cache: "no-store",
          ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
        });
        if (!response.ok) throw await API.failure(path, response);
        return response;
      },
    });
    if (Auth.can("po.send") && !params.id) {
      container.querySelector(".page-header").insertAdjacentHTML("beforeend",
        UI.pageActions('<a class="btn" href="#/emails?view=supplier">Supplier mail</a>'));
    }
  },

  async supplierMail(container, params) {
    container.innerHTML = UI.pageHeader({ title: "Supplier mail",
      actions: '<a class="btn" href="#/emails">Inbox</a>' }) + `<div data-email-supplier>${UI.loadingState(4)}</div>`;
    const host = container.querySelector("[data-email-supplier]");
    try {
      const rfqs = await API.getJSON("/api/rfqs");
      if (!host.isConnected) return;
      const options = [["", "Choose a quotation request"], ...rfqs.map((row) => [row.no, [row.title, row.no].filter(Boolean).join(" · ")])];
      host.innerHTML = UI.card({ title: "Supplier replies and quotes", body: `<form data-supplier-select>${UI.filterSelect({
        label: "Quotation request", name: "rfq", options, value: params.rfq || "",
      })}</form>` }) + '<div class="u-stack" data-email-rfq></div>';
      const form = host.querySelector("[data-supplier-select]");
      const target = host.querySelector("[data-email-rfq]");
      let revision = 0;
      const show = async (no) => {
        const run = ++revision;
        target.innerHTML = no ? UI.loadingState(4, "Loading replies and quote drafts") : UI.recordEmpty("No data yet");
        if (!no) return;
        try {
          const rfq = await API.getJSON(`/api/rfqs/${encodeURIComponent(no)}`);
          if (run !== revision || !target.isConnected) return;
          target.innerHTML = `<div data-supplier-messages></div><div data-email-drafts>${this.quoteDrafts(rfq)}</div>`;
          const messages = target.querySelector("[data-supplier-messages]");
          await SupplierMessages.mount(messages, "rfqs", no);
          if (run === revision && messages.isConnected && !messages.innerHTML) {
            messages.innerHTML = UI.card({ title: "Supplier messages", body: UI.recordEmpty("No data yet") });
          }
        } catch (error) {
          if (run === revision && target.isConnected) target.innerHTML = error.status === 403
            ? UI.noAccess({ what: "this quotation request", error })
            : UI.errorState({ title: "The supplier replies could not load" });
        }
      };
      const select = form.elements.rfq;
      select.onchange = () => {
        Router.rememberFilters({ rfq: select.value || null });
        void show(select.value);
      };
      await show(select.value);
    } catch (error) {
      if (host.isConnected) host.innerHTML = error.status === 403 ? UI.noAccess({ what: "supplier mail", error })
        : UI.errorState({ title: "Supplier mail could not load" });
    }
  },

  quoteDrafts(rfq) {
    const drafts = (rfq.drafts || []).filter((row) => ["pending", "needs_person"].includes(row.status));
    if (!drafts.length) return UI.card({ title: "Quote drafts", body: UI.recordEmpty("No data yet") });
    const orderLines = new Map(rfq.lines.map((row) => [row.line_no, row]));
    const href = `#/rfqs/${encodeURIComponent(rfq.id)}`;
    return drafts.map((draft) => UI.card({
      title: "Draft quote read from email",
      sub: [draft.supplier_name, draft.subject].filter(Boolean).map(escapeHtml).join(" · "),
      actions: `<a class="btn btn-sm" href="${href}">Open RFQ to review</a>`,
      body: UI.dataTable({ label: "Draft quote items", minWidth: 470, empty: "No data yet", columns: [
        { key: "item", label: "Item" }, { key: "qty", label: "Requested quantity" },
        { key: "rate", label: "Rate", numeric: true }, { key: "gst", label: "GST", numeric: true },
        { key: "delivery", label: "Delivery", numeric: true },
      ], rows: draft.lines.map((line) => {
        const need = orderLines.get(line.rfq_line_no);
        return { key: line.rfq_line_no, cells: {
          item: UI.tableText(line.name || need?.name || "—"), qty: UI.tableText(need ? `${formatQty(need.qty, need.uom)} ${UI.unit(need.uom)}` : "—"),
          rate: UI.wholeMoney(line.unit_price), gst: escapeHtml(line.gst_rate == null ? "—" : `${formatQty(line.gst_rate)}%`),
          delivery: line.delivery_days == null ? "—" : escapeHtml(plural(line.delivery_days, "day")),
        } };
      }) }) + UI.facts([["Freight", UI.wholeMoney(draft.freight)], ["Valid until", UI.date(draft.valid_until)]])
        + (draft.problems?.length ? `<ul>${draft.problems.map((problem) => `<li>${escapeHtml(problem)}</li>`).join("")}</ul>` : ""),
    })).join("");
  },

  unmount() {
    this.dispose?.();
  },
};
