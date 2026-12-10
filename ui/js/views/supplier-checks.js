const SupplierChecks = {
  path: "/api/supplier-checks",

  async render(element, supplierCode) {
    element.innerHTML = `${UI.card({
      title: "New suppliers",
      body: `<form data-supplier-checks-form novalidate>
        <div data-supplier-checks-table>${UI.loadingState(3, "Loading suppliers")}</div>
        <div data-supplier-checks-fields hidden>
          <div class="form-grid">
            <label>Verification method <input name="method" required placeholder="Checked against the originals"></label>
            <label>What you checked <textarea name="note" rows="2" required></textarea></label>
          </div>
          ${UI.formActions({ primary: '<button class="btn btn-primary" type="submit" disabled>Check selected suppliers</button>' })}
        </div>
        <p class="field-error" data-supplier-checks-error role="alert" hidden></p>
      </form><div data-supplier-activation-panel></div>`,
    })}<div data-supplier-checks-results aria-live="polite"></div>`;
    const form = element.querySelector("[data-supplier-checks-form]");
    const table = form.querySelector("[data-supplier-checks-table]");
    const fields = form.querySelector("[data-supplier-checks-fields]");
    const submit = fields.querySelector('[type="submit"]');
    const error = form.querySelector("[data-supplier-checks-error]");
    const results = element.querySelector("[data-supplier-checks-results]");
    let suppliers = new Map();
    let selection = [];
    let busy = false;

    const showError = (message) => {
      error.textContent = message;
      error.hidden = !message;
    };
    const load = async () => {
      const all = await API.getJSON(this.path);
      if (!element.contains(form)) return;
      const rows = supplierCode ? all.filter((row) => row.code === supplierCode) : all;
      suppliers = new Map(rows.map((row) => [row.code, row]));
      table.innerHTML = this.table(rows);
      fields.hidden = !rows.some((row) => row.can_check);
      UI.bindTable(table.firstElementChild, { onSelection: (codes) => {
        selection = codes;
        submit.disabled = busy || !codes.length;
      } });
      for (const button of table.querySelectorAll("[data-activate-supplier]")) {
        button.onclick = () => {
          const row = suppliers.get(button.dataset.activateSupplier);
          VendorsView.runBatch(element.querySelector("[data-supplier-activation-panel]"), button, "activate",
            [{ id: row.code, name: row.name }], load);
        };
      }
    };

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (busy || !selection.length) return;
      const method = form.elements.method.value.trim();
      const note = form.elements.note.value.trim();
      showError("");
      UI.fieldError(form.elements.method, method ? "" : "Enter the verification method.");
      UI.fieldError(form.elements.note, note ? "" : "Enter what you checked.");
      if (!method || !note) {
        form.elements[method ? "note" : "method"].focus();
        return;
      }
      busy = submit.disabled = true;
      form.setAttribute("aria-busy", "true");
      try {
        const response = await API.postJSON(`${this.path}/verify`, {
          supplier_codes: selection, method, note,
        });
        if (!element.contains(form)) return;
        if (!response.ok) {
          showError(FinKit.errorText(response, "Document verification could not be saved."));
          return;
        }
        results.innerHTML = this.results(response.data, suppliers);
        const count = response.data.filter((row) => row.status === "checked").length;
        if (count && form.isConnected) UI.toast(`Checked ${plural(count, "supplier")} · review the results`, "success", "#/supplier-checks");
        form.reset();
        selection = [];
        try {
          await load();
        } catch {
          showError("Verification results are below. Reload to refresh the supplier list.");
        }
      } catch {
        showError("Could not reach the server. Try again.");
      } finally {
        busy = false;
        submit.disabled = !selection.length;
        form.removeAttribute("aria-busy");
      }
    });

    try {
      await load();
    } catch (error) {
      if (!element.contains(form)) return;
      table.innerHTML = error.status === 403
        ? UI.noAccess({ what: "supplier document checks", error })
        : UI.errorState({ title: "Could not load suppliers", text: "Reload the page to try again." });
    }
  },

  table(rows) {
    return UI.dataTable({
      label: "New suppliers", select: true, empty: "No draft or prospect suppliers",
      columns: [
        { key: "name", label: "Supplier" },
        { key: "code", label: "Code" },
        { key: "identity", label: "Identity" },
        { key: "documents", label: "Documents" },
        { key: "bank", label: "Bank" },
        { key: "ready", label: "Activation" },
      ],
      rows: rows.map((row) => ({
        key: row.code, selectable: row.can_check,
        cells: {
          name: `<a href="#/vendors/${encodeURIComponent(row.code)}">${escapeHtml(row.name)}</a>`,
          code: UI.tableText(row.code),
          // a chip only while the check is due; the tax numbers on hover, so the row stays one line
          identity: `<span title="${escapeHtml([row.pan && `PAN ${row.pan}`, row.gstin && `GSTIN ${row.gstin}`].filter(Boolean).join(" · "))}">${
            row.identity_checked ? FinKit.status("Checked") : FinKit.status("Check due", { act: true })}</span>`,
          documents: row.documents.length ? `<details><summary>${row.unverified_documents ?
            `${plural(row.unverified_documents, "document")} to verify` : plural(row.documents.length, "document")}</summary>
            <ul>${row.documents.map((doc) => `<li>${escapeHtml(doc.label)}${doc.number ? ` · ${escapeHtml(doc.number)}` : ""}
              · ${doc.verified ? "Verified" : "Check due"}${doc.expires_on ? ` · expires ${UI.date(doc.expires_on)}` : ""}</li>`).join("")}</ul></details>` : "No documents loaded",
          bank: row.bank === "Finance to verify" && Auth.can("supplier.verify_bank")
            ? `<a href="#/supplier-checks?tab=bank&supplier=${encodeURIComponent(row.code)}">Verify bank account</a>` : UI.tableText(row.bank),
          ready: row.ready_to_activate ? (row.can_activate
            ? `<button class="btn btn-sm" type="button" data-activate-supplier="${escapeHtml(row.code)}">Activate supplier</button>`
            : FinKit.status("Ready to activate")) : UI.tableText(row.reasons.join(" ")),
        },
      })),
    });
  },

  results(rows, suppliers) {
    return UI.card({ title: "Verification results", cls: "u-mt-3", body: rows.map((row) => {
      const supplier = suppliers.get(row.supplier_code);
      const heading = `<h3>${escapeHtml(supplier?.name || "Supplier")}</h3>`;
      if (row.status === "refused") return `<section class="u-mb-3">${heading}<p>${escapeHtml(row.reason)}</p></section>`;
      const documents = [
        ...row.verified.map((doc) => `<li>${escapeHtml(doc.label)} · Verified</li>`),
        ...row.refused.map((doc) => `<li>${escapeHtml(doc.label)} · ${UI.statusChip("Refused", "rejected")} ${escapeHtml(doc.reason)}</li>`),
      ];
      return `<section class="u-mb-3">${heading}
        <p>Identity checked.</p>${documents.length ? `<ul>${documents.join("")}</ul>` : "<p>No documents were waiting for verification.</p>"}
        ${row.passes_check ? '<p>Required document checks passed.</p>' : `<p>${escapeHtml(row.blocking.join(". "))}.</p>`}
      </section>`;
    }).join("") });
  },
};

const SupplierChecksView = {
  async render(container, { tab, supplier, workSection } = {}) {
    const canReview = Auth.can("supplier.verify_docs", "supplier.activate");
    const bank = (tab || workSection) === "bank" || Auth.can("supplier.verify_bank") && !canReview;
    const links = [
      canReview && { key: "documents", label: "Identity and documents" },
      Auth.can("supplier.verify_bank", "admin.settings", "admin.users", "admin.rules", "audit.view") && { key: "bank", label: FinKit.label("bank_checks") },
    ].filter(Boolean);
    container.innerHTML = `${UI.backLink("#/vendors", "Suppliers")}
      ${UI.pageHeader({ title: bank ? FinKit.label("bank_checks") : "Identity and documents" })}
      ${links.length > 1 ? `<div class="u-mb-3" data-check-tabs>${UI.filterChips({ label: "Supplier check types",
        items: links.map(({ key, label }) => ({ key, label, active: key === (bank ? "bank" : "documents") })) })}</div>` : ""}
      ${supplier ? '<a class="btn btn-sm u-mb-3" href="#/supplier-checks">All suppliers</a>' : ""}
      <div data-supplier-checks></div>`;
    const tabs = container.querySelector("[data-check-tabs]");
    if (tabs) UI.bindFilterChips(tabs, (key) => { location.hash = `#/supplier-checks?tab=${key}`; });
    const host = container.querySelector("[data-supplier-checks]");
    if (bank) await this.bankChecks(host, supplier);
    else await SupplierChecks.render(host, supplier);
  },

  bankTable(accounts) {
    return UI.dataTable({
      label: "Bank accounts to verify", select: true, empty: "No bank accounts waiting for verification",
      columns: [
        { key: "supplier", label: "Supplier" }, { key: "account", label: "Account" },
        { key: "ifsc", label: "IFSC" }, { key: "proof", label: "Proof for this account" },
      ],
      rows: accounts.map((row) => ({
        key: String(row.id), selectable: row.can_verify,
        cells: {
          supplier: `<a href="#/vendors/${encodeURIComponent(row.code)}">${escapeHtml(row.name)}</a>`,
          account: UI.tableText(row.account),
          ifsc: UI.tableText(row.ifsc || "—"),
          proof: row.can_verify
            ? `<input type="file" name="proof-${row.id}" accept=".pdf,.png,.jpg,.jpeg" disabled
                aria-label="Proof for ${escapeHtml(row.name)} account ${escapeHtml(row.account)}">`
            : UI.tableText("Another person verifies", "cell-muted", "Another Finance person must verify this account"),
        },
      })),
    });
  },

  async bankChecks(host, supplier) {
    host.innerHTML = `${UI.card({ title: "To verify", body: `<form data-bank-checks>
      <p data-bank-count role="status"></p>
      <div data-bank-table>${UI.loadingState(3, "Loading bank accounts")}</div>
      <div data-bank-fields hidden>
        <div class="form-grid">
          <label>Verification method <select name="method" required></select></label>
          <label>Note (optional) <textarea name="note" rows="2" maxlength="1000"></textarea></label>
        </div>
        ${UI.formActions({ primary: '<button class="btn btn-primary" type="submit" disabled>Verify selected accounts</button>' })}
      </div>
      <p class="field-error" role="alert" hidden></p></form>` })}
      <div data-bank-results aria-live="polite"></div>`;
    const form = host.querySelector("[data-bank-checks]");
    const table = form.querySelector("[data-bank-table]");
    const fields = form.querySelector("[data-bank-fields]");
    const submit = fields.querySelector('button[type="submit"]');
    const error = form.querySelector("[role=alert]");
    const counter = form.querySelector("[data-bank-count]");
    const results = host.querySelector("[data-bank-results]");
    const path = SupplierChecks.path;
    let selection = [];
    let accounts = new Map();
    let maxSelected = 0;
    let busy = false;
    const showError = (message) => {
      error.textContent = message;
      error.hidden = !message;
    };
    const updateSelection = () => {
      const selected = new Set(selection);
      for (const row of accounts.values()) {
        const input = form.elements.namedItem(`proof-${row.id}`);
        if (input) input.required = !(input.disabled = !selected.has(String(row.id)));
      }
      submit.disabled = busy || !selection.length || selection.length > maxSelected;
      showError(selection.length > maxSelected ? `Select up to ${maxSelected} accounts at a time.` : "");
    };
    const load = async () => {
      const [data, summary] = await Promise.all([API.getJSON(`${path}/bank-accounts`), API.getJSON(`${path}/bank-summary`)]);
      if (!form.isConnected) return;
      const rows = supplier ? data.accounts.filter((row) => row.code === supplier) : data.accounts;
      selection = [];
      maxSelected = data.max_selected;
      accounts = new Map(rows.map((row) => [String(row.id), row]));
      counter.textContent = summary.loaded ? `${plural(accounts.size, "bank account")} to verify` : "No bank accounts loaded";
      table.innerHTML = this.bankTable(rows);
      fields.hidden = !rows.some((row) => row.can_verify);
      form.elements.method.replaceChildren(new Option("Choose method", ""),
        ...data.methods.map((method) => new Option(UI.sentenceCase(method.replaceAll("_", " ")), method)));
      UI.bindTable(table.firstElementChild, { onSelection: (keys) => {
        selection = keys.map(String);
        updateSelection();
      } });
      updateSelection();
    };
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (busy || submit.disabled) return;
      const payload = new FormData();
      payload.set("method", form.elements.method.value);
      payload.set("note", form.elements.note.value.trim());
      for (const id of selection) {
        const row = accounts.get(id);
        payload.append("account_ids", id);
        payload.append("codes", row.code);
        payload.append("revisions", row.revision);
        payload.append("proofs", form.elements.namedItem(`proof-${id}`).files[0]);
      }
      busy = submit.disabled = true;
      try {
        if (!await UI.confirmAction({
          title: "Verify supplier bank accounts",
          message: `Confirm you checked ${plural(selection.length, "account")} against the attached proof.`,
          confirmLabel: "Verify accounts",
        }) || !form.isConnected) return;
        form.setAttribute("aria-busy", "true");
        const response = await API.postForm(`${path}/verify-banks`, payload);
        if (!form.isConnected) return;
        if (!response.ok) {
          showError(FinKit.errorText(response, "Verification could not be saved."));
          return;
        }
        const verified = response.data.filter((row) => row.verified);
        results.innerHTML = UI.card({ title: "Bank verification results", cls: "u-mt-3", body: `<ul>${response.data.map((row) => {
          const account = accounts.get(String(row.id));
          return `<li><a href="#/vendors/${encodeURIComponent(row.code)}">${escapeHtml(account.name)}</a>
            ${escapeHtml(account.account)} · ${escapeHtml(row.verified ? "Verified" : row.reason)}</li>`;
        }).join("")}</ul>` });
        const supplier = verified.length === 1 ? verified[0].code : null;
        const link = supplier ? `#/vendors/${encodeURIComponent(supplier)}` : "#/supplier-checks?tab=bank";
        const label = supplier ? `${accounts.get(String(verified[0].id))?.name || "the supplier"}'s bank account` : plural(verified.length, "supplier bank account");
        UI.toast(verified.length ? `Verified ${label} — Finance can review payments` :
          "No accounts verified — Finance can review the results", verified.length ? "success" : "error", link);
        form.reset();
        selection = [];
        try { await load(); } catch { showError("Verification results are below. Reload to refresh the bank accounts."); }
      } catch {
        showError("Could not reach the server. Try again.");
      } finally {
        busy = false;
        submit.disabled = !selection.length || selection.length > maxSelected;
        form.removeAttribute("aria-busy");
      }
    });
    try {
      await load();
    } catch (failure) {
      if (!form.isConnected) return;
      if (failure.status === 403 && Auth.can("admin.settings", "admin.users", "admin.rules", "audit.view")) {
        table.textContent = "Finance verifies these accounts.";
        const summary = await API.getJSON(`${path}/bank-summary`).catch(() => null);
        if (summary && form.isConnected) counter.textContent = summary.loaded ? `${plural(summary.count, "bank account")} to verify` : "No bank accounts loaded";
      } else {
        table.innerHTML = failure.status === 403
          ? UI.noAccess({ what: "supplier bank account checks", error: failure })
          : UI.errorState({ title: "Bank accounts could not load", text: "Reload the page to try again." });
      }
    }
  },
};
