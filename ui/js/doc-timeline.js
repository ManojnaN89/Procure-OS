// The History of every record (requisition, RFQ, order, invoice): one table of When, Who, What, oldest first, in a tab
// named "History". The server writes every line from the audit log (`platform/timeline.py`); a step the system took
// carries the Autopilot star and links to the Autopilot log for this document when the person may read it.
const DocTimeline = {
  TAB: "History",

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  /** The History tab for `UI.tabs`, filled from `path` once the page calls `mountIn(page)`. */
  tab(path, empty = "Nothing has happened yet.", ref = "") {
    return { key: "history", label: this.TAB, html: `<div data-history="${this.esc(path)}" data-history-empty="${this.esc(empty)}" data-history-ref="${this.esc(ref)}"></div>` };
  },

  mountIn(root) {
    const host = root?.querySelector("[data-history]");
    if (host) return this.mount(host, host.dataset.history, host.dataset.historyEmpty, host.dataset.historyRef);
  },

  async mount(host, path, empty = "Nothing has happened yet.", ref = "") {
    if (!host) return;
    host.innerHTML = UI.loadingState(4, "Loading the history…");
    try {
      const { events } = await API.getJSON(path);
      if (host.isConnected) host.innerHTML = this.table(events, empty, ref);
    } catch (error) {
      if (host.isConnected) host.innerHTML = error.status === 403
        ? UI.noAccess({ what: "this history", error }) : UI.errorState({ title: "The history could not load", text: "Reload the page to try again." });
    }
  },

  /**
   * Events: [{at, now, who, automated, what, html, detail}]. `what` is text (document numbers drawn as numbers); `html`
   * replaces it when the page has already escaped and linked it. `now` reads "Now" for a step still waiting.
   */
  table(events, empty = "Nothing has happened yet.", ref = "") {
    if (!events.length) return UI.recordEmpty(empty);
    const rows = events.map((e) => `<tr${e.automated ? ' class="is-auto"' : ""}><td class="tl-when">${e.now ? "Now" : e.at ? this.esc(UI.dateTime(e.at)) : "—"}</td>
      <td class="tl-who">${e.automated ? UI.automatedAction(ref) : this.esc(e.who || "—")}</td>
      <td>${e.html ?? UI.documentText(e.what)}${e.detail ? `<div class="tl-detail">${UI.documentText(e.detail)}</div>` : ""}</td></tr>`);
    return `<div class="table-wrap"><table class="data-table tl-table" aria-label="History, oldest first">
      <thead><tr><th scope="col">When</th><th scope="col">Who</th><th scope="col">What</th></tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
  },
};
