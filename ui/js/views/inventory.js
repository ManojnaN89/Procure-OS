/**
 * Stock: what is on the shelf at each place against its reorder level, the batches the store holds (where the company
 * keeps stock by batch), the stock held for quality, and the actions a store person may take here (issue, count, hold).
 *
 * A13a kit: .page-header/.page-actions, .kpi, .card, .filter-bar, .table-wrap > table.data-table, .pill, .doc-no,
 * UI.kpi/UI.pill/UI.emptyState/UI.loadingState/UI.errorState/UI.callout.
 * Every quantity comes from /api/inventory, /api/inventory/batches, /api/inventory/holds or the issue/count/hold calls;
 * the screen never works one out. A batch column appears only because /api/inventory/batches sent that batch.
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

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  async render(container) {
    this.filter = { location: "", status: "" };
    this.lines = [];
    this.batches = [];
    this.holds = [];
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Stock</h1>
          <p>What is on the shelf at each place against its reorder level, the batches it came in, and the stock held for quality.</p>
        </div>
        <div class="page-actions">
          <a class="btn btn-sm" href="#/shortages"><i class="ti ti-alert-circle" aria-hidden="true"></i>Shortages</a>
          <a class="btn btn-sm" href="#/store-check"><i class="ti ti-clipboard-check" aria-hidden="true"></i>Store checks</a>
        </div>
      </div>
      <div class="stat-grid" id="invStats" style="grid-template-columns:repeat(auto-fit,minmax(170px,1fr));"></div>
      <div id="stockAction"></div>
      <div class="card">
        <div class="card-head">
          <div>
            <h2 class="card-title">Stock by place</h2>
            <p class="card-sub" id="invSummary">Loading…</p>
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
      </div>
      <div id="invBatches"></div>
      <div id="invHolds"></div>`;

    await Promise.all([this.load(), this.loadBatches(), this.loadHolds()]);
  },

  async load() {
    let data;
    try {
      const qs = new URLSearchParams();
      if (this.filter.location) qs.set("location", this.filter.location);
      data = await API.getJSON(`/api/inventory${qs.toString() ? `?${qs}` : ""}`);
    } catch {
      const gone = document.getElementById("tableWrap");
      if (gone) gone.innerHTML = UI.errorState({ title: "The stock could not load", text: "Reload the page to try again." });
      return;
    }
    const wrap = document.getElementById("tableWrap");
    if (!wrap) return; // the person has already gone to another page
    this.canIssue = !!data.can_issue;
    this.canAdjust = !!data.can_adjust;
    this.canHold = !!data.can_hold;
    this.fillControls(data);
    const lines = (data.lines || [])
      .filter((l) => !this.filter.status || l.status === this.filter.status)
      .sort((a, b) => this.ORDER.indexOf(a.status) - this.ORDER.indexOf(b.status) || a.item_code.localeCompare(b.item_code));
    this.lines = lines;
    const summary = document.getElementById("invSummary");
    if (summary) {
      summary.textContent = data.summary.total
        ? `${plural(data.summary.total, "item")} at a place${lines.length !== data.summary.total ? `, ${lines.length} shown` : ""}. Worst first: a stockout, then below safety, then reorder.`
        : "No stock on record yet.";
    }
    if (!data.summary.total) {
      wrap.innerHTML = `<div class="empty-state">No stock on record yet. Import the master data and the stock history first.</div>`;
      return;
    }
    if (!lines.length) {
      wrap.innerHTML = `<div class="empty-state">No item at a place matches this filter.</div>`;
      return;
    }
    const acts = data.can_issue || data.can_adjust || data.can_hold;
    wrap.innerHTML = `
      <table class="data-table" style="min-width:${acts ? 780 : 660}px;">
        <thead><tr>
          <th scope="col" style="min-width:200px;">Item</th>
          <th scope="col">Place</th>
          <th scope="col" class="num">On hand</th>
          <th scope="col" class="num">Reorder at</th>
          <th scope="col" class="num">Max</th>
          <th scope="col">Status</th>
          ${acts ? `<th scope="col" style="text-align:right;">Actions</th>` : ""}
        </tr></thead>
        <tbody>
          ${lines.map((l, i) => `
            <tr>
              <td>${this.esc(l.item_name)}<div class="cell-muted"><span class="doc-no">${this.esc(l.item_code)}</span> · ${this.esc(l.category)}</div></td>
              <td><span class="doc-no">${this.esc(l.location_code)}</span></td>
              <td class="num">${this.esc(formatQty(l.on_hand))} <span class="cell-muted">${this.esc(l.uom)}</span>${this.held(l)}</td>
              <td class="num">${this.esc(formatQty(l.reorder_point))}</td>
              <td class="num">${this.esc(formatQty(l.max_qty))}</td>
              <td>${UI.pill(this.LABELS[l.status] || l.status, this.TONE[l.status] || "draft", { dot: false })}</td>
              ${acts ? `<td style="white-space:nowrap;text-align:right;">
                ${data.can_issue ? `<button type="button" class="btn btn-sm" data-stock="issue" data-i="${i}">Issue</button>` : ""}
                ${data.can_adjust ? `<button type="button" class="btn btn-sm" data-stock="count" data-i="${i}">Count</button>` : ""}
                ${data.can_hold ? `<button type="button" class="btn btn-sm" data-stock="hold" data-i="${i}">Hold</button>` : ""}
              </td>` : ""}
            </tr>`).join("")}
        </tbody>
      </table>`;
    wrap.querySelectorAll("[data-stock]").forEach((b) => {
      b.addEventListener("click", () => {
        const line = this.lines[Number(b.dataset.i)];
        if (b.dataset.stock === "hold") this.openHold(line);
        else this.openAction(b.dataset.stock, line);
      });
    });
  },

  fillControls(data) {
    const stats = document.getElementById("invStats");
    if (!stats) return;
    const by = data.summary.by_status || {};
    const attention = ["negative", "stockout", "below_safety", "reorder"].reduce((n, k) => n + (by[k] || 0), 0);
    stats.innerHTML = [
      UI.kpi({ label: "Item-places", value: String(data.summary.total), sub: "each item at each place" }),
      UI.kpi({ label: "Need attention", value: String(attention), sub: "a stockout, below safety or at reorder", tone: attention ? "warning" : "success" }),
      UI.kpi({ label: "Stockouts", value: String(by.stockout || 0), sub: "nothing on the shelf", tone: by.stockout ? "danger" : "" }),
      UI.kpi({ label: "Negative books", value: String(by.negative || 0), sub: "more issued than received", tone: by.negative ? "danger" : "" }),
    ].join("");
    const loc = document.getElementById("invLocation");
    if (loc && loc.options.length === 1) {
      (data.locations || []).forEach((l) => loc.add(new Option(`${l.name} (${l.code})`, l.code)));
      loc.addEventListener("change", () => { this.filter.location = loc.value; this.load(); this.batchesCard(); });
    }
    const status = document.getElementById("invStatus");
    if (status && status.options.length === 1) {
      this.ORDER.forEach((s) => status.add(new Option(this.LABELS[s], s)));
      status.addEventListener("change", () => { this.filter.status = status.value; this.load(); });
    }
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
    return parts.map((t) => `<div class="cell-muted" style="font-size:var(--text-xs);">${t}</div>`).join("");
  },

  // ---------------------------------------------------------------- issue, count, hold

  fieldStyle: "background:var(--color-surface);border:1px solid var(--color-border-strong);color:var(--color-text);border-radius:var(--radius-md);padding:6px 9px;font:inherit;font-size:var(--text-base);",

  /** The small form above the table for issuing stock or correcting it after a count. The server works out every number. */
  openAction(kind, line) {
    const box = document.getElementById("stockAction");
    if (!box || !line) return;
    const issue = kind === "issue";
    box.innerHTML = `
      <div class="card" style="margin-bottom:var(--space-4);">
        <div class="card-head">
          <div>
            <h2 class="card-title">${issue ? "Issue stock" : "Correct the books after a count"}: ${this.esc(line.item_name)} at ${this.esc(line.location_code)}</h2>
            <p class="card-sub">The books say ${this.esc(formatQty(line.on_hand))} ${this.esc(line.uom)}.${issue ? " You cannot issue more than that." : " Enter what you counted on the shelf; the difference is worked out for you."}</p>
          </div>
          <div class="card-actions"><button type="button" class="btn btn-sm" id="stockCancel">Close</button></div>
        </div>
        <div class="card-body">
          <div class="form-grid">
            <label>${issue ? "Quantity to issue" : "Quantity counted"}
              <input id="stockQty" type="number" min="0" step="any" placeholder="${issue ? "For example 10" : "For example 10"}">
            </label>
            <label>${issue ? "Issued to" : "Why they differ"}
              <input id="stockWhy" placeholder="${issue ? "Department, machine or job (required)" : "Reason (required)"}">
            </label>
          </div>
          <div class="btn-row" style="margin-top:var(--space-3);">
            <button type="button" class="btn btn-primary btn-sm" id="stockSave">${issue ? "Issue stock" : "Save the count"}</button>
          </div>
          <div id="stockNote" class="cell-muted" style="margin-top:var(--space-2);"></div>
        </div>
      </div>`;
    document.getElementById("stockQty").focus();
    document.getElementById("stockCancel").addEventListener("click", () => { box.innerHTML = ""; });
    document.getElementById("stockSave").addEventListener("click", async () => {
      const qty = document.getElementById("stockQty").value;
      const why = document.getElementById("stockWhy").value;
      const body = issue
        ? { item_code: line.item_code, location: line.location_code, qty, reference: why }
        : { item_code: line.item_code, location: line.location_code, counted_qty: qty, reason: why };
      const res = await API.postJSON(issue ? "/api/inventory/issue" : "/api/inventory/count", body);
      if (!res.ok && res.data.needs_override) {
        this.askOverride(line, qty, why, res.data);
        return;
      }
      if (!res.ok) {
        document.getElementById("stockNote").textContent = res.data.detail || "That did not work.";
        return;
      }
      UI.toast(issue ? "Stock issued." : "The count is saved.", "success");
      box.innerHTML = "";
      await this.load();
      await this.loadBatches();
      await this.loadHolds();
    });
  },

  /** The issue would use safety stock: the store person may ask the manager, with a reason. */
  askOverride(line, qty, reference, info) {
    const note = document.getElementById("stockNote");
    if (!note) return;
    note.innerHTML = `Only ${this.esc(formatQty(info.available))} is free; ${this.esc(formatQty(info.safety_stock))} is safety stock.
      <div class="btn-row" style="margin-top:var(--space-2);flex-wrap:wrap;">
        <label class="field" style="flex:1;"><span class="sr-only">Why the safety stock is needed</span>
          <input id="ovWhy" placeholder="Why the safety stock is needed (required)" style="min-width:240px;">
        </label>
        <button type="button" class="btn btn-sm" id="ovAsk">Ask to use safety stock</button>
      </div>`;
    document.getElementById("ovAsk").addEventListener("click", async () => {
      const res = await API.postJSON("/api/inventory/safety-overrides", {
        kind: "issue", item_code: line.item_code, location: line.location_code, qty, reference,
        reason: document.getElementById("ovWhy").value,
      });
      note.textContent = res.ok ? `Sent to ${res.data.approver_hint}.` : (res.data.detail || "The request was not sent.");
    });
  },

  /** Hold usable stock as quarantine or blocked, with a reason. */
  openHold(line) {
    const box = document.getElementById("stockAction");
    if (!box || !line) return;
    box.innerHTML = `
      <div class="card" style="margin-bottom:var(--space-4);">
        <div class="card-head">
          <div>
            <h2 class="card-title">Hold stock: ${this.esc(line.item_name)} at ${this.esc(line.location_code)}</h2>
            <p class="card-sub">Held stock is never set aside or issued. Stock set aside for production is given back from the latest order first.</p>
          </div>
          <div class="card-actions"><button type="button" class="btn btn-sm" id="holdCancel">Close</button></div>
        </div>
        <div class="card-body">
          <div class="form-grid">
            <label>Quantity<input id="holdQty" type="number" min="0" step="any" placeholder="How much"></label>
            <label>Quality<select id="holdQuality"><option value="quarantine">Quarantine</option><option value="blocked">Blocked</option></select></label>
            <label>Why<input id="holdWhy" placeholder="Damage, expiry, a suspect batch"></label>
          </div>
          <div class="btn-row" style="margin-top:var(--space-3);"><button type="button" class="btn btn-primary btn-sm" id="holdSave">Hold</button></div>
          <div id="holdNote" class="cell-muted" style="margin-top:var(--space-2);"></div>
        </div>
      </div>`;
    document.getElementById("holdCancel").addEventListener("click", () => { box.innerHTML = ""; });
    document.getElementById("holdSave").addEventListener("click", async () => {
      const res = await API.postJSON("/api/inventory/holds", {
        item_code: line.item_code, location: line.location_code, qty: document.getElementById("holdQty").value,
        quality: document.getElementById("holdQuality").value, reason: document.getElementById("holdWhy").value,
      });
      if (!res.ok) {
        document.getElementById("holdNote").textContent = res.data.detail || "The stock was not held.";
        return;
      }
      UI.toast("Stock held.", "success");
      box.innerHTML = "";
      await this.load();
      await this.loadBatches();
      await this.loadHolds();
    });
  },

  // ---------------------------------------------------------------- batches (A10)

  async loadBatches() {
    let data;
    try {
      data = await API.getJSON("/api/inventory/batches?open_only=true");
    } catch {
      const box = document.getElementById("invBatches");
      if (box) box.innerHTML = "";
      return; // batches are an extra: the page works without them
    }
    this.batches = data.batches || [];
    this.batchesCard();
  },

  batchesCard() {
    const box = document.getElementById("invBatches");
    if (!box) return;
    const rows = this.batches.filter((b) => !this.filter.location || b.location_code === this.filter.location);
    if (!rows.length) {
      box.innerHTML = "";
      return;
    }
    box.innerHTML = `
      <div class="card" style="margin-top:var(--space-4);">
        <div class="card-head">
          <div>
            <h2 class="card-title">Batches on the shelf</h2>
            <p class="card-sub">${plural(rows.length, "batch")}, the one that expires first first. A batch is what a receipt brought in; its quality is what the inspection decided.</p>
          </div>
        </div>
        <div class="card-body">
          <div class="table-wrap">
            <table class="data-table" style="min-width:840px;">
              <thead><tr>
                <th scope="col" style="min-width:140px;">Batch</th>
                <th scope="col" style="min-width:180px;">Item</th>
                <th scope="col">Place</th>
                <th scope="col">Made</th>
                <th scope="col">Expires</th>
                <th scope="col" class="num">Usable</th>
                <th scope="col">Quality</th>
                <th scope="col">Certificate</th>
              </tr></thead>
              <tbody>${rows.map((b) => `<tr>
                <td><span class="doc-no">${this.esc(b.batch_no)}</span>${b.gr_no ? `<div class="cell-muted"><span class="doc-no">${this.esc(b.gr_no)}</span></div>` : ""}</td>
                <td>${this.esc(b.item_name)}<div class="cell-muted"><span class="doc-no">${this.esc(b.item_code)}</span></div></td>
                <td><span class="doc-no">${this.esc(b.location_code)}</span></td>
                <td class="nowrap">${b.mfg_date ? formatDate(b.mfg_date) : `<span class="cell-muted">—</span>`}</td>
                <td class="nowrap">${b.expiry_date ? formatDate(b.expiry_date) : `<span class="cell-muted">—</span>`}</td>
                <td class="num">${this.esc(formatQty(b.on_hand))} <span class="cell-muted">${this.esc(b.uom)}</span></td>
                <td>${UI.pill(this.batchQuality(b.status), b.status === "quarantine" ? "waiting" : b.status === "released" ? "done" : "info", { dot: false })}</td>
                <td>${b.certificate_no ? `<span class="doc-no">${this.esc(b.certificate_no)}</span>${b.certificate_verified_at ? ` ${UI.pill("Verified", "done", { dot: false })}` : ` ${UI.pill("Not verified", "waiting", { dot: false })}`}` : `<span class="cell-muted">—</span>`}</td>
              </tr>`).join("")}</tbody>
            </table>
          </div>
        </div>
      </div>`;
  },

  batchQuality(status) {
    return { received: "Received", quarantine: "Waiting for inspection", released: "Released" }[status] || status;
  },

  // ---------------------------------------------------------------- quality holds

  async loadHolds() {
    const box = document.getElementById("invHolds");
    if (!box) return;
    let data;
    try {
      data = await API.getJSON("/api/inventory/holds");
    } catch {
      if (box) box.innerHTML = "";
      return;
    }
    this.holds = data.holds || [];
    this.holdsCard();
  },

  holdsCard() {
    const box = document.getElementById("invHolds");
    if (!box) return;
    const rows = this.holds;
    if (!rows.length) {
      box.innerHTML = "";
      return;
    }
    const canDecide = typeof Auth !== "undefined" && Auth.can("stock.quality");
    box.innerHTML = `
      <div class="card" style="margin-top:var(--space-4);">
        <div class="card-head">
          <div>
            <h2 class="card-title">Held stock</h2>
            <p class="card-sub">${plural(rows.length, "hold")}. A hold is decided by the quality person, never by the one who received the goods.</p>
          </div>
        </div>
        <div class="card-body">
          <div class="table-wrap">
            <table class="data-table" style="min-width:760px;">
              <thead><tr>
                <th scope="col">Item</th>
                <th scope="col">Place</th>
                <th scope="col">Quality</th>
                <th scope="col" class="num">Left</th>
                <th scope="col">Reason</th>
                <th scope="col">Held</th>
                ${canDecide ? `<th scope="col" style="text-align:right;">Decision</th>` : ""}
              </tr></thead>
              <tbody>${rows.map((h) => `<tr>
                <td>${this.esc(h.item_name || h.item_code)}<div class="cell-muted"><span class="doc-no">${this.esc(h.item_code)}</span></div></td>
                <td><span class="doc-no">${this.esc(h.location_code)}</span></td>
                <td>${UI.pill(h.quality === "blocked" ? "Blocked" : "Quarantine", h.quality === "blocked" ? "blocked" : "waiting", { dot: false })}</td>
                <td class="num">${this.esc(formatQty(h.left_qty))}</td>
                <td>${this.esc(h.reason)}${h.reference ? `<div class="cell-muted">${this.esc(h.reference)}</div>` : ""}</td>
                <td class="nowrap">${formatDate(h.held_at)}</td>
                ${canDecide ? `<td style="text-align:right;">${h.source === "receipt" ? `<span class="cell-muted">Decided by the inspection</span>` : `<button type="button" class="btn btn-sm" data-decide="${this.esc(h.id)}">Decide</button>`}</td>` : ""}
              </tr>`).join("")}</tbody>
            </table>
          </div>
          <p class="cell-muted" style="margin-top:var(--space-2);">A receipt’s quarantine is decided on the receipt’s inspection, not here.</p>
        </div>
      </div>`;
    box.querySelectorAll("[data-decide]").forEach((b) => {
      b.addEventListener("click", () => {
        const hold = this.holds.find((h) => String(h.id) === String(b.dataset.decide));
        if (hold) this.decideForm(hold, b);
      });
    });
  },

  decideForm(hold, button) {
    const tr = button.closest("tr");
    button.remove();
    const row = document.createElement("tr");
    row.innerHTML = `<td colspan="${typeof Auth !== "undefined" && Auth.can("stock.quality") ? 7 : 6}">
      <div class="callout callout-info" style="margin:var(--space-2) 0;">
        <i class="ti ti-info-circle" aria-hidden="true"></i>
        <div style="flex:1;">
          <div class="card-title" style="font-size:var(--text-base);">Decide ${this.esc(hold.item_name || hold.item_code)} at ${this.esc(hold.location_code)}</div>
          <p class="cell-muted" style="margin:var(--space-1) 0 var(--space-2);">${this.esc(formatQty(hold.left_qty))} is held ${this.esc(hold.quality)}. Release some to usable${hold.quality === "quarantine" ? ", or move some to blocked" : ""}; what is left stays held.</p>
          <div class="btn-row" style="flex-wrap:wrap;">
            <label class="field">To usable<input type="number" min="0" step="any" id="holdUsable" placeholder="0"></label>
            ${hold.quality === "quarantine" ? `<label class="field">To blocked<input type="number" min="0" step="any" id="holdBlocked" placeholder="0"></label>` : ""}
            <label class="field" style="flex:1;">Reason<input id="holdReason" placeholder="Why (required)" style="min-width:220px;"></label>
            <button type="button" class="btn btn-primary btn-sm" id="holdRelease">Release</button>
            <button type="button" class="btn btn-sm" id="holdCancelRow">Cancel</button>
          </div>
          <div id="holdErr" class="cell-muted" style="margin-top:var(--space-2);"></div>
        </div>
      </div></td>`;
    tr.after(row);
    row.querySelector("#holdCancelRow").addEventListener("click", () => row.remove());
    row.querySelector("#holdRelease").addEventListener("click", async () => {
      const res = await API.postJSON(`/api/inventory/holds/${encodeURIComponent(hold.id)}/decide`, {
        to_usable: row.querySelector("#holdUsable").value || "0",
        to_blocked: (row.querySelector("#holdBlocked") || { value: "0" }).value || "0",
        reason: row.querySelector("#holdReason").value,
      });
      if (!res.ok) {
        row.querySelector("#holdErr").textContent = res.data.detail || "The hold was not decided.";
        return;
      }
      UI.toast("The hold is decided.", "success");
      await this.load();
      await this.loadBatches();
      await this.loadHolds();
    });
  },
};
