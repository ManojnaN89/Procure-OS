/**
 * Stock: what is on the shelf at each place against its reorder level, the batches the store holds (where the company
 * keeps stock by batch), the stock held for quality, and what is ready to reorder. One page, four tabs: Stock, To
 * reorder, Held and quarantine, Batches. A form opens from a row's action, never all at once.
 *
 * Shared kit: .page-header/.page-actions, .kpi, .card, .filter-bar, .table-wrap > table.data-table, .pill, .doc-no,
 * UI.kpi/UI.pill/UI.tabs/UI.emptyState/UI.loadingState/UI.errorState/UI.callout.
 * Every quantity comes from /api/inventory, /api/inventory/batches or /api/inventory/holds, or from the issue, count,
 * hold, decide and safety-override calls. The screen never works a quantity out: a batch column appears only because
 * /api/inventory/batches sent that batch, and the reorder suggestion shows the rule's own inputs, not a guess.
 * A certificate is uploaded with /api/files and linked or verified by /api/inventory/batches; the uploader never
 * verifies it, and only someone who can inspect goods sees those actions.
 */
const InventoryView = {
  // worst first, so the page opens on what needs attention
  ORDER: ["negative", "stockout", "all_reserved", "below_safety", "reorder", "covered", "over_max", "ok", "not_planned"],
  LABELS: {
    negative: "Negative stock",
    stockout: "Out of stock",
    all_reserved: "All set aside",
    below_safety: "Below safety stock",
    reorder: "Below reorder level",
    covered: "On order",
    over_max: "Over maximum",
    ok: "In stock",
    not_planned: "No reorder level",
  },
  TONE: {
    negative: "blocked",
    stockout: "blocked",
    all_reserved: "waiting",
    below_safety: "blocked",
    reorder: "waiting",
    covered: "waiting",
    over_max: "waiting",
    ok: "done",
    not_planned: "draft",
  },
  // the statuses that need a person to look at the item: a covered line waits for supply, not for a decision
  REORDER_STATUSES: ["negative", "stockout", "all_reserved", "below_safety", "reorder", "covered"],
  POLICY: { minmax: "Min/max", rop: "Reorder level", none: "No reorder policy" },
  // the statuses the stock list draws as a pill (the rest read as plain words)
  PILL_STATUSES: ["negative", "stockout", "below_safety"],
  // the stock a person must act on (a line covered by an order waits for supply, not for a decision)
  ACT_STATUSES: ["negative", "stockout", "all_reserved", "below_safety", "reorder"],
  // The batches read sends dates, not an expiry state or a warning window. This only marks a row for a person; no
  // decision reads it. An API-supplied expiry state takes precedence when one is present.
  NEAR_EXPIRY_DAYS: 30,

  esc(value) {
    return escapeText(value);
  },

  /** A stored quantity is shown exactly as the API sent it; "—" means the API sent none. */
  qty(value, uom = "") {
    return Master.qty(value, uom);
  },

  /** A place as people read it: its name first, the code under it (the batches and holds reads send only the code). */
  place(code, name) {
    return this.esc(name || this.places?.[code] || UI.placeNames?.get(code) || "—");
  },

  async render(container, params = {}) {
    OpsKit.loadStyles();
    const section = params.workSection || params.tab || "stock";
    this.batchId = params.batch || "";
    this.stockItem = section === "stock" ? params.item || "" : "";
    this.reorderItem = section === "reorder" ? params.item || "" : "";
    this.filter = { location: params.location || "", status: "" };
    this.stockSearch = null;
    this.reorderSearch = null;
    this.lines = [];
    this.batches = [];
    this.places = {};
    this.transferLocations = [];
    this.restockItems = new Map();
    this.canRestock = Auth.can("material.manage", "replenishment.run");
    // Batches require stock.view.
    this.mayRead = typeof Auth !== "undefined" && Auth.can("stock.view");
    const reviewAction = this.canRestock ? '<button type="button" class="btn btn-primary" id="invReview"><i class="ti ti-list-check" aria-hidden="true"></i>Check what to reorder</button>' : "";
    const tabs = UI.tabParts("invTabs", [
      { key: "stock", label: "Stock", html: this.stockTabHtml() },
      { key: "reorder", label: "Below reorder level", html: `
        <form class="filter-bar" aria-label="Reorder filters" data-reorder-filters>
          ${UI.filterSelect({ label: UI.label("location", "Place"), name: "location", options: [["", "All places"]] })}
        </form>
        <label class="table-search"><span class="sr-only">Search items to reorder</span>
          <input id="invReorderSearch" type="search" placeholder="Search items to reorder" autocomplete="off">
        </label>
        <div id="invReorder">${UI.loadingState(3, "Loading what is at its reorder level…")}</div>
        <div id="invReorderPreview"></div>` },
      ...(this.mayRead ? [
        { key: "held", label: "Held", html: `<div id="invHolds">${UI.loadingState(3, "Loading the held stock…")}</div>` },
        { key: "batches", label: "Batches", html: `<div id="invBatches">${UI.loadingState(3, "Loading the batches…")}</div>
          <div id="invBatchPreview"></div>` },
      ] : []),
    ], section);
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>${section === "reorder" ? "Below reorder level" : "Inventory"}</h1>
        </div>
        ${UI.pageActions(reviewAction, "")}
      </div>
      <div id="invRestockResult"></div>
      <div class="page-header-row" style="align-items:center;flex-wrap:wrap">
        ${tabs.controls}<div id="invStats" class="cell-muted u-text-sm" role="status"></div>
      </div>${tabs.panels}`;

    const filters = container.querySelector("[data-stock-filters]");
    const stockBinding = UI.bindFilters(filters, {
      panel: container.querySelector("#tableWrap"),
      onChange: async ({ location, status }, progress) => {
        const changed = this.filter.location !== location;
        this.filter = { location, status };
        container.querySelectorAll("[data-stock-chips] [data-filter-key]").forEach((button) => {
          button.setAttribute("aria-pressed", String(button.dataset.filterKey === (status || "all")));
        });
        if (changed) {
          Router.rememberFilters({ location: location || null });
          reorderFilters.elements.location.value = location;
          reorderBinding.sync();
          await this.load();
          if (progress.isCurrent()) this.batchesCard();
        } else this.stockTable();
      },
    });
    const reorderFilters = container.querySelector("[data-reorder-filters]");
    const reorderBinding = UI.bindFilters(reorderFilters, {
      panel: container.querySelector("#invReorder"),
      onChange: async ({ location }) => {
        this.filter.location = location;
        Router.rememberFilters({ location: location || null });
        filters.elements.location.value = location;
        await this.load();
      },
    });
    const search = container.querySelector("#listSearch");
    search.value = Router.context?.params?.search || "";
    UI.bindSearch(search, (query) => {
      Router.rememberFilters({ search: query || null });
      this.stockSearch?.(query);
    });
    const review = document.getElementById("invReview");
    UI.bindSearch(container.querySelector("#invReorderSearch"), (query) => this.reorderSearch?.(query));
    if (review) review.addEventListener("click", () => {
      UI.showTab("invTabs", "reorder");
      void this.runRestock(review);
    });

    await Promise.all([this.load(), ...(this.mayRead ? [this.loadBatches(), this.loadHolds()] : [])]);
    // the Place list fills after the binding, so the place in the address is not a change; it would redraw the table under a click
    stockBinding.sync();
    reorderBinding.sync();
  },

  /** The Held tab: stock on hold for quality, the same work list as Stock on hold (ReturnsView), opening each hold's page. */
  async loadHolds() {
    const box = document.getElementById("invHolds");
    if (!box) return;
    let payload;
    try {
      payload = await API.getJSON("/api/inventory/holds");
    } catch (error) {
      if (box.isConnected) box.innerHTML = error?.status === 403 ? UI.noAccess({ what: "stock on hold", error })
        : UI.errorState({ title: "Stock on hold could not load", text: OpsKit.errorText(error, "Reload the page to try again.") });
      return;
    }
    if (!box.isConnected) return;
    // goods waiting for a receipt's inspection are on To inspect, not a hold to decide
    ReturnsView.holdsRows = (payload.holds || []).filter((hold) => hold.source !== "receipt");
    box.innerHTML = ReturnsView.holdsPanel({});
    ReturnsView.wireHolds(ReturnsView.holdsRows);
    this.setTabCount("held", ReturnsView.holdsRows.length);
  },

  stockTabHtml() {
    return `<div id="stockAction"></div>
      ${UI.listToolbar({
        chips: '<div data-stock-chips></div>',
        filters: `<form class="u-stack-sm" data-stock-filters aria-label="Stock filters">
            <label class="field">${UI.label("location", "Place")}
              <select id="invLocation" name="location"><option value="">All places</option></select>
            </label>
            <label class="field">Status
              <select id="invStatus" name="status"><option value="">All statuses</option></select>
            </label>
            </form>`,
        search: `<label class="table-search"><span class="sr-only">Search stock</span>
          <input id="listSearch" type="search" placeholder="Search items"></label>`,
      })}
      <span class="sr-only" role="status" id="invSummary"></span>
      <div id="tableWrap" class="card u-mt-3">${UI.skeletonRows(5, "Stock")}</div>`;
  },

  /** GET /api/inventory is the one source of the main table and the reorder tab. */
  async load() {
    const request = this.stockRequest = (this.stockRequest || 0) + 1;
    const wrap = document.getElementById("tableWrap");
    const isCurrent = () => wrap?.isConnected && this.stockRequest === request;
    const qs = new URLSearchParams();
    if (this.filter.location) qs.set("location", this.filter.location);
    const query = qs.size ? `?${qs}` : "";
    const recommendations = this.canRestock
      ? API.getJSON(`/api/inventory/restock${query}`).catch((error) => ({ error }))
      : Promise.resolve({ items: [] });
    const cover = API.getJSON(`/api/workspace/stock-cover${query}`).catch(() => null);
    let data;
    try {
      data = await API.getJSON(`/api/inventory${query}`);
    } catch (error) {
      if (!isCurrent()) return;
      const refused = error && error.status === 403;
      const shown = () => (refused ? UI.noAccess({ what: "stock", error }) : UI.errorState({ title: "The stock could not load", text: OpsKit.errorText(error, "Reload the page to try again.") }));
      const gone = document.getElementById("tableWrap");
      if (gone) gone.innerHTML = shown();
      const summary = document.getElementById("invSummary");
      if (summary) summary.textContent = refused ? "Your role cannot read stock." : "The stock could not load.";
      const reorder = document.getElementById("invReorder");
      if (reorder) reorder.innerHTML = shown();
      return;
    }
    const usage = await cover;
    if (!isCurrent()) return;
    this.canIssue = !!data.can_issue;
    this.canAdjust = !!data.can_adjust;
    this.canHold = !!data.can_hold;
    this.transferLocations = data.transfer_locations || [];
    const coverByItem = new Map((usage?.lines || []).map((line) => [this.restockKey(line.item_code, line.location_code), line]));
    this.allLines = (data.lines || []).map((line) => ({ ...line, ...coverByItem.get(this.restockKey(line.item_code, line.location_code)) }));
    this.summary = data.summary || { total: 0, by_status: {} };
    this.fillControls(data);
    // the batch list is drawn again only when no certificate form is open on it: a late reload must not close the form
    if (this.batches?.length && !document.getElementById("coaFormRow")) this.batchesCard();
    this.stockTable();
    const restock = await recommendations;
    if (!isCurrent()) return;
    this.restockError = restock.error;
    this.restockItems = new Map((restock.items || []).map((row) => [this.restockKey(row.item_code, row.location), row]));
    this.restockAsOf = restock.as_of;
    this.reorderPanel();
    this.tabCounts();
  },

  fillControls(data) {
    // the counts are the chips' own: no stray sentence beside the tabs
    const stats = document.getElementById("invStats");
    if (stats) stats.hidden = true;
    const loc = document.getElementById("invLocation");
    (data.locations || []).forEach((l) => { this.places[l.code] = l.name; });
    if (loc && loc.options.length === 1) {
      (data.locations || []).forEach((l) => loc.add(new Option(`${l.name} (${l.code})`, l.code)));
      loc.value = this.filter.location;
      const reorderLocation = document.querySelector("[data-reorder-filters] select");
      if (reorderLocation) {
        (data.locations || []).forEach((l) => reorderLocation.add(new Option(l.name, l.code)));
        reorderLocation.value = this.filter.location;
      }
    }
    const status = document.getElementById("invStatus");
    if (status && status.options.length === 1) {
      this.ORDER.forEach((s) => status.add(new Option(this.LABELS[s], s)));
      status.add(new Option("Runs out soon", "runs_out"));
      status.add(new Option("On hold", "on_hold"));
    }
    const chips = document.querySelector("[data-stock-chips]");
    if (chips && status) {
      const by = data.summary.by_status || {};
      // All first, then the worst: what runs out soon, what is below its reorder level, then the rest
      chips.innerHTML = UI.filterChips({ label: "Stock status", allFirst: true, items: [
        ["all", "All", data.summary.total],
        ["runs_out", "Runs out soon", this.allLines.filter((line) => line.runs_out_on > businessToday()).length],
        ["reorder", "Below reorder level", by.reorder || 0], ["stockout", "Out of stock", by.stockout || 0],
        ["on_hold", "On hold", this.allLines.filter((line) => line.holds > 0).length], ["over_max", "Over maximum", by.over_max || 0],
      ].map(([key, label, count]) => ({ key, label, count, active: (this.filter.status || "all") === key })) });
      UI.bindFilterChips(chips.querySelector(".suite-filters"), (key) => {
        status.value = key === "all" ? "" : key;
        status.dispatchEvent(new Event("change", { bubbles: true }));
      });
    }
  },

  /** A count on a tab says how much work sits behind it; the hot one is what needs a decision now. */
  tabCounts() {
    this.setTabCount("reorder", this.reorderRows(this.allLines).length, true);
    this.setTabCount("batches", (this.batches || []).length);
  },

  setTabCount(key, count, hot = false) {
    const button = document.getElementById(`invTabs-tab-${key}`);
    if (!button) return;
    let badge = button.querySelector(".cx-tab-count");
    if (!count) {
      if (badge) badge.remove();
      return;
    }
    if (!badge) {
      badge = document.createElement("span");
      badge.className = "cx-tab-count";
      button.appendChild(badge);
    }
    badge.textContent = String(count);
    badge.classList.toggle("is-hot", !!hot);
  },

  /** Where a line sits in the worst-first order: what runs out soon, then what is below its reorder level, then `ORDER`. */
  worst(line) {
    if (line.runs_out_on > businessToday()) return 0;
    return line.status === "reorder" ? 1 : 2 + this.ORDER.indexOf(line.status);
  },

  /** The shelf at each place, worst first. The row buttons open one form at a time above this table. */
  stockTable() {
    const wrap = document.getElementById("tableWrap");
    if (!wrap) return;
    const summary = document.getElementById("invSummary");
    if (summary) summary.textContent = plural(this.summary.total, "stock line");
    const lines = (this.allLines || [])
      .filter((l) => this.filter.status === "runs_out" ? l.runs_out_on > businessToday() :
        this.filter.status === "on_hold" ? l.holds > 0 : !this.filter.status || l.status === this.filter.status)
      .sort((a, b) => this.worst(a) - this.worst(b) || a.item_code.localeCompare(b.item_code));
    this.lines = lines;
    this.stockSearch = null;
    if (this.stockItem) {
      this.stockPage(wrap, this.allLines.find((entry) => entry.item_code === this.stockItem));
      return;
    }
    if (!this.summary.total) {
      wrap.innerHTML = UI.emptyState({
        title: "No stock on record yet",
        text: "Import the master data and the stock history first.",
        icon: "ti-packages",
      });
      return;
    }
    if (!lines.length) {
      wrap.innerHTML = UI.emptyState({ title: "No stock matches this filter", icon: "ti-filter" });
      return;
    }
    // one place on the list: the Place column would only repeat itself, and the item gets its room back
    const manyPlaces = new Set((this.allLines || []).map((line) => line.location_code)).size > 1;
    wrap.innerHTML = UI.dataTable({
      label: "Stock by place", open: true, worklist: true, empty: "No matching stock",
      columns: [
        { key: "item", label: "Item" }, ...(manyPlaces ? [{ key: "place", label: "Place", type: "person" }] : []),
        { key: "on_hand", label: "On hand", type: "qty" }, { key: "reserved", label: "Set aside", type: "qty" },
        { key: "on_order", label: "On order", type: "qty" }, { key: "days_of_cover", label: "Days left", type: "count", width: 88 },
        { key: "reorder_point", label: "Reorder level", type: "qty", width: 100 },
        { key: "status", label: "Status", type: "status" }, UI.nextStepColumn(),
      ],
      rows: lines.map((line, index) => ({
        key: index, values: { ...line, item: line.item_name, place: line.location_name || line.location_code },
        cells: {
          item: UI.recordButton(`${line.item_name || line.item_code} · ${line.item_code}`),
          place: UI.tableText(line.location_name || this.places[line.location_code] || "—"),
          on_hand: this.qty(line.on_hand, line.uom), reserved: this.qty(line.reserved), on_order: this.qty(line.on_order),
          days_of_cover: this.daysLeft(line),
          reorder_point: line.reorder_point == null ? "—" : this.qty(line.reorder_point),
          status: this.statusText(line),
          actions: this.stockStep(line),
        },
      })),
    }) + ((this.allLines || []).length === 500 ? '<div class="suite-list-foot">First 500 records</div>' : "");
    const table = UI.bindTable(wrap, {
      onSelection: () => this.hideEmptyColumns(wrap, ["days_of_cover", "reorder_point"]),
      onOpen: (key, opener) => {
        const line = lines[Number(key)];
        if (opener?.dataset.stockAction) {
          opener.closest("[popover]")?.hidePopover();
          if (opener.dataset.stockAction === "transfer") this.openTransfer(line);
          else if (opener.dataset.stockAction === "hold") this.openHold(line);
          else this.openAction(opener.dataset.stockAction, line);
        } else this.previewStock(wrap, line, opener);
      },
    });
    this.stockSearch = table.search;
    const query = document.getElementById("listSearch")?.value;
    if (query) table.search(query);
  },

  hideEmptyColumns(root, keys) {
    for (const key of keys) {
      const cells = [...root.querySelectorAll(`[data-column="${key}"]`)];
      const hidden = !cells.some((cell) => !cell.closest("tr").hidden && cell.dataset.value?.trim());
      for (const cell of cells) cell.hidden = hidden;
      const col = root.querySelector("colgroup")?.children[cells[0]?.cellIndex];
      if (col) col.hidden = hidden;
      for (const option of root.querySelectorAll(`[data-mobile-sort] option:is([value="${key}"], [value="-${key}"])`)) {
        option.hidden = option.disabled = hidden;
      }
    }
  },

  /** The status in words; a chip only for stock a person must act on, the run-out forecast on hover. */
  statusText(line) {
    const runsOut = line.runs_out_on > businessToday();
    // a pill only for stock that runs out or is out; "All set aside" and "Below reorder level" are plain words in the list
    const act = runsOut || this.PILL_STATUSES.includes(line.status);
    return OpsKit.status(this.statusWord(line), { act, tone: runsOut ? "waiting" : this.TONE[line.status] || "waiting",
      reason: runsOut ? "Projected to run out on " + UI.date(line.runs_out_on) : "" });
  },

  statusWord(line) {
    // a line that will run out is called that, whatever else its status says: it is the one thing the store acts on first
    if (line.runs_out_on > businessToday()) return "Runs out soon";
    return this.LABELS[line.status] || UI.sentenceCase(String(line.status || "").replace(/_/g, " "));
  },

  /** The status in a stock record's header: always the pill, the same word as the list. */
  headerStatus(line) {
    const runsOut = line.runs_out_on > businessToday();
    return OpsKit.headerStatus(this.statusWord(line), this.TONE[line.status] || "draft",
      runsOut ? "Projected to run out on " + UI.date(line.runs_out_on) : "");
  },

  /** A record's More menu from its stock actions: the same rows with an icon. */
  moreActions(line) {
    const icons = { issue: "package-export", transfer: "arrows-exchange", count: "list-numbers", hold: "lock" };
    return this.rowChoices(line).map(([kind, label, title]) => UI.moreItem(label, { icon: icons[kind], title, data: { stock: kind } }));
  },

  /** The one button of a stock row: Reorder when a request is due, else View (the record, where Issue, Count and Hold are). */
  stockStep(line) {
    if (this.restockFor(line)?.qty && this.REORDER_STATUSES.includes(line.status)) return UI.nextStep("Reorder", { href: this.stockHref(line, "reorder") });
    return UI.nextStep("View", { data: { rowOpen: "" } });
  },

  daysLeft(line) {
    const days = line.days_of_cover;
    if (days == null || !Number.isFinite(Number(days))) return UI.tableText("—", "cell-muted", "No usage in the last 90 days, so no days left to show");
    return UI.tableText(formatQty(days), "", plural(formatQty(days), "day"));
  },

  stockHref(line, tab) {
    return `#/inventory?tab=${tab}&location=${encodeURIComponent(line.location_code)}&item=${encodeURIComponent(line.item_code)}`;
  },

  stockRecord(line) {
    const choices = this.rowChoices(line);
    const restock = this.restockFor(line);
    const actions = choices.map(([kind, label, title]) => `<button type="button" class="btn" data-stock="${kind}" title="${title}">${label}</button>`);
    if (restock?.qty) actions.unshift(`<a class="btn btn-primary" href="${this.stockHref(line, "reorder")}">Reorder</a>`);
    return {
      title: line.item_name || line.item_code, number: line.item_code,
      href: this.stockHref(line, "stock"),
      status: this.headerStatus(line),
      facets: [["Place", this.place(line.location_code, line.location_name)], ["Category", UI.tableText(line.category_name || line.category)]],
      owner: "Store team", nextStep: this.REORDER_STATUSES.includes(line.status) ? "Review the reorder" : "",
      items: this.stockDetails(line) + '<div data-stock-movements></div>',
      activity: line.last_movement ? [{ title: "Last stock movement", date: line.last_movement }] : [],
      footer: actions.length ? `<div class="btn-row">${actions.join("")}</div>` : "",
    };
  },

  /** What the stock record shows apart from its movements: the position, the levels, what is held and the batches. */
  stockDetails(line) {
    return this.stockStats(line, ["Free", line.available]) +
      UI.facts([["Reorder level", this.qty(line.reorder_point, line.uom)], ["Maximum", this.qty(line.max_qty, line.uom)]]) +
      this.held(line) + this.stockBatches(line);
  },

  stockStats(line, extra, onOrder = line.on_order) {
    const unit = UI.unit(line.uom);
    return UI.statStrip([
      ["On hand", line.on_hand], ["Set aside", line.reserved], ["On order", onOrder], extra,
    ].map(([label, value]) => ({ label, value: value == null ? "—" : `${formatQty(value, line.uom)} ${unit}`.trim() })), "Stock position");
  },

  stockBatches(line) {
    const batches = (this.batches || []).filter((lot) => lot.item_code === line.item_code && lot.location_code === line.location_code)
      .sort((a, b) => String(a.created_at || "9999").localeCompare(String(b.created_at || "9999")));
    return UI.formSection("Batches · oldest first", UI.dataTable({ label: "Stock batches", empty: "No batches at this place",
      columns: [{ key: "batch", label: "Batch", sort: false }, { key: "qty", label: "Usable", numeric: true, sort: false },
        { key: "received", label: "Received", sort: false }, { key: "expiry", label: "Expiry", sort: false }],
      rows: batches.map((lot) => ({ key: lot.lot_id, cells: {
        batch: `<a href="${this.batchHref(lot)}">${this.esc(lot.batch_no)}</a>`, qty: this.qty(lot.on_hand, lot.uom),
        received: UI.listDate(OpsKit.day(lot.created_at)), expiry: lot.expiry_date ? UI.listDate(lot.expiry_date) : "—",
      } })),
    }));
  },

  /** The History of a record that has no timeline endpoint yet: the events as When, Who, What, oldest first. */
  historyTab(key) {
    return { key: "history", label: "History", html: `<div data-${key}-history>${UI.loadingState(3, "Loading the history…")}</div>` };
  },

  /** Stock item history: its last movements (the stock-cover read), switch here when a timeline endpoint exists. */
  stockEvents(movements = [], line) {
    const name = { receipt: "Received", issue: "Issued", return: "Returned", adjust: "Stock adjustment",
      transfer_in: "Transferred in", transfer_out: "Transferred out" };
    const events = movements.map((row) => ({ at: row.date, who: "—",
      what: `${name[row.type] || "Stock movement"} · ${formatQty(row.quantity, row.uom)} ${UI.unit(row.uom)}${row.ref_doc ? " · " + row.ref_doc : ""}` }));
    if (!events.length && line?.last_movement) events.push({ at: line.last_movement, who: "—", what: "Last stock movement" });
    return events.sort((a, b) => String(a.at || "").localeCompare(String(b.at || "")));
  },

  stockPage(host, line) {
    const back = UI.backLink("#/inventory?tab=stock", "Stock");
    if (!line) { host.innerHTML = back + UI.recordEmpty("Stock item unavailable."); return; }
    const reorder = this.restockFor(line)?.qty ? UI.nextStep("Reorder", { href: this.stockHref(line, "reorder") }) : "";
    const more = this.moreActions(line);
    OpsKit.loadStyles();
    host.classList?.add("ops-record");
    host.innerHTML = back + UI.recordHeader({
      number: line.item_code, title: line.item_name || line.item_code, status: this.headerStatus(line),
      facts: [["Place", this.place(line.location_code, line.location_name)], ["Category", UI.tableText(line.category_name || line.category)],
        ["On hand", this.qty(line.on_hand, line.uom)], ["Free", this.qty(line.available, line.uom)], ["On order", this.qty(line.on_order, line.uom)]],
      primary: reorder, more,
    }) + UI.tabs("stockRecord", [
      { key: "details", label: "Details", html: `<div data-stock-insight></div>${UI.card({ body: this.stockDetails(line) })}` },
      this.historyTab("stock"),
    ], "details");
    WorkRecommendations.attach(host.querySelector("[data-stock-insight]"), "stock_item", `${line.item_code}|${line.location_code}`);
    void this.loadStockEvidence(host, line);
    this.wireStockActions(host, line);
  },

  previewStock(host, line, opener) {
    const panel = UI.openPreview(host, { id: "stock-preview", ...this.stockRecord(line) }, { opener });
    WorkRecommendations.attach(panel.querySelector(".suite-side-body"), "stock_item", `${line.item_code}|${line.location_code}`);
    void this.loadStockEvidence(panel, line);
    this.wireStockActions(panel, line);
  },

  async loadStockEvidence(root, line, reorder = false) {
    const query = new URLSearchParams({ location: line.location_code, item: line.item_code });
    if (reorder) query.set("restock", "true");
    const data = await API.getJSON(`/api/workspace/stock-cover?${query}`).catch(() => null);
    if (!root.isConnected) return;
    const history = root.querySelector("[data-stock-history]");
    if (history) history.innerHTML = DocTimeline.table(this.stockEvents(data?.movements, line), "No stock movements recorded.", line.item_code);
    const movements = root.querySelector("[data-stock-movements]");
    if (movements) movements.innerHTML = UI.formSection("Last movements", this.movementList(data?.movements));
    const projection = root.querySelector("[data-stock-projection]");
    if (projection) {
      const series = data?.lines[0]?.projection || [];
      const dateLabel = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", timeZone: "Asia/Kolkata" });
      projection.innerHTML = UI.formSection("Stock, next 14 days",
        Charts.line({ title: "Projected free stock before further receipts", points: series.map((row) => ({
          label: dateLabel.format(new Date(row.date)), fullLabel: UI.date(row.date), value: row.quantity,
        })), format: (value) => `${formatQty(value, line.uom)} ${UI.unit(line.uom)}` }) +
        "");
    }
    const basis = root.querySelector("[data-restock-basis]");
    const plan = data?.restock;
    if (basis) basis.innerHTML = UI.facts([
      ["Need by", plan ? UI.listDate(plan.need_by) : "—"],
      ["Price basis", plan?.price_basis ? UI.tableText(UI.estimateSource(plan.price_basis)) : "—"],
      ["Suggested estimate", plan?.estimate == null ? "—" : UI.listMoney(plan.estimate)],
      ["Route", plan?.route ? UI.tableText(plan.route) : "—"],
    ]);
  },

  movementList(rows = []) {
    const name = { receipt: "Received", issue: "Issued", return: "Returned", adjust: "Stock adjustment",
      transfer_in: "Transferred in", transfer_out: "Transferred out" };
    return rows.length ? UI.timeline(rows.map((row) => ({
      title: `${name[row.type] || "Stock movement"} · ${formatQty(row.quantity, row.uom)} ${UI.unit(row.uom)}`,
      detail: [row.location_name, row.ref_doc].filter(Boolean).join(" · "), date: row.date,
    }))) : UI.recordEmpty("No stock movements recorded.");
  },

  wireStockActions(root, line) {
    root.querySelectorAll("[data-stock]").forEach((button) => {
      button.onclick = () => {
        root.querySelector("[data-close-panel]")?.click();
        if (button.dataset.stock === "transfer") this.openTransfer(line);
        else if (button.dataset.stock === "hold") this.openHold(line);
        else this.openAction(button.dataset.stock, line);
      };
    });
  },

  /** What may be done to this row: issue, transfer, count or hold. */
  rowChoices(l) {
    const name = this.esc(l.item_name || l.item_code);
    const at = this.esc(l.location_name || l.location_code);
    return [
      this.canIssue ? ["issue", "Issue", `Issue ${name} at ${at}`] : null,
      this.transferLocations.length > 1 && this.transferLocations.includes(l.location_code)
        ? ["transfer", "Transfer", `Transfer ${name} from ${at}`] : null,
      this.canAdjust ? ["count", "Count", `Count ${name} at ${at}`] : null,
      this.canHold ? ["hold", "Hold", `Hold ${name} at ${at}`] : null,
    ].filter(Boolean);
  },

  /** Muted lines under on hand: what is set aside, held for quality and kept as safety stock. */
  held(l) {
    const shown = (v) => v && String(v) !== "0";
    const parts = [];
    if (shown(l.reserved)) parts.push(`${this.esc(formatQty(l.reserved))} set aside for production`);
    if (shown(l.quarantine)) parts.push(`${this.esc(formatQty(l.quarantine))} in quarantine`);
    if (shown(l.blocked)) parts.push(`${this.esc(formatQty(l.blocked))} blocked`);
    if (shown(l.safety_stock)) parts.push(`${this.esc(formatQty(l.safety_stock))} safety stock`);
    if (l.available && String(l.available).startsWith("-")) parts.push(`${this.esc(formatQty(String(l.available).slice(1)))} below safety stock`);
    return parts.map((t) => `<div class="cell-muted u-text-xs">${t}</div>`).join("");
  },

  restockKey(item, location) {
    return JSON.stringify([item, location]);
  },

  restockFor(line) {
    return this.restockItems.get(this.restockKey(line.item_code, line.location_code));
  },

  reorderRows(lines = []) {
    return lines.filter((line) => this.REORDER_STATUSES.includes(line.status));
  },

  reorderPanel() {
    const box = document.getElementById("invReorder");
    if (!box) return;
    this.reorderSearch = null;
    if (this.reorderItem && !this.restockError) {
      this.restockPage(box, this.allLines.find((line) => line.item_code === this.reorderItem));
      return;
    }
    if (this.restockError) {
      box.innerHTML = UI.errorState({ title: "Restock quantities unavailable", text: OpsKit.errorText(this.restockError, "Reload the page to try again.") });
      return;
    }
    const rows = this.reorderRows(this.allLines)
      .sort((a, b) => this.ORDER.indexOf(a.status) - this.ORDER.indexOf(b.status) || a.item_code.localeCompare(b.item_code));
    const byLabel = new Map(rows.map((line) => [
      `${line.item_name || line.item_code} (${line.item_code}) at ${line.location_name || line.location_code} (${line.location_code})`, line,
    ]));
    const selectable = rows.some((line) => this.restockFor(line)?.qty);
    box.innerHTML = (selectable ? UI.bulkBar({
      actions: '<button type="button" class="btn btn-sm" data-reorder-bulk disabled>Create restock requests</button>',
    }) : "") + UI.dataTable({
      label: "Stock to reorder", open: true, worklist: true, select: selectable, empty: "Nothing at or below its reorder level",
      columns: [
        { key: "item", label: "Item" }, { key: "place", label: "Place", type: "person" },
        { key: "on_hand", label: "On hand", type: "qty" }, { key: "on_order", label: "On order", type: "qty" },
        { key: "reorder_point", label: "Reorder level", type: "qty", width: 100 }, { key: "suggested", label: "Suggested", type: "qty" },
        { key: "status", label: "Status", type: "status" }, UI.nextStepColumn(),
      ],
      rows: Array.from(byLabel, ([key, line]) => {
        const restock = this.restockFor(line);
        return {
          key, selectable: Boolean(restock?.qty),
          values: { ...line, item: line.item_name, place: line.location_name, suggested: restock?.qty },
          cells: {
            item: UI.recordButton(line.item_name || line.item_code, line.item_code),
            place: UI.tableText(line.location_name || this.places[line.location_code] || "—"),
            status: OpsKit.status(this.statusWord(line), { act: this.ACT_STATUSES.includes(line.status), tone: this.TONE[line.status] }),
            on_hand: this.qty(line.on_hand, line.uom), on_order: this.qty(line.on_order, line.uom),
            reorder_point: this.qty(line.reorder_point, line.uom), suggested: this.qty(restock?.qty, restock?.uom),
            actions: UI.nextStep(restock?.qty ? "Reorder" : "View", { data: { rowOpen: "" } }),
          },
        };
      }),
    });
    const bulk = box.querySelector("[data-reorder-bulk]");
    const table = UI.bindTable(box, {
      onOpen: (key, opener) => this.previewRestock(byLabel.get(key), opener),
      onSelection: (keys) => {
        if (bulk) bulk.disabled = !keys.length;
        this.hideEmptyColumns(box, ["reorder_point", "suggested"]);
      },
    });
    if (bulk) bulk.onclick = () => this.runRestock(bulk, table.selected().map((key) => this.restockSelection(byLabel.get(key))));
    this.reorderSearch = table.search;
    const query = document.getElementById("invReorderSearch")?.value.trim();
    if (query) table.search(query);
  },

  restockSelection(line, qty) {
    return { item_code: line.item_code, location: line.location_code, qty };
  },

  restockRecord(line) {
    const restock = this.restockFor(line) || {};
    const next = restock.qty ? "Create a restock request" : restock.blocked || "Review stock and open supply";
    return {
      title: line.item_name || line.item_code, number: line.item_code,
      href: this.stockHref(line, "reorder"),
      status: this.headerStatus(line),
      owner: "Stores", nextStep: next,
      amount: restock.value == null ? "" : UI.money(restock.value, true),
      facets: [["Place", this.place(line.location_code, line.location_name)], ["Policy", this.esc(this.POLICY[line.policy] || "—")]],
      items: this.stockStats(line, ["Reorder level", line.reorder_point], restock.open_supply ?? line.on_order) +
        '<div data-stock-projection></div>' +
        UI.formSection("Reorder", UI.facts([
          ["Suggested quantity", this.qty(restock.qty, restock.uom)], ["Maximum", this.qty(line.max_qty, line.uom)],
          ["Unreserved", this.qty(restock.free ?? line.available, line.uom)], ["Used in the last 90 days", this.qty(restock.usage, line.uom)],
          ["Delivery days", restock.lead_days == null ? "—" : this.esc(plural(restock.lead_days, "day"))],
        ])),
      insight: UI.insight({
        recommendation: !!restock.qty, summary: restock.blocked || restock.reason || "",
        details: UI.facets([["Check", "Reorder level"], ["As of", UI.listDate(this.restockAsOf)]]),
      }),
      activity: line.last_movement ? [{ title: "Last stock movement", date: line.last_movement }] : [],
      body: '<div data-restock-basis></div><p class="field-error" data-restock-error role="alert"></p>',
      primary: restock.qty ? '<button type="submit" form="restock-quantity" class="btn btn-primary" data-create-restock>Create request</button>' : "",
      more: restock.qty ? ['<button type="button" class="btn" data-adjust-restock>Adjust quantity</button>'] : [],
      get footer() {
        return this.primary ? `<div class="btn-row">${this.primary}${this.more.join("")}</div>` : "";
      },
    };
  },

  restockPage(host, line) {
    const back = UI.backLink("#/material-requests/reorder", "Below reorder level");
    if (!line) { host.innerHTML = back + UI.recordEmpty("Stock item unavailable."); return; }
    const record = this.restockRecord(line);
    const restock = this.restockFor(line) || {};
    OpsKit.loadStyles();
    host.classList?.add("ops-record");
    host.innerHTML = back + UI.recordHeader({
      number: line.item_code, title: line.item_name || line.item_code, status: this.headerStatus(line),
      value: restock.value != null && Auth.can("price.view") ? UI.listMoney(restock.value) : "",
      facts: [["Place", this.place(line.location_code, line.location_name)], ["Policy", this.esc(this.POLICY[line.policy] || "—")],
        ["On hand", this.qty(line.on_hand, line.uom)], ["On order", this.qty(restock.open_supply ?? line.on_order, line.uom)],
        ["Reorder level", this.qty(line.reorder_point, line.uom)]],
      // the header's one primary is the soft Next step button; Adjust quantity is a row of More
      primary: record.primary.replace('class="btn btn-primary"', 'class="btn btn-sm btn-next"'),
      more: restock.qty ? [UI.moreItem("Adjust quantity", { icon: "adjustments", data: { adjustRestock: "" } })] : [],
    }) + UI.tabs("restockRecord", [
      { key: "reorder", label: "Reorder", html: record.insight + UI.card({ body: record.items + record.body }) },
      this.historyTab("stock"),
    ], "reorder");
    this.wireRestock(host, line);
    void this.loadStockEvidence(host, line, true);
  },

  previewRestock(line, opener) {
    const host = document.getElementById("invReorderPreview");
    const itemLink = Auth.can("master.view");
    const panel = UI.openPreview(host, { id: "restock-preview", ...this.restockRecord(line),
      ...(itemLink ? { href: `#/items/${encodeURIComponent(line.item_code)}`, openLabel: "Open item" } : {}),
    }, { opener });
    this.wireRestock(panel, line);
    void this.loadStockEvidence(panel, line, true);
    const actions = panel.querySelector("[data-adjust-restock]")?.parentElement;
    actions?.insertAdjacentHTML("beforeend", '<button type="button" class="btn" data-defer-restock>Not now</button>');
    panel.querySelector("[data-defer-restock]")?.addEventListener("click", () => panel.querySelector("[data-close-panel]")?.click());
  },

  wireRestock(root, line) {
    const restock = this.restockFor(line) || {};
    if (!restock.qty) return;
    const error = root.querySelector("[data-restock-error]");
    const create = root.querySelector("[data-create-restock]");
    const adjust = root.querySelector("[data-adjust-restock]");
    error.insertAdjacentHTML("beforebegin", `
      <form id="restock-quantity">
        <label class="field">Quantity (${this.esc(UI.unit(restock.uom))})
          <input type="number" name="qty" min="0.001" step="0.001" required value="${this.esc(restock.qty)}">
        </label>
      </form>`);
    const form = root.querySelector("#restock-quantity");
    adjust.onclick = () => {
      form.elements.qty.focus();
    };
    form.onsubmit = async (event) => {
      event.preventDefault();
      error.textContent = "";
      const qty = form.elements.qty.value === String(restock.qty) ? undefined : form.elements.qty.value;
      const result = await this.runRestock(create, [this.restockSelection(line, qty)], error);
      if (result?.requests?.length || Object.keys(result?.combined || {}).length) root.querySelector("[data-close-panel]")?.click();
      else if (result) error.textContent = result.skipped_items?.[0]?.reason || "No request was created.";
    };
  },

  async runRestock(button, items, error) {
    const host = document.getElementById("invRestockResult");
    if (!host || host.getAttribute("aria-busy") === "true") return null;
    const label = button.innerHTML;
    button.disabled = true;
    button.textContent = "Checking stock…";
    host.setAttribute("aria-busy", "true");
    host.innerHTML = '<p role="status" class="loading">Checking stock and creating restock requests…</p>';
    let response;
    try {
      response = await API.postJSON("/api/inventory/restock", { location: this.filter.location || null, items });
    } catch {
      response = { ok: false, data: { detail: "Could not reach the server. Try again." } };
    } finally {
      button.disabled = false;
      button.innerHTML = label;
      host.removeAttribute("aria-busy");
    }
    if (!host.isConnected) return null;
    if (!response.ok) {
      const detail = response.data?.detail;
      const message = typeof detail === "string" ? detail : detail?.[0]?.msg || "The requests could not be created.";
      host.innerHTML = UI.callout("danger", "Restock could not run", this.esc(message));
      if (error) error.textContent = message;
      UI.toast(message, "error");
      return null;
    }
    const data = response.data;
    const requests = data.requests || [];
    const combined = [...new Set(Object.values(data.combined || {}))];
    const skipped = data.skipped_items || [];
    const title = requests.length ? `${plural(requests.length, "restock request")} created`
      : skipped.length || combined.length ? "Restock check complete" : "Nothing at or below its reorder level";
    const href = (no) => Auth.can("track.view") ? TrackView.href(no)
      : Auth.can("request.view") ? `#/requisitions/${encodeURIComponent(no)}` : "";
    const link = (no) => UI.documentNumber(no, { href: href(no) });
    const destinations = new Map((data.destinations || []).map((destination) => [destination.no, destination]));
    const documents = requests.map((request) => {
      const next = destinations.get(request.no);
      const progress = [next?.message, next?.next_owner && UI.withWho(next.next_owner, { lower: true })].filter(Boolean).join(" ");
      return `<li>${link(request.no)} · ${UI.documentText(request.submit_error || progress || "Open the request for its status")}</li>`;
    });
    for (const no of combined) documents.push(`<li>Added to ${link(no)}</li>`);
    const left = skipped.map((row) => {
      const line = this.allLines.find((item) => item.item_code === row.item_code && item.location_code === row.location);
      return `<li>${this.esc(line?.item_name || row.item_code)} · ${this.place(row.location)} · ${this.esc(row.reason)}</li>`;
    });
    host.innerHTML = UI.card({
      title, body: (documents.length ? `<ul class="u-list">${documents.join("")}</ul>` : "") +
        (left.length ? `<details><summary>${plural(left.length, "item")} skipped</summary><ul class="u-list">${left.join("")}</ul></details>` : ""),
    });
    const first = requests[0]?.no || combined[0];
    if (first) UI.actionToast({ outcome: title, next: destinations.get(first), href: href(first) || "#/inventory?tab=reorder", detail: first });
    else UI.toast(title, "success", "#/inventory?tab=reorder");
    await this.load();
    return data;
  },

  openTransfer(line) {
    const box = document.getElementById("stockAction");
    const destinations = this.transferLocations.filter((place) => place !== line.location_code);
    box.innerHTML = `
      <section class="card u-mb-4">
        <div class="card-head">
          <div>
            <h2 class="card-title">Transfer stock: ${this.esc(line.item_name)}</h2>
            <p class="card-sub">From ${this.esc(line.location_name || line.location_code)}</p>
          </div>
          <div class="card-actions"><button type="button" class="btn btn-sm" id="transferCancel">Close</button></div>
        </div>
        <div class="card-body">
          <form class="form-grid" id="transferForm">
            <label>Destination
              <select name="destination" required>
                <option value="">Choose a stock location</option>
                ${destinations.map((code) => `<option value="${this.esc(code)}">${this.esc(this.places[code] || code)} (${this.esc(code)})</option>`).join("")}
              </select>
            </label>
            <label>Quantity (${this.esc(UI.unit(line.uom) || "stock units")})
              <input name="qty" type="number" min="0.0001" step="0.0001" required>
            </label>
          </form>
          ${UI.formActions({ primary: '<button type="submit" form="transferForm" class="btn btn-primary btn-sm">Post transfer</button>' })}
          <div class="note-line" role="status"></div>
        </div>
      </section>`;
    const form = box.querySelector("#transferForm");
    form.querySelector("select").focus();
    box.querySelector("#transferCancel").addEventListener("click", () => { box.innerHTML = ""; });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const { destination, qty } = Object.fromEntries(new FormData(form));
      const save = box.querySelector('button[form="transferForm"]');
      const note = box.querySelector(".note-line");
      save.disabled = true;
      note.textContent = "";
      let result;
      try {
        result = await API.postJSON("/api/inventory/transfers", { item_code: line.item_code, source: line.location_code, destination, qty });
      } catch {
        note.textContent = "No response from the server. Check both balances before trying again.";
        save.disabled = false;
        return;
      }
      if (!result.ok) {
        note.textContent = OpsKit.errorText(result.data, "The transfer could not be posted.");
        save.disabled = false;
        return;
      }
      const done = result.data;
      UI.actionToast({ outcome: "Stock transferred", detail: line.item_name,
        next: { message: "Stock moved to " + (this.places[destination] || "the destination") },
        href: "#/inventory?tab=stock&location=" + encodeURIComponent(destination) + "&search=" + encodeURIComponent(line.item_code) });
      const batches = done.lines.filter((pick) => pick.batch_no).map((pick) =>
        `<li>${this.esc(pick.batch_no)}: ${this.qty(pick.qty, line.uom)}${pick.expiry_date ? ` · expires ${this.esc(UI.date(pick.expiry_date))}` : ""}${pick.certificate_no ? ` · COA ${this.esc(pick.certificate_no)}` : ""}</li>`).join("");
      if (box.contains(form)) {
        box.innerHTML = UI.callout("success", "Stock transferred", `
          <p>${this.qty(done.qty, line.uom)} of ${this.esc(line.item_name)} moved from ${this.esc(line.location_name)} to ${this.esc(this.places[destination] || destination)}.</p>
          <p>Reference: <span class="doc-no">${this.esc(done.reference)}</span></p>${batches ? `<ul>${batches}</ul>` : ""}`);
      }
      await this.refresh();
    });
    box.scrollIntoView({ block: "nearest" });
  },

  openAction(kind, line) {
    const box = document.getElementById("stockAction");
    if (!box || !line) return;
    const issue = kind === "issue";
    box.innerHTML = `
      <section class="card u-mb-4">
        <div class="card-head">
          <div>
            <h2 class="card-title">${issue ? "Issue stock" : "Record a count"}: ${this.esc(line.item_name)} at ${this.esc(line.location_name || line.location_code)}</h2>
            <div class="card-sub">On hand in the books: ${this.qty(line.on_hand, line.uom)}</div>
          </div>
          <div class="card-actions"><button type="button" class="btn btn-sm" id="stockCancel">Close</button></div>
        </div>
        <div class="card-body">
          <form class="form-grid" id="stockForm">
            <label>${issue ? "Quantity to issue" : "Quantity counted"}
              <input id="stockQty" type="number" min="0" step="any" placeholder="For example 10">
            </label>
            <label>${issue ? "Issue to" : "Reason for the difference"}
              <input id="stockWhy" placeholder="${issue ? "Department, machine or job" : "For example damaged in handling"}" required>
            </label>
          </form>
          ${UI.formActions({ primary: `<button type="submit" form="stockForm" class="btn btn-primary btn-sm" id="stockSave">${issue ? "Issue stock" : "Save count"}</button>` })}
          <div id="stockNote" class="note-line" role="status"></div>
        </div>
      </section>`;
    document.getElementById("stockQty").focus();
    document.getElementById("stockCancel").addEventListener("click", () => { box.innerHTML = ""; });
    document.getElementById("stockForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const qty = document.getElementById("stockQty").value;
      const why = document.getElementById("stockWhy").value;
      const note = document.getElementById("stockNote");
      note.textContent = "";
      const save = document.getElementById("stockSave");
      save.disabled = true;
      const body = issue
        ? { item_code: line.item_code, location: line.location_code, qty, reference: why }
        : { item_code: line.item_code, location: line.location_code, counted_qty: qty, reason: why };
      let res;
      try {
        res = await API.postJSON(issue ? "/api/inventory/issue" : "/api/inventory/count", body);
      } catch {
        res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
      } finally {
        save.disabled = false;
      }
      if (!res.ok && res.data.needs_override) {
        this.askOverride(line, qty, why, res.data);
        return;
      }
      if (!res.ok) {
        note.textContent = OpsKit.errorText(res.data, "That did not work.");
        return;
      }
      const outcome = issue ? "Stock issued" : ({
        posted: "Stock count posted automatically", pending: "Stock count sent to a second person",
        unchanged: "Books already match the count",
      }[res.data.status] || "Stock count saved");
      const message = issue ? "Issued to " + why : res.data.reason;
      UI.actionToast({ outcome,
        detail: line.item_name, next: { message },
        href: "#/inventory?tab=stock&location=" + encodeURIComponent(line.location_code) + "&search=" + encodeURIComponent(line.item_code) });
      box.innerHTML = UI.callout(res.data.status === "pending" ? "info" : "success", outcome,
        `<p>${this.esc(line.item_name)} at ${this.esc(line.location_name || line.location_code)} · ${this.esc(formatQty(qty))} ${this.esc(UI.unit(line.uom))}</p>` +
        (issue || !message ? "" : `<p>${this.esc(message)}</p>`));
      await this.refresh();
    });
  },

  /** After a write: every figure on the page comes from the server again, so no local calculation can drift. */
  async refresh() {
    const keep = { stockAction: document.getElementById("stockAction")?.innerHTML || "" };
    await Promise.all([this.load(), ...(this.mayRead ? [this.loadBatches()] : [])]);
    const box = document.getElementById("stockAction");
    if (box && !box.innerHTML) box.innerHTML = keep.stockAction;
  },

  /** The issue would use safety stock: the store person may ask the manager, with a reason. */
  askOverride(line, qty, reference, info) {
    const note = document.getElementById("stockNote");
    if (!note) return;
    note.innerHTML = `Only ${this.esc(formatQty(info.available))} is free; ${this.esc(formatQty(info.safety_stock))} is safety stock.
      <div class="form-grid u-mt-2">
        <label class="field">Reason for using safety stock
          <input id="ovWhy" autocomplete="off">
        </label>
        <button type="button" class="btn btn-primary btn-sm" id="ovAsk">Ask to use safety stock</button>
      </div>`;
    document.getElementById("ovWhy").focus();
    document.getElementById("ovAsk").addEventListener("click", async () => {
      const button = document.getElementById("ovAsk");
      button.disabled = true;
      let res;
      try {
        res = await API.postJSON("/api/inventory/safety-overrides", {
          kind: "issue", item_code: line.item_code, location: line.location_code, qty, reference,
          reason: document.getElementById("ovWhy").value,
        });
      } catch {
        res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
      } finally {
        if (document.getElementById("ovAsk")) document.getElementById("ovAsk").disabled = false;
      }
      if (res.ok) UI.actionToast({ outcome: "Extra stock requested", detail: line.item_name,
        next: { message: "Waiting for approval", next_owner: res.data.approver_hint || "the manager" }, href: "#/inventory" });
      if (document.getElementById("ovAsk")) {
        const line2 = document.getElementById("stockNote");
        if (line2) line2.textContent = res.ok
          ? `Sent to ${res.data.approver_hint || "the manager"}.` : (OpsKit.errorText(res.data, "The request was not sent."));
      }
    });
  },

  /** Hold usable stock as quarantine or blocked, with a reason. */
  openHold(line, { box = document.getElementById("stockAction"), choices = [], onSaved, href = "#/inventory?tab=held" } = {}) {
    if (!box || (!line && !choices.length)) return;
    const title = line ? `Hold stock: ${line.item_name} at ${line.location_name || line.location_code}` : "Place hold";
    box.innerHTML = `
      <section class="card u-mb-4">
        <div class="card-head">
          <div>
            <h2 class="card-title">${this.esc(title)}</h2>
          </div>
          <div class="card-actions"><button type="button" class="btn btn-sm" id="holdCancel">Close</button></div>
        </div>
        <div class="card-body">
          <form class="form-grid" id="holdForm">
            ${choices.length ? `<label>Item and place<select id="holdPosition" required><option value="">Select stock</option>
              ${choices.map((row, index) => `<option value="${index}">${this.esc(row.item_name || row.item_code)} · ${this.esc(row.location_name || row.location_code)}</option>`).join("")}
            </select></label>` : ""}
            <label>Quantity<input id="holdQty" type="number" min="0" step="any" placeholder="How much" required></label>
            <label>Hold as<select id="holdQuality"><option value="quarantine">Quarantine</option><option value="blocked">Blocked</option></select></label>
            <label>Reason<input id="holdWhy" placeholder="Damage, expiry, a suspect batch" required></label>
          </form>
          ${UI.formActions({ primary: '<button type="submit" form="holdForm" class="btn btn-primary btn-sm" id="holdSave">Hold</button>' })}
          <div id="holdNote" class="note-line" role="status"></div>
        </div>
      </section>`;
    const field = (id) => box.querySelector("#" + id);
    (field("holdPosition") || field("holdQty")).focus();
    field("holdCancel").addEventListener("click", () => { box.innerHTML = ""; });
    field("holdForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const chosen = line || choices[field("holdPosition").value];
      if (!chosen) return;
      const button = field("holdSave");
      const cancel = field("holdCancel");
      button.disabled = cancel.disabled = true;
      let res;
      try {
        res = await API.postJSON("/api/inventory/holds", {
          item_code: chosen.item_code, location: chosen.location_code, qty: field("holdQty").value,
          quality: field("holdQuality").value, reason: field("holdWhy").value.trim(),
        });
      } catch {
        res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
      } finally {
        button.disabled = cancel.disabled = false;
      }
      if (!res.ok) {
        if (button.isConnected) field("holdNote").textContent = OpsKit.errorText(res.data, "The stock was not held.");
        return;
      }
      UI.actionToast({ outcome: "Stock held", detail: chosen.item_name,
        next: { message: "Quality team to review" }, href });
      if (!button.isConnected) return;
      if (onSaved) await onSaved();
      else {
        box.innerHTML = UI.callout("success", "Stock held.", `<p>${this.esc(chosen.item_name)} at ${this.esc(chosen.location_name || chosen.location_code)} is now held for quality.</p>`);
        await this.refresh();
      }
    });
  },

  mountQualityHolds(container, reload) {
    const heading = container.querySelector(".page-header");
    if (!heading) return;
    const actions = heading.querySelector(".page-actions") || heading.appendChild(document.createElement("div"));
    actions.classList.add("page-actions");
    actions.insertAdjacentHTML("beforeend", '<button type="button" class="btn btn-primary" data-place-quality-hold>Place hold</button>');
    heading.insertAdjacentHTML("afterend", '<div data-place-hold-form></div>');
    const button = actions.querySelector("[data-place-quality-hold]");
    const box = container.querySelector("[data-place-hold-form]");
    button.onclick = async () => {
      if (box.querySelector("form")) { box.querySelector("select").focus(); return; }
      button.disabled = true;
      try {
        const data = await API.getJSON("/api/inventory");
        if (!box.isConnected) return;
        const choices = (data.lines || []).filter((row) => UI.compareValues(row.on_hand ?? "0", "0", true) > 0)
          .sort((a, b) => (a.item_name || a.item_code).localeCompare(b.item_name || b.item_code));
        if (data.can_hold && choices.length) this.openHold(null, {
          box, choices, onSaved: reload, href: "#/quality-inspection/holds",
        });
        else box.innerHTML = UI.recordEmpty(data.can_hold ? "No usable stock to hold." : "Your role cannot place a hold.");
      } catch (error) {
        if (box.isConnected) box.innerHTML = error.status === 403 ? UI.noAccess({ what: "stock", error }) :
          UI.errorState({ title: "Stock could not load", compact: true });
      } finally {
        button.disabled = false;
      }
    };
  },

  // ---------------------------------------------------------------- batches (A10)

  async loadBatches() {
    const box = document.getElementById("invBatches");
    if (!box) return;
    try {
      const data = await API.getJSON("/api/inventory/batches");
      // Quarantined lots have no usable balance but still need their COA to be attached and verified.
      this.batches = (data.batches || []).filter((lot) => lot.status === "quarantine" || Number(lot.on_hand) > 0);
    } catch (error) {
      this.batches = [];
      this.batchesFailed = true;
      box.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "the batches", error })
        : UI.errorState({ title: "The batches could not load", text: (error && error.detail) || "Reload the page to try again." });
      return;
    }
    this.batchesFailed = false;
    this.batchesCard();
    this.tabCounts();
  },

  batchesCard() {
    const box = document.getElementById("invBatches");
    if (!box) return;
    const rows = (this.batches || []).filter((b) => !this.filter.location || b.location_code === this.filter.location);
    // FEFO from the API's dates: earliest expiry first, then its receipt order and lot id. No quantity is worked out.
    rows.sort((a, b) =>
      String(a.expiry_date || "9999-12-31").localeCompare(String(b.expiry_date || "9999-12-31")) ||
      String(a.created_at || "").localeCompare(String(b.created_at || "")) ||
      Number(a.lot_id || 0) - Number(b.lot_id || 0));
    this.batchRows = rows;
    if (this.batchesFailed) return;
    if (this.batchId) {
      const lot = this.batches.find((row) => String(row.lot_id) === this.batchId);
      this.batchPage(box, lot);
      return;
    }
    const canCertify = Auth.can("grn.inspect");
    box.innerHTML = UI.dataTable({
      label: "Batches", open: true, worklist: true, empty: this.filter.location ? "No batches at this place" : "No batches",
      columns: [
        { key: "batch_no", label: "Batch", type: "doc" }, { key: "item_name", label: "Item" },
        { key: "place", label: "Place", type: "person" }, { key: "expiry_date", label: "Expires", type: "date" },
        { key: "on_hand", label: "Usable", type: "qty" }, { key: "status", label: "Status", type: "status" },
        { key: "certificate", label: "Certificate", width: 108 }, UI.nextStepColumn(),
      ],
      rows: rows.map((lot, index) => ({
        key: index, values: { ...lot, place: lot.location_name || this.places[lot.location_code] || lot.location_code },
        cells: {
          batch_no: UI.recordButton(lot.batch_no),
          item_name: UI.tableText(lot.item_name, "", `${lot.item_name || ""} ${lot.item_code || ""}`.trim()),
          place: UI.tableText(lot.location_name || this.places[lot.location_code] || "—"),
          expiry_date: lot.expiry_date || "—", on_hand: this.qty(lot.on_hand, lot.uom),
          status: this.batchStatus(lot),
          certificate: UI.tableText(lot.certificate_verified_at ? "Verified" : lot.certificate_document_id || lot.certificate_no ? "Not verified" : "None on file"),
          actions: this.batchStep(lot, index, canCertify),
        },
      })),
    });
    UI.bindTable(box, { onOpen: (key, opener) => {
      const lot = rows[Number(key)];
      const panel = UI.openPreview(document.getElementById("invBatchPreview"), {
        id: "stock-batch-preview", ...this.batchRecord(lot), href: this.batchHref(lot),
        body: '<div data-batch-form></div>', footer: this.batchActions(lot),
      }, { opener });
      this.wireBatchActions(panel, lot);
    } });
    box.querySelectorAll("[data-coa]").forEach((button) => {
      button.addEventListener("click", () => {
        const lot = this.batchRows[Number(button.dataset.i)];
        if (lot) this.openCoaForm(lot, button.dataset.coa, button);
      });
    });
  },

  /** Quality in words; an expiry flag (a person must act) replaces it, with the quality on hover. */
  batchStatus(lot) {
    const quality = this.batchQuality(lot.status);
    const [flag, tone] = this.expiryFlag(lot);
    return flag ? OpsKit.status(flag, { act: true, tone, reason: quality }) : OpsKit.status(quality);
  },

  /** The one button of a batch row: attach or verify the certificate for the person who inspects goods, else View. */
  batchStep(lot, index, canCertify) {
    if (canCertify && !lot.source_lot_id && !lot.certificate_verified_at) {
      const waiting = lot.certificate_document_id;
      return UI.nextStep(waiting ? "Verify" : "Attach", { data: { coa: waiting ? "verify" : "attach", i: index } });
    }
    return UI.nextStep("View", { data: { rowOpen: "" } });
  },

  async downloadCertificate(id) {
    try {
      const response = await Auth.fetch("/api/files/" + encodeURIComponent(id));
      if (!response.ok) throw new Error("Download failed");
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = response.headers.get("Content-Disposition")?.match(/filename="([^"]+)"/)?.[1] || "certificate";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    } catch { UI.toast("The certificate could not be downloaded.", "error"); }
  },

  batchRecord(lot) {
    const quality = lot.status === "quarantine" ? "waiting" : lot.status === "released" ? "done" : "info";
    const receipt = lot.gr_no ? UI.documentNumber(lot.gr_no, {
      href: Auth.can("grn.create", "po.create", "grn.inspect") ? "#/receiving/" + encodeURIComponent(lot.gr_no) : "",
    }) : "—";
    return {
      title: lot.item_name || "Stock batch", number: lot.batch_no,
      status: UI.statusChip(this.batchQuality(lot.status), quality) + this.expiryPill(lot),
      owner: lot.status === "quarantine" ? "Quality team" : "Store team",
      nextStep: lot.status === "quarantine" ? "Review quality" : lot.certificate_document_id && !lot.certificate_verified_at ? "Verify certificate" : "",
      facets: [["Place", this.place(lot.location_code, lot.location_name)], ["Expiry", lot.expiry_date ? UI.listDate(lot.expiry_date) : "—"]],
      items: UI.facts([["Usable", this.qty(lot.on_hand, lot.uom)], ["Made on", lot.mfg_date ? UI.listDate(lot.mfg_date) : "—"],
        ["Receipt", receipt], ["Transfer", this.esc(lot.transfer_reference || "—")],
        ...(lot.source_location && lot.source_lot_id
          ? [["Transfer source", this.esc(`From ${lot.source_location} · lot ${lot.source_lot_id}`)]] : []),
        ["Certificate", this.esc(lot.certificate_no || (lot.certificate_document_id ? "On file" : "None on file"))],
        ["Certificate status", lot.certificate_verified_at ? "Verified" : lot.certificate_document_id ? "Waiting for verification" : "—"]]),
      activity: this.batchEvents(lot).map((event) => ({ title: event.what, date: event.at })),
    };
  },

  batchActions(lot) {
    const mayCertify = Auth.can("grn.inspect") && !lot.source_lot_id;
    return (mayCertify ? '<button type="button" class="btn btn-primary" data-batch-coa="attach">Attach certificate</button>' : "") +
      (mayCertify && lot.certificate_document_id && !lot.certificate_verified_at
        ? '<button type="button" class="btn" data-batch-coa="verify">Verify certificate</button>' : "") +
      (lot.certificate_document_id ? `<button type="button" class="btn" data-batch-download>Download certificate</button>` : "");
  },

  wireBatchActions(root, lot) {
    root.querySelectorAll("[data-batch-coa]").forEach((button) => {
      button.onclick = () => this.openCoaForm(lot, button.dataset.batchCoa, button, root.querySelector("[data-batch-form]"));
    });
    root.querySelector("[data-batch-download]")?.addEventListener("click", () => this.downloadCertificate(lot.certificate_document_id));
  },

  /** Batch history from the batch's own dates (no timeline endpoint yet); switch here when one exists. */
  batchEvents(lot) {
    return [
      ...(lot.created_at ? [{ at: lot.created_at, who: "—", what: "Batch recorded" + (lot.gr_no ? " · " + lot.gr_no : "") }] : []),
      ...(lot.certificate_verified_at ? [{ at: lot.certificate_verified_at, who: "—", what: "Certificate verified" }] : []),
    ].sort((a, b) => String(a.at || "").localeCompare(String(b.at || "")));
  },

  /** The person's next step on the batch is the primary button; the other certificate actions go under More. */
  batchButtons(lot) {
    const mayCertify = Auth.can("grn.inspect") && !lot.source_lot_id;
    const waiting = lot.certificate_document_id && !lot.certificate_verified_at;
    const attach = mayCertify ? `<button type="button" class="btn${waiting ? "" : " btn-primary"}" data-batch-coa="attach">Attach certificate</button>` : "";
    const verify = mayCertify && waiting ? '<button type="button" class="btn btn-primary" data-batch-coa="verify">Verify certificate</button>' : "";
    const download = lot.certificate_document_id ? '<button type="button" class="btn" data-batch-download>Download certificate</button>' : "";
    return waiting && verify ? { primary: verify, more: [attach, download].filter(Boolean) }
      : { primary: attach, more: [download].filter(Boolean) };
  },

  batchPage(box, lot) {
    const back = UI.backLink("#/inventory?tab=batches", "Batches");
    if (!lot) {
      box.innerHTML = back + UI.recordEmpty("Batch unavailable.");
      return;
    }
    const record = this.batchRecord(lot);
    const { primary, more } = this.batchButtons(lot);
    const [flag, tone] = this.expiryFlag(lot);
    const quality = lot.status === "quarantine" ? "waiting" : lot.status === "released" ? "approved" : "received";
    // the header: the soft Next step button for the one action, the others as rows of More with an icon
    const asMore = (html) => html.replace('class="btn"', 'class="btn btn-sm"').replace('class="btn btn-primary"', 'class="btn btn-sm"');
    OpsKit.loadStyles();
    box.classList?.add("ops-record");
    box.innerHTML = back + UI.recordHeader({
      number: lot.batch_no, title: lot.item_name || "Stock batch",
      status: flag ? OpsKit.headerStatus(flag, tone, this.batchQuality(lot.status)) : OpsKit.headerStatus(this.batchQuality(lot.status), quality),
      facts: record.facets.concat([["Usable", this.qty(lot.on_hand, lot.uom)], ["Receipt", lot.gr_no ? UI.documentNumber(lot.gr_no) : ""]]),
      primary: primary.replace(/class="btn( btn-primary)?"/, 'class="btn btn-sm btn-next"'), more: more.map(asMore),
    }) + UI.tabs("batchRecord", [
      { key: "details", label: "Details", html: `${UI.card({ body: record.items })}<div data-batch-form></div>` },
      { key: "history", label: "History", html: DocTimeline.table(this.batchEvents(lot), "No activity recorded.", lot.batch_no) },
    ], "details");
    this.wireBatchActions(box, lot);
  },

  batchQuality(status) {
    return { received: "Received", quarantine: "To inspect", released: "Released" }[status] || UI.sentenceCase(String(status || "").replace(/_/g, " "));
  },

  /** Expiry marker: the API's state when it has one, else its date against today. No decision uses this marker. */
  expiryFlag(lot) {
    const state = String(lot.expiry_state || lot.expiry_status || lot.expiry_flag || "")
      .toLowerCase().replace(/_/g, " ").trim();
    if (state === "expired" || state === "blocked") return ["Expired", "blocked"];
    if (["near expiry", "expiring soon", "near", "warning", "expiring"].includes(state)) return ["Near expiry", "waiting"];
    if (state) return ["", ""]; // an expiry state this screen does not know: do not invent a verdict
    const day = String(lot.expiry_date || "");
    if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return ["", ""];
    if (day < businessToday()) return ["Expired", "blocked"];
    if (day <= businessDate(this.NEAR_EXPIRY_DAYS)) return ["Near expiry", "waiting"];
    return ["", ""];
  },

  expiryPill(lot) {
    const [text, tone] = this.expiryFlag(lot);
    return text ? UI.pill(text, tone, { dot: false }) : "";
  },

  /** One form at a time, opened from a lot's row: upload then link, or verify a certificate already on file. */
  openCoaForm(lot, kind, button, host) {
    const previous = document.getElementById("coaFormRow");
    if (previous) previous.remove();
    const row = button.closest("tr");
    if (!row && !host) return;
    const attach = kind === "attach";
    const cols = row?.closest("table")?.querySelectorAll("thead th").length || 1;
    const form = document.createElement(row ? "tr" : "div");
    form.id = "coaFormRow";
    const content = `<div class="callout callout-info u-mt-2 u-mb-2">
        <i class="ti ti-file-certificate" aria-hidden="true"></i>
        <div>
          <div class="card-title">${attach ? "Attach a certificate of analysis" : "Verify the certificate"}: ${this.esc(lot.batch_no)}</div>
          ${attach ? `<form class="form-grid" id="coaForm">
            <label class="field">Certificate file (required)<input type="file" id="coaFile" accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff" required></label>
            <label class="field">Certificate number<input id="coaNumber" autocomplete="off" placeholder="For example COA-9"></label>
          </form>` : ""}
          ${UI.formActions({ primary: attach ? '<button type="submit" form="coaForm" class="btn btn-primary btn-sm" id="coaSave">Attach certificate</button>' :
            '<button type="button" class="btn btn-primary btn-sm" id="coaVerify">Verify certificate</button>',
            secondary: '<button type="button" class="btn btn-sm" id="coaCancel">Cancel</button>' })}
          <div id="coaNote" class="field-error u-mt-2" role="status"></div>
        </div>
      </div>`;
    form.innerHTML = row ? `<td colspan="${cols}">${content}</td>` : content;
    if (row) row.after(form);
    else host.replaceChildren(form);
    form.querySelector("#coaCancel").addEventListener("click", () => form.remove());
    if (attach) {
      form.querySelector("#coaFile").focus();
      form.querySelector("#coaForm").addEventListener("submit", (e) => {
        e.preventDefault();
        this.attachCoa(lot, form);
      });
    } else {
      form.querySelector("#coaVerify").addEventListener("click", () => this.verifyCoa(lot, form));
    }
  },

  async attachCoa(lot, form) {
    const note = form.querySelector("#coaNote");
    const input = form.querySelector("#coaFile");
    const file = input.files[0];
    if (!file) { note.textContent = "Choose the certificate file."; return; }
    const save = form.querySelector("#coaSave");
    const data = new FormData();
    data.append("file", file);
    const done = UI.uploadProgress([file], { inputs: [input], buttons: [save] });
    let res;
    try {
      const uploaded = await API.postForm("/api/files?doc_type=lot_certificate", data);
      res = uploaded.ok ? await API.postJSON(`/api/inventory/batches/${encodeURIComponent(lot.lot_id)}/certificate`, {
        document_id: uploaded.data.id,
        number: form.querySelector("#coaNumber").value,
      }) : uploaded;
    } catch {
      res = { ok: false, data: { detail: "Could not reach the server. Try again." } };
    } finally {
      done();
    }
    if (!res.ok) {
      note.textContent = OpsKit.errorText(res.data, "The certificate was not attached.");
      this.certificateResult(lot, "Certificate could not be attached", note.textContent, "danger");
      UI.toast(file.name + " · " + note.textContent, "error", this.batchHref(lot));
      return;
    }
    UI.actionToast({ outcome: "Certificate attached", detail: lot.batch_no,
      next: { message: "Quality to verify" }, href: this.batchHref(lot) });
    this.certificateResult(lot, "Certificate attached", "Quality to verify");
    form.closest("dialog")?.querySelector("[data-close-panel]").click();
    await this.refresh();
  },

  batchHref(lot) {
    return "#/inventory?tab=batches&batch=" + encodeURIComponent(lot.lot_id);
  },

  certificateResult(lot, title, message = "", tone = "success") {
    const host = document.getElementById("invRestockResult");
    if (!host || host.getAttribute("aria-busy") === "true") return;
    host.innerHTML = UI.callout(tone, title, `<a href="${this.batchHref(lot)}">Batch ${this.esc(lot.batch_no)}</a>${message ? " · " + this.esc(message) : ""}`);
  },

  async verifyCoa(lot, form) {
    const button = form.querySelector("#coaVerify");
    button.disabled = true;
    let res;
    try {
      res = await API.postJSON(`/api/inventory/batches/${encodeURIComponent(lot.lot_id)}/certificate/verify`, {});
    } catch {
      res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
    } finally {
      if (document.getElementById("coaFormRow")) button.disabled = false;
    }
    if (!res.ok) {
      form.querySelector("#coaNote").textContent = OpsKit.errorText(res.data, "The certificate was not verified.");
      return;
    }
    UI.actionToast({ outcome: "Certificate verified", detail: lot.batch_no,
      next: { message: "Verification recorded on the batch" }, href: this.batchHref(lot) });
    this.certificateResult(lot, "Certificate verified");
    form.closest("dialog")?.querySelector("[data-close-panel]").click();
    await this.refresh();
  },

};

document.addEventListener("DOMContentLoaded", () => {
  const view = Router.routes.returns;
  Router.register("returns", {
    async render(container, params) {
      const turn = Router.turn;
      await view.render(container, params);
      if (Router.turn === turn && Router.context?.menu?.key === "quality-inspection" && Router.context?.tab?.key === "holds" &&
          !params.id && !params.hold && Auth.can("stock.quality")) {
        InventoryView.mountQualityHolds(container, () => this.render(container, params));
      }
    },
  });
}, { once: true });
