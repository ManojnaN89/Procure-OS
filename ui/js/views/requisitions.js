const RequisitionsView = {
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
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
    if (params?.tab === "to_buy") return DashKit.readWorkList(container, {
      title: "Requests to buy", url: "/api/workspace/requests-to-buy",
      empty: "No approved lines waiting for sourcing", subtitle: "Estimated value before GST",
    });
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

  /** The buyer's tabs: the specific views first, "All" last. A request is where its stage says. */
  BUYER_VIEWS: [
    { key: "approved", label: "To source", test: (r) => r.workflow_status === "approved" && r.stage === "sourcing" },
    { key: "sourcing", label: "In sourcing", test: (r) => r.workflow_status === "approved" && r.stage === "quotation" },
    { key: "ordered", label: "Ordered", test: (r) => r.stage === "order" },
    { key: "waiting", label: "Waiting for approval", test: (r) => ["pending", "submitted"].includes(r.workflow_status) },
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

  fullPageKey() { return `${this.viewKey()}:full_page`; },

  opensFullPage() {
    try { return localStorage.getItem(this.fullPageKey()) === "1"; } catch { return false; }
  },

  recordOpeningPreference() {
    return `<label class="u-row"><input type="checkbox" id="reqOpenFullPage"${this.opensFullPage() ? " checked" : ""}> Open records full page</label>`;
  },

  wireRecordOpeningPreference(root) {
    root.querySelector("#reqOpenFullPage")?.addEventListener("change", ({ currentTarget }) => {
      try { localStorage.setItem(this.fullPageKey(), currentTarget.checked ? "1" : "0"); }
      catch {
        currentTarget.checked = this.opensFullPage();
        UI.toast("This browser could not save your preference.", "warning");
      }
    });
  },

  requestHref(no) { return `#/requisitions/${encodeURIComponent(no)}`; },

  highlightHref(no) { return `#/requisitions?highlight=${encodeURIComponent(no)}`; },

  async renderList(container, sourcing, params = {}) {
    this.sourcing = sourcing;
    const material = !sourcing && Auth.can("request.view_own");
    const ownOnly = material && !Auth.can("request.view", "audit.view");
    this.requester = !sourcing && (ownOnly || Auth.can("request.create"));
    this.highlight = params.highlight || "";
    this.scrollToHighlight = Boolean(this.highlight);
    const title = sourcing ? "Requests to buy" : ownOnly ? "My requests" : "Purchase requests";
    const context = Router.context;
    if (context?.tab?.key === "requisitions") context.tab = { ...context.tab, label: title };
    const preferred = params.tab || this.savedView();
    this.tab = sourcing ? params.tab || "open"
      : ({ mine_open: "open", mine: "all" })[preferred] || preferred || (this.requester ? "all" : "open");
    this.mine = ownOnly || params.mine === "1" || ["mine", "mine_open"].includes(params.tab);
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
          ${!ownOnly && Auth.can("request.view", "audit.view") ? `<label class="u-row"><input type="checkbox" id="mineRequests"${this.mine ? " checked" : ""}> Mine</label>` : ""}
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
      const [rows, material, rfqs] = await Promise.all([
        API.getJSON(`/api/requisitions${query.size ? `?${query}` : ""}`),
        this.includeMaterial ? API.getJSON("/api/material-requests/mine?worklist=true") : { requests: [] },
        this.sourcing ? this.readRfqs() : new Map(),
      ]);
      if (!wrap.isConnected || turn !== this.listTurn) return;
      for (const row of rows) row.rfq_work = this.quotationWork(row, rfqs);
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
    const stage = terminal ? r.status : checkOutcome ? "store_check" : buying ? this.stageOf(buying) :
      ready ? "store_issue" : checked ? "stock_review" : "store_check";
    const storeNext = { store_issue: "Store team to issue stock", stock_review: "Store team to review uncovered items",
      store_check: "Store team to check stock" };
    const next = ready && ["received", "closed"].includes(r.order_status) ? storeNext.store_issue
      : buying ? this.nextStep(buying) : storeNext[stage];
    return {
      ...r, id, mine: true, material: true,
      title: (r.lines || []).map((l) => `${l.item_name} · ${this.quantity(l.qty ?? l.entered_qty ?? l.need_qty, l.entered_uom || l.uom)}`).join(", "),
      stage,
      purchase_status: terminal ? "" : buying?.status,
      next: terminal ? "View activity" : checkOutcome || next,
    };
  },

  drawList() {
    const tabs = document.getElementById("reqTabs");
    const wrap = document.getElementById("tableWrap");
    if (!tabs || !wrap) return;
    const requesterOrder = ["drafts", "waiting", "approved", "all", "material", "open", "needs_me"];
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
    const pick = this.sourcing && Auth.can("rfq.create", "rfq.send") ? "source"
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
    const primaryBulk = pick === "approve" || this.sourcing && Auth.can("rfq.create");
    const bulk = pick ? UI.bulkBar({ actions: (primaryBulk ? `<button type="button" class="btn btn-sm" data-req-bulk>${pick === "source" ? "Choose how to buy" : "Approve selected"}</button>` : "")
      + (this.sourcing && Auth.can("rfq.send") ? '<button type="button" class="btn btn-sm" data-req-send-rfqs disabled>Send RFQs</button>' : "") }) : "";
    const now = Date.now();
    const recent = (r) => {
      const age = now - Date.parse(r.created_at);
      return !r.material && age >= 0 && age < 5 * 60 * 1000;
    };
    const table = UI.dataTable({
      label: "Purchase requisitions", open: true, select: Boolean(pick), minWidth: this.sourcing ? 960 : 740,
      columns: this.sourcing ? this.buyerColumns() : [
        { key: "request", label: "Request and items" },
        { key: "status", label: "Status", width: 130 },
        { key: "stage", label: "Where it is now", width: 132 },
        { key: "next", label: "Next step", width: 160 },
        { key: "amount", label: "Estimate", numeric: true, width: 110 },
      ],
      rows: rows.map((r) => ({
        key: r.id,
        highlight: r.id === this.highlight || recent(r),
        selected: r.id === this.highlight,
        selectable: pick !== "source" || (r.workflow_status || r.status) === "approved",
        values: { request: [r.title || r.id, ...(r.purchases || []).map((p) => p.id)].join(" "), amount: r.amount, due: r.need_by },
        cells: this.sourcing ? this.buyerCells(r) : {
          request: UI.recordButton([r.title || r.id, r.items === 1 && r.first_quantity ? UI.quantity(r.first_quantity, r.first_uom) : ""].filter(Boolean).join(" · "),
            r.title && r.title !== r.id ? r.id : "") + (r.material ? (r.purchases || []).map((p) =>
              `<div>${UI.documentNumber(p.id, { href: p.can_open ? this.requestHref(p.id) : this.materialHref(r.id) })}</div>`).join("") : ""),
          amount: UI.wholeMoney(r.amount),
          status: statusBadge(r.purchase_status || r.status),
          stage: UI.tableText(this.STAGES[this.stageOf(r)]),
          next: (r.priority === "urgent" ? UI.tableText("Urgent") : "")
            + UI.tableText(this.nextStep(r)),
        },
      })),
      empty: view.emptyTitle || "No requests yet",
    });
    wrap.innerHTML = `<div class="card req-list">${bulk}${table}</div>${rows.length === 500 ? '<div class="card-foot cell-muted">First 500 records</div>' : ""}`;
    const button = wrap.querySelector("[data-req-bulk]");
    const send = wrap.querySelector("[data-req-send-rfqs]");
    const sendable = (keys) => [...new Set(rows.filter((row) => keys.includes(row.id))
      .flatMap((row) => this.sendableRfqs(row)))];
    this.listTable = UI.bindTable(wrap.firstElementChild, {
      onOpen: (key, opener) => this.previewRequest(key, opener),
      onSelection: (keys) => {
        if (button) {
          button.disabled = !keys.length;
          button.classList.toggle("btn-primary", Boolean(keys.length));
        }
        if (send) {
          const pending = sendable(keys).length;
          send.disabled = !pending;
          send.textContent = pending ? `Send RFQs · ${pending}` : "Send RFQs";
        }
      },
    });
    this.listTable.search(document.getElementById("listSearch")?.value || "");
    wrap.querySelectorAll("[data-req-action]").forEach((action) => { action.onclick = () => this.runAction(action); });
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
    if (send) send.onclick = () => {
      const keys = this.listTable.selected();
      const rfqs = sendable(keys);
      if (!rfqs.length) return;
      const records = rows.filter((row) => keys.includes(row.id));
      return this.sendRfqs(send, rfqs, document.getElementById("reqBulkNote"), () => this.loadList(), records);
    };
  },

  /** The buyer's list, in Gemini's layout: PR no., item and quantity apart, money right, the status, one word to act. */
  buyerColumns() {
    return [
      { key: "no", label: "PR no.", width: 135 },
      { key: "item", label: "Item" },
      { key: "qty", label: "Qty", numeric: true, width: 80 },
      { key: "amount", label: "Est. value", numeric: true, width: 100 },
      { key: "due", label: "Due date", width: 105 },
      { key: "requester", label: "Requester", width: 140 },
      { key: "route", label: "Buying route", width: 150 },
      { key: "status", label: "Status", width: 105 },
      { key: "actions", label: "Action", width: 84 },
    ];
  },

  buyerCells(r) {
    const late = r.need_by && r.need_by < businessToday() && !["order"].includes(r.stage);
    const word = this.actionWord(r);
    return {
      no: `<button class="suite-record" type="button" data-row-open><span class="suite-cell-text suite-record-name doc-no">${this.esc(r.id)}</span></button>`,
      item: UI.tableText(r.title || r.id),
      qty: r.items === 1 && r.first_quantity ? UI.quantity(r.first_quantity, r.first_uom) : "—",
      amount: UI.wholeMoney(r.amount),
      due: late ? `<span class="req-overdue">${this.esc(UI.date(r.need_by))}</span>` : UI.date(r.need_by),
      requester: UI.tableText(this.askedBy(r)),
      route: UI.tableText(this.routeWord(r)),
      status: statusBadge(r.purchase_status || r.status),
      actions: word ? `<button type="button" class="btn btn-sm btn-primary" data-req-action="${word.key}" data-req-no="${this.esc(r.id)}">${word.label}</button>` : "",
    };
  },

  /** The one word for the row's next step; no word when the step is somebody else's or the person may not take it. */
  actionWord(r) {
    const words = { source: ["Source", "rfq.create"], send: ["Send", "rfq.send"], compare: ["Compare", "rfq.create"],
      remind: ["Remind", "rfq.send"], order: ["Order", "po.create"] };
    const [label, permission] = words[r.action] || [];
    return label && Auth.can(permission) ? { key: r.action, label } : null;
  },

  /** What the row's word does: the step itself (never just opening the record), after one question where it writes. */
  async runAction(button) {
    const row = this.rows.find((r) => r.id === button.dataset.reqNo);
    if (!row || button.disabled) return;
    const note = document.getElementById("reqBulkNote");
    const refresh = () => this.loadList();
    const key = button.dataset.reqAction;
    if (key === "compare") { window.location.hash = `#/rfqs/${encodeURIComponent(row.action_rfqs[0])}`; return; }
    if (key === "send") return this.sendRfqs(button, row.action_rfqs, note, refresh, [row]);
    const ask = {
      source: ["Choose how to buy?", "Apply the buying rules and prepare any quotation requests for you to review.", "Source"],
      remind: [`Remind suppliers on ${plural(row.action_rfqs.length, "quotation request")}?`, "Suppliers who have not answered get a reminder.", "Remind"],
      order: ["Make the purchase orders?", "Orders are made for the items that are ready to buy.", "Order"],
    }[key];
    if (!await UI.confirmAction({ title: `${ask[0]} ${row.id}`, message: ask[1], confirmLabel: ask[2] }) || !button.isConnected) return;
    button.disabled = true;
    try {
      if (key === "source") return await this.actOnSelected("source", [row.id]);
      const results = key === "order" ? [await API.postJSON(`/api/requisitions/${encodeURIComponent(row.id)}/order`, {})]
        : await Promise.all(row.action_rfqs.map((no) => API.postJSON(`/api/rfqs/${encodeURIComponent(no)}/remind`, {})));
      const failed = results.find((res) => !res.ok);
      if (failed) UI.toast(this.failWords(failed, "That could not be done."), "error");
      else UI.toast(key === "order" ? `${row.id} · Orders are being made` : `${row.id} · Reminders sent`, "success");
      await refresh();
    } finally {
      if (button.isConnected) button.disabled = false;
    }
  },

  /** The buyer's list: the way of buying in one word ("Mixed" when the lines differ), never the server's long line. */
  routeWord(r) {
    const words = { contract: "Contract", direct: "Safe reorder", "single source": "Single source", emergency: "Emergency",
      "by RFQ": "RFQ", "buyer to source": "Buyer to source", "not routed": "Not routed" };
    const kinds = new Set(String(r.route_words || "").replace(/^will be:\s*/, "").split(" · ")
      .map((part) => words[part.replace(/^\d+\s+/, "").replace(/\s*\(.*\)$/, "")]).filter(Boolean));
    return kinds.size > 1 ? "Mixed" : [...kinds][0] || "Not routed";
  },

  /** How the request's lines are bought, in one short line the server wrote ("2 contract · 13 by RFQ (5 RFQs)"). */
  routeLine(r) {
    if (r.route_words) return r.route_words;
    const kinds = [...new Set((r.buying_routes || []).map(({ route }) => RfqsView.ROUTE_WORDS[route] || route).filter(Boolean))];
    return kinds.join(" · ") || "Not routed yet";
  },

  STAGES: {
    request: "Request", approval: "Approval", sourcing: "Sourcing", quotation: "Quotations",
    order: "Purchase order", ended: "Closed", store_check: "Store check", store_issue: "Stock issue",
    stock_review: "Stock review", issued: "Stock issued", cancelled: "Cancelled",
  },

  stageOf(r) {
    if (["rejected", "cancelled"].includes(r.status) && !r.material) return "ended";
    return r.stage || ({ draft: "request", returned: "request", pending: "approval", submitted: "approval",
      closed: "order", ordered: "order" })[r.status] || "sourcing";
  },

  askedBy(r) {
    if (r.asked_by) return r.asked_by;
    return r.requested_by === "System"
      ? ["Stock check", r.owner_name].filter(Boolean).join(" · ") : r.requested_by || "—";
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
          </div><label class="field u-mt-3">Purpose (optional)<textarea id="reqWhy" rows="2"></textarea></label>`)}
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
        need: need.value, location: location.value, centre: centre.value, reason: reason.value, lines: readLines(), attached,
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
          reason: reason.value, cost_centre: centre.value || null, attachment_ids: attached.map((file) => file.id),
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

  async createDrafts() {
    const panel = document.getElementById("replenishPanel");
    panel.innerHTML = `<div class="panel u-mb-3">${UI.loadingState(2, "Creating the requests…")}</div>`;
    try {
      const r = await API.runReplenishment(false);
      if (!document.getElementById("replenishPanel")) return;
      const approved = r.requests.filter((q) => q.outcome === "approved").length;
      const waiting = r.requests.filter((q) => q.outcome === "submitted").length;
      const drafts = r.requests.filter((q) => !q.outcome);
      const created = r.requests.filter((q) => q.no);
      const summary = [approved && `${approved} approved automatically`, waiting && `${waiting} waiting for approval`,
        drafts.length && `${drafts.length} left as drafts`].filter(Boolean).join(" · ");
      const first = created[0];
      UI.toast(first ? `Request ${first.no}${created.length > 1 ? ` and ${created.length - 1} more` : ""} created · ${summary}`
        : "Stock levels checked · No requests created", drafts.some((q) => q.submit_error) ? "warning" : "success",
      first ? this.highlightHref(first.no) : "#/requisitions");
      panel.innerHTML = `<div class="u-mb-3">${UI.callout("success", "", `
        Created ${plural(r.requests.length, "request")}:
        ${approved} approved automatically, ${waiting} waiting for approval${drafts.length ? `, ${drafts.length} left as drafts (${this.esc(drafts[0].submit_error || "")})` : ""}.`)}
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

  /** Where a line stands: ordered, at a supplier, waiting for a buyer, or still to be priced. */
  standCell(l, r) {
    const s = l.source || {};
    if (l.status === "cancelled") return UI.pill("Cancelled", "blocked");
    if (l.order_status) return statusBadge(l.order_status);
    if (s.po_no) return UI.statusChip("Ordered", "approved");
    if (s.method === "rfq") {
      const doc = r.rfq_work?.find((rfq) => rfq.no === s.rfq_no) || r.related_documents?.find((rfq) => rfq.no === s.rfq_no);
      if (doc?.status === "draft") return UI.statusChip("Quotation draft", "waiting");
      if (doc?.status === "award_proposed") return UI.statusChip("Award for approval", "waiting");
      if (doc?.status === "awarded") return UI.pill("Ready to order", "info");
      return UI.statusChip("Waiting for quotes", "waiting");
    }
    if (s.method === "contract" || s.method === "direct") return UI.pill("Ready to order", "info");
    if (s.method) return UI.pill("Waiting for the buyer", "waiting");
    const status = String(r.workflow_status || r.status || "").toLowerCase();
    if (["approved"].includes(status)) return UI.pill("Price to be found", "waiting");
    if (["pending", "submitted"].includes(status)) return UI.pill("Waiting for approval", "waiting");
    if (status === "draft" || status === "returned") return UI.pill("Not submitted yet", "draft");
    return UI.pill("Closed", "muted");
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
    return `<div id="actionNote" class="note-line" role="status"></div>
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
    const routing = r.approval?.routing ? `<p data-approval-routing>${this.esc(r.approval.routing)}</p>` : "";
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
          { key: "status", label: "Status" }, { key: "actions", label: "", sort: false }],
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
    on("sourceBtn", async (b) => {
      if (await UI.confirmAction({ title: `Choose how to buy ${r.id}?`,
        message: "Apply the buying rules and prepare any quotation requests for you to review.",
        confirmLabel: "Choose how to buy" }) && b.isConnected) await act("source", {}, b);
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

  requestActions(r) {
    const a = r.approval || {};
    return [
      a.can_withdraw ? '<button type="button" class="btn btn-sm" id="withdrawBtn">Withdraw</button>' : "",
      a.can_cancel ? '<button type="button" class="btn btn-sm" id="cancelReqBtn">Cancel request</button>' : "",
      a.can_remind ? '<button type="button" class="btn btn-sm" id="remindBtn">Send reminder</button>' : "",
      a.can_copy ? '<button type="button" class="btn btn-sm" id="copyBtn">Copy request</button>' : "",
    ].filter(Boolean);
  },

  mainAction(r) {
    if (r.approval?.can_submit) return `<button type="button" class="btn btn-primary" id="submitBtn">
      ${r.status === "returned" ? "Resubmit for approval" : "Submit for approval"}</button>`;
    const rfqs = this.sendableRfqs(r);
    if (rfqs.length) return `<button type="button" class="btn btn-primary" id="reqSendRfqs">Send ${plural(rfqs.length, "RFQ")}</button>`
      + (r.approval?.can_source ? '<button type="button" class="btn btn-sm" id="sourceBtn">Find suppliers</button>' : "");
    if (r.approval?.can_source) return '<button type="button" class="btn btn-primary" id="sourceBtn">Find suppliers</button>';
    return "";
  },

  routeActions(r) {
    if ((r.workflow_status || r.status) !== "approved" || !Auth.can("rfq.create")) return "";
    const status = new Map((r.related_documents || []).map((doc) => [doc.no, doc.status]));
    const lines = (r.lines || []).filter((line) => line.source && line.status !== "cancelled" && !line.source.po_no && !line.order_status
      && (!line.source.rfq_no || status.get(line.source.rfq_no) === "draft"));
    if (!lines.length) return "";
    const forms = lines.map((line) => {
      const route = line.source.route || line.source.method;
      return `<details class="req-detail-section"><summary>${this.esc(line.name || `Line ${line.line_no}`)} · ${this.esc(this.ROUTE_LABEL[route] || route)}</summary>
        <form class="u-stack" data-request-route="${this.esc(line.line_no)}">
          <label class="field">New buying route<select name="route">
            ${route !== "rfq" ? '<option value="rfq">Ask for quotes</option>' : ""}
            <option value="direct">Buy directly with the Manager’s approval</option>
          </select></label>
          <div class="form-grid" data-direct-fields ${route === "rfq" ? "" : "hidden"}>
            <label class="field">Supplier code<input name="supplier_code" list="req-route-suppliers" ${route === "rfq" ? "required" : "disabled"}></label>
            <label class="field">Unit price (₹)<input name="price" type="number" min="0.01" step="0.01" ${route === "rfq" ? "required" : "disabled"}></label>
          </div>
          <label class="field">Reason for changing the route<textarea name="reason" required></textarea></label>
          <div><button type="submit" class="btn btn-sm btn-primary">${route === "rfq" ? "Ask Manager" : "Change route"}</button></div>
          <p role="status" class="note-line"></p>
        </form></details>`;
    }).join("");
    return this.detailSection("Change buying route", '<datalist id="req-route-suppliers"></datalist>' + forms);
  },

  wireBuyingActions(r, root, refresh) {
    const send = root.querySelector("#reqSendRfqs");
    if (send) send.onclick = () => this.sendRfqs(send, this.sendableRfqs(r), root.querySelector("#actionNote"), refresh, [r]);
    const list = root.querySelector("#req-route-suppliers");
    if (!list) return;
    list.closest("details").addEventListener("toggle", async () => {
      const suppliers = await API.getJSON("/api/vendors?status=active").catch(() => []);
      if (list.isConnected) list.innerHTML = suppliers.map((vendor) =>
        `<option value="${this.esc(vendor.code || vendor.id)}">${this.esc(vendor.name)}</option>`).join("");
    }, { once: true });
    root.querySelectorAll("[data-request-route]").forEach((form) => {
      const fields = form.elements;
      const button = form.querySelector("button");
      fields.route.onchange = () => {
        const direct = fields.route.value === "direct";
        form.querySelector("[data-direct-fields]").hidden = !direct;
        fields.supplier_code.disabled = fields.price.disabled = !direct;
        fields.supplier_code.required = fields.price.required = direct;
        button.textContent = direct ? "Ask Manager" : "Change route";
      };
      form.onsubmit = async (event) => {
        event.preventDefault();
        if (button.disabled) return;
        const payload = Object.fromEntries(new FormData(form));
        const direct = payload.route === "direct";
        if (!await UI.confirmAction({ title: `Change how line ${form.dataset.requestRoute} of ${r.id} is bought?`,
          message: direct ? "The Manager must approve the direct buy." : "The buyer will review the new quotation request before sending it.",
          confirmLabel: button.textContent }) || !form.isConnected) return;
        const result = await this.send(button, `/api/requisitions/${encodeURIComponent(r.id)}/lines/${form.dataset.requestRoute}/route`,
          payload, form.querySelector("[role=status]"), "The buying route could not be changed.");
        if (!result.ok) return;
        const rfq = result.data.rfq_no;
        UI.toast(direct ? `Request ${r.id} · Waiting for the Manager to approve the direct buy`
          : `Request ${r.id} · ${rfq ? `${rfq} ready for the buyer to review` : "Buyer to review the quotation route"}`,
        "success", rfq ? `#/rfqs/${encodeURIComponent(rfq)}` : this.requestHref(r.id));
        await refresh();
      };
    });
  },

  costCentreText(code, name) {
    if (!code) return name ? this.esc(name) : "Unassigned";
    const label = name || this.formCostCentres?.find((row) => row.code === code)?.name;
    return `${label ? `${this.esc(label)} ` : ""}<span class="doc-no cell-muted">${this.esc(code)}</span>`;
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
    container.innerHTML = `<div class="rec-page req-page po-record">
      ${this.backLink()}${this.pageHeader(r, p, docs)}
      <div id="reqActionFields">${this.actionFields(r)}</div>
      ${this.pageTrail(r, p, docs, approval)}
      <section aria-label="Items">${this.pageItems(r, p, docs)}</section>
      <div class="req-pair">${this.pageApprovalCard(r, p, approval)}${this.pageAttachments(r)}</div>
      <div class="req-record-tabs">${UI.tabs("reqRecordTabs", [
        { key: "approval", label: "Approval & budget", html: this.pageBudget(r, p, approval) },
        ...(docs.pos.length ? [{ key: "pos", label: "Purchase orders", count: docs.pos.length, html: this.pageOrders(docs, p) }] : []),
        ...(docs.rfqs.length ? [{ key: "rfqs", label: "RFQs", count: docs.rfqs.length, html: this.pageRfqs(docs, p) }] : []),
        { key: "history", label: "History", html: this.pageHistory(p) },
      ], active)}</div>
      ${this.routeActions(r)}${this.forwardBuyPanel(r)}${this.pathCards(r)}
    </div>`;
    const refresh = () => this.renderDetail(container, r.id, true);
    container.querySelectorAll("[data-req-tab]").forEach((link) => link.onclick = (event) => {
      event.preventDefault();
      UI.showTab("reqRecordTabs", link.dataset.reqTab);
      container.querySelector(`#reqRecordTabs-tab-${link.dataset.reqTab}`)?.focus();
    });
    const menu = container.querySelector(".req-rfq-menu");
    menu?.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || !menu.open) return;
      menu.open = false;
      menu.querySelector("summary").focus();
    });
    this.wireApproval(r, container, refresh);
    this.wireBuyingActions(r, container, refresh);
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

  tabLink(key, label) {
    return `<a href="#reqRecordTabs-panel-${key}" data-req-tab="${key}">${this.esc(label)}</a>`;
  },

  originLink(o) {
    const base = { mrp: "mrp", store_check: "store-check", forward_buy: "forward-buys" }[o.kind];
    return base ? this.recordLink(base, o.ref) : "";
  },

  pageStatus(r, p, docs) {
    const status = r.workflow_status || r.status;
    if (["pending", "submitted"].includes(status)) {
      return p.waiting?.you ? ["Waiting for you", "waiting"] : [`Waiting for ${p.waiting?.name || "approval"}`, "waiting"];
    }
    if (status === "approved" && docs.openRfqs.length) {
      return ["Being bought", "info"];
    }
    return ({ draft: ["Draft", "draft"], returned: ["Sent back", "waiting"], rejected: ["Rejected", "rejected"],
      cancelled: ["Cancelled", "draft"], approved: ["Approved", "approved"], closed: ["Closed", "draft"] })[r.status]
      || [UI.sentenceCase(String(r.status || "").replace(/_/g, " ")), "info"];
  },

  decisionButtons(r) {
    if (!r.approval?.can_act) return "";
    return `<button type="button" class="btn btn-danger" id="rejectBtn">Reject</button>
      <button type="button" class="btn" id="returnBtn">Send back</button>
      <button type="button" class="btn" id="lowerBtn">Approve less</button>
      <button type="button" class="btn btn-primary rec-main-action" id="approveBtn">Approve</button>`;
  },

  pageHeader(r, p, docs) {
    const [label, tone] = this.pageStatus(r, p, docs);
    return `<header class="card rec-head">
      <div><div class="rec-head-title"><h1 class="doc-no">${this.esc(r.id)}</h1>${UI.statusChip(label, tone)}</div>
        ${this.pageFacts(r, p)}</div>
      <div class="rec-head-actions" id="reqActions">${this.requestActions(r).join("")}${this.pageRfqMenu(docs)}
        ${this.mainAction(r)}${this.decisionButtons(r)}</div>
    </header>`;
  },

  pageRfqMenu(docs) {
    const links = docs.liveRfqs.filter((doc) => this.recordLink("rfqs", doc.no));
    if (!links.length) return "";
    return `<details class="req-rfq-menu"><summary class="btn btn-sm btn-primary">
      Open RFQs (${links.length}) <i class="ti ti-chevron-down" aria-hidden="true"></i></summary>
      <ul>${links.map((doc) => `<li><a href="${this.esc(this.recordLink("rfqs", doc.no))}">
        <span class="doc-no">${this.esc(doc.no)}</span>
        <span class="cell-muted">${this.esc(doc.category ? doc.category + " · " : "")}${doc.quotes} of ${doc.suppliers} quotes</span>
      </a></li>`).join("")}</ul>
    </details>`;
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

  /** The header's facts: who asked, for which department, by when, for how much. */
  pageFacts(r, p) {
    const late = r.need_by && p.need_by_past;
    const o = p.origin || {};
    const title = o.kind === "mrp" ? "MRP shortages" : r.title || "Purchase request";
    const facts = [
      ["Item", this.esc(title)],
      ...(o.ref ? [["Raised from", UI.documentNumber(o.ref, { href: this.originLink(o), showType: false })]] : []),
      ["Requester", this.esc(r.requested_by || "—")],
      ["Department", this.esc(p.department || "—")],
      ["Location", this.esc(r.ship_to_name || "—")],
      ["Due date", `<span${late ? ' class="req-overdue"' : ""}>${this.esc(UI.date(r.need_by))}</span>`],
      ["Estimated value", `<strong>${this.amount(r.amount)}</strong>`],
    ];
    return `<dl class="req-facts" aria-label="Request facts">${facts.map(([label, value]) =>
      `<div><dt>${label}</dt><dd>${value}</dd></div>`).join("")}</dl>`;
  },

  /** Who approved (or Autopilot), what is still waiting, and the one budget line an approver needs; the rest is in the Approval & budget tab. */
  pageApprovalCard(r, p, approval) {
    const status = approval.status;
    let line;
    if (approval.approved) {
      const who = approval.policy ? "Autopilot" : approval.name || "an approver";
      line = `Approved by ${this.esc(who)}${approval.at ? ` · ${this.esc(UI.date(approval.at, { short: true }))}` : ""}`;
    } else if (["rejected", "returned"].includes(status)) {
      line = `${status === "rejected" ? "Rejected" : "Sent back"}${approval.name ? ` by ${this.esc(approval.name)}` : ""}`;
    } else if (p.waiting) line = `Waiting for ${this.esc(p.waiting.you ? "you" : p.waiting.name)}`;
    else line = status === "draft" ? "Not submitted for approval yet" : "No approval recorded";
    const budgets = p.budget || [];
    const risk = budgets.find((b) => b.status === "over") || budgets.find((b) => b.status === "warn");
    const budget = risk ? `${risk.status === "over" ? "Over budget" : "Budget nearly used"} · ${this.percent(risk.used_pct)} used` : "";
    const dupes = [...new Set((r.checks?.duplicates || []).filter((d) => !d.overridden && d.other_request).map((d) => d.other_request))];
    return `<section class="card req-approved" aria-label="Approval"><h2>Approval</h2>
      <p>${line}</p>
      ${budget ? `<p class="req-risk">${this.tabLink("approval", budget)}</p>` : ""}
      ${dupes.length ? `<p class="req-risk">Possible duplicate · ${dupes.map((no) => this.linkedNumber("requisitions", no)).join(", ")}</p>` : ""}
    </section>`;
  },

  pageAttachments(r) {
    const files = r.attachments || [];
    const kb = (size) => size >= 1048576 ? `${(size / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(size / 1024))} KB`;
    return `<section class="card req-attachments" aria-label="Attachments"><h2>Attachments</h2>
      ${files.length ? `<ul class="u-list">${files.map((f) => `<li><a href="/api/files/${this.esc(f.id)}" download>${this.esc(f.name)}</a>
        <span class="cell-muted">${this.esc(kb(f.size))}</span></li>`).join("")}</ul>` : UI.recordEmpty("No files attached.")}
    </section>`;
  },

  /** The shared trail (UI.recordTrail): Request, Approved, RFQ, PO, Goods received, Invoice, Paid; only the steps that apply. */
  pageTrail(r, p, docs, approval) {
    const total = this.liveCount(r);
    const progress = p.trail?.item_progress || {};
    const inv = r.invoicing || { pos: 0, entered: 0, paid: 0 };
    const only = (list, base) => list.length === 1 ? this.recordLink(base, list[0].no) : "";
    const stopped = ["rejected", "cancelled"].includes(approval.status) || r.status === "cancelled";
    const ordered = Boolean(total && docs.ordered >= total);
    const received = progress.ordered > 0 && progress.received >= progress.ordered && !progress.part_received;
    const everyPo = (count) => inv.pos > 0 && count >= inv.pos;
    const approver = approval.policy ? "Autopilot" : approval.name;
    const steps = [
      { name: "Request", done: true, lines: [r.approval?.can_submit ? "Ready to submit" : r.created_at && UI.date(r.created_at, { short: true }), this.esc(r.requested_by || "")] },
      { name: "Approved", done: approval.approved, bad: ["rejected", "returned"].includes(approval.status),
        lines: [approval.approved ? [approver && `by ${this.esc(approver)}`, approval.at && UI.date(approval.at, { short: true })].filter(Boolean).join(" · ")
          : ({ rejected: "Rejected", returned: "Sent back" }[approval.status] || (p.waiting ? `Waiting for ${this.esc(p.waiting.you ? "you" : p.waiting.name)}` : ""))] },
      (docs.liveRfqs.length || (p.buying?.rfq?.lines || 0) > 0) && { name: "RFQ", href: only(docs.liveRfqs, "rfqs"),
        done: docs.liveRfqs.length > 0 && !docs.openRfqs.length, part: docs.quotes > 0,
        lines: [docs.liveRfqs.length ? `${docs.quotes} of ${docs.invited} quotes` : ""] },
      { name: "PO", href: only(docs.pos, "purchase-orders"), done: ordered, part: docs.pos.length > 0,
        lines: [docs.pos.length ? plural(docs.pos.length, "PO") : ""] },
      { name: "Goods received", done: received, part: progress.received > 0,
        lines: [progress.ordered ? `${progress.received || 0} of ${plural(progress.ordered, "item")}` : ""] },
      { name: "Invoice", done: everyPo(inv.entered), part: inv.entered > 0, lines: [inv.pos ? `${inv.entered} of ${plural(inv.pos, "PO")}` : ""] },
      { name: "Paid", done: everyPo(inv.paid), part: inv.paid > 0, lines: [inv.pos ? `${inv.paid} of ${plural(inv.pos, "PO")}` : ""] },
    ].filter(Boolean);
    const now = stopped ? -1 : steps.findIndex((step) => !step.done);
    return `<section class="card req-trail" id="reqTrail" aria-label="Trail">${UI.recordTrail({
      label: "Request trail", plain: true, now, steps,
    })}</section>`;
  },

  pageTable(label, headings, rows, total = "") {
    return `<section class="card"><div class="table-wrap"><table class="data-table" aria-label="${label}">
      <thead><tr>${headings.map(([heading, numeric]) => `<th scope="col"${numeric ? ' class="num"' : ""}>${heading}</th>`).join("")}</tr></thead>
      <tbody>${rows || `<tr><td colspan="${headings.length}" class="cell-muted">No ${label.toLowerCase()} yet.</td></tr>`}</tbody>
      ${rows && total ? `<tfoot><tr>${total}</tr></tfoot>` : ""}</table></div></section>`;
  },

  pageItems(r, p, docs) {
    const rows = (r.lines || []).map((line) => {
      const route = p.lines?.[line.line_no]?.route;
      const kind = route?.kind;
      const label = kind === "contract" ? "Contract" : kind === "rfq" ? "RFQ" : (route?.label || "").split(" · ")[0];
      const orders = docs.pos.filter((doc) => doc.item_lines?.includes(line.line_no)).map((doc) => doc.no);
      const rfqs = route?.rfq_no ? [route.rfq_no] : docs.liveRfqs.filter((doc) => doc.item_lines?.includes(line.line_no)).map((doc) => doc.no);
      const links = orders.length ? orders.map((no) => this.linkedNumber("purchase-orders", no))
        : rfqs.map((no) => this.linkedNumber("rfqs", no));
      return `<tr><td>${this.esc(line.line_no)}</td>
        <td title="${this.esc(line.item_code || "")}">${this.esc(line.name || "Item")}</td>
        <td class="num">${this.esc(this.quantity(line.qty, line.uom))}</td><td class="num">${this.amount(line.value)}</td>
        <td>${label ? UI.pill(label, kind === "contract" ? "brand" : "draft", { dot: false }) : "—"}</td>
        <td>${links.join(", ") || "—"}</td><td>${this.standCell(line, r)}</td></tr>`;
    }).join("");
    return this.pageTable("Items", [["#"], ["Item"], ["Qty", true], ["Estimate", true], ["How bought"], ["Document"], ["Status"]], rows,
      `<td colspan="3">Total (estimate)</td><td class="num">${this.amount(r.amount)}</td><td colspan="3"></td>`);
  },

  pageOrders(docs, p) {
    const rows = docs.pos.map((po) => `<tr><td>${this.linkedNumber("purchase-orders", po.no)}</td>
      <td>${this.esc(po.supplier_name || po.supplier)}</td><td class="num">${po.item_lines?.length ?? "—"}</td>
      <td class="num">${this.amount(po.total)}</td>
      <td>${this.esc([po.sent_at && UI.date(po.sent_at), po.sent_by].filter(Boolean).join(" · ") || "—")}</td>
      <td>${this.esc(UI.date(po.due_date))}</td><td>${po.status === "acknowledged" ? UI.statusChip("Accepted", "approved") : statusBadge(po.status)}</td></tr>`).join("");
    return this.pageTable("Purchase orders", [["Purchase order"], ["Supplier"], ["Items", true], ["Value incl. GST", true],
      ["Sent"], ["Delivery due"], ["Status"]], rows,
      `<td>${plural(docs.pos.length, "PO")}</td><td></td><td class="num">${docs.ordered}</td><td class="num">${this.amount(p.trail?.po_total)}</td>
      <td colspan="3">${p.trail?.po_taxable != null ? `${this.amount(p.trail.po_taxable)} before GST` : ""}</td>`);
  },

  pageRfqs(docs, p) {
    const rows = docs.rfqs.map((doc) => {
      const chip = doc.status === "sent" ? UI.statusChip(doc.quotes ? "Waiting for quotes" : "No quotes yet", "waiting") : statusBadge(doc.status);
      const items = [doc.category, plural(doc.item_lines?.length || 0, "item"), this.amount(doc.estimate)].filter(Boolean).join(" · ");
      return `<tr><td>${this.linkedNumber("rfqs", doc.no)}</td><td>${this.esc(items)}</td>
        <td class="num">${doc.suppliers}</td><td class="num">${doc.quotes} of ${doc.suppliers}</td>
        <td>${this.esc(UI.date(doc.due_date))}</td><td>${chip}</td></tr>`;
    }).join("");
    const rfq = p.buying?.rfq || {};
    return this.pageTable("RFQs", [["RFQ"], ["Items"], ["Suppliers invited", true], ["Quotes in", true], ["Due"], ["Status"]], rows,
      `<td>${plural(docs.liveRfqs.length, "RFQ")}</td><td>${plural(rfq.lines || 0, "item")} · ${this.amount(rfq.value)} estimate</td>
        <td class="num">${docs.invited}</td><td class="num">${docs.quotes} of ${docs.invited}</td><td colspan="2"></td>`);
  },

  pageBudget(r, p, approval) {
    const a = r.approval || {};
    const [code, version] = [approval.step?.rule_code || a.rule_code, approval.step?.rule_version ?? a.rule_version];
    const rule = code ? `${UI.ruleWords(code)}${version != null ? `, version ${version}` : ""}` : "";
    const reason = p.approval_limit != null ? `Approval band for requests above ${this.amount(p.approval_limit)}`
      : p.automatic_limit_exceeded ? `${this.amount(r.amount)} is above the ${this.amount(p.auto_limit)} automatic limit`
        : p.waiting?.reason || a.band;
    const decision = UI.facts([
      ["Rule", rule ? this.esc(rule) : "—"],
      ["Why it was routed", reason ? this.esc(UI.displayText(this.managerRole(reason))) : "—"],
      [approval.approved ? "Approved by" : "Approver", this.esc(approval.policy ? "Approval rule" : approval.person || p.waiting?.name || "—")],
      ["When", approval.at ? this.esc(UI.dateTime(approval.at)) : "—"],
      ["Approver’s note", this.esc(approval.note || "—")],
    ]);
    const budget = (p.budget || []).map((b) => UI.facts([
      ["Budget", this.esc(b.level === "location" ? "Plant budget" : "Company budget")],
      ["Account", this.esc([b.account.replace(/^\d+\s+/, ""), b.period].filter(Boolean).join(" · "))],
      ["Cost centre", this.esc((b.cost_centre_names || b.cost_centres)?.map((c) => c.replace(/^[A-Z0-9-]+ · /, "")).join(", ") || b.holder || "—")],
      ["Budget total", this.amount(b.budget)],
      ["Committed before", this.amount(b.before)],
      ["This request", this.amount(b.this)],
      ["After this request", `<strong>${this.amount(b.committed_after)}${b.used_pct == null ? "" : ` (${this.percent(b.used_pct)} used)`}</strong> · ${this.amount(b.after)} left`],
    ])).join("");
    return `<section class="card req-approval-budget">
      <div><h2>Approval</h2>${decision}</div>
      <div><h2>Budget</h2>${budget || UI.recordEmpty("No budget recorded.")}</div>
    </section>`;
  },

  pageHistory(p) {
    const bases = { RFQ: "rfqs", PO: "purchase-orders", GRN: "receiving", GR: "receiving", MRP: "mrp", REQ: "requisitions" };
    const title = (value) => {
      const text = UI.displayText(value);
      let html = "", end = 0;
      for (const match of text.matchAll(UI.documentPattern())) {
        const no = match[0];
        const base = bases[no.split("-")[0]];
        if (!base) continue;
        html += this.esc(text.slice(end, match.index)) + this.linkedNumber(base, no);
        end = match.index + no.length;
      }
      return html + this.esc(text.slice(end));
    };
    const rows = (p.history || []).map((event) => `<tr><td>${event.at ? this.esc(UI.dateTime(event.at)) : "—"}</td>
      <td>${this.esc(this.managerRole(event.by) || "—")}</td><td>${title(event.title)}
      ${event.detail ? `<div class="cell-muted">${this.esc(UI.displayText(event.detail))}</div>` : ""}</td></tr>`).join("");
    return this.pageTable("History", [["When"], ["Who"], ["What"]], rows);
  },

  getMaterial(no) {
    return API.getJSON(`/api/material-requests/mine/${encodeURIComponent(no)}`);
  },

  materialHref(no) {
    return `#/requisitions/${encodeURIComponent(no)}?kind=material`;
  },

  materialFacets(r) {
    const row = this.materialRow(r);
    const owner = r.purchases?.find((p) => p.status === "submitted")?.waiting_for || ({
      store_issue: "Store team", store_check: "Store team", stock_review: "Store team",
      sourcing: "Buyer", quotation: "Buyer", order: "Buyer", approval: "Approver", request: "Purchase request owner",
    })[row.stage] || r.requester_name;
    return [
      ["Owner", this.esc(owner)], ["Next step", this.esc(row.next)],
      ["Where it is now", this.esc(this.STAGES[row.stage])], ["Needed by", UI.date(r.need_by)],
      ["Deliver to", this.esc(r.location_name)], ["Requested by", this.esc(r.requester_name)],
      ["Estimate", UI.wholeMoney(r.amount)],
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
      container.innerHTML = this.backLink() + UI.objectHeader({
        title: row.title || "Material request", number: no, status: statusBadge(row.purchase_status || row.status),
        facets: this.materialFacets(r),
      }) + `<div class="doc-layout req-object-layout">
        <div class="doc-main">${this.linesCard(r, false, true)}</div>
        <aside class="doc-side">${this.insight(r, true)}<div data-record-activity></div>
          ${UI.card({ title: "Activity", body: UI.timeline(this.materialActivity(r).reverse()) })}
          ${this.materialRelated(r)}</aside>
      </div>`;
      void UI.activity(container.querySelector("[data-record-activity]"), { type: "material_request", id: no });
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
