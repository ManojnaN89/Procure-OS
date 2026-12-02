/**
 * Development and demo only (backend: platform/dev_switch.py; remove before release). The super admin's company and
 * user switcher in the top bar, and the first "choose a company and a user" step after its sign-in. It shows only for a
 * session the super admin opened (the token says so), so nobody else sees it or calls its API.
 */
const DevSwitch = {
  claims() {
    const token = Auth.token();
    if (!token) return null;
    try {
      return JSON.parse(atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/")));
    } catch {
      return null;
    }
  },

  /** Signed in as the super admin itself, not yet switched to a user. */
  isSuperAdmin() { return this.claims()?.kind === "superadmin"; },
  isSwitched() { return this.claims()?.via === "superadmin"; },

  async get(path) {
    const res = await Auth.fetch(path);
    if (!res.ok) throw new Error(`${path} (${res.status})`);
    return res.json();
  },

  async switchTo(tenant, userId) {
    const res = await Auth.fetch("/api/dev/switch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tenant, user_id: Number(userId) }),
    });
    if (!res.ok) return false;
    Auth.store(await res.json());
    // a new person starts the app afresh, on their own home page
    history.replaceState(null, "", "#/dashboard");
    window.location.reload();
    return true;
  },

  /** Fills the two lists; the user list follows the company chosen. */
  async fill(companySel, userSel, current) {
    const data = await this.get("/api/dev/companies");
    companySel.innerHTML = (current ? "" : `<option value="">Choose a company</option>`)
      + data.companies.map((c) => `<option value="${escapeHtml(c.slug)}">${escapeHtml(c.name)}</option>`).join("");
    if (current) companySel.value = current.tenant;
    const loadUsers = async () => {
      const people = companySel.value
        ? await this.get(`/api/dev/companies/${encodeURIComponent(companySel.value)}/users`)
        : [];
      userSel.innerHTML = `<option value="">Choose a user</option>`
        + people.map((p) => `<option value="${p.user_id}">${escapeHtml(p.name)} — ${escapeHtml(p.title || p.role)}</option>`).join("");
      if (current && companySel.value === current.tenant) userSel.value = String(current.user_id);
    };
    companySel.addEventListener("change", loadUsers);
    await loadUsers();
  },

  /** The switcher in the top bar, for a session the super admin switched into. Picking a user switches at once. */
  async mount() {
    if (!this.isSwitched()) return;
    const anchor = document.getElementById("companyName");
    if (!anchor) return;
    const box = document.createElement("span");
    box.className = "dev-switch";
    box.innerHTML = `<select id="devCompany" aria-label="Switch company"></select><select id="devUser" aria-label="Switch user"></select>
      <button type="button" class="btn btn-sm" data-platform-clients>Clients</button>`;
    anchor.parentNode.insertBefore(box, anchor);
    // the company select already names the company: the label beside it is hidden so the two cannot overlap
    anchor.parentNode.classList.add("has-dev-switch");
    const [companySel, userSel] = box.querySelectorAll("select");
    box.querySelector("[data-platform-clients]").onclick = () => this.openPlatformSignIn();
    if (window.location.hash === "#/clients") this.openPlatformSignIn();
    const claims = this.claims();
    try {
      await this.fill(companySel, userSel, { tenant: claims.tenant, user_id: claims.sub });
    } catch {
      box.remove();
      return;
    }
    userSel.addEventListener("change", () => {
      if (userSel.value) this.switchTo(companySel.value, userSel.value);
    });
  },

  openPlatformSignIn() {
    const overlay = document.getElementById("loginOverlay");
    const original = overlay.querySelector(".login-card");
    const card = document.createElement("div");
    card.className = original.className;
    card.innerHTML = `
      <div class="login-brand"><div class="mark">P</div><span class="name">ProcureOS</span></div>
      <h1>Open Clients</h1>
      <form>
        <label for="platform-password">Super admin password</label>
        <input id="platform-password" name="password" type="password" autocomplete="current-password" required>
        <div class="login-error" role="alert"></div>
        <button type="submit">Open Clients</button>
        <button type="button" data-cancel>Cancel</button>
      </form>`;
    original.replaceWith(card);
    overlay.classList.add("open");
    const app = document.getElementById("app");
    app?.setAttribute("inert", "");
    const form = card.querySelector("form");
    const error = card.querySelector(".login-error");
    const submit = form.querySelector('[type="submit"]');
    form.elements.password.focus();
    form.querySelector("[data-cancel]").onclick = () => {
      card.replaceWith(original);
      overlay.classList.remove("open");
      app?.removeAttribute("inert");
      if (window.location.hash === "#/clients") Router.go("dashboard");
    };
    form.onsubmit = async (event) => {
      event.preventDefault();
      submit.disabled = true;
      error.textContent = "";
      try {
        const res = await Auth.fetch("/api/clients/session", { method: "POST", body: new FormData(form) });
        if (!res.ok) throw await API.failure("/api/clients/session", res);
        Auth.store(await res.json());
        history.replaceState(null, "", "#/clients");
        window.location.reload();
      } catch (failure) {
        error.textContent = failure.detail || "Could not open Clients. Try again.";
      } finally {
        submit.disabled = false;
      }
    };
  },

  async openClients() {
    const overlay = document.getElementById("loginOverlay");
    const card = overlay.querySelector(".login-card");
    try {
      await import("/js/views/clients.js");
      globalThis.ClientsView.show(overlay, card);
    } catch {
      const message = document.createElement("p");
      message.textContent = "Could not open Clients. Reload to try again.";
      card.append(message);
    }
  },

  /** After the super admin's first sign-in: choose a company and a user. Never resolves; the page reloads as that user. */
  chooseFirst() {
    const overlay = document.getElementById("loginOverlay");
    overlay.querySelector(".login-card").innerHTML = `
      <div class="login-brand"><div class="mark">P</div><span class="name">ProcureOS</span></div>
      <h1>Choose a company and a user</h1>
      <p>Development super admin: you work as the user you choose, with exactly their rights.</p>
      <p><a href="#/clients" data-clients-link>Clients</a></p>
      <form id="devChooseForm">
        <label for="devCompany">Company</label>
        <select id="devCompany" required></select>
        <label for="devUser">User</label>
        <select id="devUser" required></select>
        <div class="login-error" id="devChooseError" role="alert"></div>
        <button type="submit">Open as this user</button>
      </form>`;
    overlay.classList.add("open");
    const link = overlay.querySelector("[data-clients-link]");
    link.onclick = (event) => {
      event.preventDefault();
      history.replaceState(null, "", "#/clients");
      void this.openClients();
    };
    if (window.location.hash === "#/clients") void this.openClients();
    const form = document.getElementById("devChooseForm");
    const error = document.getElementById("devChooseError");
    this.fill(form.querySelector("#devCompany"), form.querySelector("#devUser"), null).catch(() => {
      error.textContent = "Could not list the companies.";
    });
    form.onsubmit = async (e) => {
      e.preventDefault();
      error.textContent = "";
      if (!(await this.switchTo(form.devCompany.value, form.devUser.value))) error.textContent = "Could not switch to this user.";
    };
    return new Promise(() => {});
  },
};
