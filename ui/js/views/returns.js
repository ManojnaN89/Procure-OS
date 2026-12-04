/**
 * Quality holds and supplier returns: one tab per job (hold, above-order excess, returns, claims) and one decision bar
 * for the row selected in that tab. The store dispatches a draft return only after checking what it sends. Holds, lines,
 * excess, claims and batch details all come from the API; the screen never works out a quantity or amount.
 * A role only asks for the lists it may read (held stock needs stock.view, claims need invoice.view or po.create).
 */
const ReturnsView = {
  esc(value) {
    return escapeHtml(value);
  },

  place(code, name) {
    return Master.name(name, code, this.places?.get(code) || "—");
  },

  documentNo(label, code) {
    return `<button type="button" class="suite-record doc-no" data-row-open title="${this.esc(label)}">${UI.documentNumber(code)}</button>`;
  },

  async render(container, params) {
    if (params?.id) return this.renderDetail(container, params.id);
    if (Router.context?.menu?.key === "goods-receipt") return this.renderReceiptReturns(container);
    const queue = Router.context?.tab?.key;
    const onHold = queue === "holds" && Router.context?.menu?.key === "quality-inspection";
    const title = onHold ? "On hold" : queue === "holds" ? "Quality holds" : queue === "returns" ? "Supplier returns" : "Quality holds and supplier returns";
    const seeHolds = Auth.can("stock.view");
    const seeClaims = Auth.can("invoice.view", "po.create");
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div><h1>${title}</h1></div>
      </div>
      <div id="returnBody">${UI.loadingState(4, "Loading quality holds and returns…")}</div>`;
    const body = container.querySelector("#returnBody");
    const withheld = (what) => ({ rows: null, reason: `${what} is not open to your role` });
    const [holds, excess, returns, claims, places] = await Promise.all([
      seeHolds ? this.load("/api/inventory/holds", "Held stock") : withheld("Held stock"),
      this.load("/api/receipt-excess?open=true", "Goods above the order"),
      this.load("/api/returns", "Supplier returns"),
      seeClaims ? this.load("/api/recovery-claims", "Recovery claims") : withheld("Recovery claims"),
      Master.placeNames(),
    ]);
    if (!body.isConnected) return;
    this.places = places;
    const allHolds = (holds.rows && holds.rows.holds) || []; // /api/inventory/holds wraps the rows in { holds }
    this.holdsRows = allHolds.filter((row) => row.source !== "receipt");
    this.waitingInspection = allHolds.length - this.holdsRows.length;
    this.excessRows = (excess.rows || []).filter((row) => row.status === "waiting");
    const holdRecord = params?.view === "holds" && allHolds.find((row) => String(row.id) === params.hold);
    if (params?.view === "holds" && !holdRecord) {
      body.innerHTML = Master.recordBack(this.holdsHref(), "On hold") +
        UI.recordEmpty(holds.reason || "This hold is closed or unavailable.");
      return;
    }
    if (holdRecord) {
      const record = this.holdRecord(holdRecord);
      const excessLot = this.excessRows.find((row) => String(row.hold_id) === String(holdRecord.id));
      body.innerHTML = Master.recordBack(this.holdsHref(), "On hold") + UI.objectHeader({
        ...record, actions: holdRecord.source === "receipt" ? this.holdReviewLink(holdRecord) : "",
      }) +
        `<div class="doc-layout"><div class="doc-main">${UI.card({ title: "Items", body: record.items })}
          <div id="holdAction"></div><div id="excessAction"></div></div>
          <aside class="doc-side">${UI.card({ title: "Activity", body: UI.timeline(record.activity) })}</aside></div>`;
      if (holdRecord.source === "excess" && excessLot) this.excessAction(excessLot, (result, accepted) => {
        body.querySelector("#excessAction").innerHTML = UI.callout("success",
          accepted ? "Revision proposed" : "Return drafted",
          accepted ? "Waiting for the order revision to be approved." :
            UI.documentNumber(result.return_no, { href: "#/returns/" + encodeURIComponent(result.return_no) }));
      });
      else this.holdAction(holdRecord);
      return;
    }
    if (params?.claim) {
      const claim = (claims.rows || []).find((entry) => entry.no === params.claim);
      body.innerHTML = UI.backLink("#/returns?tab=claims", "Recovery claims");
      if (!claim) {
        body.innerHTML += UI.recordEmpty(claims.reason || "Recovery claim unavailable.");
        return;
      }
      const record = this.claimRecord(claim);
      body.innerHTML += UI.objectHeader({ ...record, actions: record.footer }) +
        `<div class="doc-layout"><div class="doc-main">${UI.card({ title: "Items", body: record.items })}</div>
          <aside class="doc-side">${UI.card({ title: "Activity", body: record.activity.length ?
            UI.timeline(record.activity) : UI.recordEmpty("No activity recorded.") })}</aside></div>`;
      return;
    }
    if (onHold) {
      body.innerHTML = this.holdsPanel(holds);
      this.wireHolds(this.holdsRows);
      return;
    }
    const tabs = [
      { key: "holds", label: "Held stock", count: this.holdsRows.length, html: this.holdsPanel(holds) },
      { key: "excess", label: "Above the order", count: this.excessRows.length, hot: !!this.excessRows.length, html: this.excessPanel(excess) },
      { key: "returns", label: "Returns", count: returns.rows ? returns.rows.length : 0,
        html: '<div data-supplier-returns></div>', },
      ...(seeClaims ? [{ key: "claims", label: "Recovery claims", count: claims.rows?.length || 0, html: this.claimsPanel(claims) }] : []),
    ];
    const first = tabs.find((tab) => tab.key === params?.tab)?.key ||
      tabs.find((tab) => tab.key === queue && tab.count)?.key ||
      tabs.find((tab) => tab.count)?.key || tabs.find((tab) => tab.key === queue)?.key || (seeHolds ? "holds" : "excess");
    body.innerHTML = UI.tabs("returnTabs", tabs, first);
    this.wireHolds(this.holdsRows);
    this.wireExcess(this.excessRows);
    this.wireReturns(body.querySelector("[data-supplier-returns]"), returns, claims.rows || []);
    const claimsList = body.querySelector("[data-recovery-claims]");
    if (claimsList) UI.bindTable(claimsList, { onOpen: (key, opener) => {
      const claim = (claims.rows || []).find((entry) => entry.no === key);
      if (claim) UI.openPreview(claimsList, { id: "recovery-claim-preview", ...this.claimRecord(claim) }, { opener });
    } });
  },

  async renderReceiptReturns(container) {
    container.innerHTML = `<div class="page-header page-header-row"><h1>Goods Receipt</h1></div>
      <div class="receipt-compact-table" data-receipt-returns>${UI.loadingState(4, "Loading supplier returns…")}</div>`;
    const host = container.querySelector("[data-receipt-returns]");
    let rows;
    try {
      rows = await API.getJSON("/api/returns");
    } catch (error) {
      if (host.isConnected) host.innerHTML = error.status === 403 ? UI.noAccess({ what: "supplier returns", error }) :
        UI.errorState({ title: "Supplier returns could not load", text: error.detail || "Reload to try again." });
      return;
    }
    if (!host.isConnected) return;
    host.innerHTML = UI.dataTable({
      label: "Supplier returns", empty: "No supplier returns",
      columns: [
        { key: "number", label: "Return" }, { key: "supplier", label: "Supplier" },
        { key: "items", label: "Items", sort: false }, { key: "reason", label: "Reason", sort: false },
        { key: "raised", label: "Raised" }, { key: "status", label: "Status" },
      ],
      rows: rows.map((row) => {
        const receipts = [...new Set((row.items || []).map((item) => item.gr_no).filter(Boolean))];
        return { key: row.no, values: { number: row.no, supplier: row.supplier, raised: row.created_at, status: row.status },
          cells: {
            number: UI.documentNumber(row.no, { href: ReceivingView.returnHref(row.no), showType: false }) +
              receipts.map((no) => `<div class="cell-muted">from ${UI.documentNumber(no, {
                href: ReceivingView.recordHref(no, "receipts"), showType: false,
              })}</div>`).join(""),
            supplier: UI.tableText(row.supplier), items: ReceivingView.listItems(row.items), reason: UI.tableText(row.reason),
            raised: UI.tableText([row.created_at && UI.date(row.created_at, { short: true }), row.created_by_name]
              .filter(Boolean).join(" · ") || "—"),
            status: row.status === "draft" ? UI.statusChip("Awaiting dispatch", "waiting") : statusBadge(row.status),
          } };
      }),
    });
    UI.bindTable(host);
  },

  returnsListHref() {
    return Router.context?.menu?.key === "goods-receipt" ? "#/goods-receipt/returns" : "#/returns?tab=returns";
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
    const rows = this.holdsRows || [];
    const waiting = this.waitingInspection && Auth.can("grn.inspect")
      ? `<p class="cell-muted">Goods waiting for inspection are on <a href="#/quality-inspection/pending">Pending inspections</a>.</p>` : "";
    return '<div data-hold-list>' + waiting + UI.dataTable({
      label: "Quality holds", open: true, empty: result.reason || "No stock held",
      columns: [
        { key: "item", label: "Item and receipt" }, { key: "left", label: "Held", numeric: true },
        { key: "held_at", label: "Held since" }, { key: "quality", label: "Status" },
        { key: "reason", label: "Reason" }, { key: "owner", label: "Owner" },
        { key: "nextStep", label: "Next step", sort: false }, { key: "actions", label: "", sort: false },
      ],
      rows: rows.map((hold) => {
        const first = this.holdChoices(hold)[0];
        const { owner, nextStep } = this.holdHandoff(hold);
        return { key: hold.id, values: { ...hold, owner, item: hold.item_name, left: hold.left_qty }, cells: {
          item: UI.recordButton(Master.name(hold.item_name, hold.item_code, "Item"), hold.item_code) +
            (hold.supplier ? UI.tableText(hold.supplier, "cell-muted") : "") +
            `<div class="cell-muted">${hold.gr_no ? UI.documentNumber(hold.gr_no) : this.esc(this.place(hold.location_code, hold.location_name))}</div>`,
          quality: ReceivingView.qualityPill(hold.quality), left: Master.qty(hold.left_qty, hold.uom), held_at: UI.date(hold.held_at),
          reason: UI.tableText(hold.reason),
          owner: UI.tableText(owner), nextStep: UI.tableText(nextStep),
          actions: this.holdReviewLink(hold) || (first ? `<button type="button" class="btn btn-sm" data-row-open data-hold-kind="${first[0]}">${first[1]}</button>` : ""),
        } };
      }),
    }) + this.limitNote(rows) + "</div>";
  },

  wireHolds(rows) {
    const host = document.querySelector("[data-hold-list]");
    const open = (key) => {
      const hold = rows.find((entry) => String(entry.id) === key);
      if (hold) window.location.hash = this.holdHref(hold);  // a hold opens as its full page, where it is decided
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

  /** Every screen that offers a hold opens its full page; the decision is taken there. */
  previewHold(host, hold) {
    window.location.hash = this.holdHref(hold);
  },

  holdsHref() {
    return Nav.visible?.some((area) => area.key === "quality-inspection" && area.tabs.some((tab) => tab.key === "holds"))
      ? "#/quality-inspection/holds" : "#/returns?tab=holds";
  },

  /** The hold's own page. */
  holdHref(hold) {
    const base = this.holdsHref().split("?")[0];
    return `${base}?view=holds&hold=${encodeURIComponent(hold.id)}`;
  },

  holdRecord(hold) {
    const receipt = hold.gr_no ? UI.documentNumber(hold.gr_no, {
      href: Auth.can("grn.create", "po.create", "grn.inspect") ? "#/receiving/" + encodeURIComponent(hold.gr_no) : "",
    }) : "";
    return {
      title: hold.item_name, number: hold.item_code, status: ReceivingView.qualityPill(hold.quality),
      ...this.holdHandoff(hold),
      href: this.holdHref(hold),
      facets: [["Location", this.esc(this.place(hold.location_code, hold.location_name))], ["Receipt", receipt]],
      items: this.holdFacts(hold),
      activity: [{ title: "Stock held", detail: hold.reason, date: hold.held_at }],
    };
  },

  holdHandoff(hold) {
    const owner = hold.owner || (hold.source === "excess" ? "Buyer" : "Quality / Stores");
    const nextStep = hold.source === "receipt" ? "Inspect the receipt"
      : hold.source === "excess" ? "Decide whether to accept or return the excess goods"
      : hold.quality === "quarantine" ? "Release the stock or block it" : "Review for return or scrap";
    return { owner, nextStep };
  },

  holdFacts(hold) {
    return UI.statStrip([{ label: "Held initially", value: Master.qty(hold.qty, hold.uom) },
      { label: "Still held", value: Master.qty(hold.left_qty, hold.uom) }], "Held quantity") +
      UI.facts([["Reason", this.esc(hold.reason)], ["Reference", UI.documentText(hold.reference || "—")],
        ["Receipt line", hold.gr_line_no == null ? "" : this.esc(hold.gr_line_no)]]);
  },

  holdReviewLink(hold) {
    if (hold.source === "receipt" && hold.gr_no && Auth.can("grn.inspect")) {
      return `<a class="btn btn-sm" href="#/quality-inspection/pending/${encodeURIComponent(hold.gr_no)}">Review inspection</a>`;
    }
    if (hold.source === "excess" && Auth.can("po.create")) {
      return `<a class="btn btn-sm" href="${this.holdHref(hold)}">Review excess goods</a>`;
    }
    return "";
  },

  holdChoices(hold) {
    if (["receipt", "excess"].includes(hold.source)) return [];
    const mayQuality = Auth.can("stock.quality");
    const blocked = hold.quality === "blocked";
    return [
      mayQuality && ["usable", blocked ? "Accept anyway" : "Release"],
      mayQuality && !blocked && ["blocked", "Block"],
      blocked && Auth.can("grn.create") && ["return", "Return to supplier"],
      blocked && mayQuality && ["scrap", "Scrap"],
    ].filter(Boolean);
  },

  holdAction(hold, preferred, onUpdate) {
    const box = document.getElementById("holdAction");
    if (!box) return;
    const actions = this.holdChoices(hold).filter(([key]) => preferred !== "return" || key === "return");
    if (!actions.length) {
      box.innerHTML = UI.decisionBar({
        note: this.holdRecord(hold).nextStep,
        actions: "", label: "Quality hold action",
      });
      return;
    }
    const mayReturn = actions.some(([key]) => key === "return");
    const references = mayReturn && !hold.gr_no ? hold.source === "import"
      ? '<label class="field">Supplier code<input id="holdSupplier" autocomplete="off"></label>'
      : '<label class="field">Receipt number<input id="holdGr" autocomplete="off"></label><label class="field">Receipt line<input id="holdLine" type="number" min="1"></label>'
      : "";
    box.innerHTML = UI.decisionBar({
      note: `You decide this hold: ${this.esc(hold.item_name)} · ${this.esc(formatQty(hold.left_qty))} left · ${this.esc(ReceivingView.QUALITY[hold.quality] || hold.quality)}`,
      fields: `<label class="field">Quantity<input id="holdQty" inputmode="decimal" value="${this.esc(formatQty(hold.left_qty))}"></label>
        <label class="field">Reason<input id="holdReason" autocomplete="off"></label>${references}`,
      actions: actions.map(([key, label], index) => `<button type="button" class="btn${key === "scrap" ? " btn-danger" : index === 0 ? " btn-primary" : ""}"
        data-hold-action="${key}">${label}</button>`).join(""),
      label: `Action for hold ${hold.id}`,
    });
    if (preferred) box.querySelector("#holdQty").focus();
    const act = async (kind) => {
      const qty = document.getElementById("holdQty").value;
      const reason = document.getElementById("holdReason").value.trim();
      if (!qty || Number(qty) <= 0 || !reason) {
        this.note(box, "holdActionNote", "Enter a quantity and a reason.");
        return;
      }
      const words = { return: "Draft a return to the supplier of", scrap: "Scrap", usable: "Release to usable stock", blocked: "Move to blocked stock" }[kind];
      if (!await UI.confirmAction({
        title: { return: "Draft a return?", scrap: "Scrap held stock?", usable: "Release held stock?", blocked: "Block held stock?" }[kind],
        message: `${words} ${formatQty(qty)} of ${hold.item_name}?`,
        danger: kind === "scrap" || kind === "blocked",
      })) return;
      this.note(box, "holdActionNote", "");
      const buttons = [...box.querySelectorAll("[data-hold-action]")];
      buttons.forEach((button) => { button.disabled = true; });
      let result;
      try {
        if (kind === "return") {
          result = await API.postJSON("/api/returns", {
            reason,
            lines: [{
              hold_id: Number(hold.id), qty,
              gr_no: box.querySelector("#holdGr")?.value,
              po_line_no: box.querySelector("#holdLine")?.value,
              supplier_code: box.querySelector("#holdSupplier")?.value,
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
      const number = result.data.return_no;
      UI.actionToast({ number, outcome: { return: "drafted", scrap: "Stock scrapped", usable: "Stock released", blocked: "Stock blocked" }[kind],
        next: { message: number ? "Stores to dispatch" : "Inventory updated" },
        href: number ? "#/returns/" + encodeURIComponent(number) : this.holdHref(hold) });
      const panel = box.closest("dialog");
      if (panel) UI.moveToasts(panel);
      if (onUpdate) {
        await onUpdate();
      } else if (Router.context?.params?.view === "holds") {
        const current = await this.load("/api/inventory/holds", "Held stock");
        if (!box.isConnected) return;
        const latest = current.rows?.holds.find((entry) => String(entry.id) === String(hold.id));
        if (latest) {
          await this.render(document.getElementById("appContent"), Router.context.params);
          const action = document.getElementById("holdAction");
          if (action) this.note(action, "holdActionNote", number ? "Return drafted. Stores will dispatch it." : "Hold decision recorded.");
        }
        else {
          box.innerHTML = UI.callout(current.reason ? "warning" : "success", current.reason ? "Hold decision recorded" : "Hold closed",
            this.esc(current.reason || `${
            { return: "A return to the supplier was drafted", scrap: "The stock was scrapped", usable: "The stock was released to usable stock",
              blocked: "The stock was moved to blocked stock" }[kind]}: ${formatQty(qty)} of ${hold.item_name}.`) +
            (number ? ` ${UI.documentNumber(number, { href: "#/returns/" + encodeURIComponent(number) })}` : ""));
        }
      } else await this.refresh("holds");
    };
    box.querySelectorAll("[data-hold-action]").forEach((button) => {
      button.onclick = () => act(button.dataset.holdAction);
    });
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
          po: UI.documentNumber(row.po_no, { href: ReceivingView.orderHref(row.po_no) }),
          grn: UI.documentNumber(row.gr_no, { href: Auth.can("grn.create", "po.create", "grn.inspect") ?
            "#/receiving/" + encodeURIComponent(row.gr_no) : "" }),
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
        status: statusBadge(row.status), owner: "Buyer", nextStep: "Accept by revision or return",
        href: Auth.can("grn.create", "po.create", "grn.inspect") ? "#/receiving/" + encodeURIComponent(row.gr_no) : "",
        facets: [["Supplier", this.esc(row.supplier)], ["Purchase order", UI.documentNumber(row.po_no)],
          ["Receipt", UI.documentNumber(row.gr_no)]],
        items: UI.facts([["Item", this.esc(row.item)], ["Excess quantity", Master.qty(row.qty, row.uom)]]),
        activity: [{ title: "Excess goods held", date: row.created_at }],
        footer: '<div id="excessAction"></div>',
      }, { opener });
      this.excessAction(row);
    } });
  },

  excessAction(row, onSaved) {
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
          this.note(box, "excessNote", "Enter a reason for the decision.");
          return;
        }
        const accept = button.dataset.excessAct === "accept";
        const what = `${formatQty(row.qty)} ${UI.unit(row.uom)} of ${row.item}`;
        if (!await UI.confirmAction({
          title: accept ? "Propose an order revision?" : "Draft a return?",
          message: accept ? `Revise ${row.po_no} to take ${what}? The revision goes for approval.` : `Send ${what} back to ${row.supplier} as a draft return?`,
          confirmLabel: accept ? "Propose revision" : "Draft return",
        })) return;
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
        UI.actionToast({ number: accept ? row.po_no : result.data.return_no, outcome: accept ? "revision proposed" : "drafted",
          next: { message: accept ? "Waiting for approval" : "Stores to dispatch",
            next_owner: accept ? UI.person(result.data.approver, result.data.approver_name, "the approver") : "" },
          href: accept ? ReceivingView.orderHref(row.po_no) : "#/returns/" + encodeURIComponent(result.data.return_no) });
        const panel = box.closest("dialog");
        if (panel) UI.moveToasts(panel);
        if (onSaved && box.isConnected) onSaved(result.data, accept);
        else if (!onSaved) this.refresh("excess");
      });
    });
  },

  wireReturns(host, result, claims) {
    const rows = result.rows || [];
    const byNo = new Map(rows.map((row) => [row.no, row]));
    const credits = new Map();
    for (const claim of claims) {
      if (!credits.has(claim.return_no)) credits.set(claim.return_no, []);
      credits.get(claim.return_no).push(claim);
    }
    const creditPending = (row) => credits.get(row.no)?.some((claim) => ["open", "pending"].includes(claim.status));
    const filters = [
      ["open", "Open", (row) => row.status === "draft" || creditPending(row)],
      ["credit", "Credit pending", creditPending],
      ["closed", "Closed", (row) => row.status === "dispatched" && credits.get(row.no)?.every((claim) => claim.status === "settled")],
      ["all", "All", () => true], ["draft", "To dispatch", (row) => row.status === "draft"],
      ["dispatched", "Dispatched", (row) => row.status === "dispatched"], ["cancelled", "Cancelled", (row) => row.status === "cancelled"],
    ];
    host.innerHTML = `<div class="filter-bar c3-worklist-filters">${UI.filterChips({ label: "Return status", items: filters.map(([key, label, matches]) => ({
      key, label, count: rows.filter(matches).length, active: key === "all",
    })) })}${Auth.can("grn.create") ? '<button type="button" class="btn btn-primary" data-new-return>New return</button>' : ""}</div>` +
      this.returnsPanel(rows, result.reason, credits) + this.limitNote(rows);
    host.querySelector("[data-new-return]")?.addEventListener("click", ({ currentTarget }) => this.newReturn(host, currentTarget));
    let active = "all";
    const draw = () => {
      const matches = filters.find(([key]) => key === active)[2];
      host.querySelectorAll("[data-suite-table] tbody tr[data-row-key]").forEach((tr) => {
        const row = byNo.get(tr.dataset.rowKey);
        if (row) tr.hidden = !matches(row);
      });
      table.refresh();
    };
    const table = UI.bindTable(host, { onOpen: (no, opener) => {
      const row = byNo.get(no);
      this.previewReturn(host, row, opener, (detail) => {
        Object.assign(row, { status: detail.status, dispatched_on: detail.dispatched_on });
        for (const [key, , matches] of filters) host.querySelector(`[data-filter-key="${key}"] span`).textContent = rows.filter(matches).length;
        draw();
      });
    } });
    UI.bindFilterChips(host, (key) => { active = key; draw(); });
  },

  newReturn(host, opener) {
    const eligible = this.holdsRows.filter((hold) => this.holdChoices(hold).some(([key]) => key === "return"));
    const panel = UI.openPreview(host, {
      id: "new-return-preview", title: "New return",
      body: eligible.length ? `<label class="field">Blocked stock<select data-return-hold>
        <option value="">Choose a hold</option>${eligible.map((hold) => `<option value="${this.esc(hold.id)}">
          ${this.esc(hold.item_name)} · ${this.esc(this.place(hold.location_code, hold.location_name))}</option>`).join("")}
        </select></label><div id="holdAction"></div>` : UI.recordEmpty("No data yet. Returns start from blocked stock."),
    }, { opener });
    panel.querySelector("[data-return-hold]")?.addEventListener("change", ({ target }) => {
      const hold = eligible.find((entry) => String(entry.id) === target.value);
      if (hold) this.holdAction(hold, "return", () => this.refresh("returns"));
      else panel.querySelector("#holdAction").replaceChildren();
    });
  },

  returnsPanel(rows, reason, credits) {
    return UI.dataTable({
      label: "Supplier returns", open: true, empty: reason || (rows.length ? "No matching supplier returns" : "No supplier returns"),
      columns: [
        { key: "no", label: "Return and supplier" }, { key: "qty", label: "Quantity", numeric: true },
        { key: "amount", label: "Amount", numeric: true, sort: false },
        { key: "status", label: "Status" }, { key: "dispatched_on", label: "Dispatched" },
      ],
      rows: rows.map((row) => ({
        key: row.no, values: row,
        cells: { no: `<strong>${this.esc(row.supplier)}</strong><div>${this.documentNo("Open return " + row.no, row.no)}</div>` +
            UI.tableText(row.reason, "cell-muted"), qty: Master.qty(row.qty),
          amount: credits.get(row.no)?.map((claim) => `<div title="Recovery claim before GST">${UI.wholeMoney(claim.taxable)}</div>`).join("")
            || UI.tableText("No data yet", "cell-muted"),
          status: statusBadge(row.status), dispatched_on: UI.date(row.dispatched_on) },
      })),
    });
  },

  claimsPanel(result) {
    const rows = result.rows || [];
    const money = ["taxable", "igst", "cgst", "sgst", "total"];
    return '<div data-recovery-claims>' + UI.dataTable({
      label: "Recovery claims", open: true, empty: result.reason || "No recovery claims",
      columns: [
        { key: "no", label: "Claim" }, { key: "supplier", label: "Supplier" }, { key: "po_no", label: "Order" },
        { key: "qty", label: "Quantity", numeric: true },
        ...money.map((key) => ({ key, label: key === "taxable" || key === "total" ? key[0].toUpperCase() + key.slice(1) : key.toUpperCase(), numeric: true })),
        { key: "status", label: "Status" },
      ],
      rows: rows.map((row) => ({
        key: row.no, values: row,
        cells: { no: UI.recordButton(row.no) + " " + UI.documentNumber(row.return_no, {
            href: Auth.can("grn.create", "po.create", "grn.inspect", "stock.quality") ? "#/returns/" + encodeURIComponent(row.return_no) : "",
          }), supplier: UI.tableText(row.supplier),
          po_no: UI.documentNumber(row.po_no, { href: ReceivingView.orderHref(row.po_no) }),
          qty: this.esc(formatQty(row.qty)), status: statusBadge(row.status) + UI.tableText(row.debit_note_no, "cell-muted doc-no"),
          ...Object.fromEntries(money.map((key) => [key, Master.money(row[key], key === "total")])) },
      })),
    }) + this.limitNote(rows) + "</div>";
  },

  claimRecord(claim) {
    const returnHref = claim.return_no && Auth.can("grn.create", "po.create", "grn.inspect") ?
      "#/returns/" + encodeURIComponent(claim.return_no) : "";
    return {
      title: claim.supplier || "Recovery claim", number: claim.no, status: statusBadge(claim.status),
      amount: claim.total == null ? "" : Master.money(claim.total, true),
      owner: ["open", "pending"].includes(claim.status) ? "Accounts payable" : "",
      facets: [["Supplier return", UI.documentNumber(claim.return_no, { href: returnHref })],
        ["Purchase order", UI.documentNumber(claim.po_no, { href: ReceivingView.orderHref(claim.po_no) })]],
      items: UI.facts([["Quantity", Master.qty(claim.qty)], ["Taxable value", Master.money(claim.taxable, true)],
        ["IGST", Master.money(claim.igst, true)], ["CGST", Master.money(claim.cgst, true)], ["SGST", Master.money(claim.sgst, true)]]),
      activity: claim.debit_note_no ? [{ title: "Debit note assigned", detail: claim.debit_note_no }] : [],
      href: "#/returns?claim=" + encodeURIComponent(claim.no),
      footer: returnHref ? `<a class="btn" href="${returnHref}">Open supplier return</a>` : "",
    };
  },

  async previewReturn(host, row, opener, onUpdate) {
    const options = {
      id: "return-preview", title: row.supplier || "Supplier return", number: row.no,
      status: statusBadge(row.status), href: "#/returns/" + encodeURIComponent(row.no),
    };
    const panel = UI.openPreview(host, { ...options, items: UI.skeletonRows(3, "Loading return") }, { opener });
    const refresh = async (updated = false) => {
      try {
        const detail = await API.getJSON("/api/returns/" + encodeURIComponent(row.no));
        if (!panel.isConnected) return;
        UI.refreshPanel(panel, { ...options, ...this.returnHeader(detail),
          items: this.returnItems(detail), activity: this.returnActivity(detail),
          body: '<div id="returnNote" class="field-error" role="alert"></div>',
          footer: this.detailDecisionBar(detail) + '<div id="returnDispatchConfirm" hidden></div>',
        });
        this.wireDetail(detail, panel, () => refresh(true));
        if (updated) {
          onUpdate?.(detail);
          const tr = host.querySelector('[data-row-key="' + CSS.escape(row.no) + '"]');
          const status = tr?.querySelector('[data-column="status"]');
          const dispatched = tr?.querySelector('[data-column="dispatched_on"]');
          if (status) { status.innerHTML = statusBadge(detail.status); status.dataset.value = detail.status; }
          if (dispatched) { dispatched.innerHTML = UI.date(detail.dispatched_on); dispatched.dataset.value = detail.dispatched_on || ""; }
        }
      } catch (error) {
        if (panel.isConnected) panel.querySelector(".suite-side-body").innerHTML = error.status === 403
          ? UI.noAccess({ what: "this return" }) : UI.errorState({ title: "Return unavailable", text: error.detail });
      }
    };
    await refresh();
  },

  returnHeader(detail) {
    const awaitingReplacement = detail.status === "dispatched" && detail.lines.some((line) => line.po_no && !line.outcome);
    return {
      title: detail.supplier || "Supplier return", number: detail.no, status: statusBadge(detail.status),
      owner: detail.status === "draft" ? "Store team" : awaitingReplacement ? "Buyer" : "",
      nextStep: detail.status === "draft" ? "Dispatch return" : awaitingReplacement ? "Decide replacement" : "Complete",
      facets: [["Location", this.esc(this.place(detail.location, detail.location_name))], ["Reason", this.esc(detail.reason)],
        ["Dispatch reference", this.esc(detail.challan || "")], ["Vehicle", this.esc(detail.vehicle || "")]],
    };
  },

  returnActivity(detail) {
    return [
      { title: "Return created", date: detail.created_at, detail: UI.person(detail.created_by, detail.created_by_name) },
      ...(detail.dispatched_on ? [{ title: "Return dispatched", date: detail.dispatched_on,
        detail: UI.person(detail.dispatched_by, detail.dispatched_by_name) }] : []),
      ...(detail.status === "cancelled" ? [{ title: "Draft cancelled" }] : []),
    ];
  },

  returnItems(detail) {
    return detail.lines.length ? `<div class="table-wrap"><table class="data-table">
      <thead><tr><th>Item</th><th class="num">Quantity</th><th>Quality</th><th>Receipt / order</th><th>Lot / serials</th><th>Outcome</th><th>Claim</th></tr></thead>
      <tbody>${detail.lines.map((line) => this.detailLine(detail, line)).join("")}</tbody></table></div><div data-return-item></div>` :
      UI.recordEmpty("No items recorded.");
  },

  async renderDetail(container, id) {
    container.innerHTML = `<div class="page-header">${Master.recordBack(this.returnsListHref(), "Supplier returns")}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>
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
      container.innerHTML = `<div class="page-header">${Master.recordBack(this.returnsListHref(), "Supplier returns")}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>${error && error.status === 403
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
    const actions = this.detailDecisionBar(detail);
      return `<div class="page-header">${Master.recordBack(this.returnsListHref(), "Supplier returns")}</div>
      ${UI.objectHeader({ ...this.returnHeader(detail), actions: this.returnActionLabel(detail) ? `<button type="button" class="btn btn-primary" data-return-action>${this.returnActionLabel(detail)}</button>` : "" })}
      <div class="doc-layout"><div class="doc-main">
        <div id="returnActions">${actions}</div>
        <div id="returnDispatchConfirm" hidden></div>
        <div id="returnNote" class="field-error" role="alert"></div>
        ${UI.card({ title: "Items", body: this.returnItems(detail) })}
      </div><aside class="doc-side">${UI.card({ title: "Activity", body: UI.timeline(this.returnActivity(detail)) })}
        <details class="card"><summary class="card-head">Return details</summary><div class="card-body">${UI.facts(facts)}</div></details>
      </aside></div>`;
  },

  detailLine(detail, line) {
    const pending = detail.status === "dispatched" && line.po_no && !line.outcome;
    const outcome = pending && Auth.can("po.create")
      ? `<select class="return-outcome" data-line="${this.esc(line.line_no)}"><option value="">Choose</option><option value="replace">Replace</option><option value="no_replacement">No replacement</option></select>`
      : pending
        ? `<div class="cell-muted text-xs">Only a buyer records the replacement</div>`
        : this.esc(line.outcome ? line.outcome.replace(/_/g, " ") : "not decided");
    const lot = line.lot ? `${this.esc(line.lot.batch_no)}${line.lot.expiry_date ? ` · expires ${UI.date(line.lot.expiry_date)}` : ""}<div class="cell-muted">${this.esc(line.lot.status)} · ${this.esc(formatQty(line.lot.on_hand))} ${this.esc(UI.unit(line.lot.uom))} usable</div>` : "No batch recorded";
    return `<tr data-return-line="${this.esc(line.line_no)}"><td>${UI.recordButton(line.name, line.item_code)}</td>
      <td>${this.esc(formatQty(line.qty))} ${this.esc(UI.unit(line.uom))}${line.counted ? `<div class="cell-muted">counted return</div>` : ""}</td><td>${this.esc(line.quality)}</td>
      <td>${line.gr_no ? UI.documentNumber(line.gr_no, { href: Auth.can("grn.create", "po.create", "grn.inspect") ? "#/receiving/" + encodeURIComponent(line.gr_no) : "" }) : UI.documentText(line.unordered_no || "Manual hold")}${line.po_no ? `<div>${UI.documentNumber(line.po_no, { href: ReceivingView.orderHref(line.po_no) })} line ${this.esc(line.po_line_no)}</div>` : ""}</td>
      <td>${lot}${line.serials.length ? `<div class="cell-muted">${line.serials.map(this.esc).join(", ")}</div>` : ""}</td><td>${outcome}</td><td>${line.claim_no ? `${UI.documentNumber(line.claim_no)}` : "—"}</td></tr>`;
  },

  returnActionLabel(detail) {
    if (detail.status === "draft" && Auth.can("grn.create")) return "Prepare dispatch";
    if (detail.status === "dispatched" && Auth.can("po.create") && detail.lines.some((line) => line.po_no && !line.outcome)) {
      return "Decide replacement";
    }
    return "";
  },

  detailDecisionBar(detail) {
    if (detail.status === "draft") {
      if (Auth.can("grn.create")) {
        return UI.decisionBar({
          note: "You dispatch this draft after checking what goes back. Dispatching removes the held quantity; a counted return may raise a recovery claim.",
          fields: `<label class="field">Return challan number<input id="returnChallan" autocomplete="off"></label>
            <label class="field">Vehicle number<input id="returnVehicle" autocomplete="off"></label>
            <label id="returnCancelField" class="field" hidden>Cancellation reason<input id="returnCancelReason" autocomplete="off"></label>`,
          actions: `<button type="button" class="btn btn-primary" id="returnDispatch">Dispatch return</button>
            <button type="button" class="btn btn-danger" id="returnCancel">Cancel draft</button>`,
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

  wireDetail(detail, root = document.getElementById("appContent"), refresh = () => this.renderDetail(root, detail.no)) {
    const field = (id) => root.querySelector("#" + id);
    root.querySelectorAll("[data-return-line] [data-row-open]").forEach((button) => {
      button.onclick = () => {
        const line = detail.lines.find((entry) => String(entry.line_no) === button.closest("tr").dataset.returnLine);
        root.querySelector("[data-return-item]").innerHTML = UI.formSection(line.name, UI.facts([
          ["Quantity to return", Master.qty(line.qty, line.uom)], ["Quality", ReceivingView.qualityPill(line.quality)],
          ["Goods receipt", UI.documentNumber(line.gr_no || "—")], ["Purchase order", UI.documentNumber(line.po_no || "—")],
          ["Serial numbers", this.esc(line.serials.join(", ") || "—")], ["Batch", this.esc(line.lot?.batch_no || "—")],
        ]));
      };
    });
    root.querySelector("[data-return-action]")?.addEventListener("click", () => {
      field("returnActions").scrollIntoView({ block: "nearest" });
      field("returnActions").querySelector("input, button")?.focus();
    });
    const dispatch = field("returnDispatch");
    if (dispatch) {
      dispatch.addEventListener("click", () => this.reviewDispatch(detail, root, refresh));
    }
    const cancel = field("returnCancel");
    if (cancel) {
      cancel.addEventListener("click", async () => {
        const input = field("returnCancelReason");
        if (field("returnCancelField").hidden) {
          field("returnCancelField").hidden = false;
          input.focus();
          return;
        }
        const reason = input.value.trim();
        if (!reason) {
          field("returnNote").textContent = "Enter a cancellation reason.";
          return;
        }
        if (!await UI.confirmAction({
          title: `Cancel draft return ${detail.no}?`, message: "The goods stay held.", confirmLabel: "Cancel return", danger: true,
        })) return;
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
          field("returnNote").textContent = result.data.detail || "The draft was not cancelled.";
          return;
        }
        UI.actionToast({ number: detail.no, outcome: "draft cancelled",
          next: { message: "Goods remain in held stock" }, href: "#/returns/" + encodeURIComponent(detail.no) });
        await refresh();
      });
    }
    const outcome = field("returnOutcome");
    if (outcome) {
      outcome.addEventListener("click", async () => {
        const lines = {};
        root.querySelectorAll(".return-outcome").forEach((select) => {
          if (select.value) lines[select.dataset.line] = select.value;
        });
        if (!Object.keys(lines).length) {
          field("returnNote").textContent = "Choose replace or no replacement for at least one line.";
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
          field("returnNote").textContent = result.data.detail || "The replacement decision was not saved.";
          return;
        }
        this.returnToast(detail, "replacement decision saved", result.data.claims);
        await refresh();
      });
    }
  },

  /** Dispatch is a one-way step: read back what goes out before the API moves the stock. */
  reviewDispatch(detail, root, refresh) {
    const field = (id) => root.querySelector("#" + id);
    const challan = field("returnChallan").value.trim();
    const vehicle = field("returnVehicle").value.trim();
    const note = field("returnNote");
    if (!challan || !vehicle) {
      note.textContent = "A return challan and vehicle are needed.";
      return;
    }
    note.textContent = "";
    const box = field("returnDispatchConfirm");
    const first = field("returnDispatch").closest(".decision-bar");
    first.hidden = true; // the check below takes its place, so the page shows one decision bar
    box.hidden = false;
    const lines = detail.lines.map((line) => `<div>${this.esc(line.name)}: <strong>${formatQty(line.qty)} ${this.esc(UI.unit(line.uom))}</strong>${line.counted ? " · counted return" : ""}</div>`).join("");
    box.innerHTML = UI.callout("warning", `Check dispatch of ${detail.no}`, `<div>${plural(detail.lines.length, "line", "lines")} go back to ${this.esc(detail.supplier)}.</div>
      <details><summary>Stock and claim effects</summary><div>The held quantity is removed and a counted return may raise a claim.</div></details>${lines}`)
      + UI.decisionBar({
        note: `Challan ${this.esc(challan)} · vehicle ${this.esc(vehicle)}. Nothing is dispatched until you confirm.`,
        actions: `<button type="button" class="btn" id="returnDispatchBack">Back to the draft</button>
          <button type="button" class="btn btn-primary" id="returnDispatchGo"><i class="ti ti-send" aria-hidden="true"></i>Dispatch return</button>`,
        label: `Confirm dispatch of ${detail.no}`,
      });
    field("returnDispatchBack").addEventListener("click", () => { box.hidden = true; box.innerHTML = ""; first.hidden = false; });
    field("returnDispatchGo").addEventListener("click", () => this.dispatch(detail, challan, vehicle, root, refresh));
    box.scrollIntoView({ behavior: "smooth", block: "nearest" });
  },

  async dispatch(detail, challan, vehicle, root, refresh) {
    const field = (id) => root.querySelector("#" + id);
    const button = field("returnDispatchGo");
    if (!button) return;
    button.disabled = true;
    const opener = field("returnDispatch");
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
      field("returnNote").textContent = result.data.detail || "The return was not dispatched.";
      return;
    }
    this.returnToast(detail, "dispatched", result.data.claims);
    await refresh();
  },

  returnToast(detail, outcome, claims = []) {
    const needsBuyer = outcome === "dispatched" && detail.lines.some((line) => line.po_no && !line.outcome);
    UI.actionToast({ number: detail.no, outcome,
      next: { message: needsBuyer ? "Buyer to decide replacement" : "Supplier return updated",
        documents: claims.map((no) => ({ no })) },
      href: "#/returns/" + encodeURIComponent(detail.no),
    });
  },
};
