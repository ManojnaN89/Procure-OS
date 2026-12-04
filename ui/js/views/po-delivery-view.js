/** The purchase order as seen by people who work on delivery. */
const PoDeliveryView = {
  async render(container, id) {
    UI.loadStyles("/css/record-page.css");
    UI.loadStyles("/css/po-delivery-view.css");
    const turn = Router.turn;
    container.innerHTML = UI.loadingState(5, "Loading the purchase order…");
    try {
      const po = await API.getPurchaseOrder(encodeURIComponent(id));
      if (container.isConnected && Router.turn === turn) container.innerHTML = this.page(po);
    } catch (error) {
      if (!container.isConnected || Router.turn !== turn) return;
      container.innerHTML = error.status === 403 ? UI.noAccess({ what: "this purchase order", error })
        : UI.errorState({ title: "This purchase order could not load", text: "Reload the page to try again." });
    }
  },

  qty(value, uom) {
    return UI.quantity(value, uom, 4);
  },

  link(label, href) {
    return href ? `<a href="${escapeHtml(href)}">${escapeHtml(label)}</a>` : escapeHtml(label);
  },

  state(po, open, receipts) {
    if (po.days_late) return ["Delivery late", "blocked", "Waiting for delivery", plural(po.days_late, "day") + " late"];
    if (po.awaiting_delivery) {
      const single = open.length === 1 ? open[0] : null;
      const balance = single ? this.qty(single.still_due, single.uom) : plural(open.length, "line");
      const status = receipts.length ? "Partly received" : po.dispatches.some((note) => note.in_transit_lines.length)
        ? "Dispatched" : "Awaiting delivery";
      return [status, "info", `${balance} still to come${po.due ? " on " + UI.date(po.due) : ""}`];
    }
    if (receipts.some((receipt) => receipt.inspection === "pending")) return ["Waiting for inspection", "waiting"];
    return {
      pending: ["Waiting for approval", "waiting"],
      approved: ["Approved", "info", "Waiting for the purchase order to be sent"],
      cancelled: ["Cancelled", "blocked"],
      rejected: ["Rejected", "blocked"],
      closed: ["Closed", "done"],
      received: ["Received", "done"],
    }[po.status] || [UI.sentenceCase(po.status.replaceAll("_", " ")), "info"];
  },

  page(po) {
    const esc = escapeHtml;
    const open = po.lines.filter((line) => line.open && !line.service);
    const receipts = po.receipts.filter((receipt) => receipt.status === "posted");
    const [label, tone, headline = label, late] = this.state(po, open, receipts);
    const requestHref = po.request_no && Auth.can("request.view", "audit.view")
      ? "#/requisitions/" + encodeURIComponent(po.request_no) : "";
    const rfqHref = po.rfq_no && Auth.can("rfq.create", "rfq.send", "po.approve", "contract.manage", "contract.activate", "audit.view")
      ? "#/rfqs/" + encodeURIComponent(po.rfq_no) : "";
    const first = po.lines.length === 1 ? po.lines[0] : null;
    const subtitle = [
      po.request_no && `For ${UI.documentNumber(po.request_no, { href: requestHref, showType: false })}${po.requester ? " by " + esc(po.requester) : ""}`,
      po.rfq_no && `from ${UI.documentNumber(po.rfq_no, { href: rfqHref, showType: false })}`,
      first && esc(first.name || first.item_code),
      first && esc(this.qty(first.qty, first.uom)),
      `deliver to ${esc([po.ship_to_name, po.ship_to_address].filter(Boolean).join(", "))}`,
      po.due && `due ${esc(UI.date(po.due))}`,
    ].filter(Boolean).join(" · ");
    const orderNo = UI.documentNumber(po.id, { showType: false });
    const inbound = Auth.can("grn.create", "grn.inspect", "po.create");
    const back = inbound ? UI.backLink(ReceivingView.inboundListHref(), "Inbound")
      : Auth.can("po.create", "po.approve", "po.send", "invoice.view", "audit.view")
        ? UI.backLink("#/purchase-orders", "Purchase orders") : "";
    const deliveries = this.deliveryRows(po);

    return `<article class="rec-page po-delivery">
      ${back}
      <div class="po-delivery-note">You see the delivery view of this order.</div>
      <header class="card rec-head">
        <div>
          <div class="rec-head-title"><h1>${esc(po.supplier)}</h1>${UI.pill(label, tone, { dot: false })}
            <span class="cell-muted">${orderNo} · v${esc(po.version)}</span></div>
          <p class="rec-head-line">${subtitle}</p>
        </div>
      </header>
      <section class="card" aria-label="Trail">
        ${this.trail(po, requestHref, open, receipts, late)}
        ${this.actions(po, headline, late)}
      </section>
      <section class="card po-delivery-tabs">${UI.tabs("poDeliveryTabs", [
        { key: "items", label: "Items", count: po.lines.length, html: this.items(po.lines) },
        { key: "deliveries", label: "Deliveries", count: deliveries.length, html: this.deliveries(deliveries) },
      ], "items")}</section>
    </article>`;
  },

  trail(po, requestHref, open, receipts, late) {
    const pending = receipts.filter((receipt) => receipt.inspection === "pending");
    const inspected = receipts.filter((receipt) => receipt.inspected_at);
    const latestReceipt = receipts[0];
    const latestInspection = inspected.reduce((latest, receipt) =>
      !latest || receipt.inspected_at > latest.inspected_at ? receipt : latest, null);
    const receivedText = po.lines.length === 1 && latestReceipt
      ? `${this.qty(po.lines[0].received_qty, "")} of ${this.qty(po.lines[0].qty, po.lines[0].uom)}`
      : latestReceipt && plural(receipts.length, "receipt");
    const passed = inspected.filter((receipt) => receipt.inspection === "passed").length;
    const qualityText = [
      passed ? `${plural(passed, "receipt")} passed` : "",
      pending.length ? `${plural(pending.length, "receipt")} to inspect` : "",
      inspected.some((receipt) => receipt.inspection === "failed") ? "Some goods rejected" : "",
      latestReceipt && !pending.length && !inspected.length ? "No inspection needed" : "",
    ].filter(Boolean).join(" · ");
    const day = (date) => date ? UI.date(date, { short: true }) : "";
    const dated = (name, date, by, href) => ({ name, state: date ? "done" : "", detail: day(date), by, href });
    const steps = [
      dated("Request", po.request_at, po.requester, requestHref),
      dated("Approved", po.approved_at, po.approver),
      ...(po.rfq_no ? [dated("RFQ sent", po.rfq_sent_at, po.rfq_sent_by), dated("Award", po.awarded_at, po.awarded_by)] : []),
      dated("PO sent", po.sent_at, po.sent_by),
      dated("Accepted", po.accepted_at, po.accepted_at && (po.acceptor || po.supplier)),
      { name: "Delivery due", state: latestReceipt ? (open.length ? "part" : "done") : "",
        detail: day(po.due), by: late || (po.awaiting_delivery ? `${plural(open.length, "line")} to come` : ""),
        late: Boolean(late) },
      { name: "Received", state: latestReceipt ? (open.length ? "part" : "done") : "",
        detail: receivedText, by: latestReceipt && [day(latestReceipt.at), latestReceipt.receiver].filter(Boolean).join(" · "),
        href: latestReceipt && this.receiptHref(latestReceipt) },
      { name: "Quality", state: !latestReceipt ? "" : pending.length || open.length ? "part" : "done",
        detail: qualityText, by: latestInspection && [day(latestInspection.inspected_at), latestInspection.inspector].filter(Boolean).join(" · ") },
    ];
    return `<ol class="rec-train" style="--rec-steps:${steps.length}">${steps.map((step) => `
      <li class="${step.state ? "is-" + step.state : ""}${step.late ? " po-delivery-late" : ""}">
        <span class="rec-step-mark" aria-label="${{ done: "Done", part: "Partly done" }[step.state] || "To come"}">${step.state === "done" ? "✓" : ""}</span>
        <span class="rec-step-name">${this.link(step.name, step.href)}</span>
        ${[step.detail, step.by].filter(Boolean).map((line) => `<span class="rec-step-lines">${escapeHtml(line)}</span>`).join("")}
      </li>`).join("")}</ol>`;
  },

  actions(po, headline, late) {
    const { name, email, phone } = po.buyer;
    const mail = email ? `mailto:${encodeURIComponent(email).replace("%40", "@")}` : "";
    const reminder = mail && po.awaiting_delivery
      ? `${mail}?subject=${encodeURIComponent("Delivery reminder for " + po.id)}&body=${encodeURIComponent(
        `Hello${name ? " " + name : ""},\n\nPlease send ${po.supplier} a delivery reminder for purchase order ${po.id}.\n`
      )}` : "";
    const buyer = [escapeHtml(name), phone && `<a href="tel:${escapeHtml(phone.replace(/[^+\d]/g, ""))}">${escapeHtml(phone)}</a>`,
      this.link(email, mail)].filter(Boolean).join(" · ");
    return `<div class="po-delivery-now">
      <div class="po-delivery-state"><strong>${escapeHtml(headline)}</strong>
        ${late ? `<span class="po-delivery-late">· ${escapeHtml(late)}</span>` : ""}
        ${po.awaiting_delivery && !po.dispatches.length ? `<span>· no dispatch note from ${escapeHtml(po.supplier)}</span>` : ""}
        ${buyer ? `<span>· Buyer to contact · ${buyer}</span>` : ""}
      </div>
      ${reminder ? `<a class="btn btn-sm" href="${escapeHtml(reminder)}">Ask buyer to send a reminder</a>` : ""}
      ${po.can_receive ? `<a class="btn btn-primary btn-sm" href="${escapeHtml(ReceivingView.receiveHref(po.id))}">Receive</a>` : ""}
    </div>`;
  },

  items(lines) {
    const esc = escapeHtml;
    return `<div class="po-delivery-table"><table aria-label="Order items">
      <thead><tr><th>Item</th><th class="num">Ordered</th><th class="num">Received</th>
        <th class="num">Passed quality</th><th class="num">Still to come</th><th>Due</th><th>Delivery status</th></tr></thead>
      <tbody>${lines.map((line) => {
        const name = line.name || line.item_code || "—";
        const href = line.item_code && Auth.can("master.view") ? "#/items/" + encodeURIComponent(line.item_code) : "";
        const quantities = [line.qty, line.received_qty, line.passed_qty, line.still_due];
        const status = line.days_late ? UI.pill(plural(line.days_late, "day") + " late", "blocked", { dot: false })
          : line.service ? UI.pill("Service", "info", { dot: false })
            : line.status === "part_received" ? UI.pill("Partly received", "info", { dot: false }) : statusBadge(line.status);
        return `<tr><td>${this.link(name, href)}${line.item_code && line.item_code !== name ? ` <span class="cell-muted">${esc(line.item_code)}</span>` : ""}</td>
          ${quantities.map((qty) => `<td class="num">${esc(this.qty(qty, line.uom))}</td>`).join("")}
          <td class="${line.days_late ? "po-delivery-late" : ""}">${esc(UI.date(line.due, { short: true }))}</td>
          <td>${status}</td></tr>`;
      }).join("") || '<tr><td colspan="7" class="cell-muted">No items</td></tr>'}</tbody>
    </table></div>`;
  },

  receiptHref(receipt) {
    return Auth.can("grn.create", "po.create", "audit.view")
      ? ReceivingView.recordHref(receipt.id)
      : Auth.can("grn.inspect") ? ReceivingView.recordHref(receipt.id, receipt.inspection === "pending" ? "pending" : "history") : "";
  },

  deliveryRows(po) {
    const rows = po.dispatches.map((note) => ({
      at: note.shipped_on, what: "Supplier dispatched" + (note.expected_on ? `, expected ${UI.date(note.expected_on)}` : ""),
      document: note.lr_no && `LR ${note.lr_no}`, by: po.supplier,
      qty: note.lines.map((line) => this.qty(line.qty, line.uom)).join(" · "),
    }));
    for (const receipt of po.receipts) {
      const link = UI.documentNumber(receipt.id, { href: this.receiptHref(receipt), showType: false });
      const qty = (field) => receipt.quantities.filter((line) => line[field] != null)
        .map((line) => this.qty(line[field], line.uom)).join(" · ");
      rows.push({
        at: receipt.at, what: receipt.status === "reversed" ? "Receipt reversed" : "Received",
        link, document: receipt.challan, by: receipt.receiver, qty: qty("received"),
      });
      if (receipt.status === "posted" && receipt.inspected_at) rows.push({
        at: receipt.inspected_at, what: receipt.inspection === "failed" ? "Quality checked · some goods rejected" : "Quality passed",
        link, by: receipt.inspector, qty: qty("passed"),
      });
    }
    if (po.accepted_at) rows.push({
      at: po.accepted_at, what: "Supplier accepted" + (po.due ? `, delivery ${UI.date(po.due)}` : ""),
      by: po.acceptor || po.supplier,
    });
    return rows.sort((a, b) => b.at.localeCompare(a.at));
  },

  deliveries(rows) {
    const esc = escapeHtml;
    return `<div class="po-delivery-table"><table aria-label="Deliveries">
      <thead><tr><th>Date</th><th>What</th><th>Document</th><th>Quantity</th><th>By</th></tr></thead>
      <tbody>${rows.map((row) => `<tr>
        <td>${esc(UI.date(row.at, { short: true }))}</td><td>${esc(row.what)}</td>
        <td>${[row.link, row.document && `<span>${esc(row.document)}</span>`].filter(Boolean).join(" · ")}</td>
        <td>${esc(row.qty)}</td><td>${esc(row.by)}</td>
      </tr>`).join("") || '<tr><td colspan="5" class="cell-muted">No dispatch note or receipt yet</td></tr>'}</tbody>
    </table></div>`;
  },
};
