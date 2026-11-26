/**
 * The strip at the top of every case page: where this case is in the flow, and who acts next.
 *   Request > Approval > Price > Order > Receipt > Invoice > Payment
 * Steps before the current one are done, the current one is lit, the rest wait. Each page passes what it knows
 * (its status and who is being waited for); the wording of "who acts next" is decided here, once, so the pages agree.
 */
const FlowStrip = {
  STAGES: ["Request", "Approval", "Price", "Order", "Receipt", "Invoice", "Payment"],

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  /** stage: 0..6 is the current step, 7 means everything is done; stopped: a short word ("Rejected") when the case ended early */
  html({ stage, note, stopped }) {
    const steps = this.STAGES.map((name, i) => {
      const state = stopped && i === stage ? "stopped" : i < stage ? "done" : i === stage ? "current" : "todo";
      const mark = state === "done" ? "✓" : state === "stopped" ? "✕" : String(i + 1);
      return `<li class="fs-step fs-${state}"${state === "current" ? ' aria-current="step"' : ""}><span class="fs-dot">${mark}</span><span class="fs-name">${name}</span></li>`;
    }).join("");
    const text = stopped ? `${this.esc(stopped)}${note ? ` · ${this.esc(note)}` : ""}` : note ? this.esc(note) : "";
    return `<div class="flow-strip"><ol class="fs-steps" aria-label="Where this case is in the flow">${steps}</ol>${
      text ? `<div class="fs-note"><strong>${stage >= 7 ? "Done" : "Now"}:</strong> ${text}</div>` : ""
    }</div>`;
  },

  forRequisition(r) {
    const s = String(r.status || "").toLowerCase();
    if (r.purchase_order && !["rejected", "cancelled"].includes(s)) {
      return this.html({ stage: 3, note: `Order ${r.purchase_order.id} has been made` });
    }
    if (s === "draft") return this.html({ stage: 0, note: "A draft: the person who raised it submits it for approval" });
    if (s === "returned") return this.html({ stage: 0, note: "Sent back to the person who raised it for changes" });
    if (s === "pending" || s === "submitted") {
      return this.html({ stage: 1, note: r.waiting_for ? `Waiting for ${r.waiting_for} to approve` : "Waiting for an approver" });
    }
    if (s === "rejected") return this.html({ stage: 1, stopped: "Rejected", note: "Nothing will be bought for this request" });
    if (s === "cancelled") return this.html({ stage: 0, stopped: "Cancelled" });
    if (s === "approved") return this.html({ stage: 2, note: "Approved: a buyer finds a price (a contract price, or quotations from suppliers)" });
    return this.html({ stage: 2, note: "A buyer is finding a price" });
  },

  forRfq(r) {
    const s = String(r.status || "").toLowerCase();
    if (s.includes("award") || s === "closed") return this.html({ stage: 3, note: "Awarded: the order is made from the chosen quotations" });
    if (s === "draft") return this.html({ stage: 2, note: "Not sent yet: a buyer sends the request for quotation to the suppliers" });
    return this.html({ stage: 2, note: "Waiting for the suppliers' quotations; the buyer compares them and awards" });
  },

  /** `note` is the page's own sentence when it knows more than this file does (the order page's dates and reasons). */
  forOrder(o, note = "") {
    const s = String(o.status || "").toLowerCase();
    const at = (stage, stopped, fallback) => this.html({ stage, stopped, note: note || fallback });
    if (o.hold_reason && ["pending", "submitted", "draft", "approved"].includes(s)) {
      return at(3, "", "Held until an approver accepts the price or contract limit");
    }
    if (s === "draft") return at(3, "", "Being prepared by the buyer");
    if (s === "pending" || s === "submitted") {
      return at(3, "", o.waiting_for ? `Waiting for ${o.waiting_for} to approve the order` : "Waiting for an approver");
    }
    if (s === "approved") return at(3, "", "Approved: a buyer sends it to the supplier");
    if (s === "sent") return at(3, "", "Sent: waiting for the supplier to confirm and give a delivery date");
    if (s === "acknowledged") return at(4, "", "Confirmed: waiting for the goods to arrive at the store");
    if (s === "part_received" || s === "part received") return at(4, "", "Part of the goods have arrived: the store receives the rest");
    if (s === "received") return at(5, "", "Goods received: waiting for the supplier's invoice");
    if (s === "closed") return at(7, "", "Received, invoiced and paid");
    if (s === "cancelled" || s === "rejected") return at(3, s === "rejected" ? "Rejected" : "Cancelled", "");
    return at(3, "", "");
  },

  forInvoice(i) {
    const s = String(i.status || "").toLowerCase();
    if (s === "paid") return this.html({ stage: 7, note: "Paid" });
    if (s === "approved") return this.html({ stage: 6, note: "Matched and approved: finance puts it in the next payment run" });
    if (s === "blocked") return this.html({ stage: 5, note: "Blocked by the match: accounts fixes it, or asks another person to release it" });
    if (s === "cancelled") return this.html({ stage: 5, stopped: "Cancelled" });
    return this.html({ stage: 5, note: "Being matched to the order and the goods received" });
  },

  forRun(r) {
    const s = String(r.status || "").toLowerCase();
    if (s === "paid") return this.html({ stage: 7, note: "The bank has paid; the suppliers have their payment advice" });
    if (s === "proposed") return this.html({ stage: 6, note: "Waiting for the person the rule names to approve the run, with a code" });
    if (s === "approved") return this.html({ stage: 6, note: "Approved: finance makes the bank file" });
    if (s === "file_generated") return this.html({ stage: 6, note: "Bank file made: each payment is recorded, and the bank statement settles it" });
    if (s === "rejected" || s === "cancelled") return this.html({ stage: 6, stopped: s === "rejected" ? "Rejected" : "Cancelled" });
    return this.html({ stage: 6 });
  },

  // ---- plan to RFQ: the same strip on the tracker and on every record in the chain -----------------

  /** The plan strip's styles, once, so this file owns its look without another stylesheet. */
  ensureStyles() {
    if (document.getElementById("planStripStyles")) return;
    const style = document.createElement("style");
    style.id = "planStripStyles";
    style.textContent = `
      .plan-strip { margin: 0 0 var(--space-4); background: var(--color-surface); border: 1px solid var(--color-border);
        border-radius: var(--radius-lg); box-shadow: var(--shadow-sm); overflow: hidden; }
      .plan-strip-bare { margin: 0; border: 0; box-shadow: none; border-radius: 0; background: transparent; }
      .pfs-head { display: flex; justify-content: space-between; gap: var(--space-3); align-items: baseline;
        padding: 10px var(--space-4) 0; font-size: var(--text-sm); color: var(--color-text-muted); }
      .pfs-head strong { color: var(--color-text); font-weight: var(--weight-semibold); }
      .pfs-stages { list-style: none; margin: 0; padding: var(--space-2) var(--space-3) var(--space-3);
        display: flex; overflow-x: auto; }
      .pfs-step { flex: 1 1 0; min-width: 112px; position: relative; }
      .pfs-step + .pfs-step { border-left: 1px dashed var(--color-border); }
      .pfs-link { display: flex; flex-direction: column; gap: 1px; padding: 5px 10px; text-decoration: none;
        color: var(--color-text-muted); border-radius: var(--radius-md); }
      .pfs-link:hover { background: var(--color-hover); color: var(--color-text); }
      .pfs-link:focus-visible { outline: 2px solid var(--color-focus); outline-offset: 2px; }
      .pfs-dot { width: 22px; height: 22px; border-radius: 50%; display: inline-flex; align-items: center;
        justify-content: center; font-size: 11px; font-weight: var(--weight-semibold);
        border: 2px solid var(--color-border-strong); background: var(--color-surface); color: var(--color-text-muted); }
      .pfs-name { font-size: var(--text-sm); font-weight: var(--weight-semibold); color: var(--color-text-secondary);
        white-space: nowrap; }
      .pfs-meta { font-size: var(--text-xs); color: var(--color-text-muted); white-space: nowrap;
        overflow: hidden; text-overflow: ellipsis; max-width: 160px; }
      .pfs-done .pfs-dot { background: var(--color-success); border-color: var(--color-success); color: #fff; }
      .pfs-waiting .pfs-dot { background: var(--color-warning); border-color: var(--color-warning); color: #fff; }
      .pfs-waiting .pfs-name { color: var(--color-warning-text); }
      .pfs-blocked .pfs-dot { background: var(--color-danger); border-color: var(--color-danger); color: #fff; }
      .pfs-blocked .pfs-name { color: var(--color-danger-text); }
      .pfs-current .pfs-link { background: var(--color-primary-soft); box-shadow: inset 0 0 0 1px #C9D7F5; }
      .pfs-note { padding: 8px var(--space-4); border-top: 1px solid var(--color-border);
        background: var(--color-surface-muted); font-size: var(--text-sm); color: var(--color-text-secondary); }
      .pfs-note strong { color: var(--color-text); }
      .pfs-note .trace-link { color: var(--color-link); margin-left: 6px; }
      .trace-link { color: var(--color-link); text-decoration: none; font-size: var(--text-sm); }
      .trace-link:hover { text-decoration: underline; }
      .trace-panel { position: fixed; top: 0; right: 0; bottom: 0; width: min(440px, 92vw); z-index: 60;
        background: var(--color-surface); box-shadow: var(--shadow-lg); display: flex; flex-direction: column; }
      .trace-panel-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px;
        padding: var(--space-4); border-bottom: 1px solid var(--color-border); }
      .trace-panel-body { overflow-y: auto; padding: var(--space-3) var(--space-4); }
      .trace-row { display: flex; gap: 10px; align-items: flex-start; padding: 8px 0;
        border-bottom: 1px solid var(--color-border); text-decoration: none; color: inherit; }
      .trace-row:last-child { border-bottom: 0; }
      .trace-row:hover { background: var(--color-hover); }
      .trace-row.is-current { background: var(--color-primary-soft); border-radius: var(--radius-md); padding-left: 8px; }
      .trace-row .pfs-dot { margin-top: 1px; }
      .trace-when { font-size: var(--text-xs); color: var(--color-text-muted); }
      .trace-overlay { position: fixed; inset: 0; background: rgba(16, 24, 40, 0.35); z-index: 59; }
    `;
    document.head.appendChild(style);
  },

  /** One plan-to-RFQ stage as a dot, its name and its record (both shapes: /api/trace/plan and /api/trace/chain). */
  planStage(st, index) {
    const state = String(st.state || st.status || "todo");
    const key = String(st.key || "");
    const name = st.name || planStageName(key);
    const no = st.no ? String(st.no) : "";
    // a stage waiting on a person leads with the person's name (the record number is in the tooltip and the link)
    const meta = (state === "waiting" ? [st.who, no] : [no, st.who]).filter(Boolean).join(" · ");
    const mark = state === "done" ? "✓" : state === "blocked" ? "✕" : String(index + 1);
    const href = st.href || (PLAN_STAGES.find((s) => s.key === key) || {}).screen || "#/plan-tracker";
    const title = `${name}${st.detail ? `: ${st.detail}` : ""}${st.at ? ` · ${formatDate(st.at)}` : ""}`;
    return `<li class="pfs-step pfs-${escapeHtml(state)}${st.current ? " pfs-current" : ""}">
      <a class="pfs-link" href="${escapeHtml(href)}" title="${escapeHtml(title)}">
        <span class="pfs-dot" aria-hidden="true">${mark}</span>
        <span class="pfs-name">${escapeHtml(name)}</span>
        <span class="pfs-meta">${escapeHtml(meta || PLAN_STATE_WORDS[state] || "")}</span>
      </a></li>`;
  },

  /**
   * The plan-to-RFQ strip: seven stages from ERP sync to the RFQ, each opening its record. `note` is the sentence
   * under it (who it waits on); `trace` adds the "Full trace" link for a record on the chain.
   */
  plan({ stages = [], title = "", note = "", current = "", trace = null, label = "Plan to RFQ", bare = false } = {}) {
    this.ensureStyles();
    const items = (stages || []).map((st, i) => this.planStage({ ...st, current: st.current || st.key === current }, i)).join("");
    return `
      <div class="plan-strip${bare ? " plan-strip-bare" : ""}">
        ${title ? `<div class="pfs-head"><span>${escapeHtml(label)} · <strong>${escapeHtml(title)}</strong></span></div>` : ""}
        <ol class="pfs-stages" aria-label="Plan to RFQ">${items}</ol>
        ${note || trace
          ? `<div class="pfs-note"><strong>Now:</strong> ${escapeHtml(note)}${trace ? ` <a href="#" class="trace-link" data-trace-kind="${escapeHtml(trace.kind)}" data-trace-no="${escapeHtml(trace.no)}">Full trace</a>` : ""}</div>`
          : ""}
      </div>`;
  },

  /** On a record: fetch its chain and put the strip at the top of the page; a record off the plan shows nothing. */
  async planFor(kind, no, mount, { note = "", trace = true } = {}) {
    const box = typeof mount === "string" ? document.getElementById(mount) : mount;
    if (!box) return;
    try {
      // "soft": a record off the plan line is the ordinary case, so it is answered with an empty chain, not a 404
      const chain = await API.getJSON(
        `/api/trace/chain/${encodeURIComponent(kind)}/${encodeURIComponent(no)}?soft=true`,
      );
      if (!document.body.contains(box)) return;
      if (!(chain.rows || []).length) {
        box.innerHTML = ""; // not on a plan line (an ordinary request): the request strip is the whole story
        return;
      }
      const current = (chain.rows || []).find((r) => r.current);
      box.innerHTML = this.plan({
        stages: chain.rows || [],
        title: chain.title,
        current: current ? current.kind : kind,
        note: note || (current ? `${current.label}${current.who ? ` · waiting for ${current.who}` : ""}` : ""),
        trace: trace ? { kind, no } : null,
      });
      if (typeof Trace !== "undefined") Trace.wire(box);
    } catch {
      box.innerHTML = ""; // not on a plan line (an ordinary request): the request strip is the whole story
    }
  },

  /** "What's next" after an action: the server's plain sentence and a button to the next screen. */
  async next(kind, no, mount) {
    const box = typeof mount === "string" ? document.getElementById(mount) : mount;
    if (!box) return;
    try {
      // "soft": most records are not on a plan line, and that is not a failure (see planFor)
      const n = await API.getJSON(`/api/trace/next/${encodeURIComponent(kind)}/${encodeURIComponent(no)}?soft=true`);
      if (!document.body.contains(box)) return;
      if (!n || !n.message) {
        box.innerHTML = ""; // nothing follows a record that is not on a plan
        return;
      }
      box.innerHTML = `<div class="next-up" role="status"><strong>Next:</strong> ${escapeHtml(n.message)}
        <div style="margin-top:8px;"><a class="btn btn-primary btn-sm" href="${escapeHtml(n.screen)}">${escapeHtml(n.label)}<i class="ti ti-arrow-right" aria-hidden="true"></i></a></div></div>`;
    } catch {
      box.innerHTML = "";
    }
  },
};

/** The one place a screen asks "what happens next": UIFlow.next(kind, no, mount). */
const UIFlow = { next: (kind, no, mount) => FlowStrip.next(kind, no, mount) };
