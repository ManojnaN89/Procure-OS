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

  place(code, name) {
    return this.esc(Master.name(name, code, this.places?.get(code) || "—"));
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
    return this.renderList(container, this.listMode || (params?.view === "receipts" ? "receipts" : "inbound"));
  },

  /** `#/receiving/<order>`: the order's receipt form already open, as the order page's Receive goods asks. */
  async renderForOrder(container, poNo) {
    const turn = Router.turn;
    await this.renderList(container);
    if (Router.turn !== turn) return;
    const card = container.querySelector(`.recv-card[data-po="${CSS.escape(poNo)}"]`);
    const wrap = document.getElementById("waitingWrap");
    if (card) {
      await this.openOrder(poNo);
    } else if (wrap && wrap.querySelector("[data-suite-table]")) {
      wrap.insertAdjacentHTML("afterbegin", UI.callout("info", `Nothing is left to receive on ${poNo}`, ""));
    }
  },

  listTitle(mode) {
    return { inbound: "Inbound Deliveries", receipts: "Goods Receipts",
      pending: "Pending Inspections", history: "Inspection History" }[mode] || "Inbound Deliveries";
  },

  async renderList(container, mode = "inbound") {
    const inbound = mode === "inbound";
    const title = this.listTitle(mode);
    container.innerHTML = '<div class="page-header page-header-row"><h1>' + title + '</h1></div>' +
      '<div id="' + (inbound ? "waitingWrap" : "receiptsWrap") + '">' + UI.skeletonRows(5, title) + '</div>' +
      '<div data-receipt-panel></div>';
    const wrap = container.querySelector(inbound ? "#waitingWrap" : "#receiptsWrap");
    try {
      const [rows, places] = await Promise.all([
        API.getJSON(inbound ? "/api/receiving/waiting" : "/api/receipts"), Master.placeNames(),
      ]);
      if (!wrap.isConnected) return;
      this.places = places;
      if (inbound) this.paintInbound(container, wrap, rows);
      else this.paintReceipts(container, wrap, rows, mode);
    } catch (error) {
      if (!wrap.isConnected) return;
      wrap.innerHTML = error.status === 403 ? UI.noAccess({ what: title, error })
        : UI.errorState({ title: title + " could not load", text: error.detail || "Reload to try again." });
    }
  },

  paintInbound(container, wrap, orders) {
    const canReceive = Auth.can("grn.create");
    const lines = orders.flatMap((order) => order.lines.map((line) => ({ order, line })));
    lines.sort((a, b) => (a.line.due || "9999-12-31").localeCompare(b.line.due || "9999-12-31"));
    wrap.innerHTML = (orders.length ? '<div class="suite-list-foot">' +
      this.esc(plural(orders.length, "order") + " · " + plural(lines.length, "open line")) + '</div>' : "") +
      UI.dataTable({
        label: "Inbound deliveries", open: true, empty: "Nothing to receive",
        columns: [
          { key: "order", label: "Purchase order", width: 172 }, { key: "supplier", label: "Supplier", width: 167 },
          { key: "item", label: "Item" }, { key: "open", label: "Open quantity", width: 115, numeric: true },
          { key: "due", label: "Due", width: 102 }, { key: "status", label: "Status", width: 140 },
          { key: "actions", label: "", width: 120, sort: false },
        ],
        rows: lines.map(({ order, line }, index) => {
          const open = (Number(line.ordered) - Number(line.received)).toFixed(4);
          return {
            key: index, values: { order: order.id, item: line.name, open, due: line.due || "" },
            cells: {
              order: `<button type="button" class="suite-record doc-no" data-row-open>${this.esc(order.id)}</button>`,
              supplier: UI.tableText(order.supplier),
              item: UI.tableText(Master.name(line.name, line.item_code, "Item")) + UI.tableText(line.item_code, "cell-muted doc-no"),
              open: Master.qty(open, line.uom), due: UI.date(line.due),
              status: UI.statusChip(line.late ? "Overdue" : "Awaiting receipt", line.late ? "waiting" : "info"),
              actions: canReceive ? '<button type="button" class="btn btn-sm recv-open" data-po="' +
                this.esc(order.id) + '" aria-expanded="false" aria-haspopup="dialog">Receive goods</button>'
                : UI.tableText("Store team", "cell-muted"),
            },
          };
        }),
      }) + orders.map((order) => '<div class="recv-card" data-po="' + this.esc(order.id) + '"><div class="recv-editor"></div></div>').join("");
    UI.bindTable(wrap, { onOpen: (key, opener) => {
      const { order, line } = lines[Number(key)];
      const dispatches = (order.dispatches || []).map((note) => ({
        title: "Dispatch", date: note.shipped_on,
        detail: [note.expected_on && "Expected " + UI.date(note.expected_on), note.vehicle, note.lr_no].filter(Boolean).join(" · "),
      }));
      this.openPreview(container, opener, {
        id: "inbound-preview", title: order.supplier, number: order.id, href: "#/purchase-orders/" + encodeURIComponent(order.id),
        facets: [[Labels.term("location"), this.place(order.ship_to, order.ship_to_name)],
          ["Item", this.esc(Master.name(line.name, line.item_code, "Item"))]],
        body: dispatches.length ? UI.formSection("Dispatches", UI.timeline(dispatches)) : "",
      });
    } });
    wrap.querySelectorAll(".recv-open").forEach((button) => {
      button.addEventListener("click", () => this.openOrder(button.dataset.po, button));
    });
  },

  paintReceipts(container, wrap, all, mode) {
    const pending = mode === "pending";
    const inspection = pending || mode === "history";
    const rows = inspection ? all.filter((row) => pending ? row.inspection === "pending" :
      ["passed", "failed"].includes(row.inspection)) : all;
    const byId = new Map(rows.map((row) => [row.id, row]));
    const title = this.listTitle(mode);
    const search = '<label class="field u-m-0">Search<input name="search" type="search" autocomplete="off" placeholder="Receipt, order or supplier"></label>';
    const date = (name, label) => this.dateField(label, name);
    const suppliers = [...new Set(rows.map((row) => row.supplier).filter(Boolean))].sort((a, b) => a.localeCompare(b));
    wrap.innerHTML = '<form class="filter-bar" style="align-items:end" aria-label="Receipt filters">' + search +
      UI.filterSelect({ label: "Supplier", name: "supplier", options: [["", "All suppliers"], ...suppliers.map((name) => [name, name])], value: "" })
        .replace("<label>", '<label class="field u-m-0">') +
      (mode === "receipts" ? date("start", "From") + date("end", "To") : "") + '</form><div data-receipt-results></div>';
    const form = wrap.querySelector("form");
    const results = wrap.querySelector("[data-receipt-results]");
    const draw = ({ search = "", supplier = "", start, end } = {}) => {
      const needle = search.trim().toLowerCase();
      const matched = rows.filter((row) => {
        const date = row.received_at ? UI.filterDate(UI.date(row.received_at)) : "";
        return (!supplier || supplier === row.supplier) && (!start || date >= start) && (!end || date <= end) &&
          (!needle || [row.id, row.po_no, row.supplier, row.location, row.location_name, this.places?.get(row.location)].some((value) => String(value || "").toLowerCase().includes(needle)));
      });
      results.innerHTML = UI.dataTable({
        label: title, open: true,
        empty: rows.length ? "No matching receipts" : pending ? "No inspections pending" : inspection ? "No completed inspections" : "No goods receipts",
        columns: [
          { key: "receipt", label: "Receipt", width: 175 }, { key: "order", label: "Purchase order", width: 168 },
          { key: "supplier", label: "Supplier" }, { key: "received", label: "Received", width: 92 },
          ...(inspection ? [{ key: "lines", label: "Lines", numeric: true }] : []),
          { key: "quality", label: "Inspection", width: 156 }, { key: "status", label: "Status", width: 96 },
          ...(pending ? [{ key: "actions", label: "", sort: false }] : []),
        ],
        rows: matched.map((row) => ({
          key: row.id, values: { receipt: row.id, order: row.po_no, received: row.received_at, lines: row.lines },
          cells: {
            receipt: `<button type="button" class="suite-record doc-no" data-row-open>${this.esc(row.id)}</button>`,
            order: '<a class="doc-no" href="#/purchase-orders/' + encodeURIComponent(row.po_no) + '">' + this.esc(row.po_no) + '</a>',
            supplier: UI.tableText(row.supplier), received: UI.date(row.received_at), lines: this.esc(row.lines ?? "—"),
            quality: UI.tableText(this.INSPECTION[row.inspection] || "—"), status: statusBadge(row.status),
            actions: Auth.can("grn.inspect") ? '<button type="button" class="btn btn-sm" data-row-open>Inspect</button>' : "",
          },
        })),
      });
      UI.bindTable(results, { onOpen: (id, opener) => this.previewReceipt(container, byId.get(id), opener, mode) });
    };
    draw();
    UI.bindFilters(form, {
      panel: results,
      read: () => {
        const values = Object.fromEntries(new FormData(form));
        if (values.start && values.end) return UI.readFilterRange(form, { display: true });
        for (const key of ["start", "end"]) {
          const field = form.elements.namedItem(key);
          if (!field) continue;
          const parsed = UI.filterDate(field.value);
          UI.fieldError(field, field.value && !parsed ? "Use a date like 1 Dec 2026." : "");
          if (field.value && !parsed) return null;
          if (parsed) field.value = UI.filterDateText(parsed);
          values[key] = parsed || "";
        }
        return values;
      },
      onChange: draw,
    });
  },

  dateField(label, name, required = false) {
    const field = UI.filterDateField({ label, name }).replace('class="field"', 'class="field u-m-0"')
      .replace('value="—"', 'value=""');
    const withClass = name.startsWith("recv-") ? field.replace("<input", '<input class="' + name + '"') : field;
    return required ? withClass : withClass.replace(" required>", ">");
  },

  recordHref(id, mode) {
    const encode = encodeURIComponent(id);
    const menu = Router.context?.menu;
    const tab = menu?.tabs.find((entry) => entry.key === mode);
    return tab ? Nav.href(menu.key, tab, encode) : "#/receiving/" + encode;
  },

  openPreview(container, opener, options) {
    const host = container.querySelector("[data-receipt-panel]");
    return UI.openPreview(host, options, { opener });
  },

  async previewReceipt(container, row, opener, mode) {
    const panel = this.openPreview(container, opener, {
      id: "receipt-preview", title: row.supplier || "Goods receipt", number: row.id,
      status: statusBadge(row.status), href: this.recordHref(row.id, mode),
      facets: [["Purchase order", this.esc(row.po_no)], ["Received", UI.date(row.received_at)],
        ["Location", this.place(row.location, row.location_name)]],
      body: '<div data-preview-lines>' + UI.skeletonRows(3, "Receipt lines") + '</div>',
    });
    const body = panel.querySelector("[data-preview-lines]");
    try {
      const receipt = await API.getJSON("/api/receipts/" + encodeURIComponent(row.id));
      if (!panel.open) return;
      body.innerHTML = UI.dataTable({
        label: "Receipt lines", empty: "No receipt lines",
        columns: [{ key: "item", label: "Item" }, { key: "received", label: "Received", numeric: true },
          { key: "accepted", label: "Accepted", numeric: true }, { key: "rejected", label: "Rejected", numeric: true }],
        rows: receipt.lines.map((line) => ({
          key: line.line_no, values: line,
          cells: {
            item: UI.tableText(line.name) + UI.tableText(line.item_code, "cell-muted doc-no"),
            received: Master.qty(line.received, line.uom),
            accepted: line.accepted == null ? "—" : this.esc(formatQty(line.accepted)),
            rejected: line.rejected == null ? "—" : this.esc(formatQty(line.rejected)),
          },
        })),
      }) + (mode === "pending" && receipt.can_inspect ? '<div class="form-actions"><a class="btn btn-primary" href="' +
        this.esc(this.recordHref(row.id, mode)) + '">Record inspection</a></div>' : "");
      UI.bindTable(body);
    } catch (error) {
      if (panel.open) body.innerHTML = error.status === 403 ? UI.noAccess({ what: "receipt", error })
        : UI.errorState({ title: "Receipt lines could not load", text: error.detail });
    }
  },

  async openOrder(poNo, opener = document.querySelector(`.recv-open[data-po="${CSS.escape(poNo)}"]`)) {
    const editor = document.querySelector(`.recv-card[data-po="${CSS.escape(poNo)}"] .recv-editor`);
    if (!editor || !Auth.can("grn.create")) return;
    const turn = this.receivingTurn = (this.receivingTurn || 0) + 1;
    const stillHere = () => editor.isConnected && turn === this.receivingTurn;
    const open = (body, footer = "", order = null) => {
      editor.innerHTML = UI.sidePanel({
        id: `recv-${poNo}`, title: "Receive goods", number: poNo, modal: true, body, footer,
        status: order ? UI.statusChip("Awaiting receipt", "info") : "",
        facets: order ? [["Supplier", this.esc(order.supplier)], ["Ship to", this.place(order.ship_to, order.ship_to_name)],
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
      <thead><tr><th>Item</th><th class="num">Ordered</th><th class="num">Received</th><th>Arrived now</th></tr></thead>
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
      <details><summary>Delivery references</summary>${UI.formSection("", references)}</details></form>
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
      if (invalid) {
        const details = invalid.closest("details");
        if (details) details.open = true;
        invalid.focus();
        return;
      }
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
    const mfg = row.querySelector('[name="recv-mfg"]');
    const expiry = row.querySelector('[name="recv-expiry"]');
    const receiving = Number(arrived.value) > 0;
    const needsBatch = receiving && row.dataset.batchControlled === "true";
    const fields = [
      [arrived, arrived.validity.badInput || arrived.validity.rangeUnderflow ? "Enter a quantity of zero or more." : ""],
      [rejected, rejected.validity.badInput || rejected.validity.rangeUnderflow ? "Enter a quantity of zero or more." :
        receiving && Number(rejected.value) > Number(arrived.value) ? "Rejected cannot exceed arrived." : ""],
      [reason, receiving && Number(rejected.value) > 0 && !reason.value.trim() ? "Enter a rejection reason." : ""],
      [batch, needsBatch && !batch?.value.trim() ? "Enter a batch number." : ""],
      [mfg, receiving && mfg?.value.trim() && !UI.filterDate(mfg.value) ? "Use a date like 1 Dec 2026." : ""],
      [expiry, needsBatch && !expiry?.value.trim() ? "Enter an expiry date." :
        receiving && expiry?.value.trim() && !UI.filterDate(expiry.value) ? "Use a date like 1 Dec 2026." : ""],
    ].filter(([input]) => input && (!only || input === only));
    fields.forEach(([input, message]) => {
      UI.fieldError(input, message);
      if (!message && input.hasAttribute("data-filter-date")) {
        const parsed = UI.filterDate(input.value);
        if (parsed) input.value = UI.filterDateText(parsed);
      }
    });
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
      if (input.hasAttribute("data-filter-date") && UI.filterDate(input.value)) input.value = UI.filterDateText(UI.filterDate(input.value));
    });
    panel.querySelectorAll("tr[data-line]").forEach((row, i) => {
      const selected = new Set(draft.rejected?.[i] || []);
      row.querySelectorAll(".recv-serialbox input").forEach((input) => { input.checked = selected.has(input.value); });
      const rejected = row.querySelector(".recv-rejection");
      rejected.open = selected.size > 0 || Number(row.querySelector(".recv-rej").value) > 0 || !!row.querySelector(".recv-why").value;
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
        ${this.dateField("Manufactured on", "recv-mfg")}
        ${this.dateField("Expiry date", "recv-expiry", batchControlled)}
      </div>
      <p class="cell-muted u-mt-2">${batchControlled ? "Give the batch number and expiry date: this item is kept by batch. The dates are checked when you post." : "Fill these only when the item is batch-controlled. The dates are checked when you post."}</p>
      ${batchControlled ? this.certificateNote(line) : ""}
    </details>`;
    return `<tr data-line="${this.esc(line.line_no)}" data-name="${this.esc(Master.name(line.name, line.item_code, "Item"))}"${batchControlled ? ' data-batch-controlled="true"' : ""}
        data-uom="${this.esc(UI.unit(line.uom))}" data-ordered="${this.esc(line.ordered)}"
        data-received="${this.esc(line.received)}">
      <td>${UI.tableText(Master.name(line.name, line.item_code, "Item"))}${line.item_code ? UI.tableText(line.item_code, "cell-muted doc-no") : ""}
        ${line.due ? `<div class="cell-muted">Due ${UI.date(line.due)} (${line.due_source === "promised" ? "promised" : "needed"})${line.late ? " · late" : ""}</div>` : ""}
        ${line.serialised ? `<label class="field u-mt-2">Serial numbers<input class="recv-serials" autocomplete="off" placeholder="One per unit, separated by commas"></label>` : ""}${batchControlled || !line.serialised ? batch : ""}
      </td>
      <td class="num" data-label="Ordered">${Master.qty(line.ordered, line.uom)}</td>
      <td class="num" data-label="Received so far">${this.esc(formatQty(line.received))}</td>
      <td data-label="Arrived now"><input class="recv-qty u-w-input-md" type="number" inputmode="decimal" min="0" step="any" value="${remaining === "" ? "" : this.esc(formatQty(remaining))}" placeholder="0" aria-label="Arrived now: ${this.esc(line.name)}">
        <div class="help recv-live" aria-live="polite"></div>
        <details class="recv-rejection"><summary>Rejection</summary>
          <label class="field">Rejected quantity<input class="recv-rej u-w-input-sm" type="number" inputmode="decimal" min="0" step="any" value="0" aria-label="Rejected: ${this.esc(line.name)}"></label>
          <label class="field">Reason<input class="recv-why" aria-label="Reason for rejection: ${this.esc(line.name)}"></label>
          ${line.serialised ? '<div class="recv-serialbox"></div>' : ""}
        </details>
      </td>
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
      && (!row.querySelector(".recv-batch")?.value.trim() || !row.querySelector('[name="recv-expiry"]')?.value));
    if (missing) {
      const fields = [
        !missing.querySelector(".recv-batch")?.value.trim() ? "a batch number" : null,
        !missing.querySelector('[name="recv-expiry"]')?.value ? "an expiry date" : null,
      ].filter(Boolean);
      note.textContent = `Line ${missing.dataset.line} needs ${fields.join(" and ")}.`;
      missing.querySelector(fields[0] === "a batch number" ? ".recv-batch" : '[name="recv-expiry"]')?.focus();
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
      const mfg = UI.filterDate(row.querySelector('[name="recv-mfg"]')?.value || "");
      const expiry = UI.filterDate(row.querySelector('[name="recv-expiry"]')?.value || "");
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
    container.innerHTML = `<div class="page-header">${Master.recordBack(this.receiptListHref(), "Goods receipts")}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>
      <div class="card"><div class="card-body">${UI.loadingState(5, "Loading the receipt…")}</div></div>`;
    const turn = Router.turn;
    let receipt;
    try {
      const [row, places] = await Promise.all([API.getJSON("/api/receipts/" + encodeURIComponent(id)), Master.placeNames()]);
      if (Router.turn !== turn) return;
      this.places = places;
      receipt = row;
    } catch (error) {
      if (Router.turn !== turn) return;
      container.innerHTML = `<div class="page-header">${Master.recordBack(this.receiptListHref(), "Goods receipts")}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>
        ${error && error.status === 403
          ? UI.noAccess({ what: "this receipt", error })
          : UI.errorState({ title: "This receipt could not load", text: (error && error.detail) || "It may not exist. Reload the page to try again." })}`;
      return;
    }
    if (!document.body.contains(container)) return;
    container.innerHTML = this.document(receipt);
    UI.bindTable(container.querySelector("#receivedLines"));
    this.wireDetail(receipt);
    AutopilotUI.mountRecord(container, "receipt", receipt.id);
    if (Auth.can("stock.view")) this.mountHolds(container, receipt);
  },

  /** Lines whose goods above the order still wait for the buyer, read from each line's own excess status. */
  heldLines(receipt) {
    return receipt.lines.filter((line) => Number(line.excess) > 0 && line.excess_status === "waiting").length;
  },

  receiptListHref() {
    const { menu, tab } = Router.context || {};
    const target = ["pending", "history", "receipts"].includes(tab?.key) ? tab :
      menu?.tabs.find((entry) => entry.key === "receipts");
    return target ? Nav.href(menu.key, target) : "#/receiving?view=receipts";
  },

  nextStep(receipt) {
    if (receipt.status === "reversed") return "Reversed";
    if (receipt.inspection === "pending") return "Quality inspection";
    if (this.heldLines(receipt)) return "Buyer review";
    return "Complete";
  },

  document(receipt) {
    const facts = [
      ["Purchase order", `<a class="doc-no" href="#/purchase-orders/${encodeURIComponent(receipt.po_no)}">${this.esc(receipt.po_no)}</a>`],
      ["Supplier", this.esc(receipt.supplier || "See the purchase order")],
      [Labels.term("location"), this.place(receipt.location, receipt.location_name)],
      ["Received by", this.esc(UI.person(receipt.received_by, receipt.received_by_name))],
      ["Delivery challan", this.esc(receipt.challan || "none")],
      ["Supplier invoice", this.esc(receipt.invoice_ref || "none")],
      ["E-way bill", this.esc(receipt.eway_bill || "none")],
      ["Vehicle", this.esc(receipt.vehicle || "none")],
      ["Source", receipt.source === "platform" ? "ProcureOS" : this.esc(receipt.source)],
      ["External reference", receipt.external_ref ? this.esc(receipt.external_ref) : ""],
      ["Inspected by", receipt.inspected_by ? `${this.esc(receipt.inspected_by_name || receipt.inspected_by)}${receipt.inspected_at ? ` · ${UI.date(receipt.inspected_at)}` : ""}` : ""],
    ];
    const header = UI.objectHeader({
      title: receipt.supplier || "Goods receipt", number: receipt.id, status: statusBadge(receipt.status),
      facets: [["Owner", this.esc(UI.person(receipt.received_by, receipt.received_by_name))],
        ["Next step", this.nextStep(receipt)], ["Received", UI.date(receipt.received_at)],
        ["Inspection", this.esc(this.INSPECTION[receipt.inspection] || "—")], facts[0]],
      actions: receipt.can_inspect ? '<button type="button" class="btn btn-primary" id="inspectBtn">Record inspection</button>' : "",
    });
    return `<div>${Master.recordBack(this.receiptListHref(), "Goods receipts")}${header}</div>
    <div class="doc-layout">
      <div class="doc-main">
        ${this.reversalMenu(receipt)}
        ${receipt.remarks ? UI.callout("info", "Receipt remarks", `<p>${this.esc(receipt.remarks)}</p>`) : ""}
        <section class="card" id="receivedLines">
          <div class="card-head"><h2 class="card-title">Received lines</h2></div>
          ${this.detailLines(receipt)}
        </section>
        <div data-autopilot-activity></div>
        <div id="receiptHolds"></div>
        ${receipt.returns.length ? `<section class="card u-mt-3"><div class="card-head"><div><h2 class="card-title">Supplier Returns</h2></div></div>
          <div class="card-body">${receipt.returns.map((row) => `<a class="doc-no" href="#/returns/${encodeURIComponent(row.no)}">${this.esc(row.no)}</a> ${statusBadge(row.status)}${row.dispatched_on ? ` · ${UI.date(row.dispatched_on)}` : ""}`).join("<br>")}</div></section>` : ""}
      </div>
      <div class="doc-side"><section class="card"><div class="card-head"><div><h2 class="card-title">Receipt Facts</h2></div></div><div class="card-body">${UI.facts(facts)}</div></section></div>
    </div>`;
  },

  detailLines(receipt) {
    const editing = receipt.inspection === "pending" && receipt.can_inspect;
    const hasExcess = receipt.lines.some((line) => Number(line.excess) > 0);
    return UI.dataTable({
      label: "Received lines", empty: "No received lines",
      columns: [
        { key: "name", label: "Item" }, { key: "received", label: "Received", numeric: true },
        { key: "accepted", label: "Accepted", numeric: true, sort: !editing },
        { key: "rejected", label: "Rejected", numeric: true, sort: !editing },
        ...(hasExcess ? [{ key: "excess", label: "Excess", numeric: true }] : []),
        { key: "batch", label: "Batch / serials" },
      ],
      rows: receipt.lines.map((line) => ({
        key: line.line_no, values: { ...line, batch: line.batch_no },
        cells: this.detailCells(line, editing),
      })),
    });
  },

  detailCells(line, editing) {
    const serials = line.serials.map((row) => row.serial + " (" + row.status + ")").join(", ");
    const batch = line.batch_no ? [line.batch_no, line.mfg_date && "Made " + UI.date(line.mfg_date),
      line.expiry_date && "Expires " + UI.date(line.expiry_date), line.lot_id && "Lot " + line.lot_id].filter(Boolean).join(" · ") : "—";
    const serialChoices = editing ? line.serials.filter((row) => row.status === "received").map((row) =>
      `<label class="field-label"><input type="checkbox" value="${this.esc(row.serial)}"> ${this.esc(row.serial)}</label>`).join("") : "";
    return {
      name: UI.tableText(line.name) + UI.tableText(line.item_code, "cell-muted doc-no"),
      received: Master.qty(line.received, line.uom),
      accepted: editing ? `<input class="insp-acc" type="number" min="0" step="any" value="${this.esc(formatQty(line.received))}" aria-label="Accepted: ${this.esc(line.name)}">` :
        line.accepted == null ? UI.tableText("Pending", "cell-muted") : this.esc(formatQty(line.accepted)),
      rejected: editing ? `<input class="insp-rej" type="number" min="0" step="any" value="0" aria-label="Rejected: ${this.esc(line.name)}">
        <input class="insp-why" placeholder="Reason" aria-label="Rejection reason: ${this.esc(line.name)}">
        ${serialChoices ? '<div class="insp-serialbox">' + serialChoices + '</div>' : ""}` :
        this.esc(formatQty(line.rejected)) + (line.reason ? UI.tableText(line.reason, "cell-muted") : ""),
      excess: this.esc(formatQty(line.excess || "0")) +
        (line.excess_status ? UI.tableText(this.EXCESS[line.excess_status] || line.excess_status.replace(/_/g, " "), "cell-muted") : ""),
      batch: UI.tableText(batch) + (serials ? UI.tableText(serials, "cell-muted") : ""),
    };
  },

  reversalMenu(receipt) {
    const menu = receipt.can_reverse ? `<details class="suite-overflow">
      <summary class="btn btn-sm">More actions</summary><div class="suite-overflow-body">
        <label class="field">Reason for reversal<input id="revReason" autocomplete="off"></label>
        <span class="cell-muted">Correction window · ${UI.date(receipt.window_end)}</span>
        <button type="button" class="btn btn-danger" id="reverseBtn">${receipt.reverse_by === "proposal" ? "Propose reversal" : "Reverse receipt"}</button>
      </div></details>` : "";
    const reversal = receipt.status === "reversed" ? UI.facts([
      ["Reversed", UI.date(receipt.reversed_on)], ["Reason", this.esc(receipt.reversal_reason || "—")],
    ]) : "";
    return menu + reversal + '<div id="receiptNote" class="field-error" role="alert"></div>';
  },

  wireDetail(receipt) {
    const inspect = document.getElementById("inspectBtn");
    if (inspect) {
      inspect.addEventListener("click", async () => {
        const lines = [...document.querySelectorAll("#receivedLines tr[data-row-key]")].map((row) => ({
          line_no: Number(row.dataset.rowKey),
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
