/**
 * Decisions: one inbox of everything waiting for this person's decision, oldest first: an approval, an order approval,
 * a proposal, a period award, a store check and a service to confirm.
 *
 * An approval is decided here, from the record's own API and the same endpoints its page uses. A proposal shows the
   * facts its API sends and opens the record when the proposal carries a record number. Every row comes from
 * the shared personal approvals list.
 *
 * A13a kit: .page-header/.page-actions, .card, .pill, .doc-no, UI.pill/UI.why/UI.decisionBar/UI.emptyState/
 * UI.loadingState/UI.errorState. Tokens only: no one-off colours.
 */
const DecisionsView = {
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  items: [],

  selected: null,
  detailSeq: 0, // only the last selection is allowed to paint the detail panel
  record: null, // the record the panel is showing, when it has one
  proposal: null, // the matching row of /api/admin/proposals, when there is one

  async render(container) {
    const turn = Router.turn;
    container.innerHTML = '<div class="page-header"><h1>Approval Inbox</h1></div><div id="decWrap">' +
      UI.skeletonRows(8, "Loading approval inbox") + "</div>";
    const wrap = container.querySelector("#decWrap");
    this.detailSeq += 1;
    let data;
    try {
      data = await DashKit.approvals(API);
      if (data.error && !data.items.length) throw data.error;
    } catch (error) {
      if (wrap.isConnected) wrap.innerHTML = error?.status === 403
        ? UI.noAccess({ what: "decisions", error })
        : UI.errorState({ title: "Approval inbox unavailable", text: "Reload to try again." });
      return;
    }
    if (!wrap.isConnected || Router.turn !== turn) return;
    this.items = data.items;
    this.selected = null;
    Nav.setCounts("approvals", { decisions: data.error ? null : this.items.length });
    const chips = this.filters();
    const views = this.readViews();
    const current = views.saved[views.last] ? views.last : "Mine";
    const heading = `Assigned to me <span class="nav-count">${this.items.length}</span>`;
    wrap.className = "suite-split";
    wrap.innerHTML = `<section class="card suite-list suite-approval-list">
      <div class="card-head"><h2 class="card-title">${heading}</h2></div>
      <div class="suite-list-tools">${UI.filterChips({ label: "Filter approvals", items: chips })}
        <div class="suite-inbox-view-tools">
        <input type="search" data-dec-search aria-label="Search approvals" placeholder="Search approvals" autocomplete="off">
        <label class="suite-view"><span class="sr-only">Saved view</span><select data-dec-view></select></label>
        <details class="suite-overflow"><summary class="btn btn-sm">Save view</summary>
          <form data-dec-save class="suite-overflow-body">
            <label class="field">View name<input name="name" required maxlength="40"></label>
            <button class="btn btn-sm" type="submit">Save view</button>
          </form>
        </details></div></div>
      ${data.error ? '<div class="suite-list-foot" role="status">Partial results</div>' : ""}
      <div data-dec-table></div></section><div id="decDetail" hidden></div>`;
    const list = wrap.querySelector("[data-dec-table]");
    const search = wrap.querySelector("[data-dec-search]");
    const view = wrap.querySelector("[data-dec-view]");
    const save = wrap.querySelector("[data-dec-save]");
    const fillViews = (key) => {
      view.replaceChildren(...["Mine", ...Object.keys(views.saved)].map((name) => new Option(name, name)));
      view.value = key;
    };
    const makeState = (name) => name === "Mine" ? { filter: "all", query: "" } : views.saved[name];
    const params = Router.context?.params || {};
    let state = { ...makeState(current), ...(params.decisionType != null ? { filter: params.decisionType } : {}),
      ...(params.search != null ? { query: params.search } : {}) };
    const remember = () => Router.rememberFilters({ decisionType: state.filter, search: state.query });
    fillViews(current);
    const runSearch = () => {
      this.table.search(state.query);
      list.querySelector("[data-dec-count]").textContent = plural(list.querySelectorAll("tbody tr:not([hidden])").length, "decision");
    };
    const searchFilter = UI.bindSearch(search, (query) => {
      state.query = query;
      remember();
      runSearch();
      if (list.querySelector('[aria-current="true"]')?.hidden) this.clearDetail();
    });
    const paint = () => {
      const found = chips.some((chip) => chip.key === state.filter);
      if (!found) state.filter = "all";
      wrap.querySelectorAll("[data-filter-key]").forEach((chip) =>
        chip.setAttribute("aria-pressed", String(chip.dataset.filterKey === state.filter)));
      const rows = state.filter === "all" ? this.items : this.items.filter((item) => item.kind === state.filter);
      const canBulk = rows.some((item) => this.canBulk(item));
      list.innerHTML = (canBulk ? UI.bulkBar({ actions: '<button type="button" class="btn btn-sm" data-dec-bulk disabled>Approve selected</button>' }) : "") +
        this.listHtml(rows, canBulk) + '<div class="suite-list-foot" data-dec-count role="status"></div>';
      const bulk = list.querySelector("[data-dec-bulk]");
      this.table = UI.bindTable(list, {
        onOpen: (key, opener) => this.select(key, opener),
        onSelection: (keys) => { if (bulk) bulk.disabled = !keys.length; },
      });
      search.value = state.query;
      searchFilter.sync();
      runSearch();
      if (this.selected && rows.includes(this.selected)) {
        this.table.select(this.selected.identity);
        if (list.querySelector('[aria-current="true"]')?.hidden) this.clearDetail();
      } else this.clearDetail();
      if (bulk) bulk.onclick = () => this.confirmBulk(bulk, this.table.selected(), wrap, turn);
    };
    list.addEventListener("click", (event) => {
      if (event.target.closest("[data-clear-approvals]")) {
        state = makeState("Mine");
        view.value = "Mine";
        views.last = "Mine";
        this.writeViews(views);
        remember();
        paint();
        search.focus();
        return;
      }
      const action = event.target.closest("[data-inbox-action]");
      if (!action) return;
      this.select(action.closest("[data-row-key]").dataset.rowKey, action);
      const panel = document.getElementById("decision-panel");
      const type = this.selected?.kind;
      const stem = type === "award" ? "decAward" : type === "request_approval" ? "decReq" : "decPo";
      const code = action.dataset.inboxAction === "Approve" && panel?.querySelector("#decPoCode");
      if (code) code.focus();
      else panel?.querySelector(`#${stem}${action.dataset.inboxAction}`)?.click();
    });
    wrap.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !event.defaultPrevented && this.selected) {
        const close = wrap.querySelector("#decision-panel [data-close-panel]");
        if (close) { event.preventDefault(); close.click(); }
      }
    });
    UI.bindFilterChips(wrap, (key) => {
      state = { filter: key, query: search.value.trim() };
      remember();
      paint();
    });
    view.onchange = () => {
      state = { ...makeState(view.value) };
      views.last = view.value;
      this.writeViews(views);
      remember();
      paint();
    };
    save.onsubmit = (event) => {
      event.preventDefault();
      const name = save.elements.name.value.trim();
      if (!name || name.toLowerCase() === "mine") {
        UI.fieldError(save.elements.name, "Enter a different view name.");
        return;
      }
      UI.fieldError(save.elements.name);
      state.query = search.value.trim();
      views.saved[name] = { ...state };
      views.last = name;
      this.writeViews(views);
      remember();
      fillViews(name);
      paint();
      save.reset();
      save.closest("details").open = false;
      view.focus();
    };
    paint();
    if (matchMedia("(min-width: 1191px)").matches) {
      const visible = [...list.querySelectorAll("tbody tr:not([hidden])")];
      const first = visible.find((row) => this.items.some((item) => item.identity === row.dataset.rowKey && item.kind === "award")) || visible[0];
      if (first) this.select(first.dataset.rowKey);
    }
  },

  viewKey() {
    const { tenant, user_id: userId } = Auth.me || {};
    return tenant && userId != null ? `procureos:approval-views:${JSON.stringify([tenant, userId])}` : "";
  },

  readViews() {
    try {
      const value = JSON.parse(localStorage.getItem(this.viewKey()) || "{}");
      const saved = Object.assign(Object.create(null), value.saved);
      return { saved, last: value.last };
    } catch {
      return { saved: Object.create(null), last: "Mine" };
    }
  },

  writeViews(views) {
    try {
      const key = this.viewKey();
      if (key) localStorage.setItem(key, JSON.stringify(views));
    } catch { /* The active view still works for this visit. */ }
  },

  filters() {
    const labels = {
      request_approval: "Requests", order_approval: "Orders", award: "Awards",
      "payment_run.approve": "Payment runs", "invoice.release_block": "Blocked invoices",
    };
    const counts = new Map();
    this.items.forEach((item) => {
      const key = item.kind;
      const previous = counts.get(key);
      counts.set(key, { key, label: labels[key] || item.kind_label, count: (previous?.count || 0) + 1 });
    });
    const order = Object.keys(labels);
    const entries = [...counts.values()].sort((a, b) => (order.includes(a.key) ? order.indexOf(a.key) : order.length)
      - (order.includes(b.key) ? order.indexOf(b.key) : order.length));
    return [{ key: "all", label: "All", count: this.items.length, active: true }, ...entries];
  },

  requester(item, doc = item.doc) {
    const asked = /^asked by (.+)$/i.exec(this.detailWords(item));
    if (item.kind === "request_approval") {
      const requester = String(doc?.raised_for_name || doc?.requested_by_name || doc?.requested_by || "").trim();
      const humanRequester = /^(?:system|automatic restock)$/i.test(requester) ? "" : requester;
      return humanRequester || doc?.submitted_by_name || doc?.owner_name || asked?.[1] || "";
    }
    return UI.person(doc?.requested_by || doc?.award_decision?.proposed_by || item.proposal?.proposed_by || item.owner,
      doc?.requested_by_name || doc?.award_decision?.proposed_by_name || asked?.[1], "");
  },

  canBulk(item) {
    return item.kind === "request_approval" && item.doc?.approval?.can_act === true;
  },

  listHtml(rows, select) {
    const columns = [
      { key: "type", label: "Type", width: 126 }, { key: "document", label: "Document" },
      { key: "requester", label: "Requester", width: 132 }, { key: "amount", label: "Amount", numeric: true, width: 87 },
      { key: "waiting", label: "Waiting", numeric: true, width: 63 }, { key: "due", label: "Due", width: 98 },
      { key: "actions", label: "", sort: false, width: 64 },
    ];
    const esc = this.esc;
    return UI.dataTable({
      label: "Approval Inbox", columns, minWidth: 765, select, open: true,
      empty: this.items.length ? "No matching decisions" : "No decisions waiting",
      emptyActions: this.items.length ? '<button type="button" class="btn btn-sm" data-clear-approvals>Clear filters</button>'
        : '<a class="btn btn-sm" href="#/my-work">My work</a>',
      rows: rows.map((item) => {
        const status = this.statusOf(item);
        const title = this.titleOf(item);
        const due = item.due || item.doc?.need_by || item.doc?.due_date;
        const requester = this.requester(item);
        const type = { request_approval: "Request", order_approval: "Order" }[item.kind] || item.kind_label;
        const waiting = Number(item.age_days) || 0;
        const actionable = item.doc?.approval?.can_act || item.kind === "award" && item.doc?.award_decision?.can_decide;
        return {
          key: item.identity, selectable: this.canBulk(item),
          values: { document: item.record, amount: item.value, waiting: item.age_days, due: due || "" },
          cells: {
            type: `${UI.tableText(type)}<span class="suite-inbox-status">${UI.statusChip(status.label === "Waiting for you" ? "Waiting" : status.label, status.tone)}</span>`,
            document: UI.recordButton(title, title !== item.record ? item.record : ""),
            requester: UI.tableText(requester || "—"),
            amount: item.value == null ? "—" : `<span class="suite-money" title="${UI.money(item.value, true)}">${UI.wholeMoney(item.value)}</span>`,
            waiting: `<span title="${esc(this.ageWords(waiting))}">${esc(plural(waiting, "day"))}</span>`, due: UI.date(due),
            actions: actionable ? `<span class="suite-inbox-actions">
              <button type="button" class="icon-btn" data-inbox-action="Approve" aria-label="Approve ${esc(item.record)}" title="Approve"><i class="ti ti-check" aria-hidden="true"></i></button>
              <button type="button" class="icon-btn" data-inbox-action="Reject" aria-label="Reject ${esc(item.record)}" title="Reject"><i class="ti ti-x" aria-hidden="true"></i></button>
            </span>` : "",
          },
        };
      }),
    });
  },

  titleOf(item, doc = item.doc) {
    const record = doc?.title || doc?.lines?.[0]?.name;
    const summary = record || (this.isProposal(item) ? item.kind_label : item.what || item.kind_label);
    return UI.displayText(summary).replace(/^\S+\s+[:–—]\s+/, (prefix) => prefix.startsWith(item.record) ? "" : prefix);
  },

  statusOf(item) {
    if (item.kind === "payment_run.approve") return { label: "Scheduled", tone: "info" };
    if (item.kind === "invoice.release_block") return { label: "Blocked", tone: "blocked" };
    return { label: "Waiting for you", tone: "waiting" };
  },

  confirmBulk(button, keys, wrap, turn) {
    const items = this.items.filter((item) => keys.includes(item.identity) && this.canBulk(item));
    if (!items.length) return;
    const requests = items.map((item) => item.record);
    const details = items.map((item) => `${item.record} (${UI.money(item.value, true)})`).join(", ");
    UI.confirmInline(button, {
      question: `Approve ${details}?`,
      onYes: async () => {
        try {
          const result = await API.postJSON("/api/requisitions/bulk-approve", { requests });
          if (!result.ok) throw Error(typeof result.data?.detail === "string" ? result.data.detail : "Approval failed");
          const refused = Object.entries(result.data.refused || {});
          UI.toast(refused.length ? refused.map(([no, reason]) => `${no}: ${reason}`).join(" · ")
            : `${plural(result.data.approved.length, "request")} approved`, refused.length ? "error" : "success");
          if (wrap.isConnected && Router.turn === turn) await this.render(wrap.closest("#appContent"));
        } catch (error) { UI.toast(error.message || "Approval failed", "error"); }
      },
    });
  },

  ageWords(days) {
    const age = Math.max(0, Number(days) || 0);
    return age ? plural(age, "working day") : "0 days";
  },

  clearDetail() {
    this.detailSeq += 1;
    this.selected = null;
    this.opener = null;
    this.table?.select(null);
    const box = document.getElementById("decDetail");
    if (box) { box.hidden = true; box.replaceChildren(); }
  },

  select(key, opener) {
    this.selected = this.items.find((item) => item.identity === key) || null;
    if (!this.selected) return;
    this.opener = opener;
    this.table?.select(key);
    this.drawDetail();
    if (opener && matchMedia("(max-width: 1190px)").matches)
      document.getElementById("decision-panel")?.scrollIntoView({ block: "start" });
  },

  /**
   * The server's detail line. A proposal's "asked by" can carry a person's id instead of a name (the server looks the
   * id up as a person code); a bare number is shown as nothing rather than as "asked by 4".
   */
  detailWords(item) {
    const text = String(item.detail || "").trim();
    return /^asked by \d+$/i.test(text) ? "" : UI.displayText(text);
  },

  /** True for the two kinds the person decides in this panel, not by leaving the page. */
  isApproval(item) {
    return item && (item.kind === "request_approval" || item.kind === "order_approval");
  },

  isProposal(item) {
    return !!item?.proposal_id && item.kind !== "award";
  },

  drawDetail() {
    const box = document.getElementById("decDetail");
    const item = this.selected;
    if (!box || !item) return;
    const seq = ++this.detailSeq;
    this.record = item.doc || null;
    this.proposal = item.proposal || null;
    this.detailError = "";
    box.hidden = false;
    const needs = !this.record && (this.isApproval(item) || item.kind === "award") || !this.proposal && this.isProposal(item);
    this.paintDetail(box, item, needs);
    if (needs) void this.loadDetail(item, box, seq);
    else this.loadRecommendation(box, seq);
  },

  async loadDetail(item, box, seq) {
    let record = this.record;
    let proposal = this.proposal;
    let error = "";
    try {
      if (item.kind === "request_approval") record = await API.getRequisition(item.record || item.what);
      else if (item.kind === "order_approval") record = await API.getPurchaseOrder(item.record || item.what);
      else if (item.kind === "award") record = await API.getJSON(`/api/rfqs/${encodeURIComponent(item.record || item.what)}`);
      else if (this.isProposal(item)) {
        const id = this.proposalId(item);
        const list = await API.getJSON(`/api/admin/proposals?status=pending&proposal_id=${encodeURIComponent(id)}`);
        proposal = (Array.isArray(list) ? list : []).find((row) => String(row.id) === String(id)) || null;
      }
    } catch {
      error = "Details unavailable";
    }
    if (seq !== this.detailSeq || !box.isConnected) return;
    this.record = record;
    this.proposal = proposal;
    this.detailError = error;
    const refocus = box.contains(document.activeElement);
    this.paintDetail(box, item, false, refocus);
    this.loadRecommendation(box, seq);
  },

  loadRecommendation(box, seq) {
    const recId = this.proposal?.payload?._recommendation_id;
    const target = box.querySelector("[data-decision-ai]");
    if (!recId || !target) return;
    API.getJSON(`/api/ai/cards/${encodeURIComponent(recId)}`).then((card) => {
      if (!target.isConnected || seq !== this.detailSeq) return;
      target.innerHTML = UI.whyDrawer(Why.card(card));
      UI.bindWhy(target);
    }).catch(() => {});
  },

  paintDetail(box, item, pending = false, focus = true) {
    const doc = this.record;
    const award = doc?.award_decision;
    const request = item.kind === "request_approval";
    const approval = this.isApproval(item) && doc && !doc.error;
    const status = this.statusOf(item);
    const link = this.decisionLink(item);
    const requester = this.requester(item, doc);
    const value = award?.value_total ?? (request ? doc?.amount : doc?.total) ?? item.value;
    let body = this.fallbackBody(item);
    let footer = "";
    let tabs = [];
    if (approval) {
      body = this.recordFacts(item) + (request ? this.requestBody(doc) : this.orderBody(doc));
      footer = request ? this.requestBar(doc) : this.orderBar(doc);
    } else if (award) {
      const summary = this.awardBody(doc);
      tabs = [{ key: "comparison", label: "Comparison", html: summary },
        { key: "activity", label: "Activity", html: this.awardActivity(item, doc) }];
      if (award.can_decide) footer = this.awardBar();
    }
    box.innerHTML = UI.sidePanel({
      id: "decision-panel", title: this.titleOf(item, doc), number: doc?.id || item.record,
      status: UI.statusChip(status.label, status.tone),
      facets: [
        ["Amount", value == null ? "" : `<span class="suite-money">${UI.money(value, true)}</span>${award ? '<span class="cell-muted"> incl. GST</span>' : ""}`],
        ["Requester", this.esc(requester || "—")],
        ["Next step", approval || award?.can_decide ? "Review decision" : "Open record"],
      ],
      href: link === "#" ? "" : link, tabs: pending ? [] : tabs,
      body: pending ? UI.skeletonRows(4, "Loading decision details") : body, footer,
    });
    const panel = box.querySelector(".suite-side");
    UI.bindPanel(panel, { opener: this.opener, onClose: () => this.clearDetail(), focus });
    UI.bindWhy(panel);
    if (approval && this.canAct(item)) this.wireApproval(item);
    if (award?.can_decide) this.wireAward(item);
  },

  awardBody(rfq) {
    const award = rfq.award_decision;
    const evidence = Why.render({
      title: "Award approval", rule: award.rule,
      reasons: [award.delegate_name || award.approver_name, award.band ? `Band ${award.band}` : ""],
      note: award.note,
    }) + Why.awards(award.supplier_recommendations, rfq.comparison?.lines);
    const esc = this.esc;
    const sections = (rfq.comparison?.lines || []).map((line) => {
      const recorded = award.supplier_recommendations?.find((row) => row.line_no === line.rfq_line_no);
      const explanation = recorded?.explanation || line.explanation;
      const facts = new Map((explanation?.offers || []).map((offer) => [offer.supplier_code, offer]));
      const recommended = new Set(explanation?.recommended || (line.recommended ? [line.recommended] : []));
      const rows = (line.offers || []).map((offer) => {
        const fact = facts.get(offer.supplier_code);
        const name = fact?.name || offer.supplier_name || rfq.suppliers?.find((supplier) => supplier.code === offer.supplier_code)?.name || offer.supplier_code;
        const price = offer.net_price ?? offer.unit_price;
        const delivery = fact?.delivery || (offer.delivery_days == null ? "—" : plural(offer.delivery_days, "day"));
        const onTime = fact?.on_time;
        return {
          key: offer.quote_no || offer.supplier_code, values: { rate: price, onTime },
          cells: {
            supplier: `${UI.tableText(name)}${recommended.has(offer.supplier_code) && offer.compliant !== false ? UI.statusChip("Recommended", "approved") : ""}`,
            rate: `<span class="suite-money">${UI.money(price, true)}${line.uom ? "/" + esc(UI.unit(line.uom)) : ""}</span>`,
            delivery: UI.tableText(delivery), onTime: onTime == null ? "—" : esc(`${onTime}%`),
          },
        };
      });
      return `<section class="suite-award-line"><h3>${esc(line.name || "Supplier comparison")}</h3>${UI.dataTable({
        label: line.name || "Supplier comparison", rows, minWidth: 385, columns: [
          { key: "supplier", label: "Supplier", sort: false }, { key: "rate", label: "Rate", numeric: true, sort: false, width: 92 },
          { key: "delivery", label: "Delivery", sort: false, width: 100 }, { key: "onTime", label: "On time", numeric: true, sort: false, width: 66 },
        ],
      })}${Why.supplier(explanation, { showOffers: false })}</section>`;
    });
    return `<div class="suite-award-head"><h3>Supplier comparison</h3>${UI.whyDrawer(evidence)}</div>` +
      (sections.join("") || UI.emptyState({ title: "No comparison available", compact: true }));
  },

  awardActivity(item, rfq) {
    const names = new Map((rfq.suppliers || []).map(({ code, name }) => [code, name]));
    const entries = [
      rfq.sent_at && { title: "RFQ sent", date: rfq.sent_at },
      ...(rfq.quotes || []).filter((quote) => quote.received_on || quote.received_at).map((quote) => ({
        title: `Quote from ${names.get(quote.supplier_code) || quote.supplier_code}`, date: quote.received_on || quote.received_at,
      })).sort((a, b) => a.date.localeCompare(b.date)),
      { title: "Award proposed", detail: this.requester(item, rfq), date: item.since },
    ].filter(Boolean);
    return `<section class="suite-award-line"><h3>Activity</h3>${UI.timeline(entries)}</section>`;
  },

  awardBar() {
    return UI.decisionBar({
      label: "Decide award",
      fields: `<details id="decAwardNoteBox"><summary>Decision note</summary><label class="field">Note
        <textarea id="decAwardNote" rows="2"></textarea></label></details>
        <div id="decAwardError" class="field-error" role="alert"></div>`,
      actions: `<button type="button" class="btn" id="decAwardReject">Reject with reason</button>
        <button type="button" class="btn btn-primary" id="decAwardApprove">Approve award</button>`,
    });
  },

  wireAward(item) {
    const panel = document.getElementById("decision-panel");
    const approve = panel.querySelector("#decAwardApprove");
    const reject = panel.querySelector("#decAwardReject");
    const note = panel.querySelector("#decAwardNote");
    const error = panel.querySelector("#decAwardError");
    const decide = async (verb, body) => {
      approve.disabled = reject.disabled = true;
      error.textContent = "";
      try {
        const result = await RfqsView.postAwardDecision(item.record, verb, body);
        if (!result.ok) throw Error(typeof result.data?.detail === "string" ? result.data.detail : "Award decision failed");
        UI.toast(`${item.record} ${verb === "approve" ? "approved" : "rejected"}`, "success");
        if (panel.isConnected) await this.render(panel.closest("#appContent"));
      } catch (failure) {
        error.textContent = failure.message || "Award decision failed";
      } finally {
        approve.disabled = reject.disabled = false;
      }
    };
    approve.onclick = () => UI.confirmInline(approve, {
      question: `Approve ${item.record} for ${UI.money(this.record.award_decision.value_total, true)}?`,
      onYes: () => decide("approve", { note: note.value }),
    });
    reject.onclick = () => {
      const details = note.closest("details");
      if (!note.value.trim()) {
        details.open = true;
        UI.fieldError(note, "Enter a reason for rejection.");
        note.focus();
        return;
      }
      UI.fieldError(note);
      UI.confirmInline(reject, { question: `Reject ${item.record}?`,
        yesLabel: "Reject award", onYes: () => decide("reject", { reason: note.value }) });
    };
  },

  readOnlyLink(item) {
    if (!Auth.can("track.view") || typeof TrackView === "undefined") return "";
    const path = /^#\/(?:requisitions|purchase-orders|receiving|invoices|rfqs)\/([^/?#]+)/.exec(this.decisionLink(item));
    return path ? TrackView.link(decodeURIComponent(path[1]), "View", true) : "";
  },

  canAct(item) {
    const a = (this.record && this.record.approval) || {};
    return !!a.can_act;
  },

  fallbackBody(item) {
    return `${this.detailError ? UI.callout("warning", this.detailError, "") : ""}
      <dl class="cx-dl">${this.detailRow(item)}<dt>Waiting</dt><dd>${this.esc(this.ageWords(item.age_days))}</dd>
        ${item.due ? `<dt>Due</dt><dd>${UI.date(item.due)}</dd>` : ""}</dl>
      ${this.isProposal(item) && item.what ? UI.whyDrawer(this.esc(UI.displayText(item.what))) : ""}
      ${this.proposalFacts(item)}<div data-decision-ai></div>${this.readOnlyLink(item)}`;
  },

  /** "asked by Neha Kulkarni" reads as who asked; any other detail is what the decision is. */
  detailRow(item) {
    const words = this.detailWords(item);
    if (!words) return "";
    const asked = /^asked by (.+)$/i.exec(words);
    return asked ? `<dt>Asked by</dt><dd>${this.esc(asked[1])}</dd>` : `<dt>What</dt><dd>${this.esc(words)}</dd>`;
  },

  /** A proposal's old or new value in words: a list of "name: value", never raw JSON. */
  valueWords(v) {
    if (v === null || v === undefined) return "";
    if (typeof v !== "object") return String(v);
    return Object.entries(v).map(([k, x]) => `${k.replace(/_/g, " ")}: ${typeof x === "object" && x !== null ? JSON.stringify(x) : x}`).join("; ");
  },

  /** The number from "proposal 8", matching /api/admin/proposals, when the server sent one. */
  proposalId(item) {
    return item.proposal_id || "";
  },

  /** Payload fields the proposal API actually sends, with their record links. */
  proposalRecord(p, item) {
    const x = (p && p.payload) || {};
    const found = (key) => x[key] ? String(x[key]) : "";
    const routes = [
      ["rfq_no", "#/rfqs/"], ["rfq", "#/rfqs/"],
      ["po_no", "#/purchase-orders/"],
      ["invoice", "#/invoices/"],
      ["run_no", "#/payments/"],
      ["contract", "#/contracts/"],
      ["supplier", "#/vendors/"],
      ["request_no", "#/requisitions/"],
    ];
    for (const [key, prefix] of routes) {
      if (found(key)) return { no: found(key), href: prefix + encodeURIComponent(found(key)) };
    }
    // a proposal with no payload still often names its document in the summary
    if (this.isProposal(item)) {
      const fromWords = /((REQ|RFQ|PO|PI|INV|PR)-[A-Z0-9-]+)/.exec(String(item.what || ""));
      if (fromWords) {
        const prefix = { REQ: "#/requisitions/", RFQ: "#/rfqs/", PO: "#/purchase-orders/", PI: "#/invoices/", INV: "#/invoices/", PR: "#/payments/" }[fromWords[2]];
        if (prefix) return { no: fromWords[1], href: prefix + encodeURIComponent(fromWords[1]) };
      }
    }
    return null;
  },

  /** The record wins over the kind's list link whenever the proposal carries a number. */
  decisionLink(item) {
    if (/^#\/[^/]+\//.test(item.link || "")) return item.link;
    const found = this.proposalRecord(this.proposal, item);
    if (found) return found.href;
    return item.link || "#";
  },

  proposalFacts(item) {
    const p = this.proposal;
    if (!p) return "";
    const x = p.payload || {};
    const found = this.proposalRecord(p, item);
    const pairs = [
      found ? ["Record", `<a class="doc-no" href="${this.esc(found.href)}">${this.esc(found.no)}</a>`] : null,
      x.reason ? ["Reason given", this.esc(String(x.reason))] : null,
      x.old !== undefined ? ["In force now", this.esc(this.valueWords(x.old))] : null,
      x.new !== undefined ? ["Proposed", this.esc(this.valueWords(x.new))] : null,
      x.qty ? ["Quantity", this.esc(formatQty(x.qty))] : null,
      p.risk ? ["Risk", UI.pill(String(p.risk), p.risk === "high" ? "blocked" : "info", { dot: false })] : null,
      p.expires_at ? ["Expires", this.esc(UI.date(p.expires_at))] : null,
    ].filter(Boolean);
    return `<dl class="cx-dl">${pairs.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>`;
  },

  // ---------------------------------------------------------------- the request's own record

  recordFacts(item) {
    const r = this.record;
    const isRequest = item.kind === "request_approval";
    return UI.facts([
      ["Needed by", isRequest && r.need_by ? UI.date(r.need_by) : ""],
      ["Supplier", isRequest ? "" : this.esc(r.supplier)],
      ["Request", !isRequest && r.request_no ? `<a class="doc-no" href="#/requisitions/${encodeURIComponent(r.request_no)}">${this.esc(r.request_no)}</a>` : ""],
      ["Quotation", !isRequest && r.rfq_no ? `<a class="doc-no" href="#/rfqs/${encodeURIComponent(r.rfq_no)}">${this.esc(r.rfq_no)}</a>` : ""],
    ]) + this.readOnlyLink(item);
  },

  /** A small table built only from the record API's rows. */
  lineTable(heads, rows, foot) {
    return `<table class="data-table u-mb-3"><thead><tr>${heads.map((h) => `<th${h.num ? ' class="num"' : ""}>${this.esc(h.label)}</th>`).join("")}</tr></thead>
      <tbody>${rows.join("")}</tbody>${foot ? `<tfoot>${foot}</tfoot>` : ""}</table>`;
  },

  requestBody(r) {
    const a = r.approval || {};
    const budgets = (a.budget || []).filter((b) => b.status !== "unchecked");
    const rows = (r.lines || []).filter((l) => l.status !== "cancelled").map((l) => {
      const estimate = l.est_price !== undefined && l.est_price !== null ? UI.money(l.est_price, true) : "";
      return `<tr>
        <td>${this.esc(l.name)}<div class="cell-muted">${this.esc(l.est_source || "Not sourced yet")}${l.item_code ? ` · ${this.esc(l.item_code)}` : ""}</div></td>
        <td class="num">${this.esc(formatQty(l.qty))} <span class="cell-muted">${this.esc(UI.unit(l.uom))}</span></td>
        <td class="num">${this.esc(estimate)}${l.value ? `<div class="cell-muted">${this.esc(UI.money(l.value, true))} in all</div>` : ""}</td>
      </tr>`;
    });
    // the request API sends the requester's stored justification as `reason` (also `description`)
    const why = String(r.reason || r.description || "").trim();
    return `
      ${why ? `<p class="cell-muted u-mt-0 u-mb-3"><span class="u-strong">Why it is needed</span> ${this.esc(why)}</p>` : ""}
      ${this.lineTable(
        [{ label: "Item" }, { label: "Quantity", num: true }, { label: "Estimate", num: true }],
        rows,
        `<tr><td colspan="2">Estimated total</td><td class="num">${this.esc(UI.money(r.amount, true))}</td></tr>`,
      )}
      ${RequisitionsView.budgetSummary(r)}
      ${budgets.map((b) => this.budgetBox(b)).join("")}
      ${UI.whyDrawer(this.requestWhy(r))}`;
  },

  /**
   * The budget check as the server sent it: the budget, what requests and orders hold, what is spent, this request and
   * the share used after it (`used_pct`). Nothing is added up here; a "left after" figure waits for the API to send it.
   */
  budgetBox(b) {
    if (!b) return "";
    const used = b.used_pct === null || b.used_pct === undefined ? null : Number(b.used_pct);
    const row = (label, v, strong) => v === null || v === undefined || v === ""
      ? "" : `<dt>${label}</dt><dd>${strong ? "<strong>" : ""}${this.esc(UI.money(v, true))}${strong ? "</strong>" : ""}</dd>`;
    return `<div class="cx-box">
      <div class="cx-eyebrow">Budget ${this.esc(b.gl_code)}${b.holder ? ` · ${this.esc(b.holder)}` : ""}</div>
      ${b.period ? `<div class="cell-muted u-mb-3">${this.esc(b.period)}</div>` : ""}
      ${used === null || !Number.isFinite(used) ? "" : UI.meter({ label: "Used after this decision", value: used, max: 100, text: `${b.used_pct}% used`, tone: b.status === "over" ? "danger" : "" })}
      <dl class="cx-dl u-mt-3">
        ${row("Budget", b.budget)}
        ${row("Held by requests", b.held_by_requests)}
        ${row("Held by orders", b.held_by_orders)}
        ${row("Spent", b.spent)}
        ${row("Charged to this budget", b.requested, true)}
      </dl>
      ${b.status === "over" ? UI.callout("warning", "Over the budget", `<p>${this.esc(UI.money(b.over_by))} over the limit. Approving it needs the budget rule's say-so.</p>`) : ""}
    </div>`;
  },

  requestWhy(r) {
    const a = r.approval || {};
    const step = (a.steps || []).find((s) => s.status === "pending") || {};
    return Why.approval(step.rule_code ? step : a, { who: step.stand_in || step.name, note: step.why });
  },

  // ---------------------------------------------------------------- the order's own record

  orderBody(po) {
    const rows = (po.lines || []).map((l) => `<tr>
      <td>${this.esc(l.name)}<div class="cell-muted">${l.item_code ? `${this.esc(l.item_code)} · ` : ""}${this.esc(UI.money(l.unit_price, true))} · ${this.esc(l.gst_rate)}% GST${l.source ? ` · ${this.esc(String(l.source).replace(/_/g, " "))}` : ""}</div></td>
      <td class="num">${this.esc(formatQty(l.qty))} <span class="cell-muted">${this.esc(l.uom || "")}</span></td>
      <td class="num">${this.esc(UI.money(l.taxable, true))}</td>
    </tr>`);
    (po.charges || []).forEach((c) => rows.push(`<tr>
      <td>${c.type === "freight" ? "Freight" : "Packing and forwarding"}<div class="cell-muted">${this.esc(c.gst_rate)}% GST</div></td>
      <td></td><td class="num">${this.esc(UI.money(c.amount, true))}</td>
    </tr>`));
    return `
      ${this.lineTable(
        [{ label: "Item" }, { label: "Quantity", num: true }, { label: "Amount", num: true }],
        rows,
      )}
      ${UI.totals([
        ["Taxable", po.taxable], ["CGST", po.cgst], ["SGST", po.sgst], ["IGST", po.igst], ["Total", po.total],
      ])}
      ${UI.whyDrawer(this.orderWhy(po) + Why.awards(po.supplier_recommendations) + (po.hold_reason ? UI.callout("warning", "Order on hold", this.esc(po.hold_reason)) : ""))}`;
  },

  orderWhy(po) {
    const a = po.approval || {};
    return Why.approval(a, {
      who: po.waiting_for || po.approver,
      tier: po.tier ? `${PurchaseOrdersView.tierLabel(po.tier)} tier` : "",
      note: po.touchless_note,
    });
  },

  // ---------------------------------------------------------------- the one action bar

  /** No actions for a person the server says cannot act: say why, in the server's words. */
  requestBar(r) {
    const a = r.approval || {};
    if (!a.can_act) {
      return UI.decisionBar({
        label: "Why you cannot act on this request",
        note: `<strong>You cannot approve this request now.</strong> ${this.esc(a.decision || "It is not waiting for your approval.")}`,
      });
    }
    return UI.decisionBar({
      label: "Approve or send this request back",
      fields: `
        <div id="decReqReasonBox" hidden>
          <label class="field">Reason (required to reject or return)
            <textarea id="decReqReason" rows="2" placeholder="Why you reject it or what should change"></textarea></label>
          <button type="button" class="btn btn-sm" id="decReqConfirm">Confirm with reason</button>
        </div>
        <div id="decReqLessBox" hidden>
          <div class="cell-muted">Approve a smaller quantity. A quantity can go down, not up; a reason is needed.</div>
          ${(r.lines || []).filter((l) => l.status !== "cancelled").map((l) => `<label class="field">${this.esc(l.name)}
            <input type="number" class="dec-req-qty" data-line="${this.esc(l.line_no)}" min="0.0001" max="${this.esc(l.qty)}" step="any" value="${this.esc(l.qty)}"></label>`).join("")}
          <label class="field">Reason for the smaller quantity<textarea id="decReqLessReason" rows="2" placeholder="Why the lower quantity"></textarea></label>
        </div>
        <div id="decReqNote" class="u-danger u-text-sm" role="alert"></div>`,
      actions: `
        <button type="button" class="btn btn-danger" id="decReqReject"><i class="ti ti-x" aria-hidden="true"></i>Reject</button>
        <button type="button" class="btn" id="decReqReturn"><i class="ti ti-arrow-back-up" aria-hidden="true"></i>Send back</button>
        <button type="button" class="btn" id="decReqLess"><i class="ti ti-adjustments" aria-hidden="true"></i>Approve a lower quantity</button>
        <button type="button" class="btn btn-primary" id="decReqApprove"><i class="ti ti-check" aria-hidden="true"></i>Approve request</button>`,
    });
  },

  orderBar(po) {
    const a = po.approval || {};
    if (!a.can_act) {
      return UI.decisionBar({
        label: "Why you cannot act on this order",
        note: `<strong>You cannot approve this order now.</strong> ${this.esc(a.decision || (po.waiting_for ? `It waits on ${po.waiting_for}.` : "It is not waiting for your approval."))}`,
      });
    }
    return UI.decisionBar({
      label: "Approve or reject this order",
      fields: `
        <label class="field">Reason (needed to reject)<textarea id="decPoReason" rows="2" placeholder="Why you reject it"></textarea></label>
        ${a.needs_code ? `<div class="field"><span class="cell-muted">This order is above ${this.esc(UI.money(a.code_above))}: approving needs a one-time code.</span>
          <div class="btn-row u-mt-2">
            <button type="button" class="btn btn-sm" id="decPoCodeAsk"><i class="ti ti-mail" aria-hidden="true"></i>Email me a code</button>
            <label class="sr-only" for="decPoCode">Six-digit code</label>
            <input id="decPoCode" inputmode="numeric" autocomplete="one-time-code" maxlength="6" size="6" placeholder="Six-digit code">
          </div></div>` : ""}
        <div id="decPoNote" class="u-danger u-text-sm" role="alert"></div>`,
      actions: `
        <button type="button" class="btn btn-danger" id="decPoReject"><i class="ti ti-x" aria-hidden="true"></i>Reject</button>
        <button type="button" class="btn btn-primary" id="decPoApprove"><i class="ti ti-check" aria-hidden="true"></i>Approve order</button>`,
    });
  },

  wireApproval(item) {
    const r = this.record;
    const no = r.id || item.record || item.what;
    const on = (id, fn) => { const el = document.getElementById(id); if (el) el.addEventListener("click", fn); };
    const say = (id, text) => { const el = document.getElementById(id); if (el) el.textContent = text; };
    // one call at a time: every button of the bar is off while it runs, and back on after, whatever the answer
    const post = async (path, body, noteId) => {
      const buttons = [...document.querySelectorAll("#decDetail .decision-bar button")];
      buttons.forEach((b) => { b.disabled = true; });
      say(noteId, "");
      try {
        const res = await API.postJSON(path, body);
        if (!res.ok) say(noteId, (res.data && typeof res.data.detail === "string" && res.data.detail) || "That did not work. Try again.");
        return res;
      } catch {
        say(noteId, "The server could not be reached. Try again.");
        return { ok: false, data: {} };
      } finally {
        buttons.forEach((b) => { b.disabled = false; });
      }
    };
    // approving asks once more, in words, in place of the bar's Approve button (the shared inline confirm)
    const confirmStep = (kind, approveId, text, yes) => {
      const button = document.getElementById(approveId);
      if (!button) return yes();
      return UI.confirmInline(button, { question: text, yesLabel: "Yes, approve", onYes: yes });
    };
    const done = (verb) => {
      const words = {
        approve: `${no} approved.`,
        reject: `${no} rejected; the requester or buyer is told.`,
        return: `${no} returned for changes.`,
      }[verb] || `${no} decided.`;
      UI.toast(words, "success");
      const container = document.getElementById("appContent");
      if (container?.querySelector("#decWrap")) this.render(container);
    };

    if (item.kind === "request_approval") {
      const url = `/api/requisitions/${encodeURIComponent(no)}`;
      const act = async (verb, body) => {
        const res = await post(`${url}/${verb}`, body, "decReqNote");
        if (res.ok) done(verb);
      };
      const askReason = () => {
        const box = document.getElementById("decReqReasonBox");
        if (!box) return;
        box.hidden = false;
        const field = document.getElementById("decReqReason");
        if (field) { field.required = true; field.focus(); }
      };
      on("decReqReject", askReason);
      on("decReqReturn", askReason);
      on("decReqLess", () => {
        const box = document.getElementById("decReqLessBox");
        if (box) box.hidden = !box.hidden;
      });
      on("decReqApprove", () => {
        say("decReqNote", "");
        const less = document.getElementById("decReqLessBox");
        if (!less || less.hidden) return confirmStep("decReq", "decReqApprove", `Approve ${no} for ${UI.money(r.amount)}? This cannot be undone here.`, () => act("approve", {}));
        const quantities = {};
        document.querySelectorAll(".dec-req-qty").forEach((el) => {
          if (el.value !== "" && Number(el.value) !== Number(el.max)) quantities[el.dataset.line] = el.value;
        });
        if (!Object.keys(quantities).length) return say("decReqNote", "Enter a smaller quantity, or use Approve request for all of it.");
        const comment = (document.getElementById("decReqLessReason") || {}).value || "";
        if (!comment.trim()) return say("decReqNote", "Give a reason for approving a smaller quantity.");
        return confirmStep("decReq", "decReqApprove", `Approve ${no} with the lower quantities you entered? The reason is kept with the request.`, () => act("approve", { quantities, comment: comment.trim() }));
      });
      // the reason box is shared by reject and return; the last button pressed decides which endpoint it feeds
      let pending = "reject";
      document.querySelectorAll("#decReqReject, #decReqReturn").forEach((el) => {
        el.addEventListener("click", () => {
          pending = el.id === "decReqReject" ? "reject" : "return";
          const confirm = document.getElementById("decReqConfirm");
          if (confirm) confirm.textContent = pending === "reject" ? `Reject ${no} with this reason` : `Return ${no} with this reason`;
        });
      });
      on("decReqConfirm", () => {
        const reason = (document.getElementById("decReqReason") || {}).value || "";
        if (!reason.trim()) return say("decReqNote", "A reason is required.");
        act(pending, { reason: reason.trim() });
      });
      return;
    }

    const url = `/api/purchase-orders/${encodeURIComponent(no)}`;
    const version = Number(r.version);
    const act = async (verb, body) => {
      const res = await post(`${url}/${verb}`, body, "decPoNote");
      if (res.ok) done(verb);
    };
    on("decPoApprove", () => {
      say("decPoNote", "");
      const body = { version };
      const code = (document.getElementById("decPoCode") || {}).value || "";
      const comment = (document.getElementById("decPoReason") || {}).value || "";
      if (code.trim()) body.code = code.trim();
      if (comment.trim()) body.comment = comment.trim();
      confirmStep("decPo", "decPoApprove", `Approve ${no} version ${version} for ${UI.money(r.total, true)}? The approval is recorded against that version.`, () => act("approve", body));
    });
    on("decPoReject", () => {
      const reason = (document.getElementById("decPoReason") || {}).value || "";
      if (!reason.trim()) return say("decPoNote", "Give a reason for rejecting this order.");
      act("reject", { version, reason: reason.trim() });
    });
    on("decPoCodeAsk", async () => {
      const res = await post(`${url}/approval-code`, {}, "decPoNote");
      if (res.ok) UI.toast(`Code sent to ${res.data.sent_to}. It works once and expires in ${res.data.expires_minutes} minutes.`, "success");
    });
  },
};
