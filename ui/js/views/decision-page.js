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

  factHtml(f, { sub = true } = {}) {
    const value = f.money != null ? UI.listMoney(f.money) : f.date ? this.esc(UI.date(f.date)) : this.esc(UI.displayText(f.text || "—"));
    const more = sub && f.sub ? ` <span class="dec-fact-sub">· ${this.esc(UI.displayText(f.sub))}</span>` : "";
    return `<span class="${f.tone ? `dec-fact-${this.esc(f.tone)}` : ""}">${value}</span>${more}`;
  },

  // facts the title line already says, the long note the page shows under the header, and quiet lines left out of a fact
  SAID: new Set(["Chosen supplier", "Change requested"]),
  NOTES: new Set(["Buyer's reason"]),
  NO_SUB: new Set(["Current budget", "New total", "Recommended supplier", "Priced from", "Difference"]),
  RENAMED: { "Documents complete": "Documents", "Bank verified": "Bank account", "Recommended supplier": "Recommended",
    Difference: "Against recommended", "Current budget": "Budget now", "New total": "After the change" },

  /**
   * The header's facts, at most five and each short enough for one line: the server's, less what the title line says (the
   * value, an award's chosen supplier, a budget change's amount), with the reason moved under the header. A fact that
   * repeats the title keeps only its quiet part (a supplier's category or score, a cost centre's plant); a Yes / No fact
   * keeps the words that say why ("0 of 2 verified").
   */
  facts(head) {
    const facts = [];
    for (const f of head.facts) {
      if ((f.label === "Value" && f.money != null && head.value != null) || this.SAID.has(f.label) || this.NOTES.has(f.label)) continue;
      const label = this.RENAMED[f.label] || f.label;
      if (f.text && f.text === this.name(head)) {
        const score = /^Score (.+)$/.exec(f.sub || "")?.[1];
        if (score) facts.push(["Supplier score", this.esc(score)]);
        else if (f.sub) facts.push([{ "Cost centre": "Plant", Supplier: "Category" }[f.label] || f.label, this.esc(UI.displayText(f.sub))]);
        continue;
      }
      if (/^(yes|no)$/i.test(f.text || "") && f.sub) {
        // "Account not verified" under Bank account reads "Not verified": the label already names it
        facts.push([label, this.factHtml({ ...f, text: UI.sentenceCase(f.sub.replace(/^account\s+/i, "")), sub: "" })]);
        continue;
      }
      facts.push([label, this.factHtml(f, { sub: !this.NO_SUB.has(f.label) })]);
    }
    const raised = /^Raised by (.+)$/.exec(head.who || "")?.[1];
    if (raised && !head.facts.some((f) => / by$/i.test(f.label))) facts.push(["Raised by", this.esc(raised)]);
    return facts;
  },

  /** What the person deciding reads before the tabs: why it is with them, the buyer's or proposer's reason, and what is wrong. */
  notes(head) {
    const reason = head.facts.find((f) => this.NOTES.has(f.label));
    const said = reason ? { label: reason.label, text: reason.text, by: reason.sub } : head.reason ? { label: "Reason", text: head.reason, by: "" } : null;
    const note = said && said.text && said.text !== "—" ? `<p class="dec-note"><span class="dec-note-label">${this.esc(said.label)}</span>
      “${this.esc(UI.displayText(said.text))}”${said.by ? ` <span class="dec-fact-sub">${this.esc(said.by)}</span>` : ""}</p>` : "";
    const flags = head.flags.length ? `<ul class="dec-flags" role="list">${head.flags.map((f) =>
      `<li class="is-${this.esc(f.tone)}">${this.esc(UI.displayText(f.text))}</li>`).join("")}</ul>` : "";
    return `<div class="dec-notes"><p class="dec-why"><span class="dec-note-label">With you because</span> ${this.esc(UI.displayText(head.why))}</p>${note}${flags}</div>`;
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

  /** The status in the header, always the pill: waiting for this person, or held where something must be put right first. */
  status(head) {
    if (head.can?.approve) return UI.statusChip("Waiting for you", "waiting", { act: true, reason: head.type_label || "" });
    const words = head.type === "supplier" ? "Checks not passed" : "On hold";
    return UI.statusChip(words, "rejected", { act: true, reason: head.flags?.[0]?.text || "" });
  },

  top(head, tree) {
    const can = head.can || {};
    // Approve is the one primary action, only when this person may approve now; Return, then Reject (red, last) go under More
    const approve = can.approve ? '<button type="button" class="btn btn-primary" data-decide="approve">Approve</button>' : "";
    const more = [can.return && ManagerKit.moreItem("Return", { icon: "arrow-back-up", data: { decide: "return" } }),
      can.reject && ManagerKit.moreItem("Reject", { icon: "x", danger: true, data: { decide: "reject" } })].filter(Boolean);
    return ManagerKit.recordHeader({
      number: head.doc_no, title: UI.displayText(this.name(head)), value: this.value(head), status: this.status(head),
      facts: this.facts(head), trail: tree ? this.trail(tree, head) : "", primary: approve, more,
    }) + this.notes(head);
  },

  /**
   * The one-line trail of the buying case from the document tree: every step from the request to payment, done, now or to
   * come. The step that waits for this decision is the current one and says so ("Approval · Waiting for you").
   */
  trail(tree, head) {
    const docs = Object.fromEntries((tree.steps || []).map((step) => [step.key, step.documents || []]));
    const one = (list) => (list.length === 1 && list[0].href ? list[0].href : "");
    const you = "Waiting for you";
    const approvals = docs.approval || [];
    const approved = approvals.length > 0 && approvals.every((d) => d.status_code === "approved");
    const lastBy = approvals.filter((d) => d.status_code === "approved").at(-1)?.who || "";
    const requests = docs.request || [];
    const rfqs = docs.rfq || [];
    const pos = docs.po || [];
    const open = ["draft", "submitted", "pending"];
    const step = (list, noun) => ({ done: list.length > 0, lines: [list.length ? plural(list.length, noun) : ""] });
    return ManagerKit.purchaseTrail({
      compact: true, label: "Trail",
      request: { done: true, href: one(requests), lines: [requests[0]?.date ? UI.date(requests[0].date, { short: true }) : ""] },
      approved: head.type === "requisition" ? { done: false, lines: [you] } : approvals.length ? { done: approved, by: lastBy } : null,
      rfq: head.type === "award" ? { done: false, href: one(rfqs), lines: [`Award ${you.toLowerCase()}`] }
        : rfqs.length ? { done: rfqs.every((d) => ["awarded", "closed"].includes(d.status_code)), href: one(rfqs) } : null,
      po: head.type === "purchase_order" ? { done: false, href: "", lines: [`Approval ${you.toLowerCase()}`] }
        : { done: pos.length > 0 && pos.every((d) => !open.includes(d.status_code)), part: pos.length > 0, href: one(pos),
          lines: [pos.length ? plural(pos.length, "PO") : ""] },
      goods: step(docs.goods_receipt || [], "receipt"), invoice: step(docs.invoice || [], "invoice"), paid: step(docs.payment || [], "payment"),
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
    return UI.listMoney(value); // with paise, as every list and header shows it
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
    const words = { last_paid: `last price paid ${UI.money(v.reference_price)}${v.reference_on ? ` on ${UI.listDate(v.reference_on)}` : ""}`,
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
        <td>${s.delivery_date ? this.esc(UI.listDate(s.delivery_date)) : "—"}</td><td>${s.payment_days != null ? `Net ${s.payment_days} days` : "—"}</td>
        <td><span class="${bad.length ? "dec-bad" : "dec-good"}">${this.esc(met)}</span>${bad.map((b) => `<div class="dec-bad">${this.esc(UI.displayText(b))}</div>`).join("")}</td>
        <td class="num">${this.esc(scores.get(s.code) || "—")}</td></tr>`;
    }).join("");
    const failing = (head.failed || []).length;
    const summary = `<p class="dec-line">${plural(quoted.length, "quote")}${failing ? ` · the chosen supplier fails ${plural(failing, "must-have")}` : ""}</p>`;
    const offersOf = new Map((cmp.lines || []).map((line) => [String(line.rfq_line_no), line.offers || []]));
    const picks = (rfq.lines || []).map((l) => (offersOf.get(String(l.line_no)) || []).find((o) => chosen.has(o.supplier_code)));
    const estimated = (rfq.lines || []).some((l) => l.estimate != null);
    const lines = (rfq.lines || []).map((l, i) => {
      const pick = picks[i];
      const basis = l.estimate != null ? `${this.esc(RequisitionTabs.estimateBasis(l.estimate_source) || "Estimate")} ${this.money(l.estimate)}` : "—";
      if (!estimated) return `<tr><td class="cell-muted">${l.line_no}</td><td>${this.esc(l.name)}</td><td class="num">${this.qty(l.qty, l.uom)}</td>
        <td>${pick ? this.esc(pick.supplier_name) : "—"}</td><td class="num">${pick ? this.money(pick.net_price) : "—"}</td>
        <td class="num">${pick ? this.money(pick.value) : "—"}</td></tr>`;
      return `<tr><td class="cell-muted">${l.line_no}</td><td>${this.esc(l.name)}</td><td class="num">${this.qty(l.qty, l.uom)}</td>
        <td>${pick ? this.esc(pick.supplier_name) : "—"}</td>
        <td class="num">${pick ? this.money(pick.net_price) : "—"}</td><td class="num">${pick ? this.money(pick.value) : "—"}</td>
        <td class="cell-muted">${basis}</td></tr>`;
    }).join("");
    const awarded = picks.reduce((sum, o) => sum + (o ? Number(o.value) : 0), 0);
    const itemsFoot = picks.some(Boolean) ? `<tfoot><tr class="dec-total"><td></td><td colspan="4">Total before GST</td><td class="num">${this.money(awarded.toFixed(2))}</td>${estimated ? "<td></td>" : ""}</tr></tfoot>` : "";
    const files = await this.requestFiles(rfq.request_no ? [rfq.request_no] : []);
    return [
      { key: "items", label: "Items", count: (rfq.lines || []).length, html: this.table("Items", [["#"], ["Item"], ["Qty", "num"], ["Supplier"], ["Rate", "num"], ["Amount", "num"], ...(estimated ? [["Estimate"]] : [])], lines, itemsFoot) },
      { key: "quotes", label: "Quotes", count: quoted.length, html: summary + this.table("Quotes", [["Supplier"], ["Total cost", "num"], ["Delivery"], ["Payment terms"], ["Requirements met"], ["Score", "num"]], rows) },
      { key: "attachments", label: "Attachments", count: files.length, html: this.files(files) },
      DocTimeline.tab(`/api/rfqs/${encodeURIComponent(rfq.id)}/timeline`, "Nothing has happened to this request yet.", rfq.id),
    ];
  },

  budgetTabs(head) {
    const usage = head.usage.map((u) => `<tr><td>${this.esc(u.label)}</td><td class="num">${this.money(u.budget)}</td><td class="num">${this.money(u.spent)}</td>
      <td class="num">${this.money(u.committed)}</td><td class="num">${this.money(u.available)}</td><td class="num">${this.esc(u.used_pct)}%</td></tr>`).join("");
    const held = head.held_orders.map((o) => `<tr><td><a href="#/purchase-orders/${encodeURIComponent(o.no)}">${this.esc(o.no)}</a></td><td>${this.esc(UI.listDate(o.since))}</td>
      <td class="num">${UI.listMoney(o.amount)}</td></tr>`).join("");
    return [
      { key: "usage", label: "Usage", html: this.table("Usage", [[this.esc(head.facts[0].text || "Budget")], ["Budget", "num"], ["Spent", "num"], ["On order", "num"], ["Left", "num"], ["% used", "num"]], usage) },
      { key: "hold", label: "Orders on hold", count: head.held_orders.length, html: this.table("Orders on hold", [["Number"], ["Waiting since"], ["Amount", "num"]], held) },
      { key: "history", label: "History", html: this.history(head.history) },
    ];
  },

  // a supplier's document types in words (the stored codes are never shown)
  DOCUMENT_NAMES: { pan: "PAN card", gst_cert: "GST certificate", gstin: "GST certificate", msme: "MSME certificate", udyam: "MSME certificate",
    cheque: "Cancelled cheque", bank: "Bank proof", incorporation: "Certificate of incorporation", iso: "ISO certificate" },

  documentName(type) {
    return this.DOCUMENT_NAMES[String(type || "").toLowerCase()] || UI.sentenceCase(String(type || "Document").replaceAll("_", " "));
  },

  supplierTabs(head) {
    const verdict = (pass) => (pass ? UI.statusChip("Passed", "approved", { act: false }) : UI.statusChip("Not passed", "rejected"));
    const checks = head.checks.map((c) => `<tr><td>${this.esc(c.label)}</td><td>${verdict(c.pass)}</td></tr>`).join("");
    const docs = head.documents.map((d) => `<tr><td>${this.esc(this.documentName(d.type))}</td><td>${this.esc(d.number || "—")}</td>
      <td>${d.verified ? UI.statusChip("Verified", "approved", { act: false }) : UI.statusChip("Not verified", "waiting")}</td>
      <td>${d.expires_on ? this.esc(UI.listDate(d.expires_on)) : "—"}</td></tr>`).join("");
    const checksPage = `#/supplier-checks?supplier=${encodeURIComponent(head.supplier_code)}`;
    const open = Router.resolve?.(checksPage)?.restricted ? "" : `<p class="dec-line"><a href="${checksPage}">Open the supplier's checks</a></p>`;
    return [
      { key: "checks", label: "Checks", count: head.checks.filter((c) => !c.pass).length || null, html: this.table("Checks", [["Check"], ["Result"]], checks) + open },
      { key: "documents", label: "Documents", count: head.documents.length, html: this.table("Documents", [["Document"], ["Number"], ["Status"], ["Expires"]], docs) },
    ];
  },

  async stockTabs(head) {
    const check = await API.getJSON(`/api/store-checks/${encodeURIComponent(head.ref)}`);
    const rows = (check.lines || []).map((l, i) => {
      const short = Number(l.uncovered) > 0;
      return `<tr><td class="cell-muted">${i + 1}</td><td>${this.esc(l.item_name || l.item_code)}</td><td class="num">${this.qty(l.need_qty, l.uom)}</td>
        <td class="num">${this.qty(l.usable, l.uom)}</td><td class="num">${this.qty(l.from_stock, l.uom)}</td>
        <td class="num ${short ? "dec-bad" : ""}">${short ? this.qty(l.uncovered, l.uom) : "—"}</td><td>${l.need_by ? this.esc(UI.listDate(l.need_by)) : "—"}</td></tr>`;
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
