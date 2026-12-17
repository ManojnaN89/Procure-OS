/**
 * Material requests: what each production order needs from the store. The stock check sets free stock aside (earliest
 * need-by first) and sends what is short for approval; at production start the store issues what is set aside.
 * Every number comes from the server.
 */
const MaterialRequestsView = {
  STATUS: { open: "Open", issued: "Issued", cancelled: "Cancelled" },

  changeWords(change) {
    if (change.what.includes("cancelled")) return "Cancelled";
    const parts = [];
    if (change.before.qty !== change.after.qty) parts.push(formatQty(change.before.qty) + " → " + formatQty(change.after.qty));
    if (change.before.need_by !== change.after.need_by && change.after.need_by) {
      parts.push(UI.date(change.before.need_by) + " → " + UI.date(change.after.need_by));
    }
    return parts.join(" · ") || "Need updated";
  },

  esc(value) {
    return escapeText(value);
  },

  async render(container, params = {}) {
    OpsKit.loadStyles();
    this.record = params.id ? decodeURIComponent(params.id) : null;
    this.startAction = this.record && ["issue", "part", "cancel"].includes(params.act) ? params.act : "";
    this.filter = "";
    this.page = 1;
    container.innerHTML = `
      ${this.record ? "" : '<div class="page-header page-header-row"><h1>Material requests</h1><div class="page-actions" id="mrPageActions"></div></div>'}
      <div id="mrAction"><div data-mr-form></div></div>
      <div id="mrNote"></div>
      <div id="mrList">${UI.loadingState(3, "Loading the material requests…")}</div>
    `;
    const note = container.querySelector("#mrNote");
    await this.load();
    if (params.case && note?.isConnected) await this.showHold(note, params.case);
  },

  async showHold(note, caseKey) {
    try {
      const held = await API.getJSON(`/api/material-requests/autopilot-hold?case_key=${encodeURIComponent(caseKey)}`);
      if (!note.isConnected) return;
      const items = (held.items || []).map((item) => `<li>${this.esc(item)}</li>`).join("");
      note.innerHTML = UI.callout("warning", "Held by an automated action", UI.facts([
        ["Order", UI.documentNumber(held.order_no)],
        ["Held", held.line_count == null ? "" : this.esc(plural(held.line_count, "line"))],
        ["Reason", this.esc(UI.displayText(held.reason || held.message))],
        [held.role || "Owner", this.esc(held.owner || "Unassigned")],
        ["Next step", this.esc(UI.displayText(held.next_step))],
      ]) + (items ? `<ul class="u-list">${items}</ul>` : ""));
    } catch (error) {
      if (note.isConnected) {
        note.innerHTML = UI.errorState({ title: "Hold unavailable", text: OpsKit.errorText(error, "The hold could not be loaded.") });
      }
    }
  },

  async load() {
    const list = document.getElementById("mrList");
    let data;
    try {
      data = await API.getJSON("/api/material-requests");
    } catch (error) {
      const gone = document.getElementById("mrList");
      if (!gone) return;
      gone.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "material requests", error })
        : UI.errorState({ title: "Material requests could not load", text: OpsKit.errorText(error, "Reload the page to try again.") });
      return;
    }
    if (!list?.isConnected) return;
    const items = await Master.itemNames(data.requests.map((request) => request.product_code));
    if (!list.isConnected) return;
    this.items = items;
    this.requests = data.requests;
    this.canManage = data.can_manage;
    const action = document.getElementById("mrPageActions");
    if (action) {
      const check = data.can_manage ? '<button type="button" class="btn btn-primary" id="mrCheck">Run stock check</button>' : "";
      const upload = data.can_import ? `<a class="btn${check ? "" : " btn-primary"}" id="mrLoad" href="#/demand?tab=load">Load from the ERP</a>` : "";
      action.innerHTML = check + upload;
      action.querySelector("#mrCheck")?.addEventListener("click", () => this.runCheck());
    }
    if (this.record) {
      const row = this.requests.find((entry) => entry.no === this.record);
      list.innerHTML = row ? Master.recordBack("#/material-requests", "Material requests") + this.card(row, this.requests.indexOf(row), this.canManage) :
        UI.emptyState({ title: "Material request unavailable", compact: true });
      this.wireRecord(list, row);
      // the list's Issue button lands here with the issue form already open, on this page
      const start = this.startAction;
      this.startAction = "";
      if (row && start && this.canManage && row.status === "open") this.act(start, row, list.querySelector("[data-mr-form]"));
      return;
    }
    const open = this.requests.filter((row) => row.status === "open");
    const views = [
      { key: "all", label: "All", count: this.requests.length, test: () => true },
      { key: "ready", label: "To issue", count: open.filter((row) => this.setAside(row)).length,
        test: (row) => row.status === "open" && this.setAside(row) },
      { key: "short", label: "Waiting for stock", count: open.filter((row) => !this.setAside(row) || this.shortLines(row)).length,
        test: (row) => row.status === "open" && (!this.setAside(row) || this.shortLines(row) > 0) },
      { key: "closed", label: "Issued", count: this.requests.filter((row) => row.status === "issued").length,
        test: (row) => row.status === "issued" },
    ];
    // the first look is at what the store can act on; with nothing to issue, at what waits for stock
    if (!views.some((view) => view.key === this.filter)) {
      this.filter = views[1].count ? "ready" : views[2].count ? "short" : "all";
    }
    list.innerHTML = '<div class="filter-bar c3-worklist-filters"><label class="table-search"><span class="sr-only">Search material requests</span>' +
      '<input id="mrSearch" type="search" placeholder="Search requests or orders" autocomplete="off"></label>' + UI.filterChips({ label: "Request status", allFirst: true,
      items: views.map((view) => ({ ...view, active: view.key === this.filter })),
    }) + '</div><div data-mr-results></div>';
    let search = "";
    const draw = () => {
      const matches = views.find((view) => view.key === this.filter).test;
      this.drawList(list, this.requests.filter((row) => matches(row) &&
        (!search || [row.no, this.orderRef(row), this.orderLabel(row), row.department_name].some((value) => String(value || "").toLowerCase().includes(search)))));
    };
    UI.bindSearch(list.querySelector("#mrSearch"), (value) => { search = value.trim().toLowerCase(); this.page = 1; draw(); });
    UI.bindFilterChips(list, (key) => { this.filter = key; this.page = 1; draw(); });
    draw();
  },

  setAside(row) {
    return row.lines.some((line) => Number(line.reserved_qty) !== 0);
  },

  shortLines(row) {
    return row.lines.filter((line) => Number(line.short) !== 0).length;
  },

  canIssue(row) {
    return this.canManage && row.status === "open" && this.setAside(row);
  },

  /**
   * Where a material request stands for the store, from its lines: { text, tone, act, reason }. The same words on the
   * list and the record page; `act` marks what the store does next.
   */
  stateOf(row) {
    const store = Boolean(this.canManage);
    const lines = row.lines || [];
    if (row.status === "issued") return { text: "Issued", tone: "received" };
    if (row.status !== "open") return { text: this.STATUS[row.status] || "Closed", tone: "draft", reason: row.cancel_reason || "" };
    if (row.store_check_status === "sent_back") return { text: "Stock check sent back", tone: "waiting", reason: "The planner reviews it" };
    if (row.store_check_status === "rejected") return { text: "Stock check rejected", tone: "rejected" };
    // Until the check is confirmed nothing is set aside: its figures are a proposal, these are the confirmed ones
    if (row.store_check_status === "proposed") return { text: "Stock check to confirm", tone: "waiting", act: store, reason: "Nothing is set aside until the stock check is confirmed" };
    const issued = lines.some((line) => Number(line.issued_qty) > 0);
    if (!this.setAside(row)) {
      if (issued) return { text: "Partly issued", tone: "waiting" };
      const requested = lines.some((line) => (line.requests || []).length);
      if (requested) return { text: "Purchase requested", tone: "sent", reason: [...new Set(lines.flatMap((line) => line.requests || []))].join(", ") };
      return { text: "Waiting for stock", tone: "waiting" };
    }
    if (this.shortLines(row) || row.at_risk) return { text: issued ? "Partly issued" : "Partly set aside", tone: "waiting", act: store, reason: "Some lines are still short" };
    return { text: issued ? "Partly issued" : "Ready to issue", tone: "approved", act: store };
  },

  /** The status in words: a chip only where the store must act, plain text for everything else. */
  workStatus(row) {
    const state = this.stateOf(row);
    return OpsKit.status(state.text, { act: Boolean(state.act), tone: state.tone, reason: state.reason || "" });
  },

  orderRef(row) {
    const ref = row.production_order_no || row.order_no;
    if (!ref || ref === row.no || ref.startsWith(row.no + "/")) return "";
    return row.source_kind === "mrp" ? ref.split("/")[0] : ref;
  },

  orderLabel(row) {
    const labels = { mrp: "MRP plan", manual: "Manual request", joiner: "Joiner plan" };
    return Master.name(row.product_name || this.items?.get(row.product_code), row.product_code,
      labels[row.source_kind] || (this.orderRef(row) ? "Production order" : "—"));
  },

  issueReason(row) {
    if (!this.canManage) return "Only the store team can issue stock";
    if (row.status !== "open") return "Request is closed";
    return "No stock set aside";
  },

  recordHref(row) {
    return "#/material-requests/" + encodeURIComponent(row.no);
  },

  /** The one button of a row: Issue when stock is set aside, Confirm when the stock check waits for the store, else View. */
  nextStepFor(row) {
    if (this.canIssue(row)) return UI.nextStep("Issue", { href: `${this.recordHref(row)}?act=issue` });
    if (this.canManage && row.status === "open" && row.store_check_status === "proposed" && row.store_check_no) {
      return UI.nextStep("Confirm", { href: StoreCheckView.href(row.store_check_no) });
    }
    return UI.nextStep("View", { href: this.recordHref(row) });
  },

  drawList(list, matching) {
    const perPage = 15;
    matching = [...matching].sort((a, b) => (a.need_by || "9999-12-31").localeCompare(b.need_by || "9999-12-31") || a.no.localeCompare(b.no));
    const pages = Math.max(1, Math.ceil(matching.length / perPage));
    this.page = Math.min(this.page, pages);
    const rows = matching.slice((this.page - 1) * perPage, this.page * perPage);
    const box = list.querySelector("[data-mr-results]");
    const bulk = UI.bulkBar({ actions: '<button type="button" class="btn" data-mr-bulk hidden>Issue selected</button>' });
    box.innerHTML = '<div data-mr-table class="card">' + bulk + UI.dataTable({
      label: "Material requests", open: true, select: true, worklist: true, empty: "No material requests",
      columns: [
        { key: "no", label: "Number", type: "doc" }, { key: "item", label: "Item" },
        { key: "short", label: "Parts short", type: "count", width: 104 }, { key: "department", label: "Department", type: "person" },
        { key: "date", label: "Needed by", type: "date" }, { key: "status", label: "Status", type: "status" },
        UI.nextStepColumn(),
      ],
      rows: rows.map((row) => {
        const short = this.shortLines(row);
        return {
          key: row.no,
          values: { no: row.no, item: this.groupLabel(row), short, department: row.department_name, date: row.need_by, status: row.status },
          cells: {
            no: UI.documentNumber(row.no, { href: this.recordHref(row) }),
            item: OpsKit.itemText((row.lines || []).map((line) => line.item_name), this.groupLabel(row),
              [this.groupLabel(row), ...(row.lines || []).map((line) => line.item_name)].join("\n")),
            // the figure counts what is set aside, and nothing is until the stock check is confirmed
            short: row.store_check_status === "proposed" ? "—" : this.esc(`${short} of ${row.lines.length}`),
            department: UI.tableText(row.department_name || "—"),
            date: row.need_by || "—",
            status: this.workStatus(row),
            actions: this.nextStepFor(row),
          },
        };
      }),
    }) + '</div>' + (pages > 1 ? `<div class="filter-bar">
      <button type="button" class="btn btn-sm" data-mr-page="-1"${this.page === 1 ? " disabled" : ""}>Previous</button>
      <span class="cell-muted" role="status">Page ${this.page} of ${pages} · ${plural(matching.length, "request")}</span>
      <button type="button" class="btn btn-sm" data-mr-page="1"${this.page === pages ? " disabled" : ""}>Next</button>
    </div>` : "");
    const byNo = new Map(rows.map((row) => [row.no, row]));
    box.querySelectorAll("tr[data-row-key]").forEach((tr) => {
      const row = byNo.get(tr.dataset.rowKey);
      if (!row || this.canIssue(row)) return;
      const checkbox = tr.querySelector(".suite-select input");
      checkbox.disabled = true;
      checkbox.removeAttribute("data-check-row");
      checkbox.parentElement.title = this.issueReason(row);
    });
    box.querySelectorAll("[data-mr-page]").forEach((button) => {
      button.onclick = () => {
        this.page += Number(button.dataset.mrPage);
        this.drawList(list, matching);
        box.querySelector('[data-mr-page="' + button.dataset.mrPage + '"]:not(:disabled)')?.focus();
      };
    });
    const bulkButton = box.querySelector("[data-mr-bulk]");
    const table = UI.bindTable(box.querySelector("[data-mr-table]"), {
      // a request opens as its full page; the row's Issue button opens it with the issue form ready
      onOpen: (key) => {
        const row = rows.find((entry) => entry.no === key);
        if (row) window.location.hash = this.recordHref(row);
      },
      onSelection: (keys) => { if (bulkButton) bulkButton.hidden = !keys.length; },
    });
    if (bulkButton) bulkButton.onclick = () => this.issueSelected(bulkButton, table.selected());
  },

  groupLabel(row) {
    if (row.source_kind === "production_order" || row.source_kind === "production" || row.product_qty != null) {
      return ["Production order", this.orderRef(row) || row.order_no,
        row.product_name ? `· ${row.product_name}` : "",
        row.product_qty != null ? `× ${UI.quantity(row.product_qty, row.product_uom)}` : ""].filter(Boolean).join(" ");
    }
    if (row.source_kind === "joiner") return `Joiner plan · ${row.department_name || this.orderRef(row)}`;
    return this.orderLabel(row);
  },

  wireRecord(root, row) {
    if (!row) return;
    void OpsKit.mountHistory(root, ...this.historySource(row));
    root.querySelector("[data-mr-items]")?.addEventListener("click", (event) => {
      const tr = event.target.closest("[data-mr-item]");
      if (!tr || event.target.closest("a, button, input, select, textarea") && !event.target.closest("[data-mr-item-open]")) return;
      const line = row.lines.find((entry) => String(entry.line_no) === tr.dataset.mrItem);
      if (line) RequisitionsView.expandItemRow(tr, tr.querySelector("[data-mr-item-open]"),
        () => RequisitionsView.materialItemDetail(row, line));
    });
    root.querySelectorAll("[data-mr]").forEach((button) => button.onclick = () => {
      this.act(button.dataset.mr, row, root.querySelector("[data-mr-form]") || document.querySelector("#mrAction [data-mr-form]"));
    });
    root.querySelectorAll("[data-explain]").forEach((button) => button.onclick = () => this.explain(row, button));
    root.querySelectorAll("[data-safety]").forEach((button) => {
      button.onclick = () => this.useSafety(row, Number(button.dataset.safety.split(":")[1]), button);
    });
    // the batch list is the Stock screen's: asked only by who may open that screen
    if (root.querySelector("[data-mr-batches]") && Auth.can("stock.view", "replenishment.run")) this.loadBatches(root, row);
  },

  async issueSelected(button, keys) {
    const selected = this.requests.filter((row) => keys.includes(row.no) && this.canIssue(row));
    if (!selected.length || !await UI.confirmAction({ title: `Issue stock for ${plural(selected.length, "request")}?`,
      message: selected.map((row) => row.no).join(", "), confirmLabel: "Issue stock" }) || !button.isConnected) return;
    button.disabled = true;
    const results = [];
    const issued = [];
    for (const row of selected) {
      try {
        const result = await this.issue(row);
        results.push([row.no, result.ok ? "Issued" : OpsKit.errorText(result.data, "Could not issue")]);
        if (result.ok) issued.push(row.no);
      } catch {
        results.push([row.no, "Could not reach the server"]);
      }
    }
    this.note('<ul class="u-list">' + results.map(([no, result]) =>
      `<li>${UI.documentNumber(no, { href: `#/material-requests/${encodeURIComponent(no)}` })} · ${this.esc(result)}</li>`).join("") + '</ul>');
    UI.actionToast({ number: issued.length === 1 ? issued[0] : "",
      outcome: issued.length === 1 ? "stock issued" : issued.length ? plural(issued.length, "request") + " issued" : "Stock could not be issued",
      next: { message: issued.length ? "Stock moved to production" : "Review the results in Material requests" },
      href: issued.length === 1 ? "#/material-requests/" + encodeURIComponent(issued[0]) : "#/material-requests",
      kind: issued.length ? "success" : "error" });
    await this.load();
  },

  issue(row, lines) {
    return API.postJSON("/api/material-requests/" + encodeURIComponent(row.no) + "/issue", lines ? { lines } : {});
  },

  /**
   * The page's one primary action and the rest under More. The primary sits on the trail card's status line: Issue once stock
   * is set aside, Confirm stock check while the check waits for the store.
   */
  recordActions(r, i, canManage) {
    const anySetAside = r.lines.some((l) => Number(l.reserved_qty) !== 0);
    if (!canManage || r.status !== "open") return ["", []];
    const toConfirm = r.store_check_status === "proposed" && r.store_check_no;
    const primary = toConfirm
      ? `<a class="btn btn-primary" href="${StoreCheckView.href(r.store_check_no)}">Confirm stock check</a>`
      : anySetAside ? `<button type="button" class="btn btn-primary" data-mr="issue" data-i="${i}" aria-label="Issue for production">Issue</button>` : "";
    return [primary, [anySetAside ? UI.moreItem("Issue part", { icon: "package-export", data: { mr: "part" } }) : "",
      r.lines.some((l) => l.status === "open") ? UI.moreItem("Change a line", { icon: "adjustments", data: { mr: "edit" } }) : "",
      UI.moreItem("Cancel request", { icon: "x", danger: true, data: { mr: "cancel", i } })].filter(Boolean)];
  },

  planningExplanation(r, i) {
    const available = r.status === "open" && r.lines.some((l) => l.status === "open" && (Number(l.short) !== 0 || Number(l.at_risk_qty) !== 0));
    if (!available && !r.explanation) return "";
    return RequisitionsView.detailSection("Planning explanation",
      `<div id="mrExplain${i}">${r.explanation ? this.explanationHtml(r.explanation) : ""}</div>
        ${available ? `<button type="button" class="btn btn-sm" data-explain="${i}">Get explanation</button>` : ""}`);
  },

  /** What the History tab reads: the record type, its number and the dates the request itself carries. */
  historySource(r) {
    const own = RequisitionsView.materialActivity(r, (change) => this.changeWords(change)).map((item) =>
      ["Need updated", "Purchase requested"].includes(item.title) ? { title: `${item.title}: ${item.detail}`, date: item.date } : item);
    return ["material_request", r.no, own];
  },

  card(r, i, canManage) {
    const [primary, more] = this.recordActions(r, i, canManage);
    const items = `${UI.card({ body: this.recordItems(r, i, canManage) })}
      ${r.at_risk ? UI.callout("warning", "Supply at risk", "Some quantities are due after they are needed.") : ""}
      ${r.cancel_reason ? UI.callout("info", "Request cancelled", this.esc(r.cancel_reason)) : ""}`;
    const planning = `${RequisitionsView.insight(r, true)}${this.planningExplanation(r, i)}`;
    const state = this.stateOf(r);
    OpsKit.loadStyles();
    return `<div class="ops-record">${UI.recordHeader({
      number: r.no, title: (this.orderLabel(r) === "—" ? "" : this.orderLabel(r)) +
        (r.product_qty != null && this.orderLabel(r) !== "—" ? ` · ${UI.quantity(r.product_qty, r.product_uom)}` : ""),
      status: OpsKit.headerStatus(state.text, state.tone, state.reason || ""),
      facts: [["Production order", this.orderRef(r) ? UI.documentNumber(this.orderRef(r)) : ""],
        ["Needed by", r.need_by ? UI.listDate(r.need_by) : ""], [Labels.term("department"), this.esc(r.department_name || r.department || "")],
        ["Place", this.esc(r.location_name || "")], ["Parts", this.esc(this.statusLine(r))]],
      more,
    })}${this.trail(r, primary)}<div data-mr-form></div>${UI.tabs("mrTabs", [
      { key: "items", label: "Items", html: items }, { key: "planning", label: "Planning", html: planning },
      { key: "tracker", label: "Tracker", html: UI.card({ body: this.tracker(r) }) }, OpsKit.historyTab(),
    ], "items")}</div>`;
  },

  /** How many parts are set aside, and how many have a request or order still to come (from the lines' own supply). */
  partCounts(r) {
    const lines = r.lines || [];
    const kinds = (line) => new Set((line.supply || []).map((part) => part.doc_type));
    return { setAside: lines.filter((line) => Number(line.reserved_qty) > 0 && Number(line.short) === 0).length,
      noPo: lines.filter((line) => kinds(line).has("request") && !kinds(line).has("po")).length,
      ordered: lines.filter((line) => kinds(line).has("po")).length };
  },

  /**
   * The request's trail card: requested, stock check, stock set aside, what had to be bought, the issue to production. The
   * status line carries the page's one action ("Stock check SC-000001 to confirm · 4 parts still being bought"); without an
   * action for this person there is no line.
   */
  trail(r, action = "") {
    const lines = r.lines || [];
    const lacking = lines.filter((line) => Number(line.lacking_qty) > 0);
    const confirmed = Boolean(r.store_check_status) && r.store_check_status !== "proposed";
    const toConfirm = r.status === "open" && r.store_check_status === "proposed";
    const buys = [...new Set(lines.flatMap((line) => line.requests || []))];
    const issued = lines.some((line) => Number(line.issued_qty) > 0);
    const { setAside, noPo, ordered } = this.partCounts(r);
    const mine = toConfirm && this.canManage;
    const bought = noPo + ordered;
    const status = action && mine
      ? UI.statusLine([{ b: `Stock check ${r.store_check_no} to confirm` }, bought && `${plural(bought, "part")} still being bought`])
      : action ? UI.statusLine([{ b: "Ready to issue" }, `${plural(setAside, "part")} set aside`]) : "";
    return OpsKit.trailCard([
      { name: "Request", done: true, lines: [r.created_at ? UI.listDate(OpsKit.day(r.created_at)) : "", r.requester_name && OpsKit.person(r.requester_name)].filter(Boolean) },
      { name: "Stock check", done: confirmed || this.setAside(r), now: toConfirm, bad: ["sent_back", "rejected"].includes(r.store_check_status),
        href: r.store_check_no && typeof StoreCheckView !== "undefined" ? StoreCheckView.href(r.store_check_no) : "",
        lines: toConfirm ? ["To confirm", mine && OpsKit.withWho(Auth.me?.display_name)].filter(Boolean) : [] },
      { name: "Set aside", done: !lacking.length && this.setAside(r), part: this.setAside(r) && lacking.length > 0,
        lines: this.setAside(r) ? [`${setAside} of ${plural(lines.length, "part")} set aside`] : [] },
      (buys.length || lacking.length > 0) && { name: "Purchase", done: lacking.length > 0 && ordered >= lacking.length,
        part: bought > 0, lines: [bought ? `${plural(bought, "part")} ${ordered && !noPo ? "on order" : "approved"}` : "", noPo ? "No PO yet" : "", ...buys.map((no) => this.esc(no))].filter(Boolean) },
      { name: "Issue", doneName: "Issued", done: r.status === "issued", part: issued },
    ], { label: "Material request progress", stopped: r.status === "cancelled", status, action });
  },

  /** The documents of this request as the Tracker: the production order, the stock check, purchases and orders. */
  tracker(r) {
    const lines = r.lines || [];
    const requestHref = (no) => Auth.can("request.view") ? "#/requisitions/" + encodeURIComponent(no) : "";
    const supply = (type) => [...new Map(lines.flatMap((line) => line.supply || []).filter((part) => part.doc_type === type)
      .map((part) => [part.doc_no, part])).values()];
    const checkWords = { proposed: "To confirm", confirmed: "Confirmed", sent_back: "Sent back", rejected: "Rejected" };
    const state = this.stateOf(r);
    return UI.trackerTree({ label: "Documents of this material request", steps: [
      { name: "Production order", docs: this.orderRef(r) ? [{ no: this.orderRef(r), label: this.orderLabel(r),
        href: Auth.can("mrp.run", "mrp.release", "material.manage") ? "#/plan-tracker" : "" }] : [] },
      { name: "Material request", docs: [{ no: r.no, label: r.department_name || "", status: state.text, date: r.need_by, dateLabel: "needed", current: true }] },
      { name: "Stock check", docs: r.store_check_no ? [{ no: r.store_check_no, status: checkWords[r.store_check_status] || "",
        href: typeof StoreCheckView !== "undefined" ? StoreCheckView.href(r.store_check_no) : "" }] : [] },
      { name: "Purchase requests", docs: [...new Set(lines.flatMap((line) => line.requests || []))].map((no) => ({ no, href: requestHref(no) })) },
      { name: "RFQs", docs: supply("rfq").map((part) => ({ no: part.doc_no,
        href: Auth.can("rfq.create", "rfq.send", "po.approve") ? "#/rfqs/" + encodeURIComponent(part.doc_no) : "" })) },
      { name: "Purchase orders", docs: supply("po").map((part) => ({ no: part.doc_no, href: ReceivingView.orderHref(part.doc_no),
        status: part.timely ? "In time" : "Late", date: part.date, dateLabel: part.date_kind === "promised" ? "promised" : "due" })) },
    ] });
  },

  recordItems(r, i, canManage) {
    if (!r.lines.length) return UI.recordEmpty("No items recorded.");
    return `<div class="table-wrap" data-mr-items>
          <table class="data-table" aria-label="Items">
            <thead><tr><th scope="col">Item</th><th scope="col" class="num">Needed</th><th scope="col" class="num">Set aside</th><th scope="col" class="num">Issued</th><th scope="col" class="num">Short</th><th scope="col" class="num">Arriving late</th><th scope="col">Asked for</th><th scope="col">Where it stands</th>${this.canIssue(r) ? '<th scope="col">Batch</th>' : ""}</tr></thead>
            <tbody>
              ${r.lines.map((l) => `
                <tr data-mr-item="${this.esc(l.line_no)}">
                  <td><button type="button" class="suite-record" data-mr-item-open aria-expanded="false">
                    ${UI.nameAndCode(l.item_name, l.item_code)}</button>${OpsKit.minimumLot(l)}</td>
                  <td class="num">${this.esc(UI.quantity(l.need_qty, l.uom))}${l.basis === "net" ? " net" : ""}</td>
                  <td class="num">${this.esc(formatQty(l.reserved_qty, l.uom))}</td>
                  <td class="num">${this.esc(formatQty(l.issued_qty, l.uom))}</td>
                  <td class="num">${Number(l.short) === 0 ? `<span class="cell-muted">—</span>` : `<strong>${this.esc(formatQty(l.short))}</strong>`}</td>
                  <td class="num">${Number(l.at_risk_qty) === 0 ? `<span class="cell-muted">—</span>` : this.esc(formatQty(l.at_risk_qty))}</td>
                  <td class="cell-muted">${this.askedFor(l)}${canManage && r.status === "open" && (l.causes || []).includes("safety_stock") ? `<div><button type="button" class="btn btn-sm" data-safety="${i}:${l.line_no}">Use safety stock</button></div>` : ""}${l.last_rejected ? `<div>${UI.documentNumber(l.last_rejected)} was rejected. Run the stock check to review it.</div>` : ""}</td>
                  <td data-label="Where it stands">${this.standsText(l, r)}</td>
                  ${this.canIssue(r) ? `<td data-mr-batches="${this.esc(l.item_code)}" title="No open batch at this location"><span class="cell-muted">—</span></td>` : ""}
                </tr>`).join("")}
            </tbody>
          </table>
        </div>`;
  },

  /**
   * Where a part stands, in plain words (never a chip): what is set aside or issued, and for the rest what the lines' own supply
   * says: a request being sourced is "Approved, no PO yet", a quotation request "Quotes asked", an order "On order".
   */
  standsText(line, request = {}) {
    // until the stock check is confirmed nothing is set aside, so "Short" would be a guess
    if (request.store_check_status === "proposed") return "To confirm";
    const need = Number(line.need_qty);
    const kinds = new Set((line.supply || []).map((part) => part.doc_type));
    // one phrase: what is still to come beats "Set aside" (the Set aside column already says how much)
    const coming = kinds.has("po") ? "On order" : kinds.has("rfq") ? "Quotes asked" : kinds.has("request") ? "Approved, no PO yet" : "";
    const words = [Number(line.issued_qty) >= need && need > 0 ? "Issued" : coming || (Number(line.reserved_qty) > 0 ? "Set aside" : ""),
      Number(line.short) > 0 && !kinds.size && !Number(line.reserved_qty) ? "Short" : ""].filter(Boolean);
    return words.length ? this.esc(words.join(" · ")) : '<span class="cell-muted">—</span>';
  },

  async loadBatches(root, row) {
    const result = await API.getJSON(`/api/inventory/batches?location=${encodeURIComponent(row.location_code)}&open_only=true`).catch(() => null);
    if (!root.isConnected || !result) return;
    const byItem = new Map();
    for (const batch of result.batches || []) {
      if (batch.expiry_date && batch.expiry_date < businessToday()) continue;
      if (!byItem.has(batch.item_code)) byItem.set(batch.item_code, []);
      byItem.get(batch.item_code).push([batch.batch_no, UI.quantity(batch.on_hand, batch.uom)].join(" · "));
    }
    root.querySelectorAll("[data-mr-batches]").forEach((cell) => {
      const matches = byItem.get(cell.dataset.mrBatches);
      if (!matches?.length) return;
      cell.removeAttribute("title");
      cell.innerHTML = matches.map((batch) => UI.tableText(batch)).join("");
    });
  },

  /** The request's parts in counts: "6 parts · 2 short · 1 late". */
  statusLine(r) {
    const n = r.lines.length;
    if (r.status !== "open") return plural(n, "part");
    const short = r.lines.filter((l) => Number(l.short) !== 0).length;
    const late = r.lines.filter((l) => Number(l.at_risk_qty) !== 0).length;
    return [plural(n, "part"), short && `${short} short`, late && `${late} late`].filter(Boolean).join(" · ");
  },

  // What is still coming for a line: each document with its date, and whether it comes in time.
  askedFor(l) {
    if (Number(l.requested_qty) === 0) return "—";
    const requestHref = (no) => Auth.can("request.view") ? "#/requisitions/" + encodeURIComponent(no) : "";
    const link = (s) => {
      if (s.doc_type === "po") return ReceivingView.orderHref(s.doc_no);
      if (s.doc_type === "rfq") return Auth.can("rfq.create", "rfq.send", "po.approve") ? "#/rfqs/" + encodeURIComponent(s.doc_no) : "";
      return requestHref(s.doc_no);
    };
    const when = { promised: "promised", need_by: "due", today: "overdue" };
    if (!(l.supply || []).length) {
      return `${this.esc(formatQty(l.requested_qty))} on ${(l.requests || []).map((n) => UI.documentNumber(n, { href: requestHref(n) })).join(", ")}`;
    }
    return l.supply.map((s) => `<div>${this.esc(formatQty(s.qty))} on ${UI.documentNumber(s.doc_no, { href: link(s) })} · ${s.date_kind === "today" ? when.today : `${when[s.date_kind] || ""} ${UI.listDate(s.date)}`}${s.timely || s.date_kind === "today" ? "" : ", late"}</div>`).join("");
  },

  explanationHtml(e) {
    if (e.status === "off") return "";
    if (e.status !== "accepted") {
      const causes = { safety_stock: "safety stock", no_supply: "no supply", late_supply: "late supply" };
      const facts = (e.facts || []).map((f) => `${this.esc(f.item_code)}: needs ${this.esc(formatQty(f.need))}, set aside ${this.esc(formatQty(f.set_aside))}, in time ${this.esc(formatQty(f.timely))}, late ${this.esc(formatQty(f.late))}, at risk ${this.esc(formatQty(f.at_risk))}, short ${this.esc(formatQty(f.short))}${(f.causes || []).length ? ` (${(f.causes || []).map((c) => this.esc(causes[c] || c.replace(/_/g, " "))).join(", ")})` : ""}`);
      return `<div class="cell-muted">The figures, without an explanation</div>
        ${facts.length ? `<ul class="u-list">${facts.map((fact) => `<li>${fact}</li>`).join("")}</ul>` : ""}`;
    }
    return `<div class="u-stack-sm" role="note">
      <div><strong>The assistant's reading</strong> <small class="cell-muted">Written by the assistant</small></div>
      <div>${this.esc(e.summary)}</div>${(e.lines || []).map((ln) => `<div class="cell-muted">Line ${this.esc(ln.line_no)}: ${this.esc(ln.text)}</div>`).join("")}
    </div>`;
  },

  async explain(r, button) {
    const i = this.requests.indexOf(r);
    const box = document.getElementById(`mrExplain${i}`);
    const label = button.innerHTML;
    button.textContent = "Explaining…";
    button.disabled = true;
    try {
      const res = await API.postJSON(`/api/material-requests/${encodeURIComponent(r.no)}/explain`, {});
      if (box) box.innerHTML = res.ok ? this.explanationHtml(res.data) : `<p class="cell-muted">${this.esc(OpsKit.errorText(res.data, "The explanation could not load."))}</p>`;
      if (res.ok) UI.actionToast({ number: r.no, outcome: "planning explanation updated",
        next: { message: "View it on the material request" }, href: "#/material-requests/" + encodeURIComponent(r.no) });
    } catch {
      if (box) box.innerHTML = `<p class="cell-muted">The assistant could not explain this request. Try again.</p>`;
    } finally {
      button.innerHTML = label;
      button.disabled = false;
    }
  },

  // A line short only because of safety stock: ask the manager to use it for this line.
  useSafety(r, lineNo, button) {
    const line = r.lines.find((l) => l.line_no === lineNo);
    const cell = button.parentElement;
    cell.innerHTML = `<label class="field">Reason for using safety stock<input autocomplete="off"></label>
      <button type="button" class="btn btn-sm">Ask</button><div class="field-error" role="alert"></div>`;
    const input = cell.querySelector("input");
    const ask = cell.querySelector(".btn");
    const err = cell.querySelector(".field-error");
    input.focus();
    ask.addEventListener("click", async () => {
      err.textContent = "";
      if (!input.value.trim()) { err.textContent = "Enter the reason for using safety stock."; return; }
      ask.disabled = true;
      let res;
      try {
        res = await API.postJSON("/api/inventory/safety-overrides", {
          kind: "material", mr_no: r.no, line_no: lineNo, qty: line.lacking_qty, reason: input.value,
        });
      } catch {
        res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
      } finally {
        ask.disabled = false;
      }
      if (res.ok) {
        const owner = res.data.approver_hint || "the manager";
        cell.textContent = `Sent to ${owner}`;
        UI.actionToast({ number: r.no, outcome: "safety stock requested", next: { message: "Waiting for approval", next_owner: owner },
          href: "#/material-requests/" + encodeURIComponent(r.no) });
      }
      else err.textContent = OpsKit.errorText(res.data, "The request was not sent.");
    });
  },

  note(html) {
    const box = document.getElementById("mrNote");
    if (box) box.innerHTML = html ? `<div class="panel" role="status">${html}</div>` : "";
  },

  async runCheck() {
    const button = document.getElementById("mrCheck");
    if (button) { button.disabled = true; button.textContent = "Working out…"; }
    let res;
    try {
      res = await API.postJSON("/api/material-requests/check", {});
    } catch {
      res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
    } finally {
      if (button) { button.disabled = false; button.textContent = "Run stock check"; }
    }
    if (!res.ok) {
      this.note(this.esc(OpsKit.errorText(res.data, "The stock check did not work.")));
      UI.toast(OpsKit.errorText(res.data, "The stock check did not work."), "error");
      return;
    }
    const proposals = [...(res.data.proposals || []), ...(res.data.pending || [])];
    const held = (res.data.held || []).map((h) =>
      `<li>${this.esc(UI.displayText(h.message))} ${h.case_key
        ? `<a href="#/material-requests?case=${encodeURIComponent(h.case_key)}">View case</a>`
        : ""}</li>`).join("");
    const counts = proposals
      .map((p) => {
        const request = this.requests.find((row) => row.order_no === p.order_no);
        return `${UI.documentNumber(StoreCheckView.orderLabel(request || p))} · ${UI.documentNumber(p.no, { href: `#/store-check/${encodeURIComponent(p.no)}` })}${p.short ? `, ${plural(p.short, "line")} short` : ", all covered"}`;
      })
      .join("<br>");
    const workedOut = proposals.length
      ? `Stock check worked out. Nothing is set aside and nothing is bought until the storekeeper confirms it:<br>${counts}`
      : "";
    const holds = held ? UI.callout("warning", "Held by an automated action", `<ul class="u-list">${held}</ul>`) : "";
    this.note(workedOut + holds || "Stock check worked out. Nothing new to look at.");
    const first = proposals[0];
    UI.toast(
      first ? `Stock check ${first.no}${proposals.length > 1 ? ` and ${proposals.length - 1} more` : ""} · Waiting for Stores to confirm` :
        held ? "Stock checks were held for review. Review the reasons on Material requests." : "Stock check complete. Nothing new to confirm.",
      "success",
      first ? `#/store-check/${encodeURIComponent(first.no)}` : "#/material-requests",
    );
    await this.load();
  },

  act(kind, r, box) {
    if (!box) return;
    if (kind === "edit") { this.editLine(r, box); return; }
    const issue = kind === "issue" || kind === "part";
    const partial = kind === "part";
    box.innerHTML = `
      <div class="panel">
        <div class="panel-title">${issue ? "Issue for production" : "Cancel request"}: ${this.esc(r.no)}${r.order_no ? ` (${this.esc(r.order_no)})` : ""}</div>
        ${partial ? this.partialFields(r) : ""}
        ${issue ? '<label class="u-row"><input type="checkbox" data-print-issue> Print issue slip</label>' : `<label class="field">Cancellation reason<input id="mrWhy" autocomplete="off" required></label>`}
        ${UI.formActions({ primary: `<button type="button" class="btn btn-primary btn-sm" id="mrSave">${partial ? "Issue selected quantities" : issue ? "Issue what is set aside" : "Cancel request"}</button>`,
          secondary: '<button type="button" class="btn btn-sm" id="mrBack">Back</button>' })}
        <div id="mrErr" class="field-error" role="alert"></div>
      </div>`;
    box.querySelector("#mrBack").addEventListener("click", () => { box.innerHTML = ""; });
    const save = box.querySelector("#mrSave");
    if (issue) save.focus();
    else box.querySelector("#mrWhy").focus();
    save.addEventListener("click", async () => {
      const err = box.querySelector("#mrErr");
      err.textContent = "";
      const reason = issue ? "" : document.getElementById("mrWhy").value.trim();
      let quantities;
      if (issue) {
        const fields = [...box.querySelectorAll("[data-issue-qty]")];
        if (partial) {
          const invalid = fields.find((input) => quantityError(input, { unit: input.dataset.unit, optional: true }));
          if (invalid) { invalid.focus(); return; }
          quantities = Object.fromEntries(fields.filter((input) => Number(input.value) > 0).map((input) => [input.dataset.issueQty, input.value]));
          if (!Object.keys(quantities).length) { err.textContent = "Enter a quantity to issue."; return; }
        }
        const setAside = r.lines.filter((l) => Number(partial ? quantities[l.line_no] : l.issuable_qty ?? l.reserved_qty) > 0)
          .map((l) => `${UI.quantity(partial ? quantities[l.line_no] : l.issuable_qty ?? l.reserved_qty, l.uom)} ${l.item_name}`).join(", ");
        if (!await UI.confirmAction({ title: `Issue stock to ${r.order_no}?`,
          message: `Move ${setAside || "the set-aside stock"} out of Stores.`, confirmLabel: "Issue stock" })) return;
      } else {
        if (!reason) { err.textContent = "Enter a cancellation reason."; return; }
        if (!await UI.confirmAction({ title: `Cancel ${r.no} (${r.order_no})?`,
          message: "Its set-aside stock goes back to the shelf.", confirmLabel: "Cancel request", cancelLabel: "Go back", danger: true })) return;
      }
      if (!save.isConnected) return;
      const print = issue && box.querySelector("[data-print-issue]")?.checked ? window.open("", "_blank") : null;
      if (print) print.opener = null;
      save.disabled = true;
      let res;
      try {
        res = issue
          ? await this.issue(r, quantities)
          : await API.postJSON(`/api/material-requests/${encodeURIComponent(r.no)}/cancel`, { reason });
      } catch {
        res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
      } finally {
        save.disabled = false;
      }
      if (!res.ok) {
        print?.close();
        err.textContent = OpsKit.errorText(res.data);
        UI.toast(err.textContent, "error");
        return;
      }
      if (print) this.printIssue(print, r, res.data.issued || {});
      this.note(issue
        ? `Issued: ${Object.entries(res.data.issued || {}).map(([k, v]) => `${this.esc(k)} ${this.esc(formatQty(v))}`).join(", ")}.`
        : `${this.esc(r.no)} cancelled; its stock is free again.${(res.data.requests_cancelled || []).length ? ` Cancelled ${this.esc(res.data.requests_cancelled.join(", "))}.` : ""}${(res.data.cases || []).length ? ` The buyer has ${plural(res.data.cases.length, "case")}${(res.data.purchase_requests_left || []).length ? ` for ${this.esc(res.data.purchase_requests_left.join(", "))}` : ""}.` : ""}`);
      const cancelled = res.data.requests_cancelled || [];
      const buyerCases = res.data.cases || [];
      UI.actionToast({ number: r.no, outcome: issue ? `stock issued to ${r.order_no}` : "cancelled",
        next: { message: issue ? "" : "Reserved stock released", documents: cancelled.map((no) => ({ no })) },
        detail: buyerCases.length ? `${plural(buyerCases.length, "case")} with the buyer` : "",
        href: "#/material-requests/" + encodeURIComponent(r.no) });
      const panel = box.closest("dialog");
      if (panel) { UI.moveToasts(panel); panel.querySelector("[data-close-panel]").click(); }
      await this.load();
    });
  },

  /**
   * Change one open line: a new quantity (in the stock unit; zero cancels the line) or need-by, with a reason. Less needed
   * releases stock and cuts requests not yet with the buyer; more is bought by the stock check that runs again.
   */
  editLine(r, box) {
    const open = r.lines.filter((l) => l.status === "open");
    box.innerHTML = `
      <div class="panel" data-mr-edit>
        <div class="panel-title">Change a line: ${this.esc(r.no)}</div>
        <div class="form-grid">
          <label>Line<select name="line">${open.map((l) => `<option value="${this.esc(l.line_no)}" data-qty="${this.esc(l.need_qty)}" data-need="${this.esc(l.need_by || r.need_by || "")}">${this.esc(l.item_code)} · ${this.esc(l.item_name || "")} (${this.esc(UI.quantity(l.need_qty, l.uom))})</option>`).join("")}</select></label>
          <label>Quantity needed<input name="qty" inputmode="decimal" required></label>
          <label>Needed by<input type="date" name="need_by" required></label>
          <label>Reason<input name="reason" required autocomplete="off"></label>
        </div>
        <p class="help">Zero cancels the line. Less releases what is set aside and cuts requests the buyer does not have yet; more is bought through the stock check.</p>
        ${UI.formActions({ primary: '<button type="button" class="btn btn-primary btn-sm" data-mr-edit-save>Save change</button>',
          secondary: '<button type="button" class="btn btn-sm" data-mr-edit-back>Back</button>' })}
        <div class="field-error" data-mr-edit-error role="alert"></div>
      </div>`;
    const panel = box.querySelector("[data-mr-edit]");
    const pick = panel.querySelector('[name="line"]');
    const fill = () => {
      const option = pick.selectedOptions[0];
      panel.querySelector('[name="qty"]').value = option ? formatQty(option.dataset.qty) : "";
      panel.querySelector('[name="need_by"]').value = option ? String(option.dataset.need).slice(0, 10) : "";
    };
    pick.addEventListener("change", fill);
    fill();
    panel.querySelector("[data-mr-edit-back]").addEventListener("click", () => { box.innerHTML = ""; });
    panel.querySelector('[name="qty"]').focus();
    const save = panel.querySelector("[data-mr-edit-save]");
    save.addEventListener("click", async () => {
      const err = panel.querySelector("[data-mr-edit-error]");
      const reason = panel.querySelector('[name="reason"]').value.trim();
      err.textContent = reason ? "" : "Say why the line changes.";
      if (!reason) return;
      save.disabled = true;
      const res = await API.putJSON(`/api/material-requests/${encodeURIComponent(r.no)}/lines/${encodeURIComponent(pick.value)}`, {
        qty: panel.querySelector('[name="qty"]').value.trim(), need_by: panel.querySelector('[name="need_by"]').value || null, reason,
      }).catch(() => ({ ok: false, data: { detail: "The screen could not reach the server just now. Try again." } }));
      save.disabled = false;
      if (!res.ok) { err.textContent = OpsKit.errorText(res.data); return; }
      UI.toast(`${r.no} line ${pick.value} changed`, "success", "#/material-requests/" + encodeURIComponent(r.no));
      await this.load();
    });
  },

  partialFields(row) {
    return UI.formSection("Issue quantities", row.lines.filter((line) => line.status === "open" && Number(line.reserved_qty) > 0).map((line) => `
      <label class="field">${this.esc(line.item_name)} · ${this.esc(UI.quantity(line.reserved_qty, line.uom))} set aside
        <input type="number" min="0" max="${this.esc(line.reserved_qty)}" step="${line.whole_quantity ? "1" : "0.0001"}" data-unit="${this.esc(line.uom)}" data-issue-qty="${this.esc(line.line_no)}" value="${this.esc(line.issuable_qty ?? line.reserved_qty)}">
      </label>`).join(""));
  },

  printIssue(page, row, issued) {
    page.document.title = `Issue slip · ${row.no}`;
    page.document.body.innerHTML = `<main><h1>Issue slip</h1><p>${this.esc(row.no)} · ${this.esc(row.department_name)} · ${UI.date(businessToday())}</p>
      <ul>${Object.entries(issued).map(([code, qty]) => {
        const line = row.lines.find((entry) => entry.item_code === code);
        return `<li>${this.esc(line?.item_name || code)} · ${this.esc(UI.quantity(qty, line?.uom))}</li>`;
      }).join("")}</ul><p>Received by ____________________</p></main>`;
    page.print();
  },
};
