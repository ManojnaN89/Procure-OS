/**
 * A bank's or a supplier's statement in its own columns: the first upload answers 409 `needs_mapping` with a proposal.
 * The person checks which column is which in a dialog, the choice is saved for that bank account or supplier, and the
 * same file is sent again. Nothing is worked out here: the headings, samples and field names come from the server.
 */
const StatementColumns = {
  BANK: { noun: "bank account", columns: "/api/reconciliation/bank-statement/columns" },
  VENDOR: { noun: "supplier", columns: "/api/reconciliation/vendor-statements/columns" },

  esc(value) { return escapeHtml(value); },

  /** The server's proposal when this answer is "confirm the columns first", else null. */
  needed(result) {
    const detail = result && !result.ok ? result.data?.detail : null;
    return detail && typeof detail === "object" && detail.needs_mapping && detail.proposal ? detail : null;
  },

  /** One row per heading of the file: its sample values, and the field the server proposes for it (empty: not used). */
  rows(proposal) {
    const mapped = (proposal.columns || []).filter((column) => column.header)
      .map((column) => ({ header: column.header, field: column.field, samples: column.samples || [] }));
    const unused = (proposal.unmapped || []).map((header) => ({ header, field: "", samples: [] }));
    return [...mapped, ...unused];
  },

  /** field -> heading from what the person chose; `problem` names a field chosen for two headings. */
  mappingFrom(choices) {
    const mapping = {};
    for (const { header, field } of choices) {
      if (!field) continue;
      if (mapping[field]) return { mapping, problem: `Two columns are set as the same field. Choose it for one column only.` };
      mapping[field] = header;
    }
    return { mapping, problem: "" };
  },

  tableHtml(proposal) {
    const options = (selected) => `<option value="">Not used</option>${(proposal.columns || []).map((column) =>
      `<option value="${this.esc(column.field)}"${column.field === selected ? " selected" : ""}>${this.esc(column.label)}</option>`).join("")}`;
    const body = this.rows(proposal).map((row, index) => `<tr><td>${this.esc(row.header)}</td>
      <td class="cell-muted">${this.esc(row.samples.join(" · "))}</td>
      <td><select data-column-field="${index}" aria-label="Field for ${this.esc(row.header)}">${options(row.field)}</select></td></tr>`).join("");
    return `<div class="table-wrap"><table class="data-table"><thead><tr><th>Column in the file</th><th>Examples</th><th>Our field</th></tr></thead><tbody>${body}</tbody></table></div>`;
  },

  /**
   * The dialog. `save(mapping)` returns an error sentence, or "" when the columns are saved (the dialog then closes and
   * this resolves true); Cancel resolves false.
   */
  ask(proposal, { noun, save }) {
    const dialog = document.createElement("dialog");
    dialog.className = "suite-confirm suite-confirm-wide";
    dialog.setAttribute("aria-labelledby", "statement-columns-title");
    const problems = (proposal.problems || []).length ? UI.callout("warning", "", `<ul class="u-plain-list">${proposal.problems.map((p) => `<li>${this.esc(p)}</li>`).join("")}</ul>`) : "";
    dialog.innerHTML = `<form class="suite-confirm-body u-stack">
      <h2 id="statement-columns-title">Confirm the columns of this ${this.esc(noun)}'s file</h2>
      ${problems}${this.tableHtml(proposal)}
      <div class="field-error" data-columns-note role="alert"></div>
      <div class="btn-row suite-confirm-actions"><button type="button" class="btn" data-cancel>Cancel</button>
      <button type="submit" class="btn btn-primary">Confirm columns</button></div></form>`;
    const form = dialog.querySelector("form");
    const note = dialog.querySelector("[data-columns-note]");
    const rows = this.rows(proposal);
    const opener = document.activeElement;
    return new Promise((resolve) => {
      const finish = (saved) => {
        dialog.close();
        dialog.remove();
        if (opener?.isConnected) opener.focus();
        resolve(saved);
      };
      dialog.querySelector("[data-cancel]").onclick = () => finish(false);
      dialog.addEventListener("cancel", (event) => { event.preventDefault(); finish(false); });
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const choices = rows.map((row, index) => ({ header: row.header, field: form.querySelector(`[data-column-field="${index}"]`).value }));
        const { mapping, problem } = this.mappingFrom(choices);
        if (problem) { note.textContent = problem; return; }
        const button = form.querySelector("button[type=submit]");
        button.disabled = true;
        const error = await save(mapping);
        button.disabled = false;
        if (error) note.textContent = error; else finish(true);
      });
      document.body.append(dialog);
      dialog.showModal();
      form.querySelector("select")?.focus();
    });
  },

  /**
   * Upload a statement; when the server asks for the columns, confirm them (the person's choice is saved) and upload
   * the same file again. `send()` makes the upload and answers `{ ok, data }`; `owner` is `{ account }` or `{ supplier }`.
   */
  async upload(kind, file, owner, send) {
    let result = await send();
    const asked = this.needed(result);
    if (!asked) return result;
    const saved = await this.ask(asked.proposal, { noun: kind.noun, save: async (mapping) => {
      const form = new FormData();
      form.append("file", file, file.name);
      form.append("columns", JSON.stringify(mapping));
      const answer = await API.putForm(`${kind.columns}${owner}`, form);
      return answer.ok ? "" : FinKit.errorText(answer, "The columns were not saved.");
    } });
    if (!saved) return result;
    UI.toast(`Columns saved for this ${kind.noun}. Its next files load by themselves.`, "success");
    result = await send();
    return result;
  },

  /** The rows the import left out, grouped by reason and collapsed: the count in the summary. */
  skippedHtml(data) {
    const list = Array.isArray(data?.skipped_rows) ? data.skipped_rows : Array.isArray(data?.skipped) ? data.skipped : [];
    const total = Array.isArray(data?.skipped) ? data.skipped.length : Number(data?.skipped) || list.length;
    if (!total) return "";
    const groups = new Map();
    list.forEach((row) => groups.set(row.why, [...(groups.get(row.why) || []), row.row]));
    const items = [...groups].map(([why, numbers]) => `<li>${this.esc(why)} · ${this.esc(plural(numbers.length, "row"))}
      <span class="cell-muted">(${this.esc(numbers.length > 8 ? `${numbers.slice(0, 8).join(", ")} …` : numbers.join(", "))})</span></li>`).join("");
    return `<details data-skipped-rows><summary>${this.esc(plural(total, "row"))} left out</summary><ul class="u-plain-list">${items}</ul></details>`;
  },
};
