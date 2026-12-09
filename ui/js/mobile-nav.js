/**
 * The menu drawer on small screens. The button says whether it is open; opening moves focus into the menu and keeps
 * Tab inside it; Escape, the backdrop or choosing a screen closes it and puts focus back on the button.
 */
(function () {
  const isOpen = () => document.body.classList.contains("nav-open");
  const button = () => document.getElementById("menuBtn");
  const sidebar = () => document.getElementById("sidebar");

  function setOpen(open, { restoreFocus = true } = {}) {
    document.body.classList.toggle("nav-open", open);
    const btn = button();
    if (btn) {
      btn.setAttribute("aria-expanded", String(open));
      btn.setAttribute("aria-label", open ? "Close the menu" : "Open the menu");
    }
    const main = document.querySelector("#app > .main");
    if (main) main.inert = open;
    const topbar = document.querySelector("#app > .topbar");
    if (topbar) topbar.inert = open;
    const side = sidebar();
    if (open && side) {
      const first = side.querySelector("a.nav-item.active, a.nav-item");
      if (first) first.focus({ preventScroll: true });
    } else if (!open && restoreFocus && btn) {
      btn.focus({ preventScroll: true });
    }
  }

  document.addEventListener("click", (e) => {
    if (e.target.closest("#menuBtn")) {
      // on a desktop the button only shows while the side menu is collapsed: it opens the menu again
      if (window.matchMedia("(width > 900px)").matches && typeof Nav !== "undefined") Nav.toggleRail();
      else setOpen(!isOpen());
    }
    else if (e.target.closest("#navBackdrop")) setOpen(false);
    else if (e.target.closest(".sidebar a.nav-item") && isOpen()) setOpen(false, { restoreFocus: false });
  });

  document.addEventListener("keydown", (e) => {
    if (!isOpen()) return;
    if (e.key === "Escape") { e.preventDefault(); setOpen(false); return; }
    if (e.key !== "Tab") return;
    const stops = [...sidebar().querySelectorAll("a[href], button:not([disabled])")].filter((el) => el.offsetParent !== null);
    if (!stops.length) return;
    const first = stops[0], last = stops[stops.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  });

  window.MobileNav = { close: (opts) => { if (isOpen()) setOpen(false, opts || { restoreFocus: false }); } };

  window.addEventListener("resize", () => { if (window.innerWidth > 900 && isOpen()) setOpen(false, { restoreFocus: false }); });
})();
