/** Confirmed production parts and their current stock and purchasing cover. */
const ShortagesView = {
  categories: {
    none: "To buy",
    buying: "Being bought",
    late: "Arriving late",
    stock: "Covered by stock",
  },

  async render(container, params = {}) {
    UI.loadStyles("/css/shortages.css");
    this.container = container;
    container.innerHTML = `<div class="material-shortages">
      <div class="page-header page-header-row">
        <h1>Shortages</h1>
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
        UI.errorState({ title: "The shortages could not load", text: OpsKit.errorText(error, "Reload the page to try again.") });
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
        ${Object.entries(this.categories).map(([key, label]) => `
          <button class="card sh-tile" type="button" data-sh-category="${key}" aria-pressed="false">
            <span>${label}</span><strong data-sh-count>0</strong>
          </button>`).join("")}
      </div>
      <div class="sh-filters" role="group" aria-label="Filter the shortages">
        <label>Plant ${this.select("plant", "All plants", plants, params.location)}</label>
        <label>Production order ${this.select("order", "All", orders, params.plan)}</label>
        <input type="search" data-sh-search aria-label="Search parts and documents" placeholder="Part or document number"
          value="${escapeHtml(params.search || params.item || "")}">
        <span data-sh-total role="status"></span>
      </div>
      <div class="card" data-sh-table></div>`;
    const plant = host.querySelector('[data-sh-filter="plant"]');
    const order = host.querySelector('[data-sh-filter="order"]');
    const search = host.querySelector("[data-sh-search]");
    const tiles = [...host.querySelectorAll("[data-sh-category]")];
    const table = host.querySelector("[data-sh-table]");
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
      table.innerHTML = this.table(shown, rows.length ? "No matching shortages." : "No material shortages.");
      UI.bindTable?.(table);
      exportButton.disabled = !shown.length;
    };
    for (const tile of tiles) tile.addEventListener("click", () => {
      category = category === tile.dataset.shCategory ? "" : tile.dataset.shCategory;
      draw();
    });
    plant.addEventListener("change", draw);
    order.addEventListener("change", draw);
    UI.bindSearch(search, draw);
    table.addEventListener("click", (event) => {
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

  /**
   * Where the part's cover stands: a purchase request or order in the buyer's words (BUYING_STATUS in js/badges.js), stock
   * in the store's words (set aside, issued, to buy).
   */
  stage(row) {
    const words = (value) => UI.sentenceCase(String(value || "").replace(/_/g, " "));
    if (row.document_type === "po") return {
      draft: "Not submitted", submitted: "PO to approve", approved: "PO to send", sent: "Supplier to confirm",
      acknowledged: "PO raised", part_received: "Part received", received: "Received", closed: "Closed",
    }[row.stage] || (row.stage ? words(row.stage) : "PO raised");
    return {
      set_aside: "Stock set aside", issued: "Issued from stock", no_request: "To buy",
      draft: "Not submitted", submitted: "Waiting for approval", approved: "To source",
      returned: "Sent back", rfq: "RFQ sent",
    }[row.stage] || words(row.stage) || "To source";
  },

  /** The one work list: order, part, short quantity, owner, need-by date, status, Next step. */
  table(rows, empty) {
    const enc = encodeURIComponent;
    return UI.dataTable({
      label: "Shortages", worklist: true, empty,
      columns: [
        { key: "order", label: "Order", type: "doc" }, { key: "part", label: "Part" },
        { key: "short", label: "Short", type: "qty" }, { key: "owner", label: "Owner", type: "person" },
        { key: "due", label: "Needed by", type: "date" }, { key: "status", label: "Status", type: "status" },
        UI.nextStepColumn(),
      ],
      rows: rows.map((r, index) => {
        const order = r.production
          ? UI.documentNumber(r.order_no, { href: `#/plan-tracker?plan=${enc(r.order_no)}`, showType: false })
          : UI.documentNumber(r.mr_no, { href: r.check_no ? `#/store-check/${enc(r.check_no)}` : "", showType: false });
        const part = [r.item_name || r.item_code, r.product_name && `for ${r.product_name}`].filter(Boolean).join(" · ");
        return {
          key: `${r.mr_no || r.order_no}|${r.item_code}|${index}`,
          values: { order: r.order_no || r.mr_no, part: r.item_name || r.item_code, short: r.short_qty, owner: r.owner, due: r.need_by },
          cells: {
            order,
            part: UI.tableText(part, "", [part, r.item_code, r.plant, `Needed ${UI.quantity(r.need_qty, r.uom)}`].filter(Boolean).join("\n")),
            short: UI.tableText(UI.quantity(r.short_qty, r.uom)),
            owner: UI.tableText(r.owner || "Unassigned"),
            due: r.need_by || "",
            status: this.status(r),
            actions: this.nextStep(r, index),
          },
        };
      }),
    });
  },

  /** The status: the document's state; a chip where someone must act (nothing raised yet, or late). */
  status(row) {
    const late = row.late_days ? `${plural(row.late_days, "day")} late` : "";
    const expected = row.expected ? `expected ${UI.listDate(row.expected)}` : "";
    const fromStock = row.category !== "stock" && Number(row.from_stock) > 0 ? `${UI.quantity(row.from_stock, row.uom)} from stock` : "";
    const orderBy = !row.expected && row.order_by ? `order by ${UI.listDate(row.order_by)}` : "";
    const reason = [row.document_no, expected, late, fromStock, orderBy].filter(Boolean).join(" · ");
    const act = row.category === "none" || row.category === "late";
    const tone = row.category === "none" || row.category === "late" ? "rejected" : row.category === "stock" ? "approved" : "waiting";
    return OpsKit.status(late && row.category === "late" ? late : this.stage(row), { act, tone, reason });
  },

  /** The one button of a row: Request (create the purchase request), Remind the approver, Follow up with the buyer, else View. */
  nextStep(row, index) {
    if (row.category === "none" && row.can_create) return UI.nextStep("Request", { data: { shCreate: index }, title: "Create a purchase request" });
    if (row.can_remind) return UI.nextStep("Remind", { data: { shRemind: index }, title: "Remind the approver" });
    if ((row.category === "late" || row.document_type === "rfq") && /^[^\s@,;?&#]+@[^\s@,;?&#]+$/.test(row.buyer_email || "")) {
      const subject = encodeURIComponent(`${row.order_no} · ${row.item_code} · ${row.document_no}`);
      const body = encodeURIComponent(`Could you check ${row.document_no} for ${row.order_no}? ${row.item_name || row.item_code} is needed by ${UI.date(row.need_by)}.`);
      return UI.nextStep("Follow up", { href: `mailto:${encodeURIComponent(row.buyer_email)}?subject=${subject}&body=${body}`, title: "Email the buyer" });
    }
    const enc = encodeURIComponent;
    const href = row.document_type === "check" ? `#/store-check/${enc(row.document_no)}` : row.document_href ||
      (row.check_no ? `#/store-check/${enc(row.check_no)}` : row.mr_no ? `#/material-requests/${enc(row.mr_no)}` : "");
    return UI.nextStep("View", href ? { href } : { title: "Nothing to open" });
  },

  /** Makes the purchase request for a confirmed shortage (or opens the one already buying for it); a second click opens it. */
  async create(button, row, reload) {
    button.disabled = true;
    const result = await API.postJSON("/api/shortages/request", { mr_no: row.mr_no, item_code: row.item_code });
    if (!result.ok) {
      UI.actionToast({ outcome: "The request was not created", detail: OpsKit.errorText(result.data, ""), kind: "error" });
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
      UI.actionToast({ outcome: "The reminder was not sent", detail: OpsKit.errorText(error, ""), kind: "error" });
      button.disabled = false;
    }
  },

  export(rows) {
    UI.downloadRows("material-shortages.csv",
      ["Part", "Code", "Plant", "Needed", "Short", "Unit", "Production order", "Needed by", "Product",
        "Status", "Document", "Expected", "Order by", "Owner", "Role"],
      rows.map((r) => [r.item_name, r.item_code, r.plant, r.need_qty, r.short_qty, r.uom, r.order_no, r.need_by,
        r.product_name, this.stage(r), r.document_no, r.expected, r.order_by, r.owner, r.owner_role]));
  },
};
