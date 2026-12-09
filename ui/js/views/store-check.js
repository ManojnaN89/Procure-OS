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
    const stock = (line) => Number(line.from_stock ?? line.reserved_qty) > 0 ||
      check.confirmed && Number(line.issued_qty) > 0;
    const incoming = (line) => check.confirmed ? line.supply?.some((part) => part.doc_type === "po" && part.timely)
      : Number(line.from_incoming) > 0;
    const buy = (line) => Number(line.uncovered ?? line.short) > 0;
    const fromStock = check.lines.filter(stock).length;
    const inStock = check.lines.filter((line) => Number(line.usable) > 0).length;
    const onOrder = check.lines.filter(incoming).length;
    const toBuy = check.short_lines;
    const segments = [
      { value: check.lines.filter((line) => !buy(line) && !incoming(line) && stock(line)).length, tone: "done" },
      { value: check.lines.filter(buy).length, tone: "waiting" },
      { value: check.lines.filter((line) => !buy(line) && incoming(line)).length, tone: "info" },
    ];
    return { fromStock, inStock, onOrder, toBuy, segments };
  },

  needBy(check) {
    return check.need_by || check.lines.map((line) => line.need_by).filter(Boolean).sort()[0];
  },

  orderLabel(check) {
    const order = check.order_no || check.mr_no;
    const place = check.location_city || check.location_name;
    return check.source_kind === "mrp" && place && order?.includes("/")
      ? `${order.split("/")[0]} · ${place}` : order;
  },

  async render(container, params) {
    this.coverageFilter = "all";
    container.innerHTML = `
      ${params?.id ? "" : '<div class="page-header page-header-row"><div><h1>Stock Checks</h1><div class="cell-muted">What the work needs and what Stores can cover</div></div><div class="page-actions"><button type="button" class="btn" data-export-checks>Export</button></div></div>'}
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
      if (id) {
        const check = await API.getJSON(this.endpoint(id));
        if (box.isConnected) this.detail(check, box);
        return;
      }
      const [pending, material] = await Promise.all([API.getJSON("/api/store-checks"),
        API.getJSON("/api/material-requests").catch(() => null)]);
      if (!box.isConnected) return;
      this.checks = pending;
      this.confirmed = (material?.requests || []).filter((row) =>
        row.store_check_no && ["confirmed", "corrected"].includes(row.store_check_status)).map((row) => ({
        ...row, no: row.store_check_no, mr_no: row.no, confirmed: true,
        short_lines: row.lines.filter((line) => Number(line.short) > 0).length,
      }));
      this.decided = (material?.requests || []).filter((row) =>
        ["sent_back", "rejected"].includes(row.store_check_status)).map((row) => ({
        ...row, no: row.store_check_no, mr_no: row.no, status: row.store_check_status,
        short_lines: row.lines.filter((line) => Number(line.short) > 0).length,
      }));
      this.canManage = material?.can_manage ?? Auth.can("material.manage");
    } catch (error) {
      if (!box.isConnected) return;
      box.innerHTML = error && error.status === 403
        ? UI.noAccess({ what: "stock checks", error })
        : UI.errorState({ title: "The stock checks could not load", text: (error && error.detail) || "Reload the page to try again." });
      return;
    }
    if (box.isConnected) this.list();
  },

  endpoint(no) { return `/api/store-checks/${encodeURIComponent(no)}`; },
  href(no) { return `#/store-check/${encodeURIComponent(no)}`; },

  statusOf(check) {
    return {
      sent_back: ["Sent back", "waiting"], rejected: ["Rejected", "blocked"],
      superseded: ["Replaced", "muted"], confirming: ["Confirming", "waiting"],
      confirmed: ["Confirmed", "done"], corrected: ["Confirmed", "done"],
    }[check.status] || ["Waiting for confirmation", "waiting"];
  },

  list() {
    const box = document.getElementById("scBody");
    const all = [...this.checks, ...this.confirmed, ...this.decided];
    const due = new Map(all.map((check) => [check.no, this.needBy(check)]));
    const checks = all.sort((a, b) => (due.get(a.no) || "9999-12-31").localeCompare(due.get(b.no) || "9999-12-31"));
    const coverage = new Map(checks.map((check) => [check.no, this.coverage(check)]));
    const filters = [["all", "All"], ["pending", "To confirm"], ["confirmed", "Confirmed"], ["sent_back", "Sent back"],
      ["rejected", "Rejected"], ["fromStock", "From stock"], ["toBuy", "To buy"], ["onOrder", "On order"]];
    const matches = (check, key) => key === "all" || (key === "pending" ? check.status === "proposed"
      : key === "confirmed" ? check.confirmed : check.status === key || coverage.get(check.no)[key]);
    const shown = checks.filter((check) => matches(check, this.coverageFilter));
    box.innerHTML = UI.filterChips({ label: "Stock check coverage", items: filters.map(([key, label]) => ({
      key, label, active: key === this.coverageFilter, count: checks.filter((check) => matches(check, key)).length,
    })) }) + '<div class="u-row u-mb-2" aria-label="Coverage key">' +
      UI.statusChip("From stock", "done") + UI.statusChip("To buy", "waiting") + UI.statusChip("On order", "info") + "</div>" + UI.dataTable({
      label: "Stock checks", open: true, empty: this.coverageFilter === "pending" ? "Nothing to confirm" : "No checks match this filter",
      columns: [
        { key: "check", label: "Order and check" }, { key: "needBy", label: "Due date" },
        { key: "short", label: "Coverage", sort: false }, { key: "status", label: "Status", sort: false },
        { key: "actions", label: "", sort: false },
      ],
      rows: shown.map((check) => {
        const { fromStock, toBuy, onOrder, segments } = coverage.get(check.no);
        const order = this.orderLabel(check);
        const details = [fromStock && `${fromStock} from stock`, toBuy && `${toBuy} to buy`, onOrder && `${onOrder} on order`].filter(Boolean);
        const label = [check.product_name || (check.source_kind === "joiner" ? "Joiner kits" : ""), check.product_qty != null ?
          `× ${UI.quantity(check.product_qty, check.product_uom)}` : ""].filter(Boolean).join(" ");
        const hasReservation = check.status === "open" && check.lines.some((line) => Number(line.reserved_qty) > 0);
        const actionable = this.canManage && check.status === "proposed";
        const status = !check.confirmed ? this.statusOf(check) : check.status === "issued"
          ? ["Issued", "done"] : hasReservation ? ["Ready to issue", "done"]
          : onOrder ? ["Waiting for delivery", "info"] : ["Confirmed", "done"];
        const ref = `#/material-requests/${encodeURIComponent(check.mr_no)}`;
        const bar = UI.coverageBar(segments, `Items by remaining need. ${segments[0].value} from stock, ${segments[1].value} to buy, ${segments[2].value} on order.`);
        return { key: check.no, values: { check: label || order, needBy: due.get(check.no) }, cells: {
          check: (label ? UI.recordButton(label, order) : `<button type="button" class="suite-record" data-row-open>${UI.documentNumber(order)}</button>`) +
            `<div class="cell-muted">${UI.documentNumber(check.no)} · ${plural(check.lines.length, "item")} · ${check.confirmed
              ? UI.date(check.store_check_at) : this.esc(this.triggerWords(check.trigger))}</div>`,
          needBy: UI.date(due.get(check.no)), short: bar + (details.length ? UI.tableText(details.join(" · "), "cell-muted") : ""),
          status: UI.statusChip(...status),
          actions: check.confirmed ? `<a class="btn btn-sm" href="${ref}">${status[0] === "Ready to issue" && this.canManage ? "Issue" : "Track"}</a>`
            : `<button type="button" class="btn btn-sm${actionable ? " btn-primary" : ""}" data-row-open>${actionable ? "Confirm check" : "View check"}</button>`,
        } };
      }),
    }) + (shown.some((check) => check.status === "proposed") ? UI.stockInsight(shown.find((check) => check.status === "proposed")) : "");
    const exporting = document.querySelector("[data-export-checks]");
    if (exporting) {
      exporting.disabled = !shown.length;
      exporting.onclick = () => UI.downloadRows("stock-checks.csv", ["Stock check", "Material request", "Product", "Due date", "From stock", "To buy", "On order", "Status"],
        shown.map((check) => {
          const totals = coverage.get(check.no);
          return [check.no, check.mr_no, check.product_name, due.get(check.no), totals.fromStock, totals.toBuy, totals.onOrder,
            check.confirmed ? "Confirmed" : this.statusOf(check)[0]];
        }));
    }
    UI.bindFilterChips(box, (key) => {
      this.coverageFilter = key;
      this.list();
      box.querySelector(`[data-filter-key="${key}"]`)?.focus();
    });
    UI.bindTable(box, { onOpen: (key, opener) => {
      const check = shown.find((row) => row.no === key);
      if (check?.confirmed) window.location.hash = "#/material-requests/" + encodeURIComponent(check.mr_no);
      else void this.openPreview(document.querySelector("[data-check-preview]"), key, opener, null,
        check?.status === "proposed" ? check : null);
    } });
  },

  async openPreview(host, key, opener, onDecision, check) {
    const options = (check) => ({
        id: "check-preview", title: "Stock check", number: check.no,
        status: UI.statusChip("Waiting for confirmation", "waiting"), href: "#/store-check/" + encodeURIComponent(check.no),
        owner: "Store team", nextStep: "Set aside stock and raise a request for any shortfall",
        facets: [["Order", check.order_no !== check.mr_no ? UI.documentNumber(this.orderLabel(check)) : "—"],
          ["Due date", UI.date(this.needBy(check))], ["Source", this.esc(this.triggerWords(check.trigger))],
          ["Checked", check.created_at ? UI.dateTime(check.created_at) : UI.date(check.as_of)], [Labels.term("location"), this.esc(check.location_name || "—")],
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
        check = await API.getJSON(this.endpoint(key));
        if (!panel.isConnected) return;
        UI.refreshPanel(panel, options(check));
      } catch (error) {
        if (panel.isConnected) panel.querySelector(".suite-side-body").innerHTML =
          UI.errorState({ title: "Stock check unavailable", text: error.status ? "Open Stock Checks to try again." : error.message });
        return;
      }
    }
    panel.onStockConfirmed = onDecision;
    this.detail(check, panel.querySelector("[data-check-body]"), true);
  },

  detail(check, body, preview = false) {
    if (check.result) {
      this.showConfirmation(check.result, check, body);
      return;
    }
    if (check.status !== "proposed") {
      this.showDecision(check, body);
      return;
    }
    const coverage = this.coverage(check);
    const stats = UI.kpiRow([
      { label: "In stock", value: plural(coverage.inStock, "item"), tone: "teal" },
      { label: "To buy", value: plural(coverage.toBuy, "item"), tone: "amber" },
      { label: "On order", value: plural(coverage.onOrder, "item"), tone: "blue" },
    ], "Stock check coverage");
    const basis = this.stockBasis(check);
    const lines = stats + (basis ? `<p class="cell-muted u-mt-2">${this.esc(basis)}</p>` : "") + '<div class="u-mt-3">' + UI.dataTable({
      label: "Stock check lines", open: true, empty: "No stock check lines",
      columns: [
        { key: "item", label: "Item" }, { key: "need", label: "Needed", width: 75, numeric: true },
        { key: "usable", label: "Usable on hand", numeric: true },
        { key: "setAside", label: "Set aside", width: 77, numeric: true },
        { key: "short", label: "Short", width: 64, numeric: true },
      ],
      rows: check.lines.map((line) => ({
        key: line.mr_line_id,
        values: { item: line.item_name, need: line.need_qty, usable: line.counted_qty ?? line.usable, setAside: line.from_stock, short: line.uncovered },
        cells: {
          item: UI.recordButton(Master.name(line.item_name, line.item_code, "Item"), line.item_code),
          need: this.esc(UI.quantity(line.need_qty, line.uom)), usable: UI.quantity(line.counted_qty ?? line.usable), setAside: UI.quantity(line.from_stock),
          short: UI.quantity(line.uncovered),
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
        ${preview ? '<div data-record-activity></div>' : '</div><aside class="doc-side"><div data-record-activity></div>' + UI.stockInsight(check) +
          UI.card({ title: "Activity", body: UI.timeline([{ title: this.triggerWords(check.trigger), date: check.as_of }]) }) +
          '</aside></div>'}
      </section>`;
    void UI.activity(body.querySelector("[data-record-activity]"), { type: "stock_check", id: check.no });
    body.querySelector("#scBack")?.addEventListener("click", () => Router.go("store-check"));
    const root = panel || body;
    const confirm = root.querySelector("#scConfirm");
    if (confirm) confirm.onclick = () => this.confirm(check, body);
    root.querySelectorAll("[data-check-decision]").forEach((button) => {
      button.onclick = () => this.decisionForm(check, body, button.dataset.checkDecision);
    });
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
        ["Asked", Master.qty(line.need_qty, line.uom)], ["From stock", Master.qty(line.from_stock, line.uom)],
        ["Extra needed", Master.qty(line.uncovered, line.uom)], ["Needed by", UI.date(line.need_by)], ["Usable", Master.qty(line.usable, line.uom)],
        ["Quarantine", Master.qty(line.quarantine)], ["Blocked", Master.qty(line.blocked)],
        ["Safety stock", Master.qty(line.safety)], ["Free after reservations and safety stock", Master.qty(line.free, line.uom)],
        ["Stock source", Number(line.from_stock) > 0 ? (line.basis === "net" ? "Goods received for this need" : "Free stock at this location") : ""],
        ["On time", Master.qty(line.timely)], ["Late", Master.qty(line.late)],
        ["Correction reason", this.esc(line.correction_reason || "")],
      ]));
      body.querySelector("#scCorrection").innerHTML = "";
      review.scrollIntoView({ block: "nearest" });
    } });
  },

  confirmActions(preview, canCorrect = false) {
    if (!Auth.can("material.manage")) return "";
    const primary = '<button type="button" class="btn btn-primary" id="scConfirm">Confirm and set aside</button>';
    const correct = canCorrect ? '<button type="button" class="btn" data-check-change data-correct>Correct</button>' : "";
    const decisions = '<button type="button" class="btn" data-check-decision="send-back">Send back to planner</button>' +
      '<button type="button" class="btn" data-check-decision="reject">Reject</button>';
    if (preview) return UI.pageActions(primary, correct + decisions);
    return UI.decisionBar({
      label: "Confirm the store check",
      actions: `<button type="button" class="btn" id="scBack">Back</button>${correct}${decisions}${primary}`,
    });
  },

  correctForm(no, lineId, body, preview, eligible) {
    const box = body.querySelector("#scCorrection");
    box.innerHTML = `
      <div class="panel">
        <div class="panel-title">Correct this line downwards</div>
        <details class="more"><summary>Correction rules</summary>
          <div class="cell-muted">Enter a quantity below the system figure and give a reason. Use a stock count to record more stock.</div>
        </details>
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
      UI.toast(`Stock check ${no} corrected · Stores to confirm${res.data.count_proposal ? " · Stock count waiting for approval" : ""}`,
        "success", this.href(no));
      if (!preview) await this.reload(no);
      else {
        let check;
        try { check = await API.getJSON(this.endpoint(no)); }
        catch { UI.toast("Correction saved. Reopen the check to see the updated quantities.", "info"); return; }
        if (!body.isConnected) return;
        const insight = body.closest("dialog").querySelector(".suite-insight");
        if (insight) insight.outerHTML = UI.stockInsight(check);
        this.detail(check, body, true);
      }
    });
  },

  decisionForm(check, body, action) {
    const box = body.querySelector("#scCorrection");
    const label = action === "reject" ? "Reject" : "Send back to planner";
    box.innerHTML = `<form class="panel">
      <label class="field">Reason<textarea required rows="2"></textarea></label>
      ${UI.formActions({ primary: `<button class="btn btn-primary" type="submit">${label}</button>`,
        secondary: '<button type="button" class="btn" data-close-reason>Cancel</button>' })}
    </form>`;
    const form = box.querySelector("form");
    const reason = form.querySelector("textarea");
    reason.focus();
    reason.oninput = () => reason.setCustomValidity("");
    form.querySelector("[data-close-reason]").onclick = () => { box.innerHTML = ""; };
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (!reason.value.trim()) {
        reason.setCustomValidity("Enter a reason.");
        reason.reportValidity();
        return;
      }
      const panel = body.closest("dialog");
      const result = await this.answer(check.no, action, { reason: reason.value.trim() }, form.querySelector("[type=submit]"),
        body.querySelector("#scConfirmErr"));
      if (!result) return;
      if (body.isConnected) this.showDecision({ ...check, ...result }, body);
      const next = result.planner ? ` · ${result.planner} notified` : "";
      UI.toast(`Stock check ${check.no} ${this.statusOf(result)[0].toLowerCase()}${next}`, "success", this.href(check.no));
      await this.afterDecision(panel, check.no);
    };
  },

  async answer(no, action, payload, button, error) {
    const actor = Auth.me;
    if (error) error.textContent = "";
    if (button) button.disabled = true;
    let res;
    try {
      res = await API.postJSON(`${this.endpoint(no)}/${action}`, payload);
    } catch {
      res = { ok: false, data: { detail: "The screen could not reach the server just now. Try again." } };
    } finally {
      if (button) button.disabled = false;
    }
    if (Auth.me !== actor) return;
    if (!res.ok) {
      const message = typeof res.data.detail === "string" ? res.data.detail : "The action could not be completed.";
      if (error) error.innerHTML = this.esc(message) + (res.data.replacement
        ? ` <a href="${this.href(res.data.replacement)}">Open ${this.esc(res.data.replacement)}</a>` : "");
      UI.toast(message, res.data.replacement ? "warning" : "error",
        res.data.replacement ? this.href(res.data.replacement) : null);
      return;
    }
    return res.data;
  },

  async confirm(check, body) {
    const no = check.no;
    const setAside = check.lines.filter((line) => Number(line.from_stock) > 0)
      .map((line) => `${formatQty(line.from_stock)} ${UI.unit(line.uom)} of ${Master.name(line.item_name, line.item_code, "item")}`).join(", ");
    const panel = body.closest("dialog");
    const button = (panel || body).querySelector("#scConfirm");
    if (!await UI.confirmAction({ title: `Confirm stock check ${no}?`,
      message: `${setAside ? `Set aside ${setAside}. ` : ""}Any shortage goes onto a request.`,
      confirmLabel: "Confirm and set aside" }) || !body.isConnected) return;
    const data = await this.answer(no, "confirm", {}, button, body.querySelector("#scConfirmErr"));
    if (!data) return;
    if (body.isConnected) {
      const plan = document.getElementById("scPlan");
      if (plan) plan.innerHTML = "";
      this.showConfirmation(data, check, body);
    }
    const count = Object.keys(data.set_aside || {}).length;
    const stock = count ? `Set aside ${plural(count, "item")}` : "No stock set aside";
    const destinations = data.next?.documents || [];
    const destination = destinations.find((doc) => doc.status === "submitted" && this.requestHref(doc))
      || destinations.find((doc) => this.requestHref(doc));
    const words = destinations.map((doc) => {
      const outcome = data.created_requests?.includes(doc.no) ? "created" : "updated";
      return this.requestOutcome(data, doc.no, doc, outcome);
    });
    const futureStock = Object.keys(data.incoming_pegged || {}).length ? "Incoming stock linked" : "";
    const open = destination?.href?.startsWith("#/requisitions/")
      ? `#/requisitions?highlight=${encodeURIComponent(destination.no)}` : this.requestHref(destination);
    const stockOnly = count && check.lines.every((line) => Number(line.uncovered) === 0);
    const noPurchase = ["No purchase request created", stockOnly ? "Stores can issue the stock" : "Review the material request"];
    UI.toast([`Stock check ${no} confirmed`, stock, futureStock, ...(words.length ? words : noPurchase)]
      .filter(Boolean).join(" · "),
      Object.keys(data.submission_errors || {}).length ? "warning" : "success",
      open || `#/material-requests/${encodeURIComponent(check.mr_no)}`);
    await this.afterDecision(panel, no);
  },

  async afterDecision(panel, no) {
    panel?.onStockConfirmed?.({ kind: "store_check", record: no, identity: `store_check:${no}` });
    panel?.dispatchEvent(new Event("decisionchanged", { bubbles: true }));
    if (panel?.isConnected && document.getElementById("scBody")) await this.reload();
  },

  requestOutcome(data, no, doc, outcome, includeNumber = true) {
    const prefix = includeNumber ? `Request ${no} ${outcome}` : outcome;
    const draft = data.draft_handoffs?.[no];
    const error = data.submission_errors?.[no];
    if (doc?.status === "submitted") {
      const submitted = data.submitted_requests?.[no] === "submitted" ? " and sent for approval" : "";
      return `${prefix}${submitted} · ${doc.next_owner ? `Waiting for ${doc.next_owner} to approve` : "Waiting for approval"}`;
    }
    if (doc?.status === "draft" || draft) {
      const owner = draft?.owner || doc?.next_owner;
      const department = draft?.department ? ` (handles requests for ${draft.department})` : "";
      const next = owner ? `Waiting for ${owner} to submit` : "A requester needs to be assigned";
      const approval = draft?.approver ? `Under today's rules, approval goes to ${draft.approver}.` : draft?.approval_note;
      return `${prefix} as a draft${owner ? ` for ${owner}${department}` : ""} · ${next}.${error || approval ? ` ${error || approval}` : ""}`;
    }
    return `${prefix} · ${doc?.message || "Check the request status"}${doc?.next_owner ? ` · ${doc.next_owner}` : ""}`;
  },

  requestHref(doc) {
    if (doc?.href?.startsWith("#/requisitions/")) return doc.href;
    return Auth.can("track.view") ? doc?.href : "";
  },

  showDecision(check, body) {
    const [label, tone] = this.statusOf(check);
    const replacement = check.replacement && UI.documentNumber(check.replacement, { href: this.href(check.replacement) });
    const next = check.status === "sent_back" && !replacement ? `${check.planner || "Planner"} to review` : "";
    const planningLines = (check.planner_lines || []).map((line) => `
      <fieldset class="form-grid" data-planner-line="${this.esc(line.id)}">
        <legend>${this.esc(line.item)}</legend>
        <label class="field">Needed quantity (${this.esc(UI.unit(line.unit))})
          <input name="qty" type="number" min="${line.whole_quantity ? "1" : "0.0001"}" step="${line.whole_quantity ? "1" : "0.0001"}" max="${this.esc(check.max_quantity || "")}" data-unit="${this.esc(line.unit)}" required value="${this.esc(formatQty(line.qty))}">
        </label>
        <label class="field">Need by <input name="need_by" type="date" required value="${this.esc(line.need_by)}"></label>
      </fieldset>`).join("");
    const form = check.can_resend ? `<form class="panel" data-check-resend novalidate>
      ${planningLines}
      <label class="field">What changed? (optional)<textarea name="note" rows="2"></textarea></label>
      <button type="submit" class="btn btn-primary">Send to Stores again</button>
      <div class="field-error" role="alert"></div>
    </form>` : "";
    const options = {
      id: "check-preview", title: "Stock check", number: check.no, status: UI.statusChip(label, tone),
      href: this.href(check.no), owner: next ? check.planner || "Planner" : "", nextStep: next,
      facets: [["Material request", UI.documentNumber(check.mr_no)],
        ...(check.planner ? [["Planner notified", this.esc(check.planner)]] : []),
        ...(replacement ? [["New stock check", replacement]] : [])],
      body: (check.reason ? UI.formSection("Reason", UI.tableText(check.reason)) : "") + form + '<div data-record-activity></div>',
      activity: [{ title: label, date: check.decided_at }],
    };
    const panel = body.closest("dialog");
    if (panel) UI.refreshPanel(panel, options);
    else body.innerHTML = Master.recordBack("#/store-check", "Stock checks") + UI.objectHeader(options) + options.body;
    void UI.activity((panel || body).querySelector("[data-record-activity]"), { type: "stock_check", id: check.no });
    const target = (panel || body).querySelector("[data-check-resend]");
    if (target) target.onsubmit = async (event) => {
      event.preventDefault();
      const lines = {};
      for (const line of target.querySelectorAll("[data-planner-line]")) {
        const changed = [...line.querySelectorAll("input")].filter((input) => input.value !== input.defaultValue);
        for (const input of changed) {
          const message = input.name === "qty" ? quantityError(input, { unit: input.dataset.unit }) :
            !input.value ? "Enter a needed-by date." : check.latest_need_by &&
              (input.value < businessToday() || input.value > check.latest_need_by) ?
                `Choose a date from ${UI.date(businessToday())} to ${UI.date(check.latest_need_by)}.` : "";
          if (input.name !== "qty") UI.fieldError(input, message);
          if (message) { input.focus(); return; }
        }
        if (changed.length) lines[line.dataset.plannerLine] = Object.fromEntries(changed.map((input) => [input.name, input.value]));
      }
      const result = await this.answer(check.no, "resend", { note: target.elements.note.value, lines },
        target.querySelector("[type=submit]"), target.querySelector("[role=alert]"));
      if (!result) return;
      const surface = panel ? panel.querySelector(".suite-side-body") : body;
      if (surface?.isConnected) this.showDecision({ ...check, replacement: result.check, can_resend: false }, surface);
      UI.toast(`Stock check ${result.check} sent · Waiting for Stores to confirm`, "success", this.href(result.check));
      if (panel?.isConnected && document.getElementById("scBody")) await this.reload();
    };
  },

  stockBasis(check) {
    if (check.lines.length && check.lines.every((line) => line.basis === "net")) {
      return "Stock was already counted in planning. Only deliveries bought for this need can be set aside here.";
    }
    return check.source_kind === "manual"
      ? "Uses free stock at this location after reservations and safety stock. An MRP run counts stock for planning only."
      : "";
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
      const outcome = data.created_requests ? (data.created_requests.includes(no) ? "Created" : "Updated") : "Linked";
      const status = this.requestOutcome(data, no, doc, outcome, false);
      const href = this.requestHref(doc);
      const ordered = (data.purchases || []).filter((line) => line.request_no === no).map((line) => {
        const item = check.lines.find((entry) => entry.item_code === line.item_code);
        return `${Master.qty(line.qty, line.uom)} · ${this.esc(item?.item_name || line.item_code)}`;
      });
      return `<li>${UI.documentNumber(no, { href })} · ${this.esc(status)}
        ${ordered.length ? `<ul class="u-list">${ordered.map((line) => `<li>${line}</li>`).join("")}</ul>` : ""}</li>`;
    });
    const basis = this.stockBasis(check);
    const items = (stock.length ? `<ul class="u-list">${stock.join("")}</ul>` : UI.recordEmpty("No stock was set aside."))
      + (basis ? `<p class="cell-muted u-mt-2">${this.esc(basis)}</p>` : "");
    const purchases = UI.formSection("Requested for purchase", requests.length ? `<ul class="u-list">${requests.join("")}</ul>` :
      UI.recordEmpty("No purchase request was created."));
    const facts = [["Material request", UI.documentNumber(check.mr_no, { href: `#/material-requests/${encodeURIComponent(check.mr_no)}` })],
      ["As of", UI.date(check.as_of)]];
    const dialog = body.closest("dialog");
    const options = {
      id: "check-preview", title: "Stock check", number: data.check, status: UI.statusChip("Confirmed", "done"),
      owner: next?.next_owner || "Stores", nextStep: next?.documents?.[0]?.status === "draft" && next.next_owner
        ? `Waiting for ${next.next_owner} to submit` : next?.message || "Review the material request",
      facets: facts, href: `#/store-check/${encodeURIComponent(data.check)}`, body: `<div id="scNote">${purchases}</div><div data-record-activity></div>`,
      items: UI.formSection("Stock set aside", items),
      insight: UI.stockInsight(check), activity: [{ title: "Stock check confirmed" }],
    };
    if (dialog) UI.refreshPanel(dialog, options);
    else {
      body.innerHTML = Master.recordBack("#/store-check", "Stock checks") + UI.objectHeader(options) +
        `<div id="scNote" class="doc-layout" role="status"><div class="doc-main">
          ${UI.card({ title: "Stock set aside", body: items })}${purchases}
        </div><aside class="doc-side">${options.insight}<div data-record-activity></div>${UI.card({ title: "Activity", body: UI.timeline(options.activity) })}</aside></div>`;
    }
    void UI.activity((dialog || body).querySelector("[data-record-activity]"), { type: "stock_check", id: check.no });
  },
};
