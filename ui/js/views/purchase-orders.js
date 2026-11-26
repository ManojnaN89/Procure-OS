/**
 * Purchase orders: the register, and the order document.
 *
 * The register says what is on order, from which supplier, for which request, who has to approve it and where it is.
 * The document is one page with five jobs, so five tabs under the one action bar: the order as the supplier has it
 * (lines, tax, terms, the approval and why it was or was not touchless), the supplier's answer, where delivery stands,
 * the versions with a comparison and the change, close and cancel forms, and the trace. The seven-step flow strip and
 * its one "Now:" sentence say where the order is, the same way the request and the quotation page do.
 *
 * Every figure and every permission comes from the server (`GET /api/purchase-orders…`, `/controls`,
 * `/versions`, `/supplier-answer`, `/api/trace`); nothing here computes a price, a total or an approval. An action is
 * offered only when the API's `can_*` says this person may take it, so a read-only role reads the document and is told
 * in words what is not theirs to do.
 */
const PurchaseOrdersView = {
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  async render(container, params) {
    if (params && params.id) return this.renderDetail(container, params.id);
    return this.renderList(container);
  },

  // ------------------------------------------------------------------ the register

  /**
   * The register's saved views, one tab each: the whole register first (the view nobody renames), then the desks an
   * order sits on — approval, sending, the supplier, a hold — and finally what is finished. The view a person last
   * chose is remembered; a view with no rows is left out (except "All" and the one open now), so a tab always has
   * something to show.
   */
  VIEWS: [
    { key: "all", label: "All", test: () => true },
    {
      key: "approve", label: "To approve", test: (r) => ["pending", "submitted"].includes(String(r.status)),
      emptyTitle: "Nothing is waiting for approval",
      emptyText: "An order comes here when the approval rule sends it to a person instead of issuing it touchless.",
    },
    {
      key: "send", label: "To send", test: (r) => String(r.status) === "approved" && !r.held,
      emptyTitle: "Nothing is waiting to be sent",
      emptyText: "An approved order waits here until a buyer sends it to the supplier.",
    },
    {
      key: "supplier", label: "With supplier", test: (r) => ["sent", "acknowledged", "part_received"].includes(String(r.status)),
      emptyTitle: "No order is with a supplier",
      emptyText: "Sent orders appear here while the supplier confirms the dates and the goods arrive.",
    },
    {
      key: "hold", label: "On hold", test: (r) => !!r.held,
      emptyTitle: "No order is on hold",
      emptyText: "An order whose price is above the estimate waits here for the person who accepts the price.",
    },
    {
      key: "done", label: "Finished", test: (r) => ["received", "closed", "cancelled", "rejected"].includes(String(r.status)),
      emptyTitle: "No order is finished yet",
      emptyText: "Received, closed, cancelled and rejected orders collect here.",
    },
  ],

  VIEW_KEY: "procureos_purchase_orders_view",

  savedView() {
    try { return localStorage.getItem(this.VIEW_KEY); } catch { return null; }
  },

  rememberView(key) {
    try { localStorage.setItem(this.VIEW_KEY, key); } catch { /* storage blocked; the tab still works */ }
  },

  async renderList(container) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Purchase orders</h1>
          <p>What is on order with suppliers, who has to approve each order, and where the goods are</p>
        </div>
      </div>
      <div id="poSummary" class="cell-muted" role="status" aria-live="polite" style="margin-bottom:10px;"></div>
      <div class="tabs" id="poViews" role="tablist" aria-label="Order views"></div>
      <div class="table-wrap" id="tableWrap">${UI.loadingState(4, "Loading the purchase orders…")}</div>`;
    let rows;
    try {
      rows = await API.listPurchaseOrders();
    } catch {
      const wrap = document.getElementById("tableWrap");
      if (wrap) wrap.innerHTML = UI.errorState({ title: "The purchase orders could not load", text: "Reload the page to try again." });
      return;
    }
    const wrap = document.getElementById("tableWrap");
    if (!wrap) return; // the person has already gone to another page
    this.rows = rows;
    this.summary(rows);
    this.drawRows();
  },

  /** The tab strip and the table are drawn together, so a tab's count and the rows under it never disagree. */
  drawRows() {
    const wrap = document.getElementById("tableWrap");
    const tabs = document.getElementById("poViews");
    if (!wrap || !tabs) return;
    const rows = this.rows || [];
    const counts = Object.fromEntries(this.VIEWS.map((view) => [view.key, rows.filter(view.test).length]));
    if (!this.view || counts[this.view] === undefined) {
      const saved = this.savedView();
      this.view = saved && counts[saved] !== undefined && (saved === "all" || counts[saved]) ? saved : "all";
    }
    if (!rows.length) {
      tabs.innerHTML = "";
      wrap.innerHTML = UI.emptyState({
        title: "No purchase orders yet",
        text: "An order is made when an approved request has a contract price or an awarded quotation.",
        next: "open the quotations",
        actions: `<a class="btn btn-primary btn-sm" href="#/rfqs">See the quotations</a>`,
        icon: "ti-file-invoice",
      });
      return;
    }
    tabs.innerHTML = this.VIEWS
      .filter((view) => view.key === "all" || counts[view.key] || view.key === this.view)
      .map((view) => `<button type="button" class="tab${view.key === this.view ? " active" : ""}" role="tab" aria-selected="${view.key === this.view}" data-view="${view.key}">${view.label}<span class="count">${counts[view.key]}</span></button>`)
      .join("");
    tabs.querySelectorAll(".tab").forEach((el) => el.addEventListener("click", () => {
      this.view = el.dataset.view;
      this.rememberView(this.view);
      this.drawRows();
    }));
    const view = this.VIEWS.find((v) => v.key === this.view);
    const shown = rows.filter(view.test);
    if (!shown.length) {
      wrap.innerHTML = UI.emptyState({
        title: view.emptyTitle || "Nothing in this list",
        text: view.emptyText || "Try another tab above.",
        compact: true,
        icon: "ti-file-invoice",
      });
      return;
    }
    wrap.innerHTML = `
      <table class="data-table">
        <thead><tr><th>Order</th><th>Supplier</th><th>For request</th><th>Deliver to</th><th>Amount</th><th>Approval</th><th>Status</th></tr></thead>
        <tbody>${shown.map((r) => this.listRow(r)).join("")}</tbody>
      </table>`;
    wrap.querySelectorAll("tr[data-id]").forEach((tr) => {
      const open = () => { window.location.hash = `#/purchase-orders/${encodeURIComponent(tr.dataset.id)}`; };
      tr.addEventListener("click", () => open());
      tr.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
    });
    UI.enhanceTables(wrap);
  },

  /** One quiet line over the register: how many are waiting for approval, with a supplier, or on hold. */
  summary(rows) {
    const box = document.getElementById("poSummary");
    if (!box) return;
    const waiting = rows.filter((r) => ["pending", "submitted"].includes(String(r.status))).length;
    const withSupplier = rows.filter((r) => ["sent", "acknowledged", "part_received"].includes(String(r.status))).length;
    const onHold = rows.filter((r) => r.held).length;
    const parts = [plural(rows.length, "order")];
    if (waiting) parts.push(`${waiting} waiting for approval`);
    if (withSupplier) parts.push(`${withSupplier} with a supplier`);
    if (onHold) parts.push(`${onHold} on hold`);
    box.textContent = parts.join(" · ");
  },

  listRow(r) {
    const status = String(r.status || "");
    const waits = this.waitsFor(r);
    const hold = r.held
      ? `<div class="cell-muted" style="color:var(--color-warning-text);"><strong>held:</strong> price above the estimate</div>`
      : "";
    return `<tr data-id="${this.esc(r.id)}" tabindex="0" aria-label="Open order ${this.esc(r.id)}">
      <td><span class="doc-no">${this.esc(r.id)}</span><div class="cell-muted">${formatDate(r.created_at)}</div></td>
      <td>${this.esc(r.supplier)}<div class="cell-muted">${this.esc(r.supplier_code)}</div></td>
      <td><span class="doc-no">${this.esc(r.request_no)}</span></td>
      <td>${this.esc(r.ship_to_name || r.ship_to)}<div class="cell-muted">${this.esc(r.ship_to)}</div></td>
      <td>${formatCurrency(r.amount)}</td>
      <td>${this.tierCell(r)}</td>
      <td>${statusBadge(status)}
        ${waits ? `<div class="cell-muted">${waits}</div>` : ""}
        ${hold}</td>
    </tr>`;
  },

  /**
   * Who the order waits for, in words, from its status and the approval's own answer (never from the person's role).
   * The badge carries finished and stopped states, so those add nothing here.
   */
  waitsFor(r) {
    const status = String(r.status || "").toLowerCase();
    if (r.held) return ""; // the hold line says what stops it
    if (status === "pending" || status === "submitted") {
      return r.waiting_for ? `waiting for ${this.esc(r.waiting_for)}` : "waiting for an approver";
    }
    if (status === "approved") return "waiting for a buyer to send it";
    if (status === "sent") return "waiting for the supplier to confirm";
    if (status === "acknowledged") return "waiting for the goods";
    if (status === "part_received") return "waiting for the rest of the goods";
    if (status === "received") return "nothing left to deliver";
    return "";
  },

  TIER_LABEL: { buyer: "Touchless", purchase_manager: "Purchase manager", director: "Director", cfo: "CFO" },

  tierLabel(tier) {
    return this.TIER_LABEL[tier] || String(tier || "").replace(/_/g, " ");
  },

  /** The approval tier, and the person or the system that signs it; the Touchless badge where the system issued it. */
  tierCell(po) {
    if (!po.tier) return "";
    const badge = po.touchless ? ` ${UI.pill("Touchless", "done")}` : "";
    const who = po.waiting_for ? this.esc(po.waiting_for) : po.touchless ? "" : this.esc(po.approver || "");
    return `${this.esc(this.tierLabel(po.tier))}${badge}${who ? `<div class="cell-muted">${who}</div>` : ""}`;
  },

  // ------------------------------------------------------------------ the document

  async renderDetail(container, id) {
    container.innerHTML = `
      <div class="page-header">
        ${UI.backLink("#/purchase-orders", "Purchase orders")}
        <h1><span class="doc-no">${this.esc(id)}</span></h1>
      </div>
      <div class="card"><div class="card-body">${UI.loadingState(5, "Loading the purchase order…")}</div></div>`;
    let po;
    let controls = null;
    try {
      [po, controls] = await Promise.all([API.getPurchaseOrder(id), this.controls(id)]);
    } catch {
      if (!document.body.contains(container)) return;
      container.innerHTML = `
        <div class="page-header">${UI.backLink("#/purchase-orders", "Purchase orders")}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>
        ${UI.errorState({ title: "This purchase order could not load", text: "It may not exist, or you may not have access to it. Reload the page to try again." })}`;
      return;
    }
    if (!document.body.contains(container)) return; // the person has already gone to another page
    this.po = po;
    this.poControls = controls;
    container.innerHTML = this.document(po, controls);
    this.wire(po, controls);
    this.mountAdvance(po);
    this.mountVersions(po);
    this.mountSupplierAnswer(po);
    const messages = document.getElementById("supplierMessagesBox");
    if (messages && po.sent_at) SupplierMessages.mount(messages, "orders", po.id);
    TracePanel.mount(document.getElementById("poTraceBox"), po.id).then((trace) => this.fillInvoices(trace));
    const flash = this.takeFlash();
    if (flash) UI.toast(flash.text, flash.kind);
  },

  /** `GET /controls` is optional for drawing: a person who may not change an order still reads the document. */
  async controls(id) {
    try {
      const res = await Auth.fetch(`${API.base}/api/purchase-orders/${encodeURIComponent(id)}/controls`);
      return res.ok ? await res.json() : null;
    } catch {
      return null;
    }
  },

  /**
   * One page, five jobs, so tabs. The first view is the order as the supplier has it; the supplier's answer, where
   * delivery stands, the versions and the trace are one click away. The one action bar stays above the tabs, where it
   * applies to the whole order; the forms it opens live with the versions they make.
   */
  document(po, controls) {
    const c = controls || {};
    const tabs = [
      { key: "order", label: "Order", html: this.orderTab(po) },
      { key: "supplier", label: "Supplier's answer", html: this.supplierTab(po) },
      { key: "delivery", label: "Delivery", html: this.deliveryTab(po) },
      { key: "versions", label: "Changes and versions", html: this.versionsTab(po, c) },
      { key: "trace", label: "Trace", html: '<div id="poTraceBox"></div>' },
    ];
    const remembered = this.tabOf && this.tabOf.id === po.id ? this.tabOf.key : null;
    return `
      ${this.pageHeader(po)}
      ${po.cancel_reason ? UI.callout("danger", "", `<p><strong>Cancelled:</strong> ${this.esc(po.cancel_reason)}</p>`) : ""}
      ${po.hold_reason ? UI.callout("warning", "On hold until a person accepts the price", `<p>${this.esc(po.hold_reason)}</p>`) : ""}
      <div id="poFlow">${FlowStrip.forOrder(po, this.nowNote(po))}</div>
      ${this.decisionBar(po, c)}
      <div id="poChangeNote" class="cell-muted" role="status" style="display:none;color:var(--color-warning-text);"></div>
      ${UI.tabs("poTabs", tabs, remembered || "order")}`;
  },

  /** The order as the supplier has it: its lines and tax, the order's terms, who signed it, why it was or was not touchless. */
  orderTab(po) {
    return `<div class="doc-layout">
      <div class="doc-main">
        ${this.linesCard(po)}
        ${this.touchlessCard(po)}
      </div>
      <div class="doc-side">
        ${this.detailsCard(po)}
        ${this.approvalCard(po)}
      </div>
    </div>`;
  },

  /** What the supplier asked to change and what it says it has shipped; its mail follows for a buyer. */
  supplierTab(po) {
    return `<div class="doc-main"><div id="poAnswerBox"></div><div id="supplierMessagesBox"></div></div>`;
  },

  /** Where delivery stands: the confirmation, what arrived, and the invoices the order trace already lists. */
  deliveryTab(po) {
    const ack = this.acknowledgeCard(po);
    if (!ack) return `<div class="doc-main">${this.monitoringCard(po)}</div>`;
    return `<div class="doc-layout">
      <div class="doc-main">${this.monitoringCard(po)}</div>
      <div class="doc-side">${ack}</div>
    </div>`;
  },

  /** Every version in one list, and the change, close and cancel forms that make one. */
  versionsTab(po, c) {
    return `<div id="poChangeForm" hidden></div>
      ${this.versionsCard(po)}
      <div class="card-grid" style="margin-top:var(--space-3);">
        ${this.finishedCard(po, c)}
        ${this.advanceCard(po)}
      </div>`;
  },

  /** A count beside a tab whose work waits (the supplier's change a person has to decide). */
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

  pageHeader(po) {
    const links = [];
    if (po.request_no) links.push(`for <a class="doc-no" href="#/requisitions/${encodeURIComponent(po.request_no)}">${this.esc(po.request_no)}</a>`);
    if (po.rfq_no) links.push(`<a class="doc-no" href="#/rfqs/${encodeURIComponent(po.rfq_no)}">${this.esc(po.rfq_no)}</a>`);
    if (po.contract_code) links.push(`contract <span class="doc-no">${this.esc(po.contract_code)}</span>`);
    return `<div class="page-header page-header-row">
      <div style="min-width:0;">
        ${UI.backLink("#/purchase-orders", "Purchase orders")}
        <h1><span class="doc-no">${this.esc(po.id)}</span>
          <span class="cell-muted" style="font-weight:var(--weight-medium);">· ${this.esc(po.supplier)}</span></h1>
        <p style="display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;">
          ${statusBadge(po.status)}
          ${po.touchless ? UI.pill("Touchless", "done") : ""}
          <span>${formatCurrency(po.total)}</span>
          <span class="cell-muted">version ${this.esc(po.version)}</span>
          <span class="cell-muted">${links.join(" · ")}</span>
        </p>
      </div>
      <div class="page-actions">
        <button type="button" class="btn btn-sm" id="poPdf"><i class="ti ti-file-text" aria-hidden="true"></i>Order document</button>
      </div>
    </div>`;
  },

  /** One sentence: who acts next, or what happened last. Plain text; the flow strip escapes it. */
  nowNote(po) {
    const s = String(po.status || "").toLowerCase();
    // a stopped strip already says "Cancelled" or "Rejected"; it adds only what the person does not know yet
    if (s === "cancelled") return "";
    if (s === "rejected") return "no supplier was sent it.";
    if (po.hold_reason) return po.hold_reason;
    if (s === "pending" || s === "submitted") {
      return po.waiting_for ? `Waiting for ${po.waiting_for} to approve version ${po.version}.` : `Waiting for an approver for version ${po.version}.`;
    }
    if (s === "approved") return "Approved: a buyer sends it to the supplier.";
    if (s === "sent") {
      const due = po.ack_due_on ? ` The confirmation was due on ${formatDate(po.ack_due_on)}.` : "";
      if (po.ack_overdue) return `The supplier has not confirmed this order yet.${due}`;
      return `Sent to the supplier on ${formatDate(po.sent_at)}; waiting for it to confirm the delivery dates.${due}`;
    }
    if (s === "acknowledged") return `The supplier confirmed version ${po.acknowledged_version} on ${formatDate(po.acknowledged_at)}; waiting for the goods.`;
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
      needsCode: !!a.needs_code,
      send: !!po.can_send,
      acknowledge: !!po.can_acknowledge,
      resend: !!po.can_resend_link,
      revise: !!c.can_revise,
      cancel: !!c.can_cancel,
      close: !!c.can_close_balance,
    };
  },

  decisionBar(po, c) {
    const may = this.actions(po, c);
    const any = may.approve || may.send || may.resend || may.revise || may.cancel || may.close || may.acknowledge;
    if (!any) {
      // what a person may not do is said in words, from the server's own flags and the person it waits for
      return UI.decisionBar({ note: this.noActionNote(po), label: "What you can do with this order" });
    }
    const btn = (id, label, cls, icon) => `<button type="button" class="${cls}" id="${id}">${icon ? `<i class="ti ${icon}" aria-hidden="true"></i>` : ""}${label}</button>`;
    const buttons = [];
    if (may.approve) {
      buttons.push(btn("poReject", "Reject", "btn btn-danger", "ti-x"));
      buttons.push(btn("poApprove", "Approve", "btn btn-primary", "ti-check"));
    }
    if (may.send) buttons.push(btn("poSend", "Send to supplier", "btn btn-primary", "ti-send"));
    if (may.resend) buttons.push(btn("poResend", "Send it again", "btn", "ti-mail-forward"));
    if (may.revise) buttons.push(btn("poReviseOpen", "Change the order", "btn", "ti-edit"));
    if (may.cancel) buttons.push(btn("poCancelOpen", "Cancel the order", "btn btn-danger", "ti-x"));
    if (may.close) buttons.push(btn("poCloseOpen", "Close what is still to come", "btn", "ti-lock"));
    const fields = [];
    if (may.approve) {
      fields.push(`<label class="field">Reason (needed to reject)
        <textarea id="poReason" rows="2" placeholder="Why you reject it"></textarea></label>`);
      if (may.needsCode) {
        fields.push(`<div class="field"><span class="cell-muted">This order is above ${formatCurrency(po.approval.code_above)}: approving needs a one-time code.</span>
          <div class="btn-row" style="margin-top:4px;">
            <button type="button" class="btn btn-sm" id="poCodeAsk"><i class="ti ti-mail" aria-hidden="true"></i>Email me a code</button>
            <label class="sr-only" for="poCode">Six-digit code</label>
            <input id="poCode" inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="Six-digit code" style="width:130px;">
            <span id="poCodeSent" class="cell-muted" role="status"></span>
          </div></div>`);
      }
    }
    if (!fields.length && !buttons.length) return "";
    return UI.decisionBar({
      note: this.actionNote(po, may),
      fields: fields.join(""),
      actions: buttons.join(""),
      label: "What you can do with this order",
    });
  },

  actionNote(po, may) {
    if (may.approve) return `Version ${this.esc(po.version)} is on your desk. Approving it is recorded against this version; a revision since you opened it is refused.`;
    if (may.send) return "Approved. Sending it gives the supplier its own link to confirm the delivery dates.";
    if (may.acknowledge) return "The supplier has not confirmed this order yet. When it does, record the dates it gave for each line on the Delivery tab.";
    if (may.close && may.revise) return "The supplier still owes part of this order. Change a line, or close what will not come.";
    if (may.close) return "The supplier still owes part of this order; close what will not come.";
    if (may.revise) return "A change makes a new version; a higher price or quantity goes for approval again.";
    return "";
  },

  /** For a person the order has no action for: who it waits on, from the server, in words. */
  noActionNote(po) {
    const s = String(po.status || "").toLowerCase();
    if (s === "cancelled") return "This order was cancelled. Nothing more is done with it; you can read what happened on its tabs.";
    if (s === "rejected") return "This order was rejected; no supplier was sent it.";
    if (s === "pending" || s === "submitted") {
      return po.waiting_for
        ? `Waiting for ${this.esc(po.waiting_for)} to approve version ${this.esc(po.version)}. You can read the order, its supplier's answer and its delivery.`
        : `Waiting for an approver for version ${this.esc(po.version)}. You can read the order, its supplier's answer and its delivery.`;
    }
    return "Nothing on this order is yours to do. You can read it, its supplier's answer and its delivery.";
  },

  // ------------------------------------------------------------------ the panels

  linesCard(po) {
    const source = (l) => {
      const what = l.source === "contract"
        ? `Contract ${this.esc(l.source_ref)}${l.contract ? ` · version ${this.esc(l.contract.version)}` : ""}`
        : l.source === "direct"
          ? `Direct buy · ${this.esc(String(l.source_ref || "").replace(/_/g, " "))}`
          : `Quotation ${this.esc(l.source_ref)}`;
      return what;
    };
    const lineRows = (po.lines || []).map((l) => {
      const status = String(l.status || "open").toLowerCase();
      const received = status === "cancelled"
        ? "Line cancelled"
        : status === "part_received"
          ? `${this.esc(formatQty(l.received_qty))} of ${this.esc(formatQty(l.qty))} received`
          : `${this.esc(formatQty(l.received_qty))} received`;
      const origin = l.item_code ? `${this.esc(l.item_code)}${l.source ? " · " : ""}` : "";
      return `<tr>
        <td>${this.esc(l.name)}<div class="cell-muted">${origin}${l.source ? source(l) : ""}</div></td>
        <td>${this.esc(formatQty(l.qty))} <span class="cell-muted">${this.esc(l.uom)}</span>
          <div class="cell-muted">${received}</div>
          ${l.due ? `<div class="cell-muted">Due ${formatDate(l.due)} (${l.due_source === "promised" ? "promised" : "needed"})</div>` : ""}</td>
        <td>${formatCurrency(l.unit_price)}${l.est_price && l.est_price !== l.unit_price ? `<div class="cell-muted">Estimate ${formatCurrency(l.est_price)}</div>` : ""}</td>
        <td class="cell-muted">${this.esc(l.gst_rate)}%</td>
        <td>${formatCurrency(l.taxable)}</td>
      </tr>`;
    }).join("");
    const chargeRows = (po.charges || []).map((c) => `<tr>
      <td>${c.type === "freight" ? "Freight" : "Packing and forwarding"}</td>
      <td></td><td></td>
      <td class="cell-muted">${this.esc(c.gst_rate)}%</td>
      <td>${formatCurrency(c.amount)}</td>
    </tr>`).join("");
    return `<section class="card">
      <div class="card-head">
        <div><h2 class="card-title">Lines and tax</h2>
          <p class="card-sub">${plural((po.lines || []).length, "line")} for ${this.esc(po.ship_to_name || po.ship_to)}</p></div>
        <div class="card-actions"><span class="cell-muted">${this.esc(this.taxNote(po))}</span></div>
      </div>
      <table class="data-table">
        <thead><tr><th>Item</th><th>Quantity</th><th>Rate</th><th>GST</th><th>Amount</th></tr></thead>
        <tbody>${lineRows}${chargeRows}</tbody>
      </table>
      <div class="card-foot">
        <span>All amounts as charged on the order</span>
        ${UI.totals([["Taxable", po.taxable], ["IGST", po.igst], ["CGST", po.cgst], ["SGST", po.sgst], ["Total", po.total]])}
      </div>
    </section>`;
  },

  /** Which tax was charged, in the fewest words (an intra-state order has CGST and SGST, an inter-state one IGST). */
  taxNote(po) {
    if (Number(po.igst) > 0) return "Inter-state: IGST";
    if (Number(po.cgst) > 0 || Number(po.sgst) > 0) return "Within the state: CGST and SGST";
    return "No tax charged";
  },

  ACK_VIA: { link: "by its link", app: "in the app", email: "by email" },

  /** The supplier's confirmation as one sentence: how it came, who sent it (or who recorded it), and when. */
  acknowledgement(po) {
    if (!po.acknowledged_at) return "";
    const ack = po.ack || {};
    const who = ack.address || ack.by || "";
    const how = ack.via === "app"
      ? `recorded in the app${who ? ` by ${who}` : ""}`
      : ack.via === "email"
        ? `by email${who ? ` from ${who}` : ""}`
        : `${who ? `from ${who} ` : ""}through its own link`;
    return `Acknowledged version ${this.esc(po.acknowledged_version)} on ${formatDate(po.acknowledged_at)} (${this.esc(how)}${ack.with_code ? ", with a one-time code" : ""}).${po.ack_note ? ` “${this.esc(po.ack_note)}”` : ""}`;
  },

  INSPECTION_WORD: { not_required: "No inspection needed", pending: "Waiting for inspection", passed: "Inspection passed", failed: "Some rejected" },

  monitoringCard(po) {
    const esc = (v) => this.esc(v);
    const receipts = po.receipts || [];
    const prompts = [];
    if (po.ack_due_on && !po.acknowledged_at) prompts.push(["Confirmation due", formatDate(po.ack_due_on)]);
    if (po.promised_date) prompts.push(["Last line promised", formatDate(po.promised_date)]);
    const open = (po.lines || []).filter((l) => ["open", "part_received"].includes(String(l.status || "open")));
    if (open.length) {
      const due = open.map((l) => l.due).filter(Boolean).sort().slice(-1)[0];
      prompts.push(["Still to come", `${plural(open.length, "line")}${due ? `, due by ${formatDate(due)}` : ""}`]);
    }
    if (!prompts.length) prompts.push(["Goods", (po.receipts || []).length ? `${plural(po.receipts.length, "receipt")} recorded` : "Nothing received yet"]);
    const reminders = po.chasers || [];
    const reminderRows = reminders.map((c) => `<div class="cell-muted">Reminder ${this.esc(c.number)} for version ${this.esc(c.version)}, ${formatDate(c.at)}${c.how ? ` (${esc(c.how)})` : ""}</div>`).join("");
    const receiptRows = receipts.map((g) => `<tr>
      <td><a class="doc-no" href="#/receiving/${encodeURIComponent(g.id)}">${this.esc(g.id)}</a></td>
      <td>${esc(this.INSPECTION_WORD[g.inspection] || "Received")}</td>
      <td>${formatDate(g.at)}</td>
    </tr>`).join("");
    return `<section class="card">
      <div class="card-head">
        <div><h2 class="card-title">Monitoring</h2>
          <p class="card-sub">What the supplier has said, what has arrived, and what is still to come</p></div>
        <div class="card-actions">${open.length ? UI.pill(`${open.length} to come`, "waiting") : UI.pill("Nothing to come", "done")}</div>
      </div>
      <div class="card-body" style="padding-bottom:0;">
        ${this.dispatchSentence(po)}
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:var(--space-3) var(--space-5);">
          ${prompts.map(([label, value]) => `<div><div class="kpi-label">${esc(label)}</div><div>${value}</div></div>`).join("")}
        </div>
        ${reminderRows ? `<div style="margin-top:var(--space-3);"><div class="kpi-label">Acknowledgement reminders</div>${reminderRows}</div>` : ""}
      </div>
      <div class="card-body" style="padding-top:var(--space-3);">
        <div class="kpi-label" style="margin-bottom:4px;">Goods receipts</div>
        ${receipts.length ? `<table class="data-table">
          <thead><tr><th>Receipt</th><th>Inspection</th><th>Arrived</th></tr></thead>
          <tbody>${receiptRows}</tbody></table>`
        : `<p class="cell-muted" style="margin:0;">Nothing has arrived yet.</p>`}
        ${(po.excess || []).length ? `<p class="cell-muted" style="margin:var(--space-3) 0 0;">Above the order: ${po.excess.map((e) => `${this.esc(formatQty(e.qty))} ${this.esc(e.uom || "")} on ${this.esc(e.gr_no)} (${this.esc(e.status)})`).join(", ")}</p>` : ""}
        ${(po.returns || []).length ? `<p class="cell-muted" style="margin:var(--space-2) 0 0;">Returns: ${po.returns.map((r) => `<a href="#/returns/${encodeURIComponent(r.no)}">${this.esc(r.no)}</a> (${this.esc(r.status)})`).join(", ")}</p>` : ""}
        ${(po.claims || []).length ? `<p class="cell-muted" style="margin:var(--space-2) 0 0;">Recovery claims: ${po.claims.map((c) => `${this.esc(c.no)} ${formatCurrency(c.total)} (${this.esc(c.status)})`).join(", ")}</p>` : ""}
      </div>
      <div class="card-foot" id="poInvoicesBox">${UI.loadingState(1, "Reading the invoices against this order…")}</div>
    </section>`;
  },

  /**
   * The invoices against this order, from the same trace the Trace tab shows, so the two can never disagree.
   * An order with no invoice says so; an order whose trace could not be read says that instead.
   */
  fillInvoices(trace) {
    const box = document.getElementById("poInvoicesBox");
    if (!box || !box.isConnected) return;
    if (!trace) {
      box.innerHTML = "<span>The invoices against this order could not be read.</span>";
      return;
    }
    const stage = (trace.stages || []).find((s) => s.stage === "invoice");
    const items = (stage && stage.items) || [];
    if (!items.length) {
      box.innerHTML = "<span>No invoice has come against this order yet.</span>";
      return;
    }
    box.innerHTML = `<span>Invoices against this order:</span>
      <span>${items.map((i) => `<a class="doc-no" href="#/invoices/${encodeURIComponent(i.no)}">${this.esc(i.no)}</a> ${statusBadge(i.status)} ${formatCurrency(i.amount)}`).join(" · ")}</span>`;
  },

  /** What was sent, when, and what the supplier has said since — in words, the way a buyer would say it. */
  dispatchSentence(po) {
    if (!po.sent_at) {
      return po.status === "approved"
        ? `<p style="margin:0 0 var(--space-3);">Approved, not sent to the supplier yet.</p>`
        : "";
    }
    let text = `Sent to ${this.esc(po.sent_to)} on ${formatDate(po.sent_at)}.`;
    if (po.acknowledged_at) {
      text += ` ${this.acknowledgement(po)}`;
      if (po.promised_date) text += ` Last line promised ${formatDate(po.promised_date)}.`;
    } else {
      const chasers = (po.chasers || []).filter((c) => c.version === po.version).length;
      text += ` Waiting for the supplier to confirm version ${this.esc(po.version)}${po.ack_due_on ? `, due ${formatDate(po.ack_due_on)}` : ""}, ${plural(chasers, "reminder")} sent.`;
    }
    if (po.ack_overdue) text += ` <strong style="color:var(--color-danger-text);">The supplier is overdue.</strong>`;
    return `<p style="margin:0 0 var(--space-3);">${text}</p>`;
  },

  acknowledgeCard(po) {
    if (!po.can_acknowledge) return "";
    const open = (po.lines || []).filter((l) => ["open", "part_received"].includes(String(l.status || "open")));
    if (!open.length) return "";
    const dates = open.map((l) => `<label style="display:flex;flex-direction:column;gap:6px;font-size:var(--text-sm);font-weight:var(--weight-medium);">Line ${this.esc(l.line_no)}: ${this.esc(l.name)}
      <input class="po-ack-date" data-line="${this.esc(l.line_no)}" type="date" value="${this.esc(l.due || "")}"
        aria-label="Delivery date the supplier gave for line ${this.esc(l.line_no)}"></label>`).join("");
    return `<section class="card">
      <div class="card-head"><div>
        <h2 class="card-title">Record the supplier's confirmation</h2>
        <p class="card-sub">The date the supplier gave for each line, and how it confirmed. Its own link does this by itself; use this after a phone call or a letter.</p>
      </div></div>
      <div class="card-body">
        <div style="display:grid;grid-template-columns:repeat(auto-fill,230px);gap:var(--space-3) var(--space-4);">${dates}</div>
        <label class="field" style="margin-top:var(--space-3);">How the supplier confirmed (required)
          <input id="poAckNote" placeholder="For example: confirmed by phone with Mr Rao"></label>
        <div class="card-actions">
          <button type="button" class="btn" id="poAck">Record the confirmation</button>
          <span id="poDispatchNote" class="cell-muted" role="status"></span>
        </div>
      </div>
    </section>`;
  },

  detailsCard(po) {
    const terms = (this.poControls && this.poControls.options && this.poControls.options.payment_terms) || [];
    const term = terms.find((t) => t.code === po.payment_terms);
    return `<section class="card">
      <div class="card-head"><div><h2 class="card-title">Order details</h2>
        <p class="card-sub">The order as the supplier has it</p></div></div>
      <div class="card-body">${UI.facts([
        ["Supplier", `${this.esc(po.supplier)}<div class="cell-muted">GSTIN ${this.esc(po.supplier_gstin || "none")}</div>`],
        ["Deliver to", `${this.esc(po.ship_to_name || po.ship_to)} <span class="doc-no">(${this.esc(po.ship_to)})</span><div class="cell-muted">our GSTIN ${this.esc(po.buyer_gstin || "none")}</div>`],
        ["Payment terms", this.esc(term ? term.name : po.payment_terms || "none")],
        ["Delivery terms", this.esc(String(po.delivery_terms || "none").replace(/_/g, " "))],
        ["Order date", formatDate(po.created_at)],
      ])}</div>
    </section>`;
  },

  STEP_LABEL: { pending: "Waiting", waiting: "Later", approved: "Approved", rejected: "Rejected", cancelled: "Cancelled" },

  approvalCard(po) {
    const a = po.approval || {};
    const tier = po.tier ? this.tierLabel(po.tier) : "";
    return `<section class="card">
      <div class="card-head"><div><h2 class="card-title">Approval</h2>
        <p class="card-sub">${tier ? `${this.esc(tier)} tier${po.approver && !po.touchless ? ` · ${this.esc(po.approver)}` : ""}` : "Who signs this order"}</p></div>
        <div class="card-actions">${a.can_act ? UI.pill(`Version ${po.version}`, "waiting") : ""}</div></div>
      <div class="card-body">
        ${a.decision ? `<p style="margin:0 0 var(--space-3);">${this.esc(a.decision)}</p>` : ""}
        ${UI.approvalSteps(a.steps, this.STEP_LABEL)}
        ${a.rule_code ? `<div class="cell-muted" style="margin-top:var(--space-3);">Rule ${this.esc(a.rule_code)}, version ${this.esc(a.rule_version)}${po.hold_reason ? " · a price above the estimate waits for a person" : ""}</div>` : ""}
      </div>
    </section>`;
  },

  /**
   * Why the system issued this order without a buyer, or why it waited for one: the rule and its version, its note, and
   * every test it ran (a tick or a cross and what it found) behind one "Why?".
   */
  touchlessCard(po) {
    const checks = po.touchless_checks || [];
    if (!po.touchless && !checks.length && !po.touchless_note) return "";
    const title = po.touchless ? "Why the system issued this order without a buyer" : "Why this order went to a person";
    const rows = checks.map((chk) => [chk.detail, chk.passed ? "Passed" : "Not met"]);
    // the order's own sentence is in the card, so the panel carries only what the card does not say; a failed test is
    // named only when the order's own checks say one failed
    const failed = checks.filter((chk) => !chk.passed).length;
    const note = po.touchless_note || po.touchless || !failed
      ? ""
      : `${plural(failed, "test")} did not pass, so a person issues this order.`;
    return `<section class="card">
      <div class="card-head">
        <div><h2 class="card-title">The touchless order rule</h2>
          <p class="card-sub">Checked against this order when it was made, and kept with it.</p></div>
        <div class="card-actions">${UI.why({
          title,
          rule: po.touchless_rule ? ruleName(po.touchless_rule) : "",
          rows,
          note,
        })}</div>
      </div>
      <div class="card-body">
        ${po.touchless_note ? `<p style="margin:0;">${this.esc(po.touchless_note)}</p>` : ""}
        <p class="cell-muted" style="margin:${po.touchless_note ? "var(--space-2)" : "0"} 0 0;">${po.touchless_rule ? `${this.esc(ruleName(po.touchless_rule))}` : "No touchless rule was recorded on this order."}${checks.length ? ` · ${plural(checks.length, "test")} run` : ""}</p>
      </div>
    </section>`;
  },

  /** Advances are a payment concern: a role with no payment or advance right neither sees the panel nor calls its API. */
  advanceCard(po) {
    if (!Auth.can("advance.request", "payment.view", "payment.approve", "po.send")) return "";
    return `<section class="card" id="advancePanel">
      <div class="card-head"><div><h2 class="card-title">Advance</h2>
        <p class="card-sub">An advance against ${this.esc(po.id)} is proposed, approved and paid through the payment controls.</p></div></div>
      <div class="card-body" id="advanceBox"><p class="cell-muted" style="margin:0;">Loading…</p></div>
    </section>`;
  },

  advanceForm() {
    return `<div style="display:flex;gap:var(--space-2);align-items:center;flex-wrap:wrap;">
        <label>Percentage<input id="advancePct" type="number" min="1" max="100" value="30" style="width:90px;"></label>
        <label style="flex:1;min-width:180px;">Why it is needed<input id="advanceReason" placeholder="Reason for the advance"></label>
        <button type="button" class="btn btn-primary btn-sm" id="requestAdvance">Request the advance</button>
      </div>
      <p class="cell-muted" style="margin:var(--space-2) 0 0;">Only up to the percentage the payment terms carry; the purchase manager approves it, then a run pays it.</p>
      <div id="advanceNote" class="cell-muted" role="status" style="color:var(--color-warning-text);margin-top:var(--space-2);"></div>`;
  },

  async mountAdvance(po) {
    const box = document.getElementById("advanceBox");
    if (!box) return;
    const canRead = Auth.can("payment.view", "payment.approve");
    const canRequest = Auth.can("advance.request");
    let live = null;
    if (canRead) {
      try {
        live = (await API.getJSON("/api/advances")).find((r) => r.po_no === po.id);
      } catch {
        box.innerHTML = `<p class="cell-muted" style="margin:0;">The advance could not be read.</p>`;
        return;
      }
    }
    if (!box.isConnected) return;
    if (live) {
      box.innerHTML = `<p style="margin:0;">An advance of ${formatCurrency(live.gross)} (${this.esc(live.pct)}%) is
        <strong>${this.esc(live.status)}</strong>${live.approver ? `; approved by ${this.esc(live.approver)}` : ""}.</p>`;
      return;
    }
    if (!canRequest) {
      box.innerHTML = `<p class="cell-muted" style="margin:0;">No advance has been requested. Advance details are managed in Payments.</p>`;
      return;
    }
    box.innerHTML = this.advanceForm();
    document.getElementById("requestAdvance").addEventListener("click", async () => {
      const res = await API.postJSON(`/api/purchase-orders/${encodeURIComponent(po.id)}/advance`, {
        pct: document.getElementById("advancePct").value,
        reason: document.getElementById("advanceReason").value,
      });
      if (!res.ok) {
        document.getElementById("advanceNote").textContent = res.data.detail || "The advance was not requested.";
      } else if (canRead) {
        this.mountAdvance(po);
      } else {
        box.innerHTML = `<p style="margin:0;">The advance was requested and is waiting for approval.</p>`;
      }
    });
  },

  /** Is this order finished: what is still to come, whether the money is settled, and a short-close that waits. */
  finishedCard(po, c) {
    const version = c.version || po.version;
    const closure = po.closure || { supply_done: false, blockers: [], short_closes: [] };
    const blocked = (closure.blockers || []).map((b) => this.esc(b.words)).join("; ");
    const waiting = (closure.short_closes || []).find((s) => s.status === "waiting");
    const shortCloses = (closure.short_closes || []).map((s) => `<div class="cell-muted">
      Short-close ${this.esc(s.id)}: ${this.esc(s.risk)} risk, ${formatCurrency(s.value)} — ${this.esc(s.status)}${s.approver ? ` (${this.esc(s.approver)})` : ""}</div>`).join("");
    return `<section class="card">
      <div class="card-head"><div><h2 class="card-title">Is this order finished?</h2>
        <p class="card-sub">Version ${this.esc(version)} · the document the supplier has is the PDF at the top of this page</p></div></div>
      <div class="card-body">
        ${UI.facts([
          ["Supply", closure.supply_done ? `complete${closure.supply_done_on ? ` (${formatDate(closure.supply_done_on)})` : ""}` : "not complete"],
          ["Money", blocked || (closure.supply_done ? "settled" : "not settled")],
        ])}
        ${shortCloses ? `<div style="margin-top:var(--space-3);">${shortCloses}</div>` : ""}
        ${waiting ? `<button type="button" class="btn btn-sm" id="poShortWithdraw" style="margin-top:var(--space-2);">Withdraw the short-close</button>` : ""}
      </div>
    </section>`;
  },

  /** The one list of every version: what it says, who made it, its approval, and what the supplier has of it. */
  versionsCard(po) {
    return `<div id="poVersionsBox">
      <section class="card" id="poChangesBox">
        <div class="card-head"><div><h2 class="card-title panel-title">Versions</h2>
          <p class="card-sub">Order document and changes: a change makes a new version, which the supplier confirms again. Any two sit side by side below.</p></div></div>
        <div class="card-body">
          <div id="poVersionsList">${UI.loadingState(3, "Loading the versions…")}</div>
          <div class="filter-bar" style="margin-top:var(--space-3);margin-bottom:0;">
            <label for="poCmpFrom">Compare</label><select id="poCmpFrom"></select>
            <label for="poCmpTo">with</label><select id="poCmpTo"></select>
            <button type="button" class="btn btn-sm" id="poCmpGo">Compare</button>
          </div>
          <div id="poCmpOut" style="margin-top:var(--space-3);"></div>
        </div>
      </section>
    </div>`;
  },

  // ------------------------------------------------------------------ what a person does

  flash: null,

  say(text, kind = "success") {
    this.flash = { text, kind };
  },

  takeFlash() {
    const flash = this.flash;
    this.flash = null;
    return flash;
  },

  note(text) {
    const box = document.getElementById("poChangeNote");
    if (!box) return;
    box.textContent = text || "";
    box.style.display = text ? "block" : "none";
  },

  /** A refusal is written above the tabs; bring it into view when the action was taken in a form further down. */
  scrollToNote() {
    const box = document.getElementById("poChangeNote");
    if (box) box.scrollIntoView({ block: "center" });
  },

  reload(po) {
    return this.renderDetail(document.getElementById("appContent"), po.id);
  },

  /** Opens a tab and remembers it for the next redraw of this same order (the RFQ page's own pattern). */
  openTab(po, key) {
    this.tabOf = { id: po.id, key };
    UI.showTab("poTabs", key);
  },

  wire(po, controls) {
    const id = encodeURIComponent(po.id);
    const url = (verb) => `/api/purchase-orders/${id}/${verb}`;
    const act = async (verb, body) => {
      const res = await API.postJSON(url(verb), body);
      if (res.ok) return this.reload(po);
      this.note(res.data.detail || "That did not work.");
    };
    const on = (elementId, fn) => {
      const el = document.getElementById(elementId);
      if (el) el.addEventListener("click", fn);
    };
    const tabs = document.getElementById("poTabs");
    if (tabs) tabs.addEventListener("click", (e) => {
      const button = e.target.closest("button[data-tab]");
      if (button) this.tabOf = { id: po.id, key: button.dataset.tab };
    });

    on("poPdf", async () => {
      const res = await Auth.fetch(`${API.base}${url("pdf")}`);
      if (res.ok) window.open(URL.createObjectURL(await res.blob()), "_blank");
      else this.note("The order document could not be opened.");
    });

    // the approver says which version they saw: a revision since then is refused, never approved unseen
    on("poApprove", () => {
      const code = document.getElementById("poCode");
      const reason = document.getElementById("poReason");
      const body = { version: po.version };
      if (code && code.value.trim()) body.code = code.value.trim();
      if (reason && reason.value.trim()) body.comment = reason.value.trim();
      act("approve", body);
    });
    on("poReject", () => {
      const reason = document.getElementById("poReason");
      act("reject", { version: po.version, reason: reason ? reason.value : "" });
    });
    on("poCodeAsk", async () => {
      const res = await API.postJSON(url("approval-code"), {});
      const sent = document.getElementById("poCodeSent");
      if (res.ok && sent) sent.textContent = `Sent to ${res.data.sent_to}. It works once and expires in ${res.data.expires_minutes} minutes.`;
      else this.note(res.data.detail || "The code could not be sent.");
    });

    on("poSend", () => act("send", {}));
    on("poResend", async () => {
      const res = await API.postJSON(url("resend-link"), {});
      const box = document.getElementById("poDispatchNote");
      const text = res.ok
        ? `Version ${res.data.version} sent again to ${res.data.sent_to}.`
        : res.data.detail || "That did not work.";
      if (box) {
        this.openTab(po, "delivery"); // where the confirmation is recorded, so the person sees the answer
        box.textContent = text;
        box.scrollIntoView({ block: "nearest" });
      } else if (res.ok) UI.toast(text, "success");
      else this.note(text);
    });

    // a confirmation typed in after a phone call: the version on screen goes with it, so a later one is never acknowledged unseen
    on("poAck", async () => {
      const lines = {};
      document.querySelectorAll(".po-ack-date").forEach((el) => { if (el.value) lines[el.dataset.line] = el.value; });
      const note = document.getElementById("poAckNote");
      const res = await API.postJSON(url("acknowledge"), { version: po.version, lines, note: note ? note.value : "" });
      if (!res.ok) {
        const box = document.getElementById("poDispatchNote");
        if (box) box.textContent = res.data.detail || "That did not work.";
        else this.note(res.data.detail || "That did not work.");
        return;
      }
      const warnings = res.data.warnings || [];
      this.say(
        warnings.length ? `Recorded version ${res.data.version}. Later than ordered: ${warnings.join("; ")}` : `Recorded the supplier's confirmation of version ${res.data.version}.`,
        warnings.length ? "error" : "success",
      );
      this.reload(po);
    });

    on("poReviseOpen", () => this.reviseForm(po, controls));
    on("poCancelOpen", () => this.cancelForm(po));
    on("poCloseOpen", () => this.closeForm(po));
    on("poShortWithdraw", async () => {
      const waiting = ((po.closure || {}).short_closes || []).find((s) => s.status === "waiting");
      if (!waiting) return;
      const res = await API.postJSON(url(`short-closes/${encodeURIComponent(waiting.id)}/withdraw`), {});
      if (res.ok) this.say("The short-close was withdrawn.");
      else this.note(res.data.detail || "The short-close could not be withdrawn.");
      this.reload(po);
    });
  },

  /** A change form opens with the versions it makes: the tab is shown, and closed again without a change. */
  showForm(html) {
    const box = document.getElementById("poChangeForm");
    if (!box) return;
    box.innerHTML = html;
    box.hidden = false;
    if (this.po) this.openTab(this.po, "versions");
    this.note("");
    const discard = document.getElementById("poChangeDiscard");
    if (discard) discard.addEventListener("click", () => this.hideForm());
  },

  hideForm() {
    const box = document.getElementById("poChangeForm");
    if (!box) return;
    box.hidden = true;
    box.innerHTML = "";
    this.note("");
  },

  reasonField(placeholder) {
    return `<label class="field" style="grid-column:1/-1;">Reason (required)
      <textarea id="poChangeReason" rows="2" placeholder="${this.esc(placeholder)}"></textarea></label>`;
  },

  formFoot(primaryId, primaryLabel) {
    return `<div class="card-actions" style="margin-top:var(--space-3);">
      <button type="button" class="btn btn-primary" id="${primaryId}">${primaryLabel}</button>
      <button type="button" class="btn" id="poChangeDiscard">Discard</button>
      <span class="cell-muted">The change is recorded with your name and the reason.</span>
    </div>`;
  },

  /** A new version: quantity, needed date and price of each open line, and the delivery place, terms or payment terms. */
  reviseForm(po, controls) {
    const options = (controls && controls.options) || { locations: [], payment_terms: [] };
    const open = (po.lines || []).filter((l) => ["open", "part_received"].includes(String(l.status || "open")));
    const places = (options.locations || []).filter((l) => l.code !== po.ship_to).map((l) =>
      `<option value="${this.esc(l.code)}">${this.esc(l.name || l.code)} (${this.esc(l.code)}, state ${this.esc(l.state)})</option>`).join("");
    const terms = (options.payment_terms || []).filter((t) => t.code !== po.payment_terms).map((t) =>
      `<option value="${this.esc(t.code)}">${this.esc(t.name || t.code)}${t.advance_pct ? ` (${this.esc(t.advance_pct)}% advance)` : ""}</option>`).join("");
    const rows = open.map((l) => `<tr data-line="${this.esc(l.line_no)}">
      <td>${this.esc(l.line_no)}. ${this.esc(l.name)}
        <div class="cell-muted">${this.esc(formatQty(l.qty))} ${this.esc(l.uom || "")} ordered${l.need_by ? ` · needed by ${formatDate(l.need_by)}` : ""}</div></td>
      <td><label class="sr-only" for="rev-qty-${this.esc(l.line_no)}">New quantity for line ${this.esc(l.line_no)}</label>
        <input class="rev-qty" id="rev-qty-${this.esc(l.line_no)}" type="number" min="0" step="any" placeholder="New quantity" style="width:120px;"></td>
      <td><label class="sr-only" for="rev-date-${this.esc(l.line_no)}">New date needed for line ${this.esc(l.line_no)}</label>
        <input class="rev-date" id="rev-date-${this.esc(l.line_no)}" type="date"></td>
      <td>${l.source === "contract" ? `<label style="font-size:var(--text-sm);display:inline-flex;gap:6px;align-items:center;"><input type="checkbox" class="rev-reprice"> Use the contract price in force</label>` : ""}</td>
    </tr>`).join("");
    this.showForm(`<section class="card">
      <div class="card-head"><div><h2 class="card-title">Change the order</h2>
        <p class="card-sub">A change makes a new version, which the supplier confirms again.</p></div></div>
      <div class="card-body">
        <div class="form-grid">
          <label>Delivery place<select id="poHdrPlace"><option value="">Unchanged: ${this.esc(po.ship_to_name || po.ship_to)}</option>${places}</select></label>
          <label>Payment terms<select id="poHdrTerms"><option value="">Unchanged: ${this.esc(po.payment_terms || "none")}</option>${terms}</select></label>
          <label>Delivery terms<input id="poHdrDelivery" maxlength="200" placeholder="Unchanged: ${this.esc(String(po.delivery_terms || "none").replace(/_/g, " "))}"></label>
        </div>
        <div class="table-wrap" style="margin-top:var(--space-2);"><table class="data-table">
          <thead><tr><th>Line</th><th>New quantity</th><th>New date needed</th><th>Price</th></tr></thead>
          <tbody>${rows}</tbody>
        </table></div>
        <div class="form-grid" style="margin-top:var(--space-3);">${this.reasonField("Why the order changes")}</div>
        <p class="cell-muted" style="margin:var(--space-2) 0 0;">Delivery place, payment terms, a higher price or quantity, a date beyond the tolerance or a higher total go for approval again; delivery terms and other changes need only the supplier's new acknowledgement.</p>
        ${this.formFoot("poRevGo", "Make a new version")}
      </div>
    </section>`);
    const go = document.getElementById("poRevGo");
    if (go) go.addEventListener("click", () => {
      const box = document.getElementById("poChangeForm");
      const lines = [];
      box.querySelectorAll("tr[data-line]").forEach((tr) => {
        const line = { line_no: Number(tr.dataset.line) };
        const qty = tr.querySelector(".rev-qty").value;
        const date = tr.querySelector(".rev-date").value;
        const reprice = tr.querySelector(".rev-reprice");
        if (qty) line.qty = qty;
        if (date) line.need_by = date;
        if (reprice && reprice.checked) line.reprice = true;
        if (Object.keys(line).length > 1) lines.push(line);
      });
      const header = {};
      const place = document.getElementById("poHdrPlace").value;
      const pay = document.getElementById("poHdrTerms").value;
      const delivery = document.getElementById("poHdrDelivery").value.trim();
      if (place) header.ship_to_location = place;
      if (pay) header.payment_terms_code = pay;
      if (delivery) header.delivery_terms = delivery;
      this.change("revise", { version: po.version, lines, ...(Object.keys(header).length ? { header } : {}) });
    });
  },

  cancelForm(po) {
    this.showForm(`<section class="card">
      <div class="card-head"><div><h2 class="card-title">Cancel the order</h2>
        <p class="card-sub">${this.esc(po.id)} is ended; the supplier is told and nothing more is expected against it.</p></div></div>
      <div class="card-body">
        <div class="form-grid">${this.reasonField("Why the order is cancelled")}
          <label style="grid-column:1/-1;display:flex;flex-direction:row;gap:8px;align-items:center;">
            <input type="checkbox" id="poCancelAgain"> Order these lines again (a different supplier or price is wanted)</label>
        </div>
        ${this.formFoot("poCancelGo", "Cancel the order")}
      </div>
    </section>`);
    const go = document.getElementById("poCancelGo");
    if (go) go.addEventListener("click", () => this.change("cancel", { reorder: !!document.getElementById("poCancelAgain").checked }));
  },

  async closeForm(po) {
    this.showForm(`<section class="card"><div class="card-body">${UI.loadingState(2, "Reading the balance to close…")}</div></section>`);
    const res = await Auth.fetch(`${API.base}/api/purchase-orders/${encodeURIComponent(po.id)}/close-balance/preview`);
    const got = await res.json().catch(() => ({}));
    if (!res.ok) {
      this.hideForm();
      this.note(got.detail || "The balance to close could not be read.");
      return;
    }
    const rows = (got.lines || []).map((l) => `<tr>
      <td><input type="checkbox" class="close-line" value="${this.esc(l.line)}" checked aria-label="Close line ${this.esc(l.line)}"></td>
      <td>${this.esc(l.line)}. ${this.esc(l.item)}</td>
      <td>${this.esc(formatQty(l.balance))} ${this.esc(l.uom || "")}</td>
      <td>${formatCurrency(l.value)}</td>
    </tr>`).join("");
    const flags = (got.flags || []).map((f) => this.esc(f.words)).join("; ");
    const decision = got.risk === "low" ? "Closes now" : `Goes to ${this.esc(got.approver)}${flags ? ` because ${flags}` : ""}`;
    this.showForm(`<section class="card">
      <div class="card-head"><div><h2 class="card-title">Close what is still to come</h2>
        <p class="card-sub">The chosen balances stop counting as stock on the way, and the supplier is told.</p></div></div>
      <div class="card-body">
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>Close</th><th>Line</th><th>Balance</th><th>Value</th></tr></thead><tbody>${rows}</tbody>
        </table></div>
        <p style="margin:var(--space-3) 0 0;"><strong>${formatCurrency(got.value)}</strong> · ${decision}</p>
        <div class="form-grid" style="margin-top:var(--space-3);">${this.reasonField("Why the rest will not come")}</div>
        ${this.formFoot("poCloseGo", got.risk === "low" ? "Close the balance" : "Send for approval")}
      </div>
    </section>`);
    document.getElementById("poCloseGo").addEventListener("click", () => {
      const lines = [...document.querySelectorAll(".close-line:checked")].map((el) => Number(el.value));
      this.change("close-balance", { lines });
    });
  },

  /** A revise, cancel or close: the reason on the form goes with it; a refusal stays on the form so it can be fixed. */
  async change(verb, body) {
    const po = this.po;
    const reason = document.getElementById("poChangeReason");
    const res = await API.postJSON(`/api/purchase-orders/${encodeURIComponent(po.id)}/${verb}`, { ...body, reason: reason ? reason.value : "" });
    if (!res.ok) {
      this.note(res.data.detail || "That did not work.");
      this.scrollToNote();
      return;
    }
    if (verb === "cancel") this.say(`${po.id} is cancelled.`);
    else if (verb === "close-balance") this.say("What was still to come is closed.");
    else this.say(`Version ${res.data.version} made${res.data.after_total ? `, ${formatCurrency(res.data.after_total)}` : ""}.`);
    this.reload(po);
  },

  // ------------------------------------------------------------------ versions, and any two side by side

  APPROVAL_LABEL: { approved: "Approved", carried: "Approval carried", waiting: "Waiting for approval" },
  MONEY_FIELDS: ["taxable", "cgst", "sgst", "igst", "total", "unit_price", "amount"],

  /**
   * The one versions list: each version as the order said it, who made it and why, its approval, and what the supplier
   * has of it — with what changed, from the change record, beside the version it made. Any two versions side by side.
   */
  async mountVersions(po) {
    const box = document.getElementById("poVersionsBox");
    const list = document.getElementById("poVersionsList");
    if (!box || !list) return;
    const res = await Auth.fetch(`${API.base}/api/purchase-orders/${encodeURIComponent(po.id)}/versions`);
    if (!res.ok) {
      if (list.isConnected) list.innerHTML = `<p class="cell-muted" style="margin:0;">The versions of this order could not be read. Reload the page to try again.</p>`;
      return;
    }
    const rows = await res.json();
    if (!box.isConnected) return; // the page was drawn again meanwhile; its own call fills the new box
    if (!rows.length) {
      list.innerHTML = `<p class="cell-muted" style="margin:0;">No version of this order has been kept yet.</p>`;
      const go = document.getElementById("poCmpGo");
      if (go) go.disabled = true;
      return;
    }
    const changes = new Map(((this.poControls || {}).history || []).map((h) => [String(h.version), h]));
    const options = (pick) => rows.map((v) => `<option value="${this.esc(v.version)}"${v.version === pick ? " selected" : ""}>Version ${this.esc(v.version)}</option>`).join("");
    // the current version against the one last approved (what an approver needs), else the one before it
    const current = rows[0].version;
    const approved = po.approved_version && po.approved_version !== current ? po.approved_version : null;
    const from = approved || (rows[1] ? rows[1].version : current);
    list.innerHTML = `<div class="table-wrap"><table class="data-table">
      <colgroup><col style="width:110px"><col><col style="width:170px"><col style="width:130px"><col style="width:26%"></colgroup>
      <thead><tr><th>Version</th><th>What changed</th><th>By</th><th>Approved</th><th>With the supplier</th></tr></thead>
      <tbody>${rows.map((v, i) => this.versionRow(v, changes.get(String(v.version)), i === rows.length - 1)).join("")}</tbody>
    </table></div>`;
    box.querySelectorAll(".po-ver-pdf").forEach((a) => a.addEventListener("click", async (e) => {
      e.preventDefault();
      const r = await Auth.fetch(`${API.base}/api/purchase-orders/${encodeURIComponent(po.id)}/versions/${a.dataset.version}/pdf`);
      if (r.ok) window.open(URL.createObjectURL(await r.blob()), "_blank");
    }));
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
  versionRow(v, change, first = false) {
    const h = change || {};
    const said = (h.said || []).length ? `<div>${this.esc(h.said.join("; "))}</div>` : "";
    const reason = h.reason || v.reason;
    const reasonLine = reason ? `<div class="cell-muted">${this.esc(reason)}</div>` : "";
    const totals = h.total_before && h.total_after
      ? `<div class="cell-muted">Total ${formatCurrency(h.total_before)} → ${formatCurrency(h.total_after)}</div>`
      : "";
    const outcome = h.outcome ? `<div class="cell-muted">${this.esc(h.outcome)}</div>` : "";
    const what = said || reasonLine || totals || outcome
      ? `${said}${reasonLine}${totals}${outcome}${(v.material || []).length ? `<div class="cell-muted">Material: ${this.esc(v.material.join("; "))}</div>` : ""}`
      : `<span class="cell-muted">${first ? "First issue" : "No change recorded"}</span>`;
    const withSupplier = v.acknowledged_at
      ? `Acknowledged ${this.esc(this.ACK_VIA[v.ack_via] || "")}${v.ack_with_code ? " with a code" : ""}${v.ack_address ? ` by ${this.esc(v.ack_address)}` : ""} on ${formatDate(v.acknowledged_at)}${Object.keys(v.ack_lines || {}).length ? ` (${Object.entries(v.ack_lines).map(([n, d]) => `line ${this.esc(n)} ${formatDate(d)}`).join(", ")})` : ""}${v.ack_note ? ` “${this.esc(v.ack_note)}”` : ""}`
      : v.sent_at ? `Sent ${formatDate(v.sent_at)} to ${this.esc(v.sent_to)} · not acknowledged` : "Not sent";
    return `<tr>
      <td><strong>Version ${this.esc(v.version)}</strong>${v.current ? ` ${UI.pill("Current", "done")}` : ""}
        ${v.document ? `<div><a href="#" class="po-ver-pdf doc-no" data-version="${this.esc(v.version)}">PDF</a></div>` : ""}</td>
      <td>${what}</td>
      <td>${this.esc(v.made_by_name)}<div class="cell-muted">${formatDate(v.made_at)}</div></td>
      <td>${v.approval ? this.esc(this.APPROVAL_LABEL[v.approval] || v.approval) : "—"}</td>
      <td class="cell-muted">${withSupplier}</td>
    </tr>`;
  },

  cmpValue(field, value) {
    if (value === null || value === undefined || value === "") return '<span class="cell-muted">none</span>';
    if (this.MONEY_FIELDS.includes(field)) return formatCurrency(value);
    if (field === "need_by") return formatDate(value);
    return this.esc(value);
  },

  async showComparison(po, a, b, out) {
    if (!out) return;
    const res = await Auth.fetch(`${API.base}/api/purchase-orders/${encodeURIComponent(po.id)}/versions/compare?from=${encodeURIComponent(a)}&to=${encodeURIComponent(b)}`);
    const data = await res.json();
    if (!out.isConnected) return;
    if (!res.ok) { out.innerHTML = `<div class="cell-muted">${this.esc(data.detail || "These versions cannot be compared.")}</div>`; return; }
    const changed = "background:var(--color-warning-soft);font-weight:var(--weight-semibold);";
    const row = (what, f) => `<tr><td>${what}</td><td>${this.cmpValue(f.field, f.before)}</td><td style="${changed}">${this.cmpValue(f.field, f.after)}</td></tr>`;
    const body = [
      ...data.header.map((f) => row(this.esc(f.label), f)),
      ...data.lines.flatMap((l) => l.fields.map((f) => row(`Line ${this.esc(l.line_no)}: ${this.esc(f.label)}`, f))),
      ...data.charges.flatMap((c) => c.fields.map((f) => row(`${c.type === "freight" ? "Freight" : "Packing and forwarding"}: ${this.esc(f.label)}`, f))),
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
    if (kind === "price") return formatCurrency(value);
    if (kind === "date") return formatDate(value);
    if (kind === "qty") return formatQty(value);
    return this.esc(value);
  },

  /** What the supplier asked for (old value beside new, which a person accepts or rejects) and what it says it has shipped. */
  async mountSupplierAnswer(po) {
    const box = document.getElementById("poAnswerBox");
    if (!box) return;
    const res = await Auth.fetch(`${API.base}/api/purchase-orders/${encodeURIComponent(po.id)}/supplier-answer`);
    if (!res.ok) {
      if (box.isConnected) box.innerHTML = UI.card({ title: "Supplier's answer", body: `<p class="cell-muted" style="margin:0;">The supplier's answer could not be read. Reload the page to try again.</p>` });
      return;
    }
    const answer = await res.json();
    if (!box.isConnected) return;
    const changes = answer.changes || [];
    const notes = answer.dispatch_notes || [];
    const waiting = changes.filter((c) => c.status === "proposed" || c.status === "waiting_approval");
    if (waiting.length) {
      this.setTabCount("supplier", waiting.length, waiting.some((c) => c.can_decide));
      this.setNow(this.changeNow(waiting[0]));
    }
    const emptyAnswer = po.sent_at
      ? UI.emptyState({ title: "Nothing from the supplier yet", text: "When it asks for a change or says what it has shipped, it appears here.", compact: true, icon: "ti-message" })
      : UI.emptyState({ title: "Nothing has been sent to the supplier yet", text: "The supplier is asked for an answer when the order goes out; nothing has gone out yet.", compact: true, icon: "ti-send" });
    const changeBlocks = changes.map((c) => this.changeBlock(c)).join("");
    const noteBlocks = notes.map((n) => `
      <div style="padding:var(--space-3) 0;border-top:1px solid var(--color-border);">
        Shipped ${formatDate(n.shipped_on)}: ${n.lines.map((l) => `${this.esc(formatQty(l.qty))} ${this.esc(l.uom || "")} ${this.esc(l.name)}`).join(", ")}
        <div class="cell-muted">${[n.vehicle && `vehicle ${this.esc(n.vehicle)}`, n.lr_no && `LR/AWB ${this.esc(n.lr_no)}`, n.invoice_no && `invoice ${this.esc(n.invoice_no)}`, n.expected_on && `expected ${formatDate(n.expected_on)}`].filter(Boolean).join(" · ")}</div>
      </div>`).join("");
    box.innerHTML = `<section class="card">
      <div class="card-head"><div><h2 class="card-title">Supplier's answer</h2>
        <p class="card-sub">What the supplier asked to change, old value beside new, and what it says it has shipped</p></div>
        ${waiting.length ? `<div class="card-actions">${UI.pill(plural(waiting.length, "change") + " waiting", "waiting")}</div>` : ""}</div>
      <div class="card-body">
        ${changes.length ? `<div class="kpi-label">Changes asked for</div>${changeBlocks}` : ""}
        ${notes.length ? `<div class="kpi-label" style="margin-top:var(--space-3);">Dispatched</div>${noteBlocks}` : ""}
        ${!changes.length && !notes.length ? emptyAnswer : ""}
        ${changes.length && !notes.length ? `<div class="cell-muted" style="padding-top:var(--space-2);">Nothing shipped yet: the supplier records what it ships through its own link.</div>` : ""}
        <div id="poAnswerNote" class="cell-muted" role="status" style="color:var(--color-warning-text);"></div>
      </div>
    </section>`;
    const decide = async (row, accept) => {
      const note = row.querySelector(".chg-note");
      const r = await API.postJSON(`/api/supplier-changes/${row.dataset.change}/decide`, { accept, note: note ? note.value : "" });
      if (r.ok) return this.reload(po);
      const target = document.getElementById("poAnswerNote");
      if (target) target.textContent = r.data.detail || "That did not work.";
    };
    box.querySelectorAll("[data-change]").forEach((row) => {
      const yes = row.querySelector(".chg-yes");
      const no = row.querySelector(".chg-no");
      if (yes) yes.addEventListener("click", () => decide(row, true));
      if (no) no.addEventListener("click", () => decide(row, false));
    });
  },

  /** One change: the line, the old value beside the asked one, the tolerance, the supplier's reason and one decision bar. */
  changeBlock(c) {
    const id = this.esc(c.id);
    const priceNote = c.kind === "price" && c.rise_pct !== null && c.rise_pct !== undefined
      ? `<div class="cell-muted">${this.esc(c.rise_pct)}% above the first approved price ${formatCurrency(c.base_value)}</div>`
      : "";
    const tolerance = c.kind === "price" && c.status === "proposed"
      ? `<div class="cell-muted">${c.within_tolerance
        ? (c.can_decide ? "Within the price tolerance: yours to accept" : "Within the price tolerance")
        : "Above the price tolerance: accepting sends it to the purchase manager"}</div>`
      : "";
    const decision = c.can_decide
      ? UI.decisionBar({
        label: "Decide this change",
        note: c.kind === "price" && !c.within_tolerance
          ? "Accepting this price makes a new version and sends it to the purchase manager."
          : "Accepting makes a new version, which the supplier confirms again. Rejecting tells the supplier and the order stands.",
        fields: `<label class="field">Reason (needed to reject)
          <input class="chg-note" id="chg-note-${id}" placeholder="Why you reject it"></label>`,
        actions: `<button type="button" class="btn btn-primary chg-yes">Accept</button>
          <button type="button" class="btn chg-no">Reject</button>`,
      })
      : "";
    return `<div style="padding:var(--space-3) 0;border-top:1px solid var(--color-border);" data-change="${id}">
      <div style="display:flex;justify-content:space-between;gap:var(--space-3);flex-wrap:wrap;">
        <div style="min-width:0;">
          <div style="font-weight:var(--weight-semibold);">${this.esc(c.what)}</div>
          <div class="cell-muted">${c.source === "email" ? "By email" : "Through its link"} · ${formatDate(c.at)}</div>
        </div>
        ${UI.pill(this.CHANGE_STATUS[c.status] || c.status, this.CHANGE_TONE[c.status] || "draft")}
      </div>
      <div class="table-wrap" style="margin-top:var(--space-2);">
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
      ${c.reason ? `<div class="cell-muted" style="margin-top:var(--space-2);">“${this.esc(c.reason)}”</div>` : ""}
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
    const note = document.querySelector("#poFlow .fs-note");
    if (!note || !text) return;
    note.innerHTML = `<strong>Now:</strong> ${this.esc(text)}`;
  },
};
