const PortalMessages = {
  render(host, id) {
    if (id) return this.detail(host, id);
    host.innerHTML = `${PortalUI.heading("Messages")}<div class="portal-stack" data-message-list></div>`;
    const list = host.querySelector("[data-message-list]");
    return PortalUI.load(list, "Loading messages…", () => this.all(), (messages) => {
      list.innerHTML = messages.length ? UI.card({ cls: "portal-list-card", body: PortalUI.grid("Messages", [
        { key: "from", label: "From", width: 200 }, { key: "doc", label: "Related to", width: 200 }, { key: "subject", label: "Subject" },
        { key: "date", label: "Date", width: 110 },
      ], messages.map((message) => ({ key: message.id, cells: {
        from: escapeHtml(message.from_name || "Buyer"), doc: escapeHtml(message.linked_id || "—"),
        subject: `${message.unread ? '<span class="portal-unread-dot" aria-label="Unread"></span>' : ""}<span${message.unread ? ' class="portal-unread"' : ""}>${escapeHtml(message.subject || "(No subject)")}</span>`,
        date: PortalUI.short(message.sent_at),
      }, values: { date: message.sent_at } }))) }) : UI.emptyState({ title: "No messages", compact: true });
      PortalUI.bindTables(list);
      const table = list.querySelector(".suite-table-scroll");
      if (table) table.dataset.portalBound = "", UI.bindTable(table, { onOpen: (key) => { location.hash = `#/messages/${encodeURIComponent(key)}`; } });
    });
  },

  async all() {
    const rows = [];
    let before = null;
    do {
      const page = await PortalAPI.json(`/messages${before ? "?before_id=" + encodeURIComponent(before) : ""}`);
      rows.push(...page.items);
      before = page.next_before_id ?? null;
    } while (before);
    return rows;
  },

  detail(host, id) {
    host.innerHTML = `${UI.backLink("#/messages", "Messages")}<div class="portal-stack" data-message></div>`;
    const body = host.querySelector("[data-message]");
    return PortalUI.load(body, "Loading the message…", () => PortalAPI.json(`/messages/${encodeURIComponent(id)}`), (message) => {
      const route = { po: "orders", rfq: "rfqs" }[message.linked_type];
      const link = route && message.linked_id ? `<a href="#/${route}/${encodeURIComponent(message.linked_id)}">${escapeHtml(message.linked_id)}</a>` : "";
      body.innerHTML = `<div class="portal-title"><h1>${escapeHtml(message.subject || "(No subject)")}</h1></div>
        <p class="portal-facts-line">${[PortalUI.fact("From", message.from_name || ""), link ? `Related to ${link}` : "", PortalUI.date(message.sent_at, true)].filter(Boolean).join(" · ")}</p>
        <section class="card"><div class="portal-message-body">${escapeHtml(message.body_text || "")}</div></section>`;
      if (message.unread) {
        void PortalAPI.json(`/messages/${encodeURIComponent(id)}/read`, { method: "POST" }).then(() => {
          PortalWork.invalidate();
          PortalWork.get().catch(() => {});
        }).catch(() => {});
      }
    });
  },
};
