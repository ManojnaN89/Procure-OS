/** Shared people upload for Configuration and Company onboarding. */
globalThis.PeopleBulkUpload = {
  render(element, { onApplied } = {}) {
    const esc = escapeHtml;
    element.innerHTML = `
      <section class="card">
        <div class="card-head"><h2 class="card-title">Upload people</h2></div>
        <div class="card-body u-stack">
          <p>Choose a CSV or Excel file with name, email, roles, department, designation, location, manager email
            and optional request approval limit. Separate multiple roles with commas or semicolons.</p>
          <p class="cell-muted">For a platform dataset, choose user.csv or user.xlsx and its user_role file.
            Load referenced departments and locations first. You can assign location heads after adding people.</p>
          <form class="u-stack" data-people-upload>
            <label class="field">People file<input type="file" name="file" accept=".csv,.xlsx" required></label>
            <label class="field">Dataset roles file (optional)<input type="file" name="role_file" accept=".csv,.xlsx"></label>
            <div class="u-inline">
              <button class="btn" type="submit">Check</button>
              <button class="btn btn-primary" type="button" data-apply disabled>Create and invite</button>
            </div>
          </form>
          <p role="status" data-result-message></p>
          <p class="field-error" role="alert" data-upload-error></p>
          <div data-people-plan></div>
        </div>
      </section>`;
    const form = element.querySelector("[data-people-upload]");
    const check = form.querySelector('[type="submit"]');
    const apply = form.querySelector("[data-apply]");
    const message = element.querySelector("[data-result-message]");
    const error = element.querySelector("[data-upload-error]");
    const plan = element.querySelector("[data-people-plan]");
    let checked = "";
    const reset = () => {
      checked = "";
      apply.disabled = true;
      plan.replaceChildren();
      message.textContent = "";
      error.textContent = "";
    };
    form.addEventListener("change", reset);
    const draw = (rows, applied) => {
      const columns = [
        { key: "person", label: "Person" }, { key: "line", label: "Row", type: "count", width: 120 },
        { key: "roles", label: "Roles" }, { key: "profile", label: "Profile details" },
        { key: "action", label: applied ? "Result" : "Plan", type: "status", width: 120 },
        { key: "notes", label: "Notes" },
      ];
      plan.innerHTML = UI.dataTable({
        label: "People upload plan", columns, minWidth: 820, empty: "No people found",
        rows: rows.map((row, index) => ({
          key: index,
          values: { person: row.name || row.email, line: row.line, action: row.action },
          cells: {
            person: `${esc(row.name)}${row.email ? `<br><small class="cell-muted">${esc(row.email)}</small>` : ""}`,
            line: UI.tableText(`${row.source} ${row.line}`),
            roles: UI.tableText(row.roles.map(({ role, location, department }) =>
              [role, location, department].filter(Boolean).join(" · ")).join(", ") || "—"),
            profile: [
              row.department, row.designation, row.location,
              row.manager_email && `Reports to ${row.manager_email}`,
              row.approval_limit !== null && `Request limit ${UI.money(row.approval_limit)}`,
            ].filter(Boolean).map(esc).join("<br>") || "—",
            action: row.action === "problem" ? UI.statusChip(row.result ? "Needs attention" : "Problem", "draft")
              : UI.statusChip(row.result || (row.action === "new" ? "New" : "Update"), applied ? "done" : "info"),
            notes: [...(row.result && row.action === "problem" ? [row.result] : []), ...row.reasons, ...row.warnings]
              .map(esc).join("<br>") || "—",
          },
        })),
      });
      UI.bindTable(plan.querySelector(".suite-table-scroll"));
      const good = rows.filter(({ action }) => action !== "problem").length;
      const problems = rows.length - good;
      message.textContent = applied
        ? `${good} ${good === 1 ? "row applied" : "rows applied"}. ${problems} ${problems === 1 ? "row needs" : "rows need"} attention.`
        : `${good} ${good === 1 ? "row ready" : "rows ready"} to apply. ${problems} ${problems === 1 ? "row has a problem" : "rows have problems"}.`;
      return good;
    };
    const submit = async (action) => {
      const body = new FormData(form);
      if (!body.get("role_file")?.size) body.delete("role_file");
      if (action === "apply") body.set("checked", checked);
      if (action === "check") reset();
      check.disabled = true;
      apply.disabled = true;
      const inputs = [...form.querySelectorAll("input")];
      inputs.forEach((input) => { input.disabled = true; });
      error.textContent = "";
      form.setAttribute("aria-busy", "true");
      try {
        const result = await API.postForm(`/api/setup/people/bulk/${action}`, body);
        if (!result.ok) {
          checked = "";
          const detail = result.data.detail;
          error.textContent = typeof detail === "string" ? detail : "Check the upload file and try again.";
          return;
        }
        const applied = action === "apply";
        const good = draw(result.data.rows, applied);
        checked = !applied && good ? result.data.checked : "";
        if (applied) await onApplied?.(result.data);
      } catch {
        checked = "";
        error.textContent = "Could not complete the upload. Check the files again before retrying.";
      } finally {
        form.removeAttribute("aria-busy");
        check.disabled = false;
        apply.disabled = !checked;
        inputs.forEach((input) => { input.disabled = false; });
      }
    };
    form.onsubmit = (event) => {
      event.preventDefault();
      void submit("check");
    };
    apply.onclick = () => { if (checked) void submit("apply"); };
  },
};

