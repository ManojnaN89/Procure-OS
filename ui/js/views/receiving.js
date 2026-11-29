/**
 * Goods receipt and quality release.
 *
 * The store starts from the order: every line is filled in with what is still to come, and the line says as you type
 * whether what you entered is inside the order or above it (above-order goods are held for a buyer). Posting asks for
 * a check of those figures first. Cards, pills, tables, the stage strip, the decision bar and the empty/loading/error
 * states come from the kit; every quantity and permission comes from the API. A line the API flags as batch-controlled
 * needs its batch number and expiry before the receipt can be checked; the server still decides the receipt. One order
 * is open for receiving at a time, so the page has one decision bar.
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

  EXCESS: { waiting: "waiting for the buyer", accepted: "accepted by revision", returned: "sent back" },

  QUALITY: { quarantine: "Quarantine", blocked: "Blocked", usable: "Usable" },

  /** A held lot's quality as a pill with its word, never the stored value. */
  qualityPill(quality) {
    return UI.pill(this.QUALITY[quality] || String(quality || "").replace(/_/g, " "), quality === "blocked" ? "blocked" : "waiting", { dot: false });
  },

  /**
   * A place is shown as its code on every screen and for every role. The receipt reads give the code, not the name,
   * and the full name would need the masters, which a quality person may not read; one wording keeps the page the
   * same for the store, the buyer and quality without another request.
   */
  place(code) {
    return this.esc(code || "");
  },

  /** The flag may arrive on the line or on its item; anything else is treated as a plain line. */
  isBatchControlled(line) {
    return line?.batch_controlled === true || line?.item?.batch_controlled === true;
  },

  /**
   * A certificate fact is shown only when the payload supplies one. Without a supplied fact the help line stays
   * neutral: no status is guessed from the item flag.
   */
  certificateNote(line) {
    const item = line?.item || {};
    const state = [line?.certificate, line?.certificate_state, line?.certificate_status, item.certificate, item.certificate_state, item.certificate_status]
      .find((value) => typeof value === "string" && value.trim() && value.trim().toLowerCase() !== "none");
    if (state) return `<div class="why-note">Certificate: ${this.esc(state)}</div>`;
    const supplied = [line?.certificate_required, item.certificate_required].find((value) => typeof value === "boolean");
    if (supplied === true) return `<div class="why-note">A batch certificate is required for this item.</div>`;
    if (supplied === false) return `<div class="why-note">No batch certificate is required for this item.</div>`;
    return `<div class="why-note">A batch certificate is verified after receipt.</div>`;
  },

  async render(container, params) {
    if (params && params.id && /^PO-/i.test(params.id)) return this.renderForOrder(container, params.id);
    if (params && params.id) return this.renderDetail(container, params.id);
    return this.renderList(container);
  },

  /** `#/receiving/<order>`: the order's receipt form already open, as the order page's Receive goods asks. */
  async renderForOrder(container, poNo) {
    await this.renderList(container);
    const card = document.querySelector(`.recv-card[data-po="${CSS.escape(poNo)}"]`);
    const wrap = document.getElementById("waitingWrap");
    if (card) {
      await this.openOrder(poNo);
      card.scrollIntoView({ block: "start" });
    } else if (wrap && wrap.querySelector(".filter-bar, .state")) {
      wrap.insertAdjacentHTML("afterbegin", UI.callout("info", `Nothing is left to receive on ${poNo}`, "<p>It has not been sent to the supplier yet, or it was received in full or closed. The orders that still have goods to come are below.</p>"));
    }
  },

  async renderList(container) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Goods receipt</h1>
          <p>Open an order and record what arrived: its lines start with what is still to come. Receipts already booked are below.</p>
        </div>
      </div>
      <div id="waitingWrap">${UI.loadingState(4, "Loading the goods still to come…")}</div>
      <section class="card u-mt-4">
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
    } catch (error) {
      const wrap = document.getElementById("waitingWrap");
      if (wrap) {
        wrap.innerHTML = error && error.status === 403
          ? UI.noAccess({ what: "goods receipt", error })
          : UI.errorState({ title: "Goods receipt could not load", text: (error && error.detail) || "Reload the page to try again." });
      }
      const booked = document.getElementById("receiptsWrap");
      if (booked) booked.closest(".card").remove();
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
          <span class="cell-muted">${plural(lines, "line", "lines")} still to come · ${Auth.can("grn.create") ? "open one order at a time to record what arrived" : "only a store person receives goods"}</span>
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
      wrap.innerHTML = UI.emptyState({ title: "No goods have been received yet", text: "A receipt appears here once the store posts what arrived on an order.", icon: "ti-package-import", compact: true });
      return;
    }
    wrap.innerHTML = `<table class="data-table">
      <thead><tr><th>Receipt</th><th>Order</th><th>Supplier</th><th>Received</th><th>Quality</th><th>Status</th></tr></thead>
      <tbody>${rows.map((row) => `<tr data-id="${this.esc(row.id)}">
        <td><a class="doc-no" href="#/receiving/${encodeURIComponent(row.id)}">${this.esc(row.id)}</a><div class="cell-muted">${this.place(row.location)}</div></td>
        <td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(row.po_no)}">${this.esc(row.po_no)}</a></td>
        <td>${this.esc(row.supplier)}</td>
        <td>${formatDate(row.received_at)}<div class="cell-muted">${this.esc(row.received_by_name || row.received_by)}</div></td>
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
          <p class="card-sub">${this.esc(order.supplier)} · deliver to ${this.place(order.ship_to)}${firstDue ? ` · ${this.esc(firstDue)}` : ""}</p>
        </div>
        ${Auth.can("grn.create") ? `<div class="card-actions"><button type="button" class="btn recv-open" data-po="${this.esc(order.id)}" aria-expanded="false"><i class="ti ti-package-import" aria-hidden="true"></i>Receive goods</button></div>` : ""}
      </div>
      ${dispatch ? `<div class="card-body">${dispatch}</div>` : ""}
      <div class="recv-editor"></div>
    </section>`;
  },

  async openOrder(poNo) {
    const editor = document.querySelector(`.recv-card[data-po="${CSS.escape(poNo)}"] .recv-editor`);
    if (!editor) return;
    if (editor.childElementCount) { // the same card was opened again: put it away
      this.closeEditor(editor);
      return;
    }
    // one order at a time, so the page keeps one decision bar
    document.querySelectorAll("#waitingWrap .recv-editor").forEach((other) => { if (other !== editor && other.childElementCount) this.closeEditor(other); });
    let order;
    try {
      order = (await API.getJSON("/api/receiving/waiting")).find((row) => row.id === poNo);
    } catch (error) {
      editor.innerHTML = UI.errorState({ title: "This order could not load", text: (error && error.detail) || "Reload the page to try again." });
      return;
    }
    if (!order) {
      editor.innerHTML = UI.callout("info", "Nothing is left to receive on this order", "<p>It was received in full or closed since this page loaded. Reload the page to see what is still to come.</p>");
      return;
    }
    const opener = editor.closest(".recv-card").querySelector(".recv-open");
    if (opener) opener.setAttribute("aria-expanded", "true");
    editor.innerHTML = `<section class="card" id="recv-${this.esc(poNo)}">
      <div class="card-head">
        <div><h2 class="card-title">Receive ${this.esc(poNo)}</h2>
          <p class="card-sub">Every line starts with what is still to come. Change it to what arrived; the receipt rules decide what is accepted, rejected or held.</p></div>
        <div class="card-actions"><button type="button" class="btn btn-sm" id="recvClose" data-recv-close>Close</button></div>
      </div>
      <div class="card-body">
        ${UI.callout("info", "Above the order", "<p>Each line shows what was ordered and what has arrived so far. Goods above the order are held in quarantine for a buyer to accept by revision or return; they are not refused at the gate.</p>")}
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>Item</th><th class="num">Ordered</th><th class="num">Received so far</th><th>Arrived now</th><th class="num">Rejected</th><th>Reason for rejection</th></tr></thead>
          <tbody>${order.lines.map((line) => this.receiveLine(line)).join("")}</tbody>
        </table></div>
        <div class="form-grid u-mt-4">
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
    editor.querySelector("[data-recv-close]").addEventListener("click", () => this.closeEditor(editor));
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

  closeEditor(editor) {
    editor.innerHTML = "";
    const opener = editor.closest(".recv-card")?.querySelector(".recv-open");
    if (opener) opener.setAttribute("aria-expanded", "false");
  },

  receiveLine(line) {
    // The box starts from the server's "to receive" figure. The read does not send one yet (reported as an API gap), so
    // nothing is worked out here: a line with nothing received yet starts from what was ordered, any other line is empty.
    const untouched = Number(line.received) === 0;
    const remaining = line.to_receive ?? (untouched ? line.ordered : "");
    const batchControlled = this.isBatchControlled(line);
    const batch = `<details class="u-mt-2"${batchControlled ? " open" : ""}><summary>${batchControlled ? "Batch and expiry (needed for this item)" : "Batch and expiry (when the item needs it)"}</summary>
      <div class="form-grid u-mt-2">
        <label class="field">Batch number<input class="recv-batch" autocomplete="off"${batchControlled ? " required" : ""}></label>
        <label class="field">Manufactured on<input class="recv-mfg" type="date"></label>
        <label class="field">Expiry date<input class="recv-expiry" type="date"${batchControlled ? " required" : ""}></label>
      </div>
      <p class="cell-muted u-mt-2">${batchControlled ? "Give the batch number and expiry date: this item is kept by batch. The dates are checked when you post." : "Fill these only when the item is batch-controlled. The dates are checked when you post."}</p>
      ${batchControlled ? this.certificateNote(line) : ""}
    </details>`;
    return `<tr data-line="${this.esc(line.line_no)}" data-name="${this.esc(line.name)}"${batchControlled ? ' data-batch-controlled="true"' : ""}
        data-uom="${this.esc(line.uom || "")}" data-ordered="${this.esc(line.ordered)}"
        data-received="${this.esc(line.received)}">
      <td>${this.esc(line.name)}<div class="cell-muted doc-no">${this.esc(line.item_code || "")}</div>
        ${line.due ? `<div class="cell-muted">Due ${formatDate(line.due)} (${line.due_source === "promised" ? "promised" : "needed"})${line.late ? " · late" : ""}</div>` : ""}
        ${line.serialised ? `<label class="field u-mt-2">Serial numbers<input class="recv-serials" autocomplete="off" placeholder="One per unit, separated by commas"></label><div class="recv-serialbox"></div>` : ""}${batchControlled || !line.serialised ? batch : ""}
      </td>
      <td class="num" data-label="Ordered">${this.esc(formatQty(line.ordered))} <span class="cell-muted">${this.esc(line.uom)}</span></td>
      <td class="num" data-label="Received so far">${this.esc(formatQty(line.received))}</td>
      <td data-label="Arrived now"><input class="recv-qty u-w-input-md" type="number" inputmode="decimal" min="0" step="any" value="${remaining === "" ? "" : this.esc(formatQty(remaining))}" placeholder="0" aria-label="Arrived now: ${this.esc(line.name)}">
        <div class="help recv-live" aria-live="polite"></div></td>
      <td class="num" data-label="Rejected"><input class="recv-rej u-w-input-sm" type="number" inputmode="decimal" min="0" step="any" value="0" aria-label="Rejected: ${this.esc(line.name)}"></td>
      <td data-label="Reason for rejection"><input class="recv-why" aria-label="Reason for rejection: ${this.esc(line.name)}"></td>
    </tr>`;
  },

  /**
   * Where a line stands, updated while the store person types: the order's own figures and the entered ones only. Whether
   * the quantity is above the order is the server's decision when the receipt is posted, so no sum is made here.
   */
  liveLine(row) {
    const note = row.querySelector(".recv-live");
    if (!note) return;
    const uom = row.dataset.uom || "";
    const arrived = Number(row.querySelector(".recv-qty").value) || 0;
    const rejected = row.querySelector(".recv-rej").value;
    let text;
    if (arrived <= 0) text = "Nothing entered for this line; it is left out of the receipt.";
    else text = `Ordered ${formatQty(row.dataset.ordered)} ${uom}, received so far ${formatQty(row.dataset.received)}. Anything above the order is held for the buyer.`;
    if (Number(rejected) > 0) text += ` ${formatQty(rejected)} ${uom} marked rejected.`;
    note.textContent = text;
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
    // A rejected quantity needs its reason, as the inspection does.
    const unexplained = rows.find((row) => Number(row.querySelector(".recv-rej").value) > 0 && !row.querySelector(".recv-why").value.trim());
    if (unexplained) {
      note.textContent = `Line ${unexplained.dataset.line} has a rejected quantity: say why it was rejected.`;
      unexplained.querySelector(".recv-why").focus();
      return;
    }
    // The server still decides the receipt; this only stops an obvious miss before the check is shown.
    const missing = rows.find((row) => row.dataset.batchControlled === "true"
      && (!row.querySelector(".recv-batch")?.value.trim() || !row.querySelector(".recv-expiry")?.value));
    if (missing) {
      const fields = [
        !missing.querySelector(".recv-batch")?.value.trim() ? "a batch number" : null,
        !missing.querySelector(".recv-expiry")?.value ? "an expiry date" : null,
      ].filter(Boolean);
      note.textContent = `Line ${missing.dataset.line} needs ${fields.join(" and ")}.`;
      missing.querySelector(fields[0] === "a batch number" ? ".recv-batch" : ".recv-expiry")?.focus();
      return;
    }
    const lines = rows.map((row) => {
      const arrived = row.querySelector(".recv-qty").value;
      const rejected = row.querySelector(".recv-rej").value;
      return `<div>${this.esc(row.dataset.name)}: <strong>${this.esc(formatQty(arrived))} ${this.esc(row.dataset.uom)}</strong> arriving${
        Number(rejected) > 0 ? `, ${this.esc(formatQty(rejected))} rejected` : ""}</div>`;
    }).join("");
    const confirm = document.getElementById("recvConfirm");
    const first = box.querySelector(".recv-send").closest(".decision-bar");
    first.hidden = true; // the check below takes its place, so the page shows one decision bar
    confirm.hidden = false;
    confirm.innerHTML = UI.callout("warning", `Check the receipt for ${poNo}`, `<p>${plural(rows.length, "line", "lines")} will be recorded. Nothing is posted until you confirm.</p>${lines}`)
      + UI.decisionBar({
        note: `Challan ${this.esc(box.querySelector(".recv-challan").value || "not given")} · ${this.esc(box.querySelector(".recv-vehicle").value || "no vehicle")}. Posting records these figures and holds any above-order goods.`,
        actions: `<button type="button" class="btn" id="recvReviewBack">Back to the lines</button>
          <button type="button" class="btn btn-primary recv-post" id="recvPost"><i class="ti ti-check" aria-hidden="true"></i>Post receipt</button>`,
        label: `Confirm the receipt for ${poNo}`,
      });
    document.getElementById("recvReviewBack").addEventListener("click", () => { confirm.hidden = true; confirm.innerHTML = ""; first.hidden = false; });
    document.getElementById("recvPost").addEventListener("click", () => this.send(poNo));
    confirm.scrollIntoView({ behavior: "smooth", block: "nearest" });
  },

  async send(poNo) {
    const box = document.getElementById(`recv-${poNo}`);
    if (!box) return;
    const note = box.querySelector(".recv-note");
    const lines = [...box.querySelectorAll("tr[data-line]")].map((row) => {
      const line = {
        line_no: Number(row.dataset.line),
        qty_received: row.querySelector(".recv-qty").value,
        qty_rejected: row.querySelector(".recv-rej").value,
        reject_reason: row.querySelector(".recv-why").value,
        serials: row.querySelector(".recv-serials") ? row.querySelector(".recv-serials").value.split(/[,\n]/).map((value) => value.trim()).filter(Boolean) : undefined,
        rejected_serials: row.querySelector(".recv-serialbox") ? [...row.querySelectorAll(".recv-serialbox input:checked")].map((input) => input.value) : undefined,
      };
      // Only fields with a value go to the API: a plain line carries no batch fields at all.
      const batchNo = row.querySelector(".recv-batch")?.value.trim();
      const mfg = row.querySelector(".recv-mfg")?.value;
      const expiry = row.querySelector(".recv-expiry")?.value;
      if (batchNo) line.batch_no = batchNo;
      if (mfg) line.mfg_date = mfg;
      if (expiry) line.expiry_date = expiry;
      return line;
    }).filter((line) => line.qty_received !== "" && Number(line.qty_received) > 0);
    if (!lines.length) {
      note.textContent = "Enter the quantity that arrived on at least one line.";
      return;
    }
    const button = box.querySelector("#recvPost");
    if (!button) return;
    button.disabled = true;
    const opener = box.querySelector(".recv-send");
    if (opener) opener.disabled = true;
    note.textContent = "";
    let result;
    try {
      result = await API.postJSON(`/api/purchase-orders/${encodeURIComponent(poNo)}/receive`, {
        lines,
        challan: box.querySelector(".recv-challan").value,
        invoice_ref: box.querySelector(".recv-invoice").value,
        eway_bill: box.querySelector(".recv-eway").value,
        vehicle: box.querySelector(".recv-vehicle").value,
        remarks: box.querySelector(".recv-remarks").value,
      });
    } catch {
      result = { ok: false, data: { detail: "The server could not be reached; the receipt was not posted. Try again." } };
    } finally {
      button.disabled = false;
      if (opener) opener.disabled = false;
    }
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
    try {
      receipt = await API.getJSON(`/api/receipts/${encodeURIComponent(id)}`);
    } catch (error) {
      container.innerHTML = `<div class="page-header">${UI.backLink("#/receiving", "Goods receipt")}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>
        ${error && error.status === 403
          ? UI.noAccess({ what: "this receipt", error })
          : UI.errorState({ title: "This receipt could not load", text: (error && error.detail) || "It may not exist. Reload the page to try again." })}`;
      return;
    }
    if (!document.body.contains(container)) return;
    container.innerHTML = this.document(receipt);
    this.wireDetail(receipt);
    if (Auth.can("stock.view")) this.mountHolds(container, receipt);
  },

  /** Lines whose goods above the order still wait for the buyer, read from each line's own excess status. */
  heldLines(receipt) {
    return receipt.lines.filter((line) => Number(line.excess) > 0 && line.excess_status === "waiting").length;
  },

  stageStrip(receipt) {
    const reversed = receipt.status === "reversed";
    const inspected = receipt.inspection !== "pending";
    const held = this.heldLines(receipt);
    const complete = inspected && !reversed && !held;
    const stages = [
      { name: "Received", meta: formatDate(receipt.received_at), state: "done" },
      { name: "Inspection", meta: reversed ? "reversed" : String(this.INSPECTION[receipt.inspection] || "not required").toLowerCase(), state: reversed ? "blocked" : inspected ? "done" : "current" },
      { name: "Above the order", meta: reversed ? "reversed" : held ? `${plural(held, "line")} waiting for the buyer` : "nothing waiting", state: reversed ? "blocked" : held ? (inspected ? "current" : "waiting") : inspected ? "done" : "todo" },
      { name: "Receipt complete", meta: reversed ? `reversed ${formatDate(receipt.reversed_on)}` : complete ? "accepted figures recorded" : "not complete", state: reversed ? "blocked" : complete ? "done" : "todo" },
    ];
    return UI.stageStrip({ stages, note: this.nowNote(receipt), label: `Where receipt ${receipt.id} is` });
  },

  nowNote(receipt) {
    if (receipt.status === "reversed") return `Reversed on ${formatDate(receipt.reversed_on)}: ${this.esc(receipt.reversal_reason || "")}`;
    if (receipt.inspection === "pending") return receipt.can_inspect
      ? "A quality person other than the receiver records the accepted and rejected quantities."
      : "Waiting for a quality person who did not receive or make this order.";
    if (this.heldLines(receipt)) return "Goods above the order wait in quarantine for the buyer to accept them by revision or send them back.";
    return "Received and recorded. The accepted and rejected figures below are final.";
  },

  document(receipt) {
    const facts = [
      ["Purchase order", `<a class="doc-no" href="#/purchase-orders/${encodeURIComponent(receipt.po_no)}">${this.esc(receipt.po_no)}</a>`],
      ["Supplier", this.esc(receipt.supplier || "See the purchase order")],
      [Labels.term("location"), this.place(receipt.location)],
      ["Received by", this.esc(receipt.received_by_name || receipt.received_by)],
      ["Delivery challan", this.esc(receipt.challan || "none")],
      ["Supplier invoice", this.esc(receipt.invoice_ref || "none")],
      ["E-way bill", this.esc(receipt.eway_bill || "none")],
      ["Vehicle", this.esc(receipt.vehicle || "none")],
      ["Source", receipt.source === "platform" ? "ProcureOS" : this.esc(receipt.source)],
      ["External reference", receipt.external_ref ? this.esc(receipt.external_ref) : ""],
      ["Inspected by", receipt.inspected_by ? `${this.esc(receipt.inspected_by_name || receipt.inspected_by)}${receipt.inspected_at ? ` · ${formatDate(receipt.inspected_at)}` : ""}` : ""],
    ];
    return `<div class="page-header page-header-row">
      <div>
        ${UI.backLink("#/receiving", "Goods receipt")}
        <h1><span class="doc-no">${this.esc(receipt.id)}</span> <span class="cell-muted">· ${this.esc(receipt.po_no)}</span></h1>
        <p>${statusBadge(receipt.status)} ${UI.pill(this.INSPECTION[receipt.inspection] || receipt.inspection, receipt.inspection === "pending" ? "waiting" : "done")} · Received ${formatDate(receipt.received_at)} for <a class="doc-no" href="#/purchase-orders/${encodeURIComponent(receipt.po_no)}">${this.esc(receipt.po_no)}</a>${receipt.supplier ? ` from ${this.esc(receipt.supplier)}` : ""}</p>
      </div>
    </div>
    ${this.stageStrip(receipt)}
    <div class="doc-layout">
      <div class="doc-main">
        ${this.decisionBar(receipt)}
        ${receipt.remarks ? UI.callout("info", "Receipt remarks", `<p>${this.esc(receipt.remarks)}</p>`) : ""}
        <section class="card">
          <div class="card-head"><div><h2 class="card-title">Received lines</h2><p class="card-sub">What arrived, what was accepted or rejected, and anything above the order</p></div></div>
          <div class="table-wrap"><table class="data-table">
            <thead><tr><th>Item</th><th>Received</th><th>Accepted</th><th>Rejected</th><th>Above the order</th><th>Batch / serials</th></tr></thead>
            <tbody>${receipt.lines.map((line) => this.detailLine(receipt, line)).join("")}</tbody>
          </table></div>
        </section>
        <div id="receiptHolds"></div>
        ${receipt.returns.length ? `<section class="card u-mt-3"><div class="card-head"><div><h2 class="card-title">Supplier returns</h2></div></div>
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
      <td data-label="Accepted">${editing ? `<input class="insp-acc" type="number" min="0" step="any" value="${this.esc(formatQty(line.received))}" aria-label="Accepted: ${this.esc(line.name)}">` : line.accepted == null ? '<span class="cell-muted">waiting</span>' : this.esc(formatQty(line.accepted))}</td>
      <td data-label="Rejected">${editing ? `<input class="insp-rej" type="number" min="0" step="any" value="0" aria-label="Rejected: ${this.esc(line.name)}"><input class="insp-why" placeholder="Reason" aria-label="Rejection reason: ${this.esc(line.name)}">${line.serials.some((row) => row.status === "received") ? `<div class="insp-serialbox">${line.serials.filter((row) => row.status === "received").map((row) => `<label class="field-label"><input type="checkbox" value="${this.esc(row.serial)}"> ${this.esc(row.serial)}</label>`).join("")}</div>` : ""}` : `${this.esc(formatQty(line.rejected ?? ""))}${line.reason ? `<div class="cell-muted">${this.esc(line.reason)}</div>` : ""}`}</td>
      <td data-label="Above the order">${this.esc(formatQty(line.excess || "0"))}${line.excess_status ? `<div class="cell-muted">${this.esc(this.EXCESS[line.excess_status] || line.excess_status.replace(/_/g, " "))}</div>` : ""}</td>
      <td data-label="Batch / serials">${batch}${serials ? `<div class="cell-muted">${serials}</div>` : ""}</td>
    </tr>`;
  },

  decisionBar(receipt) {
    const fields = [];
    const actions = [];
    if (receipt.can_inspect) {
      actions.push(`<button type="button" class="btn btn-primary" id="inspectBtn"><i class="ti ti-clipboard-check" aria-hidden="true"></i>Record inspection</button>`);
      fields.push(`<div class="field"><span class="help">Enter the accepted and rejected quantities in the lines below. The receiver, buyer, approver and requester cannot inspect this receipt.</span></div>`);
    }
    if (receipt.can_reverse) {
      fields.push(`<label class="field">Reason for reversal<input id="revReason" autocomplete="off"></label>`);
      actions.push(`<button type="button" class="btn btn-danger" id="reverseBtn">${receipt.reverse_by === "proposal" ? "Propose reversal" : "Reverse receipt"}</button>`);
    }
    if (!actions.length) {
      return UI.decisionBar({
        note: receipt.status === "reversed" ? "This receipt was reversed; no further action is needed."
          : `No action is open to you on this receipt. ${this.INSPECTION[receipt.inspection] || receipt.inspection || "Received"}.`,
        label: "Receipt decision",
      });
    }
    const note = receipt.can_reverse
      ? `You can reverse this receipt if it was booked wrongly. The whole receipt is reversed. ${receipt.reverse_by === "proposal" ? `The correction window ended on ${formatDate(receipt.window_end)}; the purchase manager approves it.` : `The correction window runs until ${formatDate(receipt.window_end)}.`}`
      : "You record the accepted and rejected quantities in the lines below. Accepted goods become usable stock; rejected goods are blocked.";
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
        const rejecting = lines.filter((line) => Number(line.qty_rejected) > 0);
        if (rejecting.some((line) => !line.reason.trim())) {
          document.getElementById("receiptNote").textContent = "Give the reason for every rejected quantity.";
          return;
        }
        if (rejecting.length && !window.confirm(`Record the inspection with goods rejected on ${plural(rejecting.length, "line")}? Rejected goods go to blocked stock.`)) return;
        inspect.disabled = true;
        let result;
        try {
          result = await API.postJSON(`/api/receipts/${encodeURIComponent(receipt.id)}/inspect`, { lines });
        } catch {
          result = { ok: false, data: { detail: "The server could not be reached; the inspection was not recorded." } };
        } finally {
          inspect.disabled = false;
        }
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
          document.getElementById("revReason").focus();
          return;
        }
        const ask = receipt.reverse_by === "proposal"
          ? `Ask the purchase manager to reverse all of ${receipt.id} (${plural(receipt.lines.length, "line")})?`
          : `Reverse all of ${receipt.id} (${plural(receipt.lines.length, "line")})? Its goods come off stock.`;
        if (!window.confirm(ask)) return;
        reverse.disabled = true;
        let result;
        try {
          result = await API.postJSON(`/api/receipts/${encodeURIComponent(receipt.id)}/reverse`, { reason });
        } catch {
          result = { ok: false, data: { detail: "The server could not be reached; the receipt was not reversed." } };
        } finally {
          reverse.disabled = false;
        }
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
      box.innerHTML = `<section class="card u-mt-3"><div class="card-head"><div><h2 class="card-title">Quality holds</h2><p class="card-sub">Open stock held against this receipt</p></div>
        <div class="card-actions"><a class="btn btn-sm" href="#/returns">Open Quality hold and returns</a></div></div>
        <div class="table-wrap"><table class="data-table"><thead><tr><th>Item</th><th>Quality</th><th class="num">Held</th><th class="num">Left</th><th>Reason</th></tr></thead>
        <tbody>${holds.map((hold) => `<tr><td>${this.esc(hold.item_name)}<div class="cell-muted doc-no">${this.esc(hold.item_code)}</div></td><td class="u-nowrap">${this.qualityPill(hold.quality)}</td><td class="num">${this.esc(formatQty(hold.qty))}</td><td class="num">${this.esc(formatQty(hold.left_qty))}</td><td>${this.esc(hold.reason)}</td></tr>`).join("")}</tbody></table></div></section>`;
    } catch {
      box.innerHTML = "";
    }
  },
};
