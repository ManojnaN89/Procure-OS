/**
 * Stock check: what the system found on the shelf for each material request, waiting for the storekeeper to confirm it.
 * Nothing is set aside and no request is raised until Confirm. A line may be corrected downwards with a reason; a
 * higher figure is a stock count, not this screen.
 */
const StoreCheckView = {
  checks: [],

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  triggerWords(value) {
    const words = {
      change: "Demand changed",
      job: "Morning run",
      manual: "Run by the store",
      check: "Stock check",
      event: "Stock changed",
      import: "ERP import",
      schedule: "Scheduled run",
    };
    return words[value] || value || "—";
  },

  coverage(check) {
    const stock = (line) => Number(line.from_stock ?? line.reserved_qty) > 0 ||
      check.confirmed && Number(line.issued_qty) > 0;
    const incoming = (line) => check.confirmed ? line.supply?.some((part) => part.doc_type === "po" && part.timely)
      : Number(line.from_incoming) > 0;
    const buy = (line) => Number(line.uncovered ?? line.short) > 0;
    const fromStock = check.lines.filter(stock).length;
    const inStock = check.lines.filter((line) => Number(line.usable) > 0).length;
    const onOrder = check.lines.filter(incoming).length;
    const toBuy = check.short_lines;
    const segments = [
      { value: check.lines.filter((line) => !buy(line) && !incoming(line) && stock(line)).length, tone: "done" },
      { value: check.lines.filter(buy).length, tone: "waiting" },
      { value: check.lines.filter((line) => !buy(line) && incoming(line)).length, tone: "info" },
    ];
    return { fromStock, inStock, onOrder, toBuy, segments };
  },

  needBy(check) {
    return check.need_by || check.lines.map((line) => line.need_by).filter(Boolean).sort()[0];
  },

  orderLabel(check) {
    const order = check.order_no || check.mr_no;
    const place = check.location_city || check.location_name;
    return check.source_kind === "mrp" && place && order?.includes("/")
      ? `${order.split("/")[0]} · ${place}` : order;
  },

  async render(container, params) {
    OpsKit.loadStyles();
    this.coverageFilter = ""; // chosen from what is waiting when the list loads
    container.innerHTML = `
      ${params?.id ? "" : '<div class="page-header page-header-row"><h1>Stock checks</h1><div class="page-actions"><button type="button" class="btn" data-export-checks>Export</button></div></div>'}
      <div id="scBody"></div>
      <div data-check-preview></div>
    `;
    await this.reload(params && params.id);
  },

  /** Read the waiting checks again and draw the list or one check; the header, note and next box stay. */
  async reload(id) {
    const box = document.getElementById("scBody");
    if (!box) return;
    box.innerHTML = UI.loadingState(3, id ? "Loading the stock check…" : "Loading the stock checks…");
    try {
      if (id) {
        const check = await API.getJSON(this.endpoint(id));
        if (box.isConnected) this.detail(check, box);
        return;
      }
      const [pending, material] = await Promise.all([API.getJSON("/api/store-checks"),
        API.getJSON("/api/material-requests").catch(() => null)]);
      if (!box.isConnected) return;
      this.checks = pending;
      this.confirmed = (material?.requests || []).filter((row) =>
        row.store_check_no && ["confirmed", "corrected"].includes(row.store_check_status)).map((row) => ({
        ...row, no: row.store_check_no, mr_no: row.no, confirmed: true,
        short_lines: row.lines.filter((line) => Number(line.short) > 0).length,
      }));
      this.decided = (material?.requests || []).filter((row) =>
        ["sent_back", "rejected"].includes(row.store_check_status)).map((row) => ({
        ...row, no: row.store_check_no, mr_no: row.no, status: row.store_check_status,
        short_lines: row.lines.filter((line) => Number(line.short) > 0).length,
      }));
      this.canManage = material?.can_manage ?? Auth.can("material.manage");
    } catch (error) {
      if (!box.isConnected) return;
      box.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "stock checks", error })
        : UI.errorState({ title: "The stock checks could not load", text: OpsKit.errorText(error, "Reload the page to try again.") });
      return;
    }
    if (box.isConnected) this.list();
  },

  endpoint(no) { return `/api/store-checks/${encodeURIComponent(no)}`; },
  href(no) { return `#/store-check/${encodeURIComponent(no)}`; },

  /** The pill of a stock check's own page: the same word as the list. */
  headerStatus(check) {
    const [label, tone] = this.statusOf(check);
    return OpsKit.headerStatus(label, tone === "muted" ? "draft" : tone);
  },

  /**
   * A check's trail card: proposed, confirmation, stock set aside, the purchase for what is short, the issue. `requests` are
   * the purchase requests of the check (full numbers); `status` and `action` are the status line and its one button.
   */
  trail(check, { confirmed = false, setAside = false, short = false, bought = false, requests = [], status = "", action = "" } = {}) {
    const { fromStock, toBuy } = this.coverage(check);
    const mine = !confirmed && check.status === "proposed" && Auth.can("material.manage");
    return OpsKit.trailCard([
      { name: "Proposed", done: true, lines: [check.created_at ? UI.listDate(OpsKit.day(check.created_at)) : UI.listDate(check.as_of), this.triggerWords(check.trigger)] },
      { name: "Confirmation", doneName: "Confirmed", done: confirmed, now: !confirmed && check.status === "proposed", bad: ["sent_back", "rejected"].includes(check.status),
        lines: confirmed ? [] : [this.statusOf(check)[0], mine && OpsKit.withWho(Auth.me?.display_name)].filter(Boolean) },
      { name: "Set aside", done: confirmed && setAside, part: fromStock > 0 && !(confirmed && setAside),
        lines: fromStock ? [`${fromStock} of ${plural(check.lines.length, "part")} set aside`] : [] },
      short && { name: "Purchase", doneName: "Purchase requested", done: bought, part: toBuy > 0 && !bought,
        lines: [`${plural(toBuy, "part")} to buy`, ...requests.map((no) => this.esc(no))] },
      { name: "Issue" },
    ], { label: "Stock check progress", stopped: ["rejected", "superseded"].includes(check.status), status, action });
  },

  statusOf(check) {
    return {
      sent_back: ["Sent back", "waiting"], rejected: ["Rejected", "blocked"],
      superseded: ["Replaced", "muted"], confirming: ["Confirming", "waiting"],
      confirmed: ["Confirmed", "done"], corrected: ["Confirmed", "done"],
    }[check.status] || ["To confirm", "waiting"];
  },

  list() {
    const box = document.getElementById("scBody");
    const all = [...this.checks, ...this.confirmed, ...this.decided];
    const due = new Map(all.map((check) => [check.no, this.needBy(check)]));
    const checks = all.sort((a, b) => (due.get(a.no) || "9999-12-31").localeCompare(due.get(b.no) || "9999-12-31"));
    const coverage = new Map(checks.map((check) => [check.no, this.coverage(check)]));
    const filters = [["all", "All"], ["pending", "To confirm"], ["confirmed", "Confirmed"], ["sent_back", "Sent back"], ["rejected", "Rejected"]];
    const matches = (check, key) => key === "all" || (key === "pending" ? check.status === "proposed"
      : key === "confirmed" ? check.confirmed : check.status === key);
    if (!this.coverageFilter) this.coverageFilter = checks.some((check) => matches(check, "pending")) ? "pending" : "all";
    const shown = checks.filter((check) => matches(check, this.coverageFilter));
    box.innerHTML = UI.filterChips({ label: "Stock check status", allFirst: true, items: filters.map(([key, label]) => ({
      key, label, active: key === this.coverageFilter, count: checks.filter((check) => matches(check, key)).length,
    })) }) + '<div class="card">' + UI.dataTable({
      label: "Stock checks", open: true, worklist: true,
      empty: this.coverageFilter === "pending" ? "Nothing to confirm" : "No checks match this filter",
      columns: [
        { key: "no", label: "Number", type: "doc" }, { key: "check", label: "Item" }, { key: "qty", label: "Qty", type: "qty" },
        { key: "short", label: "Coverage", sort: false, width: 150 }, { key: "needBy", label: "Needed by", type: "date" },
        { key: "status", label: "Status", type: "status" }, UI.nextStepColumn(),
      ],
      rows: shown.map((check) => {
        const { fromStock, toBuy, onOrder, segments } = coverage.get(check.no);
        const order = this.orderLabel(check);
        const details = [fromStock && `${fromStock} from stock`, toBuy && `${toBuy} to buy`, onOrder && `${onOrder} on order`].filter(Boolean);
        const label = check.product_name || (check.source_kind === "joiner" ? "Joiner kits" : "");
        const actionable = this.canManage && check.status === "proposed";
        const ready = check.confirmed && check.status === "open" && check.lines.some((line) => Number(line.reserved_qty) > 0);
        // a confirmed check is its material request from then on: the same words as the Material requests list
        const request = check.confirmed && typeof MaterialRequestsView !== "undefined" ? MaterialRequestsView.stateOf(check) : null;
        const status = !check.confirmed ? this.statusOf(check) : request ? [request.text, request.tone] : check.status === "issued"
          ? ["Issued", "done"] : ready ? ["Ready to issue", "done"] : ["Waiting for stock", "waiting"];
        const bar = UI.coverageBar(segments, `Items by remaining need. ${segments[0].value} from stock, ${segments[1].value} to buy, ${segments[2].value} on order.`);
        return { key: check.no, values: { no: check.no, check: label || order, needBy: due.get(check.no) }, cells: {
          no: UI.documentNumber(check.no),
          check: UI.tableText(label ? `${label} · ${order}` : order),
          qty: UI.tableText(check.product_qty != null ? UI.quantity(check.product_qty, check.product_uom) : plural(check.lines.length, "item")),
          short: bar, needBy: due.get(check.no) || "—",
          status: OpsKit.status(status[0], { act: actionable || ready && this.canManage, reason: details.join(" · ") }),
          actions: this.nextStepFor(check, { actionable, ready }),
        } };
      }),
    }) + "</div>";
    const exporting = document.querySelector("[data-export-checks]");
    if (exporting) {
      exporting.disabled = !shown.length;
      exporting.onclick = () => UI.downloadRows("stock-checks.csv", ["Stock check", "Material request", "Product", "Needed by", "From stock", "To buy", "On order", "Status"],
        shown.map((check) => {
          const totals = coverage.get(check.no);
          return [check.no, check.mr_no, check.product_name, due.get(check.no), totals.fromStock, totals.toBuy, totals.onOrder,
            check.confirmed ? "Confirmed" : this.statusOf(check)[0]];
        }));
    }
    UI.bindFilterChips(box, (key) => {
      this.coverageFilter = key;
      this.list();
      box.querySelector(`[data-filter-key="${key}"]`)?.focus();
    });
    UI.bindTable(box, { onOpen: (key, opener) => {
      const check = shown.find((row) => row.no === key);
      if (check?.confirmed) window.location.hash = "#/material-requests/" + encodeURIComponent(check.mr_no);
      else void this.openPreview(document.querySelector("[data-check-preview]"), key, opener, null,
        check?.status === "proposed" ? check : null);
    } });
  },

  /** The one button of a row: Confirm (the store's decision), Issue (stock is set aside), else View. */
  nextStepFor(check, { actionable, ready }) {
    if (check.confirmed) {
      const href = `#/material-requests/${encodeURIComponent(check.mr_no)}`;
      return UI.nextStep(ready && this.canManage ? "Issue" : "View", { href });
    }
    return UI.nextStep(actionable ? "Confirm" : "View", { data: { rowOpen: "" } });
  },

  async openPreview(host, key, opener, onDecision, check) {
    const options = (check) => ({
        id: "check-preview", title: "Stock check", number: check.no,
        status: OpsKit.status("To confirm", { act: Auth.can("material.manage") }), href: "#/store-check/" + encodeURIComponent(check.no),
        owner: "Store team", nextStep: "Set aside stock and raise a request for any shortfall",
        facets: [["Order", check.order_no !== check.mr_no ? UI.documentNumber(this.orderLabel(check)) : "—"],
          ["Needed by", UI.listDate(this.needBy(check))], ["Source", this.esc(this.triggerWords(check.trigger))],
          ["Checked", check.created_at ? UI.dateTime(check.created_at) : UI.date(check.as_of)], [Labels.term("location"), this.esc(check.location_name || "—")],
          [Labels.term("department"), this.esc(check.department || "—")], ["Material request", UI.documentNumber(check.mr_no)]],
        items: '<div data-check-items></div>',
        itemsLabel: "",
        insight: UI.stockInsight(check),
        tabs: [{ key: "check", label: "Check", html: "<div data-check-body></div>" }, OpsKit.historyTab()],
        footer: this.confirmActions(true, check.lines.some((line) => line.counted_qty == null)),
    });
    const panel = UI.openPreview(host, check ? options(check) : {
      id: "check-preview", title: "Stock check", number: key, body: UI.skeletonRows(3, "Loading stock check"),
    }, { opener });
    if (!check) {
      try {
        check = await API.getJSON(this.endpoint(key));
        if (!panel.isConnected) return;
        UI.refreshPanel(panel, options(check));
      } catch (error) {
        if (panel.isConnected) panel.querySelector(".suite-side-body").innerHTML =
          UI.errorState({ title: "Stock check unavailable", text: "Open Stock checks to try again." });
        return;
      }
    }
    panel.onStockConfirmed = onDecision;
    this.detail(check, panel.querySelector("[data-check-body]"), true);
  },

  detail(check, body, preview = false) {
    if (check.result) {
      this.showConfirmation(check.result, check, body);
      return;
    }
    if (check.status !== "proposed") {
      this.showDecision(check, body);
      return;
    }
    const coverage = this.coverage(check);
    const basis = this.stockBasis(check);
    // All first; Short and Set aside are the two ways to read the same lines
    const chips = UI.filterChips({ label: "Stock check parts", allFirst: true, items: [
      { key: "all", label: "All", count: check.lines.length, active: true },
      { key: "short", label: "Short", count: check.lines.filter((line) => Number(line.uncovered) > 0).length },
      { key: "aside", label: "Set aside", count: check.lines.filter((line) => Number(line.from_stock) > 0).length },
    ] });
    // the snapshot the figures were read from, at the right of the chips
    const stamp = check.created_at ? `<span class="ops-parts-stamp">As checked on ${this.esc(UI.dateTime(check.created_at))}</span>` : "";
    const lines = `<div class="ops-parts-chips" data-check-chips>${chips}${stamp}</div>` + UI.dataTable({
      label: "Stock check lines", open: true, empty: "No stock check lines",
      columns: [
        { key: "item", label: "Item" }, { key: "need", label: "Needed", width: 88, numeric: true },
        { key: "free", label: "Free", width: 88, numeric: true },
        { key: "setAside", label: "Set aside", width: 88, numeric: true },
        { key: "short", label: "Short", width: 88, numeric: true },
        { key: "proposal", label: "Proposal", sort: false, width: 208 }, { key: "request", label: "Purchase request", sort: false, width: 152 },
      ],
      rows: check.lines.map((line) => ({
        key: line.mr_line_id,
        values: { item: line.item_name, need: line.need_qty, free: line.free, setAside: line.from_stock, short: line.uncovered },
        cells: {
          item: this.itemCell(line),
          need: this.esc(UI.quantity(line.need_qty, line.uom)), free: this.esc(UI.quantity(line.free, line.uom)),
          setAside: this.esc(UI.quantity(line.from_stock, line.uom)),
          short: Number(line.uncovered) > 0 ? `<span class="is-red">${this.esc(UI.quantity(line.uncovered, line.uom))}</span>` : this.esc(UI.quantity(line.uncovered, line.uom)),
          proposal: UI.tableText(this.proposalText(line)), request: this.requestLinks(line),
        },
      })),
    });
    const panel = preview ? body.closest("dialog") : null;
    if (panel) panel.querySelector("[data-check-items]").innerHTML = `<div data-stock-check-lines>${lines}</div>`;
    const canCorrect = check.lines.some((line) => line.counted_qty == null);
    const [primary, more] = this.headerActions(canCorrect);
    const status = primary ? OpsKit.statusLine([{ b: "To confirm" }, `${plural(coverage.fromStock, "part")} from stock, ${coverage.toBuy} to buy`]) : "";
    const notes = '<div id="scLineReview"></div><div id="scCorrection"></div><div id="scConfirmErr" class="field-error" role="alert"></div>';
    if (!preview) OpsKit.loadStyles();
    body.innerHTML = `
      <section class="ops-record">
        ${preview ? "" : Master.recordBack("#/store-check", "Stock checks") + UI.recordHeader({
          number: check.no, title: this.checkTitle(check), status: this.headerStatus(check),
          facts: this.pageFacts(check),
          more,
        }) + this.trail(check, { short: check.short_lines > 0, status, action: primary }) + UI.tabs("scTabs", [
          { key: "items", label: "Items", html: `<div class="card ops-flush"><div data-stock-check-lines>${lines}</div></div>` },
          { key: "why", label: "Calculation", html: this.calculation(check, basis) }, OpsKit.historyTab(),
        ], "items")}
        ${notes}
      </section>`;
    this.mountHistory(panel || body, check);
    body.querySelector("#scBack")?.addEventListener("click", () => Router.go("store-check"));
    const root = panel || body;
    const confirm = root.querySelector("#scConfirm");
    if (confirm) confirm.onclick = () => this.confirm(check, body);
    root.querySelectorAll("[data-check-decision]").forEach((button) => {
      button.onclick = () => this.decisionForm(check, body, button.dataset.checkDecision);
    });
    const change = root.querySelector("[data-check-change]");
    const eligible = check.lines.filter((line) => line.counted_qty == null);
    if (change) change.hidden = !eligible.length;
    let selectedLine;
    if (change) change.onclick = () => {
      const initial = eligible.includes(selectedLine) ? selectedLine : eligible[0];
      if (initial) this.correctForm(check.no, initial.mr_line_id, body, preview, eligible);
    };
    const partChips = [...root.querySelectorAll("[data-check-chips] [data-filter-key]")];
    for (const chip of partChips) {
      chip.addEventListener("click", () => {
        const key = chip.dataset.filterKey;
        for (const other of partChips) other.setAttribute("aria-pressed", String(other === chip));
        for (const row of root.querySelectorAll("[data-stock-check-lines] tr[data-row-key]")) {
          const line = check.lines.find((entry) => String(entry.mr_line_id) === row.dataset.rowKey);
          row.hidden = key === "short" ? !(Number(line?.uncovered) > 0) : key === "aside" ? !(Number(line?.from_stock) > 0) : false;
        }
      });
    }
    UI.bindTable(root.querySelector("[data-stock-check-lines]"), { onOpen: (key) => {
      const line = check.lines.find((entry) => String(entry.mr_line_id) === key);
      if (!line) return;
      selectedLine = line;
      const review = body.querySelector("#scLineReview");
      review.innerHTML = UI.formSection(Master.name(line.item_name, line.item_code, "Item"), UI.facts([
        ["Asked", Master.qty(line.need_qty, line.uom)], ["From stock", Master.qty(line.from_stock, line.uom)],
        ["Extra needed", Master.qty(line.uncovered, line.uom)], ["Needed by", UI.listDate(line.need_by)], ["Usable", Master.qty(line.usable, line.uom)],
        ["Quarantine", Master.qty(line.quarantine)], ["Blocked", Master.qty(line.blocked)],
        ["Safety stock", Master.qty(line.safety)], ["Free after reservations and safety stock", Master.qty(line.free, line.uom)],
        ["Stock source", Number(line.from_stock) > 0 ? (line.basis === "net" ? "Goods received for this need" : "Free stock at this location") : ""],
        ["On time", Master.qty(line.timely)], ["Late", Master.qty(line.late)],
        ["Correction reason", this.esc(line.correction_reason || "")],
      ]));
      body.querySelector("#scCorrection").innerHTML = "";
      review.scrollIntoView({ block: "nearest" });
    } });
  },

  /** The Item cell: the item as a record button, with "Minimum lot" under an MRP line that only tops the lot up. */
  itemCell(line) {
    return UI.recordButton(`${Master.name(line.item_name, line.item_code, "Item")} · ${line.item_code}`) + OpsKit.minimumLot(line);
  },

  /** What the check proposes for a line, in words from its own figures: "Buy 50 pcs", "Set aside 20 pcs, buy 30 pcs", "Set aside". */
  proposalText(line) {
    const aside = Number(line.from_stock) > 0;
    const buy = Number(line.uncovered) > 0;
    if (aside && buy) return `Set aside ${UI.quantity(line.from_stock, line.uom)}, buy ${UI.quantity(line.uncovered, line.uom)}`;
    return buy ? `Buy ${UI.quantity(line.uncovered, line.uom)}` : aside ? "Set aside" : "—";
  },

  /** The purchase requests that cover a line (full numbers, as links for who may open them), or "—". */
  requestLinks(line) {
    const numbers = line.requests || [];
    if (!numbers.length) return "—";
    return numbers.map((no) => UI.documentNumber(no, { href: Auth.can("request.view") ? `#/requisitions/${encodeURIComponent(no)}` : "", showType: false })).join(" ");
  },

  /** The title of a check's page: the product and its quantity (or the order) it is for. */
  checkTitle(check) {
    const label = check.product_name || (check.source_kind === "joiner" ? "Joiner kits" : "");
    const order = this.orderLabel(check);
    if (label) return check.product_qty != null ? `${label} · ${UI.quantity(check.product_qty, check.product_uom)}` : label;
    return order !== check.mr_no ? order || "" : "";
  },

  /** The facts under a check's title: its material request, the production order, when it is needed and where. */
  pageFacts(check) {
    const order = check.order_no && check.order_no !== check.mr_no ? this.orderLabel(check) : "";
    return [["Material request", UI.documentNumber(check.mr_no, { href: `#/material-requests/${encodeURIComponent(check.mr_no)}` })],
      ["Production order", order ? UI.documentNumber(order) : ""], ["Needed by", UI.listDate(this.needBy(check))],
      [Labels.term("location"), this.esc(check.location_name || "")]];
  },

  /** The Calculation tab: how the check worked its figures out, with the stock it may use. */
  calculation(check, basis = this.stockBasis(check)) {
    return (basis ? `<p class="cell-muted">${this.esc(basis)}</p>` : "") + UI.stockInsight(check);
  },

  /** What the History tab of a stock check reads: the record type, its number and the dates the check itself carries. */
  historySource(check) {
    return ["stock_check", check.no, [{ title: this.triggerWords(check.trigger), date: check.created_at || check.as_of },
      ...(check.decided_at ? [{ title: this.statusOf(check)[0], date: check.decided_at }] : [])]];
  },

  mountHistory(root, check) {
    void OpsKit.mountHistory(root, ...this.historySource(check));
  },

  /** The page header's one primary action (Confirm, named in full for screen readers) and the rest under More. */
  headerActions(canCorrect = false) {
    if (!Auth.can("material.manage")) return ["", []];
    const primary = '<button type="button" class="btn btn-primary" id="scConfirm" aria-label="Confirm and set aside">Confirm</button>';
    const correct = canCorrect ? UI.moreItem("Lower a quantity", { icon: "pencil-minus", data: { checkChange: "", correct: "" } }) : "";
    return [primary, [correct, UI.moreItem("Send back to planner", { icon: "arrow-back-up", data: { checkDecision: "send-back" } }),
      UI.moreItem("Reject", { icon: "x", danger: true, data: { checkDecision: "reject" } })].filter(Boolean)];
  },

  /** The side panel's footer: the same actions, the primary first. */
  confirmActions(preview, canCorrect = false) {
    if (!Auth.can("material.manage")) return "";
    const primary = '<button type="button" class="btn btn-primary" id="scConfirm">Confirm and set aside</button>';
    const correct = canCorrect ? '<button type="button" class="btn" data-check-change data-correct>Lower a quantity</button>' : "";
    const decisions = '<button type="button" class="btn" data-check-decision="send-back">Send back to planner</button>' +
      '<button type="button" class="btn" data-check-decision="reject">Reject</button>';
    return UI.pageActions(primary, correct + decisions);
  },

  correctForm(no, lineId, body, preview, eligible) {
    const box = body.querySelector("#scCorrection");
    box.innerHTML = `
      <div class="panel">
        <div class="panel-title">Lower the quantity on a line</div>
        <div class="form-grid">
            <label class="field">Item<select id="scCorrectLine">
              ${eligible.map((line) => `<option value="${this.esc(line.mr_line_id)}"${line.mr_line_id === lineId ? " selected" : ""}>
                ${this.esc(Master.name(line.item_name, line.item_code, "Item"))}</option>`).join("")}
            </select></label>
          <label class="field">Counted quantity
            <input id="scCounted" type="number" min="0" step="0.0001" autocomplete="off" required>
          </label>
          <label class="field">Reason
            <input id="scWhy" autocomplete="off" required>
          </label>
        </div>
        ${UI.formActions({ primary: '<button type="button" class="btn btn-primary btn-sm" id="scCorrectionGo">Save correction</button>',
          secondary: '<button type="button" class="btn btn-sm" id="scCorrectionCancel">Cancel</button>' })}
        <div id="scCorrectionErr" class="field-error" role="alert"></div>
      </div>`;
    const field = (id) => box.querySelector("#" + id);
    field("scCorrectLine").focus();
    const cancel = field("scCorrectionCancel");
    cancel.addEventListener("click", () => { box.innerHTML = ""; });
    field("scCorrectionGo").addEventListener("click", async () => {
      const counted = field("scCounted").value;
      const reason = field("scWhy").value;
      const selected = field("scCorrectLine").value;
      const save = field("scCorrectionGo");
      const err = field("scCorrectionErr");
      err.textContent = "";
      if (counted === "" || !reason.trim()) {
        err.textContent = "Enter the counted quantity and a reason.";
        return;
      }
      save.disabled = cancel.disabled = true;
      let res;
      try {
        res = await API.postJSON(`/api/store-checks/${encodeURIComponent(no)}/lines/${encodeURIComponent(selected)}/correct`, { counted, reason });
      } catch {
        res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
      } finally {
        save.disabled = cancel.disabled = false;
      }
      if (!res.ok) {
        err.textContent = OpsKit.errorText(res.data, "The correction was refused.");
        return;
      }
      UI.toast(`Stock check ${no} corrected · Stores to confirm${res.data.count_proposal ? " · Stock count waiting for approval" : ""}`,
        "success", this.href(no));
      if (!preview) await this.reload(no);
      else {
        let check;
        try { check = await API.getJSON(this.endpoint(no)); }
        catch { UI.toast("Correction saved. Reopen the check to see the updated quantities.", "info"); return; }
        if (!body.isConnected) return;
        const insight = body.closest("dialog").querySelector(".suite-insight");
        if (insight) insight.outerHTML = UI.stockInsight(check);
        this.detail(check, body, true);
      }
    });
  },

  decisionForm(check, body, action) {
    const box = body.querySelector("#scCorrection");
    const label = action === "reject" ? "Reject" : "Send back to planner";
    box.innerHTML = `<form class="panel">
      <label class="field">Reason<textarea required rows="2"></textarea></label>
      ${UI.formActions({ primary: `<button class="btn ${action === "reject" ? "btn-danger" : "btn-primary"}" type="submit">${label}</button>`,
        secondary: '<button type="button" class="btn" data-close-reason>Cancel</button>' })}
    </form>`;
    const form = box.querySelector("form");
    const reason = form.querySelector("textarea");
    reason.focus();
    reason.oninput = () => reason.setCustomValidity("");
    form.querySelector("[data-close-reason]").onclick = () => { box.innerHTML = ""; };
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (!reason.value.trim()) {
        reason.setCustomValidity("Enter a reason.");
        reason.reportValidity();
        return;
      }
      const panel = body.closest("dialog");
      const result = await this.answer(check.no, action, { reason: reason.value.trim() }, form.querySelector("[type=submit]"),
        body.querySelector("#scConfirmErr"));
      if (!result) return;
      if (body.isConnected) this.showDecision({ ...check, ...result }, body);
      const next = result.planner ? ` · ${result.planner} notified` : "";
      UI.toast(`Stock check ${check.no} ${this.statusOf(result)[0].toLowerCase()}${next}`, "success", this.href(check.no));
      await this.afterDecision(panel, check.no);
    };
  },

  async answer(no, action, payload, button, error) {
    const actor = Auth.me;
    if (error) error.textContent = "";
    if (button) button.disabled = true;
    let res;
    try {
      res = await API.postJSON(`${this.endpoint(no)}/${action}`, payload);
    } catch {
      res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
    } finally {
      if (button) button.disabled = false;
    }
    if (Auth.me !== actor) return;
    if (!res.ok) {
      const message = OpsKit.errorText(res.data, "The action could not be completed.");
      if (error) error.innerHTML = this.esc(message) + (res.data.replacement
        ? ` <a href="${this.href(res.data.replacement)}">Open ${this.esc(res.data.replacement)}</a>` : "");
      UI.toast(message, res.data.replacement ? "warning" : "error",
        res.data.replacement ? this.href(res.data.replacement) : null);
      return;
    }
    return res.data;
  },

  async confirm(check, body) {
    const no = check.no;
    const setAside = check.lines.filter((line) => Number(line.from_stock) > 0)
      .map((line) => `${formatQty(line.from_stock)} ${UI.unit(line.uom)} of ${Master.name(line.item_name, line.item_code, "item")}`).join(", ");
    const panel = body.closest("dialog");
    const button = (panel || body).querySelector("#scConfirm");
    if (!await UI.confirmAction({ title: `Confirm stock check ${no}?`,
      message: `${setAside ? `Set aside ${setAside}. ` : ""}Any shortage goes onto a request.`,
      confirmLabel: "Confirm and set aside" }) || !body.isConnected) return;
    const data = await this.answer(no, "confirm", {}, button, body.querySelector("#scConfirmErr"));
    if (!data) return;
    if (body.isConnected) {
      this.showConfirmation(data, check, body);
    }
    const count = Object.keys(data.set_aside || {}).length;
    const stock = count ? `Set aside ${plural(count, "item")}` : "No stock set aside";
    const destinations = data.next?.documents || [];
    const destination = destinations.find((doc) => doc.status === "submitted" && this.requestHref(doc))
      || destinations.find((doc) => this.requestHref(doc));
    const words = destinations.map((doc) => {
      const outcome = data.created_requests?.includes(doc.no) ? "created" : "updated";
      return this.requestOutcome(data, doc.no, doc, outcome);
    });
    const futureStock = Object.keys(data.incoming_pegged || {}).length ? "Incoming stock linked" : "";
    const open = destination?.href?.startsWith("#/requisitions/")
      ? `#/requisitions?highlight=${encodeURIComponent(destination.no)}` : this.requestHref(destination);
    const stockOnly = count && check.lines.every((line) => Number(line.uncovered) === 0);
    const noPurchase = ["No purchase request created", stockOnly ? "Stores can issue the stock" : "Review the material request"];
    UI.toast([`Stock check ${no} confirmed`, stock, futureStock, ...(words.length ? words : noPurchase)]
      .filter(Boolean).join(" · "),
      Object.keys(data.submission_errors || {}).length ? "warning" : "success",
      open || `#/material-requests/${encodeURIComponent(check.mr_no)}`);
    await this.afterDecision(panel, no);
  },

  async afterDecision(panel, no) {
    panel?.onStockConfirmed?.({ kind: "store_check", record: no, identity: `store_check:${no}` });
    panel?.dispatchEvent(new Event("decisionchanged", { bubbles: true }));
    if (panel?.isConnected && document.getElementById("scBody")) await this.reload();
  },

  requestOutcome(data, no, doc, outcome, includeNumber = true) {
    const prefix = includeNumber ? `Request ${no} ${outcome}` : outcome;
    const draft = data.draft_handoffs?.[no];
    const error = data.submission_errors?.[no];
    if (doc?.status === "submitted") {
      const submitted = data.submitted_requests?.[no] === "submitted" ? " and sent for approval" : "";
      return `${prefix}${submitted} · ${doc.next_owner ? `Waiting for ${doc.next_owner} to approve` : "Waiting for approval"}`;
    }
    if (doc?.status === "draft" || draft) {
      const owner = draft?.owner || doc?.next_owner;
      const department = draft?.department ? ` (handles requests for ${draft.department})` : "";
      const next = owner ? `Waiting for ${owner} to submit` : "A requester needs to be assigned";
      const approval = draft?.approver ? `Under today's rules, approval goes to ${draft.approver}.` : draft?.approval_note;
      return `${prefix} as a draft${owner ? ` for ${owner}${department}` : ""} · ${next}.${error || approval ? ` ${error || approval}` : ""}`;
    }
    return `${prefix} · ${doc?.message || "Check the request status"}${doc?.next_owner ? ` · ${doc.next_owner}` : ""}`;
  },

  requestHref(doc) {
    if (doc?.href?.startsWith("#/requisitions/")) return doc.href;
    return Auth.can("track.view") ? doc?.href : "";
  },

  showDecision(check, body) {
    const [label, tone] = this.statusOf(check);
    const replacement = check.replacement && UI.documentNumber(check.replacement, { href: this.href(check.replacement) });
    const next = check.status === "sent_back" && !replacement ? `${check.planner || "Planner"} to review` : "";
    const planningLines = (check.planner_lines || []).map((line) => `
      <fieldset class="form-grid" data-planner-line="${this.esc(line.id)}">
        <legend>${this.esc(line.item)}</legend>
        <label class="field">Needed quantity (${this.esc(UI.unit(line.unit))})
          <input name="qty" type="number" min="${line.whole_quantity ? "1" : "0.0001"}" step="${line.whole_quantity ? "1" : "0.0001"}" max="${this.esc(check.max_quantity || "")}" data-unit="${this.esc(line.unit)}" required value="${this.esc(formatQty(line.qty))}">
        </label>
        <label class="field">Need by <input name="need_by" type="date" required value="${this.esc(line.need_by)}"></label>
      </fieldset>`).join("");
    const form = check.can_resend ? `<form class="panel" data-check-resend novalidate>
      ${planningLines}
      <label class="field">What changed? (optional)<textarea name="note" rows="2"></textarea></label>
      <button type="submit" class="btn btn-primary">Send to Stores again</button>
      <div class="field-error" role="alert"></div>
    </form>` : "";
    const options = {
      id: "check-preview", title: "Stock check", number: check.no, status: OpsKit.status(label, { act: tone === "waiting" && Boolean(next), tone }),
      href: this.href(check.no), owner: next ? check.planner || "Planner" : "", nextStep: next,
      facets: [["Material request", UI.documentNumber(check.mr_no)],
        ...(check.planner ? [["Planner notified", this.esc(check.planner)]] : []),
        ...(replacement ? [["New stock check", replacement]] : [])],
    };
    const details = (check.reason ? UI.formSection("Reason", UI.tableText(check.reason)) : "") + form;
    const tabs = [{ key: "details", label: "Details", html: details }, OpsKit.historyTab()];
    const panel = body.closest("dialog");
    if (panel) UI.refreshPanel(panel, { ...options, tabs });
    else {
      OpsKit.loadStyles();
      body.innerHTML = `<div class="ops-record">${Master.recordBack("#/store-check", "Stock checks")}${UI.recordHeader({
        number: check.no, title: this.checkTitle(check), status: this.headerStatus(check), facts: options.facets,
      })}${this.trail(check, { short: check.short_lines > 0 })}${UI.tabs("scDecisionTabs", tabs, "details")}</div>`;
    }
    this.mountHistory(panel || body, check);
    const target = (panel || body).querySelector("[data-check-resend]");
    if (target) target.onsubmit = async (event) => {
      event.preventDefault();
      const lines = {};
      for (const line of target.querySelectorAll("[data-planner-line]")) {
        const changed = [...line.querySelectorAll("input")].filter((input) => input.value !== input.defaultValue);
        for (const input of changed) {
          const message = input.name === "qty" ? quantityError(input, { unit: input.dataset.unit }) :
            !input.value ? "Enter a needed-by date." : check.latest_need_by &&
              (input.value < businessToday() || input.value > check.latest_need_by) ?
                `Select a date from ${UI.date(businessToday())} to ${UI.date(check.latest_need_by)}.` : "";
          if (input.name !== "qty") UI.fieldError(input, message);
          if (message) { input.focus(); return; }
        }
        if (changed.length) lines[line.dataset.plannerLine] = Object.fromEntries(changed.map((input) => [input.name, input.value]));
      }
      const result = await this.answer(check.no, "resend", { note: target.elements.note.value, lines },
        target.querySelector("[type=submit]"), target.querySelector("[role=alert]"));
      if (!result) return;
      const surface = panel ? panel.querySelector(".suite-side-body") : body;
      if (surface?.isConnected) this.showDecision({ ...check, replacement: result.check, can_resend: false }, surface);
      UI.toast(`Stock check ${result.check} sent · Waiting for Stores to confirm`, "success", this.href(result.check));
      if (panel?.isConnected && document.getElementById("scBody")) await this.reload();
    };
  },

  stockBasis(check) {
    if (check.lines.length && check.lines.every((line) => line.basis === "net")) {
      return "Stock was already counted in planning. Only deliveries bought for this need can be set aside here.";
    }
    return check.source_kind === "manual"
      ? "Uses free stock at this location after reservations and safety stock. An MRP run counts stock for planning only."
      : "";
  },

  showConfirmation(data, check, body) {
    const next = data.next;
    const destinations = new Map((next?.documents || []).map((doc) => [doc.no, doc]));
    const stock = Object.entries(data.set_aside || {}).map(([code, qty]) => {
      const line = check.lines.find((item) => item.item_code === code);
      return `<li>${Master.qty(qty, line?.uom)} · ${this.esc(line?.item_name || code)}</li>`;
    });
    const requests = (data.requests || []).map((no) => {
      const doc = destinations.get(no);
      const outcome = data.created_requests ? (data.created_requests.includes(no) ? "Created" : "Updated") : "Linked";
      const status = this.requestOutcome(data, no, doc, outcome, false);
      const href = this.requestHref(doc);
      const ordered = (data.purchases || []).filter((line) => line.request_no === no).map((line) => {
        const item = check.lines.find((entry) => entry.item_code === line.item_code);
        return `${Master.qty(line.qty, line.uom)} · ${this.esc(item?.item_name || line.item_code)}`;
      });
      return `<li>${UI.documentNumber(no, { href })} · ${this.esc(status)}
        ${ordered.length ? `<ul class="u-list">${ordered.map((line) => `<li>${line}</li>`).join("")}</ul>` : ""}</li>`;
    });
    const items = stock.length ? `<ul class="u-list">${stock.join("")}</ul>` : UI.recordEmpty("No stock was set aside.");
    const purchases = UI.formSection("Requested for purchase", requests.length ? `<ul class="u-list">${requests.join("")}</ul>` :
      UI.recordEmpty("No purchase request was created."));
    const facts = [["Material request", UI.documentNumber(check.mr_no, { href: `#/material-requests/${encodeURIComponent(check.mr_no)}` })],
      ["Checked", UI.listDate(check.as_of)]];
    const dialog = body.closest("dialog");
    const note = `<div id="scNote">${purchases}</div>`;
    const options = {
      id: "check-preview", title: "Stock check", number: data.check, status: OpsKit.status("Confirmed", { tone: "approved" }),
      owner: next?.next_owner || "Stores", nextStep: next?.documents?.[0]?.status === "draft" && next.next_owner
        ? `Waiting for ${next.next_owner} to submit` : next?.message || "Review the material request",
      facets: facts, href: `#/store-check/${encodeURIComponent(data.check)}`,
      items: UI.formSection("Stock set aside", items), insight: UI.stockInsight(check),
    };
    const history = { ...check, no: data.check };
    if (dialog) UI.refreshPanel(dialog, { ...options, tabs: [{ key: "result", label: "Result", html: note }, OpsKit.historyTab()] });
    else {
      OpsKit.loadStyles();
      body.innerHTML = `<div class="ops-record">${Master.recordBack("#/store-check", "Stock checks")}${UI.recordHeader({
        number: data.check, title: this.checkTitle(check), status: OpsKit.headerStatus("Confirmed", "approved"), facts: facts,
      })}${this.trail({ ...check, status: "confirmed" }, { confirmed: true, setAside: stock.length > 0,
        short: (data.requests || []).length > 0, bought: (data.requests || []).length > 0, requests: data.requests || [] })}${UI.tabs("scResultTabs", [
        { key: "result", label: "Result", html: `<div id="scNote" class="doc-layout" role="status"><div class="doc-main">${UI.card({ title: "Stock set aside", body: items })}${purchases}</div></div>` },
        { key: "why", label: "Calculation", html: this.calculation(check) }, OpsKit.historyTab(),
      ], "result")}</div>`;
    }
    this.mountHistory(dialog || body, history);
  },
};
