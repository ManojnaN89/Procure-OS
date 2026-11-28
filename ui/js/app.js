/**
 * Bootstraps the whole app: the theme, Trail (WebSocket), the drawer, the floating assistant, global search, Focus Mode,
 * notifications, the top bar's own controls and the router. Conversation is already initialized in state.js before this
 * runs.
 */

/** "25 Nov 06:30 IST": the time of day, in the company's time zone, for the top bar's one line. */
function topbarWhen(iso) {
  if (!iso) return "";
  const when = new Date(iso);
  if (Number.isNaN(when.getTime())) return "";
  const zone = { timeZone: "Asia/Kolkata" };
  const day = when.toLocaleDateString(AppConfig.currencyLocale, { day: "numeric", month: "short", ...zone });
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
      this.account();
      if (typeof Auth === "undefined" || !Auth.can("master.view")) {
        await this.businessDate();
        return;
      }
      const places = await API.getJSON("/api/masters/locations");
      this.places(places || []);
      // The count is useful immediately in English; replace only its noun when this company's words arrive.
      if (typeof Labels !== "undefined") Labels.load().then(() => this.places(places || []));
    } catch {
      await this.businessDate(); // no permission after all, or the API is resting: the company is still true
    }
  },

  async businessDate() {
    const chip = document.getElementById("topbarSync");
    if (!chip) return;
    try {
      const work = await API.getJSON("/api/workspace");
      AppConfig.asOf = work.as_of || null;
      chip.hidden = false;
      chip.classList.add("is-off");
      chip.innerHTML = `<span class="dot" aria-hidden="true"></span>${escapeHtml(`Data as of ${topbarWhen(work.as_of).split(",")[0] || ""}`)}`;
      chip.title = "The business date this screen's figures are counted to";
    } catch { chip.hidden = true; }
  },

  places(rows) {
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
    const source = (rows.find((r) => r.source) || {}).source;
    sync.hidden = false;
    sync.classList.toggle("is-off", !synced);
    sync.innerHTML = `<span class="dot" aria-hidden="true"></span>${escapeHtml(synced ? `Synced ${topbarWhen(synced)}` : "Not synced yet")}`;
    sync.title = synced
      ? `Master data last brought in from ${source || "the ERP"} on ${topbarWhen(synced)}`
      : "No ERP sync has brought master data into this company yet";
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
      button.setAttribute("aria-expanded", open ? "true" : "false");
    });
    document.addEventListener("click", (e) => { if (!pop.contains(e.target) && e.target !== button) close(); });
    pop.addEventListener("click", (e) => { if (e.target.closest("a,button")) close(); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
  },
};

(async function () {
  Theme.init(); // light or dark before anything is drawn
  await Auth.ensure(); // nobody gets past here without a valid login
  DevSwitch.mount(); // development only: the super admin's company and user switcher
  if (typeof Nav !== "undefined") Nav.build(); // the switcher may have shown one more item (Emails)
  document.getElementById("signOutBtn").addEventListener("click", () => Auth.signOut());
  await AppConfig.load(); // currency symbol + launch preference must be known before the first render

  // reconcile the optimistic boot-time guess (localStorage) with the real setting
  try { localStorage.setItem("procureos_launch_focus_mode", String(AppConfig.launchInFocusMode)); } catch {}

  Trail.init(Conversation.sessionId);
  TrailDrawer.init();
  FloatingAssistant.init();
  Search.init();
  FocusMode.init();
  Notifications.init();
  Router.init();
  TopBar.load().catch(() => {}); // the company, its places and the data's freshness, in the top bar's one line

  const rawHash = window.location.hash.replace(/^#\//, "");
  const isDefaultRoute = !rawHash || rawHash === "my-work" || rawHash === "dashboard";

  if (AppConfig.launchInFocusMode && isDefaultRoute) {
    FocusMode.enter({ instant: true });
  } else if (document.documentElement.classList.contains("fm-boot-hide")) {
    // the boot-time guess said "hide the dashboard" but the real setting
    // (or an incoming deep link) says otherwise — undo the guess; #app's
    // own transition makes this a smooth fade-in rather than a jarring snap
    document.documentElement.classList.remove("fm-boot-hide");
  }
})();
