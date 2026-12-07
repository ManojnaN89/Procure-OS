// What suppliers wrote about an order or a quotation request, what the system took it to be, and what it did.
// Shown on the order and the RFQ page. The card and the promised dates are read-only for every role; the mail itself
// is a buyer's, and the server still refuses that read to anyone else.
//
// The reading is evidence, not a decision. Every sentence here is words the server sent or a plain rendering of
// them; no number is worked out in this file.
const SupplierMessages = {
  STATUS: {
    applied: ["Done by the system", "done"],
    task: ["A task was made for a person", "waiting"],
    needs_person: ["Needs a person to read it", "blocked"],
    noted: ["Noted", "info"],
    ignored: ["Nothing to do", "muted"],
    handled_elsewhere: ["Handled on another screen", "muted"],
  },

  KIND: {
    ack: "an acknowledgement",
    date_change: "a new delivery date",
    qty_change: "a new quantity",
    price_change: "a new price",
    reject: "a refusal",
    question: "a question",
    dispatch: "a dispatch note",
    partial_dispatch: "a part dispatch",
    delay: "a delay",
    substitution: "a substitution",
    extension_request: "a request for more time",
    payment_followup: "a payment follow-up",
    invoice_cover: "an invoice cover note",
    bank_change: "a request to change bank details",
    quote: "a quote",
    decline_rfq: "a refusal to quote",
    other: "something else",
  },

  CHASE: {
    ack: "Acknowledgement reminder",
    delivery: "Delivery reminder",
    quote: "Quote reminder",
  },

  esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  },

  words(value) {
    const text = String(value ?? "").trim();
    return text ? text.replace(/_/g, " ") : "";
  },

  kindWords(kind) {
    const key = String(kind || "").trim();
    return this.KIND[key] || (key ? this.words(key) : "could not be read");
  },

  when(iso) {
    return iso ? UI.dateTime(iso) : "";
  },

  /**
   * How the sender was checked, when the server sends that evidence. Never inferred from the address alone.
   * NEEDS backend: the supplier-messages read does not select email_message.auth today; add `e.auth as sender_auth`
   * to supplier_agent_api.messages and rfq_messages and this line shows it without another change here.
   */
  senderCheck(message) {
    const auth = message.sender_auth || message.auth;
    if (!auth || typeof auth !== "object") return "";
    const verdict = String(auth.verdict || auth.result || "").toLowerCase();
    if (verdict === "pass") return "Sender checked by our mail server";
    if (verdict === "fail") return "Sender check failed";
    if (verdict === "none") return "Sender not checked";
    return this.words(verdict);
  },

  promiseTable(commitments, always = false) {
    if (!commitments.length && !always) return "";
    return UI.card({ title: "Promised deliveries", body: `<div data-promise-table>${UI.dataTable({
      label: "Promised deliveries",
      columns: [
        { key: "line", label: "Line", numeric: true, width: 85 },
        { key: "date", label: "Promised date", width: 140 },
        { key: "quantity", label: "Quantity", numeric: true, width: 116 },
        { key: "note", label: "Note" },
      ],
      rows: commitments.map((commitment, index) => ({
        key: index, values: { date: commitment.promised_date, quantity: commitment.promised_qty },
        cells: {
          line: this.esc(commitment.po_line_no || "—"), date: UI.date(commitment.promised_date),
          quantity: commitment.promised_qty == null || commitment.promised_qty === "" ? "—" : this.esc(formatQty(commitment.promised_qty)),
          note: UI.tableText(commitment.note || "—"),
        },
      })),
      empty: "No promised deliveries",
    })}</div>` });
  },

  /**
   * The line dates already on the order page. The mail endpoint is buyer-only, so a role that may read the order but
   * not the mail gets those dates from the document already loaded there, with no second request and no invented
   * quantity or note.
   */
  orderPromises(ref) {
    const view = typeof PurchaseOrdersView !== "undefined" ? PurchaseOrdersView : null;
    const po = view && view.po && String(view.po.id || view.po.no) === String(ref) ? view.po : null;
    return (po && Array.isArray(po.lines) ? po.lines : []).filter((line) => line.promised_date).map((line) => ({
      po_line_no: line.line_no,
      promised_date: line.promised_date,
      promised_qty: null,
      note: null,
    }));
  },

  /** Fills `box` with the panel for an order ("orders") or a quotation request ("rfqs"). Only the mail is buyer-only. */
  async mount(box, kind, ref, reminderLabel = `${FOLLOW_UP} with suppliers now`) {
    if (!box) return;
    if (!Auth.can("po.send")) {
      const promises = kind === "orders" ? this.promiseTable(this.orderPromises(ref), true) : "";
      box.innerHTML = `${UI.card({ title: "Supplier messages", body: '<p class="cell-muted u-m-0">Available to buyers.</p>' })}${promises}`;
      const table = box.querySelector("[data-promise-table]");
      if (table) UI.bindTable(table);
      return;
    }
    box.innerHTML = UI.loadingState(3, "Loading supplier messages…");
    let res;
    try {
      res = await Auth.fetch(`${API.base}/api/${kind}/${encodeURIComponent(ref)}/supplier-messages`);
    } catch {
      if (document.body.contains(box)) box.innerHTML = UI.errorState({ title: "Supplier messages could not load", text: "Reload this page; if it still fails, tell your administrator." });
      return;
    }
    if (!document.body.contains(box)) return; // the person has gone to another page
    if (!res.ok) {
      box.innerHTML = [401, 403, 404].includes(res.status)
        ? "" // not allowed to see it, or the record is gone: the page works without this extra panel
        : UI.errorState({ title: "Supplier messages could not load", text: "Reload this page; if it still fails, tell your administrator." });
      return;
    }
    let d;
    try {
      d = await res.json();
    } catch {
      box.innerHTML = UI.errorState({ title: "Supplier messages could not load", text: "Reload this page; if it still fails, tell your administrator." });
      return;
    }
    const messages = Array.isArray(d.messages) ? d.messages : [];
    const commitments = Array.isArray(d.commitments) ? d.commitments : [];
    const chasers = Array.isArray(d.chasers) ? d.chasers : [];
    const mine = messages.length || commitments.length || chasers.length;
    if (!mine && kind !== "orders") {
      box.innerHTML = "";
      return;
    }

    const list = UI.dataTable({
      label: "Supplier messages", open: true,
      columns: [
        { key: "subject", label: "Subject" }, { key: "sender", label: "Sender", width: 206 },
        { key: "received", label: "Received", width: 168 }, { key: "kind", label: "Type", width: 153 },
        { key: "status", label: "Status", width: 160 },
      ],
      rows: messages.map((message) => ({
        key: message.id, values: { received: message.created_at },
        cells: {
          subject: UI.recordButton(message.subject || "No subject"),
          sender: UI.tableText(message.from_addr || "Supplier"),
          received: this.esc(this.when(message.created_at)) || "—",
          kind: UI.tableText(this.kindWords(message.kind)),
          status: this.messageStatus(message),
        },
      })),
      empty: "No supplier replies",
    });
    const reminderHistory = chasers.length ? UI.card({
      title: "Reminders sent",
      body: UI.timeline(chasers.map((chaser) => ({
        title: this.CHASE[chaser.kind] || this.words(chaser.kind) || "Reminder",
        date: chaser.sent_at, detail: chaser.how === "task" ? "Assigned task" : "Email",
      }))),
    }) : "";
    const chase = kind === "orders"
      ? `<button type="button" class="btn btn-sm" id="chaseNow">${this.esc(reminderLabel)}</button>` : "";
    box.innerHTML = `<div class="u-stack">${UI.card({
      title: "Supplier messages", id: "supplierMessagesPanel", actions: chase,
      sub: plural(messages.length, "reply", "replies"),
      body: `<div data-supplier-mail-table>${list}</div><div id="supplierMessagePreview"></div>
        ${chase ? '<div class="note-line" id="chaseNote" role="status"></div>' : ""}`,
    })}${this.promiseTable(commitments)}${reminderHistory}</div>`;
    const table = UI.bindTable(box.querySelector("[data-supplier-mail-table]"), { onOpen: (key, opener) => {
      const message = messages.find((row) => String(row.id) === key);
      if (!message) return;
      table.select(key);
      UI.openPreview(box.querySelector("#supplierMessagePreview"), {
        id: "supplierMessagePanel", title: message.subject || "No subject", status: this.messageStatus(message),
        facets: [["Sender", this.esc(message.from_addr || "Supplier")], ["Received", this.esc(this.when(message.created_at))],
          ["Type", this.esc(this.kindWords(message.kind))], ["Sender check", this.esc(this.senderCheck(message))]],
        body: this.messageDetails(message),
        footer: message.task_id ? '<a class="btn" href="#/decisions">Open decision</a>' : "",
      }, { opener, onClose: () => table.select(null) });
    } });
    const promises = box.querySelector("[data-promise-table]");
    if (promises) UI.bindTable(promises);

    const chaseBtn = box.querySelector("#chaseNow");
    if (chaseBtn) chaseBtn.addEventListener("click", async () => {
      chaseBtn.disabled = true;
      // the order is sent with the request: today the endpoint chases every order whose reminder is due, so the
      // reference is what the server may narrow to (reported as an API gap, not worked around here)
      let out;
      try {
        out = await API.postJSON("/api/supplier-agent/chase", { po_no: ref });
      } catch {
        chaseBtn.disabled = false;
        const note = box.querySelector("#chaseNote");
        if (note) note.textContent = "The reminders could not be sent. Try again.";
        return;
      }
      if (out.ok) {
        await this.mount(box, kind, ref, reminderLabel);
        const note = box.querySelector("#chaseNote");
        const emailed = Array.isArray(out.data.emailed) ? out.data.emailed.length : 0;
        const tasks = Array.isArray(out.data.tasks) ? out.data.tasks.length : 0;
        if (note) note.textContent = `Done: ${plural(emailed, "reminder")} emailed, ${plural(tasks, "task")} left for a person.`;
      } else {
        chaseBtn.disabled = false;
        const note = box.querySelector("#chaseNote");
        if (note) note.textContent = out.data.detail || "That did not work.";
      }
    });
  },

  messageStatus(message) {
    const labels = {
      applied: "Applied", task: "Task assigned", needs_person: "Needs review",
      noted: "Noted", ignored: "No action", handled_elsewhere: "Handled",
    };
    const [label, tone] = this.STATUS[message.status] || [this.words(message.status) || "Read", "draft"];
    return UI.statusChip(labels[message.status] || label, tone);
  },

  messageDetails(message) {
    return `<div class="u-stack">
      ${message.action ? UI.card({ title: "Action", body: this.esc(UI.displayText(message.action)) }) : ""}
      ${message.reply_draft ? UI.aiCard({
        title: "Draft reply",
        text: `<div style="white-space:pre-wrap">${this.esc(UI.displayText(message.reply_draft))}</div>`,
      }) : ""}
      ${!message.action && !message.reply_draft ? UI.emptyState({ title: "No recorded action", compact: true }) : ""}
    </div>`;
  },
};
