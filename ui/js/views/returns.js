/**
 * Quality holds and supplier returns: one tab per job (hold, above-order excess, returns, claims) and one decision bar
 * for the row selected in that tab. The store dispatches a draft return only after checking what it sends. Holds, lines,
 * excess, claims and batch details all come from the API; the screen never works out a quantity or amount.
 */
const ReturnsView = {
  esc(value) {
    return escapeHtml(value);
  },

  TABS: [
    ["holds", "Held stock"],
    ["excess", "Above the order"],
    ["returns", "Returns"],
    ["claims", "Recovery claims"],
  ],

  async render(container, params) {
    if (params && params.id) return this.renderDetail(container, params.id);
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div><h1>Quality hold and returns</h1>
          <p>Four jobs: what is held from use, what came above an order, what went back, and what was claimed back</p></div>
      </div>
      <div id="returnBody">${UI.loadingState(4, "Loading quality holds and returns…")}</div>`;
    const [holds, excess, returns, claims] = await Promise.all([
      this.load("/api/inventory/holds", "Held stock"),
      this.load("/api/receipt-excess?open=true", "Goods above the order"),
      this.load("/api/returns", "Supplier returns"),
      this.load("/api/recovery-claims", "Recovery claims"),
    ]);
    const body = document.getElementById("returnBody");
    if (!body || !document.body.contains(body)) return;
    this.holdsRows = (holds.rows && holds.rows.holds) || []; // /api/inventory/holds wraps the rows in { holds }
    this.excessRows = (excess.rows || []).filter((row) => row.status === "waiting");
    body.innerHTML = UI.tabs("returnTabs", [
      { key: "holds", label: "Held stock", count: holds.rows ? holds.rows.length : 0, html: this.holdsPanel(holds) },
      { key: "excess", label: "Above the order", count: this.excessRows.length, hot: !!this.excessRows.length, html: this.excessPanel(excess) },
      { key: "returns", label: "Returns", count: returns.rows ? returns.rows.length : 0, html: this.returnsPanel(returns) },
      { key: "claims", label: "Recovery claims", count: claims.rows ? claims.rows.length : 0, html: this.claimsPanel(claims) },
    ], "holds");
    this.activeTab = "holds";
    this.wireHolds(this.holdsRows);
    this.wireExcess(this.excessRows);
  },

  /** One tab failing must not hide the other three jobs. */
  async load(url, what) {
    try {
      return { rows: await API.getJSON(url) };
    } catch {
      return { error: UI.errorState({ title: `${what} could not load`, text: "Reload the page to try again." }) };
    }
  },

  show(tab) {
    UI.showTab("returnTabs", tab);
    this.activeTab = tab;
  },

  holdsPanel(result) {
    if (result.error) return result.error;
    const rows = result.rows.holds || [];
    if (!rows.length) {
      return UI.emptyState({ title: "No stock is held", text: "Quarantine and blocked stock appears here with its reason and the receipt it came from.", icon: "ti-package-off" });
    }
    return `<section class="card">
      <div class="card-head"><div><h2 class="card-title">Open quality holds</h2>
        <p class="card-sub">${plural(rows.length, "hold", "holds")} · select one, then choose the action the API permits</p></div></div>
      <div class="table-wrap"><table class="data-table">
        <thead><tr><th></th><th>Item</th><th>Location</th><th>Quality</th><th class="num">Held</th><th class="num">Left</th><th>Reason</th><th>From</th></tr></thead>
        <tbody>${rows.map((hold) => `<tr data-hold="${this.esc(hold.id)}">
          <td><input type="radio" name="holdChoice" value="${this.esc(hold.id)}" aria-label="Select hold ${this.esc(hold.id)}"></td>
          <td>${this.esc(hold.item_name)}<div class="cell-muted doc-no">${this.esc(hold.item_code)}</div></td>
          <td>${this.esc(hold.location_code)}</td>
          <td>${UI.pill(hold.quality, hold.quality === "blocked" ? "blocked" : "waiting", { dot: false })}</td>
          <td class="num">${this.esc(formatQty(hold.qty))}</td><td class="num">${this.esc(formatQty(hold.left_qty))}</td>
          <td>${this.esc(hold.reason)}</td>
          <td>${hold.gr_no ? `<a class="doc-no" href="#/receiving/${encodeURIComponent(hold.gr_no)}">${this.esc(hold.gr_no)}</a> line ${this.esc(hold.gr_line_no)}` : this.esc(hold.source)}<div class="cell-muted">${formatDate(hold.held_at)}</div></td>
        </tr>`).join("")}</tbody>
      </table></div>
    </section><div id="holdAction"></div>`;
  },

  wireHolds(rows) {
    document.querySelectorAll('input[name="holdChoice"]').forEach((input) => {
      input.addEventListener("change", () => {
        UI.showTabOf(input);
        this.holdAction(rows.find((hold) => String(hold.id) === input.value));
      });
    });
    this.holdAction(null);
  },

  holdAction(hold) {
    const box = document.getElementById("holdAction");
    if (!box) return;
    const mayReturn = Auth.can("grn.create");
    const mayQuality = Auth.can("stock.quality");
    if (!hold || (!mayReturn && !mayQuality)) {
      box.innerHTML = UI.decisionBar({
        note: hold ? `Now: a store person returns or scraps this hold, or a quality person decides it. Your role may read it but cannot change it.`
          : "Now: select a hold. The store returns it or scraps blocked stock; quality releases it or moves it to blocked.",
        actions: "", label: "Quality hold action",
      });
      return;
    }
    const actions = [`<option value="return">Return to supplier</option>`];
    if (hold.quality === "blocked") actions.push(`<option value="scrap">Scrap blocked stock</option>`);
    if (mayQuality) {
      actions.push(`<option value="usable">Release to usable stock</option>`);
      if (hold.quality !== "blocked") actions.push(`<option value="blocked">Move to blocked stock</option>`);
    }
    const manual = hold.source === "manual"
      ? `<label class="field">Receipt number<input id="holdGr" class="doc-no" autocomplete="off"></label><label class="field">Receipt line<input id="holdLine" type="number" min="1"></label>`
      : "";
    box.innerHTML = UI.decisionBar({
      note: `Now: you decide this hold. ${this.esc(hold.item_name)} · ${this.esc(formatQty(hold.left_qty))} left · ${this.esc(hold.quality)}`,
      fields: `<label class="field">Action<select id="holdActionKind">${actions.join("")}</select></label>
        <label class="field">Quantity<input id="holdQty" inputmode="decimal" value="${this.esc(hold.left_qty)}"></label>
        <label class="field">Reason<input id="holdReason" autocomplete="off"></label>${manual}`,
      actions: `<button type="button" class="btn btn-primary" id="holdGo">Apply quality action</button>`,
      label: `Action for hold ${hold.id}`,
    });
    document.getElementById("holdGo").addEventListener("click", async () => {
      const kind = document.getElementById("holdActionKind").value;
      const qty = document.getElementById("holdQty").value;
      const reason = document.getElementById("holdReason").value.trim();
      if (!document.getElementById("holdActionNote")) box.insertAdjacentHTML("beforeend", `<div id="holdActionNote" class="field-error" role="alert"></div>`);
      const message = document.getElementById("holdActionNote");
      if (!qty || Number(qty) <= 0 || !reason) {
        message.textContent = "Enter a quantity and a reason.";
        return;
      }
      const button = document.getElementById("holdGo");
      button.disabled = true;
      let result;
      if (kind === "return") {
        result = await API.postJSON("/api/returns", {
          reason,
          lines: [{
            hold_id: Number(hold.id), qty,
            gr_no: hold.source === "manual" ? document.getElementById("holdGr").value : undefined,
            po_line_no: hold.source === "manual" ? document.getElementById("holdLine").value : undefined,
          }],
        });
      } else if (kind === "scrap") {
        result = await API.postJSON(`/api/inventory/holds/${encodeURIComponent(hold.id)}/scrap`, { qty, reason });
      } else {
        result = await API.postJSON(`/api/inventory/holds/${encodeURIComponent(hold.id)}/decide`, {
          to_usable: kind === "usable" ? qty : "0",
          to_blocked: kind === "blocked" ? qty : "0",
          reason,
        });
      }
      button.disabled = false;
      if (!result.ok) {
        message.textContent = result.data.detail || "The quality action was not recorded.";
        return;
      }
      UI.toast(kind === "return" ? `Return ${result.data.return_no} drafted.` : "Quality action recorded.", "success");
      this.show("holds");
    });
  },

  excessPanel(result) {
    if (result.error) return result.error;
    const waiting = (result.rows || []).filter((row) => row.status === "waiting");
    if (!waiting.length) {
      return UI.emptyState({ title: "No goods above an order are waiting", text: "Excess goods stay in quarantine until a buyer accepts them by revision or returns them.", icon: "ti-alert-circle" });
    }
    return `<section class="card"><div class="card-head"><div><h2 class="card-title">Above the order</h2>
      <p class="card-sub">${plural(waiting.length, "lot", "lots")} waiting · select one to accept by revision or send back</p></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th></th><th>Item</th><th class="num">Quantity</th><th>Order</th><th>Receipt</th><th>Supplier</th><th>Status</th></tr></thead>
      <tbody>${waiting.map((row) => `<tr data-excess="${this.esc(row.id)}"><td><input type="radio" name="excessChoice" value="${this.esc(row.id)}" aria-label="Select excess ${this.esc(row.id)}"></td>
        <td>${this.esc(row.item)}<div class="cell-muted doc-no">${this.esc(row.item_code)}</div></td><td class="num">${this.esc(formatQty(row.qty))} ${this.esc(row.uom || "")}</td>
        <td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(row.po_no)}">${this.esc(row.po_no)}</a></td><td><a class="doc-no" href="#/receiving/${encodeURIComponent(row.gr_no)}">${this.esc(row.gr_no)}</a></td>
        <td>${this.esc(row.supplier)}</td><td>${statusBadge(row.status)}</td></tr>`).join("")}</tbody></table></div></section><div id="excessAction"></div>`;
  },

  wireExcess(rows) {
    document.querySelectorAll('input[name="excessChoice"]').forEach((input) => {
      input.addEventListener("change", () => {
        UI.showTabOf(input);
        this.excessAction(rows.find((row) => String(row.id) === input.value));
      });
    });
    this.excessAction(null);
  },

  excessAction(row) {
    const box = document.getElementById("excessAction");
    if (!box) return;
    if (!row || !Auth.can("po.create")) {
      box.innerHTML = UI.decisionBar({
        note: row ? "Now: a buyer decides this excess; your role may read it but cannot decide it."
          : "Now: select an excess. A buyer accepts it by revision (which goes for approval) or sends it back as a draft return.",
        label: "Excess decision",
      });
      return;
    }
    box.innerHTML = UI.decisionBar({
      note: `Now: you decide this excess. ${this.esc(row.qty)} ${this.esc(row.uom || "")} of ${this.esc(row.item)} above ${this.esc(row.po_no)}`,
      fields: `<label class="field">Reason<input id="excessReason" autocomplete="off"></label>`,
      actions: `<button type="button" class="btn btn-primary" data-excess-act="accept">Accept by revision</button><button type="button" class="btn" data-excess-act="return">Return to supplier</button>`,
      label: `Decision for excess ${row.id}`,
    });
    box.querySelectorAll("[data-excess-act]").forEach((button) => {
      button.addEventListener("click", async () => {
        const reason = document.getElementById("excessReason").value.trim();
        if (!reason) {
          box.insertAdjacentHTML("beforeend", `<div id="excessNote" class="field-error" role="alert">Say why the excess is accepted or returned.</div>`);
          return;
        }
        const body = { reason };
        if (button.dataset.excessAct === "accept") body.version = Number(row.version);
        const result = await API.postJSON(`/api/receipt-excess/${encodeURIComponent(row.id)}/${button.dataset.excessAct}`, body);
        if (!result.ok) {
          box.insertAdjacentHTML("beforeend", `<div id="excessNote" class="field-error" role="alert">${this.esc(result.data.detail || "That decision was refused.")}</div>`);
          return;
        }
        UI.toast(button.dataset.excessAct === "accept" ? `Revision proposed for ${this.esc(result.data.approver)}.` : `Return ${this.esc(result.data.return_no)} drafted.`, "success");
        this.show("excess");
      });
    });
  },

  returnsPanel(result) {
    if (result.error) return result.error;
    const rows = result.rows || [];
    if (!rows.length) {
      return UI.emptyState({ title: "No supplier returns yet", text: "Select blocked or excess stock on Held stock and create a draft return.", icon: "ti-arrow-back-up" });
    }
    return `<section class="card"><div class="card-head"><div><h2 class="card-title">Supplier returns</h2>
      <p class="card-sub">${plural(rows.length, "return", "returns")} · the store dispatches a draft, the buyer records replacements</p></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th>Return</th><th>Supplier</th><th>Location</th><th class="num">Quantity</th><th>Reason</th><th>Status</th><th>Dispatched</th></tr></thead>
      <tbody>${rows.map((row) => `<tr><td><a class="doc-no" href="#/returns/${encodeURIComponent(row.no)}">${this.esc(row.no)}</a><div class="cell-muted">${this.esc(row.source)}</div></td>
        <td>${this.esc(row.supplier)}<div class="cell-muted doc-no">${this.esc(row.supplier_code)}</div></td><td>${this.esc(row.location)}</td>
        <td class="num">${this.esc(formatQty(row.qty))}</td><td>${this.esc(row.reason)}</td><td>${statusBadge(row.status)}</td><td>${row.dispatched_on ? formatDate(row.dispatched_on) : "—"}</td></tr>`).join("")}</tbody></table></div></section>`;
  },

  claimsPanel(result) {
    if (!Auth.can("invoice.view", "po.create")) {
      return UI.emptyState({ title: "Recovery claims are not shown to your role", text: "AP and buying roles can read the claims raised by counted returns.", icon: "ti-lock" });
    }
    if (result.error) return result.error;
    const rows = result.rows || [];
    if (!rows.length) {
      return UI.emptyState({ title: "No recovery claims", text: "A claim appears when counted goods are returned without a replacement.", icon: "ti-file-invoice" });
    }
    return `<section class="card"><div class="card-head"><div><h2 class="card-title">Recovery claims</h2>
      <p class="card-sub">${plural(rows.length, "claim", "claims")} · what a counted return claims back from the supplier</p></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th>Claim</th><th>Supplier</th><th>Order</th><th class="num">Quantity</th><th class="num">Taxable</th><th class="num">IGST</th><th class="num">CGST</th><th class="num">SGST</th><th class="num">Total</th><th>Status</th></tr></thead>
      <tbody>${rows.map((row) => `<tr><td><span class="doc-no">${this.esc(row.no)}</span><div class="cell-muted">from <a class="doc-no" href="#/returns/${encodeURIComponent(row.return_no)}">${this.esc(row.return_no)}</a></div></td>
        <td>${this.esc(row.supplier)}</td><td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(row.po_no)}">${this.esc(row.po_no)}</a> line ${this.esc(row.line)}</td>
        <td class="num">${this.esc(formatQty(row.qty))}</td><td class="num">${formatCurrency(row.taxable)}</td><td class="num">${formatCurrency(row.igst)}</td><td class="num">${formatCurrency(row.cgst)}</td><td class="num">${formatCurrency(row.sgst)}</td>
        <td class="num">${formatCurrency(row.total)}</td><td>${statusBadge(row.status)}${row.debit_note_no ? `<div class="cell-muted doc-no">${this.esc(row.debit_note_no)}</div>` : ""}</td></tr>`).join("")}</tbody></table></div></section>`;
  },

  async renderDetail(container, id) {
    container.innerHTML = `<div class="page-header">${UI.backLink("#/returns", "Quality hold and returns")}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>
      <div class="card"><div class="card-body">${UI.loadingState(4, "Loading the supplier return…")}</div></div>`;
    let detail;
    try {
      detail = await API.getJSON(`/api/returns/${encodeURIComponent(id)}`);
    } catch {
      container.innerHTML = `<div class="page-header">${UI.backLink("#/returns", "Quality hold and returns")}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>${UI.errorState({ title: "This return could not load", text: "It may not exist, or you may not have access to it." })}`;
      return;
    }
    if (Auth.can("stock.view")) {
      try {
        const payload = await API.getJSON("/api/inventory/batches");
        detail.lines = detail.lines.map((line) => ({
          ...line,
          lot: (payload.batches || []).find((lot) => line.gr_no && lot.gr_no === line.gr_no && line.po_line_no != null && Number(lot.gr_line_no) === Number(line.po_line_no)),
        }));
      } catch {
        detail.lines = detail.lines.map((line) => ({ ...line, lot: null }));
      }
    }
    container.innerHTML = this.detailDocument(detail);
    this.wireDetail(detail);
  },

  detailDocument(detail) {
    const facts = [
      ["Supplier", `${this.esc(detail.supplier)} <span class="cell-muted doc-no">${this.esc(detail.supplier_code)}</span>`],
      [Labels.term("location"), `${this.esc(detail.location_name || detail.location)} <span class="cell-muted doc-no">${this.esc(detail.location)}</span>`],
      ["Reason", this.esc(detail.reason)],
      ["Created by", this.esc(detail.created_by)],
      ["Dispatched by", this.esc(detail.dispatched_by || "not dispatched")],
      ["Dispatched on", detail.dispatched_on ? formatDate(detail.dispatched_on) : "—"],
      ["Challan", this.esc(detail.challan || "none")],
      ["Vehicle", this.esc(detail.vehicle || "none")],
    ];
    return `<div class="page-header page-header-row"><div>${UI.backLink("#/returns", "Quality hold and returns")}
      <h1><span class="doc-no">${this.esc(detail.no)}</span> <span class="cell-muted">· ${this.esc(detail.supplier)}</span></h1>
      <p>${statusBadge(detail.status)} · ${this.esc(detail.reason)}</p></div></div>
      ${UI.stageStrip({ stages: [
        { name: "Draft return", meta: detail.created_by, state: "done" },
        { name: "Sent to supplier", meta: detail.dispatched_on ? formatDate(detail.dispatched_on) : "not dispatched", state: detail.status === "draft" ? "current" : detail.status === "cancelled" ? "blocked" : "done" },
        { name: "Replacement decision", meta: detail.lines.some((line) => line.outcome) ? "recorded" : detail.status === "dispatched" ? "waiting for buyer" : "not ready", state: detail.status === "dispatched" ? detail.lines.every((line) => line.outcome || !line.po_no) ? "done" : "waiting" : "todo" },
      ], note: detail.status === "draft" ? "The store dispatches the return with its challan and vehicle." : detail.status === "dispatched" ? "The buyer records whether each counted line is replaced." : "This return is closed.", label: `Where return ${detail.no} is` })}
      <div class="doc-layout"><div class="doc-main">
        ${this.detailDecisionBar(detail)}
        <div id="returnDispatchConfirm" hidden></div>
        <div id="returnNote" class="field-error" role="alert"></div>
        <section class="card"><div class="card-head"><div><h2 class="card-title">Return lines</h2><p class="card-sub">The lot, serials, counted quantity and replacement outcome recorded by the API</p></div></div>
          <div class="table-wrap"><table class="data-table"><thead><tr><th>Item</th><th class="num">Quantity</th><th>Quality</th><th>Receipt / order</th><th>Lot / serials</th><th>Outcome</th><th>Claim</th></tr></thead>
          <tbody>${detail.lines.map((line) => this.detailLine(detail, line)).join("")}</tbody></table></div></section>
      </div><div class="doc-side"><section class="card"><div class="card-head"><div><h2 class="card-title">Return facts</h2></div></div><div class="card-body">${UI.facts(facts)}</div></section></div></div>`;
  },

  detailLine(detail, line) {
    const outcome = detail.status === "dispatched" && line.po_no && !line.outcome && Auth.can("po.create")
      ? `<select class="return-outcome" data-line="${this.esc(line.line_no)}"><option value="">Choose</option><option value="replace">Replace</option><option value="no_replacement">No replacement</option></select>`
      : this.esc(line.outcome ? line.outcome.replace(/_/g, " ") : "not decided");
    const lot = line.lot ? `${this.esc(line.lot.batch_no)}${line.lot.expiry_date ? ` · expires ${formatDate(line.lot.expiry_date)}` : ""}<div class="cell-muted">${this.esc(line.lot.status)} · ${this.esc(formatQty(line.lot.on_hand))} ${this.esc(line.lot.uom || "")} usable</div>` : "No batch recorded";
    return `<tr><td>${this.esc(line.name)}<div class="cell-muted doc-no">${this.esc(line.item_code)}</div></td>
      <td>${this.esc(formatQty(line.qty))} ${this.esc(line.uom || "")}${line.counted ? `<div class="cell-muted">counted return</div>` : ""}</td><td>${this.esc(line.quality)}</td>
      <td>${line.gr_no ? `<a class="doc-no" href="#/receiving/${encodeURIComponent(line.gr_no)}">${this.esc(line.gr_no)}</a>` : this.esc(line.unordered_no || "manual hold")}${line.po_no ? `<div><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(line.po_no)}">${this.esc(line.po_no)}</a> line ${this.esc(line.po_line_no)}</div>` : ""}</td>
      <td>${lot}${line.serials.length ? `<div class="cell-muted">${line.serials.map(this.esc).join(", ")}</div>` : ""}</td><td>${outcome}</td><td>${line.claim_no ? `<span class="doc-no">${this.esc(line.claim_no)}</span>` : "—"}</td></tr>`;
  },

  detailDecisionBar(detail) {
    if (detail.status === "draft" && Auth.can("grn.create")) {
      return UI.decisionBar({
        note: `Now: the store dispatches this draft after checking what goes back. Dispatching removes the held quantity; a counted return may raise a recovery claim.`,
        fields: `<label class="field">Return challan number<input id="returnChallan" autocomplete="off"></label><label class="field">Vehicle number<input id="returnVehicle" autocomplete="off"></label><label class="field">Cancellation reason (needed only if you cancel)<input id="returnCancelReason" autocomplete="off"></label>`,
        actions: `<button type="button" class="btn btn-danger" id="returnCancel">Cancel draft</button><button type="button" class="btn btn-primary" id="returnDispatch"><i class="ti ti-send" aria-hidden="true"></i>Dispatch return</button>`,
        label: `Actions for return ${detail.no}`,
      });
    }
    if (detail.status === "dispatched" && detail.lines.some((line) => line.po_no && !line.outcome) && Auth.can("po.create")) {
      return UI.decisionBar({
        note: "Now: the buyer chooses replace or no replacement for each counted line. A no-replacement return can raise a recovery claim.",
        actions: `<button type="button" class="btn btn-primary" id="returnOutcome">Save replacement decision</button>`,
        label: `Replacement decision for return ${detail.no}`,
      });
    }
    return "";
  },

  wireDetail(detail) {
    const dispatch = document.getElementById("returnDispatch");
    if (dispatch) {
      dispatch.addEventListener("click", () => this.reviewDispatch(detail));
    }
    const cancel = document.getElementById("returnCancel");
    if (cancel) {
      cancel.addEventListener("click", async () => {
        const reason = document.getElementById("returnCancelReason").value.trim();
        if (!reason) {
          document.getElementById("returnNote").textContent = "Say why the draft return is cancelled.";
          return;
        }
        const result = await API.postJSON(`/api/returns/${encodeURIComponent(detail.no)}/cancel`, { reason });
        if (!result.ok) {
          document.getElementById("returnNote").textContent = result.data.detail || "The draft was not cancelled.";
          return;
        }
        this.renderDetail(document.getElementById("appContent"), detail.no);
      });
    }
    const outcome = document.getElementById("returnOutcome");
    if (outcome) {
      outcome.addEventListener("click", async () => {
        const lines = {};
        document.querySelectorAll(".return-outcome").forEach((select) => {
          if (select.value) lines[select.dataset.line] = select.value;
        });
        if (!Object.keys(lines).length) {
          document.getElementById("returnNote").textContent = "Choose replace or no replacement for at least one line.";
          return;
        }
        outcome.disabled = true;
        const result = await API.postJSON(`/api/returns/${encodeURIComponent(detail.no)}/outcome`, { lines });
        outcome.disabled = false;
        if (!result.ok) {
          document.getElementById("returnNote").textContent = result.data.detail || "The replacement decision was not saved.";
          return;
        }
        UI.toast(result.data.claims.length ? `Decision saved; claims raised: ${result.data.claims.join(", ")}.` : "Replacement decision saved.", "success");
        this.renderDetail(document.getElementById("appContent"), detail.no);
      });
    }
  },

  /** Dispatch is a one-way step: read back what goes out before the API moves the stock. */
  reviewDispatch(detail) {
    const challan = document.getElementById("returnChallan").value.trim();
    const vehicle = document.getElementById("returnVehicle").value.trim();
    const note = document.getElementById("returnNote");
    if (!challan || !vehicle) {
      note.textContent = "A return challan and vehicle are needed.";
      return;
    }
    note.textContent = "";
    const box = document.getElementById("returnDispatchConfirm");
    box.hidden = false;
    const lines = detail.lines.map((line) => `<div>${this.esc(line.name)}: <strong>${formatQty(line.qty)} ${this.esc(line.uom || "")}</strong>${line.counted ? " · counted return" : ""}</div>`).join("");
    box.innerHTML = UI.callout("warning", `Check dispatch of ${detail.no}`, `<p>${plural(detail.lines.length, "line", "lines")} go back to ${this.esc(detail.supplier)}. The held quantity is removed and a counted return may raise a claim.</p>${lines}`)
      + UI.decisionBar({
        note: `Challan ${this.esc(challan)} · vehicle ${this.esc(vehicle)}. Nothing is dispatched until you confirm.`,
        actions: `<button type="button" class="btn" id="returnDispatchBack">Back to the draft</button>
          <button type="button" class="btn btn-primary" id="returnDispatchGo"><i class="ti ti-send" aria-hidden="true"></i>Dispatch return</button>`,
        label: `Confirm dispatch of ${detail.no}`,
      });
    document.getElementById("returnDispatchBack").addEventListener("click", () => { box.hidden = true; box.innerHTML = ""; });
    document.getElementById("returnDispatchGo").addEventListener("click", () => this.dispatch(detail, challan, vehicle));
    box.scrollIntoView({ behavior: "smooth", block: "nearest" });
  },

  async dispatch(detail, challan, vehicle) {
    const button = document.getElementById("returnDispatchGo");
    if (!button) return;
    button.disabled = true;
    const opener = document.getElementById("returnDispatch");
    if (opener) opener.disabled = true;
    const result = await API.postJSON(`/api/returns/${encodeURIComponent(detail.no)}/dispatch`, { challan, vehicle });
    button.disabled = false;
    if (opener) opener.disabled = false;
    if (!result.ok) {
      document.getElementById("returnNote").textContent = result.data.detail || "The return was not dispatched.";
      return;
    }
    UI.toast(result.data.claims.length ? `Return dispatched; claims raised: ${result.data.claims.join(", ")}.` : "Return dispatched.", "success");
    this.renderDetail(document.getElementById("appContent"), detail.no);
  },
};
