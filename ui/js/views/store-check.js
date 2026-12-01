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

  coverage(check) {
    const fromStock = check.lines.filter((line) => Number(line.counted_qty ?? line.from_stock) > 0).length;
    const inStock = check.lines.filter((line) => Number(line.usable) > 0).length;
    const onOrder = check.lines.filter((line) => Number(line.from_incoming) > 0).length;
    const toBuy = check.short_lines;
    return { fromStock, inStock, onOrder, toBuy };
  },

  needBy(check) {
    return check.lines.map((line) => line.need_by).filter(Boolean).sort()[0];
  },

  async render(container, params) {
    if (this.resultOwner !== Auth.me) {
      this.lastConfirmation = null;
      this.resultOwner = Auth.me;
    }
    this.coverageFilter = "all";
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
    const due = new Map(this.checks.map((check) => [check.no, this.needBy(check)]));
    const checks = [...this.checks].sort((a, b) => (due.get(a.no) || "9999-12-31").localeCompare(due.get(b.no) || "9999-12-31"));
    const coverage = new Map(checks.map((check) => [check.no, this.coverage(check)]));
    const filters = [["all", "To confirm"], ["fromStock", "From stock"], ["toBuy", "To buy"], ["onOrder", "On order"]];
    box.innerHTML = UI.filterChips({ label: "Stock check coverage", items: filters.map(([key, label]) => ({
      key, label, active: key === this.coverageFilter, count: key === "all" ? checks.length : checks.filter((check) => coverage.get(check.no)[key]).length,
    })) }) + UI.dataTable({
      label: "Stock checks", open: true, empty: this.coverageFilter === "all" ? "Nothing to confirm" : "No checks match this filter",
      columns: [
        { key: "check", label: "Order and check" }, { key: "needBy", label: "Need by" },
        { key: "short", label: "Coverage", sort: false }, { key: "status", label: "Status", sort: false },
        { key: "actions", label: "", sort: false },
      ],
      rows: checks.filter((check) => this.coverageFilter === "all" || coverage.get(check.no)[this.coverageFilter]).map((check) => {
        const { fromStock, toBuy, onOrder } = coverage.get(check.no);
        const order = check.order_no && check.order_no !== check.mr_no ? check.order_no : check.mr_no;
        const details = [fromStock && `${fromStock} from stock`, toBuy && `${toBuy} to buy`, onOrder && `${onOrder} on order`].filter(Boolean);
        return { key: check.no, values: { check: order, needBy: due.get(check.no) }, cells: {
          check: `<button type="button" class="suite-record" data-row-open>${UI.documentNumber(order)}</button>
            <div class="cell-muted">${UI.documentNumber(check.no)} · ${plural(check.lines.length, "item")} · ${this.esc(this.triggerWords(check.trigger))}</div>`,
          needBy: UI.date(due.get(check.no)), short: this.esc(details.join(" · ") || "—"),
          status: UI.statusChip("Waiting for confirmation", "waiting"),
          actions: '<button type="button" class="btn btn-sm" data-row-open>Confirm check</button>',
        } };
      }),
    });
    UI.bindFilterChips(box, (key) => {
      this.coverageFilter = key;
      this.list();
      box.querySelector(`[data-filter-key="${key}"]`)?.focus();
    });
    UI.bindTable(box, { onOpen: (key, opener) => {
      void this.openPreview(document.querySelector("[data-check-preview]"), key, opener, null, this.checks.find((row) => row.no === key));
    } });
  },

  async openPreview(host, key, opener, onDecision, check) {
    const options = (check) => ({
        id: "check-preview", title: "Stock check", number: check.no,
        status: UI.statusChip("Waiting for confirmation", "waiting"), href: "#/store-check/" + encodeURIComponent(check.no),
        owner: "Store team", nextStep: "Set aside stock and raise a request for any shortfall",
        facets: [["Order", check.order_no !== check.mr_no ? UI.documentNumber(check.order_no) : "—"],
          ["Need by", UI.date(this.needBy(check))], ["Source", this.esc(this.triggerWords(check.trigger))],
          ["Checked", UI.dateTime(check.created_at || check.as_of)], [Labels.term("location"), this.esc(check.location_name || "—")],
          [Labels.term("department"), this.esc(check.department || "—")], ["Material request", UI.documentNumber(check.mr_no)]],
        items: '<div data-check-items></div>',
        itemsLabel: "",
        insight: UI.stockInsight(check),
        activity: [{ title: "Stock checked", detail: this.triggerWords(check.trigger), date: check.created_at || check.as_of }],
        body: '<div data-check-body></div>',
        footer: this.confirmActions(true, check.lines.some((line) => line.counted_qty == null)),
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
    const coverage = this.coverage(check);
    const stats = UI.kpiRow([
      { label: "In stock", value: plural(coverage.inStock, "item"), tone: "teal" },
      { label: "To buy", value: plural(coverage.toBuy, "item"), tone: "amber" },
      { label: "On order", value: plural(coverage.onOrder, "item"), tone: "blue" },
    ], "Stock check coverage");
    const lines = stats + '<div class="u-mt-3">' + UI.dataTable({
      label: "Stock check lines", open: true, empty: "No stock check lines",
      columns: [
        { key: "item", label: "Item" }, { key: "need", label: "Needed", width: 75, numeric: true },
        { key: "usable", label: "In stock", numeric: true },
        { key: "setAside", label: "Set aside", width: 77, numeric: true },
        { key: "short", label: "Short", width: 64, numeric: true },
      ],
      rows: check.lines.map((line) => ({
        key: line.mr_line_id,
        values: { item: line.item_name, need: line.need_qty, setAside: line.counted_qty ?? line.from_stock, short: line.uncovered },
        cells: {
          item: UI.recordButton(Master.name(line.item_name, line.item_code, "Item"), line.item_code),
          need: Master.qty(line.need_qty, line.uom), usable: Master.qty(line.usable), setAside: Master.qty(line.counted_qty ?? line.from_stock),
          short: Master.qty(line.uncovered),
        },
      })),
    }) + '</div>';
    const panel = preview ? body.closest("dialog") : null;
    if (panel) panel.querySelector("[data-check-items]").innerHTML = `<div data-stock-check-lines>${lines}</div>`;
    body.innerHTML = `
      <section>
        ${preview ? "" : Master.recordBack("#/store-check", "Stock checks") + UI.objectHeader({
          title: "Stock check", number: check.no, status: UI.statusChip("Waiting for confirmation", "waiting"),
          owner: "Store team", nextStep: "Confirm stock",
          facets: [["As of", UI.date(check.as_of)],
            ["Material request", UI.documentNumber(check.mr_no)], ["Location", this.esc(check.location_name || "—")]],
          actions: this.confirmActions(false, check.lines.some((line) => line.counted_qty == null)),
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
    const change = root.querySelector("[data-check-change]");
    const eligible = check.lines.filter((line) => line.counted_qty == null);
    if (change) change.hidden = !eligible.length;
    let selectedLine;
    if (change) change.onclick = () => {
      const initial = eligible.includes(selectedLine) ? selectedLine : eligible[0];
      if (initial) this.correctForm(check.no, initial.mr_line_id, body, preview, eligible);
    };
    if (!preview) FlowStrip.planFor("check", check.no, "scPlan");
    UI.bindTable(root.querySelector("[data-stock-check-lines]"), { onOpen: (key) => {
      const line = check.lines.find((entry) => String(entry.mr_line_id) === key);
      if (!line) return;
      selectedLine = line;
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
      review.scrollIntoView({ block: "nearest" });
    } });
  },

  confirmActions(preview, canCorrect = false) {
    const primary = '<button type="button" class="btn btn-primary" id="scConfirm">Confirm and set aside</button>';
    const correct = canCorrect ? '<button type="button" class="btn" data-check-change data-correct>Correct</button>' : "";
    if (preview) return UI.pageActions(primary, correct);
    return UI.decisionBar({
      label: "Confirm the store check",
      actions: `<button type="button" class="btn" id="scBack">Back</button>${correct}${primary}`,
    });
  },

  correctForm(no, lineId, body, preview, eligible) {
    const box = body.querySelector("#scCorrection");
    box.innerHTML = `
      <div class="panel">
        <div class="panel-title">Correct this line downwards</div>
        <p class="cell-muted">Only lower than the system figure, with a reason. More stock is a stock count, not this screen.</p>
        <div class="form-grid">
            <label class="field">Item<select id="scCorrectLine">
              ${eligible.map((line) => `<option value="${this.esc(line.mr_line_id)}"${line.mr_line_id === lineId ? " selected" : ""}>
                ${this.esc(Master.name(line.item_name, line.item_code, "Item"))}</option>`).join("")}
            </select></label>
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
