/**
 * Dashboard registrations and the signed-in person's work views. Authorization stays with the APIs.
 */
const WorkViews = {
  labels: {
    manager: "Manager", operations: "Operations", requester: "Requester", planner: "Planner", storekeeper: "Storekeeper", quality: "Quality inspector",
    buyer: "Buyer", plant_head: "Plant head", purchase_manager: "Purchase manager", director: "Director",
    approver: "Approver", ap: "Accounts payable", finance: "Finance", payment_preparer: "Payment Preparer", admin: "Administrator",
  },

  aliases: {
    employee: "requester", store: "storekeeper", store_keeper: "storekeeper", quality_inspector: "quality",
    accounts_payable: "ap", ap_clerk: "ap", ap_executive: "ap", finance_manager: "finance",
    administrator: "admin", system_administrator: "admin", purchasing_manager: "purchase_manager",
    purchase_head: "purchase_manager", head_of_plant: "plant_head", location_head: "plant_head",
  },

  normalize(value) {
    const key = String(value || "").trim().toLowerCase().replace(/[\s-]+/g, "_");
    return Object.hasOwn(this.aliases, key) ? this.aliases[key] : key;
  },

  approvalKeys(me) {
    const assigned = me.approver_roles ?? me.approval_roles ?? me.approval_role ?? [];
    const tiers = ["plant_head", "purchase_manager", "director"];
    const configured = [...new Set([me.primary_role_key, ...[assigned].flat()]
      .map((value) => this.normalize(value?.role || value))
      .filter((key) => tiers.includes(key)))];
    if (configured.length) return configured;
    const designated = this.normalize(me.designation || me.person?.designation || me.role);
    return tiers.includes(designated) ? [designated] : [];
  },

  keys() {
    const me = Auth.me || {};
    const approvers = this.approvalKeys(me);
    return [...new Set(Nav.roles().flatMap((role) => {
      const key = this.normalize(role);
      return key === "approver" && approvers.length ? approvers : [key];
    }).filter(Boolean))];
  },

  primary(keys = this.keys()) {
    const me = Auth.me || {};
    if (keys.includes(me.primary_role_key)) return me.primary_role_key;
    const profileRole = this.normalize(String(me.role || "").split(",")[0]);
    const preferred = profileRole === "approver" ? this.approvalKeys(me)[0] || profileRole : profileRole;
    return keys.includes(preferred) ? preferred : keys.find((key) => key !== "requester") || keys[0];
  },

  storageKey() {
    const { tenant, user_id: user } = Auth.me || {};
    return `procureos_work_view:${tenant}:${user}`;
  },

  current() {
    const keys = this.keys();
    let saved;
    try { saved = sessionStorage.getItem(this.storageKey()); } catch { /* storage blocked */ }
    return keys.includes(saved) ? saved : this.primary(keys);
  },

  select(key) {
    if (!this.keys().includes(key)) return;
    try { sessionStorage.setItem(this.storageKey(), key); } catch { /* storage blocked */ }
    this.selected = { identity: this.storageKey(), key };
  },

  active() {
    const choice = this.selected;
    return choice?.identity === this.storageKey() && this.keys().includes(choice.key) ? choice.key : this.current();
  },

  label(key) {
    return Object.hasOwn(this.labels, key) ? this.labels[key] : String(key || "").replace(/_/g, " ");
  },

  dashboard() {
    const roles = this.keys();
    if (roles.length === 1 && roles[0] === "admin") return "admin";
    if (roles.includes("buyer")) return "buyer";
    const approvalRoles = ["approver", "plant_head", "purchase_manager", "director", "manager"];
    if (roles.includes("manager") || roles.includes("approver") || roles.some((role) => approvalRoles.includes(role))
      && (roles.length > 1 || Auth.can("contract.activate") && Auth.can("payment.approve"))) return "manager";
    if (roles.length < 2 && Object.hasOwn(this.labels, roles[0])) return null;
    if (roles.some((role) => ["ap", "finance", "payment_preparer"].includes(role))) return "finance";
    if (roles.some((role) => ["planner", "storekeeper", "quality", "operations"].includes(role))) return "operations";
    return roles.length > 1 ? "work" : null;
  },

  /** The home board of a work view: the five boards of the Dashboard (js/views/home-board.js); null keeps the role's
   * own dashboard (the requester). A single-role login takes the nearest board. */
  boards: {
    planner: "operations", storekeeper: "operations", quality: "operations", operations: "operations",
    buyer: "buyer",
    approver: "manager", plant_head: "manager", purchase_manager: "manager", director: "manager", manager: "manager",
    ap: "finance", finance: "finance", payment_preparer: "finance",
    admin: "admin",
  },

  board() {
    const keys = this.keys();
    let saved;
    try { saved = sessionStorage.getItem(this.storageKey()); } catch { /* storage blocked */ }
    const chosen = this.selected?.identity === this.storageKey() ? this.selected.key : saved;
    if (keys.includes(chosen)) return this.boards[chosen] ?? null;
    const order = ["buyer", "manager", "finance", "operations", "admin"];
    return order.find((board) => keys.some((key) => this.boards[key] === board)) ?? null;
  },

  locations(me = Auth.me || {}) {
    if (Array.isArray(me.locations)) return me.locations;
    const place = me.plant_code || me.location_code || me.scope_location || me.person?.location_code;
    return place ? [place] : [];
  },
};

window.RoleDashboards = (() => {
  const dashboards = new Map();
  return {
    register(roleKey, spec) { dashboards.set(roleKey, spec); },
    has(roleKey) { return dashboards.has(roleKey); },
    render(roleKey, host, ctx) { host.classList.add("role-dashboard"); return dashboards.get(roleKey)?.render(host, ctx); },
  };
})();
