/**
 * Decisions: one inbox of everything waiting for this person's decision, oldest first: an approval, an order approval,
 * a proposal, a period award, a store check and a service to confirm.
 *
 * Decisions use the existing document and proposal APIs. Every row comes from the shared personal approvals list.
 *
 * The inbox and role dashboards open the same decision panel.
 */
const DecisionsView = {
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  items: [],

  selected: null,

  async render(container) {
    const turn = Router.turn;
    container.innerHTML = '<div class="page-header"><h1>Approval Inbox</h1></div><div id="decWrap">' +
      UI.skeletonRows(8, "Loading approval inbox") + '</div><div id="decSupplierQueues" class="u-mt-3" hidden></div><div id="decSupplierBatch"></div>';
    const wrap = container.querySelector("#decWrap");
    if (Auth.can("supplier.activate")) {
      void this.supplierQueues(container.querySelector("#decSupplierQueues"), container.querySelector("#decSupplierBatch"));
    }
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
    const heading = `<span data-dec-heading>To approve</span> <span class="nav-count" data-dec-total>${this.items.length}</span>`;
    wrap.className = "buying-approvals";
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
      wrap.querySelector("[data-dec-heading]").textContent = historical ? "My decisions" : "To approve";
      const total = wrap.querySelector("[data-dec-total]");
      total.hidden = historical;
      total.textContent = historical ? "" : this.items.length;
      if (historical) {
        this.clearDetail();
        void this.mountHistory(history, { onCount: (count) => {
          if (!history.hidden) {
            total.textContent = count;
            total.hidden = false;
          }
        } });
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
    this.onDecision = (item, { advance = false } = {}) => {
      if (!wrap.isConnected || Router.turn !== turn) return;
      const visible = [...list.querySelectorAll("tbody tr[data-row-key]:not([hidden])")];
      const index = visible.findIndex((row) => row.dataset.rowKey === item.identity);
      const next = advance && index >= 0 && (visible[index + 1] || visible[index - 1])?.dataset.rowKey;
      this.items = this.items.filter((row) => row.identity !== item.identity);
      Nav.setCounts("approvals", { decisions: data.error ? null : this.items.length });
      for (const chip of wrap.querySelectorAll("[data-filter-key]")) {
        const count = chip.querySelector("span");
        if (count && chip.dataset.filterKey !== "decided") count.textContent = chip.dataset.filterKey === "all" ? this.items.length :
          this.items.filter((row) => row.kind === chip.dataset.filterKey).length;
      }
      paint(true);
      if (next) {
        const row = [...list.querySelectorAll("tbody tr[data-row-key]:not([hidden])")].find((entry) => entry.dataset.rowKey === next);
        const opener = row?.querySelector("[data-row-open]");
        if (opener) this.select(next, opener);
      }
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
      const decide = event.target.closest("[data-proposal-action]");
      if (decide) {
        const item = this.items.find((row) => row.identity === decide.closest("[data-row-key]")?.dataset.rowKey);
        if (item) this.decideRow(item, decide, decide.dataset.proposalAction);
        return;
      }
      const action = event.target.closest("[data-inbox-action]");
      if (!action) return;
      this.select(action.closest("[data-row-key]").dataset.rowKey, action);
      const panel = wrap.querySelector("#decision-panel");
      const type = this.selected?.kind;
      const stem = type === "award" ? "decAward" : type === "request_approval" ? "decReq" : "decPo";
      const intent = action.dataset.inboxAction;
      panel?.querySelector(`#${stem}${intent}`)?.click();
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
    if (params.proposal) state = makeState("Mine");
    paint();
    if (params.proposal) {
      const item = this.items.find((row) => String(this.proposalId(row)) === params.proposal);
      if (item) this.select(item.identity);
      else wrap.insertAdjacentHTML("afterbegin", `<p class="dash-empty" role="status">This decision is not waiting for you.</p>`);
    }
  },

  async supplierQueues(container, batchHost) {
    if (!container.isConnected) return;
    try {
      const queue = await API.getJSON("/api/supplier-onboarding/queue");
      if (!container.isConnected) return;
      const groups = [
        ["activate", "Suppliers to activate", queue.can_activate, queue.to_activate],
      ];
      const open = groups.filter(([, , allowed, rows]) => allowed && rows.length);
      container.hidden = !open.length;
      container.innerHTML = open.map(([action, title, , rows]) => {
        const table = VendorsView.bulkBar(false, true) + UI.dataTable({
          label: title, select: true,
          columns: [{ key: "supplier", label: "Supplier" }, { key: "status", label: "Status" },
            { key: "next", label: "Next step" }],
          rows: rows.map((row) => ({
            key: row.id, selectable: row.ready_to_activate, cells: {
              supplier: `<a href="#/supplier-checks?supplier=${encodeURIComponent(row.id)}">${this.esc(row.name)}</a> <span class="cell-muted">${this.esc(row.id)}</span>`,
              status: VendorsView.statusPill(row.status),
              next: UI.tableText(row.ready_to_activate ? "Ready to activate" : row.reasons.join(" ")),
            },
          })),
        });
        return `<div class="u-mb-3" data-supplier-queue="${action}">${UI.card({ title, body: table })}</div>`;
      }).join("");
      const refresh = () => this.supplierQueues(container, batchHost);
      for (const [action, , , rows] of open) {
        const group = container.querySelector(`[data-supplier-queue="${action}"]`);
        if (action === "activate" && group && rows.length) VendorsView.bindBatchTable(group, rows, batchHost, refresh);
      }
    } catch (error) {
      if (container.isConnected) {
        container.hidden = false;
        container.innerHTML = UI.errorState({
          title: "Supplier checks could not load", text: "Reload the Approval Inbox to try again.",
        });
      }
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
      ...(this.canReadHistory() ? [{ key: "decided", label: "My decisions" }] : [])];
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

  /** A decision opens the full page of the record decided on, which shows its trail and history (no Track button). */
  historyTarget(item) {
    const route = { request: "requisitions", po: "purchase-orders", rfq: "rfqs", material_request: "store-check" }[item.kind];
    const page = route ? `#/${route}/${encodeURIComponent(item.record || item.subject || item.no)}` : UI.recordPage(item.href);
    return page && !Router.resolve?.(page)?.restricted ? { href: page, label: "Open" } : {};
  },

  async mountHistory(host, { compact = false, limit = compact ? 5 : 20, onCount } = {}) {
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
        onCount?.(rows.length);
        host.innerHTML = this.historyTable(rows, { compact }) +
          (!compact && page.next_offset != null ? '<div class="suite-list-foot"><button type="button" class="btn btn-sm" data-dec-history-more>Load more</button></div>' : "");
        const next = host.querySelector("[data-dec-history-more]");
        if (next) next.onclick = () => void load(page.next_offset);
        const table = host.querySelector("[data-suite-table]");
        const hrefs = new Map(rows.map((item) => [`${item.kind}:${item.id}`, this.historyTarget(item).href]));
        if (table) UI.bindTable(host, { onOpen: (key) => { if (hrefs.get(key)) window.location.hash = hrefs.get(key); } });
        host.onclick = (event) => { // a compact row opens its record's page, like a table row
          const row = !table && event.target.closest("[data-dash-row]");
          if (row?.dataset.href && !event.target.closest("a")) window.location.hash = row.dataset.href;
        };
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
          href, action: label, actionHtml: " ", badge: this.statusWords(item.decision), reason: item.message,
          owner: item.next_owner, timeTitle: UI.dateTime(item.decided_at), tone: item.decision === "rejected" ? "danger" : "success" };
      }),
      viewAllHref: this.historyHref, viewAllLabel: "All my decisions", empty: "No decisions recorded yet.",
    });
    return UI.dataTable({
      label: "My decisions", empty: "No decisions recorded yet.", minWidth: 635, open: true,
      columns: [{ key: "document", label: "Document" }, { key: "decision", label: "Decision" },
        { key: "date", label: "Decided on" }, { key: "stage", label: "Current stage" },
        { key: "owner", label: "With" }],
      rows: rows.map((item) => {
        const { href } = this.historyTarget(item);
        return {
          key: `${item.kind}:${item.id}`, values: { document: item.record, decision: item.decision, date: item.decided_at, stage: item.stage, owner: item.next_owner },
          cells: { document: href ? `<a class="suite-record" href="${this.esc(href)}">${UI.recordLabel(item.record)}</a>` : UI.documentNumber(item.record),
            decision: statusBadge(item.decision),
            date: UI.date(item.decided_at), stage: UI.tableText(this.stageWords(item.stage)),
            owner: UI.documentText(item.next_owner || item.message || "—") },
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
    // the owner is the person looking at the list: only a service they asked for is theirs to have requested
    return UI.person(doc?.requested_by || doc?.award_decision?.proposed_by || item.proposal?.proposed_by ||
      (item.kind === "service_confirmation" ? item.owner : ""),
      doc?.requested_by_name || doc?.award_decision?.proposed_by_name || asked?.[1], "");
  },

  canBulk(item) {
    return item.kind === "request_approval" && item.doc?.approval?.can_act === true;
  },

  inboxAmount(value) {
    const rupees = /^([+-]?)(\d+)(?:\.(\d+))?$/.exec(String(value ?? "").trim());
    if (!rupees || BigInt(rupees[2]) < 100000n) return UI.wholeMoney(value);
    // One hundredth of a lakh is one thousand rupees. Round half up for display.
    const hundredths = (BigInt(rupees[2]) + 500n) / 1000n;
    const lakh = `${hundredths / 100n}.${String(hundredths % 100n).padStart(2, "0")}`;
    return `${formatRupees(rupees[1] + lakh, true)} lakh`;
  },

  listHtml(rows, select) {
    const columns = [
      { key: "document", label: "Decision" }, { key: "amount", label: "Amount", numeric: true, width: 125 },
      { key: "owner", label: "Owner" },
      { key: "waiting", label: "Waiting", numeric: true, width: 95 }, { key: "due", label: "Due", width: 120 },
      { key: "actions", label: "Next step", sort: false, width: 230 },
    ];
    const esc = this.esc;
    return UI.dataTable({
      label: "Approval Inbox", columns, minWidth: 640, select, open: true,
      empty: this.items.length ? "No matching decisions" : "No decisions waiting",
      emptyActions: this.items.length ? '<button type="button" class="btn btn-sm" data-clear-approvals>Clear filters</button>'
        : '<a class="btn btn-sm" href="#/my-work">My work</a>',
      rows: rows.map((item) => {
        const status = this.statusOf(item);
        const title = this.titleOf(item);
        const due = item.due || item.doc?.need_by || item.doc?.due_date;
        const requester = item.kind === "store_check" ? "" : this.requester(item);
        const type = { request_approval: "Request", order_approval: "Order" }[item.kind] || item.kind_label;
        const waiting = Number(item.age_days) || 0;
        const actionable = item.doc?.approval?.can_act || item.kind === "award" && item.doc?.award_decision?.can_decide;
        const proposalRow = this.rowDecides(item);
        const paymentRun = item.kind === "payment_run.approve";
        const reviewRun = paymentRun && item.doc?.can_approve;
        const stockCheck = item.kind === "store_check";
        return {
          key: item.identity, selectable: this.canBulk(item),
          values: { document: item.record, amount: item.value, waiting: item.age_days, due: due || "" },
          cells: {
            document: `${UI.recordButton(title, item.supplier_code || (title !== item.record ? item.record : ""), item.supplier_name)}
              <div class="buying-approval-context">
                ${stockCheck || !UI.documentInfo(item.record) ? esc(type) : ""}
                ${requester ? UI.documentText(requester) : ""}
                ${UI.statusChip(status.label, status.tone)}
              </div>${item.detail ? `<div class="cell-muted">${UI.documentText(item.detail)}</div>` : ""}${item.kind === "request_approval" && item.doc ? this.requestRowAdvice(item) : ""}`,
            amount: item.value == null ? "—" : `<span class="suite-money" title="${UI.money(item.value, true)}">${paymentRun ? UI.wholeMoney(item.value) : this.inboxAmount(item.value)}</span>`,
            owner: esc(stockCheck ? "Store team" : item.owner || "Unassigned"),
            waiting: item.age_days == null ? "" : esc(this.ageWords(waiting)), due: due ? UI.date(due) : "",
            actions: proposalRow ? `<span class="buying-approval-actions">
              <button type="button" class="btn btn-sm btn-primary" data-proposal-action="approve" aria-label="Approve ${esc(item.record)}">Approve</button>
              <button type="button" class="btn btn-sm btn-danger" data-proposal-action="reject" aria-label="Reject ${esc(item.record)}">Reject</button>
              <button type="button" class="btn btn-sm" data-row-open>Open</button>
            </span>` : actionable ? `<span class="buying-approval-actions">
              <button type="button" class="btn btn-sm btn-primary" data-inbox-action="Approve" aria-label="Approve ${esc(item.record)}">Approve</button>
              <button type="button" class="btn btn-sm btn-danger" data-inbox-action="Reject" aria-label="Reject ${esc(item.record)}">Reject</button>
              <button type="button" class="btn btn-sm" data-row-open>Open</button>
            </span>` : `<button type="button" class="btn btn-sm${reviewRun ? " btn-primary" : ""}" data-row-open>${stockCheck ? "Review stock check" : reviewRun ? "Review" : "Open"}</button>`,
          },
        };
      }),
    });
  },

  /** A proposal decided from its row (the generic proposal API), for anyone holding the permission it needs. */
  rowDecides(item) {
    return this.isProposal(item) && item.kind !== "invoice.release_block" && !!item.proposal &&
      Auth.can(item.proposal.required_permission);
  },

  /** Approve after Confirm / Cancel; Reject asks for a reason first. The row leaves the list once decided. */
  decideRow(item, button, verb) {
    const label = item.rfq_no || item.record;
    if (verb === "approve") {
      UI.confirmInline(button, { question: `Approve ${label}?`, onYes: () => this.postRowDecision(item, "approve", { note: null }) });
      return;
    }
    const actions = button.closest(".buying-approval-actions");
    if (!actions || actions.nextElementSibling?.matches("[data-row-reject]")) return;
    const box = document.createElement("span");
    box.className = "btn-row confirm-inline";
    box.dataset.rowReject = "";
    box.innerHTML = `<input type="text" data-reject-reason aria-label="Reason for rejecting ${this.esc(label)}" placeholder="Reason for rejecting">
      <button type="button" class="btn btn-sm btn-danger" data-reject-yes>Confirm</button>
      <button type="button" class="btn btn-sm" data-reject-no>Cancel</button>
      <span class="u-danger u-text-sm confirm-inline-err" role="alert"></span>`;
    const input = box.querySelector("input");
    const close = () => { box.remove(); actions.hidden = false; button.focus(); };
    box.querySelector("[data-reject-no]").onclick = close;
    box.querySelector("[data-reject-yes]").onclick = async (event) => {
      const reason = input.value.trim();
      UI.fieldError(input, reason ? "" : "Enter a reason for rejection.");
      if (!reason) return input.focus();
      const yes = event.currentTarget;
      yes.disabled = true;
      try {
        await this.postRowDecision(item, "reject", { reason });
      } catch (error) {
        box.querySelector(".confirm-inline-err").textContent = error.message;
        yes.disabled = false;
      }
    };
    input.addEventListener("keydown", (event) => { if (event.key === "Escape") close(); });
    actions.hidden = true;
    actions.after(box);
    input.focus();
  },

  async postRowDecision(item, verb, body) {
    const res = await API.postJSON(`/api/admin/proposals/${encodeURIComponent(item.proposal_id)}/${verb}`, body);
    const number = item.rfq_no || item.record;
    if (!res.ok) {
      const message = typeof res.data?.detail === "string" ? res.data.detail : "The decision could not be saved.";
      if (!/closed|already/.test(message)) throw new Error(message);
      UI.toast(`${number} · ${message}`, "error"); // decided or closed meanwhile: it is no longer waiting
    } else if (res.data.execution === "failed") {
      UI.toast(`${number} · ${res.data.result?.error || "The approved action could not be completed."}`, "error", item.link);
    } else if (verb === "approve") {
      UI.toast(`${number} · ${this.approvedWords(item, res.data.result)}`, "success", item.link);
    } else UI.toast(`${number} rejected · Returned to the buyer`, "success", item.link);
    this.onDecision?.(item);
  },

  /** What an approval did, in words: an award names the orders it made ("Awarded · PO-… created"). */
  approvedWords(item, result) {
    if (!["rfq.award_short", "rfq.award_approve"].includes(item.kind) || !result) return "Approved";
    if (result.award_proposed) return "Agreed · the award now waits for its approver";
    const orders = result.orders || [];
    return orders.length ? `Awarded · ${orders.join(", ")} created` : "Awarded · the purchase order follows";
  },

  titleOf(item, doc = item.doc) {
    if (item.kind === "payment_run.approve") return "Payment run";
    if (item.kind === "store_check") return "Stock check to confirm";
    const record = doc?.title || doc?.lines?.[0]?.name;
    const summary = item.title || record || (this.isProposal(item) ? item.kind_label : item.what || item.kind_label);
    return UI.displayText(summary).replace(/^\S+\s+[:–—]\s+/, (prefix) => prefix.startsWith(item.record) ? "" : prefix);
  },

  statusOf(item) {
    if (item.kind === "payment_run.approve" && !item.doc?.can_approve) return { label: "Scheduled", tone: "info" };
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
    return age ? plural(age, "working day") : "Less than 1 working day";
  },

  clearDetail() {
    this.selected = null;
    this.table?.select(null);
    const box = document.getElementById("decDetail");
    box?.querySelector("#decision-panel [data-close-panel]")?.click();
  },

  open(host, item, opener, onDecision, onClose) {
    const session = Object.create(this);
    session.selected = item;
    session.opener = opener;
    session.onDecision = onDecision;
    session.onPanelClose = onClose;
    session.detailSeq = 0;
    session.drawDetail(host);
  },

  select(key, opener) {
    this.clearDetail();
    this.selected = this.items.find((item) => item.identity === key) || null;
    if (!this.selected) return;
    this.table?.select(key);
    if (this.selected.kind === "store_check") {
      if (!opener) { this.clearDetail(); return; }
      const item = this.selected;
      this.clearDetail();
      void StoreCheckView.openPreview(opener.closest("#decWrap"), item.record, opener, () => this.onDecision?.(item));
      return;
    }
    this.open(document.getElementById("decDetail"), this.selected, opener, this.onDecision, () => {
      this.selected = null;
      this.table?.select(null);
      if (!opener?.isConnected) queueMicrotask(() => {
        document.querySelector("#decWrap [data-dec-table]:not([hidden]) [data-row-open]")?.focus();
      });
    });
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
    return !!item?.proposal_id && !["award", "payment_run.approve"].includes(item.kind);
  },

  drawDetail(box) {
    const item = this.selected;
    if (!box || !item) return;
    const page = UI.recordPage(item.link);
    if (page && !Router.resolve?.(page)?.restricted) { // the owner wants the record's full page, not a half-page panel
      window.location.hash = page;
      return;
    }
    const seq = ++this.detailSeq;
    this.record = item.doc || null;
    this.proposal = item.proposal || null;
    this.detailError = "";
    box.hidden = false;
    const needs = !this.record && (this.isApproval(item) || ["award", "service_confirmation", "payment_run.approve"].includes(item.kind)) ||
      this.isProposal(item);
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
        if (!proposal) {
          const list = await API.getJSON(`/api/admin/proposals?status=pending&proposal_id=${encodeURIComponent(id)}`);
          proposal = list.find((row) => String(row.id) === String(id));
        }
        if (proposal) record = await this.loadProposalRecord(proposal).catch(() => null);
        else error = "This proposal is no longer waiting for a decision.";
      }
    } catch {
      error = "Details unavailable";
    }
    if (seq !== this.detailSeq || !box.isConnected || !this.panel?.isConnected) return;
    this.record = record;
    this.proposal = proposal;
    this.detailError = error;
    const refocus = this.panel?.contains(document.activeElement);
    this.paintDetail(box, item, false, refocus);
    this.loadRecommendation(seq);
  },

  loadRecommendation(seq, panel = this.panel) {
    const recId = this.proposal?.payload?._recommendation_id;
    const target = panel?.querySelector("[data-decision-ai]");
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
    const proposal = this.isProposal(item) ? this.proposal : null;
    const requester = proposal ? this.proposer(item, proposal) : this.requester(item, doc);
    const value = proposal ? proposal.value ?? item.value : award?.value_total ?? (request ? doc?.amount : doc?.total) ?? item.value;
    const steps = doc?.approval?.steps || [];
    const stepIndex = steps.findIndex((row) => row.status === "pending");
    const step = steps[stepIndex];
    const owner = item.next?.next_owner || (!item.outcome && (step?.stand_in || step?.name || award?.delegate_name ||
      award?.approver_name || doc?.waiting_for || (invoice && InvoicesView.deciderOf(invoice)) ||
      run?.steps?.find((row) => !row.approved_at)?.name || item.owner || Auth.me?.display_name)) || "";
    let body = approval ? this.recordFacts(item) : this.fallbackBody(item);
    let items = "";
    let insight = "";
    let footer = "";
    let activity = steps.filter((row) => row.acted_at)
      .map((row) => ({ date: row.acted_at, title: this.statusWords(row.status), detail: row.stand_in || row.name }));
    if (approval) {
      items = request ? this.requestItems(doc) : this.orderBody(doc);
      body += request ? this.requestBudget(doc) + RequisitionsView.relatedDocuments(doc) : this.orderEvidence(doc);
      insight = request ? RequisitionsView.insight(doc) : this.orderInsight(doc);
      if (request) activity = RequisitionsView.activityEvents(doc);
      if (!item.outcome) {
        footer = request ? this.requestBar(doc) : this.orderBar(doc);
        if (request && doc.approval?.can_act) body += this.requestDecisionFields(doc);
      }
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
        body = ServicesView.confirmFields(service);
        footer = ServicesView.confirmButton();
      } else body = "";
    } else if (proposal) {
      items = this.proposalEvidence(proposal, doc);
      activity = [{ title: "Proposed", date: proposal.created_at, detail: requester }];
      if (!pending && !item.outcome && Auth.can(proposal.required_permission)) footer = this.proposalBar();
    }
    if (!insight) {
      const summary = this.isProposal(item) ? "" : this.detailWords(item);
      insight = summary ? UI.insight({ summary: UI.displayText(summary) }) :
        proposal?.payload?._recommendation_id ? '<div data-decision-ai></div>' : "";
    }
    if (!activity.length && item.since) activity.push({ title: "Ready for decision", date: item.since, detail: requester });
    if (item.outcome) {
      activity.push({ title: item.outcome, detail: Auth.me?.display_name });
      if (item.next?.href) body = this.destination(item.next) + body;
    }
    const linked = proposal ? this.proposalRecord(proposal, item) : null;
    const recordType = ({ request_approval: "request", order_approval: "po", award: "rfq",
      "payment_run.approve": "payment_run", invoice_approve: "invoice", invoice_authorise: "invoice" })[item.kind]
      || ({ requisitions: "request", "purchase-orders": "po", rfqs: "rfq", invoices: "invoice",
        receiving: "goods_receipt", payments: "payment_run" })[linked?.href.split("/")[1]];
    const activityRecord = item.activityRecord || (recordType ? { type: recordType, id: linked?.no || doc?.id || item.record } : null);
    if (!pending && activityRecord?.id) body += '<div data-record-activity></div>';
    const options = {
      id: "decision-panel", title: proposal ? this.proposalTitle(proposal, item) : service?.name || this.titleOf(item, doc),
      number: proposal ? this.proposalRecord(proposal, item)?.no || item.record : service?.po_no || doc?.id || item.record,
      status: UI.statusChip(status.label, status.tone),
      amount: value == null ? "" : UI.wholeMoney(value) + (award ? " incl. GST" : ""),
      owner, nextStep: item.next?.message || (item.kind === "payment_run.approve"
        ? PaymentsView.runNext(run?.status || "proposed", run ? PaymentsView.pendingApprover(run) : item.owner)
        : item.outcome ? "Track the outcome" : footer ? "Review decision" : "Open record"),
      facets: [
        [proposal ? "Proposed by" : "Requested by", UI.documentText(requester)],
        ["Deliver to", doc?.ship_to || doc?.ship_to_name ? UI.placeText(doc.ship_to, doc.ship_to_name) : ""],
        [request ? "Need by" : "Due", item.due || doc?.need_by ? UI.date(item.due || doc.need_by) : ""],
        ["Approval step", !item.outcome && stepIndex >= 0 ? `${stepIndex + 1} of ${steps.length}` : ""],
      ],
      href: link, body: pending ? UI.skeletonRows(4, "Loading decision details") : body, footer,
      ...(pending ? {} : { items, insight, activity }),
    };
    const binding = { opener: this.opener, focus, onClose: () => {
      this.detailSeq += 1;
      this.onPanelClose?.();
    } };
    if (!this.panel?.isConnected) {
      this.panel = UI.openPreview(box, options, binding);
    } else {
      UI.refreshPanel(this.panel, options);
      UI.bindPanel(this.panel, binding);
    }
    if (!pending && activityRecord?.id) {
      const priceProposal = proposal?.payload?.decision && ["invoice.release_block", "po.invoice_price"].includes(proposal.action)
        ? proposal.id : undefined;
      void UI.activity(this.panel.querySelector("[data-record-activity]"), { ...activityRecord, priceProposal });
    }
    const onDone = (outcome, result, fallback, { number = item.record, remove = true, kind = "success", advance = false } = {}) => {
      if (Auth.me !== actor) return;
      const next = result?.next || { message: fallback, status: result?.status,
        href: Auth.can("track.view") && UI.documentInfo(item.record) ? TrackView.href(item.record) : link };
      UI.actionToast({ outcome: outcome.toLowerCase(), number, next, kind, href: Auth.can("track.view") ? undefined : link });
      const active = this.panel?.isConnected && this.selected === item;
      if (active) this.paintDetail(box, { ...item, outcome, next, activityRecord: result?.activityRecord });
      if (remove) this.onDecision?.(item, { advance: advance && active });
      this.panel?.dispatchEvent(new Event("decisionchanged", { bubbles: true }));
    };
    if (approval && request) {
      this.wireRequestItems(this.panel, doc);
      const facts = this.panel.querySelector("[data-approval-facts]");
      if (facts) this.panel.querySelector(".suite-side-head").append(facts);
      const fields = this.panel.querySelector("[data-request-decision-fields]");
      if (fields) this.panel.querySelector(".suite-record-layout").append(fields);
      const foot = this.panel.querySelector(".suite-side-foot");
      const actions = foot?.querySelector(".decision-bar-actions");
      if (actions) {
        foot.style.flexWrap = "nowrap";
        foot.querySelector(".suite-side-actions").style.flex = "1 1 auto";
        actions.style.flexWrap = "nowrap";
        actions.style.gap = "var(--space-1)";
        const row = actions.querySelector("[data-request-actions]");
        row.style.flexWrap = "nowrap";
      }
    }
    if (approval && this.canAct(item) && !item.outcome) this.wireApproval(item, this.panel, onDone);
    if (award) RfqsView.wireSources(this.panel, doc);
    if (award?.can_decide && !item.outcome) this.wireAward(item, this.panel, onDone);
    if (run?.can_approve && !item.outcome) PaymentsView.wireRun(this.panel, run, this.panel.querySelector("#decRunNote"), null, onDone);
    if (invoice && footer) InvoicesView.wireDetail(this.panel, invoice, null, onDone);
    if (proposal && footer) this.wireProposal(proposal, this.panel, onDone);
    if (proposal?.payload?.invoice && doc && !pending) {
      InvoicesView.bindMatch(this.panel);
      void InvoicesView.fillMatchOrders(this.panel, doc);
    }
    if (proposal && item.outcome) this.loadRecommendation(this.detailSeq);
    if (service && footer) {
      const panel = this.panel;
      panel.dataset.po = service.po_no;
      panel.dataset.line = service.line_no;
      panel.querySelector(".svc-send").onclick = () => ServicesView.confirm(panel, (result) => {
        onDone("Confirmed", { activityRecord: { type: "service_entry", id: result.entry },
          next: { href: TrackView.href(result.entry), message: "Recorded against the purchase order",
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
      ${this.proposalFacts(item)}${this.readOnlyLink(item)}`;
  },

  /** "asked by Neha Kulkarni" reads as who asked; any other detail is what the decision is. */
  detailRow(item) {
    const words = this.detailWords(item);
    if (!words) return "";
    const asked = /^asked by (.+)$/i.exec(words);
    return asked ? `<dt>Asked by</dt><dd>${this.esc(asked[1])}</dd>` : `<dt>What</dt><dd>${this.esc(words)}</dd>`;
  },

  proposalTitle(proposal, item) {
    return ({
      "invoice.release_block": "Release invoice block", "po.accept_variance": "Accept order price variance",
      "po.short_close": "Close order balance", "supplier.set_status": "Change supplier status",
      "supplier.approve_category": "Approve supplier category", "budget.adjust": "Adjust budget",
      "stock.safety_override": "Use safety stock",
      "receipt.reverse": proposal.payload?.service ? "Reverse service entry" : "Reverse goods receipt",
    })[proposal.action] || (item.kind_label === "Proposal" ? this.statusWords(proposal.action.replaceAll(".", " ")) : item.kind_label);
  },

  proposer(item, proposal) {
    if (proposal.proposed_by_type === "user") {
      return this.requester(item, null) || UI.person(proposal.proposed_by_id, "", "Staff member");
    }
    return proposal.proposed_by_type === "agent" ? "AI agent" : "ProcureOS";
  },

  proposalFields(data) {
    const internal = new Set(["tenant", "asked_by", "asker", "approver", "delegate", "short_close_id"]);
    const labels = { from: "Transfer from", to: "Proposed change", delta: "Adjustment", qty: "Quantity",
      old: "Current value", new: "New value", variance: "Price variance", reason: "Reason given",
      location: "Place", lines: "Items", posted_on: "Posted on", window_end: "Correction window ended" };
    const fields = Object.entries(data).filter(([key, value]) => !key.startsWith("_") && !internal.has(key) &&
      value !== null && value !== "" && (!Array.isArray(value) || value.length)).map(([key, value]) => {
      const label = labels[key] || this.statusWords(key);
      let shown;
      if (Array.isArray(value)) {
        shown = value.every((entry) => typeof entry !== "object") ? this.esc(value.join(", ")) :
          `<ol>${value.map((entry) => `<li>${entry && typeof entry === "object" ? this.proposalFields(entry) : this.esc(entry)}</li>`).join("")}</ol>`;
      } else if (typeof value === "object") shown = this.proposalFields(value);
      else if (typeof value === "boolean") shown = value ? "Yes" : "No";
      else if (key.includes("percent") || key.endsWith("_pct")) shown = `${this.esc(value)}%`;
      else if (/^(?:amount|value|delta|variance|price|rate|taxable|total|freight|packing_forwarding|unit_price|new_price|old_price|variance_value|balance_value|estimated_value|market_rate|last_paid_price)$/.test(key) &&
          /^-?\d+(?:\.\d+)?$/.test(String(value))) shown = UI.wholeMoney(value);
      else if (/(?:^|_)qty$|^quantity$/.test(key)) shown = this.esc(formatQty(value));
      else if (/^\d{4}-\d{2}-\d{2}$/.test(String(value))) shown = UI.date(value);
      else shown = UI.documentText(value);
      return `<dt>${this.esc(label)}</dt><dd>${shown}</dd>`;
    }).join("");
    return fields ? `<dl class="cx-dl">${fields}</dl>` : "";
  },

  loadProposalRecord(proposal) {
    const x = proposal.payload || {};
    if (x.invoice) return API.getJSON(`/api/invoices/${encodeURIComponent(x.invoice)}`);
    if (x.po_no) return API.getPurchaseOrder(x.po_no);
    if (x.receipt) return API.getJSON(`/api/receipts/${encodeURIComponent(x.receipt)}`);
    if (x.service && Auth.can("track.view")) {
      return API.getJSON(`/api/track?no=${encodeURIComponent(x.service)}&document=true&activity=false`);
    }
    return Promise.resolve(null);
  },

  proposalEvidence(proposal, doc) {
    if (!doc || doc.error) return "";
    const x = proposal.payload || {};
    if (x.invoice) return InvoicesView.matchTable(doc, true);
    if (x.short_close_id) {
      const closure = doc.closure?.short_closes?.find((row) => String(row.id) === String(x.short_close_id));
      if (closure) return this.proposalFields(closure);
    }
    if (x.po_no) return this.orderBody(doc);
    const lines = doc.lines ?? doc.items ?? doc.document?.items ?? [];
    return this.lineTable([{ label: "Item" }, { label: "Quantity", num: true }],
      lines.map((line) => `<tr><td>${this.esc(line.name || line.description || line.item_code)}</td>
        <td class="num">${this.esc(formatQty(line.qty ?? line.accepted_qty ?? line.qty_received ?? line.received))}</td></tr>`));
  },

  proposalBar(approveLabel = "Approve") {
    return UI.decisionBar({
      label: "Decide proposal",
      fields: `<label class="field">Decision note (required to reject)
        <textarea id="decProposalNote" rows="2"></textarea></label>
        <div id="decProposalError" class="field-error" role="alert"></div>`,
      actions: `<button type="button" class="btn btn-danger" id="decProposalReject">Reject</button>
        <button type="button" class="btn btn-primary" id="decProposalApprove">${escapeHtml(approveLabel)}</button>`,
    });
  },

  wireProposal(proposal, panel, done, { dialog = false } = {}) {
    const approve = panel.querySelector("#decProposalApprove");
    const reject = panel.querySelector("#decProposalReject");
    const note = panel.querySelector("#decProposalNote");
    const error = panel.querySelector("#decProposalError");
    let saving = false;
    const decide = async (verb, body) => {
      if (saving) return;
      saving = approve.disabled = reject.disabled = true;
      error.textContent = "";
      try {
        const res = await API.postJSON(`/api/admin/proposals/${encodeURIComponent(proposal.id)}/${verb}`, body);
        if (!res.ok) {
          error.textContent = typeof res.data?.detail === "string" ? res.data.detail : "The decision could not be saved.";
          return;
        }
        const record = this.proposalRecord(proposal, this.selected)?.no || `Proposal #${proposal.id}`;
        if (res.data.execution === "failed") {
          const message = res.data.result?.error || "The approved action could not be completed.";
          done("Execution failed", { next: { message, status: "failed", href: this.decisionLink(this.selected) } },
            "", { number: record, kind: "error" });
          return;
        }
        done(verb === "approve" ? "Approved" : "Rejected", res.data,
          verb === "approve" ? "Proposal applied" : "Rejection recorded", { number: record });
      } catch {
        error.textContent = "The server could not be reached. Reload the inbox to check the decision.";
      } finally {
        saving = approve.disabled = reject.disabled = false;
      }
    };
    const confirm = async (button, question, verb, body) => {
      if (dialog) {
        if (await UI.confirmAction({ title: question, message: body.reason, danger: verb === "reject" })
            && button.isConnected) await decide(verb, body);
      } else {
        UI.confirmInline(button, { question, yesLabel: `Yes, ${verb}`, onYes: () => decide(verb, body) });
      }
    };
    approve.onclick = () => confirm(approve, dialog ? "Approve this award?" : "Approve this proposal?",
      "approve", { note: note.value.trim() || null });
    reject.onclick = () => {
      const reason = note.value.trim();
      UI.fieldError(note, reason ? "" : "Enter a reason for rejection.");
      if (!reason) return note.focus();
      return confirm(reject, dialog ? "Reject this award?" : "Reject this proposal?", "reject", { reason });
    };
  },

  /** The ID used to open and act on the underlying proposal. */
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
      ["receipt", "#/receiving/"],
      ["run_no", "#/payments/"],
      ["contract", "#/contracts/"],
      ["supplier", "#/vendors/"],
      ["request_no", "#/requisitions/"],
    ];
    for (const [key, prefix] of routes) {
      if (found(key)) return { no: found(key), href: prefix + encodeURIComponent(found(key)) };
    }
    if (x.service && Auth.can("track.view")) return { no: String(x.service), href: TrackView.href(x.service, true) };
    // a proposal with no payload still often names its document in the summary
    if (this.isProposal(item)) {
      const fromWords = /((REQ|RFQ|PO|PI|INV|PR|PYR)-[A-Z0-9-]+)/.exec(String(item.what || ""));
      if (fromWords) {
        const prefix = { REQ: "#/requisitions/", RFQ: "#/rfqs/", PO: "#/purchase-orders/", PI: "#/invoices/", INV: "#/invoices/", PR: UI.documentInfo(fromWords[1])?.type === "Payment run" ? "#/payments/" : "#/requisitions/", PYR: "#/payments/" }[fromWords[2]];
        if (prefix) return { no: fromWords[1], href: prefix + encodeURIComponent(fromWords[1]) };
      }
    }
    return null;
  },

  /** The record wins over the kind's list link whenever the proposal carries a number. */
  decisionLink(item) {
    const found = this.proposalRecord(this.proposal, item);
    const href = found?.href || item.link;
    if (!href || href === "#/decisions" || Router.resolve?.(href)?.restricted) return "";
    return href;
  },

  proposalFacts(item) {
    const p = this.proposal;
    if (!p) return "";
    const found = this.proposalRecord(p, item);
    const fields = this.proposalFields(p.payload || {});
    const pairs = [
      found ? ["Record", this.esc(found.no)] : null,
      p.risk ? ["Risk", UI.pill(String(p.risk), p.risk === "high" ? "blocked" : "info", { dot: false })] : null,
      p.expires_at ? ["Expires", this.esc(UI.date(p.expires_at))] : null,
    ].filter(Boolean);
    return UI.formSection("What is proposed", `<div>${UI.documentText(p.summary)}</div>
      <dl class="cx-dl">${pairs.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>
      ${fields ? `<details class="more"><summary>Proposal details</summary>${fields}</details>` : ""}`);
  },

  // ---------------------------------------------------------------- the request's own record

  recordFacts(item) {
    const r = this.record;
    const isRequest = item.kind === "request_approval";
    return UI.facts([
      ["Supplier", isRequest ? "" : this.esc(r.supplier)],
      ["Request", !isRequest && r.request_no ? `<a class="doc-no" href="#/requisitions/${encodeURIComponent(r.request_no)}">${this.esc(r.request_no)}</a>` : ""],
      ["Quotation", !isRequest && r.rfq_no ? `<a class="doc-no" href="#/rfqs/${encodeURIComponent(r.rfq_no)}">${this.esc(r.rfq_no)}</a>` : ""],
    ]) + this.readOnlyLink(item);
  },

  /** A small table built only from the record API's rows. */
  lineTable(heads, rows, foot) {
    if (typeof rows === "string") rows = rows ? [rows] : [];
    if (!rows.length) return "";
    return `<div class="table-wrap"><table class="data-table"><thead><tr>${heads.map((h) => `<th${h.num ? ' class="num"' : ""}>${this.esc(h.label)}</th>`).join("")}</tr></thead>
      <tbody>${rows.join("")}</tbody>${foot ? `<tfoot>${foot}</tfoot>` : ""}</table></div>`;
  },

  requestBudget(r) {
    return UI.formSection("Approval and budget", RequisitionsView.budgetSummary(r));
  },

  requestKeyFacts(r) {
    const budgets = (r.approval?.budget || []).filter((entry) => entry.status !== "unchecked");
    const budget = budgets.find((entry) => entry.status === "over") || budgets.find((entry) => entry.status === "warn") || budgets[0];
    const routes = [...new Set((r.lines || []).map((line) => {
      const sourcing = line.source || {};
      const label = RequisitionsView.ROUTE_LABEL[sourcing.route || sourcing.method];
      return label && [label[0].toUpperCase() + label.slice(1), sourcing.contract].filter(Boolean).join(" · ");
    }).filter(Boolean))];
    return [
      ["Budget", budget ? this.esc(RequisitionsView.budgetLine(budget)) : "No budget set for these items"],
      ["Buying route", routes.length ? this.esc(routes.join(" · ")) : "No buying route chosen yet"],
    ];
  },

  requestItems(r) {
    return `<div data-approval-facts>${UI.facets(this.requestKeyFacts(r))}</div>
      <div data-req-items>${UI.dataTable({
        label: "Items", open: true, minWidth: 320, empty: "No items recorded",
        columns: [
          { key: "item", label: "Item" }, { key: "qty", label: "Quantity", numeric: true },
          { key: "rate", label: "Rate", numeric: true }, { key: "status", label: "Status" },
          { key: "amount", label: "Estimate", numeric: true },
        ].map((column) => ({ ...column, sort: false })),
        rows: (r.lines || []).map((line, index) => ({
          key: line.line_no ?? index,
          cells: {
            item: UI.recordButton(line.name || "Item", line.item_code),
            qty: Master.qty(line.qty, line.uom), rate: UI.wholeMoney(line.est_price),
            status: RequisitionsView.standCell(line, r), amount: UI.wholeMoney(line.value ?? line.est_price),
          },
        })),
      })}</div>`;
  },

  requestRowAdvice(item) {
    const budget = (item.doc.approval?.budget || []).find((entry) => ["over", "warn"].includes(entry.status));
    const due = item.due || item.doc.need_by;
    const advice = budget ? RequisitionsView.budgetLine(budget)
      : item.doc.hold_reason || (due ? `Review by ${UI.date(due)}` : "");
    return advice ? `<div class="dashboard-recommendation-line">
      <i class="ti ti-sparkles" aria-hidden="true"></i> ${UI.documentText(advice)}</div>` : "";
  },

  wireRequestItems(panel, request) {
    const table = panel.querySelector("[data-req-items]");
    table.querySelectorAll("[data-row-open]").forEach((button) => button.setAttribute("aria-expanded", "false"));
    UI.bindTable(table, { onOpen: (key, opener) => {
      const line = request.lines.find((entry, index) => String(entry.line_no ?? index) === key);
      if (!line) return;
      const material = (line.bought_for || []).filter((source) => !source.stock && !source.cancelled);
      const quantities = (field) => material.map((source) => Master.qty(source[field], source.uom)).join(" · ");
      RequisitionsView.expandItemRow(opener.closest("tr"), opener, () => UI.facets([
        ["Asked", quantities("asked") || Master.qty(line.qty, line.uom)],
        ["From stock", quantities("reserved") || "Nothing set aside from stock"],
        ["To buy", Master.qty(line.qty, line.uom)],
        ["Price basis", UI.documentText(UI.estimateSource(line.est_source) || "No price basis recorded")],
      ]) + RequisitionsView.requestItemDetail(request, line));
    } });
  },

  // ---------------------------------------------------------------- the order's own record

  orderBody(po) {
    const rows = (po.lines || []).map((l) => `<tr>
      <td>${this.esc(l.name)}<div class="cell-muted">${l.item_code ? `${this.esc(l.item_code)} · ` : ""}${this.esc(UI.money(l.unit_price, true))} · ${this.esc(l.gst_rate)}% GST${l.source ? ` · ${this.esc(String(l.source).replace(/_/g, " "))}` : ""}</div></td>
      <td class="num">${this.esc(formatQty(l.qty))} <span class="cell-muted">${this.esc(UI.unit(l.uom))}</span></td>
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

  orderInsight(po) {
    const a = po.approval || {};
    return Why.approval(a, {
      who: po.waiting_for || po.approver,
      tier: po.tier ? `${PurchaseOrdersView.tierLabel(po.tier)} tier` : "",
      note: po.hold_reason || po.touchless_note,
      total: po.total,
    });
  },

  orderEvidence(po) {
    const delivery = po.approval?.delivery_risks || [];
    const awards = Why.awards(po.supplier_recommendations, [], { approval: true });
    const sources = new Set((po.lines || []).filter((line) => line.status !== "cancelled").map((line) => line.source));
    const route = [
      sources.has("contract") && (po.contract_code ? `Bought under contract ${po.contract_code}.` : "Contract prices apply to these items."),
      sources.has("direct") && "Some items were bought directly under the buying rules.",
      sources.has("award") && !awards && "The order was raised from a quotation.",
    ].filter(Boolean);
    return (delivery.length ? UI.formSection("Delivery risks", `<ul class="why-context u-danger">${delivery.map((risk) => `<li>${UI.documentText(risk)}</li>`).join("")}</ul>`) : "") +
      awards + (route.length ? UI.formSection("Buying route", route.map((line) => `<p>${UI.documentText(line)}</p>`).join("")) : "");
  },

  // ---------------------------------------------------------------- the one action bar

  /** No actions for a person the server says cannot act: say why, in the server's words. */
  requestBar(r) {
    const a = r.approval || {};
    if (!a.can_act) {
      return UI.decisionBar({
        label: "Request approval",
        note: `<strong>You cannot approve this request now.</strong> ${this.esc(a.decision || "It is not waiting for your approval.")}`,
      });
    }
    return UI.decisionBar({
      label: "Approve or send this request back",
      actions: `<div class="btn-row" data-request-actions>
        <button type="button" class="btn btn-primary btn-sm" id="decReqApprove" aria-label="Approve request">Approve</button>
        <button type="button" class="btn btn-sm" id="decReqReturn">Send back</button>
        <button type="button" class="btn btn-sm btn-danger" id="decReqReject">Reject</button>
        ${UI.overflowActions('<button type="button" class="btn" id="decReqLess"><i class="ti ti-adjustments" aria-hidden="true"></i>Approve a lower quantity</button>')}
      </div>`,
    });
  },

  requestDecisionFields(r) {
    return `<div data-request-decision-fields>
        <div id="decReqReasonBox">
          <label class="field">Note (required to send back or reject)
            <textarea id="decReqReason" rows="2" aria-label="Reason (required to send back or reject)"></textarea></label>
          <button type="button" class="btn btn-sm" id="decReqConfirm" hidden>Confirm with reason</button>
        </div>
        <div id="decReqLessBox" hidden>
          <div class="cell-muted">Approve a smaller quantity. A quantity can go down, not up; a reason is needed.</div>
          ${(r.lines || []).filter((l) => l.status !== "cancelled").map((l) => `<label class="field">${this.esc(l.name)}
            <input type="number" class="dec-req-qty" data-line="${this.esc(l.line_no)}" data-unit="${this.esc(l.uom)}" min="${l.whole_quantity ? "1" : "0.0001"}" max="${this.esc(l.qty)}" step="${l.whole_quantity ? "1" : "0.0001"}" value="${this.esc(formatQty(l.qty))}"></label>`).join("")}
          <label class="field">Reason for the smaller quantity<textarea id="decReqLessReason" rows="2"></textarea></label>
        </div>
        <div id="decReqNote" class="u-danger u-text-sm" role="alert"></div>
      </div>`;
  },

  orderBar(po) {
    const a = po.approval || {};
    if (!a.can_act) {
      return UI.decisionBar({
        label: "Order approval",
        note: `<strong>You cannot approve this order now.</strong> ${this.esc(a.decision || (po.waiting_for ? `It waits on ${po.waiting_for}.` : "It is not waiting for your approval."))}`,
      });
    }
    return UI.decisionBar({
      label: "Approve or reject this order",
      fields: this.orderDecisionDialog(po, "decPo"),
      actions: `
        <button type="button" class="btn btn-danger" id="decPoReject"><i class="ti ti-x" aria-hidden="true"></i>Reject</button>
        <button type="button" class="btn btn-primary" id="decPoApprove"><i class="ti ti-check" aria-hidden="true"></i>Approve order</button>`,
    });
  },

  orderDecisionDialog(po, stem) {
    return `<dialog class="suite-confirm" id="${stem}DecisionDialog" aria-labelledby="${stem}DecisionTitle"><div class="suite-confirm-body">
        <h2 id="${stem}DecisionTitle"></h2>${this.orderDecisionFields(po, stem)}
        <p id="${stem}DecisionMessage" class="field-error" role="alert" hidden></p></div></dialog>`;
  },

  orderDecisionFields(po, stem) {
    const { code_above: limit, needs_code: needsCode } = po.approval;
    return `${needsCode && limit != null ? `<p class="cell-muted">A code is needed for orders above ${UI.money(limit, true).replace(/\.00$/, "")} including GST.</p>` : ""}
      <form id="${stem}Decision" hidden>
        <div id="${stem}CodeBox" hidden>
          <button type="button" class="btn btn-sm" id="${stem}CodeAsk"><i class="ti ti-mail" aria-hidden="true"></i>Send code</button>
          <p id="${stem}CodeSent" class="cell-muted" role="status"></p>
          <div id="${stem}CodeEntry" hidden><label class="field" for="${stem}Code">Six-digit code
            <input id="${stem}Code" inputmode="numeric" autocomplete="one-time-code" maxlength="6" size="6" disabled>
          </label></div>
        </div>
        <div id="${stem}ReasonBox" hidden><label class="field"><span id="${stem}ReasonLabel"></span>
          <textarea id="${stem}Reason" rows="2"></textarea></label></div>
        <div class="btn-row">
          <button type="button" class="btn btn-sm" id="${stem}DecisionCancel">Cancel</button>
          <button type="submit" class="btn btn-sm btn-primary" id="${stem}DecisionSubmit" hidden></button>
        </div>
      </form>`;
  },

  wireOrderDecision(root, po, stem, done) {
    const find = (suffix) => root.querySelector(`#${stem}${suffix}`);
    const approve = find("Approve");
    if (!approve) return;
    const reject = find("Reject");
    const sendBack = find("SendBack");
    const dialog = find("DecisionDialog");
    const form = find("Decision");
    const send = find("CodeAsk");
    const code = find("Code");
    const reason = find("Reason");
    const submit = find("DecisionSubmit");
    const note = find("DecisionMessage");
    const version = po.approval.version ?? po.version;
    const href = `#/purchase-orders/${encodeURIComponent(po.id)}`;
    let action;
    let busy = false;
    let sent = false;
    let opener;

    const say = (message) => {
      note.textContent = message;
      note.hidden = !message;
    };
    const show = (verb) => {
      if (busy) return;
      const approving = verb === "approve";
      const needsCode = approving && po.approval.needs_code;
      if (action !== verb) reason.value = "";
      action = verb;
      say("");
      form.hidden = !verb;
      if (verb) {
        find("DecisionTitle").textContent = verb === "approve"
          ? `Approve the order to ${po.supplier} for ${UI.money(po.total, true)}?`
          : verb === "send-back" ? "Send the order back to the buyer?" : "Reject and cancel the order?";
        if (!dialog.open) dialog.showModal();
      }
      if (verb) root.querySelector("#poMoreActions")?.removeAttribute("open");
      find("ReasonLabel").textContent = approving ? "Approval note (optional)" : "Reason";
      find("CodeBox").hidden = !needsCode;
      find("CodeEntry").hidden = !needsCode || !sent;
      code.disabled = !needsCode || !sent;
      find("ReasonBox").hidden = needsCode && !sent;
      submit.hidden = needsCode && !sent;
      submit.textContent = "Confirm";
      submit.classList.toggle("btn-danger", verb === "reject");
      submit.classList.toggle("btn-primary", verb !== "reject");
      if (!verb) return;
      (needsCode ? (sent ? code : send) : approving ? submit : reason).focus();
    };
    const post = async (verb, body) => {
      if (busy) return;
      busy = true;
      const buttons = [approve, reject, sendBack, ...form.querySelectorAll("button")].filter(Boolean);
      buttons.forEach((button) => { button.disabled = true; });
      say("");
      try {
        const result = await API.postJSON(`/api/purchase-orders/${encodeURIComponent(po.id)}/${verb}`, { version, ...body });
        if (result.ok) return result.data;
        say(typeof result.data?.detail === "string" ? result.data.detail : "That did not work. Try again.");
      } catch {
        say("The server could not be reached. Try again.");
      } finally {
        busy = false;
        buttons.forEach((button) => { button.disabled = false; });
      }
    };
    const open = (event, verb) => {
      opener = event.currentTarget;
      show(verb);
    };
    approve.onclick = (event) => open(event, "approve");
    reject.onclick = (event) => open(event, "reject");
    if (sendBack) sendBack.onclick = (event) => open(event, "send-back");
    const cancel = () => {
      if (busy) return;
      dialog?.close();
      show();
      opener?.focus();
    };
    find("DecisionCancel").onclick = cancel;
    dialog?.addEventListener("cancel", (event) => { event.preventDefault(); cancel(); });
    send.onclick = async () => {
      const result = await post("approval-code", {});
      if (!result) return;
      UI.toast(`${po.id} · code sent to ${result.sent_to}. Enter it to approve.`, "success", href);
      if (!form.isConnected) return;
      sent = true;
      code.value = "";
      send.textContent = "Send a new code";
      find("CodeSent").textContent = `Sent to ${result.sent_to}. The code expires in ${result.expires_minutes} minutes.`;
      show("approve");
    };
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (busy || !action || submit.hidden) return;
      const verb = action;
      const comment = reason.value.trim();
      const entered = code.value.trim();
      if (verb !== "approve" && !comment) {
        say(verb === "send-back" ? "Give a reason for sending this order back." : "Give a reason for rejecting this order.");
        reason.focus();
        return;
      }
      if (verb === "approve" && po.approval.needs_code && !/^\d{6}$/.test(entered)) {
        say("Enter the six-digit code from your email.");
        code.focus();
        return;
      }
      const result = await post(verb, verb === "approve" ? { comment, ...(po.approval.needs_code ? { code: entered } : {}) } : { reason: comment });
      if (!result) return;
      busy = true;
      dialog?.close();
      approve.disabled = reject.disabled = submit.disabled = true;
      await done(verb, result);
    };
  },

  wireApproval(item, panel, done) {
    const r = this.record;
    const no = r.id || item.record || item.what;
    const field = (id) => panel.querySelector("#" + id);
    const on = (id, fn) => { const el = field(id); if (el) el.addEventListener("click", fn); };
    const say = (id, text) => { const el = field(id); if (el) el.textContent = text; };
    // one call at a time: every button of the bar is off while it runs, and back on after, whatever the answer
    const post = async (path, body, noteId) => {
      const buttons = [...panel.querySelectorAll(".decision-bar button, [data-request-decision-fields] button")];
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
      const confirm = UI.confirmInline(button, { question: text, yesLabel: "Yes, approve", onYes: yes });
      if (item.kind === "request_approval" && confirm) {
        panel.querySelector("[data-request-decision-fields]").append(confirm);
        confirm.querySelector("button:last-of-type")?.focus();
      }
      return confirm;
    };
    const complete = (verb, data) => {
      const outcome = { approve: "Approved", reject: "Rejected", return: "Sent back" }[verb];
      const fallback = { approve: data?.status === "submitted" ? "Waiting for the next approver" :
        item.kind === "request_approval" ? "Goes to sourcing" : "Ready for dispatch",
      reject: "Decision recorded on the document", return: "With the requester for changes" }[verb];
      done(outcome, data, fallback, { advance: verb === "approve" && item.kind === "order_approval" });
    };

    if (item.kind === "request_approval") {
      const url = `/api/requisitions/${encodeURIComponent(no)}`;
      const act = async (verb, body) => {
        const res = await post(`${url}/${verb}`, body, "decReqNote");
        if (res.ok) complete(verb, res.data);
      };
      const askReason = () => {
        field("decReqConfirm").hidden = false;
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
        const comment = field("decReqReason").value.trim();
        if (!less || less.hidden) return confirmStep("decReqApprove", `Approve ${no} for ${UI.money(r.amount)}?`, () => act("approve", { comment }));
        const quantities = {};
        for (const el of panel.querySelectorAll(".dec-req-qty")) {
          if (el.value && Number(el.value) === Number(el.max)) continue;
          if (quantityError(el, { unit: el.dataset.unit })) { el.focus(); return; }
          quantities[el.dataset.line] = el.value;
        }
        if (!Object.keys(quantities).length) return say("decReqNote", "Enter a smaller quantity, or use Approve request for all of it.");
        const lowerReason = field("decReqLessReason").value.trim();
        if (!lowerReason) return say("decReqNote", "Give a reason for approving a smaller quantity.");
        return confirmStep("decReqApprove", `Approve ${no} with the lower quantities you entered?`,
          () => act("approve", { quantities, comment: [lowerReason, comment].filter(Boolean).join("\n") }));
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

    this.wireOrderDecision(panel, r, "decPo", complete);
  },
};
