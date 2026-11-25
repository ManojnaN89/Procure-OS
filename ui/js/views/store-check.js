/**
 * Store check: what the system found on the shelf for each material request, waiting for the storekeeper to confirm it.
 * Nothing is set aside and no request is raised until Confirm. A line may be corrected downwards with a reason; a
 * higher figure is a stock count, not this screen.
 */
const StoreCheckView = {
  checks: [],

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  async render(container, params) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Store check</h1>
          <p>What the stock covers for each material request, waiting for you to confirm it</p>
        </div>
      </div>
      <div id="scNote"></div>
      <div id="scNext"></div>
      <div id="scPlan"></div>
      <div id="scBody">${UI.loadingState(3, "Loading the stock checks…")}</div>
    `;
    try {
      this.checks = await API.getJSON("/api/store-checks");
    } catch {
      document.getElementById("scBody").innerHTML = UI.errorState({ title: "The stock checks could not load", text: "Reload the page to try again." });
      return;
    }
    if (params && params.id) await this.detail(params.id);
    else this.list();
  },

  note(html) {
    const box = document.getElementById("scNote");
    if (box) box.innerHTML = html ? `<div class="panel" style="margin-bottom:12px;">${html}</div>` : "";
  },

  list() {
    const box = document.getElementById("scBody");
    if (!box) return;
    if (!this.checks.length) {
      box.innerHTML = `<div class="panel">${UI.emptyState({
        title: "Nothing to confirm",
        text: "A check appears here after an import, a receipt or the morning run.",
        icon: "ti-clipboard-check",
        compact: true,
      })}</div>`;
      return;
    }
    const rows = this.checks
      .map(
        (c) => `<tr>
          <td><a href="#/store-check/${encodeURIComponent(c.no)}">${this.esc(c.no)}</a></td>
          <td>${this.esc(c.order_no)}<div class="cell-muted">${this.esc(c.mr_no)}</div></td>
          <td>${c.short_lines ? UI.pill(`${c.short_lines} short`, "waiting") : UI.pill("all covered", "done")}</td>
          <td>${formatDate(c.as_of)}</td>
          <td>${this.esc(c.trigger)}</td>
        </tr>`,
      )
      .join("");
    box.innerHTML = `<div class="table-wrap"><table class="data-table"><thead><tr><th>Check</th><th>Order</th><th>Short</th><th>As of</th><th>Why</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  },

  async detail(no) {
    let check = this.checks.find((c) => c.no === no);
    if (!check) {
      try {
        const all = await API.getJSON("/api/store-checks");
        check = all.find((c) => c.no === no);
      } catch {
        check = null;
      }
    }
    if (!check) {
      document.getElementById("scBody").innerHTML = `<div class="empty-state">That check is not waiting any more.</div>`;
      return;
    }
    const lines = check.lines
      .map(
        (ln) => `<tr>
          <td>${this.esc(ln.item_code)}<div class="cell-muted" style="font-size:11px;">${this.esc(ln.item_name)}</div></td>
          <td>${this.esc(formatQty(ln.need_qty))} ${this.esc(ln.uom)}</td>
          <td>${formatDate(ln.need_by)}</td>
          <td>${this.esc(formatQty(ln.usable))}${ln.quarantine > 0 ? `<div class="cell-muted" style="font-size:11px;">${this.esc(formatQty(ln.quarantine))} in quarantine</div>` : ""}${ln.blocked > 0 ? `<div class="cell-muted" style="font-size:11px;">${this.esc(formatQty(ln.blocked))} blocked</div>` : ""}</td>
          <td>${this.esc(formatQty(ln.safety))}</td>
          <td>${this.esc(formatQty(ln.free))}</td>
          <td>${this.esc(formatQty(ln.timely))}${ln.late > 0 ? `<div class="cell-muted" style="font-size:11px;">${this.esc(formatQty(ln.late))} late</div>` : ""}</td>
          <td><strong>${this.esc(formatQty(ln.counted_qty ?? ln.from_stock))}</strong>${ln.counted_qty !== null ? `<div class="cell-muted" style="font-size:11px;">counted</div>` : ""}</td>
          <td>${ln.uncovered > 0 ? `<span class="badge badge-waiting">${this.esc(formatQty(ln.uncovered))}</span>` : "0"}</td>
          <td>${ln.counted_qty === null ? `<span class="btn btn-sm" data-correct="${this.esc(ln.mr_line_id)}">Correct</span>` : `<span class="cell-muted" style="font-size:11px;">${this.esc(ln.correction_reason || "")}</span>`}</td>
        </tr>`,
      )
      .join("");
    document.getElementById("scBody").innerHTML = `
      <div class="panel" style="margin-bottom:12px;">
        <div class="panel-title">${this.esc(check.no)} · ${this.esc(check.order_no)} <span class="cell-muted" style="font-weight:var(--weight-medium);">(${this.esc(check.mr_no)})</span></div>
        <p class="cell-muted" style="margin:0 0 10px;">Read on ${formatDate(check.as_of)}. Confirming sets the stock aside and raises the draft request for what is still short.</p>
        <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>Item</th><th>Need</th><th>Needed by</th><th>Usable</th><th>Safety</th><th>Free</th><th>Coming in time</th><th>From stock</th><th>Short</th><th></th></tr></thead>
          <tbody>${lines}</tbody>
        </table>
        </div>
        <div id="scCorrection"></div>
        ${UI.decisionBar({
          note: "Confirming sets this stock aside for the request. Nothing is set aside until you do.",
          label: "Confirm the store check",
          actions: `<button type="button" class="btn" id="scBack">Back</button>
                    <button type="button" class="btn btn-primary" id="scConfirm">Confirm: set this aside</button>`,
        })}
      </div>`;
    document.getElementById("scBack").addEventListener("click", () => Router.go("store-check"));
    document.getElementById("scConfirm").addEventListener("click", () => this.confirm(check.no));
    FlowStrip.planFor("check", check.no, "scPlan");
    document.querySelectorAll("[data-correct]").forEach((el) => {
      el.addEventListener("click", () => this.correctForm(check.no, el.dataset.correct));
    });
  },

  correctForm(no, lineId) {
    const box = document.getElementById("scCorrection");
    box.innerHTML = `
      <div class="panel" style="margin-top:10px;">
        <div class="panel-title">Correct this line downwards</div>
        <p class="cell-muted" style="margin:0 0 8px;font-size:12px;">Only lower than the system figure, with a reason. More stock is a stock count, not this screen.</p>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <input id="scCounted" type="number" min="0" step="0.0001" placeholder="Counted quantity" style="padding:6px;">
          <input id="scWhy" placeholder="Why (required)" style="padding:6px;min-width:280px;">
          <span class="btn btn-sm" id="scCorrectionGo">Save the correction</span>
        </div>
        <div id="scCorrectionErr" style="font-size:12px;color:var(--warning-text);margin-top:6px;"></div>
      </div>`;
    document.getElementById("scCorrectionGo").addEventListener("click", async () => {
      const counted = document.getElementById("scCounted").value;
      const reason = document.getElementById("scWhy").value;
      const res = await API.postJSON(`/api/store-checks/${encodeURIComponent(no)}/lines/${lineId}/correct`, { counted, reason });
      if (!res.ok) {
        document.getElementById("scCorrectionErr").textContent = res.data.detail || "The correction was refused.";
        return;
      }
      await this.render(document.getElementById("appContent"), { id: no });
    });
  },

  async confirm(no) {
    const res = await API.postJSON(`/api/store-checks/${encodeURIComponent(no)}/confirm`, {});
    if (!res.ok) {
      await this.render(document.getElementById("appContent"), { id: no });
      this.note(this.esc(res.data.detail || "The check was not confirmed."));
      return;
    }
    const data = res.data;
    await this.render(document.getElementById("appContent"), {});
    this.note(
      `Confirmed ${this.esc(no)}. Stock set aside: ${Object.entries(data.set_aside || {}).map(([k, v]) => `${this.esc(v)} ${this.esc(k)}`).join(", ") || "nothing"}.` +
        (data.requests && data.requests.length ? ` Draft request: ${data.requests.map((n) => `<a href="#/requisitions/${encodeURIComponent(n)}">${this.esc(n)}</a>`).join(", ")}.` : ""),
    );
    // what happens next, in the server's words, with the button to that screen
    UIFlow.next("check", no, document.getElementById("scNext"));
  },
};
