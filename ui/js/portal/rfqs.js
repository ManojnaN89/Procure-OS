const PortalRFQs = {
  fieldLabels: {
    qty: "Quantity", unit_price: "Unit price", currency: "Currency",
    gst_rate: "GST rate", price_includes_gst: "Price includes GST", delivery_on: "Delivery date",
  },

  render(host, no) {
    if (no) return this.detail(host, no);
    host.innerHTML = PortalUI.heading("RFQs") + '<div class="portal-stack" data-rfq-list></div>';
    const list = host.querySelector("[data-rfq-list]");
    let selected = "open";
    return PortalUI.paged(list, "/rfqs", "Loading RFQs…", (items, more) => {
      list.innerHTML = `<div class="btn-row" role="group" aria-label="Show RFQs">
        <button type="button" class="btn" data-rfq-filter="open">Open</button>
        <button type="button" class="btn" data-rfq-filter="closed">Past</button>
      </div><div data-rfq-results></div>`;
      const results = list.querySelector("[data-rfq-results]");
      const buttons = [...list.querySelectorAll("[data-rfq-filter]")];
      const paint = () => {
        buttons.forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.rfqFilter === selected)));
        const rows = items.filter((rfq) => rfq.status === selected);
        const empty = selected === "open" ? "No open RFQs" : "No past RFQs";
        results.innerHTML = rows.length ? PortalUI.table(["RFQ", "Status", "Quote cutoff"], rows.map((rfq) => [
          UI.recordButton(rfq.no), PortalUI.status(rfq.status), PortalUI.date(rfq.quote_cutoff_at, true),
        ]), { keys: rows.map((rfq) => rfq.no), values: rows.map((rfq) => ({ 2: rfq.quote_cutoff_at })), open: true })
          : UI.emptyState({ title: more ? empty + " on these pages" : empty });
        if (!rows.length) return;
        const table = results.querySelector(".suite-table-scroll");
        table.dataset.portalBound = "";
        UI.bindTable(table, { onOpen: (no, opener) => {
          const rfq = rows.find((row) => row.no === no);
          PortalUI.preview(host, opener, {
            title: "Request for quotation", number: no, status: PortalUI.status(rfq.status),
            href: `#/rfqs/${encodeURIComponent(no)}`, facets: [["Quote cutoff", PortalUI.date(rfq.quote_cutoff_at, true)]],
          });
        } });
      };
      paint();
      buttons.forEach((button) => button.addEventListener("click", () => {
        selected = button.dataset.rfqFilter;
        paint();
      }));
    });
  },

  detail(host, no) {
    host.innerHTML = UI.backLink("#/rfqs", "RFQs") + '<div class="portal-stack" data-rfq-detail></div>';
    return PortalUI.load(host.querySelector("[data-rfq-detail]"), "Loading the RFQ…",
      () => PortalAPI.json(`/rfqs/${encodeURIComponent(no)}`), (rfq) => this.paintDetail(host, rfq));
  },

  paintDetail(host, rfq) {
    const detail = host.querySelector("[data-rfq-detail]");
    detail.innerHTML = UI.objectHeader({
      title: rfq.no, status: PortalUI.status(rfq.status),
      facets: [["Quote cutoff", PortalUI.date(rfq.quote_cutoff_at, true)]],
    }) + `
      ${UI.card({ title: "Delivery and Terms", body: `<dl class="portal-facts portal-fields">
        <div><dt>Deliver to</dt><dd>${PortalUI.text(rfq.delivery_place.name)}
          ${rfq.delivery_place.address ? `<br>${escapeHtml(rfq.delivery_place.address)}` : ""}</dd></div>
        <div><dt>Payment terms</dt><dd>${PortalUI.text(rfq.terms.payment)}</dd></div>
        <div><dt>Delivery terms</dt><dd>${PortalUI.text(rfq.terms.delivery)}</dd></div>
        <div><dt>Quote by</dt><dd>${PortalUI.date(rfq.terms.quote_by)}</dd></div>
      </dl>` })}
      ${UI.card({ title: "Requested Items", body: rfq.lines.length ? PortalUI.table(
        ["Line", "Item", "Quantity", "Need by"], rfq.lines.map((line) => [
          PortalUI.text(line.line_no),
          `${PortalUI.text(line.description || line.item_code)}${line.description && line.item_code ? `<div class="muted">${escapeHtml(line.item_code)}</div>` : ""}`,
          `${PortalUI.text(line.qty)} ${escapeHtml(line.uom)}`,
          PortalUI.date(line.need_by),
        ])) : UI.emptyState({ title: "No items on this RFQ", compact: true }),
      })}
      <div data-quote-host></div>`;
    this.editor(detail.querySelector("[data-quote-host]"), rfq, rfq.quote);
  },

  editor(host, rfq, draft = null, message = "", submission = null) {
    const stale = draft && draft.rfq_revision !== rfq.revision;
    const status = draft ? PortalUI.status(draft.status) : "";
    const submitted = draft?.status === "submitted";
    if (submitted || rfq.status !== "open" || stale || !rfq.lines.length) {
      const rows = submission?.lines || draft?.lines || [];
      const note = submitted
        ? `Quote ${draft.quote_id} was sent to the buyer.`
        : stale ? "This draft belongs to an earlier version of the RFQ." : "Quote entry is closed.";
      host.innerHTML = `<div class="quote-source-layout"><div class="quote-source-main">${UI.card({ title: "Your Quote", actions: status, body: `<p role="status">${escapeHtml(note)}</p>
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
      host.querySelector("[data-new-draft]")?.addEventListener("click", () => this.editor(host, rfq));
      return;
    }

    const offers = new Map(draft?.lines.map((line) => [line.line_no, line]) || []);
    host.innerHTML = UI.card({ title: "Your Quote", actions: status, body: `
      ${message ? `<p role="status">${escapeHtml(message)}</p>` : ""}
      ${this.review(draft)}
      <form class="portal-form" data-quote-form>
        ${rfq.lines.map((line) => this.line(line, offers.get(line.line_no), !draft)).join("")}
        <label>Valid until<input name="valid_until" type="date" value="${escapeHtml(draft?.valid_until)}"></label>
        <label>Remarks<textarea name="remarks" rows="3" maxlength="2000">${escapeHtml(draft?.remarks)}</textarea></label>
        <div class="btn-row">
          <button class="btn ${draft ? "" : "btn-primary"}" type="submit" value="save">Save draft</button>
          ${draft ? '<button class="btn btn-primary" type="submit" value="submit">Submit quote</button>' : ""}
        </div>
        ${draft ? "" : `<details><summary>Read a quote file</summary>
          <div class="portal-fields">
            <label>Quote file (PDF, XLSX or XLS)<input type="file" name="file" accept=".pdf,.xlsx,.xls"></label>
            <button class="btn" type="submit" value="upload" formnovalidate>Read file into a draft</button>
          </div></details>`}
        ${PortalUI.notice()}
      </form>` });

    const form = host.querySelector("[data-quote-form]");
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
    const initial = JSON.stringify(dataFrom(new FormData(form)));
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
        if (host.isConnected) this.editor(host, rfq, { ...draft, ...result, lines: draft.lines }, "", result);
        return;
      }

      let saved;
      if (action === "upload") {
        const file = form.elements.file.files[0];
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
      if (host.isConnected) this.editor(host, rfq, saved, action === "upload" ? "Draft ready. Check the values from the file." : "Draft saved.");
    });
  },

  line(line, offer, fresh) {
    const no = escapeHtml(line.line_no);
    const label = line.description || line.item_code;
    const gstIncluded = offer?.price_includes_gst;
    return `<fieldset class="portal-line" data-quote-line="${no}">
      <legend>Line ${no} · ${PortalUI.text(label)}</legend>
      <label class="portal-check"><input type="checkbox" name="include-${no}"${offer || fresh ? " checked" : ""}> Offer this line · ${escapeHtml(line.qty)} ${escapeHtml(line.uom)} requested</label>
      <div class="portal-fields">
        <label>Quantity<input name="qty-${no}" inputmode="decimal" pattern="[0-9]+([.][0-9]{1,4})?" value="${escapeHtml(offer ? offer.qty : fresh ? line.qty : "")}"></label>
        <label>Unit price (INR)<input name="price-${no}" inputmode="decimal" pattern="[0-9]+([.][0-9]{1,2})?" value="${escapeHtml(offer?.unit_price)}"></label>
        <label>GST rate (%)<input name="gst-${no}" inputmode="decimal" pattern="[0-9]+([.][0-9]{1,2})?" value="${escapeHtml(offer?.gst_rate)}"></label>
        <label>Price includes GST<select name="includes-${no}">
          <option value="">Choose</option><option value="no"${gstIncluded === false ? " selected" : ""}>No</option>
          <option value="yes"${gstIncluded === true ? " selected" : ""}>Yes</option></select></label>
        <label>Delivery date<input name="delivery-${no}" type="date" value="${escapeHtml(offer?.delivery_on)}"></label>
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
