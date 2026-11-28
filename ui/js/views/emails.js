/**
 * Development and demo only (backend: platform/dev_switch.py; remove before release). The emails sent to the user the
 * super admin switched to, newest first, read from Mailpit. Read only; the links in an email work as they do from a
 * mailbox (approve by email, supplier links).
 */
const EmailsView = {
  when(iso) {
    if (!iso) return "—";
    return new Date(iso).toLocaleString(AppConfig.currencyLocale, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  },

  /** The text of an email as text, with every web address made a link that opens in a new tab. */
  linkify(text) {
    return String(text)
      .split(/(https?:\/\/[^\s<>"']*[^\s<>"'.,;:)])/g)
      .map((part, i) => (i % 2 ? `<a href="${escapeHtml(part)}" target="_blank" rel="noopener">${escapeHtml(part)}</a>` : escapeHtml(part)))
      .join("");
  },

  async render(container, params = {}) {
    container.innerHTML = `
      <div class="page-header">
        <h1>Emails</h1>
        <p>The emails sent to this user, newest first. Development only: read from Mailpit.</p>
      </div>
      <div class="panel" id="mailBody" hidden></div>
      <div class="table-wrap" id="mailList"><div class="empty-state">Loading…</div></div>`;
    if (params.id) this.show(params.id);
    let rows;
    try {
      rows = await API.getJSON("/api/dev/emails");
    } catch (error) {
      const list = document.getElementById("mailList");
      if (list) list.innerHTML = error && error.status === 403 ? UI.noAccess({ what: "the emails", error }) : UI.errorState({ title: "The emails could not load", text: "Is Mailpit running?" });
      return;
    }
    const list = document.getElementById("mailList");
    if (!list) return; // the person has already gone to another page
    list.innerHTML = rows.length
      ? `<table class="data-table"><thead><tr><th>Subject</th><th>From</th><th>Sent</th></tr></thead><tbody>
          ${rows.map((m) => `<tr class="clickable" data-mail="${escapeHtml(m.id)}"><td><a href="#/emails/${escapeHtml(m.id)}">${escapeHtml(m.subject || "(no subject)")}</a><div class="cell-muted u-text-xs">${escapeHtml(m.snippet || "")}</div></td><td class="cell-muted">${escapeHtml(m.from)}</td><td class="cell-muted">${this.when(m.date)}</td></tr>`).join("")}
        </tbody></table>`
      : `<div class="empty-state">No emails sent to this user yet.</div>`;
    list.querySelectorAll("tr[data-mail]").forEach((tr) =>
      tr.addEventListener("click", (e) => {
        if (e.target.closest("a")) return;
        window.location.hash = `#/emails/${tr.dataset.mail}`;
      }),
    );
  },

  async show(id) {
    const box = document.getElementById("mailBody");
    if (!box) return;
    box.hidden = false;
    box.innerHTML = `<div class="empty-state">Loading…</div>`;
    try {
      const m = await API.getJSON(`/api/dev/emails/${encodeURIComponent(id)}`);
      box.innerHTML = `
        <div class="panel-row"><h2 class="panel-title">${escapeHtml(m.subject || "(no subject)")}</h2><a class="btn btn-sm" href="#/emails">Close</a></div>
        <p class="cell-muted u-text-sm">From ${escapeHtml(m.from)} · ${this.when(m.date)}</p>
        <div class="mail-text" style="white-space:pre-wrap;overflow-wrap:anywhere;font-size:var(--text-sm);line-height:1.5;">${this.linkify(m.text || "")}</div>`;
    } catch {
      box.innerHTML = `<div class="empty-state">Could not open this email.</div>`;
    }
  },
};
