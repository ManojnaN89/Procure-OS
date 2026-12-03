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

  qty(value, unit) {
    return this.esc(unit ? UI.quantity(value, unit, 4) : formatQty(value, " ", 4));
  },

  tolerance(line) {
    return line.tolerance_pct == null ? "" : `${this.qty(line.tolerance_pct)}%`;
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

  /** `#/receiving/<order>` (or `#/goods-receipt/inbound/<order>`): the order's receipt form as a full page. */
  async renderForOrder(container, poNo) {
    const turn = Router.turn;
    container.innerHTML = `<div data-receive-page>${UI.loadingState(4, "Loading the order…")}</div>`;
    this.places = await Master.placeNames().catch(() => this.places);
    if (Router.turn !== turn) return;
    await this.openOrder(poNo, container.querySelector("[data-receive-page]"));
  },

  /** The receive page of an order, inside the menu the person is working in. */
  receiveHref(poNo) {
    const menu = Router.context?.menu;
    const tab = menu?.tabs.find((entry) => entry.key === "inbound" && entry.route === "receiving");
    return tab ? Nav.href(menu.key, tab, encodeURIComponent(poNo)) : "#/receiving/" + encodeURIComponent(poNo);
  },

  inboundListHref() {
    const menu = Router.context?.menu;
    const tab = menu?.tabs.find((entry) => entry.key === "inbound" && entry.route === "receiving");
    return tab ? Nav.href(menu.key, tab) : "#/goods-receipt/inbound";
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

  orderHref(no) {
    return Auth.can("po.create", "po.approve", "po.send", "grn.create", "invoice.view")
      ? "#/purchase-orders/" + encodeURIComponent(no) : "";
  },

  inboundItems(order) {
    return UI.dataTable({
      label: "Expected items", empty: "No items awaiting receipt", open: true,
      columns: [{ key: "item", label: "Item" }, { key: "ordered", label: "Ordered", numeric: true },
        { key: "received", label: "Received", numeric: true }, { key: "due", label: "Due" }],
      rows: order.lines.map((line) => ({
        key: line.line_no, values: { ...line, item: line.name },
        cells: { item: UI.recordButton(line.name, line.item_code), ordered: this.qty(line.ordered, line.uom),
          received: this.qty(line.received, line.uom), due: UI.date(line.due) },
      })),
    });
  },

  dispatchFor(order, line) {
    return (order.dispatches || []).find((note) => note.lines?.some((item) => item.line_no === line.line_no));
  },

  dispatchActivity(order) {
    return (order.dispatches || []).slice(0, 3).reverse().map((note) => ({
      title: "Supplier dispatched goods", date: note.shipped_on,
        detail: [order.supplier, note.lr_no, note.vehicle, note.expected_on && `Expected ${UI.date(note.expected_on)}`].filter(Boolean).join(" · "),
    }));
  },

  paintInbound(container, wrap, orders) {
    const lines = orders.flatMap((order) => order.lines.map((line) => ({ order, line })));
    lines.sort((a, b) => (a.line.due || "9999-12-31").localeCompare(b.line.due || "9999-12-31"));
    const today = businessToday();
    const through = businessDate(7);
    const views = [
      ["all", "Open", () => true], ["late", "Late", ({ line }) => line.late],
      ["today", "Due today", ({ line }) => line.due === today],
      ["week", "Next 7 days", ({ line }) => line.due && line.due > today && line.due <= through],
      ["dispatch", "Dispatched", ({ order, line }) => this.dispatchFor(order, line)],
    ];
    const counts = views.map(([key, label, matches]) => ({ key, label, count: lines.filter(matches).length, active: key === "all" }));
    wrap.innerHTML = `<div class="filter-bar c3-worklist-filters">${UI.filterChips({ label: "Delivery status", items: counts })}
        <a class="btn btn-sm" href="#/goods-receipt/receipts">Goods receipts</a></div><div data-inbound-results></div>`;
    const results = wrap.querySelector("[data-inbound-results]");
    const draw = (key) => this.paintInboundRows(container, results, lines.filter(views.find(([name]) => name === key)[2]));
    UI.bindFilterChips(wrap, draw);
    draw("all");
  },

  paintInboundRows(container, wrap, lines) {
    const canReceive = Auth.can("grn.create");
    wrap.innerHTML = UI.dataTable({
        label: "Inbound deliveries", open: true, empty: "Nothing to receive",
        columns: [
          { key: "supplier", label: "Supplier and item" }, { key: "order", label: "Purchase order" },
          { key: "dispatch", label: "Dispatch note" }, { key: "due", label: "Due" },
          { key: "status", label: "Status" },
        ],
        rows: lines.map(({ order, line }, index) => {
          const open = (Number(line.ordered) - Number(line.received)).toFixed(4);
          const dispatch = this.dispatchFor(order, line);
          const status = line.late ? "Overdue" : dispatch ? "Dispatched" : "Awaiting receipt";
          return {
            key: index, values: { order: order.id, supplier: order.supplier, open, due: line.due || "", status },
            cells: {
              order: UI.documentNumber(order.id),
              supplier: UI.recordButton(order.supplier) + `<div class="cell-muted">${this.esc(Master.name(line.name, line.item_code, "Item"))} · ${this.qty(open, line.uom)}</div>`,
              dispatch: dispatch ? UI.tableText(dispatch.lr_no || "Dispatch recorded") +
                (dispatch.expected_on ? UI.tableText(`Expected ${UI.date(dispatch.expected_on)}`, "cell-muted") : "") : "—",
              due: UI.date(line.due), status: UI.statusChip(status, line.late ? "waiting" : "info"),
            },
          };
        }),
      });
    UI.bindTable(wrap, { onOpen: (key, opener) => {
      const { order, line } = lines[Number(key)];
      // a row opens its full page: the receive page for the store, the order for anyone else who may read it
      const page = canReceive ? this.receiveHref(order.id) : this.orderHref(order.id);
      if (page) {
        window.location.hash = page;
        return;
      }
      const dispatch = this.dispatchFor(order, line);
      const activity = this.dispatchActivity(order);
      const canReadActivity = Auth.can("po.create", "po.send", "invoice.view", "audit.view");
      const panel = this.openPreview(container, opener, {
        id: "inbound-preview", title: order.supplier, number: order.id, href: this.orderHref(order.id),
        status: UI.statusChip(line.late ? "Overdue" : dispatch ? "Dispatched" : "Awaiting receipt", line.late ? "waiting" : "info"),
        owner: "Store team", nextStep: order.next_step || "Receive goods",
        facets: [[Labels.term("location"), this.place(order.ship_to, order.ship_to_name)], ["Due", UI.date(line.due)],
          ["Vehicle", this.esc(dispatch?.vehicle || "")], ["Dispatch reference", this.esc(dispatch?.lr_no || "")],
          ["Tolerance", this.tolerance(line)]],
        items: `<div data-inbound-items>${this.inboundItems(order)}</div><div data-inbound-item></div>`,
        activity: canReadActivity ? undefined : activity,
        body: canReadActivity ? '<div data-record-activity></div>' : "",
      });
      void UI.activity(panel.querySelector("[data-record-activity]"), { type: "po", id: order.id,
        milestones: activity.length ? UI.timeline(activity) : "" });
      UI.bindTable(panel.querySelector("[data-inbound-items]"), { onOpen: (no) => {
        const item = order.lines.find((entry) => String(entry.line_no) === no);
        panel.querySelector("[data-inbound-item]").innerHTML = UI.formSection(item.name, UI.facts([
          ["Ordered", this.qty(item.ordered, item.uom)], ["Previously received", this.qty(item.received, item.uom)],
          ["Due", UI.date(item.due)], ["Batch tracking", item.batch_controlled ? "Required" : "Optional"],
          ["Serial numbers", item.serialised ? "Required" : "Optional"],
        ]));
      } });
    } });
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
    const today = businessToday();
    const day = new Date(today).getUTCDay();
    const weekStart = businessDate(-((day + 6) % 7));
    const thisWeek = (row) => {
      const received = UI.filterDate(UI.date(row.received_at));
      return received && received >= weekStart && received <= today;
    };
    const views = [
      ["all", "All", () => true], ["week", "This week", thisWeek],
      ["rejections", "Inspection rejections", (row) => row.inspection === "failed"],
    ];
    let active = "all";
    let filter = {};
    wrap.innerHTML = (inspection ? "" : UI.filterChips({ label: "Receipt status", items: views.map(([key, label, matches]) => ({
      key, label, count: rows.filter(matches).length, active: key === active,
    })) })) + '<form class="filter-bar c3-worklist-filters" aria-label="Receipt filters">' + search +
      UI.filterSelect({ label: "Supplier", name: "supplier", options: [["", "All suppliers"], ...suppliers.map((name) => [name, name])], value: "" })
        .replace("<label>", '<label class="field u-m-0">') +
      (mode === "receipts" ? date("start", "From") + date("end", "To") : "") + '</form><div data-receipt-results></div>';
    const form = wrap.querySelector("form");
    const results = wrap.querySelector("[data-receipt-results]");
    const draw = ({ search = "", supplier = "", start, end } = {}) => {
      const needle = search.trim().toLowerCase();
      const matches = views.find(([key]) => key === active)[2];
      const matched = rows.filter((row) => {
        const date = row.received_at ? UI.filterDate(UI.date(row.received_at)) : "";
        return matches(row) && (!supplier || supplier === row.supplier) && (!start || date >= start) && (!end || date <= end) &&
          (!needle || [row.id, row.po_no, row.supplier, row.location, row.location_name, this.places?.get(row.location)].some((value) => String(value || "").toLowerCase().includes(needle)));
      });
      results.innerHTML = UI.dataTable({
        label: title, open: true,
        empty: rows.length ? "No matching receipts" : pending ? "No inspections pending" : inspection ? "No completed inspections" : "No goods receipts",
        columns: [
          { key: "receipt", label: "Receipt and supplier" }, { key: "order", label: "Purchase order" },
          { key: "received", label: "Received" },
          ...(inspection ? [{ key: "lines", label: "Lines", numeric: true }] : []),
          { key: "quality", label: "Inspection", width: 156 }, { key: "status", label: "Status", width: 96 },
          ...(pending ? [{ key: "actions", label: "", sort: false }] : []),
        ],
        rows: matched.map((row) => ({
          key: row.id, values: { receipt: row.id, order: row.po_no, received: row.received_at, lines: row.lines },
          cells: {
            receipt: `<button type="button" class="suite-record" data-row-open>${UI.documentNumber(row.id)}</button>` +
              UI.tableText(row.supplier, "cell-muted"),
            order: UI.documentNumber(row.po_no, { href: this.orderHref(row.po_no) }),
            received: UI.date(row.received_at), lines: this.esc(row.lines ?? "—"),
            quality: UI.tableText(this.INSPECTION[row.inspection] || "—"), status: statusBadge(row.status),
            actions: Auth.can("grn.inspect") ? '<button type="button" class="btn btn-sm" data-row-open>Inspect</button>' : "",
          },
        })),
      });
      // a receipt opens as its full page, where the inspection is recorded
      UI.bindTable(results, { onOpen: (id) => { if (byId.has(id)) window.location.hash = this.recordHref(id, mode); } });
    };
    draw();
    UI.bindFilterChips(wrap, (key) => { active = key; draw(filter); });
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
      onChange: (values) => { filter = values; draw(filter); },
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
    const host = container.querySelector("[data-receipt-panel]") || container;
    return UI.openPreview(host, options, { opener });
  },

  async previewReceipt(container, row, opener, mode, onUpdate) {
    if (!row) return;
    const options = {
      id: "receipt-preview", title: row.supplier || "Goods receipt", number: row.id,
      status: statusBadge(row.status), href: this.recordHref(row.id, mode),
      items: UI.skeletonRows(3, "Loading receipt"),
    };
    const panel = this.openPreview(container, opener, options);
    const refresh = async (updated = false) => {
      try {
        const receipt = await API.getJSON("/api/receipts/" + encodeURIComponent(row.id));
        if (!panel.isConnected) return;
        const receivedBy = UI.person(receipt.received_by, receipt.received_by_name);
        const inspection = mode === "pending" || mode === "history";
        UI.refreshPanel(panel, { ...options, title: inspection ? receipt.lines[0]?.name || "Quality inspection" : options.title,
          status: this.receiptStatus(receipt),
          owner: receipt.next_owner, nextStep: receipt.next_step,
          facets: [["Purchase order", UI.documentNumber(receipt.po_no, { href: this.orderHref(receipt.po_no) })],
            ["Received", UI.dateTime(receipt.received_at)], [Labels.term("location"), this.place(receipt.location, receipt.location_name)],
            ["Supplier", this.esc(receipt.supplier || "")], ["Received by", this.esc(receivedBy)],
            ["Delivery challan", this.esc(receipt.challan || "")], ["Vehicle", this.esc(receipt.vehicle || "")],
            ...(inspection ? [
              ["Lot", receipt.lines.map((line) => [this.qty(line.received, line.uom), this.esc(line.batch_no)].filter(Boolean).join(" · ")).join("<br>")],
              ["Sample", "No data yet"],
            ] : [])],
          items: `<div id="receivedLines">${this.detailLines(receipt)}</div><div data-receipt-item></div>` +
            (inspection ? this.inspectionEvidence(receipt) : ""),
          insight: this.receiptInsight(receipt),
          body: this.reversalFields(receipt) + '<div data-record-activity></div>', footer: this.receiptActions(receipt),
        });
        void UI.activity(panel.querySelector("[data-record-activity]"), { type: "goods_receipt", id: receipt.id, fallback: this.receiptActivity(receipt) });
        this.wireReceiptItems(panel, receipt);
        this.wireDetail(receipt, panel, () => refresh(true));
        if (updated) {
          if (onUpdate) {
            onUpdate(receipt);
            return;
          }
          const wrap = container.querySelector("#receiptsWrap");
          const rows = await API.getJSON("/api/receipts").catch(() => null);
          if (wrap?.isConnected && rows) this.paintReceipts(container, wrap, rows, mode);
          if (wrap?.isConnected && !rows) UI.toast("Receipt updated. Reload to refresh the list.", "info");
        }
      } catch (error) {
        if (panel.isConnected) panel.querySelector(".suite-side-body").innerHTML = error.status === 403 ? UI.noAccess({ what: "receipt", error })
          : UI.errorState({ title: "Receipt details could not load", text: error.detail });
      }
    };
    await refresh();
  },

  receiptStatus(receipt) {
    return receipt.status === "posted" && receipt.inspection === "pending"
      ? UI.statusChip("Waiting for inspection", "waiting") : statusBadge(receipt.status);
  },

  /**
   * The receive page of one order: every line with what was ordered, received so far and still to come, the quantity
   * received now (filled in with what is still to come), the delivery references and one Post receipt button.
   */
  async openOrder(poNo, editor) {
    if (!editor || !Auth.can("grn.create")) return;
    const turn = this.receivingTurn = (this.receivingTurn || 0) + 1;
    const stillHere = () => editor.isConnected && turn === this.receivingTurn;
    const back = Master.recordBack(this.inboundListHref(), "Inbound deliveries");
    const fail = (html) => { editor.innerHTML = back + html; };
    let order;
    try {
      order = (await API.getJSON("/api/receiving/waiting")).find((row) => row.id === poNo);
    } catch (error) {
      if (stillHere()) fail(error?.status === 403 ? UI.noAccess({ what: "receiving", error })
        : UI.errorState({ title: "Order unavailable", text: error?.detail || "Reload to try again." }));
      return;
    }
    if (!stillHere()) return;
    if (!order) {
      fail(UI.emptyState({ title: `Nothing is left to receive on ${poNo}`, compact: true }));
      return;
    }
    const dispatch = order.dispatches?.[0];
    const late = order.lines.some((line) => line.late);
    const tolerances = [...new Set(order.lines.map((line) => this.tolerance(line)).filter(Boolean))];
    const header = UI.objectHeader({
      title: `Receive goods · ${order.supplier}`, number: poNo,
      status: UI.statusChip(late ? "Overdue" : dispatch ? "Dispatched" : "Awaiting receipt", late ? "waiting" : "info"),
      owner: Auth.me?.display_name || "Store team", nextStep: "Enter what arrived and post the receipt",
      facets: [["Ship to", this.place(order.ship_to, order.ship_to_name)],
        ["Dispatch reference", this.esc(dispatch?.lr_no || "")], ["Expected", dispatch?.expected_on ? UI.date(dispatch.expected_on) : ""],
        ["Tolerance", tolerances.length > 1 ? "Varies by item" : tolerances[0] || ""]],
      actions: this.orderHref(poNo) ? `<a class="btn" href="${this.orderHref(poNo)}">Open purchase order</a>` : "",
    });
    const form = "receipt-entry";
    const lines = `<div class="table-wrap suite-receive-lines"><table class="data-table" aria-label="Items to receive">
      <thead><tr><th>Item</th><th class="num">Ordered</th><th class="num">Received so far</th><th class="num">Still to come</th>
        <th class="num">Received now</th><th class="num">Rejected</th></tr></thead>
      <tbody>${order.lines.map((line) => this.receiveLine(line)).join("")}</tbody>
    </table></div>`;
    const references = `<div class="form-grid">
      <label>Delivery challan<input class="recv-challan" autocomplete="off"></label>
      <label>Vehicle number<input class="recv-vehicle" autocomplete="off" value="${this.esc(dispatch?.vehicle || "")}"></label>
      <label>E-way bill<input class="recv-eway" autocomplete="off"></label>
      <label>Supplier invoice<input class="recv-invoice" autocomplete="off" value="${this.esc(dispatch?.invoice_no || "")}"></label>
      <label>Remarks<input class="recv-remarks" autocomplete="off"></label>
    </div>`;
    const activity = this.dispatchActivity(order);
    editor.innerHTML = `<div>${back}${header}</div>
      <div class="doc-layout" id="recv-${this.esc(poNo)}">
        <div class="doc-main"><form id="${form}" class="suite-receive" novalidate data-receive-entry>
          ${UI.card({ title: "Items received", body: lines })}
          ${UI.card({ title: "Delivery references", body: references })}
          <div class="recv-note field-error" role="alert"></div>
          ${UI.formActions({
            primary: `<button class="btn btn-primary recv-send" id="recvPost" type="submit">Post receipt</button>`,
            secondary: `<button class="btn" type="button" data-save-receipt>Save draft</button>
              <a class="btn" href="${this.inboundListHref()}">Cancel</a>`,
          })}
        </form></div>
        <aside class="doc-side"><div data-record-activity></div></aside>
      </div>`;
    const page = editor.querySelector(`[id="recv-${CSS.escape(poNo)}"]`);
    void UI.activity(page.querySelector("[data-record-activity]"), { type: "po", id: poNo, view: "storekeeper",
      milestones: activity.length ? `<div data-receipt-activity>${UI.timeline(activity)}</div>` : "",
      fallback: order.acknowledged_at ? [
        { title: "Supplier acknowledged the order", detail: order.supplier, date: order.acknowledged_at },
      ] : [] });
    const entry = page.querySelector("form");
    const rows = [...entry.querySelectorAll("tr[data-line]")];
    const setSerials = (input) => {
      const row = input.closest("tr");
      const chosen = new Set([...row.querySelectorAll(".recv-serialbox input:checked")].map((control) => control.value));
      const serials = input.value.split(/[,\n]/).map((value) => value.trim()).filter(Boolean);
      row.querySelector(".recv-serialbox").innerHTML = serials.length
        ? `<span class="field-label">Serials rejected</span>${serials.map((serial) => `<label class="field-label"><input type="checkbox" value="${this.esc(serial)}"${chosen.has(serial) ? " checked" : ""}> ${this.esc(serial)}</label>`).join("")}`
        : "";
    };
    this.restoreDraft(page, order, setSerials);
    rows.forEach((row) => this.liveLine(row));
    entry.addEventListener("input", (event) => {
      const input = event.target;
      if (input.matches(".recv-serials")) setSerials(input);
      const row = input.closest("tr[data-line]");
      if (row) this.liveLine(row);
      if (input.matches(".recv-rej") && Number(input.value) > 0) row.querySelector(".recv-rejection").open = true;
      if (input.hasAttribute("aria-invalid") && row) this.validateLine(row);
      this.saveDraft(page, order);
    });
    entry.addEventListener("change", () => this.saveDraft(page, order));
    entry.addEventListener("focusout", (event) => {
      const row = event.target.closest("tr[data-line]");
      if (row) this.validateLine(row, event.target);
    });
    entry.addEventListener("submit", async (event) => {
      event.preventDefault();
      const invalid = rows.map((row) => this.validateLine(row)).find(Boolean);
      if (invalid) {
        const details = invalid.closest("details");
        if (details) details.open = true;
        invalid.focus();
        return;
      }
      const summary = this.review(poNo);
      if (!summary) return;
      if (!await UI.confirmAction({ title: `Post the receipt for ${poNo}?`, message: summary, confirmLabel: "Post receipt" })) return;
      await this.send(poNo);
    });
    page.querySelector("[data-save-receipt]").onclick = () => {
      if (this.saveDraft(page, order)) UI.actionToast({ number: poNo, outcome: "receipt draft saved",
        next: { message: "Resume it under Inbound deliveries" }, href: this.receiveHref(poNo) });
      else page.querySelector(".recv-note").textContent = "Draft storage is unavailable.";
    };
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
    const qtyErrors = [
      (!only || only === arrived) && quantityError(arrived, { unit: row.dataset.uom, maxMessage: row.dataset.limitMessage, optional: true }) && arrived,
      (!only || only === rejected) && quantityError(rejected, { unit: row.dataset.uom, optional: true }) && rejected,
    ].filter(Boolean);
    const fields = [
      [rejected, Number(rejected.value) > Number(arrived.value) ? "Rejected cannot exceed arrived." : ""],
      [reason, receiving && Number(rejected.value) > 0 && !reason.value.trim() ? "Enter a rejection reason." : ""],
      [batch, needsBatch && !batch?.value.trim() ? "Enter a batch number." : ""],
      [mfg, receiving && mfg?.value.trim() && !UI.filterDate(mfg.value) ? "Use a date like 1 Dec 2026." : ""],
      [expiry, needsBatch && !expiry?.value.trim() ? "Enter an expiry date." :
        receiving && expiry?.value.trim() && !UI.filterDate(expiry.value) ? "Use a date like 1 Dec 2026." : ""],
    ].filter(([input]) => input && !qtyErrors.includes(input) && (!only || input === only));
    fields.forEach(([input, message]) => {
      UI.fieldError(input, message);
      if (!message && input.hasAttribute("data-filter-date")) {
        const parsed = UI.filterDate(input.value);
        if (parsed) input.value = UI.filterDateText(parsed);
      }
    });
    return qtyErrors[0] || fields.find(([, message]) => message)?.[0];
  },

  draftKey(no) {
    const { tenant, user_id: userId } = Auth.me || {};
    return tenant && userId != null ? `procureos:receipt:${JSON.stringify([tenant, userId, no])}` : "";
  },

  draftBasis(order) {
    return JSON.stringify([order.version, order.lines.map((line) => [
      line.line_no, line.item_code, line.ordered, line.received, line.max_receivable, line.serialised, this.isBatchControlled(line),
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

  receiveLine(line) {
    // filled in with what is still to come; the store changes it to what really arrived
    const remaining = Number(line.still_due) > 0 ? line.still_due : "";
    const whole = line.whole_quantity || line.serialised;
    const step = whole ? "1" : "0.0001";
    const capped = Number(line.max_quantity) < Number(line.max_receivable);
    const maximum = capped ? line.max_quantity : line.max_receivable;
    const batchControlled = this.isBatchControlled(line);
    const batch = `<details class="u-mt-2"${batchControlled ? " open" : ""}><summary>${batchControlled ? "Batch and expiry (needed for this item)" : "Batch and expiry (when the item needs it)"}</summary>
      <div class="form-grid u-mt-2">
        <label class="field">Batch number<input class="recv-batch" autocomplete="off"${batchControlled ? " required" : ""}></label>
        ${this.dateField("Manufactured on", "recv-mfg")}
        ${this.dateField("Expiry date", "recv-expiry", batchControlled)}
      </div>
      <details class="more"><summary>Batch entry rules</summary><div class="cell-muted">${batchControlled
        ? "Give the batch number and expiry date for this batch-controlled item."
        : "Fill these only when the item is batch-controlled."} Dates are checked when you post.</div></details>
      ${batchControlled ? this.certificateNote(line) : ""}
    </details>`;
    return `<tr data-line="${this.esc(line.line_no)}" data-name="${this.esc(Master.name(line.name, line.item_code, "Item"))}"${batchControlled ? ' data-batch-controlled="true"' : ""}
        data-uom="${this.esc(line.uom)}" data-ordered="${this.esc(line.ordered)}"
        data-received="${this.esc(line.received)}" data-limit-message="${this.esc(capped ? "" : line.receipt_limit_message || "")}">
      <td>${UI.tableText(Master.name(line.name, line.item_code, "Item"))}${line.item_code ? UI.tableText(line.item_code, "cell-muted doc-no") : ""}
        ${line.due ? `<div class="cell-muted">Due ${UI.date(line.due)} (${line.due_source === "promised" ? "promised" : "needed"})${line.late ? " · late" : ""}</div>` : ""}
        ${line.serialised ? `<label class="field u-mt-2">Serial numbers<input class="recv-serials" autocomplete="off" placeholder="One per unit, separated by commas"></label>` : ""}${batchControlled || !line.serialised ? batch : ""}
      </td>
      <td class="num" data-label="Ordered">${this.qty(line.ordered, line.uom)}${this.tolerance(line) ? UI.tableText("Tolerance " + this.tolerance(line), "cell-muted") : ""}</td>
      <td class="num" data-label="Received so far">${this.qty(line.received, line.uom)}</td>
      <td class="num" data-label="Still to come">${line.still_due == null ? "—" : this.qty(line.still_due, line.uom)}</td>
      <td data-label="Received now"><input class="recv-qty u-w-input-sm" type="number" inputmode="decimal" min="0" step="${step}" max="${this.esc(maximum ?? "")}" value="${remaining === "" ? "" : this.esc(formatQty(remaining))}" placeholder="0" aria-label="Received now: ${this.esc(line.name)}">
        ${line.max_receivable == null ? "" : `<div class="help">Up to ${this.qty(maximum, line.uom)}</div>`}
        <div class="help recv-live" aria-live="polite"></div>
      </td>
      <td data-label="Rejected"><input class="recv-rej u-w-input-sm" type="number" inputmode="decimal" min="0" step="${step}" value="0" aria-label="Rejected: ${this.esc(line.name)}">
        <details class="recv-rejection"><summary>Rejection</summary>
          <label class="field">Reason<input class="recv-why" aria-label="Reason for rejection: ${this.esc(line.name)}"></label>
          ${line.serialised ? '<div class="recv-serialbox"></div>' : ""}
          <div class="cell-muted">Photo · No data yet</div>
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
    note.textContent = arrived <= 0 ? "Not received now" : Number(rejected) > 0 ? `${UI.quantity(rejected, row.dataset.uom, 4)} rejected` : "";
  },

  /** What the person is about to post, in plain words, for the confirmation; "" when something is missing. */
  review(poNo) {
    const box = document.getElementById(`recv-${poNo}`);
    if (!box) return "";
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
      note.textContent = `Enter a rejection reason for item ${unexplained.dataset.line}.`;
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
      return `${row.dataset.name}: ${UI.quantity(arrived, row.dataset.uom, 4)} received${
        Number(rejected) > 0 ? `, ${UI.quantity(rejected, row.dataset.uom, 4)} rejected` : ""}`;
    });
    const skipped = [...box.querySelectorAll("tr[data-line]")].filter((row) => !rows.includes(row)).map((row) => row.dataset.name);
    const challan = box.querySelector(".recv-challan").value.trim();
    return [lines.join("; ") + ".", skipped.length ? `Not received now: ${skipped.join(", ")}.` : "",
      challan ? `Delivery challan ${challan}.` : ""].filter(Boolean).join(" ");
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
    }
    if (!result.ok) {
      note.textContent = result.data.detail || "The receipt was not posted.";
      return;
    }
    try { sessionStorage.removeItem(this.draftKey(poNo)); } catch { /* Receipt was already posted. */ }
    const href = this.recordHref(result.data.receipt, "receipts");
    const waiting = result.data.pending_inspection; // the lines waiting for inspection (an empty list when none)
    const message = (Array.isArray(waiting) ? waiting.length : waiting) ? "Waiting for quality inspection" : "Recorded against the purchase order";
    UI.actionToast({ number: result.data.receipt, outcome: "posted", next: { message, documents: [{ no: poNo }, { no: result.data.return_no }] }, href });
    if (box.isConnected) window.location.hash = href;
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
    this.wireReceiptItems(container, receipt);
    this.wireDetail(receipt);
    this.wireInspection(container, receipt);
    AutopilotUI.mountRecord(container, "receipt", receipt.id, { headingEvidence: false });
    void UI.activity(container.querySelector("[data-record-activity]"), { type: "goods_receipt", id: receipt.id, fallback: this.receiptActivity(receipt) });
    if (Auth.can("stock.view")) this.mountHolds(container, receipt);
  },

  receiptListHref() {
    const { menu, tab } = Router.context || {};
    const target = ["pending", "history", "receipts"].includes(tab?.key) ? tab :
      menu?.tabs.find((entry) => entry.key === "receipts");
    return target ? Nav.href(menu.key, target) : "#/receiving?view=receipts";
  },

  receiptInsight(receipt) {
    if (receipt.status === "reversed") return "";
    const pending = receipt.inspection === "pending";
    const excess = receipt.lines.filter((line) => Number(line.excess) > 0 && line.excess_status === "waiting");
    if (!pending && !excess.length) return "";
    const entries = pending ? receipt.lines.filter((line) => line.accepted == null) : excess;
    return UI.insight({
      summary: pending ? "Received goods are held for quality inspection." : "The buyer reviews quantities above the order.",
      details: UI.facts([
        ...entries.map((line) => [line.name, this.qty(pending ? line.received : line.excess, line.uom)]),
        ["Triggered by", this.esc(UI.person(receipt.received_by, receipt.received_by_name, "Goods receipt"))],
        ["Received", UI.date(receipt.received_at)],
      ]),
    });
  },

  receiptActivity(receipt) {
    return [
      { title: "Goods received", detail: UI.person(receipt.received_by, receipt.received_by_name), date: receipt.received_at },
      ...(receipt.inspected_at ? [{ title: "Inspection recorded", detail: receipt.inspected_by_name, date: receipt.inspected_at }] : []),
      ...(receipt.reversed_on ? [{ title: "Receipt reversed", detail: receipt.reversal_reason, date: receipt.reversed_on }] : []),
    ];
  },

  inspectionEvidence(receipt) {
    return UI.formSection("Checks", UI.dataTable({
      label: "Inspection checks", empty: "No data yet",
      columns: ["Check", "Spec", "Measured", "Result"].map((label) => ({ key: label.toLowerCase(), label, sort: false })),
      rows: [],
    })) + UI.formSection("Photos", UI.recordEmpty("No data yet")) +
      (receipt.inspection === "pending" ? "" : UI.formSection("AI insight", UI.recordEmpty("No data yet")));
  },

  document(receipt) {
    const facts = [
      ["Purchase order", UI.documentNumber(receipt.po_no, { href: this.orderHref(receipt.po_no) })],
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
      title: receipt.supplier || "Goods receipt", number: receipt.id, status: this.receiptStatus(receipt),
      owner: receipt.next_owner, nextStep: receipt.next_step,
      facets: [["Received", UI.dateTime(receipt.received_at)],
        ["Inspection", this.esc(this.INSPECTION[receipt.inspection] || "—")], facts[0], facts[2], facts[3], facts[4]],
      actions: (receipt.can_inspect ? '<button type="button" class="btn btn-primary" id="inspectNow">Inspect now</button>' : "") +
        (receipt.can_reverse ? `<button type="button" class="btn" id="reverseBtn">${receipt.reverse_by === "proposal" ? "Propose reversal" : "Reverse receipt"}</button>` : ""),
    });
    return `<div>${Master.recordBack(this.receiptListHref(), "Goods receipts")}${header}</div>
    <div class="doc-layout">
      <div class="doc-main">
        ${this.inspectionState(receipt)}
        ${this.reversalFields(receipt)}
        ${receipt.remarks ? `<details class="card"><summary class="card-head">Receipt remarks</summary><div class="card-body">${this.esc(receipt.remarks)}</div></details>` : ""}
        <section class="card" id="receivedLines">
          <div class="card-head"><h2 class="card-title">Items</h2></div>
          ${this.detailLines(receipt, false)}
          <div data-receipt-item></div>
        </section>
        <div id="receiptHolds"></div>
      </div>
      <div class="doc-side">
        ${this.receiptInsight(receipt)}
        <div data-record-activity></div><div data-autopilot-activity></div>
        ${receipt.returns.length && Auth.can("grn.create", "stock.quality", "grn.inspect", "po.create") ? `<section class="card u-mt-3"><div class="card-head"><div><h2 class="card-title">Supplier Returns</h2></div></div>
          <div class="card-body">${receipt.returns.map((row) => `${UI.documentNumber(row.no, { href: "#/returns/" + encodeURIComponent(row.no) })} ${statusBadge(row.status)}${row.dispatched_on ? ` · ${UI.date(row.dispatched_on)}` : ""}`).join("<br>")}</div></section>` : ""}
        <details class="card"><summary class="card-head">Receipt details</summary><div class="card-body">${UI.facts(facts)}</div></details>
      </div>
    </div>`;
  },

  detailLines(receipt, editable = true) {
    const editing = editable && receipt.inspection === "pending" && receipt.can_inspect;
    const hasExcess = receipt.lines.some((line) => Number(line.excess) > 0);
    return UI.dataTable({
      label: "Received items", empty: "No received items", open: true,
      columns: [
        { key: "name", label: "Item" }, { key: "received", label: "Received", numeric: true },
        { key: "accepted", label: "Accepted", numeric: true, sort: !editing },
        { key: "rejected", label: "Rejected", numeric: true, sort: !editing },
        ...(hasExcess ? [{ key: "excess", label: "Excess", numeric: true }] : []),
        { key: "batch", label: "Batch / serials" },
        ...(editing ? [{ key: "decision", label: "", sort: false }] : []),
      ],
      rows: receipt.lines.map((line) => ({
        key: line.line_no, values: { ...line, batch: line.batch_no },
        cells: this.detailCells(line, editing && line.accepted == null),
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
      name: UI.recordButton(line.name, line.item_code),
      received: this.qty(line.received, line.uom),
      accepted: editing ? `<input class="insp-acc" type="number" min="0" step="${line.whole_quantity ? "1" : "0.0001"}" value="${this.esc(formatQty(line.received))}" aria-label="Accepted: ${this.esc(line.name)}">` :
        line.accepted == null ? UI.tableText("Pending", "cell-muted") : this.qty(line.accepted, line.uom),
      rejected: editing ? `<input class="insp-rej" type="number" min="0" step="${line.whole_quantity ? "1" : "0.0001"}" value="0" aria-label="Rejected: ${this.esc(line.name)}">
        <input class="insp-why" placeholder="Reason" aria-label="Rejection reason: ${this.esc(line.name)}">
        ${serialChoices ? '<div class="insp-serialbox">' + serialChoices + '</div>' : ""}` :
        this.qty(line.rejected, line.uom) + (line.reason ? UI.tableText(line.reason, "cell-muted") : ""),
      excess: this.qty(line.excess || "0", line.uom) +
        (line.excess_status ? UI.tableText(this.EXCESS[line.excess_status] || line.excess_status.replace(/_/g, " "), "cell-muted") : ""),
      batch: UI.tableText(batch) + (serials ? UI.tableText(serials, "cell-muted") : ""),
      decision: editing ? `<button type="button" class="btn btn-sm" data-row-open aria-label="Decide ${this.esc(line.name)}">Decide</button>` : "",
    };
  },

  wireReceiptItems(root, receipt) {
    UI.bindTable(root.querySelector("#receivedLines"), { onOpen: (key, opener) => {
      const line = receipt.lines.find((entry) => String(entry.line_no) === key);
      const detail = root.querySelector("[data-receipt-item]");
      const editing = receipt.inspection === "pending" && receipt.can_inspect && line.accepted == null;
      detail.innerHTML = UI.formSection(line.name, UI.facts([
        ["Purchase order line", this.esc(line.line_no)], ["Received", this.qty(line.received, line.uom)],
        ["Accepted", this.qty(line.accepted, line.uom)], ["Rejected", this.qty(line.rejected, line.uom)],
        ["Batch", this.esc(line.batch_no || "—")], ["Expiry", UI.date(line.expiry_date)],
        ["Rejection reason", this.esc(line.reason || "—")],
      ]) + (editing ? `<div class="btn-row" role="group" aria-label="Inspection decision for this item">
        <button type="button" class="btn btn-sm" data-inspection-choice="accept">Accept all</button>
        <button type="button" class="btn btn-sm" data-inspection-choice="partial">Accept partly</button>
        <button type="button" class="btn btn-sm btn-danger" data-inspection-choice="reject">Reject lot</button>
      </div>` : ""));
      if (!editing) return;
      const tr = opener.closest("tr");
      const accepted = tr.querySelector(".insp-acc");
      const rejected = tr.querySelector(".insp-rej");
      const reason = tr.querySelector(".insp-why");
      detail.querySelectorAll("[data-inspection-choice]").forEach((button) => {
        button.onclick = () => {
          const choice = button.dataset.inspectionChoice;
          if (choice === "partial") { accepted.focus(); return; }
          const reject = choice === "reject";
          accepted.value = reject ? "0" : line.received;
          rejected.value = reject ? line.received : "0";
          tr.querySelectorAll(".insp-serialbox input").forEach((input) => { input.checked = reject; });
          (reject ? reason : accepted).focus();
        };
      });
      detail.scrollIntoView({ block: "nearest" });
    } });
  },

  receiptActions(receipt) {
    return (receipt.can_inspect ? '<button type="button" class="btn btn-primary" id="inspectBtn">Record inspection</button>' : "") +
      (receipt.can_reverse ? `<button type="button" class="btn" id="reverseBtn">${receipt.reverse_by === "proposal" ? "Propose reversal" : "Reverse receipt"}</button>` : "");
  },

  reversalFields(receipt) {
    return (receipt.can_reverse ? `<div id="reversalFields" hidden>
      <label class="field">Reason for reversal<input id="revReason" autocomplete="off"></label>
      <span class="cell-muted">Correction window ends ${UI.date(receipt.window_end)}</span>
    </div>` : "") + '<div id="receiptNote" class="field-error" role="alert"></div>';
  },

  wireDetail(receipt, root = document, refresh = () => this.renderDetail(document.getElementById("appContent"), receipt.id)) {
    const field = (id) => root.querySelector("#" + id);
    const inspect = field("inspectBtn");
    const note = field("receiptNote");
    const href = this.recordHref(receipt.id, "");
    if (inspect) {
      inspect.addEventListener("click", async () => {
        const invalid = [...root.querySelectorAll("#receivedLines .insp-acc, #receivedLines .insp-rej")].find((input) =>
          quantityError(input, { optional: input.classList.contains("insp-rej") }));
        if (invalid) { invalid.focus(); return; }
        const lines = [...root.querySelectorAll("#receivedLines .insp-acc")].map((input) => input.closest("tr")).map((row) => ({
          line_no: Number(row.dataset.rowKey),
          qty_accepted: row.querySelector(".insp-acc").value,
          qty_rejected: row.querySelector(".insp-rej").value || "0",
          reason: row.querySelector(".insp-why").value,
          rejected_serials: [...row.querySelectorAll(".insp-serialbox input:checked")].map((input) => input.value),
        }));
        const rejecting = lines.filter((line) => Number(line.qty_rejected) > 0);
        if (rejecting.some((line) => !line.reason.trim())) {
          note.textContent = "Give the reason for every rejected quantity.";
          return;
        }
        if (rejecting.length && !await UI.confirmAction({
          title: "Record the inspection?", confirmLabel: "Record inspection", danger: true,
          message: `Goods were rejected on ${plural(rejecting.length, "line")}. Rejected goods go to blocked stock.`,
        })) return;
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
          note.textContent = result.data.detail || "The inspection was not recorded.";
          return;
        }
        UI.actionToast({ number: receipt.id, outcome: "inspection recorded", next: { message: rejecting.length ? "Rejected items moved to blocked stock" : "Accepted items released to stock" }, href });
        if (root instanceof HTMLDialogElement) UI.moveToasts(root);
        await refresh();
      });
    }
    const reverse = field("reverseBtn");
    if (reverse) {
      reverse.addEventListener("click", async () => {
        const fields = field("reversalFields");
        if (fields.hidden) {
          fields.hidden = false;
          field("revReason").focus();
          return;
        }
        const reason = field("revReason").value.trim();
        if (!reason) {
          note.textContent = "Enter a reason for the reversal.";
          field("revReason").focus();
          return;
        }
        const ask = receipt.reverse_by === "proposal"
          ? `Ask the purchase manager to reverse all of ${receipt.id} (${plural(receipt.lines.length, "line")})?`
          : `Reverse all of ${receipt.id} (${plural(receipt.lines.length, "line")})? Its goods come off stock.`;
        if (!await UI.confirmAction({
          title: receipt.reverse_by === "proposal" ? "Request a reversal?" : "Reverse this receipt?",
          message: ask, confirmLabel: receipt.reverse_by === "proposal" ? "Request reversal" : "Reverse receipt", danger: true,
        })) return;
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
          note.textContent = result.data.detail || "The receipt was not reversed.";
          return;
        }
        if (result.data.proposal_id) {
          UI.actionToast({ number: receipt.id, outcome: "reversal requested",
            next: { message: "Waiting for purchase manager approval" }, href });
          fields.hidden = true;
          reverse.disabled = true;
          note.textContent = "Reversal requested. Waiting for purchase manager approval.";
          return;
        }
        UI.actionToast({ number: receipt.id, outcome: "reversed", next: { message: "Recorded against the purchase order",
          documents: [{ no: receipt.po_no }] }, href });
        await refresh();
      });
    }
  },

  /**
   * Where the inspection stands on the receipt page: the form for the person who may inspect (opened by Inspect now),
   * the plain reason when segregation of duties stops this person, or what the inspection decided.
   */
  inspectionState(receipt) {
    if (receipt.status !== "posted") return "";
    if (receipt.inspection === "pending") {
      if (receipt.can_inspect) return this.inspectionForm(receipt);
      if (receipt.inspect_blocked) return UI.callout("warning", "Waiting for inspection", this.esc(receipt.inspect_blocked));
      return UI.callout("info", "Waiting for inspection", "The quality team inspects these goods before they go into stock.");
    }
    if (!["passed", "failed"].includes(receipt.inspection)) return "";
    const lines = receipt.lines.filter((line) => line.accepted != null).map((line) => `<li>${this.esc(line.name)}: ${
      this.qty(line.accepted, line.uom)} accepted into stock${Number(line.rejected) > 0
      ? `, ${this.qty(line.rejected, line.uom)} rejected (${this.esc(line.reason || "no reason given")}) and moved to blocked stock` : ""}</li>`).join("");
    const rejected = receipt.inspection === "failed";
    return UI.callout(rejected ? "warning" : "success", rejected ? "Inspection recorded: some goods rejected" : "Inspection recorded: all goods accepted",
      `<ul class="u-list">${lines}</ul>${rejected ? `<div>Rejected goods wait in blocked stock until they are returned to the supplier or scrapped${
        receipt.returns.length ? "; see Supplier Returns" : ""}.</div>` : ""}`);
  },

  inspectionForm(receipt) {
    const rows = receipt.lines.filter((line) => line.accepted == null).map((line) => {
      const step = line.whole_quantity ? "1" : "0.0001";
      const name = this.esc(line.name);
      const serials = line.serials.filter((row) => row.status === "received").map((row) =>
        `<label class="field-label"><input type="checkbox" value="${this.esc(row.serial)}"> ${this.esc(row.serial)}</label>`).join("");
      return `<tr data-insp-line="${this.esc(line.line_no)}" data-received="${this.esc(line.received)}" data-uom="${this.esc(line.uom)}" data-name="${name}">
        <td>${UI.nameAndCode(line.name, line.item_code)}</td>
        <td class="num">${this.qty(line.received, line.uom)}</td>
        <td><input class="insp-acc u-w-input-sm" type="number" inputmode="decimal" min="0" step="${step}" value="${this.esc(formatQty(line.received))}" aria-label="Accepted: ${name}"></td>
        <td><input class="insp-rej u-w-input-sm" type="number" inputmode="decimal" min="0" step="${step}" value="0" aria-label="Rejected: ${name}"></td>
        <td><input class="insp-why" autocomplete="off" placeholder="Needed when rejecting" aria-label="Rejection reason: ${name}">
          ${serials ? `<div class="insp-serialbox"><span class="field-label">Serials rejected</span>${serials}</div>` : ""}</td>
        <td class="insp-check" aria-live="polite"></td>
      </tr>`;
    }).join("");
    return `<section class="card" id="inspectionForm" hidden>
      <div class="card-head"><h2 class="card-title">Quality inspection</h2>
        <span class="card-sub">Accepted and rejected must add up to what was received</span></div>
      <div class="table-wrap"><table class="data-table" aria-label="Inspection">
        <thead><tr><th>Item</th><th class="num">Received</th><th class="num">Accepted</th><th class="num">Rejected</th><th>Reason for rejection</th><th>Check</th></tr></thead>
        <tbody>${rows}</tbody></table></div>
      <div class="card-body"><div id="inspectNote" class="field-error" role="alert"></div>
        ${UI.formActions({
          primary: '<button type="button" class="btn btn-primary" id="inspectConfirm">Confirm inspection</button>',
          secondary: '<button type="button" class="btn" id="inspectCancel">Cancel</button>',
        })}</div>
    </section>`;
  },

  /** Quantities in ten-thousandths, so the add-up check is exact (the server checks it again). */
  units(value) {
    return Math.round(Number(value) * 10000);
  },

  /** Whether a line's accepted and rejected add up to the received quantity, shown as the person types. */
  checkInspectionLine(row) {
    const accepted = row.querySelector(".insp-acc").value;
    const rejected = row.querySelector(".insp-rej").value;
    const ok = accepted !== "" && rejected !== "" && Number(accepted) >= 0 && Number(rejected) >= 0 &&
      this.units(accepted) + this.units(rejected) === this.units(row.dataset.received);
    row.querySelector(".insp-check").innerHTML = ok ? UI.statusChip("Adds up", "done")
      : UI.statusChip(`Must add up to ${UI.quantity(row.dataset.received, row.dataset.uom, 4)}`, "waiting");
    return ok;
  },

  wireInspection(container, receipt) {
    const form = container.querySelector("#inspectionForm");
    const open = container.querySelector("#inspectNow");
    if (!form || !open) return;
    const rows = [...form.querySelectorAll("tr[data-insp-line]")];
    const note = form.querySelector("#inspectNote");
    rows.forEach((row) => this.checkInspectionLine(row));
    open.addEventListener("click", () => {
      form.hidden = false;
      form.scrollIntoView({ block: "start" });
      rows[0]?.querySelector(".insp-acc").focus();
    });
    form.querySelector("#inspectCancel").addEventListener("click", () => {
      form.hidden = true;
      note.textContent = "";
      open.focus();
    });
    form.addEventListener("input", (event) => {
      const row = event.target.closest("tr[data-insp-line]");
      if (!row) return;
      // typing one figure fills in the other, so the line adds up to what was received
      const other = event.target.matches(".insp-acc") ? ".insp-rej" : event.target.matches(".insp-rej") ? ".insp-acc" : "";
      const rest = this.units(row.dataset.received) - this.units(event.target.value);
      if (other && event.target.value !== "" && Number(event.target.value) >= 0 && rest >= 0) {
        row.querySelector(other).value = formatQty(String(rest / 10000));
      }
      this.checkInspectionLine(row);
    });
    const confirm = form.querySelector("#inspectConfirm");
    confirm.addEventListener("click", async () => {
      note.textContent = "";
      const wrong = rows.find((row) => !this.checkInspectionLine(row));
      if (wrong) {
        note.textContent = `${wrong.dataset.name}: accepted and rejected must add up to ${UI.quantity(wrong.dataset.received, wrong.dataset.uom, 4)}.`;
        wrong.querySelector(".insp-acc").focus();
        return;
      }
      const lines = rows.map((row) => ({
        line_no: Number(row.dataset.inspLine),
        qty_accepted: row.querySelector(".insp-acc").value,
        qty_rejected: row.querySelector(".insp-rej").value,
        reason: row.querySelector(".insp-why").value.trim(),
        rejected_serials: [...row.querySelectorAll(".insp-serialbox input:checked")].map((input) => input.value),
      }));
      const unexplained = rows.find((row, index) => Number(lines[index].qty_rejected) > 0 && !lines[index].reason);
      if (unexplained) {
        note.textContent = `Give the reason for the rejected quantity of ${unexplained.dataset.name}.`;
        unexplained.querySelector(".insp-why").focus();
        return;
      }
      const words = rows.map((row, index) => {
        const line = lines[index];
        const uom = row.dataset.uom;
        return `${row.dataset.name}: accept ${UI.quantity(line.qty_accepted, uom, 4)}` +
          (Number(line.qty_rejected) > 0 ? `, reject ${UI.quantity(line.qty_rejected, uom, 4)} (${line.reason})` : "");
      }).join("; ");
      const rejecting = lines.some((line) => Number(line.qty_rejected) > 0);
      if (!await UI.confirmAction({
        title: `Confirm the inspection of ${receipt.id}?`, confirmLabel: "Confirm inspection", danger: rejecting,
        message: `${words}. Accepted goods go into stock.${rejecting ? " Rejected goods go to blocked stock for return to the supplier." : ""}`,
      })) return;
      confirm.disabled = true;
      let result;
      try {
        result = await API.postJSON(`/api/receipts/${encodeURIComponent(receipt.id)}/inspect`, { lines });
      } catch {
        result = { ok: false, data: { detail: "The server could not be reached; the inspection was not recorded." } };
      } finally {
        confirm.disabled = false;
      }
      if (!result.ok) {
        note.textContent = result.data.detail || "The inspection was not recorded.";
        return;
      }
      UI.actionToast({ number: receipt.id, outcome: "inspection recorded",
        next: { message: rejecting ? "Rejected goods moved to blocked stock" : "Accepted goods released to stock" },
        href: this.recordHref(receipt.id, "") });
      if (container.isConnected) await this.renderDetail(container, receipt.id);
    });
  },

  async mountHolds(container, receipt) {
    const box = document.getElementById("receiptHolds");
    if (!box) return;
    try {
      const payload = await API.getJSON("/api/inventory/holds");
      // goods waiting for this receipt's inspection are decided by the inspection on this page, not as a hold
      const holds = payload.holds.filter((hold) => hold.gr_no === receipt.id && hold.source !== "receipt");
      if (!holds.length) return;
      const decide = (hold) => ReturnsView.holdChoices(hold).length || ReturnsView.holdReviewLink(hold)
        ? `<a class="btn btn-sm" href="${this.esc(ReturnsView.holdHref(hold))}">Decide</a>` : "";
      box.innerHTML = `<section class="card u-mt-3"><div class="card-head"><div><h2 class="card-title">Quality Holds</h2></div></div>
        <div class="table-wrap"><table class="data-table"><thead><tr><th>Item</th><th>Quality</th><th class="num">Held</th><th class="num">Left</th><th>Reason</th><th></th></tr></thead>
        <tbody>${holds.map((hold) => `<tr><td>${this.esc(hold.item_name)}<div class="cell-muted doc-no">${this.esc(hold.item_code)}</div></td><td class="u-nowrap">${this.qualityPill(hold.quality)}</td><td class="num">${this.qty(hold.qty, hold.uom)}</td><td class="num">${this.qty(hold.left_qty, hold.uom)}</td><td>${this.esc(hold.reason)}</td><td>${decide(hold)}</td></tr>`).join("")}</tbody></table></div></section>`;
    } catch {
      if (box.isConnected) box.innerHTML = UI.recordEmpty("Quality holds could not load.");
    }
  },
};
