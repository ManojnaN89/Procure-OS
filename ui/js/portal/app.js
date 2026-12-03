const PortalApp = {
  init() {
    this.host = document.getElementById("appContent");
    this.nav = document.getElementById("portalNav");
    this.logout = document.getElementById("portalLogout");
    this.company = document.getElementById("portalCompany");
    this.identity = document.getElementById("portalIdentity");
    this.staff = document.getElementById("portalStaffSignIn");
    this.logout.addEventListener("click", () => this.signOut());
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

  show(message = "") {
    this.disposeInbox?.();
    this.disposeInbox = null;
    const orderLink = location.hash.match(/^#\/order-link\/([\w.-]+)(\/view)?$/);
    const signedIn = Boolean(PortalAPI.session) && !orderLink;
    this.nav.hidden = !signedIn || Boolean(PortalAPI.session?.order);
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
      let [route, id, tab] = (location.hash.slice(2) || "dashboard").split("/");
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
      if (route === "orders") PortalOrders.render(page, id, tab === "dispatch" ? tab : "");
      if (route === "payments") PortalAccount.payments(page, id);
      if (route === "messages") this.disposeInbox = this.messages(page, id);
      if (route === "details") PortalAccount.profile(page, id);
    }
    if (document.activeElement !== this.logout && !page.querySelector("dialog[open]")) this.host.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  },

  updateIdentity() {
    const session = PortalAPI.session;
    if (this.identitySession === session) return;
    this.identitySession = session;
    this.identity.hidden = this.company.hidden = true;
    this.company.textContent = "";
    this.contact = "";
    if (!session || session.order) return;
    PortalUI.profileDetails().then((details) => {
      if (!details || PortalAPI.session !== session) return;
      this.contact = details.contact_name || "";
      this.company.textContent = details.company_name || "";
      this.company.hidden = !details.company_name;
      this.identity.children[0].textContent = details.name || "";
      this.identity.children[1].textContent = this.contact;
      this.identity.hidden = !details.name;
      PortalDashboard.greet(this.host);
    }).catch(() => {
      if (PortalAPI.session === session) this.identitySession = null;
    });
  },

  messages(page, id) {
    const inbox = document.createElement("div");
    inbox.className = "portal-stack";
    page.append(inbox);
    const dispose = Inbox.mount(inbox, {
      title: "Messages",
      path: "/messages",
      firstId: id,
      full: Boolean(id),
      split: true,
      instantSearch: true,
      recordHref: (messageId) => `#/messages/${encodeURIComponent(messageId)}`,
      linkedDocument: ({ linked_type, linked_id }) => {
        const route = linked_type === "po" ? "orders" : linked_type === "rfq" ? "rfqs" : "";
        if (route && linked_id) return { number: linked_id, href: `#/${route}/${encodeURIComponent(linked_id)}` };
      },
      backHref: "#/messages",
      backLabel: "Back to messages",
      request: (path, options) => PortalAPI.response(path, options),
    });
    const reader = inbox.querySelector("[data-inbox-record]");
    if (!reader) return dispose;
    if (id) {
      const thread = document.createElement("div");
      thread.className = "portal-thread";
      reader.after(thread);
      void PortalUI.load(thread, "Loading related messages", () => PortalAPI.json(`/messages/${encodeURIComponent(id)}/thread`),
        (messages) => {
          if (!messages.length) { thread.replaceChildren(); return; }
          thread.innerHTML = UI.card({ title: "Related messages", body: `<ol class="portal-profile-list">${messages.map((message) =>
            `<li><div><a href="#/messages/${encodeURIComponent(message.id)}">${escapeHtml(message.subject || "(No subject)")}</a>
            <small>${PortalUI.text(message.from_addr)} · ${PortalUI.date(message.sent_at, true)}</small>
            <details><summary>Read message</summary>${Inbox.body(message.body_text, null)}</details></div></li>`).join("")}</ol>` });
        });
    }
    return dispose;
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
