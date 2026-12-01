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
    container.querySelectorAll("[data-track-lines]").forEach((table) => UI.bindTable(table));
    const list = container.querySelector("[data-track-table]");
    if (!list) return;
    const records = documentOnly ? [] : result.stages.flatMap((stage) => stage.items);
    UI.bindTable(list, { onOpen: (key, opener) => {
      const item = records[Number(key)];
      if (!item?.href) return;
      UI.openPreview(container, { id: "trackRecord", title: item.title || item.supplier || "Document", number: item.no,
        href: item.href, status: this.status(item.status),
        facets: [["Owner", escapeHtml(item.who)], ["Date", UI.date(item.date)],
          ["Amount", item.amount_restricted ? "Restricted" : UI.money(item.amount, true)]],
        body: this.quantities(item),
      }, { opener });
    } });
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
      `<div>${line.item ? escapeHtml(line.item) + " · " : ""}<span class="nowrap">${escapeHtml(formatQty(line.qty))}${line.uom ? " " + escapeHtml(UI.unit(line.uom)) : ""}</span></div>`).join("");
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
      { key: "step", label: "Step", width: 132 }, { key: "document", label: "Document", width: 188 },
      { key: "date", label: "Date", width: 104 }, { key: "status", label: "Status", width: 120 },
      { key: "qty", label: "Quantity", numeric: true }, { key: "amount", label: "Amount", width: 115, numeric: true },
      { key: "owner", label: "Owner", width: 125 },
    ];
    let key = 0;
    const rows = data.stages.flatMap((stage) => [
      ...stage.items.map((item) => ({
        key: key++, values: { date: item.date, status: item.status, qty: item.qty, amount: item.amount_restricted ? "" : item.amount },
        cells: { step: UI.tableText(stage.title), document: item.href ? UI.recordButton(item.no) : UI.tableText(item.no, "doc-no"),
          date: UI.tableText(UI.date(item.date)), status: this.status(item.status),
          qty: this.quantityCell(item), amount: UI.tableText(item.amount_restricted ? "Restricted" : UI.wholeMoney(item.amount), "num"),
          owner: UI.tableText(item.who || "—") },
      })),
      ...(stage.restricted ? [{ key: "restricted-" + stage.title, cells: { step: UI.tableText(stage.title), document: "Restricted" } }] : []),
    ]);
    return UI.objectHeader({ title: "Document trail", number: data.document }) +
      (data.releases || []).map((release) => UI.callout("info", "Scheduled dispatch",
        `<span class="doc-no">${escapeHtml(release.no)}</span> · ${escapeHtml(release.supplier)} · ${UI.dateTime(release.available_at)} · <a href="${escapeHtml(release.href)}">Open PO</a>`)).join("") +
      UI.card({ title: "Linked records", cls: "u-mt-3", body: `<div data-track-table>${UI.dataTable({
        label: "Linked records", columns, rows, minWidth: 865, open: true, empty: "No linked records",
      })}</div>` }) + this.lineGroups(data.line_groups || []) +
      (data.activity?.length ? AutopilotUI.flowActivity(data.activity) : "");
  },

  quantityCell(item) {
    const quantities = item.quantities?.map(({ item, qty, uom }) =>
      [item, [formatQty(qty), UI.unit(uom)].filter(Boolean).join(" ")].filter(Boolean).join(" ")) || [];
    return UI.tableText(quantities.length ? quantities.join(" · ") : formatQty(item.qty), "num");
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
          item: UI.tableText(line.item), qty: UI.tableText([formatQty(line.qty), UI.unit(line.uom)].filter(Boolean).join(" ")),
          stock: UI.tableText(formatQty(line.stock)),
        },
      }));
      return `<details class="track-line-group"><summary><span class="track-line-summary">
        <span class="doc-no">${escapeHtml(order_no)}</span>${UI.statusChip(state, tones[state])}
        <span class="cell-muted">${escapeHtml(plural(lines.length, "line"))}</span>
        ${reason ? UI.tableText(UI.displayText(reason), "cell-muted") : ""}
        </span></summary><div data-track-lines>${UI.dataTable({ label: `${order_no} · ${state}`, columns, rows, minWidth: 420 })}</div></details>`;
    }).join("");
    return UI.card({ title: "Lines by status", cls: "u-mt-3", body });
  },

  document(data) {
    const facts = [
      ["Date", UI.date(data.date)],
      ["Owner", escapeHtml(data.who || "—")],
      ...(data.supplier ? [["Supplier", escapeHtml(data.supplier)]] : []),
      ...(data.plant ? [["Plant", escapeHtml(data.plant)]] : []),
      ...(data.supplier_reference ? [["Supplier Invoice", escapeHtml(data.supplier_reference)]] : []),
      ...(data.due_date ? [["Due Date", UI.date(data.due_date)]] : []),
      ...(data.amount != null || data.amount_restricted ? [["Amount", data.amount_restricted ? "Restricted" : UI.money(data.amount, true)]] : []),
    ];
    const labels = { description: "Item", qty: "Quantity", uom: "Unit", due: "Due Date", accepted: "Accepted",
      rejected: "Rejected", unit_price: "Unit Price", amount: "Amount" };
    const keys = Object.keys(labels).filter((key) => data.lines.some((line) => Object.hasOwn(line, key)));
    const amounts = ["amount", "unit_price"];
    const measures = ["qty", "accepted", "rejected"];
    const columns = keys.map((key) => ({ key, label: labels[key], numeric: [...amounts, ...measures].includes(key) }));
    const value = (line, key) => {
      if (key === "due") return UI.date(line[key]);
      if (amounts.includes(key)) return UI.money(line[key], true);
      if (measures.includes(key)) return formatQty(line[key]);
      if (key === "uom") return UI.unit(line[key]);
      return line[key] ?? "—";
    };
    const rows = data.lines.map((line, key) => ({ key, values: line,
      cells: Object.fromEntries(keys.map((field) => [field, UI.tableText(value(line, field))])),
    }));
    return UI.objectHeader({ title: data.title, number: data.no, status: this.status(data.status), facets: facts, actions: this.link(data.no) }) +
      (columns.length ? UI.card({ title: "Lines", cls: "u-mt-3", body: `<div data-track-table>${UI.dataTable({
        label: "Lines", columns, rows, minWidth: 600,
      })}</div>` }) : "");
  },

  table(headings, rows, empty = "No records") {
    if (!rows.length) return UI.emptyState({ title: empty, compact: true });
    return `<section class="card"><div class="table-wrap"><table class="data-table">
      <thead><tr>${headings.map((label) => `<th scope="col">${escapeHtml(label)}</th>`).join("")}</tr></thead>
      <tbody>${rows.map((row) => `<tr>${row.map((cell) => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody>
      </table></div></section>`;
  },
};
