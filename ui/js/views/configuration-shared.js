/** Configuration forms and audited history use the same panel across work areas. */
const ConfigUI = {
  button(label, key) {
    return `<button type="button" class="btn btn-sm" data-config-change="${escapeHtml(key)}">${escapeHtml(label)}</button>`;
  },

  history(rows, { subjectLabel = "" } = {}) {
    return UI.dataTable({
      label: "Change history", empty: "No changes recorded", minWidth: 410,
      columns: [{ key: "at", label: "When", width: 146 }, { key: "by", label: "Who", width: 132 },
        ...(subjectLabel ? [{ key: "subject", label: subjectLabel }] : []),
        { key: "reason", label: "Reason" }],
      rows: rows.map((row, ix) => ({
        key: row.id ?? ix, values: { at: row.at },
        cells: {
          at: UI.dateTime(row.at),
          by: UI.tableText(UI.person(row.by, row.by_name || row.actor_name, "—")),
          subject: UI.tableText(row.subject || "—"),
          reason: escapeHtml(row.reason || "—"),
        },
      })),
    });
  },

  open(root, { title, opener, fields, submit, onSaved, success = "Change saved", action = "Save change", requireReason = true }) {
    if (root.querySelector("#configuration-editor")) return;
    root.insertAdjacentHTML("beforeend", UI.sidePanel({
      id: "configuration-editor", title, modal: true,
      body: `<form class="u-stack" data-config-editor>
        ${fields}
        ${requireReason ? '<label class="field">Reason<textarea name="reason" rows="2" required></textarea></label>' : ""}
        <div class="field-error" role="alert" data-config-error></div>
        ${UI.formActions({
          primary: `<button class="btn btn-primary" type="submit">${escapeHtml(action)}</button>`,
          secondary: '<button class="btn" type="button" data-config-cancel>Cancel</button>',
        })}
      </form>`,
    }));
    const panel = root.querySelector("#configuration-editor");
    const form = panel.querySelector("form");
    const error = form.querySelector("[data-config-error]");
    const save = form.querySelector('[type="submit"]');
    let dirty = false;
    const close = UI.bindPanel(panel, { opener, onClose: () => !save.disabled && (!dirty || window.confirm("Discard this change?")) });
    panel.querySelector("[data-config-cancel]").onclick = close;
    form.addEventListener("input", ({ target }) => {
      dirty = true;
      if (target.dataset.fieldError) UI.fieldError(target);
      error.textContent = "";
    });
    form.addEventListener("invalid", ({ target }) => UI.fieldError(target, target.validationMessage), true);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (save.disabled) return;
      const values = Object.fromEntries(new FormData(form));
      if (requireReason) {
        values.reason = String(values.reason ?? "").trim();
        if (!values.reason) {
          UI.fieldError(form.elements.reason, "Enter a reason.");
          form.elements.reason.focus();
          return;
        }
      }
      error.textContent = "";
      save.disabled = true;
      form.setAttribute("aria-busy", "true");
      let result;
      try {
        result = await submit(values, form);
      } catch {
        result = { ok: false, data: { detail: "Could not reach the server. Try again." } };
      } finally {
        save.disabled = false;
        form.removeAttribute("aria-busy");
      }
      if (!panel.isConnected) return;
      if (!result.ok) {
        this.showValidation(form, error, result.data);
        return;
      }
      dirty = false;
      close();
      const message = result.data?.status === "unchanged" ? "No change" :
        typeof success === "function" ? success(result.data) : success;
      if (message) UI.toast(message, "success");
      try {
        await onSaved?.(result.data);
      } catch {
        if (root.isConnected) UI.toast("Reload to see the saved change.", "error");
      }
    });
    return panel;
  },

  showValidation(form, error, data = {}) {
    const { detail, blockers } = data || {};
    if (!Array.isArray(detail)) {
      const message = [typeof detail === "string" ? detail : detail?.message,
        ...(Array.isArray(blockers) ? blockers : [])].filter(Boolean);
      error.textContent = message.join(". ") || "Check the values and try again.";
      return;
    }
    let firstInvalid;
    const other = [];
    for (const { loc, msg } of detail) {
      const field = loc?.[1] && form.elements.namedItem(loc[1]);
      if (field?.dataset) {
        UI.fieldError(field, msg);
        firstInvalid ||= field;
      } else if (msg) other.push(msg);
    }
    error.textContent = other.join(" · ");
    firstInvalid?.focus();
  },
};
