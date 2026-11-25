/**
 * Setup checklist (WP2): what is left before go-live, in the order it is done.
 *
 * Every item is the server's go-live readiness check for the company's operating profile - the screen decides nothing
 * itself, it only says what to do next. Changing the profile asks a second administrator (it changes what is required).
 */
const SetupView = {
  esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  },

  badge(area) {
    if (area.applicability === "optional") return `<span class="badge badge-neutral" title="Shown, but it does not stop go-live">optional</span>`;
    return "";
  },

  state(area) {
    if (area.ok) return `<span class="badge badge-ok">done</span>`;
    if (area.blocked) return `<span class="badge badge-blocked">blocks go-live</span>`;
    return `<span class="badge badge-waiting">warning</span>`;
  },

  async render(container) {
    container.innerHTML = `
      <div class="page-header">
        <h1>Setup</h1>
        <p>What this company still has to finish before it goes live. The same checks decide whether go-live is allowed.</p>
      </div>
      <div class="panel" id="setupHead"><div class="empty-state">Loading\u2026</div></div>
      <div class="panel" id="setupBody" style="margin-top:16px;"></div>`;
    await this.load();
  },

  async load() {
    const head = document.getElementById("setupHead");
    const body = document.getElementById("setupBody");
    if (!head || !body) return;
    let data;
    try {
      data = await API.getJSON("/api/setup/checklist");
    } catch (err) {
      head.innerHTML = `<div class="empty-state">Couldn't load the checklist: ${this.esc(err.message || "the server refused")}.</div>`;
      return;
    }
    const c = data.counts || {};
    const profile = data.profile || {};
    const field = "background:var(--surface-sunken);border:1px solid var(--border);border-radius:6px;padding:6px 8px;color:var(--text-primary);font-size:12.5px;";
    head.innerHTML = `
      <div class="panel-title">${this.esc(profile.name || "Setup")}</div>
      <p class="cell-muted" style="font-size:12.5px;margin:0 0 10px;">${this.esc(profile.description || "")}</p>
      <div style="display:flex;gap:18px;flex-wrap:wrap;font-size:12.5px;margin-bottom:12px;">
        <span><strong>${c.done || 0}</strong> of ${c.areas || 0} done</span>
        <span><strong>${c.blockers || 0}</strong> blocking</span>
        <span><strong>${c.warnings || 0}</strong> warning</span>
        <span class="cell-muted">company is ${this.esc(data.state || "")}${data.ready ? " · ready" : ""}</span>
      </div>
      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;">
        <span style="font-size:12.5px;">Operating profile: <strong>${this.esc(profile.name || "")}</strong></span>
      </div>
      ${Auth.can("admin.settings") ? `
      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:10px;">
        <label for="setupProfile" style="font-size:12.5px;">Change it to</label>
        <select id="setupProfile" style="${field}">
          ${(data.profiles || []).map((p) => `<option value="${this.esc(p.code)}" ${p.code === profile.code ? "selected" : ""}>${this.esc(p.name)}</option>`).join("")}
        </select>
        <input id="setupProfileReason" placeholder="Why it changes" style="${field};min-width:180px;" />
        <div class="btn btn-sm" id="setupProfileSave">Ask another administrator</div>
      </div>
      <p class="cell-muted" style="font-size:12px;margin:6px 0 0;">Changing the profile changes what go-live requires, so another administrator approves it.</p>` : ""}`;
    body.innerHTML = (data.areas || []).map((area) => `
      <div data-area="${this.esc(area.code)}" style="padding:10px 0;border-bottom:1px solid var(--border);">
        <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:baseline;justify-content:space-between;">
          <span><strong>${this.esc(area.title)}</strong> ${this.badge(area)}</span>
          <span>${this.state(area)}</span>
        </div>
        <div class="cell-muted" style="font-size:12px;margin-top:2px;">${this.esc(area.help)}</div>
        ${(area.checks || []).flatMap((check) => (check.problems || []).map((p) => `<div style="font-size:12px;color:var(--danger-text);margin-top:4px;">${this.esc(p)}</div>`)).join("")}
        ${(area.checks || []).filter((check) => check.link && !area.ok).map((check) => `<a class="btn btn-sm" href="${this.esc(check.link)}" style="margin-top:6px;">Go there</a>`).join("")}
      </div>`).join("") || `<div class="empty-state">Nothing to set up for this profile.</div>`;
    const save = document.getElementById("setupProfileSave");
    if (save) save.addEventListener("click", () => this.changeProfile());
  },

  async changeProfile() {
    const chosen = document.getElementById("setupProfile");
    const reason = document.getElementById("setupProfileReason");
    if (!chosen || !reason) return;
    if (!reason.value.trim()) {
      reason.focus();
      return;
    }
    const res = await API.putJSON("/api/setup/operating-profile", { profile: chosen.value, reason: reason.value.trim() });
    if (!res.ok) {
      reason.value = res.data.detail || "The change was refused.";
      return;
    }
    reason.value = "";
    await this.load();
    const head = document.getElementById("setupHead");
    if (head) {
      const note = document.createElement("p");
      note.className = "cell-muted";
      note.style.fontSize = "12.5px";
      note.textContent = res.data.message || "Saved for approval: another administrator has to approve it.";
      head.appendChild(note);
    }
  },
};
