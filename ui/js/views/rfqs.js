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
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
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

  async render(container, params) {
    if (params && params.id) return this.renderDetail(container, params.id);
    return this.renderList(container);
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
      emptyText: "A request for quotation waits here until a buyer confirms sending it to the suppliers.",
    },
    open: {
      label: "Awaiting quotes", rows: (r) => r.status === "sent",
      emptyTitle: "Nothing is waiting for quotes",
      emptyText: "Every request sent to the suppliers has its quotations in, or has moved on to an award.",
    },
    award: {
      label: "Award waiting", rows: (r) => r.status === "award_proposed",
      emptyTitle: "No award is waiting for approval",
      emptyText: "When the buyer selects suppliers, the award is shown here for the person who decides it.",
    },
    awarded: {
      label: "Awarded", rows: (r) => r.status === "awarded",
      emptyTitle: "Nothing is awarded yet",
      emptyText: "A request moves here once the buyer has selected its suppliers.",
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

  async renderList(container) {
    const canCreate = Auth.can("rfq.create");
    // sending several at once sits above the rows it acts on and appears once a row is ticked
    const canSend = Auth.can("rfq.send");
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>RFQs &amp; Quotations</h1>
        </div>
        <div class="page-actions">
          ${canCreate ? `<button type="button" class="btn btn-primary" id="newPeriodRfq"><i class="ti ti-calendar-plus" aria-hidden="true"></i>New period request</button>` : ""}
        </div>
      </div>
      <div id="periodForm"></div>
      <div id="confirmNote" class="note-line" role="status"></div>
      <div class="tabs" id="rfqTabs" role="tablist" aria-label="Quotation views"></div>
      <div class="table-wrap" id="tableWrap">${UI.loadingState(3, "Loading the quotations…")}</div>
      ${canSend ? `<div class="filter-bar" id="sendBar" role="group" aria-label="Send several at once" hidden>
        <button type="button" class="btn btn-sm" id="confirmSelected" disabled><i class="ti ti-send" aria-hidden="true"></i>Confirm and send selected</button>
        <span class="cell-muted" id="sendPickNote" role="status"></span>
      </div>` : ""}
    `;
    const periodButton = document.getElementById("newPeriodRfq");
    if (periodButton) periodButton.addEventListener("click", () => this.periodForm());
    await this.loadRows();
  },

  /** Re-read the register and redraw the views; used on entry and after a send, keeping the search box and Export in place. */
  async loadRows() {
    try {
      const rows = await API.listRfqs();
      if (!document.getElementById("tableWrap")) return; // the person has already gone to another page
      this.rows = rows;
      this.drawRows();
    } catch (error) {
      const gone = document.getElementById("tableWrap");
      if (gone) gone.innerHTML = error && error.status === 403 ? UI.noAccess({ what: "quotations", error }) : UI.errorState({ title: "The quotations could not load", text: "Reload the page to try again." });
    }
  },

  drawRows() {
    const wrap = document.getElementById("tableWrap");
    const tabs = document.getElementById("rfqTabs");
    const rows = this.rows || [];
    if (!wrap) return;
    const counts = Object.fromEntries(Object.entries(this.VIEWS).map(([key, view]) => [key, rows.filter(view.rows).length]));
    if (!this.view || (this.view !== "all" && !counts[this.view])) {
      const saved = this.savedView();
      this.view = (saved && (saved === "all" || counts[saved]))
        || Object.keys(this.VIEWS).find((key) => key !== "all" && counts[key]) || "all";
    }
    if (tabs) {
      tabs.innerHTML = Object.entries(this.VIEWS)
        .filter(([key]) => key === "all" || counts[key] || key === this.view)
        .map(([key, view]) => `<button type="button" class="tab${key === this.view ? " active" : ""}" role="tab" aria-selected="${key === this.view}" data-s="${key}">${view.label}<span class="count">${counts[key]}</span></button>`).join("");
      tabs.querySelectorAll(".tab").forEach((el) => el.addEventListener("click", () => {
        this.view = el.dataset.s;
        this.rememberView(this.view);
        this.drawRows();
      }));
    }
    const view = this.VIEWS[this.view];
    const shown = rows.filter(view.rows);
    if (!shown.length) {
      wrap.innerHTML = `<div class="card">${rows.length
        ? UI.emptyState({ title: view.emptyTitle || "Nothing in this list", text: view.emptyText || "Try another tab above.", compact: true })
        : UI.emptyState({
            title: "No quotations yet",
            text: "When an approved request has items with no contract price, a request for quotation is made here.",
            next: "open the approved requests",
            icon: "ti-file-search",
            actions: `<a class="btn" href="#/requisitions">Approved requests</a>`,
          })}</div>`;
      this.wireBulkSend(wrap);
      return;
    }
    const canSend = Auth.can("rfq.send");
    wrap.innerHTML = `
      <table class="data-table">
        <thead><tr>
          <th><span class="sr-only">Select to send</span></th>
          ${this.th("rfq", "Request")}
          ${this.th("asks_for", "Asks for")}
          ${this.th("supplier", "Suppliers")}
          ${this.th("reply_by", "Replies by")}
          ${this.th("quotes", "Quotes")}
          ${this.th("status", "Status")}
        </tr></thead>
        <tbody>${shown.map((r) => this.listRow(r, canSend)).join("")}</tbody>
      </table>
      ${rows.length === 500 ? `<div class="card-foot cell-muted">First 500 records</div>` : ""}`;
    wrap.querySelectorAll("tr[data-id]").forEach((tr) => {
      const open = () => { window.location.hash = `#/rfqs/${tr.dataset.id}`; };
      tr.addEventListener("click", (e) => {
        if (e.target.closest("a, input")) return;
        open();
      });
      tr.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
    });
    this.wireBulkSend(wrap);
    UI.enhanceTables(wrap);
  },

  /** One row: the request, what it asks for, the suppliers and replies, and who it waits for. */
  listRow(r, canSend) {
    const waits = this.waitsFor(r);
    return `<tr data-id="${this.esc(r.id)}" tabindex="0" aria-label="Open ${this.esc(r.id)}">
      <td>${canSend ? (r.waiting_to_send ? `<input type="checkbox" class="sendPick" value="${this.esc(r.id)}" aria-label="Select ${this.esc(r.id)} to send">` : "") : `<span class="cell-muted">—</span>`}</td>
      <td><a class="doc-no" href="#/rfqs/${this.esc(r.id)}">${this.esc(r.id)}</a>
        <div class="cell-muted">${this.esc(r.title)}</div></td>
      <td class="cell-muted">${r.kind === "period" ? "A period's prices" : "A request's lines"}</td>
      <td class="cell-muted">${plural(r.vendor_count, "supplier")}</td>
      <td class="cell-muted">${UI.date(r.due_date)}</td>
      <td class="cell-muted">${this.esc(r.quote_count)} quotes · ${this.esc(r.vendor_count)} invited</td>
      <td>${statusBadge(r.status)}${waits ? `<div class="cell-muted">${waits}</div>` : ""}</td>
    </tr>`;
  },

  /** Who the request waits for, in words: the buyer, the suppliers asked, or the person deciding an award. */
  waitsFor(r) {
    if (r.waiting_to_send) return "waiting for a buyer to confirm sending";
    const status = String(r.status || "").toLowerCase();
    if (status === "draft") return "waiting for a buyer to invite the suppliers";
    if (status === "sent") {
      const still = Number(r.vendor_count) - Number(r.quote_count);
      // the count of suppliers asked includes any that declined, so only the fully answered case can be stated as fact
      return still > 0 ? "waiting for supplier replies" : "quotes in from every supplier asked";
    }
    if (status === "award_proposed") return "waiting for the award's approver";
    if (status === "awarded") return "the order is made from the chosen quotations";
    return "";
  },

  /** Several requests go out in one go: each is confirmed on its own and what is refused is named. */
  wireBulkSend(wrap) {
    const button = document.getElementById("confirmSelected");
    const bar = document.getElementById("sendBar");
    if (!button || !bar) return;
    const picked = () => [...wrap.querySelectorAll(".sendPick:checked")].map((el) => el.value);
    const note = document.getElementById("sendPickNote");
    const refresh = () => {
      const n = picked().length;
      bar.hidden = n === 0; // the bulk action appears once a row is ticked
      button.disabled = n === 0;
      button.classList.toggle("btn-primary", n > 0);
      if (note) note.textContent = n ? `${plural(n, "request")} will be sent to their suppliers once you confirm.` : "Tick the requests to send; each goes out with the letter shown on its page.";
      // one primary action on the page: while rows are selected, sending them is it
      const create = document.getElementById("newPeriodRfq");
      if (create) create.classList.toggle("btn-primary", n === 0);
    };
    wrap.querySelectorAll(".sendPick").forEach((el) => el.addEventListener("change", refresh));
    refresh();
    // the bar now sits in the page shell, which outlives a redraw: wire its click once, not once per redraw
    if (bar.dataset.wired) return;
    bar.dataset.wired = "1";
    button.addEventListener("click", () => {
      const n = picked().length;
      if (!n) return;
      UI.confirmInline(button, {
        question: `Send ${plural(n, "request")} to their suppliers?`,
        onYes: () => sendPicked(),
      });
    });
    const sendPicked = async () => {
      const chosen = picked();
      if (!chosen.length) return;
      const box = document.getElementById("confirmNote");
      button.disabled = true;
      try {
        const res = await API.postJSON("/api/rfqs/confirm-send", { rfqs: chosen });
        if (!res.ok) { if (box) box.textContent = this.failWords(res, "Nothing was sent."); return; }
        const refused = res.data.results.filter((x) => x.status !== "sent");
        await this.loadRows();
        const after = document.getElementById("confirmNote");
        if (after) {
          if (refused.length) after.textContent = refused.map((x) => `${x.rfq_no}: ${x.reason}`).join("; ");
          else if (chosen.length === 1) UIFlow.next("rfq", chosen[0], after);
          else after.textContent = `${plural(chosen.length, "request")} sent to their suppliers.`;
        }
      } catch {
        if (box) box.textContent = "The quotations could not be sent. Check the connection and try again.";
      } finally {
        button.disabled = false;
      }
    };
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
    const items = form.items.map((i) => `<option value="${this.esc(i.code)}">${this.esc(i.name)} (${this.esc(i.code)}, ${this.esc(i.uom)})</option>`).join("");
    const line = () => `<tr class="pLine"><td><select class="pItem" aria-label="Item">${items}</select></td>
      <td class="num"><input type="number" min="0" step="0.001" class="pQty u-w-input-sm" aria-label="Quantity"></td>
      <td><button type="button" class="btn btn-sm pSuggest">Suggest</button></td><td class="cell-muted pWords" role="status"></td></tr>`;
    box.innerHTML = `<div class="u-mb-3">${UI.card({
      title: "New Period Request",
      body: `
        <div class="form-grid u-mb-3">
          <label>Location<select id="pLocation">${form.locations.map((l) => `<option value="${this.esc(l.code)}">${this.esc(l.name)}</option>`).join("")}</select></label>
          <label>From<input type="date" id="pFrom"></label>
          <label>To<input type="date" id="pTo"></label>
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
    const wireLine = (tr) => tr.querySelector(".pSuggest").addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      const words = tr.querySelector(".pWords");
      const q = new URLSearchParams({ item_code: tr.querySelector(".pItem").value, location_code: document.getElementById("pLocation").value,
        period_from: document.getElementById("pFrom").value, period_to: document.getElementById("pTo").value });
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
      const res = await this.send(e.currentTarget, "/api/rfqs/period", { location_code: document.getElementById("pLocation").value,
        period_from: document.getElementById("pFrom").value, period_to: document.getElementById("pTo").value, lines }, "pNote", "The period request was not made.");
      if (res.ok) window.location.hash = `#/rfqs/${res.data.rfq_no}`;
    });
  },

  // ------------------------------------------------------------------ one request for quotation

  async renderDetail(container, id) {
    const top = `<div class="page-header">${UI.backLink("#/rfqs", "Quotations")}<h1 class="doc-no">${this.esc(id)}</h1></div>`;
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
    this.wire(r);
    AutopilotUI.mountRecord(container, "rfq", r.id);
    FlowStrip.planFor("rfq", r.id, "rfqPlan"); // where this request sits on its plan line
    SupplierMessages.mount(document.getElementById("supplierMessagesBox"), "rfqs", r.id);
  },

  /** The head: the number as the title, one facts line, and where the case sits. */
  head(r) {
    const forWhat = r.kind === "period"
      ? `an estimate for a period, not a commitment${r.review_task_id ? ` · from strategic review <a href="#/contracts">${this.esc(r.review_task_id)}</a>` : ""}`
      : "";
    const closing = r.closed ? `replies closed ${UI.date(r.due_date)}` : `replies by ${UI.date(r.due_date)}`;
    return `
      <div class="page-header page-header-row">
        <div>
          ${UI.backLink("#/rfqs", "Quotations")}
          <h1 class="doc-no">${this.esc(r.id)}</h1>
          <p class="u-row">${statusBadge(r.status)}
            <span>${this.esc(r.title)}</span>
            ${forWhat ? `<span>${forWhat}</span>` : ""}
            <span>${closing}</span>
            ${this.waitsForDetail(r) ? `<span><strong>${this.esc(this.waitsForDetail(r))}</strong></span>` : ""}
            ${r.sent_at ? `<span>sent ${UI.date(r.sent_at)}</span>` : ""}
            ${r.delivery_location_name ? `<span>deliver to <strong>${this.esc(r.delivery_location_name)}</strong></span>` : ""}</p>
        </div>
      </div>
      ${FlowStrip.forRfq(r)}
      <div id="rfqPlan"></div>
      <div id="rfqNext"></div>`;
  },

  /** Who the open request waits for, from what the detail sends (never from the status word alone). */
  waitsForDetail(r) {
    const c = r.comparison || {};
    if (r.status === "draft") return r.proposal_id ? "Waiting for a buyer to confirm sending" : "Waiting for a buyer to invite suppliers";
    if (r.status === "sent") {
      const late = (c.waiting_for || []).length;
      return late ? `Waiting for replies from ${c.waiting_for.join(", ")}` : "All replies are in: a buyer selects the suppliers";
    }
    if (r.status === "award_proposed") return `Waiting for ${(r.award_decision || {}).approver_name || "the award's approver"} to approve the award`;
    if (r.status === "awarded") return "Awarded: the order is made from it";
    return "";
  },

  /** The draft notice and the note kept with the request, in the server's words. */
  notices(r) {
    const bits = [];
    if (r.status === "draft") {
      bits.push(UI.callout("info", "", `<strong>Not sent yet: a buyer confirms every new RFQ before it goes out.</strong> ${
        r.proposal_id
          ? "The letter each supplier will get is on the Suppliers and letter tab; read it, then confirm sending."
          : "Nobody has been asked yet: a request with no supplier to ask waits here."
      }`));
    }
    if (r.confirmed_at) bits.push(`<p class="cell-muted u-mt-0 u-mb-3">Sending confirmed ${UI.date(r.confirmed_at)}.</p>`);
    if (r.note) bits.push(UI.callout("warning", "Note on this request", this.esc(r.note)));
    return bits.join("");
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
      { key: "quotes", label: "Quotes", count: toCheck || c.quotes_received || "", hot: !!toCheck, html: `
        <div class="quote-source-layout"><div class="quote-source-main">
          ${this.noResponseCard(r)}${this.draftsPanel(r)}<div data-autopilot-award></div>
          ${r.award_decision?.status === "waiting" ? this.awardPanel(r) : ""}${this.comparisonCard(r)}
          ${r.award_decision?.status === "waiting" ? "" : this.awardPanel(r)}${this.briefsPanel(r)}${this.quoteForm(r)}
        </div>${QuoteSources.panel}</div>` },
      { key: "suppliers", label: "Suppliers and letter", count: (r.suppliers || []).length, html: `${this.letterCard(r)}${this.suppliersCard(r)}${this.whySuppliersCard(r)}${this.extendCard(r)}` },
      { key: "lines", label: "Lines asked for", count: (r.lines || []).length, html: this.linesCard(r) },
      // every role gets the tab; the panel inside it says in words who may read the mail
      { key: "messages", label: "Messages", html: '<div id="supplierMessagesBox"></div>' },
      { key: "history", label: "History", html: `<div class="quote-source-layout"><div class="quote-source-main">
        <div data-autopilot-activity></div>${this.quotesCame(r)}${this.sideCards(r)}
        </div>${QuoteSources.panel}</div>` },
    ];
    const remembered = this.tabOf && this.tabOf.id === r.id ? this.tabOf.key : null;
    return `
      ${this.head(r)}
      ${this.notices(r)}
      ${UI.tabs("rfqTabs", tabs, remembered || (draft ? "suppliers" : "quotes"))}`;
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
    const title = draft ? "The letter each supplier gets" : "The letter the suppliers got";
    if (!asked.length) {
      return UI.card({
        title,
        body: UI.emptyState({ title: "No supplier was asked", text: "A buyer invites at least one supplier to this request first.", compact: true }),
      }) + this.sendBar(r);
    }
    const picker = canPreview
      ? `<div class="filter-bar">
          <label class="u-row">${UI.label("supplier", "Supplier")}
            <select id="rqLetterPick" aria-label="The supplier whose letter is shown">
              ${asked.map((s) => `<option value="${this.esc(s.code)}" data-name="${this.esc(s.name)}">${this.esc(s.name)} (${this.esc(s.code)})</option>`).join("")}
            </select>
          </label>
          <span class="cell-muted">${this.esc(this.replyBy(r))}</span>
        </div>`
      : "";
    const body = `${picker}<div id="rfqPreview" aria-live="polite">${
      canPreview ? UI.loadingState(2, "Drawing the letter…") : this.letterSummary(r, asked)
    }</div>`;
    return UI.card({
      title,
      sub: canPreview
        ? (draft ? "Exactly what the supplier will receive, before anything goes out." : "Exactly what each supplier was sent.")
        : `${plural(asked.length, "supplier")} asked.`,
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
    if (!asked.length) return "";
    const rows = asked.map((s) => `
      <tr>
        <td>${this.esc(s.name)}<div class="cell-muted">${this.docNo(s.code)}</div></td>
        <td class="cell-muted">${this.esc(s.email)}</td>
        <td>${UI.pill(s.state, this.STATE_TONE[s.state] || "draft")}
          ${s.error ? `<div class="cell-muted">${this.esc(s.error)}</div>` : ""}
          ${s.reminders ? `<div class="cell-muted">reminded ${plural(s.reminders, "time")}, last ${UI.date(s.last_reminded_at)}</div>` : ""}</td>
        <td>${canPreview
          ? `<a href="#" class="rfqPreview" data-supplier="${this.esc(s.code)}" data-name="${this.esc(s.name)}">Show the letter</a>`
          : `<span class="cell-muted">—</span>`}</td>
        <td><a href="#" class="rfqPdf" data-supplier="${this.esc(s.code)}">RFQ (PDF)</a></td>
      </tr>`).join("");
    return UI.card({
      title: "Suppliers Asked",
      sub: `${plural(asked.length, "supplier")}${r.sent_at ? "" : ", nothing sent yet"}`,
      body: `<div class="table-wrap"><table class="table">
          <thead><tr>${this.th("supplier", "Supplier")}${this.th("email", "Email")}${this.th("state", "State")}${this.th("letter", "Letter")}<th>Print</th></tr></thead>
          <tbody>${rows}</tbody>
        </table></div>`,
      actions: `<a href="#" class="rfqQuoteForm">Quote form (Excel)</a>`,
    });
  },

  /** The one decision of a draft, after the letter: look at another supplier's, or confirm sending. */
  sendBar(r) {
    if (r.status !== "draft" || !r.proposal_id) return "";
    if (!Auth.can("rfq.send")) {
      return UI.decisionBar({ label: "Sending this request", note: "A buyer confirms sending. Your role can read the request but not send it." });
    }
    return `<div id="confirmOneNoteBox">${UI.decisionBar({
      label: "Confirm sending",
      note: "Nothing goes out until you confirm. The letter above is the one the supplier will get, with the reply-by date on it.",
      actions: `<button type="button" class="btn" id="previewLetter"><i class="ti ti-eye" aria-hidden="true"></i>Preview the letter</button>
                <button type="button" class="btn btn-primary" id="confirmOne"><i class="ti ti-send" aria-hidden="true"></i>Confirm and send</button>`,
    })}</div>
    <div class="u-row">
      <p class="note-line" id="confirmOneNote" role="status"></p>
      <button type="button" class="btn btn-sm" id="confirmOneRetry" hidden>Try again</button>
    </div>`;
  },

  /** The letter one supplier will get: subject, body, the files and their size, and the reply-by date. */
  async letter(r, supplier, name) {
    const box = document.getElementById("rfqPreview");
    if (!box) return;
    box.innerHTML = UI.loadingState(2, "Drawing the letter…");
    try {
      const res = await Auth.fetch(`${API.base}/api/rfqs/${encodeURIComponent(r.id)}/preview/${encodeURIComponent(supplier)}`);
      if (!res.ok) throw new Error("preview");
      const view = await res.json();
      if (!box.isConnected) return;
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
      if (box.isConnected) box.innerHTML = UI.callout("warning", "That letter could not be drawn", "The request may have no supplier to ask, or the PDF could not be made. Try again, or open the PDF instead.");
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
  replyBy(r) {
    return r.closed ? `Replies closed on ${UI.date(r.due_date)}` : `Replies by ${UI.date(r.due_date)}`;
  },

  /** How the line is bought, with the route's own rule and reason in "Why?". */
  routeCell(l) {
    if (!l.route) return `<td class="cell-muted">—</td>`;
    return `<td>${this.esc(this.routeWords(l))}
      ${Why.route({ rule: l.route_rule, reason: l.reason })}</td>`;
  },

  // "For MO-1 · MR-CKN-…": the material request, and the order or document behind it, whose shortage this line buys
  sourceCell(l) {
    const sources = l.sources || [];
    if (!sources.length) return `<td class="cell-muted">—</td>`;
    return `<td class="cell-muted">${sources.map((s) => `For ${this.esc(s.source_doc)} · ${this.esc(s.mr_no)}`).join("<br>")}</td>`;
  },

  /** The route's reason, kept to a line: the rest of it is a click away and the whole of it is under Why?. */
  reasonCell(l) {
    const text = String(l.reason || "").trim();
    if (!text) return `<td class="cell-muted">—</td>`;
    if (text.length <= 84) return `<td class="cell-muted">${this.esc(text)}</td>`;
    return `<td class="cell-muted"><details><summary>${this.esc(text.slice(0, 84))}…</summary>${this.esc(text)}</details></td>`;
  },

  linesCard(r) {
    const lines = r.lines || [];
    if (!lines.length) return "";
    return UI.card({
      title: "Lines Asked for",
      sub: `${plural(lines.length, "line")}`,
      body: `<div class="table-wrap"><table class="table">
        <thead><tr>${this.th("item", "Item")}${this.th("quantity", "Quantity", 'class="num"')}${this.th("needed_by", "Needed by")}${this.th("route", "How it is bought")}${this.th("reason", "Why this route")}<th>For</th></tr></thead>
        <tbody>${lines.map((l) => `
          <tr>
            <td>${this.esc(l.name)}<div class="cell-muted">${this.esc(l.item_code || "free text")}</div></td>
            <td class="num"><span class="u-nowrap">${this.esc(formatQty(l.qty))} <span class="cell-muted">${this.esc(l.uom || "")}</span></span>${l.suggestion ? `<div class="cell-muted">suggested ${this.esc(formatQty(l.suggested_qty))}: ${this.esc(l.suggestion)}</div>` : ""}</td>
            <td class="cell-muted u-nowrap">${UI.date(l.need_by)}</td>
            ${this.routeCell(l)}
            ${this.reasonCell(l)}
            ${this.sourceCell(l)}
          </tr>`).join("")}</tbody>
      </table></div>`,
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
      actions: `${(c.suppliers || []).length > 1 ? '<button type="button" class="btn btn-sm" id="compareQuotes">Compare</button>' : ""}${actions}`,
      body: `${this.invitePanel(r)}${waiting}${c.rule ? `<div style="margin:0 0 10px;">${this.rankWhy(c)}</div>` : ""}${lines}`,
    }) + this.awardBar(r);
  },

  /** The rule behind the ranking and the numbers it used: no confidence figure, the rule and its version instead. */
  rankWhy(c) {
    return UI.why({
      title: "How the quotes are ranked",
      rule: ruleName(c.rule),
      rows: [
        ["Compared on", String(c.basis || "—")],
        ["Quotes that meet every must-have", `${c.counting} qualified · ${c.quotes_received} received`],
        ["Quotes wanted", String(c.min_quotes)],
      ],
    });
  },

  /** One line of the request: its offers as rows, the recommended one marked, and the rule's sentence under it. */
  lineBlock(r, c, l) {
    const nameOf = (code) => (c.suppliers.find((s) => s.code === code) || {}).name || code;
    const quoteOf = (code) => c.suppliers.find((s) => s.code === code) || {};
    const open = c.can_award && !l.awarded;
    const cols = 11;
    const facts = new Map((l.explanation?.offers || []).map((offer) => [offer.quote, offer]));
    const offers = l.offers.map((o) => this.offerRow(l, o, open, quoteOf(o.supplier_code), facts.get(o.quote_no))).join("");
    const split = l.split ? this.splitRow(l, open, cols, nameOf) : "";
    // a supplier chosen although it fails a must-have says so, with what it fails
    const failed = l.awarded ? l.awarded_parts.map((p) => l.offers.find((o) => o.supplier_code === p.supplier_code)).filter((o) => o && o.compliant === false) : [];
    const awarded = l.awarded
      ? `<p style="margin:0 0 8px;"><span class="pill pill-approved">Awarded</span> Supplier selected: ${l.awarded_parts.map((p) => `${this.esc(nameOf(p.supplier_code))}${l.awarded_parts.length > 1 ? ` (${this.esc(formatQty(p.qty))})` : ""}`).join(", ")}${
        l.award_reason ? `<br><span class="cell-muted">Reason given: ${this.esc(l.award_reason)}</span>` : ""}${
        failed.length ? `<br><span class="cell-muted">Chosen although ${failed.map((o) => `${this.esc(o.supplier_name || nameOf(o.supplier_code))} ${this.esc((o.flags || []).join("; ") || "fails a must-have")}`).join("; ")}.</span>` : ""}</p>`
      : "";
    return `<div style="margin-top:16px;padding-top:14px;border-top:1px solid var(--color-border);">
      <p style="margin:0 0 8px;"><strong>${this.esc(l.name)}</strong>
        <span class="cell-muted">· ${this.esc(formatQty(l.qty))} ${this.esc(l.uom || "")}${l.need_by ? ` · needed by ${UI.date(l.need_by)}` : ""} · ${this.esc(l.qualifying)} of ${this.esc(l.offers.length)} meet every must-have</span></p>
      ${awarded}
      ${Why.supplier(l.explanation, { showOffers: false }) || Why.render({ reasons: [l.why] })}
      <div class="table-wrap"><table class="table">
        <thead><tr>
          <th><span class="sr-only">Select</span></th>
          ${this.th("supplier", "Supplier")}<th>Source</th>${this.th("rank", "Rank")}${this.th("quoted_price", "Quoted price")}${this.th("charges", "Freight & packing")}${this.th("gst", "GST")}${this.th("total_cost", "Total cost")}${this.th("delivery", "Delivery")}<th>Vendor score and history</th>${this.th("checks", "Checks and risks")}
        </tr></thead>
        <tbody>${offers}${split}</tbody>
      </table></div>
    </div>`;
  },

  offerRow(l, o, open, quote, facts) {
    const name = o.supplier_name || (quote && quote.name) || o.supplier_code;
    const rank = facts?.dropped.length ? "Dropped" : o.rank !== null && o.rank !== undefined ? String(o.rank) : o.flags && o.flags.length ? "Not ranked" : o.qty_offered ? "Part of the line" : "—";
    const chosen = (l.awarded_parts || []).some((p) => p.supplier_code === o.supplier_code);
    const checks = o.compliant
      ? UI.pill("Passes", "done")
      : `${UI.pill("Does not comply", "blocked", { dot: false })}<div class="cell-muted">${this.esc((o.flags || []).join("; "))}</div>`;
    return `<tr class="${facts?.recommended ? "why-recommended" : ""}">
      ${open ? `<td><input type="radio" name="pick-${l.rfq_line_no}" value="${this.esc(o.supplier_code)}" ${o.supplier_code === l.recommended ? "checked" : ""}${o.counts === false ? " disabled" : ""} aria-label="Select ${this.esc(name)}"></td>` : `<td class="cell-muted">—</td>`}
      <td>${this.esc(name)}
        <div class="cell-muted" style="font-size:11.5px;"><span class="doc-no">${this.esc(o.supplier_code)}${quote.quote_no ? ` · ${this.esc(quote.quote_no)}` : ""}</span></div>
        <div class="cell-muted" style="font-size:11.5px;">${facts ? this.esc(facts.payment) : o.payment_days ? `pays in ${this.esc(o.payment_days)} days` : ""}${(facts || o.payment_days) && quote.valid_until ? " · " : ""}${quote.valid_until ? `valid until ${UI.date(quote.valid_until)}` : ""}</div>
        ${chosen ? UI.pill("Awarded", "approved", { dot: false }) : ""}
        ${(facts?.recommended || o.supplier_code === l.recommended) && o.compliant !== false ? UI.pill("Recommended", "approved", { dot: false }) : ""}
        ${o.counts === false ? UI.pill(o.why_not || "Does not count", "waiting", { dot: false }) : ""}
        ${o.supplier_status && o.supplier_status !== "active" ? UI.pill(o.supplier_status, "draft", { dot: false }) : ""}
      </td>
      <td>${this.sourceButton(o.quote_no, name)}</td>
      <td class="cell-muted num" style="white-space:nowrap;">${this.esc(rank)}</td>
      <td class="num" style="white-space:nowrap;">${UI.money(o.net_price)}${Number(o.discount_pct) > 0 ? `<div class="cell-muted" style="font-size:11.5px;">${UI.money(o.unit_price)} less ${this.esc(o.discount_pct)}%</div>` : ""}</td>
      <td class="cell-muted num" style="white-space:nowrap;">${Number(o.charges) > 0 ? UI.money(o.charges) : "—"}</td>
      <td class="cell-muted num" style="white-space:nowrap;">${UI.money(o.tax)}<div style="font-size:11.5px;">${this.esc(o.gst_rate)}%</div></td>
      <td class="num" style="white-space:nowrap;"><strong>${UI.money(o.cost)}</strong>
        <div class="cell-muted" style="font-size:11.5px;white-space:normal;">${facts?.gst_credit ? this.esc(facts.gst_credit) : o.cost !== o.landed ? `${UI.money(o.landed)} with GST · input credit applied` : "with GST"}</div>
        ${o.score !== null && o.score !== undefined ? `<div class="cell-muted" style="font-size:11.5px;">score ${this.esc(o.score)} of 100</div>` : ""}</td>
      <td class="cell-muted">${facts ? this.esc(facts.delivery) : o.delivery_days == null ? "—" : plural(o.delivery_days, "day")}</td>
      <td class="cell-muted">${facts ? Why.vendor(facts).map((label) => this.esc(label)).join("<br>") : "—"}</td>
      <td style="font-size:11.5px;">${checks}
        ${o.qty_offered ? `<div class="cell-muted">Offers only ${this.esc(o.qty_offered)}</div>` : ""}
        ${(facts?.risks || o.questions || []).map((risk) => `<div class="cell-muted">${this.esc(risk)}</div>`).join("")}
        ${o.last_price ? `<div class="cell-muted">Last paid ${UI.money(o.last_price)}</div>` : ""}
      </td>
    </tr>`;
  },

  /** The rule's advice to share the line between suppliers: a choice a person makes, never automatic. */
  splitRow(l, open, cols, nameOf) {
    const s = l.split;
    const span = cols - 1; // the Select cell is on every screen, so the row spans the others
    const money = [
      s.saving ? `${UI.money(s.saving)} saved` : "",
      s.extra_freight ? `${UI.money(s.extra_freight)} extra freight` : "",
    ].filter(Boolean).join(", ");
    return `<tr>
      ${open ? `<td><input type="radio" name="pick-${l.rfq_line_no}" value="__split__" data-parts='${this.esc(JSON.stringify(s.parts.map((p) => [p.supplier_code, p.qty])))}' ${s.worthwhile ? "checked" : ""} aria-label="Share this line between suppliers"></td>` : `<td class="cell-muted">—</td>`}
      <td colspan="${span}" style="font-size:12px;">
        <strong>Share this line:</strong> ${s.parts.map((p) => `${this.esc(nameOf(p.supplier_code))} ${this.esc(p.qty)}`).join(" + ")}
        ${s.worthwhile ? UI.pill("Worth splitting", "approved", { dot: false }) : UI.pill("Not worth splitting", "muted", { dot: false })}
        <div class="cell-muted" style="font-size:11.5px;">${this.esc(s.reason)}${money ? ` · ${this.esc(money)}` : ""}</div>
      </td>
    </tr>`;
  },

  /** The screen's one decision: the suppliers chosen per line, with the reason a departure from the rule needs. */
  awardBar(r) {
    const c = r.comparison;
    if (!c) return "";
    // the bar is on the page for every role: the decision and its fields for a buyer, one line naming who decides otherwise
    if (!c.can_award) {
      const done = !c.lines.some((l) => !l.awarded);
      return UI.decisionBar({ label: done ? "Suppliers selected" : "Select the suppliers", note: done ? "The suppliers are selected; the order follows from them." : "The buyer selects the supplier; your role can read the comparison." });
    }
    if ((r.award_decision || {}).status === "waiting") return "";
    if (!c.lines.some((l) => !l.awarded)) return `<p class="note-line" id="awardNote" role="status"></p>`;
    return `${UI.decisionBar({
      label: "Select the suppliers",
      note: `${this.esc(this.passWords(c))}. A reason is needed when you choose other than the recommendation, or when fewer qualify.`,
      fields: `<label class="field">Reason (needed for a departure)<textarea id="awardReason" rows="2" placeholder="Why this supplier"></textarea></label>
        ${r.kind === "period" ? `<label class="field" style="min-width:0;"><span class="cell-muted" style="font-size:12px;"><input type="checkbox" id="regretNotes" checked> Send regret notes to the others</span></label>` : ""}`,
      actions: `<button type="button" class="btn btn-primary" id="awardBtn"><i class="ti ti-check" aria-hidden="true"></i>${r.kind === "period" ? "Propose the award" : "Select these suppliers"}</button>`,
    })}<p class="note-line" id="awardNote" role="status"></p>`;
  },

  /** A period award waits for the po band's person: shown with what the decision covers and who decides it. */
  awardPanel(r) {
    const d = r.award_decision;
    if (!d) return "";
    const tax = Number(d.igst) ? `IGST ${UI.money(d.igst)}` : `CGST ${UI.money(d.cgst)} + SGST ${UI.money(d.sgst)}`;
    const approver = d.delegate_name || d.approver_name;
    const said = { waiting: `Waiting for ${approver || "the approver"}`, approved: "Approved", rejected: "Rejected", withdrawn: "Withdrawn by the buyer", stale: "Stale: the buyer selects again" }[d.status] || d.status;
    const tone = { waiting: "waiting", approved: "approved", rejected: "rejected", withdrawn: "draft", stale: "draft" }[d.status] || "draft";
    const letters = (d.letters || []).map((l) => `${this.esc(l.kind === "award" ? "Award letter" : "Regret note")} to ${this.docNo(l.supplier_code)}`).join(" · ");
    const contracts = (d.contracts || []).map((c) => `<a href="#/contracts/${this.esc(c)}">${this.esc(c)}</a>`).join(", ");
    const body = `
      <p style="margin:0 0 6px;">${UI.money(d.value_taxable)} before GST, ${tax}: <strong>${UI.money(d.value_total)}</strong> with GST · proposed by ${this.esc(d.proposed_by || "a buyer")}${d.rule ? ` · ${this.esc(ruleName(d.rule))}` : ""}</p>
      ${d.note ? `<p style="margin:0 0 6px;">${this.esc(d.note)}${d.note_source === "ai" ? ` <span class="cell-muted">(reworded by the assistant from the figures)</span>` : ""}</p>` : ""}
      ${d.decision_note ? `<p class="cell-muted" style="font-size:12px;margin:0 0 6px;">${this.esc(d.decision_note)}</p>` : ""}
      ${letters ? `<p class="cell-muted" style="font-size:12px;margin:0 0 6px;">${letters}</p>` : ""}
      ${contracts ? `<p style="margin:0 0 6px;">Draft rate contract: ${contracts} (the supplier accepts it, then a second person activates it)</p>` : ""}`;
    const fields = d.can_decide
      ? `<label class="field">Note (a reason is needed to reject)<textarea id="awardDecisionNote" rows="2"></textarea></label>`
      : "";
    const actions = [
      d.can_decide ? `<button type="button" class="btn btn-primary" id="awardApprove"><i class="ti ti-check" aria-hidden="true"></i>Approve the award</button>` : "",
      d.can_decide ? `<button type="button" class="btn" id="awardReject">Reject</button>` : "",
      d.can_withdraw ? `<button type="button" class="btn" id="awardWithdraw">Withdraw</button>` : "",
    ].join("");
    const withdrawField = d.can_withdraw
      ? `<label class="field">Why you withdraw it<input id="awardWithdrawReason"></label>`
      : "";
    return Why.awards(d.supplier_recommendations, r.comparison?.lines) + UI.card({
      title: `Award, round ${d.round}`,
      sub: UI.pill(said, tone),
      body: `${Why.render({ title: "Award approval", reasons: [approver, d.band ? `Band ${d.band}` : "", d.rule] })}${body}`,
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
    return UI.card({
      title: "Where Each Quote Came from",
      body: `<div class="table-wrap"><table class="table">
          <thead><tr>${this.th("quote", "Quote")}${this.th("supplier", "Supplier")}${this.th("received", "Received")}${this.th("came", "How it came")}<th>Source</th></tr></thead>
        <tbody>${quotes.map((q) => `<tr>
          <td>${this.docNo(q.quote_no)}${q.revision > 1 ? ` <span class="cell-muted">rev ${this.esc(q.revision)}</span>` : ""}</td>
          <td class="cell-muted">${this.docNo(q.supplier_code)}</td>
          <td class="cell-muted">${UI.date(q.received_on)}</td>
          <td class="cell-muted" style="font-size:12px;">${this.cameBy(q)}</td>
            <td>${this.sourceButton(q.quote_no, q.quote_no)}</td>
        </tr>`).join("")}</tbody>
      </table></div>`,
    });
  },

  cameBy(q) {
    if (q.channel === "portal") return "Submitted through the supplier portal";
    if (q.channel === "email") {
      const checked = q.sender_auth && q.sender_auth.verdict === "pass";
      return `Email from ${this.esc(q.sender_address || "")}, sender ${checked ? "checked" : "not checked"}`;
    }
    return `Entered by ${this.esc(q.entered_by_name || "a buyer")}`;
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
    return `<div class="filter-bar" style="margin-bottom:12px;">
      <label style="font-size:12px;color:var(--text-muted);">Invite a prospect
        <select id="prospectPick">${r.prospects_to_invite.map((p) => `<option value="${this.esc(p.code)}">${this.esc(p.name)} (${this.esc(p.code)})${p.checked ? "" : ", identity not checked"}</option>`).join("")}</select>
      </label>
      <button type="button" class="btn btn-sm" id="prospectInvite">Invite</button>
      <span class="note-line" id="prospectNote" role="status"></span>
    </div>`;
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
          <p class="cell-muted" style="font-size:11.5px;margin:0;">${d.valid_until ? `Valid until ${UI.date(d.valid_until)}` : "No validity date stated"}${Number(d.freight) ? ` · freight ${UI.money(d.freight)}` : ""}${Number(d.packing_forwarding) ? ` · packing ${UI.money(d.packing_forwarding)}` : ""}</p>`;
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
      const refs = (f.references || []).map((x) => `${x.kind === "last_paid" ? "Last paid" : "Market"} ${UI.money(x.price)} · gap ${x.gap_pct}%`);
      const open = b.status === "proposed" && Auth.can("rfq.create");
      return `<div style="padding:10px 0;border-top:1px solid var(--color-border);">
        <p style="margin:0 0 4px;"><strong>Line ${this.esc(b.line)}</strong> ${b.status !== "proposed" ? UI.pill(b.status === "accepted" ? "Used" : "Dismissed", b.status === "accepted" ? "approved" : "draft") : UI.pill("Proposed", "ai", { dot: false })}</p>
        ${Why.render({ title: "Negotiation target", reasons: refs, note: b.ai_note || b.summary })}
        <p style="margin:0;">Target ${UI.money(f.target)} · saving at target ${UI.money(f.saving_at_target)}</p>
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
        <label>New closing date<input type="date" id="extendDate"></label>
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
    (r.quotes || []).forEach((q) => trace.push({ who: `Quote received from ${q.supplier_code}`, when: UI.date(q.received_on), state: "done" }));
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
          <label>Valid until<input type="date" id="qValid" style="${input}"></label>
          <label>Freight<input type="number" min="0" step="0.01" id="qFreight" style="${input}"></label>
          <label>Packing<input type="number" min="0" step="0.01" id="qPacking" style="${input}"></label>
        </div>
        <div class="table-wrap"><table class="table">
          <thead><tr>${this.th("item", "Item")}${this.th("price", "Price")}<th>Discount %</th><th>GST %</th><th>Days</th></tr></thead>
          <tbody>
            ${c.lines.map((l) => `
              <tr data-line="${l.rfq_line_no}">
                <td>${this.esc(l.name)} <span class="cell-muted">${this.esc(formatQty(l.qty))} ${this.esc(l.uom || "")}</span></td>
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
    return `<button type="button" class="btn btn-sm" data-preview-quote="${this.esc(quote)}"
      aria-label="Preview quotation · ${this.esc(label)}" title="Preview quotation">
      <i class="ti ti-file-search" aria-hidden="true"></i></button>`;
  },

  wireSources(r) {
    const host = document.getElementById("appContent");
    const base = `/api/rfqs/${encodeURIComponent(r.id)}`;
    const choices = (r.comparison?.suppliers || []).map((quote) => ({
      id: quote.quote_no,
      title: quote.name || quote.code,
      path: `${base}/quotes/${encodeURIComponent(quote.quote_no)}/source`,
    }));
    const request = async (path) => {
      const response = await Auth.fetch(path);
      if (!response.ok) throw await API.failure(path, response);
      return response;
    };
    const preview = (event) => {
      const button = event.target.closest("#compareQuotes, [data-preview-quote], [data-preview-draft]");
      const panel = button?.closest(".quote-source-layout")?.querySelector("[data-quote-source-panel]");
      if (!panel) return;
      if (button.id === "compareQuotes") {
        QuoteSources.open(panel, [], request, button, choices);
      } else if (button.dataset.previewQuote) {
        const id = button.dataset.previewQuote;
        const quote = choices.find((choice) => choice.id === id) ||
          { title: id, path: `${base}/quotes/${encodeURIComponent(id)}/source` };
        QuoteSources.open(panel, [quote], request, button);
      } else if (button.dataset.previewDraft) {
        const draft = r.drafts.find((item) => String(item.id) === button.dataset.previewDraft);
        if (draft) QuoteSources.open(panel, [{
          title: draft.supplier_name || draft.from || "Supplier reply",
          path: `${base}/quote-drafts/${draft.id}/source`,
          draft: true,
        }], request, button);
      }
    };
    host.querySelectorAll(".quote-source-layout").forEach((layout) => layout.addEventListener("click", preview));
  },

  wire(r) {
    const on = (id, fn) => { const el = document.getElementById(id); if (el) el.addEventListener("click", fn); };
    const rerender = () => this.renderDetail(document.getElementById("appContent"), r.id);
    const say = (id, words) => { const el = document.getElementById(id); if (el) el.textContent = words; };
    // the tab the person was on survives a redraw of this same request
    const tabs = document.getElementById("rfqTabs");
    if (tabs) tabs.addEventListener("click", (e) => { const b = e.target.closest("button[data-tab]"); if (b) this.tabOf = { id: r.id, key: b.dataset.tab }; });
    this.wireSources(r);

    on("extendBtn", async () => {
      const res = await API.postJSON(`/api/rfqs/${encodeURIComponent(r.id)}/extend`, {
        due_date: document.getElementById("extendDate").value,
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
        valid_until: document.getElementById("qValid").value,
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

    // The letter, the printed page and the Excel form of one supplier
    const pick = document.getElementById("rqLetterPick");
    if (pick) {
      pick.addEventListener("change", () => {
        const chosen = pick.selectedOptions[0];
        this.letter(r, pick.value, chosen ? chosen.dataset.name : "");
      });
      // the letter the buyer reads first is the first supplier's, drawn without a click
      this.letter(r, pick.value, pick.selectedOptions[0] ? pick.selectedOptions[0].dataset.name : "");
    }
    on("previewLetter", () => {
      if (pick) this.letter(r, pick.value, pick.selectedOptions[0] ? pick.selectedOptions[0].dataset.name : "");
      const box = document.getElementById("rfqPreview");
      if (box) { UI.showTabOf(box); box.scrollIntoView({ behavior: "smooth", block: "center" }); }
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
        const res = await API.postJSON(`/api/rfqs/${encodeURIComponent(r.id)}/award/${path}`, body);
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
