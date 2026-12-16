/**
 * Entering a supplier's quote and checking a reply read from email, on one grid per supplier: plain column names with
 * units, quantity offered starting at the quantity asked, live totals from the server. The save and confirm calls are
 * the page's own (rfqs.js `wire`); only the layout and words are here.
 */
import { esc, money, quoteGrid, senderWarning, totalsBlock, wireLiveTotals } from "./rfq-kit.js";

const field = (label, control, cls = "") => `<label class="field${cls ? ` ${cls}` : ""}">${label}${control}</label>`;
const amount = (id, label) => field(label, `<input type="number" min="0" step="0.01" inputmode="decimal" id="${id}" placeholder="0">`);

/** The entry form: who and on what terms, the grid, the charges and the totals. Hidden until "Enter quote". */
function quoteForm(r) {
  const c = r.comparison;
  if (!c || !c.can_quote) return "";
  const rules = new Map((r.lines || []).map((line) => [line.line_no, line]));
  const quoted = new Set((r.quotes || []).map((q) => q.supplier_code));
  const rows = c.lines.map((line) => {
    const rule = rules.get(line.rfq_line_no) || {};
    return { no: line.rfq_line_no, name: line.name, qty: line.qty, uom: line.uom, whole: rule.whole_quantity,
      max: r.max_quantity ? String(Math.min(Number(line.qty), Number(r.max_quantity))) : line.qty };
  });
  const suppliers = r.suppliers.filter((s) => s.display_state !== "Declined").map((s) =>
    `<option value="${esc(s.code)}">${esc(s.name)}${quoted.has(s.code) ? " · replaces the quote on file" : ""}</option>`).join("");
  return `<div id="quoteForm" class="rfq-entry" style="display:none">
    <section class="card rfq-entry-card" aria-label="Enter quote">
      <header class="rfq-entry-head"><h2>Enter quote</h2><span class="cell-muted">${esc(r.id)}</span></header>
      <div class="rfq-entry-terms">
        ${field("Supplier", `<select id="qSupplier">${suppliers}</select>`, "is-wide")}
        ${UI.filterDateField({ label: "Valid until", name: "qValid" })}
        ${field("Payment terms", '<select id="qTerms"><option value="">Supplier’s usual terms</option></select>')}
        ${field("Price basis", '<select id="qBasis"><option value="firm">Firm price</option><option value="linked">Linked to a metal price</option></select>')}
        <label class="field" data-linked hidden>Metal<input type="text" id="qMetal" maxlength="60" placeholder="Copper"></label>
        <label class="field" data-linked hidden>Base rate ₹<input type="number" min="0" step="0.01" id="qBaseRate"></label>
        <label class="field" data-linked hidden>Per<input type="text" id="qBaseUom" maxlength="20" placeholder="kg"></label>
      </div>
      <datalist id="qGstRates">${(r.gst_rates || []).map((rate) => `<option value="${esc(rate)}"></option>`).join("")}</datalist>
      ${quoteGrid({ mode: "entry", rows, gstList: "qGstRates" })}
      <div class="rfq-entry-foot">
        <div class="rfq-entry-charges">
          ${amount("qFreight", "Freight ₹")}${amount("qPacking", "Packing ₹")}${amount("qInsurance", "Insurance ₹")}${amount("qOneOff", "One-off charge ₹")}
          ${field("One-off charge for", '<input type="text" id="qOneOffLabel" maxlength="200" placeholder="Tooling, pattern">')}
          ${field("Freight paid by", '<select id="qFreightBy"><option value="">Not stated</option><option value="supplier">Supplier (in the price)</option><option value="us">Us (charged separately)</option></select>')}
          ${field("Warranty (months)", '<input type="number" min="0" step="1" id="qWarranty">')}
          ${amount("qMinOrder", "Minimum order ₹")}
          ${field("All items or none", '<input type="checkbox" id="qAllOrNone">')}
        </div>
        ${totalsBlock()}
      </div>
      <footer class="rfq-entry-actions">
        <p class="note-line" id="quoteNote" role="status"></p>
        <button type="button" class="btn btn-sm" id="cancelQuote">Cancel</button>
        <button type="button" class="btn btn-primary btn-sm" id="saveQuote">Save the quote</button>
      </footer>
    </section>
  </div>`;
}

/** How the delivery date of a line read from email is shown: the date the reader found, else a prompt to enter it. */
function draftDelivery(line) {
  const date = line.delivery_on || (line.notes || []).find((note) => note.startsWith("Estimated delivery date: "))?.slice(25) || "";
  const missing = (line.delivery_days != null || (line.to_enter || []).includes("delivery")) && !date;
  return { delivery: date, deliveryRequired: Boolean(date) || missing, hint: missing ? "Check the supplier’s reply and enter the date." : "" };
}

/** One reply read from a supplier's email, as a card: what was read, the grid to check it, and the decision. */
function replyCard(view, r, d, can) {
  const who = esc(d.supplier_name || d.from || "Unknown sender");
  const asked = new Map((r.lines || []).map((line) => [line.line_no, line]));
  const unsure = d.confidence && Number(d.confidence) < 0.8 ? " · the reader was unsure, so check every figure" : "";
  const notes = [...(d.check_notes ?? d.assumptions ?? [])].map((x) => `<li>${esc(x)}</li>`).join("");
  const problems = (d.problems || []).map((x) => `<li>${esc(x)}</li>`).join("");
  let body;
  if (d.status === "needs_person") {
    body = '<p class="rfq-reply-text">Check the source and enter the quote yourself if needed.</p>';
  } else if (d.intent === "quote") {
    const rows = d.lines.map((l) => ({ no: l.rfq_line_no, name: l.name, qty: asked.get(l.rfq_line_no)?.qty ?? "", uom: asked.get(l.rfq_line_no)?.uom,
      price: l.unit_price, discount: l.discount_pct ?? "", gst: l.gst_rate, enter: l.to_enter, ...draftDelivery(l), attrs: ` data-draft="${esc(d.id)}"` }));
    const terms = [["Valid until", d.valid_until ? UI.date(d.valid_until) : "Not stated"], ["Freight", Number(d.freight) ? money(d.freight) : "None"],
      ["Packing", Number(d.packing_forwarding) ? money(d.packing_forwarding) : "None"]];
    body = `${quoteGrid({ mode: "draft", rows })}
      <div class="rfq-reply-foot"><dl class="rfq-reply-terms">${terms.map(([k, v]) => `<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl>${totalsBlock()}</div>`;
  } else if (d.intent === "decline") {
    body = `<p class="rfq-reply-text">${who} says it will not quote${d.decline_reason ? `: “${esc(d.decline_reason)}”` : "."}</p>`;
  } else if (d.intent === "question") {
    body = `<p class="rfq-reply-text">${who} asks: “${esc(d.question || "")}” <span class="cell-muted">(a task has been made for the buyer)</span></p>`;
  } else {
    body = '<p class="rfq-reply-text cell-muted">Nothing to enter from this reply.</p>';
  }
  const confirmable = d.status === "pending" && (d.intent === "quote" || d.intent === "decline");
  return `<article class="rfq-reply" data-reply="${esc(d.id)}" data-supplier="${esc(d.supplier_code || "")}">
    <header class="rfq-reply-head"><strong>${who}</strong>
      <span class="rfq-reply-meta">${esc(d.subject || "Email reply")} · read as ${esc(d.intent || "unclear")}${esc(unsure)}</span></header>
    ${senderWarning(d.sender_warning)}
    ${d.intent === "quote" && d.status === "pending" ? '<p class="rfq-reply-legend"><span class="rfq-read-mark" aria-hidden="true"></span>Read from the email: check each value. A value you change shows what was read.</p>' : ""}
    ${body}
    ${problems ? `<ul class="rfq-reply-notes is-problem">${problems}</ul>` : ""}
    ${notes ? `<ul class="rfq-reply-notes">${notes}</ul>` : ""}
    <footer class="rfq-reply-actions">
      <button type="button" class="btn btn-sm btn-ghost" data-preview-draft="${esc(d.id)}"><i class="ti ti-file-search" aria-hidden="true"></i> Preview source</button>
      <a class="btn btn-sm btn-ghost" href="#/rfqs/${encodeURIComponent(r.id)}?${new URLSearchParams({ quoteDraft: d.id, trail: "1" })}">Decision trail</a>
      <span class="rfq-tools-gap"></span>
      ${can ? `<button type="button" class="btn btn-sm draftReread" data-id="${esc(d.id)}">Read again</button>` : ""}
      ${can ? `<button type="button" class="btn btn-sm draftDismiss" data-id="${esc(d.id)}">Dismiss</button>` : ""}
      ${can && confirmable ? `<button type="button" class="btn btn-primary btn-sm draftConfirm" data-id="${esc(d.id)}">${d.intent === "decline" ? "Confirm the refusal" : "Confirm this quote"}</button>` : ""}
    </footer>
    ${can ? `<label class="field rfq-dismiss-reason" id="draftDismissReason${esc(d.id)}" hidden>Reason for dismissing<input required></label>` : ""}
    <p class="note-line draftNote" data-id="${esc(d.id)}" role="status"></p>
  </article>`;
}

/** Replies the assistant read from the suppliers' mail, each waiting for a buyer. The `.panel` class is what the tests find. */
function draftsPanel(r) {
  const open = (r.drafts || []).filter((d) => d.status === "pending" || d.status === "needs_person");
  if (!open.length) return "";
  const can = r.comparison && r.comparison.can_quote;
  // once the request no longer takes quotes (awarded, closed) a reply is no longer something to check
  const title = r.status === "sent" ? `${plural(open.length, "reply", "replies")} to check`
    : `${plural(open.length, "reply", "replies")} that came in too late to count`;
  return `<section class="panel rfq-replies" aria-label="Replies read from email">
    <div class="panel-title">Replies read from email · ${title}</div>
    <p class="rfq-replies-sub">${r.status === "sent" ? "Nothing counts until you confirm it." : "The quotation request no longer takes quotes."}</p>
    ${open.map((d) => replyCard(this, r, d, can)).join("")}
  </section>`;
}

/** A value read from the email that the buyer changed is marked, with what was read under it. */
function wireReadMarks(root) {
  root.querySelectorAll(".rfq-grid.is-draft [data-read]").forEach((input) => {
    if (input.tagName === "TD") return;
    const was = document.createElement("small");
    was.className = "rfq-was";
    input.after(was);
    const show = () => {
      const changed = input.value.trim() !== input.dataset.read.trim();
      input.classList.toggle("is-edited", changed);
      was.textContent = changed ? `was ${input.dataset.read || "blank"}` : "";
    };
    input.addEventListener("input", show);
  });
}

function wireTotals(view, r) {
  const page = document.getElementById("appContent");
  const form = page?.querySelector("#quoteForm");
  const rowsOf = (root, k) => [...root.querySelectorAll("tbody tr[data-line]")].map((tr) => ({
    rfq_line_no: Number(tr.dataset.line), unit_price: tr.querySelector(k.price)?.value, discount_pct: tr.querySelector(k.disc)?.value,
    gst_rate: tr.querySelector(k.gst)?.value, qty: tr.querySelector(".qQty")?.value || null,
  }));
  if (form) {
    const value = (id) => form.querySelector(`#${id}`)?.value;
    wireLiveTotals(form, r.id, () => ({ supplier: value("qSupplier"),
      charges: { freight: value("qFreight"), packing_forwarding: value("qPacking"), insurance: value("qInsurance"), one_off_charge: value("qOneOff") },
      lines: rowsOf(form, { price: ".qPrice", disc: ".qDisc", gst: ".qGst" }) }));
  }
  page?.querySelectorAll(".rfq-reply").forEach((card) => {
    const d = (r.drafts || []).find((entry) => String(entry.id) === card.dataset.reply);
    if (!d || d.intent !== "quote" || !card.querySelector(".rfq-grid")) return;
    wireLiveTotals(card, r.id, () => ({ supplier: d.supplier_code,
      charges: { freight: d.freight, packing_forwarding: d.packing_forwarding },
      lines: rowsOf(card, { price: ".dPrice", disc: ".dDisc", gst: ".dGst" }) }));
    wireReadMarks(card);
  });
}

export function install(view) {
  UI.loadStyles("/css/rfq-record.css");
  view.quoteForm = quoteForm;
  view.draftsPanel = draftsPanel;
  const wire = view.wire;
  view.wire = function (r) {
    wire.call(this, r);
    wireTotals(this, r);
  };
}
