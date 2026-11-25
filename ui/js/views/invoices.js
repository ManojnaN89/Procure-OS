const InvoicesView = {
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  STATUS: { received: "Received", matched: "Matched", blocked: "Blocked", awaiting_authorisation: "Waiting for authorisation", awaiting_approval: "Waiting for approval", approved: "Approved for payment", part_paid: "Part paid", paid: "Paid", cancelled: "Cancelled" },
  BADGE: { blocked: "badge-held", approved: "badge-approved", paid: "badge-paid", cancelled: "badge-draft", received: "badge-waiting", part_paid: "badge-waiting", matched: "badge-approved", awaiting_authorisation: "badge-waiting", awaiting_approval: "badge-waiting" },
  REASON: {
    price_variance: "Price above the order price",
    qty_over_received: "Quantity more than was received",
    irn_missing: "No IRN on an e-invoice",
    gstin_mismatch: "GSTIN does not match",
    tax_not_allowed: "GST charged by a supplier who cannot",
    arithmetic_mismatch: "The invoice does not add up",
  },

  async render(container, params) {
    if (params && params.id === "new") return this.renderEntry(container);
    if (params && params.id) return this.renderDetail(container, params.id);
    return this.renderList(container);
  },

  async renderList(container) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div><h1>Invoices</h1><p>Supplier invoices, matched to the order and the goods received. Blocked ones wait for a person.</p></div>
        <div style="display:flex;gap:8px;">
          <div class="btn btn-secondary" id="uploadInvoice"><i class="ti ti-upload"></i>Upload an invoice</div>
          <div class="btn btn-primary" id="newInvoice"><i class="ti ti-plus"></i>Enter an invoice</div>
          <input type="file" id="invFile" accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp" style="display:none;">
        </div>
      </div>
      <div id="invDrafts"></div>
      <div id="claimWrap"></div>
      <div class="tabs" id="invFilter">
        <button class="tab active" data-s="">All</button>
        <button class="tab" data-s="blocked">Blocked</button>
        <button class="tab" data-act="kind" data-k="non_po">Without an order</button>
        <button class="tab" data-s="approved">Approved for payment</button>
        <button class="tab" data-s="paid">Paid</button>
      </div>
      <div class="table-wrap" id="tableWrap"><div class="empty-state">Loading…</div></div>`;
    document.getElementById("newInvoice").addEventListener("click", () => { window.location.hash = "#/invoices/new"; });
    this.wireDrafts(container);
    this.paintClaims();
    const load = async (status, kind) => {
      const wrap = document.getElementById("tableWrap");
      try {
        const q = [status ? `status=${encodeURIComponent(status)}` : "", kind ? `kind=${encodeURIComponent(kind)}` : ""].filter(Boolean).join("&");
        const rows = await API.getJSON(`/api/invoices${q ? `?${q}` : ""}`);
        if (!wrap) return;
        wrap.innerHTML = rows.length
          ? `<table class="data-table"><thead><tr><th>INVOICE</th><th>SUPPLIER</th><th>SUPPLIER'S NUMBER</th><th>DATE</th><th>AMOUNT</th><th>STATUS</th></tr></thead><tbody>
              ${rows.map((r) => `<tr data-id="${this.esc(r.id)}">
                <td class="cell-muted">${this.esc(r.id)}${r.type !== "invoice" ? ` <span class="badge badge-draft">${this.esc(r.type.replace("_", " "))}</span>` : ""}${r.kind === "non_po" ? ` <span class="badge badge-waiting">without an order</span>` : ""}</td>
                <td>${this.esc(r.supplier)}${r.category ? `<div class="cell-muted" style="font-size:11px;">${this.esc(r.category)}</div>` : ""}</td><td>${this.esc(r.number)}</td><td class="cell-muted">${formatDate(r.date)}</td><td>${formatCurrency(r.total)}</td>
                <td><span class="badge ${this.BADGE[r.status] || ""}">${this.esc(this.STATUS[r.status] || r.status)}</span>${r.reason ? `<div class="cell-muted" style="font-size:11px;margin-top:3px;max-width:340px;">${this.esc(r.reason)}</div>` : ""}${r.next_action ? `<div class="next-action" style="font-size:11.5px;margin-top:3px;max-width:340px;"><strong>Next:</strong> ${this.esc(r.next_action)}</div>` : ""}</td></tr>`).join("")}
            </tbody></table>`
          : `<div class="empty-next"><strong>No invoices${status || kind ? " here" : " yet"}.</strong>${status || kind ? "" : "<br>Next: enter the supplier's invoice for goods that have arrived, or upload the document."}</div>`;
        wrap.querySelectorAll("tr[data-id]").forEach((tr) => tr.addEventListener("click", () => { window.location.hash = `#/invoices/${tr.dataset.id}`; }));
      } catch {
        if (wrap) wrap.innerHTML = `<div class="empty-state">Couldn't load invoices.</div>`;
      }
    };
    document.querySelectorAll("#invFilter [data-s], #invFilter [data-k]").forEach((b) => b.addEventListener("click", () => {
      document.querySelectorAll("#invFilter .tab").forEach((x) => x.classList.toggle("active", x === b));
      load(b.dataset.s || "", b.dataset.k || "");
    }));
    load("");
  },

  // Invoices read from documents (upload, or mail to the invoice mailbox): a person checks each draft, then confirms it.
  async wireDrafts(container) {
    const box = document.getElementById("invDrafts");
    const file = document.getElementById("invFile");
    const upload = document.getElementById("uploadInvoice");
    if (!box || !file || !upload) return;
    upload.addEventListener("click", () => file.click());
    file.addEventListener("change", async () => {
      if (!file.files.length) return;
      const form = new FormData();
      form.append("file", file.files[0]);
      upload.textContent = "Reading…";
      const res = await Auth.fetch("/api/invoice-drafts/upload", { method: "POST", body: form });
      file.value = "";
      upload.innerHTML = `<i class="ti ti-upload"></i>Upload an invoice`;
      if (res.ok) return this.paintDrafts(box);
      let msg = "The invoice could not be read.";
      try { msg = (await res.json()).detail || msg; } catch {}
      box.insertAdjacentHTML("afterbegin", `<div class="panel" style="margin-bottom:10px;color:var(--warning-text);font-size:12.5px;">${this.esc(msg)}</div>`);
    });
    this.paintDrafts(box);
  },

  async paintDrafts(box) {
    let drafts = [];
    try { drafts = await API.getJSON("/api/invoice-drafts"); } catch { box.innerHTML = ""; return; }
    if (!drafts.length) { box.innerHTML = ""; return; }
    const WAY = { qr: "Read from its QR code", model: "Read by the assistant and checked against the page", none: "Not read" };
    box.innerHTML = `<div class="panel" style="margin-bottom:14px;"><div class="panel-title">Invoices read from documents (${drafts.length})</div>
      ${drafts.map((d) => `<div class="draft-row" data-id="${this.esc(d.id)}" style="border-top:1px solid var(--border);padding:8px 0;font-size:12.5px;">
        <div><strong>${this.esc(d.supplier || "Unknown sender")}</strong> · ${this.esc(d.number || d.filename || "")} ${d.date ? "· " + formatDate(d.date) : ""} ${d.total ? "· " + formatCurrency(d.total) : ""}
          <span class="cell-muted"> · ${this.esc(WAY[d.path] || "")} · ${this.esc(d.source)}${d.kind === "non_po" ? " · without an order" : ""}${d.received_on ? ` · received ${formatDate(d.received_on)}` : ""}${d.sender_verdict ? ` · sender ${this.esc(d.sender_verdict)}` : ""}</span></div>
        ${d.problems.map((p) => `<div style="color:var(--warning-text);">${this.esc(p)}</div>`).join("")}
        ${d.assumptions.map((p) => `<div class="cell-muted">Assumed: ${this.esc(p)}</div>`).join("")}
        <div style="margin-top:6px;display:flex;gap:8px;">
          ${d.number && !d.problems.length ? `<div class="btn btn-primary btn-sm" data-act="confirm">Check and enter</div>` : ""}
          <div class="btn btn-secondary btn-sm" data-act="dismiss">Dismiss</div></div>
        <div class="draft-note" style="color:var(--warning-text);margin-top:4px;"></div></div>`).join("")}</div>`;
    box.querySelectorAll(".draft-row").forEach((row) => {
      const note = row.querySelector(".draft-note");
      row.querySelectorAll("[data-act]").forEach((b) => b.addEventListener("click", async () => {
        const res = await API.postJSON(`/api/invoice-drafts/${row.dataset.id}/${b.dataset.act}`, {});
        if (res.ok && b.dataset.act === "confirm" && res.data.invoice) { window.location.hash = `#/invoices/${res.data.invoice}`; return; }
        if (res.ok) return this.paintDrafts(box);
        note.textContent = res.data.detail || "That did not work.";
      }));
    });
  },

  // Recovery claims raised by counted returns with no replacement (block 9): read only for AP.
  async paintClaims() {
    const box = document.getElementById("claimWrap");
    if (!box) return;
    let claims;
    try { claims = await API.getJSON("/api/recovery-claims"); } catch { box.innerHTML = ""; return; }
    if (!claims.length) { box.innerHTML = ""; return; }
    box.innerHTML = `<div class="panel" style="margin-bottom:14px;"><div class="panel-title">Recovery claims (${claims.length})</div>
      <table class="data-table"><thead><tr><th>CLAIM</th><th>SUPPLIER</th><th>ORDER</th><th>QTY</th><th>TAXABLE</th><th>TAX</th><th>TOTAL</th><th>INVOICES</th><th>STATUS</th></tr></thead><tbody>
        ${claims.map((c) => `<tr><td class="cell-muted">${this.esc(c.no)}<div style="font-size:11px;">${this.esc(c.return_no)}</div></td><td>${this.esc(c.supplier)}</td><td><a href="#/purchase-orders/${this.esc(c.po_no)}" style="color:var(--accent-tint);">${this.esc(c.po_no)}</a></td><td>${this.esc(c.qty)}</td><td>${formatCurrency(c.taxable)}</td><td>${formatCurrency(Number(c.cgst) + Number(c.sgst) + Number(c.igst))}</td><td>${formatCurrency(c.total)}</td><td class="cell-muted" style="font-size:11px;">${this.esc((c.invoices || []).join(", "))}</td><td>${this.esc(c.status)}${c.debit_note_no ? ` <span class="cell-muted">${this.esc(c.debit_note_no)}</span>` : ""}</td></tr>`).join("")}
      </tbody></table></div>`;
  },

  async renderEntry(container) {
    container.innerHTML = `
      <div class="page-header"><a href="#/invoices" style="color:var(--text-muted);font-size:12px;text-decoration:none;">← Invoices</a><h1 style="margin-top:6px;">Enter an invoice</h1>
      <p>Choose the supplier, then type what the supplier's invoice says. The platform matches it straight away.</p></div>
      <div class="panel" style="margin-bottom:12px;"><label>Is there a purchase order? <select id="invKind" style="padding:5px;margin-left:6px;"><option value="po">Yes</option><option value="non_po">No, a bill without an order</option></select></label></div>
      <div class="panel" id="entryBox">Loading…</div>`;
    document.getElementById("invKind").addEventListener("change", (e) => {
      if (e.target.value === "non_po") return this.renderBillEntry(container);
      return this.renderOrderEntry(container);
    });
    return this.renderOrderEntry(container);
  },

  async renderOrderEntry(container) {
    const box = document.getElementById("entryBox");
    if (!box) return;
    let ready = [];
    try { ready = await API.getJSON("/api/invoicing/ready"); } catch { box.textContent = "Couldn't load the goods that can be invoiced."; return; }
    const suppliers = [...new Map(ready.map((r) => [r.supplier_code, r.supplier])).entries()];
    box.innerHTML = suppliers.length ? `
      <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:10px;">
        <select id="invSupplier" style="padding:6px;">${suppliers.map(([c, n]) => `<option value="${this.esc(c)}">${this.esc(n)}</option>`).join("")}</select>
        <select id="invType" style="padding:6px;"><option value="invoice">Invoice</option><option value="credit_note">Credit note</option></select>
        <input id="invNo" placeholder="Supplier's invoice number" style="padding:6px;">
        <input id="invDate" type="date" style="padding:6px;">
        <input id="invRef" placeholder="Credit note for invoice (our number)" style="padding:6px;display:none;">
      </div>
      <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:10px;">
        <input id="invSG" placeholder="Supplier GSTIN" style="padding:6px;"><input id="invBG" placeholder="Our GSTIN" style="padding:6px;">
        <input id="invIrn" placeholder="IRN (e-invoice)" style="padding:6px;width:260px;"><input id="invEway" placeholder="E-way bill" style="padding:6px;">
      </div>
      <div id="invLines"></div>
      <div class="btn btn-primary btn-sm" id="invSave" style="margin-top:10px;display:inline-block;">Enter and match</div>
      <div id="invNote" style="font-size:12.5px;margin-top:8px;color:var(--warning-text);"></div>` : `<div class="empty-state">Nothing has been received that is waiting for an invoice.</div>`;
    if (!suppliers.length) return;
    const paint = () => {
      const code = document.getElementById("invSupplier").value;
      const mine = ready.filter((r) => r.supplier_code === code);
      document.getElementById("invSG").value = (mine[0] || {}).supplier_gstin || "";
      document.getElementById("invBG").value = (mine[0] || {}).buyer_gstin || "";
      document.getElementById("invLines").innerHTML = `<table class="data-table"><thead><tr><th>ORDER</th><th>ITEM</th><th>CAN BE INVOICED</th><th>QTY ON THE INVOICE</th><th>PRICE ON THE INVOICE</th></tr></thead><tbody>
        ${mine.map((r) => `<tr data-po="${this.esc(r.po_no)}" data-line="${this.esc(r.line_no)}" data-rate="${this.esc(r.gst_rate)}"><td>${this.esc(r.po_no)}</td><td>${this.esc(r.name)}</td><td>${this.esc(r.available)} <span class="cell-muted">${this.esc(r.uom)}</span></td>
          <td><input class="il-qty" type="number" min="0" step="any" style="width:90px;padding:5px;"></td><td><input class="il-price" type="number" min="0" step="any" value="${this.esc(r.unit_price)}" style="width:110px;padding:5px;"></td></tr>`).join("")}</tbody></table>`;
    };
    document.getElementById("invSupplier").addEventListener("change", paint);
    document.getElementById("invType").addEventListener("change", (e) => { document.getElementById("invRef").style.display = e.target.value === "invoice" ? "none" : "inline-block"; });
    paint();
    document.getElementById("invSave").addEventListener("click", async () => {
      const note = document.getElementById("invNote");
      const lines = [...document.querySelectorAll("#invLines tr[data-po]")].map((tr) => ({
        po_no: tr.dataset.po, po_line_no: Number(tr.dataset.line), gst_rate: tr.dataset.rate,
        qty: tr.querySelector(".il-qty").value, unit_price: tr.querySelector(".il-price").value,
      })).filter((l) => l.qty !== "" && Number(l.qty) > 0);
      if (!lines.length) { note.textContent = "Enter the quantity on at least one line."; return; }
      const res = await API.postJSON("/api/invoices", {
        supplier_code: document.getElementById("invSupplier").value, type: document.getElementById("invType").value,
        number: document.getElementById("invNo").value, date: document.getElementById("invDate").value,
        supplier_gstin: document.getElementById("invSG").value, buyer_gstin: document.getElementById("invBG").value,
        irn: document.getElementById("invIrn").value, eway_bill_no: document.getElementById("invEway").value,
        ref_invoice_no: document.getElementById("invRef").value, lines,
      });
      if (res.ok) { window.location.hash = `#/invoices/${res.data.invoice}`; return; }
      note.textContent = res.data.detail || "The invoice was not entered.";
    });
  },

  async uploadEvidence(file) {
    const form = new FormData();
    form.append("file", file);
    const res = await Auth.fetch("/api/files?doc_type=invoice_evidence", { method: "POST", body: form });
    if (!res.ok) throw new Error("The document could not be uploaded.");
    return (await res.json()).id;
  },

  // A bill without a purchase order: the category with its limit, the cost centre and GL, the lines, and the evidence.
  async renderBillEntry(container) {
    const box = document.getElementById("entryBox");
    if (!box) return;
    let vendors = [];
    try { vendors = (await API.getJSON("/api/vendors?status=active")).map((v) => [v.code || v.id, v.name]); } catch { box.textContent = "Couldn't load the suppliers."; return; }
    box.innerHTML = `
      <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:10px;">
        <select id="blSupplier" style="padding:6px;">${vendors.map(([c, n]) => `<option value="${this.esc(c)}">${this.esc(n)}</option>`).join("")}</select>
        <input id="blNo" placeholder="Supplier's bill number" style="padding:6px;">
        <input id="blDate" type="date" style="padding:6px;">
        <select id="blCategory" style="padding:6px;"></select>
      </div>
      <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:10px;">
        <input id="blCC" placeholder="Cost centre (e.g. CC-ADM)" style="padding:6px;">
        <input id="blGL" placeholder="GL account" style="padding:6px;">
        <span id="blLimit" class="cell-muted" style="font-size:12px;align-self:center;"></span>
      </div>
      <div id="blLines"></div>
      <div class="btn btn-sm" id="blAdd" style="margin-top:8px;display:inline-block;">Add a line</div>
      <div style="display:flex;gap:12px;flex-wrap:wrap;margin-top:10px;">
        <label style="font-size:12.5px;">Bill copy (needed) <input id="blCopy" type="file" accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp"></label>
        <label style="font-size:12.5px;">Supporting document (when the rule names one) <input id="blSupport" type="file"></label>
      </div>
      <div class="btn btn-primary btn-sm" id="blSave" style="margin-top:10px;display:inline-block;">Enter the bill</div>
      <div id="blNote" style="font-size:12.5px;margin-top:8px;color:var(--warning-text);"></div>`;
    const line = () => `<tr><td><input class="bl-desc" placeholder="What was supplied" style="width:260px;padding:5px;"></td><td><input class="bl-qty" type="number" min="0" step="any" value="1" style="width:80px;padding:5px;"></td><td><input class="bl-price" type="number" min="0" step="any" style="width:110px;padding:5px;"></td><td><input class="bl-rate" type="number" min="0" step="any" value="18" style="width:70px;padding:5px;"></td></tr>`;
    document.getElementById("blLines").innerHTML = `<table class="data-table"><thead><tr><th>DESCRIPTION</th><th>QTY</th><th>UNIT PRICE</th><th>GST %</th></tr></thead><tbody>${line()}</tbody></table>`;
    document.getElementById("blAdd").addEventListener("click", () => document.querySelector("#blLines tbody").insertAdjacentHTML("beforeend", line()));
    const paintOptions = async () => {
      const supplier = document.getElementById("blSupplier").value;
      let options = [];
      try { options = await API.getJSON(`/api/invoices/non-po/options?supplier=${encodeURIComponent(supplier)}`); } catch { options = []; }
      const cat = document.getElementById("blCategory");
      cat.innerHTML = options.length ? options.map((o) => `<option value="${this.esc(o.category)}" data-max="${this.esc(o.max_value)}" data-gl="${this.esc(o.gl_code || "")}" data-cc="${this.esc(o.cost_centre_code || "")}" data-doc="${this.esc(o.supporting_doc || "")}">${this.esc(o.name)}</option>`).join("") : `<option value="">No category may be billed without an order</option>`;
      const paint = () => {
        const sel = cat.options[cat.selectedIndex];
        document.getElementById("blGL").value = sel ? sel.dataset.gl || "" : "";
        if (sel && sel.dataset.cc && !document.getElementById("blCC").value) document.getElementById("blCC").value = sel.dataset.cc;
        document.getElementById("blLimit").textContent = sel && sel.dataset.max ? `Up to ${formatCurrency(sel.dataset.max)}` : "";
      };
      cat.onchange = paint;
      paint();
    };
    document.getElementById("blSupplier").addEventListener("change", paintOptions);
    await paintOptions();
    const save = async (reason) => {
      const note = document.getElementById("blNote");
      note.textContent = "";
      const copy = document.getElementById("blCopy").files[0];
      const support = document.getElementById("blSupport").files[0];
      if (!copy) { note.textContent = "Attach the bill copy."; return; }
      let documents = [];
      try {
        documents.push({ id: await this.uploadEvidence(copy), kind: "copy" });
        if (support) documents.push({ id: await this.uploadEvidence(support), kind: "supporting" });
      } catch (e) { note.textContent = e.message; return; }
      const lines = [...document.querySelectorAll("#blLines tbody tr")].map((tr) => ({
        description: tr.querySelector(".bl-desc").value, qty: tr.querySelector(".bl-qty").value,
        unit_price: tr.querySelector(".bl-price").value, gst_rate: tr.querySelector(".bl-rate").value,
      })).filter((l) => l.description && Number(l.qty) > 0 && l.unit_price !== "");
      if (!lines.length) { note.textContent = "Enter at least one line."; return; }
      const res = await API.postJSON("/api/invoices", {
        supplier_code: document.getElementById("blSupplier").value, kind: "non_po",
        category_code: document.getElementById("blCategory").value, cost_centre_code: document.getElementById("blCC").value,
        gl_code: document.getElementById("blGL").value || null, number: document.getElementById("blNo").value,
        date: document.getElementById("blDate").value, documents, not_duplicate_reason: reason || null, lines,
      });
      if (res.ok) { window.location.hash = `#/invoices/${res.data.invoice}`; return; }
      note.innerHTML = `${this.esc(res.data.detail || "The bill was not entered.")}`;
      if ((res.data.detail || "").includes("may be the same bill")) {
        note.insertAdjacentHTML("beforeend", `<div style="margin-top:6px;display:flex;gap:6px;"><input id="blDupReason" placeholder="Why is it not a duplicate?" style="padding:5px;width:280px;"><div class="btn btn-sm" id="blDupOk">Enter with this reason</div></div>`);
        document.getElementById("blDupOk").addEventListener("click", () => save(document.getElementById("blDupReason").value));
      }
    };
    document.getElementById("blSave").addEventListener("click", () => save(null));
  },

  async renderDetail(container, id) {
    container.innerHTML = `<div class="page-header"><h1>${this.esc(id)}</h1></div><div class="panel">Loading…</div>`;
    try {
      const i = await API.getJSON(`/api/invoices/${encodeURIComponent(id)}`);
      const problems = i.match.filter((m) => m.result === "blocked" || m.reason);
      container.innerHTML = `
        <div class="page-header">${UI.backLink("#/invoices", "Invoices")}
          <h1>${this.esc(i.id)} · ${this.esc(i.supplier)}</h1>
          <p><span class="badge ${this.BADGE[i.status] || ""}">${this.esc(this.STATUS[i.status] || i.status)}</span> · ${formatCurrency(i.total)} · supplier's number ${this.esc(i.number)} · ${formatDate(i.date)}${i.type !== "invoice" ? ` · ${this.esc(i.type.replace("_", " "))}${i.ref_invoice_no ? ` for ${this.esc(i.ref_invoice_no)}` : ""}` : ""}${i.kind === "non_po" ? ` · without an order${i.category_name ? ` (${this.esc(i.category_name)} on ${this.esc(i.cost_centre || "")})` : ""}` : ""}</p></div>
        ${FlowStrip.forInvoice(i)}
        <div class="doc-layout">
        <div class="doc-main">
        ${i.reason ? UI.callout(i.status === "blocked" ? "warning" : "info", i.status === "cancelled" && i.duplicate_of ? `Copy of ${i.duplicate_of}` : "Why it is blocked", `<p>${this.esc(i.reason)}</p>${i.status === "blocked" && i.can_act ? "<p>Fix it with the supplier (a credit note or a corrected invoice), match it again, or ask another person to release it. The buttons below do each of these.</p>" : ""}`) : ""}
        ${i.pending_release ? UI.callout("info", "Waiting for approval", `<p>${this.esc(i.pending_release.summary)}. An approver decides it under Admin → Approvals.</p>`) : ""}
        ${i.status === "awaiting_authorisation" ? UI.callout("info", "Waiting for the cost centre's authoriser", `<p>${this.esc(i.authoriser_name || i.authoriser || "The authoriser")} confirms the supply was received and belongs to ${this.esc(i.cost_centre_name || i.cost_centre)}.</p>`) : ""}
        ${i.status === "awaiting_approval" ? UI.callout("info", "Waiting for approval", `<p>${i.steps.length ? `Step ${i.steps.filter((s) => s.status === "approved").length + 1} of ${i.steps.length}: ${this.esc((i.steps.find((s) => s.status === "pending") || {}).name || "an approver")}` : "An approver"}</p>`) : ""}
        ${i.can_authorise || i.can_approve ? `<div class="panel"><div class="panel-title">Your decision</div>
          <div class="btn-row">
            ${i.can_authorise ? `<div class="btn btn-primary" id="invAuthorise"><i class="ti ti-check"></i>Authorise</div>` : ""}
            ${i.can_approve ? `<div class="btn btn-primary" id="invApprove"><i class="ti ti-check"></i>Approve</div>` : ""}
            <div class="btn btn-danger" id="invReject"><i class="ti ti-x"></i>Reject</div></div>
          <div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap;"><input id="invDecisionNote" placeholder="Note" style="padding:6px;width:220px;">
            <input id="invBudgetReason" placeholder="Over-budget reason, when asked" style="padding:6px;width:280px;"></div>
          <div id="invDecisionNoteText" style="font-size:12.5px;color:var(--warning-text);margin-top:6px;"></div></div>` : ""}
        <div class="table-wrap" style="margin-bottom:12px;"><table class="data-table"><thead><tr><th>ORDER LINE</th><th>ITEM</th><th>QTY</th><th>PRICE</th><th>TAXABLE</th><th>GST</th><th>MATCH</th></tr></thead><tbody>
          ${i.lines.map((l) => { const m = i.match.find((x) => x.line_no === l.line_no) || {};
            const g = m.gst;
            const gstCell = g ? `${this.esc(g.order_rate)}% order / ${this.esc(g.invoice_rate)}% invoice${(g.expected.cgst !== g.charged.cgst || g.expected.sgst !== g.charged.sgst || g.expected.igst !== g.charged.igst) ? `<div class="cell-muted" style="font-size:11px;">CGST ${formatCurrency(g.expected.cgst)} / ${formatCurrency(g.charged.cgst)}, SGST ${formatCurrency(g.expected.sgst)} / ${formatCurrency(g.charged.sgst)}, IGST ${formatCurrency(g.expected.igst)} / ${formatCurrency(g.charged.igst)} (expected / charged)</div>` : ""}` : "";
            return `<tr><td>${this.esc(l.po_no)} / ${this.esc(l.po_line_no)}</td><td>${this.esc(l.name)}</td><td>${this.esc(l.qty)} <span class="cell-muted">${this.esc(l.uom)}</span></td><td>${formatCurrency(l.unit_price)}</td><td>${formatCurrency(l.taxable)}</td><td>${gstCell}</td>
              <td>${m.result ? `<span class="badge ${m.result === "blocked" ? "badge-held" : "badge-approved"}">${this.esc(m.result.replace("_", " "))}</span>${(m.reasons && m.reasons.length ? m.reasons : (m.reason ? [m.reason] : [])).map((r) => `<div class="cell-muted" style="font-size:11px;">${this.esc(this.REASON[r] || r)}</div>`).join("")}${m.variance_value && m.variance_value !== "0.00" ? `<div class="cell-muted" style="font-size:11px;">Variance ${formatCurrency(m.variance_value)}</div>` : ""}` : ""}</td></tr>`; }).join("")}
        </tbody></table>
          <div class="table-foot">${UI.totals([["Taxable", i.taxable], ["CGST", i.cgst], ["SGST", i.sgst], ["IGST", i.igst], ["Total", i.total]])}</div></div>
        ${(() => { const t = (i.match.find((m) => m.tolerance) || {}).tolerance; return t ? `<div class="cell-muted" style="font-size:12px;margin-bottom:6px;">Judged under tolerance version ${this.esc(t.version)} (from ${formatDate(t.effective_from)}) and match rules ${this.esc(i.match_rules || 2)}</div>` : ""; })()}
        ${problems.filter((m) => m.line_no === null && m.detail).map((m) => `<div class="cell-muted" style="font-size:12px;margin-bottom:6px;">${this.esc(m.detail)}</div>`).join("")}
        ${i.status === "blocked" && i.release && !i.release.allowed ? UI.callout("info", "Not released by a person", `<p>${this.esc(i.release.why_not || "")}</p>`) : ""}
        ${i.can_act ? `<div class="panel"><div class="panel-title">What you can do</div><div class="btn-row">
            <div class="btn btn-primary" id="invExplain"><i class="ti ti-search"></i>Explain why and what to do</div>
            <div class="btn" id="invRematch"><i class="ti ti-refresh"></i>Match again</div>
            ${i.release && i.release.allowed ? `<div class="btn" id="invRelease"><i class="ti ti-lock-open"></i>${i.release.kind === "price" ? "Accept the price and pay" : "Ask to pay it anyway"}</div>` : ""}
            <div class="btn btn-danger" id="invCancel"><i class="ti ti-x"></i>Cancel (a corrected invoice is coming)</div></div>
          ${i.release && i.release.allowed && i.release.kind === "price" ? `<div class="cell-muted" style="font-size:12px;margin-top:6px;">The variance is ${formatCurrency(i.release.variance)}, decided by ${this.esc(i.release.approver_name || "the price rule's person")} (${this.esc(i.release.role || "price variance rule")}, rule VAR-01).</div>` : ""}
          <div id="invWhy" class="form-grid" style="display:none;margin-top:12px;grid-template-columns:minmax(200px,1fr) auto;"><label>Why? (needed)<input id="invReason" placeholder="For example: the supplier's price rose and the stock is needed"></label> <div class="btn btn-primary" id="invWhyOk">Send</div></div></div>` : ""}
        <div id="invAdvice"></div>
        <div id="invNote" style="font-size:12.5px;color:var(--warning-text);margin-top:8px;"></div>
        </div>
        <div class="doc-side">
        <div class="panel">
          <div class="panel-title">Invoice details</div>
          ${UI.facts([
            ["Supplier's number", this.esc(i.number)],
            ["Invoice date", formatDate(i.date)],
            ["Due", i.due_date ? formatDate(i.due_date) : ""],
            ["Supplier GSTIN", this.esc(i.supplier_gstin || "none")],
            ["Our GSTIN", this.esc(i.buyer_gstin || "none")],
            ["IRN", i.irn ? `<span class="mono" title="${this.esc(i.irn)}">${this.esc(i.irn.slice(0, 16))}…</span>` : ""],
            ...(i.kind === "non_po" ? [["Category", this.esc(i.category_name || i.category || "")], ["Cost centre", this.esc(i.cost_centre_name || i.cost_centre || "")], ["GL account", this.esc(i.gl_code || "")], ["Authoriser", this.esc(i.authoriser_name || i.authoriser || "")], ["Approved by", this.esc(i.approved_by || "")]] : []),
          ])}
        </div>
        ${i.steps && i.steps.length ? `<div class="panel" style="margin-top:10px;"><div class="panel-title">Approval steps</div>
          ${i.steps.map((s) => `<div style="font-size:12.5px;padding:4px 0;border-top:1px solid var(--border);"><strong>${this.esc(s.name)}</strong> <span class="cell-muted">${this.esc(s.role)}</span> · ${this.esc(s.status)}${s.comment ? ` · ${this.esc(s.comment)}` : ""}</div>`).join("")}</div>` : ""}
        ${i.budget && i.budget.length ? `<div class="panel" style="margin-top:10px;"><div class="panel-title">Budget</div>
          ${i.budget.map((b) => `<div style="font-size:12px;padding:3px 0;">${this.esc(b.gl_code)} · ${this.esc(b.holder)}: ${this.esc(b.status)}${b.used_pct ? ` (${this.esc(b.used_pct)}% used)` : ""}${b.over_by && b.over_by !== "0.00" ? `, over by ${formatCurrency(b.over_by)}` : ""}</div>`).join("")}</div>` : ""}
        ${i.documents && i.documents.length ? `<div class="panel" style="margin-top:10px;"><div class="panel-title">Evidence</div>
          ${i.documents.map((d) => `<div style="font-size:12px;padding:3px 0;"><a href="/api/files/${d.document_id}" target="_blank">${this.esc(d.filename)}</a> <span class="cell-muted">${this.esc(d.kind)}</span></div>`).join("")}</div>` : ""}
        </div>
        </div>`;
      const note = document.getElementById("invNote");
      const FIX = { credit_note: "Ask the supplier for a credit note", corrected_invoice: "Ask the supplier for a corrected invoice", wait_for_receipt: "Wait for the goods; the invoice is matched again when they are accepted", wait_for_confirmation: "Wait for the requester to confirm the service; the invoice is matched again by itself", request_release: "Ask for a release" };
      const showAdvice = (d) => {
        if (!d) return;
        document.getElementById("invAdvice").innerHTML = `<div class="panel" style="margin-top:12px;font-size:12.5px;">
          <div class="panel-title">What to do</div>
          <p style="margin:0 0 8px;">${this.esc(d.explanation)}</p>
          <p style="margin:0 0 8px;"><strong>${this.esc(FIX[d.fix] || d.fix)}.</strong> Only a person can release the block; this is advice.</p>
          <div class="cell-muted" style="font-size:11.5px;margin-bottom:4px;">The query to the supplier (edit it, then send it from here):</div>
          <input id="invQSubject" value="${this.esc((d.vendor_email || {}).subject || "")}" style="padding:6px;width:100%;margin-bottom:6px;">
          <textarea id="invQBody" rows="6" style="padding:6px;width:100%;">${this.esc((d.vendor_email || {}).body || d.vendor_body || "")}</textarea>
          <div class="btn btn-primary btn-sm" id="invQuery" style="margin-top:6px;">Send the query to the supplier</div></div>`;
        document.getElementById("invQuery").addEventListener("click", async () => {
          const res = await API.postJSON(`/api/invoices/${encodeURIComponent(id)}/query`, {
            subject: document.getElementById("invQSubject").value, body: document.getElementById("invQBody").value,
          });
          if (res.ok) { note.textContent = `Sent to ${res.data.to}.`; } else { note.textContent = res.data.detail || "That did not work."; }
        });
      };
      if (i.status === "blocked") API.getJSON(`/api/invoices/${encodeURIComponent(id)}/diagnosis`).then((r) => showAdvice(r.diagnosis)).catch(() => {});
      const post = async (verb, body) => {
        const res = await API.postJSON(`/api/invoices/${encodeURIComponent(id)}/${verb}`, body || {});
        if (res.ok) return this.renderDetail(container, id);
        note.textContent = res.data.detail || "That did not work.";
      };
      let verb = null;
      const ask = (v) => { verb = v; document.getElementById("invWhy").style.display = "block"; document.getElementById("invReason").focus(); };
      const on = (eid, fn) => { const el = document.getElementById(eid); if (el) el.addEventListener("click", fn); };
      on("invExplain", async () => {
        note.textContent = "Looking into it…";
        const res = await API.postJSON(`/api/invoices/${encodeURIComponent(id)}/explain`, {});
        note.textContent = res.ok ? "" : (res.data.detail || "That did not work.");
        if (res.ok) showAdvice(res.data);
      });
      on("invRematch", () => post("rematch"));
      on("invRelease", () => ask("release"));
      on("invCancel", () => ask("cancel"));
      on("invWhyOk", () => post(verb, { reason: document.getElementById("invReason").value }));
      const decision = (verbName) => {
        const note = document.getElementById("invDecisionNote").value;
        const reason = document.getElementById("invBudgetReason").value;
        return post(verbName, { note, over_budget_reason: reason });
      };
      on("invAuthorise", () => decision("authorise"));
      on("invApprove", () => decision("approve"));
      on("invReject", () => {
        const reason = document.getElementById("invDecisionNote").value;
        if (!reason) { document.getElementById("invDecisionNoteText").textContent = "A reason is needed to reject the bill."; return; }
        return post("reject", { reason });
      });
    } catch {
      container.innerHTML = `<div class="empty-state">Couldn't load this invoice.</div>`;
    }
  },
};
