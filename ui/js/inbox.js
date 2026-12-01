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
        if (i % 2 === 0) return escapeHtml(part);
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
    return `<div class="inbox-text">${plain}</div>` +
      (extra.length ? `<ul class="inbox-links">${extra.map((link) => `<li>${link}</li>`).join("")}</ul>` : "");
  },

  mount(host, { title, path, request, firstId, instantSearch = false }) {
    host.innerHTML = `<div class="page-header"><h1>${escapeHtml(title)}</h1></div>
      <form class="inbox-search" role="search">
        <div class="field"><label for="inboxQuery">Search ${title.toLowerCase()}</label>
          <input id="inboxQuery" type="search" maxlength="200"></div>
        ${instantSearch ? "" : '<button type="submit" class="btn">Search</button>'}
      </form>
      <div data-inbox-list aria-live="polite"></div>
      <div class="inbox-more" data-inbox-more hidden>
        <button type="button" class="btn">Load more</button><span role="status"></span>
      </div>
      <dialog class="inbox-reader" aria-labelledby="inboxSubject">
        <div class="inbox-reader-header">
          <h2 id="inboxSubject">Email</h2>
          <form method="dialog"><button type="submit" class="btn btn-sm" autofocus>Close</button></form>
        </div>
        <div class="inbox-reader-content"></div>
      </dialog>`;
    const search = host.querySelector(".inbox-search");
    const list = host.querySelector("[data-inbox-list]");
    const more = host.querySelector("[data-inbox-more]");
    const moreButton = more.querySelector("button");
    const moreStatus = more.querySelector("[role=status]");
    const panel = host.querySelector("dialog");
    const subject = panel.querySelector("h2");
    const content = panel.querySelector(".inbox-reader-content");
    const readIds = new Set();
    let items = [];
    let next = null;
    let query = "";
    let listRequest = 0;
    let opened = 0;
    let previewUrl;
    let previewRequest = 0;
    let disposed = false;

    const revokePreview = () => {
      previewRequest += 1;
      if (previewUrl) URL.revokeObjectURL(previewUrl);
      previewUrl = undefined;
    };
    const resetPanel = () => {
      opened += 1;
      revokePreview();
      subject.textContent = "Email";
      content.replaceChildren();
    };
    panel.addEventListener("close", () => {
      if (!panel.open) resetPanel();
    });

    const paint = () => {
      if (!items.length) {
        list.innerHTML = UI.emptyState({ title: query ? "No matching emails" : "No emails yet" });
        return;
      }
      list.innerHTML = `<ul class="inbox-list">${items.map((msg) => {
        const unread = msg.unread && !readIds.has(msg.id);
        return `<li><button type="button" class="inbox-row" data-email="${msg.id}"${unread ? " data-unread" : ""}>
          <span class="inbox-subject">${unread ? '<span class="inbox-unread"><span class="sr-only">Unread </span></span>' : ""}
            ${escapeHtml(msg.subject || "(No subject)")}</span>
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
        list.innerHTML = UI.loadingState(3, "Loading emails…");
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
        if (append) moreStatus.textContent = "More emails could not load. Try again.";
        else list.innerHTML = UI.errorState({
          title: "Emails could not load",
          action: '<button type="button" class="btn" data-retry>Try again</button>',
        });
      } finally {
        if (turn === listRequest) moreButton.disabled = false;
      }
    };

    const fetchAttachment = async (button, msg, file, turn) => {
      const preview = button.dataset.action === "preview";
      const notice = content.querySelector("[data-attachment-status]");
      const target = content.querySelector("[data-attachment-preview]");
      if (preview) {
        target.replaceChildren();
        revokePreview();
      }
      const fileRequest = previewRequest;
      button.disabled = true;
      notice.textContent = preview ? "Loading preview…" : "Preparing download…";
      const current = () => !disposed && panel.open && turn === opened && (!preview || fileRequest === previewRequest);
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
        }
        notice.textContent = "";
      } catch {
        if (current()) notice.textContent = "The attachment could not be opened. Try again.";
      } finally {
        button.disabled = false;
      }
    };

    const open = async (id) => {
      if (!/^\d+$/.test(id)) return;
      resetPanel();
      const turn = opened;
      content.innerHTML = UI.loadingState(2, "Opening email…");
      if (!panel.open) panel.showModal();
      try {
        const msg = await (await request(`${path}/${id}`)).json();
        if (disposed || !panel.open || turn !== opened) return;
        subject.textContent = msg.subject || "(No subject)";
        content.innerHTML = `
          <dl class="inbox-meta">
            <dt>From</dt><dd>${escapeHtml(msg.from_addr || "")}</dd>
            <dt>To</dt><dd>${escapeHtml(msg.recipients.join(", "))}</dd>
            <dt>Sent</dt><dd>${UI.dateTime(msg.sent_at)}</dd>
          </dl>
          ${this.body(msg.body_text, msg.body_html)}
          ${msg.attachments.length ? `<section class="inbox-attachments">
            <h3>Attachments</h3>
            <ul>${msg.attachments.map((file) => `<li>
              <span>${escapeHtml(file.filename)}</span>
              ${file.previewable ? `<button type="button" class="btn btn-sm" data-file="${file.id}" data-action="preview">Preview</button>` : ""}
              <button type="button" class="btn btn-sm" data-file="${file.id}" data-action="download">Download</button>
            </li>`).join("")}</ul>
            <div data-attachment-preview class="inbox-preview"></div>
            <p data-attachment-status role="status"></p>
          </section>` : ""}
          <p data-read-status role="status"></p>`;
        content.querySelectorAll("[data-file]").forEach((button) => {
          const file = msg.attachments.find((item) => String(item.id) === button.dataset.file);
          button.addEventListener("click", () => fetchAttachment(button, msg, file, turn));
        });
        if (!readIds.has(msg.id) && items.find((item) => item.id === msg.id)?.unread !== false) {
          try {
            await request(`${path}/${id}/read`, { method: "POST" });
            if (disposed) return;
            readIds.add(msg.id);
            const row = list.querySelector(`[data-email="${msg.id}"]`);
            row?.removeAttribute("data-unread");
            row?.querySelector(".inbox-unread")?.remove();
          } catch {
            if (!disposed && panel.open && turn === opened) {
              content.querySelector("[data-read-status]").textContent = "This email could not be marked as read.";
            }
          }
        }
      } catch {
        if (!disposed && panel.open && turn === opened) {
          content.innerHTML = UI.errorState({ title: "Email could not open", text: "Close the email and try again." });
        }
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
      if (button) open(button.dataset.email);
    });
    load();
    if (firstId) open(firstId);
    return () => {
      searchFilter?.cancel();
      disposed = true;
      if (panel.open) panel.close();
      resetPanel();
    };
  },
};
