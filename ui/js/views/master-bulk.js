const MasterBulkUpload = {
  panelCount: 0,

  render(element, { onLoad } = {}) {
    if (!element || Object.hasOwn(element.dataset, "masterBulkMounted")) return;
    element.dataset.masterBulkMounted = "";
    const id = ++this.panelCount;
    const panelId = `master-bulk-columns-${id}`;
    const reasonsId = `master-bulk-not-loaded-${id}`;
    element.innerHTML = `<form data-master-bulk-upload>
      <div class="form-grid" data-bulk-pickers>
        <label>Folder of master files <input name="folder" type="file" webkitdirectory multiple></label>
        <label>Files or ZIP <input name="files" type="file" accept=".csv,.xlsx,.zip" multiple></label>
      </div>
      ${UI.formActions({
        primary: '<button type="submit" class="btn btn-primary" disabled>Check</button>',
        secondary: `<button type="button" class="btn btn-primary" data-bulk-load hidden>Load all</button>
          <span data-bulk-done hidden>${UI.pill("Done", "done")}</span>
          <button type="button" class="btn" data-bulk-more hidden>Load more files</button>`,
      })}
      <div class="field-error" data-bulk-error role="alert"></div>
      <div data-bulk-status role="status" tabindex="-1"></div>
      <div data-bulk-plan></div>
    </form>`;
    const form = element.querySelector("form");
    const folder = form.elements.folder;
    const files = form.elements.files;
    const check = form.querySelector('[type="submit"]');
    const load = form.querySelector("[data-bulk-load]");
    const loadDone = form.querySelector("[data-bulk-done]");
    const more = form.querySelector("[data-bulk-more]");
    const pickers = form.querySelector("[data-bulk-pickers]");
    const error = form.querySelector("[data-bulk-error]");
    const status = form.querySelector("[data-bulk-status]");
    const plan = form.querySelector("[data-bulk-plan]");
    const processed = new Map();
    let chosenFiles = [];
    let selections = {};
    const leftOut = new Set();
    let entries = [];
    let busy = false;
    const openResults = () => status.focus();

    const send = async (dryRun, { choices = selections, feedback = error, done } = {}) => {
      if (busy || !chosenFiles.length) return;
      busy = true;
      error.textContent = feedback.textContent = "";
      const body = new FormData();
      for (const file of chosenFiles) body.append("files", file, file.webkitRelativePath || file.name);
      const submitted = { ...choices };
      for (const index of [...processed.keys(), ...leftOut]) submitted[index] = { ...submitted[index], skip: true };
      body.append("selections", JSON.stringify(submitted));
      const controls = [...plan.querySelectorAll("button, select")];
      controls.forEach((control) => { control.disabled = true; });
      const names = chosenFiles.length === 1 ? chosenFiles : [{ name: plural(chosenFiles.length, "file") }];
      const finish = UI.uploadProgress(names, { inputs: [folder, files], buttons: [check, load] });
      form.setAttribute("aria-busy", "true");
      let result;
      try {
        result = await API.postForm(`/api/masters/imports/bulk?dry_run=${dryRun}`, body);
      } catch {
        result = { ok: false, data: { detail: "Could not reach the server. Try again." } };
      } finally {
        finish();
        controls.forEach((control) => { control.disabled = false; });
        form.removeAttribute("aria-busy");
        busy = false;
      }
      if (!form.isConnected) return;
      if (!result.ok) {
        const message = UploadColumns.error(result.data) || "The upload could not be processed.";
        (feedback.isConnected ? feedback : error).textContent = message;
        UI.toast(message, "error");
        return;
      }
      selections = choices;
      if (!dryRun) {
        for (const entry of result.data.files) {
          if (entry.status === "processed") processed.set(entry.index, entry);
        }
      }
      entries = result.data.files.map((entry) => processed.get(entry.index) || entry);
      const tables = new Map(result.data.tables.map(({ kind, title }) => [kind, title]));
      done?.();
      plan.innerHTML = this.table(entries, tables, dryRun);
      load.hidden = !entries.some((entry) => entry.status === "ready" && !this.notLoaded(entry));
      loadDone.hidden = dryRun || !processed.size;
      more.hidden = dryRun;
      const review = entries.some((entry) => ["paused", "choose_table", "failed", "skipped"].includes(entry.status) || entry.rejected.length);
      pickers.hidden = check.hidden = !loadDone.hidden && !review;
      status.innerHTML = this.summary(entries, dryRun, reasonsId);
      if (dryRun) {
        UI.toast(`${plural(entries.length, "file")} checked`, "info", openResults);
      } else {
        const changed = result.data.files.filter((entry) => entry.status === "processed" && entry.added + entry.changed > 0);
        if (changed.length) this.loadedToast(changed.length, changed.reduce((rows, entry) => rows + entry.added + entry.changed, 0), openResults);
        else if (result.data.files.some((entry) => this.unchanged(entry))) {
          UI.toast("Already loaded — unchanged", "info", openResults);
        } else UI.toast("Review load results", "info", openResults);
        openResults();
        onLoad?.(result.data);
      }
      return true;
    };

    const choose = (input) => {
      if (input !== folder) folder.value = "";
      if (input !== files) files.value = "";
      chosenFiles = input ? [...input.files] : [];
      selections = {};
      leftOut.clear();
      entries = [];
      processed.clear();
      error.textContent = status.textContent = plan.innerHTML = "";
      check.disabled = !chosenFiles.length;
      load.hidden = loadDone.hidden = more.hidden = true;
      pickers.hidden = check.hidden = false;
    };
    folder.addEventListener("change", () => choose(folder));
    files.addEventListener("change", () => choose(files));
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      void send(true);
    });
    load.addEventListener("click", () => { void send(false); });
    more.addEventListener("click", () => {
      if (busy) return;
      choose();
      folder.focus();
    });
    status.addEventListener("click", (event) => {
      const button = event.target.closest("[data-bulk-reasons]");
      if (!button) return;
      const reasons = status.querySelector(`#${reasonsId}`);
      reasons.hidden = !reasons.hidden;
      button.setAttribute("aria-expanded", String(!reasons.hidden));
    });

    plan.addEventListener("change", async (event) => {
      const include = event.target.closest("[data-bulk-include]");
      if (include) {
        const index = Number(include.dataset.bulkInclude);
        if (include.checked) leftOut.delete(index);
        else leftOut.add(index);
        if (await send(true)) plan.querySelector(`[data-bulk-include="${index}"]`)?.focus();
        else {
          include.checked = !include.checked;
          if (include.checked) leftOut.delete(index);
          else leftOut.add(index);
        }
        return;
      }
      const select = event.target.closest("[data-bulk-kind]");
      if (!select || !select.value) return;
      const index = Number(select.dataset.bulkKind);
      const choices = { ...selections, [index]: { kind: select.value } };
      if (await send(true, { choices })) plan.querySelector(`[data-bulk-kind="${index}"]`)?.focus();
      else select.value = entries.find((entry) => entry.index === index)?.kind || "";
    });
    plan.addEventListener("click", (event) => {
      const opener = event.target.closest("[data-bulk-columns]");
      if (!opener || busy) return;
      const entry = entries.find(({ index }) => index === Number(opener.dataset.bulkColumns));
      const matching = entry.column_matching;
      const panel = UI.openPreview(element, {
        id: panelId, title: "Confirm column matching", number: entry.name,
        body: UploadColumns.confirmation({ ...matching, reason: entry.reason || matching.reason }),
      }, { opener });
      const close = () => panel.querySelector("[data-close-panel]")?.click();
      panel.querySelector("[data-confirm-columns]").textContent = "Confirm columns";
      UploadColumns.wire(panel, matching, async (columns, feedback) => {
        const choices = { ...selections, [entry.index]: { kind: entry.kind, columns } };
        if (await send(true, { choices, feedback, done: close })) {
          plan.querySelector(`[data-bulk-columns="${entry.index}"]`)?.focus();
        }
      }, close);
    });
  },

  notLoaded(entry) {
    return ["not_loaded", "other", "empty", "failed", "skipped"].includes(entry.status) ||
      (entry.counted && entry.rejected.length > 0 && !entry.loaded && !entry.load_after.length);
  },

  unchanged(entry) {
    return ["ready", "processed"].includes(entry.status) && entry.already_loaded > 0 && !entry.added && !entry.changed &&
      !entry.rejected.length && !entry.warnings.some(({ reason }) => /not added:|locked after go-live/i.test(reason));
  },

  rowCounts(entry, dryRun = false) {
    if (dryRun) return `Will load ${entry.added} · Will change ${entry.changed} · ${entry.already_loaded} unchanged`;
    return `${entry.added} new · ${entry.changed} changed · ${entry.already_loaded} unchanged`;
  },

  loadedToast(files, rows, open) {
    const count = (n, name) => plural(n, name).replace(/^\d+/, n.toLocaleString("en-IN"));
    UI.toast(`Masters loaded: ${count(files, "file")}, ${count(rows, "row")}`, "success", open);
  },

  summary(entries, dryRun, reasonsId) {
    const esc = UploadColumns.escape;
    const count = (test) => entries.filter(test).length;
    const ready = count((entry) => entry.status === "ready" && !this.notLoaded(entry) && !entry.load_after.length);
    const after = count((entry) => entry.status === "ready" && entry.load_after.length);
    const confirmation = count((entry) => ["paused", "choose_table"].includes(entry.status));
    const notLoaded = entries.filter((entry) => this.notLoaded(entry));
    const problems = count((entry) => !this.notLoaded(entry) && entry.rejected.length);
    const processed = count((entry) => entry.status === "processed");
    const omitted = count((entry) => entry.status === "omitted");
    const total = dryRun ? entries.length : processed;
    const tiles = [
      [total, `${total === 1 ? "file" : "files"} ${dryRun ? "checked" : "processed"}`, "total"],
      [ready, "ready", "ready"], [after, "will load after dependencies", "dependencies"],
      [notLoaded.length, "not loaded", "skipped"], [omitted, "left out by you", "total"], [confirmation, "need confirmation", "confirm"],
      [problems, problems === 1 ? "problem" : "problems", "problems"],
      [dryRun ? processed : 0, "processed", "ready"],
    ];
    const completed = entries.filter((entry) => entry.status === "processed");
    const tables = new Set(completed.map((entry) => entry.kind).filter(Boolean)).size;
    const loaded = completed.reduce((sum, entry) => sum + entry.added + entry.changed, 0);
    const refused = entries.reduce((sum, entry) => sum + (entry.left_out || 0), 0);
    const next = confirmation ? "Confirm the marked files, then select Load all again."
      : refused || notLoaded.length ? "Review the file results below and fix any refused rows before loading again."
        : ready || after ? "Select Load all again to finish the remaining files."
          : "Check onboarding readiness and continue with the next open step.";
    const loadSummary = `<p><strong>${plural(tables, "table")} processed · ${plural(loaded, "row")} loaded ·
      ${plural(refused, "row")} refused</strong></p><p>${next}</p>`;
    return `<div class="master-upload-summary">${dryRun ? "" : loadSummary}<div class="master-upload-tiles">
      ${tiles.filter(([value], index) => value || index === 0 || (dryRun && index < 4))
        .map(([value, label, tone]) => {
          const text = `<strong>${value}</strong> ${label}`;
          return tone === "skipped" && value
            ? `<button type="button" data-tone="${tone}" data-bulk-reasons aria-controls="${reasonsId}" aria-expanded="false">${text}</button>`
            : `<div data-tone="${tone}">${text}</div>`;
        }).join("")}
      </div>
      ${notLoaded.length ? `<ul class="u-list" id="${reasonsId}" hidden>${notLoaded.map((entry) => `<li>
        <strong>${esc(entry.name)}</strong> — ${esc(entry.reason || entry.rejected[0]?.reason)}
        ${entry.destination ? `<a href="${esc(entry.destination)}">Open import screen</a>` : ""}
      </li>`).join("")}</ul>` : ""}</div>`;
  },

  table(entries, tables, dryRun) {
    const esc = UploadColumns.escape;
    return `<div class="table-wrap u-mt-3"><table class="data-table">
      <caption class="sr-only">Master upload plan</caption>
      <thead><tr><th scope="col">Load</th><th scope="col">File</th><th scope="col">Table</th><th scope="col">Rows</th>
        <th scope="col">Column match</th><th scope="col">Depends on</th><th scope="col">Result</th></tr></thead>
      <tbody>${entries.map((entry) => {
        const omitted = entry.status === "omitted";
        const choosable = dryRun && !["not_loaded", "other", "processed"].includes(entry.status);
        const include = choosable ? `<input type="checkbox" data-bulk-include="${entry.index}"${omitted ? "" : " checked"}
          aria-label="Load ${esc(entry.name)}">` : "";
        const editable = !["not_loaded", "other", "processed", "omitted"].includes(entry.status)
          && (entry.status !== "failed" || entry.column_matching);
        const matching = entry.column_matching;
        const table = editable ? `<select data-bulk-kind="${entry.index}" aria-label="Table for ${esc(entry.name)}">
          <option value="" disabled${entry.kind ? "" : " selected"}>Choose the table</option>
          ${[...tables].map(([kind, title]) => `<option value="${esc(kind)}"${entry.kind === kind ? " selected" : ""}>${esc(title)}</option>`).join("")}
        </select>` : esc(tables.get(entry.kind) || "—");
        const review = matching && editable
          ? ` <button type="button" class="btn btn-sm" data-bulk-columns="${entry.index}"
              aria-label="Review columns for ${esc(entry.name)}">Review columns</button>` : "";
        const dependencies = entry.depends_on.map((kind) =>
          `${tables.get(kind) || kind}${entry.existing_dependencies.includes(kind) ? " (already in company)" : ""}`).join(", ");
        return `<tr${this.notLoaded(entry) || omitted ? ' class="cell-muted"' : ""}>
          <td>${include}</td><th scope="row">${esc(entry.name)}</th>
          <td>${table}</td><td>${entry.rows}</td>
          <td>${this.columnStatus(entry)}${review}</td>
          <td>${esc(dependencies || "—")}</td>
          <td>${this.outcome(entry, dryRun)}</td>
        </tr>`;
      }).join("")}</tbody>
    </table></div>`;
  },

  columnStatus(entry) {
    const labels = {
      exact: ["Exact", "done"],
      automatic: ["Matched automatically", "info"],
      saved: ["Saved mapping", "done"],
      confirmed: ["Confirmed", "done"],
      confirmation_required: ["Needs confirmation", "waiting"],
    };
    const match = entry.missing_columns.length ? ["Missing columns", "blocked"] : labels[entry.column_matching?.status];
    return match ? UI.pill(...match) : "—";
  },

  outcome(entry, dryRun) {
    const esc = UploadColumns.escape;
    const notes = [];
    if (entry.reason) notes.push(esc(entry.reason));
    if (entry.load_after.length) notes.push(`Will load after ${entry.load_after.map(esc).join(", ")}.`);
    if (entry.destination) notes.push(`<a href="${esc(entry.destination)}">Open import screen</a>`);
    if (this.unchanged(entry)) notes.push("Already loaded — unchanged");
    if (entry.counted) {
      notes.push(this.rowCounts(entry, dryRun));
      if (entry.left_out) notes.push(`${plural(entry.left_out, "row")} left out`);
      if (entry.mapping_version) notes.push(`Mapping version ${entry.mapping_version}`);
    } else if (!dryRun && entry.left_out) {
      notes.push(`${plural(entry.left_out, "row")} left out`);
    }
    if (entry.status === "omitted") return "Left out: tick Load to include it";
    if (!notes.length) return entry.status === "ready" ? "Ready to load" : "—";
    return notes.map((note) => `<div>${note}</div>`).join("")
      + DemandView.rowReasons("Rows left out", entry.rejected)
      + DemandView.rowReasons("Warnings", entry.warnings);
  },
};
