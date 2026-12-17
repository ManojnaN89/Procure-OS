/**
 * Help: the short guides in docs/guides/, one per role. The person's own guide opens first; the other guides are one
 * click away in the side list. The text comes from the server as markdown and is drawn here as text: everything is
 * escaped before the few markers we understand (headings, lists, tables, **bold**, `code`, links to another guide) are
 * turned into elements. A name in bold that is also a screen in this person's menu becomes a link to that screen, and
 * those screens are listed beside the guide, so a guide points at the real screens rather than a stale picture of them.
 */
const GuideMeView = {
  foundScreens: [],
  sections: [],

  startTour(root, opener) {
    if (document.getElementById("dashboardTour")) return;
    const work = root.querySelector('[data-buy-cell="work"], [data-ops-block="work"], [data-money-card="work"]');
    const steps = [
      [root.querySelector(".suite-kpi-row"), "Jump to a work list", "Select a tile to see the records behind its figure."],
      [work, "Your work starts here", "Use the row action for the next step, or select the record to open its side panel."],
      [root.querySelector("[data-dashboard-recommendations]:has(.ai-card), [data-dashboard-restock]:has(.ai-card)"),
        "Review recommendations", "When a recommendation is ready, its card shows the figures and gives you an action."],
      [document.getElementById("notificationBellBtn"), "Check notifications", "Open a notification to see the record or follow its progress."],
      [document.getElementById("askBtn"), "Ask the assistant", "Ask about a document, a deadline or what is waiting for you."],
    ];
    const tour = document.createElement("dialog");
    tour.id = "dashboardTour";
    tour.className = "dashboard-tour";
    tour.setAttribute("aria-labelledby", "dashboardTourTitle");
    tour.innerHTML = `<p class="cell-muted" data-tour-position></p><h2 id="dashboardTourTitle" tabindex="-1"></h2>
      <p data-tour-copy></p><div class="dashboard-tour-actions">
        <button type="button" class="btn btn-sm btn-ghost" data-tour-skip>Skip tour</button>
        <button type="button" class="btn btn-sm" data-tour-back>Back</button>
        <button type="button" class="btn btn-sm btn-primary" data-tour-next>Next</button></div>`;
    document.body.append(tour);
    const heading = tour.querySelector("h2");
    const back = tour.querySelector("[data-tour-back]");
    const next = tour.querySelector("[data-tour-next]");
    let current = 0;
    let selected;
    const show = () => {
      selected?.classList.remove("dashboard-tour-target");
      const [target, title, copy] = steps[current];
      selected = target;
      selected?.classList.add("dashboard-tour-target");
      selected?.scrollIntoView({ block: "nearest" });
      tour.querySelector("[data-tour-position]").textContent = `Step ${current + 1} of ${steps.length}`;
      heading.textContent = title;
      tour.querySelector("[data-tour-copy]").textContent = copy;
      back.disabled = current === 0;
      next.textContent = current === steps.length - 1 ? "Finish" : current === 1 ? "Next: Recommendations" : "Next";
      heading.focus({ preventScroll: true });
    };
    const close = () => {
      selected?.classList.remove("dashboard-tour-target");
      window.removeEventListener("hashchange", close);
      tour.close();
      tour.remove();
      if (opener.isConnected) opener.focus({ preventScroll: true });
    };
    tour.querySelector("[data-tour-skip]").onclick = close;
    back.onclick = () => { current--; show(); };
    next.onclick = () => { if (current === steps.length - 1) close(); else { current++; show(); } };
    tour.oncancel = (event) => { event.preventDefault(); close(); };
    tour.onkeydown = (event) => { if (event.key === "Escape") close(); };
    window.addEventListener("hashchange", close);
    tour.show();
    show();
  },

  esc(value) {
    return escapeHtml(value);
  },

  /** A bold name that is a menu item opens that screen; anything else stays a strong word. */
  screenHref(label) {
    const wanted = String(label || "").trim().toLowerCase();
    if (!wanted) return "";
    const item = [...document.querySelectorAll("#navList .nav-item")].find(
      (a) => a.style.display !== "none" && a.textContent.trim().toLowerCase() === wanted && a.getAttribute("href"),
    );
    return item ? item.getAttribute("href") : "";
  },

  // inline: **bold**, `code` and [text](slug.md); the input is escaped first, so nothing else can become markup
  inline(raw) {
    let out = this.esc(raw);
    out = out.replace(/\[([^\]]+)\]\(([a-z0-9-]+)\.md\)/g, (_, label, slug) =>
      this.slugs.has(slug) ? `<a href="#/help/${slug}">${label}</a>` : label);
    out = out.replace(/`([^`]+)`/g, "<code>$1</code>");
    out = out.replace(/\*\*([^*]+)\*\*/g, (all, text) => {
      const label = text.trim();
      const href = this.screenHref(label);
      if (!href) return `<strong>${text}</strong>`;
      if (!this.foundScreens.some((s) => s.label.toLowerCase() === label.toLowerCase())) this.foundScreens.push({ label, href });
      return `<a href="${this.esc(href)}"><strong>${text}</strong></a>`;
    });
    return out;
  },

  markdown(md) {
    const lines = md.replace(/\r\n/g, "\n").split("\n");
    const html = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (/^# /.test(line)) { html.push(`<h2 class="u-mt-0 u-mb-3">${this.inline(line.slice(2))}</h2>`); i++; continue; }
      if (/^## /.test(line)) {
        const id = `guide-part-${this.sections.length + 1}`;
        this.sections.push({ id, text: line.slice(3).trim() });
        html.push(`<h3 class="u-mt-4 u-mb-2" id="${id}">${this.inline(line.slice(3))}</h3>`);
        i++;
        continue;
      }
      if (/^#{3,6} /.test(line)) {
        html.push(`<h4 class="u-mt-3 u-mb-2">${this.inline(line.replace(/^#+ /, ""))}</h4>`);
        i++;
        continue;
      }
      if (/^\|/.test(line)) {
        const rows = [];
        while (i < lines.length && /^\|/.test(lines[i])) { rows.push(lines[i]); i++; }
        const split = (r) => r.replace(/^\||\|$/g, "").split("|");
        const head = split(rows[0]);
        const body = rows.slice(2).map(split);
        html.push(`<div class="table-wrap u-mt-3 u-mb-3"><table class="data-table"><thead><tr>${head.map((h) => `<th>${this.inline(h.trim())}</th>`).join("")}</tr></thead><tbody>${body.map((r) => `<tr>${r.map((c) => `<td>${this.inline(c.trim())}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`);
        continue;
      }
      if (/^(- |\d+\. )/.test(line)) {
        const ordered = /^\d+\. /.test(line);
        const items = [];
        while (i < lines.length && /^(- |\d+\. )/.test(lines[i])) { items.push(lines[i].replace(/^(- |\d+\. )/, "")); i++; }
        const tag = ordered ? "ol" : "ul";
        html.push(`<${tag} class="u-list u-mt-2 u-mb-2">${items.map((t) => `<li>${this.inline(t)}</li>`).join("")}</${tag}>`);
        continue;
      }
      if (line.trim() === "") { i++; continue; }
      const para = [];
      do { para.push(lines[i]); i++; }
      while (i < lines.length && lines[i].trim() !== "" && !/^(#|\||- |\d+\. )/.test(lines[i]));
      html.push(`<p class="u-muted">${this.inline(para.join(" "))}</p>`);
    }
    return html.join("");
  },

  async render(container, params) {
    container.innerHTML = `
      <div class="page-header"><h1>Help Centre</h1></div>
      <div class="suite-guide">
        <aside aria-label="Guide index">
          ${UI.card({ title: "Guides", body: '<nav id="guideTabs" class="suite-guide-index" aria-label="Guides"></nav>' })}
          <div id="guideContents" class="u-mt-3" hidden>${UI.card({
            title: "In this guide", body: '<nav id="guideContentsList" aria-label="In this guide"></nav>',
          })}</div>
        </aside>
        <article class="card suite-guide-article">
          <div class="card-body" id="guideBody">${UI.skeletonRows(5, "Loading guide")}</div>
          <div id="guideScreens" class="card-foot" hidden><h2 class="card-title">Related pages</h2>
            <nav class="btn-row" id="guideScreensList" aria-label="Related pages"></nav></div>
        </article>
      </div>`;
    const turn = Router.turn;
    let list;
    try {
      list = await API.getJSON("/api/guides");
    } catch {
      if (turn !== Router.turn) return;
      const body = document.getElementById("guideBody");
      if (body) body.innerHTML = UI.errorState({ title: "The guides could not load", text: "Reload this page; if it still fails, tell your administrator." });
      const tabs = document.getElementById("guideTabs");
      if (tabs) tabs.innerHTML = `<p class="cell-muted u-m-0">The guide list could not load.</p>`;
      return;
    }
    if (turn !== Router.turn) return;
    this.slugs = new Set(list.guides.map((guide) => guide.slug));
    const wanted = this.slugs.has(params?.id) ? params.id : list.start;
    const tabs = document.getElementById("guideTabs");
    if (!tabs) return; // the person has gone to another page
    tabs.innerHTML = list.guides.map((g) => `<a class="suite-guide-link" href="#/help/${this.esc(g.slug)}" data-guide="${this.esc(g.slug)}"${g.slug === wanted ? ' aria-current="page"' : ""}>${this.esc(g.title)}${g.mine ? " (yours)" : ""}</a>`).join("");
    await this.show(wanted, turn);
  },

  async show(slug, turn = Router.turn) {
    const body = document.getElementById("guideBody");
    if (!body) return;
    if (!slug) {
      body.innerHTML = UI.emptyState({ title: "There are no guides yet", text: "An administrator can add one for each role.", icon: "ti-help" });
      return;
    }
    let g;
    try {
      g = await API.getJSON(`/api/guides/${encodeURIComponent(slug)}`);
    } catch {
      if (turn !== Router.turn || !body.isConnected) return;
      body.innerHTML = UI.errorState({ title: "This guide could not load", text: "Open another guide, or reload the page." });
      return;
    }
    if (turn !== Router.turn || !body.isConnected) return; // the person has gone to another page while it loaded
    // the screens and sections are collected while the markdown is drawn, so they are listed after it
    this.foundScreens = [];
    this.sections = [];
    body.innerHTML = this.markdown(g.markdown);
    this.side();
  },

  /** The side cards that depend on the guide drawn: its sections, and the screens it names that are in the menu. */
  side() {
    const contents = document.getElementById("guideContents");
    if (contents) {
      contents.hidden = this.sections.length < 2;
      document.getElementById("guideContentsList").innerHTML = `<ul class="u-plain-list u-text-sm">${this.sections.map((s) => `<li><a href="#" data-guide-part="${s.id}">${this.esc(s.text)}</a></li>`).join("")}</ul>`;
      contents.querySelectorAll("[data-guide-part]").forEach((a) => a.addEventListener("click", (e) => {
        e.preventDefault(); // the hash is the route, so jump without changing it
        const target = document.getElementById(a.dataset.guidePart);
        if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
      }));
    }
    const screens = document.getElementById("guideScreens");
    if (screens) {
      screens.hidden = !this.foundScreens.length;
      document.getElementById("guideScreensList").innerHTML = this.foundScreens.map((s) => `<a class="btn btn-sm" href="${this.esc(s.href)}">${this.esc(s.label)}</a>`).join("");
    }
  },
};
