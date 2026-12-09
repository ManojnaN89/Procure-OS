/** The quote comparison of an RFQ: one table for the whole RFQ, a column per supplier, the award in its last row. */
import { saveAward } from "./rfq-compare.js";

const esc = (value) => escapeHtml(value ?? "");
const money = (value) => value == null || value === "" ? "—" : UI.wholeMoney(value);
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
const DETAILS = "unit prices, landed cost, warranty, GST, deviations";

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
  return `<small class="rfq-delta">${delta < 0n ? "−" : "+"}${UI.wholeMoney(view.comparisonCost(size))}${share ? ` (${share})` : ""}</small>`;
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
  const rate = quote.price_base_rate != null ? ` · base ${UI.wholeMoney(quote.price_base_rate)}${quote.price_base_uom ? `/${esc(quote.price_base_uom)}` : ""}` : "";
  return `<small class="rfq-warn">Linked to ${esc(quote.price_metal)}${rate}</small>`;
}

/** The history cells of a new supplier never show the assumed mark as if it were measured. */
function historyCell(c, kind, weighted, neutral) {
  const quote = c.quote, h = quote.history || {};
  const n = Number(quote.history_receipts ?? h.deliveries ?? 0);
  const value = kind === "on_time" ? h.on_time_pct : h.rejection_pct;
  const mark = quote.score_table?.marks?.[kind === "on_time" ? "delivery" : "quality"];
  if (!n || value == null) {
    const assumed = weighted && c.eligible ? ` · ${esc(formatQty(neutral))} assumed` : "";
    return { key: "none", html: `<span class="rfq-muted">No history${assumed}</span>` };
  }
  const used = quote.new_supplier && weighted && mark ? `<small>${esc(mark)} used in score</small>` : "";
  return { key: `${value}|${n}`, value: Number(value), html: `${esc(formatQty(value))}%<small>${esc(plural(n, "delivery", "deliveries"))}</small>${used}` };
}

function defaultRows(view, r, model) {
  const { columns, weighted } = model;
  const comparison = r.comparison;
  const neutral = comparison.neutral_mark ?? "0.7";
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
  const rows = [row("Cost", "Total cost<small>delivered</small>", (c) => ({ key: c.quote.total_compared,
    html: tick(cheapest === c, `<strong class="rfq-total">${money(c.quote.total_compared)}</strong>`) + totalGap(view, c, cheapest)
      + (c.quote.lines_quoted < lines(r).length ? `<small class="rfq-risk">Quoted ${c.quote.lines_quoted} of ${lines(r).length} items</small>` : "") }),
  { keep: true, hint: comparison.basis ? `Compared on ${comparison.basis}.` : "" })];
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
  rows.push(row("Delivery and terms", `Delivery<small>${due ? `due ${day(due)}` : "no due date"}</small>`, (c) => {
    const t = delivered.get(c);
    if (!t) return { key: "—", html: "—" };
    return { key: `${t.date}|${t.text}`, html: tick(earliest === c, t.date ? day(t.date) : "—")
      + `<small${t.offset > 0 ? ' class="rfq-risk"' : ""}>${esc(t.text || "")}</small>` };
  }));
  rows.push(row("Delivery and terms", "Payment terms", (c) => {
    const net = c.quote.payment_days;
    return { key: net ?? "—", html: net == null ? "—" : tick(longest === c && net > 0, esc(net ? `Net ${net} days` : "Pay on delivery")) };
  }));
  rows.push(row("Delivery and terms", "Price valid until", (c) => {
    const until = c.quote.valid_until;
    const date = until ? `<span${due && until < due ? ' class="rfq-warn"' : ""}>${day(until)}</span>` : "—";
    return { key: `${until || "—"}|${c.quote.price_basis}|${c.quote.price_metal}`, html: date + basisWords(c.quote, anyLinked) };
  }));
  rows.push(row("Delivery and terms", "Quantity offered", (c) => {
    const part = c.entries.find(({ offer }) => offer.qty_offered != null);
    if (!part) return { key: "Full", html: "Full" };
    const { line, offer } = part;
    return { key: String(offer.qty_offered),
      html: `<span class="rfq-risk">${esc(formatQty(offer.qty_offered))} of ${esc(formatQty(line.qty))}</span>`
        + `<small>${esc(line.name)} short by ${esc(formatQty(Number(line.qty) - Number(offer.qty_offered)))}</small>` };
  }));
  const history = (label, kind, direction) => {
    const cells = columns.map((c) => historyCell(c, kind, weighted, neutral));
    const best = bestOf(columns.filter((c) => cells[at(c)].value != null), (c) => cells[at(c)].value, direction);
    rows.push(row("Supplier history", label, (c) => {
      const cell = cells[at(c)];
      return best === c ? { ...cell, html: tick(true, cell.html) } : cell;
    }, { keep: true }));
  };
  history("On-time delivery", "on_time", "highest");
  history("Rejection rate", "rejection", "lowest");
  rows.push(row("Supplier history", "Must-haves", (c) => {
    const { all, total, met, failures } = c.must;
    const shown = all.map((check) => {
      const text = check.pass ? check.name : `${check.name}: ${UI.displayText(check.detail)}`;
      return `<li class="${check.pass ? "" : "is-fail"}" title="${esc(text)}">${esc(text)}</li>`;
    }).join("");
    return { key: `${met}/${total}|${failures.map((f) => f.name)}`, html: `<span class="${failures.length ? "rfq-risk" : "rfq-good"}">${failures.length ? "" : "✓ "}${
      total ? `${met} of ${total} met` : "Not met"}</span><ul class="rfq-checks-list">${shown}</ul>` };
  }, { keep: true }));
  if (weighted) {
    rows.push(row("Decision", "Score<small>of 100</small>", (c) => c.score == null
      ? { key: "—", html: `—<small>Not ranked</small>` }
      : { key: c.score, html: `${tick(c.rank === 1 && c.eligible, `<strong class="rfq-total">${esc(formatQty(c.score.toFixed(1)))}</strong>`)}<small>Rank ${c.rank ?? "—"}</small>` },
    { keep: true }));
  } else {
    rows.push(row("Decision", "Rank", (c) => ({ key: c.rank ?? "—", html: c.rank ? `<strong class="rfq-total">${c.rank}</strong>` : "—<small>Not ranked</small>" }), { keep: true }));
  }
  return rows;
}

function moreRows(view, r, model) {
  const { columns } = model;
  const row = (group, label, cell, extra = {}) => ({ group, label, cell, ...extra });
  const rows = lines(r).map((line) => {
    const offerOf = (c) => c.entries.find((e) => e.line === line)?.offer;
    const best = bestOf(columns, (c) => offerOf(c) ? Number(offerOf(c).net_price) : null);
    return row("Unit prices", `${esc(line.name)}<small>${esc(UI.quantity(line.qty, line.uom))}</small>`, (c) => {
      const offer = offerOf(c);
      if (!offer) return { key: "—", html: '<span class="rfq-muted">No quote</span>' };
      return { key: offer.net_price, html: tick(best === c, UI.money(offer.net_price, true))
        + (Number(offer.discount_pct) ? `<small>${esc(formatQty(offer.discount_pct))}% discount</small>` : "") };
    });
  });
  const splits = lines(r).filter((line) => line.split && !line.awarded);
  if (splits.length) rows.push(row("Unit prices", "Split", null, { span: splits.map((line) => splitWords(view, r, line)).join("<br>") }));
  const goods = (c) => c.quote.goods_value;
  const charge = (amount, included) => included ? { key: "included", html: "Included" }
    : Number(amount) > 0 ? { key: amount, html: `+${money(amount)}` } : { key: "—", html: "—" };
  rows.push(row("Landed cost", "Ex-works price", (c) => ({ key: goods(c), html: money(goods(c)) })));
  rows.push(row("Landed cost", "Freight", (c) => charge(c.quote.freight, c.quote.freight_included)));
  rows.push(row("Landed cost", "Freight paid by", (c) => {
    const who = c.quote.freight_included ? "Supplier" : c.quote.freight_included === false || Number(c.quote.freight) > 0 ? "Us (to pay)" : "—";
    return { key: who, html: who };
  }));
  rows.push(row("Landed cost", "Packing", (c) => charge(c.quote.packing_forwarding)));
  rows.push(row("Landed cost", "Insurance", (c) => charge(c.quote.insurance)));
  rows.push(row("Landed cost", "One-off charges", (c) => {
    const q = c.quote;
    if (!(Number(q.one_off_charge) > 0)) return { key: "—", html: "—" };
    const unit = UI.unit(q.one_off_uom);
    const per = q.one_off_per_unit ? `${UI.money(q.one_off_per_unit, true)} ${unit === "pcs" ? "each" : `per ${esc(unit)}`} over ${esc(UI.quantity(q.one_off_qty, q.one_off_uom))}` : "";
    const what = [q.one_off_label && esc(q.one_off_label), per].filter(Boolean).join(" · ");
    return { key: `${q.one_off_charge}|${what}`, html: `+${money(q.one_off_charge)}${what ? `<small>${what}</small>` : ""}` };
  }));
  if (!claimed(r)) rows.push(row("Landed cost", "GST", (c) => ({ key: c.quote.total_gst, html: `+${money(c.quote.total_gst)}` })));
  rows.push(row("Landed cost", "Delivered total", (c) => ({ key: c.quote.total_compared, html: `<strong>${money(c.quote.total_compared)}</strong>` }),
    { keep: true, total: true }));
  rows.push(row("Other", "Warranty", (c) => {
    const months = c.quote.warranty_months;
    return { key: months ?? "—", html: months == null ? "—" : esc(plural(months, "month")) };
  }));
  if (claimed(r)) rows.push(row("Other", "GST (recoverable)", (c) => ({ key: c.quote.total_gst, html: money(c.quote.total_gst) })));
  rows.push(row("Other", "Deviations from our terms", (c) => {
    const text = (c.quote.deviations || "").trim();
    return { key: text || "None", html: text ? `<span class="rfq-warn">1</span><small>${esc(text)}</small>` : "None" };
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

function splitWords(view, r, line) {
  const split = line.split;
  const name = lines(r).length > 1 ? `${esc(line.name)}: ` : "";
  if (split.worthwhile) {
    const parts = split.parts.map(({ supplier_code: code, qty }) => [code, qty]);
    const names = parts.map(([code, qty]) => `${esc(view.supplierName(r, code))} ${esc(UI.quantity(qty, line.uom))}`).join(" + ");
    return `${name}<strong>Worth it</strong> · ${names}
      <button type="button" class="btn btn-primary btn-sm" data-award-split="${esc(line.rfq_line_no)}" data-parts="${esc(JSON.stringify(parts))}">Award split</button>`;
  }
  return `${name}${esc(split.reason)}.`;
}

// ---- headers and the decision row

const SOURCES = { portal: "Portal", entered: "Entered by buyer", email: "Email, confirmed by buyer" };

function awardedCodes(r) {
  return new Set(lines(r).flatMap((line) => (line.awarded_parts || []).map((part) => part.supplier_code)));
}

function heading(view, r, c, awarded) {
  const state = awarded.has(c.code) ? UI.statusChip("Awarded", "sent")
    : c.recommended ? UI.statusChip("Recommended", "approved") : c.ineligible ? UI.statusChip("Must-have failed", "rejected") : "";
  const badges = [state, c.quote.new_supplier ? UI.statusChip("New supplier", "sent") : "", c.quote.msme ? '<span class="rfq-tag">MSME</span>' : ""].join("");
  return `<th scope="col" class="rfq-col${c.recommended ? " is-recommended" : ""}${c.ineligible ? " is-ineligible" : ""}" data-supplier="${esc(c.code)}">
    <div class="rfq-col-state">${badges}</div>
    <div class="rfq-col-name" title="${esc(c.name)}"><span>${esc(c.name)}</span></div>
    <small class="rfq-col-source">${esc(SOURCES[c.quote.channel] || "")}${c.quote.quote_no ? view.sourceButton(c.quote.quote_no, c.name, false) : ""}</small></th>`;
}

function headingNone(r, c) {
  const enter = !c.declined && r.comparison.can_quote && c.supplier?.invited_at
    ? `<button type="button" class="btn btn-sm" data-record-quote="${esc(c.code)}">Enter quote</button>` : "";
  return `<th scope="col" class="rfq-col is-none" data-supplier="${esc(c.code)}"><div class="rfq-col-state">${
    c.declined ? UI.statusChip("Declined", "rejected") : UI.statusChip("No quote yet", "draft")}</div>
    <div class="rfq-col-name" title="${esc(c.name)}"><span>${esc(c.name)}</span></div>${enter}</th>`;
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
  const done = awardedCodes(r).has(c.code)
    ? '<div class="rfq-decided" data-award-po><span class="rfq-muted">Order being made</span></div>' : "";
  if (r.status === "award_proposed" || r.award_waiting) return proposedCodes(r).has(c.code) ? '<span class="rfq-decided">Proposed</span>' : done;
  if (!canAward || !c.entries.some(({ line }) => !line.awarded)) return done;
  const why = blocked(view, c);
  return `<button type="button" class="btn ${c.recommended ? "btn-primary" : ""} rfq-award${c.ineligible ? " is-dimmed" : ""}"
    data-award-supplier="${esc(c.code)}"${why ? ` disabled title="${esc(why)}"` : ""}>${r.kind === "period" ? "Propose" : "Award"}</button>${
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

function whyBlock(view, r, model) {
  const c = model.columns.find((entry) => entry.recommended);
  if (!c) {
    return `<section class="rfq-why-panel" aria-label="Why recommended"><div><h3>No single supplier recommended</h3>
      <p class="cell-muted">${esc(view.passWords(r.comparison))}</p>${limitNote(r)}${reasonWording(r)}</div></section>`;
  }
  const comparison = r.comparison;
  const summary = `Recommended: ${esc(c.name)} · ${model.weighted && c.score != null ? `score ${esc(formatQty(c.score.toFixed(1)))} of 100` : "lowest total cost"}`;
  const bullets = (comparison.why_recommended || []).map((point) => `<li>${esc(point)}</li>`).join("");
  const rule = !model.weighted && comparison.rule_version
    ? `<p class="rfq-muted">Rule version ${esc(comparison.rule_version)}${comparison.rule_from ? `, from ${UI.date(comparison.rule_from)}` : ""}</p>` : "";
  return `<details class="rfq-why2" data-why aria-label="Why recommended"><summary>${summary}</summary><div class="rfq-why-body">
    ${bullets ? `<ul class="rfq-why-list">${bullets}</ul>` : ""}${limitNote(r)}${reasonWording(r)}${model.weighted ? factorTable(r, model) : rule}</div></details>`;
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
  const awarded = awardedCodes(r);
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
    if (entry.label === "Rank" || entry.label.startsWith("Score")) {
      body.push(`<tr class="rfq-decision" data-decision><th scope="row"><span class="sr-only">Award</span></th>${
        pad(model.columns.map((c) => `<td class="${classes(c)}">${decisionCell(view, r, c, canAward)}</td>`).join(""))}</tr>`);
    }
  }
  const more = [];
  let moreGroup = "";
  for (const entry of moreRows(view, r, model)) {
    if (entry.group !== moreGroup) {
      moreGroup = entry.group;
      more.push(`<tr class="rfq-section" data-more hidden><th colspan="${span}" scope="colgroup">${esc(moreGroup)}</th></tr>`);
    }
    if (entry.span) {
      more.push(`<tr data-more data-more-group="${esc(moreGroup)}" hidden><th scope="row">${entry.label}</th><td colspan="${span - 1}" class="rfq-muted">${entry.span}</td></tr>`);
      continue;
    }
    const got = cells(model, entry);
    more.push(`<tr data-more data-more-group="${esc(moreGroup)}"${identical(got, entry) ? " data-identical" : ""}${entry.total ? ' class="rfq-total-row"' : ""} hidden><th scope="row">${entry.label}</th>${
      pad(got.map((cell, i) => `<td class="${classes(model.columns[i])}">${cell.html}</td>`).join(""))}</tr>`);
  }
  const rule = model.weighted ? "Ranked by <strong>weighted score</strong>"
    : `Ranked by <strong>lowest total cost</strong>${claimed(r) ? ' <span class="cell-muted">(GST not counted: input credit claimed)</span>' : ""}`;
  const waiting = model.none.length
    ? `<span class="rfq-waiting-note">${model.none.length} of ${r.suppliers.length} not quoted · ${esc(model.none.map((c) => c.name).join(", "))}</span>${
      r.can_remind && r.comparison.waiting_for?.length ? '<button type="button" class="btn btn-sm" data-remind>Remind</button>' : ""}` : "";
  return `<div class="rfq-matrix-tools"><span>${rule}</span><span class="rfq-tools-gap"></span>${waiting}${enter}
      <label class="u-row rfq-switch"><input type="checkbox" data-hide-identical checked> Hide identical rows <span class="cell-muted" data-identical-count></span></label></div>
    <div class="rfq-matrix-scroll" tabindex="0" role="region" aria-label="Quote comparison" data-rfq-comparison>
    <table class="rfq-matrix" aria-label="Quote comparison · ${esc(r.id)}"><thead><tr><th scope="col" class="rfq-attr"><span class="sr-only">Attribute</span></th>${
      model.columns.map((c) => heading(view, r, c, awarded)).join("")}${model.none.map((c) => headingNone(r, c)).join("")}</tr></thead>
    <tbody>${body.join("")}</tbody>
    <tbody class="rfq-more"><tr class="rfq-section"><th colspan="${span}" scope="colgroup">
      <button type="button" class="rfq-more-toggle" data-more-toggle aria-expanded="false">▸ More details · ${DETAILS}</button></th></tr>
    ${more.join("")}</tbody></table></div>
    <p class="field-error" role="status" data-award-note></p>${whyBlock(view, r, model)}`;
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

/** Asks for the award: what it is, the reason from the list and a note when one is needed, regret notes on a period RFQ, or the note to the suppliers that won nothing. */
function askAward({ r, title, kind, who, mine, recommended, warnings, failures, reasonNeeded, codeNeeded, confirmLabel, regret, completes, reasons }) {
  return new Promise((resolve) => {
    const opener = document.activeElement;
    const dialog = document.createElement("dialog");
    dialog.className = "suite-confirm rfq-award-dialog";
    dialog.setAttribute("aria-label", title);
    const box = (label, name, quote, strong) => `<div${strong ? ' class="chosen"' : ""}>${label}<b>${esc(name)}</b>${esc(quote)}</div>`;
    const figures = (c) => [money(c.quote.total_compared), c.quote.delivery_date ? `delivery ${day(c.quote.delivery_date)}` : "",
      c.score != null ? `score ${formatQty(c.score.toFixed(1))}` : ""].filter(Boolean).join(" · ");
    const compare = kind === "other" && recommended ? `<div class="rfq-cmp">${box("Awarding", mine.name, figures(mine), true)}${box("Recommended", recommended.name, figures(recommended))}</div>` : "";
    const fail = kind === "ineligible" ? `<div class="rfq-failbox"><b>Fails ${esc(plural(failures.length, "must-have"))}</b>${
      failures.map((check) => `<br>${esc(UI.displayText(check.detail).replace(/^./, (ch) => ch.toUpperCase()))}`).join("")}</div>
      <p class="rfq-approval"><span class="rfq-pill-amber">Needs approval</span> Goes to the Purchase Manager before the order is made</p>` : "";
    const list = kind === "ineligible"
      ? `<select data-award-code aria-label="Reason"><option value="">Choose a reason</option>${reasons.map((x) => `<option value="${esc(x.code)}">${esc(x.label)}</option>`).join("")}</select>`
      : `<div class="rfq-opts" role="radiogroup" aria-label="Reason">${reasons.map((x) => `<label class="rfq-opt"><input type="radio" name="award-code" value="${esc(x.code)}"> ${esc(x.label)}</label>`).join("")}</div>`;
    dialog.innerHTML = `<div class="suite-confirm-body"><h2>${esc(title)}</h2>
      <p class="rfq-dialog-sub">${esc(r.id)} · ${esc(plural(r.lines?.length || lines(r).length, "item"))}</p>
      ${compare}${fail}
      ${warnings.length ? `<ul class="rfq-warnings">${warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>` : ""}
      ${reasonNeeded ? `<label class="rfq-field-label">Reason${codeNeeded ? " (required)" : ""}</label>${list}
        <label class="field">Note<textarea rows="3" data-award-note-text></textarea></label>` : ""}
      ${kind === "other" ? '<p><span class="rfq-pill-green">No approval needed</span></p>' : ""}
      ${regret ? `<label class="u-row"${completes ? "" : ` title="Sent when the RFQ is fully awarded"`}><input type="checkbox" data-award-regret checked${completes ? "" : " disabled"}> ${r.kind === "period" ? "Send regret notes" : "Tell the other suppliers"}</label>` : ""}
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
      const code = dialog.querySelector("[data-award-code]")?.value || dialog.querySelector('input[name="award-code"]:checked')?.value || "";
      const noteText = dialog.querySelector("[data-award-note-text]")?.value.trim() || "";
      const problem = !reasonNeeded ? "" : codeNeeded && !code ? "Choose a reason."
        : code === "other" && !noteText ? "Write the reason when you choose Other."
          : !code && !noteText ? "Enter the reason for this award." : "";
      if (problem) {
        dialog.querySelector("[data-award-error]").textContent = problem;
        (dialog.querySelector("[data-award-code]") || dialog.querySelector("[data-award-note-text]"))?.focus();
        return;
      }
      finish({ code, note: noteText, regret: dialog.querySelector("[data-award-regret]:not(:disabled)")?.checked });
    };
    document.body.append(dialog);
    dialog.showModal();
    (dialog.querySelector("[data-award-code], [data-award-note-text]") || dialog.querySelector("[data-confirm]")).focus();
  });
}

function awardWarnings(view, r, c, open) {
  const warnings = [];
  if (open.some(({ offer }) => offer.flags?.some((flag) => flag.startsWith("delivers ")))) warnings.push("It delivers after the due date.");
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
    button.textContent = `${open ? "▾" : "▸"} More details · ${DETAILS}`;
    applyHideIdentical(host);
  });
  applyHideIdentical(host);
  const note = host.querySelector("[data-award-note]");
  area.addEventListener("click", async (event) => {
    const award = event.target.closest("[data-award-supplier], [data-award-split]");
    if (!award || award.disabled) return;
    const verb = r.kind === "period" ? "Propose award" : "Award";
    let payload, who, facts = {};
    if (award.dataset.awardSplit != null) {
      const lineNo = award.dataset.awardSplit;
      const line = lines(r).find((entry) => String(entry.rfq_line_no) === lineNo);
      const parts = JSON.parse(award.dataset.parts);
      payload = { splits: { [lineNo]: parts } };
      who = `the recommended split for ${line.name}`;
      facts = { kind: "recommended", warnings: [], failures: [], reasonNeeded: false, codeNeeded: false };
    } else {
      const c = model.columns.find((entry) => entry.code === award.dataset.awardSupplier);
      const open = c.entries.filter(({ line }) => !line.awarded);
      const warnings = awardWarnings(view, r, c, open).filter((w) => c.compliant || !/after the need-by/.test(w));
      const notRecommended = !c.recommended && open.some(({ line, offer }) => view.offerChoice(line, offer).reason);
      const kind = !c.compliant ? "ineligible" : notRecommended ? "other" : "recommended";
      payload = { choices: Object.fromEntries(open.map(({ line, offer }) => [line.rfq_line_no, offer.supplier_code])) };
      who = c.name;
      const extraReason = warnings.some((w) => /after the need-by|qualify and/.test(w));
      facts = { kind, warnings, failures: c.must.failures, mine: c, recommended: model.columns.find((x) => x.recommended),
        reasonNeeded: kind !== "recommended" || extraReason, codeNeeded: kind !== "recommended" };
    }
    const split = award.dataset.awardSplit != null;
    const covered = split ? 1 : Object.keys(payload.choices).length;
    const completes = r.kind === "period" || covered >= lines(r).filter((entry) => !entry.awarded).length;
    const answer = await askAward({ r, title: split ? `${verb} ${who}` : `${verb} to ${who}`,
      who, confirmLabel: facts.kind === "ineligible" ? "Submit" : verb, regret: true, completes,
      reasons: r.comparison.award_reasons || [], ...facts });
    if (!answer || !award.isConnected) return;
    await saveAward(view, host, r, award, note, { ...payload, reason: answer.note, reason_code: answer.code || undefined,
      ...(r.kind === "period" ? { regret_notes: answer.regret !== false } : { tell_others: answer.regret !== false }) });
  });
}

export function install(view) {
  view.comparisonLines = comparison;
  view.awardBar = function (r) {
    return this.roundPending(r) ? UI.recordEmpty("Award opens when all counter-offers have a reply or the round expires.") : "";
  };
  const head = view.recordHead;
  view.recordHead = function (r) {
    const html = head.call(this, r);
    const line = awardedInstead(this, r);
    return line ? html.replace('<p class="rec-head-line">', `${line}<p class="rec-head-line">`) : html;
  };
  const wire = view.wireAward;
  view.wireAward = function (host, rfq) {
    wire.call(this, host, rfq);
    wireMatrix(this, host, rfq);
  };
}
