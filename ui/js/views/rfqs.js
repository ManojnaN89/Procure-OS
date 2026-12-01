/**
 * Quotations: the list, one request for quotation with the letter each supplier gets before it is sent (D42), the
 * quotes compared line by line, and the buyer's award. Drawn from the shared kit in ui/js/ui-kit.js and ui/css/kit.css:
 * UI.card / UI.pill / UI.why / UI.decisionBar / UI.emptyState, `.table`, `.doc-no`, `.decision-bar`.
 *
 * Every figure comes from GET /api/rfqs and GET /api/rfqs/{no} (comparison, quotes, suppliers, award_decision) or from
 * the preview and the quote form. What has no API is left out rather than drawn from the design: the pre-award saving
 * (G-30), defect PPM and technical conformance rows (G-31, G-32), and the po approval band and a person's limit
 * (G-33) are not shown. The ranking is the supplier_selection_rule's, never an assistant's: it carries its rule and
 * version in "Why?", never a confidence figure.
 */
const RfqsView = {
  postAwardDecision(id, verb, body) {
    return API.postJSON(`/api/rfqs/${encodeURIComponent(id)}/award/${verb}`, body);
  },
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  },

  /** The server's refusal in words: its `detail` (a sentence, or FastAPI's list of field errors), else the fallback. */
  failWords(res, fallback) {
    const d = res && res.data ? (res.data.detail || res.data.error) : "";
    if (Array.isArray(d)) return d.map((x) => (x && x.msg) || String(x)).join("; ") || fallback;
    return d ? String(d) : fallback;
  },

  /** Runs one write from a button: the button waits while it runs; a refusal is said in words in `noteId`. */
  async send(btn, path, body, noteId, fallback) {
    const note = () => document.getElementById(noteId);
    if (btn) btn.disabled = true;
    if (note()) note().textContent = "";
    try {
      const res = await API.postJSON(path, body);
      if (!res.ok && note()) note().textContent = this.failWords(res, fallback);
      return res;
    } catch {
      if (note()) note().textContent = `${fallback} Check the connection and try again.`;
      return { ok: false, data: {} };
    } finally {
      if (btn && btn.isConnected) btn.disabled = false;
    }
  },

  /** A table heading in the company's own word when A3 sends one (UI.label), else the plain English one. */
  th(key, english, attrs = "") {
    return `<th${attrs ? ` ${attrs}` : ""}>${UI.label(key, english)}</th>`;
  },

  /** A supplier's name from its code, as the request lists them; the code when it is not listed. */
  supplierName(r, code) {
    return ((r.suppliers || []).find((s) => s.code === code) || {}).name || code;
  },

  /** Plain text as paragraphs: a blank line starts a new one, a single line break stays. */
  paras(text) {
    return String(text || "").split(/\n{2,}/).map((p) => `<p class="u-mt-0 u-mb-2">${this.esc(p).replace(/\n/g, "<br>")}</p>`).join("");
  },

  /** A document number never breaks across lines, whatever column it sits in. */
  docNo(text) {
    return `<span class="doc-no">${this.esc(text)}</span>`;
  },

  STATE_TONE: { invited: "sent", replied: "approved", declined: "draft", failed: "blocked", "not yet sent": "draft" },

  ROUTE_WORDS: { contract: "Contract price", single_source: "Single source", emergency: "Emergency", reorder: "Safe reorder", rfq: "Quotation", direct: "Direct buy", best_vendor: "Best supplier" },

  backLink() {
    return Router.context?.menu ? "" : UI.backLink("#/rfqs", "Quotations");
  },

  readDate(root, name, optional = false) {
    const field = root.querySelector(`[name="${name}"]`);
    const date = UI.filterDate(field.value);
    UI.fieldError(field, date || (optional && !field.value.trim()) ? "" : "Enter a date such as 1 Dec 2026.");
    if (date) field.value = UI.filterDateText(date);
    return optional && !field.value.trim() ? "" : date || null;
  },

  async render(container, params) {
    if (params && params.id) return this.renderDetail(container, params.id);
    return this.renderList(container, params);
  },

  // ------------------------------------------------------------------ the list

  /**
   * The list's saved views, one tab each, in the order the work arrives: sends to confirm, quotes to chase, awards to
   * approve, then what is done. The view a person last chose is remembered; a view with no rows is left out (except
   * "All" and the open one), so the page always opens on something there is work to do on.
   */
  VIEWS: {
    to_send: {
      label: "To send", rows: (r) => r.waiting_to_send,
      emptyTitle: "Nothing is waiting to be sent",
    },
    open: {
      label: "Awaiting quotes", rows: (r) => r.status === "sent",
      emptyTitle: "Nothing is waiting for quotes",
    },
    award: {
      label: "Award waiting", rows: (r) => r.status === "award_proposed",
      emptyTitle: "No award is waiting for approval",
    },
    awarded: {
      label: "Awarded", rows: (r) => r.status === "awarded",
      emptyTitle: "Nothing is awarded yet",
    },
    all: { label: "All", rows: () => true },
  },

  VIEW_KEY: "procureos_quotations_view",

  savedView() {
    try { return localStorage.getItem(this.VIEW_KEY); } catch { return null; }
  },

  rememberView(key) {
    try { localStorage.setItem(this.VIEW_KEY, key); } catch { /* storage blocked; the tab still works */ }
  },

  async renderList(container, params = {}) {
    const canCreate = Auth.can("rfq.create");
    this.view = Object.hasOwn(this.VIEWS, params.tab) ? params.tab : this.savedView();
    container.innerHTML = `
      <div class="page-header page-header-row">
        <h1>RFQs &amp; Quotations</h1>
        <div class="page-actions">
          ${canCreate ? '<button type="button" class="btn btn-primary" id="newPeriodRfq">New RFQ</button>' : ""}
        </div>
      </div>
      <div id="periodForm"></div>
      <div class="table-toolbar"><label class="table-search"><span class="sr-only">Search RFQs</span>
        <input id="listSearch" type="search" placeholder="Search RFQs" value="${this.esc(params.search)}"></label></div>
      <div id="rfqViews"></div>
      <div id="confirmNote" class="note-line" role="status"></div>
      <div id="tableWrap">${UI.skeletonRows(4, "Loading RFQs")}</div>
      <div id="rfqPreviewHost"></div>`;
    container.querySelector("#newPeriodRfq")?.addEventListener("click", () => this.periodForm());
    UI.bindSearch(container.querySelector("#listSearch"), (query) => {
      Router.rememberFilters({ search: query || null });
      this.listTable?.search(query);
    });
    await this.loadRows();
  },

  async loadRows() {
    const wrap = document.getElementById("tableWrap");
    if (!wrap) return;
    try {
      const rows = await API.listRfqs();
      if (!wrap.isConnected) return;
      this.rows = rows;
      const area = "purchasing-workbench";
      Nav.setCounts(area, { ...Nav.counts?.get(area), rfqs: rows.length });
      this.drawRows();
    } catch (error) {
      if (wrap.isConnected) wrap.innerHTML = error.status === 403
        ? UI.noAccess({ what: "quotations", error }) : UI.errorState({ title: "RFQs could not load" });
    }
  },

  drawRows() {
    const wrap = document.getElementById("tableWrap");
    const chips = document.getElementById("rfqViews");
    if (!wrap || !chips) return;
    const rows = this.rows;
    const counts = Object.fromEntries(Object.entries(this.VIEWS).map(([key, view]) => [key, rows.filter(view.rows).length]));
    if (!Object.hasOwn(this.VIEWS, this.view)) {
      this.view = Object.keys(this.VIEWS).find((key) => key !== "all" && counts[key]) || "all";
    }
    chips.innerHTML = UI.filterChips({
      label: "Quotation views",
      items: Object.entries(this.VIEWS).filter(([key]) => key === "all" || counts[key] || key === this.view)
        .map(([key, view]) => ({ key, label: view.label, count: counts[key], active: key === this.view })),
    });
    UI.bindFilterChips(chips, (key) => {
      this.view = key;
      this.rememberView(key);
      Router.rememberFilters({ tab: key });
      this.drawRows();
      chips.querySelector(`[data-filter-key="${key}"]`)?.focus();
    });
    const view = this.VIEWS[this.view];
    const shown = rows.filter(view.rows);
    const canSend = Auth.can("rfq.send");
    const bulk = canSend && shown.some((r) => r.waiting_to_send) ? UI.bulkBar({
      actions: '<button type="button" class="btn btn-sm" id="confirmSelected">Send selected</button>',
    }) : "";
    const list = UI.dataTable({
      label: "RFQs and quotations", select: !!bulk, open: true, minWidth: 1020,
      columns: [
        { key: "rfq", label: UI.label("rfq", "RFQ") }, { key: "ref", label: "Reference", width: 169 }, { key: "kind", label: "Type", width: 99 },
        { key: "suppliers", label: UI.label("supplier", "Suppliers"), numeric: true, width: 92 },
        { key: "quotes", label: "Quotes", numeric: true, width: 80 },
        { key: "due", label: "Reply by", width: 111 }, { key: "status", label: "Status", width: 125 },
        { key: "next", label: "Next step", width: 155 }, { key: "actions", label: "", sort: false, width: 90 },
      ],
      rows: shown.map((r) => ({
        key: r.id, selectable: r.waiting_to_send,
        values: { due: r.due_date, quotes: r.quote_count, suppliers: r.vendor_count },
        cells: {
          rfq: UI.recordButton(r.title), ref: this.docNo(r.id), kind: r.kind === "period" ? "Period prices" : "Requisition",
          suppliers: this.esc(r.vendor_count), quotes: this.esc(r.quote_count), due: UI.date(r.due_date),
          status: statusBadge(r.status), next: UI.tableText(this.waitsFor(r)),
          actions: `<button type="button" class="btn btn-sm" data-row-open>${canSend && r.waiting_to_send ? "Send" : "Compare"}</button>`,
        },
      })),
      empty: view.emptyTitle || "No RFQs",
      emptyActions: rows.length ? "" : '<a class="btn btn-sm" href="#/requisitions">Approved requests</a>',
    });
    wrap.innerHTML = `<div>${bulk}${list}</div>${rows.length === 500 ? '<div class="card-foot cell-muted">First 500 records</div>' : ""}`;
    const button = wrap.querySelector("#confirmSelected");
    this.listTable = UI.bindTable(wrap.firstElementChild, {
      onOpen: (key, opener) => this.previewRfq(key, opener),
      onSelection: (keys) => { if (button) button.disabled = !keys.length; },
    });
    this.listTable.search(document.getElementById("listSearch")?.value || "");
    if (button) button.onclick = () => {
      const keys = this.listTable.selected();
      if (keys.length) UI.confirmInline(button, {
        question: `Send ${plural(keys.length, "RFQ")} to their suppliers?`,
        onYes: () => this.sendSelected(keys, document.getElementById("confirmNote")),
      });
    };
  },

  waitsFor(r) {
    if (r.waiting_to_send) return "Confirm send";
    if (r.status === "draft") return "Invite suppliers";
    if (r.status === "sent") return Number(r.vendor_count) > Number(r.quote_count) ? "Supplier replies" : "Compare quotes";
    if (r.status === "award_proposed") return "Approve award";
    return r.status === "awarded" ? "Create order" : "—";
  },

  async sendSelected(keys, note, close) {
    const res = await API.postJSON("/api/rfqs/confirm-send", { rfqs: keys });
    if (!res.ok) throw new Error(this.failWords(res, "RFQs could not be sent."));
    const refused = res.data.results.filter((x) => x.status !== "sent");
    if (close && refused.length) throw new Error(refused.map((x) => x.reason).join(" · "));
    close?.();
    if (!note.isConnected) return;
    await this.loadRows();
    if (refused.length) note.textContent = refused.map((x) => `${x.rfq_no}: ${x.reason}`).join(" · ");
    else if (keys.length === 1) UIFlow.next("rfq", keys[0], note);
    else note.textContent = `${plural(keys.length, "RFQ")} sent.`;
  },

  rfqFacets(r) {
    const waiting = r.comparison?.waiting_for || [];
    const next = r.status === "sent" ? (waiting.length ? "Supplier replies" : "Compare quotes")
      : this.waitsFor({ ...r, waiting_to_send: r.status === "draft" && r.proposal_id });
    return [
      ["Owner", `<span data-rfq-owner>${this.esc(this.rfqOwner(r))}</span>`],
      ["Next step", this.esc(next)],
      [r.closed ? "Replies closed" : "Reply by", UI.date(r.due_date)],
      ["Sent", r.sent_at ? UI.date(r.sent_at) : ""],
      ["Deliver to", this.esc(r.delivery_location_name)],
      ["Strategic review", r.review_task_id ? `<a href="#/contracts">${this.esc(r.review_task_id)}</a>` : ""],
    ];
  },

  rfqOwner(r) {
    return (r.status === "award_proposed" && (r.award_decision?.delegate_name || r.award_decision?.approver_name))
      || r.owner_name || r.buyer_name || UI.person(r.confirmed_by, r.confirmed_by_name);
  },

  async fillOwner(root, r) {
    const owner = root.querySelector("[data-rfq-owner]");
    if (!owner || this.rfqOwner(r) !== "—") return;
    try {
      const path = encodeURIComponent(r.id);
      const name = r.status === "draft"
        ? (await API.getJSON(`/api/trace/chain/rfq/${path}?soft=true`)).rows?.find((row) => row.current && row.kind === "rfq")?.who
        : (await API.getJSON(`/api/records/rfq/${path}/activity`)).items?.find((event) => event.action === "rfq.confirm")?.actor;
      if (name && !["Former user", "System", "Autopilot"].includes(name) && owner.isConnected) owner.textContent = name;
    } catch { /* The owner is unavailable when the record has no named attribution. */ }
  },

  async previewRfq(key, opener) {
    const host = document.getElementById("rfqPreviewHost");
    if (!host || host.firstElementChild) return;
    const row = this.rows.find((r) => r.id === key);
    host.innerHTML = UI.sidePanel({
      id: "rfqListPanel", title: row.title, number: key, status: statusBadge(row.status), modal: true,
      href: `#/rfqs/${encodeURIComponent(key)}`, body: UI.skeletonRows(3, "Loading RFQ"),
    });
    const panel = host.firstElementChild;
    const table = this.listTable;
    const note = document.getElementById("confirmNote");
    table.select(key);
    const close = UI.bindPanel(panel, { opener, onClose: () => table.select(null) });
    const body = panel.querySelector(".suite-side-body");
    try {
      const r = await API.getRfq(encodeURIComponent(key));
      if (!panel.isConnected) return;
      const send = row.waiting_to_send && r.status === "draft" && r.proposal_id && Auth.can("rfq.send");
      const offers = (r.comparison?.lines || []).flatMap((line) => (line.offers || []).map((offer) => {
        const fact = line.explanation?.offers?.find((entry) => entry.quote === offer.quote_no);
        return {
          key: `${line.rfq_line_no}-${offer.supplier_code}`, values: { cost: offer.cost },
          cells: { item: this.esc(line.name), supplier: this.esc(offer.supplier_name || this.supplierName(r, offer.supplier_code)),
            cost: `<span class="suite-money">${UI.money(offer.cost, true)}</span>`,
            delivery: Why.delivery(fact?.delivery, line.explanation, offer.delivery_days) },
        };
      }));
      body.innerHTML = `${UI.facets(this.rfqFacets(r))}${send ? this.letterCard(r) : UI.dataTable({
        label: "Quotes", columns: [{ key: "item", label: "Item" }, { key: "supplier", label: "Supplier" },
          { key: "cost", label: "Total cost", numeric: true }, { key: "delivery", label: "Delivery" }],
        rows: offers, empty: "No quotes",
      })}`;
      this.fillOwner(panel, r);
      if (!send) { UI.bindTable(body); return; }
      this.wireLetterPreview(r, panel);
      panel.querySelector("#previewLetter")?.click();
      const button = panel.querySelector("#confirmOne");
      button.onclick = () => UI.confirmInline(button, {
        question: `Send ${r.id} to its suppliers?`,
        onYes: () => this.sendSelected([r.id], note, close),
      });
    } catch (error) {
      if (panel.isConnected) body.innerHTML = error.status === 403
        ? UI.noAccess({ what: "this RFQ", error }) : UI.errorState({ title: "RFQ could not load" });
    }
  },

  // A period request: prices for a stretch of time, with no request behind them. A buyer confirms sending as for any RFQ.
  async periodForm() {
    const box = document.getElementById("periodForm");
    if (!box) return;
    box.innerHTML = UI.loadingState(2, "Loading the period form…");
    let form;
    try {
      form = await API.getJSON("/api/rfqs/period/form");
    } catch {
      box.innerHTML = UI.callout("warning", "The period form could not load", "Check the connection and try again.");
      return;
    }
    if (form.error || form.detail) { box.innerHTML = UI.callout("warning", "A period request cannot be made here", this.esc(form.detail || form.error)); return; }
    const items = form.items.map((i) => `<option value="${this.esc(i.code)}">${this.esc(i.name)} (${this.esc(i.code)}, ${this.esc(UI.unit(i.uom))})</option>`).join("");
    const line = () => `<tr class="pLine"><td><select class="pItem" aria-label="Item">${items}</select></td>
      <td class="num"><input type="number" min="0" step="0.001" class="pQty u-w-input-sm" aria-label="Quantity"></td>
      <td><button type="button" class="btn btn-sm pSuggest">Suggest</button></td><td class="cell-muted pWords" role="status"></td></tr>`;
    box.innerHTML = `<div class="u-mb-3">${UI.card({
      title: "New Period Request",
      body: `
        <div class="form-grid u-mb-3">
          <label>Location<select id="pLocation">${form.locations.map((l) => `<option value="${this.esc(l.code)}">${this.esc(l.name)}</option>`).join("")}</select></label>
          ${UI.filterDateField({ label: "From", name: "pFrom" })}
          ${UI.filterDateField({ label: "To", name: "pTo" })}
        </div>
        <div class="table-wrap">
        <table class="table"><thead><tr>${this.th("item", "Item")}${this.th("quantity", "Quantity", 'class="num"')}<th><span class="sr-only">Suggest a quantity</span></th>${this.th("suggestion", "The engine's suggestion")}</tr></thead>
          <tbody id="pLines">${line()}</tbody>
        </table>
        </div>
        <div class="form-actions">
          <button type="button" class="btn btn-sm" id="pAdd"><i class="ti ti-plus" aria-hidden="true"></i>Add an item</button>
          <button type="button" class="btn btn-primary btn-sm" id="pSave">Make the period request</button>
          <button type="button" class="btn btn-sm" id="pCancel">Cancel</button>
        </div>
        <div id="pNote" class="note-line" role="status"></div>`,
    })}</div>`;
    // one primary action: while the form is open, making the request is it
    const opener = document.getElementById("newPeriodRfq");
    if (opener) opener.classList.remove("btn-primary");
    const period = () => {
      const from = this.readDate(box, "pFrom");
      const to = this.readDate(box, "pTo");
      return from && to ? { period_from: from, period_to: to } : null;
    };
    const wireLine = (tr) => tr.querySelector(".pSuggest").addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const words = tr.querySelector(".pWords");
      const dates = period();
      if (!dates) return;
      const q = new URLSearchParams({ item_code: tr.querySelector(".pItem").value,
        location_code: document.getElementById("pLocation").value, ...dates });
      btn.disabled = true;
      try {
        const got = await API.getJSON(`/api/rfqs/period/suggest?${q}`);
        if (got.suggested_qty === undefined) { words.textContent = got.detail || "Give the period first."; return; }
        tr.querySelector(".pQty").value = formatQty(got.suggested_qty);
        words.textContent = got.suggestion;
      } catch {
        words.textContent = "The suggestion could not be loaded. Give the period first, then try again.";
      } finally {
        btn.disabled = false;
      }
    });
    box.querySelectorAll(".pLine").forEach(wireLine);
    document.getElementById("pAdd").addEventListener("click", () => {
      document.getElementById("pLines").insertAdjacentHTML("beforeend", line());
      wireLine(document.getElementById("pLines").lastElementChild);
    });
    document.getElementById("pCancel").addEventListener("click", () => {
      box.innerHTML = "";
      if (opener) opener.classList.add("btn-primary");
    });
    document.getElementById("pSave").addEventListener("click", async (e) => {
      const lines = [...box.querySelectorAll(".pLine")].map((tr) => ({ item_code: tr.querySelector(".pItem").value, qty: tr.querySelector(".pQty").value }));
      const dates = period();
      if (!dates) return;
      const res = await this.send(e.currentTarget, "/api/rfqs/period", { location_code: document.getElementById("pLocation").value,
        ...dates, lines }, "pNote", "The period request was not made.");
      if (res.ok) window.location.hash = `#/rfqs/${res.data.rfq_no}`;
    });
  },

  // ------------------------------------------------------------------ one request for quotation

  async renderDetail(container, id) {
    const top = `<div class="page-header">${this.backLink()}<h1 class="doc-no">${this.esc(id)}</h1></div>`;
    container.innerHTML = `${top}<div class="card">${UI.loadingState(3, "Loading the request for quotation…")}</div>`;
    let r;
    try {
      r = await API.getRfq(id);
    } catch (err) {
      if (!document.body.contains(container)) return;
      container.innerHTML = /\(404\)/.test(String(err && err.message))
        ? `${top}${UI.emptyState({ title: "That request for quotation could not be found", text: "It may have been mistyped. Open it from Quotations." })}`
        : err && err.status === 403
          ? `${top}${UI.noAccess({ what: "this request for quotation", error: err })}`
          : `${top}${UI.errorState({ title: "This request for quotation could not load", text: "Go back to Quotations and try again." })}`;
      return;
    }
    if (!document.body.contains(container)) return;
    if (r.error) { container.innerHTML = `${top}${UI.emptyState({ title: "That request for quotation could not be found", text: this.esc(r.error) })}`; return; }
    this.rfq = r;
    try {
      container.innerHTML = this.page(r);
    } catch {
      container.innerHTML = `${top}${UI.errorState({ title: "This request for quotation could not be shown", text: "Go back to Quotations and try again; if it still fails, tell your administrator." })}`;
      return;
    }
    this.fillOwner(container, r);
    this.wire(r);
    this.wireSources(container, r);
    UI.bindWhy(container);
    container.querySelectorAll("[data-rfq-table]").forEach((table) => UI.bindTable(table));
    AutopilotUI.mountRecord(container, "rfq", r.id);
    FlowStrip.planFor("rfq", r.id, "rfqPlan"); // where this request sits on its plan line
    SupplierMessages.mount(document.getElementById("supplierMessagesBox"), "rfqs", r.id);
  },

  head(r) {
    const send = r.status === "draft" && r.proposal_id && Auth.can("rfq.send");
    const award = r.comparison?.can_award && r.comparison.lines.some((line) => !line.awarded)
      && r.award_decision?.status !== "waiting";
    const decide = r.award_decision?.can_decide;
    const actions = send ? '<button type="button" class="btn btn-primary" id="rfqOpenLetter">Send RFQ</button>'
      : award || decide ? `<button type="button" class="btn btn-primary" id="rfqOpenAward">${decide ? "Review award" : "Award"}</button>` : "";
    const status = `${statusBadge(r.status)}${r.note ? ` <span title="${this.esc(r.note)}">${UI.statusChip("Sourcing note", "waiting")}</span>` : ""}`;
    return this.backLink() + UI.objectHeader({
      title: r.title || "Request for quotation", number: r.id, status, facets: this.rfqFacets(r), actions,
    }) + '<div id="rfqNext"></div>';
  },

  /**
   * One page, several jobs, so tabs: the first view is the job the person came for (replies to check sit above the
   * comparison, because a reply counts only once a buyer confirms it). A draft opens on the letter,
   * because Send must never sit above an unread letter (D42); a sent one opens on its quotes, which are what the
   * person came to compare and award. Every card stays in the page, so nothing else changes.
   */
  page(r) {
    const draft = r.status === "draft";
    const c = r.comparison || {};
    const toCheck = (r.drafts || []).filter((d) => d.status === "pending" || d.status === "needs_person").length;
    const tabs = [
      { key: "quotes", label: "Quotes", count: toCheck || c.quotes_received || "", hot: !!toCheck, html: `${this.noResponseCard(r)}${this.draftsPanel(r)}<div data-autopilot-award></div>${r.award_decision?.status === "waiting" ? this.awardPanel(r) : ""}${this.comparisonCard(r)}${r.award_decision?.status === "waiting" ? "" : this.awardPanel(r)}${this.briefsPanel(r)}${this.quoteForm(r)}` },
      { key: "suppliers", label: "Suppliers", count: (r.suppliers || []).length, html: `${this.suppliersCard(r)}${this.whySuppliersCard(r)}${this.extendCard(r)}` },
      { key: "letter", label: "Letter", html: this.letterCard(r) },
      { key: "lines", label: "Lines asked for", count: (r.lines || []).length, html: this.linesCard(r) },
      { key: "messages", label: "Messages", html: '<div id="supplierMessagesBox"></div>' },
      { key: "history", label: "History", html: `<div data-autopilot-activity></div>${this.quotesCame(r)}${this.sideCards(r)}${FlowStrip.forRfq(r)}<div id="rfqPlan"></div>${r.confirmed_at ? `<p class="cell-muted">Send confirmed ${UI.date(r.confirmed_at)}</p>` : ""}${r.note ? UI.card({ title: "Sourcing note", body: this.esc(r.note) }) : ""}` },
    ];
    const remembered = this.tabOf && this.tabOf.id === r.id ? this.tabOf.key : null;
    const requested = Router.context?.params.tab;
    const active = tabs.some((tab) => tab.key === requested) ? requested : remembered || (draft ? "letter" : "quotes");
    return `
      ${this.head(r)}
      ${UI.tabs("rfqTabs", tabs, active)}`;
  },

  // ---- the letter each supplier gets, first on the page, and the one action that sends it (D42)

  /**
   * The letter comes before the action: a buyer reads the subject, the body, the files and the reply-by date of the
   * supplier they are about to mail, and only then reaches Preview / Confirm and send. Send is never above an unread
   * letter (the owner's review of the designs, and D42).
   */
  letterCard(r) {
    const asked = r.suppliers || [];
    const canPreview = Auth.can("rfq.send");
    const draft = r.status === "draft";
    const title = draft ? "Draft letter" : "Sent letter";
    if (!asked.length) {
      return UI.card({
        title,
        body: UI.emptyState({ title: "No supplier was asked", text: "A buyer invites at least one supplier to this request first.", compact: true }),
      }) + this.sendBar(r);
    }
    const picker = canPreview
      ? `<div class="form-grid u-mb-3">
          <label>${UI.label("supplier", "Supplier")}
            <select id="rqLetterPick" aria-label="The supplier whose letter is shown">
              ${asked.map((s) => `<option value="${this.esc(s.code)}" data-name="${this.esc(s.name)}">${this.esc(s.name)}</option>`).join("")}
            </select>
          </label>
          <div><button type="button" class="btn btn-sm" id="previewLetter">Preview letter</button></div>
        </div>`
      : "";
    const body = `${picker}<div id="rfqPreview" aria-live="polite">${
      canPreview ? "" : this.letterSummary(r, asked)
    }</div>`;
    return UI.card({
      title,
      sub: plural(asked.length, "supplier"),
      body,
    }) + this.sendBar(r);
  },

  /**
   * The letter in words for a role the server refuses it to: who it is addressed to, what it asks for and when an answer
   * is due, then the sentence naming whose action the sending and the letter are. Nothing downloadable sits here.
   */
  letterSummary(r, asked) {
    return `<div class="u-mb-3">${UI.facts([
      ["To", asked.map((s) => this.esc(s.name)).join(", ")],
      ["Reply by", UI.date(r.due_date)],
      ["Asks for", `${plural((r.lines || []).length, "line")}${r.delivery_location_name ? ` delivered to ${this.esc(r.delivery_location_name)}` : ""}`],
      ["Sent", r.sent_at ? UI.date(r.sent_at) : "not yet"],
    ])}</div>${UI.callout("info", "The letter is shown to a buyer", "Sending a request for quotation is a buyer's action; your role can read the request and its quotes.")}`;
  },

  // ---- who was asked, and the printed page of each

  suppliersCard(r) {
    const canPreview = Auth.can("rfq.send");
    const asked = r.suppliers || [];
    const columns = [
      { key: "supplier", label: UI.label("supplier", "Supplier") }, { key: "reference", label: "Supplier code", width: 112 },
      { key: "email", label: "Email", width: 208 }, { key: "status", label: "Status", width: 114 },
      { key: "reminders", label: "Reminders", numeric: true, width: 90 },
      { key: "date", label: "Last reminder", width: 112 }, { key: "actions", label: "", sort: false, width: 190 },
    ];
    const rows = asked.map((supplier) => ({
      key: supplier.code,
      values: { date: supplier.last_reminded_at, reminders: supplier.reminders },
      cells: {
        supplier: UI.tableText(supplier.name), reference: UI.tableText(supplier.code, "doc-no"), email: UI.tableText(supplier.email),
        status: UI.statusChip(supplier.state, this.STATE_TONE[supplier.state] || "draft"),
        reminders: this.esc(supplier.reminders || 0), date: UI.date(supplier.last_reminded_at),
        actions: `<span class="u-row">
          ${canPreview ? `<a href="#" class="rfqPreview" data-supplier="${this.esc(supplier.code)}" data-name="${this.esc(supplier.name)}">Letter</a>` : ""}
          <a href="#" class="rfqPdf" data-supplier="${this.esc(supplier.code)}">RFQ PDF</a>
          ${supplier.error ? UI.whyDrawer(UI.facts([["Send error", this.esc(supplier.error)]])) : ""}
        </span>`,
      },
    }));
    return UI.card({
      title: "Invited suppliers",
      sub: plural(asked.length, "supplier"),
      body: `<div data-rfq-table>${UI.dataTable({ label: "Invited suppliers", columns, rows, empty: "No suppliers invited" })}</div>`,
      actions: asked.length ? '<a href="#" class="rfqQuoteForm">Quote form (Excel)</a>' : "",
    });
  },

  /** The one decision of a draft, after the letter: look at another supplier's, or confirm sending. */
  sendBar(r) {
    if (r.status !== "draft" || !r.proposal_id) return "";
    if (!Auth.can("rfq.send")) {
      return UI.decisionBar({ label: "Sending this request", note: "A buyer confirms sending. Your role can read the request but not send it." });
    }
    return `<div id="confirmOneNoteBox"${r.suppliers?.length ? " hidden" : ""}>${UI.decisionBar({
      label: "Confirm sending",
      actions: '<button type="button" class="btn btn-sm" id="confirmOne">Confirm and send</button>',
    })}</div>
    <div class="u-row">
      <p class="note-line" id="confirmOneNote" role="status"></p>
      <button type="button" class="btn btn-sm" id="confirmOneRetry" hidden>Try again</button>
    </div>`;
  },

  /** The letter one supplier will get: subject, body, the files and their size, and the reply-by date. */
  wireLetterPreview(r, root) {
    const pick = root.querySelector("#rqLetterPick");
    if (!pick) return;
    const preview = () => {
      this.letter(r, pick.value, pick.selectedOptions[0]?.dataset.name || "");
      const box = root.querySelector("#rfqPreview");
      UI.showTabOf(box);
      box.scrollIntoView({ behavior: "smooth", block: "nearest" });
    };
    root.querySelector("#previewLetter").onclick = preview;
    pick.onchange = preview;
  },

  async letter(r, supplier, name) {
    const box = document.getElementById("rfqPreview");
    if (!box) return;
    const request = this.letterRequest = Symbol();
    const sendBox = document.getElementById("confirmOneNoteBox");
    box.innerHTML = UI.skeletonRows(2, "Loading letter");
    try {
      const res = await Auth.fetch(`${API.base}/api/rfqs/${encodeURIComponent(r.id)}/preview/${encodeURIComponent(supplier)}`);
      if (!res.ok) throw new Error("preview");
      const view = await res.json();
      if (!box.isConnected || this.letterRequest !== request) return;
      const who = (r.suppliers || []).find((s) => s.code === supplier) || {};
      const files = (view.attachments || []).map((f) => {
        const kind = /pdf/i.test(f.content_type || f.filename || "") ? "PDF" : /sheet|excel/i.test(f.content_type || f.filename || "") ? "Excel form" : "File";
        const size = Number(f.size) >= 1024 ? `${Math.round(Number(f.size) / 1024)} KB` : `${Number(f.size) || 0} B`;
        return `<li>${this.esc(f.filename)} <span class="cell-muted">· ${this.esc(kind)} · ${this.esc(size)}</span></li>`;
      }).join("");
      box.innerHTML = UI.card({
        title: `What ${this.esc(name || who.name || supplier)} will receive`,
        sub: `${this.docNo(r.id)} · to ${this.esc(who.email || "the supplier's address")} · reply by ${UI.date(r.due_date)}`,
        body: `
          <p class="u-mt-0 u-mb-2"><strong>Subject:</strong> ${this.esc(view.subject || "")}</p>
          <div class="u-muted u-mb-3">${this.paras(view.body)}</div>
          ${files ? `<div><strong>Attached</strong><ul class="u-list u-mt-2">${files}</ul></div>` : ""}`,
        actions: `<button type="button" class="btn btn-sm rfqPreviewPdf" data-supplier="${this.esc(supplier)}">Open the RFQ (PDF)</button>
                  <button type="button" class="btn btn-sm rfqPreviewClose">Close</button>`,
      });
      box.querySelector(".rfqPreviewClose").addEventListener("click", () => { box.innerHTML = ""; });
      box.querySelector(".rfqPreviewPdf").addEventListener("click", () => this.openPdf(`/api/rfqs/${encodeURIComponent(r.id)}/document/${encodeURIComponent(supplier)}`));
    } catch {
      if (box.isConnected && this.letterRequest === request) box.innerHTML = UI.callout("warning", "Letter unavailable", "Try again or open the PDF.");
    } finally {
      if (sendBox?.isConnected && this.letterRequest === request) sendBox.hidden = false;
    }
  },

  /** A file the server makes (the RFQ PDF, the Excel quote form): opened or saved, or said in words when it fails. */
  async openFile(path, saveAs) {
    try {
      const res = await Auth.fetch(`${API.base}${path}`);
      if (!res.ok) throw new Error(String(res.status));
      const url = URL.createObjectURL(await res.blob());
      if (!saveAs) { window.open(url, "_blank"); return; }
      const link = document.createElement("a");
      link.href = url;
      link.download = saveAs;
      link.click();
    } catch {
      UI.toast("That file could not be made. Try again in a moment.", "error");
    }
  },

  openPdf(path) {
    return this.openFile(path);
  },

  routeWords(l) {
    return this.ROUTE_WORDS[l.route] || l.route;
  },

  /** The date the letter asks for an answer, in words: the one the sending will use. */
  /** How the line is bought, with the route's own rule and reason in "Why?". */
  linesCard(r) {
    const columns = [
      { key: "item", label: "Item" }, { key: "reference", label: "Item code", width: 108 },
      { key: "quantity", label: "Quantity", numeric: true, width: 112 },
      { key: "need", label: "Needed by", width: 110 }, { key: "route", label: "Route", width: 133 },
      { key: "request", label: "Requisition", width: 168 }, { key: "actions", label: "", sort: false, width: 74 },
    ];
    const rows = (r.lines || []).map((line) => {
      const source = (line.sources || []).map((s) => `${this.esc(s.source_doc)} · ${this.esc(s.mr_no)}`).join("<br>");
      const evidence = UI.facts([
        ["Suggested quantity", line.suggestion ? this.esc(formatQty(line.suggested_qty)) : ""],
        ["Recommendation", this.esc(line.suggestion)], ["Material demand", source],
      ]) + Why.route({ rule: line.route_rule, reason: line.reason });
      return {
        key: line.line_no, values: { quantity: line.qty, need: line.need_by },
        cells: {
          item: UI.tableText(line.name), reference: UI.tableText(line.item_code || "—", "doc-no"),
          quantity: `${this.esc(formatQty(line.qty))} <span class="cell-muted">${this.esc(UI.unit(line.uom))}</span>`,
          need: UI.date(line.need_by), route: UI.tableText(line.route ? this.routeWords(line) : "—"),
          request: line.request_no ? `<a class="doc-no" href="#/requisitions/${encodeURIComponent(line.request_no)}">${this.esc(line.request_no)}</a>` : "—",
          actions: UI.whyDrawer(evidence),
        },
      };
    });
    return UI.card({
      title: "Requested items", sub: plural(rows.length, "line"),
      body: `<div data-rfq-table>${UI.dataTable({ label: "Requested items", columns, rows, empty: "No items" })}</div>`,
    });
  },

  // ---- the quotes, line by line (the API's offers), the rule that ranked them, and the award

  /** What the rule found, in one true sentence from the live comparison (the stored ranking note is not used here). */
  passWords(c) {
    const got = Number(c.counting);
    const of = Number(c.quotes_received);
    if (!got) return `no quote meets every must-have (${c.min_quotes} wanted)`;
    return `${got} of ${of} ${of === 1 ? "quote meets" : "quotes meet"} every must-have (${c.min_quotes} wanted)`;
  },

  comparisonCard(r) {
    const c = r.comparison;
    if (!c) return "";
    const replied = `${plural(c.quotes_received, "reply", "replies")} · ${c.invited} invited`;
    const wanted = c.min_quotes > c.quotes_received ? ` (${c.min_quotes} are wanted)` : "";
    const counted = c.quotes_received ? ` · ${this.passWords(c)}` : "";
    const waiting = (c.waiting_for || []).length
      ? `<p class="cell-muted" style="font-size:12px;margin:0 0 10px;">Still to reply: ${c.waiting_for.map((s) => this.esc(s)).join(", ")}</p>`
      : "";
    const sub = this.esc(replied + wanted + counted);
    // the way in stays on the card's head for every role: a button for a buyer, one line naming whose job it is otherwise
    const actions = c.can_quote
      ? `<button type="button" class="btn btn-sm" id="addQuoteBtn"><i class="ti ti-plus" aria-hidden="true"></i>${c.quotes_received ? "Enter another quote" : "Enter a quote"}</button>`
      : `<span class="cell-muted">${["awarded", "award_proposed"].includes(r.status) ? "Quotes are closed: the suppliers are selected." : "Entering a quote is a buyer's job; your role can read the quotes."}</span>`;
    if (!c.quotes_received) {
      return UI.card({
        title: "Quotes Received",
        sub,
        actions,
        body: `${this.invitePanel(r)}${waiting}${UI.emptyState({
          title: "No quotes received yet",
          text: c.waiting_for && c.waiting_for.length ? "The suppliers asked have not answered yet." : "Every supplier asked has declined or could not be reached.",
          icon: "ti-inbox",
          compact: true,
        })}`,
      });
    }
    const lines = c.lines.map((l) => this.lineBlock(r, c, l)).join("");
    return UI.card({
      title: "Quotes Received",
      sub,
      actions: `${UI.whyDrawer(this.comparisonEvidence(r, c))}${(c.suppliers || []).length > 1 ? '<button type="button" class="btn btn-sm" id="compareQuotes">Compare</button>' : ""}${actions}`,
      body: `${this.invitePanel(r)}${waiting}${lines}`,
    }) + this.awardBar(r);
  },

  quoteWords(text, r) {
    const offers = [
      ...(r.quotes || []).map((quote) => ({
        quote_no: quote.quote_no,
        name: r.suppliers?.find((supplier) => supplier.code === quote.supplier_code)?.name,
      })),
      ...(r.comparison?.suppliers || []),
      ...(r.comparison?.lines || []).flatMap((line) => line.explanation?.offers || line.offers || []),
      ...(r.award_decision?.supplier_recommendations || []).flatMap((line) => line.explanation?.offers || []),
    ];
    return Why.quoteWords(text, offers);
  },

  comparisonEvidence(r, comparison) {
    const text = (value) => this.esc(this.quoteWords(value, r));
    const summary = UI.facts([
      ["Rule", text(ruleName(comparison.rule))], ["Compared on", text(comparison.basis)],
      ["Qualifying quotes", `${this.esc(comparison.counting)} / ${this.esc(comparison.quotes_received)}`],
      ["Minimum quotes", this.esc(comparison.min_quotes)],
    ]);
    return summary + comparison.lines.map((line) => {
      const explanation = line.explanation;
      const offers = explanation?.offers || [];
      const reasons = [...(explanation?.reasons || [line.why]), ...(explanation?.trade_offs || [])].filter(Boolean);
      const details = line.offers.map((offer) => {
        const supplier = (comparison.suppliers || []).find((quote) => quote.code === offer.supplier_code) || {};
        const facts = offers.find((fact) => fact.quote === offer.quote_no);
        const title = offer.supplier_name || supplier.name || "Supplier quote";
        return UI.formSection(title, this.offerEvidence(offer, supplier, facts, r, explanation));
      }).join("");
      const split = line.split ? UI.facts([
        ["Split", text(line.split.reason)], ["Saving", UI.money(line.split.saving, true)],
        ["Extra freight", UI.money(line.split.extra_freight, true)],
      ]) : "";
      return UI.card({
        title: this.esc(line.name),
        body: `${explanation ? UI.facts([
          ["Method", explanation.method === "weighted" ? "Weighted score" : "Total cost"],
          ["GST", explanation.input_credit ? "Input credit applied" : "GST included"],
        ]) : ""}${reasons.length ? `<ul class="u-list">${reasons.map((reason) => `<li>${text(reason)}</li>`).join("")}</ul>` : ""}${details}${split}`,
      });
    }).join("");
  },

  /** One line of the request: its offers as rows, the recommended one marked, and the rule's sentence under it. */
  lineBlock(r, c, l) {
    const nameOf = (code) => (c.suppliers.find((s) => s.code === code) || {}).name || code;
    const quoteOf = (code) => c.suppliers.find((s) => s.code === code) || {};
    const open = c.can_award && !l.awarded;
    const facts = new Map((l.explanation?.offers || []).map((offer) => [offer.quote, offer]));
    const offers = l.offers.map((o) => this.offerRow(l, o, open, quoteOf(o.supplier_code), facts.get(o.quote_no)));
    if (l.split) offers.push(this.splitRow(l, open, nameOf));
    const columns = [
      { key: "pick", label: "Select", sort: false, width: 62 },
      { key: "supplier", label: UI.label("supplier", "Supplier") },
      { key: "source", label: "Source", sort: false, width: 75 },
      { key: "rank", label: "Rank", numeric: true, width: 95 },
      { key: "price", label: "Unit price", numeric: true, width: 107 },
      { key: "freight", label: "Freight & packing", numeric: true, width: 132 },
      { key: "tax", label: "GST", numeric: true, width: 100 },
      { key: "cost", label: "Total cost", numeric: true, width: 112 },
      { key: "delivery", label: "Delivery", width: 112 },
      { key: "checks", label: "Checks", width: 168 },
    ];
    // a supplier chosen although it fails a must-have says so, with what it fails
    const failed = l.awarded ? l.awarded_parts.map((p) => l.offers.find((o) => o.supplier_code === p.supplier_code)).filter((o) => o && o.compliant === false) : [];
    const awarded = l.awarded
      ? `<p style="margin:0 0 8px;"><span class="pill pill-approved">Awarded</span> Supplier selected: ${l.awarded_parts.map((p) => `${this.esc(nameOf(p.supplier_code))}${l.awarded_parts.length > 1 ? ` (${this.esc(formatQty(p.qty))})` : ""}`).join(", ")}${
        l.award_reason ? `<br><span class="cell-muted">Reason given: ${this.esc(l.award_reason)}</span>` : ""}${
        failed.length ? `<br><span class="cell-muted">Chosen although ${failed.map((o) => `${this.esc(o.supplier_name || nameOf(o.supplier_code))} ${this.esc((o.flags || []).join("; ") || "fails a must-have")}`).join("; ")}.</span>` : ""}</p>`
      : "";
    return `<div style="margin-top:16px;padding-top:14px;border-top:1px solid var(--color-border);">
      <p style="margin:0 0 8px;"><strong>${this.esc(l.name)}</strong>
        <span class="cell-muted">· ${this.esc(formatQty(l.qty))} ${this.esc(UI.unit(l.uom))}${l.need_by ? ` · needed by ${UI.date(l.need_by)}` : ""} · ${this.esc(l.qualifying)} of ${this.esc(l.offers.length)} meet every must-have</span></p>
      ${awarded}
      <div data-rfq-table>${UI.dataTable({
        label: l.name, columns, rows: offers, minWidth: 1140, empty: "No offers",
      })}</div>
    </div>`;
  },

  offerRow(l, o, open, quote, facts) {
    const name = o.supplier_name || quote.name || "Supplier quote";
    const rank = facts?.dropped?.length ? "Dropped" : o.rank ?? (o.flags?.length ? "Not ranked" : o.qty_offered ? "Partial" : "—");
    const chosen = (l.awarded_parts || []).some((p) => p.supplier_code === o.supplier_code);
    const recommended = (facts?.recommended || o.supplier_code === l.recommended) && o.compliant !== false;
    const status = chosen ? UI.statusChip("Awarded", "approved") : recommended ? UI.statusChip("Recommended", "approved")
      : o.counts === false ? UI.statusChip("Excluded", "waiting")
        : o.compliant ? UI.statusChip("Passes", "approved") : UI.statusChip("Does not comply", "held");
    return {
      key: o.quote_no || o.supplier_code,
      values: { rank: o.rank, price: o.net_price, freight: o.charges, tax: o.tax, cost: o.cost, delivery: o.delivery_days },
      cells: {
        pick: open ? `<input type="radio" name="pick-${l.rfq_line_no}" value="${this.esc(o.supplier_code)}"${o.supplier_code === l.recommended ? " checked" : ""}${o.counts === false ? " disabled" : ""} aria-label="Select ${this.esc(name)}">` : "—",
        supplier: UI.tableText(name),
        source: this.sourceButton(o.quote_no || quote.quote_no, name),
        rank: this.esc(rank), price: UI.money(o.net_price, true), freight: Number(o.charges) > 0 ? UI.money(o.charges, true) : "—",
        tax: UI.money(o.tax, true), cost: UI.money(o.cost, true),
        delivery: Why.delivery(facts?.delivery, l.explanation, o.delivery_days),
        checks: status,
      },
    };
  },

  offerEvidence(o, quote, facts, r, explanation) {
    return UI.facts([
      ["Supplier code", this.esc(o.supplier_code)], ["Revision", this.esc(quote.revision || "")],
      ["Delivery", Why.delivery(facts?.delivery, explanation, o.delivery_days)],
      ["Payment", facts ? this.esc(facts.payment) : o.payment_days ? this.esc(plural(o.payment_days, "day")) : ""],
      ["Valid until", quote.valid_until ? UI.date(quote.valid_until) : ""],
      ["Supplier status", this.esc(o.supplier_status)], ["Exclusion", this.esc(o.counts === false ? o.why_not : "")],
      ["Checks", this.esc(this.quoteWords((o.flags || []).join(" · "), r))],
      ["Quoted unit price", Number(o.discount_pct) > 0 ? UI.money(o.unit_price, true) : ""],
      ["Discount", Number(o.discount_pct) > 0 ? `${this.esc(o.discount_pct)}%` : ""],
      ["GST rate", `${this.esc(o.gst_rate)}%`],
      ["GST treatment", facts?.gst_credit ? this.esc(facts.gst_credit) : o.cost !== o.landed ? `${UI.money(o.landed, true)} with GST · input credit applied` : "GST included"],
      ["Score", o.score == null ? "" : `${this.esc(o.score)} / 100`],
      ["Supplier history", facts ? Why.vendor(facts).map((label) => this.esc(label)).join("<br>") : ""],
      ["Quantity offered", o.qty_offered == null ? "" : this.esc(formatQty(o.qty_offered))],
      ["Risks", (facts?.risks || o.questions || []).map((risk) => this.esc(this.quoteWords(risk, r))).join("<br>")],
      ["Last price", o.last_price ? UI.money(o.last_price, true) : ""],
    ]);
  },

  splitRow(l, open, nameOf) {
    const split = l.split;
    const parts = split.parts.map((p) => [p.supplier_code, p.qty]);
    return {
      key: "split",
      cells: {
        pick: open ? `<input type="radio" name="pick-${l.rfq_line_no}" value="__split__" data-parts="${this.esc(JSON.stringify(parts))}"${split.worthwhile ? " checked" : ""} aria-label="Split suppliers">` : "—",
        supplier: UI.tableText(split.parts.map((p) => `${nameOf(p.supplier_code)} ${formatQty(p.qty)}`).join(" + ")),
        checks: UI.statusChip(split.worthwhile ? "Split recommended" : "Split available", split.worthwhile ? "approved" : "draft"),
      },
    };
  },

  /** The screen's one decision: the suppliers chosen per line, with the reason a departure from the rule needs. */
  awardBar(r) {
    const c = r.comparison;
    if (!c) return "";
    // the bar is on the page for every role: the decision and its fields for a buyer, one line naming who decides otherwise
    if (!c.can_award) {
      const done = !c.lines.some((l) => !l.awarded);
      return done ? "" : '<p class="cell-muted">Award decision · Buyer</p>';
    }
    if ((r.award_decision || {}).status === "waiting") return "";
    if (!c.lines.some((l) => !l.awarded)) return `<p class="note-line" id="awardNote" role="status"></p>`;
    return `${UI.decisionBar({
      label: "Select the suppliers",
      fields: `<label class="field">Award reason<textarea id="awardReason" rows="2" aria-describedby="awardReasonHelp"></textarea><span id="awardReasonHelp" class="help">Required for an override or too few qualifying quotes</span></label>
        ${r.kind === "period" ? `<label class="field" style="min-width:0;"><span class="cell-muted" style="font-size:12px;"><input type="checkbox" id="regretNotes" checked> Send regret notes to the others</span></label>` : ""}`,
      actions: `<button type="button" class="btn" id="awardBtn"><i class="ti ti-check" aria-hidden="true"></i>${r.kind === "period" ? "Propose the award" : "Select these suppliers"}</button>`,
    })}<p class="note-line" id="awardNote" role="status"></p>`;
  },

  /** A period award waits for the po band's person: shown with what the decision covers and who decides it. */
  awardPanel(r) {
    const d = r.award_decision;
    if (!d) return "";
    const tax = Number(d.igst) ? `IGST ${UI.money(d.igst, true)}` : `CGST ${UI.money(d.cgst, true)} + SGST ${UI.money(d.sgst, true)}`;
    const approver = d.delegate_name || d.approver_name;
    const said = { waiting: `Waiting for ${approver || "the approver"}`, approved: "Approved", rejected: "Rejected", withdrawn: "Withdrawn by the buyer", stale: "Stale: the buyer selects again" }[d.status] || d.status;
    const tone = { waiting: "waiting", approved: "approved", rejected: "rejected", withdrawn: "draft", stale: "draft" }[d.status] || "draft";
    const letters = (d.letters || []).map((l) => `${this.esc(l.kind === "award" ? "Award letter" : "Regret note")} to ${this.docNo(l.supplier_code)}`).join(" · ");
    const contracts = (d.contracts || []).map((c) => `<a href="#/contracts/${this.esc(c)}">${this.esc(c)}</a>`).join(", ");
    const body = `
      <p style="margin:0 0 6px;">${UI.money(d.value_taxable, true)} before GST, ${tax}: <strong>${UI.money(d.value_total, true)}</strong> with GST · proposed by ${this.esc(d.proposed_by || "a buyer")}${d.rule ? ` · ${this.esc(ruleName(d.rule))}` : ""}</p>
      ${d.note ? `<p style="margin:0 0 6px;">${this.esc(this.quoteWords(d.note, r))}${d.note_source === "ai" ? ` <span class="cell-muted">(reworded by the assistant from the figures)</span>` : ""}</p>` : ""}
      ${d.decision_note ? `<p class="cell-muted" style="font-size:12px;margin:0 0 6px;">${this.esc(this.quoteWords(d.decision_note, r))}</p>` : ""}
      ${letters ? `<p class="cell-muted" style="font-size:12px;margin:0 0 6px;">${letters}</p>` : ""}
      ${contracts ? `<p style="margin:0 0 6px;">Draft rate contract: ${contracts} (the supplier accepts it, then a second person activates it)</p>` : ""}`;
    const fields = d.can_decide
      ? `<label class="field">Note (a reason is needed to reject)<textarea id="awardDecisionNote" rows="2"></textarea></label>`
      : "";
    const destructive = [
      d.can_decide ? `<button type="button" class="btn" id="awardReject">Reject</button>` : "",
      d.can_withdraw ? `<button type="button" class="btn" id="awardWithdraw">Withdraw</button>` : "",
    ].join("");
    const actions = `${d.can_decide ? '<button type="button" class="btn" id="awardApprove">Approve award</button>' : ""}${destructive ? `<details class="suite-overflow"><summary class="btn btn-sm">More actions</summary><div class="suite-overflow-body">${destructive}</div></details>` : ""}`;
    const withdrawField = d.can_withdraw
      ? `<label class="field">Why you withdraw it<input id="awardWithdrawReason"></label>`
      : "";
    return UI.card({
      title: `Award, round ${d.round}`,
      sub: UI.pill(said, tone),
      actions: UI.whyDrawer(`${UI.facts([["Approver", this.esc(approver)], ["Band", this.esc(d.band)], ["Rule", this.esc(ruleName(d.rule))]])}
        ${Why.awards(d.supplier_recommendations, r.comparison?.lines)}`),
      body,
      foot: (actions || withdrawField) ? UI.decisionBar({
        label: "Decide the award",
        fields: `${fields}${withdrawField}`,
        actions,
      }) : "",
    }) + `<p class="note-line" id="awardDecisionMsg" role="status"></p>`;
  },
  // ------------------------------------------------------------------ the other things on the page

  /** How each quote came: typed by a buyer, or read from the supplier's mail with its sender checked. */
  quotesCame(r) {
    const quotes = r.quotes || [];
    if (!quotes.length) return "";
    const names = new Map((r.suppliers || []).map(({ code, name }) => [code, name]));
    const columns = [
      { key: "quote", label: "Quote", width: 170 }, { key: "supplier", label: UI.label("supplier", "Supplier"), width: 190 },
      { key: "date", label: "Received", width: 108 }, { key: "channel", label: "How it came" },
      { key: "source", label: "Source", width: 75, sort: false },
    ];
    const rows = quotes.map((quote) => ({
      key: quote.quote_no,
      values: { date: quote.received_on },
      cells: {
        quote: this.esc(`Revision ${quote.revision || 1}`),
        supplier: UI.tableText(names.get(quote.supplier_code) || quote.supplier_code),
        date: UI.date(quote.received_on), channel: UI.tableText(this.cameBy(quote)),
        source: this.sourceButton(quote.quote_no, names.get(quote.supplier_code) || "Supplier quote"),
      },
    }));
    return UI.card({ title: "Quote sources",
      body: `<div data-rfq-table>${UI.dataTable({ label: "Quote sources", columns, rows, minWidth: 730 })}</div>` });
  },

  cameBy(q) {
    if (q.channel === "portal") return "Submitted through the supplier portal";
    if (q.channel === "email") {
      const checked = q.sender_auth && q.sender_auth.verdict === "pass";
      return `Email from ${q.sender_address || ""}, sender ${checked ? "checked" : "not checked"}`;
    }
    return `Entered by ${q.entered_by_name || "a buyer"}`;
  },

  /** A D-03 prospect of the category may be asked; its quote counts once its identity is checked. */
  invitePanel(r) {
    const c = r.comparison;
    if (!c || !(r.prospects_to_invite || []).length) return "";
    // the panel stays for every role; only a buyer may invite, and the line inside says so
    if (!c.can_quote) {
      return `<div class="filter-bar" style="margin-bottom:12px;">
        <span style="font-size:12px;color:var(--text-muted);">Invite a prospect</span>
        <span class="cell-muted">Inviting a prospect is a buyer's job; your role can read the request.</span>
      </div>`;
    }
    return `<div class="form-grid u-mb-3">
      <label class="field">Prospect
        <select id="prospectPick">${r.prospects_to_invite.map((p) => `<option value="${this.esc(p.code)}">${this.esc(p.name || "Prospect")}${p.checked ? "" : " · Identity check due"}</option>`).join("")}</select>
      </label>
      <div><button type="button" class="btn btn-sm" id="prospectInvite">Invite</button></div>
    </div><div class="note-line" id="prospectNote" role="status"></div>`;
  },

  /**
   * Replies the assistant read from the suppliers' mail, each waiting for a buyer to confirm or dismiss. This panel keeps
   * the `.panel` class the browser test looks for; everything in it is a suggestion until a person confirms it.
   */
  draftsPanel(r) {
    const open = (r.drafts || []).filter((d) => d.status === "pending" || d.status === "needs_person");
    if (!open.length) return "";
    const can = r.comparison && r.comparison.can_quote;
    const input = "background:var(--surface-sunken);border:1px solid var(--border);color:var(--text-primary);border-radius:6px;padding:5px 7px;font-size:12px;width:80px;";
    const cards = open.map((d) => {
      const who = this.esc(d.supplier_name || d.from || "Unknown sender");
      const problems = (d.problems || []).map((x) => `<li>${this.esc(x)}</li>`).join("");
      const notes = (d.assumptions || []).map((x) => `<li>${this.esc(x)}</li>`).join("");
      let body = "";
      if (d.status === "needs_person") {
        body = `<p style="margin:0;color:var(--color-warning-text);">This reply could not be read reliably. Enter the quote by hand if it is one.</p>`;
      } else if (d.intent === "quote") {
        body = `
          <div class="table-wrap"><table class="table" style="margin:6px 0;">
            <thead><tr>${this.th("item", "Item")}${this.th("price", "Price")}<th>Discount %</th><th>GST %</th><th>Days</th></tr></thead>
            <tbody>
              ${d.lines.map((l) => `
                <tr data-draft="${d.id}" data-line="${l.rfq_line_no}">
                  <td>${this.esc(l.name)}</td>
                  <td><input class="dPrice" value="${this.esc(l.unit_price)}" style="${input}" aria-label="Price for ${this.esc(l.name)}"></td>
                  <td><input class="dDisc" value="${this.esc(l.discount_pct)}" style="${input}width:60px;" aria-label="Discount for ${this.esc(l.name)}"></td>
                  <td><input class="dGst" value="${this.esc(l.gst_rate)}" style="${input}width:60px;" aria-label="GST rate for ${this.esc(l.name)}"></td>
                  <td><input class="dDays" value="${this.esc(l.delivery_days ?? "")}" style="${input}width:55px;" aria-label="Delivery days for ${this.esc(l.name)}"></td>
                </tr>`).join("")}
            </tbody>
          </table></div>
          <p class="cell-muted" style="font-size:11.5px;margin:0;">${d.valid_until ? `Valid until ${UI.date(d.valid_until)}` : "No validity date stated"}${Number(d.freight) ? ` · freight ${UI.money(d.freight, true)}` : ""}${Number(d.packing_forwarding) ? ` · packing ${UI.money(d.packing_forwarding, true)}` : ""}</p>`;
      } else if (d.intent === "decline") {
        body = `<p style="margin:0;">${who} says it will not quote${d.decline_reason ? `: “${this.esc(d.decline_reason)}”` : "."}</p>`;
      } else if (d.intent === "question") {
        body = `<p style="margin:0;">${who} asks: “${this.esc(d.question || "")}” <span class="cell-muted">(a task has been made for the buyer)</span></p>`;
      } else {
        body = `<p class="cell-muted" style="margin:0;">Nothing to enter from this reply.</p>`;
      }
      const confirmable = d.status === "pending" && (d.intent === "quote" || d.intent === "decline");
      return `<div style="padding:10px 0;border-top:1px solid var(--color-border);">
        <p style="margin:0 0 4px;"><strong>${who}</strong> <span class="cell-muted">· ${this.esc(d.subject || "")} · read as ${this.esc(d.intent || "unclear")}${d.confidence && Number(d.confidence) < 0.8 ? " · the reader was unsure, so check every figure" : ""}</span></p>
        ${body}
        ${problems ? `<ul style="margin:6px 0;padding-left:18px;font-size:11.5px;color:var(--color-danger-text);">${problems}</ul>` : ""}
        ${notes ? `<ul style="margin:6px 0;padding-left:18px;font-size:11.5px;color:var(--color-warning-text);">${notes}</ul>` : ""}
        <div class="btn-row" style="margin-top:8px;">
          <button type="button" class="btn btn-sm" data-preview-draft="${d.id}"><i class="ti ti-file-search" aria-hidden="true"></i> Preview source</button>
          ${can && confirmable ? `<button type="button" class="btn btn-primary btn-sm draftConfirm" data-id="${d.id}">${d.intent === "decline" ? "Confirm the refusal" : "Confirm this quote"}</button>` : ""}
          ${can ? `<button type="button" class="btn btn-sm draftDismiss" data-id="${d.id}">Dismiss</button>` : ""}
        </div>
        <p class="note-line draftNote" data-id="${d.id}" role="status"></p>
      </div>`;
    }).join("");
    return `<div class="panel" style="margin-bottom:12px;">
      <div class="panel-title">Replies read from email · ${plural(open.length, "reply", "replies")} to look at</div>
      <p class="cell-muted" style="margin:0 0 6px;font-size:12px;">The assistant read these from the suppliers' mail. Nothing counts until a buyer confirms it.</p>
      ${cards}
    </div>`;
  },

  // The engine's words, or the model's rewording of them (checked against the figures)
  noteWords(rec) {
    if (!rec) return "";
    return rec.ai_note
      ? `${this.esc(rec.ai_note)} ${UI.pill("Wording checked against the figures", "ai", { dot: false })}`
      : this.esc(rec.summary);
  },

  /**
   * Why these suppliers were asked, from the record's own figures: who was asked and why each qualifies, and the
   * suppliers left out with a real reason (category, place, eligibility). A reason that only restates the outcome
   * ("not asked, 3 are asked") is not a reason, so it is not shown; if that leaves nothing, the line is left out.
   */
  whySuppliersCard(r) {
    const rec = (r.recommendations || {}).rfq_draft;
    const f = rec && rec.figures;
    if (!rec || rec.status === "superseded" || !f) return "";
    const asked = (f.invitees || []).filter((i) => i.passes !== false);
    const restatesOutcome = /:\s*not asked,\s*\d+\s+suppliers?\s+are\s+asked/i;
    const leftOut = (f.left_out || []).map(String).filter((text) => !restatesOutcome.test(text));
    const body = `
      <p style="margin:0 0 8px;">${this.esc(plural(asked.length, "supplier"))} for ${this.esc(plural((f.lines || []).length, "item"))} delivered to ${this.esc(f.location_name || "")}, replies by ${UI.date(f.due_date)}.</p>
      ${asked.length ? Why.render({ title: "Invited suppliers", reasons: asked.map((i) => i.why ? `${i.name} · ${i.why}` : i.name), rule: ruleName(f.min_quotes_rule) }) : ""}
      ${leftOut.length ? `<p style="margin:0 0 4px;"><strong>Left out</strong></p><ul style="margin:0 0 10px;padding-left:18px;">${leftOut.map((text) => `<li>${this.esc(text)}</li>`).join("")}</ul>` : ""}
      ${f.min_quotes ? `<p class="cell-muted" style="margin:0;">At least ${this.esc(f.min_quotes)} quotes are wanted${f.min_quotes_rule ? ` (${this.esc(ruleName(f.min_quotes_rule) || f.min_quotes_rule)})` : ""}.</p>` : ""}
      ${f.note ? UI.callout("info", "", this.esc(f.note)) : ""}`;
    return UI.card({
      title: "Why These Suppliers Were Asked",
      body,
    });
  },

  /** Negotiation briefs: the rule's target price per held line, with a person's Use or Dismiss. */
  briefsPanel(r) {
    const briefs = ((r.recommendations || {}).briefs || []).filter((b) => b.status === "proposed" || b.status === "accepted" || b.status === "rejected");
    if (!briefs.length) return "";
    const rows = briefs.map((b) => {
      const f = b.figures || {};
      const refs = (f.references || []).map((x) => `${x.kind === "last_paid" ? "Last paid" : "Market"} ${UI.money(x.price, true)} · gap ${this.esc(contractPct(x.gap_pct))}%`);
      const open = b.status === "proposed" && Auth.can("rfq.create");
      return `<div style="padding:10px 0;border-top:1px solid var(--color-border);">
        <p style="margin:0 0 4px;"><strong>Line ${this.esc(b.line)}</strong> ${b.status !== "proposed" ? UI.pill(b.status === "accepted" ? "Used" : "Dismissed", b.status === "accepted" ? "approved" : "draft") : UI.pill("Proposed", "ai", { dot: false })}</p>
        ${Why.render({ title: "Negotiation target", reasons: refs, note: this.quoteWords(b.ai_note || b.summary, r) })}
        <p style="margin:0;">Target ${UI.money(f.target, true)} · saving at target ${UI.money(f.saving_at_target, true)}</p>
        ${open ? `<div class="btn-row" style="margin-top:8px;">
          <button type="button" class="btn btn-sm briefDecide" data-id="${this.esc(b.id)}" data-used="1">Use this brief</button>
          <button type="button" class="btn btn-sm briefDecide" data-id="${this.esc(b.id)}" data-used="0">Dismiss</button>
        </div>` : ""}
      </div>`;
    }).join("");
    return UI.card({
      title: "Negotiation Briefs",
      body: rows,
    });
  },

  noResponseCard(r) {
    const t = r.no_response_task;
    if (!t || (t.status !== "open" && t.status !== "overdue")) return "";
    return UI.callout("warning", t.title || "A supplier has not replied", `${this.esc(t.next || "")}${
      t.silent && t.silent.length ? `<div class="cell-muted" style="font-size:11.5px;">Did not reply: ${t.silent.map((x) => this.esc(x)).join(", ")}</div>` : ""
    }`);
  },

  extendCard(r) {
    if (r.status !== "sent") return "";
    const canExtend = Auth.can("rfq.send");
    return UI.card({
      title: "Close Later",
      sub: `Current deadline · ${UI.date(r.due_date)}`,
      // the card stays for every role; only a buyer moves the date, and the line inside says so
      body: canExtend
        ? `<div class="form-grid">
        ${UI.filterDateField({ label: "New closing date", name: "extendDate" })}
        <label>Reason<input type="text" id="extendReason" placeholder="Why the date moves"></label>
      </div>
      <div class="form-actions"><button type="button" class="btn btn-sm" id="extendBtn">Move the closing date</button></div>
      <p class="note-line" id="extendNote" role="status"></p>`
        : `<p class="cell-muted" style="margin:0;">Moving the closing date is a buyer's job; your role can read this request.</p>`,
    });
  },

  /** What the rules used were, so a decision stays reproducible; then where this record came from and what it made. */
  sideCards(r) {
    const c = r.comparison;
    const rules = [];
    const seen = new Set();
    (r.lines || []).forEach((l) => {
      if (l.route_rule && !seen.has(l.route_rule)) { seen.add(l.route_rule); rules.push(["Buying route", l.route_rule]); }
    });
    if (c && c.rule) rules.push(["Supplier selection", c.rule]);
    const rulesCard = rules.length
      ? UI.card({
        title: "The Rules Behind This Screen",
        body: `<dl class="facts facts-stack">${rules.map(([label, stored]) => `<div><dt>${this.esc(label)}</dt><dd>${this.esc(ruleName(stored) || stored)}<div class="cell-muted" style="font-size:11.5px;">stored as ${this.esc(stored)}</div></dd></div>`).join("")}</dl>`,
      })
      : "";
    const facts = [
      [r.kind === "period" ? "For" : "Request", r.kind === "period" ? `${UI.date(r.period_from)} to ${UI.date(r.period_to)}` : (r.request_no ? `<a href="#/requisitions/${this.esc(r.request_no)}">${this.esc(r.request_no)}</a>` : "")],
      ["Deliver to", this.esc(r.delivery_location_name || "")],
      ["Suppliers asked", String((r.suppliers || []).length)],
      ["Replies", c ? `${c.quotes_received} of ${c.invited}` : ""],
      ["Minimum quotes", r.min_quotes ? `${r.min_quotes}${r.min_quotes_rule ? ` (${this.esc(ruleName(r.min_quotes_rule) || r.min_quotes_rule)})` : ""}` : ""],
      ["Replies by", r.closed ? `${UI.date(r.due_date)} (closed)` : UI.date(r.due_date)],
      ["Sent", r.sent_at ? UI.date(r.sent_at) : "not yet"],
    ];
    const trace = [];
    trace.push({ who: "Request raised", when: r.created_at ? UI.date(r.created_at) : "", state: "done" });
    if (r.confirmed_at) trace.push({ who: "A buyer confirmed sending", when: UI.date(r.confirmed_at), state: "done" });
    if (r.sent_at) trace.push({ who: "Sent to the suppliers asked", when: UI.date(r.sent_at), state: "done" });
    (r.quotes || []).forEach((q) => trace.push({ who: `Quote received from ${this.supplierName(r, q.supplier_code)}`, when: UI.date(q.received_on), state: "done" }));
    const d = r.award_decision;
    if (d) trace.push({ who: `Award ${d.status === "waiting" ? "proposed" : d.status}`, role: d.proposed_by, state: d.status === "waiting" ? "now" : "done" });
    if (r.status === "awarded" && !d) trace.push({ who: "Suppliers selected", state: "done" });
    return `<div class="card-grid" style="margin-bottom:12px;">
      ${UI.card({ title: "This Request", body: UI.facts(facts) })}
      ${rulesCard}
      ${UI.tracePanel({ title: "Trace", rows: trace })}
    </div>`;
  },

  quoteForm(r) {
    const c = r.comparison;
    if (!c || !c.can_quote) return "";
    const input = "background:var(--surface-sunken);border:1px solid var(--border);color:var(--text-primary);border-radius:6px;padding:6px 8px;font-size:12.5px;";
    return `<div id="quoteForm" style="display:none;margin-bottom:12px;">
      ${UI.card({
        title: "Enter a Quote a Buyer Received",
        body: `<div class="form-grid" style="margin-bottom:12px;">
          <label>Supplier<select id="qSupplier" style="${input}">${r.suppliers.map((s) => `<option value="${this.esc(s.code)}">${this.esc(s.name)}</option>`).join("")}</select></label>
          ${UI.filterDateField({ label: "Valid until", name: "qValid" })}
          <label>Freight<input type="number" min="0" step="0.01" id="qFreight" style="${input}"></label>
          <label>Packing<input type="number" min="0" step="0.01" id="qPacking" style="${input}"></label>
        </div>
        <div class="table-wrap"><table class="table">
          <thead><tr>${this.th("item", "Item")}${this.th("price", "Price")}<th>Discount %</th><th>GST %</th><th>Days</th></tr></thead>
          <tbody>
            ${c.lines.map((l) => `
              <tr data-line="${l.rfq_line_no}">
                <td>${this.esc(l.name)} <span class="cell-muted">${this.esc(formatQty(l.qty))} ${this.esc(UI.unit(l.uom))}</span></td>
                <td><input type="number" min="0" step="0.0001" class="qPrice" style="${input}width:100px;" aria-label="Price for ${this.esc(l.name)}"></td>
                <td><input type="number" min="0" max="100" step="0.01" class="qDisc" style="${input}width:70px;" aria-label="Discount for ${this.esc(l.name)}"></td>
                <td><input type="number" min="0" max="100" step="0.01" class="qGst" style="${input}width:70px;" aria-label="GST rate for ${this.esc(l.name)}"></td>
                <td><input type="number" min="0" step="1" class="qDays" style="${input}width:60px;" aria-label="Delivery days for ${this.esc(l.name)}"></td>
              </tr>`).join("")}
          </tbody>
        </table></div>
        <div class="form-actions">
          <button type="button" class="btn btn-primary btn-sm" id="saveQuote">Save the quote</button>
          <button type="button" class="btn btn-sm" id="cancelQuote">Cancel</button>
        </div>
        <p class="note-line" id="quoteNote" role="status"></p>`,
      })}
    </div>`;
  },
  sourceButton(quote, label) {
    if (!quote) return "";
    return `<button type="button" class="btn btn-sm btn-ghost quote-source-trigger" data-preview-quote="${this.esc(quote)}"
      aria-label="Preview quotation · ${this.esc(label)}" title="Preview quotation">
      <i class="ti ti-file-search" aria-hidden="true"></i></button>`;
  },

  wireSources(host, r) {
    const base = `/api/rfqs/${encodeURIComponent(r.id)}`;
    const quoteEntry = (id, title = "Supplier quote") => ({ id, title, path: `${base}/quotes/${encodeURIComponent(id)}/source` });
    const choices = (r.comparison?.suppliers || []).map((quote) => quoteEntry(quote.quote_no, quote.name || quote.code));
    const request = async (path) => {
      const response = await Auth.fetch(path);
      if (!response.ok) throw await API.failure(path, response);
      return response;
    };
    const open = (opener, entries, compare = []) => {
      const panel = UI.openPreview(host, {
        id: "rfqQuoteSource", title: compare.length ? "Compare quotations" : "Quote source",
        number: entries[0]?.id,
        body: '<div class="quote-source-panel" data-rfq-source-body></div>',
      }, {
        opener,
        onClose: () => { source.quoteSourcesClose?.(false); },
      });
      if (compare.length) panel.classList.add("quote-compare-drawer");
      const source = panel.querySelector("[data-rfq-source-body]");
      QuoteSources.open(source, entries, request, opener, compare);
      // The outer dialog handles Close and Escape for both views.
      source.onkeydown = null;
      panel.querySelector("h2").focus({ preventScroll: true });
    };
    host.querySelectorAll("#compareQuotes, [data-preview-quote], [data-preview-draft]").forEach((button) => {
      button.addEventListener("click", () => {
        if (button.id === "compareQuotes") {
          open(button, [], choices);
        } else if (button.dataset.previewQuote) {
          const id = button.dataset.previewQuote;
          open(button, [choices.find((choice) => choice.id === id) || quoteEntry(id)]);
        } else {
          const draft = (r.drafts || []).find((item) => String(item.id) === button.dataset.previewDraft);
          if (draft) open(button, [{
            title: draft.supplier_name || draft.from || "Supplier reply",
            path: `${base}/quote-drafts/${encodeURIComponent(draft.id)}/source`,
            draft: true,
          }]);
        }
      });
    });
  },

  wire(r) {
    const on = (id, fn) => { const el = document.getElementById(id); if (el) el.addEventListener("click", fn); };
    const rerender = () => this.renderDetail(document.getElementById("appContent"), r.id);
    const say = (id, words) => { const el = document.getElementById(id); if (el) el.textContent = words; };
    // the tab the person was on survives a redraw of this same request
    const tabs = document.getElementById("rfqTabs");
    if (tabs) tabs.addEventListener("click", (e) => { const b = e.target.closest("button[data-tab]"); if (b) this.tabOf = { id: r.id, key: b.dataset.tab }; });

    const validity = document.querySelector('[name="qValid"]');
    if (validity) {
      validity.required = false;
      if (validity.value === "—") validity.value = "";
    }
    on("extendBtn", async () => {
      const due = this.readDate(document, "extendDate");
      if (!due) return;
      const res = await API.postJSON(`/api/rfqs/${encodeURIComponent(r.id)}/extend`, {
        due_date: due,
        reason: document.getElementById("extendReason").value,
      });
      if (res.ok) return rerender();
      say("extendNote", res.data.detail || "The closing date was not moved.");
    });

    document.querySelectorAll(".briefDecide").forEach((btn) => btn.addEventListener("click", async () => {
      const res = await API.postJSON(`/api/recommendations/${btn.dataset.id}/decide`, { used: btn.dataset.used === "1" });
      if (res.ok) return rerender();
    }));

    on("addQuoteBtn", () => {
      const form = document.getElementById("quoteForm");
      if (form) { UI.showTabOf(form); form.style.display = "block"; form.scrollIntoView({ behavior: "smooth", block: "center" }); }
    });
    on("cancelQuote", () => { const form = document.getElementById("quoteForm"); if (form) form.style.display = "none"; });
    on("saveQuote", async () => {
      const validUntil = this.readDate(document, "qValid", true);
      if (validUntil === null) return;
      const rows = [...document.querySelectorAll("#quoteForm tbody tr")]
        .map((tr) => ({
          rfq_line_no: Number(tr.dataset.line),
          unit_price: tr.querySelector(".qPrice").value,
          discount_pct: tr.querySelector(".qDisc").value,
          gst_rate: tr.querySelector(".qGst").value,
          delivery_days: tr.querySelector(".qDays").value,
        }))
        .filter((l) => l.unit_price !== "");
      const res = await API.postJSON(`/api/rfqs/${encodeURIComponent(r.id)}/quotes`, {
        supplier_code: document.getElementById("qSupplier").value,
        valid_until: validUntil,
        freight: document.getElementById("qFreight").value,
        packing_forwarding: document.getElementById("qPacking").value,
        lines: rows,
      });
      if (res.ok) return rerender();
      say("quoteNote", res.data.detail || "The quote was not saved.");
    });

    document.querySelectorAll(".draftConfirm").forEach((btn) => btn.addEventListener("click", async () => {
      const id = btn.dataset.id;
      const edits = {};
      document.querySelectorAll(`tr[data-draft="${id}"]`).forEach((tr) => {
        edits[tr.dataset.line] = {
          unit_price: tr.querySelector(".dPrice").value,
          discount_pct: tr.querySelector(".dDisc").value,
          gst_rate: tr.querySelector(".dGst").value,
          delivery_days: tr.querySelector(".dDays").value,
        };
      });
      const note = document.querySelector(`.draftNote[data-id="${id}"]`);
      btn.disabled = true;
      try {
        const res = await API.postJSON(`/api/quote-drafts/${id}/confirm`, { edits });
        if (res.ok) return rerender();
        if (note) note.textContent = this.failWords(res, "That did not work.");
      } catch {
        if (note) note.textContent = "That did not work: the server could not be reached. Try again.";
      } finally {
        if (btn.isConnected) btn.disabled = false;
      }
    }));
    document.querySelectorAll(".draftDismiss").forEach((btn) => btn.addEventListener("click", async () => {
      const res = await API.postJSON(`/api/quote-drafts/${btn.dataset.id}/dismiss`, {});
      if (res.ok) return rerender();
      const note = document.querySelector(`.draftNote[data-id="${btn.dataset.id}"]`);
      if (note) note.textContent = res.data.detail || "That did not work.";
    }));

    this.wireLetterPreview(r, document);
    on("rfqOpenLetter", () => document.getElementById("previewLetter")?.click());
    on("rfqOpenAward", () => {
      const target = document.getElementById("awardApprove") || document.getElementById("awardBtn");
      if (!target) return;
      UI.showTabOf(target);
      (document.getElementById("awardReason") || document.getElementById("awardDecisionNote") || target).focus();
      target.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
    document.querySelectorAll(".rfqPreview").forEach((a) => a.addEventListener("click", (e) => {
      e.preventDefault();
      const chosen = document.getElementById("rqLetterPick");
      if (chosen) chosen.value = a.dataset.supplier;
      this.letter(r, a.dataset.supplier, a.dataset.name);
      const box = document.getElementById("rfqPreview");
      if (box) { UI.showTabOf(box); box.scrollIntoView({ behavior: "smooth", block: "center" }); }
    }));
    document.querySelectorAll(".rfqPdf").forEach((a) => a.addEventListener("click", (e) => {
      e.preventDefault();
      this.openPdf(`/api/rfqs/${encodeURIComponent(r.id)}/suppliers/${encodeURIComponent(a.dataset.supplier)}/pdf`);
    }));
    document.querySelectorAll(".rfqQuoteForm").forEach((a) => a.addEventListener("click", async (e) => {
      e.preventDefault();
      const res = await Auth.fetch(`${API.base}/api/rfqs/${encodeURIComponent(r.id)}/quote-form`);
      if (!res.ok) return;
      const link = document.createElement("a");
      link.href = URL.createObjectURL(await res.blob());
      link.download = `${r.id}-quotation-form.xlsx`;
      link.click();
    }));

    // The award: one supplier per line as ticked, or a split of a line
    on("awardBtn", (e) => {
      const button = e.currentTarget;
      UI.confirmInline(button, {
        question: `Award ${r.id} as selected?`,
        onYes: async () => {
          button.disabled = true;
          try {
            await award();
          } catch {
            say("awardNote", "The selection was not saved: the server could not be reached. Try again.");
          } finally {
            if (button.isConnected) button.disabled = false;
          }
        },
      });
    });
    const award = async () => {
      const choices = {};
      const splits = {};
      document.querySelectorAll('input[type="radio"][name^="pick-"]:checked').forEach((el) => {
        const line = el.name.replace("pick-", "");
        if (el.value === "__split__") splits[line] = JSON.parse(el.dataset.parts);
        else choices[line] = el.value;
      });
      const reason = document.getElementById("awardReason");
      const regret = document.getElementById("regretNotes");
      const res = await API.postJSON(`/api/rfqs/${encodeURIComponent(r.id)}/award`, {
        choices, splits, reason: reason ? reason.value : "", ...(regret ? { regret_notes: regret.checked } : {}),
      });
      if (res.ok && (res.data.status === "waiting" || res.data.status === "award_proposed")) {
        await rerender();
        say("awardNote", res.data.status === "award_proposed"
          ? `Waiting for ${res.data.approver_name || "the approver"} to decide this award.`
          : `${res.data.message} (proposal ${res.data.proposal_id}).`);
        return;
      }
      if (res.ok && (res.data.conditional || []).length) {
        await rerender();
        say("awardNote", `Conditional award (${res.data.conditional.join(", ")}): no order until the supplier is activated.`);
        return;
      }
      if (res.ok) return rerender();
      say("awardNote", this.failWords(res, "The selection was not saved."));
    };

    const decide = async (path, body) => {
      try {
        const res = await this.postAwardDecision(r.id, path, body);
        if (res.ok) return rerender();
        say("awardDecisionMsg", this.failWords(res, "That did not work."));
      } catch {
        say("awardDecisionMsg", "That did not work: the server could not be reached. Try again.");
      }
    };
    on("awardApprove", (e) => UI.confirmInline(e.currentTarget, {
      question: `Approve the award of ${r.id}?`,
      onYes: () => { const note = document.getElementById("awardDecisionNote"); return decide("approve", { note: note ? note.value : "" }); },
    }));
    on("awardReject", () => { const note = document.getElementById("awardDecisionNote"); decide("reject", { reason: note ? note.value : "" }); });
    on("awardWithdraw", () => { const why = document.getElementById("awardWithdrawReason"); decide("withdraw", { reason: why ? why.value : "" }); });

    // Sending: the buyer confirms from the letters above (D42). A failed send keeps the request and offers the same action again.
    const confirmOneSend = async (button) => {
      const confirm = document.getElementById("confirmOne");
      const retry = document.getElementById("confirmOneRetry");
      const note = document.getElementById("confirmOneNote");
      const buttons = [...new Set([button, confirm, retry].filter(Boolean))];
      buttons.forEach((btn) => { btn.disabled = true; });
      if (retry) retry.hidden = true;
      if (note) note.textContent = "";
      try {
        const res = await API.postJSON("/api/rfqs/confirm-send", { rfqs: [r.id] });
        const one = res.ok && res.data && Array.isArray(res.data.results) ? res.data.results[0] : null;
        if (one && one.status === "sent") {
          await rerender();
          return UIFlow.next("rfq", r.id, document.getElementById("rfqNext"));
        }
        const reason = String((one && one.reason) || this.failWords(res, "the server did not give a reason.")).trim();
        say("confirmOneNote", `${r.id} was not sent: ${reason}${/[.!?]$/.test(reason) ? "" : "."} Try again.`);
        if (retry) retry.hidden = false;
      } catch {
        say("confirmOneNote", `${r.id} was not sent: the server could not be reached. Try again.`);
        if (retry) retry.hidden = false;
      } finally {
        buttons.forEach((btn) => { if (btn.isConnected) btn.disabled = false; });
      }
    };
    const askSend = (button) => UI.confirmInline(button, {
      question: `Send ${r.id} to its suppliers?`,
      onYes: () => confirmOneSend(button),
    });
    on("confirmOne", (e) => askSend(e.currentTarget));
    on("confirmOneRetry", (e) => askSend(e.currentTarget));

    on("prospectInvite", async () => {
      const pick = document.getElementById("prospectPick");
      if (!pick) return;
      const res = await API.postJSON(`/api/rfqs/${encodeURIComponent(r.id)}/prospects`, { supplier_code: pick.value });
      if (res.ok) return rerender();
      say("prospectNote", res.data.detail || "The prospect was not invited.");
    });
  },
};
