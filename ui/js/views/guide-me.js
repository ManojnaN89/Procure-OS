/**
 * Help: the short guides in docs/guides/, one per role. The person's own guide opens first, at the top of the page;
 * the other guides are one click away below it. The text comes from the server as markdown and is drawn here as text:
 * everything is escaped before the few markers we understand (headings, lists, tables, **bold**, `code`, links to
 * another guide) are turned into elements. A name in bold that is also a screen in this person's menu becomes a link
 * to that screen, so a guide points at the real screens rather than a stale picture of them.
 */
const GuideMeView = {
  foundScreens: [],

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
      if (!this.foundScreens.some((s) => s.label === label)) this.foundScreens.push({ label, href });
      return `<a href="${this.esc(href)}"><strong>${text}</strong></a>`;
    });
    return out;
  },

  markdown(md) {
    const lines = md.replace(/\r\n/g, "\n").split("\n");
    const html = [];
    let i = 0;
    const cell = (c) => `<td style="padding:var(--space-2) var(--space-3);border-top:1px solid var(--color-border);vertical-align:top;">${this.inline(c.trim())}</td>`;
    while (i < lines.length) {
      const line = lines[i];
      if (/^# /.test(line)) { html.push(`<h2 style="margin:0 0 var(--space-3);font-size:var(--text-xl);">${this.inline(line.slice(2))}</h2>`); i++; continue; }
      if (/^## /.test(line)) { html.push(`<h3 style="margin:var(--space-5) 0 var(--space-2);font-size:var(--text-md);">${this.inline(line.slice(3))}</h3>`); i++; continue; }
      if (/^\|/.test(line)) {
        const rows = [];
        while (i < lines.length && /^\|/.test(lines[i])) { rows.push(lines[i]); i++; }
        const split = (r) => r.replace(/^\||\|$/g, "").split("|");
        const head = split(rows[0]);
        const body = rows.slice(2).map(split);
        html.push(`<div class="table-wrap" style="margin:var(--space-3) 0;"><table class="data-table"><thead><tr>${head.map((h) => `<th>${this.inline(h.trim())}</th>`).join("")}</tr></thead><tbody>${body.map((r) => `<tr>${r.map(cell).join("")}</tr>`).join("")}</tbody></table></div>`);
        continue;
      }
      if (/^(- |\d+\. )/.test(line)) {
        const ordered = /^\d+\. /.test(line);
        const items = [];
        while (i < lines.length && /^(- |\d+\. )/.test(lines[i])) { items.push(lines[i].replace(/^(- |\d+\. )/, "")); i++; }
        const tag = ordered ? "ol" : "ul";
        html.push(`<${tag} style="margin:var(--space-2) 0;padding-left:var(--space-5);font-size:var(--text-base);line-height:1.7;">${items.map((t) => `<li>${this.inline(t)}</li>`).join("")}</${tag}>`);
        continue;
      }
      if (line.trim() === "") { i++; continue; }
      const para = [];
      while (i < lines.length && lines[i].trim() !== "" && !/^(#|\||- |\d+\. )/.test(lines[i])) { para.push(lines[i]); i++; }
      html.push(`<p style="margin:var(--space-2) 0;font-size:var(--text-base);line-height:1.7;color:var(--color-text-secondary);">${this.inline(para.join(" "))}</p>`);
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
      <div class="doc-layout" style="align-items:start;">
        <div class="doc-main">
          <div class="panel" id="guideBody">${UI.loadingState(4)}</div>
        </div>
        <aside class="doc-side">
          <section class="card" aria-labelledby="yourGuideTitle">
            <div class="card-head"><h2 class="card-title" id="yourGuideTitle">Your guide</h2></div>
            <div class="card-body" id="yourGuideBody"><span class="cell-muted">Loading…</span></div>
          </section>
          <section class="card" aria-labelledby="allGuidesTitle">
            <div class="card-head"><h2 class="card-title" id="allGuidesTitle">All guides</h2></div>
            <div class="card-body">
              <p class="cell-muted" style="margin:0 0 var(--space-2);font-size:var(--text-sm);">The guide for this person's role is marked “yours”.</p>
              <nav id="guideTabs" aria-label="Guides" style="display:flex;flex-direction:column;gap:var(--space-1);"><span class="cell-muted">Loading…</span></nav>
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
      if (tabs) tabs.innerHTML = `<p class="cell-muted" style="margin:0;">The guide list could not load.</p>`;
      const yours = document.getElementById("yourGuideBody");
      if (yours) yours.innerHTML = `<p class="cell-muted" style="margin:0;">Your guide could not be opened.</p>`;
      return;
    }
    const wanted = params && params.id && list.guides.some((g) => g.slug === params.id) ? params.id : list.start;
    const tabs = document.getElementById("guideTabs");
    if (!tabs) return; // the person has gone to another page
    tabs.innerHTML = list.guides.map((g) => `<a class="btn btn-sm${g.slug === wanted ? " btn-primary" : ""}" href="#/help/${this.esc(g.slug)}" data-guide="${this.esc(g.slug)}"${g.slug === wanted ? ' aria-current="page"' : ""}>${this.esc(g.title)}${g.mine ? " (yours)" : ""}</a>`).join("");
    const mine = list.guides.filter((g) => g.mine);
    const yours = document.getElementById("yourGuideBody");
    if (yours) {
      yours.innerHTML = mine.length
        ? `<div class="btn-row">${mine.map((g) => `<a class="btn btn-sm" href="#/help/${this.esc(g.slug)}">${this.esc(g.title)}</a>`).join("")}</div>
           <p class="cell-muted" style="margin:var(--space-2) 0 0;font-size:var(--text-sm);">${mine.length === 1 ? "This is the guide for your role." : "These are the guides for your roles."}</p>`
        : `<p style="margin:0;font-size:var(--text-sm);">Your role has no separate guide. Start with <a href="#/help/overview">How a purchase flows</a>.</p>`;
    }
    await this.show(wanted);
  },

  async show(slug) {
    const body = document.getElementById("guideBody");
    if (!body || !slug) {
      if (body) body.innerHTML = UI.emptyState({ title: "There are no guides yet", text: "An administrator can add one for each role.", icon: "ti-help" });
      return;
    }
    this.foundScreens = [];
    try {
      const g = await API.getJSON(`/api/guides/${encodeURIComponent(slug)}`);
      if (!document.getElementById("guideBody")) return; // the person has gone to another page while it loaded
      const links = this.foundScreens.length
        ? `<div style="margin-top:var(--space-4);padding-top:var(--space-3);border-top:1px solid var(--color-border);">
            <div class="cell-muted" style="font-weight:var(--weight-semibold);margin-bottom:var(--space-2);">Screens named in this guide</div>
            <div class="btn-row">${this.foundScreens.map((s) => `<a class="btn btn-sm" href="${this.esc(s.href)}">${this.esc(s.label)}</a>`).join("")}</div>
          </div>`
        : "";
      body.innerHTML = `${this.markdown(g.markdown)}${links}`;
    } catch {
      body.innerHTML = UI.errorState({ title: "This guide could not load", text: "Open another guide, or reload the page." });
    }
  },
};
