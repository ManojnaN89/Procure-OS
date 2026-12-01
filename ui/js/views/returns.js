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

  place(code, name) {
    return Master.name(name, code, this.places?.get(code) || "—");
  },

  documentNo(label, code) {
    return `<button type="button" class="suite-record doc-no" data-row-open title="${this.esc(label)}">${this.esc(code)}</button>`;
  },

  SOURCES: { import: "Imported", manual: "Entered by hand", receipt: "Goods receipt", count: "Stock count" },

  async render(container, params) {
    if (params && params.id) return this.renderDetail(container, params.id);
    const seeHolds = Auth.can("stock.view");
    const seeClaims = Auth.can("invoice.view", "po.create");
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div><h1>Quality Holds and Supplier Returns</h1></div>
      </div>
      <div id="returnBody">${UI.loadingState(4, "Loading quality holds and returns…")}</div>`;
    const withheld = (what) => ({ rows: null, reason: `${what} is not open to your role` });
    const [holds, excess, returns, claims, places] = await Promise.all([
      seeHolds ? this.load("/api/inventory/holds", "Held stock") : withheld("Held stock"),
      this.load("/api/receipt-excess?open=true", "Goods above the order"),
      this.load("/api/returns", "Supplier returns"),
      seeClaims ? this.load("/api/recovery-claims", "Recovery claims") : withheld("Recovery claims"),
      Master.placeNames(),
    ]);
    const body = document.getElementById("returnBody");
    if (!body || !document.body.contains(body)) return;
    this.places = places;
    this.holdsRows = (holds.rows && holds.rows.holds) || []; // /api/inventory/holds wraps the rows in { holds }
    this.excessRows = (excess.rows || []).filter((row) => row.status === "waiting");
    // the job the person came for: the store and quality decide held stock, a buyer decides goods above the order
    const holdRecord = params?.view === "holds" && this.holdsRows.find((row) => String(row.id) === params.hold);
    if (holdRecord) {
      body.innerHTML = Master.recordBack("#/returns?tab=holds", "Quality holds") + UI.objectHeader({
        title: holdRecord.item_name, number: holdRecord.item_code, status: ReceivingView.qualityPill(holdRecord.quality),
        facets: [["Location", this.esc(this.place(holdRecord.location_code, holdRecord.location_name))], ["Held", UI.date(holdRecord.held_at)]],
      }) + this.holdFacts(holdRecord) + '<div id="holdAction"></div>';
      this.holdAction(holdRecord);
      return;
    }
    const active = this.holdsRows.length ? "holds" : this.excessRows.length ? "excess" :
      (returns.rows || []).some((row) => row.status === "draft") ? "returns" :
      seeHolds ? "holds" : "excess";
    const requested = params?.tab;
    const first = ["holds", "excess", "returns", "claims"].includes(requested) ? requested : active;
    body.innerHTML = UI.tabs("returnTabs", [
      { key: "holds", label: "Held stock", count: this.holdsRows.length, html: this.holdsPanel(holds) },
      { key: "excess", label: "Above the order", count: this.excessRows.length, hot: !!this.excessRows.length, html: this.excessPanel(excess) },
      { key: "returns", label: "Returns", count: returns.rows ? returns.rows.length : 0, html: this.returnsPanel(returns) },
      { key: "claims", label: "Recovery claims", count: claims.rows ? claims.rows.length : 0, html: this.claimsPanel(claims) },
    ], first);
    this.wireHolds(this.holdsRows);
    this.wireExcess(this.excessRows);
    const returnsList = body.querySelector("[data-supplier-returns]");
    UI.bindTable(returnsList, { onOpen: (key, opener) => {
      const row = returns.rows.find((entry) => entry.no === key);
      UI.openPreview(returnsList, {
        id: "return-preview", title: row.supplier, number: row.no, status: statusBadge(row.status),
        href: "#/returns/" + encodeURIComponent(row.no),
        facets: [["Location", this.esc(this.place(row.location, row.location_name))]],
        body: UI.facts([["Reason", this.esc(row.reason)], ["Quantity", Master.qty(row.qty)], ["Dispatched", UI.date(row.dispatched_on)],
          ["Source", this.esc(this.SOURCES[row.source] || row.source)]]),
      }, { opener });
    } });
    UI.bindTable(body.querySelector("[data-recovery-claims]"));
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
      ? `<div class="card-foot cell-muted">First 500 records</div>`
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
    const rows = result.rows?.holds || [];
    const mayReturn = Auth.can("grn.create");
    const mayQuality = Auth.can("stock.quality");
    return '<div data-hold-list>' + UI.dataTable({
      label: "Quality holds", open: true, empty: result.reason || "No stock held",
      columns: [
        { key: "item", label: "Item", width: 170 }, { key: "location", label: "Location", width: 150 },
        { key: "quality", label: "Status", width: 98 }, { key: "qty", label: "Held", numeric: true, width: 62 },
        { key: "left", label: "Left", numeric: true, width: 54 }, { key: "reason", label: "Reason" },
        { key: "from", label: "From", width: 175 }, { key: "actions", label: "", width: 137, sort: false },
      ],
      rows: rows.map((hold) => ({
        key: hold.id, values: { ...hold, item: hold.item_name, location: this.place(hold.location_code, hold.location_name),
          left: hold.left_qty, from: hold.gr_no || hold.source },
        cells: {
          item: UI.recordButton(Master.name(hold.item_name, hold.item_code, "Item"), hold.item_code),
          location: UI.tableText(this.place(hold.location_code, hold.location_name)),
          quality: ReceivingView.qualityPill(hold.quality), qty: this.esc(formatQty(hold.qty)), left: this.esc(formatQty(hold.left_qty)),
          reason: UI.tableText(hold.reason), from: hold.gr_no ? `<span class="doc-no">${this.esc(hold.gr_no)}</span>` : UI.tableText(this.SOURCES[hold.source] || hold.source),
          actions: (mayQuality ? '<button type="button" class="btn btn-sm" data-row-open data-hold-kind="usable">Release</button>' : "") +
            (mayReturn ? '<button type="button" class="btn btn-sm" data-row-open data-hold-kind="return">Return</button>' : ""),
        },
      })),
    }) + this.limitNote(rows) + "</div>";
  },

  wireHolds(rows) {
    const host = document.querySelector("[data-hold-list]");
    const open = (key, opener) => {
      const hold = rows.find((entry) => String(entry.id) === key);
      UI.openPreview(host, {
        id: "hold-preview", title: hold.item_name, number: hold.item_code,
        status: ReceivingView.qualityPill(hold.quality),
        href: hold.gr_no ? "#/receiving/" + encodeURIComponent(hold.gr_no) : "#/returns?view=holds&hold=" + encodeURIComponent(key),
        facets: [["Location", this.esc(this.place(hold.location_code, hold.location_name))], ["Held", UI.date(hold.held_at)]],
        body: this.holdFacts(hold) + '<div id="holdAction"></div>',
      }, { opener });
      this.holdAction(hold, opener?.dataset.holdKind);
    };
    UI.bindTable(host, { onOpen: open });
    const wanted = Router.context?.params?.view === "holds" ? "" : Router.context?.params?.hold;
    const record = rows.some((row) => String(row.id) === wanted) ?
      host.querySelector('[data-row-key="' + CSS.escape(wanted) + '"] [data-row-open]') : null;
    if (record) {
      UI.showTab("returnTabs", "holds");
      record.click();
    }
  },

  holdFacts(hold) {
    return UI.facts([["Reason", this.esc(hold.reason)], ["Quantity left", this.esc(formatQty(hold.left_qty))],
      ["Reference", this.esc(hold.reference || "—")], ["Receipt line", this.esc(hold.gr_line_no ?? "—")]]);
  },

  holdAction(hold, preferred) {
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

    if (mayQuality) {
      actions.push(`<option value="usable">Release to usable stock</option>`);
      if (hold.quality !== "blocked") actions.push(`<option value="blocked">Move to blocked stock</option>`);
    }
    const manual = hold.source === "manual"
      ? `<label class="field">Receipt number<input id="holdGr" class="doc-no" autocomplete="off"></label><label class="field">Receipt line<input id="holdLine" type="number" min="1"></label>`
      : "";
    box.innerHTML = UI.decisionBar({
      note: `You decide this hold: ${this.esc(hold.item_name)} · ${this.esc(formatQty(hold.left_qty))} left · ${this.esc(ReceivingView.QUALITY[hold.quality] || hold.quality)}`,
      fields: `<label class="field">Action<select id="holdActionKind">${actions.join("")}</select></label>
        <label class="field">Quantity<input id="holdQty" inputmode="decimal" value="${this.esc(formatQty(hold.left_qty))}"></label>
        <label class="field">Reason<input id="holdReason" autocomplete="off"></label>${manual}`,
      actions: `<button type="button" class="btn btn-primary" id="holdGo">Confirm action</button>
        ${mayReturn && hold.quality === "blocked" ? '<details class="suite-overflow"><summary class="btn">More actions</summary>' +
          '<div class="suite-overflow-body"><button type="button" class="btn btn-danger" id="holdScrap">Scrap blocked stock</button></div></details>' : ""}`,
      label: `Action for hold ${hold.id}`,
    });
    const select = box.querySelector("#holdActionKind");
    if (preferred) select.value = preferred;
    const act = async (kind) => {
      const qty = document.getElementById("holdQty").value;
      const reason = document.getElementById("holdReason").value.trim();
      if (!qty || Number(qty) <= 0 || !reason) {
        this.note(box, "holdActionNote", "Enter a quantity and a reason.");
        return;
      }
      const words = { return: "Draft a return to the supplier of", scrap: "Scrap", usable: "Release to usable stock", blocked: "Move to blocked stock" }[kind];
      if (!window.confirm(`${words} ${formatQty(qty)} of ${hold.item_name}?`)) return;
      this.note(box, "holdActionNote", "");
      const buttons = [...box.querySelectorAll("#holdGo, #holdScrap")];
      buttons.forEach((button) => { button.disabled = true; });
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
        buttons.forEach((button) => { button.disabled = false; });
      }
      if (!result.ok) {
        this.note(box, "holdActionNote", result.data.detail || "The quality action was not recorded.");
        return;
      }
      UI.toast(kind === "return" ? `Return ${result.data.return_no} drafted.` : "Quality action recorded.", "success");
      this.refresh("holds");
    };
    box.querySelector("#holdGo").onclick = () => act(select.value);
    const scrap = box.querySelector("#holdScrap");
    if (scrap) scrap.onclick = () => act("scrap");
  },

  excessPanel(result) {
    const rows = (result.rows || []).filter((row) => row.status === "waiting");
    return '<div data-excess-list>' + UI.dataTable({
      label: "Above the order", open: true, empty: result.reason || "No excess goods waiting",
      columns: [
        { key: "item", label: "Item" }, { key: "qty", label: "Quantity", numeric: true },
        { key: "po", label: "Order" }, { key: "grn", label: "Receipt" },
        { key: "supplier", label: "Supplier" }, { key: "status", label: "Status" },
      ],
      rows: rows.map((row) => ({
        key: row.id, values: { ...row, po: row.po_no, grn: row.gr_no },
        cells: { item: UI.recordButton(row.item, row.item_code), qty: Master.qty(row.qty, row.uom),
          po: `<a href="#/purchase-orders/${encodeURIComponent(row.po_no)}">${this.esc(row.po_no)}</a>`,
          grn: `<a href="#/receiving/${encodeURIComponent(row.gr_no)}">${this.esc(row.gr_no)}</a>`,
          supplier: UI.tableText(row.supplier), status: statusBadge(row.status) },
      })),
    }) + this.limitNote(result.rows || []) + "</div>";
  },

  wireExcess(rows) {
    const host = document.querySelector("[data-excess-list]");
    UI.bindTable(host, { onOpen: (key, opener) => {
      const row = rows.find((entry) => String(entry.id) === key);
      UI.openPreview(host, {
        id: "excess-preview", title: row.item, number: row.item_code,
        status: statusBadge(row.status), href: "#/receiving/" + encodeURIComponent(row.gr_no),
        facets: [["Supplier", this.esc(row.supplier)], ["Purchase order", this.esc(row.po_no)]],
        body: '<div id="excessAction"></div>',
      }, { opener });
      this.excessAction(row);
    } });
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
      note: `You decide these goods: ${this.esc(formatQty(row.qty))} ${this.esc(UI.unit(row.uom))} of ${this.esc(row.item)} above ${this.esc(row.po_no)}`,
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
        const what = `${formatQty(row.qty)} ${UI.unit(row.uom)} of ${row.item}`;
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
        UI.toast(accept ? `Revision proposed for ${UI.person(result.data.approver, result.data.approver_name, "the approver")}.` : `Return ${result.data.return_no} drafted.`, "success");
        this.refresh("excess");
      });
    });
  },

  returnsPanel(result) {
    const rows = result.rows || [];
    return '<div data-supplier-returns>' + UI.dataTable({
      label: "Supplier returns", open: true, empty: result.reason || "No supplier returns",
      columns: [
        { key: "no", label: "Return", width: 170 }, { key: "supplier", label: "Supplier", width: 175 },
        { key: "location", label: "Location", width: 155 }, { key: "qty", label: "Quantity", numeric: true, width: 82 },
        { key: "reason", label: "Reason" }, { key: "status", label: "Status", width: 110 },
        { key: "dispatched_on", label: "Dispatched", width: 100 },
      ],
      rows: rows.map((row) => ({
        key: row.no, values: row,
        cells: { no: this.documentNo("Open return " + row.no, row.no), supplier: UI.tableText(row.supplier),
          location: UI.tableText(this.place(row.location, row.location_name)), qty: this.esc(formatQty(row.qty)),
          reason: UI.tableText(row.reason), status: statusBadge(row.status), dispatched_on: UI.date(row.dispatched_on) },
      })),
    }) + this.limitNote(rows) + "</div>";
  },

  claimsPanel(result) {
    const rows = result.rows || [];
    const money = ["taxable", "igst", "cgst", "sgst", "total"];
    return '<div data-recovery-claims>' + UI.dataTable({
      label: "Recovery claims", empty: result.reason || "No recovery claims",
      columns: [
        { key: "no", label: "Claim" }, { key: "supplier", label: "Supplier" }, { key: "po_no", label: "Order" },
        { key: "qty", label: "Quantity", numeric: true },
        ...money.map((key) => ({ key, label: key === "taxable" || key === "total" ? key[0].toUpperCase() + key.slice(1) : key.toUpperCase(), numeric: true })),
        { key: "status", label: "Status" },
      ],
      rows: rows.map((row) => ({
        key: row.no, values: row,
        cells: { no: UI.tableText(row.no, "doc-no") + ` <a href="#/returns/${encodeURIComponent(row.return_no)}">${this.esc(row.return_no)}</a>`,
          supplier: UI.tableText(row.supplier),
          po_no: `<a href="#/purchase-orders/${encodeURIComponent(row.po_no)}">${this.esc(row.po_no)}</a>`,
          qty: this.esc(formatQty(row.qty)), status: statusBadge(row.status) + UI.tableText(row.debit_note_no, "cell-muted doc-no"),
          ...Object.fromEntries(money.map((key) => [key, Master.money(row[key], key === "total")])) },
      })),
    }) + this.limitNote(rows) + "</div>";
  },

  async renderDetail(container, id) {
    container.innerHTML = `<div class="page-header">${Master.recordBack("#/returns", "Quality hold and returns")}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>
      <div class="card"><div class="card-body">${UI.loadingState(4, "Loading the supplier return…")}</div></div>`;
    const turn = Router.turn;
    let detail;
    try {
      const [row, places] = await Promise.all([API.getJSON("/api/returns/" + encodeURIComponent(id)), Master.placeNames()]);
      if (Router.turn !== turn) return;
      this.places = places;
      detail = row;
    } catch (error) {
      if (Router.turn !== turn) return;
      container.innerHTML = `<div class="page-header">${Master.recordBack("#/returns", "Quality hold and returns")}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>${error && error.status === 403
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
    if (Router.turn !== turn) return;
    container.innerHTML = this.detailDocument(detail);
    this.wireDetail(detail);
  },

  detailDocument(detail) {
    const facts = [
      ["Supplier", `${this.esc(detail.supplier)} <span class="cell-muted doc-no">${this.esc(detail.supplier_code)}</span>`],
      [Labels.term("location"), `${this.esc(this.place(detail.location, detail.location_name))} <span class="cell-muted doc-no">${this.esc(detail.location)}</span>`],
      ["Reason", this.esc(detail.reason)],
      ["Created by", this.esc(UI.person(detail.created_by, detail.created_by_name))],
      ["Dispatched by", this.esc(UI.person(detail.dispatched_by, detail.dispatched_by_name, detail.dispatched_by ? "—" : "Not dispatched"))],
      ["Dispatched on", detail.dispatched_on ? UI.date(detail.dispatched_on) : "—"],
      ["Challan", this.esc(detail.challan || "none")],
      ["Vehicle", this.esc(detail.vehicle || "none")],
    ];
    const awaitingReplacement = detail.status === "dispatched" && detail.lines.some((line) => line.po_no && !line.outcome);
    const nextStep = detail.status === "draft" ? "Dispatch return" : awaitingReplacement ? "Replacement decision" : "Complete";
    return `<div class="page-header">${Master.recordBack("#/returns?tab=returns", "Supplier returns")}</div>
      ${UI.objectHeader({
        title: detail.supplier || "Supplier return", number: detail.no, status: statusBadge(detail.status),
        facets: [["Owner", this.esc(UI.person(detail.created_by, detail.created_by_name))],
          ["Next step", nextStep], ["Reason", this.esc(detail.reason)]],
      })}
      <div class="doc-layout"><div class="doc-main">
        ${this.detailDecisionBar(detail)}
        <div id="returnDispatchConfirm" hidden></div>
        <div id="returnNote" class="field-error" role="alert"></div>
        <section class="card"><div class="card-head"><div><h2 class="card-title">Return Lines</h2></div></div>
          <div class="table-wrap"><table class="data-table"><thead><tr><th>Item</th><th class="num">Quantity</th><th>Quality</th><th>Receipt / order</th><th>Lot / serials</th><th>Outcome</th><th>Claim</th></tr></thead>
          <tbody>${detail.lines.map((line) => this.detailLine(detail, line)).join("")}</tbody></table></div></section>
      </div><div class="doc-side"><section class="card"><div class="card-head"><div><h2 class="card-title">Return Facts</h2></div></div><div class="card-body">${UI.facts(facts)}</div></section></div></div>`;
  },

  detailLine(detail, line) {
    const pending = detail.status === "dispatched" && line.po_no && !line.outcome;
    const outcome = pending && Auth.can("po.create")
      ? `<select class="return-outcome" data-line="${this.esc(line.line_no)}"><option value="">Choose</option><option value="replace">Replace</option><option value="no_replacement">No replacement</option></select>`
      : pending
        ? `<div class="cell-muted text-xs">Only a buyer records the replacement</div>`
        : this.esc(line.outcome ? line.outcome.replace(/_/g, " ") : "not decided");
    const lot = line.lot ? `${this.esc(line.lot.batch_no)}${line.lot.expiry_date ? ` · expires ${UI.date(line.lot.expiry_date)}` : ""}<div class="cell-muted">${this.esc(line.lot.status)} · ${this.esc(formatQty(line.lot.on_hand))} ${this.esc(UI.unit(line.lot.uom))} usable</div>` : "No batch recorded";
    return `<tr><td>${this.esc(line.name)}<div class="cell-muted doc-no">${this.esc(line.item_code)}</div></td>
      <td>${this.esc(formatQty(line.qty))} ${this.esc(UI.unit(line.uom))}${line.counted ? `<div class="cell-muted">counted return</div>` : ""}</td><td>${this.esc(line.quality)}</td>
      <td>${line.gr_no ? `<a class="doc-no" href="#/receiving/${encodeURIComponent(line.gr_no)}">${this.esc(line.gr_no)}</a>` : this.esc(line.unordered_no || "manual hold")}${line.po_no ? `<div><a class="doc-no" href="#/purchase-orders/${encodeURIComponent(line.po_no)}">${this.esc(line.po_no)}</a> line ${this.esc(line.po_line_no)}</div>` : ""}</td>
      <td>${lot}${line.serials.length ? `<div class="cell-muted">${line.serials.map(this.esc).join(", ")}</div>` : ""}</td><td>${outcome}</td><td>${line.claim_no ? `<span class="doc-no">${this.esc(line.claim_no)}</span>` : "—"}</td></tr>`;
  },

  detailDecisionBar(detail) {
    if (detail.status === "draft") {
      if (Auth.can("grn.create")) {
        return UI.decisionBar({
          note: "You dispatch this draft after checking what goes back. Dispatching removes the held quantity; a counted return may raise a recovery claim.",
          fields: `<label class="field">Return challan number<input id="returnChallan" autocomplete="off"></label><label class="field">Vehicle number<input id="returnVehicle" autocomplete="off"></label>`,
          actions: `<button type="button" class="btn btn-primary" id="returnDispatch">Dispatch return</button>
            <details class="suite-overflow"><summary class="btn">More actions</summary><div class="suite-overflow-body">
              <label class="field">Cancellation reason<input id="returnCancelReason" autocomplete="off"></label>
              <button type="button" class="btn btn-danger" id="returnCancel">Cancel draft</button>
            </div></details>`,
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
    const lines = detail.lines.map((line) => `<div>${this.esc(line.name)}: <strong>${formatQty(line.qty)} ${this.esc(UI.unit(line.uom))}</strong>${line.counted ? " · counted return" : ""}</div>`).join("");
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
