/**
 * Locations: the ERP's places, the organisation units and stores under them, and usable stock by place. Read only.
 * Quarantine and blocked stock are shown separately in the drilldown and never counted as usable. Organisation words
 * come from Labels, so a company that calls a location a Branch and a store a Depot sees those words here.
 */
const LocationsView = {
  async render(container) {
    await Labels.load();
    container.innerHTML = `
      <div class="page-header">
        <h1>${escapeHtml(Labels.term("location", 2))}</h1>
        <p>The places the ERP holds stock in, the ${escapeHtml(Labels.term("store", 2).toLowerCase())} inside them, and how much of what is there can be used</p>
        <div id="locationSource"></div>
        ${Master.readOnly("the ERP keeps its places and the stock in them; nothing is changed on this screen.")}
      </div>
      <div id="locationBody">${UI.loadingState(5, "Loading locations.")}</div>
      <div id="locationStock"></div>
      <div id="locationOrg"></div>`;
    const [locations, organisation] = await Promise.allSettled([
      API.getJSON("/api/masters/locations"),
      this.org(),
    ]);
    const body = document.getElementById("locationBody");
    if (!body) return;
    if (locations.status !== "fulfilled") {
      body.innerHTML = UI.errorState({ title: "Locations could not load", text: "The ERP master may not be reachable from this company yet. Reload to try again." });
      return;
    }
    const payload = locations.value;
    const rows = Array.isArray(payload) ? payload : (payload && (payload.locations || payload.items || payload.rows)) || [];
    const source = document.getElementById("locationSource");
    if (source) source.innerHTML = Master.sourceLine(payload);
    const org = organisation.status === "fulfilled" ? organisation.value : { units: [], stores: [], failed: true };
    if (!rows.length) {
      body.innerHTML = UI.emptyState({ title: `No ${escapeHtml(Labels.term("location", 2).toLowerCase())} yet`, text: "The ERP sends them with the stock on hand when an administrator syncs the ERP connection.", icon: "ti-map-pin" });
    } else {
      body.innerHTML = `<div class="table-wrap" id="tableWrap"><table class="data-table">
        <thead><tr><th>Code</th><th>Name</th><th>Kind</th><th>City</th><th>State</th><th>${escapeHtml(Labels.term("org_unit").toUpperCase())}</th><th>${escapeHtml(Labels.term("store", 2).toUpperCase())}</th><th>${escapeHtml(Labels.term("item", 2).toUpperCase())} held</th><th>Usable stock</th><th></th></tr></thead>
        <tbody>${rows.map((place) => this.row(place, org)).join("")}</tbody>
      </table></div>
      <p class="help">Usable stock is the ERP's on-hand figure. Quarantine and blocked stock are held apart; open a place to see them separately.</p>`;
      body.querySelectorAll("[data-location]").forEach((button) => button.addEventListener("click", () => this.stock(button.dataset.location, button.dataset.name)));
    }
    this.directories(document.getElementById("locationOrg"), org);
  },

  async org() {
    const [units, stores] = await Promise.all([API.getJSON("/api/org/units"), API.getJSON("/api/org/stores")]);
    return { units: (units && units.units) || [], stores: Array.isArray(stores) ? stores : [] };
  },

  row(place, org) {
    const unit = org.units.find((candidate) => candidate.location_code === place.code);
    const stores = org.stores.filter((store) => store.location_code === place.code);
    const items = Array.isArray(place.items) ? place.items.length : place.items;
    const stock = place.on_hand_usably ?? place.on_hand_usable ?? place.on_hand ?? place.usable_stock ?? place.stock_on_hand;
    return `<tr>
      <td class="doc-no">${escapeHtml(place.code)}</td>
      <td>${escapeHtml(place.name || "—")}</td>
      <td>${UI.pill(Labels.kind(place.type), "info")}</td>
      <td>${escapeHtml(place.city || "—")}</td><td>${escapeHtml(place.state_code || place.state || "—")}</td>
      <td>${unit ? `${escapeHtml(unit.code)}<div class="help">${escapeHtml(unit.name)}</div>` : "—"}</td>
      <td>${stores.length ? stores.map((store) => escapeHtml(store.name)).join(", ") : "—"}</td>
      <td>${items === null || items === undefined ? "—" : escapeHtml(`${items} ${Labels.term("item", items).toLowerCase()}`)}</td>
      <td>${Master.qty(stock)}</td>
      <td><button type="button" class="btn btn-sm" data-location="${escapeHtml(place.code)}" data-name="${escapeHtml(place.name || place.code)}" aria-label="View stock at ${escapeHtml(place.name || place.code)}">View stock</button></td>
    </tr>`;
  },

  async stock(code, name) {
    const box = document.getElementById("locationStock");
    if (!box) return;
    box.innerHTML = UI.card({ title: `Stock at ${escapeHtml(name)}`, sub: `Read-only inventory for ${escapeHtml(code)}.`, body: UI.loadingState(5, "Loading stock by place.") });
    box.scrollIntoView({ behavior: "smooth", block: "start" });
    let data;
    try { data = await API.getJSON(`/api/inventory?location=${encodeURIComponent(code)}`); }
    catch {
      if (document.body.contains(box)) box.innerHTML = UI.card({ title: `Stock at ${escapeHtml(name)}`, body: UI.errorState({ title: "Stock could not load", text: "Reload the page to try again.", compact: true }) });
      return;
    }
    if (!document.body.contains(box)) return;
    const tones = { ok: "done", low: "waiting", stockout: "blocked", reorder: "waiting" };
    const lines = data.lines || [];
    box.innerHTML = UI.card({
      title: `Stock at ${escapeHtml(name)}`,
      sub: `${escapeHtml(code)} · ${escapeHtml(plural(data.summary.total, "item-place line"))}`,
      actions: '<button type="button" class="btn btn-sm" id="closeLocationStock">Close</button>',
      body: lines.length ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Item</th><th>Category</th><th>Unit</th><th>Usable on hand</th><th>Reserved</th><th>Quarantine</th><th>Blocked</th><th>Available</th><th>Status</th></tr></thead><tbody>${lines.map((line) => `<tr>
        <td><a href="#/items/${encodeURIComponent(line.item_code)}">${escapeHtml(line.item_name || line.item_code)}</a><div class="help doc-no">${escapeHtml(line.item_code)}</div></td>
        <td>${escapeHtml(line.category || "—")}</td><td>${escapeHtml(line.uom || "—")}</td><td>${Master.qty(line.on_hand)}</td><td>${Master.qty(line.reserved)}</td>
        <td>${Master.qty(line.quarantine)}</td><td>${Master.qty(line.blocked)}</td><td>${Master.qty(line.available)}</td><td>${UI.pill(line.status, tones[line.status] || "draft")}</td>
      </tr>`).join("")}</tbody></table></div>` : UI.emptyState({ title: "No stock lines at this place", text: "The ERP has not sent stock on hand for this location.", compact: true, icon: "ti-package" }),
      foot: "Usable on hand excludes quarantine and blocked stock. Reserved stock is shown separately and is not free to cover a new need.",
    });
    box.querySelector("#closeLocationStock").addEventListener("click", () => { box.innerHTML = ""; });
  },

  unitKind(value) {
    const key = String(value || "").toLowerCase();
    if (key === "plant" || key === "office") return Labels.kind(key);
    if (key === "department") return Labels.term("department");
    if (key === "cost_centre") return Labels.term("cost_centre");
    if (key === "company") return "Company";
    return key ? key.replace(/_/g, " ").replace(/^./, (letter) => letter.toUpperCase()) : "—";
  },

  storeKind(value) {
    const key = String(value || "").toLowerCase();
    if (key === "store" || key === "warehouse") return Labels.term("store");
    return key ? key.replace(/_/g, " ").replace(/^./, (letter) => letter.toUpperCase()) : "—";
  },

  directories(box, org) {
    if (!box) return;
    const units = org.units || [];
    const stores = org.stores || [];
    const unitRows = units.map((unit) => `<tr><td class="doc-no">${escapeHtml(unit.code)}</td><td>${escapeHtml(unit.name)}</td><td>${escapeHtml(this.unitKind(unit.type))}</td><td>${escapeHtml(unit.parent_code || "—")}</td><td>${escapeHtml(unit.location_code || "—")}</td><td>${escapeHtml(unit.department_code || "—")}</td><td>${escapeHtml(unit.cost_centre_code || "—")}</td></tr>`).join("");
    const storeRows = stores.map((store) => `<tr><td class="doc-no">${escapeHtml(store.code)}</td><td>${escapeHtml(store.name)}</td><td>${escapeHtml(store.place || store.location_code)}</td><td>${escapeHtml(this.storeKind(store.kind))}</td><td>${store.is_default ? UI.pill("Default", "done") : "—"}</td></tr>`).join("");
    box.innerHTML = `<div class="card-grid" style="grid-template-columns:1fr;">
      ${UI.card({ title: escapeHtml(Labels.term("org_unit", 2)), sub: "Read-only organisation master", body: unitRows ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Code</th><th>Name</th><th>Type</th><th>Parent</th><th>${escapeHtml(Labels.term("location"))}</th><th>${escapeHtml(Labels.term("department"))}</th><th>${escapeHtml(Labels.term("cost_centre"))}</th></tr></thead><tbody>${unitRows}</tbody></table></div>` : UI.emptyState({ title: `No ${escapeHtml(Labels.term("org_unit", 2).toLowerCase())} yet`, text: "The organisation master has not sent any units.", compact: true }) })}
      ${UI.card({ title: escapeHtml(Labels.term("store", 2)), sub: "Read-only store master", body: storeRows ? `<div class="table-wrap"><table class="data-table"><thead><tr><th>Code</th><th>Name</th><th>${escapeHtml(Labels.term("location"))}</th><th>Kind</th><th>Default</th></tr></thead><tbody>${storeRows}</tbody></table></div>` : UI.emptyState({ title: `No ${escapeHtml(Labels.term("store", 2).toLowerCase())} yet`, text: "The organisation master has not sent any stores.", compact: true }) })}
    </div>${org.failed ? UI.callout("warning", "Organisation directories could not load", "The locations and their stock figures above are still available.") : ""}`;
  },
};
