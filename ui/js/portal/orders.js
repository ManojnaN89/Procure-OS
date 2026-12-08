const PortalOrders = {
  tabs: [["to-do", "To do", (order) => ["to_confirm", "to_ship"].includes(order.state)],
    ["waiting", "Waiting", (order) => ["change_asked", "shipped"].includes(order.state)],
    ["closed", "Closed", (order) => order.state === "closed"], ["all", "All"]],

  render(host, key, tab) {
    if (key && !this.tabs.some(([name]) => name === key)) {
      host.innerHTML = '<div class="rec-page portal-record" data-order-detail></div>';
      return this.linkDetail(host.querySelector("[data-order-detail]"), key, false, tab);
    }
    host.innerHTML = PortalUI.heading("Orders") + '<div class="portal-stack" data-order-list></div>';
    const list = host.querySelector("[data-order-list]");
    const filters = this.tabs.map(([name, label, match]) => [name, label, match]);
    return PortalUI.load(list, "Loading orders…", () => PortalWork.all("/orders"), (orders) => {
      const first = filters.find(([, , match]) => match && orders.some(match));
      const selected = this.tabs.some(([name]) => name === key) ? key : first ? first[0] : "all";
      PortalUI.filtered(list, "Show orders", filters, selected, orders, (results, rows) => {
        results.innerHTML = rows.length ? UI.card({ cls: "portal-list-card", body: this.list(rows) })
          : UI.emptyState({ title: "No orders in this view", compact: true });
        const table = results.querySelector(".suite-table-scroll");
        if (!table) return;
        table.dataset.portalBound = "";
        UI.bindTable(table, { onOpen: (number) => this.open(number) });
      }, (name) => history.replaceState(null, "", `#/orders/${name}`));
    });
  },

  itemName(order) {
    const more = order.lines.length - 1;
    return (PortalUI.itemName(order.lines[0]) || order.no) + (more > 0 ? ` and ${plural(more, "more item")}` : "");
  },

  quantity(order) {
    return order.lines.length === 1 ? escapeHtml(UI.quantity(order.lines[0].qty, order.lines[0].uom))
      : escapeHtml(plural(order.lines.length, "item"));
  },

  list(rows) {
    return PortalUI.grid("Orders", [
      { key: "no", label: "PO no", width: 190 }, { key: "item", label: "Item" }, { key: "qty", label: "Qty", numeric: true, width: 110 },
      { key: "worth", label: "Value", numeric: true, width: 120 }, { key: "due", label: "Due date", width: 100 },
      { key: "status", label: "Status", width: 230 }, { key: "actions", label: "", width: 100 },
    ], rows.map((order) => ({ key: order.no, cells: {
      no: PortalUI.docButton(order.no), item: UI.tableText(this.itemName(order)), qty: this.quantity(order),
      worth: PortalUI.cell(order.total), due: PortalUI.short(order.due_on), status: this.status(order),
      actions: order.state === "to_confirm" ? `<a class="btn btn-sm btn-primary" href="#/orders/${encodeURIComponent(order.no)}">Confirm</a>`
        : order.state === "to_ship" ? `<a class="btn btn-sm btn-primary" href="#/orders/${encodeURIComponent(order.no)}">Ship</a>` : "",
    }, values: { due: order.due_on, worth: order.total } })));
  },

  status(order) {
    if (order.state === "to_confirm") return UI.pill("To confirm", "waiting");
    if (order.state === "change_asked") return UI.pill("Change asked", "info");
    if (order.state === "to_ship") {
      return order.late_days > 0 ? UI.pill(`${PortalUI.days(order.late_days)} late`, "blocked") : UI.pill("To ship", "waiting");
    }
    if (order.state === "shipped") {
      return UI.pill(order.status === "part_received" ? "Part received" : order.dispatched_on ? `Shipped ${PortalUI.short(order.dispatched_on)}` : "Shipped", "info");
    }
    if (order.answer_status === "declined") return UI.pill("Declined", "muted");
    return UI.pill({ cancelled: "Cancelled", received: "Received", closed: "Closed" }[order.status] || "Closed", order.status === "received" ? "done" : "muted");
  },

  open(no, tab = "") {
    location.hash = `#/orders/${encodeURIComponent(no)}${tab ? "/" + tab : ""}`;
  },

  linkDetail(host, no, view = false, tab = "") {
    const path = `/orders/${encodeURIComponent(no)}`;
    const read = (viewOrder = view) => PortalAPI.json(path + (viewOrder ? "?view=true" : ""));
    const refresh = async (active) => {
      const order = await read();
      const invoices = await this.readInvoices(order);
      if (!order.order_link_only) {
        PortalWork.invalidate();
        PortalWork.get().catch(() => {});
      }
      if (host.isConnected) this.paintDetail(host, order, invoices, refresh, read, active);
    };
    return PortalUI.load(host, "Loading the order…", async () => {
      const order = await read();
      return [order, await this.readInvoices(order)];
    }, ([order, invoices]) => this.paintDetail(host, order, invoices, refresh, read, tab));
  },

  /** What the supplier has invoiced on the order; a one-time link session cannot read it. */
  async readInvoices(order) {
    if (order.order_link_only || !order.lines) return [];
    return PortalAPI.json(`/orders/${encodeURIComponent(order.no)}/invoices`).catch(() => []);
  },

  trail(order, invoices) {
    const closed = order.state === "closed" && order.status !== "received";
    const received = order.status === "received" || order.status === "part_received";
    const accepted = order.answer_status === "accepted" || order.answer_receipt?.kind === "accept";
    const invoiced = invoices.length > 0;
    const paid = invoices.some((invoice) => invoice.status === "paid");
    const steps = [
      { name: "PO", done: true, lines: [PortalUI.short(order.sent_at)] },
      { name: "Confirmed", done: accepted, lines: order.answered_at ? [PortalUI.short(order.answered_at)] : [] },
      { name: "Shipped", done: order.dispatched, lines: order.dispatched_on ? [PortalUI.short(order.dispatched_on)] : [] },
      { name: "Goods received", done: order.status === "received", part: order.status === "part_received" },
      { name: "Invoice", done: invoiced, lines: invoiced ? [PortalUI.short(invoices[0].received_at)] : [] },
      { name: "Paid", done: paid },
    ];
    const now = closed || order.answer_status === "declined" ? -1 : steps.findIndex((step) => !step.done);
    return UI.recordTrail({ label: "Order progress", steps, now, plain: true });
  },

  items(order) {
    if (!order.lines.length) return UI.recordEmpty("No items on this order.");
    return PortalUI.grid("Items", [
      { key: "item", label: "Item" }, { key: "qty", label: "Qty", numeric: true, width: 120 },
      { key: "price", label: "Unit price", numeric: true, width: 130 }, { key: "due", label: "Due date", width: 110 },
      { key: "gst", label: "GST", numeric: true, width: 80 }, { key: "amount", label: "Amount", numeric: true, width: 140 },
    ], order.lines.map((line) => ({ key: line.line_no, cells: {
      item: UI.tableText(PortalUI.itemName(line) || "Item"), qty: escapeHtml(UI.quantity(line.qty, line.uom)),
      price: PortalUI.exact(line.unit_price, line.currency), due: PortalUI.short(line.delivery_on),
      gst: line.gst_rate == null ? "—" : `${escapeHtml(formatQty(line.gst_rate))}%`, amount: PortalUI.exact(line.taxable),
    } })), { open: false }) + `<dl class="portal-totals">
      ${(order.charges || []).map((charge) => `<div><dt>${escapeHtml(charge.label)}</dt><dd>${PortalUI.money(charge.amount)}</dd></div>`).join("")}
      <div><dt>Taxable value</dt><dd>${PortalUI.money(order.taxable)}</dd></div><div><dt>GST</dt><dd>${PortalUI.money(order.gst)}</dd></div>
      <div class="is-total"><dt>Total</dt><dd>${PortalUI.money(order.total)}</dd></div></dl>${order.msme_agreement ? `<p class="portal-hint">${escapeHtml(order.payment_summary || order.msme_agreement)}</p>` : ""}`;
  },

  canAnswer(order) {
    return !order.read_only && ["sent", "part_received"].includes(order.status) && ["unanswered", "accepted"].includes(order.answer_status);
  },

  pdfPath(order) {
    return order.pdf_url?.startsWith(PortalAPI.base + "/orders/") ? order.pdf_url.slice(PortalAPI.base.length) : "";
  },

  receiptWords({ kind, at }) {
    const answer = { accept: "accepted", decline: "declined", change: "asked for a change" }[kind] || "answered";
    return `Already ${answer} on ${PortalUI.date(at, true)}`;
  },

  paintDetail(host, order, invoices, refresh, read, active = "") {
    if (order.answer_receipt && !order.lines) {
      const button = '<button type="button" class="btn btn-primary" data-view-order>View order</button>';
      host.innerHTML = PortalUI.heading("Purchase order " + order.no) + UI.card({
        title: this.receiptWords(order.answer_receipt), actions: button,
        body: (order.answer_receipt.superseded ? "<p>Use the latest email for the current version.</p>" : "") + PortalUI.notice(),
      });
      host.querySelector("[data-view-order]")?.addEventListener("click", async (event) => {
        const opener = event.currentTarget;
        opener.disabled = true;
        try {
          const record = await read(true);
          if (host.isConnected) this.paintDetail(host, record, [], refresh, read, "items");
        } catch (error) {
          if (host.isConnected) PortalUI.message(host.querySelector("[data-message]"), PortalUI.error(error), true);
        } finally {
          opener.disabled = false;
        }
      });
      return;
    }
    const canAnswer = this.canAnswer(order);
    const toConfirm = canAnswer && order.answer_status === "unanswered";
    const canShip = !order.order_link_only && order.dispatch_lines?.length > 0;
    const back = order.order_link_only ? "" : UI.backLink("#/orders", "Orders");
    const when = order.state === "to_confirm" && order.ack_due_on ? `Confirm by <b>${escapeHtml(UI.date(order.ack_due_on))}</b>${order.confirm_late_days > 0 ? ` · <span class="portal-late">${escapeHtml(PortalUI.days(order.confirm_late_days))} late</span>` : ""}`
      : order.due_on ? `Due date <b>${escapeHtml(UI.date(order.due_on))}</b>${order.late_days > 0 ? ` · <span class="portal-late">${escapeHtml(PortalUI.days(order.late_days))} late</span>` : ""}` : "";
    const buttons = [toConfirm ? '<button type="button" class="btn btn-primary" data-order-action="confirm">Confirm</button>' : "",
      !toConfirm && canShip ? '<button type="button" class="btn btn-primary" data-order-action="ship">Ship</button>' : "",
      canAnswer ? '<button type="button" class="btn" data-order-action="change">Ask change</button>' : "",
      toConfirm ? '<button type="button" class="btn" data-order-action="decline">Decline</button>' : ""].join("");
    const pdf = this.pdfPath(order) ? '<button type="button" class="btn btn-sm" data-order-pdf>Download PDF</button>' : "";
    const first = order.lines[0];
    const titleItem = order.lines.length === 1 ? PortalUI.itemName(first) : plural(order.lines.length, "item");
    const tabs = [
      { key: "items", label: "Items", html: this.items(order) },
      { key: "dispatch", label: "Dispatch", html: this.dispatchTab(order) },
      { key: "history", label: "History", html: this.history(order) },
    ];
    if (!order.order_link_only && (this.canInvoice(order) || invoices.length)) {
      tabs.push({ key: "invoices", label: "Invoices", html: '<div data-order-invoices></div>' });
    }
    host.innerHTML = `${buttons ? PortalUI.dbar(when, buttons) : ""}${back}
      <div class="portal-title"><h1><span class="portal-doc">${escapeHtml(order.no)}</span> · ${escapeHtml(titleItem)} · ${PortalUI.money(order.total)}</h1>${this.status(order)}
        <div class="portal-title-actions">${pdf}</div></div>
      ${PortalUI.facts([PortalUI.buyerFact({ name: order.buyer, phone: order.buyer_phone }), PortalUI.fact("Deliver to", order.deliver_to),
        PortalUI.fact("Due date", order.due_on ? UI.date(order.due_on) : ""),
        PortalUI.fact("Payment terms", order.issued_payment_terms || order.payment_terms)])}
      <div class="card portal-record-trail">${this.trail(order, invoices)}</div>
      <section class="card portal-tab-card">${UI.tabs("portal-order-tabs", tabs, tabs.some((tab) => tab.key === active) ? active : "items")}</section>`;
    host.querySelectorAll("[data-order-action]").forEach((button) => {
      button.onclick = () => ({ confirm: () => this.confirm(order, refresh), change: () => this.askChange(order, refresh),
        decline: () => this.decline(order, refresh), ship: () => this.ship(order, refresh) })[button.dataset.orderAction]();
    });
    this.invoices(host.querySelector("[data-order-invoices]"), order, invoices, refresh);
    this.bindPdf(host, order);
    PortalUI.bindTables(host);
  },

  dispatchTab(order) {
    const notes = order.dispatch_notes || [];
    if (order.order_link_only) return UI.recordEmpty("Dispatch notes are sent from the portal.");
    return PortalUI.grid("Dispatch", [
      { key: "date", label: "Dispatch date", width: 150 }, { key: "arrive", label: "Expected arrival", width: 150 }, { key: "items", label: "Items" },
      { key: "vehicle", label: "Vehicle", width: 150 }, { key: "lr", label: "LR number", width: 150 },
    ], notes.map((note, index) => ({ key: index, cells: {
      date: PortalUI.date(note.shipped_on), arrive: PortalUI.date(note.expected_on),
      items: note.lines.map((line) => `${PortalUI.text(line.name)} · ${escapeHtml(UI.quantity(line.qty, line.uom))}`).join("<br>"),
      vehicle: PortalUI.text(note.vehicle), lr: PortalUI.text(note.lr_no),
    } })), { open: false, empty: "No shipments yet" });
  },

  history(order) {
    const rows = [{ at: order.sent_at, who: order.buyer || "Buyer", what: order.version > 1 ? `Issued the order, version ${order.version}` : "Issued the order" }];
    if (order.answered_at) rows.push({ at: order.answered_at, who: "You", what: "Confirmed the order" });
    for (const note of order.dispatch_notes || []) {
      rows.push({ at: note.shipped_on, who: "You", what: `Sent a dispatch note: ${note.lines.map((line) => UI.quantity(line.qty, line.uom)).join(", ")}` });
    }
    if (order.answer_status === "change_pending") rows.push({ at: null, who: "You", what: "Asked for a change" });
    if (order.answer_status === "declined") rows.push({ at: null, who: "You", what: "Declined the order" });
    rows.sort((a, b) => String(a.at || "9999").localeCompare(String(b.at || "9999")));
    return PortalUI.grid("History", [{ key: "at", label: "Date", width: 200 }, { key: "who", label: "By", width: 200 }, { key: "what", label: "What" }],
      rows.map((row, index) => ({ key: index, cells: { at: row.at ? PortalUI.date(row.at, String(row.at).includes("T")) : "—", who: escapeHtml(row.who), what: escapeHtml(row.what) } })), { open: false });
  },

  /** An invoice can be sent once the order is accepted or goods have arrived. */
  canInvoice(order) {
    return ["sent", "part_received", "received"].includes(order.status)
      && (order.answer_status === "accepted" || order.status !== "sent");
  },

  invoiceWords: {
    with_accounts: ["With accounts", "waiting"], booked: ["Received by accounts", "info"], on_hold: ["On hold", "waiting"],
    approved: ["Approved for payment", "done"], part_paid: ["Part paid", "info"], paid: ["Paid", "done"],
    returned: ["Not accepted", "blocked"],
  },

  invoices(host, order, rows, refresh) {
    if (!host) return;
    const path = `/orders/${encodeURIComponent(order.no)}/invoices`;
    const list = rows.length ? `<ul class="portal-profile-list">${rows.map((row) => {
      const [label, tone] = this.invoiceWords[row.status] || ["With accounts", "waiting"];
      const name = row.invoice_no ? `Invoice ${row.invoice_no}` : row.file || "Invoice";
      const detail = [row.total ? PortalUI.money(row.total, "INR", true) : "", PortalUI.date(row.received_at)]
        .filter((part) => part && part !== "—").join(" · ");
      return `<li><div><strong>${PortalUI.text(name)}</strong><small>${escapeHtml(detail)}</small></div>${UI.pill(label, tone === "blocked" ? tone : "muted")}</li>`;
    }).join("")}</ul>` : '<p class="portal-muted">No invoice sent yet.</p>';
    const form = this.canInvoice(order) ? `<form class="portal-form" data-invoice-form>
        <label>Invoice file (PDF or image)<input type="file" name="file" accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp" required></label>
        <div><button class="btn btn-primary" type="submit">Send invoice</button></div>${PortalUI.notice()}</form>` : "";
    host.innerHTML = `<div class="portal-stack">${list}${form}</div>`;
    const upload = host.querySelector("[data-invoice-form]");
    if (!upload) return;
    const write = PortalAPI.writer();
    PortalUI.bind(upload, async (data) => {
      const file = data.get("file");
      if (!file?.size) throw new Error("Choose the invoice file.");
      if (!await UI.confirmAction({ title: "Send the invoice?", message: file.name, confirmLabel: "Send" })) return;
      const body = new FormData();
      body.set("file", file);
      await write(path, "POST", body);
      UI.toast("Invoice sent");
      if (host.isConnected) await refresh("invoices");
    }, { uploadFeedback: false });
  },

  bindPdf(host, order) {
    const button = host.querySelector("[data-order-pdf]");
    if (!button) return;
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const response = await PortalAPI.response(this.pdfPath(order), { accept: "application/pdf" });
        const file = await response.blob();
        if (!host.isConnected) return;
        if (file.type.split(";")[0] !== "application/pdf") throw new Error("The order PDF could not be opened.");
        const url = URL.createObjectURL(file);
        const link = document.createElement("a");
        link.href = url;
        link.download = `${String(order.no).replace(/[^a-z0-9_-]/gi, "_")}-v${order.version}.pdf`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } catch (error) {
        UI.toast(PortalUI.error(error), "error");
      } finally {
        button.disabled = false;
      }
    });
  },

  /** The signed-in contact, who is recorded as the person who accepted. */
  async contact() {
    const details = await PortalUI.profileDetails().catch(() => null);
    const name = details?.contact_name || "";
    return { name, designation: details?.contacts?.find((contact) => contact.name === name)?.role || "" };
  },

  subtitle(order) {
    const first = order.lines[0];
    return [order.lines.length === 1 ? `${PortalUI.itemName(first)} · ${UI.quantity(first.qty, first.uom)}` : plural(order.lines.length, "item"),
      UI.money(order.total, true)].join(" · ");
  },

  async confirm(order, refresh) {
    const me = await this.contact();
    const lines = order.lines;
    PortalUI.dialog({
      title: `Confirm ${order.no}`, sub: this.subtitle(order), submit: "Confirm",
      body: `<div class="portal-fields">${lines.map((line) => PortalUI.dateField(
        lines.length > 1 ? `Delivery date · ${PortalUI.itemName(line) || "Item"}` : "Delivery date", `promised-${line.line_no}`, line.delivery_on)).join("")}
        <label>Payment terms<textarea readonly rows="2">${escapeHtml(order.payment_summary || order.payment_terms || "")}</textarea></label></div>
        ${me.name ? "" : '<label>Your name<input name="acceptor_name" maxlength="150" autocomplete="name" required></label>'}
        ${me.designation ? "" : '<label>Designation<input name="acceptor_designation" maxlength="150" autocomplete="organization-title" required></label>'}
        <label>Note for the buyer (optional)<textarea name="reason" rows="3" maxlength="300"></textarea></label>
        ${order.msme_agreement ? `<label class="portal-check"><input type="checkbox" name="msme_agreement" required>
          <span>I agree to the MSME payment deadline (${escapeHtml(order.msme_agreement)}) and late-payment interest under section 16 of the MSMED Act.</span></label>` : ""}`,
      onSubmit: async (data) => {
        const promised_dates = lines.flatMap((line) => {
          const date = data.get(`promised-${line.line_no}`);
          return date ? [{ line_no: line.line_no, date }] : [];
        });
        const acceptance = {
          name: me.name || data.get("acceptor_name").trim(), designation: me.designation || data.get("acceptor_designation").trim(),
          payment_terms: order.payment_terms, msme_agreement: data.has("msme_agreement") ? order.msme_agreement : null,
        };
        await this.answer(order, { answer: "confirm", body: { answer: "accept", changes: [], promised_dates, acceptance,
          reason: data.get("reason").trim() || null }, refresh, done: "Order confirmed" });
      },
    });
  },

  askChange(order, refresh) {
    const lines = order.lines;
    PortalUI.dialog({
      title: `Ask change on ${order.no}`, sub: this.subtitle(order), submit: "Send",
      body: `${lines.map((line) => `<div class="portal-line-block">${lines.length > 1 ? `<strong>${escapeHtml(PortalUI.itemName(line) || "Item")}</strong>` : ""}
        <div class="portal-fields">${PortalUI.dateField("Delivery date", `delivery_on-${line.line_no}`, line.delivery_on)}
          <label>Quantity<input name="qty-${line.line_no}" inputmode="decimal" pattern="[0-9]+([.][0-9]{1,4})?" value="${escapeHtml(formatQty(line.qty, line.uom))}"></label>
          <label>Unit price<input name="unit_price-${line.line_no}" inputmode="decimal" pattern="${PortalUI.moneyPattern}" value="${escapeHtml(PortalUI.money(line.unit_price, line.currency).replace(/^[^\d]+/, ""))}"></label></div></div>`).join("")}
        <label>Reason<textarea name="reason" rows="3" maxlength="500" required></textarea></label>`,
      onSubmit: async (data) => {
        const same = (field, line, typed) => (field === "delivery_on" ? typed === line.delivery_on : Number(typed.replaceAll(",", "")) === Number(line[field]));
        const changes = lines.flatMap((line) => ["delivery_on", "qty", "unit_price"].flatMap((field) => {
          const typed = (data.get(`${field}-${line.line_no}`) || "").trim();
          return typed && !same(field, line, typed) ? [{ line_no: line.line_no, field, value: field === "unit_price" ? typed.replaceAll(",", "") : typed }] : [];
        }));
        if (!changes.length) throw new Error("Change a date, quantity or price for at least one item.");
        await this.answer(order, { body: { answer: "change", changes, promised_dates: [], acceptance: null, reason: data.get("reason").trim() },
          refresh, done: "Change sent to the buyer" });
      },
    });
  },

  decline(order, refresh) {
    const reasons = ["Cannot supply this quantity", "Cannot meet the due date", "Price no longer valid", "Other"];
    PortalUI.dialog({
      title: `Decline ${order.no}`, sub: this.subtitle(order), submit: "Decline", danger: true,
      body: `<fieldset class="portal-radios"><legend class="sr-only">Reason</legend>${reasons.map((reason, index) =>
        `<label><input type="radio" name="why" value="${escapeHtml(reason)}"${index ? "" : " checked"}> ${escapeHtml(reason)}</label>`).join("")}</fieldset>
        <label>Note for the buyer (optional)<textarea name="note" rows="3" maxlength="300"></textarea></label>`,
      onSubmit: async (data) => {
        const why = data.get("why");
        const note = data.get("note").trim();
        if (why === "Other" && !note) throw new Error("Tell the buyer why.");
        await this.answer(order, { body: { answer: "decline", changes: [], promised_dates: [], acceptance: null, reason: note ? `${why}: ${note}` : why },
          refresh, done: "Order declined" });
      },
    });
  },

  async answer(order, { body, refresh, done }) {
    const result = await PortalAPI.writer()(`/orders/${encodeURIComponent(order.no)}/answer`, "POST", { po_version: order.version, ...body });
    UI.toast(done);
    if (result) await refresh("items");
  },

  ship(order, refresh) {
    const lines = order.dispatch_lines || [];
    const items = new Map(order.lines.map((line) => [line.line_no, line]));
    const left = lines.length === 1 ? UI.quantity(lines[0].qty, items.get(lines[0].line_no)?.uom) : plural(lines.length, "item");
    PortalUI.dialog({
      title: `Ship ${order.no}`, sub: `${this.subtitle(order).split(" · ")[0]} · ${left} left to ship`, submit: "Send dispatch note",
      body: `<div class="portal-fields">${lines.map((line) => {
        const item = items.get(line.line_no);
        const name = PortalUI.itemName(item) || "Item";
        return `<label>${lines.length > 1 ? escapeHtml(name) + " · " : ""}Quantity shipped<input name="qty-${line.line_no}" inputmode="decimal"
          pattern="[0-9]+([.][0-9]{1,4})?" value="${escapeHtml(formatQty(line.qty, item?.uom))}" aria-label="Quantity shipped for ${escapeHtml(name)}"></label>`;
      }).join("")}
        ${PortalUI.dateField("Dispatch date", "shipped_on", businessToday())}${PortalUI.dateField("Expected arrival", "expected_on")}
        <label>Vehicle number<input name="vehicle" maxlength="150"></label><label>LR number<input name="lr_no" maxlength="150"></label>
        <label>Invoice number (optional)<input name="invoice_no" maxlength="150"></label></div>`,
      onSubmit: async (data, form) => {
        const quantities = Object.fromEntries(lines.flatMap((line) => {
          const qty = data.get(`qty-${line.line_no}`)?.trim();
          return qty && !/^0+(?:[.]0+)?$/.test(qty) ? [[line.line_no, qty]] : [];
        }));
        if (!Object.keys(quantities).length) throw new Error("Enter the quantity shipped for at least one item.");
        const shipped_on = data.get("shipped_on");
        if (!shipped_on) throw new Error("Enter the dispatch date.");
        await PortalAPI.writer()(`/orders/${encodeURIComponent(order.no)}/dispatch`, "POST", {
          po_version: order.version, shipped_on, quantities, expected_on: data.get("expected_on") || null,
          vehicle: data.get("vehicle").trim() || null, lr_no: data.get("lr_no").trim() || null,
          invoice_no: data.get("invoice_no").trim() || null,
        });
        UI.toast("Dispatch note sent");
        await refresh("dispatch");
      },
    });
  },
};
