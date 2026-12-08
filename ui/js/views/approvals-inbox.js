/**
 * Approvals: one table of every decision waiting for this person (GET /api/approvals through ApprovalsFeed, so the menu
 * badge, the bell and the dashboard card show the same number). Tabs by type with their counts, "All" last. A row opens its
 * decision page; "Approve" appears only on rows that are safe in bulk (requisitions within policy and stock checks).
 */
const ApprovalsInbox = {
  esc: escapeHtml,

  COLUMNS: [
    { key: "doc", label: "Doc no", width: 190 }, { key: "type", label: "Type", width: 125 }, { key: "what", label: "What" },
    { key: "by", label: "Requested by", width: 150 }, { key: "value", label: "Value", numeric: true, width: 80 },
    { key: "due", label: "Due date", width: 105 }, { key: "waiting", label: "Waiting (working days)", numeric: true, width: 105 },
    { key: "actions", label: "Action", sort: false, width: 95 },
  ],

  async render(container, params = {}) {
    const turn = Router.turn;
    UI.loadStyles("css/decision-page.css");
    container.innerHTML = `<div class="page-header"><h1>Approvals</h1></div><div data-approvals>${UI.skeletonRows(6, "Loading approvals")}</div>`;
    const host = container.querySelector("[data-approvals]");
    const data = await ApprovalsFeed.refresh();
    if (!host.isConnected || Router.turn !== turn) return;
    if (!data) {
      host.innerHTML = UI.errorState({ title: "Approvals unavailable", text: "Reload to try again." });
      return;
    }
    if (params.proposal) { // an old link to a proposal opens its decision page
      const row = data.rows.find((entry) => String(entry.proposal_id) === String(params.proposal));
      if (row) { window.location.hash = row.href; return; }
    }
    this.host = host;
    this.active = params.tab || "all";
    this.paint();
    this.unsubscribe?.();
    this.unsubscribe = ApprovalsFeed.subscribe(() => { if (this.host?.isConnected) this.paint(); else this.unsubscribe?.(); });
  },

  rowsOf(key) {
    return key === "all" ? ApprovalsFeed.rows : ApprovalsFeed.rows.filter((row) => row.type === key);
  },

  tableFor(key) {
    const rows = this.rowsOf(key);
    const bulk = rows.some((row) => row.bulk);
    const bar = bulk ? UI.bulkBar({ actions: '<button type="button" class="btn btn-sm btn-primary" data-approve-selected disabled>Approve selected</button>' }) : "";
    const table = UI.dataTable({
      label: "Approvals", columns: this.COLUMNS, minWidth: 760, select: bulk, open: true, empty: "Nothing waits for you",
      rows: rows.map((row) => ({
        key: row.href, selectable: row.bulk,
        values: { value: row.value ?? "", due: row.due ?? "", waiting: row.waiting },
        cells: {
          doc: `<a class="doc-no apr-doc" href="${this.esc(row.href)}">${this.esc(row.doc_no)}</a>`,
          type: UI.pill(row.type_label, "muted", { dot: false }),
          what: `<span class="apr-what" title="${this.esc(row.what)}">${this.esc(row.what || "—")}</span>`, by: UI.tableText(row.requested_by || "—"),
          value: row.value == null ? '<span class="cell-muted">—</span>' : UI.compactMoney(row.value),
          due: row.due ? UI.date(row.due) : '<span class="cell-muted">—</span>', waiting: String(row.waiting),
          actions: row.action === "Approve"
            ? `<button type="button" class="btn btn-sm btn-primary" data-approve-row="${this.esc(row.href)}" aria-label="Approve ${this.esc(row.doc_no)}">Approve</button>`
            : `<a class="btn btn-sm" href="${this.esc(row.href)}" aria-label="Review ${this.esc(row.doc_no)}">Review</a>`,
        },
      })),
    });
    return bar + table;
  },

  paint() {
    const tabs = ApprovalsFeed.tabs.map((tab) => ({ key: tab.key, label: tab.label, count: tab.count, html: this.tableFor(tab.key) }));
    const keep = this.host.querySelector('[role="tab"][aria-selected="true"]')?.dataset.tab || this.active;
    this.host.innerHTML = ApprovalsFeed.rows.length
      ? `<section class="apr-list">${UI.tabs("apprTabs", tabs, tabs.some((t) => t.key === keep) ? keep : "all")}</section>`
      : UI.emptyState({ title: "Nothing waits for you" });
    this.host.querySelectorAll("[data-tabs-panel]").forEach((panel) => this.wire(panel));
  },

  wire(panel) {
    const bulk = panel.querySelector("[data-approve-selected]");
    const table = UI.bindTable(panel, {
      onOpen: (href) => { window.location.hash = href; },
      onSelection: (keys) => { if (bulk) bulk.disabled = !keys.length; },
    });
    panel.addEventListener("click", (event) => {
      const one = event.target.closest("[data-approve-row]");
      if (!one) return;
      event.stopPropagation();
      const row = ApprovalsFeed.rows.find((entry) => entry.href === one.dataset.approveRow);
      if (row) UI.confirmInline(one, { question: `Approve ${row.doc_no}?`, onYes: () => this.approve([row]) });
    }, true);
    if (bulk) {
      bulk.onclick = () => {
        const rows = table.selected().map((href) => ApprovalsFeed.rows.find((entry) => entry.href === href)).filter(Boolean);
        if (!rows.length) return;
        UI.confirmInline(bulk, { question: `Approve ${plural(rows.length, "decision")}?`, onYes: () => this.approve(rows) });
      };
    }
  },

  /** Approve the safe rows through the routes that already exist: requisitions together, stock checks one by one. */
  async approve(rows) {
    const requests = rows.filter((row) => row.type === "requisition").map((row) => row.ref);
    const checks = rows.filter((row) => row.type === "stock_check").map((row) => row.ref);
    const done = [];
    const refused = [];
    if (requests.length) {
      const res = await API.postJSON("/api/requisitions/bulk-approve", { requests });
      if (!res.ok) throw Error(typeof res.data?.detail === "string" ? res.data.detail : "Approval failed");
      done.push(...(res.data.approved || []));
      refused.push(...Object.entries(res.data.refused || {}).map(([no, reason]) => `${no} · ${reason}`));
    }
    for (const no of checks) {
      const res = await API.postJSON(`/api/store-checks/${encodeURIComponent(no)}/confirm`, {});
      if (res.ok) done.push(no);
      else refused.push(`${no} · ${typeof res.data?.detail === "string" ? res.data.detail : "Not confirmed"}`);
    }
    if (done.length) UI.toast(`${plural(done.length, "decision")} approved`, "success");
    if (refused.length) UI.toast(refused.join(" · "), "error");
    await ApprovalsFeed.refresh();
  },
};
