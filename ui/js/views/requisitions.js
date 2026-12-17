const RequisitionsView = {
  esc(value) {
    return escapeText(value);
  },

  /**
   * The person's own words, and the notes the check wrote beside them. The server keeps both in one string
   * ("Spare for the line 3 repair [Ball bearing 6204: possible split order: …]"); they are shown apart, and the note is
   * never put back into the person's field.
   */
  splitReason(text) {
    const raw = String(text || "").trim();
    const notes = [...raw.matchAll(/\[([^\]]+)\]/g)].map((m) => this.cleanNote(m[1]));
    const spoken = raw.replace(/\s*\[[^\]]*\]/g, "").replace(/\s+/g, " ").trim();
    return { spoken, notes };
  },

  /** The server's refusal in words: its `detail` (a sentence, or FastAPI's list of field errors), else the fallback. */
  failWords(res, fallback) {
    const d = res && res.data ? (res.data.detail || res.data.error) : "";
    if (Array.isArray(d)) return d.map((x) => (x && x.msg) || String(x)).join("; ") || fallback;
    return d ? String(d) : fallback;
  },

  cleanNote(note) {
    return String(note)
      .replace(/\b0 days ago\b/gi, "today")
      .replace(/\b1 day ago\b/gi, "yesterday")
      .replace(/\s+/g, " ")
      .trim();
  },

  backLink() {
    return Router.context?.menu ? "" : UI.backLink("#/requisitions", "Requests");
  },

  async render(container, params) {
    if (params && params.id === "new") return this.renderForm(container);
    if (params?.id && (params.kind === "material" || /^MR-/i.test(params.id))) {
      return this.renderMaterialDetail(container, decodeURIComponent(params.id));
    }
    if (params?.id) return this.renderDetail(container, params.id);
    if (params?.tab === "to_buy") return this.renderToBuy(container);
    return this.renderList(container, Router.context?.workArea && Auth.can("rfq.create", "rfq.send"), params);
  },

  VIEWS: [
    { key: "open", label: "Open", test: (r) => !["cancelled", "rejected", "closed", "received", "issued"].includes(r.status) },
    {
      key: "needs_me", label: "Needs my decision", test: (r) => r.needs_me,
      emptyTitle: "Nothing is waiting for your decision",
    },
    {
      key: "material", label: "Material needs", test: (r) => r.material,
      emptyTitle: "No material needs",
    },
    { key: "drafts", label: "Drafts", test: (r) => ["draft", "returned"].includes(r.purchase_status || r.status) },
    { key: "approved", label: "Approved", test: (r) => (r.purchase_status || r.status) === "approved" },
    { key: "waiting", label: "Waiting for approval", test: (r) => ["pending", "submitted"].includes(r.purchase_status || r.status) },
    { key: "all", label: "All", test: () => true },
  ],

  /**
   * The buyer's tabs in the order the work flows, "All" last; To source is the default. A request is where its stage
   * says; Ordered holds only orders still open. Every tab has the same columns, and a row the same status on each.
   */
  BUYER_VIEWS: [
    { key: "waiting", label: "Waiting for approval", test: (r) => ["pending", "submitted"].includes(r.workflow_status) },
    { key: "approved", label: "To source", test: (r) => r.workflow_status === "approved" && r.stage === "sourcing" },
    { key: "sourcing", label: "Getting quotes", test: (r) => r.workflow_status === "approved" && r.stage === "quotation" },
    { key: "ordered", label: "Ordered", test: (r) => r.stage === "order" && !["received", "closed"].includes(r.status) },
    { key: "all", label: "All", test: () => true },
  ],

  viewKey() {
    const { tenant, user_id: user } = Auth.me || {};
    return `procureos_requests_view:${tenant || ""}:${user ?? ""}`;
  },

  savedView() {
    try { return localStorage.getItem(this.viewKey()); } catch { return null; }
  },

  rememberView(key) {
    try { localStorage.setItem(this.viewKey(), key); } catch { /* storage blocked; the tab still works */ }
  },

  requestHref(no) { return `#/requisitions/${encodeURIComponent(no)}`; },

  highlightHref(no) { return `#/requisitions?highlight=${encodeURIComponent(no)}`; },

  async renderList(container, sourcing, params = {}) {
    this.sourcing = sourcing;
    const material = !sourcing && Auth.can("request.view_own");
    const ownOnly = material && !Auth.can("request.view", "audit.view");
    this.requester = !sourcing && (ownOnly || Auth.can("request.create"));
    this.ownOnly = ownOnly;
    this.highlight = params.highlight || "";
    this.scrollToHighlight = Boolean(this.highlight);
    const title = sourcing ? "Purchase requisitions" : ownOnly ? "My requests" : "Purchase requests";
    const context = Router.context;
    if (context?.tab?.key === "requisitions") context.tab = { ...context.tab, label: title };
    const preferred = params.tab || this.savedView();
    this.tab = sourcing ? params.tab || "approved"
      : ({ mine_open: "open", mine: "all" })[preferred] || preferred || (this.requester ? "all" : "open");
    // the buyer's list has no Mine filter: one buyer holds every row
    this.mine = !sourcing && (ownOnly || params.mine === "1" || ["mine", "mine_open"].includes(params.tab));
    this.includeMaterial = material;
    this.listTable = null;
    const canRun = Auth.can("replenishment.run");
    const canRaise = Auth.can("request.create");
    const restock = `<button type="button" class="btn${canRaise ? "" : " btn-primary"}" id="replenishBtn">Check stock levels</button>`;
    const create = '<a class="btn btn-primary" id="newRequestBtn" href="#/requisitions/new">New request</a>';
    container.innerHTML = `
      <div class="page-header page-header-row">
        <h1>${title}</h1>
        ${UI.pageActions(canRaise ? create : canRun ? restock : "", canRaise && canRun ? restock : "")}
      </div>
      <div id="replenishPanel"></div>
      ${sourcing ? '<div id="requestRecommendations"></div>' : ""}
      <div class="buying-list-tools">
        <div id="reqTabs"></div><div class="table-toolbar">
          ${!sourcing && !ownOnly && Auth.can("request.view", "audit.view") ? `<label class="u-row"><input type="checkbox" id="mineRequests"${this.mine ? " checked" : ""}> Mine</label>` : ""}
          <label class="table-search"><span class="sr-only">Search requests</span><input id="listSearch" type="search" placeholder="Search requests" value="${this.esc(params.search)}"></label>
        </div>
      </div>
      <div id="reqBulkNote" class="note-line" role="status"></div>
      <div id="tableWrap">${UI.skeletonRows(4, "Loading requests")}</div>
      <div id="reqPreview"></div>`;
    container.querySelector("#replenishBtn")?.addEventListener("click", () => this.previewReplenishment());
    container.querySelector("#mineRequests")?.addEventListener("change", (event) => {
      this.mine = event.target.checked;
      Router.rememberFilters({ mine: this.mine ? "1" : "0" });
      this.loadList();
    });
    UI.bindSearch(container.querySelector("#listSearch"), (query) => {
      Router.rememberFilters({ search: query || null });
      this.listTable?.search(query);
    });
    if (sourcing) WorkRecommendations.attach(container.querySelector("#requestRecommendations"), "request", undefined, { dashboard: true });
    await this.loadList();
  },

  async loadList() {
    const wrap = document.getElementById("tableWrap");
    if (!wrap) return;
    const turn = this.listTurn = Symbol();
    try {
      const query = new URLSearchParams();
      if (this.mine) query.set("mine", "true");
      if (this.sourcing) query.set("buying", "true");
      // the buyer's rows carry their own next step (the server's action, RFQs and orders): no read of /api/rfqs
      const [rows, material] = await Promise.all([
        API.getJSON(`/api/requisitions${query.size ? `?${query}` : ""}`),
        this.includeMaterial ? API.getJSON("/api/material-requests/mine?worklist=true") : { requests: [] },
      ]);
      if (!wrap.isConnected || turn !== this.listTurn) return;
      for (const row of rows) row.rfq_work = this.quotationWork(row, new Map());
      const materialByPurchase = new Map(material.requests.flatMap((r) => (r.purchases || []).map((p) => [p.id, r.no])));
      const purchases = rows.filter((r) => {
        const materialNo = materialByPurchase.get(r.id);
        if (!r.mine || !(r.personal_shortfall || r.stock_check_no) || !materialNo) return true;
        if (r.id === this.highlight) this.highlight = materialNo;
        return false;
      });
      this.rows = [...purchases, ...material.requests.map((r) => this.materialRow(r))].sort((a, b) =>
        (Date.parse(b.created_at) || 0) - (Date.parse(a.created_at) || 0) || b.id.localeCompare(a.id));
      this.drawList();
      Nav.loadBuyerCounts();
    } catch (error) {
      if (wrap.isConnected && turn === this.listTurn) wrap.innerHTML = error.status === 403
        ? UI.noAccess({ what: "requests", error })
        : UI.errorState({ title: "Requests could not load" });
    }
  },

  materialRow(r) {
    const purchase = r.purchases?.find((linked) => !["cancelled", "rejected"].includes(linked.status)) || r.purchases?.[0];
    const id = r.no;
    const terminal = ["issued", "cancelled"].includes(r.status);
    const checked = ["confirmed", "corrected"].includes(r.store_check_status);
    const ready = r.ready_to_issue ?? r.lines?.some((line) => line.reserved_qty && line.reserved_qty !== "0");
    const buying = r.order_status ? { stage: "order", status: r.order_status, order_due: r.order_due } : purchase;
    const checkOutcome = { sent_back: "Planner to review the stock check", rejected: "Stock check rejected" }[r.store_check_status];
    const held = !terminal && r.review?.state === "held", declined = !terminal && r.review?.state === "declined";
    const stage = terminal ? r.status : held ? "need_review" : declined ? "declined" : checkOutcome ? "store_check" : buying ? this.stageOf(buying) :
      ready ? "store_issue" : checked ? "stock_review" : "store_check";
    const storeNext = { store_issue: "Store team to issue stock", stock_review: "Store team to review uncovered items",
      store_check: "Store team to check stock" };
    const next = held ? `${r.review.decider ? UI.you(r.review.decider) : "Manager"} to check it is not a repeat` : ready && ["received", "closed"].includes(r.order_status) ? storeNext.store_issue
      : buying ? this.nextStep(buying) : storeNext[stage];
    return {
      ...r, id, mine: true, material: true,
      title: (r.lines || []).map((l) => `${l.item_name} · ${this.quantity(l.qty ?? l.entered_qty ?? l.need_qty, l.entered_uom || l.uom)}`).join(", "),
      stage,
      purchase_status: terminal ? "" : buying?.status,
      ...(held || declined ? { status_word: held ? "Waiting for approval" : "Declined" } : {}),
      next: terminal || declined ? "View activity" : checkOutcome || next,
    };
  },

  drawList() {
    const tabs = document.getElementById("reqTabs");
    const wrap = document.getElementById("tableWrap");
    if (!tabs || !wrap) return;
    const requesterOrder = ["drafts", "waiting", "approved", "material", "needs_me", "all"];
    const base = this.sourcing ? this.BUYER_VIEWS
      : this.requester ? requesterOrder.map((key) => this.VIEWS.find((item) => item.key === key)) : this.VIEWS;
    const views = base.filter(({ key }) =>
      (key !== "material" || this.includeMaterial) && (key !== "needs_me" || Auth.can("request.approve"))
      && (key !== "drafts" || !this.sourcing));
    const counts = Object.fromEntries(views.map((view) => [view.key, this.rows.filter(view.test).length]));
    let view = views.find((item) => item.key === this.tab) || views[0];
    const highlighted = this.scrollToHighlight && this.rows.find((r) => r.id === this.highlight);
    if (highlighted && !view.test(highlighted)) {
      view = views.find((item) => ["drafts", "waiting", "approved", "all"].includes(item.key) && item.test(highlighted));
      this.tab = view.key;
    }
    // the buyer's bulk action (choose how to buy) only on To source; on Getting quotes each row's Review opens its RFQ to send
    const pick = this.sourcing && Auth.can("rfq.create") && view.key === "approved" ? "source"
      : view.key === "needs_me" && Auth.can("request.approve") ? "approve" : "";
    const rows = this.rows.filter(view.test);
    tabs.innerHTML = UI.filterChips({
      label: "Request views",
      items: views.map(({ key, label }) => ({ key, label, count: counts[key], active: key === view.key })),
    });
    UI.bindFilterChips(tabs, (key) => {
      this.tab = key;
      if (!this.sourcing) this.rememberView(key);
      Router.rememberFilters({ tab: key });
      this.drawList();
      tabs.querySelector(`[data-filter-key="${key}"]`)?.focus();
    });
    const primaryBulk = Boolean(pick);
    const bulk = pick ? UI.bulkBar({ actions: (primaryBulk ? `<button type="button" class="btn btn-sm" data-req-bulk>${pick === "source" ? "Choose how to buy" : "Approve selected"}</button>` : "")
}) : "";
    const now = Date.now();
    const recent = (r) => {
      const age = now - Date.parse(r.created_at);
      return !r.material && age >= 0 && age < 5 * 60 * 1000;
    };
    const table = UI.dataTable({
      label: "Purchase requisitions", open: true, select: Boolean(pick), worklist: true,
      columns: this.sourcing ? this.buyerColumns() : this.requesterColumns(),
      rows: rows.map((r) => ({
        key: r.id,
        highlight: r.id === this.highlight || recent(r),
        selected: r.id === this.highlight,
        selectable: pick !== "source" || (r.workflow_status || r.status) === "approved",
        values: { request: [r.title || r.id, ...(r.purchases || []).map((p) => p.id)].join(" "), amount: r.amount,
          due: this.sourcing ? r.earliest_need_by || r.need_by : r.need_by,
          item: (r.item_names || []).join(" "), items: this.itemCount(r), no: r.id,
          requester: this.sourcing ? this.requesterName(r) : undefined, state: this.sourcing ? this.stateText(r) : undefined },
        cells: this.sourcing ? this.buyerCells(r) : this.requesterCells(r),
      })),
      empty: view.emptyTitle || "No requests yet",
    });
    wrap.innerHTML = `<div class="card req-list">${bulk}${table}</div>${rows.length === 500 ? '<div class="card-foot cell-muted">First 500 records</div>' : ""}`;
    const button = wrap.querySelector("[data-req-bulk]");
    this.listTable = UI.bindTable(wrap.firstElementChild, {
      onOpen: (key, opener) => this.previewRequest(key, opener),
      onSelection: (keys) => {
        if (button) {
          button.disabled = !keys.length;
          button.classList.toggle("btn-primary", Boolean(keys.length));
        }
      },
    });
    this.listTable.search(document.getElementById("listSearch")?.value || "");
    if (this.sourcing) this.wireRowSteps(wrap, rows);
    if (highlighted) {
      wrap.querySelector(`[data-row-key="${CSS.escape(highlighted.id)}"]`)?.scrollIntoView({ block: "nearest" });
      this.scrollToHighlight = false;
    }
    if (button) button.onclick = async () => {
      const keys = this.listTable.selected();
      if (!keys.length) return;
      if (pick === "approve") {
        UI.confirmInline(button, { question: `Approve ${plural(keys.length, "request")}?`,
          onYes: () => this.actOnSelected(pick, keys) });
      } else if (await UI.confirmAction({ title: `Choose how to buy ${plural(keys.length, "request")}?`,
        message: "Apply the buying rules and prepare any quotation requests for you to review.",
        confirmLabel: "Choose how to buy" }) && button.isConnected) {
        button.disabled = true;
        try { await this.actOnSelected(pick, keys); }
        finally { if (button.isConnected) button.disabled = false; }
      }
    };
  },

  /**
   * The buyer's list, one work-list table on every tab (ui/STANDARDS.md): one row per requisition (never per line),
   * PR no. · Item · Qty · Due · Requester · Status · Value · Next step. The requester column is wide
   * enough for a full name.
   */
  buyerColumns() {
    return [
      { key: "no", label: "PR no.", type: "doc" },
      { key: "item", label: "Item" },
      { key: "qty", label: "Qty", type: "qty" },
      { key: "due", label: "Due", type: "date" },
      { key: "requester", label: "Requester", type: "person", width: this.REQUESTER_WIDTH },
      { key: "state", label: "Status", type: "status" },
      { key: "amount", label: "Value", type: "money" },
      UI.nextStepColumn(),
    ];
  },

  /**
   * The requester's own list, the same work list: Number, Item, Qty, Needed by, Status, Value (when the person may see
   * prices), Next step. No "who": every row is theirs.
   */
  requesterColumns() {
    const priced = this.rows.some((r) => r.amount != null);
    return [
      { key: "no", label: "Number", type: "doc" },
      { key: "item", label: "Item" },
      { key: "qty", label: "Qty", type: "qty" },
      ...(this.ownOnly ? [] : [{ key: "requester", label: "Requester", type: "person", width: this.REQUESTER_WIDTH }]),
      { key: "due", label: "Needed by", type: "date" },
      { key: "state", label: "Status", type: "status" },
      ...(priced ? [{ key: "amount", label: "Value", type: "money" }] : []),
      UI.nextStepColumn(),
    ];
  },

  /** Plain words for where the request is; a chip only when the requester (or an approver) must act on it. */
  requesterState(r) {
    const own = r.purchase_status || r.status;
    const word = r.status_word || UI.sentenceCase(String(own || "").replace(/_/g, " "));
    const reason = [r.priority === "emergency" ? "Emergency" : r.priority === "urgent" ? "Urgent" : "", this.STAGES[this.stageOf(r)], this.nextStep(r)].filter(Boolean).join(". ");
    const act = ["draft", "returned"].includes(own) || Boolean(r.needs_me);
    return UI.statusChip(r.needs_me ? "Needs your decision" : word, act ? "waiting" : "draft", { act, reason });
  },

  requesterCells(r) {
    const title = r.title || (r.item_names || [])[0] || r.id;
    const act = ["draft", "returned"].includes(r.purchase_status || r.status) || Boolean(r.needs_me);
    return {
      no: UI.documentNumber(r.id),
      // a plain opening button: the number is its own column, so the kit's "Request PR-…" second line is not wanted
      item: `<button class="suite-record" type="button" data-row-open>${UI.tableText(r.material || !r.item_names?.length ? title : this.itemNames(r.item_names), "", (r.item_names || [title]).join("\n"))}</button>`,
      qty: r.material ? "—" : this.quantityCell(r),
      requester: this.requesterCell(r),
      due: r.need_by || "—",
      state: this.requesterState(r),
      amount: r.amount == null ? "—" : UI.listMoney(r.amount),
      actions: UI.nextStep(act ? "Review" : "View", { href: r.material ? this.materialHref(r.id) : this.requestHref(r.id) }),
    };
  },

  /** "Ball bearing +3 more" as the one line of an item cell. */
  itemNames(names) {
    return names.length === 1 ? names[0] : `${names[0]} +${names.length - 1} more`;
  },

  /** Wide enough for "Rahul Deshmukh" with the Autopilot star before it. */
  REQUESTER_WIDTH: 136,

  prButton(id) {
    return `<button class="suite-record" type="button" data-row-open><span class="suite-cell-text suite-record-name doc-no">${this.esc(id)}</span></button>`;
  },

  itemCount(r) { return (r.item_names || []).length || Number(r.items) || 0; },

  /** "Ball bearing 6204 +3 more", with every item on hover; one item shows just its name. */
  itemCell(names, fallback) {
    if (!names?.length) return UI.tableText(fallback);
    if (names.length === 1) return UI.tableText(names[0]);
    return `<span class="suite-cell-text" title="${this.esc(names.join("\n"))}">${this.esc(names[0])} <span class="cell-muted">+${names.length - 1} more</span></span>`;
  },

  /** One unit: its total ("410 pcs"). Lines in different units: "4 items", with each line's quantity on hover. */
  quantityCell(r) {
    const totals = (r.unit_totals || []).map((t) => UI.quantity(t.qty, t.uom));
    if (!totals.length) return "—";
    if (totals.length === 1) return totals[0];
    const names = r.item_names || r.items || [];
    const lines = (r.line_quantities || []).map((q, i) => `${names[i] || "Item"} ${UI.quantity(q.qty, q.uom)}`);
    const count = this.itemCount(r) || lines.length || totals.length;
    return `<span class="cell-muted" title="${this.esc((lines.length ? lines : totals).join("\n"))}">${this.esc(plural(count, "item"))}</span>`;
  },

  /** Who asked: the person. A request the system made shows its owner with the Autopilot star, the reason on hover. */
  requesterName(r) {
    return r.requester_name || r.owner_name || "Autopilot";
  },

  systemReason(r) {
    const why = { "MRP release": "Raised by an MRP release", "Automatic reorder": "Raised by the automatic reorder run" }[r.asked_by]
      || (r.stock_check_no ? `Raised by stock check ${r.stock_check_no}` : "Raised by the system");
    return r.owner_name ? `${why}; ${r.owner_name} owns it.` : `${why}.`;
  },

  requesterCell(r) {
    if (r.requester_name) return UI.tableText(r.requester_name);
    return `<span class="suite-cell-text req-system" title="${this.esc(this.systemReason(r))}">${UI.autopilotStar()}${this.esc(this.requesterName(r))}</span>`;
  },

  /**
   * The row's status in the buying words (`BUYING_STATUS`): [text, chip tone or "" for plain words, hover reason]. One
   * status per request, the same on its own tab and on All, so a row reads alike wherever it shows (owner, 10 Dec).
   */
  stateOf(r) {
    const word = (key, suffix = "", reason = "") => {
      const w = BUYING_STATUS[key];
      return [suffix ? `${w.label} · ${suffix}` : w.label, w.act ? w.tone : "", reason];
    };
    const next = r.next_step || "";
    switch (this.buyerTab(r)) {
      case "waiting": {
        const day = r.submitted_at ? UI.listDate(String(r.submitted_at).slice(0, 10)) : "";
        const days = r.waiting_working_days != null ? ` for ${plural(r.waiting_working_days, "working day")}` : "";
        return word("waiting_approval", "", `Waiting for ${r.waiting_for || "approval"}${days}${day ? `, since ${day}` : ""}.`);
      }
      case "approved": {
        const route = this.routeLine(r);
        if (r.action === "order" || (r.action === "source" && r.buy_step === "Create PO")) return word("ready_for_po", "", route);
        if (r.action === "source" && r.buy_step === "Create RFQ") return word("rfq_to_create", "", route);
        return word("to_source", "", route);
      }
      case "sourcing": {
        const q = r.quotes || {};
        if (q.ready) return word("quotes_in", "", next);
        if (q.proposed) return word("award_to_approve", "", next);
        if (r.action === "send") return word("rfq_to_send", "", next);
        const closes = q.closes ? ` · closes ${UI.listDate(q.closes)}` : "";
        return [`${q.in || 0} of ${plural(q.asked || 0, "quote")} in`, "",
          `RFQ sent: ${q.in || 0} of ${plural(q.asked || 0, "supplier")} quoted${closes}. ${next}`.trim()];
      }
      case "ordered": return this.deliveryState(r);
      default: return [r.status_word || UI.sentenceCase(String(r.status || "").replace(/_/g, " ")), "", next];
    }
  },

  /** Where the open orders stand, the one most in need of a person first. */
  deliveryState(r) {
    const orders = (r.orders || []).filter((o) => !["received", "closed"].includes(o.status));
    const has = (...statuses) => orders.some((o) => statuses.includes(o.status));
    const reason = r.next_step || "";
    const word = (key, text = "", why = reason) => [text || BUYING_STATUS[key].label, BUYING_STATUS[key].act ? BUYING_STATUS[key].tone : "", why];
    if (has("draft", "submitted")) return word("po_to_approve", "", `The purchase order waits for its approval. ${reason}`.trim());
    if (has("approved")) return word("po_to_send");
    if (orders.some((o) => o.status === "sent" && !o.confirmed)) return word("supplier_to_confirm");
    const due = orders.map((o) => o.due).filter(Boolean).sort()[0] || r.order_due;
    const late = due && due < businessToday();
    const when = due ? `Due ${UI.listDate(due)}. ` : "";
    if (has("part_received")) return word("part_received", "", `${when}${reason}`.trim());
    if (late) return word("late", `Late · ${UI.listDate(due)}`, `Confirmed by the supplier, due ${UI.listDate(due)}. ${reason}`.trim());
    return [due ? `Due ${UI.listDate(due)}` : "Confirmed", "", `Confirmed by the supplier. ${when}${reason}`.trim()];
  },

  stateText(r) { return this.stateOf(r)[0]; },

  stateCell(r) {
    const [text, tone, reason] = this.stateOf(r);
    return UI.statusChip(text, tone || "draft", { act: Boolean(tone), reason });
  },

  /** The first tab (not All) the request sits on; "" for a request that is done or stopped. */
  buyerTab(r) {
    return this.BUYER_VIEWS.find((view) => view.key !== "all" && view.test(r))?.key || "";
  },

  /**
   * The row's one next step, from the tab the request sits on: Remind the approver; Create PO, Create RFQ or Ask
   * Manager (the buying route); Compare once quotes are ready, else Remind the suppliers; Follow up an open order; View
   * for a request that is done. { verb, step } runs an existing service from the list; { verb, href } opens a page.
   */
  buyerStep(r) {
    const open = { verb: "View", href: this.requestHref(r.id) };
    const rfqs = r.action_rfqs || [];
    const rfqHref = (no, tab = "") => `#/rfqs/${encodeURIComponent(no)}${tab ? `?tab=${tab}` : ""}`;
    switch (this.buyerTab(r)) {
      case "waiting": return { verb: "Remind", step: "remind-approver" };
      case "approved":
        if (r.action === "source") return { verb: r.buy_step || "Create RFQ", step: "source" };
        if (r.action === "order") return { verb: "Create PO", step: "order" };
        return open;
      case "sourcing": {
        if (r.action === "compare" && rfqs.length) return { verb: "Compare", href: rfqHref(rfqs[0], "quotes") };
        if (r.action === "remind" && rfqs.length) return { verb: "Remind", step: "remind-suppliers", rfqs };
        if (r.action === "send" && rfqs.length) return { verb: "Review", href: rfqHref(rfqs[0]) };
        const quoted = (r.buying_routes || []).map((route) => route.rfq).find(Boolean);
        return r.quotes?.proposed && quoted ? { verb: "Compare", href: rfqHref(quoted, "quotes") } : open;
      }
      case "ordered": {
        const orders = r.orders || [];
        const held = orders.filter((o) => ["sent", "acknowledged", "part_received"].includes(o.status));
        if (held.length === 1) {
          const [po] = held;
          return { verb: "Follow up", step: "follow-up", po: po.no, kind: po.status === "sent" && !po.confirmed ? "order" : "delivery" };
        }
        const first = held[0] || orders.find((o) => !["received", "closed"].includes(o.status));
        return { verb: "Follow up", href: held.length > 1 || !first ? this.requestHref(r.id) : `#/purchase-orders/${encodeURIComponent(first.no)}` };
      }
      default: return open;
    }
  },

  buyerCells(r) {
    const due = r.earliest_need_by || r.need_by;
    const late = due && due < businessToday() && r.stage !== "order";
    const step = this.buyerStep(r);
    return {
      no: this.prButton(r.id),
      item: this.itemCell(r.item_names, r.title || r.id),
      qty: this.quantityCell(r),
      due: !due ? "—" : late ? `<span class="req-overdue">${this.esc(UI.listDate(due))}</span>` : due,
      requester: this.requesterCell(r),
      state: this.stateCell(r),
      amount: UI.listMoney(r.amount),
      actions: UI.nextStep(step.verb, step.href ? { href: step.href }
        : { data: { reqStep: step.step, req: r.id, rfqs: (step.rfqs || []).join(" "), po: step.po || "", kind: step.kind || "" } }),
    };
  },

  /** The Next step buttons that run a service from the list; each confirms first and reads the list again after. */
  wireRowSteps(root, rows) {
    root.querySelectorAll("button[data-req-step]").forEach((button) => {
      button.onclick = () => this.rowStep(button, rows.find((r) => r.id === button.dataset.req));
    });
  },

  async rowStep(button, r) {
    if (!r || button.disabled) return;
    const { reqStep: step, po, kind } = button.dataset;
    const rfqs = (button.dataset.rfqs || "").split(" ").filter(Boolean);
    const id = encodeURIComponent(r.id);
    const asks = {
      "remind-approver": { title: `Remind ${r.waiting_for || "the approver"} about ${r.id}?`, confirmLabel: "Send reminder" },
      source: { title: `Choose how to buy ${r.id}?`, confirmLabel: button.textContent.trim(),
        message: "Apply the buying rules to the items not yet routed and prepare any quotation requests for you to review." },
      order: { title: `Make the purchase orders for ${r.id}?`, message: "Orders are made for the items that are ready to buy.", confirmLabel: "Create PO" },
    };
    if (step === "remind-suppliers") return this.remindSuppliers(button, rfqs);
    if (step === "follow-up") return this.followUp(button, po, kind);
    if (!asks[step] || !await UI.confirmAction(asks[step]) || !button.isConnected) return;
    if (step === "source") {
      button.disabled = true;
      try { await this.actOnSelected("source", [r.id]); } finally { if (button.isConnected) button.disabled = false; }
      return;
    }
    const href = this.highlightHref(r.id);
    if (step === "remind-approver") {
      const res = await this.send(button, `/api/requisitions/${id}/remind-approver`, {}, null, "");
      return res.ok ? UI.actionToast({ outcome: "Reminder sent", number: r.id, detail: res.data.reminded, href })
        : UI.toast(this.failWords(res, "The reminder was not sent."), "error");
    }
    if (step === "order") {
      const res = await this.send(button, `/api/requisitions/${id}/order`, {}, null, "");
      if (!res.ok) return UI.toast(this.failWords(res, "The orders could not be made."), "error");
      UI.toast(`${r.id} · Orders are being made`, "success", href);
      return this.loadList();
    }
  },

  /** The approved requisitions still to source, one row each: what the dashboard card and the menu badge count. */
  async renderToBuy(container) {
    const title = "Purchase requisitions";
    const context = Router.context;
    if (context?.tab?.key === "requisitions") context.tab = { ...context.tab, label: title };
    container.innerHTML = UI.pageHeader({ title }) + '<div class="card" data-to-buy>' + UI.loadingState(3) + "</div>";
    const box = container.querySelector("[data-to-buy]");
    try {
      const rows = await API.getJSON("/api/workspace/requests-to-buy");
      if (!box.isConnected) return;
      const columns = [
        { key: "no", label: "PR no.", width: 130 }, { key: "item", label: "Item" },
        { key: "items", label: "Items", numeric: true, width: 56 }, { key: "qty", label: "Qty", numeric: true, width: 84 },
        { key: "amount", label: "Value", numeric: true, width: 84 }, { key: "due", label: "Due date", width: 100 },
        { key: "owner", label: "Owner", width: 130 }, { key: "status", label: "Status", width: 100 },
      ];
      box.innerHTML = UI.dataTable({
        label: title, open: true, columns, minWidth: 900, empty: "No approved requisitions waiting for sourcing",
        rows: rows.map((r) => ({
          key: r.record, values: { no: r.record, item: r.items.join(" "), items: r.items.length, amount: r.value, due: r.due },
          cells: {
            no: this.prButton(r.record), item: this.itemCell(r.items, r.record), items: String(r.items.length),
            qty: this.quantityCell(r),
            amount: UI.compactMoneySpan(r.value), due: r.due ? UI.date(r.due) : "—", owner: UI.tableText(r.owner),
            status: statusBadge("approved"),
          },
        })),
      });
      UI.bindTable(box.firstElementChild, { onOpen: (key) => { window.location.hash = this.requestHref(key); } });
    } catch (error) {
      if (box.isConnected) box.innerHTML = error.status === 403
        ? UI.noAccess({ what: "purchase requisitions", error }) : UI.errorState({ title: title + " could not load" });
    }
  },

  /** How the request's lines are bought, in one short line the server wrote ("2 contract · 13 by RFQ (5 RFQs)"). */
  routeLine(r) {
    if (r.route_words) return r.route_words;
    const kinds = [...new Set((r.buying_routes || []).map(({ route }) => RfqsView.ROUTE_WORDS[route] || route).filter(Boolean))];
    return kinds.join(" · ") || "Not routed yet";
  },

  STAGES: {
    request: "Request", approval: "Approval", sourcing: "Sourcing", quotation: "Quotations",
    order: "Purchase order", ended: "Closed", store_check: "Stock check", store_issue: "Stock issue",
    stock_review: "Stock review", issued: "Stock issued", cancelled: "Cancelled",
    need_review: "Waiting for approval", declined: "Declined",
  },

  stageOf(r) {
    if (["rejected", "cancelled"].includes(r.status) && !r.material) return "ended";
    return r.stage || ({ draft: "request", returned: "request", pending: "approval", submitted: "approval",
      closed: "order", ordered: "order" })[r.status] || "sourcing";
  },

  async readRfqs() {
    if (!Auth.can("rfq.create", "rfq.send")) return new Map();
    const rows = await API.getJSON("/api/rfqs").catch(() => []);
    return new Map(rows.map((doc) => [doc.id, doc]));
  },

  quotationWork(r, rfqs) {
    const refs = new Map((r.related_documents || []).filter((doc) => doc.kind === "rfq").map((doc) => [doc.no, doc]));
    for (const route of r.buying_routes || []) {
      if (route.rfq && !refs.has(route.rfq)) refs.set(route.rfq, { no: route.rfq, waiting_to_send: route.waiting_to_send });
    }
    return [...refs.values()].map((doc) => ({ ...doc, replies: [], ...rfqs.get(doc.no) }));
  },

  sendableRfqs(r) {
    if (!Auth.can("rfq.send") || (r.workflow_status || r.status) !== "approved") return [];
    return (r.rfq_work || []).filter((doc) => doc.waiting_to_send && doc.can_edit_invitees !== false).map((doc) => doc.no);
  },

  quotationActions(r) {
    const sent = (r.rfq_work || []).filter((doc) => doc.status === "sent");
    if (!Auth.can("rfq.create")) return { quote: [], compare: [] };
    return {
      quote: sent.filter((doc) => (!doc.due_date || doc.due_date >= businessToday())
        && (!doc.replies.length || doc.replies.some((reply) => ["Sent", "Viewed", "To send"].includes(reply.state)))),
      compare: sent.filter((doc) => doc.quote_count > 0),
    };
  },

  async getPurchaseRecord(id) {
    const r = await API.getRequisition(id);
    if (r.related_documents?.some((doc) => doc.kind === "rfq" && doc.status === "draft") && Auth.can("rfq.send")) {
      const rfqs = await this.readRfqs();
      r.rfq_work = this.quotationWork(r, rfqs);
    }
    return r;
  },

  quotationGroups(r) {
    return r.quotation_groups || (r.rfq_work || []).filter((doc) => doc.status !== "cancelled").map((doc) => ({
      no: doc.no, category: doc.category, location: doc.location,
      suppliers: doc.replies.map((reply) => reply.supplier),
    }));
  },

  quotationGroupDetail(group) {
    const name = [group.category, group.location].filter(Boolean).join(" at ");
    return `${name || "Items"} → ${group.suppliers.join(", ") || "Buyer to invite suppliers"}`;
  },

  quotationSplitReason(groups) {
    if (groups.length < 2) return "";
    const differentPlaces = new Set(groups.map((group) => group.location)).size > 1;
    const differentCategories = new Set(groups.map((group) => group.category)).size > 1;
    const count = plural(groups.length, "quotation request");
    return differentPlaces ? `Split into ${count} by ${differentCategories ? "item group and delivery place" : "delivery place"}.`
      : differentCategories ? `Split into ${count} because different suppliers serve these item groups.`
        : `${count} linked to this purchase request.`;
  },

  async sendRfqs(button, rfqs, note, refresh, records) {
    const groups = records.flatMap((record) => this.quotationGroups(record));
    const byNumber = new Map(groups.map((group) => [group.no, group]));
    const reason = records.length === 1 ? this.quotationSplitReason(groups) : "";
    const message = reason || (rfqs.length > 1 ? "Each request goes to the suppliers for its items and delivery place." : "");
    if (!await UI.confirmAction({ title: `Send ${plural(rfqs.length, "quotation request")}?`,
      message: [message, "The invited suppliers will be asked to quote."].filter(Boolean).join(" "),
      links: rfqs.map((no) => ({ href: `#/rfqs/${encodeURIComponent(no)}`, label: no,
        detail: byNumber.has(no) ? this.quotationGroupDetail(byNumber.get(no)) : "" })),
      confirmLabel: "Send RFQ" })
      || !button.isConnected) return;
    const res = await this.send(button, "/api/rfqs/confirm-send", { rfqs }, note, "Quotation requests could not be sent.");
    if (!res.ok) {
      UI.toast(note?.textContent || "Quotation requests could not be sent.", "error");
      return;
    }
    const sent = res.data.results.filter((doc) => doc.status === "sent");
    const refused = res.data.results.filter((doc) => doc.status !== "sent");
    if (sent.length) {
      const href = sent.length === 1 ? `#/rfqs/${encodeURIComponent(sent[0].rfq_no)}` : "#/rfqs";
      UI.toast(`${sent.map((doc) => doc.rfq_no).join(", ")} sent · Waiting for supplier quotes${refused.length ? ` · ${refused.length} could not be sent` : ""}`,
        refused.length ? "warning" : "success", href);
    }
    if (sent.length) await refresh();
    if (refused.length) {
      const message = refused.map((doc) => doc.reason || `${doc.rfq_no} could not be sent`).join(" · ");
      if (note?.isConnected) note.textContent = message;
      else UI.toast(message, "warning");
    }
  },

  nextStep(r) {
    if (r.next) return r.next;
    if (r.next_step) return r.next_step;
    if (r.status === "draft" && r.owner_name) return `Waiting for ${r.owner_name} to submit`;
    if (Auth.can("rfq.create", "rfq.send")) {
      const sendable = this.sendableRfqs(r);
      if (sendable.length) return `Send ${plural(sendable.length, "quotation request")}`;
      const { quote, compare } = this.quotationActions(r);
      if (quote.length) {
        const waiting = [...new Set(quote.flatMap((doc) => doc.replies
          .filter((reply) => ["Sent", "Viewed"].includes(reply.state)).map((reply) => reply.supplier)))];
        return waiting.length ? `Enter quotes from ${plural(waiting.length, "supplier")}` : "Enter supplier quotes";
      }
      if (compare.length) return "Compare supplier quotes";
    }
    if (r.order_due && ["sent", "acknowledged", "part_received"].includes(r.status)) {
      return `Delivery due ${UI.date(r.order_due, { short: true })}`;
    }
    if (["received", "closed"].includes(r.status)) return "View activity";
    return ({
      request: r.status === "returned" ? "Review and resubmit" : "Submit request",
      approval: r.waiting_for ? `Waiting for ${r.waiting_for}` : "Waiting for approval",
      sourcing: r.approval?.can_source || (r.status === "approved" && Auth.can("rfq.create"))
        ? "Choose how to buy" : "Buyer to choose how to buy",
      quotation: "Check the quotation requests",
      order: "Follow the purchase order", ended: "View activity",
    })[this.stageOf(r)] || "View activity";
  },

  /** A request opens as its full page, never a half-page panel: the lists, the dashboards and the inbox all come here. */
  previewRequest(key, opener, { row = this.rows?.find((r) => r.id === key) } = {}) {
    window.location.hash = row?.material ? this.materialHref(key) : this.requestHref(key);
  },

  sourcingDestination(result) {
    const rfqs = result.rfqs || [];
    return {
      message: rfqs.length ? "Buyer to review the quotation requests" : result.manual ? "Buyer to review the remaining items" : "Eligible items move to ordering",
      documents: rfqs.map((no) => ({ no })),
      href: rfqs.length ? `#/rfqs/${encodeURIComponent(rfqs[0])}` : "",
    };
  },

  async actOnSelected(action, requests) {
    const note = document.getElementById("reqBulkNote");
    const refused = [];
    const completed = [];
    if (action === "approve") {
      const res = await API.postJSON("/api/requisitions/bulk-approve", { requests });
      if (!res.ok) throw new Error(this.failWords(res, "Requests could not be approved."));
      for (const no of res.data.approved) completed.push({ no, next: res.data.next?.[no] });
      Object.entries(res.data.refused || {}).forEach(([id, why]) => refused.push(`${id} (${why})`));
    } else {
      for (const id of requests) {
        const path = encodeURIComponent(id);
        try {
          const request = await API.getRequisition(path);
          if (!request.approval?.can_source) {
            refused.push(`${id} (no items ready for a buying route)`);
            continue;
          }
          const res = await API.postJSON(`/api/requisitions/${path}/source`, {});
          if (res.ok) {
            completed.push({ no: id, next: res.data.next || this.sourcingDestination(res.data) });
          } else refused.push(`${id} (${this.failWords(res, "Could not choose a buying route")})`);
        } catch (error) {
          refused.push(`${id} (${error.message || "Could not choose a buying route"})`);
        }
      }
    }
    const outcome = (next) => action === "source" ? "Buying routes chosen" : next?.status === "approved" ? "approved" : "approval recorded";
    if (completed.length) {
      const first = completed[0];
      UI.actionToast({ number: first.no, outcome: outcome(first.next), next: first.next,
        detail: completed.length > 1 ? `${plural(completed.length - 1, "more request")} updated` : "",
        href: action === "source" && first.next?.href ? first.next.href : this.highlightHref(first.no),
        kind: refused.length ? "warning" : "success" });
    }
    if (!note?.isConnected) return;
    await this.loadList();
    note.innerHTML = '<ul class="u-list">' + completed.map(({ no, next }) => `<li>${UI.documentNumber(no, { href: this.highlightHref(no) })}
      · ${outcome(next)}${next?.message ? ` · ${this.esc(next.message)}` : ""}${next?.next_owner ? ` · ${this.esc(next.next_owner)}` : ""}</li>`)
      .concat(refused.map((message) => `<li>${this.esc(message)}</li>`)).join("") + "</ul>";
  },

  // The New request screen: pick items from the catalogue, say how many, by when, and where. Saved as a draft.
  /** The stock at a place, for the form's one warning before Save (S18). A refused read simply shows no warning. */
  async loadStock(code) {
    const loading = this.stockRequest = Symbol();
    this.stock = new Map();
    this.stockPlace = "";
    if (!code) return;
    const inv = await API.getJSON(`/api/inventory?location=${encodeURIComponent(code)}`).catch(() => null);
    if (!inv || this.stockRequest !== loading) return;
    this.stock = new Map((inv.lines || []).map((line) => [line.item_code, line]));
    this.stockPlace = ((this.formLocations || []).find((l) => l.code === code) || {}).name || code;
  },

  costCentreOptions() {
    const centres = this.formCostCentres || [];
    return `<option value="">${centres.length ? "Use department default" : "No cost centre set for your department"}</option>${centres.map((c) => `<option value="${this.esc(c.code)}">${this.esc(c.name || c.code)}</option>`).join("")}`;
  },

  /** Cost-centre choices for a split stay at the line's delivery place. */
  allocationCostCentreOptions(place) {
    const centres = (this.formCostCentres || []).filter((c) => c.location_code === place);
    return `<option value="">Choose cost centre…</option>${centres.map((c) => `<option value="${this.esc(c.code)}">${this.esc(c.name || c.code)}</option>`).join("")}`;
  },

  availability(row) {
    const box = row.querySelector(".req-avail");
    const item = row.querySelector(".req-item-code");
    if (!box || !item) return;
    const line = item.value ? this.stock.get(item.value) : null;
    if (!line) {
      box.hidden = true;
      box.textContent = "";
      return;
    }
    box.textContent = `${this.quantity(line.on_hand, line.uom)} on hand · ${this.quantity(line.on_order, line.uom)} on order · ${this.stockPlace}`;
    box.hidden = false;
  },

  showEstimate(entry, rows, eligible, result, items) {
    const estimates = new Map(eligible.map((row, index) => [row, result?.lines?.[index]]));
    for (const row of rows) {
      const item = estimates.get(row);
      row.querySelector("[data-req-rate]").innerHTML = item ? UI.wholeMoney(item.rate) + UI.tableText(item.basis, "cell-muted") : "—";
      row.querySelector("[data-req-value]").textContent = item ? UI.wholeMoney(item.value) : "—";
      this.availability(row);
      const qty = row.querySelector(".req-qty");
      qty.dataset.estimateWarning = item?.warning || "";
      if (item?.warning) UI.fieldError(qty, item.warning);
      if (item) {
        const status = row.querySelector(".req-avail");
        status.hidden = false;
        if (item.free_stock != null) status.insertAdjacentHTML("beforeend", " " + UI.statusChip(`${UI.quantity(item.free_stock, item.stock_uom)} free`, "done"));
        if (item.basis?.startsWith("contract ")) status.insertAdjacentHTML("beforeend", " " + UI.statusChip(
          [item.supplier, item.basis, UI.wholeMoney(item.rate)].filter(Boolean).join(" · "), "info"));
      }
    }
    const facts = (result?.lines || []).map((line) => [[line.item, UI.estimateSource(line.basis)].filter(Boolean).join(" · "), UI.wholeMoney(line.value)]);
    const budget = (result?.budget || []).map((row) => [`${row.name || "Budget"} · ${row.account}`, `${formatQty(row.used_pct)}% used · ${formatQty(row.after_pct)}% if bought`]);
    const offers = [...estimates].filter(([row, line]) => line?.free_stock != null && !items.get(row.querySelector(".req-item").value)?.direct_purchase);
    entry.querySelector("[data-req-estimate]").innerHTML = UI.card({
      title: "Estimate",
      body: facts.length ? UI.facts([...facts, ["Estimated GST", UI.money(result.gst, true)], ["Total if bought", UI.money(result.total, true)],
        ...(budget.length ? budget : [["Budget", "No budget set for these items"]])].map(([label, value]) => [label, this.esc(value)]))
        : UI.recordEmpty("Add an item and a quantity to see the estimate"),
    }) + UI.insight({ summary: offers.length ? offers.map(([, line]) =>
      `${line.item} has ${UI.quantity(line.free_stock, line.stock_uom)} free at the selected location. The store checks availability when you save.`).join(" ") : "No stock held for these items at the selected location" });
  },

  async renderForm(container) {
    const head = `<div class="page-header">${this.backLink()}<h1>New request</h1></div>`;
    container.innerHTML = `${head}<div data-request-loading>${UI.skeletonRows(3, "Loading request form")}</div>`;
    const pending = container.querySelector("[data-request-loading]");
    let form;
    try {
      form = await API.getJSON("/api/requisition-form");
    } catch (err) {
      if (!pending.isConnected) return;
      container.innerHTML = err?.status === 403 || /\((401|403)\)/.test(String(err && err.message))
        ? `${head}${UI.emptyState({ title: "Your role does not raise requests", text: "Requests are raised by the people who need the goods.", icon: "ti-lock", actions: '<a class="btn btn-sm" href="#/requisitions">Back to Requests</a>' })}`
        : `${head}${UI.errorState({ title: "The request form could not load", text: "Reload the page to try again." })}`;
      return;
    }
    if (!pending.isConnected) return;
    this.formLocations = form.locations || [];
    this.formCostCentres = form.cost_centres || [];
    this.stock = new Map();
    this.stockPlace = "";
    const itemName = (item) => `${item.name} (${item.code})`;
    const items = new Map(form.items.map((item) => [itemName(item), item]));
    const options = () => form.items.map((item) => {
      const stock = this.stock.get(item.code);
      return {
        label: itemName(item),
        detail: [UI.unit(item.uom), stock ? `${this.quantity(stock.on_hand, stock.uom)} on hand`
          : item.direct_purchase ? "" : "No stock figures for this location"].filter(Boolean).join(" · "),
      };
    });
    const canAllocate = Auth.can("request.allocate");
    const row = () => `<div class="req-line u-mb-3">
        <div class="req-entry-fields" style="grid-template-columns:minmax(0,3fr) minmax(0,1.2fr) minmax(0,1fr) minmax(0,1fr) auto">
          <div class="req-picker">
            <label><span class="sr-only">Item</span><input class="req-item" autocomplete="off" placeholder="Search items"></label>
            <ul class="req-picker-options" hidden></ul><input type="hidden" class="req-item-code">
          </div>
          <label class="req-quantity"><span class="sr-only">Quantity</span>
            <input class="req-qty" type="number" min="0.0001" step="any" inputmode="decimal" aria-label="Quantity" placeholder="0">
            <span class="req-uom cell-muted" aria-label="Unit">—</span>
          </label>
          <div class="num" data-req-rate>—</div><div class="num" data-req-value>—</div>
          <button type="button" class="icon-btn req-remove" title="Remove item" aria-label="Remove item"><i class="ti ti-trash" aria-hidden="true"></i></button>
        </div>
        ${canAllocate ? `<details class="req-allocation u-mt-2" hidden>
          <summary>Split across cost centres</summary>
          <div class="cell-muted u-mt-2">Percentages must total 100%.</div>
          <label class="u-mt-2">Split by<select class="req-split-mode"><option value="pct">Percentage</option><option value="qty">Quantity</option></select></label>
          <div class="req-parts u-stack u-mt-2"></div>
          <button type="button" class="btn btn-sm req-add-part u-mt-2">Add cost centre</button>
        </details>` : ""}
        <div class="req-avail cell-muted u-mt-2" role="status" hidden></div>
      </div>`;
    const maySubmit = Auth.can("request.submit");
    container.innerHTML = `${head}
      <form id="requestEntry" class="card" novalidate>
        <div class="card-body doc-layout">
          <div class="doc-main">
          ${UI.formSection("Request details", `<div class="buying-form-facts">
            ${UI.filterDateField({ label: "Needed by", name: "need_by", value: form.need_by })}
            <label class="field">Deliver to<select id="reqLoc">${form.locations.length > 1 && !form.location ? '<option value="">Choose…</option>' : ""}${form.locations.map((l) => `<option value="${this.esc(l.code)}"${l.code === form.location ? " selected" : ""}>${this.esc(l.name)}</option>`).join("")}</select></label>
            <label class="field">Cost centre<select id="reqCostCentre">${this.costCentreOptions()}</select></label>
            <label class="field">Priority<select id="reqPriority"><option value="">Normal</option><option value="urgent">Urgent</option><option value="emergency">Emergency (a line has stopped)</option></select></label>
          </div><label class="field u-mt-3">Purpose<span id="reqWhyHint" class="cell-muted"> (optional)</span><textarea id="reqWhy" rows="2"></textarea></label>`)}
          ${UI.formSection("Items", `<div class="req-entry-fields req-entry-labels" style="grid-template-columns:minmax(0,3fr) minmax(0,1.2fr) minmax(0,1fr) minmax(0,1fr) 2rem" aria-hidden="true"><strong>Item</strong><strong>Quantity</strong><strong class="num">Rate</strong><strong class="num">Amount</strong></div>
            <div id="reqLines">${row()}</div><div class="req-row-controls">
              <button type="button" class="btn btn-sm" id="addLine">Add item</button>
              <div id="reqUndoRow" class="u-row" hidden><span id="reqUndoMessage" class="cell-muted" role="status"></span>
                <button type="button" class="btn btn-ghost btn-sm" id="reqUndo">Undo</button></div>
            </div>`)}
          ${UI.formSection("Attachments", '<label class="field">Add file<input type="file" id="reqAttachments" multiple></label><div data-req-attachments></div>')}
          </div>
          <aside class="doc-side u-stack" data-req-estimate>${UI.card({ title: "Estimate", body: UI.recordEmpty("Add an item and a quantity to see the estimate") })}</aside>
        </div>
        <footer class="req-form-footer">
          <div class="note-line" id="reqNote" role="status"></div>
          <div class="cell-muted" data-req-draft-state></div>
          ${UI.formActions({
            primary: maySubmit ? '<button type="submit" class="btn btn-primary" id="reqSubmit">Submit for approval</button>' : '<button type="submit" class="btn btn-primary" id="reqSave">Save as draft</button>',
            secondary: `<a class="btn" href="#/requisitions">Cancel</a>${maySubmit ? '<button type="button" class="btn" id="reqSave">Save as draft</button>' : ""}`,
          })}
        </footer>
      </form>`;
    const entry = container.querySelector("#requestEntry");
    const need = entry.elements.need_by;
    const location = entry.querySelector("#reqLoc");
    const centre = entry.querySelector("#reqCostCentre");
    const reason = entry.querySelector("#reqWhy");
    const priority = entry.querySelector("#reqPriority");
    const syncPriority = () => {
      const emergency = priority.value === "emergency";
      reason.required = emergency;
      entry.querySelector("#reqWhyHint").textContent = emergency ? " (say what has stopped)" : " (optional)";
    };
    priority.onchange = syncPriority;
    const note = entry.querySelector("#reqNote");
    const attachments = entry.querySelector("#reqAttachments");
    let attached = [];
    const showAttachments = () => {
      const box = entry.querySelector("[data-req-attachments]");
      box.innerHTML = attached.map((file) => `<div class="u-row">${UI.tableText(file.name)} <button type="button" class="btn btn-sm" data-remove-file="${this.esc(file.id)}" aria-label="Remove ${this.esc(file.name)}">Remove</button></div>`).join("");
      box.querySelectorAll("[data-remove-file]").forEach((button) => button.onclick = () => {
        attached = attached.filter((file) => String(file.id) !== button.dataset.removeFile);
        showAttachments();
        autosave();
      });
    };
    const { tenant, user_id: user } = Auth.me || {};
    const draftKey = tenant && user != null ? `procureos.requestDraft:${tenant}:${user}` : "";
    const lines = entry.querySelector("#reqLines");
    const undo = entry.querySelector("#reqUndo");
    const undoRow = entry.querySelector("#reqUndoRow");
    let removed = null;
    const pickers = new WeakMap();
    const wire = (el) => {
      const item = el.querySelector(".req-item");
      const split = el.querySelector(".req-allocation");
      const setItem = () => {
        const choice = items.get(item.value);
        const code = el.querySelector(".req-item-code");
        const changed = choice && el.dataset.chosenItem !== choice.code;
        if (choice) el.dataset.chosenItem = choice.code;
        code.value = choice?.code || "";
        el.querySelector(".req-uom").textContent = UI.unit(choice?.uom) || "—";
        const input = el.querySelector(".req-qty");
        input.required = Boolean(choice);
        input.min = choice?.whole_quantity ? "1" : "0.0001";
        input.step = choice?.whole_quantity ? "1" : "0.0001";
        input.max = form.max_quantity || "";
        input.dataset.unit = choice?.uom || "";
        input.dataset.estimateWarning = "";
        if (input.value) input.onblur?.();
        if (split) {
          split.hidden = !choice?.direct_purchase;
          if (changed) {
            split.open = false;
            split.querySelector(".req-parts").replaceChildren();
          }
        }
        this.availability(el);
      };
      pickers.set(el, UI.bindTypeAhead(item, el.querySelector(".req-picker-options"), options));
      item.oninput = () => { setItem(); if (items.has(item.value)) UI.fieldError(item); };
      item.onblur = () => UI.fieldError(item, item.value && !items.has(item.value) ? "Choose an item from the list." : "");
      const qty = el.querySelector(".req-qty");
      qty.onblur = () => {
        const message = quantityError(qty, { unit: qty.dataset.unit, optional: !qty.required });
        if (!message && qty.dataset.estimateWarning) {
          UI.fieldError(qty, qty.dataset.estimateWarning);
          return qty.dataset.estimateWarning;
        }
        return message;
      };
      qty.oninput = () => {
        qty.dataset.estimateWarning = "";
        if (qty.value || qty.validity.badInput || qty.hasAttribute("aria-invalid")) qty.onblur();
      };
      el.querySelector(".req-remove").onclick = () => {
        const next = el.nextElementSibling;
        el.remove();
        removed = { el, next, blank: lines.children.length ? null : addLine() };
        entry.querySelector("#reqUndoMessage").textContent = item.value ? `${item.value} removed` : "Item removed";
        undoRow.hidden = false;
        undo.focus();
        autosave();
      };
      if (split) {
        const parts = split.querySelector(".req-parts");
        const addPart = () => {
          const mode = split.querySelector(".req-split-mode").value;
          const label = mode === "qty" ? "Quantity" : "Percentage";
          parts.insertAdjacentHTML("beforeend", `<div class="form-grid req-part" style="grid-template-columns:repeat(auto-fit,minmax(min(100%,130px),1fr));">
            <label>Cost centre<select class="req-part-centre">${this.allocationCostCentreOptions(location.value)}</select></label>
            <label>${label}<input class="req-part-share" type="number" min="0" step="any" inputmode="decimal" aria-label="${label}"></label>
            <button type="button" class="btn btn-ghost btn-sm req-part-remove" aria-label="Remove cost-centre part">Remove</button>
          </div>`);
          parts.lastElementChild.querySelector(".req-part-remove").onclick = (event) => { event.currentTarget.closest(".req-part").remove(); autosave(); };
        };
        split.querySelector(".req-add-part").onclick = () => { addPart(); autosave(); };
        split.querySelector(".req-split-mode").onchange = () => {
          const old = [...parts.querySelectorAll(".req-part")].map((part) => part.querySelector(".req-part-centre").value);
          parts.innerHTML = "";
          old.forEach((centre) => {
            addPart();
            parts.lastElementChild.querySelector(".req-part-centre").value = centre;
          });
        };
      }
      setItem();
    };
    const readLines = () => [...lines.querySelectorAll(".req-line")].map((line) => ({
      item: line.querySelector(".req-item").value,
      qty: line.querySelector(".req-qty").value,
      mode: line.querySelector(".req-split-mode")?.value,
      parts: [...line.querySelectorAll(".req-part")].map((part) => [
        part.querySelector(".req-part-centre").value, part.querySelector(".req-part-share").value,
      ]),
    }));
    let dirty = false;
    const leaving = new AbortController();
    window.addEventListener("hashchange", () => {
      if (dirty) UI.toast("Your unsaved request is kept on this browser.", "info", "#/requisitions/new");
      leaving.abort();
    }, { once: true, signal: leaving.signal });
    window.addEventListener("beforeunload", (event) => {
      if (!entry.isConnected || !dirty) return;
      event.preventDefault();
      event.returnValue = "";
    }, { signal: leaving.signal });
    let estimateTimer;
    let estimateTurn = 0;
    const scheduleEstimate = () => {
      const turn = ++estimateTurn;
      clearTimeout(estimateTimer);
      estimateTimer = setTimeout(async () => {
        if (!entry.isConnected) return;
        const rows = [...lines.querySelectorAll(".req-line")];
        const eligible = rows.filter((el) => el.querySelector(".req-item-code").value && Number(el.querySelector(".req-qty").value) > 0);
        const query = new URLSearchParams({ location: location.value });
        if (rows.some((el) => el.querySelector(".req-part"))) query.set("split_allocations", "true");
        else if (centre.value) query.set("cost_centre", centre.value);
        eligible.forEach((el) => query.append("lines", el.querySelector(".req-item-code").value + ":" + el.querySelector(".req-qty").value));
        const result = eligible.length && location.value ? await API.getJSON(`/api/requisition-form/estimate?${query}`).catch(() => null) : null;
        if (entry.isConnected && turn === estimateTurn) this.showEstimate(entry, rows, eligible, result, items);
      }, 250);
    };
    const autosave = () => {
      dirty = true;
      scheduleEstimate();
      if (!draftKey || !entry.isConnected) return;
      try { sessionStorage.setItem(draftKey, JSON.stringify({
        need: need.value, location: location.value, centre: centre.value, reason: reason.value, priority: priority.value, lines: readLines(), attached,
      }));
        entry.querySelector("[data-req-draft-state]").textContent = "Draft saved on this browser";
      } catch { /* Storage may be disabled. */ }
    };
    const addLine = () => {
      lines.insertAdjacentHTML("beforeend", row());
      const line = lines.lastElementChild;
      wire(line);
      return line;
    };
    undo.onclick = () => {
      if (!removed) return;
      const { el, next, blank } = removed;
      if (blank && !blank.querySelector(".req-item").value && !blank.querySelector(".req-qty").value) blank.remove();
      lines.insertBefore(el, next?.parentElement === lines ? next : null);
      this.availability(el);
      undoRow.hidden = true;
      removed = null;
      el.querySelector(".req-item").focus();
      autosave();
    };
    wire(lines.firstElementChild);
    let draft = null;
    try { draft = draftKey && JSON.parse(sessionStorage.getItem(draftKey)); } catch { /* Start with the form defaults. */ }
    const refreshStock = async () => {
      await this.loadStock(location.value);
      if (!entry.isConnected) return;
      lines.querySelectorAll(".req-line").forEach((line) => {
        pickers.get(line)?.();
        this.availability(line);
      });
    };
    if (draft?.lines?.length) {
      attached = draft.attached || [];
      showAttachments();
      location.value = draft.location;
      centre.value = this.formCostCentres.some((c) => c.code === draft.centre) ? draft.centre : "";
      need.value = draft.need;
      reason.value = draft.reason;
      priority.value = draft.priority || "";
      syncPriority();
      draft.lines.forEach(({ item, qty, mode, parts }, i) => {
        const line = i === 0 ? lines.firstElementChild : addLine();
        const picker = line.querySelector(".req-item");
        picker.value = item;
        picker.oninput();
        line.querySelector(".req-qty").value = qty;
        if (canAllocate && !line.querySelector(".req-allocation").hidden && parts.length) {
          line.querySelector(".req-split-mode").value = mode;
          parts.forEach(([code, share]) => {
            line.querySelector(".req-add-part").onclick();
            const part = line.querySelector(".req-parts").lastElementChild;
            part.querySelector(".req-part-centre").value = code;
            part.querySelector(".req-part-share").value = share;
          });
        }
      });
      autosave();
    } else {
      const params = Router.context?.params || {};
      const item = form.items.find((candidate) => candidate.code === params.item);
      if (item && /^\d+(?:\.\d{1,4})?$/.test(params.qty || "") && Number(params.qty) > 0) {
        if (form.locations.some((place) => place.code === params.location)) {
          location.value = params.location;
        }
        if (/^\d{4}-\d{2}-\d{2}$/.test(params.need || "") && params.need >= businessToday()) need.value = UI.filterDateText(params.need);
        const picker = lines.querySelector(".req-item");
        picker.value = itemName(item);
        picker.oninput();
        lines.querySelector(".req-qty").value = params.qty;
        autosave();
      }
    }
    refreshStock();
    entry.querySelector("#addLine").onclick = () => { addLine().querySelector(".req-item").focus(); autosave(); };
    entry.addEventListener("input", autosave);
    entry.addEventListener("change", autosave);
    need.onblur = () => {
      const date = UI.filterDate(need.value);
      const last = form.latest_need_by;
      const today = businessToday();
      const message = !date ? "Enter a date such as 1 Dec 2026."
        : last && (date < today || date > last) ? `Choose a date from ${UI.date(today)} to ${UI.date(last)}.` : "";
      UI.fieldError(need, message);
      if (date && !message) { need.value = UI.filterDateText(date); autosave(); }
      return message;
    };
    location.addEventListener("change", () => {
      lines.querySelectorAll(".req-part-centre").forEach((select) => {
        const previous = select.value;
        select.innerHTML = this.allocationCostCentreOptions(location.value);
        if ([...select.options].some((option) => option.value === previous)) select.value = previous;
      });
      refreshStock();
    });
    const save = entry.querySelector("#reqSave");
    const submitButton = entry.querySelector("#reqSubmit");
    const buttons = [save, submitButton].filter(Boolean);
    const persist = async (submit) => {
      if (buttons.some((button) => button.disabled)) return;
      note.textContent = "";
      const date = UI.filterDate(need.value);
      if (need.onblur() || !date) { need.focus(); return; }
      for (const input of lines.querySelectorAll(".req-item")) {
        if (input.value && !items.has(input.value)) { input.onblur(); input.focus(); return; }
      }
      for (const qty of lines.querySelectorAll(".req-qty")) {
        if (qty.onblur()) { qty.focus(); return; }
      }
      const picked = [...lines.querySelectorAll(".req-line")].map((el) => {
        const line = { item_code: el.querySelector(".req-item-code").value, qty: el.querySelector(".req-qty").value };
        const parts = el.querySelectorAll(".req-part");
        if (parts.length) {
          const mode = el.querySelector(".req-split-mode").value;
          line.allocation_unit = mode;
          line.allocations = [...parts].map((part) => ({
            cost_centre_code: part.querySelector(".req-part-centre").value,
            [mode]: part.querySelector(".req-part-share").value,
          }));
        }
        return line;
      }).filter((l) => l.item_code || l.qty);
      if (!picked.length) { note.textContent = "Choose at least one item."; return; }
      if (picked.some((l) => !l.item_code || !(Number(l.qty) > 0))) { note.textContent = "Every line needs an item and a quantity above zero."; return; }
      if (picked.some((l) => l.allocations && (l.allocations.length < 2 || l.allocations.some((a) => !a.cost_centre_code || !a[l.allocation_unit]) || new Set(l.allocations.map((a) => a.cost_centre_code)).size !== l.allocations.length))) {
        note.textContent = "Add at least two parts; choose a cost centre and a share for each, using each cost centre once.";
        return;
      }
      const requestLines = picked.map(({ allocation_unit, ...line }) => line);
      buttons.forEach((button) => { button.disabled = true; });
      try {
        const files = [...attachments.files];
        const uploaded = new DataTransfer();
        for (const [index, file] of files.entries()) {
          const data = new FormData();
          data.append("file", file);
          const result = await API.postForm("/api/files", data);
          if (!result.ok) {
            files.slice(index).forEach((remaining) => uploaded.items.add(remaining));
            attachments.files = uploaded.files;
            note.textContent = this.failWords(result, `Could not attach ${file.name}.`);
            return;
          }
          attached.push({ id: result.data.id, name: file.name });
          const remaining = new DataTransfer();
          files.slice(index + 1).forEach((pending) => remaining.items.add(pending));
          attachments.files = remaining.files;
          showAttachments();
          autosave();
        }
        const res = await API.postJSON("/api/requisitions", {
          lines: requestLines, need_by: date, location: location.value || null,
          reason: reason.value, priority: priority.value || null, cost_centre: centre.value || null, attachment_ids: attached.map((file) => file.id),
        });
        if (res.ok) {
          // keep every number the save made: a stocked need can make a material request but no purchase request
          const requests = res.data.request_nos || (res.data.id ? [res.data.id] : []);
          const material = res.data.material_request_nos || [];
          const saved = [
            requests.length ? `${plural(requests.length, "request")} ${requests.join(", ")}` : "",
            material.length ? `${plural(material.length, "material request")} ${material.join(", ")}` : "",
          ].filter(Boolean).join(" · ");
          dirty = false;
          try { if (draftKey) sessionStorage.removeItem(draftKey); } catch { /* Storage may be disabled. */ }
          const failures = [];
          const destinations = [];
          if (submit) {
            for (const id of requests) {
              const path = encodeURIComponent(id);
              try {
                const draft = await API.getRequisition(path);
                if (!["draft", "returned"].includes(draft.status)) {
                  destinations.push(this.nextStep(draft));
                  continue;
                }
                if (!draft.approval?.can_submit) {
                  failures.push(`${id} needs review`);
                  continue;
                }
                const result = await API.postJSON(`/api/requisitions/${path}/submit`, {});
                if (!result.ok) failures.push(`${id}: ${this.failWords(result, "Review before submitting.")}`);
                else if (result.data.status === "held") failures.push(`${id} held: ${result.data.reason || "it needs a person to review it"}`);
                else if (result.data.next?.message) destinations.push([result.data.next.message, result.data.next.next_owner].filter(Boolean).join(" · "));
              } catch {
                failures.push(`${id} could not be submitted`);
              }
            }
          }
          if (!entry.isConnected) return;
          if (material.length && Auth.can("request.view_own")) {
            const records = await Promise.all(material.map((no) => this.getMaterial(no).catch(() => null)));
            for (const record of records) destinations.push(record ? this.materialRow(record).next : "Track material needs");
          }
          if (!entry.isConnected) return;
          const words = [`${submit && requests.length && !failures.length ? "Submitted" : "Saved"} ${saved}`,
            ...new Set(destinations), ...failures].join(" · ");
          const target = requests.length ? `#/requisitions/${encodeURIComponent(requests[0])}`
            : material.length && Auth.can("request.view_own") ? this.materialHref(material[0])
              : material.length && Auth.can("material.manage") ? `#/material-requests/${encodeURIComponent(material[0])}` : "#/requisitions";
          if (requests.length || material.length) this.rememberView("all");
          UI.toast(words, failures.length ? "warning" : "success", requests.length ? this.highlightHref(requests[0]) : target);
          window.location.hash = target;
          return;
        }
        note.textContent = this.failWords(res, "The request was not saved.");
      } catch {
        note.textContent = "The request was not saved. Check the connection and try again.";
      } finally {
        buttons.forEach((button) => { button.disabled = false; });
      }
    };
    entry.onsubmit = (event) => { event.preventDefault(); persist(Boolean(submitButton)); };
    if (submitButton) save.onclick = () => persist(false);
  },

  // Shows what the stock check would create and how each request would be approved, and only does it when the person confirms.
  async previewReplenishment() {
    const panel = document.getElementById("replenishPanel");
    const button = document.getElementById("replenishBtn");
    if (!panel) return;
    panel.innerHTML = `<div class="panel u-mb-3">${UI.loadingState(2, "Checking stock levels…")}</div>`;
    if (button) button.disabled = true;
    try {
      const r = await API.runReplenishment(true);
      if (!document.getElementById("replenishPanel")) return;
      const skipped = Object.entries(r.skipped || {});
      const routes = [
        r.auto_approved ? `${r.auto_approved} approve${r.auto_approved === 1 ? "s" : ""} automatically` : "",
        r.needs_approval ? `${r.needs_approval} need${r.needs_approval === 1 ? "s" : ""} a person's approval` : "",
        r.blocked ? `${r.blocked} cannot be routed` : "",
      ].filter(Boolean).join(", ");
      const blocked = r.requests.filter((q) => q.route_kind === "blocked");
      panel.innerHTML = `
        <div class="panel u-mb-3">
          <div class="panel-title">Stock check</div>
          ${r.requests.length
            ? `<p class="cell-muted u-mt-0 u-mb-2">
                 ${plural(r.line_count, "item")} at or below their reorder point would become
                 ${plural(r.requests.length, "request")}, about ${UI.money(r.total_value, true)} in all.
               </p>
               <p class="cell-muted u-mt-0 u-mb-3">Of these: ${this.esc(routes)}.</p>`
            : `<p class="cell-muted u-mt-0 u-mb-3">Nothing needs ordering right now.</p>`}
          ${blocked.length
            ? `<div class="note-line">${this.esc(blocked[0].route)}. These stay as drafts.</div>`
            : ""}
          ${skipped.length
            ? `<div class="cell-muted u-mb-3">Left out: ${skipped.map(([why, n]) => `${n} — ${this.esc(why)}`).join("; ")}</div>`
            : ""}
          <div class="btn-row">
            ${r.requests.length ? `<button type="button" class="btn btn-primary btn-sm" id="createDraftsBtn"><i class="ti ti-check" aria-hidden="true"></i>Create and submit</button>` : ""}
            <button type="button" class="btn btn-sm" id="closeReplenishBtn">Close</button>
          </div>
        </div>`;
      document.getElementById("closeReplenishBtn").addEventListener("click", () => { panel.innerHTML = ""; });
      const create = document.getElementById("createDraftsBtn");
      if (create) create.addEventListener("click", () => this.createDrafts());
    } catch {
      panel.innerHTML = `<div class="u-mb-3">${UI.callout("warning", "The stock levels could not be checked", "Nothing was created. Try again in a moment.")}</div>`;
    } finally {
      if (button) button.disabled = false;
    }
  },

  /** How many of the created requests were approved, are waiting for approval, or are still drafts. */
  replenishCounts(requests) {
    return { approved: requests.filter((q) => q.outcome === "approved").length,
      waiting: requests.filter((q) => q.outcome === "submitted").length,
      drafts: requests.filter((q) => !q.outcome) };
  },

  /** The outcome in words. The toast lists only the parts that happened; the panel always gives the first two counts.
   * The reasons for drafts go in brackets only when there are some. */
  replenishWords(requests, forPanel) {
    const { approved, waiting, drafts } = this.replenishCounts(requests);
    const reasons = [...new Set(drafts.map((q) => q.submit_error).filter(Boolean))];
    const left = drafts.length && `${plural(drafts.length, "request")} left as drafts${forPanel && reasons.length ? ` (${reasons.join("; ")})` : ""}`;
    if (forPanel) return [`${approved} approved automatically`, `${waiting} waiting for approval`, left].filter(Boolean).join(", ");
    return [approved && `${approved} approved automatically`, waiting && `${waiting} waiting for approval`, left].filter(Boolean).join(" · ");
  },

  async createDrafts() {
    const panel = document.getElementById("replenishPanel");
    panel.innerHTML = `<div class="panel u-mb-3">${UI.loadingState(2, "Creating the requests…")}</div>`;
    try {
      const r = await API.runReplenishment(false);
      if (!document.getElementById("replenishPanel")) return;
      const { drafts } = this.replenishCounts(r.requests);
      const created = r.requests.filter((q) => q.no);
      const summary = this.replenishWords(r.requests, false);
      const first = created[0];
      UI.toast(first ? `Request ${first.no}${created.length > 1 ? ` and ${created.length - 1} more` : ""} created · ${summary}`
        : "Stock levels checked · No requests created", drafts.some((q) => q.submit_error) ? "warning" : "success",
      first ? this.highlightHref(first.no) : "#/requisitions");
      panel.innerHTML = `<div class="u-mb-3">${UI.callout("success", "", `Created ${plural(r.requests.length, "request")}${r.requests.length ? `: ${this.esc(this.replenishWords(r.requests, true))}` : ""}.`)}
      </div>`;
      await this.loadList();
    } catch {
      panel.innerHTML = `<div class="u-mb-3">${UI.callout("danger", "The requests could not be created", "Reload the list to see whether any were made before trying again.")}</div>`;
    }
  },

  ROUTE_LABEL: { contract: "Contract price", single_source: "Single supplier", emergency: "Emergency buy",
    reorder: "Repeat purchase", rfq: "Ask suppliers for quotes", direct: "Buy directly", manual: "Buy directly", best_vendor: "Best supplier" },

  /** How the line is bought: the route word, and the reason when the route itself does not say it. */
  sourceCell(s) {
    if (!s) return "";
    const rows = [
      ["Buying route", this.esc(this.ROUTE_LABEL[s.route] || this.ROUTE_LABEL[s.method] || "Buyer to choose")],
      ["Company buying rule", s.rule ? this.esc(ruleName(s.rule)) : ""],
      ["Quotes needed", (s.route || s.method) === "rfq" && s.min_quotes != null ? this.esc(plural(s.min_quotes, "quote")) : ""],
      ["Next step", s.agreement === "pending" ? "Waiting for the approver to confirm the route" : ""],
      ["Why this route", UI.documentText(s.reason || "")],
    ];
    return this.detailSection("Buying rule", UI.facts(rows) + (s.checks?.length
      ? `<ul>${s.checks.map((c) => `<li>${this.esc(c.detail)} · ${c.passed ? "Passed" : "Not met"}</li>`).join("")}</ul>` : ""));
  },

  /**
   * Where a line stands, as one of the buying words (`BUYING_STATUS`): { key, suffix, reason, refs }. Its orders come
   * first (paid, invoiced, received, partly received, PO raised; the least advanced of a split line), then its RFQ (to
   * send, sent with the quotes in so far, quotes in to award, award to approve, awarded), then how it is bought (ready for
   * PO on a contract, a safe reorder or an agreed direct buy; RFQ to create), else where the request is (not submitted,
   * waiting for approval). `orders` are the line's orders from the page's sourcing map, when the page has them.
   */
  lineState(l, r, orders = []) {
    const status = String(r.workflow_status || r.status || "").toLowerCase();
    if (l.status === "cancelled" || r.status === "cancelled") return { key: "cancelled" };
    const live = orders.filter((order) => order.status !== "cancelled");
    if (live.length) return this.orderState(live);
    const s = l.source || {};
    if (l.order_status || s.po_no) return this.orderState([{ po_no: s.po_no, status: l.order_status || "sent" }]);
    if (status === "draft") return { key: "not_submitted" };
    if (status === "returned") return { key: "sent_back" };
    if (["pending", "submitted"].includes(status)) return { key: "waiting_approval" };
    if (status === "rejected") return { key: "rejected" };
    const route = r.page?.lines?.[l.line_no]?.route || {};
    const rfqNo = s.rfq_no || route.rfq_no;
    if (rfqNo) return this.rfqState(r, rfqNo);
    if (status !== "approved") return { key: "closed" };
    if (s.method === "rfq") return { key: "rfq_to_create" };
    if (s.method === "direct") return { key: s.agreement === "pending" ? "direct_to_approve" : "ready_for_po" };
    if (s.method === "contract") return { key: "ready_for_po", reason: s.reason || "" };
    if (!s.method && route.step === "Create PO") return { key: "ready_for_po", reason: route.label || "" };
    if (!s.method && route.step === "Create RFQ") return { key: "rfq_to_create", reason: route.label || "" };
    return { key: "to_source", reason: route.label || "" };
  },

  /** A line's orders in one word: the least advanced of them (a line is paid when all its orders are), with their numbers.
   *  Invoiced and Paid follow the goods: an order invoiced before all its goods came is still part received. */
  orderState(orders) {
    const RANK = ["po_to_approve", "po_raised", "part_received", "received", "invoiced", "paid"];
    const one = (order) => {
      if (["received", "closed"].includes(order.status)) return order.invoice === "Paid" ? "paid" : order.invoice ? "invoiced" : "received";
      if (order.status === "part_received") return "part_received";
      return ["draft", "submitted", "pending"].includes(order.status) ? "po_to_approve" : "po_raised";
    };
    const key = RANK[Math.min(...orders.map((order) => RANK.indexOf(one(order))))];
    const refs = orders.filter((order) => order.po_no).map((order) => ({ base: "purchase-orders", no: order.po_no,
      qty: orders.length > 1 && order.qty != null ? formatQty(order.qty) : "" }));
    return { key, refs };
  },

  /** A line's RFQ in one word; "RFQ sent" says how many of the suppliers asked have quoted. */
  rfqState(r, no) {
    const doc = (r.page?.trail?.rfqs || []).find((rfq) => rfq.no === no)
      || r.rfq_work?.find((rfq) => rfq.no === no) || r.related_documents?.find((rfq) => rfq.no === no) || {};
    const refs = [{ base: "rfqs", no }];
    if (doc.status === "draft") return { key: "rfq_to_send", refs };
    if (doc.status === "award_proposed") return { key: "award_to_approve", refs };
    if (doc.status === "awarded") return { key: "awarded", refs };
    if (doc.status === "cancelled") return { key: "to_source", refs: [] };
    const asked = Number(doc.suppliers ?? doc.asked ?? 0);
    const quotes = Number(doc.quotes ?? 0);
    const closed = doc.due_date && doc.due_date < businessToday();
    if (quotes > 0 && (quotes >= asked || closed)) return { key: "quotes_in", refs };
    return { key: "rfq_sent", refs, suffix: asked ? `${quotes} of ${plural(asked, "quote")} in` : "" };
  },

  /** A buying word as the status cell: a chip when someone must act, else plain words; the documents it rests on after it. */
  buyingStatusHtml(state) {
    const word = BUYING_STATUS[state.key] || BUYING_STATUS.closed;
    const text = state.suffix ? `${word.label} · ${state.suffix}` : word.label;
    const chip = UI.statusChip(text, word.tone, { act: Boolean(word.act), reason: state.reason || "" });
    const refs = (state.refs || []).map((ref) => `<span>${this.linkedNumber(ref.base, ref.no)}${ref.qty ? ` (${this.esc(ref.qty)})` : ""}</span>`);
    return refs.length ? `<span class="rq-status">${chip}<span class="rq-status-refs">${refs.join("")}</span></span>` : chip;
  },

  /** Where a line stands, as the status cell of an items table. */
  standCell(l, r, orders = []) {
    return this.buyingStatusHtml(this.lineState(l, r, orders));
  },

  STEP_LABEL: { pending: "Waiting", waiting: "Later", approved: "Approved", rejected: "Rejected", returned: "Returned", cancelled: "Cancelled" },

  actionFields(r, compact = false) {
    const lower = !compact && r.approval?.can_act ? `<div id="lowerBox" class="u-mt-3" hidden>
      <p class="cell-muted u-mt-0 u-mb-2">Approve less than was asked. A quantity can go down, not up. A reason is needed.</p>
      ${(r.lines || []).filter((l) => l.status !== "cancelled").map((l) => `<div class="u-row-between u-mb-2">
        <span>${this.esc(l.name)}</span>
        <span class="u-row"><label class="sr-only" for="lowerQty-${this.esc(l.line_no)}">Quantity of ${this.esc(l.name)}</label>
        <input id="lowerQty-${this.esc(l.line_no)}" type="number" class="lowerQty u-w-input-sm" data-line="${this.esc(l.line_no)}" data-unit="${this.esc(l.uom)}" min="${l.whole_quantity ? "1" : "0.0001"}" max="${this.esc(l.qty)}" step="${l.whole_quantity ? "1" : "0.0001"}" value="${this.esc(formatQty(l.qty))}">
        <span class="cell-muted">${this.esc(UI.unit(l.uom))} of ${this.esc(formatQty(l.qty))}</span></span></div>`).join("")}
      <div class="field"><label for="lowerReason">Reason (required)</label>
      <textarea id="lowerReason" rows="2" placeholder="Reason for reducing the quantity"></textarea></div>
      <button type="button" class="btn btn-primary btn-sm" id="lowerOk">Approve with these quantities</button>
    </div>` : "";
    // held before submitting (demand check) or by the approval check: one callout with the server's reason
    const why = r.held_reason || r.approval?.held_reason;
    const held = !compact && why ? UI.callout("warning", "Held for review, not submitted", this.esc(why)) : "";
    return `${held}<div id="actionNote" class="note-line" role="status"></div>
      <section id="reasonBox" class="u-mt-3" hidden>
        <p id="reasonWhat" class="u-strong u-mt-0 u-mb-2"></p>
        <label class="field" for="reasonText">Reason (required)<textarea id="reasonText" rows="2"></textarea></label>
        <div class="btn-row"><button type="button" class="btn btn-primary btn-sm" id="reasonOk">Confirm</button>
          <button type="button" class="btn btn-sm" id="reasonCancel">Cancel</button></div>
      </section>${lower}`;
  },

  budgetLine(b) {
    const account = [b.gl_code, b.gl_name].filter(Boolean).join(" ");
    const holder = b.level === "cost_centre" ? (b.cost_centre_names ? `cost centre ${b.cost_centre_names.join(", ")}` : b.holder) : b.location_name || b.holder;
    const pct = String(b.used_pct ?? "").replace(/(\.\d*?[1-9])0+$|\.0+$/, "$1");
    return `${["Budget " + account, holder].filter(Boolean).join(", ")}: ${pct ? `${pct}% used after this request` : "usage unavailable"}`;
  },

  budgetSummary(r) {
    // the rule that put the request with its approver, in plain words; the code is on hover (owner, 11 Dec)
    const step = (r.approval?.steps || []).find((s) => s.status === "pending" && s.rule_words) || r.approval;
    const rule = step?.rule_words ? `<p data-approval-rule title="${this.esc(step.rule_label || "")}">${this.esc(step.rule_words)}</p>` : "";
    const routing = rule + (r.approval?.routing ? `<p data-approval-routing>${this.esc(r.approval.routing)}</p>` : "");
    const budgets = (r.approval?.budget || []).filter((b) => b.status !== "unchecked");
    const outside = r.approval?.budget_outside || [];
    if (!budgets.length && !outside.length && !r.approval?.budget_empty) return routing;
    const primary = budgets.find((b) => b.status === "over") || budgets.find((b) => b.status === "warn") || budgets[0];
    const label = primary ? this.budgetLine(primary) : r.approval?.budget_empty || "Budget coverage";
    const warning = primary?.status === "over" ? `Over by ${UI.money(primary.over_by, true)}`
      : primary?.status === "warn" ? "Near the limit" : "";
    const lines = new Map((r.lines || []).map((line) => [line.line_no, line.name]));
    const partsByReason = new Map();
    for (const part of outside) {
      const item = lines.get(part.line_no) || `Item ${part.line_no}`;
      const name = part.part ? `${item} (part ${part.part})` : item;
      if (!partsByReason.has(part.reason)) partsByReason.set(part.reason, []);
      partsByReason.get(part.reason).push(`<li>${this.esc(name)} · ${this.esc(UI.money(part.amount, true))}</li>`);
    }
    const shown = [...partsByReason].map(([reason, parts]) => `<div>${this.esc(reason)}<ul>${parts.join("")}</ul></div>`).join("");
    const accounts = budgets.map((b) => `<div class="req-budget-account">
      <strong>${this.esc(this.budgetLine(b))}</strong>
      ${UI.facts([
        ["Period", this.esc(b.period)], ["Covers", this.esc(b.covers)],
        ["Budget", UI.money(b.budget, true)], ["Held by requests", UI.money(b.held_by_requests, true)],
        ["Held by orders", UI.money(b.held_by_orders, true)], ["Spent", UI.money(b.spent, true)],
        ["Charged to this budget", UI.money(b.requested, true)],
        ["Over the limit", b.status === "over" ? UI.money(b.over_by, true) : ""],
      ])}</div>`).join("");
    return routing + `<details class="req-budget"><summary><span>${this.esc(label)}
      ${primary && r.approval?.budget_preview ? " · Estimate" : ""}
      ${budgets.length > 1 ? ` · +${this.esc(plural(budgets.length - 1, "account"))}` : ""}
      ${warning ? ` <span class="u-warning">· ${this.esc(warning)}</span>` : ""}</span><span class="req-details-label">Details</span></summary>
      <div class="req-detail-content">${accounts}${shown ? `<strong>Outside the budget</strong>${shown}` : ""}</div></details>`;
  },

  forwardHref(f) {
    return `#/forward-buys${f ? `/${encodeURIComponent(f.id)}` : ""}`;
  },

  forwardStatus(f) {
    if (f.status === "accepted") return UI.statusChip("Waiting for approval", "waiting");
    if (f.status === "open") return UI.statusChip("Open", "waiting");
    return statusBadge(f.status);
  },

  forwardNext(f) {
    return ({
      open: "Buyer to review recommendation", accepted: "Approve extra purchase",
      approved: "Track the new request", superseded: "Review the newer recommendation",
    })[f.status] || "View decision";
  },

  forwardInsight(f, embedded = false) {
    const b = f.benchmark || {};
    const summary = `Buy ${this.quantity(f.qty, f.uom)} ahead · estimated saving ${UI.money(f.net_saving, true)} after holding costs`;
    const details = `${f.explanation ? `<p>${UI.documentText(f.explanation)}</p>` : ""}
      ${UI.facts([
        ["Market price", b.price == null ? "" : `${UI.money(b.price, true)} / ${this.esc(UI.unit(b.uom))}`],
        ["Verified by", this.esc(b.verified_by)], ["Effective date", b.effective_date ? UI.date(b.effective_date) : ""],
        ["Rule", this.esc(UI.ruleWords(f.rule))],
        ["Checked by", `Forward-buy check${f.created_at ? ` · ${UI.date(f.created_at)}` : ""}`],
      ])}`;
    return embedded
      ? `<p class="u-mb-2">${UI.documentText(summary)}</p><details class="more"><summary>Forward-buy details</summary>${details}</details>`
      : UI.insight({ recommendation: true, summary, details });
  },

  forwardFacts(f) {
    return [
      ["Source request", this.forwardRequest(f.request_no)],
      ["Location", this.esc(f.location_name || "—")],
      ["Quantity", this.esc(this.quantity(f.accepted_qty ?? f.qty, f.uom))],
      ["Price basis", f.est_price == null ? "" : `Estimated price ${UI.money(f.est_price, true)}`],
      ["Holding cost", UI.money(f.holding_cost, true)], ["Net saving", UI.money(f.accepted_net_saving ?? f.net_saving, true)],
    ];
  },

  forwardRequest(no) {
    if (!no) return "";
    const href = Auth.can("request.view", "audit.view") ? `#/requisitions/${encodeURIComponent(no)}` : "";
    return UI.documentNumber(no, { href });
  },

  forwardActivity(f) {
    const title = { rejected: "Recommendation rejected", declined: "Purchase declined" }[f.status];
    return [
      { title: "Recommendation created", date: f.created_at, detail: "Forward-buy check" },
      ...(f.decided_at ? [{ title: f.status === "rejected" ? title : "Buyer accepted", date: f.decided_at,
        detail: f.decided_by_name }] : []),
      ...(f.approved_at ? [{ title: title || "Purchase approved", date: f.approved_at, detail: f.approved_by_name }] : []),
    ];
  },

  forwardItems(f) {
    const months = f.months || [];
    const columns = [
      { key: "month", label: "Demand month", sort: false },
      { key: "quantity", label: "Quantity", numeric: true, sort: false },
      { key: "price", label: "Expected price", numeric: true, sort: false },
      { key: "saving", label: "Saving per unit", numeric: true, sort: false },
    ];
    return UI.dataTable({ label: "Items", columns, empty: "No projected demand recorded.",
      rows: months.map((m) => ({
        key: m.month,
        cells: {
          month: `<details class="more"><summary>${this.esc(UI.month(m.month))}</summary>${UI.facts([
            ["Item", this.esc(f.item_name || "Item")], ["Quantity to buy", this.esc(this.quantity(m.qty, f.base_uom || f.uom))],
            ["Price basis", "Projected from verified market evidence"], ["Current estimate", UI.money(f.est_price, true)],
          ])}</details>`,
          quantity: this.esc(this.quantity(m.qty, f.base_uom || f.uom)),
          price: UI.money(m.expected_price, true), saving: UI.money(m.net_per_unit, true),
        },
      })),
    });
  },

  forwardFields(f) {
    const buyer = f.can_decide ? `<label>Quantity to buy (${this.esc(UI.unit(f.uom))})
      <input id="fwdQty" type="number" min="1" step="1" max="${this.esc(formatQty(f.qty))}" value="${this.esc(formatQty(f.qty))}"></label>
      <label>Reason (required)<input id="fwdReason"></label>` : "";
    const approver = f.can_approve ? '<label>Note (required to decline)<input id="fwdApproveNote"></label>' : "";
    return `<div class="form-grid">${buyer || approver}</div><p id="fwdNote" class="note-line" role="status"></p>`;
  },

  forwardActions(f) {
    if (f.can_decide) return '<button type="button" class="btn btn-primary" id="fwdAccept">Accept recommendation</button><button type="button" class="btn" id="fwdReject">Reject</button>';
    if (f.can_approve) return '<button type="button" class="btn btn-primary" id="fwdApprove">Approve extra purchase</button><button type="button" class="btn" id="fwdDecline">Decline</button>';
    return "";
  },

  forwardRelated(f) {
    const request = this.forwardRequest(f.new_request_no);
    return `${request ? `<p>Created ${request}</p>` : ""}
      ${f.decision_reason || f.lapse_reason ? `<details class="more"><summary>Decision reason</summary>
        <p>${UI.documentText(f.decision_reason || f.lapse_reason)}</p></details>` : ""}
      ${f.superseded_by ? `<a href="${this.forwardHref({ id: f.superseded_by })}">Open newer recommendation</a>` : ""}`;
  },

  forwardBuyPanel(r) {
    const of = r.forward_buy_of;
    if (of) return `<p class="cell-muted">${UI.documentNumber(`FB-${of.id}`, {
      href: Auth.can("po.create", "price.view", "sourcing.route_approve") ? this.forwardHref(of) : "",
    })} for ${this.forwardRequest(of.anchor_request_no)}, approved by ${this.esc(of.approved_by)}</p>`;
    const f = r.forward_buy;
    if (!f) return "";
    const actions = this.forwardActions(f);
    return UI.card({
      title: "Forward buy",
      body: `${this.forwardInsight(f, true)}${this.forwardItems(f)}${this.forwardRelated(f)}
        ${actions ? this.forwardFields(f) + UI.formActions({ primary: actions }) : ""}`,
    });
  },

  async renderForwardBuys(container, params = {}) {
    if (!Auth.can("po.create", "price.view", "sourcing.route_approve")) {
      container.innerHTML = UI.noAccess({ what: "forward buys" });
      return;
    }
    if (params.id) return this.renderForwardRecord(container, params.id);
    container.innerHTML = `<div class="page-header page-header-row"><h1>Forward buys</h1></div>
      <div class="buying-list-tools"><div id="forwardFilters"></div>
        <div class="table-toolbar"><label class="table-search"><span class="sr-only">Search forward buys</span>
          <input id="listSearch" type="search" value="${this.esc(params.search)}" placeholder="Search forward buys"></label></div>
      </div><div id="tableWrap">${UI.skeletonRows(4, "Loading forward buys")}</div>
      <div id="forwardBuyPreview"></div>`;
    const wrap = container.querySelector("#tableWrap");
    const filter = container.querySelector("#forwardFilters");
    const search = container.querySelector("#listSearch");
    const views = [
      ["open", "Open", (row) => row.status === "open"],
      ["accepted", "Waiting for approval", (row) => row.status === "accepted"],
      ["approved", "Approved", (row) => row.status === "approved"],
      ["all", "All", () => true],
    ];
    let current = params.tab || "open";
    let rows = [];
    let table;
    const draw = () => {
      const selected = views.find(([key]) => key === current) || views.at(-1);
      filter.innerHTML = UI.filterChips({ label: "Forward buy status", items: views.map(([key, label, test]) =>
        ({ key, label, count: rows.filter(test).length, active: key === selected[0] })) });
      UI.bindFilterChips(filter, (key) => {
        current = key;
        Router.rememberFilters({ tab: key });
        draw();
        filter.querySelector(`[data-filter-key="${key}"]`)?.focus();
      });
      const shown = rows.filter(selected[2]);
      if (!shown.length) {
        wrap.innerHTML = '<p class="cell-muted" role="status">No forward buys in this view.</p>';
        table = null;
        return;
      }
      wrap.innerHTML = UI.dataTable({ label: "Forward buys", open: true, minWidth: 625,
        columns: [{ key: "item", label: "Proposal" }, { key: "location", label: "Location" },
          { key: "quantity", label: "Quantity", numeric: true }, { key: "saving", label: "Net saving", numeric: true },
          { key: "status", label: "Status" }, { key: "actions", label: "Action", sort: false }],
        rows: shown.map((f) => {
          const qty = f.accepted_qty ?? f.qty;
          const saving = f.accepted_net_saving ?? f.net_saving;
          return { key: f.id, values: { quantity: qty, saving },
            cells: { item: UI.recordButton(f.item_name || "Item", `FB-${f.id}`), location: this.esc(f.location_name || "—"),
              quantity: this.esc(this.quantity(qty, f.uom)), saving: UI.wholeMoney(saving), status: this.forwardStatus(f),
              actions: '<button type="button" class="btn btn-sm" data-row-open>Open</button>' } };
        }),
      });
      table = UI.bindTable(wrap, { onOpen: (key, opener) => {
        const row = rows.find((f) => String(f.id) === key);
        const panelHost = container.querySelector("#forwardBuyPreview");
        if (!row || panelHost.firstElementChild) return;
        table.select(key);
        const options = { id: "forwardBuyPanel", title: row.item_name || "Forward buy", number: `FB-${key}`,
          href: this.forwardHref(row), status: this.forwardStatus(row) };
        const panel = UI.openPreview(panelHost, { ...options, body: UI.skeletonRows(3, "Loading recommendation") },
          { opener, onClose: () => table.select(null) });
        const refresh = async () => {
          try {
            const f = await API.getJSON(`/api/forward-buys/${encodeURIComponent(key)}`);
            if (!panel.isConnected) return;
            UI.refreshPanel(panel, {
              ...options, status: this.forwardStatus(f), owner: f.approver || "Buyer", nextStep: this.forwardNext(f),
              amount: UI.money(f.value, true), facets: this.forwardFacts(f), items: this.forwardItems(f),
              insight: this.forwardInsight(f), activity: this.forwardActivity(f),
              body: this.forwardRelated(f) + this.forwardFields(f), footer: this.forwardActions(f),
            });
            this.wireForwardBuy(f, panel, async () => { await refresh(); await load(); });
          } catch (error) {
            if (panel.isConnected) panel.querySelector(".suite-side-body").innerHTML = error.status === 403
              ? UI.noAccess({ what: "this forward buy", error }) : UI.errorState({ title: "Forward buy could not load" });
          }
        };
        refresh();
      } });
      table.search(search.value);
    };
    const load = async () => {
      try {
        const result = await API.getJSON("/api/forward-buys");
        if (!wrap.isConnected) return;
        rows = result.forward_buys;
        draw();
      } catch (error) {
        if (wrap.isConnected) wrap.innerHTML = error.status === 403
          ? UI.noAccess({ what: "forward buys", error }) : UI.errorState({ title: "Forward buys could not load" });
      }
    };
    UI.bindSearch(search, (query) => { Router.rememberFilters({ search: query || null }); table?.search(query); });
    await load();
  },

  async renderForwardRecord(container, id, refreshing = false) {
    const turn = Router.turn;
    if (!refreshing) container.innerHTML = UI.loadingState(3, "Loading forward buy");
    try {
      const f = await API.getJSON(`/api/forward-buys/${encodeURIComponent(id)}`);
      if (!container.isConnected || turn !== Router.turn) return;
      const back = UI.backLink(this.forwardHref(), "Forward buys");
      const header = UI.objectHeader({ title: f.item_name || "Forward buy", number: `FB-${f.id}`,
        status: this.forwardStatus(f), owner: f.approver || "Buyer", nextStep: this.forwardNext(f),
        amount: UI.money(f.value, true), facets: this.forwardFacts(f), actions: this.forwardActions(f) });
      container.innerHTML = `${back}${header}<div class="doc-layout">
        <div class="doc-main">${UI.card({ title: "Expected demand", body: this.forwardItems(f) + this.forwardFields(f) })}${this.forwardRelated(f)}</div>
        <aside class="doc-side">${this.forwardInsight(f)}${UI.card({ title: "Activity", body: UI.timeline(this.forwardActivity(f)) })}</aside>
      </div>`;
      this.wireForwardBuy(f, container, () => {
        if (turn === Router.turn) return this.renderForwardRecord(container, id, true);
      });
    } catch (error) {
      if (!container.isConnected || turn !== Router.turn) return;
      container.innerHTML = UI.backLink(this.forwardHref(), "Forward buys") + (error.status === 403
        ? UI.noAccess({ what: "this forward buy", error }) : UI.errorState({ title: "Forward buy could not load" }));
    }
  },

  // Block 6 (D40): a contract fits but the market is lower; the buyer chooses path A or B
  pathCell(l) {
    const rec = l.path_recommendation;
    if (l.path_case !== "waiting" || !rec) return "";
    const f = rec.figures || {};
    const words = rec.ai_note || rec.summary || "Review the market price before choosing a buying route";
    const figures = UI.facts([["Market price", f.market == null ? "" : UI.money(f.market, true)],
      ["Contract price", f.contract_price == null ? "" : UI.money(f.contract_price, true)],
      ["Triggered by", "Contract price review"]]);
    const can = Auth.can("rfq.create");
    return UI.card({
      title: `${this.esc(l.name)}: contract or quotations`,
      body: `<details class="more"><summary>Recommendation details</summary><p>${UI.documentText(words)}</p>${figures}</details>
        ${can ? `<div class="form-grid u-mt-2">
          <label class="field u-mb-0">Reason (required to buy on contract)
            <input type="text" class="pathReason u-w-input-lg" data-line="${this.esc(l.line_no)}" placeholder="Reason for using the contract"></label>
        </div>${UI.formActions({ primary: `<button type="button" class="btn btn-primary pathPick" data-line="${this.esc(l.line_no)}" data-path="B">Ask for quotes</button>`,
          secondary: `<button type="button" class="btn pathPick" data-line="${this.esc(l.line_no)}" data-path="A">Buy on contract</button>` })}<p class="pathNote note-line" data-line="${this.esc(l.line_no)}" role="status"></p>` : ""}`,
    });
  },

  pathCards(r) {
    return (r.lines || []).map((l) => this.pathCell(l)).filter(Boolean).join("");
  },

  /** Runs one write from a button: the button waits while it runs, and the server's refusal is said in `noteEl`. */
  async send(btn, path, body, noteEl, fallback) {
    if (btn) btn.disabled = true;
    try {
      const res = await API.postJSON(path, body);
      if (res.ok) return res;
      if (noteEl) noteEl.textContent = this.failWords(res, fallback);
      return res;
    } catch {
      if (noteEl) noteEl.textContent = `${fallback} Check the connection and try again.`;
      return { ok: false, data: {} };
    } finally {
      if (btn && btn.isConnected) btn.disabled = false;
    }
  },

  wirePath(r, root, refresh) {
    root.querySelectorAll(".pathPick").forEach((btn) => btn.addEventListener("click", async () => {
      const line = btn.dataset.line;
      const reason = (root.querySelector(`.pathReason[data-line="${line}"]`) || {}).value || "";
      const note = root.querySelector(`.pathNote[data-line="${line}"]`);
      const res = await this.send(btn, `/api/requests/${encodeURIComponent(r.id)}/lines/${line}/path`, { path: btn.dataset.path, reason }, note, "That choice was not saved.");
      if (res.ok) {
        const contract = btn.dataset.path === "A";
        UI.actionToast({ number: r.id, outcome: contract ? "contract selected" : "quotations selected",
          next: { message: contract ? "Preparing the order" : "Buyer to review quotations" },
          href: `#/requisitions/${encodeURIComponent(r.id)}` });
        await refresh();
      }
    }));
  },

  wireForwardBuy(f, root, refresh) {
    if (!f) return;
    const find = (id) => root.querySelector(`#${id}`);
    const value = (id) => find(id)?.value.trim() || "";
    const go = async (btn, verb, body) => {
      const res = await this.send(btn, `/api/forward-buys/${encodeURIComponent(f.id)}/${verb}`, body, find("fwdNote"), "The decision could not be saved.");
      if (!res.ok) {
        const id = res.data?.new_id;
        if (id && find("fwdNote")) {
          find("fwdNote").insertAdjacentHTML("beforeend", ` <a href="${this.forwardHref({ id })}">Review the new recommendation</a>`);
          await refresh();
        }
        return;
      }
      const next = {
        accept: { message: "Waiting for approval", next_owner: res.data.approver },
        approve: { message: "Request created", documents: res.data.request_no ? [{ no: res.data.request_no }] : [] },
        reject: { message: "Decision saved to forward buys" }, decline: { message: "Decision saved to forward buys" },
      }[verb];
      const outcome = { accept: "accepted", approve: "approved", reject: "rejected", decline: "declined" }[verb];
      const href = res.data.request_no && Auth.can("request.view", "audit.view")
        ? `#/requisitions/${encodeURIComponent(res.data.request_no)}` : this.forwardHref(f);
      UI.actionToast({ number: `FB-${f.id}`, outcome, next, href });
      await refresh();
    };
    const bind = (id, verb, body) => {
      const button = find(id);
      if (button) button.onclick = () => go(button, verb, body());
    };
    bind("fwdAccept", "accept", () => ({ qty: value("fwdQty"), reason: value("fwdReason") }));
    bind("fwdReject", "reject", () => ({ reason: value("fwdReason") }));
    bind("fwdApprove", "approve", () => ({ note: value("fwdApproveNote") }));
    bind("fwdDecline", "decline", () => ({ reason: value("fwdApproveNote") }));
  },

  /** The reason box's words for each action that needs one: the button, the hint, and the button's tone. */
  REASON_WORDS: {
    reject: ["Reject the request", "Reason for rejection", "btn-danger"],
    return: ["Return for changes", "What the requester should change", "btn-primary"],
    cancel: ["Cancel the request", "Reason for cancellation", "btn-danger"],
    submit: ["Submit it anyway", "What makes this request different", "btn-primary"],
  },

  /** Opens the reason box for `verb`, saying what is being decided and how much. */
  askReason(verb, r, root) {
    const [label, hint, tone] = this.REASON_WORDS[verb] || this.REASON_WORDS.reject;
    const box = root.querySelector("#reasonBox");
    if (!box) return;
    box.hidden = false;
    root.querySelector("#reasonWhat").textContent = `${label} ${r.id} for ${UI.money(r.amount, true)} estimated.`;
    const ok = root.querySelector("#reasonOk");
    ok.dataset.verb = verb;
    ok.textContent = label;
    ok.className = `btn btn-sm ${tone}`;
    const text = root.querySelector("#reasonText");
    text.placeholder = hint;
    text.focus();
  },

  wireApproval(r, root, after = () => this.renderDetail(root, r.id)) {
    const find = (id) => root.querySelector(`#${id}`);
    const note = () => find("actionNote");
    const outcomes = {
      submit: "Submitted", source: "Buying routes chosen", approve: "Approved", withdraw: "Withdrawn",
      return: "Sent back", reject: "Rejected", cancel: "Cancelled",
    };
    const href = `#/requisitions/${encodeURIComponent(r.id)}`;
    const act = async (verb, body, btn) => {
      const res = await this.send(btn, `/api/requisitions/${encodeURIComponent(r.id)}/${verb}`, body, note(), "That did not go through.");
      if (res.ok && verb === "submit" && res.data.status === "held") {
        // the server kept the request as a draft for a person to review: say so, with its reason
        UI.actionToast({ outcome: "Held", number: r.id, detail: res.data.reason, href, kind: "warning" });
        await after();
        return;
      }
      if (res.ok) {
        const next = res.data.next || (verb === "source" ? this.sourcingDestination(res.data) : null);
        UI.actionToast({ outcome: verb === "approve" && next?.status === "submitted" ? "Approval recorded" : outcomes[verb],
          number: r.id, next, href: verb === "source" && next?.href ? next.href :
            next?.href && Auth.can("track.view") ? next.href : href });
        await after();
        return;
      }
      if (verb === "submit" && String(res.data?.detail || "").includes("looks like a repeat")) {
        this.askReason("submit", r, root);
      }
    };
    const on = (id, fn) => { const el = find(id); if (el) el.onclick = () => fn(el); };
    on("submitBtn", (b) => act("submit", {}, b));
    root.querySelectorAll("[data-line-step=source]").forEach((button) => button.onclick = async () => {
      if (await UI.confirmAction({ title: `Choose how to buy ${r.id}?`,
        message: "Apply the buying rules to the items not yet routed and prepare any quotation requests for you to review.",
        confirmLabel: button.textContent.trim() }) && button.isConnected) await act("source", {}, button);
    });
    on("approveBtn", (b) => UI.confirmInline(b, {
      question: `Approve ${r.id} for ${UI.money(r.amount, true)}?`,
      yesId: "approveBtnYes",
      onYes: () => act("approve", {}, b),
    }));
    on("lowerBtn", () => {
      const box = find("lowerBox");
      box.hidden = !box.hidden;
      if (!box.hidden) box.querySelector("input")?.focus();
    });
    on("lowerOk", (b) => {
      const quantities = {};
      for (const el of root.querySelectorAll(".lowerQty")) {
        if (el.value && Number(el.value) === Number(el.max)) continue;
        if (quantityError(el, { unit: el.dataset.unit })) { el.focus(); return; }
        quantities[el.dataset.line] = el.value;
      }
      const reason = find("lowerReason");
      if (Object.keys(quantities).length && !reason.value.trim()) {
        UI.fieldError(reason, "Give a reason for approving a smaller quantity.");
        reason.focus();
        return;
      }
      UI.fieldError(reason);
      act("approve", { quantities, comment: reason.value }, b);
    });
    on("remindBtn", async (b) => {
      const res = await this.send(b, `/api/requisitions/${encodeURIComponent(r.id)}/remind-approver`, {}, note(), "The reminder was not sent.");
      const n = note();
      if (n) n.classList.toggle("u-muted", res.ok);
      if (res.ok && n) n.textContent = `${res.data.reminded} has been reminded.`;
      if (res.ok) UI.actionToast({ outcome: "Reminder sent", number: r.id, detail: res.data.reminded, href });
    });
    on("returnBtn", () => this.askReason("return", r, root));
    on("rejectBtn", () => this.askReason("reject", r, root));
    on("withdrawBtn", (b) => act("withdraw", {}, b));
    on("cancelReqBtn", () => this.askReason("cancel", r, root));
    on("copyBtn", async (b) => {
      const res = await this.send(b, `/api/requisitions/${encodeURIComponent(r.id)}/copy`, {}, note(), "The request could not be copied.");
      if (res.ok) {
        const target = `#/requisitions/${encodeURIComponent(res.data.id)}`;
        this.rememberView("all");
        UI.actionToast({ outcome: "Copied as draft", number: res.data.id, href: this.highlightHref(res.data.id) });
        window.location.hash = target;
      }
    });
    on("reasonCancel", () => { find("reasonBox").hidden = true; });
    on("reasonOk", (b) => {
      const reason = find("reasonText");
      if (b.dataset.verb !== "submit" && !reason.value.trim()) { // asked for on the screen; nothing is sent
        note().textContent = "A reason is required.";
        reason.focus();
        return;
      }
      act(b.dataset.verb, b.dataset.verb === "submit" ? { override_reason: reason.value } : { reason: reason.value }, b);
    });
  },

  /** The header's More: Copy request and Download PDF, and Withdraw or Cancel where the person may. */
  requestActions(r) {
    const a = r.approval || {};
    return [
      a.can_copy && r.mine ? UI.moreItem("Copy request", { id: "copyBtn", icon: "copy" }) : "",
      UI.moreItem("Download PDF", { id: "reqPdfBtn", icon: "file-download" }),
      a.can_withdraw ? UI.moreItem("Withdraw", { id: "withdrawBtn", icon: "arrow-back-up" }) : "",
      a.can_cancel ? UI.moreItem("Cancel request", { id: "cancelReqBtn", icon: "circle-x", danger: true }) : "",
    ].filter(Boolean);
  },

  /**
   * The person's one next step on the record, in the list's words: Submit; Remind the approver; Create RFQ, Ask Manager
   * or Create PO (the buying route); Send RFQ; Compare once quotes are ready, else Remind the suppliers; Follow up an
   * order with the supplier. Null when nothing is theirs to do (an approver decides in the area under the header).
   */
  recordStep(r, p, docs) {
    const a = r.approval || {};
    if (a.can_submit) return { verb: r.status === "returned" ? "Resubmit" : "Submit", id: "submitBtn", title: "Submit for approval" };
    if (a.can_act) return null;
    if (a.can_remind) return { verb: "Remind", id: "remindBtn", title: "Remind the approver" };
    if (a.can_source) {
      const steps = (r.lines || []).filter((line) => line.status !== "cancelled" && !line.source)
        .map((line) => p.lines?.[line.line_no]?.route?.step).filter(Boolean);
      return { verb: steps[0] || "Create RFQ", data: { lineStep: "source" } };
    }
    if ((r.lines || []).some((line) => RequisitionTabs.nextStep(r, p, line)?.step === "order")) return { verb: "Create PO", data: { lineStep: "order" } };
    if (this.sendableRfqs(r).length) return { verb: "Send RFQ", id: "reqSendRfqs" };
    const sent = docs.liveRfqs.filter((doc) => doc.status === "sent");
    const ready = sent.filter((doc) => doc.quotes > 0 && (doc.quotes >= doc.suppliers || (doc.due_date && doc.due_date < businessToday())));
    if (ready.length && Auth.can("rfq.create")) return { verb: "Compare", href: `#/rfqs/${encodeURIComponent(ready[0].no)}?tab=quotes` };
    if (sent.length && Auth.can("rfq.send")) return { verb: "Remind", data: { recordStep: "remind-suppliers", rfqs: sent.map((doc) => doc.no).join(" ") }, title: "Remind the suppliers" };
    const held = docs.pos.filter((doc) => ["sent", "acknowledged", "part_received"].includes(doc.status));
    if (!held.length || !Auth.can("po.send")) return null;
    if (held.length > 1) return { verb: "Follow up", data: { recordStep: "tracker" }, title: "Open the orders in the Tracker" };
    return { verb: "Follow up", data: { recordStep: "follow-up", po: held[0].no, kind: held[0].status === "sent" ? "order" : "delivery" } };
  },

  recordPrimary(r, p, docs) {
    const step = this.recordStep(r, p, docs);
    return step ? UI.nextStep(step.verb, { href: step.href || "", data: step.data || {}, id: step.id || "", title: step.title || "", primary: true }) : "";
  },

  /** The record's own steps (remind the suppliers, follow up an order, open the Tracker) and Download PDF. */
  wireRecordStep(r, root, refresh) {
    root.querySelector("#reqPdfBtn")?.addEventListener("click", () => window.print());
    root.querySelectorAll("[data-record-step]").forEach((button) => {
      button.onclick = async () => {
        const { recordStep: step, po, kind } = button.dataset;
        if (step === "tracker") return UI.showTab("reqRecordTabs", "tracker");
        const rfqs = (button.dataset.rfqs || "").split(" ").filter(Boolean);
        if (step === "remind-suppliers" && await this.remindSuppliers(button, rfqs)) await refresh();
        if (step === "follow-up" && await this.followUp(button, po, kind)) await refresh();
      };
    });
  },

  /** Asks, then emails the suppliers who have not quoted (the RFQ reminder service). True when it went. */
  async remindSuppliers(button, rfqs) {
    if (!rfqs.length || !await UI.confirmAction({ title: `Remind the suppliers who have not quoted on ${rfqs.join(", ")}?`, confirmLabel: "Send reminder" })
      || !button.isConnected) return false;
    let sent = 0;
    for (const no of rfqs) {
      const res = await this.send(button, `/api/rfqs/${encodeURIComponent(no)}/remind`, {}, null, "");
      if (!res.ok) { UI.toast(this.failWords(res, `${no}: the reminder was not sent.`), "error"); return false; }
      sent += Number(res.data.sent) || 0;
    }
    UI.actionToast({ outcome: "Reminder sent", number: rfqs.join(", "), detail: sent ? plural(sent, "supplier") : "No supplier was due a reminder",
      href: `#/rfqs/${encodeURIComponent(rfqs[0])}` });
    return true;
  },

  /** Asks, then emails the supplier holding the order (Follow up: the order's reminder service). True when it went. */
  async followUp(button, po, kind) {
    if (!po || !await UI.confirmAction({ title: `Email a reminder for ${po}?`, confirmLabel: "Send reminder" }) || !button.isConnected) return false;
    const res = await this.send(button, `/api/purchase-orders/${encodeURIComponent(po)}/remind`, { kind }, null, "");
    if (!res.ok) { UI.toast(this.failWords(res, "The reminder was not sent."), "error"); return false; }
    UI.actionToast({ outcome: "Reminder sent", number: po, detail: res.data.sent_to, href: `#/purchase-orders/${encodeURIComponent(po)}` });
    return true;
  },

  wireBuyingActions(r, root, refresh) {
    const send = root.querySelector("#reqSendRfqs");
    if (send) send.onclick = () => this.sendRfqs(send, this.sendableRfqs(r), root.querySelector("#actionNote"), refresh, [r]);
  },

  quantity(value, unit) {
    return UI.quantity(value, unit);
  },

  detailSection(label, contents) {
    return `<details class="req-detail-section"><summary>${this.esc(label)}</summary><div class="req-detail-content">${contents}</div></details>`;
  },

  SOURCE_LABELS: {
    manual: "Requested by a person", mrp: "MRP", erp_mrp: "ERP MRP", local_mrp: "MRP",
    production: "Production order", production_order: "Production order", joiner: "Joiner plan",
    joiner_plan: "Joiner plan", reorder_point: "Reorder point", erp_pr: "ERP upload", plain_words: "Requested by a person",
  },

  origin(r, source) {
    if (source?.stock) return "Reorder point";
    if (source) return this.SOURCE_LABELS[source.source_kind] || "Store check";
    const checked = r.lines?.flatMap((l) => l.need_why || []).find((check) => check.source_kind);
    return this.SOURCE_LABELS[r.source_kind || checked?.source_kind || r.channel]
      || (r.channel === "planning" ? "Planning" : r.requested_by || "Requester");
  },

  stockFacts(stock) {
    return [
      ["Current stock", this.esc(this.quantity(stock?.on_hand, stock?.uom))],
      ["Stock left available", this.esc(this.quantity(stock?.available, stock?.uom))],
      ["Reserved elsewhere", this.esc(this.quantity(stock?.reserved_elsewhere, stock?.uom))],
    ];
  },

  rateSource(value, explain = false) {
    const source = String(UI.estimateSource(value) || "").trim();
    if (!source) return "No estimate recorded";
    if (source.toLowerCase() === "standard price") return explain ? "Standard price set by your company for this item" : "Standard price";
    return source.charAt(0).toUpperCase() + source.slice(1);
  },

  requestItemDetail(r, line) {
    const checks = r.checks?.lines?.find((check) => check.line_no === line.line_no);
    const sources = line.bought_for || [];
    const material = sources.filter((s) => !s.stock && !s.cancelled);
    const q = (value, uom = line.uom) => this.esc(this.quantity(value, uom));
    const amounts = (key) => material.map((s) => q(s[key], s.uom)).join(" · ");
    const stockUnit = line.stock?.uom;
    const facts = [
      ["Asked for", amounts("asked") || q(line.qty)], ...this.stockFacts(line.stock),
      ["Stock set aside for this need", amounts("reserved") || (line.stock ? q("0", stockUnit) : "—")],
      ["Stock already issued", amounts("issued")],
      ["Incoming supply", checks && line.item_code ? `${q(checks.inbound, stockUnit)} on the way · ${q(checks.open_po_balance, stockUnit)} on orders awaiting dispatch` : "—"],
      ["Quantity to buy", q(line.qty)],
      ["Source", sources.length ? [...new Set(sources.map((s) => this.origin(r, s)))].map((label) => this.esc(label)).join(" · ") : this.esc(this.origin(r))],
      ["Rate source", UI.documentText(this.rateSource(line.est_source, true))],
      ["Unit estimate", UI.money(line.est_price, true)],
      ["Needed by", line.need_by ? UI.date(line.need_by) : ""],
      ["Order by", line.order_by ? UI.date(line.order_by) : ""],
      ["Reason", UI.documentText(line.reason || this.splitReason(r.description).spoken)],
    ];
    const linked = sources.map((s) => s.stock ? `Restock ${q(s.qty, s.uom)}`
      : `${UI.documentNumber(s.source_kind === "manual" ? s.material_request : s.order_no || s.material_request)} · ${q(s.qty, s.uom)}${s.cancelled ? " (cancelled)" : ""}`);
    const evidence = (line.need_why || []).map((check) => `<p>${this.esc(check.rule)} · ${this.esc((check.reasons || []).join(" · "))}</p>`).join("");
    const price = line.item_code && Auth.can("price.view") ? `<button type="button" class="btn btn-sm price-view" data-item="${this.esc(line.item_code)}" data-loc="${this.esc(line.delivery_location || r.ship_to || "")}">View prices</button><div data-item-prices></div>` : "";
    return UI.facts(facts) + (linked.length ? `<p class="cell-muted u-m-0">${linked.join("<br>")}</p>` : "")
      + this.sourceCell(line.source) + (evidence ? this.detailSection("Need check", evidence) : "") + price;
  },

  materialItemDetail(r, line) {
    const q = (value) => this.esc(this.quantity(value, line.uom));
    const supply = (line.supply || []).map((s) => `${q(s.qty)} on ${UI.documentNumber(s.doc_no)} · ${UI.date(s.date)}${s.timely ? "" : " (late)"}`);
    const causes = {
      safety_stock: "Stock kept as safety stock", late_supply: "Supply is due after the need date",
      no_supply: "No incoming supply", no_stock: "No stock available",
    };
    return UI.facts([
      ["Asked for", line.entered_qty == null ? q(line.need_qty) : this.esc(this.quantity(line.entered_qty, line.entered_uom))],
      ...this.stockFacts(line.stock),
      ["Stock set aside for this need", q(line.reserved_qty)], ["Stock already issued", q(line.issued_qty)],
      ["Incoming supply", `${q(line.timely_qty)} due in time · ${q(line.late_qty)} due late`],
      ["Quantity raised for purchasing", q(line.buy_qty ?? line.requested_qty)], ["Still uncovered", q(line.short)],
      ["Source", this.esc(this.SOURCE_LABELS[r.source_kind] || "Planning")],
      ["Rate source", (line.price_bases || []).map((basis) => UI.documentText(this.rateSource(basis, true))).join("<br>") || "No purchase estimate recorded"],
    ]) + ((line.causes || []).length ? `<p>${line.causes.map((c) => this.esc(causes[c] || String(c).replaceAll("_", " "))).join(" · ")}</p>` : "")
      + (supply.length ? `<ul class="u-list">${supply.map((part) => `<li>${part}</li>`).join("")}</ul>` : "");
  },

  expandItemRow(row, button, details) {
    if (row.nextElementSibling?.classList.contains("req-item-detail")) {
      row.nextElementSibling.remove();
      button.setAttribute("aria-expanded", "false");
      button.removeAttribute("aria-controls");
      return;
    }
    const id = `reqItem-${this.itemDetailId = (this.itemDetailId || 0) + 1}`;
    const expanded = document.createElement("tr");
    expanded.className = "req-item-detail";
    const cell = expanded.insertCell();
    cell.colSpan = row.cells.length;
    cell.innerHTML = `<div class="req-item-sheet" id="${id}">${details()}</div>`;
    row.after(expanded);
    button.setAttribute("aria-expanded", "true");
    button.setAttribute("aria-controls", id);
    cell.querySelector(".price-view")?.addEventListener("click", ({ currentTarget }) =>
      PriceView.open(cell.querySelector("[data-item-prices]"), currentTarget.dataset.item, currentTarget.dataset.loc || null));
  },

  wireItemRows(root, r, material = false) {
    const table = root.querySelector("[data-req-items]");
    if (!table) return;
    table.querySelectorAll("[data-row-open]").forEach((button) => button.setAttribute("aria-expanded", "false"));
    UI.bindTable(table, { onOpen: (key, opener) => {
      const line = r.lines.find((line, i) => String(line.line_no ?? i) === key);
      if (!line || !opener) return;
      this.expandItemRow(opener.closest("tr"), opener, () => material ? this.materialItemDetail(r, line) : this.requestItemDetail(r, line));
    } });
  },

  itemTable(r, material = false, compact = false) {
    return UI.dataTable({
      label: "Items", open: true, minWidth: material ? (compact ? 320 : 450) : 560,
      columns: [
        { key: "item", label: "Item", sort: false }, { key: "qty", label: material ? "Asked for" : "Quantity", numeric: true, width: 92, sort: false },
        { key: "estimate", label: material ? "Set aside" : "Estimate", numeric: true, width: 104, sort: false },
        ...(!material ? [{ key: "rate", label: "Rate", numeric: true, width: 80 }, { key: "basis", label: "Rate source", width: 96, sort: false }] : []),
        { key: "status", label: material ? "Still short" : "Status", width: material ? 135 : 154, sort: false, numeric: material },
      ],
      rows: (r.lines || []).map((l, index) => {
        const qty = material ? l.entered_qty ?? l.need_qty : l.qty;
        const unit = material ? l.entered_uom || l.uom : l.uom;
        const estimate = material ? l.reserved_qty : l.value ?? l.est_price;
        return {
          key: l.line_no ?? index,
          cells: {
            item: UI.recordButton(l.item_name || l.name || "Item", l.item_code),
            qty: this.esc(this.quantity(qty, unit)),
            estimate: material ? this.esc(this.quantity(estimate, l.uom)) : UI.wholeMoney(estimate),
            rate: UI.wholeMoney(l.est_price), basis: `<span title="${this.esc(this.rateSource(l.est_source, true))}">${UI.documentText(this.rateSource(l.est_source))}</span>`,
            status: material ? this.esc(this.quantity(l.short, l.uom))
              : `<span style="display:inline-block;min-inline-size:8.25rem;overflow-wrap:normal">${this.standCell(l, r)}</span>`,
          },
        };
      }),
      empty: "No items recorded",
    });
  },

  linesCard(r, compact = false, material = false) {
    return UI.card({
      title: "Items",
      body: `<div data-req-items>${this.itemTable(r, material, compact)}</div>`,
    });
  },

  insight(r, material = false) {
    const q = (qty, unit) => this.quantity(qty, unit);
    const { spoken, notes } = this.splitReason(r.description || r.reason);
    const facts = (r.lines || []).map((l) => {
      const source = l.bought_for?.find((s) => !s.cancelled);
      const asked = material ? l.entered_qty ?? l.need_qty : source?.asked ?? l.qty;
      const reserved = material ? l.reserved_qty : source?.reserved ?? (l.stock ? "0" : null);
      const stockUnit = l.stock?.uom || source?.uom || l.uom;
      return [
        l.item_name || l.name, `Asked for ${q(asked, material ? l.entered_uom || l.uom : source?.uom || l.uom)}`,
        reserved == null ? "" : `${q(reserved, stockUnit)} set aside`,
        l.stock ? `${q(l.stock.available, stockUnit)} available now` : "",
        material ? `${q(l.short, l.uom)} still short` : `${q(l.qty, l.uom)} to buy`,
      ].filter(Boolean).join(" · ");
    });
    const evidence = (r.lines || []).flatMap((l) => l.need_why || []);
    const rules = [...new Set(evidence.map((check) => check.rule).filter(Boolean))];
    const source = material ? this.SOURCE_LABELS[r.source_kind] : this.origin(r, r.lines?.flatMap((l) => l.bought_for || []).find((s) => !s.cancelled));
    const trigger = [r.requester_name || (r.requested_by !== "System" ? r.requested_by : ""), source].filter(Boolean);
    const triggeredAt = evidence[0]?.created_at || r.created_at;
    const stamp = [...new Set(trigger), triggeredAt ? UI.date(triggeredAt) : ""].filter(Boolean).join(" · ");
    const checks = material ? "Store check" : rules.join(" · ") || this.approvalRule(r.approval || {});
    const reasons = [...new Set(evidence.flatMap((check) => check.reasons || []))];
    return UI.insight({
      summary: [facts[0], material && checks, stamp].filter(Boolean).join(" · ") || spoken || "No insight recorded.",
      details: [!material && checks, ...facts.slice(1), spoken, ...notes, ...reasons, triggeredAt && UI.dateTime(triggeredAt)]
        .filter(Boolean).map((entry) => `<p>${UI.documentText(entry)}</p>`).join(""),
    });
  },

  activityEvents(r) {
    const events = [
      r.created_at && { title: "Request raised", date: r.created_at, detail: r.requested_by },
      r.submitted_at && { title: "Submitted for approval", date: r.submitted_at },
      ...(r.activity || []).map((event) => ({
        title: [this.STEP_LABEL[event.status] || event.status, event.actor && `by ${event.actor}`].filter(Boolean).join(" "),
        date: event.at, detail: event.comment,
      })),
      r.decided_at && r.approved_by === "policy" && { title: "Auto-approved", date: r.decided_at, detail: this.approvalRule(r.approval || {}) },
      ...(r.related_documents || []).map((doc) => ({
        title: doc.kind === "po" ? "Purchase order created" : "Quotation request created",
        date: doc.created_at, detail: doc.no,
      })),
    ].filter(Boolean);
    if (r.decided_at && r.status === "cancelled") events.push({ title: "Request cancelled", date: r.decided_at });
    return events.sort((x, y) => (x.date || "").localeCompare(y.date || ""));
  },

  relatedDocuments(r) {
    const refs = new Map((r.related_documents || []).map((doc) => [doc.no, { kind: doc.kind, status: doc.status }]));
    for (const line of r.lines || []) {
      for (const source of line.bought_for || []) {
        if (source.material_request) refs.set(source.material_request, { kind: "material", manual: source.source_kind === "manual" });
      }
    }
    const records = [...refs].map(([no, doc]) => {
      const suffix = encodeURIComponent(no);
      const routes = {
        po: Auth.can("po.create", "po.approve", "po.send", "audit.view") && `#/purchase-orders/${suffix}`,
        rfq: Auth.can("rfq.create", "rfq.send", "po.approve", "audit.view") && `#/rfqs/${suffix}`,
        material: Auth.can("stock.view", "material.manage") ? `#/material-requests/${suffix}`
          : r.mine && doc.manual && Auth.can("request.view_own") && this.materialHref(no),
      };
      const href = routes[doc.kind] || "";
      const track = doc.kind === "rfq" && Auth.can("track.view") ? TrackView.link(no, `Track ${no}`) : "";
      return `<li>${UI.documentNumber(no, { href })}${doc.status ? statusBadge(doc.status) : ""}${track}</li>`;
    });
    return UI.card({ title: "Related documents", body: (records.length ? `<ul class="req-related">${records.join("")}</ul>`
      : UI.recordEmpty("No related documents recorded.")) + '<div id="reqPlanLine"></div>' });
  },

  approvalRule(rule) {
    if (rule.rule_words) return rule.rule_words;
    return rule.rule_code ? `${UI.ruleWords(rule.rule_code)}${rule.rule_version == null ? "" : `, version ${rule.rule_version}`}` : "";
  },

  /** True when the person has opened another page or another request since this one was asked for. */
  leftRequest(id, seq) {
    const active = Router.resolve(window.location.hash);
    return (seq !== undefined && seq !== this.drawSeq) || active.route !== "requisitions" || active.id !== id;
  },

  async renderDetail(container, id, refresh = false) {
    if (this.leftRequest(id)) return;
    if (!refresh) container.innerHTML = `<div class="page-header">${this.backLink()}<h1>${UI.documentNumber(id)}</h1></div>
      <div class="card"><div class="card-body">${UI.loadingState(4, "Loading the request…")}</div></div>`;
    // a slower answer for a request the person has already left must not draw over the one they opened since
    const seq = (this.drawSeq = (this.drawSeq || 0) + 1);
    let r;
    try {
      r = await this.getPurchaseRecord(id);
    } catch (err) {
      if (!document.body.contains(container) || this.leftRequest(id, seq)) return;
      const missing = err?.status === 404;
      container.innerHTML = `<div class="page-header">${this.backLink()}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>${missing
        ? UI.emptyState({ title: "That request could not be found", text: "It may have been mistyped. Open it from the list of requests." })
        : err && err.status === 403
          ? UI.noAccess({ what: "this request", error: err })
          : UI.errorState({ title: "This request could not load", text: "Go back to the list and try again." })}`;
      return;
    }
    if (!document.body.contains(container) || this.leftRequest(id, seq)) return;
    if (r.error) { container.innerHTML = UI.emptyState({ title: "That request could not be found", text: this.esc(r.error) }); return; }
    try {
      this.drawDetail(container, r);
      if (refresh) WorkRecommendations.attachPage(container, "requisitions", id, {});
    } catch {
      container.innerHTML = UI.errorState({ title: "This request could not be shown", text: "Go back to the list and try again; if it still fails, tell your administrator." });
    }
  },

  drawDetail(container, r) {
    UI.loadStyles("/css/record-page.css", "/css/request-page.css");
    const p = r.page || {};
    const docs = this.pageDocuments(r, p);
    const approval = this.pageApproval(r, p);
    const active = container.querySelector('#reqRecordTabs [aria-selected="true"]')?.dataset.tab;
    const decision = this.decisionButtons(r);
    // the approval is a step of the Tracker and rows of History: no tab of its own
    container.innerHTML = `<div class="rec-page req-page po-record">
      ${this.backLink()}${this.pageHeader(r, p, docs, approval)}
      ${decision ? `<div class="req-decision" id="reqActions">${decision}</div>` : ""}
      <div id="reqActionFields">${this.actionFields(r)}</div>
      <div class="req-record-tabs">${UI.tabs("reqRecordTabs", [
        { key: "items", label: "Items", count: this.liveCount(r), html: RequisitionTabs.items(r, p) },
        TrackerTab.tab(r.id),
        { key: "history", label: "History", html: RequisitionTabs.history(p, r.id) },
      ], active)}</div>
      ${this.forwardBuyPanel(r)}${this.pathCards(r)}
    </div>`;
    UI.loadStyles("/css/requisition-detail.css");
    void TrackerTab.mount(container);
    const refresh = () => this.renderDetail(container, r.id, true);
    this.wireApproval(r, container, refresh);
    this.wireBuyingActions(r, container, refresh);
    this.wireRecordStep(r, container, refresh);
    RequisitionTabs.wireItems(r, container, refresh);
    this.wireForwardBuy(r.forward_buy, container, refresh);
    this.wirePath(r, container, refresh);
  },

  amount(value) {
    if (value === null || value === undefined || value === "") return "—";
    return UI.money(value, /\.\d*[1-9]/.test(String(value)));
  },

  liveCount(r) {
    return (r.lines || []).filter((line) => line.status !== "cancelled").length;
  },

  pageLink(href) {
    return href && !Router.resolve?.(href)?.restricted ? href : "";
  },

  recordLink(base, no) {
    return no ? this.pageLink(`#/${base}/${encodeURIComponent(no)}`) : "";
  },

  linkedNumber(base, no) {
    return UI.documentNumber(no, { href: this.recordLink(base, no), showType: false });
  },

  STATUS_TONES: { draft: "draft", returned: "waiting", rejected: "rejected", cancelled: "draft", approved: "approved", closed: "draft" },

  /** The header's status: the server's word for the request (the list and the Tracker say the same one), with a tone.
   *  The header always shows it as the same pill (owner, 10 Dec), on every record page. */
  pageStatus(r, p, docs) {
    const status = r.workflow_status || r.status;
    const tone = ["pending", "submitted"].includes(status) ? "waiting"
      : status === "approved" && docs.openRfqs.length ? "info" : this.STATUS_TONES[r.status] || "info";
    return [r.status_word || UI.sentenceCase(String(r.status || "").replace(/_/g, " ")), tone, ["pending", "submitted", "returned"].includes(status)];
  },

  /** The approver's decision: shown under the header only to the person whose turn it is. */
  decisionButtons(r) {
    if (!r.approval?.can_act) return "";
    return `<button type="button" class="btn btn-primary rec-main-action" id="approveBtn">Approve</button>
      <button type="button" class="btn" id="lowerBtn">Approve less</button>
      <button type="button" class="btn" id="returnBtn">Send back</button>
      <button type="button" class="btn btn-danger" id="rejectBtn">Reject</button>`;
  },

  /**
   * The header (`UI.recordHeader`): number, title, value and status once; Requester, Department, Deliver to, Due and
   * Source; Copy request, Download PDF and the rest under More; then the trail card, whose status line ends with the
   * person's one next step.
   */
  pageHeader(r, p, docs, approval) {
    const [label, tone] = this.pageStatus(r, p, docs);
    return `<div class="req-head">${UI.recordHeader({
      number: r.id, title: r.title || "Purchase requisition", value: UI.listMoney(r.amount),
      status: UI.statusChip(label, tone, { act: true }), facts: this.pageFacts(r, p), more: this.requestActions(r),
    })}${this.pageTrail(r, p, docs, approval)}</div>`;
  },

  /** Where the request came from, in a word or two: Manual, MRP run MRP-…, Store check SC-…, Production order PR-…. */
  sourceWords(p) {
    const o = p.origin || {};
    if (!o.kind || o.kind === "person") return "Manual";
    if (o.kind === "assistant") return "Assistant";
    return [o.label, o.ref].filter(Boolean).join(" ");
  },

  /** The requester: the person, or for a request the system made its owner with the Autopilot star (the reason on hover). */
  requesterFact(r, p) {
    if (p.requester && !this.systemMade(p)) return this.esc(p.requester);
    if (!p.requester && r.requested_by) return this.esc(r.requested_by);
    const why = p.origin?.words || "Raised by the system";
    return `<span class="req-system" tabindex="0" title="${this.esc(r.owner_name ? `${why}; ${r.owner_name} owns it.` : `${why}.`)}">${UI.autopilotStar()}${this.esc(r.owner_name || "Autopilot")}</span>`;
  },

  /** A request the system raised (an MRP run, a store check, the reorder run): its owner stands in for the requester. */
  systemMade(p) {
    return Boolean(p.system_made || UI.isAutomatedActor(p.requester) || UI.isAutomatedActor(p.origin?.by));
  },

  pageDocuments(r, p) {
    const pos = p.trail?.pos || [];
    const rfqs = p.trail?.rfqs || [];
    const liveRfqs = rfqs.filter((doc) => doc.status !== "cancelled");
    const openRfqs = liveRfqs.filter((doc) => ["draft", "sent", "award_proposed"].includes(doc.status));
    const contractLines = new Set((r.lines || []).filter((line) =>
      line.status !== "cancelled" && p.lines?.[line.line_no]?.route?.kind === "contract").map((line) => line.line_no));
    const contract = pos.filter((doc) => doc.item_lines?.some((line) => contractLines.has(line)));
    const suppliers = new Map();
    for (const doc of contract) {
      const items = suppliers.get(doc.supplier_code) || new Set();
      doc.item_lines.filter((line) => contractLines.has(line)).forEach((line) => items.add(line));
      suppliers.set(doc.supplier_code, items);
    }
    return {
      pos, rfqs, liveRfqs, openRfqs, contract,
      sameSupplier: Math.max(0, ...[...suppliers.values()].map((items) => items.size)),
      ordered: new Set(pos.flatMap((doc) => doc.item_lines || [])).size,
      quotes: liveRfqs.reduce((sum, doc) => sum + doc.quotes, 0),
      invited: liveRfqs.reduce((sum, doc) => sum + doc.suppliers, 0),
      due: openRfqs.map((doc) => doc.due_date).filter(Boolean).sort()[0],
    };
  },

  managerRole(role) {
    return String(role || "").replace(/\b(?:purchase|purchasing|department)[ _]+manager\b/gi, "Manager");
  },

  pageApproval(r, p) {
    const status = r.workflow_status || r.status;
    const approved = ["approved", "closed"].includes(status);
    const result = approved ? "approved" : status;
    const act = [...(r.activity || [])].reverse().find((event) => event.status === result);
    const step = [...(r.approval?.steps || [])].reverse().find((s) => s.status === result);
    const policy = approved && p.approved_by === "policy";
    const name = approved ? (policy ? "Approved automatically" : p.approved_by || act?.actor) : act?.actor;
    const role = this.managerRole(p.approver_role || step?.designation || step?.role?.replace(/_/g, " "));
    return { approved, policy, status, name, step, note: act?.comment || step?.comment,
      person: [name, !policy && name ? role : ""].filter(Boolean).join(", "),
      at: (approved ? r.decided_at : null) || act?.at || step?.acted_at };
  },

  percent(value) {
    return value == null ? "—" : `${this.esc(String(value).replace(/(\.\d*?[1-9])0+$|\.0+$/, "$1"))}%`;
  },

  /** The header's facts: who asked, for which department, where it goes, by when and where it came from. */
  pageFacts(r, p) {
    const late = r.need_by && p.need_by_past;
    return [
      ["Requester", this.requesterFact(r, p)],
      ["Department", this.esc(p.department || "—")],
      ["Deliver to", this.esc(r.ship_to_name || "—")],
      ["Due", `<span${late ? ' class="req-overdue"' : ""}>${this.esc(UI.date(r.need_by))}</span>`],
      ["Source", this.esc(this.sourceWords(p))],
    ];
  },

  pageAttachments(r) {
    const files = r.attachments || [];
    const kb = (size) => size >= 1048576 ? `${(size / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(size / 1024))} KB`;
    return `<section class="card req-attachments" aria-label="Attachments"><h2>Attachments</h2>
      ${files.length ? `<ul class="u-list">${files.map((f) => `<li><a href="/api/files/${this.esc(f.id)}" download>${this.esc(f.name)}</a>
        <span class="cell-muted">${this.esc(kb(f.size))}</span></li>`).join("")}</ul>` : UI.recordEmpty("No files attached.")}
    </section>`;
  },

  /** The trail card (UI.trailCard): Request, Approval, RFQ, PO, Delivery, Invoice, Payment; only the steps that apply. */
  pageTrail(r, p, docs, approval) {
    const total = this.liveCount(r);
    const progress = p.trail?.item_progress || {};
    const inv = r.invoicing || { pos: 0, entered: 0, paid: 0 };
    const only = (list, base) => list.length === 1 ? this.recordLink(base, list[0].no) : "";
    const stopWord = approval.status === "rejected" ? "Rejected" : r.status === "cancelled" || approval.status === "cancelled" ? "Cancelled" : "";
    const ordered = Boolean(total && docs.ordered >= total);
    const received = progress.ordered > 0 && progress.received >= progress.ordered && !progress.part_received;
    const everyPo = (count) => inv.pos > 0 && count >= inv.pos;
    const date = (value) => value && UI.date(value, { short: true });
    // a part count is the step's first line, in words and in the text colour
    const count = (done, of, verb = "") => done > 0 && { text: `${done} of ${of}${verb && ` ${verb}`}`, tone: "amount" };
    const approvedLine = approval.approved ? date(approval.at)
      : ({ returned: "Sent back" }[approval.status] || (p.waiting ? `Waiting for ${this.esc(p.waiting.you ? "you" : p.waiting.name)}` : ""));
    const decidedBy = approval.policy ? "Automatically" : UI.actorHtml(approval.name);
    // the RFQ step says who the award went to: the suppliers of the orders made for the quoted items
    const quoted = new Set(docs.liveRfqs.flatMap((doc) => doc.item_lines || []));
    const awarded = docs.liveRfqs.length && docs.liveRfqs.every((doc) => doc.status === "awarded")
      ? [...new Set(docs.pos.filter((doc) => doc.item_lines?.some((line) => quoted.has(line))).map((doc) => doc.supplier))].join(", ") : "";
    const asker = !this.systemMade(p) && p.requester ? this.esc(p.requester) : "";
    const steps = UI.trailSteps([
      { name: "Request", done: true, lines: [r.approval?.can_submit ? "Ready to submit" : date(r.created_at), asker] },
      // a request the system made needs no approval, so it has no Approval step; a person's approval or the value rule's shows
      !(approval.policy && (p.system_made || UI.isAutomatedActor(p.requester))) && { name: "Approval", done: approval.approved,
        bad: approval.status === "returned", lines: [approvedLine, approval.approved && decidedBy] },
      (docs.liveRfqs.length || (p.buying?.rfq?.lines || 0) > 0) && { name: "RFQ", href: only(docs.liveRfqs, "rfqs"),
        done: docs.liveRfqs.length > 0 && !docs.openRfqs.length, part: docs.quotes > 0,
        lines: awarded ? [`Awarded to ${this.esc(awarded)}`] : docs.liveRfqs.length ? [count(docs.quotes, `${docs.invited} quotes`) || (docs.invited ? `${docs.invited} asked` : "")] : [] },
      { name: docs.pos.length > 1 ? `POs (${docs.pos.length})` : "PO", href: only(docs.pos, "purchase-orders"), done: ordered, part: docs.pos.length > 0,
        lines: [!ordered && count(docs.ordered, plural(total, "item"), "ordered")] },
      { name: "Delivery", done: received, part: progress.received > 0, lines: [count(progress.received, plural(progress.ordered, "item"), "received")] },
      { name: "Invoice", done: everyPo(inv.entered), part: inv.entered > 0, lines: [count(inv.entered, plural(inv.pos, "PO"), "invoiced")] },
      { name: "Payment", done: everyPo(inv.paid), part: inv.paid > 0, lines: [count(inv.paid, plural(inv.pos, "PO"), "paid")] },
    ], { stop: stopWord ? { name: stopWord, lines: [date(approval.at), stopWord === "Rejected" && decidedBy] } : null });
    return `<div class="req-trail" id="reqTrail">${UI.trailCard({ label: "Request trail", steps,
      status: this.pageSentence(r, p, docs), action: this.recordPrimary(r, p, docs) })}</div>`;
  },

  /** The one sentence of the trail card: where the request stands in words, how the buying goes, what is late, who has it. */
  pageSentence(r, p, docs) {
    const progress = p.trail?.item_progress || {};
    const status = r.workflow_status || r.status;
    const open = !["rejected", "cancelled", "closed"].includes(r.status);
    const state = {
      draft: "Not submitted yet", returned: "Sent back for changes", rejected: "Rejected", cancelled: "Cancelled", closed: "Closed",
      pending: "Waiting for approval", submitted: "Waiting for approval",
    }[status]
      || (docs.openRfqs.length ? "Waiting for quotes" : docs.pos.length ? `Ordered on ${plural(docs.pos.length, "PO")}`
        : progress.received > 0 ? "Goods are arriving" : "Approved, not bought yet");
    return UI.statusLine([
      { b: state }, open && docs.openRfqs.length && `${docs.quotes} of ${docs.invited} quotes in`,
      open && r.need_by && p.need_by_past && { red: `Needed by ${UI.date(r.need_by, { short: true })}` },
      !this.recordStep(r, p, docs) && p.waiting && { with: p.waiting.you ? "With you" : `With ${p.waiting.name}` },
    ]);
  },

  getMaterial(no) {
    return API.getJSON(`/api/material-requests/mine/${encodeURIComponent(no)}`);
  },

  materialHref(no) {
    return `#/requisitions/${encodeURIComponent(no)}?kind=material`;
  },

  materialFacets(r) {
    const row = this.materialRow(r);
    const owner = (row.stage === "need_review" && r.review.decider) || r.purchases?.find((p) => p.status === "submitted")?.waiting_for || ({
      store_issue: "Store team", store_check: "Store team", stock_review: "Store team",
      sourcing: "Buyer", quotation: "Buyer", order: "Buyer", approval: "Approver", request: "Purchase request owner",
    })[row.stage] || r.requester_name;
    return [
      ["Requested by", this.esc(r.requester_name)], ["Needed by", UI.date(r.need_by)], ["Deliver to", this.esc(r.location_name)],
      ["With", this.esc(UI.you(owner))], ["Next step", this.esc(row.next)],
    ];
  },

  materialActivity(r, changeWords = () => "") {
    const checks = { proposed: "Stock check ready", confirmed: "Stock check confirmed", corrected: "Stock count corrected",
      sent_back: "Stock check sent back", rejected: "Stock check rejected" };
    return [
      { title: "Material request raised", date: r.created_at, detail: r.requester_name },
      checks[r.store_check_status] && { title: checks[r.store_check_status], date: r.store_check_at },
      ...(r.changes || []).map((change) => ({ title: "Need updated", date: change.at, detail: changeWords(change) })),
      ...(r.purchases || []).map((p) => ({ title: "Purchase requested", date: p.created_at, detail: p.id })),
    ].filter(Boolean).sort((a, b) => (a.date || "").localeCompare(b.date || ""));
  },

  materialRelated(r) {
    const linked = [...new Set((r.lines || []).flatMap((line) => line.requests || []))];
    const related = r.purchases || linked.map((id) => ({ id, can_open: Auth.can("request.view", "audit.view") }));
    const purchases = related.map((doc) => `<li>${UI.documentNumber(doc.id, {
      href: doc.can_open ? `#/requisitions/${encodeURIComponent(doc.id)}` : "",
    })}${doc.status ? statusBadge(doc.status) : ""}</li>`).join("");
    const origin = r.source_kind !== "manual" && r.order_no ? `<li>${UI.documentNumber(r.order_no,
      { href: Auth.can("mrp.run", "mrp.release", "material.manage") ? "#/plan-tracker" : "" })}</li>` : "";
    const check = r.store_check_no ? `<li>${UI.documentNumber(r.store_check_no, {
      href: Auth.can("stock.view", "material.manage", "mrp.release") ? `#/store-check/${encodeURIComponent(r.store_check_no)}` : "",
    })}</li>` : "";
    return UI.card({ title: "Related documents", body: purchases || origin || check ? `<ul class="req-related">${origin}${check}${purchases}</ul>`
      : UI.recordEmpty("No related documents recorded.") });
  },

  async renderMaterialDetail(container, no) {
    container.innerHTML = `<div class="page-header">${this.backLink()}<h1>${UI.documentNumber(no)}</h1></div>
      <div data-material-loading>${UI.loadingState(4, "Loading material request…")}</div>`;
    const loading = container.querySelector("[data-material-loading]");
    try {
      const r = await this.getMaterial(no);
      if (!loading.isConnected) return;
      const row = this.materialRow(r);
      UI.loadStyles("/css/record-page.css");
      const act = ["returned"].includes(row.purchase_status);
      container.innerHTML = this.backLink() + UI.recordHeader({
        number: no, title: row.title || "Material request", value: r.amount == null ? "" : UI.listMoney(r.amount),
        status: OpsKit.status(this.STAGES[row.stage] || "—", { act, reason: row.next }), facts: this.materialFacets(r),
      }) + `<div class="req-object-layout">${UI.tabs("materialRequest", [
        { key: "items", label: "Items", html: `${this.linesCard(r, false, true)}${this.insight(r, true)}` },
        { key: "related", label: "Related documents", html: this.materialRelated(r) },
        OpsKit.historyTab(),
      ], "items")}</div>`;
      void OpsKit.mountHistory(container, "material_request", no, this.materialActivity(r), "Nothing has happened to this request yet.");
      this.wireItemRows(container, r, true);
    } catch (error) {
      if (!loading.isConnected) return;
      loading.innerHTML = error.status === 403 ? UI.noAccess({ what: "this material request", error })
        : error.status === 404 ? UI.emptyState({ title: "Material request unavailable", compact: true })
          : UI.errorState({ title: "Material request could not load" });
    }
  },
};

Notifications.subscribe((event) => {
  if (event.type !== "stock_check_request") return;
  UI.toast(event.message, "success", () => Notifications.handleClick(event));
  if (document.getElementById("reqTabs")) void RequisitionsView.loadList();
});
