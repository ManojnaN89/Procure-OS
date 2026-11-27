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
    out = out.replace(/\[([^\]]+)\]\(([a-z0-9-]+)\.md\)/g, '<a href="#/help/$2">$1</a>');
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
      while (i < lines.length && lines[i].trim() !== "" && !/^(#|\||- |\d+\. )/.test(lines[i])) { para.push(lines[i]); i++; }
      html.push(`<p class="u-muted">${this.inline(para.join(" "))}</p>`);
    }
    return html.join("");
  },

  async render(container, params) {
    container.innerHTML = `
      <div class="page-header page-header-row">
        <div>
          <h1>Help</h1>
          <p>A short guide for each role. Yours opens first; the others are one click away.</p>
        </div>
      </div>
      <div class="doc-layout">
        <div class="doc-main">
          <div class="panel" id="guideBody">${UI.loadingState(4, "Loading the guide…")}</div>
        </div>
        <aside class="doc-side">
          <section class="card" id="guideContents" aria-labelledby="guideContentsTitle" hidden>
            <div class="card-head"><h2 class="card-title" id="guideContentsTitle">In this guide</h2></div>
            <div class="card-body"><nav id="guideContentsList" aria-labelledby="guideContentsTitle"></nav></div>
          </section>
          <section class="card" id="guideScreens" aria-labelledby="guideScreensTitle" hidden>
            <div class="card-head"><div><h2 class="card-title" id="guideScreensTitle">Screens named in this guide</h2>
              <p class="card-sub">The ones in your menu, to open straight away</p></div></div>
            <div class="card-body"><div class="btn-row" id="guideScreensList"></div></div>
          </section>
          <section class="card" aria-labelledby="allGuidesTitle">
            <div class="card-head"><h2 class="card-title" id="allGuidesTitle">All guides</h2></div>
            <div class="card-body">
              <nav id="guideTabs" class="u-stack-sm" aria-label="Guides"><span class="cell-muted">Loading…</span></nav>
            </div>
          </section>
        </aside>
      </div>`;
    let list;
    try {
      list = await API.getJSON("/api/guides");
    } catch {
      const body = document.getElementById("guideBody");
      if (body) body.innerHTML = UI.errorState({ title: "The guides could not load", text: "Reload this page; if it still fails, tell your administrator." });
      const tabs = document.getElementById("guideTabs");
      if (tabs) tabs.innerHTML = `<p class="cell-muted u-m-0">The guide list could not load.</p>`;
      return;
    }
    const wanted = params && params.id && list.guides.some((g) => g.slug === params.id) ? params.id : list.start;
    const tabs = document.getElementById("guideTabs");
    if (!tabs) return; // the person has gone to another page
    tabs.innerHTML = list.guides.map((g) => `<a class="btn btn-sm${g.slug === wanted ? " btn-primary" : ""}" href="#/help/${this.esc(g.slug)}" data-guide="${this.esc(g.slug)}"${g.slug === wanted ? ' aria-current="page"' : ""}>${this.esc(g.title)}${g.mine ? " (yours)" : ""}</a>`).join("");
    await this.show(wanted);
  },

  async show(slug) {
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
      body.innerHTML = UI.errorState({ title: "This guide could not load", text: "Open another guide, or reload the page." });
      return;
    }
    if (!document.getElementById("guideBody")) return; // the person has gone to another page while it loaded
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
