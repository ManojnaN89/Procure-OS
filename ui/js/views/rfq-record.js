/**
 * What sits under More on an RFQ page: Extend deadline, Add supplier, Resend RFQ, Download comparison (Excel), Cancel RFQ,
 * and the supplier messages drawer. Each calls the endpoint that already exists; the server's refusal (409) is shown as
 * written in a toast. Cancel and Resend ask first; the others ask for what the call needs.
 */
const esc = (value) => escapeHtml(value ?? "");

/** A small dialog with fields; resolves with the values, or null when cancelled. `check` returns a sentence while a value is missing. */
function ask({ title, sub = "", fields = "", confirmLabel, danger = false, check = () => "", onlyClose = false }) {
  return new Promise((resolve) => {
    const opener = document.activeElement;
    const dialog = document.createElement("dialog");
    dialog.className = "suite-confirm rfq-award-dialog";
    dialog.setAttribute("aria-label", title);
    dialog.innerHTML = `<div class="suite-confirm-body"><h2>${esc(title)}</h2>
      ${sub ? `<p class="rfq-dialog-sub">${esc(sub)}</p>` : ""}${fields}
      <p class="field-error" role="alert" data-ask-error></p>
      <div class="btn-row suite-confirm-actions"><button type="button" class="btn" data-cancel>${onlyClose ? "Close" : "Cancel"}</button>
        ${onlyClose ? "" : `<button type="button" class="btn ${danger ? "btn-danger" : "btn-primary"}" data-confirm>${esc(confirmLabel)}</button>`}</div></div>`;
    const finish = (value) => {
      if (dialog.open) dialog.close();
      dialog.remove();
      if (opener?.isConnected) opener.focus({ preventScroll: true });
      resolve(value);
    };
    dialog.querySelector("[data-cancel]").onclick = () => finish(null);
    dialog.addEventListener("cancel", (event) => { event.preventDefault(); finish(null); });
    const confirm = dialog.querySelector("[data-confirm]");
    if (confirm) confirm.onclick = () => {
      const values = Object.fromEntries([...dialog.querySelectorAll("[name]")].map((field) => [field.name, field.value.trim()]));
      const problem = check(values);
      if (problem) { dialog.querySelector("[data-ask-error]").textContent = problem; return; }
      finish(values);
    };
    document.body.append(dialog);
    dialog.showModal();
    (dialog.querySelector("[name]") || confirm || dialog.querySelector("[data-cancel]")).focus();
  });
}

/** Runs one write: the server's sentence in a toast when it refuses, a toast and a redraw when it works. */
async function write(view, host, r, path, body, { fallback, done, next }) {
  let res;
  try {
    res = await API.postJSON(`/api/rfqs/${encodeURIComponent(r.id)}/${path}`, body);
  } catch {
    UI.toast(`${r.id} · ${fallback} Check the connection and try again.`, "error");
    return;
  }
  if (!res.ok) { UI.toast(`${r.id} · ${view.failWords(res, fallback)}`, "error"); return; }
  view.notify(r, done, next);
  await view.renderDetail(host, r.id);
}

const actions = {
  async extend(view, host, r) {
    const answer = await ask({
      title: `Extend the deadline of ${r.id}`, confirmLabel: "Extend deadline",
      sub: "Every invited supplier that has not declined is told.",
      fields: `<label class="field">New closing date<input type="date" name="due_date" required min="${esc(businessToday())}"></label>
        <label class="field">Reason<input type="text" name="reason" required></label>`,
      check: (v) => (!v.due_date ? "Enter the new closing date." : !v.reason ? "Enter a reason for changing the closing date." : ""),
    });
    if (answer) await write(view, host, r, "extend", answer, { fallback: "The closing date was not moved.",
      done: "closing date extended", next: "Invited suppliers notified" });
  },

  async "add-supplier"(view, host, r) {
    const options = r.addable_suppliers || [];
    const answer = await ask({
      title: `Add a supplier to ${r.id}`, confirmLabel: "Add and send", onlyClose: !options.length,
      sub: options.length ? "It gets the same request the other suppliers got." : "Every supplier that can be asked is already invited.",
      fields: options.length ? `<label class="field">Supplier<select name="supplier_code">${options.map((s) =>
        `<option value="${esc(s.code)}">${esc(s.name)}</option>`).join("")}</select></label>` : "",
    });
    if (answer) await write(view, host, r, "add-supplier", { supplier_code: answer.supplier_code },
      { fallback: "The supplier was not added.", done: "supplier added", next: "The supplier has the request" });
  },

  async resend(view, host, r) {
    const yes = await UI.confirmAction({ title: `Send ${r.id} again?`, confirmLabel: "Resend RFQ",
      message: "It goes again, with its documents, to the invited suppliers who have not replied." });
    if (yes) await write(view, host, r, "resend", {}, { fallback: "The RFQ was not sent again.",
      done: "sent again", next: "Waiting for the suppliers who have not replied" });
  },

  async download(view, host, r) {
    try {
      const res = await Auth.fetch(`${API.base}/api/rfqs/${encodeURIComponent(r.id)}/comparison.xlsx`);
      if (!res.ok) throw new Error(String(res.status));
      await API.downloadResponse(res, `${r.id}-comparison.xlsx`);
    } catch {
      UI.toast("The comparison could not be made. Try again in a moment.", "error");
    }
  },

  async cancel(view, host, r) {
    const answer = await ask({
      title: `Cancel ${r.id}?`, confirmLabel: "Cancel RFQ", danger: true,
      sub: r.kind === "period" ? "The suppliers are not told." : "The invited suppliers get a short note.",
      fields: '<label class="field">Reason<textarea name="reason" rows="3" required></textarea></label>',
      check: (v) => (v.reason ? "" : "Enter the reason for cancelling."),
    });
    if (answer) await write(view, host, r, "cancel", { reason: answer.reason }, { fallback: "The RFQ was not cancelled.",
      done: "cancelled", next: "The RFQ is closed" });
  },
};

/** The suppliers' mail about this RFQ, in a drawer from the right, so it never takes a tab of its own. */
function openMessages(r, code) {
  UI.loadStyles("/css/message-thread.css");
  const dialog = document.createElement("dialog");
  dialog.className = "rfq-drawer";
  dialog.setAttribute("aria-label", `Messages for ${r.id}`);
  dialog.innerHTML = `<header class="rfq-drawer-head"><h2>Messages · ${esc(r.id)}</h2>
    <button type="button" class="btn btn-sm" data-cancel aria-label="Close the messages">Close</button></header><div data-rfq-thread></div>`;
  const close = () => { dialog.close(); dialog.remove(); };
  dialog.querySelector("[data-cancel]").onclick = close;
  dialog.addEventListener("click", (event) => { if (event.target === dialog) close(); });
  document.body.append(dialog);
  dialog.showModal();
  void MessageThread.mount(dialog.querySelector("[data-rfq-thread]"), {
    path: `/api/rfqs/${encodeURIComponent(r.id)}`, ref: r.id, label: "RFQ", chosen: code || undefined });
}

export function install(view) {
  view.wireMore = function (host, r) {
    host.querySelectorAll("[data-rfq-action]").forEach((button) => button.addEventListener("click", () => {
      button.closest("details")?.removeAttribute("open");
      void actions[button.dataset.rfqAction](this, host, r);
    }));
    host.querySelectorAll("[data-rfq-messages]").forEach((link) => link.addEventListener("click", (event) => {
      event.preventDefault();
      openMessages(r, link.dataset.rfqMessages);
    }));
  };
}
