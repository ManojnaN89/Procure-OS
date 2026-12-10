/**
 * Approvals: the one inbox of every approver (Manager, plant head, director, purchase manager, approver). One work list of
 * every decision waiting for this person (GET /api/approvals through ApprovalsFeed, so the menu badge, the bell and the
 * dashboard card show the same number). Tabs by type with their counts, "My decisions" for what this person decided, "All"
 * last. Every row has one Next step: Review while it waits for a decision, View elsewhere; the decision itself is taken on
 * its decision page. "Approve selected" in the bulk bar stays for the rows that are safe in bulk (requisitions within
 * policy and stock checks).
 */
const ApprovalsInbox = {
  esc: escapeHtml,

  columns() {
    return [
      { key: "doc", label: "Number", type: "doc" }, { key: "what", label: "What" },
      { key: "by", label: "Requested by", type: "person" }, { key: "due", label: "Due", type: "date" },
      { key: "waiting", label: "Waiting", type: "qty" }, { key: "value", label: "Value", type: "money" }, UI.nextStepColumn(),
    ];
  },

  // a row of the All tab whose number does not say what it is (a proposal, a supplier) names its type
  NUMBERED: new Set(["requisition", "purchase_order", "stock_check"]),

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
    this.active = params.decisionType === "decided" ? "decided" : params.tab || "all";
    this.paint();
    this.unsubscribe?.();
    this.unsubscribe = ApprovalsFeed.subscribe(() => { if (this.host?.isConnected) this.paint(); else this.unsubscribe?.(); });
  },

  rowsOf(key) {
    return key === "all" ? ApprovalsFeed.rows : ApprovalsFeed.rows.filter((row) => row.type === key);
  },

  what(row, key) {
    const what = row.what || "—";
    return key === "all" && !this.NUMBERED.has(row.type) && row.type_label ? `${row.type_label} · ${what}` : what;
  },

  tableFor(key) {
    const rows = this.rowsOf(key);
    const bulk = rows.some((row) => row.bulk);
    const bar = bulk ? UI.bulkBar({ actions: '<button type="button" class="btn btn-sm" data-approve-selected disabled>Approve selected</button>' }) : "";
    const table = UI.dataTable({
      label: "Approvals", columns: this.columns(), worklist: true, select: bulk, open: true, empty: "Nothing waits for you",
      rows: rows.map((row) => {
        const due = row.due ? String(row.due).slice(0, 10) : "";
        return {
          key: row.href, selectable: row.bulk,
          values: { value: row.value ?? "", due, waiting: row.waiting },
          cells: {
            doc: UI.documentNumber(row.doc_no), what: this.esc(this.what(row, key)),
            by: this.esc(row.requested_by || "—"), due: due || '<span class="cell-muted">—</span>',
            // working days, the unit of the dashboard's "Oldest 9 working days", in full on hover
            waiting: `<span title="${this.esc(plural(row.waiting, "working day"))}">${this.esc(row.waiting ? plural(row.waiting, "day") : "Today")}</span>`,
            value: row.value == null ? '<span class="cell-muted">—</span>' : UI.listMoney(row.value),
            actions: UI.nextStep("Review", { href: row.href, title: `Review ${row.doc_no}` }),
          },
        };
      }),
    });
    return bar + table;
  },

  paint() {
    const tabs = ApprovalsFeed.tabs.map((tab) => ({ key: tab.key, label: tab.label, count: tab.count, html: this.tableFor(tab.key) }));
    if (DecisionsView.canReadHistory()) tabs.push({ key: "decided", label: "My decisions", html: "<div data-dec-history></div>" });
    const keep = this.host.querySelector('[role="tab"][aria-selected="true"]')?.dataset.tab || this.active;
    this.host.innerHTML = `<section class="apr-list">${UI.tabs("apprTabs", tabs, tabs.some((t) => t.key === keep) ? keep : "all")}</section>`;
    this.host.querySelectorAll("[data-tabs-panel]").forEach((panel) => this.wire(panel));
    if (!this.host.querySelector("[data-tabs-panel]")) this.wire(this.host); // one tab only: no panels
    const history = this.host.querySelector("[data-dec-history]");
    if (history) void DecisionsView.mountHistory(history);
  },

  wire(panel) {
    if (!panel.querySelector("[data-suite-table]")) return;
    const bulk = panel.querySelector("[data-approve-selected]");
    const table = UI.bindTable(panel, {
      onOpen: (href) => { window.location.hash = href; },
      onSelection: (keys) => { if (bulk) bulk.disabled = !keys.length; },
    });
    if (bulk) {
      bulk.onclick = () => {
        const rows = table.selected().map((href) => ApprovalsFeed.rows.find((entry) => entry.href === href)).filter(Boolean);
        if (!rows.length) return;
        UI.confirmInline(bulk, { question: `Approve ${plural(rows.length, "decision")}?`, onYes: () => this.approve(rows).catch((error) =>
          UI.toast(error instanceof TypeError ? "The approval did not go through. Try again." : error.message, "error")) });
      };
    }
  },

  /** Approve the safe rows through the routes that already exist: requisitions together, stock checks one by one. */
  async approve(rows) {
    const requests = rows.filter((row) => row.type === "requisition").map((row) => row.ref);
    const checks = rows.filter((row) => row.type === "stock_check").map((row) => row.ref);
    const done = [];
    const refused = [];
    let next = {};
    if (requests.length) {
      const res = await API.postJSON("/api/requisitions/bulk-approve", { requests });
      if (!res.ok) throw Error(typeof res.data?.detail === "string" ? res.data.detail : "Approval failed");
      done.push(...(res.data.approved || []));
      next = res.data.next || {};
      refused.push(...Object.entries(res.data.refused || {}).map(([no, reason]) => `${no} · ${reason}`));
    }
    for (const no of checks) {
      const res = await API.postJSON(`/api/store-checks/${encodeURIComponent(no)}/confirm`, {});
      if (res.ok) done.push(no);
      else refused.push(`${no} · ${typeof res.data?.detail === "string" ? res.data.detail : "Not confirmed"}`);
    }
    // each approved request says what happens to it next ("Goes to sourcing · Buyer")
    const detail = done.map((no) => [no, next[no]?.message, next[no]?.next_owner].filter(Boolean).join(" · ")).join(" / ");
    if (done.length) UI.toast(`${plural(done.length, "decision")} approved · ${detail}`, "success");
    if (refused.length) UI.toast(refused.join(" · "), "error");
    await ApprovalsFeed.refresh();
  },
};
