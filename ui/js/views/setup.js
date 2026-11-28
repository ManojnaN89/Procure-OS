/**
 * Setup checklist (WP2): what is left before go-live, in the order it is done.
 *
 * Every item is the server's go-live readiness check for the company's operating profile - the screen decides nothing
 * itself, it only says what to do next. Changing the profile asks a second administrator (it changes what is required).
 */
const SetupView = {
  profileMessage: "",

  esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  },

  word(value) {
    const words = String(value ?? "").replace(/_/g, " ").trim();
    return words ? words.charAt(0).toUpperCase() + words.slice(1) : "—";
  },

  /** The server's sentence without its internal decision code, "(D-03)". */
  plain(text) {
    return String(text ?? "").replace(/\s*\((?:D|DF|AT)-\d+(?:\s*R\d+)?\)/g, "").trim();
  },

  /** The same finding about many records ("SUP-001 ... not verified", "SUP-002 ... not verified") is one line with the records listed. */
  problemList(areas) {
    const found = new Map();
    for (const area of areas) {
      for (const check of area.checks || []) {
        for (const raw of check.problems || []) {
          const text = this.plain(raw);
          const match = /^([A-Z]{2,}-[\w-]+)(?:\s+\*+\w+)?\s+(.*)$/.exec(text);
          const key = match ? match[2] : text;
          if (!found.has(key)) found.set(key, []);
          found.get(key).push(match ? match[1] : "");
        }
      }
    }
    return [...found.entries()].map(([text, ids]) => {
      const named = ids.filter(Boolean);
      if (named.length < 2) return `<li>${named.length ? `${this.esc(named[0])} ` : ""}${this.esc(text)}</li>`;
      return `<li>${this.esc(plural(named.length, "record"))}: ${this.esc(text)}<details><summary class="text-xs">Which ones</summary><span class="text-xs">${named.map((id) => this.esc(id)).join(", ")}</span></details></li>`;
    }).join("");
  },

  adminGoLiveLink() {
    return '<a class="btn" href="/admin/setup" target="_blank" rel="noopener" title="Opens Company setup; choose the Go-live tab">Open admin go-live<i class="ti ti-external-link" aria-hidden="true"></i></a>';
  },

  badge(area) {
    if (area.applicability === "optional") return `<span title="Shown, but it does not stop go-live">${UI.pill("Optional", "muted", { dot: false })}</span>`;
    return "";
  },

  state(area) {
    if (area.ok) return UI.pill("Done", "done");
    if (area.blocked) return UI.pill("Blocks go-live", "blocked");
    return UI.pill("Warning", "waiting");
  },

  async render(container) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <div style="display:flex;align-items:center;gap:var(--space-2);flex-wrap:wrap;">
            <h1>Setup</h1>
            <span id="setupHeadStatus">${UI.pill("Loading", "draft")}</span>
          </div>
          <p>The setup task checklist for this operating profile. Company state, cutover and the go-live proposal stay in the Admin app.</p>
        </div>
        <div class="page-actions" id="setupActions">
          ${this.adminGoLiveLink()}
        </div>
      </div>
      <section class="card" id="setupHead">${UI.loadingState(4, "Loading the setup checklist…")}</section>
      <section class="card" id="setupBody" style="margin-top:var(--space-4);">${UI.loadingState(5, "Loading setup areas…")}</section>`;
    await this.load();
  },

  async load() {
    const head = document.getElementById("setupHead");
    const body = document.getElementById("setupBody");
    const status = document.getElementById("setupHeadStatus");
    const actions = document.getElementById("setupActions");
    if (!head || !body) return;
    let data;
    try {
      data = await API.getJSON("/api/setup/checklist");
    } catch (err) {
      if (status) status.innerHTML = UI.pill("Unavailable", "blocked");
      head.innerHTML = err && err.status === 403
        ? UI.noAccess({ what: "the setup checklist", error: err })
        : UI.errorState({
          title: "The setup checklist could not load",
          text: `${err && err.detail ? err.detail : "The server did not answer"}. Reload the page to try again.`,
        });
      body.innerHTML = "";
      return;
    }
    if (!document.body.contains(head) || !document.body.contains(body)) return;
    const c = data.counts || {};
    const profile = data.profile || {};
    const done = Number(c.done) || 0;
    const areas = Number(c.areas) || 0;
    const blockers = Number(c.blockers) || 0;
    const warnings = Number(c.warnings) || 0;
    const canChange = typeof Auth !== "undefined" && Auth.can("admin.settings");
    if (status) {
      status.innerHTML = data.ready
        ? UI.pill("Ready for go-live", "done")
        : blockers
          ? UI.pill(`${plural(blockers, "blocker")} to clear`, "blocked")
          : UI.pill(plural(warnings, "warning"), "waiting");
    }
    if (actions) {
      actions.innerHTML = `${canChange ? '<button type="submit" form="setupProfileForm" class="btn btn-primary" id="setupProfileSave">Ask another administrator</button>' : ""}
        ${this.adminGoLiveLink()}`;
    }
    head.innerHTML = `
      <div class="card-head"><div>
        <h2 class="card-title">${this.esc(profile.name || "Operating profile")}</h2>
        <p class="card-sub">${this.esc(this.plain(profile.description || ""))}</p>
      </div></div>
      <div class="card-body">
        <p style="margin:0 0 var(--space-4);"><strong>${done} of ${areas} areas done</strong> · ${blockers ? plural(blockers, "blocker") : "nothing blocks go-live"} · ${warnings ? plural(warnings, "warning") : "no warnings"} · company state: ${this.esc(this.word(data.state))}</p>
        <p class="help">This is the one setup checklist. Company state, cutover and the go-live proposal are in the Admin app's Go-live tab.</p>
        <h3 class="section-title" style="margin-top:var(--space-4);">Company profile</h3>
        ${canChange ? `
          <form id="setupProfileForm" style="margin-top:var(--space-4);" novalidate>
            <div class="form-grid">
              <label>Change it to<select id="setupProfile">${(data.profiles || []).map((p) => `<option value="${this.esc(p.code)}"${p.code === profile.code ? " selected" : ""}>${this.esc(p.name)}</option>`).join("")}</select></label>
              <label>Why the profile changes<input id="setupProfileReason" placeholder="Why it changes" required></label>
            </div>
            <p class="help" style="margin:var(--space-2) 0 0;">Changing the profile changes what go-live requires, so another administrator approves it.</p>
            <div id="setupProfileError" class="field-error" role="alert" style="margin-top:var(--space-2);"></div>
            <div id="setupProfileSuccess" class="help" role="status" style="margin-top:var(--space-2);"></div>
          </form>` : `
          <dl class="facts" style="margin-top:var(--space-4);">
            <div><dt>Change it to</dt><dd>${this.esc(profile.name || "—")}</dd></div>
            <div><dt>Why the profile changes</dt><dd>—</dd></div>
          </dl>
          <p class="help" style="margin:var(--space-2) 0 0;">Only an administrator changes the company profile.</p>`}
      </div>`;
    body.innerHTML = `
      <div class="card-head"><div>
        <h2 class="card-title">Setup checklist</h2>
        <p class="card-sub">Work from top to bottom. A blocking area must be cleared before go-live; an optional area does not stop it.</p>
      </div></div>
      <div class="card-body">${(data.areas || []).map((area) => `
        <div data-area="${this.esc(area.code)}" style="padding:var(--space-3) 0;border-bottom:1px solid var(--color-border);">
          <div style="display:flex;flex-wrap:wrap;gap:var(--space-2);align-items:baseline;justify-content:space-between;">
            <span><strong>${this.esc(area.title)}</strong> ${this.badge(area)}</span>
            <span>${this.state(area)}</span>
          </div>
          <p class="help" style="margin:var(--space-1) 0 0;">${this.esc(this.plain(area.help))}</p>
          ${(area.checks || []).some((check) => (check.problems || []).length)
            ? `<ul class="field-error" style="margin:var(--space-2) 0 0;padding-left:var(--space-4);">${this.problemList([area])}</ul>`
            : ""}
          ${(area.checks || []).some((check) => check.link && !area.ok)
            ? `<div class="btn-row" style="margin-top:var(--space-2);">${(area.checks || []).filter((check) => check.link && !area.ok).map((check) => `<a class="btn btn-sm" href="${this.esc(check.link)}">Go to ${this.esc(check.title || area.title)}</a>`).join("")}</div>`
            : ""}
        </div>`).join("") || UI.emptyState({
          title: "Nothing to set up for this profile",
          text: "The checklist has no areas for this operating profile.",
          icon: "ti-list-check",
          compact: true,
        })}</div>`;
    const form = document.getElementById("setupProfileForm");
    if (form) form.addEventListener("submit", (event) => { event.preventDefault(); this.changeProfile(); });
    if (this.profileMessage) {
      const note = document.getElementById("setupProfileSuccess");
      if (note) note.textContent = this.profileMessage;
      this.profileMessage = "";
    }
  },

  async changeProfile() {
    const chosen = document.getElementById("setupProfile");
    const reason = document.getElementById("setupProfileReason");
    const error = document.getElementById("setupProfileError");
    const button = document.getElementById("setupProfileSave");
    if (!chosen || !reason || !error || !button || button.disabled) return;
    error.textContent = "";
    reason.removeAttribute("aria-invalid");
    if (!reason.value.trim()) {
      error.textContent = "Write why the operating profile changes.";
      reason.setAttribute("aria-invalid", "true");
      reason.focus();
      return;
    }
    button.disabled = true;
    button.setAttribute("aria-busy", "true");
    let res;
    try {
      res = await API.putJSON("/api/setup/operating-profile", { profile: chosen.value, reason: reason.value.trim() });
    } catch {
      res = { ok: false, data: { detail: "The server could not be reached. Nothing was changed." } };
    }
    if (!document.body.contains(button)) return;
    if (!res.ok) {
      error.textContent = res.data.detail || "The change was refused.";
      reason.setAttribute("aria-invalid", "true");
      button.disabled = false;
      button.removeAttribute("aria-busy");
      return;
    }
    this.profileMessage = res.data.message || "Saved for approval: another administrator has to approve it.";
    await this.load();
    const status = document.getElementById("setupHeadStatus");
    if (status) status.innerHTML = UI.pill("Profile change waiting", "waiting");
  },
};
