const RequisitionsView = {
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  /**
   * The person's own words, and the notes the check wrote beside them. The server keeps both in one string
   * ("Spare for the line 3 repair [Ball bearing 6204: possible split order: …]"); they are shown apart, and the note is
   * never put back into the person's field.
   */
  splitReason(text) {
    const raw = String(text || "").trim();
    const notes = [...raw.matchAll(/\[([^\]]+)\]/g)].map((m) => this.cleanNote(m[1]));
    const spoken = raw.replace(/\s*\[[^\]]*\]/g, "").replace(/\s+/g, " ").trim();
    return { spoken, notes };
  },

  /** The server's refusal in words: its `detail` (a sentence, or FastAPI's list of field errors), else the fallback. */
  failWords(res, fallback) {
    const d = res && res.data ? (res.data.detail || res.data.error) : "";
    if (Array.isArray(d)) return d.map((x) => (x && x.msg) || String(x)).join("; ") || fallback;
    return d ? String(d) : fallback;
  },

  cleanNote(note) {
    return String(note)
      .replace(/\b0 days ago\b/gi, "today")
      .replace(/\b1 day ago\b/gi, "yesterday")
      .replace(/\s+/g, " ")
      .trim();
  },

  /** One plain sentence of where this request stands on its plan line, instead of a second stage strip. */
  async planLine(no) {
    const box = document.getElementById("reqPlanLine");
    if (!box) return;
    try {
      const chain = await API.getJSON(`/api/trace/chain/request/${encodeURIComponent(no)}?soft=true`);
      if (!document.body.contains(box)) return;
      const rows = chain.rows || [];
      if (!rows.length) {
        box.innerHTML = "";
        return;
      }
      const index = rows.findIndex((row) => row.current);
      const current = rows[index] || {};
      box.innerHTML = `<p class="cell-muted u-mt-0 u-mb-3">On plan line
        <a class="doc-no" href="#/plan-tracker">${this.esc(chain.plan_no || "")}</a> · stage ${index + 1} of ${rows.length}
        (${this.esc(current.label || planStageName(current.kind))}${current.who ? `, waiting for ${this.esc(current.who)}` : ""}) ·
        <a href="#/plan-tracker">see Plan to RFQ</a></p>`;
    } catch {
      box.innerHTML = "";
    }
  },

  /** What happens next for this request, with a screen that is not the page being looked at. */
  async showNext(mount) {
    const box = typeof mount === "string" ? document.getElementById(mount) : mount;
    if (!box || !this.currentId) return;
    try {
      const n = await API.getJSON(`/api/trace/next/request/${encodeURIComponent(this.currentId)}?soft=true`).catch(() => null);
      if (!box.isConnected) return;
      const canApprove = typeof Auth !== "undefined" && Auth.can("request.approve", "po.approve");
      let message = n && n.message ? n.message : "";
      let stage = n && n.stage ? n.stage : "";
      const request = this.currentRequest || {};
      // a request raised by hand is not on a plan line, so the trace has no sentence: say where it stands from its own state
      if (!message) {
        const status = String(request.status || "").toLowerCase();
        if (status === "pending" || status === "submitted") {
          message = request.waiting_for ? `Waiting for ${request.waiting_for} to approve it.` : "Waiting for the approver.";
          stage = "approval";
        } else if (status === "approved") {
          message = "Approved: a buyer prepares the quotation request.";
          stage = "rfq";
        } else if (status === "draft") {
          message = "Still a draft: submit it for approval when it is right.";
          stage = "request";
        } else if (status === "returned") {
          message = "Returned for changes: correct it and submit it again.";
          stage = "request";
        } else {
          box.innerHTML = "";
          return;
        }
      }
      let target = { href: (n && n.screen) || "#/requisitions", label: (n && n.label) || "Next" };
      if (stage === "approval") target = canApprove ? { href: "#/decisions", label: "Open decisions" } : { href: "#/requisitions", label: "Back to requests" };
      else if (stage === "rfq") target = { href: "#/rfqs", label: "Open the quotation request" };
      else if (stage === "request" || stage === "shortage") target = { href: "#/requisitions", label: "Back to requests" };
      box.innerHTML = `<div class="callout callout-info" role="status"><i class="ti ti-arrow-right" aria-hidden="true"></i><div>
        <div class="callout-title">What happens next</div>
        <p class="u-mt-2 u-mb-2">${this.esc(message)}</p>
        <a class="btn btn-sm" href="${this.esc(target.href)}">${this.esc(target.label)}</a></div></div>`;
    } catch {
      box.innerHTML = "";
    }
  },

  async render(container, params) {
    if (params && params.id === "new") return this.renderForm(container);
    if (params && params.id) return this.renderDetail(container, params.id);
    return this.renderList(container);
  },

  /**
   * The list's saved views, one tab each, in the order the work comes: what waits for this person's decision first,
   * then their own requests, then the register as a whole. A view with no rows is left out (except "All" and the open
   * one), and the view the person last chose is remembered for their next visit.
   */
  VIEWS: [
    {
      key: "needs_me", label: "Needs my decision", test: (r) => r.needs_me,
      emptyTitle: "Nothing is waiting for your decision",
      emptyText: "A request the approval rule sends to you appears here; the other tabs hold the rest.",
    },
    {
      key: "mine", label: "My requests", test: (r) => r.mine,
      emptyTitle: "You have raised no request",
      emptyText: "Everything you raise, in every state, is listed here.",
    },
    { key: "approved", label: "Approved", test: (r) => r.status === "approved" },
    { key: "waiting", label: "Waiting for approval", test: (r) => r.status === "pending" },
    { key: "all", label: "All", test: () => true },
  ],

  VIEW_KEY: "procureos_requests_view",

  savedView() {
    try { return localStorage.getItem(this.VIEW_KEY); } catch { return null; }
  },

  rememberView(key) {
    try { localStorage.setItem(this.VIEW_KEY, key); } catch { /* storage blocked; the tab still works */ }
  },

  async renderList(container) {
    const canRun = Auth.can("replenishment.run");
    const canRaise = Auth.can("request.create");
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Requests</h1>
          <p>What people have asked for, and where each request is in approval</p>
        </div>
        <div class="page-actions">
          ${canRun ? `<button type="button" class="btn" id="replenishBtn"><i class="ti ti-refresh" aria-hidden="true"></i>Check stock levels</button>` : ""}
          ${canRaise ? `<a class="btn btn-primary" id="newRequestBtn" href="#/requisitions/new"><i class="ti ti-plus" aria-hidden="true"></i>New request</a>` : ""}
        </div>
      </div>
      <div id="replenishPanel"></div>
      <section id="myMaterialNeeds" class="panel u-mb-3" aria-labelledby="myMaterialNeedsTitle">
        <h2 class="panel-title" id="myMaterialNeedsTitle">My material needs</h2>
        <div id="myMaterialNeedsContent" role="status">${UI.loadingState(2, "Loading your material needs…")}</div>
      </section>
      <div class="tabs" id="reqTabs" role="tablist" aria-label="Request views"></div>
      <div class="table-wrap" id="tableWrap">${UI.loadingState(4, "Loading the requests…")}</div>
    `;
    if (canRun) document.getElementById("replenishBtn").addEventListener("click", () => this.previewReplenishment());
    await Promise.all([this.loadMaterialNeeds(), this.loadList()]);
  },

  /** The read-only view of material requests raised from this person's own requisitions. */
  async loadMaterialNeeds() {
    const box = document.getElementById("myMaterialNeedsContent");
    if (!box) return;
    if (!Auth.can("request.view_own")) {
      // a section the role cannot use is not drawn
      const section = document.getElementById("myMaterialNeeds");
      if (section) section.hidden = true;
      return;
    }
    try {
      const data = await API.getJSON("/api/material-requests/mine");
      if (!box.isConnected) return;
      if (!data || !Array.isArray(data.requests)) throw new Error("Unexpected material needs response");
      const requests = data.requests;
      if (!requests.length) {
        box.innerHTML = `<p class="cell-muted u-m-0">No material needs have been raised from your requests yet.</p>`;
        return;
      }
      const checkLabels = {
        proposed: "Waiting for the store to check",
        confirmed: "Checked by the store",
        corrected: "Checked and corrected by the store",
        superseded: "No current store check",
      };
      box.innerHTML = requests.map((r) => {
        const statusLabel = r.status === "cancelled" ? "Cancelled"
          : r.status === "issued" ? "Issued"
          : checkLabels[r.store_check_status] || "No current store check";
        return `<article class="u-mb-2" data-material-need="${this.esc(r.no)}">
          <div><strong>${this.esc(r.no)}</strong> <span class="cell-muted">· ${this.esc(statusLabel)}</span></div>
          <ul class="cell-muted u-mt-2 u-mb-0">${(Array.isArray(r.lines) ? r.lines : []).map((line) =>
            `<li>${this.esc(line.item_name)} <span>(${this.esc(line.item_code)})</span> — ${this.esc(formatQty(line.qty))} ${this.esc(line.uom)}</li>`
          ).join("")}</ul>
        </article>`;
      }).join("");
    } catch {
      if (!box.isConnected) return;
      box.innerHTML = `<p class="cell-muted u-m-0">Your material needs could not be loaded from the server. Reload to try again.</p>`;
    }
  },

  async loadList() {
    try {
      this.rows = await API.listRequisitions();
    } catch (error) {
      const gone = document.getElementById("tableWrap");
      if (gone) gone.innerHTML = error && error.status === 403 ? UI.noAccess({ what: "requests", error }) : UI.errorState({ title: "The requests could not load", text: "Reload the page to try again." });
      return;
    }
    if (!document.getElementById("tableWrap")) return; // the person has already gone to another page
    const counts = Object.fromEntries(this.VIEWS.map((t) => [t.key, this.rows.filter(t.test).length]));
    if (!this.tab || (this.tab !== "all" && !counts[this.tab])) {
      const saved = this.savedView();
      this.tab = (saved && (saved === "all" || counts[saved]))
        || (this.VIEWS.find((t) => t.key !== "all" && counts[t.key]) || { key: "all" }).key;
    }
    this.drawList(counts);
  },

  drawList(counts) {
    const tabs = document.getElementById("reqTabs");
    const wrap = document.getElementById("tableWrap");
    if (!tabs || !wrap) return;
    tabs.innerHTML = this.VIEWS.filter((t) => t.key === "all" || counts[t.key] || t.key === this.tab)
      .map((t) => `<button type="button" class="tab${t.key === this.tab ? " active" : ""}" role="tab" aria-selected="${t.key === this.tab}" data-tab="${t.key}">${t.label}<span class="count">${counts[t.key]}</span></button>`).join("");
    tabs.querySelectorAll(".tab").forEach((el) => el.addEventListener("click", () => {
      this.tab = el.dataset.tab;
      this.rememberView(this.tab);
      this.drawList(counts);
    }));
    const view = this.VIEWS.find((t) => t.key === this.tab);
    const rows = this.rows.filter(view.test);
    if (!rows.length) {
      wrap.innerHTML = this.rows.length
        ? UI.emptyState({
            title: view.emptyTitle || "Nothing in this list",
            text: view.emptyText || "Try another tab above.",
            compact: true,
          })
        : UI.emptyState({ title: "No requests yet", text: this.emptyWords(), icon: "ti-clipboard-text" });
      return;
    }
    const pick = this.tab === "needs_me" && Auth.can("request.approve");  // approve several at once from the inbox
    wrap.innerHTML = `
      ${pick ? `<div class="filter-bar" role="group" aria-label="Approve several at once">
        <button type="button" class="btn btn-sm" id="bulkApprove" disabled><i class="ti ti-checks" aria-hidden="true"></i>Approve selected</button>
        <span class="cell-muted" id="bulkNote" role="status"></span></div>` : ""}
      <table class="data-table">
        <thead><tr>${pick ? `<th><input type="checkbox" id="selAll" title="Select all" aria-label="Select all"></th>` : ""}<th>Request</th><th class="num">Amount</th><th>Requested by</th><th>Status</th></tr></thead>
        <tbody>${rows.map((r) => this.listRow(r, pick)).join("")}</tbody>
      </table>
      ${rows.length === 500 ? `<div class="card-foot cell-muted">Showing the first 500. Use the search or a view to narrow it.</div>` : ""}`;
    wrap.querySelectorAll("tr[data-id]").forEach((tr) => {
      const open = () => { window.location.hash = `#/requisitions/${tr.dataset.id}`; };
      tr.addEventListener("click", (e) => { if (e.target.closest("input")) return; open(); });
      tr.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
    });
    if (pick) this.wireBulk(wrap);
    UI.enhanceTables(wrap);
  },

  /** One row: the request and its lines, what it is worth, who raised it, and who it waits for. */
  listRow(r, pick) {
    const waits = this.waitsFor(r);
    return `<tr data-id="${this.esc(r.id)}" tabindex="0" aria-label="Open request ${this.esc(r.id)}">
      ${pick ? `<td data-label="Select"><input type="checkbox" class="pickReq" value="${this.esc(r.id)}" aria-label="Select ${this.esc(r.id)}"></td>` : ""}
      <td>${this.esc(r.title)}${r.priority === "urgent" ? ` ${statusBadge("urgent")}` : ""}
          <div class="cell-muted"><span class="doc-no">${this.esc(r.id)}</span>${r.items > 1 ? ` · ${plural(r.items, "item")}` : ""}</div></td>
      <td class="num" data-label="Amount">${formatCurrency(r.amount)}</td>
      <td data-label="Requested by"><span class="cell-muted">${this.esc(r.requested_by)}</span>${r.owner_name && r.owner_name !== r.requested_by ? `<div class="cell-muted">raised for ${this.esc(r.owner_name)}</div>` : ""}</td>
      <td data-label="Status">${statusBadge(r.status)}${waits ? `<div class="cell-muted">${waits}</div>` : ""}</td>
    </tr>`;
  },

  /** Who the request waits for, in words: the person whose desk it is on, or the step it has reached. */
  waitsFor(r) {
    const status = String(r.status || "").toLowerCase();
    if (status === "pending" || status === "submitted") {
      return r.waiting_for ? `waiting for ${this.esc(r.waiting_for)}` : "waiting for an approver";
    }
    if (status === "draft") return "waiting for the requester to submit it";
    if (status === "returned") return "waiting for the requester to correct it";
    if (status === "approved") return "waiting for a buyer";
    if (status === "rejected") return "nothing will be bought for this request";
    return "";  // cancelled: the badge says it
  },

  /** The no-requests words, by what this person can do from here. */
  emptyWords() {
    const canRaise = Auth.can("request.create");
    const canRun = Auth.can("replenishment.run");
    if (canRaise) {
      return `Next: <a href="#/requisitions/new">raise a new request</a>${canRun ? ", or check the stock levels." : "."}`;
    }
    if (canRun) return "Next: click <strong>Check stock levels</strong> to see what has fallen to its reorder point.";
    return "Stock that falls to its reorder point creates requests automatically.";
  },

  // Select requests in the inbox and approve them together. Each is decided on its own; what is refused is listed.
  wireBulk(wrap) {
    const btn = document.getElementById("bulkApprove");
    const note = document.getElementById("bulkNote");
    const boxes = () => [...wrap.querySelectorAll(".pickReq")];
    const refresh = () => {
      const n = boxes().filter((b) => b.checked).length;
      btn.disabled = !n;
      btn.classList.toggle("btn-primary", n > 0);
      btn.lastChild.textContent = n ? `Approve selected (${n})` : "Approve selected";
      // one primary action: while requests are ticked, approving them is it
      const create = document.getElementById("newRequestBtn");
      if (create) create.classList.toggle("btn-primary", n === 0);
    };
    wrap.querySelectorAll(".pickReq").forEach((b) => b.addEventListener("change", refresh));
    document.getElementById("selAll").addEventListener("change", (e) => { boxes().forEach((b) => { b.checked = e.target.checked; }); refresh(); });
    btn.addEventListener("click", () => {
      const requests = boxes().filter((b) => b.checked).map((b) => b.value);
      if (!requests.length) return;
      UI.confirmInline(btn, {
        question: `Approve ${plural(requests.length, "request")}?`,
        onYes: () => approveAll(requests),
      });
    });
    const approveAll = async (requests) => {
      btn.disabled = true;
      try {
        const res = await API.postJSON("/api/requisitions/bulk-approve", { requests });
        if (!res.ok) { note.textContent = this.failWords(res, "The requests were not approved."); return; }
        const refused = Object.entries(res.data.refused || {});
        if (refused.length) {
          note.textContent = `${res.data.approved.length} approved. Left alone: ${refused.map(([no, why]) => `${no} (${why})`).join("; ")}`;
          setTimeout(() => this.loadList(), 4000);
        } else {
          await this.loadList();  // redraw the rows, keeping the search box and Export on the page
        }
      } catch {
        note.textContent = "The requests could not be approved. Check the connection and try again.";
      } finally {
        btn.disabled = false;
      }
    };
  },

  // The New request screen: pick items from the catalogue, say how many, by when, and where. Saved as a draft.
  /** The stock at a place, for the form's one warning before Save (S18). A refused read simply shows no warning. */
  async loadStock(code) {
    this.stock = new Map();
    this.stockPlace = "";
    if (!code) return;
    const inv = await API.getJSON(`/api/inventory?location=${encodeURIComponent(code)}`).catch(() => null);
    if (!inv) return;
    this.stock = new Map((inv.lines || []).map((line) => [line.item_code, line]));
    this.stockPlace = ((this.formLocations || []).find((l) => l.code === code) || {}).name || code;
  },

  /** The person's own department centre at a place, from the form API (its first matching row). */
  defaultCostCentre(place) {
    return (this.formCostCentres || []).find((c) => c.location_code === place) || null;
  },

  /** The select's options, with the centre at the chosen place picked; no match means the server derives one. */
  costCentreOptions(place) {
    const chosen = this.defaultCostCentre(place);
    const centres = this.formCostCentres || [];
    return `${centres.length ? '<option value="">Choose…</option>' : ""}${centres.map((c) => `<option value="${this.esc(c.code)}"${chosen && c.code === chosen.code ? " selected" : ""}>${this.esc(c.name)} (${this.esc(c.code)})</option>`).join("")}`;
  },

  /** Cost-centre choices for a split stay at the line's delivery place. */
  allocationCostCentreOptions(place) {
    const centres = (this.formCostCentres || []).filter((c) => c.location_code === place);
    return `<option value="">Choose cost centre…</option>${centres.map((c) => `<option value="${this.esc(c.code)}">${this.esc(c.name)} (${this.esc(c.code)})</option>`).join("")}`;
  },

  /** "40 on hand, 120 on order at Plant, Chakan: 10 may not be needed" under the quantity, before Save. */
  availability(row) {
    const box = row.querySelector(".req-avail");
    const item = row.querySelector(".req-item");
    const qty = Number(row.querySelector(".req-qty").value || 0);
    if (!box || !item) return;
    const line = item.value ? this.stock.get(item.value) : null;
    if (!line || !(qty > 0)) {
      box.hidden = true;
      box.textContent = "";
      return;
    }
    const onHand = Number(line.on_hand || 0);
    const onOrder = Number(line.on_order || 0);
    if (onHand + onOrder <= 0) {
      box.hidden = true;
      box.textContent = "";
      return;
    }
    const covered = qty <= onHand + onOrder;
    box.innerHTML = `${this.esc(formatQty(line.on_hand))} on hand, ${this.esc(formatQty(line.on_order))} on order at ${this.esc(this.stockPlace)}.
      ${covered ? `<strong>${this.esc(formatQty(qty))} may not be needed.</strong> Say why it is needed so the approver can judge.` : `Buying ${this.esc(formatQty(qty))}.`}`;
    box.classList.toggle("u-warning", covered);
    box.hidden = false;
  },

  async renderForm(container) {
    const head = `<div class="page-header">${UI.backLink("#/requisitions", "Requests")}<h1>New request</h1>
      <p>Say what you need. It is saved as a draft; you submit it for approval when it is right.</p></div>`;
    container.innerHTML = `${head}${UI.loadingState(3, "Loading the form…")}`;
    let form;
    try {
      form = await API.getJSON("/api/requisition-form");
    } catch (err) {
      if (!document.body.contains(container)) return;
      container.innerHTML = /\((401|403)\)/.test(String(err && err.message))
        ? `${head}${UI.emptyState({ title: "Your role does not raise requests", text: "Requests are raised by the people who need the goods.", icon: "ti-lock", actions: '<a class="btn btn-sm" href="#/requisitions">Back to Requests</a>' })}`
        : `${head}${UI.errorState({ title: "The request form could not load", text: "Reload the page to try again." })}`;
      return;
    }
    if (!document.body.contains(container)) return;
    this.formLocations = form.locations || [];
    this.formCostCentres = form.cost_centres || [];
    this.stock = new Map();
    this.stockPlace = "";
    await this.loadStock(form.location || (this.formLocations[0] || {}).code);
    const itemOptions = `<option value="">Choose an item…</option>${form.items.map((i) => `<option value="${this.esc(i.code)}" data-uom="${this.esc(i.uom || "")}" data-direct-purchase="${i.direct_purchase ? "yes" : "no"}">${this.esc(i.name)} (${this.esc(i.code)})</option>`).join("")}`;
    // the line's own grid: a wide item, a short quantity, its unit and the remove button (no kit class has these widths)
    const canAllocate = Auth.can("request.allocate");
    const row = () => `<div class="req-line u-mb-3">
        <div class="form-grid" style="grid-template-columns:minmax(0,3fr) minmax(80px,1fr) auto auto;">
          <label>Item<select class="req-item">${itemOptions}</select></label>
          <label>Quantity<input class="req-qty" type="number" min="0" step="any" placeholder="Quantity"></label>
          <label>Unit<span class="req-uom cell-muted">\u2014</span></label>
          <button type="button" class="btn btn-ghost btn-sm req-remove" title="Remove this line" aria-label="Remove this line"><i class="ti ti-x" aria-hidden="true"></i></button>
        </div>
        ${canAllocate ? `<details class="req-allocation u-mt-2" hidden>
          <summary>Split across cost centres</summary>
          <div class="cell-muted u-mt-2">Use a full quantity split or percentages totalling 100%. The server checks the total and keeps the rounding.</div>
          <label class="u-mt-2">Split by<select class="req-split-mode"><option value="pct">Percentage</option><option value="qty">Quantity</option></select></label>
          <div class="req-parts u-stack u-mt-2"></div>
          <button type="button" class="btn btn-sm req-add-part u-mt-2">Add cost centre</button>
        </details>` : ""}
        <div class="req-avail cell-muted u-mt-2" role="status" hidden></div>
      </div>`;
    container.innerHTML = `${head}
      <div class="panel">
        <div id="reqLines">${row()}</div>
        <button type="button" class="btn btn-sm" id="addLine"><i class="ti ti-plus" aria-hidden="true"></i>Add another item</button>
        <div class="form-grid u-mt-4">
          <label>Needed by<input id="reqNeed" type="date" value="${this.esc(form.need_by)}"></label>
          <label>Deliver to<select id="reqLoc">${form.locations.length > 1 && !form.location ? '<option value="">Choose…</option>' : ""}${form.locations.map((l) => `<option value="${this.esc(l.code)}"${l.code === form.location ? " selected" : ""}>${this.esc(l.name)}</option>`).join("")}</select></label>
          <label>Cost centre<select id="reqCostCentre">${this.costCentreOptions(form.location)}</select></label>
        </div>
        <div class="form-grid u-mt-3"><label>Why it is needed (optional)<textarea id="reqWhy" rows="2" placeholder="For example: spare for the line 3 repair"></textarea></label></div>
        <div class="form-actions"><button type="button" class="btn btn-primary" id="reqSave">Save as draft</button><a class="btn" href="#/requisitions">Cancel</a></div>
        <div class="note-line" id="reqNote" role="status"></div>
      </div>`;
    const lines = document.getElementById("reqLines");
    const wire = () => {
      lines.querySelectorAll(".req-line").forEach((el) => {
        const item = el.querySelector(".req-item");
        const split = el.querySelector(".req-allocation");
        item.onchange = () => {
          const { uom, directPurchase } = item.selectedOptions[0].dataset;
          el.querySelector(".req-uom").textContent = uom || "\u2014";
          if (split) {
            split.hidden = directPurchase !== "yes";
            if (split.hidden) {
              split.open = false;
              split.querySelector(".req-parts").replaceChildren();
            }
          }
          this.availability(el);
        };
        el.querySelector(".req-qty").oninput = () => this.availability(el);
        el.querySelector(".req-remove").onclick = () => { if (lines.children.length > 1) el.remove(); };
        if (split) {
          const parts = split.querySelector(".req-parts");
          const addPart = () => {
            const mode = split.querySelector(".req-split-mode").value;
            const field = mode === "qty" ? "qty" : "pct";
            const label = mode === "qty" ? "Quantity" : "Percentage";
            parts.insertAdjacentHTML("beforeend", `<div class="form-grid req-part" style="grid-template-columns:minmax(0,2fr) minmax(100px,1fr) auto;">
              <label>Cost centre<select class="req-part-centre">${this.allocationCostCentreOptions(document.getElementById("reqLoc").value)}</select></label>
              <label>${label}<input class="req-part-share" type="number" min="0" step="any" inputmode="decimal" aria-label="${label}"></label>
              <button type="button" class="btn btn-ghost btn-sm req-part-remove" aria-label="Remove cost-centre part">Remove</button>
            </div>`);
            parts.lastElementChild.querySelector(".req-part-remove").onclick = (event) => event.currentTarget.closest(".req-part").remove();
          };
          split.querySelector(".req-add-part").onclick = addPart;
          split.querySelector(".req-split-mode").onchange = () => {
            const old = [...parts.querySelectorAll(".req-part")].map((part) => part.querySelector(".req-part-centre").value);
            parts.innerHTML = "";
            old.forEach((centre) => {
              addPart();
              parts.lastElementChild.querySelector(".req-part-centre").value = centre;
            });
          };
        }
        this.availability(el);
      });
    };
    wire();
    document.getElementById("addLine").onclick = () => { lines.insertAdjacentHTML("beforeend", row()); wire(); };
    document.getElementById("reqLoc").addEventListener("change", async (e) => {
      document.getElementById("reqCostCentre").innerHTML = this.costCentreOptions(e.target.value);
      lines.querySelectorAll(".req-part-centre").forEach((select) => {
        const previous = select.value;
        select.innerHTML = this.allocationCostCentreOptions(e.target.value);
        if ([...select.options].some((option) => option.value === previous)) select.value = previous;
      });
      await this.loadStock(e.target.value);
      lines.querySelectorAll(".req-line").forEach((el) => this.availability(el));
    });
    const save = document.getElementById("reqSave");
    save.onclick = async () => {
      const note = document.getElementById("reqNote");
      note.textContent = "";
      const picked = [...lines.querySelectorAll(".req-line")].map((el) => {
        const line = { item_code: el.querySelector(".req-item").value, qty: el.querySelector(".req-qty").value };
        const parts = el.querySelectorAll(".req-part");
        if (parts.length) {
          const mode = el.querySelector(".req-split-mode").value;
          line.allocation_unit = mode;
          line.allocations = [...parts].map((part) => ({
            cost_centre_code: part.querySelector(".req-part-centre").value,
            [mode]: part.querySelector(".req-part-share").value,
          }));
        }
        return line;
      }).filter((l) => l.item_code || l.qty);
      if (!picked.length) { note.textContent = "Choose at least one item."; return; }
      if (picked.some((l) => !l.item_code || !(Number(l.qty) > 0))) { note.textContent = "Every line needs an item and a quantity above zero."; return; }
      if (picked.some((l) => l.allocations && (l.allocations.length < 2 || l.allocations.some((a) => !a.cost_centre_code || !a[l.allocation_unit]) || new Set(l.allocations.map((a) => a.cost_centre_code)).size !== l.allocations.length))) {
        note.textContent = "Add at least two parts; choose a cost centre and a share for each, using each cost centre once.";
        return;
      }
      const requestLines = picked.map(({ allocation_unit, ...line }) => line);
      save.disabled = true;
      try {
        const res = await API.postJSON("/api/requisitions", {
          lines: requestLines, need_by: document.getElementById("reqNeed").value, location: document.getElementById("reqLoc").value || null,
          reason: document.getElementById("reqWhy").value,
          cost_centre: document.getElementById("reqCostCentre").value || null,
        });
        if (res.ok) {
          // keep every number the save made: a stocked need can make a material request but no purchase request
          const requests = res.data.request_nos || (res.data.id ? [res.data.id] : []);
          const material = res.data.material_request_nos || [];
          const saved = [
            requests.length ? `${plural(requests.length, "request")} ${requests.join(", ")}` : "",
            material.length ? `${plural(material.length, "material request")} ${material.join(", ")}` : "",
          ].filter(Boolean).join("; ");
          const words = `Saved ${saved}.`;
          note.textContent = words;
          UI.toast(words, "success");
          // the store check lives on Material requests, which only the store may open; everyone else follows their request
          const canManage = Auth.can("material.manage");
          window.location.hash = canManage && material.length
            ? "#/material-requests"
            : (requests.length ? `#/requisitions/${encodeURIComponent(requests[0])}` : "#/requisitions");
          return;
        }
        note.textContent = this.failWords(res, "The request was not saved.");
      } catch {
        note.textContent = "The request was not saved. Check the connection and try again.";
      } finally {
        save.disabled = false;
      }
    };
  },

  // Shows what the stock check would create and how each request would be approved, and only does it when the person confirms.
  async previewReplenishment() {
    const panel = document.getElementById("replenishPanel");
    const button = document.getElementById("replenishBtn");
    if (!panel) return;
    panel.innerHTML = `<div class="panel u-mb-3">${UI.loadingState(2, "Checking stock levels…")}</div>`;
    if (button) button.disabled = true;
    try {
      const r = await API.runReplenishment(true);
      if (!document.getElementById("replenishPanel")) return;
      const skipped = Object.entries(r.skipped || {});
      const routes = [
        r.auto_approved ? `${r.auto_approved} approve${r.auto_approved === 1 ? "s" : ""} automatically` : "",
        r.needs_approval ? `${r.needs_approval} need${r.needs_approval === 1 ? "s" : ""} a person's approval` : "",
        r.blocked ? `${r.blocked} cannot be routed` : "",
      ].filter(Boolean).join(", ");
      const blocked = r.requests.filter((q) => q.route_kind === "blocked");
      panel.innerHTML = `
        <div class="panel u-mb-3">
          <div class="panel-title">Stock check</div>
          ${r.requests.length
            ? `<p class="cell-muted u-mt-0 u-mb-2">
                 ${plural(r.line_count, "item")} at or below their reorder point would become
                 ${plural(r.requests.length, "request")}, about ${formatCurrency(r.total_value)} in all.
               </p>
               <p class="cell-muted u-mt-0 u-mb-3">Of these: ${this.esc(routes)}.</p>`
            : `<p class="cell-muted u-mt-0 u-mb-3">Nothing needs ordering right now.</p>`}
          ${blocked.length
            ? `<div class="note-line">${this.esc(blocked[0].route)}. These stay as drafts.</div>`
            : ""}
          ${skipped.length
            ? `<div class="cell-muted u-mb-3">Left out: ${skipped.map(([why, n]) => `${n} — ${this.esc(why)}`).join("; ")}</div>`
            : ""}
          <div class="btn-row">
            ${r.requests.length ? `<button type="button" class="btn btn-primary btn-sm" id="createDraftsBtn"><i class="ti ti-check" aria-hidden="true"></i>Create and submit</button>` : ""}
            <button type="button" class="btn btn-sm" id="closeReplenishBtn">Close</button>
          </div>
        </div>`;
      document.getElementById("closeReplenishBtn").addEventListener("click", () => { panel.innerHTML = ""; });
      const create = document.getElementById("createDraftsBtn");
      if (create) create.addEventListener("click", () => this.createDrafts());
    } catch {
      panel.innerHTML = `<div class="u-mb-3">${UI.callout("warning", "The stock levels could not be checked", "Nothing was created. Try again in a moment.")}</div>`;
    } finally {
      if (button) button.disabled = false;
    }
  },

  async createDrafts() {
    const panel = document.getElementById("replenishPanel");
    panel.innerHTML = `<div class="panel u-mb-3">${UI.loadingState(2, "Creating the requests…")}</div>`;
    try {
      const r = await API.runReplenishment(false);
      if (!document.getElementById("replenishPanel")) return;
      const approved = r.requests.filter((q) => q.outcome === "approved").length;
      const waiting = r.requests.filter((q) => q.outcome === "submitted").length;
      const drafts = r.requests.filter((q) => !q.outcome);
      panel.innerHTML = `<div class="u-mb-3">${UI.callout("success", "", `
        Created ${plural(r.requests.length, "request")}:
        ${approved} approved automatically, ${waiting} waiting for approval${drafts.length ? `, ${drafts.length} left as drafts (${this.esc(drafts[0].submit_error || "")})` : ""}.`)}
      </div>`;
      await this.loadList();
    } catch {
      panel.innerHTML = `<div class="u-mb-3">${UI.callout("danger", "The requests could not be created", "Reload the list to see whether any were made before trying again.")}</div>`;
    }
  },

  ROUTE_LABEL: { contract: "contract", single_source: "single source", emergency: "emergency", reorder: "safe reorder", rfq: "quotes", direct: "direct buy", best_vendor: "best supplier" },

  /** How the line is bought: the route word, and the reason when the route itself does not say it. */
  sourceCell(s) {
    if (!s) return `<span class="cell-muted">\u2014</span>`;
    const waiting = s.agreement === "pending" ? `<div>${UI.pill("purchase manager to agree", "waiting")}</div>` : "";
    const route = s.route ? `<div class="cell-muted">${s.method === "rfq" ? "" : `${this.esc(this.ROUTE_LABEL[s.route] || s.route)} · `}${this.esc(ruleName(s.rule))}${s.min_quotes ? ` · ${plural(s.min_quotes, "quote")}` : ""}</div>` : "";
    const reason = s.reason && !s.route ? `<div class="cell-muted">${this.esc(s.reason)}</div>` : "";
    if (s.method === "contract") return `${UI.pill("Contract", "done")}${waiting}${reason}${route}`;
    if (s.method === "direct") return `${UI.pill(this.ROUTE_LABEL[s.route] || "Direct buy", "done")}${waiting}${reason}${route}`;
    // a regional contract price skipped because the goods go elsewhere (D44) is said in words, not hidden in the details
    const here = /No contract here: [^;]*/.exec(s.reason || "");
    const scoped = here ? `<div class="cell-muted">${this.esc(here[0].replace("No contract here", "no contract here"))}</div>` : "";
    if (s.method === "rfq") return `${UI.pill("quotes", "waiting")}${reason}${scoped}${route}`;
    return `${UI.pill("Buyer to choose", "waiting")}${reason}${route}`;
  },

  /** Where a line stands: ordered, at a supplier, waiting for a buyer, or still to be priced. */
  standCell(l, r) {
    const s = l.source || {};
    if (l.status === "cancelled") return UI.pill("Cancelled", "blocked");
    if (s.po_no) return `${UI.pill("ordered", "done")}<a class="doc-no" href="#/purchase-orders/${this.esc(s.po_no)}">${this.esc(s.po_no)}</a>`;
    if (s.method === "rfq") return `${UI.pill("Quotes waiting", "waiting")}<a class="doc-no" href="#/rfqs/${this.esc(s.rfq_no)}">${this.esc(s.rfq_no)}</a>`;
    if (s.method === "contract" || s.method === "direct") return UI.pill("Ready to order", "info");
    if (s.method) return UI.pill("Waiting for the buyer", "waiting");
    const status = String(r.status || "").toLowerCase();
    if (["approved"].includes(status)) return UI.pill("Price to be found", "waiting");
    if (["pending", "submitted"].includes(status)) return UI.pill("Waiting for approval", "waiting");
    if (status === "draft" || status === "returned") return UI.pill("Not submitted yet", "draft");
    return UI.pill("Closed", "muted");
  },

  /**
   * The one "Why?" for the page: every line's buying route, why it was chosen and every test it ran (D37).
   * The figures are the rule's own; the version is kept with the line.
   */
  routeWhy(r) {
    const sourced = (r.lines || []).filter((l) => l.source && l.source.route);
    if (!sourced.length) return "";
    const rows = [];
    let rule = "";
    sourced.forEach((l) => {
      const s = l.source;
      rule = rule || ruleName(s.rule);
      rows.push([`${l.name}: ${this.ROUTE_LABEL[s.route] || s.route}`, s.reason || ""]);
      (s.checks || []).forEach((c) => rows.push([`${l.name} · ${c.detail}`, c.passed ? "Passed" : "Not met"]));
    });
    return UI.why({ title: "Why each line is bought this way", rule, rows });
  },

  STEP_LABEL: { pending: "Waiting", waiting: "Later", approved: "Approved", rejected: "Rejected", returned: "Returned", cancelled: "Cancelled" },

  /** The facts the approval was decided on: the chain, the rule version, and the one decision bar. */
  approvalCard(r) {
    const a = r.approval || {};
    const steps = a.steps || [];
    const trail = UI.approvalSteps(steps, this.STEP_LABEL);
    const rule = a.rule_code ? `<details class="more"><summary>How this was routed</summary><div class="cell-muted">Approval rule ${this.esc(a.rule_code)}, version ${this.esc(a.rule_version)}. The rule is kept with the request, so the decision can be reproduced later.</div></details>` : "";
    const decision = a.decision
      ? this.esc(String(a.decision).replace(/ under rule [A-Za-z0-9-]+ v\d+/, ""))
      : "Not submitted yet.";
    const may = this.actions(r);
    const note = may.decide
      ? "This request is on your desk. A refusal or a return needs a reason; approving less sends the smaller quantity back through the flow."
      : this.noActionNote(r);
    const buttons = may.decide
      ? [
          `<button type="button" class="btn btn-primary" id="approveBtn"><i class="ti ti-check" aria-hidden="true"></i>Approve</button>`,
          `<button type="button" class="btn" id="lowerBtn" title="Approve a smaller quantity"><i class="ti ti-adjustments" aria-hidden="true"></i>Approve less…</button>`,
          `<button type="button" class="btn" id="returnBtn"><i class="ti ti-arrow-back-up" aria-hidden="true"></i>Return for changes</button>`,
          `<button type="button" class="btn btn-danger" id="rejectBtn"><i class="ti ti-x" aria-hidden="true"></i>Reject</button>`,
        ].join("")
      : "";
    const lower = may.decide ? `<div id="lowerBox" class="u-mt-3" hidden>
      <p class="cell-muted u-mt-0 u-mb-2">Approve less than was asked. A quantity can go down, not up. A reason is needed.</p>
      ${(r.lines || []).filter((l) => l.status !== "cancelled").map((l) => `<div class="u-row-between u-mb-2">
        <span>${this.esc(l.name)}</span>
        <span class="u-row"><label class="sr-only" for="lowerQty-${this.esc(l.line_no)}">Quantity of ${this.esc(l.name)}</label>
        <input id="lowerQty-${this.esc(l.line_no)}" type="number" class="lowerQty u-w-input-sm" data-line="${this.esc(l.line_no)}" min="0.0001" max="${this.esc(l.qty)}" step="any" value="${this.esc(formatQty(l.qty))}">
        <span class="cell-muted">${this.esc(l.uom || "")} of ${this.esc(formatQty(l.qty))}</span></span></div>`).join("")}
      <div class="field"><label for="lowerReason">Reason (required)</label>
      <textarea id="lowerReason" rows="2" placeholder="Why less is approved"></textarea></div>
      <button type="button" class="btn btn-primary btn-sm" id="lowerOk">Approve with these quantities</button>
    </div>` : "";
    return UI.card({
      title: "Approval",
      sub: decision,
      body: `${trail}${rule}${UI.decisionBar({ note, actions: buttons, label: "Your decision on this request" })}${lower}`,
    });
  },

  /**
   * Budget as the server worked it out: the budget, what was used before this request, what it asks, and the share used
   * with it. Every figure is the server's; what is left after is not sent, so it is not shown.
   */
  budgetCards(r) {
    const budgets = ((r.approval || {}).budget || []).filter((b) => b.status !== "unchecked");
    if (!budgets.length) return "";
    return budgets.map((b) => {
      const tone = b.status === "over" ? "danger" : b.status === "warn" ? "warning" : "";
      const facts = [
        ["Budget", formatCurrency(b.budget)],
        ["Used before this request", formatCurrency(b.committed)],
        ["Of which", b.held_by_requests !== undefined ? `${formatCurrency(b.held_by_requests)} held by requests · ${formatCurrency(b.held_by_orders)} by orders · ${formatCurrency(b.spent)} spent` : ""],
        ["This request", formatCurrency(b.requested)],
      ];
      const state = b.status === "over" ? UI.pill(`Over by ${formatCurrency(b.over_by)}`, "blocked") : b.status === "warn" ? UI.pill("Nearly used up", "waiting") : "";
      const used = b.used_pct === null || b.used_pct === undefined ? "" : UI.meter({ label: "Used with this request", value: Number(b.used_pct), max: 100, text: `${b.used_pct}% used`, tone });
      return UI.card({
        title: `Budget account ${this.esc(b.gl_code)}${b.holder ? ` of ${this.esc(b.holder)}` : ""}`,
        sub: this.esc([b.period, b.covers].filter(Boolean).join(" · ")),
        actions: state,
        body: `${used}${UI.facts(facts)}`,
      });
    }).join("");
  },

  /** The approver's tab: the decision first; beside it why it is needed and the budget it is checked against. */
  approvalTab(r) {
    const budget = this.budgetCards(r) || UI.card({ title: "Budget", body: `<p class="cell-muted u-m-0">No budget account was checked for this request.</p>` });
    return `<div class="doc-layout"><div class="doc-main">${this.approvalCard(r)}</div>
      <div class="doc-side u-stack">${this.whyCard(r)}${budget}</div></div>`;
  },

  /** Why the person has no decision to make here, in the server's own flags and words. */
  actions(r) {
    const a = r.approval || {};
    return { decide: !!a.can_act };
  },

  noActionNote(r) {
    const a = r.approval || {};
    const status = String(r.status || "").toLowerCase();
    if (["pending", "submitted"].includes(status)) {
      return a.waiting_for || r.waiting_for
        ? `Waiting for ${this.esc(a.waiting_for || r.waiting_for)} to approve it. You have no decision to make while it waits.`
        : "Waiting for an approver. You have no decision to make while it waits.";
    }
    if (["draft", "returned"].includes(status) && a.can_submit) return "A draft. Submitting it sends it to the approver the rule names; nothing goes to a supplier yet.";
    if (["draft", "returned"].includes(status) && !a.can_submit) return "This request is still its requester's to submit. Your role can read it, but not send it for approval.";
    if (status === "approved" && a.can_source) return "Approved. Use Find suppliers above to ask suppliers for prices, or read the lines as they stand.";
    if (status === "approved" && !a.can_source) return "Approved: a buyer finds the price next. Your role has nothing to decide here.";
    if (["rejected", "cancelled"].includes(status)) return "This request has ended; nothing more can be decided on it.";
    return "Your role has no action on this request now.";
  },

  boughtFor(sources) {
    // a combined line: what it buys for each production order and for stock
    if (!sources || !sources.length) return "";
    const part = (x) => x.stock
      ? `stock ${this.esc(formatQty(x.qty))} ${this.esc(x.uom || "")}`
      : `<a href="#/material-requests">${this.esc(x.order_no)}</a> ${this.esc(formatQty(x.qty))} ${this.esc(x.uom || "")}${x.cancelled ? " (cancelled)" : ""}`;
    return `<div class="bought-for cell-muted">For ${sources.map(part).join(" · ")}</div>`;
  },

  checksPanel(r) {
    const c = r.checks || { lines: [], duplicates: [] };
    const dup = (c.duplicates || []).map((d) => `
      <div class="u-mb-2 ${d.overridden ? "u-muted" : "u-warning"}">
        ${d.likely ? "Likely a repeat" : "Possibly a repeat"} of <a href="#/requisitions/${this.esc(d.other_request)}">${this.esc(d.other_request)}</a>
        (${this.esc(d.other_status)}; ${plural(d.lines.length, "line")} alike)${d.overridden ? ` — gone ahead: “${this.esc(d.override_reason)}”` : ""}
      </div>`).join("");
    const rows = (c.lines || []).filter((l) => l.item_code);
    return UI.card({
      title: "Check before ordering",
      sub: "What is already in stock, asked for, or on the way",
      body: `${dup}${rows.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Item</th><th class="num">On hand</th><th class="num">Other requests</th><th class="num">Ordered, not sent</th><th class="num">On the way</th><th class="num">Suggested to buy</th></tr></thead><tbody>
        ${rows.map((l) => `<tr><td>${this.esc(l.name)}</td><td class="num">${this.esc(formatQty(l.on_hand))}</td><td class="num">${this.esc(formatQty(l.open_requests))}</td><td class="num">${this.esc(formatQty(l.open_po_balance))}</td><td class="num">${this.esc(formatQty(l.inbound))}</td><td class="num"><strong>${this.esc(formatQty(l.suggested_net_qty))}</strong> <span class="cell-muted">${this.esc(l.uom)}</span></td></tr>`).join("")}
      </tbody></table></div>` : UI.emptyState({ title: "The store check found nothing to set aside", text: "Every line goes out to suppliers as it stands.", compact: true })}`,
    });
  },

  // Forward buying (task 13.5): buy more now while the price is low. The figures are the engine's; people decide.
  forwardBuyPanel(r) {
    const of = r.forward_buy_of;
    if (of) {
      return `<p class="cell-muted u-mt-0 u-mb-3">Forward buy FB-${this.esc(of.id)} for <a href="#/requisitions/${this.esc(of.anchor_request_no)}">${this.esc(of.anchor_request_no)}</a>, approved by ${this.esc(of.approved_by)}</p>`;
    }
    const f = r.forward_buy;
    if (!f) return "";
    const b = f.benchmark || {};
    const unit = f.uom || "";
    const state = {
      accepted: `Waiting for ${this.esc(f.approver || "the approver")}`,
      approved: `Approved: <a href="#/requisitions/${this.esc(f.new_request_no)}">${this.esc(f.new_request_no)}</a> for ${this.esc(formatQty(f.accepted_qty))} ${this.esc(unit)}`,
      rejected: `Rejected: ${this.esc(f.decision_reason || "")}`,
      declined: `Declined: ${this.esc(f.decision_reason || "")}`,
      superseded: "Replaced by a newer recommendation",
      lapsed: `No longer recommended (${this.esc(f.lapse_reason || "")})`,
    }[f.status];
    // the buyer's choice and the approver's choice each have their own reason box, so no two fields share an id
    const decide = f.can_decide
      ? `<div class="u-row u-mt-3">
          <label class="field u-mb-0">How much to buy now (${this.esc(unit)})
            <input id="fwdQty" class="u-w-input-sm" type="number" min="1" step="1" max="${this.esc(formatQty(f.qty))}" value="${this.esc(formatQty(f.qty))}"></label>
          <label class="field u-mb-0">Reason (required)
            <input id="fwdReason" class="u-w-input-lg" placeholder="Why the extra quantity is worth holding"></label>
          <button type="button" class="btn btn-sm" id="fwdAccept">Accept</button>
          <button type="button" class="btn btn-sm" id="fwdReject">Reject</button>
        </div>`
      : "";
    const approve = f.can_approve
      ? `<div class="u-row u-mt-3">
          <label class="field u-mb-0">Note, or the reason to decline
            <input id="fwdApproveNote" class="u-w-input-lg" placeholder="What the approver should know"></label>
          <button type="button" class="btn btn-sm" id="fwdApprove">Approve the extra quantity</button>
          <button type="button" class="btn btn-sm" id="fwdDecline">Decline</button>
        </div>`
      : "";
    return UI.card({
      title: "Buy more now while the price is low",
      sub: "The forward-buy rule's working, not an AI estimate",
      body: `<p class="u-mt-0 u-mb-2">${this.esc(f.explanation || "")}</p>
        <div class="table-wrap"><table class="data-table"><thead><tr><th>Month</th><th class="num">Expected price</th><th class="num">Quantity</th><th class="num">Net saving per unit</th></tr></thead><tbody>
          ${(f.months || []).map((m) => `<tr><td>${this.esc(m.month)}</td><td class="num">${formatCurrency(m.expected_price)}</td><td class="num">${this.esc(formatQty(m.qty))} ${this.esc(f.base_uom || unit)}</td><td class="num">${formatCurrency(m.net_per_unit)}</td></tr>`).join("")}
        </tbody></table></div>
        <p class="u-mt-2 u-mb-0">Gross ${formatCurrency(f.gross_saving)} · holding ${formatCurrency(f.holding_cost)} · <strong>net ${formatCurrency(f.net_saving)}</strong></p>
        <p class="cell-muted u-mt-2 u-mb-0">Evidence: ${this.esc(b.source_name || "")} ${formatCurrency(b.price)} a ${this.esc(b.uom || "")} on ${formatDate(b.effective_date)}, verified by ${this.esc(b.verified_by || "")}; trend from ${plural(f.trend_points, "month")} · ${this.esc(ruleName(f.rule))}</p>
        ${state ? `<p class="u-mt-2 u-mb-0"><strong>${state}</strong></p>` : ""}
        ${decide}${approve}
        <p id="fwdNote" class="note-line" role="status"></p>`,
      id: "fwdPanel",
    });
  },

  // Block 6 (D40): a contract fits but the market is lower; the buyer chooses path A or B
  pathCell(l) {
    const rec = l.path_recommendation;
    if (l.path_case !== "waiting" || !rec) return "";
    const words = rec.ai_note
      ? `${this.esc(rec.ai_note)} ${UI.pill("AI wording, checked against the figures", "ai")}`
      : this.esc(rec.summary);
    const can = Auth.can("rfq.create");
    return UI.card({
      title: `${this.esc(l.name)}: contract or quotations`,
      body: `${words}
        ${can ? `<div class="u-row u-mt-2">
          <label class="field u-mb-0">Reason (needed for A)
            <input type="text" class="pathReason u-w-input-lg" data-line="${this.esc(l.line_no)}" placeholder="Why the contract price is still right"></label>
          <button type="button" class="btn btn-sm pathPick" data-line="${this.esc(l.line_no)}" data-path="A">Buy on the contract (A)</button>
          <button type="button" class="btn btn-sm pathPick" data-line="${this.esc(l.line_no)}" data-path="B">Ask for quotes (B)</button>
        </div><p class="pathNote note-line" data-line="${this.esc(l.line_no)}" role="status"></p>` : ""}`,
    });
  },

  pathCards(r) {
    return (r.lines || []).map((l) => this.pathCell(l)).filter(Boolean).join("");
  },

  /** Runs one write from a button: the button waits while it runs, and the server's refusal is said in `noteEl`. */
  async send(btn, path, body, noteEl, fallback) {
    if (btn) btn.disabled = true;
    try {
      const res = await API.postJSON(path, body);
      if (res.ok) return res;
      if (noteEl) noteEl.textContent = this.failWords(res, fallback);
      return res;
    } catch {
      if (noteEl) noteEl.textContent = `${fallback} Check the connection and try again.`;
      return { ok: false, data: {} };
    } finally {
      if (btn && btn.isConnected) btn.disabled = false;
    }
  },

  wirePath(r) {
    document.querySelectorAll(".pathPick").forEach((btn) => btn.addEventListener("click", async () => {
      const line = btn.dataset.line;
      const reason = (document.querySelector(`.pathReason[data-line="${line}"]`) || {}).value || "";
      const note = document.querySelector(`.pathNote[data-line="${line}"]`);
      const res = await this.send(btn, `/api/requests/${encodeURIComponent(r.id)}/lines/${line}/path`, { path: btn.dataset.path, reason }, note, "That choice was not saved.");
      if (res.ok) this.renderDetail(document.getElementById("appContent"), r.id);
    }));
  },

  wireForwardBuy(r) {
    const f = r.forward_buy;
    if (!f) return;
    const go = async (btn, verb, body) => {
      const res = await this.send(btn, `/api/forward-buys/${encodeURIComponent(f.id)}/${verb}`, body, document.getElementById("fwdNote"), "That did not go through.");
      if (res.ok) this.renderDetail(document.getElementById("appContent"), r.id);
    };
    const value = (id) => (document.getElementById(id) || {}).value || "";
    const on = (id, fn) => { const el = document.getElementById(id); if (el) el.addEventListener("click", () => fn(el)); };
    on("fwdAccept", (b) => go(b, "accept", { qty: value("fwdQty"), reason: value("fwdReason") }));
    on("fwdReject", (b) => go(b, "reject", { reason: value("fwdReason") }));
    on("fwdApprove", (b) => go(b, "approve", { note: value("fwdApproveNote") }));
    on("fwdDecline", (b) => go(b, "decline", { reason: value("fwdApproveNote") }));
  },

  /** The reason box's words for each action that needs one: the button, the hint, and the button's tone. */
  REASON_WORDS: {
    reject: ["Reject the request", "Why you are refusing it", "btn-danger"],
    return: ["Return for changes", "What the requester should change", "btn-primary"],
    cancel: ["Cancel the request", "Why it is no longer needed", "btn-danger"],
    submit: ["Submit it anyway", "Why this is not a repeat of the other request", "btn-primary"],
  },

  /** Opens the reason box for `verb`, saying what is being decided and how much. */
  askReason(verb) {
    const r = this.currentRequest || {};
    const [label, hint, tone] = this.REASON_WORDS[verb] || this.REASON_WORDS.reject;
    this.pendingVerb = verb;
    const box = document.getElementById("reasonBox");
    if (!box) return;
    box.hidden = false;
    document.getElementById("reasonWhat").textContent = `${label}: ${r.id}, ${formatCurrency(r.amount)} estimated.`;
    const ok = document.getElementById("reasonOk");
    ok.textContent = label;
    ok.className = `btn btn-sm ${tone}`;
    const text = document.getElementById("reasonText");
    text.placeholder = hint;
    text.focus();
  },

  wireApproval(r) {
    const note = () => document.getElementById("actionNote");
    const act = async (verb, body, btn) => {
      const res = await this.send(btn, `/api/requisitions/${encodeURIComponent(r.id)}/${verb}`, body, note(), "That did not go through.");
      if (res.ok) {
        await this.renderDetail(document.getElementById("appContent"), r.id);
        // submitting, approving and the rest each change who the request waits on: say it in words
        if (["submit", "approve", "withdraw", "return", "reject"].includes(verb)) {
          this.showNext(document.getElementById("reqNext"));
        }
        return;
      }
      if (verb === "submit" && String(res.data.detail || "").includes("looks like a repeat")) {
        this.askReason("submit");  // go ahead only with a reason, which is kept with the request
      }
    };
    const on = (id, fn) => { const el = document.getElementById(id); if (el) el.addEventListener("click", () => fn(el)); };
    on("submitBtn", (b) => act("submit", {}, b));
    on("sourceBtn", (b) => act("source", {}, b));
    on("approveBtn", (b) => UI.confirmInline(b, {
      question: `Approve ${r.id} for ${formatCurrency(r.amount)}?`,
      onYes: () => act("approve", {}, b),
    }));
    on("lowerBtn", () => { const box = document.getElementById("lowerBox"); if (box) box.hidden = !box.hidden; });
    on("lowerOk", (b) => {
      const quantities = {};
      document.querySelectorAll(".lowerQty").forEach((el) => { if (el.value !== "" && Number(el.value) !== Number(el.max)) quantities[el.dataset.line] = el.value; });
      act("approve", { quantities, comment: document.getElementById("lowerReason").value }, b);
    });
    on("remindBtn", async (b) => {
      const res = await this.send(b, `/api/requisitions/${encodeURIComponent(r.id)}/remind-approver`, {}, note(), "The reminder was not sent.");
      const n = note();
      if (n) n.classList.toggle("u-muted", res.ok);
      if (res.ok && n) n.textContent = `${res.data.reminded} has been reminded.`;
    });
    on("returnBtn", () => this.askReason("return"));
    on("rejectBtn", () => this.askReason("reject"));
    on("withdrawBtn", (b) => act("withdraw", {}, b));
    on("cancelReqBtn", () => this.askReason("cancel"));
    on("copyBtn", async (b) => {
      const res = await this.send(b, `/api/requisitions/${encodeURIComponent(r.id)}/copy`, {}, note(), "The request could not be copied.");
      if (res.ok) window.location.hash = `#/requisitions/${encodeURIComponent(res.data.id)}`;
    });
    on("reasonCancel", () => { document.getElementById("reasonBox").hidden = true; });
    on("reasonOk", (b) => act(this.pendingVerb, this.pendingVerb === "submit"
      ? { override_reason: document.getElementById("reasonText").value }
      : { reason: document.getElementById("reasonText").value }, b));
  },

  /** The page head: the title, where it stands, who it waits for, one facts line and at most one primary action. */
  detailHeader(r) {
    const a = r.approval || {};
    const status = String(r.status || "").toLowerCase();
    const waiting = ["pending", "submitted"].includes(status) && (r.waiting_for || a.can_act)
      ? UI.pill(a.can_act ? "Waiting for your decision" : `Waiting for ${r.waiting_for}`, "waiting")
      : "";
    const primary = a.can_submit
      ? `<button type="button" class="btn btn-primary" id="submitBtn"><i class="ti ti-send" aria-hidden="true"></i>Submit for approval</button>`
      : a.can_source
        ? `<button type="button" class="btn btn-primary" id="sourceBtn"><i class="ti ti-search" aria-hidden="true"></i>Find suppliers</button>`
        : "";
    const own = [
      a.can_withdraw ? `<button type="button" class="btn btn-sm" id="withdrawBtn"><i class="ti ti-arrow-back-up" aria-hidden="true"></i>Withdraw</button>` : "",
      a.can_cancel ? `<button type="button" class="btn btn-sm" id="cancelReqBtn"><i class="ti ti-ban" aria-hidden="true"></i>Cancel request</button>` : "",
      a.can_remind ? `<button type="button" class="btn btn-sm" id="remindBtn"><i class="ti ti-bell-ringing" aria-hidden="true"></i>Remind approver</button>` : "",
      a.can_copy ? `<button type="button" class="btn btn-sm" id="copyBtn"><i class="ti ti-copy" aria-hidden="true"></i>Copy as a new request</button>` : "",
    ].join("");
    // NEEDS backend: GET /api/requisitions/{no} sends the place's code only; the name is read from the places list when this person may read it
    const place = r.ship_to_name || (this.placeNames || {})[r.ship_to] || r.ship_to;
    const waits = !waiting && this.waitsFor(r) ? this.waitsFor(r) : "";
    // the detail API sends the stored justification as both `reason` and `description`; its check notes are set apart
    const why = this.splitReason(r.reason || r.description).spoken;
    return `<div class="page-header page-header-row">
      <div>
        ${UI.backLink("#/requisitions", "Requests")}
        <h1>${this.esc(r.title)}</h1>
        ${why ? `<p class="cell-muted u-mt-2 u-mb-2"><span class="u-strong">Why it is needed</span> ${this.esc(why)}</p>` : ""}
        <p class="u-row">
          ${statusBadge(r.status)}${waiting}${waits ? `<strong>${waits.charAt(0).toUpperCase()}${waits.slice(1)}</strong>` : ""}
          <span class="doc-no">${this.esc(r.id)}</span>
          <span>${formatCurrency(r.amount)} estimated</span>
          <span>by <strong>${this.esc(r.requested_by)}</strong></span>
          ${r.owner_name ? `<span>raised for <strong>${this.esc(r.owner_name)}</strong></span>` : ""}
          ${r.ship_to ? `<span>deliver to <strong>${this.esc(place)}</strong></span>` : ""}
          ${r.need_by ? `<span>needed by <strong>${formatDate(r.need_by)}</strong></span>` : ""}
        </p>
      </div>
      <div class="page-actions">${primary}${own}</div>
    </div>`;
  },

  /**
   * The lines and where each stands, full width so no figure wraps: the item with its code, unit estimate and where the
   * estimate came from; the quantity; the line's estimate; how it is bought (the route's one Why sits on the card head);
   * where it stands. Then the forward-buy card and any path choice.
   */
  linesTab(r) {
    const lines = r.lines || [];
    const rows = lines.map((l) => {
      const unit = l.est_price !== null && l.value !== null && l.est_price !== l.value ? `${formatCurrency(l.est_price)} a ${this.esc(l.uom || "unit")}` : "";
      const source = l.est_source ? `estimate from ${this.esc(l.est_source)}` : "";
      const estimate = [unit, source].filter(Boolean).join(", ");
      const ids = [
        l.item_code ? `<span class="doc-no">${this.esc(l.item_code)}</span>` : "",
        !(l.allocations || []).length && l.cost_centre_code ? `cost centre ${this.esc(l.cost_centre_code)}` : "",
        l.item_code ? `<a href="#" class="price-view" data-item="${this.esc(l.item_code)}" data-loc="${this.esc(l.delivery_location || r.ship_to || "")}">prices</a>` : "",
      ].filter(Boolean).join(" · ");
      const allocations = (l.allocations || []).map((part) =>
        `${this.esc(part.cost_centre_code || "Unassigned")}: ${this.esc(formatCurrency(part.amount))}`
      ).join(" · ");
      const ownDate = l.need_by && l.need_by !== r.need_by ? `<div class="cell-muted">needed by ${formatDate(l.need_by)}</div>` : "";
      return `
      <tr>
        <td><div>${this.esc(l.name)}</div>
          ${ids ? `<div class="cell-muted">${ids}</div>` : ""}
          ${allocations ? `<div class="cell-muted">Cost-centre split: ${allocations}</div>` : ""}
          ${estimate ? `<div class="est-source cell-muted">${estimate}</div>` : ""}
          ${ownDate}${this.boughtFor(l.bought_for)}</td>
        <td class="num u-nowrap">${this.esc(formatQty(l.qty))} <span class="cell-muted">${this.esc(l.uom)}</span></td>
        <td class="num u-nowrap">${l.value === null ? (l.est_price === null ? "—" : formatCurrency(l.est_price)) : formatCurrency(l.value)}</td>
        <td>${this.sourceCell(l.source)}</td>
        <td>${this.standCell(l, r)}</td>
      </tr>
      ${l.reason ? `<tr><td colspan="5" class="cell-muted">
        <details class="more"><summary>Where this line came from</summary>${this.esc(l.reason)}</details></td></tr>` : ""}`;
    }).join("");
    const why = this.routeWhy(r);
    const table = UI.card({
      title: "Lines asked for",
      sub: `${plural(lines.length, "line")}, ${formatCurrency(r.amount)} in all`,
      actions: why ? `<span class="u-row"><span class="cell-muted">How each line is bought</span>${why}</span>` : "",
      body: lines.length
        ? `<div class="table-wrap"><table class="data-table">
            <thead><tr><th>Item</th><th class="num">Quantity</th><th class="num">Estimate</th><th>How it is bought</th><th>Where it stands</th></tr></thead>
            <tbody>${rows}</tbody>
          </table></div>`
        : UI.emptyState({ title: "This request has no lines", text: "Add a line before it is submitted for approval.", compact: true }),
    });
    return `<div class="u-stack">${table}${this.forwardBuyPanel(r)}${this.pathCards(r)}<div id="priceViewBox"></div></div>`;
  },

  /** Why it is needed: the person's own words, the check's notes apart from them, and the order it made. */
  whyCard(r) {
    const why = this.splitReason(r.description);
    return UI.card({
      title: "Why it is needed",
      body: `<p class="u-muted u-mt-0 u-mb-3">${this.esc(why.spoken) || "No reason was given."}</p>
        ${why.notes.length ? UI.callout("warning", "A note from the check, not part of the reason",
          why.notes.map((note) => `<p class="u-mt-2 u-mb-0">${this.esc(note)}</p>`).join("")) : ""}
        ${r.purchase_order
          ? `<p class="u-muted u-mb-0">Purchase order: <a href="#/purchase-orders/${this.esc(r.purchase_order.id)}">${this.esc(r.purchase_order.id)}</a> ${statusBadge(r.purchase_order.status)}</p>`
          : ""}`,
    });
  },

  /** What happened: the audit trail for a person with audit.view, and the records this request has made. */
  historyTab(r) {
    const events = [];
    if (r.created_at) events.push({ at: r.created_at, what: `Raised by ${this.esc(r.requested_by)}` });
    ((r.approval || {}).steps || []).forEach((s) => {
      if (!s.acted_at || !s.name) return;
      const word = (this.STEP_LABEL[s.status] || s.status || "").toLowerCase();
      events.push({ at: s.acted_at, what: `${this.esc(word)} by ${this.esc(s.name)}${s.comment ? ` — “${this.esc(s.comment)}”` : ""}` });
    });
    (r.lines || []).forEach((l) => {
      const s = l.source || {};
      if (s.rfq_no) events.push({ what: `Quotation request <a href="#/rfqs/${this.esc(s.rfq_no)}">${this.esc(s.rfq_no)}</a> opened for ${this.esc(l.name)}` });
    });
    if (r.purchase_order) events.push({ what: `Purchase order <a href="#/purchase-orders/${this.esc(r.purchase_order.id)}">${this.esc(r.purchase_order.id)}</a> ${this.esc(r.purchase_order.status)}` });
    const trail = events.length
      ? `<ol class="trace-list">${events.sort((x, y) => (y.at || "").localeCompare(x.at || "")).map((e) => `<li class="trace-entry is-done"><span class="trace-dot" aria-hidden="true"></span>
          <div class="trace-body"><div class="trace-who">${e.what}</div>${e.at ? `<div class="trace-when">${formatDate(e.at)}</div>` : ""}</div></li>`).join("")}</ol>`
      : UI.emptyState({ title: "Nothing has happened yet", text: "The request's steps appear here as it is submitted, approved, quoted and ordered.", compact: true });
    return `${UI.card({ title: "History", sub: "The request's own steps, newest first", body: trail })}
      <div id="reqAudit" class="u-mt-3">${Auth.can("audit.view") ? UI.loadingState(2, "Loading the audit trail…") : ""}</div>`;
  },

  /** The audit trail is an administrator's extra read; the page still works without it. */
  async loadAudit(id) {
    const box = document.getElementById("reqAudit");
    if (!box || !Auth.can("audit.view")) return;
    try {
      const rows = await API.getJSON(`/api/admin/audit?entity=request&entity_id=${encodeURIComponent(id)}&limit=100`);
      if (!document.body.contains(box)) return;
      const words = (action) => String(action || "").replace(/^request\./, "").replace(/[._]/g, " ").replace(/^./, (letter) => letter.toUpperCase());
      box.innerHTML = UI.card({
        title: "Audit trail",
        sub: "Every recorded change to this request",
        body: rows.length ? `<ol class="trace-list">${rows.map((row) => `<li class="trace-entry is-done"><span class="trace-dot" aria-hidden="true"></span>
          <div class="trace-body"><div class="trace-who">${this.esc(words(row.action))}</div>
          <div class="trace-when">${formatDate(row.at)} · ${this.esc(row.actor_id || row.actor_type)}</div>
          ${row.reason ? `<div class="trace-what">${this.esc(row.reason)}</div>` : ""}
          ${row.before || row.after ? `<details class="more"><summary>Changed values</summary><pre class="trace-diff">${this.esc(JSON.stringify({ before: row.before, after: row.after }, null, 2))}</pre></details>` : ""}
        </div></li>`).join("")}</ol>` : UI.emptyState({ title: "No audit entries yet", compact: true }),
      });
    } catch {
      if (document.body.contains(box)) box.innerHTML = UI.callout("warning", "The audit trail could not load", "The request's own steps above are complete; reload to try the audit trail again.");
    }
  },

  /** Place names for the header, read once; a person who may not read the places list sees the code instead. */
  async loadPlaceNames() {
    if (this.placeNames) return;
    try {
      const rows = await API.getJSON("/api/masters/locations");
      this.placeNames = Object.fromEntries((rows || []).map((l) => [l.code, l.name]));
    } catch {
      this.placeNames = {};
    }
  },

  /** True when the person has opened another page or another request since this one was asked for. */
  leftRequest(id, seq) {
    return (seq !== undefined && seq !== this.drawSeq) || !window.location.hash.startsWith(`#/requisitions/${id}`);
  },

  async renderDetail(container, id) {
    if (this.leftRequest(id)) return; // an action that finishes after the person went elsewhere draws nothing
    // an action re-renders this page: stay on the tab the person was reading
    const activeTab = document.querySelector("#reqDetailTabs button.is-active");
    if (this.currentId === id && activeTab) this.tabOf = { id, key: activeTab.dataset.tab };
    else this.tabOf = null;
    container.innerHTML = `<div class="page-header">${UI.backLink("#/requisitions", "Requests")}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>
      <div class="card"><div class="card-body">${UI.loadingState(4, "Loading the request…")}</div></div>`;
    // a slower answer for a request the person has already left must not draw over the one they opened since
    const seq = (this.drawSeq = (this.drawSeq || 0) + 1);
    let r;
    try {
      r = await API.getRequisition(id);
      await this.loadPlaceNames();
    } catch (err) {
      if (!document.body.contains(container) || this.leftRequest(id, seq)) return;
      const missing = /\(404\)/.test(String(err && err.message));
      container.innerHTML = `<div class="page-header">${UI.backLink("#/requisitions", "Requests")}<h1><span class="doc-no">${this.esc(id)}</span></h1></div>${missing
        ? UI.emptyState({ title: "That request could not be found", text: "It may have been mistyped. Open it from the list of requests." })
        : err && err.status === 403
          ? UI.noAccess({ what: "this request", error: err })
          : UI.errorState({ title: "This request could not load", text: "Go back to the list and try again." })}`;
      return;
    }
    if (!document.body.contains(container) || this.leftRequest(id, seq)) return;
    if (r.error) { container.innerHTML = UI.emptyState({ title: "That request could not be found", text: this.esc(r.error) }); return; }
    this.currentId = r.id;
    this.currentRequest = r;
    try {
      this.drawDetail(container, r);
    } catch {
      container.innerHTML = UI.errorState({ title: "This request could not be shown", text: "Go back to the list and try again; if it still fails, tell your administrator." });
    }
  },

  drawDetail(container, r) {
    const a = r.approval || {};
    const waiting = ["pending", "submitted"].includes(String(r.status || "").toLowerCase());
    const tabs = [
      { key: "lines", label: "Lines", count: (r.lines || []).length, html: this.linesTab(r) },
      { key: "approval", label: "Approval and budget", html: this.approvalTab(r) },
      { key: "checks", label: "Checked before ordering", html: this.checksPanel(r) },
      { key: "history", label: "History", html: this.historyTab(r) },
    ];
    const remembered = this.tabOf && this.tabOf.id === r.id ? this.tabOf.key : null;
    const active = remembered || (waiting && a.can_act ? "approval" : "lines");
    container.innerHTML = `
      ${this.detailHeader(r)}
      ${FlowStrip.forRequisition(r)}
      <div id="reqPlanLine"></div>
      <div id="reqNext"></div>
      <div id="actionNote" class="note-line" role="status"></div>
      <div id="reasonBox" class="panel u-mb-3" hidden>
        <p id="reasonWhat" class="u-strong u-mt-0 u-mb-2"></p>
        <div class="field"><label for="reasonText">Reason (required)</label>
          <textarea id="reasonText" rows="2" placeholder="Why you are returning, refusing or cancelling it"></textarea></div>
        <div class="btn-row"><button type="button" class="btn btn-primary btn-sm" id="reasonOk">Confirm</button>
          <button type="button" class="btn btn-sm" id="reasonCancel">Cancel</button></div>
      </div>
      ${UI.tabs("reqDetailTabs", tabs, active)}
    `;
    this.wireApproval(r);
    this.wireForwardBuy(r);
    this.wirePath(r);
    this.loadAudit(r.id);
    // one strip on the page (the request's own flow); the plan line is one sentence, with its number whole
    this.planLine(r.id);
    container.querySelectorAll(".price-view").forEach((link) => link.addEventListener("click", (ev) => { ev.preventDefault(); PriceView.open(document.getElementById("priceViewBox"), link.dataset.item, link.dataset.loc || null); }));
  },
};
