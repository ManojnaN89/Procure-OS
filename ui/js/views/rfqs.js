/** Quotations, invitations, comparison, counter-offers and award decisions. */
const RfqsView = {
  unmount() {
    this.stopItemReads?.();
  },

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
    return UI.documentNumber(text);
  },

  STATE_TONE: { invited: "sent", replied: "approved", declined: "draft", failed: "blocked", "not yet sent": "draft" },

  ROUTE_WORDS: { contract: "Contract price", single_source: "Single source", emergency: "Emergency", reorder: "Safe reorder", rfq: "Quotation", direct: "Direct buy", manual: "Direct buy", best_vendor: "Best supplier" },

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
    compare: { label: "Ready to compare", rows: (r) => r.status === "sent" && r.quote_count > 0 &&
      (r.quote_count >= r.vendor_count || r.due_date < businessToday()) && !r.counter_offer_pending },
    counter: { label: "Counter-offer", rows: (r) => r.counter_offer_pending },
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
    this.stopItemReads?.();
    this.itemDetails = new Map();
    const canCreate = Auth.can("rfq.create");
    this.mine = params.mine === "1";
    this.view = Object.hasOwn(this.VIEWS, params.tab) ? params.tab : this.savedView();
    container.innerHTML = `
      <div class="page-header page-header-row">
        <h1>RFQs &amp; quotes</h1>
        <div class="page-actions">
          ${canCreate ? '<button type="button" class="btn btn-primary" id="newPeriodRfq">New RFQ</button>' : ""}
          ${canCreate ? '<button type="button" class="btn" id="rfqEnterQuote" hidden>Record a supplier’s quote</button>' : ""}
        </div>
      </div>
      <div id="periodForm"></div>
      <div class="buying-list-tools"><div id="rfqViews"></div>
        <div class="table-toolbar"><label class="u-row"><input type="checkbox" id="rfqMine"${this.mine ? " checked" : ""}> Mine</label><label class="table-search"><span class="sr-only">Search RFQs</span>
          <input id="listSearch" type="search" placeholder="Search RFQs" value="${this.esc(params.search)}"></label></div>
      </div>
      <div id="confirmNote" class="note-line" role="status"></div>
      <div class="buying-workspace"><div id="tableWrap">${UI.skeletonRows(4, "Loading RFQs")}</div>
        <aside class="u-stack"><div id="rfqRecommendations"></div></aside></div>
      <div id="rfqPreviewHost"></div>`;
    container.querySelector("#newPeriodRfq")?.addEventListener("click", () => this.periodForm());
    container.querySelector("#rfqMine")?.addEventListener("change", (event) => {
      this.mine = event.target.checked;
      Router.rememberFilters({ mine: this.mine ? "1" : "0" });
      this.drawRows();
    });
    UI.bindSearch(container.querySelector("#listSearch"), (query) => {
      Router.rememberFilters({ search: query || null });
      this.listTable?.search(query);
    });
    WorkRecommendations.attach(container.querySelector("#rfqRecommendations"), "rfq", undefined, { dashboard: true });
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
    this.stopItemReads?.();
    const wrap = document.getElementById("tableWrap");
    const chips = document.getElementById("rfqViews");
    if (!wrap || !chips) return;
    const rows = this.mine ? this.rows.filter((row) => row.mine) : this.rows;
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
    const enter = document.getElementById("rfqEnterQuote");
    const quoteable = rows.filter((row) => row.status === "sent" && row.due_date >= businessToday());
    if (enter) {
      enter.hidden = !quoteable.length;
      enter.onclick = () => this.pickQuoteRfq(wrap, quoteable, enter);
    }
    const canSend = Auth.can("rfq.send");
    const bulk = canSend && shown.some((r) => r.waiting_to_send) ? UI.bulkBar({
      actions: '<button type="button" class="btn btn-sm" id="confirmSelected">Send selected</button>',
    }) : "";
    const list = UI.dataTable({
      label: "RFQs and quotations", select: !!bulk, open: true, minWidth: 645,
      columns: [
        { key: "rfq", label: UI.label("rfq", "RFQ") },
        { key: "quotes", label: "Quotes", numeric: true, width: 112 },
        { key: "due", label: "Reply by", width: 111 }, { key: "status", label: "Status", width: 125 },
        { key: "actions", label: "", sort: false, width: 145 },
      ],
      rows: shown.map((r) => ({
        key: r.id, selectable: r.waiting_to_send,
        values: { rfq: r.title, due: r.due_date, quotes: r.quote_count },
        cells: {
          rfq: this.registerRecord(this.panelTitle(this.itemDetails?.get(r.id) || r), r.id) +
            (r.estimate == null ? "" : UI.tableText(UI.wholeMoney(r.estimate) + " estimate", "cell-muted")),
          quotes: this.replyDots(r), due: UI.date(r.due_date),
          status: r.counter_offer_pending ? UI.statusChip("Counter-offer sent", "info") : r.status === "sent" && r.quote_count > 0
            ? UI.statusChip(`${plural(r.quote_count, "quote")} in`, "info")
            : `${statusBadge(r.status)}<div class="cell-muted">${this.esc(this.waitsFor(r))}</div>`,
          actions: `<button type="button" class="btn btn-sm" data-row-open${r.quote_count ? " data-compare-rfq" : ""}>
            ${canSend && r.waiting_to_send ? "Send" : r.quote_count ? "Compare" : "View"}</button>
            ${r.can_remind && r.replies?.some((s) => ["Sent", "Viewed"].includes(s.state)) ?
              '<button type="button" class="btn btn-sm" data-rfq-list-reminder>Send reminder</button>' : ""}
            ${r.can_edit_invitees ? '<button type="button" class="btn btn-sm" data-row-open data-rfq-list-invite>Invite another</button>' :
              this.prospectLink(this.itemDetails?.get(r.id))}`,
        },
      })),
      empty: view.emptyTitle || "No RFQs",
      emptyActions: rows.length ? "" : '<a class="btn btn-sm" href="#/requisitions">Approved requests</a>',
    });
    wrap.innerHTML = `<div>${bulk}${list}</div>${rows.length === 500 ? '<div class="card-foot cell-muted">First 500 records</div>' : ""}`;
    this.stopItemReads = showRegisterItemNames(wrap, (no) =>
      this.itemDetails?.has(no) ? null : API.getRfq(encodeURIComponent(no)), (row, record) => {
      this.itemDetails?.set(record.id, record);
      const name = row.querySelector(".suite-record-name");
      if (name) name.textContent = name.title = this.panelTitle(record);
      const actions = row.querySelector('[data-column="actions"]');
      actions?.insertAdjacentHTML("beforeend", this.prospectLink(record));
    });
    const button = wrap.querySelector("#confirmSelected");
    this.listTable = UI.bindTable(wrap.firstElementChild, {
      onOpen: (key, opener) => this.previewRfq(key, opener),
      onSelection: (keys) => { if (button) button.disabled = !keys.length; },
    });
    this.listTable.search(document.getElementById("listSearch")?.value || "");
    wrap.querySelectorAll("[data-rfq-list-reminder]").forEach((reminder) => {
      const r = shown.find((row) => row.id === reminder.closest("tr").dataset.rowKey);
      this.wireReminder(reminder, r, () => this.loadRows());
    });
    if (button) button.onclick = async () => {
      const keys = this.listTable.selected();
      if (keys.length) await this.sendSelected(keys, document.getElementById("confirmNote"));
    };
  },

  replyDots(r) {
    const tone = { Quoted: "success", Viewed: "info", Declined: "danger", Sent: "border-strong", "To send": "border" };
    return `<div style="display:flex;justify-content:flex-end;flex-wrap:wrap;gap:3px">${(r.replies || []).map(({ supplier, state }) =>
      `<span role="img" aria-label="${this.esc(supplier + " · " + state)}" title="${this.esc(supplier + " · " + state)}"
        style="display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--color-${tone[state] || "border"})"></span>`).join("")}</div>` +
      this.esc(`${r.quote_count} of ${r.vendor_count}`);
  },

  prospectLink(record) {
    return record?.status === "sent" && record.comparison?.can_quote && record.prospects_to_invite?.length
      ? `<a class="btn btn-sm" href="#/rfqs/${encodeURIComponent(record.id)}?tab=suppliers">Invite another</a>` : "";
  },

  pickQuoteRfq(host, rows, opener) {
    const panel = UI.openPreview(host, { id: "pick-rfq-quote", title: "Record a supplier’s quote",
      body: `<label class="field">RFQ<select data-quote-rfq>${rows.map((r) =>
        `<option value="${this.esc(r.id)}">${this.esc(this.panelTitle(this.itemDetails?.get(r.id) || r))} · ${this.esc(r.id)}</option>`).join("")}</select></label>`,
      footer: '<button type="button" class="btn btn-primary" data-go-quote>Continue</button>' }, { opener });
    panel.querySelector("[data-go-quote]").onclick = () => {
      const id = panel.querySelector("[data-quote-rfq]").value;
      window.location.hash = `#/rfqs/${encodeURIComponent(id)}?tab=quotes&enterQuote=1`;
    };
  },

  registerRecord(title, no) {
    return `<button type="button" class="suite-record" data-row-open>
      ${UI.tableText(title, "suite-record-name")}${UI.tableText(no, "suite-record-context")}</button>`;
  },

  waitsFor(r) {
    if (r.waiting_to_send) return "Confirm send";
    if (r.status === "draft") return "Invite suppliers";
    if (r.status === "sent") return Number(r.vendor_count) > Number(r.quote_count) ? "Supplier replies" : "Compare quotes";
    if (r.status === "award_proposed") return "Approve award";
    return r.status === "awarded" ? "Create order" : "—";
  },

  supplierGroup(r) {
    const category = r.title?.split(": ")[0] || r.category_code || this.panelTitle(r);
    const names = (r.suppliers || r.replies || []).map((s) => s.name || s.supplier).join(", ") || "no suppliers selected";
    const place = r.delivery_location_name ? ` at ${r.delivery_location_name}` : "";
    return `${category}${place} → ${names}`;
  },

  async confirmSend(records) {
    const grouped = records.length > 1 && records.some((r, i) =>
      r.request_no && records.slice(i + 1).some((other) => other.request_no === r.request_no));
    const intro = grouped ? "Items are split by supplier category and delivery location.\n"
      : records.length === 1 && records[0].split_count > 1 ?
        `This request was split into ${plural(records[0].split_count, "quotation request")} by supplier category and delivery location.\n` : "";
    return UI.confirmAction({
      title: `Send ${records.length === 1 ? records[0].id : plural(records.length, "quotation request")}?`,
      message: intro + records.map((r) => `${r.id} · ${this.supplierGroup(r)}`).join("\n"),
      confirmLabel: "Confirm and send",
    });
  },

  async sendSelected(keys, note, close, reload, records = null) {
    try {
      const review = records || await Promise.all(keys.map((key) => API.getRfq(encodeURIComponent(key))));
      if (review.some((r) => !r?.suppliers)) throw new Error("The supplier list could not load.");
      if (!await this.confirmSend(review)) return;
      await this.sendReviewed(keys, note, close, reload);
    } catch (error) {
      if (note?.isConnected) note.textContent = error.message;
      UI.toast(error.message || "The quotation requests could not be sent.", "error", "#/rfqs");
    }
  },

  async sendReviewed(keys, note, close, reload) {
    const res = await API.postJSON("/api/rfqs/confirm-send", { rfqs: keys });
    if (!res.ok) throw new Error(this.failWords(res, "RFQs could not be sent."));
    const refused = res.data.results.filter((x) => x.status !== "sent");
    if (close && refused.length) throw new Error(refused.map((x) => x.reason).join(" · "));
    close?.();
    const sent = keys.length - refused.length;
    const sentId = sent === 1 ? keys.find((key) => !refused.some((x) => x.rfq_no === key)) : "";
    if (sent) {
      const numbers = keys.filter((key) => !refused.some((x) => x.rfq_no === key));
      UI.toast(`${numbers.join(", ")} sent · Waiting for supplier quotes${refused.length ? ` · ${plural(refused.length, "RFQ")} could not be sent` : ""}`,
        refused.length ? "warning" : "success", sentId ? `#/rfqs/${encodeURIComponent(sentId)}` : "#/rfqs");
    } else if (refused.length) {
      UI.toast(`${keys.join(", ")} could not be sent. Review the supplier list and try again.`, "error", "#/rfqs");
    }
    if (reload) { await reload({ status: "sent" }); return; }
    if (!note?.isConnected) return;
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
      ["Items", this.esc(plural(r.lines?.length || 0, "item"))],
      ["Invited suppliers", this.esc(r.suppliers?.length || 0)],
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

  async previewRfq(key, opener, { host = document.getElementById("rfqPreviewHost"),
    row = this.rows?.find((r) => r.id === key), onUpdate } = {}) {
    if (!host || host.firstElementChild || !row) return;
    const href = `#/rfqs/${encodeURIComponent(key)}`;
    const options = { id: "rfqListPanel", title: this.panelTitle(this.itemDetails?.get(key) || row), number: key,
      status: statusBadge(row.status), modal: true, href };
    host.innerHTML = UI.sidePanel({ ...options, body: UI.skeletonRows(3, "Loading RFQ") });
    const panel = host.firstElementChild;
    const showType = () => {
      const type = panel.querySelector(".suite-side-number .document-type");
      if (type) type.textContent = "Request for quotation";
    };
    showType();
    const table = onUpdate ? null : this.listTable;
    const note = document.getElementById("confirmNote");
    table?.select(key);
    const binding = { opener, onClose: () => table?.select(null) };
    UI.bindPanel(panel, binding);
    const body = panel.querySelector(".suite-side-body");
    try {
      const r = await API.getRfq(encodeURIComponent(key));
      if (!panel.isConnected) return;
      const send = r.status === "draft" && r.proposal_id && r.suppliers.length && Auth.can("rfq.send") && r.can_edit_invitees;
      const remind = r.can_remind && r.comparison?.waiting_for?.length;
      const footer = `<div class="btn-row">${send ? '<button type="button" class="btn btn-primary" data-panel-send>Review and send</button>' : ""}
        ${remind ? '<button type="button" class="btn btn-primary" data-remind>Send reminder</button>' : ""}
        ${r.can_edit_invitees ? '<button type="button" class="btn" data-edit-invitees>Edit suppliers</button>' : ""}
        ${r.award_decision?.status === "waiting" ? `<a class="btn" href="${href}">Review award</a>` : ""}</div>`;
      const compare = r.comparison?.quotes_received && (opener?.hasAttribute("data-compare-rfq") || r.status !== "draft");
      const events = this.activity(r);
      const tabs = [
        { key: "quotes", label: "Quotes", html: compare ? this.comparisonLines(r, { select: false })
          + this.negotiationCard(r) + this.roundCharts(r)
          : this.suppliersInsight(r) + UI.recordEmpty("No quotes received yet.") + this.itemsTable(r) },
        { key: "suppliers", label: "Suppliers", html: this.suppliersSummary(r, true, href) },
        { key: "activity", label: "Activity", html: '<div data-record-activity></div>' +
          (events.length ? TrackView.activityLines(events) : UI.recordEmpty("No activity recorded.")) },
      ];
      UI.refreshPanel(panel, { ...options,
        title: this.panelTitle(r), status: statusBadge(r.status),
        facets: [...this.rfqFacets(r), ["Purchase request", r.request_no ? UI.documentNumber(r.request_no) : ""]],
        tabs, footer, active: opener?.hasAttribute("data-rfq-list-invite") ? "suppliers" : "quotes" });
      void UI.activity(panel.querySelector("[data-record-activity]"), { type: "rfq", id: r.id });
      panel.querySelector(".suite-side-body").insertAdjacentHTML("afterbegin",
        this.statusStrip(r, href) + (send ? this.suppliersSummary(r, true, href) : "") + (compare ? this.comparisonReasons(r) : ""));
      showType();
      const close = UI.bindPanel(panel, { ...binding, focus: false });
      this.fillOwner(panel, r);
      this.wireSources(panel, r);
      const refresh = async () => {
        close();
        if (onUpdate) await onUpdate({ status: r.status });
        else await this.loadRows();
      };
      this.wireSupplierActions(panel, r, refresh);
      this.wireNegotiation(panel, r, refresh);
      if (opener?.hasAttribute("data-rfq-list-invite")) panel.querySelector("[data-edit-invitees]")?.click();
      panel.querySelector("[data-panel-send]")?.addEventListener("click", (event) => {
        const button = event.currentTarget;
        const preview = panel.querySelector("#rfqPreview");
        if (preview) {
          if (!preview.querySelector(".rfqPreviewPdf")) {
            panel.querySelector("#previewLetter")?.click();
            return;
          }
          this.sendSelected([r.id], note, close, onUpdate, [r]);
          return;
        }
        const host = document.createElement("div");
        panel.querySelector(".suite-side-body").prepend(host);
        host.innerHTML = this.letterCard(r, false);
        this.wireLetterPreview(r, host);
        host.querySelector("#previewLetter")?.click();
        button.textContent = "Confirm and send";
        host.scrollIntoView({ block: "start" });
      });
    } catch (error) {
      if (panel.isConnected) (panel.querySelector(".suite-side-body") || body).innerHTML = error.status === 403
        ? UI.noAccess({ what: "this RFQ" }) : UI.errorState({ title: "RFQ could not load" });
    }
  },

  panelTitle(r) {
    const names = [...new Set((r.lines || []).map((line) => line.name).filter(Boolean))];
    const only = r.lines?.length === 1 && r.lines[0];
    if (only?.name && only.qty != null) return `${only.name} · ${UI.quantity(only.qty, only.uom)}`;
    if (names.length) return names[0] + (names.length > 1 ? ` + ${names.length - 1} more` : "");
    const title = r.title?.replace(/\s+for\s+\S+$/, (ending) =>
      UI.documentInfo(ending.trim().slice(4)) ? "" : ending);
    return title || (r.kind === "period" ? "Period quotation" : "Request for quotation");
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
    this.showRelatedQuotations(container, r);
    this.wireSources(container, r);
    AutopilotUI.mountRecord(container, "rfq", r.id);
    const params = Router.context?.params || {};
    const quote = (r.quotes || []).find((entry) => entry.quote_no === params.quote);
    const draft = (r.drafts || []).find((entry) => String(entry.id) === params.quoteDraft);
    void DecisionTrail.mount(container.querySelector("[data-rfq-decision-trail]"), {
      type: quote ? "quote" : draft ? "quote_draft" : "rfq",
      id: quote?.quote_no || draft?.id || r.id, reveal: params.trail === "1",
    });
    void UI.activity(container.querySelector("[data-record-activity]"), { type: "rfq", id: r.id, decisionTrail: false });
    FlowStrip.planFor("rfq", r.id, "rfqPlan"); // where this request sits on its plan line
    SupplierMessages.mount(document.getElementById("supplierMessagesBox"), "rfqs", r.id);
  },

  head(r) {
    const send = r.status === "draft" && r.proposal_id && Auth.can("rfq.send");
    const award = r.comparison?.can_award && !this.roundPending(r) && r.comparison.lines.some((line) => !line.awarded)
      && r.award_decision?.status !== "waiting" && !r.award_waiting;
    const decide = r.award_decision?.can_decide;
    const primary = send ? '<button type="button" class="btn" id="rfqOpenLetter">Preview supplier letters</button>'
      : r.award_waiting ? this.awardWaitingNotice(r.award_waiting)
      : award || decide ? `<button type="button" class="btn btn-primary" id="rfqOpenAward">${decide ? "Review award" : "Award"}</button>` : "";
    const actions = primary + (r.can_edit_invitees ? '<button type="button" class="btn" data-edit-invitees>Edit suppliers</button>' : "")
      + (r.can_remind && r.comparison?.waiting_for?.length ? '<button type="button" class="btn" data-remind>Send reminder</button>' : "")
      + (r.kind === "period" && ["draft", "sent"].includes(r.status) && Auth.can("rfq.create") ?
        '<button type="button" class="btn" data-withdraw-rfq>Withdraw</button>' : "");
    return this.backLink() + UI.objectHeader({
      title: this.panelTitle(r),
      number: r.id, status: statusBadge(r.status), facets: this.rfqFacets(r), actions,
    }) + this.comparisonReasons(r) + '<div id="rfqNext"></div>';
  },

  statusStrip(r, href = "") {
    if (r.status !== "sent") return "";
    const sent = (r.suppliers || []).filter((s) => s.invited_at).length;
    const waiting = r.comparison?.waiting_for?.length || 0;
    const next = r.closed ? "Replies closed. The buyer reviews the quotes or extends the closing date."
      : waiting ? `Waiting for ${plural(waiting, "supplier")}. Record quotes as they arrive, then compare.`
      : "The buyer reviews replies and compares quotes.";
    return `<section class="rfq-status-strip" aria-label="RFQ status">
      <strong>Sent to ${this.esc(plural(sent, "supplier"))}${r.sent_at ? ` · ${UI.date(r.sent_at)}` : ""}</strong>
      <span>Closes ${UI.date(r.due_date)}</span><span>${this.esc(next)}</span>
      ${href ? `<a href="${href}?tab=quotes">Open quotes</a>` : '<button type="button" class="btn btn-sm" data-rfq-open-quotes>Open quotes</button>'}
    </section>`;
  },

  async showRelatedQuotations(container, r) {
    const target = container.querySelector("[data-rfq-related-groups]");
    if (!target || !r.request_no) return;
    const rows = await API.getJSON("/api/rfqs").catch(() => []);
    if (!target.isConnected || !Array.isArray(rows)) return;
    const groups = rows.filter((row) => row.request_no === r.request_no);
    if (groups.length < 2) return;
    r.split_count = groups.length;
    const list = groups.map((group) => {
      const link = UI.documentNumber(group.id, { href: `#/rfqs/${encodeURIComponent(group.id)}` });
      return `<li>${link} · ${this.esc(this.supplierGroup(group))} · ${statusBadge(group.status)}</li>`;
    }).join("");
    target.innerHTML = UI.card({
      title: `${plural(groups.length, "quotation request")} for ${this.esc(r.request_no)}`,
      body: `<p class="cell-muted">Items are split by supplier category and delivery location.</p><ul class="u-list">${list}</ul>`,
    });
  },

  page(r) {
    const c = r.comparison || {};
    const toCheck = (r.drafts || []).filter((d) => d.status === "pending" || d.status === "needs_person").length;
    const tabs = [
      { key: "quotes", label: "Quotes", count: toCheck || c.quotes_received || "", hot: !!toCheck,
        html: `<div data-autopilot-award></div>${this.comparisonCard(r)}${this.roundCharts(r)}${this.awardPanel(r)}${this.negotiationCard(r)}
          ${this.noResponseCard(r)}${this.draftsPanel(r)}${this.quoteForm(r)}` },
      { key: "suppliers", label: "Suppliers", count: (r.suppliers || []).length,
        html: `${this.suppliersCard(r)}${this.invitePanel(r)}${this.letterCard(r, false)}${this.extendCard(r)}<div id="supplierMessagesBox"></div>` },
      { key: "activity", label: "Activity", html: `<div data-record-activity></div><div data-autopilot-activity></div>
        ${UI.card({ title: "Activity", body: UI.timeline(this.activity(r)) })}${this.quotesCame(r)}
        <div id="rfqPlan"></div>${r.note ? UI.card({ title: "Sourcing note", body: this.esc(r.note) }) : ""}` },
    ];
    const remembered = this.tabOf && this.tabOf.id === r.id ? this.tabOf.key : null;
    const requested = Router.context?.params.tab;
    const active = tabs.some((tab) => tab.key === requested) ? requested : remembered || "quotes";
    const overview = `<div class="buying-workspace u-mb-3">
        ${UI.card({ title: "Requested items", body: this.itemsTable(r, true) })}
        <aside class="u-stack">${this.suppliersInsight(r, Boolean(c.quotes_received))}
          ${UI.card({ title: "Related", body: this.relatedRequests(r) })}</aside>
      </div>`;
    return `
      ${this.sendBar(r)}
      ${this.head(r)}
      ${this.awardWaitingBar(r)}
      ${this.statusStrip(r)}
      <div data-rfq-decision-trail></div>
      ${UI.card({ title: r.status === "draft" ? "Suppliers selected" : "Invited suppliers",
        body: this.suppliersSummary(r, false) })}
      <div data-rfq-related-groups></div>
      ${c.quotes_received ? `<details class="more"><summary>RFQ details</summary>${overview}</details>` : overview}
      ${UI.tabs("rfqTabs", tabs, active)}`;
  },

  // ---- the letter each supplier gets, first on the page, and the one action that sends it (D42)

  /**
   * The letter comes before the action: a buyer reads the subject, the body, the files and the reply-by date of the
   * supplier they are about to mail, and only then reaches Preview / Confirm and send. Send is never above an unread
   * letter (the owner's review of the designs, and D42).
   */
  letterCard(r, showSend = true) {
    const asked = r.suppliers || [];
    const canPreview = Auth.can("rfq.send");
    const draft = r.status === "draft";
    const title = draft ? "Draft letter" : "Sent letter";
    if (!asked.length) {
      return UI.card({
        title,
        body: UI.emptyState({ title: "No supplier was asked", text: "A buyer invites at least one supplier to this request first.", compact: true }),
      }) + (showSend ? this.sendBar(r) : "");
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
    }) + (showSend ? this.sendBar(r) : "");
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
      { key: "supplier", label: UI.label("supplier", "Supplier") },
      { key: "email", label: "Email", width: 208 }, { key: "status", label: "Status", width: 114 },
      { key: "reminders", label: "Reminders", numeric: true, width: 90 },
      { key: "date", label: "Last reminder", width: 112 }, { key: "actions", label: "", sort: false, width: 190 },
    ];
    const rows = asked.map((supplier) => ({
      key: supplier.code,
      values: { date: supplier.last_reminded_at, reminders: supplier.reminders },
      cells: {
        supplier: UI.tableText(supplier.name) + (supplier.asked ? `<div class="cell-muted">${this.esc(supplier.asked)}</div>` : ""),
        email: UI.tableText(supplier.email),
        status: this.supplierStatus(supplier),
        reminders: this.esc(supplier.reminders || 0), date: UI.date(supplier.last_reminded_at),
        actions: `<span class="u-row">
          ${this.supplierQuoteAction(r, supplier)}
          ${canPreview ? `<a href="#" class="rfqPreview" data-supplier="${this.esc(supplier.code)}" data-name="${this.esc(supplier.name)}">Letter</a>` : ""}
          <a href="#" class="rfqPdf" data-supplier="${this.esc(supplier.code)}">RFQ PDF</a>
          ${supplier.error ? `<span class="cell-muted">${this.esc(supplier.error)}</span>` : ""}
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
    const ready = r.suppliers?.length;
    return `<div id="confirmOneNoteBox" class="rfq-send-bar">
      <div><strong>${this.esc(r.id)}</strong> · ${ready ? `Send to ${this.esc(plural(ready, "supplier"))}` : "Invite a supplier to send this request"}
      <p class="note-line" id="confirmOneNote" role="status"></p></div>
      <button type="button" class="btn btn-primary" id="confirmOne"${ready ? "" : " disabled"}>Confirm and send</button>
      <button type="button" class="btn btn-sm" id="confirmOneRetry" hidden>Try again</button>
    </div>`;
  },

  /** The letter one supplier will get: subject, body, the files and their size, and the reply-by date. */
  wireLetterPreview(r, root) {
    const pick = root.querySelector("#rqLetterPick");
    if (!pick) return;
    const preview = () => {
      this.letter(r, pick.value, pick.selectedOptions[0]?.dataset.name || "", root);
      const box = root.querySelector("#rfqPreview");
      UI.showTabOf(box);
      box.scrollIntoView({ behavior: "smooth", block: "nearest" });
    };
    root.querySelector("#previewLetter").onclick = preview;
    pick.onchange = preview;
  },

  async letter(r, supplier, name, root = document) {
    const box = root.querySelector("#rfqPreview");
    if (!box) return;
    const request = box.letterRequest = Symbol();
    box.innerHTML = UI.skeletonRows(2, "Loading letter");
    try {
      const res = await Auth.fetch(`${API.base}/api/rfqs/${encodeURIComponent(r.id)}/preview/${encodeURIComponent(supplier)}`);
      if (!res.ok) throw new Error("preview");
      const view = await res.json();
      if (!box.isConnected || box.letterRequest !== request) return;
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
      if (box.isConnected && box.letterRequest === request) box.innerHTML = UI.callout("warning", "Letter unavailable", "Try again or open the PDF.");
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

  itemsTable(r, showTerms = false) {
    const rows = (r.lines || []).map((line) => ({
      key: line.line_no, values: { quantity: line.qty, need: line.need_by },
      cells: {
        item: UI.tableText(line.name),
        quantity: this.esc(formatQty(line.qty)),
        unit: this.esc(UI.unit(line.uom)),
        need: UI.date(line.need_by),
      },
    }));
    const facts = showTerms ? UI.facts([
      ["Deliver to", this.esc(r.delivery_location_name)],
      ["Delivery terms", this.esc(r.delivery_terms ? Terms.delivery(r.delivery_terms) : "Deliver to the listed location")],
      ["Payment terms", this.esc(r.payment_terms ? Terms.payment(r.payment_terms) : "Supplier terms")],
    ]) : "";
    return facts + UI.dataTable({
      label: "Requested items", rows, empty: "No items recorded",
      columns: [{ key: "item", label: "Item" }, { key: "quantity", label: "Quantity", numeric: true },
        { key: "unit", label: "Unit" }, { key: "need", label: "Need by" }],
    });
  },

  supplierStatus(s) {
    const tone = { Declined: "rejected", Quoted: "approved", Viewed: "info", Sent: "sent",
      "Send failed": "blocked", "To send": "draft" };
    const labels = { Sent: "Invited", Quoted: "Quote received" };
    return UI.statusChip(labels[s.display_state] || s.display_state || s.state,
      tone[s.display_state] || this.STATE_TONE[s.state] || "draft");
  },

  supplierQuoteAction(r, supplier, href = "") {
    if (supplier.display_state === "Quoted") {
      return href ? `<a href="${href}?tab=quotes">Compare quote</a>`
        : '<button type="button" class="btn btn-sm" data-rfq-open-quotes>Compare quote</button>';
    }
    if (!r.comparison?.can_quote || r.closed || !supplier.invited_at || supplier.display_state === "Declined") return "";
    const label = this.esc(`Record a supplier’s quote · ${supplier.name}`);
    return href
      ? `<a class="btn btn-sm" aria-label="${label}" href="${href}?tab=quotes&enterQuote=1&supplier=${encodeURIComponent(supplier.code)}">Record a supplier’s quote</a>`
      : `<button type="button" class="btn btn-sm" aria-label="${label}" data-record-quote="${this.esc(supplier.code)}">Record a supplier’s quote</button>`;
  },

  suppliersSummary(r, heading = true, href = "") {
    const invitees = new Map((r.recommendations?.rfq_draft?.figures?.invitees || []).map((s) => [s.code, s]));
    const category = r.title?.split(": ")[0] || r.category_code;
    const body = r.suppliers?.length ? UI.dataTable({
      label: "Invited suppliers",
      columns: [{ key: "supplier", label: "Supplier" }, ...(r.status === "draft" ? [{ key: "reason", label: "Why selected" }] : []),
        { key: "state", label: "Status" }, { key: "action", label: "", sort: false }],
      rows: r.suppliers.map((s) => {
        const listed = invitees.get(s.code);
        return { key: s.code, cells: { supplier: UI.nameAndCode(s.name, s.code) + (s.asked ? `<div class="cell-muted">${this.esc(s.asked)}</div>` : ""), state: this.supplierStatus(s),
          reason: listed && listed.passes === false ? `<span class="rfq-risk">${this.esc(listed.why)}</span>`
            : UI.tableText(listed?.why || (category ? `Selected for ${category}` : "On the buyer’s invitation list")),
          action: this.supplierQuoteAction(r, s, href) } };
      }),
    }) : UI.recordEmpty("No suppliers selected.");
    const guidance = '<p class="cell-muted">Suppliers can reply by email or quote in the supplier portal. Email replies become drafts for you to check. You can also record a quote yourself.</p>';
    return heading ? UI.formSection("Invited suppliers", guidance + body) : guidance + body;
  },

  relatedRequests(r) {
    const references = [...new Set([r.request_no, ...(r.lines || []).map((line) => line.request_no)].filter(Boolean))];
    return references.length ? `<ul class="u-plain-list">${references.map((no) => `<li>${UI.documentNumber(no, {
      href: Auth.can("request.view", "request.view_own", "audit.view") ? `#/requisitions/${encodeURIComponent(no)}` : "",
    })}</li>`).join("")}</ul>` : UI.recordEmpty("No data yet");
  },

  suppliersInsight(r, collapsed = false) {
    const draft = r.recommendations?.rfq_draft?.figures;
    const routes = [...new Set((r.lines || []).map((line) => this.routeWords(line)).filter(Boolean))];
    const invitees = draft?.invitees || [];
    const summary = [
      routes.length ? "Buying route " + routes.join(", ") : "",
      r.comparison?.waiting_for?.length ? `Waiting for ${plural(r.comparison.waiting_for.length, "supplier")} to reply` : "",
      ...(invitees.slice(0, 3).map((s) => [s.name, s.why].filter(Boolean).join(" · "))),
    ].filter(Boolean).join(". ");
    const details = [
      ...(r.lines || []).filter((line) => line.reason).map((line) => [line.name, line.reason].join(" · ")),
      ...invitees.slice(3).map((s) => [s.name, s.why].filter(Boolean).join(" · ")),
    ];
    const evidence = details.length ? "<ul>" + details.map((line) => "<li>" + this.esc(line) + "</li>").join("") + "</ul>" : "";
    if (collapsed && (summary || evidence)) {
      return `<details class="card card-body"><summary>Supplier invitation details</summary>
        ${summary ? `<p>${UI.documentText(summary)}</p>` : ""}${evidence}</details>`;
    }
    return UI.insight({ summary, details: evidence });
  },

  activity(r) {
    const entries = [
      { title: "RFQ created", date: r.created_at, detail: r.owner_name },
      ...(r.sent_at ? [{ title: "Sent to invited suppliers", date: r.sent_at }] : []),
      ...(r.quotes || []).map((q) => ({ title: "Quote revision " + q.revision + " received",
        detail: this.supplierName(r, q.supplier_code), date: q.received_at || q.received_on })),
    ];
    for (const offer of r.negotiation?.rounds || []) {
      const name = this.supplierName(r, offer.supplier);
      const round = "Round " + offer.round;
      entries.push({ title: (offer.final_round ? "Best and final offer requested" : "Counter-offer sent") + " · " + round,
        detail: name + " · Reply by " + formatDate(offer.reply_by), date: offer.sent_at });
      if (offer.responded_at) entries.push({ title: this.counterStatus(offer.status) + " · " + round,
        detail: name, date: offer.responded_at });
      else if (offer.status === "expired") entries.push({ title: "Counter-offer expired · " + round, detail: name, date: offer.reply_by });
    }
    const award = r.award_decision;
    if (award) entries.push({ title: award.status === "waiting" ? "Award proposed" : "Award " + award.status,
      detail: award.proposed_by_name || award.proposed_by || award.approver_name, date: award.decided_at || award.proposed_at });
    else if (r.status === "awarded") entries.push({ title: "Suppliers selected" });
    return entries.sort((a, b) => (a.date || "9999").localeCompare(b.date || "9999"));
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
    const counted = c.quotes_received ? ` · ${this.passWords(c)}` : "";
    const waiting = (c.waiting_for || []).length
      ? `<p class="cell-muted">Awaiting replies from ${c.waiting_for.map((s) => this.esc(this.supplierName(r, s))).join(", ")}</p>`
      : "";
    const sub = this.esc(replied + counted);
    // the way in stays on the card's head for every role: a button for a buyer, one line naming whose job it is otherwise
    const actions = c.can_quote
      ? '<button type="button" class="btn btn-sm" id="addQuoteBtn"><i class="ti ti-plus" aria-hidden="true"></i>Record a supplier’s quote</button>'
      : `<span class="cell-muted">${["awarded", "award_proposed"].includes(r.status) ? "Quotes are closed: the suppliers are selected." : "Entering a quote is a buyer's job; your role can read the quotes."}</span>`;
    if (!c.quotes_received) {
      return UI.card({
        title: "Quotes",
        sub,
        actions,
        body: `${waiting}${UI.emptyState({
          title: "No quotes received yet",
          text: r.status === "draft" ? "Send the RFQ to invite quotes." : "",
          icon: "ti-inbox",
          compact: true,
        })}`,
      });
    }
    return UI.card({
      title: "Quote comparison",
      sub,
      actions: `<button type="button" class="btn btn-sm" id="compareQuotes" data-rfq-compare>Compare</button>${actions}`,
      body: `${waiting}${this.comparisonLines(r)}`,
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

  recommendationForLine(r, line, explanation = line.explanation, selected = []) {
    const offers = explanation?.offers || [];
    const nameOf = (code) => line.offers?.find((offer) => offer.supplier_code === code)?.supplier_name
      || offers.find((offer) => offer.supplier_code === code)?.name || this.supplierName(r, code);
    const recommended = explanation?.recommended?.length ? explanation.recommended
      : line.recommended ? [line.recommended] : line.split?.worthwhile ? line.split.parts.map((part) => part.supplier_code) : [];
    const reasons = (explanation?.reasons || [line.why]).filter(Boolean).map((reason) => this.quoteWords(reason, r));
    const title = recommended.length ? "Recommended · " + recommended.map(nameOf).join(" + ") : "No recommendation";
    const drops = offers.length ? offers.filter((offer) => offer.dropped?.length).map((offer) =>
      offer.name + " · " + offer.dropped.join(" · ")) : (line.offers || []).filter((offer) => offer.flags?.length)
      .map((offer) => offer.supplier_name + " · " + offer.flags.join(" · "));
    const list = (heading, items) => items.length ?
      '<p class="u-mb-2"><strong>' + heading + "</strong></p><ul>" +
        items.map((item) => "<li>" + this.esc(this.quoteWords(item, r)) + "</li>").join("") + "</ul>" : "";
    const selection = selected.length ? list("Selected for approval", selected.map((code) => nameOf(code))) : "";
    return {
      title,
      reasons,
      details: selection + list("Trade-offs", explanation?.trade_offs || [])
        + list("Quotes dropped", drops)
        + UI.facts([["Selection rule", this.esc(ruleName(explanation?.rule || r.comparison?.rule))],
          ["Ranking basis", this.esc(r.comparison?.basis)]]),
    };
  },

  comparisonReasons(r) {
    const lines = r.comparison?.quotes_received ? r.comparison.lines : [];
    if (!lines.length) return "";
    const multiple = lines.length > 1;
    const recommendations = lines.map((line) => ({ name: line.name, ...this.recommendationForLine(r, line) }));
    const reasons = recommendations.flatMap(({ name, title, reasons }) =>
      (reasons.length ? reasons : [title]).map((reason) => multiple ? `${name} · ${reason}` : reason));
    const details = recommendations.map(({ name, title, details }) => `<section class="u-mt-2">
      <strong>${this.esc(multiple ? `${name} · ${title}` : title)}</strong>${details}</section>`).join("");
    return UI.insight({ summary: reasons.join(" · "), details });
  },

  comparisonLines(r, { select = true } = {}) {
    const c = r.comparison;
    if (!c?.quotes_received) return UI.recordEmpty("No quotes received yet.");
    const multiple = c.lines.length > 1;
    const canPick = select && c.can_award && !this.roundPending(r);
    const columns = [
      { key: "supplier", label: "Supplier" },
      { key: "cost", label: "Total incl. GST", short: "Incl. GST", numeric: true },
      { key: "rate", label: "Unit price", numeric: true },
      { key: "delivery", label: "Delivery vs. need-by", short: "Delivery", numeric: true },
      { key: "vendor", label: "Vendor score", short: "Score", numeric: true },
      { key: "checks", label: "Risks", numeric: true },
    ];
    const suppliers = new Map();
    for (const line of c.lines) {
      const facts = new Map((line.explanation?.offers || []).map((fact) => [fact.quote, fact]));
      for (const offer of line.offers) {
        if (!suppliers.has(offer.supplier_code)) suppliers.set(offer.supplier_code, { lines: [] });
        const fact = facts.get(offer.quote_no);
        const recommended = (fact?.recommended || offer.supplier_code === line.recommended) && offer.compliant !== false;
        const checks = fact?.checks || (offer.flags || []).map((text) => ({ pass: false, text }));
        const risks = [...new Set([...(fact?.risks || offer.questions || []), ...(fact?.dropped || [])])]
          .filter((risk) => !checks.some((check) => check.text === risk));
        suppliers.get(offer.supplier_code).lines.push({ line, offer, fact, recommended, checks, risks });
      }
    }
    for (const supplier of c.suppliers || []) {
      if (!suppliers.has(supplier.code)) suppliers.set(supplier.code, { lines: [] });
      Object.assign(suppliers.get(supplier.code), supplier);
    }
    const rows = [...suppliers].map(([code, supplier]) => this.comparisonSupplier(r, code, supplier, columns, canPick));
    const item = c.lines[0];
    const heading = item && !multiple ? `<p class="u-mb-2">${this.comparisonItem(item)}</p>` : "";
    const awarded = c.lines.map((line) => this.comparisonAwarded(r, line, multiple)).join("");
    const label = multiple ? "Quote comparison" : item?.name || "Quote comparison";
    const heads = columns.map(({ key, label, short, numeric }) => `<th scope="col" aria-label="${label}"
      data-column="${key}"${numeric ? ' class="num"' : ""}><button type="button" class="suite-sort" data-sort="${key}"
      aria-label="${label}" title="${label}"${numeric ? " data-number" : ""}>${short
      ? `<span class="rfq-head-full">${label}</span><span class="rfq-head-short" aria-hidden="true">${short}</span>` : label}</button></th>`).join("");
    const missing = c.lines.filter((line) => !line.offers.length).map((line) =>
      `<p class="cell-muted">${this.comparisonItem(line)} · No offers</p>`).join("");
    const sortOptions = rows.length > 1 ? `<details class="more u-mt-2"><summary>More sort options</summary>
      <label>Sort suppliers <select data-rfq-extra-sort>
        <option value="">Default</option>
        <option value="payment">Payment terms (shortest first)</option>
        <option value="-payment">Payment terms (longest first)</option>
        ${multiple ? '<option value="item">Quoted items (A–Z)</option><option value="-item">Quoted items (Z–A)</option>' : ""}
      </select></label></details>` : "";
    return `${heading}${awarded}<div data-rfq-table data-rfq-supplier-comparison>
      <div class="suite-table-scroll" tabindex="0" role="region" aria-label="Supplier comparison">
        <table class="data-table" data-suite-table aria-label="${this.esc(label)}"><thead><tr>${heads}</tr></thead>${rows.join("")}</table>
      </div>${sortOptions}${rows.length ? "" : UI.recordEmpty("No offers")}</div>${missing}
      ${c.lines.map((line) => this.comparisonSplit(r, line, canPick && !line.awarded)).join("")}`;
  },

  comparisonItem(line) {
    return `<strong>${this.esc(line.name)}</strong> <span class="cell-muted">· ${this.esc(formatQty(line.qty))}
      ${this.esc(UI.unit(line.uom))}${line.need_by ? " · Need by " + UI.date(line.need_by) : ""}</span>`;
  },

  comparisonSupplier(r, code, supplier, columns, canPick) {
    const { lines } = supplier;
    const first = lines[0];
    const name = supplier.name || first?.offer.supplier_name || this.supplierName(r, code);
    const quote = supplier.quote_no || first?.offer.quote_no;
    const multiple = r.comparison.lines.length > 1;
    // A supplier asked for some lines only: the others show "Not asked", never as a missing quote.
    const asked = supplier.asked_lines || r.comparison.asked?.[code];
    const skipped = asked ? r.comparison.lines.filter((line) => !asked.includes(line.rfq_line_no)) : [];
    const askedCount = r.comparison.lines.length - skipped.length;
    const notAsked = skipped.map((line) => `<p class="cell-muted">${this.comparisonItem(line)} · Not asked</p>`).join("");
    const recommended = lines.filter((entry) => entry.recommended);
    const reasons = recommended.flatMap(({ line }) => (line.explanation?.reasons?.length ? line.explanation.reasons : [line.why])
      .filter(Boolean).map((reason) => this.quoteWords(multiple ? `${line.name} · ${reason}` : reason, r)));
    const badge = recommended.length ? Why.recommendationBadge(reasons) : "";
    const riskCount = new Set(lines.flatMap(({ checks, risks }) =>
      [...checks.filter((check) => !check.pass).map((check) => check.text), ...risks])).size;
    const id = `rfq-offer-${this.offerSequence = (this.offerSequence || 0) + 1}`;
    const details = lines.map((entry) => this.comparisonLineDetail(r, entry, name, multiple && canPick)).join("");
    const pick = !multiple && first && canPick && !first.line.awarded ? this.comparisonPick(first.line, first.offer, name) : "";
    const totals = lines.map(({ offer }) => DashKit.paise(offer.landed));
    // The API allocates the quote's charges and GST to each line. Add those recorded amounts in paise for display.
    const cost = totals.length && totals.every((amount) => amount != null)
      ? this.comparisonCost(totals.reduce((sum, amount) => sum + amount, 0n)) : null;
    const rate = !multiple ? first?.offer.net_price : null;
    const timings = lines.map(({ fact, offer }) => ({
      ...Why.deliverySummary(fact?.delivery, offer.delivery_days),
      date: this.offerDeliveryDate(r, offer),
    }));
    const delivery = timings.length > 1
      ? timings.every((timing) => timing.offset != null)
        ? timings.reduce((worst, timing) => timing.offset > worst.offset ? timing : worst)
        : { text: "Per line" }
      : timings[0];
    const score = lines.find(({ fact }) => fact?.vendor_score != null)?.fact.vendor_score;
    const values = { supplier: name, cost, rate, delivery: delivery?.offset ?? (!multiple ? first?.offer.delivery_days : null),
      vendor: score, checks: riskCount };
    const money = (amount) => amount == null ? "—" : `<span data-money-paise>${UI.money(amount, true)}</span>`;
    const deliveryText = (delivery?.date ? `${UI.date(delivery.date)}<br>` : "") + this.esc(delivery?.text || "—");
    const cells = {
      cost: money(cost), rate: rate == null && lines.length ? "Per line" : money(rate),
      delivery: delivery?.offset > 0 ? `<span class="rfq-risk">${deliveryText}</span>` : deliveryText,
      vendor: score == null ? "—" : this.esc(`${formatQty(score)}/100`),
      checks: UI.statusChip(plural(riskCount, "risk"), riskCount ? "held" : "draft"),
    };
    const cellTitles = {
      delivery: timings.length > 1 && delivery.offset != null ? "Latest delivery relative to each quoted line's need-by date" : "",
      cost: lines.length && lines.length < askedCount ? `${lines.length} of ${askedCount} ${askedCount < r.comparison.lines.length ? "asked " : ""}lines quoted` : "",
      vendor: score == null ? "No vendor score recorded" : "",
    };
    return `<tbody data-payment="${this.esc(first?.offer.payment_days)}" data-item="${this.esc(lines.map(({ line }) => line.name).join(" · "))}">
      <tr data-row-key="${this.esc(quote || code)}" data-rfq-offer${badge ? " data-rfq-recommended" : ""}>
      <th data-column="supplier" data-value="${this.esc(name)}" scope="row"><div class="rfq-supplier-cell">
        <button type="button" data-row-open aria-expanded="false" aria-controls="${id}" aria-label="Details for ${this.esc(name)}"
          title="Details for ${this.esc(name)}"><i class="ti ti-chevron-right" aria-hidden="true"></i>
          <span>${this.esc(name)}</span></button>${badge}${pick}</div></th>
      ${columns.slice(1).map(({ key, label }) => `<td class="num" data-column="${key}" data-label="${label}"
        data-value="${this.esc(values[key])}"${cellTitles[key] ? ` title="${this.esc(cellTitles[key])}"` : ""}>${cells[key]}</td>`).join("")}</tr>
      <tr id="${id}" hidden><td colspan="${columns.length}"><div class="rfq-supplier-detail">
        <div class="rfq-supplier-detail-head"><span><strong>${this.esc(name)}</strong> · ${this.esc(code)}
          ${supplier.revision > 1 ? UI.statusChip("Revised", "info") : ""}</span>
          <span>${this.sourceButton(quote, name, r.comparison.suppliers?.length > 1)}</span></div>
        ${lines.length ? details : UI.recordEmpty("No line prices available.")}${notAsked}
      </div></td></tr></tbody>`;
  },

  comparisonCost(paise) {
    const absolute = paise < 0n ? -paise : paise;
    return `${paise < 0n ? "-" : ""}${absolute / 100n}.${String(absolute % 100n).padStart(2, "0")}`;
  },

  comparisonPick(line, offer, name) {
    return `<label class="suite-check"><input type="radio" name="pick-${line.rfq_line_no}" value="${this.esc(offer.supplier_code)}"
      ${offer.supplier_code === line.recommended ? "checked" : ""} ${offer.counts === false ? "disabled" : ""}
      aria-label="Select ${this.esc(name)}"></label>`;
  },

  comparisonAwarded(r, line, multiple) {
    const parts = line.awarded_parts || [];
    if (!parts.length) return "";
    const names = parts.map(({ supplier_code, qty }) => this.supplierName(r, supplier_code) +
      (parts.length > 1 ? " (" + formatQty(qty) + ")" : ""));
    return `<div class="u-mb-2"><p class="u-mb-0">${multiple ? `${this.esc(line.name)} · ` : ""}
      ${UI.statusChip("Awarded", "approved")} ${this.esc(names.join(", "))}</p>
      ${line.award_reason ? `<details class="more"><summary>Award reason</summary>${this.esc(this.quoteWords(line.award_reason, r))}</details>` : ""}</div>`;
  },

  comparisonLineDetail(r, { line, offer, fact, recommended, checks, risks }, name, canPick) {
    const deliveryDate = this.offerDeliveryDate(r, offer);
    const deliveryTiming = Why.deliverySummary(fact?.delivery, offer.delivery_days);
    const dropped = fact?.dropped?.length || offer.compliant === false;
    const pick = canPick && !line.awarded ? this.comparisonPick(line, offer, name) : "";
    const unit = UI.unit(line.uom);
    const partial = fact?.partial || offer.qty_offered != null;
    const payment = fact?.payment || (offer.payment_days ? plural(offer.payment_days, "day") : "Unspecified");
    const checksAndRisks = checks.map(({ pass, text }) => `<li>${UI.statusChip(pass ? "Pass" : "Fail", pass ? "approved" : "held")}
      ${this.esc(this.quoteWords(text, r))}</li>`).join("") + risks.map((text) => `<li>${this.esc(this.quoteWords(text, r))}</li>`).join("");
    return `<section class="rfq-supplier-line">
      <div class="rfq-supplier-detail-head"><span>${this.comparisonItem(line)}
        ${dropped ? UI.statusChip("Dropped", "blocked") : recommended && r.comparison.lines.length > 1 ? '<span class="cell-muted">· Recommended for this line</span>' : ""}</span>${pick}</div>
      ${UI.facts([
        ["Unit price", `${UI.money(offer.net_price, true)} per ${this.esc(unit)}`],
        [partial ? "Full-line total incl. GST" : "Total incl. GST", `${UI.money(offer.landed, true)} · GST ${UI.money(offer.tax, true)}`],
        ["Quantity offered", offer.qty_offered == null ? "" : this.esc(UI.quantity(offer.qty_offered, line.uom))],
        ["Payment terms", this.esc(payment)],
        ["Estimated delivery date", deliveryDate ? `${UI.date(deliveryDate)}<div class="${deliveryTiming.offset > 0 ? "rfq-risk" : "cell-muted"}">${this.esc(deliveryTiming.text)}</div>`
          : Why.delivery(fact?.delivery, line.explanation, offer.delivery_days)],
        ["Vendor history", fact ? this.esc(Why.vendor(fact).join(" · ")) : "No score recorded"],
      ])}
      <div><strong>Checks and risks</strong>${checksAndRisks ? `<ul class="u-plain-list">${checksAndRisks}</ul>`
        : '<div class="cell-muted">No risks recorded</div>'}</div>
      ${this.comparisonPriceHistory(r, line, offer)}
    </section>`;
  },

  comparisonPriceHistory(r, line, offer) {
    const no = line.rfq_line_no;
    const prices = (r.negotiation?.rounds || []).filter((row) => row.supplier === offer.supplier_code && row.targets?.[no] != null);
    if (!prices.length) return "";
    const history = prices.map((row) => [
      `Round ${row.round}`,
      row.base_prices?.[no] == null ? "" : `${UI.money(row.base_prices[no], true)} previous`,
      `${UI.money(row.targets[no], true)} target`,
      row.response_prices?.[no] == null ? "" : `${UI.money(row.response_prices[no], true)} offered`,
      this.counterStatus(row.status),
    ].filter(Boolean).join(" · "));
    return `<details><summary>Price history</summary><ul class="u-plain-list">${history.map((event) =>
      `<li>${this.esc(event)}</li>`).join("")}</ul></details>`;
  },

  comparisonSplit(r, line, open) {
    const split = line.split;
    if (!split) return "";
    const parts = split.parts.map((p) => [p.supplier_code, p.qty]);
    const pick = open ? `<label class="suite-check"><input type="radio" name="pick-${line.rfq_line_no}" value="__split__"
      data-parts="${this.esc(JSON.stringify(parts))}"${split.worthwhile ? " checked" : ""} aria-label="Split suppliers"></label>` : "";
    return `<div class="rfq-supplier-detail-head u-mt-2">${pick}<div>
      ${UI.statusChip(split.worthwhile ? "Split recommended" : "Split available", split.worthwhile ? "approved" : "draft")}
      ${r.comparison.lines.length > 1 ? this.comparisonItem(line) : ""}
      <div>${this.esc(parts.map(([code, qty]) => `${this.supplierName(r, code)} ${formatQty(qty)}`).join(" + "))}</div>
    </div></div>`;
  },

  /** The screen's one decision: the suppliers chosen per line, with the reason a departure from the rule needs. */
  awardBar(r) {
    const c = r.comparison;
    if (!c) return "";
    if (this.roundPending(r)) return UI.recordEmpty("Award opens when all counter-offers have a reply or the round expires.");
    if (r.award_waiting) return `<p class="cell-muted">${this.esc(this.awardWaitingWords(r.award_waiting))}</p><p class="note-line" id="awardNote" role="status"></p>`;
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
      actions: `<button type="button" class="btn btn-primary" id="awardBtn"><i class="ti ti-check" aria-hidden="true"></i>${r.kind === "period" ? "Propose the award" : "Select these suppliers"}</button>`,
    })}<p class="note-line" id="awardNote" role="status"></p>`;
  },

  /** An award with too few quotes waits for the Manager: one at a time, so the Award button gives way to this. */
  awardWaitingWords(w) {
    return `Award waiting for ${w.can_decide ? "your decision" : w.waiting_for} since ${w.since_words}`;
  },

  awardWaitingNotice(w) {
    return `<span class="cell-muted" id="rfqAwardWaiting">${this.esc(this.awardWaitingWords(w))}${w.can_withdraw ? " ·" : ""}</span>
      ${w.can_withdraw ? '<button type="button" class="btn btn-sm" id="rfqAwardWithdraw">Withdraw</button>' : ""}`;
  },

  /** The Manager decides the waiting award here (the Approval Inbox's proposal bar): the buyer's reason and each line. */
  awardWaitingBar(r) {
    const w = r.award_waiting;
    const done = this.awardDone?.id === r.id ? this.awardDone.words : "";
    if (!w?.can_decide) return done ? `<p class="note-line" id="awardDecidedNote" role="status">${this.esc(done)}</p>` : "";
    const rows = (w.lines || []).map((line) => `<tr><td>${this.esc(line.name)}</td>
      <td>${this.esc(line.picked.map((p) => `${p.supplier_name} · ${formatQty(p.qty)} ${line.uom || ""}`.trim()).join("; "))}</td>
      <td class="num">${UI.money(line.value, true)}</td></tr>`);
    const body = UI.facts([["Proposed by", this.esc(w.proposed_by || "the buyer")], ["Buyer's reason", this.esc(w.reason || "")],
      ["Value before GST", w.value == null ? "" : UI.money(w.value, true)]]) +
      DecisionsView.lineTable([{ label: "Line" }, { label: "Proposed award" }, { label: "Value", num: true }], rows) +
      (w.stale ? `<p class="u-danger">Out of date: ${this.esc(w.stale)}. Reject it; approving closes it without an award.</p>` : "") +
      (w.others ? `<p class="cell-muted">${this.esc(plural(w.others, "more award"))} waiting after this one.</p>` : "");
    return `<div class="u-mb-3" id="rfqAwardDecision">${UI.card({ title: "Award with too few quotes", sub: UI.pill("Waiting for you", "waiting"),
      body, foot: DecisionsView.proposalBar() })}</div>`;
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
    const facts = [
      ["Approval rule", this.esc(ruleName(d.rule))],
      ["Award note", d.note ? `${this.esc(this.quoteWords(d.note, r))}${d.note_source === "ai" ? ' <span class="cell-muted">(reworded by the assistant from the figures)</span>' : ""}` : ""],
      ["Decision note", d.decision_note ? this.esc(this.quoteWords(d.decision_note, r)) : ""],
      ["Letters", letters],
      ["Draft rate contract", contracts ? `${contracts} (the supplier accepts it, then a second person activates it)` : ""],
    ].filter(([, value]) => value);
    const details = (facts.length ? UI.facts(facts) : "") + this.awardRecommendation(r);
    const body = `<p class="u-mb-2">${UI.money(d.value_taxable, true)} before GST · ${tax} ·
      <strong>${UI.money(d.value_total, true)}</strong> with GST · proposed by ${this.esc(d.proposed_by || "a buyer")}</p>
      ${details ? `<details class="more"><summary>Details</summary>${details}</details>` : ""}`;
    const fields = d.can_decide
      ? `<label class="field">Note (a reason is needed to reject)<textarea id="awardDecisionNote" rows="2"></textarea></label>`
      : "";
    const destructive = [
      d.can_decide ? `<button type="button" class="btn" id="awardReject">Reject</button>` : "",
      d.can_withdraw ? `<button type="button" class="btn" id="awardWithdraw">Withdraw</button>` : "",
    ].join("");
    const actions = `${d.can_decide ? '<button type="button" class="btn" id="awardApprove">Approve award</button>' : ""}${destructive}`;
    const withdrawField = d.can_withdraw
      ? `<label class="field">Withdrawal reason<input id="awardWithdrawReason" required></label>`
      : "";
    return UI.card({
      title: `Award, round ${d.round}`,
      sub: UI.pill(said, tone),
      body,
      foot: (actions || withdrawField) ? UI.decisionBar({
        label: "Decide the award",
        fields: `${fields}${withdrawField}`,
        actions,
      }) : "",
    }) + `<p class="note-line" id="awardDecisionMsg" role="status"></p>`;
  },
  awardRecommendation(r) {
    const d = r.award_decision;
    const proposed = d?.supplier_recommendations || [];
    return (r.comparison?.lines || []).filter((line) => !proposed.length ||
      proposed.some((p) => p.line_no === line.rfq_line_no)).map((line) => {
      const recorded = proposed.find((row) => row.line_no === line.rfq_line_no);
      const { title, reasons, details } = this.recommendationForLine(r, line, recorded?.explanation || line.explanation, recorded?.selected || []);
      return `<section class="u-mt-2"><strong>${this.esc(line.name)} · ${this.esc(title)}</strong>
        ${reasons.length ? `<ul>${reasons.map((reason) => `<li>${this.esc(reason)}</li>`).join("")}</ul>` : ""}${details}</section>`;
    }).join("");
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
        quote: `${this.esc(`Revision ${quote.revision || 1}`)}<div><a class="dash-text-link"
          href="#/rfqs/${encodeURIComponent(r.id)}?${new URLSearchParams({ tab: "activity", quote: quote.quote_no, trail: "1" })}">Decision trail</a></div>`,
        supplier: UI.nameAndCode(names.get(quote.supplier_code) || quote.supplier_name || "Supplier", quote.supplier_code),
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
        body = `<p style="margin:0;color:var(--color-warning-text);">Check the source and record the quote yourself if needed.</p>`;
      } else if (d.intent === "quote") {
        body = `
          <div class="table-wrap"><table class="table" style="margin:6px 0;">
            <thead><tr>${this.th("item", "Item")}${this.th("price", "Price")}<th>Offered quantity</th><th>Discount %</th><th>GST %</th><th>Estimated delivery date</th></tr></thead>
            <tbody>
              ${d.lines.map((l) => `
                <tr data-draft="${d.id}" data-line="${l.rfq_line_no}">
                  <td>${this.esc(l.name)}</td>
                  <td><input class="dPrice" value="${this.esc(l.unit_price)}" style="${input}" aria-label="Price for ${this.esc(l.name)}"></td>
                  <td><input class="dDisc" value="${this.esc(l.discount_pct)}" style="${input}width:60px;" aria-label="Discount for ${this.esc(l.name)}"></td>
                  <td><input class="dGst" value="${this.esc(l.gst_rate)}" style="${input}width:60px;" aria-label="GST rate for ${this.esc(l.name)}"></td>
                  <td>${this.draftDeliveryField(l)}</td>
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
          <a class="btn btn-sm" href="#/rfqs/${encodeURIComponent(r.id)}?${new URLSearchParams({ quoteDraft: d.id, trail: "1" })}">Decision trail</a>
          ${can && confirmable ? `<button type="button" class="btn btn-primary btn-sm draftConfirm" data-id="${d.id}">${d.intent === "decline" ? "Confirm the refusal" : "Confirm this quote"}</button>` : ""}
          ${can ? `<button type="button" class="btn btn-sm draftDismiss" data-id="${d.id}">Dismiss</button>` : ""}
        </div>
        ${can ? `<label class="field" id="draftDismissReason${d.id}" hidden>Dismissal reason<input required></label>` : ""}
        <p class="note-line draftNote" data-id="${d.id}" role="status"></p>
      </div>`;
    }).join("");
    return `<div class="panel" style="margin-bottom:12px;">
      <div class="panel-title">Replies read from email · ${plural(open.length, "reply", "replies")} to look at</div>
      <p class="cell-muted" style="margin:0 0 6px;font-size:12px;">The assistant read these from the suppliers' mail. Nothing counts until a buyer confirms it.</p>
      ${cards}
    </div>`;
  },

  counterStatus(status) {
    return { pending: "Awaiting reply", accept: "Target accepted", revise: "Revised price received",
      decline: "Declined", expired: "Expired" }[status] || status;
  },

  roundPending(r) {
    return (r.negotiation?.rounds || []).some((offer) => offer.status === "pending");
  },

  roundCharts(r) {
    const series = [];
    const rounds = [...(r.negotiation?.rounds || [])].sort((a, b) => a.round - b.round);
    for (const line of r.lines || []) {
      const quotes = new Map();
      for (const row of rounds) {
        const base = row.base_prices?.[line.line_no];
        const revised = row.response_prices?.[line.line_no];
        if (base == null && revised == null) continue;
        if (!quotes.has(row.supplier)) quotes.set(row.supplier, []);
        const points = quotes.get(row.supplier);
        if (base != null && (!points.length || UI.compareValues(String(base), String(points.at(-1).value), true) !== 0)) {
          points.push({ label: `Before round ${row.round}`, value: base });
        }
        if (revised != null) points.push({ label: `Round ${row.round}`, value: revised });
      }
      for (const [supplier, points] of quotes) {
        if (points.length < 2) continue;
        const label = `${this.supplierName(r, supplier)} · ${line.name} · per ${UI.unit(line.uom)}`;
        const chart = Charts.line({ title: label, points, format: (value) => UI.money(value, true), detail: true });
        series.push(`<figure class="u-m-0"><figcaption>${this.esc(label)}</figcaption>${chart}</figure>`);
      }
    }
    const revised = r.quotes?.some((quote) => quote.revision > 1) ||
      rounds.some((round) => Object.keys(round.response_prices || {}).length);
    return UI.card({ title: "Price per unit by round", body: series.length
      ? `<div data-rfq-round-charts>${series.join("")}</div>`
      : UI.recordEmpty(revised ? "Earlier revision prices are unavailable." : "No revisions yet") });
  },

  negotiationCard(r) {
    const n = r.negotiation;
    if (!n?.targets?.length) return UI.card({ title: "Negotiation", body: UI.recordEmpty("No data yet") });
    const bases = { last_paid: "Last price paid", market: "Verified market price", other_quote: "Best other quote" };
    const explanations = n.targets.map((target) => target.ai_message || target.message).filter(Boolean);
    const rows = n.targets.map((target) => ({
      key: target.line,
      cells: {
        item: this.esc(target.item_name), basis: this.esc(bases[target.target_basis])
          + (target.references || []).filter((ref) => ref.kind === target.target_basis).map((ref) =>
            UI.tableText([UI.wholeMoney(ref.price), ref.ref, UI.date(ref.on)].join(" · "), "cell-muted")).join(""),
        best: UI.wholeMoney(target.l1?.net_price),
        target: UI.wholeMoney(target.target), gap: UI.wholeMoney(target.gap),
        saving: UI.wholeMoney(target.saving_at_target),
      },
    }));
    return UI.card({
      title: "Negotiation",
      sub: `Round ${n.next_round - 1} of ${n.limit}`,
      actions: n.can_send ? '<button class="btn" type="button" id="openNegotiation">Negotiate</button><button class="btn" type="button" data-final-round>Ask for best and final offer</button>' : "",
      body: UI.dataTable({ label: "Targets before GST", rows,
        columns: [{ key: "item", label: "Item" }, { key: "basis", label: "Basis" }, { key: "best", label: "Best offer", numeric: true },
          { key: "target", label: "Target per unit", numeric: true }, { key: "gap", label: "Gap per unit", numeric: true },
          { key: "saving", label: "Possible saving", numeric: true }] })
        + (explanations.length ? `<details class="more" open><summary>Drafted message</summary>
          <ul>${explanations.map((explanation) => `<li>${UI.documentText(explanation)}</li>`).join("")}</ul></details>` : "")
        + '<div id="negotiationForm"></div>',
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
        <label>Reason<input type="text" id="extendReason" placeholder="Reason for the new date"></label>
      </div>
      <div class="form-actions"><button type="button" class="btn btn-sm" id="extendBtn">Move the closing date</button></div>
      <p class="note-line" id="extendNote" role="status"></p>`
        : `<p class="cell-muted" style="margin:0;">Moving the closing date is a buyer's job; your role can read this request.</p>`,
    });
  },


  quoteForm(r) {
    const c = r.comparison;
    if (!c || !c.can_quote) return "";
    const lineRules = new Map((r.lines || []).map((line) => [line.line_no, line]));
    const input = "background:var(--surface-sunken);border:1px solid var(--border);color:var(--text-primary);border-radius:6px;padding:6px 8px;font-size:12.5px;";
    return `<div id="quoteForm" style="display:none;margin-bottom:12px;">
      ${UI.card({
        title: "Enter a Quote a Buyer Received",
        body: `<div class="form-grid" style="margin-bottom:12px;">
          <label>Supplier<select id="qSupplier" style="${input}">${r.suppliers.map((s) => `<option value="${this.esc(s.code)}">${this.esc(s.name)}</option>`).join("")}</select></label>
          ${UI.filterDateField({ label: "Valid until", name: "qValid" })}
          <label>Freight<input type="number" min="0" step="0.01" id="qFreight" style="${input}"></label>
          <label>Packing<input type="number" min="0" step="0.01" id="qPacking" style="${input}"></label>
          <label>Payment terms<select id="qTerms"><option value="">Supplier’s usual terms</option></select></label>
          <label>Warranty (months)<input type="number" min="0" step="1" id="qWarranty" style="${input}"></label>
        </div>
        <datalist id="qGstRates">${(r.gst_rates || []).map((rate) => `<option value="${this.esc(rate)}"></option>`).join("")}</datalist>
        <div class="table-wrap"><table class="table">
          <thead><tr>${this.th("item", "Item")}${this.th("price", "Price")}<th>Discount %</th><th>GST %</th><th>Estimated delivery date</th></tr></thead>
          <tbody>
            ${c.lines.map((l) => {
              const whole = lineRules.get(l.rfq_line_no)?.whole_quantity;
              return `
              <tr data-line="${l.rfq_line_no}">
                <td>${this.esc(l.name)} <span class="cell-muted">${this.esc(formatQty(l.qty))} ${this.esc(UI.unit(l.uom))}</span></td>
                <td><input type="number" min="0" step="0.0001" class="qPrice" style="${input}width:100px;" aria-label="Price for ${this.esc(l.name)}"></td>
                <td><input type="number" min="${whole ? "1" : "0.0001"}" max="${this.esc(Math.min(Number(l.qty), Number(r.max_quantity || l.qty)))}"
                  step="${whole ? "1" : "0.0001"}" class="qQty" data-unit="${this.esc(l.uom)}" placeholder="${this.esc(formatQty(l.qty))}" style="${input}width:100px;" aria-label="Offered quantity for ${this.esc(l.name)}"></td>
                <td><input type="number" min="0" max="100" step="0.01" class="qDisc" style="${input}width:70px;" aria-label="Discount for ${this.esc(l.name)}"></td>
                <td><input type="number" min="0" max="100" step="0.01" class="qGst" list="qGstRates" style="${input}width:70px;" aria-label="GST rate for ${this.esc(l.name)}"></td>
                <td>${this.deliveryField("qDays", l.name, "", businessToday())}</td>
              </tr>`;
            }).join("")}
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

  deliveryOffset(value, from = businessToday()) {
    return value ? (Date.parse(value) - Date.parse(from)) / 86_400_000 : null;
  },

  offerDeliveryDate(r, offer) {
    if (offer.delivery_date) return offer.delivery_date;
    const received = r.quotes?.find((quote) => quote.quote_no === offer.quote_no)?.received_on;
    if (!received || offer.delivery_days == null) return "";
    const promised = Date.parse(received) + Number(offer.delivery_days) * 86_400_000;
    return Number.isFinite(promised) ? new Date(promised).toISOString().slice(0, 10) : "";
  },

  deliveryField(hook, name, value, min = "", required = false) {
    return `<input type="date" class="${hook} rfq-delivery-date" value="${this.esc(value)}"
      ${min ? `min="${this.esc(min)}"` : ""}${required ? " required" : ""} aria-label="Estimated delivery date for ${this.esc(name)}">
      <output class="cell-muted rfq-delivery-offset"></output>`;
  },

  draftDeliveryField(line) {
    const date = line.delivery_on || (line.notes || [])
      .find((note) => note.startsWith("Estimated delivery date: "))?.slice(25) || "";
    const needsDate = line.delivery_days != null && !date;
    const hint = needsDate ? '<small class="cell-muted">Check the supplier’s reply and enter the date.</small>' : "";
    return this.deliveryField("dDays", line.name, date, "", Boolean(date) || needsDate) + hint;
  },

  async loadQuoteTerms(select) {
    if (!select || select.dataset.loaded) return;
    try {
      const terms = await API.getJSON("/api/payment-terms");
      if (!select.isConnected || !Array.isArray(terms)) return;
      for (const term of terms) select.add(new Option(term.name || term.code, term.code));
      select.dataset.loaded = "true";
    } catch {
      if (select.isConnected) select.options[0].textContent = "Supplier’s usual terms (could not load other terms)";
    }
  },
  sourceButton(quote, label, compare = false) {
    if (!quote) return "";
    return `<button type="button" class="btn btn-sm btn-ghost quote-source-trigger" data-preview-quote="${this.esc(quote)}"
      aria-label="Preview quotation · ${this.esc(label)}" title="Preview quotation">
      <i class="ti ti-file-search" aria-hidden="true"></i></button>${compare ? `<button type="button" class="btn btn-sm btn-ghost"
      data-compare-document="${this.esc(quote)}" title="Compare documents"
      aria-label="Compare ${this.esc(label)} with another quotation"><i class="ti ti-columns" aria-hidden="true"></i></button>` : ""}`;
  },

  wireSources(host, r) {
    this.installComparisonStyles();
    host.querySelectorAll("[data-rfq-table]").forEach((table) => {
      if (table.hasAttribute("data-rfq-supplier-comparison")) this.wireComparison(table);
      else UI.bindTable(table);
    });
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
        id: "rfqQuoteSource", title: compare.length ? "Compare quote documents" : "Quote source",
        number: r.id,
        body: '<div class="quote-source-panel" data-rfq-source-body></div><div data-quote-decision-trail></div><div data-record-activity></div>',
      }, {
        opener,
        onClose: () => { source.quoteSourcesClose?.(false); },
      });
      if (compare.length) panel.classList.add("quote-compare-drawer");
      const source = panel.querySelector("[data-rfq-source-body]");
      QuoteSources.open(source, entries, request, opener, compare, { embedded: true });
      if (entries.length === 1 && entries[0].id) {
        void DecisionTrail.mount(panel.querySelector("[data-quote-decision-trail]"), {
          type: entries[0].draft ? "quote_draft" : "quote", id: entries[0].id,
        });
      }
      void UI.activity(panel.querySelector("[data-record-activity]"), { type: "rfq", id: r.id, decisionTrail: !entries[0]?.id });
      panel.querySelector("h2").focus({ preventScroll: true });
    };
    host.querySelectorAll("[data-rfq-compare], [data-compare-document], [data-preview-quote], [data-preview-draft]").forEach((button) => {
      button.addEventListener("click", () => {
        if (button.hasAttribute("data-rfq-compare")) {
          const panel = UI.openPreview(host, { id: "rfqComparePanel", title: "Quote comparison", number: r.id,
            status: statusBadge(r.status), href: `#/rfqs/${encodeURIComponent(r.id)}`,
            body: this.comparisonReasons(r) + this.comparisonLines(r, { select: false }) + this.roundCharts(r)
              + '<div data-record-activity></div>' }, { opener: button });
          void UI.activity(panel.querySelector("[data-record-activity]"), { type: "rfq", id: r.id });
          this.wireSources(panel, r);
        } else if (button.dataset.compareDocument) {
          const first = choices.find((choice) => choice.id === button.dataset.compareDocument);
          if (first) open(button, [], [first, ...choices.filter((choice) => choice !== first)]);
        } else if (button.dataset.previewQuote) {
          const id = button.dataset.previewQuote;
          open(button, [choices.find((choice) => choice.id === id) || quoteEntry(id)]);
        } else {
          const draft = (r.drafts || []).find((item) => String(item.id) === button.dataset.previewDraft);
          if (draft) open(button, [{
            id: draft.id,
            title: draft.supplier_name || draft.from || "Supplier reply",
            path: `${base}/quote-drafts/${encodeURIComponent(draft.id)}/source`,
            draft: true,
          }]);
        }
      });
    });
  },

  wireComparison(root) {
    const table = root.querySelector("table");
    const extra = root.querySelector("[data-rfq-extra-sort]");
    const originalOrder = [...table.tBodies];
    const sortBy = (value, numeric, ascending) => {
      table.append(...[...originalOrder].sort((a, b) => UI.compareValues(value(a), value(b), numeric) * (ascending ? 1 : -1)));
    };
    extra?.addEventListener("change", () => {
      table.querySelector("[aria-sort]")?.removeAttribute("aria-sort");
      const key = extra.value.replace(/^-/, "");
      if (key) sortBy((body) => body.dataset[key], key === "payment", extra.value === key);
      else table.append(...originalOrder);
    });
    table.addEventListener("click", (event) => {
      const sort = event.target.closest("[data-sort]");
      if (sort) {
        const head = sort.closest("th");
        const ascending = head.getAttribute("aria-sort") !== "ascending";
        table.querySelector("[aria-sort]")?.removeAttribute("aria-sort");
        head.setAttribute("aria-sort", ascending ? "ascending" : "descending");
        if (extra) extra.value = "";
        sortBy((body) => body.rows[0].cells[head.cellIndex].dataset.value, sort.hasAttribute("data-number"), ascending);
        return;
      }
      const row = event.target.closest("[data-rfq-offer]");
      if (!row || !event.target.closest("[data-row-open]") && event.target.closest("a, button, input, label, [data-recommended-badge]")) return;
      const button = row.querySelector("[data-row-open]");
      const detail = row.nextElementSibling;
      detail.hidden = !detail.hidden;
      button.setAttribute("aria-expanded", String(!detail.hidden));
    });
    Why.bindRecommendationBadges(root);
  },

  installComparisonStyles() {
    if (document.getElementById("rfq-comparison-styles")) return;
    const style = document.createElement("style");
    style.id = "rfq-comparison-styles";
    style.textContent = `
      [data-rfq-supplier-comparison] { container-type: inline-size; }
      [data-rfq-supplier-comparison] table { min-inline-size: 100%; }
      [data-rfq-supplier-comparison] table :is(th, td) { padding: 3px 6px; min-inline-size: 0; }
      [data-rfq-supplier-comparison] thead .suite-sort { display: inline-flex; min-block-size: 28px; font-size: inherit; }
      [data-rfq-supplier-comparison] .rfq-head-short { display: none; }
      [data-rfq-supplier-comparison] [aria-sort="ascending"] button::after { content: "↑"; }
      [data-rfq-supplier-comparison] [aria-sort="descending"] button::after { content: "↓"; }
      [data-rfq-supplier-comparison] [data-column="supplier"] {
        position: sticky; inset-inline-start: 0; z-index: 1; text-align: start;
        border-bottom: 1px solid var(--color-border);
      }
      [data-rfq-supplier-comparison] tbody tr[data-rfq-offer] { cursor: pointer; }
      [data-rfq-offer] > :is(th, td) { background: var(--color-surface); white-space: nowrap; }
      [data-rfq-offer][data-rfq-recommended] > :is(th, td) { background: var(--color-primary-soft); }
      [data-rfq-offer]:is(:hover, :focus-within) > :is(th, td) { background: var(--color-hover); }
      [data-rfq-supplier-comparison] tbody tr:last-child > td { border-bottom: 1px solid var(--color-border); }
      [data-rfq-supplier-comparison] tbody > tr:last-child > td[colspan] { padding: 0; }
      .rfq-supplier-cell { display: flex; align-items: center; gap: 4px; }
      .rfq-supplier-cell button {
        display: flex; align-items: center; gap: 4px; min-block-size: 32px; min-inline-size: 0;
        padding: 0 2px; color: var(--color-text); font: inherit; font-weight: var(--weight-semibold);
        border: 0; background: transparent; cursor: pointer;
      }
      .rfq-supplier-cell button span {
        max-inline-size: clamp(4.5rem, calc(100cqi - 25rem), 22rem);
        overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
      }
      .rfq-supplier-cell button[aria-expanded="true"] i { transform: rotate(90deg); }
      .rfq-supplier-cell .pill, [data-rfq-offer] td .pill { padding-inline: 5px; }
      .rfq-supplier-cell .suite-check, .rfq-supplier-detail-head .suite-check { min-block-size: 32px; min-inline-size: 24px; }
      .rfq-supplier-detail {
        position: sticky; inset-inline-start: 0; inline-size: 100cqi; min-inline-size: 0; box-sizing: border-box;
        padding: var(--space-2) var(--space-3); background: var(--color-surface-muted); overflow-wrap: anywhere;
      }
      .rfq-supplier-detail-head { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); }
      .rfq-supplier-line { padding-block: var(--space-2); border-top: 1px solid var(--color-border); }
      .rfq-supplier-line .facts { margin-block: var(--space-2); }
      .rfq-supplier-line li { margin-block: var(--space-1); }
      [data-recommended-badge] { display: inline-flex; cursor: help; }
      [data-recommended-badge] [role="tooltip"] {
        position: fixed; inset: auto; margin: 0; max-inline-size: min(24rem, calc(100vw - 16px));
        padding: var(--space-2); white-space: normal; overflow-wrap: anywhere;
        color: var(--color-text); background: var(--color-surface); border: 1px solid var(--color-border);
        border-radius: var(--radius-sm); box-shadow: var(--shadow-sm); font-size: var(--text-sm);
      }
      [data-rfq-round-charts] {
        display: grid; gap: var(--space-3); grid-template-columns: repeat(auto-fit, minmax(min(100%, 21rem), 1fr));
      }
      @container (width < 38rem) {
        [data-rfq-supplier-comparison] table :is(th, td) { padding-inline: 4px; font-size: 12px; }
        [data-rfq-supplier-comparison] .pill { font-size: 10px; }
        [data-rfq-supplier-comparison] .rfq-head-full { display: none; }
        [data-rfq-supplier-comparison] .rfq-head-short { display: inline; }
      }
    `;
    document.head.append(style);
  },

  notify(r, outcome, destination, detail = "") {
    UI.actionToast({ outcome, number: r.id, detail, next: { message: destination },
      href: `#/rfqs/${encodeURIComponent(r.id)}` });
  },

  wireSupplierActions(root, r, refresh) {
    const base = `/api/rfqs/${encodeURIComponent(r.id)}`;
    this.wireReminder(root.querySelector("[data-remind]"), r, refresh);
    root.querySelector("[data-withdraw-rfq]")?.addEventListener("click", () => {
      const reason = window.prompt("Why are you withdrawing this RFQ?")?.trim();
      if (!reason) return;
      const button = root.querySelector("[data-withdraw-rfq]");
      UI.confirmInline(button, { question: `Withdraw ${r.id}?`, onYes: async () => {
        const res = await API.postJSON(base + "/cancel", { reason });
        if (!res.ok) throw Error(this.failWords(res, "Could not withdraw the RFQ."));
        this.notify(r, "withdrawn", "The RFQ is closed");
        await refresh();
      } });
    });
    root.querySelector("[data-edit-invitees]")?.addEventListener("click", ({ currentTarget: button }) => {
      const current = new Set(r.suppliers.map((s) => s.code));
      const options = new Map([...r.suppliers, ...(r.invitation_options || [])].map((s) => [s.code, s]));
      const panel = UI.openPreview(root, { id: "rfqInvitees", title: "Edit suppliers", number: r.id,
        body: `<form id="rfqInviteeForm" class="form-grid">
          ${[...options.values()].map((s) => `<label class="u-row"><input type="checkbox" name="supplier"
            value="${this.esc(s.code)}"${current.has(s.code) ? " checked" : ""}> ${this.esc(s.name)}</label>`).join("")}
          <p class="field-error" role="alert" data-error></p></form>`,
        footer: '<button class="btn btn-primary" type="submit" form="rfqInviteeForm">Save suppliers</button>',
      }, { opener: button });
      const form = panel.querySelector("form");
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const suppliers = new FormData(form).getAll("supplier");
        const error = form.querySelector("[data-error]");
        const submit = panel.querySelector('[type="submit"]');
        if (!suppliers.length) { error.textContent = "Choose at least one supplier."; return; }
        submit.disabled = true;
        try {
          const res = await API.postJSON(base + "/invitees", { suppliers });
          if (!res.ok) throw Error(this.failWords(res, "Could not save suppliers."));
          panel.querySelector("[data-close-panel]").click();
          this.notify(r, "suppliers updated", "Ready for buyer to send", plural(res.data.suppliers, "supplier"));
          await refresh();
        } catch (failure) {
          if (error.isConnected) error.textContent = failure.message;
        } finally {
          if (submit.isConnected) submit.disabled = false;
        }
      });
    });
  },

  wireReminder(button, r, refresh) {
    button?.addEventListener("click", async () => {
      if (!await UI.confirmAction({ title: `Send a reminder for ${r.id}?`,
        message: "A reminder goes to invited suppliers who have not replied and are due a reminder.",
        confirmLabel: "Send reminder" }) || !button.isConnected) return;
      button.disabled = true;
      try {
        const res = await API.postJSON(`/api/rfqs/${encodeURIComponent(r.id)}/remind`, {});
        if (!res.ok) throw Error(this.failWords(res, "Could not send reminders."));
        if (res.data.sent) this.notify(r, "reminders sent", plural(res.data.sent, "invited supplier"));
        else UI.toast(`${r.id} · No suppliers are due a reminder.`, "info", `#/rfqs/${encodeURIComponent(r.id)}`);
        await refresh();
      } catch (error) {
        UI.toast(`${r.id} · ${error.message}`, "error", `#/rfqs/${encodeURIComponent(r.id)}`);
      } finally {
        if (button.isConnected) button.disabled = false;
      }
    });
  },

  wireNegotiation(root, r, refresh) {
    root.querySelector("#openNegotiation")?.addEventListener("click", () => this.editNegotiation(r, refresh, root));
    root.querySelector("[data-final-round]")?.addEventListener("click", () => this.editNegotiation(r, refresh, root, true));
  },

  editNegotiation(r, refresh, host, final = false) {
    const root = host.querySelector("#negotiationForm");
    if (root?.firstElementChild && final) {
      root.querySelector('[name="final_round"]').checked = true;
      root.querySelector('[name="final_round"]').focus();
      return;
    }
    if (!root || root.firstElementChild) return;
    const targets = new Map(r.negotiation.targets.map((line) => [line.line, line]));
    const suggested = new Set(r.negotiation.targets.map((line) => line.l1.supplier));
    const suppliers = r.comparison.suppliers.filter((quote) => r.suppliers.some(
      (s) => s.code === quote.code && s.invited_at && s.state !== "declined"));
    root.innerHTML = `<form class="form-grid">
      <fieldset><legend>Suppliers to contact</legend>${suppliers.map((s) =>
        `<label class="u-row"><input type="checkbox" name="supplier" value="${this.esc(s.code)}"
          ${suggested.has(s.code) ? "checked" : ""}> ${this.esc(s.name)}</label>`).join("")}</fieldset>
      <label>Price basis<select name="mode"><option value="items">Prices per item</option>
        <option value="percentage">Percentage off each quote</option></select></label>
      <fieldset data-target-prices><legend>Unit prices before GST</legend>
        ${r.comparison.lines.filter((line) => !line.awarded && line.offers.length).map((line) =>
          `<label>${this.esc(line.name)}<input type="number" min="0.01" step="0.01"
            name="price-${line.rfq_line_no}" value="${this.esc(targets.get(line.rfq_line_no)?.target || "")}"></label>`).join("")}</fieldset>
      <label data-percentage hidden>Reduction (%)<input type="number" name="percentage" min="0.01" max="99.99" step="0.01" disabled></label>
      <label>Reply by<input type="date" name="reply_by" min="${businessToday()}" value="${businessToday()}" required></label>
      <label>Note to suppliers <span class="cell-muted">(optional)</span><textarea name="note" rows="2" maxlength="2000"></textarea></label>
      <label class="u-row"><input type="checkbox" name="final_round"${final ? " checked" : ""}> Request best and final offer</label>
      <div class="btn-row"><button type="submit" class="btn btn-primary">Send counter-offer</button>
        <button type="button" class="btn" data-cancel>Cancel</button></div>
      <p class="field-error" role="alert" data-error></p></form>`;
    const form = root.querySelector("form");
    const mode = form.elements.namedItem("mode");
    const prices = root.querySelector("[data-target-prices]");
    const percentage = form.elements.namedItem("percentage");
    mode.addEventListener("change", () => {
      const byPercentage = mode.value === "percentage";
      prices.hidden = prices.disabled = byPercentage;
      percentage.parentElement.hidden = percentage.disabled = !byPercentage;
      percentage.required = byPercentage;
    });
    form.querySelector("[data-cancel]").onclick = () => { root.replaceChildren(); host.querySelector("#openNegotiation")?.focus(); };
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const data = new FormData(form);
      const selected = data.getAll("supplier");
      const submit = event.submitter || form.querySelector('[type="submit"]');
      const error = form.querySelector("[data-error]");
      error.textContent = "";
      if (!selected.length) { error.textContent = "Choose at least one supplier."; return; }
      const body = { suppliers: selected, expected_round: r.negotiation.next_round,
        reply_by: data.get("reply_by"), note: data.get("note"),
        final_round: data.has("final_round") };
      if (mode.value === "percentage") body.percentage = data.get("percentage");
      else body.targets = Object.fromEntries([...data].filter(([name, value]) => name.startsWith("price-") && value)
        .map(([name, value]) => [name.slice(6), value]));
      UI.confirmInline(submit, {
        question: `Send ${body.final_round ? "a best and final offer request" : "a counter-offer"} to ${plural(selected.length, "supplier")}?`,
        onYes: async () => {
          const res = await API.postJSON(`/api/rfqs/${encodeURIComponent(r.id)}/counter-offers`, body);
          if (!res.ok) throw Error(this.failWords(res, "Could not send the counter-offer."));
          this.notify(r, `negotiation round ${res.data.round} sent`, `Awaiting replies from ${plural(res.data.suppliers, "supplier")}`);
          await refresh();
        },
      });
    });
    form.querySelector("input")?.focus();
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
    const page = document.getElementById("appContent");
    this.wireSupplierActions(page, r, rerender);
    this.wireNegotiation(page, r, rerender);
    on("extendBtn", async () => {
      const due = this.readDate(document, "extendDate");
      if (!due) return;
      const res = await API.postJSON(`/api/rfqs/${encodeURIComponent(r.id)}/extend`, {
        due_date: due,
        reason: document.getElementById("extendReason").value,
      });
      if (res.ok) { this.notify(r, "closing date extended", "Invited suppliers notified"); return rerender(); }
      say("extendNote", res.data.detail || "The closing date was not moved.");
    });

    const openQuotes = () => {
      const tab = tabs?.querySelector('button[data-tab="quotes"]');
      tab?.click();
      tabs?.scrollIntoView({ behavior: "smooth", block: "start" });
    };
    page.querySelectorAll("[data-rfq-open-quotes]").forEach((button) => button.addEventListener("click", openQuotes));
    const openQuote = (supplier) => {
      const form = document.getElementById("quoteForm");
      if (!form) return;
      const select = form.querySelector("#qSupplier");
      if (supplier && [...select.options].some((option) => option.value === supplier)) select.value = supplier;
      openQuotes();
      form.style.display = "block";
      this.loadQuoteTerms(form.querySelector("#qTerms"));
      (supplier ? form.querySelector(".qPrice") : select)?.focus({ preventScroll: true });
      form.scrollIntoView({ behavior: "smooth", block: "center" });
    };
    page.querySelectorAll("[data-record-quote]").forEach((button) =>
      button.addEventListener("click", () => openQuote(button.dataset.recordQuote)));
    page.querySelectorAll(".rfq-delivery-date").forEach((field) => {
      const update = () => {
        const days = this.deliveryOffset(field.value);
        field.nextElementSibling.textContent = days == null ? "" : days === 0 ? "Today"
          : days > 0 ? `${plural(days, "day")} from today` : `${plural(-days, "day")} ago`;
      };
      field.addEventListener("input", update);
      update();
    });
    on("addQuoteBtn", () => openQuote());
    if (Router.context?.params.enterQuote === "1") openQuote(Router.context.params.supplier);
    on("cancelQuote", () => { const form = document.getElementById("quoteForm"); if (form) form.style.display = "none"; });
    on("saveQuote", async ({ currentTarget: button }) => {
      const validUntil = this.readDate(document, "qValid", true);
      if (validUntil === null) return;
      const valid = document.querySelector('[name="qValid"]');
      const expired = validUntil && validUntil < businessToday();
      UI.fieldError(valid, expired ? `Choose ${UI.date(businessToday())} or later.` : "");
      if (expired) { valid.focus(); return; }
      const priced = [...document.querySelectorAll("#quoteForm tbody tr")].filter((tr) => {
        const price = tr.querySelector(".qPrice");
        return price.value || price.validity.badInput;
      });
      if (!priced.length) { say("quoteNote", "Enter a price for at least one item."); return; }
      const rates = (r.gst_rates || []).map(Number);
      for (const tr of priced) {
        const price = tr.querySelector(".qPrice");
        price.min = "0.0001";
        if (quantityError(price, { field: "price" })) { price.focus(); return; }
        const qty = tr.querySelector(".qQty");
        if (quantityError(qty, { unit: qty.dataset.unit, optional: true })) { qty.focus(); return; }
        const discount = tr.querySelector(".qDisc");
        if (quantityError(discount, { optional: true })) { discount.focus(); return; }
        const gst = tr.querySelector(".qGst");
        const bad = !gst.value || (rates.length && !rates.includes(Number(gst.value)));
        UI.fieldError(gst, bad ? (rates.length ? `Choose a GST rate from ${rates.map((rate) => `${rate}%`).join(", ")}.` : "Enter a GST rate.") : "");
        if (bad) { gst.focus(); return; }
        if (!tr.querySelector(".qDays").reportValidity()) return;
      }
      const rows = priced
        .map((tr) => ({
          rfq_line_no: Number(tr.dataset.line),
          unit_price: tr.querySelector(".qPrice").value,
          qty: tr.querySelector(".qQty").value || null,
          discount_pct: tr.querySelector(".qDisc").value,
          gst_rate: tr.querySelector(".qGst").value,
          delivery_days: this.deliveryOffset(tr.querySelector(".qDays").value),
        }));
      const supplier = document.getElementById("qSupplier").value;
      const warranty = document.getElementById("qWarranty");
      if (quantityError(warranty, { optional: true, field: "warranty in months" })) { warranty.focus(); return; }
      const res = await this.send(button, `/api/rfqs/${encodeURIComponent(r.id)}/quotes`, {
        supplier_code: supplier,
        valid_until: validUntil,
        payment_terms_code: document.getElementById("qTerms").value,
        warranty_months: warranty.value,
        freight: document.getElementById("qFreight").value,
        packing_forwarding: document.getElementById("qPacking").value,
        lines: rows,
      }, "quoteNote", "The quote was not saved.");
      if (res.ok) {
        this.notify(r, `${this.supplierName(r, supplier)}’s quote saved`, "Buyer can compare quotes");
        return rerender();
      }
    });

    document.querySelectorAll(".draftConfirm").forEach((btn) => btn.addEventListener("click", async () => {
      const id = btn.dataset.id;
      const edits = {};
      const rows = [...document.querySelectorAll(`tr[data-draft="${id}"]`)];
      if (rows.some((tr) => !tr.querySelector(".dDays").reportValidity())) return;
      rows.forEach((tr) => {
        edits[tr.dataset.line] = {
          unit_price: tr.querySelector(".dPrice").value,
          discount_pct: tr.querySelector(".dDisc").value,
          gst_rate: tr.querySelector(".dGst").value,
          delivery_on: tr.querySelector(".dDays").value,
        };
      });
      const note = document.querySelector(`.draftNote[data-id="${id}"]`);
      btn.disabled = true;
      try {
        const res = await API.postJSON(`/api/quote-drafts/${id}/confirm`, { edits });
        if (res.ok) { this.notify(r, "reply confirmed", "Quote comparison updated"); return rerender(); }
        if (note) note.textContent = this.failWords(res, "That did not work.");
      } catch {
        if (note) note.textContent = "That did not work: the server could not be reached. Try again.";
      } finally {
        if (btn.isConnected) btn.disabled = false;
      }
    }));
    document.querySelectorAll(".draftDismiss").forEach((btn) => btn.addEventListener("click", async () => {
      const field = document.getElementById(`draftDismissReason${btn.dataset.id}`);
      const input = field.querySelector("input");
      if (field.hidden) { field.hidden = false; input.focus(); return; }
      const reason = input.value.trim();
      if (!reason) { UI.fieldError(input, "Enter a reason to dismiss the reply."); input.focus(); return; }
      UI.fieldError(input, "");
      if (!await UI.confirmAction({ title: `Dismiss this supplier reply for ${r.id}?`,
        confirmLabel: "Dismiss", danger: true }) || !btn.isConnected) return;
      const note = document.querySelector(`.draftNote[data-id="${btn.dataset.id}"]`);
      btn.disabled = true;
      try {
        const res = await API.postJSON(`/api/quote-drafts/${btn.dataset.id}/dismiss`, { note: reason });
        if (!res.ok) throw Error(this.failWords(res, "Could not dismiss the reply."));
        this.notify(r, "reply dismissed", "Buyer can review remaining replies in Quotes");
        await rerender();
      } catch (error) {
        if (note) note.textContent = error.message;
      } finally {
        if (btn.isConnected) btn.disabled = false;
      }
    }));

    this.wireLetterPreview(r, document);
    on("rfqOpenLetter", () => {
      const preview = document.getElementById("previewLetter");
      if (preview) { UI.showTabOf(preview); preview.click(); }
    });
    on("rfqAwardWithdraw", ({ currentTarget: button }) => UI.confirmInline(button, {
      question: `Withdraw the award of ${r.id}?`,
      onYes: async () => {
        const res = await this.postAwardDecision(r.id, "withdraw", {});
        if (!res.ok) throw new Error(this.failWords(res, "The award was not withdrawn."));
        this.notify(r, "award withdrawn", "Returns to Quotes for a new selection");
        return rerender();
      },
    }));
    const waiting = document.getElementById("rfqAwardDecision");
    if (waiting && r.award_waiting) {
      const session = Object.create(DecisionsView);
      session.selected = { kind: "rfq.award_short", record: r.id, rfq_no: r.id, link: `#/rfqs/${encodeURIComponent(r.id)}` };
      session.proposal = { id: r.award_waiting.proposal_id, payload: { rfq: r.id } };
      session.wireProposal(session.proposal, waiting, async (outcome, data, _detail, { kind } = {}) => {
        const words = kind === "error" ? data?.next?.message || "The approved action could not be completed."
          : outcome === "Approved" ? DecisionsView.approvedWords(session.selected, data?.result) : "Rejected · Returned to the buyer";
        UI.toast(`${r.id} · ${words}`, kind === "error" ? "error" : "success", `#/rfqs/${encodeURIComponent(r.id)}`);
        this.awardDone = { id: r.id, words };
        await rerender();
      });
    }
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
      this.openPdf(`/api/rfqs/${encodeURIComponent(r.id)}/document/${encodeURIComponent(a.dataset.supplier)}`);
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
      const needsReason = r.comparison.lines.some((line) => {
        const selected = choices[line.rfq_line_no];
        const split = splits[line.rfq_line_no];
        return (selected || split) && (line.qualifying < r.comparison.min_quotes
          || (split ? !line.split?.worthwhile : selected !== line.recommended || selected !== line.cheapest || line.split?.worthwhile));
      });
      if (needsReason && !reason?.value.trim()) {
        say("awardNote", "Enter a reason for an override or too few qualifying quotes.");
        reason?.focus();
        return;
      }
      const res = await API.postJSON(`/api/rfqs/${encodeURIComponent(r.id)}/award`, {
        choices, splits, reason: reason ? reason.value : "", ...(regret ? { regret_notes: regret.checked } : {}),
      });
      if (res.ok && (res.data.status === "waiting" || res.data.status === "award_proposed")) {
        this.notify(r, "award proposed", res.data.approver_name ? `Awaiting approval from ${res.data.approver_name}` : "Awaiting approval");
        await rerender();
        say("awardNote", res.data.status === "award_proposed"
          ? `Waiting for ${res.data.approver_name || "the approver"} to decide this award.`
          : `${res.data.message} (proposal ${res.data.proposal_id}).`);
        return;
      }
      if (res.ok && (res.data.conditional || []).length) {
        this.notify(r, "conditional award saved", "Awaiting supplier activation");
        await rerender();
        say("awardNote", `Conditional award (${res.data.conditional.join(", ")}): no order until the supplier is activated.`);
        return;
      }
      if (res.ok) { this.notify(r, "suppliers selected", "Moves to purchase orders"); return rerender(); }
      say("awardNote", this.failWords(res, "The selection was not saved."));
    };

    const decide = async (path, body) => {
      try {
        const res = await this.postAwardDecision(r.id, path, body);
        if (res.ok) {
          const destinations = { approve: ["award approved", "Moves to draft rate contracts"],
            reject: ["award rejected", "Returns to the buyer"], withdraw: ["award withdrawn", "Returns to Quotes for a new selection"] };
          this.notify(r, ...destinations[path]);
          return rerender();
        }
        say("awardDecisionMsg", this.failWords(res, "That did not work."));
      } catch {
        say("awardDecisionMsg", "That did not work: the server could not be reached. Try again.");
      }
    };
    on("awardApprove", (e) => UI.confirmInline(e.currentTarget, {
      question: `Approve the award of ${r.id}?`,
      onYes: () => { const note = document.getElementById("awardDecisionNote"); return decide("approve", { note: note ? note.value : "" }); },
    }));
    for (const [verb, field] of [["Reject", "awardDecisionNote"], ["Withdraw", "awardWithdrawReason"]]) {
      on(`award${verb}`, ({ currentTarget: button }) => {
        const input = document.getElementById(field);
        const reason = input?.value.trim();
        if (!reason) { say("awardDecisionMsg", `Enter a reason to ${verb.toLowerCase()} the award.`); input?.focus(); return; }
        UI.confirmInline(button, { question: `${verb} the award of ${r.id}?`, yesLabel: verb,
          onYes: () => decide(verb.toLowerCase(), { reason }) });
      });
    }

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
          this.notify(r, "sent", "Awaiting replies from invited suppliers");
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
    const askSend = async (button) => {
      if (await this.confirmSend([r]) && button.isConnected) await confirmOneSend(button);
    };
    on("confirmOne", (e) => askSend(e.currentTarget));
    on("confirmOneRetry", (e) => askSend(e.currentTarget));

    on("prospectInvite", async () => {
      const pick = document.getElementById("prospectPick");
      if (!pick) return;
      const res = await API.postJSON(`/api/rfqs/${encodeURIComponent(r.id)}/prospects`, { supplier_code: pick.value });
      if (res.ok) {
        this.notify(r, "supplier invited", r.status === "sent" ? "Awaiting supplier reply" : "Ready for buyer to send");
        return rerender();
      }
      say("prospectNote", res.data.detail || "The prospect was not invited.");
    });
  },
};
void import("./rfq-compare.js").then(({ install }) => install(RfqsView));
