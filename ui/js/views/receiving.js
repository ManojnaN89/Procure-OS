/**
 * Goods receipt and quality release.
 *
 * The store starts from the order: every line is filled in with what is still to come, and the line says as you type
 * whether what you entered is inside the order or above it (above-order goods are held for a buyer). Posting asks for
 * a check of those figures first. Cards, pills, tables, the stage strip, the decision bar and the empty/loading/error
 * states come from the kit; every quantity and permission comes from the API. Batch fields are only the optional ones
 * the receipt endpoint accepts.
 */
const ReceivingView = {
  esc(value) {
    return escapeHtml(value);
  },

  INSPECTION: {
    not_required: "No inspection needed",
    pending: "Waiting for inspection",
    passed: "Inspection passed",
    failed: "Inspection: some rejected",
  },

  async render(container, params) {
    if (params && params.id) return this.renderDetail(container, params.id);
    return this.renderList(container);
  },

  async renderList(container) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Goods receipt</h1>
          <p>Start with an order: the lines are filled in with what is still to come. Posted receipts and their quality decisions are below.</p>
        </div>
      </div>
      <div id="waitingWrap">${UI.loadingState(4, "Loading the goods still to come…")}</div>
      <section class="card" style="margin-top:var(--space-4);">
        <div class="card-head"><div><h2 class="card-title">Receipts already booked</h2>
          <p class="card-sub">What arrived, who received it, and where the quality decision stands</p></div></div>
        <div class="table-wrap" id="receiptsWrap">${UI.loadingState(4, "Loading the receipts…")}</div>
      </section>`;
    let waiting;
    let receipts;
    try {
      [waiting, receipts] = await Promise.all([
        API.getJSON("/api/receiving/waiting"),
        API.getJSON("/api/receipts"),
      ]);
    } catch {
      const wrap = document.getElementById("waitingWrap");
      if (wrap) wrap.innerHTML = UI.errorState({ title: "Goods receipt could not load", text: "Reload the page to try again." });
      const booked = document.getElementById("receiptsWrap");
      if (booked) booked.innerHTML = "";
      return;
    }
    const wrap = document.getElementById("waitingWrap");
    if (!wrap) return;
    if (!waiting.length) {
      wrap.innerHTML = UI.emptyState({
        title: "Nothing is waiting to be received",
        text: "An order appears here after it has been sent to the supplier and still has goods to come.",
        icon: "ti-truck-delivery",
      });
    } else {
      const lines = waiting.reduce((total, order) => total + order.lines.length, 0);
      wrap.innerHTML = `<div class="filter-bar" role="status">
          ${UI.pill(`${plural(waiting.length, "order", "orders")} to receive`, "waiting", { dot: false })}
          <span class="cell-muted">${plural(lines, "line", "lines")} still to come · open an order to record what arrived</span>
        </div>${waiting.map((order) => this.orderCard(order)).join("")}`;
      wrap.querySelectorAll(".recv-open").forEach((button) => {
        button.addEventListener("click", () => this.openOrder(button.dataset.po));
      });
    }
    this.paintReceipts(receipts);
  },

  paintReceipts(rows) {
    const wrap = document.getElementById("receiptsWrap");
    if (!wrap) return;
    if (!rows.length) {
      wrap.innerHTML = UI.emptyState({ title: "No goods have been received yet", icon: "ti-package-import", compact: true });
      return;
    }
    wrap.innerHTML = `<table class="data-table">
      <thead><tr><th>Receipt</th><th>Order</th><th>Supplier</th><th>Received</th><th>Quality</th><th>Status</th></tr></thead>
      <tbody>${rows.map((row) => `<tr data-id="${this.esc(row.id)}">
        <td><a class="doc-no" href="#/receiving/${encodeURIComponent(row.id)}">${this.esc(row.id)}</a><div class="cell-muted">${this.esc(row.location)}</div></td>
        <td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(row.po_no)}">${this.esc(row.po_no)}</a></td>
        <td>${this.esc(row.supplier)}</td>
        <td>${formatDate(row.received_at)}<div class="cell-muted">${this.esc(row.received_by)}</div></td>
        <td>${this.esc(this.INSPECTION[row.inspection] || row.inspection || "Received")}</td>
        <td>${statusBadge(row.status)}${row.source && row.source !== "platform" ? `<div class="cell-muted">Source: ${this.esc(row.source)}</div>` : ""}</td>
      </tr>`).join("")}</tbody></table>`;
  },

  firstDue(order) {
    const due = order.lines.map((line) => line.due).filter(Boolean).sort()[0];
    const late = order.lines.filter((line) => line.late).length;
    return [
      due ? `First line due ${formatDate(due)}` : "",
      late ? `${plural(late, "line")} late` : "",
    ].filter(Boolean).join(" · ");
  },

  orderCard(order) {
    const dispatch = (order.dispatches || []).map((note) => `
      <div class="cell-muted">
        <i class="ti ti-truck" aria-hidden="true"></i> On the way: shipped ${formatDate(note.shipped_on)}${note.expected_on ? `, expected ${formatDate(note.expected_on)}` : ""}
        ${note.vehicle ? ` · vehicle ${this.esc(note.vehicle)}` : ""}${note.lr_no ? ` · LR/AWB ${this.esc(note.lr_no)}` : ""}
      </div>`).join("");
    const firstDue = this.firstDue(order);
    const late = order.lines.filter((line) => line.late).length;
    return `<section class="card panel recv-card" data-po="${this.esc(order.id)}">
      <div class="card-head">
        <div>
          <h2 class="card-title"><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(order.id)}">${this.esc(order.id)}</a>
            ${late ? UI.pill(`${plural(late, "line", "lines")} late`, "waiting", { dot: false }) : UI.pill(`${plural(order.lines.length, "line", "lines")} to come`, "info", { dot: false })}</h2>
          <p class="card-sub">${this.esc(order.supplier)} · deliver to ${this.esc(order.ship_to)}${firstDue ? ` · ${this.esc(firstDue)}` : ""}</p>
        </div>
        ${Auth.can("grn.create") ? `<div class="card-actions"><button type="button" class="btn btn-primary recv-open" data-po="${this.esc(order.id)}"><i class="ti ti-package-import" aria-hidden="true"></i>Receive goods</button></div>`
          : `<div class="card-actions"><span class="cell-muted">A store person receives this order.</span></div>`}
      </div>
      ${dispatch ? `<div class="card-body">${dispatch}</div>` : ""}
      <div class="recv-editor"></div>
    </section>`;
  },

  async openOrder(poNo) {
    const editor = document.querySelector(`.recv-card[data-po="${CSS.escape(poNo)}"] .recv-editor`);
    if (!editor) return;
    if (editor.childElementCount) { // the same card was opened again: put it away
      editor.innerHTML = "";
      return;
    }
    let order;
    try {
      order = (await API.getJSON("/api/receiving/waiting")).find((row) => row.id === poNo);
    } catch {
      editor.innerHTML = UI.errorState({ title: "This order could not load", text: "Reload the page to try again." });
      return;
    }
    if (!order) return;
    editor.innerHTML = `<section class="card" id="recv-${this.esc(poNo)}">
      <div class="card-head">
        <div><h2 class="card-title">Receive ${this.esc(poNo)}</h2>
          <p class="card-sub">Every line starts with what is still to come. Change it to what arrived; the API decides what is accepted, rejected or held.</p></div>
        <div class="card-actions"><button type="button" class="btn btn-sm" id="recvClose" data-recv-close>Close</button></div>
      </div>
      <div class="card-body">
        ${UI.callout("info", "The tolerance, as you type", "<p>Each line says where what you entered sits against the order. Goods above the order are held in quarantine for a buyer to accept by revision or return; they are not refused at the gate.</p>")}
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>Item</th><th class="num">Ordered</th><th class="num">Received so far</th><th>Arrived now</th><th class="num">Rejected</th><th>Reason for rejection</th></tr></thead>
          <tbody>${order.lines.map((line) => this.receiveLine(line)).join("")}</tbody>
        </table></div>
        <div class="form-grid" style="margin-top:var(--space-4);">
          <label>Delivery challan number<input class="recv-challan" autocomplete="off"></label>
          <label>Supplier invoice number<input class="recv-invoice" autocomplete="off"></label>
          <label>E-way bill number<input class="recv-eway" autocomplete="off"></label>
          <label>Vehicle number<input class="recv-vehicle" autocomplete="off"></label>
          <label>Remarks<input class="recv-remarks" autocomplete="off"></label>
        </div>
      </div>
      ${UI.decisionBar({
        note: "Now: you record what arrived. Posting keeps a check of the figures before anything is written.",
        actions: `<button type="button" class="btn btn-primary recv-send" data-po="${this.esc(poNo)}"><i class="ti ti-check" aria-hidden="true"></i>Post receipt</button>`,
        label: `Post the receipt for ${poNo}`,
      })}
      <div id="recvConfirm" hidden></div>
      <div class="card-body recv-note field-error" role="alert"></div>
    </section>`;
    editor.querySelector("[data-recv-close]").addEventListener("click", () => { editor.innerHTML = ""; });
    editor.querySelectorAll(".recv-serials").forEach((input) => {
      input.addEventListener("input", () => {
        const row = input.closest("tr");
        const serials = input.value.split(/[,\n]/).map((value) => value.trim()).filter(Boolean);
        row.querySelector(".recv-serialbox").innerHTML = serials.length
          ? `<span class="field-label">Serials rejected</span>${serials.map((serial) => `<label class="field-label"><input type="checkbox" value="${this.esc(serial)}"> ${this.esc(serial)}</label>`).join("")}`
          : "";
      });
    });
    editor.querySelectorAll("tr[data-line]").forEach((row) => {
      row.querySelectorAll("input").forEach((input) => input.addEventListener("input", () => this.liveLine(row)));
      this.liveLine(row);
    });
    editor.querySelector(".recv-send").addEventListener("click", () => this.review(poNo));
    editor.scrollIntoView({ behavior: "smooth", block: "start" });
  },

  receiveLine(line) {
    const remaining = Math.max(Number(line.ordered) - Number(line.received), 0);
    const batch = `<details class="why"><summary>Batch and expiry (when the item needs it)</summary><div class="why-pop">
      <div class="form-grid">
        <label class="field">Batch number<input class="recv-batch" autocomplete="off"></label>
        <label class="field">Manufactured on<input class="recv-mfg" type="date"></label>
        <label class="field">Expiry date<input class="recv-expiry" type="date"></label>
      </div>
      <div class="why-note">Fill these only when the item is batch-controlled. The API validates the dates.</div>
    </div></details>`;
    return `<tr data-line="${this.esc(line.line_no)}" data-name="${this.esc(line.name)}"
        data-uom="${this.esc(line.uom || "")}" data-ordered="${this.esc(line.ordered)}"
        data-received="${this.esc(line.received)}" data-over="${line.over_pct == null ? "" : this.esc(line.over_pct)}">
      <td>${this.esc(line.name)}<div class="cell-muted doc-no">${this.esc(line.item_code || "")}</div>
        ${line.due ? `<div class="cell-muted">Due ${formatDate(line.due)} (${line.due_source === "promised" ? "promised" : "needed"})${line.late ? " · late" : ""}</div>` : ""}
        ${line.serialised ? `<label class="field" style="margin-top:var(--space-2);">Serial numbers<input class="recv-serials" autocomplete="off" placeholder="One per unit, separated by commas"></label><div class="recv-serialbox"></div>` : batch}
      </td>
      <td class="num" data-label="Ordered">${this.esc(formatQty(line.ordered))} <span class="cell-muted">${this.esc(line.uom)}</span></td>
      <td class="num" data-label="Received so far">${this.esc(formatQty(line.received))}</td>
      <td data-label="Arrived now"><input class="recv-qty" type="number" inputmode="decimal" min="0" step="any" value="${this.esc(formatQty(remaining))}" aria-label="Arrived now: ${this.esc(line.name)}">
        <div class="help recv-live" aria-live="polite"></div></td>
      <td class="num" data-label="Rejected"><input class="recv-rej" type="number" inputmode="decimal" min="0" step="any" value="0" aria-label="Rejected: ${this.esc(line.name)}"></td>
      <td data-label="Reason for rejection"><input class="recv-why" aria-label="Reason for rejection: ${this.esc(line.name)}"></td>
    </tr>`;
  },

  /** The boundary on one line, updated while the store person types. Figures are the order's, not a guess. */
  liveLine(row) {
    const note = row.querySelector(".recv-live");
    if (!note) return;
    const ordered = Number(row.dataset.ordered) || 0;
    const received = Number(row.dataset.received) || 0;
    const uom = row.dataset.uom || "";
    const raw = row.querySelector(".recv-qty").value;
    const arrived = Number(raw) || 0;
    const rejected = Number(row.querySelector(".recv-rej").value) || 0;
    const over = Math.max(received + arrived - ordered, 0);
    const pct = row.dataset.over === "" ? null : Number(row.dataset.over);
    let text;
    if (!raw || arrived <= 0) {
      text = `${formatQty(Math.max(ordered - received, 0))} ${uom} still to come.`;
    } else if (over <= 0) {
      text = `${formatQty(arrived)} of ${formatQty(ordered)} ${uom} · inside the order.`;
    } else if (pct != null && Number.isFinite(pct) && received + arrived <= ordered * (1 + pct / 100) + 0.0001) {
      text = `${formatQty(over)} ${uom} above the order, inside the company's ${formatQty(pct)}% over-delivery.`;
    } else {
      text = `${formatQty(over)} ${uom} above the order: held for a buyer to accept or return.`;
    }
    if (rejected > 0) text += ` ${formatQty(rejected)} ${uom} marked rejected.`;
    note.textContent = text;
    note.style.color = over > 0 ? "var(--color-warning-text)" : "";
  },

  /** What the person is about to post, in plain words, before the write. */
  review(poNo) {
    const box = document.getElementById(`recv-${poNo}`);
    if (!box) return;
    const note = box.querySelector(".recv-note");
    const rows = [...box.querySelectorAll("tr[data-line]")].filter((row) => Number(row.querySelector(".recv-qty").value) > 0);
    if (!rows.length) {
      note.textContent = "Enter the quantity that arrived on at least one line.";
      return;
    }
    note.textContent = "";
    const lines = rows.map((row) => {
      const ordered = Number(row.dataset.ordered) || 0;
      const received = Number(row.dataset.received) || 0;
      const arrived = Number(row.querySelector(".recv-qty").value) || 0;
      const rejected = Number(row.querySelector(".recv-rej").value) || 0;
      const over = Math.max(received + arrived - ordered, 0);
      return `<div>${this.esc(row.dataset.name)}: <strong>${formatQty(arrived)} ${this.esc(row.dataset.uom)}</strong> arriving${
        rejected > 0 ? `, ${formatQty(rejected)} rejected` : ""}${
        over > 0 ? ` · <span style="color:var(--color-warning-text);">${formatQty(over)} above the order, held for the buyer</span>` : ""}</div>`;
    }).join("");
    const confirm = document.getElementById("recvConfirm");
    confirm.hidden = false;
    confirm.innerHTML = UI.callout("warning", `Check the receipt for ${poNo}`, `<p>${plural(rows.length, "line", "lines")} will be recorded. Nothing is posted until you confirm.</p>${lines}`)
      + UI.decisionBar({
        note: `Challan ${this.esc(box.querySelector(".recv-challan").value || "not given")} · ${this.esc(box.querySelector(".recv-vehicle").value || "no vehicle")}. Posting records these figures and holds any above-order goods.`,
        actions: `<button type="button" class="btn" id="recvReviewBack">Back to the lines</button>
          <button type="button" class="btn btn-primary recv-post" id="recvPost"><i class="ti ti-check" aria-hidden="true"></i>Post receipt</button>`,
        label: `Confirm the receipt for ${poNo}`,
      });
    document.getElementById("recvReviewBack").addEventListener("click", () => { confirm.hidden = true; confirm.innerHTML = ""; });
    document.getElementById("recvPost").addEventListener("click", () => this.send(poNo));
    confirm.scrollIntoView({ behavior: "smooth", block: "nearest" });
  },

  async send(poNo) {
    const box = document.getElementById(`recv-${poNo}`);
    if (!box) return;
    const note = box.querySelector(".recv-note");
    const lines = [...box.querySelectorAll("tr[data-line]")].map((row) => ({
      line_no: Number(row.dataset.line),
      qty_received: row.querySelector(".recv-qty").value,
      qty_rejected: row.querySelector(".recv-rej").value,
      reject_reason: row.querySelector(".recv-why").value,
      serials: row.querySelector(".recv-serials") ? row.querySelector(".recv-serials").value.split(/[,\n]/).map((value) => value.trim()).filter(Boolean) : undefined,
      rejected_serials: row.querySelector(".recv-serialbox") ? [...row.querySelectorAll(".recv-serialbox input:checked")].map((input) => input.value) : undefined,
      batch_no: row.querySelector(".recv-batch")?.value || undefined,
      mfg_date: row.querySelector(".recv-mfg")?.value || undefined,
      expiry_date: row.querySelector(".recv-expiry")?.value || undefined,
    })).filter((line) => line.qty_received !== "" && Number(line.qty_received) > 0);
    if (!lines.length) {
      note.textContent = "Enter the quantity that arrived on at least one line.";
      return;
    }
    const button = box.querySelector("#recvPost");
    if (!button) return;
    button.disabled = true;
    const opener = box.querySelector(".recv-send");
    if (opener) opener.disabled = true;
    const result = await API.postJSON(`/api/purchase-orders/${encodeURIComponent(poNo)}/receive`, {
      lines,
      challan: box.querySelector(".recv-challan").value,
      invoice_ref: box.querySelector(".recv-invoice").value,
      eway_bill: box.querySelector(".recv-eway").value,
      vehicle: box.querySelector(".recv-vehicle").value,
      remarks: box.querySelector(".recv-remarks").value,
    });
    button.disabled = false;
    if (opener) opener.disabled = false;
    if (!result.ok) {
      note.textContent = result.data.detail || "The receipt was not posted.";
      return;
    }
    window.location.hash = `#/receiving/${encodeURIComponent(result.data.receipt)}`;
  },

  async renderDetail(container, id) {
    container.innerHTML = `<div class="page-header">${UI.backLink("#/receiving", "Goods receipt")}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>
      <div class="card"><div class="card-body">${UI.loadingState(5, "Loading the receipt…")}</div></div>`;
    let receipt;
    let order;
    try {
      receipt = await API.getJSON(`/api/receipts/${encodeURIComponent(id)}`);
      order = await API.getJSON(`/api/purchase-orders/${encodeURIComponent(receipt.po_no)}`);
      receipt.supplier = order.supplier;
    } catch {
      container.innerHTML = `<div class="page-header">${UI.backLink("#/receiving", "Goods receipt")}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>
        ${UI.errorState({ title: "This receipt could not load", text: "It may not exist, or you may not have access to it." })}`;
      return;
    }
    if (!document.body.contains(container)) return;
    container.innerHTML = this.document(receipt);
    this.wireDetail(receipt);
    if (Auth.can("stock.view")) this.mountHolds(container, receipt);
  },

  stageStrip(receipt) {
    const reversed = receipt.status === "reversed";
    const inspected = receipt.inspection !== "pending";
    const accepted = inspected && !reversed;
    const stages = [
      { name: "Received", meta: formatDate(receipt.received_at), state: "done" },
      { name: "Inspection", meta: reversed ? "reversed" : this.INSPECTION[receipt.inspection] || "not required", state: reversed ? "blocked" : inspected ? "done" : "waiting", current: !reversed && !inspected },
      { name: "Quality holds", meta: reversed ? "reversed" : inspected ? "decisions remain on the held lots" : "waiting for inspection", state: reversed ? "blocked" : inspected ? "current" : "todo", current: inspected && !reversed },
      { name: "Receipt complete", meta: reversed ? `reversed ${formatDate(receipt.reversed_on)}` : accepted ? "accepted figures recorded" : "not complete", state: reversed ? "blocked" : accepted ? "done" : "todo" },
    ];
    return UI.stageStrip({ stages, note: this.nowNote(receipt), label: `Where receipt ${receipt.id} is` });
  },

  nowNote(receipt) {
    if (receipt.status === "reversed") return `Reversed on ${formatDate(receipt.reversed_on)}: ${this.esc(receipt.reversal_reason || "")}`;
    if (receipt.inspection === "pending") return receipt.can_inspect
      ? "A quality person other than the receiver records the accepted and rejected quantities."
      : "Waiting for a quality person who did not receive or make this order.";
    return "The accepted and rejected figures below are the figures recorded by the API.";
  },

  document(receipt) {
    const facts = [
      ["Purchase order", `<a class="doc-no" href="#/purchase-orders/${encodeURIComponent(receipt.po_no)}">${this.esc(receipt.po_no)}</a>`],
      ["Supplier", this.esc(receipt.supplier || "See the purchase order")],
      [Labels.term("location"), this.esc(receipt.location)],
      ["Received by", this.esc(receipt.received_by)],
      ["Delivery challan", this.esc(receipt.challan || "none")],
      ["Supplier invoice", this.esc(receipt.invoice_ref || "none")],
      ["E-way bill", this.esc(receipt.eway_bill || "none")],
      ["Vehicle", this.esc(receipt.vehicle || "none")],
      ["Source", receipt.source === "platform" ? "ProcureOS" : this.esc(receipt.source)],
      ["External reference", this.esc(receipt.external_ref || "none")],
    ];
    return `<div class="page-header page-header-row">
      <div>
        ${UI.backLink("#/receiving", "Goods receipt")}
        <h1><span class="doc-no">${this.esc(receipt.id)}</span> <span class="cell-muted">· ${this.esc(receipt.po_no)}</span></h1>
        <p>${statusBadge(receipt.status)} ${UI.pill(this.INSPECTION[receipt.inspection] || receipt.inspection, receipt.inspection === "pending" ? "waiting" : "done")} · ${formatDate(receipt.received_at)}</p>
      </div>
    </div>
    ${this.stageStrip(receipt)}
    <div class="doc-layout">
      <div class="doc-main">
        ${this.decisionBar(receipt)}
        ${receipt.remarks ? UI.callout("info", "Receipt remarks", `<p>${this.esc(receipt.remarks)}</p>`) : ""}
        <section class="card">
          <div class="card-head"><div><h2 class="card-title">Received lines</h2><p class="card-sub">Accepted, rejected and above-order quantities as recorded by the API</p></div></div>
          <div class="table-wrap"><table class="data-table">
            <thead><tr><th>Item</th><th>Received</th><th>Accepted</th><th>Rejected</th><th>Above the order</th><th>Batch / serials</th></tr></thead>
            <tbody>${receipt.lines.map((line) => this.detailLine(receipt, line)).join("")}</tbody>
          </table></div>
        </section>
        <div id="receiptHolds"></div>
        ${receipt.returns.length ? `<section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Supplier returns</h2></div></div>
          <div class="card-body">${receipt.returns.map((row) => `<a class="doc-no" href="#/returns/${encodeURIComponent(row.no)}">${this.esc(row.no)}</a> ${statusBadge(row.status)}${row.dispatched_on ? ` · ${formatDate(row.dispatched_on)}` : ""}`).join("<br>")}</div></section>` : ""}
      </div>
      <div class="doc-side"><section class="card"><div class="card-head"><div><h2 class="card-title">Receipt facts</h2></div></div><div class="card-body">${UI.facts(facts)}</div></section></div>
    </div>`;
  },

  detailLine(receipt, line) {
    const editing = receipt.inspection === "pending" && receipt.can_inspect;
    const serials = line.serials.map((row) => `${this.esc(row.serial)} (${this.esc(row.status)})`).join(", ");
    const batch = line.batch_no
      ? `${this.esc(line.batch_no)}${line.mfg_date ? ` · made ${formatDate(line.mfg_date)}` : ""}${line.expiry_date ? ` · expires ${formatDate(line.expiry_date)}` : ""}${line.lot_id ? ` · lot ${this.esc(line.lot_id)}` : ""}`
      : "Not batch-controlled";
    return `<tr data-line="${this.esc(line.line_no)}">
      <td>${this.esc(line.name)}<div class="cell-muted doc-no">${this.esc(line.item_code || "")}</div></td>
      <td data-label="Received">${this.esc(formatQty(line.received))} <span class="cell-muted">${this.esc(line.uom)}</span></td>
      <td data-label="Accepted">${editing ? `<input class="insp-acc" type="number" min="0" step="any" value="${this.esc(line.received)}" aria-label="Accepted: ${this.esc(line.name)}">` : this.esc(formatQty(line.accepted ?? "waiting"))}</td>
      <td data-label="Rejected">${editing ? `<input class="insp-rej" type="number" min="0" step="any" value="0" aria-label="Rejected: ${this.esc(line.name)}"><input class="insp-why" placeholder="Reason" aria-label="Rejection reason: ${this.esc(line.name)}">${line.serials.some((row) => row.status === "received") ? `<div class="insp-serialbox">${line.serials.filter((row) => row.status === "received").map((row) => `<label class="field-label"><input type="checkbox" value="${this.esc(row.serial)}"> ${this.esc(row.serial)}</label>`).join("")}</div>` : ""}` : `${this.esc(formatQty(line.rejected ?? ""))}${line.reason ? `<div class="cell-muted">${this.esc(line.reason)}</div>` : ""}`}</td>
      <td data-label="Above the order">${this.esc(formatQty(line.excess || "0"))}${line.excess_status ? `<div class="cell-muted">${this.esc(line.excess_status)}</div>` : ""}</td>
      <td data-label="Batch / serials">${batch}${serials ? `<div class="cell-muted">${serials}</div>` : ""}</td>
    </tr>`;
  },

  decisionBar(receipt) {
    const fields = [];
    const actions = [];
    if (receipt.can_inspect) {
      actions.push(`<button type="button" class="btn btn-primary" id="inspectBtn"><i class="ti ti-clipboard-check" aria-hidden="true"></i>Record inspection</button>`);
      fields.push(`<div class="field"><span class="help">Accepted and rejected quantities are decided in the lines below. The receiver, buyer, approver and requester cannot inspect this receipt.</span></div>`);
    }
    if (receipt.can_reverse) {
      fields.push(`<label class="field">Reason for reversal<input id="revReason" autocomplete="off"></label>`);
      actions.push(`<button type="button" class="btn btn-danger" id="reverseBtn">${receipt.reverse_by === "proposal" ? "Propose reversal" : "Reverse receipt"}</button>`);
    }
    if (!actions.length) {
      return UI.decisionBar({
        note: receipt.status === "reversed" ? "This receipt was reversed; no further action is needed."
          : `Now: no action is open to you on this receipt. ${this.INSPECTION[receipt.inspection] || receipt.inspection || "Received"}.`,
        label: "Receipt decision",
      });
    }
    const note = receipt.can_reverse
      ? `Now: you can reverse this receipt. The whole receipt is reversed. ${receipt.reverse_by === "proposal" ? `The correction window ended on ${formatDate(receipt.window_end)}; the purchase manager approves it.` : `The correction window runs until ${formatDate(receipt.window_end)}.`}`
      : "Now: a quality person records the accepted and rejected quantities in the lines below. That decision releases usable stock and creates blocked stock only for the quantities entered.";
    return UI.decisionBar({ note, fields: fields.join(""), actions: actions.join(""), label: "Receipt decision" })
      + `<div id="receiptNote" class="field-error" role="alert"></div>`;
  },

  wireDetail(receipt) {
    const inspect = document.getElementById("inspectBtn");
    if (inspect) {
      inspect.addEventListener("click", async () => {
        const lines = [...document.querySelectorAll("#appContent tr[data-line]")].map((row) => ({
          line_no: Number(row.dataset.line),
          qty_accepted: row.querySelector(".insp-acc").value,
          qty_rejected: row.querySelector(".insp-rej").value || "0",
          reason: row.querySelector(".insp-why").value,
          rejected_serials: [...row.querySelectorAll(".insp-serialbox input:checked")].map((input) => input.value),
        }));
        inspect.disabled = true;
        const result = await API.postJSON(`/api/receipts/${encodeURIComponent(receipt.id)}/inspect`, { lines });
        inspect.disabled = false;
        if (!result.ok) {
          document.getElementById("receiptNote").textContent = result.data.detail || "The inspection was not recorded.";
          return;
        }
        this.renderDetail(document.getElementById("appContent"), receipt.id);
      });
    }
    const reverse = document.getElementById("reverseBtn");
    if (reverse) {
      reverse.addEventListener("click", async () => {
        const reason = document.getElementById("revReason").value.trim();
        if (!reason) {
          document.getElementById("receiptNote").textContent = "Say why the receipt is reversed.";
          return;
        }
        reverse.disabled = true;
        const result = await API.postJSON(`/api/receipts/${encodeURIComponent(receipt.id)}/reverse`, { reason });
        reverse.disabled = false;
        if (!result.ok) {
          document.getElementById("receiptNote").textContent = result.data.detail || "The receipt was not reversed.";
          return;
        }
        if (result.data.proposal_id) {
          UI.toast(`Reversal proposed for approval (proposal ${result.data.proposal_id}).`, "success");
          return;
        }
        this.renderDetail(document.getElementById("appContent"), receipt.id);
      });
    }
  },

  async mountHolds(container, receipt) {
    const box = document.getElementById("receiptHolds");
    if (!box) return;
    try {
      const payload = await API.getJSON("/api/inventory/holds");
      const holds = payload.holds.filter((hold) => hold.gr_no === receipt.id);
      if (!holds.length) return;
      box.innerHTML = `<section class="card" style="margin-top:var(--space-3);"><div class="card-head"><div><h2 class="card-title">Quality holds</h2><p class="card-sub">Open stock held against this receipt</p></div></div>
        <div class="table-wrap"><table class="data-table"><thead><tr><th>Item</th><th>Quality</th><th>Held</th><th>Left</th><th>Reason</th></tr></thead>
        <tbody>${holds.map((hold) => `<tr><td>${this.esc(hold.item_name)}<div class="cell-muted doc-no">${this.esc(hold.item_code)}</div></td><td>${this.esc(hold.quality)}</td><td>${this.esc(formatQty(hold.qty))}</td><td>${this.esc(formatQty(hold.left_qty))}</td><td>${this.esc(hold.reason)}</td></tr>`).join("")}</tbody></table></div></section>`;
    } catch {
      box.innerHTML = "";
    }
  },
};
