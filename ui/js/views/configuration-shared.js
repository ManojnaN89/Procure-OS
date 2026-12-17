/** Configuration forms and audited history use the same panel across work areas. */
const ConfigUI = {
  exportRows(name, headers, rows) {
    const cell = (value) => {
      const text = String(value ?? "");
      const safe = /^[\s\uFEFF]*[=+@-]|^[\t\r\n]/.test(text) ? "'" + text : text;
      return '"' + safe.replaceAll('"', '""') + '"';
    };
    const csv = [headers, ...rows].map((row) => row.map(cell).join(",")).join("\r\n");
    const link = document.createElement("a");
    const url = URL.createObjectURL(new Blob(["\uFEFF", csv], { type: "text/csv;charset=utf-8" }));
    link.href = url;
    link.download = name + ".csv";
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  },

  holidays(rows) {
    if (!rows?.length) return UI.recordEmpty("No data yet");
    return `<dl class="u-stack-sm">${rows.map((row) =>
      `<div class="page-header-row" style="flex-wrap:nowrap"><dt>${escapeHtml(row.name)}</dt><dd class="cell-muted u-m-0 u-nowrap">${UI.date(row.holiday_date)}</dd></div>`).join("")}</dl>`;
  },

  effectiveDate(date, prefix = "From ") {
    return !date || date === "0001-01-01" || date === "2000-01-01" ? "Since setup" : prefix + UI.date(date);
  },

  /** The plain sentence about when a saved change applies (the note at the foot of a panel, and under a form). */
  saveText(version = false, notifyContact = false) {
    const timing = version ? "Changes with today’s date apply immediately. Future versions apply on their start date."
      : "Changes apply immediately.";
    return `${timing}${notifyContact ? " Each change is logged and emailed to the designated contact." : ""}`;
  },

  saveNote(version = false, notifyContact = false) {
    return `<div class="help">${this.saveText(version, notifyContact)}</div>`;
  },

  header(title, actions = "", context = "Configuration") {
    const breadcrumb = Router.context?.workArea && Router.context.menu?.label === context;
    return `<header class="page-header page-header-row control-header"><div>
      ${context && !breadcrumb ? `<p class="control-context">${escapeHtml(context)}</p>` : ""}
      <h1>${escapeHtml(title)}</h1></div>${UI.pageActions(actions)}</header>${this.strip()}`;
  },

  /** The pages that share one Admin menu item (Company setup; Rules and settings), as links under the title. A page the
   * person may not open is not drawn. */
  strip() {
    const here = Router.context?.tab?.key;
    const area = Router.context?.menu?.key;
    const rules = ["approvals", "buying-rules", "policies", "automation", "ai-models", "email"];
    const group = rules.includes(here) && area === "configuration"
      ? { label: "Rules and settings", pages: rules.map((key) => ["configuration", key]) }
      : (area === "company-setup" || (area === "configuration" && ["company", "go-live"].includes(here)))
        ? { label: "Company setup", pages: [["company-setup", "company-setup"], ["configuration", "company"], ["configuration", "go-live"]] }
        : null;
    if (!group || typeof Nav === "undefined") return "";
    const links = group.pages.flatMap(([menuKey, tabKey]) => {
      const menu = Nav.visible?.find((entry) => entry.key === menuKey);
      const tab = menu?.tabs.find((entry) => entry.key === tabKey);
      return tab ? [`<a class="tab${tabKey === here ? " active" : ""}"${tabKey === here ? ' aria-current="page"' : ""}
        href="${escapeHtml(Nav.href(menuKey, tab))}">${escapeHtml(tab.label)}</a>`] : [];
    });
    return links.length > 1 ? `<nav class="tabs" aria-label="${escapeHtml(group.label)}">${links.join("")}</nav>` : "";
  },

  modelName(id) {
    const name = String(id || "").split("/").at(-1);
    return ({
      "claude-haiku-5-5": "Claude Haiku 5.5",
      "claude-sonnet-5-5": "Claude Sonnet 5.5",
      "gpt-oss-20b": "GPT-OSS 20B",
      "gpt-oss-120b": "GPT-OSS 120B",
      "gemini-2.5-flash": "Gemini 2.5 Flash",
      "laguna-xs-2.1": "Laguna XS 2.1",
      "nemotron-3-ultra-550b-a55b": "Nemotron 3 Ultra",
    })[name] || (name ? name.replaceAll("-", " ").replace(/^./, (initial) => initial.toUpperCase()) : "—");
  },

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

  /**
   * The editing panel of a configuration change, in the grouped layout (owner, 11 Dec): who or what is changed in the
   * header (`title`, `subtitle`, `status`), the fields and the reason in one group, the buttons at the bottom with the
   * note about when it applies. `groups` adds labelled groups ahead of the fields.
   */
  open(root, { title, subtitle = "", status, opener, fields, groups = [], submit, onSaved, success = "Change saved", action = "Save change", requireReason = true }) {
    if (root.querySelector("#configuration-editor")) return;
    const formId = "configuration-form";
    root.insertAdjacentHTML("beforeend", UI.sidePanel({
      id: "configuration-editor", title, subtitle, status, modal: true, form: formId, groups: [...groups, { label: "", html: `<div class="sp-fields">
        ${fields}
        ${requireReason ? '<label class="field">Reason<textarea name="reason" rows="2" required></textarea></label>' : ""}
        <div class="field-error" role="alert" data-config-error></div></div>` }],
      footer: UI.panelButtons({ form: formId, primary: action, note: action.startsWith("Save ") ? this.saveText(action === "Save version") : "" }),
    }));
    const panel = root.querySelector("#configuration-editor");
    const form = panel.querySelector("form");
    const error = form.querySelector("[data-config-error]");
    const save = panel.querySelector("[data-panel-primary]");
    let dirty = false;
    const close = UI.bindPanel(panel, { opener, onClose: () => !save.disabled && (!dirty || UI.confirmAction({
      title: "Discard this change?", confirmLabel: "Discard", danger: true,
    })) });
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
      if (message) UI.toast(message, "success", window.location.hash);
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
