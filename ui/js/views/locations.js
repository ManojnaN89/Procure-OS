/**
 * Locations: the ERP's places, the organisation units and stores under them, and usable stock by place. Read only.
 * Quarantine and blocked stock are shown separately in the drilldown and never counted as usable. Organisation words
 * come from Labels, so a company that calls a location a Branch and a store a Depot sees those words here.
 */
const LocationsView = {
  async render(container, params = {}) {
    const wanted = params.id ? masterCode(params.id) : "";
    const orgKey = params.unit || "";
    await Labels.load();
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div style="min-width:0;">
          ${wanted || orgKey ? "" : "<h1>" + escapeHtml(Labels.term("location", 2)) + "</h1>"}
          <div id="locationSource"></div>
        </div>
      </div>
      <div id="locationBody">${UI.loadingState(5, "Loading locations.")}</div>`;
    const [locations, organisation, calendars] = await Promise.allSettled([
      API.getJSON("/api/masters/locations"),
      this.org(),
      API.getJSON("/api/setup/place-calendars"),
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
    const details = new Map((calendars.value?.places || []).map((place) => [place.code, place]));
    const enriched = rows.map((place) => {
      const detail = details.get(place.code);
      return { ...place, ...detail, holidays: calendars.value?.holidays?.filter((holiday) =>
        holiday.scope === "central" || holiday.scope === detail?.state_code) };
    });
    this.draw(body, enriched, org, wanted, orgKey);
  },

  draw(body, places, org, wanted, orgKey) {
    const label = Labels.term("location", 2);
    const unitLabel = Labels.term("org_unit");
    const units = new Map(org.units.map((unit) => [unit.code, unit]));
    const byPlace = new Map(places.map((place) => [place.code, place]));
    const entries = org.units.map((unit) => ({
      key: "unit:" + unit.code, code: unit.location_code || unit.department_code || unit.cost_centre_code || unit.code,
      name: unit.name, type: this.unitKind(unit.type),
      parent: units.get(unit.parent_code)?.name || "",
      parentKey: unit.parent_code ? "unit:" + unit.parent_code : "",
      place: ["plant", "office"].includes(unit.type) && unit.location_code ? byPlace.get(unit.location_code) : null,
      location: unit.location_code, department: unit.department_code, costCentre: unit.cost_centre_code,
    }));
    for (const place of places) {
      if (entries.some((entry) => entry.place === place)) continue;
      entries.push({ key: "place:" + place.code, code: place.code, name: place.name, type: Labels.kind(place.type), place });
    }
    const placeEntry = new Map(entries.filter((entry) => entry.place).map((entry) => [entry.place.code, entry]));
    for (const entry of entries) {
      const plant = !entry.place && placeEntry.get(entry.location);
      const parent = units.get(entry.parentKey?.slice(5));
      if (plant && (!parent || parent.type === "company")) {
        entry.parent = plant.name;
        entry.parentKey = plant.key;
      }
    }
    for (const store of org.stores) {
      const parent = placeEntry.get(store.location_code);
      entries.push({ key: "store:" + store.code, code: store.code, name: store.name,
        type: this.storeKind(store.kind), parent: parent?.name || store.place,
        parentKey: parent?.key, location: store.location_code, isDefault: store.is_default, isStore: true });
    }
    const children = new Map();
    const byKey = new Map(entries.map((entry) => [entry.key, entry]));
    for (const entry of entries) {
      const parent = byKey.has(entry.parentKey) ? entry.parentKey : "";
      if (!children.has(parent)) children.set(parent, []);
      children.get(parent).push(entry);
    }
    for (const group of children.values()) {
      group.sort((a, b) => Number(Boolean(b.place)) - Number(Boolean(a.place)) || String(a.name || "").localeCompare(b.name || ""));
    }
    if (wanted || orgKey) {
      const entry = orgKey ? byKey.get(orgKey) : placeEntry.get(wanted);
      const back = Master.recordBack("#/locations", label);
      if (!entry) { body.innerHTML = back + UI.recordEmpty(`${orgKey ? unitLabel : Labels.term("location")} could not be found.`); return; }
      const place = entry.place || byPlace.get(entry.location);
      const record = this.locationRecord(entry, place, byKey);
      body.innerHTML = back + UI.objectHeader(record) +
        `<div class="doc-layout"><div class="doc-main">${record.items}</div>
          <aside class="doc-side">${UI.card({ title: escapeHtml(entry.place ? Labels.term("location") : unitLabel) + " details", body: record.body })}</aside></div>`;
      this.recordStock(body, place);
      return;
    }
    const summary = UI.statStrip([
      { label, value: places.length },
      ...(!org.failed ? [{ label: Labels.term("org_unit", 2), value: org.units.length },
        { label: Labels.term("store", 2), value: org.stores.length }] : []),
    ], label);
    const cards = `<div class="form-grid u-mb-3">${places.map((place) => UI.card({
      title: `<a href="#/locations/${encodeURIComponent(place.code)}">${escapeHtml(place.name || place.code)}</a>`,
      actions: UI.pill(Labels.kind(place.type), "info"),
      body: UI.facts([["Address", escapeHtml(place.address || place.city || "—")],
        ["GSTIN", escapeHtml(place.gstin || "—")], ["Stores", org.failed ? "—" :
          org.stores.filter((store) => store.location_code === place.code).length]]),
    })).join("")}</div>`;
    const closed = new Set();
    const drawTree = () => {
      const ordered = [];
      const visited = new Set();
      const walk = (entry, depth) => {
        if (visited.has(entry.key)) return;
        visited.add(entry.key);
        ordered.push({ entry, depth });
        if (!closed.has(entry.key)) (children.get(entry.key) || []).forEach((child) => walk(child, depth + 1));
      };
      (children.get("") || []).forEach((entry) => walk(entry, 0));
      body.innerHTML = (entries.length ? summary + cards : "") + (org.failed ? UI.callout("warning", `${Labels.term("org_unit", 2)} could not load`, "") : "") +
        '<div data-location-tree>' + UI.dataTable({
          label, open: true, empty: "No locations",
          columns: [{ key: "name", label: unitLabel, sort: false }, { key: "type", label: "Type", width: 135, sort: false },
            { key: "items", label: "Items", width: 70, numeric: true, sort: false },
            { key: "stock", label: "Usable stock", width: 115, numeric: true, sort: false },
            { key: "actions", label: "", width: 98, sort: false }],
          rows: ordered.map(({ entry, depth }) => {
            const place = entry.place || {};
            const items = Array.isArray(place.items) ? place.items.length : place.items;
            const hasChildren = children.has(entry.key);
            const name = Master.name(entry.name, entry.code, entry.type);
            const open = !closed.has(entry.key);
            const toggle = hasChildren ? `<button type="button" class="icon-btn" data-location-toggle="${escapeHtml(entry.key)}"
              aria-expanded="${open}" aria-label="${open ? "Collapse" : "Expand"} ${escapeHtml(name)}">
              <i class="ti ti-chevron-${open ? "down" : "right"}" aria-hidden="true"></i></button>` : "";
            return {
              key: entry.key,
              cells: {
                name: `<div style="display:flex;align-items:center;gap:var(--space-1);padding-inline-start:calc(var(--space-4) * ${Math.min(5, depth)})">
                  ${toggle}${UI.recordButton(name, entry.code)}</div>`,
                type: UI.tableText(entry.isDefault ? "Default " + entry.type.toLowerCase() : entry.type),
                items: Master.qty(items), stock: Master.qty(this.usable(place)),
                actions: entry.place ? '<button type="button" class="btn btn-sm" data-row-open data-location-stock>View stock</button>' : "",
              },
            };
          }),
        }) + '</div>';
      const tree = body.querySelector("[data-location-tree]");
      tree.querySelectorAll("[data-location-toggle]").forEach((button) => button.onclick = () => {
        const key = button.dataset.locationToggle;
        if (closed.has(key)) closed.delete(key);
        else closed.add(key);
        drawTree();
        body.querySelector('[data-location-toggle="' + CSS.escape(key) + '"]')?.focus();
      });
      this.bindTree(tree, byKey, byPlace);
    };
    drawTree();
  },

  bindTree(tree, byKey, byPlace) {
    UI.bindTable(tree, { onOpen: (key, opener) => {
      const entry = byKey.get(key);
      const place = entry.place || byPlace.get(entry.location);
      const panel = UI.openPreview(tree, { id: "location-preview", ...this.locationRecord(entry, place, byKey) }, { opener });
      this.recordStock(panel, place);
    } });
  },

  locationRecord(entry, place, byKey) {
    const organisations = [...byKey.values()];
    return {
      title: Master.name(entry.name, entry.code, entry.type), number: entry.code,
      status: UI.statusChip(entry.type, "info"),
      href: entry.place ? "#/locations/" + encodeURIComponent(entry.place.code) : "#/locations?unit=" + encodeURIComponent(entry.key),
      facets: [["Parent", escapeHtml(entry.parent || "—")], ["Location", escapeHtml(place?.name || "—")]],
      items: '<div data-location-stock-body></div>',
      body: UI.facts([["City", escapeHtml(place?.city || "—")],
        ["State", escapeHtml(place?.state || place?.state_code || "—")],
        ["Delivery address", escapeHtml(place?.address || "—")], ["GSTIN", escapeHtml(place?.gstin || "—")],
        ["Receiving hours", escapeHtml(place?.receiving_hours || "—")], ["Working week", escapeHtml(place?.working_days || "—")],
        ["Plant head", escapeHtml(place?.head_name || "—")],
        [Labels.term("department"), escapeHtml(organisations.find((unit) => unit.department && unit.department === entry.department)?.name || "—")],
        [Labels.term("cost_centre"), escapeHtml(organisations.find((unit) => unit.costCentre && unit.costCentre === entry.costCentre)?.name || "—")]]) +
        (entry.place ? this.stores(place, organisations) + UI.formSection("Holidays", ConfigUI.holidays(place?.holidays)) : ""),
    };
  },

  stores(place, entries) {
    const label = Labels.term("store", 2);
    return UI.formSection(label, UI.dataTable({ label, empty: `No ${label.toLowerCase()} recorded`,
      columns: [{ key: "name", label: Labels.term("store"), sort: false }, { key: "type", label: "Type", sort: false }],
      rows: entries.filter((entry) => entry.isStore && entry.location === place.code).map((store) => ({
        key: store.key, cells: { name: `<a href="#/locations?unit=${encodeURIComponent(store.key)}">${escapeHtml(store.name)}</a>`,
          type: escapeHtml(store.isDefault ? `Default ${store.type.toLowerCase()}` : store.type) },
      })),
    }));
  },

  recordStock(root, place) {
    const items = root.querySelector("[data-location-stock-body]");
    if (place) void this.stock(place.code, place.name || place.code, items);
    else items.innerHTML = UI.recordEmpty("No stock location assigned.");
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
    if (key === "company") return Labels.term("legal_entity");
    if (key === "org_unit" || key === "unit") return Labels.term("org_unit");
    return key ? key.replace(/_/g, " ").replace(/^./, (letter) => letter.toUpperCase()) : "—";
  },

  storeKind(value) {
    const key = String(value || "").toLowerCase();
    if (key === "store" || key === "warehouse") return Labels.term("store");
    return key ? key.replace(/_/g, " ").replace(/^./, (letter) => letter.toUpperCase()) : "—";
  },

};
