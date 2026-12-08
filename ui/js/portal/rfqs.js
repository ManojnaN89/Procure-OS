const PortalRFQs = {
  fieldLabels: {
    qty: "Quantity", unit_price: "Unit price", currency: "Currency",
    gst_rate: "GST rate", price_includes_gst: "Price includes GST", delivery_on: "Delivery date",
    payment_days: "Payment terms", freight_included: "Freight", freight: "Freight amount",
    warranty_months: "Warranty", valid_until: "Valid until",
  },

  render(host, no) {
    if (no) return this.detail(host, no);
    host.innerHTML = PortalUI.heading("RFQs") + '<div class="portal-stack" data-rfq-list></div>';
    const list = host.querySelector("[data-rfq-list]");
    const filters = [["open", "Open", (rfq) => rfq.status === "open"],
      ["closed", "Past", (rfq) => rfq.status === "closed"], ["all", "All"]];
    let selected = "open";
    return PortalUI.paged(list, "/rfqs", "Loading RFQs…", (items, more) =>
      PortalUI.filtered(list, "Show RFQs", filters, selected, items, (results, rows) => {
        results.innerHTML = rows.length ? this.list(rows) : UI.emptyState({ title: "No RFQs in this view" });
        const table = results.querySelector(".suite-table-scroll");
        if (!table) return;
        table.dataset.portalBound = "";
        UI.bindTable(table, { onOpen: (number) => { location.hash = `#/rfqs/${encodeURIComponent(number)}`; } });
      }, (key) => { selected = key; }, { more, hook: "data-rfq-filter" }));
  },

  /** A closed RFQ takes no more quotes, so it shows no due date. */
  deadline(rfq) {
    return rfq.status === "open" ? UI.quoteDeadline(rfq.quote_cutoff_at) : "Closed";
  },

  list(rows) {
    return UI.card({ cls: "portal-list-card", body: PortalUI.table(
      ["Item and RFQ", "Items", "Status", "Quote cutoff"], rows.map((rfq) => [
        UI.recordButton(PortalUI.itemName(rfq.lines[0]) || rfq.no, rfq.no), escapeHtml(plural(rfq.lines.length, "item")),
        UI.pill(rfq.status === "open" ? "Open" : "Closed", "muted"), this.deadline(rfq),
      ]), { keys: rows.map((rfq) => rfq.no), values: rows.map((rfq) => ({ 3: rfq.quote_cutoff_at })), open: true }),
    });
  },

  detail(host, no) {
    host.innerHTML = UI.backLink("#/rfqs", "RFQs") + '<div class="rec-page portal-record" data-rfq-detail></div>';
    const record = host.querySelector("[data-rfq-detail]");
    const path = `/rfqs/${encodeURIComponent(no)}`;
    const refresh = async () => {
      const rfq = await PortalAPI.json(path);
      if (record.isConnected) this.paintDetail(record, rfq, refresh);
    };
    return PortalUI.load(record, "Loading the RFQ", () => PortalAPI.json(path), (rfq) => {
      this.paintDetail(record, rfq, refresh);
      void PortalAPI.json(path + "/viewed", { method: "POST" }).catch(() => {
        if (record.isConnected) UI.toast("The viewing status could not be updated.", "error");
      });
    });
  },

  paintDetail(host, rfq, refresh) {
    host.innerHTML = `<header class="card rec-head">
      <div><div class="rec-head-title"><h1>Request for quotation ${PortalUI.text(rfq.no)}</h1>
        ${UI.pill(rfq.status === "open" ? "Open" : "Closed", "muted")}</div>
        <p class="rec-head-line">${escapeHtml(plural(rfq.lines.length, "item"))}
          · ${this.deadline(rfq)}
          ${rfq.delivery_place?.name ? " · Deliver to " + PortalUI.text(rfq.delivery_place.name) : ""}
          ${rfq.buyer_contact ? " · Buyer: " + PortalUI.text(rfq.buyer_contact.email || rfq.buyer_contact.name) : ""}</p></div>
      <div class="rec-head-actions"><button type="button" class="btn" data-rfq-download="pdf">Download RFQ (PDF)</button></div>
    </header><div data-quote-host></div>`;
    host.querySelector("[data-rfq-download]").onclick = (event) => this.download(event.currentTarget, rfq);
    const editor = host.querySelector("[data-quote-host]");
    this.editor(editor, rfq, rfq.quote, refresh);
    PortalUI.bindTables(host);
  },


  async download(button, rfq) {
    button.disabled = true;
    try {
      const format = button.dataset.rfqDownload;
      const kind = format === "pdf" ? "pdf" : "quote-form";
      const response = await PortalAPI.response(`/rfqs/${encodeURIComponent(rfq.no)}/${kind}`, {
        accept: format === "pdf" ? "application/pdf" : "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      });
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = `${rfq.no.replace(/[^a-z0-9_-]/gi, "_")}.${format}`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      UI.toast(PortalUI.error(error), "error");
    } finally {
      button.disabled = false;
    }
  },

  counterOffers(host, rfq, refresh, featured = false) {
    const offers = (rfq.counter_offers || []).filter((offer) => !featured || offer.status === "pending").slice().reverse();
    const names = new Map(rfq.lines.map((line) => [String(line.line_no), line.description]));
    const words = { pending: "Awaiting your reply", accept: "Accepted", revise: "Revised quote sent",
      decline: "Declined · previous offer kept", expired: "Expired" };
    host.innerHTML = (featured ? offers.slice(0, 1) : offers).map((offer) => {
      const targets = Object.entries(offer.targets);
      const open = offer.status === "pending";
      return UI.card({
        title: offer.final_round ? "Best and final offer" : "Counter-offer",
        sub: `Round ${offer.round} · ${words[offer.status] || ""}`,
        body: `<p>Reply by <strong>${PortalUI.date(offer.reply_by)}</strong></p>
          ${offer.note ? `<p>${escapeHtml(offer.note)}</p>` : ""}
          ${PortalUI.table(["Item", "Your last price", "Target per unit before GST", "Your revised price"], targets.map(([line, amount]) => [
            escapeHtml(names.get(line) || "Item"),
            escapeHtml(PortalUI.money(offer.base_prices?.[line], "INR", true)),
            escapeHtml(PortalUI.money(amount, "INR", true)),
            offer.response_prices[line] ? escapeHtml(PortalUI.money(offer.response_prices[line], "INR")) : "—",
          ]))}
          ${open ? `<form class="portal-form" data-offer="${offer.id}">
            <label>Response<select name="action"><option value="accept">Accept target</option>
              <option value="revise">Send revised prices</option><option value="decline">Decline counter-offer</option></select></label>
            <fieldset data-revised hidden disabled><legend>Unit prices before GST</legend>${targets.map(([line, amount]) =>
              `<label>${escapeHtml(names.get(line) || "Item")}<input type="number" min="0.01" step="0.01"
                name="${escapeHtml(line)}" value="${escapeHtml(amount)}" required></label>`).join("")}</fieldset>
            ${featured ? `<div class="btn-row">
              <button class="btn btn-primary" type="button" data-offer-action="accept">Accept${targets.length === 1 ? " " + escapeHtml(PortalUI.money(targets[0][1], "INR", true)) : " targets"}</button>
              <button class="btn" type="button" data-offer-action="revise">Send a revised price</button>
              <button class="btn" type="button" data-offer-action="decline">Keep previous price</button>
            </div>` : ""}
            ${UI.formActions({ primary: '<button class="btn" type="submit">Send response</button>' })}
            ${PortalUI.notice()}</form>` : ""}`,
      });
    }).join("");
    const write = PortalAPI.writer();
    host.querySelectorAll("form[data-offer]").forEach((form) => {
      const action = form.elements.namedItem("action");
      const prices = form.querySelector("[data-revised]");
      action.onchange = () => { prices.hidden = prices.disabled = action.value !== "revise"; };
      form.querySelectorAll("[data-offer-action]").forEach((button) => button.onclick = () => {
        action.value = button.dataset.offerAction;
        action.onchange();
        if (action.value === "revise") prices.querySelector("input")?.focus();
        else form.requestSubmit();
      });
      PortalUI.bind(form, async (data) => {
        const response = data.get("action");
        if (!await UI.confirmAction({ title: "Send your response?", message: rfq.no, danger: response === "decline" })) return;
        const values = Object.fromEntries([...data].filter(([name]) => name !== "action"));
        const address = `/rfqs/${encodeURIComponent(rfq.no)}/counter-offers/${form.dataset.offer}/respond`;
        const result = await write(address, "POST", { action: response, prices: values });
        UI.actionToast({ outcome: response === "decline" ? "counter-offer declined" : "quote revision sent",
          number: rfq.no, next: { message: response === "decline" ? "Previous offer stays with the buyer" : "Buyer reviews the revised quote" },
          href: `#/rfqs/${encodeURIComponent(rfq.no)}` });
        if (form.isConnected && result) await refresh();
      });
    });
  },

  editor(host, rfq, draft, refresh, active = "prices", message = "") {
    const submitted = draft?.status === "submitted";
    const stale = draft && draft.rfq_revision !== rfq.revision;
    if (submitted || stale || rfq.status !== "open" || !rfq.lines.length
        || (!rfq.can_revise_quote && rfq.counter_offers?.length)) {
      this.receipt(host, rfq, draft, refresh);
      return;
    }
    const quotes = new Map(draft?.lines.map((line) => [line.line_no, line]));
    const units = [...new Set(rfq.lines.map((line) => line.uom).filter(Boolean))];
    const prices = `<div class="portal-quote-grid">
      <table><colgroup><col><col class="quote-qty"><col class="quote-need"><col class="quote-price">
        <col class="quote-gst"><col class="quote-date"><col class="quote-amount"><col class="quote-skip"></colgroup>
      <thead><tr><th scope="col">Item</th><th scope="col" class="number">Quantity<small>${PortalUI.text(units.join(" / "))}</small></th>
        <th scope="col">Need by</th><th scope="col" class="number">Unit price<small>₹</small></th><th scope="col" class="number">GST<small>%</small></th>
        <th scope="col">Your delivery date</th><th scope="col" class="number">Line total<small>₹ excl. GST</small></th>
        <th scope="col">Can’t supply</th></tr></thead>
      <tbody>${rfq.lines.map((line) => this.line(line, quotes.get(line.line_no), !draft, units.length > 1)).join("")}</tbody></table>
      </div><datalist id="portal-gst-rates">${(rfq.gst_rates || []).map((rate) => `<option value="${escapeHtml(rate)}"></option>`).join("")}</datalist>
      <p class="cell-muted">Lower the quantity if you can only supply part of what was requested.</p>`;
    const attachment = `<p>Attach a PDF or Excel quotation. The buyer compares the prices entered in this form.</p>
      <label>Quotation file (optional)<input type="file" name="file" accept=".pdf,.xlsx,.xls"></label>
      <p class="cell-muted">${Number(rfq.quote_upload_limit_bytes) / 1048576} MB maximum
        ${draft?.has_attachment ? " · A file is already attached to this draft." : ""}</p>
      <div class="btn-row"><button class="btn" type="button" data-rfq-download="xlsx">Download Excel form</button>
        <button class="btn" type="submit" value="upload" formnovalidate>Read file into a draft</button></div>`;
    const steps = [{ name: "Prices" }, { name: "Terms" }, { name: "Attach and submit" }];
    const tabs = [
      { key: "prices", label: "1 · Prices", html: prices },
      { key: "terms", label: "2 · Terms", html: this.terms(rfq, draft) },
      { key: "attach", label: "3 · Attach and submit", html: attachment },
    ];
    const trail = UI.recordTrail({ title: "Quote progress", label: "Quote steps", steps, now: tabs.findIndex((tab) => tab.key === active) });
    host.innerHTML = `<form class="portal-form portal-quote-form" data-quote-form>
      <div class="card portal-record-trail">${trail}</div>
      ${message ? `<p role="status">${escapeHtml(message)}</p>` : ""}${this.review(draft)}
      <div class="portal-quote-layout"><section class="card portal-tab-card">${UI.tabs("portal-quote-tabs", tabs, active)}</section>
        <aside class="card portal-quote-summary"><h2>Your quote</h2><div data-quote-total aria-live="polite">Enter prices to see your total.</div>
          <button class="btn btn-primary" type="submit" value="submit">Submit quote</button>
          <button class="btn" type="submit" value="save">Save draft</button></aside></div>
      ${PortalUI.notice()}
    </form>`;
    this.bindEditor(host, rfq, draft, refresh);
  },

  terms(rfq, draft) {
    return `<div class="portal-quote-terms">
      <section><h3>Payment</h3><p class="cell-muted">Requested: ${PortalUI.text(rfq.terms?.payment)}</p><div class="portal-term-grid">
        <label for="quote-payment">Payment terms (days)</label>
        <input id="quote-payment" type="number" name="payment_days" min="0" step="1" value="${escapeHtml(draft?.payment_days)}">
      </div></section>
      <section><h3>Freight &amp; packing</h3><p class="cell-muted">${PortalUI.text(rfq.terms?.delivery)}</p><div class="portal-term-grid">
        <label for="quote-freight-choice">Freight</label><select id="quote-freight-choice" name="freight_included">
          <option value="">Choose</option><option value="yes"${draft?.freight_included === true ? " selected" : ""}>Included in prices</option>
          <option value="no"${draft?.freight_included === false ? " selected" : ""}>Charged separately</option></select>
        <label for="quote-freight" data-freight-amount>Freight amount (₹)</label>
        <input id="quote-freight" name="freight" data-freight-amount inputmode="decimal"
          pattern="${PortalUI.moneyPattern}" value="${draft?.freight == null ? "" : escapeHtml(PortalUI.money(draft.freight).slice(1))}">
      </div></section>
      <section><h3>Other charges and price basis <span class="cell-muted">(optional)</span></h3><div class="portal-term-grid">
        <label for="quote-packing">Packing and forwarding (₹)</label>
        <input id="quote-packing" name="packing_forwarding" inputmode="decimal" pattern="${PortalUI.moneyPattern}" value="${draft?.packing_forwarding == null ? "" : escapeHtml(PortalUI.money(draft.packing_forwarding).slice(1))}">
        <label for="quote-insurance">Insurance (₹)</label>
        <input id="quote-insurance" name="insurance" inputmode="decimal" pattern="${PortalUI.moneyPattern}" value="${draft?.insurance == null ? "" : escapeHtml(PortalUI.money(draft.insurance).slice(1))}">
        <label for="quote-oneoff">One-off charge, such as tooling (₹)</label>
        <input id="quote-oneoff" name="one_off_charge" inputmode="decimal" pattern="${PortalUI.moneyPattern}" value="${draft?.one_off_charge == null ? "" : escapeHtml(PortalUI.money(draft.one_off_charge).slice(1))}">
        <label for="quote-oneoff-label">One-off charge is for</label>
        <input id="quote-oneoff-label" name="one_off_label" maxlength="200" value="${escapeHtml(draft?.one_off_label)}">
        <label for="quote-basis">Price basis</label><select id="quote-basis" name="price_basis">
          <option value="firm"${draft?.price_basis === "linked" ? "" : " selected"}>Firm price</option>
          <option value="linked"${draft?.price_basis === "linked" ? " selected" : ""}>Linked to a metal price</option></select>
        <label for="quote-metal" data-linked>Metal</label>
        <input id="quote-metal" name="price_metal" maxlength="60" data-linked value="${escapeHtml(draft?.price_metal)}">
        <label for="quote-base-rate" data-linked>Base rate (₹ per unit)</label>
        <input id="quote-base-rate" name="price_base_rate" inputmode="decimal" pattern="${PortalUI.moneyPattern}" data-linked value="${draft?.price_base_rate == null ? "" : escapeHtml(PortalUI.money(draft.price_base_rate).slice(1))}">
        <label for="quote-base-uom" data-linked>Unit of the base rate</label>
        <input id="quote-base-uom" name="price_base_uom" maxlength="20" data-linked value="${escapeHtml(draft?.price_base_uom)}">
      </div></section>
      <section><h3>Warranty &amp; validity</h3><div class="portal-term-grid">
        <label for="quote-warranty">Warranty (months)</label>
        <input id="quote-warranty" type="number" name="warranty_months" min="0" step="1" value="${escapeHtml(draft?.warranty_months)}">
        <label for="quote-validity">Quote valid until</label>
        ${this.dateInput("Valid until", "valid_until", draft?.valid_until, "quote-validity")}
      </div></section>
      <section><h3>Notes</h3><div class="portal-term-grid"><label for="quote-notes">Packing and other notes</label>
        <textarea id="quote-notes" name="remarks" rows="3" maxlength="2000" placeholder="Packing included or extra, substitutions, or part deliveries">${escapeHtml(draft?.remarks)}</textarea>
      </div></section>
    </div>`;
  },

  dateInput(label, name, value, id = name) {
    return `<input type="text" id="${escapeHtml(id)}" name="${escapeHtml(name)}" aria-label="${escapeHtml(label)}"
      data-filter-date placeholder="DD Mmm YYYY" autocomplete="off" value="${value ? escapeHtml(UI.filterDateText(value)) : ""}">`;
  },

  line(line, offer, fresh, mixedUnits) {
    const no = escapeHtml(line.line_no);
    const label = PortalUI.itemName(line) || "Item";
    const amount = offer?.qty != null ? formatQty(offer.qty) : fresh ? formatQty(line.qty) : "";
    return `<tr data-quote-line="${no}">
      <th scope="row">${escapeHtml(label)}<small>${escapeHtml(PortalUI.quantity(line.qty, mixedUnits ? line.uom : ""))} requested</small></th>
      <td class="number"><input name="qty-${no}" aria-label="Quantity" type="number" inputmode="decimal"
        min="${line.whole_quantity ? 1 : 0.0001}" step="${line.whole_quantity ? 1 : 0.0001}" max="${escapeHtml(line.max_quantity || line.qty)}"
        value="${escapeHtml(amount)}"></td>
      <td>${PortalUI.date(line.need_by)}</td>
      <td class="number"><input name="price-${no}" aria-label="Unit price in rupees" inputmode="decimal"
        pattern="${PortalUI.moneyPattern}" value="${offer?.unit_price == null ? "" : escapeHtml(PortalUI.money(offer.unit_price).slice(1))}">
        <select name="includes-${no}" aria-label="Price includes GST">
          ${offer && offer.price_includes_gst == null ? '<option value="" selected>Choose</option>' : ""}
          <option value="no">Before GST</option><option value="yes"${offer?.price_includes_gst === true ? " selected" : ""}>Includes GST</option>
        </select></td>
      <td class="number"><input name="gst-${no}" aria-label="GST rate %" list="portal-gst-rates" inputmode="decimal"
        pattern="[0-9]+([.][0-9]{1,2})?" value="${escapeHtml(offer?.gst_rate)}"></td>
      <td>${this.dateInput("Your delivery date", `delivery-${no}`, offer?.delivery_on)}</td>
      <td class="number"><output data-line-amount>—</output></td>
      <td><input class="portal-switch" type="checkbox" role="switch" name="skip-${no}" aria-label="Can’t supply ${escapeHtml(label)}"${offer || fresh ? "" : " checked"}></td>
    </tr>`;
  },

  offer(data, fields) {
    const lines = fields.flatMap((field) => {
      const no = field.dataset.quoteLine;
      if (data.has(`skip-${no}`)) return [];
      const read = (name) => data.get(`${name}-${no}`)?.trim() || null;
      const basis = read("includes");
      return [{
        line_no: Number(no), qty: read("qty"), unit_price: read("price")?.replaceAll(",", "") ?? null,
        currency: "INR", gst_rate: read("gst"),
        price_includes_gst: basis === null ? null : basis === "yes", delivery_on: read("delivery"),
      }];
    });
    return { lines, payment_days: data.get("payment_days") || null,
      freight_included: data.get("freight_included") ? data.get("freight_included") === "yes" : null,
      freight: data.get("freight")?.trim().replaceAll(",", "") || null, warranty_months: data.get("warranty_months") || null,
      valid_until: data.get("valid_until") || null, remarks: data.get("remarks")?.trim() || null,
      ...Object.fromEntries(["packing_forwarding", "insurance", "one_off_charge", "price_base_rate"]
        .map((name) => [name, data.get(name)?.trim().replaceAll(",", "") || null])),
      one_off_label: data.get("one_off_label")?.trim() || null,
      price_basis: data.get("price_basis") === "linked" ? "linked" : "firm",
      price_metal: data.get("price_basis") === "linked" ? data.get("price_metal")?.trim() || null : null,
      price_base_uom: data.get("price_basis") === "linked" ? data.get("price_base_uom")?.trim() || null : null };
  },

  summary(rfq, figures, offer) {
    return UI.facts([
      ["Items quoted", `${figures.lines.length} of ${rfq.lines.length}`],
      ["Total excl. GST", PortalUI.money(figures.subtotal_with_freight)],
      ["GST", PortalUI.money(figures.gst)],
      ["Freight", offer.freight_included ? "Included" : PortalUI.money(offer.freight)],
      ["Total incl. GST", PortalUI.money(figures.total_with_freight)],
    ]);
  },

  bindEditor(host, rfq, initialDraft, refresh) {
    const form = host.querySelector("[data-quote-form]");
    const fields = [...form.querySelectorAll("[data-quote-line]")];
    const summary = form.querySelector("[data-quote-total]");
    const create = `/rfqs/${encodeURIComponent(rfq.no)}/quotes`;
    const read = (offer) => PortalAPI.json(`/rfqs/${encodeURIComponent(rfq.no)}/quote-preview`,
      { method: "POST", body: { rfq_revision: rfq.revision, ...offer } });
    const save = PortalAPI.writer();
    const submit = PortalAPI.writer();
    let draft = initialDraft;
    let saved = draft?.id ? JSON.stringify(this.offer(PortalUI.formData(form), fields)) : null;
    let savedFile = null;
    form.querySelector("[data-rfq-download]").onclick = (event) => this.download(event.currentTarget, rfq);
    const updateFreight = () => {
      const hidden = form.elements.freight_included.value !== "no";
      form.querySelectorAll("[data-freight-amount]").forEach((node) => { node.hidden = hidden; });
      form.elements.freight.disabled = hidden;
    };
    updateFreight();
    const updateBasis = () => {
      const hidden = form.elements.price_basis.value !== "linked";
      form.querySelectorAll("[data-linked]").forEach((node) => { node.hidden = hidden; });
    };
    updateBasis();
    form.elements.price_basis.onchange = updateBasis;
    fields.forEach((row) => {
      const skip = row.querySelector("[role=switch]");
      const update = () => {
        row.classList.toggle("is-skipped", skip.checked);
        row.querySelectorAll("input:not([role=switch]), select").forEach((input) => { input.disabled = skip.checked; });
        if (skip.checked) row.querySelector("output").textContent = "Not quoted";
      };
      skip.onchange = update;
      update();
    });
    form.elements.freight_included.onchange = updateFreight;
    form.addEventListener("invalid", (event) => {
      const panel = event.target.closest("[data-tabs-panel]");
      if (panel?.hidden && !form.querySelector("[data-tabs-panel]:not([hidden]) :invalid")) UI.showTabOf(event.target);
    }, true);
    const tabList = form.querySelector("#portal-quote-tabs");
    new MutationObserver(() => {
      const active = [...tabList.children].findIndex((tab) => tab.getAttribute("aria-selected") === "true");
      form.querySelectorAll(".rec-train > li").forEach((step, index) => {
        step.classList.toggle("is-now", index === active);
        if (index === active) step.setAttribute("aria-current", "step");
        else step.removeAttribute("aria-current");
        const label = step.querySelector(".sr-only");
        if (label) label.textContent = index === active ? " (current step)" : "";
      });
    }).observe(tabList, { subtree: true, attributes: true, attributeFilter: ["aria-selected"] });
    form.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.isComposing && event.target.matches('input:not([type="file"], [type="checkbox"])')) {
        event.preventDefault();
        form.requestSubmit(form.querySelector('button[value="save"]'));
      }
    });
    let timer;
    let version = 0;
    const updatePreview = () => {
      const current = ++version;
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const offer = this.offer(PortalUI.formData(form), fields);
        try {
          const figures = await read({ lines: offer.lines, freight: offer.freight, freight_included: offer.freight_included });
          if (current !== version || !form.isConnected) return;
          summary.innerHTML = this.summary(rfq, figures, offer);
          const amounts = new Map(figures.lines.map((line) => [String(line.line_no), line.amount]));
          fields.forEach((row) => {
            row.querySelector("output").textContent = row.querySelector("[role=switch]").checked
              ? "Not quoted" : PortalUI.money(amounts.get(row.dataset.quoteLine));
          });
        } catch (error) {
          if (current !== version || !form.isConnected) return;
          summary.textContent = PortalUI.error(error);
          fields.filter((row) => !row.classList.contains("is-skipped")).forEach((row) => {
            row.querySelector("output").textContent = "—";
          });
        }
      }, 250);
    };
    form.addEventListener("input", updatePreview);
    form.addEventListener("change", updatePreview);
    updatePreview();

    PortalUI.bind(form, async (data, button) => {
      const file = form.elements.file.files[0];
      const offer = this.offer(data, fields);
      const action = button?.value;
      const body = { rfq_revision: rfq.revision, ...offer };
      const upload = (readFile) => {
        if (!file?.size) throw new Error("Choose a PDF or spreadsheet.");
        const payload = new FormData();
        payload.set("file", file);
        if (readFile) {
          payload.set("rfq_revision", String(rfq.revision));
          for (const [name, value] of Object.entries(offer)) {
            if (name !== "lines" && value != null) payload.set(name, String(value));
          }
        } else payload.set("offer", JSON.stringify(body));
        return save(create, "POST", payload);
      };
      if (action === "upload") {
        if ((draft?.id || offer.lines.some((line) => line.unit_price)) && !await UI.confirmAction({
          title: "Read prices from the file?", message: "This starts a new draft with prices from the file.",
        })) return;
        const imported = await upload(true);
        if (host.isConnected) this.editor(host, rfq, imported, refresh, "prices", "Check the values read from the file.");
        return;
      }
      if (!offer.lines.length) throw new Error("Quote at least one item.");
      const path = () => `/quotes/${encodeURIComponent(draft.id)}`;
      const signature = JSON.stringify(offer);
      if (action === "submit") {
        const missing = offer.lines.find((line) => !line.qty || !line.unit_price || line.gst_rate === null
          || line.price_includes_gst === null || !line.delivery_on);
        if (missing) {
          UI.showTab("portal-quote-tabs", "prices");
          throw new Error("Complete the quantity, price, GST and delivery date for every item you can supply.");
        }
        if (offer.payment_days === null || offer.freight_included === null || !offer.valid_until
            || (offer.freight_included === false && offer.freight === null)) {
          UI.showTab("portal-quote-tabs", "terms");
          throw new Error("Enter payment days, freight and the date your quote is valid until.");
        }
        const figures = await read(offer);
        const freight = offer.freight_included === false ? ` including ${PortalUI.money(offer.freight)} in freight` : "";
        const totals = `${plural(figures.lines.length, "item")} · ${PortalUI.money(figures.subtotal_with_freight)} before GST${freight}
          · ${PortalUI.money(figures.gst)} GST · ${PortalUI.money(figures.total_with_freight)} total.`;
        if (!await UI.confirmAction({ title: "Send your quote?", message: totals })) return;
      }
      if (signature !== saved || (file?.size && file !== savedFile)) {
        draft = file?.size && file !== savedFile ? await upload(false) : draft?.id
          ? await save(path(), "PUT", { revision: draft.revision, ...offer })
          : await save(create, "POST", body);
        saved = signature;
        savedFile = file?.size ? file : null;
      }
      if (action === "submit") {
        const result = await submit(path() + "/submit", "POST", { revision: draft.revision });
        if (host.isConnected) {
          this.receipt(host, rfq, { ...draft, ...result, lines: draft.lines }, refresh);
          await refresh();
        }
      } else if (host.isConnected) {
        if (file?.size) form.elements.file.value = "";
        PortalUI.message(form.querySelector("[data-message]"), "Draft saved.");
      }
    }, { uploadFeedback: false });
  },

  receipt(host, rfq, draft, refresh) {
    const sent = draft?.status === "submitted";
    const canRevise = sent && rfq.can_revise_quote;
    const headline = sent ? `Quote sent${draft.submitted_at ? " · " + PortalUI.date(draft.submitted_at, true) : ""}`
      : rfq.status !== "open" ? "Quote entry is closed" : !rfq.lines.length ? "No items were requested"
      : rfq.counter_offers?.length && !rfq.can_revise_quote ? "Reply to the counter-offer" : "This draft is for an earlier RFQ version";
    const notice = canRevise ? `${UI.quoteDeadline(rfq.quote_cutoff_at)}.` : "";
    const action = canRevise ? '<button class="btn btn-primary" type="button" data-revise>Revise quote</button>'
      : !sent && rfq.can_revise_quote && rfq.lines.length ? '<button class="btn btn-primary" type="button" data-revise>Start a new draft</button>' : "";
    const names = new Map(rfq.lines.map((line) => [line.line_no, line]));
    const prices = draft?.lines?.length ? PortalUI.table(["Item", "Quantity", "Quoted unit price", "Delivery date"],
      draft.lines.filter((line) => names.has(line.line_no)).map((line) => [
        escapeHtml(PortalUI.itemName(names.get(line.line_no))), PortalUI.text(line.qty),
        PortalUI.money(line.unit_price, line.currency || "INR"), PortalUI.date(line.delivery_on),
      ])) : UI.recordEmpty("No quote sent.");
    const terms = draft ? UI.facts([
      ["Payment days", PortalUI.text(draft.payment_days)], ["Freight", draft.freight_included ? "Included" : PortalUI.money(draft.freight)],
      ["Warranty (months)", PortalUI.text(draft.warranty_months)], ["Valid until", PortalUI.date(draft.valid_until)],
      ["Notes", PortalUI.text(draft.remarks)],
    ]) : UI.recordEmpty("No quote terms recorded.");
    const tabs = [{ key: "prices", label: "Prices", html: prices }, { key: "terms", label: "Terms", html: terms }];
    if (rfq.counter_offers?.length) tabs.push({ key: "offers", label: "Counter-offers", html: '<div class="portal-stack" data-counter-offers></div>' });
    if (sent) tabs.push({ key: "documents", label: "Documents", html: draft.has_attachment
      ? '<button class="btn" type="button" data-portal-quote-source>View attached quotation</button>' + QuoteSources.panel
      : UI.recordEmpty("No file attached.") });
    const trail = sent ? `<div class="card portal-record-trail">${UI.recordTrail({
      title: "Quote progress", label: "Quote steps",
      steps: ["Prices", "Terms", "Attach and submit"].map((name) => ({ name, done: true })), now: -1,
    })}</div>` : "";
    host.innerHTML = `<div class="portal-stack">${UI.card({ title: headline, actions: action, body: notice ? `<p>${escapeHtml(notice)}</p>` : "" })}
      ${trail}
      <section class="card portal-tab-card">${UI.tabs("portal-rfq-record", tabs, rfq.counter_offers?.some((o) => o.status === "pending") ? "offers" : "prices")}</section>
      </div>`;
    host.querySelector("[data-revise]")?.addEventListener("click", () => {
      const seed = canRevise ? { ...draft, id: null, status: "needs_review", rfq_revision: rfq.revision,
        has_attachment: false, issues: [], evidence: [] } : null;
      this.editor(host, rfq, seed, refresh);
    });
    const offers = host.querySelector("[data-counter-offers]");
    if (offers) this.counterOffers(offers, rfq, refresh);
    host.querySelector("[data-portal-quote-source]")?.addEventListener("click", (event) => {
      QuoteSources.open(host.querySelector("[data-quote-source-panel]"), [{
        title: "Attached quotation",
        path: `/rfqs/${encodeURIComponent(rfq.no)}/quotes/${encodeURIComponent(draft.quote_id)}/source`,
        submission: true,
      }], (path) => PortalAPI.response(path), event.currentTarget);
    });
    PortalUI.bindTables(host);
  },


  review(draft) {
    if (!draft) return "";
    const label = (field) => escapeHtml(Object.hasOwn(this.fieldLabels, field) ? this.fieldLabels[field] : field);
    const issues = draft.issues.map((issue) => `<li>${issue.line_no == null ? "" : `Line ${escapeHtml(issue.line_no)} · `}${label(issue.field)} · ${issue.code === "missing" ? "Missing" : "Check the value"}</li>`);
    const evidence = draft.evidence.map((entry) => [
      PortalUI.text(entry.line_no), label(entry.field), PortalUI.text(entry.token),
      PortalUI.text(typeof entry.locator === "object" ? JSON.stringify(entry.locator) : entry.locator),
    ]);
    return `${issues.length ? UI.callout("warning", "Check these fields", `<ul>${issues.join("")}</ul>`) : ""}
      ${evidence.length ? `<details><summary>Values read from the file</summary>${PortalUI.table(["Line", "Field", "Value", "Source"], evidence)}</details>` : ""}`;
  },
};
