const PortalRFQs = {
  fieldLabels: {
    qty: "Quantity", unit_price: "Unit price", currency: "Currency",
    gst_rate: "GST rate", price_includes_gst: "Price includes GST", delivery_on: "Delivery date",
    payment_days: "Payment terms", freight_included: "Freight", freight: "Freight amount",
    warranty_months: "Warranty", valid_until: "Valid until",
  },
  tabs: [["to-quote", "To quote", "to_quote"], ["quoted", "Quoted", "quoted"], ["closed", "Closed", "closed"], ["all", "All"]],

  render(host, key) {
    if (key && !this.tabs.some(([tab]) => tab === key)) return this.detail(host, key);
    host.innerHTML = PortalUI.heading("RFQs") + '<div class="portal-stack" data-rfq-list></div>';
    const list = host.querySelector("[data-rfq-list]");
    const filters = this.tabs.map(([tab, label, match]) => [tab, label, match ? (rfq) => rfq.tab === match : undefined]);
    return PortalUI.load(list, "Loading RFQs…", () => PortalWork.all("/rfqs"), (rfqs) => {
      const first = filters.find(([, , match]) => match && rfqs.some(match));
      const selected = this.tabs.some(([tab]) => tab === key) ? key : first ? first[0] : "all";
      PortalUI.filtered(list, "Show RFQs", filters, selected, rfqs, (results, rows, tab) => {
        results.innerHTML = rows.length ? UI.card({ cls: "portal-list-card", body: this.list(rows, tab) })
          : UI.emptyState({ title: "No RFQs in this view", compact: true });
        const table = results.querySelector(".suite-table-scroll");
        if (!table) return;
        table.dataset.portalBound = "";
        UI.bindTable(table, { onOpen: (number) => { location.hash = `#/rfqs/${encodeURIComponent(number)}`; } });
      }, (tab) => history.replaceState(null, "", `#/rfqs/${tab}`));
    });
  },

  itemName(rfq) {
    const [first] = rfq.lines;
    const more = rfq.lines.length - 1;
    return (PortalUI.itemName(first) || rfq.no) + (more > 0 ? ` and ${plural(more, "more item")}` : "");
  },

  quantity(rfq) {
    return rfq.lines.length === 1 ? escapeHtml(UI.quantity(rfq.lines[0].qty, rfq.lines[0].uom)) : escapeHtml(plural(rfq.lines.length, "item"));
  },

  status(rfq, tab = "all") {
    const words = { quoted: ["Quote sent", "info"], awarded: ["Awarded", "done"], not_awarded: ["Not awarded", "muted"],
      declined: ["Declined", "muted"], closed: ["Closed", "muted"] };
    if (rfq.state === "to_quote") {
      return UI.pill(rfq.days_left === 0 ? "Closes today" : `Closes in ${PortalUI.days(rfq.days_left)}`, "waiting");
    }
    if (rfq.state === "quoted" && tab === "quoted") return `<span class="portal-muted">Sent ${PortalUI.short(rfq.quoted_at)}</span>`;
    const [label, tone] = words[rfq.state];
    return UI.pill(label, tone) + (rfq.po_no ? ` <a href="#/orders/${encodeURIComponent(rfq.po_no)}">${escapeHtml(rfq.po_no)}</a>` : "");
  },

  list(rows, tab) {
    return PortalUI.grid("RFQs", [
      { key: "no", label: "RFQ no", width: 190 }, { key: "item", label: "Item" }, { key: "qty", label: "Qty", numeric: true, width: 110 },
      { key: "buyer", label: "Buyer", width: 150 }, { key: "by", label: "Quote by", width: 100 },
      { key: "status", label: "Status", width: 250 }, { key: "actions", label: "", width: 96 },
    ], rows.map((rfq) => ({ key: rfq.no, cells: {
      no: PortalUI.docButton(rfq.no), item: UI.tableText(this.itemName(rfq)), qty: this.quantity(rfq),
      buyer: escapeHtml(rfq.buyer?.name || "—"), by: PortalUI.short(rfq.quote_by), status: this.status(rfq, tab),
      actions: rfq.state === "to_quote" ? `<a class="btn btn-sm btn-primary" href="#/rfqs/${encodeURIComponent(rfq.no)}">Quote</a>` : "",
    }, values: { by: rfq.quote_by } })));
  },

  detail(host, no) {
    host.innerHTML = '<div class="rec-page portal-record" data-rfq-detail></div>';
    const record = host.querySelector("[data-rfq-detail]");
    const path = `/rfqs/${encodeURIComponent(no)}`;
    const refresh = async () => {
      const rfq = await PortalAPI.json(path);
      if (record.isConnected) { this.paintDetail(record, rfq, refresh); PortalWork.invalidate(); PortalWork.get().catch(() => {}); }
    };
    return PortalUI.load(record, "Loading the RFQ", () => PortalAPI.json(path), (rfq) => {
      this.paintDetail(record, rfq, refresh);
      void PortalAPI.json(path + "/viewed", { method: "POST" }).catch(() => {});
    });
  },

  trail(rfq, sent) {
    const received = { name: "RFQ received", done: true, lines: [PortalUI.short(rfq.received_at)] };
    const quoted = { name: sent ? "Quote sent" : "Send quote", done: Boolean(sent), lines: sent?.submitted_at ? [PortalUI.short(sent.submitted_at)] : [] };
    const steps = rfq.state === "declined" ? [received, { name: "Declined", done: true }]
      : rfq.state === "closed" ? [received, { name: "Closed", done: true }]
      : rfq.state === "not_awarded" ? [received, quoted, { name: "Not awarded", done: true }]
      : [received, quoted, { name: rfq.state === "awarded" ? "Awarded" : "Award", done: rfq.state === "awarded" },
        { name: "PO", done: Boolean(rfq.po_no), href: rfq.po_no ? `#/orders/${encodeURIComponent(rfq.po_no)}` : undefined }];
    return UI.recordTrail({ label: "Request progress", steps, now: steps.findIndex((step) => !step.done), plain: true });
  },

  paintDetail(host, rfq, refresh) {
    const sent = rfq.quote?.status === "submitted" ? rfq.quote : null;
    const first = rfq.lines[0];
    const titleItem = rfq.lines.length === 1 ? `${PortalUI.itemName(first)} · ${UI.quantity(first.qty, first.uom)}` : plural(rfq.lines.length, "item");
    const needBy = rfq.lines.map((line) => line.need_by).filter(Boolean).sort()[0];
    const pill = rfq.state === "to_quote" ? UI.pill("To quote", "waiting") : this.status(rfq);
    const editable = this.editable(rfq, rfq.quote);
    const actions = '<button type="button" class="btn btn-sm" data-rfq-download="pdf">Download PDF</button>'
      + (editable ? '<button type="button" class="btn btn-sm" data-rfq-download="xlsx">Excel form</button>' : "");
    host.innerHTML = `<div data-rfq-bar></div>${UI.backLink("#/rfqs", "RFQs")}
      <div class="portal-title"><h1><span class="portal-doc">${escapeHtml(rfq.no)}</span> · ${escapeHtml(titleItem)}</h1>${pill}<div class="portal-title-actions">${actions}</div></div>
      ${PortalUI.facts([PortalUI.buyerFact(rfq.buyer), PortalUI.fact("Deliver to", rfq.delivery_place?.name), PortalUI.fact("Due date", needBy ? UI.date(needBy) : ""),
        PortalUI.fact("Payment terms asked", rfq.terms?.payment)])}
      <div class="card portal-record-trail">${this.trail(rfq, sent)}</div><div data-quote-host class="portal-stack"></div>`;
    host.querySelectorAll("[data-rfq-download]").forEach((button) => { button.onclick = () => this.download(button, rfq); });
    this.editor(host.querySelector("[data-quote-host]"), rfq, rfq.quote, refresh, host.querySelector("[data-rfq-bar]"));
    PortalUI.bindTables(host);
  },

  /** The form is for a request still open that the supplier has not quoted, or is revising. */
  editable(rfq, draft) {
    const submitted = draft?.status === "submitted";
    const stale = draft && draft.rfq_revision !== rfq.revision;
    return !(submitted || stale || rfq.status !== "open" || rfq.declined || !rfq.lines.length
      || (!rfq.can_revise_quote && rfq.counter_offers?.length));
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
      decline: "Declined · previous offer kept", expired: "Expired",
      review: "Sent · the buyer decides on your terms", rejected: "Terms not accepted · previous offer kept" };
    host.innerHTML = (featured ? offers.slice(0, 1) : offers).map((offer) => {
      const targets = Object.entries(offer.targets);
      const open = offer.status === "pending";
      const figures = targets.every(([, amount]) => amount != null); // an item with no figure asks for the best and final price
      return UI.card({
        title: offer.final_round ? "Best and final offer" : "Counter-offer",
        sub: `Round ${offer.round} · ${words[offer.status] || ""}`,
        body: `<p>Reply by <strong>${PortalUI.date(offer.reply_by)}</strong></p>
          ${offer.note ? `<p>${escapeHtml(offer.note)}</p>` : ""}
          ${PortalUI.table(["Item", "Your last price", "Target per unit before GST", "Your revised price"], targets.map(([line, amount]) => [
            escapeHtml(names.get(line) || "Item"),
            escapeHtml(PortalUI.money(offer.base_prices?.[line], "INR", true)),
            amount == null ? "Your best and final price" : escapeHtml(PortalUI.money(amount, "INR", true)),
            offer.response_prices[line] ? escapeHtml(PortalUI.money(offer.response_prices[line], "INR")) : "—",
          ]))}
          ${open ? `<form class="portal-form" data-offer="${offer.id}">
            <label>Response<select name="action">${figures ? '<option value="accept">Accept target</option>' : ""}
              <option value="revise"${figures ? "" : " selected"}>Send revised prices</option><option value="decline">Decline counter-offer</option></select></label>
            <fieldset data-revised${figures ? " hidden disabled" : ""}><legend>Unit prices before GST</legend>${targets.map(([line, amount]) =>
              `<label>${escapeHtml(names.get(line) || "Item")}<input type="number" min="0.01" step="0.01"
                name="${escapeHtml(line)}" value="${escapeHtml(amount ?? "")}" required></label>`).join("")}
              <label>Delivery days, if they change<input type="number" min="0" max="999" step="1" name="delivery_days"></label>
              <label>Payment days, if they change<input type="number" min="0" max="365" step="1" name="payment_days"></label></fieldset>
            ${featured ? `<div class="btn-row">
              ${figures ? `<button class="btn btn-primary" type="button" data-offer-action="accept">Accept${targets.length === 1 ? " " + escapeHtml(PortalUI.money(targets[0][1], "INR", true)) : " targets"}</button>` : ""}
              <button class="btn${figures ? "" : " btn-primary"}" type="button" data-offer-action="revise">Send a revised price</button>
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
        const { delivery_days: delivery, payment_days: payment, ...values } =
          Object.fromEntries([...data].filter(([name]) => name !== "action"));
        const terms = { ...(delivery ? { delivery_days: Number(delivery) } : {}), ...(payment ? { payment_days: Number(payment) } : {}) };
        const address = `/rfqs/${encodeURIComponent(rfq.no)}/counter-offers/${form.dataset.offer}/respond`;
        const result = await write(address, "POST", { action: response, prices: values, ...terms });
        const held = response === "revise" && result && !result.quote_no; // terms the buyer has yet to accept
        UI.actionToast({ outcome: response === "decline" ? "counter-offer declined" : "quote revision sent",
          number: rfq.no, next: { message: response === "decline" ? "Previous offer stays with the buyer" : held ? "The buyer decides on your delivery and payment terms" : "Buyer reviews the revised quote" },
          href: `#/rfqs/${encodeURIComponent(rfq.no)}` });
        if (form.isConnected && result) await refresh();
      });
    });
  },

  decline(rfq, refresh) {
    const reasons = ["We do not make this item", "We cannot meet the due date", "No capacity now", "Other"];
    PortalUI.dialog({
      title: `Can’t quote ${rfq.no}`, sub: PortalUI.itemName(rfq.lines[0]), submit: "Send",
      body: `<fieldset class="portal-radios"><legend class="sr-only">Reason</legend>${reasons.map((reason, index) =>
        `<label><input type="radio" name="why" value="${escapeHtml(reason)}"${index ? "" : " checked"}> ${escapeHtml(reason)}</label>`).join("")}</fieldset>
        <label>Note for the buyer (optional)<textarea name="note" rows="3" maxlength="300"></textarea></label>`,
      onSubmit: async (data) => {
        const why = data.get("why");
        const note = data.get("note").trim();
        if (why === "Other" && !note) throw new Error("Tell the buyer why.");
        await PortalAPI.writer()(`/rfqs/${encodeURIComponent(rfq.no)}/decline`, "POST",
          { revision: rfq.revision, reason: note ? `${why}: ${note}` : why });
        UI.toast(`${rfq.no} declined`);
        await refresh();
      },
    });
  },

  editor(host, rfq, draft, refresh, bar, message = "") {
    if (!this.editable(rfq, draft)) {
      this.receipt(host, rfq, draft, refresh, bar);
      return;
    }
    const quotes = new Map(draft?.lines.map((line) => [line.line_no, line]));
    const units = [...new Set(rfq.lines.map((line) => line.uom).filter(Boolean))];
    const many = rfq.lines.length > 1;
    const asked = /(\d+)\s*days?/i.exec(rfq.terms?.payment || "")?.[1];
    const deadline = UI.quoteDeadline(rfq.quote_cutoff_at).replace(/^Quotes due by /, "");
    bar.innerHTML = PortalUI.dbar(`Quote by <b>${escapeHtml(deadline)}</b> · ${rfq.days_left === 0 ? "closes today" : PortalUI.days(rfq.days_left) + " left"}`,
      `<button class="btn btn-primary" type="submit" form="portal-quote-form" value="submit">Submit quote</button>
       <button class="btn" type="submit" form="portal-quote-form" value="save">Save draft</button>
       <button class="btn" type="button" data-decline>Can’t quote</button>`);
    bar.querySelector("[data-decline]").onclick = () => this.decline(rfq, refresh);
    host.innerHTML = `<form class="portal-form" id="portal-quote-form" data-quote-form>
      ${message ? `<p role="status">${escapeHtml(message)}</p>` : ""}${this.review(draft)}
      <section class="card"><div class="card-head"><h2 class="card-title">Your price</h2></div>
        <div class="portal-quote-grid"><table>
          <colgroup><col><col style="width:110px"><col style="width:90px"><col style="width:140px"><col style="width:90px"><col style="width:150px"><col style="width:130px">${many ? '<col style="width:90px">' : ""}</colgroup>
          <thead><tr><th scope="col">Item</th><th scope="col" class="number">Qty${units.length === 1 ? `<small>${escapeHtml(UI.unit(units[0]))}</small>` : ""}</th>
            <th scope="col">Due date</th><th scope="col" class="number">Unit price<small>₹ excl. GST</small></th><th scope="col" class="number">GST<small>%</small></th>
            <th scope="col">Delivery date</th><th scope="col" class="number">Line total</th>${many ? '<th scope="col">No quote</th>' : ""}</tr></thead>
          <tbody>${rfq.lines.map((line) => this.line(line, quotes.get(line.line_no), !draft, units.length > 1, many, rfq.gst_rates || [])).join("")}</tbody></table></div>
        <div data-quote-total aria-live="polite"></div></section>
      <section class="card"><div class="card-head"><h2 class="card-title">Terms</h2></div>
        ${this.terms(rfq, draft, asked)}
        <div class="portal-attach"><label for="quote-file"><strong>Attach your own quotation (optional)</strong></label>
          <input id="quote-file" type="file" name="file" accept=".pdf,.xlsx,.xls">
          <div class="btn-row"><button class="btn btn-sm" type="submit" value="upload" formnovalidate>Read file</button>
            <span class="portal-muted">${formatQty(Math.floor(Number(rfq.quote_upload_limit_bytes) / 100000) / 10)} MB maximum${draft?.has_attachment ? " · A file is attached" : ""}</span></div></div></section>
      ${PortalUI.notice()}</form>`;
    this.bindEditor(host, rfq, draft, refresh, bar);
  },

  terms(rfq, draft, asked) {
    const money = (value) => (value == null ? "" : escapeHtml(PortalUI.money(value).slice(1)));
    return `<div class="portal-term-grid portal-card-pad">
      <label>Payment days<input type="number" name="payment_days" min="0" step="1" value="${escapeHtml(draft?.payment_days ?? asked ?? "")}"></label>
      <label>Freight<select name="freight_included"><option value="">Choose</option>
        <option value="yes"${draft?.freight_included === true ? " selected" : ""}>Included</option>
        <option value="no"${draft?.freight_included === false ? " selected" : ""}>Charged separately</option></select></label>
      <label>Quote valid until${this.dateInput("Valid until", "valid_until", draft?.valid_until)}</label>
      <label>Warranty (months, 0 if none)<input type="number" name="warranty_months" min="0" step="1" value="${escapeHtml(draft?.warranty_months ?? "")}"></label>
      <label data-freight-amount>Freight amount (₹)<input name="freight" inputmode="decimal" pattern="${PortalUI.moneyPattern}" value="${money(draft?.freight)}"></label>
    </div>
    <details class="portal-more"><summary>More charges and price basis</summary><div class="portal-term-grid">
      <label>Packing and forwarding (₹)<input name="packing_forwarding" inputmode="decimal" pattern="${PortalUI.moneyPattern}" value="${money(draft?.packing_forwarding)}"></label>
      <label>Insurance (₹)<input name="insurance" inputmode="decimal" pattern="${PortalUI.moneyPattern}" value="${money(draft?.insurance)}"></label>
      <label>One-off charge (₹)<input name="one_off_charge" inputmode="decimal" pattern="${PortalUI.moneyPattern}" value="${money(draft?.one_off_charge)}"></label>
      <label>One-off charge is for<input name="one_off_label" maxlength="200" value="${escapeHtml(draft?.one_off_label ?? "")}"></label>
      <label>Price basis<select name="price_basis"><option value="firm"${draft?.price_basis === "linked" ? "" : " selected"}>Firm price</option>
        <option value="linked"${draft?.price_basis === "linked" ? " selected" : ""}>Linked to a metal price</option></select></label>
      <label data-linked>Metal<input name="price_metal" maxlength="60" value="${escapeHtml(draft?.price_metal ?? "")}"></label>
      <label data-linked>Base rate (₹ per unit)<input name="price_base_rate" inputmode="decimal" pattern="${PortalUI.moneyPattern}" value="${money(draft?.price_base_rate)}"></label>
      <label data-linked>Unit of the base rate<input name="price_base_uom" maxlength="20" value="${escapeHtml(draft?.price_base_uom ?? "")}"></label>
      <label style="grid-column: 1 / -1">Notes<textarea name="remarks" rows="2" maxlength="2000">${escapeHtml(draft?.remarks ?? "")}</textarea></label>
    </div></details>`;
  },

  dateInput(label, name, value, id = name) {
    return `<input type="text" id="${escapeHtml(id)}" name="${escapeHtml(name)}" aria-label="${escapeHtml(label)}"
      data-filter-date placeholder="DD Mmm YYYY" autocomplete="off" value="${value ? escapeHtml(UI.filterDateText(value)) : ""}">`;
  },

  line(line, offer, fresh, mixedUnits, many, rates) {
    const no = escapeHtml(line.line_no);
    const label = PortalUI.itemName(line) || "Item";
    const amount = offer?.qty != null ? PortalUI.plainQty(offer.qty) : fresh ? PortalUI.plainQty(line.qty) : "";
    const rate = offer?.gst_rate == null ? "" : String(Number(offer.gst_rate));
    const delivery = offer?.delivery_on || (fresh ? line.need_by : "");
    return `<tr data-quote-line="${no}">
      <th scope="row">${escapeHtml(label)}${mixedUnits ? `<small>${escapeHtml(UI.unit(line.uom))}</small>` : ""}</th>
      <td class="number"><input name="qty-${no}" aria-label="Quantity" type="number" inputmode="decimal"
        min="${line.whole_quantity ? 1 : 0.0001}" step="${line.whole_quantity ? 1 : 0.0001}" max="${escapeHtml(line.max_quantity || line.qty)}"
        value="${escapeHtml(amount)}"></td>
      <td>${PortalUI.short(line.need_by)}</td>
      <td class="number"><input name="price-${no}" aria-label="Unit price in rupees" inputmode="decimal"
        pattern="${PortalUI.moneyPattern}" value="${offer?.unit_price == null ? "" : escapeHtml(PortalUI.money(offer.unit_price).slice(1))}">
        <input type="hidden" name="includes-${no}" value="${offer?.price_includes_gst === true ? "yes" : "no"}">
        ${offer?.price_includes_gst === true ? "<small>incl. GST</small>" : ""}</td>
      <td class="number"><select name="gst-${no}" aria-label="GST rate %"><option value="">—</option>${rates.map((value) =>
        `<option value="${escapeHtml(value)}"${Number(value) === Number(rate) && rate !== "" ? " selected" : ""}>${escapeHtml(formatQty(value))}%</option>`).join("")}</select></td>
      <td>${this.dateInput("Your delivery date", `delivery-${no}`, delivery)}</td>
      <td class="number"><output data-line-amount>—</output></td>
      ${many ? `<td><input class="portal-switch" type="checkbox" role="switch" name="skip-${no}" aria-label="Can’t supply ${escapeHtml(label)}"${offer || fresh ? "" : " checked"}></td>` : ""}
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

  /** Taxable value, GST and total under a price table: figures from the server's pricing, never added up here. */
  totals(figures) {
    return `<dl class="portal-totals"><div><dt>Taxable value</dt><dd>${PortalUI.money(figures.subtotal_with_freight)}</dd></div>
      <div><dt>GST</dt><dd>${PortalUI.money(figures.gst)}</dd></div>
      <div class="is-total"><dt>Total</dt><dd>${PortalUI.money(figures.total_with_freight)}</dd></div></dl>`;
  },

  bindEditor(host, rfq, initialDraft, refresh, bar) {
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
      if (!skip) return;
      const update = () => {
        row.classList.toggle("is-skipped", skip.checked);
        row.querySelectorAll("input:not([role=switch]):not([type=hidden]), select").forEach((input) => { input.disabled = skip.checked; });
        if (skip.checked) row.querySelector("output").textContent = "Not quoted";
      };
      skip.onchange = update;
      update();
    });
    form.elements.freight_included.onchange = updateFreight;
    form.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.isComposing && event.target.matches('input:not([type="file"], [type="checkbox"])')) {
        event.preventDefault();
        form.requestSubmit(bar.querySelector('button[value="save"]'));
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
          summary.innerHTML = figures.lines.length ? this.totals(figures) : "";
          const amounts = new Map(figures.lines.map((line) => [String(line.line_no), line.amount]));
          fields.forEach((row) => {
            row.querySelector("output").textContent = row.querySelector("[role=switch]")?.checked
              ? "Not quoted" : amounts.has(row.dataset.quoteLine) ? PortalUI.money(amounts.get(row.dataset.quoteLine)) : "—";
          });
        } catch (error) {
          if (current !== version || !form.isConnected) return;
          summary.innerHTML = `<p class="portal-hint">${escapeHtml(PortalUI.error(error))}</p>`;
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
        if (host.isConnected) this.editor(host, rfq, imported, refresh, bar, "Check the values read from the file.");
        return;
      }
      if (!offer.lines.length) throw new Error("Quote at least one item.");
      const path = () => `/quotes/${encodeURIComponent(draft.id)}`;
      const signature = JSON.stringify(offer);
      if (action === "submit") {
        const missing = offer.lines.find((line) => !line.qty || !line.unit_price || line.gst_rate === null
          || line.price_includes_gst === null || !line.delivery_on);
        if (missing) throw new Error("Complete the quantity, price, GST and delivery date for every item you can supply.");
        if (offer.payment_days === null || offer.freight_included === null || !offer.valid_until
            || (offer.freight_included === false && offer.freight === null)) {
          throw new Error("Enter payment days, freight and the date your quote is valid until.");
        }
        if (offer.warranty_months === null) throw new Error("Enter the warranty in months (0 if none).");
        const figures = await read(offer);
        const totals = `${plural(figures.lines.length, "item")} · ${PortalUI.money(figures.subtotal_with_freight)} before GST · ${PortalUI.money(figures.gst)} GST · ${PortalUI.money(figures.total_with_freight)} total.`;
        if (!await UI.confirmAction({ title: "Submit your quote?", message: totals, confirmLabel: "Submit" })) return;
      }
      if (signature !== saved || (file?.size && file !== savedFile)) {
        draft = file?.size && file !== savedFile ? await upload(false) : draft?.id
          ? await save(path(), "PUT", { revision: draft.revision, ...offer })
          : await save(create, "POST", body);
        saved = signature;
        savedFile = file?.size ? file : null;
      }
      if (action === "submit") {
        await submit(path() + "/submit", "POST", { revision: draft.revision });
        UI.toast(`Quote sent for ${rfq.no}`);
        if (host.isConnected) await refresh();
      } else if (host.isConnected) {
        if (file?.size) form.elements.file.value = "";
        PortalUI.message(form.querySelector("[data-message]"), "Draft saved.");
      }
    }, { uploadFeedback: false });
  },

  receipt(host, rfq, draft, refresh, bar) {
    const sent = draft?.status === "submitted" ? draft : null;
    const open = rfq.status === "open" && !rfq.declined;
    const canRevise = Boolean(sent) && rfq.can_revise_quote && open;
    const fresh = !sent && rfq.can_revise_quote && open && rfq.lines.length && !rfq.counter_offers?.length;
    const revise = canRevise || fresh ? `<button class="btn btn-primary" type="button" data-revise>${canRevise ? "Revise quote" : "Start a new draft"}</button>` : "";
    bar.innerHTML = revise ? PortalUI.dbar(canRevise ? `Quote sent ${escapeHtml(PortalUI.date(sent.submitted_at, true))}` : "", revise) : "";
    const names = new Map(rfq.lines.map((line) => [line.line_no, line]));
    const rows = sent?.lines?.filter((line) => names.has(line.line_no)) || [];
    const figures = sent?.figures;
    const amounts = new Map((figures?.lines || []).map((entry) => [entry.line_no, entry.amount]));
    const quote = sent ? UI.card({ title: "Your quote", sub: `Sent ${escapeHtml(PortalUI.date(sent.submitted_at))}`, cls: "portal-list-card",
      body: PortalUI.grid("Your quote", [
        { key: "item", label: "Item" }, { key: "qty", label: "Qty", numeric: true, width: 120 },
        { key: "price", label: "Unit price (excl. GST)", numeric: true, width: 190 }, { key: "gst", label: "GST", numeric: true, width: 90 },
        { key: "date", label: "Delivery date", width: 150 }, { key: "total", label: "Line total", numeric: true, width: 140 },
      ], rows.map((entry, index) => {
        const requested = names.get(entry.line_no);
        return { key: index, cells: {
          item: UI.tableText(PortalUI.itemName(requested)), qty: escapeHtml(UI.quantity(entry.qty, requested.uom)),
          price: PortalUI.exact(entry.unit_price, entry.currency || "INR"), gst: entry.gst_rate == null ? "—" : `${escapeHtml(formatQty(entry.gst_rate))}%`,
          date: PortalUI.date(entry.delivery_on), total: amounts.has(entry.line_no) ? PortalUI.exact(amounts.get(entry.line_no)) : "—",
        } };
      }), { open: false }) + (figures ? this.totals(figures) : "") })
      : UI.card({ body: UI.emptyState({ title: rfq.state === "declined" ? "You declined this request" : "No quote was sent", compact: true }) });
    const terms = sent ? UI.card({ body: `<dl class="portal-kv">
      <dt>Payment days</dt><dd>${PortalUI.text(sent.payment_days)}</dd>
      <dt>Freight</dt><dd>${sent.freight_included == null ? "—" : sent.freight_included ? "Included" : PortalUI.money(sent.freight)}</dd>
      <dt>Quote valid until</dt><dd>${PortalUI.date(sent.valid_until)}</dd>
      <dt>Warranty</dt><dd>${sent.warranty_months == null ? "—" : escapeHtml(plural(Number(sent.warranty_months), "month"))}</dd>
      ${sent.remarks ? `<dt>Notes</dt><dd>${escapeHtml(sent.remarks)}</dd>` : ""}</dl>` }) : "";
    const file = sent?.has_attachment ? '<div><button class="btn" type="button" data-portal-quote-source>View attached quotation</button></div>' + QuoteSources.panel : "";
    host.innerHTML = `${quote}${terms}${file}${rfq.counter_offers?.length ? '<div class="portal-stack" data-counter-offers></div>' : ""}`;
    bar.querySelector("[data-revise]")?.addEventListener("click", () => {
      const seed = canRevise ? { ...draft, id: null, status: "needs_review", rfq_revision: rfq.revision, has_attachment: false, issues: [], evidence: [] } : null;
      this.editor(host, rfq, seed, refresh, bar);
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
