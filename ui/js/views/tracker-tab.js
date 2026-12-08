/**
 * The Tracker tab of a purchase request, a quotation request and an order: the documents of the buying case as a tree
 * (request, its quotation requests, their orders), each with its supplier or items, one status in words and the next
 * date. The server shapes the tree (`GET /api/trace/tree/<no>`); the page it belongs to is the highlighted node.
 */
const TrackerTab = {
  /** The tab for `UI.tabs`; `mount` fills it. */
  tab(no) {
    return { key: "tracker", label: "Tracker", html: `<div class="card trk" data-tracker="${escapeHtml(no)}"></div>` };
  },

  async mount(root) {
    const host = root?.querySelector("[data-tracker]");
    if (!host) return;
    UI.loadStyles("/css/tracker.css");
    host.innerHTML = UI.loadingState(3, "Loading tracker");
    try {
      const tree = await API.getJSON(`/api/trace/tree/${encodeURIComponent(host.dataset.tracker)}`);
      if (host.isConnected) host.innerHTML = this.html(tree);
    } catch {
      if (host.isConnected) host.innerHTML = UI.emptyState({ title: "The tracker could not be shown", compact: true });
    }
  },

  html(tree) {
    return `<p class="trk-summary">${escapeHtml(tree.summary)}</p><ul class="trk-tree">${tree.roots.map((n) => this.node(n)).join("")}</ul>`;
  },

  node(node) {
    const next = node.next ? `, ${escapeHtml(node.next.label)} ${escapeHtml(UI.date(node.next.date, { short: true }))}` : "";
    const label = node.label ? `<span class="trk-label">${escapeHtml(node.label)}</span><span class="trk-sep">·</span>` : "";
    const kids = node.children.length ? `<ul>${node.children.map((n) => this.node(n)).join("")}</ul>` : "";
    return `<li><div class="trk-node${node.current ? " is-current" : ""}"${node.current ? ' aria-current="true"' : ""}>
      ${UI.documentNumber(node.no, { href: node.href || "" })}${label}<span class="trk-status">${escapeHtml(node.status)}${next}</span></div>${kids}</li>`;
  },
};
