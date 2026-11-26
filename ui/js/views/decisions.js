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

  async render(container) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Decisions</h1>
          <p>Everything waiting for your decision, oldest first: approvals, proposals, awards, store checks and the services
             you asked for. Open one to decide it on its own screen.</p>
        </div>
        <div class="page-actions">
          <a class="btn btn-sm" href="#/my-work"><i class="ti ti-list-check" aria-hidden="true"></i>My work</a>
        </div>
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
    this.items = data.items || [];
    this.filter = "";
    if (!this.items.length) {
      wrap.innerHTML = `<div class="card">${UI.emptyState({
        title: "Nothing is waiting for your decision",
        text: "An approval, a proposal, a supplier or setup change, a stock check or a service to confirm appears here when it is yours to decide.",
        icon: "ti-checks",
        actions: `<a class="btn btn-primary" href="#/my-work">Back to My work</a>`,
      })}</div>`;
      return;
    }

    const oldest = this.items.reduce((a, b) => (Number(b.age_days) > Number(a.age_days) ? b : a), this.items[0]);
    wrap.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div>
            <h2 class="card-title">${plural(data.total || this.items.length, "decision")} waiting for you</h2>
            <p class="card-sub">${Number(oldest.age_days) > 0
              ? `The oldest has waited ${this.esc(this.ageWords(oldest.age_days))}${oldest.since ? `, since ${formatDate(oldest.since)}` : ""}.`
              : `The oldest arrived today${oldest.since ? ` (${formatDate(oldest.since)})` : ""}.`}
               The person who asked for something never decides it, so those are not on this list.</p>
          </div>
        </div>
        <div class="card-body">
          <div class="filter-bar" role="group" aria-label="Filter by what the decision is">
            ${this.kindChip("", "All", data.total || this.items.length)}
            ${(data.by_kind || []).map((k) => this.kindChip(k.kind, k.kind_label, k.count)).join("")}
          </div>
          <div id="decList" role="list" style="display:flex;flex-direction:column;gap:var(--space-2);"></div>
        </div>
      </div>`;
    wrap.querySelectorAll("[data-kind]").forEach((chip) => {
      chip.addEventListener("click", () => {
        this.filter = chip.dataset.kind || "";
        wrap.querySelectorAll("[data-kind]").forEach((el) => {
          const on = el.dataset.kind === this.filter;
          el.classList.toggle("is-on", on);
          el.setAttribute("aria-pressed", String(on));
        });
        this.drawList();
      });
    });
    this.drawList();
  },

  kindChip(kind, label, count) {
    return `<button type="button" class="chip${this.filter === kind ? " is-on" : ""}" data-kind="${this.esc(kind)}" aria-pressed="${this.filter === kind}">
      ${this.esc(label)} <span class="cell-muted">${this.esc(count)}</span></button>`;
  },

  rows() {
    return this.filter ? this.items.filter((i) => i.kind === this.filter) : this.items;
  },

  /** How long it has waited: working days, and red once it is past three of them. */
  ageWords(days) {
    const n = Number(days) || 0;
    return n <= 0 ? "today" : plural(n, "working day");
  },

  waited(days) {
    const n = Number(days) || 0;
    if (n <= 0) return `<span class="cell-muted">today</span>`;
    return UI.pill(this.ageWords(n), n >= 4 ? "blocked" : "waiting");
  },

  drawList() {
    const box = document.getElementById("decList");
    if (!box) return;
    const rows = this.rows();
    if (!rows.length) {
      box.innerHTML = `<div class="empty-state">No decision of that kind is waiting for you.</div>`;
      return;
    }
    box.innerHTML = rows.map((i) => this.card(i)).join("");
  },

  card(item) {
    const sub = [
      item.record && item.record !== item.what ? item.record : "",
      item.detail,
      item.since ? `since ${formatDate(item.since)}` : "",
    ].filter(Boolean).join(" · ");
    const worth = item.value === null || item.value === undefined ? "" : formatCurrency(Number(item.value));
    return `<article class="card" role="listitem" style="box-shadow:none;">
      <div style="display:flex;gap:var(--space-3);align-items:flex-start;flex-wrap:wrap;padding:var(--space-3) var(--space-4);">
        <div class="attention-row-icon" aria-hidden="true"><i class="ti ${this.ICON[item.kind] || "ti-inbox"}"></i></div>
        <div style="flex:1;min-width:200px;">
          <div style="display:flex;gap:var(--space-2);align-items:center;flex-wrap:wrap;">
            <strong class="doc-no" style="overflow-wrap:normal;">${this.esc(item.what)}</strong>
            ${UI.pill(item.kind_label, "waiting").replace('class="pill', 'style="text-transform:none;letter-spacing:0;" class="pill')}
          </div>
          ${sub ? `<div class="cell-muted" style="font-size:var(--text-sm);margin-top:2px;overflow-wrap:anywhere;">${this.esc(sub)}</div>` : ""}
        </div>
        <div style="display:flex;gap:var(--space-4);align-items:center;flex-wrap:wrap;">
          ${worth ? `<div style="text-align:right;"><div class="cell-muted" style="font-size:var(--text-xs);">Worth</div><div style="font-variant-numeric:tabular-nums;">${this.esc(worth)}</div></div>` : ""}
          <div style="text-align:right;"><div class="cell-muted" style="font-size:var(--text-xs);">Waiting</div><div>${this.waited(item.age_days)}</div></div>
          <a class="btn btn-sm btn-primary" href="${this.esc(item.link || "#")}">Open</a>
        </div>
      </div>
    </article>`;
  },
};
