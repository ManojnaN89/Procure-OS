/**
 * The supplier's registration form on its emailed link (supplier onboarding, owner 12 Dec). No sign-in and no app shell:
 * the token in the address is the key. The page shows a format message under each field as the supplier types (the
 * server's own rules, nothing is saved), and sends the form once. Every rule is checked again by the server.
 */
(function () {
  "use strict";
  const token = decodeURIComponent(location.pathname.split("/").filter(Boolean).pop() || "");
  const api = `/api/supplier-registration/${encodeURIComponent(token)}`;
  const main = document.getElementById("pubMain");
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const day = (iso) => (iso ? new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", year: "numeric", timeZone: "Asia/Kolkata" }).format(new Date(iso)) : "");
  const stamp = (iso) => (iso ? new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Kolkata" }).format(new Date(iso)) : "");
  const icon = (name) => `<i class="ti ti-${name}" aria-hidden="true"></i>`;
  const MAX = 5 * 1024 * 1024;
  const GOOD = { pan: "Format is correct", gstin: "PAN inside the GSTIN matches", udyam_no: "Format is correct", ifsc: "Format is correct", account_no_confirm: "Both numbers match" };
  let state = null;
  let touched = new Set();
  let attempted = false;
  const chosen = {};
  let timer = 0;

  function show(html) { main.innerHTML = html; }

  function closed(message) {
    show(`<section class="card sent"><span class="ok">${icon("alert-triangle")}</span><h1>This link cannot be used</h1><p>${esc(message)}</p></section>`);
  }

  function received(info) {
    document.getElementById("pubCompany").innerHTML = info.company ? `${icon("building")}${esc(info.company)}` : "";
    show(`<div class="pub-title"><h1>Supplier registration</h1></div><section class="card sent"><span class="ok">${icon("check")}</span><h1>Received</h1>
      <p>${esc(info.company || "The company")} will check your details.</p>
      <p class="meta">${[info.legal_name, stamp(info.at), info.reference ? `Reference ${info.reference}` : ""].filter(Boolean).map(esc).join(" · ")}</p></section>`);
  }

  function field(name, label, { span = 1, select = null, optional = false, readonly = false, type = "text", placeholder = "", mode = "" } = {}) {
    const value = state.values[name] ?? "";
    const style = span > 1 ? ` style="grid-column: span ${span}"` : "";
    const opt = optional ? ' <span class="opt">(optional)</span>' : "";
    const control = select
      ? `<select id="f-${name}" name="${name}">${select.map(([code, text]) => `<option value="${esc(code)}"${String(code) === String(value) ? " selected" : ""}>${esc(text)}</option>`).join("")}</select>`
      : `<input id="f-${name}" name="${name}" type="${type}" value="${esc(value)}"${readonly ? " readonly" : ""}${placeholder ? ` placeholder="${esc(placeholder)}"` : ""}${mode ? ` inputmode="${mode}"` : ""} autocomplete="off">`;
    return `<div class="field" data-field="${name}"${style}><label for="f-${name}">${esc(label)}${opt}</label>${control}<span class="field-msg-slot"></span></div>`;
  }

  function section(title, inner) {
    return `<section class="card"><div class="card-head"><h2 class="card-title">${esc(title)}</h2></div><div class="form-grid4">${inner}</div></section>`;
  }

  function docRow(kind, label, hint) {
    const have = state.documents[kind];
    const file = chosen[kind];
    const shown = file ? { filename: file.name, size: file.size } : have;
    const body = shown
      ? `<span class="file">${icon("circle-check")}<span>${esc(shown.filename)}</span><span class="sz">${Math.max(1, Math.round(shown.size / 1024))} KB</span></span>`
      : '<span class="file is-empty">No file</span>';
    return `<div class="doc-row" data-field="${kind}"><div class="nm">${esc(label)}<small>${esc(hint)}</small></div><div class="doc-body">${body}<span class="field-msg-slot"></span></div>
      <label class="btn"><input type="file" name="${kind}" accept=".pdf,.png,.jpg,.jpeg" data-upload="${kind}">${icon("upload")}${shown ? "Replace" : "Choose file"}</label></div>`;
  }

  function render() {
    const v = state.values;
    const yes = "PDF, JPG or PNG, up to 5 MB";
    const forms = state.legal_forms.map((x) => [x.code, x.name]);
    const states = [["", "Choose a state"], ...state.states.map((x) => [x.code, x.name])];
    const gst = [["regular", "Regular"], ["composition", "Composition"], ["unregistered", "Not registered"]];
    const msme = [["none", "None"], ["micro", "Micro"], ["small", "Small"], ["medium", "Medium"]];
    document.getElementById("pubCompany").innerHTML = `${icon("building")}${esc(state.company)}`;
    const keep = state.account_mask ? `Keep ${state.account_mask}` : "";
    show(`<div class="pub-title"><h1>Supplier registration</h1><p>Invited by ${esc(state.invited_by)} on ${esc(day(state.invited_on))} · Link valid until ${esc(day(state.valid_until))}</p></div>
      ${state.more ? `<section class="card"><p class="more-note">${esc(state.more).replace(/\n/g, "<br>")}</p></section>` : ""}
      <form id="regForm" novalidate>
      ${section("Company", field("legal_name", "Legal name", { span: 2 }) + field("trade_name", "Trade name", { span: 2 })
        + field("legal_form", "Legal form", { select: forms }) + field("pan", "PAN") + field("gst_reg_type", "GST registration type", { select: gst }) + field("gstin", "GSTIN")
        + field("udyam_no", "Udyam number", { span: 2, optional: true }) + field("msme_category", "MSME category", { select: msme, optional: true }))}
      ${section("Address", field("address_line1", "Address line 1", { span: 2 }) + field("address_line2", "Address line 2", { span: 2, optional: true })
        + field("city", "City") + field("state_code", "State", { select: states }) + field("pincode", "Pincode", { mode: "numeric" })
        + `<div class="field"><label>Country</label><input value="India" readonly></div>`)}
      ${section("Contact", field("contact_name", "Contact person", { span: 2 }) + field("contact_designation", "Designation", { span: 2, optional: true })
        + field("email", "Email", { span: 2, type: "email" }) + field("phone", "Phone", { span: 2, type: "tel" }))}
      ${section("Bank", field("account_holder", "Account holder name", { span: 2 }) + field("account_no", "Account number", { mode: "numeric", placeholder: keep })
        + field("account_no_confirm", "Confirm account number", { mode: "numeric" }) + field("ifsc", "IFSC"))}
      <section class="card"><div class="card-head"><h2 class="card-title">Documents</h2></div><div class="doc-list">
        ${docRow("pan_card", "PAN card", yes)}${docRow("gst_certificate", "GST certificate", yes)}${docRow("udyam_certificate", "Udyam certificate", "Optional")}${docRow("cancelled_cheque", "Cancelled cheque", yes)}
      </div></section>
      <section class="card"><label class="decl"><input type="checkbox" name="declaration" value="yes" id="f-declaration"${v.declaration ? " checked" : ""}><span>I confirm that these details are correct and the documents are genuine.</span></label>
        <div class="field-msg-slot" data-field="declaration" style="padding: 0 16px"></div>
        <div class="form-foot"><button type="submit" class="btn btn-primary" id="regSubmit">Submit</button></div><p class="field-msg is-err" id="regError" role="alert" hidden style="padding: 0 16px 16px"></p></section>
      </form>`);
    const form = document.getElementById("regForm");
    form.addEventListener("input", (event) => { touched.add(event.target.name); later(); });
    form.addEventListener("change", (event) => {
      const kind = event.target.dataset?.upload;
      if (kind) pick(kind, event.target.files[0]);
      touched.add(event.target.name);
      later();
    });
    form.addEventListener("submit", send);
    later();
  }

  function pick(kind, file) {
    if (!file) return;
    const extension = (file.name.split(".").pop() || "").toLowerCase();
    if (!["pdf", "png", "jpg", "jpeg"].includes(extension)) { delete chosen[kind]; return mark(kind, "err", "Upload a PDF, JPG or PNG file"); }
    if (file.size > MAX) { delete chosen[kind]; return mark(kind, "err", "The file is larger than 5 MB"); }
    chosen[kind] = file;
    redrawRow(kind);
  }

  function redrawRow(kind) {
    const label = { pan_card: ["PAN card", "PDF, JPG or PNG, up to 5 MB"], gst_certificate: ["GST certificate", "PDF, JPG or PNG, up to 5 MB"],
      udyam_certificate: ["Udyam certificate", "Optional"], cancelled_cheque: ["Cancelled cheque", "PDF, JPG or PNG, up to 5 MB"] }[kind];
    const row = document.querySelector(`.doc-row[data-field="${kind}"]`);
    const holder = document.createElement("div");
    holder.innerHTML = docRow(kind, label[0], label[1]);
    row.replaceWith(holder.firstElementChild);
    document.querySelector(`[data-upload="${kind}"]`).addEventListener("change", (event) => { pick(kind, event.target.files[0]); later(); });
  }

  function values() {
    const data = {};
    for (const [key, value] of new FormData(document.getElementById("regForm")).entries()) if (typeof value === "string") data[key] = value;
    return data;
  }

  function later() { clearTimeout(timer); timer = setTimeout(check, 350); }

  async function check() {
    const kinds = Object.keys(chosen);
    let problems = {};
    try {
      const res = await fetch(`${api}/validate`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ values: values(), files: kinds }) });
      if (res.ok) problems = (await res.json()).problems || {};
      else return;
    } catch { return; }
    paint(problems);
  }

  function mark(name, kind, text) {
    const slot = document.querySelector(`[data-field="${name}"] .field-msg-slot`);
    const box = document.querySelector(`[data-field="${name}"]`);
    if (!slot) return;
    slot.innerHTML = text ? `<span class="field-msg is-${kind}">${icon(kind === "ok" ? "circle-check" : "alert-triangle")}<span>${esc(text)}</span></span>` : "";
    box?.classList.toggle("has-err", kind === "err" && !!text);
  }

  function paint(problems) {
    const data = values();
    const names = [...document.querySelectorAll("[data-field]")].map((el) => el.dataset.field);
    for (const name of new Set(names)) {
      const wasTouched = attempted || touched.has(name);
      if (problems[name] && wasTouched && !(problems[name] === "This is needed" && !attempted && !data[name])) mark(name, "err", problems[name]);
      else if (!problems[name] && GOOD[name] && data[name]) mark(name, "ok", GOOD[name]);
      else mark(name, "ok", "");
    }
  }

  async function send(event) {
    event.preventDefault();
    attempted = true;
    const button = document.getElementById("regSubmit");
    const error = document.getElementById("regError");
    error.hidden = true;
    button.disabled = true;
    const form = new FormData(document.getElementById("regForm"));
    for (const [kind, file] of Object.entries(chosen)) form.set(kind, file, file.name);
    for (const kind of ["pan_card", "gst_certificate", "udyam_certificate", "cancelled_cheque"]) if (!chosen[kind]) form.delete(kind);
    let res;
    try { res = await fetch(api, { method: "POST", body: form }); } catch { res = null; }
    button.disabled = false;
    if (!res) { error.textContent = "The form could not be sent. Check your connection and try again."; error.hidden = false; return; }
    const body = await res.json().catch(() => ({}));
    if (res.ok) return received(body);
    if (res.status === 422 && body.problems) {
      paint(body.problems);
      document.querySelector(".has-err input, .has-err select")?.focus();
      error.textContent = "Some details need your attention";
      error.hidden = false;
      return;
    }
    error.textContent = typeof body.detail === "string" ? body.detail : "The form could not be sent.";
    error.hidden = false;
  }

  (async function start() {
    let res;
    try { res = await fetch(api); } catch { return closed("The page could not load. Try again in a moment."); }
    const body = await res.json().catch(() => ({}));
    if (!res.ok) return closed(typeof body.detail === "string" ? body.detail : "This link is not valid");
    if (body.state === "received") return received(body);
    state = body;
    render();
  })();
})();
