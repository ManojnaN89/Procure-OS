/** The quote comparison of an RFQ: one table per item, suppliers as columns, best value ticked, the award in its last row. */
import { saveAward } from "./rfq-compare.js";

const esc = (value) => escapeHtml(value ?? "");
const money = (value) => value == null || value === "" ? "—" : UI.money(value, true);
const percent = (value) => `${esc(formatQty(value))}%`;

const SECTIONS = ["Cost", "Delivery and terms", "Quality and risk", "Ranking"];

// ---- the columns: recommended first, then by rank, ineligible after them, suppliers with no quote last

function columnsOf(view, r, line) {
  const facts = new Map((line.explanation?.offers || []).map((fact) => [fact.quote, fact]));
  const quotes = new Map(r.comparison.suppliers.map((quote) => [quote.code, quote]));
  const allocated = new Set(line.supplier_allocation?.status === "ready" ? line.supplier_allocation.parts.map((p) => p.supplier_code) : []);
  const columns = line.offers.map((offer) => {
    const { best } = view.offerChoice(line, offer);
    let group = 1;
    if (best || allocated.has(offer.supplier_code)) group = 0;
    else if (!offer.compliant) group = 2;
    return { code: offer.supplier_code, name: offer.supplier_name, offer, fact: facts.get(offer.quote_no),
      quote: quotes.get(offer.supplier_code), group, recommended: group === 0, ineligible: !offer.compliant };
  });
  for (const supplier of r.suppliers) {
    if (columns.some((column) => column.code === supplier.code)) continue;
    if (supplier.asked_lines && !supplier.asked_lines.includes(line.rfq_line_no)) continue;
    columns.push({ code: supplier.code, name: supplier.name, supplier, group: 3, none: true,
      declined: supplier.display_state === "Declined" });
  }
  return columns.sort((a, b) => a.group - b.group || (a.offer?.rank ?? 999) - (b.offer?.rank ?? 999));
}

// ---- the rows

const paise = (value) => DashKit.paise(value);

function gap(view, value, best, { whole = true } = {}) {
  const a = paise(value), b = paise(best);
  if (a == null || b == null || a === b) return "";
  const delta = a - b;
  const size = delta < 0n ? -delta : delta;
  const pct = b ? (size * 1000n + b / 2n) / b : null;
  const text = `${delta < 0n ? "−" : "+"}${UI.money(view.comparisonCost(size), !whole || size % 100n !== 0n)}`;
  return `<small class="rfq-delta">${text}${pct == null ? "" : ` (${delta < 0n ? "−" : "+"}${pct / 10n}.${pct % 10n}%)`}</small>`;
}

function lowest(columns, pick) {
  const values = columns.filter((c) => c.offer?.compliant && pick(c) != null).map((c) => [paise(pick(c)), c]);
  if (values.length < 2) return null;
  return values.reduce((best, entry) => entry[0] < best[0] ? entry : best)[1];
}

function rowsOf(view, r, line, columns) {
  const quoted = columns.filter((c) => c.offer);
  const weighted = view.rankingRule(r.comparison).weighted;
  const cheapest = quoted.find((c) => c.code === line.cheapest) || lowest(quoted, (c) => c.offer.cost);
  const unitBest = lowest(quoted, (c) => c.offer.net_price);
  const tick = (is, html) => (is ? `<span class="rfq-tick" aria-label="Best">✓</span> ` : "") + html;
  const timing = (c) => view.offerTiming(r, line, c.offer, c.fact);
  const dated = quoted.filter((c) => c.offer.compliant && timing(c).date);
  const earliest = dated.length > 1 ? dated.reduce((a, b) => timing(b).date < timing(a).date ? b : a) : null;
  const longest = quoted.filter((c) => c.offer.compliant).length > 1
    ? quoted.reduce((a, b) => (b.offer.payment_days > a.offer.payment_days ? b : a)) : null;
  const scores = quoted.filter((c) => (c.fact?.vendor_score ?? null) != null && c.offer.compliant);
  const topScore = scores.length > 1 ? scores.reduce((a, b) => Number(b.fact.vendor_score) > Number(a.fact.vendor_score) ? b : a) : null;
  const basis = r.comparison.basis ? `Compared on ${r.comparison.basis}.` : "";
  const row = (section, label, cell, extra = {}) => ({ section, label, cell, ...extra });
  return [
    row("Cost", "Total cost compared", (c) => ({
      key: c.offer.cost, html: tick(cheapest === c, `<strong>${money(c.offer.cost)}</strong>`)
        + (cheapest === c ? '<small class="rfq-delta rfq-good">Lowest</small>' : cheapest ? gap(view, c.offer.cost, cheapest.offer.cost) : ""),
    }), { hint: basis }),
    row("Cost", "Unit price", (c) => ({
      key: c.offer.net_price, html: tick(unitBest === c, money(c.offer.net_price))
        + (unitBest && unitBest !== c ? gap(view, c.offer.net_price, unitBest.offer.net_price) : "")
        + (Number(c.offer.discount_pct) ? `<small>${percent(c.offer.discount_pct)} discount</small>` : ""),
    })),
    row("Cost", "Freight and packing", (c) => ({
      key: c.offer.charges, html: Number(c.offer.charges) ? money(c.offer.charges) : "Included" })),
    row("Cost", "GST", (c) => ({ key: c.offer.tax, html: `${money(c.offer.tax)}<small>${percent(c.offer.gst_rate)}</small>` })),
    row("Cost", "Total incl. GST", (c) => ({ key: c.offer.landed, html: money(c.offer.landed) })),
    row("Delivery and terms", `Delivery <small>due ${line.need_by ? UI.date(line.need_by) : "not set"}</small>`, (c) => {
      const t = timing(c);
      const late = t.offset > 0;
      return { key: t.date || t.text, html: tick(earliest === c, `${t.date ? UI.date(t.date) : "—"}`)
        + `<small${late ? ' class="rfq-risk"' : ""}>${esc(t.offset != null && t.offset <= 0 && t.text === "On need-by" ? t.text : t.text || "")}</small>` };
    }),
    row("Delivery and terms", "Payment terms", (c) => {
      const words = c.fact?.payment ? c.fact.payment.split(" · ")[0] : c.offer.payment_days ? `Net ${c.offer.payment_days} days` : "Pay on delivery";
      return { key: c.offer.payment_days, html: tick(longest === c && longest.offer.payment_days > 0, esc(words)) };
    }),
    row("Delivery and terms", "Warranty", (c) => ({
      key: c.quote?.warranty_months ?? "—", html: c.quote?.warranty_months == null ? "—" : esc(plural(c.quote.warranty_months, "month")) })),
    row("Delivery and terms", "Valid until", (c) => {
      const expired = c.offer.flags?.some((flag) => flag.startsWith("expired"));
      return { key: c.quote?.valid_until || "—", html: c.quote?.valid_until
        ? (expired ? `<span class="rfq-risk">${UI.date(c.quote.valid_until)}</span>` : UI.date(c.quote.valid_until)) : "—" };
    }),
    row("Delivery and terms", "Quantity offered", (c) => {
      const part = c.offer.qty_offered != null;
      return { key: c.offer.qty_offered ?? line.qty, html: part
        ? `<span class="rfq-risk">${esc(UI.quantity(c.offer.qty_offered, line.uom))} of ${esc(formatQty(line.qty))}</span>`
        : esc(UI.quantity(line.qty, line.uom)) };
    }),
    row("Quality and risk", "Vendor score", (c) => {
      const score = c.fact?.vendor_score;
      return { key: score ?? "—", html: score == null ? "No score" : tick(topScore === c, `${esc(formatQty(score))} / 100`) };
    }),
    row("Quality and risk", "On-time delivery", (c) => ({
      key: c.fact?.on_time ?? "—", html: c.fact?.on_time == null ? "—" : `${esc(formatQty(c.fact.on_time))}%` })),
    row("Quality and risk", "Accepted on receipt", (c) => ({
      key: c.fact?.accepted ?? "—", html: c.fact?.accepted == null ? "—" : `${esc(formatQty(c.fact.accepted))}%` })),
    row("Quality and risk", "Price against last paid", (c) => {
      const last = c.offer.last_price;
      if (last == null) return { key: "—", html: "—" };
      const above = paise(c.offer.net_price) > paise(last);
      return { key: `${c.offer.net_price}/${last}`, html: `<span${above ? ' class="rfq-risk"' : ""}>${money(c.offer.net_price)}</span><small>${money(last)} last paid</small>` };
    }),
    row("Quality and risk", "Must-haves", (c) => {
      const checks = c.offer.checks || [];
      const failed = checks.filter((check) => !check.pass);
      const label = !checks.length ? (failed.length || c.offer.flags?.length ? "Not met" : "All met")
        : failed.length ? `${failed.length} of ${checks.length} not met` : `All ${checks.length} met`;
      const bad = failed.length || (!checks.length && c.offer.flags?.length);
      return { key: `${label}`, html: `<span class="${bad ? "rfq-risk" : "rfq-good"}">${bad ? "" : "✓ "}${esc(label)}</span>
        <button type="button" class="rfq-info" data-musthave="${esc(c.code)}" data-line="${esc(line.rfq_line_no)}"
          aria-label="${esc(`Must-have checks for ${c.name}`)}">i</button>` };
    }, { keep: true }),
    row("Ranking", weighted ? "Weighted score" : "Rank", (c) => {
      if (weighted && c.offer.score != null) {
        const width = Math.max(0, Math.min(100, Number(c.offer.score)));
        return { key: c.offer.score, html: `<span class="rfq-bar" aria-hidden="true"><i style="width:${width}%"></i></span>
          <strong>${esc(formatQty(c.offer.score))}</strong>` };
      }
      return { key: c.offer.rank ?? "—", html: c.offer.rank == null ? "—" : `#${esc(c.offer.rank)}` };
    }, { keep: true }),
  ];
}

// ---- headers and the decision row

function chip(c, line) {
  if (c.none) return c.declined ? UI.statusChip("Declined", "rejected") : UI.statusChip("No quote yet", "draft");
  if (c.recommended) return UI.statusChip("Recommended", "approved");
  if (c.ineligible) return `<span class="rfq-fail">Must-have failed
    <button type="button" class="rfq-info" data-musthave="${esc(c.code)}" data-line="${esc(line.rfq_line_no)}"
      aria-label="${esc(`Why ${c.name} fails a must-have`)}">i</button></span>`;
  if (c.offer.qty_offered != null) return '<span class="rfq-muted">Part of the quantity</span>';
  if (c.offer.counts === false) return `<span class="rfq-muted" title="${esc(c.offer.why_not || "")}">Not counted</span>`;
  return '<span class="rfq-muted">Qualifying</span>';
}

function heading(view, r, line, c) {
  const enter = c.none && !c.declined && r.comparison.can_quote && c.supplier?.invited_at
    ? `<button type="button" class="btn btn-sm" data-record-quote="${esc(c.code)}">Enter quote</button>` : "";
  const quote = c.offer ? view.sourceButton(c.offer.quote_no, c.name, false) : "";
  return `<th scope="col" class="rfq-col${c.recommended ? " is-recommended" : ""}${c.ineligible ? " is-ineligible" : ""}${c.none ? " is-none" : ""}"
    data-supplier="${esc(c.code)}"><div class="rfq-col-state">${chip(c, line)}</div>
    <div class="rfq-col-name"><span>${esc(c.name)}</span>${quote}</div>${enter}</th>`;
}

function proposedCodes(r, line) {
  const waiting = (r.award_waiting?.lines || []).find((entry) => entry.line_no === line.rfq_line_no);
  const decided = (r.award_decision?.supplier_recommendations || []).find((entry) => entry.line_no === line.rfq_line_no);
  return new Set([...(waiting?.picked || []).map((part) => part.supplier_code), ...(decided?.selected || [])]);
}

function decisionCell(view, r, line, c, canAward) {
  const awarded = new Set((line.awarded_parts || []).map((part) => part.supplier_code));
  if (line.awarded) return awarded.has(c.code) ? '<span class="rfq-decided">Awarded</span>' : "";
  if (r.status === "award_proposed" || r.award_waiting) return proposedCodes(r, line).has(c.code) ? '<span class="rfq-decided">Proposed</span>' : "";
  if (!canAward || !c.offer) return "";
  const choice = view.offerChoice(line, c.offer);
  const word = r.kind === "period" ? "Propose award" : "Award";
  const why = !choice.eligible ? (c.offer.qty_offered != null ? "Offers only part of the quantity: split the line"
    : c.offer.counts === false ? c.offer.why_not || "This supplier cannot be awarded yet"
      : c.offer.flags?.some((flag) => flag.startsWith("expired")) ? "The quote has expired: ask for a renewed price"
        : "This offer cannot be awarded on its own") : "";
  const tone = c.recommended ? "btn-primary" : "";
  return `<button type="button" class="btn ${tone} rfq-award${c.ineligible ? " is-dimmed" : ""}" data-award-line="${esc(line.rfq_line_no)}"
    data-supplier="${esc(c.code)}"${choice.eligible ? "" : ` disabled title="${esc(why)}"`}${c.ineligible && choice.eligible ? ' aria-describedby="rfq-dim-help"' : ""}>${word}</button>`;
}

// ---- one item's table

function lineTable(view, r, line, canAward) {
  const columns = columnsOf(view, r, line);
  if (!columns.length) return UI.recordEmpty("No quotes for this item");
  const quoted = columns.filter((c) => c.offer);
  if (!quoted.length) {
    return `<p class="rfq-noquotes">No quotes received yet</p><div class="rfq-waiting">${columns.map((c) => `<span>
      <strong>${esc(c.name)}</strong> ${chip(c, line)}
      ${r.comparison.can_quote && !c.declined && c.supplier?.invited_at ? `<button type="button" class="btn btn-sm" data-record-quote="${esc(c.code)}">Enter quote</button>` : ""}</span>`).join("")}</div>`;
  }
  const rows = rowsOf(view, r, line, columns);
  const cells = new Map();
  for (const entry of rows) cells.set(entry, columns.map((c) => c.offer ? entry.cell(c) : null));
  const body = [];
  for (const section of SECTIONS) {
    const own = rows.filter((entry) => entry.section === section);
    if (!own.length) continue;
    body.push(`<tr class="rfq-section"><th colspan="${columns.length + 1}" scope="colgroup">${esc(section)}</th></tr>`);
    for (const entry of own) {
      const got = cells.get(entry);
      const values = new Set(got.filter(Boolean).map((cell) => String(cell.key)));
      const identical = quoted.length > 1 && values.size === 1 && !entry.keep;
      body.push(`<tr${identical ? " data-identical" : ""} data-section="${esc(section)}"><th scope="row" title="${esc(entry.hint || "")}">${entry.label}</th>${
        got.map((cell, i) => `<td class="${columns[i].recommended ? "is-recommended" : ""}${columns[i].ineligible ? " is-ineligible" : ""}">${
          cell ? cell.html : '<span class="rfq-muted">—</span>'}</td>`).join("")}</tr>`);
    }
  }
  body.push(`<tr class="rfq-decision" data-decision><th scope="row">Decision</th>${columns.map((c) =>
    `<td class="${c.recommended ? "is-recommended" : ""}${c.ineligible ? " is-ineligible" : ""}">${decisionCell(view, r, line, c, canAward)}</td>`).join("")}</tr>`);
  const split = splitBar(view, r, line, canAward);
  return `<div class="rfq-matrix-scroll" tabindex="0" role="region" aria-label="${esc(`${line.name} quotes`)}">
    <table class="rfq-matrix" aria-label="${esc(`Quote comparison · ${line.name}`)}" data-rfq-line="${esc(line.rfq_line_no)}">
    <thead><tr><th scope="col" class="rfq-attr">Attribute</th>${columns.map((c) => heading(view, r, line, c)).join("")}</tr></thead>
    <tbody>${body.join("")}</tbody></table></div>${split}
    <p class="field-error" role="status" data-award-note="${esc(line.rfq_line_no)}"></p>`;
}

function splitBar(view, r, line, canAward) {
  if (line.awarded || !canAward) return "";
  const allocation = line.supplier_allocation;
  if (allocation?.status === "stop") return '<p class="rfq-compare-risk">Supplier shares need review.</p>';
  const split = allocation?.parts.length > 1 ? { parts: allocation.parts, worthwhile: true } : line.split;
  if (!split?.worthwhile) return "";
  const parts = split.parts.map(({ supplier_code: code, qty }) => [code, qty]);
  const names = parts.map(([code, qty]) => `${view.supplierName(r, code)} ${UI.quantity(qty, line.uom)}`).join(" + ");
  return `<div class="rfq-split-bar"><span><strong>Recommended split</strong> · ${esc(names)}</span>
    <button type="button" class="btn btn-primary btn-sm" data-award-split="${esc(line.rfq_line_no)}"
      data-parts="${esc(JSON.stringify(parts))}">Award split</button></div>`;
}

// ---- why recommended: three or four short points

function whyBullets(view, r, line) {
  const recommended = line.offers.find((offer) => offer.supplier_code === line.recommended);
  const reasons = (line.explanation?.reasons?.length ? line.explanation.reasons : [line.why]).filter(Boolean);
  const points = reasons.map((reason) => view.quoteWords(reason, r));
  if (recommended?.checks?.length && recommended.compliant) points.splice(3, 0, `Meets all ${recommended.checks.length} must-haves`);
  return [...new Set(points)].slice(0, 4);
}

function whySection(view, r) {
  const lines = r.comparison.lines.filter((line) => line.offers.length);
  if (!lines.length) return "";
  const blocks = lines.map((line) => {
    const supplier = line.offers.find((offer) => offer.supplier_code === line.recommended)?.supplier_name;
    const title = supplier ? `Recommended: ${supplier}` : line.split?.worthwhile ? "Recommended: split the item" : "No recommendation";
    const bullets = whyBullets(view, r, line);
    return `<div class="rfq-why-block"><strong>${lines.length > 1 ? `${esc(line.name)} · ` : ""}${esc(title)}</strong>
      <ul>${bullets.map((point) => `<li>${esc(point)}</li>`).join("")}</ul></div>`;
  }).join("");
  const comparison = r.comparison;
  return `<section class="card card-body rfq-why-card" aria-label="Why recommended"><h3>Why recommended</h3>${blocks}
    <p class="cell-muted">${esc([comparison.rule && ruleName(comparison.rule), view.passWords(comparison)].filter(Boolean).join(" · "))}</p></section>`;
}

// ---- the tab

function comparison(r) {
  const view = this;
  const enter = r.comparison.can_quote ? '<button type="button" class="btn btn-sm" id="addQuoteBtn">Enter quote</button>' : "";
  if (!view.comparisonSuppliers(r).size) {
    return UI.card({ title: "Quotes", actions: enter, body: UI.emptyState({ title: "No quotes received yet", compact: true }) });
  }
  const canAward = view.awardAvailable(r);
  const lines = r.comparison.lines;
  const tables = lines.map((line) => `<section class="rfq-matrix-line" data-rfq-scenario-line>
    ${lines.length > 1 ? `<h3>${view.comparisonItem(line)}</h3>` : ""}${lineTable(view, r, line, canAward)}</section>`).join("");
  return `<div class="rfq-matrix-tools">${enter}<span class="cell-muted" data-identical-count></span>
      <label class="u-row"><input type="checkbox" data-hide-identical checked> Hide identical rows</label></div>
    <div data-rfq-comparison data-hide-identical-on>${tables}</div>
    <p id="rfq-dim-help" class="sr-only">This supplier fails a must-have. Awarding it needs a written reason.</p>${whySection(view, r)}`;
}

// ---- behaviour

function applyHideIdentical(host) {
  const hide = host.querySelector("[data-hide-identical]")?.checked;
  let hidden = 0;
  host.querySelectorAll("table.rfq-matrix").forEach((table) => {
    const rows = [...table.querySelectorAll("tbody tr[data-identical]")];
    rows.forEach((row) => { row.hidden = Boolean(hide); });
    hidden += hide ? rows.length : 0;
    table.querySelectorAll("tr.rfq-section").forEach((section) => {
      const own = [...table.querySelectorAll(`tr[data-section="${CSS.escape(section.textContent.trim())}"]`)];
      section.hidden = own.length > 0 && own.every((row) => row.hidden);
    });
  });
  const note = host.querySelector("[data-identical-count]");
  if (note) note.textContent = hidden ? `${plural(hidden, "identical row")} hidden` : "";
}

function infoDialog(r, line, column) {
  const checks = column.offer.checks?.length ? column.offer.checks
    : (column.offer.flags || []).map((detail) => ({ name: "Must-have", pass: false, detail }));
  const dialog = document.createElement("dialog");
  dialog.className = "suite-confirm rfq-info-dialog";
  dialog.setAttribute("aria-label", `Must-have checks for ${column.name}`);
  dialog.innerHTML = `<div class="suite-confirm-body"><h2>Must-have checks</h2>
    <p>${esc(column.name)} · ${esc(line.name)}</p>
    <ul class="rfq-checks">${checks.map((check) => `<li class="${check.pass ? "is-pass" : "is-fail"}">
      <span aria-hidden="true">${check.pass ? "✓" : "✗"}</span> <strong>${esc(check.name)}</strong>
      <small>${esc(UI.displayText(check.detail))}</small></li>`).join("")}</ul>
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

function awardWarnings(view, r, line, offer, choice) {
  const warnings = [];
  if (!offer.compliant) warnings.push(`${offer.supplier_name} does not meet: ${offer.flags.map((flag) => UI.displayText(flag)).join("; ")}.`);
  else if (choice.reason) warnings.push("This is not the recommended, lowest-cost qualifying offer.");
  if (offer.flags?.some((flag) => flag.startsWith("delivers "))) warnings.push("It delivers after the need-by date.");
  if (line.qualifying < r.comparison.min_quotes) {
    warnings.push(`Only ${plural(line.qualifying, "quote")} qualify and ${r.comparison.min_quotes} are wanted. A Manager may need to approve.`);
  }
  return warnings;
}

function wireMatrix(view, host, r) {
  const toggle = host.querySelector("[data-hide-identical]");
  const area = host.querySelector("[data-rfq-comparison]");
  if (!toggle || !area) return;
  toggle.addEventListener("change", () => applyHideIdentical(host));
  applyHideIdentical(host);
  area.addEventListener("click", async (event) => {
    const info = event.target.closest("[data-musthave]");
    if (info) {
      const line = r.comparison.lines.find((entry) => String(entry.rfq_line_no) === info.dataset.line);
      const offer = line?.offers.find((entry) => entry.supplier_code === info.dataset.musthave);
      if (offer) infoDialog(r, line, { name: offer.supplier_name, offer });
      return;
    }
    const award = event.target.closest("[data-award-line], [data-award-split]");
    if (!award || award.disabled) return;
    const lineNo = award.dataset.awardLine || award.dataset.awardSplit;
    const line = r.comparison.lines.find((entry) => String(entry.rfq_line_no) === lineNo);
    const note = host.querySelector(`[data-award-note="${CSS.escape(lineNo)}"]`);
    const split = award.dataset.awardSplit != null;
    let payload, facts, warnings = [], reasonNeeded = false, who;
    if (split) {
      const parts = JSON.parse(award.dataset.parts);
      payload = { splits: { [lineNo]: parts } };
      who = "the recommended split";
      facts = parts.map(([code, qty]) => `${view.supplierName(r, code)} ${UI.quantity(qty, line.uom)}`).join(" + ");
    } else {
      const offer = line.offers.find((entry) => entry.supplier_code === award.dataset.supplier);
      const choice = view.offerChoice(line, offer);
      warnings = awardWarnings(view, r, line, offer, choice);
      reasonNeeded = !offer.compliant || choice.reason || warnings.some((w) => w.startsWith("Only") || w.startsWith("It delivers"));
      payload = { choices: { [lineNo]: offer.supplier_code } };
      who = offer.supplier_name;
      facts = `${UI.money(offer.value, true)} before GST${offer.delivery_date ? ` · delivers ${UI.date(offer.delivery_date)}` : ""}`;
    }
    const verb = r.kind === "period" ? "Propose award" : "Award";
    const answer = await askAward({ title: `${verb}: ${who} for ${line.name}?`, facts, warnings, reasonNeeded,
      confirmLabel: verb, regret: r.kind === "period" });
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
