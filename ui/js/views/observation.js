/** Stock, deliveries and commitments for observers. */
const ReadOnlyView = {
  create(name, title, columns, empty) {
    return {
      async render(container) {
        const turn = Router.turn;
        container.innerHTML = `<div class="page-header"><h1>${title}</h1></div>${UI.skeletonRows(6, "Loading records")}`;
        const data = await API.getJSON(`/api/read-only/${name}`);
        if (Router.turn !== turn) return;
        const open = name !== "stock";
        const rows = data.map((row, key) => ({
          key, values: row,
          cells: Object.fromEntries(columns.map(({ key: field, format }) => [field,
            field === "item" && open ? UI.recordButton(row.item || row.supplier, row.no)
              : field === "supplier" && name === "commitments" ? UI.recordButton(row.supplier, row.no)
              : format ? format(row[field]) : UI.tableText(row[field] ?? "—")])),
        }));
        const filters = '<label class="field"><span class="sr-only">Search records</span><input type="search" placeholder="Search records" data-observer-search></label>';
        container.innerHTML = `<div class="page-header page-header-row"><div><h1>${title}</h1>
          <span class="cell-muted">${plural(rows.length, "record")}</span></div><div class="page-actions">${filters}</div></div>` +
          UI.card({ body: `<div data-observer-table>${UI.dataTable({
            label: title, columns, rows, minWidth: open ? 750 : 675, open, empty,
          })}</div>` });
        const table = UI.bindTable(container.querySelector("[data-observer-table]"), { onOpen: (key, opener) => {
          const row = data[Number(key)];
          UI.openPreview(container, {
            id: "observerRecord", title: row.item || row.supplier || "Purchase order", number: row.no,
            href: TrackView.href(row.no, true), status: TrackView.status(row.status),
            facets: columns.filter(({ key: field }) => !["item", "status"].includes(field)).map(({ label, key: field, format }) =>
              [label, field === "amount" ? UI.money(row[field], true) : format ? format(row[field]) : escapeHtml(row[field])]),
          }, { opener });
        } });
        const search = container.querySelector("[data-observer-search]");
        search.value = Router.context?.params?.search || "";
        table.search(search.value);
        UI.bindSearch(search, (value) => {
          Router.rememberFilters({ search: value || null });
          table.search(value);
        });
      },
    };
  },

  stock() {
    return this.create("stock", "Plant stock", [
      { key: "item", label: "Item" }, { key: "plant", label: "Plant" },
      { key: "unit", label: "Unit", width: 64, format: (value) => UI.tableText(UI.unit(value)) },
      ...[["on_hand", "On hand"], ["reserved", "Reserved"], ["available", "Available"], ["on_order", "On order"]]
        .map(([key, label]) => ({ key, label, width: 92, numeric: true, format: (value) => Master.qty(value) })),
    ], "No stock to show");
  },

  inbound() {
    return this.create("inbound", "Inbound deliveries", [
      { key: "item", label: "Item / order" }, { key: "supplier", label: "Supplier", width: 135 }, { key: "plant", label: "Plant", width: 106 },
      { key: "unit", label: "Unit", width: 62, format: (value) => UI.tableText(UI.unit(value)) },
      { key: "remaining", label: "Remaining", width: 92, numeric: true, format: (value) => UI.tableText(formatQty(value), "num") },
      { key: "due", label: "Due", width: 110, format: (value) => UI.tableText(UI.date(value)) },
      { key: "status", label: "Status", width: 110, format: (value) => TrackView.status(value) },
    ], "No inbound deliveries");
  },

  commitments() {
    return this.create("commitments", "Open PO commitments", [
      { key: "supplier", label: "Supplier / order" }, { key: "plant", label: "Plant", width: 130 },
      { key: "due", label: "Due", width: 110, format: (value) => UI.tableText(UI.date(value)) },
      { key: "status", label: "Status", width: 115, format: (value) => TrackView.status(value) },
      { key: "amount", label: "Amount", width: 145, numeric: true, format: (value) => UI.tableText(UI.wholeMoney(value), "num") },
    ], "No open purchase orders");
  },
};
