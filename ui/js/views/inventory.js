/**
 * Stock: what is on the shelf at each place against its reorder level, the batches the store holds (where the company
 * keeps stock by batch), the stock held for quality, and what is ready to reorder. One page, four tabs: Stock, To
 * reorder, Held and quarantine, Batches. A form opens from a row's action, never all at once.
 *
 * Shared kit: .page-header/.page-actions, .kpi, .card, .filter-bar, .table-wrap > table.data-table, .pill, .doc-no,
 * UI.kpi/UI.pill/UI.why/UI.tabs/UI.emptyState/UI.loadingState/UI.errorState/UI.callout.
 * Every quantity comes from /api/inventory, /api/inventory/batches or /api/inventory/holds, or from the issue, count,
 * hold, decide and safety-override calls. The screen never works a quantity out: a batch column appears only because
 * /api/inventory/batches sent that batch, and the reorder suggestion shows the rule's own inputs, not a guess.
 * A certificate is uploaded with /api/files and linked or verified by /api/inventory/batches; the uploader never
 * verifies it, and only someone who can inspect goods sees those actions.
 */
const InventoryView = {
  // worst first, so the page opens on what needs attention
  ORDER: ["negative", "stockout", "below_safety", "reorder", "covered", "over_max", "ok", "not_planned"],
  LABELS: {
    negative: "Negative stock",
    stockout: "Stockout",
    below_safety: "Below safety",
    reorder: "Reorder",
    covered: "On order",
    over_max: "Over max",
    ok: "OK",
    not_planned: "Not planned",
  },
  TONE: {
    negative: "blocked",
    stockout: "blocked",
    below_safety: "blocked",
    reorder: "waiting",
    covered: "waiting",
    over_max: "waiting",
    ok: "done",
    not_planned: "draft",
  },
  // the statuses that need a person to look at the item: a covered line waits for supply, not for a decision
  REORDER_STATUSES: ["negative", "stockout", "below_safety", "reorder", "covered"],
  POLICY: { minmax: "Min/max", rop: "Reorder point", none: "No reorder policy" },
  // The batches read sends dates, not an expiry state or a warning window. This only marks a row for a person; no
  // decision reads it. An API-supplied expiry state takes precedence when one is present.
  NEAR_EXPIRY_DAYS: 30,

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  /** A stored quantity is shown exactly as the API sent it; "—" means the API sent none. */
  qty(value, uom = "") {
    return `${this.esc(formatQty(value))}${uom ? ` <span class="cell-muted">${this.esc(uom)}</span>` : ""}`;
  },

  /** A place as people read it: its name first, the code under it (the batches and holds reads send only the code). */
  place(code, name) {
    const known = name || (this.places || {})[code];
    return known
      ? `${this.esc(known)}<div class="cell-muted"><span class="doc-no">${this.esc(code)}</span></div>`
      : `<span class="doc-no">${this.esc(code)}</span>`;
  },

  async render(container) {
    this.filter = { location: "", status: "" };
    this.lines = [];
    this.batches = [];
    this.holds = [];
    this.places = {};
    this.transferLocations = [];
    const mayCheck = typeof Auth !== "undefined" && Auth.can("material.manage");
    // held stock and batches need stock.view: a role without it is not shown tabs that would refuse it
    this.mayRead = typeof Auth !== "undefined" && Auth.can("stock.view");
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Stock <span id="invHeadStatus" class="cell-muted u-text-sm"></span></h1>
          <p>What is on the shelf at each place, what is ready to reorder, the batches it came in, and the stock held for quality.</p>
        </div>
        <div class="page-actions">
          ${this.mayRead ? `<a class="btn btn-sm" href="#/shortages"><i class="ti ti-alert-circle" aria-hidden="true"></i>Shortages</a>` : ""}
          ${mayCheck ? `<a class="btn btn-sm" href="#/store-check"><i class="ti ti-clipboard-check" aria-hidden="true"></i>Store checks</a>` : ""}
          <button type="button" class="btn btn-primary btn-sm" id="invReview"><i class="ti ti-list-check" aria-hidden="true"></i>Check what to reorder</button>
        </div>
      </div>
      <div id="invStats"></div>
      ${UI.tabs("invTabs", [
        { key: "stock", label: "Stock", html: this.stockTabHtml() },
        { key: "reorder", label: "To reorder", html: `<div id="invReorder">${UI.loadingState(3, "Loading what is at its reorder point…")}</div>` },
        ...(this.mayRead ? [
          { key: "held", label: "Held and quarantine", html: `<div id="invHolds">${UI.loadingState(3, "Loading the held stock…")}</div>` },
          { key: "batches", label: "Batches", html: `<div id="invBatches">${UI.loadingState(3, "Loading the batches…")}</div>` },
        ] : []),
      ], "stock")}`;

    const loc = document.getElementById("invLocation");
    if (loc) loc.addEventListener("change", () => { this.filter.location = loc.value; this.load(); this.batchesCard(); });
    const status = document.getElementById("invStatus");
    if (status) status.addEventListener("change", () => { this.filter.status = status.value; this.stockTable(); });
    const review = document.getElementById("invReview");
    if (review) review.addEventListener("click", () => UI.showTab("invTabs", "reorder"));

    await Promise.all([this.load(), ...(this.mayRead ? [this.loadBatches(), this.loadHolds()] : [])]);
  },

  stockTabHtml() {
    return `
      <div id="stockAction"></div>
      <div class="card">
        <div class="card-head">
          <div>
            <h2 class="card-title">Stock by place</h2>
            <p class="card-sub" id="invSummary">Loading the stock…</p>
          </div>
        </div>
        <div class="card-body">
          <div class="filter-bar" role="group" aria-label="Filter the stock">
            <label class="field"><span class="sr-only"><span data-label="location">${UI.label("location", "Place")}</span></span>
              <select id="invLocation" aria-label="Place"><option value="">All places</option></select>
            </label>
            <label class="field"><span class="sr-only">Status</span>
              <select id="invStatus" aria-label="Status"><option value="">All statuses</option></select>
            </label>
          </div>
          <div class="table-wrap" id="tableWrap">${UI.loadingState(5, "Loading the stock…")}</div>
        </div>
      </div>`;
  },

  /** GET /api/inventory is the one source of the main table and the reorder tab. */
  async load() {
    let data;
    try {
      const qs = new URLSearchParams();
      if (this.filter.location) qs.set("location", this.filter.location);
      data = await API.getJSON(`/api/inventory${qs.toString() ? `?${qs}` : ""}`);
    } catch (error) {
      const refused = error && error.status === 403;
      const shown = () => (refused ? UI.noAccess({ what: "stock", error }) : UI.errorState({ title: "The stock could not load", text: (error && error.detail) || "Reload the page to try again." }));
      const gone = document.getElementById("tableWrap");
      if (gone) gone.innerHTML = shown();
      const summary = document.getElementById("invSummary");
      if (summary) summary.textContent = refused ? "Your role cannot read stock." : "The stock could not load.";
      const reorder = document.getElementById("invReorder");
      if (reorder) reorder.innerHTML = shown();
      return;
    }
    if (!document.getElementById("tableWrap")) return; // the person has already gone to another page
    this.canIssue = !!data.can_issue;
    this.canAdjust = !!data.can_adjust;
    this.canHold = !!data.can_hold;
    this.transferLocations = data.transfer_locations || [];
    this.allLines = data.lines || [];
    this.summary = data.summary || { total: 0, by_status: {} };
    this.fillControls(data);
    this.stockTable();
    this.reorderPanel();
    this.tabCounts();
  },

  fillControls(data) {
    const stats = document.getElementById("invStats");
    if (stats) {
      const by = data.summary.by_status || {};
      const attention = ["negative", "stockout", "below_safety", "reorder"].reduce((n, k) => n + (by[k] || 0), 0);
      // the point first, in one line: a row of four cards would push the list off a phone's first screen
      const parts = [];
      if (by.stockout) parts.push(plural(by.stockout, "stockout"));
      if (by.negative) parts.push(`${plural(by.negative, "line")} with negative books`);
      if (by.below_safety) parts.push(`${by.below_safety} below safety stock`);
      if (by.reorder) parts.push(`${by.reorder} at the reorder point`);
      stats.innerHTML = attention
        ? `<p class="u-strong u-mb-3" role="status">${plural(attention, "stock line")} ${attention === 1 ? "needs" : "need"} attention${parts.length ? `: ${parts.join(", ")}` : ""}.</p>`
        : `<p class="u-strong u-mb-3 u-success" role="status">Nothing needs attention: every stock line is covered.</p>`;
    }
    const head = document.getElementById("invHeadStatus");
    if (head) head.textContent = `· ${plural(data.summary.total, "stock line")} on record`;
    const loc = document.getElementById("invLocation");
    (data.locations || []).forEach((l) => { this.places[l.code] = l.name; });
    if (loc && loc.options.length === 1) {
      (data.locations || []).forEach((l) => loc.add(new Option(`${l.name} (${l.code})`, l.code)));
      loc.value = this.filter.location;
    }
    const status = document.getElementById("invStatus");
    if (status && status.options.length === 1) {
      this.ORDER.forEach((s) => status.add(new Option(this.LABELS[s], s)));
    }
  },

  /** A count on a tab says how much work sits behind it; the hot one is what needs a decision now. */
  tabCounts() {
    this.setTabCount("reorder", (this.allLines || []).filter((l) => this.REORDER_STATUSES.includes(l.status)).length, true);
    this.setTabCount("held", (this.holds || []).length);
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

  /** The shelf at each place, worst first. The row buttons open one form at a time above this table. */
  stockTable() {
    const wrap = document.getElementById("tableWrap");
    if (!wrap) return;
    const summary = document.getElementById("invSummary");
    if (summary) {
      summary.textContent = this.summary.total
        ? `${plural(this.summary.total, "stock line")}${this.canAct() ? "" : ". Only the store issues, transfers, counts or holds stock"}. Worst first: a stockout, then below safety, then reorder.`
        : "No stock on record yet.";
    }
    const lines = (this.allLines || [])
      .filter((l) => !this.filter.status || l.status === this.filter.status)
      .sort((a, b) => this.ORDER.indexOf(a.status) - this.ORDER.indexOf(b.status) || a.item_code.localeCompare(b.item_code));
    this.lines = lines;
    if (!this.summary.total) {
      wrap.innerHTML = UI.emptyState({
        title: "No stock on record yet",
        text: "Import the master data and the stock history first.",
        icon: "ti-packages",
      });
      return;
    }
    if (!lines.length) {
      wrap.innerHTML = UI.emptyState({ title: "No stock matches this filter", text: "Choose another place or status.", icon: "ti-filter" });
      return;
    }
    const acts = this.canAct();
    wrap.innerHTML = `
      <table class="data-table">
        <thead><tr>
          <th scope="col">Item</th>
          <th scope="col">Place</th>
          <th scope="col" class="num">On hand</th>
          <th scope="col" class="num">Reorder at</th>
          <th scope="col" class="num">Max</th>
          <th scope="col">Status</th>
          <th scope="col" class="u-right"><span class="sr-only">Actions</span></th>
        </tr></thead>
        <tbody>
          ${lines.map((l, i) => `
            <tr>
              <td>${this.esc(l.item_name)}<div class="cell-muted"><span class="doc-no">${this.esc(l.item_code)}</span> · ${this.esc(l.category)}</div></td>
              <td>${this.place(l.location_code, l.location_name)}</td>
              <td class="num">${this.qty(l.on_hand, l.uom)}${this.held(l)}</td>
              <td class="num">${this.esc(formatQty(l.reorder_point))}</td>
              <td class="num">${this.esc(formatQty(l.max_qty))}</td>
              <td>${UI.pill(this.LABELS[l.status] || l.status, this.TONE[l.status] || "draft", { dot: false })}</td>
              ${acts ? `<td class="u-right u-nowrap">${this.rowActions(l, i)}</td>` : `<td class="u-right"></td>`}
            </tr>`).join("")}
        </tbody>
      </table>
      ${(this.allLines || []).length === 500 ? `<div class="card-foot cell-muted">Showing the first 500. Use the search or a view to narrow it.</div>` : ""}`;
    wrap.querySelectorAll("[data-row-actions]").forEach((b) => {
      b.addEventListener("click", () => this.toggleRowActions(b, wrap));
    });
  },

  /** Whether this person may do anything to a stock row. */
  canAct() {
    return !!(this.canIssue || this.canAdjust || this.canHold || (this.transferLocations || []).length > 1);
  },

  /** The row's one quiet button opens its choices (issue, transfer, count, hold) in a line under it. */
  toggleRowActions(button, wrap) {
    const row = button.closest("tr");
    const open = row.nextElementSibling && row.nextElementSibling.classList.contains("row-actions-row");
    wrap.querySelectorAll(".row-actions-row").forEach((r) => r.remove());
    wrap.querySelectorAll("[data-row-actions]").forEach((b) => b.setAttribute("aria-expanded", "false"));
    if (open) return;
    const line = this.lines[Number(button.dataset.i)];
    const cols = row.children.length;
    const choices = this.rowChoices(line).map(([kind, label, title]) =>
      `<button type="button" class="btn btn-sm" data-stock="${kind}" title="${title}">${label}</button>`).join(" ");
    row.insertAdjacentHTML("afterend", `<tr class="row-actions-row"><td colspan="${cols}"><div class="u-row">${choices}</div></td></tr>`);
    button.setAttribute("aria-expanded", "true");
    row.nextElementSibling.querySelectorAll("[data-stock]").forEach((b) => {
      b.addEventListener("click", () => {
        if (b.dataset.stock === "transfer") this.openTransfer(line);
        else if (b.dataset.stock === "hold") this.openHold(line);
        else this.openAction(b.dataset.stock, line);
      });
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

  /** One quiet button per row, so forty rows do not read as a hundred and sixty calls to action. */
  rowActions(l, i) {
    return `<button type="button" class="btn btn-sm btn-ghost" data-row-actions data-i="${i}" aria-expanded="false" title="Issue, transfer, count or hold ${this.esc(l.item_name || l.item_code)}">Actions</button>`;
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

  /** The suggestion is the rule's own verdict and inputs, never a number this screen works out. */
  reorderPanel() {
    const box = document.getElementById("invReorder");
    if (!box) return;
    const rows = (this.allLines || [])
      .filter((l) => this.REORDER_STATUSES.includes(l.status))
      .sort((a, b) => this.ORDER.indexOf(a.status) - this.ORDER.indexOf(b.status) || a.item_code.localeCompare(b.item_code));
    if (!rows.length) {
      box.innerHTML = UI.emptyState({
        title: "Nothing to reorder",
        text: "Stock at or below its reorder point, with what is already on order, appears here.",
        icon: "ti-package",
      });
      return;
    }
    box.innerHTML = `
      <section class="card">
        <div class="card-head"><div>
          <h2 class="card-title">Stock to reorder</h2>
          <p class="card-sub">${plural(rows.length, "stock line")} at or below the reorder point, or covered by supply already on order. The status comes from the stock rule; open “Why?” to see the figures and the policy it used.</p>
        </div></div>
        <div class="card-body"><div class="table-wrap">
          <table class="data-table">
            <thead><tr>
              <th scope="col">Item</th>
              <th scope="col">Place</th>
              <th scope="col">Status</th>
              <th scope="col" class="num">On hand</th>
              <th scope="col" class="num">On order</th>
              <th scope="col" class="num">Reorder at</th>
              <th scope="col" class="num">Max</th>
              <th scope="col">What the rule says</th>
              <th scope="col">Why</th>
            </tr></thead>
            <tbody>${rows.map((l) => `
              <tr>
                <td>${this.esc(l.item_name)}<div class="cell-muted"><span class="doc-no">${this.esc(l.item_code)}</span> · ${this.esc(l.category)}</div></td>
                <td>${this.place(l.location_code, l.location_name)}</td>
                <td>${UI.pill(this.LABELS[l.status] || l.status, this.TONE[l.status] || "draft", { dot: false })}</td>
                <td class="num">${this.qty(l.on_hand, l.uom)}${this.held(l)}</td>
                <td class="num">${this.esc(formatQty(l.on_order))}</td>
                <td class="num">${this.esc(formatQty(l.reorder_point))}</td>
                <td class="num">${this.esc(formatQty(l.max_qty))}</td>
                <td>${this.esc(this.reorderWords(l))}</td>
                <td>${this.reorderWhy(l)}</td>
              </tr>`).join("")}</tbody>
          </table>
        </div></div>
      </section>`;
  },

  /** Words only: a target the policy itself carries, or the fact that no target was set. Nothing is calculated here. */
  reorderWords(l) {
    if (l.status === "covered") return "Supply is already on order; wait for it before raising another request.";
    if (l.policy === "minmax" && l.max_qty !== null && l.max_qty !== undefined) {
      return `Min/max at this place: fill up to ${formatQty(l.max_qty)} ${l.uom || ""}.`.trim();
    }
    if (l.policy === "rop") return "Reorder-point policy: order the standard lot for this item.";
    if (l.policy === "none" || !l.policy) return "No reorder policy at this place: a person decides what to buy.";
    return "The item's reorder policy decides what to buy.";
  },

  /** UI.why carries the rule and the inputs the server used. There is no confidence figure on a calculated status. */
  reorderWhy(l) {
    const rows = [
      ["Policy at this place", this.POLICY[l.policy] || l.policy || "not set"],
      ["On hand", `${formatQty(l.on_hand)} ${l.uom || ""}`.trim()],
    ];
    if (l.reserved && String(l.reserved) !== "0") rows.push(["Set aside for production", formatQty(l.reserved)]);
    rows.push(["On order", formatQty(l.on_order)]);
    rows.push(["Free to use", `${formatQty(l.available)} ${l.uom || ""}`.trim()]);
    if (l.safety_stock !== null && l.safety_stock !== undefined) rows.push(["Safety stock", formatQty(l.safety_stock)]);
    if (l.reorder_point !== null && l.reorder_point !== undefined) rows.push(["Reorder point", formatQty(l.reorder_point)]);
    if (l.max_qty !== null && l.max_qty !== undefined) rows.push(["Maximum", formatQty(l.max_qty)]);
    return UI.why({
      title: `${l.item_name} at ${l.location_name || l.location_code}`,
      rule: `Stock status rule · ${this.reorderWords(l)}`,
      rows,
      note: "The stock rule works out the status from these figures. This screen shows what the API sent; it does not work out a quantity.",
    });
  },

  openTransfer(line) {
    const box = document.getElementById("stockAction");
    const destinations = this.transferLocations.filter((place) => place !== line.location_code);
    box.innerHTML = `
      <section class="card u-mb-4">
        <div class="card-head">
          <div>
            <h2 class="card-title">Transfer stock: ${this.esc(line.item_name)}</h2>
            <p class="card-sub">From ${this.esc(line.location_name)} (${this.esc(line.location_code)}). Posting updates both locations immediately. If tracked by batch, the earliest eligible expiry is used first.</p>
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
            <label>Quantity (${this.esc(line.uom || "stock units")})
              <input name="qty" type="number" min="0.0001" step="0.0001" required>
            </label>
            <div class="form-actions"><button type="submit" class="btn btn-primary btn-sm">Post transfer</button></div>
          </form>
          <div class="note-line" role="status"></div>
        </div>
      </section>`;
    const form = box.querySelector("#transferForm");
    form.querySelector("select").focus();
    box.querySelector("#transferCancel").addEventListener("click", () => { box.innerHTML = ""; });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const { destination, qty } = Object.fromEntries(new FormData(form));
      const save = form.querySelector("button[type='submit']");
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
        note.textContent = result.data.detail || "The transfer could not be posted.";
        save.disabled = false;
        return;
      }
      const done = result.data;
      const batches = done.lines.filter((pick) => pick.batch_no).map((pick) =>
        `<li>${this.esc(pick.batch_no)}: ${this.qty(pick.qty, line.uom)}${pick.expiry_date ? ` · expires ${this.esc(formatDate(pick.expiry_date))}` : ""}${pick.certificate_no ? ` · COA ${this.esc(pick.certificate_no)}` : ""}</li>`).join("");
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
            <h2 class="card-title">${issue ? "Issue stock" : "Correct the books after a count"}: ${this.esc(line.item_name)} at ${this.esc(line.location_name || line.location_code)}</h2>
            <p class="card-sub">The books say ${this.qty(line.on_hand, line.uom)}.${issue ? " You cannot issue more than that." : " Enter what you counted on the shelf; the difference is worked out for you."}</p>
          </div>
          <div class="card-actions"><button type="button" class="btn btn-sm" id="stockCancel">Close</button></div>
        </div>
        <div class="card-body">
          <form class="form-grid" id="stockForm">
            <label>${issue ? "Quantity to issue" : "Quantity counted"}
              <input id="stockQty" type="number" min="0" step="any" placeholder="For example 10">
            </label>
            <label>${issue ? "Issued to" : "Why they differ"}
              <input id="stockWhy" placeholder="${issue ? "Department, machine or job (required)" : "Reason (required)"}">
            </label>
            <div class="form-actions">
              <button type="submit" class="btn btn-primary btn-sm" id="stockSave">${issue ? "Issue stock" : "Save the count"}</button>
            </div>
          </form>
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
        note.textContent = res.data.detail || "That did not work.";
        return;
      }
      UI.toast(issue ? "Stock issued." : "The count is saved.", "success");
      box.innerHTML = UI.callout("success", issue ? "Stock issued." : res.data.movement
        ? "The books now match the count." : "The books already matched the count.",
        `<p>${this.esc(line.item_name)} at ${this.esc(line.location_name || line.location_code)} · ${this.esc(formatQty(qty))} ${this.esc(line.uom || "")}</p>`);
      await this.refresh();
    });
  },

  /** After a write: every figure on the page comes from the server again, so no local calculation can drift. */
  async refresh() {
    const keep = { stockAction: document.getElementById("stockAction")?.innerHTML || "" };
    await Promise.all([this.load(), ...(this.mayRead ? [this.loadBatches(), this.loadHolds()] : [])]);
    const box = document.getElementById("stockAction");
    if (box && !box.innerHTML) box.innerHTML = keep.stockAction;
  },

  /** The issue would use safety stock: the store person may ask the manager, with a reason. */
  askOverride(line, qty, reference, info) {
    const note = document.getElementById("stockNote");
    if (!note) return;
    note.innerHTML = `Only ${this.esc(formatQty(info.available))} is free; ${this.esc(formatQty(info.safety_stock))} is safety stock.
      <div class="form-grid u-mt-2">
        <label class="field">Why the safety stock is needed (required)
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
      if (document.getElementById("ovAsk")) {
        const line2 = document.getElementById("stockNote");
        if (line2) line2.textContent = res.ok
          ? `Sent to ${res.data.approver_hint || "the manager"}.` : (res.data.detail || "The request was not sent.");
      }
    });
  },

  /** Hold usable stock as quarantine or blocked, with a reason. */
  openHold(line) {
    const box = document.getElementById("stockAction");
    if (!box || !line) return;
    box.innerHTML = `
      <section class="card u-mb-4">
        <div class="card-head">
          <div>
            <h2 class="card-title">Hold stock: ${this.esc(line.item_name)} at ${this.esc(line.location_name || line.location_code)}</h2>
            <p class="card-sub">Held stock is never set aside or issued. Stock set aside for production is given back from the latest order first.</p>
          </div>
          <div class="card-actions"><button type="button" class="btn btn-sm" id="holdCancel">Close</button></div>
        </div>
        <div class="card-body">
          <form class="form-grid" id="holdForm">
            <label>Quantity<input id="holdQty" type="number" min="0" step="any" placeholder="How much"></label>
            <label>Quality<select id="holdQuality"><option value="quarantine">Quarantine</option><option value="blocked">Blocked</option></select></label>
            <label>Why<input id="holdWhy" placeholder="Damage, expiry, a suspect batch"></label>
            <div class="form-actions"><button type="submit" class="btn btn-primary btn-sm" id="holdSave">Hold</button></div>
          </form>
          <div id="holdNote" class="note-line" role="status"></div>
        </div>
      </section>`;
    document.getElementById("holdQty").focus();
    document.getElementById("holdCancel").addEventListener("click", () => { box.innerHTML = ""; });
    document.getElementById("holdForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const button = document.getElementById("holdSave");
      button.disabled = true;
      let res;
      try {
        res = await API.postJSON("/api/inventory/holds", {
          item_code: line.item_code, location: line.location_code, qty: document.getElementById("holdQty").value,
          quality: document.getElementById("holdQuality").value, reason: document.getElementById("holdWhy").value,
        });
      } catch {
        res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
      } finally {
        button.disabled = false;
      }
      if (!res.ok) {
        document.getElementById("holdNote").textContent = res.data.detail || "The stock was not held.";
        return;
      }
      UI.toast("Stock held.", "success");
      box.innerHTML = UI.callout("success", "Stock held.", `<p>${this.esc(line.item_name)} at ${this.esc(line.location_name || line.location_code)} is now held for quality.</p>`);
      await this.refresh();
    });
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
    if (!rows.length) {
      box.innerHTML = this.batchesFailed ? "" : `
        <section class="card">
          <div class="card-head"><div><h2 class="card-title">Batches on the shelf</h2></div></div>
          <div class="card-body">${UI.emptyState({
            title: this.filter.location ? "No batches at this place" : "No batches on record",
            text: "A batch appears here when a receipt or transfer brings in batch-controlled stock.",
            icon: "ti-packages",
            compact: true,
          })}</div>
        </section>`;
      return;
    }
    // A column is drawn only when the batches endpoint actually sent values for it.
    const has = (key) => rows.some((b) => b[key] !== null && b[key] !== undefined && b[key] !== "");
    const made = has("mfg_date");
    const expires = has("expiry_date");
    const certificate = rows.some((b) => "certificate_no" in b || "certificate_verified_at" in b);
    const canCertify = typeof Auth !== "undefined" && Auth.can("grn.inspect");
    box.innerHTML = `
      <section class="card">
        <div class="card-head"><div>
          <h2 class="card-title">Batches on the shelf</h2>
          <p class="card-sub">${plural(rows.length, "batch")} in expiry order. A transferred batch keeps the dates and certificate it had at the source.</p>
        </div></div>
        <div class="card-body"><div class="table-wrap">
          <table class="data-table">
            <thead><tr>
              <th scope="col">Batch</th>
              <th scope="col">Item</th>
              <th scope="col">Place</th>
              ${made ? `<th scope="col">Made</th>` : ""}
              ${expires ? `<th scope="col">Expires</th>` : ""}
              <th scope="col" class="num">Usable</th>
              <th scope="col">Quality</th>
              ${certificate ? `<th scope="col">Certificate</th>` : ""}
            </tr></thead>
            <tbody>${rows.map((b, i) => `<tr data-lot="${this.esc(b.lot_id)}">
              <td><span class="doc-no">${this.esc(b.batch_no)}</span>${b.gr_no ? `<div class="cell-muted"><span class="doc-no">${this.esc(b.gr_no)}</span></div>` : ""}
                ${b.transfer_reference ? `<div class="cell-muted">From ${this.esc(b.source_location)} · lot ${this.esc(b.source_lot_id)}<br>${this.esc(b.transfer_reference)}</div>` : ""}</td>
              <td>${this.esc(b.item_name)}<div class="cell-muted"><span class="doc-no">${this.esc(b.item_code)}</span></div></td>
              <td>${this.place(b.location_code)}</td>
              ${made ? `<td class="nowrap">${b.mfg_date ? this.esc(formatDate(b.mfg_date)) : `<span class="cell-muted">—</span>`}</td>` : ""}
              ${expires ? `<td class="nowrap">${b.expiry_date ? this.esc(formatDate(b.expiry_date)) : `<span class="cell-muted">—</span>`} ${this.expiryPill(b)}</td>` : ""}
              <td class="num">${this.qty(b.on_hand, b.uom)}</td>
              <td>${UI.pill(this.batchQuality(b.status), b.status === "quarantine" ? "waiting" : b.status === "released" ? "done" : "info", { dot: false })}</td>
              ${certificate ? `<td>${this.certificateCell(b, canCertify, i)}</td>` : ""}
            </tr>`).join("")}</tbody>
          </table>
        </div>
        <p class="cell-muted u-mt-2">The batch read gives usable quantity only: it sends no quarantine or blocked quantity per lot, so held stock is on the Held and quarantine tab. Expiry warnings are marked from the expiry date; an expiry state from the API is used when one is sent.${certificate ? "" : " No certificate state was sent either."}</p>
        </div>
      </section>`;
    box.querySelectorAll("[data-coa]").forEach((button) => {
      button.addEventListener("click", () => {
        const lot = this.batchRows[Number(button.dataset.i)];
        if (lot) this.openCoaForm(lot, button.dataset.coa, button);
      });
    });
    box.querySelectorAll("[data-coa-file]").forEach((button) => {
      button.addEventListener("click", async () => {
        try {
          const response = await Auth.fetch(`/api/files/${encodeURIComponent(button.dataset.coaFile)}`);
          if (!response.ok) throw new Error("Download failed");
          const url = URL.createObjectURL(await response.blob());
          const link = document.createElement("a");
          link.href = url;
          link.download = response.headers.get("Content-Disposition")?.match(/filename="([^"]+)"/)?.[1] || "certificate";
          link.click();
          setTimeout(() => URL.revokeObjectURL(url), 10000);
        } catch { UI.toast("The certificate could not be downloaded.", "danger"); }
      });
    });
  },

  batchQuality(status) {
    return { received: "Received", quarantine: "Waiting for inspection", released: "Released" }[status] || status;
  },

  /** Expiry marker: the API's state when it has one, else its date against today. No decision uses this marker. */
  expiryPill(lot) {
    const state = String(lot.expiry_state || lot.expiry_status || lot.expiry_flag || "")
      .toLowerCase().replace(/_/g, " ").trim();
    if (state === "expired" || state === "blocked") return UI.pill("Expired", "blocked", { dot: false });
    if (["near expiry", "expiring soon", "near", "warning", "expiring"].includes(state)) return UI.pill("Near expiry", "waiting", { dot: false });
    if (state) return ""; // an expiry state this screen does not know: do not invent a verdict
    const day = String(lot.expiry_date || "");
    if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return "";
    if (day < businessToday()) return UI.pill("Expired", "blocked", { dot: false });
    if (day <= businessDate(this.NEAR_EXPIRY_DAYS)) return UI.pill("Near expiry", "waiting", { dot: false });
    return "";
  },

  /** The certificate cell is drawn for every role: the actions for the inspector, a line naming them for anyone else. */
  certificateCell(lot, canCertify, index) {
    const parts = [];
    if (lot.certificate_no || lot.certificate_document_id) {
      const file = lot.certificate_document_id
        ? `<button type="button" class="btn btn-sm btn-ghost" data-coa-file="${this.esc(lot.certificate_document_id)}">Download COA</button>`
        : "";
      parts.push(`<div><span class="doc-no">${this.esc(lot.certificate_no || "COA on file")}</span>${file}</div>`);
    } else {
      parts.push(`<div class="cell-muted">No certificate on file</div>`);
    }
    parts.push(`<div>${lot.certificate_verified_at ? UI.pill("Verified", "done", { dot: false }) : UI.pill("Not verified", "waiting", { dot: false })}</div>`);
    if (lot.source_lot_id) return parts.join("");
    if (!canCertify) {
      parts.push(`<div class="cell-muted">Only the Quality person or a storekeeper who inspects goods attaches and verifies a certificate</div>`);
      return parts.join("");
    }
    const actions = [
      `<button type="button" class="btn btn-sm btn-ghost" data-coa="attach" data-i="${index}">Attach COA</button>`,
    ];
    if (lot.certificate_document_id && !lot.certificate_verified_at) {
      actions.push(`<button type="button" class="btn btn-sm btn-ghost" data-coa="verify" data-i="${index}">Verify COA</button>`);
    }
    parts.push(`<div class="u-nowrap">${actions.join(" ")}</div>`);
    return parts.join("");
  },

  /** One form at a time, opened from a lot's row: upload then link, or verify a certificate already on file. */
  openCoaForm(lot, kind, button) {
    const previous = document.getElementById("coaFormRow");
    if (previous) previous.remove();
    const row = button.closest("tr");
    if (!row) return;
    const attach = kind === "attach";
    const cols = row.closest("table")?.querySelectorAll("thead th").length || 1;
    const form = document.createElement("tr");
    form.id = "coaFormRow";
    form.innerHTML = `<td colspan="${cols}">
      <div class="callout callout-info u-mt-2 u-mb-2">
        <i class="ti ti-file-certificate" aria-hidden="true"></i>
        <div>
          <div class="card-title">${attach ? "Attach a certificate of analysis" : "Verify the certificate"}: ${this.esc(lot.batch_no)}</div>
          <p class="cell-muted u-mb-2">${attach
            ? "Upload the COA, then give the number it carries. Another person verifies it; the uploader cannot."
            : "Check the certificate against the original. The person who uploaded it cannot verify it."}</p>
          ${attach ? `<form class="form-grid" id="coaForm">
            <label class="field">Certificate file (required)<input type="file" id="coaFile" accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff" required></label>
            <label class="field">Certificate number<input id="coaNumber" autocomplete="off" placeholder="For example COA-9"></label>
            <div class="form-actions">
              <button type="submit" class="btn btn-primary btn-sm" id="coaSave">Attach COA</button>
              <button type="button" class="btn btn-sm" id="coaCancel">Cancel</button>
            </div>
          </form>` : `<div class="form-actions">
            <button type="button" class="btn btn-primary btn-sm" id="coaVerify">Verify COA</button>
            <button type="button" class="btn btn-sm" id="coaCancel">Cancel</button>
          </div>`}
          <div id="coaNote" class="field-error u-mt-2" role="status"></div>
        </div>
      </div></td>`;
    row.after(form);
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
    const file = form.querySelector("#coaFile").files[0];
    if (!file) { note.textContent = "Choose the certificate file."; return; }
    const save = form.querySelector("#coaSave");
    save.disabled = true;
    let uploaded;
    try {
      const data = new FormData();
      data.append("file", file);
      uploaded = await API.postForm("/api/files?doc_type=lot_certificate", data);
    } catch {
      uploaded = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
    }
    if (!uploaded.ok) {
      save.disabled = false;
      note.textContent = uploaded.data.detail || "The certificate file could not be uploaded.";
      return;
    }
    let res;
    try {
      res = await API.postJSON(`/api/inventory/batches/${encodeURIComponent(lot.lot_id)}/certificate`, {
        document_id: uploaded.data.id,
        number: form.querySelector("#coaNumber").value,
      });
    } catch {
      res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
    } finally {
      if (document.getElementById("coaFormRow")) save.disabled = false;
    }
    if (!res.ok) { note.textContent = res.data.detail || "The certificate was not attached."; return; }
    UI.toast("The certificate is attached.", "success");
    await this.refresh();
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
      form.querySelector("#coaNote").textContent = res.data.detail || "The certificate was not verified.";
      return;
    }
    UI.toast("The certificate is verified.", "success");
    await this.refresh();
  },

  // ---------------------------------------------------------------- quality holds

  async loadHolds() {
    const box = document.getElementById("invHolds");
    if (!box) return;
    try {
      const data = await API.getJSON("/api/inventory/holds");
      this.holds = data.holds || [];
      this.holdsFailed = false;
    } catch (error) {
      this.holds = [];
      this.holdsFailed = error || true;
    }
    this.holdsCard();
    this.tabCounts();
  },

  holdsCard() {
    const box = document.getElementById("invHolds");
    if (!box) return;
    if (this.holdsFailed) {
      const error = this.holdsFailed;
      box.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "the held stock", error })
        : UI.errorState({ title: "The held stock could not load", text: (error && error.detail) || "Reload the page to try again." });
      return;
    }
    const rows = this.holds;
    if (!rows.length) {
      box.innerHTML = UI.emptyState({
        title: "No stock is held",
        text: "Quarantine and blocked stock appears here with its reason and the receipt it came from.",
        icon: "ti-shield",
      });
      return;
    }
    const canDecide = typeof Auth !== "undefined" && Auth.can("stock.quality");
    box.innerHTML = `
      <section class="card">
        <div class="card-head"><div>
          <h2 class="card-title">Held stock</h2>
          <p class="card-sub">${plural(rows.length, "hold")}. A hold is decided by the quality person, never by the one who received the goods.</p>
        </div></div>
        <div class="card-body"><div class="table-wrap">
          <table class="data-table">
            <thead><tr>
              <th scope="col">Item</th>
              <th scope="col">Place</th>
              <th scope="col">Quality</th>
              <th scope="col" class="num">Left</th>
              <th scope="col">Reason</th>
              <th scope="col">Held</th>
              <th scope="col" class="u-right">Decision</th>
            </tr></thead>
            <tbody>${rows.map((h) => `<tr data-hold="${this.esc(h.id)}">
              <td>${this.esc(h.item_name || h.item_code)}<div class="cell-muted"><span class="doc-no">${this.esc(h.item_code)}</span></div></td>
              <td>${this.place(h.location_code)}</td>
              <td>${UI.pill(h.quality === "blocked" ? "Blocked" : "Quarantine", h.quality === "blocked" ? "blocked" : "waiting", { dot: false })}</td>
              <td class="num">${this.esc(formatQty(h.left_qty))}</td>
              <td>${this.esc(h.reason)}${h.reference ? `<div class="cell-muted">${this.esc(h.reference)}</div>` : ""}</td>
              <td class="nowrap">${h.held_at ? this.esc(formatDate(h.held_at)) : `<span class="cell-muted">—</span>`}</td>
              <td class="u-right">${this.decisionCell(h, canDecide)}</td>
            </tr>`).join("")}</tbody>
          </table>
        </div>
        <p class="cell-muted u-mt-2">A receipt’s quarantine is decided on the receipt’s inspection, not here.</p>
        </div>
      </section>`;
    box.querySelectorAll("[data-decide]").forEach((b) => {
      b.addEventListener("click", () => {
        const hold = this.holds.find((h) => String(h.id) === String(b.dataset.decide));
        if (hold) this.decideForm(hold, b);
      });
    });
  },

  /** The Decision cell is drawn for every role: the button for the one who decides, the reason in its place for anyone else. */
  decisionCell(hold, canDecide) {
    if (hold.source === "receipt") return `<span class="cell-muted">Decided by the inspection</span>`;
    if (canDecide) return `<button type="button" class="btn btn-sm" data-decide="${this.esc(hold.id)}">Decide</button>`;
    return `<span class="cell-muted">Only the storekeeper or quality decides a hold</span>`;
  },

  decideForm(hold, button) {
    const tr = button.closest("tr");
    const cell = button.parentElement;
    const after = button.nextSibling;
    button.remove();
    const row = document.createElement("tr");
    row.innerHTML = `<td colspan="7">
      <div class="callout callout-info u-mt-2 u-mb-2">
        <i class="ti ti-info-circle" aria-hidden="true"></i>
        <div>
          <div class="card-title">Decide ${this.esc(hold.item_name || hold.item_code)} at ${this.esc((this.places || {})[hold.location_code] || hold.location_code)}</div>
          <p class="cell-muted u-mb-2">${this.esc(formatQty(hold.left_qty))} is held ${this.esc(hold.quality)}. Release some to usable${hold.quality === "quarantine" ? ", or move some to blocked" : ""}; what is left stays held.</p>
          <form class="form-grid" id="holdDecision">
            <label>To usable<input type="number" min="0" step="any" id="holdUsable" placeholder="0"></label>
            ${hold.quality === "quarantine" ? `<label>To blocked<input type="number" min="0" step="any" id="holdBlocked" placeholder="0"></label>` : ""}
            <label class="field">Reason (required)<input id="holdReason" autocomplete="off"></label>
            <div class="form-actions">
              <button type="submit" class="btn btn-primary btn-sm" id="holdRelease">Release</button>
              <button type="button" class="btn btn-sm" id="holdCancelRow">Cancel</button>
            </div>
          </form>
          <div id="holdErr" class="field-error u-mt-2" role="alert"></div>
        </div>
      </div></td>`;
    tr.after(row);
    row.querySelector("#holdCancelRow").addEventListener("click", () => {
      row.remove();
      if (cell) {
        if (after && after.parentNode === cell) cell.insertBefore(button, after);
        else cell.appendChild(button);
      }
    });
    row.querySelector("#holdDecision").addEventListener("submit", async (e) => {
      e.preventDefault();
      const release = row.querySelector("#holdRelease");
      release.disabled = true;
      let res;
      try {
        res = await API.postJSON(`/api/inventory/holds/${encodeURIComponent(hold.id)}/decide`, {
          to_usable: row.querySelector("#holdUsable").value || "0",
          to_blocked: (row.querySelector("#holdBlocked") || { value: "0" }).value || "0",
          reason: row.querySelector("#holdReason").value,
        });
      } catch {
        res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
      } finally {
        release.disabled = false;
      }
      if (!res.ok) {
        row.querySelector("#holdErr").textContent = res.data.detail || "The hold was not decided.";
        return;
      }
      UI.toast("The hold is decided.", "success");
      await this.refresh();
    });
  },
};
