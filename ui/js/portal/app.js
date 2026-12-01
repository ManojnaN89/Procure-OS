const PortalApp = {
  init() {
    this.host = document.getElementById("appContent");
    this.nav = document.getElementById("portalNav");
    this.logout = document.getElementById("portalLogout");
    this.logout.addEventListener("click", () => this.signOut());
    PortalAPI.onExpired = () => {
      if (this.signingOut) return;
      PortalSignIn.reset();
      this.show("Your session has ended. Sign in again to continue.");
    };
    window.addEventListener("hashchange", () => {
      if (this.signingOut || location.hash === "#appContent") return;
      this.show();
    });
    PortalAPI.restore();
    Theme.init();
    this.show();
  },

  show(message = "") {
    this.disposeInbox?.();
    this.disposeInbox = null;
    const signedIn = Boolean(PortalAPI.session);
    this.nav.hidden = !signedIn;
    this.logout.hidden = !signedIn;
    const page = document.createElement("div");
    page.className = "portal-stack";
    this.host.replaceChildren(page);
    if (!signedIn) {
      document.title = "Sign in · Supplier Portal";
      PortalSignIn.render(page, message);
    } else {
      let [route, id] = (location.hash.slice(2) || "dashboard").split("/");
      if (!["dashboard", "rfqs", "orders", "payments", "messages", "details"].includes(route)) route = "dashboard";
      try { id = id ? decodeURIComponent(id) : ""; } catch { id = ""; }
      this.nav.querySelectorAll("a").forEach((link) => {
        if (link.hash === `#/${route}`) {
          link.setAttribute("aria-current", "page");
          document.title = `${link.textContent} · Supplier Portal`;
        } else link.removeAttribute("aria-current");
      });
      if (route === "dashboard") PortalDashboard.render(page, id);
      if (route === "rfqs") PortalRFQs.render(page, id);
      if (route === "orders") PortalOrders.render(page, id);
      if (route === "payments") PortalAccount.payments(page, id);
      if (route === "messages") this.disposeInbox = this.messages(page, id);
      if (route === "details") PortalAccount.profile(page, id);
    }
    if (document.activeElement !== this.logout && !page.querySelector("dialog[open]")) this.host.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  },

  messages(page, id) {
    return Inbox.mount(page, {
      title: "Messages",
      path: "/messages",
      firstId: id,
      full: Boolean(id),
      instantSearch: true,
      recordHref: (messageId) => `#/messages/${encodeURIComponent(messageId)}`,
      backHref: "#/messages",
      backLabel: "Back to messages",
      request: (path, options) => PortalAPI.response(path, options),
    });
  },

  async signOut() {
    this.disposeInbox?.();
    this.disposeInbox = null;
    this.signingOut = true;
    this.logout.disabled = true;
    this.nav.hidden = true;
    this.host.innerHTML = UI.loadingState(2, "Signing out…");
    let message = "You’re signed out.";
    try {
      await PortalAPI.writer()("/auth/logout", "POST");
    } catch (error) {
      if (error.status !== 401) message = "Signed out on this device. The server could not confirm sign-out.";
    } finally {
      PortalAPI.clear();
      PortalSignIn.reset();
      this.signingOut = false;
      this.logout.disabled = false;
      this.show(message);
    }
  },
};

PortalApp.init();
