const PortalOrders = {
  render(host, no) {
    if (no) return this.detail(host, no);
    host.innerHTML = PortalUI.heading("Purchase orders") + '<div class="portal-stack" data-order-list></div>';
    const list = host.querySelector("[data-order-list]");
    const filters = [
      ["confirm", "To confirm", (order) => order.status === "sent" && order.answer_status === "unanswered"],
      ["open", "Open", (order) => PortalOrders.isOpen(order)],
      ["closed", "Closed", (order) => ["closed", "received", "cancelled"].includes(order.status)], ["all", "All"],
    ];
    let selected = "all";
    return PortalUI.paged(list, "/orders", "Loading purchase orders…", (items, more) =>
      PortalUI.filtered(list, "Show orders", filters, selected, items,
        (results, rows, filter) => this.paintList(host, results, rows, filter), (key) => { selected = key; }, { more }));
  },

  paintList(host, results, orders, filter) {
    results.innerHTML = orders.length ? UI.card({ cls: "portal-list-card", body: PortalUI.table(
      ["Item and purchase order", "Items", "Delivery date", "Status", "Your answer", "Amount"], orders.map((order) => [
        UI.recordButton(PortalUI.itemName(order.lines[0]) || order.no, order.no), escapeHtml(plural(order.lines.length, "item")),
        PortalUI.date(this.deliveryDate(order)), this.orderStatus(order), PortalUI.status(order.answer_status),
        PortalUI.money(order.total, "INR", true),
      ]), { keys: orders.map((order) => order.no), open: true, values: orders.map((order) => ({ 2: this.deliveryDate(order) })) })
    }) : UI.emptyState({ title: filter === "all" ? "No purchase orders yet" : "No orders in this view" });
    const table = results.querySelector(".suite-table-scroll");
    if (!table) return;
    table.dataset.portalBound = "";
    UI.bindTable(table, { onOpen: (no, opener) => this.open(host, no, opener, (updated) => {
      Object.assign(orders.find((order) => order.no === no), updated);
      const row = opener.closest("tr");
      if (row) {
        row.cells[3].innerHTML = this.orderStatus(updated);
        row.cells[4].innerHTML = PortalUI.status(updated.answer_status);
      }
    }) });
  },

  /** Issued and not yet fully delivered: the supplier can still answer or ask for a change. */
  isOpen(order) {
    return ["sent", "part_received"].includes(order.status);
  },

  orderStatus(order) {
    return order.dispatched && order.status === "sent" ? UI.statusChip("Dispatched", "done") : PortalUI.status(order.status);
  },

  deliveryDate(order) {
    return order.lines.map((line) => line.delivery_on).filter(Boolean).sort()[0];
  },

  detail(host, no) {
    host.innerHTML = UI.backLink("#/orders", "Purchase orders") + `<div class="portal-columns portal-order-columns">
      <aside data-order-index></aside><div class="portal-stack" data-order-detail></div></div>`;
    const index = host.querySelector("[data-order-index]");
    void this.paintIndex(index, no);
    const detail = host.querySelector("[data-order-detail]");
    return PortalUI.load(detail, "Loading the purchase order…",
      () => PortalAPI.json(`/orders/${encodeURIComponent(no)}`), (order) => this.paintDetail(detail, order));
  },

  /** The list beside an open order; painted again after an answer so its status matches. */
  paintIndex(index, no) {
    return PortalUI.paged(index, "/orders", "Loading purchase orders…", (orders) => {
      index.innerHTML = UI.card({ title: "Orders", body: orders.length ? `<ul class="portal-queues">${orders.map((order) => {
        const line = order.lines[0];
        return `<li><a href="#/orders/${encodeURIComponent(order.no)}"${order.no === no ? ' aria-current="page"' : ""}>
          <span><b>${PortalUI.text(PortalUI.itemName(line) || order.no)}</b>
          <small>${PortalUI.text(order.no)} · ${PortalUI.date(this.deliveryDate(order))}</small></span>
          <span>${PortalUI.status(order.answer_status)}<small>${PortalUI.money(order.total, "INR", true)}</small></span>
        </a></li>`;
      }).join("")}</ul>` : UI.recordEmpty("No data yet") });
    });
  },

  linkDetail(host, no) {
    return PortalUI.load(host, "Loading the purchase order…",
      () => PortalAPI.json(`/orders/${encodeURIComponent(no)}`), (order) => this.paintDetail(host, order));
  },

  options(order) {
    return {
      title: "Purchase order", number: order.no, status: this.orderStatus(order),
      amount: order.total == null ? "" : PortalUI.money(order.total, "INR", true),
      owner: order.answer_status === "unanswered" && this.isOpen(order) ? "Supplier" : "",
      nextStep: this.isOpen(order) && order.answer_status === "unanswered" ? "Send your answer"
        : order.answer_status === "change_pending" ? "Buyer reviews your changes" : "",
      facets: [["Version", PortalUI.text(order.version)], ["Next delivery", PortalUI.date(this.deliveryDate(order))],
        ["Your answer", PortalUI.status(order.answer_status)], ["Deliver to", PortalUI.text(order.deliver_to)],
        ["Payment terms", PortalUI.text(order.payment_summary || order.payment_terms)], ["Buyer", PortalUI.text(order.buyer)],
        ["Price basis", PortalUI.text(order.contract ? `Contract ${order.contract}` : "")],
        ["Issued", PortalUI.date(order.sent_at, true)]],
    };
  },

  items(order) {
    return order.lines.length ? PortalUI.table(
      ["Item", "Quantity", "Unit price", "Delivery date", "GST", "Amount"], order.lines.map((line) => [
        `<details><summary>${PortalUI.item(line)}</summary>${UI.facts([
          ["Order line", PortalUI.text(line.line_no)], ["Price basis", "Issued purchase order"],
        ])}</details>`,
        escapeHtml(PortalUI.quantity(line.qty, line.uom)),
        escapeHtml(PortalUI.money(line.unit_price, line.currency, true)), PortalUI.date(line.delivery_on),
        line.gst_rate == null ? "—" : `${escapeHtml(formatQty(line.gst_rate))}%`,
        PortalUI.money(line.amount, line.currency, true),
      ])) : UI.recordEmpty("No items on this order.");
  },

  activity(order) {
    return order.answer_status && order.answer_status !== "unanswered"
      ? [{ title: "Supplier response", detail: PortalUI.labels[order.answer_status]?.[0], date: order.answered_at }] : [];
  },

  canAnswer(order) {
    return this.isOpen(order) && ["unanswered", "accepted"].includes(order.answer_status);
  },

  pdfPath(order) {
    return order.pdf_url?.startsWith(PortalAPI.base + "/orders/") ? order.pdf_url.slice(PortalAPI.base.length) : "";
  },

  pdfButton(order) {
    return this.pdfPath(order) ? '<button type="button" class="btn" data-order-pdf>Download order PDF</button>' : "";
  },

  answerButton(order) {
    if (!this.canAnswer(order)) return "";
    if (order.answer_status === "accepted") return '<button type="button" class="btn btn-primary" data-open-answer="change">Ask for a change</button>';
    return `<button type="button" class="btn btn-primary" data-open-answer="accept">Confirm order</button>
      <button type="button" class="btn" data-open-answer="change">Ask for a change</button>
      <button type="button" class="btn portal-danger" data-open-answer="decline">Decline</button>`;
  },

  open(host, no, opener, onUpdate) {
    const href = `#/orders/${encodeURIComponent(no)}`;
    return PortalUI.recordPreview(host, opener, { title: "Purchase order", number: no, href },
      `/orders/${encodeURIComponent(no)}`, (panel, order, refresh) => {
        onUpdate?.(order);
        UI.refreshPanel(panel, {
          id: "portal-preview", ...this.options(order), href, items: this.items(order), activity: this.activity(order),
          body: '<div data-order-answer></div>' + this.documents(order) + PortalUI.notice(),
          footer: this.answerButton(order) + this.pdfButton(order),
        });
        this.wireRecord(panel, order, refresh);
        PortalUI.bindTables(panel);
      });
  },

  paintDetail(host, order) {
    if (order.answer_receipt) {
      const { kind, at } = order.answer_receipt;
      const answer = { accept: "Accepted", decline: "Declined", change: "Change asked" }[kind] || "Recorded";
      host.innerHTML = PortalUI.heading("Purchase order " + order.no) + UI.card({ title: "Answer recorded", body:
        UI.callout("success", "", `You answered on ${PortalUI.date(at, true)}: ${answer}`) +
        "<p>Ask the buyer to reopen the answer if you need to correct it.</p>" });
      return;
    }
    host.innerHTML = UI.objectHeader({ ...this.options(order), actions: this.answerButton(order) + this.pdfButton(order) }) +
      `<div class="doc-layout"><div class="doc-main">
        ${UI.card({ title: "Delivery schedule", body: this.items(order) })}
        ${this.documents(order)}<div data-order-answer></div>${PortalUI.notice()}
      </div><div class="doc-side">${UI.card({ title: "Activity",
        body: this.activity(order).length ? UI.timeline(this.activity(order)) : UI.recordEmpty("No supplier response recorded.") })}</div></div>`;
    this.wireRecord(host, order, async () => {
      const refreshed = await PortalAPI.json(`/orders/${encodeURIComponent(order.no)}`);
      if (host.isConnected) {
        this.paintDetail(host, refreshed);
        PortalUI.bindTables(host);
        const index = host.closest(".portal-order-columns")?.querySelector("[data-order-index]");
        if (index) void this.paintIndex(index, order.no);
      }
    });
  },

  documents(order) {
    if (order.order_link_only) return "";
    return `<div class="portal-columns">
      ${UI.card({ title: "Dispatch note", body: order.dispatched ? UI.statusChip("Dispatch recorded", "done")
        : '<p>No data yet</p><a href="#/messages">Find the dispatch link in Messages</a>' })}
      ${UI.card({ title: "Invoices", body: '<div data-order-invoices></div>' })}
    </div>`;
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

  invoices(host, order) {
    if (!host) return;
    const path = `/orders/${encodeURIComponent(order.no)}/invoices`;
    const paint = (rows) => {
      const list = rows.length ? `<ul class="portal-profile-list">${rows.map((row) => {
        const [label, tone] = this.invoiceWords[row.status] || ["With accounts", "waiting"];
        const name = row.invoice_no ? `Invoice ${row.invoice_no}` : row.file || "Invoice";
        const detail = [row.total ? PortalUI.money(row.total, "INR", true) : "", PortalUI.date(row.received_at)]
          .filter((part) => part && part !== "—").join(" · ");
        return `<li><div><strong>${PortalUI.text(name)}</strong><small>${escapeHtml(detail)}</small></div>${UI.pill(label, tone)}</li>`;
      }).join("")}</ul>` : '<p class="cell-muted">No invoice sent yet.</p>';
      const form = this.canInvoice(order) ? `<form class="portal-form" data-invoice-form>
          <label>Invoice file (PDF or image)<input type="file" name="file" accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp" required></label>
          ${UI.formActions({ primary: '<button class="btn btn-primary" type="submit">Send invoice</button>' })}
          ${PortalUI.notice()}</form>` : "";
      host.innerHTML = list + form;
      const upload = host.querySelector("[data-invoice-form]");
      if (!upload) return;
      const write = PortalAPI.writer();
      PortalUI.bind(upload, async (data) => {
        const file = data.get("file");
        if (!file?.size) throw new Error("Choose the invoice file.");
        const body = new FormData();
        body.set("file", file);
        await write(path, "POST", body);
        UI.actionToast({ number: order.no, outcome: "invoice sent", next: { message: "Accounts checks it before payment" },
          href: `#/orders/${encodeURIComponent(order.no)}` });
        if (host.isConnected) this.invoices(host, order);
      }, { uploadFeedback: false });
    };
    void PortalUI.load(host, "Loading invoices", () => PortalAPI.json(path), paint);
  },

  wireRecord(host, order, refresh) {
    if (!order.order_link_only) this.invoices(host.querySelector("[data-order-invoices]"), order);
    const pdfPath = this.pdfPath(order);
    if (pdfPath) {
      const button = host.querySelector("[data-order-pdf]");
      const notice = host.querySelector("[data-message]");
      button.addEventListener("click", async () => {
        button.disabled = true;
        try {
          const response = await PortalAPI.response(pdfPath, { accept: "application/pdf" });
          const file = await response.blob();
          if (!host.isConnected) return;
          if (file.type.split(";")[0] !== "application/pdf") throw new Error("The order PDF could not be opened.");
          const url = URL.createObjectURL(file);
          const link = document.createElement("a");
          link.href = url;
          link.download = `${String(order.no).replace(/[^a-z0-9_-]/gi, "_")}-v${order.version}.pdf`;
          link.click();
          setTimeout(() => URL.revokeObjectURL(url), 1000);
          UI.actionToast({ number: order.no, outcome: "downloaded", next: { message: "Check your downloads" }, href: `#/orders/${encodeURIComponent(order.no)}` });
        } catch (error) {
          if (host.isConnected) PortalUI.message(notice, PortalUI.error(error), true);
        } finally { button.disabled = false; }
      });
    }
    if (this.canAnswer(order)) {
      const answer = host.querySelector("[data-order-answer]");
      this.answer(answer, order, refresh);
      host.querySelectorAll("[data-open-answer]").forEach((button) => button.onclick = () => {
        const select = answer.querySelector("select");
        select.value = button.dataset.openAnswer;
        select.dispatchEvent(new Event("change"));
        const form = select.form;
        (select.value === "change" ? answer.querySelector("[data-change-line] input") || form.elements.reason
          : select.value === "decline" ? form.elements.reason : form.elements.acceptor_name).focus();
      });
    }
  },

  answer(host, order, refresh) {
    const canAnswer = order.answer_status === "unanswered";
    const changeLines = order.lines.map((line) => {
      const no = escapeHtml(line.line_no);
      return `<fieldset class="portal-line" data-change-line="${no}">
        <legend>Line ${no} · ${PortalUI.text(line.description || line.item_name || "Item")}${line.item_code ? ` <span class="doc-no cell-muted">${PortalUI.text(line.item_code)}</span>` : ""}</legend>
        <div class="portal-fields">
          ${PortalUI.dateField("New delivery date", `delivery_on-${no}`)}
          <label>New quantity<input name="qty-${no}" inputmode="decimal" pattern="[0-9]+([.][0-9]{1,4})?"></label>
          <label>New unit price (${escapeHtml((line.currency || "INR") === "INR" ? "₹" : line.currency)})<input name="unit_price-${no}" inputmode="decimal" pattern="[0-9]+([.][0-9]{1,2})?"></label>
        </div>
      </fieldset>`;
    }).join("");
    // Accepting confirms a delivery date per line; a later date than ordered goes to the buyer as a change.
    const dates = canAnswer ? order.lines.map((line) =>
      PortalUI.dateField(`Delivery date for ${PortalUI.itemName(line) || "line " + line.line_no}`,
        `promised-${line.line_no}`, line.delivery_on)).join("") : "";
    host.innerHTML = UI.card({ title: canAnswer ? "Order Response" : "Change Request", body: `
      <form class="portal-form">
        <label>Answer<select name="answer" required>
          ${canAnswer ? '<option value="">Choose an answer</option><option value="accept">Accept</option><option value="decline">Decline</option>' : ""}
          <option value="change">Ask for a change</option>
        </select></label>
        ${canAnswer ? `<fieldset class="portal-line portal-fields" data-order-acceptance><legend>Payment agreement</legend>
          <label>Name<input name="acceptor_name" maxlength="150" autocomplete="name" required></label>
          <label>Designation<input name="acceptor_designation" maxlength="150" autocomplete="organization-title" required></label>
          <label class="portal-check"><input type="checkbox" name="payment_terms" required>
            <span>I accept the order and its payment terms.</span></label>
          ${order.msme_agreement ? `<label class="portal-check"><input type="checkbox" name="msme_agreement" required>
            <span>I agree to the MSME payment deadline above and late-payment interest under section 16 of the MSMED Act.</span></label>` : ""}
        </fieldset>` : ""}
        ${dates ? `<fieldset class="portal-line portal-fields" data-order-dates><legend>Confirm delivery dates</legend>
          ${dates}</fieldset>` : ""}
        <div class="portal-stack" data-order-changes>
          ${changeLines}
        </div>
        <label data-order-reason>Reason<textarea name="reason" rows="3" maxlength="500"></textarea></label>
        ${UI.formActions({ primary: '<button type="submit" class="btn btn-primary">Send answer</button>' })}
        ${PortalUI.notice()}
      </form>` });
    const form = host.querySelector("form");
    const changes = form.querySelector("[data-order-changes]");
    const promised = form.querySelector("[data-order-dates]");
    const agreement = form.querySelector("[data-order-acceptance]");
    const changeFields = [...changes.querySelectorAll("input")];
    const reason = form.elements.reason;
    const update = () => {
      const answer = form.elements.answer.value;
      changes.hidden = answer !== "change";
      changeFields.forEach((field) => { field.disabled = changes.hidden; });
      if (promised) promised.disabled = promised.hidden = answer !== "accept";
      if (agreement) agreement.disabled = agreement.hidden = answer !== "accept";
      reason.required = ["decline", "change"].includes(answer);
      reason.disabled = !reason.required && !(order.order_link_only && answer === "accept");
      reason.closest("label").hidden = reason.disabled;
    };
    form.elements.answer.addEventListener("change", update);
    update();
    const write = PortalAPI.writer();
    PortalUI.bind(form, async (data) => {
      const answer = data.get("answer");
      const fields = ["delivery_on", "qty", "unit_price"];
      const proposals = answer === "change" ? order.lines.flatMap((line) => fields.flatMap((field) => {
        const value = data.get(`${field}-${line.line_no}`)?.trim();
        return value ? [{ line_no: line.line_no, field, value }] : [];
      })) : [];
      const explanation = data.get("reason")?.trim() || null;
      if (answer !== "accept" && !explanation) throw new Error("Enter a reason for your answer.");
      if (answer === "change" && !proposals.length) throw new Error("Enter at least one change.");
      if (order.order_link_only && !await UI.confirmAction({ title: "Send your answer?", message: order.no,
        confirmLabel: "Send answer", danger: answer === "decline" })) return;
      const promisedDates = answer === "accept" && promised ? order.lines.flatMap((line) => {
        const date = data.get(`promised-${line.line_no}`);
        return date ? [{ line_no: line.line_no, date }] : [];
      }) : [];
      const acceptance = answer === "accept" ? {
        name: data.get("acceptor_name").trim(),
        designation: data.get("acceptor_designation").trim(),
        payment_terms: data.has("payment_terms") ? order.payment_terms : null,
        msme_agreement: data.has("msme_agreement") ? order.msme_agreement : null,
      } : null;
      const result = await write(`/orders/${encodeURIComponent(order.no)}/answer`, "POST", {
        po_version: order.version, answer, changes: proposals, reason: explanation, promised_dates: promisedDates,
        acceptance,
      });
      if (!host.isConnected) return;
      const next = {
        accepted: "Acceptance sent to the buyer", declined: "Decline reason sent to the buyer",
        change_pending: "Buyer reviews your changes", change_applied: "Delivery schedule updated",
      }[result.status] || "Buyer can see your response";
      UI.actionToast({ number: order.no, outcome: "response sent", next: { message: next },
        href: `#/orders/${encodeURIComponent(order.no)}` });
      await refresh();
    });
  },
};
