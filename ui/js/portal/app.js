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
      if (route === "details") PortalAccount.profile(page);
    }
    if (document.activeElement !== this.logout && !page.querySelector("dialog[open]")) this.host.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  },

  messages(page, id) {
    const dispose = Inbox.mount(page, {
      title: "Messages",
      path: "/messages",
      firstId: id,
      request: (path, options) => PortalAPI.response(path, options),
    });

    // Inbox keeps its native dialog, heading and content between messages.
    const reader = page.querySelector(".inbox-reader");
    const heading = reader.querySelector("h2");
    const content = reader.querySelector(".inbox-reader-content");
    const template = document.createElement("template");
    template.innerHTML = UI.sidePanel({ id: "portalMessageReader", title: "Message", modal: true });
    const frame = template.content.firstElementChild;
    const close = frame.querySelector("[data-close-panel]");
    close.autofocus = true;
    close.onclick = () => reader.close();
    frame.querySelector("h2").replaceWith(heading);
    content.classList.add("suite-side-body");
    frame.querySelector(".suite-side-body").replaceWith(content);
    reader.classList.add("suite-side", "suite-side-modal");
    reader.replaceChildren(...frame.children);
    if (reader.open) close.focus({ preventScroll: true });

    const search = page.querySelector(".inbox-search");
    const input = search.querySelector("input");
    search.querySelector("button").remove();
    const filter = UI.bindSearch(input, () => search.requestSubmit());
    input.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" || event.isComposing) return;
      event.preventDefault();
      void filter.apply(event);
    });
    return () => { filter.cancel(); dispose(); };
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
