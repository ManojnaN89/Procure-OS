/**
 * The menu: at most seven items of a person's own work, then the master data they may read, then everything else under
 * More. The items live in one catalog in index.html (so a screen's name is written once, where the screen is declared);
 * this moves the ones the person's role allows into the three groups, in the order that role works in.
 *
 * Master data is its own group on purpose (the owner's answer M5): Items, BOMs, Vendors, Contracts and Locations are
 * read-only reference data, not steps of the flow, so they sit below the seven and above More.
 */
const Nav = {
  PRIMARY_MAX: 7,
  // Where each role starts, in the order it works. An item the role cannot use is skipped; anything it can use that is
  // not named here follows in the catalog's order. The demo path is the reason for each first choice: the Admin's ERP
  // connection and MRP, the Planner's Plan to RFQ and MRP, the Store's check and shortages, the Buyer's quotations.
  ORDER: {
    Admin: ["my-work", "decisions", "erp", "mrp", "plan-tracker", "requisitions", "purchase-orders"],
    Planner: ["my-work", "decisions", "plan-tracker", "mrp", "notification-history", "assistant", "help"],
    Store: ["my-work", "decisions", "store-check", "shortages", "demand", "material-requests", "receiving"],
    Buyer: ["my-work", "decisions", "requisitions", "rfqs", "purchase-orders", "receiving", "plan-tracker"],
    Requester: ["my-work", "decisions", "requisitions", "services", "notification-history", "assistant", "help"],
    Approver: ["my-work", "decisions", "requisitions", "purchase-orders", "rfqs", "invoices", "payments"],
    AP: ["my-work", "decisions", "invoices", "purchase-orders", "reconciliation", "exceptions", "notification-history"],
    Finance: ["my-work", "decisions", "payments", "invoices", "reconciliation", "exceptions", "purchase-orders"],
  },
  MASTER: ["items", "boms", "vendors", "contracts", "locations"],

  /** The roles this person holds, in the order the server lists them. */
  roles() {
    const me = (typeof Auth !== "undefined" && Auth.me) || {};
    if (Array.isArray(me.roles) && me.roles.length) return me.roles;
    return me.role ? String(me.role).split(",").map((r) => r.trim()).filter(Boolean) : [];
  },

  /** Best place of each route across the person's roles: the lowest number any of their roles puts it at. */
  ranks() {
    const ranks = {};
    this.roles().forEach((role) => {
      (this.ORDER[role] || []).forEach((route, i) => {
        ranks[route] = Math.min(ranks[route] === undefined ? i : ranks[route], i);
      });
    });
    return ranks;
  },

  /** An item is shown when this person holds one of the permissions it needs (auth.js has already hidden the rest). */
  allowed(el) {
    return el.style.display !== "none" && !el.hidden;
  },

  /**
   * Arrange the visible items. Called again after a sign-in and after the development switcher, so it reads every item
   * wherever it currently sits and puts it back; nothing is copied.
   */
  build() {
    const list = document.getElementById("navList");
    const primary = document.getElementById("navPrimary");
    const masterGroup = document.getElementById("navMasterGroup");
    const master = document.getElementById("navMaster");
    const moreGroup = document.getElementById("navMoreGroup");
    const more = document.getElementById("navMore");
    if (!list || !primary || !master || !masterGroup || !more || !moreGroup) return;

    const items = [...list.querySelectorAll(".nav-item[data-route]")];
    const ranks = this.ranks();
    const place = (el, i) => (ranks[el.dataset.route] === undefined ? 1000 + i : ranks[el.dataset.route]);
    const ordered = items
      .map((el, i) => ({ el, at: place(el, i) }))
      .filter(({ el }) => this.allowed(el))
      .sort((a, b) => a.at - b.at)
      .map(({ el }) => el);

    const isMaster = (el) => el.dataset.group === "master" || this.MASTER.includes(el.dataset.route);
    const flow = ordered.filter((el) => !isMaster(el));
    const first = flow.slice(0, this.PRIMARY_MAX);
    const rest = flow.slice(this.PRIMARY_MAX);

    primary.replaceChildren(...first);
    master.replaceChildren(...ordered.filter(isMaster));
    more.replaceChildren(...rest);
    masterGroup.hidden = !master.children.length;
    moreGroup.hidden = !more.children.length;
    moreGroup.open = false;
  },

  /** Open More when the page on screen is one of its items, so the person can see where they are. */
  reveal(route) {
    const more = document.getElementById("navMore");
    const group = document.getElementById("navMoreGroup");
    if (!more || !group || !route) return;
    if ([...more.children].some((el) => el.dataset.route === route)) group.open = true;
  },
};
