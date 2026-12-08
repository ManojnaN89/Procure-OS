/**
 * One decision as a full page, the same layout for every type: a sticky bar (Approve, Return, Reject, Next decision), the
 * rule that put it with you, up to four facts, flags only when something is wrong, then tabs for the type.
 *
 * The header (why, facts, flags, who may do what) is GET /api/approvals/decision/{type}/{ref}; the tabs come from the
 * documents' own routes. Deciding goes to the documents' own approve, reject and return routes (or the proposal's); nothing
 * here decides who may act.
 */
const DecisionPage = {
  esc: escapeHtml,

  async render(container, params = {}) {
    UI.loadStyles("css/decision-page.css");
    const type = params.workSection;
    const ref = params.id;
    container.innerHTML = `<div class="dec-page">${UI.loadingState(5, "Loading the decision…")}</div>`;
    const page = container.querySelector(".dec-page");
    let head;
    try {
      head = await API.getJSON(`/api/approvals/decision/${encodeURIComponent(type)}/${encodeURIComponent(ref)}`);
    } catch (error) {
      page.innerHTML = this.gone(error);
      return;
    }
    if (!page.isConnected) return;
    this.head = head;
    this.href = `#/decision/${type}/${ref}`;
    let tabs;
    try {
      tabs = await this.tabsFor(head);
    } catch {
      tabs = [{ key: "details", label: "Details", html: UI.errorState({ title: "The details could not load" }) }];
    }
    if (!page.isConnected) return;
    page.innerHTML = this.bar(head) + this.top(head) + (tabs.length ? `<section class="dec-tabs">${UI.tabs("decTabs", tabs, tabs[0].key)}</section>` : "");
    tabs.forEach((tab) => tab.after?.(page));
    this.wire(page, head);
  },

  gone(error) {
    const text = error?.status === 404 ? "This decision is not waiting for you." : "This decision could not load.";
    return `<div class="dec-bar"><a class="dec-back" href="#/approvals/decisions">‹ Approvals</a></div>${UI.emptyState({ title: text })}`;
  },

  // ---- the page's top ------------------------------------------------------------------------------------------

  bar(head) {
    const can = head.can || {};
    const blocked = head.flags?.[0]?.text || "";
    const next = head.next ? `<a class="btn" href="${this.esc(head.next)}">Next decision ›</a>` : "";
    return `<div class="dec-bar" role="group" aria-label="Decision">
      <a class="dec-back" href="#/approvals/decisions">‹ Approvals</a><span class="dec-grow"></span>
      <button type="button" class="btn btn-primary" data-decide="approve"${can.approve ? "" : ` disabled title="${this.esc(blocked)}"`}>Approve</button>
      ${can.return ? '<button type="button" class="btn" data-decide="return">Return</button>' : ""}
      ${can.reject ? '<button type="button" class="btn" data-decide="reject">Reject</button>' : ""}
      ${next}<span class="dec-pos">${head.position} of ${head.of}</span></div>`;
  },

  fact(f) {
    const value = f.money != null ? UI.compactMoney(f.money) : f.date ? this.esc(UI.date(f.date)) : this.esc(f.text || "—");
    return `<div class="dec-fact${f.tone ? ` is-${this.esc(f.tone)}` : ""}"><small>${this.esc(f.label)}</small><b>${value}</b>
      <span>${f.sub ? this.esc(UI.displayText(f.sub)) : "&nbsp;"}</span></div>`;
  },

  top(head) {
    const flags = head.flags.map((f) => `<div class="dec-flag is-${this.esc(f.tone)}" role="note"><i aria-hidden="true"></i>${this.esc(UI.displayText(f.text))}</div>`).join("");
    return `<div class="dec-title"><h1>${this.esc(UI.displayText(head.title))}</h1><span class="dec-who">${this.esc(head.who)}</span></div>
      <p class="dec-why">With you because: <b>${this.esc(UI.displayText(head.why))}</b></p>
      <div class="dec-facts" style="--n:${head.facts.length}">${head.facts.map((f) => this.fact(f)).join("")}</div>${flags}`;
  },

  // ---- tabs per type ------------------------------------------------------------------------------------------

  async tabsFor(head) {
    const build = { requisition: "requisitionTabs", purchase_order: "orderTabs", award: "awardTabs", budget_change: "budgetTabs",
      supplier: "supplierTabs", stock_check: "stockTabs" }[head.type] || "proposalTabs";
    return this[build](head);
  },

  table(label, cols, rows, foot = "") {
    const head = cols.map(([text, cls]) => `<th scope="col"${cls ? ` class="${cls}"` : ""}>${text}</th>`).join("");
    return `<div class="card dec-card"><div class="table-wrap"><table class="data-table" aria-label="${this.esc(label)}"><thead><tr>${head}</tr></thead>
      <tbody>${rows || `<tr><td colspan="${cols.length}" class="cell-muted">Nothing here.</td></tr>`}</tbody>${foot}</table></div></div>`;
  },

  money(value) {
    return UI.money(value, true);
  },

  qty(value, uom) {
    return this.esc(UI.quantity(value, uom));
  },

  files(list) {
    const kb = (size) => (size >= 1048576 ? `${(size / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(size / 1024))} KB`);
    return list.length ? `<div class="card dec-card"><ul class="u-list dec-files">${list.map((f) => `<li><a href="/api/files/${this.esc(f.id)}" download>${this.esc(f.name)}</a>
      <span class="cell-muted">${this.esc(kb(f.size))}</span></li>`).join("")}</ul></div>` : UI.recordEmpty("No files attached.");
  },

  history(events, empty = "Nothing has happened yet.") {
    return DocTimeline.table(events.map((e) => ({ ...e, automated: e.who === "Automated action" })), empty);
  },

  timelineTab(path, empty, ref) {
    return { html: '<div data-dec-timeline></div>', after: (page) => DocTimeline.mount(page.querySelector("[data-dec-timeline]"), path, empty, ref) };
  },

  async requisitionTabs(head) {
    const r = await API.getJSON(`/api/requisitions/${encodeURIComponent(head.ref)}`);
    const lines = (r.lines || []).filter((l) => l.status !== "cancelled");
    const basis = (source) => RequisitionTabs.estimateBasis(source);
    const rows = lines.map((l) => `<tr><td class="cell-muted">${l.line_no}</td><td>${this.esc(l.name || "Item")}</td><td>${this.qty(l.qty, l.uom)}</td>
      <td class="num">${l.est_price != null ? this.money(l.est_price) : "—"}</td><td>${this.esc(basis(l.est_source))}</td>
      <td class="num">${this.money(l.value)}</td></tr>`).join("");
    const foot = `<tfoot><tr><td></td><td>Total estimate</td><td></td><td></td><td></td><td class="num">${this.money(r.amount)}</td></tr></tfoot>`;
    const events = (r.page?.history || []).filter((e) => !e.now).map((e) => ({ at: e.at, who: e.by || "", what: [e.title, e.detail].filter(Boolean).join(" · ") }));
    const rfqs = (r.related_documents || []).filter((d) => /^RFQ-/.test(d.no));
    const tabs = [
      { key: "items", label: "Items", count: lines.length, html: this.table("Items", [["#"], ["Item"], ["Qty"], ["Rate", "num"], ["Reference"], ["Amount", "num"]], rows, foot) },
    ];
    if (rfqs.length) {
      tabs.push({ key: "quotes", label: "Quotes", count: rfqs.length, html: this.table("Quotation requests", [["Doc no"], ["Status"]],
        rfqs.map((d) => `<tr><td><a href="#/rfqs/${encodeURIComponent(d.no)}">${this.esc(d.no)}</a></td><td>${this.esc(UI.sentenceCase(String(d.status || "").replaceAll("_", " ")))}</td></tr>`).join("")) });
    }
    tabs.push({ key: "attachments", label: "Attachments", count: (r.attachments || []).length, html: this.files(r.attachments || []) },
      { key: "history", label: "History", html: this.history(events) });
    return tabs;
  },

  varianceCell(line) {
    const v = line.variance;
    if (!v) return '<span class="cell-muted">—</span>';
    const amount = Number(v.per_unit) * Number(v.qty);
    const sign = Number(v.pct) > 0 ? "+" : Number(v.pct) < 0 ? "−" : "";
    const words = { last_paid: `last price paid ${UI.money(v.reference_price)}${v.reference_on ? ` on ${UI.date(v.reference_on)}` : ""}`,
      contract: `contract rate ${UI.money(v.reference_price)}`, estimate: `estimate ${UI.money(v.reference_price)}` }[v.kind] || `reference ${UI.money(v.reference_price)}`;
    const tone = Number(v.pct) > 0 ? "dec-up" : Number(v.pct) < 0 ? "dec-down" : "";
    return `<span class="${tone}">${sign}${UI.compactMoneyText(Math.abs(amount))} · ${sign}${Math.abs(Number(v.pct))}%</span><div class="cell-muted">vs ${this.esc(words)}</div>`;
  },

  async orderTabs(head) {
    const po = await API.getJSON(`/api/purchase-orders/${encodeURIComponent(head.ref)}`);
    const lines = (po.lines || []).filter((l) => l.status !== "cancelled");
    const rows = lines.map((l) => `<tr><td class="cell-muted">${l.line_no}</td><td>${this.esc(l.name || "Item")}</td><td>${this.qty(l.qty, l.uom)}</td>
      <td class="num">${this.money(l.unit_price)}</td><td class="num">${this.money(l.taxable)}</td><td>${this.varianceCell(l)}</td></tr>`).join("");
    const half = Number(lines[0]?.gst_rate || 0) / 2;
    const tax = (label, value) => (Number(value) ? `<tr><td></td><td>${label}</td><td></td><td></td><td class="num">${this.money(value)}</td><td></td></tr>` : "");
    const foot = `<tfoot><tr><td></td><td>Taxable value</td><td></td><td></td><td class="num">${this.money(po.taxable)}</td><td></td></tr>
      ${tax(`CGST ${half}%`, po.cgst)}${tax(`SGST ${half}%`, po.sgst)}${tax(`IGST ${half * 2}%`, po.igst)}
      <tr class="dec-total"><td></td><td>Total incl. GST</td><td></td><td></td><td class="num">${this.money(po.total)}</td><td></td></tr></tfoot>`;
    const offers = new Map();
    for (const rec of po.supplier_recommendations || []) for (const o of rec.explanation?.offers || []) {
      if (!offers.has(o.supplier_code) || o.recommended) offers.set(o.supplier_code, o);
    }
    const list = [...offers.values()].sort((a, b) => (a.rank || 99) - (b.rank || 99));
    const lead = list.find((o) => o.recommended);
    const summary = list.length ? `<p class="dec-line">${plural(list.length, "quote")}${lead ? ` · ${this.esc(lead.name)} ranked first` : ""}</p>` : "";
    const quotes = list.length ? summary + this.table("Quotes", [["Supplier"], ["Total cost", "num"], ["Delivery"], ["Payment terms"], ["Score", "num"]], list.map((o) =>
      `<tr${o.recommended ? ' class="is-best"' : ""}><td>${this.esc(o.name)}${o.recommended ? ' <span class="pill pill-done pill-no-dot">Chosen</span>' : ""}</td>
      <td class="num">${UI.compactMoney(o.cost)}</td><td>${this.esc(o.delivery || "—")}</td><td>${this.esc(o.payment || "—")}</td><td class="num">${this.esc(o.score || "—")}</td></tr>`).join(""))
      : UI.recordEmpty(po.contract_code ? `Priced from contract ${po.contract_code}; no quotes were asked.` : "No quotes are recorded for this order.");
    const files = await this.requestFiles(po.request_nos || []);
    return [
      { key: "items", label: "Items", count: lines.length, html: this.table("Items", [["#"], ["Item"], ["Qty"], ["Rate", "num"], ["Amount", "num"], ["Price variance"]], rows, foot) },
      { key: "quotes", label: "Quotes", count: list.length || null, html: quotes },
      { key: "attachments", label: "Attachments", count: files.length, html: this.files(files) },
      { key: "history", label: "History", ...this.timelineTab(`/api/purchase-orders/${encodeURIComponent(po.id)}/timeline`, "Nothing has happened to this order yet.", po.id) },
    ];
  },

  async requestFiles(numbers) {
    const found = await Promise.all(numbers.slice(0, 3).map((no) => API.getJSON(`/api/requisitions/${encodeURIComponent(no)}`).then((r) => r.attachments || []).catch(() => [])));
    return found.flat();
  },

  async awardTabs(head) {
    const rfq = await API.getJSON(`/api/rfqs/${encodeURIComponent(head.ref)}`);
    const cmp = rfq.comparison || { suppliers: [], lines: [] };
    const chosen = new Set(head.chosen_suppliers || []);
    const failures = new Map();
    const scores = new Map();
    for (const line of cmp.lines || []) for (const o of line.offers || []) {
      const bad = (o.checks || []).filter((c) => c.pass === false).map((c) => c.detail || c.name);
      if (bad.length) failures.set(o.supplier_code, [...new Set([...(failures.get(o.supplier_code) || []), ...bad])]);
      if (o.score != null) scores.set(o.supplier_code, o.score);
    }
    const quoted = (cmp.suppliers || []).filter((s) => s.quote_no);
    const rows = quoted.map((s) => {
      const bad = failures.get(s.code) || [];
      const tags = [chosen.has(s.code) ? '<span class="pill pill-info pill-no-dot">Chosen</span>' : "",
        s.code === cmp.recommended_supplier ? '<span class="pill pill-done pill-no-dot">Recommended</span>' : ""].filter(Boolean).join(" ");
      const met = s.must_total != null ? `${s.must_met} of ${s.must_total} met` : "—";
      return `<tr${bad.length && chosen.has(s.code) ? ' class="is-bad"' : ""}><td>${this.esc(s.name)} ${tags}</td><td class="num">${UI.compactMoney(s.total_compared)}</td>
        <td>${s.delivery_date ? this.esc(UI.date(s.delivery_date)) : "—"}</td><td>${s.payment_days != null ? `Net ${s.payment_days} days` : "—"}</td>
        <td><span class="${bad.length ? "dec-bad" : "dec-good"}">${this.esc(met)}</span>${bad.map((b) => `<div class="dec-bad">${this.esc(UI.displayText(b))}</div>`).join("")}</td>
        <td class="num">${this.esc(scores.get(s.code) || "—")}</td></tr>`;
    }).join("");
    const failing = (head.failed || []).length;
    const summary = `<p class="dec-line">${plural(quoted.length, "quote")}${failing ? ` · the chosen supplier fails ${plural(failing, "must-have")}` : ""}</p>`;
    const lines = (rfq.lines || []).map((l) => {
      const pick = (l.offers || []).find((o) => chosen.has(o.supplier_code));
      const reference = Number(l.estimate) || 0;
      const rate = pick ? Number(pick.net_price) : null;
      const gap = pick && reference ? ((Number(pick.value) - reference) / reference) * 100 : null;
      return `<tr><td class="cell-muted">${l.rfq_line_no ?? l.line_no}</td><td>${this.esc(l.name)}</td><td>${this.qty(l.qty, l.uom)}</td>
        <td class="num">${rate != null ? this.money(pick.net_price) : "—"}</td><td class="num">${pick ? this.money(pick.value) : "—"}</td>
        <td>${gap == null ? "—" : `<span class="${gap > 0 ? "dec-up" : "dec-down"}">${gap > 0 ? "+" : "−"}${Math.abs(gap).toFixed(1)}%</span>`}
        <div class="cell-muted">vs ${this.esc(RequisitionTabs.estimateBasis(l.estimate_source) || "estimate")} ${this.money(l.estimate)}</div></td></tr>`;
    }).join("");
    const files = await this.requestFiles(rfq.request_no ? [rfq.request_no] : []);
    return [
      { key: "quotes", label: "Quotes", count: quoted.length, html: summary + this.table("Quotes", [["Supplier"], ["Total cost (delivered)", "num"], ["Delivery"], ["Payment terms"], ["Must-haves (met of total)"], ["Score", "num"]], rows) },
      { key: "items", label: "Items", count: (rfq.lines || []).length, html: this.table("Items", [["#"], ["Item"], ["Qty"], ["Rate", "num"], ["Amount", "num"], ["Price variance"]], lines) },
      { key: "attachments", label: "Attachments", count: files.length, html: this.files(files) },
      { key: "history", label: "History", ...this.timelineTab(`/api/rfqs/${encodeURIComponent(rfq.id)}/timeline`, "Nothing has happened to this request yet.", rfq.id) },
    ];
  },

  budgetTabs(head) {
    const usage = head.usage.map((u) => `<tr><td>${this.esc(u.label)}</td><td class="num">${this.money(u.budget)}</td><td class="num">${this.money(u.spent)}</td>
      <td class="num">${this.money(u.committed)}</td><td class="num">${this.money(u.available)}</td><td class="num">${this.esc(u.used_pct)}%</td></tr>`).join("");
    const held = head.held_orders.map((o) => `<tr><td><a href="#/purchase-orders/${encodeURIComponent(o.no)}">${this.esc(o.no)}</a></td><td>${this.esc(UI.date(o.since))}</td>
      <td class="num">${UI.compactMoney(o.amount)}</td></tr>`).join("");
    return [
      { key: "usage", label: "Usage", html: this.table("Usage", [[this.esc(head.facts[0].text || "Budget")], ["Budget", "num"], ["Actual", "num"], ["Committed", "num"], ["Available", "num"], ["Used", "num"]], usage) },
      { key: "hold", label: "Orders on hold", count: head.held_orders.length, html: this.table("Orders on hold", [["Doc no"], ["Waiting since"], ["Amount", "num"]], held) },
      { key: "history", label: "History", html: this.history(head.history) + (head.reason ? `<p class="dec-line">Reason: ${this.esc(head.reason)}</p>` : "") },
    ];
  },

  supplierTabs(head) {
    const checks = head.checks.map((c) => `<span class="pill ${c.pass ? "pill-done" : "pill-blocked"} pill-no-dot">${this.esc(c.label)} ${c.pass ? "passed" : "failed"}</span>`).join(" ");
    const docs = head.documents.map((d) => `<tr><td>${this.esc(d.type)}</td><td>${d.verified ? UI.pill("Verified", "done", { dot: false }) : UI.pill("Not verified", "waiting", { dot: false })}</td>
      <td>${this.esc(d.number || "—")}</td><td>${d.expires_on ? this.esc(UI.date(d.expires_on)) : "—"}</td></tr>`).join("");
    return [
      { key: "documents", label: "Documents", count: head.documents.length, html: `<p class="dec-checks">${checks}</p>` + this.table("Documents", [["Document"], ["Status"], ["Number"], ["Expires"]], docs) },
      { key: "history", label: "History", html: `<p class="dec-line"><a href="#/supplier-checks?supplier=${encodeURIComponent(head.supplier_code)}">Open the supplier's checks</a></p>` },
    ];
  },

  async stockTabs(head) {
    const check = await API.getJSON(`/api/store-checks/${encodeURIComponent(head.ref)}`);
    const rows = (check.lines || []).map((l, i) => {
      const short = Number(l.uncovered) > 0;
      return `<tr><td class="cell-muted">${i + 1}</td><td>${this.esc(l.item_name || l.item_code)}</td><td class="num">${this.qty(l.need_qty, l.uom)}</td>
        <td class="num">${this.qty(l.usable, l.uom)}</td><td class="num">${this.qty(l.from_stock, l.uom)}</td>
        <td class="num ${short ? "dec-bad" : ""}">${short ? this.qty(l.uncovered, l.uom) : "—"}</td><td>${l.need_by ? this.esc(UI.date(l.need_by)) : "—"}</td></tr>`;
    }).join("");
    const why = `<p class="dec-line"><button type="button" class="btn-link" data-why aria-expanded="false">Why?</button></p><div data-why-body hidden>${UI.stockInsight(check)}</div>`;
    return [
      { key: "lines", label: "Lines", count: (check.lines || []).length, html: this.table("Lines", [["#"], ["Item"], ["Needed", "num"], ["In stock", "num"], ["Set aside", "num"], ["Short", "num"], ["Due date"]], rows) + why },
      { key: "history", label: "History", html: this.history(head.history || []) },
    ];
  },

  proposalTabs(head) {
    return [
      { key: "details", label: "Details", html: `<div class="card dec-card"><p class="dec-line">${this.esc(UI.displayText(head.summary || ""))}</p></div>` },
      { key: "history", label: "History", html: this.history([{ at: null, who: head.who.replace(/^Raised by /, ""), what: "Proposed" }]) },
    ];
  },

  // ---- deciding -----------------------------------------------------------------------------------------------

  wire(page, head) {
    page.addEventListener("click", (event) => {
      const decide = event.target.closest("[data-decide]");
      if (decide && !decide.disabled) { this.decide(decide.dataset.decide, decide); return; }
      const why = event.target.closest("[data-why]");
      if (why) {
        const body = page.querySelector("[data-why-body]");
        body.hidden = !body.hidden;
        why.setAttribute("aria-expanded", String(!body.hidden));
      }
    });
  },

  /** What each verb posts to, by type. Approve may ask for a reason (awards), a code (large orders) or a plain confirm. */
  route(head, verb) {
    const ref = encodeURIComponent(head.ref);
    const v = head.version != null ? { version: head.version } : {};
    const proposal = head.proposal_id != null ? `/api/admin/proposals/${encodeURIComponent(head.proposal_id)}` : null;
    switch (head.type) {
      case "requisition": return { path: `/api/requisitions/${ref}/${verb}`, body: (text) => (verb === "approve" ? { comment: text } : { reason: text }) };
      case "purchase_order": return { path: `/api/purchase-orders/${ref}/${verb === "return" ? "send-back" : verb}`, body: (text, code) => (verb === "approve" ? { ...v, comment: text, ...(code ? { code } : {}) } : { ...v, reason: text }) };
      case "award": return proposal ? { path: `${proposal}/${verb}`, body: (text) => (verb === "approve" ? { note: text } : { reason: text }) }
        : { path: `/api/rfqs/${ref}/award/${verb}`, body: (text) => (verb === "approve" ? { note: text } : { reason: text }) };
      case "stock_check": return { path: `/api/store-checks/${ref}/${verb === "return" ? "send-back" : verb === "approve" ? "confirm" : verb}`, body: (text) => (verb === "approve" ? {} : { reason: text }) };
      case "supplier": return { path: "/api/supplier-onboarding/activate", body: (text) => ({ supplier_codes: [head.supplier_code], reason: text || "Approved from the approval inbox" }) };
      default: return { path: `${proposal}/${verb}`, body: (text) => (verb === "approve" ? { note: text || null } : { reason: text }) };
    }
  },

  async decide(verb, button) {
    const head = this.head;
    const needsReason = verb !== "approve" || head.needs_reason;
    const code = verb === "approve" && head.needs_code;
    const title = { approve: `Approve ${head.doc_no}?`, return: `Return ${head.doc_no}?`, reject: `Reject ${head.doc_no}?` }[verb];
    const result = await this.ask({
      title, verb, needsReason, code, orderId: head.ref,
      extra: head.type === "award" && verb === "approve" ? this.awardSummary(head) : "",
      label: verb === "approve" ? (head.needs_reason ? "Your reason" : "Note (optional)") : "Reason",
      confirm: { approve: "Approve", return: "Return", reject: "Reject" }[verb],
    });
    if (!result) { button.focus(); return; }
    const route = this.route(head, verb);
    const res = await API.postJSON(route.path, route.body(result.text, result.code));
    if (!res.ok || res.data?.execution === "failed") {
      UI.toast(typeof res.data?.detail === "string" ? res.data.detail : res.data?.result?.error || "That did not work. Try again.", "error");
      return;
    }
    UI.toast(`${head.doc_no} ${{ approve: "approved", return: "returned", reject: "rejected" }[verb]}`, "success");
    ApprovalsFeed.decided(this.href);
    window.location.hash = head.next || "#/approvals/decisions";
  },

  awardSummary(head) {
    const [chosen, recommended] = head.facts;
    return `${(head.failed || []).map((f) => `<div class="dec-flag is-red"><i aria-hidden="true"></i>Fails a must-have: ${this.esc(f)}</div>`).join("")}
      <div class="dec-compare"><div><small>Buyer's choice</small><b>${this.esc(chosen.text)}</b></div>
      <div><small>Recommended</small><b>${this.esc(recommended.text)}</b></div></div>`;
  },

  /** One dialog for every reason, note or code: resolves {text, code} on Confirm, null on Cancel. */
  ask({ title, verb, needsReason, code, extra = "", label, confirm, orderId }) {
    return new Promise((resolve) => {
      const dialog = document.createElement("dialog");
      dialog.className = "suite-confirm dec-dialog";
      dialog.innerHTML = `<form method="dialog" class="suite-confirm-body"><h2>${this.esc(title)}</h2>${extra}
        ${code ? `<div data-code-box><button type="button" class="btn btn-sm" data-send-code>Send code</button>
          <p class="cell-muted" role="status" data-code-note></p>
          <label class="field" hidden data-code-field>Six-digit code<input inputmode="numeric" autocomplete="one-time-code" maxlength="6" size="6"></label></div>` : ""}
        ${needsReason || verb === "approve" ? `<label class="field">${this.esc(label)}<textarea rows="3"${needsReason ? " required" : ""}></textarea></label>` : ""}
        <p class="field-error" role="alert" hidden></p>
        <div class="btn-row"><button type="button" class="btn" data-cancel>Cancel</button>
          <button type="submit" class="btn ${verb === "reject" ? "btn-danger" : "btn-primary"}"${code ? " disabled" : ""}>${this.esc(confirm)}</button></div></form>`;
      document.body.append(dialog);
      const form = dialog.querySelector("form");
      const error = dialog.querySelector(".field-error");
      const text = dialog.querySelector("textarea");
      const codeInput = dialog.querySelector("[data-code-field] input");
      const submit = dialog.querySelector('button[type="submit"]');
      const close = (value) => { dialog.close(); dialog.remove(); resolve(value); };
      dialog.querySelector("[data-cancel]").onclick = () => close(null);
      dialog.addEventListener("cancel", (event) => { event.preventDefault(); close(null); });
      dialog.querySelector("[data-send-code]")?.addEventListener("click", async (event) => {
        const res = await API.postJSON(`/api/purchase-orders/${encodeURIComponent(orderId)}/approval-code`, {});
        const note = dialog.querySelector("[data-code-note]");
        if (!res.ok) { note.textContent = typeof res.data?.detail === "string" ? res.data.detail : "The code could not be sent."; return; }
        note.textContent = `Sent to ${res.data.sent_to}. It expires in ${res.data.expires_minutes} minutes.`;
        dialog.querySelector("[data-code-field]").hidden = false;
        submit.disabled = false;
        event.currentTarget.textContent = "Send a new code";
        codeInput.focus();
      });
      form.onsubmit = (event) => {
        event.preventDefault();
        const reason = text ? text.value.trim() : "";
        if (needsReason && !reason) { error.textContent = verb === "approve" ? "Give your reason." : "Give a reason."; error.hidden = false; text.focus(); return; }
        if (code && !/^\d{6}$/.test(codeInput.value.trim())) { error.textContent = "Enter the six-digit code from your email."; error.hidden = false; codeInput.focus(); return; }
        close({ text: reason, code: code ? codeInput.value.trim() : "" });
      };
      dialog.showModal();
      (text || submit).focus();
    });
  },
};
