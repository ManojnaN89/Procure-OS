/**
 * The Tracker tab of a purchase request, a quotation request and an order: the documents of the buying case grouped
 * by step (`UI.TRACKER_STEPS`: requisition, RFQ, purchase orders, then receipts, invoices and payment as the server
 * adds them), each step opening to its documents with one status in words and the next date (`UI.trackerTree`).
 * The server shapes the case (`GET /api/trace/tree/<no>`); the page it belongs to is the highlighted document.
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

  html(tree) {
    return UI.trackerTree({ label: "Documents of this case", summary: tree.summary, steps: this.steps(tree.roots) });
  },

  /** The server's tree as steps: each document once (an order serving two requests sits under both), in tree order. */
  steps(roots) {
    const byKind = new Map();
    const walk = (node) => {
      const docs = byKind.get(node.kind) || byKind.set(node.kind, new Map()).get(node.kind);
      if (!docs.has(node.no)) {
        docs.set(node.no, { no: node.no, href: node.href, label: node.label, status: node.status, current: node.current,
          date: node.next?.date, dateLabel: node.next?.label });
      }
      node.children.forEach(walk);
    };
    roots.forEach(walk);
    return UI.TRACKER_STEPS.map(([key, name]) => ({ key, name, docs: [...(byKind.get(key)?.values() || [])] }));
  },
};
