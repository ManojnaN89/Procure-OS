/**
 * The places the company works at: how many items each one holds and how much of it is usable, the store inside each
 * place and the organisation unit it is (WP1). Read only.
 *
 * Quarantine and blocked stock are not counted: they never cover an order. The kind of a place (plant, office, store)
 * is shown in the company's own words through `Labels.kind`, never as the stored value; the words for "location" and
 * "store" come from `Labels.term`, so a company that calls a location a Branch sees its word here.
 */
const LocationsView = {
  async render(container) {
    await Labels.load();
    container.innerHTML = `
      <div class="page-header">
        <h1>${Master.esc(Labels.term("location", 2))}</h1>
        <p>The places the ERP holds stock in, the ${Master.esc(Labels.term("store", 2).toLowerCase())} inside them, and how much of what is there can be used</p>
        <div id="locationSource"></div>
        ${Master.readOnly("the ERP keeps its places and the stock in them; nothing is changed on this screen.")}
      </div>
      <div id="locationBody"><div class="empty-state">Loading.</div></div>
    `;
    let payload;
    try {
      payload = await API.getJSON("/api/masters/locations");
    } catch {
      const body = document.getElementById("locationBody");
      if (body) body.innerHTML = `<div class="empty-state">Couldn't load the places. The ERP master may not be reachable from this company yet.</div>`;
      return;
    }
    const body = document.getElementById("locationBody");
    if (!body) return; // the person has already gone to another page
    const rows = Array.isArray(payload) ? payload : (payload && (payload.locations || payload.items || payload.rows)) || [];
    const source = document.getElementById("locationSource");
    if (source) source.innerHTML = Master.sourceLine(payload);
    if (!rows.length) {
      body.innerHTML = `<div class="empty-state">No ${Master.esc(Labels.term("location", 2).toLowerCase())} yet. The ERP sends them with the stock on hand when the Admin syncs the ERP connection.</div>`;
      return;
    }
    const org = await this.org();
    body.innerHTML = `
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>CODE</th><th>NAME</th><th>KIND</th><th>CITY</th><th>STATE</th><th>${Master.esc(Labels.term("org_unit").toUpperCase())}</th><th>${Master.esc(Labels.term("store", 2).toUpperCase())}</th><th>${Master.esc(Labels.term("item", 2).toUpperCase())} HELD</th><th>USABLE STOCK</th></tr></thead>
          <tbody>
            ${rows.map((place) => this.row(place, org)).join("")}
          </tbody>
        </table>
      </div>`;
  },

  /** The unit tree and the stores, so a place shows what hangs under it. The screen still works without them. */
  async org() {
    try {
      const [units, stores] = await Promise.all([API.getJSON("/api/org/units"), API.getJSON("/api/org/stores")]);
      return { units: (units && units.units) || [], stores: Array.isArray(stores) ? stores : [] };
    } catch {
      return { units: [], stores: [] };
    }
  },

  row(place, org) {
    const items = Array.isArray(place.items) ? place.items.length : place.items;
    const stock = place.on_hand_usably ?? place.on_hand_usable ?? place.on_hand ?? place.usable_stock ?? place.stock_on_hand;
    const unit = org.units.find((u) => u.location_code === place.code);
    const stores = org.stores.filter((s) => s.location_code === place.code);
    return `<tr>
      <td style="font-weight:var(--weight-medium);">${Master.esc(place.code)}</td>
      <td>${Master.esc(place.name || "")}</td>
      <td><span class="badge badge-draft" style="font-size:11px;">${Master.esc(Labels.kind(place.type))}</span></td>
      <td>${Master.esc(place.city || "-")}</td>
      <td class="cell-muted">${Master.esc(place.state_code || place.state || "-")}</td>
      <td class="cell-muted">${Master.esc(unit ? unit.code : "-")}</td>
      <td class="cell-muted">${Master.esc(stores.length ? stores.map((s) => s.name).join(", ") : "-")}</td>
      <td>${items === null || items === undefined ? "-" : Master.esc(plural(items, "item"))}</td>
      <td>${Master.qty(stock)}</td>
    </tr>`;
  },
};
