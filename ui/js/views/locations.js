/**
 * Locations: the places the ERP holds stock in, with how many items each one holds and how much of it is usable,
 * read only. Quarantine and blocked stock are not counted: they never cover an order.
 */
const LocationsView = {
  async render(container) {
    container.innerHTML = `
      <div class="page-header">
        <h1>Locations</h1>
        <p>The places the ERP holds stock in, and how much of what is there can be used</p>
        <div id="locationSource"></div>
        ${Master.readOnly("the ERP keeps its locations and the stock in them; nothing is changed on this screen.")}
      </div>
      <div id="locationBody"><div class="empty-state">Loading…</div></div>
    `;
    let payload;
    try {
      payload = await API.getJSON("/api/masters/locations");
    } catch {
      const body = document.getElementById("locationBody");
      if (body) body.innerHTML = `<div class="empty-state">Couldn't load the locations. The ERP master may not be reachable from this company yet.</div>`;
      return;
    }
    const body = document.getElementById("locationBody");
    if (!body) return; // the person has already gone to another page
    const rows = Array.isArray(payload) ? payload : (payload && (payload.locations || payload.items || payload.rows)) || [];
    const source = document.getElementById("locationSource");
    if (source) source.innerHTML = Master.sourceLine(payload);
    if (!rows.length) {
      body.innerHTML = `<div class="empty-state">No locations yet. The ERP sends them with the stock on hand when the Admin syncs the ERP connection.</div>`;
      return;
    }
    body.innerHTML = `
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>CODE</th><th>NAME</th><th>TYPE</th><th>CITY</th><th>STATE</th><th>ITEMS HELD</th><th>USABLE STOCK</th></tr></thead>
          <tbody>
            ${rows.map((place) => this.row(place)).join("")}
          </tbody>
        </table>
      </div>`;
  },

  row(place) {
    const items = Array.isArray(place.items) ? place.items.length : place.items;
    const stock = place.on_hand_usably ?? place.on_hand_usable ?? place.on_hand ?? place.usable_stock ?? place.stock_on_hand;
    return `<tr>
      <td style="font-weight:var(--weight-medium);">${Master.esc(place.code)}</td>
      <td>${Master.esc(place.name || "")}</td>
      <td><span class="badge badge-draft" style="font-size:11px;">${Master.esc(place.type || "—")}</span></td>
      <td>${Master.esc(place.city || "—")}</td>
      <td class="cell-muted">${Master.esc(place.state_code || place.state || "—")}</td>
      <td>${items === null || items === undefined ? "—" : Master.esc(plural(items, "item"))}</td>
      <td>${Master.qty(stock)}</td>
    </tr>`;
  },
};
