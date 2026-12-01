/** The source viewer shared by Quotation requests and the supplier portal. */
const QuoteSources = {
  panel: '<aside class="panel quote-source-panel" data-quote-source-panel aria-label="Quote sources" hidden></aside>',

  open(panel, entries, request, trigger, choices = [], { embedded = false } = {}) {
    panel.quoteSourcesClose?.(false);
    const comparing = choices.length > 0;
    panel.hidden = false;
    panel.toggleAttribute("data-comparing", comparing);
    panel.innerHTML = `${embedded ? "" : `<div class="quote-source-header">
      <h2>${comparing ? "Compare quotations" : "Quote source"}</h2>
      <button type="button" class="btn btn-sm" data-close-source>Close</button>
    </div>`}
    ${choices.length > 2 ? `<div class="quote-source-choices">${[0, 1, 2].map((i) =>
      `<label>Quote ${i + 1}<select data-compare-choice="${i}">
        ${i === 2 ? '<option value="">None</option>' : ""}
        ${choices.map(({ id, title }) => `<option value="${escapeHtml(id)}">${escapeHtml(title)}</option>`).join("")}
      </select></label>`).join("")}</div>` : ""}
    <div class="quote-source-grid" data-source-columns></div>`;
    const columns = panel.querySelector("[data-source-columns]");
    const selectors = [...panel.querySelectorAll("[data-compare-choice]")];
    const close = panel.querySelector("[data-close-source]");
    let views = [];
    const dispose = () => {
      views.forEach((stop) => stop());
      views = [];
    };
    const render = (selected) => {
      dispose();
      columns.replaceChildren();
      columns.dataset.count = String(selected.length);
      views = selected.map((entry) => this.column(columns, entry, request));
    };
    if (selectors.length) {
      selectors.forEach((select, i) => { select.value = choices[i < 2 ? i : -1]?.id || ""; });
      const update = () => {
        selectors.forEach((select) => {
          const taken = new Set(selectors.filter((other) => other !== select).map((other) => other.value));
          for (const option of select.options) option.disabled = Boolean(option.value && taken.has(option.value));
        });
        render(selectors.filter((select) => select.value).map((select) => choices.find((item) => item.id === select.value)));
      };
      selectors.forEach((select) => select.addEventListener("change", update));
      update();
    } else {
      render(comparing ? choices.slice(0, 2) : entries);
    }
    const observer = new MutationObserver(() => {
      if (!panel.isConnected) panel.quoteSourcesClose?.(false);
    });
    observer.observe(document.body, { childList: true, subtree: true });
    panel.quoteSourcesClose = (restoreFocus = true) => {
      observer.disconnect();
      dispose();
      panel.hidden = true;
      panel.replaceChildren();
      panel.quoteSourcesClose = null;
      if (restoreFocus && trigger?.isConnected) trigger.focus();
    };
    if (close) {
      close.addEventListener("click", () => panel.quoteSourcesClose());
      panel.onkeydown = (event) => {
        if (event.key === "Escape") panel.quoteSourcesClose?.();
      };
      close.focus({ preventScroll: true });
    }
    const bounds = panel.getBoundingClientRect();
    if (bounds.top < 0 || bounds.top > window.innerHeight - 80) panel.scrollIntoView({ block: "start" });
  },

  column(parent, entry, request) {
    const column = document.createElement("section");
    column.className = "quote-source-column";
    column.innerHTML = `<h3>${escapeHtml(entry.title)}</h3>
      <div data-source-picker></div><div class="quote-source-body" data-source-body aria-live="polite">Loading quotation…</div>`;
    parent.append(column);
    const body = column.querySelector("[data-source-body]");
    let current = 0;
    let pdfUrl;
    const clearPdf = () => {
      if (pdfUrl) URL.revokeObjectURL(pdfUrl);
      pdfUrl = null;
    };
    const fail = () => { body.textContent = "The quote source could not be loaded."; };
    const load = async (item) => {
      const version = ++current;
      clearPdf();
      body.textContent = "Loading document…";
      const path = `${entry.path}?document=${encodeURIComponent(item.id)}`;
      const active = () => column.isConnected && current === version;
      try {
        const data = await (await request(path)).json();
        if (!active()) return;
        this.paint(body, data);
        if (data.download) {
          const download = document.createElement("button");
          download.type = "button";
          download.className = "btn btn-sm quote-source-download";
          download.textContent = "Download original";
          body.append(download);
          download.addEventListener("click", async () => {
            download.disabled = true;
            try {
              const blob = await (await request(path + "&mode=download")).blob();
              if (!active()) return;
              const url = URL.createObjectURL(blob);
              const link = document.createElement("a");
              link.href = url;
              link.download = data.type === "email" ? "message.eml" : item.name;
              link.click();
              setTimeout(() => URL.revokeObjectURL(url), 1000);
            } catch {
              if (active()) download.textContent = "Retry download";
            } finally {
              if (active()) download.disabled = false;
            }
          });
        }
        if (data.type === "pdf") {
          const preview = body.querySelector("[data-source-pdf]");
          try {
            const blob = await (await request(path + "&mode=inline")).blob();
            if (!active()) return;
            pdfUrl = URL.createObjectURL(blob);
            const frame = document.createElement("iframe");
            frame.title = item.name;
            frame.src = pdfUrl;
            preview.replaceChildren(frame);
          } catch {
            if (active()) preview.textContent = "The PDF could not be opened here.";
          }
        }
      } catch {
        if (active()) fail();
      }
    };
    request(entry.path).then((response) => response.json()).then(({ documents }) => {
      if (!column.isConnected) return;
      if (!documents.length) return fail();
      const picker = column.querySelector("[data-source-picker]");
      const initial = (entry.draft && documents.find((doc) => doc.has_evidence)) ||
        (entry.draft || entry.submission ? documents[0] : documents.find((doc) => /^\d+$/.test(doc.id))) ||
        documents[0];
      picker.innerHTML = documents.length === 1 ? `<p>${escapeHtml(initial.name)}</p>` :
        `<label>Document<select>${documents.map((doc) =>
          `<option value="${escapeHtml(doc.id)}">${escapeHtml(doc.name)}</option>`).join("")}</select></label>`;
      const select = picker.querySelector("select");
      if (select) {
        select.value = initial.id;
        select.addEventListener("change", () => load(documents.find((doc) => doc.id === select.value)));
      }
      load(initial);
    }).catch(() => { if (column.isConnected) fail(); });
    return () => { current++; clearPdf(); };
  },

  paint(body, data) {
    // HTML fields come from the quote preview renderer's escaped text and allowlisted document tags.
    switch (data.type) {
      case "email":
        body.innerHTML = `<dl><dt>Subject</dt><dd>${data.subject}</dd><dt>From</dt><dd>${escapeHtml(data.sender)}</dd></dl>
          <pre>${data.html}</pre>`;
        break;
      case "text":
        body.innerHTML = `<pre>${data.html}</pre>${data.limited ? "<p>Download the original to read the rest.</p>" : ""}`;
        break;
      case "html":
        body.innerHTML = data.html;
        break;
      case "pdf":
        body.innerHTML = '<div data-source-pdf role="status">Loading PDF…</div>';
        break;
      case "workbook":
        this.workbook(body, data);
        break;
      default:
        body.textContent = data.message;
    }
    const hasMarks = body.querySelector("mark");
    if (hasMarks || data.excerpt) {
      body.insertAdjacentHTML("afterbegin", '<p class="cell-muted">Highlights match figures the reader extracted. Check each figure in context.</p>');
    }
    if (data.excerpt && (data.type === "pdf" || !hasMarks)) {
      body.insertAdjacentHTML("beforeend", `<details open><summary>Text read from this file</summary><pre>${data.excerpt}</pre></details>`);
    }
  },

  workbook(body, { sheets, limited }) {
    if (!sheets.length) {
      body.textContent = "This workbook has no worksheets.";
      return;
    }
    body.innerHTML = `${sheets.length > 1 ? `<div class="quote-sheet-tabs" role="group" aria-label="Worksheets">
      ${sheets.map((sheet, i) => `<button type="button" class="btn btn-sm" data-sheet="${i}">${escapeHtml(sheet.name)}</button>`).join("")}
      </div>` : `<p>${escapeHtml(sheets[0].name)}</p>`}<div data-sheet-content class="quote-sheet-content"></div>
      ${limited ? "<p>Download the original for all worksheets.</p>" : ""}`;
    const out = body.querySelector("[data-sheet-content]");
    const tabs = [...body.querySelectorAll("[data-sheet]")];
    const show = (i) => {
      tabs.forEach((button, index) => button.setAttribute("aria-pressed", String(index === i)));
      out.innerHTML = sheets[i].html + (sheets[i].limited ? "<p>Download the original for the full worksheet.</p>" : "");
    };
    tabs.forEach((button, i) => button.addEventListener("click", () => show(i)));
    show(0);
  },
};
