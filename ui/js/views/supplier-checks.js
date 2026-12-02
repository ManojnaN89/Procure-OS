const SupplierChecks = {
  path: "/api/supplier-checks",

  async render(element) {
    element.innerHTML = `${UI.card({
      title: "New suppliers",
      body: `<form data-supplier-checks-form>
        <div data-supplier-checks-table>${UI.loadingState(3, "Loading suppliers")}</div>
        <div data-supplier-checks-fields hidden>
          <p class="help">Review the documents for each selected supplier before recording your verification.</p>
          <div class="form-grid">
            <label>Verification method <input name="method" required placeholder="Checked against the originals"></label>
            <label>Note (optional) <textarea name="note" rows="2"></textarea></label>
          </div>
          ${UI.formActions({ primary: '<button class="btn btn-primary" type="submit" disabled>Verify documents for selected</button>' })}
        </div>
        <p class="field-error" data-supplier-checks-error role="alert" hidden></p>
      </form>`,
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
      const rows = await API.getJSON(this.path);
      if (!element.contains(form)) return;
      suppliers = new Map(rows.map((row) => [row.code, row]));
      table.innerHTML = this.table(rows);
      fields.hidden = !rows.some((row) => row.unverified_documents > 0);
      UI.bindTable(table.firstElementChild, { onSelection: (codes) => {
        selection = codes;
        submit.disabled = busy || !codes.length;
      } });
    };

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (busy || !selection.length) return;
      const method = form.elements.method.value.trim();
      showError("");
      if (!method) {
        showError("Enter how you verified the documents.");
        form.elements.method.focus();
        return;
      }
      busy = submit.disabled = true;
      form.setAttribute("aria-busy", "true");
      try {
        const response = await API.postJSON(`${this.path}/verify-documents`, {
          supplier_codes: selection, method, note: form.elements.note.value.trim(),
        });
        if (!element.contains(form)) return;
        if (!response.ok) {
          showError(typeof response.data.detail === "string" ? response.data.detail : "Document verification could not be saved.");
          return;
        }
        results.innerHTML = this.results(response.data, suppliers);
        const count = response.data.reduce((total, row) => total + row.verified.length, 0);
        if (count && form.isConnected) UI.actionToast({ outcome: `Verified ${plural(count, "document")}` });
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
        { key: "documents", label: "Documents to verify", numeric: true },
        { key: "identity", label: "Identity" },
        { key: "ready", label: "Ready to activate" },
      ],
      rows: rows.map((row) => ({
        key: row.code, selectable: row.unverified_documents > 0,
        cells: {
          name: `<a href="#/vendors/${encodeURIComponent(row.code)}">${escapeHtml(row.name)}</a>`,
          code: UI.tableText(row.code),
          documents: String(row.unverified_documents),
          identity: row.identity_checked ? UI.pill("Checked", "done") : UI.pill("Check due", "waiting"),
          ready: row.ready_to_activate ? UI.pill("Yes", "done") : UI.pill("No", "waiting"),
        },
      })),
    });
  },

  results(rows, suppliers) {
    return UI.card({ title: "Verification results", cls: "u-mt-3", body: rows.map((row) => {
      const supplier = suppliers.get(row.supplier_code);
      const heading = supplier ? `${supplier.name} (${row.supplier_code})` : row.supplier_code;
      const documents = [
        ...row.verified.map((doc) => `<li>${UI.pill("Verified", "done")} ${escapeHtml(doc.label)}</li>`),
        ...row.refused.map((doc) => `<li>${UI.pill("Refused", "blocked")} ${escapeHtml(doc.label)}. ${escapeHtml(doc.reason)}</li>`),
      ];
      return `<section class="u-mb-3"><h3>${escapeHtml(heading)}</h3>
        ${documents.length ? `<ul>${documents.join("")}</ul>` : "<p>No unverified documents were found.</p>"}
        ${row.passes_check ? '<p>Required document checks passed.</p>' : `<p>${escapeHtml(row.blocking.join(". "))}.</p>`}
      </section>`;
    }).join("") });
  },
};

const SupplierChecksView = {
  async render(container) {
    container.innerHTML = `${UI.backLink("#/vendors", "Suppliers")}
      ${UI.pageHeader({ title: "Supplier document checks" })}<div data-supplier-checks></div>`;
    await SupplierChecks.render(container.querySelector("[data-supplier-checks]"));
  },
};
