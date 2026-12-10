/**
 * The Tracker tab of a purchase request, a quotation request and an order: a tree of the documents made from the
 * request. The request at the top; under it its RFQs (suppliers asked, quotes in) and the orders they led to, and the
 * orders bought straight from a contract or a safe reorder; under each order its goods receipts, invoices and payments.
 * Each document shows its number (a link where the reader may open it), a short title, its status and its date; only
 * documents that exist are shown. The server shapes the case (`GET /api/trace/tree/<no>`: `roots` is the request, RFQ
 * and order tree, `steps` the whole chain with receipts, invoices and payments and the order each belongs to); the page
 * it belongs to is the highlighted document.
 */
const TrackerTab = {
  /** The tab for `UI.tabs`; `mount` fills it. */
  tab(no) {
    return { key: "tracker", label: "Tracker", html: `<div class="card trk" data-tracker="${escapeHtml(no)}"></div>` };
  },

  async mount(root) {
    const host = root?.querySelector("[data-tracker]");
    if (!host) return;
    host.innerHTML = UI.loadingState(3, "Loading tracker");
    try {
      const tree = await API.getJSON(`/api/trace/tree/${encodeURIComponent(host.dataset.tracker)}`);
      if (host.isConnected) host.innerHTML = this.html(tree);
    } catch {
      if (host.isConnected) host.innerHTML = UI.emptyState({ title: "The tracker could not be shown", compact: true });
    }
  },

  KINDS: { request: "Requisition", rfq: "RFQ", po: "Purchase order", goods_receipt: "Goods receipt", service_entry: "Service entry",
    invoice: "Invoice", payment: "Payment", payment_run: "Payment run" },

  html(tree) {
    const steps = new Map((tree.steps || []).map((step) => [step.key, step.documents || []]));
    const dated = new Map(["request", "rfq", "po"].flatMap((key) => (steps.get(key) || []).map((doc) => [doc.no, doc])));
    const below = this.belowOrders(steps);
    const seen = new Set();
    const ctx = { dated, below, seen, current: tree.document };
    const [first, ...others] = tree.roots || [];
    // a receipt, invoice or payment no order in the tree holds (a payment run with no order) hangs under the first root
    const top = first ? [this.node(first, ctx, () => this.unplaced(steps, seen, tree.document, others)), ...others.map((node) => this.node(node, ctx))] : [];
    return `${tree.summary ? `<p class="trk-summary">${escapeHtml(tree.summary)}</p>` : ""}
      <ol class="trk-tree" aria-label="Documents of this case">${top.join("")}</ol>`;
  },

  /** Receipts, invoices and payments by the order they belong to (an invoice for two orders sits under both). */
  belowOrders(steps) {
    const below = new Map();
    const add = (po, doc) => po && (below.get(po) || below.set(po, []).get(po)).push(doc);
    for (const doc of steps.get("goods_receipt") || []) add(doc.po_no, doc);
    for (const doc of steps.get("invoice") || []) (doc.orders?.length ? doc.orders : [doc.po_no]).forEach((po) => add(po, doc));
    for (const doc of steps.get("payment") || []) add(doc.po_no, doc);
    return below;
  },

  /** A receipt, invoice or payment the chain names but no order in the tree holds: listed, never dropped. The other
   *  roots are walked first, so a document they hold is not listed twice. */
  unplaced(steps, seen, current, others) {
    const held = new Set(seen);
    const walk = (node) => { held.add(node.no); (node.children || []).forEach(walk); };
    others.forEach(walk);
    const below = this.belowOrders(steps);
    [...held].forEach((no) => (below.get(no) || []).forEach((doc) => held.add(doc.no)));
    return ["goods_receipt", "invoice", "payment"].flatMap((key) => steps.get(key) || [])
      .filter((doc) => !held.has(doc.no)).map((doc) => this.leaf(doc, seen, current));
  },

  node(n, ctx, extra = () => []) {
    const meta = ctx.dated.get(n.no) || {};
    ctx.seen.add(n.no);
    const label = n.kind === "rfq" ? this.rfqLabel(meta) : n.label;
    const children = [
      ...(n.children || []).map((child) => this.node(child, ctx)),
      ...(n.kind === "po" ? ctx.below.get(n.no) || [] : []).map((doc) => this.leaf(doc, ctx.seen, ctx.current)),
    ];
    children.push(...extra());
    return this.row({ kind: n.kind, no: n.no, href: n.href, label, status: n.status, date: meta.date,
      next: n.next, current: n.current || n.no === ctx.current }, children);
  },

  leaf(doc, seen, current) {
    seen.add(doc.no);
    const kind = doc.kind === "service_entry" ? "service_entry" : doc.kind;
    const label = kind === "goods_receipt" || kind === "service_entry" ? (doc.qty ? `${doc.qty} accepted` : "")
      : kind === "invoice" && doc.supplier_invoice_no ? `Supplier's no. ${doc.supplier_invoice_no}` : "";
    return this.row({ kind, no: doc.no, href: doc.href, label, status: doc.status, date: doc.date, current: doc.no === current }, []);
  },

  /** "3 suppliers asked · 2 quotes in" from the chain's RFQ entry. */
  rfqLabel(meta) {
    if (meta.asked == null) return "";
    return `${plural(meta.asked, "supplier")} asked · ${plural(meta.quotes || 0, "quote")} in`;
  },

  /** A status word from the server in the shared tones: done, waiting, stopped, else under way. */
  tone(status) {
    const text = String(status || "").toLowerCase();
    if (/cancel|reject|fail|revers|returned by/.test(text)) return "rejected";
    if (/hold|issue/.test(text)) return "held";
    if (/^paid|settled/.test(text)) return "paid";
    if (/waiting|to |draft|planned|proposed|part|not submitted|sent back|awaiting/.test(text)) return "waiting";
    if (/received|posted|confirmed|closed/.test(text)) return "received";
    if (/approved|awarded|acknowledged|matched|recorded/.test(text)) return "approved";
    return "sent";
  },

  row(doc, children) {
    const esc = escapeHtml;
    const id = children.length ? `trk-node-${UI.treeSequence = (UI.treeSequence || 0) + 1}` : "";
    const toggle = children.length
      ? `<button type="button" class="trk-toggle" data-tree-toggle aria-expanded="true" aria-controls="${id}" aria-label="Show or hide what came from ${esc(doc.no)}"><i class="ti ti-chevron-right" aria-hidden="true"></i></button>`
      : '<span class="trk-leaf" aria-hidden="true"></span>';
    const date = doc.date ? `<time class="trk-date" datetime="${esc(doc.date)}">${esc(UI.date(doc.date, { short: true }))}</time>` : '<span class="trk-date"></span>';
    const next = `<span class="trk-next">${doc.next?.date ? `${esc(doc.next.label)} <time datetime="${esc(doc.next.date)}">${esc(UI.date(doc.next.date, { short: true }))}</time>` : ""}</span>`;
    return `<li class="trk-step trk-node"><div class="trk-doc${doc.current ? " is-current" : ""}"${doc.current ? ' aria-current="true"' : ""}>
        ${toggle}<span class="trk-kind">${esc(this.KINDS[doc.kind] || doc.kind)}</span>
        <span class="trk-no">${UI.documentNumber(doc.no, { href: doc.href || "" })}</span>
        <span class="trk-label">${esc(doc.label || "")}</span>
        <span class="trk-status">${doc.status ? UI.statusChip(doc.status, this.tone(doc.status), { act: true }) : ""}</span>
        ${date}${next}</div>
      ${children.length ? `<ul class="trk-docs trk-children" id="${id}">${children.join("")}</ul>` : ""}</li>`;
  },
};
