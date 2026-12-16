/**
 * Pieces the RFQ screens share: the quote grid (one row per item, used to enter a quote and to check one read from an
 * email), its live totals (worked out by the server with the comparison's own arithmetic, never here), and the small
 * warning shown when an emailed reply's sender could not be confirmed.
 */
export const esc = (value) => escapeHtml(value ?? "");
export const money = (value) => (value == null || value === "" ? "—" : UI.money(value, true));

/** A small warning line, not an error wall: the server's plain words (`sender_warning`) and nothing when there are none. */
export function senderWarning(words) {
  return words ? `<p class="rfq-sender-warn" role="note"><i class="ti ti-alert-triangle" aria-hidden="true"></i>${esc(words)}</p>` : "";
}

const number = (cls, { value = "", min = "0", max = "", step = "0.01", label, attrs = "" }) =>
  `<input type="number" class="${cls}" inputmode="decimal" min="${esc(min)}"${max === "" ? "" : ` max="${esc(max)}"`} step="${esc(step)}"
    value="${esc(value)}" aria-label="${esc(label)}"${attrs}>`;

/** The delivery date of one item, with how far away it is under it (the page fills that in as the date changes). */
export function deliveryInput(cls, name, value = "", { min = "", required = false } = {}) {
  return `<input type="date" class="${cls} rfq-delivery-date" value="${esc(value)}"${min ? ` min="${esc(min)}"` : ""}${required ? " required" : ""}
    aria-label="Estimated delivery date for ${esc(name)}"><output class="rfq-delivery-offset"></output>`;
}

/**
 * The quote grid. `mode` "entry" (a buyer types a quote: every value can be changed) or "draft" (values read from an
 * email: quantity is the quantity asked, as the reply is for the whole of it). `rows` are
 * { no, name, code, qty, uom, whole, max, price, discount, gst, delivery, deliveryRequired, hint, enter, attrs }.
 */
export function quoteGrid({ mode, rows, gstList = "" }) {
  const draft = mode === "draft";
  const k = draft ? { price: "dPrice", disc: "dDisc", gst: "dGst", days: "dDays" } : { price: "qPrice", disc: "qDisc", gst: "qGst", days: "qDays" };
  const read = (value) => (draft ? ` data-read="${esc(value)}"` : "");
  const body = rows.map((row) => {
    const typed = (what) => ((row.enter || []).includes(what) ? " required" : ""); // not confirmed in the document: type it
    const unit = UI.unit(row.uom);
    const asked = UI.quantity(row.qty, row.uom);
    const quantity = draft ? `<span class="rfq-qty-fixed">${esc(asked)}</span>`
      : `<span class="rfq-with-unit">${number("qQty", { value: formatQty(row.qty), min: row.whole ? "1" : "0.0001", max: row.max ?? row.qty,
        step: row.whole ? "1" : "0.0001", label: `Quantity offered for ${row.name}`, attrs: ` data-unit="${esc(row.uom)}" data-asked="${esc(row.qty)}"` })}<span>${esc(unit)}</span></span>`;
    return `<tr data-line="${esc(row.no)}"${row.attrs || ""}>
      <th scope="row" class="rfq-grid-item"><span>${esc(row.name)}</span>${draft ? "" : `<small>Asked ${esc(asked)}</small>`}</th>
      <td class="rfq-grid-qty">${quantity}</td>
      <td class="num">${number(k.price, { value: row.price ?? "", step: "0.0001", label: `Price for ${row.name}`, attrs: read(row.price ?? "") + typed("unit_price") })}</td>
      <td class="num">${number(k.disc, { value: row.discount ?? "0", max: "100", label: `Discount for ${row.name}`, attrs: read(row.discount ?? "0") + typed("discount_pct") })}</td>
      <td class="num">${number(k.gst, { value: row.gst ?? "", max: "100", label: `GST rate for ${row.name}`, attrs: (gstList ? ` list="${esc(gstList)}"` : "") + read(row.gst ?? "") + typed("gst_rate") })}</td>
      <td class="rfq-grid-date"${draft ? ` data-read="${esc(row.delivery || "")}"` : ""}>${deliveryInput(k.days, row.name, row.delivery || "", { min: draft ? "" : businessToday(), required: row.deliveryRequired })}${
        row.hint ? `<small class="cell-muted">${esc(row.hint)}</small>` : ""}</td>
      <td class="num rfq-grid-total"><output data-line-total>—</output></td>
    </tr>`;
  }).join("");
  return `<div class="rfq-grid-wrap"><table class="rfq-grid${draft ? " is-draft" : ""}">
    <colgroup><col class="c-item"><col class="c-qty"><col class="c-price"><col class="c-disc"><col class="c-gst"><col class="c-date"><col class="c-total"></colgroup>
    <thead><tr><th scope="col">Item</th><th scope="col">${draft ? "Quantity" : "Quantity offered"}</th><th scope="col" class="num">Unit price ₹</th>
      <th scope="col" class="num">Discount %</th><th scope="col" class="num">GST %</th><th scope="col">Delivery date</th><th scope="col" class="num">Line total</th></tr></thead>
    <tbody>${body}</tbody></table></div>`;
}

/** The totals beside a grid: goods, charges, GST and the total with GST, all from the server's preview. */
export function totalsBlock() {
  const row = (key, label) => `<div${key === "total" ? ' class="is-total"' : ""}><dt>${label}</dt><dd><output data-total="${key}">—</output></dd></div>`;
  return `<dl class="rfq-totals" aria-live="polite">${row("goods", "Goods")}${row("charges", "Freight and charges")}${row("gst", "GST")}${row("total", "Total with GST")}</dl>`;
}

const clean = (value) => String(value ?? "").trim();

/**
 * Live totals: whenever a value changes, the complete rows (price and GST rate filled in) go to the server's preview and
 * the line totals and the block are filled in from its answer. `read()` gives { supplier, charges: {...}, lines: [...] }.
 * Nothing is saved; a value the server will not take leaves the figures as "—".
 */
export function wireLiveTotals(root, rfqId, read) {
  let timer = null;
  let asked = 0;
  const outputs = () => root.querySelectorAll("[data-line-total], [data-total]");
  const blank = () => outputs().forEach((out) => { out.textContent = "—"; });
  const run = async () => {
    const { supplier, charges, lines } = read();
    const complete = lines.filter((line) => clean(line.unit_price) && clean(line.gst_rate));
    if (!supplier || !complete.length) { blank(); return; }
    const mine = ++asked;
    try {
      const res = await API.postJSON(`/api/rfqs/${encodeURIComponent(rfqId)}/quote-preview`, {
        supplier_code: supplier, ...Object.fromEntries(Object.entries(charges).map(([key, value]) => [key, clean(value) || "0"])),
        lines: complete.map((line) => ({ ...line, discount_pct: clean(line.discount_pct) || "0", qty: clean(line.qty) || null })),
      });
      if (mine !== asked || !root.isConnected) return;
      if (!res.ok) { blank(); return; }
      const byLine = new Map(res.data.lines.map((line) => [String(line.rfq_line_no), line]));
      root.querySelectorAll("tr[data-line]").forEach((tr) => {
        const out = tr.querySelector("[data-line-total]");
        const line = byLine.get(tr.dataset.line);
        if (out) out.textContent = line ? UI.money(line.value, true) : "—";
      });
      for (const key of ["goods", "charges", "gst", "total"]) {
        const out = root.querySelector(`[data-total="${key}"]`);
        if (out) out.textContent = UI.money(res.data[key], true);
      }
    } catch {
      if (mine === asked && root.isConnected) blank();
    }
  };
  const later = () => { clearTimeout(timer); timer = setTimeout(run, 250); };
  root.addEventListener("input", later);
  root.addEventListener("change", later);
  run();
  return run;
}
