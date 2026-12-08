// The email thread of one order or quotation request with its supplier(s): what we sent, what the supplier wrote with the
// one line of what the system understood, and a box to reply. One component for both pages.
//   MessageThread.mount(host, { path: "/api/purchase-orders/PO-1" | "/api/rfqs/RFQ-1", ref, label: "order" | "RFQ", onCount })
// A list of suppliers is drawn only when there is more than one (a quotation request); the thread of one is drawn alone.
// The server sends every sentence; no figure is worked out here.
const MessageThread = {
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  clip: '<i class="ti ti-paperclip" aria-hidden="true"></i>',

  /** The number to show on the tab: all the mails of all the suppliers. */
  count(data) {
    return (data.suppliers || []).reduce((sum, s) => sum + s.count, 0);
  },

  async mount(host, options) {
    if (!host) return;
    UI.loadStyles("/css/record-page.css", "/css/message-thread.css");
    host.innerHTML = UI.loadingState(3, "Loading the messages…");
    let data;
    try {
      data = await API.getJSON(`${options.path}/messages`);
    } catch (error) {
      if (host.isConnected) host.innerHTML = error.status === 403
        ? UI.noAccess({ what: "these messages", error }) : UI.errorState({ title: "The messages could not load", text: "Reload the page to try again." });
      return;
    }
    if (!host.isConnected) return;
    options.onCount?.(this.count(data), data.suppliers.reduce((sum, s) => sum + s.unanswered, 0));
    this.draw(host, options, data, options.chosen || data.suppliers.find((s) => s.unanswered)?.code || data.suppliers[0]?.code);
  },

  draw(host, options, data, chosen) {
    const suppliers = data.suppliers || [];
    if (!suppliers.length) {
      host.innerHTML = UI.emptyState({ title: "No suppliers to write to", compact: true });
      return;
    }
    const current = suppliers.find((s) => s.code === chosen) || suppliers[0];
    const list = suppliers.length > 1 ? `<nav class="msg-list card" aria-label="Suppliers">${suppliers.map((s) => this.listItem(s, s.code === current.code)).join("")}</nav>` : "";
    host.innerHTML = `<div class="msg-split${list ? "" : " is-single"}">${list}<section class="card msg-pane" aria-label="Messages with ${this.esc(current.name)}">
      <header class="msg-pane-head"><span>${this.esc(current.name)}${this.who(current)}</span><small>Oldest first</small></header>
      <div class="msg-thread" role="log">${current.messages.length ? current.messages.map((m) => this.bubble(m, current)).join("")
        : '<p class="cell-muted msg-empty">Nothing has been sent to or received from this supplier about this ' + this.esc(options.label) + " yet.</p>"}</div>
      ${this.replyBox(current, options)}</section></div>`;
    host.querySelectorAll("[data-msg-supplier]").forEach((item) => item.addEventListener("click", (event) => {
      event.preventDefault();
      this.draw(host, options, data, item.dataset.msgSupplier);
    }));
    host.querySelectorAll("[data-msg-file]").forEach((link) => link.addEventListener("click", async (event) => {
      event.preventDefault();
      const res = await Auth.fetch(`${API.base}${link.dataset.msgFile}`);
      if (res.ok) await API.downloadResponse(res, link.dataset.msgName || "attachment");
    }));
    const thread = host.querySelector(".msg-thread");
    if (thread && thread.lastElementChild) thread.scrollTop = Math.max(0, thread.lastElementChild.offsetTop - thread.offsetTop - 8);
    this.wireReply(host, options, current);
  },

  who(supplier) {
    const bits = [supplier.contact, supplier.address].filter(Boolean);
    return bits.length ? ` <small class="msg-who">· ${this.esc(bits.join(" · "))}</small>` : "";
  },

  listItem(s, active) {
    return `<a href="#" class="msg-supplier${active ? " is-active" : ""}" data-msg-supplier="${this.esc(s.code)}" ${active ? 'aria-current="true"' : ""}>
      <span class="msg-supplier-top"><strong>${this.esc(s.name)}</strong>${s.unanswered
        ? `<span class="cx-tab-count is-hot" title="${plural(s.unanswered, "message")} waiting for your reply">${s.unanswered}</span>`
        : `<small>${s.last_at ? UI.date(s.last_at, { short: true }) : ""}</small>`}</span>
      <span class="msg-supplier-line">${this.esc([s.contact, s.address].filter(Boolean).join(" · ") || "No contact on file")}</span>
      <span class="msg-supplier-line">${this.esc(s.preview || "No messages yet")}</span></a>`;
  },

  bubble(m, supplier) {
    const mine = m.direction === "out";
    const to = mine ? ` <span class="msg-arrow">→ ${this.esc(supplier.name)}</span>` : "";
    const files = (m.attachments || []).map((f) => `<a class="msg-att" href="#" data-msg-file="${this.esc(f.href)}" data-msg-name="${this.esc(f.name)}">${this.clip}${this.esc(f.name)}</a>`).join("");
    const failed = mine && m.status && m.status !== "sent"
      ? `<div class="msg-status">${m.status === "failed" ? "Not sent: the mail server refused it" : "Waiting to be sent"}</div>` : "";
    return `<article class="msg ${mine ? "is-out" : "is-in"}">
      <div class="msg-head"><span><b>${m.automated ? `<span class="po-auto">${this.esc(m.sender)}</span>` : this.esc(m.sender)}</b>${to}</span><time datetime="${this.esc(m.at)}">${UI.dateTime(m.at)}</time></div>
      <div class="msg-body">${this.esc(m.body).replace(/\n/g, "<br>")}</div>${files ? `<div class="msg-atts">${files}</div>` : ""}${failed}
      ${m.understood ? `<div class="msg-read"><span class="msg-read-tag">Read by system</span><span>${this.esc(m.understood)}</span></div>` : ""}</article>`;
  },

  replyBox(supplier, options) {
    if (!supplier.address) return `<div class="msg-reply"><p class="cell-muted u-m-0">This supplier has no contact email on file. Add one on the supplier page first.</p></div>`;
    return `<form class="msg-reply" data-msg-reply>
      <label class="sr-only" for="msgBody">Write to ${this.esc(supplier.name)}</label>
      <textarea id="msgBody" rows="3" maxlength="5000" placeholder="Write to ${this.esc(supplier.name)} about this ${this.esc(options.label)}…"></textarea>
      <div class="msg-reply-row"><span class="cell-muted" data-msg-note role="status"></span><button type="submit" class="btn btn-primary" disabled>Send</button></div></form>`;
  },

  wireReply(host, options, supplier) {
    const form = host.querySelector("[data-msg-reply]");
    if (!form) return;
    const area = form.querySelector("textarea");
    const send = form.querySelector("button");
    const note = form.querySelector("[data-msg-note]");
    area.addEventListener("input", () => { send.disabled = !area.value.trim(); });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      send.disabled = true;
      note.textContent = "Sending…";
      const res = await API.postJSON(`${options.path}/messages`, { body: area.value, supplier: supplier.code });
      if (!res.ok) {
        note.textContent = res.data?.detail || "The message was not sent. Try again.";
        send.disabled = false;
        return;
      }
      await this.mount(host, { ...options, chosen: supplier.code });
    });
  },
};
