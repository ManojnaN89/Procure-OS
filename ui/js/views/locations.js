/**
 * Locations: the ERP's places, the organisation units and stores under them, and usable stock by place. Read only.
 * Quarantine and blocked stock are shown separately in the drilldown and never counted as usable. Organisation words
 * come from Labels, so a company that calls a location a Branch and a store a Depot sees those words here.
 */
const LocationsView = {
  async render(container, params = {}) {
    const wanted = params.id ? masterCode(params.id) : "";
    await Labels.load();
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div style="min-width:0;">
          <h1>${escapeHtml(Labels.term("location", 2))}</h1>
          <div id="locationSource"></div>
        </div>
      </div>
      <div id="locationBody">${UI.loadingState(5, "Loading locations.")}</div>
      <div id="locationStock"></div>`;
    const [locations, organisation] = await Promise.allSettled([
      API.getJSON("/api/masters/locations"),
      this.org(),
    ]);
    const body = document.getElementById("locationBody");
    if (!body) return;
    if (locations.status !== "fulfilled") {
      const error = locations.reason;
      body.innerHTML = error && error.status === 403 ? UI.noAccess({ what: "the locations", error }) : UI.errorState({ title: "Locations could not load", text: "The ERP master may not be reachable from this company yet. Reload to try again." });
      return;
    }
    const payload = locations.value;
    const rows = Array.isArray(payload) ? payload : (payload && (payload.locations || payload.items || payload.rows)) || [];
    const source = document.getElementById("locationSource");
    if (source) source.innerHTML = Master.sourceLine(payload);
    const org = organisation.status === "fulfilled" ? organisation.value : { units: [], stores: [], failed: true };
    this.draw(body, rows, org, wanted);
  },

  draw(body, places, org, wanted) {
    const label = Labels.term("location", 2);
    const units = new Map(org.units.map((unit) => [unit.code, unit]));
    const byPlace = new Map(places.map((place) => [place.code, place]));
    const entries = org.units.map((unit) => ({
      key: "unit:" + unit.code, code: unit.code, name: unit.name, type: this.unitKind(unit.type),
      parent: unit.parent_code ? units.get(unit.parent_code)?.name || unit.parent_code : "",
      parentKey: unit.parent_code ? "unit:" + unit.parent_code : "",
      place: ["plant", "office"].includes(unit.type) && unit.location_code ? byPlace.get(unit.location_code) : null,
      location: unit.location_code, department: unit.department_code, costCentre: unit.cost_centre_code,
    }));
    for (const place of places) {
      if (entries.some((entry) => entry.place === place)) continue;
      entries.push({ key: "place:" + place.code, code: place.code, name: place.name, type: Labels.kind(place.type), place });
    }
    const placeEntry = new Map(entries.filter((entry) => entry.place).map((entry) => [entry.place.code, entry]));
    for (const store of org.stores) {
      const parent = placeEntry.get(store.location_code);
      entries.push({ key: "store:" + store.code, code: store.code, name: store.name,
        type: this.storeKind(store.kind), parent: parent?.name || store.place,
        parentKey: parent?.key, location: store.location_code, isDefault: store.is_default });
    }
    const ordered = [];
    const visited = new Set();
    const children = new Map();
    for (const entry of entries) {
      const parent = entry.parentKey || "";
      if (!children.has(parent)) children.set(parent, []);
      children.get(parent).push(entry);
    }
    const walk = (entry) => {
      if (visited.has(entry.key)) return;
      visited.add(entry.key);
      ordered.push(entry);
      (children.get(entry.key) || []).forEach(walk);
    };
    (children.get("") || []).forEach(walk);
    entries.forEach(walk);
    const stock = wanted && byPlace.get(wanted);
    if (wanted) {
      body.innerHTML = UI.backLink("#/locations", label) + (stock ? UI.objectHeader({
        title: stock.name || label, number: stock.code, status: UI.statusChip(Labels.kind(stock.type), "info"),
      }) : UI.emptyState({ title: "Location unavailable", compact: true }));
      if (stock) void this.stock(stock.code, stock.name || stock.code, document.getElementById("locationStock"));
      return;
    }
    const summary = '<div class="suite-list-foot">' + [
      plural(places.length, Labels.term("location").toLowerCase()), plural(org.units.length, "unit"), plural(org.stores.length, "store"),
    ].map(escapeHtml).join(" · ") + '</div>';
    body.innerHTML = (entries.length ? summary : "") + (org.failed ? UI.callout("warning", "Organisation directory unavailable", "") : "") +
      UI.dataTable({
        label, open: true, empty: "No locations",
        columns: [{ key: "name", label: "Name" }, { key: "type", label: "Type" }, { key: "parent", label: "Parent" },
          { key: "items", label: "Items", numeric: true }, { key: "stock", label: "Usable stock", numeric: true },
          { key: "actions", label: "", sort: false }],
        rows: ordered.map((entry) => {
          const place = entry.place || {};
          const items = Array.isArray(place.items) ? place.items.length : place.items;
          const stock = this.usable(place);
          return {
            key: entry.key, values: { name: entry.name, type: entry.type, parent: entry.parent, items, stock },
            cells: {
              name: UI.recordButton(entry.name || entry.type, entry.code),
              type: UI.tableText(entry.type) + (entry.isDefault ? UI.tableText("Default", "cell-muted") : ""),
              parent: UI.tableText(entry.parent || "—"), items: Master.qty(items), stock: Master.qty(stock),
              actions: entry.place ? '<button type="button" class="btn btn-sm" data-row-open data-location-stock>View stock</button>' : "",
            },
          };
        }),
      });
    UI.bindTable(body, { onOpen: (key, opener) => {
      const entry = entries.find((candidate) => candidate.key === key);
      const place = entry.place || byPlace.get(entry.location);
      const panel = UI.openPreview(body, {
        id: "location-preview", title: entry.name || entry.type, number: entry.code,
        status: UI.statusChip(entry.type, "info"), href: place ? "#/locations/" + encodeURIComponent(place.code) : "",
        facets: [["Parent", escapeHtml(entry.parent || "—")], ["Location", escapeHtml(place?.name || "—")]],
        body: UI.facts([["City", escapeHtml(entry.place?.city || "—")],
          ["State", escapeHtml(entry.place?.state_code || entry.place?.state || "—")],
          [Labels.term("department"), escapeHtml(entry.department || "—")],
          [Labels.term("cost_centre"), escapeHtml(entry.costCentre || "—")]]) + '<div data-location-stock-body></div>',
      }, { opener });
      if (place) this.stock(place.code, place.name || place.code, panel.querySelector("[data-location-stock-body]"));
    } });
  },

  usable(place) {
    return place.on_hand_usably ?? place.on_hand_usable ?? place.on_hand ?? place.usable_stock ?? place.stock_on_hand;
  },

  async org() {
    const [units, stores] = await Promise.all([API.getJSON("/api/org/units"), API.getJSON("/api/org/stores")]);
    return { units: (units && units.units) || [], stores: Array.isArray(stores) ? stores : [] };
  },

  async stock(code, name, box) {
    box.innerHTML = UI.skeletonRows(5, "Stock at " + name);
    let data;
    try {
      data = await API.getJSON("/api/inventory?location=" + encodeURIComponent(code));
    } catch (error) {
      if (box.isConnected) box.innerHTML = error.status === 403 ? UI.noAccess({ what: "stock", error }) :
        UI.errorState({ title: "Stock could not load", text: error.detail });
      return;
    }
    if (!box.isConnected) return;
    box.innerHTML = UI.card({ title: "Stock at " + escapeHtml(name),
      sub: escapeHtml(plural(data.summary.total, "item-place line")),
      body: UI.dataTable({
        label: "Stock at " + name, empty: "No stock at this location",
        columns: [
          { key: "item_name", label: "Item" }, { key: "on_hand", label: "On hand", numeric: true },
          { key: "available", label: "Available", numeric: true }, { key: "reserved", label: "Reserved", numeric: true },
          { key: "quarantine", label: "Quarantine", numeric: true }, { key: "blocked", label: "Blocked", numeric: true },
          { key: "status", label: "Status" },
        ],
        rows: (data.lines || []).map((line, index) => ({
          key: index, values: line, cells: {
            item_name: `<a href="#/items/${encodeURIComponent(line.item_code)}">${escapeHtml(line.item_name || line.item_code)}</a>`,
            on_hand: Master.qty(line.on_hand, line.uom), available: Master.qty(line.available),
            reserved: Master.qty(line.reserved), quarantine: Master.qty(line.quarantine), blocked: Master.qty(line.blocked),
            status: UI.statusChip(InventoryView.LABELS[line.status] || line.status, InventoryView.TONE[line.status] || "draft"),
          },
        })),
      }),
    });
    UI.bindTable(box);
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

};
