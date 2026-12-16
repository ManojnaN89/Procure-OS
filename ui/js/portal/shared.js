const PortalUI = {
  /** A quantity box: filled without commas (a number the form accepts); commas typed by the supplier are taken too. */
  qtyInput(name, value, uom, label = "") {
    return `<input name="${escapeHtml(name)}" inputmode="decimal" pattern="(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{2})*,[0-9]{3})(?:[.][0-9]{1,4})?"
      title="Enter a number, for example 2000 or 12.5" value="${escapeHtml(this.plainQty(value, uom))}"${label ? ` aria-label="${escapeHtml(label)}"` : ""}>`;
  },

  plainQty(value, uom) { return formatQty(value, uom).replaceAll(",", ""); },

  moneyPattern: "(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{2})*,[0-9]{3})(?:[.][0-9]{1,2})?",
  labels: {
    open: ["Open", "info"], closed: ["Closed", "muted"], sent: ["Sent", "info"], cancelled: ["Cancelled", "muted"],
    received: ["Delivered", "done"], part_received: ["Part delivered", "info"],
    unanswered: ["Awaiting answer", "waiting"], accepted: ["Accepted", "done"], declined: ["Declined", "blocked"],
    change_pending: ["Change under review", "waiting"], change_applied: ["Change applied", "done"],
    needs_review: ["Draft", "draft"], submitted: ["Submitted", "done"],
    paid: ["Paid", "done"], part_paid: ["Part paid", "info"], awaiting_payment: ["Approved", "info"],
    payment_issue: ["Payment issue", "blocked"], on_hold: ["On hold", "waiting"], pending: ["Pending review", "waiting"],
    verified: ["Verified", "done"], rejected: ["Rejected", "blocked"], unverified: ["Awaiting verification", "waiting"],
    superseded: ["Replaced", "muted"], expired: ["Expired", "blocked"],
  },

  profileDetails() {
    const session = PortalAPI.session;
    if (this.profileRead?.session === session) return this.profileRead.result;
    const read = { session, result: PortalAPI.json("/details") };
    this.profileRead = read;
    return read.result.finally(() => { if (this.profileRead === read) this.profileRead = null; });
  },

  status(key) {
    const [label, tone] = Object.hasOwn(this.labels, key) ? this.labels[key] : ["Status unavailable", "muted"];
    return UI.pill(label, tone);
  },

  date(value, time = false) {
    const formatted = time ? UI.dateTime(value) : UI.date(value);
    return time && formatted !== "—" ? `${formatted} IST` : formatted;
  },

  money(value, currency = "INR", whole = false) {
    const formatted = whole ? UI.wholeMoney(value) : UI.money(value, true);
    return currency === "INR" ? formatted : formatted.replace("₹", currency + " ");
  },

  quantity(value, unit = "") {
    return [formatQty(value, unit), String(unit || "").toUpperCase()].filter(Boolean).join(" ");
  },

  item(line) {
    const name = this.itemName(line) || "Item";
    return UI.tableText(name) + (line.item_code
      ? ` <span class="doc-no cell-muted">${this.text(line.item_code)}</span>` : "");
  },

  itemName(line) {
    return line?.description || line?.item_name || line?.item || line?.name || line?.item_code || "";
  },

  dateField(label, name, value) {
    return UI.filterDateField({ label, name, value }).replace('value="—"', 'value=""').replace(/ required(?=>)/, "");
  },

  formData(form, validate = false) {
    const data = new FormData(form);
    for (const field of form.querySelectorAll("[data-filter-date]:not([disabled])")) {
      const iso = UI.filterDate(field.value);
      if (validate) {
        const message = field.value.trim() && !iso ? "Use a date like 1 Dec 2026." : "";
        UI.fieldError(field, message);
        if (message) {
          UI.showTabOf(field);
          field.reportValidity();
          return null;
        }
        if (!field.reportValidity()) return null;
        if (iso) field.value = UI.filterDateText(iso);
      }
      data.set(field.name, iso);
    }
    return data;
  },

  /** An exact amount inside a table cell: the table keeps its paise (a list shows compact amounts instead). */
  exact(value, currency = "INR") {
    return `<span data-money-paise>${escapeHtml(this.money(value, currency))}</span>`;
  },

  /** The document number of a list row, as the button that opens the row. */
  docButton(no) {
    return `<button class="suite-record" type="button" data-row-open>${UI.documentNumber(no)}</button>`;
  },

  /** A list: UI.dataTable with the portal's habits (rows open on click, a minimum width that keeps columns readable). */
  grid(label, columns, rows, { open = true, empty = "No records" } = {}) {
    const minWidth = columns.reduce((sum, column) => sum + (column.width || 160), 0);
    return UI.dataTable({ label, columns, rows, open, minWidth, empty });
  },

  /** A list amount: compact Indian units with the exact amount in the tooltip. Document lines and totals use `money`. */
  cell(value) { return value === null || value === undefined || value === "" ? "—" : UI.compactMoneySpan(value); },

  /** A short date for a list ("10 Dec"); the year is added when it is not this year's. */
  short(value) {
    if (!value) return "—";
    const year = String(value).slice(0, 4);
    return UI.date(value, { short: year === String(businessToday()).slice(0, 4) }) ;
  },

  days(n) { return n === 0 ? "today" : plural(n, "working day"); },

  facts(parts) { return `<p class="portal-facts-line">${parts.filter(Boolean).join(" · ")}</p>`; },
  fact(label, value) {
    return value === null || value === undefined || value === "" ? "" : `${escapeHtml(label)} <b>${escapeHtml(value)}</b>`;
  },
  buyerFact(buyer) {
    return buyer?.name ? `Buyer <b>${escapeHtml(buyer.name)}</b>${buyer.phone ? " · " + escapeHtml(buyer.phone) : ""}` : "";
  },

  /** The top bar of a record page: what is asked of the supplier on the left, the decision on the right. */
  dbar(note, actions) {
    return `<div class="portal-dbar"><div class="portal-dbar-note">${note}</div><div class="portal-dbar-actions">${actions}</div></div>`;
  },

  /** A form in a dialog: its own Cancel and one action; the action runs with the form data and the dialog closes after it. */
  dialog({ title, sub = "", body, submit = "Send", danger = false, onSubmit }) {
    const dialog = document.createElement("dialog");
    dialog.className = "portal-dialog";
    dialog.setAttribute("aria-labelledby", "portal-dialog-title");
    dialog.innerHTML = `<form class="portal-form">
      <header><h2 id="portal-dialog-title">${escapeHtml(title)}</h2>${sub ? `<p>${escapeHtml(sub)}</p>` : ""}</header>
      <div class="portal-dialog-body">${body}</div>${this.notice()}
      <footer><button type="button" class="btn" data-cancel>Cancel</button>
        <button type="submit" class="btn ${danger ? "btn-danger" : "btn-primary"}">${escapeHtml(submit)}</button></footer></form>`;
    document.body.append(dialog);
    const close = () => { if (dialog.open) dialog.close(); dialog.remove(); };
    dialog.addEventListener("cancel", (event) => { event.preventDefault(); close(); });
    dialog.querySelector("[data-cancel]").onclick = close;
    this.bind(dialog.querySelector("form"), async (data, button, notice) => {
      await onSubmit(data, dialog.querySelector("form"), notice);
      close();
    }, { uploadFeedback: false });
    dialog.showModal();
    dialog.querySelector("input:not([type=hidden]):not([readonly]):not([disabled]), textarea, select")?.focus();
    return dialog;
  },

  text(value) { return value === null || value === undefined || value === "" ? "—" : escapeHtml(value); },

  heading(title) {
    return `<div class="page-header"><h1 tabindex="-1">${escapeHtml(title)}</h1></div>`;
  },

  filtered(host, label, filters, selected, items, paint, remember, { more = false, hook = "" } = {}) {
    const chips = UI.filterChips({ label, items: filters.map(([key, label, match]) => ({
      key, label, active: key === selected, count: !more && match ? items.filter(match).length : undefined,
    })) });
    host.innerHTML = `${chips}<div data-portal-filter-results></div>`;
    const results = host.querySelector("[data-portal-filter-results]");
    if (hook) host.querySelectorAll("[data-filter-key]").forEach((button) => button.setAttribute(hook, button.dataset.filterKey));
    const show = (key) => {
      const match = filters.find(([value]) => value === key)?.[2];
      paint(results, match ? items.filter(match) : items, key);
    };
    UI.bindFilterChips(host, (key) => { remember(key); show(key); });
    show(selected);
  },

  table(headings, rows, { label = headings[0], keys, values, open = false, minWidth = 108 * headings.length + 62 } = {}) {
    const figures = /^(Line|Version|Quantity|Unit price|Price before GST|Quoted unit price|Amount|Total|Left to ship|GST|Paid on this invoice|Transfer amount|TDS on transfer|Invoice value|TDS deducted|Net paid)$/;
    return UI.dataTable({
      label, open, minWidth,
      columns: headings.map((heading, index) => ({
        key: String(index), label: heading, numeric: figures.test(heading),
        ...(/^(RFQ|Purchase order|Invoice|Bank reference)$/.test(heading) ? { width: 180 } : {}),
      })),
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
    return panel;
  },

  recordPreview(host, opener, options, path, draw) {
    const panel = this.preview(host, opener, { ...options, body: UI.skeletonRows(3, "Loading details") });
    const refresh = async () => {
      try {
        const data = await (typeof path === "function" ? path() : PortalAPI.json(path));
        if (panel.open) draw(panel, data, refresh);
      } catch (error) {
        if (panel.open) panel.querySelector(".suite-side-body").innerHTML = UI.errorState({
          title: "Details could not load", text: this.error(error), compact: true,
        });
      }
    };
    return refresh();
  },

  error(error) {
    if (error.status === 429) {
      const wait = /^\d+$/.test(error.retryAfter || "") ? ` Try again in ${error.retryAfter} seconds.` : " Try again later.";
      return "Too many tries." + wait;
    }
    if (error.status === 404) return "This record is unavailable. Go back and open it from your list.";
    return error.message || "Something went wrong. Try again.";
  },

  message(node, text, error = false) {
    node.textContent = text;
    node.classList.toggle("is-error", error);
  },

  notice() { return '<p class="portal-status" data-message role="status" aria-live="polite"></p>'; },

  bind(form, action, { uploadFeedback = true } = {}) {
    let busy = false;
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (busy) return;
      const data = this.formData(form, true);
      if (!data) return;
      busy = true;
      const controls = [...form.elements].filter((control) => !control.disabled);
      const notice = form.querySelector("[data-message]");
      const button = event.submitter;
      const inputs = [...form.querySelectorAll('input[type="file"]')];
      const files = !form.querySelector('button[value="upload"]') || button?.value === "upload"
        ? inputs.flatMap((input) => [...input.files]) : [];
      this.message(notice, "");
      form.setAttribute("aria-busy", "true");
      controls.forEach((control) => { control.disabled = true; });
      const done = UI.uploadProgress(files, { inputs, buttons: [button] });
      const names = files.map((file) => file.name).join(", ");
      try {
        await action(data, button, notice);
        if (names && uploadFeedback) UI.toast(`${names} uploaded`, "success");
      } catch (error) {
        if (form.isConnected) this.message(notice, this.error(error), true);
        if (names) UI.toast(`${names}: ${this.error(error)}`, "error");
      } finally {
        done();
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
