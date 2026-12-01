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
      if (data.error && !data.items.length && !this.canReadHistory()) throw data.error;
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
    const heading = `<span data-dec-heading>Assigned to me</span> <span class="nav-count" data-dec-total>${this.items.length}</span>`;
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
      <div data-dec-table></div><div data-dec-history hidden></div></section><div id="decDetail" hidden></div>`;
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
    const history = wrap.querySelector("[data-dec-history]");
    const paint = (keepDetail = false) => {
      const found = chips.some((chip) => chip.key === state.filter);
      if (!found) state.filter = "all";
      wrap.querySelectorAll("[data-filter-key]").forEach((chip) =>
        chip.setAttribute("aria-pressed", String(chip.dataset.filterKey === state.filter)));
      const historical = state.filter === "decided";
      list.hidden = search.hidden = view.parentElement.hidden = save.closest("details").hidden = historical;
      history.hidden = !historical;
      wrap.querySelector("[data-dec-heading]").textContent = historical ? "Decided by me" : "Assigned to me";
      const total = wrap.querySelector("[data-dec-total]");
      total.hidden = historical;
      total.textContent = this.items.length;
      if (historical) {
        this.clearDetail();
        void this.mountHistory(history);
        return;
      }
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
      if (keepDetail) {
        this.table.select(null);
      } else if (this.selected && rows.includes(this.selected)) {
        this.table.select(this.selected.identity);
        if (list.querySelector('[aria-current="true"]')?.hidden) this.clearDetail();
      } else this.clearDetail();
      if (bulk) bulk.onclick = () => this.confirmBulk(bulk, this.table.selected(), wrap, turn);
    };
    this.onDecision = (item) => {
      if (!wrap.isConnected || Router.turn !== turn) return;
      this.items = this.items.filter((row) => row.identity !== item.identity);
      Nav.setCounts("approvals", { decisions: data.error ? null : this.items.length });
      for (const chip of wrap.querySelectorAll("[data-filter-key]")) {
        const count = chip.querySelector("span");
        if (count) count.textContent = chip.dataset.filterKey === "all" ? this.items.length :
          this.items.filter((row) => row.kind === chip.dataset.filterKey).length;
      }
      paint(true);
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
    if (state.filter !== "decided" && matchMedia("(min-width: 1191px)").matches) {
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
    return [{ key: "all", label: "All", count: this.items.length, active: true }, ...entries,
      ...(this.canReadHistory() ? [{ key: "decided", label: "Decided by me" }] : [])];
  },

  canReadHistory() {
    return Auth.can("request.approve", "po.approve", "material.manage");
  },

  historyHref: "#/decisions?decisionType=decided",

  statusWords(value) {
    const words = String(value || "").replaceAll("_", " ");
    return words ? words[0].toUpperCase() + words.slice(1) : "—";
  },

  stageWords(stage) {
    return ({ stores: "Stores", purchase_order: "Purchase order", acknowledgement: "Supplier acknowledgement",
      dispatch: "Dispatch", receiving: "Receiving", invoice: "Invoicing", approval: "Approval",
      request: "Request", sourcing: "Sourcing" })[stage] || this.statusWords(stage);
  },

  historyTarget(item) {
    if (Auth.can("track.view") && item.href?.startsWith("#/")) return { href: item.href, label: "Track" };
    const route = { request: "requisitions", po: "purchase-orders", rfq: "rfqs", material_request: "material-requests" }[item.kind];
    return route ? { href: `#/${route}/${encodeURIComponent(item.subject || item.no || item.record)}`, label: "Open" } : {};
  },

  async mountHistory(host, { compact = false, limit = compact ? 5 : 20 } = {}) {
    const turn = host.historyTurn = {};
    const actor = Auth.me;
    const rows = [];
    const current = () => host.isConnected && host.historyTurn === turn && Auth.me === actor;
    const load = async (offset = 0) => {
      const more = host.querySelector("[data-dec-history-more]");
      if (more) more.disabled = true;
      try {
        const page = await API.getJSON(`/api/decisions/mine?limit=${limit}&offset=${offset}`);
        if (!current()) return;
        rows.push(...(page.items || []));
        host.innerHTML = this.historyTable(rows, { compact }) +
          (!compact && page.next_offset != null ? '<div class="suite-list-foot"><button type="button" class="btn btn-sm" data-dec-history-more>Load more</button></div>' : "");
        const next = host.querySelector("[data-dec-history-more]");
        if (next) next.onclick = () => void load(page.next_offset);
        const table = host.querySelector("[data-suite-table]");
        if (table) UI.bindTable(host);
        if (more) (next || host.querySelector("tbody tr:last-child a"))?.focus();
      } catch (error) {
        if (!current()) return;
        if (more) {
          more.disabled = false;
          UI.toast("More decisions could not load. Try again.", "error");
        } else {
          host.innerHTML = error?.status === 403 ? UI.noAccess({ what: "your decision history", error }) :
            UI.errorState({ title: "Decision history could not load", text: "Try again." }) +
            '<button type="button" class="btn btn-sm" data-history-retry>Retry</button>';
          const retry = host.querySelector("[data-history-retry]");
          if (retry) retry.onclick = () => void load();
        }
      }
    };
    host.innerHTML = UI.skeletonRows(3, "Loading your decisions");
    await load();
  },

  historyTable(rows, { compact = false } = {}) {
    if (compact) return DashKit.workList({
      rows: rows.map((item) => {
        const { href, label } = this.historyTarget(item);
        return { record: item.record, item: [this.stageWords(item.stage), item.next_owner || item.message].filter(Boolean).join(" · "),
          href, action: label, linkOnly: true, badge: this.statusWords(item.decision), reason: item.message,
          owner: item.next_owner, timeTitle: UI.dateTime(item.decided_at), tone: item.decision === "rejected" ? "danger" : "success" };
      }),
      viewAllHref: this.historyHref, viewAllLabel: "All my decisions", empty: "No decisions recorded yet.",
    });
    return UI.dataTable({
      label: "Decided by me", empty: "No decisions recorded yet.", minWidth: 635,
      columns: [{ key: "document", label: "Document" }, { key: "decision", label: "Decision" },
        { key: "date", label: "Decided on" }, { key: "stage", label: "Current stage" },
        { key: "owner", label: "With" }, { key: "actions", label: "", sort: false }],
      rows: rows.map((item) => {
        const { href, label } = this.historyTarget(item);
        return {
          key: `${item.kind}:${item.id}`, values: { document: item.record, decision: item.decision, date: item.decided_at, stage: item.stage, owner: item.next_owner },
          cells: { document: UI.documentNumber(item.record), decision: statusBadge(item.decision),
            date: UI.date(item.decided_at), stage: UI.tableText(this.stageWords(item.stage)),
            owner: UI.documentText(item.next_owner || item.message || "—"),
            actions: href ? `<a class="btn btn-sm" href="${this.esc(href)}">${label}</a>` : "" },
        };
      }),
    });
  },

  requester(item, doc = item.doc) {
    const asked = /^asked by (.+)$/i.exec(this.detailWords(item));
    if (item.kind === "request_approval") {
      const requester = String(doc?.raised_for_name || doc?.requested_by_name || doc?.requested_by || "").trim();
      const humanRequester = /^(?:system|automatic restock)$/i.test(requester) ? "" : requester;
      return humanRequester || item.requester || doc?.submitted_by_name || doc?.owner_name || asked?.[1] || requester;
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
      { key: "requester", label: "Requester", width: 145 }, { key: "amount", label: "Amount", numeric: true, width: 110 },
      { key: "waiting", label: "Waiting", numeric: true, width: 63 }, { key: "due", label: "Due", width: 98 },
      { key: "actions", label: "", sort: false, width: 76 },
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
    if (item.kind === "payment_run.approve") return "Payment run";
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
          const approved = result.data.approved || [];
          if (approved.length === 1) {
            const no = approved[0];
            UI.actionToast({ number: no, outcome: "approved", next: result.data.next?.[no],
              href: Auth.can("track.view") ? TrackView.href(no) : `#/requisitions/${encodeURIComponent(no)}` });
          } else if (approved.length) {
            const detail = approved.map((no) => {
              const next = result.data.next?.[no];
              return [no, next?.message, next?.next_owner].filter(Boolean).join(" · ");
            }).join(" / ");
            UI.toast(`${plural(approved.length, "request")} approved · ${detail}`, "success",
              this.canReadHistory() ? this.historyHref : "#/requisitions?tab=approved");
          }
          if (refused.length) UI.toast(refused.map(([no, reason]) => `${no} · ${reason}`).join(" · "), "error");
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

  open(host, item, opener, onDecision, onClose) {
    const session = Object.create(this);
    session.selected = item;
    session.opener = opener;
    session.onDecision = onDecision;
    session.onPanelClose = onClose;
    session.modal = true;
    session.drawDetail(host);
  },

  select(key, opener) {
    this.selected = this.items.find((item) => item.identity === key) || null;
    if (!this.selected) return;
    this.opener = opener;
    this.table?.select(key);
    if (this.selected.kind === "store_check") {
      if (!opener) { this.clearDetail(); return; }
      const item = this.selected;
      this.clearDetail();
      void StoreCheckView.openPreview(opener.closest("#decWrap"), item.record, opener, () => this.onDecision?.(item));
      return;
    }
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

  drawDetail(box = document.getElementById("decDetail")) {
    const item = this.selected;
    if (!box || !item) return;
    const seq = ++this.detailSeq;
    this.record = item.doc || null;
    this.proposal = item.proposal || null;
    this.detailError = "";
    box.hidden = false;
    const needs = !this.record && (this.isApproval(item) || ["award", "service_confirmation", "payment_run.approve"].includes(item.kind)) ||
      !this.proposal && this.isProposal(item);
    this.paintDetail(box, item, needs);
    if (needs) void this.loadDetail(item, box, seq);
    else this.loadRecommendation(seq);
  },

  async loadDetail(item, box, seq) {
    let record = this.record;
    let proposal = this.proposal;
    let error = "";
    try {
      if (item.kind === "request_approval") record = await API.getRequisition(item.record || item.what);
      else if (item.kind === "order_approval") record = await API.getPurchaseOrder(item.record || item.what);
      else if (item.kind === "award") record = await API.getJSON(`/api/rfqs/${encodeURIComponent(item.record || item.what)}`);
      else if (item.kind === "payment_run.approve") record = await API.getJSON(`/api/payment-runs/${encodeURIComponent(item.record)}`);
      else if (item.kind === "service_confirmation") {
        const data = await API.getJSON("/api/services/to-confirm");
        record = data.lines.find((line) => `${line.po_no} line ${line.line_no}` === item.record);
        if (!record) error = "No service quantity is waiting for your confirmation";
      }
      else if (this.isProposal(item)) {
        const id = this.proposalId(item);
        const list = await API.getJSON(`/api/admin/proposals?status=pending&proposal_id=${encodeURIComponent(id)}`);
        proposal = (Array.isArray(list) ? list : []).find((row) => String(row.id) === String(id)) || null;
      }
    } catch {
      error = "Details unavailable";
    }
    if (seq !== this.detailSeq || !box.isConnected || this.modal && !this.panel?.isConnected) return;
    this.record = record;
    this.proposal = proposal;
    this.detailError = error;
    const refocus = this.panel?.contains(document.activeElement);
    this.paintDetail(box, item, false, refocus);
    this.loadRecommendation(seq);
  },

  loadRecommendation(seq) {
    const recId = this.proposal?.payload?._recommendation_id;
    const target = this.panel?.querySelector("[data-decision-ai]");
    if (!recId || !target) return;
    API.getJSON(`/api/ai/cards/${encodeURIComponent(recId)}`).then((card) => {
      if (!target.isConnected || seq !== this.detailSeq) return;
      target.innerHTML = Why.card(card);
    }).catch(() => {});
  },

  paintDetail(box, item, pending = false, focus = true) {
    const actor = Auth.me;
    const doc = this.record;
    const award = doc?.award_decision;
    const run = item.kind === "payment_run.approve" ? doc : null;
    const invoice = ["invoice_approve", "invoice_authorise"].includes(item.kind) ? doc : null;
    const service = item.kind === "service_confirmation" ? doc : null;
    const request = item.kind === "request_approval";
    const approval = this.isApproval(item) && doc && !doc.error;
    const current = item.next?.status;
    const status = item.outcome ? {
      label: current ? ({ submitted: "Waiting for approval", pending: "Waiting for approval", returned: "Sent back" }[current] || this.statusWords(current)) : item.outcome,
      tone: current ? statusTone(current) : item.outcome === "Rejected" ? "rejected" : "approved",
    } : this.statusOf(item);
    const link = this.decisionLink(item);
    const requester = this.requester(item, doc);
    const value = award?.value_total ?? (request ? doc?.amount : doc?.total) ?? item.value;
    const step = doc?.approval?.steps?.find((row) => row.status === "pending");
    const owner = item.next?.next_owner || (!item.outcome && (step?.stand_in || step?.name || award?.delegate_name ||
      award?.approver_name || doc?.waiting_for || (invoice && InvoicesView.deciderOf(invoice)) ||
      run?.steps?.find((row) => !row.approved_at)?.name || item.owner || Auth.me?.display_name)) || "";
    let body = approval ? this.recordFacts(item) : this.fallbackBody(item);
    let items = "";
    let insight = "";
    let footer = "";
    let activity = (doc?.approval?.steps || []).filter((row) => row.acted_at)
      .map((row) => ({ date: row.acted_at, title: this.statusWords(row.status), detail: row.stand_in || row.name }));
    if (approval) {
      items = request ? `<div data-req-items>${RequisitionsView.itemTable(doc, false, true)}</div>` : this.orderBody(doc);
      body += request ? this.requestBudget(doc) + RequisitionsView.relatedDocuments(doc) : "";
      insight = request ? RequisitionsView.insight(doc) : this.orderWhy(doc);
      if (request) activity = RequisitionsView.activityEvents(doc);
      if (!item.outcome) footer = request ? this.requestBar(doc) : this.orderBar(doc);
    } else if (award) {
      items = this.awardBody(doc);
      body = this.readOnlyLink(item);
      activity = this.awardActivity(item, doc);
      insight = UI.insight({ recommendation: true,
        summary: RfqsView.quoteWords(award.note || "Review the recorded supplier selection.", doc),
        details: UI.facts([["Approver", this.esc(award.delegate_name || award.approver_name || "")],
          ["Approval band", this.esc(award.band || "")], ["Rule", this.esc(ruleName(award.rule) || "")]]) });
      if (award.can_decide && !item.outcome) footer = this.awardBar();
    } else if (run) {
      const steps = run.steps || [];
      const control = PaymentsView.approvalControls(run);
      items = this.lineTable([{ label: "Supplier" }, { label: "Net payable", num: true }], (run.payments || []).map((payment) =>
        `<tr><td>${this.esc(payment.supplier || payment.name || "Supplier")}</td>
          <td class="num">${UI.money(payment.net ?? payment.amount, true)}</td></tr>`));
      activity = steps.filter((step) => step.approved_at).map((step) =>
        ({ title: "Approved", date: step.approved_at, detail: step.name }));
      insight = Why.render({ title: "Payment approval", rule: run.rule ? PaymentsView.ruleText(run.rule) : "",
        reasons: ["Payment run", run.run_date && UI.date(run.run_date), steps.find((step) => !step.approved_at)?.name] });
      if (run.can_approve && !item.outcome) footer = UI.decisionBar({ label: "Decide payment run",
        fields: control.fields + '<div id="decRunNote" role="alert" class="field-error"></div>',
        actions: `${control.code}<details><summary class="btn">Reject with reason</summary>${control.reject}</details>${control.approve}` });
    } else if (invoice) {
      items = TrackView.itemTable((invoice.lines || []).map((line) => ({ ...line, description: line.name, amount: line.taxable })));
      insight = Why.invoice(invoice.why) || Why.approval(invoice.steps?.find((row) => row.status === "pending"),
        { who: owner, note: invoice.reason });
      activity = (invoice.steps || []).filter((row) => row.acted_at).map((row) =>
        ({ title: this.statusWords(row.status), date: row.acted_at, detail: row.name }));
      body = this.readOnlyLink(item);
      if (!item.outcome && (invoice.can_approve || invoice.can_authorise)) {
        footer = InvoicesView.detailActions(invoice, { decisionOnly: true }) + '<div id="invNote" role="alert" class="field-error"></div>';
      }
    } else if (service) {
      items = this.lineTable([{ label: "Service" }, { label: "Ordered", num: true }, { label: "Left to confirm", num: true }], [
        `<tr><td>${this.esc(service.name)}</td><td class="num">${this.esc(formatQty(service.ordered))}</td>
          <td class="num">${this.esc(formatQty(service.left))}</td></tr>`,
      ]);
      insight = UI.insight({ summary: [service.supplier, `${formatQty(service.confirmed)} ${UI.unit(service.uom)} confirmed`].filter(Boolean).join(" · ") });
      if (!item.outcome) {
        body = ServicesView.confirmFields();
        footer = ServicesView.confirmButton();
      } else body = "";
    }
    if (!insight) insight = `<div data-decision-ai>${UI.insight({ summary: this.detailWords(item) || "No insight recorded." })}</div>`;
    if (!activity.length && item.since) activity.push({ title: "Ready for decision", date: item.since, detail: requester });
    if (item.outcome) {
      activity.push({ title: item.outcome, detail: Auth.me?.display_name });
      if (item.next?.href) body = this.destination(item.next) + body;
    }
    const options = {
      id: "decision-panel", title: service?.name || this.titleOf(item, doc), number: service?.po_no || doc?.id || item.record,
      status: UI.statusChip(status.label, status.tone),
      amount: value == null ? "" : UI.money(value, true) + (award ? " incl. GST" : ""),
      owner, nextStep: item.next?.message || (item.kind === "payment_run.approve"
        ? PaymentsView.runNext(run?.status || "proposed", run ? PaymentsView.pendingApprover(run) : item.owner)
        : item.outcome ? "Track the outcome" : footer ? "Review decision" : "Open record"),
      facets: [
        ["Requester", this.esc(requester)], ["Due", item.due || doc?.need_by ? UI.date(item.due || doc.need_by) : ""],
      ],
      href: link, body: pending ? UI.skeletonRows(4, "Loading decision details") : body, footer,
      ...(pending ? {} : { items, insight, activity }),
    };
    const binding = { opener: this.opener, focus, onClose: () => {
      if (this.modal) {
        this.detailSeq += 1;
        this.onPanelClose?.();
      }
      else this.clearDetail();
    } };
    if (this.modal && !this.panel?.isConnected) {
      this.panel = UI.openPreview(box, options, binding);
    } else if (this.modal) {
      UI.refreshPanel(this.panel, options);
      UI.bindPanel(this.panel, binding);
    } else {
      box.innerHTML = UI.sidePanel(options);
      this.panel = box.firstElementChild;
      UI.bindPanel(this.panel, binding);
    }
    const onDone = (outcome, result, fallback, { number = item.record, remove = true } = {}) => {
      if (Auth.me !== actor) return;
      const next = result?.next || { message: fallback, status: result?.status,
        href: Auth.can("track.view") && UI.documentInfo(item.record) ? TrackView.href(item.record) : link };
      UI.actionToast({ outcome: outcome.toLowerCase(), number, next, href: Auth.can("track.view") ? undefined : link });
      if (this.panel?.isConnected && this.selected === item) this.paintDetail(box, { ...item, outcome, next });
      if (remove) this.onDecision?.(item);
      this.panel?.dispatchEvent(new Event("decisionchanged", { bubbles: true }));
    };
    if (approval && request) RequisitionsView.wireItemRows(this.panel, doc);
    if (approval && this.canAct(item) && !item.outcome) this.wireApproval(item, this.panel, onDone);
    if (award) RfqsView.wireSources(this.panel, doc);
    if (award?.can_decide && !item.outcome) this.wireAward(item, this.panel, onDone);
    if (run?.can_approve && !item.outcome) PaymentsView.wireRun(this.panel, run, this.panel.querySelector("#decRunNote"), null, onDone);
    if (invoice && footer) InvoicesView.wireDetail(this.panel, invoice, null, onDone);
    if (service && footer) {
      const panel = this.panel;
      panel.dataset.po = service.po_no;
      panel.dataset.line = service.line_no;
      panel.querySelector(".svc-send").onclick = () => ServicesView.confirm(panel, (result) => {
        onDone("Confirmed", { next: { href: TrackView.href(result.entry), message: "Recorded against the purchase order",
          documents: [{ no: service.po_no }] } }, "", { number: result.entry, remove: false });
        void API.getJSON("/api/services/to-confirm").then(({ lines }) => {
          if (!lines.some((line) => line.po_no === service.po_no && line.line_no === service.line_no)) this.onDecision?.(item);
        }).catch(() => {});
      });
    }
  },

  destination(next) {
    const documents = (next.documents || []).map((doc) => UI.documentNumber(doc.no, { href: doc.href }));
    return UI.formSection("Where it went", this.esc([next.message, next.next_owner].filter(Boolean).join(" · ")) +
      (documents.length ? `<ul>${documents.map((doc) => `<li>${doc}</li>`).join("")}</ul>` : "") +
      (next.href?.startsWith("#/") && Auth.can("track.view") ? ` <a href="${this.esc(next.href)}">Track</a>` : ""));
  },
  awardBody(rfq) {
    return RfqsView.awardRecommendation(rfq) || UI.recordEmpty("No comparison available.");
  },

  awardActivity(item, rfq) {
    return RfqsView.activity(rfq).map((entry) => entry.title === "Award proposed"
      ? { ...entry, date: entry.date || item.since, detail: this.requester(item, rfq) } : entry);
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
    return entries;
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

  wireAward(item, panel, done) {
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
        done(verb === "approve" ? "Approved" : "Rejected", result.data,
          verb === "approve" ? "The award can proceed" : "Returned to the buyer for review");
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
      ${this.proposalFacts(item)}${this.readOnlyLink(item)}`;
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
    if (!rows.length) return "";
    return `<div class="table-wrap"><table class="data-table"><thead><tr>${heads.map((h) => `<th${h.num ? ' class="num"' : ""}>${this.esc(h.label)}</th>`).join("")}</tr></thead>
      <tbody>${rows.join("")}</tbody>${foot ? `<tfoot>${foot}</tfoot>` : ""}</table></div>`;
  },

  requestBudget(r) {
    return UI.formSection("Approval and budget", RequisitionsView.budgetSummary(r));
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
      ])}`;
  },

  orderWhy(po) {
    const a = po.approval || {};
    return Why.approval(a, {
      who: po.waiting_for || po.approver,
      tier: po.tier ? `${PurchaseOrdersView.tierLabel(po.tier)} tier` : "",
      note: po.hold_reason || po.touchless_note,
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

  wireApproval(item, panel, done) {
    const r = this.record;
    const no = r.id || item.record || item.what;
    const field = (id) => panel.querySelector("#" + id);
    const on = (id, fn) => { const el = field(id); if (el) el.addEventListener("click", fn); };
    const say = (id, text) => { const el = field(id); if (el) el.textContent = text; };
    // one call at a time: every button of the bar is off while it runs, and back on after, whatever the answer
    const post = async (path, body, noteId) => {
      const buttons = [...panel.querySelectorAll(".decision-bar button")];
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
    const confirmStep = (approveId, text, yes) => {
      const button = field(approveId);
      if (!button) return yes();
      return UI.confirmInline(button, { question: text, yesLabel: "Yes, approve", onYes: yes });
    };
    const complete = (verb, data) => {
      const outcome = { approve: "Approved", reject: "Rejected", return: "Sent back" }[verb];
      const fallback = { approve: data?.status === "submitted" ? "Waiting for the next approver" :
        item.kind === "request_approval" ? "Goes to sourcing" : "Ready for dispatch",
      reject: "Decision recorded on the document", return: "With the requester for changes" }[verb];
      done(outcome, data, fallback);
    };

    if (item.kind === "request_approval") {
      const url = `/api/requisitions/${encodeURIComponent(no)}`;
      const act = async (verb, body) => {
        const res = await post(`${url}/${verb}`, body, "decReqNote");
        if (res.ok) complete(verb, res.data);
      };
      const askReason = () => {
        const box = field("decReqReasonBox");
        if (!box) return;
        box.hidden = false;
        const reason = field("decReqReason");
        if (reason) { reason.required = true; reason.focus(); }
      };
      on("decReqReject", askReason);
      on("decReqReturn", askReason);
      on("decReqLess", () => {
        const box = field("decReqLessBox");
        if (box) box.hidden = !box.hidden;
      });
      on("decReqApprove", () => {
        say("decReqNote", "");
        const less = field("decReqLessBox");
        if (!less || less.hidden) return confirmStep("decReqApprove", `Approve ${no} for ${UI.money(r.amount)}?`, () => act("approve", {}));
        const quantities = {};
        panel.querySelectorAll(".dec-req-qty").forEach((el) => {
          if (el.value !== "" && Number(el.value) !== Number(el.max)) quantities[el.dataset.line] = el.value;
        });
        if (!Object.keys(quantities).length) return say("decReqNote", "Enter a smaller quantity, or use Approve request for all of it.");
        const comment = field("decReqLessReason")?.value || "";
        if (!comment.trim()) return say("decReqNote", "Give a reason for approving a smaller quantity.");
        return confirmStep("decReqApprove", `Approve ${no} with the lower quantities you entered?`, () => act("approve", { quantities, comment: comment.trim() }));
      });
      // the reason box is shared by reject and return; the last button pressed decides which endpoint it feeds
      let pending = "reject";
      panel.querySelectorAll("#decReqReject, #decReqReturn").forEach((el) => {
        el.addEventListener("click", () => {
          pending = el.id === "decReqReject" ? "reject" : "return";
          const confirm = field("decReqConfirm");
          if (confirm) confirm.textContent = pending === "reject" ? `Reject ${no} with this reason` : `Return ${no} with this reason`;
        });
      });
      on("decReqConfirm", () => {
        const reason = field("decReqReason")?.value || "";
        if (!reason.trim()) return say("decReqNote", "A reason is required.");
        act(pending, { reason: reason.trim() });
      });
      return;
    }

    const url = `/api/purchase-orders/${encodeURIComponent(no)}`;
    const version = Number(r.version);
    const act = async (verb, body) => {
      const res = await post(`${url}/${verb}`, body, "decPoNote");
      if (res.ok) complete(verb, res.data);
    };
    on("decPoApprove", () => {
      say("decPoNote", "");
      const body = { version };
      const code = field("decPoCode")?.value || "";
      const comment = field("decPoReason")?.value || "";
      if (code.trim()) body.code = code.trim();
      if (comment.trim()) body.comment = comment.trim();
      confirmStep("decPoApprove", `Approve ${no} version ${version} for ${UI.money(r.total, true)}?`, () => act("approve", body));
    });
    on("decPoReject", () => {
      const reason = field("decPoReason")?.value || "";
      if (!reason.trim()) return say("decPoNote", "Give a reason for rejecting this order.");
      act("reject", { version, reason: reason.trim() });
    });
    on("decPoCodeAsk", async () => {
      const res = await post(`${url}/approval-code`, {}, "decPoNote");
      if (res.ok) UI.toast(`Code sent to ${res.data.sent_to}. It works once and expires in ${res.data.expires_minutes} minutes.`, "success");
    });
  },
};
