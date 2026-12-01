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
    const turn = Router.turn;
    await this.renderList(container);
    if (Router.turn !== turn) return;
    const card = document.querySelector(`.recv-card[data-po="${CSS.escape(poNo)}"]`);
    const wrap = document.getElementById("waitingWrap");
    if (card) {
      await this.openOrder(poNo);
    } else if (wrap && wrap.querySelector(".filter-bar, .state")) {
      wrap.insertAdjacentHTML("afterbegin", UI.callout("info", `Nothing is left to receive on ${poNo}`, "<p>It has not been sent to the supplier yet, or it was received in full or closed. The orders that still have goods to come are below.</p>"));
    }
  },

  async renderList(container) {
    const turn = Router.turn;
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Goods Receipt</h1>
        </div>
      </div>
      <div id="waitingWrap">${UI.loadingState(4, "Loading the goods still to come…")}</div>
      <section class="card u-mt-4">
        <div class="card-head"><div><h2 class="card-title">Receipts Already Booked</h2>
          </div></div>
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
      if (Router.turn !== turn) return;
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
    if (Router.turn !== turn) return;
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
        <td>${UI.date(row.received_at)}<div class="cell-muted">${this.esc(UI.person(row.received_by, row.received_by_name))}</div></td>
        <td>${this.esc(this.INSPECTION[row.inspection] || row.inspection || "Received")}</td>
        <td>${statusBadge(row.status)}${row.source && row.source !== "platform" ? `<div class="cell-muted">Source: ${this.esc(row.source)}</div>` : ""}</td>
      </tr>`).join("")}</tbody></table>`;
  },

  firstDue(order) {
    const due = order.lines.map((line) => line.due).filter(Boolean).sort()[0];
    const late = order.lines.filter((line) => line.late).length;
    return [
      due ? `First line due ${UI.date(due)}` : "",
      late ? `${plural(late, "line")} late` : "",
    ].filter(Boolean).join(" · ");
  },

  orderCard(order) {
    const dispatch = (order.dispatches || []).map((note) => `
      <div class="cell-muted">
        <i class="ti ti-truck" aria-hidden="true"></i> On the way: shipped ${UI.date(note.shipped_on)}${note.expected_on ? `, expected ${UI.date(note.expected_on)}` : ""}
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
        ${Auth.can("grn.create") ? `<div class="card-actions"><button type="button" class="btn recv-open" data-po="${this.esc(order.id)}" aria-expanded="false" aria-haspopup="dialog"><i class="ti ti-package-import" aria-hidden="true"></i>Receive goods</button></div>` : ""}
      </div>
      ${dispatch ? `<div class="card-body">${dispatch}</div>` : ""}
      <div class="recv-editor"></div>
    </section>`;
  },

  async openOrder(poNo) {
    const editor = document.querySelector(`.recv-card[data-po="${CSS.escape(poNo)}"] .recv-editor`);
    if (!editor || !Auth.can("grn.create")) return;
    const opener = editor.closest(".recv-card").querySelector(".recv-open");
    const turn = this.receivingTurn = (this.receivingTurn || 0) + 1;
    const stillHere = () => editor.isConnected && turn === this.receivingTurn;
    const open = (body, footer = "", order = null) => {
      editor.innerHTML = UI.sidePanel({
        id: `recv-${poNo}`, title: "Receive goods", number: poNo, modal: true, body, footer,
        status: order ? UI.statusChip("Awaiting receipt", "info") : "",
        facets: order ? [["Supplier", this.esc(order.supplier)], ["Ship to", this.place(order.ship_to)],
          ["Lines", this.esc(order.lines.length)]] : [],
        href: `#/purchase-orders/${encodeURIComponent(poNo)}`,
      });
      const panel = editor.firstElementChild;
      panel.classList.add("suite-receive");
      opener?.setAttribute("aria-expanded", "true");
      UI.bindPanel(panel, { opener, onClose: () => {
        if (panel.querySelector("#recvPost")?.disabled) return false;
        opener?.setAttribute("aria-expanded", "false");
        return true;
      } });
      return panel;
    };
    let order;
    try {
      order = (await API.getJSON("/api/receiving/waiting")).find((row) => row.id === poNo);
    } catch (error) {
      if (stillHere()) open(UI.errorState({ title: "Order unavailable", text: error?.detail ? this.esc(error.detail) : "Reload to try again." }));
      return;
    }
    if (!stillHere()) return;
    if (!order) {
      open(UI.emptyState({ title: "Nothing to receive", compact: true }));
      return;
    }

    const form = "receipt-entry";
    const lines = `<div class="table-wrap suite-receive-lines"><table class="data-table">
      <thead><tr><th>Item</th><th class="num">Ordered</th><th class="num">Received</th><th>Arrived now</th><th class="num">Rejected</th><th>Reject reason</th></tr></thead>
      <tbody>${order.lines.map((line) => this.receiveLine(line)).join("")}</tbody>
    </table></div>`;
    const references = `<div class="form-grid">
      <label>Delivery challan<input class="recv-challan" autocomplete="off"></label>
      <label>Supplier invoice<input class="recv-invoice" autocomplete="off"></label>
      <label>E-way bill<input class="recv-eway" autocomplete="off"></label>
      <label>Vehicle number<input class="recv-vehicle" autocomplete="off"></label>
      <label>Remarks<input class="recv-remarks" autocomplete="off"></label>
    </div>`;
    const body = `<form id="${form}" novalidate data-receive-entry>${UI.formSection("Items", lines)}
      ${UI.formSection("Delivery references", references)}</form>
      <section id="recvConfirm" hidden></section><div class="recv-note field-error" role="alert"></div>`;
    const footer = `<div id="recvEntryActions">${UI.formActions({
      primary: `<button class="btn btn-primary recv-send" type="submit" form="${form}">Review receipt</button>`,
      secondary: '<button class="btn" type="button" data-save-receipt>Save draft</button>',
    })}</div><div id="recvReviewActions" hidden>${UI.formActions({
      primary: '<button type="button" class="btn btn-primary recv-post" id="recvPost">Post receipt</button>',
      secondary: '<button type="button" class="btn" id="recvReviewBack">Back</button>',
    })}</div>`;
    const panel = open(body, footer, order);
    const entry = panel.querySelector("form");
    const rows = [...entry.querySelectorAll("tr[data-line]")];
    const setSerials = (input) => {
      const row = input.closest("tr");
      const chosen = new Set([...row.querySelectorAll(".recv-serialbox input:checked")].map((control) => control.value));
      const serials = input.value.split(/[,\n]/).map((value) => value.trim()).filter(Boolean);
      row.querySelector(".recv-serialbox").innerHTML = serials.length
        ? `<span class="field-label">Serials rejected</span>${serials.map((serial) => `<label class="field-label"><input type="checkbox" value="${this.esc(serial)}"${chosen.has(serial) ? " checked" : ""}> ${this.esc(serial)}</label>`).join("")}`
        : "";
    };
    this.restoreDraft(panel, order, setSerials);
    rows.forEach((row) => this.liveLine(row));
    entry.addEventListener("input", (event) => {
      const input = event.target;
      if (input.matches(".recv-serials")) setSerials(input);
      const row = input.closest("tr[data-line]");
      if (row) this.liveLine(row);
      if (input.hasAttribute("aria-invalid") && row) this.validateLine(row);
      this.saveDraft(panel, order);
    });
    entry.addEventListener("change", () => this.saveDraft(panel, order));
    entry.addEventListener("focusout", (event) => {
      const row = event.target.closest("tr[data-line]");
      if (row) this.validateLine(row, event.target);
    });
    entry.addEventListener("submit", (event) => {
      event.preventDefault();
      const invalid = rows.map((row) => this.validateLine(row)).find(Boolean);
      if (invalid) { invalid.focus(); return; }
      this.review(poNo);
    });
    panel.querySelector("[data-save-receipt]").onclick = () => {
      if (this.saveDraft(panel, order)) UI.toast("Receipt draft saved", "success");
      else panel.querySelector(".recv-note").textContent = "Draft storage is unavailable.";
    };
    panel.querySelector("#recvReviewBack").onclick = () => {
      this.setReview(panel, false);
      panel.querySelector(".recv-send").focus();
    };
    panel.querySelector("#recvPost").onclick = () => this.send(poNo);
  },

  validateLine(row, only) {
    const arrived = row.querySelector(".recv-qty");
    const rejected = row.querySelector(".recv-rej");
    const reason = row.querySelector(".recv-why");
    const batch = row.querySelector(".recv-batch");
    const expiry = row.querySelector(".recv-expiry");
    const receiving = Number(arrived.value) > 0;
    const needsBatch = receiving && row.dataset.batchControlled === "true";
    const fields = [
      [arrived, arrived.validity.badInput || arrived.validity.rangeUnderflow ? "Enter a quantity of zero or more." : ""],
      [rejected, rejected.validity.badInput || rejected.validity.rangeUnderflow ? "Enter a quantity of zero or more." :
        receiving && Number(rejected.value) > Number(arrived.value) ? "Rejected cannot exceed arrived." : ""],
      [reason, receiving && Number(rejected.value) > 0 && !reason.value.trim() ? "Enter a rejection reason." : ""],
      [batch, needsBatch && !batch?.value.trim() ? "Enter a batch number." : ""],
      [expiry, needsBatch && !expiry?.value ? "Enter an expiry date." : ""],
    ].filter(([input]) => input && (!only || input === only));
    fields.forEach(([input, message]) => UI.fieldError(input, message));
    return fields.find(([, message]) => message)?.[0];
  },

  draftKey(no) {
    const { tenant, user_id: userId } = Auth.me || {};
    return tenant && userId != null ? `procureos:receipt:${JSON.stringify([tenant, userId, no])}` : "";
  },

  draftBasis(order) {
    return JSON.stringify([order.version, order.lines.map((line) => [
      line.line_no, line.item_code, line.ordered, line.received, line.to_receive, line.serialised, this.isBatchControlled(line),
    ])]);
  },

  draftInputs(panel) {
    return [...panel.querySelectorAll("[data-receive-entry] input:not([type=checkbox])")];
  },

  saveDraft(panel, order) {
    try {
      const key = this.draftKey(order.id);
      if (!key) return false;
      const inputs = this.draftInputs(panel);
      const rejected = [...panel.querySelectorAll("tr[data-line]")].map((row) =>
        [...row.querySelectorAll(".recv-serialbox input:checked")].map((input) => input.value));
      sessionStorage.setItem(key, JSON.stringify({ basis: this.draftBasis(order), values: inputs.map((input) => input.value), rejected }));
      return true;
    } catch { return false; }
  },

  restoreDraft(panel, order, setSerials) {
    let draft;
    try { draft = JSON.parse(sessionStorage.getItem(this.draftKey(order.id))); } catch { return; }
    if (!draft || draft.basis !== this.draftBasis(order)) return;
    const inputs = this.draftInputs(panel);
    if (!Array.isArray(draft.values) || draft.values.length !== inputs.length) return;
    inputs.forEach((input, i) => {
      input.value = draft.values[i];
      if (input.matches(".recv-serials")) setSerials(input);
    });
    panel.querySelectorAll("tr[data-line]").forEach((row, i) => {
      const selected = new Set(draft.rejected?.[i] || []);
      row.querySelectorAll(".recv-serialbox input").forEach((input) => { input.checked = selected.has(input.value); });
    });
  },

  setReview(panel, review) {
    panel.querySelector("[data-receive-entry]").hidden = review;
    panel.querySelector("#recvConfirm").hidden = !review;
    panel.querySelector("#recvEntryActions").hidden = review;
    panel.querySelector("#recvReviewActions").hidden = !review;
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
      <td>${UI.tableText(line.name)}${line.item_code ? UI.tableText(line.item_code, "cell-muted doc-no") : ""}
        ${line.due ? `<div class="cell-muted">Due ${UI.date(line.due)} (${line.due_source === "promised" ? "promised" : "needed"})${line.late ? " · late" : ""}</div>` : ""}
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
    const arrived = Number(row.querySelector(".recv-qty").value) || 0;
    const rejected = row.querySelector(".recv-rej").value;
    note.textContent = arrived <= 0 ? "Omit line" : Number(rejected) > 0 ? `${formatQty(rejected)} ${row.dataset.uom} rejected` : "";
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
    this.setReview(box, true);
    confirm.innerHTML = UI.formSection("Review receipt", lines + UI.facts([
      ["Challan", this.esc(box.querySelector(".recv-challan").value)],
      ["Vehicle", this.esc(box.querySelector(".recv-vehicle").value)],
    ]));
    box.querySelector("#recvPost").focus();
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
    try { sessionStorage.removeItem(this.draftKey(poNo)); } catch { /* Receipt was already posted. */ }
    if (box.isConnected) window.location.hash = `#/receiving/${encodeURIComponent(result.data.receipt)}`;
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
    AutopilotUI.mountRecord(container, "receipt", receipt.id);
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
      { name: "Received", meta: UI.date(receipt.received_at), state: "done" },
      { name: "Inspection", meta: reversed ? "reversed" : String(this.INSPECTION[receipt.inspection] || "not required").toLowerCase(), state: reversed ? "blocked" : inspected ? "done" : "current" },
      ...(receipt.lines.some((line) => Number(line.excess) > 0) ? [
        { name: "Excess receipt", meta: reversed ? "reversed" : held ? `${plural(held, "line")} waiting for the buyer` : "reviewed",
          state: reversed ? "blocked" : held ? (inspected ? "current" : "waiting") : inspected ? "done" : "todo" },
      ] : []),
      { name: "Receipt complete", meta: reversed ? `reversed ${UI.date(receipt.reversed_on)}` : complete ? "accepted figures recorded" : "not complete", state: reversed ? "blocked" : complete ? "done" : "todo" },
    ];
    return UI.stageStrip({ stages, note: this.nowNote(receipt), label: `Where receipt ${receipt.id} is` });
  },

  nowNote(receipt) {
    if (receipt.status === "reversed") return `Reversed on ${UI.date(receipt.reversed_on)}: ${this.esc(receipt.reversal_reason || "")}`;
    if (receipt.inspection === "pending") return receipt.can_inspect
      ? "A quality person other than the receiver records the accepted and rejected quantities."
      : "Waiting for a quality person who did not receive or make this order.";
    if (this.heldLines(receipt)) return "Goods above the order wait in quarantine for the buyer to accept them by revision or send them back.";
    return "Received and recorded. The accepted and rejected figures below are final.";
  },

  document(receipt) {
    const hasExcess = receipt.lines.some((line) => Number(line.excess) > 0);
    const facts = [
      ["Purchase order", `<a class="doc-no" href="#/purchase-orders/${encodeURIComponent(receipt.po_no)}">${this.esc(receipt.po_no)}</a>`],
      ["Supplier", this.esc(receipt.supplier || "See the purchase order")],
      [Labels.term("location"), this.place(receipt.location)],
      ["Received by", this.esc(UI.person(receipt.received_by, receipt.received_by_name))],
      ["Delivery challan", this.esc(receipt.challan || "none")],
      ["Supplier invoice", this.esc(receipt.invoice_ref || "none")],
      ["E-way bill", this.esc(receipt.eway_bill || "none")],
      ["Vehicle", this.esc(receipt.vehicle || "none")],
      ["Source", receipt.source === "platform" ? "ProcureOS" : this.esc(receipt.source)],
      ["External reference", receipt.external_ref ? this.esc(receipt.external_ref) : ""],
      ["Inspected by", receipt.inspected_by ? `${this.esc(receipt.inspected_by_name || receipt.inspected_by)}${receipt.inspected_at ? ` · ${UI.date(receipt.inspected_at)}` : ""}` : ""],
    ];
    return `<div class="page-header page-header-row">
      <div>
        ${UI.backLink("#/receiving", "Goods receipt")}
        <h1><span class="doc-no">${this.esc(receipt.id)}</span> <span class="cell-muted">· ${this.esc(receipt.po_no)}</span></h1>
        <p>${statusBadge(receipt.status)} ${UI.pill(this.INSPECTION[receipt.inspection] || receipt.inspection, receipt.inspection === "pending" ? "waiting" : "done")} · Received ${UI.date(receipt.received_at)} for <a class="doc-no" href="#/purchase-orders/${encodeURIComponent(receipt.po_no)}">${this.esc(receipt.po_no)}</a>${receipt.supplier ? ` from ${this.esc(receipt.supplier)}` : ""}</p>
      </div>
    </div>
    ${this.stageStrip(receipt)}
    <div class="doc-layout">
      <div class="doc-main">
        ${this.decisionBar(receipt)}
        ${receipt.remarks ? UI.callout("info", "Receipt remarks", `<p>${this.esc(receipt.remarks)}</p>`) : ""}
        <section class="card">
          <div class="card-head"><div><h2 class="card-title">Received Lines</h2></div></div>
          <div class="table-wrap"><table class="data-table">
            <thead><tr><th>Item</th><th>Received</th><th>Accepted</th><th>Rejected</th>${hasExcess ? "<th>Excess</th>" : ""}<th>Batch / serials</th></tr></thead>
            <tbody>${receipt.lines.map((line) => this.detailLine(receipt, line, hasExcess)).join("")}</tbody>
          </table></div>
        </section>
        <div data-autopilot-activity></div>
        <div id="receiptHolds"></div>
        ${receipt.returns.length ? `<section class="card u-mt-3"><div class="card-head"><div><h2 class="card-title">Supplier Returns</h2></div></div>
          <div class="card-body">${receipt.returns.map((row) => `<a class="doc-no" href="#/returns/${encodeURIComponent(row.no)}">${this.esc(row.no)}</a> ${statusBadge(row.status)}${row.dispatched_on ? ` · ${UI.date(row.dispatched_on)}` : ""}`).join("<br>")}</div></section>` : ""}
      </div>
      <div class="doc-side"><section class="card"><div class="card-head"><div><h2 class="card-title">Receipt Facts</h2></div></div><div class="card-body">${UI.facts(facts)}</div></section></div>
    </div>`;
  },

  detailLine(receipt, line, hasExcess) {
    const editing = receipt.inspection === "pending" && receipt.can_inspect;
    const serials = line.serials.map((row) => `${this.esc(row.serial)} (${this.esc(row.status)})`).join(", ");
    const batch = line.batch_no
      ? `${this.esc(line.batch_no)}${line.mfg_date ? ` · made ${UI.date(line.mfg_date)}` : ""}${line.expiry_date ? ` · expires ${UI.date(line.expiry_date)}` : ""}${line.lot_id ? ` · lot ${this.esc(line.lot_id)}` : ""}`
      : "Not batch-controlled";
    return `<tr data-line="${this.esc(line.line_no)}">
      <td>${this.esc(line.name)}<div class="cell-muted doc-no">${this.esc(line.item_code || "")}</div></td>
      <td data-label="Received">${this.esc(formatQty(line.received))} <span class="cell-muted">${this.esc(line.uom)}</span></td>
      <td data-label="Accepted">${editing ? `<input class="insp-acc" type="number" min="0" step="any" value="${this.esc(formatQty(line.received))}" aria-label="Accepted: ${this.esc(line.name)}">` : line.accepted == null ? '<span class="cell-muted">waiting</span>' : this.esc(formatQty(line.accepted))}</td>
      <td data-label="Rejected">${editing ? `<input class="insp-rej" type="number" min="0" step="any" value="0" aria-label="Rejected: ${this.esc(line.name)}"><input class="insp-why" placeholder="Reason" aria-label="Rejection reason: ${this.esc(line.name)}">${line.serials.some((row) => row.status === "received") ? `<div class="insp-serialbox">${line.serials.filter((row) => row.status === "received").map((row) => `<label class="field-label"><input type="checkbox" value="${this.esc(row.serial)}"> ${this.esc(row.serial)}</label>`).join("")}</div>` : ""}` : `${this.esc(formatQty(line.rejected ?? ""))}${line.reason ? `<div class="cell-muted">${this.esc(line.reason)}</div>` : ""}`}</td>
      ${hasExcess ? `<td data-label="Excess">${this.esc(formatQty(line.excess || "0"))}${line.excess_status ? `<div class="cell-muted">${this.esc(this.EXCESS[line.excess_status] || line.excess_status.replace(/_/g, " "))}</div>` : ""}</td>` : ""}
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
      ? `You can reverse this receipt if it was booked wrongly. The whole receipt is reversed. ${receipt.reverse_by === "proposal" ? `The correction window ended on ${UI.date(receipt.window_end)}; the purchase manager approves it.` : `The correction window runs until ${UI.date(receipt.window_end)}.`}`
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
      box.innerHTML = `<section class="card u-mt-3"><div class="card-head"><div><h2 class="card-title">Quality Holds</h2></div>
        <div class="card-actions"><a class="btn btn-sm" href="#/returns">Open Quality hold and returns</a></div></div>
        <div class="table-wrap"><table class="data-table"><thead><tr><th>Item</th><th>Quality</th><th class="num">Held</th><th class="num">Left</th><th>Reason</th></tr></thead>
        <tbody>${holds.map((hold) => `<tr><td>${this.esc(hold.item_name)}<div class="cell-muted doc-no">${this.esc(hold.item_code)}</div></td><td class="u-nowrap">${this.qualityPill(hold.quality)}</td><td class="num">${this.esc(formatQty(hold.qty))}</td><td class="num">${this.esc(formatQty(hold.left_qty))}</td><td>${this.esc(hold.reason)}</td></tr>`).join("")}</tbody></table></div></section>`;
    } catch {
      box.innerHTML = "";
    }
  },
};
