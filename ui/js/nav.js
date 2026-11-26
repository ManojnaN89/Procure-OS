/**
 * The menu: "My workspaces" (the few screens the person's roles use every day) and, under "More", every other screen
 * the role may open, grouped Home · Plan · Stores · Buy · Approvals · Pay · Masters · Admin. Each screen sits in exactly
 * one place.
 *
 * The items live in one catalog in index.html (so a screen's name is written once, where the screen is declared); this
 * arranges the ones the person's role allows, and leaves out a group with nothing in it.
 * A role sees only what it uses: auth.js has already hidden every item whose data-needs this person does not hold, and
 * this never shows a hidden one. Nothing is copied, so signing in again or switching user simply re-arranges the same
 * items.
 */
const Nav = {
  SECTIONS: ["Home", "Plan", "Stores", "Buy", "Approvals", "Pay", "Masters", "Admin"],
  SECTION_TITLES: {
    Home: "Home", Plan: "Plan", Stores: "Stores", Buy: "Buy",
    Approvals: "Approvals", Pay: "Pay", Masters: "Masters", Admin: "Admin",
  },

  /** The everyday screens per role, in order; a person with several roles gets the union, at most MAX_WORKSPACES. */
  WORKSPACES: {
    Requester: ["my-work", "requisitions", "services"],
    Planner: ["my-work", "plan-tracker", "mrp", "shortages", "demand"],
    Store: ["my-work", "store-check", "shortages", "inventory", "receiving", "returns"],
    Quality: ["my-work", "receiving", "returns"],
    Buyer: ["my-work", "requisitions", "rfqs", "purchase-orders", "contracts", "vendors"],
    Approver: ["my-work", "decisions", "requisitions", "control-tower"],
    AP: ["my-work", "invoices", "exceptions", "reconciliation"],
    Finance: ["my-work", "payments", "invoices", "close", "decisions"],
    Admin: ["my-work", "setup", "erp", "settings"],
  },
  MAX_WORKSPACES: 7,
  MORE_KEY: "procureos_nav_more_open",

  /** The roles this person holds, in the order the server lists them. */
  roles() {
    const me = (typeof Auth !== "undefined" && Auth.me) || {};
    if (Array.isArray(me.roles) && me.roles.length) return me.roles;
    return me.role ? String(me.role).split(",").map((r) => r.trim()).filter(Boolean) : [];
  },

  /** An item is shown when this person holds one of the permissions it needs (auth.js has already hidden the rest). */
  allowed(el) {
    return el.style.display !== "none" && !el.hidden;
  },

  /**
   * The company's own word for a hooked menu item. The catalog's English stands until the label API answers; a hook is
   * changed only for a canonical term the API returned, so an unknown key can never reach the screen.
   */
  async applyLabels() {
    if (typeof Labels === "undefined") return;
    await Labels.load();
    const words = Labels.words || {};
    document.querySelectorAll("#navList .nav-item[data-label]").forEach((el) => {
      const term = el.dataset.label;
      if (!Object.prototype.hasOwnProperty.call(words, term)) return;
      const word = Labels.term(term, 2);
      const text = [...el.childNodes].reverse().find((n) => n.nodeType === Node.TEXT_NODE);
      if (word && text) text.textContent = word;
    });
  },

  /**
   * Arrange the visible items into their groups. Called again after a sign-in and after the development switcher, so it
   * reads every item wherever it currently sits and puts it back.
   */
  build() {
    const host = document.getElementById("navGroups");
    if (!host) return;
    // every item wherever it currently sits (the first build moves some out of the catalog), but never the two links
    // that belong at the foot of the menu: the admin app and the development Emails page
    const catalog = [...document.querySelectorAll("#navList .nav-item[data-route]")]
      .filter((el) => !el.closest("#navFoot"));
    const allowed = catalog.filter((el) => this.allowed(el));
    const byRoute = new Map(allowed.map((el) => [el.dataset.route, el]));

    const wanted = [];
    this.roles().forEach((role) => (this.WORKSPACES[role] || []).forEach((r) => { if (!wanted.includes(r)) wanted.push(r); }));
    if (!wanted.length) wanted.push("my-work", "decisions");
    const workspace = wanted.filter((r) => byRoute.has(r)).slice(0, this.MAX_WORKSPACES).map((r) => byRoute.get(r));

    const groups = [this.section("Workspaces", "My workspaces", workspace)];

    const bySection = new Map(this.SECTIONS.map((s) => [s, []]));
    allowed.filter((el) => !workspace.includes(el)).forEach((el) => {
      const section = this.SECTIONS.includes(el.dataset.section) ? el.dataset.section : "Home";
      bySection.get(section).push(el);
    });
    const rest = this.SECTIONS.filter((s) => bySection.get(s).length)
      .map((s) => this.section(s, this.SECTION_TITLES[s] || s, bySection.get(s)));
    if (rest.length) {
      const count = rest.reduce((n, g) => n + g.querySelectorAll(".nav-item").length, 0);
      const toggle = document.createElement("button");
      toggle.type = "button";
      toggle.className = "nav-more-toggle";
      toggle.innerHTML = `<i class="ti ti-chevron-right" aria-hidden="true"></i><span>More (${count})</span>`;
      const more = document.createElement("div");
      more.className = "nav-more";
      more.id = "navMore";
      more.append(...rest);
      toggle.setAttribute("aria-controls", more.id);
      let open = false;
      try { open = localStorage.getItem(this.MORE_KEY) === "true"; } catch (e) { /* storage unavailable: closed */ }
      this.setMore(toggle, more, open);
      toggle.addEventListener("click", () => {
        const next = toggle.getAttribute("aria-expanded") !== "true";
        this.setMore(toggle, more, next);
        try { localStorage.setItem(this.MORE_KEY, String(next)); } catch (e) { /* not remembered */ }
      });
      groups.push(toggle, more);
    }
    host.replaceChildren(...groups);
    this.applyLabels();
    this.reveal(this.activeRoute());
  },

  /** One titled group of menu items. */
  section(key, titleText, items) {
    const group = document.createElement("div");
    group.className = "nav-section";
    group.dataset.section = key;
    const title = document.createElement("div");
    title.className = "nav-section-title";
    title.id = `nav-${key.toLowerCase()}-title`;
    title.textContent = titleText;
    const list = document.createElement("div");
    list.className = "nav-group";
    list.dataset.group = key;
    list.setAttribute("role", "group");
    list.setAttribute("aria-labelledby", title.id);
    list.append(...items);
    group.append(title, list);
    return group;
  },

  setMore(toggle, more, open) {
    toggle.setAttribute("aria-expanded", String(open));
    more.hidden = !open;
  },

  activeRoute() {
    return (window.location.hash.replace(/^#\//, "") || "my-work").split("/")[0];
  },

  /** Open the group the page on screen belongs to and bring its item into view, so the person can see where they are. */
  reveal(route) {
    const host = document.getElementById("navGroups");
    if (!host || !route) return;
    host.querySelectorAll(".nav-section").forEach((section) => section.classList.remove("is-active"));
    const item = [...host.querySelectorAll(".nav-item[data-route]")].find((el) => el.dataset.route === route);
    if (!item) return;
    const section = item.closest(".nav-section");
    if (section) section.classList.add("is-active");
    const more = item.closest(".nav-more");
    const toggle = host.querySelector(".nav-more-toggle");
    if (more && more.hidden && toggle) this.setMore(toggle, more, true);
    if (typeof item.scrollIntoView === "function") item.scrollIntoView({ block: "nearest" });
  },
};
