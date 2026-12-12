/** The purchase order as seen by people who work on delivery. */
const PoDeliveryView = {
  render(container, po) {
    UI.loadStyles("/css/po-delivery-view.css");
    OpsKit.loadStyles();
    container.innerHTML = this.page(po);
  },

  qty(value, uom) {
    return UI.quantity(value, uom, 4);
  },

  link(label, href) {
    return href ? `<a href="${escapeHtml(href)}">${escapeHtml(label)}</a>` : escapeHtml(label);
  },

  /** The order's delivery status: [words, tone, hover], the same words as the store's Expected deliveries list. */
  state(po, open, receipts) {
    if (po.sending) return ["Being sent", "sent"];
    const single = open.length === 1 ? open[0] : null;
    const balance = single ? this.qty(single.still_due, single.uom) : plural(open.length, "line");
    const due = `${balance} still to come${po.due ? " by " + UI.listDate(po.due) : ""}`;
    if (po.days_late) return [`Late · ${plural(po.days_late, "working day")}`, "blocked", due];
    if (po.past_due) return ["Due date passed", "blocked", due]; // no working day has passed since the date yet
    if (po.awaiting_delivery) {
      if (receipts.length) return ["Partly received", "waiting", due];
      if (po.dispatches.some((note) => note.in_transit_lines.length)) return ["On the way", "sent", due];
      return ["Expected", "sent", due];
    }
    if (receipts.some((receipt) => receipt.inspection === "pending")) return ["To inspect", "waiting"];
    return {
      pending: ["Waiting for approval", "waiting"],
      approved: ["PO to send", "waiting"],
      cancelled: ["Cancelled", "draft"],
      rejected: ["Rejected", "rejected"],
      closed: ["Closed", "draft"],
      received: ["Received", "received"],
    }[po.status] || [UI.sentenceCase(String(po.status || "").replaceAll("_", " ")), "sent"];
  },

  page(po) {
    const esc = escapeHtml;
    const open = po.lines.filter((line) => line.open && !line.service);
    const receipts = po.receipts.filter((receipt) => receipt.status === "posted");
    const [label, tone, reason = ""] = this.state(po, open, receipts);
    const requestHref = po.request_no && Auth.can("request.view", "audit.view")
      ? "#/requisitions/" + encodeURIComponent(po.request_no) : "";
    const first = po.lines.length === 1 ? po.lines[0] : null;
    const inbound = Auth.can("grn.create", "grn.inspect", "po.create");
    const back = inbound ? UI.backLink(ReceivingView.inboundListHref(), "Expected deliveries")
      : Auth.can("po.create", "po.approve", "po.send", "invoice.view", "audit.view")
        ? UI.backLink("#/purchase-orders", "Purchase orders") : "";
    const deliveries = this.deliveryRows(po);
    const header = UI.recordHeader({
      number: po.id, title: po.supplier || "",
      status: OpsKit.headerStatus(label, tone, reason),
      facts: [
        ["For", po.request_no ? `${UI.documentNumber(po.request_no, { href: requestHref, showType: false })}${po.requester ? " · " + esc(po.requester) : ""}` : ""],
        ["Items", first ? esc(`${first.name || first.item_code} · ${this.qty(first.qty, first.uom)}`) : esc(plural(po.lines.length, "item"))],
        ["Deliver to", esc(po.ship_to_name || po.ship_to_address || "")],
        ["Due", po.due ? esc(UI.listDate(po.due)) : ""],
        ["Buyer", this.buyer(po)],
      ],
      trail: this.trail(po, requestHref, open, receipts),
      primary: po.can_receive ? UI.nextStep("Receive", { href: ReceivingView.receiveHref(po.id) }) : "",
      more: [this.reminder(po)],
    });
    return `<article class="rec-page po-delivery ops-record">
      ${back}
      ${header}
      <section class="card po-delivery-tabs">${UI.tabs("poDeliveryTabs", [
        { key: "items", label: "Items", count: po.lines.length, html: this.items(po.lines) },
        { key: "deliveries", label: "Deliveries", count: deliveries.length, html: this.deliveries(deliveries) },
      ], "items")}</section>
    </article>`;
  },

  /** The order's trail: request to quality check, the dates and people under each step. */
  trail(po, requestHref, open, receipts) {
    const pending = receipts.filter((receipt) => receipt.inspection === "pending");
    const inspected = receipts.filter((receipt) => receipt.inspected_at);
    const latestReceipt = receipts[0];
    const receivedText = po.lines.length === 1 && latestReceipt
      ? `${this.qty(po.lines[0].received_qty, "")} of ${this.qty(po.lines[0].qty, po.lines[0].uom)}`
      : latestReceipt && plural(receipts.length, "receipt");
    const passed = inspected.filter((receipt) => receipt.inspection === "passed").length;
    const qualityText = [
      passed ? `${plural(passed, "receipt")} passed` : "",
      pending.length ? `${plural(pending.length, "receipt")} to inspect` : "",
      inspected.some((receipt) => receipt.inspection === "failed") ? "Some goods rejected" : "",
    ].filter(Boolean).join(" · ");
    const day = (date) => date ? UI.listDate(date) : "";
    const lines = (...values) => values.filter(Boolean).map((value) => escapeHtml(value));
    const dated = (name, date, by, href, doneName) => ({ name, doneName, done: Boolean(date), lines: lines(day(date), date && by), href });
    const late = po.days_late ? `Late · ${plural(po.days_late, "working day")}` : po.past_due ? "Due date passed" : "";
    const noCheck = latestReceipt && !pending.length && !inspected.length;
    return OpsKit.trail([
      dated("Request", po.request_at, po.requester, requestHref),
      dated("Approval", po.approved_at, po.approver, "", "Approved"),
      po.rfq_no && dated("RFQ", po.rfq_sent_at, po.rfq_sent_by),
      po.rfq_no && dated("Award", po.awarded_at, po.awarded_by),
      dated("PO", po.sent_at, po.sent_by, "", "PO sent"),
      dated("Supplier confirmation", po.accepted_at, po.accepted_at && (po.acceptor || po.supplier), "", "Supplier confirmed"),
      { name: "Delivery", doneName: "Goods received", done: Boolean(latestReceipt) && !open.length,
        part: Boolean(latestReceipt) && open.length > 0, bad: Boolean(late),
        lines: lines(receivedText, late || (!latestReceipt && po.due ? "due " + day(po.due) : "")),
        href: latestReceipt && this.receiptHref(latestReceipt) },
      { name: "Quality check", skipped: noCheck, done: Boolean(latestReceipt) && !pending.length && !open.length,
        part: Boolean(latestReceipt) && pending.length > 0, lines: lines(qualityText) },
    ], { label: "Order progress", stopped: ["cancelled", "rejected", "closed"].includes(po.status) });
  },

  /** The buyer to contact: name, phone and email as links. */
  buyer(po) {
    const { name, email, phone } = po.buyer || {};
    const mail = email ? `mailto:${encodeURIComponent(email).replace("%40", "@")}` : "";
    return [escapeHtml(name), phone && `<a href="tel:${escapeHtml(phone.replace(/[^+\d]/g, ""))}">${escapeHtml(phone)}</a>`,
      email && this.link(email, mail)].filter(Boolean).join(" · ");
  },

  /** Under More while goods are still to come: an email to the buyer asking for a supplier reminder. */
  reminder(po) {
    const { name, email } = po.buyer || {};
    if (!email || !po.awaiting_delivery) return "";
    const mail = `mailto:${encodeURIComponent(email).replace("%40", "@")}?subject=${encodeURIComponent("Delivery reminder for " + po.id)}&body=${encodeURIComponent(
      `Hello${name ? " " + name : ""},\n\nPlease send ${po.supplier} a delivery reminder for purchase order ${po.id}.\n`)}`;
    return UI.moreItem("Ask buyer to send a reminder", { href: mail, icon: "mail" });
  },

  /** A line's delivery status: plain words, a chip only for a late line. */
  lineStatus(line) {
    if (line.days_late) return OpsKit.status(`Late · ${plural(line.days_late, "working day")}`, { act: true, tone: "blocked" });
    if (line.past_due) return OpsKit.status("Due date passed", { act: true, tone: "blocked" });
    if (line.service) return OpsKit.status("Service", { reason: "The requester confirms this service" });
    const words = { open: "Expected", part_received: "Partly received", received: "Received", closed: "Closed", cancelled: "Cancelled" };
    const fallback = line.open ? Number(line.received_qty) > 0 ? "Partly received" : "Expected" : "Received";
    return OpsKit.status(words[line.status] || (line.status ? UI.sentenceCase(String(line.status).replaceAll("_", " ")) : fallback));
  },

  items(lines) {
    const esc = escapeHtml;
    return `<div class="po-delivery-table"><table aria-label="Order items">
      <thead><tr><th>Item</th><th class="num">Ordered</th><th class="num">Received</th>
        <th class="num">Accepted</th><th class="num">Still to come</th><th>Due</th><th>Status</th></tr></thead>
      <tbody>${lines.map((line) => {
        const name = line.name || line.item_code || "—";
        const href = line.item_code && Auth.can("master.view") ? "#/items/" + encodeURIComponent(line.item_code) : "";
        const quantities = [line.qty, line.received_qty, line.passed_qty, line.still_due];
        const status = this.lineStatus(line);
        return `<tr><td>${this.link(name, href)}${line.item_code && line.item_code !== name ? ` <span class="cell-muted">${esc(line.item_code)}</span>` : ""}</td>
          ${quantities.map((qty) => `<td class="num">${esc(this.qty(qty, line.uom))}</td>`).join("")}
          <td class="${line.days_late || line.past_due ? "po-delivery-late" : ""}">${esc(line.due ? UI.listDate(line.due) : "—")}</td>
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
      at: note.shipped_on, what: "Supplier dispatched" + (note.expected_on ? `, expected ${UI.listDate(note.expected_on)}` : ""),
      document: note.lr_no && `Transport receipt ${note.lr_no}`, by: po.supplier,
      qty: note.lines.map((line) => this.qty(line.qty, line.uom)).join(" · "),
    }));
    for (const receipt of po.receipts) {
      const link = UI.documentNumber(receipt.id, { href: this.receiptHref(receipt), showType: false });
      const qty = (field) => receipt.quantities.filter((line) => line[field] != null)
        .map((line) => this.qty(line[field], line.uom)).join(" · ");
      rows.push({
        at: receipt.at, posted: true, what: receipt.status === "reversed" ? "Receipt reversed" : "Received",
        link, document: receipt.challan, by: receipt.receiver, qty: qty("received"),
      });
      if (receipt.status === "posted" && receipt.inspected_at) rows.push({
        at: receipt.inspected_at, what: receipt.inspection === "failed" ? "Quality checked · some goods rejected" : "Quality passed",
        link, by: receipt.inspector, qty: qty("passed"),
      });
    }
    if (po.accepted_at) rows.push({
      at: po.accepted_at, what: "Supplier accepted" + (po.due ? `, delivery ${UI.listDate(po.due)}` : ""),
      by: po.acceptor || po.supplier,
    });
    return rows.sort((a, b) => b.at.localeCompare(a.at));
  },

  deliveries(rows) {
    const esc = escapeHtml;
    return `<div class="po-delivery-table"><table aria-label="Deliveries">
      <thead><tr><th>Date</th><th>What</th><th>Document</th><th>Quantity</th><th>By</th></tr></thead>
      <tbody>${rows.map((row) => `<tr>
        <td>${esc(UI.listDate(OpsKit.day(row.at)))}</td><td>${esc(row.what)}</td>
        <td>${[row.link, row.document && `<span>${esc(row.document)}</span>`].filter(Boolean).join(" · ")}</td>
        <td>${esc(row.qty)}</td><td>${esc(row.by)}</td>
      </tr>`).join("") || '<tr><td colspan="5" class="cell-muted">No dispatch note or receipt yet</td></tr>'}</tbody>
    </table></div>`;
  },
};
