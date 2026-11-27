/**
 * The menu: Home, Plan, Stores, Buy, Approvals, Pay, Masters, Admin - every screen in exactly one group and the groups
 * in that order for every role. A role sees only the screens it may open (auth.js has already hidden the rest), so two
 * people never see a different order, only a shorter menu. A group with nothing left in it is not shown.
 *
 * The items live in one catalog in index.html (so a screen's name is written once, where the screen is declared); this
 * arranges the ones the person's role allows. Nothing is copied, so signing in again or switching user simply
 * re-arranges the same items.
 */
const Nav = {
  SECTIONS: ["Home", "Plan", "Stores", "Buy", "Approvals", "Pay", "Masters", "Admin"],
  SECTION_TITLES: {
    Home: "Home", Plan: "Plan", Stores: "Stores", Buy: "Buy",
    Approvals: "Approvals", Pay: "Pay", Masters: "Masters", Admin: "Admin",
  },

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
   * Arrange the visible items into the eight groups, in the one order. Called again after a sign-in and after the
   * development switcher, so it reads every item wherever it currently sits and puts it back.
   */
  build() {
    const host = document.getElementById("navGroups");
    if (!host) return;
    // every item wherever it currently sits (the first build moves some out of the catalog), but never the two links
    // that belong at the foot of the menu: the admin app and the development Emails page
    const catalog = [...document.querySelectorAll("#navList .nav-item[data-route]")]
      .filter((el) => !el.closest("#navFoot"));
    const allowed = catalog.filter((el) => this.allowed(el));

    const bySection = new Map(this.SECTIONS.map((s) => [s, []]));
    allowed.forEach((el) => {
      const section = this.SECTIONS.includes(el.dataset.section) ? el.dataset.section : "Home";
      bySection.get(section).push(el);
    });
    host.replaceChildren(
      ...this.SECTIONS.filter((s) => bySection.get(s).length)
        .map((s) => this.section(s, this.SECTION_TITLES[s] || s, bySection.get(s))),
    );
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

  activeRoute() {
    return (window.location.hash.replace(/^#\//, "") || "my-work").split("/")[0];
  },

  /** Mark the group the page on screen belongs to and bring its item into view, so the person can see where they are. */
  reveal(route) {
    const host = document.getElementById("navGroups");
    if (!host || !route) return;
    host.querySelectorAll(".nav-section").forEach((section) => section.classList.remove("is-active"));
    const item = [...host.querySelectorAll(".nav-item[data-route]")].find((el) => el.dataset.route === route);
    if (!item) return;
    const section = item.closest(".nav-section");
    if (section) section.classList.add("is-active");
    if (typeof item.scrollIntoView === "function") item.scrollIntoView({ block: "nearest" });
  },
};
