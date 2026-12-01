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
    if (this.resultOwner !== Auth.me) {
      this.lastConfirmation = null;
      this.resultOwner = Auth.me;
    }
    container.innerHTML = `
      ${params?.id ? "" : '<div class="page-header"><h1>Stock Checks</h1></div>'}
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

  list() {
    const box = document.getElementById("scBody");
    const checks = [...this.checks].sort((a, b) => Number(b.short_lines > 0) - Number(a.short_lines > 0));
    box.innerHTML = UI.dataTable({
      label: "Stock checks", open: true, empty: "Nothing to confirm",
      columns: [
        { key: "check", label: "Check" }, { key: "order", label: "Order" },
        { key: "short", label: "Short lines", numeric: true }, { key: "asOf", label: "As of" },
        { key: "reason", label: "Triggered by" }, { key: "actions", label: "", sort: false },
      ],
      rows: checks.map((check) => ({
        key: check.no, values: { check: check.no, order: check.order_no, short: check.short_lines, asOf: check.as_of },
        cells: {
          check: `<button type="button" class="suite-record" data-row-open>${UI.documentNumber(check.no)}</button>`,
          order: check.order_no === check.mr_no ? "—" : UI.documentNumber(check.order_no),
          short: check.short_lines ? UI.statusChip(String(check.short_lines), "waiting") : UI.statusChip("Covered", "done"),
          asOf: UI.date(check.as_of), reason: UI.tableText(this.triggerWords(check.trigger)),
          actions: '<button type="button" class="btn btn-sm" data-row-open>Confirm</button>',
        },
      })),
    });
    UI.bindTable(box, { onOpen: (key, opener) => {
      void this.openPreview(document.querySelector("[data-check-preview]"), key, opener, null, this.checks.find((row) => row.no === key));
    } });
  },

  async openPreview(host, key, opener, onDecision, check) {
    const options = (check) => ({
        id: "check-preview", title: "Stock check", number: check.no,
        status: UI.statusChip("Waiting for confirmation", "waiting"), href: "#/store-check/" + encodeURIComponent(check.no),
        owner: "Store team", nextStep: "Confirm stock",
        facets: [["Order", check.order_no !== check.mr_no ? UI.documentNumber(check.order_no) : "—"],
          ["As of", UI.date(check.as_of)], ["Material request", UI.documentNumber(check.mr_no)]],
        items: '<div data-check-items></div>',
        insight: UI.stockInsight(check),
        activity: [{ title: this.triggerWords(check.trigger), date: check.as_of }],
        body: '<div data-check-body></div>',
        footer: this.confirmActions(true),
    });
    const panel = UI.openPreview(host, check ? options(check) : {
      id: "check-preview", title: "Stock check", number: key, body: UI.skeletonRows(3, "Loading stock check"),
    }, { opener });
    if (!check) {
      try {
        this.checks = await API.getJSON("/api/store-checks");
        if (!panel.isConnected) return;
        check = this.checks.find((row) => row.no === key);
        if (!check) throw new Error("This stock check is no longer waiting for confirmation.");
        UI.refreshPanel(panel, options(check));
      } catch (error) {
        if (panel.isConnected) panel.querySelector(".suite-side-body").innerHTML =
          UI.errorState({ title: "Stock check unavailable", text: error.status ? "Open Stock Checks to try again." : error.message });
        return;
      }
    }
    panel.onStockConfirmed = onDecision;
    this.detail(key, panel.querySelector("[data-check-body]"), true);
  },

  detail(no, body = document.getElementById("scBody"), preview = false) {
    if (!preview && this.lastConfirmation?.data.check === no) {
      this.showConfirmation(this.lastConfirmation.data, this.lastConfirmation.check, body);
      return;
    }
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
    const lines = UI.dataTable({
      label: "Stock check lines", open: true, empty: "No stock check lines",
      columns: [
        { key: "item", label: "Item" }, { key: "need", label: "Need", width: 75, numeric: true },
        { key: "setAside", label: "Set aside", width: 77, numeric: true },
        { key: "short", label: "Short", width: 64, numeric: true },
        { key: "actions", label: "", width: 82, sort: false },
      ],
      rows: check.lines.map((line) => ({
        key: line.mr_line_id,
        values: { item: line.item_name, need: line.need_qty, setAside: line.counted_qty ?? line.from_stock, short: line.uncovered },
        cells: {
          item: UI.recordButton(Master.name(line.item_name, line.item_code, "Item"), line.item_code),
          need: Master.qty(line.need_qty, line.uom), setAside: Master.qty(line.counted_qty ?? line.from_stock),
          short: Master.qty(line.uncovered),
          actions: line.counted_qty == null ? `<button type="button" class="btn btn-sm" data-row-open data-correct>Correct</button>` :
            UI.tableText("Counted", "cell-muted"),
        },
      })),
    });
    const panel = preview ? body.closest("dialog") : null;
    if (panel) panel.querySelector("[data-check-items]").innerHTML = `<div data-stock-check-lines>${lines}</div>`;
    body.innerHTML = `
      <section>
        ${preview ? "" : Master.recordBack("#/store-check", "Stock checks") + UI.objectHeader({
          title: "Stock check", number: check.no, status: UI.statusChip("Waiting for confirmation", "waiting"),
          owner: "Store team", nextStep: "Confirm stock",
          facets: [["As of", UI.date(check.as_of)],
            ["Material request", UI.documentNumber(check.mr_no)], ["Location", this.esc(check.location_name || "—")]],
          actions: this.confirmActions(false),
        })}
        ${preview ? "" : '<div class="doc-layout"><div class="doc-main">' +
          UI.card({ title: "Items", body: `<div data-stock-check-lines>${lines}</div>` }) }
        <div id="scLineReview"></div>
        <div id="scCorrection"></div>
        <div id="scConfirmErr" class="field-error" role="alert"></div>
        ${preview ? "" : '</div><aside class="doc-side">' + UI.stockInsight(check) +
          UI.card({ title: "Activity", body: UI.timeline([{ title: this.triggerWords(check.trigger), date: check.as_of }]) }) +
          '</aside></div>'}
      </section>`;
    body.querySelector("#scBack")?.addEventListener("click", () => Router.go("store-check"));
    const root = panel || body;
    root.querySelector("#scConfirm").onclick = () => this.confirm(check.no, body);
    if (!preview) FlowStrip.planFor("check", check.no, "scPlan");
    UI.bindTable(root.querySelector("[data-stock-check-lines]"), { onOpen: (key, opener) => {
      const line = check.lines.find((entry) => String(entry.mr_line_id) === key);
      const review = body.querySelector("#scLineReview");
      review.innerHTML = UI.formSection(Master.name(line.item_name, line.item_code, "Item"), UI.facts([
        ["Asked", Master.qty(line.need_qty, line.uom)], ["From stock", Master.qty(line.counted_qty ?? line.from_stock, line.uom)],
        ["Extra needed", Master.qty(line.uncovered, line.uom)], ["Needed by", UI.date(line.need_by)], ["Usable", Master.qty(line.usable, line.uom)],
        ["Quarantine", Master.qty(line.quarantine)], ["Blocked", Master.qty(line.blocked)],
        ["Safety stock", Master.qty(line.safety)], ["Free", Master.qty(line.free)],
        ["On time", Master.qty(line.timely)], ["Late", Master.qty(line.late)],
        ["Correction reason", this.esc(line.correction_reason || "")],
      ]));
      body.querySelector("#scCorrection").innerHTML = "";
      if (opener?.hasAttribute("data-correct")) this.correctForm(check.no, key, body, preview);
      else review.scrollIntoView({ block: "nearest" });
    } });
  },

  confirmActions(preview) {
    return UI.decisionBar({
      label: "Confirm the store check",
      actions: `${preview ? "" : '<button type="button" class="btn" id="scBack">Back</button>'}
        <button type="button" class="btn btn-primary" id="scConfirm">Confirm: set this aside</button>`,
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
          <label class="field">Correction reason
            <input id="scWhy" autocomplete="off" required>
          </label>
        </div>
        ${UI.formActions({ primary: '<button type="button" class="btn btn-primary btn-sm" id="scCorrectionGo">Save correction</button>',
          secondary: '<button type="button" class="btn btn-sm" id="scCorrectionCancel">Cancel</button>' })}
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
      UI.actionToast({ number: no, outcome: "correction saved", next: { message: "Stores to confirm the check" },
        href: "#/store-check/" + encodeURIComponent(no) });
      if (!preview) await this.reload(no);
      else {
        try { this.checks = await API.getJSON("/api/store-checks"); }
        catch { UI.toast("Correction saved. Reopen the check to see the updated quantities.", "info"); return; }
      }
      if (preview && body.isConnected) {
        const check = this.checks.find((row) => row.no === no);
        const insight = body.closest("dialog").querySelector(".suite-insight");
        if (check && insight) insight.outerHTML = UI.stockInsight(check);
        this.detail(no, body, true);
      }
    });
  },

  async confirm(no, body) {
    const check = this.checks.find((c) => c.no === no);
    if (!check) return;
    const actor = Auth.me;
    const setAside = check.lines.filter((line) => Number(line.counted_qty ?? line.from_stock) > 0)
      .map((line) => `${formatQty(line.counted_qty ?? line.from_stock)} ${UI.unit(line.uom)} of ${Master.name(line.item_name, line.item_code, "item")}`).join(", ");
    if (!window.confirm(`Confirm Stock check ${no}? ${setAside ? `Set aside ${setAside}. ` : ""}Any shortage goes onto a request.`)) return;
    const panel = body.closest("dialog");
    const button = (panel || body).querySelector("#scConfirm");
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
    if (Auth.me !== actor) return;
    if (!res.ok) {
      if (err) err.textContent = res.data.detail || "The check was not confirmed.";
      UI.toast(res.data.detail || "The check was not confirmed.", "error");
      return;
    }
    const data = res.data;
    this.lastConfirmation = { data, check };
    if (body.isConnected) {
      const plan = document.getElementById("scPlan");
      if (plan) plan.innerHTML = "";
      this.showConfirmation(data, check, body);
    }
    const count = Object.keys(data.set_aside || {}).length;
    const purchased = new Set((data.purchases || []).map((line) => line.item_code)).size;
    const outcome = [
      count ? `${plural(count, "item")} set aside` : "No stock set aside",
      purchased ? `${plural(purchased, "item")} requested for purchase` : "",
    ].filter(Boolean).join(", ");
    const moved = (data.next?.documents || []).filter((doc) => data.requests?.includes(doc.no));
    const destination = moved.find((doc) => doc.status === "submitted") || moved[0];
    const next = destination ? { ...destination, documents: moved } : data.next;
    UI.actionToast({
      number: no, outcome: "confirmed", next,
      detail: outcome,
      href: Auth.can("track.view") && next?.href ? next.href : `#/material-requests/${encodeURIComponent(check.mr_no)}`,
    });
    panel?.onStockConfirmed?.({ kind: "store_check", record: no, identity: `store_check:${no}` });
    panel?.dispatchEvent(new Event("decisionchanged", { bubbles: true }));
    if (panel?.isConnected && document.getElementById("scBody")) await this.reload();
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
      const status = data.submission_errors?.[no] || doc?.message ||
        ({ approved: "Ready for sourcing", submitted: "Waiting for approval" })[data.submitted_requests?.[no]] || "Draft request";
      const href = Auth.can("track.view") && doc?.href ? doc.href :
        Auth.can("request.view") ? `#/requisitions/${encodeURIComponent(no)}` : "";
      const ordered = (data.purchases || []).filter((line) => line.request_no === no).map((line) => {
        const item = check.lines.find((entry) => entry.item_code === line.item_code);
        return `${Master.qty(line.qty, line.uom)} · ${this.esc(item?.item_name || line.item_code)}`;
      });
      return `<li>${UI.documentNumber(no, { href })} · ${this.esc(status)}
        ${doc?.next_owner ? ` · ${this.esc(doc.next_owner)}` : ""}
        ${ordered.length ? `<ul class="u-list">${ordered.map((line) => `<li>${line}</li>`).join("")}</ul>` : ""}</li>`;
    });
    const items = stock.length ? `<ul class="u-list">${stock.join("")}</ul>` : UI.recordEmpty("No stock was set aside.");
    const purchases = UI.formSection("Requested for purchase", requests.length ? `<ul class="u-list">${requests.join("")}</ul>` :
      UI.recordEmpty("No purchase request was needed."));
    const facts = [["Material request", UI.documentNumber(check.mr_no, { href: `#/material-requests/${encodeURIComponent(check.mr_no)}` })],
      ["As of", UI.date(check.as_of)]];
    const dialog = body.closest("dialog");
    const options = {
      id: "check-preview", title: "Stock check", number: data.check, status: UI.statusChip("Confirmed", "done"),
      owner: next?.next_owner || "Stores", nextStep: next?.message || "Review the material request",
      facets: facts, href: `#/store-check/${encodeURIComponent(data.check)}`, body: `<div id="scNote">${purchases}</div>`,
      items: UI.formSection("Stock set aside", items),
      insight: UI.stockInsight(check), activity: [{ title: "Stock check confirmed" }],
    };
    if (dialog) UI.refreshPanel(dialog, options);
    else {
      body.innerHTML = Master.recordBack("#/store-check", "Stock checks") + UI.objectHeader(options) +
        `<div id="scNote" class="doc-layout" role="status"><div class="doc-main">
          ${UI.card({ title: "Stock set aside", body: items })}${purchases}
        </div><aside class="doc-side">${options.insight}${UI.card({ title: "Activity", body: UI.timeline(options.activity) })}</aside></div>`;
    }
  },
};
