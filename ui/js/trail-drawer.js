/**
 * The promoted Agent Trail drawer — opened from the top bar bell,
 * mutually exclusive with the floating assistant panel.
 */
const TrailDrawer = {
  init() {
    this.drawer = document.getElementById("trailDrawer");
    this.overlay = document.getElementById("drawerOverlay");
    this.list = document.getElementById("drawerTrailList");

    document.getElementById("trailBellBtn").addEventListener("click", () => this.toggle());
    document.getElementById("trailDrawerClose").addEventListener("click", () => this.close());
    this.overlay.addEventListener("click", () => this.close());
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") this.close(); });
    document.getElementById("exportTrailBtn").addEventListener("click", () => Trail.exportLog());

    Trail.subscribe(() => { if (this.drawer.classList.contains("open")) this.render(); });
  },

  render() {
    this.list.innerHTML = "";
    if (Trail.recent.length === 0) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = "No agent activity yet.";
      this.list.appendChild(empty);
      return;
    }
    Trail.recent.forEach((evt, i) => {
      this.list.appendChild(Trail.renderEntry(evt, { isNew: i === 0 }));
    });
  },

  toggle() {
    this.drawer.classList.contains("open") ? this.close() : this.open();
  },

  open() {
    if (typeof FloatingAssistant !== "undefined") FloatingAssistant.close();
    this._opener = document.activeElement;
    this.drawer.classList.add("open");
    this.drawer.inert = false;
    this.drawer.setAttribute("aria-hidden", "false");
    this.overlay.classList.add("open");
    document.getElementById("trailDot").style.display = "none";
    this.render();
    document.getElementById("trailDrawerClose").focus({ preventScroll: true });
  },

  close() {
    if (!this.drawer.classList.contains("open")) return;
    this.drawer.classList.remove("open");
    this.drawer.inert = true; // a closed drawer is not in the keyboard order
    this.drawer.setAttribute("aria-hidden", "true");
    this.overlay.classList.remove("open");
    if (this._opener && this._opener.focus) this._opener.focus({ preventScroll: true });
  },
};
