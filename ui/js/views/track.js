/** Read-only document and its path through purchasing. */
const TrackView = {
  href(no, documentOnly = false) {
    return `#/track/${encodeURIComponent(no)}${documentOnly ? "?view=document" : ""}`;
  },

  link(no, text = "Track", documentOnly = false) {
    return `<a class="btn btn-sm" href="${escapeHtml(this.href(no, documentOnly))}">${escapeHtml(text)}</a>`;
  },

  attach(container, route, id) {
    const recordRoutes = ["requisitions", "material-requests", "rfqs", "purchase-orders", "receiving", "invoices", "payments", "services"];
    const heading = container.querySelector(".page-header");
    if (id && id !== "new" && heading && Auth.can("track.view") && recordRoutes.includes(route)) {
      ExportList.actionsOf(heading).insertAdjacentHTML("beforeend", this.link(decodeURIComponent(id)));
    }
  },

  async render(container, { id, view } = {}) {
    if (!id) {
      container.innerHTML = `<div class="page-header"><h1>Track</h1></div>${UI.emptyState({ title: "Enter a document number in search", compact: true })}`;
      return;
    }
    const no = decodeURIComponent(id);
    const documentOnly = view === "document";
    const turn = Router.turn;
    const result = await this.load(no, documentOnly);
    if (Router.turn !== turn) return;
    container.innerHTML = documentOnly ? this.document(result) : this.chain(result);
  },

  load(no, documentOnly = false) {
    const query = new URLSearchParams({ no, document: String(documentOnly), activity: String(!documentOnly) });
    return API.getJSON(`/api/track?${query}`);
  },

  number(item) {
    const number = escapeHtml(item.no);
    return item.href ? `<a class="doc-no" href="${escapeHtml(item.href)}">${number}</a>` : `<span class="doc-no">${number}</span>`;
  },

  status(value) {
    return value ? statusBadge(value) : "—";
  },

  quantities(item) {
    if (item.quantities?.length) return item.quantities.map((line) =>
      `<div>${line.item ? escapeHtml(line.item) + " · " : ""}<span class="nowrap">${escapeHtml(formatQty(line.qty))}${line.uom ? " " + escapeHtml(line.uom) : ""}</span></div>`).join("");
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
    return `<div class="page-header"><h1>Track <span class="doc-no">${escapeHtml(data.document)}</span></h1></div>`
      + (data.releases || []).map((release) => UI.callout("info", "Scheduled dispatch",
        `${escapeHtml(release.no)} · ${escapeHtml(release.supplier)} · ${escapeHtml(UI.dateTime(release.available_at))} · <a href="${escapeHtml(release.href)}">Open PO</a>`)).join("")
      + this.table(["Step", "Document", "Date", "Status", "Quantity", "Amount", "Who"],
        data.stages.flatMap((stage) => this.stageRows(stage)), "No linked records")
      + this.lineGroups(data.line_groups || [])
      + (data.activity?.length ? AutopilotUI.flowActivity(data.activity) : "");
  },

  lineGroups(groups) {
    if (!groups.length) return "";
    return UI.card({ title: "Lines by status", body: groups.map((group) =>
      `<details class="ap-record"><summary>${escapeHtml(group.order_no)} · ${escapeHtml(group.state)} · ${escapeHtml(plural(group.lines.length, "line"))}${group.reason ? ` · ${escapeHtml(group.reason)}` : ""}</summary>
      ${this.table(["Item", "Needed", "From stock"], group.lines.map((line) => [escapeHtml(line.item),
        `${escapeHtml(formatQty(line.qty))} ${escapeHtml(line.uom)}`, escapeHtml(formatQty(line.stock))]))}</details>`).join("") });
  },

  document(data) {
    const facts = [
      ["Status", this.status(data.status)],
      ["Date", UI.date(data.date)],
      ["Who", escapeHtml(data.who || "—")],
      ...(data.supplier ? [["Supplier", escapeHtml(data.supplier)]] : []),
      ...(data.plant ? [["Plant", escapeHtml(data.plant)]] : []),
      ...(data.supplier_reference ? [["Supplier Invoice", escapeHtml(data.supplier_reference)]] : []),
      ...(data.due_date ? [["Due Date", UI.date(data.due_date)]] : []),
      ...(data.amount != null || data.amount_restricted ? [["Amount", data.amount_restricted ? "Restricted" : UI.money(data.amount)]] : []),
    ];
    const labels = { description: "Item", qty: "Quantity", uom: "Unit", due: "Due Date", accepted: "Accepted",
      rejected: "Rejected", unit_price: "Unit Price", amount: "Amount" };
    const columns = Object.keys(labels).filter((key) => data.lines.some((line) => Object.hasOwn(line, key)));
    const value = (line, key) => {
      if (key === "due") return UI.date(line[key]);
      if (["amount", "unit_price"].includes(key)) return UI.money(line[key]);
      if (["qty", "accepted", "rejected"].includes(key)) return escapeHtml(formatQty(line[key]));
      return escapeHtml(line[key] ?? "—");
    };
    return `<div class="page-header"><div><div class="cell-muted">${escapeHtml(data.title)}</div>
      <h1 class="doc-no">${escapeHtml(data.no)}</h1></div><div class="page-actions">${this.link(data.no)}</div></div>
      <section class="card"><div class="card-body"><dl class="cx-dl">${facts.map(([label, reading]) =>
        `<dt>${label}</dt><dd>${reading}</dd>`).join("")}</dl></div></section>
      ${columns.length ? this.table(columns.map((key) => labels[key]),
        data.lines.map((line) => columns.map((key) => value(line, key)))) : ""}`;
  },

  table(headings, rows, empty = "No records") {
    if (!rows.length) return UI.emptyState({ title: empty, compact: true });
    return `<section class="card"><div class="table-wrap"><table class="data-table">
      <thead><tr>${headings.map((label) => `<th scope="col">${escapeHtml(label)}</th>`).join("")}</tr></thead>
      <tbody>${rows.map((row) => `<tr>${row.map((cell) => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody>
      </table></div></section>`;
  },
};
