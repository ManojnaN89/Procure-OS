/**
 * Quality holds and supplier returns.
 *
 * A13a kit: cards, pills, tables, document facts and one decision bar for the selected workflow. Holds, return lines,
 * excess, recovery claims and batch details are all read from the API; the screen never works out a quantity or amount.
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
        <div><h1>Quality hold and returns</h1><p>Stock held from use, goods above an order, supplier returns and the claims they create</p></div>
      </div>
      <div class="tabs" id="returnTabs">${this.TABS.map(([key, label], index) => `<button type="button" class="tab${index === 0 ? " active" : ""}" data-tab="${key}">${label}</button>`).join("")}</div>
      <div id="returnBody">${UI.loadingState(4, "Loading quality holds and returns…")}</div>`;
    document.querySelectorAll("#returnTabs .tab").forEach((button) => {
      button.addEventListener("click", () => {
        document.querySelectorAll("#returnTabs .tab").forEach((tab) => tab.classList.toggle("active", tab === button));
        this.show(button.dataset.tab);
      });
    });
    this.activeTab = "holds";
    this.show("holds");
  },

  show(tab) {
    const body = document.getElementById("returnBody");
    if (!body) return;
    this.activeTab = tab;
    ({ holds: () => this.holds(body), excess: () => this.excess(body), returns: () => this.returns(body), claims: () => this.claims(body) }[tab])();
  },

  async holds(body) {
    body.innerHTML = UI.loadingState(5, "Loading held stock…");
    let payload;
    try {
      payload = await API.getJSON("/api/inventory/holds");
    } catch {
      body.innerHTML = UI.errorState({ title: "Held stock could not load", text: "Reload the page to try again." });
      return;
    }
    const rows = payload.holds || [];
    if (!rows.length) {
      body.innerHTML = UI.emptyState({ title: "No stock is held", text: "Quarantine and blocked stock appears here with its reason and the receipt it came from.", icon: "ti-package-off" });
      return;
    }
    body.innerHTML = `<section class="card">
      <div class="card-head"><div><h2 class="card-title">Open quality holds</h2><p class="card-sub">Select one hold, then choose the action the API permits</p></div></div>
      <div class="table-wrap"><table class="data-table">
        <thead><tr><th></th><th>Item</th><th>Location</th><th>Quality</th><th>Held</th><th>Left</th><th>Reason</th><th>From</th></tr></thead>
        <tbody>${rows.map((hold) => `<tr data-hold="${this.esc(hold.id)}">
          <td><input type="radio" name="holdChoice" value="${this.esc(hold.id)}" aria-label="Select hold ${this.esc(hold.id)}"></td>
          <td>${this.esc(hold.item_name)}<div class="cell-muted doc-no">${this.esc(hold.item_code)}</div></td>
          <td>${this.esc(hold.location_code)}</td>
          <td>${UI.pill(hold.quality, hold.quality === "blocked" ? "blocked" : "waiting", { dot: false })}</td>
          <td>${this.esc(formatQty(hold.qty))}</td><td>${this.esc(formatQty(hold.left_qty))}</td>
          <td>${this.esc(hold.reason)}</td>
          <td>${hold.gr_no ? `<a class="doc-no" href="#/receiving/${encodeURIComponent(hold.gr_no)}">${this.esc(hold.gr_no)}</a> line ${this.esc(hold.gr_line_no)}` : this.esc(hold.source)}<div class="cell-muted">${formatDate(hold.held_at)}</div></td>
        </tr>`).join("")}</tbody>
      </table></div>
    </section><div id="holdAction"></div>`;
    body.querySelectorAll('input[name="holdChoice"]').forEach((input) => {
      input.addEventListener("change", () => this.holdAction(rows.find((hold) => String(hold.id) === input.value)));
    });
    this.holdAction(null);
  },

  holdAction(hold) {
    const box = document.getElementById("holdAction");
    if (!box) return;
    const mayReturn = Auth.can("grn.create");
    const mayQuality = Auth.can("stock.quality");
    if (!hold || (!mayReturn && !mayQuality)) {
      box.innerHTML = UI.decisionBar({ note: hold ? "Your role may read this hold but cannot change it." : "Select a hold to return it, scrap blocked stock, or record a quality decision.", actions: "", label: "Quality hold action" });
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
      note: `${this.esc(hold.item_name)} · ${this.esc(formatQty(hold.left_qty))} left · ${this.esc(hold.quality)}`,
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

  async excess(body) {
    body.innerHTML = UI.loadingState(4, "Loading goods above the order…");
    let rows;
    try {
      rows = await API.getJSON("/api/receipt-excess?open=true");
    } catch {
      body.innerHTML = UI.errorState({ title: "Goods above the order could not load", text: "Reload the page to try again." });
      return;
    }
    const waiting = rows.filter((row) => row.status === "waiting");
    if (!waiting.length) {
      body.innerHTML = UI.emptyState({ title: "No goods above an order are waiting", text: "Excess goods stay in quarantine until a buyer accepts them by revision or returns them.", icon: "ti-alert-circle" });
      return;
    }
    body.innerHTML = `<section class="card"><div class="card-head"><div><h2 class="card-title">Above the order</h2><p class="card-sub">Select one excess to accept by revision or send back</p></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th></th><th>Item</th><th>Quantity</th><th>Order</th><th>Receipt</th><th>Supplier</th><th>Status</th></tr></thead>
      <tbody>${waiting.map((row) => `<tr data-excess="${this.esc(row.id)}"><td><input type="radio" name="excessChoice" value="${this.esc(row.id)}" aria-label="Select excess ${this.esc(row.id)}"></td>
        <td>${this.esc(row.item)}<div class="cell-muted doc-no">${this.esc(row.item_code)}</div></td><td>${this.esc(formatQty(row.qty))} ${this.esc(row.uom || "")}</td>
        <td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(row.po_no)}">${this.esc(row.po_no)}</a></td><td><a class="doc-no" href="#/receiving/${encodeURIComponent(row.gr_no)}">${this.esc(row.gr_no)}</a></td>
        <td>${this.esc(row.supplier)}</td><td>${statusBadge(row.status)}</td></tr>`).join("")}</tbody></table></div></section><div id="excessAction"></div>`;
    body.querySelectorAll('input[name="excessChoice"]').forEach((input) => {
      input.addEventListener("change", () => this.excessAction(waiting.find((row) => String(row.id) === input.value)));
    });
    this.excessAction(null);
  },

  excessAction(row) {
    const box = document.getElementById("excessAction");
    if (!box) return;
    if (!row || !Auth.can("po.create")) {
      box.innerHTML = UI.decisionBar({ note: row ? "Your role may read this excess but cannot decide it." : "Select an excess to decide. Accepting it creates a revision for approval; returning it creates a draft supplier return.", label: "Excess decision" });
      return;
    }
    box.innerHTML = UI.decisionBar({
      note: `${this.esc(row.qty)} ${this.esc(row.uom || "")} of ${this.esc(row.item)} above ${this.esc(row.po_no)}`,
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

  async returns(body) {
    body.innerHTML = UI.loadingState(4, "Loading supplier returns…");
    let rows;
    try {
      rows = await API.getJSON("/api/returns");
    } catch {
      body.innerHTML = UI.errorState({ title: "Supplier returns could not load", text: "Reload the page to try again." });
      return;
    }
    body.innerHTML = rows.length ? `<section class="card"><div class="card-head"><div><h2 class="card-title">Supplier returns</h2><p class="card-sub">Drafts, dispatched returns and their replacement decision</p></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th>Return</th><th>Supplier</th><th>Location</th><th>Quantity</th><th>Reason</th><th>Status</th><th>Dispatched</th></tr></thead>
      <tbody>${rows.map((row) => `<tr><td><a class="doc-no" href="#/returns/${encodeURIComponent(row.no)}">${this.esc(row.no)}</a><div class="cell-muted">${this.esc(row.source)}</div></td>
        <td>${this.esc(row.supplier)}<div class="cell-muted doc-no">${this.esc(row.supplier_code)}</div></td><td>${this.esc(row.location)}</td>
        <td>${this.esc(formatQty(row.qty))}</td><td>${this.esc(row.reason)}</td><td>${statusBadge(row.status)}</td><td>${row.dispatched_on ? formatDate(row.dispatched_on) : "—"}</td></tr>`).join("")}</tbody></table></div></section>`
      : UI.emptyState({ title: "No supplier returns yet", text: "Select blocked or excess stock on Held stock and create a draft return.", icon: "ti-arrow-back-up" });
  },

  async claims(body) {
    body.innerHTML = UI.loadingState(4, "Loading recovery claims…");
    if (!Auth.can("invoice.view", "po.create")) {
      body.innerHTML = UI.emptyState({ title: "Recovery claims are not shown to your role", text: "AP and buying roles can read the claims raised by counted returns.", icon: "ti-lock" });
      return;
    }
    let rows;
    try {
      rows = await API.getJSON("/api/recovery-claims");
    } catch {
      body.innerHTML = UI.errorState({ title: "Recovery claims could not load", text: "Reload the page to try again." });
      return;
    }
    body.innerHTML = rows.length ? `<section class="card"><div class="card-head"><div><h2 class="card-title">Recovery claims</h2><p class="card-sub">What a counted return claims back from the supplier</p></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th>Claim</th><th>Supplier</th><th>Order</th><th>Quantity</th><th>Taxable</th><th>IGST</th><th>CGST</th><th>SGST</th><th>Total</th><th>Status</th></tr></thead>
      <tbody>${rows.map((row) => `<tr><td><span class="doc-no">${this.esc(row.no)}</span><div class="cell-muted">from <a class="doc-no" href="#/returns/${encodeURIComponent(row.return_no)}">${this.esc(row.return_no)}</a></div></td>
        <td>${this.esc(row.supplier)}</td><td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(row.po_no)}">${this.esc(row.po_no)}</a> line ${this.esc(row.line)}</td>
        <td>${this.esc(formatQty(row.qty))}</td><td>${formatCurrency(row.taxable)}</td><td>${formatCurrency(row.igst)}</td><td>${formatCurrency(row.cgst)}</td><td>${formatCurrency(row.sgst)}</td>
        <td>${formatCurrency(row.total)}</td><td>${statusBadge(row.status)}${row.debit_note_no ? `<div class="cell-muted doc-no">${this.esc(row.debit_note_no)}</div>` : ""}</td></tr>`).join("")}</tbody></table></div></section>`
      : UI.emptyState({ title: "No recovery claims", text: "A claim appears when counted goods are returned without a replacement.", icon: "ti-file-invoice" });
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
        <section class="card"><div class="card-head"><div><h2 class="card-title">Return lines</h2><p class="card-sub">The lot, serials, counted quantity and replacement outcome recorded by the API</p></div></div>
          <div class="table-wrap"><table class="data-table"><thead><tr><th>Item</th><th>Quantity</th><th>Quality</th><th>Receipt / order</th><th>Lot / serials</th><th>Outcome</th><th>Claim</th></tr></thead>
          <tbody>${detail.lines.map((line) => this.detailLine(detail, line)).join("")}</tbody></table></div></section>
      </div><div class="doc-side"><section class="card"><div class="card-head"><div><h2 class="card-title">Return facts</h2></div></div><div class="card-body">${UI.facts(facts)}</div></section></div></div>
      <div id="returnNote" class="field-error" role="alert"></div>`;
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
        note: "Dispatching sends the goods back and removes the held quantity. A counted return may raise a recovery claim.",
        fields: `<label class="field">Return challan number<input id="returnChallan" autocomplete="off"></label><label class="field">Vehicle number<input id="returnVehicle" autocomplete="off"></label><label class="field">Cancellation reason<input id="returnCancelReason" autocomplete="off"></label>`,
        actions: `<button type="button" class="btn btn-primary" id="returnDispatch"><i class="ti ti-send" aria-hidden="true"></i>Dispatch return</button><button type="button" class="btn btn-danger" id="returnCancel">Cancel draft</button>`,
        label: `Actions for return ${detail.no}`,
      });
    }
    if (detail.status === "dispatched" && detail.lines.some((line) => line.po_no && !line.outcome) && Auth.can("po.create")) {
      return UI.decisionBar({
        note: "Choose replace or no replacement for each counted line. A no-replacement return can raise a recovery claim.",
        actions: `<button type="button" class="btn btn-primary" id="returnOutcome">Save replacement decision</button>`,
        label: `Replacement decision for return ${detail.no}`,
      });
    }
    return "";
  },

  wireDetail(detail) {
    const dispatch = document.getElementById("returnDispatch");
    if (dispatch) {
      dispatch.addEventListener("click", async () => {
        const challan = document.getElementById("returnChallan").value.trim();
        const vehicle = document.getElementById("returnVehicle").value.trim();
        if (!challan || !vehicle) {
          document.getElementById("returnNote").textContent = "A return challan and vehicle are needed.";
          return;
        }
        dispatch.disabled = true;
        const result = await API.postJSON(`/api/returns/${encodeURIComponent(detail.no)}/dispatch`, { challan, vehicle });
        dispatch.disabled = false;
        if (!result.ok) {
          document.getElementById("returnNote").textContent = result.data.detail || "The return was not dispatched.";
          return;
        }
        UI.toast(result.data.claims.length ? `Return dispatched; claims raised: ${result.data.claims.join(", ")}.` : "Return dispatched.", "success");
        this.renderDetail(document.getElementById("appContent"), detail.no);
      });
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
};
