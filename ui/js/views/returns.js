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

  RETURN_STATUS: { draft: "To dispatch", dispatched: "Dispatched", cancelled: "Cancelled" },

  /** A return's status in words; a chip only for the store, who must dispatch a draft. */
  returnStatus(row) {
    return OpsKit.status(this.RETURN_STATUS[row.status] || UI.sentenceCase(String(row.status || "").replace(/_/g, " ")),
      { act: row.status === "draft" && Auth.can("grn.create"), tone: "waiting" });
  },

  /** A return's status in its page header: always the pill. */
  returnHeaderStatus(detail) {
    const tone = { draft: "waiting", dispatched: "sent", cancelled: "draft" }[detail.status] || "draft";
    return OpsKit.headerStatus(this.RETURN_STATUS[detail.status] || UI.sentenceCase(String(detail.status || "").replace(/_/g, " ")), tone);
  },

  /** The words of a return line's replacement decision. */
  OUTCOME: { replace: "Replace", no_replacement: "No replacement" },

  /** The one button of a return row: Review where this person dispatches or decides, else View. */
  returnStep(row, href = "") {
    const verb = row.status === "draft" && Auth.can("grn.create") ? "Review" : "View";
    return href ? UI.nextStep(verb, { href }) : UI.nextStep(verb, { data: { rowOpen: "" } });
  },

  /** The day of a stored time, "23 Dec" in the company's zone. */
  day(value) {
    return value ? UI.listDate(value) : "—";
  },

  documentNo(label, code) {
    return `<button type="button" class="suite-record doc-no" data-row-open title="${this.esc(label)}">${UI.documentNumber(code)}</button>`;
  },

  async render(container, params) {
    if (params?.id) return this.renderDetail(container, params.id);
    if (Router.context?.menu?.key === "goods-receipt") return this.renderReceiptReturns(container);
    const queue = Router.context?.tab?.key;
    const onHold = queue === "holds" && Router.context?.menu?.key === "quality-inspection";
    const title = onHold ? "On hold" : queue === "holds" ? "Stock on hold" : queue === "returns" ? "Returns to supplier" : "Stock on hold and returns to supplier";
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
      seeHolds ? this.load("/api/inventory/holds", "Stock on hold") : withheld("Stock on hold"),
      this.load("/api/receipt-excess?open=true", "Extra goods"),
      this.load("/api/returns", "Returns to supplier"),
      seeClaims ? this.load("/api/recovery-claims", "Claims on the supplier") : withheld("Claims on the supplier"),
      Master.placeNames(),
    ]);
    if (!body.isConnected) return;
    this.places = places;
    const allHolds = (holds.rows && holds.rows.holds) || []; // /api/inventory/holds wraps the rows in { holds }
    this.holdsRows = allHolds.filter((row) => row.source !== "receipt");
    this.waitingInspection = allHolds.length - this.holdsRows.length;
    this.excessRows = (excess.rows || []).filter((row) => row.status === "waiting");
    const holdRecord = params?.view === "holds" && allHolds.find((row) => String(row.id) === params.hold);
    if (params?.view === "holds") {
      // A hold's own page is a record page: its header replaces the list's title
      OpsKit.loadStyles();
      container.querySelector(".page-header")?.remove();
      body.classList.add("ops-record");
    }
    if (params?.view === "holds" && !holdRecord) {
      body.innerHTML = Master.recordBack(this.holdsHref(), "On hold") +
        UI.recordEmpty(holds.reason || "This hold is closed or unavailable.");
      return;
    }
    if (holdRecord) {
      const excessLot = this.excessRows.find((row) => String(row.hold_id) === String(holdRecord.id));
      // who received and who inspected the goods are on the receipt (the hold only has its number)
      const receipt = holdRecord.gr_no ? await API.getJSON(`/api/receipts/${encodeURIComponent(holdRecord.gr_no)}`).catch(() => null) : null;
      if (!body.isConnected) return;
      body.innerHTML = Master.recordBack(this.holdsHref(), "On hold") + this.holdHeader(holdRecord, receipt) + UI.tabs("holdRecord", [
        { key: "details", label: "Decision", html: `<div id="holdAction"></div><div id="excessAction"></div>` },
        { key: "history", label: "History", html: DocTimeline.table(this.holdEvents(holdRecord), "Nothing has happened yet.", String(holdRecord.id)) },
      ], "details");
      body.querySelector("h1")?.setAttribute("data-fixed-title", ""); // the menu tab must not rename the hold's own title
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
      body.innerHTML = UI.backLink("#/returns?tab=claims", "Claims on the supplier");
      if (!claim) {
        body.innerHTML += UI.recordEmpty(claims.reason || "Claim unavailable.");
        return;
      }
      body.innerHTML += this.claimHeader(claim) + UI.tabs("claimRecord", [
        { key: "details", label: "Details", html: UI.card({ body: this.claimRecord(claim).items }) },
        { key: "history", label: "History", html: DocTimeline.table(this.claimEvents(claim), "Nothing has happened yet.", claim.no) },
      ], "details");
      return;
    }
    if (onHold) {
      body.innerHTML = this.holdsPanel(holds);
      this.wireHolds(this.holdsRows);
      return;
    }
    const tabs = [
      { key: "holds", label: "Stock on hold", count: this.holdsRows.length, html: this.holdsPanel(holds) },
      { key: "excess", label: "Extra goods", count: this.excessRows.length, hot: !!this.excessRows.length, html: this.excessPanel(excess) },
      { key: "returns", label: "Returns to supplier", count: returns.rows ? returns.rows.length : 0,
        html: '<div data-supplier-returns></div>', },
      ...(seeClaims ? [{ key: "claims", label: "Claims on the supplier", count: claims.rows?.length || 0, html: this.claimsPanel(claims) }] : []),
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
    container.innerHTML = `<div class="page-header page-header-row"><h1>Returns to supplier</h1></div>
      <div class="receipt-compact-table" data-receipt-returns>${UI.loadingState(4, "Loading supplier returns…")}</div>`;
    const host = container.querySelector("[data-receipt-returns]");
    let rows;
    try {
      rows = await API.getJSON("/api/returns");
    } catch (error) {
      if (host.isConnected) host.innerHTML = error.status === 403 ? UI.noAccess({ what: "supplier returns", error }) :
        UI.errorState({ title: "Supplier returns could not load", text: OpsKit.errorText(error, "Reload to try again.") });
      return;
    }
    if (!host.isConnected) return;
    host.innerHTML = UI.dataTable({
      label: "Supplier returns", worklist: true, empty: "No returns to supplier",
      columns: [
        { key: "number", label: "Number", type: "doc" }, { key: "item", label: "Item" }, { key: "qty", label: "Qty", type: "qty" },
        { key: "supplier", label: "Supplier", type: "supplier", width: 150 }, { key: "raised", label: "Raised", type: "date" },
        { key: "status", label: "Status", type: "status" }, UI.nextStepColumn(),
      ],
      rows: rows.map((row) => ({
        key: row.no, values: { number: row.no, supplier: row.supplier, raised: row.created_at, status: row.status },
        cells: {
          number: UI.documentNumber(row.no, { href: ReceivingView.returnHref(row.no), showType: false }),
          item: OpsKit.itemText((row.items || []).map((item) => item.name), row.reason || "—"),
          qty: OpsKit.qtyText(row.items), supplier: UI.tableText(row.supplier, "", `${row.supplier || ""}${row.reason ? " · " + row.reason : ""}`),
          raised: this.day(row.created_at), status: this.returnStatus(row),
          actions: this.returnStep(row, ReceivingView.returnHref(row.no)),
        },
      })),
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
      return { reason: OpsKit.errorText(err, `${what} could not load`) };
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
    return '<div data-hold-list>' + UI.dataTable({
      label: "Quality holds", open: true, worklist: true, empty: result.reason || "No stock on hold",
      columns: [
        { key: "receipt", label: "Receipt", type: "doc" }, { key: "item", label: "Item" }, { key: "left", label: "Held", type: "qty" },
        { key: "owner", label: "Owner", type: "person" }, { key: "held_at", label: "Held since", type: "date" },
        { key: "quality", label: "Status", type: "status" }, UI.nextStepColumn(),
      ],
      rows: rows.map((hold) => {
        const { owner, nextStep } = this.holdHandoff(hold);
        const where = this.place(hold.location_code, hold.location_name);
        return { key: hold.id, values: { ...hold, owner, item: hold.item_name, left: hold.left_qty, receipt: hold.gr_no || "" }, cells: {
          receipt: hold.gr_no ? UI.documentNumber(hold.gr_no) : "—",
          item: UI.recordButton(Master.name(hold.item_name, hold.item_code, "Item") + (hold.location_code ? " · " + where : "")),
          quality: this.holdStatus(hold), left: Master.qty(hold.left_qty, hold.uom), held_at: this.day(hold.held_at),
          owner: UI.tableText(owner), actions: this.holdStepButton(hold, `${owner}: ${nextStep}`),
        } };
      }),
    }) + this.limitNote(rows) + "</div>";
  },

  /** What this person can do with a hold: inspect, review the excess, decide, or only view it. */
  holdStep(hold) {
    if (hold.source === "receipt" && hold.gr_no && Auth.can("grn.inspect")) return { verb: "Inspect", href: `#/quality-inspection/pending/${encodeURIComponent(hold.gr_no)}` };
    if (hold.source === "excess" && Auth.can("po.create")) return { verb: "Review", href: this.holdHref(hold) };
    return { verb: this.holdChoices(hold).length ? "Review" : "View" };
  },

  holdStepButton(hold, title) {
    const step = this.holdStep(hold);
    return step.href ? UI.nextStep(step.verb, { href: step.href, title })
      : UI.nextStep(step.verb, { data: { rowOpen: "", holdKind: this.holdChoices(hold)[0]?.[0] || "" }, title });
  },

  /** Quarantine or blocked in words; a chip only when this person can act on the hold. */
  holdStatus(hold) {
    const label = ReceivingView.QUALITY[hold.quality] || String(hold.quality || "").replace(/_/g, " ");
    return OpsKit.status(label, { act: this.holdStep(hold).verb !== "View", tone: hold.quality === "blocked" ? "blocked" : "waiting" });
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
      facets: [["Place", this.esc(this.place(hold.location_code, hold.location_name))], ["Receipt", receipt]],
      items: this.holdFacts(hold),
      activity: [{ title: "Stock held", detail: hold.reason, date: hold.held_at }],
    };
  },

  /** The hold's number as the API gives it; until the series exists, "Hold" and its id. */
  holdNumber(hold) {
    return hold.no || hold.hold_no || `Hold ${hold.id}`;
  },

  /** The hold's title: its number, the item and the quantity still held. */
  holdTitle(hold) {
    return `${hold.item_name} · ${Master.qty(hold.left_qty, hold.uom)}`;
  },

  /** What the receipt line of this hold says: how many came, how many were rejected, by whom and when. */
  holdLine(hold, receipt) {
    return (receipt?.lines || []).find((line) => hold.gr_line_no == null || line.line_no === hold.gr_line_no);
  },

  /**
   * The header of a hold's own page: the number, the item and quantity held, one fact row (receipt, supplier, since when,
   * place, why), and the trail from delivery to outcome. The decision area below is the page's action, so there is no
   * status line: the trail says where it stands and who has it ("With you").
   */
  holdHeader(hold, receipt = null) {
    const { owner, nextStep } = this.holdHandoff(hold);
    const step = this.holdStep(hold);
    const mayDecide = step.verb !== "View";
    const line = this.holdLine(hold, receipt);
    const receiptHref = Auth.can("grn.create", "po.create", "grn.inspect") ? "#/receiving/" + encodeURIComponent(hold.gr_no || "") : "";
    const quality = ReceivingView.QUALITY[hold.quality] || UI.sentenceCase(String(hold.quality || "").replace(/_/g, " "));
    return UI.recordHeader({
      number: this.holdNumber(hold), title: this.holdTitle(hold),
      status: OpsKit.headerStatus("On hold", "held", quality),
      facts: [["From receipt", hold.gr_no ? UI.documentNumber(hold.gr_no, { href: receiptHref }) : ""], ["Supplier", this.esc(hold.supplier || "")],
        ["Held since", hold.held_at ? this.day(hold.held_at) : ""], ["Place", this.esc(this.place(hold.location_code, hold.location_name))],
        ["Reason", this.esc(hold.reason || "")]],
      primary: step.href ? UI.nextStep(step.verb, { href: step.href }) : "",
    }) + OpsKit.trailCard([
      hold.gr_no && { name: "Delivery", done: true, href: receiptHref,
        lines: [receipt?.received_at && UI.listDate(OpsKit.day(receipt.received_at)), receipt?.received_by_name && OpsKit.person(receipt.received_by_name)].filter(Boolean) },
      hold.gr_no && receipt && { name: "Quality", done: true, bad: Number(line?.rejected) > 0,
        lines: [line && Number(line.rejected) > 0 ? { text: this.esc(`${formatQty(line.rejected)} of ${formatQty(line.received)} rejected`), tone: "red" } : "",
          [receipt.inspected_at && UI.listDate(OpsKit.day(receipt.inspected_at)), receipt.inspected_by_name && OpsKit.person(receipt.inspected_by_name)].filter(Boolean).join(" · ")].filter(Boolean) },
      { name: hold.source === "excess" ? "Buyer decision" : "Decision", now: true, title: nextStep,
        lines: [`${Master.qty(hold.left_qty, hold.uom)} to decide`, mayDecide ? OpsKit.withWho(Auth.me?.display_name) : OpsKit.withWho(owner)] },
      { name: "Outcome", lines: ["Return, accept or scrap"] },
    ], { label: "Hold progress" });
  },

  /** The hold's own history (no timeline endpoint yet); switch here when one exists. */
  holdEvents(hold) {
    return [{ at: hold.held_at, who: hold.held_by_name || "—",
      what: ["Stock held", hold.reason].filter(Boolean).join(" · ") }];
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
        this.note(box, "holdActionNote", OpsKit.errorText(result.data, "The quality action was not recorded."));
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
    const mayDecide = Auth.can("po.create");
    return '<div data-excess-list>' + UI.dataTable({
      label: "Extra goods", open: true, worklist: true, empty: result.reason || "No extra goods waiting",
      columns: [
        { key: "po", label: "Order", type: "doc" }, { key: "item", label: "Item" }, { key: "qty", label: "Qty", type: "qty" },
        { key: "supplier", label: "Supplier", type: "supplier", width: 150 }, { key: "status", label: "Status", type: "status" },
        UI.nextStepColumn(),
      ],
      rows: rows.map((row) => ({
        key: row.id, values: { ...row, po: row.po_no, grn: row.gr_no },
        cells: { po: UI.documentNumber(row.po_no, { href: ReceivingView.orderHref(row.po_no) }),
          item: UI.recordButton(row.item), qty: Master.qty(row.qty, row.uom), supplier: UI.tableText(row.supplier),
          status: OpsKit.status("Buyer to decide", { act: mayDecide, tone: "waiting", reason: `Receipt ${row.gr_no}` }),
          actions: UI.nextStep(mayDecide ? "Review" : "View", { data: { rowOpen: "" } }) },
      })),
    }) + this.limitNote(result.rows || []) + "</div>";
  },

  wireExcess(rows) {
    const host = document.querySelector("[data-excess-list]");
    UI.bindTable(host, { onOpen: (key, opener) => {
      const row = rows.find((entry) => String(entry.id) === key);
      UI.openPreview(host, {
        id: "excess-preview", title: row.item, number: row.item_code,
        status: OpsKit.status("Buyer to decide", { act: Auth.can("po.create") }), owner: "Buyer", nextStep: "Accept and revise the order, or return",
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
        note: row ? "A buyer decides these goods." : "",
        label: "Excess decision",
      });
      return;
    }
    box.innerHTML = UI.decisionBar({
      note: `You decide these goods: ${this.esc(formatQty(row.qty))} ${this.esc(UI.unit(row.uom))} of ${this.esc(row.item)} above ${this.esc(row.po_no)}`,
      fields: `<label class="field">Reason<input id="excessReason" autocomplete="off"></label>`,
      actions: `<button type="button" class="btn btn-primary" data-excess-act="accept">Accept and revise order</button><button type="button" class="btn" data-excess-act="return">Return to supplier</button>`,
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
          this.note(box, "excessNote", OpsKit.errorText(result.data, "That decision was refused."));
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
      ["draft", "To dispatch", (row) => row.status === "draft"],
      ["credit", "Credit pending", creditPending],
      ["closed", "Closed", (row) => row.status === "dispatched" && credits.get(row.no)?.every((claim) => claim.status === "settled")],
      ["all", "All", () => true],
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
        </select></label><div id="holdAction"></div>` : UI.recordEmpty("No blocked stock to return."),
    }, { opener });
    panel.querySelector("[data-return-hold]")?.addEventListener("change", ({ target }) => {
      const hold = eligible.find((entry) => String(entry.id) === target.value);
      if (hold) this.holdAction(hold, "return", () => this.refresh("returns"));
      else panel.querySelector("#holdAction").replaceChildren();
    });
  },

  returnsPanel(rows, reason, credits) {
    const money = Auth.can("price.view");
    return UI.dataTable({
      label: "Supplier returns", open: true, worklist: true, empty: reason || (rows.length ? "No matching returns to supplier" : "No returns to supplier"),
      columns: [
        { key: "no", label: "Number", type: "doc" }, { key: "item", label: "Item" }, { key: "qty", label: "Qty", type: "qty" },
        { key: "supplier", label: "Supplier", type: "supplier", width: 150 }, { key: "raised", label: "Raised", type: "date" },
        { key: "status", label: "Status", type: "status" },
        ...(money ? [{ key: "amount", label: "Credit", type: "money" }] : []), UI.nextStepColumn(),
      ],
      rows: rows.map((row) => {
        const claims = credits.get(row.no) || [];
        return { key: row.no, values: { ...row, raised: row.created_at, amount: claims.length === 1 ? claims[0].taxable : "" },
          cells: { no: this.documentNo("Open return " + row.no, row.no),
            item: OpsKit.itemText((row.items || []).map((item) => item.name), row.reason || "—"),
            supplier: UI.tableText(row.supplier, "", `${row.supplier || ""} · ${row.reason || ""}`),
            qty: row.items?.length ? OpsKit.qtyText(row.items) : Master.qty(row.qty), raised: this.day(row.created_at), status: this.returnStatus(row),
            amount: claims.length === 1 ? UI.listMoney(claims[0].taxable) : claims.length ? UI.tableText(plural(claims.length, "claim")) : "—",
            actions: this.returnStep(row) },
        };
      }),
    });
  },

  claimWord(claim) {
    return ["open", "pending"].includes(claim.status) ? "Credit pending" : claim.status === "settled" ? "Settled"
      : UI.sentenceCase(String(claim.status || "").replace(/_/g, " "));
  },

  claimStatus(claim) {
    return OpsKit.status(this.claimWord(claim), { reason: claim.debit_note_no ? "Debit note " + claim.debit_note_no : "" });
  },

  claimsPanel(result) {
    const rows = result.rows || [];
    const money = Auth.can("price.view");
    return '<div data-recovery-claims>' + UI.dataTable({
      label: "Recovery claims", open: true, worklist: true, empty: result.reason || "No claims on the supplier",
      columns: [
        { key: "no", label: "Number", type: "doc" }, { key: "supplier", label: "Supplier" }, { key: "qty", label: "Qty", type: "qty" },
        { key: "status", label: "Status", type: "status" }, ...(money ? [{ key: "total", label: "Value", type: "money" }] : []),
        UI.nextStepColumn(),
      ],
      rows: rows.map((row) => ({
        key: row.no, values: row,
        cells: { no: UI.recordButton(row.no), supplier: UI.tableText(row.supplier, "", `${row.supplier || ""} · ${row.po_no || ""}`),
          qty: this.esc(formatQty(row.qty)), status: this.claimStatus(row), total: UI.listMoney(row.total),
          actions: UI.nextStep(["open", "pending"].includes(row.status) ? "Review" : "View", { data: { rowOpen: "" } }) },
      })),
    }) + this.limitNote(rows) + "</div>";
  },

  /** The header of a claim's own page. */
  claimHeader(claim) {
    const returnHref = claim.return_no && Auth.can("grn.create", "po.create", "grn.inspect") ? "#/returns/" + encodeURIComponent(claim.return_no) : "";
    return UI.recordHeader({
      number: claim.no, title: claim.supplier || "Claim on the supplier",
      status: OpsKit.headerStatus(this.claimWord(claim), claim.status === "settled" ? "paid" : "waiting", claim.debit_note_no ? "Debit note " + claim.debit_note_no : ""),
      value: claim.total != null && Auth.can("price.view") ? UI.listMoney(claim.total) : "",
      facts: [["Return", UI.documentNumber(claim.return_no, { href: returnHref })],
        ["Order", UI.documentNumber(claim.po_no, { href: ReceivingView.orderHref(claim.po_no) })], ["Qty", Master.qty(claim.qty)],
        ["Debit note", this.esc(claim.debit_note_no || "")]],
      trail: OpsKit.trail([
        { name: "Return dispatched", done: true, href: returnHref },
        { name: "Debit note", done: Boolean(claim.debit_note_no) },
        { name: "Credit", doneName: "Settled", done: claim.status === "settled" },
      ], { label: "Claim progress" }),
    });
  },

  /** The claim's own history (no timeline endpoint yet): its debit note. */
  claimEvents(claim) {
    return claim.debit_note_no ? [{ at: claim.raised_at, who: "—", what: "Debit note assigned · " + claim.debit_note_no }] : [];
  },

  claimRecord(claim) {
    const returnHref = claim.return_no && Auth.can("grn.create", "po.create", "grn.inspect") ?
      "#/returns/" + encodeURIComponent(claim.return_no) : "";
    return {
      title: claim.supplier || "Claim on the supplier", number: claim.no, status: this.claimStatus(claim),
      amount: claim.total == null ? "" : Master.money(claim.total, true),
      owner: ["open", "pending"].includes(claim.status) ? "Accounts payable" : "",
      facets: [["Return to supplier", UI.documentNumber(claim.return_no, { href: returnHref })],
        ["Purchase order", UI.documentNumber(claim.po_no, { href: ReceivingView.orderHref(claim.po_no) })]],
      items: UI.facts([["Quantity", Master.qty(claim.qty)], ["Taxable value", Master.money(claim.taxable, true)],
        ["IGST", Master.money(claim.igst, true)], ["CGST", Master.money(claim.cgst, true)], ["SGST", Master.money(claim.sgst, true)]]),
      activity: claim.debit_note_no ? [{ title: "Debit note assigned", detail: claim.debit_note_no }] : [],
      href: "#/returns?claim=" + encodeURIComponent(claim.no),
      footer: returnHref ? `<a class="btn" href="${returnHref}">Open return to supplier</a>` : "",
    };
  },

  async previewReturn(host, row, opener, onUpdate) {
    const options = {
      id: "return-preview", title: row.supplier || "Supplier return", number: row.no,
      status: this.returnStatus(row), href: "#/returns/" + encodeURIComponent(row.no),
    };
    const panel = UI.openPreview(host, { ...options, items: UI.skeletonRows(3, "Loading return") }, { opener });
    const refresh = async (updated = false) => {
      try {
        const detail = await API.getJSON("/api/returns/" + encodeURIComponent(row.no));
        if (!panel.isConnected) return;
        UI.refreshPanel(panel, { ...options, ...this.returnHeader(detail),
          items: this.returnItems(detail), activity: this.returnActivity(detail),
          body: '<div id="returnNote" class="field-error" role="alert"></div>',
          footer: this.detailDecisionBar(detail, { panel: true }) + '<div id="returnDispatchConfirm" hidden></div>',
        });
        this.wireDetail(detail, panel, () => refresh(true));
        if (updated) {
          onUpdate?.(detail);
          const tr = host.querySelector('[data-row-key="' + CSS.escape(row.no) + '"]');
          const status = tr?.querySelector('[data-column="status"]');
          const dispatched = tr?.querySelector('[data-column="dispatched_on"]');
          const step = tr?.querySelector('[data-column="actions"]');
          if (status) { status.innerHTML = this.returnStatus(detail); status.dataset.value = detail.status; }
          if (dispatched) { dispatched.innerHTML = this.day(detail.dispatched_on); dispatched.dataset.value = detail.dispatched_on || ""; }
          if (step) step.innerHTML = this.returnStep(detail);
        }
      } catch (error) {
        if (panel.isConnected) panel.querySelector(".suite-side-body").innerHTML = error.status === 403
          ? UI.noAccess({ what: "this return" }) : UI.errorState({ title: "Return unavailable", text: OpsKit.errorText(error, "Reload to try again.") });
      }
    };
    await refresh();
  },

  returnHeader(detail) {
    const awaitingReplacement = detail.status === "dispatched" && detail.lines.some((line) => line.po_no && !line.outcome);
    return {
      title: detail.supplier || "Supplier return", number: detail.no, status: this.returnStatus(detail),
      owner: detail.status === "draft" ? "Store team" : awaitingReplacement ? "Buyer" : "",
      nextStep: detail.status === "draft" ? "Dispatch return" : awaitingReplacement ? "Decide replacement" : "",
      facets: [["Place", this.esc(this.place(detail.location, detail.location_name))], ["Reason", this.esc(detail.reason)],
        ["Dispatch reference", this.esc(detail.challan || "")], ["Vehicle", this.esc(detail.vehicle || "")]],
    };
  },

  returnActivity(detail) {
    return [
      { title: "Return created", date: detail.created_at, who: UI.person(detail.created_by, detail.created_by_name) },
      ...(detail.dispatched_on ? [{ title: "Return dispatched", date: detail.dispatched_on,
        who: UI.person(detail.dispatched_by, detail.dispatched_by_name) }] : []),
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
    OpsKit.loadStyles();
    const top = `${Master.recordBack(this.returnsListHref(), "Returns to supplier")}${UI.recordHeader({ number: id })}`;
    container.innerHTML = `<div class="ops-record">${top}<div class="card"><div class="card-body">${UI.loadingState(4, "Loading the supplier return…")}</div></div></div>`;
    const turn = Router.turn;
    let detail;
    try {
      const [row, places] = await Promise.all([API.getJSON("/api/returns/" + encodeURIComponent(id)), Master.placeNames()]);
      if (Router.turn !== turn) return;
      this.places = places;
      detail = row;
    } catch (error) {
      if (Router.turn !== turn) return;
      container.innerHTML = `<div class="ops-record">${top}${error && error.status === 403
        ? UI.noAccess({ what: "this return", error })
        : UI.errorState({ title: "This return could not load", text: OpsKit.errorText(error, "It may not exist. Reload the page to try again.") })}</div>`;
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
    void DocTimeline.mountIn(container);
    this.wireDetail(detail);
  },

  detailDocument(detail) {
    const facts = [
      ["Supplier", `${this.esc(detail.supplier)} <span class="cell-muted">${this.esc(detail.supplier_code)}</span>`],
      ["Place", `${this.esc(this.place(detail.location, detail.location_name))} <span class="cell-muted">${this.esc(detail.location)}</span>`],
      ["Reason", this.esc(detail.reason)],
      ["Created by", this.esc(UI.person(detail.created_by, detail.created_by_name))],
      ["Dispatched by", this.esc(UI.person(detail.dispatched_by, detail.dispatched_by_name, detail.dispatched_by ? "—" : "Not dispatched"))],
      ["Dispatched on", detail.dispatched_on ? this.day(detail.dispatched_on) : "—"],
      ["Challan", this.esc(detail.challan || "none")],
      ["Vehicle", this.esc(detail.vehicle || "none")],
    ];
    const label = this.returnActionLabel(detail);
    const awaitingReplacement = detail.status === "dispatched" && detail.lines.some((line) => line.po_no && !line.outcome);
    const decided = detail.lines.some((line) => line.outcome);
    const claims = detail.lines.filter((line) => line.claim_no);
    const items = `<div id="returnActions">${this.detailDecisionBar(detail)}</div>
      <div id="returnDispatchConfirm" hidden></div>
      <div id="returnNote" class="field-error" role="alert"></div>
      ${UI.card({ body: this.returnItems(detail) })}`;
    const cancel = detail.status === "draft" && Auth.can("grn.create")
      ? [UI.moreItem("Cancel draft", { id: "returnCancel", icon: "x", danger: true })] : [];
    return `<div class="ops-record">${Master.recordBack(this.returnsListHref(), "Returns to supplier")}
      ${UI.recordHeader({
        number: detail.no, title: detail.supplier || "Return to supplier", status: this.returnHeaderStatus(detail),
        facts: [["Place", this.esc(this.place(detail.location, detail.location_name))], ["Reason", this.esc(detail.reason)],
          ["Dispatched", detail.dispatched_on ? this.day(detail.dispatched_on) : ""], ["Challan", this.esc(detail.challan || "")],
          ["Vehicle", this.esc(detail.vehicle || "")]],
        trail: OpsKit.trail([
          { name: "Return drafted", done: true, lines: [detail.created_at ? this.day(detail.created_at) : ""].filter(Boolean) },
          detail.status === "cancelled" ? { name: "Cancelled", done: true, bad: true }
            : { name: "Dispatch", doneName: "Dispatched", done: detail.status === "dispatched",
              lines: [detail.dispatched_on ? this.day(detail.dispatched_on) : ""].filter(Boolean) },
          detail.lines.some((line) => line.po_no) && detail.status !== "cancelled" &&
            { name: "Replacement decision", done: decided && !awaitingReplacement, part: decided && awaitingReplacement },
          claims.length > 0 && { name: "Claim", done: true, lines: claims.map((line) => this.esc(line.claim_no)) },
        ], { label: "Return progress", stopped: detail.status === "cancelled" }),
        primary: label ? UI.nextStep(label, { data: { returnAction: "" } }) : "",
        more: cancel,
      })}
      ${UI.tabs("returnRecord", [
        { key: "items", label: "Items", html: items },
        { key: "details", label: "Details", html: UI.card({ body: UI.facts(facts) }) },
        { key: "history", label: "History", html: DocTimeline.tab(`/api/returns/${encodeURIComponent(detail.no)}/timeline`, "Nothing has happened yet.", detail.no) },
      ], "items")}</div>`;
  },

  detailLine(detail, line) {
    const pending = detail.status === "dispatched" && line.po_no && !line.outcome;
    const outcome = pending && Auth.can("po.create")
      ? `<select class="return-outcome" data-line="${this.esc(line.line_no)}" aria-label="Replacement for ${this.esc(line.name)}"><option value="">Select</option><option value="replace">Replace</option><option value="no_replacement">No replacement</option></select>`
      : pending
        ? `<div class="cell-muted text-xs">Buyer to decide</div>`
        : this.esc(line.outcome ? this.OUTCOME[line.outcome] || UI.sentenceCase(line.outcome.replace(/_/g, " ")) : "—");
    const lot = line.lot ? `${this.esc(line.lot.batch_no)}${line.lot.expiry_date ? ` · expires ${UI.date(line.lot.expiry_date)}` : ""}<div class="cell-muted">${this.esc(UI.sentenceCase(String(line.lot.status || "").replace(/_/g, " ")))} · ${this.esc(formatQty(line.lot.on_hand))} ${this.esc(UI.unit(line.lot.uom))} usable</div>` : "No batch recorded";
    return `<tr data-return-line="${this.esc(line.line_no)}"><td>${UI.recordButton(line.name, line.item_code)}</td>
      <td>${this.esc(formatQty(line.qty))} ${this.esc(UI.unit(line.uom))}${line.counted ? `<div class="cell-muted">counted return</div>` : ""}</td><td>${this.esc(ReceivingView.QUALITY[line.quality] || UI.sentenceCase(String(line.quality || "").replace(/_/g, " ")))}</td>
      <td>${line.gr_no ? UI.documentNumber(line.gr_no, { href: Auth.can("grn.create", "po.create", "grn.inspect") ? "#/receiving/" + encodeURIComponent(line.gr_no) : "" }) : UI.documentText(line.unordered_no || "Manual hold")}${line.po_no ? `<div>${UI.documentNumber(line.po_no, { href: ReceivingView.orderHref(line.po_no) })} line ${this.esc(line.po_line_no)}</div>` : ""}</td>
      <td>${lot}${line.serials.length ? `<div class="cell-muted">${line.serials.map(this.esc).join(", ")}</div>` : ""}</td><td>${outcome}</td><td>${line.claim_no ? `${UI.documentNumber(line.claim_no)}` : "—"}</td></tr>`;
  },

  returnActionLabel(detail) {
    if (detail.status === "draft" && Auth.can("grn.create")) return "Dispatch";
    if (detail.status === "dispatched" && Auth.can("po.create") && detail.lines.some((line) => line.po_no && !line.outcome)) {
      return "Review";
    }
    return "";
  },

  /** The decision bar of a return; in the side panel (no More menu) Cancel draft shows at once. */
  detailDecisionBar(detail, { panel = false } = {}) {
    if (detail.status === "draft") {
      if (Auth.can("grn.create")) {
        return UI.decisionBar({
          fields: `<label class="field">Return challan number<input id="returnChallan" autocomplete="off"></label>
            <label class="field">Vehicle number<input id="returnVehicle" autocomplete="off"></label>
            <label id="returnCancelField" class="field" hidden>Cancellation reason<input id="returnCancelReason" autocomplete="off"></label>`,
          actions: `<button type="button" class="btn btn-danger" id="returnCancelGo"${panel ? "" : " hidden"}>Cancel draft</button>
            <button type="button" class="btn btn-primary" id="returnDispatch">Dispatch return</button>`,
          label: `Actions for return ${detail.no}`,
        });
      }
      return UI.decisionBar({ note: "The store dispatches this return.", label: `Actions for return ${detail.no}` });
    }
    if (detail.status === "dispatched" && detail.lines.some((line) => line.po_no && !line.outcome)) {
      if (Auth.can("po.create")) {
        return UI.decisionBar({
          note: "Select Replace or No replacement on each counted line.",
          actions: `<button type="button" class="btn btn-primary" id="returnOutcome">Save replacement decision</button>`,
          label: `Replacement decision for return ${detail.no}`,
        });
      }
      return UI.decisionBar({ note: "A buyer decides the replacement.", label: `Replacement decision for return ${detail.no}` });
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
    // Cancel draft (under More) opens the reason field and its red button in the decision bar
    field("returnCancel")?.addEventListener("click", ({ currentTarget }) => {
      currentTarget.closest("details")?.removeAttribute("open");
      field("returnCancelField").hidden = false;
      field("returnCancelGo").hidden = false;
      field("returnCancelReason").focus();
    });
    const cancel = field("returnCancelGo");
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
          field("returnNote").textContent = OpsKit.errorText(result.data, "The draft was not cancelled.");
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
          field("returnNote").textContent = "Select Replace or No replacement on at least one line.";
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
          field("returnNote").textContent = OpsKit.errorText(result.data, "The replacement decision was not saved.");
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
      field("returnNote").textContent = OpsKit.errorText(result.data, "The return was not dispatched.");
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
