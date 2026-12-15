/**
 * Login for the app. Tokens live for the browser session (access) and in local storage (refresh), under the same keys as the
 * admin app, so signing in to one signs in to the other. Every call to the API goes through Auth.fetch, which adds the token,
 * renews it once when it has expired, and shows the login screen when there is no valid session.
 */
// shown under the company's name until it is live (the texts of block 0d, 4.1)
const STATE_BANNERS = {
  setup: "Setup: what you do here is test data. It is archived at cutover.",
  cutover: "Cutover: loading open documents. Sign-in opens at go-live.",
};

const Auth = {
  ACCESS: "p2p.access",
  REFRESH: "p2p.refresh",
  me: null,

  token() { try { return sessionStorage.getItem(this.ACCESS); } catch { return null; } },
  refreshToken() { try { return localStorage.getItem(this.REFRESH); } catch { return null; } },

  store(tokens) {
    sessionStorage.setItem(this.ACCESS, tokens.access_token);
    localStorage.setItem(this.REFRESH, tokens.refresh_token);
  },

  clear() {
    try { sessionStorage.removeItem(this.ACCESS); localStorage.removeItem(this.REFRESH); } catch { /* storage blocked */ }
    this.me = null;
  },

  async renew() {
    const refresh = this.refreshToken();
    if (!refresh) return false;
    const res = await fetch("/api/auth/refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refresh }),
    });
    if (!res.ok) return false;
    this.store(await res.json());
    return true;
  },

  /** fetch() with the login token. A 401 renews once, and if that fails shows the login screen. */
  async fetch(url, options = {}) {
    const send = () => {
      const headers = new Headers(options.headers || {});
      const token = this.token();
      if (token) headers.set("Authorization", `Bearer ${token}`);
      return fetch(url, { ...options, headers });
    };
    let res = await send();
    if (res.status === 401 && (await this.renew())) res = await send();
    if (res.status === 401) {
      this.clear();
      this.showLogin();
    }
    const method = (options.method || "GET").toUpperCase();
    if (res.ok && method !== "GET" && !/^\/api\/(ai|auth|notifications)\//.test(String(url)) && typeof Nav !== "undefined") Nav.markWritten();
    return res;
  },

  /** The company's way of running (an ERP or standalone, MRP from the ERP) changed: read it again and redraw the menu. */
  async refreshCompany() {
    const res = await this.fetch("/api/auth/me");
    if (!res.ok || !this.me) return;
    const fresh = await res.json();
    for (const key of ["has_erp", "manufactures", "mrp_from_erp"]) this.me[key] = fresh[key];
    if (typeof Nav !== "undefined") Nav.build();
  },

  /** Resolves once somebody is signed in. Shows the login screen first when nobody is. */
  async ensure() {
    if (window.location.hash.split("?")[0] === "#/invite") return this.openInvitation();
    if (this.token() || (await this.renew())) {
      // development only: the super admin, not yet switched to a user, first chooses one (dev-switch.js)
      if (typeof DevSwitch !== "undefined" && DevSwitch.isSuperAdmin()) return DevSwitch.chooseFirst();
      const res = await fetch("/api/auth/me", { headers: { Authorization: `Bearer ${this.token()}` } });
      if (res.ok) {
        this.me = await res.json();
        this.applyIdentity();
        return this.me;
      }
      this.clear();
    }
    return this.askToSignIn();
  },

  openInvitation() {
    const token = new URLSearchParams(window.location.hash.split("?")[1]).get("token") || "";
    const overlay = document.getElementById("loginOverlay");
    const card = overlay.querySelector(".login-card");
    overlay.classList.add("open");
    document.getElementById("app")?.setAttribute("inert", "");
    card.innerHTML = `
      <div class="login-brand"><div class="mark">P</div><span class="name">ProcureOS</span></div>
      <h1>Set your password</h1>
      <p data-invite-message role="status">Checking your invitation…</p>
      <form hidden data-invite-form>
        <label for="invite-password">New password</label>
        <input id="invite-password" name="password" type="password" required minlength="10"
          maxlength="1024" autocomplete="new-password" aria-describedby="invite-password-help">
        <p id="invite-password-help">Use at least 10 characters.</p>
        <label for="invite-confirm">Confirm new password</label>
        <input id="invite-confirm" type="password" required autocomplete="new-password">
        <div class="login-error" role="alert" data-invite-error></div>
        <button type="submit">Set password and sign in</button>
      </form>
      <p><a href="/">Return to ProcureOS</a></p>`;
    const message = card.querySelector("[data-invite-message]");
    const form = card.querySelector("[data-invite-form]");
    const error = card.querySelector("[data-invite-error]");
    const button = form.querySelector("button");
    const send = (action, password) => {
      const body = new FormData();
      body.set("token", token);
      if (password !== undefined) body.set("password", password);
      return fetch(`/api/auth/invite/${action}`, { method: "POST", body });
    };
    const explanation = async (res) => {
      const { detail } = await res.json().catch(() => ({}));
      return typeof detail === "string" ? detail : "This invitation cannot be used. Ask your administrator for a fresh invitation.";
    };
    if (token) {
      send("check").then(async (res) => {
        message.textContent = res.ok ? "Choose a password to activate your account." : await explanation(res);
        if (res.ok) {
          form.hidden = false;
          form.elements.password.focus();
        }
      }).catch(() => { message.textContent = "Could not check the invitation. Reload to try again."; });
    } else {
      message.textContent = "This invitation is missing its link. Open the link in your invitation email.";
    }
    form.onsubmit = async (event) => {
      event.preventDefault();
      const password = form.elements.password.value;
      error.textContent = "";
      if (password !== form.querySelector("#invite-confirm").value) {
        error.textContent = "The passwords must match.";
        return;
      }
      button.disabled = true;
      try {
        const res = await send("accept", password);
        if (!res.ok) {
          error.textContent = await explanation(res);
          if ([400, 403, 410].includes(res.status)) {
            message.textContent = error.textContent;
            form.reset();
            form.hidden = true;
          }
          return;
        }
        this.store(await res.json());
        history.replaceState(null, "", "/#/dashboard");
        window.location.reload();
      } catch {
        error.textContent = "Could not reach the server. Try again.";
      } finally {
        button.disabled = false;
      }
    };
    return new Promise(() => {});
  },

  can(...actions) {
    return !!this.me && actions.some((a) => this.me.permissions.includes(a));
  },

  initials(name) {
    return (name || "?").split(/\s+/).map((p) => p[0]).slice(0, 2).join("").toUpperCase();
  },

  applyIdentity() {
    const who = document.querySelector(".user-badge .who");
    const role = document.querySelector(".user-badge .role");
    const avatar = document.querySelector(".user-badge .avatar-circle");
    if (who) who.textContent = this.me.display_name;
    if (role) role.textContent = this.me.role;
    if (avatar) avatar.textContent = this.initials(this.me.display_name);
    const company = document.getElementById("companyName");
    // a company not yet live says so under its name (D-04, D-05)
    const banner = STATE_BANNERS[this.me.company_state];
    if (company) {
      company.innerHTML = `<i class="ti ti-building" aria-hidden="true"></i>${escapeHtml(this.me.tenant_name || "")}` +
        (banner ? ` <small class="muted" role="status">${escapeHtml(banner)}</small>` : "");
      company.title = banner || "Company";
    }
    const admin = document.getElementById("adminLink");
    if (admin) admin.style.display = this.can("admin.users", "admin.rules", "admin.settings", "audit.view", "company.cutover") ? "" : "none";
    if (typeof Nav !== "undefined") Nav.build();
  },

  showLogin() {
    const overlay = document.getElementById("loginOverlay");
    if (overlay && !overlay.classList.contains("open")) void this.askToSignIn();
  },

  askToSignIn() {
    return new Promise((resolve) => {
      const overlay = document.getElementById("loginOverlay");
      const form = document.getElementById("loginForm");
      const error = document.getElementById("loginError");
      const button = document.getElementById("loginButton");
      const password = form.elements.password;
      const passwordToggle = document.getElementById("loginPasswordToggle");
      passwordToggle.onclick = () => {
        const revealPassword = password.type === "password";
        password.type = revealPassword ? "text" : "password";
        const word = revealPassword ? "Hide" : "Show";
        passwordToggle.innerHTML = `<i class="ti ti-eye${revealPassword ? "-off" : ""}" aria-hidden="true"></i>`;
        passwordToggle.title = `${word} password`;
        passwordToggle.setAttribute("aria-label", `${word} password`);
      };
      overlay.classList.add("open");
      document.getElementById("app")?.setAttribute("inert", "");
      form.elements.email.focus({ preventScroll: true });
      form.onsubmit = async (e) => {
        e.preventDefault();
        error.textContent = "";
        button.disabled = true;
        form.setAttribute("aria-busy", "true");
        try {
          const res = await fetch("/api/auth/login", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ email: form.email.value, password: form.password.value }),
          });
          if (!res.ok) {
            // a company in cutover or suspended says why nobody may sign in now
            const said = res.status === 403 ? (await res.json().catch(() => ({}))).detail : "";
            error.textContent = res.status === 423 ? "Too many wrong passwords. Try again in 15 minutes."
              : said || "Wrong email or password.";
            return;
          }
          this.store(await res.json());
          // a new sign-in starts the app afresh, so nothing from a previous person is left on screen
          window.location.reload();
          resolve(null);
        } catch {
          error.textContent = "Sign-in could not reach the server. Try again.";
        } finally {
          button.disabled = false;
          form.removeAttribute("aria-busy");
        }
      };
    });
  },

  async signOut() {
    const refresh = this.refreshToken();
    if (refresh) {
      await fetch("/api/auth/logout", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: refresh }),
      }).catch(() => undefined);
    }
    this.clear();
    window.location.reload();
  },

  /** WebSocket address with the token in the query string (browsers cannot set headers on a WebSocket). */
  socketUrl(path) {
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    return `${proto}://${window.location.host}${path}?token=${encodeURIComponent(this.token() || "")}`;
  },
};
