const PortalOrders = {
  tabs: [["new", "New"], ["accepted", "Accepted"], ["dispatched", "Dispatched"], ["completed", "Completed"]],

  render(host, no, tab) {
    if (no) {
      host.innerHTML = UI.backLink("#/orders", "Purchase orders") + '<div class="rec-page portal-record" data-order-detail></div>';
      return this.linkDetail(host.querySelector("[data-order-detail]"), no, false, tab);
    }
    host.innerHTML = PortalUI.heading("Purchase orders") + '<div class="portal-stack" data-order-list></div>';
    const list = host.querySelector("[data-order-list]");
    return PortalUI.paged(list, "/orders", "Loading purchase orders…", (orders, more) => {
      const active = list.querySelector('[aria-selected="true"]')?.dataset.tab || "new";
      list.innerHTML = `<section class="card portal-tab-card">${UI.tabs("portal-order-list", this.tabs.map(([key, label]) => {
        const rows = orders.filter((order) => this.bucket(order) === key);
        return { key, label, count: more ? undefined : rows.length, html: this.list(rows, label) };
      }), active)}</section>`;
      list.querySelectorAll(".suite-table-scroll").forEach((table) => {
        table.dataset.portalBound = "";
        UI.bindTable(table, { onOpen: (number) => this.open(number) });
      });
      list.querySelectorAll("[data-order-dispatch]").forEach((button) => button.onclick = (event) => {
        event.stopPropagation();
        this.open(button.dataset.orderDispatch, "dispatch");
      });
    });
  },

  list(rows, label) {
    return rows.length ? PortalUI.table(
      ["Purchase order", "Delivery date", "Status", "Total", "Action"], rows.map((order) => {
        const name = PortalUI.itemName(order.lines[0]);
        const other = order.lines.length - 1;
        return [
          UI.recordButton(order.no, [name, other > 0 ? `and ${plural(other, "more item")}` : ""].filter(Boolean).join(" ")),
          PortalUI.date(this.deliveryDate(order)), this.orderStatus(order), PortalUI.money(order.total),
          order.can_dispatch && !order.dispatched
            ? `<button type="button" class="btn btn-sm" data-order-dispatch="${escapeHtml(order.no)}">Dispatch note</button>` : "—",
        ];
      }), { keys: rows.map((order) => order.no), open: true, values: rows.map((order) => ({ 1: this.deliveryDate(order) })) }
    ) : UI.recordEmpty(`No orders in ${label.toLowerCase()}.`);
  },

  bucket(order) {
    if (["cancelled", "closed", "received"].includes(order.status) || order.answer_status === "declined") return "completed";
    if (order.dispatched || order.status === "part_received") return "dispatched";
    return order.answer_status === "unanswered" ? "new" : "accepted";
  },

  isOpen(order) {
    return ["sent", "part_received"].includes(order.status);
  },

  deliveryDate(order) {
    return order.lines.map((line) => line.delivery_on).filter(Boolean).sort()[0];
  },

  orderStatus(order) {
    const delivered = { cancelled: "Cancelled", closed: "Closed", received: "Received", part_received: "Part received" };
    let words = delivered[order.status];
    if (this.isOverdue(order)) words = "Overdue";
    else if (!words) {
      if (order.answer_status === "declined") words = "Declined";
      else if (order.dispatched) words = [order.dispatched_on ? `Dispatched ${PortalUI.date(order.dispatched_on)}` : "Dispatched",
        order.expected_on ? `arriving ${PortalUI.date(order.expected_on)}` : ""].filter(Boolean).join(" · ");
      else if (order.answer_status === "accepted") {
        const due = this.deliveryDate(order);
        words = due ? `Accepted · deliver by ${PortalUI.date(due)}` : "Accepted";
      } else if (order.answer_status === "change_pending") words = "Change asked · waiting for buyer";
      else words = "Awaiting your answer";
    }
    const blocked = ["cancelled", "declined"].includes(order.status) || order.answer_status === "declined" || this.isOverdue(order);
    return UI.pill(words, blocked ? "blocked" : "muted");
  },

  /** Accepted (or part delivered), still to deliver, and the delivery date has passed. */
  isOverdue(order) {
    const due = this.deliveryDate(order);
    const waiting = order.status === "part_received" || (order.status === "sent" && order.answer_status === "accepted" && !order.dispatched);
    return Boolean(due && waiting && due < businessToday());
  },

  open(no, tab = "") {
    location.hash = `#/orders/${encodeURIComponent(no)}${tab ? "/" + tab : ""}`;
  },

  linkDetail(host, no, view = false, tab = "") {
    const path = `/orders/${encodeURIComponent(no)}`;
    const read = (viewOrder = view) => PortalAPI.json(path + (viewOrder ? "?view=true" : ""));
    const refresh = async (active) => {
      const order = await read();
      if (host.isConnected) this.paintDetail(host, order, refresh, read, active);
    };
    return PortalUI.load(host, "Loading the purchase order…", () => read(),
      (order) => this.paintDetail(host, order, refresh, read, tab));
  },

  trail(order) {
    const received = order.status === "received";
    const accepted = order.answer_status === "accepted" || order.answer_receipt?.kind === "accept";
    const steps = [
      { name: "Order issued", done: true, lines: [PortalUI.date(order.sent_at, true)] },
      { name: "Accepted", done: accepted, lines: order.answered_at ? [PortalUI.date(order.answered_at, true)] : [] },
      { name: "Dispatched", done: order.dispatched, lines: order.dispatched_on
        ? [PortalUI.date(order.dispatched_on)] : this.deliveryDate(order) ? [`Deliver by ${PortalUI.date(this.deliveryDate(order))}`] : [] },
      { name: "Received", done: received, lines: order.deliver_to ? [PortalUI.text(order.deliver_to)] : [] },
    ];
    const next = order.status === "cancelled" || order.status === "closed" || order.answer_status === "declined"
      ? -1 : received ? -1 : order.dispatched ? 3 : accepted ? 2 : 1;
    return UI.recordTrail({ title: "Order progress", label: "Order progress", steps, now: next });
  },

  items(order) {
    if (!order.lines.length) return UI.recordEmpty("No items on this order.");
    const rows = order.lines.map((line) => [
      escapeHtml(PortalUI.itemName(line) || "Item"),
      escapeHtml(PortalUI.quantity(line.qty, line.uom)),
      PortalUI.money(line.unit_price, line.currency),
      PortalUI.date(line.delivery_on),
      line.gst_rate == null ? "—" : `${escapeHtml(formatQty(line.gst_rate))}%`,
      PortalUI.money(line.taxable),
    ]);
    return PortalUI.table(["Item", "Quantity", "Unit price", "Delivery date", "GST", "Amount"], rows) + UI.facts([
      ...(order.charges || []).map((charge) => [charge.label, PortalUI.money(charge.amount)]),
      ["Total excl. GST", PortalUI.money(order.taxable)], ["GST", PortalUI.money(order.gst)],
      ["Total incl. GST", PortalUI.money(order.total)],
    ]);
  },

  canAnswer(order) {
    return !order.read_only && this.isOpen(order) && ["unanswered", "accepted"].includes(order.answer_status);
  },

  pdfPath(order) {
    return order.pdf_url?.startsWith(PortalAPI.base + "/orders/") ? order.pdf_url.slice(PortalAPI.base.length) : "";
  },

  pdfButton(order) {
    return this.pdfPath(order) ? '<button type="button" class="btn" data-order-pdf>Download order PDF</button>' : "";
  },

  receiptWords({ kind, at }) {
    const answer = { accept: "accepted", decline: "declined", change: "asked for a change" }[kind] || "answered";
    return `Already ${answer} on ${PortalUI.date(at, true)}`;
  },

  paintDetail(host, order, refresh, read, active = "") {
    if (order.answer_receipt && !order.lines) {
      const button = '<button type="button" class="btn btn-primary" data-view-order>View your order</button>';
      host.innerHTML = PortalUI.heading("Purchase order " + order.no) + UI.card({
        title: this.receiptWords(order.answer_receipt), actions: button,
        body: (order.answer_receipt.superseded ? "<p>Use the latest email for the current version.</p>" : "") + PortalUI.notice(),
      });
      host.querySelector("[data-view-order]")?.addEventListener("click", async (event) => {
        const opener = event.currentTarget;
        opener.disabled = true;
        try {
          const record = await read(true);
          if (host.isConnected) this.paintDetail(host, record, refresh, read, "lines");
        } catch (error) {
          if (host.isConnected) PortalUI.message(host.querySelector("[data-message]"), PortalUI.error(error), true);
        } finally {
          opener.disabled = false;
        }
      });
      return;
    }
    const canAnswer = this.canAnswer(order);
    const canDispatch = !order.order_link_only && order.dispatch_lines?.length;
    const primary = canAnswer && order.answer_status === "unanswered" ? ["answer", "Answer order"]
      : canDispatch ? ["dispatch", "Create dispatch note"] : null;
    const terms = UI.facts([["Deliver to", PortalUI.text([order.deliver_to, order.deliver_to_address].filter(Boolean).join(" · "))],
      ["Delivery terms", PortalUI.text(order.delivery_terms)],
      ...(order.receiving_hours ? [["Receiving hours", PortalUI.text(order.receiving_hours)]] : []),
      ["Payment terms", PortalUI.text(order.payment_summary || order.issued_payment_terms || order.payment_terms)],
      ...(order.msme_agreement ? [["MSME agreement", PortalUI.text(order.msme_agreement)]] : []),
      ["Buyer", PortalUI.text([order.buyer, order.buyer_email].filter(Boolean).join(" · "))]]);
    const tabs = [
      { key: "answer", label: "Answer", html: canAnswer ? '<div data-order-answer></div>'
        : order.answer_receipt ? `<p>${escapeHtml(this.receiptWords(order.answer_receipt))}.</p>` : this.orderStatus(order) },
      { key: "lines", label: "Lines", html: this.items(order) },
      { key: "terms", label: "Terms", html: terms },
      { key: "dispatch", label: "Dispatch", html: '<div data-order-dispatch-tab></div>' },
      { key: "documents", label: "Documents", html: `<div class="portal-stack">${this.pdfButton(order)}${
        order.order_link_only ? "" : '<div data-order-invoices></div>'}${PortalUI.notice()}</div>` },
    ];
    host.innerHTML = `<div class="rec-page portal-record">
      <header class="card rec-head"><div><div class="rec-head-title"><h1>Purchase order ${PortalUI.text(order.no)}</h1>${this.orderStatus(order)}</div>
        <p class="rec-head-line">Issued ${PortalUI.date(order.sent_at)} · ${escapeHtml(plural(order.lines.length, "item"))}
          · ${PortalUI.money(order.total)}${order.ack_due_on ? ` · Answer by ${PortalUI.date(order.ack_due_on)}` : ""}
          ${order.answer_receipt?.superseded ? ` · Earlier version ${PortalUI.text(order.version)}` : ""}</p></div>
        ${primary ? `<button type="button" class="btn btn-primary" data-order-action="${primary[0]}">${primary[1]}</button>` : ""}</header>
      <div class="card portal-record-trail">${this.trail(order)}</div>
      <section class="card portal-tab-card">${UI.tabs("portal-order-tabs", tabs, active || (canAnswer ? "answer" : "lines"))}</section>
    </div>`;
    host.querySelector("[data-order-action]")?.addEventListener("click", (event) => {
      const key = event.currentTarget.dataset.orderAction;
      UI.showTab("portal-order-tabs", key);
      if (key === "dispatch") host.querySelector("[data-open-dispatch]")?.click();
      else host.querySelector("#portal-order-tabs-tab-answer").focus();
    });
    const answer = host.querySelector("[data-order-answer]");
    if (answer) this.answer(answer, order, refresh);
    this.dispatch(host.querySelector("[data-order-dispatch-tab]"), order, refresh);
    this.invoices(host.querySelector("[data-order-invoices]"), order);
    this.bindPdf(host, order);
    PortalUI.bindTables(host);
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
        return `<li><div><strong>${PortalUI.text(name)}</strong><small>${escapeHtml(detail)}</small></div>${UI.pill(label, tone === "blocked" ? tone : "muted")}</li>`;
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
        if (!await UI.confirmAction({ title: "Send the invoice?", message: file.name })) return;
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

  bindPdf(host, order) {
    const button = host.querySelector("[data-order-pdf]");
    if (!button) return;
    const notice = button.parentElement.querySelector("[data-message]");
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
        if (host.isConnected) PortalUI.message(notice, PortalUI.error(error), true);
      } finally {
        button.disabled = false;
      }
    });
  },

  answer(host, order, refresh) {
    const names = { accept: "Accept order", change: "Send change request", decline: "Decline order" };
    const actions = order.answer_status === "accepted" ? ["change"] : ["accept", "change", "decline"];
    const choices = {
      accept: ["Accept", "Confirm delivery dates and terms"],
      change: ["Ask for a change", "Propose a new date, quantity or price"],
      decline: ["Decline", "Tell the buyer why you can’t supply this order"],
    };
    host.innerHTML = `<div class="portal-order-choices">${actions.map((action) => `
      <details class="portal-order-choice" name="order-answer"${action === actions[0] ? " open" : ""}>
        <summary><strong>${choices[action][0]}</strong> <span>${choices[action][1]}</span></summary>
        <form class="portal-form" data-order-choice="${action}">
          ${action === "accept" ? this.acceptance(order) : action === "change" ? this.changeFields(order) : ""}
          ${action !== "accept" ? `<label>${action === "decline" ? "Why you can’t supply this order" : "Reason for the changes"}
            <textarea name="reason" rows="3" maxlength="500" required></textarea></label>` : ""}
          <div><button class="btn ${action === "decline" ? "portal-danger" : "btn-primary"}" type="submit">${names[action]}</button></div>
          ${PortalUI.notice()}
        </form>
      </details>`).join("")}</div>`;
    const write = PortalAPI.writer();
    host.querySelectorAll("[data-order-choice]").forEach((form) => PortalUI.bind(form, async (data) => {
      const answer = form.dataset.orderChoice;
      const changes = answer === "change" ? order.lines.flatMap((line) => ["delivery_on", "qty", "unit_price"].flatMap((field) => {
        const typed = data.get(`${field}-${line.line_no}`)?.trim();
        const value = field === "unit_price" ? typed?.replaceAll(",", "") : typed;
        return value ? [{ line_no: line.line_no, field, value }] : [];
      })) : [];
      const reason = data.get("reason")?.trim() || null;
      if (answer !== "accept" && !reason) throw new Error("Enter a reason for your answer.");
      if (answer === "change" && !changes.length) throw new Error("Enter a new date, quantity or price for at least one item.");
      const promised_dates = answer === "accept" ? order.lines.flatMap((line) => {
        const date = data.get(`promised-${line.line_no}`);
        return date ? [{ line_no: line.line_no, date }] : [];
      }) : [];
      const acceptance = answer === "accept" ? {
        name: data.get("acceptor_name").trim(), designation: data.get("acceptor_designation").trim(),
        payment_terms: order.payment_terms, msme_agreement: data.has("msme_agreement") ? order.msme_agreement : null,
      } : null;
      const dates = [...new Set(promised_dates.map((line) => PortalUI.date(line.date)))].join(", ");
      const message = answer === "accept" && dates ? `${order.no} · Delivery: ${dates}` : order.no;
      if (!await UI.confirmAction({ title: names[answer] + "?", message, danger: answer === "decline" })) return;
      const result = await write(`/orders/${encodeURIComponent(order.no)}/answer`, "POST",
        { po_version: order.version, answer, changes, reason, promised_dates, acceptance });
      if (!host.isConnected) return;
      const next = { accepted: "Acceptance sent to the buyer", declined: "Decline reason sent to the buyer",
        change_pending: "Buyer reviews your changes", change_applied: "Delivery schedule updated" }[result.status];
        UI.toast(next || "Response sent");
      await refresh("answer");
    }));
  },

  acceptance(order) {
    return `<div class="portal-stack">
      ${order.lines.map((line) => `<div class="portal-answer-line">
        <div><strong>${escapeHtml(PortalUI.itemName(line) || "Item")}</strong><small>${escapeHtml(PortalUI.quantity(line.qty, line.uom))}</small></div>
        <div><small>Need by</small>${PortalUI.date(line.delivery_on)}</div>
        ${PortalUI.dateField("You deliver by", `promised-${line.line_no}`, line.delivery_on)}
      </div>`).join("")}
      <p class="portal-rule-note">${this.limitWords(order, false)} Choose a working day at the delivery location.</p>
      <div class="portal-fields">
        <label>Your name<input name="acceptor_name" maxlength="150" autocomplete="name" required></label>
        <label>Designation<input name="acceptor_designation" maxlength="150" autocomplete="organization-title" required></label>
        <label>Note for the buyer (optional)<input name="reason" maxlength="300"></label>
      </div>
      <p>${PortalUI.text(order.payment_summary || order.payment_terms)}</p>
      <label class="portal-check"><input type="checkbox" name="payment_terms" required>
        <span>I accept the order and its payment terms.</span></label>
      ${order.msme_agreement ? `<label class="portal-check"><input type="checkbox" name="msme_agreement" required>
        <span>I agree to the MSME payment deadline above and late-payment interest under section 16 of the MSMED Act.</span></label>` : ""}
    </div>`;
  },

  limitWords(order, price) {
    const slips = [...new Set(order.lines.map((line) => line.slip_days).filter((days) => days != null))];
    const prices = [...new Set(order.lines.map((line) => line.price_rise_pct).filter((pct) => pct != null))];
    const byLine = slips.length > 1 || price && prices.length > 1;
    if (byLine) return "The delivery and price limits vary by item. Changes outside those limits go to the buyer.";
    const limits = [slips.length ? `up to ${plural(slips[0], "working day")} later` : "",
      price && prices.length ? `up to ${formatQty(prices[0])}% higher${slips.length ? " in price" : ""}` : ""].filter(Boolean);
    return limits.length ? `Changes ${limits.join(" or ")} may be accepted automatically. Other changes go to the buyer.`
      : "Changes may need the buyer’s review.";
  },

  changeFields(order) {
    return `<p class="cell-muted">Fill in the fields you want to change.</p>
      ${order.lines.map((line) => {
        const no = escapeHtml(line.line_no);
        return `<fieldset class="portal-line" data-change-line="${no}"><legend>${escapeHtml(PortalUI.itemName(line) || "Item")}</legend>
          <div class="portal-fields">
            ${PortalUI.dateField(`New date · currently ${PortalUI.date(line.delivery_on)}`, `delivery_on-${no}`)}
            <label>New quantity · currently ${escapeHtml(PortalUI.quantity(line.qty, line.uom))}
              <input name="qty-${no}" inputmode="decimal" pattern="[0-9]+([.][0-9]{1,4})?"></label>
            <label>New unit price · currently ${PortalUI.money(line.unit_price, line.currency)}
              <input name="unit_price-${no}" inputmode="decimal" pattern="${PortalUI.moneyPattern}"></label>
          </div></fieldset>`;
      }).join("")}
      <p class="portal-rule-note">${this.limitWords(order, true)} Larger price changes may need approval.</p>`;
  },

  dispatch(host, order, refresh) {
    const lines = order.dispatch_lines || [];
    const notes = order.dispatch_notes || [];
    const items = new Map(order.lines.map((line) => [line.line_no, line]));
    const history = notes.length ? PortalUI.table(["Dispatch date", "Expected arrival", "Vehicle", "LR number", "Items"],
      notes.map((note) => [PortalUI.date(note.shipped_on), PortalUI.date(note.expected_on), PortalUI.text(note.vehicle),
        PortalUI.text(note.lr_no), note.lines.map((line) => `${PortalUI.text(line.name)} · ${escapeHtml(PortalUI.quantity(line.qty, line.uom))}`).join("<br>")]))
      : `<p>${order.dispatched ? "Dispatch recorded." : "No dispatch note recorded."}</p>`;
    host.innerHTML = `<div class="portal-stack">${history}${lines.length ? `
      <div><button type="button" class="btn btn-primary" data-open-dispatch aria-expanded="false">Create dispatch note</button></div>
      <form class="portal-form" data-dispatch-form hidden>
        ${PortalUI.table(["Item", "Left to ship", "Quantity"], lines.map((line) => {
          const item = items.get(line.line_no);
          const name = PortalUI.itemName(item) || "Item";
          return [escapeHtml(name), escapeHtml(PortalUI.quantity(line.qty, item?.uom)),
            `<input name="qty-${line.line_no}" aria-label="Quantity for ${escapeHtml(name)}" inputmode="decimal"
              pattern="[0-9]+([.][0-9]{1,4})?">`];
        }))}
        <div class="portal-fields">
          ${PortalUI.dateField("Dispatch date", "shipped_on")}
          ${PortalUI.dateField("Expected arrival", "expected_on")}
          <label>Vehicle number<input name="vehicle" maxlength="150"></label>
          <label>LR number<input name="lr_no" maxlength="150"></label>
          <label>Invoice number (optional)<input name="invoice_no" maxlength="150"></label>
        </div>
        <div><button class="btn btn-primary" type="submit">Send dispatch note</button></div>${PortalUI.notice()}
      </form>` : ""}</div>`;
    const form = host.querySelector("[data-dispatch-form]");
    if (!form) return;
    form.elements.shipped_on.required = true;
    const opener = host.querySelector("[data-open-dispatch]");
    opener.onclick = () => {
      form.hidden = !form.hidden;
      opener.setAttribute("aria-expanded", String(!form.hidden));
      if (!form.hidden) form.querySelector("input").focus();
    };
    const write = PortalAPI.writer();
    PortalUI.bind(form, async (data) => {
      const quantities = Object.fromEntries(lines.flatMap((line) => {
        const qty = data.get(`qty-${line.line_no}`)?.trim();
        return qty && !/^0+(?:[.]0+)?$/.test(qty) ? [[line.line_no, qty]] : [];
      }));
      if (!Object.keys(quantities).length) throw new Error("Enter the quantity shipped for at least one item.");
      const shipped_on = data.get("shipped_on");
      const message = `${order.no} · Dispatch on ${PortalUI.date(shipped_on)} · ${plural(Object.keys(quantities).length, "item")}`;
      if (!await UI.confirmAction({ title: "Send the dispatch note?", message })) return;
      await write(`/orders/${encodeURIComponent(order.no)}/dispatch`, "POST", {
        po_version: order.version, shipped_on, quantities, expected_on: data.get("expected_on") || null,
        vehicle: data.get("vehicle").trim() || null, lr_no: data.get("lr_no").trim() || null,
        invoice_no: data.get("invoice_no").trim() || null,
      });
      if (!host.isConnected) return;
      UI.toast("Dispatch note sent");
      await refresh("dispatch");
    });
  },
};
