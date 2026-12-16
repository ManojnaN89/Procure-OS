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

  /** A receipt's status by its inspection, the same words on the lists and the receipt page. */
  INSPECTION: {
    not_required: "Received",
    pending: "To inspect",
    passed: "Accepted",
    failed: "Some rejected",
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
    if (params?.id) {
      const inspection = params.view === "inspection" ||
        ["pending", "history"].includes(Router.context?.tab?.key) && Router.context?.workArea;
      return this.renderDetail(container, params.id, inspection);
    }
    return this.renderList(container, params?.view === "receipts" ? "receipts" : this.listMode || "inbound");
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
    return { inbound: "Expected deliveries", receipts: "Goods receipts",
      pending: "To inspect", history: "Inspection history" }[mode] || "Expected deliveries";
  },

  async renderList(container, mode = "inbound") {
    const inbound = mode === "inbound";
    const title = this.listTitle(mode);
    OpsKit.loadStyles();
    container.innerHTML = '<div class="page-header page-header-row"><h1>' + title + '</h1></div>' +
      '<div id="' + (inbound ? "waitingWrap" : "receiptsWrap") + '">' + UI.skeletonRows(5, title) + '</div>';
    const wrap = container.querySelector(inbound ? "#waitingWrap" : "#receiptsWrap");
    try {
      const [rows, places] = await Promise.all([
        API.getJSON(inbound ? "/api/receiving/waiting" : "/api/receipts"), Master.placeNames(),
      ]);
      if (!wrap.isConnected) return;
      this.places = places;
      if (inbound) this.paintInbound(wrap, rows, Router.context?.params);
      else if (mode === "receipts") this.paintReceiptList(wrap, rows);
      else this.paintReceipts(container, wrap, rows, mode);
    } catch (error) {
      if (!wrap.isConnected) return;
      wrap.innerHTML = error.status === 403 ? UI.noAccess({ what: title, error })
        : UI.errorState({ title: title + " could not load", text: error.detail || "Reload to try again." });
    }
  },

  orderHref(no) {
    if (!Auth.can("po.create", "po.approve", "po.send", "grn.create", "invoice.view")) return "";
    if (Auth.can("price.view")) {
      return "#/purchase-orders/" + encodeURIComponent(no);
    }
    return Auth.can("track.view") ? `#/track/${encodeURIComponent(no)}?view=document` : "";
  },

  /** The side menu already lists the receiving and quality pages, so only the title's "Receive without order" is drawn here. */
  mountQueueTabs(container, { menu, tab }) {
    if (!["goods-receipt", "quality-inspection"].includes(menu?.key) || tab?.key === "unordered") return;
    const header = container.querySelector(".page-header");
    const unordered = menu.tabs.find((entry) => entry.key === "unordered");
    if (unordered && Auth.can("grn.create")) {
      header?.insertAdjacentHTML("beforeend", `<a class="btn btn-sm" href="${Nav.href(menu.key, unordered)}">Receive without order</a>`);
    }
  },

  dispatchFor(order, line) {
    return (order.dispatches || []).find((note) => note.in_transit_lines?.includes(line.line_no) ??
      note.lines?.some((item) => item.line_no === line.line_no));
  },

  inboundRows(orders, today) {
    const through = businessDate(7, today);
    return orders.flatMap((order) => {
      const lines = order.lines.filter((line) => Number(line.still_due) > 0);
      if (!lines.length) return [];
      const dispatches = [...new Set(lines.map((line) => this.dispatchFor(order, line)).filter(Boolean))];
      const dates = [...new Set(lines.map((line) => line.due || this.dispatchFor(order, line)?.expected_on)
        .filter(Boolean))].sort();
      const first = dates[0];
      const bucket = lines.some(({ due }) => due && due < today) ? "overdue" :
        lines.some(({ due }) => due === today) ? "today" : dispatches.length ? "transit" :
        first && first <= through ? "week" : "later";
      const displayDates = [...new Map(lines.filter((line) => line.due)
        .map((line) => [`${line.due}/${line.due_source}`, line])).values()].sort((a, b) => a.due.localeCompare(b.due));
      return [{ order, lines, dispatches, first, bucket, displayDates }];
    }).sort((a, b) => (a.first || "9999").localeCompare(b.first || "9999"));
  },

  paintInbound(wrap, orders, params = {}) {
    const today = businessToday();
    const rows = this.inboundRows(orders, today);
    const buckets = [
      ["overdue", "Late"], ["today", "Due today"], ["transit", "On the way"], ["week", "Next 7 days"], ["later", "Later"],
    ];
    const locations = [...new Set(rows.map(({ order }) => order.ship_to).filter(Boolean))];
    const activeLocations = String(params.location || params.locations || "").split(",").filter(Boolean);
    const plantNames = locations.map((code) => [code, Master.name(null, code, this.places?.get(code) || code)])
      .sort((a, b) => a[1].localeCompare(b[1]));
    let active = buckets.some(([key]) => key === params.bucket) ? params.bucket : "";
    let { dueOn, dueBefore, dueThrough } = params;
    wrap.innerHTML = `<div class="receipt-inbound-tools">
      ${UI.filterChips({ label: "Expected delivery dates", allFirst: true,
        items: [["all", "All"], ...buckets].map(([key, label]) => ({ key, label, count: 0 })) })}
      ${UI.filterSelect({ label: "Plant", name: "plant", options: [["", "All plants"], ...plantNames],
        value: activeLocations.length === 1 ? activeLocations[0] : "" })}
      <label class="table-search"><span class="sr-only">Search expected deliveries</span>
        <input id="listSearch" type="search" placeholder="PO, supplier or item" autocomplete="off" value="${this.esc(params.search || params.item || "")}"></label>
      </div><div data-inbound-table class="card"></div>`;
    const plant = wrap.querySelector("[name=plant]");
    const search = wrap.querySelector("#listSearch");
    const table = wrap.querySelector("[data-inbound-table]");
    const chips = [...wrap.querySelectorAll("[data-filter-key]")];
    let scope = activeLocations;
    const draw = () => {
      const needle = search.value.trim().toLowerCase();
      const matches = rows.filter(({ order, lines }) =>
        (!scope.length || scope.includes(order.ship_to)) &&
        (!(dueOn || dueBefore || dueThrough) || lines.some(({ due }) => due &&
          (!dueOn || due === dueOn) && (!dueBefore || due < dueBefore) && (!dueThrough || due <= dueThrough))) && (!needle ||
          [order.id, order.supplier, ...lines.flatMap((line) => [line.name, line.item_code])]
            .some((value) => String(value || "").toLowerCase().includes(needle))));
      for (const chip of chips) {
        const key = chip.dataset.filterKey;
        chip.setAttribute("aria-pressed", String(key === (active || "all")));
        chip.querySelector("span").textContent = key === "all" ? matches.length : matches.filter((row) => row.bucket === key).length;
      }
      const visible = matches.filter((row) => !active || row.bucket === active);
      table.innerHTML = this.inboundTable(active === "overdue" ? this.inboundRows(
        visible.map(({ order, lines }) => ({ ...order, lines: lines.filter(({ due }) => due && due < today) })), today,
      ) : visible, today);
      UI.bindTable(table);
    };
    for (const chip of chips) chip.addEventListener("click", () => {
      active = chip.dataset.filterKey === "all" || active === chip.dataset.filterKey ? "" : chip.dataset.filterKey;
      dueOn = dueBefore = dueThrough = "";
      draw();
    });
    plant.addEventListener("change", () => {
      scope = plant.value ? [plant.value] : [];
      draw();
    });
    UI.bindSearch(search, draw);
    draw();
  },

  /**
   * How late the order is, in working days of the place it goes to (the server counts them on the business calendar
   * with its holidays), by its most overdue line; 0 when none is, or when no working day has passed since the date.
   */
  daysLate(lines) {
    return Math.max(0, ...lines.map((line) => Number(line.days_late) || 0));
  },

  /** "3 working days late" in full, or "" when no working day has passed yet. */
  lateWords(lines) {
    const days = this.daysLate(lines);
    return days ? `${plural(days, "working day")} late` : "";
  },

  inboundOwner(order) {
    return order.buyer || "Buyer";
  },

  /** The Delivery step of the receive trail: how much of the order has come, then when it was due (red once late). */
  deliveryLines(order, row) {
    const lines = order.lines;
    const single = lines.length === 1 ? lines[0] : null;
    const amount = single && Number(single.received) > 0
      ? `${formatQty(single.received)} of ${UI.quantity(single.ordered, single.uom, 4)} received` : "";
    const due = row?.first ? { text: `Due ${UI.listDate(row.first)}`, tone: row.bucket === "overdue" ? "red" : "" } : "";
    const late = row?.bucket === "overdue" ? this.lateWords(lines) : "";
    return [amount && { text: this.esc(amount), tone: "amount" }, due && { text: this.esc(due.text), tone: due.tone }, late && { text: this.esc(late), tone: "red" }].filter(Boolean);
  },

  /** What is known of a shipment on the way, in words the store uses; shown on hover of the status. */
  dispatchNote(dispatches) {
    return dispatches.map((note) => [note.lr_no && `Transport receipt ${note.lr_no}`, note.vehicle,
      note.shipped_on && `sent ${UI.date(note.shipped_on, { short: true })}`,
      note.expected_on && `expected ${UI.date(note.expected_on, { short: true })}`].filter(Boolean).join(" · ")).join("\n");
  },

  /** Where an expected delivery stands: { text, tone, reason }, the same words on the list and the receive page. */
  inboundWord({ bucket, lines, dispatches }) {
    if (bucket === "overdue") {
      const days = this.daysLate(lines);
      // past its date with no working day since (a Friday date seen on Saturday): the PO's delivery page says the same
      return { text: days ? `Late · ${plural(days, "working day")}` : "Due date passed", tone: "rejected", reason: "Past the promised or needed date" };
    }
    if (bucket === "transit") return { text: "On the way", tone: "sent", reason: this.dispatchNote(dispatches) };
    if (bucket === "today") return { text: "Due today", tone: "waiting", reason: "" };
    const part = lines.filter((line) => Number(line.received) > 0);
    if (part.length) {
      return { text: "Partly received", tone: "waiting", reason: part.map((line) =>
        `${Master.name(line.name, line.item_code, "Item")}: ${UI.quantity(line.received, line.uom, 4)} of ${UI.quantity(line.ordered, line.uom, 4)}`).join("\n") };
    }
    return { text: "Expected", tone: "sent", reason: "" };
  },

  /** The status of an expected delivery: plain words; a chip only for a late one, which the store or buyer must chase. */
  inboundStatus(row, today, mustAct) {
    const word = this.inboundWord(row, today);
    return OpsKit.status(word.text, { act: mustAct && row.bucket === "overdue", tone: word.tone, reason: word.reason });
  },

  /** The one button of a row: Receive for the store, Remind for a buyer on a late one, else View. */
  inboundStep(order, bucket, { canReceive, canRemind }) {
    const view = this.orderHref(order.id) || this.receiveHref(order.id);
    if (canReceive) return UI.nextStep("Receive", { href: this.receiveHref(order.id) });
    if (bucket === "overdue" && canRemind) return UI.nextStep("Remind", { href: `${view}?tab=supplier`, title: "Remind the supplier" });
    return UI.nextStep("View", { href: view });
  },

  inboundTable(rows, today) {
    const can = { canReceive: Auth.can("grn.create"), canRemind: Auth.can("po.send") && Auth.can("price.view") };
    return UI.dataTable({
      label: "Expected deliveries", empty: "No matching deliveries", worklist: true,
      // the status holds "Late · 12 working days" in full (w4 leftover: lateness in working days)
      columns: [
        { key: "order", label: "Number", type: "doc" }, { key: "items", label: "Item", sort: false },
        { key: "qty", label: "Qty", type: "qty", sort: false }, { key: "supplier", label: "Supplier", type: "supplier" },
        { key: "promised", label: "Expected", type: "date" }, { key: "status", label: "Status", type: "status", width: 164 },
        UI.nextStepColumn(),
      ],
      rows: rows.map((row) => {
        const { order, lines, first, bucket } = row;
        const names = lines.map((line) => `${Master.name(line.name, line.item_code || line.code, "Item")} · ${UI.quantity(line.still_due, line.uom, 4)}`);
        return {
          key: order.id, values: { order: order.id, promised: first, supplier: order.supplier },
          cells: {
            order: UI.documentNumber(order.id, { href: this.orderHref(order.id), showType: false }),
            items: OpsKit.itemText(lines.map((line) => Master.name(line.name, line.item_code || line.code, "Item")), "—", names.join("\n")),
            qty: OpsKit.qtyText(lines.map((line) => ({ ...line, qty: line.still_due })), { name: "name" }),
            supplier: UI.tableText(order.supplier || "—", "", [order.supplier, `Buyer: ${this.inboundOwner(order)}`].filter(Boolean).join("\n")),
            promised: first || "",
            status: this.inboundStatus(row, today, can.canReceive || can.canRemind),
            actions: this.inboundStep(order, bucket, can),
          },
        };
      }),
    });
  },

  listItems(items, quantity = "qty") {
    return items?.map((item) =>
      UI.tableText(`${Master.name(item.name, item.item_code || item.code, "Item")} · ${UI.quantity(item[quantity], item.uom, 4)}`)
    ).join("") || "—";
  },

  returnHref(no) {
    return `#/goods-receipt/returns/${encodeURIComponent(no)}`;
  },

  /** What a receipt's inspection says, as plain words; a chip only when this person must act or goods were rejected. */
  receiptState(row) {
    if (row.status === "reversed") return OpsKit.status("Reversed");
    const rejections = row.rejections || [];
    const reasons = [...new Set(rejections.map(({ reason }) => reason).filter(Boolean))].join(" · ");
    const checked = [row.inspected_by_name, row.inspected_at && UI.date(row.inspected_at, { short: true })].filter(Boolean).join(", ");
    if (row.inspection === "pending") {
      return OpsKit.status(this.INSPECTION.pending, { act: Auth.can("grn.inspect") });
    }
    if (row.inspection === "failed") {
      const qty = rejections.map((line) => `${UI.quantity(line.qty, line.uom, 4)} rejected`).join(" · ");
      return OpsKit.status(this.INSPECTION.failed, { act: true, tone: "blocked", reason: [qty, reasons, checked].filter(Boolean).join(" · ") });
    }
    return OpsKit.status(this.INSPECTION[row.inspection === "passed" ? "passed" : "not_required"], { reason: checked });
  },

  /** The one button of a receipt row: Inspect while it waits for this person's inspection, else View. */
  receiptStep(row, mode) {
    const pending = row.inspection === "pending" && row.status === "posted" && Auth.can("grn.inspect");
    return UI.nextStep(pending ? "Inspect" : "View", { href: this.recordHref(row.id, pending ? "pending" : mode) });
  },

  paintReceiptList(wrap, rows) {
    wrap.classList.add("receipt-compact-table");
    wrap.innerHTML = UI.dataTable({
      label: "Goods receipts", empty: "No goods receipts", worklist: true,
      columns: [
        { key: "receipt", label: "Number", type: "doc" }, { key: "items", label: "Item", sort: false },
        { key: "qty", label: "Qty", type: "qty", sort: false }, { key: "supplier", label: "Supplier", type: "supplier" },
        { key: "received", label: "Received", type: "date" }, { key: "quality", label: "Status", type: "status" },
        UI.nextStepColumn(),
      ],
      rows: rows.map((row) => {
        const items = row.received_items || row.items || [];
        const names = items.map((item) => Master.name(item.name, item.item_code || item.code, "Item"));
        const detail = items.map((item) => `${Master.name(item.name, item.item_code || item.code, "Item")} · ${UI.quantity(item.qty, item.uom, 4)}`);
        return { key: row.id, values: { receipt: row.id, received: OpsKit.day(row.received_at), supplier: row.supplier }, cells: {
          receipt: UI.documentNumber(row.id, { href: this.recordHref(row.id, "receipts"), showType: false }),
          items: OpsKit.itemText(names, "—", detail.join("\n")),
          qty: OpsKit.qtyText(items.map((item) => ({ ...item, qty: item.qty })), { name: "name" }),
          supplier: UI.tableText(row.supplier || "—", "", [row.supplier, row.po_no && `Order ${row.po_no}`,
            `Received by ${UI.person(row.received_by, row.received_by_name === row.received_by ? "" : row.received_by_name)}`].filter(Boolean).join("\n")),
          received: OpsKit.day(row.received_at),
          quality: this.receiptState(row),
          actions: this.receiptStep(row, "receipts"),
        } };
      }),
    });
    UI.bindTable(wrap);
  },

  paintReceipts(container, wrap, all, mode) {
    const pending = mode === "pending";
    const inspection = pending || mode === "history";
    const rows = inspection ? all.filter((row) => pending ? row.inspection === "pending" && row.status === "posted" :
      ["passed", "failed"].includes(row.inspection)) : all;
    if (pending) rows.sort((a, b) => (a.received_at || "").localeCompare(b.received_at || ""));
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
        label: title, open: true, worklist: true,
        empty: rows.length ? "No matching receipts" : pending ? "No inspections pending" : inspection ? "No completed inspections" : "No goods receipts",
        columns: [
          { key: "receipt", label: "Number", type: "doc" }, { key: "items", label: "Item", sort: false },
          { key: "qty", label: "Qty", type: "qty", sort: false }, { key: "supplier", label: "Supplier", type: "supplier" },
          pending ? { key: "needed", label: "Needed by", type: "date" } : { key: "inspected", label: "Inspected", type: "date" },
          { key: "quality", label: "Status", type: "status" }, UI.nextStepColumn(),
        ],
        rows: matched.map((row) => {
          const items = row.items || [];
          const detail = items.map((item) => `${Master.name(item.name, item.code, "Item")} · ${UI.quantity(item.qty, item.uom, 4)}`);
          const status = pending
            ? OpsKit.status(row.waiting_days ? `Waiting ${plural(row.waiting_days, "day")}` : this.INSPECTION.pending, { act: Auth.can("grn.inspect") })
            : this.receiptState(row);
          return { key: row.id, values: { receipt: row.id, supplier: row.supplier, needed: row.needed_by || "", inspected: OpsKit.day(row.inspected_at) }, cells: {
            receipt: `<button type="button" class="suite-record" data-row-open>${UI.documentNumber(row.id)}</button>`,
            items: OpsKit.itemText(items.map((item) => Master.name(item.name, item.code, "Item")), "—", detail.join("\n")),
            qty: OpsKit.qtyText(items, { name: "name" }),
            supplier: UI.tableText(row.supplier || "—", "", [row.supplier, row.po_no && `Order ${row.po_no}`].filter(Boolean).join("\n")),
            needed: row.needed_by || "", inspected: OpsKit.day(row.inspected_at),
            quality: status,
            actions: this.receiptStep(row, mode),
          } };
        }),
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
    const inspection = ["pending", "history"].includes(mode);
    const menu = Nav.visible?.find((area) => area.key === (inspection ? "quality-inspection" : "goods-receipt"));
    const tab = menu?.tabs.find((entry) => entry.key === (mode || "receipts"));
    return tab ? Nav.href(menu.key, tab, encode) : "#/receiving/" + encode + (inspection ? "?view=inspection" : "");
  },

  /** The receipt's status in its header: always the pill, the same word as the receipt lists. */
  receiptStatus(receipt) {
    if (receipt.status === "reversed") return OpsKit.headerStatus("Reversed", "draft", receipt.reversal_reason || "");
    if (receipt.status !== "posted") return OpsKit.headerStatus(UI.sentenceCase(String(receipt.status || "").replace(/_/g, " ")) || "Received", "draft");
    const word = this.INSPECTION[receipt.inspection] || this.INSPECTION.not_required;
    const tone = { pending: "waiting", failed: "blocked", passed: "received" }[receipt.inspection] || "received";
    return OpsKit.headerStatus(word, tone, receipt.inspection === "pending" ? receipt.inspect_blocked || "" : "");
  },

  /** What is still to be checked on a receipt: "6 kg" for one unit of measure, else the number of items. */
  toCheck(receipt) {
    const open = (receipt.lines || []).filter((line) => line.accepted == null);
    if (!open.length) return "";
    return new Set(open.map((line) => line.uom)).size === 1
      ? UI.quantity(open.reduce((sum, line) => sum + Number(line.received), 0), open[0].uom, 4) : plural(open.length, "item");
  },

  /**
   * The receipt's trail card: order, goods received, the quality check when there is one, into stock. The status line (the
   * quality check to record, with its one button) is drawn only for the person who may record it.
   */
  receiptTrail(receipt, { action = "" } = {}) {
    const reversed = receipt.status === "reversed";
    const checked = ["passed", "failed"].includes(receipt.inspection);
    const inspected = receipt.inspection && receipt.inspection !== "not_required";
    const mine = receipt.status === "posted" && receipt.inspection === "pending" && receipt.can_inspect;
    const toCheck = this.toCheck(receipt);
    return OpsKit.trailCard([
      { name: "PO", done: true, href: this.orderHref(receipt.po_no) },
      { name: "Delivery", done: true, lines: [UI.listDate(OpsKit.day(receipt.received_at)),
        OpsKit.person(UI.person(receipt.received_by, receipt.received_by_name))].filter(Boolean) },
      inspected && { name: "Quality", done: checked, bad: receipt.inspection === "failed",
        lines: checked ? [this.INSPECTION[receipt.inspection], receipt.inspected_by_name && OpsKit.person(receipt.inspected_by_name)].filter(Boolean)
          : [toCheck && `${toCheck} to check`, mine && OpsKit.withWho(Auth.me?.display_name)].filter(Boolean) },
      reversed ? { name: "Reversed", done: true, bad: true } : { name: "Into stock", done: !inspected || checked },
    ], { label: "Receipt progress", stopped: reversed,
      status: mine ? UI.statusLine([{ b: "Quality check to record" }, { with: "blocked from issue until checked" }]) : "", action: mine ? action : "" });
  },

  /**
   * The receive page of one order: every line with what was ordered, received so far and still to come, the quantity
   * received now (filled in with what is still to come), the delivery references and one Post receipt button.
   */
  async openOrder(poNo, editor) {
    if (!editor) return;
    const turn = this.receivingTurn = (this.receivingTurn || 0) + 1;
    const stillHere = () => editor.isConnected && turn === this.receivingTurn;
    const back = Master.recordBack(this.inboundListHref(), "Expected deliveries");
    const fail = (html) => { editor.innerHTML = back + html; };
    if (!Auth.can("grn.create")) {
      fail(UI.noAccess({ what: "posting receipts" }));
      return;
    }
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
    const dispatch = order.dispatches?.find((note) => order.lines.some((line) => this.dispatchFor(order, line) === note));
    const tolerances = [...new Set(order.lines.map((line) => this.tolerance(line)).filter(Boolean))];
    const today = businessToday();
    const row = this.inboundRows([order], today)[0];
    const word = row ? this.inboundWord(row, today) : { text: "Expected", tone: "sent", reason: "" };
    const received = order.lines.some((line) => Number(line.received) > 0);
    const header = UI.recordHeader({
      number: poNo, title: order.supplier || "",
      status: OpsKit.headerStatus(word.text, word.tone, word.reason),
      facts: [["Buyer", this.esc(this.inboundOwner(order))], ["Ship to", this.place(order.ship_to, order.ship_to_name)],
        ["Expected", row?.first ? UI.listDate(row.first) : ""], ["Transport receipt no.", this.esc(dispatch?.lr_no || "")],
        ["Allowed difference", tolerances.length > 1 ? "Varies by item" : tolerances[0] || ""]],
    });
    const trail = OpsKit.trailCard([
      { name: "PO", doneName: "PO sent", done: true, href: this.orderHref(poNo) },
      dispatch && { name: "Dispatched", done: true, lines: [dispatch.shipped_on && UI.listDate(dispatch.shipped_on)].filter(Boolean) },
      { name: "Delivery", part: received, bad: row?.bucket === "overdue", lines: this.deliveryLines(order, row) },
      { name: "In stock" },
    ], { label: "Delivery progress" });
    const lines = `<div class="table-wrap suite-receive-lines"><table class="data-table" aria-label="Items to receive">
      <thead><tr><th>Item</th><th class="num">Ordered</th><th class="num">Received so far</th><th class="num">Still to come</th>
        <th class="num">Received now</th><th class="num">Rejected</th></tr></thead>
      <tbody>${order.lines.map((line) => this.receiveLine(line)).join("")}</tbody>
    </table></div>${order.receive_needs_reason ? `<div class="form-grid">
      <label>${order.receive_asked_by_me ? "Reason (you asked for these goods)" : "Reason (you answer for this request, as its owner)"}<input class="recv-sod-reason" autocomplete="off" maxlength="500"
        required aria-required="true"></label></div>` : ""}`;
    const references = `<div class="form-grid">
      <label>Delivery challan<input class="recv-challan" autocomplete="off" value="${this.esc(dispatch?.challan || "")}"></label>
      <label>Vehicle number<input class="recv-vehicle" autocomplete="off" value="${this.esc(dispatch?.vehicle || "")}"></label>
      <label>E-way bill<input class="recv-eway" autocomplete="off" value="${this.esc(dispatch?.eway_bill || "")}"></label>
      <label>Transport receipt no.<input class="recv-lr" autocomplete="off" maxlength="60" value="${this.esc(dispatch?.lr_no || "")}"></label>
      <label>Supplier invoice reference<input class="recv-invoice" autocomplete="off" value="${this.esc(dispatch?.invoice_no || "")}"></label>
      <label>Remarks<input class="recv-remarks" autocomplete="off"></label>
    </div>`;
    editor.classList.add("ops-record");
    OpsKit.loadStyles();
    editor.innerHTML = `${back}${header}${trail}
      <form id="recv-${this.esc(poNo)}" class="suite-receive receipt-workspace" novalidate data-receive-entry>
        ${UI.tabs("receiveEntry", [
          { key: "lines", label: "Lines", html: UI.card({ body: lines }) },
          { key: "delivery", label: "Delivery details", html: UI.card({ body: references }) },
        ], "lines")}
        <div class="recv-note field-error" role="alert"></div>
        ${UI.decisionBar({ label: "Receipt actions", sticky: true, actions:
          `<button class="btn" type="button" data-save-receipt>Save draft</button>
           <a class="btn" href="${this.inboundListHref()}">Cancel</a>
           <button class="btn btn-primary recv-send" id="recvPost" type="submit">Post receipt</button>`,
        })}
      </form>`;
    const entry = editor.querySelector("[data-receive-entry]");
    const rows = [...entry.querySelectorAll("tr[data-line]")];
    const setSerials = (input) => {
      const row = input.closest("tr");
      const chosen = new Set([...row.querySelectorAll(".recv-serialbox input:checked")].map((control) => control.value));
      const serials = input.value.split(/[,\n]/).map((value) => value.trim()).filter(Boolean);
      row.querySelector(".recv-serialbox").innerHTML = serials.length
        ? `<span class="field-label">Serials rejected</span>${serials.map((serial) => `<label class="field-label"><input type="checkbox" value="${this.esc(serial)}"${chosen.has(serial) ? " checked" : ""}> ${this.esc(serial)}</label>`).join("")}`
        : "";
    };
    this.restoreDraft(entry, order, setSerials);
    rows.forEach((row) => this.liveLine(row));
    this.updatePostLabel(entry, rows);
    entry.addEventListener("input", (event) => {
      const input = event.target;
      if (input.matches(".recv-serials")) setSerials(input);
      const row = input.closest("tr[data-line]");
      if (row) this.liveLine(row);
      if (input.matches(".recv-qty")) this.updatePostLabel(entry, rows);
      if (input.matches(".recv-rej") && Number(input.value) > 0) row.querySelector(".recv-rejection").open = true;
      if (input.hasAttribute("aria-invalid") && row) this.validateLine(row);
      this.saveDraft(entry, order);
    });
    entry.addEventListener("change", () => this.saveDraft(entry, order));
    entry.addEventListener("focusout", (event) => {
      const row = event.target.closest("tr[data-line]");
      if (row) this.validateLine(row, event.target);
    });
    entry.addEventListener("submit", async (event) => {
      event.preventDefault();
      const invalid = rows.map((row) => this.validateLine(row)).find(Boolean);
      if (invalid) {
        UI.showTab("receiveEntry", "lines");
        const details = invalid.closest("details");
        if (details) details.open = true;
        invalid.focus();
        return;
      }
      const summary = this.review(poNo);
      if (!summary) return;
      if (!await UI.confirmAction({ title: `Post the receipt for ${poNo}?`, message: summary })) return;
      await this.send(poNo);
    });
    entry.querySelector("[data-save-receipt]").onclick = () => {
      if (this.saveDraft(entry, order)) UI.actionToast({ number: poNo, outcome: "receipt draft saved",
        next: { message: "Resume it under Expected deliveries" }, href: this.receiveHref(poNo) });
      else entry.querySelector(".recv-note").textContent = "Draft storage is unavailable.";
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
    return [...panel.querySelectorAll("input:not([type=checkbox], .recv-lr)")];
  },

  saveDraft(panel, order) {
    try {
      const key = this.draftKey(order.id);
      if (!key) return false;
      const inputs = this.draftInputs(panel);
      const rejected = [...panel.querySelectorAll("tr[data-line]")].map((row) =>
        [...row.querySelectorAll(".recv-serialbox input:checked")].map((input) => input.value));
      sessionStorage.setItem(key, JSON.stringify({ basis: this.draftBasis(order), values: inputs.map((input) => input.value), rejected, lr: panel.querySelector(".recv-lr").value }));
      return true;
    } catch { return false; }
  },

  restoreDraft(panel, order, setSerials) {
    let draft;
    try { draft = JSON.parse(sessionStorage.getItem(this.draftKey(order.id))); } catch { return; }
    if (!draft || draft.basis !== this.draftBasis(order)) return;
    const inputs = this.draftInputs(panel);
    if (!Array.isArray(draft.values) || draft.values.length !== inputs.length) return;
    if (typeof draft.lr === "string") panel.querySelector(".recv-lr").value = draft.lr;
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
    const batch = `<details class="u-mt-2"${batchControlled ? " open" : ""}><summary>${batchControlled ? "Batch and expiry (required)" : "Batch and expiry"}</summary>
      <div class="form-grid u-mt-2">
        <label class="field">Batch number<input class="recv-batch" autocomplete="off"${batchControlled ? " required" : ""}></label>
        ${this.dateField("Manufactured on", "recv-mfg")}
        ${this.dateField("Expiry date", "recv-expiry", batchControlled)}
      </div>
      ${batchControlled ? this.certificateNote(line) : ""}
    </details>`;
    return `<tr data-line="${this.esc(line.line_no)}" data-name="${this.esc(Master.name(line.name, line.item_code, "Item"))}"${batchControlled ? ' data-batch-controlled="true"' : ""}
        data-uom="${this.esc(line.uom)}" data-ordered="${this.esc(line.ordered)}"
        data-open="${this.esc(line.still_due)}" data-limit-message="${this.esc(capped ? "" : line.receipt_limit_message || "")}">
      <td>${UI.tableText(Master.name(line.name, line.item_code, "Item"))}${line.item_code ? UI.tableText(line.item_code, "cell-muted doc-no") : ""}
        ${line.due ? `<div class="cell-muted">Due ${UI.date(line.due)} (${line.due_source === "promised" ? "promised" : "needed"})${line.late ? " · late" : ""}</div>` : ""}
        ${line.serialised ? `<label class="field u-mt-2">Serial numbers<input class="recv-serials" autocomplete="off" placeholder="One per unit, separated by commas"></label>` : ""}${batchControlled || !line.serialised ? batch : ""}
      </td>
      <td class="num" data-label="Ordered">${this.qty(line.ordered, line.uom)}${this.tolerance(line) ? UI.tableText("Allowed difference " + this.tolerance(line), "cell-muted") : ""}</td>
      <td class="num" data-label="Received so far">${this.qty(line.received, line.uom)}</td>
      <td class="num" data-label="Still to come">${line.still_due == null ? "—" : this.qty(line.still_due, line.uom)}</td>
      <td data-label="Received now"><input class="recv-qty u-w-input-sm" type="number" inputmode="decimal" min="0" step="${step}" max="${this.esc(maximum ?? "")}" value="${remaining === "" ? "" : this.esc(formatQty(remaining))}" placeholder="0" aria-label="Received now: ${this.esc(line.name)}">
        ${line.max_receivable == null ? "" : `<div class="help">Up to ${this.qty(maximum, line.uom)}</div>`}
        <div class="help recv-live" aria-live="polite"></div>
        <details class="recv-dock"><summary>Left on the dock</summary>
          <label class="field">Quantity refused<input class="recv-refused u-w-input-sm" type="number" inputmode="decimal" min="0" step="${step}" value="" aria-label="Refused at the dock: ${this.esc(line.name)}"></label>
          <label class="field">Reason<input class="recv-refused-why" aria-label="Reason for refusing at the dock: ${this.esc(line.name)}"></label>
        </details>
      </td>
      <td data-label="Rejected"><input class="recv-rej u-w-input-sm" type="number" inputmode="decimal" min="0" step="${step}" value="0" aria-label="Rejected: ${this.esc(line.name)}">
        <details class="recv-rejection"><summary>Rejection</summary>
          <label class="field">Reason<input class="recv-why" aria-label="Reason for rejection: ${this.esc(line.name)}"></label>
          ${line.serialised ? '<div class="recv-serialbox"></div>' : ""}
        </details>
      </td>
    </tr>`;
  },

  liveLine(row) {
    const input = row.querySelector(".recv-qty");
    const arrived = this.units(input.value);
    const rejected = row.querySelector(".recv-rej").value;
    const within = arrived <= this.units(input.max);
    const tolerance = arrived <= 0n ? "Not received now" : !within
      ? row.dataset.limitMessage || `Enter up to ${UI.quantity(input.max, row.dataset.uom, 4)}.`
      : arrived > this.units(row.dataset.open) ? "Above the open quantity, within tolerance" : "Within the open quantity";
    row.querySelector(".recv-live").textContent = [tolerance,
      this.units(rejected) > 0n && `${UI.quantity(rejected, row.dataset.uom, 4)} rejected`].filter(Boolean).join(" · ");
  },

  updatePostLabel(page, rows) {
    const amount = rows.map((row) => this.units(row.querySelector(".recv-qty").value)).filter((qty) => qty > 0n);
    const total = this.unitText(amount.reduce((sum, qty) => sum + qty, 0n));
    page.querySelector("#recvPost").textContent = `Post receipt (${plural(amount.length, "line")}, ${plural(total, "unit")})`;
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
    // Goods above the tolerance are left on the vehicle: they need a reason, and the supplier and buyer are told.
    const dockless = rows.find((row) => Number(row.querySelector(".recv-refused")?.value) > 0 && !row.querySelector(".recv-refused-why").value.trim());
    if (dockless) {
      note.textContent = `Enter a reason for the goods left on the dock for item ${dockless.dataset.line}.`;
      dockless.querySelector(".recv-refused-why").focus();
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
      const refused = row.querySelector(".recv-refused")?.value;
      return `${row.dataset.name}: ${UI.quantity(arrived, row.dataset.uom, 4)} received${
        Number(rejected) > 0 ? `, ${UI.quantity(rejected, row.dataset.uom, 4)} rejected` : ""}${
        Number(refused) > 0 ? `, ${UI.quantity(refused, row.dataset.uom, 4)} left on the dock` : ""}`;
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
      const refused = row.querySelector(".recv-refused")?.value;
      if (Number(refused) > 0) {
        line.qty_refused = refused;
        line.refused_reason = row.querySelector(".recv-refused-why").value;
      }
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
    // Segregation of duties (owner, 12 Dec): a person who receives goods they asked for says why
    const sodReason = box.querySelector(".recv-sod-reason");
    if (sodReason && !sodReason.value.trim()) {
      note.textContent = "You asked for these goods: say why you are receiving them yourself.";
      sodReason.focus();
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
        lr_no: box.querySelector(".recv-lr").value,
        remarks: box.querySelector(".recv-remarks").value,
        ...(sodReason ? { sod_reason: sodReason.value.trim() } : {}),
      });
    } catch {
      result = { ok: false, data: { detail: "The server could not be reached; the receipt was not posted. Try again." } };
    }
    if (!result.ok) {
      button.disabled = false;
      note.textContent = OpsKit.errorText(result.data, "The receipt was not posted.");
      return;
    }
    // Posted: Post stays off until the page is drawn again from the server, so the same goods cannot be received twice.
    const editor = box.parentElement;
    try { sessionStorage.removeItem(this.draftKey(poNo)); } catch { /* Receipt was already posted. */ }
    const href = this.recordHref(result.data.receipt, "receipts");
    const waiting = result.data.pending_inspection; // the lines waiting for inspection (an empty list when none)
    const message = (Array.isArray(waiting) ? waiting.length : waiting) ? "Waiting for quality inspection" : "Recorded against the purchase order";
    UI.actionToast({ number: result.data.receipt, outcome: "posted", next: { message, documents: [{ no: poNo }, { no: result.data.return_no }] }, href });
    if (box.isConnected) await this.openOrder(poNo, editor);
    if (editor?.isConnected) window.location.hash = href;
  },

  async renderDetail(container, id, inspection = false) {
    OpsKit.loadStyles();
    const top = `${Master.recordBack(this.receiptListHref(), inspection ? "To inspect" : "Goods receipts")}${UI.recordHeader({ number: id })}`;
    container.innerHTML = `<div class="ops-record">${top}<div class="card"><div class="card-body">${UI.loadingState(5, "Loading the receipt…")}</div></div></div>`;
    const turn = Router.turn;
    let receipt;
    try {
      const [row, places] = await Promise.all([API.getJSON("/api/receipts/" + encodeURIComponent(id)), Master.placeNames()]);
      if (Router.turn !== turn) return;
      this.places = places;
      receipt = row;
    } catch (error) {
      if (Router.turn !== turn) return;
      container.innerHTML = `<div class="ops-record">${top}
        ${error && error.status === 403
          ? UI.noAccess({ what: "this receipt", error })
          : UI.errorState({ title: "This receipt could not load", text: OpsKit.errorText(error, "It may not exist. Reload the page to try again.") })}</div>`;
      return;
    }
    if (!document.body.contains(container)) return;
    container.innerHTML = this.document(receipt, inspection);
    this.wireReceiptItems(container, receipt);
    this.wireDetail(receipt, container, () => this.renderDetail(container, id, inspection));
    if (inspection) {
      this.wireInspection(container, receipt);
      this.wirePhotos(container, receipt);
    }
    void this.mountHistory(container, receipt);
    if (Auth.can("stock.view")) this.mountHolds(container, receipt);
  },

  receiptListHref() {
    const { menu, tab } = Router.context || {};
    const target = ["pending", "history", "receipts"].includes(tab?.key) ? tab :
      menu?.tabs.find((entry) => entry.key === "receipts");
    return target ? Nav.href(menu.key, target) : "#/receiving?view=receipts";
  },

  /** History of a receipt: its own timeline endpoint (`OpsKit.TIMELINES`). */
  mountHistory(container, receipt) {
    return OpsKit.mountHistory(container, "goods_receipt", receipt.id, this.receiptActivity(receipt), "Nothing has happened to this receipt yet.");
  },

  receiptActivity(receipt) {
    return [
      { title: "Goods received", who: UI.person(receipt.received_by, receipt.received_by_name), date: receipt.received_at },
      ...(receipt.inspected_at ? [{ title: "Inspection recorded", who: receipt.inspected_by_name, date: receipt.inspected_at }] : []),
      ...(receipt.reversed_on ? [{ title: "Receipt reversed", detail: receipt.reversal_reason, date: receipt.reversed_on }] : []),
    ];
  },

  document(receipt, inspection) {
    const delivery = UI.facts([
      ["Delivery challan", this.esc(receipt.challan || "—")],
      ["Vehicle", this.esc(receipt.vehicle || "—")],
      ["E-way bill", this.esc(receipt.eway_bill || "—")],
      ["Transport receipt no.", this.esc(receipt.lr_no || "—")],
      ["Supplier invoice reference", this.esc(receipt.invoice_ref || "—")],
      ["Remarks", this.esc(receipt.remarks || "")],
      ["Source", receipt.source === "platform" ? "ProcureOS" : this.esc(receipt.source)],
      ["External reference", this.esc(receipt.external_ref || "")],
    ]);
    const header = UI.recordHeader({
      number: receipt.id, title: receipt.supplier || "",
      status: this.receiptStatus(receipt),
      facts: [
        ["Purchase order", UI.documentNumber(receipt.po_no, { href: this.orderHref(receipt.po_no) })],
        ["Received", this.esc(UI.dateTime(receipt.received_at))],
        [Labels.term("location"), this.place(receipt.location, receipt.location_name)],
        ["Received by", this.esc(UI.person(receipt.received_by, receipt.received_by_name))],
        ["Inspected by", receipt.inspected_by ? this.esc(UI.person(receipt.inspected_by, receipt.inspected_by_name)) : ""],
      ],
      more: !inspection && receipt.can_reverse ? [UI.moreItem(receipt.reverse_by === "proposal" ? "Propose reversal" : "Reverse receipt",
        { id: "reverseBtn", icon: "arrow-back-up", danger: true })] : [],
    });
    // the one primary sits on the trail card's status line: Record inspection on the inspection page, Inspect from the receipt
    const action = inspection ? '<button type="button" class="btn btn-primary" id="inspectConfirm">Record inspection</button>'
      : `<a class="btn btn-primary" id="inspectNow" href="${this.recordHref(receipt.id, "pending")}">Inspect</a>`;
    const returns = receipt.returns.length && Auth.can("grn.create", "stock.quality", "grn.inspect", "po.create") ? UI.card({
      title: "Supplier returns",
      body: receipt.returns.map((row) => `${UI.documentNumber(row.no, { href: "#/returns/" + encodeURIComponent(row.no) })}
        · ${typeof ReturnsView !== "undefined" ? ReturnsView.returnStatus(row) : this.esc(row.status)}${row.dispatched_on ? ` · ${UI.listDate(row.dispatched_on)}` : ""}`).join("<br>"),
    }) : "";
    const lines = `<section class="card" id="receivedLines">${this.detailLines(receipt)}<div data-receipt-item></div></section>
      <div id="receiptHolds"></div>${returns}`;
    const tabs = inspection ? [
      { key: "inspect", label: "Inspect", html: this.inspectionState(receipt, true) +
        (receipt.can_inspect ? "" : lines) },
      { key: "photos", label: "Photos", html: UI.card({ body: this.photos(receipt) }) },
      OpsKit.historyTab(),
    ] : [
      { key: "lines", label: "Lines", html: this.inspectionState(receipt, false) + lines },
      { key: "delivery", label: "Delivery details", html: UI.card({ body: delivery }) },
      OpsKit.historyTab(),
    ];
    return `<div class="ops-record">${Master.recordBack(this.receiptListHref(), inspection ? "To inspect" : "Goods receipts")}
      ${header}${this.receiptTrail(receipt, { action })}
      ${inspection ? "" : this.reversalFields(receipt)}
      <div class="receipt-workspace">${UI.tabs("receiptDocument", tabs, tabs[0].key)}</div></div>`;
  },

  photos(receipt) {
    return `<div data-inspection-photos>${this.photoList(receipt.photos || [])}</div>
      ${receipt.can_inspect ? `<form class="btn-row u-mt-3" data-inspection-photo-form>
        <label class="field">Inspection photo (JPEG or PNG)<input type="file" name="file" accept="image/jpeg,image/png" required></label>
        <button class="btn" type="submit">Upload photo</button>
        <span role="status"></span>
      </form>` : ""}`;
  },

  photoList(photos) {
    return photos.length ? `<ul>${photos.map((photo) => `<li><button type="button" class="btn btn-sm"
      data-photo-id="${this.esc(photo.id)}">Download ${this.esc(photo.filename)}</button></li>`).join("")}</ul>`
      : UI.recordEmpty("No inspection photos attached.");
  },

  wirePhotos(container, receipt) {
    const list = container.querySelector("[data-inspection-photos]");
    list.addEventListener("click", async (event) => {
      const button = event.target.closest("[data-photo-id]");
      if (!button) return;
      const photo = receipt.photos.find((entry) => String(entry.id) === button.dataset.photoId);
      await RfqsView.openFile("/api/files/" + encodeURIComponent(photo.id), photo.filename);
    });
    const form = container.querySelector("[data-inspection-photo-form]");
    form?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const data = new FormData(form);
      const button = form.querySelector("button");
      const status = form.querySelector("[role=status]");
      status.textContent = "";
      button.disabled = true;
      try {
        const result = await API.postForm(`/api/receipts/${encodeURIComponent(receipt.id)}/photos`, data);
        if (!result.ok) {
          status.textContent = result.data.detail || "The photo could not be uploaded.";
          return;
        }
        (receipt.photos ||= []).push(result.data);
        list.innerHTML = this.photoList(receipt.photos);
        form.reset();
        status.textContent = "Photo attached.";
      } catch {
        status.textContent = "The photo could not be uploaded. Try again.";
      } finally {
        button.disabled = false;
      }
    });
  },

  detailLines(receipt) {
    const hasExcess = receipt.lines.some((line) => Number(line.excess) > 0);
    return UI.dataTable({
      label: "Received items", empty: "No received items", open: true,
      columns: [
        { key: "name", label: "Item" }, { key: "received", label: "Received", numeric: true },
        { key: "accepted", label: "Accepted", numeric: true },
        { key: "rejected", label: "Rejected", numeric: true },
        ...(hasExcess ? [{ key: "excess", label: "Excess", numeric: true }] : []),
        { key: "batch", label: "Batch / serials" },
      ],
      rows: receipt.lines.map((line) => ({
        key: line.line_no, values: { ...line, batch: line.batch_no },
        cells: this.detailCells(line),
      })),
    });
  },

  detailCells(line) {
    const serials = line.serials.map((row) => `${row.serial} (${UI.sentenceCase(String(row.status || "").replace(/_/g, " ")).toLowerCase()})`).join(", ");
    const batch = line.batch_no ? [line.batch_no, line.mfg_date && "Made " + UI.date(line.mfg_date),
      line.expiry_date && "Expires " + UI.date(line.expiry_date), line.lot_id && "Lot " + line.lot_id].filter(Boolean).join(" · ") : "—";
    return {
      name: UI.recordButton(line.name, line.item_code),
      received: this.qty(line.received, line.uom),
      accepted: line.accepted == null ? UI.tableText("Pending", "cell-muted") : this.qty(line.accepted, line.uom),
      rejected: this.qty(line.rejected, line.uom) + (line.reason ? UI.tableText(line.reason, "cell-muted") : ""),
      excess: this.qty(line.excess || "0", line.uom) +
        (line.excess_status ? UI.tableText(this.EXCESS[line.excess_status] || line.excess_status.replace(/_/g, " "), "cell-muted") : ""),
      batch: UI.tableText(batch) + (serials ? UI.tableText(serials, "cell-muted") : ""),
    };
  },

  wireReceiptItems(root, receipt) {
    const lines = root.querySelector("#receivedLines");
    if (!lines) return;
    UI.bindTable(lines, { onOpen: (key) => {
      const line = receipt.lines.find((entry) => String(entry.line_no) === key);
      root.querySelector("[data-receipt-item]").innerHTML = UI.formSection(line.name, UI.facts([
        ["Purchase order line", this.esc(line.line_no)], ["Received", this.qty(line.received, line.uom)],
        ["Accepted", this.qty(line.accepted, line.uom)], ["Rejected", this.qty(line.rejected, line.uom)],
        ["Batch", this.esc(line.batch_no || "—")], ["Expiry", UI.date(line.expiry_date)],
        ["Rejection reason", this.esc(line.reason || "—")],
      ]));
    } });
  },

  reversalFields(receipt) {
    return (receipt.can_reverse ? `<div id="reversalFields" hidden>
      <label class="field">Reason for reversal<input id="revReason" autocomplete="off"></label>
      <span class="cell-muted">Correction window ends ${UI.date(receipt.window_end)}</span>
    </div>` : "") + '<div id="receiptNote" class="field-error" role="alert"></div>';
  },

  wireDetail(receipt, root, refresh) {
    const field = (id) => root.querySelector("#" + id);
    const note = field("receiptNote");
    const href = this.recordHref(receipt.id, "receipts");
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
          ? `Ask the approver to reverse all of ${receipt.id} (${plural(receipt.lines.length, "line")})?`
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
          note.textContent = OpsKit.errorText(result.data, "The receipt was not reversed.");
          return;
        }
        if (result.data.proposal_id) {
          UI.actionToast({ number: receipt.id, outcome: "reversal requested",
            next: { message: "Waiting for approval" }, href });
          fields.hidden = true;
          reverse.disabled = true;
          note.textContent = "Reversal requested. Waiting for approval.";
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
  inspectionState(receipt, inspection) {
    if (receipt.status !== "posted") return "";
    if (receipt.inspection === "pending") {
      if (receipt.can_inspect && inspection) return this.inspectionForm(receipt);
      if (receipt.inspect_blocked) return UI.callout("warning", "To inspect", this.esc(receipt.inspect_blocked));
      return UI.callout("info", "To inspect", "The quality team inspects these goods before they go into stock.");
    }
    if (!["passed", "failed"].includes(receipt.inspection)) return "";
    const lines = receipt.lines.filter((line) => line.accepted != null).map((line) => `<li>${this.esc(line.name)}: ${
      this.qty(line.accepted, line.uom)} accepted into stock${Number(line.excess) > 0 ? `, ${this.qty(line.excess, line.uom)} held above the order` : ""}${Number(line.rejected) > 0
      ? `, ${this.qty(line.rejected, line.uom)} rejected (${this.esc(line.reason || "no reason given")}) and moved to blocked stock` : ""}</li>`).join("");
    const rejected = receipt.inspection === "failed";
    return UI.callout(rejected ? "warning" : "success", rejected ? "Inspection recorded: some goods rejected" : "Inspection recorded: all goods accepted",
      `<ul class="u-list">${lines}</ul>${rejected ? "<div>Rejected goods wait in blocked stock for a hold decision.</div>" : ""}`);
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
    return `<section class="card" id="inspectionForm">
      <div class="card-head"><h2 class="card-title">Quality inspection</h2></div>
      <div class="table-wrap"><table class="data-table" aria-label="Inspection">
        <thead><tr><th>Item</th><th class="num">Received</th><th class="num">Accepted</th><th class="num">Rejected</th><th>Reason for rejection</th><th>Check</th></tr></thead>
        <tbody>${rows}</tbody></table></div>
      <div class="card-body"><div id="inspectNote" class="field-error" role="alert"></div>
        <p class="cell-muted">Rejected goods move to blocked stock for a hold decision.</p>
      </div>
    </section>`;
  },

  /** Quantities in ten-thousandths, so the add-up check is exact (the server checks it again). */
  units(value) {
    const parts = /^(-?)([0-9]*)(?:\.([0-9]+))?(?:e([+-]?[0-9]+))?$/i.exec(String(value ?? ""));
    if (!parts) return 0n;
    const [, sign, whole, fraction = "", exponent = "0"] = parts;
    const shift = 4 - fraction.length + Number(exponent);
    if (Math.abs(shift) > 320) return 0n;
    const digits = BigInt((whole + fraction) || "0");
    const scaled = shift >= 0 ? digits * 10n ** BigInt(shift) : digits / 10n ** BigInt(-shift);
    return sign ? -scaled : scaled;
  },

  unitText(units) {
    return formatQty(`${units / 10000n}.${String(units % 10000n).padStart(4, "0")}`);
  },

  /** Whether a line's accepted and rejected add up to the received quantity, shown as the person types. */
  checkInspectionLine(row) {
    const accepted = row.querySelector(".insp-acc").value;
    const rejected = row.querySelector(".insp-rej").value;
    const ok = accepted !== "" && rejected !== "" && [...row.querySelectorAll(".insp-acc, .insp-rej")].every((input) => input.validity.valid) &&
      this.units(accepted) + this.units(rejected) === this.units(row.dataset.received);
    // a check of what was typed, not a status: plain words, the miss in the error colour
    row.querySelector(".insp-check").innerHTML = ok ? '<span class="cell-muted"><i class="ti ti-check" aria-hidden="true"></i> Adds up</span>'
      : `<span class="field-error">Must add up to ${this.esc(UI.quantity(row.dataset.received, row.dataset.uom, 4))}</span>`;
    return ok;
  },

  wireInspection(container, receipt) {
    const form = container.querySelector("#inspectionForm");
    if (!form) return;
    const rows = [...form.querySelectorAll("tr[data-insp-line]")];
    const note = form.querySelector("#inspectNote");
    rows.forEach((row) => this.checkInspectionLine(row));
    form.addEventListener("input", (event) => {
      const row = event.target.closest("tr[data-insp-line]");
      if (!row) return;
      // typing one figure fills in the other, so the line adds up to what was received
      const other = event.target.matches(".insp-acc") ? ".insp-rej" : event.target.matches(".insp-rej") ? ".insp-acc" : "";
      const rest = this.units(row.dataset.received) - this.units(event.target.value);
      if (other && event.target.value !== "" && event.target.validity.valid && rest >= 0n) {
        row.querySelector(other).value = this.unitText(rest);
      }
      this.checkInspectionLine(row);
    });
    const confirm = container.querySelector("#inspectConfirm"); // on the trail card's status line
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
        title: `Confirm the inspection of ${receipt.id}?`, danger: rejecting,
        message: `${words}. The receipt will show the quantities released to stock and any excess held.${rejecting ? " Rejected goods go to blocked stock for a hold decision." : ""}`,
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
        note.textContent = OpsKit.errorText(result.data, "The inspection was not recorded.");
        return;
      }
      UI.actionToast({ number: receipt.id, outcome: "inspection recorded",
        next: { message: rejecting ? "Rejected goods moved to blocked stock" : "Accepted goods released to stock" },
        href: this.recordHref(receipt.id, "history") });
      if (form.isConnected) await this.renderDetail(container, receipt.id, true);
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
      const step = (hold) => UI.nextStep(ReturnsView.holdChoices(hold).length || ReturnsView.holdReviewLink(hold) ? "Review" : "View",
        { href: ReturnsView.holdHref(hold) });
      box.innerHTML = `<section class="card u-mt-3"><div class="card-head"><div><h2 class="card-title">Stock on hold</h2></div></div>${UI.dataTable({
        label: "Stock on hold", worklist: true, empty: "Nothing is on hold",
        columns: [{ key: "item", label: "Item" }, { key: "held", label: "Held", type: "qty" }, { key: "left", label: "Still held", type: "qty" },
          { key: "reason", label: "Reason", width: 200 }, { key: "quality", label: "Status", type: "status" }, UI.nextStepColumn()],
        rows: holds.map((hold, at) => ({ key: String(hold.id ?? `${hold.item_code}-${at}`), cells: {
          item: UI.tableText(`${hold.item_name} · ${hold.item_code}`),
          held: this.qty(hold.qty, hold.uom), left: this.qty(hold.left_qty, hold.uom),
          reason: UI.tableText(hold.reason || "—"),
          quality: OpsKit.status(this.QUALITY[hold.quality] || String(hold.quality || "").replace(/_/g, " "), { act: hold.quality === "blocked", tone: "blocked" }),
          actions: step(hold) } })),
      })}</section>`;
      UI.bindTable(box);
    } catch {
      if (box.isConnected) box.innerHTML = UI.recordEmpty("Stock on hold could not load.");
    }
  },
};
