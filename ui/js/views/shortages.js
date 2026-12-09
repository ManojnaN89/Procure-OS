/** Confirmed production parts and their current stock and purchasing cover. */
const ShortagesView = {
  categories: {
    none: ["Not covered", "No request yet"],
    buying: ["Being bought", "Requests, RFQs and orders in progress"],
    late: ["Arriving late", "Expected after the due date"],
    stock: ["Covered by stock check", "Set aside from store stock"],
  },

  headings: ["Part", "Needed / short", "For order or material request", "What is being done", "Expected vs due date", "Owner", "Next step"],

  async render(container, params = {}) {
    UI.loadStyles("/css/shortages.css");
    this.container = container;
    container.innerHTML = `<div class="material-shortages">
      <div class="page-header page-header-row">
        <div><h1>Material Shortages</h1>
          <p class="cell-muted">Parts needed for open material requests and how they are covered.</p></div>
        <button class="btn btn-sm" type="button" data-sh-export hidden>Export</button>
      </div>
      <div id="shBody">${UI.loadingState(4, "Loading the shortages…")}</div>
    </div>`;
    const host = container.querySelector("#shBody");
    let rows;
    try {
      rows = await API.getJSON("/api/shortages?planning=true");
    } catch (error) {
      if (host.isConnected) host.innerHTML = error?.status === 403 ? UI.noAccess({ what: "the shortages", error }) :
        UI.errorState({ title: "The shortages could not load", text: error?.detail || "Reload the page to try again." });
      return;
    }
    if (host.isConnected) this.show(host, rows, params);
  },

  show(host, rows, params) {
    const legacy = { uncovered: "none", waiting: "none", raised: "buying", covered: "stock" };
    let category = Object.hasOwn(this.categories, params.filter) ? params.filter : legacy[params.filter] || "";
    const plants = new Map(rows.map((r) => [r.location_code, r.plant || r.location_code]));
    const orders = new Map(rows.map((r) => [r.order_no, [r.order_no, r.product_name].filter(Boolean).join(" · ")]));
    host.innerHTML = `
      <div class="sh-summary" role="group" aria-label="Shortage summary">
        ${Object.entries(this.categories).map(([key, [label, description]]) => `
          <button class="card sh-tile" type="button" data-sh-category="${key}" aria-pressed="false">
            <span>${label}</span><strong data-sh-count>0</strong><small>${description}</small>
          </button>`).join("")}
      </div>
      <div class="sh-filters" role="group" aria-label="Filter the shortages">
        <label>Plant ${this.select("plant", "All plants", plants, params.location)}</label>
        <label>Production order ${this.select("order", "All", orders, params.plan)}</label>
        <input type="search" data-sh-search aria-label="Search parts and documents" placeholder="Part or document number"
          value="${escapeHtml(params.search || params.item || "")}">
        <span data-sh-total role="status"></span>
      </div>
      <div class="card table-wrap">
        <table class="data-table" aria-label="Material shortages">
          <thead><tr>${this.headings.map((label, i) => `<th scope="col"${i === 1 || i === 6 ? ' class="sh-right"' : ""}>${label}</th>`).join("")}</tr></thead>
          <tbody></tbody>
        </table>
      </div>`;
    const plant = host.querySelector('[data-sh-filter="plant"]');
    const order = host.querySelector('[data-sh-filter="order"]');
    const search = host.querySelector("[data-sh-search]");
    const tiles = [...host.querySelectorAll("[data-sh-category]")];
    const body = host.querySelector("tbody");
    const exportButton = host.parentElement.querySelector("[data-sh-export]");
    let shown = [];
    const draw = () => {
      const eligible = this.matching(rows, plant.value, order.value, search.value);
      for (const tile of tiles) {
        const key = tile.dataset.shCategory;
        tile.setAttribute("aria-pressed", String(key === category));
        tile.querySelector("[data-sh-count]").textContent = eligible.filter((row) => row.category === key).length;
      }
      shown = category ? eligible.filter((row) => row.category === category) : eligible;
      host.querySelector("[data-sh-total]").textContent = category && shown.length !== eligible.length
        ? `${shown.length} of ${plural(eligible.length, "part")}` : plural(shown.length, "part");
      const empty = rows.length ? "No matching shortages." : "No material shortages.";
      body.innerHTML = shown.length ? shown.map((row, i) => this.tableRow(row, i)).join("") :
        `<tr><td class="sh-empty" colspan="${this.headings.length}">${empty}</td></tr>`;
      exportButton.disabled = !shown.length;
    };
    for (const tile of tiles) tile.addEventListener("click", () => {
      category = category === tile.dataset.shCategory ? "" : tile.dataset.shCategory;
      draw();
    });
    plant.addEventListener("change", draw);
    order.addEventListener("change", draw);
    UI.bindSearch(search, draw);
    body.addEventListener("click", (event) => {
      const button = event.target.closest("[data-sh-remind]");
      if (button) void this.remind(button, shown[Number(button.dataset.shRemind)]);
      const create = event.target.closest("[data-sh-create]");
      if (create) void this.create(create, shown[Number(create.dataset.shCreate)], () => this.render(this.container, params));
    });
    exportButton.hidden = false;
    exportButton.addEventListener("click", () => this.export(shown));
    draw();
  },

  select(key, all, choices, selected) {
    return `<select data-sh-filter="${key}"><option value="">${all}</option>
      ${[...choices].map(([value, label]) => `<option value="${escapeHtml(value)}"${selected === value ? " selected" : ""}>${escapeHtml(label)}</option>`).join("")}</select>`;
  },

  matching(rows, plant, order, search) {
    const needle = search.trim().toLowerCase();
    return rows.filter((r) => (!plant || r.location_code === plant) && (!order || r.order_no === order) &&
      (!needle || [r.item_code, r.item_name, r.order_no, r.product_name, r.mr_no, r.check_no, r.request_no, r.document_no]
        .some((value) => String(value || "").toLowerCase().includes(needle))));
  },

  stage(row) {
    if (row.document_type === "po") return {
      draft: "PO draft", submitted: "PO awaiting approval", approved: "PO ready to send",
      sent: "PO sent", acknowledged: "PO accepted", part_received: "Part received", received: "PO received", closed: "PO closed",
    }[row.stage] || "PO raised";
    return {
      set_aside: "Set aside from stock", issued: "Issued from stock", no_request: "No request",
      draft: "Request draft", submitted: "Request waiting", approved: "Request approved",
      returned: "Request returned", rfq: "RFQ",
    }[row.stage] || "Request raised";
  },

  sub(text, tone = "") {
    return `<div class="cell-muted sh-sub ${tone}">${escapeHtml(text || "—")}</div>`;
  },

  tableRow(r, index) {
    const enc = encodeURIComponent;
    const part = `<a href="#/items/${enc(r.item_code)}">${escapeHtml(r.item_name || r.item_code)}</a>`;
    const order = r.production
      ? UI.documentNumber(r.order_no, { href: `#/plan-tracker?plan=${enc(r.order_no)}`, showType: false })
      : UI.documentNumber(r.mr_no, { href: r.check_no ? `#/store-check/${enc(r.check_no)}` : "", showType: false });
    const tone = { none: "blocked", buying: "info", late: "info", stock: "done" }[r.category];
    const docHref = r.document_type === "check" ? `#/store-check/${enc(r.document_no)}` : r.document_href;
    const doc = r.document_no ? UI.documentNumber(r.document_no, { href: docHref, showType: false }) : "";
    const fromStock = r.category !== "stock" && UI.compareValues(r.from_stock, "0", true) > 0
      ? this.sub(`${UI.quantity(r.from_stock, r.uom)} from stock`) : "";
    return `<tr>
      <td class="sh-part">${part}${this.sub([r.item_code, r.plant].filter(Boolean).join(" · "))}</td>
      <td class="sh-right sh-date">${escapeHtml(UI.quantity(r.need_qty, r.uom))}
        <div class="${r.category === "stock" ? "sh-ok" : "sh-late"}">${escapeHtml(UI.quantity(r.short_qty))} short</div></td>
      <td>${order} <span class="cell-muted sh-date">due ${UI.date(r.need_by, { short: true })}</span>${this.sub(r.product_name)}</td>
      <td>${doc ? `<div>${doc}</div>` : ""}${UI.statusChip(this.stage(r), r.stage === "submitted" ? "waiting" : tone)}${fromStock}</td>
      <td class="sh-date">${this.timing(r)}</td>
      <td>${escapeHtml(r.owner || "Unassigned")}</td>
      <td class="sh-right sh-action">${this.nextStep(r, index)}</td>
    </tr>`;
  },

  timing(row) {
    if (row.category === "stock") return `<span class="sh-ok">${row.issued ? "Issued" : "In store"}</span>`;
    if (row.expected) {
      return `<strong class="${row.late_days ? "sh-late" : ""}">${UI.date(row.expected, { short: true })}</strong>
        <span class="cell-muted">vs ${UI.date(row.need_by, { short: true })}</span>
        ${row.late_days ? this.sub(`${plural(row.late_days, "day")} late`, "sh-late") : ""}`;
    }
    const label = row.category === "none" || (row.document_type === "po" && ["received", "closed"].includes(row.stage))
      ? "—" : "Not ordered";
    return `<span class="cell-muted">${label}</span>${row.order_by
      ? this.sub(`order by ${UI.date(row.order_by, { short: true })} (${plural(row.lead_days, "working day")} lead)`, "sh-warning") : ""}`;
  },

  nextStep(row, index) {
    if (row.category === "stock") return this.sub(row.issued ? "—" : "Issue on start");
    if (row.category === "none" && row.can_create) {
      return `<button class="btn btn-sm btn-primary" type="button" data-sh-create="${index}">Create request</button>`;
    }
    if (row.can_remind) return `<button class="btn btn-sm" type="button" data-sh-remind="${index}">Send reminder</button>`;
    if ((row.category === "late" || row.document_type === "rfq") && /^[^\s@,;?&#]+@[^\s@,;?&#]+$/.test(row.buyer_email || "")) {
      const subject = encodeURIComponent(`${row.order_no} · ${row.item_code} · ${row.document_no}`);
      const body = encodeURIComponent(`Could you check ${row.document_no} for ${row.order_no}? ${row.item_name || row.item_code} is needed by ${UI.date(row.need_by)}.`);
      return `<a class="btn btn-sm" href="mailto:${encodeURIComponent(row.buyer_email)}?subject=${subject}&amp;body=${body}">Ask buyer</a>`;
    }
    if (row.category === "none") return this.sub("Arrange a purchase request");
    return this.sub(row.document_type === "po" && row.expected && !row.late_days ? "Receive on arrival" : "Review supply");
  },

  /** Makes the purchase request for a confirmed shortage (or opens the one already buying for it); a second click opens it. */
  async create(button, row, reload) {
    button.disabled = true;
    const result = await API.postJSON("/api/shortages/request", { mr_no: row.mr_no, item_code: row.item_code });
    if (!result.ok) {
      UI.actionToast({ outcome: "The request was not created", detail: result.data?.detail, kind: "error" });
      button.disabled = false;
      return;
    }
    const no = result.data.request_no;
    if (!no) {
      UI.toast(`${row.item_name || row.item_code}: nothing is left to buy now.`, "info");
    } else {
      const note = result.data.created && result.data.unpriced
        ? "No price on record, so the approver will ask for an estimate" : "";
      UI.actionToast({ number: no, outcome: result.data.created ? "created" : "already open", next: result.data.next,
        detail: note, href: `#/requisitions/${encodeURIComponent(no)}` });
    }
    await reload();
  },

  async remind(button, row) {
    button.disabled = true;
    try {
      const result = await API.postJSON(`/api/requisitions/${encodeURIComponent(row.request_no)}/remind-approver`, {});
      UI.actionToast({ outcome: "Reminder sent", number: row.request_no, detail: result.reminded });
    } catch (error) {
      UI.actionToast({ outcome: "The reminder was not sent", detail: error?.detail, kind: "error" });
      button.disabled = false;
    }
  },

  export(rows) {
    UI.downloadRows("material-shortages.csv",
      ["Part", "Code", "Plant", "Needed", "Short", "Unit", "Production order", "Due date", "Product",
        "Status", "Document", "Expected", "Order by", "Owner", "Role"],
      rows.map((r) => [r.item_name, r.item_code, r.plant, r.need_qty, r.short_qty, r.uom, r.order_no, r.need_by,
        r.product_name, this.stage(r), r.document_no, r.expected, r.order_by, r.owner, r.owner_role]));
  },
};
