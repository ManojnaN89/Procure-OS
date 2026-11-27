// What suppliers wrote about an order or a quotation request, what the system took it to be, and what it did.
// Shown on the order and the RFQ page. The card and the promised dates are read-only for every role; the mail itself
// is a buyer's, and the server still refuses that read to anyone else.
//
// The reading's confidence is never printed beside the message: it is a property of the model that read it, not a
// decision figure, so it lives inside "Why?" with the evidence. Every sentence here is words the server sent or a
// plain rendering of them; no number is worked out in this file.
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
    if (!iso) return "";
    const at = new Date(iso);
    if (Number.isNaN(at.getTime())) return "";
    return at.toLocaleString(AppConfig.currencyLocale, {
      day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
    });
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

  /** The percentage of the reader's own certainty goes here, behind "Why?", never on the face of the message. */
  certainty(m) {
    if (m.confidence === null || m.confidence === undefined || m.confidence === "") return "";
    const value = Number(m.confidence);
    if (!Number.isFinite(value)) return "";
    return `${Math.round(value * 100)}%`;
  },

  /** The promise table, one shape for every role: the dates a supplier gave for each line of an order. */
  promiseTable(commitments, always = false) {
    if (!commitments.length && !always) return "";
    return `<div style="margin-top:var(--space-4);">
        <h3 class="card-title" style="font-size:var(--text-sm);">What the supplier promised</h3>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Line</th><th>Promised date</th><th>Quantity</th><th>Note</th></tr></thead>
            <tbody>${commitments.length ? commitments.map((c) => `<tr>
              <td>${c.po_line_no ? this.esc(c.po_line_no) : "—"}</td>
              <td>${c.promised_date ? this.esc(formatDate(c.promised_date)) : "—"}</td>
              <td class="num">${c.promised_qty !== null && c.promised_qty !== undefined && c.promised_qty !== "" ? this.esc(formatQty(c.promised_qty)) : "—"}</td>
              <td>${c.note ? `“${this.esc(c.note)}”` : ""}</td>
            </tr>`).join("") : '<tr><td colspan="4" class="cell-muted">No date has been promised for this order yet.</td></tr>'}</tbody>
          </table>
        </div>
      </div>`;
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
  async mount(box, kind, ref) {
    if (!box) return;
    if (!Auth.can("po.send")) {
      // the card and the promise table stay for every role; the mail list and chase controls do not
      box.innerHTML = `<section class="card" id="supplierMessagesPanel" aria-labelledby="supplierMessagesTitle">
        <div class="card-head"><div><h2 class="card-title" id="supplierMessagesTitle">Supplier messages</h2>
          <p class="card-sub">What the supplier wrote, how it was read and what the system did. Nothing is sent without a person.</p></div></div>
        <div class="card-body">
          ${kind === "orders" ? this.promiseTable(this.orderPromises(ref), true) : ""}
          <p class="cell-muted" style="margin-top:var(--space-4);">Only buyers read and chase supplier mail.</p>
        </div>
      </section>`;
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

    const rows = messages.map((m) => this.message(m)).join("");
    const promises = this.promiseTable(commitments);
    const chases = chasers.length
      ? `<div style="margin-top:var(--space-4);">
          <h3 class="card-title" style="font-size:var(--text-sm);">Reminders sent</h3>
          <ul style="list-style:none;margin:var(--space-2) 0 0;padding:0;">
            ${chasers.map((c) => `<li style="padding:3px 0;font-size:var(--text-sm);color:var(--color-text-secondary);">
              ${this.esc(this.CHASE[c.kind] || this.words(c.kind) || "Reminder")} · ${c.how === "task" ? "left for a person" : "emailed"}${c.sent_at ? ` · ${this.esc(formatDate(c.sent_at))}` : ""}
            </li>`).join("")}
          </ul>
        </div>`
      : "";

    const chase = kind === "orders"
      ? `<div style="margin-top:var(--space-4);padding-top:var(--space-3);border-top:1px solid var(--color-border);">
          <button type="button" class="btn btn-secondary btn-sm" id="chaseNow">Chase suppliers now</button>
          <p class="cell-muted" style="margin:var(--space-2) 0 0;font-size:var(--text-sm);">Sends every reminder due now across your orders.</p>
          <p class="cell-muted" id="chaseNote" role="status" style="margin:var(--space-2) 0 0;"></p>
        </div>`
      : "";
    const quoteNote = kind === "rfqs"
      ? `<p class="cell-muted" style="margin:var(--space-3) 0 0;font-size:var(--text-sm);">
          A quote read from email is reviewed in the quote panel on this page. Nothing counts until you confirm it.
        </p>`
      : "";

    box.innerHTML = `
      <section class="card" id="supplierMessagesPanel" aria-labelledby="supplierMessagesTitle">
        <div class="card-head">
          <div>
            <h2 class="card-title" id="supplierMessagesTitle">Supplier messages</h2>
            <p class="card-sub">What the supplier wrote, how it was read and what the system did. Nothing is sent without a person.</p>
          </div>
          ${messages.length ? `<span class="pill pill-count">${this.esc(plural(messages.length, "reply", "replies"))}</span>` : ""}
        </div>
        <div class="card-body">
          ${rows || UI.emptyState({
            title: "The supplier has not written about this yet",
            text: kind === "orders" ? "Messages about the order appear here after they arrive." : "Replies about this request appear here after they arrive.",
            compact: true,
            icon: "ti-mail",
          })}
          <p class="cell-muted" style="margin-top:var(--space-4);font-size:var(--text-sm);">Only buyers read and chase supplier mail.</p>
          ${promises}
          ${chases}
          ${quoteNote}
          ${chase}
        </div>
      </section>`;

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
        const note = document.getElementById("chaseNote");
        if (note) note.textContent = "The reminders could not be sent. Try again.";
        return;
      }
      if (out.ok) {
        await this.mount(box, kind, ref);
        const note = document.getElementById("chaseNote");
        const emailed = Array.isArray(out.data.emailed) ? out.data.emailed.length : 0;
        const tasks = Array.isArray(out.data.tasks) ? out.data.tasks.length : 0;
        if (note) note.textContent = `Done: ${plural(emailed, "reminder")} emailed, ${plural(tasks, "task")} left for a person.`;
      } else {
        chaseBtn.disabled = false;
        const note = document.getElementById("chaseNote");
        if (note) note.textContent = out.data.detail || "That did not work.";
      }
    });
  },

  /** One reply: the words, the reading as evidence, what was done, and the drafted answer. */
  message(m) {
    const [label, tone] = this.STATUS[m.status] || [this.words(m.status) || "Read", "draft"];
    const from = this.esc(m.from_addr || "the supplier");
    const when = this.when(m.created_at);
    const checked = this.senderCheck(m);
    const certainty = this.certainty(m);
    const task = m.task_id
      ? `<p style="margin:var(--space-2) 0 0;font-size:var(--text-sm);"><a href="#/decisions">Open the task in Decisions</a></p>`
      : "";
    // NEEDS backend: supplier_message.reading (item, date, quantity, price, decline reason) is not in this read. The
    // panel therefore shows what the server does send (the kind, the action and the drafted reply) and no figure.
    const whyRows = [["Read as", this.kindWords(m.kind)]];
    if (certainty) whyRows.push(["The reader's own certainty", certainty]);
    if (m.status) whyRows.push(["What the system did with it", this.STATUS[m.status] ? this.STATUS[m.status][0] : this.words(m.status)]);
    const why = UI.why({
      title: "How this message was read",
      rule: "One model call with the email as data; a person decides anything that matters",
      rows: whyRows,
      note: "The certainty is the reader's own estimate of its classification, not a decision. No price, date or quantity is taken from it until a person confirms it.",
    });
    return `<article style="padding:var(--space-3) 0;border-top:1px solid var(--color-border);" data-message="${this.esc(m.id)}">
      <div style="display:flex;justify-content:space-between;gap:var(--space-3);align-items:flex-start;flex-wrap:wrap;">
        <div style="min-width:0;">
          <div style="font-weight:var(--weight-semibold);overflow-wrap:anywhere;">${this.esc(m.subject || "No subject")}</div>
          <div class="cell-muted" style="margin-top:2px;">From ${from}${when ? ` · ${this.esc(when)}` : ""}${checked ? ` · ${this.esc(checked)}` : ""}</div>
        </div>
        ${UI.pill(label, tone)}
      </div>
      <div style="margin:var(--space-2) 0 0;font-size:var(--text-sm);display:flex;gap:6px;align-items:baseline;flex-wrap:wrap;">
        <span>Read as ${this.esc(this.kindWords(m.kind))}.</span>${why}
      </div>
      ${m.action ? `<p style="margin:var(--space-1) 0 0;font-size:var(--text-sm);color:var(--color-text-secondary);">${this.esc(m.action)}</p>` : ""}
      ${m.reply_draft ? UI.aiCard({
        title: "Suggested reply (not sent)",
        text: `<div style="white-space:pre-wrap;">${this.esc(m.reply_draft)}</div>`,
        evidence: "Advice only. Review it before you send anything.",
      }) : ""}
      ${task}
    </article>`;
  },
};
