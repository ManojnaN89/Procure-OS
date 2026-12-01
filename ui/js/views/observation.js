/** Stock, deliveries and commitments for observers. */
const ReadOnlyView = {
  create(name, title, columns, empty, note) {
    return {
      async render(container) {
        const turn = Router.turn;
        const data = await API.getJSON(`/api/read-only/${name}`);
        if (Router.turn !== turn) return;
        const rows = data.map((row) => columns.map(([, field, format]) =>
          format ? format(row) : escapeHtml(row[field] ?? "—")));
        container.innerHTML = `<div class="page-header"><h1>${title}${note ? UI.info(note) : ""}</h1></div>`
          + TrackView.table(columns.map(([label]) => label), rows, empty);
      },
    };
  },

  stock() {
    return this.create("stock", "Plant Stock", [
      ["Item", "item"], ["Plant", "plant"], ["Unit", "unit"], ["On Hand", "on_hand"],
      ["Reserved", "reserved"], ["Available", "available"], ["On Order", "on_order"],
    ], "No stock to show");
  },

  inbound() {
    return this.create("inbound", "Inbound Deliveries", [
      ["Order", "no"], ["Supplier", "supplier"], ["Plant", "plant"], ["Item", "item"], ["Unit", "unit"],
      ["Remaining", "remaining"], ["Due Date", null, (row) => UI.date(row.due)],
      ["Status", null, (row) => TrackView.status(row.status)], ["", null, (row) => TrackView.link(row.no, "View", true)],
    ], "No inbound deliveries");
  },

  commitments() {
    return this.create("commitments", "Open PO Commitments", [
      ["Order", "no"], ["Supplier", "supplier"], ["Plant", "plant"], ["Due Date", null, (row) => UI.date(row.due)],
      ["Status", null, (row) => TrackView.status(row.status)], ["Amount", null, (row) => UI.money(row.amount)],
      ["", null, (row) => TrackView.link(row.no, "View", true)],
    ], "No open purchase orders", "The value before tax of quantities still to be received.");
  },
};
