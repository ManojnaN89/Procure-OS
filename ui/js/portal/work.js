/** What waits for the supplier. One list from the server: the menu badges, the dashboard's to-do table and the bell all read it. */
const PortalWork = {
  data: null,
  pending: null,

  invalidate() {
    this.data = null;
    this.pending = null;
  },

  get() {
    if (this.data) return Promise.resolve(this.data);
    if (!this.pending) {
      const session = PortalAPI.session;
      const read = PortalAPI.json("/work").then((data) => {
        if (PortalAPI.session !== session || this.pending !== read) return data;
        this.data = data;
        this.pending = null;
        this.paint();
        return data;
      }, (error) => {
        if (this.pending === read) this.pending = null;
        throw error;
      });
      this.pending = read;
    }
    return this.pending;
  },

  /** Badges in the menu, the number on the bell and the bell's list. */
  paint() {
    const counts = this.data?.counts || {};
    document.querySelectorAll("[data-count]").forEach((badge) => {
      const value = counts[badge.dataset.count] || 0;
      badge.textContent = value;
      badge.hidden = !value;
    });
    const total = document.getElementById("portalBellCount");
    if (total) {
      total.textContent = counts.total || "";
      total.hidden = !counts.total;
    }
    const box = document.getElementById("portalBellBox");
    if (box && this.data) {
      box.innerHTML = `<h2>To do</h2>${this.data.items.length ? `<ul>${this.data.items.map((row) => {
        const [words] = this.status(row);
        return `<li><a href="${escapeHtml(this.href(row))}"><span><strong>${escapeHtml(row.doc || "Message")}</strong>
          ${row.item ? " · " + escapeHtml(row.item) : ""}</span><small>${escapeHtml(words)}</small></a></li>`;
      }).join("")}</ul>` : "<p>Nothing to do.</p>"}`;
    }
  },

  status(row) {
    if (row.type === "quote") {
      return [row.days_left === 0 ? "Closes today" : `Closes in ${PortalUI.days(row.days_left)}`, "waiting"];
    }
    if (row.type === "confirm") return ["To confirm", "waiting"];
    if (row.type === "ship") return row.late_days > 0 ? [`${PortalUI.days(row.late_days)} late`, "blocked"] : ["To ship", "waiting"];
    if (row.type === "resolve") return ["On hold", "blocked"];
    return [`Message from ${row.from_name || "the buyer"}`, "info"];
  },

  action(row) {
    return { quote: ["Quote", true], confirm: ["Confirm", true], ship: ["Ship", true], resolve: ["Resolve", false],
      message: ["Open", false] }[row.type];
  },

  href(row) {
    const ref = encodeURIComponent(row.type === "message" || row.type === "resolve" ? row.ref : row.doc);
    return { quote: `#/rfqs/${ref}`, confirm: `#/orders/${ref}`, ship: `#/orders/${ref}`, resolve: `#/payments/${ref}`,
      message: `#/messages/${ref}` }[row.type];
  },

  /** Every page of a list, in order. */
  async all(path) {
    const rows = [];
    let after = 0;
    do {
      const page = await PortalAPI.json(`${path}${after ? "?after_id=" + encodeURIComponent(after) : ""}`);
      rows.push(...page.items);
      after = page.next_after_id ?? 0;
    } while (after);
    return rows;
  },
};
