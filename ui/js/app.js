/**
 * Bootstraps the whole app: the theme, Trail (WebSocket), the drawer, the floating assistant, Focus Mode,
 * notifications, the top bar's own controls and the router. Conversation is already initialized in state.js before this
 * runs.
 */

/** "25 Nov 06:30 IST": the time of day, in the company's time zone, for the top bar's one line. */
function topbarWhen(iso) {
  if (!iso) return "";
  const when = new Date(iso);
  if (Number.isNaN(when.getTime())) return "";
  const zone = { timeZone: "Asia/Kolkata" };
  const day = when.toLocaleDateString(AppConfig.currencyLocale, { day: "numeric", month: "short", ...zone }).replace(/\bSept\b/, "Sep");
  const time = when.toLocaleTimeString(AppConfig.currencyLocale, { hour: "2-digit", minute: "2-digit", hour12: false, ...zone });
  return `${day}, ${time} IST`;
}

/**
 * The top bar's one line: the company, its places and how fresh the data is. All three come from the API; a role that
 * may not read the master data sees the company (and the business date) only, never an invented figure.
 */
const TopBar = {
  async load() {
    try {
      if (!Auth.can("master.view")) return;
      const scope = WorkViews.locations();
      const places = (await API.getJSON("/api/masters/locations?stock=false")).filter((row) => !scope.length || scope.includes(row.code));
      this.places(places || []);
      // The count is useful immediately in English; replace only its noun when this company's words arrive.
      if (typeof Labels !== "undefined") Labels.load().then(() => this.places(places || []));
    } catch { /* the business date is already on the bar */ }
  },

  businessDate(workspace) {
    const chip = document.getElementById("topbarSync");
    if (workspace?.as_of) AppConfig.asOf = workspace.as_of;
    if (!chip || this.lastSync) return;
    chip.hidden = !AppConfig.asOf;
    if (chip.hidden) return;
    chip.classList.add("is-off");
    chip.innerHTML = `<span class="dot" aria-hidden="true"></span>${escapeHtml(`Data as of ${topbarWhen(AppConfig.asOf).split(",")[0]}`)}`;
    chip.title = "The business date this screen's figures are counted to";
  },

  places(rows) {
    UI.setPlaces(rows);
    const place = document.getElementById("topbarPlace");
    if (place) {
      if (rows.length) {
        place.hidden = false;
        const words = (typeof Labels !== "undefined" && Labels.words) || {};
        const word = Object.prototype.hasOwnProperty.call(words, "location")
          ? Labels.term("location", rows.length)
          : rows.length === 1 ? "location" : "locations";
        place.textContent = `${rows.length} ${word}`;
        place.title = rows.map((r) => r.name || r.code).join(" · ");
      } else {
        place.hidden = true;
      }
    }
    const sync = document.getElementById("topbarSync");
    if (!sync) return;
    const stamps = rows.map((r) => r.synced_at).filter(Boolean).sort();
    const synced = stamps.length ? stamps[stamps.length - 1] : "";
    if (!synced) return;
    this.lastSync = synced;
    const source = (rows.find((r) => r.synced_at === synced) || {}).source;
    sync.hidden = false;
    sync.classList.remove("is-off");
    sync.innerHTML = `<span class="dot" aria-hidden="true"></span>${escapeHtml(`Data last updated ${topbarWhen(synced)}`)}`;
    sync.title = `Master data last brought in from ${source || "the ERP"} on ${topbarWhen(synced)}`;
  },

  /** The person's own menu: their name and role, and the pages they reach from here. */
  account() {
    const me = (typeof Auth !== "undefined" && Auth.me) || {};
    const name = document.getElementById("userMenuName");
    const role = document.getElementById("userMenuRole");
    if (name) name.textContent = me.display_name || "";
    if (role) role.textContent = [me.role, me.tenant_name].filter(Boolean).join(" · ");

    const button = document.getElementById("userMenuBtn");
    const pop = document.getElementById("userMenuPop");
    if (!button || !pop) return;
    const close = () => { pop.classList.remove("open"); button.setAttribute("aria-expanded", "false"); };
    button.addEventListener("click", (e) => {
      e.stopPropagation();
      const open = pop.classList.toggle("open");
      if (open && Notifications.dropdown) Notifications.closeDropdown();
      button.setAttribute("aria-expanded", open ? "true" : "false");
    });
    document.addEventListener("click", (e) => { if (!pop.contains(e.target) && e.target !== button) close(); });
    pop.addEventListener("click", (e) => {
      const item = e.target.closest("a,button");
      if (!item) return;
      close();
      if (item.tagName === "BUTTON") button.focus();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && pop.classList.contains("open")) { close(); button.focus(); }
    });
    this.workViews();
  },

  workViews() {
    const host = document.getElementById("workViewOptions");
    const keys = WorkViews.keys();
    host.hidden = keys.length < 2 || Boolean(WorkViews.dashboard());
    host.replaceChildren();
    if (host.hidden) return;
    const heading = document.createElement("div");
    heading.className = "work-view-label";
    heading.textContent = "Work view";
    host.append(heading);
    const active = WorkViews.active();
    keys.forEach((key) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "user-menu-item";
      button.setAttribute("role", "menuitemradio");
      button.setAttribute("aria-checked", String(key === active));
      button.textContent = WorkViews.label(key);
      button.addEventListener("click", () => {
        WorkViews.select(key);
        this.workViews();
        Router.go("dashboard");
        const opener = document.getElementById("userMenuBtn");
        const pop = document.getElementById("userMenuPop");
        pop.classList.remove("open");
        opener.setAttribute("aria-expanded", "false");
        opener.focus();
      });
      host.append(button);
    });
  },
};

(async function () {
  document.addEventListener("themechange", () => {
    const button = document.getElementById("themeBtn");
    button.append(document.createTextNode(button.getAttribute("aria-label")));
  });
  Theme.init(); // light or dark before anything is drawn
  await Auth.ensure(); // nobody gets past here without a valid login
  DevSwitch.mount(); // development only: the super admin's company and user switcher
  document.getElementById("signOutBtn").addEventListener("click", () => Auth.signOut());
  TopBar.account();
  await AppConfig.load();
  Nav.build();
  Nav.loadBuyerCounts();
  Nav.loadFinanceCounts();
  TopBar.workViews();

  // reconcile the optimistic boot-time guess (localStorage) with the real setting
  try { localStorage.setItem("procureos_launch_focus_mode", String(AppConfig.launchInFocusMode)); } catch {}

  Trail.init(Conversation.sessionId);
  TrailDrawer.init();
  FloatingAssistant.init();
  FocusMode.init();
  Notifications.init();
  TopBar.load().catch(() => {}); // the company, its places and the data's freshness, in the top bar's one line
  Router.init();
  AppConfig.keepFresh(() => { TopBar.businessDate(); Router.handle(); }); // a page left open overnight takes the new day
  Nav.refreshServices();

  const rawHash = window.location.hash.replace(/^#\//, "");
  const isDefaultRoute = !rawHash || rawHash === "my-work" || rawHash === "dashboard";

  if (AppConfig.launchInFocusMode && isDefaultRoute && !WorkViews.board()) {
    FocusMode.enter({ instant: true });
  } else if (document.documentElement.classList.contains("fm-boot-hide")) {
    // the boot-time guess said "hide the dashboard" but the real setting
    // (or an incoming deep link) says otherwise — undo the guess; #app's
    // own transition makes this a smooth fade-in rather than a jarring snap
    document.documentElement.classList.remove("fm-boot-hide");
  }
})();
