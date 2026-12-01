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
    const checks = [...this.checks].sort((a, b) => Number(b.short_lines > 0) - Number(a.short_lines > 0));
    box.innerHTML = UI.dataTable({
      label: "Stock checks", open: true, empty: "Nothing to confirm",
      columns: [
        { key: "check", label: "Check" }, { key: "order", label: "Order" },
        { key: "short", label: "Short lines", numeric: true }, { key: "asOf", label: "As of" },
        { key: "reason", label: "Why" }, { key: "actions", label: "", sort: false },
      ],
      rows: checks.map((check) => ({
        key: check.no, values: { check: check.no, order: check.order_no, short: check.short_lines, asOf: check.as_of },
        cells: {
          check: UI.recordButton(check.no), order: UI.tableText(check.order_no, "doc-no"),
          short: check.short_lines ? UI.statusChip(String(check.short_lines), "waiting") : UI.statusChip("Covered", "done"),
          asOf: UI.date(check.as_of), reason: UI.tableText(this.triggerWords(check.trigger)),
          actions: '<button type="button" class="btn btn-sm" data-row-open>Confirm</button>',
        },
      })),
    });
    UI.bindTable(box, { onOpen: (key, opener) => {
      const check = this.checks.find((row) => row.no === key);
      const host = document.querySelector("[data-check-preview]");
      const panel = UI.openPreview(host, {
        id: "check-preview", title: check.order_no, number: check.no,
        status: UI.statusChip("Waiting for confirmation", "waiting"), href: "#/store-check/" + encodeURIComponent(check.no),
        facets: [["As of", UI.date(check.as_of)], ["Why", this.esc(this.triggerWords(check.trigger))]],
        body: '<div data-check-body></div>',
      }, { opener });
      this.detail(key, panel.querySelector("[data-check-body]"), true);
    } });
  },

  detail(no, body = document.getElementById("scBody"), preview = false) {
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
    body.innerHTML = `
      <section>
        ${preview ? "" : UI.backLink("#/store-check", "Stock checks") + UI.objectHeader({
          title: check.order_no, number: check.no, status: UI.statusChip("Waiting for confirmation", "waiting"),
          facets: [["Owner", "Store team"], ["Next step", "Confirm stock"], ["As of", UI.date(check.as_of)],
            ["Material request", this.esc(check.mr_no)], ["Location", this.esc(check.location_name || "—")]],
        })}
        ${UI.whyDrawer(UI.why({ title: "Stock check", rule: UI.ruleWords(check.rule_version || ""),
          rows: [["Free", "Usable − set aside − safety stock"],
            ["Coming in time", "Usable by the need-by after the receiving buffer"],
            ["From stock", "Available to set aside"]], }))}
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
          actions: `${preview ? "" : '<button type="button" class="btn" id="scBack">Back</button>'}
                    <button type="button" class="btn btn-primary" id="scConfirm">Confirm: set this aside</button>`,
        })}
        <div id="scConfirmErr" class="field-error" role="alert"></div>
      </section>`;
    body.querySelector("#scBack")?.addEventListener("click", () => Router.go("store-check"));
    UI.bindWhy(body);
    body.querySelector("#scConfirm").addEventListener("click", () => this.confirm(check.no, body));
    if (!preview) FlowStrip.planFor("check", check.no, "scPlan");
    body.querySelectorAll("[data-correct]").forEach((el) => {
      el.addEventListener("click", () => this.correctForm(check.no, el.dataset.correct, body, preview));
    });
  },

  correctForm(no, lineId, body, preview) {
    const box = body.querySelector("#scCorrection");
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
      await this.reload(preview ? undefined : no);
      if (preview && body.isConnected) this.detail(no, body, true);
    });
  },

  async confirm(no, body) {
    const check = this.checks.find((c) => c.no === no);
    const setAside = (check?.lines || []).map((l) => `${formatQty(l.counted_qty ?? l.from_stock)} ${l.item_code}`).filter((s) => !s.startsWith("0 ")).join(", ");
    if (!window.confirm(`Confirm ${no}? This sets ${setAside || "the stock"} aside and raises a draft request for anything still short.`)) return;
    const button = body.querySelector("#scConfirm");
    const err = body.querySelector("#scConfirmErr");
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
    const panel = body.closest("dialog");
    if (panel?.open) panel.querySelector("[data-close-panel]")?.click();
    await this.reload();
  },
};
