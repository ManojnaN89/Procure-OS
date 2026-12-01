const PortalUI = {
  labels: {
    open: ["Open", "info"], closed: ["Closed", "muted"], sent: ["Sent", "info"], cancelled: ["Cancelled", "muted"],
    unanswered: ["Awaiting answer", "waiting"], accepted: ["Accepted", "done"], declined: ["Declined", "blocked"],
    change_pending: ["Change under review", "waiting"], change_applied: ["Change applied", "done"],
    needs_review: ["Draft", "draft"], submitted: ["Submitted", "done"],
    paid: ["Paid", "done"], part_paid: ["Part paid", "info"], awaiting_payment: ["Awaiting payment", "waiting"],
    payment_issue: ["Payment issue", "blocked"], pending: ["Pending review", "waiting"],
    verified: ["Verified", "done"], rejected: ["Rejected", "blocked"], unverified: ["Awaiting verification", "waiting"],
    superseded: ["Replaced", "muted"],
  },

  status(key) {
    const [label, tone] = Object.hasOwn(this.labels, key) ? this.labels[key] : ["Status unavailable", "muted"];
    return UI.pill(label, tone);
  },

  date(value, time = false) {
    if (!time) return UI.date(value);
    if (!value) return "—";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "—";
    const format = { timeZone: "Asia/Kolkata", day: "numeric", month: "short", year: "numeric" };
    Object.assign(format, { hour: "numeric", minute: "2-digit", timeZoneName: "short" });
    return new Intl.DateTimeFormat("en-IN", format).format(date);
  },

  money(value, currency = "INR") {
    const match = /^(-?)(\d+)(?:\.(\d+))?$/.exec(String(value ?? ""));
    if (!match) return "—";
    const [, sign, whole, part = ""] = match;
    const grouped = new Intl.NumberFormat("en-IN").format(BigInt(whole));
    const fraction = /[1-9]/.test(whole + part) ? "." + part.padEnd(2, "0") : "";
    return `${fraction && sign ? "−" : ""}${currency === "INR" ? "₹" : `${currency} `}${grouped}${fraction}`;
  },

  text(value) { return value === null || value === undefined || value === "" ? "—" : escapeHtml(value); },

  heading(title) {
    return `<div class="page-header"><h1 tabindex="-1">${escapeHtml(title)}</h1></div>`;
  },

  table(headings, rows, { label = headings[0], keys, values, open = false } = {}) {
    const figures = /^(Line|Version|Quantity|Unit price|Price before GST|Quoted unit price|Paid on this invoice|Transfer amount|TDS on transfer|Invoice value|TDS deducted|Net paid)$/;
    return UI.dataTable({
      label, open,
      columns: headings.map((heading, index) => ({ key: String(index), label: heading, numeric: figures.test(heading) })),
      rows: rows.map((row, index) => ({
        key: keys?.[index] ?? index,
        cells: Object.fromEntries(row.map((cell, column) => [String(column), cell])),
        values: values?.[index],
      })),
    });
  },

  bindTables(host) {
    host.querySelectorAll(".suite-table-scroll:not([data-portal-bound])").forEach((table) => {
      table.dataset.portalBound = "";
      UI.bindTable(table);
    });
  },

  preview(host, opener, options) {
    const panel = UI.openPreview(host, { id: "portal-preview", ...options }, { opener });
    this.bindTables(panel);
  },

  error(error) {
    if (error.status === 429) {
      const wait = /^\d+$/.test(error.retryAfter || "") ? ` Try again in ${error.retryAfter} seconds.` : " Try again later.";
      return "Too many tries." + wait;
    }
    if (error.status === 404) return "This record is unavailable. Go back and open it from your list.";
    if (error.code === "rfq_closed") return "This RFQ is closed. Reload it to check the status.";
    if (error.code === "stale_revision" || error.code === "order_refused" && error.status === 409) {
      return "This record has changed. Reload it before you try again.";
    }
    return error.message || "Something went wrong. Try again.";
  },

  message(node, text, error = false) {
    node.textContent = text;
    node.classList.toggle("is-error", error);
  },

  notice() { return '<p class="portal-status" data-message role="status" aria-live="polite"></p>'; },

  bind(form, action) {
    let busy = false;
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (busy) return;
      busy = true;
      const data = new FormData(form);
      const controls = [...form.elements].filter((control) => !control.disabled);
      const notice = form.querySelector("[data-message]");
      this.message(notice, "");
      form.setAttribute("aria-busy", "true");
      controls.forEach((control) => { control.disabled = true; });
      try {
        await action(data, event.submitter, notice);
      } catch (error) {
        if (form.isConnected) this.message(notice, this.error(error), true);
      } finally {
        controls.forEach((control) => { control.disabled = false; });
        form.removeAttribute("aria-busy");
        busy = false;
      }
    });
  },

  async load(host, label, read, render) {
    host.innerHTML = UI.loadingState(3, label);
    try {
      const data = await read();
      if (host.isConnected) {
        render(data);
        this.bindTables(host);
      }
    } catch (error) {
      if (!host.isConnected) return;
      host.innerHTML = UI.errorState({
        title: label.replace(/^Loading /, "Could not load ").replace(/…$/, ""),
        text: this.error(error),
        action: '<button type="button" class="btn" data-retry>Try again</button>',
      });
      host.querySelector("[data-retry]").addEventListener("click", () => this.load(host, label, read, render));
    }
  },

  paged(host, path, label, render) {
    const items = [];
    let after = null;
    const paint = () => {
      if (!host.isConnected) return;
      render(items, after !== null);
      this.bindTables(host);
      if (after === null) return;
      host.insertAdjacentHTML("beforeend", `<div class="btn-row"><button type="button" class="btn" data-more>Load more</button>
        ${this.notice()}</div>`);
      const button = host.querySelector("[data-more]");
      button.addEventListener("click", async () => {
        button.disabled = true;
        const notice = host.querySelector("[data-message]");
        this.message(notice, label);
        try {
          const page = await PortalAPI.json(`${path}?after_id=${encodeURIComponent(after)}`);
          append(page);
        } catch (error) {
          if (host.isConnected) this.message(notice, this.error(error), true);
        } finally {
          button.disabled = false;
        }
      });
    };
    const append = (page) => {
      items.push(...page.items);
      after = page.next_after_id ?? null;
      paint();
    };
    return this.load(host, label, () => PortalAPI.json(path), append);
  },
};
