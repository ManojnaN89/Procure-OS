/**
 * The tabs of the purchase requisition page that are its own: Items (each line, its route, where it is now and what
 * came in) and History. The Tracker is the shared TrackerTab; the approval is a step there and rows in History.
 * Each method returns HTML from the request record (`r`) and its page block (`r.page`, the API's `page`); the wiring of
 * the Items tab (the header's Create PO, changing a line's buying route) is in `wireItems`. Shared helpers (links,
 * money, quantities, the line's status) are RequisitionsView's.
 */
const RequisitionTabs = {
  CHIP_WORDS: { contract: "Contract", single_source: "Single source", emergency: "Emergency", reorder: "Safe reorder",
    best_vendor: "Safe reorder", direct: "Direct buy", manual: "Buyer to source" },

  esc(value) { return RequisitionsView.esc(value); },

  /** The line's buying route in a word: "RFQ (3 quotes)", "Contract", "Direct buy". Empty before a route is known. */
  routeWord(route) {
    if (!route) return "";
    if (route.kind === "rfq") return route.quotes ? `RFQ (${plural(route.quotes, "quote")})` : "RFQ";
    return this.CHIP_WORDS[route.kind] || "";
  },

  /** The route as a chip; the reason it was chosen shows on hover and on focus. */
  routeChip(route) {
    const word = this.routeWord(route);
    if (!word) return '<span class="cell-muted">Not decided yet</span>';
    const tone = { contract: "contract", rfq: "rfq" }[route.kind] || "other";
    const reason = route.reason ? UI.displayText(route.reason) : "";
    const chip = `<span class="rq-chip rq-chip-${tone}">${this.esc(word)}</span>`;
    return reason ? `<span class="rq-route" tabindex="0">${chip}<span class="rq-tip" role="tooltip">${this.esc(
      reason.charAt(0).toUpperCase() + reason.slice(1))}</span></span>` : chip;
  },

  /** Where the estimate came from, in the words the screens use. */
  estimateBasis(value) {
    const text = String(value || "");
    if (/^contract/i.test(text)) return "Contract price";
    if (/^last price paid/i.test(text)) return "Last price paid";
    if (/^standard price/i.test(text)) return "Standard price";
    return text ? RequisitionsView.rateSource(text) : "";
  },

  table(label, heads, rows, foot = "") {
    return `<section class="card rq-card"><div class="table-wrap"><table class="data-table rq-table" aria-label="${label}">
      <thead><tr>${heads.map(([head, cls]) => `<th scope="col"${cls ? ` class="${cls}"` : ""}>${head}</th>`).join("")}</tr></thead>
      <tbody>${rows || `<tr><td colspan="${heads.length}" class="cell-muted">Nothing here yet.</td></tr>`}</tbody>
      ${rows && foot ? `<tfoot><tr>${foot}</tr></tfoot>` : ""}</table></div></section>`;
  },

  // ---------------------------------------------------------------- Items

  /** What the buyer does next for a line, named for the step; null when nothing is left to do. */
  nextStep(r, p, line) {
    const state = r.workflow_status || r.status;
    if (state !== "approved" || line.status === "cancelled" || line.order_status || line.source?.po_no) return null;
    if (!line.source) {
      const label = p.lines?.[line.line_no]?.route?.step || "Create PO";
      return r.approval?.can_source ? { step: "source", label } : null;
    }
    if (!Auth.can("po.create")) return null;
    const rfq = (r.related_documents || []).find((doc) => doc.no === line.source.rfq_no);
    if (line.source.rfq_no) return rfq?.status === "awarded" ? { step: "order", label: "Create PO" } : null;
    return ["contract", "direct"].includes(line.source.method) ? { step: "order", label: "Create PO" } : null;
  },

  /** A line whose route may still change: approved, not yet ordered, and its quotation (if any) not yet sent. */
  routeChangeable(r, line) {
    if ((r.workflow_status || r.status) !== "approved" || !Auth.can("rfq.create") || !line.source) return false;
    if (line.status === "cancelled" || line.source.po_no || line.order_status) return false;
    const rfq = (r.related_documents || []).find((doc) => doc.no === line.source.rfq_no);
    return !line.source.rfq_no || rfq?.status === "draft";
  },

  routeMenu(line, route) {
    const options = [];
    if (route !== "rfq") options.push(["rfq", "RFQ (ask suppliers for quotes)"]);
    if (route !== "direct") options.push(["direct", "Direct buy (Manager approves)"]);
    return `<details class="rq-menu"><summary class="rq-dots" aria-label="Change buying route of line ${this.esc(line.line_no)}" title="Change buying route">&#8943;</summary>
      <div class="rq-menu-list"><div class="rq-menu-head">Change buying route</div>
      ${options.map(([key, label]) => `<button type="button" class="rq-option" data-route-option="${key}" data-line="${this.esc(line.line_no)}">${label}</button>`).join("")}</div></details>`;
  },

  routeForm(r, line, route) {
    return `<tr class="rq-route-row" data-route-row="${this.esc(line.line_no)}" hidden><td colspan="9">
      <form class="u-stack rq-route-form" data-request-route="${this.esc(line.line_no)}">
        <input type="hidden" name="route" value="rfq">
        <strong data-route-title></strong>
        <div class="form-grid" data-direct-fields hidden>
          <label class="field">Supplier code<input name="supplier_code" list="req-route-suppliers" disabled></label>
          <label class="field">Unit price (₹)<input name="price" type="number" min="0.01" step="0.01" disabled></label>
        </div>
        <label class="field">Reason<textarea name="reason" rows="2" required></textarea></label>
        <div class="btn-row"><button type="submit" class="btn btn-sm btn-primary">Change route</button>
          <button type="button" class="btn btn-sm" data-route-cancel>Cancel</button></div>
        <p role="status" class="note-line"></p>
      </form></td></tr>`;
  },

  /** Where a line is now: its orders (number and state in words), else where it stands before an order. */
  PO_WORDS: { draft: "draft", submitted: "awaiting approval", approved: "to send", sent: "supplier to confirm", acknowledged: "confirmed",
    part_received: "part received", received: "received", closed: "closed" },

  whereNow(r, line, orders) {
    if (!orders.length) return RequisitionsView.standCell(line, r);
    return orders.map((order) => `${RequisitionsView.linkedNumber("purchase-orders", order.po_no)}${orders.length > 1
      ? ` (${this.esc(formatQty(order.qty))})` : ""} <span class="cell-muted">· ${this.esc(this.PO_WORDS[order.status] || order.status)}</span>`).join("<br>");
  },

  received(orders) {
    if (!orders.length) return '<span class="cell-muted">—</span>';
    const part = (value, uom) => (Number(value) > 0 ? RequisitionsView.quantity(value, uom) : "");
    return orders.map((order) => {
      const tail = receivedTail(part(order.rejected, order.uom), Number(order.received) > 0 || Number(order.rejected) > 0 ? part(order.to_come, order.uom) : "");
      return this.esc(`${formatQty(order.received)} of ${RequisitionsView.quantity(order.qty, order.uom)}`) +
        (tail ? `<div class="cell-muted">${this.esc(tail)}</div>` : "");
    }).join("<br>");
  },

  items(r, p) {
    const lines = (r.lines || []).filter((line) => line.status !== "cancelled" || r.status === "cancelled");
    const sourcing = new Map((p.sourcing || []).map((line) => [String(line.line_no), line.orders || []]));
    let changeable = false;
    const rows = lines.map((line) => {
      const route = p.lines?.[line.line_no]?.route;
      const change = this.routeChangeable(r, line);
      changeable ||= change;
      const orders = sourcing.get(String(line.line_no)) || [];
      const basis = this.estimateBasis(line.est_source);
      const rate = line.est_price != null ? `${UI.wholeMoney(line.est_price)} per ${UI.unit(line.uom) || "unit"}` : "";
      const how = [rate, basis].filter(Boolean).join(" · ");
      return `<tr data-line="${this.esc(line.line_no)}"><td class="cell-muted">${this.esc(line.line_no)}</td>
        <td title="${this.esc(line.item_code || "")}">${this.esc(line.name || "Item")}</td>
        <td>${this.esc(RequisitionsView.quantity(line.qty, line.uom))}</td>
        <td>${this.esc(UI.date(line.need_by || r.need_by, { short: true }))}</td>
        <td>${this.routeChip(route)}</td>
        <td class="num"${how ? ` title="${this.esc(how)}"` : ""}>${RequisitionsView.amount(line.value)}</td>
        <td>${this.whereNow(r, line, orders)}</td>
        <td class="num">${this.received(orders)}</td>
        <td><div class="rq-acts">${change ? this.routeMenu(line, line.source.route || line.source.method) : ""}</div></td></tr>
        ${change ? this.routeForm(r, line, line.source.route || line.source.method) : ""}`;
    }).join("");
    const total = `<td></td><td>Total estimate</td><td></td><td></td><td></td><td class="num">${RequisitionsView.amount(r.amount)}</td><td colspan="3"></td>`;
    const files = RequisitionsView.pageAttachments(r);
    return this.table("Items", [["#"], ["Item"], ["Qty"], ["Due"], ["Route"], ["Estimate", "num"], ["Where it is now"], ["Received", "num"],
      ["<span class=\"sr-only\">Change route</span>"]], rows, total)
      + (changeable ? '<datalist id="req-route-suppliers"></datalist>' : "")
      + ((r.attachments || []).length ? files : "");
  },

  /** The header's "Create PO" step and the per-line change of buying route ("Create RFQ" is wired with the approval actions). */
  wireItems(r, root, refresh) {
    root.querySelectorAll('[data-line-step="order"]').forEach((button) => {
      button.onclick = async () => {
        if (button.disabled) return;
        if (!await UI.confirmAction({ title: `Make the purchase orders for ${r.id}?`,
          message: "Orders are made for the items that are ready to buy.", confirmLabel: "Create PO" }) || !button.isConnected) return;
        button.disabled = true;
        const res = await API.postJSON(`/api/requisitions/${encodeURIComponent(r.id)}/order`, {});
        if (res.ok) UI.toast(`${r.id} · Orders are being made`, "success");
        else UI.toast(RequisitionsView.failWords(res, "The orders could not be made."), "error");
        await refresh();
      };
    });
    const list = root.querySelector("#req-route-suppliers");
    let loaded = false;
    const loadSuppliers = async () => {
      if (loaded || !list) return;
      loaded = true;
      const suppliers = await API.getJSON("/api/vendors?status=active").catch(() => []);
      if (list.isConnected) list.innerHTML = suppliers.map((vendor) =>
        `<option value="${this.esc(vendor.code || vendor.id)}">${this.esc(vendor.name)}</option>`).join("");
    };
    root.querySelectorAll("[data-route-option]").forEach((option) => {
      option.onclick = () => {
        const line = option.dataset.line;
        const direct = option.dataset.routeOption === "direct";
        const row = root.querySelector(`[data-route-row="${line}"]`);
        const form = row.querySelector("form");
        form.elements.route.value = option.dataset.routeOption;
        form.querySelector("[data-route-title]").textContent = `Change line ${line} to ${direct ? "a direct buy" : "RFQ"}`;
        form.querySelector("[data-direct-fields]").hidden = !direct;
        form.elements.supplier_code.disabled = form.elements.price.disabled = !direct;
        form.elements.supplier_code.required = form.elements.price.required = direct;
        form.querySelector("button[type=submit]").textContent = direct ? "Ask Manager" : "Change route";
        option.closest("details").open = false;
        row.hidden = false;
        if (direct) loadSuppliers();
        form.elements.reason.focus();
      };
    });
    root.querySelectorAll("[data-request-route]").forEach((form) => {
      const row = form.closest("tr");
      const button = form.querySelector("button[type=submit]");
      form.querySelector("[data-route-cancel]").onclick = () => { row.hidden = true; };
      form.onsubmit = async (event) => {
        event.preventDefault();
        if (button.disabled) return;
        const payload = Object.fromEntries(new FormData(form));
        const direct = payload.route === "direct";
        if (!await UI.confirmAction({ title: `Change how line ${form.dataset.requestRoute} of ${r.id} is bought?`,
          message: direct ? "The Manager must approve the direct buy." : "The buyer will review the new quotation request before sending it.",
          confirmLabel: button.textContent }) || !form.isConnected) return;
        const result = await RequisitionsView.send(button, `/api/requisitions/${encodeURIComponent(r.id)}/lines/${form.dataset.requestRoute}/route`,
          payload, form.querySelector("[role=status]"), "The buying route could not be changed.");
        if (!result.ok) return;
        const rfq = result.data.rfq_no;
        UI.toast(direct ? `Request ${r.id} · Waiting for the Manager to approve the direct buy`
          : `Request ${r.id} · ${rfq ? `${rfq} ready for the buyer to review` : "Buyer to review the quotation route"}`,
        "success", rfq ? `#/rfqs/${encodeURIComponent(rfq)}` : RequisitionsView.requestHref(r.id));
        await refresh();
      };
    });
  },

  // ---------------------------------------------------------------- History

  history(p, ref) {
    const V = RequisitionsView;
    const bases = { RFQ: "rfqs", PO: "purchase-orders", GRN: "receiving", GR: "receiving", MRP: "mrp", REQ: "requisitions" };
    const words = (value) => {
      const text = UI.displayText(value);
      let html = "", end = 0;
      for (const match of text.matchAll(UI.documentPattern())) {
        const base = bases[match[0].split("-")[0]];
        if (!base) continue;
        html += this.esc(text.slice(end, match.index)) + V.linkedNumber(base, match[0]);
        end = match.index + match[0].length;
      }
      return html + this.esc(text.slice(end));
    };
    const events = (p.history || []).map((event) => ({ at: event.at, now: event.now, automated: UI.isAutomatedActor(event.by),
      who: V.managerRole(event.by), html: words(event.title), detail: event.detail }));
    return `<section class="card rq-card">${DocTimeline.table(events, "Nothing recorded yet.", ref)}</section>`;
  },
};
