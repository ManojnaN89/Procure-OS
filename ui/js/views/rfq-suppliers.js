/**
 * Suppliers asked (Documents tab): one row per supplier with when it was sent, reminders, its reply, its quote and
 * whether it opened its portal link. "Add supplier" opens a searchable picker: suppliers with prices for these items
 * first, then the others approved for the category, then new suppliers; those already asked or left out are shown
 * disabled with the reason. Who may be added is the server's (addable_suppliers, invitation_options, prospects).
 */
import { esc } from "./rfq-kit.js";
import { write } from "./rfq-record.js";

const day = (value) => (value ? UI.date(value, { short: true }) : "");
const sentence = (text) => String(text || "").replace(/^./, (ch) => ch.toUpperCase());

/** The reply column: quoted (and how), declined, an email reply waiting for the buyer, or nothing yet. */
function reply(r, s, quote, draft) {
  const how = quote ? { portal: "portal", email: "email", entered: "entered by buyer" }[quote.channel] : "";
  if (s.display_state === "Quoted") return `<span>Quoted ${esc(day(quote?.received_at || s.responded_at))}</span>${how ? `<small>${esc(how)}</small>` : ""}`;
  if (s.display_state === "Declined") return "<span>Declined</span>";
  if (draft) return UI.statusChip("Email reply to check", "waiting", { reason: "Check it on the Quotes tab" });
  return '<span class="cell-muted">No reply yet</span>';
}

function sent(s) {
  if (s.invited_at) return esc(day(s.invited_at));
  if (s.error) return `<span class="rfq-warn" title="${esc(s.error)}">Not sent</span>`;
  return '<span class="cell-muted">Not sent yet</span>';
}

function portal(s) {
  if (!s.invited_at) return '<span class="cell-muted">—</span>';
  return s.viewed_at ? `Opened ${esc(day(s.viewed_at))}` : '<span class="cell-muted">Not opened</span>';
}

/** Who can be added (by the server's lists), who cannot and why. */
export function choices(r) {
  const asked = new Set(r.suppliers.map((s) => s.code));
  const scores = r.supplier_scores || {};
  const pool = r.status === "draft" && r.can_edit_invitees ? r.invitation_options || [] : r.can_add_supplier ? r.addable_suppliers || [] : [];
  const open = pool.filter((s) => !asked.has(s.code)).map((s) => ({ ...s, score: scores[s.code] ?? null }));
  const prospects = Auth.can("rfq.create") && ["draft", "sent"].includes(r.status)
    ? (r.prospects_to_invite || []).filter((s) => !asked.has(s.code)) : [];
  const taken = new Set([...open, ...prospects].map((s) => s.code));
  const closed = [
    ...r.suppliers.map((s) => ({ code: s.code, name: s.name, reason: "Already asked" })),
    ...(r.left_out_suppliers || []).filter((s) => !asked.has(s.code) && !taken.has(s.code)).map((s) => ({ ...s, reason: sentence(s.reason) })),
  ];
  return { open, prospects, closed, any: open.length + prospects.length > 0 };
}

function suppliersCard(r) {
  const quotes = new Map((r.quotes || []).map((q) => [q.supplier_code, q]));
  const totals = new Map((r.comparison?.suppliers || []).map((q) => [q.code, q.total_compared]));
  const drafts = new Set((r.drafts || []).filter((d) => d.status === "pending" || d.status === "needs_person").map((d) => d.supplier_code));
  const canPreview = Auth.can("rfq.send");
  const columns = [
    { key: "supplier", label: "Supplier" }, { key: "sent", label: "Sent" }, { key: "reminded", label: "Reminded" },
    { key: "reply", label: "Reply" }, { key: "quote", label: "Quote, delivered", numeric: true }, { key: "portal", label: "Portal" },
    { key: "actions", label: "Actions", sort: false },
  ];
  const rows = r.suppliers.map((s) => {
    const quote = quotes.get(s.code);
    const pdf = `/api/rfqs/${encodeURIComponent(r.id)}/document/${encodeURIComponent(s.code)}`;
    return { key: s.code, values: { sent: s.invited_at, reminded: s.reminders, quote: totals.get(s.code) },
      cells: {
        supplier: `<span class="rfq-asked-name">${esc(s.name)}</span>${s.asked ? `<small>${esc(s.asked)}</small>` : ""}`,
        sent: sent(s),
        reminded: s.reminders ? `${esc(plural(s.reminders, "time"))}<small>last ${esc(day(s.last_reminded_at))}</small>` : '<span class="cell-muted">—</span>',
        reply: reply(r, s, quote, drafts.has(s.code)),
        quote: totals.has(s.code) ? UI.listMoney(totals.get(s.code)) : '<span class="cell-muted">—</span>',
        portal: portal(s),
        actions: `<span class="rfq-asked-actions"><a href="${pdf}" class="btn btn-sm btn-ghost rfqPdf" data-supplier="${esc(s.code)}">RFQ PDF</a>${
          canPreview ? `<button type="button" class="btn btn-sm btn-ghost rfqPreview" data-supplier="${esc(s.code)}" data-name="${esc(s.name)}">Letter</button>` : ""}${
          this.supplierQuoteAction(r, s)}</span>`,
      } };
  });
  const by = r.confirmed_via === "autopilot" ? ` by ${UI.autopilotStar()}Autopilot` : "";
  const need = r.min_quotes ? `${plural(r.min_quotes, "quote")} needed` : "";
  const reason = (r.lines || []).map((line) => line.reason).find(Boolean) || "";
  const sub = [r.sent_at ? `Sent ${esc(day(r.sent_at))}${by} with the RFQ PDF, an Excel quote form and a portal link` : "Not sent yet",
    need ? `<span${reason ? ` title="${esc(reason)}"` : ""}>${esc(need)}</span>` : ""].filter(Boolean).join(" · ");
  const add = choices(r).any ? '<button type="button" class="btn btn-sm" data-rfq-action="add-supplier">Add supplier</button>' : "";
  const form = r.suppliers.length ? `<a href="/api/rfqs/${encodeURIComponent(r.id)}/quote-form" class="btn btn-sm btn-ghost rfqQuoteForm">Quote form (Excel)</a>` : "";
  return `<div class="rfq-asked">
    <header class="rfq-asked-head"><div><h2>Suppliers asked <span class="cx-tab-count">${r.suppliers.length}</span></h2><p>${sub}</p></div>
      <div class="rfq-asked-tools">${form}${add}</div></header>
    <div data-rfq-table class="rfq-asked-table">${UI.dataTable({ label: "Suppliers asked", columns, rows, empty: "No supplier asked yet" })}</div>
  </div>`;
}

// ---- the picker

function pickRow(s, { disabled = false, meta = "", kind = "" }) {
  const id = `rfq-pick-${esc(s.code)}`;
  return `<li class="rfq-picker-row${disabled ? " is-off" : ""}" data-search="${esc(`${s.name} ${s.code}`.toLowerCase())}">
    <input type="radio" name="pickSupplier" id="${id}" value="${esc(s.code)}" data-kind="${kind}"${disabled ? " disabled" : ""}>
    <label for="${id}"><span class="rfq-picker-name">${esc(s.name)}</span><small>${meta}</small></label>
    ${s.score != null ? `<span class="rfq-picker-score" title="Supplier score from our own orders, of 100">Score ${esc(formatQty(Number(s.score).toFixed(1)))}</span>` : ""}
  </li>`;
}

function group(title, rows) {
  return rows.length ? `<section class="rfq-picker-group"><h3>${esc(title)}</h3><ul>${rows.join("")}</ul></section>` : "";
}

/** Asks which supplier to add; resolves with { code, kind } or null. */
function pick(r) {
  const { open, prospects, closed } = choices(r);
  const byScore = (a, b) => (Number(b.score ?? -1) - Number(a.score ?? -1)) || a.name.localeCompare(b.name);
  const category = r.category_name ? `Approved for ${r.category_name}` : "Approved for this category";
  const suggested = open.filter((s) => Number(s.history) > 0).sort(byScore);
  const others = open.filter((s) => !(Number(s.history) > 0)).sort(byScore);
  const items = (r.lines || []).length === 1 ? "this item" : "these items";
  const body = group("Suggested", suggested.map((s) => pickRow(s, { kind: "invite", meta: `Has prices for ${items} · ${esc(category)}` })))
    + group(category, others.map((s) => pickRow(s, { kind: "invite", meta: "No prices on file yet" })))
    + group("New suppliers", prospects.map((s) => pickRow(s, { kind: "prospect", meta: s.checked ? "Identity checked" : "Identity check due before an award" })))
    + group("Can't be added", closed.map((s) => pickRow(s, { disabled: true, meta: esc(s.reason) })));
  const sending = r.status === "sent";
  return new Promise((resolve) => {
    const opener = document.activeElement;
    const dialog = document.createElement("dialog");
    dialog.className = "suite-confirm rfq-picker";
    dialog.setAttribute("aria-label", `Add a supplier to ${r.id}`);
    dialog.innerHTML = `<div class="suite-confirm-body"><h2>Add a supplier</h2>
      <p class="rfq-dialog-sub">${esc(r.id)} · ${sending ? "The supplier gets the same request the others got." : "The supplier is added to the request before it is sent."}</p>
      <label class="rfq-picker-search"><span class="sr-only">Search suppliers</span><i class="ti ti-search" aria-hidden="true"></i>
        <input type="search" placeholder="Search by name or code" autocomplete="off"></label>
      <div class="rfq-picker-list" role="radiogroup" aria-label="Suppliers">${body}<p class="rfq-picker-none" hidden>No supplier matches.</p></div>
      <div class="btn-row suite-confirm-actions"><button type="button" class="btn" data-cancel>Cancel</button>
        <button type="button" class="btn btn-primary" data-confirm disabled>${sending ? "Add and send" : "Add"}</button></div></div>`;
    const confirm = dialog.querySelector("[data-confirm]");
    const finish = (value) => {
      if (dialog.open) dialog.close();
      dialog.remove();
      if (opener?.isConnected) opener.focus({ preventScroll: true });
      resolve(value);
    };
    dialog.querySelector("[data-cancel]").onclick = () => finish(null);
    dialog.addEventListener("cancel", (event) => { event.preventDefault(); finish(null); });
    dialog.addEventListener("change", (event) => {
      const choice = event.target.closest('input[name="pickSupplier"]');
      if (!choice) return;
      confirm.disabled = false;
      confirm.textContent = choice.dataset.kind === "prospect" ? "Invite" : sending ? "Add and send" : "Add";
    });
    const search = dialog.querySelector('input[type="search"]');
    search.addEventListener("input", () => {
      const words = search.value.trim().toLowerCase();
      dialog.querySelectorAll(".rfq-picker-row").forEach((row) => { row.hidden = Boolean(words) && !row.dataset.search.includes(words); });
      dialog.querySelectorAll(".rfq-picker-group").forEach((section) => { section.hidden = ![...section.querySelectorAll(".rfq-picker-row")].some((row) => !row.hidden); });
      dialog.querySelector(".rfq-picker-none").hidden = [...dialog.querySelectorAll(".rfq-picker-row")].some((row) => !row.hidden);
    });
    confirm.onclick = () => {
      const choice = dialog.querySelector('input[name="pickSupplier"]:checked');
      if (choice) finish({ code: choice.value, kind: choice.dataset.kind });
    };
    document.body.append(dialog);
    dialog.showModal();
    search.focus();
  });
}

/** Adds the chosen supplier by the path the server has for it: a prospect, a draft's invitations, or an RFQ already out. */
async function addSupplier(host, r) {
  const choice = await pick(r);
  if (!choice) return;
  const words = { fallback: "The supplier was not added.", done: "supplier added",
    next: r.status === "sent" ? "The supplier has the request" : "Ready for buyer to send" };
  if (choice.kind === "prospect") await write(this, host, r, "prospects", { supplier_code: choice.code }, words);
  else if (r.status === "draft") await write(this, host, r, "invitees", { suppliers: [...r.suppliers.map((s) => s.code), choice.code] }, words);
  else await write(this, host, r, "add-supplier", { supplier_code: choice.code }, words);
}

export function install(view) {
  view.suppliersCard = suppliersCard;
  view.addSupplier = addSupplier;
}
