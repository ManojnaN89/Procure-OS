/** Purchase order worklist, preview and record. Figures and available actions come from the server. */
const PurchaseOrdersView = {
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  backLink() {
    return Router.context?.menu ? "" : UI.backLink("#/purchase-orders", "Purchase orders");
  },

  async render(container, params) {
    if (params && params.id) return this.renderDetail(container, params.id);
    return this.renderList(container, params);
  },

  // ------------------------------------------------------------------ the register

  /**
   * The register's views, one tab each: what is open, what the delivery dates say (due this week, late), what waits for
   * the supplier or for approval, and "All" last. The view a person last chose is remembered.
   */
  VIEWS: [
    { key: "open", label: "Open", test: (r) => !PurchaseOrdersView.FINISHED.includes(String(r.status)) },
    {
      key: "week", label: "Due this week", emptyTitle: "Nothing is due this week",
      test: (r) => PurchaseOrdersView.expectsGoods(r) && PurchaseOrdersView.dueWithin(r, 7) && !r.deliveryLate,
    },
    { key: "late", label: "Late", test: (r) => PurchaseOrdersView.expectsGoods(r) && (r.deliveryLate || r.delivery?.risk?.length),
      emptyTitle: "No deliveries are late" },
    { key: "answer", label: "Supplier to confirm", test: (r) => r.supplier_answer_pending, emptyTitle: "Every supplier has confirmed" },
    {
      key: "approve", label: "Awaiting approval", test: (r) => ["pending", "submitted"].includes(String(r.status)),
      emptyTitle: "Nothing is waiting for approval",
    },
    { key: "all", label: "All", test: () => true },
  ],

  FINISHED: ["received", "closed", "cancelled", "rejected"],

  /** True while goods are still expected from the supplier. */
  expectsGoods(r) {
    return ["sent", "acknowledged", "part_received"].includes(String(r.status)) && !r.held;
  },

  dueWithin(r, days) {
    if (!r.deliveryDue) return false;
    const today = new Date(); today.setHours(0, 0, 0, 0);
    const due = new Date(`${r.deliveryDue}T00:00:00`);
    const gap = Math.round((due - today) / 86400000);
    return gap >= 0 && gap <= days;
  },

  VIEW_KEY: "procureos_purchase_orders_view",

  savedView() {
    try { return localStorage.getItem(this.VIEW_KEY); } catch { return null; }
  },

  rememberView(key) {
    try { localStorage.setItem(this.VIEW_KEY, key); } catch { /* storage blocked; the tab still works */ }
  },

  async renderList(container, params = {}) {
    const context = Router.context;
    if (context?.tab?.key === "purchase-orders") context.tab = { ...context.tab, label: "Purchase orders" };
    const wanted = params.tab || this.savedView();
    this.view = this.VIEWS.some(({ key }) => key === wanted) ? wanted : "open";
    this.mine = params.mine === "1";
    this.rows = null;
    container.innerHTML = `
      <div class="page-header page-header-row"><h1>Purchase orders</h1></div>
      <div class="buying-list-tools"><div id="poViews"></div>
        <div class="table-toolbar">${UI.mineSwitch("Buyer", this.mine)}
          <label class="table-search"><span class="sr-only">Search orders</span>
            <input id="listSearch" type="search" placeholder="Search orders" value="${this.esc(params.search)}"></label>
        </div>
      </div>
      <div id="poBulkNote" class="note-line" role="status"></div>
      <div id="tableWrap">${UI.skeletonRows(4, "Loading purchase orders")}</div>
`;
    UI.bindSearch(container.querySelector("#listSearch"), (query) => {
      Router.rememberFilters({ search: query || null });
      this.listTable?.search(query);
    });
    UI.bindMineSwitch(container, (on) => {
      this.mine = on;
      Router.rememberFilters({ mine: on ? "1" : null });
      if (this.rows) this.drawRows();
    });
    await this.loadRegister();
    const table = container.querySelector("#tableWrap");
    if (table) this.watchSupplierStages(table, () => this.loadRegister(), () => this.supplierStages(),
      () => this.registerStages, () => Boolean(document.querySelector(".suite-confirm[open]")));
  },

  supplierStages(no) {
    const query = no ? `?order=${encodeURIComponent(no)}` : "";
    return API.getJSON(`/api/supplier-order-stages${query}`).catch(() => null);
  },

  watchSupplierStages(root, refresh, read, current, busy = () => false) {
    const turn = Router.turn;
    const check = async () => {
      if (Router.turn !== turn || !root.isConnected) return;
      if (!document.hidden && !busy()) {
        const stages = await read();
        if (stages && root.isConnected && Router.turn === turn && !busy()
            && JSON.stringify(stages) !== JSON.stringify(current())) {
          await refresh();
          if (!root.isConnected || Router.turn !== turn) return;
        }
      }
      setTimeout(check, 30000);
    };
    setTimeout(check, 30000);
  },

  async loadRegister() {
    const wrap = document.getElementById("tableWrap");
    if (!wrap) return;
    try {
      const tab = this.view;
      const [orders, worklist, inbound, stages] = await Promise.all([
        API.listPurchaseOrders(),
        ["late", "answer"].includes(tab) ? API.getJSON(`/api/purchase-orders?tab=${tab}`) : [],
        Auth.can("grn.create", "po.create", "grn.inspect")
          ? API.getJSON("/api/receiving/waiting").catch(() => null) : null,
        this.supplierStages(),
      ]);
      if (!wrap.isConnected || this.view !== tab) return;
      const deliveries = new Map((inbound || []).map((order) => [order.id, order]));
      this.lateAvailable = Array.isArray(inbound) || orders.some((order) => order.delivery);
      this.registerStages = stages;
      const matches = this.VIEWS.find(({ key }) => key === tab)?.test;
      this.rows = [...new Map([...orders, ...worklist.filter(matches || (() => false))].map((order) => [order.id, order])).values()].map((order) => {
        const delivery = deliveries.get(order.id);
        const dates = (delivery?.lines || []).map((line) => line.due).filter(Boolean).sort();
        return {
          ...order,
          supplierStage: stages?.[order.id],
          deliveryLate: Boolean(order.delivery?.days_late || delivery?.lines.some((line) => line.late)),
          deliveryDue: order.delivery?.due || dates[0],
          dispatchReported: Boolean(order.delivery?.dispatched || delivery?.dispatches?.length),
          inboundLines: delivery?.lines,
        };
      });
      this.drawRows();
      Nav.loadBuyerCounts();
    } catch (error) {
      if (wrap.isConnected) wrap.innerHTML = error.status === 403
        ? UI.noAccess({ what: "purchase orders", error }) : UI.errorState({ title: "Purchase orders could not load" });
    }
  },

  drawRows() {
    const wrap = document.getElementById("tableWrap");
    const tabs = document.getElementById("poViews");
    if (!wrap || !tabs) return;
    const rows = this.mine ? this.rows.filter((row) => row.mine) : this.rows;
    const views = this.VIEWS;
    const view = views.find((item) => item.key === this.view) || views.find((item) => item.key === "open");
    tabs.innerHTML = UI.filterChips({
      label: "Order views",
      items: views.map(({ key, label, test }) => ({ key, label, count: rows.filter(test).length, active: key === view.key })),
    });
    UI.bindFilterChips(tabs, async (key) => {
      const reload = [this.view, key].some((tab) => ["late", "answer"].includes(tab));
      this.view = key;
      this.rememberView(key);
      Router.rememberFilters({ tab: key });
      if (reload) await this.loadRegister();
      else this.drawRows();
      tabs.querySelector(`[data-filter-key="${key}"]`)?.focus();
    });
    const shown = rows.filter(view.test);
    const approved = (r) => String(r.status) === "approved" && !r.held;
    const canSend = (order) => approved(order) && !order.sending;
    const bulk = Auth.can("po.send") && shown.some(canSend) ? UI.bulkBar({
      actions: '<button type="button" class="btn btn-sm" id="poSendSelected">Send selected</button>',
    }) : "";
    const list = UI.dataTable({
      label: "Purchase orders", select: !!bulk, open: true, minWidth: 940,
      columns: [
        { key: "order", label: "PO no.", width: 185 },
        { key: "supplier", label: "Supplier", width: 135 },
        { key: "item", label: "Item", width: 130 },
        { key: "qty", label: "Qty", numeric: true, width: 75 },
        { key: "amount", label: "Value", numeric: true, width: 100 },
        { key: "due", label: "Delivery", width: 130 },
        { key: "status", label: "Status", width: 190 },
        { key: "actions", label: "Action", width: 85 },
      ],
      rows: shown.map((r) => {
        const first = r.first_item || r.inboundLines?.[0];
        const more = r.line_count > 1 ? ` + ${r.line_count - 1} more` : "";
        const action = this.rowAction(r);
        return {
          key: r.id, selectable: canSend(r),
          values: { amount: r.amount, order: r.id, supplier: r.supplier, due: r.deliveryDue, qty: first?.qty },
          cells: {
            order: `<button class="suite-record" type="button" data-row-open>${`<span style="font-weight:500">${UI.tableText(r.id, "suite-record-name")}</span>`}</button>` + (r.autopilot_release?.can_undo ? this.autopilotLine(r) : ""),
            supplier: UI.tableText(r.supplier || "—"),
            item: UI.tableText(first?.name ? first.name + more : "—"),
            qty: first?.qty ? this.esc(UI.quantity(first.qty, first.uom)) : "—",
            amount: UI.wholeMoney(r.amount),
            due: this.dueCell(r),
            status: this.statusCell(r, view.key),
            actions: action ? `<button type="button" class="btn btn-sm" data-po-action="${action.key}">${action.label}</button>${
              ["remind", "followup"].includes(action.key) && r.reminded_at ? `<div class="cell-muted">${this.remindedWords(r.reminded_at)}</div>` : ""}` : "",
          },
        };
      }),
      empty: view.emptyTitle || "No purchase orders",
      emptyActions: !rows.length && Auth.can("rfq.create", "rfq.send", "po.approve", "contract.manage", "contract.activate", "audit.view")
        ? '<a class="btn btn-sm" href="#/rfqs">Open quotations</a>' : "",
    });
    wrap.innerHTML = `<div>${bulk}${list}</div>${shown.length === 500 ? '<div class="card-foot cell-muted">First 500 records</div>' : ""}`;
    const byNumber = new Map(shown.map((order) => [order.id, order]));
    const button = wrap.querySelector("#poSendSelected");
    this.listTable = UI.bindTable(wrap.firstElementChild, {
      onOpen: (key) => { location.hash = this.href({ id: key }); },
      onSelection: (keys) => { if (button) button.disabled = !keys.length; },
    });
    this.listTable.search(document.getElementById("listSearch")?.value || "");
    wrap.querySelectorAll("[data-po-action]").forEach((action) => action.addEventListener("click", () => {
      const key = action.closest("tr").dataset.rowKey;
      if (action.dataset.poAction === "send") {
        UI.confirmInline(action, {
          question: `Send ${key} to ${byNumber.get(key)?.supplier || "the supplier"}?`,
          onYes: () => this.sendSelectedOrders([key]),
        });
      } else if (["remind", "followup"].includes(action.dataset.poAction)) this.remindFromList(action, key);
      else location.hash = this.actionHref(action.dataset.poAction, key);
    }));
    wrap.querySelectorAll("[data-po-undo]").forEach((undo) => this.wireUndo(undo, byNumber.get(undo.closest("tr").dataset.rowKey),
      () => this.loadRegister()));
    if (button) button.onclick = () => {
      const keys = this.listTable.selected();
      const description = keys.length === 1 ? `${keys[0]} for ${UI.money(rows.find((r) => r.id === keys[0]).amount, true)}` : plural(keys.length, "order");
      if (keys.length) UI.confirmInline(button, {
        question: `Send ${description} to ${keys.length === 1 ? "the supplier" : "their suppliers"}?`,
        onYes: () => this.sendSelectedOrders(keys),
      });
    };
  },

  /** The order's one status in words: the supplier's answer while it is open, the shortfall once goods arrive. */
  statusWords(r) {
    const status = this.displayStatus(r);
    const stage = r.supplierStage;
    const d = r.delivery;
    if (r.held) return ["On hold", "held"];
    if (status === "cancelled" && stage?.kind === "decline") return [SUPPLIER_CONFIRMATION.declined.label, "blocked"];
    if (["pending", "submitted"].includes(status)) return ["Awaiting approval", "waiting"];
    if (status === "approved") return [r.sending ? "Sending to supplier" : "Ready to send", "info"];
    if (["sent", "acknowledged", "part_received"].includes(status) && d?.part_received && d.received_lines < d.active_lines) {
      const short = d.short ? `${formatQty(d.short)} ${UI.unit(d.uom)}` : plural(d.short_lines, "item");
      return [partialStatus(short), "waiting"];
    }
    const confirmation = (status === "sent" || status === "acknowledged") && supplierConfirmation(r);
    if (confirmation) {
      const change = r.answer?.change && confirmation.key === "pending";
      const key = change ? "change" : confirmation.key;
      return [change ? "Change asked" : confirmation.label, { pending: "waiting", confirmed: "done" }[key] || "blocked"];
    }
    if (status === "received") return ["Received", "done"];
    return [Terms.plain(status), ["cancelled", "rejected"].includes(status) ? "blocked" : "draft"];
  },

  /** A tab that already names the state does not repeat it as a chip: the row says who or what it waits for. */
  statusCell(r, tab) {
    const [label, tone] = this.statusWords(r);
    if (tab === "approve") return UI.tableText(r.waiting_for ? `Waiting for ${r.waiting_for}` : "Waiting for an approver");
    if (tab === "answer" && label === "Supplier to confirm") {
      const days = r.answer?.days_waiting;
      return UI.tableText(days ? `Sent ${plural(days, "day")} ago` : `Sent ${UI.date(r.sent_at, { short: true })}`);
    }
    if (tab === "hold") return UI.tableText("Price hold: a buyer reviews it");
    return UI.statusChip(label, tone);
  },

  dueCell(r) {
    if (!r.deliveryDue) return "—";
    const late = r.delivery?.days_late;
    return `${UI.date(r.deliveryDue, { short: true })}${late ? ` <span class="u-danger">· ${late}d late</span>` : ""}`;
  },

  /** One word: the next step for this row, or none. Clicking the row opens the order. */
  rowAction(r) {
    const status = this.displayStatus(r);
    if (r.held) return Auth.can("po.send", "po.create") ? { key: "review", label: "Review" } : null;
    if (["pending", "submitted"].includes(status)) return Auth.can("po.approve") ? { key: "approve", label: "Approve" } : null;
    if (status === "approved") return Auth.can("po.send") && !r.sending ? { key: "send", label: "Send" } : null;
    const goods = ["acknowledged", "part_received"].includes(status);
    if (status === "sent" && Auth.can("po.send")) {
      return r.supplier_change_pending ? { key: "review", label: "Review" } : { key: "remind", label: "Remind" };
    }
    if (goods && Auth.can("grn.create")) return { key: "receive", label: "Receive" };
    if (goods && r.deliveryLate && Auth.can("po.send")) return { key: "followup", label: "Follow up" };
    return null;
  },

  /** The latest reminder to the supplier, from Autopilot or from a buyer. */
  lastReminder(po) {
    return [po.delivery_reminded_at, ...(po.reminders || []).map((r) => r.at)].filter(Boolean).sort().at(-1) || "";
  },

  /** "Reminded today" / "Reminded 2d ago": the last reminder a person sent from here. */
  remindedWords(at) {
    if (!at) return "";
    const days = Math.max(0, Math.round((Date.parse(new Date().toDateString()) - Date.parse(new Date(at).toDateString())) / 864e5));
    return days ? `Reminded ${days}d ago` : "Reminded today";
  },

  /** Ask the server to email the supplier (Follow up = delivery, Remind = order); it refuses a second one on the same day. */
  async sendReminder(no, kind) {
    const res = await API.postJSON(`/api/purchase-orders/${encodeURIComponent(no)}/remind`, { kind });
    if (!res.ok) throw new Error(this.detail(res.data, "The reminder was not sent."));
    UI.actionToast({ number: no, outcome: "reminder sent", detail: res.data.sent_to, href: this.href({ id: no }) });
  },

  /** Row "Remind" / "Follow up": confirm, then the platform sends the email. */
  async remindFromList(button, key) {
    const kind = button.dataset.poAction === "remind" ? "order" : "delivery";
    // a dialog, not an inline question: the Action column is too narrow to hold one
    if (!await UI.confirmAction({ title: `Email a reminder for ${key}?`, confirmLabel: "Send reminder" })) return;
    try {
      await this.sendReminder(key, kind);
      await this.loadRegister();
    } catch (error) {
      UI.toast(error.message, "error");
    }
  },

  actionHref(action, no) {
    const id = encodeURIComponent(no);
    if (action === "receive") return `#/receiving/${id}`;
    return `#/purchase-orders/${id}${["remind", "followup", "review"].includes(action) ? "?tab=supplier" : ""}`;
  },

  supplierAnswerChip(answer) {
    if (!answer) return UI.tableText("No data yet", "cell-muted");
    if (answer.change) return UI.statusChip(answer.change.kind === "date" && answer.change.new_value
      ? `Asks for ${UI.date(answer.change.new_value)}` : answer.change.kind === "decline" ? "Declined" : "Change requested", "blocked");
    if (answer.accepted) return UI.statusChip("Accepted", "done");
    if (!answer.sent) return UI.statusChip("Not sent yet", "draft");
    return UI.statusChip(answer.days_waiting ? `No answer · ${plural(answer.days_waiting, "day")}` : "Not answered yet", "waiting");
  },

  supplierStageMarkup(order) {
    const stage = order.supplierStage;
    if (!stage) return this.supplierAnswerChip(order.answer);
    const when = UI.dateTime(stage.answered_at || stage.sent_at);
    const change = stage.new_value && {
      date: `Delivery on ${UI.date(stage.new_value)}`,
      qty: `Quantity ${formatQty(stage.new_value)}`,
      price: `Unit price ${UI.money(stage.new_value, true)}`,
    }[stage.change_kind];
    const detail = [change && `Line ${stage.line_no} · ${change}`, stage.reason,
      stage.change_status === "rejected" && stage.status === "sent" && "Waiting for a fresh answer"].filter(Boolean).join(" · ");
    const promise = stage.promised_date ? ` (delivery ${UI.date(stage.promised_date)})` : "";
    const summary = {
      accept: `Accepted by supplier ${when}${promise}`,
      change: `Change asked ${when}`,
      decline: `Declined ${when}`,
    }[stage.kind] || `Sent to ${order.supplier || "supplier"} ${when}`;
    const next = !stage.kind && stage.status === "sent" ? "Waiting for the supplier to accept" : detail;
    return `<div class="${["change", "decline"].includes(stage.kind) ? "u-danger" : ""}">${this.esc(summary)}</div>
      ${next ? `<div class="cell-muted">${this.esc(next)}</div>` : ""}`;
  },

  deliveryChip(order) {
    const d = order.delivery;
    if (!d) return UI.tableText("No data yet", "cell-muted");
    if (d.active_lines && d.received_lines === d.active_lines) {
      const received = d.received == null ? plural(d.received_lines, "item")
        : `${formatQty(d.received, d.uom)} of ${UI.quantity(d.ordered, d.uom)}`;
      return UI.statusChip(`Received ${received}`, "done");
    }
    if (d.days_late) return UI.statusChip(`Late ${plural(d.days_late, "day")}`, "blocked");
    if (order.dispatchReported) return UI.statusChip("On the way", "info");
    if (d.part_received) return UI.statusChip("Part received", "waiting");
    return order.answer?.sent ? UI.statusChip("No dispatch reported", "draft") : "—";
  },

  autopilotLine(order) {
    const release = order.autopilot_release;
    if (!release && order.automatic_issue !== "autopilot") return "";
    const state = release?.state === "sent" && order.automatic_issue === "human"
      ? `Approved by ${this.tierLabel(order.human_approval_role)} · sent automatically`
      : (release?.state === "sent" || order.touchless) && order.automatic_issue === "autopilot" ? "Issued by Autopilot"
      : release?.state === "sent" ? "Sent automatically"
      : ["held", "releasing", "awaiting_approval"].includes(release?.state) ? "Prepared by Autopilot"
      : release ? `Autopilot · ${this.words(release.state)}` : "";
    if (!state) return "";
    return `<div class="cell-muted"><i class="ti ti-sparkles" aria-hidden="true"></i> ${this.esc(state)}${release?.can_undo ?
      ` · Undo until ${UI.dateTime(release.until)} <button type="button" class="btn btn-sm" data-po-undo>Undo</button>` : ""}</div>`;
  },

  wireUndo(button, order, refresh) {
    button?.addEventListener("click", () => {
      const reason = window.prompt("Why are you undoing this Autopilot order?")?.trim();
      if (!reason) return;
      UI.confirmInline(button, { question: `Undo ${order.id}?`, onYes: async () => {
        const res = await API.postJSON(`/api/purchase-orders/${encodeURIComponent(order.id)}/undo`,
          { version: order.autopilot_release.version, reason });
        if (!res.ok) throw Error(this.detail(res.data, "The order could not be undone."));
        UI.actionToast({ number: order.id, outcome: "Autopilot order undone", next: { message: "Buyer reviews the order" },
          href: this.href(order) });
        await refresh();
      } });
    });
  },

  listNextStep(r) {
    if (r.held) return "Review price hold";
    if (r.sending) return "Sending to supplier";
    const stage = r.supplierStage;
    if (stage?.kind === "decline" && stage.change_status === "accepted"
        && this.displayStatus(r) === "cancelled") return "Choose another supplier";
    if (stage?.change_status === "proposed") return "Buyer reviews the supplier's answer";
    if (stage?.change_status === "waiting_approval") return "Approver reviews the change";
    if (this.displayStatus(r) === "sent" && stage?.kind && stage.change_status !== "rejected") return "Buyer follows up";
    return ({
      draft: "Prepare order",
      pending: "Approve order", submitted: "Approve order", approved: "Send to supplier",
      sent: "Supplier confirmation", acknowledged: "Receive goods", part_received: "Receive balance",
    })[this.displayStatus(r)] || "View activity";
  },

  owner(po) {
    const status = this.displayStatus(po);
    if (po.held || po.hold_reason) return po.waiting_for || po.buyer_name || "Buyer";
    if (po.supplierStage?.change_status === "waiting_approval") return "Approver";
    if (po.supplierStage?.change_status === "proposed") return po.buyer_name || "Buyer";
    if (status === "sent" && po.supplierStage?.kind && po.supplierStage.change_status !== "rejected") return po.buyer_name || "Buyer";
    if (status === "sent") return po.supplier;
    if (["acknowledged", "part_received"].includes(status)) return "Stores";
    return po.waiting_for || po.buyer_name || po.approver || "Buyer";
  },

  href(po) {
    return `#/purchase-orders/${encodeURIComponent(po.id)}`;
  },

  async sendSelectedOrders(keys) {
    const note = document.getElementById("poBulkNote");
    const sent = [];
    const refused = [];
    for (const key of keys) {
      const id = encodeURIComponent(key);
      try {
        const order = await API.getPurchaseOrder(id);
        if (!order.can_send) throw new Error("Order is no longer ready to send");
        const result = await API.postJSON(`/api/purchase-orders/${id}/send`, {});
        if (!result.ok) throw new Error(this.detail(result.data, "Order could not be sent"));
        if (result.data.status !== "sent") {
          throw new Error(result.data.send_error ? `Sending failed: ${result.data.send_error}` : "Waiting to send");
        }
        sent.push({ number: key, sentTo: result.data.sent_to || order.supplier });
      } catch (error) {
        refused.push(`${key}: ${error.message || "Order could not be sent"}`);
      }
    }
    if (sent.length === 1) {
      const { number, sentTo } = sent[0];
      UI.actionToast({ number, outcome: "sent", detail: sentTo, next: { message: "Waiting for supplier acknowledgement" },
        href: `#/purchase-orders/${encodeURIComponent(number)}` });
    } else if (sent.length) {
      UI.toast(`${plural(sent.length, "order")} sent · Waiting for supplier acknowledgement`, "success", "#/purchase-orders?tab=supplier");
    }
    if (!note.isConnected) return;
    await this.loadRegister();
    note.textContent = [`${sent.length} sent`, ...refused].join(" · ");
  },

  TIER_LABEL: { buyer: "Buyer", purchase_manager: "Purchase manager", purchase_head: "Purchase head", director: "Director", cfo: "CFO" },

  /** A tier in words, in capitals the way a title is written; "Touchless" is said once, by its badge. */
  tierLabel(tier) {
    const raw = String(tier || "").replace(/_/g, " ").trim().toLowerCase();
    return this.TIER_LABEL[tier] || raw.charAt(0).toUpperCase() + raw.slice(1);
  },

  detailTierLabel(tier) {
    return tier === "purchase_manager" ? "Manager" : this.tierLabel(tier);
  },

  // ------------------------------------------------------------------ the document

  async renderDetail(container, id, refresh = false) {
    UI.loadStyles("/css/record-page.css", "/css/po-detail.css");
    const routeTurn = Router.turn;
    if (!refresh) container.innerHTML = `
      <div class="page-header">
        ${this.backLink()}
        <h1>${UI.documentNumber(id)}</h1>
      </div>
      <div class="card"><div class="card-body">${UI.loadingState(5, "Loading the purchase order…")}</div></div>`;
    let po;
    let controls = null;
    try {
      po = await API.getPurchaseOrder(encodeURIComponent(id));
      if (!container.isConnected || routeTurn !== Router.turn) return;
      if (po.sending) setTimeout(() => {
        if (container.isConnected && routeTurn === Router.turn) this.renderDetail(container, id, true);
      }, 3000);
      if (po.delivery_view) return PoDeliveryView.render(container, po);
      let stages, ppv;
      [controls, stages, ppv] = await Promise.all([
        this.controls(id), this.supplierStages(id),
        po.can_read_evidence ? PriceVariance.read("purchase-orders", id) : null,
      ]);
      po.ppv = ppv;
      po.supplierStage = stages?.[po.id];
    } catch (error) {
      if (!container.isConnected || routeTurn !== Router.turn) return;
      container.innerHTML = `
        <div class="page-header">${this.backLink()}<h1>${UI.documentNumber(id)}</h1></div>
        ${error && error.status === 403
          ? UI.noAccess({ what: "this purchase order", error })
          : UI.errorState({ title: "This purchase order could not load", text: "It may not exist. Reload the page to try again." })}`;
      return;
    }
    if (!container.isConnected || routeTurn !== Router.turn) return;
    container.innerHTML = this.document(po, controls);
    const page = container.querySelector(".suite-object");
    if (page) this.watchSupplierStages(page, () => this.renderDetail(container, id, true), () => this.supplierStages(po.id),
      () => po.supplierStage ? { [po.id]: po.supplierStage } : {},
      () => Boolean(document.querySelector("dialog[open]") || container.querySelector("#poReopenForm:not([hidden]), #poConfirmationForm:not([hidden]), #poChangeForm:not([hidden])")
        || container.contains(document.activeElement) && document.activeElement.matches("input, textarea, select")));
    this.wireUndo(container.querySelector("[data-po-undo]"), po, () => {
      if (routeTurn === Router.turn) return this.renderDetail(container, id, true);
    });
    this.wire(po, controls, container, () => {
      if (routeTurn === Router.turn) return this.renderDetail(container, id, true);
    });
    this.wireLines(container);
    void this.mountDocuments(po, container);
    DocTimeline.mount(container.querySelector("[data-po-history]"), `/api/purchase-orders/${id}/timeline`, "Nothing has happened to this order yet.");
    const thread = container.querySelector("[data-po-messages]");
    if (thread) void MessageThread.mount(thread, {
      path: `/api/purchase-orders/${id}`, ref: po.id, label: "order",
      onCount: (count) => this.setTabCount("messages", count),
    });
    this.wireExtras(po, controls || {}, container);
    void this.mountSupplierDetails(container, po);
    this.mountSupplierAnswer(po, container, () => {
      if (routeTurn === Router.turn) return this.renderDetail(container, id, true);
    });
    if (po.can_track && refresh) TrackView.attach(container, "purchase-orders", id);
  },

  /** `GET /controls` is optional for drawing: a person who may not change an order still reads the document. */
  async controls(id) {
    try {
      const res = await Auth.fetch(`${API.base}/api/purchase-orders/${encodeURIComponent(id)}/controls`);
      return res.ok ? await res.json() : {};
    } catch {
      return {};
    }
  },

  document(po, c) {
    const controls = c || {};
    const actions = this.decisionParts(po, controls);
    const lines = (po.lines || []).filter((line) => line.status !== "cancelled");
    const due = po.delivery_due || lines.map((line) => line.due).filter(Boolean).sort()[0];
    const canMessage = Auth.can("po.send") && Boolean(po.sent_at);
    const tabs = [
      { key: "order", label: "Items", count: po.lines?.length, html: this.linesCard(po) },
      { key: "supplier", label: "Delivery", html: this.deliveryTab(po, controls) },
      { key: "documents", label: "Documents", html: this.documentsTab(po) },
      { key: "messages", label: "Messages", html: canMessage ? '<div id="poMessages" data-po-messages></div>' : "" },
      { key: "versions", label: "History", html: '<div class="card" data-po-history></div>' },
    ];
    const requested = Router.context?.params?.tab;
    const legacy = { invoices: "documents", lines: "order", history: "versions", approval: "versions", delivery: "supplier" };
    const active = this.tabOf?.id === po.id ? this.tabOf.key : legacy[requested] || requested;
    const status = po.delivery_days_late ? UI.statusChip("Delivery late", "blocked")
      : po.invoice_progress?.paid && po.closure?.supply_done ? UI.statusChip("Paid", "done")
        : po.invoice_progress?.entered && po.closure?.supply_done ? UI.statusChip("Invoiced", "info") : this.orderStatusChip(po);
    const supplier = this.esc(po.supplier || "");
    const received = lines.length ? this.esc(this.receivedWords(po)) : "";
    const facts = [
      ["Waiting for", ["pending", "submitted"].includes(String(po.status)) && po.waiting_for ? this.esc(po.waiting_for) : ""],
      ["Delivery to", this.esc(po.ship_to_name || "")],
      ["Payment terms", this.esc(po.terms?.payment || Terms.payment(po.payment_terms) || "")],
      ["Next delivery", due ? UI.date(due) : ""],
    ].map(([label, value]) => value && `${label} <b>${value}</b>`).filter(Boolean);
    if (po.sent_at) facts.push(`<b>${this.esc(this.confirmationWords(po))}${Number(po.version) > 1 ? ` · version ${this.esc(po.version)}` : ""}</b>`);
    if (received) facts.push(`<b>${received}</b>`);
    const sendStatus = actions.primary;
    return `${this.backLink()}<div class="rec-page suite-object po-record">
      <header class="card rec-head"><div>
        <div class="rec-head-title"><h1 data-raw-document="${this.esc(po.id)}">${UI.documentNumber(po.id, { showType: false })}
          · ${supplier} · ${UI.money(po.total, true)}</h1>${status}</div>
        <p class="rec-head-line po-from">${this.createdFrom(po)}</p>
        <p class="rec-head-line">${facts.join(" · ")}</p></div>
        <div class="rec-head-actions">${sendStatus}${actions.secondary}</div>
      </header>
      <section class="card" id="poFlow">${this.trail(po)}</section>
      ${actions.fields}
      <div id="poNoteHome"><div id="poChangeNote" class="field-error" role="status" hidden></div></div>
      ${this.actionAreas(po)}
      <div id="poExtra"></div>
      <section class="card rec-doc-tabs">${UI.tabs("poTabs", tabs, active)}</section>
    </div>`;
  },

  /** "Created from Requisition PR-1, PR-2 via RFQ RFQ-1": only what exists, every request the order serves. */
  createdFrom(po) {
    const requests = po.request_nos?.length ? po.request_nos : [po.request_no].filter(Boolean);
    const link = (no, href) => UI.documentNumber(no, { href, showType: false });
    const parts = [
      requests.length && `${requests.length > 1 ? "Requisitions" : "Requisition"} ${requests.map((no) => link(no,
        Auth.can("request.view", "request.create", "audit.view") ? `#/requisitions/${encodeURIComponent(no)}` : "")).join(", ")}`,
      po.rfq_no && `RFQ ${link(po.rfq_no, this.rfqLink(po))}`,
      !po.rfq_no && po.contract_code && `Contract ${link(po.contract_code, this.contractHref(po))}`,
    ].filter(Boolean);
    if (!parts.length) return "";
    return `<span class="po-from-label">Created from</span> ${parts.join(' <span class="po-from-label">via</span> ')}`;
  },

  confirmationWords(po) {
    const state = supplierConfirmation(po);
    if (!state) return "Not sent yet";
    return state.key === "confirmed" && po.acknowledged_at
      ? `${state.label} · ${UI.date(po.acknowledged_at, { short: true })}` : state.label;
  },

  receivedWords(po) {
    const lines = (po.lines || []).filter((line) => line.status !== "cancelled");
    if (lines.length === 1) {
      const [line] = lines;
      const short = Number(line.qty) - Number(line.received_qty);
      return short > 0 && Number(line.received_qty) > 0
        ? receivedProgress(formatQty(line.received_qty), UI.quantity(line.qty, line.uom), formatQty(short))
        : `${formatQty(line.received_qty)} of ${UI.quantity(line.qty, line.uom)}`;
    }
    const covered = po.delivery_progress?.covered;
    return lines.length ? `${covered ?? 0} of ${plural(lines.length, "item")}` : "—";
  },

  recordLink(number, href = "") {
    return number ? UI.documentNumber(number, { href, showType: false }) : "";
  },

  requestHref(po) {
    return po.request_no && Auth.can("request.view", "request.create", "audit.view")
      ? `#/requisitions/${encodeURIComponent(po.request_no)}` : "";
  },

  contractHref(po) {
    return po.contract_code && (this.canReadSupplier() || Auth.can("contract.manage", "contract.activate"))
      ? `#/contracts/${encodeURIComponent(po.contract_code)}` : "";
  },

  acceptedBy(po) {
    return [po.accepted_contact?.name, po.supplier].filter(Boolean).join(" · ");
  },

  receiptHref(receipt) {
    return receipt && Auth.can("grn.create", "grn.inspect", "po.create", "audit.view")
      ? `#/receiving/${encodeURIComponent(receipt.id)}` : "";
  },

  invoiceHref(invoice) {
    return invoice?.href && (Auth.can("invoice.view", "invoice.book", "invoice.match", "invoice.approve", "audit.view")
      ? `#/invoices/${encodeURIComponent(invoice.id)}` : invoice.href);
  },

  trailSteps(po) {
    const invoice = po.invoice_progress || {};
    const status = this.displayStatus(po);
    const receipts = (po.receipts || []).filter((receipt) => receipt.status === "posted")
      .sort((a, b) => (Date.parse(b.at) || 0) - (Date.parse(a.at) || 0));
    const inspected = receipts.filter((receipt) => receipt.inspection !== "not_required");
    const checked = inspected.filter((receipt) => receipt.inspected_at)
      .sort((a, b) => Date.parse(b.inspected_at) - Date.parse(a.inspected_at))[0];
    const record = po.record || {};
    const delivery = po.delivery_progress || {};
    const received = delivery.lines ? delivery.covered === delivery.lines
      : Boolean(po.confirmed_service && po.closure?.supply_done);
    const approved = Boolean(po.approved_version && !["submitted", "pending", "draft", "rejected"].includes(status));
    const latest = receipts[0];
    const entered = invoice.records?.[0];
    const blocked = Boolean(invoice.records?.some((row) => row.status === "blocked"));
    return [
      po.request_no && { name: "Request", done: true, event: record.request, href: this.requestHref(po) },
      po.rfq_no && { name: "RFQ", done: true, event: record.rfq, href: this.rfqLink(po) },
      po.rfq_no && { name: "Award", done: true, event: record.award, href: this.rfqLink(po) },
      { name: "Approved", done: approved, event: record.approved },
      { name: "Sent", done: Boolean(record.sent_at || po.sent_at), event: { at: record.sent_at || po.sent_at, name: record.sender } },
      { name: "Accepted", done: !!po.acknowledged_at, event: { at: po.acknowledged_at, name: this.acceptedBy(po) },
        due: po.ack_due_on, late: po.ack_days_late },
      (delivery.lines !== 0 || latest) && { name: "Receive", done: received,
        part: !received && Boolean(latest), href: this.receiptHref(latest), event: latest,
        due: po.delivery_due, late: po.delivery_days_late,
        count: !received && latest && delivery.lines
          ? `${delivery.covered} of ${plural(delivery.lines, "item")} fully received` : "" },
      (po.po_type === "service" || po.confirmed_service) && { name: "Service",
        done: Boolean(po.confirmed_service && po.closure?.supply_done), part: po.confirmed_service && !po.closure?.supply_done,
        event: po.service_confirmation },
      (delivery.inspection_required || inspected.length > 0) && { name: "Quality",
        done: received && inspected.length > 0 && inspected.every((receipt) => receipt.inspection === "passed"),
        part: checked && inspected.some((receipt) => receipt.inspection === "pending"),
        failed: inspected.some((receipt) => receipt.inspection === "failed"),
        event: checked && { at: checked.inspected_at, name: checked.inspector }, href: this.receiptHref(checked) },
      { name: "Invoice", done: Boolean(invoice.entered) && !blocked, failed: blocked, event: entered, href: this.invoiceHref(entered),
        count: invoice.records?.length > 1 ? plural(invoice.records.length, "invoice") : "" },
      { name: "Paid", done: invoice.paid, event: invoice.settlement, href: invoice.settlement?.href },
    ].filter(Boolean);
  },

  /** The short trail: Request, Approved, RFQ (only if there was one), PO, Goods received, Invoice, Paid. */
  trail(po, steps = this.trailSteps(po)) {
    const by = (name) => steps.find((step) => step.name === name);
    const stopped = ["cancelled", "rejected"].includes(this.displayStatus(po));
    const date = (step) => step?.event?.at && UI.date(step.event.at, { short: true });
    const receive = by("Receive") || by("Service");
    const quality = by("Quality");
    const fact = (step, ...lines) => step && {
      done: step.done, href: step.href, part: step.part, lines: [date(step), ...lines],
      bad: !stopped && !step.done && Boolean(step.bad || step.failed),
    };
    // the request's approval: a person, "automatically", or no step at all when the request needed none
    const decided = po.record?.request_approval;
    const approved = decided && {
      done: true, lines: [date({ event: { at: decided.at } })].filter(Boolean),
      by: decided.kind === "automatic" ? "automatically" : decided.name,
    };
    const goods = receive && {
      done: receive.done && !quality?.failed, part: receive.part, href: receive.href,
      bad: !stopped && !(receive.done && !quality?.failed) && Boolean(receive.late || quality?.failed),
      title: quality?.failed ? "Some items failed the quality check" : "",
      lines: [receive.done ? date(receive) : receive.late ? `${plural(receive.late, "day")} late` : receive.part ? "Part received"
        : receive.due && `Due ${UI.date(receive.due, { short: true })}`].filter(Boolean),
    };
    const invoice = by("Invoice");
    return UI.purchaseTrail({
      label: "Purchase order trail", stopped,
      request: fact(by("Request")), approved,
      rfq: (() => {
        const step = fact(by("RFQ"));
        if (step) step.lines = [...step.lines, po.supplier ? `awarded to ${this.esc(po.supplier)}` : ""].filter(Boolean);
        return step;
      })(),
      po: { done: Boolean(by("Sent")?.done), lines: [date(by("Sent"))].filter(Boolean) },
      goods,
      invoice: invoice && { ...fact(invoice, invoice.failed ? "Blocked" : ""), done: invoice.done,
        lines: [invoice.done ? date(invoice) : "", invoice.failed ? "Blocked" : ""].filter(Boolean) },
      paid: fact(by("Paid")),
    });
  },

  currentState(po, steps) {
    const status = this.displayStatus(po);
    const change = po.supplierStage?.change_status;
    if (["cancelled", "rejected"].includes(status)) {
      return [Terms.plain(status), po.cancel_reason || this.nowNote(po)];
    }
    if (status === "closed") return ["Order closed", po.closure?.blockers?.[0]?.words];
    if (po.hold_reason) return ["On hold", po.hold_reason];
    if (["pending", "submitted"].includes(status)) return ["Waiting for approval", this.nowNote(po)];
    if (status === "draft") return ["Draft", "Waiting to be submitted for approval"];
    if (status === "approved") return po.sending ? ["Sending to supplier"] : ["Ready to send", "Waiting to be sent to the supplier"];
    if (["proposed", "waiting_approval"].includes(change)) return ["Supplier change requested",
      change === "proposed" ? "Waiting for Buyer review" : "Waiting for Manager review"];
    if (po.delivery_days_late) return [status === "part_received" ? "Waiting for the remaining delivery" : "Waiting for delivery",
      this.lastReminder(po) ? `Last reminder sent ${UI.date(this.lastReminder(po))}` : `no reminder sent to ${po.supplier} yet`,
      `${plural(po.delivery_days_late, "day")} late`];
    if (status === "sent") return ["Waiting for supplier acceptance",
      po.ack_due_on ? `Confirmation due ${UI.date(po.ack_due_on)}` : "",
      po.ack_days_late ? `${plural(po.ack_days_late, "day")} late` : ""];
    const next = steps.find((step) => !step.done);
    if (next?.name === "Receive") return ["Waiting for delivery", po.delivery_due ? `Due ${UI.date(po.delivery_due)}` : ""];
    if (next?.name === "Service") return ["Waiting for service confirmation"];
    if (next?.name === "Quality") return next.failed ? ["Quality check failed", "Some items were rejected"] : ["Waiting for quality check"];
    if (next?.name === "Invoice") {
      return next.failed ? ["Invoice blocked", "Finance needs to review the invoice"] : ["Waiting for invoice"];
    }
    if (next?.name === "Paid") {
      const invoice = po.invoice_progress?.records?.find((row) => row.status !== "paid");
      return invoice?.status === "blocked" ? ["Invoice blocked", "Finance needs to review the invoice"] : ["Waiting for payment"];
    }
    return ["Paid", po.closure?.blockers?.[0]?.words];
  },

  rfqLink(po, tab = "quotes") {
    return po.rfq_no && Auth.can("rfq.create", "rfq.send", "po.approve", "contract.manage", "contract.activate", "audit.view")
      ? `#/rfqs/${encodeURIComponent(po.rfq_no)}?tab=${tab}` : "";
  },

  budgetCard(po) {
    const checks = po.approval?.budget;
    const held = po.approval?.order_commitment;
    return UI.card({ title: "Budget", body: (held == null ? "" :
      UI.facts([["Current commitment on this order", UI.money(held, true)]])) + (checks?.length ? checks.map((check) => UI.facts([
      ["Budget line", this.esc([check.holder || check.gl_code, check.period].filter(Boolean).join(" · "))],
      ["Cost centre", this.esc((check.cost_centres || []).join(", "))],
      ["Budget amount", check.budget == null ? "No budget set" : UI.money(check.budget, true)],
      ["Already committed or spent", UI.money(check.committed, true)],
      ["Value checked for the requests", UI.money(check.requested, true)],
      ["Check", ({ ok: "Within budget", warn: "Near budget limit", over: "Over budget", unchecked: "No budget set" })[check.status] || "—"],
    ])).join("") : UI.recordEmpty(checks ? "No budget check is available for these order lines." : "Budget figures are restricted.")) });
  },

  /** The Documents tab: the groups come from the server (`orders/documents_view.py`); the invoices from the order itself. */
  documentsTab() {
    return '<div id="poDocuments" data-po-documents>' + UI.loadingState(4, "Loading the documents…") + "</div>";
  },

  EYE: '<i class="ti ti-eye" aria-hidden="true"></i>',
  DOWNLOAD: '<i class="ti ti-download" aria-hidden="true"></i>',

  documentGroup(title, count, rows, empty) {
    return `<section class="card po-dg"><h3>${this.esc(title)}<span>${count}</span></h3>${rows.length ? rows.join("")
      : `<p class="po-dg-empty">${this.esc(empty)}</p>`}</section>`;
  },

  documentRow({ title, note, at, by, actions = "" }) {
    return `<div class="po-dr"><div>${title}${note ? `<small class="po-sub">${this.esc(note)}</small>` : ""}</div>
      <div class="cell-muted">${at ? UI.dateTime(at) : ""}</div><div class="cell-muted">${this.personMarkup(by)}</div>
      <div class="po-dr-act">${actions}</div></div>`;
  },

  async mountDocuments(po, root) {
    const host = root.querySelector("[data-po-documents]");
    if (!host) return;
    let groups;
    try {
      groups = await API.getJSON(`/api/purchase-orders/${encodeURIComponent(po.id)}/documents`);
    } catch {
      if (host.isConnected) host.innerHTML = UI.errorState({ title: "The documents could not load", text: "Reload the page to try again." });
      return;
    }
    if (!host.isConnected) return;
    const base = `/api/purchase-orders/${encodeURIComponent(po.id)}`;
    const pdf = (v) => (v.current ? `${base}/pdf` : `${base}/versions/${encodeURIComponent(v.version)}/pdf`);
    const file = (href, name) => `<a class="po-ib" href="#" data-po-file="${this.esc(href)}" data-po-name="${this.esc(name)}" title="Download">${this.DOWNLOAD}</a>`;
    const view = (href, name) => `<a class="po-ib" href="#" data-po-file="${this.esc(href)}" data-po-name="${this.esc(name)}" data-po-open title="View">${this.EYE}</a>`;
    const versions = groups.versions.map((v) => this.documentRow({
      title: `${this.esc(po.id)} · Version ${this.esc(v.version)}${v.current ? ` ${UI.pill("Current", "done")}` : ""}`,
      note: v.note, at: v.at, by: v.by,
      actions: v.has_file ? view(pdf(v), `${po.id}-v${v.version}.pdf`) + file(pdf(v), `${po.id}-v${v.version}.pdf`) : "",
    }));
    const acknowledgements = groups.acknowledgements.map((a) => this.documentRow({
      title: `Acknowledgement · Version ${this.esc(a.version)}`, note: a.note, at: a.at, by: a.by }));
    const dispatches = groups.dispatch_notes.map((d) => this.documentRow({
      title: `Dispatch note ${this.esc(d.ref)}`, note: d.note, at: d.at, by: d.by,
      actions: (d.files || []).map((id) => view(`/api/files/${id}`, `${d.ref}`)).join("") }));
    const receipts = groups.receipts.map((r) => this.documentRow({
      title: this.recordLink(r.no, this.receiptHref({ id: r.no })) + (r.reversed ? " · reversed" : ""), note: r.note, at: r.at, by: r.by }));
    const invoices = (po.invoice_progress?.records || []).map((i) => this.documentRow({
      title: this.recordLink(i.id, this.invoiceHref(i)), note: Terms.plain(i.status), at: i.at, by: i.name }));
    const rfq = this.rfqLink(po, "suppliers");
    const quotes = [...new Set((po.supplier_recommendations || []).map((row) => row.quote_no).filter(Boolean))];
    host.innerHTML = [
      this.documentGroup("Purchase order", plural(groups.versions.length, "version"), versions, "No version has been issued."),
      this.documentGroup("Supplier acknowledgement", groups.acknowledgements.length || "None yet", acknowledgements, "The supplier has not acknowledged this order yet."),
      this.documentGroup("Dispatch notes", groups.dispatch_notes.length || "None yet", dispatches, "No dispatch note has been received."),
      this.documentGroup("Goods receipts", groups.receipts.length || "None yet", receipts, "Nothing has been received yet."),
      this.documentGroup("Invoices", invoices.length || "None yet", invoices, po.invoice_progress?.restricted ? "Access restricted." : "No invoice received for this order yet."),
      rfq ? `<details class="more"><summary>Quotation documents</summary><div class="card-body">
        <a href="${rfq}">${this.esc(po.rfq_no)}</a>
        <button type="button" class="btn btn-sm" id="poRfqPdf">Download RFQ PDF</button>
        ${quotes.map((quote) => `<button type="button" class="btn btn-sm" data-po-quote="${this.esc(quote)}">${this.esc(quote)}</button>`).join("")}
        ${quotes.length ? QuoteSources.panel : ""}</div></details>` : "",
    ].join("");
    host.querySelectorAll("[data-po-file]").forEach((link) => link.addEventListener("click", async (event) => {
      event.preventDefault();
      const res = await Auth.fetch(`${API.base}${link.dataset.poFile}`);
      if (!res.ok) { UI.toast("The document could not be opened. Reload the page to try again.", "error"); return; }
      if (link.hasAttribute("data-po-open")) {
        const url = URL.createObjectURL(await res.blob());
        window.open(url, "_blank", "noopener");
        setTimeout(() => URL.revokeObjectURL(url), 60000);
      } else await API.downloadResponse(res, link.dataset.poName);
    }));
    root.querySelector("#poRfqPdf")?.addEventListener("click", (event) => this.openPdf(event.currentTarget,
      `/api/rfqs/${encodeURIComponent(po.rfq_no)}/suppliers/${encodeURIComponent(po.supplier_code)}/pdf`, "poChangeNote", root));
    host.querySelectorAll("[data-po-quote]").forEach((button) => {
      button.onclick = () => {
        const quote = button.dataset.poQuote;
        const rfqNo = po.supplier_recommendations.find((row) => row.quote_no === quote)?.rfq_no || po.rfq_no;
        const path = `/api/rfqs/${encodeURIComponent(rfqNo)}/quotes/${encodeURIComponent(quote)}/source`;
        QuoteSources.open(root.querySelector("[data-quote-source-panel]"), [{ id: quote, title: po.supplier, path }],
          (src) => Auth.fetch(`${API.base}${src}`), button);
      };
    });
  },

  personMarkup(name) {
    const label = name === "System" || name?.startsWith("the system") ? "Autopilot" : name;
    return label === "Autopilot" ? '<span class="po-auto">Autopilot</span>' : this.esc(label);
  },

  /** Where delivery stands: four figures, one row for each promised delivery, then the terms and the supplier. */
  deliveryTab(po, controls) {
    const canRead = this.canReadSupplier();
    const g = po.delivery_glance;
    const slots = (po.lines || []).filter((line) => line.status !== "cancelled")
      .flatMap((line) => (line.schedule || []).map((slot) => ({ line, slot })))
      .sort((a, b) => String(a.slot.on || "9999").localeCompare(String(b.slot.on || "9999")));
    const card = (label, value, sub) => `<div class="card po-gl"><small>${label}</small><b>${value}</b><span>${sub || ""}</span></div>`;
    const unit = g?.receipts.uom ? ` ${this.esc(UI.unit(g.receipts.uom))}` : "";
    const glance = g ? `<div class="po-glance">
      ${card("Next promised date", g.next?.on ? UI.date(g.next.on) : "—", g.next ? `${this.esc(g.next.item)} · ${this.esc(formatQty(g.next.qty))}` : "Nothing left to come")}
      ${card("Dispatch notes", g.dispatch.count || "None yet", this.esc(g.dispatch.latest ? g.dispatch.latest.replace(/ · (\d{4}-\d\d-\d\d)$/, (_, d) => ` · ${UI.date(d, { short: true })}`) : ""))}
      ${card("Receipts", `${this.esc(formatQty(g.receipts.received))} of ${this.esc(formatQty(g.receipts.ordered))}${unit}`,
        g.receipts.count ? `${plural(g.receipts.count, "goods receipt")} · ${UI.date(g.receipts.last_on, { short: true })}` : "Nothing received yet")}
      ${card("Outstanding", `${this.esc(formatQty(g.outstanding.qty))}${unit}`,
        UI.compareValues(g.outstanding.short, "0", true) > 0 ? `<span class="po-var-warn">${this.esc(formatQty(g.outstanding.short))} short</span> · ${this.esc(formatQty(g.outstanding.to_come))} to come`
          : "All of it still to come")}</div>` : "";
    const names = new Map((po.receipts || []).map((r) => [r.id, r.name]));
    const state = {
      received: ["Received", "done"], short: ["Received short", "waiting"], part: ["Part received", "waiting"],
      late: ["Late", "blocked"],
    };
    const rows = slots.map(({ line, slot }) => {
      const dispatched = (slot.dispatched || []).map((d) => `${this.esc(d.ref)}<small class="po-sub">${UI.date(d.on)}</small>`).join("") || '<span class="cell-muted">Not dispatched</span>';
      const received = (slot.received || []).map((r) => `${this.recordLink(r.ref, this.receiptHref({ id: r.ref }))}
        <small class="po-sub">${this.esc(formatQty(r.qty))} · ${UI.date(r.on)}${names.get(r.ref) ? ` · ${this.esc(names.get(r.ref))}` : ""}</small>`).join("") || '<span class="cell-muted">—</span>';
      const [label, tone] = state[slot.state] || (slot.dispatched?.length ? ["On the way", "info"] : ["Not yet due", "draft"]);
      return `<tr><td>${slot.on ? UI.date(slot.on) : "No date"}${slot.moved_from ? `<small class="po-sub">Moved from ${UI.date(slot.moved_from, { short: true })}</small>` : ""}</td>
        <td>${this.esc(line.name)}</td><td>${this.esc(UI.quantity(slot.qty, line.uom))}</td><td>${dispatched}</td><td>${received}</td>
        <td class="num">${slot.state === "short" ? `<span class="po-var-warn">${this.esc(formatQty(slot.short))}</span>` : "—"}</td><td>${UI.statusChip(label, tone)}</td></tr>`;
    }).join("");
    const table = rows ? `<div class="card"><div class="table-wrap"><table class="data-table po-delivery" aria-label="Deliveries">
      <thead><tr><th>Promised date</th><th>Item</th><th>Qty</th><th>Dispatch note</th><th>Receipt</th><th class="num">Short</th><th>Status</th></tr></thead>
      <tbody>${rows}</tbody></table></div></div>` : UI.recordEmpty("No delivery has been promised.");
    return `<div class="u-stack">
      <div id="poAnswerBox"></div>${glance}${table}
      <details class="more"><summary>Terms and supplier</summary><div class="rec-division">
      ${UI.card({ title: "Terms", body: UI.facts(this.orderFacets(po, controls)) +
        (po.terms?.msme_agreement ? `<p class="cell-muted">${this.esc(po.terms.msme_agreement)}</p>` : "") +
        (po.terms?.standard ? `<details class="more"><summary>Standard terms</summary>
          <p class="rec-terms-text">${this.esc(po.terms.standard)}</p></details>` : "") })}
      ${UI.card({ title: "Supplier", body: UI.facts([["Name", canRead
        ? `<a href="#/vendors/${encodeURIComponent(po.supplier_code)}">${this.esc(po.supplier)}</a>` : this.esc(po.supplier)],
        ["GSTIN", this.esc(po.supplier_gstin)],
        ["Contact", this.esc([this.contactName(po.supplier_contact), po.supplier_contact?.phone, po.supplier_contact?.email].filter(Boolean).join(" · "))]]) +
        `<div id="poAcceptance" tabindex="-1">${UI.facts([
          ["Accepted by", po.acknowledged_at && this.esc(this.contactName(po.accepted_contact) || po.supplier)],
          ["Accepted on", po.acknowledged_at && [UI.dateTime(po.acknowledged_at), this.ACK_VIA[po.ack?.via]].filter(Boolean).join(" · ")],
          ["Recorded by", po.ack?.via === "app" ? this.esc(po.ack.by_name) : ""],
          ["Promised date", po.promised_date && UI.date(po.promised_date)],
        ])}</div>` + (canRead ? '<div data-po-supplier-details></div>' : "") })}
      </div></details>
      <details class="more"><summary>Delivery details</summary>${this.monitoringCard(po)}${this.finishedCard(po, controls)}</details></div>`;
  },

  contactName(contact) {
    return [contact?.name, contact?.designation].filter(Boolean).join(", ");
  },

  canReadSupplier() {
    return Auth.can("supplier.view", "supplier.propose", "supplier.documents", "supplier.activate", "supplier.verify_bank", "audit.view");
  },

  async mountSupplierDetails(container, po) {
    const outlet = container.querySelector("[data-po-supplier-details]");
    if (!outlet) return;
    try {
      const supplier = await API.getJSON(`/api/vendors/${encodeURIComponent(po.supplier_code)}`);
      if (!outlet.isConnected) return;
      const docs = supplier.documents?.on_file || [];
      const verified = docs.filter((doc) => doc.verified && !doc.expired).length;
      outlet.innerHTML = UI.facts([
        ["Status", this.esc(Terms.plain(supplier.status))],
        ["Documents", docs.length ? `${verified} of ${docs.length} verified and current` : "No documents on file"],
        ["On-time delivery", supplier.score?.receipts_judged ? `${this.esc(formatQty(supplier.score.on_time_pct))}%` : "No delivery history"],
      ]);
    } catch {
      if (outlet.isConnected) outlet.innerHTML = UI.recordEmpty("Supplier details could not load.");
    }
  },

  /** Where delivery stands: the confirmation, what arrived, and the invoices the order trace already lists. */
  actionAreas(po) {
    return `<div id="poChangeForm" hidden></div><div id="poConfirmationForm" hidden>${this.acknowledgeCard(po)}</div>
      ${this.canReopen(po) ? `<div id="poReopenForm" class="card" hidden><div class="card-body">
        <label for="poReopenReason">Reason for reopening</label>
        <textarea id="poReopenReason" rows="2" maxlength="500" required></textarea>
        <div class="btn-row"><button type="button" class="btn btn-primary" id="poReopenSend">Reopen and email supplier</button>
        <button type="button" class="btn" id="poReopenCancel">Cancel</button></div>
      </div></div>` : ""}`;
  },

  setTabCount(key, count, hot = false) {
    const button = document.getElementById(`poTabs-tab-${key}`);
    if (!button) return;
    let badge = button.querySelector(".cx-tab-count");
    if (!count) {
      if (badge) badge.remove();
      return;
    }
    if (!badge) {
      badge = document.createElement("span");
      badge.className = "cx-tab-count";
      button.appendChild(badge);
    }
    badge.textContent = String(count);
    badge.classList.toggle("is-hot", !!hot);
  },

  displayStatus(po) {
    const status = String(po.status || "").toLowerCase();
    if (status !== "received" || po.closure?.supply_done) return status;
    return (po.lines || []).some((line) => line.status !== "cancelled"
      && this.receiptShort(line))
      ? "part_received" : status;
  },

  receiptShort(line) {
    return line.received_qty != null && line.qty != null
      && UI.compareValues(String(line.received_qty), String(line.qty), true) < 0;
  },

  orderStatusChip(po, neutral = false) {
    const chip = (label, tone) => UI.statusChip(label, neutral && !["blocked", "held"].includes(tone) ? "draft" : tone);
    if (po.held) return chip("On hold", "held");
    const status = this.displayStatus(po);
    const stage = po.supplierStage;
    const due = po.deliveryDue || this.openLines(po).map((line) => line.promised_date || line.need_by).filter(Boolean).sort()[0];
    if (status === "cancelled" && stage?.kind === "decline" && stage.change_status === "accepted") {
      return chip("Supplier declined · Back to sourcing", "blocked");
    }
    if (status === "part_received" || po.delivery?.part_received && !["received", "closed", "cancelled"].includes(status)) {
      return chip(`Partially received${po.delivery?.short ? ` · ${formatQty(po.delivery.short)} ${UI.unit(po.delivery.uom)} short` : ""}`, "waiting");
    }
    if (status === "acknowledged") {
      return chip(`Confirmed by supplier${due ? ` · Due ${UI.date(due)}` : ""}`, "done");
    }
    if (status === "sent" && stage?.change_status === "proposed") return chip("Change asked by supplier", "blocked");
    if (status === "sent" && stage?.change_status === "waiting_approval") return chip("Change asked by supplier", "blocked");
    if (status === "sent" && stage?.kind && stage.change_status !== "rejected") return chip(stage.kind === "decline" ? "Declined by supplier" : "Change asked by supplier", "blocked");
    if (status === "sent") return chip("Supplier to confirm", "waiting");
    if (status === "approved") return chip(po.sending ? "Sending to supplier" : "Ready to send to supplier", "info");
    if (["submitted", "pending"].includes(status)) return chip("Waiting for approval", "waiting");
    return neutral ? chip(Terms.plain(status), ["cancelled", "rejected"].includes(status) ? "blocked" : "draft") : statusBadge(status);
  },

  canReopen(po) {
    return Boolean(po.supplierStage?.can_reopen && Auth.can("po.send"));
  },

  /** One sentence: who acts next, or what happened last. Plain text; the flow strip escapes it. */
  nowNote(po) {
    const s = this.displayStatus(po);
    if (s === "sent" && po.supplierStage?.change_status === "proposed") return "The buyer reviews the supplier’s answer.";
    if (s === "sent" && po.supplierStage?.change_status === "waiting_approval") return "The Manager reviews the supplier’s change.";
    if (s === "cancelled" && po.supplierStage?.kind === "decline" && po.supplierStage.change_status === "accepted") {
      return "The supplier declined. The buyer chooses another supplier.";
    }
    // a stopped strip already says "Cancelled" or "Rejected"; it adds only what the person does not know yet
    if (s === "cancelled") return "";
    if (s === "rejected") return "no supplier was sent it.";
    if (po.hold_reason) return UI.displayText(po.hold_reason);
    if (s === "pending" || s === "submitted") {
      return po.waiting_for ? `Waiting for ${po.waiting_for} to approve version ${po.version}.` : `Waiting for an approver for version ${po.version}.`;
    }
    if (s === "approved") return po.sending ? "The system is sending this order." : "Approved: a buyer sends it to the supplier.";
    if (s === "sent") {
      const due = po.ack_due_on ? ` Confirmation ${po.ack_overdue ? "was" : "is"} due on ${UI.date(po.ack_due_on)}.` : "";
      if (po.ack_overdue) return `The supplier has not confirmed this order yet.${due}`;
      return `Sent to the supplier on ${UI.date(po.sent_at)}; waiting for it to confirm the delivery dates.${due}`;
    }
    if (s === "acknowledged") return `The supplier confirmed version ${po.acknowledged_version} on ${UI.date(po.acknowledged_at)}; waiting for the goods.`;
    if (s === "part_received") return "Part of the goods have arrived; the store receives the rest.";
    if (s === "received") return "All the goods have arrived.";
    if (s === "closed") return "what was still to come was closed.";
    return "";
  },

  // ------------------------------------------------------------------ the one action bar

  /** Which actions the server allows this person right now (never from the person's role on the screen). */
  actions(po, c) {
    const a = po.approval || {};
    return {
      approve: !!a.can_act,
      send: !!po.can_send && !po.sending,
      acknowledge: !!po.can_acknowledge,
      receive: !!po.can_receive,
      resend: !!po.can_resend_link,
      resubmit: po.status === "draft" && !!c.can_resubmit,
      revise: !!c.can_revise,
      cancel: !!c.can_cancel,
      close: !!c.can_close_balance,
    };
  },

  decisionParts(po, c) {
    const may = this.actions(po, c);
    const btn = (id, label, icon) => `<button type="button" class="btn" id="${id}"><i class="ti ${icon}" aria-hidden="true"></i>${label}</button>`;
    const invoice = po.invoice_progress?.records?.find((row) => row.href && row.status !== "paid");
    const contact = po.supplier_contact;
    const reminder = po.can_remind_delivery && contact?.email ? btn("poRemind", FOLLOW_UP, "ti-mail") : "";
    const receive = may.receive && `<a class="btn" id="poReceive" href="#/receiving/${encodeURIComponent(po.id)}">Receive</a>`;
    const delivery = po.delivery_progress;
    const waitingToReceive = !delivery || delivery.covered < delivery.lines;
    const choices = [
      may.approve && btn("poApprove", "Approve", "ti-check"),
      may.resubmit && btn("poResubmit", "Resubmit", "ti-send"),
      may.send && btn("poSend", po.send_error ? "Retry" : "Send", "ti-send"),
      reminder,
      po.closure?.supply_done && invoice && `<a class="btn" href="${this.esc(this.invoiceHref(invoice))}">Invoice</a>`,
      waitingToReceive && receive,
      may.acknowledge && this.openLines(po).length && btn("poAckOpen", "Confirm", "ti-clipboard-check"),
    ].filter(Boolean);
    const primary = choices.shift()?.replace('class="btn"', 'class="btn btn-primary"') || "";
    // the next steps stay visible; "More" holds only Revise, Cancel, Close remaining and Download PDF
    const visible = [
      ...choices,
      !waitingToReceive && receive,
      may.resend && btn("poResend", "Resend", "ti-mail-forward"),
      may.approve && btn("poSendBack", "Return", "ti-arrow-back-up"),
      may.approve && btn("poReject", "Reject", "ti-x"),
      this.canReopen(po) && btn("poReopen", "Reopen", "ti-arrow-back-up"),
      po.autopilot_release?.can_undo && `<button type="button" class="btn" data-po-undo>Undo</button>`,
      po.closure?.short_closes?.some((row) => row.can_withdraw) && btn("poShortWithdraw", "Withdraw", "ti-arrow-back-up"),
    ].filter(Boolean);
    const item = (id, label) => `<button type="button" class="btn" id="${id}">${label}</button>`;
    const menu = [
      may.revise && item("poReviseOpen", "Revise order"),
      may.cancel && item("poCancelOpen", "Cancel order"),
      may.close && item("poCloseOpen", "Close remaining"),
      Number(po.version) > 1 && item("poCompareOpen", "Compare versions"),
      po.approval && item("poApprovalOpen", "Approval and budget"),
      Auth.can("advance.request", "payment.view", "payment.approve", "po.send") && item("poAdvanceOpen", "Request advance"),
      `<a class="btn" href="/api/purchase-orders/${encodeURIComponent(po.id)}/pdf" id="poDownloadPdf">Download PDF</a>`,
    ].filter(Boolean);
    const more = menu.length ? `<details class="suite-overflow" id="poMoreActions"><summary class="btn btn-sm">More <i class="ti ti-chevron-down" aria-hidden="true"></i></summary>
      <div class="suite-overflow-body">${menu.join("")}</div></details>` : "";
    const fields = may.approve ? DecisionsView.orderDecisionDialog(po, "po") : "";
    const sendStatus = po.send_error
      ? `<p class="field-error" role="status">Sending failed: ${this.esc(po.send_error)}</p>` : "";
    return { primary: sendStatus + primary, secondary: visible.join("") + more, fields };
  },

  // ------------------------------------------------------------------ the panels

  /** Signed money and percent for a variance: the minus is a real minus, never a hyphen. */
  signed(value) {
    const n = UI.compareValues(String(value), "0", true);
    const plain = String(value).replace(/^-/, "");
    return `${n < 0 ? "−" : n > 0 ? "+" : ""}${UI.money(plain, true)}`;
  },

  signedPct(value) {
    if (value == null) return "";
    const n = UI.compareValues(String(value), "0", true);
    return `${n < 0 ? "−" : n > 0 ? "+" : ""}${String(value).replace(/^-/, "")}%`;
  },

  varianceTone(amount) {
    const n = UI.compareValues(String(amount), "0", true);
    return n < 0 ? "po-var-good" : n > 0 ? "po-var-warn" : "";
  },

  referenceName(variance) {
    return { contract: "Contract price", last_paid: `Last price paid on ${UI.date(variance.reference_on)}`, estimate: "Estimate" }[variance.kind];
  },

  /** The equation behind a line's variance, every figure from the server (`formulas/po_variance.py`). */
  varianceEquation(line) {
    const v = line.variance;
    if (!v) return '<p class="cell-muted u-m-0">No earlier price or estimate to compare this price with.</p>';
    const box = (label, value, cls = "") => `<div class="po-eq-box ${cls}"><small>${this.esc(label)}</small><b>${value}</b></div>`;
    return `<div class="po-eq">${box("PO price", UI.money(v.po_price, true))}<span class="po-eq-op">−</span>
      ${box(this.referenceName(v), UI.money(v.reference_price, true))}<span class="po-eq-op">=</span>
      ${box("Difference per unit", this.signed(v.per_unit))}<span class="po-eq-op">×</span>
      ${box("Quantity", this.esc(UI.quantity(v.qty, line.uom)))}<span class="po-eq-op">=</span>
      ${box("Variance", `${this.signed(v.amount)}${v.pct == null ? "" : ` · ${this.signedPct(v.pct)}`}`, `po-eq-result ${this.varianceTone(v.amount)}`)}</div>`;
  },

  SLOT_NOTE: { received: "Received", part: "Part received", late: "Late", not_due: "Not yet due" },

  /** What was promised for a line, when, and what came into each slot. */
  scheduleTable(line) {
    const slots = line.schedule || [];
    if (!slots.length) return '<p class="cell-muted u-m-0">No delivery date has been promised.</p>';
    const rows = slots.map((slot) => {
      const got = (slot.received || []).map((r) => `${this.esc(formatQty(r.qty))} · ${UI.date(r.on, { short: true })}`).join("<br>") || "—";
      const note = slot.state === "short" ? '<span class="po-var-warn">Received short</span>' : this.SLOT_NOTE[slot.state] || "";
      return `<tr><td>${slot.on ? UI.date(slot.on) : "No date"}${slot.moved_from ? `<small class="cell-muted"> · moved from ${UI.date(slot.moved_from, { short: true })}</small>` : ""}</td>
        <td class="num">${this.esc(formatQty(slot.qty))}</td><td>${got}</td>
        <td class="num">${slot.state === "short" ? `<span class="po-var-warn">${this.esc(formatQty(slot.short))}</span>` : "—"}</td><td>${note}</td></tr>`;
    }).join("");
    return `<table class="po-mini"><thead><tr><th>Promised</th><th class="num">Qty</th><th>Received</th><th class="num">Short</th><th></th></tr></thead><tbody>${rows}</tbody></table>`;
  },

  lineOpening(po, line, i) {
    const source = line.source === "contract"
      ? `Contract ${line.source_ref ?? ""}${line.contract ? ` · version ${line.contract.version ?? ""}` : ""}`
      : line.source === "direct" ? `Direct buy · ${String(line.source_ref || "").replace(/_/g, " ")}` : line.source_ref ? `Quotation ${line.source_ref}` : "";
    const standard = po.ppv?.lines?.[line.line_no] ? PriceVariance.figure(po.ppv.lines[line.line_no], "ordered") : "";
    const extra = UI.facts([
      ["Buying source", source ? UI.documentText(source) : ""], ["HSN / SAC", this.esc(line.hsn_sac || "")],
      ["Needed by", line.need_by ? UI.date(line.need_by) : ""], ["Against the standard price", standard],
      ["Balance closed", line.short_closed_qty && UI.compareValues(String(line.short_closed_qty), "0", true) > 0 ? this.esc(formatQty(line.short_closed_qty)) : ""],
    ]);
    return `<div class="po-xg"><div><h4>Delivery schedule</h4>${this.scheduleTable(line)}</div>
      <div><h4>Price variance</h4>${this.varianceEquation(line)}</div>${extra}</div>`;
  },

  linesCard(po) {
    const rows = (po.lines || []).map((line, i) => {
      const cancelled = String(line.status || "").toLowerCase() === "cancelled";
      const v = line.variance;
      const name = line.item_code && Auth.can("master.view", "audit.view")
        ? `<a href="#/items/${encodeURIComponent(line.item_code)}" title="${this.esc(line.item_code)}">${this.esc(line.name)}</a>` : this.esc(line.name);
      const open = i === 0 && !cancelled;
      return `<tr class="po-xr${open ? " is-open" : ""}" data-po-line="${i}" tabindex="0" aria-expanded="${open}">
        <td><span class="po-car" aria-hidden="true">›</span></td><td class="cell-muted">${this.esc(line.line_no)}</td><td>${name}${cancelled ? ' <span class="cell-muted">· cancelled</span>' : ""}</td>
        <td>${this.esc(UI.quantity(line.qty, line.uom))}</td><td class="num">${UI.money(line.unit_price, true)}</td>
        <td class="num">${this.esc(formatQty(line.gst_rate))}%</td><td class="num">${UI.money(line.taxable, true)}</td>
        <td class="num">${cancelled ? "—" : `${this.esc(formatQty(line.received_qty))} of ${this.esc(formatQty(line.qty))}`}</td>
        <td class="num">${v ? `<span class="${this.varianceTone(v.amount)}">${this.signed(v.amount)}</span><small class="po-sub ${this.varianceTone(v.amount)}">${this.signedPct(v.pct)}</small>` : '<span class="cell-muted">—</span>'}</td></tr>
        <tr class="po-xd${open ? " is-open" : ""}"${open ? "" : " hidden"}><td colspan="9">${cancelled ? '<p class="cell-muted u-m-0">This item was cancelled.</p>' : this.lineOpening(po, line, i)}</td></tr>`;
    });
    (po.charges || []).forEach((charge) => rows.push(`<tr><td></td><td></td><td>${charge.type === "freight" ? "Freight" : "Packing and forwarding"}</td>
      <td></td><td></td><td class="num">${this.esc(formatQty(charge.gst_rate))}%</td><td class="num">${UI.money(charge.amount, true)}</td><td></td><td></td></tr>`));
    const total = po.variance_total ? `<tr class="po-tot"><td colspan="8">Variance on the whole order${po.variance_total.missing
      ? ` <small class="cell-muted">(${plural(po.variance_total.missing, "item")} without an earlier price or estimate)</small>` : ""}</td>
      <td class="num"><span class="${this.varianceTone(po.variance_total.amount)}">${this.signed(po.variance_total.amount)}</span><small class="po-sub ${this.varianceTone(po.variance_total.amount)}">${this.signedPct(po.variance_total.pct)}</small></td></tr>` : "";
    const table = rows.length ? `<div class="table-wrap"><table class="data-table po-items" aria-label="Items">
      <colgroup><col style="width:36px"><col style="width:40px"><col><col style="width:100px"><col style="width:110px"><col style="width:64px"><col style="width:120px"><col style="width:120px"><col style="width:140px"></colgroup>
      <thead><tr><th></th><th>#</th><th>Item</th><th>Qty</th><th class="num">Rate</th><th class="num">GST</th><th class="num">Amount</th><th class="num">Received</th><th class="num">Price variance</th></tr></thead>
      <tbody>${rows.join("")}${total}</tbody></table></div>` : UI.recordEmpty("No items recorded.");
    return `${table}
      <div class="po-tax">
        ${this.totals([["Taxable", po.taxable], ["IGST", po.igst], ["CGST", po.cgst], ["SGST", po.sgst], ["Total", po.total]])}
      </div>`;
  },

  /** A row opens in place: its click, or Enter and Space on it, shows the schedule and the variance beneath it. */
  wireLines(root) {
    root.querySelectorAll("tr.po-xr").forEach((row) => {
      const detail = row.nextElementSibling;
      const toggle = (event) => {
        if (event.target.closest("a, button")) return;
        const open = detail.hidden;
        detail.hidden = !open;
        row.classList.toggle("is-open", open);
        row.setAttribute("aria-expanded", String(open));
      };
      row.addEventListener("click", toggle);
      row.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") { event.preventDefault(); toggle(event); }
      });
    });
  },

  /**
   * The totals under the lines, in rupees and paise as the order document has them. `UI.totals` writes whole rupees
   * plainly (it serves lists too), so the order draws the same markup with `formatMoney`; a zero tax line is left out.
   */
  totals(pairs) {
    const rows = pairs.filter(([label, v], i) => i === pairs.length - 1 || !/GST|cess/i.test(label) || Number(v) !== 0);
    return `<dl class="totals">${rows.map(([label, v], i) => {
      const grand = i === rows.length - 1 ? " grand" : "";
      return `<dt class="${grand}">${this.esc(label)}</dt><dd class="${grand}">${UI.money(v, true)}</dd>`;
    }).join("")}</dl>`;
  },

  ACK_VIA: { link: "by its link", app: "in the app", email: "by email" },

  /** The supplier's confirmation as one sentence: how it came, who sent it (or who recorded it), and when. */
  acknowledgement(po) {
    if (!po.acknowledged_at) return "";
    const ack = po.ack || {};
    const who = ack.via === "app" ? ack.by_name : this.contactName(po.accepted_contact);
    const how = ack.via === "app"
      ? `recorded in the app${who ? ` by ${who}` : ""}`
      : ack.via === "email"
        ? `by email${who ? ` from ${who}` : ""}`
        : ack.via === "link" ? `${who ? `from ${who} ` : ""}through its own link` : "";
    return `Acknowledged${po.acknowledged_version ? ` version ${this.esc(po.acknowledged_version)}` : ""}
      on ${UI.date(po.acknowledged_at)}${how ? ` (${this.esc(how)}${ack.with_code ? ", with a one-time code" : ""})` : ""}.${po.ack_note ? ` “${this.esc(po.ack_note)}”` : ""}`;
  },

  INSPECTION_WORD: { not_required: "No inspection needed", pending: "Waiting for inspection", passed: "Inspection passed", failed: "Some rejected" },

  monitoringCard(po) {
    const esc = (v) => this.esc(v);
    const receipts = po.receipts || [];
    const prompts = [];
    if (po.ack_due_on && !po.acknowledged_at) prompts.push(["Confirmation due", UI.date(po.ack_due_on)]);
    if (po.promised_date) prompts.push(["Last line promised", UI.date(po.promised_date)]);
    const open = this.openLines(po);
    if (open.length) {
      const due = open.map((l) => l.due).filter(Boolean).sort().slice(-1)[0];
      prompts.push(["Still to come", `${plural(open.length, "line")}${due ? `, due by ${UI.date(due)}` : ""}`]);
    }
    if (!prompts.length) prompts.push(["Goods", (po.receipts || []).length ? `${plural(po.receipts.length, "receipt")} recorded` : "Nothing received yet"]);
    const reminders = po.chasers || [];
    const reminderRows = reminders.map((c) => `<div class="cell-muted">Reminder ${this.esc(c.number)} for version ${this.esc(c.version)}, ${UI.date(c.at)}${c.how ? ` (${esc(c.how)})` : ""}</div>`).join("");
    const receiptRows = receipts.map((g) => `<tr>
      <td>${UI.documentNumber(g.id, { href: Auth.can("grn.create", "po.create", "grn.inspect", "audit.view") ? `#/receiving/${encodeURIComponent(g.id)}` : "" })}</td>
      <td>${esc(this.INSPECTION_WORD[g.inspection] || "Received")}</td>
      <td>${UI.dateTime(g.at, { zone: true })}</td>
    </tr>`).join("");
    return `<section class="card">
      <div class="card-head">
        <div><h2 class="card-title">Monitoring</h2>
          </div>
        <div class="card-actions">${open.length ? UI.pill(`${open.length} to come`, "waiting") : UI.pill("Nothing to come", "done")}</div>
      </div>
      <div class="card-body u-stack">
        ${this.dispatchSentence(po)}
        <div class="u-grid-2">
          ${prompts.map(([label, value]) => `<div><div class="kpi-label">${esc(label)}</div><div>${value}</div></div>`).join("")}
        </div>
        ${reminderRows ? `<div><div class="kpi-label">Acknowledgement reminders</div>${reminderRows}</div>` : ""}
        <div>
          <div class="kpi-label u-mb-2">Goods receipts</div>
          ${receipts.length ? `<table class="data-table">
            <thead><tr><th>Receipt</th><th>Inspection</th><th>Arrived</th></tr></thead>
            <tbody>${receiptRows}</tbody></table>`
          : `<p class="cell-muted u-m-0">Nothing has arrived yet.</p>`}
        </div>
        ${(po.excess || []).length ? `<p class="cell-muted u-m-0">Above the order: ${po.excess.map((e) => `${this.esc(formatQty(e.qty))} ${this.esc(UI.unit(e.uom))} on ${UI.documentNumber(e.gr_no)} (${this.esc(this.words(e.status))})`).join(", ")}</p>` : ""}
        ${(po.returns || []).length ? `<p class="cell-muted u-m-0">Returns: ${po.returns.map((r) => `${UI.documentNumber(r.no, { href: Auth.can("grn.create", "po.create", "grn.inspect", "audit.view") ? `#/returns/${encodeURIComponent(r.no)}` : "" })} (${this.esc(this.words(r.status))})`).join(", ")}</p>` : ""}
        ${(po.claims || []).length ? `<p class="cell-muted u-m-0">Recovery claims: ${po.claims.map((c) => `${UI.documentNumber(c.no)} ${UI.money(c.total, true)} (${this.esc(this.words(c.status))})`).join(", ")}</p>` : ""}
      </div>
    </section>`;
  },

  /** What was sent, when, and what the supplier has said since — in words, the way a buyer would say it. */
  dispatchSentence(po) {
    if (po.sending) return '<p class="u-m-0">Sending to supplier.</p>';
    if (!po.sent_at) {
      return po.status === "approved"
        ? `<p class="u-m-0">Approved, not sent to the supplier yet.</p>`
        : "";
    }
    let text = `Sent to ${this.esc(po.sent_to)} on ${UI.date(po.sent_at)}.`;
    if (!po.acknowledged_at) {
      const chasers = (po.chasers || []).filter((c) => c.version === po.version).length;
      text += ` Waiting for the supplier to confirm version ${this.esc(po.version)}${po.ack_due_on ? `, due ${UI.date(po.ack_due_on)}` : ""}, ${plural(chasers, "reminder")} sent.`;
    }
    if (po.ack_overdue) text += ` <strong class="u-danger">The supplier is overdue.</strong>`;
    return `<p class="u-m-0">${text}</p>`;
  },

  acknowledgeCard(po) {
    if (!po.can_acknowledge) return "";
    const open = this.openLines(po);
    if (!open.length) return "";
    const dates = open.map((line) => UI.filterDateField({
      label: `Line ${line.line_no} · ${line.name}`, name: `ack-${line.line_no}`, value: line.due,
    })).join("");
    return `<section class="card" id="poAckCard">
      <div class="card-head"><div>
        <h2 class="card-title">Supplier Confirmation</h2>
      </div></div>
      <div class="card-body">
        <div class="form-grid">${dates}</div>
        <div class="form-grid u-mt-3"><label>How the supplier confirmed (required)
          <input id="poAckNote" placeholder="For example: confirmed by phone with Mr Rao"></label></div>
        <div class="u-row u-mt-3">
          <button type="button" class="btn btn-primary" id="poAck">Record the confirmation</button>
          <span id="poDispatchNote" class="cell-muted u-warning" role="status"></span>
        </div>
      </div>
    </section>`;
  },

  orderFacets(po, controls) {
    const term = controls.options?.payment_terms?.find((option) => option.code === po.payment_terms);
    return [
      ["Deliver to", this.esc(po.ship_to_name || "—")], ["Order date", UI.date(po.created_at)],
      ["Payment terms", this.esc(po.terms?.payment || (term ? term.name : Terms.payment(po.payment_terms)))],
      ["Delivery terms", po.delivery_terms?.trim() ? this.esc(Terms.delivery(po.delivery_terms)) : ""],
      ["Delivery address", this.esc(po.terms?.delivery_address)], ["Buyer GSTIN", this.esc(po.buyer_gstin)],
    ];
  },

  STEP_LABEL: { pending: "Waiting", waiting: "Later", approved: "Approved", rejected: "Rejected", cancelled: "Cancelled" },

  approvalCard(po) {
    const a = po.approval || {};
    const tier = po.tier ? this.detailTierLabel(po.tier) : "";
    const rule = a.rule_code && a.rule_version ? ` under rule ${a.rule_code} v${a.rule_version}` : "";
    const decision = rule ? a.decision?.replace(rule, "") : a.decision;
    return `<section class="card">
      <div class="card-head"><div><h2 class="card-title">Approval</h2>
        <p class="card-sub">${tier ? `${this.esc(tier)} tier${po.approver && !po.touchless ? ` · ${this.esc(po.approver)}` : ""}` : "Who signs this order"}</p></div>
        <div class="card-actions">${a.can_act ? UI.pill(`Version ${po.version}`, "waiting") : ""}</div></div>
      <div class="card-body">
        ${UI.facts([
          ["Request", this.recordLink(po.request_no, this.requestHref(po))],
          ["How bought", po.rfq_no ? this.recordLink(po.rfq_no, this.rfqLink(po))
            : po.contract_code ? `Contract ${this.recordLink(po.contract_code, this.contractHref(po))}` : ""],
          ["Approved by", this.personMarkup(po.record?.approved?.name)],
          ["Approved on", po.record?.approved?.at && UI.dateTime(po.record.approved.at)],
          ["Rule", a.rule_version ? this.esc(ruleName(`${a.rule_code || "approval"} v${a.rule_version}`)) : ""],
        ])}
        ${decision ? `<p class="u-mt-0 u-mb-3">${this.esc(ruleName(decision))}</p>` : ""}
        ${UI.approvalSteps(a.steps?.map((step) => step.role === "purchase_manager"
          ? { ...step, designation: "Manager" } : step), this.STEP_LABEL)}
      </div>
    </section>`;
  },

  orderInsight(po, decision) {
    const checks = po.touchless_checks || [];
    const rule = po.touchless_rule && UI.ruleWords(po.touchless_rule);
    const item = po.lines?.find((line) => line.status !== "cancelled")?.name;
    const facts = [item, po.supplier, po.total == null ? "" : UI.wholeMoney(po.total)].filter(Boolean).join(" · ");
    const reason = po.hold_reason || po.cancel_reason || decision?.reason || po.touchless_note || this.nowNote(po);
    const summary = [facts, reason].filter(Boolean).join(". ");
    const triggered = [po.touchless ? "Autopilot" : po.buyer_name, po.created_at && UI.date(po.created_at)].filter(Boolean).join(" · ");
    const policyChecks = (decision?.checks || []).map(({ code, status }) =>
      [Terms.plain(code), this.esc({ pass: "Passed", fail: "Not met", skip: "Skipped" }[status] || Terms.plain(status))]);
    const canApprove = po.approval?.can_act;
    const recommendation = canApprove ? "" : Why.awards(po.supplier_recommendations);
    return UI.insight({ summary: UI.displayText(summary),
      details: UI.facts([["Checked by", this.esc(triggered)], ["Rule", this.esc(rule)],
        ["Policy version", this.esc(decision?.policy_revision)], ...policyChecks])
        + checks.map(({ detail, passed }) => `<p>${UI.documentText(detail)} · ${passed ? "Passed" : "Not met"}</p>`).join("")
        + (recommendation ? `<details class="more"><summary>Supplier recommendation</summary>${recommendation}</details>` : ""),
    }) + (canApprove ? DecisionsView.orderEvidence(po) : "");
  },

  /**
   * Advances are a payment concern. The card is drawn for every role, so the page looks the same to everyone; a role
   * with no payment or advance right gets its title and explanation and one line saying so, instead of the form, and
   * its ids (the panel, the box the form is drawn in) belong only to the roles that may use them.
   */
  advanceCard(po) {
    const head = `<div class="card-head"><div><h2 class="card-title">Advance</h2>
        </div></div>`;
    if (!Auth.can("advance.request", "payment.view", "payment.approve", "po.send")) {
      return `<section class="card" id="advanceReadOnlyCard">${head}
        <div class="card-body"><p class="cell-muted u-m-0">Only finance or a buyer sees advances on this order.</p></div>
      </section>`;
    }
    return `<section class="card" id="advancePanel">${head}
      <div class="card-body" id="advanceBox">${UI.loadingState(1, "Reading the advance…")}</div>
    </section>`;
  },

  advanceForm() {
    return `<div class="form-grid">
        <label>Percentage<input id="advancePct" type="number" min="0.0001" max="100" step="0.0001" value="30"></label>
        <label>Reason<input id="advanceReason" placeholder="Reason for the advance"></label>
      </div>
      <p class="cell-muted u-mt-2 u-mb-0">Only up to the percentage the payment terms carry; the approver approves it, then a run pays it.</p>
      <span id="advanceNote" class="cell-muted u-warning" role="status"></span>
      ${UI.formActions({ primary: '<button type="button" class="btn btn-primary" id="requestAdvance">Request advance</button>' })}`;
  },

  async mountAdvance(po, root = document) {
    const find = (id) => root.querySelector(`#${id}`);
    const box = find("advanceBox");
    if (!box) return;
    const canRead = Auth.can("payment.view", "payment.approve");
    const canRequest = Auth.can("advance.request");
    let live = null;
    if (canRead) {
      try {
        live = (await API.getJSON("/api/advances")).find((r) => r.po_no === po.id);
      } catch {
        if (box.isConnected) box.innerHTML = `<p class="cell-muted u-m-0">The advance could not be read. Reload the page to try again.</p>`;
        return;
      }
    }
    if (!box.isConnected) return;
    if (live) {
      box.innerHTML = `<p class="u-m-0">An advance of ${UI.money(live.gross, true)} (${this.esc(formatQty(live.pct))}%) is
        <strong>${this.esc(this.words(live.status))}</strong>${live.approver ? `; approved by ${this.esc(live.approver)}` : ""}.</p>`;
      return;
    }
    if (!canRequest) {
      box.innerHTML = `<p class="cell-muted u-m-0">No advance requested.</p>`;
      return;
    }
    box.innerHTML = this.advanceForm();
    const button = find("requestAdvance");
    const actions = root.querySelector("#poPreviewActions");
    if (actions) {
      const open = document.createElement("button");
      open.type = "button";
      open.className = "btn btn-sm";
      open.textContent = "Request advance";
      open.dataset.advanceOpen = "";
      open.onclick = () => {
        box.scrollIntoView({ block: "nearest" });
        find("advancePct")?.focus({ preventScroll: true });
      };
      actions.append(open);
    }
    button.addEventListener("click", () => this.run(button, "advanceNote", async () => {
      const percentage = find("advancePct");
      if (quantityError(percentage, { field: "advance percentage", unit: "%" })) { percentage.focus(); return; }
      const pct = percentage.value;
      if (!await UI.confirmAction({
        title: "Request an advance?", confirmLabel: "Request advance",
        message: `Ask for an advance of ${pct}% on ${po.id} (${UI.money(po.total, true)}). The approver must approve it before payment.`,
      })) return;
      const res = await API.postJSON(`/api/purchase-orders/${encodeURIComponent(po.id)}/advance`, {
        pct,
        reason: find("advanceReason").value,
      });
      if (!res.ok) throw new Error(res.data.detail || "The advance was not requested.");
      UI.actionToast({ number: po.id, outcome: "advance requested", next: { message: "Waiting for approval" }, href: this.href(po) });
      if (!box.isConnected) return;
      actions?.querySelector("[data-advance-open]")?.remove();
      if (canRead) this.mountAdvance(po, root);
      else box.innerHTML = `<p class="u-m-0">The advance was requested and is waiting for approval.</p>`;
    }, root));
  },

  /** Is this order finished: what is still to come, whether the money is settled, and a short-close that waits. */
  finishedCard(po, c) {
    const version = c.version || po.version;
    const closure = po.closure || { supply_done: false, blockers: [], short_closes: [] };
    const blocked = (closure.blockers || []).map((b) => this.esc(b.words)).join("; ");
    const shortCloses = (closure.short_closes || []).map((s) => `<div class="cell-muted">
      Short-close ${this.esc(s.id)}: ${this.esc(s.risk)} risk, ${UI.money(s.value, true)} — ${this.esc(this.words(s.status))}${s.approver ? ` (${this.esc(UI.person(s.approver, s.approver_name, "Approver"))})` : ""}</div>`).join("");
    return `<section class="card">
      <div class="card-head"><div><h2 class="card-title">Is This Order Finished?</h2>
        <p class="card-sub">Version ${this.esc(version)} · the document the supplier has is the PDF at the top of this page</p></div></div>
      <div class="card-body">
        ${UI.facts([
          ["Supply", closure.supply_done ? `complete${closure.supply_done_on ? ` (${UI.date(closure.supply_done_on)})` : ""}` : "not complete"],
          ["Money", blocked || (closure.settled ? "settled" : "not settled")],
        ])}
        ${shortCloses ? `<div class="u-mt-3">${shortCloses}</div>` : ""}
      </div>
    </section>`;
  },

  /** The one list of every version: what it says, who made it, its approval, and what the supplier has of it. */
  versionsCard(po) {
    return `<div id="poVersionsBox">
      <section class="card" id="poChangesBox">
        <div class="card-head"><div><h2 class="card-title panel-title">Versions</h2>
          </div></div>
        <div class="card-body">
          <div id="poVersionsList">${UI.loadingState(3, "Loading the versions…")}</div>
          <div class="form-grid u-mt-3">
            <label>From version<select id="poCmpFrom"></select></label>
            <label>To version<select id="poCmpTo"></select></label>
            <div><button type="button" class="btn btn-sm" id="poCmpGo">Compare</button></div>
          </div>
          <div id="poCmpOut" class="u-mt-3"></div>
        </div>
      </section>
    </div>`;
  },

  // ------------------------------------------------------------------ what a person does

  /** The server's refusal in words: its `detail` (a sentence, or the list a form check sends), else the fallback. */
  detail(data, fallback) {
    const d = data && data.detail;
    if (typeof d === "string" && d) return d;
    if (Array.isArray(d) && d.length) return d.map((x) => (x && x.msg) || String(x)).join("; ");
    return fallback;
  },

  /** A refusal of an action in the bar, written under the bar. */
  note(text, root = document) {
    const box = root.querySelector("#poChangeNote");
    if (!box) return;
    box.textContent = text || "";
    box.hidden = !text;
  },

  /**
   * One write: the button is disabled while it runs and comes back after; a refusal (thrown as an Error with the
   * server's words) is written in `noteId` beside the button, else under the action bar.
   */
  async run(button, noteId, fn, root = document) {
    if (!button || button.disabled) return;
    const target = () => (noteId && root.querySelector(`#${CSS.escape(noteId)}`)) || null;
    if (target()) target().textContent = "";
    button.disabled = true;
    try {
      await fn();
    } catch (err) {
      const text = err instanceof TypeError ? "The server could not be reached. Nothing was changed." : (err && err.message) || "That did not work.";
      const box = target();
      if (box) {
        box.textContent = text;
        box.hidden = false;
      } else this.note(text, root);
    } finally {
      if (button.isConnected) button.disabled = false;
    }
  },

  /** Opens a tab and remembers it for the next redraw of this same order (the RFQ page's own pattern). */
  openTab(po, key) {
    this.tabOf = { id: po.id, key };
    UI.showTab("poTabs", key);
  },

  /** Lines the supplier still owes (a confirmation or a close is about these). */
  openLines(po) {
    return (po.lines || []).filter((l) => ["open", "part_received"].includes(String(l.status || "open")));
  },

  /** A stored status in words ("part_received" reads "part received"). */
  words(value) {
    return String(value || "").replace(/_/g, " ");
  },

  /** Opens a stored PDF in a new tab; a refusal is said in words under the button. */
  async openPdf(button, path, noteId, root = document) {
    await this.run(button, noteId, async () => {
      const res = await Auth.fetch(`${API.base}${path}`);
      if (!res.ok) throw new Error("The order document could not be opened. Reload the page to try again.");
      await API.downloadResponse(res, "purchase-order.pdf");
    }, root);
  },

  wire(po, controls, root, refresh) {
    const find = (id) => root.querySelector(`#${CSS.escape(id)}`);
    root.querySelectorAll("#poAckCard [data-filter-date]").forEach((field) => {
      field.required = false;
      if (field.value === "—") field.value = "";
    });
    const id = encodeURIComponent(po.id);
    const url = (verb) => `/api/purchase-orders/${id}/${verb}`;
    const run = (button, noteId, fn) => this.run(button, noteId, fn, root);
    const on = (elementId, fn) => {
      const el = find(elementId);
      if (el) el.addEventListener("click", () => fn(el));
    };
    const tabs = find("poTabs");
    const rememberTab = (event) => {
      const button = event.target.closest("button[data-tab]");
      if (button) this.tabOf = { id: po.id, key: button.dataset.tab };
    };
    tabs?.addEventListener("click", rememberTab);
    tabs?.addEventListener("focusin", rememberTab);

    find("poDocumentRows")?.addEventListener("click", (event) => {
      const pdf = event.target.closest("[data-po-pdf]");
      if (pdf) {
        event.preventDefault();
        void this.openPdf(pdf, pdf.getAttribute("href"), "poChangeNote", root);
      }
      if (event.target.closest("[data-po-acceptance]")) {
        event.preventDefault();
        this.openTab(po, "supplier");
        find("poAcceptance")?.focus();
      }
    });
    find("poDownloadPdf")?.addEventListener("click", (event) => {
      event.preventDefault();
      void this.openPdf(event.currentTarget, `/api/purchase-orders/${encodeURIComponent(po.id)}/pdf`, "poChangeNote", root);
    });
    on("poRfqPdf", (button) => this.openPdf(button, `/api/rfqs/${encodeURIComponent(po.rfq_no)}/suppliers/${encodeURIComponent(po.supplier_code)}/pdf`, "poChangeNote", root));
    for (const button of root.querySelectorAll("[data-po-quote]")) {
      button.onclick = () => {
        const quote = button.dataset.poQuote;
        const rfq = po.supplier_recommendations.find((row) => row.quote_no === quote)?.rfq_no || po.rfq_no;
        const path = `/api/rfqs/${encodeURIComponent(rfq)}/quotes/${encodeURIComponent(quote)}/source`;
        QuoteSources.open(root.querySelector("[data-quote-source-panel]"), [{ id: quote, title: po.supplier, path }],
          (path) => Auth.fetch(`${API.base}${path}`), button);
      };
    }

    DecisionsView.wireOrderDecision(root, po, "po", async (verb, result) => {
      UI.actionToast({ number: po.id, outcome: { approve: "approved", reject: "rejected", "send-back": "sent back" }[verb], next: result.next,
        href: Auth.can("track.view") ? TrackView.href(po.id) : this.href(po) });
      await refresh();
    });

    on("poSend", async (button) => {
      if (!await UI.confirmAction({ title: `Send ${po.id} to the supplier?` })) return;
      await run(button, "poChangeNote", async () => {
        const res = await API.postJSON(url("send"), {});
        if (!res.ok) throw new Error(this.detail(res.data, "The order was not sent."));
        if (res.data.status !== "sent") {
          await refresh();
          return;
        }
        UI.actionToast({ number: po.id, outcome: "sent",
          next: res.data.next || { message: "Waiting for supplier acknowledgement", next_owner: po.supplier },
          href: Auth.can("track.view") ? TrackView.href(po.id) : this.href(po) });
        await refresh();
      });
    });
    on("poRemind", (button) => run(button, "poChangeNote", async () => {
      await this.sendReminder(po.id, "delivery");
      await refresh();
    }));
    on("poResend", (button) => run(button, "poChangeNote", async () => {
      const res = await API.postJSON(url("resend-link"), {});
      if (!res.ok) throw new Error(this.detail(res.data, "The order was not sent again."));
      UI.actionToast({ number: po.id, outcome: `version ${res.data.version} resent`, next: { message: "Waiting for supplier acknowledgement" }, detail: res.data.sent_to, href: this.href(po) });
      await refresh();
    }));
    on("poReopen", () => {
      find("poReopenForm").hidden = false;
      find("poReopenReason").focus();
    });
    on("poReopenCancel", () => {
      find("poReopenForm").hidden = true;
      find("poReopen").focus();
    });
    on("poReopenSend", (button) => run(button, "poChangeNote", async () => {
      const field = find("poReopenReason");
      const reason = field.value.trim();
      UI.fieldError(field, reason ? "" : "Enter a reason for reopening the answer.");
      if (!reason) { field.reportValidity(); return; }
      if (!await UI.confirmAction({ title: "Reopen supplier answer?",
        message: `Email ${po.supplier} your reason and a new link to answer ${po.id}.`, confirmLabel: "Reopen and email" })) return;
      const res = await API.postJSON(url("reopen-answer"), { version: po.version, reason });
      if (!res.ok) throw new Error(this.detail(res.data, "The answer could not be reopened."));
      UI.toast(`${po.id} reopened · Waiting for ${po.supplier} to answer again`, "success", this.href(po));
      await refresh();
    }));

    // the bar takes the person to the confirmation form on the Delivery tab
    on("poAckOpen", () => {
      this.openTab(po, "supplier");
      find("poConfirmationForm").hidden = false;
      const card = find("poAckCard");
      if (card) card.scrollIntoView({ block: "start", behavior: "smooth" });
      const first = root.querySelector("#poAckCard [data-filter-date]") || find("poAckNote");
      if (first) first.focus({ preventScroll: true });
    });

    // a confirmation typed in after a phone call: the version on screen goes with it, so a later one is never acknowledged unseen
    on("poAckDiscard", () => { find("poConfirmationForm").hidden = true; find("poAckOpen")?.focus(); });
    on("poAck", (button) => run(button, "poDispatchNote", async () => {
      const lines = {};
      for (const field of root.querySelectorAll("#poAckCard [data-filter-date]")) {
        const value = field.value.trim();
        if (!value) continue;
        const date = UI.filterDate(value);
        UI.fieldError(field, date ? "" : "Enter a date such as 1 Dec 2026.");
        if (!date) { field.focus(); return; }
        lines[field.name.slice(4)] = date;
      }
      const note = find("poAckNote");
      if (!await UI.confirmAction({ title: "Record the supplier confirmation?" })) return;
      const res = await API.postJSON(url("acknowledge"), { version: po.version, lines, note: note ? note.value : "" });
      if (!res.ok) throw new Error(this.detail(res.data, "The confirmation was not recorded."));
      const warnings = res.data.warnings || [];
      UI.actionToast({ number: po.id, outcome: "supplier confirmation recorded",
        next: { message: "Ready for receiving" }, detail: warnings.join(" · "), href: this.href(po), kind: warnings.length ? "warning" : "success" });
      await refresh();
    }));

    on("poResubmit", (button) => run(button, "poChangeNote", async () => {
      const res = await API.postJSON(url("resubmit"), { version: po.version });
      if (!res.ok) throw new Error(this.detail(res.data, "The order could not be resubmitted."));
      const held = res.data.status === "held";
      UI.actionToast({ number: po.id, outcome: held ? "held" : "resubmitted for approval",
        next: { message: held ? "Review the hold on the order" : "Waiting for approval" }, href: this.href(po),
        kind: held ? "warning" : "success" });
      await refresh();
    }));
    on("poReviseOpen", () => this.reviseForm(po, controls, root, refresh));
    on("poCancelOpen", () => this.cancelForm(po, root, refresh));
    on("poCloseOpen", () => this.closeForm(po, root, refresh));
    root.querySelectorAll("#poMoreActions .suite-overflow-body .btn").forEach((button) => {
      button.addEventListener("click", () => { button.closest("details").open = false; });
    });
    on("poShortWithdraw", (button) => run(button, "poChangeNote", async () => {
      const waiting = ((po.closure || {}).short_closes || []).find((s) => s.can_withdraw);
      if (!waiting) return;
      if (!await UI.confirmAction({
        title: "Withdraw short-close?", confirmLabel: "Withdraw", danger: true,
        message: `${waiting.id} (${UI.money(waiting.value, true)}). Outstanding items stay on order.`,
      })) return;
      const res = await API.postJSON(url(`short-closes/${encodeURIComponent(waiting.id)}/withdraw`), {});
      if (!res.ok) throw new Error(this.detail(res.data, "The short-close could not be withdrawn."));
      UI.actionToast({ number: po.id, outcome: "balance closure withdrawn", next: { message: "Outstanding items remain on order" }, href: this.href(po) });
      await refresh();
    }));
  },

  /**
   * What the History tab used to carry, kept as real actions in the More menu: the versions to compare, the approval and
   * budget with the decision trail, and the advance request. Each opens in a side panel and goes when it is closed.
   */
  wireExtras(po, controls, root) {
    const host = root.querySelector("#poExtra");
    const open = (title, body, after) => {
      UI.openPreview(host, { id: "poExtraPanel", title, body: `<div class="u-stack">${body}</div>` }, { opener: document.activeElement });
      after?.();
    };
    const on = (id, fn) => root.querySelector(`#${id}`)?.addEventListener("click", fn);
    on("poCompareOpen", () => open("Compare order versions", this.versionsCard(po), () => this.mountVersions(po, controls)));
    const approval = () => open("Approval and budget", `<div class="rec-division">${this.approvalCard(po)}${this.budgetCard(po)}</div>
      <div data-po-decision-trail></div>`, () => {
      const params = Router.context?.params || {};
      if (po.can_read_evidence) void DecisionTrail.mount(host.querySelector("[data-po-decision-trail]"), {
        type: "po", id: po.id, version: params.trailVersion, reveal: params.trail === "1",
      });
    });
    on("poApprovalOpen", approval);
    on("poAdvanceOpen", () => open("Request an advance", this.advanceCard(po), () => this.mountAdvance(po, host)));
    root.querySelectorAll("#poMoreActions .suite-overflow-body .btn").forEach((button) => {
      button.addEventListener("click", () => { button.closest("details").open = false; });
    });
    if (Router.context?.params?.trail === "1") approval();
  },

  /** A change form opens with the versions it makes: the tab is shown, and closed again without a change. */
  showForm(html, root) {
    const find = (id) => root.querySelector(`#${id}`);
    const box = find("poChangeForm");
    if (!box) return;
    const home = find("poNoteHome");
    const kept = find("poChangeNote");
    if (kept && home && !home.contains(kept)) home.appendChild(kept); // never lost with the form it sat in
    box.innerHTML = html;
    box.hidden = false;
    this.note("", root);
    box.querySelector("input, textarea, select")?.focus();
    // a refusal of the form is written under its own buttons: the one note moves into the form while it is open
    const note = find("poChangeNote");
    const slot = box.querySelector("[data-note-slot]");
    if (note && slot) slot.appendChild(note);
    const discard = find("poChangeDiscard");
    if (discard) discard.addEventListener("click", () => this.hideForm(root));
  },

  hideForm(root) {
    const find = (id) => root.querySelector(`#${id}`);
    const box = find("poChangeForm");
    if (!box) return;
    const note = find("poChangeNote");
    const home = find("poNoteHome");
    if (note && home && !home.contains(note)) home.appendChild(note);
    box.hidden = true;
    box.innerHTML = "";
    this.note("", root);
  },

  /** The reason a change needs, in a row of its own. */
  reasonField(placeholder) {
    return `<div class="form-grid u-mt-3"><label>Reason (required)
      <textarea id="poChangeReason" rows="2" placeholder="${this.esc(placeholder)}"></textarea></label></div>`;
  },

  formFoot(primaryId, primaryLabel) {
    return `<div data-note-slot class="u-mt-2"></div>${UI.formActions({
      primary: `<button type="button" class="btn btn-primary" id="${primaryId}">${primaryLabel}</button>`,
      secondary: '<button type="button" class="btn" id="poChangeDiscard">Cancel</button>',
    })}`;
  },

  /** A new version: quantity, needed date and price of each open line, and the delivery place, terms or payment terms. */
  reviseForm(po, controls, root, refresh) {
    const find = (id) => root.querySelector(`#${id}`);
    const options = (controls && controls.options) || { locations: [], payment_terms: [] };
    const places = (options.locations || []).filter((l) => l.code !== po.ship_to).map((l) =>
      `<option value="${this.esc(l.code)}">${this.esc(l.name || l.code)} (${this.esc(l.code)}, state ${this.esc(l.state)})</option>`).join("");
    const terms = (options.payment_terms || []).filter((t) => t.code !== po.payment_terms).map((t) =>
      `<option value="${this.esc(t.code)}">${this.esc(t.name || t.code)}${t.advance_pct ? ` (${this.esc(formatQty(t.advance_pct))}% advance)` : ""}</option>`).join("");
    const current = (options.payment_terms || []).find((t) => t.code === po.payment_terms);
    const rows = this.openLines(po).map((l) => `<tr data-line="${this.esc(l.line_no)}">
      <td>${this.esc(l.line_no)}. ${this.esc(l.name)}
        <div class="cell-muted">${this.esc(formatQty(l.qty))} ${this.esc(UI.unit(l.uom))} ordered${l.need_by ? ` · needed by ${UI.date(l.need_by)}` : ""}</div></td>
      <td><label class="sr-only" for="rev-qty-${this.esc(l.line_no)}">New quantity for line ${this.esc(l.line_no)}</label>
        <input class="rev-qty u-w-input-md" id="rev-qty-${this.esc(l.line_no)}" type="number" min="0" step="any" placeholder="New quantity"></td>
      <td>${UI.filterDateField({ label: "New date", name: `rev-${l.line_no}` })}</td>
      <td>${l.source === "contract" ? `<label class="u-row u-text-sm"><input type="checkbox" class="rev-reprice"> Use the contract price in force</label>` : ""}</td>
    </tr>`).join("");
    this.showForm(`<section class="card">
      <div class="card-head"><div><h2 class="card-title">Change the Order</h2>
        </div></div>
      <div class="card-body">
        <div class="form-grid">
          <label>Delivery place<select id="poHdrPlace"><option value="">Unchanged: ${this.esc(po.ship_to_name || po.ship_to)}</option>${places}</select></label>
          <label>Payment terms<select id="poHdrTerms"><option value="">Unchanged: ${this.esc(current ? current.name : po.payment_terms || "none")}</option>${terms}</select></label>
          <label>Delivery terms<input id="poHdrDelivery" maxlength="200" placeholder="Unchanged: ${this.esc(Terms.delivery(po.delivery_terms))}"></label>
        </div>
        <div class="table-wrap u-mt-3"><table class="data-table">
          <thead><tr><th>Line</th><th>New quantity</th><th>New date needed</th><th>Price</th></tr></thead>
          <tbody>${rows}</tbody>
        </table></div>
        ${this.reasonField("Reason for the change")}
        <p class="cell-muted u-mt-2 u-mb-0">Delivery place, payment terms, a higher price or quantity, a date beyond the tolerance or a higher total go for approval again; delivery terms and other changes need only the supplier's new acknowledgement.</p>
        ${this.formFoot("poRevGo", "Make a new version")}
      </div>
    </section>`, root);
    const go = find("poRevGo");
    root.querySelectorAll("#poChangeForm [data-filter-date]").forEach((field) => {
      field.required = false;
      if (field.value === "—") field.value = "";
    });
    if (go) go.addEventListener("click", () => {
      const box = find("poChangeForm");
      const lines = [];
      for (const tr of box.querySelectorAll("tr[data-line]")) {
        const line = { line_no: Number(tr.dataset.line) };
        const qty = tr.querySelector(".rev-qty").value;
        const field = tr.querySelector("[data-filter-date]");
        const date = UI.filterDate(field.value);
        UI.fieldError(field, !field.value.trim() || date ? "" : "Enter a date such as 1 Dec 2026.");
        if (field.value.trim() && !date) { field.focus(); return; }
        const reprice = tr.querySelector(".rev-reprice");
        if (qty) line.qty = qty;
        if (date) line.need_by = date;
        if (reprice && reprice.checked) line.reprice = true;
        if (Object.keys(line).length > 1) lines.push(line);
      }
      const header = {};
      const place = find("poHdrPlace").value;
      const pay = find("poHdrTerms").value;
      const delivery = find("poHdrDelivery").value.trim();
      if (place) header.ship_to_location = place;
      if (pay) header.payment_terms_code = pay;
      if (delivery) header.delivery_terms = delivery;
      this.change(go, po, root, refresh, "revise", { version: po.version, lines, ...(Object.keys(header).length ? { header } : {}) });
    });
  },

  /** Cancelling ends the order: the form says which order and how much, and is itself the confirmation. */
  cancelForm(po, root, refresh) {
    const find = (id) => root.querySelector(`#${id}`);
    this.showForm(`<section class="card">
      <div class="card-head"><div><h2 class="card-title">Cancel the Order</h2>
        <p class="card-sub">${this.esc(po.id)}, version ${this.esc(po.version)}, ${UI.money(po.total, true)}, is ended; the supplier is told and nothing more is expected against it. This cannot be undone.</p></div></div>
      <div class="card-body">
        ${this.reasonField("Reason for cancellation")}
        <label class="u-row u-text-sm u-mt-3"><input type="checkbox" id="poCancelAgain"> Order these lines again (a different supplier or price is wanted)</label>
        ${this.formFoot("poCancelGo", "Cancel the order")}
      </div>
    </section>`, root);
    const go = find("poCancelGo");
    if (go) go.addEventListener("click", () => this.change(go, po, root, refresh, "cancel", { reorder: !!find("poCancelAgain").checked }));
  },

  async closeForm(po, root, refresh) {
    const find = (id) => root.querySelector(`#${id}`);
    this.showForm(`<section class="card"><div class="card-body">${UI.loadingState(2, "Reading the balance to close…")}</div></section>`, root);
    const pending = find("poChangeForm").firstElementChild;
    let res;
    let got = {};
    try {
      res = await Auth.fetch(`${API.base}/api/purchase-orders/${encodeURIComponent(po.id)}/close-balance/preview`);
      got = await res.json().catch(() => ({}));
    } catch {
      res = null;
    }
    if (!pending.isConnected) return;
    if (!res || !res.ok) {
      this.hideForm(root);
      this.note(this.detail(got, "The balance to close could not be read. Reload the page to try again."), root);
      return;
    }
    const rows = (got.lines || []).map((l) => `<tr>
      <td><input type="checkbox" class="close-line" value="${this.esc(l.line)}" checked aria-label="Close line ${this.esc(l.line)}"></td>
      <td>${this.esc(l.line)}. ${this.esc(l.item)}</td>
      <td>${this.esc(formatQty(l.balance))} ${this.esc(UI.unit(l.uom))}</td>
      <td>${UI.money(l.value, true)}</td>
    </tr>`).join("");
    const flags = (got.flags || []).map((f) => this.esc(f.words)).join("; ");
    const decision = got.risk === "low" ? "Closes now" : `Goes to ${this.esc(UI.person(got.approver, got.approver_name, "the approver"))}${flags ? ` because ${flags}` : ""}`;
    this.showForm(`<section class="card">
      <div class="card-head"><div><h2 class="card-title">Close What Is Still to Come</h2>
        </div></div>
      <div class="card-body">
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>Close</th><th>Line</th><th>Balance</th><th>Value</th></tr></thead><tbody>${rows}</tbody>
        </table></div>
        <p class="u-mt-3 u-mb-0"><strong>${UI.money(got.value, true)}</strong> · ${decision}</p>
        ${this.reasonField("Reason for closing the balance")}
        ${this.formFoot("poCloseGo", got.risk === "low" ? "Close the balance" : "Send for approval")}
      </div>
    </section>`, root);
    const go = find("poCloseGo");
    go.addEventListener("click", () => {
      const lines = [...root.querySelectorAll(".close-line:checked")].map((el) => Number(el.value));
      this.change(go, po, root, refresh, "close-balance", { lines });
    });
  },

  /** A revise, cancel or close: the reason on the form goes with it; a refusal stays on the form so it can be fixed. */
  async change(button, po, root, refresh, verb, body) {
    const reason = root.querySelector("#poChangeReason");
    await this.run(button, "poChangeNote", async () => {
      const res = await API.postJSON(`/api/purchase-orders/${encodeURIComponent(po.id)}/${verb}`, { ...body, reason: reason ? reason.value : "" });
      if (!res.ok) {
        root.querySelector("#poChangeNote")?.scrollIntoView({ block: "nearest" });
        throw new Error(this.detail(res.data, "That did not work."));
      }
      const outcome = verb === "cancel" ? "cancelled"
        : verb === "close-balance" ? (res.data.status === "waiting_approval" ? "balance closure requested" : "balance closed")
          : `version ${res.data.version} created`;
      const destination = verb === "cancel" ? (body.reorder ? "Buyer to review replacement demand" : "View order activity")
        : verb === "close-balance" && res.data.status === "waiting_approval" ? "Waiting for approval"
          : verb === "revise" && res.data.reapproval ? "Waiting for order approval"
          : verb === "revise" && res.data.supplier_told ? "Waiting for supplier confirmation"
            : res.data.outcome || "Review the updated order";
      if (verb === "revise" && root.tagName !== "DIALOG") this.tabOf = { id: po.id, key: "versions" };
      await refresh();
      // told only once the page shows the new state
      UI.actionToast({ number: po.id, outcome, next: { message: destination }, href: this.href(po) });
    }, root);
  },

  // ------------------------------------------------------------------ versions, and any two side by side

  APPROVAL_LABEL: { approved: "Approved", carried: "Approval carried", waiting: "Waiting for approval" },
  MONEY_FIELDS: ["taxable", "cgst", "sgst", "igst", "total", "unit_price", "amount"],

  /**
   * The one versions list: each version as the order said it, who made it and why, its approval, and what the supplier
   * has of it — with what changed, from the change record, beside the version it made. Any two versions side by side.
   */
  async mountVersions(po, controls) {
    const box = document.getElementById("poVersionsBox");
    const list = document.getElementById("poVersionsList");
    if (!box || !list) return;
    let rows = null;
    try {
      const res = await Auth.fetch(`${API.base}/api/purchase-orders/${encodeURIComponent(po.id)}/versions`);
      if (res.ok) rows = await res.json();
    } catch { /* said below */ }
    if (!box.isConnected) return; // the page was drawn again meanwhile; its own call fills the new box
    if (!Array.isArray(rows)) {
      list.innerHTML = `<p class="cell-muted u-m-0">The versions of this order could not be read. Reload the page to try again.</p>`;
      const go = document.getElementById("poCmpGo");
      if (go) go.disabled = true;
      return;
    }
    if (!rows.length) {
      list.innerHTML = `<p class="cell-muted u-m-0">No version of this order has been kept yet.</p>`;
      const go = document.getElementById("poCmpGo");
      if (go) go.disabled = true;
      return;
    }
    const changes = new Map((controls.history || []).map((h) => [String(h.version), h]));
    const options = (pick) => rows.map((v) => `<option value="${this.esc(v.version)}"${v.version === pick ? " selected" : ""}>Version ${this.esc(v.version)}</option>`).join("");
    // the current version against the one last approved (what an approver needs), else the one before it
    const current = rows[0].version;
    const approved = po.approved_version && po.approved_version !== current ? po.approved_version : null;
    const from = approved || (rows[1] ? rows[1].version : current);
    list.innerHTML = `<div class="table-wrap"><table class="data-table">
      <colgroup><col style="width:110px"><col><col style="width:170px"><col style="width:130px"><col style="width:26%"></colgroup>
      <thead><tr><th>Version</th><th>What changed</th><th>By</th><th>Approved</th><th>With the supplier</th></tr></thead>
      <tbody>${rows.map((v, i) => this.versionRow(v, changes.get(String(v.version)), i === rows.length - 1, po.id)).join("")}</tbody>
    </table></div>`;
    box.querySelectorAll(".po-ver-pdf").forEach((button) => button.addEventListener("click", () =>
      this.openPdf(button, `/api/purchase-orders/${encodeURIComponent(po.id)}/versions/${encodeURIComponent(button.dataset.version)}/pdf`)));
    const selects = { from: box.querySelector("#poCmpFrom"), to: box.querySelector("#poCmpTo"), out: box.querySelector("#poCmpOut") };
    if (!selects.from || !selects.to || !selects.out) return;
    selects.from.innerHTML = options(from);
    selects.to.innerHTML = options(current);
    const compare = () => {
      const a = selects.from.value;
      const b = selects.to.value;
      if (a !== b) return this.showComparison(po, a, b, selects.out);
      selects.out.innerHTML = `<div class="cell-muted">${rows.length > 1 ? "Pick two different versions." : "This is the only version so far: nothing to compare yet."}</div>`;
    };
    const go = box.querySelector("#poCmpGo");
    if (go) go.addEventListener("click", compare);
    compare();
  },

  /** One version: the version, what it changed, who made it, its approval, and what the supplier has of it. */
  versionRow(v, change, first = false, poId = "") {
    const h = change || {};
    const said = (h.said || []).length ? `<div>${this.esc(h.said.join("; "))}</div>` : "";
    const reason = h.reason || v.reason;
    const reasonLine = reason ? `<div class="cell-muted">${this.esc(reason)}</div>` : "";
    const totals = h.total_before && h.total_after
      ? `<div class="cell-muted">Total ${UI.money(h.total_before, true)} → ${UI.money(h.total_after, true)}</div>`
      : "";
    const outcome = h.outcome ? `<div class="cell-muted">${this.esc(h.outcome)}</div>` : "";
    const what = said || reasonLine || totals || outcome
      ? `${said}${reasonLine}${totals}${outcome}${(v.material || []).length ? `<div class="cell-muted">Material: ${this.esc(v.material.join("; "))}</div>` : ""}`
      : `<span class="cell-muted">${first ? "First issue" : "No change recorded"}</span>`;
    const withSupplier = v.acknowledged_at
      ? `Acknowledged ${this.esc(this.ACK_VIA[v.ack_via] || "")}${v.ack_with_code ? " with a code" : ""}${v.ack_address ? ` by ${this.esc(v.ack_address)}` : ""} on ${UI.date(v.acknowledged_at)}${Object.keys(v.ack_lines || {}).length ? ` (${Object.entries(v.ack_lines).map(([n, d]) => `line ${this.esc(n)} ${UI.date(d)}`).join(", ")})` : ""}${v.ack_note ? ` “${this.esc(v.ack_note)}”` : ""}`
      : v.sent_at ? `Sent ${UI.date(v.sent_at)} to ${this.esc(v.sent_to)} · not acknowledged` : "Not sent";
    return `<tr>
      <td><strong>Version ${this.esc(v.version)}</strong>${v.current ? ` ${UI.pill("Current", "done")}` : ""}
        ${v.document ? `<div><button type="button" class="btn btn-ghost btn-sm po-ver-pdf" data-version="${this.esc(v.version)}" aria-label="Open the PDF of version ${this.esc(v.version)}">PDF</button></div>` : ""}
        ${poId ? `<a class="dash-text-link" aria-label="Decision trail for version ${this.esc(v.version)}"
          href="#/purchase-orders/${encodeURIComponent(poId)}?${new URLSearchParams({ tab: "approval", trail: "1", trailVersion: v.version })}">Decision trail</a>` : ""}</td>
      <td>${what}</td>
      <td>${this.esc(v.made_by_name)}<div class="cell-muted">${UI.date(v.made_at)}</div></td>
      <td>${v.approval ? this.esc(this.APPROVAL_LABEL[v.approval] || v.approval) : "—"}</td>
      <td class="cell-muted">${withSupplier}</td>
    </tr>`;
  },

  cmpValue(field, value) {
    if (value === null || value === undefined || value === "") return '<span class="cell-muted">none</span>';
    if (this.MONEY_FIELDS.includes(field)) return UI.money(value, true);
    if (field === "need_by") return UI.date(value);
    if (field === "qty") return this.esc(formatQty(value));
    return this.esc(this.words(value));
  },

  async showComparison(po, a, b, out) {
    if (!out) return;
    out.innerHTML = UI.loadingState(2, "Comparing the versions…");
    let res = null;
    let data = {};
    try {
      res = await Auth.fetch(`${API.base}/api/purchase-orders/${encodeURIComponent(po.id)}/versions/compare?from=${encodeURIComponent(a)}&to=${encodeURIComponent(b)}`);
      data = await res.json().catch(() => ({}));
    } catch { /* said below */ }
    if (!out.isConnected) return;
    if (!res || !res.ok) { out.innerHTML = `<div class="cell-muted">${this.esc(this.detail(data, "These versions could not be compared. Reload the page to try again."))}</div>`; return; }
    // the newer value is the one that changed: written strong, so it reads without a colour
    const row = (what, f) => `<tr><td>${what}</td><td>${this.cmpValue(f.field, f.before)}</td><td><strong>${this.cmpValue(f.field, f.after)}</strong></td></tr>`;
    const body = [
      ...(data.header || []).map((f) => row(this.esc(f.label), f)),
      ...(data.lines || []).flatMap((l) => l.fields.map((f) => row(`Line ${this.esc(l.line_no)}: ${this.esc(f.label)}`, f))),
      ...(data.charges || []).flatMap((c) => c.fields.map((f) => row(`${c.type === "freight" ? "Freight" : "Packing and forwarding"}: ${this.esc(f.label)}`, f))),
    ].join("");
    out.innerHTML = body
      ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>What</th><th>Version ${this.esc(data.from)}</th><th>Version ${this.esc(data.to)}</th></tr></thead><tbody>${body}</tbody></table></div>`
      : '<div class="cell-muted">Nothing on the order differs between these versions.</div>';
  },

  // ------------------------------------------------------------------ the supplier's answer

  CHANGE_STATUS: { proposed: "To decide", waiting_approval: "Waiting", accepted: "Accepted", rejected: "Rejected", withdrawn: "Withdrawn", stale: "Stale: the order changed since" },
  CHANGE_TONE: { proposed: "waiting", waiting_approval: "waiting", accepted: "done", rejected: "blocked", withdrawn: "draft", stale: "draft" },
  CHANGE_WHAT: { price: "Price a piece", date: "Delivery date", qty: "Quantity", decline: "The order" },

  /** An asked value as people read it (a price, a date, a quantity); the server sends the stored form. */
  changeValue(kind, value) {
    if (value === null || value === undefined || value === "") return "—";
    if (kind === "price") return UI.money(value, true);
    if (kind === "date") return UI.date(value);
    if (kind === "qty") return formatQty(value);
    return this.esc(value);
  },

  /** What the supplier asked for (old value beside new, which a person accepts or rejects) and what it says it has shipped. */
  async mountSupplierAnswer(po, root, refresh) {
    const box = root.querySelector("#poAnswerBox");
    if (!box) return;
    let answer = null;
    try {
      const res = await Auth.fetch(`${API.base}/api/purchase-orders/${encodeURIComponent(po.id)}/supplier-answer`);
      if (res.ok) answer = await res.json();
    } catch { /* said below */ }
    if (!box.isConnected) return;
    if (!answer) {
      box.innerHTML = UI.card({ title: "Supplier's answer", body: '<p class="cell-muted u-m-0">Supplier changes could not load.</p>' });
      return;
    }
    const changes = answer.changes || [];
    const waiting = changes.filter((c) => c.status === "proposed" || c.status === "waiting_approval");
    if (waiting.length) {
      this.setTabCount("supplier", waiting.length, waiting.some((c) => c.can_decide));
      this.setNow(this.changeNow(waiting[0]));
    }
    if (!changes.length) { box.innerHTML = ""; return; }
    box.innerHTML = `<section class="card">
      <div class="card-head"><div><h2 class="card-title">Supplier's answer</h2></div>
        ${waiting.length ? `<div class="card-actions">${UI.pill(plural(waiting.length, "change") + " waiting", "waiting")}</div>` : ""}</div>
      <div class="card-body u-stack"><div class="kpi-label">Changes asked for</div>${changes.map((c) => this.changeBlock(c)).join("")}</div>
    </section>`;
    // each change has its own bar: the answer, and any refusal, is written beside its buttons
    const decide = (row, button, accept) => this.run(button, `chg-out-${row.dataset.change}`, async () => {
      const note = row.querySelector(".chg-note");
      const why = note ? note.value.trim() : "";
      if (!accept) {
        if (!why) throw new Error("A reason is needed to reject the supplier's change.");
        if (!await UI.confirmAction({
          title: "Reject the supplier’s change?", confirmLabel: "Reject change", danger: true,
          message: `"${row.dataset.what}". The supplier is told and the order stands.`,
        })) return;
      }
      const r = await API.postJSON(`/api/supplier-changes/${encodeURIComponent(row.dataset.change)}/decide`, { accept, note: why });
      if (!r.ok) throw new Error(this.detail(r.data, accept ? "The change was not accepted." : "The change was not rejected."));
      UI.actionToast({ number: po.id, outcome: accept ? "supplier change accepted" : "supplier change rejected",
        next: { message: r.data.status === "waiting_approval" ? "Waiting for Manager approval"
          : accept ? "Review the updated order" : "Order stays with the supplier" }, href: this.href(po) });
      await refresh();
    }, root);
    box.querySelectorAll("[data-change]").forEach((row) => {
      const yes = row.querySelector(".chg-yes");
      const no = row.querySelector(".chg-no");
      if (yes) yes.addEventListener("click", () => decide(row, yes, true));
      if (no) no.addEventListener("click", () => decide(row, no, false));
    });
  },

  /** One change: the line, the old value beside the asked one, the tolerance, the supplier's reason and one decision bar. */
  changeBlock(c) {
    const id = this.esc(c.id);
    const priceNote = c.kind === "price" && c.rise_pct !== null && c.rise_pct !== undefined
      ? `<div class="cell-muted">${this.esc(c.rise_pct)}% above the first approved price ${UI.money(c.base_value, true)}</div>`
      : "";
    const tolerance = c.kind === "price" && c.status === "proposed"
      ? `<div class="cell-muted">${c.within_tolerance
        ? (c.can_decide ? "Within the price tolerance: yours to accept" : "Within the price tolerance")
        : "Above the price tolerance. Accepting sends it to the Manager."}</div>`
      : "";
    const decision = c.can_decide
      ? UI.decisionBar({
        label: "Decide this change",
        note: c.kind === "price" && !c.within_tolerance
          ? "Accepting this price makes a new version and sends it to the Manager."
          : "Accepting makes a new version, which the supplier confirms again. Rejecting tells the supplier and the order stands.",
        fields: `<label class="field">Reason (needed to reject)
          <input class="chg-note" id="chg-note-${id}" placeholder="Rejection reason"></label>`,
        actions: `<button type="button" class="btn btn-primary chg-yes">Accept</button>
          <button type="button" class="btn chg-no">Reject</button>
          <span id="chg-out-${id}" class="cell-muted u-warning" role="status"></span>`,
      })
      : "";
    return `<div class="panel u-m-0" data-change="${id}" data-what="${this.esc(c.what)}">
      <div class="u-row-between">
        <div>
          <div class="u-strong">${this.esc(c.what)}</div>
          <div class="cell-muted">${c.source === "email" ? "By email" : "Through its link"} · ${UI.date(c.at)}</div>
        </div>
        ${UI.pill(this.CHANGE_STATUS[c.status] || c.status, this.CHANGE_TONE[c.status] || "draft")}
      </div>
      <div class="table-wrap u-mt-2">
        <table class="data-table">
          <thead><tr><th>Line</th><th>What</th><th>On the order</th><th>Asked</th></tr></thead>
          <tbody><tr>
            <td>${c.line_no ? `Line ${this.esc(c.line_no)}` : "The order"}</td>
            <td>${this.esc(this.CHANGE_WHAT[c.kind] || String(c.kind || "").replace(/_/g, " "))}</td>
            <td>${this.changeValue(c.kind, c.old_value)}</td>
            <td><strong>${this.changeValue(c.kind, c.new_value)}</strong></td>
          </tr></tbody>
        </table>
      </div>
      ${priceNote}${tolerance}
      ${c.reason ? `<div class="cell-muted u-mt-2">“${this.esc(c.reason)}”</div>` : ""}
      ${c.waiting_for ? `<div class="cell-muted">Waiting for ${this.esc(c.waiting_for)}</div>` : ""}
      ${c.decision_note ? `<div class="cell-muted">${this.esc(c.decision_note)}</div>` : ""}
      ${c.version_made ? `<div class="cell-muted">Made version ${this.esc(c.version_made)}</div>` : ""}
      ${decision}
    </div>`;
  },

  /** The one sentence over the page when a change waits: what was asked, and who it waits for. */
  changeNow(c) {
    const who = c.can_decide ? "It is yours to decide." : c.waiting_for ? `It waits for ${c.waiting_for}.` : "";
    return `The supplier asked for a change: ${c.what}.${who ? ` ${who}` : ""}`;
  },

  /** Replaces the flow strip's own sentence with one that knows what this order's page has read. */
  setNow(text) {
    if (!text) return;
    const next = document.getElementById("poNextStep");
    if (next) next.innerHTML = `<strong>Review supplier change</strong> · ${this.esc(text)}`;
  },
};
