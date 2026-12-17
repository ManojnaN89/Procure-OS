/**
 * Approvals: the one inbox of every approver (Manager, plant head, director, purchase manager, approver). One work list of
 * every decision waiting for this person (GET /api/approvals through ApprovalsFeed, so the menu badge, the bell and the
 * dashboard card show the same number). Columns: Document, What, Why with you (the rule in plain words, its code on hover),
 * Needed by, Waiting (days), Value (before GST), Action. Chips: "All" first and selected, one per kind, "My decisions". Tick
 * boxes only on a kind whose rows can be approved in bulk (requisitions within policy, stock checks), never on All. Every row
 * has one Review; the decision itself is taken on its decision page.
 */
const ApprovalsInbox = {
  esc: escapeHtml,

  /** Document · What · Why with you · Needed by · Waiting (days) · Value · Action (owner, 11 Dec). */
  columns() {
    return [
      { key: "doc", label: "Document", type: "doc" }, { key: "what", label: "What" },
      { key: "why", label: "Why with you", width: 192 }, { key: "due", label: "Needed by", type: "date" },
      { key: "waiting", label: "Waiting (days)", type: "count", width: 112 }, { key: "value", label: "Value", type: "money" }, UI.nextStepColumn(),
    ];
  },

  // a row of the All tab whose number does not say what it is (a proposal, a supplier) names its type
  NUMBERED: new Set(["requisition", "purchase_order", "stock_check"]),

  async render(container, params = {}) {
    const turn = Router.turn;
    UI.loadStyles("css/decision-page.css");
    FinKit.styles();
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
    this.view = params.decisionType === "decided" ? "decided" : params.tab || "all";
    this.query = "";
    this.paint();
    this.unsubscribe?.();
    this.unsubscribe = ApprovalsFeed.subscribe(() => { if (this.host?.isConnected) this.paintList(); else this.unsubscribe?.(); });
  },

  rowsOf(key) {
    const rows = key === "all" ? ApprovalsFeed.rows : ApprovalsFeed.rows.filter((row) => row.type === key);
    const query = (this.query || "").toLowerCase();
    return query ? rows.filter((row) => [row.doc_no, row.what, row.why, row.type_label, row.requested_by].join(" ").toLowerCase().includes(query)) : rows;
  },

  what(row, key) {
    const what = row.what || "—";
    return key === "all" && !this.NUMBERED.has(row.type) && row.type_label ? `${row.type_label} · ${what}` : what;
  },

  /** The rule in plain words ("Above ₹1 L"); its code is on hover only (title), for whoever audits the decision. */
  whyCell(row) {
    const text = row.why || "—";
    return UI.tableText(text, "", row.rule ? `${text} · ${row.rule}` : text);
  },

  /** Tick boxes only on a chip whose rows can be approved in bulk (Requisitions, Stock checks), never on All. */
  bulkable(key, rows) {
    return key !== "all" && rows.some((row) => row.bulk);
  },

  tableFor(key) {
    const rows = this.rowsOf(key);
    const bulk = this.bulkable(key, rows);
    const bar = bulk ? UI.bulkBar({ actions: '<button type="button" class="btn btn-sm" data-approve-selected disabled>Approve selected</button>' }) : "";
    const table = UI.dataTable({
      label: "Approvals", columns: this.columns(), worklist: true, select: bulk, open: true, empty: "Nothing waits for you",
      rows: rows.map((row) => {
        const due = row.due ? String(row.due).slice(0, 10) : "";
        return {
          key: row.href, selectable: row.bulk,
          values: { value: row.value ?? "", due, waiting: row.waiting },
          cells: {
            doc: UI.documentNumber(row.doc_no), what: UI.tableText(this.what(row, key), "", this.what(row, key)),
            why: this.whyCell(row), due: due || '<span class="cell-muted">—</span>',
            // a number of working days, in full on hover; red once the approval has been waiting past its escalation
            waiting: `<span${row.escalated ? ' class="is-red"' : ""} title="${this.esc(plural(row.waiting, "working day"))}">${this.esc(row.waiting)}</span>`,
            value: row.value == null ? '<span class="cell-muted">—</span>' : UI.listMoney(row.value),
            actions: UI.nextStep("Review", { href: row.href, title: `Review ${row.doc_no}` }),
          },
        };
      }),
    });
    return bar + table;
  },

  /** The chips: "All" first and selected, then the kinds, then "My decisions" for what this person decided. */
  chips() {
    const kinds = ApprovalsFeed.tabs.filter((tab) => tab.key !== "all");
    const all = ApprovalsFeed.tabs.find((tab) => tab.key === "all") || { key: "all", label: "All", count: ApprovalsFeed.rows.length };
    const items = [all, ...kinds];
    if (DecisionsView.canReadHistory()) items.push({ key: "decided", label: "My decisions" });
    if (!items.some((item) => item.key === this.view)) this.view = "all";
    return UI.filterChips({ label: "Approval views", allFirst: true,
      items: items.map((item) => ({ key: item.key, label: item.label, count: item.key === "decided" ? null : item.count, active: item.key === this.view })) });
  },

  paint() {
    FinKit.styles();
    this.host.innerHTML = FinKit.listToolbar({
      chips: `<div id="apprFilter" class="fin-contents">${this.chips()}</div>`,
      search: `<label class="table-search"><i class="ti ti-search" aria-hidden="true"></i><span class="sr-only">Search approvals</span>
        <input type="search" placeholder="Document, item or rule" data-approvals-search></label>`,
    }) + '<section class="card apr-list u-mt-3" data-approvals-list></section>';
    UI.bindFilterChips(this.host.querySelector("#apprFilter"), (key) => { this.view = key; this.paintList(); });
    UI.bindSearch(this.host.querySelector("[data-approvals-search]"), (query) => { this.query = query; this.paintList(); });
    this.paintList();
  },

  paintList() {
    const box = this.host.querySelector("[data-approvals-list]");
    if (!box) return;
    this.host.querySelector("#apprFilter").innerHTML = this.chips();
    this.host.querySelector("[data-approvals-search]").closest("label").hidden = this.view === "decided";
    if (this.view === "decided") {
      box.innerHTML = "<div data-dec-history></div>";
      void DecisionsView.mountHistory(box.querySelector("[data-dec-history]"));
      return;
    }
    box.innerHTML = this.tableFor(this.view);
    this.wire(box);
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
