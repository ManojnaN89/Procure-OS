/**
 * Suppliers for Finance (supplier onboarding, owner 12 Dec): the list of invited and new suppliers, and the page
 * Finance reviews one on. Nothing is decided here: the automatic checks, the stage, who may do what and every refusal
 * come from /api/supplier-invitations. Finance records its own four checks (three screenshots and the bank call-back),
 * asks the supplier for more, edits, rejects, and says "Checks passed"; the Manager's approval is the decision page.
 */
const FinanceSuppliers = {
  CHIPS: [["checks", "To check"], ["waiting", "Invited"], ["manager", "With the Manager"], ["", "All"]],
  STAGES: { checks: ["checks"], waiting: ["invited", "more"], manager: ["manager"] },
  esc(value) { return escapeHtml(value); },
  href(id = "") { return `#/finance-suppliers${id ? `/${encodeURIComponent(id)}` : ""}`; },
  fail(result, fallback) { return FinKit.errorText(result, fallback); },

  async render(container, params = {}) {
    UI.loadStyles("/css/finance.css", "/css/supplier-onboarding.css");
    if (params.id) return this.record(container, params.id);
    return this.list(container, params);
  },

  // ------------------------------------------------------------------ the list

  async list(container, params) {
    const turn = Router.turn;
    container.innerHTML = `${FinKit.listHead("Suppliers")}<div id="supToolbar"></div><div id="supBody">${UI.loadingState(4, "Loading suppliers")}</div>`;
    let data;
    try { data = await API.getJSON("/api/supplier-invitations"); } catch (error) {
      if (container.isConnected && turn === Router.turn) container.innerHTML = error.status === 403
        ? UI.noAccess({ what: "suppliers", error }) : UI.errorState({ title: "Suppliers could not load" });
      return;
    }
    if (!container.isConnected || turn !== Router.turn) return;
    const rows = data.cases.filter((row) => row.stage !== "rejected");
    const count = (key) => rows.filter((row) => !key || this.STAGES[key].includes(row.stage)).length;
    let active = this.CHIPS.some(([key]) => key === params.filter) ? params.filter : rows.some((row) => row.stage === "checks") ? "checks" : "";
    const toolbar = container.querySelector("#supToolbar");
    const body = container.querySelector("#supBody");
    const draw = () => {
      toolbar.innerHTML = FinKit.listToolbar({ chips: UI.filterChips({ label: "Supplier status",
        items: this.CHIPS.map(([key, label]) => ({ key, label, count: String(count(key)), active: key === active })) }) });
      UI.bindFilterChips(toolbar, (key) => { active = key; Router.rememberFilters({ filter: key || null }); draw(); });
      const shown = rows.filter((row) => !active || this.STAGES[active].includes(row.stage));
      body.innerHTML = FinKit.table({
        label: "Suppliers", open: true, worklist: true, emptyText: active === "checks" ? "No supplier waits for your checks." : "No suppliers.",
        columns: [{ key: "code", label: "Supplier ID", type: "id" }, { key: "name", label: "Supplier", type: "supplier" }, { key: "category", label: "Category" },
          { key: "invited", label: "Invited", type: "date" }, { key: "sent", label: "Details sent", type: "date" },
          { key: "status", label: "Status", type: "status" }, { key: "flags", label: "Flags", type: "count" }, UI.nextStepColumn()],
        rows: shown.map((row) => ({
          key: String(row.id), values: { invited: FinKit.day(row.invited_at), sent: FinKit.day(row.details_at) || "" },
          cells: {
            code: UI.supplierIdCell(row.code), name: UI.supplierName(row.name, row.code || ""), category: UI.tableText(row.category || "—"),
            invited: FinKit.day(row.invited_at), sent: FinKit.day(row.details_at) || "—",
            status: UI.statusChip(row.stage_word, row.stage === "checks" ? "waiting" : "draft", { act: row.stage === "checks" }),
            flags: row.flags ? `<span class="is-red">${row.flags}</span>` : "—",
            actions: UI.nextStep(row.stage === "checks" ? "Review" : "View", { href: this.href(row.id) }),
          },
        })),
      });
      UI.bindTable(body, { onOpen: (id) => { window.location.hash = this.href(id); } });
    };
    draw();
  },

  // ------------------------------------------------------------------ one supplier

  async record(container, id) {
    const turn = Router.turn;
    const back = UI.backLink(this.href(), "Suppliers");
    container.innerHTML = `${back}${UI.loadingState(5, "Loading the supplier")}`;
    let data;
    try { data = await API.getJSON(`/api/supplier-invitations/${encodeURIComponent(id)}`); } catch (error) {
      if (container.isConnected && turn === Router.turn) container.innerHTML = back + (error.status === 403 ? UI.noAccess({ what: "this supplier", error })
        : UI.emptyState({ title: error.status === 404 ? "There is no such supplier." : "This supplier could not load", compact: true }));
      return;
    }
    if (!container.isConnected || turn !== Router.turn) return;
    this.draw(container, data, back);
  },

  pill(data) {
    const tone = { checks: "waiting", manager: "waiting", invited: "draft", more: "waiting", active: "approved", rejected: "rejected" }[data.stage];
    return UI.statusChip(data.stage_word, tone, { act: true });
  },

  facts(data) {
    return [["Invited by", this.esc(data.invited_by_role)], ["Invited", this.esc(UI.date(data.invited_at))],
      data.details_at ? ["Details sent", this.esc(UI.date(data.details_at))] : ["", ""], ["Category", this.esc(data.category || "—")],
      data.gstin ? ["GSTIN", this.esc(data.gstin)] : ["", ""]];
  },

  steps(data) {
    const day = (value) => (value ? UI.listDate(FinKit.day(value)) : "");
    const todo = data.finance.filter((check) => !check.done).length;
    const stage = data.stage;
    const at = { invited: 1, more: 1, checks: 2, manager: 3, active: 4, rejected: 2 }[stage];
    const lines = [
      [day(data.invited_at), this.esc(data.invited_by_role)],
      stage === "more" ? ["Asked for more", "Supplier"] : data.details_at ? [day(data.details_at), "Supplier"] : ["Waiting", "Supplier"],
      stage === "checks" ? [todo ? `${todo} checks to do` : "All checks done", "Finance"] : stage === "manager" || stage === "active" ? ["Checks passed", "Finance"] : [],
      stage === "manager" ? ["Waiting", "Manager"] : stage === "active" ? ["Approved", "Manager"] : [],
      [],
    ];
    return ["Invited", "Details sent", "Finance checks", "Manager approves", "Active"].map((name, index) => ({
      name, lines: lines[index], state: stage === "rejected" && index === 2 ? "stop" : index < at ? "done" : index === at ? (stage === "active" ? "done" : "now") : "todo",
    }));
  },

  /** The one sentence under the trail: the state, the flags, how far Finance is, and who has it. */
  sentence(data) {
    const done = data.finance.filter((check) => check.done).length;
    const flags = data.flags ? ` · <span class="is-red">${plural(data.flags, "flag")} go${data.flags === 1 ? "es" : ""} to the Manager</span>` : "";
    const word = { invited: "Waiting for the supplier", more: "Waiting for the supplier", manager: "Waiting for the Manager's approval", active: "Active",
      rejected: "Rejected", checks: done === data.finance.length ? "Checks done" : "Checks to do" }[data.stage];
    const holder = data.can.check ? '<span class="is-with">With you</span>' : { checks: "With Finance", manager: "With the Manager", invited: "With the supplier",
      more: "With the supplier" }[data.stage] || "";
    const progress = data.stage === "checks" ? ` · ${done} of ${data.finance.length} checks by Finance done` : "";
    return `<b>${word}</b>${data.stage === "invited" ? "" : flags}${progress}${holder ? ` · ${holder}` : ""}`;
  },

  draw(container, data, back) {
    const code = data.code;
    const may = data.can;
    const more = may.reject ? [UI.moreItem("Reject supplier", { id: "supReject", icon: "circle-x", danger: true })] : [];
    const action = may.check ? `<div class="fin-status-actions"><button type="button" class="btn" id="supAsk">Ask supplier for more</button>
      <button type="button" class="btn btn-primary" id="supPass">Checks passed</button></div>` : "";
    const tabs = [
      { key: "details", label: "Details", html: this.detailsPane(data) },
      { key: "documents", label: "Documents", count: String(data.documents.length || ""), html: this.documentsPane(data) },
      { key: "history", label: "History", count: String(data.history.length || ""), html: this.historyPane(data) },
    ];
    container.innerHTML = `${back}${UI.recordHeader({ number: code || "Invited", title: data.supplier_name || data.name, status: this.pill(data),
      facts: this.facts(data), more })}
      ${FinKit.trailCard({ label: "Onboarding progress", steps: this.steps(data), status: this.sentence(data), action })}
      ${this.checksCard(data)}
      ${FinKit.tabsCard("supTabs", tabs, "details")}
      <div id="supPanels"></div>`;
    this.wire(container, data);
  },

  // ------------------------------------------------------------------ the checks

  result(row) {
    return row.result === "flag" ? UI.statusChip("Flag", "rejected", { act: true, reason: "Goes to the Manager with the approval" })
      : UI.statusChip("Passed", "draft", { act: false });
  },

  checksCard(data) {
    if (!data.code || data.stage === "invited") return "";
    const auto = FinKit.table({
      label: "Automatic checks", worklist: true,
      columns: [{ key: "check", label: "Check", width: 288 }, { key: "result", label: "Result", type: "status", width: 104 }, { key: "found", label: "What was found" },
        { key: "goes", label: "Goes to", width: 200 }],
      rows: data.auto.map((row) => ({ key: row.code, cells: { check: UI.tableText(row.label), result: this.result(row),
        found: `<span class="suite-cell-text${row.result === "flag" ? " is-red" : ""}" title="${this.esc(row.found)}">${this.esc(row.found)}</span>`,
        goes: row.goes_to ? `<span class="is-red">${this.esc(row.goes_to)}</span>` : "—" } })),
    });
    const done = data.finance.filter((check) => check.done).length;
    const finance = FinKit.table({
      label: "Checks by Finance", worklist: true,
      columns: [{ key: "check", label: "Check", width: 288 }, { key: "status", label: "Status", width: 104 }, { key: "evidence", label: "Evidence" },
        { key: "date", label: "Date", type: "date" }, { ...UI.nextStepColumn(), width: 104 }],
      rows: data.finance.map((row) => ({ key: row.code, values: { date: row.date ? FinKit.day(row.date) : "" }, cells: {
        check: UI.tableText(row.label),
        status: row.done ? `<span class="mark-done"><i class="ti ti-check" aria-hidden="true"></i>Done</span>` : UI.statusChip("To do", "waiting", { act: true }),
        evidence: row.done ? `<span class="cell-file"><i class="ti ti-${row.needs_file ? "paperclip" : "phone"}" aria-hidden="true"></i>${this.esc(row.found)}</span>`
          : "—",
        date: row.date ? FinKit.day(row.date) : "—",
        actions: row.done && row.document_id ? UI.nextStep("View", { data: { file: row.document_id, name: row.file || "evidence" } })
          : data.can.check ? UI.nextStep(row.done ? "Redo" : row.code === "bank_callback" ? "Record call" : "Attach", { data: { check: row.code } })
          : UI.nextStep("View", { title: "Nothing to do" }) } })),
    });
    return `<section class="card fin-checks-card"><div class="card-head"><h2 class="card-title">Checks <span class="cx-tab-count">${data.auto.length + data.finance.length}</span></h2>
      <span class="card-sub">${data.auto_ran_at ? `Automatic checks ran ${this.esc(UI.dateTime(data.auto_ran_at))}` : ""}</span></div>${auto}
      <div class="card-head sub-head"><h3 class="card-title">By Finance</h3><span class="card-sub">${done} of ${data.finance.length} done</span></div>${finance}</section>`;
  },

  // ------------------------------------------------------------------ the tabs

  detailGrid(rows) {
    return `<dl class="det-grid">${rows.filter(Boolean).map(([label, value, { red = false, span = 1 } = {}]) =>
      `<div${span > 1 ? ` style="grid-column: span ${span}"` : ""}><dt>${this.esc(label)}</dt><dd${red ? ' class="is-red"' : ""}>${value ? this.esc(value) : "—"}</dd></div>`).join("")}</dl>`;
  },

  detailsPane(data) {
    const d = data.details;
    if (!data.code) return `<p class="fin-pad">${this.esc(data.email)} has not sent its details yet.</p>`;
    const forms = { proprietorship: "Proprietorship", partnership: "Partnership", llp: "LLP", pvt_ltd: "Private limited", public_ltd: "Public limited", other: "Other" };
    const gst = { regular: "Regular", composition: "Composition", unregistered: "Not registered" };
    const [line, ...rest] = String(d.address || "").split("\n");
    return `<div class="tab-sub-head"><h3>Company</h3>${data.can.edit ? '<button type="button" class="btn btn-sm" id="supEdit"><i class="ti ti-pencil" aria-hidden="true"></i>Edit</button>' : ""}</div>
      ${this.detailGrid([["Legal name", d.legal_name], ["Trade name", d.trade_name], ["Legal form", forms[d.legal_form] || d.legal_form], ["PAN", d.pan],
        ["GST registration type", gst[d.gst_reg_type] || d.gst_reg_type], ["GSTIN", d.gstin], ["Udyam number", d.udyam_no], ["MSME category", d.msme_category === "none" ? "" : UI.sentenceCase(d.msme_category || "")]])}
      <div class="tab-sub-head"><h3>Address</h3></div>
      ${this.detailGrid([["Address", [line, ...rest].filter(Boolean).join(", "), { span: 2 }], ["City", d.city],
        ["State and pincode", [d.state_name || d.state_code, d.pincode].filter(Boolean).join(", ")]])}
      <div class="tab-sub-head"><h3>Contact</h3></div>
      ${this.detailGrid([["Contact person", [d.contact_name, d.contact_designation].filter(Boolean).join(", ")], ["Email", d.email, { span: 2 }], ["Phone", d.phone]])}
      <div class="tab-sub-head"><h3>Bank</h3></div>
      ${this.detailGrid([["Account holder", d.account_holder, { red: d.holder_flag }], ["Account number", d.account], ["IFSC", d.ifsc]])}`;
  },

  documentsPane(data) {
    return FinKit.table({
      label: "Documents", worklist: true, emptyText: "No documents yet.",
      columns: [{ key: "doc", label: "Document", width: 264 }, { key: "file", label: "File" }, { key: "size", label: "Size", type: "qty", width: 88 },
        { key: "date", label: "Uploaded", type: "date" }, { key: "status", label: "Status", width: 104 }, { ...UI.nextStepColumn(), width: 104 }],
      rows: data.documents.map((doc) => ({ key: String(doc.document_id), values: { date: FinKit.day(doc.at) }, cells: {
        doc: UI.tableText(doc.label), file: `<span class="cell-file"><i class="ti ti-paperclip" aria-hidden="true"></i>${this.esc(doc.filename)}</span>`,
        size: `${Math.max(1, Math.round(doc.size / 1024))} KB`, date: FinKit.day(doc.at),
        status: doc.verified ? UI.statusChip("Checked", "draft", { act: false }) : UI.statusChip("To check", "waiting", { act: true }),
        actions: UI.nextStep("View", { data: { file: doc.document_id, name: doc.filename } }) } })),
    });
  },

  historyPane(data) {
    return FinKit.table({
      label: "History", worklist: true, emptyText: "Nothing has happened yet.",
      columns: [{ key: "date", label: "When", type: "date" }, { key: "who", label: "Who", width: 168 }, { key: "what", label: "What" }],
      rows: data.history.map((event, index) => ({ key: String(index), values: { date: FinKit.day(event.at) }, cells: {
        date: FinKit.day(event.at), who: event.automated ? UI.automatedAction(String(index)) : UI.tableText(event.who), what: UI.tableText(event.what) } })),
    });
  },

  // ------------------------------------------------------------------ doing

  wire(container, data) {
    const reload = () => this.record(container, data.id);
    const host = container.querySelector("#supPanels");
    container.querySelectorAll("[data-file]").forEach((button) => button.addEventListener("click", () => this.openFile(button.dataset.file)));
    container.querySelectorAll("[data-check]").forEach((button) => button.addEventListener("click", () => this.checkPanel(host, data, button, reload)));
    container.querySelector("#supAsk")?.addEventListener("click", (event) => this.askPanel(host, data, event.currentTarget, reload));
    container.querySelector("#supEdit")?.addEventListener("click", (event) => this.editPanel(host, data, event.currentTarget, reload));
    container.querySelector("#supReject")?.addEventListener("click", (event) => {
      event.target.closest("details")?.removeAttribute("open");
      this.rejectPanel(host, data, event.currentTarget, reload);
    });
    container.querySelector("#supPass")?.addEventListener("click", async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      const result = await API.postJSON(`/api/supplier-invitations/${data.id}/checks-passed`);
      if (result.ok) { UI.toast("Checks passed. The Manager can approve this supplier.", "success"); reload(); return; }
      button.disabled = false;
      UI.toast(this.fail(result, "The checks could not be passed."), "error");
    });
    UI.bindTable(container.querySelector(".fin-checks-card") || container);
  },

  /** Evidence and documents open in a new tab: the file is fetched with the person's own sign-in, then shown from memory. */
  async openFile(id) {
    try {
      const response = await Auth.fetch(`/api/files/${encodeURIComponent(id)}`);
      if (!response.ok) throw new Error("unavailable");
      const url = URL.createObjectURL(await response.blob());
      window.open(url, "_blank", "noopener");
      setTimeout(() => URL.revokeObjectURL(url), 60000);
    } catch { UI.toast("The file could not be opened.", "error"); }
  },

  /** A side panel with one form: `groups` HTML, a primary button; `send(formData)` returns { ok, data }. */
  panel(host, opener, { id, title, subtitle, groups, primary, danger = false, ai = "", send, done }) {
    host.innerHTML = "";
    const panel = UI.openPreview(host, { id, title, subtitle, groups, ai, form: `${id}Form`, novalidate: true,
      footer: UI.panelButtons({ form: `${id}Form`, primary, danger }) }, { opener });
    const form = panel.querySelector("form");
    const notice = panel.querySelector("[data-panel-notice]");
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const submit = panel.querySelector("[data-panel-primary]");
      submit.disabled = true;
      const result = await send(new FormData(form));
      if (result.ok) { panel.querySelector("[data-close-panel]")?.click(); done(result); return; }
      submit.disabled = false;
      if (notice) { notice.textContent = this.fail(result, "That did not work. Try again."); notice.hidden = false; }
    });
    return panel;
  },

  checkPanel(host, data, button, reload) {
    const check = data.finance.find((row) => row.code === button.dataset.check);
    const call = check.code === "bank_callback";
    const fields = call
      ? `<div class="field"><label for="soCalled">Number you called</label><input id="soCalled" name="called_number" autocomplete="off" required></div>
         <div class="field"><label for="soNote">What the bank said</label><textarea id="soNote" name="note" rows="3" required></textarea></div>`
      : `<div class="field"><label for="soNote">What the site showed</label><textarea id="soNote" name="note" rows="3" required></textarea></div>
         <div class="field"><label for="soFile">Screenshot (PDF, JPG or PNG, up to 5 MB)</label><input id="soFile" type="file" name="file" accept=".pdf,.png,.jpg,.jpeg" required></div>`;
    this.panel(host, button, {
      id: "supCheckPanel", title: check.label, subtitle: `${this.esc(data.supplier_name)} · ${this.esc(data.code)}`,
      groups: [{ label: call ? "Call-back" : "Lookup", html: `<div class="sp-fields">${fields}</div>` }], primary: call ? "Save call" : "Save check",
      send: (form) => API.postForm(`/api/supplier-invitations/${data.id}/checks/${check.code}`, form),
      done: () => { UI.toast(`${check.label} saved`, "success"); reload(); },
    });
  },

  askPanel(host, data, button, reload) {
    const items = ["Cancelled cheque in the company's name", "Udyam certificate, clearer scan", "GST certificate", "Something else"];
    const d = data.details || {};
    const holder = d.holder_flag ? "The bank holder is not the company; a cancelled cheque in the company's name settles it." : "";
    // a draft the person edits: facts only, no figures
    const first = String(d.contact_name || "").split(" ")[0] || "there";
    const draft = d.holder_flag ? `Hello ${first}, thank you for registering. The account holder on your bank details is ${d.account_holder}. `
      + `Please send a cancelled cheque in the name of ${d.legal_name}, or tell us why the account is in another name.` : `Hello ${first}, thank you for registering. `;
    this.panel(host, button, {
      id: "supAskPanel", title: "Ask supplier for more", subtitle: `${this.esc(data.supplier_name)} · ${this.esc(data.code)}`, ai: this.esc(holder),
      groups: [
        { label: "What is missing", html: `<fieldset class="sp-choices">${items.map((item) => `<label><input type="checkbox" name="items" value="${this.esc(item)}"><span>${this.esc(item)}</span></label>`).join("")}</fieldset>` },
        { label: "Message", html: `<textarea name="message" rows="6" required>${this.esc(draft)}</textarea>` },
        { label: "Goes to", html: `<p class="sp-value">${this.esc(data.email)}</p>` },
      ],
      primary: "Send request",
      send: (form) => {
        const picked = form.getAll("items");
        const typed = String(form.get("message") || "").trim();
        const message = [picked.length ? `Please send: ${picked.join("; ")}.` : "", typed].filter(Boolean).join("\n\n");
        return API.postJSON(`/api/supplier-invitations/${data.id}/ask-more`, { items: picked, message });
      },
      done: () => { UI.toast("The supplier has a new link by email", "success"); reload(); },
    });
  },

  rejectPanel(host, data, button, reload) {
    this.panel(host, button, {
      id: "supRejectPanel", title: "Reject supplier", subtitle: `${this.esc(data.supplier_name)} · ${this.esc(data.code)}`,
      groups: [{ label: "Reason", html: '<textarea name="reason" rows="4" required></textarea>' }], primary: "Reject supplier", danger: true,
      send: (form) => API.postJSON(`/api/supplier-invitations/${data.id}/reject`, { reason: String(form.get("reason") || "") }),
      done: () => { UI.toast("Supplier rejected", "success"); reload(); },
    });
  },

  editPanel(host, data, button, reload) {
    const d = data.details;
    const field = (label, name, value) => `<div class="field"><label for="soE-${name}">${label}</label><input id="soE-${name}" name="${name}" value="${this.esc(value || "")}" autocomplete="off"></div>`;
    this.panel(host, button, {
      id: "supEditPanel", title: "Edit details", subtitle: `${this.esc(data.supplier_name)} · ${this.esc(data.code)}`,
      groups: [
        { label: "Company", html: `<div class="sp-fields">${field("Legal name", "legal_name", d.legal_name) + field("Trade name", "trade_name", d.trade_name)
          + field("PAN", "pan", d.pan) + field("GSTIN", "gstin", d.gstin) + field("Udyam number", "udyam_no", d.udyam_no)}</div>` },
        { label: "Contact", html: `<div class="sp-fields">${field("Contact person", "contact_name", d.contact_name) + field("Email", "email", d.email) + field("Phone", "phone", d.phone)}</div>` },
      ],
      primary: "Save",
      send: async (form) => API.putJSON(`/api/supplier-invitations/${data.id}/details`, Object.fromEntries([...form.entries()])),
      done: () => { UI.toast("Details saved and the automatic checks ran again", "success"); reload(); },
    });
  },
};
