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

  triggerWords(value) {
    const words = {
      change: "Demand changed",
      job: "Morning run",
      manual: "Run by the store",
      check: "Store check",
      event: "Stock changed",
      import: "ERP import",
      schedule: "Scheduled run",
    };
    return words[value] || value || "—";
  },

  async render(container, params) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Stock Checks</h1>
        </div>
      </div>
      <div id="scNote"></div>
      <div id="scNext"></div>
      <div id="scPlan"></div>
      <div id="scBody"></div>
    `;
    await this.reload(params && params.id);
  },

  /** Read the waiting checks again and draw the list or one check; the header, note and next box stay. */
  async reload(id) {
    const box = document.getElementById("scBody");
    if (!box) return;
    box.innerHTML = UI.loadingState(3, id ? "Loading the stock check…" : "Loading the stock checks…");
    try {
      this.checks = await API.getJSON("/api/store-checks");
    } catch (error) {
      const gone = document.getElementById("scBody");
      if (!gone) return;
      gone.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "stock checks", error })
        : UI.errorState({ title: "The stock checks could not load", text: (error && error.detail) || "Reload the page to try again." });
      return;
    }
    if (!document.getElementById("scBody")) return; // the person has already gone to another page
    if (id) this.detail(id);
    else this.list();
  },

  note(html) {
    const box = document.getElementById("scNote");
    if (box) box.innerHTML = html ? `<div class="panel" role="status">${html}</div>` : "";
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
    const short = this.checks.filter((check) => check.short_lines > 0);
    const covered = this.checks.filter((check) => check.short_lines === 0);
    box.innerHTML = [
      this.checkTable("Waiting for Confirmation", short),
      this.checkTable("Fully Covered", covered, "Open a check to confirm the stock allocation."),
    ].join("");
  },

  checkTable(title, checks, note = "") {
    if (!checks.length) return "";
    const rows = checks
      .map(
        (c) => `<tr>
          <td><a class="doc-no" href="#/store-check/${encodeURIComponent(c.no)}">${this.esc(c.no)}</a></td>
          <td>${this.esc(c.order_no)}<div class="cell-muted">${this.esc(c.mr_no)}</div></td>
          <td>${c.short_lines ? UI.pill(`${plural(c.short_lines, "line")} short`, "waiting") : UI.pill("All covered", "done")}</td>
          <td>${UI.date(c.as_of)}</td>
          <td>${this.esc(this.triggerWords(c.trigger))}</td>
        </tr>`,
      )
      .join("");
    return UI.card({
      title,
      sub: [plural(checks.length, "check"), note].filter(Boolean).join(" · "),
      body: `<div class="table-wrap"><table class="data-table"><thead><tr><th scope="col">Check</th><th scope="col">Order</th><th scope="col">Short</th><th scope="col">As of</th><th scope="col">Why</th></tr></thead><tbody>${rows}</tbody></table></div>`,
    });
  },

  detail(no) {
    const check = this.checks.find((c) => c.no === no);
    if (!check) {
      const box = document.getElementById("scBody");
      if (box) box.innerHTML = `<div class="panel">${UI.emptyState({
        title: "That check is not waiting any more",
        text: "Open Store checks to pick one that still needs confirmation.",
        icon: "ti-clipboard-check",
        actions: `<a class="btn btn-primary" href="#/store-check">Store checks</a>`,
      })}</div>`;
      return;
    }
    const lines = check.lines
      .map(
        (ln) => `<tr>
          <td>${this.esc(ln.item_name || ln.item_code)}<div class="cell-muted"><span class="doc-no">${this.esc(ln.item_code)}</span></div></td>
          <td class="num">${this.esc(formatQty(ln.need_qty))} <span class="cell-muted">${this.esc(ln.uom)}</span></td>
          <td>${UI.date(ln.need_by)}</td>
          <td class="num">${this.esc(formatQty(ln.usable))}${Number(ln.quarantine) > 0 ? `<div class="cell-muted">${this.esc(formatQty(ln.quarantine))} in quarantine</div>` : ""}${Number(ln.blocked) > 0 ? `<div class="cell-muted">${this.esc(formatQty(ln.blocked))} blocked</div>` : ""}</td>
          <td class="num">${this.esc(formatQty(ln.safety))}</td>
          <td class="num">${this.esc(formatQty(ln.free))}</td>
          <td class="num">${this.esc(formatQty(ln.timely))}${Number(ln.late) > 0 ? `<div class="cell-muted">${this.esc(formatQty(ln.late))} late</div>` : ""}</td>
          <td class="num"><strong>${this.esc(formatQty(ln.counted_qty ?? ln.from_stock))}</strong>${ln.counted_qty !== null ? `<div class="cell-muted">counted</div>` : ""}</td>
          <td class="num">${Number(ln.uncovered) > 0 ? UI.pill(formatQty(ln.uncovered), "waiting", { dot: false }) : `<span class="cell-muted">0</span>`}</td>
          <td>${ln.counted_qty === null ? `<button type="button" class="btn btn-sm" data-correct="${this.esc(ln.mr_line_id)}">Correct</button>` : `<span class="cell-muted">${this.esc(ln.correction_reason || "")}</span>`}</td>
        </tr>`,
      )
      .join("");
    document.getElementById("scBody").innerHTML = `
      <section class="panel">
        ${UI.backLink("#/store-check", "Store checks")}
        <div class="card-head-row">
          <div>
            <h2 class="panel-title">${this.esc(check.no)} <span class="cell-muted">·</span> ${this.esc(check.order_no)} <span class="cell-muted">(${this.esc(check.mr_no)})</span></h2>
            <p class="card-sub">Read on ${UI.date(check.as_of)} · ${UI.pill("Waiting for you", "waiting")}${check.department ? ` · ${this.esc(check.department)}` : ""}${check.location_name ? ` · ${this.esc(check.location_name)}` : ""}</p>
          </div>
          <div class="card-actions">${UI.why({
            title: "How the stock check is worked out",
            rule: check.rule_version ? UI.ruleWords(check.rule_version) : "",
            rows: [
              ["Free", "Usable − already set aside − safety stock"],
              ["Coming in time", "Supply that will be usable by the need-by, after the receiving buffer"],
              ["From stock", "What this check can set aside now"],
            ],
            note: "The figures are calculated by the store check; the storekeeper may lower a line with a reason.",
          })}</div>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th scope="col">Item</th><th scope="col" class="num">Need</th><th scope="col">Needed by</th><th scope="col" class="num">Usable</th><th scope="col" class="num">Safety</th><th scope="col" class="num">Free</th><th scope="col" class="num">Coming in time</th><th scope="col" class="num">From stock</th><th scope="col" class="num">Short</th><th scope="col"><span class="sr-only">Actions</span></th></tr></thead>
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
        <div id="scConfirmErr" class="field-error" role="alert"></div>
      </section>`;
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
      <div class="panel">
        <div class="panel-title">Correct this line downwards</div>
        <p class="cell-muted">Only lower than the system figure, with a reason. More stock is a stock count, not this screen.</p>
        <div class="form-grid">
          <label class="field">Counted quantity
            <input id="scCounted" type="number" min="0" step="0.0001" autocomplete="off" required>
          </label>
          <label class="field">Why (required)
            <input id="scWhy" autocomplete="off" required>
          </label>
        </div>
        <div class="form-actions">
          <button type="button" class="btn btn-sm" id="scCorrectionGo">Save the correction</button>
          <button type="button" class="btn btn-sm btn-ghost" id="scCorrectionCancel">Cancel</button>
        </div>
        <div id="scCorrectionErr" class="field-error" role="alert"></div>
      </div>`;
    document.getElementById("scCounted").focus();
    document.getElementById("scCorrectionCancel").addEventListener("click", () => { box.innerHTML = ""; });
    document.getElementById("scCorrectionGo").addEventListener("click", async () => {
      const counted = document.getElementById("scCounted").value;
      const reason = document.getElementById("scWhy").value;
      const save = document.getElementById("scCorrectionGo");
      const err = document.getElementById("scCorrectionErr");
      err.textContent = "";
      save.disabled = true;
      let res;
      try {
        res = await API.postJSON(`/api/store-checks/${encodeURIComponent(no)}/lines/${lineId}/correct`, { counted, reason });
      } catch {
        res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
      } finally {
        save.disabled = false;
      }
      if (!res.ok) {
        err.textContent = res.data.detail || "The correction was refused.";
        return;
      }
      await this.reload(no);
    });
  },

  async confirm(no) {
    const check = this.checks.find((c) => c.no === no);
    const setAside = (check?.lines || []).map((l) => `${formatQty(l.counted_qty ?? l.from_stock)} ${l.item_code}`).filter((s) => !s.startsWith("0 ")).join(", ");
    if (!window.confirm(`Confirm ${no}? This sets ${setAside || "the stock"} aside and raises a draft request for anything still short.`)) return;
    const button = document.getElementById("scConfirm");
    const err = document.getElementById("scConfirmErr");
    if (err) err.textContent = "";
    if (button) button.disabled = true;
    let res;
    try {
      res = await API.postJSON(`/api/store-checks/${encodeURIComponent(no)}/confirm`, {});
    } catch {
      res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
    } finally {
      if (button) button.disabled = false;
    }
    if (!res.ok) {
      if (err) err.textContent = res.data.detail || "The check was not confirmed.";
      return;
    }
    const data = res.data;
    const plan = document.getElementById("scPlan");
    if (plan) plan.innerHTML = "";
    const link = (n) => `<a href="#/requisitions/${encodeURIComponent(n)}">${this.esc(n)}</a>`;
    const drafts = (data.requests || []).filter((n) => !data.submitted_requests?.[n]);
    const submitted = Object.entries(data.submitted_requests || {}).map(([n, status]) =>
      `${link(n)} ${status === "approved" ? "approved" : "sent for approval"}`);
    const errors = Object.entries(data.submission_errors || {}).map(([n, error]) => `${link(n)} · ${this.esc(error)}`);
    this.note(
      `Confirmed ${this.esc(no)}. Stock set aside: ${Object.entries(data.set_aside || {}).map(([k, v]) => `${this.esc(formatQty(v))} ${this.esc(k)}`).join(", ") || "nothing"}.` +
        (drafts.length ? ` Draft request: ${drafts.map(link).join(", ")}.` : "") +
        (submitted.length ? ` ${submitted.join(". ")}.` : "") +
        (errors.length ? `<ul>${errors.map((error) => `<li>${error}</li>`).join("")}</ul>` : ""),
    );
    // what happens next, in the server's words, with the button to that screen
    UIFlow.next("check", no, document.getElementById("scNext"));
    await this.reload();
  },
};
