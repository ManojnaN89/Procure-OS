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
            <h1>Setup &amp; Readiness</h1>
            <span id="setupHeadStatus">${UI.pill("Loading", "draft")}</span>
          </div>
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
      <div class="card-head"><h2 class="card-title">${this.esc(profile.name || "Operating profile")}</h2></div>
      <div class="card-body">
        ${UI.kpiStrip([{ label: "Complete", value: `${done} / ${areas}` }, { label: "Blockers", value: blockers },
          { label: "Warnings", value: warnings }, { label: "Company state", value: this.word(data.state) }], "Readiness")}
        <h3 class="section-title" style="margin-top:var(--space-4);">Company Profile</h3>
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
    body.innerHTML = UI.card({ title: "Setup checklist", body: UI.dataTable({
      label: "Setup checklist", empty: "No checks for this profile", minWidth: 605,
      columns: [{ key: "item", label: "Item" }, { key: "state", label: "State" },
        { key: "owner", label: "Owner" }, { key: "findings", label: "Findings", sort: false },
        { key: "actions", label: "", sort: false }],
      rows: (data.areas || []).map((area) => {
        const links = (area.checks || []).filter((check) => check.link && !area.ok);
        const findings = this.problemList([area]);
        return {
          key: area.code,
          cells: {
            item: UI.tableText(area.title) + (area.applicability === "optional" ? ' <span class="cell-muted">Optional</span>' : ""),
            state: this.state(area),
            owner: this.esc(area.owner_name || area.owner || "—"),
            findings: findings ? UI.whyDrawer(`<ul>${findings}</ul>`) : "—",
            actions: links.length === 1
              ? `<a class="btn btn-sm" href="${this.esc(links[0].link)}" aria-label="Fix ${this.esc(area.title)}">Fix</a>`
              : links.length ? `<details><summary class="btn btn-sm">Fix</summary><ul>${links.map((check) =>
                `<li><a href="${this.esc(check.link)}">${this.esc(check.title || area.title)}</a></li>`).join("")}</ul></details>` : "",
          },
        };
      }),
    }) });
    UI.bindTable(body.querySelector(".suite-table-scroll"));
    UI.bindWhy(body);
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
