/* Forms and history shared by Approval and Buying Rules. */
const ConfigRuleForm = (() => {
  const esc = escapeHtml;
  const words = (value) => String(value ?? "").replace(/[_-]+/g, " ").replace(/^./, (first) => first.toUpperCase());
  const label = (rows, code, missing = "Name unavailable") => rows?.find((row) => row.code === code)?.name || missing;
  const options = (rows) => rows.map(({ code, name }) => [code, name || "Name unavailable"]);
  const nullable = (value) => value || null;
  const money = (value) => UI.money(value);
  const button = (action, name, key = "", primary = false, description = "") =>
    `<button type="button" class="btn ${primary ? "btn-primary" : "btn-sm"}" data-config-action="${esc(action)}" data-key="${esc(key)}"${description ? ` aria-label="${esc(description)}"` : ""}>${esc(name)}</button>`;
  /** The one soft Action button of a table row; it opens the same panel as `button` (same data-config-action and data-key). */
  const step = (action, name, key = "", description = "") =>
    UI.nextStep(name, { data: { configAction: action, key }, aria: description });

  function select(name, title, choices, value = "", { required = false, locked = false } = {}) {
    return `<label class="field">${esc(title)}<select name="${esc(name)}"${required ? " required" : ""}${locked ? " disabled" : ""}>
      ${choices.map(([key, text]) => `<option value="${esc(key)}"${String(value) === String(key) ? " selected" : ""}>${esc(text)}</option>`).join("")}</select></label>`;
  }

  function input(name, title, value = "", { type = "text", kind, required = false, min, max, placeholder, help } = {}) {
    const whole = ["days", "count"].includes(kind);
    const pattern = kind === "inr" ? "[0-9]+(?:\\.[0-9]{1,2})?" : whole ? "[0-9]+" : "[0-9]+(?:\\.[0-9]+)?";
    const text = kind && value != null ? String(value).replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, "") : value;
    return `<label class="field">${esc(title)}<input name="${esc(name)}" type="${esc(type)}" value="${esc(text ?? "")}"
      ${required ? "required" : ""}${kind ? ` inputmode="${whole ? "numeric" : "decimal"}" pattern="${pattern}" data-number-kind="${esc(kind)}"` : ""}
      ${min == null ? "" : ` min="${esc(min)}"`}${max == null ? "" : ` max="${esc(max)}"`}
      ${placeholder ? ` placeholder="${esc(placeholder)}"` : ""}>${help ? `<span class="help">${esc(help)}</span>` : ""}</label>`;
  }

  const grid = (html) => `<div class="form-grid">${html}</div>`;

  function table(title, headings, rows, empty) {
    // a heading is [key, label, numeric?, type?]: a column of dates or a count says so and is centred, the Action column is the kit's
    const columns = headings.map(([key, label, numeric, type]) => key === "actions" ? { ...UI.nextStepColumn(), label: label || "Action" }
      : { key, label, numeric, type, sort: false });
    return UI.dataTable({ label: title, columns, rows: rows.map((cells, key) => ({ cells, key })), empty });
  }

  function history(body) {
    return `<details class="suite-form-section"><summary>Change history</summary>${body}</details>`;
  }

  function changes(rows, describe) {
    return history(rows.length ? UI.timeline(rows.map((row) => ({
      title: `${UI.person(row.by_user, row.by_name, "Administrator")} · ${UI.dateTime(row.at)}`,
      detail: [describe?.(row), row.reason].filter(Boolean).join(" · "),
    }))) : UI.emptyState({ title: "No changes recorded", compact: true }));
  }

  async function readChanges(area, key) {
    if (!Auth.can("audit.view")) return null;
    return API.getJSON(`/api/setup/changes?${new URLSearchParams({ area, limit: 500, ...(key ? { key } : {}) })}`).catch(() => null);
  }

  function historyUnavailable() {
    return history(`<p class="cell-muted">${Auth.can("audit.view") ? "History unavailable" : "History requires audit access"}</p>`);
  }

  function showValidation(form, detail, fallback = "Could not save. Try again.") {
    const report = form.querySelector("[data-config-error]");
    report.textContent = "";
    const errors = Array.isArray(detail) ? detail : [detail];
    const general = [];
    let first;
    for (const error of errors) {
      const message = typeof error === "string" ? error : error?.msg || error?.message || fallback;
      const path = error?.loc || [];
      const fieldName = path.at(-1);
      const field = fieldName && (form.elements.namedItem(fieldName) || form.elements.namedItem(`weight_${fieldName}`));
      if (field?.dataset && !field.hidden && !field.disabled) {
        UI.fieldError(field, message);
        first ||= field;
      } else general.push(UI.displayText(message));
    }
    if (general.length) report.textContent = general.join(" · ");
    first?.focus();
  }

  function validField(field) {
    if (!field.willValidate || field.type === "submit") return true;
    let message = field.validity.valid ? "" : field.validationMessage;
    if (field.validity.patternMismatch) {
      message = { inr: "Enter an amount in rupees with up to two decimal places.", days: "Enter whole days.", count: "Enter a whole number." }[field.dataset.numberKind] || "Enter a number.";
    }
    if (field.name === "reason" && !field.value.trim()) message = "Enter a reason.";
    UI.fieldError(field, message);
    return !message;
  }

  function bindValidation(form) {
    form.addEventListener("focusout", (event) => validField(event.target));
    form.addEventListener("input", (event) => {
      if (event.target.dataset.fieldError) validField(event.target);
    });
  }

  function validate(form) {
    const first = [...form.elements].filter((field) => !validField(field))[0];
    first?.focus();
    return !first;
  }

  async function write(path, method, body) {
    if (method === "DELETE") {
      const result = await Auth.fetch(`${path}?${new URLSearchParams({ reason: body.reason })}`, { method });
      return { ok: result.ok, data: await result.json().catch(() => ({})) };
    }
    return (method === "PUT" ? API.putJSON(path, body) : API.postJSON(path, body));
  }

  /** The editing panel of a rule change in the grouped layout: what is changed in the header, the fields, then the
   * version date and reason, the buttons at the bottom with the note on when it applies. */
  function open(host, opener, { title, subtitle = "", status = "", footerExtra = "", fields = "", version = false, minDate, currentDateOnly = false, submit = "Save change", bind, check, save, refresh }) {
    if (!Auth.can("admin.rules") || host.querySelector("#config-rule-editor")) return;
    const start = minDate && minDate > businessToday() ? minDate : businessToday();
    const date = version ? input("effective_from", "New version from", start, { type: "date", min: start, max: currentDateOnly ? start : undefined, required: true }) : "";
    const formId = "config-rule-form";
    host.insertAdjacentHTML("beforeend", UI.sidePanel({
      id: "config-rule-editor", title, subtitle, status, modal: true, form: formId, novalidate: true,
      groups: [{ label: "", html: `<div class="sp-fields">${fields}</div>` },
        { label: "", html: `<div class="sp-fields">${date}<label class="field">Reason<textarea name="reason" rows="2" required></textarea></label>
          <div class="field-error" data-config-error role="alert"></div></div>` }],
      footer: UI.panelButtons({ form: formId, primary: submit, extra: footerExtra, note: ConfigUI.saveText(version && !currentDateOnly) }),
    }));
    const panel = host.lastElementChild;
    const form = panel.querySelector("form");
    const origin = opener.closest('[role="tabpanel"]') || host;
    let saving = false;
    let dirty = false;
    const close = UI.bindPanel(panel, { opener, onClose: () => !saving && (!dirty || UI.confirmAction({
      title: "Discard this change?", confirmLabel: "Discard", danger: true,
    })) });
    const markDirty = () => { dirty = true; };
    form.addEventListener("input", markDirty);
    bindValidation(form);
    bind?.(form, markDirty);
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (saving || !Auth.can("admin.rules")) return;
      form.querySelector("[data-config-error]").textContent = "";
      if (!validate(form)) return;
      const values = Object.fromEntries(new FormData(form));
      values.reason = values.reason.trim();
      const issue = check?.(values);
      if (issue) return showValidation(form, issue);
      const saveButton = panel.querySelector("[data-panel-primary]");
      saving = saveButton.disabled = true;
      form.setAttribute("aria-busy", "true");
      try {
        const result = await save(values, form);
        if (!result.ok) {
          showValidation(form, result.data.detail);
          return;
        }
        saving = false;
        dirty = false;
        close();
        const future = values.effective_from > businessToday();
        UI.toast(result.data.status === "unchanged" ? "No change" : future ? "Version scheduled" : "Change saved",
          "success", window.location.hash);
        await refresh();
        if (origin.isConnected && !opener.isConnected) {
          const replacement = [...origin.querySelectorAll("[data-config-action]")].find((control) =>
            control.dataset.configAction === opener.dataset.configAction && control.dataset.key === opener.dataset.key);
          (replacement || origin.querySelector(".btn-primary"))?.focus({ preventScroll: true });
        }
      } catch (error) {
        if (panel.isConnected) showValidation(form, error.detail, "Could not reach the server. Try again.");
      } finally {
        saving = saveButton.disabled = false;
        form.removeAttribute("aria-busy");
      }
    };
  }

  function preview(form, output, path, render) {
    bindValidation(form);
    let ready = false;
    const binding = UI.bindFilters(form, {
      panel: output,
      read() { return ready && form.checkValidity() ? Object.fromEntries(new FormData(form)) : {}; },
      async onChange(values, { isCurrent }) {
        const query = new URLSearchParams(Object.entries(values).filter(([, value]) => value !== ""));
        output.textContent = "";
        if (!query.has("value")) return;
        try {
          const data = await API.getJSON(`${path}?${query}`);
          if (isCurrent()) output.innerHTML = render(data);
        } catch (error) {
          if (isCurrent()) output.textContent = UI.displayText(error.detail || "Preview unavailable. Try again.");
        }
      },
    });
    ready = true;
    void binding.apply();
  }

  return { esc, words, label, options, nullable, money, button, step, select, input, grid, table, history, changes,
    readChanges, historyUnavailable, open, write, preview };
})();
