const PortalRFQs = {
  fieldLabels: {
    qty: "Quantity", unit_price: "Unit price", currency: "Currency",
    gst_rate: "GST rate", price_includes_gst: "Price includes GST", delivery_on: "Delivery date",
  },

  render(host, no) {
    if (no) return this.detail(host, no);
    host.innerHTML = PortalUI.heading("RFQs") + '<div class="portal-stack" data-rfq-list></div>';
    const list = host.querySelector("[data-rfq-list]");
    const filters = [["open", "Open", (rfq) => rfq.status === "open"],
      ["closed", "Past", (rfq) => rfq.status === "closed"], ["all", "All"]];
    let selected = "open";
    return PortalUI.paged(list, "/rfqs", "Loading RFQs…", (items, more) =>
      PortalUI.filtered(list, "Show RFQs", filters, selected, items,
        (results, rows, filter) => this.paintList(host, results, rows, filter, more),
        (key) => { selected = key; }, { more, hook: "data-rfq-filter" }));
  },

  paintList(host, results, rows, filter, more) {
    results.dataset.rfqResults = "";
    const empty = { all: "No RFQs", open: "No open RFQs", closed: "No past RFQs" }[filter];
    results.innerHTML = rows.length ? UI.card({ cls: "portal-list-card", body:
      PortalUI.table(["Item and RFQ", "Items", "Status", "Quote cutoff"], rows.map((rfq) => [
        UI.recordButton(PortalUI.itemName(rfq.lines[0]) || rfq.no, rfq.no), escapeHtml(plural(rfq.lines.length, "item")),
        PortalUI.status(rfq.status), PortalUI.date(rfq.quote_cutoff_at, true),
      ]), { keys: rows.map((rfq) => rfq.no), values: rows.map((rfq) => ({ 3: rfq.quote_cutoff_at })), open: true }) })
      : UI.emptyState({ title: more ? empty + " on these pages" : empty });
    const table = results.querySelector(".suite-table-scroll");
    if (!table) return;
    table.dataset.portalBound = "";
    UI.bindTable(table, { onOpen: (no, opener) => this.open(host, no, opener) });
  },

  options(rfq) {
    return {
      title: "Request for quotation", number: rfq.no, status: PortalUI.status(rfq.quote?.status === "submitted" ? "submitted" : rfq.status),
      owner: rfq.status === "open" && rfq.quote?.status !== "submitted" ? "Supplier" : "",
      nextStep: rfq.quote?.status === "submitted" ? "Buyer reviews the quote" : rfq.status === "open" ? "Submit a quote" : "",
      facets: [["Quote cutoff", PortalUI.date(rfq.quote_cutoff_at, true)],
        ["Delivery place", PortalUI.text(rfq.delivery_place?.name)], ["Payment terms", PortalUI.text(rfq.terms?.payment)],
        ["Delivery terms", PortalUI.text(rfq.terms?.delivery)]],
    };
  },

  items(rfq) {
    return rfq.lines.length ? PortalUI.table(["Item", "Quantity", "Need by"], rfq.lines.map((line) => [
      `<details><summary>${PortalUI.item(line)}</summary>${UI.facts([
        ["Requested line", PortalUI.text(line.line_no)], ["Deliver to", PortalUI.text(rfq.delivery_place?.address || rfq.delivery_place?.name)],
      ])}</details>`,
      escapeHtml(PortalUI.quantity(line.qty, line.uom)), PortalUI.date(line.need_by),
    ]), { minWidth: 255 }) : UI.recordEmpty("No items on this RFQ.");
  },

  activity(rfq) {
    const events = (rfq.counter_offers || []).map((offer) => ({
      title: `Counter-offer round ${offer.round}`, date: offer.sent_at, detail: offer.status === "pending" ? "Awaiting response" : PortalUI.labels[offer.status]?.[0],
    }));
    if (rfq.quote?.status === "submitted") events.push({ title: "Quote sent to the buyer", date: rfq.quote.submitted_at });
    return events;
  },

  controls(rfq) {
    return rfq.status === "open" && rfq.lines.length && rfq.quote?.status !== "submitted"
      ? '<button type="button" class="btn btn-primary" data-focus-quote>Prepare quote</button>' : "";
  },

  markViewed(host, no) {
    return PortalAPI.json(`/rfqs/${encodeURIComponent(no)}/viewed`, { method: "POST" }).catch(() => {
      if (host.isConnected) host.querySelector("[data-view-status]").textContent = "The viewing status could not be updated.";
    });
  },

  open(host, no, opener) {
    const href = `#/rfqs/${encodeURIComponent(no)}`;
    const path = `/rfqs/${encodeURIComponent(no)}`;
    let viewed = false;
    return PortalUI.recordPreview(host, opener, { title: "Request for quotation", number: no, href }, path, (panel, rfq, refresh) => {
      UI.refreshPanel(panel, {
        id: "portal-preview", ...this.options(rfq), href, items: this.items(rfq), activity: this.activity(rfq),
        body: '<div data-view-status role="status"></div><div data-counter-offers></div><div data-quote-host></div>',
        footer: this.controls(rfq),
      });
      this.wireRecord(panel, rfq, refresh);
      if (!viewed) { viewed = true; void this.markViewed(panel, no); }
    });
  },

  detail(host, no) {
    host.innerHTML = UI.backLink("#/rfqs", "RFQs") + '<div class="portal-stack" data-rfq-detail></div>';
    const record = host.querySelector("[data-rfq-detail]");
    const path = `/rfqs/${encodeURIComponent(no)}`;
    const refresh = async () => {
      const rfq = await PortalAPI.json(path);
      if (record.isConnected) {
        this.paintDetail(record, rfq, refresh);
        PortalUI.bindTables(record);
      }
    };
    return PortalUI.load(record, "Loading the RFQ", () => PortalAPI.json(path), (rfq) => {
      this.paintDetail(record, rfq, refresh);
      void this.markViewed(record, no);
    });
  },

  paintDetail(host, rfq, refresh) {
    const activity = this.activity(rfq);
    const options = this.options(rfq);
    host.innerHTML = UI.objectHeader({ ...options, title: rfq.lines.length === 1 && rfq.lines[0].description
      ? rfq.lines[0].description : options.title, actions: this.controls(rfq) }) + `
      <div data-view-status role="status"></div><div class="portal-columns portal-rfq-columns"><div class="portal-stack">
        <div class="portal-stack" data-counter-offers></div><div data-quote-host></div>
      </div><aside class="portal-stack">${UI.card({ title: "Requested items", body: this.items(rfq) })}
        ${UI.card({ title: "Activity",
        body: activity.length ? UI.timeline(activity) : UI.recordEmpty("No quote activity recorded.") })}</aside></div>`;
    this.wireRecord(host, rfq, refresh);
  },

  wireRecord(host, rfq, refresh) {
    this.counterOffers(host.querySelector("[data-counter-offers]"), rfq, refresh);
    const editor = host.querySelector("[data-quote-host]");
    this.editor(editor, rfq, rfq.quote, "", null, refresh);
    host.querySelector("[data-focus-quote]")?.addEventListener("click", () => editor.querySelector("input, button, summary")?.focus());
    PortalUI.bindTables(host);
  },

  counterOffers(host, rfq, refresh) {
    const offers = rfq.counter_offers || [];
    const names = new Map(rfq.lines.map((line) => [String(line.line_no), line.description]));
    const words = { pending: "Awaiting your reply", accept: "Accepted", revise: "Revised quote sent",
      decline: "Declined · previous offer kept", expired: "Expired" };
    host.innerHTML = offers.slice().reverse().map((offer) => {
      const targets = Object.entries(offer.targets);
      const open = offer.status === "pending";
      return UI.card({
        title: offer.final_round ? "Best and final offer" : "Counter-offer",
        sub: `Round ${offer.round} · ${words[offer.status] || ""}`,
        body: `<p>Reply by <strong>${PortalUI.date(offer.reply_by)}</strong></p>
          ${offer.note ? `<p>${escapeHtml(offer.note)}</p>` : ""}
          ${PortalUI.table(["Item", "Target per unit before GST", "Your revised price"], targets.map(([line, amount]) => [
            escapeHtml(names.get(line) || "Item"),
            escapeHtml(PortalUI.money(amount, "INR")),
            offer.response_prices[line] ? escapeHtml(PortalUI.money(offer.response_prices[line], "INR")) : "—",
          ]))}
          ${open ? `<form class="portal-form" data-offer="${offer.id}">
            <label>Response<select name="action"><option value="accept">Accept target</option>
              <option value="revise">Send revised prices</option><option value="decline">Decline counter-offer</option></select></label>
            <fieldset data-revised hidden disabled><legend>Unit prices before GST</legend>${targets.map(([line, amount]) =>
              `<label>${escapeHtml(names.get(line) || "Item")}<input type="number" min="0.01" step="0.01"
                name="${escapeHtml(line)}" value="${escapeHtml(amount)}" required></label>`).join("")}</fieldset>
            ${UI.formActions({ primary: '<button class="btn btn-primary" type="submit">Send response</button>' })}
            ${PortalUI.notice()}</form>` : ""}`,
      });
    }).join("");
    const write = PortalAPI.writer();
    host.querySelectorAll("form[data-offer]").forEach((form) => {
      const action = form.elements.namedItem("action");
      const prices = form.querySelector("[data-revised]");
      action.onchange = () => { prices.hidden = prices.disabled = action.value !== "revise"; };
      PortalUI.bind(form, async (data) => {
        const response = data.get("action");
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

  editor(host, rfq, draft = null, message = "", submission = null, refresh) {
    const stale = draft && draft.rfq_revision !== rfq.revision;
    const status = draft ? PortalUI.status(draft.status) : "";
    const submitted = draft?.status === "submitted";
    if (submitted || rfq.status !== "open" || stale || !rfq.lines.length) {
      const rows = submission?.lines || draft?.lines || [];
      const note = submitted
        ? `Quote ${draft.quote_id} was sent to the buyer.`
        : stale ? "This draft belongs to an earlier version of the RFQ." : "Quote entry is closed.";
      host.innerHTML = `<div class="quote-source-layout"><div class="quote-source-main">${UI.card({ title: "Your quote", actions: status, body: `<p role="status">${escapeHtml(note)}</p>
        ${draft ? `<dl class="portal-facts portal-fields">
          <div><dt>Valid until</dt><dd>${PortalUI.date(draft.valid_until)}</dd></div>
          <div><dt>Remarks</dt><dd>${PortalUI.text(draft.remarks)}</dd></div>
        </dl>` : ""}
        ${rows.length ? PortalUI.table(["Line", "Quantity", submission ? "Price before GST" : "Quoted unit price", "Delivery date"], rows.map((line) => [
          PortalUI.text(line.line_no), PortalUI.text(line.qty),
          escapeHtml(PortalUI.money(line.unit_price_ex_gst ?? line.unit_price, line.currency || "INR")),
          PortalUI.date(draft?.lines.find((offered) => offered.line_no === line.line_no)?.delivery_on),
        ])) : ""}
        ${submitted ? '<button class="btn" type="button" data-portal-quote-source>Preview submitted quote</button>' : ""}
        ${stale && rfq.status === "open" ? '<button class="btn" type="button" data-new-draft>Start a draft for this version</button>' : ""}` })}
        </div>${QuoteSources.panel}</div>`;
      host.querySelector("[data-portal-quote-source]")?.addEventListener("click", (event) => {
        QuoteSources.open(host.querySelector("[data-quote-source-panel]"), [{
          title: draft.quote_id,
          path: `/rfqs/${encodeURIComponent(rfq.no)}/quotes/${encodeURIComponent(draft.quote_id)}/source`,
          submission: true,
        }], (path) => PortalAPI.response(path), event.currentTarget);
      });
      host.querySelector("[data-new-draft]")?.addEventListener("click", () => this.editor(host, rfq, null, "", null, refresh));
      return;
    }

    const offers = new Map(draft?.lines.map((line) => [line.line_no, line]) || []);
    host.innerHTML = `<form class="portal-form portal-quote-form" data-quote-form>
        ${UI.card({ title: "Your prices", actions: status, body: `<div class="portal-stack">
          ${message ? `<p class="portal-status" role="status">${escapeHtml(message)}</p>` : ""}
          ${this.review(draft)}
          <div class="portal-quote-items">${rfq.lines.map((line) => this.line(line, offers.get(line.line_no), !draft)).join("")}</div>
          ${PortalUI.dateField("Valid until", "valid_until", draft?.valid_until)}
          <label>Remarks (optional)<textarea name="remarks" rows="2" maxlength="2000">${escapeHtml(draft?.remarks)}</textarea></label>
        </div>` })}
        ${draft ? "" : UI.card({ cls: "portal-quote-upload", body: `<details><summary><i class="ti ti-file-spreadsheet" aria-hidden="true"></i> Read a quote file</summary>
          <div class="portal-upload-controls"><label>Quote file (PDF, XLSX or XLS)<input type="file" name="file" accept=".pdf,.xlsx,.xls"></label>
          <button class="btn" type="submit" value="upload" formnovalidate>Read file into a draft</button></div></details>` })}
        <div class="portal-quote-footer">${PortalUI.notice()}
        ${UI.formActions({ primary: draft ? '<button class="btn btn-primary" type="submit" value="submit">Submit quote</button>'
          : '<button class="btn btn-primary" type="submit" value="save">Save draft</button>',
          secondary: draft ? '<button class="btn" type="submit" value="save">Save draft</button>' : "" })}</div>
      </form>`;

    const form = host.querySelector("[data-quote-form]");
    if (!draft) form.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.isComposing || !event.target.matches('input:not([type="file"], [type="checkbox"])')) return;
      event.preventDefault();
      form.requestSubmit(form.querySelector('button[value="save"]'));
    });
    const fields = [...form.querySelectorAll("[data-quote-line]")];
    for (const line of fields) {
      const include = line.querySelector('input[type="checkbox"]');
      const update = () => {
        line.querySelectorAll(".portal-fields input, .portal-fields select").forEach((field) => { field.disabled = !include.checked; });
      };
      include.addEventListener("change", update);
      update();
    }
    const linesFrom = (data) => fields.flatMap((field) => {
      const lineNo = field.dataset.quoteLine;
      if (!data.has(`include-${lineNo}`)) return [];
      const read = (name) => data.get(`${name}-${lineNo}`)?.trim() || null;
      const includesGst = read("includes");
      return [{
        line_no: Number(lineNo), qty: read("qty"), unit_price: read("price"), currency: "INR",
        gst_rate: read("gst"), price_includes_gst: includesGst === null ? null : includesGst === "yes",
        delivery_on: read("delivery"),
      }];
    });
    const dataFrom = (data) => ({
      lines: linesFrom(data),
      valid_until: data.get("valid_until") || null,
      remarks: data.get("remarks")?.trim() || null,
    });
    const initial = JSON.stringify(dataFrom(PortalUI.formData(form)));
    const write = PortalAPI.writer();
    const create = `/rfqs/${encodeURIComponent(rfq.no)}/quotes`;
    const update = draft ? `/quotes/${encodeURIComponent(draft.id)}` : "";
    PortalUI.bind(form, async (data, button) => {
      const action = button?.value;
      const offer = dataFrom(data);
      const { lines, valid_until, remarks } = offer;
      if (action === "submit") {
        if (JSON.stringify(offer) !== initial) throw new Error("Save your changes before submitting.");
        if (!lines.length || lines.some((line) => !line.qty || !line.unit_price || line.gst_rate === null || line.price_includes_gst === null)) {
          throw new Error("Complete the quantity, unit price and GST for each offered line, or clear that line.");
        }
        const result = await write(update + "/submit", "POST", { revision: draft.revision });
        UI.actionToast({ number: rfq.no, outcome: "quote sent", next: { message: "Buyer reviews your quote" },
          href: `#/rfqs/${encodeURIComponent(rfq.no)}` });
        if (host.isConnected) {
          this.editor(host, rfq, { ...draft, ...result, lines: draft.lines }, "", result, refresh);
          const record = host.closest("dialog") || host.closest("[data-rfq-detail]");
          const action = record?.querySelector("[data-focus-quote]");
          if (action) action.hidden = true;
          const status = record?.querySelector(".suite-heading .pill");
          if (status) status.outerHTML = PortalUI.status("submitted");
        }
        return;
      }

      let saved;
      if (action === "upload") {
        const file = data.get("file");
        if (!file?.size) throw new Error("Choose a PDF or spreadsheet.");
        const upload = new FormData();
        upload.set("file", file);
        upload.set("rfq_revision", String(rfq.revision));
        if (valid_until) upload.set("valid_until", valid_until);
        if (remarks) upload.set("remarks", remarks);
        saved = await write(create, "POST", upload);
      } else {
        if (!lines.length) throw new Error("Select at least one line to offer.");
        saved = draft
          ? await write(update, "PUT", { revision: draft.revision, ...offer })
          : await write(create, "POST", { rfq_revision: rfq.revision, ...offer });
      }
      const uploaded = action === "upload";
      UI.actionToast({ number: rfq.no, outcome: uploaded ? "quote file read" : "quote draft saved",
        next: { message: uploaded ? "Review the values before submitting" : "Draft is ready for you to submit" },
        href: `#/rfqs/${encodeURIComponent(rfq.no)}` });
      if (host.isConnected) this.editor(host, rfq, saved,
        uploaded ? "Draft ready. Check the values from the file." : "Draft saved.", null, refresh);
    }, { uploadFeedback: false });
  },

  line(line, offer, fresh) {
    const no = escapeHtml(line.line_no);
    const label = line.description || line.item_name || "Item";
    const gstIncluded = offer?.price_includes_gst;
    return `<fieldset class="portal-line" data-quote-line="${no}">
      <legend>${PortalUI.text(label)}${line.item_code ? ` <span class="doc-no cell-muted">${PortalUI.text(line.item_code)}</span>` : ""}</legend>
      <label class="portal-check"><input type="checkbox" name="include-${no}"${offer || fresh ? " checked" : ""}> Offer this line · ${escapeHtml(PortalUI.quantity(line.qty, line.uom))} requested</label>
      <div class="portal-fields">
        <label>Quantity<input name="qty-${no}" inputmode="decimal" pattern="[0-9]+([.][0-9]{1,4})?" value="${escapeHtml(offer?.qty != null ? formatQty(offer.qty) : fresh && line.qty != null ? formatQty(line.qty) : "")}"></label>
        <label>Unit price (₹)<input name="price-${no}" inputmode="decimal" pattern="[0-9]+([.][0-9]{1,2})?" value="${escapeHtml(offer?.unit_price)}"></label>
        <label>GST rate (%)<input name="gst-${no}" inputmode="decimal" pattern="[0-9]+([.][0-9]{1,2})?" value="${escapeHtml(offer?.gst_rate)}"></label>
        <label>Price includes GST<select name="includes-${no}">
          <option value="">Choose</option><option value="no"${gstIncluded === false ? " selected" : ""}>No</option>
          <option value="yes"${gstIncluded === true ? " selected" : ""}>Yes</option></select></label>
        ${PortalUI.dateField("Delivery date", `delivery-${no}`, offer?.delivery_on)}
      </div>
    </fieldset>`;
  },

  review(draft) {
    if (!draft) return "";
    const label = (field) => escapeHtml(Object.hasOwn(this.fieldLabels, field) ? this.fieldLabels[field] : field);
    const issues = draft.issues.map((issue) => `<li>Line ${escapeHtml(issue.line_no)} · ${label(issue.field)} · ${issue.code === "missing" ? "Missing" : "Check the value"}</li>`);
    const evidence = draft.evidence.map((entry) => [
      PortalUI.text(entry.line_no), label(entry.field), PortalUI.text(entry.token),
      PortalUI.text(typeof entry.locator === "object" ? JSON.stringify(entry.locator) : entry.locator),
    ]);
    return `${issues.length ? UI.callout("warning", "Check these fields", `<ul>${issues.join("")}</ul>`) : ""}
      ${evidence.length ? `<details><summary>Values read from the file</summary>${PortalUI.table(["Line", "Field", "Value", "Source"], evidence)}</details>` : ""}`;
  },
};
