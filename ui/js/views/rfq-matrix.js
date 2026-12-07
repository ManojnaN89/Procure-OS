/** The quote comparison of an RFQ: one table for the whole RFQ, a column per supplier, the award in its last row. */
import { saveAward } from "./rfq-compare.js";

const esc = (value) => escapeHtml(value ?? "");
const money = (value) => value == null || value === "" ? "—" : UI.money(value, true);
const paise = (value) => DashKit.paise(value);
const lines = (r) => r.comparison.lines;
const pct = (part, whole) => {
  if (!whole) return null;
  const value = Math.round((part / whole) * 1000) / 10;
  if (value === 0) return "Same";
  return `${value < 0 ? "−" : "+"}${Math.abs(value).toFixed(1)}%`;
};
const tick = (is, html) => (is ? '<span class="rfq-tick" aria-label="Best">✓</span> ' : "") + html;
const claimed = (r) => /claimed back/.test(r.comparison.basis || "");

// ---- the suppliers as columns: recommended, then by rank, those failing a must-have, then those with no quote

function supplierOffers(r, code) {
  return lines(r).map((line) => ({ line, offer: line.offers.find((o) => o.supplier_code === code) })).filter((entry) => entry.offer);
}

/** Every must-have across the supplier's items: a check is met only when it is met on each of them. */
function mustHaves(entries) {
  const names = new Map();
  for (const { offer } of entries) {
    const checks = offer.checks?.length ? offer.checks
      : (offer.flags || []).map((detail) => ({ name: "Must-have", pass: false, detail }));
    for (const check of checks) names.set(check.name, (names.get(check.name) ?? true) && check.pass);
  }
  const failed = [...names].filter(([, pass]) => !pass).map(([name]) => name);
  return { total: names.size, met: names.size - failed.length, failed };
}

function weightedScore(entries) {
  const scored = entries.filter(({ offer }) => offer.score != null);
  const weight = scored.reduce((sum, { offer }) => sum + Number(offer.value || 0), 0);
  return scored.length && weight
    ? scored.reduce((sum, { offer }) => sum + Number(offer.score) * Number(offer.value || 0), 0) / weight : null;
}

function columnsOf(view, r) {
  const weighted = view.rankingRule(r.comparison).weighted;
  const quotes = new Map(r.comparison.suppliers.map((quote) => [quote.code, quote]));
  const first = lines(r)[0];
  const recommended = first?.recommended && lines(r).every((line) => line.recommended === first.recommended) ? first.recommended : null;
  const columns = [...quotes.values()].map((quote) => {
    const entries = supplierOffers(r, quote.code);
    const compliant = entries.length > 0 && entries.every(({ offer }) => offer.compliant);
    const counts = entries.every(({ offer }) => offer.counts !== false);
    return { code: quote.code, name: quote.name, quote, entries, must: mustHaves(entries), compliant, eligible: compliant && counts,
      score: weightedScore(entries), recommended: quote.code === recommended, ineligible: !compliant };
  });
  const order = (a, b) => {
    if (weighted && a.score != null && b.score != null && a.score !== b.score) return b.score - a.score;
    const x = paise(a.quote.total_compared), y = paise(b.quote.total_compared);
    return x === y ? a.code.localeCompare(b.code) : x < y ? -1 : 1;
  };
  const eligible = columns.filter((c) => c.eligible).sort(order);
  eligible.forEach((c, i) => { c.rank = i + 1; });
  const sorted = [...columns].sort((a, b) => (b.recommended - a.recommended)
    || ((a.rank ?? 999) - (b.rank ?? 999)) || (a.ineligible - b.ineligible) || order(a, b));
  const none = r.suppliers.filter((s) => !quotes.has(s.code))
    .map((s) => ({ code: s.code, name: s.name, supplier: s, declined: s.display_state === "Declined" }));
  return { columns: sorted, none, eligible, weighted };
}

// ---- rows: each cell is { key, html }; a row whose keys are all equal is an identical row

function lowestOf(columns, pick) {
  const values = columns.filter((c) => c.eligible && pick(c) != null).map((c) => [pick(c), c]);
  if (values.length < 2) return null;
  return values.reduce((best, entry) => entry[0] < best[0] ? entry : best)[1];
}

function totalGap(view, c, best) {
  if (!best) return "";
  if (c === best) return '<small class="rfq-delta rfq-good">lowest</small>';
  const delta = paise(c.quote.total_compared) - paise(best.quote.total_compared);
  const size = delta < 0n ? -delta : delta;
  const share = pct(Number(delta), Number(paise(best.quote.total_compared)));
  return `<small class="rfq-delta">${delta < 0n ? "−" : "+"}${UI.money(view.comparisonCost(size), size % 100n !== 0n)}${share ? ` (${share})` : ""}</small>`;
}

/** The quoted figure against a reference over the items that have one, as a signed percentage (display only). */
function against(entries, offered, reference) {
  let a = 0, b = 0;
  for (const { line, offer } of entries) {
    const ref = reference(line, offer);
    if (ref == null) continue;
    a += offered(line, offer);
    b += Number(ref);
  }
  return b ? pct(a - b, b) : null;
}

function deliveryOf(view, r, c) {
  let worst = null;
  for (const { line, offer } of c.entries) {
    const fact = (line.explanation?.offers || []).find((f) => f.quote === offer.quote_no);
    const timing = view.offerTiming(r, line, offer, fact);
    if (!worst || (timing.offset ?? -1e9) > (worst.offset ?? -1e9)) worst = timing;
  }
  return worst;
}

const dueOf = (r) => lines(r).map((line) => line.need_by).filter(Boolean).sort()[0] || null;

function defaultRows(view, r, model) {
  const { columns, weighted } = model;
  const at = (c) => columns.indexOf(c);
  const due = dueOf(r);
  const cheapest = lowestOf(columns, (c) => paise(c.quote.total_compared));
  const delivered = new Map(columns.map((c) => [c, deliveryOf(view, r, c)]));
  const earliest = lowestOf(columns.filter((c) => delivered.get(c)?.date), (c) => Date.parse(delivered.get(c).date));
  const terms = lowestOf(columns, (c) => -(c.quote.payment_days ?? 0));
  const onTime = lowestOf(columns, (c) => -Number(c.quote.history?.on_time_pct ?? -1));
  const last = columns.map((c) => against(c.entries, (line, o) => Number(o.net_price) * Number(line.qty),
    (line, o) => o.last_price == null ? null : Number(o.last_price) * Number(line.qty)));
  const estimates = new Map((r.lines || []).map((line) => [line.line_no, line.estimate]));
  const estimate = columns.map((c) => against(c.entries, (line, o) => Number(o.value), (line) => estimates.get(line.rfq_line_no)));
  const lowestShare = (values, c) => {
    const num = (v) => v === "Same" ? 0 : Number(v.replace("−", "-"));
    const nums = values.filter(Boolean).map(num);
    return c.eligible && values[at(c)] && nums.length > 1 && num(values[at(c)]) === Math.min(...nums);
  };
  const row = (group, label, cell, extra = {}) => ({ group, label, cell, ...extra });
  const rows = [row("Cost", "Total cost", (c) => ({ key: c.quote.total_compared,
    html: tick(cheapest === c, `<strong class="rfq-total">${money(c.quote.total_compared)}</strong>`) + totalGap(view, c, cheapest)
      + (c.quote.lines_quoted < lines(r).length ? `<small class="rfq-risk">Quoted ${c.quote.lines_quoted} of ${lines(r).length} items</small>` : "") }),
  { keep: true, hint: r.comparison.basis ? `Compared on ${r.comparison.basis}.` : "" })];
  for (const [label, values] of [["vs last price paid", last], ["vs estimate", estimate]]) {
    if (!values.some(Boolean)) continue;
    rows.push(row("Cost", label, (c) => ({ key: values[at(c)] ?? "—",
      html: values[at(c)] == null ? "—" : tick(lowestShare(values, c), values[at(c)] === "Same" ? `Same as ${label.replace("vs ", "")}` : values[at(c)]) })));
  }
  rows.push(row("Delivery and terms", `Delivery${due ? ` (due ${UI.date(due)})` : ""}`, (c) => {
    const t = delivered.get(c);
    if (!t) return { key: "—", html: "—" };
    return { key: `${t.date}|${t.text}`, html: tick(earliest === c, t.date ? UI.date(t.date) : "—")
      + `<small${t.offset > 0 ? ' class="rfq-risk"' : ""}>${esc(t.text || "")}</small>` };
  }));
  if (columns.some((c) => c.entries.some(({ offer }) => offer.qty_offered != null))) {
    rows.push(row("Delivery and terms", "Quantity offered", (c) => {
      const part = c.entries.find(({ offer }) => offer.qty_offered != null);
      if (!part) return { key: "Full", html: "Full" };
      const { line, offer } = part;
      return { key: String(offer.qty_offered),
        html: `<span class="rfq-risk">${esc(formatQty(offer.qty_offered))} of ${esc(formatQty(line.qty))}</span>`
          + `<small>${esc(line.name)} short by ${esc(formatQty(Number(line.qty) - Number(offer.qty_offered)))}</small>` };
    }));
  }
  rows.push(row("Delivery and terms", "Payment terms", (c) => {
    const net = c.quote.payment_days;
    return { key: net ?? "—", html: net == null ? "—" : tick(terms === c && net > 0, esc(net ? `Net ${net} days` : "Pay on delivery")) };
  }));
  rows.push(row("Supplier", "On-time delivery · Rejection", (c) => {
    const h = c.quote.history || {};
    if (h.on_time_pct == null || !Number(h.deliveries)) return { key: "—", html: '<span class="rfq-muted">No deliveries yet</span>' };
    return { key: `${h.on_time_pct}|${h.rejection_pct}`,
      html: `${tick(onTime === c && h.on_time_pct != null, h.on_time_pct == null ? "—" : `${esc(formatQty(h.on_time_pct))}%`)} · ${
        h.rejection_pct == null ? "—" : `${esc(formatQty(h.rejection_pct))}%`}` };
  }));
  rows.push(row("Supplier", "Must-haves", (c) => {
    const { total, met, failed } = c.must;
    return { key: `${met}/${total}`, html: `<span class="${failed.length ? "rfq-risk" : "rfq-good"}">${failed.length ? "" : "✓ "}${
      total ? `${met} of ${total} met` : "Not met"}</span>
      <button type="button" class="rfq-info" data-musthave="${esc(c.code)}" aria-label="${esc(`Must-have checks for ${c.name}`)}">i</button>`
      + (failed.length ? `<small class="rfq-risk">${esc(failed.join(" · "))}</small>` : "") };
  }, { keep: true }));
  rows.push(row("Supplier", "Risks", (c) => {
    const risks = c.quote.risks || [];
    if (!risks.length) return { key: "None", html: "None" };
    return { key: risks.join("|"), html: `<span class="rfq-warn">${risks.length}</span>
      <small title="${esc(risks.join("; "))}">${esc(risks.join(" · "))}</small>` };
  }, { keep: true }));
  if (weighted) {
    rows.push(row("Decision", "Weighted score", (c) => c.score == null ? { key: "—", html: "—" }
      : { key: c.score, html: `<span class="rfq-bar" aria-hidden="true"><i style="width:${Math.max(0, Math.min(100, c.score))}%"></i></span>
        <strong>${esc(formatQty(c.score.toFixed(1)))}</strong>` }, { keep: true }));
  }
  rows.push(row("Decision", "Rank", (c) => ({ key: c.rank ?? "—", html: c.rank ? `<strong>${c.rank}</strong>` : "—" }), { keep: true }));
  return rows;
}

function moreRows(view, r, model) {
  const { columns } = model;
  const due = dueOf(r);
  const row = (label, cell, extra = {}) => ({ label, cell, ...extra });
  const rows = lines(r).map((line) => {
    const offerOf = (c) => c.entries.find((e) => e.line === line)?.offer;
    const best = lowestOf(columns, (c) => offerOf(c) ? Number(offerOf(c).net_price) : null);
    return row(`${esc(line.name)} · ${esc(UI.quantity(line.qty, line.uom))}`, (c) => {
      const offer = offerOf(c);
      if (!offer) return { key: "—", html: '<span class="rfq-muted">No quote</span>' };
      return { key: offer.net_price, html: tick(best === c, money(offer.net_price))
        + (Number(offer.discount_pct) ? `<small>${esc(formatQty(offer.discount_pct))}% discount</small>` : "") };
    });
  });
  const splits = lines(r).filter((line) => line.split && !line.awarded);
  if (splits.length) rows.push(row("Split", null, { span: splits.map((line) => splitWords(view, r, line)).join("<br>") }));
  rows.push(row("Freight", (c) => {
    const total = paise(c.quote.freight) + paise(c.quote.packing_forwarding);
    return { key: String(total), html: total ? money(view.comparisonCost(total)) : "Included" };
  }));
  rows.push(row(claimed(r) ? "GST (recoverable)" : "GST", (c) => ({ key: c.quote.total_gst, html: money(c.quote.total_gst) })));
  rows.push(row("Quote valid until", (c) => {
    const until = c.quote.valid_until;
    return { key: until || "—", html: until ? `<span${due && until < due ? ' class="rfq-warn"' : ""}>${UI.date(until)}</span>` : "—" };
  }));
  rows.push(row("Deviations from our terms", (c) => {
    const text = (c.quote.deviations || "").trim();
    return { key: text || "None", html: text ? `<span class="rfq-warn">1</span><small>${esc(text)}</small>` : "None" };
  }));
  return rows;
}

function splitWords(view, r, line) {
  const split = line.split;
  const name = lines(r).length > 1 ? `${esc(line.name)}: ` : "";
  if (split.worthwhile) {
    const parts = split.parts.map(({ supplier_code: code, qty }) => [code, qty]);
    const names = parts.map(([code, qty]) => `${esc(view.supplierName(r, code))} ${esc(UI.quantity(qty, line.uom))}`).join(" + ");
    return `${name}<strong>Worth it</strong> · ${names}
      <button type="button" class="btn btn-primary btn-sm" data-award-split="${esc(line.rfq_line_no)}" data-parts="${esc(JSON.stringify(parts))}">Award split</button>`;
  }
  const saving = Number(split.saving) ? ` saves ${money(split.saving)} on price` : "";
  const freight = Number(split.extra_freight) ? ` adds ${money(split.extra_freight)} freight` : "";
  return `${name}Not worth it${saving || freight ? `: splitting${saving}${saving && freight ? " but" : ""}${freight}` : ""}.`;
}

// ---- headers and the decision row

const SOURCES = { portal: "Portal", entered: "Entered by buyer", email: "From email" };

function heading(view, c) {
  const state = c.recommended ? UI.statusChip("Recommended", "approved") : c.ineligible ? UI.statusChip("Must-have failed", "rejected") : "";
  return `<th scope="col" class="rfq-col${c.recommended ? " is-recommended" : ""}${c.ineligible ? " is-ineligible" : ""}" data-supplier="${esc(c.code)}">
    <div class="rfq-col-state">${state}</div>
    <div class="rfq-col-name"><span>${esc(c.name)}</span>${c.quote.msme ? '<span class="rfq-tag">MSME</span>' : ""}</div>
    <small class="rfq-col-source">${esc(SOURCES[c.quote.channel] || "")}${c.quote.quote_no ? view.sourceButton(c.quote.quote_no, c.name, false) : ""}</small></th>`;
}

function headingNone(r, c) {
  const enter = !c.declined && r.comparison.can_quote && c.supplier?.invited_at
    ? `<button type="button" class="btn btn-sm" data-record-quote="${esc(c.code)}">Enter quote</button>` : "";
  return `<th scope="col" class="rfq-col is-none" data-supplier="${esc(c.code)}"><div class="rfq-col-state">${
    c.declined ? UI.statusChip("Declined", "rejected") : UI.statusChip("No quote yet", "draft")}</div>
    <div class="rfq-col-name"><span>${esc(c.name)}</span></div>${enter}</th>`;
}

function proposedCodes(r) {
  const waiting = (r.award_waiting?.lines || []).flatMap((entry) => (entry.picked || []).map((part) => part.supplier_code));
  const decided = (r.award_decision?.supplier_recommendations || []).flatMap((entry) => entry.selected || []);
  return new Set([...waiting, ...decided]);
}

/** Why a supplier cannot be awarded as a whole, or "" when it can. */
function blocked(view, c) {
  for (const { line, offer } of c.entries) {
    if (line.awarded || view.offerChoice(line, offer).eligible) continue;
    return offer.qty_offered != null ? "Offers only part of the quantity: split the item"
      : offer.counts === false ? offer.why_not || "This supplier cannot be awarded yet"
        : offer.flags?.some((flag) => flag.startsWith("expired")) ? "The quote has expired: ask for a renewed price"
          : "This offer cannot be awarded on its own";
  }
  return "";
}

function decisionCell(view, r, c, canAward) {
  const awarded = new Set(lines(r).flatMap((line) => (line.awarded_parts || []).map((part) => part.supplier_code)));
  const done = awarded.has(c.code) ? '<span class="rfq-decided">Awarded</span>' : "";
  if (r.status === "award_proposed" || r.award_waiting) return proposedCodes(r).has(c.code) ? '<span class="rfq-decided">Proposed</span>' : done;
  if (!canAward || !c.entries.some(({ line }) => !line.awarded)) return done;
  const why = blocked(view, c);
  return `<button type="button" class="btn ${c.recommended ? "btn-primary" : ""} rfq-award${c.ineligible ? " is-dimmed" : ""}"
    data-award-supplier="${esc(c.code)}"${why ? ` disabled title="${esc(why)}"` : ""}>${r.kind === "period" ? "Propose award" : "Award"}</button>${
    c.ineligible && !why ? '<small class="rfq-award-note">needs a reason and approval</small>' : ""}`;
}

// ---- why this supplier

/** One line when the award went to someone other than the recommended supplier: who, and the buyer's reason. */
function awardedElsewhere(r, model, recommended) {
  const others = new Set(lines(r).flatMap((line) => (line.awarded_parts || []).map((part) => part.supplier_code))
    .filter((code) => code !== recommended.code));
  if (!others.size) return "";
  const names = [...others].map((code) => model.columns.find((c) => c.code === code)?.name || code);
  const reason = lines(r).map((line) => line.award_reason).find(Boolean);
  return `<p class="cell-muted rfq-why-awarded">Awarded to ${esc(names.join(", "))}${reason ? ` · reason: ${esc(reason)}` : ""}</p>`;
}

function whyBlock(view, r, model) {
  const c = model.columns.find((entry) => entry.recommended);
  if (!c) {
    return `<section class="rfq-why-panel" aria-label="Why recommended"><div><h3>No single supplier recommended</h3>
      <p class="cell-muted">${esc(view.passWords(r.comparison))}</p></div></section>`;
  }
  const first = lines(r)[0];
  const reasons = lines(r).length === 1 && first.explanation?.reasons?.length ? first.explanation.reasons : [first.why];
  const points = reasons.filter(Boolean).map((reason) => view.quoteWords(reason, r));
  if (c.must.total && !c.must.failed.length) points.splice(3, 0, `All ${c.must.total} must-haves met`);
  const path = r.kind === "period" ? "A period award goes to the approver of its value band."
    : "Award goes on to the purchase order. A supplier that fails a must-have needs a written reason and the Purchase Manager's approval; any other choice needs a written reason.";
  return `<section class="rfq-why-panel" aria-label="Why recommended"><div><h3>Why recommended: ${esc(c.name)}</h3>
    <ul>${[...new Set(points)].slice(0, 4).map((point) => `<li>${esc(point)}</li>`).join("")}</ul>${awardedElsewhere(r, model, c)}</div>
    <p class="cell-muted rfq-why-path">${esc(path)}</p></section>`;
}

// ---- the tab

function cells(model, entry) {
  return model.columns.map((c) => entry.cell(c));
}

const classes = (c) => `${c.recommended ? "is-recommended" : ""}${c.ineligible ? " is-ineligible" : ""}`;

function comparison(r) {
  const view = this;
  const enter = r.comparison.can_quote ? '<button type="button" class="btn btn-sm" id="addQuoteBtn">Enter quote</button>' : "";
  if (!r.comparison.suppliers.length) {
    return UI.card({ title: "Quotes", actions: enter, body: UI.emptyState({ title: "No quotes received yet", compact: true }) });
  }
  const canAward = view.awardAvailable(r);
  const model = columnsOf(view, r);
  const span = model.columns.length + model.none.length + 1;
  const pad = (html) => html + model.none.map(() => "<td></td>").join("");
  const identical = (got, entry) => model.columns.length > 1 && !entry.keep && new Set(got.map((cell) => String(cell.key))).size === 1;
  const body = [];
  let group = "";
  for (const entry of defaultRows(view, r, model)) {
    if (entry.group !== group) {
      group = entry.group;
      body.push(`<tr class="rfq-section"><th colspan="${span}" scope="colgroup">${esc(group)}</th></tr>`);
    }
    const got = cells(model, entry);
    body.push(`<tr${identical(got, entry) ? " data-identical" : ""} data-group="${esc(group)}"><th scope="row" title="${esc(entry.hint || "")}">${entry.label}</th>${
      pad(got.map((cell, i) => `<td class="${classes(model.columns[i])}">${cell.html}</td>`).join(""))}</tr>`);
    if (entry.label === "Rank") {
      body.push(`<tr class="rfq-decision" data-decision><th scope="row"><span class="sr-only">Award</span></th>${
        pad(model.columns.map((c) => `<td class="${classes(c)}">${decisionCell(view, r, c, canAward)}</td>`).join(""))}</tr>`);
    }
  }
  const more = moreRows(view, r, model).map((entry) => {
    if (entry.span) return `<tr data-more hidden><th scope="row">${entry.label}</th><td colspan="${span - 1}">${entry.span}</td></tr>`;
    const got = cells(model, entry);
    return `<tr data-more${identical(got, entry) ? " data-identical" : ""} hidden><th scope="row">${entry.label}</th>${
      pad(got.map((cell, i) => `<td class="${classes(model.columns[i])}">${cell.html}</td>`).join(""))}</tr>`;
  });
  const rule = model.weighted ? "Ranked by <strong>weighted score</strong>"
    : `Ranked by <strong>lowest total cost</strong>${claimed(r) ? ' <span class="cell-muted">(GST not counted: input credit claimed)</span>' : ""}`;
  const waiting = model.none.length
    ? `<span class="rfq-waiting-note">${model.none.length} of ${r.suppliers.length} not quoted · ${esc(model.none.map((c) => c.name).join(", "))}</span>${
      r.can_remind && r.comparison.waiting_for?.length ? '<button type="button" class="btn btn-sm" data-remind>Remind</button>' : ""}` : "";
  return `<div class="rfq-matrix-tools"><span>${rule}</span><span class="rfq-tools-gap"></span>${waiting}${enter}
      <label class="u-row"><input type="checkbox" data-hide-identical checked> Hide identical rows <span class="cell-muted" data-identical-count></span></label></div>
    <div class="rfq-matrix-scroll" tabindex="0" role="region" aria-label="Quote comparison" data-rfq-comparison>
    <table class="rfq-matrix" aria-label="Quote comparison · ${esc(r.id)}"><thead><tr><th scope="col" class="rfq-attr"><span class="sr-only">Attribute</span></th>${
      model.columns.map((c) => heading(view, c)).join("")}${model.none.map((c) => headingNone(r, c)).join("")}</tr></thead>
    <tbody>${body.join("")}</tbody>
    <tbody class="rfq-more"><tr class="rfq-section"><th colspan="${span}" scope="colgroup">
      <button type="button" class="rfq-more-toggle" data-more-toggle aria-expanded="false">▸ More details · unit prices, freight, GST, validity, deviations</button></th></tr>
    ${more.join("")}</tbody></table></div>
    <p class="field-error" role="status" data-award-note></p>${whyBlock(view, r, model)}`;
}

// ---- behaviour

function applyHideIdentical(host) {
  const hide = host.querySelector("[data-hide-identical]")?.checked;
  const open = host.querySelector("[data-more-toggle]")?.getAttribute("aria-expanded") === "true";
  let hidden = 0;
  host.querySelectorAll("table.rfq-matrix tr[data-more]").forEach((row) => {
    const same = row.hasAttribute("data-identical");
    row.hidden = !open || (Boolean(hide) && same);
    if (open && hide && same) hidden += 1;
  });
  host.querySelectorAll("table.rfq-matrix tr[data-group]").forEach((row) => {
    const same = row.hasAttribute("data-identical");
    row.hidden = Boolean(hide) && same;
    if (row.hidden) hidden += 1;
  });
  host.querySelectorAll("table.rfq-matrix tbody:not(.rfq-more) tr.rfq-section").forEach((section) => {
    const own = [...host.querySelectorAll(`tr[data-group="${CSS.escape(section.textContent.trim())}"]`)];
    section.hidden = own.length > 0 && own.every((row) => row.hidden);
  });
  const note = host.querySelector("[data-identical-count]");
  if (note) note.textContent = hidden ? `(${hidden} hidden)` : "";
}

function infoDialog(c) {
  const checks = new Map();
  for (const { line, offer } of c.entries) {
    const list = offer.checks?.length ? offer.checks : (offer.flags || []).map((detail) => ({ name: "Must-have", pass: false, detail }));
    for (const check of list) {
      const known = checks.get(check.name);
      if (!known || (known.pass && !check.pass)) checks.set(check.name, { ...check, line: c.entries.length > 1 ? line.name : "" });
    }
  }
  const dialog = document.createElement("dialog");
  dialog.className = "suite-confirm rfq-info-dialog";
  dialog.setAttribute("aria-label", `Must-have checks for ${c.name}`);
  dialog.innerHTML = `<div class="suite-confirm-body"><h2>Must-have checks</h2><p>${esc(c.name)}</p>
    <ul class="rfq-checks">${[...checks.values()].map((check) => `<li class="${check.pass ? "is-pass" : "is-fail"}">
      <span aria-hidden="true">${check.pass ? "✓" : "✗"}</span> <strong>${esc(check.name)}</strong>
      <small>${esc(UI.displayText(check.detail))}${check.line && !check.pass ? ` · ${esc(check.line)}` : ""}</small></li>`).join("")}</ul>
    <div class="btn-row suite-confirm-actions"><button type="button" class="btn btn-primary" autofocus>Close</button></div></div>`;
  dialog.querySelector("button").onclick = () => dialog.close();
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
}

/** Asks for the award: what it is, a written reason when one is needed, and (period RFQs) regret notes. */
function askAward({ title, facts, warnings, reasonNeeded, confirmLabel, regret }) {
  return new Promise((resolve) => {
    const opener = document.activeElement;
    const dialog = document.createElement("dialog");
    dialog.className = "suite-confirm rfq-award-dialog";
    dialog.setAttribute("aria-label", title);
    dialog.innerHTML = `<div class="suite-confirm-body"><h2>${esc(title)}</h2>
      ${facts ? `<p>${esc(facts)}</p>` : ""}
      ${warnings.length ? `<ul class="rfq-warnings">${warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>` : ""}
      ${reasonNeeded ? '<label class="field">Reason (required)<textarea rows="3" data-award-reason required></textarea></label>' : ""}
      ${regret ? '<label class="u-row"><input type="checkbox" data-award-regret checked> Send regret notes</label>' : ""}
      <p class="field-error" role="alert" data-award-error></p>
      <div class="btn-row suite-confirm-actions"><button type="button" class="btn" data-cancel>Cancel</button>
        <button type="button" class="btn btn-primary" data-confirm>${esc(confirmLabel)}</button></div></div>`;
    const finish = (value) => {
      if (dialog.open) dialog.close();
      dialog.remove();
      if (opener?.isConnected) opener.focus({ preventScroll: true });
      resolve(value);
    };
    dialog.querySelector("[data-cancel]").onclick = () => finish(null);
    dialog.addEventListener("cancel", (event) => { event.preventDefault(); finish(null); });
    dialog.querySelector("[data-confirm]").onclick = () => {
      const reason = dialog.querySelector("[data-award-reason]")?.value.trim() || "";
      if (reasonNeeded && !reason) {
        dialog.querySelector("[data-award-error]").textContent = "Enter the reason for this award.";
        dialog.querySelector("[data-award-reason]").focus();
        return;
      }
      finish({ reason, regret: dialog.querySelector("[data-award-regret]")?.checked });
    };
    document.body.append(dialog);
    dialog.showModal();
    (dialog.querySelector("[data-award-reason]") || dialog.querySelector("[data-confirm]")).focus();
  });
}

function awardWarnings(view, r, c, open) {
  const warnings = [];
  if (!c.compliant) {
    warnings.push(`${c.name} does not meet: ${c.must.failed.join(", ")}. Awarding it needs the Purchase Manager's approval, with your written reason.`);
  } else if (open.some(({ line, offer }) => view.offerChoice(line, offer).reason)) {
    warnings.push("This is not the recommended, lowest-cost qualifying offer.");
  }
  if (open.some(({ offer }) => offer.flags?.some((flag) => flag.startsWith("delivers ")))) warnings.push("It delivers after the need-by date.");
  const few = open.find(({ line }) => line.qualifying < r.comparison.min_quotes);
  if (few) warnings.push(`Only ${plural(few.line.qualifying, "quote")} qualify and ${r.comparison.min_quotes} are wanted. A Manager may need to approve.`);
  if (open.length < lines(r).filter((line) => !line.awarded).length) warnings.push("It did not quote every item: the others stay open.");
  return warnings;
}

function wireMatrix(view, host, r) {
  const toggle = host.querySelector("[data-hide-identical]");
  const area = host.querySelector("[data-rfq-comparison]");
  if (!toggle || !area) return;
  const model = columnsOf(view, r);
  toggle.addEventListener("change", () => applyHideIdentical(host));
  host.querySelector("[data-more-toggle]")?.addEventListener("click", ({ currentTarget: button }) => {
    const open = button.getAttribute("aria-expanded") !== "true";
    button.setAttribute("aria-expanded", String(open));
    button.textContent = `${open ? "▾" : "▸"} More details · unit prices, freight, GST, validity, deviations`;
    applyHideIdentical(host);
  });
  applyHideIdentical(host);
  const note = host.querySelector("[data-award-note]");
  area.addEventListener("click", async (event) => {
    const info = event.target.closest("[data-musthave]");
    if (info) {
      const c = model.columns.find((entry) => entry.code === info.dataset.musthave);
      if (c) infoDialog(c);
      return;
    }
    const award = event.target.closest("[data-award-supplier], [data-award-split]");
    if (!award || award.disabled) return;
    let payload, facts, warnings = [], reasonNeeded = false, who;
    if (award.dataset.awardSplit != null) {
      const lineNo = award.dataset.awardSplit;
      const line = lines(r).find((entry) => String(entry.rfq_line_no) === lineNo);
      const parts = JSON.parse(award.dataset.parts);
      payload = { splits: { [lineNo]: parts } };
      who = `the recommended split for ${line.name}`;
      facts = parts.map(([code, qty]) => `${view.supplierName(r, code)} ${UI.quantity(qty, line.uom)}`).join(" + ");
    } else {
      const c = model.columns.find((entry) => entry.code === award.dataset.awardSupplier);
      const open = c.entries.filter(({ line }) => !line.awarded);
      warnings = awardWarnings(view, r, c, open);
      reasonNeeded = !c.compliant || warnings.length > 0;
      payload = { choices: Object.fromEntries(open.map(({ line, offer }) => [line.rfq_line_no, offer.supplier_code])) };
      who = c.name;
      facts = `${money(c.quote.total_before_gst)} before GST · ${plural(open.length, "item")}`;
    }
    const verb = r.kind === "period" ? "Propose award" : "Award";
    const answer = await askAward({ title: `${verb}: ${who}?`, facts, warnings, reasonNeeded, confirmLabel: verb, regret: r.kind === "period" });
    if (!answer || !award.isConnected) return;
    await saveAward(view, host, r, award, note, { ...payload, reason: answer.reason,
      ...(r.kind === "period" ? { regret_notes: answer.regret !== false } : {}) });
  });
}

export function install(view) {
  view.comparisonLines = comparison;
  view.awardBar = function (r) {
    return this.roundPending(r) ? UI.recordEmpty("Award opens when all counter-offers have a reply or the round expires.") : "";
  };
  const wire = view.wireAward;
  view.wireAward = function (host, rfq) {
    wire.call(this, host, rfq);
    wireMatrix(this, host, rfq);
  };
}
