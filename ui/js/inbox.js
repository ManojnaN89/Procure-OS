/** The personal inbox and supplier Messages share the same reader and attachment controls. */
const Inbox = {
  link(url, label) {
    return `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)}</a>`;
  },

  body(text, html) {
    const urls = new Set();
    const plain = String(text || "")
      .split(/(https?:\/\/[^\s<>"']*[^\s<>"'.,;:)])/gi)
      .map((part, i) => {
        if (i % 2 === 0) return UI.documentText(part);
        urls.add(part);
        return this.link(part, part);
      }).join("");
    const template = document.createElement("template");
    template.innerHTML = html || "";
    const extra = [];
    for (const link of template.content.querySelectorAll("a[href]")) {
      const href = link.getAttribute("href");
      if (!/^https?:\/\//i.test(href) || urls.has(href)) continue;
      urls.add(href);
      extra.push(this.link(href, link.textContent.trim() || href));
    }
    return `<div class="inbox-text">${plain || UI.recordEmpty("No message text.")}</div>` +
      (extra.length ? `<ul class="inbox-links">${extra.map((link) => `<li>${link}</li>`).join("")}</ul>` : "");
  },

  mount(host, { title, path, request, firstId, instantSearch = false, full = false, recordHref, split = false, linkedDocument,
    backHref = "#/emails", backLabel = "Back to emails" }) {
    const staff = split === "staff";
    const noun = split === true ? "message" : "email";
    const emptyReader = () => UI.card({ cls: staff ? "staff-inbox-empty" : "portal-message-empty",
      body: UI.emptyState({ title: staff ? "Select an email" : "Select a message", compact: true }) });
    host.innerHTML = `<div class="page-header"><h1>${escapeHtml(title)}</h1></div>
      ${split ? `<div class="${staff ? "staff-inbox-workspace" : "portal-message-workspace"}${full ? " has-record" : ""}">
        <div class="${staff ? "staff-inbox-list" : "portal-message-list"}">` : ""}
      <form class="inbox-search" role="search">
        <div class="field"><label for="inboxQuery">Search ${title.toLowerCase()}</label>
          <input id="inboxQuery" type="search" maxlength="200"></div>
        ${instantSearch ? "" : '<button type="submit" class="btn">Search</button>'}
      </form>
      <div data-inbox-list aria-live="polite"></div>
      <div class="inbox-more" data-inbox-more hidden>
        <button type="button" class="btn">Load more</button><span role="status"></span>
      </div>${split ? "</div>" : ""}<div data-inbox-record>${recordHref ? "" : `<dialog class="inbox-reader" aria-labelledby="inboxSubject">
        <div class="inbox-reader-header"><h2 id="inboxSubject">Email</h2>
          <form method="dialog"><button class="btn btn-sm" type="submit">Close</button></form></div>
        <div class="inbox-reader-content"></div></dialog>`}${split && !full ? emptyReader() : ""}</div>${split ? "</div>" : ""}`;
    const search = host.querySelector(".inbox-search");
    const list = host.querySelector("[data-inbox-list]");
    const more = host.querySelector("[data-inbox-more]");
    const moreButton = more.querySelector("button");
    const moreStatus = more.querySelector("[role=status]");
    const record = host.querySelector("[data-inbox-record]");
    const legacy = record.querySelector("dialog");
    let panel = legacy;
    const readIds = new Set();
    let items = [];
    let next = null;
    let query = "";
    let listRequest = 0;
    let opened = 0;
    let previewUrl;
    let previewRequest = 0;
    let disposed = false;
    let selected = full ? firstId : "";

    const revokePreview = () => {
      previewRequest += 1;
      if (previewUrl) URL.revokeObjectURL(previewUrl);
      previewUrl = undefined;
    };
    const resetPanel = () => {
      opened += 1;
      revokePreview();
    };
    legacy?.addEventListener("close", resetPanel);

    const paint = () => {
      if (!items.length) {
        list.innerHTML = UI.emptyState({ title: query ? `No matching ${noun}s` : `No ${noun}s yet` });
        return;
      }
      list.innerHTML = `<ul class="inbox-list">${items.map((msg) => {
        const unread = msg.unread && !readIds.has(msg.id);
        const current = split && String(msg.id) === selected ? ' aria-current="true"' : "";
        return `<li><button type="button" class="inbox-row" data-email="${msg.id}"${unread ? " data-unread" : ""}${current}>
          <span class="inbox-subject">${unread ? '<span class="inbox-unread"><span class="sr-only">Unread </span></span>' : ""}
            ${UI.documentText(msg.subject || "(No subject)")}</span>
          <span class="inbox-sender">${escapeHtml(msg.from_addr || "")}</span>
          ${msg.attachment_count ? '<i class="ti ti-paperclip" role="img" aria-label="Has attachments"></i>' : ""}
          <time datetime="${escapeHtml(msg.sent_at)}">${UI.dateTime(msg.sent_at)}</time>
        </button></li>`;
      }).join("")}</ul>`;
    };

    const load = async (append = false) => {
      const turn = ++listRequest;
      moreButton.disabled = true;
      moreStatus.textContent = "";
      if (!append) {
        items = [];
        next = null;
        more.hidden = true;
        list.innerHTML = UI.loadingState(3, `Loading ${noun}s…`);
      }
      const before = append ? next : null;
      try {
        // Use a request body so search terms stay out of access logs.
        const response = query
          ? await request(`${path}/search`, { method: "POST", body: { q: query, before_id: before } })
          : await request(before === null ? path : `${path}?before_id=${before}`);
        const page = await response.json();
        if (disposed || turn !== listRequest) return;
        items.push(...page.items);
        next = page.next_before_id;
        more.hidden = next === null;
        paint();
      } catch {
        if (disposed || turn !== listRequest) return;
        if (append) moreStatus.textContent = `More ${noun}s could not load. Try again.`;
        else list.innerHTML = UI.errorState({
          title: `${title} could not load`,
          action: '<button type="button" class="btn" data-retry>Try again</button>',
        });
      } finally {
        if (turn === listRequest) moreButton.disabled = false;
      }
    };

    const fetchAttachment = async (button, surface, msg, file, turn) => {
      const preview = button.dataset.action === "preview";
      const notice = surface.querySelector("[data-attachment-status]");
      const target = surface.querySelector("[data-attachment-preview]");
      if (preview) {
        target.replaceChildren();
        revokePreview();
      }
      const fileRequest = previewRequest;
      button.disabled = true;
      notice.textContent = preview ? "Loading preview…" : "Preparing download…";
      const current = () => !disposed && surface.isConnected && turn === opened && (!preview || fileRequest === previewRequest);
      try {
        const url = `${path}/${msg.id}/attachments/${file.id}${preview ? "?preview=true" : ""}`;
        const blob = await (await request(url)).blob();
        if (!current()) return;
        if (preview) {
          const type = blob.type.split(";")[0];
          const text = type === "text/plain";
          const image = ["image/gif", "image/jpeg", "image/png", "image/webp"].includes(type);
          if (!text && !image && type !== "application/pdf") throw new Error("Preview unavailable");
          const viewer = document.createElement(text ? "pre" : image ? "img" : "iframe");
          if (text) viewer.textContent = await blob.text();
          if (!current()) return;
          if (!text) {
            viewer.src = previewUrl = URL.createObjectURL(blob);
            if (image) viewer.alt = file.filename;
            else viewer.title = `Preview of ${file.filename}`;
          }
          const close = document.createElement("button");
          close.type = "button";
          close.className = "btn btn-sm";
          close.textContent = "Close preview";
          close.addEventListener("click", () => {
            target.replaceChildren();
            revokePreview();
            button.focus();
          });
          target.replaceChildren(close, viewer);
          close.focus();
        } else {
          const download = document.createElement("a");
          download.href = URL.createObjectURL(blob);
          download.download = file.filename;
          download.click();
          setTimeout(() => URL.revokeObjectURL(download.href), 1000);
          if (recordHref) UI.actionToast({ outcome: "Attachment downloaded", detail: file.filename, href: recordHref(msg.id) });
        }
        notice.textContent = "";
      } catch {
        if (current()) notice.textContent = "The attachment could not be opened. Try again.";
      } finally {
        button.disabled = false;
      }
    };

    const open = async (id, opener) => {
      if (!/^\d+$/.test(id)) {
        UI.toast("Email could not open. Check the link.", "error");
        return;
      }
      resetPanel();
      const turn = opened;
      const loading = UI.loadingState(2, "Opening email…");
      if (full) {
        host.querySelector(".page-header").hidden = true;
        if (!split) search.hidden = list.hidden = true;
        record.innerHTML = loading;
      } else if (legacy) {
        legacy.querySelector(".inbox-reader-content").innerHTML = loading;
        if (!legacy.open) legacy.showModal();
      } else if (staff && window.matchMedia("(min-width: 1080px)").matches) {
        selected = id;
        list.querySelector("[aria-current]")?.removeAttribute("aria-current");
        opener?.setAttribute("aria-current", "true");
        record.innerHTML = UI.sidePanel({ id: "inboxReader", title: "Email", body: loading });
        panel = record.firstElementChild;
        UI.bindPanel(panel, { opener, onClose: () => {
          resetPanel();
          selected = "";
          list.querySelector("[aria-current]")?.removeAttribute("aria-current");
          record.innerHTML = emptyReader();
        } });
      } else {
        panel = UI.openPreview(record, { id: "inboxReader", title: "Email", body: loading }, { opener, onClose: resetPanel });
        panel.classList.add("inbox-reader");
      }
      const surface = full ? record : panel;
      const current = () => !disposed && surface.isConnected && turn === opened && (!legacy || legacy.open);
      try {
        const msg = await (await request(`${path}/${id}`)).json();
        if (!current()) return;
        const subject = msg.subject || "(No subject)";
        const linked = staff && msg.linked_id ? TrailPageView.recordLink(msg.linked_id) : "";
        const linkedRecord = linked ? `<a class="btn btn-sm" href="${escapeHtml(linked)}">Open document</a>` : "";
        const related = linkedDocument?.(msg);
        const relatedLink = related ? UI.documentNumber(related.number, { href: related.href, stacked: true }) : "";
        const unread = !readIds.has(msg.id) && (msg.unread ?? items.find((item) => item.id === msg.id)?.unread ?? true);
        const status = UI.statusChip(unread ? "Unread" : "Read", unread ? "waiting" : "info");
        const facts = [["From", escapeHtml(msg.from_addr || "")], ["To", escapeHtml(msg.recipients.join(", "))],
          ["Sent", UI.dateTime(msg.sent_at)]];
        const attachments = msg.attachments || [];
        const files = attachments.length ? UI.decisionBar({ label: "Attachment actions",
          fields: `<label class="field">Attachment<select data-inbox-file>${attachments.map((file, index) =>
            `<option value="${index}">${escapeHtml(file.filename)}</option>`).join("")}</select></label>`,
          actions: '<button type="button" class="btn btn-sm" data-action="preview">Preview</button><button type="button" class="btn btn-sm" data-action="download">Download</button>',
        }) : "";
        const preview = '<div data-attachment-preview class="inbox-preview"></div><p data-attachment-status role="status"></p>';
        const message = this.body(msg.body_text, msg.body_html) + '<p data-read-status role="status"></p>';
        const activity = [{ title: "Email sent", date: msg.sent_at }];
        if (full) {
          surface.innerHTML = UI.objectHeader({ title: subject, status, facets: facts,
            actions: `<a href="${escapeHtml(backHref)}" class="btn">${escapeHtml(backLabel)}</a>${linkedRecord}` }) +
            `<div class="doc-layout u-mt-3"><div class="doc-main">${UI.card({ body: message + preview })}</div>
              <aside class="doc-side">${relatedLink ? UI.card({ title: "Linked document", body: relatedLink }) : ""}
              ${UI.card({ title: "Attachments", body: files || UI.recordEmpty("No attachments.") })}
              ${UI.card({ title: "History", body: UI.historyTable(activity) })}</aside></div>`;
        } else if (legacy) {
          surface.querySelector(".inbox-reader-content").innerHTML = UI.facets(facts) + message + preview + files;
        } else {
          UI.refreshPanel(panel, { id: "inboxReader", title: subject, status, facets: facts,
            href: recordHref?.(msg.id),
            body: message + preview + (relatedLink ? UI.formSection("Linked document", relatedLink) : "")
              + UI.formSection("History", UI.historyTable(activity)),
            footer: linkedRecord + files });
        }
        const heading = surface.querySelector(full ? "h1" : "h2");
        heading.innerHTML = UI.documentText(subject);
        const picker = surface.querySelector("[data-inbox-file]");
        if (picker) {
          const previewButton = surface.querySelector('[data-action="preview"]');
          const sync = () => { previewButton.hidden = !attachments[Number(picker.value)]?.previewable; };
          picker.addEventListener("change", () => {
            revokePreview();
            surface.querySelector("[data-attachment-preview]").replaceChildren();
            surface.querySelector("[data-attachment-status]").textContent = "";
            sync();
          });
          sync();
          surface.querySelectorAll("[data-action]").forEach((button) => button.addEventListener("click", () =>
            fetchAttachment(button, surface, msg, attachments[Number(picker.value)], turn)));
        }
        if (unread) {
          try {
            await request(`${path}/${id}/read`, { method: "POST" });
            if (disposed) return;
            readIds.add(msg.id);
            const row = list.querySelector(`[data-email="${msg.id}"]`);
            row?.removeAttribute("data-unread");
            row?.querySelector(".inbox-unread")?.remove();
            if (current()) {
              surface.querySelector(".suite-heading .pill")?.replaceWith(document.createRange().createContextualFragment(UI.statusChip("Read", "info")));
              if (recordHref) UI.actionToast({ outcome: "Email marked as read", href: recordHref(msg.id) });
            }
          } catch {
            if (current()) surface.querySelector("[data-read-status]").textContent = "This email could not be marked as read.";
          }
        }
      } catch {
        if (current()) (full ? surface : surface.querySelector(".inbox-reader-content, .suite-side-body")).innerHTML = UI.errorState({
          title: "Email could not open", text: "Return to the email list and try again.",
          action: full ? `<a href="${escapeHtml(backHref)}" class="btn">${escapeHtml(backLabel)}</a>` : "",
        });
      }
    };

    const input = search.querySelector("input");
    const applySearch = (value) => {
      if (query === value) return;
      query = value;
      return load();
    };
    const searchFilter = instantSearch ? UI.bindSearch(input, applySearch) : null;
    search.addEventListener("submit", (event) => {
      event.preventDefault();
      if (searchFilter) void searchFilter.apply(event);
      else void applySearch(input.value.trim());
    });
    moreButton.addEventListener("click", () => load(true));
    list.addEventListener("click", (event) => {
      if (event.target.closest("[data-retry]")) return load();
      const button = event.target.closest("[data-email]");
      if (!button) return;
      if ((split && full) || (split === true && window.matchMedia("(min-width: 801px)").matches)) {
        location.hash = recordHref(button.dataset.email);
      } else open(button.dataset.email, button);
    });
    if (!full || split) load();
    if (firstId) open(firstId);
    return () => {
      searchFilter?.cancel();
      disposed = true;
      if (panel?.open) {
        UI.moveToasts(panel);
        panel.close();
      }
      resetPanel();
    };
  },
};
