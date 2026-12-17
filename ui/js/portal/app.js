const PortalApp = {
  routes: { dashboard: "Dashboard", rfqs: "RFQs", orders: "Orders", payments: "Payments", messages: "Messages", company: "Company" },

  init() {
    this.shell = document.getElementById("portalShell");
    this.host = document.getElementById("appContent");
    this.nav = document.getElementById("portalNav");
    this.logout = document.getElementById("portalLogout");
    this.company = document.getElementById("portalCompany");
    this.buyer = document.getElementById("portalBuyer");
    this.identity = document.getElementById("portalIdentity");
    this.staff = document.getElementById("portalStaffSignIn");
    this.bell = document.getElementById("portalBell");
    this.logout.addEventListener("click", () => this.signOut());
    this.bindBell();
    PortalAPI.onExpired = (session) => {
      if (this.signingOut) return;
      PortalSignIn.reset();
      this.show(session?.order ? "Your session has ended. Reopen the link in your order email."
        : "Your session has ended. Sign in again to continue.");
    };
    window.addEventListener("hashchange", () => {
      if (this.signingOut || location.hash === "#appContent") return;
      this.show();
    });
    PortalAPI.restore();
    Theme.init();
    this.show();
  },

  bindBell() {
    const button = document.getElementById("portalBellBtn");
    const box = document.getElementById("portalBellBox");
    const close = () => { box.hidden = true; button.setAttribute("aria-expanded", "false"); };
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      box.hidden = !box.hidden;
      button.setAttribute("aria-expanded", String(!box.hidden));
      if (!box.hidden) PortalWork.get().catch(() => {});
    });
    box.addEventListener("click", (event) => { if (event.target.closest("a")) close(); });
    document.addEventListener("click", (event) => { if (!this.bell.contains(event.target)) close(); });
    document.addEventListener("keydown", (event) => { if (event.key === "Escape") close(); });
  },

  show(message = "") {
    const orderLink = location.hash.match(/^#\/order-link\/([\w.-]+)(\/view)?$/);
    const signedIn = Boolean(PortalAPI.session) && !orderLink;
    const menu = signedIn && !PortalAPI.session?.order;
    this.shell.dataset.nav = menu ? "on" : "off";
    this.nav.hidden = !menu;
    this.bell.hidden = !menu;
    this.logout.hidden = !signedIn;
    this.staff.hidden = signedIn;
    this.updateIdentity();
    const page = document.createElement("div");
    page.className = "portal-stack";
    this.host.replaceChildren(page);
    if (orderLink) {
      document.title = "Open your purchase order · Supplier Portal";
      PortalSignIn.renderOrderLink(page, orderLink[1], Boolean(orderLink[2]));
    } else if (signedIn && PortalAPI.session.order) {
      document.title = "Purchase order · Supplier Portal";
      PortalOrders.linkDetail(page, PortalAPI.session.order, PortalAPI.session.view);
    } else if (!signedIn) {
      document.title = "Sign in · Supplier Portal";
      PortalSignIn.render(page, message);
    } else {
      let [route, first = "", second = ""] = (location.hash.slice(2) || "dashboard").split("/");
      if (route === "details") route = "company";
      if (!Object.hasOwn(this.routes, route)) route = "dashboard";
      const decode = (value) => { try { return decodeURIComponent(value); } catch { return ""; } };
      [first, second] = [decode(first), decode(second)];
      this.nav.querySelectorAll("[data-route]").forEach((link) => {
        const on = link.dataset.route === route;
        link.classList.toggle("active", on);
        if (on) link.setAttribute("aria-current", "page");
        else link.removeAttribute("aria-current");
      });
      document.title = `${this.routes[route]} · Supplier Portal`;
      PortalWork.invalidate();
      ({
        dashboard: () => PortalDashboard.render(page),
        rfqs: () => PortalRFQs.render(page, first),
        orders: () => PortalOrders.render(page, first, second),
        payments: () => PortalPayments.render(page, first),
        messages: () => PortalMessages.render(page, first),
        company: () => PortalCompany.render(page, first),
      })[route]();
      PortalWork.get().catch(() => {});
    }
    if (!page.querySelector("dialog[open]")) this.host.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  },

  updateIdentity() {
    const session = PortalAPI.session;
    if (this.identitySession === session) return;
    this.identitySession = session;
    this.identity.hidden = this.company.hidden = this.buyer.hidden = true;
    this.company.textContent = this.buyer.textContent = "";
    this.contact = "";
    if (!session || session.order) return;
    PortalUI.profileDetails().then((details) => {
      if (!details || PortalAPI.session !== session) return;
      this.contact = details.contact_name || "";
      this.company.textContent = details.name || "";
      this.company.hidden = !details.name;
      this.buyer.textContent = details.company_name || "";
      this.buyer.hidden = !details.company_name;
      this.identity.firstElementChild.textContent = this.contact;
      this.identity.hidden = !this.contact;
    }).catch(() => {
      if (PortalAPI.session === session) this.identitySession = null;
    });
  },

  async signOut() {
    this.signingOut = true;
    this.logout.disabled = true;
    this.nav.hidden = true;
    this.bell.hidden = true;
    this.host.innerHTML = UI.loadingState(2, "Signing out…");
    let message = "You’re signed out.";
    try {
      await PortalAPI.writer()("/auth/logout", "POST");
    } catch (error) {
      if (error.status !== 401) message = "Signed out on this device. The server could not confirm sign-out.";
    } finally {
      PortalAPI.clear();
      PortalSignIn.reset();
      PortalWork.invalidate();
      this.signingOut = false;
      this.logout.disabled = false;
      this.show(message);
    }
  },
};

PortalApp.init();
