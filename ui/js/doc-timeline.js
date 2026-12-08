// The clean timeline of an order (History) or a quotation request (Activity): when, who, what, oldest first.
// The server writes every line (`platform/timeline.py`); a step the system took says "Automated action".
const DocTimeline = {
  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  },

  async mount(host, path, empty = "Nothing has happened yet.", ref = "") {
    if (!host) return;
    UI.loadStyles("/css/message-thread.css");
    host.innerHTML = UI.loadingState(4, "Loading the timeline…");
    try {
      const { events } = await API.getJSON(path);
      if (host.isConnected) host.innerHTML = this.table(events, empty, ref);
    } catch (error) {
      if (host.isConnected) host.innerHTML = error.status === 403
        ? UI.noAccess({ what: "this timeline", error }) : UI.errorState({ title: "The timeline could not load", text: "Reload the page to try again." });
    }
  },

  // an automated step links to the Autopilot log for this document when the person may read it
  table(events, empty, ref = "") {
    if (!events.length) return UI.recordEmpty(empty);
    const rows = events.map((e) => `<tr><td class="tl-when">${UI.dateTime(e.at)}</td>
      <td class="tl-who">${e.automated ? UI.automatedAction(ref) : this.esc(e.who)}</td><td>${this.esc(e.what)}</td></tr>`);
    return `<div class="table-wrap"><table class="data-table tl-table" aria-label="Timeline, oldest first">
      <thead><tr><th scope="col">When</th><th scope="col">Who</th><th scope="col">What</th></tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
  },
};
