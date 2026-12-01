/**
 * Material requests: what each production order needs from the store. The store check sets free stock aside (earliest
 * need-by first) and sends what is short for approval; at production start the store issues what is set aside.
 * Every number comes from the server.
 */
const MaterialRequestsView = {
  BADGE: { open: "badge-waiting", issued: "badge-approved", cancelled: "badge-draft" },
  STATUS: { open: "Open", issued: "Issued", cancelled: "Cancelled" },

  WHAT: { qty_down: "less", qty_up: "more", earlier: "earlier", later: "later", cancelled: "cancelled", unit: "unit", basis: "basis", header_qty: "order quantity", reference: "reference" },

  // One change from the ERP in words: "100 -> 60" or "need-by 2026-12-15 -> 2026-12-03" or "cancelled".
  changeWords(c) {
    if (c.what.includes("cancelled")) return "cancelled";
    const parts = [];
    if (c.before.qty !== c.after.qty) parts.push(`${this.esc(formatQty(c.before.qty))} -> ${this.esc(formatQty(c.after.qty))}`);
    if (c.before.need_by !== c.after.need_by && c.after.need_by) parts.push(`need-by ${UI.date(c.before.need_by)} -> ${UI.date(c.after.need_by)}`);
    return parts.join(", ") || c.what.map((w) => this.WHAT[w] || w).join(", ");
  },

  // What a change did: requests cut, cancelled, dates moved, cases for the buyer or the store.
  changeEffects(c) {
    const req = (n) => `<a href="#/requisitions/${encodeURIComponent(n)}">${this.esc(n)}</a>`;
    const out = [];
    const released = Object.entries(c.released || {});
    if (released.length) out.push(`released ${released.map(([k, v]) => `${this.esc(formatQty(v))} ${this.esc(k)}`).join(", ")}`);
    (c.requests_cut || []).forEach((x) => out.push(`${req(x.request_no)} line ${this.esc(x.line_no)} ${this.esc(formatQty(x.qty_before))} -> ${this.esc(formatQty(x.qty_after))}`));
    (c.requests_cancelled || []).forEach((n) => out.push(`${req(n)} cancelled`));
    (c.need_by_moved || []).forEach((x) => out.push(`${req(x.request_no)} line ${this.esc(x.line_no)} need-by ${UI.date(x.to)}`));
    (c.cases || []).forEach((x) => out.push(`<a href="#/exceptions">case for ${this.esc(x.assignee)}</a> (${this.esc(x.doc_no)}), due ${UI.date(x.due_at.slice(0, 10))}`));
    if (c.store_check) out.push("store check run again");
    return out.join("; ");
  },

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  async render(container, { case: caseKey } = {}) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Material Requests</h1>
        </div>
      </div>
      <div id="mrAction"></div>
      <div id="mrNote"></div>
      <div id="mrList">${UI.loadingState(3, "Loading the material requests…")}</div>
    `;
    await this.load();
    if (caseKey) {
      const note = container.querySelector("#mrNote");
      try {
        const held = await API.getJSON(`/api/material-requests/autopilot-hold?case_key=${encodeURIComponent(caseKey)}`);
        const items = held.items.map((item) => `<li>${this.esc(item)}</li>`).join("");
        if (note?.isConnected) this.note(`${this.esc(held.message)} ${this.esc(held.next_step)}<ul>${items}</ul>`);
      } catch (error) {
        if (note?.isConnected) this.note(this.esc(error.detail || "The hold could not be loaded."));
      }
    }
  },

  async load() {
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
    const list = document.getElementById("mrList");
    if (!list) return; // the person has already gone to another page
    const action = document.getElementById("mrAction");
    const open = data.requests.filter((r) => r.status === "open");
    action.innerHTML = (data.can_manage && open.length) || data.can_import
      ? `<div class="filter-bar">
           ${data.can_manage && open.length ? `<button type="button" class="btn btn-primary btn-sm" id="mrCheck">Run store check</button>
           <span class="cell-muted">Sets free stock aside, earliest need-by first, and sends what is short for approval.</span>` : ""}
           ${data.can_import ? `<button type="button" class="btn btn-sm" id="mrLoad">Load from the ERP</button>` : ""}
         </div>`
      : "";
    const check = document.getElementById("mrCheck");
    if (check) check.addEventListener("click", () => this.runCheck());
    const load = document.getElementById("mrLoad");
    if (load) load.addEventListener("click", () => this.loadForm());
    if (!data.requests.length) {
      list.innerHTML = `<div class="panel">${UI.emptyState({
        title: "No material requests yet",
        text: "They are made when production orders are loaded from the ERP.",
        icon: "ti-clipboard-list",
        actions: data.can_import ? `<button type="button" class="btn btn-primary" id="mrEmptyLoad">Load from the ERP</button>` : "",
      })}</div>`;
      const emptyLoad = document.getElementById("mrEmptyLoad");
      if (emptyLoad) emptyLoad.addEventListener("click", () => this.loadForm());
      return;
    }
    this.requests = data.requests;
    const cards = (keep) => data.requests.map((r, i) => (keep(r) ? this.card(r, i, data.can_manage) : "")).join("");
    const closed = data.requests.length - open.length;
    const short = open.filter((r) => r.lines.some((l) => Number(l.short) !== 0)).length;
    const ready = open.filter((r) => r.lines.some((l) => Number(l.reserved_qty) !== 0)).length;
    // chips narrow the open requests to one job: what is short, or what can be issued now
    const chips = open.length
      ? `<div class="filter-bar" role="group" aria-label="Filter the open requests">
          ${[["all", "All", open.length], ["short", "Something short", short], ["ready", "Ready to issue", ready]].map(([key, label, n]) =>
            `<button type="button" class="chip${key === "all" ? " is-on" : ""}" data-mr-filter="${key}" aria-pressed="${key === "all"}">${label} <span class="cell-muted">${n}</span></button>`).join("")}
        </div>`
      : "";
    list.innerHTML = UI.tabs("mrTabs", [
      { key: "open", label: "Open", count: open.length, hot: short > 0, html: chips + cards((r) => r.status === "open") },
      { key: "closed", label: "Issued and cancelled", count: closed, html: cards((r) => r.status !== "open") },
    ], "open");
    list.querySelectorAll("[data-mr-filter]").forEach((chip) => chip.addEventListener("click", () => {
      const key = chip.dataset.mrFilter;
      list.querySelectorAll("[data-mr-filter]").forEach((el) => {
        el.classList.toggle("is-on", el === chip);
        el.setAttribute("aria-pressed", String(el === chip));
      });
      list.querySelectorAll("section.panel[data-open]").forEach((panel) => {
        panel.hidden = key !== "all" && panel.dataset[key] !== "1";
      });
    }));
    list.querySelectorAll("[data-mr]").forEach((b) => {
      b.addEventListener("click", () => this.act(b.dataset.mr, this.requests[Number(b.dataset.i)]));
    });
    list.querySelectorAll("[data-explain]").forEach((b) => {
      b.addEventListener("click", () => this.explain(this.requests[Number(b.dataset.explain)], b));
    });
    list.querySelectorAll("[data-safety]").forEach((b) => {
      const [i, n] = b.dataset.safety.split(":");
      b.addEventListener("click", () => this.useSafety(this.requests[Number(i)], Number(n), b));
    });
  },

  card(r, i, canManage) {
    const anySetAside = r.lines.some((l) => Number(l.reserved_qty) !== 0);
    const lacking = r.lines.some((l) => l.status === "open" && (Number(l.short) !== 0 || Number(l.at_risk_qty) !== 0));
    // one primary action: issue what is set aside; Explain and Cancel stay quiet and Cancel asks for a reason first
    const buttons = (r.status === "open" && lacking ? `<button type="button" class="btn btn-sm btn-ghost" data-explain="${i}"><i class="ti ti-sparkles" aria-hidden="true"></i>Explain</button>` : "")
      + (canManage && r.status === "open"
        ? `${anySetAside ? `<button type="button" class="btn btn-sm btn-primary" data-mr="issue" data-i="${i}">Issue for production</button>` : ""}
         <button type="button" class="btn btn-sm btn-ghost" data-mr="cancel" data-i="${i}">Cancel</button>`
        : "");
    // a long request is folded to its one-line status; a short one shows its lines straight away
    const folded = r.lines.length > 5;
    const status = UI.pill(this.STATUS[r.status] || r.status, r.status === "issued" ? "done" : r.status === "open" ? "waiting" : "muted");
    return `
      <section class="panel"${r.status === "open" ? ` data-open="1" data-short="${r.lines.some((l) => Number(l.short) !== 0) ? 1 : 0}" data-ready="${anySetAside ? 1 : 0}"` : ""}>
        <div class="card-head-row">
          <div>
            <h2 class="panel-title">${this.esc(r.no)}${r.order_no && r.order_no !== r.no ? ` <span class="cell-muted">·</span> ${this.esc(r.order_no)}` : ""}${r.source_kind === "mrp" ? ` <span class="cell-muted">· MRP plan</span>` : r.product_code ? ` <span class="cell-muted">(${this.esc(r.product_code)})</span>` : ""}</h2>
            <p class="card-sub">Need by ${UI.date(r.need_by)} · ${status}${r.at_risk ? ` ${UI.pill("At risk", "waiting")}` : ""}</p>
            <p class="mr-status u-mt-2">${this.statusLine(r, anySetAside)}</p>
          </div>
          <div class="card-actions">${Auth.can("track.view") ? TrackView.link(r.no) : ""}${buttons}</div>
        </div>
        ${(r.changes || []).map((c) => `<p class="cell-muted">Changed on ${UI.date(c.at.slice(0, 10))}: ${this.changeWords(c)}</p>`).join("")}
        ${r.cancel_reason ? `<p class="cell-muted">Cancelled: ${this.esc(r.cancel_reason)}</p>` : ""}
        <div id="mrExplain${i}">${r.explanation ? this.explanationHtml(r.explanation) : ""}</div>
        ${folded ? `<details class="more"><summary>Show the ${plural(r.lines.length, "line")}</summary>` : ""}
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th scope="col">Item</th><th scope="col" class="num">Needed</th><th scope="col" class="num">Set aside</th><th scope="col" class="num">Issued</th><th scope="col" class="num">Short</th><th scope="col">Asked for</th></tr></thead>
            <tbody>
              ${r.lines.map((l) => `
                <tr>
                  <td>${this.esc(l.item_name)}<div class="cell-muted">${this.esc(l.item_code)}</div></td>
                  <td class="num">${this.esc(formatQty(l.need_qty))} <span class="cell-muted">${this.esc(l.uom)}${l.basis === "net" ? " net" : ""}</span></td>
                  <td class="num">${this.esc(formatQty(l.reserved_qty))}</td>
                  <td class="num">${this.esc(formatQty(l.issued_qty))}</td>
                  <td class="num">${Number(l.short) === 0 ? `<span class="cell-muted">0</span>` : `<strong>${this.esc(formatQty(l.short))}</strong>`}${Number(l.at_risk_qty) !== 0 ? `<div class="cell-muted">${this.esc(formatQty(l.at_risk_qty))} covered only by late supply</div>` : ""}${canManage && r.status === "open" && (l.causes || []).includes("safety_stock") ? `<div><button type="button" class="btn btn-sm" data-safety="${i}:${l.line_no}">Use safety stock</button></div>` : ""}</td>
                  <td class="cell-muted">${this.askedFor(l)}${l.last_rejected ? `<div>${this.esc(l.last_rejected)} was rejected: not bought again until the store check is run</div>` : ""}</td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>
        ${folded ? `</details>` : ""}
      </section>`;
  },

  /** One sentence on what the request needs from the store, in counts only. */
  statusLine(r, anySetAside) {
    const n = r.lines.length;
    if (r.status === "issued") return `<span class="cell-muted">Issued: ${plural(n, "line")}.</span>`;
    if (r.status === "cancelled") return `<span class="cell-muted">Cancelled.</span>`;
    const short = r.lines.filter((l) => Number(l.short) !== 0).length;
    const late = r.lines.filter((l) => Number(l.at_risk_qty) !== 0).length;
    if (short) return `<strong>${plural(short, "line")} short · ${n} total</strong>${anySetAside ? " The rest can be issued now." : ""}`;
    if (late) return `<strong>${plural(late, "line")} covered only by supply that comes late.</strong>`;
    return anySetAside ? "All lines are covered. Ready to issue." : "Nothing is set aside yet; the store check does that.";
  },

  // What is still coming for a line: each document with its date, and whether it comes in time.
  askedFor(l) {
    if (Number(l.requested_qty) === 0) return "—";
    const link = (s) => s.doc_type === "po" ? `#/purchase-orders/${encodeURIComponent(s.doc_no)}`
      : s.doc_type === "rfq" ? `#/rfqs/${encodeURIComponent(s.doc_no)}` : `#/requisitions/${encodeURIComponent(s.doc_no)}`;
    const when = { promised: "promised", need_by: "due", today: "overdue, counted as" };
    if (!(l.supply || []).length) {
      return `${this.esc(formatQty(l.requested_qty))} on ${l.requests.map((n) => `<a href="#/requisitions/${encodeURIComponent(n)}">${this.esc(n)}</a>`).join(", ")}`;
    }
    return l.supply.map((s) => `${this.esc(formatQty(s.qty))} on <a href="${link(s)}">${this.esc(s.doc_no)}</a>, ${when[s.date_kind] || ""} ${UI.date(s.date)}${s.timely ? "" : " (late)"}`).join("<br>");
  },

  explanationHtml(e) {
    if (e.status === "off") return `<p class="cell-muted">Explanations are switched off. The figures are in the table.</p>`;
    if (e.status !== "accepted") {
      const facts = (e.facts || []).map((f) => `${this.esc(f.item_code)}: needs ${this.esc(formatQty(f.need))}, set aside ${this.esc(formatQty(f.set_aside))}, in time ${this.esc(formatQty(f.timely))}, late ${this.esc(formatQty(f.late))}, at risk ${this.esc(formatQty(f.at_risk))}, short ${this.esc(formatQty(f.short))} (${(f.causes || []).map((c) => this.esc(c.replace(/_/g, " "))).join(", ")})`);
      return `<div class="cell-muted">The figures, without an explanation:${facts.length ? `<br>${facts.join("<br>")}` : ""}</div>`;
    }
    return `<div class="ai-card" role="note">
      <i class="ti ti-sparkles" aria-hidden="true"></i>
      <div class="ai-card-body">
        <div class="ai-card-head"><strong>The assistant's reading</strong>${UI.pill("Written by the assistant", "ai", { dot: false })}</div>
        <div class="ai-card-text">${this.esc(e.summary)}${(e.lines || []).map((ln) => `<div class="cell-muted">Line ${this.esc(ln.line_no)}: ${this.esc(ln.text)}</div>`).join("")}</div>
        <div class="ai-card-evidence">The figures are from the store check; the words are the assistant's.</div>
      </div>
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
      if (box) box.innerHTML = res.ok ? this.explanationHtml(res.data) : `<p class="cell-muted">${this.esc(res.data.detail || "That did not work.")}</p>`;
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
    cell.innerHTML = `<label class="field">Why safety stock is needed (required)<input autocomplete="off"></label>
      <button type="button" class="btn btn-sm">Ask</button><div class="field-error" role="alert"></div>`;
    const input = cell.querySelector("input");
    const ask = cell.querySelector(".btn");
    const err = cell.querySelector(".field-error");
    input.focus();
    ask.addEventListener("click", async () => {
      err.textContent = "";
      if (!input.value.trim()) { err.textContent = "Say why the safety stock is needed."; return; }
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
      if (res.ok) cell.textContent = `Sent to ${res.data.approver_hint || "the manager"}`;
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
      return;
    }
    const proposals = [...(res.data.proposals || []), ...(res.data.pending || [])];
    const held = (res.data.held || []).map((h) =>
      `${this.esc(h.message)} <a href="#/material-requests?case=${encodeURIComponent(h.case_key)}">View case</a>`);
    const counts = proposals
      .map((p) => `${this.esc(p.order_no)}: <a href="#/store-check/${encodeURIComponent(p.no)}">${this.esc(p.no)}</a>${p.short ? `, ${plural(p.short, "line")} short` : ", all covered"}`)
      .join("<br>");
    const workedOut = proposals.length
      ? `Store check worked out. Nothing is set aside and nothing is bought until the storekeeper confirms it:<br>${counts}`
      : "";
    this.note([workedOut, ...held].filter(Boolean).join("<br>") || "Store check worked out. Nothing new to look at.");
    await this.load();
  },

  // Step 1: the ERP's production orders (and their component lines, sales orders, demand plan) as a CSV or Excel file.
  async loadForm() {
    const box = document.getElementById("mrAction");
    if (!box) return;
    let kinds = [];
    try {
      kinds = await API.getJSON("/api/demand/kinds");
    } catch {
      this.note("Couldn't load the kinds of ERP file.");
      return;
    }
    if (!kinds.length) {
      this.note("No kind of ERP file is set up for this company, so nothing can be loaded here.");
      return;
    }
    box.innerHTML = `
      <div class="panel">
        <div class="panel-title">Load from the ERP</div>
        <p class="cell-muted">Upload a CSV or Excel file.</p>
        <div class="form-grid">
          <label class="field">Kind of file
            <select id="mrKind">${kinds.map((k) => `<option value="${this.esc(k.kind)}">${this.esc(k.title)}</option>`).join("")}</select>
          </label>
          <label class="field">The ERP's file
            <input type="file" id="mrFile" accept=".csv,.xlsx">
          </label>
        </div>
        <div class="form-actions">
          <button type="button" class="btn btn-primary btn-sm" id="mrLoadGo">Load the file</button>
          <button type="button" class="btn btn-sm" id="mrBack">Back</button>
        </div>
        <div id="mrErr" class="field-error" role="alert"></div>
      </div>`;
    document.getElementById("mrBack").addEventListener("click", () => this.load());
    document.getElementById("mrLoadGo").addEventListener("click", async () => {
      const input = document.getElementById("mrFile");
      const file = input.files[0];
      const err = document.getElementById("mrErr");
      err.textContent = "";
      if (!file) { err.textContent = "Choose the file first."; return; }
      const go = document.getElementById("mrLoadGo");
      const form = new FormData();
      form.append("file", file);
      const { ok, data: body } = await API.demandUpload(document.getElementById("mrKind").value, form, {
        inputs: [input], buttons: [go],
      });
      if (!ok) { err.textContent = body.detail || "The file was not loaded."; return; }
      const left = (body.rejected || []).map((p) => `line ${this.esc(p.line)}: ${this.esc(p.reason)}`);
      const changes = (body.changes || []).map((c) => {
        const effects = this.changeEffects(c);
        return `${this.esc(c.doc_no)}${c.item_code ? ` ${this.esc(c.item_code)}` : ""}: ${this.changeWords(c)}${effects ? `; ${effects}` : ""}`;
      });
      const said = String(body.summary || "the file was loaded");
      this.note(`${this.esc(said.charAt(0).toUpperCase() + said.slice(1))}.${(body.material_requests || []).length ? `<br>New material requests: ${body.material_requests.map((n) => this.esc(n)).join(", ")}.` : ""}${changes.length ? `<br>Changed: ${changes.length}<br>${changes.join("<br>")}` : ""}${(body.warnings || []).length ? `<br>${body.warnings.map((w) => this.esc(w)).join("<br>")}` : ""}${left.length ? `<br>Left out: ${left.join("; ")}` : ""}`);
      await this.load();
    });
  },

  act(kind, r) {
    const box = document.getElementById("mrAction");
    if (!box) return;
    const issue = kind === "issue";
    box.innerHTML = `
      <div class="panel">
        <div class="panel-title">${issue ? "Issue for production" : "Cancel"}: ${this.esc(r.no)} (${this.esc(r.order_no)})</div>
        <p class="cell-muted">${issue
          ? "Everything set aside for this order is issued. What is still short stays on the request until it arrives."
          : "The stock set aside goes back to the shelf. Purchase requests not yet with the buyer are cut; the buyer gets a case for anything already ordered or asked for."}</p>
        ${issue ? "" : `<label class="field">Why it is cancelled (required)<input id="mrWhy" autocomplete="off" required></label>`}
        <div class="form-actions">
          <button type="button" class="btn btn-primary btn-sm" id="mrSave">${issue ? "Issue what is set aside" : "Cancel the request"}</button>
          <button type="button" class="btn btn-sm" id="mrBack">Back</button>
        </div>
        <div id="mrErr" class="field-error" role="alert"></div>
      </div>`;
    document.getElementById("mrBack").addEventListener("click", () => this.load());
    const save = document.getElementById("mrSave");
    save.addEventListener("click", async () => {
      const err = document.getElementById("mrErr");
      err.textContent = "";
      const reason = issue ? "" : document.getElementById("mrWhy").value.trim();
      if (issue) {
        const setAside = r.lines.filter((l) => Number(l.reserved_qty) !== 0)
          .map((l) => `${formatQty(l.reserved_qty)} ${l.item_code}`).join(", ");
        if (!window.confirm(`Issue ${setAside || "the set-aside stock"} to ${r.order_no}? This moves it out of the store and cannot be undone here.`)) return;
      } else {
        if (!reason) { err.textContent = "Say why the request is cancelled."; return; }
        if (!window.confirm(`Cancel ${r.no} (${r.order_no})? Its set-aside stock goes back to the shelf and this cannot be undone.`)) return;
      }
      save.disabled = true;
      let res;
      try {
        res = issue
          ? await API.postJSON(`/api/material-requests/${encodeURIComponent(r.no)}/issue`, {})
          : await API.postJSON(`/api/material-requests/${encodeURIComponent(r.no)}/cancel`, { reason });
      } catch {
        res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
      } finally {
        save.disabled = false;
      }
      if (!res.ok) {
        err.textContent = res.data.detail || "That did not work.";
        return;
      }
      this.note(issue
        ? `Issued: ${Object.entries(res.data.issued || {}).map(([k, v]) => `${this.esc(k)} ${this.esc(formatQty(v))}`).join(", ")}.`
        : `${this.esc(r.no)} cancelled; its stock is free again.${(res.data.requests_cancelled || []).length ? ` Cancelled ${this.esc(res.data.requests_cancelled.join(", "))}.` : ""}${(res.data.cases || []).length ? ` The buyer has ${plural(res.data.cases.length, "case")} for ${this.esc((res.data.purchase_requests_left || []).join(", "))}.` : ""}`);
      await this.load();
    });
  },
};
