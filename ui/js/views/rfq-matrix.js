/** The quote comparison of an RFQ: one table for the whole RFQ, a column per supplier, the award in its last row. */
import { splitPlan, wirePicks } from "./rfq-award.js";

const esc = (value) => escapeHtml(value ?? "");
const money = (value) => value == null || value === "" ? "—" : UI.money(value, true);
const day = (value) => value ? UI.date(value, { short: true }) : "—";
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
const flat = (value) => /^0(?:\.0+)?$/.test(String(value ?? "0"));
const DETAILS = "charges, deviations, price against last time, risks";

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
    for (const check of checks) {
      const known = names.get(check.name);
      if (!known || (known.pass && !check.pass)) names.set(check.name, { name: check.name, pass: check.pass, detail: check.detail });
    }
  }
  const all = [...names.values()];
  const failed = all.filter((check) => !check.pass);
  return { all, total: all.length, met: all.length - failed.length, failed: failed.map((check) => check.name), failures: failed };
}

function columnsOf(view, r) {
  const comparison = r.comparison;
  const weighted = comparison.method ? comparison.method === "weighted" : view.rankingRule(comparison).weighted;
  const quotes = new Map(comparison.suppliers.map((quote) => [quote.code, quote]));
  const first = lines(r)[0];
  const recommended = comparison.recommended_supplier
    ?? (first?.recommended && lines(r).every((line) => line.recommended === first.recommended) ? first.recommended : null);
  const columns = [...quotes.values()].map((quote) => {
    const entries = supplierOffers(r, quote.code);
    const compliant = entries.length > 0 && entries.every(({ offer }) => offer.compliant);
    const counts = entries.every(({ offer }) => offer.counts !== false);
    const score = quote.score_table?.score != null ? Number(quote.score_table.score) : null;
    return { code: quote.code, name: quote.name, quote, entries, must: mustHaves(entries), compliant, eligible: compliant && counts,
      score, recommended: quote.code === recommended, ineligible: !compliant };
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

function bestOf(columns, pick, direction = "lowest") {
  const values = columns.filter((c) => c.eligible && pick(c) != null).map((c) => [pick(c), c]);
  if (values.length < 2) return null;
  const better = direction === "lowest" ? (a, b) => a < b : (a, b) => a > b;
  const best = values.reduce((top, entry) => better(entry[0], top[0]) ? entry : top)[0];
  const winners = values.filter(([value]) => value === best);
  return winners.length === 1 ? winners[0][1] : null;
}

function totalGap(view, c, best) {
  if (!best) return "";
  if (c === best) return '<small class="rfq-delta rfq-good">lowest</small>';
  const delta = paise(c.quote.total_compared) - paise(best.quote.total_compared);
  const size = delta < 0n ? -delta : delta;
  const share = pct(Number(delta), Number(paise(best.quote.total_compared)));
  return `<small class="rfq-delta">${delta < 0n ? "−" : "+"}${UI.money(view.comparisonCost(size), true)}${share ? ` (${share})` : ""}</small>`;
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
const num2 = (value) => (Number(value) || 0).toFixed(2);

/** A basis line under the validity date, only when some supplier quoted a price linked to a metal. */
function basisWords(quote, anyLinked) {
  if (!anyLinked) return "";
  if (quote.price_basis !== "linked") return '<small>Firm price</small>';
  const rate = quote.price_base_rate != null ? ` · base ${UI.money(quote.price_base_rate, true)}${quote.price_base_uom ? `/${esc(quote.price_base_uom)}` : ""}` : "";
  return `<small class="rfq-warn">Linked to ${esc(quote.price_metal)}${rate}</small>`;
}

/** The hover on a supplier's score: its delivery record, how much of the mark is only the starting value, and the marks. */
function historyTip(c) {
  const q = c.quote, h = q.history || {};
  const n = Number(q.history_receipts ?? h.deliveries ?? 0);
  const marks = q.score_table?.marks;
  return [
    n && h.on_time_pct != null ? `On-time ${formatQty(h.on_time_pct)}% over ${plural(n, "delivery", "deliveries")}` : "No delivery history yet",
    n && h.rejection_pct != null ? `Rejections ${formatQty(h.rejection_pct)}%` : "",
    q.new_supplier ? "New supplier: part of the mark is the starting value" : "",
    marks ? `Marks: price ${marks.price} · delivery ${marks.delivery} · quality ${marks.quality} · terms ${marks.payment_terms}` : "",
  ].filter(Boolean).join("\n");
}

/** One marker against our terms: Meets, or Deviation with what differs (a failed must-have, a part quantity, the supplier's own deviations). */
function meetsCell(c) {
  const issues = [
    ...c.must.failures.map((check) => `${check.name}: ${UI.displayText(check.detail)}`),
    ...c.entries.filter(({ offer }) => offer.qty_offered != null)
      .map(({ line, offer }) => `Offers ${formatQty(offer.qty_offered)} of ${formatQty(line.qty)} ${UI.unit(line.uom)} of ${line.name}`),
    ...((c.quote.deviations || "").trim() ? [(c.quote.deviations || "").trim()] : []),
  ];
  if (!issues.length) {
    const names = c.must.all.map((check) => check.name).join(", ");
    return { key: "meets", html: `<span class="rfq-good" title="${esc(c.must.total ? `All ${c.must.total} checks met: ${names}` : "No checks recorded")}">✓ Meets</span>` };
  }
  return { key: issues.join("|"), html: `<span class="rfq-warn" title="${esc(issues.join("\n"))}">⚠ Deviation</span><small class="rfq-clip">${esc(issues[0])}</small>` };
}

/** The pick buttons of one supplier's price for one item: the split the server recommends, the whole item, or what was awarded. */
function pickButtons(view, line, c, offer, canPick) {
  const unit = UI.unit(line.uom);
  const here = (line.awarded_parts || []).find((part) => part.supplier_code === c.code);
  if (here) return `<span class="rfq-decided">Awarded${line.awarded_parts.length > 1 ? ` ${esc(formatQty(here.qty))} ${esc(unit)}` : ""}</span>`;
  if (!canPick || line.awarded) return "";
  const plan = splitPlan(line);
  const part = plan?.find(([code]) => code === c.code);
  const button = (kind, label, extra = "") => `<button type="button" class="rfq-pick" data-pick data-pick-kind="${kind}" data-line="${esc(line.rfq_line_no)}"
    data-supplier="${esc(c.code)}" data-label="${esc(label)}" aria-pressed="false"${extra}>${esc(label)}</button>`;
  const whole = view.offerChoice(line, offer).eligible;
  return (part ? button("split", `Award ${formatQty(part[1])} ${unit}`, ` data-parts="${esc(JSON.stringify(plan))}"`) : "")
    + (whole ? button("single", part ? `Award all ${formatQty(line.qty)} ${unit}` : "Award") : "");
}

function itemRows(view, r, model, canPick) {
  return lines(r).map((line) => {
    const offerOf = (c) => c.entries.find((entry) => entry.line === line)?.offer;
    const best = bestOf(model.columns, (c) => (offerOf(c) && offerOf(c).qty_offered == null ? Number(offerOf(c).net_price) : null));
    const last = line.offers.find((offer) => offer.last_price != null)?.last_price;
    const unit = UI.unit(line.uom);
    const label = `${esc(line.name)}<small>${esc(UI.quantity(line.qty, line.uom))}${line.need_by ? ` · by ${day(line.need_by)}` : ""}${
      last != null ? ` · last paid ${UI.money(last, true)}` : ""}</small>`;
    return { group: "Items", label, keep: true, cell: (c) => {
      const offer = offerOf(c);
      if (!offer) return { key: "—", html: '<span class="rfq-muted">No quote</span>' };
      const part = offer.qty_offered != null ? `<span class="rfq-warn">${esc(formatQty(offer.qty_offered))} of ${esc(formatQty(line.qty))} ${esc(unit)}</span>` : "";
      const discount = Number(offer.discount_pct) ? `${esc(formatQty(offer.discount_pct))}% discount` : "";
      const sub = [part, money(offer.value), discount].filter(Boolean).join(" · ");
      const fact = (line.explanation?.offers || []).find((f) => f.quote === offer.quote_no);
      const timing = view.offerTiming(r, line, offer, fact);
      const when = timing.date ? `<small${timing.offset > 0 ? ' class="rfq-risk"' : ""}>Delivers ${day(timing.date)}${timing.offset > 0 ? ` · ${esc(timing.text)}` : ""}</small>` : "";
      return { key: offer.net_price, best: best === c, html: `<span class="rfq-unit">${tick(best === c, `${UI.money(offer.net_price, true)}${unit ? `/${esc(unit)}` : ""}`)}</span>
        <small>${sub}</small>${when}${pickButtons(view, line, c, offer, canPick)}` };
    } };
  });
}

function defaultRows(view, r, model, canPick) {
  const { columns, weighted } = model;
  const comparison = r.comparison;
  const at = (c) => columns.indexOf(c);
  const due = dueOf(r);
  const cheapest = bestOf(columns, (c) => paise(c.quote.total_compared));
  const delivered = new Map(columns.map((c) => [c, deliveryOf(view, r, c)]));
  const earliest = bestOf(columns.filter((c) => delivered.get(c)?.date), (c) => Date.parse(delivered.get(c).date));
  const longest = bestOf(columns, (c) => c.quote.payment_days, "highest");
  const worthBest = bestOf(columns, (c) => c.quote.terms_worth == null ? null : Number(c.quote.terms_worth), "highest");
  const estimates = new Map((r.lines || []).map((line) => [line.line_no, line.estimate]));
  const estimateTotal = [...estimates.values()].filter((v) => v != null).reduce((sum, v) => sum + Number(v), 0);
  const estimate = columns.map((c) => against(c.entries, (line, o) => Number(o.value), (line) => estimates.get(line.rfq_line_no)));
  const anyLinked = columns.some((c) => c.quote.price_basis === "linked");
  const stated = columns.filter((c) => c.quote.terms_worth != null);
  const lowestShare = (values, c) => {
    const num = (v) => v === "Same" ? 0 : Number(v.replace("−", "-"));
    const nums = values.filter(Boolean).map(num);
    return c.eligible && values[at(c)] && nums.length > 1 && num(values[at(c)]) === Math.min(...nums);
  };
  const row = (group, label, cell, extra = {}) => ({ group, label, cell, ...extra });
  const charge = (amount, included, word) => (included ? `${word} included` : Number(amount) > 0 ? `${word} ${money(amount)}` : "");
  const rows = [...itemRows(view, r, model, canPick)];
  rows.push(row("Cost", "Subtotal<small>goods, before GST</small>", (c) => ({ key: c.quote.goods_value, html: money(c.quote.goods_value) })));
  rows.push(row("Cost", "Freight and packing", (c) => {
    const q = c.quote;
    const parts = [charge(q.freight, q.freight_included, "Freight"), charge(q.packing_forwarding, false, "Packing")].filter(Boolean);
    return { key: parts.join("|") || "—", html: parts.length ? parts.join("<br>") : '<span class="rfq-muted">not stated</span>' };
  }));
  rows.push(row("Cost", `GST<small>${claimed(r) ? "not counted: the credit is claimed back" : "added to the total"}</small>`, (c) => ({ key: c.quote.total_gst,
    html: claimed(r) ? `<span class="rfq-muted">${money(c.quote.total_gst)}</span>` : `+${money(c.quote.total_gst)}` })));
  rows.push(row("Cost", "Total landed cost<small>delivered</small>", (c) => ({ key: c.quote.total_compared,
    html: tick(cheapest === c, `<strong class="rfq-total">${money(c.quote.total_compared)}</strong>`) + totalGap(view, c, cheapest)
      + (c.quote.lines_quoted < lines(r).length ? `<small class="rfq-risk">Quoted ${c.quote.lines_quoted} of ${lines(r).length} items</small>` : "") }),
  { keep: true, total: true, hint: comparison.basis ? `Compared on ${comparison.basis}.` : "" }));
  if (estimate.some(Boolean)) {
    rows.push(row("Cost", `vs estimate<small>estimate ${money(String(estimateTotal))}</small>`, (c) => ({ key: estimate[at(c)] ?? "—",
      html: estimate[at(c)] == null ? "—" : tick(lowestShare(estimate, c), estimate[at(c)] === "Same" ? "Same as estimate"
        : `<span${estimate[at(c)].startsWith("+") ? ' class="rfq-warn"' : ""}>${estimate[at(c)]}</span>`) })));
  }
  if (stated.length > 1 && comparison.shortest_credit_days != null) {
    rows.push(row("Cost", `Terms worth<small>vs ${esc(`Net ${comparison.shortest_credit_days}`)} · ${esc(comparison.cost_of_money_pct)}% a year</small>`, (c) => {
      const worth = c.quote.terms_worth;
      if (worth == null) return { key: "—", html: "—" };
      const html = Number(worth) > 0 ? `+${money(worth)}` : money(worth);
      return { key: worth, html: tick(worthBest === c && Number(worth) > 0, html) };
    }, { hint: "What the longer credit is worth against the shortest credit offered, at the company's cost of money. It is not part of the total cost." }));
  }
  rows.push(row("Terms", `Delivery<small>${due ? `needed by ${day(due)}` : "no due date"}</small>`, (c) => {
    const t = delivered.get(c);
    if (!t) return { key: "—", html: "—" };
    return { key: `${t.date}|${t.text}`, html: tick(earliest === c, t.date ? day(t.date) : "—")
      + `<small${t.offset > 0 ? ' class="rfq-risk"' : ""}>${esc(t.text || "")}</small>` };
  }));
  rows.push(row("Terms", "Payment terms", (c) => {
    const net = c.quote.payment_days;
    return { key: net ?? "—", html: net == null ? "—" : tick(longest === c && net > 0, esc(net ? `Net ${net} days` : "Pay on delivery")) };
  }));
  rows.push(row("Terms", "Quote valid until", (c) => {
    const until = c.quote.valid_until;
    const date = until ? `<span${due && until < due ? ' class="rfq-warn"' : ""}>${day(until)}</span>` : "—";
    return { key: `${until || "—"}|${c.quote.price_basis}|${c.quote.price_metal}`, html: date + basisWords(c.quote, anyLinked) };
  }));
  rows.push(row("Terms", "Warranty", (c) => {
    const months = c.quote.warranty_months;
    return { key: months ?? "—", html: months == null ? '<span class="rfq-muted">not stated</span>' : esc(plural(months, "month")) };
  }));
  const supplierTip = (c) => esc(historyTip(c));
  if (weighted) {
    rows.push(row("Supplier", "Supplier score<small>of 100</small>", (c) => c.score == null
      ? { key: "—", html: `—<small>Not ranked</small>` }
      : { key: c.score, html: `${tick(c.rank === 1 && c.eligible, `<strong class="rfq-total" title="${supplierTip(c)}">${esc(formatQty(c.score.toFixed(1)))}</strong>`)}<small>Rank ${c.rank ?? "—"}</small>` },
    { keep: true }));
  } else {
    rows.push(row("Supplier", "Rank", (c) => ({ key: c.rank ?? "—", html: c.rank ? `<strong class="rfq-total" title="${supplierTip(c)}">${c.rank}</strong>` : "—<small>Not ranked</small>" }), { keep: true }));
  }
  rows.push(row("Supplier", "Meets what we asked", meetsCell, { keep: true }));
  return rows;
}

/** The long tail, under More details: charges most quotes do not have, the supplier's own words, the price against last time. */
function moreRows(view, r, model) {
  const { columns } = model;
  const row = (group, label, cell, extra = {}) => ({ group, label, cell, ...extra });
  const rows = [];
  rows.push(row("Landed cost", "Freight paid by", (c) => {
    const who = c.quote.freight_included ? "Supplier" : c.quote.freight_included === false || Number(c.quote.freight) > 0 ? "Us (to pay)" : "—";
    return { key: who, html: who };
  }));
  rows.push(row("Landed cost", "Insurance", (c) => (Number(c.quote.insurance) > 0 ? { key: c.quote.insurance, html: `+${money(c.quote.insurance)}` } : { key: "—", html: "—" })));
  rows.push(row("Landed cost", "One-off charges", (c) => {
    const q = c.quote;
    if (!(Number(q.one_off_charge) > 0)) return { key: "—", html: "—" };
    const unit = UI.unit(q.one_off_uom);
    const per = q.one_off_per_unit ? `${UI.money(q.one_off_per_unit, true)} ${unit === "pcs" ? "each" : `per ${esc(unit)}`} over ${esc(UI.quantity(q.one_off_qty, q.one_off_uom))}` : "";
    const what = [q.one_off_label && esc(q.one_off_label), per].filter(Boolean).join(" · ");
    return { key: `${q.one_off_charge}|${what}`, html: `+${money(q.one_off_charge)}${what ? `<small>${what}</small>` : ""}` };
  }));
  const last = columns.map((c) => against(c.entries, (line, o) => Number(o.net_price) * Number(line.qty),
    (line, o) => o.last_price == null ? null : Number(o.last_price) * Number(line.qty)));
  if (last.some(Boolean)) {
    rows.push(row("Other", "vs last price paid", (c) => ({ key: last[columns.indexOf(c)] ?? "—",
      html: last[columns.indexOf(c)] == null ? "—" : last[columns.indexOf(c)] === "Same" ? "Same as last price" : last[columns.indexOf(c)] })));
  }
  rows.push(row("Other", "Risks", (c) => {
    const risks = c.quote.risks || [];
    if (!risks.length) return { key: "None", html: "None" };
    return { key: risks.join("|"), html: `<span class="rfq-warn">${risks.length}</span><small title="${esc(risks.join("; "))}">${esc(risks.join(" · "))}</small>` };
  }));
  return rows;
}

// ---- headers and the decision row

const SOURCES = { portal: "Portal", entered: "Entered by buyer", email: "Email, checked by buyer" };

function awardedCodes(r) {
  return new Set(lines(r).flatMap((line) => (line.awarded_parts || []).map((part) => part.supplier_code)));
}

/** The link that opens the supplier's mail about this RFQ in the drawer. */
const messagesLink = (r, c) => (Auth.can("rfq.send") && r.sent_at
  ? `<a href="#" class="rfq-col-msg" data-rfq-messages="${esc(c.code)}">Messages</a>` : "");

function heading(view, r, c, awarded) {
  const state = awarded.has(c.code) ? UI.statusChip("Awarded", "sent")
    : c.recommended ? UI.statusChip("Recommended", "approved") : c.ineligible ? UI.statusChip("Must-have failed", "rejected") : "";
  const chips = [state, c.rank ? `<span class="rfq-tag">Rank ${c.rank}</span>` : "",
    c.quote.new_supplier ? '<span class="rfq-tag">New supplier</span>' : "", c.quote.msme ? '<span class="rfq-tag" title="Small supplier (MSME)">MSME</span>' : ""].join("");
  const quote = c.quote.quote_no ? `<button type="button" class="rfq-col-link" data-preview-quote="${esc(c.quote.quote_no)}"
    aria-label="Preview quotation · ${esc(c.name)}">View quote</button>` : "";
  const links = [esc(SOURCES[c.quote.channel] || ""), quote, messagesLink(r, c)].filter(Boolean).join('<span aria-hidden="true">·</span>');
  return `<th scope="col" class="rfq-col${c.recommended ? " is-recommended" : ""}${c.ineligible ? " is-ineligible" : ""}" data-supplier="${esc(c.code)}">
    <div class="rfq-col-name" title="${esc(c.name)}">${esc(c.name)}</div>
    ${chips ? `<div class="rfq-col-state">${chips}</div>` : ""}
    <div class="rfq-col-links">${links}</div></th>`;
}

function headingNone(r, c) {
  const enter = !c.declined && r.comparison.can_quote && c.supplier?.invited_at
    ? `<button type="button" class="btn btn-sm" data-record-quote="${esc(c.code)}">Enter quote</button>` : "";
  const reply = (r.drafts || []).some((d) => d.supplier_code === c.code && ["pending", "needs_person"].includes(d.status));
  const chip = c.declined ? UI.statusChip("Declined", "rejected") : reply ? UI.statusChip("Email reply to check", "waiting") : UI.statusChip("No quote yet", "draft");
  return `<th scope="col" class="rfq-col is-none" data-supplier="${esc(c.code)}">
    <div class="rfq-col-name" title="${esc(c.name)}">${esc(c.name)}</div>
    <div class="rfq-col-state">${chip}</div>
    <div class="rfq-col-links">${enter}${messagesLink(r, c)}</div></th>`;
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
    return offer.qty_offered != null ? "Offers only part of the quantity: pick its part in the item row"
      : offer.counts === false ? offer.why_not || "This supplier cannot be awarded yet"
        : offer.flags?.some((flag) => flag.startsWith("expired")) ? "The quote has expired: ask for a renewed price"
          : "This offer cannot be awarded on its own";
  }
  return "";
}

/** The last row: award every open item to one supplier in one step (the recommended one is marked, not coloured: the one primary button is at the top). */
function decisionCell(view, r, c, canAward) {
  const done = awardedCodes(r).has(c.code)
    ? '<div class="rfq-decided" data-award-po><span class="rfq-muted">Order being made</span></div>' : "";
  if (r.status === "award_proposed" || r.award_waiting) return proposedCodes(r).has(c.code) ? '<span class="rfq-decided">Proposed</span>' : done;
  if (!canAward || !c.entries.some(({ line }) => !line.awarded)) return done;
  const why = blocked(view, c);
  return `<button type="button" class="btn btn-sm rfq-award${c.ineligible ? " is-dimmed" : ""}" data-award-supplier="${esc(c.code)}"${
    c.recommended ? " data-recommended" : ""}${why ? ` disabled title="${esc(why)}"` : ""}>${r.kind === "period" ? "Propose" : "Award"} all to this supplier</button>${
    c.ineligible && !why ? '<small class="rfq-award-note">Needs approval</small>' : ""}${why ? `<small class="rfq-award-note">${esc(why)}</small>` : ""}`;
}

// ---- the award after a choice against the recommendation: one line under the title

const reasonLabel = (r, line) => {
  const found = r.comparison.award_reasons?.find((reason) => reason.code === line.award_reason_code);
  return found && line.award_reason ? line.award_reason : (found?.label || line.award_reason || "");
};

/** "Awarded to X instead of recommended Y · reason · by Name, 4 Dec", or "" when the award followed the recommendation. */
export function awardedInstead(view, r) {
  const comparison = r.comparison;
  const awarded = lines(r).filter((line) => line.awarded_parts?.length && line.award_overridden);
  if (!awarded.length) return "";
  const names = (codes) => [...new Set(codes)].map((code) => esc(view.supplierName(r, code))).join(", ");
  const to = names(awarded.flatMap((line) => line.awarded_parts.map((part) => part.supplier_code)));
  const model = comparison.recommended_supplier ?? lines(r).find((line) => line.recommended)?.recommended;
  const instead = model ? ` instead of recommended <strong>${esc(view.supplierName(r, model))}</strong>` : "";
  const reason = awarded.map((line) => reasonLabel(r, line)).find(Boolean);
  const by = [r.awarded_by, r.awarded_on ? UI.date(r.awarded_on, { short: true }) : ""].filter(Boolean).join(", ");
  return `<p class="rfq-override" data-award-override>Awarded to <strong>${to}</strong>${instead}${reason ? ` · ${esc(reason)}` : ""}${by ? ` · by ${esc(by)}` : ""}</p>`;
}

// ---- why recommended

function factorTable(r, model) {
  const comparison = r.comparison;
  const cols = model.columns.filter((c) => c.quote.score_table);
  if (!cols.length) return "";
  const neutral = comparison.neutral_mark ?? "0.7";
  const names = { price: "Price", delivery: "Delivery", quality: "Quality", payment_terms: "Terms" };
  const mark = (c, factor) => {
    const value = c.quote.score_table.marks[factor];
    const n = Number(c.quote.history_receipts ?? 0);
    if (["delivery", "quality"].includes(factor) && c.quote.new_supplier) {
      if (!n && Number(value) === Number(neutral)) return `<span class="rfq-muted">${esc(Number(value).toFixed(2))} assumed</span>`;
      return `${esc(value)}<small>${esc(plural(n, "delivery", "deliveries"))}</small>`;
    }
    return esc(value);
  };
  const head = cols.map((c) => `<th class="c" colspan="2" title="${esc(c.name)}">${esc(c.name)}</th>`).join("");
  const sub = cols.map(() => '<th class="r sub2 sepl">Mark</th><th class="r sub2">Points</th>').join("");
  const body = Object.keys(names).map((factor) => `<tr><td>${names[factor]}</td><td class="r">${esc(formatQty(comparison.weights[factor]))}</td>${
    cols.map((c) => `<td class="r sepl">${mark(c, factor)}</td><td class="r">${esc(c.quote.score_table.points[factor])}</td>`).join("")}</tr>`).join("");
  const total = `<tr class="tot"><td>Score</td><td class="r">${esc(formatQty(Object.values(comparison.weights).reduce((s, v) => s + Number(v), 0)))}</td>${
    cols.map((c) => `<td class="sepl"></td><td class="r">${esc(c.quote.score_table.score)}</td>`).join("")}</tr>`;
  const from = comparison.rule_from ? `, from ${UI.date(comparison.rule_from)}` : "";
  return `<div class="rfq-why-head"><b>Score</b><span class="rfq-muted">Rule version ${esc(comparison.rule_version)}${from}</span></div>
    <table class="rfq-factors"><thead><tr><th rowspan="2">Factor</th><th class="r" rowspan="2">Weight</th>${head}</tr><tr>${sub}</tr></thead>
    <tbody>${body}${total}</tbody></table>`;
}

/** The model's plainer wording of the reasons, only while the stored note is the open one (the engine's words stay beside it). */
function reasonWording(r) {
  const ranking = r.recommendations?.ranking;
  return ranking?.status === "proposed" && ranking.ai_note
    ? `<p class="rfq-muted" data-why-ai>${esc(ranking.ai_note)} <small>AI wording, checked against the figures</small></p>` : "";
}

/** The recommendations need more suppliers than the rule allows: the buyer chooses. */
function limitNote(r) {
  return r.comparison.supplier_limit_note ? `<p class="rfq-warn" data-supplier-limit>${esc(r.comparison.supplier_limit_note)}</p>` : "";
}

/**
 * The recommendation, above the table: who (the server's pick, or the split it recommends), its reason in one line, the
 * selection as it stands (filled in by rfq-award.js), and the full reasons and score under "Why".
 */
function banner(view, r, model, canAward) {
  const c = model.columns.find((entry) => entry.recommended);
  const comparison = r.comparison;
  const several = lines(r).length > 1;
  const open = lines(r).filter((line) => !line.awarded);
  if (!open.length) return "";
  const splits = open.filter((line) => line.split?.reason).map((line) => `${several ? `${line.name}: ` : ""}${line.split.reason}`);
  const reasons = [...new Set([...(comparison.why_recommended || []), ...splits])];
  const sharing = open.some((line) => splitPlan(line));
  const none = !c && !sharing;
  const lead = c ? (model.weighted && c.score != null ? `Best score ${formatQty(c.score.toFixed(1))} of 100` : "Lowest total cost") : "";
  const reason = none ? view.passWords(comparison) : [lead, ...reasons.slice(0, 2)].filter(Boolean).join(" · ");
  const title = canAward ? "<div class=\"rfq-reco-title\" data-rfq-plan></div>"
    : `<div class="rfq-reco-title"><strong>${none ? "No single supplier recommended" : "Recommended:"}</strong>${c ? ` ${esc(c.name)}` : sharing ? " a split between suppliers" : ""}</div>`;
  const rule = !model.weighted && comparison.rule_version
    ? `<p class="rfq-muted">Rule version ${esc(comparison.rule_version)}${comparison.rule_from ? `, from ${UI.date(comparison.rule_from)}` : ""}</p>` : "";
  const more = reasons.length || model.weighted || rule || reasonWording(r)
    ? `<details class="rfq-reco-more" data-why><summary>Why</summary><div class="rfq-why-body">
      ${reasons.length ? `<ul class="rfq-why-list">${reasons.map((point) => `<li>${esc(point)}</li>`).join("")}</ul>` : ""}${reasonWording(r)}${model.weighted ? factorTable(r, model) : rule}</div></details>` : "";
  return `<section class="rfq-reco${none ? " is-none" : ""}" aria-label="Recommendation">
    <i class="ti ${none ? "ti-info-circle" : "ti-circle-check"}" aria-hidden="true"></i>
    <div class="rfq-reco-main">${title}<p class="rfq-reco-why">${esc(reason)}</p></div>
    ${canAward ? '<div class="rfq-reco-pick"><span>Your selection</span><strong data-award-sum role="status"></strong></div>' : ""}
    ${more}</section>`;
}

// ---- the tab

function cells(model, entry) {
  return model.columns.map((c) => entry.cell(c));
}

const classes = (c) => `${c.recommended ? "is-recommended" : ""}${c.ineligible ? " is-ineligible" : ""}`;

/** An RFQ with no quote yet (a draft, or sent and waiting): what was asked for, and the way to enter or chase a quote. */
function noQuotes(view, r, enter) {
  const remind = r.can_remind && r.comparison.waiting_for?.length ? '<button type="button" class="btn btn-sm" data-remind>Remind</button>' : "";
  const rows = (r.lines || []).map((line) => ({ key: line.line_no, values: { qty: line.qty, need: line.need_by, estimate: line.estimate },
    cells: { item: esc(line.name), quantity: esc(UI.quantity(line.qty, line.uom)), need: line.need_by || "",
      estimate: line.estimate == null ? "—" : UI.listMoney(line.estimate),
      request: line.request_no ? UI.documentNumber(line.request_no, { href: `#/requisitions/${encodeURIComponent(line.request_no)}` }) : "—" } }));
  return `<div class="rfq-matrix-tools"><span>${r.status === "draft" ? "Quotes can come in once the request is sent" : "No quotes received yet"}</span>
      <span class="rfq-tools-gap"></span>${remind}${enter}</div>
    <section class="card"><div data-rfq-table>${UI.dataTable({ label: "Requested items", worklist: true, rows, empty: "No items recorded", columns: [
      { key: "item", label: "Item" }, { key: "quantity", label: "Qty", type: "qty" }, { key: "need", label: "Needed by", type: "date" },
      { key: "estimate", label: "Estimate", type: "money" }, { key: "request", label: "Request", type: "doc" }] })}</div></section>`;
}

function comparison(r) {
  const view = this;
  const enter = r.comparison.can_quote ? '<button type="button" class="btn btn-sm" id="addQuoteBtn">Enter quote</button>' : "";
  if (!r.comparison.suppliers.length) return noQuotes(view, r, enter);
  const canAward = view.awardAvailable(r);
  const model = columnsOf(view, r);
  const awarded = awardedCodes(r);
  const count = model.columns.length + model.none.length;
  const span = count + 1;
  const pad = (html) => html + model.none.map(() => "<td></td>").join("");
  const identical = (got, entry) => model.columns.length > 1 && !entry.keep && new Set(got.map((cell) => String(cell.key))).size === 1;
  const body = [];
  let group = "";
  for (const entry of defaultRows(view, r, model, canAward)) {
    if (entry.group !== group) {
      group = entry.group;
      body.push(`<tr class="rfq-section"><th colspan="${span}" scope="colgroup">${esc(group)}</th></tr>`);
    }
    const got = cells(model, entry);
    body.push(`<tr${identical(got, entry) ? " data-identical" : ""}${entry.total ? ' class="rfq-total-row"' : ""} data-group="${esc(group)}"><th scope="row" title="${esc(entry.hint || "")}">${entry.label}</th>${
      pad(got.map((cell, i) => `<td class="${classes(model.columns[i])}${cell.best ? ' is-best" title="Lowest unit price for this item' : ""}">${cell.html}</td>`).join(""))}</tr>`);
  }
  body.push(`<tr class="rfq-decision" data-decision><th scope="row"><span class="sr-only">Award</span></th>${
    pad(model.columns.map((c) => `<td class="${classes(c)}">${decisionCell(view, r, c, canAward)}</td>`).join(""))}</tr>`);
  const more = [];
  let moreGroup = "";
  for (const entry of moreRows(view, r, model)) {
    if (entry.group !== moreGroup) {
      moreGroup = entry.group;
      more.push(`<tr class="rfq-section" data-more hidden><th colspan="${span}" scope="colgroup">${esc(moreGroup)}</th></tr>`);
    }
    const got = cells(model, entry);
    more.push(`<tr data-more data-more-group="${esc(moreGroup)}"${identical(got, entry) ? " data-identical" : ""} hidden><th scope="row">${entry.label}</th>${
      pad(got.map((cell, i) => `<td class="${classes(model.columns[i])}">${cell.html}</td>`).join(""))}</tr>`);
  }
  const rule = model.weighted ? "Ranked by <strong>weighted score</strong>"
    : `Ranked by <strong>lowest total cost</strong>${claimed(r) ? ' <span class="cell-muted">(GST not counted: input credit claimed)</span>' : ""}`;
  const waiting = model.none.length
    ? `<span class="rfq-waiting-note">${model.none.length} of ${r.suppliers.length} not quoted: ${esc(model.none.map((c) => c.name).join(", "))}</span>${
      r.can_remind && r.comparison.waiting_for?.length ? '<button type="button" class="btn btn-sm" data-remind>Remind</button>' : ""}` : "";
  return `${banner(view, r, model, canAward)}${limitNote(r)}
    <div class="rfq-matrix-tools"><span>${rule}</span><span class="rfq-tools-gap"></span>${waiting}${enter}
      <label class="u-row rfq-switch"><input type="checkbox" data-hide-identical checked> Hide identical rows <span class="cell-muted" data-identical-count></span></label></div>
    <div class="rfq-matrix-scroll" tabindex="0" role="region" aria-label="Quote comparison" data-rfq-comparison>
    <table class="rfq-matrix" aria-label="Quote comparison · ${esc(r.id)}" style="min-width:${220 + count * 190}px"><colgroup><col class="rfq-attr-col">${"<col>".repeat(count)}</colgroup><thead><tr><th scope="col" class="rfq-attr"><span class="rfq-corner">${esc(plural(model.columns.length, "quote"))}${model.none.length ? ` · ${model.none.length} waiting` : ""}</span></th>${
      model.columns.map((c) => heading(view, r, c, awarded)).join("")}${model.none.map((c) => headingNone(r, c)).join("")}</tr></thead>
    <tbody>${body.join("")}</tbody>
    <tbody class="rfq-more"><tr class="rfq-section"><th colspan="${span}" scope="colgroup">
      <button type="button" class="rfq-more-toggle" data-more-toggle aria-expanded="false">▸ More details · ${DETAILS}</button></th></tr>
    ${more.join("")}</tbody></table></div>
    <p class="field-error" role="status" data-award-note></p>`;
}

// ---- behaviour

function applyHideIdentical(host) {
  const hide = Boolean(host.querySelector("[data-hide-identical]")?.checked);
  const open = host.querySelector("[data-more-toggle]")?.getAttribute("aria-expanded") === "true";
  let hidden = 0;
  host.querySelectorAll("table.rfq-matrix tr[data-more]:not(.rfq-section)").forEach((row) => {
    const same = row.hasAttribute("data-identical");
    row.hidden = !open || (hide && same);
    if (open && hide && same) hidden += 1;
  });
  host.querySelectorAll("table.rfq-matrix tr[data-more].rfq-section").forEach((section) => {
    const own = [...host.querySelectorAll(`tr[data-more-group="${CSS.escape(section.textContent.trim())}"]`)];
    section.hidden = !open || own.every((row) => row.hidden);
  });
  host.querySelectorAll("table.rfq-matrix tr[data-group]").forEach((row) => {
    const same = row.hasAttribute("data-identical");
    row.hidden = hide && same;
    if (row.hidden) hidden += 1;
  });
  host.querySelectorAll("table.rfq-matrix tbody:not(.rfq-more) tr.rfq-section").forEach((section) => {
    const own = [...host.querySelectorAll(`tr[data-group="${CSS.escape(section.textContent.trim())}"]`)];
    section.hidden = own.length > 0 && own.every((row) => row.hidden);
  });
  const note = host.querySelector("[data-identical-count]");
  if (note) note.textContent = hidden ? `(${hidden} hidden)` : "";
}

function wireMatrix(view, host, r) {
  const toggle = host.querySelector("[data-hide-identical]");
  const area = host.querySelector("[data-rfq-comparison]");
  if (!toggle || !area) return;
  toggle.addEventListener("change", () => applyHideIdentical(host));
  host.querySelector("[data-more-toggle]")?.addEventListener("click", ({ currentTarget: button }) => {
    const open = button.getAttribute("aria-expanded") !== "true";
    button.setAttribute("aria-expanded", String(open));
    button.textContent = `${open ? "▾" : "▸"} More details · ${DETAILS}`;
    applyHideIdentical(host);
  });
  applyHideIdentical(host);
  wirePicks(view, host, r, columnsOf(view, r));
}

export function install(view) {
  view.comparisonLines = comparison;
  view.awardBar = function (r) {
    return this.roundPending(r) ? UI.recordEmpty("Award opens when all counter-offers have a reply or the round expires.") : "";
  };
  const head = view.recordHead;
  view.recordHead = function (r) {
    return head.call(this, r) + awardedInstead(this, r);
  };
  const wire = view.wireAward;
  view.wireAward = function (host, rfq) {
    wire.call(this, host, rfq);
    wireMatrix(this, host, rfq);
  };
}
