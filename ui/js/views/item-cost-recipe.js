/**
 * The "Cost recipe" tab of an item record: what the item's price is made of (1 to 4 cost drivers with a share each, plus a
 * fixed share, 100 in all). Shows the recipe in force, an open AI proposal to confirm or edit, and the history, and lets a
 * buyer or administrator propose, edit and confirm. The server (GET/POST /api/cost-recipes/item/{code}[/propose|/confirm],
 * platform/cost_recipe_api.py) is the authority; `problems` here only mirrors formulas/cost_recipe.py so the form can say
 * what is wrong before it is sent. Mounted by items.js (`ItemCostRecipe.tab`, `ItemCostRecipe.mount`).
 */
const ItemCostRecipe = {
  MAX_DRIVERS: 4,
  NAME_MAX: 60,
  READ: ["rfq.create", "rfq.send", "po.approve", "contract.manage", "contract.activate"],
  WRITE: ["rfq.create", "admin.rules"],

  canView() {
    return Auth.can(...this.READ, ...this.WRITE);
  },

  canEdit() {
    return Auth.can(...this.WRITE);
  },

  /** The tab for the item page: a host the recipe is drawn into once it has loaded. */
  tab(item) {
    if (!this.canView()) return null;
    return { key: "recipe", label: "Cost recipe",
      html: `<div class="icr" data-icr="${escapeHtml(item.code)}">${UI.loadingState(3, "Loading the cost recipe.")}</div>` };
  },

  // ---- the check, as formulas/cost_recipe.py problems() (shares are kept as text and counted in tenths)

  /** A share written as text to tenths, or null when it is not a number or has more than one decimal. */
  tenths(text) {
    const match = /^(\d+)(?:\.(\d*))?$/.exec(String(text ?? "").trim());
    if (!match) return NaN;
    const fraction = (match[2] || "").replace(/0+$/, "");
    if (fraction.length > 1) return null;
    return Number(match[1]) * 10 + Number(fraction || 0);
  },

  cleanName(name) {
    return String(name ?? "").split(/\s+/).filter(Boolean).join(" ");
  },

  /** Why a recipe cannot stand (empty when it can); `rows` are {name, share} with the share as typed. */
  problems(rows, fixed) {
    const out = [];
    if (rows.length < 1 || rows.length > this.MAX_DRIVERS) out.push(`a recipe has 1 to ${this.MAX_DRIVERS} cost drivers, not ${rows.length}`);
    const names = rows.map((row) => this.cleanName(row.name).toLowerCase());
    if (names.some((name) => !name || name.length > this.NAME_MAX)) out.push(`every driver needs a name of up to ${this.NAME_MAX} characters`);
    if (new Set(names).size !== names.length) out.push("a driver is named twice");
    for (const row of rows) {
      const shares = this.tenths(row.share);
      if (shares === null) out.push(`${this.cleanName(row.name)}: the share has at most one decimal`);
      else if (Number.isNaN(shares) || shares < 10 || shares > 950) out.push(`${this.cleanName(row.name)}: the share must be between 1 and 95`);
    }
    const fixedTenths = this.tenths(fixed);
    if (fixedTenths === null || Number.isNaN(fixedTenths) || fixedTenths >= 1000) out.push("the fixed share is from 0 to under 100, with at most one decimal");
    else if (this.total(rows, fixed) !== 1000) out.push("the driver shares and the fixed share must add up to 100");
    return out;
  },

  /** The shares and the fixed share added, in tenths (an unreadable one counts as nothing). */
  total(rows, fixed) {
    return [...rows.map((row) => row.share), fixed].reduce((sum, text) => {
      const value = this.tenths(text);
      return sum + (Number.isFinite(value) ? value : 0);
    }, 0);
  },

  totalWords(rows, fixed) {
    return (this.total(rows, fixed) / 10).toFixed(1).replace(/\.0$/, "");
  },

  // ---- the draft being edited: {rows: [{name, share}], fixed, from, reason}

  draftFrom(recipe, today) {
    const rows = (recipe?.drivers || []).map((d) => ({ name: d.name, share: this.share(d.share) }));
    return { rows: rows.length ? rows : [{ name: "", share: "" }], fixed: recipe ? this.share(recipe.fixed_share) : "", from: today, reason: "" };
  },

  /** Adds an empty driver; false when there are already as many as a recipe may have. */
  addRow(draft) {
    if (draft.rows.length >= this.MAX_DRIVERS) return false;
    draft.rows.push({ name: "", share: "" });
    return true;
  },

  removeRow(draft, index) {
    if (draft.rows.length > 1) draft.rows.splice(index, 1);
  },

  /** What the form may be saved with: the check's words, and the date (today or later). */
  formProblems(draft, today) {
    const out = this.problems(draft.rows, draft.fixed);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(draft.from || "")) out.push("give the date the recipe starts");
    else if (draft.from < today) out.push("a recipe starts today or later");
    return out;
  },

  /** "12.50" as "12.5", "40.0" as "40". */
  share(value) {
    const text = String(value ?? "");
    return /^\d+\.\d+$/.test(text) ? text.replace(/0+$/, "").replace(/\.$/, "") : text;
  },

  // ---- drawing

  render(host, state) {
    const { data, draft, busy, error } = state;
    if (draft) {
      host.innerHTML = this.formHtml(state);
      return;
    }
    const edit = this.canEdit();
    const parts = [this.inForceHtml(data, edit, busy)];
    if (data.proposed) parts.push(this.proposalHtml(data.proposed, edit, busy));
    parts.push(this.historyHtml(data.history));
    host.innerHTML = `${error ? this.errorHtml(error) : ""}${parts.join("")}`;
    for (const table of host.querySelectorAll("[data-icr-table]")) UI.bindTable(table);
  },

  errorHtml(message) {
    return `<div class="icr-error" role="alert">${escapeHtml(message)}</div>`;
  },

  driversTable(recipe, { reasons = false } = {}) {
    const rows = recipe.drivers.map((d) => `<tr><td>${escapeHtml(d.name)}</td><td class="icr-num">${escapeHtml(this.share(d.share))}%</td>${
      reasons ? `<td class="icr-reason">${escapeHtml(d.reason || "")}</td>` : ""}</tr>`).join("");
    const span = reasons ? "<td></td>" : "";
    return `<table class="icr-table"><thead><tr><th>Driver</th><th class="icr-num">Share</th>${reasons ? "<th>Why</th>" : ""}</tr></thead><tbody>${rows}
      <tr><td>Fixed</td><td class="icr-num">${escapeHtml(this.share(recipe.fixed_share))}%</td>${span}</tr></tbody></table>`;
  },

  facts(recipe) {
    const own = recipe.scope === "item";
    const by = recipe.decided_by || recipe.confirmed_by;
    return [
      `Version ${escapeHtml(recipe.version)}`,
      `From ${UI.date(recipe.effective_from)}`,
      recipe.effective_to ? `to ${UI.date(recipe.effective_to)}` : "",
      recipe.source === "ai" ? "AI" : "Person",
      by ? `Confirmed by ${escapeHtml(by)}` : "",
      own ? "" : `Category ${escapeHtml(recipe.code)}`,
    ].filter(Boolean).join(" · ");
  },

  button(label, act, { primary = false, disabled = false, from = "" } = {}) {
    return `<button type="button" class="btn btn-sm${primary ? " btn-primary" : ""}" data-icr-act="${act}"${from ? ` data-from="${from}"` : ""}${
      disabled ? " disabled" : ""}>${label}</button>`;
  },

  inForceHtml(data, edit, busy) {
    const recipe = data.in_force;
    const actions = [];
    if (edit && recipe) actions.push(this.button("Edit", "edit", { disabled: busy, from: "in-force" }));
    if (edit && !data.proposed) actions.push(this.button("Propose with AI", "propose", { primary: !recipe, disabled: busy }));
    if (edit && !recipe) actions.push(this.button("Add recipe", "edit", { disabled: busy }));
    return `<section class="icr-block" data-icr-block="in-force">
      <header><h3>In force</h3>${recipe ? `<span class="icr-facts">${this.facts(recipe)}</span>` : ""}
        <span class="icr-actions">${actions.join("")}</span></header>
      ${recipe ? this.driversTable(recipe) : UI.recordEmpty("No recipe")}
    </section>`;
  },

  proposalHtml(proposal, edit, busy) {
    const actions = edit ? this.button("Edit", "edit", { disabled: busy, from: "proposal" }) + this.button("Confirm", "confirm", { primary: true, disabled: busy }) : "";
    return `<section class="icr-block" data-icr-block="proposal">
      <header><h3>Proposed</h3>${UI.pill("AI", "ai", { dot: false })}<span class="icr-facts">Version ${escapeHtml(proposal.version)}</span>
        <span class="icr-actions">${actions}</span></header>
      ${this.driversTable(proposal, { reasons: true })}
    </section>`;
  },

  historyHtml(history) {
    if (!history?.length) return "";
    const table = UI.dataTable({ label: "Recipe history", empty: "—",
      columns: [{ key: "version", label: "Version", numeric: true }, { key: "from", label: "From" }, { key: "to", label: "To" },
        { key: "source", label: "Source" }, { key: "drivers", label: "Drivers" }],
      rows: history.map((r) => ({ key: r.id, cells: {
        version: escapeHtml(r.version), from: UI.date(r.effective_from), to: UI.date(r.effective_to),
        source: r.source === "ai" ? "AI" : "Person",
        drivers: escapeHtml(r.drivers.map((d) => `${d.name} ${this.share(d.share)}%`).concat(`Fixed ${this.share(r.fixed_share)}%`).join(", ")),
      } })) });
    return `<details class="icr-history" data-icr-block="history"><summary>History (${history.length})</summary><div data-icr-table>${table}</div></details>`;
  },

  rowHtml(row, index, only) {
    const esc = escapeHtml;
    return `<div class="icr-row" data-icr-row="${index}">
      <input type="text" value="${esc(row.name)}" maxlength="${this.NAME_MAX * 2}" aria-label="Driver ${index + 1}" data-icr-field="name">
      <input type="text" inputmode="decimal" class="icr-num" value="${esc(row.share)}" aria-label="Share of driver ${index + 1}, percent" data-icr-field="share">
      <span class="icr-unit">%</span>
      <button type="button" class="btn btn-ghost btn-sm" data-icr-act="remove" data-index="${index}" aria-label="Remove driver ${index + 1}"${only ? " disabled" : ""}>
        <i class="ti ti-x" aria-hidden="true"></i></button>
    </div>`;
  },

  /** The live total and the check's words under the form; redrawn on every key without touching the inputs. */
  statusHtml(draft, today) {
    const problems = this.formProblems(draft, today);
    const total = this.totalWords(draft.rows, draft.fixed);
    return `<div class="icr-total ${total === "100" ? "is-ok" : "is-off"}" data-icr-total>Total <b>${escapeHtml(total)}</b> of 100</div>${
      problems.length ? `<ul class="icr-problems" role="alert">${problems.map((p) => `<li>${escapeHtml(p)}</li>`).join("")}</ul>` : ""}`;
  },

  formHtml(state) {
    const { draft, busy, error, today } = state;
    const full = draft.rows.length >= this.MAX_DRIVERS;
    const blocked = this.formProblems(draft, today).length > 0;
    return `<form class="icr-form" data-icr-form novalidate>
      ${error ? this.errorHtml(error) : ""}
      <div class="icr-head"><span>Driver</span><span class="icr-num">Share</span></div>
      ${draft.rows.map((row, index) => this.rowHtml(row, index, draft.rows.length === 1)).join("")}
      <div class="icr-add">${this.button("Add driver", "add", { disabled: full })}</div>
      <div class="icr-row icr-fixed"><span>Fixed</span>
        <input type="text" inputmode="decimal" class="icr-num" value="${escapeHtml(draft.fixed)}" aria-label="Fixed share, percent" data-icr-field="fixed">
        <span class="icr-unit">%</span></div>
      <div class="icr-meta">
        <label>Starts <input type="date" value="${escapeHtml(draft.from)}" min="${escapeHtml(today)}" data-icr-field="from"></label>
        <label>Reason <input type="text" value="${escapeHtml(draft.reason)}" maxlength="500" data-icr-field="reason"></label>
      </div>
      <div data-icr-status>${this.statusHtml(draft, today)}</div>
      <div class="icr-buttons">${this.button("Cancel", "cancel", { disabled: busy })}
        <button type="submit" class="btn btn-sm btn-primary" data-icr-save${blocked || busy ? " disabled" : ""}>Confirm recipe</button></div>
    </form>`;
  },

  // ---- wiring

  async mount(root, code) {
    const host = root.querySelector?.("[data-icr]");
    if (!host) return null;
    const state = { code, data: null, draft: null, busy: false, error: "", today: businessToday() };
    const base = `/api/cost-recipes/item/${encodeURIComponent(code)}`;
    const draw = () => { if (host.isConnected) this.render(host, state); };
    const run = async (path, body) => {
      state.busy = true;
      state.error = "";
      draw();
      const { ok, data } = await API.postJSON(`${base}/${path}`, body);
      state.busy = false;
      if (ok) {
        state.data = data;
        state.draft = null;
        UI.toast(path === "propose" ? "Recipe proposed" : "Recipe confirmed", "success");
      } else {
        state.error = typeof data?.detail === "string" ? data.detail : "The recipe could not be saved.";
      }
      draw();
    };
    this.wire(host, state, draw, run);
    try {
      state.data = await API.getJSON(base);
    } catch (error) {
      if (host.isConnected) host.innerHTML = error.status === 403 ? UI.noAccess({ what: "the cost recipe", error }) :
        UI.errorState({ title: "The cost recipe could not load" });
      return null;
    }
    draw();
    return state;
  },

  wire(host, state, draw, run) {
    const read = () => {
      const form = host.querySelector("[data-icr-form]");
      if (!form || !state.draft) return;
      const rows = [...form.querySelectorAll("[data-icr-row]")];
      state.draft.rows = rows.map((row) => ({ name: row.querySelector('[data-icr-field="name"]').value, share: row.querySelector('[data-icr-field="share"]').value }));
      for (const field of ["fixed", "from", "reason"]) state.draft[field] = form.querySelector(`[data-icr-field="${field}"]`).value;
    };
    host.addEventListener("input", (event) => {
      if (!state.draft || !event.target.closest("[data-icr-field]")) return;
      read();
      host.querySelector("[data-icr-status]").innerHTML = this.statusHtml(state.draft, state.today);
      host.querySelector("[data-icr-save]").disabled = this.formProblems(state.draft, state.today).length > 0;
      host.querySelector('[data-icr-act="add"]').disabled = state.draft.rows.length >= this.MAX_DRIVERS;
    });
    host.addEventListener("submit", (event) => {
      event.preventDefault();
      read();
      if (state.busy || this.formProblems(state.draft, state.today).length) return;
      const { rows, fixed, from, reason } = state.draft;
      run("confirm", { drivers: rows.map((r) => ({ name: this.cleanName(r.name), share: r.share.trim() })), fixed_share: fixed.trim(),
        effective_from: from, reason: reason.trim() });
    });
    host.addEventListener("click", (event) => {
      const button = event.target.closest("[data-icr-act]");
      if (!button || button.disabled || state.busy) return;
      read();
      const act = button.dataset.icrAct;
      if (act === "propose") run("propose", {});
      else if (act === "confirm") run("confirm", {});
      else if (act === "edit") {
        state.draft = this.draftFrom(button.dataset.from === "proposal" ? state.data.proposed : state.data.in_force, state.today);
        state.error = "";
        draw();
      } else if (act === "cancel") {
        state.draft = null;
        state.error = "";
        draw();
      } else if (act === "add") {
        if (this.addRow(state.draft)) draw();
        host.querySelectorAll('[data-icr-field="name"]')[state.draft.rows.length - 1]?.focus();
      } else if (act === "remove") {
        this.removeRow(state.draft, Number(button.dataset.index));
        draw();
      }
    });
  },
};
