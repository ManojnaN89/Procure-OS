/**
 * One decision as a full page, the same layout for every type: the shared record header (number, title, value and status
 * once; up to five facts; the one-line trail; Approve as the one primary action, Return and Reject under More), the
 * rule that put it with you, flags only when something is wrong, then tabs. Documents (requisition, order, award) have
 * the same tabs: Items, Quotes, Attachments, Tracker, History.
 *
 * The header (why, facts, flags, who may do what) is GET /api/approvals/decision/{type}/{ref}; the tabs come from the
 * documents' own routes, the trail and the Tracker from the document tree (GET /api/trace/tree/{no}). Deciding goes to the
 * documents' own approve, reject and return routes (or the proposal's); nothing here decides who may act.
 */
const DecisionPage = {
  esc: escapeHtml,

  DOCUMENTS: new Set(["requisition", "purchase_order", "award"]),

  async render(container, params = {}) {
    UI.loadStyles("css/decision-page.css", "/css/record-page.css");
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
    const tree = this.DOCUMENTS.has(head.type)
      ? API.getJSON(`/api/trace/tree/${encodeURIComponent(head.ref)}`).catch(() => null) : Promise.resolve(null);
    let tabs;
    try {
      tabs = await this.tabsFor(head);
    } catch {
      tabs = [{ key: "details", label: "Details", html: UI.errorState({ title: "The details could not load" }) }];
    }
    this.tree = await tree;
    if (!page.isConnected) return;
    if (this.tree) tabs.splice(tabs.findIndex((tab) => tab.key === "history"), 0, this.trackerTab(this.tree, head));
    page.innerHTML = this.nav(head) + this.top(head, this.tree) + (tabs.length ? `<section class="dec-tabs">${UI.tabs("decTabs", tabs, tabs[0].key)}</section>` : "");
    tabs.forEach((tab) => tab.after?.(page));
    void DocTimeline.mountIn(page);
    this.wire(page, head);
  },

  gone(error) {
    const text = error?.status === 404 ? "This decision is not waiting for you." : "This decision could not load.";
    return `<div class="dec-nav"><a class="dec-back" href="${this.inbox()}">‹ Approvals</a></div>${UI.emptyState({ title: text })}`;
  },

  /** The inbox: under Approvals in the menu, or its plain address for a decider without that menu (Finance). */
  inbox() {
    return Nav.visible?.some((entry) => entry.key === "approvals") ? "#/approvals/decisions" : "#/decisions";
  },

  // ---- the page's top ------------------------------------------------------------------------------------------

  /** Back to the list, and where this decision sits in it: a small link to the next one ("3 of 7 ›"). */
  nav(head) {
    const where = `${head.position} of ${head.of}`;
    const next = head.next ? `<a class="dec-next" href="${this.esc(head.next)}" title="Next decision">${this.esc(where)} ›</a>`
      : `<span class="dec-pos">${this.esc(where)}</span>`;
    return `<div class="dec-nav"><a class="dec-back" href="${this.inbox()}">‹ Approvals</a>${next}</div>`;
  },

  factHtml(f) {
    const value = f.money != null ? UI.listMoney(f.money) : f.date ? this.esc(UI.date(f.date)) : this.esc(UI.displayText(f.text || "—"));
    const sub = f.sub ? ` <span class="cell-muted">· ${this.esc(UI.displayText(f.sub))}</span>` : "";
    return `<span class="${f.tone ? `dec-fact-${this.esc(f.tone)}` : ""}">${value}</span>${sub}`;
  },

  /** The header's facts: the server's, less what the title line already says (the value; an award's chosen supplier), and
   * who raised it when no fact says so. */
  facts(head) {
    const said = (f) => (f.label === "Value" && f.money != null && head.value != null) || (head.type === "award" && f.label === "Chosen supplier");
    const facts = head.facts.filter((f) => !said(f))
      .map((f) => [f.label, this.factHtml(f)]);
    const raised = /^Raised by (.+)$/.exec(head.who || "")?.[1];
    if (raised && !head.facts.some((f) => / by$/i.test(f.label))) facts.push(["Raised by", this.esc(raised)]);
    return facts;
  },

  name(head) {
    if (head.name) return head.name;
    const prefix = `${head.doc_no} · `;
    return String(head.title || "").startsWith(prefix) ? head.title.slice(prefix.length) : head.title || "";
  },

  value(head) {
    const money = head.value ?? head.facts.find((f) => f.label === "Value" && f.money != null)?.money;
    return money != null ? UI.listMoney(money) : "";
  },

  top(head, tree) {
    const can = head.can || {};
    const blocked = head.flags?.[0]?.text || "";
    const approve = `<button type="button" class="btn btn-primary" data-decide="approve"${can.approve ? "" : ` disabled title="${this.esc(blocked)}"`}>Approve</button>`;
    const more = [can.return && UI.moreItem("Return", { icon: "arrow-back-up", data: { decide: "return" } }),
      can.reject && UI.moreItem("Reject", { icon: "circle-x", danger: true, data: { decide: "reject" } })].filter(Boolean);
    const flags = head.flags.map((f) => `<div class="dec-flag is-${this.esc(f.tone)}" role="note"><i aria-hidden="true"></i>${this.esc(UI.displayText(f.text))}</div>`).join("");
    return UI.recordHeader({
      number: head.doc_no, title: UI.displayText(this.name(head)), value: this.value(head),
      status: UI.statusChip("Waiting for you", "waiting", { reason: head.type_label || "" }),
      facts: this.facts(head), trail: tree ? this.trail(tree, head) : "", primary: approve, more,
    }) + `<p class="dec-why">With you because: <b>${this.esc(UI.displayText(head.why))}</b></p>${flags}`;
  },

  /** The one-line trail of the buying case, from the document tree's steps; the step that waits for this decision is current. */
  trail(tree, head) {
    const docs = Object.fromEntries((tree.steps || []).map((step) => [step.key, step.documents || []]));
    const one = (list) => (list.length === 1 && list[0].href ? list[0].href : "");
    const waiting = { done: false, lines: ["Waiting for you"] };
    const approvals = docs.approval || [];
    const approved = approvals.length > 0 && approvals.every((d) => d.status_code === "approved");
    const lastBy = approvals.filter((d) => d.status_code === "approved").at(-1)?.who || "";
    const rfqs = docs.rfq || [];
    const pos = docs.po || [];
    const open = ["draft", "submitted", "pending"];
    const later = (list) => (list.length ? { done: true } : null);
    return UI.purchaseTrail({
      compact: true, label: "Trail",
      request: { done: true, href: one(docs.request || []) },
      approved: head.type === "requisition" ? waiting : approvals.length ? { done: approved, by: lastBy } : null,
      rfq: head.type === "award" ? { ...waiting, href: one(rfqs) } : rfqs.length ? { done: rfqs.every((d) => ["awarded", "closed"].includes(d.status_code)), href: one(rfqs) } : null,
      po: head.type === "purchase_order" ? waiting : pos.length ? { done: pos.every((d) => !open.includes(d.status_code)), href: one(pos), lines: [plural(pos.length, "PO")] } : null,
      goods: later(docs.goods_receipt || []), invoice: later(docs.invoice || []), paid: later(docs.payment || []),
    });
  },

  /** The Tracker tab: the document tree's steps as the shared tree, this decision's document highlighted. */
  trackerTab(tree, head) {
    const names = new Map(UI.TRACKER_STEPS);
    const kind = { requisition: "request", purchase_order: "po", award: "rfq" }[head.type];
    const steps = (tree.steps || []).map((step) => ({ key: step.key, name: names.get(step.key) || step.label,
      docs: (step.documents || []).map((d) => ({ no: d.no, href: d.href || "", label: d.label || d.who || "", status: d.status,
        date: d.date || "", current: step.key === kind && d.no === head.ref })) }));
    return { key: "tracker", label: "Tracker", html: `<div class="card trk">${UI.trackerTree({ summary: tree.summary || "", steps })}</div>` };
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
    return DocTimeline.table(events.map((e) => ({ ...e, automated: UI.isAutomatedActor(e.who) })), empty);
  },

  async requisitionTabs(head) {
    const r = await API.getJSON(`/api/requisitions/${encodeURIComponent(head.ref)}`);
    const lines = (r.lines || []).filter((l) => l.status !== "cancelled");
    const basis = (source) => RequisitionTabs.estimateBasis(source);
    const rows = lines.map((l) => `<tr><td class="cell-muted">${l.line_no}</td><td>${this.esc(l.name || "Item")}</td><td>${this.qty(l.qty, l.uom)}</td>
      <td class="num">${l.est_price != null ? this.money(l.est_price) : "—"}</td><td>${this.esc(basis(l.est_source))}</td>
      <td class="num">${this.money(l.value)}</td></tr>`).join("");
    const foot = `<tfoot><tr><td></td><td>Total estimate</td><td></td><td></td><td></td><td class="num">${this.money(r.amount)}</td></tr></tfoot>`;
    const rfqs = (r.related_documents || []).filter((d) => /^RFQ-/.test(d.no));
    const quotes = rfqs.length ? this.table("Quotation requests", [["Number"], ["Status"]],
      rfqs.map((d) => `<tr><td>${UI.documentNumber(d.no, { href: `#/rfqs/${encodeURIComponent(d.no)}` })}</td><td>${this.esc(UI.sentenceCase(String(d.status || "").replaceAll("_", " ")))}</td></tr>`).join(""))
      : UI.recordEmpty("No quotes were asked for this request.");
    return [
      { key: "items", label: "Items", count: lines.length, html: this.table("Items", [["#"], ["Item"], ["Qty"], ["Rate", "num"], ["Price from"], ["Amount", "num"]], rows, foot) },
      { key: "quotes", label: "Quotes", count: rfqs.length || null, html: quotes },
      { key: "attachments", label: "Attachments", count: (r.attachments || []).length, html: this.files(r.attachments || []) },
      { key: "history", label: "History", html: RequisitionTabs.history(r.page || {}, r.id || head.ref) },
    ];
  },

  varianceCell(line) {
    const v = line.variance;
    if (!v) return '<span class="cell-muted">—</span>';
    const sign = Number(v.pct) > 0 ? "+" : Number(v.pct) < 0 ? "−" : "";
    const words = { last_paid: `last price paid ${UI.money(v.reference_price)}${v.reference_on ? ` on ${UI.date(v.reference_on)}` : ""}`,
      contract: `contract rate ${UI.money(v.reference_price)}`, estimate: `estimate ${UI.money(v.reference_price)}` }[v.kind] || `reference ${UI.money(v.reference_price)}`;
    const tone = Number(v.pct) > 0 ? "dec-up" : Number(v.pct) < 0 ? "dec-down" : "";
    return `<span class="${tone}">${sign}${this.money(String(v.amount).replace(/^[-−]/, ""))} · ${sign}${String(v.pct).replace(/^[-−]/, "")}%</span><div class="cell-muted">vs ${this.esc(words)}</div>`;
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
      <td class="num">${UI.listMoney(o.cost)}</td><td>${this.esc(o.delivery || "—")}</td><td>${this.esc(o.payment || "—")}</td><td class="num">${this.esc(o.score || "—")}</td></tr>`).join(""))
      : UI.recordEmpty(po.contract_code ? `Priced from contract ${po.contract_code}; no quotes were asked.` : "No quotes are recorded for this order.");
    const files = await this.requestFiles(po.request_nos || []);
    return [
      { key: "items", label: "Items", count: lines.length, html: this.table("Items", [["#"], ["Item"], ["Qty"], ["Rate", "num"], ["Amount", "num"], ["Price change"]], rows, foot) },
      { key: "quotes", label: "Quotes", count: list.length || null, html: quotes },
      { key: "attachments", label: "Attachments", count: files.length, html: this.files(files) },
      DocTimeline.tab(`/api/purchase-orders/${encodeURIComponent(po.id)}/timeline`, "Nothing has happened to this order yet.", po.id),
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
      return `<tr${bad.length && chosen.has(s.code) ? ' class="is-bad"' : ""}><td>${this.esc(s.name)} ${tags}</td><td class="num">${UI.listMoney(s.total_compared)}</td>
        <td>${s.delivery_date ? this.esc(UI.date(s.delivery_date)) : "—"}</td><td>${s.payment_days != null ? `Net ${s.payment_days} days` : "—"}</td>
        <td><span class="${bad.length ? "dec-bad" : "dec-good"}">${this.esc(met)}</span>${bad.map((b) => `<div class="dec-bad">${this.esc(UI.displayText(b))}</div>`).join("")}</td>
        <td class="num">${this.esc(scores.get(s.code) || "—")}</td></tr>`;
    }).join("");
    const failing = (head.failed || []).length;
    const summary = `<p class="dec-line">${plural(quoted.length, "quote")}${failing ? ` · the chosen supplier fails ${plural(failing, "must-have")}` : ""}</p>`;
    const lines = (rfq.lines || []).map((l) => {
      const pick = (l.offers || []).find((o) => chosen.has(o.supplier_code));
      const rate = pick ? Number(pick.net_price) : null;
      return `<tr><td class="cell-muted">${l.rfq_line_no ?? l.line_no}</td><td>${this.esc(l.name)}</td><td>${this.qty(l.qty, l.uom)}</td>
        <td class="num">${rate != null ? this.money(pick.net_price) : "—"}</td><td class="num">${pick ? this.money(pick.value) : "—"}</td>
        <td><div class="cell-muted">${this.esc(RequisitionTabs.estimateBasis(l.estimate_source) || "Estimate")} ${this.money(l.estimate)}</div></td></tr>`;
    }).join("");
    const files = await this.requestFiles(rfq.request_no ? [rfq.request_no] : []);
    return [
      { key: "items", label: "Items", count: (rfq.lines || []).length, html: this.table("Items", [["#"], ["Item"], ["Qty"], ["Rate", "num"], ["Amount", "num"], ["Compared with"]], lines) },
      { key: "quotes", label: "Quotes", count: quoted.length, html: summary + this.table("Quotes", [["Supplier"], ["Total cost", "num"], ["Delivery"], ["Payment terms"], ["Requirements met"], ["Score", "num"]], rows) },
      { key: "attachments", label: "Attachments", count: files.length, html: this.files(files) },
      DocTimeline.tab(`/api/rfqs/${encodeURIComponent(rfq.id)}/timeline`, "Nothing has happened to this request yet.", rfq.id),
    ];
  },

  budgetTabs(head) {
    const usage = head.usage.map((u) => `<tr><td>${this.esc(u.label)}</td><td class="num">${this.money(u.budget)}</td><td class="num">${this.money(u.spent)}</td>
      <td class="num">${this.money(u.committed)}</td><td class="num">${this.money(u.available)}</td><td class="num">${this.esc(u.used_pct)}%</td></tr>`).join("");
    const held = head.held_orders.map((o) => `<tr><td><a href="#/purchase-orders/${encodeURIComponent(o.no)}">${this.esc(o.no)}</a></td><td>${this.esc(UI.date(o.since))}</td>
      <td class="num">${UI.listMoney(o.amount)}</td></tr>`).join("");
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
      case "supplier": return { path: "/api/supplier-onboarding/activate", body: (text) => ({ supplier_codes: [head.supplier_code], reason: text }) };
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
    window.location.hash = head.next || this.inbox();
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
