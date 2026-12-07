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
      label: "Awaiting quotes", rows: (r) => r.status === "sent" && !r.ready_to_award,
      emptyTitle: "Nothing is waiting for quotes",
    },
    compare: { label: "Ready to compare", rows: (r) => r.ready_to_award },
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
        <h1>RFQs &amp; Quotations</h1>
        <div class="page-actions">
          ${canCreate ? '<button type="button" class="btn btn-primary" id="newPeriodRfq">New RFQ</button>' : ""}
          ${canCreate ? '<button type="button" class="btn" id="rfqEnterQuote" hidden>Record a supplier’s quote</button>' : ""}
        </div>
      </div>
      <div id="periodForm"></div><div id="rfqQuotePicker" hidden></div>
      <div class="buying-list-tools"><div id="rfqViews"></div>
        <div class="table-toolbar"><label class="u-row"><input type="checkbox" id="rfqMine"${this.mine ? " checked" : ""}> Mine</label><label class="table-search"><span class="sr-only">Search RFQs</span>
          <input id="listSearch" type="search" placeholder="Search RFQs" value="${this.esc(params.search)}"></label></div>
      </div>
      <div id="confirmNote" class="note-line" role="status"></div>
      <div class="buying-workspace"><div id="tableWrap">${UI.skeletonRows(4, "Loading RFQs")}</div>
        <aside class="u-stack"><div id="rfqRecommendations"></div></aside></div>
`;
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
      const tab = this.view;
      const [rows, sent] = await Promise.all([
        API.listRfqs(),
        tab === "compare" ? API.getJSON("/api/rfqs?tab=compare") : [],
      ]);
      if (!wrap.isConnected || this.view !== tab) return;
      this.rows = [...new Map([...rows, ...sent.filter(this.VIEWS.compare.rows)].map((row) => [row.id, row])).values()];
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
    UI.bindFilterChips(chips, async (key) => {
      const compare = this.view === "compare" || key === "compare";
      this.view = key;
      this.rememberView(key);
      Router.rememberFilters({ tab: key });
      if (compare) await this.loadRows();
      else this.drawRows();
      chips.querySelector(`[data-filter-key="${key}"]`)?.focus();
    });
    const view = this.VIEWS[this.view];
    const shown = rows.filter(view.rows);
    const enter = document.getElementById("rfqEnterQuote");
    const quoteable = rows.filter((row) => row.status === "sent" && row.due_date >= businessToday());
    if (enter) {
      enter.hidden = !quoteable.length;
      enter.onclick = () => this.pickQuoteRfq(quoteable, enter);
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
        { key: "due", label: "Quote cutoff", width: 180 }, { key: "status", label: "Status", width: 125 },
        { key: "actions", label: "", sort: false, width: 145 },
      ],
      rows: shown.map((r) => ({
        key: r.id, selectable: r.waiting_to_send,
        values: { rfq: r.title, due: r.due_date, quotes: r.quote_count },
        cells: {
          rfq: this.registerRecord(this.panelTitle(this.itemDetails?.get(r.id) || r), r.id) +
            (r.estimate == null ? "" : UI.tableText(UI.wholeMoney(r.estimate) + " estimate", "cell-muted")),
          quotes: this.replyDots(r), due: UI.quoteDeadline(r.quote_cutoff_at, r.due_date),
          status: (r.counter_offer_pending ? UI.statusChip("Counter-offer sent", "info") : r.status === "sent" && r.quote_count > 0
            ? UI.statusChip(`${plural(r.quote_count, "quote")} in`, "info")
            : `${statusBadge(r.status)}<div class="cell-muted">${r.status === "awarded" && r.order_nos?.length ? this.orderLinks(r.order_nos) : this.esc(this.waitsFor(r))}</div>`) +
            (r.silent_suppliers && r.status === "sent"
              ? UI.tableText(`Reply date passed · ${plural(r.silent_suppliers, "supplier")} silent`, "cell-muted") : ""),
          actions: `<div class="rfq-row-actions"><button type="button" class="btn btn-sm" data-row-open${r.quote_count && !r.waiting_to_send ? " data-rfq-list-compare" : ""}>
            ${canSend && r.waiting_to_send ? "Send" : r.quote_count ? "Compare" : "View"}</button>
            ${r.can_remind && r.replies?.some((s) => ["Sent", "Viewed"].includes(s.state)) ?
              '<button type="button" class="btn btn-sm" data-rfq-list-reminder>Send reminder</button>' : ""}
            ${r.can_edit_invitees ? '<button type="button" class="btn btn-sm" data-row-open data-rfq-list-invite>Invite another</button>' :
              this.prospectLink(this.itemDetails?.get(r.id))}</div>`,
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
      (actions?.querySelector(".rfq-row-actions") || actions)?.insertAdjacentHTML("beforeend", this.prospectLink(record));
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

  pickQuoteRfq(rows, opener) {
    const picker = document.getElementById("rfqQuotePicker");
    picker.hidden = false;
    picker.innerHTML = UI.card({ title: "Record a supplier’s quote", body: `
      <label class="field">RFQ<select data-quote-rfq>${rows.map((r) =>
        `<option value="${this.esc(r.id)}">${this.esc(this.panelTitle(this.itemDetails?.get(r.id) || r))} · ${this.esc(r.id)}</option>`).join("")}</select></label>
      <div class="btn-row"><button type="button" class="btn" data-cancel>Cancel</button>
        <button type="button" class="btn btn-primary" data-go-quote>Continue</button></div>` });
    picker.querySelector("select").focus();
    picker.querySelector("[data-cancel]").onclick = () => { picker.hidden = true; opener.focus(); };
    picker.querySelector("[data-go-quote]").onclick = () => {
      Router.go("rfqs", { id: picker.querySelector("select").value, tab: "quotes", enterQuote: 1 });
    };
  },

  registerRecord(title, no) {
    return `<button type="button" class="suite-record" data-row-open>
      ${UI.tableText(title, "suite-record-name")}${UI.tableText(no, "suite-record-context")}</button>`;
  },

  orderLinks(numbers) {
    return numbers.map((no) => UI.documentNumber(no, { href: `#/purchase-orders/${encodeURIComponent(no)}`, showType: false })).join(", ");
  },

  waitsFor(r) {
    if (r.waiting_to_send) return "Confirm send";
    if (r.status === "draft") return "Invite suppliers";
    if (r.status === "sent") return Number(r.vendor_count) > Number(r.quote_count) ? "Supplier replies" : "Compare quotes";
    if (r.status === "award_proposed") return Auth.can("rfq.award_approve") ? "Approve award" : "Awaiting approval";
    if (r.status !== "awarded") return "—";
    return "Create order";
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

  previewRfq(key, opener) {
    const tab = opener?.hasAttribute("data-rfq-list-invite") ? "suppliers" : opener?.hasAttribute("data-rfq-list-compare") ? "quotes" : "";
    Router.go(`rfqs/${encodeURIComponent(key)}${tab ? "?tab=" + tab : ""}`);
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
    const loading = container.lastElementChild;
    let r;
    try {
      r = await API.getRfq(id);
    } catch (err) {
      if (!loading.isConnected) return;
      container.innerHTML = /\(404\)/.test(String(err && err.message))
        ? `${top}${UI.emptyState({ title: "That request for quotation could not be found", text: "It may have been mistyped. Open it from Quotations." })}`
        : err && err.status === 403
          ? `${top}${UI.noAccess({ what: "this request for quotation", error: err })}`
          : `${top}${UI.errorState({ title: "This request for quotation could not load", text: "Go back to Quotations and try again." })}`;
      return;
    }
    if (!loading.isConnected) return;
    if (r.error) { container.innerHTML = `${top}${UI.emptyState({ title: "That request for quotation could not be found", text: this.esc(r.error) })}`; return; }
    await rfqComparisonReady;
    if (!loading.isConnected) return;
    this.rfq = r;
    try {
      container.innerHTML = this.page(r);
    } catch {
      container.innerHTML = `${top}${UI.errorState({ title: "This request for quotation could not be shown", text: "Go back to Quotations and try again; if it still fails, tell your administrator." })}`;
      return;
    }
    this.wire(r);
    this.showRelatedQuotations(container, r);
    this.wireSources(container, r);
    this.wireAward(container, r);
    void this.loadActivity(container.querySelector("[data-rfq-activity]"), r);
    const params = Router.context?.params || {};
    const quote = (r.quotes || []).find((entry) => entry.quote_no === params.quote);
    const draft = (r.drafts || []).find((entry) => String(entry.id) === params.quoteDraft);
    if (params.trail === "1") void DecisionTrail.mount(container.querySelector("[data-rfq-decision-trail]"), {
      type: quote ? "quote" : draft ? "quote_draft" : "rfq",
      id: quote?.quote_no || draft?.id || r.id, reveal: params.trail === "1",
    });
    FlowStrip.planFor("rfq", r.id, "rfqPlan"); // where this request sits on its plan line
    SupplierMessages.mount(document.getElementById("supplierMessagesBox"), "rfqs", r.id);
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
    const c = r.comparison;
    const hasAwards = c.lines.some((line) => line.awarded);
    const drafts = (r.drafts || []).filter((d) => ["pending", "needs_person"].includes(d.status)).length;
    const tabs = [
      { key: "quotes", label: "Quotes", count: drafts || c.quotes_received || "", hot: !!drafts,
        html: `<div class="rfq-tab"><section class="card">${this.comparisonLines(r)}${this.awardBar(r)}</section>
          ${this.draftsPanel(r)}${this.quoteForm(r)}<section id="rfqQuoteSource" class="card quote-source-panel" hidden></section>
          ${this.noResponseCard(r)}</div>` },
      { key: "suppliers", label: "Suppliers", count: r.suppliers.length,
        html: `<div class="rfq-tab">${this.suppliersCard(r)}
          ${r.can_edit_invitees ? '<button type="button" class="btn" data-edit-invitees>Edit suppliers</button>' : ""}
          <div id="rfqInvitees" hidden></div><div id="rfqPreview" aria-live="polite"></div>
          ${this.sendBar(r)}<div id="supplierMessagesBox"></div></div>` },
      { key: "items", label: "Requested items", count: r.lines.length || "", html: `<div class="rfq-tab">
        <section class="card">${this.itemsTable(r)}</section><div data-rfq-related-groups></div><div id="rfqPlan"></div></div>` },
      { key: "analysis", label: "Why recommended", html: `<div class="rfq-tab">${this.comparisonReasons(r)}</div>` },
      { key: "activity", label: "Activity", html: `<div class="rfq-tab"><section class="card" data-rfq-activity
        aria-label="Activity">${this.activityTable(this.activity(r))}</section>
        <div data-rfq-decision-trail></div></div>` },
    ];
    const requestedTab = Router.context?.params.tab;
    const requested = requestedTab === "details" ? "analysis" : requestedTab;
    const remembered = this.tabOf?.hash === window.location.hash ? this.tabOf.key : null;
    const active = [remembered, requested].find((key) => tabs.some((tab) => tab.key === key && tab.html))
      || (Router.context?.params.trail === "1" ? "activity" : r.status === "draft" ? "suppliers" : "quotes");
    return `<article class="rec-page rfq-record">${this.recordHead(r)}${this.awardWaitingBar(r)}
      ${!r.award_waiting && (r.status === "awarded" || hasAwards)
        ? `<section class="card rfq-banner" data-award-orders aria-label="Award status"><strong>${
          r.status === "awarded" ? "Awarded" : "Some lines awarded"}</strong></section>` : ""}
      ${r.award_decision && !r.award_waiting ? this.awardPanel(r) : ""}
      <section class="card rfq-trail" data-rfq-trail>${this.recordTrail(r)}</section>${UI.tabs("rfqTabs", tabs, active)}
      ${this.trialComparison(r)}
      ${r.negotiation?.targets?.length || r.negotiation?.rounds?.length ? `<section class="rfq-tab" data-rfq-negotiation hidden>
        <div><button type="button" class="btn btn-sm" data-rfq-close-panel>Close negotiation</button></div>
        ${this.roundCharts(r)}${this.negotiationCard(r)}</section>` : ""}</article>`;
  },

  recordHead(r) {
    const c = r.comparison;
    const status = r.award_waiting?.can_decide ? "Waiting for you"
      : r.status === "sent" ? `${c.quotes_received} of ${c.invited} quotes in` : ({ draft: "Draft", award_proposed: "Award waiting", awarded: "Awarded", cancelled: "Cancelled" }[r.status] || "Quotation");
    const title = r.award_waiting?.can_decide ? "RFQ award" : "RFQ";
    const request = r.request_no && UI.documentNumber(r.request_no, { href: `#/requisitions/${encodeURIComponent(r.request_no)}` });
    const need = this.needByDates(r);
    const facts = [request ? `For ${request}` : "", this.esc(r.delivery_location_name), UI.quoteDeadline(r.quote_cutoff_at, r.due_date),
      need.length ? `Needed by ${need.map((date) => UI.date(date)).join(" / ")}` : ""];
    const canPreview = r.status === "draft" && r.proposal_id && Auth.can("rfq.send");
    return `${this.backLink()}<header class="card rec-head">
      <div><div class="rec-head-title"><h1>${title} · ${this.esc(r.category_name || this.panelTitle(r))}</h1>
        <span class="rec-chip">${this.esc(status)}</span>${this.docNo(r.id)}</div>
        <p class="rec-head-line">${facts.filter(Boolean).join(" · ")}</p></div>
      <div class="rec-head-actions">
        ${canPreview ? '<button type="button" class="btn" id="rfqOpenLetter">Preview supplier letters</button>' : ""}
        ${r.kind === "period" && ["draft", "sent"].includes(r.status) && Auth.can("rfq.create")
          ? '<button type="button" class="btn" data-withdraw-rfq>Withdraw RFQ</button>' : ""}
        ${this.moreActions(r)}
        ${this.awardAvailable(r) ? `<button type="button" class="btn btn-primary" id="awardTop">${r.kind === "period" ? "Propose award" : "Award"}</button>` : ""}
      </div></header>`;
  },

  needByDates(r) {
    return [...new Set(r.lines.map((line) => line.need_by).filter(Boolean))].sort();
  },

  moreActions(r) {
    const trial = r.comparison.lines.some((line) => line.explanation?.trial);
    const negotiate = r.negotiation?.targets?.length || r.negotiation?.rounds?.length;
    if (!trial && !negotiate) return "";
    return `<details class="rfq-more"><summary class="btn">More ▾</summary><div class="card rfq-more-menu">
      ${trial ? '<button type="button" data-rfq-more="trial">Try different weights<small>Rank again using different criteria</small></button>' : ""}
      ${negotiate ? '<button type="button" data-rfq-more="negotiation">Negotiate<small>Counter-offer round</small></button>' : ""}
    </div></details>`;
  },

  awardApprover(decision) {
    if (!decision) return "";
    return (decision.delegate_name !== decision.delegate && decision.delegate_name)
      || (decision.approver_name !== decision.approver && decision.approver_name) || "";
  },

  recordTrail(r, { orders = [], ready = false } = {}) {
    const c = r.comparison;
    const sent = Boolean(r.sent_at || ["sent", "award_proposed", "awarded"].includes(r.status));
    const pending = Boolean(r.award_waiting || r.award_decision?.status === "waiting");
    const awarded = c.lines.some((line) => line.awarded);
    const allAwarded = c.lines.length > 0 && c.lines.every((line) => line.awarded);
    const approved = r.kind === "period" ? r.award_decision?.status === "approved" : r.short_award_approved;
    const orderLinks = orders.map(({ no }) => UI.documentNumber(no, { href: `#/purchase-orders/${encodeURIComponent(no)}` }));
    const accepted = allAwarded && ready && orders.length > 0 && orders.every((order) => order.acknowledged);
    const contracts = r.award_decision?.contracts || [];
    const href = `#/rfqs/${encodeURIComponent(r.id)}`;
    const allQuotes = c.invited > 0 && c.quotes_received >= c.invited;
    const quoteStageDone = allQuotes || pending || awarded || (c.quotes_received > 0 && (r.closed || !c.waiting_for?.length));
    const latest = (r.quotes || []).map((q) => q.received_at || q.received_on).filter(Boolean).sort().at(-1);
    const steps = [
      { name: "RFQ sent", href: href + "?tab=suppliers", done: sent, lines: [r.sent_at ? UI.date(r.sent_at) : ""] },
      { name: `Quotes in (${c.quotes_received}/${c.invited})`, href: href + "?tab=quotes", done: quoteStageDone,
        lines: [latest ? UI.date(latest) : ""] },
      { name: "Award", href: href + "?tab=quotes", done: allAwarded || pending,
        lines: [!allAwarded && !pending && r.due_date ? UI.quoteDeadline(r.quote_cutoff_at, r.due_date) : "", this.esc(r.owner_name)] },
      ...(pending || approved ? [{ name: "Manager approval", done: approved,
        lines: [this.esc(r.award_waiting?.waiting_for || this.awardApprover(r.award_decision))] }] : []),
      ...(r.kind === "period" ? [{ name: "Rate contract", done: contracts.length > 0,
        lines: [contracts.map((no) => UI.documentNumber(no, { href: `#/contracts/${encodeURIComponent(no)}` })).join(" ? ")] }]
        : [{ name: "Purchase order", done: allAwarded && ready && orders.length > 0, lines: [orderLinks.join(" ? ")] },
          { name: "Supplier accepts", done: accepted }]),
    ];
    return UI.recordTrail({ title: "Trail", label: "RFQ trail", steps, now: steps.findIndex((step) => !step.done) })
      .replace('<span class="rec-step-name">Manager approval', '<span class="rec-step-name" data-rfq-approval>Manager approval');
  },

  // ---- the letter each supplier gets, first on the page, and the one action that sends it (D42)

  /**
   * The letter comes before the action: a buyer reads the subject, the body, the files and the reply-by date of the
   * supplier they are about to mail, and only then reaches Preview / Confirm and send. Send is never above an unread
   * letter (the owner's review of the designs, and D42).
   */
  suppliersCard(r) {
    const canPreview = Auth.can("rfq.send");
    const quotes = new Map(r.comparison.suppliers.map((quote) => [quote.code, quote.quote_no]));
    const received = new Map((r.quotes || []).map((q) => [q.quote_no, q.received_at || q.received_on]));
    const columns = [
      { key: "supplier", label: "Supplier" }, { key: "state", label: "Status" },
      { key: "quote", label: "Quote received" }, { key: "reminders", label: "Reminders", numeric: true },
      { key: "date", label: "Last reminder" },
      { key: "actions", label: "Actions", sort: false },
    ];
    const rows = r.suppliers.map((supplier) => {
      const quote = received.get(quotes.get(supplier.code)) || (supplier.display_state === "Quoted" ? supplier.responded_at : "");
      const pdf = `/api/rfqs/${encodeURIComponent(r.id)}/document/${encodeURIComponent(supplier.code)}`;
      return { key: supplier.code, values: { quote, date: supplier.last_reminded_at, reminders: supplier.reminders },
        cells: {
          supplier: UI.tableText(supplier.name),
          state: this.supplierStatus(supplier),
          quote: this.activityDate(quote),
          reminders: this.esc(supplier.reminders || 0), date: this.activityDate(supplier.last_reminded_at),
          actions: `<span class="rfq-supplier-actions"><a href="${pdf}" class="btn btn-sm btn-ghost rfqPdf"
            data-supplier="${this.esc(supplier.code)}">RFQ PDF</a>
            ${canPreview ? `<button type="button" class="btn btn-sm btn-ghost rfqPreview" data-supplier="${this.esc(supplier.code)}" data-name="${this.esc(supplier.name)}">Letter</button>` : ""}
            ${this.supplierQuoteAction(r, supplier)}</span>
            ${supplier.error ? `<div class="cell-muted">${this.esc(supplier.error)}</div>` : ""}`,
        },
      };
    });
    return `<section class="card"><div data-rfq-table class="rfq-suppliers-table">${UI.dataTable({ label: "Invited suppliers", columns, rows,
      empty: "No suppliers invited" })}</div>
      <div class="rfq-supplier-tools">${this.invitePanel(r)}${this.extendCard(r)}</div>
      ${r.can_remind && r.comparison.waiting_for?.length ? '<div class="card-body"><button type="button" class="btn btn-sm" data-remind>Send reminder</button></div>' : ""}
      ${this.suppliersInsight(r)}</section>`;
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
        sub: `${this.docNo(r.id)} · to ${this.esc(who.email || "the supplier's address")} · ${UI.quoteDeadline(r.quote_cutoff_at, r.due_date)}`,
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
  async openPdf(path) {
    try {
      const res = await Auth.fetch(`${API.base}${path}`);
      if (!res.ok) throw new Error(String(res.status));
      await API.downloadResponse(res, "quotation-request.pdf");
    } catch {
      UI.toast("That file could not be made. Try again in a moment.", "error");
    }
  },

  routeWords(l) {
    return this.ROUTE_WORDS[l.route] || l.route;
  },

  itemsTable(r) {
    const columns = [
      { key: "item", label: "Item" }, { key: "description", label: "Description" },
      { key: "quantity", label: "Qty", numeric: true }, { key: "unit", label: "Unit" },
      { key: "need", label: "Need-by" }, { key: "estimate", label: "Estimate", numeric: true },
      { key: "request", label: "Request" },
    ];
    const rows = r.lines.map((line) => ({
      key: line.line_no, values: { quantity: line.qty, need: line.need_by, estimate: line.estimate },
      cells: {
        item: this.esc(line.item_code || "—"),
        description: this.esc(line.name),
        quantity: this.esc(formatQty(line.qty)),
        unit: this.esc(UI.unit(line.uom)),
        need: UI.date(line.need_by),
        estimate: line.estimate == null ? "—" : UI.money(line.estimate, true),
        request: line.request_no ? UI.documentNumber(line.request_no,
          { href: `#/requisitions/${encodeURIComponent(line.request_no)}` }) : "—",
      },
    }));
    const estimates = r.lines.map((line) => DashKit.paise(line.estimate));
    const sources = [...new Set(r.lines.map((line) => line.estimate_source?.split(" on ")[0]).filter(Boolean))];
    const captions = { "last price paid": "Estimate from last price paid", average_paid: UI.estimateSource("average_paid") };
    const caption = (sources.length === 1 && captions[sources[0]]) || "Total estimate";
    const total = estimates.length && estimates.every((value) => value != null)
      ? this.comparisonCost(estimates.reduce((sum, value) => sum + value, 0n)) : null;
    return `<div data-rfq-table>${UI.dataTable({ label: "Requested items", rows, columns, empty: "No items recorded" })}</div>
      ${total == null ? "" : `<div class="card-foot rfq-estimate"><span class="cell-muted">${caption}</span> <strong>${UI.money(total, true)}</strong></div>`}`;
  },

  supplierStatus(s) {
    const tone = { Declined: "rejected", Quoted: "approved", Viewed: "info", Sent: "sent",
      "Send failed": "blocked", "To send": "draft" };
    const labels = { Sent: "Invited" };
    return UI.statusChip(labels[s.display_state] || s.display_state || s.state,
      tone[s.display_state] || this.STATE_TONE[s.state] || "draft");
  },

  supplierQuoteAction(r, supplier) {
    if (supplier.display_state === "Quoted") {
      return `<button type="button" class="btn btn-sm btn-ghost" data-rfq-open-quotes="${this.esc(supplier.code)}">Quote</button>`;
    }
    if (!r.comparison?.can_quote || r.closed || !supplier.invited_at || supplier.display_state === "Declined") return "";
    const label = this.esc(`Record a supplier’s quote · ${supplier.name}`);
    return `<button type="button" class="btn btn-sm btn-ghost" aria-label="${label}" data-record-quote="${this.esc(supplier.code)}">Quote</button>`;
  },

  suppliersInsight(r) {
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
    if (!r.suppliers.length && !summary && !evidence) return "";
    const form = r.suppliers.length ? `<a href="/api/rfqs/${encodeURIComponent(r.id)}/quote-form" class="rfqQuoteForm">Download quote form (Excel)</a>` : "";
    const sent = r.sent_at ? `Sent ${this.activityDate(r.sent_at)}${r.confirmed_via === "autopilot" ? " by Autopilot" : ""} · RFQ PDF, Excel quote form and supplier portal link` : "";
    return `<details class="card-body rfq-invitation-details"><summary>Invitation details</summary>
      ${sent || form ? `<p>${[sent, form].filter(Boolean).join(" · ")}</p>` : ""}
      ${summary ? `<p>${UI.documentText(summary)}</p>` : ""}${evidence}</details>`;
  },

  activityDate(date) {
    return date ? this.esc(date.length === 10 ? UI.date(date) : UI.dateTime(date)) : "—";
  },

  activity(r) {
    const routes = [...new Set(r.lines.map((line) => line.reason).filter(Boolean))];
    const rounds = (r.negotiation?.rounds || []).flatMap((row) => {
      const who = this.supplierName(r, row.supplier);
      const round = `Round ${row.round}`;
      return [
        { action: `${row.final_round ? "Best and final offer requested" : "Counter-offer sent"} · ${round}`, at: row.sent_at, who },
        ...(row.responded_at || row.status === "expired" ? [
          { action: `${this.counterStatus(row.status)} · ${round}`, at: row.responded_at || row.reply_by, who },
        ] : []),
      ];
    });
    return [
      { action: "Created the RFQ", at: r.created_at, who: r.owner_name },
      ...routes.map((reason) => ({ action: `Buying route · ${reason}`, at: r.created_at, who: "System" })),
      ...(r.sent_at ? [{ action: "Sent the quotation request", at: r.sent_at,
        who: r.confirmed_via === "autopilot" ? "Autopilot" : "System" }] : []),
      ...(r.quotes || []).map((q) => ({ action: `Quote revision ${q.revision || 1} · ${this.cameBy(q)}`,
        who: this.supplierName(r, q.supplier_code), at: q.received_at || q.received_on, quote: q.quote_no })),
      ...rounds,
      ...(r.note ? [{ action: r.note, at: null, who: "Sourcing" }] : []),
    ];
  },

  activityTable(events) {
    const time = ({ at }) => at ? Date.parse(at) || 0 : Infinity;
    const rows = [...events].sort((a, b) => time(a) - time(b)).map(({ at, who, action, id, href, quote, reasons }) => {
      const link = href?.startsWith("#/") && id ? UI.documentNumber(id, { href }) : "";
      const source = quote ? ` <button type="button" class="btn btn-sm btn-ghost" data-preview-quote="${this.esc(quote)}">${this.esc(quote)}</button>` : "";
      return `<tr><td>${this.activityDate(at)}</td><td>${this.esc(who || "—")}</td>
        <td>${this.esc(action)}${link ? ` · ${link}` : ""}${source}
        ${(reasons || []).map((reason) => `<div class="cell-muted">${this.esc(reason)}</div>`).join("")}</td></tr>`;
    }).join("");
    return `<div class="suite-table-scroll"><table class="data-table" aria-label="Activity from first to last">
      <thead><tr><th scope="col">When</th><th scope="col">Who</th><th scope="col">What</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
  },

  async loadActivity(host, r) {
    const id = encodeURIComponent(r.id);
    const view = typeof WorkViews === "undefined" ? "" : WorkViews.active();
    const endpoint = `/api/records/rfq/${id}/activity`;
    const results = await Promise.allSettled([
      API.getJSON(`/api/activity/rfq/${id}?view=${encodeURIComponent(view || "")}`),
      API.getJSON(endpoint),
      API.getJSON(`/api/workspace/automatic/rfq/${id}`),
      DecisionTrail.read("rfq", r.id),
    ]);
    if (!host.isConnected) return;
    const [track, audit, automatic, decisionTrail] = results.map((result) => result.status === "fulfilled" ? result.value : null);
    const events = this.activity(r);
    for (const step of track?.events || []) {
      if (step.id === r.id && events.some((event) => (event.at && Date.parse(event.at) === Date.parse(step.at))
        && (event.action === step.action || event.action === "Created the RFQ" && step.action === "Created the quotation request"))) continue;
      events.push(step);
    }
    const addEvidence = (evidence) => {
      const match = events.find((event) => event.at && Date.parse(event.at) === Date.parse(evidence.at)
        && (!event.id || event.id === r.id));
      if (match) match.reasons = [...new Set([...(match.reasons || []), ...evidence.reasons])];
      else events.push(evidence);
    };
    const addAudit = (page) => {
      for (const row of page?.items || []) {
        if (["rfq.send", "rfq.create", "quote.enter", "quote.submit"].includes(row.action)) continue;
        const names = {
          "rfq.confirm": "Confirmed the quotation request", "rfq.remind": "Sent reminder", "rfq.award": "Awarded the quotation request",
          "rfq.extend": "Extended the closing date", "award.propose": "Proposed award",
          "award.approve": "Approved award", "award.reject": "Rejected award",
        };
        const action = names[row.action] || row.action.replace(/[._]/g, " ").replace(/^rfq /, "RFQ ");
        const facts = Object.fromEntries((row.changes || []).map(({ field, after }) => [field, after]));
        const detail = row.action === "rfq.remind" && facts.supplier
          ? `${facts.number == null ? "" : " " + facts.number} to ${this.supplierName(r, facts.supplier)}` : "";
        if (events.some((event) => event.action === action && Date.parse(event.at) === Date.parse(row.at))) continue;
        events.push({ at: row.at, who: row.actor, action: action + detail });
      }
    };
    addAudit(audit);
    for (const entry of automatic || []) {
      addEvidence({ at: entry.at, who: "Autopilot", action: "Applied automatic rules", reasons: [entry.reason] });
    }
    for (const step of decisionTrail?.steps || []) {
      addEvidence({ at: step.at, who: step.who, action: step.action, reasons: [step.checked, step.reason, step.rule].filter(Boolean) });
    }
    for (const decision of audit?.decisions || []) {
      const action = { "rfq.send": "Checked RFQ sending", "rfq.award": "Checked the award" }[decision.action] || "Checked the RFQ";
      addEvidence({ at: decision.at, who: "Autopilot", action,
        reasons: [decision.reason, ...(decision.checks || []).map(({ code, status }) =>
          `${code.replaceAll("_", " ")} · ${({ pass: "Pass", fail: "Fail", skip: "Skipped" })[status] || status}`)].filter(Boolean) });
    }
    let cursor = audit?.next_after_id;
    const draw = () => {
      host.innerHTML = this.activityTable(events) + (cursor ? '<div class="card-foot"><button type="button" class="btn btn-sm">Load more</button></div>' : "");
      this.wireSources(host, r);
      const more = host.querySelector(".card-foot button");
      if (more) more.onclick = async () => {
        more.disabled = true;
        try {
          const page = await API.getJSON(endpoint + "?after_id=" + cursor);
          if (!host.isConnected) return;
          addAudit(page);
          cursor = page.next_after_id;
          draw();
        } catch {
          more.textContent = "Retry loading activity";
          more.disabled = false;
        }
      };
    };
    draw();
  },

  // ---- the quotes, line by line (the API's offers), the rule that ranked them, and the award

  /** What the rule found, in one true sentence from the live comparison (the stored ranking note is not used here). */
  passWords(c) {
    const got = Number(c.counting);
    const of = Number(c.quotes_received);
    if (!got) return `no quote meets every must-have (${c.min_quotes} wanted)`;
    return `${got} of ${of} ${of === 1 ? "quote meets" : "quotes meet"} every must-have (${c.min_quotes} wanted)`;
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
    const c = r.comparison;
    if (!c.quotes_received) return UI.card({ body: UI.recordEmpty("A recommendation appears after quotes are received.") });
    const reasons = [...new Set(c.lines.flatMap((line) => {
      const recommendation = this.recommendationForLine(r, line);
      const [main, ...supporting] = recommendation.reasons;
      const label = c.lines.length > 1 ? `${line.name} · ${recommendation.title}` : recommendation.title;
      return [[label, main].filter(Boolean).join(" · "),
        ...(c.lines.length === 1 ? supporting.slice(0, 1) : []), line.split?.reason]
        .filter(Boolean).map((reason) => this.quoteWords(reason, r));
    }))];
    const risks = [...new Set([...this.comparisonSuppliers(r).values()].flatMap((supplier) =>
      supplier.lines.flatMap((entry) => this.offerRisks(r, entry).map((risk) => `${supplier.name} · ${risk}`))))];
    const rule = [c.rule && ruleName(c.rule), c.basis, "Split only when the saving exceeds extra freight"];
    return UI.card({ body: `<div class="rfq-why">
      <strong>${this.esc(this.passWords(c))}</strong>
      ${reasons.slice(0, 3).map((reason) => `<p>${this.esc(reason)}</p>`).join("")}
      ${this.selectionSummary(r)}
      <h3>Risks</h3>${risks.length ? `<ul>${risks.map((risk) => `<li>${this.esc(risk)}</li>`).join("")}</ul>` : "<p>No risks recorded.</p>"}
      <p class="cell-muted">Rule · ${this.esc(rule.filter(Boolean).join(" · "))}</p></div>` });
  },

  comparisonSuppliers(r) {
    const suppliers = new Map(r.suppliers.map((s) => [s.code, { ...s, lines: [] }]));
    for (const quote of r.comparison.suppliers) {
      suppliers.set(quote.code, { lines: [], ...suppliers.get(quote.code), ...quote });
    }
    for (const line of r.comparison.lines) {
      const facts = new Map((line.explanation?.offers || []).map((fact) => [fact.quote, fact]));
      for (const offer of line.offers) {
        const code = offer.supplier_code;
        if (!suppliers.has(code)) suppliers.set(code, { code, name: offer.supplier_name, lines: [] });
        const fact = facts.get(offer.quote_no);
        const checks = fact?.checks || (offer.flags || []).map((text) => ({ pass: false, text }));
        const risks = [...new Set([...(fact?.risks || []), ...(offer.questions || []), ...(fact?.dropped || []),
          offer.why_not, offer.qty_offered == null ? "" : "Partial quantity"].filter(Boolean))]
          .filter((risk) => !checks.some((check) => check.text === risk));
        suppliers.get(code).lines.push({ line, offer, fact, checks, risks });
      }
    }
    return suppliers;
  },

  scoreValue(score) {
    return score == null ? "—" : `${this.esc(formatQty(score))}/100`;
  },

  scoreHeading(label, description) {
    return `<th scope="col" class="rfq-score" title="${this.esc(description)}">${label}<br>score${UI.tooltip(description)}</th>`;
  },

  rankingRule(comparison) {
    const explanation = comparison.lines.find((line) => line.explanation)?.explanation;
    const weighted = explanation?.method === "weighted";
    const weights = explanation?.trial?.weights;
    const legend = weighted
      ? "Ranked on weighted score" + (weights ? ": " + [
        ["price", "price"], ["delivery", "delivery"], ["quality", "quality"], ["payment_terms", "payment terms"],
      ].map(([key, name]) => `${name} ${formatQty(weights[key])}`).join(", ") : "")
      : "Ranked on lowest total cost among qualifying quotes";
    return { weighted, legend };
  },

  offerRisks(r, { line, checks, risks }) {
    return [...checks.filter((check) => !check.pass).map((check) => check.text), ...risks]
      .map((risk) => this.quoteWords(r.comparison.lines.length > 1 ? `${line.name} · ${risk}` : risk, r));
  },

  comparisonLines(r) {
    const actions = r.comparison.can_quote ? '<button type="button" class="btn btn-sm" id="addQuoteBtn">Record a supplier’s quote</button>' : "";
    const suppliers = [...this.comparisonSuppliers(r).values()];
    if (!suppliers.length) return UI.card({ title: "Quotes", actions,
      body: UI.emptyState({ title: "No quotes received yet", compact: true }) });
    const dates = this.needByDates(r);
    const delivery = dates.length === 1 ? `Delivery <small>· need-by ${UI.date(dates[0])}</small>` : "Delivery vs need-by";
    const lines = r.comparison.lines;
    const { weighted, legend } = this.rankingRule(r.comparison);
    const vendorScore = this.scoreHeading("Vendor",
      "0 to 100 from the last 12 months of this supplier's orders: delivery 40%, price 40%, quality 20%");
    const weightedScore = weighted ? this.scoreHeading("Weighted",
      "0 to 100 using the selection rule's weights for price, delivery, quality and payment terms.") : "";
    const pending = lines.filter((line) => !line.awarded);
    const canPick = this.awardAvailable(r);
    const awarded = lines.map((line) => this.comparisonAwarded(r, line, lines.length > 1)).join("");
    const splits = pending.map((line) => {
      const group = this.matrixGroup(r, line, canPick);
      return group ? `<div>${this.esc(line.name)} ${group}</div>` : "";
    }).join("");
    return `${r.comparison.quotes_received ? "" : '<div class="card-body">No quotes received yet</div>'}<div data-rfq-table data-rfq-supplier-comparison>
      <div class="suite-table-scroll" tabindex="0" role="region" aria-label="Supplier comparison">
        <table class="data-table" aria-label="Quote comparison"><thead><tr>
          <th scope="col">Supplier</th><th scope="col" class="num">Total landed</th><th scope="col">Unit prices</th>
          <th scope="col">${delivery}</th><th scope="col">Payment</th>${vendorScore}${weightedScore}
          <th scope="col">Risk</th><th scope="col">Choose</th>
        </tr></thead>${suppliers.map((supplier) => this.comparisonSupplier(r, supplier, pending, canPick, weighted)).join("")}</table>
      </div><p class="rfq-ranking-rule cell-muted">${this.esc(legend)}</p></div>${splits || awarded || actions ? `<div class="card-foot rfq-quote-actions">${splits}${awarded}${actions}</div>` : ""}`;
  },

  comparisonSupplier(r, supplier, pending, canPick, weighted) {
    const { name, code, lines, quote_no: quote } = supplier;
    const first = lines[0];
    const rfqLines = r.comparison.lines;
    const multiple = rfqLines.length > 1;
    const hasPrices = lines.length > 0;
    const picks = pending.map((line) => lines.find((entry) => entry.line === line));
    const canChoose = canPick && picks.every((entry) => entry && this.offerChoice(entry.line, entry.offer).eligible);
    const best = lines.filter(({ line, offer }) => this.offerChoice(line, offer).best);
    const recommended = pending.length && canChoose ? picks.every(({ line, offer }) => this.offerChoice(line, offer).best)
      : best.length === r.comparison.lines.length && best.length > 0;
    const id = `rfq-offer-${this.offerSequence = (this.offerSequence || 0) + 1}`;
    const dates = lines.map(({ line, offer, fact }) => this.offerTiming(r, line, offer, fact));
    const delivery = dates.every((timing) => timing.offset != null)
      ? dates.reduce((worst, timing) => !worst || timing.offset > worst.offset ? timing : worst, null)
      : dates.length === 1 ? dates[0] : dates.length ? { text: "Per line" } : null;
    const score = lines.map(({ fact, offer }) => fact?.vendor_score ?? offer.vendor_score).find((value) => value != null);
    const weightedScores = weighted ? lines.filter(({ line, offer, fact }) =>
      line.explanation?.method === "weighted" && (offer.score ?? fact?.score) != null) : [];
    const weightedCell = weighted ? `<td class="rfq-score">${weightedScores.map(({ line, offer, fact }) =>
      `<div${multiple ? ` title="${this.esc(line.name)}"` : ""}>${multiple ? `<span class="sr-only">${this.esc(line.name)} </span>` : ""}${
        this.scoreValue(offer.score ?? fact?.score)}</div>`).join("") || "—"}</td>` : "";
    const risks = [...new Set(lines.flatMap((entry) => this.offerRisks(r, entry)))];
    const asked = supplier.asked_lines || r.comparison.asked?.[code];
    const skipped = r.comparison.lines.filter((line) => asked && !asked.includes(line.rfq_line_no));
    const missing = r.comparison.lines.filter((line) => !skipped.includes(line) && !lines.some((entry) => entry.line === line));
    if (hasPrices && missing.length) risks.unshift(`Missing prices for ${plural(missing.length, "requested item")}`);
    const initial = Boolean(recommended);
    const awarded = lines.some(({ line }) => line.awarded_parts?.some((part) => part.supplier_code === code));
    const payment = first?.fact?.payment || (supplier.payment_days == null ? "—" : plural(supplier.payment_days, "day"));
    const before = supplier.total_before_gst;
    const total = supplier.total_compared ?? before;
    const costs = total == null ? "—" : `<strong>${UI.money(total, true)}</strong>
      <div class="cell-muted">${this.freightWords(supplier)} · ${total === before ? "before GST" : "incl. GST"}</div>`;
    const price = ({ line, offer }) => `${this.esc(line.name)} · ${UI.money(offer.net_price, true)}`;
    const choose = canChoose ? `<input type="radio" value="${this.esc(code)}" aria-label="Choose ${this.esc(name)}"
      ${multiple ? 'name="rfq-supplier"' : `name="pick-${first.line.rfq_line_no}" data-needs-reason="${this.offerChoice(first.line, first.offer).reason}"`}${initial ? " checked" : ""}>` : "—";
    const row = `<tr data-rfq-offer data-supplier="${this.esc(code)}"${initial ? " data-rfq-recommended" : ""}>
      <th scope="row"><div class="rfq-supplier-cell"><button type="button" data-row-open aria-expanded="${initial}"
        aria-controls="${id}"><i class="ti ti-chevron-right" aria-hidden="true"></i>${this.esc(name)}</button>
        ${recommended ? UI.statusChip("Recommended", "approved") : best.length ? UI.statusChip("Recommended for some items", "info") : ""}
        ${awarded ? UI.statusChip("Awarded", "approved") : ""}</div></th>
      <td class="num">${costs}</td><td>${lines.map((entry) => `<div>${price(entry)}</div>`).join("") || "—"}</td>
      <td>${delivery ? `<span class="${delivery.offset > 0 ? "rfq-risk" : ""}">${this.esc(delivery.offset <= 0 ? "On time" : delivery.text)}</span>
        ${delivery.date ? `<small class="cell-muted">${UI.date(delivery.date)}</small>` : ""}` : "—"}</td>
      <td>${this.esc(payment)}</td><td class="rfq-score">${this.scoreValue(score)}</td>${weightedCell}
      <td>${risks.length ? UI.statusChip(plural(risks.length, "risk"), "held") : UI.statusChip("No risks")}</td>
      <td>${choose}</td>
    </tr>`;
    const facts = UI.facts([
      ["Unit prices", lines.map((entry) => `${price(entry)} × ${this.esc(UI.quantity(entry.offer.qty_offered ?? entry.line.qty, entry.line.uom))}`).join("<br>")],
      ["Total before GST", before == null ? "" : `${UI.money(before, true)} · ${this.freightWords(supplier)}`],
      ["GST", supplier.total_gst == null ? "" : UI.money(supplier.total_gst, true)],
      ["Total incl. GST", supplier.total_with_gst == null ? "" : UI.money(supplier.total_with_gst, true)],
      ["Payment terms", this.esc(payment)],
      ["Delivery", dates.map((timing, i) => `${lines.length > 1 ? this.esc(lines[i].line.name) + " · " : ""}${[
        timing.date && UI.date(timing.date), this.esc(timing.text),
      ].filter(Boolean).join(" · ")}`).join("<br>")],
      ["Delivery location", this.esc(r.delivery_location_name)],
      ["Vendor history", first?.fact ? this.esc(Why.vendor(first.fact).join(" · ")) : ""],
      ["Valid until", supplier.valid_until ? UI.date(supplier.valid_until) : ""],
    ]);
    const checks = [...new Set(lines.flatMap(({ checks }) => checks.filter((check) => check.pass)
      .map((check) => this.quoteWords(check.text, r))))];
    const explanation = lines.map(({ line, fact, offer }) => {
      const selected = best.some((entry) => entry.line === line);
      const reasons = selected ? line.explanation?.reasons || [line.why] : fact?.dropped?.length ? fact.dropped : [offer.why_not];
      return reasons.filter(Boolean).slice(0, 2).map((reason) => this.quoteWords(reason, r));
    }).flat();
    const itemChoices = multiple && canPick && hasPrices ? `<fieldset class="rfq-item-choices"><legend>Choose for each item</legend>
      ${rfqLines.map((line) => this.comparisonPick(line, lines.find((entry) => entry.line === line)?.offer, name)).join("")}</fieldset>` : "";
    return `<tbody>${row}<tr id="${id}" class="rfq-detail-row"${initial ? "" : " hidden"}><td colspan="${weighted ? 9 : 8}">
      <div class="rfq-supplier-detail">
        ${hasPrices ? `<div class="rfq-detail-grid"><div>${facts}${this.standardCostRow(lines)}</div><div>
          <h3>Checks and risks</h3>
          <ul class="u-plain-list">${checks.map((check) => `<li>${UI.statusChip("Pass", "approved")} ${this.esc(check)}</li>`).join("")}
            ${risks.map((risk) => `<li>${UI.statusChip("Risk", "held")} ${this.esc(risk)}</li>`).join("")}</ul>
          <h3>Why this supplier</h3>${explanation.length ? [...new Set(explanation)].map((reason) => `<p>${this.esc(reason)}</p>`).join("")
            : '<p class="cell-muted">No recommendation for this supplier.</p>'}
          ${itemChoices}${lines.map((entry) => this.comparisonLineDetail(r, entry)).join("")}</div></div>` : ""}
        ${skipped.length ? `<p class="cell-muted">Not asked · ${this.esc(skipped.map((line) => line.name).join(", "))}</p>` : ""}
        ${quote ? `<button type="button" class="btn btn-ghost btn-sm" data-preview-quote="${this.esc(quote)}">${this.esc(quote)}</button>
          ${r.comparison.suppliers.length > 1 ? `<button type="button" class="btn btn-ghost btn-sm" data-compare-document="${this.esc(quote)}">Compare documents</button>` : ""}`
          : this.supplierQuoteAction(r, supplier)}
      </div></td></tr></tbody>`;
  },

  comparisonItem(line) {
    return `<strong>${this.esc(line.name)}</strong> · ${this.esc(UI.quantity(line.qty, line.uom))}`;
  },

  offerTiming(r, line, offer, fact) {
    const date = this.offerDeliveryDate(r, offer);
    const timing = Why.deliverySummary(fact?.delivery, offer.delivery_days);
    if (timing.offset != null || !date || !line.need_by) return { ...timing, date };
    const offset = Math.round((Date.parse(date) - Date.parse(line.need_by)) / 86400000);
    return { date, offset, text: offset === 0 ? "On need-by" : `${plural(Math.abs(offset), "day")} ${offset > 0 ? "late" : "early"}` };
  },

  comparisonCost(paise) {
    const absolute = paise < 0n ? -paise : paise;
    return `${paise < 0n ? "-" : ""}${absolute / 100n}.${String(absolute % 100n).padStart(2, "0")}`;
  },

  offerChoice(line, offer) {
    const allocation = line.supplier_allocation;
    const allocated = allocation?.status === "ready" && allocation.parts.length === 1
      && allocation.parts[0].supplier_code === offer.supplier_code;
    const best = allocated || offer.supplier_code === line.recommended;
    const eligible = offer.counts !== false && offer.qty_offered == null
      && !offer.flags?.some((flag) => flag.startsWith("expired")) && (!allocation || allocated);
    return { best, eligible, reason: !allocated && (!best || offer.supplier_code !== line.cheapest) };
  },

  comparisonPick(line, offer, name) {
    const choice = offer && !line.awarded ? this.offerChoice(line, offer) : null;
    const label = this.esc(`Choose ${name} for ${line.name}`);
    return `<label class="rfq-price"><input type="radio" name="pick-${line.rfq_line_no}" value="${this.esc(offer?.supplier_code)}"
      aria-label="${label}" data-needs-reason="${choice?.reason ?? false}"${choice?.best && choice.eligible ? " checked" : ""}${choice?.eligible ? "" : " disabled"}>
      <span>${this.esc(line.name)}</span><span>${offer?.net_price == null ? "—" : UI.money(offer.net_price, true)}</span></label>`;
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

  comparisonLineDetail(r, { line, offer }) {
    return `<section class="rfq-supplier-line">${this.comparisonPriceHistory(r, line, offer)}</section>`;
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

  awardAvailable(r) {
    return r.comparison.can_award && !this.roundPending(r) && !r.award_waiting
      && r.award_decision?.status !== "waiting" && r.comparison.lines.some((line) => !line.awarded);
  },



  freightWords(quote) {
    if (!quote) return "—";
    const freight = /^0(?:\.0+)?$/.test(quote.freight) ? "Freight included" : `Freight ${UI.money(quote.freight, true)}`;
    return /^0(?:\.0+)?$/.test(quote.packing_forwarding) ? freight : `${freight} · packing ${UI.money(quote.packing_forwarding, true)}`;
  },



  matrixGroup(r, line, canPick) {
    const allocation = line.supplier_allocation;
    if (allocation?.status === "stop") return '<div class="rfq-compare-risk">Supplier shares need review.</div>';
    const split = allocation?.parts.length > 1 ? { parts: allocation.parts, worthwhile: true } : line.split;
    if (!split) return "";
    const parts = split.parts.map(({ supplier_code, qty }) => [supplier_code, qty]);
    const names = parts.map(([code, qty]) => `${this.supplierName(r, code)} ${UI.quantity(qty, line.uom)}`).join(" + ");
    return `<label class="rfq-price rfq-split">
      ${canPick ? `<input type="radio" name="pick-${line.rfq_line_no}" value="__split__"
        aria-label="${this.esc(`Split suppliers for ${line.name}`)}" data-parts="${this.esc(JSON.stringify(parts))}"
        data-needs-reason="${!split.worthwhile}"${split.worthwhile ? " checked" : ""}>` : ""}
      <span>${allocation ? "Supplier shares" : "Split"} · ${this.esc(names)}</span>
      ${split.worthwhile ? '<span class="rec-chip">Recommended</span>' : ""}</label>`;
  },

  awardBar(r) {
    if (this.roundPending(r)) return UI.recordEmpty("Award opens when all counter-offers have a reply or the round expires.");
    if (!this.awardAvailable(r)) return "";
    return `<section class="card rfq-award-bar" aria-label="Award">
      <div><strong data-award-selection></strong><div class="cell-muted" data-award-guidance></div>
        <div class="field-error" id="awardNote" role="status"></div></div>
      <label class="field" hidden>Award reason<textarea id="awardReason" rows="2"></textarea></label>
      ${r.kind === "period" ? '<label class="u-row"><input type="checkbox" id="regretNotes" checked> Send regret notes</label>' : ""}
      <button type="button" class="btn btn-primary" id="awardBtn" hidden>${r.kind === "period" ? "Propose award" : "Award"}</button>
    </section>`;
  },

  awardWaitingBar(r) {
    const w = r.award_waiting;
    const done = this.awardDone?.id === r.id ? this.awardDone.words : "";
    if (!w) return done ? `<p class="note-line" id="awardDecidedNote" role="status">${this.esc(done)}</p>` : "";
    if (!w.can_decide) return `<section class="card rfq-banner" aria-label="Award status">
      <strong id="rfqAwardWaiting">Award waiting for ${this.esc(w.waiting_for)} since ${this.esc(w.since_words)}</strong>
      ${w.suppliers ? `<span>· ${this.esc(w.suppliers)}</span>` : ""}
      ${w.can_withdraw ? '<button type="button" class="btn btn-sm" id="rfqAwardWithdraw">Withdraw</button>' : ""}
      <div id="rfqWithdrawNote" class="field-error" role="status"></div></section>`;
    const rows = w.lines.map((line) => {
      const comparison = r.comparison.lines.find((entry) => entry.rfq_line_no === line.line_no);
      const picked = line.picked.map((part) => {
        const offer = comparison?.offers.find((entry) => entry.supplier_code === part.supplier_code);
        const details = [
          UI.quantity(part.qty, line.uom),
          offer ? `${UI.money(offer.net_price, true)} per unit` : "",
          offer?.delivery_date ? `Delivers ${UI.date(offer.delivery_date)}` : "",
        ];
        return `<div>${this.esc(part.supplier_name)} <span class="cell-muted">${this.esc(details.filter(Boolean).join(" · "))}</span></div>`;
      }).join("");
      return `<tr><td>${this.esc(line.name)}</td><td>${picked}</td><td class="num">${UI.money(line.value, true)}</td></tr>`;
    }).join("");
    const value = w.value == null ? "" : UI.money(w.value, true);
    const body = `<div class="rfq-decision-grid"><div>
      <h3>What you are asked to decide</h3>
      <p>The buyer asks to award with fewer qualifying quotes than required.</p>
      <p class="cell-muted">Buyer’s reason · ${this.esc([w.proposed_by, w.since_words].filter(Boolean).join(" · "))}</p>
      <blockquote>${this.esc(w.reason || "No reason recorded.")}</blockquote>
      <p><strong>If you approve</strong> · ${r.kind === "period" ? "The award moves to the period award approval."
        : "The selected suppliers are awarded and purchasing creates the orders. Each order follows its own approval rules."}</p>
      <p><strong>If you reject</strong> · The RFQ returns to the buyer for a new selection.</p>
      </div><div>${this.awardChecks(r, w)}
        ${DecisionsView.lineTable([{ label: "Line" }, { label: "Proposed award" }, { label: "Item value", num: true }], rows)}
        ${value ? `<p><strong>${value}</strong> · items before GST and charges</p>` : ""}</div></div>
      ${w.stale ? `<p class="u-danger">This selection is out of date. ${this.esc(w.stale)}.</p>` : ""}
      ${w.others ? `<p class="cell-muted">${this.esc(plural(w.others, "more award"))} waiting after this one.</p>` : ""}`;
    return `<section id="rfqAwardDecision">${UI.card({ title: "Award with too few qualifying quotes",
      body, foot: DecisionsView.proposalBar("Approve award") })}</section>`;
  },

  awardChecks(r, award) {
    const comparison = r.comparison;
    const selected = comparison.lines.filter((line) => award.lines.some((part) => part.line_no === line.rfq_line_no));
    const counts = [...new Set(selected.map((line) => line.qualifying))];
    const needed = comparison.min_quotes;
    const countWords = (n) => `${plural(n, "qualifying quote")} · ${needed} required`;
    const countChecks = counts.length === 1 ? [countWords(counts[0])]
      : selected.map((line) => `${line.name} · ${countWords(line.qualifying)}`);
    const prices = selected.flatMap((line) => {
      const choice = award.lines.find((part) => part.line_no === line.rfq_line_no);
      return choice.picked.flatMap((part) => {
        const offer = line.offers.find((entry) => entry.supplier_code === part.supplier_code);
        if (!offer || offer.last_price == null) return [];
        const quoted = DashKit.paise(offer.net_price);
        const lastPaid = DashKit.paise(offer.last_price);
        const above = quoted != null && lastPaid != null && quoted > lastPaid;
        const text = `${line.name} · ${part.supplier_name} ${UI.money(offer.net_price, true)} vs ${UI.money(offer.last_price, true)} last paid per unit`;
        return [`<li${above ? ' class="rfq-compare-risk"' : ""}>${this.esc(text)}</li>`];
      });
    });
    const budget = {
      over: "The request’s recorded budget check was over budget.",
      warn: "The request’s recorded budget check was near the limit.",
      ok: "The request’s recorded budget check was within budget.",
    }[award.request_budget_status];
    return `<h3>Checks</h3><ul class="u-list">
      <li>${comparison.quotes_received} of ${comparison.invited} invited suppliers quoted</li>
      ${countChecks.map((check) => `<li>${this.esc(check)}</li>`).join("")}
      ${prices.join("")}
      ${award.approved_request_value != null ? `<li>Approved request estimate · ${UI.money(award.approved_request_value, true)} before GST</li>` : ""}
      ${budget ? `<li${award.request_budget_status === "ok" ? "" : ' class="rfq-compare-risk"'}>${budget}</li>` : ""}
    </ul>`;
  },

  /** A period award waits for the po band's person: shown with what the decision covers and who decides it. */
  awardPanel(r) {
    const d = r.award_decision;
    if (!d) return "";
    const tax = Number(d.igst) ? `IGST ${UI.money(d.igst, true)}` : `CGST ${UI.money(d.cgst, true)} + SGST ${UI.money(d.sgst, true)}`;
    const approver = this.awardApprover(d);
    const said = { waiting: `Waiting for ${approver || "the Manager"}`, approved: "Approved", rejected: "Rejected", withdrawn: "Withdrawn by the buyer", stale: "Stale: the buyer selects again" }[d.status] || d.status;
    const tone = { waiting: "waiting", approved: "approved", rejected: "rejected", withdrawn: "draft", stale: "draft" }[d.status] || "draft";
    const letters = (d.letters || []).map((l) => `${this.esc(l.kind === "award" ? "Award letter" : "Regret note")} to ${this.esc(this.supplierName(r, l.supplier_code))}`).join(" · ");
    const contracts = (d.contracts || []).map((c) => `<a href="#/contracts/${this.esc(c)}">${this.esc(c)}</a>`).join(", ");
    const facts = [
      ["Approval rule", this.esc(ruleName(d.rule))],
      ["Award note", d.note ? `${this.esc(this.quoteWords(d.note, r))}${d.note_source === "ai" ? ' <span class="cell-muted">(reworded by the assistant from the figures)</span>' : ""}` : ""],
      ["Decision note", d.decision_note ? this.esc(this.quoteWords(d.decision_note, r)) : ""],
      ["Letters", letters],
      ["Draft rate contract", contracts ? `${contracts} (the supplier accepts it, then a second person activates it)` : ""],
    ].filter(([, value]) => value);
    const details = (facts.length ? UI.facts(facts) : "") + this.awardRecommendation(r);
    const proposer = d.proposed_by && !/^(?:user:)?\d+$/.test(d.proposed_by) ? d.proposed_by : "a buyer";
    const body = `<p class="u-mb-2">${UI.money(d.value_taxable, true)} before GST · ${tax} ·
      <strong>${UI.money(d.value_total, true)}</strong> with GST · proposed by ${this.esc(proposer)}</p>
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
    const prospects = Auth.can("rfq.create") ? (r.prospects_to_invite || []) : [];
    const choices = new Map((r.can_edit_invitees ? r.invitation_options || [] : []).map((s) => [s.code, s]));
    for (const prospect of prospects) choices.set(prospect.code, { ...prospect, prospect: true });
    for (const supplier of r.suppliers) choices.delete(supplier.code);
    if (!choices.size) return "";
    return `<div><label for="prospectPick">Add a supplier</label>
      <div class="rfq-inline-controls"><select id="prospectPick">${[...choices.values()].map((s) =>
        `<option value="${this.esc(s.code)}"${s.prospect ? ' data-prospect' : ""}>${this.esc(s.name || s.code)}${s.prospect && !s.checked ? " · Identity check due" : ""}</option>`).join("")}</select>
        <button type="button" class="btn btn-sm" id="prospectInvite">Invite</button></div>
      <p class="note-line" id="prospectNote" role="status"></p></div>`;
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
    if (!r.due_date) return "";
    const deadline = `<strong>${UI.quoteDeadline(r.quote_cutoff_at, r.due_date)}</strong>`;
    if (r.status !== "sent" || !Auth.can("rfq.send")) return `<div>${deadline}</div>`;
    return `<details class="rfq-deadline"><summary>${deadline} · <span>Change date</span></summary>
      <div class="rfq-inline-controls">
        <label>New closing date<input type="date" id="extendDate" name="extendDate" required></label>
        <label>Reason<input type="text" id="extendReason" required></label>
        <button type="button" class="btn btn-primary btn-sm" id="extendBtn">Confirm</button>
      </div><p class="note-line" id="extendNote" role="status"></p></details>`;
  },


  quoteForm(r) {
    const c = r.comparison;
    if (!c || !c.can_quote) return "";
    const lineRules = new Map((r.lines || []).map((line) => [line.line_no, line]));
    const input = "background:var(--surface-sunken);border:1px solid var(--border);color:var(--text-primary);border-radius:6px;padding:6px 8px;font-size:12.5px;";
    return `<div id="quoteForm" style="display:none;margin-bottom:12px;">
      ${UI.card({
        title: "Enter quote",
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
          <thead><tr>${this.th("item", "Item")}${this.th("price", "Price")}<th>Offered quantity</th><th>Discount %</th><th>GST %</th><th>Estimated delivery date</th></tr></thead>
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
    if (Object.hasOwn(offer, "delivery_date")) return offer.delivery_date || "";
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
      const source = document.getElementById("rfqQuoteSource");
      if (!source) return;
      UI.showTabOf(source);
      QuoteSources.open(source, entries, request, opener, compare);
      if (entries.length === 1 && entries[0].id) {
        const trail = document.createElement("div");
        source.append(trail);
        void DecisionTrail.mount(trail, { type: entries[0].draft ? "quote_draft" : "quote", id: entries[0].id });
      }
      source.scrollIntoView({ block: "start" });
    };
    host.querySelectorAll("[data-compare-document], [data-preview-quote], [data-preview-draft]").forEach((button) => {
      button.addEventListener("click", () => {
        if (button.dataset.compareDocument) {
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
    root.addEventListener("click", (event) => {
      const row = event.target.closest("[data-rfq-offer]");
      if (!row || !event.target.closest("[data-row-open]") && event.target.closest("a, button, input, label")) return;
      const button = row.querySelector("[data-row-open]");
      const detail = row.nextElementSibling;
      detail.hidden = !detail.hidden;
      button.setAttribute("aria-expanded", String(!detail.hidden));
    });
  },

  notify(r, outcome, destination, detail = "") {
    UI.actionToast({ outcome, number: r.id, detail, next: { message: destination },
      href: `#/rfqs/${encodeURIComponent(r.id)}` });
  },

  wireSupplierActions(root, r, refresh) {
    const base = `/api/rfqs/${encodeURIComponent(r.id)}`;
    root.querySelectorAll("[data-remind]").forEach((button) => this.wireReminder(button, r, refresh));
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
      const panel = root.querySelector("#rfqInvitees");
      panel.hidden = false;
      panel.innerHTML = UI.card({ title: "Edit suppliers", body: `<form class="form-grid">
        ${[...options.values()].map((s) => `<label class="u-row"><input type="checkbox" name="supplier"
          value="${this.esc(s.code)}"${current.has(s.code) ? " checked" : ""}> ${this.esc(s.name)}</label>`).join("")}
        <p class="field-error" role="alert" data-error></p>
        <div class="btn-row"><button class="btn" type="button" data-cancel>Cancel</button>
          <button class="btn btn-primary" type="submit">Save suppliers</button></div></form>` });
      const form = panel.querySelector("form");
      form.querySelector("[data-cancel]").onclick = () => { panel.hidden = true; button.focus(); };
      form.querySelector("input, button").focus();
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
    if (tabs) tabs.addEventListener("click", (e) => { const b = e.target.closest("button[data-tab]"); if (b) this.tabOf = { hash: window.location.hash, key: b.dataset.tab }; });

    const validity = document.querySelector('[name="qValid"]');
    if (validity) {
      validity.required = false;
      if (validity.value === "—") validity.value = "";
    }
    const page = document.getElementById("appContent");
    this.wireSupplierActions(page, r, rerender);
    this.wireNegotiation(page, r, rerender);
    on("extendBtn", async ({ currentTarget: button }) => {
      const date = document.getElementById("extendDate");
      if (!date.reportValidity()) return;
      const field = document.getElementById("extendReason");
      const reason = field.value.trim();
      UI.fieldError(field, reason ? "" : "Enter a reason for changing the closing date.");
      if (!reason) { field.focus(); return; }
      const res = await this.send(button, `/api/rfqs/${encodeURIComponent(r.id)}/extend`,
        { due_date: date.value, reason }, "extendNote", "The closing date was not moved.");
      if (res.ok) { this.notify(r, "closing date extended", "Invited suppliers notified"); return rerender(); }
    });

    const openQuotes = () => {
      const tab = tabs?.querySelector('button[data-tab="quotes"]');
      tab?.click();
      tabs?.scrollIntoView({ behavior: "smooth", block: "start" });
    };
    page.querySelectorAll("[data-rfq-open-quotes]").forEach((button) => button.addEventListener("click", () => {
      openQuotes();
      const row = [...page.querySelectorAll("[data-rfq-offer]")].find((entry) => entry.dataset.supplier === button.dataset.rfqOpenQuotes);
      const expand = row?.querySelector("[data-row-open]");
      if (expand?.getAttribute("aria-expanded") === "false") expand.click();
      expand?.focus();
    }));
    page.querySelectorAll("[data-rfq-more]").forEach((button) => button.addEventListener("click", () => {
      button.closest("details").open = false;
      const panel = page.querySelector(`[data-rfq-${button.dataset.rfqMore}]`);
      if (!panel) return;
      panel.hidden = false;
      panel.scrollIntoView({ block: "start" });
      if (button.dataset.rfqMore === "negotiation" && r.negotiation?.can_send) panel.querySelector("#openNegotiation")?.click();
      else panel.querySelector("button")?.focus({ preventScroll: true });
    }));
    page.querySelectorAll("[data-rfq-close-panel]").forEach((button) => button.addEventListener("click", () => {
      button.closest("[data-rfq-trial], [data-rfq-negotiation]").hidden = true;
      page.querySelector(".rfq-more > summary")?.focus();
    }));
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

    on("rfqOpenLetter", () => {
      const preview = page.querySelector(".rfqPreview");
      if (preview) { UI.showTabOf(preview); preview.click(); }
    });
    on("rfqAwardWithdraw", async ({ currentTarget: button }) => {
      if (!await UI.confirmAction({ title: `Withdraw the award of ${r.id}?`,
        message: "The RFQ returns to Quotes for a new selection." }) || !button.isConnected) return;
      const res = await this.send(button, `/api/rfqs/${encodeURIComponent(r.id)}/award/withdraw`, {},
        "rfqWithdrawNote", "The award was not withdrawn.");
      if (res.ok && button.isConnected) {
        this.notify(r, "award withdrawn", "Returns to Quotes for a new selection");
        await rerender();
      }
    });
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
        if (waiting.isConnected) await rerender();
      }, { dialog: true });
    }
    document.querySelectorAll(".rfqPreview").forEach((a) => a.addEventListener("click", (e) => {
      e.preventDefault();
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
    on("awardApprove", async ({ currentTarget: button }) => {
      if (await UI.confirmAction({ title: `Approve the award of ${r.id}?` }) && button.isConnected) {
        const note = document.getElementById("awardDecisionNote");
        await decide("approve", { note: note?.value || "" });
      }
    });
    for (const [verb, field] of [["Reject", "awardDecisionNote"], ["Withdraw", "awardWithdrawReason"]]) {
      on(`award${verb}`, async ({ currentTarget: button }) => {
        const input = document.getElementById(field);
        const reason = input?.value.trim();
        if (!reason) { say("awardDecisionMsg", `Enter a reason to ${verb.toLowerCase()} the award.`); input?.focus(); return; }
        if (await UI.confirmAction({ title: `${verb} the award of ${r.id}?`, message: reason, danger: verb === "Reject" })
            && button.isConnected) await decide(verb.toLowerCase(), { reason });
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

    on("prospectInvite", async ({ currentTarget: button }) => {
      const pick = document.getElementById("prospectPick");
      if (!pick?.value) return;
      const prospect = pick.selectedOptions[0].hasAttribute("data-prospect");
      const action = prospect ? "prospects" : "invitees";
      const body = prospect ? { supplier_code: pick.value } : { suppliers: [...r.suppliers.map((s) => s.code), pick.value] };
      const res = await this.send(button, `/api/rfqs/${encodeURIComponent(r.id)}/${action}`, body,
        "prospectNote", "The supplier was not invited.");
      if (res.ok) {
        this.notify(r, "supplier invited", r.status === "sent" ? "Awaiting supplier reply" : "Ready for buyer to send");
        return rerender();
      }
    });
  },
};
const rfqComparisonReady = import("./rfq-compare.js").then(({ install }) => install(RfqsView));
