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

  // The server's proposal kinds carry dots; the old table used underscores and every proposal fell back to ti-inbox.
  ICON: {
    request_approval: "ti-file-check",
    order_approval: "ti-file-invoice",
    award: "ti-award",
    store_check: "ti-clipboard-check",
    service_confirmation: "ti-checkbox",
    "rfq.send": "ti-send",
    "rfq.award_approve": "ti-award",
    "rfq.award_short": "ti-award",
    "sourcing.agree_direct": "ti-route",
    "sourcing.loosen_route": "ti-route",
    "payment_run.approve": "ti-cash",
    "invoice.release_block": "ti-lock-open",
    "supplier.set_status": "ti-building-store",
    "supplier.set_bank": "ti-building-bank",
    "supplier.approve_category": "ti-category",
    "po.accept_variance": "ti-scale",
    "po.reduce_source": "ti-adjustments",
    "po.supplier_price": "ti-currency-rupee",
    "contract.price_version": "ti-file-certificate",
    "receipt.unordered": "ti-package",
    "stock.safety_override": "ti-shield",
    "forward_buy.approve": "ti-trending-up",
    "budget.adjust": "ti-wallet",
    "setup.change": "ti-settings",
  },

  selected: null,
  detailSeq: 0, // only the last selection is allowed to paint the detail panel
  record: null, // the record the panel is showing, when it has one
  proposal: null, // the matching row of /api/admin/proposals, when there is one

  async render(container) {
    if (typeof DashKit === "undefined" && document.readyState === "loading") {
      await new Promise((resolve) => document.addEventListener("DOMContentLoaded", resolve, { once: true }));
      if (!container.isConnected) return;
    }
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Approval Inbox</h1>
        </div>
        <div class="page-actions"><a class="btn btn-sm" href="#/my-work"><i class="ti ti-list-check" aria-hidden="true"></i>My work</a></div>
      </div>
      <div id="decWrap"><div class="cx-queue">
        <div>${UI.loadingState(5, "Loading approval inbox")}</div>
        <aside class="cx-detail">${UI.loadingState(3, "Loading decisions")}</aside>
      </div></div>`;
    const wrap = container.querySelector("#decWrap");
    this.detailSeq += 1;

    let data;
    try {
      data = await DashKit.approvals(API);
      if (data.error && !data.items.length) throw data.error;
    } catch (error) {
      if (wrap.isConnected) wrap.innerHTML = `<div class="card">${error && error.status === 403
        ? UI.noAccess({ what: "decisions", error })
        : UI.errorState({ title: "Your decisions could not load", text: "Reload the page; if it still fails, tell your administrator." })}</div>`;
      return;
    }
    if (!wrap.isConnected) return;
    this.items = data.items;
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

    const total = this.items.length;
    const late = this.items.filter((i) => Number(i.age_days) >= 4).length;
    const oldest = this.items[0];
    const oldestWords = Number(oldest.age_days) > 0 ? `Oldest · ${this.ageWords(oldest.age_days)}` : "Arrived today";
    // A tab per label the person reads, counted from the rows sent; one kind needs no tabs.
    const labels = this.labels();
    const tabs = [{ key: "all", label: "All", count: total, html: this.listHtml(this.items) }].concat(labels.length > 1
      ? labels.map(([label, count], i) => ({ key: `k${i}`, label, count, html: this.listHtml(this.items.filter((it) => it.kind_label === label)) }))
      : []);
    wrap.innerHTML = `
      <div class="cx-step">
        <div class="cx-step-body">
          <div class="cx-step-title"><strong>${this.esc(plural(total, "decision"))}</strong><span>${this.esc(oldestWords)}</span></div>
          ${data.error ? '<div class="cx-step-sub" role="status">Some decisions could not load</div>' : ""}
          ${late ? `<div class="cx-step-sub">${this.esc(plural(late, "decision"))} waiting 4 or more working days</div>` : ""}
        </div>
      </div>
      <div class="cx-queue">
        <div>${UI.tabs("decTabs", tabs, "all")}</div>
        <aside class="cx-detail" id="decDetail" aria-live="polite"></aside>
      </div>`;
    wrap.querySelectorAll("[data-idx]").forEach((el) => {
      const pick = () => this.select(Number(el.dataset.idx));
      el.addEventListener("click", (e) => { if (!e.target.closest("a")) pick(); });
      el.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
    });
    // a new tab shows its own first decision
    wrap.querySelectorAll('button[data-tabs="decTabs"]').forEach((tab) => tab.addEventListener("click", () => {
      const first = wrap.querySelector(`[data-tabs-panel="decTabs"][data-tab="${tab.dataset.tab}"] [data-idx]`);
      if (first) this.select(Number(first.dataset.idx), false);
    }));
    this.select(0, false);
  },

  /** One tab per label the person reads (two kinds with the same label share a tab), largest first. */
  labels() {
    const counts = new Map();
    this.items.forEach((i) => counts.set(i.kind_label, (counts.get(i.kind_label) || 0) + 1));
    return [...counts.entries()].sort((a, b) => b[1] - a[1]);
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

  /** One tab's queue, in age groups. Values are each row's own; no group total is added up here. */
  listHtml(rows) {
    if (!rows.length) return "";
    return `<div class="cx-queue-list" role="list">${this.GROUPS.map((g) => {
      const items = rows.filter((i) => g.test(Number(i.age_days) || 0));
      if (!items.length) return "";
      return `<div class="cx-queue-group ${g.cls}">${this.esc(g.title)} · ${this.esc(plural(items.length, "decision"))}</div>
        ${items.map((i) => this.row(i)).join("")}`;
    }).join("")}</div>`;
  },

  select(idx, load = true) {
    this.selected = this.items[idx] || null;
    document.querySelectorAll("#decWrap .cx-queue-row").forEach((el) => {
      const on = Number(el.dataset.idx) === idx;
      el.classList.toggle("is-selected", on);
      el.setAttribute("aria-current", String(on));
    });
    this.drawDetail(load);
  },

  row(item) {
    const idx = this.items.indexOf(item);
    const worth = item.value === null || item.value === undefined ? "" : UI.money(item.value);
    const n = Number(item.age_days) || 0;
    return `<div class="cx-queue-row" role="listitem" tabindex="0" data-idx="${idx}" aria-current="false">
      <span class="cx-bar"></span>
      <span><span class="cx-title">${this.esc(tidyMoney(item.what))}</span><span class="cx-sub">${this.esc([item.kind_label, this.detailWords(item)].filter(Boolean).join(" · "))}</span></span>
      <span class="cx-value">${worth ? this.esc(worth) : ""}</span>
      <span class="cx-due${n >= 4 ? " is-late" : ""}">${this.esc(this.ageWords(n))}</span>
    </div>`;
  },

  /**
   * The server's detail line. A proposal's "asked by" can carry a person's id instead of a name (the server looks the
   * id up as a person code); a bare number is shown as nothing rather than as "asked by 4".
   */
  detailWords(item) {
    const text = String(item.detail || "").trim();
    return /^asked by \d+$/i.test(text) ? "" : text;
  },

  /** True for the two kinds the person decides in this panel, not by leaving the page. */
  isApproval(item) {
    return item && (item.kind === "request_approval" || item.kind === "order_approval");
  },

  isProposal(item) {
    return !!item?.proposal_id && item.kind !== "award";
  },

  drawDetail(load = true) {
    const box = document.getElementById("decDetail");
    if (!box) return;
    const item = this.selected;
    if (!item) {
      box.innerHTML = `<div class="cx-empty-detail">Pick a decision on the left to see it here.</div>`;
      return;
    }
    const seq = ++this.detailSeq;
    this.record = null;
    this.proposal = null;
    this.detailError = "";
    const hasDetail = this.isApproval(item) || this.isProposal(item) || item.kind === "award";
    if (!load || !hasDetail) {
      box.innerHTML = this.detailHead(item) + this.fallbackBody(item, { load: hasDetail });
      box.querySelector("[data-review-decision]")?.addEventListener("click", () => this.drawDetail());
      return;
    }
    box.innerHTML = `${this.detailHead(item)}${UI.loadingState(3, "Loading decision details")}`;
    this.loadDetail(item, box, seq);
  },

  /** Read only what the owning record API gives; a failure here never hides the queue. */
  async loadDetail(item, box, seq) {
    let error = "";
    let record = null;
    let proposal = null;
    if (item.kind === "request_approval") {
      try {
        record = await API.getRequisition(item.record || item.what);
      } catch { error = "This request could not load."; }
    } else if (item.kind === "order_approval") {
      try {
        record = await API.getPurchaseOrder(item.record || item.what);
      } catch { error = "This order could not load."; }
    } else if (item.kind === "award") {
      try {
        record = await API.getJSON(`/api/rfqs/${encodeURIComponent(item.record || item.what)}`);
      } catch { error = "This award could not load."; }
    } else if (this.isProposal(item)) {
      try {
        const id = this.proposalId(item);
        proposal = item.proposal;
        if (!proposal) {
          const list = await API.getJSON(`/api/admin/proposals?status=pending&proposal_id=${encodeURIComponent(id)}`);
          proposal = (Array.isArray(list) ? list : []).find((p) => String(p.id) === id) || null;
        }
      } catch { error = "This proposal could not load."; }
    }
    if (seq !== this.detailSeq || document.getElementById("decDetail") !== box) return;
    this.record = record;
    this.proposal = proposal;
    if (error) this.detailError = error;
    else this.detailError = "";
    box.innerHTML = this.isApproval(item)
      ? this.detailHead(item) + (this.record && !this.record.error ? this.approvalBody(item) : this.fallbackBody(item))
      : this.detailHead(item) + this.fallbackBody(item);
    if (this.isApproval(item) && this.record && !this.record.error && this.canAct(item)) this.wireApproval(item);
    const recId = proposal?.payload?._recommendation_id;
    if (recId) {
      const target = box.querySelector("[data-decision-ai]");
      API.getJSON(`/api/ai/cards/${encodeURIComponent(recId)}`).then((card) => {
        if (target?.isConnected && seq === this.detailSeq) target.innerHTML = Why.card(card);
      }).catch(() => {});
    }
  },

  /** The small icon-and-kind line, and the one title, kept the same for every kind. */
  detailHead(item) {
    // a proposal's own summary is the full sentence; the inbox row carries its first 120 characters
    let title = (this.record && this.record.title) || (this.proposal && this.proposal.summary) || item.what;
    // the reason has its own row in the facts below; the heading keeps what is being decided
    if (this.proposal && this.proposal.payload && this.proposal.payload.reason) title = String(title).replace(/\s*Reason:.*$/s, "");
    title = tidyMoney(title);
    return `<div class="cx-eyebrow"><i class="ti ${this.ICON[item.kind] || "ti-inbox"}" aria-hidden="true"></i> ${this.esc(item.kind_label)}</div>
      <h2>${this.esc(title)}</h2>${this.readOnlyLink(item)}`;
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

  /** The record's own facts, then its one action bar. */
  approvalBody(item) {
    return this.recordFacts(item) + (item.kind === "request_approval"
      ? this.requestBody(this.record)
      : this.orderBody(this.record)) + (item.kind === "request_approval"
        ? this.requestBar(this.record) : this.orderBar(this.record));
  },

  /** A record we could not read, or a kind decided on its own screen: never an empty panel. */
  fallbackBody(item, { load = false } = {}) {
    const worth = item.value === null || item.value === undefined ? "" : UI.money(item.value);
    const n = Number(item.age_days) || 0;
    const link = this.decisionLink(item);
    return `
      ${this.detailError ? UI.callout("warning", "", `<p>${this.esc(this.detailError)} Open the record to decide.</p>`) : ""}
      <dl class="cx-dl">
        ${!this.isProposal(item) && item.record && item.record !== item.what ? `<dt>Record</dt><dd><span class="doc-no">${this.esc(item.record)}</span></dd>` : ""}
        ${this.detailRow(item)}
        ${worth ? `<dt>Value</dt><dd><strong>${this.esc(worth)}</strong></dd>` : ""}
        <dt>Waiting</dt><dd>${n >= 4 ? UI.pill(this.ageWords(n), "blocked") : this.esc(this.ageWords(n))}${item.since ? ` · since ${UI.date(item.since)}` : ""}</dd>
      </dl>
      ${this.proposalFacts(item)}
      <div data-decision-ai></div>
      ${item.kind === "award" ? this.awardWhy(this.record) : ""}
      <div class="cx-detail-actions">
        ${load ? '<button type="button" class="btn btn-primary" data-review-decision>Review decision</button>' : ""}
        <a class="btn${load ? "" : " btn-primary"}" href="${this.esc(link)}">Open to decide<i class="ti ti-arrow-right" aria-hidden="true"></i></a>
      </div>`;
  },

  awardWhy(rfq) {
    const award = rfq?.award_decision;
    if (!award) return "";
    return Why.render({
      title: "Award approval",
      reasons: [award.delegate_name || award.approver_name, award.band ? `Band ${award.band}` : "", award.rule],
    }) + Why.awards(award.supplier_recommendations, rfq.comparison?.lines);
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
    const no = r.id || item.record || item.what;
    const rows = [
      r.title && r.title !== no ? ["Record", `<span class="doc-no">${this.esc(no)}</span>`] : null,
      isRequest
        ? ["Raised by", this.esc(r.requested_by || "the requester")]
        : ["Supplier", this.esc(r.supplier || "")],
      isRequest && r.need_by ? ["Needed by", this.esc(UI.date(r.need_by))] : null,
      !isRequest && r.request_no ? ["Request", `<a class="doc-no" href="#/requisitions/${encodeURIComponent(r.request_no)}">${this.esc(r.request_no)}</a>`] : null,
      !isRequest && r.rfq_no ? ["Quotation", `<a class="doc-no" href="#/rfqs/${encodeURIComponent(r.rfq_no)}">${this.esc(r.rfq_no)}</a>`] : null,
      r.status ? ["Status", statusBadge(r.status)] : null,
      ["Open", `<a href="${this.esc(item.link || "#")}">${isRequest ? "Open the request" : "Open the order"}<i class="ti ti-arrow-right" aria-hidden="true"></i></a>`],
    ].filter(Boolean);
    return `<dl class="cx-dl">${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>`;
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
      const estimate = l.est_price !== undefined && l.est_price !== null ? UI.money(l.est_price) : "";
      return `<tr>
        <td>${this.esc(l.name)}<div class="cell-muted">${this.esc(l.est_source || "Not sourced yet")}${l.item_code ? ` · ${this.esc(l.item_code)}` : ""}</div></td>
        <td class="num">${this.esc(formatQty(l.qty))} <span class="cell-muted">${this.esc(l.uom || "")}</span></td>
        <td class="num">${this.esc(estimate)}${l.value ? `<div class="cell-muted">${this.esc(UI.money(l.value))} in all</div>` : ""}</td>
      </tr>`;
    });
    // the request API sends the requester's stored justification as `reason` (also `description`)
    const why = String(r.reason || r.description || "").trim();
    return `
      ${why ? `<p class="cell-muted u-mt-0 u-mb-3"><span class="u-strong">Why it is needed</span> ${this.esc(why)}</p>` : ""}
      ${this.lineTable(
        [{ label: "Item" }, { label: "Quantity", num: true }, { label: "Estimate", num: true }],
        rows,
        `<tr><td colspan="2">Estimated total</td><td class="num">${this.esc(UI.money(r.amount))}</td></tr>`,
      )}
      ${RequisitionsView.budgetSummary(r)}
      ${budgets.map((b) => this.budgetBox(b)).join("")}
      ${this.requestWhy(r)}`;
  },

  /**
   * The budget check as the server sent it: the budget, what requests and orders hold, what is spent, this request and
   * the share used after it (`used_pct`). Nothing is added up here; a "left after" figure waits for the API to send it.
   */
  budgetBox(b) {
    if (!b) return "";
    const used = b.used_pct === null || b.used_pct === undefined ? null : Number(b.used_pct);
    const row = (label, v, strong) => v === null || v === undefined || v === ""
      ? "" : `<dt>${label}</dt><dd>${strong ? "<strong>" : ""}${this.esc(UI.money(v))}${strong ? "</strong>" : ""}</dd>`;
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
      ${this.orderWhy(po)}
      ${Why.awards(po.supplier_recommendations)}
      ${po.hold_reason ? UI.callout("warning", "On hold until a person accepts the price", `<p>${this.esc(po.hold_reason)}</p>`) : ""}`;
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
    const amount = this.esc(UI.money(r.amount));
    return UI.decisionBar({
      label: "Approve or send this request back",
      note: `You are approving <strong>${amount}</strong>. Rejecting or returning it needs a reason, which is kept with the request.`,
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
        <button type="button" class="btn" id="decReqReturn"><i class="ti ti-arrow-back-up" aria-hidden="true"></i>Return for changes</button>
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
      note: `Version ${this.esc(po.version)} is on your desk, for ${this.esc(UI.money(po.total, true))}. Approving is recorded against this version; a revision since you opened it is refused.`,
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
      if (container) this.render(container);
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
