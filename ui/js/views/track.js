/** Read-only document and its path through purchasing. */
const TrackView = {
  href(no, documentOnly = false) {
    return `#/track/${encodeURIComponent(no)}${documentOnly ? "?view=document" : ""}`;
  },

  link(no, text = "Track", documentOnly = false) {
    return `<a class="btn btn-sm" href="${escapeHtml(this.href(no, documentOnly))}">${escapeHtml(text)}</a>`;
  },

  attach(container, route, id) {
    if (route === "purchase-orders" && !container.querySelector("#poInvoicesBox")) return;
    const recordRoutes = ["requisitions", "material-requests", "rfqs", "purchase-orders", "receiving", "invoices", "payments", "services"];
    const heading = container.querySelector(".page-header");
    if (id && id !== "new" && heading && Auth.can("track.view") && recordRoutes.includes(route)) {
      const bar = ExportList.actionsOf(heading);
      const primary = bar.querySelector(":scope > .btn-primary");
      if (primary) primary.insertAdjacentHTML("beforebegin", this.link(decodeURIComponent(id)));
      else bar.insertAdjacentHTML("beforeend", this.link(decodeURIComponent(id)));
    }
  },

  async render(container, { id, view } = {}) {
    if (!id) {
      const recent = this.recent();
      const search = `<form class="table-toolbar" data-track-search>
        <label class="table-search"><span class="sr-only">Document number</span>
          <input type="search" name="number" placeholder="Document number" required></label>
        <button class="btn btn-primary" type="submit">Find document</button></form>`;
      container.innerHTML = UI.pageHeader({ title: "Track", actions: search }) + UI.card({
        title: "Recent documents",
        body: `<div data-track-recent>${UI.loadingState(3, "Loading recent documents")}</div>`,
      });
      const form = container.querySelector("[data-track-search]");
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        const number = form.elements.number.value.trim();
        UI.fieldError(form.elements.number, number ? "" : "Enter a document number.");
        if (number) window.location.hash = this.href(number);
      });
      const host = container.querySelector("[data-track-recent]");
      const decided = await API.getJSON("/api/decisions/mine?limit=5").catch(() => ({ items: [] }));
      if (!host.isConnected) return;
      const recentRows = new Map(decided.items.map((row) => [row.no, row]));
      const numbers = [...new Set([...recent, ...recentRows.keys()])].slice(0, 8);
      host.innerHTML = UI.dataTable({ label: "Recent documents", empty: "No data yet",
        columns: [{ key: "document", label: "Document" }, { key: "status", label: "Status" },
          { key: "next", label: "Next step" }],
        rows: numbers.map((number) => ({ key: number, cells: {
          document: UI.documentNumber(number, { href: this.href(number) }), status: this.status(recentRows.get(number)?.status),
          next: UI.tableText(recentRows.get(number)?.message || "Open the document trail"),
        } })),
      });
      UI.bindTable(host);
      return;
    }
    const no = decodeURIComponent(id);
    const documentOnly = view === "document";
    const turn = Router.turn;
    let result;
    let trail;
    try {
      [result, trail] = await Promise.all([this.load(no, documentOnly),
        documentOnly ? this.load(no).catch(() => null) : null]);
    } catch (error) {
      if (Router.turn !== turn) return;
      container.innerHTML = error.status === 403 ? UI.noAccess({ what: "this document" }) :
        UI.errorState({ title: error.status === 404 ? "Document not found" : "The document could not load",
          text: "Check the document number or try again.", action: '<a class="btn" href="#/track">Find document</a>' });
      return;
    }
    if (Router.turn !== turn) return;
    this.recent(result.no || result.document || no);
    container.innerHTML = documentOnly ? this.document(result, trail) : this.chain(result);
    if (!documentOnly) void this.bindUndo(container, result.releases || [], id);
    const strip = container.querySelector("[data-track-progress] .stage-strip");
    if (strip) {
      strip.tabIndex = 0;
      strip.setAttribute("role", "region");
      strip.setAttribute("aria-label", "Document progress");
      const stages = [...strip.querySelectorAll(".stage")];
      for (const [index, stage] of stages.entries()) {
        Object.assign(stage.style, { minWidth: "88px", flexDirection: "column", alignItems: "center",
          textAlign: "center", gap: "5px", padding: "12px 8px", borderRight: "0" });
        stage.querySelector(".stage-name").style.whiteSpace = "normal";
        stage.querySelector(".stage-mark").style.zIndex = "1";
        if (index === stages.length - 1) continue;
        const connector = document.createElement("span");
        connector.setAttribute("aria-hidden", "true");
        Object.assign(connector.style, { position: "absolute", insetInline: "50% -50%", top: "22px", height: "2px",
          background: stage.classList.contains("stage-done") ? "var(--color-success)" : "var(--color-border)" });
        stage.prepend(connector);
      }
      const fade = () => {
        strip.style.maskImage = strip.scrollLeft + strip.clientWidth < strip.scrollWidth - 1
          ? "linear-gradient(to right, black calc(100% - 20px), transparent)" : "";
      };
      strip.addEventListener("scroll", fade, { passive: true });
      if (typeof ResizeObserver === "function") {
        const observer = new ResizeObserver(() => {
          if (!strip.isConnected) observer.disconnect();
          else fade();
        });
        observer.observe(strip);
      }
      fade();
    }
    this.bindItems(container);
    const list = container.querySelector("[data-track-table]");
    if (!list) return;
    const records = result.stages.flatMap((stage) => stage.items.map((item) => ({ ...item, stageTitle: stage.title })));
    UI.bindTable(list, { onOpen: (key, opener) => {
      const item = records[Number(key)];
      if (!item) return;
      if (!item.href) {
        UI.openPreview(container, { id: "trackMilestone", title: item.stageTitle, number: item.no,
          status: this.status(item.status), owner: item.who, href: this.href(item.no, true),
          nextStep: item.date ? "View related document" : "Awaiting response",
          items: "", activity: item.date ? [{ title: item.stageTitle, date: item.date, detail: item.who }] : [] }, { opener });
        return;
      }
      DashKit.openRow(container, { title: item.stageTitle, number: item.no,
        href: item.href, status: this.status(item.status), ...this.responsibility(result, item),
        amount: item.amount_restricted ? "Restricted" : item.amount == null ? "" : UI.wholeMoney(item.amount),
        items: this.itemTable((item.quantities || []).map((line) => ({ ...line, description: line.item }))),
        insight: this.insight(result, item.no), activity: this.activity(result, item.no),
        facets: [["Date", UI.date(item.date)], ["Quantity", !item.quantities?.length && item.qty != null
          ? escapeHtml(formatQty(item.qty)) : ""]] }, opener);
    } });
  },

  recent(number) {
    const { tenant, user_id: user } = Auth.me || {};
    if (!tenant || user == null) return [];
    const key = `procureos_track_recent:${tenant}:${user}`;
    try {
      const saved = JSON.parse(sessionStorage.getItem(key) || "[]");
      const numbers = Array.isArray(saved) ? saved.filter((entry) => typeof entry === "string") : [];
      if (number) sessionStorage.setItem(key, JSON.stringify([number, ...numbers.filter((entry) => entry !== number)].slice(0, 5)));
      return numbers.slice(0, 5);
    } catch { return []; }
  },

  load(no, documentOnly = false) {
    const query = new URLSearchParams({ no, document: String(documentOnly), activity: String(!documentOnly) });
    return API.getJSON(`/api/track?${query}`);
  },

  number(item) {
    return UI.documentNumber(item.no, { href: item.href });
  },

  status(value) {
    return value ? statusBadge(value) : "—";
  },

  quantities(item) {
    if (item.quantities?.length) return item.quantities.map((line) =>
      `<div>${line.item ? escapeHtml(line.item) + " · " : ""}<span class="nowrap">${escapeHtml(formatQty(line.qty, line.uom))}${line.uom ? " " + escapeHtml(UI.unit(line.uom)) : ""}</span></div>`).join("");
    return escapeHtml(formatQty(item.qty));
  },

  stageRows(stage) {
    return [
      ...stage.items.map((item, index) => [
        escapeHtml(index ? "" : stage.title), this.number(item), UI.date(item.date), this.status(item.status),
        this.quantities(item), item.amount_restricted ? "Restricted" : UI.money(item.amount), escapeHtml(item.who || "—"),
      ]),
      ...(stage.restricted ? [[escapeHtml(stage.items.length ? "" : stage.title), "Restricted", "—", "—", "—", "—", "—"]] : []),
    ];
  },

  chain(data) {
    const columns = [
      { key: "step", label: "Step" }, { key: "document", label: "Document" },
      { key: "date", label: "Date", width: 115 }, { key: "status", label: "Status", width: 216 },
    ];
    let key = 0;
    const rows = data.stages.flatMap((stage) => [
      ...stage.items.map((item) => ({
        key: key++, values: { date: item.date, status: item.status, qty: item.qty, amount: item.amount_restricted ? "" : item.amount },
        cells: { step: UI.tableText(stage.title), document: UI.recordButton(item.no),
          date: UI.tableText(UI.date(item.date)), status: this.status(item.status) },
      })),
      ...(stage.restricted ? [{ key: "restricted-" + stage.title, cells: { step: UI.tableText(stage.title), document: "Restricted" } }] : []),
    ]);
    const anchor = data.stages.flatMap((stage) => stage.items).find((item) => item.no === data.document && item.href);
    const header = UI.objectHeader({ title: "Track", number: data.document, status: this.status(anchor?.status),
      ...(anchor ? this.responsibility(data, anchor) : {}),
      amount: anchor?.amount_restricted ? "Restricted" : anchor?.amount == null ? "" : UI.wholeMoney(anchor.amount),
      actions: this.link(data.document, "View document", true) });
    const records = UI.card({ title: "Linked records", body: `<div data-track-table>${UI.dataTable({
        label: "Linked records", columns, rows, open: true, minWidth: 580, empty: "No linked records",
      })}</div>` });
    const { strip, card } = this.progress(data);
    return header + strip + this.layout(card + records + this.lineGroups(data.line_groups || []),
      this.autopilotCard(data) + this.insight(data, data.document) + this.activityCard(data));
  },

  progress(data) {
    if (!data.stages.length) return { strip: "", card: "" };
    const byStage = new Map(data.stages.map((stage) => [stage.stage, stage]));
    const stages = [
      ["ERP upload", "production_order"], ["Stock check", "material_request"], ["Request", "request"],
      ["Approval", "request_approval"], ["Order", "rfq", "po", "po_approval"],
      ["Supplier confirms", "acknowledgement"], ["Receipt", "goods_receipt", "service_entry"],
      ["Invoice", "invoice", "invoice_approval"], ["Payment", "payment_run", "payment"],
    ].map(([title, ...keys]) => {
      const entries = keys.map((key) => byStage.get(key)).filter(Boolean);
      return { title, items: entries.flatMap((entry) => entry.items), restricted: entries.some((entry) => entry.restricted) };
    });
    const blocked = new Set(["held", "rejected", "blocked", "failed", "change_asked", "change_requested"]);
    const waiting = new Set(["pending", "waiting", "draft", "awaiting_approval", "pending_approval", "awaiting_acknowledgement"]);
    const attention = stages.findIndex(({ items }) => items.some(({ status }) => blocked.has(status) || waiting.has(status)));
    const latest = stages.findLastIndex(({ items }) => items.length);
    const active = attention >= 0 ? attention : latest;
    const steps = stages.map(({ title, items, restricted }, index) => {
      const item = items.find(({ status }) => blocked.has(status) || waiting.has(status)) || items.at(-1);
      const when = item?.date ? UI.date(item.date) : "";
      // what happened at the step in a few words (the record and its status), never a bare tick
      const what = item ? [item.no, String(item.status || "").replace(/_/g, " ")].filter(Boolean).join(" ") : "";
      return {
        name: title,
        meta: !item && restricted ? "Restricted" : !item ? "Not started" : [what, item.who, when].filter(Boolean).join(" · "),
        state: !item ? "todo" : index === active && blocked.has(item.status) ? "blocked" : index === active ? "current" :
          index < active ? "done" : "waiting",
        current: index === active,
        href: item?.href || items.findLast((entry) => entry.href)?.href || "",
      };
    });
    const current = active >= 0 ? stages[active] : null;
    const currentItem = current?.items.find(({ status }) => blocked.has(status) || waiting.has(status)) || current?.items.at(-1);
    const change = ["change_asked", "change_requested"].includes(currentItem?.status);
    const card = currentItem ? UI.card({
      title: current.title + " · Current step",
      actions: currentItem.href ? `<a class="btn btn-sm" href="${escapeHtml(currentItem.href)}">${change ? "Review change" : "Open document"}</a>`
        : this.link(currentItem.no, "View document", true),
      body: `${UI.documentNumber(currentItem.no)} ${this.status(currentItem.status)}
        ${UI.facts([["Date", UI.date(currentItem.date)], ["Owner", escapeHtml(currentItem.who || "—")],
          ["Amount", currentItem.amount_restricted ? "Restricted" : UI.wholeMoney(currentItem.amount)],
          ["Next step", escapeHtml(this.responsibility(data, currentItem).nextStep)]])}
        ${this.insight(data, currentItem.no)}`,
    }) : "";
    const chips = [...new Set((data.line_groups || []).flatMap((group) => group.lines.map((line) => line.item)))];
    const strip = `<div class="u-stack" data-track-progress>
      ${chips.length ? `<div class="btn-row" style="flex-wrap:wrap">${chips.map((item) => UI.pill(item, "info")).join("")}</div>` : ""}
      ${UI.stageStrip({ stages: steps, label: "Document stages", bare: true })}</div>`;
    return { strip, card };
  },

  autopilotCard(data) {
    const activity = this.activity(data).filter((row) => row.detail === "Autopilot").slice(-3).reverse();
    const releases = data.releases || [];
    if (!activity.length && !releases.length) return "";
    const schedule = releases.map((release, index) => `<p>
      ${UI.documentNumber(release.no, { href: release.href })} · ${escapeHtml(release.supplier)}<br>
      Dispatch scheduled for ${UI.dateTime(release.available_at)} <span data-track-undo="${index}"></span></p>`).join("");
    return UI.card({ title: "Autopilot on this trail", body: schedule + (activity.length ? this.activityLines(activity) : "") });
  },

  async bindUndo(container, releases, id) {
    if (!Auth.can("po.create", "sourcing.route_approve")) return;
    await Promise.all(releases.map(async (row, index) => {
      const host = container.querySelector(`[data-track-undo="${index}"]`);
      const path = `/api/purchase-orders/${encodeURIComponent(row.no)}`;
      const decision = await API.getJSON(path + "/buying-decision").catch(() => null);
      if (!host?.isConnected || !decision?.release?.can_undo) return;
      host.innerHTML = '<button type="button" class="btn btn-sm">Undo</button>';
      const button = host.querySelector("button");
      button.onclick = () => ConfigUI.open(container, {
        title: "Undo automatic purchase", opener: button, action: "Undo purchase", success: "Automatic purchase undone",
        fields: UI.documentNumber(row.no), submit: ({ reason }) => API.postJSON(path + "/undo", {
          version: decision.version, reason,
        }),
        onSaved: () => this.render(container, { id }),
      });
    }));
  },

  lineGroups(groups) {
    if (!groups.length) return "";
    const columns = [
      { key: "item", label: "Item" },
      { key: "qty", label: "Needed", numeric: true, width: 110 },
      { key: "stock", label: "From stock", numeric: true, width: 110 },
    ];
    const tones = { Held: "held", "Covered by stock": "approved", "Being bought": "info", "Waiting for stock check": "waiting" };
    const body = groups.map(({ order_no, state, reason, lines }) => {
      const rows = lines.map((line, key) => ({
        key, values: { qty: line.qty, stock: line.stock },
        cells: {
          item: this.itemDetail({ ...line, description: line.item, from_stock: line.stock, source: order_no }),
          qty: UI.tableText([formatQty(line.qty, line.uom), UI.unit(line.uom)].filter(Boolean).join(" ")),
          stock: UI.tableText(formatQty(line.stock, line.uom)),
        },
      }));
      return `<details class="track-line-group"><summary><span class="track-line-summary">
        ${UI.documentNumber(order_no)}${UI.statusChip(state, tones[state])}
        <span class="cell-muted">${escapeHtml(plural(lines.length, "line"))}</span>
        ${reason ? UI.tableText(UI.displayText(reason), "cell-muted") : ""}
        </span></summary><div data-track-lines>${UI.dataTable({ label: `${order_no} · ${state}`, columns, rows, minWidth: 420 })}</div></details>`;
    }).join("");
    return UI.card({ title: "Lines by status", cls: "u-mt-3", body });
  },

  documentFacts(data) {
    return [
      ["Date", UI.date(data.date)],
      ...(data.supplier ? [["Supplier", escapeHtml(data.supplier)]] : []),
      ...(data.plant ? [["Plant", escapeHtml(data.plant)]] : []),
      ...(data.supplier_reference ? [["Supplier Invoice", escapeHtml(data.supplier_reference)]] : []),
      ...(data.due_date ? [["Due Date", UI.date(data.due_date)]] : []),
    ];
  },

  activity(chain, no) {
    return (chain.activity || []).filter((row) => !no || row.no === no).map((row) => ({
      title: this.actionWords(row.decision?.action || row.action, row.decision?.decision),
      date: row.at, detail: row.actor_name || (row.actor?.includes(":") ? "System" : row.actor) || UI.actor(row),
    }));
  },

  actionWords(value, decision) {
    const actions = {
      "request.create": "Request created", "request.submit": "Request submitted", "request.version": "Request revised",
      "request.approve": "Request approval checked", "request.approved": "Request approved",
      "po.create": "Order created", "po.draft": "Order drafted", "po.issue": "Order issue checked",
      "po.submit": "Sent for approval", "po.approve_step": "Approval step completed",
      "po.approve": "Approval step completed", "po.approved": "Order approved", "po.auto_approve": "Order approved automatically",
      "po.return": "Sent back for changes", "po.reject": "Order rejected",
      "po.send": "Sent to supplier", "po.acknowledge": "Supplier confirmed", "po.revise": "Order revised",
      "po.version_issued": "Order version issued",
      "po.cancel": "Order cancelled", "autopilot.po_prepare": "Order prepared for dispatch",
      "autopilot.decision": "Policy checked", "rfq.create": "Quotation request created",
      "rfq.send": "Suppliers invited to quote", "rfq.award": "Supplier selected",
      "grn.post": "Goods receipt posted", "invoice.enter": "Invoice entered", "invoice.match": "Invoice match checked",
      "invoice.evidence": "Invoice documents attached", "invoice.authorise": "Invoice authorised",
      "invoice.approve": "Invoice approved", "invoice.reject": "Invoice rejected", "invoice.cancel": "Invoice cancelled",
      "invoice.duplicate": "Duplicate invoice identified", "invoice.release_block": "Invoice block released",
      "invoice.variance_accepted": "Price difference accepted", "invoice.supplier_asked": "Supplier asked for a correction",
      "invoice.query_sent": "Query sent to supplier", "invoice.book": "Invoice booked", "payment.record": "Payment recorded",
    };
    const code = String(value || "");
    const label = actions[code] || (code.startsWith("po.") ? "Order updated"
      : code.startsWith("invoice.") ? "Invoice updated" : Terms.plain((code || "recorded").replaceAll(".", "_")));
    return decision === "stop" ? `${label} · Held` : label;
  },

  activityLines(events) {
    return `<ol class="suite-timeline">${events.map(({ title, detail, date }) => {
      const when = date && (/^\d{4}-\d{2}-\d{2}$/.test(date) ? UI.date(date) : UI.dateTime(date));
      return `<li><div style="display:flex;align-items:baseline;column-gap:4px;flex-wrap:wrap"><strong>${UI.documentText(title)}</strong>
        ${detail ? `<span class="cell-muted"> · ${escapeHtml(detail)}</span>` : ""}
        ${when ? `<time class="cell-muted"> · ${escapeHtml(when)}</time>` : ""}</div></li>`;
    }).join("")}</ol>`;
  },

  async previewData(no) {
    const [document, trail] = await Promise.allSettled([UI.readWithin(this.load(no, true)), UI.readWithin(this.load(no))]);
    const data = document.status === "fulfilled" ? document.value : null;
    const chain = trail.status === "fulfilled" ? trail.value : {};
    if (!data && !chain.activity) throw document.reason || trail.reason;
    const activity = this.activity(chain, no);
    if (!activity.length && data?.date) activity.push({ title: "Document recorded", date: data.date, detail: data.who });
    return {
      ...(data ? { status: this.status(data.status), ...this.responsibility(chain, data),
        amount: data.amount_restricted ? "Restricted" : data.amount == null ? "" : UI.money(data.amount, true),
        facets: this.documentFacts(data), items: this.itemTable(data.lines) } : {}),
      insight: this.insight(chain, no), activity,
    };
  },

  itemTable(lines = []) {
    const labels = { description: "Item", qty: "Quantity", uom: "Unit", due: "Due Date", accepted: "Accepted",
      rejected: "Rejected", unit_price: "Unit Price", amount: "Amount" };
    const keys = Object.keys(labels).filter((key) => lines.some((line) => Object.hasOwn(line, key)));
    if (!keys.length) return "";
    const amounts = ["amount", "unit_price"];
    const measures = ["qty", "accepted", "rejected"];
    const columns = keys.map((key) => ({ key, label: labels[key], numeric: [...amounts, ...measures].includes(key) }));
    const value = (line, key) => {
      if (key === "due") return UI.date(line[key]);
      if (amounts.includes(key)) return UI.money(line[key], true);
      if (measures.includes(key)) return formatQty(line[key], line.uom);
      if (key === "uom") return UI.unit(line[key]);
      return line[key] ?? "—";
    };
    const rows = lines.map((line, key) => ({ key, values: line,
      cells: Object.fromEntries(keys.map((field) => [field, field === "description" ? this.itemDetail(line) : UI.tableText(value(line, field))])),
    }));
    return `<div data-track-lines>${UI.dataTable({ label: "Items", columns, rows, minWidth: keys.length > 4 ? 540 : 310 })}</div>`;
  },

  itemDetail(line) {
    const unit = UI.unit(line.uom);
    const quantity = (value) => value == null ? "" : escapeHtml([formatQty(value, line.uom), unit].filter(Boolean).join(" "));
    const source = UI.documentInfo(line.source) ? UI.documentText(line.source) :
      escapeHtml({ manual: "Requested by a person", production: "Production order", production_order: "Production order",
        mrp: "MRP", erp_mrp: "ERP MRP", local_mrp: "MRP", joiner: "Joiner plan", joiner_plan: "Joiner plan",
        erp_pr: "ERP upload", reorder_point: "Reorder point" }[line.source_kind] || "");
    const facts = [
      ["Quantity", quantity(line.requested_qty ?? line.need_qty ?? line.qty)],
      ["From stock", quantity(line.from_stock ?? line.stock_used ?? line.stock)],
      ["Set aside", quantity(line.reserved_qty)], ["Issued", quantity(line.issued_qty)],
      ["Extra needed at stock check", quantity(line.buy_qty ?? line.short_qty)], ["Source", source],
      ["Price basis", escapeHtml(line.price_basis || "")],
      ["Unit price", line.unit_price == null ? "" : UI.money(line.unit_price, true)],
    ];
    return `<details><summary>${escapeHtml(line.description || "Item details")}</summary>${UI.facets(facts)}</details>`;
  },

  bindItems(root) {
    root.querySelectorAll("[data-track-lines]").forEach((table) => UI.bindTable(table));
  },

  responsibility(chain, record) {
    const pending = chain?.stages?.filter((stage) => stage.stage?.endsWith("_approval"))
      .flatMap((stage) => stage.items).find((item) => item.no === record.no && item.status === "pending");
    if (pending) return { owner: pending.who || record.who, nextStep: "Waiting for approval" };
    const latest = chain?.activity?.findLast((row) => row.no === record.no && row.decision)?.decision;
    if (latest?.decision === "stop") return { owner: latest.owner || record.who, nextStep: "Review the purchasing stop" };
    const stage = chain?.stages?.find((entry) => entry.items.some((item) => item.no === record.no));
    const kind = stage?.stage || record.kind || chain?.kind;
    const next = record.status === "sent" ? (kind === "rfq" ? "Wait for supplier quotes" : "Wait for the supplier to confirm")
      : this.nextFor(record.status) || this.nextFor(kind);
    return { owner: record.who, nextStep: next || "Review linked records" };
  },

  nextFor(key) {
    return {
      acknowledged: "Receive goods against the order", awaiting_acknowledgement: "Wait for the supplier to confirm",
      change_asked: "Review the change the supplier asked for", change_requested: "Review the change the supplier asked for",
      part_received: "Receive the outstanding items", blocked: "Review the reason for the hold",
      awaiting_authorisation: "Authorise the invoice", awaiting_approval: "Review the approval",
      waiting: "Check with the assigned owner", draft: "Review and submit the draft",
      production_order: "Check material availability", material_request: "Review stock coverage",
      request: "Follow up on sourcing", rfq: "Review supplier quotes", po: "Check order fulfilment",
      goods_receipt: "Match the supplier invoice", invoice: "Review the payment status",
      payment: "Review settlement", paid: "Payment complete", closed: "Document closed",
    }[key];
  },

  insight(chain, no) {
    const latest = chain?.activity?.findLast((row) => row.no === no && row.decision?.reason);
    return latest ? UI.insight({
      summary: latest.decision.reason,
      details: UI.facts([
        ["Triggered by", escapeHtml(latest.actor_name || "Autopilot")],
        ["When", UI.dateTime(latest.at)],
        ["Policy version", escapeHtml(latest.decision.policy_revision ?? "")],
      ]),
    }) : "";
  },

  activityCard(chain, no) {
    const activity = this.activity(chain ?? {}, no).slice().reverse();
    const groups = Map.groupBy(activity, (event) => (event.date || "").slice(0, 10));
    const timeline = [...groups].map(([day, events], index) => `<details${index === 0 ? " open" : ""}>
      <summary>${UI.date(day)} · ${escapeHtml(plural(events.length, "event"))}</summary>
      ${this.activityLines(events.slice(0, 4))}${events.length > 4 ? `<details><summary>More events</summary>
        ${this.activityLines(events.slice(4))}</details>` : ""}</details>`).join("");
    const body = chain == null ? UI.recordEmpty("Activity could not load.") : !activity?.length
      ? UI.recordEmpty("No activity recorded.") : timeline;
    return UI.card({ title: "Activity", body });
  },

  layout(main, side) {
    return `<div class="doc-layout u-mt-3"><div class="doc-main">${main}</div><aside class="doc-side">${side}</aside></div>`;
  },

  document(data, chain) {
    return UI.objectHeader({ title: data.title, number: data.no, status: this.status(data.status), facets: this.documentFacts(data),
      ...this.responsibility(chain, data), amount: data.amount_restricted ? "Restricted" : data.amount != null ? UI.money(data.amount, true) : "",
      actions: this.link(data.no) }) +
      this.layout(UI.card({ title: "Items", body: this.itemTable(data.lines) || UI.recordEmpty("No items recorded.") }),
        this.insight(chain, data.no) + this.activityCard(chain, data.no));
  },

  table(headings, rows, empty = "No records") {
    if (!rows.length) return UI.emptyState({ title: empty, compact: true });
    return `<section class="card"><div class="table-wrap"><table class="data-table">
      <thead><tr>${headings.map((label) => `<th scope="col">${escapeHtml(label)}</th>`).join("")}</tr></thead>
      <tbody>${rows.map((row) => `<tr>${row.map((cell) => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody>
      </table></div></section>`;
  },
};
