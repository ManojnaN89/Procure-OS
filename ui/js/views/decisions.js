/**
 * Decisions: one inbox of everything waiting for this person's decision, oldest first: an approval, an order approval,
 * a proposal, a period award, a store check and a service to confirm.
 *
 * A13a kit: .page-header/.page-actions, .card, .filter-bar/.chip, .pill, .doc-no, UI.pill/UI.card/UI.emptyState/
 * UI.loadingState/UI.errorState. Every row comes from /api/decisions, which already leaves out anything the person asked
 * for themselves (segregation of duties) and anything their permission may not decide. Nothing is decided here: each
 * card opens the one screen that owns that decision, where the role's own action exists.
 */
const DecisionsView = {
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  items: [],
  filter: "", // a kind, or "" for all of them

  ICON: {
    request_approval: "ti-file-check",
    order_approval: "ti-file-invoice",
    award: "ti-award",
    store_check: "ti-clipboard-check",
    service_confirmation: "ti-checkbox",
    rfq_send: "ti-send",
    rfq_award_approve: "ti-award",
    rfq_award_short: "ti-award",
    sourcing_agree_direct: "ti-route",
    sourcing_loosen_route: "ti-route",
    payment_run_approve: "ti-cash",
    invoice_release_block: "ti-lock-open",
    supplier_set_status: "ti-building-store",
    supplier_set_bank: "ti-building-bank",
    supplier_approve_category: "ti-category",
    po_accept_variance: "ti-scale",
    po_supplier_price: "ti-currency-rupee",
    contract_price_version: "ti-file-certificate",
    receipt_unordered: "ti-package",
    stock_safety_override: "ti-shield",
    forward_buy_approve: "ti-trending-up",
    budget_adjust: "ti-wallet",
    setup_change: "ti-settings",
  },

  selected: null,

  async render(container) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Decisions</h1>
          <p>Everything waiting for your decision, most urgent first. Pick one to see it here; open it to decide on its own screen.</p>
        </div>
        <div class="page-actions"><a class="btn btn-sm" href="#/my-work"><i class="ti ti-list-check" aria-hidden="true"></i>My work</a></div>
      </div>
      <div id="decWrap">${UI.loadingState(4, "Loading your decisions…")}</div>`;

    let data;
    try {
      data = await API.getJSON("/api/decisions");
    } catch {
      const wrap = document.getElementById("decWrap");
      if (wrap) wrap.innerHTML = `<div class="card">${UI.errorState({ title: "Your decisions could not load", text: "Reload the page; if it still fails, tell your administrator." })}</div>`;
      return;
    }
    const wrap = document.getElementById("decWrap");
    if (!wrap) return; // the person has already gone to another page
    this.items = (data.items || []).slice().sort((x, y) => (Number(y.age_days) || 0) - (Number(x.age_days) || 0));
    this.filter = "";
    this.selected = this.items[0] || null;
    if (!this.items.length) {
      wrap.innerHTML = `<div class="card">${UI.emptyState({
        title: "Nothing is waiting for your decision",
        text: "An approval, a proposal, a supplier or setup change, a stock check or a service to confirm appears here when it is yours to decide.",
        icon: "ti-checks",
        actions: `<a class="btn btn-primary" href="#/my-work">Back to My work</a>`,
      })}</div>`;
      return;
    }

    const total = data.total || this.items.length;
    const value = this.items.reduce((n, i) => n + (Number(i.value) || 0), 0);
    const late = this.items.filter((i) => Number(i.age_days) >= 4).length;
    const oldest = this.items[0];
    wrap.innerHTML = `
      <div class="cx-step">
        <div class="cx-step-body">
          <div class="cx-eyebrow">${plural(total, "decision")} waiting for you</div>
          <div class="cx-step-title"><strong>${value ? this.esc(formatCurrency(value)) : this.esc(plural(total, "item"))}</strong><span>${value ? "in value waiting" : ""}</span></div>
          <div class="cx-step-sub">${late ? `${plural(late, "decision")} waiting 4 or more working days. ` : ""}The oldest has waited ${this.esc(this.ageWords(oldest.age_days))}. Anything you asked for yourself goes to someone else.</div>
        </div>
      </div>
      <div class="cx-tabs" role="tablist" aria-label="What the decision is">
        ${this.kindTab("", "All", total)}
        ${this.labels().map(([label, count]) => this.kindTab(label, label, count)).join("")}
      </div>
      <div class="cx-queue">
        <div class="cx-queue-list" id="decList" role="list"></div>
        <aside class="cx-detail" id="decDetail" aria-live="polite"></aside>
      </div>`;
    wrap.querySelectorAll("[data-kind]").forEach((tab) => {
      tab.addEventListener("click", () => {
        this.filter = tab.dataset.kind || "";
        wrap.querySelectorAll("[data-kind]").forEach((el) => {
          const on = el.dataset.kind === this.filter;
          el.classList.toggle("is-active", on);
          el.setAttribute("aria-selected", String(on));
        });
        this.selected = this.rows()[0] || null;
        this.drawList();
      });
    });
    this.drawList();
  },

  kindTab(kind, label, count) {
    const on = this.filter === kind;
    return `<button type="button" role="tab" class="${on ? "is-active" : ""}" data-kind="${this.esc(kind)}" aria-selected="${on}">${this.esc(label)} (${this.esc(count)})</button>`;
  },

  /** One tab per label the person reads (two kinds with the same label share a tab), largest first. */
  labels() {
    const counts = new Map();
    this.items.forEach((i) => counts.set(i.kind_label, (counts.get(i.kind_label) || 0) + 1));
    return [...counts.entries()].sort((a, b) => b[1] - a[1]);
  },

  rows() {
    return this.filter ? this.items.filter((i) => i.kind_label === this.filter) : this.items;
  },

  /** How long it has waited, in working days. */
  ageWords(days) {
    const n = Number(days) || 0;
    return n <= 0 ? "today" : plural(n, "working day");
  },

  GROUPS: [
    { key: "late", title: "Waiting 4 or more working days", test: (n) => n >= 4, cls: "is-due" },
    { key: "week", title: "Waiting 1 to 3 working days", test: (n) => n >= 1 && n < 4, cls: "" },
    { key: "today", title: "Arrived today", test: (n) => n < 1, cls: "" },
  ],

  drawList() {
    const box = document.getElementById("decList");
    if (!box) return;
    const rows = this.rows();
    if (!rows.length) {
      box.innerHTML = `<div class="cx-empty-detail">No decision of that kind is waiting for you.</div>`;
      this.drawDetail();
      return;
    }
    box.innerHTML = this.GROUPS.map((g) => {
      const items = rows.filter((i) => g.test(Number(i.age_days) || 0));
      if (!items.length) return "";
      const worth = items.reduce((n, i) => n + (Number(i.value) || 0), 0);
      return `<div class="cx-queue-group ${g.cls}">${this.esc(g.title)} (${items.length})${worth ? `<span class="cx-meta">${this.esc(formatCurrency(worth))}</span>` : ""}</div>
        ${items.map((i) => this.row(i)).join("")}`;
    }).join("");
    box.querySelectorAll("[data-idx]").forEach((el) => {
      const pick = () => { this.selected = this.items[Number(el.dataset.idx)]; this.drawList(); };
      el.addEventListener("click", (e) => { if (!e.target.closest("a")) pick(); });
      el.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
    });
    this.drawDetail();
  },

  row(item) {
    const idx = this.items.indexOf(item);
    const on = item === this.selected;
    const worth = item.value === null || item.value === undefined ? "" : formatCurrency(Number(item.value));
    const n = Number(item.age_days) || 0;
    return `<div class="cx-queue-row${on ? " is-selected" : ""}" role="listitem" tabindex="0" data-idx="${idx}" aria-current="${on}">
      <span class="cx-bar"></span>
      <span><span class="cx-title">${this.esc(item.what)}</span><span class="cx-sub">${this.esc(item.kind_label)}${item.detail ? ` · ${this.esc(item.detail)}` : ""}</span></span>
      <span class="cx-value">${worth ? this.esc(worth) : ""}</span>
      <span class="cx-due${n >= 4 ? " is-late" : ""}">${this.esc(this.ageWords(n))}</span>
    </div>`;
  },

  drawDetail() {
    const box = document.getElementById("decDetail");
    if (!box) return;
    const item = this.selected;
    if (!item) {
      box.innerHTML = `<div class="cx-empty-detail">Pick a decision on the left to see it here.</div>`;
      return;
    }
    const worth = item.value === null || item.value === undefined ? "" : formatCurrency(Number(item.value));
    const n = Number(item.age_days) || 0;
    box.innerHTML = `
      <div class="cx-eyebrow"><i class="ti ${this.ICON[item.kind] || "ti-inbox"}" aria-hidden="true"></i> ${this.esc(item.kind_label)}</div>
      <h2>${this.esc(item.what)}</h2>
      <dl class="cx-dl">
        ${item.record && item.record !== item.what ? `<dt>Record</dt><dd>${this.esc(item.record)}</dd>` : ""}
        ${item.detail ? `<dt>What</dt><dd>${this.esc(item.detail)}</dd>` : ""}
        ${worth ? `<dt>Value</dt><dd><strong>${this.esc(worth)}</strong></dd>` : ""}
        <dt>Waiting</dt><dd>${n >= 4 ? UI.pill(this.ageWords(n), "blocked") : this.esc(this.ageWords(n))}${item.since ? ` · since ${formatDate(item.since)}` : ""}</dd>
      </dl>
      <div class="cx-box"><div class="cx-eyebrow">How this reaches you</div>
        <div style="font-size:var(--text-sm);color:var(--color-text-secondary);">The rules send this to the person allowed to decide it. You never see something you asked for, made or changed yourself.</div>
      </div>
      <div class="cx-detail-actions">
        <a class="btn btn-primary" href="${this.esc(item.link || "#")}">Open to decide<i class="ti ti-arrow-right" aria-hidden="true"></i></a>
      </div>`;
  },
};
