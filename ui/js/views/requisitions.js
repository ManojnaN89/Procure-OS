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

  /** What happens next for this request, with a screen that is not the page being looked at. */
  async showNext(mount) {
    const box = typeof mount === "string" ? document.getElementById(mount) : mount;
    if (!box || !this.currentId) return;
    try {
      const n = await API.getJSON(`/api/trace/next/request/${encodeURIComponent(this.currentId)}?soft=true`).catch(() => null);
      if (!box.isConnected) return;
      const canApprove = typeof Auth !== "undefined" && Auth.can("request.approve", "po.approve");
      let message = n && n.message ? n.message : "";
      let stage = n && n.stage ? n.stage : "";
      const request = this.currentRequest || {};
      // a request raised by hand is not on a plan line, so the trace has no sentence: say where it stands from its own state
      if (!message) {
        const status = String(request.status || "").toLowerCase();
        if (status === "pending" || status === "submitted") {
          message = request.waiting_for ? `Waiting for ${request.waiting_for} to approve it.` : "Waiting for the approver.";
          stage = "approval";
        } else if (status === "approved") {
          message = "Approved: a buyer prepares the quotation request.";
          stage = "rfq";
        } else if (status === "draft") {
          message = "Still a draft: submit it for approval when it is right.";
          stage = "request";
        } else if (status === "returned") {
          message = "Returned for changes: correct it and submit it again.";
          stage = "request";
        } else {
          box.innerHTML = "";
          return;
        }
      }
      let target = { href: (n && n.screen) || "#/requisitions", label: (n && n.label) || "Next" };
      if (stage === "approval") target = canApprove ? { href: "#/decisions", label: "Open decisions" } : { href: "#/requisitions", label: "Back to requests" };
      else if (stage === "rfq" && !n?.screen) target = { href: "#/rfqs", label: "Open quotations" };
      else if (stage === "request" || stage === "shortage") target = { href: "#/requisitions", label: "Back to requests" };
      box.innerHTML = `<div class="callout callout-info" role="status"><i class="ti ti-arrow-right" aria-hidden="true"></i><div>
        <div class="callout-title">What happens next</div>
        <p class="u-mt-2 u-mb-2">${this.esc(message)}</p>
        <a class="btn btn-sm" href="${this.esc(target.href)}">${this.esc(target.label)}</a></div></div>`;
    } catch {
      box.innerHTML = "";
    }
  },

  backLink() {
    return Router.context?.menu ? "" : UI.backLink("#/requisitions", "Requests");
  },

  async render(container, params) {
    if (params && params.id === "new") return this.renderForm(container);
    if (params && params.id) return this.renderDetail(container, params.id);
    return this.renderList(container, Router.context?.workArea && Router.context.menu?.key === "purchasing-workbench", params);
  },

  /**
   * The list's saved views, one tab each, in the order the work comes: what waits for this person's decision first,
   * then their own requests, then the register as a whole. A view with no rows is left out (except "All" and the open
   * one), and the view the person last chose is remembered for their next visit.
   */
  VIEWS: [
    { key: "mine_open", label: "Mine – open", test: (r) => r.mine && !["cancelled", "rejected", "closed", "ordered"].includes(r.status) },
    {
      key: "needs_me", label: "Needs my decision", test: (r) => r.needs_me,
      emptyTitle: "Nothing is waiting for your decision",
    },
    {
      key: "mine", label: "My requests", test: (r) => r.mine,
      emptyTitle: "You have raised no request",
    },
    { key: "approved", label: "Approved", test: (r) => r.status === "approved" },
    { key: "waiting", label: "Waiting for approval", test: (r) => r.status === "pending" },
    { key: "all", label: "All", test: () => true },
  ],

  VIEW_KEY: "procureos_requests_view",

  savedView() {
    try { return localStorage.getItem(this.VIEW_KEY); } catch { return null; }
  },

  rememberView(key) {
    try { localStorage.setItem(this.VIEW_KEY, key); } catch { /* storage blocked; the tab still works */ }
  },

  async renderList(container, sourcing, params = {}) {
    this.sourcing = sourcing;
    this.tab = params.tab || (sourcing ? "approved" : this.savedView() || "mine_open");
    const canRun = Auth.can("replenishment.run");
    const canRaise = Auth.can("request.create");
    const material = Auth.can("request.view_own");
    container.innerHTML = `
      <div class="page-header page-header-row">
        <h1>${sourcing ? "Requisitions to Source" : "Purchase Requisitions"}</h1>
        <div class="page-actions">
          ${canRun ? '<button type="button" class="btn" id="replenishBtn">Check stock levels</button>' : ""}
          ${canRaise ? '<a class="btn btn-primary" id="newRequestBtn" href="#/requisitions/new">New request</a>' : ""}
        </div>
      </div>
      <div id="replenishPanel"></div>
      <div class="table-toolbar">
        <label class="table-search"><span class="sr-only">Search requests</span><input id="listSearch" type="search" placeholder="Search requests" value="${this.esc(params.search)}"></label>
        ${material ? '<button type="button" class="btn btn-sm" id="materialNeedsToggle" aria-expanded="false" aria-controls="myMaterialNeeds">My material needs</button>' : ""}
      </div>
      ${material ? `<section id="myMaterialNeeds" class="card u-mb-3" hidden>
        <div class="card-body" id="myMaterialNeedsContent">${UI.skeletonRows(2, "Loading material needs")}</div>
      </section>` : ""}
      <div id="reqTabs"></div>
      <div id="reqBulkNote" class="note-line" role="status"></div>
      <div id="tableWrap">${UI.skeletonRows(4, "Loading requests")}</div>
      <div id="reqPreview"></div>`;
    container.querySelector("#replenishBtn")?.addEventListener("click", () => this.previewReplenishment());
    const toggle = container.querySelector("#materialNeedsToggle");
    toggle?.addEventListener("click", () => {
      const panel = container.querySelector("#myMaterialNeeds");
      panel.hidden = !panel.hidden;
      toggle.setAttribute("aria-expanded", String(!panel.hidden));
    });
    UI.bindSearch(container.querySelector("#listSearch"), (query) => {
      Router.rememberFilters({ search: query || null });
      this.listTable?.search(query);
    });
    await Promise.all([this.loadMaterialNeeds(), this.loadList()]);
  },

  /** The read-only view of material requests raised from this person's own requisitions. */
  async loadMaterialNeeds() {
    const box = document.getElementById("myMaterialNeedsContent");
    if (!box) return;
    if (!Auth.can("request.view_own")) {
      // a section the role cannot use is not drawn
      const section = document.getElementById("myMaterialNeeds");
      if (section) section.hidden = true;
      return;
    }
    try {
      const data = await API.getJSON("/api/material-requests/mine");
      if (!box.isConnected) return;
      if (!data || !Array.isArray(data.requests)) throw new Error("Unexpected material needs response");
      const requests = data.requests;
      const toggle = document.getElementById("materialNeedsToggle");
      if (toggle) toggle.textContent = `My material needs (${requests.length})`;
      const checkLabels = {
        proposed: "Waiting for store check", confirmed: "Checked",
        corrected: "Corrected", superseded: "No current check",
      };
      box.innerHTML = UI.dataTable({
        label: "My material needs",
        columns: [{ key: "request", label: "Material request", width: 180 }, { key: "items", label: "Items" }, { key: "status", label: "Status", width: 175 }],
        rows: requests.map((r) => ({
          key: r.no,
          cells: {
            request: UI.tableText(r.no, "doc-no"),
            items: UI.tableText((r.lines || []).map((line) => `${line.item_name} (${line.item_code}) · ${formatQty(line.qty)} ${UI.unit(line.uom)}`).join(", ")),
            status: r.status === "cancelled" || r.status === "issued" ? statusBadge(r.status)
              : UI.statusChip(checkLabels[r.store_check_status] || "No current check", statusTone(r.store_check_status)),
          },
        })),
        empty: "No material needs",
      });
      UI.bindTable(box);
    } catch {
      if (!box.isConnected) return;
      box.innerHTML = `<p class="cell-muted u-m-0">Your material needs could not be loaded from the server. Reload to try again.</p>`;
    }
  },

  async loadList() {
    const wrap = document.getElementById("tableWrap");
    if (!wrap) return;
    try {
      const rows = await API.listRequisitions();
      if (!wrap.isConnected) return;
      this.rows = rows;
      this.drawList();
    } catch (error) {
      if (wrap.isConnected) wrap.innerHTML = error.status === 403
        ? UI.noAccess({ what: "requests", error })
        : UI.errorState({ title: "Requests could not load" });
    }
  },

  drawList() {
    const tabs = document.getElementById("reqTabs");
    const wrap = document.getElementById("tableWrap");
    if (!tabs || !wrap) return;
    const counts = Object.fromEntries(this.VIEWS.map((view) => [view.key, this.rows.filter(view.test).length]));
    const view = this.VIEWS.find((item) => item.key === this.tab) || this.VIEWS.at(-1);
    const pick = this.sourcing && Auth.can("rfq.create") ? "source"
      : view.key === "needs_me" && Auth.can("request.approve") ? "approve" : "";
    const rows = this.rows.filter(view.test);
    tabs.innerHTML = UI.filterChips({
      label: "Request views",
      items: this.VIEWS.filter(({ key }) => key === view.key || key === "all" || counts[key])
        .map(({ key, label }) => ({ key, label, count: counts[key], active: key === view.key })),
    });
    UI.bindFilterChips(tabs, (key) => {
      this.tab = key;
      if (!this.sourcing) this.rememberView(key);
      Router.rememberFilters({ tab: key });
      this.drawList();
      tabs.querySelector(`[data-filter-key="${key}"]`)?.focus();
    });
    const bulk = pick ? UI.bulkBar({ actions: `<button type="button" class="btn btn-sm" data-req-bulk>${pick === "source" ? "Source selected" : "Approve selected"}</button>` }) : "";
    const table = UI.dataTable({
      label: "Purchase requisitions", open: true, select: Boolean(pick), minWidth: 1030,
      columns: [
        { key: "request", label: "Request", width: 198 }, { key: "items", label: "Items" },
        { key: "amount", label: "Estimate", numeric: true, width: 130 },
        { key: "owner", label: "Owner", width: 170 }, { key: "status", label: "Status", width: 114 },
        { key: "next", label: "Next step", width: 172 }, { key: "need", label: "Needed by", width: 110 },
        { key: "actions", label: "", sort: false, width: 76 },
      ],
      rows: rows.map((r) => ({
        key: r.id,
        selectable: pick !== "source" || r.status === "approved",
        values: { amount: r.amount, need: r.need_by },
        cells: {
          request: UI.recordButton(r.id), items: UI.tableText(r.title),
          amount: UI.wholeMoney(r.amount),
          owner: UI.tableText(r.owner_name || r.requested_by || "—"),
          status: statusBadge(r.status),
          next: UI.tableText(r.priority === "urgent" ? `Urgent · ${this.nextStep(r)}` : this.nextStep(r)),
          need: UI.date(r.need_by),
          actions: `<button type="button" class="btn btn-sm" data-row-open>${r.mine && ["draft", "returned"].includes(r.status) ? "Resume" : "Track"}</button>`,
        },
      })),
      empty: view.emptyTitle || "No requests",
    });
    wrap.innerHTML = `<div>${bulk}${table}</div>${rows.length === 500 ? '<div class="card-foot cell-muted">First 500 records</div>' : ""}`;
    const button = wrap.querySelector("[data-req-bulk]");
    this.listTable = UI.bindTable(wrap.firstElementChild, {
      onOpen: (key, opener) => this.previewRequest(key, opener),
      onSelection: (keys) => {
        if (button) button.disabled = !keys.length;
      },
    });
    this.listTable.search(document.getElementById("listSearch")?.value || "");
    if (button) button.onclick = () => {
      const keys = this.listTable.selected();
      if (keys.length) UI.confirmInline(button, {
        question: `${pick === "source" ? "Source" : "Approve"} ${plural(keys.length, "request")}?`,
        onYes: () => this.actOnSelected(pick, keys),
      });
    };
  },

  nextStep(r) {
    return ({
      pending: r.waiting_for || "Approval", submitted: r.waiting_for || "Approval",
      draft: "Submit request", returned: "Revise request", approved: "Source items",
    })[r.status] || "—";
  },

  async previewRequest(key, opener) {
    const host = document.getElementById("reqPreview");
    if (!host || host.firstElementChild) return;
    const row = this.rows.find((r) => r.id === key);
    const href = `#/requisitions/${encodeURIComponent(key)}`;
    const table = this.listTable;
    table.select(key);
    const panel = UI.openPreview(host, {
      id: "requestPreviewPanel", title: row.title, number: key, href,
      status: statusBadge(row.status), body: UI.skeletonRows(3, "Loading request"),
    }, { opener, onClose: () => table.select(null) });
    const body = panel.querySelector(".suite-side-body");
    try {
      const r = await API.getRequisition(encodeURIComponent(key));
      if (!panel.isConnected) return;
      body.innerHTML = `${UI.facets(this.requestFacets(r))}${this.requestLines(r, false)}`;
      UI.bindTable(body);
    } catch (error) {
      if (panel.isConnected) body.innerHTML = error.status === 403
        ? UI.noAccess({ what: "this request", error }) : UI.errorState({ title: "Request could not load" });
    }
  },

  async actOnSelected(action, requests) {
    const note = document.getElementById("reqBulkNote");
    const refused = [];
    let completed = 0;
    if (action === "approve") {
      const res = await API.postJSON("/api/requisitions/bulk-approve", { requests });
      if (!res.ok) throw new Error(this.failWords(res, "Requests could not be approved."));
      completed = res.data.approved.length;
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
          if (res.ok) completed += 1;
          else refused.push(`${id} (${this.failWords(res, "Could not source")})`);
        } catch (error) {
          refused.push(`${id} (${error.message || "Could not source"})`);
        }
      }
    }
    if (!note.isConnected) return;
    await this.loadList();
    note.textContent = [`${completed} ${action === "approve" ? "approved" : "sourced"}`, ...refused].join(" · ");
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

  /** "40 on hand, 120 on order at Plant, Chakan: 10 may not be needed" under the quantity, before Save. */
  availability(row) {
    const box = row.querySelector(".req-avail");
    const item = row.querySelector(".req-item-code");
    const qty = Number(row.querySelector(".req-qty").value || 0);
    if (!box || !item) return;
    const line = item.value ? this.stock.get(item.value) : null;
    if (!line) {
      box.hidden = true;
      box.textContent = "";
      return;
    }
    const onHand = Number(line.on_hand || 0);
    const onOrder = Number(line.on_order || 0);
    const covered = qty > 0 && qty <= onHand + onOrder;
    box.innerHTML = `${this.esc(formatQty(line.on_hand))} on hand · ${this.esc(formatQty(line.on_order))} on order · ${this.esc(this.stockPlace)}${covered ? " · <strong>Review quantity</strong>" : ""}`;
    box.classList.toggle("u-warning", covered);
    box.hidden = false;
  },

  async renderForm(container) {
    const head = `<div class="page-header">${this.backLink()}<h1>New Requisition</h1></div>`;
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
    await this.loadStock(form.location || (this.formLocations[0] || {}).code);
    if (!pending.isConnected) return;
    const itemName = (item) => `${item.name} (${item.code})`;
    const items = new Map(form.items.map((item) => [itemName(item), item]));
    const options = () => form.items.map((item) => {
      const stock = this.stock.get(item.code);
      return `<option value="${this.esc(itemName(item))}" label="${this.esc([UI.unit(item.uom), stock && `${formatQty(stock.on_hand)} on hand`].filter(Boolean).join(" · "))}"></option>`;
    }).join("");
    const canAllocate = Auth.can("request.allocate");
    const row = () => `<div class="req-line u-mb-3">
        <div class="form-grid" style="grid-template-columns:repeat(auto-fit,minmax(min(100%,130px),1fr));">
          <label>Item<input class="req-item" list="reqItems" autocomplete="off" placeholder="Search items"><input type="hidden" class="req-item-code"></label>
          <label>Quantity<input class="req-qty" type="number" min="0" step="any" placeholder="Quantity"></label>
          <label>Unit<span class="req-uom cell-muted">\u2014</span></label>
          <button type="button" class="btn btn-ghost btn-sm req-remove" title="Remove this line" aria-label="Remove this line"><i class="ti ti-x" aria-hidden="true"></i></button>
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
        <div class="card-body">
          <datalist id="reqItems">${options()}</datalist>
          ${UI.formSection("Items", `<div id="reqLines">${row()}</div>
            <button type="button" class="btn btn-sm" id="addLine">Add item</button>`)}
          ${UI.formSection("Delivery", `<div class="form-grid">
            ${UI.filterDateField({ label: "Needed by", name: "need_by", value: form.need_by })}
            <label>Deliver to<select id="reqLoc">${form.locations.length > 1 && !form.location ? '<option value="">Choose…</option>' : ""}${form.locations.map((l) => `<option value="${this.esc(l.code)}"${l.code === form.location ? " selected" : ""}>${this.esc(l.name)}</option>`).join("")}</select></label>
            <label>Cost centre<select id="reqCostCentre">${this.costCentreOptions(form.location)}</select></label>
            <label>Reason (optional)<textarea id="reqWhy" rows="2"></textarea></label>
          </div>`)}
          ${UI.formActions({
            primary: maySubmit ? '<button type="submit" class="btn btn-primary" id="reqSubmit">Submit request</button>' : '<button type="submit" class="btn btn-primary" id="reqSave">Save draft</button>',
            secondary: `<a class="btn" href="#/requisitions">Cancel</a>${maySubmit ? '<button type="button" class="btn" id="reqSave">Save draft</button>' : ""}`,
          })}
          <div class="note-line" id="reqNote" role="status"></div>
        </div>
      </form>`;
    const entry = container.querySelector("#requestEntry");
    const need = entry.elements.need_by;
    const location = entry.querySelector("#reqLoc");
    const centre = entry.querySelector("#reqCostCentre");
    const reason = entry.querySelector("#reqWhy");
    const note = entry.querySelector("#reqNote");
    const { tenant, user_id: user } = Auth.me || {};
    const draftKey = tenant && user != null ? `procureos.requestDraft:${tenant}:${user}` : "";
    const lines = entry.querySelector("#reqLines");
    const wire = (el) => {
      const item = el.querySelector(".req-item");
      const split = el.querySelector(".req-allocation");
      const setItem = () => {
        const choice = items.get(item.value);
        const code = el.querySelector(".req-item-code");
        const changed = code.value !== (choice?.code || "");
        code.value = choice?.code || "";
        const uom = UI.unit(choice?.uom);

        el.querySelector(".req-uom").textContent = uom || "\u2014";
        if (split) {
          split.hidden = !choice?.direct_purchase;
          if (changed) {
            split.open = false;
            split.querySelector(".req-parts").replaceChildren();
          }
        }
        this.availability(el);
      };
      item.oninput = () => { setItem(); if (items.has(item.value)) UI.fieldError(item); };
      item.onblur = () => UI.fieldError(item, item.value && !items.has(item.value) ? "Choose an item from the list." : "");
      el.querySelector(".req-qty").oninput = () => this.availability(el);
      el.querySelector(".req-remove").onclick = () => { if (lines.children.length > 1) { el.remove(); autosave(); } };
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
    window.addEventListener("hashchange", () => leaving.abort(), { once: true, signal: leaving.signal });
    window.addEventListener("beforeunload", (event) => {
      if (!entry.isConnected || !dirty) return;
      event.preventDefault();
      event.returnValue = "";
    }, { signal: leaving.signal });
    const autosave = () => {
      dirty = true;
      if (!draftKey || !entry.isConnected) return;
      try { sessionStorage.setItem(draftKey, JSON.stringify({
        need: need.value, location: location.value, centre: centre.value, reason: reason.value, lines: readLines(),
      })); } catch { /* Storage may be disabled. */ }
    };
    const addLine = () => {
      lines.insertAdjacentHTML("beforeend", row());
      const line = lines.lastElementChild;
      wire(line);
      return line;
    };
    wire(lines.firstElementChild);
    let draft = null;
    try { draft = draftKey && JSON.parse(sessionStorage.getItem(draftKey)); } catch { /* Start with the form defaults. */ }
    const refreshStock = async () => {
      await this.loadStock(location.value);
      if (!entry.isConnected) return;
      entry.querySelector("#reqItems").innerHTML = options();
      lines.querySelectorAll(".req-line").forEach((line) => this.availability(line));
    };
    if (draft?.lines?.length) {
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
      refreshStock();
    }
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
        const res = await API.postJSON("/api/requisitions", {
          lines: requestLines, need_by: date, location: location.value || null,
          reason: reason.value, cost_centre: centre.value || null,
        });
        if (res.ok) {
          // keep every number the save made: a stocked need can make a material request but no purchase request
          const requests = res.data.request_nos || (res.data.id ? [res.data.id] : []);
          const material = res.data.material_request_nos || [];
          const saved = [
            requests.length ? `${plural(requests.length, "request")} ${requests.join(", ")}` : "",
            material.length ? `${plural(material.length, "material request")} ${material.join(", ")}` : "",
          ].filter(Boolean).join("; ");
          dirty = false;
          try { if (draftKey) sessionStorage.removeItem(draftKey); } catch { /* Storage may be disabled. */ }
          const failures = [];
          if (submit) {
            for (const id of requests) {
              const path = encodeURIComponent(id);
              try {
                const draft = await API.getRequisition(path);
                if (!["draft", "returned"].includes(draft.status)) continue;
                if (!draft.approval?.can_submit) {
                  failures.push(`${id} needs review`);
                  continue;
                }
                const result = await API.postJSON(`/api/requisitions/${path}/submit`, {});
                if (!result.ok) failures.push(`${id}: ${this.failWords(result, "Review before submitting.")}`);
              } catch {
                failures.push(`${id} could not be submitted`);
              }
            }
          }
          if (!entry.isConnected) return;
          const words = failures.length ? `Saved ${saved}. ${failures.join(" · ")}` : `${submit && requests.length ? "Submitted" : "Saved"} ${saved}.`;
          UI.toast(words, failures.length ? "warning" : "success");
          // the store check lives on Material requests, which only the store may open; everyone else follows their request
          const canManage = Auth.can("material.manage");
          window.location.hash = canManage && material.length && !failures.length
            ? "#/material-requests"
            : (requests.length ? `#/requisitions/${encodeURIComponent(requests[0])}` : "#/requisitions");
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
    if (!s) return `<span class="cell-muted">\u2014</span>`;
    const waiting = s.agreement === "pending" ? `<div>${UI.pill("purchase manager to agree", "waiting")}</div>` : "";
    const route = s.route ? `<div class="cell-muted">${s.method === "rfq" ? "" : `${this.esc(this.ROUTE_LABEL[s.route] || s.route)} · `}${this.esc(ruleName(s.rule))}${s.min_quotes ? ` · ${plural(s.min_quotes, "quote")}` : ""}</div>` : "";
    const reason = Why.route({ rule: s.rule, reason: s.reason, checks: s.checks, minQuotes: s.min_quotes });
    if (s.method === "contract") return `${UI.pill("Contract", "done")}${waiting}${reason}${route}`;
    if (s.method === "direct") return `${UI.pill(this.ROUTE_LABEL[s.route] || "Direct buy", "done")}${waiting}${reason}${route}`;
    // a regional contract price skipped because the goods go elsewhere (D44) is said in words, not hidden in the details
    const here = /No contract here: [^;]*/.exec(s.reason || "");
    const scoped = here ? `<div class="cell-muted">${this.esc(here[0].replace("No contract here", "no contract here"))}</div>` : "";
    if (s.method === "rfq") return `${UI.pill("quotes", "waiting")}${reason}${scoped}${route}`;
    return `${UI.pill("Buyer to choose", "waiting")}${reason}${route}`;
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

  /** The facts the approval was decided on: the chain, the rule version, and the one decision bar. */
  approvalCard(r) {
    const a = r.approval || {};
    const steps = a.steps || [];
    const trail = UI.approvalSteps(steps, this.STEP_LABEL);
    const pending = steps.find((step) => step.status === "pending");
    const rule = Why.approval(pending?.rule_code ? pending : a, { who: pending?.stand_in || pending?.name || r.approved_by });
    const decision = a.decision
      ? this.esc(String(a.decision).replace(/ under rule [A-Za-z0-9-]+ v\d+/, ""))
      : "Not submitted yet.";
    const may = this.actions(r);
    const note = may.decide
      ? "This request is on your desk. A refusal or a return needs a reason; approving less sends the smaller quantity back through the flow."
      : this.noActionNote(r);
    const buttons = may.decide
      ? [
          `<button type="button" class="btn btn-primary" id="approveBtn"><i class="ti ti-check" aria-hidden="true"></i>Approve</button>`,
          `<button type="button" class="btn" id="lowerBtn" title="Approve a smaller quantity"><i class="ti ti-adjustments" aria-hidden="true"></i>Approve less…</button>`,
          `<button type="button" class="btn" id="returnBtn"><i class="ti ti-arrow-back-up" aria-hidden="true"></i>Return for changes</button>`,
          `<button type="button" class="btn btn-danger" id="rejectBtn"><i class="ti ti-x" aria-hidden="true"></i>Reject</button>`,
        ].join("")
      : "";
    const lower = may.decide ? `<div id="lowerBox" class="u-mt-3" hidden>
      <p class="cell-muted u-mt-0 u-mb-2">Approve less than was asked. A quantity can go down, not up. A reason is needed.</p>
      ${(r.lines || []).filter((l) => l.status !== "cancelled").map((l) => `<div class="u-row-between u-mb-2">
        <span>${this.esc(l.name)}</span>
        <span class="u-row"><label class="sr-only" for="lowerQty-${this.esc(l.line_no)}">Quantity of ${this.esc(l.name)}</label>
        <input id="lowerQty-${this.esc(l.line_no)}" type="number" class="lowerQty u-w-input-sm" data-line="${this.esc(l.line_no)}" min="0.0001" max="${this.esc(l.qty)}" step="any" value="${this.esc(formatQty(l.qty))}">
        <span class="cell-muted">${this.esc(UI.unit(l.uom))} of ${this.esc(formatQty(l.qty))}</span></span></div>`).join("")}
      <div class="field"><label for="lowerReason">Reason (required)</label>
      <textarea id="lowerReason" rows="2" placeholder="Why less is approved"></textarea></div>
      <button type="button" class="btn btn-primary btn-sm" id="lowerOk">Approve with these quantities</button>
    </div>` : "";
    return UI.card({
      title: "Approval",
      sub: decision,
      body: `${trail}${rule}${UI.decisionBar({ note, actions: buttons, label: "Your decision on this request" })}${lower}`,
    });
  },

  /**
   * Budget as the server worked it out: the budget, what was used before this request, what it asks, and the share used
   * with it. Every figure is the server's; what is left after is not sent, so it is not shown.
   */
  budgetCards(r) {
    const budgets = ((r.approval || {}).budget || []).filter((b) => b.status !== "unchecked");
    return this.budgetSummary(r) + budgets.map((b) => {
      const tone = b.status === "over" ? "danger" : b.status === "warn" ? "warning" : "";
      const facts = [
        ["Budget", UI.money(b.budget, true)],
        ["Used before this request", UI.money(b.committed, true)],
        ["Of which", b.held_by_requests !== undefined ? `${UI.money(b.held_by_requests, true)} held by requests · ${UI.money(b.held_by_orders, true)} by orders · ${UI.money(b.spent, true)} spent` : ""],
        ["Charged to this budget", UI.money(b.requested, true)],
      ];
      const state = b.status === "over" ? UI.pill(`Over by ${UI.money(b.over_by, true)}`, "blocked") : b.status === "warn" ? UI.pill("Nearly used up", "waiting") : "";
      const used = b.used_pct === null || b.used_pct === undefined ? "" : UI.meter({ label: "Used with this request", value: Number(b.used_pct), max: 100, text: `${b.used_pct}% used`, tone });
      return UI.card({
        title: `Budget account ${this.esc(b.gl_code)}${b.holder ? ` of ${this.esc(b.holder)}` : ""}`,
        sub: this.esc([b.period, b.covers].filter(Boolean).join(" · ")),
        actions: state,
        body: `${used}${UI.facts(facts)}`,
      });
    }).join("");
  },

  budgetSummary(r) {
    const outside = r.approval?.budget_outside;
    if (!outside) return "";
    const lines = new Map((r.lines || []).map((line) => [line.line_no, line.name]));
    const shown = outside.map((part) => {
      const item = lines.get(part.line_no) || `Line ${part.line_no}`;
      const name = part.part ? `${item} (part ${part.part})` : item;
      return `<li>${this.esc(name)} · ${this.esc(UI.money(part.amount, true))} · ${this.esc(part.reason)}</li>`;
    }).join("");
    return UI.card({
      title: "Budget coverage",
      body: UI.facts([["This request", UI.money(r.amount, true)]])
        + (shown ? `<p class="u-mb-2">Outside the budget</p><ul>${shown}</ul>` : ""),
    });
  },

  /** The approver's tab: the decision first; beside it why it is needed and the budget it is checked against. */
  approvalTab(r) {
    const budget = this.budgetCards(r) || UI.card({ title: "Budget", body: `<p class="cell-muted u-m-0">No budget account was checked for this request.</p>` });
    return `<div class="doc-layout"><div class="doc-main">${this.approvalCard(r)}</div>
      <div class="doc-side u-stack">${this.whyCard(r)}${budget}</div></div>`;
  },

  /** Why the person has no decision to make here, in the server's own flags and words. */
  actions(r) {
    const a = r.approval || {};
    return { decide: !!a.can_act };
  },

  noActionNote(r) {
    const a = r.approval || {};
    const status = String(r.status || "").toLowerCase();
    if (["pending", "submitted"].includes(status)) {
      return a.waiting_for || r.waiting_for
        ? `Waiting for ${this.esc(a.waiting_for || r.waiting_for)} to approve it. You have no decision to make while it waits.`
        : "Waiting for an approver. You have no decision to make while it waits.";
    }
    if (["draft", "returned"].includes(status) && a.can_submit) return "A draft. Submitting it sends it to the approver the rule names; nothing goes to a supplier yet.";
    if (["draft", "returned"].includes(status) && !a.can_submit) return "This request is still its requester's to submit. Your role can read it, but not send it for approval.";
    if (status === "approved" && a.can_source) return "Approved. Use Find suppliers above to ask suppliers for prices, or read the lines as they stand.";
    if (status === "approved" && !a.can_source) return "Approved: a buyer finds the price next. Your role has nothing to decide here.";
    if (["rejected", "cancelled"].includes(status)) return "This request has ended; nothing more can be decided on it.";
    return "Your role has no action on this request now.";
  },

  boughtFor(sources) {
    // a combined line: what it buys for each production order and for stock
    if (!sources || !sources.length) return "";
    const part = (x) => x.stock
      ? `stock ${this.esc(formatQty(x.qty))} ${this.esc(UI.unit(x.uom))}`
      : `<a href="#/material-requests">${this.esc(x.order_no)}</a> ${this.esc(formatQty(x.qty))} ${this.esc(UI.unit(x.uom))}${x.cancelled ? " (cancelled)" : ""}`;
    return `<div class="bought-for cell-muted">For ${sources.map(part).join(" · ")}</div>`;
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

  // Forward buying (task 13.5): buy more now while the price is low. The figures are the engine's; people decide.
  forwardBuyPanel(r) {
    const of = r.forward_buy_of;
    if (of) {
      return `<p class="cell-muted u-mt-0 u-mb-3">Forward buy FB-${this.esc(of.id)} for <a href="#/requisitions/${this.esc(of.anchor_request_no)}">${this.esc(of.anchor_request_no)}</a>, approved by ${this.esc(of.approved_by)}</p>`;
    }
    const f = r.forward_buy;
    if (!f) return "";
    const b = f.benchmark || {};
    const unit = UI.unit(f.uom);
    const state = {
      accepted: `Waiting for ${this.esc(f.approver || "the approver")}`,
      approved: `Approved: <a href="#/requisitions/${this.esc(f.new_request_no)}">${this.esc(f.new_request_no)}</a> for ${this.esc(formatQty(f.accepted_qty))} ${this.esc(unit)}`,
      rejected: `Rejected: ${this.esc(f.decision_reason || "")}`,
      declined: `Declined: ${this.esc(f.decision_reason || "")}`,
      superseded: "Replaced by a newer recommendation",
      lapsed: `No longer recommended (${this.esc(f.lapse_reason || "")})`,
    }[f.status];
    // the buyer's choice and the approver's choice each have their own reason box, so no two fields share an id
    const decide = f.can_decide
      ? `<div class="u-row u-mt-3">
          <label class="field u-mb-0">How much to buy now (${this.esc(unit)})
            <input id="fwdQty" class="u-w-input-sm" type="number" min="1" step="1" max="${this.esc(formatQty(f.qty))}" value="${this.esc(formatQty(f.qty))}"></label>
          <label class="field u-mb-0">Reason (required)
            <input id="fwdReason" class="u-w-input-lg" placeholder="Why the extra quantity is worth holding"></label>
          <button type="button" class="btn btn-sm" id="fwdAccept">Accept</button>
          <button type="button" class="btn btn-sm" id="fwdReject">Reject</button>
        </div>`
      : "";
    const approve = f.can_approve
      ? `<div class="u-row u-mt-3">
          <label class="field u-mb-0">Note, or the reason to decline
            <input id="fwdApproveNote" class="u-w-input-lg" placeholder="What the approver should know"></label>
          <button type="button" class="btn btn-sm" id="fwdApprove">Approve the extra quantity</button>
          <button type="button" class="btn btn-sm" id="fwdDecline">Decline</button>
        </div>`
      : "";
    return UI.card({
      title: "Buy More Now While the Price Is Low",
      body: `${Why.render({ title: "Forward buy", reasons: [
          f.net_saving ? `Net saving ${UI.money(f.net_saving, true)}` : "",
          f.trend_points ? `Price trend from ${plural(f.trend_points, "month")}` : "",
        ], rule: ruleName(f.rule), note: f.explanation })}
        <div class="table-wrap"><table class="data-table"><thead><tr><th>Month</th><th class="num">Expected price</th><th class="num">Quantity</th><th class="num">Net saving per unit</th></tr></thead><tbody>
          ${(f.months || []).map((m) => `<tr><td>${this.esc(UI.month(m.month))}</td><td class="num">${UI.money(m.expected_price, true)}</td><td class="num">${this.esc(formatQty(m.qty))} ${this.esc(UI.unit(f.base_uom || unit))}</td><td class="num">${UI.money(m.net_per_unit, true)}</td></tr>`).join("")}
        </tbody></table></div>
        <p class="u-mt-2 u-mb-0">Gross ${UI.money(f.gross_saving, true)} · holding ${UI.money(f.holding_cost, true)} · <strong>net ${UI.money(f.net_saving, true)}</strong></p>
        <p class="cell-muted u-mt-2 u-mb-0">Evidence: ${this.esc(b.source_name || "")} ${UI.money(b.price, true)} a ${this.esc(UI.unit(b.uom))} on ${UI.date(b.effective_date)}, verified by ${this.esc(b.verified_by || "")}; trend from ${plural(f.trend_points, "month")} · ${this.esc(ruleName(f.rule))}</p>
        ${state ? `<p class="u-mt-2 u-mb-0"><strong>${state}</strong></p>` : ""}
        ${decide}${approve}
        <p id="fwdNote" class="note-line" role="status"></p>`,
      id: "fwdPanel",
    });
  },

  // Block 6 (D40): a contract fits but the market is lower; the buyer chooses path A or B
  pathCell(l) {
    const rec = l.path_recommendation;
    if (l.path_case !== "waiting" || !rec) return "";
    const f = rec.figures || {};
    const words = Why.render({ title: "Contract or quotations", reasons: [
      f.market ? `Market ${UI.money(f.market, true)}` : "",
      f.contract_price ? `Contract ${UI.money(f.contract_price, true)}` : "",
    ], note: rec.ai_note || rec.summary });
    const can = Auth.can("rfq.create");
    return UI.card({
      title: `${this.esc(l.name)}: contract or quotations`,
      body: `${words}
        ${can ? `<div class="u-row u-mt-2">
          <label class="field u-mb-0">Reason (needed for A)
            <input type="text" class="pathReason u-w-input-lg" data-line="${this.esc(l.line_no)}" placeholder="Why the contract price is still right"></label>
          <button type="button" class="btn btn-sm pathPick" data-line="${this.esc(l.line_no)}" data-path="A">Buy on the contract (A)</button>
          <button type="button" class="btn btn-sm pathPick" data-line="${this.esc(l.line_no)}" data-path="B">Ask for quotes (B)</button>
        </div><p class="pathNote note-line" data-line="${this.esc(l.line_no)}" role="status"></p>` : ""}`,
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

  wirePath(r) {
    document.querySelectorAll(".pathPick").forEach((btn) => btn.addEventListener("click", async () => {
      const line = btn.dataset.line;
      const reason = (document.querySelector(`.pathReason[data-line="${line}"]`) || {}).value || "";
      const note = document.querySelector(`.pathNote[data-line="${line}"]`);
      const res = await this.send(btn, `/api/requests/${encodeURIComponent(r.id)}/lines/${line}/path`, { path: btn.dataset.path, reason }, note, "That choice was not saved.");
      if (res.ok) this.renderDetail(document.getElementById("appContent"), r.id);
    }));
  },

  wireForwardBuy(r) {
    const f = r.forward_buy;
    if (!f) return;
    const go = async (btn, verb, body) => {
      const res = await this.send(btn, `/api/forward-buys/${encodeURIComponent(f.id)}/${verb}`, body, document.getElementById("fwdNote"), "That did not go through.");
      if (res.ok) this.renderDetail(document.getElementById("appContent"), r.id);
    };
    const value = (id) => (document.getElementById(id) || {}).value || "";
    const on = (id, fn) => { const el = document.getElementById(id); if (el) el.addEventListener("click", () => fn(el)); };
    on("fwdAccept", (b) => go(b, "accept", { qty: value("fwdQty"), reason: value("fwdReason") }));
    on("fwdReject", (b) => go(b, "reject", { reason: value("fwdReason") }));
    on("fwdApprove", (b) => go(b, "approve", { note: value("fwdApproveNote") }));
    on("fwdDecline", (b) => go(b, "decline", { reason: value("fwdApproveNote") }));
  },

  /** The reason box's words for each action that needs one: the button, the hint, and the button's tone. */
  REASON_WORDS: {
    reject: ["Reject the request", "Why you are refusing it", "btn-danger"],
    return: ["Return for changes", "What the requester should change", "btn-primary"],
    cancel: ["Cancel the request", "Why it is no longer needed", "btn-danger"],
    submit: ["Submit it anyway", "Why this is not a repeat of the other request", "btn-primary"],
  },

  /** Opens the reason box for `verb`, saying what is being decided and how much. */
  askReason(verb) {
    const r = this.currentRequest || {};
    const [label, hint, tone] = this.REASON_WORDS[verb] || this.REASON_WORDS.reject;
    this.pendingVerb = verb;
    const box = document.getElementById("reasonBox");
    if (!box) return;
    box.hidden = false;
    document.getElementById("reasonWhat").textContent = `${label}: ${r.id}, ${UI.money(r.amount, true)} estimated.`;
    const ok = document.getElementById("reasonOk");
    ok.textContent = label;
    ok.className = `btn btn-sm ${tone}`;
    const text = document.getElementById("reasonText");
    text.placeholder = hint;
    text.focus();
  },

  wireApproval(r) {
    const note = () => document.getElementById("actionNote");
    const act = async (verb, body, btn) => {
      const res = await this.send(btn, `/api/requisitions/${encodeURIComponent(r.id)}/${verb}`, body, note(), "That did not go through.");
      if (res.ok) {
        await this.renderDetail(document.getElementById("appContent"), r.id);
        // submitting, approving and the rest each change who the request waits on: say it in words
        if (["submit", "approve", "withdraw", "return", "reject"].includes(verb)) {
          this.showNext(document.getElementById("reqNext"));
        }
        return;
      }
      if (verb === "submit" && String(res.data.detail || "").includes("looks like a repeat")) {
        this.askReason("submit");  // go ahead only with a reason, which is kept with the request
      }
    };
    const on = (id, fn) => { const el = document.getElementById(id); if (el) el.addEventListener("click", () => fn(el)); };
    on("submitBtn", (b) => act("submit", {}, b));
    on("sourceBtn", (b) => act("source", {}, b));
    on("approveBtn", (b) => UI.confirmInline(b, {
      question: `Approve ${r.id} for ${UI.money(r.amount, true)}?`,
      onYes: () => act("approve", {}, b),
    }));
    on("lowerBtn", () => { const box = document.getElementById("lowerBox"); if (box) box.hidden = !box.hidden; });
    on("lowerOk", (b) => {
      const quantities = {};
      document.querySelectorAll(".lowerQty").forEach((el) => { if (el.value !== "" && Number(el.value) !== Number(el.max)) quantities[el.dataset.line] = el.value; });
      act("approve", { quantities, comment: document.getElementById("lowerReason").value }, b);
    });
    on("remindBtn", async (b) => {
      const res = await this.send(b, `/api/requisitions/${encodeURIComponent(r.id)}/remind-approver`, {}, note(), "The reminder was not sent.");
      const n = note();
      if (n) n.classList.toggle("u-muted", res.ok);
      if (res.ok && n) n.textContent = `${res.data.reminded} has been reminded.`;
    });
    on("returnBtn", () => this.askReason("return"));
    on("rejectBtn", () => this.askReason("reject"));
    on("withdrawBtn", (b) => act("withdraw", {}, b));
    on("cancelReqBtn", () => this.askReason("cancel"));
    on("copyBtn", async (b) => {
      const res = await this.send(b, `/api/requisitions/${encodeURIComponent(r.id)}/copy`, {}, note(), "The request could not be copied.");
      if (res.ok) window.location.hash = `#/requisitions/${encodeURIComponent(res.data.id)}`;
    });
    on("reasonCancel", () => { document.getElementById("reasonBox").hidden = true; });
    on("reasonOk", (b) => act(this.pendingVerb, this.pendingVerb === "submit"
      ? { override_reason: document.getElementById("reasonText").value }
      : { reason: document.getElementById("reasonText").value }, b));
  },

  requestFacets(r) {
    const place = r.ship_to_name || (this.placeNames || {})[r.ship_to];
    const next = r.purchase_order?.id ? "Track order" : this.nextStep(r);
    return [
      ["Owner", this.esc(r.owner_name || r.requested_by || "—")],
      ["Next step", this.esc(next)],
      ["Estimate", UI.money(r.amount, true)],
      ["Needed by", UI.date(r.need_by)],
      ["Deliver to", this.esc(place || "—")],
      ["Requested by", r.owner_name && r.owner_name !== r.requested_by ? this.esc(r.requested_by) : ""],
    ];
  },

  detailHeader(r) {
    const a = r.approval || {};
    const primary = a.can_submit
      ? '<button type="button" class="btn btn-primary" id="submitBtn">Submit for approval</button>'
      : a.can_source ? '<button type="button" class="btn btn-primary" id="sourceBtn">Find suppliers</button>' : "";
    const secondary = [
      a.can_withdraw ? '<button type="button" class="btn btn-sm" id="withdrawBtn">Withdraw</button>' : "",
      a.can_cancel ? '<button type="button" class="btn btn-sm" id="cancelReqBtn">Cancel request</button>' : "",
      a.can_remind ? '<button type="button" class="btn btn-sm" id="remindBtn">Remind approver</button>' : "",
      a.can_copy ? '<button type="button" class="btn btn-sm" id="copyBtn">Copy request</button>' : "",
    ].filter(Boolean);
    const more = secondary.length ? `<details class="suite-overflow"><summary class="btn btn-sm">More actions</summary>
      <div class="suite-overflow-body">${secondary.join("")}</div></details>` : "";
    return this.backLink() + UI.objectHeader({
      title: r.title, number: r.id, status: statusBadge(r.status), facets: this.requestFacets(r), actions: `${more}${primary}`,
    });
  },

  costCentreText(code, name) {
    if (!code) return name ? this.esc(name) : "Unassigned";
    const label = name || this.formCostCentres?.find((row) => row.code === code)?.name;
    return `${label ? `${this.esc(label)} ` : ""}<span class="doc-no cell-muted">${this.esc(code)}</span>`;
  },

  requestLines(r, evidence = true) {
    return UI.dataTable({
      label: "Request lines",
      columns: [
        { key: "item", label: "Item" }, { key: "qty", label: "Quantity", numeric: true, width: evidence ? 105 : undefined },
        { key: "estimate", label: "Estimate", numeric: true, width: evidence ? 120 : undefined },
        { key: "status", label: "Status", width: evidence ? 155 : undefined },
        ...(evidence ? [{ key: "related", label: "Order or RFQ", width: 185 }, { key: "actions", label: "", sort: false, width: 120 }] : []),
      ],
      rows: (r.lines || []).map((l, index) => {
        const s = l.source || {};
        const ref = s.po_no || s.rfq_no;
        const details = evidence ? [
          this.sourceCell(l.source), ...(l.need_why || []).map((check) => Why.need(check)),
          UI.facts([
            ["Unit estimate", UI.money(l.est_price, true)], ["Estimate source", this.esc(l.est_source)],
            ["Cost centre", this.costCentreText(l.cost_centre_code, l.cost_centre_name)], ["Needed by", l.need_by !== r.need_by && l.need_by ? UI.date(l.need_by) : ""],
            ["Allocation", (l.allocations || []).map((part) => `${this.costCentreText(part.cost_centre_code, part.cost_centre_name || part.name)} · ${UI.money(part.amount, true)}`).join("<br>")],
            ["Reason", this.esc(l.reason)],
          ]),
          this.boughtFor(l.bought_for),
        ].join("") : "";
        const price = evidence && l.item_code ? `<a href="#" class="price-view" data-item="${this.esc(l.item_code)}" data-loc="${this.esc(l.delivery_location || r.ship_to || "")}">Prices</a>` : "";
        const estimate = l.value ?? l.est_price;
        const related = ref ? `<a class="doc-no" href="#/${s.po_no ? "purchase-orders" : "rfqs"}/${encodeURIComponent(ref)}">${this.esc(ref)}</a>` : "";
        return {
          key: l.line_no ?? index,
          values: { qty: l.qty, estimate },
          cells: {
            item: `<span title="${this.esc(l.name)}">${this.esc(l.name || "Item")}</span>${l.item_code ? `<div class="doc-no cell-muted">${this.esc(l.item_code)}</div>` : ""}`,
            qty: `${this.esc(formatQty(l.qty))} <span class="cell-muted">${this.esc(UI.unit(l.uom))}</span>`,
            estimate: UI.money(estimate, true),
            status: `${this.standCell(l, r)}${!evidence && related ? `<div>${related}</div>` : ""}`,
            related: related || "—",
            actions: `<span class="u-row">${price}${UI.whyDrawer(details)}</span>`,
          },
        };
      }),
      empty: "No request lines",
    });
  },

  linesTab(r) {
    return `<div class="u-stack">
      ${UI.card({
        title: "Requested items", sub: plural((r.lines || []).length, "line"),
        body: `<div id="reqLineTable">${this.requestLines(r)}</div>`,
      })}
      ${this.forwardBuyPanel(r)}${this.pathCards(r)}<div id="priceViewBox"></div>
    </div>`;
  },

  /** Why it is needed: the person's own words, the check's notes apart from them, and the order it made. */
  whyCard(r) {
    const why = this.splitReason(r.description);
    return UI.card({
      title: "Why It Is Needed",
      body: `<p class="u-muted u-mt-0 u-mb-3">${this.esc(why.spoken) || "No reason was given."}</p>
        ${why.notes.length ? UI.callout("warning", "A note from the check, not part of the reason",
          why.notes.map((note) => `<p class="u-mt-2 u-mb-0">${this.esc(note)}</p>`).join("")) : ""}
        ${r.purchase_order
          ? `<p class="u-muted u-mb-0">Purchase order: <a href="#/purchase-orders/${this.esc(r.purchase_order.id)}">${this.esc(r.purchase_order.id)}</a> ${statusBadge(r.purchase_order.status)}</p>`
          : ""}`,
    });
  },

  /** What happened: the audit trail for a person with audit.view, and the records this request has made. */
  historyTab(r) {
    const events = [];
    if (r.created_at) events.push({ at: r.created_at, what: `Raised by ${this.esc(r.requested_by)}` });
    ((r.approval || {}).steps || []).forEach((s) => {
      if (!s.acted_at || !s.name) return;
      const word = (this.STEP_LABEL[s.status] || s.status || "").toLowerCase();
      events.push({ at: s.acted_at, what: `${this.esc(word)} by ${this.esc(s.name)}${s.comment ? ` — “${this.esc(s.comment)}”` : ""}` });
    });
    (r.lines || []).forEach((l) => {
      const s = l.source || {};
      if (s.rfq_no) events.push({ what: `Quotation request <a href="#/rfqs/${this.esc(s.rfq_no)}">${this.esc(s.rfq_no)}</a> opened for ${this.esc(l.name)}` });
    });
    if (r.purchase_order) events.push({ what: `Purchase order <a href="#/purchase-orders/${this.esc(r.purchase_order.id)}">${this.esc(r.purchase_order.id)}</a> ${this.esc(r.purchase_order.status)}` });
    const trail = events.length
      ? `<ol class="trace-list">${events.sort((x, y) => (y.at || "").localeCompare(x.at || "")).map((e) => `<li class="trace-entry is-done"><span class="trace-dot" aria-hidden="true"></span>
          <div class="trace-body"><div class="trace-who">${e.what}</div>${e.at ? `<div class="trace-when">${UI.date(e.at)}</div>` : ""}</div></li>`).join("")}</ol>`
      : UI.emptyState({ title: "Nothing has happened yet", text: "The request's steps appear here as it is submitted, approved, quoted and ordered.", compact: true });
    return `${UI.card({ title: "History", body: trail })}
      <div data-autopilot-activity></div>
      <div id="reqAudit" class="u-mt-3">${Auth.can("audit.view") ? UI.loadingState(2, "Loading the audit trail…") : ""}</div>`;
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

  /** Place names for the header, read once; a person who may not read the places list sees the code instead. */
  async loadPlaceNames() {
    if (this.placeNames) return;
    try {
      const rows = await API.getJSON("/api/masters/locations");
      this.placeNames = Object.fromEntries((rows || []).map((l) => [l.code, l.name]));
    } catch {
      this.placeNames = {};
    }
  },

  /** True when the person has opened another page or another request since this one was asked for. */
  leftRequest(id, seq) {
    const active = Router.resolve(window.location.hash);
    return (seq !== undefined && seq !== this.drawSeq) || active.route !== "requisitions" || active.id !== id;
  },

  async renderDetail(container, id) {
    if (this.leftRequest(id)) return; // an action that finishes after the person went elsewhere draws nothing
    // an action re-renders this page: stay on the tab the person was reading
    const activeTab = document.querySelector("#reqDetailTabs button.is-active");
    if (this.currentId === id && activeTab) this.tabOf = { id, key: activeTab.dataset.tab };
    else this.tabOf = null;
    container.innerHTML = `<div class="page-header">${this.backLink()}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>
      <div class="card"><div class="card-body">${UI.loadingState(4, "Loading the request…")}</div></div>`;
    // a slower answer for a request the person has already left must not draw over the one they opened since
    const seq = (this.drawSeq = (this.drawSeq || 0) + 1);
    let r;
    try {
      r = await API.getRequisition(id);
      await this.loadPlaceNames();
    } catch (err) {
      if (!document.body.contains(container) || this.leftRequest(id, seq)) return;
      const missing = /\(404\)/.test(String(err && err.message));
      container.innerHTML = `<div class="page-header">${this.backLink()}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>${missing
        ? UI.emptyState({ title: "That request could not be found", text: "It may have been mistyped. Open it from the list of requests." })
        : err && err.status === 403
          ? UI.noAccess({ what: "this request", error: err })
          : UI.errorState({ title: "This request could not load", text: "Go back to the list and try again." })}`;
      return;
    }
    if (!document.body.contains(container) || this.leftRequest(id, seq)) return;
    if (r.error) { container.innerHTML = UI.emptyState({ title: "That request could not be found", text: this.esc(r.error) }); return; }
    this.currentId = r.id;
    this.currentRequest = r;
    try {
      this.drawDetail(container, r);
    } catch {
      container.innerHTML = UI.errorState({ title: "This request could not be shown", text: "Go back to the list and try again; if it still fails, tell your administrator." });
    }
  },

  drawDetail(container, r) {
    const a = r.approval || {};
    const waiting = ["pending", "submitted"].includes(String(r.status || "").toLowerCase());
    const tabs = [
      { key: "lines", label: "Lines", count: (r.lines || []).length, html: this.linesTab(r) },
      { key: "approval", label: "Approval and budget", html: this.approvalTab(r) },
      { key: "checks", label: "Details", html: `${this.whyCard(r)}${this.checksPanel(r)}${FlowStrip.forRequisition(r)}<div id="reqPlanLine"></div>` },
      { key: "history", label: "History", html: this.historyTab(r) },
    ];
    const remembered = this.tabOf && this.tabOf.id === r.id ? this.tabOf.key : null;
    const active = remembered || (waiting && a.can_act ? "approval" : "lines");
    container.innerHTML = `
      ${this.detailHeader(r)}
      <div id="reqNext"></div>
      <div id="actionNote" class="note-line" role="status"></div>
      <div id="reasonBox" class="panel u-mb-3" hidden>
        <p id="reasonWhat" class="u-strong u-mt-0 u-mb-2"></p>
        <div class="field"><label for="reasonText">Reason (required)</label>
          <textarea id="reasonText" rows="2" placeholder="Why you are returning, refusing or cancelling it"></textarea></div>
        <div class="btn-row"><button type="button" class="btn btn-primary btn-sm" id="reasonOk">Confirm</button>
          <button type="button" class="btn btn-sm" id="reasonCancel">Cancel</button></div>
      </div>
      ${UI.tabs("reqDetailTabs", tabs, active)}
    `;
    UI.bindTable(container.querySelector("#reqLineTable"));
    UI.bindWhy(container);
    this.wireApproval(r);
    this.wireForwardBuy(r);
    this.wirePath(r);
    this.loadAudit(r.id);
    AutopilotUI.mountRecord(container, "request", r.id);
    this.planLine(r.id);
    container.querySelectorAll(".price-view").forEach((link) => link.addEventListener("click", (ev) => { ev.preventDefault(); PriceView.open(document.getElementById("priceViewBox"), link.dataset.item, link.dataset.loc || null); }));
  },
};
