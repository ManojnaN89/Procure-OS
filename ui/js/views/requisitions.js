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

  /** One plain sentence of where this request stands on its plan line, instead of a second stage strip. */
  async planLine(no) {
    const box = document.getElementById("reqPlanLine");
    if (!box) return;
    try {
      const chain = await API.getJSON(`/api/trace/chain/request/${encodeURIComponent(no)}?soft=true`);
      if (!document.body.contains(box)) return;
      const rows = chain.rows || [];
      if (!rows.length) {
        box.innerHTML = "";
        return;
      }
      const index = rows.findIndex((row) => row.kind === chain.stage);
      const current = rows[index];
      box.innerHTML = `<p class="cell-muted u-mt-0 u-mb-3">On plan line
        <a class="doc-no" href="#/plan-tracker">${this.esc(chain.plan_no || "")}</a> ·
        ${current ? `Stage ${index + 1} of ${rows.length} (${this.esc(current.label || planStageName(current.kind))}${current.who ? `, waiting for ${this.esc(current.who)}` : ""})` : "Plan to RFQ complete"} ·
        <a href="#/plan-tracker">see Plan to RFQ</a></p>`;
    } catch {
      box.innerHTML = "";
    }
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
    return this.renderList(container, Router.context?.workArea && Router.context.menu?.key === "purchasing-workbench", params);
  },

  VIEWS: [
    { key: "open", label: "Open", test: (r) => !["cancelled", "rejected", "closed", "ordered", "issued"].includes(r.status) },
    {
      key: "needs_me", label: "Needs my decision", test: (r) => r.needs_me,
      emptyTitle: "Nothing is waiting for your decision",
    },
    {
      key: "material", label: "Material needs", test: (r) => r.material,
      emptyTitle: "No material needs",
    },
    { key: "drafts", label: "Drafts", test: (r) => !r.material && ["draft", "returned"].includes(r.status) },
    { key: "approved", label: "Approved", test: (r) => (r.purchase_status || r.status) === "approved" },
    { key: "waiting", label: "Waiting for approval", test: (r) => ["pending", "submitted"].includes(r.purchase_status || r.status) },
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
      const [rows, material] = await Promise.all([
        API.getJSON(`/api/requisitions${this.mine ? "?mine=true" : ""}`),
        this.includeMaterial ? API.getJSON("/api/material-requests/mine?worklist=true") : { requests: [] },
      ]);
      if (!wrap.isConnected || turn !== this.listTurn) return;
      const purchases = new Map(rows.map((r) => [r.id, r]));
      this.rows = [...rows, ...material.requests.map((r) => this.materialRow(r, purchases))].sort((a, b) =>
        (Date.parse(b.created_at) || 0) - (Date.parse(a.created_at) || 0) || b.id.localeCompare(a.id));
      this.drawList();
    } catch (error) {
      if (wrap.isConnected && turn === this.listTurn) wrap.innerHTML = error.status === 403
        ? UI.noAccess({ what: "requests", error })
        : UI.errorState({ title: "Requests could not load" });
    }
  },

  materialRow(r, purchases = new Map()) {
    const purchase = r.purchases?.find((linked) => !["cancelled", "rejected"].includes(linked.status)) || r.purchases?.[0];
    const id = r.no;
    const terminal = ["issued", "cancelled"].includes(r.status);
    const checked = ["confirmed", "corrected"].includes(r.store_check_status);
    const ready = r.ready_to_issue ?? r.lines?.some((line) => line.reserved_qty && line.reserved_qty !== "0");
    const checkOutcome = { sent_back: "Planner to review the stock check", rejected: "Stock check rejected" }[r.store_check_status];
    const stage = terminal ? r.status : checkOutcome ? "store_check" : purchase ? this.stageOf(purchase) :
      ready ? "store_issue" : checked ? "stock_review" : "store_check";
    return {
      ...r, id, mine: true, material: true,
      title: (r.lines || []).map((l) => `${l.item_name} · ${this.quantity(l.qty ?? l.entered_qty ?? l.need_qty, l.entered_uom || l.uom)}`).join(", "),
      amount: r.purchases?.length === 1 ? purchases.get(purchase?.id)?.amount : null,
      stage,
      purchase_status: terminal ? "" : purchase?.status,
      next: terminal ? "View activity" : checkOutcome || (purchase ? this.nextStep(purchase) : ({
        store_issue: "Store team to issue stock", stock_review: "Store team to review uncovered items", store_check: "Store team to check stock",
      })[stage]),
    };
  },

  drawList() {
    const tabs = document.getElementById("reqTabs");
    const wrap = document.getElementById("tableWrap");
    if (!tabs || !wrap) return;
    const requesterOrder = ["drafts", "waiting", "approved", "all", "material", "open", "needs_me"];
    const base = this.requester ? requesterOrder.map((key) => {
      const view = this.VIEWS.find((item) => item.key === key);
      return ["waiting", "approved"].includes(key) ? { ...view, test: (r) => !r.material && view.test(r) } : view;
    }) : this.VIEWS;
    const views = [...base, ...(this.sourcing ? [
      { key: "contract", label: "Contract price", test: (r) => r.buying_routes?.some((x) => x.route === "contract") },
      { key: "rfq", label: "Needs quotes", test: (r) => r.buying_routes?.some((x) => x.route === "rfq") },
      { key: "single_source", label: "Single source", test: (r) => r.buying_routes?.some((x) => x.route === "single_source") },
    ] : [])].filter(({ key }) =>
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
    const bulk = pick ? UI.bulkBar({ actions: (primaryBulk ? `<button type="button" class="btn btn-sm" data-req-bulk>${pick === "source" ? "Source selected" : "Approve selected"}</button>` : "")
      + (this.sourcing && Auth.can("rfq.send") ? '<button type="button" class="btn btn-sm" data-req-send-rfqs disabled>Send RFQs</button>' : "") }) : "";
    const now = Date.now();
    const recent = (r) => {
      const age = now - Date.parse(r.created_at);
      return !r.material && age >= 0 && age < 5 * 60 * 1000;
    };
    const table = UI.dataTable({
      label: "Purchase requisitions", open: true, select: Boolean(pick), minWidth: 740,
      columns: [
        { key: "request", label: "Request and items" },
        { key: "status", label: "Status", width: 145 },
        ...(this.sourcing ? [{ key: "route", label: "Buying route", width: 145 }] : []),
        ...(this.sourcing ? [{ key: "due", label: "Need by", width: 120 }, { key: "requester", label: "Asked by", width: 135 }]
          : [{ key: "stage", label: "Where it is now", width: 132 }]),
        { key: "next", label: "Next step", width: 160 },
        { key: "amount", label: "Estimate", numeric: true, width: 125 },
      ],
      rows: rows.map((r) => ({
        key: r.id,
        highlight: r.id === this.highlight || recent(r),
        selected: r.id === this.highlight,
        selectable: pick !== "source" || r.status === "approved",
        values: { request: r.title || r.id, amount: r.amount, due: r.need_by },
        cells: {
          request: UI.recordButton([r.title || r.id, r.items === 1 && r.first_quantity ? UI.quantity(r.first_quantity, r.first_uom) : ""].filter(Boolean).join(" · "),
            r.title && r.title !== r.id ? r.id : ""),
          route: this.buyingRoutes(r.buying_routes),
          amount: UI.wholeMoney(r.amount),
          status: statusBadge(r.purchase_status || r.status),
          due: UI.date(r.need_by), requester: UI.tableText(r.requested_by || "—"),
          stage: UI.tableText(this.STAGES[this.stageOf(r)]),
          next: UI.tableText(r.priority === "urgent" ? `Urgent · ${this.nextStep(r)}` : this.nextStep(r)),
        },
      })),
      empty: view.emptyTitle || "No requests yet",
    });
    wrap.innerHTML = `<div class="card">${bulk}${table}</div>${rows.length === 500 ? '<div class="card-foot cell-muted">First 500 records</div>' : ""}`;
    const button = wrap.querySelector("[data-req-bulk]");
    const send = wrap.querySelector("[data-req-send-rfqs]");
    const sendable = (keys) => [...new Set(rows.filter((row) => keys.includes(row.id))
      .flatMap((row) => (row.buying_routes || []).filter((route) => route.waiting_to_send).map((route) => route.rfq)))];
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
    if (highlighted) {
      wrap.querySelector(`[data-row-key="${CSS.escape(highlighted.id)}"]`)?.scrollIntoView({ block: "nearest" });
      this.scrollToHighlight = false;
    }
    if (button) button.onclick = () => {
      const keys = this.listTable.selected();
      if (keys.length) UI.confirmInline(button, {
        question: `${pick === "source" ? "Source" : "Approve"} ${plural(keys.length, "request")}?`,
        onYes: () => this.actOnSelected(pick, keys),
      });
    };
    if (send) send.onclick = () => {
      const rfqs = sendable(this.listTable.selected());
      if (!rfqs.length) return;
      UI.confirmInline(send, { question: `Send ${plural(rfqs.length, "RFQ")} to the invited suppliers?`,
        onYes: () => RfqsView.sendSelected(rfqs, document.getElementById("reqBulkNote"), null, () => this.loadList()) });
    };
  },

  buyingRoutes(routes = []) {
    const chips = routes.map(({ route, quotes, supplier }) => {
      const label = route === "rfq" && quotes ? plural(quotes, "quote") : RfqsView.ROUTE_WORDS[route] || route;
      return UI.statusChip([label, supplier].filter(Boolean).join(" · "), route === "contract" ? "done" : route === "rfq" ? "waiting" : "info");
    });
    return [...new Set(chips)].join(" ") || UI.tableText("No data yet", "cell-muted");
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

  nextStep(r) {
    if (r.next) return r.next;
    return ({
      request: r.status === "returned" ? "Review and resubmit" : "Submit request",
      approval: r.waiting_for ? `Waiting for ${r.waiting_for}` : "Approver to decide",
      sourcing: "Buyer to find suppliers", quotation: "Buyer to follow up on quotes",
      order: "Follow the purchase order", ended: "View activity",
    })[this.stageOf(r)] || "View activity";
  },

  async previewRequest(key, opener, { host = document.getElementById("reqPreview"),
    row = this.rows?.find((r) => r.id === key), onUpdate } = {}) {
    if (!host) return;
    if (!row) return;
    const href = row.material ? this.materialHref(key) : `#/requisitions/${encodeURIComponent(key)}`;
    if (!onUpdate) this.listTable?.select(key);
    const panel = UI.openPreview(host, {
      id: "requestPreviewPanel", title: row.title || "Request", number: key, href,
      status: statusBadge(row.purchase_status || row.status),
      body: UI.skeletonRows(3, "Loading request"),
    }, { opener, onClose: () => {
      if (!onUpdate) this.listTable?.select(null);
      if (!opener?.isConnected) {
        const button = [...document.querySelectorAll("#tableWrap [data-row-key]")].find((tr) => tr.dataset.rowKey === key)
          ?.querySelector("[data-row-open]");
        (button || document.getElementById("listSearch"))?.focus({ preventScroll: true });
      }
    } });
    try {
      const r = row.material ? await this.getMaterial(key) : await API.getRequisition(encodeURIComponent(key));
      if (!panel.isConnected) return;
      if (row.material) {
        const material = this.materialRow(r);
        UI.refreshPanel(panel, {
          id: panel.id, number: key, href, title: material.title || "Material request",
          status: statusBadge(material.purchase_status || material.status),
          facets: this.materialFacets(r), items: `<div data-req-items>${this.itemTable(r, true, true)}</div>`,
          insight: this.insight(r, true), activity: this.materialActivity(r), body: this.materialRelated(r),
        });
        this.wireItemRows(panel, r, true);
        panel.querySelector("h2").focus({ preventScroll: true });
        return;
      }
      const draw = (record) => {
        UI.refreshPanel(panel, {
          id: panel.id, title: record.title, number: key, href, status: statusBadge(record.status),
          facets: this.requestFacets(record), items: `<div data-req-items>${this.itemTable(record, false, true)}</div>`,
          insight: this.insight(record), activity: this.activityEvents(record),
          body: this.budgetSummary(record) + this.relatedDocuments(record) + this.actionFields(record)
            + this.forwardBuyPanel(record) + this.pathCards(record),
          footer: `<div class="btn-row">${this.mainAction(record)}${this.approvalButtons(record)}${this.requestActions(record).join("")}</div>`,
        });
        this.wireItemRows(panel, record);
        panel.querySelector("h2").focus({ preventScroll: true });
        const refresh = async () => {
          if (!panel.isConnected) return;
          try {
            const refreshed = await API.getRequisition(encodeURIComponent(key));
            if (panel.isConnected) draw(refreshed);
            if (onUpdate) await onUpdate(refreshed);
          } catch {
            if (panel.isConnected) panel.querySelector("#actionNote").textContent = "Decision saved. Open the full page to see the new status.";
          }
          if (panel.isConnected && !onUpdate) await this.loadList();
        };
        this.wireApproval(record, panel, refresh);
        this.wirePath(record, panel, refresh);
        this.wireForwardBuy(record.forward_buy, panel, refresh);
      };
      draw(r);
    } catch (error) {
      if (panel.isConnected) panel.querySelector(".suite-side-body").innerHTML = error.status === 403
        ? UI.noAccess({ what: "this request" }) : UI.errorState({ title: "Request could not load" });
    }
  },

  sourcingDestination(result) {
    const rfqs = result.rfqs || [];
    return {
      message: rfqs.length ? "Buyer to review the quotation requests" : result.manual ? "Buyer to review sourcing" : "Eligible items move to ordering",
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
            refused.push(`${id} (not ready to source)`);
            continue;
          }
          const res = await API.postJSON(`/api/requisitions/${path}/source`, {});
          if (res.ok) {
            completed.push({ no: id, next: this.sourcingDestination(res.data) });
          } else refused.push(`${id} (${this.failWords(res, "Could not source")})`);
        } catch (error) {
          refused.push(`${id} (${error.message || "Could not source"})`);
        }
      }
    }
    const outcome = (next) => action === "source" ? "sourced" : next?.status === "approved" ? "approved" : "approval recorded";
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

  /** The person's own department centre at a place, from the form API (its first matching row). */
  defaultCostCentre(place) {
    return (this.formCostCentres || []).find((c) => c.location_code === place) || null;
  },

  /** The select's options, with the centre at the chosen place picked; no match means the server derives one. */
  costCentreOptions(place) {
    const chosen = this.defaultCostCentre(place);
    const centres = this.formCostCentres || [];
    return `${centres.length ? '<option value="">Choose…</option>' : ""}${centres.map((c) => `<option value="${this.esc(c.code)}"${chosen && c.code === chosen.code ? " selected" : ""}>${this.esc(c.name)} (${this.esc(c.code)})</option>`).join("")}`;
  },

  /** Cost-centre choices for a split stay at the line's delivery place. */
  allocationCostCentreOptions(place) {
    const centres = (this.formCostCentres || []).filter((c) => c.location_code === place);
    return `<option value="">Choose cost centre…</option>${centres.map((c) => `<option value="${this.esc(c.code)}">${this.esc(c.name)} (${this.esc(c.code)})</option>`).join("")}`;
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
      if (item) {
        const status = row.querySelector(".req-avail");
        status.hidden = false;
        if (item.free_stock != null) status.insertAdjacentHTML("beforeend", " " + UI.statusChip(`${UI.quantity(item.free_stock, item.stock_uom)} free`, "done"));
        if (item.basis?.startsWith("contract ")) status.insertAdjacentHTML("beforeend", " " + UI.statusChip(
          [item.supplier, item.basis, UI.wholeMoney(item.rate)].filter(Boolean).join(" · "), "info"));
      }
    }
    const facts = (result?.lines || []).map((line) => [[line.item, line.basis].filter(Boolean).join(" · "), UI.wholeMoney(line.value)]);
    const budget = (result?.budget || []).map((row) => [`${row.name || "Budget"} · ${row.account}`, `${formatQty(row.used_pct)}% used · ${formatQty(row.after_pct)}% if bought`]);
    const offers = [...estimates].filter(([row, line]) => line?.free_stock != null && !items.get(row.querySelector(".req-item").value)?.direct_purchase);
    entry.querySelector("[data-req-estimate]").innerHTML = UI.card({
      title: "Estimate",
      body: facts.length ? UI.facts([...facts, ["Estimated GST", UI.money(result.gst, true)], ["Total if bought", UI.money(result.total, true)],
        ...(budget.length ? budget : [["Budget", "No data yet"]])].map(([label, value]) => [label, this.esc(value)]))
        : UI.recordEmpty("No data yet"),
    }) + UI.insight({ summary: offers.length ? offers.map(([, line]) =>
      `${line.item} has ${UI.quantity(line.free_stock, line.stock_uom)} free at the selected location. The store checks availability when you save.`).join(" ") : "No data yet" });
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
            <label class="field">Cost centre<select id="reqCostCentre">${this.costCentreOptions(form.location)}</select></label>
          </div><label class="field u-mt-3">Purpose (optional)<textarea id="reqWhy" rows="2"></textarea></label>`)}
          ${UI.formSection("Items", `<div class="req-entry-fields req-entry-labels" style="grid-template-columns:minmax(0,3fr) minmax(0,1.2fr) minmax(0,1fr) minmax(0,1fr) 2rem" aria-hidden="true"><strong>Item</strong><strong>Quantity</strong><strong class="num">Rate</strong><strong class="num">Amount</strong></div>
            <div id="reqLines">${row()}</div><div class="req-row-controls">
              <button type="button" class="btn btn-sm" id="addLine">Add item</button>
              <div id="reqUndoRow" class="u-row" hidden><span id="reqUndoMessage" class="cell-muted" role="status"></span>
                <button type="button" class="btn btn-ghost btn-sm" id="reqUndo">Undo</button></div>
            </div>`)}
          ${UI.formSection("Attachments", '<label class="field">Add file<input type="file" id="reqAttachments" multiple></label><div data-req-attachments></div>')}
          </div>
          <aside class="doc-side u-stack" data-req-estimate>${UI.card({ title: "Estimate", body: UI.recordEmpty("No data yet") })}</aside>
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
        el.querySelector(".req-qty").required = Boolean(choice);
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
      qty.onblur = () => UI.fieldError(qty, item.value && !qty.validity.valid ? "Enter a quantity above zero." : "");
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
        if (centre.value && !rows.some((el) => el.querySelector(".req-part"))) query.set("cost_centre", centre.value);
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
      centre.innerHTML = this.costCentreOptions(location.value);
      centre.value = draft.centre;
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
          centre.innerHTML = this.costCentreOptions(location.value);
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
      UI.fieldError(need, date ? "" : "Enter a date such as 1 Dec 2026.");
      if (date) { need.value = UI.filterDateText(date); autosave(); }
    };
    location.addEventListener("change", () => {
      centre.innerHTML = this.costCentreOptions(location.value);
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
      need.onblur();
      if (!date) { need.focus(); return; }
      for (const input of lines.querySelectorAll(".req-item")) {
        if (input.value && !items.has(input.value)) { input.onblur(); input.focus(); return; }
      }
      for (const qty of lines.querySelectorAll(".req-qty")) {
        if (!qty.validity.valid) { qty.onblur(); qty.focus(); return; }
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

  ROUTE_LABEL: { contract: "contract", single_source: "single source", emergency: "emergency", reorder: "safe reorder", rfq: "quotes", direct: "direct buy", best_vendor: "best supplier" },

  /** How the line is bought: the route word, and the reason when the route itself does not say it. */
  sourceCell(s) {
    if (!s) return "";
    const rows = [
      ["Buying route", this.esc(this.ROUTE_LABEL[s.route] || this.ROUTE_LABEL[s.method] || "Buyer to choose")],
      ["Rule", this.esc(ruleName(s.rule))],
      ["Quotes required", this.esc(s.min_quotes ?? "")],
      ["Approval", s.agreement === "pending" ? "Purchase manager to agree" : ""],
      ["Reason", UI.documentText(s.reason || "")],
    ];
    return this.detailSection("Buying rule", UI.facts(rows) + (s.checks?.length
      ? `<ul>${s.checks.map((c) => `<li>${this.esc(c.detail)} · ${c.passed ? "Passed" : "Not met"}</li>`).join("")}</ul>` : ""));
  },

  /** Where a line stands: ordered, at a supplier, waiting for a buyer, or still to be priced. */
  standCell(l, r) {
    const s = l.source || {};
    if (l.status === "cancelled") return UI.pill("Cancelled", "blocked");
    if (s.po_no) return UI.statusChip("Ordered", "approved");
    if (s.method === "rfq") return UI.statusChip("Quotes waiting", "waiting");
    if (s.method === "contract" || s.method === "direct") return UI.pill("Ready to order", "info");
    if (s.method) return UI.pill("Waiting for the buyer", "waiting");
    const status = String(r.status || "").toLowerCase();
    if (["approved"].includes(status)) return UI.pill("Price to be found", "waiting");
    if (["pending", "submitted"].includes(status)) return UI.pill("Waiting for approval", "waiting");
    if (status === "draft" || status === "returned") return UI.pill("Not submitted yet", "draft");
    return UI.pill("Closed", "muted");
  },

  STEP_LABEL: { pending: "Waiting", waiting: "Later", approved: "Approved", rejected: "Rejected", returned: "Returned", cancelled: "Cancelled" },

  approvalCard(r) {
    const a = r.approval || {};
    const pending = (a.steps || []).find((step) => step.status === "pending");
    const decision = a.decision || (pending ? this.nextStep(r) : r.approved_by ? `Approved by ${r.approved_by}` : "No approval recorded.");
    return UI.card({
      title: "Approval and budget",
      body: `<p class="req-approval-line"><strong>Approval</strong> · ${UI.documentText(decision)}</p>
        ${this.budgetSummary(r)}
        ${this.actionFields(r)}`,
    });
  },

  approvalChain(r) {
    const steps = r.approval?.steps || [];
    return UI.card({ title: "Approval chain", body: steps.length ? UI.timeline(steps.map((step) => ({
      title: [`Step ${step.step}`, step.designation || step.role, step.stand_in || step.name].filter(Boolean).join(" · "),
      detail: [this.STEP_LABEL[step.status] || step.status, step.comment, step.band,
        step.reminded_at ? `Reminded ${UI.dateTime(step.reminded_at)}` : "",
        step.status === "pending" && !step.acted_at && r.submitted_at
          ? `Submitted ${UI.dateTime(r.submitted_at)}` : ""].filter(Boolean).join(" · "),
      date: step.acted_at,
    }))) : UI.recordEmpty("No data yet") });
  },

  approvalButtons(r, compact = false) {
    if (!r.approval?.can_act) return "";
    return `<button type="button" class="btn btn-primary" id="approveBtn">Approve</button>
      ${compact ? "" : '<button type="button" class="btn" id="lowerBtn">Approve less…</button>'}
      <button type="button" class="btn" id="returnBtn">Send back</button>
      <button type="button" class="btn btn-danger" id="rejectBtn">Reject</button>`;
  },

  actionFields(r, compact = false) {
    const lower = !compact && r.approval?.can_act ? `<div id="lowerBox" class="u-mt-3" hidden>
      <p class="cell-muted u-mt-0 u-mb-2">Approve less than was asked. A quantity can go down, not up. A reason is needed.</p>
      ${(r.lines || []).filter((l) => l.status !== "cancelled").map((l) => `<div class="u-row-between u-mb-2">
        <span>${this.esc(l.name)}</span>
        <span class="u-row"><label class="sr-only" for="lowerQty-${this.esc(l.line_no)}">Quantity of ${this.esc(l.name)}</label>
        <input id="lowerQty-${this.esc(l.line_no)}" type="number" class="lowerQty u-w-input-sm" data-line="${this.esc(l.line_no)}" min="0.0001" max="${this.esc(l.qty)}" step="any" value="${this.esc(formatQty(l.qty))}">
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
    const holder = b.level === "cost_centre" ? b.holder : b.location_name || b.holder;
    const pct = String(b.used_pct ?? "").replace(/(\.\d*?[1-9])0+$|\.0+$/, "$1");
    return `${["Budget " + account, holder].filter(Boolean).join(", ")}: ${pct ? `${pct}% used after this request` : "usage unavailable"}`;
  },

  budgetSummary(r) {
    const budgets = (r.approval?.budget || []).filter((b) => b.status !== "unchecked");
    const outside = r.approval?.budget_outside || [];
    if (!budgets.length && !outside.length) return '<p class="cell-muted u-m-0">No budget account was checked.</p>';
    const primary = budgets.find((b) => b.status === "over") || budgets.find((b) => b.status === "warn") || budgets[0];
    const label = primary ? this.budgetLine(primary) : "Budget coverage";
    const warning = primary?.status === "over" ? `Over by ${UI.money(primary.over_by, true)}`
      : primary?.status === "warn" ? "Near the limit" : "";
    const lines = new Map((r.lines || []).map((line) => [line.line_no, line.name]));
    const shown = outside.map((part) => {
      const item = lines.get(part.line_no) || `Item ${part.line_no}`;
      const name = part.part ? `${item} (part ${part.part})` : item;
      return `<li>${this.esc(name)} · ${this.esc(UI.money(part.amount, true))} · ${this.esc(part.reason)}</li>`;
    }).join("");
    const accounts = budgets.map((b) => `<div class="req-budget-account">
      <strong>${this.esc(this.budgetLine(b))}</strong>
      ${UI.facts([
        ["Period", this.esc(b.period)], ["Covers", this.esc(b.covers)],
        ["Budget", UI.money(b.budget, true)], ["Held by requests", UI.money(b.held_by_requests, true)],
        ["Held by orders", UI.money(b.held_by_orders, true)], ["Spent", UI.money(b.spent, true)],
        ["Charged to this budget", UI.money(b.requested, true)],
        ["Over the limit", b.status === "over" ? UI.money(b.over_by, true) : ""],
      ])}</div>`).join("");
    return `<details class="req-budget"><summary><span>${this.esc(label)}
      ${budgets.length > 1 ? ` · +${this.esc(plural(budgets.length - 1, "account"))}` : ""}
      ${warning ? ` <span class="u-warning">· ${this.esc(warning)}</span>` : ""}</span><span class="req-details-label">Details</span></summary>
      <div class="req-detail-content">${accounts}${shown ? `<strong>Outside the budget</strong><ul>${shown}</ul>` : ""}</div></details>`;
  },

  checksPanel(r) {
    const c = r.checks || { lines: [], duplicates: [] };
    const dup = (c.duplicates || []).map((d) => `
      <div class="u-mb-2 ${d.overridden ? "u-muted" : "u-warning"}">
        ${d.likely ? "Likely a repeat" : "Possibly a repeat"} of <a href="#/requisitions/${this.esc(d.other_request)}">${this.esc(d.other_request)}</a>
        (${this.esc(d.other_status)}; ${plural(d.lines.length, "line")} alike)${d.overridden ? ` — gone ahead: “${this.esc(d.override_reason)}”` : ""}
      </div>`).join("");
    const rows = (c.lines || []).filter((l) => l.item_code);
    return UI.card({
      title: "Check Before Ordering",
      body: `${dup}${rows.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Item</th><th class="num">On hand</th><th class="num">Other requests</th><th class="num">Ordered, not sent</th><th class="num">On the way</th><th class="num">Suggested to buy</th></tr></thead><tbody>
        ${rows.map((l) => `<tr><td>${this.esc(l.name)}</td><td class="num">${this.esc(formatQty(l.on_hand))}</td><td class="num">${this.esc(formatQty(l.open_requests))}</td><td class="num">${this.esc(formatQty(l.open_po_balance))}</td><td class="num">${this.esc(formatQty(l.inbound))}</td><td class="num"><strong>${this.esc(formatQty(l.suggested_net_qty))}</strong> <span class="cell-muted">${this.esc(UI.unit(l.uom))}</span></td></tr>`).join("")}
      </tbody></table></div>` : UI.emptyState({ title: "The store check found nothing to set aside", text: "Every line goes out to suppliers as it stands.", compact: true })}`,
    });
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
      wrap.innerHTML = UI.dataTable({ label: "Forward buys", open: true, minWidth: 625, empty: "No forward buys in this view",
        columns: [{ key: "item", label: "Proposal" }, { key: "location", label: "Location" },
          { key: "quantity", label: "Quantity", numeric: true }, { key: "saving", label: "Net saving", numeric: true },
          { key: "status", label: "Status" }, { key: "actions", label: "", sort: false }],
        rows: rows.filter(selected[2]).map((f) => {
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
      submit: "Submitted", source: "Sourced", approve: "Approved", withdraw: "Withdrawn",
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
    on("sourceBtn", (b) => act("source", {}, b));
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
      root.querySelectorAll(".lowerQty").forEach((el) => { if (el.value !== "" && Number(el.value) !== Number(el.max)) quantities[el.dataset.line] = el.value; });
      act("approve", { quantities, comment: find("lowerReason").value }, b);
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
    on("reasonOk", (b) => act(b.dataset.verb, b.dataset.verb === "submit"
      ? { override_reason: find("reasonText").value }
      : { reason: find("reasonText").value }, b));
  },

  requestFacets(r) {
    const place = r.ship_to_name || UI.placeName(r.ship_to);
    const stage = this.stageOf(r);
    const buyer = ["sourcing", "quotation", "order"].includes(stage);
    const requestedBy = UI.person(r.requested_by, r.requester_name, "Requester");
    const owner = r.waiting_for || (buyer ? "Buyer" : r.owner_name || requestedBy);
    return [
      ["Owner", this.esc(owner || "—")],
      ["Next step", this.esc(this.nextStep(r))],
      ["Estimate", UI.money(r.amount, true)],
      ["Needed by", UI.date(r.need_by)],
      ["Deliver to", this.esc(place || "—")],
      ["Requested by", owner !== requestedBy ? this.esc(requestedBy) : ""],
      ["Purpose", UI.documentText(this.splitReason(r.description || r.reason).spoken)],
    ];
  },

  detailHeader(r) {
    const primary = this.mainAction(r);
    const secondary = this.requestActions(r);
    const more = secondary.length >= 3 ? `<details class="suite-overflow"><summary class="btn btn-sm">More</summary><div class="suite-overflow-body">${secondary.join("")}</div></details>` : secondary.join("");
    return this.backLink() + UI.objectHeader({ title: r.title, number: r.id, status: statusBadge(r.status),
      facets: this.requestFacets(r), actions: primary + this.approvalButtons(r) + more });
  },

  requestActions(r) {
    const a = r.approval || {};
    return [
      a.can_withdraw ? '<button type="button" class="btn btn-sm" id="withdrawBtn">Withdraw</button>' : "",
      a.can_cancel ? '<button type="button" class="btn btn-sm" id="cancelReqBtn">Cancel request</button>' : "",
      a.can_remind ? '<button type="button" class="btn btn-sm" id="remindBtn">Remind approver</button>' : "",
      a.can_copy ? '<button type="button" class="btn btn-sm" id="copyBtn">Copy request</button>' : "",
    ].filter(Boolean);
  },

  mainAction(r) {
    if (r.approval?.can_submit) return `<button type="button" class="btn btn-primary" id="submitBtn">
      ${r.status === "returned" ? "Resubmit for approval" : "Submit for approval"}</button>`;
    if (r.approval?.can_source) return '<button type="button" class="btn btn-primary" id="sourceBtn">Find suppliers</button>';
    return "";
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
      ["Price basis", UI.documentText(line.est_source || "No estimate recorded")],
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
      ["Price basis", (line.price_bases || []).map((basis) => UI.documentText(basis)).join("<br>") || "No purchase estimate recorded"],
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
      label: "Items", open: true, minWidth: compact ? 320 : 450,
      columns: [
        { key: "item", label: "Item", sort: false }, { key: "qty", label: material ? "Asked for" : "Quantity", numeric: true, width: 92, sort: false },
        { key: "estimate", label: material ? "Set aside" : "Estimate", numeric: true, width: 104, sort: false },
        ...(!material ? [{ key: "rate", label: "Rate", numeric: true }, { key: "basis", label: "Price basis" }] : []),
        { key: "status", label: material ? "Still short" : "Status", width: 135, sort: false, numeric: material },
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
            rate: UI.wholeMoney(l.est_price), basis: UI.documentText(l.est_source || "No data yet"),
            status: material ? this.esc(this.quantity(l.short, l.uom)) : this.standCell(l, r),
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

  activity(r) {
    const events = this.activityEvents(r).reverse();
    return UI.card({ title: "Activity", body: (events.length ? UI.timeline(events.slice(0, 3)) : UI.recordEmpty("No activity recorded."))
      + (events.length > 3 ? this.detailSection("Earlier activity", UI.timeline(events.slice(3))) : "")
      + '<div data-req-autopilot-summary></div>'
      + this.detailSection("Autopilot activity details", '<div data-autopilot-activity></div>')
      + (Auth.can("audit.view") ? this.detailSection("Audit trail", '<div id="reqAudit"></div>') : "") });
  },

  async autopilotSummary(root, r) {
    const host = root.querySelector("[data-req-autopilot-summary]");
    if (!host) return;
    try {
      const page = await API.getJSON(`/api/records/request/${encodeURIComponent(r.id)}/activity`);
      if (!host.isConnected) return;
      const titles = {
        "request.create": "Raised the request", "request.created": "Raised the request",
        "request.approve": "Approved the request", "request.approved": "Approved the request",
        "source.route": "Chose the buying route", "rfq.send": "Sent an RFQ",
      };
      const events = (page.items || []).filter((event) => event.actor === "Autopilot").map((event) => {
        const action = event.changes?.find((change) => change.field === "action")?.after || event.action;
        const outcome = event.changes?.find((change) => change.field === "outcome")?.after;
        const stopped = ["stop", "held", "handover"].includes(outcome);
        return { title: stopped ? "Autopilot sent this for human review" : `Autopilot · ${titles[action] || "Checked the request policy"}`,
          date: event.at, detail: event.reason };
      });
      if (events.length) host.innerHTML = UI.formSection("Autopilot activity", UI.timeline(events.slice(-3).reverse()));
    } catch { /* The audit activity can still be opened from its own section. */ }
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
      return `<li>${UI.documentNumber(no, { href })}${doc.status ? statusBadge(doc.status) : ""}</li>`;
    });
    return UI.card({ title: "Related documents", body: (records.length ? `<ul class="req-related">${records.join("")}</ul>`
      : UI.recordEmpty("No related documents recorded.")) + '<div id="reqPlanLine"></div>' });
  },

  approvalRule(rule) {
    return rule.rule_code ? `${UI.ruleWords(rule.rule_code)}${rule.rule_version == null ? "" : `, version ${rule.rule_version}`}` : "";
  },

  ruleDetails(r) {
    const a = r.approval || {};
    const steps = (a.steps || []).map((s) => `<li>${this.esc(s.stand_in || s.name)} ·
      ${this.esc(this.STEP_LABEL[s.status] || s.status)}${s.why ? `<div class="cell-muted">${UI.documentText(s.why)}</div>` : ""}</li>`);
    return this.detailSection("Rules and checks", UI.facts([
      ["Approval rule", this.esc(this.approvalRule(a))], ["Approval band", this.esc(a.band)],
    ]) + (steps.length ? `<ol class="u-list">${steps.join("")}</ol>` : "") + this.checksPanel(r));
  },

  accountDetails(r) {
    const lines = (r.lines || []).filter((line) => line.cost_centre_code || line.allocations?.length || line.project_code);
    const details = lines.map((line) => `<div class="req-budget-account"><strong>${this.esc(line.name)}</strong>${UI.facts([
      ["Cost centre", this.costCentreText(line.cost_centre_code, line.cost_centre_name)],
      ["Project", this.esc(line.project_code)],
    ])}${line.allocations?.length ? `<p class="cell-muted">Cost-centre split: ${line.allocations.map((part) =>
      `${this.costCentreText(part.cost_centre_code, part.cost_centre_name)} · ${UI.money(part.amount, true)}`).join(" · ")}</p>` : ""}</div>`);
    return this.detailSection("Accounts and allocations", details.join("") || UI.recordEmpty("No account details recorded."));
  },

  /** The audit trail is an administrator's extra read; the page still works without it. */
  async loadAudit(id) {
    const box = document.getElementById("reqAudit");
    if (!box || !Auth.can("audit.view")) return;
    try {
      const rows = await API.getJSON(`/api/admin/audit?entity=request&entity_id=${encodeURIComponent(id)}&limit=100`);
      if (!document.body.contains(box)) return;
      const words = (action) => String(action || "").replace(/^request\./, "").replace(/[._]/g, " ").replace(/^./, (letter) => letter.toUpperCase());
      box.innerHTML = UI.card({
        title: "Audit Trail",
        body: rows.length ? `<ol class="trace-list">${rows.map((row) => `<li class="trace-entry is-done"><span class="trace-dot" aria-hidden="true"></span>
          <div class="trace-body"><div class="trace-who">${this.esc(words(row.action))}</div>
          <div class="trace-when">${UI.date(row.at)} · ${this.esc(UI.actor(row))}</div>
          ${row.reason ? `<div class="trace-what">${this.esc(row.reason)}</div>` : ""}
          ${row.before || row.after ? `<details class="more"><summary>Changed values</summary><pre class="trace-diff">${this.esc(JSON.stringify({ before: row.before, after: row.after }, null, 2))}</pre></details>` : ""}
        </div></li>`).join("")}</ol>` : UI.emptyState({ title: "No audit entries yet", compact: true }),
      });
    } catch {
      if (document.body.contains(box)) box.innerHTML = UI.callout("warning", "The audit trail could not load", "The request's own steps above are complete; reload to try the audit trail again.");
    }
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
      r = await API.getRequisition(id);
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
      if (refresh) {
        TrackView.attach(container, "requisitions", id);
        WorkRecommendations.attachPage(container, "requisitions", id, {});
      }
    } catch {
      container.innerHTML = UI.errorState({ title: "This request could not be shown", text: "Go back to the list and try again; if it still fails, tell your administrator." });
    }
  },

  drawDetail(container, r) {
    container.innerHTML = `
      ${this.detailHeader(r)}
      <div class="doc-layout req-object-layout">
        <div class="doc-main">
          ${this.linesCard(r)}${this.approvalChain(r)}${this.approvalCard(r)}${this.forwardBuyPanel(r)}${this.pathCards(r)}
          ${this.accountDetails(r)}${this.ruleDetails(r)}
        </div>
        <aside class="doc-side">${this.insight(r)}${this.activity(r)}${this.relatedDocuments(r)}</aside>
      </div>
    `;
    this.wireItemRows(container, r);
    this.wireApproval(r, container, () => this.renderDetail(container, r.id, true));
    this.wireForwardBuy(r.forward_buy, container, () => this.renderDetail(container, r.id, true));
    this.wirePath(r, container, () => this.renderDetail(container, r.id, true));
    const audit = container.querySelector("#reqAudit")?.closest("details");
    audit?.addEventListener("toggle", () => { if (audit.open && !audit.dataset.loaded) {
      audit.dataset.loaded = "true";
      this.loadAudit(r.id);
    } });
    AutopilotUI.mountRecord(container, "request", r.id, { headingEvidence: false });
    void this.autopilotSummary(container, r);
    this.planLine(r.id);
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
        <aside class="doc-side">${this.insight(r, true)}
          ${UI.card({ title: "Activity", body: UI.timeline(this.materialActivity(r).reverse()) })}
          ${this.materialRelated(r)}</aside>
      </div>`;
      this.wireItemRows(container, r, true);
    } catch (error) {
      if (!loading.isConnected) return;
      loading.innerHTML = error.status === 403 ? UI.noAccess({ what: "this material request", error })
        : error.status === 404 ? UI.emptyState({ title: "Material request unavailable", compact: true })
          : UI.errorState({ title: "Material request could not load" });
    }
  },
};
