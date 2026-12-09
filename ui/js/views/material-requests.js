/**
 * Material requests: what each production order needs from the store. The store check sets free stock aside (earliest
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
    return parts.join(" · ") || change.what.map((word) => word.replaceAll("_", " ")).join(", ");
  },

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  async render(container, params = {}) {
    this.record = params.id ? decodeURIComponent(params.id) : null;
    this.startAction = this.record && ["issue", "part", "cancel"].includes(params.act) ? params.act : "";
    this.filter = "open";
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
        note.innerHTML = UI.errorState({ title: "Hold unavailable", text: error.detail || "The hold could not be loaded." });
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
        : UI.errorState({ title: "Couldn't load material requests", text: (error && error.detail) || "Reload the page to try again." });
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
      const check = data.can_manage ? '<button type="button" class="btn btn-primary" id="mrCheck">Run store check</button>' : "";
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
      { key: "ready", label: "To issue", count: open.filter((row) => this.setAside(row)).length,
        test: (row) => row.status === "open" && this.setAside(row) },
      { key: "short", label: "Waiting for stock", count: open.filter((row) => !this.setAside(row) || this.shortLines(row)).length,
        test: (row) => row.status === "open" && (!this.setAside(row) || this.shortLines(row) > 0) },
      { key: "closed", label: "Issued", count: this.requests.filter((row) => row.status === "issued").length,
        test: (row) => row.status === "issued" },
      { key: "open", label: "Open", count: open.length, test: (row) => row.status === "open" },
      { key: "all", label: "All", count: this.requests.length, test: () => true },
    ];
    list.innerHTML = '<div class="filter-bar c3-worklist-filters"><label class="table-search"><span class="sr-only">Search material requests</span>' +
      '<input id="mrSearch" type="search" placeholder="Search requests or orders" autocomplete="off"></label>' + UI.filterChips({ label: "Request status",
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

  workStatus(row) {
    if (row.status === "issued") return UI.statusChip("Issued", "done");
    if (row.status !== "open") return UI.statusChip(this.STATUS[row.status] || "Closed");
    if (row.store_check_status === "sent_back") return UI.statusChip("Stock check sent back", "waiting");
    if (row.store_check_status === "rejected") return UI.statusChip("Stock check rejected", "blocked");
    // Until the check is confirmed nothing is set aside: its figures are a proposal, these are the confirmed ones
    if (row.store_check_status === "proposed") return UI.statusChip("Stock check to confirm", "waiting");
    if (!this.setAside(row)) return UI.statusChip("Waiting for stock", "waiting");
    if (this.shortLines(row) || row.at_risk) return UI.statusChip("Partly ready", "waiting");
    return UI.statusChip("Ready to issue", "done");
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

  drawList(list, matching) {
    const perPage = 15;
    const grouped = new Map();
    for (const row of matching) {
      const label = this.groupLabel(row);
      if (!grouped.has(label)) grouped.set(label, []);
      grouped.get(label).push(row);
    }
    matching = [...grouped.values()].flat();
    const pages = Math.max(1, Math.ceil(matching.length / perPage));
    this.page = Math.min(this.page, pages);
    const rows = matching.slice((this.page - 1) * perPage, this.page * perPage);
    const box = list.querySelector("[data-mr-results]");
    const bulk = UI.bulkBar({ actions: '<button type="button" class="btn" data-mr-bulk disabled>Issue selected</button>' });
    box.innerHTML = '<div data-mr-table>' + bulk + UI.dataTable({
      label: "Material requests", open: true, select: true, empty: "No material requests",
      columns: [
        { key: "order", label: "Order and material request" }, { key: "date", label: "Due date" },
        { key: "short", label: "Lines short", width: 92, numeric: true }, { key: "covered", label: "Lines covered", width: 104, numeric: true },
        { key: "status", label: "Status", width: 120 }, { key: "actions", label: "", width: 68, sort: false },
      ],
      rows: rows.map((row) => {
        const short = this.shortLines(row);
        const covered = row.lines.filter((line) => Number(line.need_qty) > 0 &&
          Number(line.short) === 0 && Number(line.at_risk_qty) === 0 &&
          (Number(line.reserved_qty) || Number(line.issued_qty) || Number(line.requested_qty))).length;
        return {
          key: row.no,
          group: this.groupLabel(row),
          values: { request: row.no, order: this.orderRef(row) || this.orderLabel(row), date: row.need_by, short, covered, status: row.status },
          cells: {
            order: UI.recordButton([`Material request ${row.no}`, row.department_name].filter(Boolean).join(" · ")) +
              `<div class="cell-muted">${UI.documentNumber(row.no)}${this.orderRef(row) ? ` · ${UI.documentNumber(this.orderRef(row))}` : ""}</div>`,
            date: UI.date(row.need_by),
            // the figures count what is set aside, and nothing is until the store check is confirmed
            short: row.store_check_status === "proposed" ? "—" : this.esc(short),
            covered: row.store_check_status === "proposed" ? "—" : this.esc(covered),
            status: this.workStatus(row),
            actions: this.canIssue(row) ? '<button type="button" class="btn btn-sm" data-row-open data-mr-issue>Issue</button>' :
              `<span title="${this.esc(this.issueReason(row))}"><button type="button" class="btn btn-sm" disabled>Issue</button></span>`,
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
      onOpen: (key, opener) => {
        const row = rows.find((entry) => entry.no === key);
        if (!row) return;
        // a request opens as its full page; Issue opens it with the issue form ready
        const href = "#/material-requests/" + encodeURIComponent(row.no);
        window.location.hash = opener?.matches("[data-mr-issue]") ? `${href}?act=issue` : href;
      },
      onSelection: (keys) => { if (bulkButton) bulkButton.disabled = !keys.length; },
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
    void UI.activity(root.querySelector("[data-record-activity]"), { type: "material_request", id: row.no });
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
    if (root.querySelector("[data-mr-batches]")) this.loadBatches(root, row);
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
        results.push([row.no, result.ok ? "Issued" : result.data.detail || "Could not issue"]);
        if (result.ok) issued.push(row.no);
      } catch {
        results.push([row.no, "Could not reach the server"]);
      }
    }
    this.note('<ul class="u-list">' + results.map(([no, result]) =>
      `<li>${UI.documentNumber(no, { href: `#/material-requests/${encodeURIComponent(no)}` })} · ${this.esc(result)}</li>`).join("") + '</ul>');
    UI.actionToast({ number: issued.length === 1 ? issued[0] : "",
      outcome: issued.length === 1 ? "stock issued" : issued.length ? plural(issued.length, "request") + " issued" : "Stock could not be issued",
      next: { message: issued.length ? "Stock moved to production" : "Review the results in Material Requests" },
      href: issued.length === 1 ? "#/material-requests/" + encodeURIComponent(issued[0]) : "#/material-requests",
      kind: issued.length ? "success" : "error" });
    await this.load();
  },

  issue(row, lines) {
    return API.postJSON("/api/material-requests/" + encodeURIComponent(row.no) + "/issue", lines ? { lines } : {});
  },

  recordActions(r, i, canManage) {
    const anySetAside = r.lines.some((l) => Number(l.reserved_qty) !== 0);
    if (!canManage || r.status !== "open") return "";
    const cancel = `<button type="button" class="btn btn-sm" data-mr="cancel" data-i="${i}">Cancel request</button>`;
    return `<div class="btn-row">${anySetAside ? `<button type="button" class="btn btn-sm btn-primary" data-mr="issue" data-i="${i}">Issue for production</button>` : ""}
      ${anySetAside ? '<button type="button" class="btn btn-sm" data-mr="part">Issue part</button>' : ""}
      ${cancel}</div>`;
  },

  planningExplanation(r, i) {
    const available = r.status === "open" && r.lines.some((l) => l.status === "open" && (Number(l.short) !== 0 || Number(l.at_risk_qty) !== 0));
    if (!available && !r.explanation) return "";
    return RequisitionsView.detailSection("Planning explanation",
      `<div id="mrExplain${i}">${r.explanation ? this.explanationHtml(r.explanation) : ""}</div>
        ${available ? `<button type="button" class="btn btn-sm" data-explain="${i}">Get explanation</button>` : ""}`);
  },

  recordActivity(r) {
    return RequisitionsView.materialActivity(r, (change) => this.changeWords(change));
  },

  card(r, i, canManage) {
    const header = UI.objectHeader({
      title: this.orderLabel(r) === "—" ? "Material request" : this.orderLabel(r), number: r.no, status: this.workStatus(r),
      facets: [["Owner", "Store team"], ["Need by", UI.date(r.need_by)], ["Next step", this.statusLine(r, this.setAside(r))],
        ["Order", this.orderRef(r) ? UI.documentNumber(this.orderRef(r)) : ""],
        [Labels.term("department"), this.esc(r.department_name || r.department || "")]],
      actions: this.recordActions(r, i, canManage),
    });
    return `${header}<div class="doc-layout req-object-layout">
      <div class="doc-main">
        <div data-mr-form></div>
        ${UI.card({ title: "Items", body: this.recordItems(r, i, canManage) })}
        ${r.at_risk ? UI.callout("warning", "Supply at risk", "Some quantities are due after they are needed.") : ""}
        ${r.cancel_reason ? UI.callout("info", "Request cancelled", this.esc(r.cancel_reason)) : ""}
      </div>
      <aside class="doc-side">${RequisitionsView.insight(r, true)}
        <div data-record-activity></div>
        ${UI.card({ title: "Activity", body: UI.timeline(this.recordActivity(r).reverse()) })}
        ${RequisitionsView.materialRelated(r)}${this.planningExplanation(r, i)}
      </aside>
    </div>`;
  },

  recordItems(r, i, canManage) {
    if (!r.lines.length) return UI.recordEmpty("No items recorded.");
    return `<div class="table-wrap" data-mr-items>
          <table class="data-table" aria-label="Items">
            <thead><tr><th scope="col">Item</th><th scope="col" class="num">Needed</th><th scope="col" class="num">Set aside</th><th scope="col" class="num">Issued</th><th scope="col" class="num">Short</th><th scope="col">Asked for</th>${this.canIssue(r) ? '<th scope="col">Batch</th>' : ""}</tr></thead>
            <tbody>
              ${r.lines.map((l) => `
                <tr data-mr-item="${this.esc(l.line_no)}">
                  <td><button type="button" class="suite-record" data-mr-item-open aria-expanded="false">
                    ${UI.nameAndCode(l.item_name, l.item_code)}</button></td>
                  <td class="num">${this.esc(UI.quantity(l.need_qty, l.uom))}${l.basis === "net" ? " net" : ""}</td>
                  <td class="num">${this.esc(formatQty(l.reserved_qty, l.uom))}</td>
                  <td class="num">${this.esc(formatQty(l.issued_qty, l.uom))}</td>
                  <td class="num">${Number(l.short) === 0 ? `<span class="cell-muted">0</span>` : `<strong>${this.esc(formatQty(l.short))}</strong>`}${Number(l.at_risk_qty) !== 0 ? `<div class="cell-muted">${this.esc(formatQty(l.at_risk_qty))} covered only by late supply</div>` : ""}${canManage && r.status === "open" && (l.causes || []).includes("safety_stock") ? `<div><button type="button" class="btn btn-sm" data-safety="${i}:${l.line_no}">Use safety stock</button></div>` : ""}</td>
                  <td class="cell-muted">${this.askedFor(l)}${l.last_rejected ? `<div>${UI.documentNumber(l.last_rejected)} was rejected. Run the store check to review it.</div>` : ""}</td>
                  ${this.canIssue(r) ? `<td data-mr-batches="${this.esc(l.item_code)}">No open batch at this location</td>` : ""}
                </tr>`).join("")}
            </tbody>
          </table>
        </div>`;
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
      if (matches?.length) cell.innerHTML = matches.map((batch) => UI.tableText(batch)).join("");
    });
  },

  /** One sentence on what the request needs from the store, in counts only. */
  statusLine(r, anySetAside) {
    const n = r.lines.length;
    if (r.status === "issued") return plural(n, "line") + " issued";
    if (r.status === "cancelled") return "Closed";
    if (r.store_check_status === "sent_back") return "Planner to review the stock check";
    if (r.store_check_status === "rejected") return "Stock check closed";
    if (r.store_check_status === "proposed") return "Stock check waiting for confirmation · nothing is set aside until then";
    const short = r.lines.filter((l) => Number(l.short) !== 0).length;
    const late = r.lines.filter((l) => Number(l.at_risk_qty) !== 0).length;
    if (short) return plural(short, "line") + " short · " + n + " total" + (anySetAside ? " · Ready to issue" : "");
    if (late) return plural(late, "line") + " with late supply";
    return anySetAside ? "Ready to issue" : "Stock check";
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
    const when = { promised: "promised", need_by: "due", today: "overdue, counted as" };
    if (!(l.supply || []).length) {
      return `${this.esc(formatQty(l.requested_qty))} on ${(l.requests || []).map((n) => UI.documentNumber(n, { href: requestHref(n) })).join(", ")}`;
    }
    return l.supply.map((s) => `${this.esc(formatQty(s.qty))} on ${UI.documentNumber(s.doc_no, { href: link(s) })}, ${when[s.date_kind] || ""} ${UI.date(s.date)}${s.timely ? "" : " (late)"}`).join("<br>");
  },

  explanationHtml(e) {
    if (e.status === "off") return `<p class="cell-muted">Explanations are switched off. The figures are in the table.</p>`;
    if (e.status !== "accepted") {
      const facts = (e.facts || []).map((f) => `${this.esc(f.item_code)}: needs ${this.esc(formatQty(f.need))}, set aside ${this.esc(formatQty(f.set_aside))}, in time ${this.esc(formatQty(f.timely))}, late ${this.esc(formatQty(f.late))}, at risk ${this.esc(formatQty(f.at_risk))}, short ${this.esc(formatQty(f.short))} (${(f.causes || []).map((c) => this.esc(c.replace(/_/g, " "))).join(", ")})`);
      return `<div class="cell-muted">The figures, without an explanation</div>
        ${facts.length ? `<ul class="u-list">${facts.map((fact) => `<li>${fact}</li>`).join("")}</ul>` : ""}`;
    }
    return `<div class="u-stack-sm" role="note">
      <div><strong>The assistant's reading</strong> <small class="cell-muted">Written by the assistant</small></div>
      <div>${this.esc(e.summary)}</div>${(e.lines || []).map((ln) => `<div class="cell-muted">Line ${this.esc(ln.line_no)}: ${this.esc(ln.text)}</div>`).join("")}
      <small class="cell-muted">The figures are from the store check. The assistant explains them.</small>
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
      if (box) box.innerHTML = res.ok ? this.explanationHtml(res.data) : `<p class="cell-muted">${this.esc(res.data.detail || "The explanation could not load.")}</p>`;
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
      else err.textContent = res.data.detail || "The request was not sent.";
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
      if (button) { button.disabled = false; button.textContent = "Run store check"; }
    }
    if (!res.ok) {
      this.note(this.esc(res.data.detail || "The store check did not work."));
      UI.toast(res.data.detail || "The store check did not work.", "error");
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
      ? `Store check worked out. Nothing is set aside and nothing is bought until the storekeeper confirms it:<br>${counts}`
      : "";
    const holds = held ? UI.callout("warning", "Held by an automated action", `<ul class="u-list">${held}</ul>`) : "";
    this.note(workedOut + holds || "Store check worked out. Nothing new to look at.");
    const first = proposals[0];
    UI.toast(
      first ? `Stock check ${first.no}${proposals.length > 1 ? ` and ${proposals.length - 1} more` : ""} · Waiting for Stores to confirm` :
        held ? "Stock checks were held for review. Review the reasons on Material Requests." : "Store check complete. Nothing new to confirm.",
      "success",
      first ? `#/store-check/${encodeURIComponent(first.no)}` : "#/material-requests",
    );
    await this.load();
  },

  act(kind, r, box) {
    if (!box) return;
    const issue = kind === "issue" || kind === "part";
    const partial = kind === "part";
    box.innerHTML = `
      <div class="panel">
        <div class="panel-title">${issue ? "Issue for production" : "Cancel"}: ${this.esc(r.no)} (${this.esc(r.order_no)})</div>
        <details class="more"><summary>${issue ? "What gets issued" : "What happens when you cancel"}</summary><div class="cell-muted">${issue
          ? "Everything set aside for this order is issued. What is still short stays on the request until it arrives."
          : "The stock set aside goes back to the shelf. Purchase requests are reduced if they have yet to reach the buyer. The buyer gets a case for anything already ordered or asked for."}</div></details>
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
        err.textContent = res.data.detail || "That did not work.";
        UI.toast(err.textContent, "error");
        return;
      }
      if (print) this.printIssue(print, r, res.data.issued || {});
      this.note(issue
        ? `Issued: ${Object.entries(res.data.issued || {}).map(([k, v]) => `${this.esc(k)} ${this.esc(formatQty(v))}`).join(", ")}.`
        : `${this.esc(r.no)} cancelled; its stock is free again.${(res.data.requests_cancelled || []).length ? ` Cancelled ${this.esc(res.data.requests_cancelled.join(", "))}.` : ""}${(res.data.cases || []).length ? ` The buyer has ${plural(res.data.cases.length, "case")} for ${this.esc((res.data.purchase_requests_left || []).join(", "))}.` : ""}`);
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
