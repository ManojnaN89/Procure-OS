/**
 * Quality holds and supplier returns: one tab per job (hold, above-order excess, returns, claims) and one decision bar
 * for the row selected in that tab. The store dispatches a draft return only after checking what it sends. Holds, lines,
 * excess, claims and batch details all come from the API; the screen never works out a quantity or amount.
 * A role only asks for the lists it may read (held stock needs stock.view, claims need invoice.view or po.create), and
 * the first tab is that role's job: held stock for the store and quality, goods above the order for a buyer.
 */
const ReturnsView = {
  esc(value) {
    return escapeHtml(value);
  },

  SOURCES: { import: "Imported", manual: "Entered by hand", receipt: "Goods receipt", count: "Stock count" },

  async render(container, params) {
    if (params && params.id) return this.renderDetail(container, params.id);
    const seeHolds = Auth.can("stock.view");
    const seeClaims = Auth.can("invoice.view", "po.create");
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div><h1>Quality hold and returns</h1>
          <p>What is held from use, what came above an order, what went back to the supplier, and what was claimed back.</p></div>
      </div>
      <div id="returnBody">${UI.loadingState(4, "Loading quality holds and returns…")}</div>`;
    const withheld = (what) => ({ rows: null, reason: `${what} is not open to your role` });
    const [holds, excess, returns, claims] = await Promise.all([
      seeHolds ? this.load("/api/inventory/holds", "Held stock") : withheld("Held stock"),
      this.load("/api/receipt-excess?open=true", "Goods above the order"),
      this.load("/api/returns", "Supplier returns"),
      seeClaims ? this.load("/api/recovery-claims", "Recovery claims") : withheld("Recovery claims"),
    ]);
    const body = document.getElementById("returnBody");
    if (!body || !document.body.contains(body)) return;
    this.holdsRows = (holds.rows && holds.rows.holds) || []; // /api/inventory/holds wraps the rows in { holds }
    this.excessRows = (excess.rows || []).filter((row) => row.status === "waiting");
    // the job the person came for: the store and quality decide held stock, a buyer decides goods above the order
    const first = seeHolds && (this.holdsRows.length || !this.excessRows.length) ? "holds" : "excess";
    body.innerHTML = UI.tabs("returnTabs", [
      { key: "holds", label: "Held stock", count: this.holdsRows.length, html: this.holdsPanel(holds) },
      { key: "excess", label: "Above the order", count: this.excessRows.length, hot: !!this.excessRows.length, html: this.excessPanel(excess) },
      { key: "returns", label: "Returns", count: returns.rows ? returns.rows.length : 0, html: this.returnsPanel(returns) },
      { key: "claims", label: "Recovery claims", count: claims.rows ? claims.rows.length : 0, html: this.claimsPanel(claims) },
    ], first);
    this.wireHolds(this.holdsRows);
    this.wireExcess(this.excessRows);
  },

  /** One tab failing must not hide the other jobs; a list the role may not read gives a reason for its empty table. */
  async load(url, what) {
    try {
      return { rows: await API.getJSON(url) };
    } catch (err) {
      if (err && err.status === 403) return { reason: `${what} is not open to your role` };
      return { reason: (err && err.detail) || `${what} could not load` };
    }
  },

  /** The one line under a capped list, used by every tab so the tables keep the same shape. */
  limitNote(rows) {
    return rows.length === 500
      ? `<div class="card-foot cell-muted">Showing the first 500. Use the search or a view to narrow it.</div>`
      : "";
  },

  /** After a decision, draw the page again from the server so every tab and count is current, on the same tab. */
  async refresh(tab) {
    await this.render(document.getElementById("appContent"));
    if (document.querySelector(`[data-tabs="returnTabs"][data-tab="${tab}"]`)) UI.showTab("returnTabs", tab);
  },

  /** The one message line under a decision bar: created once, then reused. */
  note(box, id, text) {
    let el = document.getElementById(id);
    if (!el) {
      box.insertAdjacentHTML("beforeend", `<div id="${id}" class="field-error" role="alert"></div>`);
      el = document.getElementById(id);
    }
    el.textContent = text;
  },

  holdsPanel(result) {
    const rows = (result.rows && result.rows.holds) || [];
    // the columns stay whatever the role may read; the reason takes the place of rows it may not read
    const body = rows.length
      ? rows.map((hold) => `<tr data-hold="${this.esc(hold.id)}">
          <td><input type="radio" name="holdChoice" value="${this.esc(hold.id)}" aria-label="Select hold ${this.esc(hold.id)}"></td>
          <td>${this.esc(hold.item_name)}<div class="cell-muted doc-no">${this.esc(hold.item_code)} · hold ${this.esc(hold.id)}</div></td>
          <td>${ReceivingView.place(hold.location_code)}</td>
          <td class="u-nowrap">${ReceivingView.qualityPill(hold.quality)}</td>
          <td class="num">${this.esc(formatQty(hold.qty))}</td><td class="num">${this.esc(formatQty(hold.left_qty))}</td>
          <td>${this.esc(hold.reason)}</td>
          <td>${hold.gr_no ? `<a class="doc-no u-nowrap" href="#/receiving/${encodeURIComponent(hold.gr_no)}">${this.esc(hold.gr_no)}</a> <span class="u-nowrap">line ${this.esc(hold.gr_line_no)}</span>` : `${this.esc(this.SOURCES[hold.source] || hold.source)}${hold.reference ? ` <span class="doc-no u-nowrap">${this.esc(hold.reference)}</span>` : ""}`}<div class="cell-muted">${formatDate(hold.held_at)}${hold.gr_no && hold.reference ? ` · ${this.esc(hold.reference)}` : ""}</div></td>
        </tr>`).join("")
      : `<tr><td colspan="8" class="cell-muted">${this.esc(result.reason || "No stock is held")}</td></tr>`;
    return `<section class="card">
      <div class="card-head"><div><h2 class="card-title">Open quality holds</h2>
        <p class="card-sub">${plural(rows.length, "hold", "holds")} · select one to return, scrap, release or block it</p></div></div>
      <div class="table-wrap"><table class="data-table">
        <thead><tr><th></th><th>Item</th><th>Location</th><th>Quality</th><th class="num">Held</th><th class="num">Left</th><th>Reason</th><th>From</th></tr></thead>
        <tbody>${body}</tbody>
      </table></div>
      ${this.limitNote(rows)}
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
        note: hold ? "A store person returns or scraps this hold, or a quality person decides it. Your role may read it but cannot change it."
          : "Select a hold. The store returns it or scraps blocked stock; quality releases it or moves it to blocked.",
        actions: "", label: "Quality hold action",
      });
      return;
    }
    const actions = [];
    if (mayReturn) actions.push(`<option value="return">Return to supplier</option>`);
    if (mayReturn && hold.quality === "blocked") actions.push(`<option value="scrap">Scrap blocked stock</option>`);
    if (mayQuality) {
      actions.push(`<option value="usable">Release to usable stock</option>`);
      if (hold.quality !== "blocked") actions.push(`<option value="blocked">Move to blocked stock</option>`);
    }
    // an action the role may not take keeps its place with the reason, not a hidden button
    const withheld = `${!mayReturn ? `<span class="help">Only the store returns or scraps a hold.</span>` : ""}${!mayQuality ? `<span class="help">Only quality releases or blocks a hold.</span>` : ""}`;
    const manual = hold.source === "manual"
      ? `<label class="field">Receipt number<input id="holdGr" class="doc-no" autocomplete="off"></label><label class="field">Receipt line<input id="holdLine" type="number" min="1"></label>`
      : "";
    box.innerHTML = UI.decisionBar({
      note: `You decide this hold: ${this.esc(hold.item_name)} · ${this.esc(formatQty(hold.left_qty))} left · ${this.esc(ReceivingView.QUALITY[hold.quality] || hold.quality)}`,
      fields: `<label class="field">Action<select id="holdActionKind">${actions.join("")}</select></label>
        <label class="field">Quantity<input id="holdQty" inputmode="decimal" value="${this.esc(formatQty(hold.left_qty))}"></label>
        <label class="field">Reason<input id="holdReason" autocomplete="off"></label>${manual}`,
      actions: `<button type="button" class="btn btn-primary" id="holdGo">Apply quality action</button>${withheld}`,
      label: `Action for hold ${hold.id}`,
    });
    document.getElementById("holdGo").addEventListener("click", async () => {
      const kind = document.getElementById("holdActionKind").value;
      const qty = document.getElementById("holdQty").value;
      const reason = document.getElementById("holdReason").value.trim();
      if (!qty || Number(qty) <= 0 || !reason) {
        this.note(box, "holdActionNote", "Enter a quantity and a reason.");
        return;
      }
      const words = { return: "Draft a return to the supplier of", scrap: "Scrap", usable: "Release to usable stock", blocked: "Move to blocked stock" }[kind];
      if (!window.confirm(`${words} ${formatQty(qty)} of ${hold.item_name}?`)) return;
      this.note(box, "holdActionNote", "");
      const button = document.getElementById("holdGo");
      button.disabled = true;
      let result;
      try {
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
      } catch {
        result = { ok: false, data: { detail: "The server could not be reached; nothing was recorded." } };
      } finally {
        button.disabled = false;
      }
      if (!result.ok) {
        this.note(box, "holdActionNote", result.data.detail || "The quality action was not recorded.");
        return;
      }
      UI.toast(kind === "return" ? `Return ${result.data.return_no} drafted.` : "Quality action recorded.", "success");
      this.refresh("holds");
    });
  },

  excessPanel(result) {
    const waiting = (result.rows || []).filter((row) => row.status === "waiting");
    const body = waiting.length
      ? waiting.map((row) => `<tr data-excess="${this.esc(row.id)}"><td><input type="radio" name="excessChoice" value="${this.esc(row.id)}" aria-label="Select excess ${this.esc(row.id)}"></td>
        <td>${this.esc(row.item)}<div class="cell-muted doc-no">${this.esc(row.item_code)}</div></td><td class="num">${this.esc(formatQty(row.qty))} ${this.esc(row.uom || "")}</td>
        <td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(row.po_no)}">${this.esc(row.po_no)}</a></td><td><a class="doc-no" href="#/receiving/${encodeURIComponent(row.gr_no)}">${this.esc(row.gr_no)}</a></td>
        <td>${this.esc(row.supplier)}</td><td>${statusBadge(row.status)}</td></tr>`).join("")
      : `<tr><td colspan="7" class="cell-muted">${this.esc(result.reason || "No goods above an order are waiting")}</td></tr>`;
    return `<section class="card"><div class="card-head"><div><h2 class="card-title">Above the order</h2>
      <p class="card-sub">${plural(waiting.length, "lot", "lots")} waiting · select one to accept by revision or send back</p></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th></th><th>Item</th><th class="num">Quantity</th><th>Order</th><th>Receipt</th><th>Supplier</th><th>Status</th></tr></thead>
      <tbody>${body}</tbody></table></div>
      ${this.limitNote(result.rows || [])}
      </section><div id="excessAction"></div>`;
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
        note: row ? "A buyer decides these goods; your role may read them but cannot decide them."
          : "Select a lot. A buyer accepts it by revising the order (which goes for approval) or sends it back as a draft return.",
        label: "Excess decision",
      });
      return;
    }
    box.innerHTML = UI.decisionBar({
      note: `You decide these goods: ${this.esc(formatQty(row.qty))} ${this.esc(row.uom || "")} of ${this.esc(row.item)} above ${this.esc(row.po_no)}`,
      fields: `<label class="field">Reason<input id="excessReason" autocomplete="off"></label>`,
      actions: `<button type="button" class="btn btn-primary" data-excess-act="accept">Accept by revision</button><button type="button" class="btn" data-excess-act="return">Return to supplier</button>`,
      label: `Decision for excess ${row.id}`,
    });
    const buttons = [...box.querySelectorAll("[data-excess-act]")];
    buttons.forEach((button) => {
      button.addEventListener("click", async () => {
        const reason = document.getElementById("excessReason").value.trim();
        if (!reason) {
          this.note(box, "excessNote", "Say why the goods are accepted or sent back.");
          return;
        }
        const accept = button.dataset.excessAct === "accept";
        const what = `${formatQty(row.qty)} ${row.uom || ""} of ${row.item}`;
        if (!window.confirm(accept ? `Revise ${row.po_no} to take ${what}? The revision goes for approval.` : `Send ${what} back to ${row.supplier} as a draft return?`)) return;
        this.note(box, "excessNote", "");
        const body = { reason };
        if (accept) body.version = Number(row.version);
        buttons.forEach((b) => { b.disabled = true; });
        let result;
        try {
          result = await API.postJSON(`/api/receipt-excess/${encodeURIComponent(row.id)}/${button.dataset.excessAct}`, body);
        } catch {
          result = { ok: false, data: { detail: "The server could not be reached; nothing was decided." } };
        } finally {
          buttons.forEach((b) => { b.disabled = false; });
        }
        if (!result.ok) {
          this.note(box, "excessNote", result.data.detail || "That decision was refused.");
          return;
        }
        UI.toast(accept ? `Revision proposed for ${result.data.approver}.` : `Return ${result.data.return_no} drafted.`, "success");
        this.refresh("excess");
      });
    });
  },

  returnsPanel(result) {
    const rows = result.rows || [];
    const body = rows.length
      ? rows.map((row) => `<tr><td><a class="doc-no" href="#/returns/${encodeURIComponent(row.no)}">${this.esc(row.no)}</a><div class="cell-muted">${this.esc(this.SOURCES[row.source] || row.source)}</div></td>
        <td>${this.esc(row.supplier)}<div class="cell-muted doc-no">${this.esc(row.supplier_code)}</div></td><td>${ReceivingView.place(row.location)}</td>
        <td class="num">${this.esc(formatQty(row.qty))}</td><td>${this.esc(row.reason)}</td><td>${statusBadge(row.status)}</td><td>${row.dispatched_on ? formatDate(row.dispatched_on) : "—"}</td></tr>`).join("")
      : `<tr><td colspan="7" class="cell-muted">${this.esc(result.reason || "No supplier returns yet")}</td></tr>`;
    return `<section class="card"><div class="card-head"><div><h2 class="card-title">Supplier returns</h2>
      <p class="card-sub">${plural(rows.length, "return", "returns")} · the store dispatches a draft, the buyer records replacements</p></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th>Return</th><th>Supplier</th><th>Location</th><th class="num">Quantity</th><th>Reason</th><th>Status</th><th>Dispatched</th></tr></thead>
      <tbody>${body}</tbody></table></div>
      ${this.limitNote(rows)}
      </section>`;
  },

  claimsPanel(result) {
    const rows = result.rows || [];
    const body = rows.length
      ? rows.map((row) => `<tr><td><span class="doc-no">${this.esc(row.no)}</span><div class="cell-muted">from <a class="doc-no" href="#/returns/${encodeURIComponent(row.return_no)}">${this.esc(row.return_no)}</a></div></td>
        <td>${this.esc(row.supplier)}</td><td><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(row.po_no)}">${this.esc(row.po_no)}</a> line ${this.esc(row.line)}</td>
        <td class="num">${this.esc(formatQty(row.qty))}</td><td class="num">${formatMoney(row.taxable)}</td><td class="num">${formatMoney(row.igst)}</td><td class="num">${formatMoney(row.cgst)}</td><td class="num">${formatMoney(row.sgst)}</td>
        <td class="num">${formatMoney(row.total)}</td><td>${statusBadge(row.status)}${row.debit_note_no ? `<div class="cell-muted doc-no">${this.esc(row.debit_note_no)}</div>` : ""}</td></tr>`).join("")
      : `<tr><td colspan="10" class="cell-muted">${this.esc(result.reason || "No recovery claims")}</td></tr>`;
    return `<section class="card"><div class="card-head"><div><h2 class="card-title">Recovery claims</h2>
      <p class="card-sub">${plural(rows.length, "claim", "claims")} · what a counted return claims back from the supplier</p></div></div>
      <div class="table-wrap"><table class="data-table"><thead><tr><th>Claim</th><th>Supplier</th><th>Order</th><th class="num">Quantity</th><th class="num">Taxable</th><th class="num">IGST</th><th class="num">CGST</th><th class="num">SGST</th><th class="num">Total</th><th>Status</th></tr></thead>
      <tbody>${body}</tbody></table></div>
      ${this.limitNote(rows)}
      </section>`;
  },

  async renderDetail(container, id) {
    container.innerHTML = `<div class="page-header">${UI.backLink("#/returns", "Quality hold and returns")}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>
      <div class="card"><div class="card-body">${UI.loadingState(4, "Loading the supplier return…")}</div></div>`;
    let detail;
    try {
      detail = await API.getJSON(`/api/returns/${encodeURIComponent(id)}`);
    } catch (error) {
      container.innerHTML = `<div class="page-header">${UI.backLink("#/returns", "Quality hold and returns")}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>${error && error.status === 403
        ? UI.noAccess({ what: "this return", error })
        : UI.errorState({ title: "This return could not load", text: (error && error.detail) || "It may not exist. Reload the page to try again." })}`;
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
    const pending = detail.status === "dispatched" && line.po_no && !line.outcome;
    const outcome = pending && Auth.can("po.create")
      ? `<select class="return-outcome" data-line="${this.esc(line.line_no)}"><option value="">Choose</option><option value="replace">Replace</option><option value="no_replacement">No replacement</option></select>`
      : pending
        ? `<div class="cell-muted text-xs">Only a buyer records the replacement</div>`
        : this.esc(line.outcome ? line.outcome.replace(/_/g, " ") : "not decided");
    const lot = line.lot ? `${this.esc(line.lot.batch_no)}${line.lot.expiry_date ? ` · expires ${formatDate(line.lot.expiry_date)}` : ""}<div class="cell-muted">${this.esc(line.lot.status)} · ${this.esc(formatQty(line.lot.on_hand))} ${this.esc(line.lot.uom || "")} usable</div>` : "No batch recorded";
    return `<tr><td>${this.esc(line.name)}<div class="cell-muted doc-no">${this.esc(line.item_code)}</div></td>
      <td>${this.esc(formatQty(line.qty))} ${this.esc(line.uom || "")}${line.counted ? `<div class="cell-muted">counted return</div>` : ""}</td><td>${this.esc(line.quality)}</td>
      <td>${line.gr_no ? `<a class="doc-no" href="#/receiving/${encodeURIComponent(line.gr_no)}">${this.esc(line.gr_no)}</a>` : this.esc(line.unordered_no || "manual hold")}${line.po_no ? `<div><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(line.po_no)}">${this.esc(line.po_no)}</a> line ${this.esc(line.po_line_no)}</div>` : ""}</td>
      <td>${lot}${line.serials.length ? `<div class="cell-muted">${line.serials.map(this.esc).join(", ")}</div>` : ""}</td><td>${outcome}</td><td>${line.claim_no ? `<span class="doc-no">${this.esc(line.claim_no)}</span>` : "—"}</td></tr>`;
  },

  detailDecisionBar(detail) {
    if (detail.status === "draft") {
      if (Auth.can("grn.create")) {
        return UI.decisionBar({
          note: "You dispatch this draft after checking what goes back. Dispatching removes the held quantity; a counted return may raise a recovery claim.",
          fields: `<label class="field">Return challan number<input id="returnChallan" autocomplete="off"></label><label class="field">Vehicle number<input id="returnVehicle" autocomplete="off"></label><label class="field">Cancellation reason (needed only if you cancel)<input id="returnCancelReason" autocomplete="off"></label>`,
          actions: `<button type="button" class="btn btn-danger" id="returnCancel">Cancel draft</button><button type="button" class="btn btn-primary" id="returnDispatch"><i class="ti ti-send" aria-hidden="true"></i>Dispatch return</button>`,
          label: `Actions for return ${detail.no}`,
        });
      }
      return UI.decisionBar({ note: "Only the store dispatches a draft return. Your role can read it.", label: `Actions for return ${detail.no}` });
    }
    if (detail.status === "dispatched" && detail.lines.some((line) => line.po_no && !line.outcome)) {
      if (Auth.can("po.create")) {
        return UI.decisionBar({
          note: "Choose replace or no replacement for each counted line below. A no-replacement return can raise a recovery claim.",
          actions: `<button type="button" class="btn btn-primary" id="returnOutcome">Save replacement decision</button>`,
          label: `Replacement decision for return ${detail.no}`,
        });
      }
      return UI.decisionBar({ note: "Only a buyer records the replacement decision for counted lines.", label: `Replacement decision for return ${detail.no}` });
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
        if (!window.confirm(`Cancel draft return ${detail.no}? The goods stay held.`)) return;
        cancel.disabled = true;
        let result;
        try {
          result = await API.postJSON(`/api/returns/${encodeURIComponent(detail.no)}/cancel`, { reason });
        } catch {
          result = { ok: false, data: { detail: "The server could not be reached; the draft was not cancelled." } };
        } finally {
          cancel.disabled = false;
        }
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
        let result;
        try {
          result = await API.postJSON(`/api/returns/${encodeURIComponent(detail.no)}/outcome`, { lines });
        } catch {
          result = { ok: false, data: { detail: "The server could not be reached; the decision was not saved." } };
        } finally {
          outcome.disabled = false;
        }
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
    const first = document.getElementById("returnDispatch").closest(".decision-bar");
    first.hidden = true; // the check below takes its place, so the page shows one decision bar
    box.hidden = false;
    const lines = detail.lines.map((line) => `<div>${this.esc(line.name)}: <strong>${formatQty(line.qty)} ${this.esc(line.uom || "")}</strong>${line.counted ? " · counted return" : ""}</div>`).join("");
    box.innerHTML = UI.callout("warning", `Check dispatch of ${detail.no}`, `<p>${plural(detail.lines.length, "line", "lines")} go back to ${this.esc(detail.supplier)}. The held quantity is removed and a counted return may raise a claim.</p>${lines}`)
      + UI.decisionBar({
        note: `Challan ${this.esc(challan)} · vehicle ${this.esc(vehicle)}. Nothing is dispatched until you confirm.`,
        actions: `<button type="button" class="btn" id="returnDispatchBack">Back to the draft</button>
          <button type="button" class="btn btn-primary" id="returnDispatchGo"><i class="ti ti-send" aria-hidden="true"></i>Dispatch return</button>`,
        label: `Confirm dispatch of ${detail.no}`,
      });
    document.getElementById("returnDispatchBack").addEventListener("click", () => { box.hidden = true; box.innerHTML = ""; first.hidden = false; });
    document.getElementById("returnDispatchGo").addEventListener("click", () => this.dispatch(detail, challan, vehicle));
    box.scrollIntoView({ behavior: "smooth", block: "nearest" });
  },

  async dispatch(detail, challan, vehicle) {
    const button = document.getElementById("returnDispatchGo");
    if (!button) return;
    button.disabled = true;
    const opener = document.getElementById("returnDispatch");
    if (opener) opener.disabled = true;
    let result;
    try {
      result = await API.postJSON(`/api/returns/${encodeURIComponent(detail.no)}/dispatch`, { challan, vehicle });
    } catch {
      result = { ok: false, data: { detail: "The server could not be reached; the return was not dispatched." } };
    } finally {
      button.disabled = false;
      if (opener) opener.disabled = false;
    }
    if (!result.ok) {
      document.getElementById("returnNote").textContent = result.data.detail || "The return was not dispatched.";
      return;
    }
    UI.toast(result.data.claims.length ? `Return dispatched; claims raised: ${result.data.claims.join(", ")}.` : "Return dispatched.", "success");
    this.renderDetail(document.getElementById("appContent"), detail.no);
  },
};
